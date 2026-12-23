"""The failure where the agent succeeds out loud and leaves nothing behind.

Asked for a todo page, ajna produced a genuinely good index.html -- viewport
tag, dark mode, guarded localStorage -- printed the whole thing into the
conversation, said "yeh file aapka todo app hai", and wrote no file. The
folder was empty. Nothing in the loop noticed, because the check that looks
for a half-finished change starts with `if not self._touched: return None`:
touch nothing and the harness has nothing to say.

The nudge has to be narrow. Somebody who asks to be *shown* a long piece of
code is not making this mistake, and interrupting them with "you created
nothing" would be worse than saying nothing at all. So these tests pin both
directions, and the second set matters more than the first.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, tools                   # noqa: E402
from ajna.agent import Agent                     # noqa: E402
from ajna.provider import ToolCall               # noqa: E402
from ajna.tools import Result                    # noqa: E402


PAGE = "\n".join(
    ["```html", "<!doctype html>", '<meta charset="utf-8">'] +
    ["  <div class=row%d></div>" % n for n in range(20)] +
    ["</html>", "```"])


class PrintedInsteadOfWroteTest(unittest.TestCase):
    def setUp(self):
        self.agent = Agent(config.load(), tools.Context(
            tempfile.mkdtemp(), config.load(), permit=lambda *a, **k: True))
        self.agent._touched = []
        self.agent._checked = True
        self.agent._nudged = 0

    def _asked(self, text):
        self.agent.messages.append({"role": "user", "content": text})

    # -- it fires when the work was skipped ------------------------------

    def test_a_whole_file_in_the_reply_and_nothing_on_disk(self):
        self._asked("Build a todo app as a single index.html file.")
        nudge = self.agent._completeness_nudge(PAGE)
        self.assertIsNotNone(nudge)
        self.assertIn("write tool", nudge)

    def test_it_says_how_much_was_thrown_away(self):
        self._asked("Create an index.html for me")
        nudge = self.agent._completeness_nudge(PAGE)
        self.assertIn("24 lines", nudge)

    def test_it_speaks_once_and_then_lets_the_turn_end(self):
        self._asked("Write me a page")
        self.assertIsNotNone(self.agent._completeness_nudge(PAGE))
        self.assertIsNone(self.agent._completeness_nudge(PAGE))

    def test_hindi_asks_count_too(self):
        """The people this is for do not write their requests in English."""
        self._asked("ek todo app banao index.html me")
        self.assertIsNotNone(self.agent._completeness_nudge(PAGE))

    # -- it stays quiet the rest of the time -----------------------------

    def test_silent_when_the_file_was_actually_written(self):
        self._asked("Build a todo app as a single index.html file.")
        self.agent._note_tool_effect(
            ToolCall("id", "write", {"path": "index.html"}), Result("ok"))
        self.assertIsNone(self.agent._completeness_nudge(PAGE))

    def test_silent_when_the_user_only_wanted_to_be_shown(self):
        """The false positive that would make this rule not worth having."""
        self._asked("Show me what a responsive page skeleton looks like")
        self.assertIsNone(self.agent._completeness_nudge(PAGE))

    def test_silent_for_a_short_snippet(self):
        self._asked("Write the regex for an email")
        short = "```python\nimport re\nEMAIL = re.compile(r'.+@.+')\n```"
        self.assertIsNone(self.agent._completeness_nudge(short))

    def test_silent_for_prose_with_no_code_at_all(self):
        self._asked("Create a plan for the migration")
        words = "\n".join("step %d: move a table" % n for n in range(30))
        self.assertIsNone(self.agent._completeness_nudge(words))

    def test_silent_when_there_is_no_reply_text(self):
        self._asked("Build me a page")
        self.assertIsNone(self.agent._completeness_nudge(""))

    def test_the_old_signature_still_works(self):
        """Called with no text from the places that never had any."""
        self.assertIsNone(self.agent._completeness_nudge())


class DeadEndInOneShotTest(unittest.TestCase):
    """The other way a run ends with nothing.

    Asked for an exact copy of a real site, ajna fetched it, worked out that
    a perfect single-file copy was not possible, offered to build a simpler
    version, and asked which one was wanted. All of that is sound -- but the
    run was `-p`, nobody was there to answer, and two of three attempts left
    an empty folder. The reasoning was fine; the outcome was nothing.

    The distinction that keeps this rule honest is who is listening. With a
    person at the keyboard, stopping to ask is the right move and a nudge
    here would make the agent worse.
    """

    def setUp(self):
        self.agent = Agent(config.load(), tools.Context(
            tempfile.mkdtemp(), config.load(), permit=lambda *a, **k: True))
        self.agent._touched = []
        self.agent._checked = True
        self.agent._nudged = 0
        self.agent.unattended = True
        self.agent.messages.append({
            "role": "user", "content": "Create an exact demo home page of CCIL"})

    DECLINED = ("I'm sorry, but I can't create a perfect one-file copy of "
                "the live page. It pulls in a great deal of CSS, JavaScript "
                "and images from the server. If you need a simpler static "
                "mock-up -- header, navigation, a few sections and a footer "
                "-- I can build that. Let me know how much you actually "
                "need and I'll create it.")

    def test_declining_with_nobody_to_answer_is_pushed_once(self):
        nudge = self.agent._completeness_nudge(self.DECLINED)
        self.assertIsNotNone(nudge)
        self.assertIn("no second turn", nudge)

    def test_it_asks_for_the_best_partial_and_an_honest_line_about_the_rest(self):
        """Not "pretend you can". Deliver what is possible and name the gap."""
        nudge = self.agent._completeness_nudge(self.DECLINED)
        self.assertIn("partial answer", nudge)
        self.assertIn("what you left out", nudge)

    def test_it_speaks_once(self):
        self.assertIsNotNone(self.agent._completeness_nudge(self.DECLINED))
        self.assertIsNone(self.agent._completeness_nudge(self.DECLINED))

    # -- and the case that must stay quiet -------------------------------

    def test_silent_when_a_person_is_there_to_answer(self):
        """Interactive: the question is the right move, not a failure."""
        self.agent.unattended = False
        self.assertIsNone(self.agent._completeness_nudge(self.DECLINED))

    def test_silent_when_the_file_was_written_anyway(self):
        self.agent._note_tool_effect(
            ToolCall("id", "write", {"path": "index.html"}), Result("ok"))
        self.assertIsNone(self.agent._completeness_nudge(self.DECLINED))

    def test_silent_when_nothing_was_asked_to_be_made(self):
        self.agent.messages[:] = [{"role": "user",
                                   "content": "What does this site do?"}]
        self.assertIsNone(self.agent._completeness_nudge(self.DECLINED))

    def test_the_printed_file_branch_still_wins_when_both_could_apply(self):
        nudge = self.agent._completeness_nudge(PAGE)
        self.assertIn("write tool", nudge)
        self.assertNotIn("no second turn", nudge)


if __name__ == "__main__":
    unittest.main()
