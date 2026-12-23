"""Read another program's traffic without configuring that program.

    /wiretap myapp.exe                 send its traffic to Burp on :8080
    /wiretap --to 127.0.0.1:9090 app.exe
    /wiretap --keylog keys.log app.exe open the recording in Wireshark

**This is not Echo Mirage, and the difference decides whether it will work
for you.** Echo Mirage injects a DLL into the target and hooks `send`,
`recv`, `SSL_read` and `SSL_write` inside the process, below TLS. Nothing
above the socket can hide from that -- not a proxy setting the program
ignores, not a certificate it refuses. Building the same thing needs a
compiled DLL to inject; ajna has no compiler and no dependencies, so it
cannot be built here. `ctypes` can do the injecting; there is simply nothing
to inject.

So this does what can be done from outside a process, which is to start it
in an environment it will believe. Two modes, because they fail in different
places and between them they cover most of what people actually reach for:

**--to** points the program at a proxy and turns off the certificate checks
that would otherwise make it refuse. Traffic appears in Burp live, and can be
edited there. It works on anything that reads the proxy environment -- Python,
Node, Java, Go, curl, git, most .NET. It does nothing at all for a program
that opens its own sockets and ignores the environment.

**--keylog** never touches the connection. It asks the program's TLS library
to write out its session keys, and Wireshark decrypts the capture with them.
Slower to work with and read-only, but it survives the two things that break
proxying: a program that ignores proxy settings, and one that pins or checks
certificates -- because nothing about the connection has changed. Anything on
OpenSSL, BoringSSL or NSS honours it: curl, Node, Chrome, most Go builds.

If both come back empty the program is doing its own TLS in-process, and at
that point injection is the only answer and this is the wrong tool. Said here
rather than discovered after an hour.
"""

import os
import socket
import subprocess
import threading

from . import netinfo
from . import ui

# Every spelling, because programs disagree about which they read and some
# read only the lowercase one.
PROXY_NAMES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
               "ALL_PROXY", "all_proxy")

# Cleared, not set. A NO_PROXY inherited from the office would quietly
# exclude the very host being investigated, and the result looks exactly like
# the wiretap not working.
CLEARED = ("NO_PROXY", "no_proxy")

# One line per runtime, and each is a real switch rather than a guess. A
# proxy that reads HTTPS presents its own certificate, so a program that
# checks certificates will refuse the connection unless told not to.
RELAXED = {
    "NODE_TLS_REJECT_UNAUTHORIZED": "0",        # Node
    "PYTHONHTTPSVERIFY": "0",                   # Python's default context
    "GIT_SSL_NO_VERIFY": "1",                   # git over https
    "PYTHONWARNINGS": "ignore:Unverified HTTPS request",
}


def environment(base, target=None, keylog=None):
    """The environment to start the target in."""
    env = dict(base)
    if target:
        for name in PROXY_NAMES:
            env[name] = target
        for name in CLEARED:
            env.pop(name, None)
        env.update(RELAXED)
    if keylog:
        # The one that works below the proxy. OpenSSL, BoringSSL and NSS all
        # read it; the file is what Wireshark wants under
        # Preferences > Protocols > TLS > (Pre)-Master-Secret log filename.
        env["SSLKEYLOGFILE"] = keylog
    return env


def plan(target=None, keylog=None):
    """What is about to be done to the child, in the order it matters."""
    lines = []
    if target:
        lines.append("proxy    every request to %s" % target)
        lines.append("certs    verification off for Node, Python and git")
        lines.append("no_proxy cleared, so nothing is excluded")
    if keylog:
        lines.append("keys     TLS session keys to %s" % keylog)
        lines.append("         open the capture in Wireshark and point")
        lines.append("         TLS > (Pre)-Master-Secret log filename at it")
    if not lines:
        lines.append("nothing set -- give --to, --keylog, or both")

    if target and not keylog:
        # Asked every time this meets a server that wants mutual TLS, and the
        # failure it produces is opaque -- a handshake alert, no explanation.
        lines.append("")
        lines.append("if the server asks for a client certificate, this")
        lines.append("cannot be bypassed: the proxy has to present it, so")
        lines.append("load the .p12 into Burp under TLS > Client TLS")
        lines.append("Certificates. --keylog needs no certificate at all,")
        lines.append("because it never touches the connection.")
    return lines


def folder_for(argv):
    """Where to start the program, or None to leave the directory alone.

    Its own folder, the way double-clicking it would. Plenty of desktop
    programs expect that and read a config file or a DLL from beside
    themselves; started elsewhere they fail for that reason, and it reads as
    the wiretap having broken the program rather than having moved it.

    A bare name gets None, because `notepad` says nothing about a folder and
    inventing one would be worse than inheriting.
    """
    if not argv or not os.path.dirname(argv[0]):
        return None
    folder = os.path.dirname(os.path.abspath(argv[0]))
    return folder if os.path.isdir(folder) else None


def run(argv, target=None, keylog=None, cwd=None):
    """Start the program wiretapped. Returns its exit code."""
    if not argv:
        ui.err("nothing to run: /wiretap <program> [arguments]")
        return 2

    for line in plan(target, keylog):
        ui.info(line)
    ui.info("")
    ui.info("if nothing appears, the program is ignoring all of this and")
    ui.info("doing its own TLS in-process. That needs injection, not this.")
    ui.info("")

    if cwd is None:
        cwd = folder_for(argv)

    try:
        child = subprocess.Popen(
            list(argv), env=environment(os.environ, target, keylog), cwd=cwd)
    except FileNotFoundError:
        ui.err("no such program: %s" % argv[0])
        return 127
    except OSError as exc:
        ui.err("could not start %s: %s" % (argv[0], exc))
        return 1

    watcher = Watcher(child.pid)
    watcher.start()
    try:
        code = child.wait()
    except KeyboardInterrupt:
        child.terminate()
        code = 130
    reached, udp = watcher.stop()

    ui.info("")
    for line in report(reached, udp=udp):
        ui.info(line)
    return code


def _unquoted(word):
    """`"C:\\Program Files\\app.exe"` -> `C:\\Program Files\\app.exe`."""
    for quote in ('"', "'"):
        if len(word) >= 2 and word.startswith(quote) and word.endswith(quote):
            return word[1:-1]
    return word


def parse(arg):
    """`--to WHERE --keylog FILE program args...` -> (target, keylog, argv).

    Stops at the first thing that is not one of ours, so the program's own
    flags are never eaten -- `/wiretap app.exe --to-server x` passes
    `--to-server x` through untouched.
    """
    import shlex

    # posix=False on Windows, so a backslash in `C:\tools\app.exe` stays a
    # backslash rather than being read as an escape. The cost is that it also
    # leaves the quotes on, and `"C:\Program Files\app.exe"` handed to
    # CreateProcess with its quotes still attached fails with "cannot find
    # the file" -- which reads as the wrong path rather than as a quoting
    # bug. So they come off here, once, by hand.
    words = shlex.split(arg, posix=(os.name != "nt")) if arg else []
    words = [_unquoted(word) for word in words]
    target, keylog = None, None
    i = 0

    def value_after(at, flag):
        """The next word, which must be there and must not be another flag.

        Both of these take a value and neither has a bare form, because a
        bare one cannot be read reliably: in `--keylog app.exe` there is no
        way to know whether `app.exe` is the log file or the program, and in
        `--to app.exe` no way to know whether it is the proxy. Guessing
        produced `http://--keylog` as a proxy address once already -- no
        error, no keylog, traffic sent nowhere. `--burp` is the short way to
        say "the default port", and it takes nothing.
        """
        if at + 1 >= len(words) or words[at + 1].startswith("-"):
            raise ValueError("%s needs a value after it" % flag)
        return words[at + 1]

    while i < len(words):
        word = words[i]
        if word == "--burp":
            target = netinfo.BURP_DEFAULT
        elif word in ("--to", "-t"):
            found = value_after(i, word)
            i += 1
            target = found if "://" in found else "http://" + found
        elif word in ("--keylog", "-k"):
            keylog = os.path.abspath(value_after(i, word))
            i += 1
        else:
            break
        i += 1

    argv = words[i:]
    if argv and target is None and keylog is None:
        target = netinfo.BURP_DEFAULT       # the common case, spelled shortest
    return target, keylog, argv


# --- what the program actually touched --------------------------------------

def process_tree(root):
    """`root` and every process descended from it.

    A launcher that starts the real program and exits is common, and its
    child holds the connections. Following only the process we started would
    watch the wrong one and report nothing.
    """
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | Select-Object "
             "ProcessId,ParentProcessId | ConvertTo-Csv -NoTypeInformation"],
            capture_output=True, timeout=30,
            stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
    except Exception:                                           # noqa: BLE001
        return {root}

    children = {}
    for line in out.splitlines()[1:]:
        parts = [p.strip('"') for p in line.strip().split(",")]
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))

    found, queue = {root}, [root]
    while queue:
        for child in children.get(queue.pop(), []):
            if child not in found:
                found.add(child)
                queue.append(child)
    return found


def connections_of(pids):
    """(TCP remote addresses, whether any UDP socket was open).

    UDP is reported as a bare fact rather than an address because netstat
    gives none -- the remote column for a UDP socket is `*:*`. It still has
    to be said: a program speaking HTTP/3 sends everything over QUIC, which
    no proxy here sees and which never appears in the TCP list, so a silent
    report would look clean while having missed the whole conversation.
    """
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True,
                             timeout=30,
                             stdin=subprocess.DEVNULL).stdout.decode(
                                 "utf-8", "replace")
    except Exception:                                           # noqa: BLE001
        return set(), False

    found, udp = set(), False
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0] not in ("TCP", "UDP"):
            continue
        pid = parts[-1]
        if not pid.isdigit() or int(pid) not in pids:
            continue
        if parts[0] == "UDP":
            local = parts[1]
            # Loopback and the machine's own service ports say nothing about
            # where the program went; a real outbound QUIC socket does.
            if not local.startswith(("127.0.0.1:", "[::1]:")):
                udp = True
            continue
        if len(parts) < 5:
            continue
        remote, state = parts[2], parts[3]
        if state == "LISTENING":
            continue
        if not remote.startswith(("0.0.0.0", "[::]")):
            found.add(remote)
    return found, udp


class Watcher(threading.Thread):
    """Polls for the connections the target opens while it runs.

    This is the honest half of "nothing is missed". Interception from
    outside a process cannot promise to catch everything -- only a hook
    inside it can. What it can do is say what the program actually reached
    for, so anything the proxy did not show up for is visible as a gap
    rather than as silence.
    """

    def __init__(self, pid, interval=1.0):
        threading.Thread.__init__(self, daemon=True)
        self.pid = pid
        self.interval = interval
        self.seen = set()
        self.udp = False
        self.done = threading.Event()

    def run(self):
        pids, ticks = {self.pid}, 0
        while not self.done.is_set():
            if ticks % 4 == 0:
                pids = process_tree(self.pid)
            found, udp = connections_of(pids)
            self.seen |= found
            self.udp = self.udp or udp
            ticks += 1
            self.done.wait(self.interval)

    def stop(self):
        self.done.set()
        self.join(timeout=5)
        return sorted(self.seen), self.udp


# --- does the far end demand a client certificate? --------------------------

def certificate_probe(host, port=443, timeout=6):
    """Complete a TLS handshake with no client certificate and see.

    There is no field to read for this -- the server asks for a certificate
    during the handshake and the library does not surface the request. What
    it does surface is the consequence, which is the thing that matters
    anyway: offer nothing, and a server that requires one refuses.

    Answered before the run rather than after, because mutual TLS is the one
    wall a proxy cannot climb: the proxy has to hold the certificate itself,
    and if the key sits on a smart card it cannot be moved at all. An hour
    of "why is nothing appearing" is avoided by asking first.
    """
    import ssl

    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host):
                return "no", "handshake completed without one"
    except ssl.SSLError as exc:
        text = str(exc).lower()
        for hint in ("certificate required", "bad certificate",
                     "handshake failure", "certificate_required",
                     "sslv3 alert handshake failure", "no certificate"):
            if hint in text:
                return "yes", str(exc)[:90]
        return "?", str(exc)[:90]
    except OSError as exc:
        return "?", str(exc)[:90]


def report(addresses, probe=True, udp=False):
    """What the program reached for, and which of it wants a certificate."""
    lines = []
    if udp:
        # Said first, because it is the one finding that invalidates the
        # rest: if the conversation went over QUIC, a clean-looking list of
        # TCP addresses is not evidence that anything was captured.
        lines.append("this program also used UDP. If that was QUIC "
                     "(HTTP/3),")
        lines.append("neither --to nor --keylog sees it, and it will not "
                     "appear")
        lines.append("below. Force HTTP/1.1 or HTTP/2 if the program allows "
                     "it.")
        lines.append("")
    if not addresses:
        lines.append("no outbound connections were seen while it ran")
        lines.append("(it may have finished before the first poll, or made")
        lines.append(" none at all)")
        return lines

    lines.append("%d address%s reached for:"
                 % (len(addresses), "" if len(addresses) == 1 else "es"))
    for address in addresses:
        host, _, port = address.rpartition(":")
        host = host.strip("[]")
        note = ""
        if probe and port == "443":
            verdict, why = certificate_probe(host)
            note = {"yes": "  CLIENT CERTIFICATE REQUIRED - load the .p12 "
                           "into Burp",
                    "no": "  no client certificate needed",
                    "?": "  could not tell: " + why}[verdict]
        lines.append("  %-34s%s" % (address, note))

    lines.append("")
    lines.append("compare this list with Burp's HTTP history. Anything here")
    lines.append("that is not there went out without being seen.")
    return lines
