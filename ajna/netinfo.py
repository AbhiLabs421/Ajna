"""Which address should someone else use to reach this machine?

There is a one-line trick for this -- open a UDP socket, connect it nowhere,
and read back the address the routing table chose:

    probe.connect(("10.255.255.255", 1))
    return probe.getsockname()[0]

It is in every answer on the subject and it is a guess. Measured on one
ordinary Windows laptop, `getsockname` returned `192.168.1.6` while the
machine actually held **eight** IPv4 addresses:

    192.168.1.6      Wi-Fi 2
    172.19.16.1      vEthernet (WSL)
    192.168.126.1    VMware Network Adapter VMnet8
    192.168.192.1    VMware Network Adapter VMnet1
    169.254.x.x      four link-local addresses, on nothing

It guessed right that time. On a machine whose office LAN sits on 172.x it
can as easily hand out a VMware adapter, and then the link you gave a
colleague simply does not open -- with nothing on screen to say why.

So: no guess. Every address that could plausibly work, named where the name
can be had, with the routed one marked. Whoever is handing out the link knows
which network their colleague is on; this module does not, and should not
pretend to.
"""

import os
import re
import socket
import subprocess
import sys


class Address:
    __slots__ = ("ip", "name", "routed")

    def __init__(self, ip, name="", routed=False):
        self.ip = ip
        self.name = name
        self.routed = routed

    @property
    def usable(self):
        """Link-local means the machine failed to get an address at all."""
        return not self.ip.startswith(("127.", "169.254."))

    @property
    def probably_virtual(self):
        """A VM or container adapter. Real, routable, and almost never the
        one a colleague on the office network can reach."""
        lowered = self.name.lower()
        return any(hint in lowered for hint in
                   ("vmware", "virtualbox", "vethernet", "wsl", "hyper-v",
                    "docker", "loopback", "vmnet", "tap-", "tunnel"))

    def __repr__(self):
        return "Address(%s, %r, routed=%s)" % (self.ip, self.name, self.routed)


def routed_address():
    """The one the routing table would pick. A hint, not an answer."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Nothing is sent. connect() on a UDP socket only selects a route.
        probe.connect(("10.255.255.255", 1))
        return probe.getsockname()[0]
    except Exception:                                           # noqa: BLE001
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:                                       # noqa: BLE001
            return ""
    finally:
        probe.close()


def _from_hostname():
    try:
        _name, _aliases, addresses = socket.gethostbyname_ex(
            socket.gethostname())
        return list(addresses)
    except Exception:                                           # noqa: BLE001
        return []


def _named_windows():
    """ipconfig, parsed for (address, adapter name).

    Shelling out for this is worth it. Without a name the caller is choosing
    between eight numbers; with one they recognise "Wi-Fi" at a glance and
    know to ignore "VMware Network Adapter".
    """
    try:
        output = subprocess.run(
            ["ipconfig"], capture_output=True, timeout=15,
            stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
    except Exception:                                           # noqa: BLE001
        return {}

    found = {}
    adapter = ""
    for line in output.splitlines():
        if line and not line.startswith(" "):
            adapter = line.strip().rstrip(":")
            for prefix in ("Ethernet adapter ", "Wireless LAN adapter ",
                           "Unknown adapter ", "PPP adapter "):
                if adapter.startswith(prefix):
                    adapter = adapter[len(prefix):]
                    break
            continue
        match = re.search(r"IPv4 Address[.\s]*:\s*([0-9.]+)", line)
        if match:
            found[match.group(1)] = adapter
    return found


def _named_posix():
    try:
        output = subprocess.run(
            ["ip", "-4", "-o", "addr"], capture_output=True, timeout=15,
            stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
    except Exception:                                           # noqa: BLE001
        return {}
    found = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[2] == "inet":
            found[parts[3].split("/")[0]] = parts[1]
    return found


def addresses():
    """Every address someone else might reach this machine on.

    Sorted the way a person would want to read it: the routed one first, then
    real adapters, then anything that looks like a virtual machine's.
    """
    names = _named_windows() if os.name == "nt" else _named_posix()
    routed = routed_address()

    seen = {}
    for ip in list(names) + _from_hostname() + ([routed] if routed else []):
        if ip and ip not in seen:
            seen[ip] = Address(ip, names.get(ip, ""), ip == routed)

    out = [a for a in seen.values() if a.usable]
    out.sort(key=lambda a: (not a.routed, a.probably_virtual, a.ip))
    return out


def describe(port, token=None, path="/"):
    """Lines offering each address as a URL, worst-guess last."""
    found = addresses()
    if not found:
        return [("127.0.0.1", "this machine only", _url("127.0.0.1", port,
                                                        token, path))]
    rows = []
    for address in found:
        note = address.name or ""
        if address.routed:
            note = (note + " — the one this machine routes through").strip(" —")
        elif address.probably_virtual:
            note = (note or "virtual adapter") + " — probably not reachable"
        rows.append((address.ip, note, _url(address.ip, port, token, path)))
    return rows


def _url(host, port, token, path):
    base = "http://%s:%d%s" % (host, port, path)
    return base + ("?t=" + token if token else "")


# --- corporate proxies ------------------------------------------------------

# Where a request is allowed to go directly, whatever HTTP_PROXY says.
PRIVATE_PREFIXES = ("127.", "10.", "192.168.", "169.254.")


def is_local(host):
    """Is this address on this machine or this network?

    The 172 range is the awkward one: 172.16.0.0/12 is private and 172.32.x
    is not, so the second octet has to be read rather than the string
    matched. That range is also, on the machine this was written for, the one
    the office LAN actually uses.
    """
    host = (host or "").strip().lower().strip("[]")
    if not host or host in ("localhost", "::1"):
        return True
    if host.endswith((".local", ".internal", ".lan", ".home")):
        return True
    if "." not in host:
        return True                 # a bare hostname is a machine next door
    if host.startswith(PRIVATE_PREFIXES):
        return True
    parts = host.split(".")
    if len(parts) == 4 and parts[0] == "172":
        try:
            return 16 <= int(parts[1]) <= 31
        except ValueError:
            return False
    return False


BURP_DEFAULT = "http://127.0.0.1:8080"

_OFF = ("", "0", "no", "off", "false")
_ON = ("1", "yes", "on", "true")

_warned = False


def intercept_target():
    """Where to send every request so a proxy tool can read it, or None.

    Set `AJNA_INTERCEPT=1` and everything goes to Burp on its default port.
    Set it to a host, a host:port or a full URL to send it somewhere else.

    This exists because the alternative is a half hour of setup every time:
    exporting Burp's CA, converting it, finding the certifi bundle that a
    frozen build does not have, and setting three environment variables that
    urllib reads inconsistently. One variable, no certificates.
    """
    raw = (os.environ.get("AJNA_INTERCEPT") or "").strip()
    if raw.lower() in _OFF:
        return None
    if raw.lower() in _ON:
        return BURP_DEFAULT
    return raw if "://" in raw else "http://" + raw


def ignoring_system_proxy():
    """True when the machine's HTTP_PROXY is to be disregarded entirely."""
    return (os.environ.get("AJNA_NO_PROXY") or "").strip().lower() not in _OFF


def _intercept_context():
    """TLS that accepts the proxy's own certificate.

    A proxy that reads HTTPS has to present its own certificate for every
    site, signed by a CA the machine does not trust. Verification therefore
    has to come off for this to work at all -- there is no arrangement where
    the traffic is both inspectable and verified.

    So it is off only when explicitly asked for, never by default, and it
    says so on stderr every run. A quiet flag that disables certificate
    checking is how a debugging convenience becomes a permanent hole.
    """
    global _warned
    import ssl

    if not _warned:
        _warned = True
        sys.stderr.write(
            "ajna: AJNA_INTERCEPT is set -- every request goes to %s and TLS "
            "certificates are NOT verified.\n"
            "      Traffic is readable by whatever is on that port. Unset "
            "AJNA_INTERCEPT when you are done.\n" % intercept_target())
        sys.stderr.flush()
    return ssl._create_unverified_context()


def opener_for(url, *handlers):
    """A urllib opener that will not send a local request to a corporate proxy.

    `urllib` reads HTTP_PROXY and HTTPS_PROXY and applies them to
    **everything**. In an office that is usually what you want -- it is the
    only way out -- but it is exactly wrong for the two addresses ajna cares
    about most: a model on this machine, and an ajna proxy on the LAN.

    Measured with `HTTP_PROXY=http://corp-proxy:8080` set, on Python 3.10:
    `proxy_bypass()` returned False for both `192.168.1.6` and `127.0.0.1`.
    So the request for a colleague's ajna proxy would have been handed to the
    company proxy, which has never heard of it, and the error the user sees
    is about the wrong machine entirely.

    Public addresses are left alone. `ollama.com` through the company proxy
    is the only route there is.
    """
    import urllib.parse
    import urllib.request

    # Checked before the local rule on purpose. Someone intercepting wants to
    # see the calls to a model on their own machine most of all, and those
    # are exactly the ones the local rule would route around the proxy.
    target = intercept_target()
    if target:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": target, "https": target}),
            urllib.request.HTTPSHandler(context=_intercept_context()),
            *handlers)

    host = urllib.parse.urlparse(url).hostname
    if ignoring_system_proxy() or is_local(host):
        # An empty ProxyHandler means "no proxies", which is different from
        # not passing one -- that would fall back to the environment.
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}), *handlers)
    return urllib.request.build_opener(*handlers)


def open_url(request, timeout=30, url=None):
    """urlopen, with the local-address rule applied."""
    target = url or (request.full_url if hasattr(request, "full_url")
                     else str(request))
    return opener_for(target).open(request, timeout=timeout)
