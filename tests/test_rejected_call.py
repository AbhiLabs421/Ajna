"""A server that refuses a call to an unknown tool must not end the turn.

Groq checks tool names server-side. When a model calls `open_file` and the
tool is `read`, it answers 400 tool_use_failed with the attempted call in
`failed_generation`. The repair layer can map that name, but only if it gets
to see the call -- so the provider hands it over instead of raising.
"""

import io
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, provider        # noqa: E402


def rejection(generation, code="tool_use_failed"):
    body = json.dumps({"error": {"message": "Tool call validation failed", "code": code,
                                 "type": "invalid_request_error",
                                 "failed_generation": generation}}).encode()
    return urllib.error.HTTPError("https://api.groq.com/openai/v1/chat/completions",
                                  400, "Bad Request", {}, io.BytesIO(body))


class RejectedCallTest(unittest.TestCase):
    def client(self):
        cfg = config.load({"provider": "groq", "base_url": "https://api.groq.com/openai",
                           "api_key": "test", "model": "m"})
        return provider.Client(cfg)

    def test_the_rejected_call_comes_back_as_a_tool_call(self):
        gen = json.dumps({"name": "open_file", "arguments": {"path": "app.py", "line_start": 3}})
        with mock.patch("ajna.netinfo.open_url", side_effect=rejection(gen)):
            events = list(self.client().stream([{"role": "user", "content": "hi"}], tools=[]))
        self.assertEqual(events[0][0], "tool_calls")
        call = events[0][1][0]
        self.assertEqual(call.name, "open_file")
        self.assertEqual(call.args, {"path": "app.py", "line_start": 3})

    def test_several_calls(self):
        gen = json.dumps([{"name": "a", "arguments": {}}, {"name": "b", "arguments": "{}"}])
        calls = provider._rejected_tool_call(json.dumps(
            {"error": {"code": "tool_use_failed", "failed_generation": gen}}))
        self.assertEqual([c.name for c in calls], ["a", "b"])

    def test_tagged_calls_from_qwen(self):
        gen = ('<tool_call>\n<function=sheet>\n< parameter name="path">sales.xlsx\n</parameter>\n'
               '<parameter name="range">A1:C3</parameter>\n<parameter name="formulas">true</parameter>\n'
               '</function>\n</tool_call>')
        calls = provider._rejected_tool_call(json.dumps(
            {"error": {"code": "tool_use_failed", "failed_generation": gen}}))
        self.assertEqual(calls[0].name, "sheet")
        self.assertEqual(calls[0].args, {"path": "sales.xlsx", "range": "A1:C3", "formulas": True})

    def test_an_unreadable_rejection_is_retried_once_more(self):
        ok = mock.MagicMock()
        ok.__iter__.return_value = iter([b'data: {"choices":[{"delta":{"content":"done"}}]}\n',
                                         b"data: [DONE]\n"])
        with mock.patch("ajna.netinfo.open_url",
                        side_effect=[rejection("garbage that is no call"), ok]) as opened:
            events = list(self.client().stream([{"role": "user", "content": "hi"}], tools=[]))
        self.assertEqual(opened.call_count, 2)
        self.assertIn(("text", "done"), events)

    def test_other_errors_still_raise(self):
        with mock.patch("ajna.netinfo.open_url",
                        side_effect=[rejection("not json at all")] * 3):
            with self.assertRaises(provider.ProviderError):
                list(self.client().stream([{"role": "user", "content": "hi"}], tools=[]))
        self.assertIsNone(provider._rejected_tool_call('{"error": {"code": "rate_limited"}}'))
        self.assertIsNone(provider._rejected_tool_call("<html>"))

    def test_a_long_rate_limit_fails_fast_with_the_wait(self):
        body = json.dumps({"error": {"message": "Rate limit reached ... Please try again "
                                                "in 10m54.48s.", "code": "rate_limit_exceeded"}})
        err = urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(body.encode()))
        client = self.client()
        with mock.patch("ajna.netinfo.open_url", side_effect=err) as opened, \
                mock.patch("time.sleep") as slept:
            with self.assertRaises(provider.ProviderError) as cm:
                list(client.stream([{"role": "user", "content": "hi"}], tools=[]))
        self.assertEqual(opened.call_count, 1, "no point retrying a 10-minute wait")
        slept.assert_not_called()
        self.assertIn("11 min", str(cm.exception))
        self.assertTrue(client.last_error.startswith("rate limited"))

    def test_output_parse_failed_is_retried(self):
        ok = mock.MagicMock()
        ok.__iter__.return_value = iter([b'data: {"choices":[{"delta":{"content":"hi"}}]}\n',
                                         b"data: [DONE]\n"])
        with mock.patch("ajna.netinfo.open_url",
                        side_effect=[rejection("x", code="output_parse_failed"), ok]) as opened:
            events = list(self.client().stream([{"role": "user", "content": "hi"}], tools=[]))
        self.assertEqual(opened.call_count, 2)
        self.assertIn(("text", "hi"), events)


if __name__ == "__main__":
    unittest.main()
