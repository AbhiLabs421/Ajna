"""The `job` tool: manage what `shell(background=true)` started."""

import time

from . import Result, register
from .. import procs, ui


@register(
    "job",
    """
    Inspect or control a background job started with shell(background=true).

    actions:
      list   every job this session started, running or finished
      logs   what a job has printed so far
      wait   block until some text appears in a job's output
      stop   kill a job and everything it started

    A dev server started in the background stays up until you stop it or the
    session ends. Read its log after making a request to see what it did.
    """,
    {
        "action": {"type": "string", "enum": ["list", "logs", "wait", "stop"],
                   "description": "What to do (default: list)."},
        "id": {"type": "string", "description": "Job id, e.g. \"job1\"."},
        "lines": {"type": "integer",
                  "description": "For logs: how many trailing lines (default 60)."},
        "text": {"type": "string",
                 "description": "For wait: the text to wait for."},
        "timeout": {"type": "integer",
                    "description": "For wait: seconds to wait (default 30)."},
    },
    concurrent=False,
    summary=lambda a: "job %s %s" % (a.get("action", "list"), a.get("id", "")),
)
def job(ctx, action="list", id=None, lines=60, text=None, timeout=30):
    action = (action or "list").strip().lower()

    if action == "list":
        return _list()

    if not id:
        return Result.fail("action %r needs an id — call job(action=\"list\") "
                           "to see them" % action)
    target = procs.get(id)
    if target is None:
        known = ", ".join(j.id for j in procs.listing()) or "none"
        return Result.fail("no job %r. Known jobs: %s" % (id, known))

    if action == "logs":
        return _logs(target, lines)
    if action == "wait":
        return _wait(target, text, timeout)
    if action == "stop":
        return _stop(target)
    return Result.fail("unknown action %r" % action)


def _list():
    running = procs.listing()
    if not running:
        return Result(
            "No background jobs. Start one with "
            "shell(command=\"npm run dev\", background=true, wait_for=\"ready\").",
            display=ui.c("  no jobs", "grey"))

    rows = []
    for item in running:
        state = ("running %.0fs" % item.uptime() if item.running
                 else "exited %s" % item.code)
        rows.append("%-6s %-22s %s" % (item.id, state, item.command[:70]))
    live = sum(1 for j in running if j.running)
    return Result("\n".join(rows),
                  display=ui.c("  %d job%s, %d running"
                               % (len(running), "" if len(running) == 1 else "s",
                                  live), "grey"))


def _logs(target, lines):
    lines = max(1, min(int(lines or 60), 2000))
    text = target.read_log()
    tail = "\n".join(text.splitlines()[-lines:])
    state = ("still running after %.0fs" % target.uptime() if target.running
             else "exited with code %s" % target.code)
    return Result(
        "%s (%s), last %d lines:\n\n%s"
        % (target.id, state, lines, tail or "(nothing yet)"),
        display=ui.c("  %d lines from %s" % (len(tail.splitlines()), target.id),
                     "grey"))


def _wait(target, text, timeout):
    if not text:
        return Result.fail("wait needs the text to look for")
    timeout = max(1, min(int(timeout or 30), 300))
    started = time.time()
    outcome = target.wait_for(text, timeout)
    took = time.time() - started

    if outcome == "ready":
        return Result("%r appeared in %s after %.1fs." % (text, target.id, took),
                      display=ui.c("  ready in %.1fs" % took, "bgreen"))
    if outcome == "exited":
        return Result.fail(
            "%s exited with code %s before printing %r.\n\n%s"
            % (target.id, target.code, text, target.read_log(4000).strip()))
    return Result.fail(
        "%r did not appear in %s within %ds. It is still running; its output "
        "so far:\n\n%s" % (text, target.id, timeout, target.read_log(4000).strip()))


def _stop(target):
    if not target.running:
        return Result("%s had already exited with code %s."
                      % (target.id, target.code),
                      display=ui.c("  already stopped", "grey"))
    uptime = target.uptime()
    target.stop()
    return Result(
        "Stopped %s and everything it started, after %.0fs."
        % (target.id, uptime),
        display=ui.c("  stopped %s" % target.id, "grey"))
