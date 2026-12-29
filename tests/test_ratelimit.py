"""What a real Groq account showed: limits per minute, and refusals in the middle of a stream."""

import io
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, netinfo, provider         # noqa: E402

REFUSED = {"error": {"message": "attempted to call tool 'websearch' which was not in request.tools",
                     "type": "invalid_request_error", "code": "tool_use_failed",
                     "failed_generation": json.dumps({"name": "websearch", "arguments": {"query": "python"}})}}
OK = b'data: {"choices":[{"index":0,"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n'


def limit(wait):
    return urllib.error.HTTPError("https://x", 429, "slow", {"Retry-After": str(wait)}, io.BytesIO(b'{"error":{}}'))


class RateLimitTest(unittest.TestCase):
    def ask(self, *answers):
        cfg = config.Config(config.DEFAULTS)
        cfg.update(provider="groq", base_url="https://x", api_key="k", model="m")
        client, answers = provider.Client(cfg), list(answers)
        self.slept, self.told, self.sent = [], [], 0
        client.on_wait = self.told.append

        def send(*a, **k):
            self.sent += 1
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(answer)
        with mock.patch.object(netinfo, "open_url", send), mock.patch.object(provider.time, "sleep", self.slept.append):
            return list(client.stream([{"role": "user", "content": "q"}]))

    def test_it_waits_as_long_as_the_server_says_and_tells_you(self):
        self.assertEqual(self.ask(*[limit(33)] * 5 + [OK]), [("text", "hi")])
        self.assertEqual(self.slept, [33.5] * 5)
        self.assertEqual(self.told, [33.0] * 5)

    def test_it_does_not_wait_for_ever(self):
        with self.assertRaises(provider.ProviderError):
            self.ask(*[limit(50)] * 20)
        self.assertLess(self.sent, 9)

    def test_a_daily_limit_is_reported_at_once(self):
        with self.assertRaisesRegex(provider.ProviderError, "try again in"):
            self.ask(limit(7200))
        self.assertEqual(self.slept, [])

    def test_a_tool_refused_in_mid_stream_is_still_used(self):
        kind, calls = self.ask(b"event: error\ndata: " + json.dumps(REFUSED).encode() + b"\n\n")[0]
        self.assertEqual((kind, calls[0].name, calls[0].args), ("tool_calls", "websearch", {"query": "python"}))

    def test_a_count_sent_twice_is_counted_once(self):
        usage = b'data: {"choices":[],"usage":{"prompt_tokens":72,"completion_tokens":5}}\n\n'
        events = self.ask(usage + usage + b"data: [DONE]\n\n")
        self.assertEqual(events, [("usage", {"in": 72, "out": 5})])

    def test_other_errors_in_mid_stream_are_still_errors(self):
        with self.assertRaisesRegex(provider.ProviderError, "overloaded"):
            self.ask(b'data: {"error": {"message": "overloaded"}}\n\n')


if __name__ == "__main__":
    unittest.main()
