"""Image operations that change a picture you already have.

`imagegen.py` makes something new out of a folder. These two take one image
and move some property of it toward another — colour, or look.

They exist because of what the synthesiser cannot do. A prompt like "make a
new photo of this person, older" needs a model that learned what older means
from millions of pictures, and no arrangement of three photographs and a CPU
produces one. What a prompt *can* do is pick the operation and set its
arguments, and ajna already has a language model that can read a sentence and
decide which of these it means.
"""

import os
import time

from . import Result, isdir, register
from .. import ui


@register(
    "recolour",
    """
    Give one image the colour and tone of another, or of a folder of others,
    keeping every detail of the original exactly where it was. Fast: well
    under a second.

    This is the right tool for "make it warmer", "match the mood of that
    photo", "grade it like the rest of the set", and for turning a colour
    photograph monochrome by pointing it at a monochrome reference.

    `strength` blends against the original. 1.0 is the full transfer and is
    often more than the user meant; 0.5 usually reads as graded rather than
    replaced.
    """,
    {
        "image": {"type": "string", "description": "The .png to recolour."},
        "reference": {"type": "string",
                      "description": "A .png, or a folder of them, to take colour from."},
        "output": {"type": "string", "description": "Where to write the result."},
        "strength": {"type": "number",
                     "description": "0 keeps the original, 1 is the full transfer. Default 1."},
    },
    required=["image", "reference", "output"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "recolour %s" % os.path.basename(a.get("image", "?")),
)
def recolour(ctx, image, reference, output, strength=1.0):
    from ..imaging import png, restyle, synth

    source, error = load_one(ctx, image)
    if error:
        return error
    references, error = load_reference(ctx, reference, synth)
    if error:
        return error
    try:
        strength = max(0.0, min(1.0, float(strength)))
    except (TypeError, ValueError):
        return Result.fail("strength must be a number between 0 and 1")

    target, error = prepare_output(ctx, output)
    if error:
        return error

    started = time.time()
    made = restyle.recolour(source, references, strength=strength)
    try:
        png.write(target, made)
    except OSError as exc:
        return Result.fail("could not write %s: %s" % (ctx.rel(target), exc))

    elapsed = time.time() - started
    return Result(
        "Recoloured %s onto the palette of %s at strength %.2f -> %s "
        "(%dx%d, %.2fs). Structure is untouched; only colour moved."
        % (ctx.rel(ctx.resolve(image)), ctx.rel(ctx.resolve(reference)),
           strength, ctx.rel(target), made.width, made.height, elapsed),
        display=ui.c("  recoloured in %.2fs" % elapsed, "grey"),
        meta={"path": target})


@register(
    "restyle",
    """
    Keep an image's arrangement but take its texture and palette from a
    folder of other images. Several seconds, unlike recolour.

    Use this when the user wants the whole look of one set applied to a
    picture, beyond colour: grain, surface, brushwork. Use `recolour` instead
    when only the colour needs to move, because it is far faster and softens
    nothing.

    `fidelity` is how tightly the original is held, and it is nearly
    literal: the subject keeps roughly that fraction of itself. 0.5 is the
    default and the usual right answer - the style is unmistakable and the
    subject is still plainly itself. Go to 0.2 when asked for the style to
    dominate, 0.8 when asked for a light touch.

    Honest limit: this matches small neighbourhoods and has no idea what it
    is looking at. It cannot add anything the corpus does not already
    contain, and it will not turn a face into a recognisable face in another
    style.
    """,
    {
        "image": {"type": "string",
                  "description": "The .png whose structure to keep."},
        "style": {"type": "string",
                  "description": "Folder of .png files to take the look from."},
        "output": {"type": "string", "description": "Where to write the result."},
        "fidelity": {"type": "number",
                     "description": "Roughly the fraction of the original kept. 0.5 default, 0.2 style-heavy, 0.8 light."},
        "seed": {"type": "integer", "description": "Same seed gives the same result."},
    },
    required=["image", "style", "output"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "restyle %s" % os.path.basename(a.get("image", "?")),
)
def restyle_image(ctx, image, style, output, fidelity=0.5, seed=None):
    from ..imaging import png, restyle, synth

    source, error = load_one(ctx, image)
    if error:
        return error

    folder = ctx.resolve(style)
    if not isdir(folder):
        return Result.fail("%s is not a directory" % ctx.rel(folder))
    loaded = synth.load_folder(folder)
    if not loaded:
        return Result.fail("no readable PNGs in %s (PNG only)" % ctx.rel(folder))

    try:
        fidelity = max(0.0, min(1.0, float(fidelity)))
    except (TypeError, ValueError):
        return Result.fail("fidelity must be a number between 0 and 1")

    target, error = prepare_output(ctx, output)
    if error:
        return error

    started = time.time()
    made = restyle.restyle(source, [i for _n, i in loaded], seed=seed,
                           fidelity=fidelity)
    try:
        png.write(target, made)
    except OSError as exc:
        return Result.fail("could not write %s: %s" % (ctx.rel(target), exc))

    elapsed = time.time() - started
    return Result(
        "Restyled %s with the look of %d image%s from %s at fidelity %.2f "
        "-> %s (%dx%d, %.1fs)."
        % (ctx.rel(ctx.resolve(image)), len(loaded),
           "" if len(loaded) == 1 else "s", ctx.rel(folder), fidelity,
           ctx.rel(target), made.width, made.height, elapsed),
        display=ui.c("  restyled in %.1fs" % elapsed, "grey"),
        meta={"path": target})


# --- shared plumbing --------------------------------------------------------

def load_one(ctx, path):
    """Load a single PNG, or explain precisely why not.

    The folder case is called out separately because it is the mistake a
    model actually makes: `recolour` takes an image and a reference that may
    be either, which is exactly the shape that invites passing the wrong one.
    """
    from ..imaging import png

    resolved = ctx.resolve(path)
    if isdir(resolved):
        return None, Result.fail(
            "%s is a folder; this argument wants one .png file"
            % ctx.rel(resolved))
    try:
        return png.read(resolved), None
    except FileNotFoundError:
        return None, Result.fail("%s does not exist" % ctx.rel(resolved))
    except png.PngError as exc:
        return None, Result.fail(
            "%s is not a PNG this can read (%s). This reads PNG only, so a "
            "JPEG will fail here even though it opens everywhere else."
            % (ctx.rel(resolved), exc))
    except OSError as exc:
        return None, Result.fail("could not read %s: %s"
                                 % (ctx.rel(resolved), exc))


def load_reference(ctx, path, synth):
    """A reference may be one image or a whole folder of them."""
    resolved = ctx.resolve(path)
    if isdir(resolved):
        loaded = synth.load_folder(resolved)
        if not loaded:
            return None, Result.fail(
                "no readable PNGs in %s (PNG only)" % ctx.rel(resolved))
        return [image for _name, image in loaded], None
    image, error = load_one(ctx, path)
    if error:
        return None, error
    return [image], None


def prepare_output(ctx, output):
    """Permission, parent directory, and an undo record, in that order."""
    target = ctx.resolve(output)
    if not ctx.permit("write", target):
        return None, Result.fail("not permitted to write %s" % ctx.rel(target))
    parent = os.path.dirname(target)
    if parent and not isdir(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            return None, Result.fail("could not create %s: %s"
                                     % (ctx.rel(parent), exc))
    if ctx.checkpoint is not None:
        try:
            ctx.checkpoint.record(target)
        except Exception:                                       # noqa: BLE001
            pass
    return target, None
