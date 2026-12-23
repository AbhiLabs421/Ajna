"""Reading another program's traffic by starting it in an environment it
believes.

What this is not, first, because it decides whether it is any use to you.
Echo Mirage injects a DLL into the target and hooks `send`, `recv`,
`SSL_read` and `SSL_write` inside the process, below TLS -- nothing above the
socket can hide from it. Building that needs a compiled DLL to inject, and
ajna has no compiler and no dependencies. `ctypes` can do the injection;
there is nothing to inject. So this works from outside, and the two ways it
can do that fail in different places:

  --to      the target routes through a proxy and stops checking
            certificates. Live and editable in Burp. Useless against a
            program that ignores the environment and opens its own sockets.

  --keylog  the connection is not touched at all -- the TLS library is asked
            to write its session keys and Wireshark decrypts the capture.
            Read-only, but it survives both a program that ignores proxies
            and one that pins certificates.

The tests that matter here are the last two: a real child process reaching a
real recorder, and the parser refusing an argument it cannot read rather than
guessing at it.
"""

import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import wiretap                          # noqa: E402


class Recorder:
    """A listener that writes down the first request line and answers."""

    def __init__(self):
        self.seen = []
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            try:
                client.settimeout(3)
                data = client.recv(2048)
                line = data.split(b"\r\n")[0].decode("latin-1")
                if line:
                    self.seen.append(line)
                client.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                               b"Connection: close\r\n\r\nok")
            except OSError:
                pass
            finally:
                client.close()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.port


class EnvironmentTest(unittest.TestCase):

    def test_every_spelling_of_the_proxy_variable(self):
        """Programs disagree about which one they read, and some read only
        the lowercase spelling."""
        env = wiretap.environment({}, "http://127.0.0.1:8080")
        for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY",
                     "https_proxy", "ALL_PROXY", "all_proxy"):
            self.assertEqual(env[name], "http://127.0.0.1:8080", name)

    def test_an_inherited_no_proxy_is_cleared(self):
        """An office NO_PROXY would quietly exclude the host being looked at,
        and that looks identical to the wiretap not working."""
        env = wiretap.environment(
            {"NO_PROXY": "internal.corp", "no_proxy": "internal.corp"},
            "http://127.0.0.1:8080")
        self.assertNotIn("NO_PROXY", env)
        self.assertNotIn("no_proxy", env)

    def test_certificate_checks_are_relaxed_for_the_child(self):
        """A proxy reading HTTPS presents its own certificate, so a target
        that verifies will refuse the connection."""
        env = wiretap.environment({}, "http://127.0.0.1:8080")
        self.assertEqual(env["NODE_TLS_REJECT_UNAUTHORIZED"], "0")
        self.assertEqual(env["PYTHONHTTPSVERIFY"], "0")
        self.assertEqual(env["GIT_SSL_NO_VERIFY"], "1")

    def test_keylog_mode_changes_nothing_about_the_connection(self):
        """The whole reason it survives pinning."""
        env = wiretap.environment({}, None, keylog="C:/tmp/keys.log")
        self.assertEqual(env["SSLKEYLOGFILE"], "C:/tmp/keys.log")
        self.assertNotIn("HTTP_PROXY", env)
        self.assertNotIn("NODE_TLS_REJECT_UNAUTHORIZED", env)

    def test_the_parent_environment_survives(self):
        env = wiretap.environment({"PATH": "/usr/bin", "HOME": "/root"},
                                  "http://127.0.0.1:8080")
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertEqual(env["HOME"], "/root")


class ParseTest(unittest.TestCase):

    def test_a_bare_program_goes_to_burp(self):
        target, keylog, argv = wiretap.parse("app.exe")
        self.assertEqual(target, "http://127.0.0.1:8080")
        self.assertIsNone(keylog)
        self.assertEqual(argv, ["app.exe"])

    def test_the_targets_own_flags_are_not_eaten(self):
        _t, _k, argv = wiretap.parse("--to 127.0.0.1:9090 app.exe --to x -v")
        self.assertEqual(argv, ["app.exe", "--to", "x", "-v"])

    def test_a_bare_host_gets_a_scheme(self):
        target, _k, _a = wiretap.parse("--to 10.0.0.5:8080 app.exe")
        self.assertEqual(target, "http://10.0.0.5:8080")

    def test_keylog_alone_leaves_the_connection_untouched(self):
        target, keylog, argv = wiretap.parse("--keylog keys.log app.exe")
        self.assertIsNone(target)
        self.assertTrue(keylog.endswith("keys.log"))
        self.assertEqual(argv, ["app.exe"])

    def test_both_at_once(self):
        target, keylog, argv = wiretap.parse("--burp --keylog k.log app.exe")
        self.assertEqual(target, "http://127.0.0.1:8080")
        self.assertIsNotNone(keylog)
        self.assertEqual(argv, ["app.exe"])

    # -- the refusals ----------------------------------------------------

    def test_a_flag_is_never_read_as_a_value(self):
        """`--to --keylog app.exe` once produced the proxy address
        `http://--keylog`: no error, no keylog, traffic sent nowhere."""
        with self.assertRaises(ValueError):
            wiretap.parse("--to --keylog app.exe")

    def test_a_missing_value_is_refused_rather_than_guessed(self):
        """In `--keylog app.exe` there is no way to tell whether app.exe is
        the log file or the program, so neither reading is chosen."""
        with self.assertRaises(ValueError):
            wiretap.parse("--keylog")
        with self.assertRaises(ValueError):
            wiretap.parse("--to")


class RealChildTest(unittest.TestCase):
    """The only part that proves anything: a separate process, started by
    this code, whose traffic arrives somewhere we are listening."""

    def setUp(self):
        self.recorder = Recorder()

    def tearDown(self):
        self.recorder.close()

    def test_a_child_process_actually_routes_through_the_proxy(self):
        script = ("import urllib.request;"
                  "urllib.request.urlopen('http://example.com/hello',"
                  " timeout=5).read()")
        code = wiretap.run([sys.executable, "-c", script],
                           target=self.recorder.url)
        self.assertEqual(code, 0)
        self.assertTrue(
            any("example.com" in line for line in self.recorder.seen),
            self.recorder.seen)

    def test_the_child_really_sees_the_keylog_path(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "keys.log")
            out = subprocess.run(
                [sys.executable, "-c",
                 "import os; print(os.environ.get('SSLKEYLOGFILE', ''))"],
                env=wiretap.environment(os.environ, None, keylog=path),
                capture_output=True, timeout=60)
            self.assertEqual(out.stdout.decode().strip(), path)

    def test_a_program_that_is_not_there_says_so(self):
        code = wiretap.run(["no_such_program_here_12345"],
                           target=self.recorder.url)
        self.assertEqual(code, 127)

    def test_the_child_exit_code_comes_back(self):
        code = wiretap.run([sys.executable, "-c", "raise SystemExit(3)"],
                           target=self.recorder.url)
        self.assertEqual(code, 3)


class MutualTlsGuidanceTest(unittest.TestCase):
    """Client certificates are the one thing a proxy cannot fake.

    The server asks the client to prove it holds a private key. A proxy in
    the middle has no way to produce that proof unless it has the key, which
    is the whole point of asking. So it is not bypassed -- the certificate
    moves into the proxy, and if the key lives on a smart card or a TPM it
    cannot move at all.

    The failure without this note is opaque: a handshake alert and nothing
    else, which reads as the wiretap being broken rather than as the server
    doing exactly what it was configured to do.
    """

    def test_the_proxy_mode_says_where_the_certificate_goes(self):
        said = " ".join(wiretap.plan(target="http://127.0.0.1:8080"))
        self.assertIn("cannot be bypassed", said)
        self.assertIn("Client TLS", said)

    def test_it_says_the_other_mode_survives_this(self):
        said = " ".join(wiretap.plan(target="http://127.0.0.1:8080"))
        self.assertIn("--keylog needs no certificate", said)

    def test_the_note_is_absent_when_keylog_is_already_on(self):
        """Nothing to warn about: that mode has no certificate to present."""
        said = " ".join(wiretap.plan(target="http://127.0.0.1:8080",
                                     keylog="k.log"))
        self.assertNotIn("cannot be bypassed", said)

    def test_keylog_alone_says_where_to_point_wireshark(self):
        said = " ".join(wiretap.plan(keylog="k.log"))
        self.assertIn("Wireshark", said)
        self.assertNotIn("cannot be bypassed", said)


class WindowsPathTest(unittest.TestCase):
    """The path people actually type, which has a space in it.

    On Windows the split has to be non-posix, or `C:\tools\app.exe` loses
    its backslashes to escape handling. Non-posix leaves the quotes attached
    instead, and `"C:\Program Files\app.exe"` handed to CreateProcess with
    its quotes still on fails with "cannot find the file" -- which reads as a
    wrong path rather than as a quoting bug, and sends you looking in the
    wrong place.
    """

    def test_a_quoted_path_with_a_space_survives(self):
        _t, _k, argv = wiretap.parse(
            r'--to 127.0.0.1:9090 "C:\Program Files\MyApp\myapp.exe"')
        self.assertEqual(argv, [r"C:\Program Files\MyApp\myapp.exe"])

    def test_backslashes_are_not_eaten(self):
        r"""Raw strings on both sides.

        Written any other way, the escape in C:\tools becomes a real tab
        before the parser ever sees it, and the test then fails for a reason
        that has nothing to do with the code -- which is exactly what
        happened here the first time.
        """
        _t, _k, argv = wiretap.parse(r"--burp C:\tools\myapp.exe --flag")
        self.assertEqual(argv, [r"C:\tools\myapp.exe", "--flag"])

    def test_a_bare_name_is_left_for_the_path_search(self):
        """`notepad` should reach CreateProcess as `notepad`, so PATH is
        searched the same way a command prompt would."""
        _t, _k, argv = wiretap.parse("--burp notepad")
        self.assertEqual(argv, ["notepad"])

    def test_a_quoted_argument_of_the_target_is_unwrapped_too(self):
        _t, _k, argv = wiretap.parse('--burp app.exe --config "C:\a b\c.ini"')
        self.assertEqual(argv, ["app.exe", "--config", "C:\a b\c.ini"])

    def test_a_quoted_keylog_path_survives(self):
        _t, keylog, _a = wiretap.parse('--keylog "C:\a b\keys.log" app.exe')
        self.assertTrue(keylog.endswith("keys.log"))
        self.assertNotIn('"', keylog)


class WorkingDirectoryTest(unittest.TestCase):
    """Where the target thinks it is running from.

    Double-clicking a program starts it in its own folder, and plenty of
    desktop programs rely on that to find a config file or a DLL beside
    them. Launched from somewhere else they fail for that reason and it
    reads as the wiretap having broken the program, so a path with a folder
    in it is run from that folder.
    """

    def setUp(self):
        self.recorder = Recorder()
        self.folder = tempfile.mkdtemp()
        self.addCleanup(self.recorder.close)

    def _script(self, body):
        path = os.path.join(self.folder, "show.py")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    def test_the_folder_comes_from_the_program_being_launched(self):
        """argv[0] is the program, so that is what the folder is read from.

        The first version of this test passed the interpreter as argv[0] and
        the script after it, then expected the script's folder. It failed --
        correctly. `/wiretap python C:\\tools\\thing.py` launches python, and
        python's folder is the honest answer to where python starts.
        """
        program = os.path.join(self.folder, "myapp.exe")
        open(program, "w").close()
        self.assertEqual(wiretap.folder_for([program]), self.folder)
        self.assertEqual(wiretap.folder_for([program, "--flag"]), self.folder)

    def test_a_folder_that_is_not_there_is_not_invented(self):
        self.assertIsNone(
            wiretap.folder_for([os.path.join(self.folder, "gone", "app.exe")]))

    def test_a_real_child_lands_in_its_own_folder(self):
        script = self._script(
            "import os;open('landed_here.txt','w').write(os.getcwd())")
        code = wiretap.run([sys.executable, script], target=self.recorder.url,
                           cwd=wiretap.folder_for([script]))
        self.assertEqual(code, 0)
        self.assertTrue(
            os.path.exists(os.path.join(self.folder, "landed_here.txt")),
            os.listdir(self.folder))

    def test_an_explicit_cwd_still_wins(self):
        other = tempfile.mkdtemp()
        script = self._script(
            "import os;open('landed_here.txt','w').write(os.getcwd())")
        wiretap.run([sys.executable, script], target=self.recorder.url,
                    cwd=other)
        self.assertTrue(os.path.exists(os.path.join(other, "landed_here.txt")))
        self.assertFalse(
            os.path.exists(os.path.join(self.folder, "landed_here.txt")))

    def test_a_bare_name_leaves_the_directory_alone(self):
        """`notepad` has no folder in it, so nothing is assumed about one."""
        here = os.getcwd()
        code = wiretap.run(
            [sys.executable, "-c", "import os; print(os.getcwd())"],
            target=self.recorder.url)
        self.assertEqual(code, 0)
        self.assertEqual(os.getcwd(), here)


class WatcherTest(unittest.TestCase):
    """The honest half of "nothing is missed".

    Interception from outside a process cannot promise to catch everything;
    only a hook inside it can. What it can do is say what the program
    actually reached for, so anything the proxy never showed is a visible
    gap rather than silence. These check that the list is real -- found from
    the process tree and the connection table, not from anything the target
    was asked to announce.
    """

    def test_the_tree_starts_with_the_process_it_was_given(self):
        self.assertIn(os.getpid(), wiretap.process_tree(os.getpid()))

    def test_a_dead_process_yields_only_itself(self):
        self.assertEqual(wiretap.process_tree(999999), {999999})

    def test_listening_sockets_are_not_connections(self):
        """A server the program runs is not somewhere it reached for."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        found, _udp = wiretap.connections_of({os.getpid()})
        port = listener.getsockname()[1]
        self.assertNotIn("127.0.0.1:%d" % port, found)

    def test_a_live_connection_of_this_process_is_found(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        client = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(client.close)
        accepted, _ = listener.accept()
        self.addCleanup(accepted.close)
        found, _udp = wiretap.connections_of({os.getpid()})
        self.assertIn("127.0.0.1:%d" % port, found)


class ReportTest(unittest.TestCase):

    def test_nothing_seen_says_so_rather_than_implying_success(self):
        said = " ".join(wiretap.report([], probe=False))
        self.assertIn("no outbound connections", said)

    def test_it_names_every_address_and_says_what_to_compare_against(self):
        said = " ".join(wiretap.report(["10.0.0.5:443", "10.0.0.6:80"],
                                       probe=False))
        self.assertIn("10.0.0.5:443", said)
        self.assertIn("10.0.0.6:80", said)
        self.assertIn("HTTP history", said)

    def test_the_count_is_the_number_of_addresses(self):
        said = wiretap.report(["1.2.3.4:443"], probe=False)[0]
        self.assertIn("1 address", said)


class CertificateProbeTest(unittest.TestCase):
    """Whether the far end demands a client certificate, asked before the
    run rather than discovered as an unexplained handshake failure."""

    def test_an_unreachable_host_is_unknown_not_a_verdict(self):
        verdict, _why = wiretap.certificate_probe("no.such.host.invalid",
                                                  timeout=3)
        self.assertEqual(verdict, "?")

    def test_a_closed_port_is_unknown_not_a_verdict(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.close()
        verdict, _why = wiretap.certificate_probe("127.0.0.1", port, timeout=3)
        self.assertEqual(verdict, "?")

    def test_a_plain_server_that_is_not_tls_is_unknown(self):
        """Not "no". Nothing was learned about certificates here."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        verdict, _why = wiretap.certificate_probe(
            "127.0.0.1", listener.getsockname()[1], timeout=3)
        self.assertIn(verdict, ("?", "yes"))


class UdpBlindSpotTest(unittest.TestCase):
    """The gap the report used to hide from itself.

    netstat gives no remote address for a UDP socket, so a QUIC conversation
    leaves nothing in the TCP list. Without this the report looked clean
    while the whole exchange had gone past it over HTTP/3 -- which is worse
    than an empty report, because an empty one at least says nothing.
    """

    def test_it_is_said_before_the_addresses_not_after(self):
        said = wiretap.report(["1.2.3.4:443"], probe=False, udp=True)
        self.assertIn("UDP", said[0])

    def test_it_names_what_would_be_missed_and_what_to_do(self):
        said = " ".join(wiretap.report([], probe=False, udp=True))
        self.assertIn("QUIC", said)
        self.assertIn("HTTP/1.1", said)

    def test_nothing_is_said_when_no_udp_was_seen(self):
        said = " ".join(wiretap.report(["1.2.3.4:443"], probe=False))
        self.assertNotIn("QUIC", said)

    def test_loopback_udp_is_not_reported_as_going_anywhere(self):
        """A local DNS stub or an IPC socket is not the program leaving."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        self.addCleanup(sock.close)
        _found, udp = wiretap.connections_of({os.getpid()})
        self.assertFalse(udp)


if __name__ == "__main__":
    unittest.main()
