"""`sqlite`, `archive` and `sysinfo`: three things people reach for a shell for.

sqlite   look inside a local database. Opened read-only by default, at the
         SQLite level (mode=ro, query_only), so a SELECT cannot become an
         UPDATE however it is written; changes are a separate action that
         asks first and snapshots the file for /undo.
archive  list, extract and create .zip and .tar(.gz/.bz2/.xz). Extraction
         refuses absolute paths, `..` escapes, links and device files, and
         archives that inflate past a fixed size -- the zip-slip and
         zip-bomb cases an unzip in a shell would happily perform.
sysinfo  what this machine has: OS, Python, disk, memory, and which
         developer tools are installed with their versions. The only
         programs run are a fixed list, each with its version flag.
"""

import os
import shutil
import subprocess
import sys
import time

from . import SKIP_DIRS, Result, register
from .. import lazy, ui

# Each of these is needed by one action of one tool; none at startup.
concurrent = lazy.module("concurrent.futures")
platform = lazy.module("platform")
sqlite3 = lazy.module("sqlite3")
tarfile = lazy.module("tarfile")
zipfile = lazy.module("zipfile")

# --- sqlite -------------------------------------------------------------------

MAX_ROWS = 200
CELL = 120
QUERY_SECONDS = 15


def _connect(path, writable):
    if writable:
        conn = sqlite3.connect(path, timeout=5)
    else:
        uri = "file:%s?mode=ro" % path.replace("\\", "/").replace("?", "%3f").replace("#", "%23")
        if not uri.startswith("file:/"):
            uri = uri.replace("file:", "file:/", 1) if os.name == "nt" else uri
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        conn.execute("PRAGMA query_only = ON")
    deadline = time.time() + QUERY_SECONDS
    # A runaway query (a cross join, a recursive CTE) is stopped, not waited on.
    conn.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10000)
    return conn


def _cell(value):
    if value is None:
        return "NULL"
    if isinstance(value, bytes):
        return "<%d bytes>" % len(value)
    text = str(value).replace("\n", " ").replace("|", "\\|")
    return text if len(text) <= CELL else text[:CELL - 1] + "…"


def _table(cursor, rows):
    names = [d[0] for d in cursor.description or []]
    if not names:
        return "(no result set)"
    out = ["| " + " | ".join(names) + " |", "|" + "---|" * len(names)]
    for row in rows:
        out.append("| " + " | ".join(_cell(v) for v in row) + " |")
    return "\n".join(out)


@register(
    "sqlite",
    """
    Look inside a SQLite database file (.db, .sqlite, .sqlite3).

    actions:
      tables    every table and view, with row counts
      schema    the CREATE statement of `table` (or of everything)
      query     run a read-only `sql` (SELECT, PRAGMA, WITH ...); the file is
                opened read-only, so nothing can change
      execute   run `sql` that changes data (INSERT, UPDATE, CREATE ...);
                asks first and snapshots the file for /undo
    """,
    {
        "path": {"type": "string", "description": "The database file."},
        "action": {"type": "string", "enum": ["tables", "schema", "query", "execute"],
                   "description": "What to do (default: tables, or query when sql is given)."},
        "sql": {"type": "string", "description": "For query/execute."},
        "table": {"type": "string", "description": "For schema."},
        "limit": {"type": "integer", "description": "For query: rows to show (default 200)."},
    },
    required=["path"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "sqlite %s %s" % (a.get("action") or ("query" if a.get("sql") else "tables"),
                                        a.get("path", "?")),
)
def sqlite(ctx, path, action=None, sql=None, table=None, limit=MAX_ROWS):
    target = ctx.resolve(path)
    if not os.path.isfile(target):
        return Result.fail("%s does not exist" % ctx.rel(target))
    with open(target, "rb") as fh:
        if fh.read(16) != b"SQLite format 3\x00":
            return Result.fail("%s is not a SQLite database" % ctx.rel(target))
    action = (action or ("query" if sql else "tables")).strip().lower()
    try:
        if action == "execute":
            if not sql:
                return Result.fail("execute needs sql")
            preview = ui.c("  on %s:\n  %s" % (ctx.rel(target), sql.strip()[:600]), "byellow")
            if not ctx.permit("write", ctx.rel(target), preview):
                return Result.fail("user declined the change")
            if ctx.checkpoint:
                ctx.checkpoint.record(target, "sqlite")
            conn = _connect(target, writable=True)
            try:
                before = conn.total_changes
                conn.executescript(sql)
                conn.commit()
                return Result("Done: %d rows changed." % (conn.total_changes - before))
            finally:
                conn.close()

        conn = _connect(target, writable=False)
        try:
            if action == "tables":
                items = conn.execute("SELECT name, type FROM sqlite_master WHERE type IN "
                                     "('table','view') AND name NOT LIKE 'sqlite_%' "
                                     "ORDER BY type, name").fetchall()
                if not items:
                    return Result("No tables.")
                lines = []
                for name, kind in items:
                    try:
                        n = conn.execute('SELECT COUNT(*) FROM "%s"' % name.replace('"', '""')).fetchone()[0]
                        lines.append("%s %s (%d rows)" % (kind, name, n))
                    except sqlite3.Error as exc:
                        lines.append("%s %s (%s)" % (kind, name, exc))
                return Result("\n".join(lines))
            if action == "schema":
                if table:
                    rows = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchall()
                    if not rows:
                        return Result.fail("no table named %r" % table)
                else:
                    rows = conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL "
                                        "ORDER BY type DESC, name").fetchall()
                return Result(";\n\n".join(r[0] for r in rows) + ";")
            if action == "query":
                if not sql:
                    return Result.fail("query needs sql")
                n = max(1, min(int(limit or MAX_ROWS), 2000))
                cursor = conn.execute(sql)
                rows = cursor.fetchmany(n + 1)
                more = len(rows) > n
                text = _table(cursor, rows[:n])
                if more:
                    text += "\n\n(first %d rows; add LIMIT/OFFSET or raise limit)" % n
                return Result(text, display=ui.c("  %d rows" % min(len(rows), n), "grey"))
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        msg = str(exc)
        if "readonly" in msg or "query_only" in msg or "attempt to write" in msg:
            return Result.fail("that statement changes the database; use action execute")
        if "interrupted" in msg:
            return Result.fail("the query ran longer than %ds and was stopped" % QUERY_SECONDS)
        return Result.fail("sqlite: %s" % msg)
    except sqlite3.Warning as exc:
        # Not a subclass of sqlite3.Error: "You can only execute one
        # statement at a time" arrives as this, and used to escape.
        return Result.fail("sqlite: %s (query runs one statement; use execute for scripts)" % exc)
    except sqlite3.Error as exc:
        return Result.fail("sqlite: %s" % exc)
    return Result.fail("unknown action %r" % action)


# --- archive --------------------------------------------------------------------

MAX_EXTRACT = 2 * 1024 ** 3        # bytes, inflated
MAX_MEMBERS = 100_000
MAX_RATIO = 200                    # inflated / compressed, for big archives


def _kind(path):
    lower = path.lower()
    if lower.endswith(".zip") or lower.endswith((".jar", ".whl", ".apk", ".nupkg")):
        return "zip"
    if lower.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
        return "tar"
    return None


def _safe_name(name):
    """A member name as a relative path, or None if it would escape."""
    name = name.replace("\\", "/")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        return None
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or not parts:
        return None
    return os.path.join(*parts)


def _members(path):
    """[(name, size, is_dir, ok, why)] and the compressed size."""
    out = []
    if _kind(path) == "zip":
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                mode = (info.external_attr >> 16) & 0o170000
                link = mode == 0o120000
                out.append((info.filename, info.file_size, info.is_dir(),
                            not link and _safe_name(info.filename) is not None,
                            "symlink" if link else "unsafe path"))
    else:
        with tarfile.open(path) as tf:
            for m in tf:
                ok = (m.isfile() or m.isdir()) and _safe_name(m.name) is not None
                why = "link or device" if not (m.isfile() or m.isdir()) else "unsafe path"
                out.append((m.name, m.size, m.isdir(), ok, why))
                if len(out) > MAX_MEMBERS:
                    break
    return out


@register(
    "archive",
    """
    Zip and tar archives (.zip, .tar, .tar.gz, .tgz, .tar.bz2, .tar.xz).

    actions:
      list      what is inside, with sizes
      extract   unpack `path` into `dest` (default: a folder named after it).
                Entries that would land outside dest, links, and archives
                that inflate past 2 GB are refused.
      create    zip `source` (a file or folder) into `path`, leaving out
                .git, node_modules, virtualenvs, build output and caches
    """,
    {
        "action": {"type": "string", "enum": ["list", "extract", "create"],
                   "description": "What to do (default: list)."},
        "path": {"type": "string", "description": "The archive."},
        "dest": {"type": "string", "description": "For extract: target folder."},
        "source": {"type": "string", "description": "For create: what to zip."},
        "overwrite": {"type": "boolean", "description": "For extract/create: replace existing files."},
    },
    required=["path"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "archive %s %s" % (a.get("action") or "list", a.get("path", "?")),
)
def archive(ctx, path, action="list", dest=None, source=None, overwrite=False):
    action = (action or "list").strip().lower()
    target = ctx.resolve(path)
    try:
        if action == "create":
            return _create(ctx, target, source, overwrite)
        if not os.path.isfile(target):
            return Result.fail("%s does not exist" % ctx.rel(target))
        if not _kind(target):
            return Result.fail("%s is not a .zip or .tar archive" % ctx.rel(target))
        members = _members(target)
        total = sum(m[1] for m in members if not m[2])
        if action == "list":
            lines = ["%d entries, %s when extracted:" % (len(members), _human(total))]
            for name, size, is_dir, ok, why in members[:400]:
                flag = "" if ok else "   <- would be refused: %s" % why
                lines.append("  %10s  %s%s" % ("" if is_dir else _human(size), name, flag))
            if len(members) > 400:
                lines.append("  ... %d more" % (len(members) - 400))
            return Result("\n".join(lines))
        if action == "extract":
            return _extract(ctx, target, dest, overwrite, members, total)
    except (zipfile.BadZipFile, tarfile.TarError) as exc:
        return Result.fail("%s is damaged or not an archive: %s" % (ctx.rel(target), exc))
    except OSError as exc:
        return Result.fail(str(exc))
    return Result.fail("unknown action %r" % action)


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0


def _extract(ctx, target, dest, overwrite, members, total):
    if len(members) > MAX_MEMBERS:
        return Result.fail("more than %d entries; refusing" % MAX_MEMBERS)
    compressed = os.path.getsize(target)
    if total > MAX_EXTRACT or (total > 100 * 1024 ** 2 and total > compressed * MAX_RATIO):
        return Result.fail("inflates to %s from %s: refusing (zip bomb guard)"
                           % (_human(total), _human(compressed)))
    if not dest:
        base = os.path.basename(target)
        for ext in (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".tar", ".zip"):
            if base.lower().endswith(ext):
                base = base[:-len(ext)]
                break
        dest_dir = os.path.join(os.path.dirname(target), base)
    else:
        dest_dir = ctx.resolve(dest)
    if not ctx.inside(dest_dir):
        return Result.fail("%s is outside the workspace" % dest_dir)
    refused = [m[0] for m in members if not m[3]]
    clashes = [m[0] for m in members if m[3] and not m[2]
               and os.path.exists(os.path.join(dest_dir, _safe_name(m[0])))]
    if clashes and not overwrite:
        return Result.fail("%d files already exist in %s (e.g. %s); pass overwrite: true"
                           % (len(clashes), ctx.rel(dest_dir), clashes[0]))
    preview = ui.c("  extract %d entries (%s) into %s%s" % (
        len(members) - len(refused), _human(total), ctx.rel(dest_dir),
        "; refusing %d unsafe" % len(refused) if refused else ""), "byellow")
    if not ctx.permit("write", ctx.rel(dest_dir), preview):
        return Result.fail("user declined the extract")
    os.makedirs(dest_dir, exist_ok=True)
    written = 0
    if _kind(target) == "zip":
        with zipfile.ZipFile(target) as zf:
            for info in zf.infolist():
                rel = _safe_name(info.filename)
                mode = (info.external_attr >> 16) & 0o170000
                if rel is None or mode == 0o120000:
                    continue
                out = os.path.join(dest_dir, rel)
                if info.is_dir():
                    os.makedirs(out, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with zf.open(info) as src, open(out, "wb") as fh:
                    shutil.copyfileobj(src, fh)
                written += 1
    else:
        with tarfile.open(target) as tf:
            for m in tf:
                rel = _safe_name(m.name)
                if rel is None or not (m.isfile() or m.isdir()):
                    continue
                out = os.path.join(dest_dir, rel)
                if m.isdir():
                    os.makedirs(out, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(out), exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    continue
                with src, open(out, "wb") as fh:
                    shutil.copyfileobj(src, fh)
                written += 1
    note = ("\nRefused %d unsafe entries: %s" % (len(refused), ", ".join(refused[:10]))) if refused else ""
    return Result("Extracted %d files into %s.%s" % (written, ctx.rel(dest_dir), note))


_LEAVE_OUT = SKIP_DIRS | {".git", ".hg", ".svn", ".DS_Store", "__pycache__", ".ajna"}


def _create(ctx, target, source, overwrite):
    if not target.lower().endswith(".zip"):
        return Result.fail("create makes .zip files; give a path ending in .zip")
    src = ctx.resolve(source) if source else ctx.root
    if not os.path.exists(src):
        return Result.fail("%s does not exist" % ctx.rel(src))
    if os.path.exists(target) and not overwrite:
        return Result.fail("%s exists; pass overwrite: true" % ctx.rel(target))
    if not ctx.inside(target):
        return Result.fail("%s is outside the workspace" % target)
    entries = []
    if os.path.isfile(src):
        entries.append((src, os.path.basename(src)))
    else:
        for base, dirs, names in os.walk(src):
            dirs[:] = sorted(d for d in dirs if d not in _LEAVE_OUT)
            for name in sorted(names):
                full = os.path.join(base, name)
                if os.path.abspath(full) == os.path.abspath(target) or name.endswith(".pyc"):
                    continue
                entries.append((full, os.path.relpath(full, src).replace("\\", "/")))
    size = sum(os.path.getsize(f) for f, _ in entries)
    if not ctx.permit("write", ctx.rel(target), ui.c(
            "  zip %d files (%s) from %s into %s" % (len(entries), _human(size), ctx.rel(src),
                                                   ctx.rel(target)), "byellow")):
        return Result.fail("user declined")
    if ctx.checkpoint:
        ctx.checkpoint.record(target, "archive")
    tmp = target + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for full, arc in entries:
            zf.write(full, arc)
    os.replace(tmp, target)
    return Result("Created %s: %d files, %s -> %s (left out .git, node_modules, "
                  "virtualenvs, build output)." % (ctx.rel(target), len(entries), _human(size),
                                                    _human(os.path.getsize(target))))


# --- sysinfo ---------------------------------------------------------------------

TOOLS = [
    ("git", ["--version"]), ("python", ["--version"]), ("python3", ["--version"]),
    ("pip", ["--version"]), ("uv", ["--version"]), ("poetry", ["--version"]),
    ("node", ["--version"]), ("npm", ["--version"]), ("pnpm", ["--version"]),
    ("yarn", ["--version"]), ("bun", ["--version"]), ("deno", ["--version"]),
    ("go", ["version"]), ("cargo", ["--version"]), ("rustc", ["--version"]),
    ("java", ["-version"]), ("mvn", ["-v"]), ("gradle", ["--version"]),
    ("dotnet", ["--version"]), ("gcc", ["--version"]), ("clang", ["--version"]),
    ("make", ["--version"]), ("cmake", ["--version"]), ("php", ["--version"]),
    ("ruby", ["--version"]), ("docker", ["--version"]), ("podman", ["--version"]),
    ("kubectl", ["version", "--client"]), ("terraform", ["version"]),
    ("psql", ["--version"]), ("mysql", ["--version"]), ("sqlite3", ["--version"]),
    ("ffmpeg", ["-version"]), ("gh", ["--version"]), ("code", ["--version"]),
]


def _version(name, args):
    exe = shutil.which(name)
    if not exe:
        return name, None
    try:
        done = subprocess.run([exe] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=8)
        first = done.stdout.decode("utf-8", "replace").strip().splitlines()
        return name, (first[0][:100] if first else "installed") + "  [%s]" % exe
    except (OSError, subprocess.TimeoutExpired):
        return name, "installed (no version answer)  [%s]" % exe


def _memory():
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return stat.ullTotalPhys, stat.ullAvailPhys
        if os.path.exists("/proc/meminfo"):
            info = {}
            with open("/proc/meminfo") as fh:
                for line in fh:
                    k, v = line.split(":", 1)
                    info[k] = int(v.split()[0]) * 1024
            return info.get("MemTotal"), info.get("MemAvailable")
    except Exception:
        pass
    return None, None


@register(
    "sysinfo",
    """
    Facts about this machine, without guessing or running a shell: OS, Python,
    CPU, memory, free disk, the shell ajna uses, and which developer tools are
    installed (git, node, npm, docker, go, java, dotnet, ...) with versions.
    Check here before assuming a tool exists. `tools` limits the tool check
    to a few names.
    """,
    {"tools": {"type": "array", "items": {"type": "string"},
               "description": "Only check these programs, e.g. [\"node\", \"docker\"]."}},
    summary=lambda a: "sysinfo",
)
def sysinfo(ctx, tools=None):
    total, free_mem = _memory()
    disk = shutil.disk_usage(ctx.root)
    lines = [
        "OS: %s (%s)" % (platform.platform(), platform.machine()),
        "Python: %s  [%s]" % (platform.python_version(), sys.executable),
        "CPUs: %s" % (os.cpu_count() or "?"),
    ]
    if total:
        lines.append("Memory: %s free of %s" % (_human(free_mem or 0), _human(total)))
    lines.append("Disk (workspace drive): %s free of %s" % (_human(disk.free), _human(disk.total)))
    shell = ctx.cfg.get("shell") if hasattr(ctx.cfg, "get") else None
    lines.append("Shell for commands: %s" % (shell or "auto"))
    for var in ("VIRTUAL_ENV", "CONDA_DEFAULT_ENV", "JAVA_HOME", "NODE_ENV", "GOPATH"):
        if os.environ.get(var):
            lines.append("%s: %s" % (var, os.environ[var]))
    wanted = TOOLS
    if tools:
        names = [str(t).strip().lower() for t in (tools if isinstance(tools, list) else [tools])]
        known = dict(TOOLS)
        wanted = [(n, known.get(n, ["--version"])) for n in names if n.replace("-", "").isalnum()]
    with concurrent.ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda t: _version(*t), wanted))
    have = [(n, v) for n, v in results if v]
    missing = [n for n, v in results if not v]
    lines.append("")
    lines.append("Installed:")
    lines += ["  %-9s %s" % (n, v) for n, v in have] or ["  (none of those)"]
    if missing:
        lines.append("Not found: %s" % ", ".join(missing))
    return Result("\n".join(lines), display=ui.c("  %d tools found" % len(have), "grey"))
