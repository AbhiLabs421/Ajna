"""The `video` tool: a narrated MP4 from a script (see ajna/video)."""

import os

from . import Result, register
from .. import lazy, ui

video = lazy.module("ajna.video")


@register(
    "video",
    """
    Make a narrated MP4 with a talking drawn presenter, 3D titles, slides,
    charts and subtitles. It uses the computer's own voices and its Chrome or
    Edge; no other model, service or download.

    Give ONE of: `source`, a .json, .md or .txt file to turn into a video as it
    is; or `script`:
    {"avatar": "maya", "shape": "wide" or "tall" (phones), "theme": "indigo|ocean|forest|plum",
     "scenes": [{"say": "what is spoken", "show": ..., "avatar": optional other presenter}]}
    avatars: maya, arjun, zara, nia, kenji, leo, grace, bolt (a robot), none.
    show, and what each needs:
      title     text, sub, code            letters in 3D
      points    title, points: [..]        at most 6, each short
      terminal  command, output: [..]      only output that was really printed
      count     value, of, title           "36 of 40"
      bars      title, bars: [{"label", "value"}]
      picture   file (.png .jpg .webp), title
      none      just the presenter
    About 2.5 words a second. Keep each `say` to one to three sentences and
    make the first one say why to watch. Never invent numbers, quotes or
    results for a video. Real people are not available as presenters.
    """,
    {
        "path": {"type": "string", "description": "The .mp4 to write."},
        "source": {"type": "string", "description": "A script or text file to convert."},
        "script": {"type": "object", "description": "The script itself."},
    },
    required=("path",),
    concurrent=False,
    mutating=True,
    summary=lambda a: "video %s" % a.get("path", "?"),
)
def video_tool(ctx, path, source=None, script=None):
    target = ctx.resolve(path)
    if bool(source) == bool(script):
        return Result.fail("video needs exactly one of source or script")
    if source:
        source = ctx.resolve(source)
        if not os.path.isfile(source):
            return Result.fail("%s does not exist" % ctx.rel(source))
    if os.path.exists(target) and not video.is_ours(target):
        return Result.fail("%s exists and was not made by ajna, so it was left alone; choose another name"
                           % ctx.rel(target))
    try:
        if script:
            video.plan(script, ctx.resolve)             # refuse a bad script before asking the user
    except ValueError as exc:
        return Result.fail("video: %s" % exc)
    preview = ui.c("  %s %s" % ("overwrite" if os.path.exists(target) else "create", ctx.rel(target)), "byellow")
    if not ctx.permit("write", ctx.rel(target), preview):
        return Result.fail("user declined the write to %s" % ctx.rel(target))
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    if ctx.checkpoint:
        ctx.checkpoint.record(target, "write")
    spinner = ui.Spinner("getting the voice ready").start()
    try:
        summary, notes = video.make(
            target, source=source, data=script, resolve=ctx.resolve,
            progress=lambda n, total: spinner.update("drawing frame %d of %d" % (n, total)))
    except (OSError, ValueError, video.subprocess.SubprocessError) as exc:
        return Result.fail("video: %s" % exc)
    finally:
        spinner.stop()
    return Result("Wrote %s (%s). It was opened again and plays. Nobody has watched or heard it: say so, and ask "
                  "the user to check how names are pronounced.%s" % (
                      ctx.rel(target), summary, "".join("\nTell the user: " + n for n in notes)),
                  display=ui.c("  wrote %s, %s" % (ctx.rel(target), summary), "grey"))
