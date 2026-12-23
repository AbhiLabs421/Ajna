"""Turn "it broke" into a file somebody can act on.

An unhandled exception in a frozen build prints a traceback full of
PyInstaller temp paths. To the person running it that is noise, so what
comes back is "it stopped working" and there is nothing to go on -- no
version, no command, no line number. The bug is real and the report is
unusable, which is the same as no report.

So the last line of defence writes the details to a file and says one calm
sentence about where it is. Three things go in that are not in a bare
traceback and matter more than it does:

  which build   every release calls itself 0.1.0, so three colleagues on
                three different exes all report the same version. The
                build time comes from the executable itself and is always
                right.
  what was run  the arguments, because half of these are reproducible only
                with the flags that were used.
  where         the working directory, since a surprising number of
                failures are about a path.

Nothing is sent anywhere. The file is written next to the user and they
choose whether to pass it on.
"""

import os
import sys
import time
import traceback

REPORT_NAME = "ajna-crash.txt"


def build_stamp():
    """When this copy was built, or "source" when running from the tree.

    Taken from the executable's own timestamp rather than a constant that
    somebody has to remember to bump -- a version string nobody updates is
    worse than none, because it looks authoritative.
    """
    if getattr(sys, "frozen", False):
        try:
            when = os.path.getmtime(sys.executable)
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(when))
        except OSError:
            return "frozen, build time unknown"
    return "source"


def where_to_write():
    """Somewhere the user can find it, and can always write to."""
    for folder in (os.path.expanduser("~"), os.getcwd()):
        try:
            if os.path.isdir(folder) and os.access(folder, os.W_OK):
                return os.path.join(folder, REPORT_NAME)
        except OSError:
            continue
    import tempfile
    return os.path.join(tempfile.gettempdir(), REPORT_NAME)


def compose(exc_type, exc_value, exc_tb, version="?"):
    lines = [
        "ajna crash report",
        "=" * 60,
        "when      %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
        "version   %s" % version,
        "build     %s" % build_stamp(),
        "python    %s" % sys.version.split()[0],
        "platform  %s" % sys.platform,
        "command   %s" % " ".join(sys.argv[1:]),
        "directory %s" % os.getcwd(),
        "=" * 60,
        "",
    ]
    lines.extend("".join(traceback.format_exception(
        exc_type, exc_value, exc_tb)).splitlines())
    return "\n".join(lines) + "\n"


def install(version="?"):
    """Catch anything that reaches the top and leave a usable report."""
    previous = sys.excepthook

    def handler(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            previous(exc_type, exc_value, exc_tb)
            return

        report = compose(exc_type, exc_value, exc_tb, version)
        path = where_to_write()
        written = True
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(report)
        except OSError:
            written = False

        sys.stderr.write("\najna hit a bug and stopped: %s\n"
                         % (exc_value or exc_type.__name__))
        if written:
            sys.stderr.write("the details are in %s -- send that file and it "
                             "can be fixed.\n" % path)
        else:
            sys.stderr.write("could not write a report file, so here it is:\n")
            sys.stderr.write(report)
        sys.stderr.flush()

    sys.excepthook = handler
    return handler
