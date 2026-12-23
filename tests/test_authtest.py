"""Tests for attacking a login endpoint.

Two servers, both written on purpose: one with every flaw the checks look
for, one written the way it should be. A security tool is judged on both
numbers, and the second is the harder one -- a scanner that reports something
about every target is a scanner people switch off, and a switched-off scanner
finds nothing at all.

Measured here: 10 of 10 on the broken login, and on the hardened one a single
finding that is true (Python's own HTTP server does name itself in a header).
"""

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

from ajna import authtest                                       # noqa: E402


def reply(handler, code, payload, extra=None):
    raw = json.dumps(payload).encode()
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    for key, value in (extra or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(raw)


def read_body(handler):
    length = int(handler.headers.get("Content-Length") or 0)
    try:
        return json.loads(handler.rfile.read(length) or b"{}")
    except ValueError:
        return {}


class Broken(BaseHTTPRequestHandler):
    """Every flaw the checks look for, deliberately."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = read_body(self)
        user, password = body.get("username"), body.get("password")
        letin = {"Set-Cookie": "session=abc123", "Server": "VulnServer/1.2",
                 "X-Powered-By": "Express"}

        if isinstance(user, str) and "'" in user:
            if "OR" in user.upper() or "--" in user:
                return reply(self, 200, {"success": True}, letin)
            return reply(self, 500,
                         {"error": "You have an error in your SQL syntax"},
                         {"Server": "VulnServer/1.2"})
        if not isinstance(password, str) or password == "":
            return reply(self, 200, {"success": True}, letin)
        if (user, password) == ("admin", "admin"):
            return reply(self, 200, {"success": True}, letin)
        if user in ("admin", "administrator", "root"):
            return reply(self, 401, {"error": "invalid password for account"},
                         {"Server": "VulnServer/1.2"})
        return reply(self, 404, {"error": "no such user"},
                     {"Server": "VulnServer/1.2"})


class Sound(BaseHTTPRequestHandler):
    """A login written the way it should be."""

    users = {"alice": hashlib.sha256(b"correct horse battery").hexdigest()}
    attempts = {}

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = read_body(self)
        user, password = body.get("username"), body.get("password")
        headers = {"X-Content-Type-Options": "nosniff",
                   "X-Frame-Options": "DENY",
                   "Content-Security-Policy": "default-src 'self'"}

        who = self.client_address[0]
        now = time.time()
        recent = [t for t in Sound.attempts.get(who, []) if now - t < 60]
        recent.append(now)
        Sound.attempts[who] = recent
        if len(recent) > 5:
            return reply(self, 429, {"error": "too many attempts"}, headers)

        # Types checked first, and the same answer either way.
        if not isinstance(user, str) or not isinstance(password, str) \
                or not password:
            return reply(self, 401, {"error": "invalid credentials"}, headers)
        stored = Sound.users.get(user)
        expected = stored or hashlib.sha256(b"decoy").hexdigest()
        ok = hmac.compare_digest(
            hashlib.sha256(password.encode()).hexdigest(), expected)
        if ok and stored:
            headers["Set-Cookie"] = "session=x; HttpOnly"
            return reply(self, 200, {"success": True}, headers)
        return reply(self, 401, {"error": "invalid credentials"}, headers)


def serve(handler):
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:%d/api/login" % server.server_port


class RecallTest(unittest.TestCase):
    """Does it find the flaws that are there?"""

    @classmethod
    def setUpClass(cls):
        cls.server, cls.url = serve(Broken)
        cls.findings, cls.base = authtest.run(authtest.Target(cls.url))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def kinds(self):
        return {f.kind for f in self.findings}

    def test_it_finds_the_injection(self):
        self.assertIn("sql-injection", self.kinds())

    def test_it_finds_the_type_confusion(self):
        self.assertIn("type-confusion", self.kinds())

    def test_it_finds_the_empty_password(self):
        self.assertIn("empty-password", self.kinds())

    def test_it_finds_the_missing_field(self):
        """A field left out travels a different code path from an empty one."""
        self.assertIn("missing-password-field", self.kinds())

    def test_it_finds_the_default_credentials(self):
        self.assertIn("default-credentials", self.kinds())

    def test_it_finds_the_missing_rate_limit(self):
        self.assertIn("no-rate-limit", self.kinds())

    def test_it_finds_the_enumeration(self):
        self.assertIn("user-enumeration", self.kinds())

    def test_it_finds_the_error_leak(self):
        self.assertIn("error-leakage", self.kinds())

    def test_it_finds_the_version_banner(self):
        self.assertIn("version-disclosure", self.kinds())

    def test_the_serious_ones_are_marked_serious(self):
        for finding in self.findings:
            if finding.kind in ("sql-injection", "type-confusion",
                                "empty-password", "default-credentials"):
                self.assertEqual(finding.severity, "high", finding.kind)

    def test_high_findings_come_first(self):
        order = [f.severity for f in self.findings]
        self.assertEqual(order, sorted(order,
                                       key=lambda s: {"high": 0, "medium": 1,
                                                      "low": 2}[s]))

    def test_every_finding_carries_its_request(self):
        """A finding you cannot reproduce is one somebody will argue with."""
        for finding in self.findings:
            if finding.attempt is None:
                self.assertEqual(finding.kind, "no-rate-limit")
                continue
            curl = finding.attempt.as_curl()
            self.assertTrue(curl.startswith("curl "), curl[:40])
            self.assertIn(self.url, curl)


class PrecisionTest(unittest.TestCase):
    """Does it stay quiet when there is nothing to find?"""

    @classmethod
    def setUpClass(cls):
        Sound.attempts = {}
        cls.server, cls.url = serve(Sound)
        cls.findings, cls.base = authtest.run(authtest.Target(cls.url))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_nothing_serious_is_reported(self):
        serious = [f for f in self.findings if f.severity == "high"]
        self.assertEqual(serious, [],
                         "a correct login was reported as breakable: %s"
                         % [f.kind for f in serious])

    def test_no_way_in_is_claimed(self):
        for kind in ("sql-injection", "type-confusion", "empty-password",
                     "default-credentials", "missing-password-field"):
            self.assertNotIn(kind, {f.kind for f in self.findings}, kind)

    def test_the_rate_limit_is_noticed(self):
        self.assertNotIn("no-rate-limit", {f.kind for f in self.findings})

    def test_the_headers_are_noticed(self):
        self.assertNotIn("missing-headers", {f.kind for f in self.findings})

    def test_it_is_quiet_overall(self):
        """One low-severity note about Python's own Server header is honest.

        More than a couple would mean the checks are describing the world
        rather than this server.
        """
        self.assertLessEqual(len(self.findings), 2,
                             [f.kind for f in self.findings])


class SignalTest(unittest.TestCase):
    """What counts as "got in", which every check depends on."""

    def attempt(self, status=200, text="", headers=None):
        a = authtest.Attempt("POST", "http://x/login", {})
        a.status = status
        a.text = text
        a.headers = headers or {}
        return a

    def test_a_session_cookie_counts(self):
        self.assertTrue(self.attempt(
            200, "{}", {"set-cookie": "session=abc"}).looks_authenticated)

    def test_a_token_in_the_body_counts(self):
        self.assertTrue(self.attempt(
            200, '{"access_token": "x"}').looks_authenticated)

    def test_a_plain_200_does_not(self):
        """Most login forms answer 200 whatever you send them."""
        self.assertFalse(self.attempt(200, "welcome").looks_authenticated)

    def test_a_failure_word_overrides_everything(self):
        self.assertFalse(self.attempt(
            200, '{"error": "invalid credentials", "token": null}',
            {"set-cookie": "session=abc"}).looks_authenticated)

    def test_a_redirect_back_to_login_does_not_count(self):
        self.assertFalse(self.attempt(
            302, "", {"location": "/login?failed=1"}).looks_authenticated)

    def test_a_redirect_away_does(self):
        self.assertTrue(self.attempt(
            302, "", {"location": "/dashboard"}).looks_authenticated)

    def test_an_unreachable_host_is_not_a_way_in(self):
        a = self.attempt(0, "")
        a.error = "URLError"
        self.assertFalse(a.looks_authenticated)


class TargetTest(unittest.TestCase):
    def test_field_names_can_be_changed(self):
        target = authtest.Target("http://x/login", user_field="email",
                                 pass_field="pwd")
        body = target.payload("a@b.c", "secret")
        self.assertEqual(body, {"email": "a@b.c", "pwd": "secret"})

    def test_extra_fields_travel(self):
        target = authtest.Target("http://x/login", extra={"tenant": "acme"})
        self.assertEqual(target.payload("u", "p")["tenant"], "acme")

    def test_an_unreachable_target_says_so_once(self):
        findings, _base = authtest.run(
            authtest.Target("http://127.0.0.1:9/nothing"))
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].kind, "unreachable")

    def test_the_curl_line_survives_quotes(self):
        attempt = authtest.Attempt("POST", "http://x/login",
                                   {"username": "' OR '1'='1"})
        self.assertIn("curl", attempt.as_curl())
        self.assertNotIn("\n", attempt.as_curl())


class ReportTest(unittest.TestCase):
    def test_an_empty_report_does_not_claim_safety(self):
        """"Nothing got through" is not "this is secure"."""
        lines = "\n".join(authtest.render([], authtest.Target("http://x/l"),
                                          None, colour=False))
        self.assertIn("nothing got through", lines)
        self.assertIn("not a certificate", lines)

    def test_a_high_finding_says_what_to_do_first(self):
        finding = authtest.Finding("x", "high", "in", "proof", None)
        lines = "\n".join(authtest.render([finding],
                                          authtest.Target("http://x/l"),
                                          None, colour=False))
        self.assertIn("way in", lines)


if __name__ == "__main__":
    unittest.main(verbosity=2)
