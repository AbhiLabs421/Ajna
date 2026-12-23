"""Tool registry.

A tool is a plain function plus a JSON schema. Registration order here is the
order the model sees, which matters: the cheap read-only tools come first so
the model reaches for them before the expensive ones.
"""

import os

REGISTRY = {}
ORDER = []

# Directories never worth walking into. Lives here rather than in files.py so
# that importing it does not drag a tool module in as a side effect.
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "env",
    "dist", "build", ".next", ".nuxt", "target", ".idea", ".vscode",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "site-packages",
    ".tox", "coverage", ".gradle", "vendor", ".terraform",
}


LONG_PATH_THRESHOLD = 230


def long_safe(path, force=False):
    """A form of `path` the Windows API will actually accept.

    Windows refuses paths over 260 characters unless they carry the
    extended-length prefix, and `os.scandir` does not add it. The failure is
    silent: the walk simply does not descend, so `grep` reports no match in a
    directory whose files it never opened. Deep trees are not exotic —
    node_modules and generated Java packages get there routinely — and an
    agent told "no matches" concludes the code does not exist.

    `force` matters for a walk. The root of a walk is usually short, so the
    length test says no prefix is needed — and then the descent crosses the
    limit somewhere in the middle, where there is no longer anywhere to add
    one. `os.walk` has to start with the prefix or it never gets there.
    """
    if os.name != "nt" or not path:
        return path
    if path.startswith("\\\\?\\"):
        return path
    if not force and len(path) < LONG_PATH_THRESHOLD:
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def exists(path):
    return os.path.exists(long_safe(path))


def isdir(path):
    return os.path.isdir(long_safe(path))


def isfile(path):
    return os.path.isfile(long_safe(path))


def size(path):
    return os.path.getsize(long_safe(path))


def mtime(path):
    return os.path.getmtime(long_safe(path))


def open_file(path, mode="rb", **kwargs):
    """Open a file whatever its path length.

    These five wrappers exist because the first fix for long paths patched
    `_read_text` and the walk, and missed the `os.path.exists` two lines
    above — so `read` still reported that a file it could see did not exist.
    Scattered raw calls are how that happens twice; the next one to be added
    should use these.
    """
    return open(long_safe(path), mode, **kwargs)


def short_form(path):
    """Strip the prefix again, so what the user sees is an ordinary path."""
    if os.name == "nt" and path:
        if path.startswith("\\\\?\\UNC\\"):
            return "\\\\" + path[8:]
        if path.startswith("\\\\?\\"):
            return path[4:]
    return path


class OutsideWorkspace(Exception):
    """A path led out of the workspace a confined context is allowed to see."""


class Result:
    """What a tool hands back.

    `content` goes to the model. `display` is what the human sees; when it is
    None the caller prints a one-line summary instead of the full payload, so
    a 2000-line file read does not flood the terminal.
    """

    __slots__ = ("content", "display", "error", "meta")

    def __init__(self, content, display=None, error=False, meta=None):
        self.content = content if isinstance(content, str) else str(content)
        self.display = display
        self.error = error
        self.meta = meta or {}

    @classmethod
    def fail(cls, message):
        return cls("Error: " + message, error=True)


class Tool:
    __slots__ = ("name", "description", "parameters", "fn",
                 "concurrent", "mutating", "summary")

    def __init__(self, name, description, parameters, fn,
                 concurrent=True, mutating=False, summary=None):
        self.name = name
        self.description = description
        self.parameters = parameters
        self.fn = fn
        self.concurrent = concurrent    # safe to run alongside other tools
        self.mutating = mutating        # changes disk or runs commands
        self.summary = summary          # (args) -> short human label

    def schema(self):
        return {"name": self.name, "description": self.description,
                "parameters": self.parameters}

    def label(self, args):
        if self.summary:
            try:
                return self.summary(args)
            except Exception:
                pass
        return self.name


def register(name, description, properties, required=(),
             concurrent=True, mutating=False, summary=None):
    """Decorator that adds a function to the registry."""

    def deco(fn):
        params = {"type": "object", "properties": properties,
                  "required": list(required)}
        tool = Tool(name, description.strip(), params, fn,
                    concurrent=concurrent, mutating=mutating, summary=summary)
        REGISTRY[name] = tool
        ORDER.append(name)
        return fn

    return deco


class Context:
    """Ambient state tools need: where we are, and what has been seen."""

    def __init__(self, root, cfg, permit=None, checkpoint=None, depth=0,
                 confine=False):
        self.root = os.path.abspath(root)
        # Refuse paths outside the workspace. Off by default: on your own
        # machine, being told you may not read a file two directories up is
        # obstruction, not safety. It exists for `/serve`, where the person
        # steering the agent is not the person who owns the disk.
        self.confine = confine
        self.cfg = cfg
        self.permit = permit or (lambda *a, **k: True)
        self.read_files = {}     # abs path -> mtime at time of read
        self.todos = []
        self.checkpoint = checkpoint    # records file state before mutations
        self.depth = depth              # 0 for the top-level agent
        self.spawn = None               # set by the agent that owns this context
        self.removed_names = set()      # definitions deleted by edits this turn

    def child(self):
        """A context for a sub-agent: same workspace, its own read tracking."""
        sub = Context(self.root, self.cfg, permit=self.permit,
                      checkpoint=self.checkpoint, depth=self.depth + 1,
                      confine=self.confine)
        sub.spawn = self.spawn
        return sub

    def resolve(self, path):
        """Make a tool-supplied path absolute, relative to the workspace root.

        With `confine` set, a path that lands outside the root raises. The
        check has to happen after normalisation, because the interesting way
        out is not an absolute path -- it is `../../..`, which only looks
        like an escape once it has been resolved.
        """
        if not path:
            return self.root
        path = os.path.expanduser(path)
        if not os.path.isabs(path):
            path = os.path.join(self.root, path)
        resolved = os.path.normpath(path)
        if self.confine and not self.inside(resolved):
            raise OutsideWorkspace(
                "%s is outside this workspace. Only files under %s can be "
                "reached from here." % (resolved, self.root))
        return resolved

    def rel(self, path):
        try:
            rel = os.path.relpath(path, self.root)
            return rel if not rel.startswith("..") else path
        except ValueError:
            return path

    def inside(self, path):
        try:
            return os.path.commonpath([os.path.abspath(path), self.root]) == self.root
        except ValueError:
            return False


_loaded = False


def load():
    """Import the tool modules. Called once, lazily, from the agent.

    The guard is an explicit flag rather than `if REGISTRY`: importing a single
    tool module elsewhere (prompt.py wants SKIP_DIRS) would otherwise make the
    registry look populated and silently skip the rest.
    """
    global _loaded
    if _loaded:
        return REGISTRY
    from . import (files, search, shell, misc, agents, web, localdocs, jobs,
               notebooks, office, audit, prove, imagegen, imagegen_ops, net)  # noqa: F401
    _loaded = True
    return REGISTRY


def schemas():
    load()
    return [REGISTRY[n].schema() for n in ORDER]


def get(name):
    load()
    return REGISTRY.get(name)
