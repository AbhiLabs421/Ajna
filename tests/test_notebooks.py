"""Tests for notebook reading and editing — easy, medium, complex."""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, tools               # noqa: E402
from ajna.tools import files, notebooks      # noqa: E402


def notebook_json(cells):
    return {"cells": cells, "metadata": {"kernelspec": {"name": "python3"}},
            "nbformat": 4, "nbformat_minor": 5}


def code(source, count=None, outputs=None):
    return {"cell_type": "code", "metadata": {}, "execution_count": count,
            "source": source if isinstance(source, list) else [source],
            "outputs": outputs or []}


def markdown(source):
    return {"cell_type": "markdown", "metadata": {},
            "source": source if isinstance(source, list) else [source]}


class NotebookBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ctx = tools.Context(self.dir, config.load(),
                                 permit=lambda *a, **k: True)

    def write(self, name, document):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(document, fh)
        return path

    def read_back(self, name="nb.ipynb"):
        with open(os.path.join(self.dir, name), encoding="utf-8") as fh:
            return json.load(fh)


# --- easy -------------------------------------------------------------------

class EasyTest(NotebookBase):
    def setUp(self):
        super().setUp()
        self.write("nb.ipynb", notebook_json([
            markdown("# Title\n"),
            code("x = 1\n", count=1),
        ]))

    def test_detection(self):
        self.assertTrue(notebooks.is_notebook("a.ipynb"))
        self.assertTrue(notebooks.is_notebook("A.IPYNB"))
        self.assertFalse(notebooks.is_notebook("a.py"))

    def test_reading_shows_cells_not_json(self):
        result = notebooks.notebook(self.ctx, path="nb.ipynb")
        self.assertFalse(result.error)
        self.assertIn("cell 0 (markdown)", result.content)
        self.assertIn("# Title", result.content)
        self.assertNotIn("cell_type", result.content)

    def test_the_plain_read_tool_routes_to_the_notebook_reader(self):
        result = files.read(self.ctx, "nb.ipynb")
        self.assertIn("cell 1 (code", result.content)
        self.assertNotIn("nbformat", result.content)

    def test_the_plain_edit_tool_refuses_with_a_pointer(self):
        result = files.edit(self.ctx, "nb.ipynb", "x = 1", "x = 2")
        self.assertTrue(result.error)
        self.assertIn("notebook", result.content)

    def test_a_non_notebook_path_is_refused(self):
        self.assertTrue(notebooks.notebook(self.ctx, path="a.py").error)

    def test_a_missing_file_is_reported(self):
        self.assertTrue(notebooks.notebook(self.ctx, path="gone.ipynb").error)

    def test_invalid_json_is_reported_not_raised(self):
        with open(os.path.join(self.dir, "bad.ipynb"), "w") as fh:
            fh.write("{not json")
        result = notebooks.notebook(self.ctx, path="bad.ipynb")
        self.assertTrue(result.error)
        self.assertIn("not valid notebook JSON", result.content)

    def test_json_without_cells_is_reported(self):
        self.write("nocells.ipynb", {"nbformat": 4})
        result = notebooks.notebook(self.ctx, path="nocells.ipynb")
        self.assertTrue(result.error)
        self.assertIn("no cells", result.content)


# --- medium -----------------------------------------------------------------

class MediumTest(NotebookBase):
    def setUp(self):
        super().setUp()
        self.write("nb.ipynb", notebook_json([
            markdown("# Sales\n"),
            code(["import pandas as pd\n", "df = pd.read_csv('s.csv')\n"], count=1,
                 outputs=[{"output_type": "stream", "name": "stdout",
                           "text": ["loaded 900 rows\n"]}]),
            code("df.total.sum()\n", count=2,
                 outputs=[{"output_type": "execute_result",
                           "data": {"text/plain": ["45231.5"]}}]),
        ]))

    def test_outputs_are_shown(self):
        result = notebooks.notebook(self.ctx, path="nb.ipynb")
        self.assertIn("loaded 900 rows", result.content)
        self.assertIn("45231.5", result.content)

    def test_outputs_can_be_suppressed(self):
        result = notebooks.notebook(self.ctx, path="nb.ipynb", outputs=False)
        self.assertNotIn("45231.5", result.content)

    def test_editing_a_cell_changes_only_that_cell(self):
        notebooks.notebook(self.ctx, path="nb.ipynb", action="edit", cell=2,
                           source="df.total.sum().round(2)\n")
        back = self.read_back()
        self.assertEqual(back["cells"][2]["source"], ["df.total.sum().round(2)\n"])
        self.assertIn("pandas", "".join(back["cells"][1]["source"]))

    def test_editing_clears_the_stale_output_of_that_cell_only(self):
        notebooks.notebook(self.ctx, path="nb.ipynb", action="edit", cell=2,
                           source="df.total.mean()\n")
        back = self.read_back()
        self.assertEqual(back["cells"][2]["outputs"], [])
        self.assertIsNone(back["cells"][2]["execution_count"])
        self.assertTrue(back["cells"][1]["outputs"], "cell 1's output was lost")

    def test_notebook_metadata_survives(self):
        notebooks.notebook(self.ctx, path="nb.ipynb", action="edit", cell=2,
                           source="pass\n")
        back = self.read_back()
        self.assertEqual(back["nbformat"], 4)
        self.assertEqual(back["metadata"]["kernelspec"]["name"], "python3")

    def test_source_is_stored_as_a_list_of_lines(self):
        notebooks.notebook(self.ctx, path="nb.ipynb", action="edit", cell=2,
                           source="a = 1\nb = 2\n")
        back = self.read_back()
        self.assertEqual(back["cells"][2]["source"], ["a = 1\n", "b = 2\n"])

    def test_an_out_of_range_cell_is_reported_with_the_valid_range(self):
        result = notebooks.notebook(self.ctx, path="nb.ipynb", action="edit",
                                    cell=99, source="x")
        self.assertTrue(result.error)
        self.assertIn("0 to 2", result.content)

    def test_edit_without_source_is_reported(self):
        self.assertTrue(notebooks.notebook(self.ctx, path="nb.ipynb",
                                           action="edit", cell=0).error)

    def test_a_declined_edit_changes_nothing(self):
        ctx = tools.Context(self.dir, config.load(), permit=lambda *a, **k: False)
        before = self.read_back()
        result = notebooks.notebook(ctx, path="nb.ipynb", action="edit",
                                    cell=2, source="changed\n")
        self.assertTrue(result.error)
        self.assertEqual(self.read_back(), before)


# --- complex ----------------------------------------------------------------

class ComplexTest(NotebookBase):
    def setUp(self):
        super().setUp()
        self.write("nb.ipynb", notebook_json([
            markdown("# Report\n"),
            code("import numpy as np\n", count=1),
            code("data = np.arange(10)\n", count=2),
        ]))

    def test_insert_then_edit_then_delete_leaves_a_valid_notebook(self):
        self.assertFalse(notebooks.notebook(
            self.ctx, path="nb.ipynb", action="insert", cell=2,
            source="mean = data.mean()\n").error)
        self.assertEqual(len(self.read_back()["cells"]), 4)

        self.assertFalse(notebooks.notebook(
            self.ctx, path="nb.ipynb", action="edit", cell=3,
            source="mean = float(data.mean())\n").error)
        self.assertIn("float", "".join(self.read_back()["cells"][3]["source"]))

        self.assertFalse(notebooks.notebook(
            self.ctx, path="nb.ipynb", action="delete", cell=0).error)
        back = self.read_back()
        self.assertEqual(len(back["cells"]), 3)
        self.assertEqual(back["cells"][0]["cell_type"], "code")
        self.assertEqual(back["nbformat"], 4)

    def test_insert_at_the_front(self):
        notebooks.notebook(self.ctx, path="nb.ipynb", action="insert", cell=-1,
                           source="# Preamble\n", cell_type="markdown")
        back = self.read_back()
        self.assertEqual(back["cells"][0]["cell_type"], "markdown")
        self.assertIn("Preamble", "".join(back["cells"][0]["source"]))

    def test_insert_past_the_end_lands_at_the_end(self):
        notebooks.notebook(self.ctx, path="nb.ipynb", action="insert", cell=99,
                           source="last = True\n")
        back = self.read_back()
        self.assertIn("last", "".join(back["cells"][-1]["source"]))

    def test_an_inserted_code_cell_has_the_fields_jupyter_expects(self):
        notebooks.notebook(self.ctx, path="nb.ipynb", action="insert", cell=0,
                           source="x = 1\n")
        cell = self.read_back()["cells"][1]
        for key in ("cell_type", "metadata", "source", "outputs",
                    "execution_count"):
            self.assertIn(key, cell)

    def test_an_inserted_markdown_cell_has_no_output_fields(self):
        notebooks.notebook(self.ctx, path="nb.ipynb", action="insert", cell=0,
                           source="## Notes\n", cell_type="markdown")
        cell = self.read_back()["cells"][1]
        self.assertNotIn("outputs", cell)

    def test_the_delete_message_warns_that_numbers_shift(self):
        result = notebooks.notebook(self.ctx, path="nb.ipynb", action="delete",
                                    cell=0)
        self.assertIn("shifted", result.content)

    def test_unicode_and_escapes_survive_a_round_trip(self):
        source = 'label = "काम \\n नहीं"  # ünïcode\n'
        notebooks.notebook(self.ctx, path="nb.ipynb", action="edit", cell=1,
                           source=source)
        self.assertEqual("".join(self.read_back()["cells"][1]["source"]), source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
