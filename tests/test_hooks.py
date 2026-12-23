"""Tests for project hooks — easy, medium, complex."""

import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import config, hooks, tools     # noqa: E402
from ajna.agent import Agent              # noqa: E402
from ajna.tools import files              # noqa: E402


def make_cfg(**extra):
    cfg = config.load()
    cfg["shell"] = "powershell" if os.name == "nt" else "sh"
    cfg["hooks"] = {}
    cfg.update(extra)
    return cfg


class HookBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cfg = make_cfg()

    def project_hooks(self, mapping):
        directory = os.path.join(self.dir, ".ajna")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "config.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"hooks": mapping}, fh)

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        return path


# --- easy -------------------------------------------------------------------

class EasyTest(HookBase):
    def test_no_hooks_configured_means_no_work(self):
        self.assertEqual(hooks.load(self.dir, self.cfg), {})

    def test_a_project_file_is_picked_up(self):
        self.project_hooks({"after_edit": ["echo hi"]})
        self.assertEqual(hooks.load(self.dir, self.cfg),
                         {"after_edit": ["echo hi"]})

    def test_global_and_project_hooks_both_run_project_last(self):
        self.cfg["hooks"] = {"after_edit": ["echo global"]}
        self.project_hooks({"after_edit": ["echo project"]})
        loaded = hooks.load(self.dir, self.cfg)
        self.assertEqual(loaded["after_edit"], ["echo global", "echo project"])

    def test_an_unknown_event_is_ignored(self):
        self.project_hooks({"after_lunch": ["echo hi"]})
        self.assertNotIn("after_lunch", hooks.load(self.dir, self.cfg))

    def test_a_corrupt_project_config_does_not_break_startup(self):
        os.makedirs(os.path.join(self.dir, ".ajna"), exist_ok=True)
        with open(os.path.join(self.dir, ".ajna", "config.json"), "w") as fh:
            fh.write("{not json")
        self.assertEqual(hooks.load(self.dir, self.cfg), {})

    def test_a_passing_hook_reports_nothing(self):
        loaded = {"after_edit": ["python -c \"pass\""]}
        self.assertEqual(hooks.run("after_edit", loaded, self.dir, self.cfg), "")


# --- medium -----------------------------------------------------------------

class MediumTest(HookBase):
    def test_a_failing_hook_reports_its_output(self):
        loaded = {"after_edit": [
            "python -c \"import sys; print('lint: line too long'); sys.exit(1)\""]}
        report = hooks.run("after_edit", loaded, self.dir, self.cfg)
        self.assertIn("after_edit", report)
        self.assertIn("lint: line too long", report)

    def test_the_file_placeholder_is_substituted(self):
        loaded = {"after_edit": ["python -c \"import sys; print(sys.argv[1]); "
                                 "sys.exit(1)\" {file}"]}
        report = hooks.run("after_edit", loaded, self.dir, self.cfg,
                           file="app.py")
        self.assertIn("app.py", report)

    def test_the_files_placeholder_lists_everything_touched(self):
        loaded = {"after_turn": ["python -c \"import sys; "
                                 "print(' '.join(sys.argv[1:])); sys.exit(1)\" {files}"]}
        report = hooks.run("after_turn", loaded, self.dir, self.cfg,
                           files=["a.py", "b.py"])
        self.assertIn("a.py", report)
        self.assertIn("b.py", report)

    def test_several_hooks_all_run_and_all_report(self):
        loaded = {"after_edit": [
            "python -c \"import sys; print('first'); sys.exit(1)\"",
            "python -c \"import sys; print('second'); sys.exit(1)\"",
        ]}
        report = hooks.run("after_edit", loaded, self.dir, self.cfg)
        self.assertIn("first", report)
        self.assertIn("second", report)

    def test_a_dangerous_hook_is_refused_like_any_command(self):
        loaded = {"after_edit": ["rm -rf /"]}
        report = hooks.run("after_edit", loaded, self.dir, self.cfg)
        self.assertIn("refused", report)

    def test_a_declined_hook_is_reported_not_run(self):
        loaded = {"after_edit": ["python -c \"pass\""]}
        report = hooks.run("after_edit", loaded, self.dir, self.cfg,
                           permit=lambda *a, **k: False)
        self.assertIn("declined", report)

    def test_a_hanging_hook_is_stopped(self):
        loaded = {"after_edit": ["python -c \"import time; time.sleep(600)\""]}
        saved = hooks.HOOK_TIMEOUT
        hooks.HOOK_TIMEOUT = 3
        try:
            report = hooks.run("after_edit", loaded, self.dir, self.cfg)
        finally:
            hooks.HOOK_TIMEOUT = saved
        self.assertIn("timed out", report)


# --- complex ----------------------------------------------------------------

class ComplexTest(HookBase):
    """A hook enforcing a rule the model cannot skip."""

    class FakeClient:
        usage = {"in": 0, "out": 0, "requests": 0}

        def stream(self, messages, tools=None, model=None, cancel=None,
                   temperature=None, max_tokens=None):
            yield ("text", "done")

    def test_a_failing_after_edit_hook_turns_the_edit_into_an_error(self):
        """The model must see the lint failure, not a clean success."""
        self.project_hooks({"after_edit": [
            "python -c \"import sys; print('E501 line too long'); sys.exit(1)\""]})
        self.write("app.py", "x = 1\n")

        ctx = tools.Context(self.dir, self.cfg, permit=lambda *a, **k: True)
        agent = Agent(self.cfg, ctx, client=self.FakeClient())
        agent._touched, agent._hooks, agent._checked = [], None, True
        agent._nudged, agent._turn_hooks_fired = 0, False

        files.read(ctx, "app.py")

        class Call:
            name = "edit"
            args = {"path": "app.py", "old": "x = 1", "new": "x = 2"}
            id = "c1"

        result = agent._invoke(Call())
        self.assertTrue(result.error, result.content)
        self.assertIn("E501", result.content)

        # The edit still happened; the hook reports, it does not revert.
        with open(os.path.join(self.dir, "app.py"), encoding="utf-8") as fh:
            self.assertIn("x = 2", fh.read())

    def test_a_passing_hook_leaves_the_edit_clean(self):
        self.project_hooks({"after_edit": ["python -c \"pass\""]})
        self.write("app.py", "x = 1\n")

        ctx = tools.Context(self.dir, self.cfg, permit=lambda *a, **k: True)
        agent = Agent(self.cfg, ctx, client=self.FakeClient())
        agent._touched, agent._hooks, agent._checked = [], None, True
        agent._nudged, agent._turn_hooks_fired = 0, False
        files.read(ctx, "app.py")

        class Call:
            name = "edit"
            args = {"path": "app.py", "old": "x = 1", "new": "x = 2"}
            id = "c1"

        result = agent._invoke(Call())
        self.assertFalse(result.error, result.content)
        self.assertNotIn("hook", result.content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
