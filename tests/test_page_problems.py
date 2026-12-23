"""The check that reads back the page the agent just wrote.

Across six runs of one prompt, five pages carried a dark-mode block and one
did not. The system prompt gives the exact lines to copy, so there was no
wording left to add -- asking harder is not a mechanism. This reads the file
instead and states what is missing, the same way the syntax check does.

The tests that matter most are the quiet ones. A fragment, a template, an
email body, a snippet someone asked to be shown: a viewport complaint on any
of those is noise, and noise is how a useful check gets switched off.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna.agent import (                            # noqa: E402
    _hardcoded_light_backgrounds, _page_problems)


def page(head="", body="", style="background: var(--bg);"):
    """A page fixture that is itself correct.

    This used to hardcode `background: #fff` on the body, and the moment the
    hardcoded-colour check existed it flagged three of these tests. The check
    was right: with a dark block in the head, that fixture was a page that
    stays white at night. The fixture changed, not the check.
    """
    return (
        "<!doctype html>\n<html>\n<head>\n<meta charset='utf-8'>\n%s\n"
        "<style>:root { --bg: #fff; }\nbody { %s }</style>\n"
        "</head>\n<body>%s</body>\n</html>"
        % (head, style, body))


VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1">'
DARK = "<style>@media (prefers-color-scheme: dark) { :root { --bg: #000; } }</style>"


def problems(text, path="index.html"):
    return _page_problems(path, path, text)


class PageProblemsTest(unittest.TestCase):

    # -- it names what is missing ----------------------------------------

    def test_a_page_with_no_viewport_is_reported(self):
        found = problems(page())
        self.assertTrue(any("viewport" in p for p in found))

    def test_the_report_carries_the_exact_line_to_add(self):
        """A fact plus the fix. 'Add a viewport tag' would be homework."""
        found = " ".join(problems(page()))
        self.assertIn('content="width=device-width, initial-scale=1"', found)

    def test_a_page_that_sets_colours_and_ignores_the_theme(self):
        found = problems(page(head=VIEWPORT))
        self.assertTrue(any("prefers-color-scheme" in p for p in found))

    def test_unguarded_storage_is_reported(self):
        text = page(head=VIEWPORT + DARK,
                    body="<script>const t = localStorage.getItem('k');</script>")
        self.assertTrue(any("localStorage" in p for p in problems(text)))

    def test_a_finished_page_is_reported_clean(self):
        text = page(
            head=VIEWPORT + DARK,
            body="<script>let t = [];\n"
                 "try { t = JSON.parse(localStorage.getItem('k') || '[]'); }\n"
                 "catch (e) {}</script>")
        self.assertEqual(problems(text), [])

    # -- it stays quiet everywhere else ----------------------------------

    def test_silent_on_a_fragment(self):
        """A template or a partial is not a page and wants none of this."""
        fragment = "<div class='row'><span>Total</span></div>"
        self.assertEqual(problems(fragment, "row.html"), [])

    def test_silent_on_files_that_are_not_html(self):
        self.assertEqual(problems(page(), "notes.md"), [])
        self.assertEqual(problems(page(), "server.py"), [])

    def test_no_theme_complaint_when_the_page_sets_no_colours(self):
        """Unstyled markup follows the browser's own theme already."""
        text = ("<!doctype html>\n<html><head>%s</head>"
                "<body><p>hello</p></body></html>" % VIEWPORT)
        self.assertEqual(problems(text), [])

    def test_guarded_storage_is_not_reported(self):
        text = page(head=VIEWPORT + DARK,
                    body="<script>try { localStorage.setItem('k', '1'); } "
                         "catch (e) {}</script>")
        self.assertEqual(problems(text), [])

    def test_a_catch_after_the_call_counts(self):
        """try { ... } catch on the following line is the same guarantee."""
        text = page(head=VIEWPORT + DARK,
                    body="<script>try {\n  localStorage.setItem('k', '1');\n"
                         "} catch (e) { console.log(e); }</script>")
        self.assertEqual(problems(text), [])

    def test_storage_is_reported_once_not_per_call(self):
        calls = "\n".join("localStorage.setItem('k%d', 1);" % n
                          for n in range(10))
        found = problems(page(head=VIEWPORT + DARK,
                              body="<script>%s</script>" % calls))
        self.assertEqual(len([p for p in found if "localStorage" in p]), 1)



class HardcodedLightBackgroundTest(unittest.TestCase):
    """The failure the dark-mode check itself created.

    Before that check a page often had no dark block, stayed light all over,
    and stayed readable. Now the block is always there, so every surface
    flips -- and a background left as a literal stays pale while the text
    colour above it turns pale too. The row goes blank, not ugly. Whoever
    wrote the page never sees it; they are on light.
    """

    DARK = ("@media (prefers-color-scheme: dark) { :root { --bg: #111; "
            "--ink: #eee; } }")

    def css(self, rules, dark=True):
        return ("<!doctype html><html><head>%s<style>:root { --bg: #fff; "
                "--card: #fff; } body { background: var(--bg); } %s %s</style>"
                "</head><body></body></html>"
                % (VIEWPORT, rules, self.DARK if dark else ""))

    def flagged(self, rules, dark=True):
        return _hardcoded_light_backgrounds(self.css(rules, dark))

    # -- the real bug ----------------------------------------------------

    def test_the_striped_row_that_went_blank(self):
        """Verbatim from the dashboard: readable in light, invisible in dark."""
        self.assertEqual(
            self.flagged("tr:nth-child(even) td { background:#f9fafb; }"),
            ["#f9fafb"])

    def test_the_report_says_what_to_do_with_it(self):
        found = " ".join(_page_problems(
            "index.html", "index.html",
            self.css("tr:nth-child(even) td { background:#f9fafb; }")))
        self.assertIn("var(--name)", found)
        self.assertIn("unreadable", found)

    def test_plain_white_is_caught(self):
        self.assertEqual(self.flagged(".card { background: white; }"),
                         ["white"])

    def test_short_hex_is_caught(self):
        self.assertEqual(self.flagged(".card { background: #fff; }"), ["#fff"])

    def test_rgb_is_caught(self):
        self.assertEqual(self.flagged(".c { background: rgb(250, 250, 250); }"),
                         ["rgb(250, 250, 250)"])

    def test_a_pale_gradient_is_caught(self):
        self.assertTrue(self.flagged(
            ".h { background: linear-gradient(#ffffff, #f2f2f2); }"))

    def test_each_value_is_named_once(self):
        rules = " ".join(".r%d { background: #fff; }" % n for n in range(6))
        self.assertEqual(self.flagged(rules), ["#fff"])

    # -- and the cases that must stay quiet ------------------------------

    def test_a_variable_is_the_whole_point(self):
        self.assertEqual(self.flagged(".card { background: var(--card); }"), [])

    def test_a_dark_accent_is_fine(self):
        """A green button stays green in both themes and should."""
        self.assertEqual(self.flagged(".add { background: #2f6f4e; }"), [])

    def test_colours_inside_the_dark_block_are_not_read_as_ordinary_css(self):
        """The block nests, so a first-`}` scan would leak half of it back."""
        page = ("<!doctype html><html><head>%s<style>"
                "@media (prefers-color-scheme: dark) {"
                "  :root { --bg: #111; }"
                "  .sheet { background: #ffffff; }"      # deliberate, in-block
                "}</style></head><body></body></html>" % VIEWPORT)
        self.assertEqual(_hardcoded_light_backgrounds(page), [])

    def test_silent_when_the_page_has_no_dark_block_at_all(self):
        """Then there is nothing to be inconsistent with, and the missing
        block is already reported as its own separate problem."""
        self.assertEqual(
            self.flagged("tr:nth-child(even) td { background:#f9fafb; }",
                         dark=False), [])

    def test_transparent_and_none_carry_no_colour(self):
        self.assertEqual(self.flagged(".a { background: transparent; } "
                                      ".b { background: none; }"), [])

    # -- the one false positive it had, and no longer has ----------------

    def test_a_toggle_knob_is_a_shape_not_a_surface(self):
        """::before and ::after are drawn shapes -- a knob, a caret. No text
        sits on one, so a hardcoded white there is a decision. This failed a
        correct toggle in two different pages at once before it was narrowed.
        """
        self.assertEqual(self.flagged(
            ".switch span::after { content: ''; background: #fff; }"), [])

    def test_the_element_itself_is_still_judged(self):
        """Only the pseudo-element is exempt, not the rule around it."""
        self.assertEqual(self.flagged(
            ".switch span { background: #f3f4f6; }"), ["#f3f4f6"])

    def test_the_real_pairing_this_rule_exists_for(self):
        """A pale literal background under a themed text colour: readable in
        light, and in dark the text turns pale on a surface that did not."""
        self.assertEqual(self.flagged(
            ".btn { background:#e5e7eb; color: var(--ink); }"), ["#e5e7eb"])


if __name__ == "__main__":
    unittest.main()
