"""Record scripts/demo.py's sample as a GIF: a real run, drawn as a terminal.

    python scripts/record_demo.py docs/demo.gif [sample folder]

The sample folder is created and removed again. Give a neutral one such as
D:\\median: tracebacks print its path, and the temp folder has your user name
in it, which this refuses to record.

Uses the configured model (or AJNA_* variables), needs Pillow, and writes
nothing unless the run really fixed the bug: the test must fail before and
pass after. Every character is what the programs printed. Only waiting is
changed: a pause longer than MAX_WAIT is cut to it, and the caption says so.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import demo                                            # noqa: E402

COLS, ROWS, SIZE, PAD = 96, 27, 17, 22
MAX_WAIT = 1.1
TASK = "A test in this folder is failing. Find the bug and fix it."
COLOURS = {None: "#D7DCE5", 30: "#5C6675", 31: "#F07178", 32: "#A5D66F", 33: "#F2A541", 34: "#82AAFF",
           35: "#C792EA", 36: "#6FD3D8", 37: "#D7DCE5", 90: "#7D889B", 91: "#F07178", 92: "#A5D66F",
           93: "#F2A541", 94: "#82AAFF", 95: "#C792EA", 96: "#6FD3D8", 97: "#FFFFFF"}
BACK, BAR = "#14213D", "#0E1830"


def capture(command, cwd, env):
    """[(seconds, text)] as the program printed it, and its exit code."""
    start = time.time()
    proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out, pending = [], b""
    while True:
        chunk = proc.stdout.read1(4096)
        if not chunk:
            break
        pending += chunk
        try:
            text, pending = pending.decode("utf-8"), b""
        except UnicodeDecodeError as exc:              # a character cut in half
            text, pending = pending[:exc.start].decode("utf-8"), pending[exc.start:]
        out.append((time.time() - start, text))
    return out, proc.wait()


class Screen:
    """Just enough terminal: wrapping, scrolling, \\r, clear-line, colours."""

    def __init__(self):
        self.lines, self.x, self.fg, self.bold = [[]], 0, None, False

    def write(self, text):
        for part in re.split(r"(\x1b\[[0-9;?]*[A-Za-z]|\r|\n)", text):
            if part == "\n":
                self.lines.append([])
                self.x = 0
            elif part == "\r":
                self.x = 0
            elif part.startswith("\x1b["):
                self.escape(part[2:-1], part[-1])
            else:
                for ch in part:
                    if ord(ch) < 32 and ch != "\t":
                        continue
                    if self.x >= COLS:
                        self.lines.append([])
                        self.x = 0
                    line = self.lines[-1]
                    line.extend([(" ", None, False)] * (self.x + 1 - len(line)))
                    line[self.x] = (" " if ch == "\t" else ch, self.fg, self.bold)
                    self.x += 1

    def escape(self, args, kind):
        if kind == "K":
            self.lines[-1] = [] if args == "2" else self.lines[-1][:self.x]
        elif kind == "m":
            for code in [int(a or 0) for a in args.split(";") if a.isdigit() or not a]:
                if code == 0:
                    self.fg, self.bold = None, False
                elif code == 1:
                    self.bold = True
                elif code in (39, 22):
                    self.fg, self.bold = (None, self.bold) if code == 39 else (self.fg, False)
                elif code in COLOURS:
                    self.fg = code

    def view(self):
        return tuple(tuple(l) for l in self.lines[-ROWS:])


def fonts():
    from PIL import ImageFont
    names = [("consola.ttf", "consolab.ttf", "seguisym.ttf"),
             ("DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf", "DejaVuSansMono.ttf"),
             ("Menlo.ttc", "Menlo.ttc", "Menlo.ttc")]
    for group in names:
        try:
            return [ImageFont.truetype(n, SIZE) for n in group]
        except OSError:
            continue
    raise SystemExit("no monospace font found")


def draw(view, caption, faces):
    from PIL import Image, ImageDraw
    plain, strong, symbols = faces
    width = plain.getlength("M")
    height = int(SIZE * 1.36)
    missing = plain.getmask("\uffff").getbbox(), plain.getlength("\uffff")
    image = Image.new("RGB", (int(COLS * width) + 2 * PAD, ROWS * height + 2 * PAD + 34), BACK)
    pen = ImageDraw.Draw(image)
    pen.rectangle([0, 0, image.width, 34], fill=BAR)
    for i, colour in enumerate(("#F07178", "#F2A541", "#A5D66F")):
        pen.ellipse([16 + i * 20, 11, 28 + i * 20, 23], fill=colour)
    pen.text((image.width / 2, 17), caption, font=plain, fill="#8C98AD", anchor="mm")
    for row, line in enumerate(view):
        for col, (ch, fg, bold) in enumerate(line):
            if ch == " ":
                continue
            face = strong if bold else plain
            if ord(ch) > 0x2000 and (plain.getmask(ch).getbbox(), plain.getlength(ch)) == missing:
                face = symbols
            pen.text((PAD + col * width, 34 + PAD + row * height), ch, font=face, fill=COLOURS[fg])
    return image


def main(path, project=None):
    if project:
        os.makedirs(project)                           # fails if it exists: nothing of yours is touched
    else:
        project = tempfile.mkdtemp(prefix="ajna-demo-")
    try:
        record(path, project)
    finally:
        shutil.rmtree(project, True)


def record(path, project):
    demo.seed(project)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=root, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
               AJNA_COLOR="always", COLUMNS=str(COLS - 2), PYTHONDONTWRITEBYTECODE="1")
    from ajna import config
    model = config.load().model
    test = [sys.executable, "-m", "unittest"]
    before, failed = capture(test, project, env)
    fix, _code = capture([sys.executable, "-m", "ajna", "--yolo", "-p", TASK], project, env)
    after, still = capture(test, project, env)
    if not failed or still:
        print("".join(t for _s, t in fix)[-3000:])
        raise SystemExit("not recorded: the test %s" % ("did not fail to begin with" if not failed
                                                        else "still fails, so there is nothing to show"))

    printed = "".join(t for _s, t in before + fix + after).lower()
    home = os.path.basename(os.path.expanduser("~")).lower()
    if home in printed or home.replace(" ", "")[:6] + "~" in printed:
        raise SystemExit("not recorded: the output shows your user name; pass a sample folder outside your home")

    screen, frames = Screen(), []                      # frames: [(view, seconds)]

    def show(seconds):
        frames.append((screen.view(), seconds))

    def shell(line, events, rest):
        screen.write("\x1b[92m$\x1b[0m ")
        show(0.5)
        for i in range(0, len(line), 3):
            screen.write("\x1b[1m" + line[i:i + 3] + "\x1b[0m")
            show(0.06)
        screen.write("\n")
        show(0.35)
        last = 0.0
        for at, text in events:
            if at > last:
                view, held = frames[-1]
                frames[-1] = (view, held + min(at - last, MAX_WAIT))
            last = at
            for part in text.splitlines(True):         # a block printed at once still reads in order
                screen.write(part)
                show(0.05)
        view, held = frames[-1]
        frames[-1] = (view, held + rest)

    # unittest's traceback is long; the last lines carry the failure.
    shell("python -m unittest", before, 2.2)
    screen.write("\n")
    shell('ajna --yolo -p "%s"' % TASK, fix, 2.0)
    screen.write("\n")
    shell("python -m unittest", after, 3.5)

    from PIL import ImageDraw
    faces, images, times, previous = fonts(), [], [], None
    took = fix[-1][0] if fix else 0
    caption = "ajna + %s   |   real run, %.0fs, waits shortened" % (model, took)
    for view, seconds in frames:
        if view == previous:
            times[-1] += int(seconds * 1000)
            continue
        previous = view
        images.append(draw(view, caption, faces))
        times.append(max(40, int(seconds * 1000)))
    # One palette for the whole film, from a frame with every colour in it;
    # a palette per frame made the title bar shimmer.
    sample = images[-1].copy()
    pen = ImageDraw.Draw(sample)
    for i, colour in enumerate(list(COLOURS.values()) * 3):
        pen.rectangle([i * 12, sample.height - 40, i * 12 + 11, sample.height], fill=colour)
    palette = sample.quantize(64)
    images = [im.quantize(palette=palette, dither=0) for im in images]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    images[0].save(path, save_all=True, append_images=images[1:], duration=times, loop=0, optimize=True)
    images[-1].convert("RGB").save(os.path.splitext(path)[0] + "-last.png")
    print("%s: %d frames, %.0fs, %d KB; ajna took %.0fs" % (
        path, len(images), sum(times) / 1000, os.path.getsize(path) // 1024, took))


if __name__ == "__main__":
    main(*(sys.argv[1:3] or ["docs/demo.gif"]))
