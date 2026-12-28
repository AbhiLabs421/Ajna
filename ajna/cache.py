"""What ajna has stored, and what it costs to throw away.

A "clear cache" button that deletes your history is a data-loss bug wearing a
helpful label. Everything under `~/.ajna` looks alike from the outside -- a
few folders, some of them large -- and only two of them are actually caches.

  index         a search index over this machine's code. Rebuilds itself in
                seconds. This is the one that is safe, and it is usually all
                of the size.
  library       the text and search index of folders given to `ajna ask`.
                Rebuilds too, but re-reading a big folder of PDFs is slow, so
                it goes only when named.
  sessions      past conversations. Deleting them is deleting what you and
                the agent said to each other.
  checkpoints   the file snapshots behind `/undo`. Deleting them removes the
                ability to take back a change that has not been reviewed yet.
  jobs          records of background processes, so a session that was killed
                rather than closed can still reclaim what it started. A
                record for a *running* process is never removed: losing it
                orphans that process for good.
  history       what you have typed at the prompt.
  config.json   your settings. Never touched by anything here.

So the default clears the index and nothing else, and says what it left
alone. Anything more has to be asked for by name, with the cost stated
before it happens rather than after.
"""

import os
import shutil
import time

from .config import HOME_DIR

# name -> (folder, is it regenerable, what losing it costs)
STORES = (
    ("index", "index", True,
     "rebuilt automatically the next time code is searched"),
    ("library", "library", True,
     "the text of documents you asked about; read again when asked again"),
    ("sessions", "sessions", False,
     "past conversations, gone for good"),
    ("checkpoints", "checkpoints", False,
     "the snapshots behind /undo; unreviewed changes become permanent"),
    ("jobs", "jobs", False,
     "records that let a killed session reclaim its background processes"),
    ("history", "history", True,
     "the prompt history; harmless to lose"),
)

REGENERABLE = {name for name, _f, regenerable, _c in STORES if regenerable}

# What a bare `/cache clear` touches. Not everything regenerable: the prompt
# history rebuilds itself too, and it is 407 bytes. Clearing it frees nothing
# and surprises someone who asked to reclaim disk space. A default should do
# the thing that was wanted and nothing else.
DEFAULT = {"index"}


class Store:
    __slots__ = ("name", "path", "regenerable", "cost", "bytes", "files",
                 "newest", "kept")

    def __init__(self, name, path, regenerable, cost):
        self.name = name
        self.path = path
        self.regenerable = regenerable
        self.cost = cost
        self.bytes = 0
        self.files = 0
        self.newest = 0.0
        self.kept = 0        # entries deliberately not removed

    @property
    def exists(self):
        return self.files > 0


def measure(home=None):
    """Every store, with its size and age. Reads only."""
    home = home or HOME_DIR
    out = []
    for name, folder, regenerable, cost in STORES:
        path = os.path.join(home, folder)
        store = Store(name, path, regenerable, cost)
        if os.path.isfile(path):
            store.files = 1
            store.bytes = os.path.getsize(path)
            store.newest = os.path.getmtime(path)
        elif os.path.isdir(path):
            for base, _dirs, files in os.walk(path):
                for entry in files:
                    full = os.path.join(base, entry)
                    try:
                        store.bytes += os.path.getsize(full)
                        store.newest = max(store.newest, os.path.getmtime(full))
                    except OSError:
                        continue
                    store.files += 1
        out.append(store)
    return out


def live_job_records(home=None):
    """Job records whose process is still running.

    These are the one thing here that cannot be recreated by any means. The
    record is what lets a later session find and stop a process that a killed
    one left behind; delete it and that process is orphaned permanently, with
    no way left to identify it.
    """
    from . import orphans

    home = home or HOME_DIR
    folder = os.path.join(home, orphans.DIRNAME)
    keep = set()
    if not os.path.isdir(folder):
        return keep
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        try:
            rows = orphans._read(path)
        except Exception:                                       # noqa: BLE001
            continue
        # `_read` yields (pid, creation stamp, command). Reaching for keys
        # on those was a guess, and a guess about a data format fails the
        # quiet way: no rows matched, nothing looked live, and the record of
        # a running process was cleared. Ask the module, do not assume.
        for pid, stamp, _command in rows:
            if orphans._is(pid, stamp):
                keep.add(path)
                break
    return keep


def clear(names, home=None, dry_run=False):
    """Remove the named stores. Returns (removed, freed bytes, skipped).

    `skipped` is a list of (store name, reason). It is returned rather than
    printed because a caller that clears something and does not say what it
    refused to clear has told half the story.
    """
    home = home or HOME_DIR
    stores = {store.name: store for store in measure(home)}
    protected = live_job_records(home)

    removed = []
    freed = 0
    skipped = []

    for name in names:
        store = stores.get(name)
        if store is None:
            skipped.append((name, "not a store ajna keeps"))
            continue
        if not store.exists:
            skipped.append((name, "already empty"))
            continue

        if name == "jobs" and protected:
            freed_here, kept = _clear_jobs_except(store, protected, dry_run)
            freed += freed_here
            removed.append(name)
            skipped.append(("jobs", "%d record%s left in place for processes "
                            "still running" % (kept, "" if kept == 1 else "s")))
            continue

        freed += store.bytes
        if not dry_run:
            try:
                if os.path.isdir(store.path):
                    shutil.rmtree(store.path, ignore_errors=True)
                else:
                    os.remove(store.path)
            except OSError as exc:
                skipped.append((name, "could not remove: %s" % exc))
                freed -= store.bytes
                continue
        removed.append(name)

    return removed, freed, skipped


def _clear_jobs_except(store, protected, dry_run):
    freed = 0
    kept = 0
    for base, _dirs, files in os.walk(store.path):
        for entry in files:
            path = os.path.join(base, entry)
            if path in protected:
                kept += 1
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            if not dry_run:
                try:
                    os.remove(path)
                except OSError:
                    continue
            freed += size
    return freed, kept


def human(size):
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return "%.0f %s" % (size, unit) if unit == "B" \
                else "%.1f %s" % (size, unit)
        size /= 1024.0
    return "%.1f GB" % size


def age(stamp):
    if not stamp:
        return ""
    seconds = time.time() - stamp
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds / size
            return "%.0f %s%s ago" % (count, name,
                                      "" if 0.5 <= count < 1.5 else "s")
    return "just now"


def render(stores, colour=True):
    """The table, with the safe rows and the costly ones told apart."""
    from . import ui

    def paint(text, kind):
        return ui.c(text, kind) if colour else text

    lines = [""]
    total = sum(store.bytes for store in stores)
    lines.append("  %s %s" % (
        paint("stored under", "grey"), paint(HOME_DIR, "bold")))
    lines.append("")
    for store in stores:
        if not store.exists:
            lines.append("  %s %-13s %s" % (paint("  ", "grey"),
                                            store.name, paint("empty", "grey")))
            continue
        tone = "bgreen" if store.regenerable else "byellow"
        mark = "  " if store.regenerable else paint("! ", "byellow")
        lines.append("  %s%-13s %9s  %-6s %s" % (
            mark, store.name, human(store.bytes),
            "%d" % store.files, paint(age(store.newest), "grey")))
        lines.append("       %s" % paint(store.cost, tone))
    lines.append("")
    lines.append("  %s  %s" % (paint("total", "bold"), human(total)))
    lines.append("")
    lines.append("  " + paint("/cache clear      removes only what rebuilds "
                              "itself", "grey"))
    lines.append("  " + paint("/cache clear all  everything above, including "
                              "what does not", "grey"))
    return lines
