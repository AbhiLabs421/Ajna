"""The `audit` tool: the same proof-carrying security scan, for the agent.

`/cyber` is the human entry point. This is so the agent can run the audit
itself — "check this before we ship", "did my fix actually close it" — and get
back findings it can act on, each with the proof that it is real.
"""

import os
import time

from . import Result, register
from .. import ui


@register(
    "audit",
    """
    Scan this project for vulnerabilities and prove each one by executing it.

    Every candidate is either demonstrated against a throwaway copy of the
    code — a payload runs, a marker appears, a path escapes its root — or it
    is dropped. What comes back is what could actually be made to happen, not
    what looked suspicious.

    Run it before shipping, and again after a fix: a fix that works turns a
    PROVEN finding into nothing.

    This only ever examines files in this workspace. It has no notion of a
    remote target.
    """,
    {
        "path": {"type": "string",
                 "description": "Directory to audit (default: the workspace root)."},
        "kind": {"type": "string",
                 "description": "Only this class, e.g. sql_injection, "
                                "command_injection, path_traversal."},
    },
    concurrent=False,
    mutating=True,     # it executes generated proofs, so it asks first
    summary=lambda a: "audit %s" % (a.get("path") or "."),
)
def audit(ctx, path=None, kind=None):
    from .. import cyber, cyberproof

    target = ctx.resolve(path) if path else ctx.root
    if not os.path.isdir(target):
        return Result.fail("%s is not a directory" % ctx.rel(target))

    preview = ui.c("  audit %s — runs generated proof-of-concept code against "
                   "a throwaway copy" % ctx.rel(target), "byellow")
    if not ctx.permit("shell", "audit " + ctx.rel(target), preview):
        return Result.fail("user declined the audit")

    started = time.time()
    candidates = cyber.scan(target)
    if kind:
        candidates = [c for c in candidates if c.kind == kind]
    if not candidates:
        return Result(
            "No candidate patterns found in %s%s. That is not a clean bill of "
            "health — it means none of the classes this checks for are present "
            "in a recognisable form." % (ctx.rel(target),
                                         " for %s" % kind if kind else ""),
            display=ui.c("  nothing to check", "grey"))

    kept, dropped = cyberproof.verify(candidates, target)
    text = cyberproof.report(kept, dropped, target, time.time() - started)

    proven = [f for f in kept if f.verdict == cyber.PROVEN]
    confirmed = [f for f in kept if f.verdict == cyber.CONFIRMED]

    colour = "bred" if proven else ("byellow" if confirmed else "grey")
    return Result(
        text,
        display=ui.c("  %d proven, %d confirmed, %d dropped"
                     % (len(proven), len(confirmed), len(dropped)), colour),
        error=bool(proven),
        meta={"proven": len(proven), "confirmed": len(confirmed),
              "dropped": len(dropped)},
    )
