"""Generate a new image from a folder of images. No training, no GPU.

This is a patch-based non-parametric generative model. It has a lineage and
it is worth naming honestly: Efros & Leung (1999) grew texture one pixel at a
time from patch matches; Image Quilting (2001) did it in tiles; PatchMatch
(2009) made the nearest-patch search fast enough to be interactive; and
"Drop the GAN" (Granot et al., CVPR 2022) showed that pure patch
nearest-neighbours, with no training at all, match a trained single-image GAN.
Nothing here was invented from nothing.

What is new is the engineering, and it is the part that decides whether this
runs at all: the whole thing is standard-library Python on a CPU, in a
process that must start in under a second.

The trick that makes that possible is in `descriptors`. A patch distance is
normally P*P*3 subtract-square-add steps — 147 of them for a 7x7 patch, in
Python, several million times. Instead each patch is reduced to a **census
descriptor**: one bit per pixel, set if that pixel is brighter than the patch
mean. Comparing two patches is then `(a ^ b).bit_count()` — two operations
that run in C on arbitrary-width integers, whatever the patch size. Measured
on this machine that is 30x faster than the elementwise loop, and it is what
turns "a few minutes per image" into "a few seconds".

Census bits carry structure and deliberately throw away brightness, so the
mean colour is kept alongside and scored separately. Structure gets found
fast; colour keeps it honest.
"""

import os
import random

from . import png
from .png import Image

try:                                            # Python 3.10+
    (0).bit_count
    def popcount(value):
        return value.bit_count()
except AttributeError:                          # pragma: no cover
    def popcount(value):
        return bin(value).count("1")


DEFAULT_PATCH = 7
COARSEST = 24               # shortest side of the smallest pyramid level
MAX_LEVELS = 7


# --- pyramid ----------------------------------------------------------------

def downsample(image):
    """Half size, box filtered. Odd dimensions drop the last row/column."""
    w, h = image.width // 2, image.height // 2
    if w < 1 or h < 1:
        return None
    src = image.pixels
    stride = image.width * 3
    out = bytearray(w * h * 3)
    for y in range(h):
        r0 = (y * 2) * stride
        r1 = r0 + stride
        base = y * w * 3
        for x in range(w):
            i0 = r0 + x * 6
            i1 = r1 + x * 6
            o = base + x * 3
            out[o] = (src[i0] + src[i0 + 3] + src[i1] + src[i1 + 3]) >> 2
            out[o + 1] = (src[i0 + 1] + src[i0 + 4]
                          + src[i1 + 1] + src[i1 + 4]) >> 2
            out[o + 2] = (src[i0 + 2] + src[i0 + 5]
                          + src[i1 + 2] + src[i1 + 5]) >> 2
    return png.Image(w, h, out)


def upsample(image, width, height):
    """Bilinear resize to an exact size."""
    if image.width == width and image.height == height:
        return image.copy()
    src = image.pixels
    sw, sh = image.width, image.height
    out = bytearray(width * height * 3)
    x_map = []
    for x in range(width):
        fx = (x + 0.5) * sw / width - 0.5
        x0 = int(fx) if fx >= 0 else -1
        x_map.append((max(0, min(sw - 1, x0)),
                      max(0, min(sw - 1, x0 + 1)),
                      fx - x0))
    for y in range(height):
        fy = (y + 0.5) * sh / height - 0.5
        y0 = int(fy) if fy >= 0 else -1
        ty = fy - y0
        y0c = max(0, min(sh - 1, y0))
        y1c = max(0, min(sh - 1, y0 + 1))
        row0 = y0c * sw * 3
        row1 = y1c * sw * 3
        base = y * width * 3
        for x in range(width):
            x0c, x1c, tx = x_map[x]
            a = row0 + x0c * 3
            b = row0 + x1c * 3
            c = row1 + x0c * 3
            d = row1 + x1c * 3
            o = base + x * 3
            for ch in range(3):
                top = src[a + ch] + (src[b + ch] - src[a + ch]) * tx
                bot = src[c + ch] + (src[d + ch] - src[c + ch]) * tx
                v = int(top + (bot - top) * ty + 0.5)
                out[o + ch] = 0 if v < 0 else (255 if v > 255 else v)
    return png.Image(width, height, out)


def downsample_to(image, width, height):
    """Shrink toward a target by halving first, then resampling.

    Bilinear straight from 900px to 24px samples one pixel in forty and
    reports whatever it happened to land on. Halving repeatedly averages
    everything in between, which is the difference between a coarse level
    that describes the picture and one that describes forty of its pixels.
    """
    while image.width >= width * 2 and image.height >= height * 2:
        smaller = downsample(image)
        if smaller is None:
            break
        image = smaller
    return upsample(image, width, height)


def pyramid(image, coarsest=COARSEST, max_levels=MAX_LEVELS):
    """Coarsest first. Stops when the shorter side would go under `coarsest`."""
    levels = [image]
    while len(levels) < max_levels:
        smaller = downsample(levels[-1])
        if smaller is None or min(smaller.width, smaller.height) < coarsest:
            break
        levels.append(smaller)
    levels.reverse()
    return levels


# --- descriptors ------------------------------------------------------------

def luma_plane(image):
    """One byte of brightness per pixel. Integer weights, no float per pixel."""
    src = image.pixels
    n = image.width * image.height
    out = bytearray(n)
    for i in range(n):
        j = i * 3
        out[i] = (src[j] * 77 + src[j + 1] * 150 + src[j + 2] * 29) >> 8
    return out


def descriptors(image, patch):
    """Census descriptor and mean colour for every patch position.

    Returns (codes, means, positions_wide, positions_high) where `codes[k]`
    is an integer of `patch*patch` bits — bit set where that pixel is
    brighter than the patch mean — and `means[k]` is (r, g, b) averaged over
    the patch.

    The census bit is the whole performance argument. It survives a change in
    overall brightness, which is what you want when matching structure, and
    it reduces a distance that costs 147 Python operations to one that costs
    an XOR and a popcount.
    """
    w, h = image.width, image.height
    pw, ph = w - patch + 1, h - patch + 1
    if pw < 1 or ph < 1:
        return [], [], 0, 0

    luma = luma_plane(image)
    src = image.pixels
    area = patch * patch
    codes = []
    means = []
    rows = range(patch)
    for y in range(ph):
        for x in range(pw):
            total = 0
            sr = sg = sb = 0
            window = []
            for dy in rows:
                base = (y + dy) * w + x
                cbase = base * 3
                for dx in rows:
                    v = luma[base + dx]
                    window.append(v)
                    total += v
                    o = cbase + dx * 3
                    sr += src[o]
                    sg += src[o + 1]
                    sb += src[o + 2]
            mean = total // area
            code = 0
            bit = 1
            for v in window:
                if v > mean:
                    code |= bit
                bit <<= 1
            codes.append(code)
            means.append((sr // area, sg // area, sb // area))
    return codes, means, pw, ph


# --- the model --------------------------------------------------------------

class Corpus:
    """Every source image at one pyramid level, indexed by patch."""

    __slots__ = ("images", "codes", "means", "wide", "high", "patch", "total")

    def __init__(self, images, patch):
        self.images = images
        self.patch = patch
        self.codes = []
        self.means = []
        self.wide = []
        self.high = []
        for image in images:
            codes, means, pw, ph = descriptors(image, patch)
            self.codes.append(codes)
            self.means.append(means)
            self.wide.append(pw)
            self.high.append(ph)
        self.total = sum(len(c) for c in self.codes)

    def usable(self):
        return self.total > 0


COLOUR_WEIGHT = 6       # a full-scale colour miss should outweigh structure


def _score(corpus, s, index, code, mean):
    """Hamming on structure plus a weighted mean-colour miss."""
    other = corpus.means[s][index]
    colour = (abs(other[0] - mean[0]) + abs(other[1] - mean[1])
              + abs(other[2] - mean[2]))
    return popcount(corpus.codes[s][index] ^ code) + (colour * COLOUR_WEIGHT >> 5)


def match_field(target, corpus, rng, iterations=4, field=None):
    """PatchMatch: for each target patch, a source patch that resembles it.

    The field is (source, x, y) per target position. Random guesses are
    refined by propagation — a good match for my neighbour is probably a good
    match for me, one pixel over — and by random search in shrinking rings
    around the current best. That is what keeps this O(patches) per pass
    instead of O(patches * corpus).
    """
    patch = corpus.patch
    codes, means, tw, th = descriptors(target, patch)
    if not codes or not corpus.usable():
        return None, None, tw, th

    sources = len(corpus.codes)
    live = [s for s in range(sources) if corpus.codes[s]]
    if not live:
        return None, None, tw, th

    count = tw * th
    if field is None or len(field) != count:
        field = []
        for _ in range(count):
            s = rng.choice(live)
            field.append((s, rng.randrange(corpus.wide[s]),
                          rng.randrange(corpus.high[s])))

    best = [0] * count
    for k in range(count):
        s, sx, sy = field[k]
        best[k] = _score(corpus, s, sy * corpus.wide[s] + sx, codes[k], means[k])

    for iteration in range(iterations):
        forward = iteration % 2 == 0
        order = range(count) if forward else range(count - 1, -1, -1)
        for k in order:
            y, x = divmod(k, tw)
            code, mean = codes[k], means[k]

            # Propagate from the neighbour we have already solved. Going
            # forward that is the patch to the left and the one above, and
            # their match shifted one pixel our way; going backward it is the
            # right and below, shifted the other way. `step` is -1 on the
            # forward pass because the neighbour sits at x - 1.
            if forward:
                candidates = ((k - 1, 1, 0) if x > 0 else None,
                              (k - tw, 0, 1) if y > 0 else None)
            else:
                candidates = ((k + 1, -1, 0) if x < tw - 1 else None,
                              (k + tw, 0, -1) if y < th - 1 else None)

            for candidate in candidates:
                if candidate is None:
                    continue
                neighbour, dx, dy = candidate
                s, sx, sy = field[neighbour]
                nx, ny = sx + dx, sy + dy
                if not (0 <= nx < corpus.wide[s] and 0 <= ny < corpus.high[s]):
                    continue
                score = _score(corpus, s, ny * corpus.wide[s] + nx, code, mean)
                if score < best[k]:
                    best[k] = score
                    field[k] = (s, nx, ny)

            # Random search: rings around the current best, halving each time,
            # plus an occasional jump to a different source image.
            s, sx, sy = field[k]
            radius = max(corpus.wide[s], corpus.high[s])
            while radius > 1:
                nx = sx + rng.randint(-radius, radius)
                ny = sy + rng.randint(-radius, radius)
                if 0 <= nx < corpus.wide[s] and 0 <= ny < corpus.high[s]:
                    score = _score(corpus, s, ny * corpus.wide[s] + nx,
                                   code, mean)
                    if score < best[k]:
                        best[k] = score
                        field[k] = (s, nx, ny)
                        sx, sy = nx, ny
                radius >>= 1

            if len(live) > 1 and rng.random() < 0.15:
                other = rng.choice(live)
                nx = rng.randrange(corpus.wide[other])
                ny = rng.randrange(corpus.high[other])
                score = _score(corpus, other, ny * corpus.wide[other] + nx,
                               code, mean)
                if score < best[k]:
                    best[k] = score
                    field[k] = (other, nx, ny)

    return field, best, tw, th


def vote(field, corpus, tw, th, width, height):
    """Rebuild the image by averaging every matched patch that covers a pixel.

    Overlapping votes are what remove the seams. A patch-based synthesiser
    that writes each match down whole produces a tiled quilt; averaging the
    stack is the difference between "cut from" and "made of".
    """
    patch = corpus.patch
    acc_r = [0] * (width * height)
    acc_g = [0] * (width * height)
    acc_b = [0] * (width * height)
    hits = [0] * (width * height)

    for k in range(tw * th):
        s, sx, sy = field[k]
        image = corpus.images[s]
        src = image.pixels
        sw = image.width
        ty, tx = divmod(k, tw)
        for dy in range(patch):
            srow = ((sy + dy) * sw + sx) * 3
            trow = (ty + dy) * width + tx
            for dx in range(patch):
                o = srow + dx * 3
                t = trow + dx
                acc_r[t] += src[o]
                acc_g[t] += src[o + 1]
                acc_b[t] += src[o + 2]
                hits[t] += 1

    out = bytearray(width * height * 3)
    for i in range(width * height):
        n = hits[i]
        if n:
            o = i * 3
            out[o] = acc_r[i] // n
            out[o + 1] = acc_g[i] // n
            out[o + 2] = acc_b[i] // n
    return png.Image(width, height, out)


def _blend(a, b, amount):
    """`amount` of b mixed into a, both the same size."""
    if amount <= 0.0:
        return a
    if amount >= 1.0:
        return b.copy()
    out = bytearray(len(a.pixels))
    pa, pb = a.pixels, b.pixels
    for i in range(len(out)):
        out[i] = int(pa[i] + (pb[i] - pa[i]) * amount + 0.5)
    return Image(a.width, a.height, out)


def _seed_image(sources, width, height, rng, layout=0.0, guide=None):
    """A first guess at the coarsest level: one source, blocks displaced.

    Starting from noise wastes the coarse level finding out that the picture
    should look roughly like the corpus. Starting from a verbatim source
    makes the result a copy. Blocks of a source, moved around, is neither.

    `layout` is how far they move, and it is the honest knob on this whole
    method. This model reproduces local texture and palette; it has no notion
    of global composition. Measured on a corpus of photographs that all share
    one — a bright crescent on a dark ground — the output at layout=0 keeps
    the colour and the light and loses the crescent entirely.

    So: 0 remixes the material into a new arrangement, 1 keeps the coarse
    arrangement of one source and revoices its detail from the whole corpus.
    Neither is the right answer in general. Which one you want depends on
    whether the corpus is a texture or a composition, and the caller knows
    that and this function does not.
    """
    base = upsample(guide if guide is not None else rng.choice(sources),
                    width, height)
    if layout >= 1.0:
        return base

    block = max(2, min(width, height) // 4)
    reach = 1.0 - max(0.0, min(1.0, layout))
    out = base.copy()
    for by in range(0, height, block):
        for bx in range(0, width, block):
            span_x = int((width - block) * reach)
            span_y = int((height - block) * reach)
            sx = bx + rng.randint(-span_x, span_x) if span_x else bx
            sy = by + rng.randint(-span_y, span_y) if span_y else by
            sx = max(0, min(width - 1, sx))
            sy = max(0, min(height - 1, sy))
            for dy in range(min(block, height - by)):
                for dx in range(min(block, width - bx)):
                    r, g, b = base.get(min(width - 1, sx + dx),
                                       min(height - 1, sy + dy))
                    out.set(bx + dx, by + dy, r, g, b)
    return out


def synthesise(sources, width=None, height=None, patch=DEFAULT_PATCH,
               iterations=4, passes=2, seed=None, progress=None,
               layout=0.0, guide=None, hold=0.0):
    """Make one new image out of a list of source Images.

    Coarse to fine: solve the picture at 24 pixels across, where a patch
    covers a third of it and the layout gets decided, then carry that upward
    and let each finer level fill in detail it cannot change the shape of.
    """
    if not sources:
        raise ValueError("no source images")

    rng = random.Random(seed)
    width = width or max(s.width for s in sources)
    height = height or max(s.height for s in sources)

    pyramids = [pyramid(s) for s in sources]
    levels = min(len(p) for p in pyramids)
    pyramids = [p[-levels:] if len(p) > levels else p for p in pyramids]

    current = None
    for level in range(levels):
        scale = 2 ** (levels - 1 - level)
        lw = max(patch + 1, width // scale)
        lh = max(patch + 1, height // scale)
        level_sources = [p[level] for p in pyramids]
        corpus = Corpus(level_sources, patch)
        if not corpus.usable():
            continue

        if current is None:
            current = _seed_image(
                level_sources, lw, lh, rng, layout,
                guide=downsample_to(guide, lw, lh) if guide else None)
        else:
            current = upsample(current, lw, lh)

        # Holding the content is the whole difference between restyling a
        # picture and replacing it, and it has to happen twice per level.
        #
        # Before matching, so the search looks for patches that resemble the
        # content. After voting, because `vote` rewrites every pixel from the
        # corpus — hold it only before, and the content survives merely as an
        # influence on which patches were chosen, which on a uniform corpus is
        # no influence at all. Measured: with the blend only before the match,
        # fidelity 0.2 and 0.9 produced byte-identical output on a plain
        # striped fixture, while looking convincingly different on
        # photographs. The knob was working where it was easy to see and
        # doing nothing where it was not.
        held = downsample_to(guide, lw, lh) if guide is not None else None
        if held is not None and hold > 0.0:
            current = _blend(current, held, hold)

        field = None
        for _ in range(passes):
            field, best, tw, th = match_field(current, corpus, rng,
                                              iterations=iterations,
                                              field=field)
            if field is None:
                break
            current = vote(field, corpus, tw, th, lw, lh)
            if held is not None and hold > 0.0:
                current = _blend(current, held, hold)
        if progress:
            progress(level + 1, levels, lw, lh)

    if current is None:
        raise ValueError("every source image is smaller than the patch size")
    return upsample(current, width, height)


# --- loading ----------------------------------------------------------------

def load_folder(folder, limit=64, max_side=256):
    """Read every PNG in a folder, shrinking anything oversized.

    The size cap is not politeness. Patch count grows with area, and the
    search is linear in patch count, so a folder of 4000-pixel photographs
    turns a five-second job into an hour without changing the result — the
    model works on texture and layout, both of which survive downscaling.
    """
    found = []
    names = sorted(os.listdir(folder))
    for name in names:
        if not name.lower().endswith(".png"):
            continue
        path = os.path.join(folder, name)
        try:
            image = png.read(path)
        except Exception:                                   # noqa: BLE001
            continue
        while max(image.width, image.height) > max_side:
            smaller = downsample(image)
            if smaller is None:
                break
            image = smaller
        found.append((name, image))
        if len(found) >= limit:
            break
    return found
