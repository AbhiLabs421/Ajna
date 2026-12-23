"""The `prove` tool: turn "I fixed it" into something checkable.

Saying a bug is fixed costs nothing, so it gets said whether or not it is
true. This makes the claim cheap to check instead: run the test against the
code as it was before the change and against the code as it is now, and let
the pair of results decide.

The verdict a weak model cannot talk its way past is VACUOUS — a test written
after the fact that passes on the broken code too. That is the usual way a
green run means nothing, and it is invisible unless somebody actually runs the
test against the old code.
"""

import os

from . import Result, register
from .. import ui


@register(
    "prove",
    """
    Prove that a change actually fixes something, by running a test against
    the code before the change as well as after it.

    Use it when you would otherwise say "fixed". Write or point at a test that
    demonstrates the bug, then call this. Four outcomes:

      PROVEN      fails on the old code, passes on the new — a real fix
      VACUOUS     passes on the old code too, so it proves nothing about the fix
      NOT FIXED   still fails
      REGRESSION  used to pass, fails now

    Only PROVEN justifies telling the user it is fixed. If you get VACUOUS,
    the test does not exercise the bug — write one that does.

    The "before" state comes from this turn's snapshots, so run it in the same
    turn as the change. Test files are not rolled back, so a test you just
    wrote still runs against the old code — which is the whole measurement.
    """,
    {
        "command": {"type": "string",
                    "description": "How to run the test, e.g. "
                                   "\"python -m pytest -q tests/test_bug.py\". "
                                   "Leave it out and one will be guessed."},
        "test_files": {"type": "array", "items": {"type": "string"},
                       "description": "Test files that must NOT be rolled "
                                      "back — usually the test you just wrote."},
        "turn": {"type": "integer",
                 "description": "Which turn's changes to check (default: this one)."},
    },
    concurrent=False,
    mutating=True,      # it runs the project's tests
    summary=lambda a: "prove %s" % (a.get("command") or "the fix")[:60],
)
def prove(ctx, command=None, test_files=None, turn=None):
    from .. import proof

    marks = ctx.checkpoint
    if marks is None:
        return Result.fail(
            "checkpoints are switched off, so there is no record of what the "
            "code looked like before the change and nothing to compare against")

    recorded = marks.turns()
    if not recorded:
        return Result.fail(
            "no files have been changed yet, so there is nothing to prove. "
            "Make the fix first, then prove it.")
    if turn is not None and int(turn) not in recorded:
        # A model that guesses a turn number gets a specific answer. The
        # first version reported this as "nothing has been changed", which
        # was false and sent it looking for a different problem.
        return Result.fail(
            "there is no turn %s. Turns with recorded changes: %s. Leave the "
            "argument out to check the most recent one."
            % (turn, ", ".join(str(t) for t in recorded)))

    snapshot = proof.snapshot_from_checkpoint(marks, turn)
    if not snapshot:
        return Result.fail(
            "turn %s changed no files, so there is nothing to prove."
            % (turn if turn is not None else recorded[0]))

    resolved = [ctx.resolve(p) for p in (test_files or [])]
    missing = [ctx.rel(p) for p in resolved if not os.path.isfile(p)]
    if missing:
        return Result.fail("these test files do not exist: %s"
                           % ", ".join(missing))

    command = (command or "").strip() or proof.guess_command(ctx.root, resolved)

    preview = ui.c("  prove the fix by running:\n    %s\n"
                   "  once against the current code and once against the code "
                   "as it was before this turn" % command, "byellow")
    if not ctx.permit("shell", command, preview):
        return Result.fail("user declined to run the proof")

    spinner = ui.Spinner("running the test on the new code, then on the old")
    spinner.start()
    try:
        outcome = proof.differential(
            ctx.root, snapshot, command, resolved, ctx.cfg)
    finally:
        spinner.stop()

    changed = ", ".join(sorted({ctx.rel(p) for p in snapshot})[:8])
    body = "%s\n\n  files changed this turn: %s" % (outcome.render(), changed)

    colour = {"PROVEN": "bgreen", "VACUOUS": "byellow",
              "REGRESSION": "bred", "NOT FIXED": "bred"}.get(
                  outcome.verdict, "byellow")
    return Result(
        body,
        display=ui.c("  %s" % outcome.verdict, colour),
        error=not outcome.proven,
        meta={"verdict": outcome.verdict,
              "before": outcome.before_code, "after": outcome.after_code},
    )
