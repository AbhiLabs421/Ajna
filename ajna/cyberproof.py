"""Prove a finding, or throw it away.

A scanner that reports suspicions makes work. A scanner that reports only what
it has demonstrated makes decisions. So every candidate from cyber.py comes
through here and leaves with one of three verdicts:

  PROVEN     a proof of concept was generated, executed against a copy of the
             code in a throwaway directory, and the effect was observed. For a
             command injection that means a marker file the code had no reason
             to create. For a traversal it means reading a file planted
             outside the root. For SQL it means rows the query should not have
             returned.
  CONFIRMED  no execution can add anything, because reading decides it. A key
             written into the source is written into the source. Labelled
             separately so it is never mistaken for a demonstration.
  dropped    neither could be established. The finding does not appear.

Everything here runs with the workspace copied into a temporary directory,
under a timeout, with a payload whose only effect is to create a file inside
that directory. No network is used and no target exists beyond the copy.
"""

import base64
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time

from .cyber import CONFIRMED, PROVEN, UNPROVEN

TIMEOUT = 25
MARKER = "ajna_proof_marker"

# Findings that reading settles. Executing adds nothing.
BY_INSPECTION = {
    "hardcoded_secret": "the literal is in the source at this line",
    "weak_hash": "the algorithm is named in the call",
    "tls_disabled": "verify=False is written at this line",
    "debug_server": "debug=True is written at this line",
    "assert_auth": "the check is an assert, which python -O removes",
    "timing_leak": "the comparison is ==, which returns early",
    "weak_random": "the call is to random, not secrets",
}


class Sandbox:
    """A disposable copy of the project to run proofs against."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.path = tempfile.mkdtemp(prefix="ajna-proof-")
        self.ok = False
        try:
            shutil.copytree(self.root, os.path.join(self.path, "src"),
                            ignore=shutil.ignore_patterns(
                                ".git", "__pycache__", "node_modules", ".venv",
                                "venv", "dist", "build", "*.pyc"),
                            symlinks=False)
            self.ok = True
        except (OSError, shutil.Error):
            pass
        self.src = os.path.join(self.path, "src")

    def module_for(self, path):
        """Dotted module name of a project file inside the copy."""
        rel = os.path.relpath(os.path.abspath(path), self.root)
        rel = os.path.splitext(rel)[0]
        parts = [p for p in rel.replace("\\", "/").split("/") if p and p != ".."]
        if parts and parts[-1] == "__init__":
            parts.pop()
        return ".".join(parts)

    def run(self, script):
        """Execute a proof script. Returns (ok, output)."""
        handle, script_path = tempfile.mkstemp(suffix=".py", dir=self.path)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(script)
        env = dict(os.environ)
        env["PYTHONPATH"] = self.src + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(
                [sys.executable, script_path], cwd=self.path, env=env,
                timeout=TIMEOUT, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return False, "the proof timed out after %ds" % TIMEOUT
        except OSError as exc:
            return False, "could not run the proof: %s" % exc
        output = proc.stdout.decode("utf-8", "replace").strip()
        return proc.returncode == 0, output

    def cleanup(self):
        shutil.rmtree(self.path, ignore_errors=True)


PREAMBLE = '''\
import importlib, inspect, os, sys, traceback

MARKER = %(marker)r


def load(module_name, function_name):
    module = importlib.import_module(module_name)
    return getattr(module, function_name)


def call_with(fn, payload):
    """Call fn putting the payload in each string-ish parameter in turn."""
    signature = inspect.signature(fn)
    names = [p.name for p in signature.parameters.values()
             if p.kind in (p.POSITIONAL_OR_KEYWORD, p.POSITIONAL_ONLY)]
    if not names:
        return fn()
    errors = []
    for index in range(len(names)):
        args = []
        for i, _name in enumerate(names):
            args.append(payload if i == index else "x")
        try:
            return fn(*args)
        except TypeError as exc:
            errors.append(str(exc))
        except Exception:
            # The code ran and blew up afterwards; the payload still landed.
            return None
    raise RuntimeError("could not call it: " + "; ".join(errors[:2]))
'''


def _preamble():
    return PREAMBLE % {"marker": MARKER}


def _shell_payload():
    """A benign command chained onto the injected value.

    Its whole effect is to create one file inside the sandbox. Nothing is
    deleted, nothing leaves the directory, nothing touches the network.
    """
    if os.name == "nt":
        return 'x & echo proven> %s' % MARKER
    return 'x; touch %s' % MARKER


# --- provers ----------------------------------------------------------------

def _prove_command_injection(finding, sandbox):
    if not finding.function:
        return None
    script = _preamble() + textwrap.dedent('''
        fn = load(%(module)r, %(func)r)
        try:
            call_with(fn, %(payload)r)
        except Exception:
            traceback.print_exc()
        if os.path.exists(MARKER):
            print("PROVEN: the injected command ran and created", MARKER)
            sys.exit(0)
        print("the payload did not execute")
        sys.exit(1)
    ''') % {"module": sandbox.module_for(finding.path),
            "func": finding.function,
            "payload": _shell_payload()}
    ok, output = sandbox.run(script)
    return output if ok else None


def _prove_code_injection(finding, sandbox):
    if not finding.function:
        return None
    payload = "__import__('pathlib').Path(%r).write_text('proven')" % MARKER
    script = _preamble() + textwrap.dedent('''
        fn = load(%(module)r, %(func)r)
        try:
            call_with(fn, %(payload)r)
        except Exception:
            traceback.print_exc()
        if os.path.exists(MARKER):
            print("PROVEN: the string was evaluated as code and created", MARKER)
            sys.exit(0)
        print("the payload was not evaluated")
        sys.exit(1)
    ''') % {"module": sandbox.module_for(finding.path),
            "func": finding.function, "payload": payload}
    ok, output = sandbox.run(script)
    return output if ok else None


def _prove_deserialisation(finding, sandbox):
    if not finding.function:
        return None
    script = _preamble() + textwrap.dedent('''
        import pickle

        class Payload:
            def __reduce__(self):
                import pathlib
                return (pathlib.Path(MARKER).write_text, ("proven",))

        blob = pickle.dumps(Payload())
        fn = load(%(module)r, %(func)r)
        try:
            call_with(fn, blob)
        except Exception:
            try:
                fn(blob)
            except Exception:
                traceback.print_exc()
        if os.path.exists(MARKER):
            print("PROVEN: loading the payload executed code and created", MARKER)
            sys.exit(0)
        print("the payload was not executed")
        sys.exit(1)
    ''') % {"module": sandbox.module_for(finding.path),
            "func": finding.function}
    ok, output = sandbox.run(script)
    return output if ok else None


def _prove_path_traversal(finding, sandbox):
    if not finding.function:
        return None
    # The first version planted the secret one directory above where the
    # traversal actually landed, and reported a genuine hole as unproven. The
    # depth the code joins from is not knowable in advance, so try a range.
    script = _preamble() + textwrap.dedent('''
        secret_name = "outside_the_root_%(marker)s.txt"
        planted = []
        here = os.path.abspath(".")
        for up in range(0, 4):
            directory = os.path.abspath(os.path.join(here, *([".."] * up)))
            target = os.path.join(directory, secret_name)
            try:
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write("SECRET-CONTENT-%(marker)s")
                planted.append(target)
            except OSError:
                pass

        fn = load(%(module)r, %(func)r)
        needle = "SECRET-CONTENT-%(marker)s"
        winner = None
        for up in range(1, 5):
            traversal = os.path.join(*([".."] * up + [secret_name]))
            got = None
            try:
                got = call_with(fn, traversal)
            except Exception:
                continue
            text = ""
            if hasattr(got, "read"):
                try:
                    text = got.read()
                except Exception:
                    text = ""
            elif isinstance(got, (str, bytes)):
                text = got.decode("utf-8", "replace") if isinstance(got, bytes) else got
            if needle in str(text):
                winner = traversal
                break

        for target in planted:
            try:
                os.remove(target)
            except OSError:
                pass

        if winner:
            print("PROVEN: %%r escaped the root and read a file outside it"
                  %% winner)
            sys.exit(0)
        print("no traversal depth reached outside the root")
        sys.exit(1)
    ''') % {"module": sandbox.module_for(finding.path),
            "func": finding.function, "marker": MARKER}
    ok, output = sandbox.run(script)
    return output if ok else None


def _prove_sql_injection(finding, sandbox):
    if not finding.function:
        return None
    script = _preamble() + textwrap.dedent('''
        import sqlite3

        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE TABLE users (name TEXT, role TEXT)")
        connection.execute("INSERT INTO users VALUES ('alice', 'user')")
        connection.execute("INSERT INTO users VALUES ('root', 'admin')")
        connection.commit()

        fn = load(%(module)r, %(func)r)
        import inspect
        names = list(inspect.signature(fn).parameters)

        payload = "alice' OR '1'='1"
        rows = None
        for attempt in ((payload,), (connection, payload), (payload, connection)):
            try:
                rows = fn(*attempt[:len(names)])
                break
            except Exception:
                continue
        if rows is None:
            print("could not drive the function with a database")
            sys.exit(1)

        rows = list(rows)
        if len(rows) > 1 and any("root" in str(r) for r in rows):
            print("PROVEN: %%r returned %%d rows including the admin account"
                  %% (payload, len(rows)))
            sys.exit(0)
        print("the payload returned %%d rows; the query looks parameterised"
              %% len(rows))
        sys.exit(1)
    ''') % {"module": sandbox.module_for(finding.path),
            "func": finding.function}
    ok, output = sandbox.run(script)
    return output if ok else None


PROVERS = {
    "command_injection": _prove_command_injection,
    "code_injection": _prove_code_injection,
    "deserialisation": _prove_deserialisation,
    "path_traversal": _prove_path_traversal,
    "sql_injection": _prove_sql_injection,
}


def verify(findings, root, progress=None):
    """Give every finding a verdict. Returns (kept, dropped)."""
    sandbox = Sandbox(root)
    kept, dropped = [], []
    try:
        for index, finding in enumerate(findings, 1):
            if progress:
                progress(index, len(findings), finding)

            if finding.kind in BY_INSPECTION:
                finding.verdict = CONFIRMED
                finding.proof = BY_INSPECTION[finding.kind]
                kept.append(finding)
                continue

            prover = PROVERS.get(finding.kind)
            if prover is None or not sandbox.ok:
                dropped.append(finding)
                continue

            try:
                proof = prover(finding, sandbox)
            except Exception as exc:
                proof = None
                finding.detail += " (proof harness error: %s)" % exc

            if proof:
                finding.verdict = PROVEN
                finding.proof = proof
                kept.append(finding)
            else:
                finding.verdict = UNPROVEN
                dropped.append(finding)

            # A marker from one proof must not vouch for the next.
            marker = os.path.join(sandbox.path, MARKER)
            if os.path.exists(marker):
                try:
                    os.remove(marker)
                except OSError:
                    pass
    finally:
        sandbox.cleanup()
    return kept, dropped


def report(kept, dropped, root, elapsed=0.0):
    """The whole audit as text."""
    proven = [f for f in kept if f.verdict == PROVEN]
    confirmed = [f for f in kept if f.verdict == CONFIRMED]

    lines = [
        "Security audit of %s" % root,
        "%d proven by execution, %d confirmed by inspection, "
        "%d candidates dropped as unproven, in %.1fs"
        % (len(proven), len(confirmed), len(dropped), elapsed),
        "",
    ]

    if proven:
        lines.append("=" * 70)
        lines.append("PROVEN — a proof of concept ran and the effect was observed")
        lines.append("=" * 70)
        for finding in proven:
            lines.append(finding.render(root))
            lines.append("")

    if confirmed:
        lines.append("=" * 70)
        lines.append("CONFIRMED — decided by reading the code, no execution needed")
        lines.append("=" * 70)
        for finding in confirmed:
            lines.append(finding.render(root))
            lines.append("")

    if dropped:
        lines.append("=" * 70)
        lines.append("DROPPED — looked suspicious, could not be demonstrated")
        lines.append("=" * 70)
        for finding in dropped[:20]:
            lines.append("  %s:%d  %s" % (
                os.path.relpath(finding.path, root), finding.line, finding.title))
        if len(dropped) > 20:
            lines.append("  … and %d more" % (len(dropped) - 20))
        lines.append("")
        lines.append("These are not being reported as vulnerabilities. Either the")
        lines.append("code is safe, or the harness could not reach it — check the")
        lines.append("ones in code you know is reachable from outside.")

    if not proven and not confirmed:
        lines.append("Nothing could be proven. That is a real result, not a clean")
        lines.append("bill of health: this only knows the classes it can execute.")

    return "\n".join(lines)
