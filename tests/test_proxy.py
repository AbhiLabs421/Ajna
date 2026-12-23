"""Tests for lending model access without lending the key.

The refusals are the feature. A forwarder sitting on a network is an
attractive thing to find, and the two ways it goes wrong are both silent:

  it becomes an open relay, forwarding wherever the request names;

  it passes the caller's headers upstream, so whoever holds the token can
  shape a request the operator never intended.

Neither is visible from the outside until it is being used against you, so
they are checked here rather than reasoned about.
"""

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, proxy                                  # noqa: E402


class Upstream(BaseHTTPRequestHandler):
    """Stands in for the model endpoint, and records what reached it."""

    seen = []

    def log_message(self, *args):
        pass

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        Upstream.seen.append((self.command, self.path, dict(self.headers),
                              body.decode("utf-8", "replace")))
        payload = json.dumps({"message": {"content": "upstream reached"},
                              "done": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _answer


class ProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = HTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        cls.upstream_url = "http://127.0.0.1:%d" % cls.upstream.server_port

        cfg = config.load()
        cfg["base_url"] = cls.upstream_url
        cfg["api_key"] = "THE-REAL-KEY-DO-NOT-LEAK"
        cfg["provider"] = "ollama"
        cls.server, cls.proxy, cls.url = proxy.start(cfg, port=0)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.upstream.shutdown()
        cls.upstream.server_close()

    def setUp(self):
        Upstream.seen = []

    def call(self, path, token=None, body=None, headers=None):
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode() if body is not None else None,
            method="POST" if body is not None else "GET")
        if token is not None:
            request.add_header("Authorization", "Bearer " + token)
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    # -- the token -----------------------------------------------------

    def test_the_token_gets_through(self):
        status, _body = self.call("/api/chat", self.proxy.token,
                                  {"model": "m", "messages": []})
        self.assertEqual(status, 200)
        self.assertEqual(len(Upstream.seen), 1)

    def test_no_token_does_not(self):
        status, _body = self.call("/api/chat", None, {"model": "m"})
        self.assertEqual(status, 404)
        self.assertEqual(Upstream.seen, [])

    def test_a_wrong_token_does_not(self):
        status, _body = self.call("/api/chat", "not-the-token", {"model": "m"})
        self.assertEqual(status, 404)
        self.assertEqual(Upstream.seen, [])

    def test_the_token_is_not_the_key(self):
        """The whole point. A token that equalled the key would lend the key."""
        self.assertNotEqual(self.proxy.token, self.proxy.key)
        self.assertNotIn(self.proxy.key, self.proxy.token)

    # -- what reaches upstream ------------------------------------------

    def test_the_real_key_is_added_here(self):
        self.call("/api/chat", self.proxy.token, {"model": "m"})
        _method, _path, headers, _body = Upstream.seen[0]
        self.assertEqual(headers.get("Authorization"),
                         "Bearer THE-REAL-KEY-DO-NOT-LEAK")

    def test_the_caller_token_never_reaches_upstream(self):
        self.call("/api/chat", self.proxy.token, {"model": "m"})
        _method, _path, headers, _body = Upstream.seen[0]
        self.assertNotIn(self.proxy.token, json.dumps(dict(headers)))

    def test_headers_the_caller_sets_do_not_travel(self):
        """A relay that forwards caller headers lets the caller reshape the
        request the operator is paying for."""
        self.call("/api/chat", self.proxy.token, {"model": "m"},
                  headers={"X-Sneaky": "value", "X-Api-Key": "theirs"})
        _method, _path, headers, _body = Upstream.seen[0]
        self.assertNotIn("X-Sneaky", headers)
        self.assertNotIn("theirs", json.dumps(dict(headers)))

    def test_the_body_is_passed_through_unchanged(self):
        sent = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
        self.call("/api/chat", self.proxy.token, sent)
        _method, _path, _headers, body = Upstream.seen[0]
        self.assertEqual(json.loads(body), sent)

    # -- what it refuses to forward -------------------------------------

    def test_it_is_not_an_open_relay(self):
        """Only model endpoints. Anything else is refused, not explored."""
        for path in ("/admin", "/", "/api/chat/../../secret", "/v1/anything"):
            status, _body = self.call(path, self.proxy.token, {"model": "m"})
            self.assertEqual(status, 404, path)
        self.assertEqual(Upstream.seen, [])

    def test_the_allowed_paths_are_model_endpoints_only(self):
        for path in proxy.ALLOWED_PATHS:
            self.assertTrue(path.startswith(("/api/", "/v1/")), path)

    def test_an_enormous_body_never_reaches_upstream(self):
        """Refused on the length header, before the body is read.

        The property worth asserting is that nothing was forwarded. What the
        *client* sees is a networking detail and not always a tidy 413:
        answering before draining an 8 MB upload means the caller is still
        sending when the socket closes, and Windows reports that as an abort.
        Reading the whole thing first just to reply politely is the opposite
        of the point.
        """
        request = urllib.request.Request(
            self.url + "/api/chat", data=b"x" * (proxy.MAX_BODY + 10),
            method="POST")
        request.add_header("Authorization", "Bearer " + self.proxy.token)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                self.fail("an oversized body was accepted (%d)"
                          % response.status)
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 413)
        except (ConnectionError, OSError):
            pass                    # refused mid-upload, which is the point
        self.assertEqual(Upstream.seen, [],
                         "an oversized body was forwarded upstream")

    # -- counting -------------------------------------------------------

    def test_the_first_request_is_announced_separately(self):
        """An operator watching a silent proxy cannot tell "nobody has
        connected yet" from "it is broken", and those need opposite actions.

        This exists because of a real confusion: a colleague appeared to be
        using the proxy while the counter sat at zero — the requests were
        never reaching it at all, and nothing on screen said so.
        """
        seen = []
        fresh = proxy.Proxy("http://x", "k",
                            on_note=lambda kind, detail: seen.append(kind))
        fresh.note("first", "/api/chat")
        fresh.note("request", "/api/chat")
        self.assertEqual(seen, ["first", "request"])
        self.assertEqual(fresh.requests, 2,
                         "the first request was not counted")

    def test_it_counts_what_it_forwards(self):
        before = self.proxy.requests
        self.call("/api/chat", self.proxy.token, {"model": "m"})
        self.assertEqual(self.proxy.requests, before + 1)

    def test_it_counts_what_it_refuses(self):
        before = self.proxy.refused
        self.call("/api/chat", "wrong", {"model": "m"})
        self.assertEqual(self.proxy.refused, before + 1)


class HeaderShapeTest(unittest.TestCase):
    """Each provider wants its credential in a different place."""

    def test_ollama_uses_a_bearer_token(self):
        p = proxy.Proxy("http://x", "KEY", kind="ollama")
        self.assertEqual(p.headers_for()["Authorization"], "Bearer KEY")

    def test_anthropic_uses_its_own_header(self):
        p = proxy.Proxy("http://x", "KEY", kind="anthropic")
        headers = p.headers_for()
        self.assertEqual(headers["x-api-key"], "KEY")
        self.assertIn("anthropic-version", headers)
        self.assertNotIn("Authorization", headers)

    def test_no_key_means_no_credential_header(self):
        p = proxy.Proxy("http://x", "", kind="ollama")
        self.assertNotIn("Authorization", p.headers_for())

    def test_a_trailing_slash_does_not_double_up(self):
        p = proxy.Proxy("http://x/", "k")
        self.assertEqual(p.base, "http://x")


if __name__ == "__main__":
    unittest.main(verbosity=2)
