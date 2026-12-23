"""The multi-agent audit, with the agents replaced by a script.

What is tested is the harness: that invented quotes are rejected before a
verifier is paid for, that the budget is a hard limit, that a skeptic's
"rejected" removes a finding, that disagreement downgrades rather than keeps,
that report files are written, and that a fixed bug shows up as fixed.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import hunt          # noqa: E402

APP = '''\
from flask import Flask, request
import sqlite3

app = Flask(__name__)


@app.route("/user")
def user():
    name = request.args.get("name")
    db = sqlite3.connect("app.db")
    return db.execute("SELECT * FROM users WHERE name = '%s'" % name).fetchall()


@app.route("/health")
def health():
    return "ok"
'''

LLM = '''\
import openai

def answer(question, page_text):
    prompt = "Answer using this page: " + page_text + "\\nQ: " + question
    return openai.chat.completions.create(model="x", messages=[{"role": "user", "content": prompt}])
'''


class Script:
    """Stands in for Agent.spawn: answers by label, records every call."""

    def __init__(self, hunters=None, verdicts=None, default_verdict="confirmed"):
        self.hunters = hunters or {}
        self.verdicts = verdicts or []
        self.default_verdict = default_verdict
        self.calls = []

    def __call__(self, task, tools, system, label, max_steps=20):
        self.calls.append((label, tuple(tools)))
        assert set(tools) <= {"read", "ls", "glob", "grep"}, tools
        if label == "recon":
            return "A Flask app with one SQL route and an LLM helper.", 3
        if label.startswith("hunt:"):
            key = label.split(":", 1)[1]
            return "Looked.\n```json\n%s\n```" % json.dumps(self.hunters.get(key, [])), 4
        if isinstance(self.verdicts, dict):
            verdict = next((v for title, v in self.verdicts.items() if title in task),
                           self.default_verdict)
        elif self.verdicts:
            verdict = self.verdicts.pop(0)
        else:
            verdict = self.default_verdict
        return 'Checked.\n```json\n{"verdict": "%s", "reason": "traced it", "severity": "high"}\n```' % verdict, 2


SQLI = {"title": "SQL injection in /user", "severity": "critical", "file": "app.py",
        "line": 11, "evidence": "return db.execute(\"SELECT * FROM users WHERE name = '%s'\" % name).fetchall()",
        "cwe": "CWE-89", "exploit": "name=' OR 1=1 --", "fix": "use ? parameters"}
INVENTED = {"title": "Hardcoded admin password", "severity": "high", "file": "app.py",
            "line": 3, "evidence": "ADMIN_PASSWORD = 'hunter2'"}
PROMPT = {"title": "Page text injected into prompt", "severity": "high", "file": "llm.py",
          "line": 4, "evidence": 'prompt = "Answer using this page: " + page_text'}


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.out_base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(shutil.rmtree, self.out_base, True)
        self.put("app.py", APP)
        self.put("llm.py", LLM)
        self.put("requirements.txt", "flask\nopenai\n")

    def put(self, name, text):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def audit(self, script, profile="standard", budget=None, run=1, static=False):
        out = os.path.join(self.out_base, "run-%d" % run)
        return hunt.Audit(self.root, script, profile=profile, budget=budget,
                          out=out, prove=False, static=static), out


class ReconTest(Base):
    def test_relevant_classes_and_focus_files(self):
        recon = hunt.Recon(self.root).scan()
        relevant = recon.relevant(10)
        self.assertIn("data-isolation", relevant)
        self.assertIn("ai-llm", relevant)
        self.assertNotIn("memory-safety", relevant)
        self.assertEqual(recon.focus("ai-llm")[0], "llm.py")
        self.assertIn("Python", recon.summary())


class GroundingTest(Base):
    def test_a_real_quote_is_kept_and_its_line_corrected(self):
        f = hunt.Finding(dict(SQLI, line=40), "test")
        self.assertEqual(hunt.ground(f, self.root), "")
        self.assertEqual(f.line, 11)

    def test_two_lines_joined_into_one_quote_and_swapped_quotes_are_found(self):
        # Seen from gpt-oss-20b: an if and its body quoted as one line.
        f = hunt.Finding({"file": "app.py", "line": 30,
                          "evidence": "name = request.args.get('name') db = sqlite3.connect('app.db')"},
                         "test")
        self.assertEqual(hunt.ground(f, self.root), "")
        self.assertEqual(f.line, 9)

    def test_a_quote_with_changed_code_is_still_rejected(self):
        f = hunt.Finding({"file": "app.py", "line": 11,
                          "evidence": "db.execute(\"SELECT * FROM users WHERE name = \" + name)"},
                         "test")
        self.assertIn("invented", hunt.ground(f, self.root))

    def test_an_invented_quote_is_rejected(self):
        f = hunt.Finding(INVENTED, "test")
        self.assertIn("invented", hunt.ground(f, self.root))

    def test_paths_outside_the_project_are_refused(self):
        f = hunt.Finding(dict(SQLI, file="../../etc/passwd"), "test")
        self.assertIn("outside", hunt.ground(f, self.root))


class ParseTest(unittest.TestCase):
    def test_fenced_bare_and_wrapped(self):
        self.assertEqual(hunt.parse_json('x ```json\n[{"a": 1}]\n``` y', list), [{"a": 1}])
        self.assertEqual(hunt.parse_json('found: [{"a": 1}] done', list), [{"a": 1}])
        self.assertEqual(hunt.parse_json('{"findings": [{"a": 2}]}', list), [{"a": 2}])
        self.assertEqual(hunt.parse_json('a {"verdict": "rejected"} b', dict), {"verdict": "rejected"})
        self.assertIsNone(hunt.parse_json("no json here", list))


class RunTest(Base):
    def test_full_standard_run(self):
        script = Script(hunters={"data-isolation": [SQLI, INVENTED], "ai-llm": [PROMPT]},
                        verdicts={SQLI["title"]: "confirmed", PROMPT["title"]: "rejected"})
        run, out = self.audit(script)
        doc = run.run()
        titles = {f["title"]: f for f in doc["findings"]}
        self.assertIn("SQL injection in /user", titles)
        self.assertEqual(titles["SQL injection in /user"]["verdict"], "confirmed")
        rejected = {f["title"]: f["reason"] for f in doc["rejected"]}
        self.assertIn("invented", rejected["Hardcoded admin password"])
        self.assertIn("Page text injected into prompt", rejected, "the skeptic said rejected")
        # Exactly one verifier per grounded finding; none for the invented one.
        verifiers = [c for c in script.calls if c[0].startswith("verifier")]
        self.assertEqual(len(verifiers), 2)
        for name in ("findings.json", "coverage-ledger.json", "architecture.md",
                     "REPORT.md", "FINDINGS-DETAIL.md", "NEEDS-VALIDATION.md"):
            self.assertTrue(os.path.isfile(os.path.join(out, name)), name)
        with open(os.path.join(out, "REPORT.md"), encoding="utf-8") as fh:
            report = fh.read()
        self.assertIn("| confirmed | 1 |", report)
        self.assertIn("app.py:11", report)

    def test_duplicates_from_two_hunters_become_one(self):
        script = Script(hunters={"data-isolation": [SQLI, dict(SQLI, line=12, title="same bug")],
                                 "web-auth": [dict(SQLI, title="again")]})
        run, _out = self.audit(script)
        doc = run.run()
        self.assertEqual(len(doc["findings"]), 1)

    def test_the_budget_is_a_hard_limit(self):
        script = Script(hunters={"data-isolation": [SQLI], "ai-llm": [PROMPT]})
        run, _out = self.audit(script, budget=3)
        doc = run.run()
        self.assertLessEqual(len(script.calls), 3)
        self.assertEqual(doc["agent_calls"], len(script.calls))
        for f in doc["findings"]:
            self.assertNotEqual(f["verdict"], "confirmed",
                                "nothing unverified may be reported as confirmed")

    def test_deep_rechecks_and_downgrades_on_disagreement(self):
        script = Script(hunters={"data-isolation": [SQLI]},
                        verdicts=["confirmed", "rejected"])
        run, _out = self.audit(script, profile="deep")
        doc = run.run()
        sql = [f for f in doc["findings"] + doc["rejected"] if f["title"] == SQLI["title"]][0]
        self.assertNotEqual(sql["verdict"], "confirmed")
        waves = {c[0] for c in script.calls if c[0].startswith("hunt:data-isolation")}
        self.assertEqual(len([c for c in script.calls if c[0] == "hunt:data-isolation"]), 2,
                         "deep runs a second wave")
        self.assertTrue(waves)

    def test_a_fixed_bug_is_reported_as_fixed(self):
        run, _out = self.audit(Script(hunters={"data-isolation": [SQLI]}), run=1)
        run.run()
        self.put("app.py", APP.replace(
            "db.execute(\"SELECT * FROM users WHERE name = '%s'\" % name)",
            "db.execute(\"SELECT * FROM users WHERE name = ?\", (name,))"))
        run, _out = self.audit(Script(), run=2)
        doc = run.run()
        self.assertEqual([f["title"] for f in doc["fixed_since_last_run"]], [SQLI["title"]])

    def test_garbage_from_a_hunter_is_survivable(self):
        script = Script(hunters={"data-isolation": ["not a dict", {"file": "app.py"}]})
        run, _out = self.audit(script)
        doc = run.run()
        self.assertEqual(doc["findings"], [])

    def test_static_scanner_seeds_the_hunt(self):
        # The SQL injection is found without any hunter, and a hunter that
        # reports the same line merges into it, adding its exploit.
        script = Script(hunters={"data-isolation": [SQLI]})
        run, _out = self.audit(script, static=True)
        doc = run.run()
        sql = [f for f in doc["findings"] if f["file"] == "app.py"]
        self.assertEqual(len(sql), 1)
        self.assertTrue(sql[0]["source"].startswith("static:sql_injection"))
        self.assertIn("hunter:data-isolation", sql[0]["source"])
        self.assertEqual(sql[0]["exploit"], SQLI["exploit"])

    def test_a_rate_limit_stops_spending_and_says_so(self):
        class Client:
            last_error = None
        client = Client()
        script = Script(hunters={"data-isolation": [SQLI], "ai-llm": [PROMPT]})

        def limited(task, tools, system, label, max_steps=20):
            result = script(task, tools, system, label, max_steps)
            if label.startswith("hunt:"):
                client.last_error = "rate limited: the provider says try again in 11 min"
            return result

        run = hunt.Audit(self.root, limited, out=os.path.join(self.out_base, "run-1"),
                         prove=False, static=False, client=client)
        doc = run.run()
        self.assertEqual(len([c for c in script.calls if c[0].startswith("hunt:")]), 1,
                         "no agent is started after the provider said stop")
        with open(os.path.join(run.out, "REPORT.md"), encoding="utf-8") as fh:
            self.assertIn("Stopped early", fh.read())
        self.assertEqual(doc["findings"], [])

    def test_quick_profile_limits_classes(self):
        script = Script()
        run, _out = self.audit(script, profile="quick")
        run.run()
        hunters = [c for c in script.calls if c[0].startswith("hunt:")]
        self.assertLessEqual(len(hunters), 3)

    def test_default_out_counts_up(self):
        out = hunt.default_out(self.root)
        self.assertTrue(out.endswith(os.path.join(os.path.basename(self.root), "run-1"))
                        or "run-" in out)


if __name__ == "__main__":
    unittest.main()
