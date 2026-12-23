"""Build ajna into something you can hand to a machine that has nothing.

Three tiers, because "runs without Python" costs something different at each
and the caller should choose knowingly rather than be handed the biggest one.

  pyz       One file, about 150 KB. Needs Python on the target.
            Built with `zipapp` from the standard library.

            Ajna's own modules ship as **source**, not bytecode. Compiling
            them was measured at 52 ms saved, 17% of the archive's share of
            startup, against 55 KB more and a shipped artefact nobody can
            read. Startup is already under half a second; for a project whose
            whole claim is that you can read every file it runs, that is not
            a trade worth making. The standard library below is a different
            case and does get compiled.

  bundle    A folder, about 15 MB, that runs on a Windows machine with **no
            Python installed at all**. It is the official embeddable Python
            distribution from python.org with `ajna.pyz` and a launcher
            beside it. Nothing is compiled and no third-party build tool is
            involved -- you can read every file in it.

  exe       A single .exe. This is the only tier that needs something ajna
            itself refuses to need: PyInstaller, at build time. Offered
            because sometimes one file is the requirement, and named plainly
            so nobody discovers the dependency by accident.

    python package.py pyz
    python package.py bundle --from-local
    python package.py bundle --embed python-3.10.11-embed-amd64.zip
    python package.py exe

The bundle tier will not download anything for you. Fetching a runtime is a
decision about what code you are going to run, and this script does not make
that decision on your behalf; it tells you the URL and waits.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipapp
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")

EMBED_URL = ("https://www.python.org/ftp/python/3.10.11/"
             "python-3.10.11-embed-amd64.zip")

SKIP_DIRS = {"__pycache__", ".git", "tests", "bench", "trial", "dist",
             "imagine_demo", ".idea", ".vscode"}

GREEN = "\033[32m"
YELLOW = "\033[33m"
GREY = "\033[90m"
BOLD = "\033[1m"
OFF = "\033[0m"


# Settings to bake into this build, set by --proxy / --token / --model.
BAKED = {}


def write_bundled(path):
    """Write the baked-in defaults into the artefact being built.

    This is what makes "hand someone the .exe" a complete answer. Without it
    the recipient has a working ajna that does not know where the model is,
    and the first thing they have to do is the one thing they were being
    spared.

    The token goes in the file, which means **the artefact now carries a
    credential**. That is the intent -- it is being handed to a colleague on
    purpose -- but it is worth saying rather than discovering: anyone who
    ends up with this build can spend the model quota it points at, and the
    way to take that back is to stop the proxy.
    """
    quotes = '"' * 3
    header = "\n".join([
        quotes + "Settings baked in when this copy was built.",
        "",
        "Written by package.py, not part of the source tree. Delete this",
        "file and the build behaves like any other.",
        quotes,
        "",
        "",
    ])

    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(header)
        # `repr`, not `json.dumps`. This file is Python, and JSON writes
        # `true` where Python reads `True`. The difference does not show up
        # here at all — it surfaces on the recipient's machine, as a
        # NameError before ajna has printed a single line.
        fh.write("DEFAULTS = {\n")
        for key in sorted(BAKED):
            fh.write("    %r: %r,\n" % (key, BAKED[key]))
        fh.write("}\n")
    return path


def stage_source(into):
    """Copy the importable package into a staging directory.

    Only `ajna/` goes in. Tests, benchmarks and demo material are not part of
    what someone runs, and shipping them triples the size for nothing.
    """
    package_src = os.path.join(ROOT, "ajna")
    package_dst = os.path.join(into, "ajna")
    copied = 0
    for base, dirs, files in os.walk(package_src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        relative = os.path.relpath(base, package_src)
        target = package_dst if relative == "." else os.path.join(package_dst, relative)
        os.makedirs(target, exist_ok=True)
        for name in files:
            if name.endswith((".pyc", ".pyo")):
                continue
            shutil.copy2(os.path.join(base, name), os.path.join(target, name))
            copied += 1

    if BAKED:
        write_bundled(os.path.join(package_dst, "_bundled.py"))
        copied += 1

    # zipapp runs `__main__.py` at the archive root.
    with open(os.path.join(into, "__main__.py"), "w",
              encoding="utf-8", newline="\n") as fh:
        fh.write("import sys\n\n"
                 "from ajna.cli import main\n\n"
                 "if __name__ == \"__main__\":\n"
                 "    sys.exit(main())\n")
    return copied


def build_pyz(quiet=False):
    os.makedirs(DIST, exist_ok=True)
    target = os.path.join(DIST, "ajna.pyz")
    staging = tempfile.mkdtemp(prefix="ajna_pkg_")
    try:
        copied = stage_source(staging)
        zipapp.create_archive(staging, target, interpreter=None,
                              compressed=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    size = os.path.getsize(target)
    if not quiet:
        print("  %sok%s   %s  %s"
              % (GREEN, OFF, os.path.relpath(target, ROOT),
                 human(size)))
        print("       %d source files, runs as: python ajna.pyz" % copied)
    return target


# Parts of the standard library that no agent run needs, and that together
# are most of its size. Everything else is kept: ajna imports only stdlib, so
# trimming by guesswork is how a portable build works until the day it does
# not.
LIB_SKIP = {"test", "tests", "idlelib", "turtledemo", "ensurepip",
            "site-packages", "__pycache__", "lib2to3", "tkinter"}


def compile_stdlib_into(lib, archive):
    """Zip the standard library as bytecode, not source.

    This is the difference between a portable build that starts in a second
    and one that does not. Inside a zip there is nowhere to write
    `__pycache__`, so shipping `.py` means the interpreter re-parses and
    re-compiles every module it touches on **every single run** — measured
    here at 1.3 s of startup against 0.25 s from an ordinary install.

    Shipping `.pyc` instead moves that work to build time, once. It is also
    what python.org's own embeddable distribution does, for the same reason.
    """
    import py_compile

    scratch = tempfile.mkdtemp(prefix="ajna_pyc_")
    modules = 0
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for folder, dirs, files in os.walk(lib):
            dirs[:] = [d for d in dirs if d not in LIB_SKIP]
            relative = os.path.relpath(folder, lib)
            if any(part in LIB_SKIP for part in relative.split(os.sep)):
                continue
            for name in files:
                if name.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(folder, name)
                base_arc = name if relative == "." \
                    else os.path.join(relative, name)
                if not name.endswith(".py"):
                    # Data files a module reads at import time, and .pyd
                    # stubs. Keep them where they were.
                    zf.write(full, base_arc)
                    continue
                target = os.path.join(scratch, "%d.pyc" % modules)
                try:
                    py_compile.compile(full, cfile=target, dfile=base_arc,
                                       doraise=True)
                except (py_compile.PyCompileError, SyntaxError, OSError):
                    # A handful of stdlib files exist to *be* syntax errors,
                    # for the tests. Ship the source and let import decide.
                    zf.write(full, base_arc)
                    modules += 1
                    continue
                zf.write(target, base_arc + "c")
                modules += 1
    shutil.rmtree(scratch, ignore_errors=True)
    return modules, scratch


def build_from_local():
    """Assemble a portable runtime out of the Python already on this machine.

    The documented way to do this is to download python.org's embeddable
    distribution. This does not need to: an embeddable build is not a special
    artefact, it is `python.exe`, the DLLs, and the standard library in a zip,
    with a `._pth` file that stops the interpreter looking anywhere else. All
    of those are sitting in any normal install.

    Building it locally means the bundle can be produced on a machine with no
    network at all, which is the same property that makes ajna worth shipping
    this way in the first place.
    """
    if os.name != "nt":
        print("  %sthis path assembles a Windows runtime%s" % (YELLOW, OFF))
        return None

    base = sys.base_prefix
    exe = os.path.join(base, "python.exe")
    if not os.path.isfile(exe):
        print("  %sno python.exe under %s%s" % (YELLOW, base, OFF))
        return None

    tag = "python%d%d" % sys.version_info[:2]
    out = os.path.join(DIST, "ajna-portable")
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)

    shutil.copy2(exe, os.path.join(out, "python.exe"))
    for name in sorted(os.listdir(base)):
        if name.lower().endswith(".dll"):
            shutil.copy2(os.path.join(base, name), os.path.join(out, name))

    dlls = os.path.join(base, "DLLs")
    extensions = 0
    if os.path.isdir(dlls):
        for name in sorted(os.listdir(dlls)):
            if name.lower().endswith((".pyd", ".dll")):
                if name.startswith(("_tkinter", "tcl", "tk")):
                    continue
                shutil.copy2(os.path.join(dlls, name), os.path.join(out, name))
                extensions += 1

    lib = os.path.join(base, "Lib")
    archive = os.path.join(out, tag + ".zip")
    modules, scratch = compile_stdlib_into(lib, archive)

    with open(os.path.join(out, tag + "._pth"), "w",
              encoding="utf-8", newline="\n") as fh:
        # Order matters: the archive first, then the folder for the .pyd
        # files, then ajna. `import site` stays off, which is what keeps this
        # from finding the machine's own installation.
        fh.write("%s.zip\n.\najna.pyz\n" % tag)

    finish_bundle(out)
    total = sum(os.path.getsize(os.path.join(b, n))
                for b, _d, files in os.walk(out) for n in files)
    print("  %sok%s   %s  %s"
          % (GREEN, OFF, os.path.relpath(out, ROOT), human(total)))
    print("       %d stdlib modules, %d extensions, built with no network"
          % (modules, extensions))
    print("       copy the folder anywhere and run ajna.bat")
    return out


def finish_bundle(out):
    """The two files that turn a runtime plus an archive into a program."""
    shutil.copy2(build_pyz(quiet=True), os.path.join(out, "ajna.pyz"))
    with open(os.path.join(out, "ajna.bat"), "w",
              encoding="utf-8", newline="\r\n") as fh:
        fh.write("@echo off\r\n"
                 "rem Launch ajna using the Python that sits beside it, not\r\n"
                 "rem whatever the machine may or may not have installed.\r\n"
                 "\"%~dp0python.exe\" \"%~dp0ajna.pyz\" %*\r\n")
    with open(os.path.join(out, "READ_ME.txt"), "w",
              encoding="utf-8", newline="\r\n") as fh:
        fh.write(BUNDLE_README)


def build_bundle(embed_zip):
    if not embed_zip:
        print("  %sneed the embeddable runtime first%s" % (YELLOW, OFF))
        print()
        print("  Download it once, then pass it in:")
        print("    %s" % EMBED_URL)
        print("    python package.py bundle --embed python-3.10.11-embed-amd64.zip")
        print()
        print("  %sThis script will not fetch it for you. Choosing which"
              % GREY)
        print("  runtime to ship is a decision about what code you are")
        print("  going to run on someone else's machine.%s" % OFF)
        return None
    if not os.path.isfile(embed_zip):
        print("  %s%s does not exist%s" % (YELLOW, embed_zip, OFF))
        return None

    out = os.path.join(DIST, "ajna-portable")
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)

    with zipfile.ZipFile(embed_zip) as zf:
        zf.extractall(out)

    # The embeddable distribution ships a ._pth file that deliberately
    # disables site and keeps sys.path minimal. The archive has to be listed
    # in it or `import ajna` fails with nothing on the path to explain why.
    for name in sorted(os.listdir(out)):
        if name.endswith("._pth"):
            path = os.path.join(out, name)
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            if "ajna.pyz" not in lines:
                lines.insert(0, "ajna.pyz")
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(lines) + "\n")

    finish_bundle(out)
    total = sum(os.path.getsize(os.path.join(base, name))
                for base, _dirs, files in os.walk(out) for name in files)
    print("  %sok%s   %s  %s"
          % (GREEN, OFF, os.path.relpath(out, ROOT), human(total)))
    print("       copy the folder anywhere and run ajna.bat -- no install,")
    print("       no PATH change, no Python needed on the machine")
    return out


BUNDLE_README = """\
ajna, portable
==============

Copy this whole folder anywhere and run ajna.bat. Nothing is installed,
nothing is written outside the folder except your own session files, and the
machine does not need Python.

What is in here:
  python.exe, python310.dll, *.pyd   the official embeddable Python from
                                     python.org, unmodified
  ajna.pyz                           ajna itself, one zip archive
  ajna.bat                           runs the first with the second

To remove it, delete the folder.

To point it at a model, set one of these before running, or use /config:
  set AJNA_API_KEY=...
  set AJNA_BASE_URL=http://localhost:11434
"""


def ajna_modules():
    """Dotted names of every module under `ajna/`."""
    package = os.path.join(ROOT, "ajna")
    found = set()
    for base, dirs, files in os.walk(package):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if not name.endswith(".py"):
                continue
            relative = os.path.relpath(os.path.join(base, name), ROOT)
            parts = os.path.splitext(relative)[0].split(os.sep)
            if parts[-1] == "__init__":
                parts.pop()
            if parts:
                found.add(".".join(parts))
    return found


def build_exe():
    try:
        import PyInstaller                                      # noqa: F401
    except ImportError:
        print("  %sPyInstaller is not installed%s" % (YELLOW, OFF))
        print()
        print("  This is the one tier that needs a third-party build tool:")
        print("    pip install pyinstaller")
        print()
        print("  %sajna itself still has no runtime dependencies -- this is a"
              % GREY)
        print("  build-time tool only, and the other two tiers avoid it.%s" % OFF)
        return None

    os.makedirs(DIST, exist_ok=True)
    entry = os.path.join(DIST, "_entry.py")
    with open(entry, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import sys\n\nfrom ajna.cli import main\n\n"
                 "if __name__ == \"__main__\":\n    sys.exit(main())\n")

    # Every ajna module, named explicitly. PyInstaller does follow imports
    # written inside functions -- and ajna is full of them, because that is
    # what keeps startup under a second -- but relying on that means the day
    # it misses one, the feature is simply absent from the .exe with no
    # error anywhere. Measured: an .exe built before `proxy.py` existed did
    # not contain it, which is expected; the point is that nothing would have
    # said so.
    hidden = []
    for module in sorted(ajna_modules()):
        hidden += ["--hidden-import", module]

    argv = ([sys.executable, "-m", "PyInstaller", "--onefile", "--name", "ajna",
             "--distpath", DIST, "--workpath", os.path.join(DIST, "_work"),
             "--specpath", os.path.join(DIST, "_spec"),
             "--paths", ROOT] + hidden + [entry])
    result = subprocess.run(argv, cwd=ROOT)
    if result.returncode != 0:
        print("  %sPyInstaller failed%s" % (YELLOW, OFF))
        return None

    made = os.path.join(DIST, "ajna.exe" if os.name == "nt" else "ajna")
    if not os.path.exists(made):
        print("  %sPyInstaller reported success but produced nothing%s"
              % (YELLOW, OFF))
        return None

    # PyInstaller succeeds on source that does not compile. A syntax error in
    # cli.py once produced an exe that exited instantly on every run -- and
    # this printed "ok" over it. The only difference visible here was the
    # size, half a megabyte lighter because the broken module and everything
    # importing it had been dropped, which nobody would notice. So the build
    # is not finished until the thing that was built has run.
    working, why = _it_runs(made)
    if not working:
        print("  %sbuilt, but it does not run%s: %s"
              % (YELLOW, OFF, why))
        print("  %snot shipping this -- fix the error above and rebuild%s"
              % (YELLOW, OFF))
        return None

    print("  %sok%s   %s  %s  (%s)"
          % (GREEN, OFF, os.path.relpath(made, ROOT),
             human(os.path.getsize(made)), why))
    return made


def _it_runs(path):
    """Start the artefact and ask it something. (worked, what it said)."""
    return _it_runs_argv([path, "--version"])


def _it_runs_argv(argv):
    """Split out so the rule can be tested without building an exe first."""
    try:
        result = subprocess.run(argv, capture_output=True,
                                timeout=180, stdin=subprocess.DEVNULL)
    except Exception as exc:                                    # noqa: BLE001
        return False, "could not start it: %s" % exc

    said = (result.stdout or result.stderr).decode("utf-8", "replace").strip()
    if result.returncode != 0:
        return False, "exit code %s: %s" % (result.returncode,
                                            said.splitlines()[-1] if said
                                            else "(no output)")
    if "ajna" not in said.lower():
        return False, "answered %r, which is not a version" % said[:80]
    return True, said.splitlines()[0]


def human(size):
    for unit in ("B", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return "%.1f %s" % (size, unit)
        size /= 1024.0
    return "%.1f MB" % size


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("tier", choices=("pyz", "bundle", "exe"))
    parser.add_argument("--embed", help="path to the python embeddable zip")
    parser.add_argument("--from-local", action="store_true",
                        help="assemble the runtime from the Python on this "
                             "machine instead, needing no download")
    parser.add_argument("--proxy", help="bake in a model endpoint, so whoever "
                                        "gets this build needs no setup")
    parser.add_argument("--token", help="the token that endpoint expects")
    parser.add_argument("--model", help="bake in a model name")
    args = parser.parse_args()

    if args.proxy:
        url = args.proxy if "://" in args.proxy else "http://" + args.proxy
        BAKED["base_url"] = url.rstrip("/")
        BAKED["provider"] = "ollama"
        BAKED["api_key"] = args.token or ""
        BAKED["api_key_required"] = bool(args.token)
    if args.model:
        BAKED["model"] = args.model

    print("=" * 70)
    print("  %spackaging ajna%s - %s" % (BOLD, OFF, args.tier))
    if BAKED:
        print("  %sbaked in: %s%s" % (GREY, ", ".join(
            "%s=%s" % (k, (str(v)[:12] + "..." if k == "api_key" and v else v))
            for k, v in sorted(BAKED.items())), OFF))
        if BAKED.get("api_key"):
            print("  %sthis artefact carries a token — give it only to people "
                  "you would give the token to%s" % (YELLOW, OFF))
    print("=" * 70)

    if args.tier == "pyz":
        build_pyz()
    elif args.tier == "bundle":
        if args.from_local:
            build_from_local()
        else:
            build_bundle(args.embed)
    else:
        build_exe()

    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
