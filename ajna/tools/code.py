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
        ctx.read_files.setdefault(target, os.path.getmtime(target))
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

    planned = []          # (target, old text, new text or None, style, notes, dest)
    try:
        for change in changes:
            target = ctx.resolve(change.path)
            if change.action == "add":
                if os.path.exists(target):
                    raise PatchError("%s already exists; patch it instead of adding it" % change.path)
                planned.append((target, "", "\n".join(change.content) + "\n", None, [], None))
                continue
            if not os.path.isfile(target):
                raise PatchError("%s does not exist" % change.path)
            text, style, error = _read_text(target)
            if error:
                raise PatchError("cannot read %s: %s" % (change.path, error))
            if target in ctx.read_files and os.path.getmtime(target) > ctx.read_files[target] + 0.001:
                raise PatchError("%s changed on disk since it was read; read it again" % change.path)
            if change.action == "delete":
                planned.append((target, text, None, style, [], None))
                continue
            new, notes = apply_hunks(text, change) if change.hunks else (text, [])
            dest = ctx.resolve(change.new_path) if change.new_path else None
            planned.append((target, text, new, style, notes, dest))
    except PatchError as exc:
        return Result.fail(str(exc) + " Nothing was changed.")

    preview = "\n".join(
        ui.diff(old, new or "", ctx.rel(dest or target)) if new is not None
        else ui.c("  delete %s" % ctx.rel(target), "bred")
        for target, old, new, _s, _n, dest in planned)
    names = ", ".join(sorted({ctx.rel(p[0]) for p in planned}))
    if not ctx.permit("write", names, preview):
        return Result.fail("user declined the patch")

    from .fileops import _trash
    report, broke = [], False
    for target, old, new, style, notes, dest in planned:
        if ctx.checkpoint:
            ctx.checkpoint.record(target, "patch")
            if dest:
                ctx.checkpoint.record(dest, "patch")
        if new is None:
            _trash(target)
            report.append("deleted %s (in the trash)" % ctx.rel(target))
            continue
        out = dest or target
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        _write_text(out, new, style or Style(newline=os.linesep))
        if dest and dest != target:
            os.remove(target)
        ctx.read_files[out] = os.path.getmtime(out)
        problem = repair.validate_syntax(out, new)
        line = "%s %s%s" % ("created" if not old and not style else "patched", ctx.rel(out),
                            " (%s)" % "; ".join(notes) if notes else "")
        if problem:
            broke = True
            line += " -- BROKEN: " + problem
        report.append(line)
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


class _Spans:
    """(line, col, end) of every token to rename in one file."""

    def __init__(self, source, tree, name, local_names, module_aliases):
        self.lines = source.splitlines(True)
        self.name = name
        self.spans = set()
        self._walk(tree.body, set(local_names), module_aliases, shadowed=False)

    def _chars(self, lineno, col):
        """ast columns count UTF-8 bytes; a line with an accent or Hindi
        before the name would otherwise be cut in the wrong place."""
        line = self.lines[lineno - 1] if 0 < lineno <= len(self.lines) else ""
        return len(line.encode("utf-8")[:col].decode("utf-8", "replace"))

    def _add_bytes(self, lineno, start, end):
        self.spans.add((lineno, self._chars(lineno, start), self._chars(lineno, end)))

    def _add_word(self, lineno, start_col, word):
        line = self.lines[lineno - 1] if 0 < lineno <= len(self.lines) else ""
        m = re.compile(r"\b%s\b" % re.escape(word)).search(line, self._chars(lineno, start_col))
        if m:
            self.spans.add((lineno, m.start(), m.end()))

    def _walk(self, body, names, aliases, shadowed):
        for node in body:
            self._visit(node, names, aliases, shadowed)

    def _visit(self, node, names, aliases, shadowed):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in names and not shadowed:
                self._add_word(node.lineno, node.col_offset, node.name)
            for d in node.decorator_list:
                self._visit(d, names, aliases, shadowed)
            if isinstance(node, ast.ClassDef):
                for b in node.bases + [k.value for k in node.keywords]:
                    self._visit(b, names, aliases, shadowed)
                # Class bodies do not hide module names from methods.
                self._walk(node.body, names, aliases, shadowed)
                return
            args = node.args
            for default in args.defaults + [d for d in args.kw_defaults if d is not None]:
                self._visit(default, names, aliases, shadowed)
            params = {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}
            params |= {a.arg for a in (args.vararg, args.kwarg) if a}
            assigned = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)
                        and isinstance(n.ctx, ast.Store)}
            declared_global = {g for n in ast.walk(node) if isinstance(n, ast.Global) for g in n.names}
            hides = bool(names & (params | (assigned - declared_global)))
            self._walk(node.body, names, aliases, shadowed or hides)
            return
        if isinstance(node, ast.Lambda):
            params = {a.arg for a in node.args.args}
            self._visit(node.body, names, aliases, shadowed or bool(names & params))
            return
        if isinstance(node, ast.Name):
            if node.id in names and not shadowed:
                self._add_bytes(node.lineno, node.col_offset, node.end_col_offset)
            return
        if isinstance(node, ast.Attribute):
            dotted = _dotted(node.value)
            if node.attr == self.name and dotted and dotted in aliases:
                end = node.end_col_offset
                self._add_bytes(node.end_lineno, end - len(self.name.encode("utf-8")), end)
            self._visit(node.value, names, aliases, shadowed)
            return
        for child in ast.iter_child_nodes(node):
            self._visit(child, names, aliases, shadowed)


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
    sources, trees = {}, {}
    for path in _py_files(root):
        try:
            with open(path, encoding="utf-8") as fh:
                sources[path] = fh.read()
            trees[path] = ast.parse(sources[path], path)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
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
    home_module = _module_of(home, root)
    clashes = [os.path.relpath(p, root) for p, t in trees.items()
               if p == home and _defines(t, new)]
    if clashes:
        raise ValueError("%s already defines %r" % (clashes[0], new))

    results, notes = {}, []
    for path, tree in trees.items():
        source = sources[path]
        mod = _module_of(path, root)
        local = {old} if path == home else set()
        aliases = set()
        import_spans = set()
        src_lines = source.splitlines()
        own = (mod or "") + ".__init__" if path.endswith("__init__.py") else mod
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                origin = _resolve_from(node, own)
                for alias in node.names:
                    if origin == home_module and alias.name == old:
                        span = _import_name_span(src_lines, node, old)
                        if span:
                            import_spans.add(span)
                        if not alias.asname:
                            local.add(old)
                    elif origin and "%s.%s" % (origin, alias.name) == home_module:
                        aliases.add(alias.asname or alias.name)   # from pkg import mod
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == home_module:
                        aliases.add(alias.asname or alias.name)
        if not local and not aliases and not import_spans:
            continue
        spans = _Spans(source, tree, old, local, aliases).spans | import_spans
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
        lines = source.splitlines(True)
        for ln, a, b in sorted(spans, reverse=True):
            line = lines[ln - 1]
            if line[a:b] == old:
                lines[ln - 1] = line[:a] + new + line[b:]
        results[path] = "".join(lines)
    # Mentions in strings and comments are not renamed; say where they are.
    pattern = re.compile(r"\b%s\b" % re.escape(old))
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
        with open(p, encoding="utf-8") as fh:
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
        out, err = _git(ctx, ["status", "--porcelain=v1", "--untracked-files=normal"])
        if err:
            return Result.fail("give paths (%s)" % err)
        paths = [l[3:].split(" -> ")[-1].strip('"') for l in out.splitlines() if l.strip()]
        paths = [p for p in paths if p.endswith(".py")]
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
