"""What goes in a request, and a permission question under a spinner."""

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, perm, tools, ui     # noqa: E402
from ajna.agent import Agent                                             # noqa: E402


class RequestTest(unittest.TestCase):
    def agent(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        cfg = config.Config(config.DEFAULTS)
        cfg.update(provider="groq", base_url="https://x", api_key="k", model="m")
        return Agent(cfg, tools.Context(root, cfg))

    def test_new_tools_go_last_so_the_rest_can_be_reused(self):
        agent = self.agent()
        order = lambda: [s["name"] for s in agent._schemas()]
        first = order()
        self.assertEqual(set(first), set(tools.CORE))
        agent.extra_tools.add("sheet")
        second = order()
        agent.extra_tools |= {"read", "websearch", "archive"}
        self.assertEqual(second, first + ["sheet"])
        self.assertEqual(order()[:len(second)], second)
        self.assertEqual(set(order()) - set(second), {"websearch", "archive"})

    def test_descriptions_lose_indentation_and_nothing_else(self):
        for name in tools.CORE:
            raw = tools.REGISTRY[name].schema()
            flat = lambda v: re.sub(r"\s+", " ", json.dumps(v).replace("\\n", " "))
            self.assertEqual(flat(raw), flat(tools._undented(raw)), name)

    def test_what_counts_as_a_sum(self):
        for text in ("add 1249.50 and 879.35", "mere bills 120, 340 aur 55 hain, inka jod batao", "18% GST on 14,500?"):
            self.assertTrue(tools.is_a_sum(text), text)
        for text in ("fix the bug on line 42", "python 3.10 or 3.12?", "add a test to parser.py", "", None):
            self.assertFalse(tools.is_a_sum(text), text)

    def test_a_sum_does_not_ask_for_a_file(self):
        for text, make in (("add 18% GST to 1249.50 + 879.35", False), ("what is the address of the shop?", False),
                           ("add a login page", True), ("create an invoice for 120 and 340, total with 18% GST", True),
                           ("ek website bana do", True), ("Write the tests", True)):
            agent = self.agent()
            agent.add_user(text)
            self.assertEqual(agent._was_asked_to_make_something(), make, text)

    def test_a_sum_is_sent_with_a_reminder(self):
        for text, reminded in (("18% GST on 14500?", True), ("fix line 42", False)):
            agent, sent = self.agent(), []
            agent.client.stream = lambda m, **k: sent.append(m[-1]["content"]) or iter([("text", "done")])
            agent.show_text = False
            agent.run(text)
            self.assertTrue(sent[0].startswith(text))
            self.assertEqual("`calc`" in sent[0], reminded)


class AskingTest(unittest.TestCase):
    def test_the_spinner_is_silent_while_a_question_is_open(self):
        drawn = []
        screen = mock.Mock(isatty=lambda: True)
        with mock.patch.object(ui, "_ENABLED", True), mock.patch.object(ui, "raw", drawn.append), \
                mock.patch.object(ui.sys, "stdout", screen):
            spinner = ui.Spinner("websearch").start()
            time.sleep(0.3)
            with ui.asking():
                before = len(drawn)
                time.sleep(0.4)
                self.assertEqual(len(drawn), before)
            time.sleep(0.3)
            spinner.stop()
        self.assertGreater(len(drawn), before)
        self.assertEqual((ui.asking.count, ui.Spinner.on_screen), (0, 0))

    def test_always_answers_the_tools_running_beside_it(self):
        cfg = config.Config(config.DEFAULTS)
        cfg.save = lambda *a, **k: None
        gate, asked, said = perm.Permissions(cfg), [], []

        def answer(_):
            asked.append(1)
            time.sleep(0.2)
            return "s"
        with mock.patch.object(ui, "at_keyboard", lambda: True), mock.patch.object(ui, "out", said.append), \
                mock.patch("builtins.input", answer):
            threads = [threading.Thread(target=gate.check, args=("search", "free")) for _ in range(3)]
            [t.start() for t in threads]
            [t.join(5) for t in threads]
        self.assertEqual(len(asked), 1)
        self.assertIn("Search the web?", "".join(said))


if __name__ == "__main__":
    unittest.main()
