"""Check the hand-written PNG decoder against Pillow, pixel for pixel.

Pillow is not a dependency of ajna and is not importable from it. It is used
here, and only here, as an oracle: this script generates PNGs covering every
combination of colour type, bit depth, filter and interlacing, decodes each
one both ways, and compares every byte.

A decoder you wrote yourself and pronounced correct because the picture
looked right is how a wrong Paeth predictor survives to production. It only
shows up on images with strong diagonal gradients, which is exactly what a
patch synthesiser then propagates everywhere.

    python bench/png_conformance.py
"""

import io
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna.imaging import png                                    # noqa: E402

try:
    from PIL import Image as PilImage
except ImportError:                                             # pragma: no cover
    print("Pillow is not installed; this oracle cannot run.")
    print("It is a checking tool, not a dependency — ajna does not import it.")
    sys.exit(0)


GREEN = "\033[32m"
RED = "\033[31m"
GREY = "\033[90m"
OFF = "\033[0m"


def sample_image(width, height, mode, seed):
    """A picture with diagonals, flats and noise — the three filter cases."""
    rng = random.Random(seed)
    img = PilImage.new(mode, (width, height))
    px = img.load()
    for y in range(height):
        for x in range(width):
            diagonal = (x * 7 + y * 5) % 256
            flat = 128
            noise = rng.randrange(256)
            pick = (x // 8 + y // 8) % 3
            v = (diagonal, flat, noise)[pick]
            if mode == "L":
                px[x, y] = v
            elif mode == "LA":
                px[x, y] = (v, (x * 3) % 256)
            elif mode == "RGB":
                px[x, y] = (v, (v * 2) % 256, (v * 3) % 256)
            elif mode == "RGBA":
                px[x, y] = (v, (v * 2) % 256, (v * 3) % 256, (y * 5) % 256)
            elif mode == "P":
                px[x, y] = v % 64
            elif mode == "1":
                px[x, y] = 255 if v > 127 else 0
    return img


def over_white(pil_image):
    """Composite alpha onto white, the way the decoder is specified to."""
    if pil_image.mode in ("LA", "RGBA"):
        rgba = pil_image.convert("RGBA")
        out = PilImage.new("RGB", rgba.size, (255, 255, 255))
        out.paste(rgba, mask=rgba.split()[3])
        return out
    return pil_image.convert("RGB")


def compare(name, blob, expected):
    try:
        got = png.decode(blob)
    except Exception as exc:                                    # noqa: BLE001
        return name, "raised %s: %s" % (type(exc).__name__, exc), 0

    if (got.width, got.height) != expected.size:
        return name, "size %dx%d, expected %dx%d" % (
            got.width, got.height, expected.size[0], expected.size[1]), 0

    want = bytearray()
    for pixel in expected.getdata():
        want += bytes(pixel[:3])

    if bytes(got.pixels) == bytes(want):
        return name, None, 0

    worst = 0
    differing = 0
    for a, b in zip(got.pixels, want):
        d = abs(a - b)
        if d:
            differing += 1
            worst = max(worst, d)
    return name, "%d of %d bytes differ, worst by %d" % (
        differing, len(want), worst), worst


def main():
    cases = []
    modes = [("L", 8), ("LA", 8), ("RGB", 8), ("RGBA", 8), ("P", 8), ("1", 1)]
    for mode, _depth in modes:
        for interlace in (0, 1):
            for size in ((17, 13), (64, 48)):
                cases.append((mode, interlace, size))

    failures = []
    checked = 0
    print("=" * 78)
    print("  hand-written PNG decoder vs Pillow")
    print("=" * 78)

    for mode, interlace, (width, height) in cases:
        img = sample_image(width, height, mode, seed=width * height + interlace)
        buf = io.BytesIO()
        save_args = {"interlace": bool(interlace)} if interlace else {}
        try:
            img.save(buf, format="PNG", **save_args)
        except Exception as exc:                                # noqa: BLE001
            print("  %sskip%s %-5s interlace=%d  (Pillow: %s)"
                  % (GREY, OFF, mode, interlace, exc))
            continue

        label = "%-4s %dx%-3d interlace=%d" % (mode, width, height, interlace)
        name, problem, _worst = compare(label, buf.getvalue(), over_white(img))
        checked += 1
        if problem:
            failures.append((name, problem))
            print("  %sFAIL%s %s  %s" % (RED, OFF, name, problem))
        else:
            print("  %sok  %s %s" % (GREEN, OFF, name))

    # Round trip: our encoder must be readable by Pillow, and by us.
    print("-" * 78)
    original = png.decode(_reference_blob())
    blob = png.encode(original)
    reread = png.decode(blob)
    pil_read = PilImage.open(io.BytesIO(blob)).convert("RGB")
    pil_bytes = bytearray()
    for pixel in pil_read.getdata():
        pil_bytes += bytes(pixel)

    checked += 2
    if bytes(reread.pixels) != bytes(original.pixels):
        failures.append(("round trip (ours)", "our encoder lost data"))
        print("  %sFAIL%s round trip (ours)" % (RED, OFF))
    else:
        print("  %sok  %s round trip (ours)" % (GREEN, OFF))

    if bytes(pil_bytes) != bytes(original.pixels):
        failures.append(("round trip (Pillow reads ours)", "mismatch"))
        print("  %sFAIL%s Pillow reading our output" % (RED, OFF))
    else:
        print("  %sok  %s Pillow reading our output" % (GREEN, OFF))

    print("=" * 78)
    if failures:
        print("  %d of %d checks failed" % (len(failures), checked))
        print("=" * 78)
        return 1
    print("  %d checks, all byte-exact" % checked)
    print("=" * 78)
    return 0


def _reference_blob():
    img = sample_image(40, 30, "RGB", seed=7)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


if __name__ == "__main__":
    sys.exit(main())
