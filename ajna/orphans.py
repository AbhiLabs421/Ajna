"""Jobs that outlive the session that started them.

`procs.stop_all` is registered with atexit, which covers a clean quit and
Ctrl-C. It does not run when ajna is killed outright -- `taskkill /F`, a
crash, an outer timeout that loses patience. The server then keeps its port
and the next run fails for no visible reason, which is the exact failure
`procs.py` sets out to prevent.

That it was still possible was not found by reading the code. A stray
`shortn.py serve` turned up in the process list long after the session that
started it had gone, and a probe confirmed the mechanism: a job started, its
ajna killed with `taskkill /F`, the server still listening three seconds
later.

So every job is also written to a small file under `~/.ajna/jobs`, named for
the ajna process that owns it. On startup ajna reads those files; any whose
owner is no longer alive has its processes killed and its file removed.

A process is identified by `(pid, creation time)`, never by pid alone. Both
Windows and Linux reuse pids, and killing a stranger that happened to inherit
the number is a far worse bug than the one being fixed here. The creation
time comes from `GetProcessTimes` via ctypes on Windows and from field 22 of
`/proc/<pid>/stat` on Linux -- both stdlib, both exact. Where neither is
available the sweep does nothing at all, which is the right way to fail: a
leaked port costs a confusing error, a wrong kill costs someone's work.
"""

import os
import subprocess
import time

DIRNAME = "jobs"
SEPARATOR = "\t"


def _directory():
    from .config import HOME_DIR

    path = os.path.join(HOME_DIR, DIRNAME)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return None
    return path


# --------------------------------------------------------------------------
# Identity


QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0
STILL_ACTIVE = 259


def _creation_time_windows(pid):
    """The creation time of a *running* process, or None.

    "Running" has to be tested, not assumed. Windows keeps a terminated
    process addressable for as long as anything holds a handle to it, and a
    parent holding a `Popen` does exactly that -- so `OpenProcess` succeeds
    on a process that died minutes ago and `GetProcessTimes` cheerfully
    returns its creation time. The first version of this file believed that
    and concluded a killed session was still running, which meant the sweep
    it exists to perform never happened.

    `WaitForSingleObject` with a zero timeout is the unambiguous answer: a
    process object is signalled exactly when the process has exited.
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                     wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    synchronised = True
    handle = kernel32.OpenProcess(
        QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
    if not handle:
        synchronised = False
        handle = kernel32.OpenProcess(QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None

    try:
        if synchronised:
            if kernel32.WaitForSingleObject(handle, 0) == WAIT_OBJECT_0:
                return None                     # signalled means exited
        else:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            if code.value != STILL_ACTIVE:
                return None

        creation = wintypes.FILETIME()
        exited = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        ok = kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exited),
            ctypes.byref(kernel), ctypes.byref(user))
        if not ok:
            return None
        return (creation.dwHighDateTime << 32) | creation.dwLowDateTime
    finally:
        kernel32.CloseHandle(handle)


def _creation_time_linux(pid):
    try:
        with open("/proc/%d/stat" % pid, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    # The command name can contain spaces and brackets, so split after it.
    close = data.rfind(b")")
    if close < 0:
        return None
    fields = data[close + 2:].split()
    if len(fields) < 20:
        return None
    if fields[0] == b"Z":
        return None                  # reaped-but-not-collected is not running
    try:
        return int(fields[19])       # starttime, field 22 overall
    except ValueError:
        return None


def creation_time(pid):
    """A number that changes when the pid is reused, or None if unknowable."""
    if pid is None or pid <= 0:
        return None
    try:
        if os.name == "nt":
            return _creation_time_windows(pid)
        return _creation_time_linux(pid)
    except Exception:
        return None


def _is(pid, stamp):
    """True only if `pid` is still the process that produced `stamp`."""
    if stamp is None:
        return False
    now = creation_time(pid)
    return now is not None and now == stamp


# --------------------------------------------------------------------------
# The per-session file


def _own_name():
    pid = os.getpid()
    stamp = creation_time(pid)
    if stamp is None:
        return None
    return "%d-%d.jobs" % (pid, stamp)


def _own_path():
    directory = _directory()
    name = _own_name()
    if not directory or not name:
        return None
    return os.path.join(directory, name)


def _read(path):
    """Parse a record file into [(pid, stamp, command)]."""
    rows = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.rstrip("\n").split(SEPARATOR)
                if len(parts) < 3:
                    continue
                try:
                    rows.append((int(parts[0]), int(parts[1]), parts[2]))
                except ValueError:
                    continue
    except OSError:
        return []
    return rows


def _write(path, rows):
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            for pid, stamp, command in rows:
                fh.write("%d%s%d%s%s\n"
                         % (pid, SEPARATOR, stamp, SEPARATOR,
                            command.replace("\t", " ").replace("\n", " ")))
    except OSError:
        pass


def record(pid, command):
    """Note that this session started `pid`, so a later run can clean it up."""
    path = _own_path()
    stamp = creation_time(pid)
    if not path or stamp is None:
        return
    rows = [r for r in _read(path) if r[0] != pid]
    rows.append((pid, stamp, command))
    _write(path, rows)


def forget(pid):
    """Drop a pid this session has stopped itself."""
    path = _own_path()
    if not path or not os.path.exists(path):
        return
    rows = [r for r in _read(path) if r[0] != pid]
    if rows:
        _write(path, rows)
    else:
        try:
            os.remove(path)
        except OSError:
            pass


def forget_all():
    """Called from stop_all: this session has cleaned up after itself."""
    path = _own_path()
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


# --------------------------------------------------------------------------
# The sweep


def _kill(pid):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return
    import signal

    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return
    time.sleep(0.2)
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except OSError:
        pass


def _owner_of(filename):
    """(pid, stamp) from a record file's name, or None if it is not one."""
    if not filename.endswith(".jobs"):
        return None
    stem = filename[:-5]
    pid, _, stamp = stem.partition("-")
    try:
        return int(pid), int(stamp)
    except ValueError:
        return None


def sweep():
    """Kill jobs left behind by ajna sessions that are gone.

    Returns the commands killed, so the caller can say so rather than
    reaching into someone's process list silently.
    """
    directory = _directory()
    if not directory:
        return []

    # Listed before anything else: on the overwhelmingly common startup the
    # directory is empty, and this must not cost more than one syscall. The
    # ctypes load below is small but startup has a budget.
    try:
        entries = os.listdir(directory)
    except OSError:
        return []
    if not entries:
        return []

    own = _own_name()
    killed = []

    for filename in entries:
        if filename == own:
            continue
        owner = _owner_of(filename)
        if owner is None:
            continue
        if _is(owner[0], owner[1]):
            continue                      # that session is still running
        path = os.path.join(directory, filename)
        for pid, stamp, command in _read(path):
            if _is(pid, stamp):           # never kill on pid alone
                _kill(pid)
                killed.append(command)
        try:
            os.remove(path)
        except OSError:
            pass
    return killed
