"""Tests for the differential proof — easy, medium, complex.

The verdict that matters most is VACUOUS. A test written after a fix, which
passes on the broken code too, is the ordinary way a green run means nothing,
and nothing catches it except running that test against the old code.
"""

import os
import shutil
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, proof, tools        # noqa: E402
from ajna.checkpoint import Checkpoint       # noqa: E402
from ajna.tools import files, prove as prove_tool   # noqa: E402

BUGGY = textwrap.dedent('''\
    def average(numbers):
        return sum(numbers) / len(numbers)
''')

FIXED = textwrap.dedent('''\
    def average(numbers):
        if not numbers:
            return 0
        return sum(numbers) / len(numbers)
''')

BROKEN_DIFFERENTLY = textwrap.dedent('''\
    def average(numbers):
        if not numbers:
            return 0
        return sum(numbers)
''')

TEST_CATCHES_THE_BUG = textwrap.dedent('''\
    import unittest
    from stats import average


    class T(unittest.TestCase):
        def test_empty(self):
            self.assertEqual(average([]), 0)
''')

TEST_MISSES_THE_BUG = textwrap.dedent('''\
    import unittest
    from stats import average


    class T(unittest.TestCase):
        def test_basic(self):
            self.assertEqual(average([1, 2, 3]), 2)
''')

TEST_BOTH = textwrap.dedent('''\
    import unittest
    from stats import average


    class T(unittest.TestCase):
        def test_empty(self):
            self.assertEqual(average([]), 0)

        def test_basic(self):
            self.assertEqual(average([1, 2, 3]), 2)
''')

TEST_IMPORTS_SOMETHING_NEW = textwrap.dedent('''\
    import unittest
    from helpers import shout


    class T(unittest.TestCase):
        def test_shout(self):
            self.assertEqual(shout("hi"), "HI")
''')

COMMAND = "python -m unittest test_stats"


def make_cfg():
    cfg = config.load()
    cfg["shell"] = "powershell" if os.name == "nt" else "sh"
    return cfg


class ProofBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cfg = make_cfg()
        self.marks = Checkpoint("prooftest-%d" % os.getpid(), self.dir)
        self.addCleanup(self.marks.discard)
        self.ctx = tools.Context(self.dir, self.cfg,
                                 permit=lambda *a, **k: True,
                                 checkpoint=self.marks)
        self.write("stats.py", BUGGY)

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        return path

    def change_source_to(self, body):
        """Make a change the way the agent would, so it is checkpointed."""
        self.marks.begin_turn("fix")
        files.read(self.ctx, "stats.py")
        files.write(self.ctx, "stats.py", body)

    def run_proof(self, test_source, command=COMMAND):
        test_path = self.write("test_stats.py", test_source)
        snapshot = proof.snapshot_from_checkpoint(self.marks)
        return proof.differential(self.dir, snapshot, command,
                                  [test_path], self.cfg)


# --- easy: the parts --------------------------------------------------------

class EasyTest(ProofBase):
    def test_a_snapshot_records_what_was_there_before(self):
        self.change_source_to(FIXED)
        snapshot = proof.snapshot_from_checkpoint(self.marks)
        key = os.path.join(self.dir, "stats.py")
        self.assertIn(key, snapshot)
        self.assertEqual(snapshot[key].decode(), BUGGY)

    def test_a_file_created_this_turn_is_recorded_as_absent(self):
        self.marks.begin_turn("add")
        files.write(self.ctx, "brand_new.py", "x = 1\n")
        snapshot = proof.snapshot_from_checkpoint(self.marks)
        self.assertIsNone(snapshot[os.path.join(self.dir, "brand_new.py")])

    def test_no_changes_means_an_empty_snapshot(self):
        self.assertEqual(proof.snapshot_from_checkpoint(self.marks), {})

    def test_a_command_can_be_guessed(self):
        os.makedirs(os.path.join(self.dir, "tests"), exist_ok=True)
        self.assertIn("unittest", proof.guess_command(self.dir))

    def test_verdicts_all_have_an_explanation(self):
        for verdict in (proof.PROVEN, proof.VACUOUS, proof.NOT_FIXED,
                        proof.REGRESSION, proof.INCONCLUSIVE):
            self.assertTrue(proof._explain(verdict), verdict)


# --- medium: the four verdicts ----------------------------------------------

class VerdictTest(ProofBase):
    def test_a_real_fix_with_a_test_that_catches_it_is_proven(self):
        self.change_source_to(FIXED)
        outcome = self.run_proof(TEST_CATCHES_THE_BUG)
        self.assertEqual(outcome.verdict, proof.PROVEN, outcome.render())
        self.assertNotEqual(outcome.before_code, 0)
        self.assertEqual(outcome.after_code, 0)
        self.assertTrue(outcome.proven)

    def test_a_test_that_passes_on_the_broken_code_is_vacuous(self):
        """The one that matters: a green run that proves nothing."""
        self.change_source_to(FIXED)
        outcome = self.run_proof(TEST_MISSES_THE_BUG)
        self.assertEqual(outcome.verdict, proof.VACUOUS, outcome.render())
        self.assertFalse(outcome.proven)
        self.assertIn("proves nothing", outcome.render())

    def test_a_change_that_does_not_fix_it_is_not_fixed(self):
        self.change_source_to(BUGGY.replace("sum(numbers)", "sum(numbers) "))
        outcome = self.run_proof(TEST_CATCHES_THE_BUG)
        self.assertEqual(outcome.verdict, proof.NOT_FIXED, outcome.render())

    def test_a_change_that_breaks_a_passing_test_is_a_regression(self):
        self.change_source_to(BROKEN_DIFFERENTLY)
        outcome = self.run_proof(TEST_MISSES_THE_BUG)
        self.assertEqual(outcome.verdict, proof.REGRESSION, outcome.render())

    def test_a_mixed_test_file_still_resolves_to_proven(self):
        self.change_source_to(FIXED)
        outcome = self.run_proof(TEST_BOTH)
        self.assertEqual(outcome.verdict, proof.PROVEN, outcome.render())

    def test_the_test_file_is_not_rolled_back(self):
        """Otherwise the before-run would have no test to execute."""
        self.change_source_to(FIXED)
        outcome = self.run_proof(TEST_CATCHES_THE_BUG)
        self.assertNotIn("test_stats", outcome.note or "")
        self.assertEqual(outcome.verdict, proof.PROVEN)

    def test_an_import_error_on_the_old_code_is_inconclusive_not_proven(self):
        """A missing module reads as 'failed'; that is not a demonstration."""
        self.marks.begin_turn("add a helper and a test for it")
        files.write(self.ctx, "helpers.py",
                    'def shout(text):\n    return text.upper()\n')
        outcome = self.run_proof(TEST_IMPORTS_SOMETHING_NEW)
        self.assertEqual(outcome.verdict, proof.INCONCLUSIVE, outcome.render())
        self.assertIn("never reached the test", outcome.render())

    def test_the_original_project_is_untouched_by_the_check(self):
        """The rollback happens in a copy; the real tree must not move."""
        self.change_source_to(FIXED)
        test_path = self.write("test_stats.py", TEST_CATCHES_THE_BUG)
        before = sorted(os.listdir(self.dir))

        snapshot = proof.snapshot_from_checkpoint(self.marks)
        proof.differential(self.dir, snapshot, COMMAND, [test_path], self.cfg)

        self.assertEqual(sorted(os.listdir(self.dir)), before)
        with open(os.path.join(self.dir, "stats.py"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), FIXED,
                             "the check rolled back the real project")


# --- medium: the tool -------------------------------------------------------

class ToolTest(ProofBase):
    def test_it_refuses_when_nothing_has_changed(self):
        result = prove_tool.prove(self.ctx, command=COMMAND)
        self.assertTrue(result.error)
        self.assertIn("nothing to prove", result.content)

    def test_a_turn_that_does_not_exist_says_which_ones_do(self):
        """A guessed turn number used to be reported as "nothing changed"."""
        self.change_source_to(FIXED)
        result = prove_tool.prove(self.ctx, command=COMMAND, turn=0)
        self.assertTrue(result.error)
        self.assertIn("no turn 0", result.content)
        self.assertIn("Turns with recorded changes", result.content)

    def test_it_refuses_without_checkpoints(self):
        ctx = tools.Context(self.dir, self.cfg, permit=lambda *a, **k: True)
        result = prove_tool.prove(ctx, command=COMMAND)
        self.assertTrue(result.error)
        self.assertIn("checkpoints", result.content)

    def test_a_missing_test_file_is_reported(self):
        self.change_source_to(FIXED)
        result = prove_tool.prove(self.ctx, command=COMMAND,
                                  test_files=["no_such_test.py"])
        self.assertTrue(result.error)
        self.assertIn("do not exist", result.content)

    def test_a_proven_fix_comes_back_as_a_success(self):
        self.change_source_to(FIXED)
        self.write("test_stats.py", TEST_CATCHES_THE_BUG)
        result = prove_tool.prove(self.ctx, command=COMMAND,
                                  test_files=["test_stats.py"])
        self.assertFalse(result.error, result.content)
        self.assertEqual(result.meta["verdict"], proof.PROVEN)

    def test_a_vacuous_result_comes_back_as_an_error(self):
        """The model must not be able to read VACUOUS as success."""
        self.change_source_to(FIXED)
        self.write("test_stats.py", TEST_MISSES_THE_BUG)
        result = prove_tool.prove(self.ctx, command=COMMAND,
                                  test_files=["test_stats.py"])
        self.assertTrue(result.error)
        self.assertEqual(result.meta["verdict"], proof.VACUOUS)

    def test_a_declined_proof_runs_nothing(self):
        self.change_source_to(FIXED)
        ctx = tools.Context(self.dir, self.cfg, permit=lambda *a, **k: False,
                            checkpoint=self.marks)
        result = prove_tool.prove(ctx, command=COMMAND)
        self.assertTrue(result.error)
        self.assertIn("declined", result.content)

    def test_it_is_registered_and_asks_before_running(self):
        tools.load()
        self.assertIn("prove", tools.REGISTRY)
        self.assertTrue(tools.get("prove").mutating)


# --- complex: end to end ----------------------------------------------------

class EndToEndTest(ProofBase):
    def test_a_multi_file_fix_is_proven(self):
        self.write("api.py", "from stats import average\n\n\n"
                             "def report(rows):\n    return average(rows)\n")
        self.marks.begin_turn("fix across two files")
        files.read(self.ctx, "stats.py")
        files.write(self.ctx, "stats.py", FIXED)
        files.read(self.ctx, "api.py")
        files.write(self.ctx, "api.py",
                    "from stats import average\n\n\n"
                    "def report(rows):\n"
                    "    return round(average(rows), 2)\n")

        outcome = self.run_proof(textwrap.dedent('''\
            import unittest
            from api import report


            class T(unittest.TestCase):
                def test_empty(self):
                    self.assertEqual(report([]), 0)
        '''))
        self.assertEqual(outcome.verdict, proof.PROVEN, outcome.render())
        self.assertIn("stats.py", outcome.note)

    def test_a_second_turn_is_measured_against_its_own_before(self):
        """Each turn has its own baseline; turn two must not see turn one's."""
        self.change_source_to(FIXED)
        self.write("test_stats.py", TEST_CATCHES_THE_BUG)
        first = self.run_proof(TEST_CATCHES_THE_BUG)
        self.assertEqual(first.verdict, proof.PROVEN)

        # A second, cosmetic turn. Against *its* baseline the test already
        # passed, so nothing new was proven.
        self.marks.begin_turn("tidy up")
        files.read(self.ctx, "stats.py")
        files.write(self.ctx, "stats.py", FIXED + "\n\n# tidy\n")
        second = self.run_proof(TEST_CATCHES_THE_BUG)
        self.assertEqual(second.verdict, proof.VACUOUS, second.render())

    def test_an_earlier_turn_can_be_named(self):
        self.change_source_to(FIXED)
        first_turn = self.marks.turns()[0]
        self.marks.begin_turn("something else")
        files.read(self.ctx, "stats.py")
        files.write(self.ctx, "stats.py", FIXED + "\n# note\n")

        snapshot = proof.snapshot_from_checkpoint(self.marks, first_turn)
        self.assertEqual(snapshot[os.path.join(self.dir, "stats.py")].decode(),
                         BUGGY)

    def test_the_prompt_only_demands_proof_when_asked_to(self):
        from ajna import prompt
        cfg = make_cfg()
        cfg["require_proof"] = False
        self.assertNotIn("Proving a fix", prompt.build(self.dir, cfg))
        cfg["require_proof"] = True
        text = prompt.build(self.dir, cfg)
        self.assertIn("Proving a fix", text)
        self.assertIn("VACUOUS", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
