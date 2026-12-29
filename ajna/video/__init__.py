"""`ajna video`: a script in, a narrated MP4 out, with no model and no download.

The voice is the computer's own, the drawing and compression are done by the
Chrome or Edge already installed, and the file is put together here. The
finished video is opened and played from before it is called finished.
"""

import json
import os
import re
import shutil
import subprocess  # noqa: F401 (callers catch its errors)
import tempfile
import time

from . import mp4, voices
from .avatars import AVATARS

THEMES = {
    "indigo": ["#3a2f86", "#17123a", "#0f0b2a", "#f3a63b", "#f7efe1", "#a79fdc"],
    "ocean": ["#0f5a7a", "#08283d", "#051a29", "#ffc857", "#eef7f9", "#86bdd0"],
    "forest": ["#2c6148", "#112a20", "#0a1b14", "#f0b84a", "#f2f3e6", "#9cc3a8"],
    "plum": ["#6d2f60", "#2a1129", "#1b0a1b", "#ff9f6b", "#fbeef0", "#d3a0c6"],
}
SHOWS = ("title", "points", "terminal", "count", "bars", "picture", "none")
PICTURES = (".png", ".jpg", ".jpeg", ".webp")
SOUNDS = (".wav", ".mp3", ".m4a", ".ogg", ".opus", ".flac")
MOST_SCENES, MOST_WORDS = 60, 1500

SAMPLE = {
    "avatar": "maya",
    "shape": "wide",
    "theme": "indigo",
    "scenes": [
        {"show": "title", "text": "Hello", "sub": "Made from a text file",
         "say": "Hi! This video was made from a small text file. Change the words, and it is yours."},
        {"show": "points", "title": "What you can show", "points": ["Points like these", "A chart", "A command"],
         "say": "Show points like these, a chart, or a command."},
        {"avatar": "arjun", "show": "bars", "title": "Visitors",
         "bars": [{"label": "Mon", "value": 40}, {"label": "Tue", "value": 65}, {"label": "Wed", "value": 90}],
         "say": "Another presenter can take over, with another voice."},
        {"show": "title", "text": "Your name", "sub": "your-site.example", "avatar": "none", "seconds": 3},
    ],
}


class VideoError(ValueError):
    pass


def _text(value, what, most=400):
    if value is None:
        return ""
    if isinstance(value, (dict, list, bool)):
        raise VideoError("%s must be text" % what)
    value = " ".join(str(value).split())
    if len(value) > most:
        raise VideoError("%s is too long (%d characters, at most %d)" % (what, len(value), most))
    return value


def _number(value, what, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise VideoError("%s must be a number, not %r" % (what, value))
    if not low <= number <= high:
        raise VideoError("%s must be from %g to %g, not %s" % (what, low, high, value))
    return number


def _pick(value, allowed, what):
    value = str(value).strip().lower()
    if value not in allowed:
        raise VideoError("%s %r is not one of: %s" % (what, value, ", ".join(allowed)))
    return value


def _some(scene, key, where, most):
    items = scene.get(key)
    if not isinstance(items, list) or not items:
        raise VideoError("%s needs a list of %s" % (where, key))
    if len(items) > most:
        raise VideoError("%s has %d %s; at most %d fit" % (where, len(items), key, most))
    return items


def plan(data, resolve=None):
    """Check a script and fill in what it leaves out. Returns (job, files)."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            raise VideoError("the script is not valid JSON: %s" % exc)
    if not isinstance(data, dict) or not isinstance(data.get("scenes"), list) or not data["scenes"]:
        raise VideoError("the script needs a list of scenes")
    if len(data["scenes"]) > MOST_SCENES:
        raise VideoError("%d scenes; at most %d" % (len(data["scenes"]), MOST_SCENES))
    known = {"avatar", "voice", "shape", "theme", "accent", "speed", "music", "quality", "scenes", "title"}
    notes, files = ["not used: %s" % k for k in data if k not in known], {}
    resolve = resolve or os.path.abspath
    who = list(AVATARS) + ["none"]

    def attach(name, kinds, what):
        path = resolve(str(name))
        if os.path.splitext(path)[1].lower() not in kinds:
            raise VideoError("%s must be one of %s, not %s" % (what, " ".join(kinds), os.path.basename(path)))
        if not os.path.isfile(path):
            raise VideoError("%s %s does not exist" % (what, name))
        if os.path.getsize(path) > 60 * 1024 * 1024:
            raise VideoError("%s %s is larger than 60 MB" % (what, name))
        for key, had in files.items():
            if had == path:
                return key
        key = "file%d" % len(files)
        files[key] = path
        return key

    avatar = _pick(data.get("avatar") or "maya", who, "avatar")
    colors = list(THEMES[_pick(data.get("theme") or "indigo", THEMES, "theme")])
    if data.get("accent"):
        if not re.match(r"^#[0-9a-fA-F]{6}$", str(data["accent"])):
            raise VideoError("accent must be a colour like #f3a63b")
        colors[3] = str(data["accent"])
    tall = _pick(data.get("shape") or "wide", ("wide", "tall"), "shape") == "tall"
    quality = int(_number(data.get("quality") or 720, "quality", 720, 1080))
    if quality not in (720, 1080):
        raise VideoError("quality must be 720 or 1080")
    speed = _number(data.get("speed") or 1, "speed", 0.5, 2)
    music = data.get("music", True)
    if isinstance(music, str):
        music = attach(music, SOUNDS, "the music")
    scenes, count = [], 0
    for n, raw in enumerate(data["scenes"], 1):
        where = "scene %d" % n
        if not isinstance(raw, dict):
            raise VideoError("%s must be an object" % where)
        face = _pick(raw.get("avatar") or avatar, who, "avatar")
        show = _pick(raw.get("show") or "none", SHOWS, "%s: show" % where)
        scene = {"show": show, "avatar": face, "say": _text(raw.get("say"), where + ": say", 4000),
                 "voice": _text(raw.get("voice") or (data.get("voice") if face == avatar else ""), "voice", 80)}
        used = {"show", "avatar", "say", "voice", "seconds", "audio"}
        count += len(scene["say"].split())
        if raw.get("audio"):
            scene["audio"] = attach(raw["audio"], SOUNDS, where + ": audio")
        if raw.get("seconds") is not None:
            scene["seconds"] = _number(raw["seconds"], where + ": seconds", 0.5, 60)
        elif not scene["say"] and not raw.get("audio"):
            scene["seconds"] = 3.0
        if show in ("title", "points", "count", "bars", "picture"):
            used |= {"title", "text", "sub"}
            scene["title"] = _text(raw.get("text") or raw.get("title") if show == "title" else raw.get("title"),
                                   where + ": title", 60 if show == "title" else 90)
            scene["sub"] = _text(raw.get("sub"), where + ": sub", 120)
        if show == "title":
            used.add("code")
            scene["code"] = _text(raw.get("code"), where + ": code", 60)
            if not scene["title"]:
                raise VideoError("%s needs text for its title" % where)
        elif show == "points":
            used.add("points")
            scene["points"] = [_text(p, where + ": a point", 110) for p in _some(raw, "points", where, 6)]
        elif show == "terminal":
            used |= {"command", "output"}
            scene["command"] = _text(raw.get("command"), where + ": command", 160)
            output = raw.get("output") or []
            output = output.split("\n") if isinstance(output, str) else output
            if not scene["command"] or not isinstance(output, list):
                raise VideoError("%s needs a command, and output as a list of lines" % where)
            if len(output) > 12:
                raise VideoError("%s has %d lines of output; at most 12 fit" % (where, len(output)))
            scene["output"] = [str(line).rstrip()[:200] for line in output]
        elif show == "count":
            used |= {"value", "of"}
            scene["of"] = int(_number(raw.get("of"), where + ": of", 1, 100))
            scene["value"] = int(_number(raw.get("value"), where + ": value", 0, scene["of"]))
        elif show == "bars":
            used.add("bars")
            scene["bars"] = []
            for bar in _some(raw, "bars", where, 7):
                if not isinstance(bar, dict):
                    raise VideoError("%s: each bar needs a label and a value" % where)
                value = _number(bar.get("value"), where + ": a bar's value", 0, 1e15)
                scene["bars"].append({"label": _text(bar.get("label"), "a label", 24), "value": value,
                                      "show": _text(bar.get("show"), "a value", 16) or "{:,.10g}".format(value)})
        elif show == "picture":
            used.add("file")
            if not raw.get("file"):
                raise VideoError("%s needs a file" % where)
            scene["file"] = attach(raw["file"], PICTURES, where + ": the picture")
        notes += ["not used: scene %d %s" % (n, k) for k in raw if k not in used]
        scenes.append(scene)
    if count > MOST_WORDS:
        raise VideoError("%d words to say, which is over ten minutes; at most %d" % (count, MOST_WORDS))
    size = (720, 1280) if tall else (1280, 720)
    return {"w": size[0], "h": size[1], "scale": quality / 720.0, "fps": 30, "colors": colors, "speed": speed,
            "music": music, "scenes": scenes, "avatars": AVATARS, "notes": notes}, files


def _plain(text):
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"(\*\*|__|`|(?<!\w)[*_]|[*_](?!\w))", "", text).strip()


def from_text(text):
    """A script from plain text or markdown.

    `#` is a title in 3D, `##` with bullets is a slide, a code block is a
    terminal, `![](chart.png)` is a picture, `arjun: Hello` changes who is
    speaking, and every other paragraph is said.
    """
    scenes, who, now = [], None, None
    lines, i = text.replace("\r\n", "\n").split("\n"), 0

    def start(**scene):
        nonlocal now
        now = dict(scene, **({"avatar": who} if who else {}))
        now["_said"] = []
        scenes.append(now)
        return now

    while i < len(lines):
        line = lines[i].strip()
        i += 1
        fence = re.match(r"^(```+|~~~+)", line)
        heading = re.match(r"^(#+)\s+(.*?)\s*#*$", line)
        bullet = re.match(r"^(?:[-*+]|\d+[.)])\s+(.*)", line)
        picture = re.match(r"^!\[([^\]]*)\]\(\s*<?([^)>]+?)>?\s*\)$", line)
        speaker = re.match(r"^\**(\w+)\**:\**\s+(.*)", line)
        if fence:
            block = []
            while i < len(lines) and not lines[i].strip().startswith(fence.group(1)):
                block.append(lines[i].rstrip())
                i += 1
            i += 1
            block = [b for b in block if b.strip()]
            if block:
                start(show="terminal", command=re.sub(r"^[$>]\s*", "", block[0].strip()), output=block[1:13])
        elif heading and heading.group(2):
            title = _plain(heading.group(2))
            if len(heading.group(1)) == 1 and len(title) <= 60:
                start(show="title", text=title)
            else:
                start(show="points", title=title[:90], points=[])
        elif picture:
            start(show="picture", file=picture.group(2), title=_plain(picture.group(1)))
        elif bullet:
            if now is None or now["show"] != "points":
                start(show="points", points=[])
            if len(now["points"]) == 6:
                start(show="points", title=now.get("title", ""), points=[])
            now["points"].append(_plain(bullet.group(1)))
        elif line and not re.match(r"^([-*_]\s*){3,}$|^\|", line):
            if speaker and speaker.group(1).lower() in AVATARS:
                who, line = speaker.group(1).lower(), speaker.group(2)
                if now is None or now["_said"] or now["show"] == "none":
                    start(show="none")
                now["avatar"] = who
            if now is None or (now["show"] == "none" and sum(map(len, now["_said"])) > 220):
                start(show="none")
            now["_said"].append(_plain(line))
    out = []
    for scene in scenes:
        said = " ".join(scene.pop("_said"))
        if not said and scene["show"] == "points":
            said = ". ".join(p.rstrip(".") for p in ([scene.get("title", "")] + scene["points"]) if p) + "."
        elif not said and scene["show"] == "title":
            said = scene["text"]
        if scene["show"] == "points" and not scene["points"]:
            scene["show"], scene["text"] = "title", scene.pop("title")[:60]
            scene.pop("points")
        scene["say"] = said
        out.append(scene)
    if not out:
        raise VideoError("there is nothing to say in that text")
    return {"scenes": out}


def make(out, source=None, data=None, text=None, options=None, resolve=None, progress=None):
    """Make the video. Returns (one-line summary, [things worth knowing])."""
    from . import browser
    if os.path.splitext(out)[1].lower() != ".mp4":
        raise VideoError("the output must end in .mp4")
    if source:
        with open(source, encoding="utf-8-sig") as fh:
            text = fh.read()
        if os.path.splitext(source)[1].lower() == ".json":
            data, text = text, None
        if resolve is None:
            folder = os.path.dirname(os.path.abspath(source))
            resolve = lambda name: os.path.join(folder, name)
    if data is None:
        data = from_text(text or "")
    elif isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            raise VideoError("the script is not valid JSON: %s" % exc)
    if options and isinstance(data, dict):
        data = dict(data, **options)
    job, files = plan(data, resolve)
    notes, started = job.pop("notes"), time.time()
    if not browser.find():
        browser.run(job, files)                 # says what is missing, before any work is done
    folder = tempfile.mkdtemp(prefix="ajna-video-")
    try:
        used = _voices(job, files, folder, notes)
        got = browser.run(job, files, out, progress)
    finally:
        shutil.rmtree(folder, True)
    meta = got["meta"]
    seconds = len(meta["video"]["sizes"]) / float(meta["fps"])
    summary = "%d:%02d, %dx%d, %.1f MB, %s, made in %.0f s" % (
        seconds // 60, seconds % 60, meta["w"], meta["h"], os.path.getsize(out) / 1048576.0,
        "voice " + ", ".join(used) if used else "no voice", time.time() - started)
    return summary, notes


def _voices(job, files, folder, notes):
    """Speak every scene; put the sound files and word times in the job."""
    spoken = [s for s in job["scenes"] if s["say"] and "audio" not in s and s["voice"].lower() != "none"]
    for scene in job["scenes"]:
        scene["words"] = voices.words(scene["say"], None)
    if not spoken:
        return []
    have = voices.available()
    if not have:
        notes.append("this computer has no speech voices, so the video has subtitles only")
        return []
    lines = []
    for scene in spoken:
        look = AVATARS.get(scene["avatar"]) or AVATARS["maya"]
        name = voices.choose(have, scene["say"], scene["voice"], look["voices"], look["sex"])
        lines.append({"text": scene["say"], "voice": name, "speed": job["speed"]})
    for n, (scene, (path, cues)) in enumerate(zip(spoken, voices.speak(lines, folder))):
        files["say%d" % n], scene["audio"] = path, "say%d" % n
        scene["words"] = voices.words(scene["say"], cues)
    return list(dict.fromkeys(re.sub(r"^Microsoft ", "", line["voice"]) for line in lines))


def presenters(out):
    """A picture of every avatar with its name, to choose from."""
    from . import browser
    job, files = plan({"scenes": [{"say": "x"}]})
    job["sheet"] = list(AVATARS)
    got = browser.run(job, files)
    with open(out, "wb") as fh:
        fh.write(got["stills"][0])


def is_ours(path):
    return mp4.is_ours(path)
