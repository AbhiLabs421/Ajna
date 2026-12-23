"""The `git` tool: read the repository without a shell.

`git status`, `git diff`, `git log` are the commands an agent runs most, and
through `shell` each one is a permission prompt, a guess at the shell's
quoting, and a pager that may wait for a key. This runs git directly with a
fixed argument list, never through a shell, and only subcommands that read.
Nothing here can change the repository, so nothing here asks.
"""

import os
import re
import shutil
import subprocess

from . import Result, register
from .. import ui

MAX_OUTPUT = 60_000
TIMEOUT = 30
_REF = re.compile(r"^[\w./~^@{}:+-]{1,200}$")


def _git(ctx, args, timeout=TIMEOUT):
    exe = shutil.which("git")
    if not exe:
        return None, "git is not installed (or not on PATH)"
    env = dict(os.environ, GIT_PAGER="cat", PAGER="cat", GIT_TERMINAL_PROMPT="0",
               GIT_OPTIONAL_LOCKS="0", LC_ALL="C.UTF-8")
    try:
        done = subprocess.run([exe, "-c", "core.quotepath=off", "-c", "color.ui=never"] + args,
                              cwd=ctx.root, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "git %s took longer than %ds" % (args[0], timeout)
    except OSError as exc:
        return None, "cannot run git: %s" % exc
    out = done.stdout.decode("utf-8", "replace")
    if done.returncode != 0:
        err = done.stderr.decode("utf-8", "replace").strip()
        if "not a git repository" in err:
            return None, "%s is not inside a git repository" % ctx.root
        return None, err or "git %s failed (exit %d)" % (args[0], done.returncode)
    return out, None


def _safe_ref(value, what="ref"):
    if value is None or value == "":
        return None
    value = str(value).strip()
    # A ref starting with "-" would be read as an option: `--output=x` writes files.
    if value.startswith("-") or not _REF.match(value):
        raise ValueError("%r is not a %s git would read safely" % (value, what))
    return value


def _cap(text):
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + "\n\n(cut at %d characters; narrow it with path=...)" % MAX_OUTPUT


def _status(ctx):
    out, err = _git(ctx, ["status", "--porcelain=v1", "--branch", "--untracked-files=normal"])
    if err:
        return Result.fail(err)
    lines = out.splitlines()
    branch = lines[0][3:] if lines and lines[0].startswith("## ") else "(unknown branch)"
    staged, unstaged, untracked, conflicted = [], [], [], []
    for line in lines[1:]:
        x, y, path = line[0], line[1], line[3:]
        if x == "?" and y == "?":
            untracked.append(path)
            continue
        if "U" in (x, y) or (x, y) in (("A", "A"), ("D", "D")):
            conflicted.append(path)
            continue
        if x not in (" ", "?"):
            staged.append("%s %s" % (x, path))
        if y not in (" ", "?"):
            unstaged.append("%s %s" % (y, path))
    parts = ["On branch: %s" % branch]
    for title, items in (("Conflicts (fix these first)", conflicted),
                         ("Staged", staged), ("Changed, not staged", unstaged),
                         ("Untracked", untracked)):
        if items:
            parts.append("%s (%d):" % (title, len(items)))
            parts += ["  " + i for i in items[:200]]
            if len(items) > 200:
                parts.append("  ... %d more" % (len(items) - 200))
    if len(parts) == 1:
        parts.append("Working tree clean.")
    parts.append("(M modified, A added, D deleted, R renamed)")
    return Result("\n".join(parts), display=ui.c("  %d staged, %d changed, %d untracked"
                                                % (len(staged), len(unstaged), len(untracked)), "grey"))


@register(
    "git",
    """
    Read the git repository, without a shell and without changing anything.

    actions:
      status     branch, staged / changed / untracked / conflicted files
      diff       changes as a patch: unstaged by default, `staged: true` for
                 the index, or `ref` like "HEAD~1", "main", "main...HEAD"
      log        recent commits (`count`, default 15), optionally for one `path`
      show       one commit (`ref`), or a file as it was at `ref` (with `path`)
      blame      who last changed each line of `path` (`start`/`end` lines)
      branches   local and remote branches, most recent first

    Use `shell` only for commands that change the repository (commit, push).
    """,
    {
        "action": {"type": "string",
                   "enum": ["status", "diff", "log", "show", "blame", "branches"],
                   "description": "What to read (default: status)."},
        "path": {"type": "string", "description": "Limit to this file or folder."},
        "ref": {"type": "string", "description": "A commit, branch or range."},
        "staged": {"type": "boolean", "description": "For diff: the staged changes."},
        "count": {"type": "integer", "description": "For log: how many commits."},
        "start": {"type": "integer", "description": "For blame: first line."},
        "end": {"type": "integer", "description": "For blame: last line."},
    },
    summary=lambda a: "git %s%s" % (a.get("action") or "status",
                                    " " + a["path"] if a.get("path") else ""),
)
def git(ctx, action="status", path=None, ref=None, staged=False, count=15,
        start=None, end=None):
    action = (action or "status").strip().lower()
    try:
        ref = _safe_ref(ref)
        rel = None
        if path:
            target = ctx.resolve(path)
            rel = os.path.relpath(target, ctx.root).replace("\\", "/")
            if rel.startswith("-"):
                rel = "./" + rel
    except ValueError as exc:
        return Result.fail(str(exc))
    except Exception as exc:
        return Result.fail(str(exc))

    if action == "status":
        return _status(ctx)

    if action == "diff":
        args = ["diff", "--no-ext-diff", "--stat", "--patch"]
        if staged:
            args.append("--cached")
        if ref:
            args.append(ref)
        if rel:
            args += ["--", rel]
        out, err = _git(ctx, args)
        if err:
            return Result.fail(err)
        if not out.strip():
            what = "staged" if staged else ("between %s and the working tree" % ref if ref else "unstaged")
            return Result("No %s changes%s." % (what, " in %s" % rel if rel else ""))
        return Result(_cap(out), display=ui.c("  %d lines of diff" % out.count("\n"), "grey"))

    if action == "log":
        try:
            n = max(1, min(int(count or 15), 200))
        except (TypeError, ValueError):
            n = 15
        args = ["log", "-n", str(n), "--date=short",
                "--pretty=format:%h  %ad  %an  %s%d"]
        if ref:
            args.append(ref)
        if rel:
            args += ["--follow", "--", rel] if not rel.endswith("/") and os.path.isfile(
                os.path.join(ctx.root, rel)) else ["--", rel]
        out, err = _git(ctx, args)
        if err:
            return Result.fail(err)
        return Result(out.strip() or "No commits yet.",
                      display=ui.c("  %d commits" % len(out.splitlines()), "grey"))

    if action == "show":
        if not ref:
            ref = "HEAD"
        if rel:
            out, err = _git(ctx, ["show", "%s:%s" % (ref, rel)])
        else:
            out, err = _git(ctx, ["show", "--no-ext-diff", "--stat", "--patch",
                                  "--date=iso", ref])
        if err:
            return Result.fail(err)
        return Result(_cap(out), display=ui.c("  %d lines" % out.count("\n"), "grey"))

    if action == "blame":
        if not rel:
            return Result.fail("blame needs a path")
        args = ["blame", "--date=short"]
        if start or end:
            try:
                a = max(1, int(start or 1))
                b = int(end) if end else a + 60
            except (TypeError, ValueError):
                return Result.fail("start and end must be line numbers")
            args += ["-L", "%d,%d" % (a, max(a, b))]
        if ref:
            args.append(ref)
        args += ["--", rel]
        out, err = _git(ctx, args)
        if err:
            return Result.fail(err)
        return Result(_cap(out), display=ui.c("  %d lines" % out.count("\n"), "grey"))

    if action == "branches":
        out, err = _git(ctx, ["branch", "--all", "--sort=-committerdate",
                              "--format=%(HEAD) %(refname:short)  %(committerdate:short)  %(subject)"])
        if err:
            return Result.fail(err)
        return Result(out.strip() or "No branches yet.")

    return Result.fail("unknown action %r; use status, diff, log, show, blame or branches" % action)
