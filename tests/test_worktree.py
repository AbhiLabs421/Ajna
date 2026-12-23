"""Tests for git worktree isolation — easy, medium, complex.

These need a real git repository, because the whole feature is git's own
mechanism. Every test builds one from scratch in a temporary directory.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import worktree      # noqa: E402


def git_available():
    try:
        subprocess.run(["git", "--version"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=20)
        return True
    except Exception:
        return False


def run(args, cwd):
    return subprocess.run(["git"] + args, cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=60)


@unittest.skipUnless(git_available(), "git is not installed")
class WorktreeBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(self._cleanup)
        run(["init", "-b", "main"], self.dir)
        run(["config", "user.email", "test@example.com"], self.dir)
        run(["config", "user.name", "Test"], self.dir)
        self.trees = []

    def _cleanup(self):
        for tree in self.trees:
            try:
                tree.remove()
            except Exception:
                pass
        shutil.rmtree(self.dir, ignore_errors=True)

    def commit(self, name="a.txt", body="one\n", message="first"):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        run(["add", "-A"], self.dir)
        run(["commit", "-m", message], self.dir)

    def make(self, name=None):
        tree = worktree.create(self.dir, name)
        self.trees.append(tree)
        return tree


# --- easy -------------------------------------------------------------------

class EasyTest(WorktreeBase):
    def test_a_fresh_repo_is_detected(self):
        self.assertTrue(worktree.is_repo(self.dir))

    def test_the_repo_root_is_reported_not_just_a_yes(self):
        self.assertEqual(os.path.normcase(worktree.repo_root(self.dir)),
                         os.path.normcase(os.path.realpath(self.dir)))

    def test_git_searches_upwards_so_a_stray_directory_can_look_like_a_repo(self):
        """Documenting the trap: a home directory that is itself a repo.

        On this machine every temporary folder reports "inside a work tree",
        because the user's home is a git repository. A bare yes/no would have
        let --worktree branch the whole of it.
        """
        plain = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, plain, True)
        top = worktree.repo_root(plain)
        if top:
            self.assertNotEqual(os.path.normcase(top),
                                os.path.normcase(os.path.realpath(plain)))

    def test_branching_the_home_directory_is_refused(self):
        home = os.path.expanduser("~")
        if not worktree.repo_root(home):
            self.skipTest("home is not a git repository here")
        plain = tempfile.mkdtemp(dir=home)
        self.addCleanup(shutil.rmtree, plain, True)
        with self.assertRaises(worktree.WorktreeError) as caught:
            worktree.create(plain)
        self.assertIn("home directory", str(caught.exception))

    def test_a_repo_with_no_commits_is_refused_with_a_reason(self):
        with self.assertRaises(worktree.WorktreeError) as caught:
            worktree.create(self.dir)
        self.assertIn("no commits", str(caught.exception))

    def test_the_current_branch_is_reported(self):
        self.commit()
        self.assertEqual(worktree.current_branch(self.dir), "main")


# --- medium -----------------------------------------------------------------

class MediumTest(WorktreeBase):
    def setUp(self):
        super().setUp()
        self.commit()

    def test_a_worktree_is_a_separate_directory_with_the_same_content(self):
        tree = self.make()
        self.assertTrue(os.path.isdir(tree.path))
        self.assertNotEqual(os.path.abspath(tree.path),
                            os.path.abspath(self.dir))
        with open(os.path.join(tree.path, "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "one\n")

    def test_it_is_on_its_own_branch(self):
        tree = self.make()
        self.assertEqual(worktree.current_branch(tree.path), tree.branch)
        self.assertNotEqual(tree.branch, "main")
        self.assertEqual(worktree.current_branch(self.dir), "main")

    def test_a_name_can_be_given(self):
        tree = self.make("feature/pricing")
        self.assertEqual(tree.branch, "feature/pricing")

    def test_editing_in_the_worktree_leaves_the_original_alone(self):
        tree = self.make()
        with open(os.path.join(tree.path, "a.txt"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write("changed by the agent\n")
        with open(os.path.join(self.dir, "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "one\n")

    def test_changed_files_are_listed(self):
        tree = self.make()
        with open(os.path.join(tree.path, "b.txt"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write("new\n")
        self.assertIn("b.txt", " ".join(tree.changed_files()))

    def test_an_untouched_worktree_knows_it_is_untouched(self):
        self.assertTrue(self.make().is_untouched())

    def test_a_touched_worktree_knows_it_is_not(self):
        tree = self.make()
        with open(os.path.join(tree.path, "b.txt"), "w") as fh:
            fh.write("new\n")
        self.assertFalse(tree.is_untouched())

    def test_removing_an_untouched_worktree_cleans_up_both(self):
        tree = self.make()
        path, branch = tree.path, tree.branch
        tree.remove()
        self.trees.remove(tree)
        self.assertFalse(os.path.isdir(path))
        listed = run(["branch", "--list", branch], self.dir).stdout.decode()
        self.assertNotIn(branch, listed)


# --- complex ----------------------------------------------------------------

class ComplexTest(WorktreeBase):
    def setUp(self):
        super().setUp()
        self.commit()

    def test_a_committed_change_can_be_merged_back(self):
        """The end-to-end promise: work in isolation, then take it if you want."""
        tree = self.make()
        with open(os.path.join(tree.path, "a.txt"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write("done by the agent\n")
        run(["add", "-A"], tree.path)
        run(["commit", "-m", "agent change"], tree.path)

        self.assertEqual(len(tree.commits()), 1)
        # The original is still untouched at this point.
        with open(os.path.join(self.dir, "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "one\n")

        result = run(["merge", "--no-edit", tree.branch], self.dir)
        self.assertEqual(result.returncode, 0, result.stdout.decode())
        with open(os.path.join(self.dir, "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "done by the agent\n")

    def test_the_summary_tells_you_how_to_keep_or_discard_it(self):
        tree = self.make()
        with open(os.path.join(tree.path, "a.txt"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write("changed\n")
        run(["add", "-A"], tree.path)
        run(["commit", "-m", "agent change"], tree.path)

        summary = tree.summary()
        self.assertIn(tree.branch, summary)
        self.assertIn("git merge", summary)
        self.assertIn("worktree remove", summary)
        self.assertIn("agent change", summary)

    def test_the_summary_of_an_untouched_tree_says_so(self):
        self.assertIn("nothing was changed", self.make().summary())

    def test_the_users_uncommitted_work_is_not_carried_in(self):
        """Someone mid-edit must not find their work in the agent's branch."""
        with open(os.path.join(self.dir, "a.txt"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write("half-finished local edit\n")

        tree = self.make()
        with open(os.path.join(tree.path, "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "one\n")
        # And the local edit is still there afterwards.
        with open(os.path.join(self.dir, "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "half-finished local edit\n")

    def test_two_worktrees_can_exist_at_once(self):
        first, second = self.make(), self.make()
        self.assertNotEqual(first.path, second.path)
        self.assertNotEqual(first.branch, second.branch)
        for tree, text in ((first, "from first\n"), (second, "from second\n")):
            with open(os.path.join(tree.path, "a.txt"), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        with open(os.path.join(first.path, "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "from first\n")

    def test_a_duplicate_branch_name_fails_cleanly(self):
        self.make("dup")
        with self.assertRaises(worktree.WorktreeError):
            worktree.create(self.dir, "dup")

    def test_generated_names_do_not_collide_within_the_same_second(self):
        """They did: the name was a timestamp to the second, and nothing else."""
        names = {self.make().branch for _ in range(3)}
        self.assertEqual(len(names), 3, names)


if __name__ == "__main__":
    unittest.main(verbosity=2)
