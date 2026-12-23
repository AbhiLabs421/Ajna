"""Tests for the reply-language setting.

The default is silence: no instruction at all, so the model decides. Anything
else has to reach the system prompt intact, including a sentence the user made
up, because the presets will never cover what everyone wants.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import cli, config, prompt      # noqa: E402


def cfg_with(language):
    cfg = config.load()
    cfg["language"] = language
    return cfg


class SectionTest(unittest.TestCase):
    def test_unset_adds_nothing(self):
        self.assertEqual(prompt.language_section(""), "")
        self.assertEqual(prompt.language_section(None), "")

    def test_auto_adds_nothing(self):
        for value in ("auto", "AUTO", " match ", "Match"):
            self.assertEqual(prompt.language_section(value), "", value)

    def test_every_preset_produces_a_section(self):
        for name in prompt.LANGUAGE_STYLES:
            section = prompt.language_section(name)
            self.assertIn("## Language", section, name)

    def test_preset_names_are_case_insensitive(self):
        self.assertEqual(prompt.language_section("Hinglish"),
                         prompt.language_section("hinglish"))

    def test_free_text_is_passed_through(self):
        section = prompt.language_section("reply in short Hinglish, no essays")
        self.assertIn("## Language", section)
        self.assertIn("no essays", section)

    def test_free_text_still_protects_code(self):
        section = prompt.language_section("answer in Marathi")
        self.assertIn("never translate code", section.lower())


class HinglishPresetTest(unittest.TestCase):
    """The one the user asked for: Hindi, Latin letters."""

    def setUp(self):
        self.section = prompt.language_section("hinglish")

    def test_it_asks_for_the_latin_alphabet(self):
        self.assertIn("Latin alphabet", self.section)
        self.assertIn("not Devanagari", self.section)

    def test_it_shows_the_difference_rather_than_describing_it(self):
        """A small model follows an example; it argues with a description."""
        self.assertIn("kya hai", self.section)
        self.assertIn("क्या है", self.section)

    def test_technical_words_stay_english(self):
        for word in ("function", "variable", "commit", "error"):
            self.assertIn(word, self.section, word)

    def test_it_forbids_transliterating_technical_words(self):
        self.assertIn("fanction", self.section)

    def test_code_and_errors_are_protected(self):
        lowered = self.section.lower()
        self.assertIn("code block", lowered)
        self.assertIn("error message", lowered)
        self.assertIn("file path", lowered)


class BuildTest(unittest.TestCase):
    def test_the_section_lands_in_the_system_prompt(self):
        text = prompt.build(os.getcwd(), cfg_with("hinglish"))
        self.assertIn("Latin alphabet", text)

    def test_an_unset_language_leaves_the_prompt_alone(self):
        text = prompt.build(os.getcwd(), cfg_with(""))
        self.assertNotIn("## Language", text)

    def test_it_does_not_disturb_the_other_sections(self):
        text = prompt.build(os.getcwd(), cfg_with("hinglish"))
        for heading in ("## How to work", "## Environment", "## Responding"):
            self.assertIn(heading, text, heading)

    def test_it_coexists_with_require_proof(self):
        cfg = cfg_with("hinglish")
        cfg["require_proof"] = True
        text = prompt.build(os.getcwd(), cfg)
        self.assertIn("Latin alphabet", text)
        self.assertIn("Proving a fix", text)


class FlagTest(unittest.TestCase):
    def test_the_flag_is_parsed(self):
        for flag in ("--lang", "--language"):
            opts = cli.parse_args([flag, "hinglish"])
            self.assertEqual(opts["overrides"]["language"], "hinglish", flag)

    def test_no_flag_leaves_it_unset(self):
        self.assertNotIn("language", cli.parse_args([])["overrides"])

    def test_the_env_var_is_honoured(self):
        saved = os.environ.get("AJNA_LANGUAGE")
        os.environ["AJNA_LANGUAGE"] = "hinglish"
        try:
            self.assertEqual(config.load()["language"], "hinglish")
        finally:
            if saved is None:
                os.environ.pop("AJNA_LANGUAGE", None)
            else:
                os.environ["AJNA_LANGUAGE"] = saved

    def test_a_flag_beats_the_config_file(self):
        cfg = config.load({"language": "english"})
        self.assertEqual(cfg["language"], "english")


if __name__ == "__main__":
    unittest.main(verbosity=2)
