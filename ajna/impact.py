"""Which tests can this change possibly break?

The suite here is 531 tests and 245 seconds. Change one line and almost all
of that is spent proving things you did not touch. So: work out what a change
can actually reach, and run only that.

The reachability is a graph problem, done with `ast` and no imports executed.
A test is in the blast radius of a module if it imports that module, or
imports something that imports it, transitively. That is the whole idea and
it is not new -- every large monorepo has a version of it.

What is different here is the part that decides whether it can be trusted.

**A test selector that misses a failing test is worse than no selector at
all**, because it does not merely waste time, it hands back a green tick that
means nothing. Almost every implementation of this is shipped on the strength
of its authors reading the code and agreeing it looks right. That is not
evidence.

So `bench/impact_eval.py` proves it by mutation: it damages a function on
purpose, asks this module which tests to run, runs *only* those, and checks
that they go red. A selector that lets a mutant live has been caught lying,
and the number that comes out is a recall, not an opinion.

Two deliberate conservative choices, both because the cost of a miss is not
symmetric with the cost of running a few extra tests:

  A module nobody can resolve pulls in everything. If an import cannot be
  traced -- a dynamic import, a name this cannot follow -- the answer is the
  whole suite, not a guess.

  A change to a test file selects that test file, obviously, but a change to
  a *conftest* or a shared helper selects every test that could load it.
"""

import ast
import os
import re

TEST_PREFIXES = ("test_",)
TEST_DIRS = ("tests", "test")


def _module_name(path, root):
    """Dotted name for a file inside the project, or None if it is outside."""
    try:
        relative = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:
        return None
    if relative.startswith(".."):
        return None
    relative = os.path.splitext(relative)[0]
    parts = [p for p in relative.split(os.sep) if p]
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) if parts else None


def import_names(path, root):
    """Every dotted name this file may be imported by.

    The path from the project root is one. But a project with a `src/` folder,
    or with `services/api/` on sys.path, imports `pkg.core`, not
    `src.pkg.core`; matching only the full path found no importer there and
    answered "no test is affected", the one wrong answer that looks like good
    news. So each leading folder that is not itself a package may be dropped,
    and a root that is a package adds its own name.
    """
    full = _module_name(path, root)
    if not full:
        return set()
    names = {full}
    parts = full.split(".")
    folder = os.path.abspath(root)
    if os.path.isfile(os.path.join(folder, "__init__.py")):
        prefix = full
        while os.path.isfile(os.path.join(folder, "__init__.py")):
            folder, name = os.path.split(folder)
            prefix = name + "." + prefix
        return names | {prefix}
    for i, part in enumerate(parts[:-1]):
        folder = os.path.join(folder, part)
        if os.path.isfile(os.path.join(folder, "__init__.py")):
            break
        names.add(".".join(parts[i + 1:]))
    return names


def _imports(source, own_module, is_package):
    """Every module this file imports, as dotted names.

    Relative imports are resolved against the importing module, because
    `from . import files` inside `ajna/tools/shell.py` means `ajna.tools.files`
    and a graph that records it as `files` connects nothing to anything.

    `is_package` is not a detail. For `ajna/tools/__init__.py` the module
    *is* the package, so `from . import audit` means `ajna.tools.audit`; for
    `ajna/tools/shell.py` the package is the parent. Taking the parent in
    both cases fails silently -- the edge gets recorded against a module that
    does not exist, and three real files showed a reach of zero on a map
    whose entire job is to say what depends on what. The map found it in
    itself.
    """
    found = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return found, set(), True

    if is_package:
        package = own_module or ""
    else:
        package = own_module.rsplit(".", 1)[0] \
            if own_module and "." in own_module else ""

    # An import at module level runs the moment the file is imported. One
    # inside a function runs only when that function is called. Both belong in
    # "what might break", so both are collected -- but they are kept apart,
    # because merging them makes every module reach every other one and the
    # graph stops distinguishing anything. Measured here: with them merged,
    # seven unrelated modules all reported a reach of 52 to 58 out of 68.
    direct = set()
    dynamic = False

    def visit(node, at_top):
        nonlocal dynamic
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
                if at_top:
                    direct.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package
                for _ in range(node.level - 1):
                    base = base.rsplit(".", 1)[0] if "." in base else ""
                prefix = (base + "." + node.module) if node.module else base
            else:
                prefix = node.module or ""
            if prefix:
                names = {prefix}
                for alias in node.names:
                    # `from ajna import config` -- the name may be a module.
                    names.add(prefix + "." + alias.name)
                # `|=` here would rebind, and rebinding inside a closure
                # makes the name local. Update in place.
                found.update(names)
                if at_top:
                    direct.update(names)
        elif isinstance(node, ast.Call):
            target = node.func
            name = getattr(target, "id", None) or getattr(target, "attr", None)
            if name in ("import_module", "__import__"):
                dynamic = True

        inside = at_top and not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    for child in ast.iter_child_nodes(tree):
        visit(child, True)
    return found, direct, dynamic


class Graph:
    """Who imports whom, across one project."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.modules = {}        # dotted name -> path
        self.imports = {}        # dotted name -> everything it can reach
        self.direct = {}         # dotted name -> what it imports on import
        self.dynamic = set()     # modules that import by computed name
        self.tests = set()       # dotted names that are test modules
        self.launchers = set()   # tests that run the program as a subprocess
        self.known_as = {}       # name used in an import -> {dotted names}
        self._importers = None
        self._direct_importers = None

    def scan(self, skip_dirs=(".git", "__pycache__", ".venv", "venv", "dist",
                             "node_modules", "build", ".tox")):
        for base, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(base, name)
                module = _module_name(path, self.root)
                if not module:
                    continue
                try:
                    with open(path, "rb") as fh:
                        source = fh.read().decode("utf-8", "replace")
                except OSError:
                    continue
                self.modules[module] = path
                for alias in import_names(path, self.root):
                    self.known_as.setdefault(alias, set()).add(module)
                targets, direct, dynamic = _imports(
                    source, module, name == "__init__.py")
                self.imports[module] = targets
                self.direct[module] = direct
                if dynamic:
                    self.dynamic.add(module)
                if _looks_like_a_test(path, name):
                    self.tests.add(module)
                    if _launches_a_process(source):
                        self.launchers.add(module)
        return self

    def importers(self, direct_only=False):
        """Reverse edges: module -> everything that imports it.

        `direct_only` uses just the module-level imports -- what actually runs
        when a file is imported, rather than everything any of its functions
        might reach. Test selection wants the full graph and will not use
        this; a map of the project wants this one, because the full graph
        says everything touches everything.
        """
        cached = self._direct_importers if direct_only else self._importers
        if cached is not None:
            return cached
        reverse = {}
        source = self.direct if direct_only else self.imports
        for module, targets in source.items():
            for target in targets:
                # An import of `ajna.tools.files` also depends on `ajna.tools`
                # and `ajna`, because importing a submodule runs its parents.
                parts = target.split(".")
                for size in range(1, len(parts) + 1):
                    candidate = ".".join(parts[:size])
                    for real in self.known_as.get(candidate, ()):
                        reverse.setdefault(real, set()).add(module)
        if direct_only:
            self._direct_importers = reverse
        else:
            self._importers = reverse
        return reverse

    def dependents(self, module, direct_only=False):
        """Everything that reaches `module`, transitively, including itself."""
        reverse = self.importers(direct_only)
        seen = {module}
        stack = [module]
        while stack:
            current = stack.pop()
            for importer in reverse.get(current, ()):
                if importer not in seen:
                    seen.add(importer)
                    stack.append(importer)
        return seen

    def tests_for(self, paths):
        """Test modules in the blast radius of these changed files.

        Returns (tests, reason). `reason` is None when the answer is precise
        and a sentence when the whole suite is being returned instead, because
        a caller that is about to run everything deserves to know why.
        """
        changed = []
        for path in paths:
            # A caller naturally passes what it has: a path relative to the
            # project, not to wherever the process happens to be standing.
            # Resolving against the cwd made every relative path look like a
            # file outside the project, which fell back to the whole suite --
            # correct, useless, and silent.
            if not os.path.isabs(path):
                path = os.path.join(self.root, path)
            module = _module_name(path, self.root)
            if module is None or module not in self.modules:
                return set(self.tests), (
                    "%s is not a Python module in this project, so nothing "
                    "can be ruled out" % os.path.basename(path))
            changed.append(module)

        if not changed:
            return set(), None

        # A module that imports by computed name can reach anywhere, and
        # nothing in this file can see where.
        for module in changed:
            if module in self.dynamic:
                return set(self.tests), (
                    "%s imports by computed name, so its reach cannot be "
                    "traced" % module)

        # Anything that imports by computed name may be importing this.
        reached = set()
        for module in set(changed) | self.dynamic:
            reached |= self.dependents(module)
        # pytest loads conftest.py for every test beside or below it, without
        # any test importing it.
        for module in list(reached):
            path = self.modules[module]
            if os.path.basename(path) == "conftest.py":
                below = os.path.dirname(path) + os.sep
                reached |= {t for t in self.tests if self.modules[t].startswith(below)}
        selected = {t for t in self.tests if t in reached}

        # A test that starts the program in another process is invisible to
        # an import graph: nothing in its source imports the module it
        # exercises. Measured -- `bench/impact_eval.py` broke `config.save`,
        # the suite caught it and the selection did not, because the two
        # tests that would have noticed launch a subprocess and shell out.
        # They are added to every selection, which is the same conservative
        # rule already applied to imports by computed name.
        return selected | self.launchers, None


LAUNCHES = re.compile(r"subprocess|Popen|os\.(?:system|spawn|popen)|pty\.spawn")


def _launches_a_process(source):
    """Does this test run something in another process?

    Crude on purpose. A false positive costs one extra test module in every
    selection; a false negative costs a green tick that means nothing.
    """
    return bool(LAUNCHES.search(source))


def _looks_like_a_test(path, name):
    # Both spellings pytest collects by default.
    return name.startswith(TEST_PREFIXES) or name.endswith("_test.py")


def blast_radius(root, changed_paths):
    """Convenience: scan and answer in one call."""
    return Graph(root).scan().tests_for(changed_paths)
