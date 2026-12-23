"""Tests for the packed index format.

The format's whole claim is that it is smaller and faster without being
lossier. So the tests check the round trip returns the same ranking, not that
it returns something plausible.
"""

import array
import io
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import index as idx, packed      # noqa: E402

SOURCE = '''\
"""Widgets and the making of them."""


def make_widget(name, size=3, *, colour="red"):
    """Create a widget with the given name and size."""


def resize_widget(widget, factor=2.0):
    """Scale an existing widget by a factor."""


class WidgetFactory:
    """Builds widgets in bulk from a prefix."""

    def build_many(self, count):
        """Produce several widgets at once."""


def unrelated_thing(payload):
    """Convert a payload into a transport envelope."""
'''


def small_index(near=idx.NEAR_PROJECT):
    index = idx.Index()
    index.project_root = os.getcwd()
    for item in idx.extract(SOURCE, "widgets.py", "widgets"):
        item["p"] = "widgets.py"
        item["near"] = near
        index.add(index_doc(item), idx.tokenize(
            item["n"] + " " + item["s"] + " " + item["d"]))
    index.finalise()
    return index


def index_doc(item):
    return dict(item)


class VarintTest(unittest.TestCase):
    def test_round_trip_over_a_wide_range(self):
        for value in (0, 1, 127, 128, 255, 300, 16383, 16384, 1 << 20, 1 << 31):
            out = io.BytesIO()
            packed.write_varint(out, value)
            back, pos = packed.read_varint(out.getvalue(), 0)
            self.assertEqual(back, value)
            self.assertEqual(pos, len(out.getvalue()))

    def test_small_numbers_cost_one_byte(self):
        """The saving is entirely in the common case being small."""
        out = io.BytesIO()
        packed.write_varint(out, 5)
        self.assertEqual(len(out.getvalue()), 1)

    def test_blocks_survive_non_ascii(self):
        out = io.BytesIO()
        packed.write_block(out, "काम/데이터/naïve")
        text, _ = packed.read_block(out.getvalue(), 0)
        self.assertEqual(text, "काम/데이터/naïve")

    def test_empty_block(self):
        out = io.BytesIO()
        packed.write_block(out, "")
        self.assertEqual(packed.read_block(out.getvalue(), 0)[0], "")


class RoundTripTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "i.bin")
        self.index = small_index()
        self.index.save(self.path)
        self.loaded = idx.Index.load(self.path)

    def test_it_loads(self):
        self.assertIsNotNone(self.loaded)
        self.assertEqual(len(self.loaded.docs), len(self.index.docs))

    def test_ranking_is_unchanged(self):
        """The point of the format: same answers, fewer bytes."""
        for query in ("create a widget", "scale an existing widget",
                      "build in bulk", "transport envelope", "widget"):
            before = [h["n"] for h in self.index.search(query, limit=10)]
            after = [h["n"] for h in self.loaded.search(query, limit=10)]
            self.assertEqual(before, after, query)

    def test_metadata_survives(self):
        for before, after in zip(self.index.docs, self.loaded.docs):
            self.assertEqual(before["n"], after["n"])
            self.assertEqual(before["k"], after["k"])
            self.assertEqual(before["l"], after["l"])
            self.assertEqual(before["near"], after["near"])
            self.assertEqual(before["p"], after["p"])

    def test_lengths_survive(self):
        self.assertEqual(list(self.loaded.lengths), list(self.index.lengths))

    def test_text_is_not_stored(self):
        """Docstrings live in the source file; the index only points at them."""
        with open(self.path, "rb") as fh:
            blob = fh.read()
        self.assertNotIn(b"Create a widget with the given name", blob)
        self.assertNotIn(b"Builds widgets in bulk", blob)

    def test_text_comes_back_on_hydration(self):
        hit = self.loaded.search("create a widget", limit=1)[0]
        self.assertIsNone(hit.get("d"))
        directory = os.getcwd()
        try:
            os.chdir(self.dir)
            with open("widgets.py", "w", encoding="utf-8") as fh:
                fh.write(SOURCE)
            self.loaded.hydrate(hit)
        finally:
            os.chdir(directory)
        self.assertIn("Create a widget", hit["d"])
        self.assertIn("size=3", hit["s"])


class LazyPostingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        path = os.path.join(self.dir, "i.bin")
        small_index().save(path)
        self.loaded = idx.Index.load(path)

    def test_nothing_is_decoded_until_asked(self):
        self.assertEqual(self.loaded.postings._cache, {})

    def test_only_the_queried_terms_are_decoded(self):
        self.loaded.search("widget")
        decoded = set(self.loaded.postings._cache)
        self.assertIn("widget", decoded)
        self.assertLess(len(decoded), len(self.loaded.postings))

    def test_behaves_like_a_mapping(self):
        postings = self.loaded.postings
        self.assertIn("widget", postings)
        self.assertNotIn("kubernetes", postings)
        self.assertIsNone(postings.get("kubernetes"))
        self.assertTrue(postings["widget"])
        with self.assertRaises(KeyError):
            postings["kubernetes"]

    def test_posting_ids_are_ascending_after_delta_decoding(self):
        posting = self.loaded.postings["widget"]
        ids = [doc_id for doc_id, _ in posting]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(ids), len(set(ids)))

    def test_repeated_access_is_cached(self):
        first = self.loaded.postings["widget"]
        self.assertIs(self.loaded.postings["widget"], first)


class RobustnessTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_missing_file(self):
        self.assertIsNone(idx.Index.load(os.path.join(self.dir, "nope.bin")))

    def test_not_our_file(self):
        path = os.path.join(self.dir, "x.bin")
        with open(path, "wb") as fh:
            fh.write(b"this is not an index")
        self.assertIsNone(idx.Index.load(path))

    def test_an_old_format_is_rejected_rather_than_misread(self):
        path = os.path.join(self.dir, "old.bin")
        with open(path, "wb") as fh:
            fh.write(b"AJNAIDX\x01" + b"\x00" * 64)
        self.assertIsNone(idx.Index.load(path))

    def test_a_truncated_file_returns_none_rather_than_raising(self):
        path = os.path.join(self.dir, "cut.bin")
        small_index().save(path)
        with open(path, "rb") as fh:
            blob = fh.read()
        with open(path, "wb") as fh:
            fh.write(blob[:len(blob) // 2])
        self.assertIsNone(idx.Index.load(path))

    def test_byte_order_is_recorded(self):
        path = os.path.join(self.dir, "i.bin")
        small_index().save(path)
        with open(path, "rb") as fh:
            header = fh.read(len(packed.MAGIC) + 1)
        self.assertIn(header[-1:], (b"L", b"B"))


class CompactnessTest(unittest.TestCase):
    def test_packed_beats_a_json_encoding_of_the_same_data(self):
        """Not a micro-benchmark: the size claim is the reason this exists."""
        import json

        index = small_index()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        path = os.path.join(directory, "i.bin")
        packed_size = index.save(path)

        as_json = len(json.dumps({
            "docs": index.docs, "lengths": list(index.lengths),
            "postings": {t: p for t, p in index.postings.items()},
        }, separators=(",", ":")).encode("utf-8"))

        self.assertLess(packed_size, as_json,
                        "packed %d >= json %d" % (packed_size, as_json))


if __name__ == "__main__":
    unittest.main(verbosity=2)
