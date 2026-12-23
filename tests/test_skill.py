"""The ajna-code-check skill: built from ajna's source, run the way a
marketplace runs it -- each script alone, copied to an empty folder."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import build_skill                                    # noqa: E402
from ajna import testcheck                             # noqa: E402

FAKE_KEY = "gsk_" + "A1b2C3d4" * 6


class SkillTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp()
        cls.zip = build_skill.build(cls.out)
        cls.alone = {}
        with zipfile.ZipFile(cls.zip) as zf:
            cls.names = zf.namelist()
            cls.text = {n: zf.read(n).decode("utf-8") for n in cls.names}
        for name, text in cls.text.items():
            if name.endswith(".py"):
                folder = tempfile.mkdtemp(dir=cls.out)
                path = os.path.join(folder, os.path.basename(name))
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
                cls.alone[os.path.basename(name)[:-3]] = path

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, True)

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        for name, text in {
                "src/pkg/__init__.py": "", "src/pkg/core.py": "def f():\n    return 1\n",
                "src/pkg/bad.py": "def broken(:\n",
                "src/pkg/opt.py": "import sys\nif sys.version_info < (3, 0):\n    import nope_py2\n",
                "src/pkg/need.py": "import surely_not_installed_x\n",
                "conf.py": 'KEY = "%s"\n' % FAKE_KEY, ".env": "A=1\n",
                "tests/test_core.py": "from pkg.core import f\n\ndef test_f():\n    assert f() == 1\n",
                "tests/test_weak.py": "def test_nothing():\n    len('a')\n"}.items():
            path = os.path.join(self.root, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

    def run_script(self, name, *args):
        done = subprocess.run([sys.executable, "-I", self.alone[name], self.root, *args],
                              capture_output=True, timeout=60, cwd=self.out)
        self.assertEqual(done.stderr, b"")
        return done.returncode, done.stdout.decode("utf-8")

    def test_the_package(self):
        self.assertIn("SKILL.md", self.names)
        head = self.text["SKILL.md"].split("---")[1]
        self.assertRegex(head, r"(?m)^name: ajna-code-check$")
        self.assertRegex(head, r"(?m)^description: \S.{80,}$")
        for name in self.names:
            self.assertRegex(name, r"^(SKILL\.md|LICENSE|scripts/\w+\.py)$")
            self.assertLess(len(self.text[name]), 20480, name)
        for script in self.alone:
            self.assertIn("scripts/%s.py" % script, self.text["SKILL.md"])

    def test_it_does_what_the_page_promises_and_no_more(self):
        # "never run the project, change a file, install anything or use the network"
        for name, text in self.text.items():
            if name.endswith(".py"):
                self.assertEqual(re.findall(r"(?m)^\s*(?:import|from) (?:subprocess|socket|urllib|http|"
                                            r"shutil|ctypes|requests)\b", text), [], name)
                self.assertNotRegex(text, r"open\([^)\n]*[\"'][wax]b?\+?[\"']", name)
                self.assertNotRegex(text, r"os\.(remove|unlink|rename|replace|makedirs|rmdir)\(", name)

    def test_check_project(self):
        code, out = self.run_script("check_project", "--json")
        found = {f["file"]: f["message"] for f in json.loads(out)}
        self.assertEqual(code, 1)
        self.assertEqual(set(found), {"src/pkg/bad.py", "src/pkg/need.py"}, found)

    def test_find_secrets_masks(self):
        code, out = self.run_script("find_secrets")
        self.assertEqual(code, 1)
        self.assertIn("conf.py:1  Groq key", out)
        self.assertIn(".env", out)
        self.assertNotIn(FAKE_KEY, out)

    def test_weak_tests_and_affected_tests(self):
        code, out = self.run_script("weak_tests")
        self.assertEqual((code, out.count("\n")), (1, 1), out)
        self.assertIn("test_nothing", out)
        code, out = self.run_script("affected_tests", "src/pkg/core.py")
        self.assertEqual(code, 0)
        self.assertIn("1 of 2", out)
        self.assertIn("tests/test_core.py", out)

    def test_bad_usage(self):
        for args in (["--nope"], [os.path.join(self.root, "missing")]):
            done = subprocess.run([sys.executable, "-I", self.alone["check_project"], *args], capture_output=True)
            self.assertEqual(done.returncode, 2)


class WeakTestPrecision(unittest.TestCase):
    """False alarms seen on numpy, scikit-learn and networkx."""

    def kinds(self, source):
        return [p.kind for p in testcheck.check_source(source, "test_x.py")]

    def test_checks_that_count(self):
        for source in (
                "def helper(x):\n    assert x\ndef outer(x):\n    helper(x)\ndef test_a():\n    outer(1)\n",
                "def test_a():\n    _assert_close(1, 2)\n",
                "def test_a():\n    check_estimator(X)\n",
                "def test_a():\n    try:\n        f()\n        raise AssertionError('no')\n    except TypeError:\n        pass\n",
                "@pytest.fixture\ndef test_data():\n    yield 1\n",
                "@pytest.fixture(scope='x')\ndef test_data():\n    yield 1\n"):
            self.assertEqual(self.kinds(source), [], source)

    def test_still_caught(self):
        self.assertEqual(self.kinds("def helper():\n    pass\ndef test_a():\n    helper()\n"), ["no_assertions"])
        self.assertEqual(self.kinds("def test_a():\n    try:\n        f()\n    except E as e:\n"
                                    "        assert e.code == 1\n"), ["unreachable_assertions"])


if __name__ == "__main__":
    unittest.main()
