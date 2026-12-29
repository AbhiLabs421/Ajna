"""Terminal presentation: colour, spinner, streaming markdown, diffs.

Everything degrades to plain text when the stream is not a TTY, so piping
`ajna -p "..."` into another program stays clean.
"""

import os
import re
import shutil
import sys
import threading
import time

_ENABLED = True


def _enable_windows_ansi():
    """Turn on virtual-terminal processing so ANSI works in older consoles."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        for handle in (-11, -12):  # stdout, stderr
            mode = ctypes.c_uint32()
            h = kernel32.GetStdHandle(handle)
            if kernel32.GetConsoleMode(h, ctypes.byref(mode)):
                kernel32.SetConsoleMode(h, mode.value | 0x0004)
        return True
    except Exception:
        return False


def _force_utf8():
    """Make stdout/stderr able to carry the glyphs this module prints.

    Redirect ajna's output to a file or a pipe on Windows and Python picks
    cp1252, where a bullet is unencodable and every status line raises
    UnicodeEncodeError. Reconfiguring is the fix; _write below is the net
    underneath it for streams that cannot be reconfigured.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


# Fallbacks for a stream that still cannot encode them.
_PLAIN = {
    "●": "*", "○": "o", "◐": ">", "•": "-", "─": "-", "│": "|",
    "✗": "x", "✓": "v", "✎": "*", "←": "<-", "…": "...", "›": ">",
    "·": ".", "⠋": "-", "⠙": "\\", "⠹": "|", "⠸": "/", "⠼": "-",
    "⠴": "\\", "⠦": "|", "⠧": "/", "⠇": "-", "⠏": "\\",
}


def _asciify(text):
    for fancy, plain in _PLAIN.items():
        text = text.replace(fancy, plain)
    return text.encode("ascii", "replace").decode("ascii")


def _write(stream, text):
    try:
        stream.write(text)
    except UnicodeEncodeError:
        stream.write(_asciify(text))


def init(color="auto"):
    global _ENABLED
    _force_utf8()
    if color == "never" or os.environ.get("NO_COLOR"):
        _ENABLED = False
    elif color == "always":
        _ENABLED = True
        _enable_windows_ansi()
    else:
        _ENABLED = sys.stdout.isatty() and _enable_windows_ansi()
    return _ENABLED


def enabled():
    return _ENABLED


# --- colour -----------------------------------------------------------------

_CODES = {
    "reset": "0", "bold": "1", "dim": "2", "italic": "3", "under": "4",
    "red": "31", "green": "32", "yellow": "33", "blue": "34",
    "magenta": "35", "cyan": "36", "grey": "90",
    "bred": "91", "bgreen": "92", "byellow": "93", "bblue": "94",
    "bmagenta": "95", "bcyan": "96",
}


def c(text, *styles):
    """Wrap text in ANSI styles (no-op when colour is disabled)."""
    if not _ENABLED or not styles:
        return text
    codes = ";".join(_CODES[s] for s in styles if s in _CODES)
    return "\x1b[%sm%s\x1b[0m" % (codes, text) if codes else text


def width(default=80):
    try:
        return shutil.get_terminal_size((default, 24)).columns
    except Exception:
        return default


def out(text=""):
    _write(sys.stdout, text + "\n")
    sys.stdout.flush()


def raw(text):
    _write(sys.stdout, text)
    sys.stdout.flush()


def rule(label=""):
    w = min(width(), 100)
    if label:
        bar = "─" * max(0, w - len(label) - 3)
        out(c("─ " + label + " " + bar, "grey"))
    else:
        out(c("─" * w, "grey"))


def err(msg):
    _write(sys.stderr, c("✗ ", "bred") + str(msg) + "\n")
    sys.stderr.flush()


def warn(msg):
    out(c("! ", "byellow") + str(msg))


def note(msg):
    """A remark for the human that must not land in `-p` output.

    `warn` writes to stdout, which is the answer itself when ajna is run as
    `ajna -p "..." > out.txt`. Anything ajna says on its own initiative —
    reclaiming a server an earlier session left running, say — belongs on
    stderr, where it reaches a person and not the file.
    """
    _write(sys.stderr, c("! ", "byellow") + str(msg) + "\n")
    sys.stderr.flush()


def info(msg):
    out(c("· ", "grey") + c(str(msg), "grey"))


# --- spinner ----------------------------------------------------------------

_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


_DRAWING = threading.RLock()
_ASKING = threading.Lock()


class asking:
    """Hold every spinner still while a question is on the screen.

    A tool asks for permission from inside its own spinner, which went on
    drawing over the question and the answer being typed. Only one question is
    asked at a time, since several tools can be running at once.
    """

    count = 0

    def __enter__(self):
        _ASKING.acquire()
        with _DRAWING:
            asking.count += 1
            if Spinner.on_screen:
                raw("\r\x1b[2K")
        return self

    def __exit__(self, *exc):
        with _DRAWING:
            asking.count -= 1
        _ASKING.release()


class Spinner:
    """Single-line status indicator with an elapsed-time counter."""

    on_screen = 0

    def __init__(self, label="thinking"):
        self.label = label
        self._stop = threading.Event()
        self._thread = None
        self._start = 0.0
        self._active = False

    def start(self, label=None):
        if label:
            self.label = label
        if not _ENABLED or not sys.stdout.isatty() or self._active:
            return self
        self._active = True
        Spinner.on_screen += 1
        self._stop.clear()
        self._start = time.time()
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()
        return self

    def _spin(self):
        i = 0
        while not self._stop.is_set():
            elapsed = time.time() - self._start
            frame = _FRAMES[i % len(_FRAMES)]
            line = "%s %s %s" % (
                c(frame, "bcyan"), c(self.label, "grey"),
                c("(%.0fs · esc to interrupt)" % elapsed, "grey"),
            )
            with _DRAWING:
                if asking.count:
                    self._start += 0.08      # time spent on the answer is not the tool's
                else:
                    raw("\r\x1b[2K" + line)
            i += 1
            self._stop.wait(0.08)
        with _DRAWING:
            if not asking.count:
                raw("\r\x1b[2K")

    def update(self, label):
        self.label = label

    def stop(self):
        if not self._active:
            return
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=0.5)
        self._active = False
        Spinner.on_screen -= 1


# --- streaming markdown -----------------------------------------------------

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CODE = re.compile(r"`([^`\n]+)`")
_HEAD = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^(\s*)([-*+])\s+(.*)$")


def _inline(text):
    text = _BOLD.sub(lambda m: c(m.group(1), "bold"), text)
    text = _CODE.sub(lambda m: c(m.group(1), "bcyan"), text)
    return text


def render_line(line):
    """Style one complete markdown line for terminal output."""
    if not _ENABLED:
        return line
    m = _HEAD.match(line)
    if m:
        return c(m.group(2), "bold", "bcyan")
    m = _BULLET.match(line)
    if m:
        return "%s%s %s" % (m.group(1), c("•", "bcyan"), _inline(m.group(3)))
    return _inline(line)


ANSI = re.compile(r"\x1b\[[0-9;]*m")


def visible_length(text):
    """Length as the terminal sees it: escape sequences take no columns."""
    return len(ANSI.sub("", text))


def wrap_ansi(text, columns):
    """Break a styled line at spaces, keeping the active colour across breaks.

    Wrapping has to happen after styling, because that is what actually
    reaches the terminal -- but escape sequences occupy no columns, so a
    plain `textwrap` counts them and breaks far too early. And a break in the
    middle of a colour run has to re-open that colour on the next row, or the
    rest of the paragraph loses its styling.

    Without this the renderer emitted whole paragraphs as single lines and
    left the wrapping to the terminal, which breaks words wherever the edge
    falls: "bataiyen" arriving as "batayei" and then "n." on the next row.
    """
    if columns < 8 or visible_length(text) <= columns:
        return [text]

    lines = []
    current = ""
    used = 0
    style = ""
    for piece in re.split(r"(\s+)", text):
        if not piece:
            continue
        length = visible_length(piece)
        if used + length > columns and current.strip():
            lines.append(current.rstrip())
            current = style
            used = 0
            if not piece.strip():
                continue
        current += piece
        used += length
        for code in ANSI.findall(piece):
            style = "" if code in ("[0m", "[m") else code
    if current.strip():
        lines.append(current.rstrip())
    return lines or [text]


class StreamRenderer:
    """Buffers streamed tokens and emits styled, complete lines.

    Markdown needs whole lines to style correctly, but users want to see
    output as it arrives. Compromise: flush a line the moment it terminates,
    and hold only the trailing partial line, which is printed unstyled so the
    text never appears to stall.

    Erasing that tail again is the subtle part. A partial line long enough to
    wrap occupies several terminal rows, and a single carriage-return erase clears only the last
    one; the rest stay on screen and the finished line prints underneath them,
    which reads as duplicated output. So the tail is previewed only while it
    fits on a single row.
    """

    def __init__(self):
        self.buf = ""
        self.in_code = False
        self._pending = ""   # unstyled tail currently on screen

    def feed(self, chunk):
        if not chunk:
            return
        self.buf += chunk
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self._clear_pending()
            self._emit(line)
        if self.buf and _ENABLED and sys.stdout.isatty():
            self._clear_pending()
            if len(self.buf) < width() - 1:
                self._pending = self.buf
                raw(c(self.buf, "grey") if self.in_code else self.buf)

    def _clear_pending(self):
        if self._pending:
            raw("\r\x1b[2K")
            self._pending = ""

    def _emit(self, line):
        stripped = line.strip()
        if stripped.startswith("```"):
            self.in_code = not self.in_code
            lang = stripped[3:].strip()
            out(c("  " + (lang or "code"), "grey") if self.in_code else c("  ─", "grey"))
            return
        if self.in_code:
            # Code is never wrapped. Breaking a line of code to fit the
            # window changes what it says.
            out(c("  " + line, "bgreen"))
        else:
            rendered = render_line(line)
            for part in wrap_ansi(rendered, max(20, width() - 1)):
                out(part)

    def close(self):
        if self.buf:
            self._clear_pending()
            self._emit(self.buf)
            self.buf = ""
        self.in_code = False


# --- diffs ------------------------------------------------------------------

def diff(old, new, path="", context=3):
    """Coloured unified diff, trimmed to a readable size."""
    import difflib

    lines = list(difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile=path, tofile=path, lineterm="", n=context,
    ))
    if not lines:
        return c("  (no textual change)", "grey")

    shown, added, removed = [], 0, 0
    for line in lines[2:]:
        if line.startswith("+"):
            added += 1
            if len(shown) < 60:
                shown.append(c("  + " + line[1:], "green"))
        elif line.startswith("-"):
            removed += 1
            if len(shown) < 60:
                shown.append(c("  - " + line[1:], "red"))
        elif line.startswith("@@"):
            if len(shown) < 60:
                shown.append(c("  " + line, "grey"))
        elif len(shown) < 60:
            shown.append(c("    " + line[1:], "grey"))

    tail = ""
    if added + removed > 60:
        tail = c("\n  … %d more changed lines" % (added + removed - 60), "grey")
    summary = c("  %d added, %d removed" % (added, removed), "grey")
    return "\n".join(shown) + tail + "\n" + summary


def at_keyboard():
    """Is a person there to answer? Windows calls the null device a terminal too."""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    try:
        import ctypes
        import msvcrt
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(
            ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno())), ctypes.byref(mode)))
    except Exception:
        return True


def _key():
    """One key press: 'up', 'down', 'enter', 'esc', or the character."""
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            return {"H": "up", "P": "down"}.get(msvcrt.getwch(), "")
    else:
        import select
        import termios
        import tty
        fd = sys.stdin.fileno()
        before = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            ch = os.read(fd, 1).decode("latin-1")
            if ch == "\x1b" and select.select([fd], [], [], 0.05)[0]:
                return {"[A": "up", "[B": "down", "OA": "up", "OB": "down"}.get(
                    os.read(fd, 8).decode("latin-1")[:2], "")
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, before)
    if ch == "\x03":
        raise KeyboardInterrupt
    return {"\r": "enter", "\n": "enter", "\x1b": "esc", "": "esc"}.get(ch, ch)


def menu(title, options, key=None):
    """Choose from [(label, detail)] with the arrow keys. Returns an index or None.

    Where keys cannot be read one by one, the options are numbered instead.
    """
    if key is None and not (_ENABLED and at_keyboard() and sys.stdout.isatty()):
        out("  " + c(title, "bold"))
        for n, (label, detail) in enumerate(options, 1):
            out("  %s %s  %s" % (c("%d)" % n, "bcyan"), label, c(detail, "grey")))
        try:
            answer = input(c("  number: ", "byellow")).strip()
        except EOFError:
            return None
        return int(answer) - 1 if answer.isdigit() and 1 <= int(answer) <= len(options) else None

    key, at, drawn = key or _key, 0, 0
    wide = min(max(len(label) for label, _d in options), 40)
    room = max(3, min(len(options), 12))
    while True:
        first = min(max(0, at - room + 1), len(options) - room) if len(options) > room else 0
        wide_now = max(20, width()) - 1
        rows = ["  " + c(title[:wide_now - 2], "bold")]
        for n in range(first, min(first + room, len(options))):
            label, detail = options[n]
            label = label[:40].ljust(wide)[:wide_now - 4]
            detail = " ".join(detail.split())[:max(0, wide_now - 6 - len(label))]
            rows.append("  %s %s  %s" % (c("❯", "bcyan") if n == at else " ",
                                         c(label, "bcyan") if n == at else label, c(detail, "grey")))
        rows.append("  " + c("↑↓ move · Enter choose · Esc back"[:wide_now - 2], "grey"))
        sys.stdout.write(("\x1b[%dA\r\x1b[J" % drawn if drawn else "") + "\n".join(rows) + "\n")
        sys.stdout.flush()
        drawn = len(rows)
        pressed = key()
        if pressed in ("up", "k"):
            at = (at - 1) % len(options)
        elif pressed in ("down", "j", "\t"):
            at = (at + 1) % len(options)
        elif pressed.isdigit() and 1 <= int(pressed) <= len(options):
            at, pressed = int(pressed) - 1, "enter"
        if pressed in ("enter", "esc", "q"):
            chosen = at if pressed == "enter" else None
            sys.stdout.write("\x1b[%dA\r\x1b[J" % drawn)     # leave one line behind, not the whole menu
            out("  %s %s" % (c(title, "bold"), c("› " + (options[at][0] if chosen is not None else "back"), "grey")))
            return chosen


def confirm(prompt, default=False):
    """Yes/no prompt that treats a closed stdin as the default."""
    suffix = " [Y/n] " if default else " [y/N] "
    try:
        ans = input(c("? ", "byellow") + prompt + c(suffix, "grey")).strip().lower()
    except (EOFError, KeyboardInterrupt):
        out("")
        return False
    if not ans:
        return default
    return ans in ("y", "yes")
