"""Craft rules: things a page is not broken without, and is worse for lacking.

These sit one step below the checks in test_page_problems. A missing viewport
tag makes a page unusable on a phone; a missing focus ring makes it unusable
only for somebody navigating by keyboard, and an unlabelled field only for
somebody using a screen reader. Same kind of rule, narrower audience, and
that is exactly why nobody notices them: the person who wrote the page is
never the person they fail.

Three rules, deliberately. Right-aligned numeric columns with tabular figures
belongs here too and is not here, because in both dashboards the table rows
are built by JavaScript and the static file contains no <td> at all. A check
reading the markup would grade every such page on a table it cannot see.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna.agent import (                              # noqa: E402
    _contrast, _contrast_problems, _craft_problems, _relative_luminance)


def page(style="", body=""):
    return ("<!doctype html><html><head><style>%s</style></head>"
            "<body>%s</body></html>" % (style, body))


class ContrastMathTest(unittest.TestCase):
    """Known values first. A ratio nobody has checked is just a number."""

    def test_black_on_white_is_twentyone(self):
        self.assertAlmostEqual(_contrast("#000000", "#ffffff"), 21.0, places=1)

    def test_a_colour_against_itself_is_one(self):
        self.assertAlmostEqual(_contrast("#3b82f6", "#3b82f6"), 1.0, places=2)

    def test_the_published_boundary_case(self):
        """#777 on white is 4.48:1 -- the canonical just-fails example."""
        self.assertAlmostEqual(_contrast("#777777", "#ffffff"), 4.48, places=1)

    def test_it_does_not_matter_which_way_round(self):
        self.assertEqual(_contrast("#000", "#fff"), _contrast("#fff", "#000"))

    def test_shorthand_hex_expands(self):
        self.assertEqual(_relative_luminance("#fff"),
                         _relative_luminance("#ffffff"))


class ContrastCheckTest(unittest.TestCase):

    LIGHT = ":root { --bg: #ffffff; --ink: %s; }"
    DARK = "@media (prefers-color-scheme: dark) { :root { %s } }"
    BODY = "body { background: var(--bg); color: var(--ink); }"

    def found(self, style):
        return _contrast_problems("p.html", page(style))

    def test_pale_text_is_reported(self):
        found = self.found((self.LIGHT % "#b9b9b9") + self.BODY)
        self.assertEqual(len(found), 1)
        self.assertIn("2.0 to 1", found[0])

    def test_a_page_readable_in_light_and_not_in_dark(self):
        """The failure whoever wrote the page never sees; they are on light."""
        found = self.found((self.LIGHT % "#222222") +
                           (self.DARK % "--bg: #1a1a1a; --ink: #333333;") +
                           self.BODY)
        self.assertEqual(len(found), 1)
        self.assertIn("dark mode", found[0])

    def test_the_light_pass_does_not_read_the_dark_variables(self):
        """The first version let the dark :root overwrite the light one and
        then graded the same pair twice, calling one of them light mode."""
        found = self.found((self.LIGHT % "#222222") +
                           (self.DARK % "--bg: #1a1a1a; --ink: #333333;") +
                           self.BODY)
        self.assertNotIn("light mode", " ".join(found))

    def test_both_themes_fine_is_silent(self):
        self.assertEqual(
            self.found((self.LIGHT % "#1a1a1a") +
                       (self.DARK % "--bg: #141312; --ink: #f0ece6;") +
                       self.BODY), [])

    def test_silent_when_the_colours_do_not_resolve(self):
        """A guessed ratio reads as authoritative and would be worse than
        no ratio at all, so an unresolvable page returns nothing."""
        self.assertEqual(self.found("body { color: var(--nowhere); }"), [])
        self.assertEqual(self.found("p { color: #ccc; }"), [])


class FocusTest(unittest.TestCase):

    def test_removing_the_outline_with_nothing_in_its_place(self):
        found = _craft_problems("p.html", page(
            "button { outline: none; }", "<button>Go</button>"))
        self.assertTrue(any("Tab" in p for p in found))

    def test_replacing_it_is_fine(self):
        found = _craft_problems("p.html", page(
            "button { outline: none; } button:focus-visible "
            "{ outline: 2px solid #2f6f4e; }", "<button>Go</button>"))
        self.assertEqual([p for p in found if "Tab" in p], [])

    def test_never_removing_it_is_fine(self):
        found = _craft_problems("p.html", page(
            "button { border: 0; }", "<button>Go</button>"))
        self.assertEqual([p for p in found if "Tab" in p], [])

    def test_silent_on_a_page_with_nothing_to_focus(self):
        found = _craft_problems("p.html", page(
            "div { outline: none; }", "<p>Just words.</p>"))
        self.assertEqual([p for p in found if "Tab" in p], [])


class FieldLabelTest(unittest.TestCase):

    def flagged(self, body):
        return [p for p in _craft_problems("p.html", page("", body))
                if "screen reader" in p]

    def test_a_placeholder_is_not_a_label(self):
        """It disappears the moment somebody types, which is exactly when
        they would want to check what the field was for."""
        self.assertTrue(self.flagged('<input type="text" placeholder="Task">'))

    def test_aria_label_counts(self):
        self.assertEqual(
            self.flagged('<input type="text" aria-label="Task">'), [])

    def test_a_label_element_counts(self):
        self.assertEqual(self.flagged(
            '<label for="t">Task</label><input type="text" id="t">'), [])

    def test_a_wrapping_label_counts(self):
        self.assertEqual(self.flagged(
            '<label>Task <input type="text"></label>'), [])

    def test_a_label_for_something_else_does_not_count(self):
        self.assertTrue(self.flagged(
            '<label for="other">Other</label><input type="text" id="t">'))

    def test_buttons_and_hidden_fields_are_not_fields_to_label(self):
        self.assertEqual(self.flagged(
            '<input type="submit" value="Add">'
            '<input type="hidden" name="csrf">'), [])

    def test_it_says_how_many_and_shows_one(self):
        found = self.flagged('<input type="text" placeholder="Task">'
                             '<textarea placeholder="Notes"></textarea>')
        self.assertIn("2 fields", found[0])


if __name__ == "__main__":
    unittest.main()
