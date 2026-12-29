"""Videos: scripts are checked, words keep their times, and the MP4 is a real one."""

import contextlib
import copy
import io
import os
import shutil
import struct
import sys
import tempfile
import unittest
import wave
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ajna import cli, config, tools, ui, video                 # noqa: E402
from ajna.video import browser, mp4, voices                # noqa: E402
from ajna.video.page import PAGE                           # noqa: E402

VOICES = [{"name": "Microsoft Zira", "lang": "en-US", "sex": "Female"},
          {"name": "Microsoft Ravi", "lang": "en-IN", "sex": "Male"},
          {"name": "Microsoft Kalpana", "lang": "hi-IN", "sex": "Female"}]


def boxes(data, at=0, end=None):
    end = len(data) if end is None else end
    while at < end:
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        yield kind, at + 8, at + size
        at += size


def find(data, *path):
    """Every box at `path`, as (start, end)."""
    spans = [(0, len(data))]
    for name in path:
        spans = [(a, b) for s, e in spans for kind, a, b in boxes(data, s, e) if kind == name]
    return spans


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name, data=None):
        path = os.path.join(self.dir, name)
        if data is not None:
            with open(path, "wb") as fh:
                fh.write(data.encode("utf-8") if isinstance(data, str) else data)
        return path


class PlanTest(Case):
    def plan(self, *scenes, **more):
        return video.plan(dict(more, scenes=list(scenes)), self.path)

    def test_sample_is_valid(self):
        job, files = video.plan(copy.deepcopy(video.SAMPLE))
        self.assertEqual((job["notes"], files, len(job["scenes"])), ([], {}, 4))
        self.assertEqual([s["avatar"] for s in job["scenes"]], ["maya", "maya", "arjun", "none"])

    def test_mistakes_are_named(self):
        for scene, why in (({"show": "movie"}, "movie"), ({"avatar": "bob"}, "bob"), ({"show": "title"}, "text"),
                           ({"show": "points", "points": []}, "points"), ({"show": "count", "of": 40, "value": 41}, "41"),
                           ({"show": "bars", "bars": [{"label": "a", "value": "many"}]}, "many"),
                           ({"show": "picture", "file": "gone.png"}, "gone.png"),
                           ({"show": "picture", "file": "secrets.txt"}, "secrets.txt"),
                           ({"show": "terminal"}, "command"), ({"say": ["a"]}, "say"), ({"seconds": 9999}, "seconds"),
                           ({"show": "points", "points": ["x"] * 7}, "at most 6"), ("hello", "scene 1")):
            with self.assertRaisesRegex(video.VideoError, why):
                self.plan(scene)
        for more in ({"theme": "neon"}, {"shape": "round"}, {"accent": "red;"}, {"quality": 900}, {"speed": "fast"}):
            with self.assertRaises(video.VideoError):
                self.plan({"say": "x"}, **more)
        for bad in ("{nope", [], {}, {"scenes": []}, {"scenes": [{}] * 61}, {"scenes": [{"say": "a " * 590}] * 3}):
            with self.assertRaises(video.VideoError):
                video.plan(bad)

    def test_unknown_keys_are_reported_and_silence_gets_a_length(self):
        job, _ = self.plan({"show": "none", "colour": 1}, extra=2)
        self.assertEqual(job["notes"], ["not used: extra", "not used: scene 1 colour"])
        self.assertEqual(job["scenes"][0]["seconds"], 3.0)

    def test_the_page_is_given_keys_not_paths(self):
        self.path("a.png", b"x")
        job, files = self.plan({"show": "picture", "file": "a.png"}, {"show": "picture", "file": "a.png"})
        self.assertEqual(list(files.values()), [self.path("a.png")])
        self.assertNotIn(self.dir, repr(job))


class TextTest(Case):
    def test_markdown_becomes_scenes(self):
        got = video.from_text("# Big day\n\nHello **all**.\n\n## News\n- one\n- [two](http://x.y)\n\narjun: My turn.\n\n"
                              "```\n$ ls -a\nfile_name\n```\n\n![Chart](c.png)\n\nnia: Last words.\n\n## Bye")["scenes"]
        self.assertEqual([s["show"] for s in got], ["title", "points", "terminal", "picture", "title"])
        self.assertEqual(got[0]["say"], "Hello all.")
        self.assertEqual((got[1]["points"], got[1]["say"], got[1]["avatar"]), (["one", "two"], "My turn.", "arjun"))
        self.assertEqual((got[2]["command"], got[2]["output"]), ("ls -a", ["file_name"]))
        self.assertEqual((got[3]["avatar"], got[3]["say"], got[4]["say"]), ("nia", "Last words.", "Bye."))

    def test_plain_text_and_bullets_are_said(self):
        got = video.from_text("First thought.\n\nNote: this is not a speaker.")["scenes"]
        self.assertEqual([s["say"] for s in got], ["First thought. Note: this is not a speaker."])
        self.assertEqual(video.from_text("- a\n- b")["scenes"][0]["say"], "a. b.")
        got = video.from_text("\n".join("- p%d" % i for i in range(9)))["scenes"]
        self.assertEqual([len(s["points"]) for s in got], [6, 3])
        for text in ("", "\n\n---\n", "```\n```"):
            with self.assertRaises(video.VideoError):
                video.from_text(text)

    def test_every_text_gives_a_valid_plan(self):
        for text in ("# " + "long " * 30, "word " * 400, "## a\n## b\n", "maya: hi", "1. x\n2) y\n* z", "```\nopen fence"):
            job, _files = video.plan(video.from_text(text))
            self.assertTrue(all(scene["say"] or scene["seconds"] for scene in job["scenes"]), text)


class VoiceTest(Case):
    def test_choice(self):
        pick = lambda text, *a, **k: voices.choose(VOICES, text, *a, **k)
        self.assertEqual(pick("Hello", "", ["Heera", "Ravi"], "male"), "Microsoft Ravi")
        self.assertEqual(pick("Hello", "", ["Heera"], "male"), "Microsoft Ravi")
        self.assertEqual(pick("Hello", "zira"), "Microsoft Zira")
        self.assertEqual(pick("\u0928\u092e\u0938\u094d\u0924\u0947", "", ["Ravi"], "male"), "Microsoft Kalpana")
        with self.assertRaisesRegex(ValueError, "Tamil"):
            pick("\u0bb5\u0ba3\u0b95\u0bcd\u0b95\u0bae\u0bcd")
        with self.assertRaisesRegex(ValueError, "Zira"):
            pick("Hello", "Nobody")

    def test_words_keep_their_times(self):
        self.assertEqual(voices.words("Hi! I'm 36 here", [(0.1, 0), (0.5, 4), (0.6, 6), (0.9, 8)]),
                         [[0.1, "Hi!"], [0.5, "I'm"], [0.9, "36"], [None, "here"]])

    @unittest.skipUnless(sys.platform == "win32" and voices.available(), "needs Windows speech")
    def test_real_speech(self):
        name = voices.choose(voices.available(), "x")
        odd = "It's \"quoted\"; $(rm) `x` & done."
        (path, cues), = voices.speak([{"text": odd, "voice": name, "speed": 1.0}], self.dir)
        with contextlib.closing(wave.open(path)) as sound:
            length = sound.getnframes() / sound.getframerate()
        self.assertGreater(length, 0.8)
        times = [t for t, _w in voices.words(odd, cues) if t is not None]
        self.assertTrue(times == sorted(times) and times[-1] < length, times)


class Mp4Test(Case):
    META = {"w": 64, "h": 36, "fps": 30, "video": {"sizes": [5, 6, 7], "keys": [1], "desc": [1, 2, 3]},
            "audio": {"codec": "aac", "sizes": [2, 3, 4, 4, 4, 9, 9], "desc": [17, 144], "rate": 48000, "channels": 2,
                      "step": 1024}}

    def test_every_chunk_is_where_the_index_says(self):
        chunks = [bytes([65 + i]) * n for i, n in enumerate([5, 6, 7, 2, 3, 4, 4, 4, 9, 9])]
        for codec, desc in (("aac", [17, 144]), ("opus", list(b"OpusHead\x01\x02\x38\x01\x80\xbb\0\0\0\0\0"))):
            meta = copy.deepcopy(self.META)
            meta["audio"].update(codec=codec, desc=desc)
            mp4.write(self.path("a.mp4"), meta, b"".join(chunks))
            with open(self.path("a.mp4"), "rb") as fh:
                data = fh.read()
            self.assertEqual([k for k, _a, _b in boxes(data)], [b"ftyp", b"moov", b"mdat"])
            table = find(data, b"moov", b"trak", b"mdia", b"minf", b"stbl")
            self.assertEqual(len(table), 2)
            for (start, end), want in zip(table, (chunks[:3], chunks[3:])):
                part = {k: (a, b) for k, a, b in boxes(data, start, end)}
                count, = struct.unpack(">I", data[part[b"stco"][0] + 4:part[b"stco"][0] + 8])
                where = struct.unpack(">%dI" % count, data[part[b"stco"][0] + 8:part[b"stco"][1]])
                sizes = struct.unpack(">%dI" % count, data[part[b"stsz"][0] + 12:part[b"stsz"][1]])
                self.assertEqual([data[o:o + n] for o, n in zip(where, sizes)], want[:count])
            self.assertTrue(mp4.is_ours(self.path("a.mp4")))
        self.assertFalse(mp4.is_ours(self.path("b.mp4", b"\0\0\0\x18ftypisom")))

    def test_incomplete_is_refused(self):
        with self.assertRaises(ValueError):
            mp4.write(self.path("a.mp4"), self.META, b"short")


class PageTest(unittest.TestCase):
    def test_nothing_comes_from_the_internet(self):
        self.assertNotRegex(PAGE, r"https?://|//cdn|import\s*\(|<link|<script src")

    def test_every_avatar_and_scene_can_be_drawn(self):
        for show in video.SHOWS:
            self.assertRegex(PAGE, r"\n  %s\(" % show)
        for look in video.AVATARS.values():
            self.assertTrue(look.get("robot") or "'%s'" % look["style"] in PAGE)


class CommandTest(Case):
    def run_cli(self, *words):
        self.addCleanup(setattr, ui, "_ENABLED", ui._ENABLED)        # --no-color is for this run only
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(words) + ["--no-color"])
        return code, out.getvalue()

    def test_when_video_is_the_command(self):
        self.assertTrue(cli._video_arguments(["video", "a.md"]))
        for words in (["video"], ["video", "banao"], ["video", "new", "idea"], ["video", "about my notes.md"]):
            self.assertFalse(cli._video_arguments(words))
        self.assertEqual(cli.parse_args(["video", "a.md", "--tall", "--avatar", "leo"])["prompt"],
                         ["video", "a.md", "--tall", "--avatar", "leo"])

    def test_strangers_files_are_left_alone(self):
        source, mine = self.path("a.md", "Hello"), self.path("a.mp4", b"holiday")
        self.assertEqual(self.run_cli("video", source)[0], 2)
        with open(mine, "rb") as fh:
            self.assertEqual(fh.read(), b"holiday")

    def test_no_browser_is_explained(self):
        with mock.patch.object(browser, "find", lambda: None):
            code, said = self.run_cli("video", self.path("a.md", "Hello"))
        self.assertEqual(code, 1)
        self.assertIn("Chrome or Edge", said)

    def test_tool(self):
        asked, made = [], []
        ctx = tools.Context(self.dir, config.load(), permit=lambda *a, **k: asked.append(a) or True)
        tool = tools.get("video").fn
        with mock.patch.object(video, "make", lambda out, **k: made.append(out) or ("0:03", ["a note"])):
            self.assertIn("a note", tool(ctx, "o.mp4", script={"scenes": [{"say": "x"}]}).content)
            self.assertTrue(tool(ctx, "o.mp4", script={"scenes": [{"avatar": "bob"}]}).error)
            self.assertTrue(tool(ctx, "o.mp4").error)
            ctx.permit = lambda *a, **k: False
            self.assertTrue(tool(ctx, "o.mp4", script={"scenes": [{"say": "x"}]}).error)
        self.assertEqual((len(asked), len(made)), (1, 1))
        self.assertIn("video", tools.triggered("make a reel about my shop"))


@unittest.skipUnless(browser.find(), "needs Chrome or Edge")
class RealTest(Case):
    def test_a_real_video(self):
        with contextlib.closing(wave.open(self.path("beep.wav"), "wb")) as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"".join(struct.pack("<h", 9000 * (i // 10 % 2 * 2 - 1)) for i in range(8000)))
        steps = []
        out = self.path("v.mp4")
        script = {"music": False, "scenes": [
            {"show": "count", "value": 2, "of": 3, "say": "two of three", "audio": "beep.wav", "avatar": "bolt"},
            {"show": "title", "text": "\u0928\u092e\u0938\u094d\u0924\u0947 <b>", "avatar": "none", "seconds": 0.8}]}
        summary, notes = video.make(out, data=script, resolve=self.path, progress=lambda *a: steps.append(a))
        self.assertIn("1280x720", summary)
        self.assertEqual(notes, [])
        self.assertTrue(steps and video.is_ours(out))
        with open(out, "rb") as fh:
            data = fh.read()
        frames = [struct.unpack(">I", data[a + 8:a + 12])[0]
                  for a, _b in find(data, b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsz")]
        self.assertEqual(frames[0], steps[-1][1])
        self.assertFalse([n for n in os.listdir(self.dir) if n.endswith(".part")])

    def test_a_failure_leaves_nothing(self):
        bad = self.path("bad.png", b"not a picture")
        with self.assertRaises(ValueError):
            video.make(self.path("v.mp4"), data={"scenes": [{"show": "picture", "file": bad}]}, resolve=self.path)
        self.assertEqual(os.listdir(self.dir), ["bad.png"])


if __name__ == "__main__":
    unittest.main()
