"""The everyday tools: git, files, check, secrets, calc, convert, sqlite,
archive, sysinfo. Each replaces a shell command, so each is tested for the
thing the shell would have got wrong: an option smuggled into git, a delete
that cannot be undone, a zip entry that escapes its folder, a SELECT that
writes, an expression that runs code."""

import base64
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, tools                       # noqa: E402
from ajna.tools import fileops, staticcheck, utility  # noqa: E402

tools.load()


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.asked = []
        self.ctx = tools.Context(self.root, config.load(),
                                 permit=lambda *a, **k: self.asked.append(a) or True)

    def put(self, rel, text, mode="w"):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path) or self.root, exist_ok=True)
        with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as fh:
            fh.write(text)
        return path

    def call(self, name, **args):
        return tools.REGISTRY[name].fn(self.ctx, **args)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class GitTest(Base):
    def setUp(self):
        super().setUp()

        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                           cwd=self.root, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        git("init", "-q")
        self.put("a.py", "x = 1\n")
        git("add", "a.py")
        git("commit", "-q", "-m", "first")
        self.put("a.py", "x = 2\n")
        self.put("new.txt", "n")

    def test_status(self):
        out = self.call("git").content
        self.assertIn("M a.py", out)
        self.assertIn("new.txt", out)

    def test_diff_log_show_blame(self):
        self.assertIn("+x = 2", self.call("git", action="diff").content)
        self.assertIn("first", self.call("git", action="log").content)
        self.assertEqual(self.call("git", action="show", ref="HEAD", path="a.py").content, "x = 1\n")
        self.assertIn("x = 1", self.call("git", action="blame", path="a.py", ref="HEAD").content)
        self.assertIn("Not Committed", self.call("git", action="blame", path="a.py").content)
        self.assertIn("No staged", self.call("git", action="diff", staged=True).content)

    def test_options_cannot_be_smuggled_in(self):
        for ref in ("--output=/tmp/x", "-p", "a b", "x;rm -rf /"):
            self.assertTrue(self.call("git", action="diff", ref=ref).error, ref)
        self.assertEqual(self.asked, [], "reading git never asks permission")

    def test_not_a_repository(self):
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        ctx = tools.Context(other, config.load())
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": os.path.dirname(other)}):
            result = tools.REGISTRY["git"].fn(ctx)
        self.assertTrue(result.error)
        self.assertIn("not inside a git repository", result.content)


class FilesTest(Base):
    def setUp(self):
        super().setUp()
        self.trash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.trash, True)
        patcher = mock.patch.object(fileops, "TRASH", self.trash)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_move_copy_mkdir(self):
        self.put("a.txt", "A")
        self.assertFalse(self.call("files", action="mkdir", path="d/e").error)
        self.assertFalse(self.call("files", action="copy", path="a.txt", dest="d/e").error)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "d", "e", "a.txt")))
        self.assertFalse(self.call("files", action="move", path="a.txt", dest="b.txt").error)
        self.assertFalse(os.path.exists(os.path.join(self.root, "a.txt")))
        result = self.call("files", action="copy", path="b.txt", dest="d/e/a.txt")
        self.assertIn("already exists", result.content)

    def test_delete_goes_to_the_trash_and_comes_back(self):
        self.put("dir/x.txt", "keep me")
        self.assertFalse(self.call("files", action="delete", path="dir").error)
        self.assertFalse(os.path.exists(os.path.join(self.root, "dir")))
        self.assertTrue(os.listdir(self.trash))
        self.assertIn("Restored", self.call("files", action="restore").content)
        with open(os.path.join(self.root, "dir", "x.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "keep me")

    def test_overwrite_keeps_what_it_replaced(self):
        self.put("a.txt", "new")
        self.put("b.txt", "old")
        self.assertFalse(self.call("files", action="move", path="a.txt", dest="b.txt",
                                   overwrite=True).error)
        self.assertEqual(len(fileops.trashed()), 1, "the replaced file went to the trash")

    def test_refusals(self):
        self.put(".git/config", "x")
        self.assertTrue(self.call("files", action="delete", path=".git").error)
        self.assertTrue(self.call("files", action="delete", path="..").error)
        self.assertTrue(self.call("files", action="delete", path=".").error)
        self.put("d/f.txt", "x")
        self.assertTrue(self.call("files", action="move", path="d", dest="d/inner").error)

    def test_declined_changes_nothing(self):
        self.put("a.txt", "A")
        self.ctx.permit = lambda *a, **k: False
        self.assertTrue(self.call("files", action="delete", path="a.txt").error)
        self.assertTrue(os.path.exists(os.path.join(self.root, "a.txt")))


class CheckTest(Base):
    def test_syntax_conflicts_imports_debuggers(self):
        self.put("bad.py", "def f(:\n  pass\n")
        self.put("data.json", '{"a": 1,}')
        self.put("merge.txt", "a\n<<<<<<< HEAD\nb\n=======\nc\n>>>>>>> branch\n")
        self.put("app.py", "import json\nimport surely_not_installed_pkg\nimport helper\n"
                           "try:\n    import also_missing\nexcept ImportError:\n    pass\n"
                           "breakpoint()\n")
        self.put("helper.py", "X = 1\n")
        self.put("web/package.json", json.dumps({"dependencies": {"react": "1"}}))
        self.put("web/app.js", "import React from 'react';\nimport x from './local';\n"
                               "const fs = require('fs');\nimport _ from 'lodash/fp';\n")
        out = self.call("check").content
        self.assertIn("bad.py:1", out)
        self.assertIn("data.json", out)
        self.assertIn("merge.txt:2  unresolved merge conflict", out)
        self.assertIn("surely_not_installed_pkg", out)
        self.assertNotIn("also_missing", out, "guarded imports are optional")
        self.assertNotIn("import helper", out, "a local module is not missing")
        self.assertNotIn("import json", out)
        self.assertIn("breakpoint", out)
        self.assertIn("'lodash'", out)
        self.assertNotIn("'react'", out)
        self.assertNotIn("'fs'", out)

    def test_clean(self):
        self.put("ok.py", "import os\nprint(os.sep)\n")
        self.assertIn("no problems", self.call("check").content)


class SecretsTest(Base):
    def test_finds_and_masks(self):
        groq = "gsk_" + "A1b2C3d4" * 6
        self.put("cfg.py", 'GROQ = "%s"\nDB = "postgres://admin:S3cr3tPassw0rd@db.local/app"\n'
                           'API_KEY = os.environ["API_KEY"]\npassword = "changeme"\n'
                           'token = "q8Zr2LmX9vT4kP1sW7nB"\n' % groq)
        self.put("id_rsa", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n")
        out = self.call("secrets").content
        self.assertIn("Groq key", out)
        self.assertNotIn(groq, out, "the value itself must not be repeated")
        self.assertIn("Password in a URL", out)
        self.assertIn("Hardcoded token", out)
        self.assertNotIn("changeme", out)
        self.assertNotIn("cfg.py:3", out, "a value read from the environment is fine")

    def test_entropy_and_mask(self):
        self.assertLess(staticcheck.entropy("aaaaaaaaaa"), 1)
        self.assertGreater(staticcheck.entropy("q8Zr2LmX9vT4kP1s"), 3.5)
        self.assertEqual(staticcheck.mask("abcdefghijkl"), "abcd…kl (12 chars)")


class CalcTest(Base):
    def test_math(self):
        self.assertIn("= 360", self.call("calc", expression="15% of 2400").content)
        self.assertIn("1,416", self.call("calc", expression="1,200 * 1.18").content)
        self.assertIn("(1024)", self.call("calc", expression="2^10").content)
        self.assertEqual(utility.evaluate("avg(2, 4, 9)"), 5)
        self.assertAlmostEqual(utility.evaluate("log(1000, 10)"), 3)

    def test_nothing_but_math_runs(self):
        for evil in ("__import__('os').system('x')", "open('f')", "(1).__class__",
                     "[x for x in range(9)]", "lambda: 1", "9**9**9**9", "factorial(10**6)"):
            self.assertTrue(self.call("calc", expression=evil).error, evil)

    def test_dates(self):
        import datetime
        now = datetime.datetime(2026, 1, 31, 10, 0)
        self.assertIn("2026-02-28", utility.date_expr("2026-01-31 + 1 month", now))
        self.assertIn("96 days", utility.date_expr("2026-03-31 - 2025-12-25", now))
        self.assertIn("2026-03-17", utility.date_expr("today + 45d", now))
        self.assertIn("2026-01-17", utility.date_expr("today - 2w", now))
        self.assertTrue(self.call("calc", date="soon").error)


class ConvertTest(Base):
    def test_round_trips_and_hash(self):
        b64 = self.call("convert", action="base64-encode", text="héllo").content
        self.assertEqual(self.call("convert", action="base64-decode", text=b64).content, "héllo")
        self.assertEqual(self.call("convert", action="url-decode",
                                   text=self.call("convert", action="url-encode", text="a b&c").content
                                   ).content, "a b&c")
        path = self.put("f.bin", b"\x00\x01data", "wb")
        self.assertIn(hashlib.sha256(b"\x00\x01data").hexdigest(),
                      self.call("convert", action="hash", path="f.bin").content)
        self.assertTrue(os.path.isfile(path))

    def test_json(self):
        doc = '{"users": [{"email": "a@x", "tags": ["t"]}, {"email": "b@x"}]}'
        self.assertEqual(json.loads(self.call("convert", action="json-query", text=doc,
                                              query="users[*].email").content), ["a@x", "b@x"])
        self.assertEqual(json.loads(self.call("convert", action="json-query", text=doc,
                                              query="users[0].tags[0]").content), "t")
        csv_text = self.call("convert", action="json-to-csv", text='[{"a":1,"b":2},{"a":3}]').content
        self.assertEqual(csv_text, "a,b\n1,2\n3,\n")
        back = json.loads(self.call("convert", action="csv-to-json", text=csv_text).content)
        self.assertEqual(back[0], {"a": "1", "b": "2"})
        self.assertTrue(self.call("convert", action="json-format", text="{bad").error)

    def test_uuid_jwt_timestamp(self):
        ids = self.call("convert", action="uuid", count=3).content.split()
        self.assertEqual(len(set(ids)), 3)

        def seg(obj):
            return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()
        token = "%s.%s.sig" % (seg({"alg": "HS256"}), seg({"sub": "42", "exp": 1}))
        self.assertIn("42", self.call("convert", action="jwt", text=token).content)
        self.assertIn("2025-12-06", self.call("convert", action="timestamp", text="1765000000").content)


class SqliteTest(Base):
    def setUp(self):
        super().setUp()
        db = os.path.join(self.root, "app.db")
        c = sqlite3.connect(db)
        c.execute("create table users(id integer primary key, name text)")
        c.executemany("insert into users(name) values(?)", [("a",), ("b",), ("c",)])
        c.commit()
        c.close()

    def test_read_only_is_enforced_by_sqlite(self):
        self.assertIn("users (3 rows)", self.call("sqlite", path="app.db").content)
        self.assertIn("| 2 | b |", self.call("sqlite", path="app.db",
                                             sql="select * from users order by id").content)
        for sql in ("delete from users", "drop table users",
                    "with x as (select 1) update users set name='z'", "PRAGMA query_only=OFF; delete from users"):
            result = self.call("sqlite", path="app.db", sql=sql)
            self.assertTrue(result.error, sql)
        self.assertIn("users (3 rows)", self.call("sqlite", path="app.db").content)
        self.assertEqual(self.asked, [])

    def test_execute_asks_and_changes(self):
        result = self.call("sqlite", path="app.db", action="execute",
                           sql="insert into users(name) values('d')")
        self.assertIn("1 rows changed", result.content)
        self.assertEqual(self.asked[0][0], "write")

    def test_runaway_query_is_stopped(self):
        with mock.patch("ajna.tools.datatools.QUERY_SECONDS", 0.2):
            result = self.call("sqlite", path="app.db", sql=(
                "with recursive r(n) as (select 1 union all select n+1 from r) "
                "select count(*) from r"))
        self.assertTrue(result.error)
        self.assertIn("stopped", result.content)

    def test_not_a_database(self):
        self.put("x.db", "hello")
        self.assertTrue(self.call("sqlite", path="x.db").error)


class ArchiveTest(Base):
    def test_zip_slip_and_links_are_refused(self):
        z = os.path.join(self.root, "evil.zip")
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("good/a.txt", "a")
            zf.writestr("../../escape.txt", "x")
            zf.writestr("C:/abs.txt", "x")
            link = zipfile.ZipInfo("link")
            link.external_attr = (0o120777 << 16)
            zf.writestr(link, "/etc/passwd")
        self.assertIn("would be refused", self.call("archive", path="evil.zip").content)
        result = self.call("archive", path="evil.zip", action="extract")
        self.assertIn("Extracted 1 files", result.content)
        self.assertIn("Refused 3", result.content)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.root), "escape.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "evil", "link")))

    def test_tar_and_overwrite_guard(self):
        t = os.path.join(self.root, "x.tar.gz")
        with tarfile.open(t, "w:gz") as tf:
            data = b"hello"
            info = tarfile.TarInfo("pkg/readme.txt")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
            sym = tarfile.TarInfo("pkg/evil")
            sym.type = tarfile.SYMTYPE
            sym.linkname = "/etc/passwd"
            tf.addfile(sym)
        self.assertIn("Extracted 1 files", self.call("archive", path="x.tar.gz", action="extract").content)
        self.assertIn("already exist", self.call("archive", path="x.tar.gz", action="extract").content)
        self.assertFalse(self.call("archive", path="x.tar.gz", action="extract", overwrite=True).error)

    def test_bomb_guard(self):
        z = os.path.join(self.root, "bomb.zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("zeros", b"\x00" * (101 * 1024 * 1024))
        self.assertIn("zip bomb", self.call("archive", path="bomb.zip", action="extract").content)

    def test_create_leaves_out_junk(self):
        self.put("src/a.py", "x")
        self.put("node_modules/big/index.js", "x")
        self.put(".git/HEAD", "x")
        self.assertFalse(self.call("archive", path="out.zip", action="create").error)
        with zipfile.ZipFile(os.path.join(self.root, "out.zip")) as zf:
            self.assertEqual(zf.namelist(), ["src/a.py"])


class SysinfoTest(Base):
    def test_basics(self):
        out = self.call("sysinfo", tools=["python", "definitely-not-a-tool-xyz"]).content
        self.assertIn("Python:", out)
        self.assertIn("Disk", out)
        self.assertIn("Not found: definitely-not-a-tool-xyz", out)
        self.assertIn("python", out)


class AliasTest(unittest.TestCase):
    def test_every_alias_names_a_real_tool(self):
        from ajna import repair
        for wrong, right in repair.TOOL_ALIASES.items():
            self.assertIn(right, tools.REGISTRY, wrong)
        for wrong, right in (("git_status", "git"), ("move_file", "files"),
                             ("delete_file", "files"), ("calculator", "calc"),
                             ("unzip", "archive"), ("base64", "convert")):
            self.assertEqual(repair.TOOL_ALIASES.get(wrong), right, wrong)


if __name__ == "__main__":
    unittest.main()


class LeanToolsTest(unittest.TestCase):
    """Only core schemas go with each request; others join when needed."""

    def agent(self, **cfg_over):
        from ajna.agent import Agent
        cfg = config.load()
        cfg.update(cfg_over)
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        return Agent(cfg, tools.Context(root, cfg))

    def names(self, agent):
        return {s["name"] for s in agent._schemas()}

    def test_core_only_by_default_and_far_smaller(self):
        lean = self.agent()
        self.assertEqual(self.names(lean), set(tools.CORE))
        full = self.agent(tool_set="all")
        self.assertEqual(self.names(full), set(tools.REGISTRY))
        self.assertLess(len(json.dumps(lean._schemas())), len(json.dumps(full._schemas())) * 0.5)

    def test_the_request_wording_brings_tools(self):
        self.assertEqual(tools.triggered("total of column C in sales.xlsx"), {"sheet"})
        self.assertIn("doc", tools.triggered("summarise report.pdf"))
        self.assertIn("secrets", tools.triggered("did I leak an API key?"))
        self.assertEqual(tools.triggered("rename the function foo to bar"), {"rename"})
        self.assertEqual(tools.triggered("fix the typo in the docstring"), set())

    def test_using_a_tool_keeps_it(self):
        from ajna.provider import ToolCall
        agent = self.agent()
        call = ToolCall("c1", "unzip", '{"path": "a.zip"}')
        agent._repair(call)
        self.assertEqual(call.name, "archive")
        self.assertIn("archive", self.names(agent))

    def test_the_prompt_lists_the_rest(self):
        from ajna import prompt
        text = prompt.build(tempfile.gettempdir(), config.load())
        self.assertIn("## More tools", text)
        for name in set(tools.REGISTRY) - set(tools.CORE):
            self.assertIn("`%s`" % name, text)
        cfg = config.load()
        cfg["tool_set"] = "all"
        self.assertNotIn("## More tools", prompt.build(tempfile.gettempdir(), cfg))
