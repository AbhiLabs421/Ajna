"""Tests for project-defined slash commands — easy, medium, complex."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import commands      # noqa: E402


class CommandBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        # Never read the developer's real ~/.ajna/commands during a test.
        self._saved_user_dir = commands.USER_DIR
        commands.USER_DIR = os.path.join(self.dir, "_user_commands")
        self.addCleanup(self._restore)

    def _restore(self):
        commands.USER_DIR = self._saved_user_dir

    def write(self, name, body, scope="project"):
        directory = (os.path.join(self.dir, commands.PROJECT_DIR)
                     if scope == "project" else commands.USER_DIR)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        return path


# --- easy -------------------------------------------------------------------

class EasyTest(CommandBase):
    def test_no_commands_directory_is_not_an_error(self):
        self.assertEqual(commands.discover(self.dir), {})

    def test_a_markdown_file_becomes_a_command(self):
        self.write("standup.md", "Summarise what changed today.")
        found = commands.discover(self.dir)
        self.assertIn("standup", found)

    def test_the_description_line_is_taken_out_of_the_body(self):
        self.write("standup.md",
                   "description: Daily summary\nSummarise what changed today.")
        item = commands.discover(self.dir)["standup"]
        self.assertEqual(item.description, "Daily summary")
        self.assertNotIn("description:", item.body)

    def test_without_a_description_the_first_line_is_used(self):
        self.write("standup.md", "Summarise what changed today.")
        item = commands.discover(self.dir)["standup"]
        self.assertIn("Summarise", item.description)

    def test_an_empty_file_is_skipped(self):
        self.write("empty.md", "   \n\n")
        self.assertNotIn("empty", commands.discover(self.dir))

    def test_a_bad_filename_is_skipped(self):
        self.write("Not A Command.md", "body")
        self.write("9lives.md", "body")
        found = commands.discover(self.dir)
        self.assertEqual(found, {})

    def test_non_markdown_files_are_ignored(self):
        self.write("notes.json", '{"a": 1}')
        self.assertEqual(commands.discover(self.dir), {})


# --- medium -----------------------------------------------------------------

class MediumTest(CommandBase):
    def test_args_are_substituted(self):
        self.write("release.md", "Cut a release for $ARGS and tag it.")
        item = commands.discover(self.dir)["release"]
        self.assertEqual(item.render("v2.1"), "Cut a release for v2.1 and tag it.")

    def test_positional_placeholders(self):
        self.write("compare.md", "Compare $1 against $2 and report.")
        item = commands.discover(self.dir)["compare"]
        self.assertEqual(item.render("main develop"),
                         "Compare main against develop and report.")

    def test_missing_positionals_become_empty_not_literal(self):
        self.write("compare.md", "Compare $1 against $2.")
        item = commands.discover(self.dir)["compare"]
        self.assertNotIn("$2", item.render("main"))

    def test_arguments_are_appended_when_there_is_no_placeholder(self):
        """Typing something must never be silently discarded."""
        self.write("review.md", "Review the current diff carefully.")
        item = commands.discover(self.dir)["review"]
        rendered = item.render("focus on error handling")
        self.assertIn("Review the current diff", rendered)
        self.assertIn("focus on error handling", rendered)

    def test_no_arguments_leaves_a_clean_prompt(self):
        self.write("review.md", "Review the current diff.")
        self.assertEqual(commands.discover(self.dir)["review"].render(""),
                         "Review the current diff.")

    def test_a_project_command_beats_a_personal_one_of_the_same_name(self):
        self.write("review.md", "personal version", scope="user")
        self.write("review.md", "project version", scope="project")
        item = commands.discover(self.dir)["review"]
        self.assertEqual(item.scope, "project")
        self.assertIn("project version", item.body)

    def test_personal_commands_are_found_when_the_project_has_none(self):
        self.write("mine.md", "my own workflow", scope="user")
        found = commands.discover(self.dir)
        self.assertIn("mine", found)
        self.assertEqual(found["mine"].scope, "user")


# --- complex ----------------------------------------------------------------

class ComplexTest(CommandBase):
    def test_create_then_discover_then_render(self):
        path = commands.create(
            self.dir, "deploy", "Deploy to an environment",
            "Deploy the current branch to $1.\n\n"
            "Steps:\n1. run the tests\n2. build\n3. push to $1\n"
            "4. check the health endpoint")
        self.assertTrue(os.path.isfile(path))

        item = commands.discover(self.dir)["deploy"]
        self.assertEqual(item.description, "Deploy to an environment")
        rendered = item.render("staging")
        self.assertIn("push to staging", rendered)
        self.assertNotIn("$1", rendered)

    def test_a_multi_line_workflow_survives_the_round_trip(self):
        body = ("Check every item:\n\n"
                "- [ ] tests pass\n"
                "- [ ] CHANGELOG has an entry for $ARGS\n"
                "- [ ] version bumped\n\n"
                "Report which ones fail.")
        commands.create(self.dir, "checklist", "Release checklist", body)
        rendered = commands.discover(self.dir)["checklist"].render("v3.0")
        self.assertIn("CHANGELOG has an entry for v3.0", rendered)
        self.assertEqual(rendered.count("- [ ]"), 3)

    def test_invalid_names_are_refused_at_creation(self):
        for name in ("Bad Name", "9lives", "", "has/slash"):
            with self.assertRaises(ValueError, msg=name):
                commands.create(self.dir, name, "d", "b")

    def test_an_oversized_file_is_skipped_rather_than_loaded(self):
        self.write("huge.md", "x" * (commands.MAX_BYTES + 10))
        self.assertNotIn("huge", commands.discover(self.dir))


if __name__ == "__main__":
    unittest.main(verbosity=2)
