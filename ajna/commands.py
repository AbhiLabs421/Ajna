"""Slash commands a project ships with itself.

The built-in commands are the ones every project needs. The ones a particular
team needs — "run our release checklist", "review this against our API rules"
— belong with that team's code, not in this file.

Drop a markdown file in `.ajna/commands/` and it becomes a command:

    .ajna/commands/release.md   ->   /release

The file is a prompt. `$ARGS` is replaced with whatever followed the command,
and `$1`, `$2` with individual words. An optional first line of the form
`description: ...` is what `/help` shows.

Personal commands live in `~/.ajna/commands/` and work everywhere; a project
file of the same name wins, because the project is the more specific answer.
"""

import os
import re

from .config import HOME_DIR

PROJECT_DIR = os.path.join(".ajna", "commands")
USER_DIR = os.path.join(HOME_DIR, "commands")
MAX_BYTES = 100000
NAME = re.compile(r"^[a-z][a-z0-9_-]*$")


class Command:
    __slots__ = ("name", "description", "body", "path", "scope")

    def __init__(self, name, description, body, path, scope):
        self.name = name
        self.description = description
        self.body = body
        self.path = path
        self.scope = scope

    def render(self, argument):
        """Substitute the arguments into the prompt."""
        argument = (argument or "").strip()
        words = argument.split()
        text = self.body.replace("$ARGS", argument)
        for i in range(9, 0, -1):
            text = text.replace("$%d" % i, words[i - 1] if len(words) >= i else "")
        if "$ARGS" not in self.body and argument and "$1" not in self.body:
            # No placeholder, but the user typed something — do not silently
            # throw it away.
            text = "%s\n\n%s" % (text.rstrip(), argument)
        return text.strip()


def _read(path, scope):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
    except OSError:
        return None

    name = os.path.splitext(os.path.basename(path))[0].lower()
    if not NAME.match(name):
        return None

    description = ""
    lines = raw.splitlines()
    if lines and lines[0].lower().startswith("description:"):
        description = lines[0].split(":", 1)[1].strip()
        lines = lines[1:]
    body = "\n".join(lines).strip()
    if not body:
        return None
    return Command(name, description or body.splitlines()[0][:60],
                   body, path, scope)


def discover(root):
    """Every custom command visible from this workspace, project last."""
    found = {}
    for directory, scope in ((USER_DIR, "user"),
                             (os.path.join(root, PROJECT_DIR), "project")):
        if not os.path.isdir(directory):
            continue
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for filename in names:
            if not filename.lower().endswith((".md", ".txt")):
                continue
            command = _read(os.path.join(directory, filename), scope)
            if command is not None:
                found[command.name] = command      # project overwrites user
    return found


TEMPLATE = """\
description: %s

%s
"""


def create(root, name, description, body):
    """Write a new project command. Returns its path."""
    name = name.strip().lower()
    if not NAME.match(name):
        raise ValueError("a command name must be lowercase letters, digits, "
                         "- or _, starting with a letter")
    directory = os.path.join(root, PROJECT_DIR)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, name + ".md")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(TEMPLATE % (description.strip(), body.strip()))
    return path
