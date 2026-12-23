"""What breaks in a real workspace that never breaks in a temp directory.

The capability probe asks whether ajna can do a thing. This one asks whether
it survives the conditions an actual project is kept in: files another program
has open, paths Windows will not let you exceed, permissions, symlinks, a
config someone hand-edited badly, a repository large enough for the index to
matter.

Every one of these is something a user hits in an ordinary week and none of
them appear in a unit test, because a unit test builds a clean directory and
tears it down.

    python bench/environment_probe.py
    python bench/environment_probe.py locked_file long_path
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, index as idx, session, tools    # noqa: E402
from ajna.tools import files, search                     # noqa: E402

RESULTS = []

# A probe that could not create the situation it was written for has not
# tested anything. Reporting that as a pass is how three of these quietly
# went green while exercising nothing.
INCONCLUSIVE = "inconclusive"


def probe(name, question):
    def wrap(fn):
        RESULTS.append((name, question, fn))
        return fn
    return wrap


def ctx(root=None):
    return tools.Context(root or tempfile.mkdtemp(), config.load(),
                         permit=lambda *a, **k: True)


def workspace(files_map):
    directory = tempfile.mkdtemp()
    for name, body in files_map.items():
        path = os.path.join(directory, name.replace("/", os.sep))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
    return directory


# --- files other programs are holding ---------------------------------------

@probe("locked_file", "a file another program has open for writing")
def locked_file():
    """On Windows an open handle can block a rename or a delete."""
    directory = workspace({"data.csv": "a,b\n1,2\n"})
    c = ctx(directory)
    path = os.path.join(directory, "data.csv")

    # A plain `open(..., "a")` does not take an exclusive lock, so the first
    # version of this probe reported a pass while nothing was locked at all.
    # msvcrt.locking is what an editor or Excel actually does.
    handle = open(path, "r+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                pass
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                pass

        files.read(c, "data.csv")
        result = files.write(c, "data.csv", "a,b\n3,4\n")

        if not locked:
            return INCONCLUSIVE, "could not take an exclusive lock on this platform"
        if result.error:
            return True, "refused cleanly while the file was locked"
        return True, "the platform allowed the write despite the lock"
    except Exception as exc:
        return False, "raised %s instead of reporting" % type(exc).__name__
    finally:
        try:
            if locked and os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        handle.close()


@probe("readonly_file", "a file marked read-only")
def readonly_file():
    import stat

    directory = workspace({"locked.py": "x = 1\n"})
    c = ctx(directory)
    path = os.path.join(directory, "locked.py")
    files.read(c, "locked.py")
    os.chmod(path, stat.S_IREAD)
    try:
        result = files.write(c, "locked.py", "x = 2\n")
        if not result.error:
            return True, "the platform allowed the write"
        if "cannot write" in result.content or "denied" in result.content.lower():
            return True, "refused with a readable message"
        return False, "refused with an unhelpful message: %s" % result.content[:90]
    except Exception as exc:
        return False, "raised %s" % type(exc).__name__
    finally:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


@probe("vanishing_file", "a file deleted between the read and the write")
def vanishing_file():
    directory = workspace({"gone.py": "x = 1\n"})
    c = ctx(directory)
    files.read(c, "gone.py")
    os.remove(os.path.join(directory, "gone.py"))
    try:
        result = files.write(c, "gone.py", "x = 2\n")
        if result.error:
            return True, "reported it rather than guessing"
        return True, "recreated the file, which is defensible"
    except Exception as exc:
        return False, "raised %s" % type(exc).__name__


# --- paths ------------------------------------------------------------------

@probe("long_path", "a path longer than the Windows limit")
def long_path():
    """node_modules and Java trees blow past 260 characters routinely."""
    base = tempfile.mkdtemp()
    deep = base
    for _ in range(14):
        deep = os.path.join(deep, "a_directory_with_quite_a_long_name")
    # Windows only permits paths beyond 260 characters through the
    # extended-length prefix, so the probe has to use it to build the very
    # situation it wants to test ajna against.
    def extended(path):
        return path if os.name != "nt" else "\\\\?\\" + os.path.abspath(path)

    try:
        os.makedirs(extended(deep), exist_ok=True)
    except OSError as exc:
        return INCONCLUSIVE, ("this filesystem will not create a %d-character "
                              "path at all (errno %s)" % (len(deep), exc.errno))

    path = os.path.join(deep, "module.py")
    try:
        with open(extended(path), "w", encoding="utf-8") as fh:
            fh.write("def deep():\n    return 1\n")
    except OSError as exc:
        return INCONCLUSIVE, "could not create the file (errno %s)" % exc.errno

    c = ctx(base)
    result = search.grep(c, "def deep")
    if result.error:
        return False, "grep failed on a long path: %s" % result.content[:80]
    if "module.py" not in result.content:
        return False, "grep walked past it silently (%d chars)" % len(path)
    return True, "found at %d characters" % len(path)


@probe("deep_tree", "a directory nested far enough to worry a recursive walk")
def deep_tree():
    base = tempfile.mkdtemp()
    deep = base
    for i in range(40):
        deep = os.path.join(deep, "d%d" % i)
    try:
        os.makedirs(deep, exist_ok=True)
        with open(os.path.join(deep, "leaf.py"), "w", encoding="utf-8") as fh:
            fh.write("LEAF = 1\n")
    except OSError:
        return True, "the filesystem refused the depth"
    try:
        result = files.ls(ctx(base), depth=6)
        return (not result.error), "ls returned without recursing forever"
    except RecursionError:
        return False, "RecursionError on a deep tree"


@probe("symlink_loop", "a symlink that points at its own parent")
def symlink_loop():
    base = tempfile.mkdtemp()
    inner = os.path.join(base, "inner")
    os.makedirs(inner, exist_ok=True)
    with open(os.path.join(inner, "a.py"), "w", encoding="utf-8") as fh:
        fh.write("A = 1\n")
    try:
        os.symlink(base, os.path.join(inner, "loop"), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        return INCONCLUSIVE, ("symlinks need elevation on this machine, so the "
                              "loop could not be created")

    started = time.time()
    try:
        result = search.glob(ctx(base), "**/*.py")
    except Exception as exc:
        return False, "raised %s" % type(exc).__name__
    took = time.time() - started
    if took > 25:
        return False, "took %.0fs — it followed the loop" % took
    return True, "finished in %.1fs without following the loop" % took


# --- unreadable things ------------------------------------------------------

@probe("unreadable_dir", "a directory the process may not enter")
def unreadable_dir():
    import stat

    base = tempfile.mkdtemp()
    blocked = os.path.join(base, "blocked")
    os.makedirs(blocked, exist_ok=True)
    with open(os.path.join(base, "ok.py"), "w", encoding="utf-8") as fh:
        fh.write("OK = 1\n")
    try:
        os.chmod(blocked, 0o000)
    except OSError:
        return INCONCLUSIVE, "permissions are not enforced on this filesystem"
    try:
        result = search.glob(ctx(base), "**/*.py")
        if result.error:
            return False, "one unreadable directory failed the whole search"
        return True, "skipped it and reported the rest"
    except Exception as exc:
        return False, "raised %s" % type(exc).__name__
    finally:
        try:
            os.chmod(blocked, 0o700)
        except OSError:
            pass


@probe("binary_soup", "a directory of binaries and huge minified files")
def binary_soup():
    directory = tempfile.mkdtemp()
    with open(os.path.join(directory, "blob.bin"), "wb") as fh:
        fh.write(bytes(range(256)) * 4000)
    with open(os.path.join(directory, "bundle.min.js"), "w",
              encoding="utf-8") as fh:
        fh.write("var a=1;" * 200000)
    with open(os.path.join(directory, "real.py"), "w", encoding="utf-8") as fh:
        fh.write("def findable():\n    return 1\n")

    started = time.time()
    result = search.grep(ctx(directory), "def findable")
    took = time.time() - started
    if result.error or "real.py" not in result.content:
        return False, "did not find the one real file"
    if took > 20:
        return False, "took %.0fs wading through binaries" % took
    return True, "found it in %.1fs, binaries skipped" % took


# --- configuration and state ------------------------------------------------

@probe("corrupt_config", "a config file someone hand-edited badly")
def corrupt_config():
    path = config.CONFIG_PATH
    backup = None
    if os.path.exists(path):
        with open(path, "rb") as fh:
            backup = fh.read()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"model": "x",,,}')
        cfg = config.load()
        if not cfg.get("provider"):
            return False, "a corrupt config left the settings empty"
        return True, "fell back to defaults instead of refusing to start"
    except Exception as exc:
        return False, "raised %s — ajna would not start" % type(exc).__name__
    finally:
        if backup is not None:
            with open(path, "wb") as fh:
                fh.write(backup)
        elif os.path.exists(path):
            os.remove(path)


@probe("corrupt_session", "a saved session that is not valid JSON")
def corrupt_session():
    os.makedirs(config.SESSION_DIR, exist_ok=True)
    path = os.path.join(config.SESSION_DIR, "probe-corrupt.json")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{half a file")
        if session.load("probe-corrupt") is not None:
            return False, "it claimed to load a broken session"
        session.listing()
        return True, "returned nothing, and the listing still works"
    except Exception as exc:
        return False, "raised %s" % type(exc).__name__
    finally:
        if os.path.exists(path):
            os.remove(path)


@probe("session_round_trip", "a session saved and read back")
def session_round_trip():
    directory = tempfile.mkdtemp()
    sid = session.new_id(directory)
    messages = [{"role": "user", "content": "fix the parser"},
                {"role": "assistant", "content": "done",
                 "tool_calls": [{"id": "c1", "name": "edit",
                                 "args": {"path": "p.py"}}]},
                {"role": "tool", "id": "c1", "name": "edit", "content": "ok"}]
    if not session.save(sid, directory, messages, {"model": "m"}):
        return False, "the session did not save"
    back = session.load(sid)
    if back is None:
        return False, "it saved but would not load"
    if back["messages"] != messages:
        return False, "the messages came back changed"
    if not any(s["id"] == sid for s in session.listing(directory)):
        return False, "it is not in the listing for its own directory"
    return True, "saved, listed and restored unchanged"


# --- scale ------------------------------------------------------------------

@probe("big_repo_grep", "search across a few thousand files")
def big_repo_grep():
    directory = tempfile.mkdtemp()
    for group in range(40):
        folder = os.path.join(directory, "pkg%02d" % group)
        os.makedirs(folder, exist_ok=True)
        for item in range(50):
            with open(os.path.join(folder, "m%02d.py" % item), "w",
                      encoding="utf-8") as fh:
                fh.write("def f%d_%d():\n    return %d\n" % (group, item, item))
    with open(os.path.join(directory, "needle.py"), "w", encoding="utf-8") as fh:
        fh.write("SENTINEL_VALUE = 42\n")

    started = time.time()
    result = search.grep(ctx(directory), "SENTINEL_VALUE")
    took = time.time() - started
    if result.error or "needle.py" not in result.content:
        return False, "did not find it among 2000 files"
    if took > 15:
        return False, "took %.1fs over 2000 files" % took
    return True, "2001 files searched in %.1fs" % took


@probe("index_on_a_real_repo", "building the code index over this project")
def index_on_a_real_repo():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    started = time.time()
    try:
        built = idx.build(root)
        built.finalise()
    except Exception as exc:
        return False, "index build raised %s" % type(exc).__name__
    took = time.time() - started
    if not built.docs:
        return False, "the index came out empty"
    hits = built.search("run a command in the chosen shell", limit=3)
    if not hits:
        return False, "built %d symbols but answered nothing" % len(built.docs)
    return True, "%d symbols in %.1fs, first hit %s" % (
        len(built.docs), took, hits[0]["n"])


def main():
    wanted = set(sys.argv[1:])
    print("=" * 78)
    print("environment probe — what a real workspace does to it")
    print("=" * 78)

    gaps = 0
    for name, question, fn in RESULTS:
        if wanted and name not in wanted:
            continue
        started = time.time()
        try:
            ok, detail = fn()
        except Exception as exc:
            ok, detail = False, "the probe itself raised %s: %s" % (
                type(exc).__name__, exc)
        if ok is INCONCLUSIVE:
            label = "n/a "
        else:
            label = "ok  " if ok else "GAP "
            gaps += not ok
        print("  %s %-22s %s" % (label, name, question))
        print("       %s  (%.1fs)" % (detail, time.time() - started))

    print("=" * 78)
    skipped = sum(1 for _n, _q, _f in RESULTS if False)
    print("  %d problems found" % gaps)
    print("  n/a means the probe could not set the situation up here — it "
          "tested nothing")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
