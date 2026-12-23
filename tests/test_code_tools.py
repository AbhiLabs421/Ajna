"""outline, patch, rename and impact.

Most cases here are ways these tools were once wrong: a method renamed along
with a function that shared its name, a second section for the same file
undoing the first, a move that silently replaced a file, a delete outside the
workspace. Each edits code nobody will re-read, so each is held to "right, or
refuses", never "mostly right".
"""

import ast
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, tools              # noqa: E402
from ajna.tools import fileops, files       # noqa: E402

tools.load()


class Base(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.trash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(shutil.rmtree, self.trash, True)
        patcher = mock.patch.object(fileops, "TRASH", self.trash)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ctx = tools.Context(self.root, config.load(), permit=lambda *a, **k: True)

    def put(self, **named):
        for name, text in named.items():
            self.write(name.replace("__", "/") + ".py", text)

    def write(self, name, text):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)

    def get(self, name):
        with open(os.path.join(self.root, name), encoding="utf-8", newline="") as fh:
            return fh.read()

    def call(self, tool, **args):
        return tools.REGISTRY[tool].fn(self.ctx, **args)


class OutlineTest(Base):
    def test_ranges_methods_and_short_decorators(self):
        self.put(m="LIMIT = 3\n\n@deco(%r)\ndef f(a, b=1):\n    return a\n\n\n"
                   "class C(Base):\n    def go(self):\n        pass\n" % ("x" * 90))
        out = self.call("outline", path="m.py").content
        self.assertIn("LIMIT = ...", out)
        self.assertRegex(out, r"L4-5 +def f\(a, b=1\)   @deco\(\.\.\.\)")
        self.assertRegex(out, r"L8-10 +class C\(Base\)")
        self.assertRegex(out, r"L9-10 +def go\(self\)")

    def test_other_languages_folders_and_broken_files(self):
        self.write("a.js", "function hello(name) {\n}\n")
        self.put(bad="def f(:\n")
        out = self.call("outline", path=".").content
        self.assertIn("hello", out)
        self.assertIn("does not parse", out)

    def test_it_does_not_unlock_overwriting(self):
        # `write` refuses to replace a file nobody has read; seeing its
        # outline is not having read it.
        self.put(m="def f():\n    return 'important'\n")
        self.call("outline", path="m.py")
        self.assertTrue(files.write(self.ctx, "m.py", "x = 1\n").error)
        self.assertIn("important", self.get("m.py"))


class PatchTest(Base):
    def test_unified_add_delete_and_crlf(self):
        self.write("a.txt", "one\r\ntwo\r\nthree\r\n")
        self.write("gone.txt", "bye\n")
        result = self.call("patch", patch=(
            "--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"
            "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+hi\n"
            "--- a/gone.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-bye\n"))
        self.assertFalse(result.error, result.content)
        self.assertEqual(self.get("a.txt"), "one\r\nTWO\r\nthree\r\n", "line endings are kept")
        self.assertEqual(self.get("new.txt").strip(), "hi")
        self.assertFalse(os.path.exists(os.path.join(self.root, "gone.txt")))
        self.assertEqual(len(fileops.trashed()), 1, "deleted means trashed")

    def test_begin_patch_with_an_anchor_and_a_move(self):
        self.put(m="def a():\n    return 1\n\n\ndef b():\n    return 1\n")
        result = self.call("patch", patch=(
            "*** Begin Patch\n*** Update File: m.py\n*** Move to: n.py\n"
            "@@ def b():\n-    return 1\n+    return 2\n*** End Patch"))
        self.assertFalse(result.error, result.content)
        self.assertEqual(self.get("n.py"), "def a():\n    return 1\n\n\ndef b():\n    return 2\n")
        self.assertFalse(os.path.exists(os.path.join(self.root, "m.py")))

    def test_two_sections_for_one_file_both_land(self):
        self.write("a.txt", "".join("%d\n" % i for i in range(1, 9)))
        self.call("patch", patch="--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-1\n+one\n"
                                 "--- a/a.txt\n+++ b/a.txt\n@@ -8 +8 @@\n-8\n+eight\n")
        self.assertEqual(self.get("a.txt").split(), ["one", "2", "3", "4", "5", "6", "7", "eight"])

    def test_one_bad_hunk_changes_nothing(self):
        self.write("a.txt", "a\n")
        self.write("b.txt", "b\n")
        result = self.call("patch", patch="--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+A\n"
                                          "--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-nope\n+B\n")
        self.assertTrue(result.error)
        self.assertEqual((self.get("a.txt"), self.get("b.txt")), ("a\n", "b\n"))

    def test_refusals(self):
        self.write("a.txt", "a\n")
        self.write("b.txt", "precious\n")
        self.write(".git/config", "x\n")
        outside = os.path.join(self.trash, "outside.txt")
        with open(outside, "w") as fh:
            fh.write("keep\n")
        for text in ("*** Delete File: %s\n" % outside,
                     "*** Delete File: .git/config\n",
                     "*** Add File: b.txt\n+x\n",
                     "*** Update File: a.txt\n*** Move to: b.txt\n@@\n-a\n+z\n",
                     "not a patch"):
            self.assertTrue(self.call("patch", patch=text).error, text)
        self.assertTrue(os.path.exists(outside))
        self.assertEqual(self.get("b.txt"), "precious\n")
        self.assertEqual(self.get("a.txt"), "a\n")

    def test_a_failed_write_is_undone(self):
        self.write("a.txt", "a\n")
        self.write("b.txt", "b\n")
        real = files._write_text

        def flaky(path, text, style):
            if text == "B\n":
                raise OSError("disk full")
            real(path, text, style)
        with mock.patch.object(files, "_write_text", flaky):
            result = self.call("patch", patch="--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+A\n"
                                              "--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-b\n+B\n")
        self.assertTrue(result.error)
        self.assertEqual((self.get("a.txt"), self.get("b.txt")), ("a\n", "b\n"))

    def test_code_left_broken_is_an_error(self):
        self.put(m="x = 1\n")
        self.assertIn("BROKEN", self.call(
            "patch", patch="--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n-x = 1\n+x = (\n").content)


class RenameTest(Base):
    def rename(self, old="parse", new="read_it", **kw):
        return self.call("rename", old=old, new=new, **kw)

    def test_every_way_of_importing(self):
        self.put(pkg__util="def parse(x):\n    return x\n")
        self.write("pkg/__init__.py", "from .util import parse\n__all__ = ['parse']\n")
        self.put(app="import pkg.util\nfrom pkg import util as u\nfrom pkg.util import parse as p\n"
                     "from pkg.util import (\n    parse,\n)\nparse(1); pkg.util.parse(2); u.parse(3); p(4)\n",
                 star="from pkg.util import *\nparse(5)\n")
        result = self.rename(path="pkg/util.py")
        self.assertFalse(result.error, result.content)
        self.assertEqual(self.get("pkg/__init__.py"), "from .util import read_it\n__all__ = ['read_it']\n")
        self.assertIn("read_it(1); pkg.util.read_it(2); u.read_it(3); p(4)", self.get("app.py"))
        self.assertIn("import read_it as p", self.get("app.py"))
        self.assertIn("read_it(5)", self.get("star.py"))

    def test_the_same_name_meaning_something_else_is_left_alone(self):
        self.put(m="def parse(x):\n    return x\n\n\n"
                   "class A:\n    def parse(self):\n        return parse(1)\n\n\n"
                   "class B:\n    parse = 3\n    y = parse\n\n\n"
                   "def param(parse):\n    return parse\n\n\n"
                   "def local():\n    parse = 1\n    return parse\n\n\n"
                   "def nested():\n    def parse():\n        pass\n    return parse\n\n\n"
                   "z = [parse for parse in range(3)]\nw = [parse(v) for v in range(3)]\n"
                   "obj.parse = 1\n")
        self.assertFalse(self.rename().error)
        expected = ("def read_it(x):\n    return x\n\n\n"
                    "class A:\n    def parse(self):\n        return read_it(1)\n\n\n"
                    "class B:\n    parse = 3\n    y = parse\n\n\n"
                    "def param(parse):\n    return parse\n\n\n"
                    "def local():\n    parse = 1\n    return parse\n\n\n"
                    "def nested():\n    def parse():\n        pass\n    return parse\n\n\n"
                    "z = [parse for parse in range(3)]\nw = [read_it(v) for v in range(3)]\n"
                    "obj.parse = 1\n")
        self.assertEqual(self.get("m.py"), expected)

    def test_annotations_fstrings_globals_decorators_and_unicode(self):
        self.put(m="class Item:\n    pass\n\n\n@wrap\ndef f(a: Item, *b: Item) -> Item:\n"
                   "    s = 'हिंदी é'; return Item()\n\n\ndef g():\n    global Item\n    Item = 2\n\n\n"
                   "t = f'{Item} and Item {Item!r}'\n")
        self.assertFalse(self.rename("Item", "Thing").error)
        out = self.get("m.py")
        ast.parse(out)
        self.assertIn("def f(a: Thing, *b: Thing) -> Thing:", out)
        self.assertIn("s = 'हिंदी é'; return Thing()", out)
        self.assertIn("global Thing\n    Thing = 2", out)
        self.assertIn("f'{Thing} and Item {Thing!r}'", out)

    def test_a_src_layout(self):
        # Imported as `pkg.core`, stored as `src/pkg/core.py`. Matching only
        # the stored path renamed the definition and none of its uses.
        for name, text in (("src/pkg/__init__.py", ""), ("src/pkg/core.py", "def parse():\n    pass\n"),
                           ("src/pkg/other.py", "from .core import parse\n"),
                           ("tests/test_a.py", "from pkg.core import parse\nimport pkg.core\npkg.core.parse()\n")):
            self.write(name, text)
        self.assertFalse(self.rename().error)
        self.assertEqual(self.get("tests/test_a.py"),
                         "from pkg.core import read_it\nimport pkg.core\npkg.core.read_it()\n")
        self.assertIn("read_it", self.get("src/pkg/other.py"))

    def test_refusals_change_nothing(self):
        self.put(m="def parse(x):\n    return x\n", other="def parse(y):\n    return y\n",
                 app="from m import parse\ndef read_it():\n    return 2\nparse(read_it())\n")
        before = self.get("app.py")
        self.assertIn("several files", self.rename().content)
        self.assertIn("already uses", self.rename(path="m.py").content)
        self.assertTrue(self.rename(new="class", path="m.py").error)
        self.assertTrue(self.rename(old="missing").error)
        self.assertIn("files", self.rename(old="m.py", new="n.py").content)
        self.assertEqual(self.get("app.py"), before)
        self.assertIn("def parse", self.get("m.py"))

    def test_leftovers_and_unparsable_files_are_reported(self):
        self.put(m="def parse(x):\n    return x  # parse it\n", bad="parse(\n")
        out = self.rename().content
        self.assertIn("m.py:2", out)
        self.assertIn("bad.py", out)

    def test_crlf_is_kept(self):
        self.write("m.py", "def parse():\r\n    pass\r\n")
        self.rename()
        self.assertEqual(self.get("m.py"), "def read_it():\r\n    pass\r\n")


class ImpactTest(Base):
    def setUp(self):
        super().setUp()
        self.put(core="X = 1\n", mid="import core\n", lone="Y = 1\n",
                 test_mid="import mid\n", test_other="Z = 1\n")

    def test_only_what_the_change_reaches(self):
        out = self.call("impact", paths=["core.py"]).content
        self.assertIn("test_mid.py", out)
        self.assertNotIn("test_other.py", out)
        self.assertIn("No test imports", self.call("impact", paths=["lone.py"]).content)

    def test_it_never_wrongly_says_no_test_is_affected(self):
        for name, text in (("src/pkg/__init__.py", ""), ("src/pkg/core.py", "X = 1\n"),
                           ("t/test_direct.py", "from pkg.core import X\n"),
                           ("t/core_test.py", "import pkg.core\n"),
                           ("t/test_dyn.py", "import importlib\nimportlib.import_module('pkg.' + 'core')\n"),
                           ("t/test_none.py", "Z = 1\n"),
                           ("t/cfg/conftest.py", "import pkg.core\n"),
                           ("t/cfg/test_fixture.py", "def test(thing):\n    assert thing\n")):
            self.write(name, text)
        out = self.call("impact", paths=["src/pkg/core.py"]).content
        for wanted in ("test_direct.py", "core_test.py", "test_dyn.py", "test_fixture.py"):
            self.assertIn(wanted, out)
        self.assertNotIn("test_none.py", out)
        out = self.call("impact", paths=["t/cfg/conftest.py"]).content
        self.assertIn("test_fixture.py", out)
        self.assertNotIn("test_direct.py", out)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_git_changes_when_the_workspace_is_a_subfolder(self):
        sub = os.path.join(self.root, "svc")
        os.makedirs(sub)
        for name in os.listdir(self.root):
            if name.endswith(".py"):
                shutil.move(os.path.join(self.root, name), sub)
        for args in (["init", "-q"], ["add", "."],
                     ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git"] + args, cwd=self.root, check=True, capture_output=True)
        self.ctx = tools.Context(sub, config.load())
        self.assertIn("No changed Python files", self.call("impact").content)
        self.write("svc/core.py", "X = 2\n")
        out = self.call("impact").content
        self.assertIn("1 of 2 test files can be affected by core.py", out)
        self.assertIn("test_mid.py", out)


if __name__ == "__main__":
    unittest.main()
