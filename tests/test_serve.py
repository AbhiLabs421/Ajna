"""Tests for serving ajna over HTTP.

Almost all of these are about refusals, because that is where the risk sits.
Handing out a URL to an agent running on your machine is a real thing to do,
and every one of these checks is a way it could go wrong quietly:

  a token compared with `==` leaks itself to anyone patient enough to time
  the comparison;

  a session id that is a path lets a visitor pick which directory they get;

  a workspace that is not enforced is a comment, not a boundary -- and until
  this feature existed nothing in the codebase called `ctx.inside()` at all.

The agent itself is not exercised here. It needs a model, these do not, and
a test that quietly requires the network is a test that fails for the wrong
reason at the worst time.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, serve, tools                           # noqa: E402


class TokenTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.service = serve.Service(config.load(), root=self.root)

    def test_the_right_token_is_accepted(self):
        self.assertTrue(self.service.authorised(self.service.token))

    def test_everything_else_is_not(self):
        for wrong in ("", None, "x", self.service.token[:-1],
                      self.service.token + "x"):
            self.assertFalse(self.service.authorised(wrong), repr(wrong))

    def test_the_token_is_long_enough_to_be_worth_having(self):
        self.assertGreaterEqual(len(self.service.token), 24)

    def test_two_services_do_not_share_a_token(self):
        other = serve.Service(config.load(), root=self.root)
        self.assertNotEqual(self.service.token, other.token)


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.service = serve.Service(config.load(), root=self.root)

    def test_each_session_gets_its_own_folder(self):
        one = self.service.session("aaa")
        two = self.service.session("bbb")
        self.assertNotEqual(one.workspace, two.workspace)
        self.assertTrue(os.path.isdir(one.workspace))

    def test_the_same_session_comes_back(self):
        self.assertIs(self.service.session("aaa"), self.service.session("aaa"))

    def test_a_served_context_is_confined(self):
        session = self.service.session("aaa")
        self.assertTrue(session.ctx.confine)

    def test_confinement_actually_refuses(self):
        """The boundary is the feature. Everything else is convenience."""
        session = self.service.session("aaa")
        for escape in ("../../..", "../other/secrets.txt",
                       os.path.abspath(os.sep), "~"):
            with self.assertRaises(tools.OutsideWorkspace, msg=escape):
                session.ctx.resolve(escape)

    def test_paths_inside_still_work(self):
        session = self.service.session("aaa")
        inside = session.ctx.resolve("notes/thing.txt")
        self.assertTrue(inside.startswith(session.workspace))

    def test_closing_removes_the_folder(self):
        session = self.service.session("aaa")
        workspace = session.workspace
        self.service.close("aaa")
        self.assertFalse(os.path.exists(workspace))

    def test_there_is_a_ceiling_on_sessions(self):
        for i in range(serve.MAX_SESSIONS):
            self.assertIsNotNone(self.service.session("s%d" % i))
        self.assertIsNone(self.service.session("one-too-many"))


class ModeTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_safe_mode_has_no_shell(self):
        """The default must not hand a stranger a command line."""
        allowed = serve.MODES["safe"]["tools"]
        self.assertIsNotNone(allowed)
        for dangerous in ("shell", "job", "agent", "fetch", "websearch", "curl"):
            self.assertNotIn(dangerous, allowed)

    def test_safe_mode_can_still_do_useful_work(self):
        allowed = serve.MODES["safe"]["tools"]
        for useful in ("read", "write", "edit", "grep"):
            self.assertIn(useful, allowed)

    def test_an_unknown_mode_falls_back_to_safe(self):
        service = serve.Service(config.load(), mode="whatever", root=self.root)
        self.assertEqual(service.mode, "safe")

    def test_ask_mode_routes_the_question_to_the_host(self):
        asked = []
        service = serve.Service(
            config.load(), mode="ask", root=self.root,
            on_note=lambda kind, sid, text: asked.append((kind, text)) or True)
        session = service.session("aaa")
        self.assertTrue(session.ctx.permit("shell", "rm -rf /"))
        self.assertEqual(asked[0][0], "permission")

    def test_the_host_can_say_no(self):
        service = serve.Service(config.load(), mode="ask", root=self.root,
                                on_note=lambda *a: False)
        session = service.session("aaa")
        self.assertFalse(session.ctx.permit("shell", "anything"))

    def test_open_mode_does_not_ask(self):
        service = serve.Service(config.load(), mode="open", root=self.root,
                                on_note=lambda *a: False)
        session = service.session("aaa")
        self.assertTrue(session.ctx.permit("shell", "anything"))


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp()
        cls.server, cls.service, url = serve.start(
            config.load(), port=0, mode="safe", on_note=lambda *a: True)
        cls.service.root = cls.root
        cls.base = url.split("/?")[0]
        cls.token = cls.service.token

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        # shutdown() stops serve_forever; the listening socket stays open
        # until server_close(). Leaving it is a ResourceWarning per test
        # server, and noise in test output is where a real failure hides.
        cls.server.server_close()
        shutil.rmtree(cls.root, ignore_errors=True)

    def get(self, path, token=None):
        joiner = "&" if "?" in path else "?"
        url = "%s%s%st=%s" % (self.base, path, joiner,
                              self.token if token is None else token)
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post(self, path, payload, token=None):
        url = "%s%s?t=%s" % (self.base, path,
                             self.token if token is None else token)
        request = urllib.request.Request(
            url, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            body = exc.read()
            return exc.code, json.loads(body) if body else {}

    def test_the_page_needs_the_token(self):
        self.assertEqual(self.get("/", token="")[0], 404)
        self.assertEqual(self.get("/", token="wrong")[0], 404)

    def test_a_bad_token_says_404_not_403(self):
        """403 confirms there is something here. 404 says nothing at all."""
        status, body = self.get("/", token="wrong")
        self.assertEqual(status, 404)
        self.assertNotIn(b"forbidden", body.lower())

    def test_the_page_arrives_with_the_right_token(self):
        status, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"<title>ajna</title>", body)

    def test_the_page_loads_nothing_from_the_internet(self):
        """A machine that cannot reach the network still has to render it."""
        _status, body = self.get("/")
        for offsite in (b"cdn.", b"googleapis", b"unpkg", b"jsdelivr",
                        b"<script src=", b"<link rel=\"stylesheet\""):
            self.assertNotIn(offsite, body, offsite)

    def test_the_page_does_not_allow_framing(self):
        url = "%s/?t=%s" % (self.base, self.token)
        with urllib.request.urlopen(url, timeout=30) as response:
            self.assertEqual(response.headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(response.headers.get("X-Content-Type-Options"),
                             "nosniff")

    def test_an_empty_prompt_is_refused(self):
        status, body = self.post("/api/ask", {"session": "abc", "prompt": "  "})
        self.assertEqual(status, 400)
        self.assertIn("empty", body["error"])

    def test_an_enormous_prompt_is_refused(self):
        status, _body = self.post("/api/ask",
                                  {"session": "abc", "prompt": "x" * 20000})
        self.assertEqual(status, 413)

    def test_a_session_id_that_is_a_path_is_refused(self):
        """Otherwise the visitor chooses which directory they are given."""
        for nasty in ("../../etc", "a/b", "..", "C:\\Windows", "a b"):
            status, body = self.post("/api/ask",
                                     {"session": nasty, "prompt": "hi"})
            self.assertEqual(status, 400, nasty)
            self.assertIn("session", body["error"])

    def test_a_body_that_is_not_json_is_refused(self):
        url = "%s/api/ask?t=%s" % (self.base, self.token)
        request = urllib.request.Request(
            url, data=b"not json at all",
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(request, timeout=30)
            self.fail("a non-JSON body was accepted")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)

    def test_an_unknown_endpoint_is_a_404(self):
        self.assertEqual(self.get("/api/whatever")[0], 404)

    def test_events_for_a_session_that_does_not_exist(self):
        status, _body = self.get("/api/events?session=ghost&turn=1&from=0")
        self.assertEqual(status, 404)

    def test_events_wants_numbers(self):
        self.service.session("real")
        status, _body = self.get("/api/events?session=real&turn=x&from=0")
        self.assertEqual(status, 400)


class FileTest(unittest.TestCase):
    """A visitor bringing their own files.

    A browser cannot reach the machine it is running on -- that is the
    sandbox doing its job, not an obstacle to route around. So the honest
    version of "work on my files" is that the visitor chooses them, they land
    in that visitor's workspace, and the results come back out.

    Every check here is about the name, because a filename that arrives over
    the network is the one piece of an upload that decides *where* it lands.
    """

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.service = serve.Service(config.load(), root=self.root)
        self.session = self.service.session("visitor")

    def test_an_ordinary_name_survives(self):
        for name in ("notes.txt", "report.pdf", "ok-file (1).py", "a_b-c.md"):
            self.assertEqual(serve.safe_name(name), name, name)

    def test_a_path_is_reduced_to_its_last_part(self):
        """Not refused -- reduced. `src/main.py` means `main.py` here, and
        a flat workspace is what the visitor sees anyway."""
        self.assertEqual(serve.safe_name("../../etc/passwd"), "passwd")
        self.assertEqual(serve.safe_name("a/b/c.txt"), "c.txt")
        self.assertEqual(serve.safe_name("sub" + chr(92) + "deep.txt"),
                         "deep.txt")

    def test_names_that_cannot_be_repaired_are_refused(self):
        for name in ("..", ".", "", None, ".hidden", "C:x.txt", "x" * 200,
                     "weird" + chr(0) + "name", "a<b>c.txt"):
            self.assertIsNone(serve.safe_name(name), repr(name))

    def test_an_upload_lands_in_that_session_only(self):
        stored, problem = serve.store_upload(self.session, "mine.txt", b"hello")
        self.assertIsNone(problem)
        self.assertEqual(stored, "mine.txt")
        path = os.path.join(self.session.workspace, "mine.txt")
        self.assertTrue(os.path.isfile(path))

    def test_a_traversing_name_cannot_escape(self):
        serve.store_upload(self.session, "../../escape.txt", b"x")
        outside = os.path.join(self.session.workspace, "..", "escape.txt")
        self.assertFalse(os.path.exists(outside),
                         "an upload was written outside the workspace")
        self.assertTrue(os.path.isfile(
            os.path.join(self.session.workspace, "escape.txt")))

    def test_an_oversized_upload_is_refused(self):
        stored, problem = serve.store_upload(
            self.session, "big.bin", b"x" * (serve.MAX_UPLOAD + 1))
        self.assertIsNone(stored)
        self.assertIn("larger", problem)

    def test_listing_shows_what_is_there(self):
        serve.store_upload(self.session, "one.txt", b"a")
        serve.store_upload(self.session, "two.txt", b"bb")
        names = {f["name"] for f in serve.list_files(self.session)}
        self.assertEqual(names, {"one.txt", "two.txt"})

    def test_reading_back_gives_the_same_bytes(self):
        payload = bytes([0, 1, 2]) + b"binary"
        serve.store_upload(self.session, "same.bin", payload)
        data, problem = serve.read_file(self.session, "same.bin")
        self.assertIsNone(problem)
        self.assertEqual(data, payload)

    def test_reading_a_name_that_traverses_finds_nothing(self):
        data, problem = serve.read_file(self.session, "../../config.json")
        self.assertIsNone(data)
        self.assertEqual(problem, "no such file")

    def test_one_session_cannot_read_another(self):
        other = self.service.session("stranger")
        serve.store_upload(other, "secret.txt", b"theirs")
        data, problem = serve.read_file(self.session, "secret.txt")
        self.assertIsNone(data, "a visitor read another visitor's file")
        self.assertEqual(problem, "no such file")


class HandoutTest(unittest.TestCase):
    """The page cannot run anything on the visitor's machine, so it offers
    them the program instead.

    No browser has an API for executing a command on the machine that opened
    a page, and a permission dialog would not create one -- if a page could
    ask for a shell and be granted it, every page could. So the honest bridge
    is to hand over the build: they download it, they run it, and from then
    on the work happens on their machine because they chose to put it there.
    """

    def setUp(self):
        self.dist = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dist, True)

    def test_nothing_is_offered_when_nothing_is_built(self):
        self.assertEqual(serve.handouts(self.dist), [])

    def test_a_build_that_exists_is_offered(self):
        with open(os.path.join(self.dist, "ajna.exe"), "wb") as fh:
            fh.write(b"MZ" + bytes(100))
        offered = serve.handouts(self.dist)
        self.assertEqual(len(offered), 1)
        self.assertEqual(offered[0]["name"], "ajna.exe")
        self.assertEqual(offered[0]["bytes"], 102)

    def test_both_kinds_are_offered_when_both_are_built(self):
        for name in ("ajna.exe", "ajna.pyz"):
            with open(os.path.join(self.dist, name), "wb") as fh:
                fh.write(b"x")
        self.assertEqual({h["name"] for h in serve.handouts(self.dist)},
                         {"ajna.exe", "ajna.pyz"})

    def test_only_the_named_builds_are_reachable(self):
        """The visitor picks from a list, not from the filesystem.

        Serving a path the caller supplies is how a download endpoint becomes
        a way to read the host's config file.
        """
        with open(os.path.join(self.dist, "secret.txt"), "wb") as fh:
            fh.write(b"not for you")
        self.assertIsNone(serve.handout_path("secret.txt", self.dist))
        self.assertIsNone(serve.handout_path("../config.json", self.dist))
        self.assertIsNone(serve.handout_path("", self.dist))

    def test_the_offer_carries_no_path(self):
        """What reaches the browser is a name and a size, never a location."""
        with open(os.path.join(self.dist, "ajna.pyz"), "wb") as fh:
            fh.write(b"x")
        offered = serve.handouts(self.dist)[0]
        for value in (offered["name"], offered["note"]):
            self.assertNotIn(self.dist, value)


if __name__ == "__main__":
    unittest.main(verbosity=2)
