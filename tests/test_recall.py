"""The benchmark for "a cut loses nothing".

Compaction has always been one-way: the old history is replaced by a summary
and the real messages are gone, not written anywhere. This proves the fix --
that after any number of compactions the original conversation can be rebuilt
whole, every message present, in order, none duplicated.

The measured property is exact, not approximate: reconstruct == original. A
summary that is "good enough" is not what is being checked; the raw exchange
being recoverable is.
"""

import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, recall, tools             # noqa: E402
from ajna.agent import Agent                        # noqa: E402


class StubClient:
    """Stands in for a model. `complete` is what compaction calls for the
    summary; it returns something short and recognisable as a summary so the
    reconstruction has a placeholder to skip, exactly as the real one does."""

    def __init__(self):
        self.summaries = 0

    def complete(self, messages, model=None, max_tokens=None):
        self.summaries += 1
        return "earlier work, condensed (%d)" % self.summaries

    def stream(self, *a, **k):
        raise AssertionError("the test drives compact() directly")


def make_agent(recall_id):
    cfg = config.load()
    ctx = tools.Context(tempfile.mkdtemp(), cfg, permit=lambda *a, **k: True)
    agent = Agent(cfg, ctx, client=StubClient())
    agent.recall_id = recall_id
    return agent


class UniqueRecall(unittest.TestCase):
    """Each test gets its own recall id so the append-only files never mix."""

    def setUp(self):
        self.recall_id = "test_%d" % id(self)
        self.addCleanup(self._clean)

    def _clean(self):
        try:
            os.remove(recall.path_for(self.recall_id))
        except OSError:
            pass


class LosslessTest(UniqueRecall):

    def _conversation(self, n):
        """n real messages, alternating user and assistant, each distinct."""
        out = []
        for i in range(n):
            role = "user" if i % 2 == 0 else "assistant"
            out.append({"role": role, "content": "message number %d" % i})
        return out

    def test_a_single_compaction_loses_nothing(self):
        agent = make_agent(self.recall_id)
        original = self._conversation(20)
        agent.messages = list(original)
        agent.compact()

        rebuilt = recall.reconstruct(self.recall_id, agent.messages)
        self.assertEqual(rebuilt, original)

    def test_many_compactions_lose_nothing(self):
        """The hard case: after the first cut the live history starts with a
        summary, and a naive archive would save that summary again and again.
        This drives ten cuts with new messages between each."""
        agent = make_agent(self.recall_id)
        every = []
        agent.messages = []
        for round_no in range(10):
            fresh = [{"role": "user" if i % 2 == 0 else "assistant",
                      "content": "round %d message %d" % (round_no, i)}
                     for i in range(8)]
            every.extend(fresh)
            agent.messages.extend(fresh)
            agent.compact()

        rebuilt = recall.reconstruct(self.recall_id, agent.messages)
        real = [m for m in rebuilt if not recall.is_summary(m)]
        self.assertEqual(real, every)

    def test_no_message_appears_twice(self):
        agent = make_agent(self.recall_id)
        # Every message distinct on purpose: any repeat in the result is then
        # unambiguously the archive double-counting, not the test data.
        agent.messages = [{"role": "user", "content": "first batch %d" % i}
                          for i in range(30)]
        agent.compact()
        agent.messages.extend({"role": "user", "content": "second batch %d" % i}
                              for i in range(10))
        agent.compact()

        rebuilt = recall.reconstruct(self.recall_id, agent.messages)
        contents = [m["content"] for m in rebuilt
                    if not recall.is_summary(m)]
        self.assertEqual(len(contents), len(set(contents)),
                         "a message was archived and counted twice")

    def test_order_is_preserved(self):
        agent = make_agent(self.recall_id)
        original = self._conversation(24)
        agent.messages = list(original)
        agent.compact()
        rebuilt = [m for m in recall.reconstruct(self.recall_id, agent.messages)
                   if not recall.is_summary(m)]
        self.assertEqual([m["content"] for m in rebuilt],
                         [m["content"] for m in original])


class DurabilityTest(UniqueRecall):
    """The archive is on disk, so it survives the process, and a crash
    mid-write cannot destroy what was already there."""

    def test_it_persists_across_a_new_agent(self):
        first = make_agent(self.recall_id)
        first.messages = [{"role": "user", "content": "m%d" % i}
                          for i in range(20)]
        first.compact()

        # A completely separate agent, as if the terminal had been reopened.
        second = make_agent(self.recall_id)
        self.assertTrue(recall.archived(self.recall_id))
        self.assertEqual(len(recall.archived(self.recall_id)), 16)

    def test_a_torn_final_line_is_skipped_not_fatal(self):
        recall.append(self.recall_id, [{"role": "user", "content": "good"}])
        with open(recall.path_for(self.recall_id), "a", encoding="utf-8") as fh:
            fh.write('[{"role": "user", "content": "half a line')  # no newline
        got = recall.archived(self.recall_id)
        self.assertEqual(got, [{"role": "user", "content": "good"}])


class QuietWhenOffTest(UniqueRecall):

    def test_a_subagent_with_no_recall_id_archives_nothing(self):
        """Sub-agents are ephemeral; archiving their scratch history would be
        noise. With recall_id None, compaction must not write anything."""
        agent = make_agent(None)
        agent.messages = [{"role": "user", "content": "m%d" % i}
                          for i in range(20)]
        agent.compact()
        self.assertEqual(recall.segments(self.recall_id), [])


if __name__ == "__main__":
    unittest.main()
