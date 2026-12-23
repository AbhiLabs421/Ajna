"""Working on a branch without touching the checkout the user is sitting in.

By default the agent edits the files in front of you. That is usually what you
want and occasionally alarming: a long autonomous run leaves your working tree
somewhere you did not choose, on top of whatever you had half-finished.

`ajna --worktree` gives the session its own git worktree — a second checkout
of the same repository, on its own branch, in a temporary directory. The agent
works there. Your files never move. At the end you are told the branch name
and the path, and you decide whether to merge, cherry-pick or delete it.

This is git's own mechanism, so nothing here is clever; the value is that the
setup and the teardown are not left to you to remember.
"""

import os
import shutil
import subprocess
import tempfile
import time


class WorktreeError(Exception):
    pass


def _git(args, cwd, timeout=60):
    try:
        proc = subprocess.run(["git"] + list(args), cwd=cwd, timeout=timeout,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise WorktreeError("git is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        raise WorktreeError("git %s timed out" % " ".join(args[:2]))
    return proc.returncode, proc.stdout.decode("utf-8", "replace").strip()


def repo_root(root):
    """The repository this directory belongs to, or "" if it belongs to none.

    git searches upwards, which matters more than it looks. A developer whose
    home directory is itself a repository — and that is a common enough
    dotfiles habit — gets "yes, this is a repo" for every temporary folder on
    the machine. Returning the root, rather than a bare yes, is what lets the
    caller notice it is about to branch something absurd.
    """
    code, out = _git(["rev-parse", "--show-toplevel"], root)
    if code != 0 or not out:
        return ""
    return os.path.normpath(out.replace("/", os.sep))


def is_repo(root):
    return bool(repo_root(root))


def _looks_like_a_mistake(root, top):
    """Is this repository plainly not the one the user meant?"""
    home = os.path.normpath(os.path.expanduser("~"))
    if os.path.normcase(top) == os.path.normcase(home):
        return ("%s is not a git repository, but your home directory is one, "
                "so git would branch all of %s. That is almost certainly not "
                "what you meant — run --worktree inside the project instead."
                % (root, home))
    return ""


def current_branch(root):
    code, out = _git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    return out if code == 0 else ""


def has_commits(root):
    code, _ = _git(["rev-parse", "HEAD"], root)
    return code == 0


class Worktree:
    __slots__ = ("root", "path", "branch", "base", "created")

    def __init__(self, root, path, branch, base):
        self.root = root
        self.path = path
        self.branch = branch
        self.base = base
        self.created = time.time()

    def changed_files(self):
        code, out = _git(["status", "--porcelain"], self.path)
        if code != 0:
            return []
        return [line[3:] for line in out.splitlines() if line.strip()]

    def commits(self):
        code, out = _git(["log", "--oneline", "%s..HEAD" % self.base], self.path)
        return out.splitlines() if code == 0 else []

    def is_untouched(self):
        return not self.changed_files() and not self.commits()

    def remove(self):
        """Delete the worktree and its branch. Only safe when nothing changed."""
        _git(["worktree", "remove", "--force", self.path], self.root)
        _git(["branch", "-D", self.branch], self.root)
        shutil.rmtree(self.path, ignore_errors=True)

    def summary(self):
        files = self.changed_files()
        commits = self.commits()
        lines = ["branch %s, based on %s" % (self.branch, self.base),
                 "at %s" % self.path]
        if commits:
            lines.append("%d commit%s:" % (len(commits),
                                           "" if len(commits) == 1 else "s"))
            lines += ["  " + c for c in commits[:10]]
        if files:
            lines.append("%d uncommitted file%s:" % (len(files),
                                                     "" if len(files) == 1 else "s"))
            lines += ["  " + f for f in files[:10]]
        if not commits and not files:
            lines.append("nothing was changed")
        else:
            lines += ["", "to bring it into %s:" % self.base,
                      "    git merge %s" % self.branch,
                      "to throw it away:",
                      "    git worktree remove --force %s" % self.path,
                      "    git branch -D %s" % self.branch]
        return "\n".join(lines)


def _unique_branch(root):
    """A name no existing branch has.

    A timestamp to the second is not unique: two worktrees made in the same
    second collided and the second one failed with "a branch named ... already
    exists".
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    code, out = _git(["branch", "--list", "ajna/*"], root)
    taken = {line.strip(" *+").strip() for line in out.splitlines()} if code == 0 else set()
    candidate = "ajna/%s" % stamp
    suffix = 1
    while candidate in taken:
        suffix += 1
        candidate = "ajna/%s-%d" % (stamp, suffix)
    return candidate


def create(root, name=None):
    """Make a worktree for this session. Returns a Worktree."""
    root = os.path.abspath(root)
    top = repo_root(root)
    if not top:
        raise WorktreeError(
            "%s is not a git repository, so there is nothing to branch from"
            % root)
    mistake = _looks_like_a_mistake(root, top)
    if mistake:
        raise WorktreeError(mistake)
    if not has_commits(root):
        raise WorktreeError(
            "this repository has no commits yet; make one before using a "
            "worktree, because git cannot branch from nothing")

    base = current_branch(root) or "HEAD"
    branch = name or _unique_branch(root)
    path = tempfile.mkdtemp(prefix="ajna-worktree-")
    # mkdtemp creates it; git insists on creating it itself.
    os.rmdir(path)

    code, out = _git(["worktree", "add", "-b", branch, path, base], root,
                     timeout=180)
    if code != 0:
        shutil.rmtree(path, ignore_errors=True)
        raise WorktreeError("git worktree add failed:\n%s" % out)
    return Worktree(root, path, branch, base)


def prune(root):
    """Clear git's record of worktrees whose directories are gone."""
    _git(["worktree", "prune"], root)
