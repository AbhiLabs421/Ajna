"""Tests for the import graph and the map built on it.

Everything here is checked against a small project written into a temporary
directory, because the interesting cases are the ones this project does not
happen to contain: a dynamic import, a package `__init__` doing relative
imports, a file nothing depends on.

Two of these tests exist because the code was wrong in exactly that way, and
the map found it in itself:

  a relative import inside a package `__init__` was resolved against the
  parent, so `from . import audit` in `ajna/tools/__init__.py` recorded an
  edge to `ajna.audit`, which does not exist, and three real modules showed a
  dependent count of zero;

  imports written inside functions were merged with module-level ones, which
  is right for "what might break" and useless for a picture -- one registry
  importing every tool inside `load()` made seven unrelated modules report a
  reach of 52 to 58 out of 68.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import impact, xray                                   # noqa: E402


def write(root, relative, text):
    path = os.path.join(root, relative)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        write(self.root, "app/__init__.py", "from . import core\n")
        write(self.root, "app/core.py", "VALUE = 1\n")
        write(self.root, "app/helper.py", "from .core import VALUE\n")
        write(self.root, "app/lonely.py", "X = 2\n")
        write(self.root, "app/lazy.py",
              "def go():\n    from . import helper\n    return helper\n")
        write(self.root, "tests/test_core.py",
              "from app import core\n\n\nclass T:\n    pass\n")
        write(self.root, "tests/test_helper.py",
              "from app import helper\n\n\nclass T:\n    pass\n")
        self.graph = impact.Graph(self.root).scan()

    def test_it_finds_the_modules(self):
        self.assertIn("app.core", self.graph.modules)
        self.assertIn("app", self.graph.modules)

    def test_it_finds_the_tests(self):
        self.assertEqual(self.graph.tests,
                         {"tests.test_core", "tests.test_helper"})

    def test_a_package_init_resolves_relative_imports_to_itself(self):
        """`from . import core` in `app/__init__.py` means `app.core`.

        Resolved against the parent it becomes a bare `core`, the edge lands
        on nothing, and the module looks like nobody depends on it.
        """
        self.assertIn("app.core", self.graph.imports["app"])

    def test_a_module_resolves_relative_imports_to_its_package(self):
        self.assertIn("app.core", self.graph.imports["app.helper"])

    def test_changing_a_leaf_selects_its_test(self):
        tests, reason = self.graph.tests_for(["app/helper.py"])
        self.assertIsNone(reason)
        self.assertIn("tests.test_helper", tests)

    def test_changing_a_shared_module_selects_both(self):
        tests, reason = self.graph.tests_for(["app/core.py"])
        self.assertIsNone(reason)
        self.assertEqual(tests, {"tests.test_core", "tests.test_helper"})

    def test_a_module_nothing_imports_selects_nothing(self):
        tests, reason = self.graph.tests_for(["app/lonely.py"])
        self.assertIsNone(reason)
        self.assertEqual(tests, set())

    def test_an_unknown_file_falls_back_to_everything(self):
        """The conservative direction is the only safe one.

        A selector that guesses when it cannot see is worse than no selector:
        it hands back a green tick that means nothing.
        """
        tests, reason = self.graph.tests_for(["somewhere/else.py"])
        self.assertEqual(tests, self.graph.tests)
        self.assertIsNotNone(reason)

    def test_a_dynamic_import_falls_back_to_everything(self):
        write(self.root, "app/sneaky.py",
              "import importlib\n\n\n"
              "def load(name):\n    return importlib.import_module(name)\n")
        graph = impact.Graph(self.root).scan()
        self.assertIn("app.sneaky", graph.dynamic)
        tests, reason = graph.tests_for(["app/sneaky.py"])
        self.assertEqual(tests, graph.tests)
        self.assertIn("computed name", reason)

    def test_a_function_level_import_still_counts_for_selection(self):
        """Conservative on purpose: `lazy.go()` really can reach `helper`."""
        self.assertIn("app.helper", self.graph.imports["app.lazy"])

    def test_a_function_level_import_is_not_a_direct_edge(self):
        """...but it is not what runs when the file is imported."""
        self.assertNotIn("app.helper", self.graph.direct["app.lazy"])

    def test_the_two_graphs_give_different_answers(self):
        full = self.graph.dependents("app.helper")
        direct = self.graph.dependents("app.helper", direct_only=True)
        self.assertIn("app.lazy", full)
        self.assertNotIn("app.lazy", direct)

    def test_a_broken_file_does_not_stop_the_scan(self):
        write(self.root, "app/broken.py", "def (:\n")
        graph = impact.Graph(self.root).scan()
        self.assertIn("app.core", graph.modules)
        self.assertIn("app.broken", graph.dynamic)


class MapTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        write(self.root, "app/__init__.py", "")
        write(self.root, "app/base.py", "V = 1\n")
        for i in range(4):
            write(self.root, "app/user%d.py" % i, "from .base import V\n")
        write(self.root, "app/quiet.py", "Y = 2\n")
        write(self.root, "tests/test_base.py", "from app import base\n")

    def test_reach_counts_dependents_not_itself(self):
        modules, _graph = xray.survey(self.root, package="app")
        by_name = {m.name: m for m in modules}
        self.assertEqual(by_name["app.base"].reach, 4)
        self.assertEqual(by_name["app.quiet"].reach, 0)

    def test_an_undefended_module_is_named(self):
        """Carrying weight with nothing watching is the whole warning.

        A module nothing imports is not undefended, it is merely unused, and
        saying so would bury the one line that matters under every leaf in
        the project.
        """
        write(self.root, "app/risky.py", "Z = 3\n")
        write(self.root, "app/leans.py", "from .risky import Z\n")
        modules, _graph = xray.survey(self.root, package="app")
        lines = xray.render(modules, colour=False)
        self.assertTrue(any("no test" in line for line in lines), lines)
        self.assertIn("risky", "\n".join(lines))

    def test_an_unused_module_is_not_called_undefended(self):
        modules, _graph = xray.survey(self.root, package="app")
        by_name = {m.name: m for m in modules}
        self.assertEqual(by_name["app.quiet"].reach, 0)
        lines = xray.render(modules, colour=False)
        undefended = [line for line in lines if "no test" in line]
        self.assertFalse(any("quiet" in line for line in undefended))

    def test_ties_share_a_rank(self):
        """The bug this exists for painted the best-defended module red.

        Twenty-one modules sat at the same guard count; giving them
        twenty-one consecutive ranks spread them across the whole defence
        scale on no evidence, and whichever landed at the bottom of its own
        tie group was reported as the most dangerous file in the project.
        """
        ranks = xray._ranks([5, 5, 5, 9])
        self.assertEqual(ranks[5], ranks[5])
        self.assertEqual(len(set(ranks.values())), 2)
        self.assertLess(ranks[5], ranks[9])

    def test_one_distinct_value_does_not_divide_by_zero(self):
        ranks = xray._ranks([7, 7, 7])
        self.assertEqual(set(ranks.values()), {0.5})

    def test_an_empty_project_renders_something(self):
        self.assertTrue(xray.render([], colour=False))

    def test_a_bare_reexport_is_left_off_the_map(self):
        write(self.root, "app/shim/__init__.py",
              '"""Doc."""\n\nfrom ..base import V\n')
        modules, _graph = xray.survey(self.root, package="app")
        self.assertNotIn("app.shim", {m.name for m in modules})

    def test_a_package_with_real_code_stays_on_the_map(self):
        write(self.root, "app/real/__init__.py",
              "from ..base import V\n\nDOUBLE = V * 2\n")
        modules, _graph = xray.survey(self.root, package="app")
        self.assertIn("app.real", {m.name for m in modules})

    def test_the_shockwave_names_the_file_and_its_ring(self):
        lines = xray.shockwave(self.root, os.path.join(self.root, "app", "base.py"),
                               colour=False)
        text = "\n".join(lines)
        self.assertIn("app.base", text)
        self.assertIn("depth 1", text)

    def test_the_shockwave_says_when_nothing_depends_on_it(self):
        lines = xray.shockwave(self.root,
                               os.path.join(self.root, "app", "quiet.py"),
                               colour=False)
        self.assertIn("contained", "\n".join(lines))

    def test_the_shockwave_refuses_a_file_it_does_not_know(self):
        lines = xray.shockwave(self.root, "/nowhere/at/all.py", colour=False)
        self.assertIn("not a Python module", "\n".join(lines))


if __name__ == "__main__":
    unittest.main(verbosity=2)
