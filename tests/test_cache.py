"""Tests for what `/cache clear` deletes, and more importantly what it does not.

Everything runs against a fake home directory. The point of these tests is
the refusals: a clear that quietly takes your conversation history or the
snapshots behind `/undo` has not been helpful, it has lost your data under a
reassuring name.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import cache                                          # noqa: E402


def fill(home, folder, count, size=100):
    path = os.path.join(home, folder)
    os.makedirs(path, exist_ok=True)
    for i in range(count):
        with open(os.path.join(path, "f%d.dat" % i), "wb") as fh:
            fh.write(b"x" * size)
    return path


class MeasureTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        fill(self.home, "index", 3, 1000)
        fill(self.home, "sessions", 2, 500)
        with open(os.path.join(self.home, "history"), "wb") as fh:
            fh.write(b"some history")

    def test_it_finds_each_store(self):
        found = {store.name: store for store in cache.measure(self.home)}
        self.assertEqual(found["index"].files, 3)
        self.assertEqual(found["index"].bytes, 3000)
        self.assertEqual(found["sessions"].files, 2)

    def test_a_plain_file_store_is_measured_too(self):
        found = {store.name: store for store in cache.measure(self.home)}
        self.assertEqual(found["history"].files, 1)
        self.assertEqual(found["history"].bytes, len(b"some history"))

    def test_a_missing_store_is_empty_not_an_error(self):
        found = {store.name: store for store in cache.measure(self.home)}
        self.assertFalse(found["checkpoints"].exists)
        self.assertEqual(found["checkpoints"].bytes, 0)

    def test_measuring_deletes_nothing(self):
        cache.measure(self.home)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "index")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "sessions")))


class ClearTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        fill(self.home, "index", 4, 1000)
        fill(self.home, "sessions", 3, 500)
        fill(self.home, "checkpoints", 2, 200)
        with open(os.path.join(self.home, "config.json"), "w") as fh:
            fh.write('{"model": "keep-me"}')

    def exists(self, name):
        return os.path.exists(os.path.join(self.home, name))

    def test_the_default_takes_the_index(self):
        removed, freed, _skipped = cache.clear(sorted(cache.DEFAULT), self.home)
        self.assertEqual(removed, ["index"])
        self.assertEqual(freed, 4000)
        self.assertFalse(self.exists("index"))

    def test_the_default_leaves_history_alone(self):
        """It rebuilds itself, but it is 407 bytes and nobody asked.

        A default that frees nothing and surprises the person who ran it is
        not a good default, however defensible each half of it sounds.
        """
        self.assertNotIn("sessions", cache.DEFAULT)
        self.assertNotIn("checkpoints", cache.DEFAULT)
        self.assertNotIn("history", cache.DEFAULT)
        self.assertEqual(cache.DEFAULT, {"index"})

    def test_the_default_leaves_conversations_and_undo_alone(self):
        cache.clear(sorted(cache.DEFAULT), self.home)
        self.assertTrue(self.exists("sessions"),
                        "the default clear took the conversation history")
        self.assertTrue(self.exists("checkpoints"),
                        "the default clear took the /undo snapshots")

    def test_config_is_never_a_store(self):
        """Settings are not cache and must not be reachable by any name."""
        names = {name for name, _f, _r, _c in cache.STORES}
        self.assertNotIn("config", names)
        self.assertNotIn("config.json", names)
        cache.clear([name for name, _f, _r, _c in cache.STORES], self.home)
        self.assertTrue(self.exists("config.json"),
                        "clearing everything took the settings")

    def test_clearing_everything_really_does(self):
        removed, freed, _skipped = cache.clear(
            [name for name, _f, _r, _c in cache.STORES], self.home)
        self.assertIn("sessions", removed)
        self.assertIn("checkpoints", removed)
        self.assertEqual(freed, 4000 + 1500 + 400)

    def test_a_dry_run_changes_nothing(self):
        removed, freed, _skipped = cache.clear(["index"], self.home,
                                               dry_run=True)
        self.assertEqual(removed, ["index"])
        self.assertEqual(freed, 4000)
        self.assertTrue(self.exists("index"), "the dry run deleted it anyway")

    def test_an_unknown_name_is_reported_not_ignored(self):
        removed, _freed, skipped = cache.clear(["nonsense"], self.home)
        self.assertEqual(removed, [])
        self.assertEqual(skipped[0][0], "nonsense")

    def test_an_empty_store_says_so(self):
        _removed, _freed, skipped = cache.clear(["jobs"], self.home)
        self.assertEqual(skipped, [("jobs", "already empty")])

    def test_clearing_twice_is_harmless(self):
        cache.clear(["index"], self.home)
        removed, freed, _skipped = cache.clear(["index"], self.home)
        self.assertEqual(removed, [])
        self.assertEqual(freed, 0)


class LiveJobTest(unittest.TestCase):
    """A record for a running process is the one thing that cannot be remade.

    It is what lets a later session find and stop something a killed session
    left behind. Delete it and that process is orphaned for good, with
    nothing left to identify it by.
    """

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)

    def test_a_record_for_a_dead_process_is_cleared(self):
        from ajna import orphans

        folder = os.path.join(self.home, orphans.DIRNAME)
        os.makedirs(folder)
        path = os.path.join(folder, "dead.rec")
        # Written through the module that owns the format. Hand-rolling it
        # here is how the first version of this test passed against a
        # `live_job_records` that could not read a single row.
        orphans._write(path, [(999999, 1, "long gone")])
        removed, _freed, _skipped = cache.clear(["jobs"], self.home)
        self.assertIn("jobs", removed)
        self.assertFalse(os.path.exists(path))

    def test_a_record_for_this_very_process_is_kept(self):
        from ajna import orphans

        stamp = orphans.creation_time(os.getpid())
        if stamp is None:
            self.skipTest("cannot read process creation time here")

        folder = os.path.join(self.home, orphans.DIRNAME)
        os.makedirs(folder)
        path = os.path.join(folder, "alive.rec")
        orphans._write(path, [(os.getpid(), stamp, "this very test")])

        _removed, _freed, skipped = cache.clear(["jobs"], self.home)
        self.assertTrue(os.path.exists(path),
                        "cleared the record of a process that is still running")
        self.assertTrue(any("still running" in reason
                            for _name, reason in skipped), skipped)


class FormatTest(unittest.TestCase):
    def test_sizes_read_as_sizes(self):
        self.assertEqual(cache.human(0), "0 B")
        self.assertEqual(cache.human(2048), "2.0 KB")
        self.assertIn("MB", cache.human(5 * 1024 * 1024))

    def test_the_table_marks_what_does_not_come_back(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        fill(home, "sessions", 1)
        lines = "\n".join(cache.render(cache.measure(home), colour=False))
        self.assertIn("gone for good", lines)

    def test_the_table_deletes_nothing(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        fill(home, "index", 2)
        cache.render(cache.measure(home), colour=False)
        self.assertTrue(os.path.isdir(os.path.join(home, "index")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
