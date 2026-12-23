"""Tests for the JWT decoder and the HTTP client.

The HTTP tests run against a real server started on a loopback port, not
against mocks. A mocked client proves that the code calls the functions it
calls; the thing worth proving here is what a real server actually receives,
and in particular what it does *not* receive after a redirect.
"""

import base64
import hashlib
import hmac
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import curl, jwt                                      # noqa: E402


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_token(header, payload, secret=None):
    head = b64(json.dumps(header, separators=(",", ":")).encode())
    body = b64(json.dumps(payload, separators=(",", ":")).encode())
    if secret is None:
        return head + "." + body + "."
    signature = hmac.new(secret.encode(), (head + "." + body).encode(),
                         hashlib.sha256).digest()
    return head + "." + body + "." + b64(signature)


# --- jwt --------------------------------------------------------------------

class DecodeTest(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.token = make_token(
            {"alg": "HS256", "typ": "JWT"},
            {"sub": "u1", "exp": int(self.now + 3600)}, "shh")

    def test_it_reads_the_header_and_claims(self):
        header, payload, _sig, _input = jwt.decode(self.token)
        self.assertEqual(header["alg"], "HS256")
        self.assertEqual(payload["sub"], "u1")

    def test_a_bearer_prefix_is_tolerated(self):
        header, _p, _s, _i = jwt.decode("Bearer " + self.token)
        self.assertEqual(header["alg"], "HS256")

    def test_the_signing_input_is_the_original_text(self):
        """Verification is over the bytes that were signed.

        Re-serialising the decoded JSON changes key order and whitespace, and
        the signature is over the original, so a decoder that rebuilds it
        will report every valid token as invalid.
        """
        _h, _p, _sig, signing_input = jwt.decode(self.token)
        self.assertEqual(signing_input.decode(),
                         ".".join(self.token.split(".")[:2]))

    def test_too_few_segments_is_explained(self):
        with self.assertRaises(jwt.JwtError) as caught:
            jwt.decode("just-one-thing")
        self.assertIn("three", str(caught.exception))

    def test_two_segments_names_the_trailing_dot(self):
        with self.assertRaises(jwt.JwtError) as caught:
            jwt.decode("aGVhZGVy.cGF5bG9hZA")
        self.assertIn("trailing dot", str(caught.exception))

    def test_a_non_json_payload_is_reported_not_swallowed(self):
        bad = b64(b'{"alg":"HS256"}') + "." + b64(b"not json at all") + ".x"
        with self.assertRaises(jwt.JwtError) as caught:
            jwt.decode(bad)
        self.assertIn("payload", str(caught.exception))


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.token = make_token({"alg": "HS256"}, {"sub": "u1"}, "shh")

    def test_the_right_secret_verifies(self):
        verdict, _why = jwt.verify(self.token, "shh")
        self.assertEqual(verdict, "valid")

    def test_the_wrong_secret_does_not(self):
        verdict, _why = jwt.verify(self.token, "nope")
        self.assertEqual(verdict, "invalid")

    def test_no_secret_is_reported_as_unchecked_not_as_valid(self):
        """The dangerous default. Silence here reads as approval."""
        verdict, why = jwt.verify(self.token, None)
        self.assertEqual(verdict, "unsupported")
        self.assertIn("secret", why)

    def test_alg_none_is_called_out(self):
        token = make_token({"alg": "none"}, {"sub": "admin"})
        verdict, why = jwt.verify(token, None)
        self.assertEqual(verdict, "unsigned")
        self.assertIn("no signature", why)

    def test_rs256_says_it_cannot_check_rather_than_passing(self):
        token = make_token({"alg": "RS256"}, {"sub": "u1"}, "irrelevant")
        verdict, why = jwt.verify(token, "irrelevant")
        self.assertEqual(verdict, "unsupported")
        self.assertIn("not verified", why)

    def test_every_hmac_size_is_handled(self):
        for algorithm in ("HS256", "HS384", "HS512"):
            self.assertIn(algorithm, jwt.HMAC_ALGORITHMS)


class ExpiryTest(unittest.TestCase):
    def test_an_expired_token_is_named_expired(self):
        now = time.time()
        token = make_token({"alg": "HS256"},
                           {"exp": int(now - 86400 * 2)}, "shh")
        _h, _p, _s, notes = jwt.report(token, "shh", now)
        kinds = [kind for kind, _v, _n in notes]
        self.assertIn("expired", kinds)

    def test_a_live_token_is_not(self):
        now = time.time()
        token = make_token({"alg": "HS256"}, {"exp": int(now + 600)}, "shh")
        _h, _p, _s, notes = jwt.report(token, "shh", now)
        self.assertNotIn("expired", [kind for kind, _v, _n in notes])

    def test_a_not_yet_valid_token_is_flagged(self):
        now = time.time()
        token = make_token({"alg": "HS256"}, {"nbf": int(now + 3600)}, "shh")
        _h, _p, _s, notes = jwt.report(token, "shh", now)
        self.assertIn("not yet valid", [kind for kind, _v, _n in notes])

    def test_the_gap_is_put_in_words(self):
        self.assertIn("ago", jwt.humanise(-7200))
        self.assertIn("in ", jwt.humanise(7200))
        self.assertIn("day", jwt.humanise(-86400 * 3))

    def test_a_nonsense_timestamp_does_not_crash(self):
        text, delta = jwt.when("not-a-number")
        self.assertIsNone(delta)
        self.assertEqual(text, "not-a-number")

    def test_render_survives_a_broken_token(self):
        lines = jwt.render("rubbish", colour=False)
        self.assertTrue(any("three" in line for line in lines))


# --- http -------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    received = []

    def log_message(self, *args):
        pass

    def _respond(self):
        Handler.received.append((self.command, self.path, dict(self.headers)))
        if self.path.startswith("/away"):
            self.send_response(302)
            self.send_header("Location", self.server.elsewhere + "/landed")
            self.end_headers()
            return
        if self.path == "/local":
            self.send_response(302)
            self.send_header("Location", "/landed")
            self.end_headers()
            return
        if self.path == "/gone":
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"not here")
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(
            {"method": self.command, "bytes": len(body),
             "body": body.decode("utf-8", "replace")}).encode())

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _respond


def start_server():
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start_server()
        cls.other = start_server()
        cls.server.elsewhere = "http://127.0.0.1:%d" % cls.other.server_port
        cls.other.elsewhere = "http://127.0.0.1:%d" % cls.server.server_port
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.other.shutdown()
        cls.other.server_close()

    def setUp(self):
        Handler.received = []

    def test_a_get_comes_back(self):
        response = curl.request(self.base + "/thing")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()["method"], "GET")

    def test_an_error_status_is_returned_not_raised(self):
        """A 404 is an answer. Raising makes the caller work to read it."""
        response = curl.request(self.base + "/gone")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.text, "not here")

    def test_a_json_body_is_sent_with_its_type(self):
        body, headers, problem = curl.build_body(json_data={"a": 1})
        self.assertIsNone(problem)
        self.assertEqual(headers["Content-Type"], "application/json")
        response = curl.request(self.base + "/thing", "POST", headers, body)
        self.assertEqual(response.json()["bytes"], len(body))

    def test_a_form_body_is_urlencoded(self):
        body, headers, _p = curl.build_body(form={"a": "1", "b": "two words"})
        self.assertIn("x-www-form-urlencoded", headers["Content-Type"])
        self.assertIn(b"two+words", body)

    def test_a_stated_content_type_is_not_overridden(self):
        _b, headers, _p = curl.build_body(
            json_data={"a": 1}, headers={"Content-Type": "application/ld+json"})
        self.assertEqual(headers["Content-Type"], "application/ld+json")

    def test_a_raw_body_is_sent_exactly(self):
        body, headers, _p = curl.build_body(data="<xml/>")
        self.assertEqual(body, b"<xml/>")
        self.assertNotIn("Content-Type", headers)

    def test_bad_json_is_reported(self):
        _b, _h, problem = curl.build_body(json_data="{not json")
        self.assertIsNotNone(problem)
        self.assertIn("not JSON", problem)

    def test_a_same_host_redirect_keeps_the_credential(self):
        curl.request(self.base + "/local",
                     headers={"Authorization": "Bearer SECRET"})
        landed = [h for m, p, h in Handler.received if p == "/landed"]
        self.assertTrue(landed)
        self.assertIn("Authorization", landed[-1])

    def test_a_cross_host_redirect_drops_the_credential(self):
        """The reason this client exists.

        Send a token to one host, get a 302 to another, and most clients
        send the token again -- to whoever the redirect named. That is how a
        credential leaks to a host you never chose to trust.
        """
        response = curl.request(
            self.base + "/away",
            headers={"Authorization": "Bearer SECRET", "X-Api-Key": "k",
                     "Accept": "application/json"})
        self.assertEqual(response.status, 200)
        self.assertTrue(response.stripped, "nothing was reported as dropped")
        _host, dropped = response.stripped[0]
        self.assertIn("Authorization", dropped)
        self.assertIn("X-Api-Key", dropped)

    def test_an_ordinary_header_survives_the_hop(self):
        curl.request(self.base + "/away",
                     headers={"Accept": "application/json"})
        landed = [h for m, p, h in Handler.received if p == "/landed"]
        self.assertTrue(landed)
        self.assertEqual(landed[-1].get("Accept"), "application/json")

    def test_a_redirect_is_reported(self):
        response = curl.request(self.base + "/local")
        self.assertTrue(response.redirects)
        self.assertEqual(response.redirects[0][0], 302)

    def test_a_non_http_scheme_is_refused(self):
        with self.assertRaises(ValueError):
            curl.request("file:///etc/passwd")

    def test_a_malformed_url_is_refused(self):
        with self.assertRaises(ValueError):
            curl.request("http://")

    def test_headers_are_parsed_from_strings(self):
        headers, problem = curl.parse_headers(["Accept: application/json",
                                               "X-Thing:  spaced  "])
        self.assertIsNone(problem)
        self.assertEqual(headers["Accept"], "application/json")
        self.assertEqual(headers["X-Thing"], "spaced")

    def test_a_header_without_a_colon_is_explained(self):
        _h, problem = curl.parse_headers(["not-a-header"])
        self.assertIn("Name: value", problem)

    def test_the_rendering_names_the_dropped_header(self):
        response = curl.request(self.base + "/away",
                                headers={"Authorization": "Bearer SECRET"})
        text = "\n".join(curl.render(response, colour=False))
        self.assertIn("Authorization", text)
        self.assertIn("credential", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
