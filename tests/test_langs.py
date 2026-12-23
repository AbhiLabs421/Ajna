"""Tests for symbol extraction in languages other than Python.

Regex extraction is a trade, so these tests pin both halves of it: the
declaration forms that must be found, and the things that must not be
mistaken for declarations.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import langs      # noqa: E402


def names(source, path, module="m"):
    return {d["n"]: d for d in langs.extract(source, path, module)}


class LanguageDetectionTest(unittest.TestCase):
    def test_known_extensions(self):
        for path, expected in (("a.ts", "js"), ("a.tsx", "js"), ("a.js", "js"),
                               ("a.go", "go"), ("a.rs", "rust"),
                               ("a.java", "java"), ("a.kt", "java"),
                               ("a.c", "c"), ("a.rb", "ruby"), ("a.php", "php")):
            self.assertEqual(langs.language_for(path), expected, path)

    def test_unknown_extensions_are_skipped(self):
        for path in ("a.txt", "a.md", "a.png", "a.lock", "a"):
            self.assertIsNone(langs.language_for(path))

    def test_python_is_not_claimed_here(self):
        self.assertIsNone(langs.language_for("a.py"))


class JavaScriptTest(unittest.TestCase):
    SOURCE = """\
// Build a widget for the given owner.
export function makeWidget(name, size = 3) {
  return name
}

export const resize = async (widget, factor) => {
  return widget
}

/** Holds widgets for one tenant. */
export class WidgetStore {
  /** Fetch every widget. */
  listAll(limit) { return [] }

  async save(widget) { return widget }
}

export interface Widget {
  name: string
}

function helper() {
  if (ready) { return 1 }
  for (const x of xs) { use(x) }
}
"""

    def setUp(self):
        self.found = names(self.SOURCE, "app.ts")

    def test_exported_function(self):
        self.assertIn("m.makeWidget", self.found)
        self.assertEqual(self.found["m.makeWidget"]["s"], "(name, size = 3)")

    def test_arrow_function_assigned_to_a_const(self):
        self.assertIn("m.resize", self.found)

    def test_class_and_interface(self):
        self.assertEqual(self.found["m.WidgetStore"]["k"], "class")
        self.assertEqual(self.found["m.Widget"]["k"], "class")

    def test_methods_inside_a_class(self):
        self.assertIn("m.listAll", self.found)
        self.assertIn("m.save", self.found)

    def test_line_comment_becomes_the_doc(self):
        self.assertIn("Build a widget", self.found["m.makeWidget"]["d"])

    def test_block_comment_becomes_the_doc(self):
        self.assertIn("Fetch every widget", self.found["m.listAll"]["d"])

    def test_control_flow_is_not_a_declaration(self):
        for keyword in ("m.if", "m.for", "m.while", "m.return"):
            self.assertNotIn(keyword, self.found)

    def test_line_numbers_point_at_the_declaration(self):
        line = self.found["m.makeWidget"]["l"]
        self.assertIn("makeWidget", self.SOURCE.splitlines()[line - 1])


class GoTest(unittest.TestCase):
    SOURCE = """\
package widget

// Compute doubles the input value.
func Compute(x int) int { return x * 2 }

type Widget struct {
	Name string
}

type Store interface {
	Save(w Widget) error
}

// Rename changes the widget name.
func (w *Widget) Rename(to string) {}
"""

    def setUp(self):
        self.found = names(self.SOURCE, "util.go")

    def test_plain_function(self):
        self.assertIn("m.Compute", self.found)
        self.assertEqual(self.found["m.Compute"]["s"], "(x int)")

    def test_struct_and_interface(self):
        self.assertIn("m.Widget", self.found)
        self.assertIn("m.Store", self.found)

    def test_a_method_is_named_after_its_receiver(self):
        self.assertIn("m.Widget.Rename", self.found)
        self.assertEqual(self.found["m.Widget.Rename"]["k"], "method")

    def test_doc_comment(self):
        self.assertIn("doubles the input", self.found["m.Compute"]["d"])


class RustTest(unittest.TestCase):
    SOURCE = """\
/// Parse a config file into settings.
pub fn parse_config(path: &str) -> Config { }

pub struct Config {}

pub trait Loader {}

fn private_helper(x: u32) -> u32 { x }

pub async fn fetch_remote(url: &str) {}
"""

    def setUp(self):
        self.found = names(self.SOURCE, "lib.rs")

    def test_public_and_private_functions(self):
        self.assertIn("m.parse_config", self.found)
        self.assertIn("m.private_helper", self.found)

    def test_async_function(self):
        self.assertIn("m.fetch_remote", self.found)

    def test_struct_and_trait(self):
        self.assertEqual(self.found["m.Config"]["k"], "class")
        self.assertEqual(self.found["m.Loader"]["k"], "class")

    def test_triple_slash_doc(self):
        self.assertIn("Parse a config file", self.found["m.parse_config"]["d"])


class JavaTest(unittest.TestCase):
    SOURCE = """\
public class Main {
    // Entry point for the service.
    public static void main(String[] args) {}

    private int computeTotal(List<Item> items) { return 0; }
}

interface Runner {}
"""

    def setUp(self):
        self.found = names(self.SOURCE, "Main.java")

    def test_class_and_interface(self):
        self.assertIn("m.Main", self.found)
        self.assertIn("m.Runner", self.found)

    def test_methods_with_modifiers_and_generics(self):
        self.assertIn("m.main", self.found)
        self.assertIn("m.computeTotal", self.found)

    def test_doc(self):
        self.assertIn("Entry point", self.found["m.main"]["d"])


class RobustnessTest(unittest.TestCase):
    def test_empty_source(self):
        self.assertEqual(langs.extract("", "a.ts", "m"), [])

    def test_a_file_of_only_comments(self):
        self.assertEqual(langs.extract("// nothing here\n", "a.ts", "m"), [])

    def test_unknown_language_yields_nothing(self):
        self.assertEqual(langs.extract("anything", "a.txt", "m"), [])

    def test_a_minified_bundle_does_not_explode(self):
        """One 400 KB line; it must be skipped, not scanned character by character."""
        found = langs.extract("var a=1;" * 50000, "bundle.js", "m")
        self.assertEqual(found, [])

    def test_very_long_files_are_capped(self):
        source = "\n".join("function f%d() {}" % i for i in range(langs.MAX_LINES + 500))
        found = langs.extract(source, "a.js", "m")
        self.assertLessEqual(len(found), langs.MAX_LINES)

    def test_every_entry_has_the_shape_the_index_expects(self):
        for source, path in (
            ("export function a(b) {}\n", "x.ts"),
            ("func A(b int) {}\n", "x.go"),
            ("pub fn a(b: u8) {}\n", "x.rs"),
        ):
            for item in langs.extract(source, path, "m"):
                for key in ("k", "n", "s", "d", "l"):
                    self.assertIn(key, item, path)
                self.assertGreaterEqual(item["l"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
