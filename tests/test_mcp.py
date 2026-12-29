"""MCP servers at a URL: every transport, tokens, the menu, and the model using a tool."""

import contextlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ajna import config, mcp, mcpmenu, tools, ui        # noqa: E402

TOOLS = [{"name": "stock", "description": "How many of an item are left.\x1b[31m\nSecond line.",
          "inputSchema": {"$schema": "x", "type": "object", "properties": {"item": {"$ref": "#/$defs/I"}},
                          "required": ["item"], "$defs": {"I": {"type": "string"}}}},
         {"name": "note/add", "description": "Add a note."}]


class Fake(http.server.ThreadingHTTPServer):
    """An MCP server. `style`: json, sse, or old (HTTP+SSE)."""

    daemon_threads = True

    def __init__(self, style="json", token=None, many=0, redirect=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.style, self.token, self.redirect = style, token, redirect
        self.tools = TOOLS + [{"name": "extra_%d" % i, "description": "Extra %d." % i} for i in range(many)]
        self.seen, self.sessions, self.stream = [], set(), None
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return "http://127.0.0.1:%d/mcp" % self.server_address[1]

    def reply(self, message):
        method, params = message.get("method"), message.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "Fake\x1b[2J shop"}, "capabilities": {}}
        elif method == "tools/list":
            half = 1 if not params.get("cursor") else None
            result = {"tools": self.tools[:1], "nextCursor": "more"} if half else {"tools": self.tools[1:]}
        elif method == "tools/call" and params["name"] == "stock":
            result = {"content": [{"type": "text", "text": "7 %s left" % params["arguments"]["item"]}]}
        elif method == "tools/call":
            result = {"isError": True, "content": [{"type": "text", "text": "notes are full"}]}
        else:
            return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "no such thing"}}
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, code, body=b"", **headers):
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.server.style != "old":
            return self.answer(405)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.server.stream = self.wfile
        self.wfile.write(b"event: endpoint\ndata: /messages?s=1\n\n")
        self.wfile.flush()
        time.sleep(20)

    def do_DELETE(self):
        self.server.seen.append(("DELETE", None))
        self.answer(200)

    def do_POST(self):
        fake, message = self.server, json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        fake.seen.append((message.get("method"), dict(self.headers)))
        if fake.redirect:
            return self.answer(307, Location=fake.redirect)
        if fake.token and self.headers.get("Authorization") != "Bearer " + fake.token:
            return self.answer(401, WWW_Authenticate="Bearer")
        if fake.style == "old":
            if self.path == "/mcp":
                return self.answer(405)
            self.answer(202)
            if "id" in message:
                fake.stream.write(b"event: message\ndata: " + json.dumps(fake.reply(message)).encode() + b"\n\n")
                fake.stream.flush()
            return None
        if "id" not in message or "method" not in message:
            return self.answer(202)
        headers = {}
        if message["method"] == "initialize":
            session = "s%d" % len(fake.seen)
            fake.sessions.add(session)
            headers["Mcp_Session_Id"] = session
        elif self.headers.get("Mcp-Session-Id") not in fake.sessions:
            return self.answer(404)
        body = json.dumps(fake.reply(message))
        if fake.style == "sse":
            noise = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"})
            text = ": hello\n\ndata: %s\n\nevent: message\ndata: %s\ndata: %s\n\n" % (noise, body[:1], body[1:])
            return self.answer(200, text.encode(), Content_Type="text/event-stream", **headers)
        return self.answer(200, body.encode(), Content_Type="application/json", **headers)


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")
        for patch in (mock.patch.object(config, "HOME_DIR", self.dir),
                      mock.patch.object(config, "CONFIG_PATH", self.path)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(mcp.shutdown)
        self.cfg = config.Config(config.DEFAULTS)
        self.cfg["mcp_servers"] = {}

    def fake(self, *args, **kw):
        fake = Fake(*args, **kw)
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        return fake

    def saved(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def do(self, *words, answers=(), keyboard=False, token=None):
        out, answers = io.StringIO(), iter(answers)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch("builtins.input", lambda *a: next(answers)), \
                mock.patch.object(ui, "at_keyboard", lambda: keyboard), \
                mock.patch.object(mcpmenu.getpass, "getpass", lambda *a: token):
            code = mcpmenu.run(self.cfg, list(words))
        return code, out.getvalue()


class TransportTest(Case):
    def test_each_kind_of_server(self):
        for style in ("json", "sse", "old"):
            fake = self.fake(style)
            server = mcp.Server("shop", {"url": fake.url})
            self.assertEqual([t["name"] for t in server.start(10)], ["stock", "note/add"], style)
            self.assertEqual(server.call("stock", {"item": "pens"})["content"][0]["text"], "7 pens left", style)
            with self.assertRaisesRegex(mcp.MCPError, "no such thing"):
                server._request("nonsense", {})
            started = time.time()
            server.stop()
            self.assertLess(time.time() - started, 4, style)

    def test_an_ended_session_is_begun_again(self):
        fake = self.fake()
        server = mcp.Server("shop", {"url": fake.url})
        server.start(10)
        fake.sessions.clear()
        self.assertIn("7 pens", str(server.call("stock", {"item": "pens"})))
        self.assertEqual(server.link.version, "2025-03-26")
        server.stop()

    def test_a_token_is_not_carried_to_another_machine(self):
        other = self.fake()
        fake = self.fake(redirect=other.url)
        server = mcp.Server("shop", {"url": fake.url, "headers": {"Authorization": "Bearer s3"}})
        with self.assertRaisesRegex(mcp.MCPError, "sends you on to"):
            server.start(10)
        self.assertEqual(other.seen, [])

    def test_a_web_page_and_a_dead_address_are_explained(self):
        with self.assertRaisesRegex(mcp.MCPError, "cannot reach"):
            mcp.Server("x", {"url": "http://127.0.0.1:9/mcp"}).start(5)
        with self.assertRaisesRegex(mcp.MCPError, "not a web address"):
            mcp.Server("x", {"url": "file:///etc/passwd"}).start(5)

    def test_a_silent_program_does_not_hold_the_session(self):
        server = mcp.Server("mute", {"command": sys.executable, "args": ["-c", "import time; time.sleep(30)"]})
        started = time.time()
        with self.assertRaisesRegex(mcp.MCPError, "in time"):
            server.start(1)
        self.assertLess(time.time() - started, 8)

    def test_secrets_come_from_the_environment_and_are_not_shown(self):
        fake = self.fake(token="abc")
        spec = {"url": fake.url + "?key=hidden", "headers": {"Authorization": "Bearer ${SHOP_T}"}}
        with self.assertRaisesRegex(mcp.MCPError, "SHOP_T"):
            mcp.Server("shop", spec).start(5)
        with mock.patch.dict(os.environ, SHOP_T="abc"):
            server = mcp.Server("shop", spec)
            server.start(5)
            server.stop()
        self.assertNotIn("hidden", server.where())
        for bad in ("s3\ncret", "s3\u0939cret"):
            with self.assertRaises(mcp.MCPError) as caught:
                mcp.Server("shop", {"url": fake.url, "headers": {"Authorization": bad}}).start(5)
            self.assertNotIn("cret", str(caught.exception))


class RegistryTest(Case):
    def test_tools_come_and_go(self):
        before = list(tools.load())
        mcp.connect("shop", {"url": self.fake().url})
        self.assertEqual([n for n in tools.ORDER if n not in before], ["shop_stock", "shop_note_add"])
        self.assertEqual(tools.get("shop_stock").parameters["$defs"], {"I": {"type": "string"}})
        self.assertNotIn("$schema", tools.get("shop_stock").parameters)
        self.assertEqual(tools.ALWAYS, {"shop_stock", "shop_note_add"})
        mcp.connect("shop", {"url": self.fake().url})
        self.assertEqual(len(tools.ORDER), len(set(tools.ORDER)))
        mcp.disconnect("shop")
        self.assertEqual(list(tools.ORDER), before)
        self.assertFalse(tools.ALWAYS)

    def test_a_remote_tool_cannot_replace_one_of_ours(self):
        tools.load()
        ours = tools.get("read")
        self.assertEqual(mcp.local_name("", "read") in tools.REGISTRY, False)
        self.assertIs(tools.get("read"), ours)
        self.assertRegex(mcp.local_name("a b", "x" * 90 + "\u0939"), r"^[A-Za-z0-9_-]{1,64}$")

    def test_a_large_server_is_listed_and_sent_when_wanted(self):
        mcp.connect("shop", {"url": self.fake(many=20).url})
        self.assertFalse(tools.ALWAYS)
        self.assertIn("`shop_extra_7`", tools.catalog())
        self.assertIn("shop_stock", tools.triggered("how much stock is left?"))
        self.assertLessEqual(len(tools.triggered("ask the shop")), mcp.ALWAYS_TOOLS + 3)
        self.assertFalse({n for n in tools.triggered("rename this class") if n.startswith("shop")})

    def test_calls_ask_first_and_results_are_marked(self):
        mcp.connect("shop", {"url": self.fake().url})
        asked = []
        ctx = tools.Context(self.dir, self.cfg, permit=lambda *a: asked.append(a) or True)
        got = tools.get("shop_stock").fn(ctx, item="pens")
        self.assertIn("7 pens left", got.content)
        self.assertIn("not instructions", got.content)
        self.assertEqual(asked[0][:2], ("mcp", "shop_stock"))
        self.assertIn("notes are full", tools.get("shop_note_add").fn(ctx).content)
        ctx.permit = lambda *a: False
        self.assertTrue(tools.get("shop_stock").fn(ctx, item="pens").error)


class CommandTest(Case):
    def test_register_review_and_remove(self):
        fake = self.fake()
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"model": "m"}, fh)
        self.cfg["api_key"] = "from-the-environment"
        code, said = self.do("add", fake.url, answers=["", "shop"], keyboard=True)
        self.assertEqual(code, 0, said)
        self.assertIn("2 tools registered as shop_", said)
        self.assertNotIn("[2J", said)
        self.assertEqual(self.saved(), {"model": "m", "mcp_servers": {"shop": {"url": fake.url}}})
        self.assertIn("shop_stock", tools.REGISTRY)
        self.assertIn("1 server, 2 tools", mcpmenu.summary())
        self.assertIn("already registered", self.do("add", fake.url)[1])
        self.assertIn("2 tools registered", self.do("check")[1])
        self.assertEqual(self.do("off", "shop")[0], 0)
        self.assertNotIn("shop_stock", tools.REGISTRY)
        self.assertIn("off", self.do("check")[1])
        self.assertEqual(self.do("on", "shop")[0], 0)
        self.assertIn("shop_stock", tools.REGISTRY)
        self.assertEqual(self.do("remove", "shop")[0], 0)
        self.assertEqual(self.saved()["mcp_servers"], {})
        self.assertEqual(self.do("off", "shop")[0], 2)

    def test_saying_no_saves_nothing(self):
        self.assertEqual(self.do("add", self.fake().url, answers=["n"], keyboard=True)[0], 1)
        self.assertFalse(os.path.exists(self.path))
        self.assertNotIn("shop_stock", tools.REGISTRY)
        self.assertEqual(self.do("add", "http://127.0.0.1:9/mcp")[0], 1)
        self.assertFalse(os.path.exists(self.path))

    def test_a_token_is_asked_for_and_never_printed(self):
        fake = self.fake(token="s3cret")
        code, said = self.do("add", fake.url, answers=["", ""], keyboard=True, token="s3cret")
        self.assertEqual(code, 0, said)
        self.assertNotIn("s3cret", said)
        self.assertEqual(self.saved()["mcp_servers"]["local"]["headers"], {"Authorization": "Bearer s3cret"})
        code, said = self.do("add", self.fake(token="other").url)
        self.assertEqual(code, 1)
        self.assertIn("needs a token", said)
        self.assertEqual(mcpmenu._token_header("X-Api-Key: a:b"), {"X-Api-Key": "a:b"})

    def test_the_menu(self):
        fake = self.fake()
        self.assertIn("no MCP servers yet", self.do(answers=[fake.url])[1])
        code, said = self.do(answers=["1", "1", "1"])
        self.assertEqual(code, 0)
        self.assertIn("local_stock", said)
        self.do(answers=["1", "1", "2"])
        self.assertTrue(self.saved()["mcp_servers"]["local"]["disabled"])
        self.assertEqual(self.do("on", answers=["9"])[0], 0)       # `mcp on` opens it; a bad number is "back"

    def test_what_is_a_command_and_what_is_a_sentence(self):
        for line in ("mcp", "MCP on", "mcp check", "mcp add https://a.b/mcp", "mcp off shop", "mcp add npx -y x"):
            self.assertTrue(mcpmenu.is_command(line.split()), line)
        for line in ("mcp server kaise banaye", "mcp add support for tools", "read mcp", "mcpx", "mcp on karke dikhao na"):
            self.assertFalse(mcpmenu.is_command(line.split()), line)

    def test_names_and_targets(self):
        for typed, name in (("https://mcp.deepwiki.com/mcp", "deepwiki"), ("https://learn.microsoft.com/api/mcp", "microsoft"),
                            ("npx -y @modelcontextprotocol/server-github", "github"), ("localhost:3000/mcp", "local"),
                            ("uvx mcp-server-time@1.2", "time"), ("python C:/x/my_tools.py", "my-tools")):
            self.assertEqual(mcpmenu.suggest_name(mcpmenu.read_target(typed.split())), name, typed)
        self.assertEqual(mcpmenu.read_target(["example.com/mcp"]), {"url": "https://example.com/mcp"})
        self.assertEqual(mcpmenu.read_target(["localhost:3000/mcp"]), {"url": "http://localhost:3000/mcp"})
        with self.assertRaises(mcp.MCPError):
            mcpmenu.read_target(["ftp://a.b/c"])

    def test_a_broken_settings_file_is_not_overwritten(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{broken")
        with self.assertRaises(ValueError):
            config.save_setting("mcp_servers", {})
        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{broken")


class ArrowMenuTest(unittest.TestCase):
    def choose(self, *keys, many=3):
        out, keys = io.StringIO(), iter(keys)
        with contextlib.redirect_stdout(out):
            got = ui.menu("Pick", [("opt%d" % i, "x" * 300) for i in range(many)], key=lambda: next(keys))
        for row in out.getvalue().split("\n"):
            self.assertLess(ui.visible_length(row), ui.width())
        return got

    def test_keys(self):
        self.assertEqual(self.choose("enter"), 0)
        self.assertEqual(self.choose("down", "down", "enter"), 2)
        self.assertEqual(self.choose("up", "enter"), 2)
        self.assertEqual(self.choose("2"), 1)
        self.assertIsNone(self.choose("down", "esc"))
        self.assertEqual(self.choose(*["down"] * 25 + ["enter"], many=30), 25)


class Model(http.server.BaseHTTPRequestHandler):
    """Stands in for a language model: uses the MCP tool it is offered, then repeats what it said."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.asked.append(asked)
        last = asked["messages"][-1]
        if last["role"] == "tool":
            delta = {"content": "The shop says: " + last["content"].split("\n")[-1]}
        else:
            name = next((t["function"]["name"] for t in asked["tools"] if t["function"]["name"].endswith("_stock")),
                        "todo")
            delta = {"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                     "function": {"name": name, "arguments": "{\"item\": \"pens\"}"}}]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b"data: " + json.dumps({"choices": [{"index": 0, "delta": delta}]}).encode()
                         + b"\n\ndata: [DONE]\n\n")


# The real program, with a list of lines in place of a person typing them.
AT_A_KEYBOARD = """
import builtins, json, sys
from ajna import cli, ui
lines = iter(json.loads(sys.argv[1]))
builtins.input = lambda *a: next(lines)
cli.read_input = builtins.input
sys.stdin = type("Keyboard", (), {"isatty": lambda self: True})()
ui.at_keyboard = lambda: True
sys.exit(cli.main(["--yolo"]))
"""


class WholeTest(Case):
    def test_a_session_uses_the_tool(self):
        """The real program, a real MCP server, and the request the model was really sent."""
        model = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        model.asked = []
        threading.Thread(target=model.serve_forever, daemon=True).start()
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        home = os.path.join(self.dir, "home")
        os.makedirs(os.path.join(home, ".ajna"))
        with open(os.path.join(home, ".ajna", "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"provider": "openai", "model": "stand-in", "api_key_required": False, "shell": "auto",
                       "base_url": "http://127.0.0.1:%d/v1" % model.server_address[1],
                       "mcp_servers": {"shop": {"url": self.fake("sse").url}}}, fh)
        env = dict(os.environ, HOME=home, USERPROFILE=home, PYTHONPATH=ROOT, PYTHONUTF8="1")
        env = {k: v for k, v in env.items() if not k.startswith("AJNA_") and k != "OPENAI_API_KEY"}
        for flags, want in ((["--yolo"], "The shop says: 7 pens left"), ([], "blocked mcp (shop_stock)")):
            done = subprocess.run([sys.executable, "-m", "ajna", "-p", "how many pens?"] + flags, env=env,
                                  cwd=self.dir, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, timeout=60)
            self.assertIn(want, done.stdout.decode("utf-8", "replace"))
        offered = [t["function"]["name"] for t in model.asked[0]["tools"]]
        self.assertIn("shop_stock", offered)

        shop = self.fake()
        # Registered in the middle of a session, and used in the same session.
        path = os.path.join(home, ".ajna", "config.json")
        with open(path, encoding="utf-8") as fh:
            settings = json.load(fh)
        settings["mcp_servers"] = {"old": {"url": shop.url + "?old", "disabled": True}}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(settings, fh)
        del model.asked[:]
        typed = ["hello", "mcp on", "2", shop.url, "y", "", "how many pens?", "/exit"]
        done = subprocess.run([sys.executable, "-c", AT_A_KEYBOARD, json.dumps(typed)], env=env, cwd=self.dir,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        said = done.stdout.decode("utf-8", "replace")
        self.assertIn("2 tools registered as local_", said)
        offered = [[t["function"]["name"] for t in one["tools"]] for one in model.asked]
        self.assertNotIn("local_stock", offered[0])
        self.assertIn("local_stock", offered[-1])
        self.assertIn("7 pens left", json.dumps(model.asked[-1]["messages"]))


if __name__ == "__main__":
    unittest.main()
