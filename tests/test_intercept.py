"""Reading ajna's own traffic without half an hour of certificate setup.

Pointing a proxy tool at a Python program is normally a chore: export the
proxy's CA, convert it, find the trust store -- which a frozen build does not
have in the usual place -- and set several environment variables that urllib
reads inconsistently. So one variable does all of it:

    AJNA_INTERCEPT=1 ajna -p "..."          Burp on its default port
    ajna --intercept 127.0.0.1:9090 ...     somewhere else

Two things are worth stating plainly, and both are tested here.

Certificate verification comes **off** when this is on. It has to: a proxy
that reads HTTPS presents its own certificate for every site. There is no
arrangement where traffic is both inspectable and verified, so the honest
thing is to make it explicit, loud, and off by default -- a quiet flag that
disables certificate checking is how a debugging convenience turns into a
permanent hole.

And the interception rule is checked *before* the local-address rule. Anyone
watching their own traffic most wants to see the calls to the model on their
own machine, and those are exactly the ones the local rule routes around a
proxy.
"""

import io
import os
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import netinfo                          # noqa: E402


class Recorder:
    """The smallest thing that behaves like a proxy: it writes down the
    request line and answers. Enough to prove where the traffic went."""

    def __init__(self):
        self.seen = []
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            try:
                client.settimeout(3)
                first = b""
                while b"\r\n" not in first and len(first) < 4096:
                    chunk = client.recv(1024)
                    if not chunk:
                        break
                    first += chunk
                line = first.split(b"\r\n")[0].decode("latin-1")
                if line:
                    self.seen.append(line)
                if line.startswith("CONNECT"):
                    # Accept the tunnel and hang up. The client will fail on
                    # the TLS handshake, which is fine -- the CONNECT line is
                    # the proof that routing worked.
                    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                else:
                    client.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                                   b"Connection: close\r\n\r\nhi")
            except OSError:
                pass
            finally:
                client.close()

    def close(self):
        self.stop.set()
        try:
            self.sock.close()
        except OSError:
            pass

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.port


class EnvTest(unittest.TestCase):
    """What the one variable accepts."""

    def setUp(self):
        self.saved = {k: os.environ.get(k)
                      for k in ("AJNA_INTERCEPT", "AJNA_NO_PROXY")}
        for key in self.saved:
            os.environ.pop(key, None)
        netinfo._warned = False

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_unset_means_off(self):
        self.assertIsNone(netinfo.intercept_target())

    def test_one_means_burp_on_its_default_port(self):
        os.environ["AJNA_INTERCEPT"] = "1"
        self.assertEqual(netinfo.intercept_target(), "http://127.0.0.1:8080")

    def test_a_host_and_port_gets_a_scheme(self):
        os.environ["AJNA_INTERCEPT"] = "127.0.0.1:9090"
        self.assertEqual(netinfo.intercept_target(), "http://127.0.0.1:9090")

    def test_a_full_url_is_left_alone(self):
        os.environ["AJNA_INTERCEPT"] = "http://10.0.0.5:8080"
        self.assertEqual(netinfo.intercept_target(), "http://10.0.0.5:8080")

    def test_zero_turns_it_off_again(self):
        """So a colleague can unset it in a shell that already has it."""
        os.environ["AJNA_INTERCEPT"] = "0"
        self.assertIsNone(netinfo.intercept_target())

    def test_no_proxy_is_off_by_default(self):
        self.assertFalse(netinfo.ignoring_system_proxy())

    def test_no_proxy_when_asked(self):
        os.environ["AJNA_NO_PROXY"] = "1"
        self.assertTrue(netinfo.ignoring_system_proxy())


class RoutingTest(unittest.TestCase):
    """Where the bytes actually went. The only part that proves anything."""

    def setUp(self):
        self.proxy = Recorder()
        self.saved = {k: os.environ.get(k)
                      for k in ("AJNA_INTERCEPT", "AJNA_NO_PROXY",
                                "HTTP_PROXY", "HTTPS_PROXY")}
        for key in self.saved:
            os.environ.pop(key, None)
        netinfo._warned = True          # silence the banner during the tests

    def tearDown(self):
        self.proxy.close()
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_a_plain_request_arrives_at_the_proxy(self):
        os.environ["AJNA_INTERCEPT"] = self.proxy.url
        opener = netinfo.opener_for("http://example.com/v1/chat")
        with opener.open("http://example.com/v1/chat", timeout=5) as response:
            self.assertEqual(response.read(), b"hi")
        self.assertTrue(any("example.com" in line for line in self.proxy.seen),
                        self.proxy.seen)

    def test_https_arrives_as_a_connect(self):
        os.environ["AJNA_INTERCEPT"] = self.proxy.url
        opener = netinfo.opener_for("https://api.openai.com/v1/chat")
        try:
            opener.open("https://api.openai.com/v1/chat", timeout=5)
        except Exception:                                       # noqa: BLE001
            pass                        # the tunnel is hung up on by design
        self.assertTrue(
            any(line.startswith("CONNECT api.openai.com")
                for line in self.proxy.seen), self.proxy.seen)

    def test_it_catches_the_local_model_too(self):
        """The whole point. `is_local` would route 127.0.0.1 around any
        proxy, and the local model is the call people most want to read."""
        os.environ["AJNA_INTERCEPT"] = self.proxy.url
        opener = netinfo.opener_for("http://127.0.0.1:11434/api/chat")
        try:
            opener.open("http://127.0.0.1:11434/api/chat", timeout=5)
        except Exception:                                       # noqa: BLE001
            pass
        self.assertTrue(any("11434" in line for line in self.proxy.seen),
                        self.proxy.seen)

    @staticmethod
    def proxies_of(opener):
        """What the opener will actually route through.

        Read from the handler list rather than assumed, and the subtlety is
        worth stating: `build_opener` silently drops any handler that defines
        no scheme methods, and an empty `ProxyHandler({})` defines none. So
        "no ProxyHandler in the list" is how a proxy-free opener looks -- the
        first version of this test asserted the opposite and failed the code
        for being right.
        """
        for handler in opener.handlers:
            if type(handler).__name__ == "ProxyHandler":
                return handler.proxies
        return {}

    def test_without_it_a_public_host_still_uses_the_company_proxy(self):
        """Interception must not become a way of quietly disabling the only
        route out of an office network."""
        os.environ["HTTP_PROXY"] = "http://corp-proxy:3128"
        os.environ["HTTPS_PROXY"] = "http://corp-proxy:3128"
        found = self.proxies_of(netinfo.opener_for("https://ollama.com/api"))
        self.assertEqual(found.get("https"), "http://corp-proxy:3128")

    def test_a_local_address_still_goes_around_it(self):
        """The rule this module existed for before any of this."""
        os.environ["HTTP_PROXY"] = "http://corp-proxy:3128"
        self.assertEqual(
            self.proxies_of(netinfo.opener_for("http://192.168.1.6:8765")), {})

    def test_no_proxy_empties_it_for_a_public_host(self):
        os.environ["HTTP_PROXY"] = "http://corp-proxy:3128"
        os.environ["HTTPS_PROXY"] = "http://corp-proxy:3128"
        os.environ["AJNA_NO_PROXY"] = "1"
        self.assertEqual(
            self.proxies_of(netinfo.opener_for("https://ollama.com/api")), {})

    def test_intercept_replaces_the_company_proxy_rather_than_joining_it(self):
        """Otherwise the traffic goes out through the office and is never
        seen, which looks identical to the tool being broken."""
        os.environ["HTTP_PROXY"] = "http://corp-proxy:3128"
        os.environ["HTTPS_PROXY"] = "http://corp-proxy:3128"
        os.environ["AJNA_INTERCEPT"] = self.proxy.url
        found = self.proxies_of(netinfo.opener_for("https://ollama.com/api"))
        self.assertEqual(found, {"http": self.proxy.url,
                                 "https": self.proxy.url})


class WarningTest(unittest.TestCase):
    """Turning off certificate checking has to be said out loud."""

    def setUp(self):
        self.saved = os.environ.get("AJNA_INTERCEPT")
        os.environ["AJNA_INTERCEPT"] = "127.0.0.1:8080"
        netinfo._warned = False
        self.stderr = sys.stderr
        sys.stderr = io.StringIO()

    def tearDown(self):
        sys.stderr = self.stderr
        if self.saved is None:
            os.environ.pop("AJNA_INTERCEPT", None)
        else:
            os.environ["AJNA_INTERCEPT"] = self.saved
        netinfo._warned = False

    def test_it_says_verification_is_off_and_where_traffic_goes(self):
        netinfo._intercept_context()
        said = sys.stderr.getvalue()
        self.assertIn("NOT verified", said)
        self.assertIn("127.0.0.1:8080", said)

    def test_it_says_it_once_not_per_request(self):
        for _ in range(5):
            netinfo._intercept_context()
        self.assertEqual(sys.stderr.getvalue().count("NOT verified"), 1)

    def test_the_context_really_does_not_verify(self):
        """Asserted rather than assumed: this is the dangerous half."""
        import ssl
        context = netinfo._intercept_context()
        self.assertEqual(context.verify_mode, ssl.CERT_NONE)
        self.assertFalse(context.check_hostname)


if __name__ == "__main__":
    unittest.main()
