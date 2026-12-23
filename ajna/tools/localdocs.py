"""The `docs` tool: search the code installed on this machine.

Answers come from the files on disk, so a result is never out of date and
never describes a different version than the one that will actually run. That
is the whole reason to prefer it over the web for API questions.
"""

import os
import time

from . import Result, register
from .. import ui

_CACHE = {}


def _index_for(ctx, rebuild=False):
    """Load or build the index for this workspace, once per process."""
    from .. import index as idx

    key = os.path.abspath(ctx.root)
    if not rebuild and key in _CACHE:
        return _CACHE[key], False

    idx.prune_stale()
    path = idx.index_path(key)
    if not rebuild:
        existing = idx.Index.load(path)
        if existing is not None:
            _CACHE[key] = existing
            return existing, False

    spinner = ui.Spinner("indexing this project and its dependencies")
    spinner.start()
    try:
        built = idx.build(key)
        built.finalise()
        try:
            built.save(path)
        except OSError:
            pass
    finally:
        spinner.stop()
    _CACHE[key] = built
    return built, True


@register(
    "docs",
    """
    Search the code installed on this machine: this project, the packages it
    imports, and the standard library. Returns real signatures and docstrings,
    read from the files that will actually run.

    Use it before `websearch` for any question about an API — what arguments a
    function takes, what a class provides, where something is defined. The
    answer here matches the installed version; a web result describes whichever
    version its author had.

    Query it the way you would a search box: "parse a url into components",
    "run a subprocess and capture output", "json decode custom object hook".
    """,
    {
        "query": {"type": "string",
                  "description": "What you are looking for, in plain words or "
                                 "as an identifier."},
        "limit": {"type": "integer",
                  "description": "How many results (default 6, max 25)."},
        "kind": {"type": "string", "enum": ["function", "class", "method", "module"],
                 "description": "Restrict to one kind of symbol."},
        "rebuild": {"type": "boolean",
                    "description": "Re-index first. Use after installing a package."},
    },
    required=["query"],
    summary=lambda a: "docs %s" % (a.get("query", "?")[:60]),
)
def docs(ctx, query, limit=6, kind=None, rebuild=False):
    query = (query or "").strip()
    if not query:
        return Result.fail("empty query")

    started = time.time()
    try:
        index, was_built = _index_for(ctx, rebuild=bool(rebuild))
    except Exception as exc:
        return Result.fail("could not build the index: %s: %s"
                           % (type(exc).__name__, exc))

    limit = max(1, min(int(limit or 6), 25))
    hits = index.search(query, limit=limit, kind=kind)

    if not hits:
        return Result(
            "Nothing in this project, its dependencies or the standard library "
            "matches %r. If the package is installed but was added recently, "
            "retry with rebuild=true. If it is not installed, use websearch."
            % query,
            display=ui.c("  no matches", "grey"))

    # BM25 returns the best of a bad lot without saying so. Asked for
    # "kubernetes ingress controller" against a corpus containing none of it,
    # it confidently returned NimController and FilterVisibilityController —
    # one term of three. Coverage separates an answer from the nearest thing
    # present, and the model needs to be told which one it is holding.
    strong = [h for h in hits if h.get("coverage", 0) >= 0.5]
    weak = [h for h in hits if h.get("coverage", 0) < 0.5]

    if not strong:
        near = "\n".join("  %s  (matches %.0f%% of the query)"
                         % (h["n"], 100 * h.get("coverage", 0))
                         for h in hits[:3])
        return Result(
            "Nothing here matches %r well. The closest symbols share only part "
            "of the wording, so treat them as unrelated:\n\n%s\n\n"
            "If the package is installed but was added recently, retry with "
            "rebuild=true. Otherwise it is not on this machine — use websearch."
            % (query, near),
            display=ui.c("  no strong match", "grey"))

    hits = strong

    # The packed index stores a file and a line, not the text. Read the text
    # back now, for these few results only.
    cache = {}
    for hit in hits:
        index.hydrate(hit, cache)

    tiers = {0: "this project", 1: "imported", 2: "stdlib", 3: "installed"}
    lines = []
    for hit in hits:
        where = tiers.get(hit.get("near", 3), "installed")
        location = "%s:%d" % (ctx.rel(hit["p"]), hit.get("l", 1))
        head = "%s%s" % (hit["n"], hit.get("s") or "")
        body = "   %s  [%s, %s]" % (location, hit["k"], where)
        lines.append("%s\n%s%s" % (head, body,
                                   "\n   " + hit["d"] if hit.get("d") else ""))

    note = ""
    if was_built:
        note = "\n\n(index built just now over %d symbols)" % len(index.docs)
    if weak:
        note += "\n(%d weaker match%s withheld as probably unrelated)" % (
            len(weak), "" if len(weak) == 1 else "es")

    return Result(
        "%d result%s for %r, from the code installed here:\n\n%s%s"
        % (len(hits), "" if len(hits) == 1 else "s", query,
           "\n\n".join(lines), note),
        display=ui.c("  %d symbols in %.0f ms" % (len(hits),
                                                  (time.time() - started) * 1000),
                     "grey"),
        meta={"count": len(hits)},
    )
