"""Find real vulnerabilities in this project, and prove each one.

Every scanner reports findings. Almost none of them prove anything, so their
output arrives as a list of maybes that somebody has to triage by hand, and
most of it is noise. The interesting question is not "does this line look
dangerous" but "can I make it do the dangerous thing".

So each finding here carries a verdict earned in one of two ways:

  PROVEN     a proof of concept was written and executed against a copy of the
             code, and the effect was observed. A marker file appeared where
             it should not have. A path resolved outside its root. A crafted
             payload came back as an executed object.
  CONFIRMED  the property is decided by reading the code and cannot be
             otherwise -- a hardcoded key is a hardcoded key. No execution is
             possible or needed, and it is labelled differently so nobody
             mistakes one for the other.

Anything that survives neither is dropped. A finding that could not be
demonstrated is a guess, and shipping guesses is what makes scanners ignorable.

Scope, deliberately narrow: this reads and executes code inside the workspace,
in a throwaway directory, with no network. It is a tool for auditing your own
project. It has no notion of a remote target and no way to acquire one.
"""

import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time

PROVEN = "PROVEN"
CONFIRMED = "CONFIRMED"
UNPROVEN = "unproven"

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
POC_TIMEOUT = 20
MAX_FILE_BYTES = 800000


class Finding:
    __slots__ = ("kind", "title", "severity", "path", "line", "snippet",
                 "cwe", "verdict", "proof", "detail", "function", "fix")

    def __init__(self, kind, title, severity, path, line, snippet, cwe,
                 detail="", function="", fix=""):
        self.kind = kind
        self.title = title
        self.severity = severity
        self.path = path
        self.line = line
        self.snippet = snippet
        self.cwe = cwe
        self.detail = detail
        self.function = function
        self.fix = fix
        self.verdict = UNPROVEN
        self.proof = ""

    def key(self):
        return (SEVERITY_ORDER.get(self.severity, 9), self.path, self.line)

    def render(self, root=""):
        location = os.path.relpath(self.path, root) if root else self.path
        lines = [
            "[%s] %s  (%s)" % (self.severity.upper(), self.title, self.cwe),
            "  %s:%d" % (location, self.line),
            "  %s" % self.snippet.strip()[:160],
        ]
        if self.detail:
            lines.append("  %s" % self.detail)
        lines.append("  verdict: %s" % self.verdict)
        if self.proof:
            for line in self.proof.strip().splitlines():
                lines.append("    " + line)
        if self.fix:
            lines.append("  fix: %s" % self.fix)
        return "\n".join(lines)


# --- helpers ----------------------------------------------------------------

def _name(node):
    """Dotted name of a call target, e.g. subprocess.run."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _keyword(call, name):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _is_true(node):
    return isinstance(node, ast.Constant) and node.value is True


def _is_literal(node):
    """A constant, or a join/format of constants only."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.JoinedStr):
        return all(isinstance(v, ast.Constant) for v in node.values)
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(_is_literal(e) for e in node.elts)
    return False


def _enclosing_function(tree, node):
    """The def a node sits inside, so a proof can call it directly."""
    best = None
    for candidate in ast.walk(tree):
        if isinstance(candidate, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = getattr(candidate, "end_lineno", candidate.lineno)
            if candidate.lineno <= node.lineno <= end:
                if best is None or candidate.lineno > best.lineno:
                    best = candidate
    return best


def _params(func):
    args = func.args
    return [a.arg for a in list(getattr(args, "posonlyargs", [])) + list(args.args)]


def _source_line(lines, lineno):
    return lines[lineno - 1] if 0 < lineno <= len(lines) else ""


SECRET_NAMES = re.compile(
    r"(secret|passwd|password|token|api_?key|apikey|auth|credential|private_key"
    r"|access_key|client_secret)", re.I)
PASSWORD_NAMES = re.compile(r"(password|passwd|pwd|secret|token|hash)", re.I)


def _looks_like_a_real_secret(value):
    """Filter out placeholders, which are the bulk of naive secret hits."""
    if not isinstance(value, str) or len(value) < 8:
        return False
    lowered = value.lower()
    for placeholder in ("changeme", "your", "example", "placeholder", "xxx",
                        "todo", "fixme", "dummy", "sample", "test", "fake",
                        "<", "{{", "${", "insert", "none", "null"):
        if placeholder in lowered:
            return False
    if lowered in ("password", "secret", "admin", "root"):
        return False
    variety = len(set(value))
    return variety >= 6 and any(c.isdigit() for c in value)


# --- detectors --------------------------------------------------------------

def scan_file(path, source):
    """Every candidate in one file. Nothing here is trusted until verified."""
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError, RecursionError):
        return []

    lines = source.splitlines()
    found = []

    def add(kind, title, severity, node, cwe, detail="", fix=""):
        func = _enclosing_function(tree, node)
        found.append(Finding(
            kind, title, severity, path, node.lineno,
            _source_line(lines, node.lineno), cwe, detail,
            func.name if func else "", fix))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            _scan_call(node, add)
        elif isinstance(node, ast.Assign):
            _scan_assign(node, add)
        elif isinstance(node, ast.Assert):
            _scan_assert(node, add, lines)
        elif isinstance(node, ast.Compare):
            _scan_compare(node, add)

    # These two need the whole tree rather than one node at a time. They used
    # to be called only from scan(), which meant scan_file() quietly returned
    # an incomplete answer to anyone calling it directly.
    _scan_path_use(tree, path, source, found)
    _scan_sql(tree, path, source, found)
    return found


def _scan_call(node, add):
    name = _name(node.func)
    tail = name.rsplit(".", 1)[-1]

    # Command injection: a shell, and an argument that is not a literal.
    if tail in ("run", "call", "check_call", "check_output", "Popen"):
        shell = _keyword(node, "shell")
        if _is_true(shell) and node.args and not _is_literal(node.args[0]):
            add("command_injection", "Shell command built from a variable",
                "critical", node, "CWE-78",
                "subprocess with shell=True on a value that is not a literal",
                "pass a list of arguments and drop shell=True")
    if tail in ("system", "popen") and name.startswith("os."):
        if node.args and not _is_literal(node.args[0]):
            add("command_injection", "os.system on a variable",
                "critical", node, "CWE-78", "",
                "use subprocess.run with a list of arguments")

    # Code injection.
    if tail in ("eval", "exec") and "." not in name:
        if node.args and not _is_literal(node.args[0]):
            add("code_injection", "%s on a value that is not a literal" % tail,
                "critical", node, "CWE-95", "",
                "parse the value instead; ast.literal_eval for data")

    # Unsafe deserialisation.
    if name in ("pickle.loads", "pickle.load", "cPickle.loads",
                "dill.loads", "shelve.open"):
        add("deserialisation", "Untrusted data deserialised with pickle",
            "critical", node, "CWE-502",
            "pickle executes arbitrary code while loading",
            "use json, or sign the payload before trusting it")
    if name in ("yaml.load",) and not _keyword(node, "Loader"):
        add("deserialisation", "yaml.load without a safe loader",
            "high", node, "CWE-502", "", "use yaml.safe_load")

    # Weak hashing of something that sounds like a credential.
    if name in ("hashlib.md5", "hashlib.sha1"):
        add("weak_hash", "Password-grade value hashed with %s" % name.split(".")[1],
            "high", node, "CWE-327",
            "md5 and sha1 are far too fast for password storage",
            "use hashlib.scrypt, pbkdf2_hmac, or bcrypt/argon2")

    # Predictable randomness for something secret.
    if name.startswith("random.") and tail in (
            "random", "randint", "choice", "choices", "randrange", "sample",
            "getrandbits", "shuffle"):
        add("weak_random", "random module used where a secret is implied",
            "medium", node, "CWE-338",
            "random is a Mersenne Twister — its output is reproducible",
            "use the secrets module")

    # TLS verification switched off.
    verify = _keyword(node, "verify")
    if verify is not None and isinstance(verify, ast.Constant) and verify.value is False:
        add("tls_disabled", "TLS certificate verification disabled",
            "high", node, "CWE-295", "", "remove verify=False")

    # A debug server.
    if tail == "run":
        debug = _keyword(node, "debug")
        if _is_true(debug):
            add("debug_server", "Web server started with debug enabled",
                "high", node, "CWE-489",
                "the debugger exposes an interactive console",
                "drive it from configuration and default to off")


def _scan_assign(node, add):
    if not isinstance(node.value, ast.Constant):
        return
    for target in node.targets:
        label = ""
        if isinstance(target, ast.Name):
            label = target.id
        elif isinstance(target, ast.Attribute):
            label = target.attr
        if not label or not SECRET_NAMES.search(label):
            continue
        if _looks_like_a_real_secret(node.value.value):
            add("hardcoded_secret", "Credential written into the source",
                "critical", node, "CWE-798",
                "assigned to %s" % label,
                "read it from the environment or a secret store")


def _scan_assert(node, add, lines):
    text = _source_line(lines, node.lineno)
    if re.search(r"\b(auth|admin|permission|allowed|is_owner|role|token|"
                 r"authenticated|authorized)\b", text, re.I):
        add("assert_auth", "Security check written as an assert",
            "high", node, "CWE-617",
            "python -O removes every assert, and the check with it",
            "raise an explicit exception instead")


def _scan_compare(node, add):
    if not node.ops or not isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
        return
    names = []
    for side in [node.left] + list(node.comparators):
        if isinstance(side, ast.Name):
            names.append(side.id)
        elif isinstance(side, ast.Attribute):
            names.append(side.attr)
    if any(SECRET_NAMES.search(n) for n in names) and len(names) >= 2:
        add("timing_leak", "Secret compared with ==",
            "medium", node, "CWE-208",
            "== returns as soon as bytes differ, which leaks the prefix",
            "use hmac.compare_digest")


def _scan_path_use(tree, path, source, found):
    """A user-supplied component joined onto a root and then opened."""
    lines = source.splitlines()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _name(node.func) not in ("open", "io.open"):
            continue
        if not node.args:
            continue
        argument = node.args[0]
        if isinstance(argument, ast.Call) and _name(argument.func) == "os.path.join":
            if any(not _is_literal(e) for e in argument.args):
                func = _enclosing_function(tree, node)
                found.append(Finding(
                    "path_traversal", "File opened at a path built from input",
                    "high", path, node.lineno, _source_line(lines, node.lineno),
                    "CWE-22", "os.path.join happily accepts .. and absolute paths",
                    func.name if func else "",
                    "resolve the path and check it is inside the root"))


def _scan_sql(tree, path, source, found):
    """A query assembled with formatting rather than parameters."""
    lines = source.splitlines()
    sql = re.compile(r"\b(select|insert|update|delete|drop)\b.*\b(from|into|set|table|where)\b",
                     re.I | re.S)

    def looks_like_sql(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return bool(sql.search(node.value))
        if isinstance(node, ast.JoinedStr):
            text = "".join(v.value for v in node.values
                           if isinstance(v, ast.Constant) and isinstance(v.value, str))
            return bool(sql.search(text))
        if isinstance(node, ast.BinOp):
            return looks_like_sql(node.left) or looks_like_sql(node.right)
        return False

    for node in ast.walk(tree):
        built = None
        if isinstance(node, ast.JoinedStr) and looks_like_sql(node):
            if any(isinstance(v, ast.FormattedValue) for v in node.values):
                built = node
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
            # `%` was missed at first, and it is the oldest way to build a
            # query: "SELECT * FROM users WHERE name = '%s'" % name.
            if looks_like_sql(node) and not (_is_literal(node.left)
                                             and _is_literal(node.right)):
                built = node
        elif isinstance(node, ast.Call) and _name(node.func).endswith(".format"):
            if looks_like_sql(node.func.value if isinstance(node.func, ast.Attribute)
                              else node):
                built = node
        if built is not None:
            func = _enclosing_function(tree, built)
            found.append(Finding(
                "sql_injection", "SQL assembled by string formatting",
                "critical", path, built.lineno,
                _source_line(lines, built.lineno), "CWE-89",
                "the value becomes part of the statement, not a parameter",
                func.name if func else "",
                "pass parameters: cursor.execute(sql, (value,))"))


def scan(root, skip=None):
    """Every candidate finding under `root`."""
    from .tools import SKIP_DIRS

    skip = set(skip or ()) | set(SKIP_DIRS)
    found = []
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
        for name in names:
            if not name.endswith(".py"):
                continue
            path = os.path.join(base, name)
            try:
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    continue
                with open(path, encoding="utf-8", errors="replace") as fh:
                    source = fh.read()
            except OSError:
                continue
            found.extend(scan_file(path, source))
    return sorted(found, key=lambda f: f.key())
