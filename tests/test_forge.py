"""Tests for asking whether a server verifies its tokens or merely decodes them.

Two APIs, both written on purpose: one that decodes the token and believes
whatever it finds, one that verifies the signature, pins the algorithm,
enforces the expiry and looks authority up from its own store.

Measured: 5 findings against the first, 0 against the second. The second
number is the one that decides whether anyone keeps using the tool.

The forgeries here are the ordinary ones from the JWT specification's own
warnings. None of them is clever; all of them still work somewhere.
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

from ajna import forge                                          # noqa: E402

WEAK = b"secret"
STRONG = b"a-long-random-secret-nobody-will-guess-9f3a2b1c"


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make(payload, key=WEAK, alg="HS256"):
    head = b64(json.dumps({"alg": alg, "typ": "JWT"},
                          separators=(",", ":")).encode())
    body = b64(json.dumps(payload, separators=(",", ":")).encode())
    if alg == "none":
        return head + "." + body + "."
    signature = hmac.new(key, (head + "." + body).encode(), hashlib.sha256)
    return head + "." + body + "." + b64(signature.digest())


def claims(extra=None):
    payload = {"sub": "u1", "username": "kiran.waje",
               "roleProfile": "Viewer", "permissions": "4,1,50",
               "exp": int(time.time()) + 3600}
    payload.update(extra or {})
    return payload


def respond(handler, code, payload):
    raw = json.dumps(payload).encode()
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


class Trusting(BaseHTTPRequestHandler):
    """Decodes the token and believes it. The common mistake."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        token = auth[7:] if auth.lower().startswith("bearer ") else auth
        try:
            part = token.split(".")[1]
            body = json.loads(base64.urlsafe_b64decode(
                part + "=" * (-len(part) % 4)))
        except Exception:                                       # noqa: BLE001
            return respond(self, 401, {"error": "no"})
        respond(self, 200, {"you": body.get("username"),
                            "role": body.get("roleProfile")})


class Careful(BaseHTTPRequestHandler):
    """Verifies, pins the algorithm, checks exp, looks up authority itself."""

    roles = {"u1": "Viewer"}

    def log_message(self, *args):
        pass

    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        token = auth[7:] if auth.lower().startswith("bearer ") else auth
        try:
            head, body, signature = token.split(".")
            header = json.loads(base64.urlsafe_b64decode(
                head + "=" * (-len(head) % 4)))
            if header.get("alg") != "HS256":
                return respond(self, 401, {"error": "no"})
            want = hmac.new(STRONG, (head + "." + body).encode(),
                            hashlib.sha256).digest()
            got = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
            if not hmac.compare_digest(want, got):
                return respond(self, 401, {"error": "no"})
            payload = json.loads(base64.urlsafe_b64decode(
                body + "=" * (-len(body) % 4)))
            if float(payload.get("exp", 0)) < time.time():
                return respond(self, 401, {"error": "expired"})
        except Exception:                                       # noqa: BLE001
            return respond(self, 401, {"error": "no"})
        respond(self, 200, {"you": payload["sub"],
                            "role": Careful.roles.get(payload["sub"], "none")})


def serve(handler):
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:%d/api/v1/me" % server.server_port


class ReadingTest(unittest.TestCase):
    """What can be learned before a single request is sent."""

    def test_it_splits_a_token(self):
        header, payload, _sig, _h, _b = forge.split(make(claims()))
        self.assertEqual(header["alg"], "HS256")
        self.assertEqual(payload["username"], "kiran.waje")

    def test_a_bearer_prefix_is_tolerated(self):
        header, _p, _s, _h, _b = forge.split("Bearer " + make(claims()))
        self.assertEqual(header["alg"], "HS256")

    def test_rubbish_is_refused(self):
        for bad in ("", "one", "a.b", "a.b.c.d"):
            with self.assertRaises(ValueError, msg=bad):
                forge.split(bad)

    def test_authority_claims_are_recognised(self):
        found = forge.authority_in(claims())
        self.assertEqual(set(found), {"roleProfile", "permissions"})

    def test_identity_alone_is_not_authority(self):
        self.assertEqual(forge.authority_in({"sub": "u1", "exp": 1}), {})

    def test_a_weak_secret_falls_offline(self):
        """No request, no rate limit, no log entry anywhere."""
        self.assertEqual(forge.crack(make(claims(), WEAK)), "secret")

    def test_a_strong_secret_does_not(self):
        self.assertIsNone(forge.crack(make(claims(), STRONG)))

    def test_inspect_flags_a_token_that_carries_authority(self):
        _h, _p, _len, notes = forge.inspect(make(claims()))
        self.assertTrue(any(level == "high" and "authority" in note
                            for level, note in notes), notes)

    def test_inspect_flags_a_token_with_no_expiry(self):
        payload = claims()
        del payload["exp"]
        _h, _p, _len, notes = forge.inspect(make(payload))
        self.assertTrue(any("never expires" in note for _l, note in notes))

    def test_inspect_flags_a_secret_in_the_payload(self):
        """A JWT is signed, not encrypted. Anyone holding it can read it."""
        _h, _p, _len, notes = forge.inspect(
            make(claims({"password": "hunter2"})))
        self.assertTrue(any(level == "high" and "signed, not encrypted" in note
                            for level, note in notes), notes)

    def test_inspect_flags_alg_none(self):
        _h, _p, _len, notes = forge.inspect(make(claims(), alg="none"))
        self.assertTrue(any(level == "high" and "unsigned" in note
                            for level, note in notes), notes)


class ForgeryTest(unittest.TestCase):
    """Against an API that decodes but never verifies."""

    @classmethod
    def setUpClass(cls):
        cls.server, cls.url = serve(Trusting)
        cls.findings, cls.real = forge.run(cls.url, make(claims(), WEAK))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def kinds(self):
        return {f.kind for f in self.findings}

    def test_the_real_token_worked_first(self):
        """Without this every other result would be meaningless."""
        self.assertTrue(self.real.accepted)

    def test_alg_none_is_caught(self):
        self.assertIn("alg-none", self.kinds())

    def test_an_unverified_signature_is_caught(self):
        self.assertIn("signature-not-verified", self.kinds())

    def test_privilege_escalation_is_caught(self):
        self.assertIn("privilege-escalation", self.kinds())

    def test_an_ignored_expiry_is_caught(self):
        self.assertIn("expiry-ignored", self.kinds())

    def test_the_weak_secret_is_caught(self):
        self.assertIn("weak-secret", self.kinds())

    def test_the_serious_ones_are_marked_serious(self):
        for finding in self.findings:
            if finding.kind in ("alg-none", "signature-not-verified",
                                "privilege-escalation", "weak-secret"):
                self.assertEqual(finding.severity, "high", finding.kind)

    def test_each_finding_can_be_reproduced(self):
        for finding in self.findings:
            if finding.probe is None:
                continue
            self.assertIn("curl", finding.probe.as_curl())
            self.assertIn(self.url, finding.probe.as_curl())


class RestraintTest(unittest.TestCase):
    """Against an API that does it properly."""

    @classmethod
    def setUpClass(cls):
        cls.server, cls.url = serve(Careful)
        cls.findings, cls.real = forge.run(cls.url, make(claims(), STRONG))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_the_real_token_still_worked(self):
        self.assertTrue(self.real.accepted)

    def test_nothing_got_through(self):
        self.assertEqual(self.findings, [],
                         "a correct implementation was reported as broken: %s"
                         % [f.kind for f in self.findings])


class BaselineTest(unittest.TestCase):
    """The check that stops every other result being noise."""

    def test_a_refused_real_token_stops_everything(self):
        """A forged token refused proves nothing if the real one is too.

        Without this the tool reports a clean bill of health for any endpoint
        that is simply unreachable, which is the most dangerous wrong answer
        it could give.
        """
        server, url = serve(Careful)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        findings, real = forge.run(url, make(claims(), WEAK))
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].kind, "baseline-failed")
        self.assertFalse(real.accepted)

    def test_an_unreachable_host_says_so(self):
        findings, _real = forge.run("http://127.0.0.1:9/nope",
                                    make(claims()))
        self.assertEqual(findings[0].kind, "baseline-failed")


class RaiseTest(unittest.TestCase):
    """What "more authority" means depends on the claim's shape."""

    def test_a_flag_becomes_true(self):
        self.assertIs(forge._raise("isAdmin", False), True)

    def test_a_list_gains_admin(self):
        self.assertIn("admin", forge._raise("roles", ["viewer"]))

    def test_a_number_goes_up(self):
        self.assertGreater(forge._raise("level", 1), 1)

    def test_a_role_string_becomes_an_admin_one(self):
        self.assertIn("Admin", forge._raise("roleProfile", "Viewer"))

    def test_a_permission_string_keeps_its_separator(self):
        """`"4,1,50"` is a list that lost its brackets; the comma matters."""
        self.assertEqual(forge._raise("permissions", "4,1,50"), "4,1,50,*")
        self.assertEqual(forge._raise("scope", "read write"), "read write *")


if __name__ == "__main__":
    unittest.main(verbosity=2)
