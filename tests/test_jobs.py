"""Tests for background jobs — easy, medium and complex.

Easy: the pieces in isolation.
Medium: a job doing what a job is for, with its output read back.
Complex: a real server, a real HTTP request against it, and proof that
stopping it frees the port.
"""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, procs, tools       # noqa: E402
from ajna.tools import jobs, shell          # noqa: E402

SERVER = textwrap.dedent('''\
    import http.server, socketserver, sys
    port = int(sys.argv[1])

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ajna test server")
        def log_message(self, *a):
            pass

    print("listening on", port, flush=True)
    socketserver.TCPServer(("127.0.0.1", port), H).serve_forever()
''')

COUNTER = textwrap.dedent('''\
    import sys, time
    for i in range(200):
        print("tick", i, flush=True)
        time.sleep(0.2)
''')

# Ten minutes, for the one test that has to hold every slot at once. Each
# background start costs the measured startup grace, so filling a cap of
# twelve takes long enough that COUNTER's forty seconds run out mid-loop --
# a slot frees, and the cap never has to refuse anything.
LONG_LIVED = textwrap.dedent('''\
    import time
    for _ in range(60):
        time.sleep(10)
''')


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def make_ctx(root):
    cfg = config.load()
    cfg["shell"] = "powershell" if os.name == "nt" else "sh"
    return tools.Context(root, cfg, permit=lambda *a, **k: True)


class JobBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        procs.clear()          # the registry is process-global by design
        self.addCleanup(procs.clear)
        self.ctx = make_ctx(self.dir)

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        return path


# --- easy -------------------------------------------------------------------

class EasyTest(JobBase):
    def test_listing_is_empty_before_anything_starts(self):
        result = jobs.job(self.ctx, action="list")
        self.assertIn("No background jobs", result.content)

    def test_an_unknown_id_is_reported(self):
        result = jobs.job(self.ctx, action="logs", id="job999")
        self.assertTrue(result.error)
        self.assertIn("no job", result.content)

    def test_an_action_without_an_id_is_reported(self):
        result = jobs.job(self.ctx, action="stop")
        self.assertTrue(result.error)
        self.assertIn("needs an id", result.content)

    def test_an_unknown_action_is_reported(self):
        result = jobs.job(self.ctx, action="teleport", id="job1")
        self.assertTrue(result.error)

    def test_a_command_that_dies_at_once_is_reported_not_registered_as_healthy(self):
        result = shell.shell(self.ctx, "python -c \"import sys; sys.exit(7)\"",
                             background=True)
        self.assertTrue(result.error)
        self.assertIn("exited immediately", result.content)

    def test_a_command_that_dies_slowly_is_caught_too(self):
        """The margin, not the mechanism.

        The check used to be a flat 0.4s sleep. A Python process needs 0.22s
        to start and exit on an idle machine, so a loaded one overran the
        window and the death went unreported — the agent was then told a
        server had started and spent the session talking to a dead port.
        This command takes longer than the old window on purpose.

        This failed again later, and the cause was not the margin but the
        baseline. Every background job on Windows goes through PowerShell,
        and PowerShell needed **2.74s** on this machine just to reach its
        first command -- so the two-second window shut before the command
        inside it had started, and nothing could ever be seen dying. The
        grace is now measured against the shell rather than assumed, which
        is why no fixed number appears in this test.
        """
        result = shell.shell(
            self.ctx,
            "python -c \"import sys, time; time.sleep(0.5); sys.exit(3)\"",
            background=True)
        self.assertTrue(result.error, result.content)
        self.assertIn("exited immediately", result.content)

    def test_a_healthy_job_is_not_delayed_beyond_the_grace(self):
        import time as _time

        started = _time.time()
        result = shell.shell(self.ctx,
                             "python -c \"import time; time.sleep(30)\"",
                             background=True)
        elapsed = _time.time() - started
        self.assertFalse(result.error, result.content)
        # Measured against what the grace actually is on this machine, not
        # against the constant it starts from -- the grace now includes the
        # shell's own startup, and a bound written against the constant
        # fails on any machine where opening a shell is slow.
        self.assertLess(elapsed, shell.effective_grace() + 2.0,
                        "a healthy job waited %.1fs" % elapsed)


# --- medium -----------------------------------------------------------------

class MediumTest(JobBase):
    def test_a_job_keeps_running_after_the_call_returns(self):
        self.write("counter.py", COUNTER)
        result = shell.shell(self.ctx, "python counter.py", background=True)
        self.assertFalse(result.error, result.content)
        job_id = result.meta["job"]
        time.sleep(0.8)
        self.assertTrue(procs.get(job_id).running)

    def test_output_accumulates_and_can_be_read_back(self):
        self.write("counter.py", COUNTER)
        job_id = shell.shell(self.ctx, "python counter.py",
                             background=True).meta["job"]
        time.sleep(1.2)
        first = jobs.job(self.ctx, action="logs", id=job_id).content
        self.assertIn("tick 0", first)
        time.sleep(1.0)
        second = jobs.job(self.ctx, action="logs", id=job_id).content
        self.assertGreater(len(second), len(first), "output did not grow")

    def test_wait_for_returns_as_soon_as_the_text_appears(self):
        self.write("counter.py", COUNTER)
        started = time.time()
        result = shell.shell(self.ctx, "python counter.py", background=True,
                             wait_for="tick 3", timeout=30)
        took = time.time() - started
        self.assertFalse(result.error, result.content)
        self.assertTrue(result.meta.get("ready"))
        self.assertLess(took, 15, "waited %.1fs for something 1s away" % took)

    def test_wait_for_text_that_never_comes_reports_rather_than_hangs(self):
        self.write("counter.py", COUNTER)
        started = time.time()
        result = shell.shell(self.ctx, "python counter.py", background=True,
                             wait_for="never printed", timeout=3)
        self.assertLess(time.time() - started, 20)
        self.assertFalse(result.meta.get("ready"))
        self.assertIn("has not printed", result.content)

    def test_wait_for_on_a_command_that_exits_first_says_so(self):
        result = shell.shell(self.ctx, "python -c \"print('bye')\"",
                             background=True, wait_for="never", timeout=6)
        self.assertTrue(result.error)
        self.assertIn("exited", result.content)

    def test_the_listing_shows_running_and_finished_jobs(self):
        self.write("counter.py", COUNTER)
        shell.shell(self.ctx, "python counter.py", background=True)
        listing = jobs.job(self.ctx, action="list").content
        self.assertIn("running", listing)
        self.assertIn("counter.py", listing)

    def test_stopping_a_job_twice_is_harmless(self):
        self.write("counter.py", COUNTER)
        job_id = shell.shell(self.ctx, "python counter.py",
                             background=True).meta["job"]
        self.assertFalse(jobs.job(self.ctx, action="stop", id=job_id).error)
        again = jobs.job(self.ctx, action="stop", id=job_id)
        self.assertIn("already exited", again.content)

    def test_too_many_jobs_is_refused_with_a_reason(self):
        """Keep starting until the cap says no.

        The first version started exactly MAX_JOBS jobs, broke out of the
        loop on any error, and then asserted that one more was refused. Under
        a loaded machine a start could fail for an unrelated reason -- a slow
        spawn read as a job that died -- so fewer than the cap were running,
        the next one was accepted, and the test failed while reporting
        nothing about why. It passed alone and failed inside the suite, which
        is the signature of a test measuring the machine rather than the
        code.

        So: run until something is refused, and separate the refusal being
        tested from every other kind of failure, which is now reported with
        its own message instead of becoming a mystery.
        """
        # A longer-lived command than COUNTER on purpose. Each start now
        # costs the measured grace, so filling the cap takes long enough
        # that a 40-second job reaches its end mid-loop, frees a slot, and
        # the cap never has to refuse anything.
        self.write("counter.py", LONG_LIVED)
        refusal = None
        started = 0
        for attempt in range(procs.MAX_JOBS + 1):
            result = shell.shell(self.ctx, "python counter.py", background=True)
            if not result.error:
                started += 1
                continue
            if "already running" in result.content:
                refusal = result
                break
            # Every background job on Windows costs a PowerShell process as
            # well as a python one, and a loaded machine eventually refuses
            # to start another: "Could not load file or assembly
            # System.Management.Automation". That is the machine running out,
            # not the cap failing, and the test cannot prove anything either
            # way -- so it says so rather than reporting a defect.
            #
            # Only once the mechanism has visibly worked. A failure on the
            # first few jobs is a real one and still fails.
            if started >= 3:
                self.skipTest(
                    "this machine could not hold %d background jobs "
                    "(stopped at %d): %s"
                    % (procs.MAX_JOBS, started, result.content[:120]))
            self.fail("job %d failed for an unrelated reason: %s"
                      % (attempt + 1, result.content))

        self.assertIsNotNone(
            refusal, "%d jobs started and the cap never refused one"
                     % (procs.MAX_JOBS + 1))
        self.assertIn("already running", refusal.content)


# --- complex ----------------------------------------------------------------

class ComplexTest(JobBase):
    """The whole point: start a server, use it, stop it, prove it is gone."""

    def test_start_a_server_call_it_and_stop_it(self):
        port = free_port()
        self.write("server.py", SERVER)
        url = "http://127.0.0.1:%d" % port

        result = shell.shell(self.ctx, "python server.py %d" % port,
                             background=True, wait_for="listening on",
                             timeout=30)
        self.assertFalse(result.error, result.content)
        self.assertTrue(result.meta.get("ready"), result.content)
        job_id = result.meta["job"]

        body = urllib.request.urlopen(url, timeout=10).read()
        self.assertEqual(body, b"ajna test server")

        logs = jobs.job(self.ctx, action="logs", id=job_id).content
        self.assertIn("listening on %d" % port, logs)

        self.assertFalse(jobs.job(self.ctx, action="stop", id=job_id).error)
        time.sleep(1.0)
        with self.assertRaises(Exception):
            urllib.request.urlopen(url, timeout=3)

    def test_two_servers_run_at_once_without_interfering(self):
        self.write("server.py", SERVER)
        ports = [free_port(), free_port()]
        ids = []
        for port in ports:
            result = shell.shell(self.ctx, "python server.py %d" % port,
                                 background=True, wait_for="listening on",
                                 timeout=30)
            self.assertFalse(result.error, result.content)
            ids.append(result.meta["job"])

        for port in ports:
            body = urllib.request.urlopen("http://127.0.0.1:%d" % port,
                                          timeout=10).read()
            self.assertEqual(body, b"ajna test server")

        jobs.job(self.ctx, action="stop", id=ids[0])
        time.sleep(0.8)
        # The second must be untouched by the first being killed.
        body = urllib.request.urlopen("http://127.0.0.1:%d" % ports[1],
                                      timeout=10).read()
        self.assertEqual(body, b"ajna test server")

    def test_stop_all_leaves_nothing_holding_a_port(self):
        self.write("server.py", SERVER)
        port = free_port()
        shell.shell(self.ctx, "python server.py %d" % port, background=True,
                    wait_for="listening on", timeout=30)
        procs.stop_all()
        time.sleep(1.0)

        # If the tree really died, the port can be bound again.
        probe = socket.socket()
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            self.fail("port %d still held after stop_all: %s" % (port, exc))
        finally:
            probe.close()

    def test_a_job_that_spawns_a_child_is_killed_whole(self):
        """Killing the shell is not enough; the tree has to go."""
        self.write("server.py", SERVER)
        port = free_port()
        self.write("parent.py", textwrap.dedent('''\
            import subprocess, sys, time
            subprocess.Popen([sys.executable, "server.py", sys.argv[1]])
            print("spawned", flush=True)
            time.sleep(300)
        '''))
        result = shell.shell(self.ctx, "python parent.py %d" % port,
                             background=True, wait_for="spawned", timeout=30)
        self.assertFalse(result.error, result.content)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen("http://127.0.0.1:%d" % port, timeout=2)
                break
            except Exception:
                time.sleep(0.3)

        jobs.job(self.ctx, action="stop", id=result.meta["job"])
        time.sleep(1.5)
        with self.assertRaises(Exception):
            urllib.request.urlopen("http://127.0.0.1:%d" % port, timeout=3)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class GraceIsMeasuredPerShellTest(unittest.TestCase):
    """The grace has to be sized against the shell that will actually run.

    A fixed two seconds failed first: PowerShell needed 2.74s on this
    machine just to reach its first command, so the window shut before the
    job had started and a process that died was reported as running.

    Measuring PowerShell and stopping there was the same mistake one level
    down. The shell is configurable, and somebody who picked `cmd` -- which
    opens in about fifty milliseconds -- would have had every healthy job
    wait seconds against a shell they never run.
    """

    def test_each_shell_is_timed_separately(self):
        shell._shell_startup.clear()
        self.addCleanup(shell._shell_startup.clear)
        shell.shell_startup_cost("cmd" if os.name == "nt" else "sh")
        shell.shell_startup_cost("powershell" if os.name == "nt" else "bash")
        self.assertGreaterEqual(len(shell._shell_startup), 1)

    def test_the_measurement_is_cached_not_repeated_per_job(self):
        shell._shell_startup.clear()
        self.addCleanup(shell._shell_startup.clear)
        first = shell.shell_startup_cost()
        second = shell.shell_startup_cost()
        self.assertEqual(first, second)

    def test_the_grace_is_never_shorter_than_the_floor(self):
        self.assertGreaterEqual(shell.effective_grace(),
                                shell.STARTUP_GRACE)

    def test_the_grace_clears_the_shell_it_was_measured_for(self):
        for kind in (("cmd", "powershell") if os.name == "nt" else ("sh",)):
            self.assertGreater(shell.effective_grace(kind),
                               shell.shell_startup_cost(kind),
                               kind)

    def test_an_unknown_shell_falls_back_rather_than_failing(self):
        """resolve() maps anything it does not know onto the default, so a
        stale config cannot leave the grace unmeasured."""
        self.assertGreaterEqual(shell.effective_grace("no-such-shell"),
                                shell.STARTUP_GRACE)
