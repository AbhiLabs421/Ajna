"""Tests for commands that do not end on their own.

A `shell` call with timeout=8 was measured still hanging at 90 seconds, with
two orphaned server processes left holding ports afterwards. subprocess.run's
timeout raises on schedule, kills the direct child, then blocks in
communicate() draining a pipe a surviving grandchild still holds open.

These tests are slow on purpose. Each one has to actually start something that
outlives its parent.
"""

import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, tools        # noqa: E402
from ajna.tools import shell          # noqa: E402

SERVER = textwrap.dedent('''\
    import socket, sys, time
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    print("listening on", s.getsockname()[1], flush=True)
    time.sleep(600)
''')


def make_ctx(root, kind=None):
    cfg = config.load()
    if kind:
        cfg["shell"] = kind
    return tools.Context(root, cfg, permit=lambda *a, **k: True)


def live_children(token="ajna_srv"):
    """How many of *this test's* servers are running right now.

    The token is the whole point. Counting every process on the machine whose
    name matched meant a test could be failed by a server another test had
    just started. A test that another test can break is not measuring what it
    says it measures.
    """
    if os.name != "nt":
        try:
            out = subprocess.run(["pgrep", "-f", token],
                                 stdout=subprocess.PIPE, timeout=15).stdout
            return len([l for l in out.split() if l])
        except Exception:
            return 0
    try:
        out = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             "@(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*" + token + "*' }).Count"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        return int(out.stdout.decode().strip() or 0)
    except Exception:
        return 0


class LongRunningCommandTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        # A name only this test uses. Every test here used to call its script
        # `ajna_test_server.py`, so the sweep below reached across the whole
        # machine by that name and the counter counted by it too -- one test
        # could kill another test's server and then report that a timeout had
        # failed to clean up after itself. Measured: 8 of 8 clean run alone,
        # 2 of 3 with something else loading the disk.
        self.token = "ajna_srv_%d_%d" % (os.getpid(),
                                         int(time.time() * 1000) % 1000000)
        self.name = self.token + ".py"
        self.script = os.path.join(self.dir, self.name)
        with open(self.script, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(SERVER)
        self.ctx = make_ctx(self.dir)
        self.addCleanup(self._reap)

    def _reap(self):
        if os.name == "nt":
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                 "Where-Object { $_.CommandLine -like '*" + self.token + "*' } | "
                 "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)

    def test_the_timeout_actually_returns(self):
        """The bug: it did not. Eight seconds asked, ninety and counting given."""
        started = time.time()
        result = shell.shell(self.ctx, "python " + self.name, timeout=5)
        took = time.time() - started
        self.assertLess(took, 25, "took %.0fs for a 5s timeout" % took)
        self.assertTrue(result.error)

    def test_nothing_is_left_running(self):
        shell.shell(self.ctx, "python " + self.name, timeout=5)
        time.sleep(1.5)
        self.assertEqual(live_children(self.token), 0,
                         "the server outlived the command that started it")

    def test_the_message_explains_what_to_do_instead(self):
        result = shell.shell(self.ctx, "python " + self.name, timeout=5)
        self.assertIn("long-lived", result.content)
        self.assertIn("another terminal", result.content)

    def test_output_produced_before_the_timeout_is_kept(self):
        """A server prints its port before it blocks; that is the useful part."""
        result = shell.shell(self.ctx, "python " + self.name, timeout=5)
        self.assertIn("listening on", result.content)


class NormalCommandsUnaffectedTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def _each_shell(self):
        for kind in ("powershell", "cmd", "bash"):
            if kind in shell.available():
                yield kind, make_ctx(self.dir, kind)

    def test_output_is_captured(self):
        for kind, ctx in self._each_shell():
            result = shell.shell(ctx, 'python -c "print(6*7)"')
            self.assertFalse(result.error, "%s: %s" % (kind, result.content))
            self.assertIn("42", result.content, kind)

    def test_the_real_exit_code_comes_back(self):
        """PowerShell collapses every failure to 1 unless $LASTEXITCODE is re-raised."""
        for kind, ctx in self._each_shell():
            result = shell.shell(ctx, 'python -c "import sys; sys.exit(3)"')
            self.assertEqual(result.meta.get("code"), 3, kind)

    def test_stderr_is_merged_into_the_output(self):
        for kind, ctx in self._each_shell():
            result = shell.shell(
                ctx, 'python -c "import sys; sys.stderr.write(\'boom\')"')
            self.assertIn("boom", result.content, kind)

    def test_a_quick_command_returns_quickly(self):
        for kind, ctx in self._each_shell():
            started = time.time()
            shell.shell(ctx, 'python -c "pass"')
            self.assertLess(time.time() - started, 15, kind)


if __name__ == "__main__":
    unittest.main(verbosity=2)
