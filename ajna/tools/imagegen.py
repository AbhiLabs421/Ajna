"""Make a new image out of a folder of images.

This wraps `ajna.imaging.synth`, which is a patch-based generative model that
needs no training, no GPU and no downloaded weights — the folder *is* the
model. See that module for what it can and cannot do; the short version is
that it reproduces material and palette faithfully and has no notion of
global composition unless you ask it to keep one.
"""

import os
import time

from . import Result, isdir, register, short_form
from .. import ui


@register(
    "imagine",
    """
    Generate a new image from a folder of existing PNG images. The folder is
    the model: there is no training step and no download. Good for textures,
    backgrounds, and variations on a set of pictures that share a look.

    `layout` decides what is kept. 0 remixes the material into a new
    arrangement — right for textures. 1 keeps the composition of one source
    and revoices its detail from the whole folder. 0.85 keeps the composition
    recognisable while changing it; that is the useful middle for photographs.

    Slow relative to other tools: a few seconds per image at 160x100, and it
    grows with area. Say what size you want rather than accepting a default.
    """,
    {
        "folder": {"type": "string",
                   "description": "Directory of source .png files."},
        "output": {"type": "string",
                   "description": "Path to write the generated .png to."},
        "width": {"type": "integer", "description": "Output width in pixels."},
        "height": {"type": "integer", "description": "Output height in pixels."},
        "layout": {"type": "number",
                   "description": "0 remix freely, 1 keep a source's composition. Default 0."},
        "seed": {"type": "integer",
                 "description": "Same seed and folder gives the same image."},
        "count": {"type": "integer",
                  "description": "How many images to generate (default 1, max 8)."},
    },
    required=["folder", "output"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "imagine %s" % os.path.basename(a.get("output", "?")),
)
def imagine(ctx, folder, output, width=None, height=None, layout=0.0,
            seed=None, count=1):
    from ..imaging import png, synth

    root = ctx.resolve(folder)
    if not isdir(root):
        return Result.fail("%s is not a directory" % ctx.rel(root))

    loaded = synth.load_folder(root)
    if not loaded:
        return Result.fail(
            "no readable PNG files in %s. This reads PNG only — a folder of "
            "JPEGs will look full and load empty." % ctx.rel(root))

    sources = [image for _name, image in loaded]
    count = max(1, min(int(count or 1), 8))
    try:
        layout = max(0.0, min(1.0, float(layout or 0.0)))
    except (TypeError, ValueError):
        return Result.fail("layout must be a number between 0 and 1")

    target = ctx.resolve(output)
    if not ctx.permit("write", target):
        return Result.fail("not permitted to write %s" % ctx.rel(target))

    parent = os.path.dirname(target)
    if parent and not isdir(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            return Result.fail("could not create %s: %s" % (ctx.rel(parent), exc))

    if ctx.checkpoint is not None:
        try:
            ctx.checkpoint.record(target)
        except Exception:                                       # noqa: BLE001
            pass

    base_seed = int(seed) if seed is not None else int(time.time() * 1000) & 0xFFFF
    written = []
    started = time.time()
    for n in range(count):
        path = target if count == 1 else _numbered(target, n + 1)
        try:
            made = synth.synthesise(sources, width, height,
                                    seed=base_seed + n, layout=layout)
        except ValueError as exc:
            return Result.fail(str(exc))
        try:
            png.write(path, made)
        except OSError as exc:
            return Result.fail("could not write %s: %s" % (ctx.rel(path), exc))
        written.append((path, made))

    elapsed = time.time() - started
    first = written[0][1]
    names = ", ".join(ctx.rel(short_form(p)) for p, _ in written)
    body = ("Generated %d image%s at %dx%d from %d source%s in %s, in %.1fs:\n%s"
            % (len(written), "" if len(written) == 1 else "s",
               first.width, first.height, len(sources),
               "" if len(sources) == 1 else "s", ctx.rel(root), elapsed, names))
    if layout == 0.0 and len(sources) > 1:
        body += ("\n\nlayout=0 keeps material and palette but not composition. "
                 "If the sources share a layout worth keeping, try layout=0.85.")

    return Result(
        body,
        display=ui.c("  %d image%s in %.1fs" % (len(written),
                                                "" if len(written) == 1 else "s",
                                                elapsed), "grey"),
        meta={"count": len(written), "paths": [p for p, _ in written]})


def _numbered(path, n):
    stem, ext = os.path.splitext(path)
    return "%s_%d%s" % (stem, n, ext or ".png")
