"""Commands the project runs automatically, without the model deciding to.

A rule that depends on the model remembering it is not a rule. "Always run the
formatter after editing" works until the turn where it does not, and then the
diff has a formatting change in it that nobody asked for.

Hooks are the harness doing it instead. Configure them per project in
`.ajna/config.json`, or globally in `~/.ajna/config.json`:

    "hooks": {
      "after_edit": ["python -m black {file}"],
      "after_turn": ["python -m pytest -q"]
    }

`{file}` is the file that changed; `{files}` is every file the turn touched.
A hook that fails does not undo anything — it reports, in the tool result, so
the model sees the lint error while it is still thinking about the change.
"""

import json
import os
import subprocess
import time

EVENTS = ("after_edit", "after_turn")
HOOK_TIMEOUT = 120
MAX_HOOK_OUTPUT = 4000
PROJECT_CONFIG = os.path.join(".ajna", "config.json")


def load(root, cfg):
    """Merge global hooks with the project's own. Project entries run after."""
    merged = {event: list((cfg.get("hooks") or {}).get(event) or [])
              for event in EVENTS}

    path = os.path.join(root, PROJECT_CONFIG)
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                local = json.load(fh)
        except (OSError, ValueError):
            local = {}
        for event, commands in (local.get("hooks") or {}).items():
            if event in merged and isinstance(commands, list):
                merged[event].extend(str(c) for c in commands)
    return {event: commands for event, commands in merged.items() if commands}


def run(event, hooks, root, cfg, file=None, files=(), permit=None):
    """Run one event's hooks. Returns a report string, empty when all passed."""
    commands = (hooks or {}).get(event) or []
    if not commands:
        return ""

    from .tools.shell import _run, _shell_command, blocked_reason

    substitutions = {
        "{file}": _quote(file or ""),
        "{files}": " ".join(_quote(f) for f in files),
        "{root}": _quote(root),
    }

    failures = []
    for template in commands:
        command = template
        for token, value in substitutions.items():
            command = command.replace(token, value)
        if not command.strip():
            continue

        reason = blocked_reason(command)
        if reason:
            failures.append("hook %r refused (%s)" % (template, reason))
            continue
        if permit is not None and not permit("hook", command, None):
            failures.append("hook %r declined by the user" % template)
            continue

        argv, _kind = _shell_command(command, cfg.get("shell"))
        if argv is None:
            failures.append("hook %r: no shell available" % template)
            continue

        env = dict(os.environ)
        env["NO_COLOR"] = "1"
        started = time.time()
        try:
            code, raw, timed_out = _run(argv, root, env, HOOK_TIMEOUT)
        except OSError as exc:
            failures.append("hook %r could not start: %s" % (template, exc))
            continue

        if timed_out:
            failures.append("hook %r timed out after %ds" % (template, HOOK_TIMEOUT))
            continue
        if code != 0:
            output = raw.decode("utf-8", "replace").strip()[-MAX_HOOK_OUTPUT:]
            failures.append("hook %r failed (exit %d) in %.1fs:\n%s"
                            % (command, code, time.time() - started, output))

    if not failures:
        return ""
    return ("\n\nThe project's %s hook reported a problem. Fix it before "
            "continuing.\n%s" % (event, "\n".join(failures)))


def _quote(value):
    if not value:
        return '""'
    return '"%s"' % value if (" " in value or "(" in value) else value
