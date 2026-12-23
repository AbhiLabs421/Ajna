"""Tests for working out which address a colleague should use.

This exists because of a question with an embarrassing answer. `/proxy`
printed one address, chosen by the usual UDP-socket trick. Asked whether it
would work on a LAN that hands out 172.x, the honest answer was: **probably
not, and you would get no clue why.**

The laptop it was measured on held eight IPv4 addresses -- Wi-Fi, two VMware
adapters, a WSL bridge and four link-local -- and the trick returns exactly
one of them with no indication that the others exist.

So the tests below are mostly about not throwing information away.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import netinfo                                        # noqa: E402


class AddressTest(unittest.TestCase):
    def test_loopback_is_not_offered_to_anyone_else(self):
        self.assertFalse(netinfo.Address("127.0.0.1").usable)

    def test_link_local_is_not_usable(self):
        """169.254.x means the machine never got an address at all."""
        for ip in ("169.254.1.1", "169.254.167.83"):
            self.assertFalse(netinfo.Address(ip).usable, ip)

    def test_an_ordinary_address_is(self):
        for ip in ("192.168.1.6", "172.19.4.2", "10.0.0.5"):
            self.assertTrue(netinfo.Address(ip).usable, ip)

    def test_virtual_adapters_are_recognised_by_name(self):
        for name in ("VMware Network Adapter VMnet8",
                     "vEthernet (WSL (Hyper-V firewall))",
                     "VirtualBox Host-Only Network",
                     "Docker Desktop Bridge"):
            self.assertTrue(netinfo.Address("10.0.0.1", name).probably_virtual,
                            name)

    def test_a_real_adapter_is_not(self):
        for name in ("Wi-Fi 2", "Ethernet", "Local Area Connection", ""):
            self.assertFalse(netinfo.Address("10.0.0.1", name).probably_virtual,
                             name)

    def test_a_172_address_is_never_dismissed_for_being_172(self):
        """The user's own network is on 172.x.

        It is tempting to rank private ranges by how common they are on
        office LANs. That would have quietly demoted the one address they
        actually needed.
        """
        address = netinfo.Address("172.19.4.2", "Ethernet")
        self.assertTrue(address.usable)
        self.assertFalse(address.probably_virtual)


class GatherTest(unittest.TestCase):
    def test_it_finds_at_least_one(self):
        found = netinfo.addresses()
        self.assertTrue(found, "no usable address on this machine at all")

    def test_nothing_unusable_is_offered(self):
        for address in netinfo.addresses():
            self.assertTrue(address.usable, address.ip)

    def test_there_are_no_duplicates(self):
        found = [a.ip for a in netinfo.addresses()]
        self.assertEqual(len(found), len(set(found)))

    def test_the_routed_one_comes_first(self):
        found = netinfo.addresses()
        routed = [a for a in found if a.routed]
        if routed:
            self.assertIs(found[0], routed[0],
                          "the best guess was not offered first")

    def test_virtual_adapters_sort_last(self):
        found = netinfo.addresses()
        real = [i for i, a in enumerate(found) if not a.probably_virtual]
        virtual = [i for i, a in enumerate(found) if a.probably_virtual]
        if real and virtual:
            self.assertLess(max(real), min(virtual))

    def test_the_routed_address_is_a_string(self):
        self.assertIsInstance(netinfo.routed_address(), str)


class DescribeTest(unittest.TestCase):
    def test_every_row_carries_a_working_url(self):
        for ip, _note, url in netinfo.describe(8080):
            self.assertTrue(url.startswith("http://" + ip + ":8080"), url)

    def test_a_token_goes_into_the_url(self):
        for _ip, _note, url in netinfo.describe(8080, token="SECRET"):
            self.assertIn("?t=SECRET", url)

    def test_without_a_token_there_is_no_query(self):
        for _ip, _note, url in netinfo.describe(8080):
            self.assertNotIn("?", url)

    def test_it_always_offers_something(self):
        """Even a machine with no network has to get an answer."""
        self.assertTrue(netinfo.describe(8080))

    def test_virtual_rows_say_they_probably_will_not_work(self):
        rows = netinfo.describe(8080)
        for _ip, note, _url in rows:
            if "VMware" in note or "WSL" in note or "VirtualBox" in note:
                self.assertIn("not reachable", note)


class WindowsParsingTest(unittest.TestCase):
    """The adapter names are what make the list readable rather than a wall
    of numbers, so the parsing is worth pinning down."""

    def test_it_returns_a_mapping(self):
        found = netinfo._named_windows() if os.name == "nt" \
            else netinfo._named_posix()
        self.assertIsInstance(found, dict)

    def test_names_line_up_with_addresses(self):
        if os.name != "nt":
            self.skipTest("ipconfig is a Windows thing")
        found = netinfo._named_windows()
        if not found:
            self.skipTest("ipconfig gave nothing to check")
        for ip, name in found.items():
            self.assertRegex(ip, r"^\d+\.\d+\.\d+\.\d+$")
            self.assertNotIn(":", name)


class CorporateProxyTest(unittest.TestCase):
    """A LAN request must not be handed to the company proxy.

    `urllib` reads HTTP_PROXY and applies it to everything, and
    `proxy_bypass()` on Python 3.10 returned False for both `192.168.1.6` and
    `127.0.0.1` with only the environment variable set. So on an office
    machine, the request for a colleague's ajna proxy went to the corporate
    proxy, which has never heard of it -- and the error named the wrong
    machine entirely.

    Proved rather than argued: with a dead proxy in the environment, plain
    `urlopen` timed out and `open_url` got through.
    """

    def setUp(self):
        self.saved = {k: os.environ.get(k)
                      for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy")}
        os.environ["HTTP_PROXY"] = "http://corp-proxy.invalid:8080"
        os.environ["HTTPS_PROXY"] = "http://corp-proxy.invalid:8080"
        self.addCleanup(self._restore)

    def _restore(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def proxies_for(self, url):
        import urllib.request
        opener = netinfo.opener_for(url)
        return [h.proxies for h in opener.handlers
                if isinstance(h, urllib.request.ProxyHandler) and h.proxies]

    def test_a_lan_address_goes_direct(self):
        for url in ("http://192.168.1.6:49593/api/chat",
                    "http://10.0.0.5:8080/x",
                    "http://172.19.4.2:8080/x"):
            self.assertEqual(self.proxies_for(url), [], url)

    def test_localhost_goes_direct(self):
        self.assertEqual(self.proxies_for("http://127.0.0.1:11434/api/chat"), [])

    def test_a_public_address_still_uses_the_company_proxy(self):
        """In an office that is the only way out. Bypassing it would break
        the ordinary case to fix the unusual one."""
        self.assertTrue(self.proxies_for("https://ollama.com/api/chat"))

    def test_a_real_request_survives_a_dead_proxy(self):
        import json
        import threading
        import urllib.request
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                body = json.dumps({"ok": True}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:%d/api/chat" % server.server_port

        os.environ["HTTP_PROXY"] = "http://10.255.255.1:9"   # nothing listens
        request = urllib.request.Request(
            url, data=b"{}", method="POST",
            headers={"Content-Type": "application/json"})
        with netinfo.open_url(request, timeout=15, url=url) as response:
            self.assertEqual(json.loads(response.read())["ok"], True)


class LocalAddressTest(unittest.TestCase):
    def test_private_ranges_are_local(self):
        for host in ("127.0.0.1", "10.1.2.3", "192.168.0.9", "169.254.1.1",
                     "172.16.0.1", "172.31.255.254", "localhost", "::1"):
            self.assertTrue(netinfo.is_local(host), host)

    def test_the_172_range_is_read_not_matched(self):
        """172.16-31 is private; 172.32 onward is not.

        Matching the string "172." would send public traffic direct, and
        matching nothing would send the office LAN through the proxy. This is
        also the range the machine this was written for actually uses.
        """
        self.assertTrue(netinfo.is_local("172.19.16.1"))
        self.assertFalse(netinfo.is_local("172.40.1.1"))
        self.assertFalse(netinfo.is_local("172.15.1.1"))

    def test_a_bare_hostname_is_local(self):
        self.assertTrue(netinfo.is_local("buildserver"))

    def test_internal_suffixes_are_local(self):
        for host in ("box.local", "api.internal", "nas.lan", "pi.home"):
            self.assertTrue(netinfo.is_local(host), host)

    def test_public_hosts_are_not(self):
        for host in ("ollama.com", "api.openai.com", "8.8.8.8",
                     "example.co.uk"):
            self.assertFalse(netinfo.is_local(host), host)

    def test_nothing_is_local(self):
        self.assertTrue(netinfo.is_local(""))
        self.assertTrue(netinfo.is_local(None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
