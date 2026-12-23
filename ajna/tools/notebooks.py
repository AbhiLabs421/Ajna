"""Jupyter notebooks, as cells rather than as JSON.

A `.ipynb` is a JSON document whose interesting content — the code — lives in
arrays of escaped strings. Reading one raw means the model sees
`["import pandas as pd\\n", "df = pd.read_csv(...)\\n"]`, and editing one that
way means writing JSON escapes by hand and hoping. It goes wrong quietly.

So notebooks get their own read and their own edit, addressed by cell index.
The JSON round-trips through `json` untouched apart from the cell being
changed, so output, metadata and execution counts survive.
"""

import json
import os

from . import Result, register
from .. import ui

MAX_BYTES = 12 * 1024 * 1024
MAX_OUTPUT_CHARS = 700


def is_notebook(path):
    return path.lower().endswith(".ipynb")


def _load(ctx, path):
    """Returns (document, error)."""
    target = ctx.resolve(path)
    if not os.path.isfile(target):
        return None, "%s does not exist" % ctx.rel(target)
    try:
        if os.path.getsize(target) > MAX_BYTES:
            return None, "%s is too large to open safely" % ctx.rel(target)
        with open(target, encoding="utf-8", errors="replace") as fh:
            document = json.load(fh)
    except ValueError as exc:
        return None, "%s is not valid notebook JSON: %s" % (ctx.rel(target), exc)
    except OSError as exc:
        return None, "cannot read %s: %s" % (ctx.rel(target), exc)
    if not isinstance(document.get("cells"), list):
        return None, "%s has no cells array" % ctx.rel(target)
    return document, None


def _save(ctx, path, document):
    target = ctx.resolve(path)
    if ctx.checkpoint:
        ctx.checkpoint.record(target, "notebook")
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(document, fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, target)


def _source(cell):
    source = cell.get("source")
    if isinstance(source, list):
        return "".join(source)
    return source or ""


def _set_source(cell, text):
    """Store as a list of lines, which is how every tool writes notebooks."""
    lines = text.splitlines(keepends=True)
    cell["source"] = lines if lines else [""]


def _outputs(cell):
    parts = []
    for output in cell.get("outputs") or []:
        kind = output.get("output_type")
        if kind == "stream":
            parts.append("".join(output.get("text") or []))
        elif kind in ("execute_result", "display_data"):
            data = output.get("data") or {}
            if "text/plain" in data:
                parts.append("".join(data["text/plain"]))
            else:
                parts.append("[%s]" % ", ".join(sorted(data)))
        elif kind == "error":
            parts.append("%s: %s" % (output.get("ename", "Error"),
                                     output.get("evalue", "")))
    text = "\n".join(p for p in parts if p).strip()
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + "\n… (output truncated)"
    return text


def render(document, path, show_outputs=True):
    """The whole notebook as readable text with cell indices."""
    lines = ["%s — %d cells" % (path, len(document["cells"])), ""]
    for index, cell in enumerate(document["cells"]):
        kind = cell.get("cell_type", "code")
        count = cell.get("execution_count")
        header = "# cell %d (%s%s)" % (
            index, kind, "" if count in (None, "") else ", ran [%s]" % count)
        lines.append(header)
        body = _source(cell).rstrip("\n")
        lines.append(body if body else "(empty)")
        if show_outputs and kind == "code":
            output = _outputs(cell)
            if output:
                lines.append("--- output ---")
                lines.append(output)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


@register(
    "notebook",
    """
    Read or edit a Jupyter notebook by cell, instead of as raw JSON.

    actions:
      read     the whole notebook as text, with cell numbers and outputs
      edit     replace the source of one cell
      insert   add a new cell after a position
      delete   remove a cell

    Reading a .ipynb with the `read` tool shows escaped JSON strings, and
    editing one that way corrupts it. Use this instead. Cell numbers come from
    `read` and shift after an insert or a delete, so re-read before the next
    change.
    """,
    {
        "path": {"type": "string", "description": "Path to the .ipynb file."},
        "action": {"type": "string",
                   "enum": ["read", "edit", "insert", "delete"],
                   "description": "What to do (default: read)."},
        "cell": {"type": "integer",
                 "description": "Which cell, counting from 0. For insert, the "
                                "new cell goes after this one; -1 puts it first."},
        "source": {"type": "string",
                   "description": "New source for edit, or the content for insert."},
        "cell_type": {"type": "string", "enum": ["code", "markdown"],
                      "description": "For insert (default: code)."},
        "outputs": {"type": "boolean",
                    "description": "For read: include cell outputs (default true)."},
    },
    required=["path"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "notebook %s %s" % (a.get("action", "read"),
                                          a.get("path", "?")),
)
def notebook(ctx, path, action="read", cell=None, source=None,
             cell_type="code", outputs=True):
    if not is_notebook(path):
        return Result.fail("%s is not a .ipynb file — use read and edit" % path)

    document, error = _load(ctx, path)
    if error:
        return Result.fail(error)

    action = (action or "read").strip().lower()
    cells = document["cells"]

    if action == "read":
        text = render(document, ctx.rel(ctx.resolve(path)), bool(outputs))
        ctx.read_files[ctx.resolve(path)] = os.path.getmtime(ctx.resolve(path))
        return Result(text, display=ui.c("  %d cells" % len(cells), "grey"),
                      meta={"cells": len(cells)})

    if action == "insert":
        if source is None:
            return Result.fail("insert needs source")
        position = 0 if cell is None else int(cell) + 1
        position = max(0, min(position, len(cells)))
        new = {"cell_type": cell_type if cell_type in ("code", "markdown") else "code",
               "metadata": {}, "source": []}
        if new["cell_type"] == "code":
            new["outputs"] = []
            new["execution_count"] = None
        _set_source(new, source)
        preview = ui.c("  + cell %d (%s)\n" % (position, new["cell_type"]), "green")
        preview += "\n".join(ui.c("  + " + l, "green")
                             for l in source.splitlines()[:15])
        if not ctx.permit("write", ctx.rel(ctx.resolve(path)), preview):
            return Result.fail("user declined the change")
        cells.insert(position, new)
        _save(ctx, path, document)
        return Result("Inserted a %s cell at position %d; the notebook now has "
                      "%d cells." % (new["cell_type"], position, len(cells)),
                      display=ui.c("  inserted cell %d" % position, "grey"))

    if cell is None:
        return Result.fail("%s needs a cell number — call action=\"read\" first"
                           % action)
    index = int(cell)
    if not 0 <= index < len(cells):
        return Result.fail("cell %d does not exist; the notebook has %d cells "
                           "(0 to %d)" % (index, len(cells), len(cells) - 1))

    if action == "delete":
        removed = _source(cells[index]).strip().splitlines()
        preview = "\n".join(ui.c("  - " + l, "red") for l in removed[:15])
        if not ctx.permit("write", ctx.rel(ctx.resolve(path)), preview):
            return Result.fail("user declined the change")
        cells.pop(index)
        _save(ctx, path, document)
        return Result("Deleted cell %d; %d cells remain. Cell numbers after it "
                      "have shifted down by one." % (index, len(cells)),
                      display=ui.c("  deleted cell %d" % index, "grey"))

    if action == "edit":
        if source is None:
            return Result.fail("edit needs source")
        before = _source(cells[index])
        preview = ui.diff(before, source, "%s cell %d" % (ctx.rel(ctx.resolve(path)),
                                                          index))
        if not ctx.permit("write", ctx.rel(ctx.resolve(path)), preview):
            return Result.fail("user declined the change")
        _set_source(cells[index], source)
        if cells[index].get("cell_type") == "code":
            # The stored output no longer belongs to this source.
            cells[index]["outputs"] = []
            cells[index]["execution_count"] = None
        _save(ctx, path, document)
        return Result(
            "Edited cell %d of %s. Its stored output was cleared, since it no "
            "longer matches the code." % (index, ctx.rel(ctx.resolve(path))),
            display=preview)

    return Result.fail("unknown action %r" % action)
