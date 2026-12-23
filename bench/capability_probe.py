"""What can Claude Code or Codex do here that ajna cannot?

Each probe exercises one capability and reports what actually happened, not
what the code looks like it should do. A probe "fails" when ajna cannot do the
thing at all, or does it badly enough that a user would notice.

    python bench/capability_probe.py
    python bench/capability_probe.py multiline shell_interactive
"""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, index as idx, tools     # noqa: E402
from ajna.tools import files, search, shell      # noqa: E402

RESULTS = []


def probe(name, capability):
    def wrap(fn):
        RESULTS.append((name, capability, fn))
        return fn
    return wrap


def ctx(root=None):
    return tools.Context(root or tempfile.mkdtemp(), config.load(),
                         permit=lambda *a, **k: True)


def workspace(files_map):
    directory = tempfile.mkdtemp()
    for name, body in files_map.items():
        path = os.path.join(directory, name.replace("/", os.sep))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode, data = ("wb", body) if isinstance(body, bytes) else ("w", body)
        with open(path, mode, **({} if isinstance(body, bytes)
                                 else {"encoding": "utf-8", "newline": "\n"})) as fh:
            fh.write(data)
    return directory


# --- input handling ---------------------------------------------------------

@probe("multiline", "pasting a multi-line block into the prompt")
def multiline():
    """Drive the real reader with a simulated paste."""
    import builtins

    from ajna import cli

    pasted = ["Traceback (most recent call last):\n",
              '  File "a.py", line 3\n',
              "ValueError: bad\n"]
    supplied = list(pasted)

    class FakeStdin:
        def isatty(self):
            return True

        def readline(self):
            return supplied.pop(0) if supplied else ""

    def fake_input(prompt=""):
        return supplied.pop(0).rstrip("\n") if supplied else ""

    saved = (sys.stdin, builtins.input, cli._windows_input_pending)
    sys.stdin, builtins.input = FakeStdin(), fake_input
    cli._windows_input_pending = lambda timeout=0.02: bool(supplied)
    try:
        text = cli.read_input("> ")
    finally:
        sys.stdin, builtins.input, cli._windows_input_pending = saved

    got = len(text.splitlines())
    if got != len(pasted):
        return False, ("a pasted block arrives one line at a time; %d of %d "
                       "lines made it into the message" % (got, len(pasted)))
    return True, "a pasted burst is gathered into one message"


@probe("at_mention", "referring to a file inline, as @path/to/file")
def at_mention():
    from ajna import cli
    directory = workspace({"app.py": "def main():\n    return 42\n"})
    c = ctx(directory)
    text, attached = cli.expand_mentions("why does @app.py fail?", c)
    if not attached:
        return False, ("no @file expansion: the path is sent as literal text "
                       "and the model spends a tool call reading it")
    if "return 42" not in text:
        return False, "the mention was recognised but the file was not inlined"
    if not c.read_files:
        return False, "inlined but not marked read, so an edit would be refused"
    return True, "inlined and marked read, so an edit can follow immediately"


@probe("image", "reading a screenshot or diagram")
def image():
    directory = workspace({"shot.png": b"\x89PNG\r\n\x1a\n" + b"\x00" * 64})
    result = files.read(ctx(directory), "shot.png")
    if result.error:
        return False, "images are rejected as binary; there is no vision path"
    return True, "read"


# --- process handling -------------------------------------------------------

@probe("shell_interactive", "a command that stops and waits for input")
def shell_interactive():
    started = time.time()
    result = shell.shell(ctx(), 'python -c "input()"', timeout=5)
    took = time.time() - started
    if took > 8:
        return False, "hung for %.0fs instead of failing fast" % took
    if result.error:
        return True, "fails cleanly in %.1fs (stdin is /dev/null)" % took
    return True, "returned in %.1fs" % took


@probe("background", "starting a dev server and leaving it running")
def background():
    """Two separate questions, and only one of them is fixed.

    Does a long-lived command hang the agent? It used to: a timeout of 8s was
    still blocking at 90s, because subprocess.run drains a pipe a surviving
    grandchild holds open. That is fixed.

    Can the agent actually leave a server running? No. There is no tool for
    it. Do not let the first answer disguise the second.
    """
    directory = workspace({"serve.py": "import time\nprint('up', flush=True)\n"
                                       "time.sleep(120)\n"})
    started = time.time()
    result = shell.shell(ctx(directory), "python serve.py", timeout=4)
    took = time.time() - started

    if took > 20:
        return False, "still hangs: %.0fs for a 4s timeout" % took
    if not result.error:
        return False, "a foreground run of a server should still stop at its timeout"

    # The hang being fixed is not the capability. This is.
    from ajna import procs

    started = shell.shell(ctx(directory), "python serve.py", background=True,
                          wait_for="up", timeout=20)
    try:
        if started.error or not started.meta.get("job"):
            return False, "background start failed: %s" % started.content[:90]
        running = procs.get(started.meta["job"])
        if running is None or not running.running:
            return False, "the job did not stay running"
        return True, ("started as %s and left running; output readable, and "
                      "stopping it kills the whole tree" % running.id)
    finally:
        procs.clear()


@probe("concurrent", "two ajna sessions in the same workspace at once")
def concurrent():
    """Both read, then both write. The stale one must not clobber in silence."""
    directory = workspace({"a.txt": "one\n"})
    first, second = ctx(directory), ctx(directory)
    files.read(first, "a.txt")
    files.read(second, "a.txt")

    if files.write(second, "a.txt", "from second\n").error:
        return False, "the first writer was rejected, which is backwards"
    if not files.write(first, "a.txt", "from first\n").error:
        with open(os.path.join(directory, "a.txt"), encoding="utf-8") as fh:
            return False, ("the stale session overwrote the fresh one with no "
                           "warning; the file now reads %r" % fh.read().strip())
    return True, "the stale writer is told to re-read first"


# --- content handling -------------------------------------------------------

@probe("notebook", "editing a Jupyter notebook")
def notebook():
    body = ('{"cells":[{"cell_type":"code","source":["x = 1\\n"],'
            '"metadata":{},"outputs":[],"execution_count":null}],'
            '"metadata":{},"nbformat":4,"nbformat_minor":5}')
    directory = workspace({"nb.ipynb": body})
    import json as _json

    from ajna.tools import notebooks

    c = ctx(directory)
    result = files.read(c, "nb.ipynb")
    if result.error or "cell_type" in result.content:
        return False, ("a notebook reads as raw JSON, so an edit means "
                       "hand-editing escaped source strings")

    edited = notebooks.notebook(c, path="nb.ipynb", action="edit", cell=0,
                               source="x = 2\n")
    if edited.error:
        return False, "cells read but cannot be edited: %s" % edited.content[:80]
    with open(os.path.join(directory, "nb.ipynb"), encoding="utf-8") as fh:
        document = _json.load(fh)
    if "".join(document["cells"][0]["source"]).strip() != "x = 2":
        return False, "the edit did not land in the cell"
    return True, "cells are read and edited by number, and the JSON stays valid"


@probe("large_file", "a file bigger than the read cap")
def large_file():
    directory = tempfile.mkdtemp()
    path = os.path.join(directory, "big.log")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("line\n" * 600000)      # ~3 MB
    result = files.read(ctx(directory), "big.log")
    if result.error and "too large" in result.content:
        offset = files.read(ctx(directory), "big.log", offset=1, limit=10)
        if offset.error:
            return False, ("a 3 MB file cannot be read at all, not even with "
                           "offset and limit")
        return True, "offset read works"
    return True, "read"


@probe("docs_other_languages", "indexing a TypeScript or Go project")
def docs_other_languages():
    directory = workspace({
        "src/app.ts": "export function makeWidget(name: string) { return name }\n",
        "src/util.go": "package util\nfunc Compute(x int) int { return x * 2 }\n",
    })
    built = idx.build(directory)
    built.finalise()
    names = {d["n"] for d in built.docs}
    if not any("makeWidget" in n or "Compute" in n for n in names):
        return False, ("the index parses Python only; a TypeScript or Go "
                       "project gets an empty docs tool")
    return True, "indexed"


@probe("grep_other_languages", "searching a non-Python project")
def grep_other_languages():
    directory = workspace({
        "src/app.ts": "export function makeWidget(name: string) {}\n",
        "src/main.go": "func Compute(x int) int { return x * 2 }\n",
    })
    result = search.grep(ctx(directory), "makeWidget")
    if result.error or "app.ts" not in result.content:
        return False, "grep missed it"
    return True, "grep and glob are language agnostic"


@probe("unicode_paths", "files with non-ASCII names")
def unicode_paths():
    try:
        directory = workspace({"नमस्ते/файл.py": "def hello():\n    pass\n"})
    except (OSError, UnicodeError) as exc:
        return False, "could not even create the file: %s" % exc
    result = search.glob(ctx(directory), "**/*.py")
    if result.error or "файл" not in result.content:
        return False, "glob did not find a non-ASCII path"
    read = files.read(ctx(directory), os.path.join("नमस्ते", "файл.py"))
    if read.error:
        return False, "read failed on a non-ASCII path: %s" % read.content[:60]
    return True, "handled"


# --- session and workflow ---------------------------------------------------

@probe("hooks", "running a command automatically after every edit")
def hooks():
    """Run a hook that fails, and check the failure actually reaches the model.

    An earlier version of this probe checked whether the config had a "hooks"
    key, and passed the moment the key existed — before a single hook had ever
    run. A probe that can pass without exercising the thing is worse than no
    probe, because it retires the question.
    """
    import json as _json

    from ajna import hooks as hooks_mod

    directory = workspace({
        ".ajna/config.json": _json.dumps({"hooks": {"after_edit": [
            'python -c "import sys; print(\'LINT FAILED\'); sys.exit(1)"']}}),
    })
    c = ctx(directory)
    loaded = hooks_mod.load(directory, c.cfg)
    if not loaded.get("after_edit"):
        return False, "a project hook file is not picked up"
    report = hooks_mod.run("after_edit", loaded, directory, c.cfg, file="a.py")
    if "LINT FAILED" not in report:
        return False, "the hook ran but its failure never reached the model"
    return True, "project hooks run, and a failure lands in the tool result"


@probe("custom_commands", "project-defined slash commands or skills")
def custom_commands():
    from ajna import commands as commands_mod

    directory = workspace({
        ".ajna/commands/release.md":
            "description: Cut a release\nRun the release checklist for $ARGS.",
    })
    found = commands_mod.discover(directory)
    if "release" not in found:
        return False, "a command file in .ajna/commands is not picked up"
    rendered = found["release"].render("v2.1")
    if "v2.1" not in rendered:
        return False, "arguments are not substituted into the command"
    return True, "a team can ship its own workflow as /release"


@probe("worktree", "working on a branch without touching the checkout")
def worktree():
    """Build a repo, branch it, edit the branch, check the original is intact."""
    import subprocess as _sp

    from ajna import worktree as worktree_mod

    directory = workspace({"a.txt": "one\n"})
    for args in (["init", "-b", "main"], ["config", "user.email", "t@e.com"],
                 ["config", "user.name", "T"], ["add", "-A"],
                 ["commit", "-m", "first"]):
        _sp.run(["git"] + args, cwd=directory, stdout=_sp.DEVNULL,
                stderr=_sp.DEVNULL, timeout=60)

    try:
        tree = worktree_mod.create(directory)
    except worktree_mod.WorktreeError as exc:
        return False, str(exc)[:100]
    try:
        with open(os.path.join(tree.path, "a.txt"), "w", newline="\n") as fh:
            fh.write("changed by the agent\n")
        with open(os.path.join(directory, "a.txt")) as fh:
            if fh.read() != "one\n":
                return False, "the original checkout was modified after all"
        if not tree.changed_files():
            return False, "the change was not visible in the worktree"
        return True, ("the agent works on branch %s in a separate checkout; "
                      "your own files are untouched" % tree.branch)
    finally:
        try:
            tree.remove()
        except Exception:
            pass


@probe("nested_agents", "a sub-agent delegating further")
def nested_agents():
    from ajna.agent import MAX_DEPTH
    if MAX_DEPTH >= 3:
        return True, "depth %d" % MAX_DEPTH
    return False, ("sub-agents cannot spawn sub-agents (depth capped at %d), so "
                   "a wide job cannot be split recursively" % MAX_DEPTH)


@probe("huge_tool_output", "a command that prints megabytes")
def huge_tool_output():
    directory = tempfile.mkdtemp()
    result = shell.shell(ctx(directory),
                         'python -c "print(\'x\' * 200000)"', timeout=30)
    if len(result.content) > 60000:
        return False, "%d chars went into the context untrimmed" % len(result.content)
    return True, "trimmed to %d chars" % len(result.content)


def main():
    wanted = set(sys.argv[1:])
    print("=" * 78)
    print("capability probe — what ajna cannot do")
    print("=" * 78)

    gaps = []
    for name, capability, fn in RESULTS:
        if wanted and name not in wanted:
            continue
        try:
            ok, detail = fn()
        except Exception as exc:
            ok, detail = False, "probe raised %s: %s" % (type(exc).__name__, exc)
        mark = "ok  " if ok else "GAP "
        if not ok:
            gaps.append((name, capability, detail))
        print("  %s %-24s %s" % (mark, name, capability))
        print("       %s" % detail)

    print("=" * 78)
    print("  %d gaps found" % len(gaps))
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
