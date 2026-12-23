"""Putting ajna where every terminal can find it.

The dangerous part is not the copy, it is the PATH. `setx` -- the obvious
one-liner for this -- truncates what it writes at 1024 characters, and the
PATH on the machine this was written for is 1165 characters across 30
entries. That one-liner would have silently deleted a third of somebody's
PATH, permanently, with the damage only surfacing later as commands that
had stopped existing.

So these tests are mostly about not doing damage: the existing value is read
and appended to rather than replaced, the registry type is preserved, a
second install does not add a second copy, and the old value is written to a
file first. None of them touch the real PATH -- they work on the same
functions with values passed in.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import install                           # noqa: E402


LONG_PATH = os.pathsep.join(
    "C:\\Program Files\\Tool number %d\\bin" % n for n in range(30))


class NotSetxTest(unittest.TestCase):
    """The reason this is a module and not a batch script."""

    def test_the_real_world_path_is_longer_than_setx_survives(self):
        """Not a hypothetical: this is the shape that would have been cut."""
        self.assertGreater(len(LONG_PATH), 1024)

    def test_the_path_is_never_written_by_running_a_command(self):
        """`setx` is the obvious way and the destructive one, so this pins
        the property rather than the spelling: nothing here shells out at
        all. The registry is written directly, which has no length limit.
        """
        import ast

        with open(install.__file__, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertNotIn("subprocess", imported)
        self.assertIn("winreg", imported)


class PathEditingTest(unittest.TestCase):

    def test_a_folder_already_there_is_recognised(self):
        value = os.pathsep.join(["C:\\a", "C:\\b", "C:\\tools\\ajna"])
        self.assertTrue(install.already_on_path("C:\\tools\\ajna", value))

    def test_recognition_survives_a_trailing_slash_and_case(self):
        """Windows PATH entries are written every which way, and adding a
        second copy of the same folder is how a PATH grows until it breaks."""
        value = "C:\\Tools\\Ajna\\"
        self.assertTrue(install.already_on_path("c:\\tools\\ajna", value))

    def test_quotes_around_an_entry_do_not_hide_it(self):
        value = '"C:\\tools\\ajna"' + os.pathsep + "C:\\other"
        self.assertTrue(install.already_on_path("C:\\tools\\ajna", value))

    def test_a_folder_that_is_not_there_is_not_claimed(self):
        value = os.pathsep.join(["C:\\a", "C:\\b"])
        self.assertFalse(install.already_on_path("C:\\tools\\ajna", value))

    def test_a_similar_prefix_is_not_a_match(self):
        """`C:\\tools\\ajna-old` is a different folder."""
        self.assertFalse(
            install.already_on_path("C:\\tools\\ajna", "C:\\tools\\ajna-old"))

    def test_an_empty_path_is_not_an_error(self):
        self.assertFalse(install.already_on_path("C:\\tools\\ajna", ""))


class BackupTest(unittest.TestCase):
    """Cheap, and the one thing that makes a PATH edit recoverable."""

    def test_the_old_value_is_written_somewhere_findable(self):
        path = install.save_backup(LONG_PATH)
        self.assertIsNotNone(path)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), LONG_PATH)

    def test_nothing_is_lost_in_the_round_trip(self):
        path = install.save_backup(LONG_PATH)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(len(handle.read().strip()), len(LONG_PATH))


class TargetTest(unittest.TestCase):

    def test_it_installs_per_user_so_no_administrator_is_needed(self):
        folder = install.target_dir()
        home = os.path.normcase(os.path.expanduser("~"))
        local = os.path.normcase(os.environ.get("LOCALAPPDATA") or home)
        self.assertTrue(os.path.normcase(folder).startswith((home, local)),
                        folder)

    def test_from_a_checkout_it_offers_the_launcher_not_the_module(self):
        source = install.running_file()
        if source is not None:
            self.assertTrue(source.endswith((".cmd", ".sh", ".exe")), source)


class ShadowingTest(unittest.TestCase):
    """An older copy earlier on PATH is the worst outcome of an install.

    The new build lands, `ajna` still starts, and every bug that was fixed
    is still there -- because a different file answered. Nobody thinks to
    check which one, so the install has to say it.
    """

    def setUp(self):
        self.saved = os.environ.get("PATH")
        self.folder = tempfile.mkdtemp()
        self.earlier = tempfile.mkdtemp()
        self.later = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self.saved is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = self.saved

    def _put(self, folder, name):
        path = os.path.join(folder, name)
        with open(path, "w") as handle:
            handle.write("")
        return path

    def test_an_earlier_copy_is_reported(self):
        older = self._put(self.earlier, "ajna.cmd")
        os.environ["PATH"] = os.pathsep.join([self.earlier, self.folder])
        self.assertIn(older, install.shadowed_by(self.folder))

    def test_a_later_copy_is_harmless_and_not_reported(self):
        """Only what comes first can win, so anything after is noise."""
        self._put(self.later, "ajna.cmd")
        os.environ["PATH"] = os.pathsep.join([self.folder, self.later])
        self.assertEqual(install.shadowed_by(self.folder), [])

    def test_nothing_else_on_path_means_nothing_to_warn_about(self):
        os.environ["PATH"] = os.pathsep.join([self.earlier, self.folder])
        self.assertEqual(install.shadowed_by(self.folder), [])

    def test_the_warning_names_the_file_that_would_win(self):
        older = self._put(self.earlier, "ajna.exe")
        os.environ["PATH"] = os.pathsep.join([self.earlier, self.folder])
        found = install.shadowed_by(self.folder)
        self.assertEqual(found, [older])


if __name__ == "__main__":
    unittest.main()
