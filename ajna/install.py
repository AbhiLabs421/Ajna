"""Put ajna somewhere every terminal can find it.

    ajna --install       copy this exe into place and add it to PATH
    ajna --uninstall     take it back out

One file that people double-click is what they wanted; typing `ajna` in any
window is what they wanted next. Per-user throughout, so no administrator is
needed and nothing outside this account is touched.

**`setx` is not used, and that is the whole reason this file exists rather
than a two-line batch script.** `setx` truncates the value it writes at 1024
characters. The PATH on the machine this was written for is 1165 characters
across 30 entries, so the obvious one-liner would have silently deleted a
third of it -- permanently, with no warning, and the damage only shows up
later as commands that stopped existing. The registry is written directly
instead, the existing value is read and appended to rather than replaced,
and a copy of the old PATH is saved first.
"""

import os
import sys

APP_NAME = "ajna"
BACKUP_NAME = "path-before-ajna.txt"


def home_dir():
    from . import config
    return config.HOME_DIR


def target_dir():
    """Where the program should live: per-user, no administrator needed."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "Programs", APP_NAME)
    return os.path.join(os.path.expanduser("~"), ".local", "bin")


def running_file():
    """The thing to install: the frozen exe, or the launcher in the tree."""
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    name = "ajna.cmd" if os.name == "nt" else "ajna.sh"
    candidate = os.path.join(root, name)
    return candidate if os.path.exists(candidate) else None


# --- the PATH ---------------------------------------------------------------

def read_user_path():
    """(value, registry type). Missing is not an error -- it means empty."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return winreg.QueryValueEx(key, "Path")
    except FileNotFoundError:
        return "", winreg.REG_EXPAND_SZ


def write_user_path(value, kind):
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                        winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Path", 0, kind, value)


def announce_change():
    """Tell running programs the environment moved.

    Without this the new PATH exists in the registry but no already-open
    window knows, and the first thing the user does is open a terminal, type
    `ajna`, and be told it is not a command.
    """
    try:
        import ctypes

        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x1A, 2
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0,
            ctypes.c_wchar_p("Environment"), SMTO_ABORTIFHUNG, 5000, None)
        return True
    except Exception:                                           # noqa: BLE001
        return False


def already_on_path(folder, value):
    wanted = os.path.normcase(os.path.normpath(folder))
    for piece in value.split(os.pathsep):
        piece = piece.strip().strip('"')
        if piece and os.path.normcase(os.path.normpath(piece)) == wanted:
            return True
    return False


def save_backup(value):
    """Keep the old PATH. Cheap, and the one thing that makes this safe."""
    folder = home_dir()
    try:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, BACKUP_NAME)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(value + "\n")
        return path
    except OSError:
        return None


# --- doing it ---------------------------------------------------------------

def install():
    """Returns lines to print, and an exit code."""
    source = running_file()
    if not source:
        return ["nothing to install: run this from the exe, or from a "
                "checkout that still has its launcher"], 2
    if os.name != "nt":
        return _install_posix(source)

    folder = target_dir()
    destination = os.path.join(folder, os.path.basename(source))
    lines = []

    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        return ["could not create %s: %s" % (folder, exc)], 1

    if os.path.normcase(os.path.abspath(source)) != \
            os.path.normcase(os.path.abspath(destination)):
        import shutil
        try:
            shutil.copy2(source, destination)
            lines.append("copied to %s" % destination)
        except OSError as exc:
            # Almost always "already running from there" or antivirus.
            return ["could not copy to %s: %s" % (destination, exc)], 1
    else:
        lines.append("already in place at %s" % destination)

    value, kind = read_user_path()
    if already_on_path(folder, value):
        lines.append("PATH already has %s" % folder)
    else:
        backup = save_backup(value)
        if backup:
            lines.append("saved the old PATH to %s" % backup)
        joined = (value.rstrip(os.pathsep) + os.pathsep + folder
                  if value else folder)
        try:
            write_user_path(joined, kind)
        except OSError as exc:
            return lines + ["could not update PATH: %s" % exc], 1
        lines.append("added %s to your PATH (%d -> %d characters)"
                     % (folder, len(value), len(joined)))
        announce_change()

    lines.append("")
    shadowing = shadowed_by(folder)
    if shadowing:
        # Silently running an older copy is the worst outcome here: the new
        # build is installed, `ajna` still starts, and every bug that was
        # fixed is still there. Nobody thinks to check which file answered.
        lines.append("WARNING: another ajna comes first on your PATH and will")
        lines.append("keep being used instead of the one just installed:")
        for other in shadowing:
            lines.append("    %s" % other)
        lines.append("remove it, or move %s earlier in PATH." % folder)
        lines.append("")

    lines.append("open a NEW terminal and type: %s --version" % APP_NAME)
    lines.append("an already-open window keeps the old PATH until it is "
                 "restarted.")
    return lines, 0


def shadowed_by(folder):
    """Other ajna executables that PATH would reach before this one.

    Searched in PATH order and stopped at our own folder, because anything
    after it is harmless -- only what comes first can win.
    """
    wanted = os.path.normcase(os.path.normpath(folder))
    extensions = [e for e in (os.environ.get("PATHEXT") or "").split(os.pathsep)
                  if e] or [""]
    found = []
    for piece in (os.environ.get("PATH") or "").split(os.pathsep):
        piece = piece.strip().strip('"')
        if not piece:
            continue
        if os.path.normcase(os.path.normpath(piece)) == wanted:
            break
        for extension in extensions + [""]:
            candidate = os.path.join(piece, APP_NAME + extension.lower())
            if os.path.isfile(candidate) and candidate not in found:
                found.append(candidate)
    return found


def _install_posix(source):
    folder = target_dir()
    destination = os.path.join(folder, APP_NAME)
    try:
        os.makedirs(folder, exist_ok=True)
        if os.path.lexists(destination):
            os.remove(destination)
        os.symlink(os.path.abspath(source), destination)
        os.chmod(source, 0o755)
    except OSError as exc:
        return ["could not link into %s: %s" % (folder, exc)], 1

    lines = ["linked %s -> %s" % (destination, source)]
    if folder not in (os.environ.get("PATH") or "").split(os.pathsep):
        lines.append("")
        lines.append("%s is not on your PATH yet. Add this to your shell "
                     "profile:" % folder)
        lines.append('    export PATH="%s:$PATH"' % folder)
    else:
        lines.append("")
        lines.append("open a new terminal and type: %s --version" % APP_NAME)
    return lines, 0


def uninstall():
    """Take the folder off PATH and remove the copy."""
    folder = target_dir()
    lines = []

    if os.name == "nt":
        value, kind = read_user_path()
        if already_on_path(folder, value):
            backup = save_backup(value)
            if backup:
                lines.append("saved the old PATH to %s" % backup)
            wanted = os.path.normcase(os.path.normpath(folder))
            kept = [piece for piece in value.split(os.pathsep)
                    if piece.strip() and
                    os.path.normcase(os.path.normpath(
                        piece.strip().strip('"'))) != wanted]
            try:
                write_user_path(os.pathsep.join(kept), kind)
                announce_change()
                lines.append("removed %s from your PATH" % folder)
            except OSError as exc:
                return lines + ["could not update PATH: %s" % exc], 1
        else:
            lines.append("PATH does not mention %s" % folder)

    removed = 0
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        try:
            os.remove(os.path.join(folder, name))
            removed += 1
        except OSError:
            # The copy being uninstalled may be the one running.
            lines.append("could not remove %s (is it running?)"
                         % os.path.join(folder, name))
    if removed:
        lines.append("removed %d file%s from %s"
                     % (removed, "" if removed == 1 else "s", folder))
    return lines, 0
