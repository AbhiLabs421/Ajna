"""The `library` tool: search a folder of documents, and check a quote.

The search and the check are ajna/library.py; `ajna ask` runs both without
the model having a say in it. In a session the model calls them itself.
"""

import os

from . import Result, register
from .. import lazy, office, ui

library = lazy.module("ajna.library")


@register(
    "library",
    """
    Search a folder of documents (PDF, Word, Excel, PowerPoint, text, HTML) by
    meaningful words, and check quotes against them.

    actions:
      search   the best passages for `query`, each with its file and page,
               sheet row or line. Files are indexed once; later searches are
               instant. If nothing fits, try other words, in the language of
               the documents.
      check    is `quote` in the documents word for word? Returns where, and
               the whole sentence around it.

    Use it for any question about what the user's documents say. Name the file
    and page in your answer, and `check` a sentence before you put it in
    quotation marks. For code use `docs` or `grep`; for one short file use `read`.
    """,
    {
        "path": {"type": "string", "description": "Folder or file (default: the workspace)."},
        "query": {"type": "string", "description": "For search: words the documents would use."},
        "quote": {"type": "string", "description": "For check: the exact words."},
        "action": {"type": "string", "enum": ["search", "check"]},
        "limit": {"type": "integer", "description": "Passages to return (default 6, max 20)."},
    },
    concurrent=False,
    summary=lambda a: "library %s" % (a.get("quote") or a.get("query") or "?")[:60],
)
def library_tool(ctx, path=None, query=None, quote=None, action=None, limit=6):
    action = action or ("check" if quote else "search")
    wanted = (quote if action == "check" else query) or query or quote
    if not wanted or not wanted.strip():
        return Result.fail("library needs a query to search for, or a quote to check")
    target = ctx.resolve(path)
    if not os.path.exists(target):
        return Result.fail("%s does not exist" % ctx.rel(target))
    spinner = ui.Spinner("looking at the files").start()
    try:
        with library.Library(target) as lib:
            state = lib.sync(lambda n, total, name: spinner.update(
                "reading %d of %d: %s" % (n, total, name[-50:])))
            if action == "check":
                return _check(lib, wanted)
            hits = lib.search(wanted, max(1, min(int(limit or 6), 20)))
            notes = ["%d files, %d passages" % (state.files, state.passages)]
            notes += ["not fully read: %s: %s" % item for item in state.problems[:10]]
            if state.capped:
                notes.append("only the first %d files were read" % state.files)
            body = library.render(lib, hits) or "no passage contains any of those words; try others"
            return Result(body + "\n\n(" + "; ".join(notes) + ")",
                          display=ui.c("  %d passages from %d files" % (len(hits), state.files), "grey"))
    except (office.OfficeError, OSError, ValueError, library.sqlite3.Error) as exc:
        return Result.fail("library: %s" % exc)
    finally:
        spinner.stop()


def _check(lib, quote):
    found = lib.verify(quote, sections=lib.all_sections())
    if found is None:
        return Result("NOT FOUND: those words are not in the documents as written. Do not present "
                      "them as a quote.", display=ui.c("  quote not found", "byellow"))
    where = found.file + (", " + found.place if found.place else "")
    return Result("FOUND in %s. The full sentence: %s" % (
        where, " ".join(filter(None, (found.before, found.quote, found.after)))),
        display=ui.c("  found in " + where, "grey"))
