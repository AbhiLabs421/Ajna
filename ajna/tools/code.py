"""Tools that understand code as structure, not as text.

outline   a file's classes and functions with their line ranges, so a
          2,000-line file costs 40 lines of context to navigate instead of
          2,000 to read. The one tool here in the core set, because it saves
          more tokens than its schema costs.
patch     apply a unified diff, or the "*** Begin Patch" format some models
          are trained to write, to several files at once. All hunks are
          located before anything is written; if one does not fit, nothing
          changes.
rename    rename a Python function, class or module-level name everywhere it
          is used, by walking the syntax tree: imports, `module.name`,
          `__all__`, and not a local variable that happens to share the name.
          A text replace gets both of those wrong.
impact    which test files a change can break, from the import graph, so the
          agent runs those instead of the whole suite or none of it.
"""

import ast
import os
import re

from . import SKIP_DIRS, Result, register
from .. import repair, ui

MAX_OUTLINE_FILES = 200


# --- outline ---------------------------------------------------------------------

def _signature(node):
    try:
        return "(%s)" % ast.unparse(node.args)
    except AttributeError:                       # Python 3.8 has no unparse
        names = [a.arg for a in node.args.posonlyargs + node.args.args]
        if node.args.vararg:
            names.append("*" + node.args.vararg.arg)
        names += [a.arg for a in node.args.kwonlyargs]
        if node.args.kwarg:
            names.append("**" + node.args.kwarg.arg)
        return "(%s)" % ", ".join(names)


def _decorators(node):
    out = []
    for d in getattr(node, "decorator_list", []):
        target = d.func if isinstance(d, ast.Call) else d
        try:
            text = ast.unparse(d)
            if len(text) > 60:          # @register("x", """...30 lines...""")
                text = ast.unparse(target) + "(...)"
        except AttributeError:
            text = getattr(target, "id", getattr(target, "attr", "?"))
            if isinstance(d, ast.Call):
                text += "(...)"
        out.append("@" + text)
    return " ".join(out)


def python_outline(source, depth=2):
    """[(indent, start, end, text)] for classes, functions and constants."""
    tree = ast.parse(source)
    rows = []

    def visit(body, level):
        for node in body:
            end = getattr(node, "end_lineno", node.lineno)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                text = "%s %s%s" % (kind, node.name, _signature(node))
                deco = _decorators(node)
                rows.append((level, node.lineno, end, text + ("   " + deco if deco else "")))
                if level + 1 < depth:
                    visit(node.body, level + 1)
            elif isinstance(node, ast.ClassDef):
                bases = []
                for b in node.bases:
                    try:
                        bases.append(ast.unparse(b))
                    except AttributeError:
                        bases.append(getattr(b, "id", "?"))
                rows.append((level, node.lineno, end, "class %s%s" % (
                    node.name, "(%s)" % ", ".join(bases) if bases else "")))
                if level + 1 <= depth:
                    visit(node.body, level + 1)
            elif level == 0 and isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = [t.id for t in targets if isinstance(t, ast.Name)
                         and (t.id.isupper() or t.id in ("__all__", "app", "router"))]
                if names:
                    rows.append((level, node.lineno, end, ", ".join(names) + " = ..."))
            elif isinstance(node, (ast.If, ast.Try)) and level == 0:
                # `if __name__ == "__main__":` and try/except-import blocks.
                inner = list(node.body) + [n for h in getattr(node, "handlers", []) for n in h.body]
                inner += list(getattr(node, "orelse", []))
                visit(inner, level)

    visit(tree.body, 0)
    return rows


def _outline_file(path, rel, depth):
    with open(path, "rb") as fh:
        source = fh.read(4 * 1024 * 1024).decode("utf-8", "replace")
    total = source.count("\n") + 1
    if path.endswith((".py", ".pyw", ".pyi")):
        try:
            rows = python_outline(source, depth)
        except SyntaxError as exc:
            return "%s (%d lines): does not parse (line %s: %s)" % (rel, total, exc.lineno, exc.msg)
    else:
        from .. import langs
        if not langs.language_for(path):
            return None
        rows = [(1 if s["k"] == "method" else 0, s["l"], None,
                 "%s %s%s" % (s["k"], s["n"].split(".")[-1], s["s"]))
                for s in langs.extract(source, path, "m") if s["k"] != "module"]
    lines = ["%s (%d lines)" % (rel, total)]
    for level, start, end, text in rows:
        span = "L%d-%d" % (start, end) if end and end != start else "L%d" % start
        lines.append("  %s%-10s %s" % ("  " * level, span, text))
    if len(lines) == 1:
        lines.append("  (no classes or functions)")
    return "\n".join(lines)


@register(
    "outline",
    """
    The structure of a file: classes, functions and methods with their line
    ranges and signatures. Read this first for any file over ~200 lines, then
    `read` only the lines you need with offset/limit. Given a folder, outlines
    every source file in it (top level only).
    """,
    {"path": {"type": "string", "description": "A file or folder."},
     "depth": {"type": "integer", "description": "Nesting to show (default 2: methods of classes)."}},
    required=["path"],
    summary=lambda a: "outline %s" % a.get("path", "?"),
)
def outline(ctx, path, depth=2):
    target = ctx.resolve(path)
    if not os.path.exists(target):
        return Result.fail("%s does not exist" % ctx.rel(target))
    try:
        depth = max(1, min(int(depth or 2), 4))
    except (TypeError, ValueError):
        depth = 2
    if os.path.isfile(target):
        try:
            text = _outline_file(target, ctx.rel(target), depth)
        except OSError as exc:
            return Result.fail(str(exc))
        if text is None:
            return Result.fail("%s is not a source file outline understands; use read"
                               % ctx.rel(target))
        return Result(text, display=ui.c("  %d entries" % (text.count("\n")), "grey"))
    parts = []
    count = 0
    for base, dirs, names in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(names):
            full = os.path.join(base, name)
            try:
                text = _outline_file(full, ctx.rel(full), 1)
            except OSError:
                continue
            if text:
                parts.append(text)
                count += 1
            if count >= MAX_OUTLINE_FILES:
                parts.append("... more files; outline a subfolder")
                return Result("\n\n".join(parts))
    return Result("\n\n".join(parts) or "No source files here.",
                  display=ui.c("  %d files" % count, "grey"))


# --- patch -------------------------------------------------------------------------

class PatchError(Exception):
    pass


class FileChange:
    __slots__ = ("path", "action", "hunks", "new_path", "content")

    def __init__(self, path, action):
        self.path, self.action = path, action      # update | add | delete
        self.hunks = []                            # [(hint line, [(tag, text)])]
        self.new_path = None
        self.content = []


def _strip_prefix(path):
    path = path.strip().split("\t")[0].strip('"')
    if path.startswith(("a/", "b/")):
        path = path[2:]
    return path


def parse_patch(text):
    """Unified diffs and the *** Begin Patch format, into FileChanges."""
    lines = text.replace("\r\n", "\n").split("\n")
    if any(l.startswith("*** Begin Patch") for l in lines[:5]) or any(
            l.startswith(("*** Update File:", "*** Add File:", "*** Delete File:")) for l in lines):
        return _parse_codex(lines)
    return _parse_unified(lines)


def _parse_codex(lines):
    changes, current, hunk = [], None, None
    for line in lines:
        if line.startswith(("*** Begin Patch", "*** End Patch", "*** End of File")):
            continue
        m = re.match(r"^\*\*\* (Update|Add|Delete) File: (.+)$", line)
        if m:
            current = FileChange(m.group(2).strip(), m.group(1).lower())
            changes.append(current)
            hunk = None
            continue
        m = re.match(r"^\*\*\* Move to: (.+)$", line)
        if m and current:
            current.new_path = m.group(1).strip()
            continue
        if current is None:
            continue
        if current.action == "add":
            if line.startswith("+"):
                current.content.append(line[1:])
            continue
        if line.startswith("@@"):
            hunk = (0, [])
            current.hunks.append(hunk)
            hint = line[2:].strip()
            if hint and not hint.startswith("-"):
                hunk[1].append(("@", hint))          # a line known to be above the change
            continue
        if line[:1] in (" ", "-", "+"):
            if hunk is None:
                hunk = (0, [])
                current.hunks.append(hunk)
            hunk[1].append((line[0], line[1:]))
        elif line == "" and hunk is not None:
            hunk[1].append((" ", ""))
    return changes


def _parse_unified(lines):
    changes, current, hunk = [], None, None
    old_path = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            old_path = _strip_prefix(line[4:])
            new_path = _strip_prefix(lines[i + 1][4:])
            if old_path == "/dev/null":
                current = FileChange(new_path, "add")
            elif new_path == "/dev/null":
                current = FileChange(old_path, "delete")
            else:
                current = FileChange(old_path, "update")
                if new_path != old_path:
                    current.new_path = new_path
            changes.append(current)
            hunk = None
            i += 2
            continue
        m = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if m and current is not None:
            hunk = (int(m.group(1)), [])
            current.hunks.append(hunk)
        elif current is not None and hunk is not None and line[:1] in (" ", "-", "+"):
            if current.action == "add":
                if line.startswith("+"):
                    current.content.append(line[1:])
            else:
                hunk[1].append((line[0], line[1:]))
        elif current is not None and hunk is not None and line == "" and i < len(lines) - 1:
            hunk[1].append((" ", ""))
        i += 1
    if not changes:
        raise PatchError("no file changes found: expected a unified diff (--- / +++ / @@) "
                         "or *** Begin Patch")
    return changes


def _find(lines, block, hint, start_at=0):
    """Index where `block` occurs in `lines`, nearest the hint. Exact first,
    then ignoring trailing whitespace, then ignoring indentation (unique only)."""
    n = len(block)
    if n == 0:
        return max(0, min(hint - 1, len(lines))) if hint else len(lines), "exact"
    for mode, norm in (("exact", lambda s: s), ("trailing space", str.rstrip),
                       ("indentation", str.strip)):
        target = [norm(b) for b in block]
        hits = [i for i in range(start_at, len(lines) - n + 1)
                if norm(lines[i]) == target[0] and [norm(x) for x in lines[i:i + n]] == target]
        if hits:
            if mode == "indentation" and len(hits) > 1:
                continue
            return min(hits, key=lambda i: abs(i - (hint - 1))) if hint else hits[0], mode
    return None, None


def apply_hunks(text, change):
    lines = text.split("\n")
    edits = []
    notes = []
    for number, (hint, body) in enumerate(change.hunks, 1):
        anchor = [t for tag, t in body if tag == "@"]
        old = [t for tag, t in body if tag in (" ", "-")]
        new = [t for tag, t in body if tag in (" ", "+")]
        # Trailing blank context lines are often an artefact of how the diff
        # was pasted; drop them if the block does not fit with them.
        start = 0
        if anchor:
            a_idx, _m = _find(lines, [anchor[0]], 0)
            if a_idx is not None:
                start = a_idx
        index, mode = _find(lines, old, hint, start)
        while index is None and old and old[-1].strip() == "" and new and new[-1].strip() == "":
            old, new = old[:-1], new[:-1]
            index, mode = _find(lines, old, hint, start)
        if index is None:
            first = next((o for o in old if o.strip()), "")
            raise PatchError("hunk %d of %s does not match the file: its lines starting "
                             "%r were not found. Read the file and make the patch "
                             "from what is there now." % (number, change.path, first[:80]))
        if mode != "exact":
            notes.append("hunk %d matched ignoring %s" % (number, mode))
        edits.append((index, len(old), new))
    edits.sort()
    for (a, alen, _n), (b, _blen, _m) in zip(edits, edits[1:]):
        if a + alen > b:
            raise PatchError("two hunks of %s change the same lines" % change.path)
    for index, length, new in reversed(edits):
        lines[index:index + length] = new
    return "\n".join(lines), notes


@register(
    "patch",
    """
    Apply a patch to one or more files at once: a unified diff (--- a/x,
    +++ b/x, @@ hunks) or the *** Begin Patch / *** Update File: format.
    Every hunk is located before anything is written; if one does not match
    the file, nothing changes and the reply says which. Files can also be
    added, deleted (to the trash) or moved.
    """,
    {"patch": {"type": "string", "description": "The patch text."}},
    required=["patch"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "patch (%d files)" % max(1, len(re.findall(
        r"^(?:\+\+\+ |\*\*\* (?:Update|Add|Delete) File:)", a.get("patch") or "", re.M))),
)
def patch(ctx, patch):
    from .files import Style, _read_text, _write_text
    try:
        changes = parse_patch(patch or "")
    except PatchError as exc:
        return Result.fail(str(exc))

    from .fileops import _protected, _trash

    def locate(path):
        target = ctx.resolve(path)
        if not ctx.inside(target) or _protected(ctx, target):
            raise PatchError("%s is outside the workspace (or inside .git)." % path)
        return target

    # target -> {old, new, style, notes, dest}. One entry per file: a patch may
    # come back to the same file, and its second part applies to the result of
    # the first.
    plan = {}
    try:
        for change in changes:
            target = locate(change.path)
            if change.action == "add":
                if os.path.exists(target) or target in plan:
                    raise PatchError("%s already exists; patch it instead of adding it." % change.path)
                plan[target] = {"old": None, "new": "\n".join(change.content) + "\n",
                                "style": Style(newline=os.linesep), "notes": [], "dest": None}
                continue
            step = plan.get(target)
            if step is None:
                if not os.path.isfile(target):
                    raise PatchError("%s does not exist." % change.path)
                text, style, error = _read_text(target)
                if error:
                    raise PatchError("cannot read %s: %s." % (change.path, error))
                if os.path.getmtime(target) > ctx.read_files.get(target, float("inf")) + 0.001:
                    raise PatchError("%s changed on disk since it was read; read it again." % change.path)
                step = plan[target] = {"old": text, "new": text, "style": style, "notes": [], "dest": None}
            if step["new"] is None:
                raise PatchError("%s is deleted and changed in the same patch." % change.path)
            if change.action == "delete":
                step["new"] = None
                continue
            step["new"], notes = apply_hunks(step["new"], change)
            step["notes"] += notes
            if change.new_path:
                dest = locate(change.new_path)
                if dest != target:
                    if os.path.exists(dest) or dest in plan:
                        raise PatchError("cannot move %s: %s already exists." % (change.path, change.new_path))
                    step["dest"] = dest
    except PatchError as exc:
        return Result.fail(str(exc) + " Nothing was changed.")

    preview = "\n".join(
        ui.c("  delete %s" % ctx.rel(t), "bred") if p["new"] is None
        else ui.diff(p["old"] or "", p["new"], ctx.rel(p["dest"] or t)) for t, p in plan.items())
    if not ctx.permit("write", ", ".join(ctx.rel(t) for t in plan), preview):
        return Result.fail("user declined the patch")

    report, broke, done = [], False, []
    try:
        for target, p in plan.items():
            out = p["dest"] or target
            if ctx.checkpoint:
                for path in {target, out}:
                    ctx.checkpoint.record(path, "patch")
            if p["new"] is None:
                _trash(target)
                done.append((target, p))
                report.append("deleted %s (in the trash)" % ctx.rel(target))
                continue
            os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
            done.append((target, p))
            _write_text(out, p["new"], p["style"])
            if out != target:
                os.remove(target)
            ctx.read_files[out] = os.path.getmtime(out)
            problem = repair.validate_syntax(out, p["new"])
            line = "%s %s%s" % ("created" if p["old"] is None else "patched", ctx.rel(out),
                                " (%s)" % "; ".join(p["notes"]) if p["notes"] else "")
            if problem:
                broke = True
                line += " -- BROKEN: " + problem
            report.append(line)
    except OSError as exc:
        # A full disk or a locked file part-way: put back what was written.
        for target, p in reversed(done):
            for path in {target, p["dest"] or target}:
                if path != target or p["old"] is None:
                    if os.path.exists(path):
                        os.remove(path)
            if p["old"] is not None:
                _write_text(target, p["old"], p["style"])
        return Result.fail("could not write the patch: %s. The files were put back." % exc)
    return Result("\n".join(report), error=broke,
                  display=ui.c("  " + "; ".join(report)[:200], "bred" if broke else "grey"))


# --- rename ------------------------------------------------------------------------

def _py_files(root):
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(names):
            if name.endswith((".py", ".pyw", ".pyi")):
                yield os.path.join(base, name)


def _defines(tree, name):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return True
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                return True
    return False


def _module_of(path, root):
    from ..impact import _module_name
    return _module_name(path, root)


def _resolve_from(node, module_of_file):
    """The absolute module an ImportFrom refers to."""
    if not node.level:
        return node.module or ""
    parts = (module_of_file or "").split(".")
    base = parts[:len(parts) - node.level] if node.level <= len(parts) else []
    return ".".join([p for p in base if p] + ([node.module] if node.module else []))


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _params(args):
    found = {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}
    return found | {a.arg for a in (args.vararg, args.kwarg) if a}


def _binds(body, name, is_symbol):
    """Does this scope give `name` a meaning of its own? Nested functions and
    comprehensions are other scopes; `is_symbol(import_node)` says an import
    brings in the very thing being renamed, which is not a new meaning."""
    stack, bound = list(body), False
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Global) and name in node.names:
            return False
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound = bound or node.name == name
            continue
        if isinstance(node, (ast.Lambda,) + _COMPREHENSIONS):
            continue
        if isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load):
            bound = True
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            bound = True
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and not is_symbol(node):
            bound = bound or any((a.asname or a.name.split(".")[0]) == name for a in node.names)
        stack.extend(ast.iter_child_nodes(node))
    return bound


class _Spans:
    """(line, start, end) of every token to rename in one file.

    `here` is whether the name means something else in the current scope,
    `inner` whether it does for functions nested in it. They differ in one
    place: a class body. A method or class attribute called `parse` is not
    the module's `parse`, but code inside the methods still sees the module's.
    """

    def __init__(self, lines, tree, name, known, aliases, is_symbol):
        self.lines, self.name, self.aliases = lines, name, aliases
        self.is_symbol = is_symbol
        self.spans = set()
        for node in tree.body:
            self._visit(node, not known, not known, True)

    def _chars(self, lineno, col):
        """ast columns count UTF-8 bytes; a line with an accent or Hindi
        before the name would otherwise be cut in the wrong place."""
        return len(self.lines[lineno - 1].encode("utf-8")[:col].decode("utf-8", "replace"))

    def _add(self, lineno, start, end):
        a, b = self._chars(lineno, start), self._chars(lineno, end)
        if self.lines[lineno - 1][a:b] == self.name:
            self.spans.add((lineno, a, b))
            return True
        return False

    def _add_word(self, lineno, col):
        m = re.compile(r"\b%s\b" % re.escape(self.name)).search(
            self.lines[lineno - 1], self._chars(lineno, col))
        if m:
            self.spans.add((lineno, m.start(), m.end()))

    def _add_in_fstring(self, node):
        """Before Python 3.12 the positions of names inside an f-string are
        wrong, so they are found by their braces instead."""
        for ln in range(node.lineno, node.end_lineno + 1):
            line = self.lines[ln - 1]
            for m in re.finditer(r"\b%s\b" % re.escape(self.name), line):
                before = line[:m.start()]
                if before.rfind("{") > before.rfind("}") and not before.endswith("."):
                    self.spans.add((ln, m.start(), m.end()))

    def _all(self, nodes, here, inner):
        for node in nodes:
            if node is not None:
                self._visit(node, here, inner)

    def _visit(self, node, here, inner, module=False):
        name = self.name
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == name and module and not here:
                # A decorated def starts at its own line, below the decorators.
                self._add_word(node.lineno, node.col_offset)
            self._all(node.decorator_list, here, inner)
        if isinstance(node, ast.ClassDef):
            self._all(node.bases + [k.value for k in node.keywords], here, inner)
            self._all(node.body, inner or _binds(node.body, name, self.is_symbol), inner)
        elif isinstance(node, _SCOPES):
            args = node.args
            every = args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]
            self._all(args.defaults + args.kw_defaults + [a.annotation for a in every if a]
                      + [getattr(node, "returns", None)], here, inner)
            body = node.body if isinstance(node.body, list) else [node.body]
            hidden = inner or name in _params(args) or _binds(body, name, self.is_symbol)
            self._all(body, hidden, hidden)
        elif isinstance(node, _COMPREHENSIONS):
            targets = {n.id for g in node.generators for n in ast.walk(g.target)
                       if isinstance(n, ast.Name)}
            self._visit(node.generators[0].iter, here, inner)
            hidden = inner or name in targets
            for i, g in enumerate(node.generators):
                self._all(([] if i == 0 else [g.iter]) + [g.target] + g.ifs, hidden, hidden)
            self._all([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt],
                      hidden, hidden)
        elif isinstance(node, ast.JoinedStr):
            before = set(self.spans)
            uses = [n for n in ast.walk(node) if isinstance(n, ast.Name) and n.id == name]
            for child in ast.iter_child_nodes(node):
                self._visit(child, here, inner)
            if uses and not here and self.spans == before:
                self._add_in_fstring(node)
        elif isinstance(node, ast.Global):
            if name in node.names:
                self._add_word(node.lineno, node.col_offset)
        elif isinstance(node, ast.Name):
            if node.id == name and not here:
                self._add(node.lineno, node.col_offset, node.end_col_offset)
        else:
            if isinstance(node, ast.Attribute) and node.attr == name \
                    and _dotted(node.value) in self.aliases:
                self._add(node.end_lineno, node.end_col_offset - len(name), node.end_col_offset)
            for child in ast.iter_child_nodes(node):
                self._visit(child, here, inner, module and isinstance(node, (ast.If, ast.Try)))


def _uses_identifier(tree, name):
    """Is `name` already an identifier here (not counting attributes)?"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name:
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return True
        if isinstance(node, ast.arg) and node.arg == name:
            return True
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
                (a.asname or a.name) == name for a in node.names):
            return True
    return False


def _import_name_span(lines, node, name):
    """(line, start, end) of `name` among the imported names of a
    `from x import ...` statement, which may span lines."""
    pattern = re.compile(r"\b%s\b" % re.escape(name))
    for ln in range(node.lineno, (getattr(node, "end_lineno", None) or node.lineno) + 1):
        line = lines[ln - 1]
        start = 0
        if ln == node.lineno:
            at = re.search(r"\bimport\b", line)
            if not at:
                continue
            start = at.end()
        m = pattern.search(line, start)
        if m:
            return (ln, m.start(), m.end())
    return None


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def plan_rename(root, old, new, defining=None):
    """{path: new source} for renaming top-level `old` to `new`, plus notes."""
    if not re.match(r"^[A-Za-z_]\w*$", old or "") or not re.match(r"^[A-Za-z_]\w*$", new or ""):
        raise ValueError("old and new must be Python identifiers")
    import keyword
    if keyword.iskeyword(new):
        raise ValueError("%r is a Python keyword" % new)
    sources, trees, unread = {}, {}, []
    word = re.compile(r"\b%s\b" % re.escape(old))
    for path in _py_files(root):
        text = ""
        try:
            with open(path, encoding="utf-8-sig") as fh:
                text = fh.read()
            trees[path] = ast.parse(text, path)
            sources[path] = text
        except (OSError, SyntaxError, ValueError):
            if word.search(text):
                unread.append(path)
    if defining:
        if defining not in trees or not _defines(trees[defining], old):
            raise ValueError("%s does not define %r at its top level" % (defining, old))
        homes = [defining]
    else:
        homes = [p for p, t in trees.items() if _defines(t, old)]
        if not homes:
            raise ValueError("no Python file here defines %r at its top level (functions, "
                             "classes and module variables can be renamed)" % old)
        if len(homes) > 1:
            raise ValueError("%r is defined in several files: %s. Pass `path` to say which."
                             % (old, ", ".join(os.path.relpath(h, root) for h in homes)))
    home = homes[0]
    from ..impact import import_names
    home_modules = import_names(home, root)
    results = {}
    notes = ["%s mentions %r but does not parse, so it was skipped"
             % (os.path.relpath(p, root), old) for p in unread]
    for path, tree in trees.items():
        source = sources[path]
        mod = _module_of(path, root)
        local = {old} if path == home else set()
        aliases = set()
        import_spans = set()
        # Split on newlines only: splitlines() also breaks at form feeds, which
        # the parser does not count as lines.
        src_lines = source.split("\n")

        def is_symbol(node, own=None):
            return isinstance(node, ast.ImportFrom) and _resolve_from(node, own) in home_modules
        own = (mod or "") + ".__init__" if path.endswith("__init__.py") else mod
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                origin = _resolve_from(node, own)
                for alias in node.names:
                    if origin in home_modules and alias.name == "*":
                        local.add(old)
                    elif origin in home_modules and alias.name == old:
                        span = _import_name_span(src_lines, node, old)
                        if span:
                            import_spans.add(span)
                        if not alias.asname:
                            local.add(old)
                    elif origin and "%s.%s" % (origin, alias.name) in home_modules:
                        aliases.add(alias.asname or alias.name)   # from pkg import mod
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in home_modules:
                        aliases.add(alias.asname or alias.name)
        if not local and not aliases and not import_spans:
            continue
        spans = _Spans(src_lines, tree, old, old in local, aliases,
                       lambda n, own=own: is_symbol(n, own)).spans | import_spans
        # __all__ = ["old"] in the defining module, and in any module that
        # re-exports it (a package __init__ usually does).
        if path == home or old in local:
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__"
                                                         for t in node.targets):
                    for elt in getattr(node.value, "elts", []):
                        if isinstance(elt, ast.Constant) and elt.value == old:
                            spans.add((elt.lineno, elt.col_offset + 1, elt.end_col_offset - 1))
        if not spans:
            continue
        if _uses_identifier(tree, new):
            raise ValueError("%s already uses the name %r; renaming would mix the two up"
                             % (os.path.relpath(path, root), new))
        for ln, a, b in sorted(spans, reverse=True):
            line = src_lines[ln - 1]
            if line[a:b] == old:
                src_lines[ln - 1] = line[:a] + new + line[b:]
        results[path] = "\n".join(src_lines)
    # Mentions in strings and comments are not renamed; say where they are.
    pattern = word
    for path, text in results.items():
        for i, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                notes.append("%s:%d still says %r (a string, comment or another object's "
                             "attribute; check it)" % (os.path.relpath(path, root), i, old))
    return results, notes


@register(
    "rename",
    """
    Rename a Python function, class or module-level variable everywhere it is
    used: its definition, `from m import name`, `m.name`, calls and
    `__all__`. Local variables that merely share the name are left alone.
    Use this instead of edits or search-and-replace for a rename. Pass `path`
    when the name is defined in more than one file. Python only.
    """,
    {
        "old": {"type": "string", "description": "The current name."},
        "new": {"type": "string", "description": "The new name."},
        "path": {"type": "string", "description": "The file that defines it, if ambiguous."},
    },
    required=["old", "new"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "rename %s -> %s" % (a.get("old", "?"), a.get("new", "?")),
)
def rename(ctx, old, new, path=None):
    if old and (os.path.sep in old or "/" in old or os.path.exists(ctx.resolve(old))):
        return Result.fail("%r looks like a file; to rename a file use files with "
                           "action move" % old)
    defining = ctx.resolve(path) if path else None
    try:
        changed, notes = plan_rename(ctx.root, old, new, defining)
    except ValueError as exc:
        return Result.fail(str(exc))
    if not changed:
        return Result.fail("found nothing to rename")
    originals = {}
    for p in changed:
        with open(p, encoding="utf-8-sig") as fh:
            originals[p] = fh.read()
    preview = "\n".join(ui.diff(originals[p], changed[p], ctx.rel(p)) for p in sorted(changed))
    if not ctx.permit("write", ", ".join(ctx.rel(p) for p in sorted(changed)), preview):
        return Result.fail("user declined the rename")
    from .files import _read_text, _write_text
    broke = []
    for p, text in changed.items():
        _old, style, _e = _read_text(p)
        if ctx.checkpoint:
            ctx.checkpoint.record(p, "rename")
        _write_text(p, text, style)
        ctx.read_files[p] = os.path.getmtime(p)
        problem = repair.validate_syntax(p, text)
        if problem:
            broke.append("%s: %s" % (ctx.rel(p), problem))
    count = sum(len(re.findall(r"\b%s\b" % re.escape(new), changed[p])) -
                len(re.findall(r"\b%s\b" % re.escape(new), originals[p])) for p in changed)
    lines = ["Renamed %s -> %s: %d places in %d files (%s)." % (
        old, new, count, len(changed), ", ".join(ctx.rel(p) for p in sorted(changed)))]
    if notes:
        lines.append("Not changed, check by hand:")
        lines += ["  " + n for n in notes[:30]]
    if broke:
        lines.append("BROKEN after rename: " + "; ".join(broke))
    return Result("\n".join(lines), error=bool(broke))


# --- impact ------------------------------------------------------------------------

@register(
    "impact",
    """
    Which test files a change can break, from the project's import graph
    (Python). With no `paths`, uses the files git reports as changed. Run
    the tests it lists after an edit instead of the whole suite -- or
    instead of none. Says so when it cannot narrow the answer.
    """,
    {"paths": {"type": "array", "items": {"type": "string"},
               "description": "Changed files (default: git's changed files)."}},
    summary=lambda a: "impact %s" % (", ".join(a.get("paths") or []) or "of changed files"),
)
def impact(ctx, paths=None):
    from .. import impact as impact_mod
    if isinstance(paths, str):
        paths = [paths]
    if not paths:
        from .gittool import _git
        # `status` names files from the repository root, which is wrong when
        # the workspace is a folder inside it; these two take --relative.
        new, err = _git(ctx, ["ls-files", "--others", "--exclude-standard"])
        if err:
            return Result.fail("give paths (%s)" % err)
        edited, err = _git(ctx, ["diff", "--name-only", "--relative", "HEAD"])
        if err:                                   # no commit yet
            edited, _err = _git(ctx, ["ls-files"])
        paths = sorted({p for p in (new + (edited or "")).splitlines() if p.endswith(".py")})
        if not paths:
            return Result("No changed Python files, so no tests are affected.")
    graph = impact_mod.Graph(ctx.root).scan()
    tests, reason = graph.tests_for([ctx.resolve(p) for p in paths])
    files = sorted(os.path.relpath(graph.modules[t], ctx.root).replace("\\", "/")
                   for t in tests if t in graph.modules)
    if not files:
        return Result("No test imports %s, directly or indirectly. Nothing in the suite "
                      "can catch a mistake there -- consider adding a test." % ", ".join(paths))
    head = ("Whole suite, because %s." % reason) if reason else (
        "%d of %d test files can be affected by %s:" % (len(files), len(graph.tests), ", ".join(paths)))
    command = "python -m pytest " + " ".join(files) if len(files) <= 40 else "python -m pytest"
    return Result("\n".join([head] + ["  " + f for f in files[:200]] + ["", "Run: " + command]),
                  display=ui.c("  %d test files" % len(files), "grey"))
