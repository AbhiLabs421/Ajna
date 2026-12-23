"""Tests for paths Windows will not accept without help.

`os.scandir` declines to enter a directory past 260 characters and says
nothing about it, so a search reported no matches in files it never opened.
That is the worst kind of failure: the agent concludes the code does not
exist. node_modules and generated Java trees reach that depth routinely.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, tools           # noqa: E402
from ajna.tools import files, search     # noqa: E402


def extended(path):
    """The form the Windows API accepts, used to build the situation."""
    if os.name != "nt":
        return path
    return "\\\\?\\" + os.path.abspath(path)


class LongSafeTest(unittest.TestCase):
    def test_short_paths_are_untouched(self):
        for path in ("a.py", os.path.join("src", "b.py"), ""):
            self.assertEqual(tools.long_safe(path), path)

    def test_a_long_path_is_prefixed_on_windows(self):
        long = os.path.join("C:" + os.sep, *(["directory"] * 40))
        result = tools.long_safe(long)
        if os.name == "nt":
            self.assertTrue(result.startswith("\\\\?\\"), result[:20])
        else:
            self.assertEqual(result, long)

    def test_prefixing_twice_does_nothing(self):
        long = os.path.join("C:" + os.sep, *(["directory"] * 40))
        once = tools.long_safe(long)
        self.assertEqual(tools.long_safe(once), once)

    def test_the_prefix_can_be_stripped_again(self):
        long = os.path.join("C:" + os.sep, *(["directory"] * 40))
        self.assertEqual(
            os.path.normcase(tools.short_form(tools.long_safe(long))),
            os.path.normcase(os.path.abspath(long)))

    def test_a_unc_path_keeps_its_share(self):
        if os.name != "nt":
            self.skipTest("UNC paths are a Windows thing")
        unc = "\\\\server\\share\\" + "\\".join(["directory"] * 30)
        result = tools.long_safe(unc)
        self.assertTrue(result.startswith("\\\\?\\UNC\\"), result[:24])
        self.assertEqual(tools.short_form(result), result[6:].replace("UNC", "", 1)
                         if False else "\\\\" + result[8:])


class DeepTreeTest(unittest.TestCase):
    """Build a genuinely over-long path and make sure nothing skips it."""

    def setUp(self):
        self.base = tempfile.mkdtemp()
        deep = self.base
        for _ in range(14):
            deep = os.path.join(deep, "a_directory_with_quite_a_long_name")
        self.deep = deep
        try:
            os.makedirs(extended(deep), exist_ok=True)
            with open(extended(os.path.join(deep, "buried.py")), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write("def buried_function():\n    return 'found'\n")
        except OSError as exc:
            self.skipTest("this filesystem will not create the path: %s" % exc)
        self.addCleanup(self._cleanup)
        self.ctx = tools.Context(self.base, config.load(),
                                 permit=lambda *a, **k: True)

    def _cleanup(self):
        try:
            shutil.rmtree(extended(self.base), ignore_errors=True)
        except Exception:
            pass

    def test_the_path_really_is_over_the_limit(self):
        full = os.path.join(self.deep, "buried.py")
        self.assertGreater(len(full), 300, "the test premise did not hold")

    def test_grep_finds_it(self):
        result = search.grep(self.ctx, "def buried_function")
        self.assertFalse(result.error, result.content)
        self.assertIn("buried.py", result.content,
                      "grep walked past a %d-character path" % len(self.deep))

    def test_glob_finds_it(self):
        result = search.glob(self.ctx, "**/*.py")
        self.assertIn("buried.py", result.content)

    def test_read_can_open_it(self):
        result = files.read(self.ctx, os.path.join(self.deep, "buried.py"))
        self.assertFalse(result.error, result.content)
        self.assertIn("buried_function", result.content)

    def test_the_index_reaches_it(self):
        from ajna import index as idx

        built = idx.build(self.base)
        built.finalise()
        names = {doc["n"] for doc in built.docs}
        self.assertTrue(any("buried_function" in name for name in names),
                        "the index skipped the deep file")

    def test_ordinary_files_still_work_alongside(self):
        with open(os.path.join(self.base, "shallow.py"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write("def shallow_function():\n    return 1\n")
        result = search.grep(self.ctx, "def shallow_function")
        self.assertIn("shallow.py", result.content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
