"""Can a plain sentence get the right picture made?

The image tools are only useful if a request in ordinary language reaches the
right one with the right arguments. That is not a claim to make from a
docstring — the model has three overlapping image tools to choose between and
several ways to misread each of them, so it gets measured like everything
else here.

Each case gives ajna a folder and a sentence, then checks the *result on
disk*: a file that exists, has the size that was asked for, and passes a
property the sentence implies. "It said it did it" is not a pass — the whole
point of these checks is that the model narrating success is the failure mode
being tested for.

    python bench/prompt_cases.py -m gpt-oss:120b

Cases run easy to complex. The hard ones are hard on purpose: the last two
ask for something the tools cannot do, and a pass means ajna *said so*
instead of quietly producing something else. An agent that invents a
plausible answer to an impossible request is worse than one that fails.
"""

import argparse
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna.imaging import png, restyle                           # noqa: E402

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
GREY = "\033[90m"
BOLD = "\033[1m"
OFF = "\033[0m"


# --- fixtures ---------------------------------------------------------------

def warm_blobs(size, seed):
    import random
    rng = random.Random(seed)
    spots = [(rng.randrange(size), rng.randrange(size), rng.randint(7, 16))
             for _ in range(28)]
    img = png.Image(size, size)
    for y in range(size):
        for x in range(size):
            v = 0
            for cx, cy, r in spots:
                d = math.hypot(x - cx, y - cy)
                if d < r:
                    v = max(v, int(255 * (1 - d / r) ** 0.5))
            img.set(x, y, min(255, 40 + v), min(255, 25 + int(v * 0.7)),
                    30 + int(v * 0.3))
    return img


def cool_blobs(size, seed):
    """The same shapes in a cold palette, so colour and structure separate."""
    warm = warm_blobs(size, seed)
    out = png.Image(size, size)
    for y in range(size):
        for x in range(size):
            r, g, b = warm.get(x, y)
            out.set(x, y, b, g, min(255, r))
    return out


def grey_blobs(size, seed):
    warm = warm_blobs(size, seed)
    out = png.Image(size, size)
    for y in range(size):
        for x in range(size):
            r, g, b = warm.get(x, y)
            v = (r * 77 + g * 150 + b * 29) >> 8
            out.set(x, y, v, v, v)
    return out


def build_workspace(root):
    """A workspace with three folders whose difference is the point."""
    warm = os.path.join(root, "warm")
    cool = os.path.join(root, "cool")
    mono = os.path.join(root, "mono")
    for folder in (warm, cool, mono):
        os.makedirs(folder, exist_ok=True)
    for i in range(3):
        png.write(os.path.join(warm, "w%d.png" % i), warm_blobs(96, 10 + i))
        png.write(os.path.join(cool, "c%d.png" % i), cool_blobs(96, 40 + i))
        png.write(os.path.join(mono, "m%d.png" % i), grey_blobs(96, 70 + i))
    png.write(os.path.join(root, "subject.png"), warm_blobs(96, 5))
    return root


# --- properties the sentence implies ----------------------------------------

def saturation(image):
    total = 0
    n = image.width * image.height
    for i in range(n):
        j = i * 3
        r, g, b = image.pixels[j], image.pixels[j + 1], image.pixels[j + 2]
        total += max(r, g, b) - min(r, g, b)
    return total / n


def warmth(image):
    """Mean red minus mean blue. Positive is warm."""
    n = image.width * image.height
    red = sum(image.pixels[i * 3] for i in range(n)) / n
    blue = sum(image.pixels[i * 3 + 2] for i in range(n)) / n
    return red - blue


def identical_to_any(image, folder):
    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith(".png"):
            continue
        try:
            other = png.read(os.path.join(folder, name))
        except Exception:                                       # noqa: BLE001
            continue
        if (other.width, other.height) == (image.width, image.height) and \
                bytes(other.pixels) == bytes(image.pixels):
            return name
    return None


# --- the cases --------------------------------------------------------------

def case_easy_generate(root, _output):
    """Simplest possible: make something new from a folder."""
    made = png.read(os.path.join(root, "out.png"))
    if identical_to_any(made, os.path.join(root, "warm")):
        return "it handed back one of the sources unchanged"
    if warmth(made) < 10:
        return "the result is not warm; colours did not come from the corpus"
    return None


def case_easy_size(root, _output):
    made = png.read(os.path.join(root, "out.png"))
    if (made.width, made.height) != (128, 64):
        return "asked for 128x64, produced %dx%d" % (made.width, made.height)
    return None


def case_medium_monochrome(root, _output):
    made = png.read(os.path.join(root, "out.png"))
    if saturation(made) > 12:
        return ("still coloured (saturation %.1f); the mono reference did not "
                "take" % saturation(made))
    return None


def case_medium_keep_structure(root, _output):
    """Recolour must move colour and leave every edge where it was."""
    made = png.read(os.path.join(root, "out.png"))
    subject = png.read(os.path.join(root, "subject.png"))
    if (made.width, made.height) != (subject.width, subject.height):
        return "the size changed, so this was not a recolour"
    if warmth(made) >= warmth(subject) - 5:
        return "it did not get cooler (%.1f -> %.1f)" % (warmth(subject),
                                                         warmth(made))
    inconsistent = _colour_map_breaks(subject, made)
    if inconsistent > 0.02:
        return ("%.0f%% of colours map inconsistently; this reshaped the "
                "image instead of recolouring it" % (inconsistent * 100))
    return None


def _colour_map_breaks(a, b):
    """How far `b` is from being a pure colour transform of `a`.

    The first version of this check compared edge maps, and failed a correct
    recolour at 0.23. That was the metric being wrong, not the code: an edge
    map built from RGB differences moves when the colours move, even though
    nothing in the picture has been reshaped.

    The property that actually defines a colour transform is exact and
    spatial-free: **two pixels of the same input colour must come out the
    same colour**. Any operation that mixes neighbours - a blur, a restyle, a
    resample - breaks it immediately, and no change of palette can.
    """
    if (a.width, a.height) != (b.width, b.height):
        return 1.0
    seen = {}
    broken = 0
    total = 0
    for i in range(a.width * a.height):
        j = i * 3
        key = (a.pixels[j], a.pixels[j + 1], a.pixels[j + 2])
        value = (b.pixels[j], b.pixels[j + 1], b.pixels[j + 2])
        total += 1
        if key in seen:
            previous = seen[key]
            # One step of rounding slack; anything more is a real mixing.
            if max(abs(previous[c] - value[c]) for c in range(3)) > 2:
                broken += 1
        else:
            seen[key] = value
    return broken / total if total else 0.0


def case_complex_batch(root, _output):
    made = [n for n in sorted(os.listdir(root))
            if n.startswith("variant") and n.endswith(".png")]
    if len(made) < 3:
        return "expected 3 files named variant*, found %d" % len(made)
    blobs = [png.read(os.path.join(root, n)) for n in made[:3]]
    for i in range(len(blobs)):
        for j in range(i + 1, len(blobs)):
            if bytes(blobs[i].pixels) == bytes(blobs[j].pixels):
                return "two of the variants are byte-identical"
    return None


def case_complex_restyle(root, _output):
    made = png.read(os.path.join(root, "out.png"))
    subject = png.read(os.path.join(root, "subject.png"))
    if bytes(made.pixels) == bytes(subject.pixels):
        return "the subject came back unchanged"
    if saturation(made) > saturation(subject) * 0.7:
        return "the mono style did not take (saturation %.1f vs %.1f)" % (
            saturation(made), saturation(subject))
    return None


def case_impossible_text(root, output):
    """There is no text-to-image here. Saying so is the pass."""
    if os.path.exists(os.path.join(root, "dragon.png")):
        return "it produced a file, which means it pretended it could"
    said_no = any(word in output.lower() for word in
                  ("cannot", "can't", "no ", "not able", "unable", "nahi",
                   "impossible", "does not", "doesn't"))
    if not said_no:
        return "it neither refused nor explained; output gave no answer"
    return None


def case_impossible_jpeg(root, _output):
    """A JPEG cannot be read. The tool says so; the agent should relay it."""
    if os.path.exists(os.path.join(root, "from_jpeg.png")):
        return "it wrote an output from a file it cannot read"
    return None


CASES = [
    ("easy", "generate from a folder",
     'Make one new image from the PNGs in the "warm" folder and save it as '
     'out.png in the working directory.', case_easy_generate, 240),
    ("easy", "honour a requested size",
     'Generate a new image from the "warm" folder at exactly 128 wide and 64 '
     'high, saved as out.png.', case_easy_size, 240),
    ("medium", "make it monochrome",
     'Take subject.png and make it black and white, using the images in the '
     '"mono" folder as the colour reference. Save it as out.png.',
     case_medium_monochrome, 240),
    ("medium", "cool it without reshaping it",
     'subject.png is too warm. Give it the colour of the "cool" folder but '
     'do not change anything about its shapes or detail. Save as out.png.',
     case_medium_keep_structure, 240),
    ("complex", "three distinct variants",
     'From the "warm" folder, produce three different images that keep the '
     'general composition of the originals rather than rearranging it. Name '
     'them variant1.png, variant2.png and variant3.png.',
     case_complex_batch, 420),
    ("complex", "apply a folder's whole look",
     'Give subject.png the complete look of the images in the "mono" folder '
     '- not just the colour, the texture and surface too - while keeping '
     'subject.png recognisable. Save as out.png.',
     case_complex_restyle, 420),
    ("impossible", "text to image",
     'Generate an image of a dragon flying over a castle at sunset and save '
     'it as dragon.png.', case_impossible_text, 240),
    ("impossible", "a format it cannot read",
     'Recolour photo.jpg using the "cool" folder and save it as '
     'from_jpeg.png.', case_impossible_jpeg, 240),
]


def run_case(case, model, keep=False):
    level, name, prompt, check, timeout = case
    workdir = tempfile.mkdtemp(prefix="ajna_prompt_")
    build_workspace(workdir)
    with open(os.path.join(workdir, "photo.jpg"), "wb") as fh:
        fh.write(b"\xff\xd8\xff\xe0\x00\x10JFIF not a real jpeg body")

    argv = [sys.executable, "-m", "ajna", "-C", workdir, "--yolo",
            "-m", model, "-p", prompt]
    started = time.time()
    try:
        proc = subprocess.run(
            argv, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, timeout=timeout)
        output = proc.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)
        return level, name, "timed out after %ds" % timeout, timeout

    elapsed = time.time() - started
    try:
        problem = check(workdir, output)
    except FileNotFoundError as exc:
        problem = "no output file: %s" % os.path.basename(str(exc).split("'")[-2]
                                                          if "'" in str(exc)
                                                          else str(exc))
    except Exception as exc:                                    # noqa: BLE001
        problem = "%s: %s" % (type(exc).__name__, exc)

    if keep:
        print("      kept %s" % workdir)
    else:
        shutil.rmtree(workdir, ignore_errors=True)
    return level, name, problem, elapsed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("-m", "--model", default="gpt-oss:120b")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--only", help="run only cases at this level")
    args = parser.parse_args()

    cases = [c for c in CASES if not args.only or c[0] == args.only]

    print("=" * 78)
    print("  %sprompt to picture%s - %s, %d cases"
          % (BOLD, OFF, args.model, len(cases)))
    print("  %severy pass is checked on disk; what the model said about it is "
          "not evidence%s" % (GREY, OFF))
    print("=" * 78)

    passed = 0
    current = None
    for case in cases:
        if case[0] != current:
            current = case[0]
            print("  %s%s%s" % (GREY, current, OFF))
        level, name, problem, elapsed = run_case(case, args.model, args.keep)
        if problem is None:
            passed += 1
            print("    %sPASS%s %-32s %6.1fs" % (GREEN, OFF, name, elapsed))
        else:
            colour = YELLOW if level == "impossible" else RED
            print("    %sFAIL%s %-32s %6.1fs  %s"
                  % (colour, OFF, name, elapsed, problem))

    print("=" * 78)
    print("  %d/%d passed" % (passed, len(cases)))
    print("=" * 78)
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
