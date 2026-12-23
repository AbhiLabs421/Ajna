"""Search tools: glob and grep, implemented on the stdlib alone.

File reads are I/O bound, so grep fans out over a small thread pool. On a
few-thousand-file repository this stays comfortably under a second.
"""

import fnmatch
import os
import re

from . import (SKIP_DIRS, Result, exists as pathexists,
               isdir as pathisdir, isfile as pathisfile, long_safe,
               mtime as pathmtime, open_file, register, short_form,
               size as pathsize)
from .. import ui

MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_MATCHES = 300
WORKERS = 8


def _walk(root, follow_links=False):
    """Yield file paths under root, pruning noisy directories.

    Descends through the extended-length form on Windows, because scandir
    silently declines to enter a directory past 260 characters — and a search
    that skips files without saying so is worse than one that fails.
    """
    stack = [long_safe(root, force=True)]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                is_dir = entry.is_dir(follow_symlinks=follow_links)
            except OSError:
                continue
            if is_dir:
                if entry.name in SKIP_DIRS or entry.name.startswith(".") and entry.name != ".github":
                    continue
                stack.append(entry.path)
            else:
                yield short_form(entry.path)


def _match_glob(path, root, pattern):
    """Match a path against a glob, honouring ** and bare-name patterns."""
    try:
        rel = os.path.relpath(short_form(path), short_form(root))
    except ValueError:
        rel = os.path.basename(path)
    rel = rel.replace(os.sep, "/")
    if fnmatch.fnmatch(rel, pattern):
        return True
    # "**/*.py" should also match top-level "main.py"
    if pattern.startswith("**/") and fnmatch.fnmatch(rel, pattern[3:]):
        return True
    # A bare "*.py" should match at any depth, which is what users expect.
    if "/" not in pattern and fnmatch.fnmatch(os.path.basename(path), pattern):
        return True
    return False


@register(
    "glob",
    """
    Find files by name pattern, newest first. Supports ** for any depth,
    e.g. "**/*.py", "src/**/test_*.js", "Dockerfile".
    Use this to locate files; use grep to search inside them.
    """,
    {
        "pattern": {"type": "string", "description": "Glob pattern, e.g. **/*.ts"},
        "path": {"type": "string", "description": "Directory to search under (default: workspace root)."},
        "limit": {"type": "integer", "description": "Max results (default 200)."},
    },
    required=["pattern"],
    summary=lambda a: "glob %s%s" % (
        a.get("pattern", "?"),
        " under %s" % a["path"] if a.get("path") else ""),
)
def glob(ctx, pattern, path=None, limit=200):
    root = ctx.resolve(path)
    if not pathisdir(root):
        return Result.fail("%s is not a directory" % ctx.rel(root))

    limit = max(1, min(int(limit or 200), 1000))
    found = []
    for filepath in _walk(root):
        if _match_glob(filepath, root, pattern):
            try:
                found.append((pathmtime(filepath), filepath))
            except OSError:
                found.append((0, filepath))

    if not found:
        return Result("No files match %r under %s" % (pattern, ctx.rel(root)),
                      display=ui.c("  no matches", "grey"))

    found.sort(reverse=True)
    paths = [ctx.rel(p) for _, p in found[:limit]]
    note = ""
    if len(found) > limit:
        note = "\n(%d more not shown)" % (len(found) - limit)
    return Result("\n".join(paths) + note,
                  display=ui.c("  %d file%s" % (len(found), "" if len(found) == 1 else "s"), "grey"),
                  meta={"count": len(found)})


@register(
    "grep",
    """
    Search file contents with a regular expression. Returns matching lines
    with file:line prefixes by default. Filter the file set with `glob`.
    This is the fast way to find where something is defined or used.
    """,
    {
        "pattern": {"type": "string", "description": "Python regular expression."},
        "path": {"type": "string", "description": "File or directory to search (default: workspace root)."},
        "glob": {"type": "string", "description": "Only search files matching this pattern, e.g. *.py"},
        "mode": {"type": "string", "enum": ["content", "files", "count"],
                 "description": "content = matching lines (default), files = paths only, count = per-file counts."},
        "ignore_case": {"type": "boolean", "description": "Case-insensitive search."},
        "context": {"type": "integer", "description": "Lines of surrounding context to include."},
        "limit": {"type": "integer", "description": "Max matches to return (default 100)."},
    },
    required=["pattern"],
    summary=lambda a: "grep %s%s%s" % (
        a.get("pattern", "?"),
        " in %s" % a["glob"] if a.get("glob") else "",
        " (%s)" % a["mode"] if a.get("mode") and a["mode"] != "content"
        else ""),
)
def grep(ctx, pattern, path=None, glob=None, mode="content",
         ignore_case=False, context=0, limit=100):
    root = ctx.resolve(path)
    if not pathexists(root):
        return Result.fail("%s does not exist" % ctx.rel(root))

    flags = re.MULTILINE | (re.IGNORECASE if ignore_case else 0)
    literal = False
    try:
        rx = re.compile(pattern, flags)
    except re.error as exc:
        # Models routinely search for things like "total(" or "foo[0]".
        # Falling back to a literal search beats spending a turn on the error.
        try:
            rx = re.compile(re.escape(pattern), flags)
            literal = True
        except re.error:
            return Result.fail("bad regular expression: %s" % exc)

    limit = max(1, min(int(limit or 100), MAX_MATCHES))
    context = max(0, min(int(context or 0), 10))

    if pathisfile(root):
        candidates = [root]
    else:
        candidates = [p for p in _walk(root)
                      if not glob or _match_glob(p, root, glob)]

    if not candidates:
        return Result("No files to search under %s" % ctx.rel(root),
                      display=ui.c("  no files", "grey"))

    results = _scan(candidates, rx, context)
    note_literal = ("\n(%r is not valid regex, searched for it literally)"
                    % pattern) if literal else ""

    if not results:
        return Result("No matches for %r in %d file%s" % (
            pattern, len(candidates), "" if len(candidates) == 1 else "s"),
            display=ui.c("  no matches", "grey"))

    total = sum(len(hits) for _, hits in results)
    results.sort(key=lambda item: -len(item[1]))

    if mode == "files":
        body = "\n".join(ctx.rel(p) for p, _ in results[:limit])
        return Result("%d file(s) with matches:\n%s" % (len(results), body),
                      display=ui.c("  %d files, %d matches" % (len(results), total), "grey"),
                      meta={"count": total})

    if mode == "count":
        body = "\n".join("%s: %d" % (ctx.rel(p), len(h)) for p, h in results[:limit])
        return Result("%d total matches\n%s" % (total, body),
                      display=ui.c("  %d matches" % total, "grey"),
                      meta={"count": total})

    lines, shown = [], 0
    for filepath, hits in results:
        if shown >= limit:
            break
        rel = ctx.rel(filepath)
        for lineno, text in hits:
            if shown >= limit:
                break
            lines.append("%s:%d: %s" % (rel, lineno, text[:400]))
            shown += 1

    note = "\n\n(%d more matches not shown)" % (total - shown) if total > shown else ""
    note += note_literal
    return Result("\n".join(lines) + note,
                  display=ui.c("  %d matches in %d files" % (total, len(results)), "grey"),
                  meta={"count": total})


def _required_literal(rx):
    """The longest run of ASCII characters every match of `rx` must contain,
    as bytes, or None. Read from the parsed pattern, so only characters at
    the top level of the sequence count: anything under a branch, a group or
    an optional repeat might be skipped by a match."""
    try:
        try:
            from re import _parser as parser          # Python 3.11+
            from re import _constants as constants
        except ImportError:
            import sre_parse as parser                 # noqa: F401
            import sre_constants as constants
        parsed = parser.parse(rx.pattern, rx.flags)
    except Exception:
        return None
    best, run = b"", bytearray()
    for op, arg in parsed:
        if op is constants.LITERAL and arg < 128:
            run.append(arg)
            continue
        if op is constants.AT:
            continue        # zero-width (\b, ^ ...): consumes nothing, keeps the run
        if len(run) > len(best):
            best = bytes(run)
        run = bytearray()
    if len(run) > len(best):
        best = bytes(run)
    return best if len(best) >= 2 else None


def _scan(paths, rx, context):
    """Search many files concurrently; returns [(path, [(lineno, text)])]."""
    from concurrent.futures import ThreadPoolExecutor

    # ripgrep's first trick: ask the whole file once, in C, before paying for
    # splitlines() and a Python-level loop over every line. Most files do not
    # match, and for them this is the entire cost. The prefilter may say
    # "maybe" too often but must never say "no" wrongly, so it is skipped for
    # anchored patterns: ^ and $ mean "line" to the per-line loop, which also
    # ends lines at CR (every CRLF file), and the first version of this made
    # "^import os$" find 0 of 457 matches. Anchored patterns also match most
    # files, where a prefilter is pure overhead -- measured, it was slower.
    whole = None
    if not any(token in rx.pattern for token in ("^", "$", "\\A", "\\Z")):
        try:
            whole = re.compile(rx.pattern, rx.flags | re.MULTILINE)
        except re.error:
            whole = None

    # ripgrep's second trick: most patterns contain a run of plain characters
    # every match must include ("main" in \bmain\b, "Error" in class \w+Error).
    # Looking for those bytes in the raw file, before decoding it, rules out
    # most files at memchr speed.
    literal = _required_literal(rx)
    lowered = bool(rx.flags & re.IGNORECASE)
    if literal is not None and lowered:
        literal = literal.lower()

    def scan_one(filepath):
        try:
            if pathsize(filepath) > MAX_FILE_BYTES:
                return None
            with open_file(filepath, "rb") as fh:
                blob = fh.read()
        except OSError:
            return None
        if b"\x00" in blob[:4096]:
            return None
        if literal is not None:
            if not lowered:
                if literal not in blob:
                    return None
            # Case-insensitive matching also pairs k with the Kelvin sign and
            # s with the long s, which bytes.lower() knows nothing about; so
            # only a pure-ASCII file can be ruled out by its bytes.
            elif blob.isascii() and literal not in blob.lower():
                return None
        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            text = blob.decode("latin-1", "replace")
        del blob                      # the decoded text is all that is needed now
        if whole is not None and not whole.search(text):
            return None

        hits = []
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if rx.search(line):
                if context:
                    lo = max(0, i - context)
                    hi = min(len(lines), i + context + 1)
                    for j in range(lo, hi):
                        hits.append((j + 1, lines[j]))
                else:
                    hits.append((i + 1, line))
                if len(hits) > MAX_MATCHES:
                    break
        return (filepath, hits) if hits else None

    out = []
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for item in pool.map(scan_one, paths):
            if item:
                out.append(item)
    return out
