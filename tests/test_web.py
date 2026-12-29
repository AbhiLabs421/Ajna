"""Tests for the web search tool.

Every backend is exercised against a captured response shape rather than the
live service, so the suite stays fast, offline and deterministic. What is
being tested is the adapter and the configuration logic — the parts that
break silently.
"""

import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import cli, config, mcp, tools           # noqa: E402
from ajna.tools import web               # noqa: E402


def ctx_with(**settings):
    cfg = config.load()
    cfg.update(settings)
    return tools.Context(os.getcwd(), cfg, permit=lambda *a, **k: True)


class ResolveBackendTest(unittest.TestCase):
    def setUp(self):
        self._saved = {name: os.environ.pop(env, None)
                       for name, (env, _, _) in web.PROVIDERS.items() if env}

    def tearDown(self):
        for name, value in self._saved.items():
            env = web.PROVIDERS[name][0]
            if value is None:
                os.environ.pop(env, None)
            else:
                os.environ[env] = value

    def test_nothing_configured_uses_the_free_services(self):
        self.assertEqual(web.resolve_backend(ctx_with(
            search_provider="", search_api_key="", searxng_url="").cfg), ("free", ""))

    def test_off_means_off(self):
        name, reason = web.resolve_backend(ctx_with(search_provider="off").cfg)
        self.assertIsNone(name)
        self.assertIn("turned off", reason)

    def test_exa_works_with_and_without_a_key(self):
        cfg = ctx_with(search_provider="exa", search_api_key="").cfg
        self.assertEqual(web.resolve_backend(cfg), ("exa", ""))
        cfg["search_api_key"] = "k"
        self.assertEqual(web.resolve_backend(cfg), ("exa", "k"))

    def test_explicit_provider_with_config_key(self):
        name, key = web.resolve_backend(ctx_with(
            search_provider="brave", search_api_key="abc123").cfg)
        self.assertEqual((name, key), ("brave", "abc123"))

    def test_explicit_provider_without_a_key_says_which_env_var(self):
        name, reason = web.resolve_backend(ctx_with(
            search_provider="tavily", search_api_key="").cfg)
        self.assertIsNone(name)
        self.assertIn("TAVILY_API_KEY", reason)

    def test_env_var_is_picked_up_when_no_provider_is_named(self):
        os.environ["SERPER_API_KEY"] = "from-env"
        name, key = web.resolve_backend(ctx_with(
            search_provider="", search_api_key="").cfg)
        self.assertEqual((name, key), ("serper", "from-env"))

    def test_searxng_needs_no_key(self):
        name, _ = web.resolve_backend(ctx_with(
            search_provider="", search_api_key="",
            searxng_url="http://localhost:8888").cfg)
        self.assertEqual(name, "searxng")

    def test_wikipedia_needs_no_key(self):
        name, key = web.resolve_backend(ctx_with(search_provider="wikipedia").cfg)
        self.assertEqual((name, key), ("wikipedia", ""))

    def test_unknown_provider_is_rejected_with_the_valid_list(self):
        name, reason = web.resolve_backend(ctx_with(search_provider="bing").cfg)
        self.assertIsNone(name)
        self.assertIn("brave", reason)

    def test_every_provider_has_signup_guidance(self):
        for name in web.BACKENDS:
            self.assertIn(name, web.PROVIDERS, name)
        helptext = web._how_to_enable()
        for name in ("brave", "tavily", "serper", "google"):
            self.assertIn(name, helptext)


class BackendAdapterTest(unittest.TestCase):
    """Each adapter must pull title, url and snippet out of its own shape."""

    def _patch(self, get=None, post=None):
        self._old = (web._get, web._post)
        if get:
            web._get = lambda url, headers=None: get
        if post:
            web._post = lambda url, payload, headers=None: post
        self.addCleanup(self._restore)

    def _restore(self):
        web._get, web._post = self._old

    def test_brave(self):
        self._patch(get={"web": {"results": [
            {"title": "T", "url": "https://x/1", "description": "S"}]}})
        hits, answer = web._brave("q", 5, "k", {})
        self.assertEqual(hits, [{"title": "T", "url": "https://x/1", "snippet": "S"}])
        self.assertIsNone(answer)

    def test_tavily_returns_its_summary(self):
        self._patch(post={"answer": "the short answer", "results": [
            {"title": "T", "url": "https://x/1", "content": "S"}]})
        hits, answer = web._tavily("q", 5, "k", {})
        self.assertEqual(hits[0]["snippet"], "S")
        self.assertEqual(answer, "the short answer")

    def test_serper_uses_link_not_url(self):
        self._patch(post={"organic": [
            {"title": "T", "link": "https://x/1", "snippet": "S"}]})
        hits, _ = web._serper("q", 5, "k", {})
        self.assertEqual(hits[0]["url"], "https://x/1")

    def test_google_requires_a_cx(self):
        with self.assertRaises(web.SearchError):
            web._google("q", 5, "k", {})

    def test_google_with_cx(self):
        self._patch(get={"items": [
            {"title": "T", "link": "https://x/1", "snippet": "S"}]})
        hits, _ = web._google("q", 5, "k", {"search_cx": "cx1"})
        self.assertEqual(hits[0]["title"], "T")

    def test_searxng_requires_a_url(self):
        with self.assertRaises(web.SearchError):
            web._searxng("q", 5, "", {})

    def test_searxng_honours_the_limit(self):
        self._patch(get={"results": [
            {"title": str(i), "url": "u%d" % i, "content": "c"} for i in range(10)]})
        hits, _ = web._searxng("q", 3, "", {"searxng_url": "http://local"})
        self.assertEqual(len(hits), 3)

    def test_wikipedia_strips_the_html_in_snippets(self):
        self._patch(get={"query": {"search": [
            {"title": "Ganges", "snippet": 'the <span class="x">Ganges</span> river'}]}})
        hits, _ = web._wikipedia("q", 5, "", {})
        self.assertEqual(hits[0]["snippet"], "the Ganges river")
        self.assertEqual(hits[0]["url"], "https://en.wikipedia.org/wiki/Ganges")

    def test_wikipedia_url_encodes_spaces(self):
        self._patch(get={"query": {"search": [
            {"title": "Server Name Indication", "snippet": ""}]}})
        hits, _ = web._wikipedia("q", 5, "", {})
        self.assertIn("Server_Name_Indication", hits[0]["url"])


class SearchCommandTest(unittest.TestCase):
    def go(self, *words, backend=None, **settings):
        self.asked, self.models = [], []

        def answer(query, limit, key, cfg):
            self.asked.append(query)
            if backend:
                raise web.SearchError(backend)
            return [{"title": "Ti\x1b[2Jtle", "url": "https://a.b/c", "snippet": "नमस्ते " * 99}], None

        def load(*a, **k):
            cfg = config.Config(config.DEFAULTS)
            cfg.update({"provider": "groq", "search_provider": "exa"}, **settings)
            return cfg
        out = io.StringIO()
        with mock.patch.dict(web.BACKENDS, exa=answer), mock.patch.object(cli.config, "load", load), \
                mock.patch.object(cli.config, "needs_key", lambda cfg: self.models.append(1) or True), \
                mock.patch.object(cli, "setup", lambda cfg: 9), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", out):
            code = cli.main(list(words))
        return code, out.getvalue()

    def test_a_quoted_query_is_searched_without_a_model(self):
        code, said = self.go("search", "gold price today")
        self.assertEqual((code, self.asked, self.models), (0, ["gold price today"], []))
        self.assertIn("Title", said)
        self.assertIn("https://a.b/c", said)
        self.assertNotIn("[2J", said)
        self.assertLess(len(said), 700)

    def test_loose_words_are_not_sent_to_the_web(self):
        _code, said = self.go("search", "this", "code", "for", "secrets")
        self.assertEqual((self.asked, self.models), ([], [1]))
        self.assertIn('ajna search "this code for secrets"', said)
        self.go("-p", "search", "gold")
        self.assertEqual(self.asked, [])

    def test_failures_have_an_exit_code(self):
        self.assertEqual(self.go("search")[0], 2)
        code, said = self.go("search", "x", backend="it is resting")
        self.assertEqual(code, 1)
        self.assertIn("it is resting", said)
        self.assertEqual(self.go("search", "x", search_provider="off")[0], 1)
        self.assertEqual(self.asked, [])

    def test_the_slash_command(self):
        from types import SimpleNamespace
        seen = []
        with mock.patch.object(cli, "_search", lambda cfg, query: seen.append(query)):
            cli.slash(SimpleNamespace(cfg={}), '/search "gold price"', ".", None)
        self.assertEqual(seen, ["gold price"])


class SearchToolTest(unittest.TestCase):
    def setUp(self):
        self._old = (web._get, web._post)
        self.addCleanup(lambda: setattr(web, "_get", self._old[0]))
        self.addCleanup(lambda: setattr(web, "_post", self._old[1]))

    def free(self, exa, duck, permit=lambda *a, **k: True):
        """A search with nothing set up and these two answers."""
        ctx = ctx_with(search_provider="", search_api_key="", searxng_url="")
        ctx.permit = permit

        def give(answer):
            def backend(query, limit, key, cfg):
                self.asked.append(query)
                if isinstance(answer, str):
                    raise web.SearchError(answer)
                return answer, None
            return backend
        self.asked = []
        clean = {k: v for k, v in os.environ.items() if k not in [p[0] for p in web.PROVIDERS.values()]}
        with mock.patch.dict(web.BACKENDS, exa=give(exa), duckduckgo=give(duck)), \
                mock.patch.dict(os.environ, clean, clear=True):
            return web.websearch(ctx, query="q")

    def test_the_first_free_service_that_answers_is_used_and_named(self):
        hit = [{"title": "T", "url": "https://a.b", "snippet": "s"}]
        self.assertEqual(self.free(hit, "no").meta["provider"], "exa")
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.free("429", hit).meta["provider"], "duckduckgo")

    def test_the_question_names_both_and_a_no_sends_nothing(self):
        said = []
        self.assertTrue(self.free([], [], lambda *a: said.append(a) and False).error)
        self.assertIn("exa.ai", said[0][2])
        self.assertIn("duckduckgo.com", said[0][2])
        self.assertEqual(self.asked, [])

    def test_duckduckgo_is_read_and_left_alone_after_a_refusal(self):
        page = ('<div class="result results_links web-result "><a rel="nofollow" class="result__a" '
                'href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.b%2Fc%3Fd%3D1&amp;rut=x">A &amp; <b>B</b></a>'
                '<a class="result__snippet" href="x">one\n <b>two</b></a></div>'
                '<div class="result result--ad "><a class="result__a" href="https://ad.x">Ad</a></div>'
                '<div class="result "><a class="result__a" href="javascript:x()">Bad</a></div>')
        self.assertEqual(web._read_duckduckgo(page),
                         [{"title": "A & B", "url": "https://a.b/c?d=1", "snippet": "one two"}])
        calls = []

        class Reply(io.BytesIO):
            status = 202

        def refuse(*a, **k):
            calls.append(a)
            return Reply(b"are you a robot?")
        with mock.patch.object(web, "_ddg_rest", 0), mock.patch.object(web.urllib.request, "urlopen", refuse):
            for _ in range(2):
                with self.assertRaisesRegex(web.SearchError, "turning this connection away"):
                    web._duckduckgo("q", 5, "", {})
        self.assertEqual(len(calls), 1)

    def test_exa_answers_are_read(self):
        text = ("Title: One\nURL: https://a.b/1\nPublished: N/A\nAuthor: N/A\nHighlights:\nfirst\n\n---\n\n"
                "Title: Two\nURL: https://a.b/2\nPublished: N/A\nAuthor: N/A\nHighlights:\nTitle: not a result")

        class Server:
            def __init__(self, name, spec):
                self.spec = spec

            def _connect(self, timeout):
                pass

            def call(self, tool, args, timeout):
                return dict(answer)
        with mock.patch.object(mcp, "Server", Server), mock.patch.object(web, "_exa_server", None):
            answer = {"content": [{"type": "text", "text": text}]}
            hits, _ = web._exa("q", 5, "", {})
            self.assertEqual([(h["url"], h["snippet"]) for h in hits],
                             [("https://a.b/1", "first"), ("https://a.b/2", "Title: not a result")])
            for answer in ({"isError": True, "content": [{"type": "text", "text": "rate limit"}]},
                           {"content": [{"type": "text", "text": "a new layout " * 40}]}):
                with self.assertRaises(web.SearchError):
                    web._exa("q", 5, "", {})

    def test_when_nothing_answers_it_explains_how_to_use_a_key(self):
        result = self.free("429", "blocked")
        self.assertTrue(result.error)
        self.assertIn("brave", result.content)
        self.assertIn("BRAVE_API_KEY", result.content)

    def test_empty_query_is_rejected(self):
        self.assertTrue(web.websearch(ctx_with(search_provider="wikipedia"),
                                   query="   ").error)

    def test_results_are_formatted_with_urls(self):
        web._get = lambda url, headers=None: {"query": {"search": [
            {"title": "Ganges", "snippet": "a river"}]}}
        result = web.websearch(ctx_with(search_provider="wikipedia"), query="ganges")
        self.assertFalse(result.error, result.content)
        self.assertIn("https://en.wikipedia.org/wiki/Ganges", result.content)
        self.assertIn("a river", result.content)

    def test_wikipedia_results_are_labelled_as_not_a_web_search(self):
        web._get = lambda url, headers=None: {"query": {"search": [
            {"title": "X", "snippet": "y"}]}}
        result = web.websearch(ctx_with(search_provider="wikipedia"), query="x")
        self.assertIn("not a web search", result.content)

    def test_a_declined_search_does_not_call_the_backend(self):
        called = []
        web._get = lambda url, headers=None: called.append(url) or {"query": {"search": []}}
        cfg = config.load()
        cfg["search_provider"] = "wikipedia"
        ctx = tools.Context(os.getcwd(), cfg, permit=lambda *a, **k: False)
        result = web.websearch(ctx, query="x")
        self.assertTrue(result.error)
        self.assertEqual(called, [])

    def test_backend_failure_is_reported_not_raised(self):
        def boom(url, headers=None):
            raise web.SearchError("upstream is down")
        web._get = boom
        result = web.websearch(ctx_with(search_provider="wikipedia"), query="x")
        self.assertTrue(result.error)
        self.assertIn("upstream is down", result.content)

    def test_limit_is_clamped(self):
        web._get = lambda url, headers=None: {"query": {"search": [
            {"title": str(i), "snippet": ""} for i in range(30)]}}
        result = web.websearch(ctx_with(search_provider="wikipedia"),
                            query="x", limit=999)
        self.assertLessEqual(result.meta["count"], 20)


class RegistrationTest(unittest.TestCase):
    def test_websearch_is_registered_and_read_only(self):
        tools.load()
        self.assertIn("websearch", tools.REGISTRY)
        self.assertTrue(tools.get("websearch").concurrent)

    def test_explore_subagents_can_search(self):
        from ajna.tools.agents import ROLES
        self.assertIn("websearch", ROLES["explore"]["tools"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
