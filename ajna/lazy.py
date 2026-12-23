"""Import a module the first time it is used, not when its importer loads.

Every tool module is imported at startup so its schema is registered, and
most of them need a heavy part of the standard library -- sqlite3, tarfile,
urllib.request (which drags in http.client and the email package),
xml.etree. Imported at the top, all of it was paid for by every session,
including the ones that only ever read and edit files: about 100 modules,
~7 MB and a few hundred milliseconds.

    sqlite3 = lazy.module("sqlite3")

reads exactly like the import it replaces, and costs nothing until the first
attribute access. Rules that keep it honest:

  - never use a lazy module at import time (in a default argument, a class
    base, a module-level constant): that just imports it early again, and
    tests/test_lazy.py checks the tool modules stay unloaded;
  - `except mod.Error:` is fine -- the attribute is read only when an
    exception is actually being matched.
"""

import importlib
import sys


class _LazyModule:
    __slots__ = ("_name", "_module")

    def __init__(self, name):
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_module", None)

    def _load(self):
        module = object.__getattribute__(self, "_module")
        if module is None:
            module = importlib.import_module(object.__getattribute__(self, "_name"))
            object.__setattr__(self, "_module", module)
        return module

    def __getattr__(self, attr):
        return getattr(self._load(), attr)

    def __setattr__(self, attr, value):
        # mock.patch("pkg.lazy_name.attr") must patch the real module.
        setattr(self._load(), attr, value)

    def __delattr__(self, attr):
        delattr(self._load(), attr)

    def __dir__(self):
        return dir(self._load())

    def __repr__(self):
        loaded = object.__getattribute__(self, "_module") is not None
        return "<lazy module %r%s>" % (object.__getattribute__(self, "_name"),
                                       "" if loaded else " (not loaded)")


def module(name):
    """A stand-in for `import name`; already-imported modules come back as is."""
    if name in sys.modules:
        return sys.modules[name]
    return _LazyModule(name)
