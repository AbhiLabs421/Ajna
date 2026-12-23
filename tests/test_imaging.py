"""Tests for PNG handling and the image synthesiser.

The synthesiser is random by nature, so nothing here asserts that a
particular pixel came out a particular colour. What it asserts is the
properties that would actually be broken by a bug: that the output is the
size asked for, that a fixed seed repeats exactly, that two seeds differ,
that the colours come from the corpus rather than from nowhere, and that the
thing is not quietly handing back one of its inputs.

That last one is the test worth having. A synthesiser that copies scores
perfectly on every naive similarity check, and looks right in a screenshot.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, tools                                  # noqa: E402
from ajna.imaging import png, synth                             # noqa: E402
from ajna.tools import imagegen                                 # noqa: E402


def solid(width, height, colour):
    image = png.Image(width, height)
    for y in range(height):
        for x in range(width):
            image.set(x, y, *colour)
    return image


def patchwork(width, height, seed, block=8):
    """Blocks of varied greens, so patch choice actually decides something."""
    import random
    rng = random.Random(seed)
    image = png.Image(width, height)
    for by in range(0, height, block):
        for bx in range(0, width, block):
            base = rng.randrange(40, 200)
            for y in range(by, min(by + block, height)):
                for x in range(bx, min(bx + block, width)):
                    jitter = rng.randrange(-20, 21)
                    v = max(0, min(255, base + jitter))
                    image.set(x, y, v // 4, v, v // 3)
    return image


def stripes(width, height, a, b, period=6, phase=0):
    image = png.Image(width, height)
    for y in range(height):
        for x in range(width):
            image.set(x, y, *(a if ((x + phase) // period) % 2 == 0 else b))
    return image


# --- easy: the file format --------------------------------------------------

class PngRoundTripTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_a_written_image_reads_back_identical(self):
        original = stripes(23, 17, (200, 30, 40), (10, 90, 180))
        path = os.path.join(self.dir, "x.png")
        png.write(path, original)
        back = png.read(path)
        self.assertEqual((back.width, back.height), (23, 17))
        self.assertEqual(bytes(back.pixels), bytes(original.pixels))

    def test_a_single_pixel_survives(self):
        one = solid(1, 1, (7, 8, 9))
        self.assertEqual(png.decode(png.encode(one)).get(0, 0), (7, 8, 9))

    def test_something_that_is_not_a_png_is_refused(self):
        with self.assertRaises(png.PngError):
            png.decode(b"GIF89a and then some")

    def test_a_truncated_file_does_not_hang(self):
        blob = png.encode(solid(8, 8, (1, 2, 3)))
        with self.assertRaises(Exception):
            png.decode(blob[:len(blob) // 2])

    def test_low_bit_depth_grey_reaches_full_white(self):
        """Depth 1 means black and white, not black and almost-black.

        Read without scaling, a 1-bit image decodes to values 0 and 1 — an
        essentially black picture that still has the right shape, which is
        exactly the kind of wrong that survives a glance.
        """
        self.assertEqual(png.LOW_DEPTH_SCALE[1], 255)
        self.assertEqual(png.LOW_DEPTH_SCALE[2] * 3, 255)
        self.assertEqual(png.LOW_DEPTH_SCALE[4] * 15, 255)


# --- easy: the pieces -------------------------------------------------------

class PieceTest(unittest.TestCase):
    def test_downsample_halves(self):
        small = synth.downsample(solid(16, 10, (100, 100, 100)))
        self.assertEqual((small.width, small.height), (8, 5))
        self.assertEqual(small.get(0, 0), (100, 100, 100))

    def test_downsample_gives_up_on_a_sliver(self):
        self.assertIsNone(synth.downsample(solid(1, 1, (0, 0, 0))))

    def test_upsample_hits_the_exact_size(self):
        big = synth.upsample(solid(4, 4, (10, 20, 30)), 37, 11)
        self.assertEqual((big.width, big.height), (37, 11))
        self.assertEqual(big.get(20, 5), (10, 20, 30))

    def test_a_pyramid_is_coarsest_first(self):
        levels = synth.pyramid(solid(200, 200, (5, 5, 5)))
        self.assertGreater(len(levels), 1)
        self.assertLess(levels[0].width, levels[-1].width)
        self.assertEqual(levels[-1].width, 200)

    def test_census_bits_ignore_a_brightness_shift(self):
        """The descriptor exists to match structure, not exposure."""
        dark = stripes(9, 9, (20, 20, 20), (60, 60, 60))
        light = stripes(9, 9, (120, 120, 120), (160, 160, 160))
        a, _means_a, _w, _h = synth.descriptors(dark, 7)
        b, _means_b, _w, _h = synth.descriptors(light, 7)
        self.assertEqual(a[0], b[0])

    def test_census_bits_do_notice_a_different_pattern(self):
        a, _m, _w, _h = synth.descriptors(stripes(9, 9, (0, 0, 0), (255, 255, 255)), 7)
        b, _m, _w, _h = synth.descriptors(
            stripes(9, 9, (0, 0, 0), (255, 255, 255), phase=3), 7)
        self.assertNotEqual(a[0], b[0])

    def test_popcount_agrees_with_the_slow_way(self):
        for value in (0, 1, 255, 1 << 100, (1 << 64) - 1):
            self.assertEqual(synth.popcount(value), bin(value).count("1"))


# --- medium: the model ------------------------------------------------------

class SynthesiseTest(unittest.TestCase):
    def setUp(self):
        self.sources = [
            stripes(64, 64, (200, 40, 40), (20, 20, 60), period=7, phase=0),
            stripes(64, 64, (190, 50, 30), (25, 25, 70), period=5, phase=2),
            stripes(64, 64, (210, 35, 45), (15, 30, 55), period=9, phase=4),
        ]

    def test_the_output_is_the_size_asked_for(self):
        made = synth.synthesise(self.sources, 48, 40, seed=1)
        self.assertEqual((made.width, made.height), (48, 40))

    def test_a_seed_repeats_exactly(self):
        a = synth.synthesise(self.sources, 40, 40, seed=99)
        b = synth.synthesise(self.sources, 40, 40, seed=99)
        self.assertEqual(bytes(a.pixels), bytes(b.pixels))

    def test_different_seeds_give_different_images(self):
        a = synth.synthesise(self.sources, 40, 40, seed=1)
        b = synth.synthesise(self.sources, 40, 40, seed=2)
        self.assertNotEqual(bytes(a.pixels), bytes(b.pixels))

    def test_it_is_not_handing_back_a_source(self):
        """The failure that every naive check would call a success."""
        made = synth.synthesise(self.sources, 64, 64, seed=3)
        for source in self.sources:
            self.assertNotEqual(bytes(made.pixels), bytes(source.pixels))

    def test_the_colours_come_from_the_corpus(self):
        made = synth.synthesise(self.sources, 40, 40, seed=4)
        for i in range(0, len(made.pixels), 3):
            r, g, b = made.pixels[i], made.pixels[i + 1], made.pixels[i + 2]
            self.assertGreater(r + g + b, 20, "a pixel came out near-black")
            self.assertLess(g, 200, "a green appeared that is in no source")

    def test_one_source_is_enough(self):
        made = synth.synthesise(self.sources[:1], 40, 40, seed=5)
        self.assertEqual((made.width, made.height), (40, 40))

    def test_no_sources_is_an_error_not_a_crash(self):
        with self.assertRaises(ValueError):
            synth.synthesise([], 40, 40)

    def test_a_source_smaller_than_the_patch_is_survivable(self):
        made = synth.synthesise([solid(4, 4, (10, 20, 30))] + self.sources,
                                40, 40, seed=6)
        self.assertEqual((made.width, made.height), (40, 40))

    def test_layout_1_keeps_the_arrangement(self):
        """The knob has to actually do something at both ends.

        Measured on photographs, layout=0 loses a composition the whole
        corpus shares and layout=1 keeps it. If the two ends produce the same
        picture the parameter is decoration.
        """
        loose = synth.synthesise(self.sources, 48, 48, seed=7, layout=0.0)
        tight = synth.synthesise(self.sources, 48, 48, seed=7, layout=1.0)
        self.assertNotEqual(bytes(loose.pixels), bytes(tight.pixels))


# --- medium: colour and style -----------------------------------------------

class RecolourTest(unittest.TestCase):
    def setUp(self):
        from ajna.imaging import restyle
        self.restyle = restyle
        self.colour = stripes(48, 48, (220, 40, 30), (30, 40, 200))
        self.grey = [stripes(48, 48, (90, 90, 90), (170, 170, 170))]

    def saturation(self, image):
        n = image.width * image.height
        total = 0
        for i in range(n):
            j = i * 3
            px = image.pixels
            total += max(px[j], px[j+1], px[j+2]) - min(px[j], px[j+1], px[j+2])
        return total / n

    def test_a_grey_reference_actually_removes_colour(self):
        """The bug this exists for inverted the function completely.

        `_mean_std` returned 1.0 when the variance was zero, to keep a later
        division safe. For a greyscale *reference* the true answer is 0, and
        reporting 1.0 gave scale factors of 11 and 777 on the colour axes.
        Asking for monochrome produced saturation 254.6 out of 255 - the most
        colourful image the format can hold.
        """
        out = self.restyle.recolour(self.colour, self.grey)
        before, after = self.saturation(self.colour), self.saturation(out)
        self.assertGreater(before, 40, "the fixture is not colourful enough")
        self.assertLess(after, 12,
                        "asked for grey, got saturation %.1f" % after)

    def test_a_flat_source_is_not_divided_by_zero(self):
        flat = solid(16, 16, (100, 100, 100))
        out = self.restyle.recolour(flat, [self.colour])
        self.assertEqual((out.width, out.height), (16, 16))

    def test_strength_zero_changes_nothing(self):
        out = self.restyle.recolour(self.colour, self.grey, strength=0.0)
        self.assertEqual(bytes(out.pixels), bytes(self.colour.pixels))

    def test_strength_lands_between_the_two(self):
        full = self.saturation(self.restyle.recolour(self.colour, self.grey))
        half = self.saturation(
            self.restyle.recolour(self.colour, self.grey, strength=0.5))
        self.assertGreater(half, full)
        self.assertLess(half, self.saturation(self.colour))

    def test_recolour_never_moves_a_pixel(self):
        """The defining property: it is a function of colour alone.

        Two pixels that started the same colour must end the same colour.
        Any operation that mixes neighbours breaks this at once.
        """
        out = self.restyle.recolour(self.colour, self.grey)
        seen = {}
        for i in range(self.colour.width * self.colour.height):
            j = i * 3
            key = tuple(self.colour.pixels[j:j + 3])
            value = tuple(out.pixels[j:j + 3])
            if key in seen:
                self.assertEqual(seen[key], value,
                                 "one input colour produced two outputs")
            else:
                seen[key] = value

    def test_no_reference_is_survivable(self):
        out = self.restyle.recolour(self.colour, [])
        self.assertEqual(bytes(out.pixels), bytes(self.colour.pixels))


class RestyleTest(unittest.TestCase):
    def setUp(self):
        from ajna.imaging import restyle
        self.restyle = restyle
        self.content = stripes(48, 48, (220, 40, 30), (30, 40, 200), period=12)
        # The style corpus has to contain choices. Two near-identical images
        # give the patch search nothing to decide between, every match returns
        # the same thing, and restyle degenerates into exactly the crossfade
        # the test below exists to rule out — measured at 0.0 difference.
        self.style = [patchwork(48, 48, seed=1), patchwork(48, 48, seed=2),
                      patchwork(48, 48, seed=3)]

    def test_fidelity_is_not_decoration(self):
        """Measured: the knob did nothing until the content was held.

        Holding the guide only as the coarsest seed was not enough - every
        `vote` rewrites all the pixels, so after one pyramid level the content
        had been washed out and 0.85, 0.95 and 1.00 gave identical output.
        """
        loose = self.restyle.restyle(self.content, self.style, seed=1,
                                     fidelity=0.2)
        tight = self.restyle.restyle(self.content, self.style, seed=1,
                                     fidelity=0.9)
        self.assertNotEqual(bytes(loose.pixels), bytes(tight.pixels))

    def test_high_fidelity_stays_closer_to_the_content(self):
        def distance(a, b):
            return sum(abs(u - v) for u, v in zip(a.pixels, b.pixels))

        loose = self.restyle.restyle(self.content, self.style, seed=2,
                                     fidelity=0.2)
        tight = self.restyle.restyle(self.content, self.style, seed=2,
                                     fidelity=0.9)
        self.assertLess(distance(tight, self.content),
                        distance(loose, self.content))

    def test_it_is_not_an_expensive_crossfade(self):
        """The numbers make it look like one, so this pins it down.

        Holding the content after every vote makes the kept fraction almost
        exactly linear in `fidelity`, which is precisely the signature of a
        dissolve between the two ends. It is not one: the held content changes
        *which patches get chosen*, and that compounds down the pyramid.
        The ratio of "distance from a crossfade" to "distance from the
        subject", measured three ways: **0.00** with a style corpus of two
        near-identical images, where the search has nothing to choose and the
        result really is a dissolve; **0.23** on this varied fixture; **0.90**
        on photographs. The bar is 0.10, which separates a working mechanism
        from a dead one with room to spare and does not pretend the synthetic
        fixture should score like real pictures.
        """
        from ajna.imaging import synth as _synth

        ends = self.restyle.restyle(self.content, self.style, seed=3,
                                    fidelity=0.0)
        middle = self.restyle.restyle(self.content, self.style, seed=3,
                                      fidelity=0.5)
        crossfade = _synth._blend(ends, self.content, 0.5)

        def per_channel(a, b):
            return sum(abs(u - v) for u, v in zip(a.pixels, b.pixels))                 / len(a.pixels)

        from_blend = per_channel(middle, crossfade)
        from_subject = per_channel(middle, self.content)
        ratio = from_blend / from_subject if from_subject else 0.0
        self.assertGreater(
            ratio, 0.10,
            "restyle sits %.2f of the way from a plain crossfade (bar 0.10); "
            "the pyramid is not earning its seconds" % ratio)

    def test_no_style_hands_the_content_back(self):
        out = self.restyle.restyle(self.content, [])
        self.assertEqual(bytes(out.pixels), bytes(self.content.pixels))


# --- medium: the tool -------------------------------------------------------

class ImagineToolTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.corpus = os.path.join(self.dir, "corpus")
        os.makedirs(self.corpus)
        for i in range(3):
            png.write(os.path.join(self.corpus, "s%d.png" % i),
                      stripes(48, 48, (200, 40, 40), (20, 20, 60),
                              period=5 + i, phase=i))
        self.ctx = tools.Context(self.dir, config.load(),
                                 permit=lambda *a, **k: True)

    def test_it_writes_the_file(self):
        result = imagegen.imagine(self.ctx, "corpus", "out.png",
                                  width=40, height=40, seed=1)
        self.assertFalse(result.error, result.content)
        made = png.read(os.path.join(self.dir, "out.png"))
        self.assertEqual((made.width, made.height), (40, 40))

    def test_count_writes_numbered_files(self):
        result = imagegen.imagine(self.ctx, "corpus", "many.png",
                                  width=32, height=32, seed=2, count=3)
        self.assertFalse(result.error, result.content)
        for n in (1, 2, 3):
            self.assertTrue(os.path.exists(
                os.path.join(self.dir, "many_%d.png" % n)))

    def test_a_missing_folder_is_reported(self):
        result = imagegen.imagine(self.ctx, "nowhere", "out.png")
        self.assertTrue(result.error)
        self.assertIn("not a directory", result.content)

    def test_a_folder_of_no_pngs_says_so_and_says_why(self):
        empty = os.path.join(self.dir, "jpegs")
        os.makedirs(empty)
        with open(os.path.join(empty, "photo.jpg"), "wb") as fh:
            fh.write(b"\xff\xd8\xff\xe0 not really a jpeg")
        result = imagegen.imagine(self.ctx, "jpegs", "out.png")
        self.assertTrue(result.error)
        self.assertIn("PNG only", result.content)

    def test_a_refused_write_does_not_produce_a_file(self):
        ctx = tools.Context(self.dir, config.load(),
                            permit=lambda *a, **k: False)
        result = imagegen.imagine(ctx, "corpus", "denied.png",
                                  width=32, height=32, seed=1)
        self.assertTrue(result.error)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "denied.png")))

    def test_a_nonsense_layout_is_reported_not_guessed_at(self):
        result = imagegen.imagine(self.ctx, "corpus", "out.png",
                                  layout="sideways")
        self.assertTrue(result.error)
        self.assertIn("layout", result.content)

    def test_generated_images_do_not_become_source_material(self):
        """A photocopy of a photocopy.

        /imagine writes into the folder it read, so without a guard the second
        run treats the first run's output as corpus and the material degrades
        every time it is used.
        """
        import contextlib
        import io as _io

        from ajna import cli

        # /imagine prints its progress. Letting that land in the suite's
        # output is how a real failure gets scrolled past.
        with contextlib.redirect_stdout(_io.StringIO()):
            cli._imagine("1 size=32x32", self.corpus)
        made = [n for n in os.listdir(self.corpus)
                if n.startswith(cli.GENERATED_PREFIX)]
        self.assertEqual(len(made), 1, "the first run wrote nothing")

        loaded = synth.load_folder(self.corpus)
        self.assertEqual(len(loaded), 4, "the corpus should now hold 4 files")
        fresh = [n for n, _ in loaded
                 if not n.startswith(cli.GENERATED_PREFIX)]
        self.assertEqual(len(fresh), 3,
                         "the generated file must not count as a source")

    def test_it_is_registered(self):
        tools.load()
        self.assertIn("imagine", tools.REGISTRY)


if __name__ == "__main__":
    unittest.main(verbosity=2)
