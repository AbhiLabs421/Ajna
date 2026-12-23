"""Tests for when an API key is and is not required.

Asking for a credential that does not exist, on every start, with no way to
say so, was a bug for anyone running a local model.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config      # noqa: E402


def cfg_with(**over):
    cfg = config.load()
    cfg.update(over)
    return cfg


class NeedsKeyTest(unittest.TestCase):
    def test_a_key_that_exists_settles_it(self):
        self.assertFalse(config.needs_key(cfg_with(
            provider="openai", base_url="https://api.openai.com", api_key="sk-x")))

    def test_ollama_local_never_asks(self):
        self.assertFalse(config.needs_key(cfg_with(
            provider="ollama-local", base_url="http://127.0.0.1:11434", api_key="")))

    def test_localhost_never_asks(self):
        for url in ("http://localhost:1234", "http://127.0.0.1:8000",
                    "http://0.0.0.0:11434", "http://host.docker.internal:1234"):
            self.assertFalse(config.needs_key(cfg_with(
                provider="openai", base_url=url, api_key="")), url)

    def test_a_lan_address_never_asks(self):
        for url in ("http://192.168.1.50:8000", "http://10.0.0.7:8080",
                    "http://172.16.4.2:9000"):
            self.assertFalse(config.needs_key(cfg_with(
                provider="openai", base_url=url, api_key="")), url)

    def test_a_dot_local_hostname_never_asks(self):
        self.assertFalse(config.needs_key(cfg_with(
            provider="openai", base_url="http://gpu-box.local:8000", api_key="")))

    def test_a_base_url_the_user_supplied_is_presumed_theirs(self):
        self.assertFalse(config.needs_key(cfg_with(
            provider="openai", base_url="https://llm.mycompany.internal",
            api_key="")))

    def test_an_explicit_no_settles_it(self):
        self.assertFalse(config.needs_key(cfg_with(
            provider="openai", base_url="https://api.openai.com",
            api_key="", api_key_required=False)))

    def test_a_real_hosted_endpoint_still_asks(self):
        for provider, url in (("openai", "https://api.openai.com"),
                              ("anthropic", "https://api.anthropic.com"),
                              ("ollama", "https://ollama.com")):
            self.assertTrue(config.needs_key(cfg_with(
                provider=provider, base_url=url, api_key="")), provider)

    def test_a_public_address_that_is_not_private_still_asks(self):
        self.assertTrue(config.needs_key(cfg_with(
            provider="ollama", base_url="https://ollama.com", api_key="")))

    def test_the_private_range_check_is_not_fooled_by_lookalikes(self):
        self.assertFalse(config._is_private("172.32.0.1"))   # outside 16-31
        self.assertFalse(config._is_private("11.0.0.1"))
        self.assertFalse(config._is_private("192.169.0.1"))
        self.assertTrue(config._is_private("172.20.0.1"))
        self.assertTrue(config._is_private("10.1.2.3"))
        self.assertTrue(config._is_private("192.168.0.1"))

    def test_the_flag_is_parsed(self):
        from ajna import cli
        self.assertTrue(cli.parse_args(["--no-key"])["no_key"])
        self.assertFalse(cli.parse_args([])["no_key"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
