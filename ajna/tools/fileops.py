"""The `files` tool: move, copy, make folders and delete, without a shell.

Through `shell` these are `mv` on one machine and `Move-Item` on the next,
`rm -rf` that cannot be taken back, and quoting that breaks on a space in a
path. Here they are one call each, the same everywhere, and confined to the
workspace. Delete never deletes: it moves into ajna's trash, and `restore`
brings it back. File changes are also recorded for `/undo`.
"""

import json
import os
import shutil
import time

from . import Result, register
from .. import ui
from ..config import HOME_DIR

TRASH = os.path.join(HOME_DIR, "trash")
PROTECTED = {".git", ".hg", ".svn"}


def _inside(ctx, path):
    return ctx.inside(path)


def _protected(ctx, path):
    rel = os.path.relpath(path, ctx.root).replace("\\", "/")
    return rel in (".", "") or rel.split("/")[0] in PROTECTED


def _record(ctx, path):
    if ctx.checkpoint and os.path.isfile(path):
        ctx.checkpoint.record(path, "files")


def _record_new(ctx, path):
    # Recording a path that does not exist yet lets /undo remove it again.
    if ctx.checkpoint and not os.path.exists(path):
        ctx.checkpoint.record(path, "files")


def _size(path):
    if os.path.isfile(path):
        return os.path.getsize(path), 1
    total = count = 0
    for base, _dirs, names in os.walk(path):
        for n in names:
            try:
                total += os.path.getsize(os.path.join(base, n))
                count += 1
            except OSError:
                pass
    return total, count


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%d B" % n


def _trash(path):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slot = os.path.join(TRASH, "%s-%d" % (stamp, int(time.time() * 1000) % 100000))
    os.makedirs(slot, exist_ok=True)
    dest = os.path.join(slot, os.path.basename(path.rstrip("\\/")) or "item")
    shutil.move(path, dest)
    with open(os.path.join(slot, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({"original": path, "item": dest, "at": time.time()}, fh)
    return dest


def trashed(limit=50):
    """Newest first: [(slot, manifest)]."""
    if not os.path.isdir(TRASH):
        return []
    out = []
    for name in sorted(os.listdir(TRASH), reverse=True):
        manifest = os.path.join(TRASH, name, "manifest.json")
        try:
            with open(manifest, encoding="utf-8") as fh:
                out.append((os.path.join(TRASH, name), json.load(fh)))
        except (OSError, ValueError):
            continue
        if len(out) >= limit:
            break
    return out


@register(
    "files",
    """
    Move, copy, create folders and delete, inside the workspace, on any OS.
    Prefer this to shell commands like mv, cp, rm, mkdir, Move-Item.

    actions:
      move      `path` to `dest` (also renames)
      copy      `path` to `dest`; folders are copied whole
      mkdir     create `path` and any missing parents
      delete    move `path` to ajna's trash (recoverable, not erased)
      restore   bring back the most recent deleted item, or the one whose
                original path is `path`; without either, lists the trash
      info      size, file count and modification time of `path`
    """,
    {
        "action": {"type": "string",
                   "enum": ["move", "copy", "mkdir", "delete", "restore", "info"],
                   "description": "What to do."},
        "path": {"type": "string", "description": "The file or folder."},
        "dest": {"type": "string", "description": "For move/copy: where to."},
        "overwrite": {"type": "boolean", "description": "For move/copy: replace an existing file at dest."},
    },
    required=["action"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "files %s %s%s" % (a.get("action", "?"), a.get("path", ""),
                                         " -> " + a["dest"] if a.get("dest") else ""),
)
def files(ctx, action, path=None, dest=None, overwrite=False):
    action = (action or "").strip().lower()
    try:
        src = ctx.resolve(path) if path else None
        dst = ctx.resolve(dest) if dest else None
    except Exception as exc:
        return Result.fail(str(exc))

    if action == "info":
        if not src or not os.path.exists(src):
            return Result.fail("%s does not exist" % (path or "path"))
        total, count = _size(src)
        kind = "folder" if os.path.isdir(src) else "file"
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(src)))
        return Result("%s: %s, %s%s, modified %s" % (
            ctx.rel(src), kind, _human(total),
            ", %d files" % count if kind == "folder" else "", when))

    if action == "restore":
        items = trashed()
        if not items:
            return Result("The trash is empty.")
        if not src and path is None:
            pick = items[0]
        else:
            pick = next((i for i in items if os.path.normcase(i[1]["original"])
                         == os.path.normcase(src or "")), None)
            if pick is None:
                listing = "\n".join("  %s  (deleted %s)" % (
                    m["original"], time.strftime("%Y-%m-%d %H:%M", time.localtime(m["at"])))
                    for _s, m in items[:20])
                return Result("Nothing in the trash came from %s. Recent deletions:\n%s"
                              % (path, listing))
        slot, manifest = pick
        original = manifest["original"]
        if os.path.exists(original):
            return Result.fail("%s exists again; move it away first, then restore" % original)
        if not ctx.permit("write", ctx.rel(original),
                          ui.c("  restore %s from the trash" % ctx.rel(original), "byellow")):
            return Result.fail("user declined the restore")
        os.makedirs(os.path.dirname(original) or ".", exist_ok=True)
        shutil.move(manifest["item"], original)
        shutil.rmtree(slot, ignore_errors=True)
        return Result("Restored %s." % ctx.rel(original))

    if not src:
        return Result.fail("%s needs a path" % action)
    if not _inside(ctx, src) and action in ("move", "delete"):
        return Result.fail("%s is outside the workspace; files only moves or deletes inside %s"
                           % (src, ctx.root))
    if _protected(ctx, src) and action in ("move", "delete"):
        return Result.fail("refusing to %s %s" % (action, ctx.rel(src)))

    if action == "mkdir":
        if not _inside(ctx, src):
            return Result.fail("%s is outside the workspace" % src)
        if os.path.isdir(src):
            return Result("%s already exists." % ctx.rel(src))
        if os.path.exists(src):
            return Result.fail("%s exists and is a file" % ctx.rel(src))
        if not ctx.permit("write", ctx.rel(src), ui.c("  mkdir %s" % ctx.rel(src), "byellow")):
            return Result.fail("user declined")
        os.makedirs(src, exist_ok=True)
        return Result("Created folder %s." % ctx.rel(src))

    if not os.path.exists(src):
        return Result.fail("%s does not exist" % ctx.rel(src))

    if action == "delete":
        total, count = _size(src)
        preview = ui.c("  move %s to the trash (%s%s; recoverable with files restore)" % (
            ctx.rel(src), _human(total), ", %d files" % count if os.path.isdir(src) else ""),
            "byellow")
        if not ctx.permit("write", ctx.rel(src), preview):
            return Result.fail("user declined the delete")
        _record(ctx, src)
        _trash(src)
        ctx.read_files.pop(src, None)
        return Result("Moved %s to the trash (%s). `files restore` brings it back."
                      % (ctx.rel(src), _human(total)))

    if action in ("move", "copy"):
        if not dst:
            return Result.fail("%s needs dest" % action)
        if not _inside(ctx, dst):
            return Result.fail("%s is outside the workspace" % dst)
        if _protected(ctx, dst):
            return Result.fail("refusing to write into %s" % ctx.rel(dst))
        if os.path.isdir(dst) and not os.path.isdir(src):
            dst = os.path.join(dst, os.path.basename(src))
        if os.path.abspath(dst).startswith(os.path.abspath(src) + os.sep):
            return Result.fail("cannot %s a folder into itself" % action)
        if os.path.exists(dst):
            if not overwrite or os.path.isdir(dst):
                return Result.fail("%s already exists%s" % (
                    ctx.rel(dst), "" if os.path.isdir(dst) else "; pass overwrite: true to replace it"))
        verb = "move" if action == "move" else "copy"
        if not ctx.permit("write", ctx.rel(dst),
                          ui.c("  %s %s -> %s" % (verb, ctx.rel(src), ctx.rel(dst)), "byellow")):
            return Result.fail("user declined the %s" % verb)
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        if os.path.exists(dst):
            _record(ctx, dst)
            _trash(dst)              # what overwrite replaces is kept too
        else:
            _record_new(ctx, dst)
        if action == "move":
            _record(ctx, src)
            shutil.move(src, dst)
            if src in ctx.read_files:
                ctx.read_files[dst] = ctx.read_files.pop(src)
        elif os.path.isdir(src):
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git"))
        else:
            shutil.copy2(src, dst)
        return Result("%s %s -> %s." % ("Moved" if action == "move" else "Copied",
                                        ctx.rel(src), ctx.rel(dst)))

    return Result.fail("unknown action %r" % action)
