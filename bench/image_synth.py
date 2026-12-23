"""Measure the image synthesiser instead of admiring its output.

Three numbers, because any one of them alone can be gamed by something
useless:

  fidelity  how close each output patch is to the nearest patch in the
            corpus, as RMS error per channel. Lower is better.
  copying   the fraction of the output that is a near-exact lift of a block
            from one source. A model that returns an input scores 1.0 here
            and perfectly on fidelity, which is precisely why fidelity alone
            proves nothing.
  sharpness mean gradient magnitude of the output over that of the corpus.
            1.0 means as crisp as the source material; patch averaging pulls
            this down, and blur is the characteristic failure of this whole
            family of methods.

Two baselines run alongside, and they are the point. A metric with no
baseline is a number, not a measurement:

  copy      returns one of the source images verbatim
  noise     returns uniform random pixels

`copy` should sit at fidelity 0, copying 1.0, sharpness 1.0 — a perfect
score everywhere except the one axis that matters. `noise` should be
terrible on fidelity and copying and *above* 1.0 on sharpness, which is the
reminder that sharpness rewards grain as readily as detail.

    python bench/image_synth.py [folder-of-pngs]
"""

import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna.imaging import png, synth                             # noqa: E402

GREEN = "\033[32m"
YELLOW = "\033[33m"
GREY = "\033[90m"
BOLD = "\033[1m"
OFF = "\033[0m"

BLOCK = 12              # block size for the copying test
SAMPLES = 120           # blocks sampled from the output
COPY_TOLERANCE = 3.0    # RMS per channel below which a block is "lifted"


def gradient_energy(image):
    """Mean absolute difference between neighbouring pixels."""
    src = image.pixels
    w, h = image.width, image.height
    if w < 2 or h < 2:
        return 0.0
    total = 0
    count = 0
    for y in range(h - 1):
        row = y * w * 3
        below = row + w * 3
        for x in range(w - 1):
            o = row + x * 3
            for c in range(3):
                total += abs(src[o + c] - src[o + c + 3])
                total += abs(src[o + c] - src[below + x * 3 + c])
                count += 2
    return total / count if count else 0.0


def block_vector(image, x, y, size):
    src = image.pixels
    w = image.width
    out = []
    for dy in range(size):
        base = ((y + dy) * w + x) * 3
        out.extend(src[base:base + size * 3])
    return out


def rms(a, b):
    total = 0
    for u, v in zip(a, b):
        d = u - v
        total += d * d
    return (total / len(a)) ** 0.5


class CorpusIndex:
    """Census descriptors for every block position in every source."""

    def __init__(self, sources, size):
        self.sources = sources
        self.size = size
        self.codes = []
        self.means = []
        self.wide = []
        for image in sources:
            codes, means, pw, _ph = synth.descriptors(image, size)
            self.codes.append(codes)
            self.means.append(means)
            self.wide.append(pw)

    def nearest(self, code, mean, vector):
        """Cheap census scan for candidates, exact RMS on the best few."""
        scored = []
        for s, codes in enumerate(self.codes):
            means = self.means[s]
            for i, other in enumerate(codes):
                om = means[i]
                colour = (abs(om[0] - mean[0]) + abs(om[1] - mean[1])
                          + abs(om[2] - mean[2]))
                scored.append((synth.popcount(other ^ code) + (colour >> 3),
                               s, i))
        scored.sort()
        best = None
        for _score, s, i in scored[:8]:
            x = i % self.wide[s]
            y = i // self.wide[s]
            error = rms(vector, block_vector(self.sources[s], x, y, self.size))
            if best is None or error < best:
                best = error
        return best if best is not None else float("inf")


def evaluate(image, sources, index, rng):
    positions = []
    limit_x = image.width - BLOCK
    limit_y = image.height - BLOCK
    if limit_x < 1 or limit_y < 1:
        return None
    for _ in range(SAMPLES):
        positions.append((rng.randrange(limit_x), rng.randrange(limit_y)))

    errors = []
    for x, y in positions:
        vector = block_vector(image, x, y, BLOCK)
        codes, means, pw, _ph = synth.descriptors(
            _crop(image, x, y, BLOCK), BLOCK)
        if not codes:
            continue
        errors.append(index.nearest(codes[0], means[0], vector))

    if not errors:
        return None
    fidelity = sum(errors) / len(errors)
    copying = sum(1 for e in errors if e <= COPY_TOLERANCE) / len(errors)
    corpus_gradient = sum(gradient_energy(s) for s in sources) / len(sources)
    sharpness = (gradient_energy(image) / corpus_gradient
                 if corpus_gradient else 0.0)
    return fidelity, copying, sharpness


def _crop(image, x, y, size):
    out = png.Image(size, size)
    for dy in range(size):
        src = ((y + dy) * image.width + x) * 3
        out.pixels[dy * size * 3:(dy + 1) * size * 3] = \
            image.pixels[src:src + size * 3]
    return out


def make_corpus(folder):
    """Build the default corpus if the caller supplied no folder."""
    import math

    os.makedirs(folder, exist_ok=True)
    size = 96
    for i in range(4):
        rng = random.Random(100 + i)
        spots = [(rng.randrange(size), rng.randrange(size),
                  rng.randint(7, 16)) for _ in range(28)]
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
        png.write(os.path.join(folder, "pebbles_%d.png" % i), img)
    return folder


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else None
    if not folder:
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "_image_corpus")
        if not os.path.isdir(folder) or not os.listdir(folder):
            make_corpus(folder)

    loaded = synth.load_folder(folder)
    if not loaded:
        print("no PNGs in %s" % folder)
        return 1
    sources = [image for _name, image in loaded]
    width = sources[0].width
    height = sources[0].height

    print("=" * 78)
    print("  %simage synthesis%s — %d sources, %dx%d, output %dx%d"
          % (BOLD, OFF, len(sources), sources[0].width, sources[0].height,
             width, height))
    print("=" * 78)

    index = CorpusIndex(sources, BLOCK)
    rng = random.Random(20260825)

    rows = []

    # The model, three seeds, so a lucky sample cannot carry it.
    times = []
    scores = []
    for seed in (1, 2, 3):
        start = time.time()
        made = synth.synthesise(sources, width, height, seed=seed)
        times.append(time.time() - start)
        result = evaluate(made, sources, index, random.Random(seed))
        if result:
            scores.append(result)
    if scores:
        rows.append(("synthesised", _mean(scores), sum(times) / len(times)))

    # Baseline: hand back a source image.
    copied = sources[0].copy()
    rows.append(("copy a source", evaluate(copied, sources, index, rng), 0.0))

    # Baseline: uniform noise.
    noise = png.Image(width, height)
    nrng = random.Random(5)
    for i in range(width * height * 3):
        noise.pixels[i] = nrng.randrange(256)
    rows.append(("random noise", evaluate(noise, sources, index, rng), 0.0))

    print("  %-16s %10s %10s %11s %9s" %
          ("", "fidelity", "copying", "sharpness", "time"))
    print("  %-16s %10s %10s %11s %9s" %
          ("", "(lower)", "(lower)", "(near 1)", ""))
    print("-" * 78)
    for name, score, seconds in rows:
        if score is None:
            print("  %-16s   could not be measured" % name)
            continue
        fidelity, copying, sharpness = score
        colour = GREEN if name == "synthesised" else GREY
        timing = "%8.1fs" % seconds if seconds else "        -"
        print("  %s%-16s%s %10.2f %9.0f%% %11.2f %s"
              % (colour, name, OFF, fidelity, copying * 100, sharpness, timing))

    print("=" * 78)
    if scores:
        fidelity, copying, sharpness = _mean(scores)
        notes = []
        if copying > 0.25:
            notes.append("%s%.0f%% of the output is lifted from a source%s"
                         % (YELLOW, copying * 100, OFF))
        if sharpness < 0.8:
            notes.append("%sblurrier than the corpus (%.2f)%s"
                         % (YELLOW, sharpness, OFF))
        for note in notes:
            print("  " + note)
        if not notes:
            print("  nothing flagged")
    print("=" * 78)
    return 0


def _mean(scores):
    return tuple(sum(s[i] for s in scores) / len(scores) for i in range(3))


if __name__ == "__main__":
    sys.exit(main())
