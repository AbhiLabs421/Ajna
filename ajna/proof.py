"""Make a claimed fix prove itself.

Every agent says "fixed". Almost none can show it. The claim is cheap and the
check is not, so the check gets skipped, and a weak model learns that saying
the words is enough.

The check is mechanical, though, and it is this: run the test against the code
as it was *before* the change, and against the code as it is *now*. A fix that
works has a signature nothing else has -- the test fails on the old code and
passes on the new one.

    before  after   verdict
    fail    pass    PROVEN      the change is what made the test pass
    pass    pass    VACUOUS     the test never exercised the bug
    fail    fail    NOT FIXED   the change did not do it
    pass    fail    REGRESSION  the change broke something that worked

Only the first is a fix. The second is the interesting one: a test written
after the fact that passes on the broken code proves nothing at all, and that
is the single most common way a green test run means nothing.

The "before" state comes from the checkpoint the harness already takes before
every write, so nothing extra has to be remembered. The test files themselves
are excluded from that rollback -- the whole point is the *new* test against
the *old* code.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time

PROVEN = "PROVEN"
VACUOUS = "VACUOUS"
NOT_FIXED = "NOT FIXED"
REGRESSION = "REGRESSION"
INCONCLUSIVE = "INCONCLUSIVE"

DEFAULT_TIMEOUT = 180
MAX_OUTPUT = 6000

# Signs that the "before" run never got as far as executing the test. Without
# this check a missing import reads as "the test failed", and a fix that
# changed nothing gets a PROVEN it did not earn.
NEVER_RAN = (
    "modulenotfounderror", "importerror", "no module named",
    "error collecting", "collection error", "no tests ran",
    "cannot import name", "syntaxerror", "indentationerror",
    "usage:", "unrecognized arguments", "file or directory not found",
)


class Outcome:
    __slots__ = ("verdict", "before_code", "after_code", "before_output",
                 "after_output", "command", "seconds", "note")

    def __init__(self, verdict, command):
        self.verdict = verdict
        self.command = command
        self.before_code = None
        self.after_code = None
        self.before_output = ""
        self.after_output = ""
        self.seconds = 0.0
        self.note = ""

    @property
    def proven(self):
        return self.verdict == PROVEN

    def render(self):
        lines = ["%s  —  %s" % (self.verdict, _explain(self.verdict)),
                 "  command: %s" % self.command,
                 "  on the code before the change: %s"
                 % _describe(self.before_code),
                 "  on the code as it is now:      %s"
                 % _describe(self.after_code)]
        if self.note:
            lines.append("  %s" % self.note)
        if self.verdict != PROVEN:
            tail = (self.after_output if self.verdict in (NOT_FIXED, REGRESSION)
                    else self.before_output)
            for line in (tail or "").strip().splitlines()[-12:]:
                lines.append("    " + line)
        lines.append("  took %.1fs" % self.seconds)
        return "\n".join(lines)


def _describe(code):
    if code is None:
        return "did not run"
    return "passed" if code == 0 else "failed (exit %d)" % code


def _explain(verdict):
    return {
        PROVEN: "the test fails without the change and passes with it",
        VACUOUS: "the test passes on the unfixed code too, so it proves nothing",
        NOT_FIXED: "the test still fails after the change",
        REGRESSION: "the test passed before the change and fails now",
        INCONCLUSIVE: "the run on the old code never reached the test",
    }.get(verdict, "")


# --- the two worlds ---------------------------------------------------------

def _copy_project(root, destination):
    shutil.copytree(root, destination, symlinks=False,
                    ignore=shutil.ignore_patterns(
                        ".git", "__pycache__", "node_modules", ".venv", "venv",
                        "dist", "build", "*.pyc", ".ajna"))


def _restore(sandbox, root, snapshot, keep):
    """Put the old bytes back, except for the files that carry the test.

    Rolling the test file back too would delete it, and the before-run would
    have nothing to execute. The new test against the old code is exactly the
    measurement.
    """
    keep_abs = {os.path.normcase(os.path.abspath(p)) for p in keep}
    restored, removed = [], []

    for path, blob in snapshot.items():
        absolute = os.path.abspath(path)
        if os.path.normcase(absolute) in keep_abs:
            continue
        try:
            relative = os.path.relpath(absolute, root)
        except ValueError:
            continue
        if relative.startswith(".."):
            continue
        target = os.path.join(sandbox, relative)

        if blob is None:
            # The file did not exist before the change.
            if os.path.exists(target):
                try:
                    os.remove(target)
                    removed.append(relative)
                except OSError:
                    pass
            continue
        try:
            parent = os.path.dirname(target)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(blob)
            restored.append(relative)
        except OSError:
            pass
    return restored, removed


def _run(command, cwd, cfg, timeout):
    from .tools.shell import _run as run_shell, _shell_command

    argv, _kind = _shell_command(command, (cfg or {}).get("shell"))
    if argv is None:
        return None, "no shell available"
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # A test must exercise the sandbox copy, not the installed package.
    env["PYTHONPATH"] = cwd + os.pathsep + env.get("PYTHONPATH", "")
    try:
        code, raw, timed_out = run_shell(argv, cwd, env, timeout)
    except OSError as exc:
        return None, "could not run: %s" % exc
    output = raw.decode("utf-8", "replace").replace("\r\n", "\n").strip()
    if timed_out:
        return None, "timed out after %ds\n%s" % (timeout, output[-MAX_OUTPUT:])
    return code, output[-MAX_OUTPUT:]


def _never_ran(output):
    lowered = (output or "").lower()
    return any(marker in lowered for marker in NEVER_RAN)


# --- the check ---------------------------------------------------------------

def differential(root, snapshot, command, test_files=(), cfg=None,
                 timeout=DEFAULT_TIMEOUT):
    """Run `command` against the old code and the new. Returns an Outcome.

    `snapshot` maps absolute path -> bytes as they were before the change, or
    None for a file that did not exist.
    """
    outcome = Outcome(INCONCLUSIVE, command)
    started = time.time()
    root = os.path.abspath(root)

    workspace = tempfile.mkdtemp(prefix="ajna-proof-")
    before_dir = os.path.join(workspace, "before")
    after_dir = os.path.join(workspace, "after")
    try:
        try:
            _copy_project(root, before_dir)
            _copy_project(root, after_dir)
        except (OSError, shutil.Error) as exc:
            outcome.note = "could not copy the project: %s" % exc
            return outcome

        restored, removed = _restore(before_dir, root, snapshot, test_files)
        if not restored and not removed:
            outcome.note = ("nothing could be rolled back — there is no "
                            "recorded 'before' state for this change")
            return outcome

        outcome.after_code, outcome.after_output = _run(
            command, after_dir, cfg, timeout)
        outcome.before_code, outcome.before_output = _run(
            command, before_dir, cfg, timeout)

        if outcome.before_code is None or outcome.after_code is None:
            outcome.note = "the test could not be run in both worlds"
            return outcome

        before_ok = outcome.before_code == 0
        after_ok = outcome.after_code == 0

        if not before_ok and _never_ran(outcome.before_output):
            outcome.verdict = INCONCLUSIVE
            outcome.note = (
                "the run on the old code failed before reaching the test — "
                "an import or collection error, not the bug. Point the command "
                "at a test that the old code can at least load.")
            return outcome

        if not before_ok and after_ok:
            outcome.verdict = PROVEN
            outcome.note = "rolled back %d file(s): %s" % (
                len(restored) + len(removed),
                ", ".join((restored + removed)[:6]))
        elif before_ok and after_ok:
            outcome.verdict = VACUOUS
            outcome.note = ("write a test that fails on the old behaviour, or "
                            "the fix is not the reason this passes")
        elif not before_ok and not after_ok:
            outcome.verdict = NOT_FIXED
        else:
            outcome.verdict = REGRESSION
        return outcome
    finally:
        outcome.seconds = time.time() - started
        shutil.rmtree(workspace, ignore_errors=True)


def snapshot_from_checkpoint(marks, turn=None):
    """The state of every file a turn touched, as it was before that turn."""
    if marks is None:
        return {}
    turns = marks.turns()
    if not turns:
        return {}
    target = turns[0] if turn is None else turn

    snapshot = {}
    for entry in marks.entries:
        if entry["turn"] != target:
            continue
        path = entry["path"]
        if path in snapshot:
            continue          # the first record is the oldest state
        if not entry["existed"]:
            snapshot[path] = None
            continue
        blob = entry.get("blob")
        if blob and os.path.exists(blob):
            try:
                with open(blob, "rb") as fh:
                    snapshot[path] = fh.read()
            except OSError:
                pass
    return snapshot


def guess_command(root, test_files=()):
    """A test command that is likely to work here."""
    if test_files:
        joined = " ".join('"%s"' % os.path.relpath(p, root) for p in test_files)
        if _has(root, "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"):
            return "python -m pytest -q %s" % joined
        return "python -m unittest %s" % " ".join(
            os.path.relpath(p, root).replace(os.sep, ".")[:-3]
            for p in test_files if p.endswith(".py"))
    if os.path.isdir(os.path.join(root, "tests")):
        return "python -m unittest discover -s tests"
    return "python -m unittest discover"


def _has(root, *names):
    return any(os.path.isfile(os.path.join(root, name)) for name in names)
