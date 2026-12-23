"""Take one picture's content and another's look.

Two operations, both classical, both honest about what they are:

`recolour` moves the colour statistics of one image onto another — Reinhard
et al. (2001). It works in lab, a space built so that the three axes are
nearly independent for natural images, which is the whole reason the method
works: shifting the mean and spread of each axis separately does not produce
the colour casts that the same trick in RGB does.

`restyle` is the heavier one: keep the *structure* of a content image and
take texture and palette from a corpus — Image Analogies (Hertzmann et al.,
2001), reached here by pointing the patch synthesiser at a corpus while
holding the content image as the thing it starts from.

Neither of these is text-conditioned and neither pretends to be. A prompt
like "make him look older" needs a model that learned what older means from
millions of examples. What a prompt *can* do here is choose between these
operations and set their arguments, and in ajna there is already a language
model sitting there able to do exactly that.
"""

import math

from .png import Image
from .synth import downsample_to, synthesise

# sRGB -> LMS, then LMS -> lab, from Reinhard et al. The constants are the
# paper's; they are not tuned and should not be.
_RGB_TO_LMS = ((0.3811, 0.5783, 0.0402),
               (0.1967, 0.7244, 0.0782),
               (0.0241, 0.1288, 0.8444))

_LMS_TO_RGB = ((4.4679, -3.5873, 0.1193),
               (-1.2186, 2.3809, -0.1624),
               (0.0497, -0.2439, 1.2045))

_ROOT3 = 1.0 / math.sqrt(3.0)
_ROOT6 = 1.0 / math.sqrt(6.0)
_ROOT2 = 1.0 / math.sqrt(2.0)


def _to_lab(pixels):
    """Flat RGB bytes -> three lists of floats in lab."""
    n = len(pixels) // 3
    l_out = [0.0] * n
    a_out = [0.0] * n
    b_out = [0.0] * n
    (m00, m01, m02), (m10, m11, m12), (m20, m21, m22) = _RGB_TO_LMS
    for i in range(n):
        j = i * 3
        r, g, b = pixels[j], pixels[j + 1], pixels[j + 2]
        long_ = m00 * r + m01 * g + m02 * b
        medium = m10 * r + m11 * g + m12 * b
        short = m20 * r + m21 * g + m22 * b
        # The log is what makes the axes behave; guard the zero.
        long_ = math.log10(long_) if long_ > 1e-6 else -6.0
        medium = math.log10(medium) if medium > 1e-6 else -6.0
        short = math.log10(short) if short > 1e-6 else -6.0
        l_out[i] = _ROOT3 * (long_ + medium + short)
        a_out[i] = _ROOT6 * (long_ + medium - 2.0 * short)
        b_out[i] = _ROOT2 * (long_ - medium)
    return l_out, a_out, b_out


def _from_lab(l_in, a_in, b_in):
    n = len(l_in)
    out = bytearray(n * 3)
    (m00, m01, m02), (m10, m11, m12), (m20, m21, m22) = _LMS_TO_RGB
    for i in range(n):
        l, a, b = l_in[i], a_in[i], b_in[i]
        long_ = _ROOT3 * l + _ROOT6 * a + _ROOT2 * b
        medium = _ROOT3 * l + _ROOT6 * a - _ROOT2 * b
        short = _ROOT3 * l - 2.0 * _ROOT6 * a
        long_ = 10.0 ** long_
        medium = 10.0 ** medium
        short = 10.0 ** short
        r = m00 * long_ + m01 * medium + m02 * short
        g = m10 * long_ + m11 * medium + m12 * short
        bl = m20 * long_ + m21 * medium + m22 * short
        j = i * 3
        out[j] = 0 if r < 0 else (255 if r > 255 else int(r + 0.5))
        out[j + 1] = 0 if g < 0 else (255 if g > 255 else int(g + 0.5))
        out[j + 2] = 0 if bl < 0 else (255 if bl > 255 else int(bl + 0.5))
    return out


def _mean_std(values):
    """Mean and standard deviation, reported honestly.

    This used to return 1.0 when the variance was zero, to keep a later
    division safe. That guard was right in intent and catastrophic in
    placement: it is only the *denominator* that must not be zero, and a
    reference with no colour variation is exactly the case where zero is the
    true and important answer.

    Measured before the fix, converting a colour image to monochrome: the
    reference's colour axes really did have std 0, were reported as 1.0, and
    produced scale factors of 11 and 777. "Make it grey" became "make it 777
    times more colourful", and the output came back at saturation 254.6 out
    of 255. A defensive guard in the wrong layer does not fail safe — it
    inverts the function and says nothing.
    """
    n = len(values)
    if not n:
        return 0.0, 0.0
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / n
    return mean, math.sqrt(variance)


def recolour(content, references, strength=1.0):
    """Move `content` onto the colour statistics of `references`.

    `strength` is a straight blend against the original, because the full
    transfer is frequently more than anyone wanted — this is a dial, not a
    switch, and 1.0 is not automatically the right answer.
    """
    if not references:
        return content.copy()
    strength = max(0.0, min(1.0, float(strength)))
    if strength == 0.0:
        return content.copy()

    c_l, c_a, c_b = _to_lab(content.pixels)

    # Reference statistics pooled over every reference image, so a corpus
    # speaks with one voice rather than the last image winning.
    pooled = bytearray()
    for image in references:
        pooled += image.pixels
    r_l, r_a, r_b = _to_lab(pooled)

    out_channels = []
    for source, reference in ((c_l, r_l), (c_a, r_a), (c_b, r_b)):
        s_mean, s_std = _mean_std(source)
        r_mean, r_std = _mean_std(reference)
        # The guard belongs here and only here. A flat source cannot be
        # rescaled toward anything, so it keeps its own spread; a flat
        # *reference* legitimately flattens the result, which is what asking
        # for monochrome means.
        scale = (r_std / s_std) if s_std > 1e-9 else 1.0
        out_channels.append([(v - s_mean) * scale + r_mean for v in source])

    shifted = _from_lab(*out_channels)
    if strength >= 1.0:
        return Image(content.width, content.height, shifted)

    blended = bytearray(len(shifted))
    original = content.pixels
    for i in range(len(shifted)):
        blended[i] = int(original[i] + (shifted[i] - original[i]) * strength + 0.5)
    return Image(content.width, content.height, blended)


def restyle(content, style_images, width=None, height=None, seed=None,
            fidelity=0.5, patch=7):
    """Keep the content's arrangement; take texture and palette from a corpus.

    `fidelity` is how tightly the content is held, and it is close to
    literal: measured against a monochrome corpus, the subject kept 20% of
    its colour at 0.2, 50% at 0.5 and 80% at 0.8. The default is 0.5
    because that is where the style is unmistakable and the subject is still
    plainly itself; 0.8 was the default until it was measured and found to be
    a very mild effect.

    It is not a crossfade, which is worth stating because the numbers above
    make it look like one. Holding the content changes *which patches get
    chosen*, and that compounds down the pyramid: at 0.5 the result sits
    13.1 per channel away from a straight blend of the two ends, against
    14.5 from the subject itself.

    A note that matters. The census descriptor throws away brightness, so
    structure survives a change of palette — that is what lets a dark corpus
    revoice a bright picture without erasing it. It is also why this cannot
    restyle a photograph of a face into a recognisable face in a new style:
    the model matches 7x7 neighbourhoods, and nothing in it knows that two
    eyes and a mouth belong in an arrangement.
    """
    if not style_images:
        return content.copy()
    width = width or content.width
    height = height or content.height
    guide = downsample_to(content, width, height)
    fidelity = max(0.0, min(1.0, float(fidelity)))
    return synthesise(style_images, width, height, patch=patch, seed=seed,
                      layout=1.0, guide=guide, hold=fidelity)
