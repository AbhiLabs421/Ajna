"""Tests for the local code index and the `docs` tool."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, index as idx, tools      # noqa: E402
from ajna.tools import localdocs                  # noqa: E402

SAMPLE = '''\
"""A module about widgets."""


def make_widget(name, size=3, *, colour="red"):
    """Create a widget with the given name and size."""
    return {"name": name, "size": size, "colour": colour}


def _private_helper():
    """Should never be indexed."""


class WidgetFactory:
    """Builds widgets in bulk."""

    def __init__(self, prefix):
        self.prefix = prefix

    def build_many(self, count):
        """Produce several widgets at once."""
        return [make_widget(self.prefix) for _ in range(count)]

    def _internal(self):
        """Also should not be indexed."""


async def fetch_widget(url, timeout=5.0):
    """Retrieve a widget over the network."""
'''


class TokenizeTest(unittest.TestCase):
    def test_identifiers_contribute_their_parts(self):
        """A search for "json decode error" must reach JSONDecodeError."""
        tokens = set(idx.tokenize("JSONDecodeError"))
        self.assertIn("jsondecodeerror", tokens)
        for part in ("json", "decode", "error"):
            self.assertIn(part, tokens)

    def test_snake_case_is_split(self):
        tokens = set(idx.tokenize("read_text_file"))
        self.assertIn("read_text_file", tokens)
        self.assertIn("text", tokens)

    def test_plain_words_survive(self):
        self.assertEqual(idx.tokenize("parse a url"), ["parse", "a", "url"])

    def test_empty_input(self):
        self.assertEqual(idx.tokenize(""), [])
        self.assertEqual(idx.tokenize(None), [])


class ExtractTest(unittest.TestCase):
    def setUp(self):
        self.found = idx.extract(SAMPLE, "widgets.py", "widgets")
        self.by_name = {d["n"]: d for d in self.found}

    def test_functions_classes_and_methods(self):
        for name in ("widgets.make_widget", "widgets.WidgetFactory",
                     "widgets.WidgetFactory.build_many", "widgets.fetch_widget"):
            self.assertIn(name, self.by_name, name)

    def test_module_docstring_is_indexed(self):
        self.assertIn("widgets", self.by_name)
        self.assertEqual(self.by_name["widgets"]["k"], "module")

    def test_private_names_are_skipped(self):
        self.assertNotIn("widgets._private_helper", self.by_name)
        self.assertNotIn("widgets.WidgetFactory._internal", self.by_name)

    def test_dunder_init_is_kept(self):
        self.assertIn("widgets.WidgetFactory.__init__", self.by_name)

    def test_signature_includes_defaults_and_keyword_only(self):
        sig = self.by_name["widgets.make_widget"]["s"]
        self.assertIn("name", sig)
        self.assertIn("size=3", sig)
        self.assertIn("*", sig)
        self.assertIn('colour=\'red\'', sig)

    def test_async_functions_are_indexed(self):
        self.assertEqual(self.by_name["widgets.fetch_widget"]["k"], "function")

    def test_docstrings_are_captured(self):
        self.assertIn("Create a widget",
                      self.by_name["widgets.make_widget"]["d"])

    def test_line_numbers_point_at_the_definition(self):
        line = self.by_name["widgets.make_widget"]["l"]
        self.assertEqual(SAMPLE.splitlines()[line - 1].strip(),
                         "def make_widget(name, size=3, *, colour=\"red\"):")

    def test_a_file_that_does_not_parse_yields_nothing(self):
        self.assertEqual(idx.extract("def broken(:\n", "x.py", "x"), [])

    def test_extraction_never_imports(self):
        """Indexing a module with side effects must not run them."""
        hostile = 'import sys\nsys.exit(1)\n\n\ndef safe():\n    """ok"""\n'
        found = idx.extract(hostile, "hostile.py", "hostile")
        self.assertTrue(any(d["n"] == "hostile.safe" for d in found))


class RankingTest(unittest.TestCase):
    def setUp(self):
        self.index = idx.Index()
        for module, source in (
            ("widgets", SAMPLE),
            ("other", '"""Unrelated."""\n\n\ndef parse(text):\n'
                      '    """Parse some text."""\n'),
        ):
            for item in idx.extract(source, module + ".py", module):
                item["p"] = module + ".py"
                item["near"] = idx.NEAR_PROJECT
                self.index.add(item, idx.tokenize(
                    item["n"] + " " + item["s"] + " " + item["d"]))
        self.index.finalise()

    def test_finds_by_docstring_wording(self):
        hits = self.index.search("create a widget with a name", limit=3)
        self.assertEqual(hits[0]["n"], "widgets.make_widget")

    def test_finds_by_identifier(self):
        hits = self.index.search("build_many", limit=3)
        self.assertEqual(hits[0]["n"], "widgets.WidgetFactory.build_many")

    def test_kind_filter(self):
        hits = self.index.search("widget", limit=10, kind="class")
        self.assertTrue(hits)
        self.assertTrue(all(h["k"] == "class" for h in hits))

    def test_empty_query_returns_nothing(self):
        self.assertEqual(self.index.search("   "), [])

    def test_unmatched_query_returns_nothing(self):
        self.assertEqual(self.index.search("kubernetes helm chart"), [])

    def test_weights_are_separately_controllable(self):
        """The ablation depends on these not being one flag.

        They were, once, and the resulting measurement blamed the wrong signal
        for a collapse in accuracy.
        """
        plain = self.index.search("widget", limit=5, proximity=0.0,
                                  name_weight=0.0, signature_weight=0.0)
        named = self.index.search("widget", limit=5, proximity=0.0,
                                  name_weight=1.0, signature_weight=0.0)
        self.assertTrue(plain and named)

    def test_scores_descend(self):
        hits = self.index.search("widget", limit=5)
        scores = [h["score"] for h in hits]
        self.assertEqual(scores, sorted(scores, reverse=True))


class PersistenceTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_round_trip(self):
        index = idx.Index()
        for item in idx.extract(SAMPLE, "widgets.py", "widgets"):
            item["p"] = "widgets.py"
            item["near"] = idx.NEAR_STDLIB
            index.add(item, idx.tokenize(item["n"] + " " + item["d"]))
        index.finalise()

        path = os.path.join(self.dir, "i.json")
        index.save(path)
        loaded = idx.Index.load(path)
        self.assertIsNotNone(loaded)
        self.assertEqual(len(loaded.docs), len(index.docs))
        self.assertEqual(loaded.search("create a widget")[0]["n"],
                         "widgets.make_widget")

    def test_a_corrupt_index_loads_as_none_rather_than_raising(self):
        path = os.path.join(self.dir, "bad.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertIsNone(idx.Index.load(path))

    def test_a_stale_format_is_rejected(self):
        path = os.path.join(self.dir, "old.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"format": 1, "docs": []}')
        self.assertIsNone(idx.Index.load(path))

    def test_index_path_is_per_project(self):
        self.assertNotEqual(idx.index_path("/a/one"), idx.index_path("/a/two"))


class ScopeTest(unittest.TestCase):
    def test_site_packages_is_skipped_when_walking(self):
        """It lives inside the stdlib directory, so the stdlib walk re-enters it.

        Missing this made a "scoped" build index all 352,728 symbols anyway.
        """
        self.assertIn("site-packages", idx.SKIP_DIRS)
        self.assertIn("dist-packages", idx.SKIP_DIRS)

    def test_project_imports_are_detected(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        with open(os.path.join(directory, "a.py"), "w", encoding="utf-8") as fh:
            fh.write("import json\nfrom collections import OrderedDict\n"
                     "import os.path\n")
        found = idx.project_imports(directory)
        self.assertEqual(found, {"json", "collections", "os"})

    def test_build_indexes_the_project_itself(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        with open(os.path.join(directory, "widgets.py"), "w", encoding="utf-8") as fh:
            fh.write(SAMPLE)
        built = idx.build(directory)
        built.finalise()
        names = {d["n"] for d in built.docs}
        self.assertIn("widgets.make_widget", names)
        hit = next(d for d in built.docs if d["n"] == "widgets.make_widget")
        self.assertEqual(hit["near"], idx.NEAR_PROJECT)


class DocsToolTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        with open(os.path.join(self.dir, "widgets.py"), "w", encoding="utf-8") as fh:
            fh.write(SAMPLE)
        self.ctx = tools.Context(self.dir, config.load(),
                                 permit=lambda *a, **k: True)
        localdocs._CACHE.clear()

    def test_finds_a_symbol_and_reports_where_it_lives(self):
        result = localdocs.docs(self.ctx, query="create a widget")
        self.assertFalse(result.error, result.content)
        self.assertIn("make_widget", result.content)
        self.assertIn("widgets.py:", result.content)
        self.assertIn("this project", result.content)

    def test_shows_the_real_signature(self):
        result = localdocs.docs(self.ctx, query="make_widget")
        self.assertIn("size=3", result.content)

    def test_empty_query_is_rejected(self):
        self.assertTrue(localdocs.docs(self.ctx, query="  ").error)

    def test_a_miss_is_named_as_a_miss(self):
        """BM25 always returns something; the tool must not present it as an answer.

        This query used to come back with NimController and
        FilterVisibilityController, ranked confidently, because "controller"
        matched.
        """
        result = localdocs.docs(self.ctx, query="kubernetes ingress controller")
        self.assertIn("websearch", result.content)
        self.assertIn("does not", result.content.lower().replace("not on this machine",
                                                                 "does not"))

    def test_kind_filter_is_passed_through(self):
        result = localdocs.docs(self.ctx, query="widget factory builds in bulk",
                                kind="class")
        self.assertFalse(result.error, result.content)
        self.assertIn("[class,", result.content)
        self.assertNotIn("[method,", result.content)

    def test_the_index_is_cached_between_calls(self):
        localdocs.docs(self.ctx, query="widget")
        first = localdocs._CACHE.get(os.path.abspath(self.dir))
        localdocs.docs(self.ctx, query="widget")
        self.assertIs(localdocs._CACHE.get(os.path.abspath(self.dir)), first)

    def test_registered_and_read_only(self):
        tools.load()
        self.assertIn("docs", tools.REGISTRY)
        self.assertFalse(tools.get("docs").mutating)


if __name__ == "__main__":
    unittest.main(verbosity=2)
