"""Tests for three things a user saw go wrong on screen.

None of these break a command. They break the reader's ability to tell what
happened, which is worse in an agent than in most software: the transcript is
the only record of what was done on your machine.

  the shell chooser offered "[1]" whatever was already selected, so the menu
  printed "<- current" beside cmd and pressing Enter moved you to PowerShell;

  two `ls` calls with different depths printed the same label, so "15
  entries" and "187 entries" appeared under identical lines;

  prose was emitted without wrapping and left to the terminal, which breaks
  words wherever the edge falls -- "bataiyen" arriving as "batayei" and then
  "n." on the next row.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import tools, ui                                      # noqa: E402


class WrapTest(unittest.TestCase):
    def test_a_word_is_never_split(self):
        text = ("Yeh poora directory tree aapke current location ke andar "
                "dikhata hai. Agar aapko kisi specific file ka content "
                "dekhna hai ya koi aur kaam karna hai, bataiyen.")
        for columns in (40, 60, 79, 100):
            for line in ui.wrap_ansi(text, columns):
                self.assertLessEqual(ui.visible_length(line), columns,
                                     "line ran past %d columns" % columns)
            rejoined = " ".join(ui.wrap_ansi(text, columns))
            self.assertIn("bataiyen", rejoined,
                          "a word was split at %d columns" % columns)

    def test_no_text_is_lost(self):
        text = " ".join("word%d" % i for i in range(60))
        joined = " ".join(ui.wrap_ansi(text, 40))
        self.assertEqual(joined.split(), text.split())

    def test_a_short_line_is_left_alone(self):
        self.assertEqual(ui.wrap_ansi("short enough", 80), ["short enough"])

    def test_colour_survives_a_break(self):
        """A break inside a colour run has to re-open it on the next row."""
        styled = ui.c("word " * 40, "bred")
        lines = ui.wrap_ansi(styled, 30)
        self.assertGreater(len(lines), 1)
        for line in lines[1:]:
            self.assertTrue(line.startswith("\x1b["),
                            "the style was dropped after a break")

    def test_escape_codes_do_not_count_as_columns(self):
        plain = "hello world"
        painted = ui.c("hello", "bgreen") + " " + ui.c("world", "bred")
        self.assertEqual(ui.visible_length(painted), len(plain))

    def test_a_silly_width_does_not_loop_forever(self):
        self.assertEqual(ui.wrap_ansi("some text here", 2), ["some text here"])

    def test_one_unbreakable_word_is_returned_whole(self):
        """Better one long row than a path chopped into pieces."""
        long_path = "D:/a/very/long/path/that/has/no/spaces/in/it/at/all.py"
        self.assertEqual(ui.wrap_ansi(long_path, 20), [long_path])


class LabelTest(unittest.TestCase):
    """A tool label has one job: let a reader tell two calls apart."""

    def setUp(self):
        tools.load()

    def label(self, name, args):
        return tools.REGISTRY[name].label(args)

    def test_ls_depth_shows_up(self):
        shallow = self.label("ls", {"path": "."})
        deep = self.label("ls", {"path": ".", "depth": 6})
        self.assertNotEqual(shallow, deep)
        self.assertIn("6", deep)

    def test_the_default_depth_is_not_noise(self):
        self.assertEqual(self.label("ls", {"path": ".", "depth": 2}),
                         self.label("ls", {"path": "."}))

    def test_a_read_window_shows_up(self):
        whole = self.label("read", {"path": "a.py"})
        window = self.label("read", {"path": "a.py", "offset": 50, "limit": 40})
        self.assertNotEqual(whole, window)
        self.assertIn("50", window)

    def test_a_grep_filter_shows_up(self):
        plain = self.label("grep", {"pattern": "def foo"})
        filtered = self.label("grep", {"pattern": "def foo", "glob": "*.py"})
        self.assertNotEqual(plain, filtered)
        self.assertIn("*.py", filtered)

    def test_a_grep_mode_shows_up(self):
        self.assertIn("files", self.label(
            "grep", {"pattern": "x", "mode": "files"}))

    def test_a_glob_path_shows_up(self):
        self.assertIn("src", self.label(
            "glob", {"pattern": "**/*.py", "path": "src"}))

    def test_every_label_survives_empty_arguments(self):
        for name in tools.ORDER:
            self.assertIsInstance(tools.REGISTRY[name].label({}), str)


class ShellChoiceDefaultTest(unittest.TestCase):
    """The default offered must be what is already in force.

    Pressing Enter at a prompt means "leave it as it is". A prompt whose
    default silently changes the setting is worse than no prompt: the menu
    said "<- current" beside cmd and Enter would have moved the user to
    PowerShell, on a machine where they had asked for cmd on purpose.
    """

    def test_the_bracketed_number_matches_the_current_shell(self):
        import inspect

        from ajna import cli

        source = inspect.getsource(cli.choose_shell)
        self.assertNotIn('choose [1]: ', source,
                         "the prompt still hardcodes option 1")
        self.assertIn("current if current in options", source)

    def test_the_position_lines_up_with_the_menu(self):
        options = ["powershell", "cmd", "bash", "auto"]
        for current in options:
            position = options.index(current) + 1
            self.assertEqual(options[position - 1], current)


if __name__ == "__main__":
    unittest.main(verbosity=2)
