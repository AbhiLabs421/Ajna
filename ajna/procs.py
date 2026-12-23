"""Long-lived processes: start one, leave it running, read its output, stop it.

`shell` runs a command to completion, which is right for a build or a test run
and useless for a dev server. A server never finishes; waiting for it to is
how the shell tool used to hang the whole agent.

So a background job is started, registered, and left alone. Its output goes to
a file the agent can tail, and the whole process tree is killed on stop and
again when the session ends — because a server that outlives its session keeps
a port and the next run fails for no visible reason.

The piece that makes this usable rather than merely possible is `wait_for`:
start the server and block until it prints the line that means it is ready, or
until a deadline. Without it the agent has to guess how long to sleep, and it
guesses badly.
"""

import os
import subprocess
import tempfile
import threading
import time

MAX_JOBS = 12
LOG_TAIL_BYTES = 200000

_JOBS = {}
_LOCK = threading.Lock()
_COUNTER = [0]
_ATEXIT_REGISTERED = [False]


class Job:
    __slots__ = ("id", "command", "cwd", "proc", "log_path", "started",
                 "shell_kind")

    def __init__(self, job_id, command, cwd, proc, log_path, shell_kind):
        self.id = job_id
        self.command = command
        self.cwd = cwd
        self.proc = proc
        self.log_path = log_path
        self.started = time.time()
        self.shell_kind = shell_kind

    @property
    def running(self):
        return self.proc.poll() is None

    @property
    def code(self):
        return self.proc.poll()

    def uptime(self):
        return time.time() - self.started

    def read_log(self, tail_bytes=LOG_TAIL_BYTES):
        try:
            size = os.path.getsize(self.log_path)
            with open(self.log_path, "rb") as fh:
                if size > tail_bytes:
                    fh.seek(size - tail_bytes)
                    fh.readline()          # discard the half line
                blob = fh.read()
        except OSError:
            return ""
        return blob.decode("utf-8", "replace").replace("\r\n", "\n")

    def wait_for(self, needle, timeout):
        """Block until `needle` appears in the output, the job dies, or time runs out.

        Returns "ready", "exited" or "timeout".
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if needle and needle.lower() in self.read_log(20000).lower():
                return "ready"
            if not self.running:
                return "exited"
            time.sleep(0.15)
        return "timeout"

    def stop(self):
        from . import orphans
        from .tools.shell import kill_tree
        kill_tree(self.proc)
        orphans.forget(self.proc.pid)
        return self.proc.poll()


def start(command, cwd, env, argv):
    """Launch a command in the background. Returns a Job."""
    _register_atexit()
    with _LOCK:
        live = [j for j in _JOBS.values() if j.running]
        if len(live) >= MAX_JOBS:
            raise RuntimeError(
                "%d background jobs are already running; stop one first"
                % len(live))
        _COUNTER[0] += 1
        job_id = "job%d" % _COUNTER[0]

    handle, log_path = tempfile.mkstemp(prefix="ajna-%s-" % job_id, suffix=".log")
    log = os.fdopen(handle, "wb")

    kwargs = {"cwd": cwd, "env": env, "stdout": log, "stderr": subprocess.STDOUT,
              "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(argv, **kwargs)
    finally:
        log.close()   # the child holds its own handle

    job = Job(job_id, command, cwd, proc, log_path, "")
    with _LOCK:
        _JOBS[job_id] = job

    # Written to disk as well as memory, because atexit does not run when
    # ajna is killed rather than exiting -- see orphans.py.
    from . import orphans
    orphans.record(proc.pid, command)
    return job


def get(job_id):
    return _JOBS.get(job_id)


def listing():
    with _LOCK:
        return list(_JOBS.values())


def stop_all():
    """Kill everything this session started. Registered with atexit."""
    stopped = 0
    for job in listing():
        if job.running:
            try:
                job.stop()
                stopped += 1
            except Exception:
                pass
        try:
            os.remove(job.log_path)
        except OSError:
            pass

    from . import orphans
    orphans.forget_all()
    return stopped


def clear():
    """Stop everything and forget it. For tests, and for /clear."""
    stop_all()
    with _LOCK:
        _JOBS.clear()


def reap():
    """Forget jobs that have exited and whose output has been read."""
    with _LOCK:
        for job_id in [j.id for j in _JOBS.values() if not j.running]:
            job = _JOBS[job_id]
            if job.uptime() > 3600:
                _JOBS.pop(job_id, None)
                try:
                    os.remove(job.log_path)
                except OSError:
                    pass


def _register_atexit():
    if _ATEXIT_REGISTERED[0]:
        return
    import atexit
    atexit.register(stop_all)
    _ATEXIT_REGISTERED[0] = True
