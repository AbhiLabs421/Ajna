"""`check` and `secrets`: find problems by reading, never by running.

`check` answers "is this project broken in a way I can see without running
it": files that do not parse, merge-conflict markers left behind, imports of
packages that are not installed or not declared, a forgotten breakpoint().
Running the code would find some of these too, but running needs the code to
be trusted, its dependencies installed and, ideally, a sandbox. Reading needs
nothing.

`secrets` looks for credentials committed or about to be committed: cloud
keys, model-provider keys, private keys, connection strings with passwords,
and .env files git would pick up. Values are masked in the output, so the
scan does not itself leak what it found into a transcript.
"""

import json
import math
import os
import re
import shutil
import subprocess
import sys

from . import SKIP_DIRS, Result, register
from .. import lazy, repair, ui

ast = lazy.module("ast")
validate_syntax = repair.validate_syntax

MAX_FILES = 8000
MAX_BYTES = 2 * 1024 * 1024
TEXT_EXT = {".py", ".pyw", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".json",
            ".toml", ".xml", ".svg", ".yml", ".yaml", ".ini", ".cfg", ".conf",
            ".env", ".sh", ".ps1", ".bat", ".cmd", ".md", ".txt", ".html", ".css",
            ".go", ".rs", ".java", ".kt", ".cs", ".php", ".rb", ".swift", ".c",
            ".h", ".cpp", ".hpp", ".sql", ".tf", ".properties", ".gradle", ".ipynb",
            ".vue", ".svelte", ".dockerfile", ""}


def _walk(root, limit=MAX_FILES):
    if os.path.isfile(root):
        yield root
        return
    n = 0
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and d not in (".git", ".hg", ".svn"))
        for name in sorted(names):
            n += 1
            if n > limit:
                return
            yield os.path.join(base, name)


def _read(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as fh:
            blob = fh.read()
    except OSError:
        return None
    if b"\x00" in blob[:4096]:
        return None
    return blob.decode("utf-8", "replace")


# --- check ---------------------------------------------------------------------

PIP_NAMES = {"cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml",
             "sklearn": "scikit-learn", "bs4": "beautifulsoup4", "dotenv": "python-dotenv",
             "jwt": "pyjwt", "Crypto": "pycryptodome", "dateutil": "python-dateutil",
             "docx": "python-docx", "pptx": "python-pptx", "fitz": "pymupdf",
             "google": "google-*", "attr": "attrs", "magic": "python-magic",
             "serial": "pyserial", "usb": "pyusb", "skimage": "scikit-image"}

NODE_BUILTINS = set("""assert async_hooks buffer child_process cluster console constants
crypto dgram diagnostics_channel dns domain events fs http http2 https inspector module
net os path perf_hooks process punycode querystring readline repl stream string_decoder
sys timers tls trace_events tty url util v8 vm wasi worker_threads zlib test""".split())

_JS_IMPORT = re.compile(r"""(?:^|[^\w.$])(?:import\s+(?:[^'"]*?\s+from\s+)?|require\(\s*|import\(\s*)['"]([^'"\s]+)['"]""", re.M)


def _stdlib():
    names = set(getattr(sys, "stdlib_module_names", ()))
    names |= set(sys.builtin_module_names)
    return names


def _local_modules(root, start_dir):
    """Top-level names importable from the project itself."""
    names = set()
    folders = {root, start_dir, os.path.join(root, "src"), os.path.join(root, "lib")}
    # A service in backend/ imports `app` from backend/, wherever the file is.
    folder = start_dir
    while folder.startswith(root) and folder != root:
        folder = os.path.dirname(folder)
        folders.add(folder)
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for entry in os.listdir(folder):
            full = os.path.join(folder, entry)
            if entry.endswith((".py", ".pyw", ".pyd", ".so")):
                names.add(entry.split(".")[0])
            elif os.path.isdir(full) and not entry.startswith("."):
                names.add(entry)
    return names


_VERSION_TESTS = {"TYPE_CHECKING", "version_info", "PY2", "PY3", "platform", "name", "hexversion"}


def _guarded_imports(nodes):
    """Imports the code itself treats as optional: inside try/except
    ImportError, or under a test of the Python version, the platform or
    TYPE_CHECKING."""
    guarded = set()
    for node in nodes:
        if isinstance(node, ast.Try):
            caught = [getattr(t, "id", getattr(t, "attr", "")) for h in node.handlers if h.type is not None
                      for t in (h.type.elts if isinstance(h.type, ast.Tuple) else [h.type])]
            if not (any(h.type is None for h in node.handlers)
                    or {"ImportError", "ModuleNotFoundError", "Exception"} & set(caught)):
                continue
            # The handlers too: `except ImportError: import the_old_name`.
            inside = node.body + node.handlers
        elif isinstance(node, ast.If):
            if not any(getattr(n, "id", getattr(n, "attr", "")) in _VERSION_TESTS for n in ast.walk(node.test)):
                continue
            inside = node.body + node.orelse
        else:
            continue
        guarded |= {id(n) for part in inside for n in ast.walk(part)
                    if isinstance(n, (ast.Import, ast.ImportFrom))}
    return guarded


def _python_problems(path, text, root, stdlib, found, cache):
    try:
        tree = ast.parse(text, path)
    except SyntaxError:
        return
    import importlib.util
    nodes = list(ast.walk(tree))
    guarded = _guarded_imports(nodes)
    folder = os.path.dirname(path)
    if folder not in cache:
        cache[folder] = _local_modules(root, folder)
    local = cache[folder]
    at_top = {id(n) for n in tree.body}
    reported = set()
    for node in nodes:
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            owner = getattr(getattr(fn, "value", None), "id", "")
            if name == "breakpoint" or (name == "set_trace" and owner in ("pdb", "ipdb")):
                found.append(("warning", path, node.lineno, "debugger call left in: %s()" % name))
        if not isinstance(node, (ast.Import, ast.ImportFrom)) or id(node) in guarded:
            continue
        if isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            tops = [node.module.split(".")[0]]
        else:
            tops = [a.name.split(".")[0] for a in node.names]
        for top in tops:
            if top in stdlib or top in local or top == "__future__":
                continue
            if (None, top) not in cache:
                try:
                    cache[None, top] = importlib.util.find_spec(top) is not None   # runs no code
                except (ImportError, ValueError):
                    cache[None, top] = False
            if cache[None, top] or top in reported:
                continue
            reported.add(top)
            hint = PIP_NAMES.get(top, top)
            # Inside a function it may never run: worth knowing, not broken.
            found.append(("error" if id(node) in at_top else "warning", path, node.lineno,
                          "import %s: not installed here (pip install %s)%s" % (
                              top, hint, "" if id(node) in at_top else ", only needed if this code runs")))


def _package_json(start, root):
    folder = os.path.dirname(start)
    while True:
        candidate = os.path.join(folder, "package.json")
        if os.path.isfile(candidate):
            try:
                with open(candidate, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                return None, candidate
            deps = set()
            for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                deps |= set((data.get(key) or {}).keys())
            return deps, candidate
        if os.path.normcase(folder) == os.path.normcase(root) or os.path.dirname(folder) == folder:
            return None, None
        folder = os.path.dirname(folder)


def _js_problems(path, text, root, found, cache):
    if path not in cache:
        cache[path] = _package_json(path, root)
    deps, manifest = cache[path]
    if deps is None:
        return
    for m in _JS_IMPORT.finditer(text):
        spec = m.group(1)
        if spec.startswith((".", "/", "node:", "http:", "https:", "data:", "~", "#", "$")):
            continue
        name = "/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0]
        if name in NODE_BUILTINS or name in deps:
            continue
        line = text.count("\n", 0, m.start()) + 1
        found.append(("error", path, line, "imports %r, which %s does not declare (npm install %s)"
                      % (name, os.path.relpath(manifest, root).replace("\\", "/"), name)))


_CONFLICT = re.compile(r"^(<{7} |>{7} |={7}$)", re.M)


CHECKED_EXT = {".py", ".pyw", ".json", ".toml", ".xml", ".svg", ".ipynb", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".md", ".txt", ".yml", ".yaml", ".html", ".css", ".go", ".rs", ".java", ".cs", ".c", ".cpp", ".h", ".php", ".rb", ".sql"}


def scan_project(target, root):
    """([(level, path, line, message)], files read), by reading alone."""
    found = []
    stdlib = _stdlib()
    cache, js_cache = {}, {}
    scanned = 0
    for file in _walk(target):
        ext = os.path.splitext(file)[1].lower()
        if ext not in CHECKED_EXT:
            continue
        text = _read(file)
        if text is None:
            continue
        scanned += 1
        if ext == ".ipynb":
            err = validate_syntax(file[:-6] + ".json", text)
        elif os.path.basename(file) in ("tsconfig.json", "jsconfig.json", ".eslintrc.json") or \
                file.endswith((".code-workspace",)) or "/.vscode/" in file.replace("\\", "/"):
            err = None          # JSON with comments, by design
        else:
            err = validate_syntax(file, text)
        if err:
            m = re.search(r"line (\d+)", err)
            found.append(("error", file, int(m.group(1)) if m else 0, err))
        markers = _CONFLICT.findall(text)
        if any(x.startswith("<") for x in markers) and any(x.startswith(">") for x in markers):
            line = text.count("\n", 0, re.search(r"^<{7} ", text, re.M).start()) + 1
            found.append(("error", file, line, "unresolved merge conflict markers"))
        if ext in (".py", ".pyw") and not err:
            _python_problems(file, text, root, stdlib, found, cache)
        elif ext in (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"):
            _js_problems(file, text, root, found, js_cache)
    return found, scanned


@register(
    "check",
    """
    Check the project for problems by reading it, without running anything:
    files that do not parse (Python, JSON, TOML, XML, notebooks), leftover
    merge-conflict markers, Python imports of packages that are not installed,
    JavaScript imports missing from package.json, and debugger calls left in.
    Run it after a big change or before saying a task is done.
    """,
    {"path": {"type": "string", "description": "File or folder (default: the whole workspace)."}},
    summary=lambda a: "check %s" % (a.get("path") or "."),
)
def check(ctx, path=None):
    target = ctx.resolve(path) if path else ctx.root
    if not os.path.exists(target):
        return Result.fail("%s does not exist" % ctx.rel(target))
    found, scanned = scan_project(target, ctx.root)
    errors = [f for f in found if f[0] == "error"]
    warnings = [f for f in found if f[0] == "warning"]
    if not found:
        return Result("Checked %d files: no problems found. (This reads code; it does "
                      "not prove it runs correctly.)" % scanned,
                      display=ui.c("  %d files, clean" % scanned, "grey"))
    lines = ["Checked %d files: %d errors, %d warnings." % (scanned, len(errors), len(warnings))]
    for level, file, line, msg in errors + warnings:
        lines.append("%s %s:%d  %s" % ("ERROR" if level == "error" else "warn ",
                                       ctx.rel(file), line, msg))
        if len(lines) > 300:
            lines.append("... %d more" % (len(found) - 299))
            break
    return Result("\n".join(lines),
                  display=ui.c("  %d errors, %d warnings" % (len(errors), len(warnings)),
                               "bred" if errors else "byellow"))


# --- secrets -------------------------------------------------------------------

SECRET_PATTERNS = [
    ("AWS access key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b")),
    ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI key", re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}")),
    ("Groq key", re.compile(r"\bgsk_[A-Za-z0-9]{40,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Stripe live key", re.compile(r"\b[rs]k_live_[A-Za-z0-9]{20,}\b")),
    ("Private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP |ENCRYPTED )?PRIVATE KEY-----")),
    ("JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("Password in a URL", re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^/\s:@\"']{1,64}:([^@\s/\"']{6,})@[\w.-]+")),
]
_ASSIGN = re.compile(r"""(?i)\b([A-Z0-9_]*(?:password|passwd|secret|api[_-]?key|apikey|token|access[_-]?key|private[_-]?key)[A-Z0-9_]*)["']?\s*[:=]\s*(["']?)([^"'\s,;#]{8,})""")
_PLACEHOLDER = re.compile(r"(?i)(x{4,}|\*{3,}|changeme|change_me|your[_-]|example|dummy|placeholder|"
                          r"redacted|<[^>]*>|\$\{|\{\{|%\(|process\.env|os\.environ|getenv|"
                          r"settings\.|config\.|env\[|test|fake|sample|none|null|true|false)")


def entropy(value):
    if not value:
        return 0.0
    counts = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    n = float(len(value))
    return -sum(c / n * math.log(c / n, 2) for c in counts.values())


def mask(value):
    value = value.strip()
    if len(value) <= 8:
        return "*" * len(value)
    return value[:4] + "…" + value[-2:] + " (%d chars)" % len(value)


def scan_text(text):
    """[(line, kind, masked)] for credentials in `text`."""
    hits = []
    seen = set()
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > 4000:
            line = line[:4000]
        for kind, pattern in SECRET_PATTERNS:
            for m in pattern.finditer(line):
                value = m.group(1) if kind == "Password in a URL" else m.group(0)
                if kind == "Password in a URL" and _PLACEHOLDER.search(value):
                    continue
                key = (number, value)
                if key not in seen:
                    seen.add(key)
                    hits.append((number, kind, mask(value)))
        for m in _ASSIGN.finditer(line):
            quoted, value = m.group(2), m.group(3).strip("\"'`")
            # `token = secrets.token_hex(8)` is code that makes a secret, not
            # one; and real keys have digits, or at least mixed case.
            if not quoted and (not re.search(r"\d", value) or re.search(r"[()\[\]{}<>$]|\w\.\w", value)):
                continue
            if not re.search(r"\d", value) and (value.lower() == value or value.isalpha()):
                continue
            if (len(value) < 12 or _PLACEHOLDER.search(value) or entropy(value) < 3.5
                    or (number, value) in seen or any(value in h[2] for h in hits)):
                continue
            if any(p.search(value) for _k, p in SECRET_PATTERNS):
                continue
            seen.add((number, value))
            hits.append((number, "Hardcoded %s" % m.group(1).lower(), mask(value)))
    return hits


LOCK_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "cargo.lock"}


def is_env_file(path):
    name = os.path.basename(path)
    return (name == ".env" or name.startswith(".env.")) and not name.endswith(
        (".example", ".sample", ".template"))


def scan_secrets(target):
    """([(path, line, kind, masked value)], files read)."""
    hits, count = [], 0
    for file in _walk(target):
        name = os.path.basename(file).lower()
        if name in LOCK_FILES or not (name.startswith(".env") or os.path.splitext(name)[1] in TEXT_EXT):
            continue
        text = _read(file)
        if text is None:
            continue
        count += 1
        hits += [(file, line, kind, masked) for line, kind, masked in scan_text(text)]
    return hits, count


def _env_files_not_ignored(ctx, root):
    out = []
    git = shutil.which("git")
    for file in _walk(root):
        if not is_env_file(file):
            continue
        if git:
            done = subprocess.run([git, "check-ignore", "-q", "--", file], cwd=ctx.root,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=15)
            if done.returncode == 1:
                out.append(file)
        else:
            out.append(file)
    return out


@register(
    "secrets",
    """
    Find credentials in the project before they are committed or shared:
    cloud and model-provider API keys, tokens, private keys, passwords in
    URLs or assignments, and .env files that git would pick up. Values are
    masked in the result. `staged: true` checks only what is about to be
    committed.
    """,
    {
        "path": {"type": "string", "description": "File or folder (default: the workspace)."},
        "staged": {"type": "boolean", "description": "Scan the staged git changes instead."},
    },
    summary=lambda a: "secrets %s" % ("staged" if a.get("staged") else a.get("path") or "."),
)
def secrets(ctx, path=None, staged=False):
    findings = []
    if staged:
        git = shutil.which("git")
        if not git:
            return Result.fail("git is not installed")
        done = subprocess.run([git, "diff", "--cached", "--no-color", "-U0", "--no-ext-diff"],
                              cwd=ctx.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30)
        if done.returncode != 0:
            return Result.fail(done.stderr.decode("utf-8", "replace").strip() or "git diff failed")
        current, line_no = None, 0
        for raw in done.stdout.decode("utf-8", "replace").splitlines():
            if raw.startswith("+++ "):
                current = raw[6:] if raw.startswith("+++ b/") else raw[4:]
            elif raw.startswith("@@"):
                m = re.search(r"\+(\d+)", raw)
                line_no = int(m.group(1)) if m else 0
            elif raw.startswith("+") and current:
                for _n, kind, masked in scan_text(raw[1:]):
                    findings.append((current, line_no, kind, masked))
                line_no += 1
        scanned = "the staged changes"
    else:
        target = ctx.resolve(path) if path else ctx.root
        if not os.path.exists(target):
            return Result.fail("%s does not exist" % ctx.rel(target))
        hits, count = scan_secrets(target)
        findings = [(ctx.rel(f), line, kind, masked) for f, line, kind, masked in hits]
        for env in _env_files_not_ignored(ctx, target):
            findings.append((ctx.rel(env), 0, ".env file not in .gitignore", "would be committed"))
        scanned = "%d files" % count

    if not findings:
        return Result("No credentials found in %s." % scanned,
                      display=ui.c("  clean", "grey"))
    lines = ["%d possible credentials in %s. Values are masked. Move each into an "
             "environment variable or a secrets manager, and rotate any that were "
             "ever committed or shared:" % (len(findings), scanned)]
    for file, line, kind, masked in findings[:300]:
        lines.append("  %s:%d  %s  %s" % (file, line, kind, masked))
    return Result("\n".join(lines), display=ui.c("  %d possible credentials" % len(findings), "bred"))
