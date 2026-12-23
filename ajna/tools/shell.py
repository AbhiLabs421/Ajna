"""Shell tool.

Commands are the one place an agent can do real damage, so this module keeps
two guardrails: a hard blocklist that never runs, and a permission callback
for everything else that is not a known read-only command.
"""

import os
import re
import shutil
import subprocess
import time

from . import Result, register
from .. import ui

MAX_OUTPUT = 30000
DEFAULT_TIMEOUT = 120

# Each entry: candidate executables, the flags that mean "run this string",
# and the syntax note the model is told about.
#
# CMD_RAW below lists the shells that must be handed a raw command line rather
# than an argv list. This is not a style choice: subprocess joins an argv list
# using MS C runtime rules, which escape an inner double quote as \" -- syntax
# cmd.exe does not implement. `cmd /c` given python -c "print(6*7)" that way
# exits 0 and prints nothing, so the agent sees a successful empty run.
# PowerShell needs exactly the opposite; handed a raw line it mis-parses the
# same command. Verified against both, plus bash, before being written down.
SHELL_SPECS = {
    "powershell": (
        ("pwsh", "powershell.exe", "powershell"),
        ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"],
        "PowerShell. Use cmdlets (Get-ChildItem, Test-Path), $env:VAR for "
        "environment variables, and `;` to chain. Note that `&&` and `||` do "
        "not work in Windows PowerShell 5.1.",
    ),
    "cmd": (
        ("cmd.exe", "cmd"),
        ["/d", "/s", "/c"],
        "Windows cmd.exe. Use `dir`, `type`, `copy`, `set VAR=value`, `%VAR%`, "
        "and `&&` to chain. PowerShell cmdlets and POSIX syntax will not work.",
    ),
    "bash": (
        ("bash", "bash.exe"),
        ["-lc"],
        "bash. Use POSIX syntax: `ls`, `cat`, `grep`, `$VAR`, `&&`, pipes. "
        "On Windows this is Git Bash, so use forward slashes in paths.",
    ),
    "sh": (
        ("sh", "dash", "sh.exe"),
        ["-c"],
        "POSIX sh. Keep to portable syntax; bashisms may not work.",
    ),
    "zsh": (("zsh",), ["-c"], "zsh. POSIX syntax with zsh extensions."),
}

CHOICES = ("auto", "powershell", "cmd", "bash", "sh", "zsh")

# Shells that need a raw command line instead of an argv list.
RAW_COMMAND_LINE = {"cmd"}


def _locate(candidates):
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    return None


def default_kind():
    """What `auto` resolves to on this machine."""
    if os.name == "nt":
        return "powershell"
    current = os.path.basename(os.environ.get("SHELL", "") or "")
    return current if current in SHELL_SPECS else "sh"


def available():
    """Shells actually installed here, in a sensible offer order."""
    order = ("powershell", "cmd", "bash", "zsh", "sh")
    return [k for k in order if _locate(SHELL_SPECS[k][0])]


def resolve(kind):
    """Return (kind, executable, flags, syntax_note) or (kind, None, ...)."""
    kind = (kind or "auto").strip().lower()
    if kind in ("", "auto", "all", "default"):
        kind = default_kind()
    if kind not in SHELL_SPECS:
        kind = default_kind()
    candidates, flags, note = SHELL_SPECS[kind]
    return kind, _locate(candidates), flags, note


def describe(kind):
    """One line naming the shell in force, for the system prompt."""
    kind, executable, _flags, note = resolve(kind)
    if not executable:
        return "%s (NOT INSTALLED — the shell tool will fail)" % kind
    return "%s — %s" % (kind, note)

# Commands that are never worth the risk of a mistaken match.
BLOCKED = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*[rf]", re.I), "recursive/forced delete"),
    (re.compile(r"\b(mkfs|fdisk|diskpart)\b", re.I), "disk formatting"),
    (re.compile(r"\bdd\s+.*of=/dev/", re.I), "raw device write"),
    (re.compile(r":\(\)\s*\{.*\|.*&\s*\}\s*;", re.S), "fork bomb"),
    (re.compile(r"\bRemove-Item\b.*-Recurse.*-Force", re.I), "recursive/forced delete"),
    (re.compile(r"\bFormat-Volume\b", re.I), "disk formatting"),
    (re.compile(r"\bcurl\b[^|;]*\|\s*(ba)?sh", re.I), "piping a download into a shell"),
    (re.compile(r"\biwr\b[^|;]*\|\s*iex", re.I), "piping a download into a shell"),
    (re.compile(r"\bgit\s+push\b.*--force", re.I), "force push"),
    (re.compile(r"\bshutdown\b|\bReboot-Computer\b", re.I), "shutting the machine down"),
]

# Read-only commands that do not need a prompt every time.
SAFE_PREFIXES = (
    "git status", "git log", "git diff", "git branch", "git show", "git remote",
    "ls", "dir", "pwd", "cat", "type", "echo", "which", "where", "whoami",
    "node --version", "python --version", "py --version", "npm ls", "pip list",
    "git rev-parse", "git config --get", "date", "hostname", "uname",
    "Get-ChildItem", "Get-Location", "Get-Content", "Test-Path",
)


def _shell_command(command, kind):
    """Return what to hand subprocess for `command`, and the shell it uses.

    The first element is either a list (argv) or a string (a raw command
    line); see RAW_COMMAND_LINE for why that distinction has to exist.
    """
    kind, executable, flags, _note = resolve(kind)
    if not executable:
        return None, kind
    if kind in RAW_COMMAND_LINE:
        return '"%s" %s "%s"' % (executable, " ".join(flags), command), kind
    if kind == "powershell":
        # `powershell -Command` collapses every failure to exit 1, so a
        # command that exits 3 is indistinguishable from one that exits 7.
        # Re-raising $LASTEXITCODE hands the real number back.
        command = ("$ErrorActionPreference='Continue'; %s; "
                   "if ($LASTEXITCODE -ne $null) { exit $LASTEXITCODE }" % command)
    return [executable] + flags + [command], kind


def _spawn(argv, cwd, env):
    """Start the command in its own process group, so the whole tree is killable."""
    kwargs = {"cwd": cwd, "env": env, "stdout": subprocess.PIPE,
              "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(argv, **kwargs)


def kill_tree(proc):
    """Kill the process and everything it started.

    Killing only the direct child leaves the interesting process alive: the
    shell exits, the server it launched keeps running and keeps the port. A
    `python server.py` survived a killed session by five minutes and two of
    them were still holding ports afterwards.
    """
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _run(argv, cwd, env, timeout, cap=MAX_OUTPUT * 2):
    """Run to completion or to the deadline. Returns (code, output, timed_out).

    subprocess.run's own timeout is not enough here. It raises on schedule,
    kills the direct child, and then calls communicate() to drain the pipes —
    which blocks forever if a grandchild inherited stdout and is still running.
    A `shell` call with timeout=8 was measured still hanging at 90 seconds.

    So the output is drained by a thread that cannot block the deadline, and
    the deadline kills the whole tree rather than one process.
    """
    import threading

    proc = _spawn(argv, cwd, env)
    chunks = []
    size = [0]

    def drain():
        try:
            for block in iter(lambda: proc.stdout.read(8192), b""):
                if size[0] < cap:
                    chunks.append(block)
                    size[0] += len(block)
        except Exception:
            pass
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()

    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(proc)

    # Give the reader a moment to finish; never wait on it, because a stuck
    # grandchild would take the deadline with it.
    reader.join(timeout=2)
    code = proc.poll()
    return (code if code is not None else -1), b"".join(chunks), timed_out


STARTUP_GRACE = 2.0

_shell_startup = {}


def shell_startup_cost(kind=None):
    """How long this machine takes to open *this* shell, measured once.

    The grace was a fixed two seconds, and on this laptop PowerShell needs
    **2.74s** just to reach its first command -- antivirus, a profile, module
    autoloading, it varies enormously between machines. On any of them the
    window closed before the command inside had started, so a process that
    died was reported as running and the agent spent the session talking to
    a port with nothing behind it. That is the exact failure this check
    exists to prevent, and a constant could not prevent it.

    The first fix measured PowerShell and stopped there, which was the same
    mistake one level down: the shell is configurable, and somebody who
    picked `cmd` would have had their grace sized against a shell they never
    run -- cmd opens in a few milliseconds, so every healthy job would have
    waited seconds for nothing. Whatever is configured is what gets timed.

    Cached per shell, so it costs one start of each shell actually used.
    """
    kind, executable, flags, _note = resolve(kind)
    if kind in _shell_startup:
        return _shell_startup[kind]
    if not executable:
        _shell_startup[kind] = 0.0
        return 0.0

    # Through the same path a real job takes, so a shell that needs a
    # command line rather than an argv list is timed the way it is used.
    probe, _kind = _shell_command("exit 0", kind)
    started = time.time()
    try:
        subprocess.run(probe, capture_output=True, timeout=30,
                       stdin=subprocess.DEVNULL,
                       shell=isinstance(probe, str))
        _shell_startup[kind] = time.time() - started
    except Exception:                                           # noqa: BLE001
        _shell_startup[kind] = 0.0
    return _shell_startup[kind]


def effective_grace(kind=None, base=STARTUP_GRACE):
    """Long enough for the shell to open and the command to say something."""
    return max(base, shell_startup_cost(kind) + base)


def _survived_the_first_second(job, grace=None, kind=None):
    """Did the command get past starting up, or did it die on the spot?

    This used to be a flat `time.sleep(0.4)`, and the margin was not thin but
    absent. Measured on an idle machine: a command that does nothing but exit
    takes **0.70s** to get there through this path, because the shell wrapper
    starts before the interpreter does. The check was looking at 0.4s and
    seeing a process that had not finished starting, so it called it healthy.

    The failure is quiet and expensive. A server that died on the spot is
    reported as started, and the agent spends the rest of the session making
    requests to a port with nothing behind it — every one of them failing for
    a reason the transcript does not contain.

    Polling inverts the cost. A command that dies is caught the moment it
    dies, sooner than the old fixed wait ever returned. The ceiling is paid
    only by a job that really is running, once, against a process meant to
    live for minutes — and `wait_for` skips it entirely, which is the
    recommended way to start a server anyway.
    """
    if grace is None:
        grace = effective_grace(kind)
    deadline = time.time() + grace
    while time.time() < deadline:
        if not job.running:
            return False
        time.sleep(0.025)
    return job.running


def _start_background(ctx, command, workdir, env, argv, wait_for, timeout):
    """Launch a job and, if asked, wait until it says it is ready."""
    from .. import procs

    procs.reap()
    try:
        job = procs.start(command, workdir, env, argv)
    except RuntimeError as exc:
        return Result.fail(str(exc))
    except OSError as exc:
        return Result.fail("could not start %s: %s" % (command, exc))

    if wait_for:
        deadline = max(2, min(int(timeout or 60), 300))
        outcome = job.wait_for(wait_for, deadline)
        log = job.read_log(4000).strip()
        if outcome == "exited":
            return Result.fail(
                "%s [%s] exited with code %s before printing %r.\n\n%s"
                % (command, job.id, job.code, wait_for, log or "(no output)"))
        if outcome == "timeout":
            return Result(
                "%s [%s] is still running but has not printed %r after %ds. "
                "It may still be starting, or the text may be wrong.\n\n%s"
                % (command, job.id, wait_for, deadline, log or "(no output yet)"),
                display=ui.c("  %s running, not ready yet" % job.id, "byellow"),
                meta={"job": job.id, "ready": False})
        return Result(
            "%s is running in the background as %s and is ready — %r appeared "
            "in its output.\n\n%s\n\nRead more with job(action=\"logs\", id=%r), "
            "stop it with job(action=\"stop\", id=%r)."
            % (command, job.id, wait_for, log, job.id, job.id),
            display=ui.c("  %s ready in %.1fs" % (job.id, job.uptime()), "bgreen"),
            meta={"job": job.id, "ready": True})

    if not _survived_the_first_second(job, kind=ctx.cfg.get("shell")):
        return Result.fail(
            "%s [%s] exited immediately with code %s.\n\n%s"
            % (command, job.id, job.code, job.read_log(4000).strip() or "(no output)"))

    return Result(
        "%s is running in the background as %s. Read its output with "
        "job(action=\"logs\", id=%r); stop it with job(action=\"stop\", id=%r). "
        "It is killed automatically when this session ends."
        % (command, job.id, job.id, job.id),
        display=ui.c("  started %s" % job.id, "bgreen"),
        meta={"job": job.id})


TEST_RUNNERS = ("unittest", "pytest", "py.test", "nosetests", "go test",
                "cargo test", "npm test", "npm run test", "yarn test",
                "jest", "vitest", "mocha", "rspec", "phpunit", "gradle test",
                "mvn test", "dotnet test", "tox")

# unittest -v prints "name (module.Class) ... " before running, and the result
# on the same line afterwards. pytest -v prints "path::name PASSED".
_UNITTEST_LINE = re.compile(r"^(\w+)\s+\(([\w.]+)\)\s*\.\.\.\s*(.*)$")
_PYTEST_LINE = re.compile(r"^(\S+::\S+)\s*(.*)$")
_VERDICTS = ("ok", "fail", "error", "skip", "expected failure",
             "unexpected success", "passed", "failed", "xfail", "xpass")


def looks_like_a_test_run(command):
    lowered = (command or "").lower()
    return any(runner in lowered for runner in TEST_RUNNERS)


def last_test_started(output):
    """The test that began and never reported a result, if the output says.

    Only a verbose run names its tests as it goes. A run of dots cannot be
    attributed, and saying so is more use than guessing.
    """
    hung = None
    for line in (output or "").splitlines():
        line = line.rstrip()
        if not line:
            continue
        for pattern, group in ((_UNITTEST_LINE, 1), (_PYTEST_LINE, 1)):
            match = pattern.match(line.strip())
            if not match:
                continue
            verdict = (match.group(match.lastindex) or "").strip().lower()
            if any(verdict.startswith(v) for v in _VERDICTS):
                hung = None            # it finished; not this one
            else:
                hung = match.group(group)
            break
    return hung


def _hung_test_report(command, timeout, output, tail):
    hung = last_test_started(output)
    lines = ["%s did not finish within %ds. It and everything it started were "
             "stopped." % (command, timeout)]

    if hung:
        lines.append("")
        lines.append("The last test to start and never report a result was %s. "
                     "That is where it hung." % hung)
    else:
        lines.append("")
        lines.append("The output does not name which test hung. Re-run with "
                     "-v so each test prints its name before it runs, and the "
                     "last name without a result is the one.")

    lines += [
        "",
        "A suite that never finishes reports nothing, which is worse than one "
        "that fails. The usual cause is an unbounded wait: reading a "
        "subprocess pipe (`proc.stdout.readline()`) has no timeout, so a "
        "process that prints nothing and stays alive blocks for ever — and any "
        "deadline further down the loop is never reached.",
        "",
        "Output before it was stopped:",
        tail or "(none)",
    ]
    return "\n".join(lines)


def is_safe(command):
    stripped = command.strip()
    return any(stripped.lower().startswith(p.lower()) for p in SAFE_PREFIXES)


def blocked_reason(command):
    for pattern, reason in BLOCKED:
        if pattern.search(command):
            return reason
    return None


@register(
    "shell",
    """
    Run a shell command in the workspace and return its output.
    Which shell is in force is stated in the Environment section — write your
    command in that shell's syntax, not another's.
    Use it for builds, tests, git, and package managers. Prefer the dedicated
    read/edit/grep/glob tools for file work — they are faster and safer.
    Never use it for interactive commands; they will time out.
    """,
    {
        "command": {"type": "string", "description": "The command line to run."},
        "cwd": {"type": "string", "description": "Directory to run in (default: workspace root)."},
        "timeout": {"type": "integer", "description": "Seconds before the command is killed (default 120, max 600)."},
        "why": {"type": "string", "description": "One short line explaining the purpose, shown to the user."},
        "background": {
            "type": "boolean",
            "description": "Start the command and leave it running instead of "
                           "waiting for it. Use for dev servers, watchers, "
                           "`tail -f` — anything that never finishes on its "
                           "own. Returns a job id; read its output with the "
                           "`job` tool.",
        },
        "wait_for": {
            "type": "string",
            "description": "With background: block until this text appears in "
                           "the output, so you know the service is up before "
                           "you call it. For example \"Listening on\" or "
                           "\"compiled successfully\".",
        },
    },
    required=["command"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "shell %s" % (a.get("command", "?")[:60]),
)
def shell(ctx, command, cwd=None, timeout=None, why=None,
          background=False, wait_for=None):
    command = (command or "").strip()
    if not command:
        return Result.fail("empty command")

    reason = blocked_reason(command)
    if reason:
        return Result.fail(
            "refusing to run this command (%s). If it is genuinely intended, "
            "run it yourself." % reason)

    workdir = ctx.resolve(cwd) if cwd else ctx.root
    if not os.path.isdir(workdir):
        return Result.fail("%s is not a directory" % ctx.rel(workdir))

    if not is_safe(command):
        preview = ui.c("  $ " + command, "byellow")
        if why:
            preview += "\n" + ui.c("  " + why, "grey")
        if not ctx.permit("shell", command, preview):
            return Result.fail("user declined to run: %s" % command)

    argv, kind = _shell_command(command, ctx.cfg.get("shell"))
    if argv is None:
        return Result.fail(
            "the configured shell (%s) is not installed on this machine. "
            "Run /shell to pick another." % kind)

    timeout = max(1, min(int(timeout or DEFAULT_TIMEOUT), 600))
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    env["GIT_PAGER"] = "cat"
    env["PAGER"] = "cat"
    env["NO_COLOR"] = "1"

    if background:
        return _start_background(ctx, command, workdir, env, argv,
                                 wait_for, timeout)

    try:
        code, raw, timed_out = _run(argv, workdir, env, timeout)
    except FileNotFoundError as exc:
        return Result.fail("cannot start shell: %s" % exc)
    except OSError as exc:
        return Result.fail("failed to run command: %s" % exc)

    output = raw.decode("utf-8", "replace").replace("\r\n", "\n").strip()

    if timed_out:
        tail = "\n".join(output.splitlines()[-25:])
        # A hung test suite and a dev server both stop at the deadline, and
        # the advice for them is opposite. Telling someone whose tests hang to
        # "start it in another terminal" sends them the wrong way entirely.
        if looks_like_a_test_run(command):
            return Result.fail(_hung_test_report(command, timeout, output, tail))
        return Result.fail(
            "%s ran for %ds without finishing, so it and everything it started "
            "were stopped.\n\nThis is what a long-lived process looks like — a "
            "dev server, a watcher, `tail -f`. There is no way to leave one "
            "running from here, so start it yourself in another terminal and "
            "tell me the URL.\n\nOutput before it was stopped:\n%s"
            % (command, timeout, tail or "(none)"))
    truncated = ""
    if len(output) > MAX_OUTPUT:
        head = output[: MAX_OUTPUT // 2]
        tail = output[-MAX_OUTPUT // 2:]
        output = head + "\n\n… [%d characters trimmed] …\n\n" % (
            len(output) - MAX_OUTPUT) + tail
        truncated = " (trimmed)"

    status = "exit %d" % code
    content = "$ %s\n%s\n%s" % (command, status, output or "(no output)")

    lines = output.splitlines()
    shown = lines[:20]
    display = "\n".join(ui.c("  " + line[:200], "grey") for line in shown)
    if len(lines) > 20:
        display += ui.c("\n  … %d more lines" % (len(lines) - 20), "grey")
    if code != 0:
        display = (ui.c("  exit %d%s" % (code, truncated), "bred")
                   + ("\n" + display if display else ""))

    return Result(content, display=display or ui.c("  " + status, "grey"),
                  error=code != 0,
                  meta={"code": code})
