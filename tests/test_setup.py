"""Tests for the four questions that decide whether ajna can talk at all.

The old flow asked for a provider by name, demanded an API key every time,
and never asked about the URL -- so the one case that most needed help,
pointing at somebody else's endpoint, was the one it could not do.

Two of the tests below exist for bugs of the same shape, found a day apart in
two different prompts:

  the shell chooser offered `[1]` whatever was already selected, so pressing
  Enter silently switched shells;

  the setup wrote `cfg.provider = chosen` and *then* asked whether the
  provider had changed -- always "no" -- so choosing ollama-local offered
  `https://ollama.com` as the URL to accept.

Both are the same mistake: a default that quietly undoes the thing it is
confirming.
"""

import builtins
import io
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import cli, config                                    # noqa: E402


class Answers:
    """Feed typed answers to input(), and record what was asked."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def __enter__(self):
        self.real = builtins.input
        it = iter(self.answers)

        def fake(prompt=""):
            self.prompts.append(prompt)
            try:
                return next(it)
            except StopIteration:
                raise EOFError
        builtins.input = fake
        return self

    def __exit__(self, *exc):
        builtins.input = self.real

    def asked(self, needle):
        return [p for p in self.prompts if needle in p]


class Quiet:
    """Stop setup reaching the network, writing to disk, or printing.

    The printing matters as much as the rest. Twenty-one runs of an
    interactive wizard scrolling past inside a test suite is noise, and noise
    in test output is where a real failure goes unseen.
    """

    def __enter__(self):
        self.stdout = sys.stdout
        sys.stdout = io.StringIO()
        self.client = cli.Client
        cli.Client = type("Fake", (), {
            "__init__": lambda self, cfg: None,
            "complete": lambda self, *a, **k: "ready"})
        self.save = config.Config.save
        config.Config.save = lambda self: None
        return self

    def __exit__(self, *exc):
        sys.stdout = self.stdout
        cli.Client = self.client
        config.Config.save = self.save


def fresh():
    cfg = config.load()
    cfg["api_key"] = ""
    # The machine running the tests has its own config; an earlier
    # "this endpoint needs no key" answer must not leak into these cases.
    cfg.pop("api_key_required", None)
    # Likewise a custom base_url (a local gateway, say) would make every
    # "hosted endpoint" case here look local.
    cfg["base_url"] = ""
    return cfg


class ChoiceTest(unittest.TestCase):
    def test_the_default_is_the_current_provider(self):
        """Enter must keep what is already set, not pick the first row."""
        cfg = fresh()
        cfg.provider = "openai"
        options = sorted(config.PROVIDERS) + ["shared"]
        expected = options.index("openai") + 1
        with Quiet(), Answers(["", "", "n", ""]) as typed:
            cli.setup(cfg)
        chose = typed.asked("choose")
        self.assertTrue(chose)
        self.assertIn("[%d]" % expected, chose[0],
                      "the prompt offered a different provider as default")
        self.assertEqual(cfg.provider, "openai")

    def test_a_number_picks_that_provider(self):
        options = sorted(config.PROVIDERS) + ["shared"]
        target = options.index("groq") + 1
        cfg = fresh()
        with Quiet(), Answers([str(target), "", "y", "k", ""]):
            cli.setup(cfg)
        self.assertEqual(cfg.provider, "groq")

    def test_a_name_works_too(self):
        cfg = fresh()
        with Quiet(), Answers(["together", "", "y", "k", ""]):
            cli.setup(cfg)
        self.assertEqual(cfg.provider, "together")

    def test_nonsense_is_refused(self):
        cfg = fresh()
        with Quiet(), Answers(["banana"]):
            self.assertEqual(cli.setup(cfg), 2)


class UrlTest(unittest.TestCase):
    def test_switching_provider_offers_that_provider_url(self):
        """The bug: it offered the *previous* provider's URL.

        One Enter away from a config that names one provider and points at
        another's endpoint.
        """
        cfg = fresh()
        cfg.provider = "ollama"
        cfg.base_url = "https://ollama.com"
        options = sorted(config.PROVIDERS) + ["shared"]
        local = options.index("ollama-local") + 1
        with Quiet(), Answers([str(local), "", "n", ""]) as typed:
            cli.setup(cfg)
        offered = typed.asked("URL")[0]
        self.assertIn("127.0.0.1:11434", offered, offered)
        self.assertEqual(cfg.base_url, "http://127.0.0.1:11434")

    def test_staying_keeps_the_url_you_had(self):
        cfg = fresh()
        cfg.provider = "ollama"
        cfg.base_url = "https://ollama.example.internal"
        options = sorted(config.PROVIDERS) + ["shared"]
        same = options.index("ollama") + 1
        with Quiet(), Answers([str(same), "", "y", "k", ""]):
            cli.setup(cfg)
        self.assertEqual(cfg.base_url, "https://ollama.example.internal")

    def test_a_typed_url_wins(self):
        cfg = fresh()
        with Quiet(), Answers(["ollama", "http://box.local:9000", "n", ""]):
            cli.setup(cfg)
        self.assertEqual(cfg.base_url, "http://box.local:9000")


class KeyQuestionTest(unittest.TestCase):
    def test_it_asks_whether_a_key_is_needed_at_all(self):
        """Being told to produce a credential that does not exist, on every
        start, with no way to say "there isn't one", was a real complaint."""
        cfg = fresh()
        with Quiet(), Answers(["ollama-local", "", "n", ""]) as typed:
            cli.setup(cfg)
        self.assertTrue(typed.asked("need an API key"))

    def test_saying_no_records_that_and_asks_for_nothing(self):
        cfg = fresh()
        with Quiet(), Answers(["ollama-local", "", "n", ""]) as typed:
            cli.setup(cfg)
        self.assertEqual(cfg.api_key, "")
        self.assertIs(cfg.get("api_key_required"), False)
        self.assertFalse(typed.asked("api key"))

    def test_saying_yes_asks_for_one(self):
        cfg = fresh()
        with Quiet(), Answers(["openai", "", "y", "sk-abc", ""]) as typed:
            cli.setup(cfg)
        self.assertTrue(typed.asked("api key"))
        self.assertEqual(cfg.api_key, "sk-abc")
        self.assertIs(cfg.get("api_key_required"), True)

    def test_a_local_endpoint_defaults_to_no(self):
        cfg = fresh()
        with Quiet(), Answers(["ollama-local", "", "", ""]) as typed:
            cli.setup(cfg)
        question = typed.asked("need an API key")[0]
        self.assertIn("[y/N]", question,
                      "a localhost endpoint should not default to needing a key")

    def test_a_hosted_endpoint_defaults_to_yes(self):
        cfg = fresh()
        with Quiet(), Answers(["openai", "", "", "sk-x", ""]) as typed:
            cli.setup(cfg)
        question = typed.asked("need an API key")[0]
        self.assertIn("[Y/n]", question)


class SwitchingProviderTest(unittest.TestCase):
    def test_the_old_key_and_model_are_not_carried_over(self):
        cfg = fresh()
        cfg.provider, cfg.model, cfg.api_key = "openai", "chatgpt-web", "sk-old-secret"
        with Quiet(), Answers(["groq", "", "y", "", ""]) as typed:
            cli.setup(cfg)
        self.assertEqual(cfg.model, config.PROVIDERS["groq"]["default_model"])
        self.assertEqual(cfg.api_key, "")
        self.assertFalse(typed.asked("sk-old"))

    def test_keeping_the_provider_keeps_them(self):
        cfg = fresh()
        cfg.provider, cfg.model, cfg.api_key = "openai", "my-model", "sk-old-secret"
        with Quiet(), Answers(["openai", "", "y", "", ""]):
            cli.setup(cfg)
        self.assertEqual((cfg.model, cfg.api_key), ("my-model", "sk-old-secret"))


class SharedProxyTest(unittest.TestCase):
    """The case the old flow could not do at all."""

    def test_it_takes_a_url_and_a_token(self):
        cfg = fresh()
        with Quiet(), Answers(["shared", "http://192.168.1.6:49251",
                               "TOKEN123", ""]):
            cli.setup(cfg)
        self.assertEqual(cfg.base_url, "http://192.168.1.6:49251")
        self.assertEqual(cfg.api_key, "TOKEN123")

    def test_a_bare_host_gets_a_scheme(self):
        cfg = fresh()
        with Quiet(), Answers(["shared", "192.168.1.6:49251", "T", ""]):
            cli.setup(cfg)
        self.assertTrue(cfg.base_url.startswith("http://"), cfg.base_url)

    def test_a_trailing_slash_is_dropped(self):
        cfg = fresh()
        with Quiet(), Answers(["shared", "http://host:9/", "T", ""]):
            cli.setup(cfg)
        self.assertEqual(cfg.base_url, "http://host:9")

    def test_no_url_is_refused(self):
        cfg = fresh()
        with Quiet(), Answers(["shared", ""]):
            self.assertEqual(cli.setup(cfg), 2)

    def test_a_proxy_without_a_token_is_allowed(self):
        """Someone may run `/proxy` for a trusted network with no token at
        all; the setup should not invent a requirement."""
        cfg = fresh()
        with Quiet(), Answers(["shared", "http://host:9", "", ""]):
            cli.setup(cfg)
        self.assertEqual(cfg.api_key, "")
        self.assertIs(cfg.get("api_key_required"), False)


class YesNoTest(unittest.TestCase):
    def test_enter_takes_the_stated_default(self):
        for default in (True, False):
            with Answers([""]):
                self.assertIs(cli._ask_yes_no("q", default), default)

    def test_the_bracket_shows_which_one_enter_picks(self):
        with Answers([""]) as typed:
            cli._ask_yes_no("q", True)
        self.assertIn("[Y/n]", typed.prompts[0])
        with Answers([""]) as typed:
            cli._ask_yes_no("q", False)
        self.assertIn("[y/N]", typed.prompts[0])

    def test_it_understands_a_few_ways_of_saying_yes(self):
        for word in ("y", "yes", "Y", "haan"):
            with Answers([word]):
                self.assertTrue(cli._ask_yes_no("q", False), word)

    def test_anything_else_is_no(self):
        for word in ("n", "no", "nope", "0"):
            with Answers([word]):
                self.assertFalse(cli._ask_yes_no("q", True), word)


class AnotherProviderForOneRunTest(unittest.TestCase):
    """`ajna --provider groq` on a machine set up for something else."""

    def load(self, overrides=None, env=(), **saved):
        import json
        import tempfile
        from unittest import mock

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "config.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(dict({"provider": "openai", "base_url": "http://localhost:8777", "api_key": "mine",
                            "model": "local-one"}, **saved), fh)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AJNA_") and not k.endswith("_API_KEY")}
        with mock.patch.object(config, "CONFIG_PATH", path), \
                mock.patch.dict(os.environ, dict(clean, **dict(env)), clear=True):
            return config.load(overrides)

    def test_nothing_of_the_saved_provider_is_carried_over(self):
        for overrides, env in (({"provider": "groq"}, {}), (None, {"AJNA_PROVIDER": "groq"})):
            cfg = self.load(overrides, dict(env, GROQ_API_KEY="g"), mcp_servers={"a": {}})
            self.assertEqual((cfg.base_url, cfg.api_key), ("https://api.groq.com/openai", "g"))
            self.assertEqual(cfg.model, config.PROVIDERS["groq"]["default_model"])
            self.assertEqual(cfg.small_model, cfg.model)
            self.assertEqual(cfg["mcp_servers"], {"a": {}})
        self.assertEqual(self.load({"provider": "groq"}).api_key, "")

    def test_what_is_given_for_this_run_still_counts(self):
        cfg = self.load({"provider": "groq", "base_url": "https://x.y/", "model": "m"}, {"AJNA_API_KEY": "e"})
        self.assertEqual((cfg.base_url, cfg.model, cfg.api_key), ("https://x.y", "m", "e"))

    def test_the_saved_provider_keeps_its_settings(self):
        for overrides in (None, {"provider": "openai"}):
            cfg = self.load(overrides)
            self.assertEqual((cfg.base_url, cfg.model, cfg.api_key), ("http://localhost:8777", "local-one", "mine"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
