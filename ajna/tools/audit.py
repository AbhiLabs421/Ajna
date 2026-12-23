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
        "profile": {"type": "string", "enum": ["quick", "standard", "deep"],
                    "description": "Run the full multi-agent audit instead: "
                                   "recon, a read-only hunter per attack class "
                                   "(any language), a skeptic verifier per "
                                   "finding, and report files. Costs many "
                                   "model calls; use when asked for a full "
                                   "security audit or review."},
    },
    concurrent=False,
    mutating=True,     # it executes generated proofs, so it asks first
    summary=lambda a: "audit %s" % (a.get("path") or "."),
)
def audit(ctx, path=None, kind=None, profile=None):
    from .. import cyber, cyberproof

    target = ctx.resolve(path) if path else ctx.root
    if not os.path.isdir(target):
        return Result.fail("%s is not a directory" % ctx.rel(target))
    if profile:
        return _full_audit(ctx, target, profile)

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


def _full_audit(ctx, target, profile):
    from .. import hunt

    if profile not in hunt.PROFILES:
        return Result.fail("profile must be quick, standard or deep")
    if ctx.spawn is None or ctx.depth >= 1:
        return Result.fail("the full audit runs sub-agents, which a sub-agent "
                           "cannot do; run it from the main session (/audit)")
    calls = hunt.PROFILES[profile]["budget"]
    preview = ui.c("  %s security audit of %s: up to %d read-only sub-agent "
                   "calls, plus execution proofs for Python findings in a "
                   "throwaway copy" % (profile, ctx.rel(target), calls), "byellow")
    if not ctx.permit("shell", "audit " + ctx.rel(target), preview):
        return Result.fail("user declined the audit")
    owner = getattr(ctx.spawn, "__self__", None)
    run = hunt.Audit(target, ctx.spawn, profile=profile,
                     client=getattr(owner, "client", None))
    doc = run.run()
    lines = [hunt.summary_line(doc), "Report files in %s" % run.out, ""]
    for f in doc["findings"]:
        lines.append("[%s] %s %s:%d -- %s\n    %s" % (
            f["severity"].upper(), f["verdict"], f["file"], f["line"], f["title"],
            (f["reason"] or "")[:300]))
    return Result("\n".join(lines),
                  display=ui.c("  " + hunt.summary_line(doc), "grey"),
                  meta={"findings": len(doc["findings"])})
