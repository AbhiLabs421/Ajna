"""Servers left behind by a session that was killed rather than closed.

`procs.stop_all` runs at exit. Nothing runs after `taskkill /F`, so the
server keeps its port and the next run fails for no visible reason. These
tests build that situation for real: start a job, kill its ajna the way a
crash would, and check the next startup reclaims it.

The other half is the guard. Killing by pid alone would eventually kill a
stranger that inherited the number, which is a far worse bug than a leaked
port -- so there are tests that the sweep declines to kill.
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, orphans      # noqa: E402


def alive(pid):
    """Ask the OS directly, not through orphans -- that is what is on trial."""
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
            capture_output=True, text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def sleeper(seconds=60):
    kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(%d)" % seconds],
        **kwargs)


def first_line(proc, timeout=30):
    """Read one line, or give up.

    A bare `proc.stdout.readline()` has no deadline, and ajna's own
    `testcheck` flags it for that reason -- correctly: the first draft of
    this file put `proc.stdout.read()` inside an assertion's failure message,
    where it was evaluated eagerly and blocked for the driver's full lifetime.
    The test then failed for a reason that had nothing to do with the code.
    """
    import threading

    box = []
    reader = threading.Thread(target=lambda: box.append(proc.stdout.readline()))
    reader.daemon = True
    reader.start()
    reader.join(timeout)
    return box[0].strip() if box else ""


def reap(proc):
    """Kill a helper process and collect it.

    Collecting matters as much as killing. An unwaited Popen prints a
    ResourceWarning at interpreter shutdown, and a suite that prints noise on
    every clean run is a suite whose real failures are harder to see.
    """
    hard_kill(proc.pid)
    try:
        proc.wait(timeout=10)
    except Exception:
        pass
    for stream in (proc.stdout, proc.stderr, proc.stdin):
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


def hard_kill(pid):
    """Cleanup: take the whole tree, leave nothing behind."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        import signal
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def crash(pid):
    """Kill one process and nothing else, the way a crash does.

    Deliberately not `taskkill /T`. The tree-killing form takes the job down
    with its parent, which is the opposite of the situation under test -- the
    first draft used it and the test failed saying the premise did not hold,
    which was true and was the test's own fault.
    """
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                       capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        import signal
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


class Isolated(unittest.TestCase):
    """Never touch the real ~/.ajna/jobs: the user may have live sessions."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.previous = config.HOME_DIR
        config.HOME_DIR = self.home
        self.addCleanup(self._restore)

    def _restore(self):
        config.HOME_DIR = self.previous
        import shutil
        shutil.rmtree(self.home, ignore_errors=True)


class CreationTimeTest(Isolated):
    def test_a_live_process_has_one(self):
        proc = sleeper()
        self.addCleanup(reap, proc)
        self.assertIsNotNone(orphans.creation_time(proc.pid))

    def test_a_dead_process_has_none_even_while_its_handle_is_held(self):
        """The bug this file exists for.

        Windows keeps a terminated process addressable while anything holds
        a handle to it, and a parent holding a Popen does. Asking only
        whether OpenProcess succeeds says the process is alive, so the sweep
        concluded a killed session was still running and never swept.
        """
        proc = sleeper(seconds=0)
        pid = proc.pid
        proc.wait(timeout=30)
        deadline = time.time() + 10
        while time.time() < deadline and orphans.creation_time(pid) is not None:
            time.sleep(0.2)
        self.assertIsNone(orphans.creation_time(pid),
                          "a dead process reported a creation time; "
                          "proc object still held: %r" % (proc,))

    def test_a_pid_that_never_existed_has_none(self):
        self.assertIsNone(orphans.creation_time(0))
        self.assertIsNone(orphans.creation_time(-1))


class RecordTest(Isolated):
    def test_record_then_forget(self):
        proc = sleeper()
        self.addCleanup(reap, proc)
        orphans.record(proc.pid, "a server")
        directory = os.path.join(self.home, "jobs")
        self.assertEqual(len(os.listdir(directory)), 1)
        orphans.forget(proc.pid)
        self.assertEqual(os.listdir(directory), [])

    def test_forget_all_removes_the_file(self):
        proc = sleeper()
        self.addCleanup(reap, proc)
        orphans.record(proc.pid, "a server")
        orphans.forget_all()
        self.assertEqual(os.listdir(os.path.join(self.home, "jobs")), [])

    def test_a_command_with_tabs_does_not_corrupt_the_file(self):
        proc = sleeper()
        self.addCleanup(reap, proc)
        orphans.record(proc.pid, "npm\trun\tdev\nwith a newline")
        path = os.path.join(self.home, "jobs", os.listdir(
            os.path.join(self.home, "jobs"))[0])
        with open(path, encoding="utf-8") as fh:
            lines = [line for line in fh if line.strip()]
        self.assertEqual(len(lines), 1, "the record spread over %d lines"
                         % len(lines))


class SweepTest(Isolated):
    def test_an_empty_directory_sweeps_nothing(self):
        self.assertEqual(orphans.sweep(), [])

    def test_our_own_file_is_never_swept(self):
        proc = sleeper()
        self.addCleanup(reap, proc)
        orphans.record(proc.pid, "our own job")
        self.assertEqual(orphans.sweep(), [])
        self.assertTrue(alive(proc.pid), "the sweep killed this session's job")

    def test_a_live_session_is_left_alone(self):
        """A second ajna running alongside must not have its servers killed."""
        other = sleeper()               # stands in for the other ajna
        job = sleeper()
        self.addCleanup(reap, other)
        self.addCleanup(reap, job)
        directory = os.path.join(self.home, "jobs")
        os.makedirs(directory, exist_ok=True)
        name = "%d-%d.jobs" % (other.pid, orphans.creation_time(other.pid))
        with open(os.path.join(directory, name), "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write("%d\t%d\tthe other session's server\n"
                     % (job.pid, orphans.creation_time(job.pid)))

        self.assertEqual(orphans.sweep(), [])
        self.assertTrue(alive(job.pid),
                        "a running session's server was killed")

    def test_it_refuses_to_kill_on_a_pid_alone(self):
        """A stale record whose pid has been reused must not be acted on.

        This is the reason the file stores a creation time at all. The
        record below names a live process with the wrong stamp, which is
        exactly what pid reuse looks like from the outside.
        """
        victim = sleeper()
        self.addCleanup(reap, victim)
        directory = os.path.join(self.home, "jobs")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "999999-1.jobs"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write("%d\t1\tsomething that is not ours\n" % victim.pid)

        killed = orphans.sweep()
        self.assertEqual(killed, [])
        self.assertTrue(alive(victim.pid),
                        "the sweep killed a process it could not identify")

    def test_a_malformed_file_is_ignored_not_crashed_on(self):
        directory = os.path.join(self.home, "jobs")
        os.makedirs(directory, exist_ok=True)
        for name, body in (("not-a-record.txt", "junk"),
                           ("x-y.jobs", "junk"),
                           ("5-5.jobs", "no tabs here\n\n\t\t\n")):
            with open(os.path.join(directory, name), "w",
                      encoding="utf-8") as fh:
                fh.write(body)
        self.assertEqual(orphans.sweep(), [])


class EndToEndTest(Isolated):
    def test_a_killed_session_leaves_a_job_that_the_next_run_reclaims(self):
        """The whole point, built for real rather than simulated."""
        from ajna import procs

        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        driver = os.path.join(self.home, "driver.py")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(driver, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(
                "import os, sys, time\n"
                "sys.path.insert(0, %r)\n"
                "from ajna import config, procs\n"
                "config.HOME_DIR = %r\n"
                "argv = [sys.executable, '-c', 'import time; time.sleep(120)']\n"
                "job = procs.start('the abandoned job', os.getcwd(),\n"
                "                  os.environ.copy(), argv)\n"
                "print(job.proc.pid, flush=True)\n"
                "time.sleep(120)\n" % (root, self.home))

        child = subprocess.Popen([sys.executable, driver],
                                 stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, **kwargs)
        self.addCleanup(reap, child)
        line = first_line(child)
        self.assertTrue(line.isdigit(), "driver did not start: %r" % line)
        job_pid = int(line)
        self.addCleanup(hard_kill, job_pid)

        self.assertTrue(alive(job_pid))
        crash(child.pid)                     # no atexit, no cleanup

        deadline = time.time() + 10
        while time.time() < deadline and alive(child.pid):
            time.sleep(0.2)
        self.assertTrue(alive(job_pid),
                        "the premise failed: the job died with its parent, "
                        "so there is nothing here to reclaim")

        killed = orphans.sweep()
        self.assertEqual(killed, ["the abandoned job"])

        deadline = time.time() + 10
        while time.time() < deadline and alive(job_pid):
            time.sleep(0.2)
        self.assertFalse(alive(job_pid), "the sweep did not stop the job")
        self.assertEqual(os.listdir(os.path.join(self.home, "jobs")), [])
        del procs


class NoticeTest(Isolated):
    """What ajna says on its own initiative must not land in -p output."""

    def test_the_notice_goes_to_stderr_not_stdout(self):
        import io as _io
        from ajna import ui

        stdout, stderr = _io.StringIO(), _io.StringIO()
        previous = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = stdout, stderr
        try:
            ui.note("stopped a server")
        finally:
            sys.stdout, sys.stderr = previous
        self.assertIn("stopped a server", stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "",
                         "the notice would corrupt `ajna -p ... > out.txt`")


if __name__ == "__main__":
    unittest.main(verbosity=2)
