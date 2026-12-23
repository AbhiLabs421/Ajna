"""Tests for the security auditor — easy, medium, complex.

The claim being tested is not "it finds things". It is that what it reports
was demonstrated, that what it cannot demonstrate is dropped, and that safe
code produces nothing at all. A scanner that cries wolf is worse than none,
so the false-positive tests matter more than the detection ones.
"""

import os
import shutil
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import cyber, cyberproof     # noqa: E402

VULNERABLE = textwrap.dedent('''\
    import hashlib, os, pickle, random, sqlite3, subprocess

    API_TOKEN = "sk_live_9f3a2b7c1d8e4f6a2b9c"
    ROOT = os.path.dirname(os.path.abspath(__file__))


    def ping_host(hostname):
        return subprocess.run("ping -n 1 " + hostname, shell=True,
                              capture_output=True).stdout


    def compute(expression):
        return eval(expression)


    def load_session(blob):
        return pickle.loads(blob)


    def read_upload(filename):
        return open(os.path.join(ROOT, filename), encoding="utf-8").read()


    def find_user(name, connection=None):
        connection = connection or sqlite3.connect(":memory:")
        query = "SELECT * FROM users WHERE name = '%s'" % name
        return connection.execute(query).fetchall()


    def hash_password(password):
        return hashlib.md5(password.encode()).hexdigest()


    def make_reset_token():
        return "".join(random.choice("0123456789abcdef") for _ in range(32))


    def check_admin(user, is_admin):
        assert is_admin, "admin permission required"
        return True


    def verify_token(supplied, expected_token):
        return supplied == expected_token
''')

SAFE = textwrap.dedent('''\
    import ast, hashlib, hmac, json, os, secrets, sqlite3, subprocess

    API_TOKEN = os.environ.get("API_TOKEN", "")
    ROOT = os.path.dirname(os.path.abspath(__file__))


    def ping_host(hostname):
        return subprocess.run(["ping", "-n", "1", hostname],
                              capture_output=True).stdout


    def compute(expression):
        return ast.literal_eval(expression)


    def load_session(blob):
        return json.loads(blob)


    def read_upload(filename):
        resolved = os.path.realpath(os.path.join(ROOT, filename))
        if os.path.commonpath([resolved, ROOT]) != ROOT:
            raise ValueError("outside the upload root")
        return open(resolved, encoding="utf-8").read()


    def find_user(name, connection=None):
        connection = connection or sqlite3.connect(":memory:")
        return connection.execute(
            "SELECT * FROM users WHERE name = ?", (name,)).fetchall()


    def hash_password(password):
        return hashlib.scrypt(password.encode(), salt=b"s", n=16384, r=8, p=1).hex()


    def make_reset_token():
        return secrets.token_hex(16)


    def check_admin(user, is_admin):
        if not is_admin:
            raise PermissionError("admin permission required")
        return True


    def verify_token(supplied, expected_token):
        return hmac.compare_digest(supplied, expected_token)
''')


def project(source, name="app.py"):
    directory = tempfile.mkdtemp()
    with open(os.path.join(directory, name), "w",
              encoding="utf-8", newline="\n") as fh:
        fh.write(source)
    return directory


def kinds(findings):
    return {f.kind for f in findings}


# --- easy: does the detector see it at all ----------------------------------

class DetectionTest(unittest.TestCase):
    def setUp(self):
        self.dir = project(VULNERABLE)
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.found = cyber.scan(self.dir)

    def test_every_planted_class_is_seen(self):
        for kind in ("command_injection", "code_injection", "deserialisation",
                     "path_traversal", "sql_injection", "hardcoded_secret",
                     "weak_hash", "weak_random", "assert_auth", "timing_leak"):
            self.assertIn(kind, kinds(self.found), kind)

    def test_findings_carry_a_location_and_a_cwe(self):
        for finding in self.found:
            self.assertTrue(finding.path.endswith("app.py"))
            self.assertGreater(finding.line, 0)
            self.assertTrue(finding.cwe.startswith("CWE-"))
            self.assertTrue(finding.fix, finding.title)

    def test_findings_know_their_enclosing_function(self):
        by_kind = {f.kind: f for f in self.found}
        self.assertEqual(by_kind["command_injection"].function, "ping_host")
        self.assertEqual(by_kind["code_injection"].function, "compute")

    def test_severities_sort_worst_first(self):
        order = [f.severity for f in self.found]
        ranks = [cyber.SEVERITY_ORDER[s] for s in order]
        self.assertEqual(ranks, sorted(ranks))

    def test_a_file_that_does_not_parse_is_skipped_not_crashed(self):
        self.assertEqual(cyber.scan_file("x.py", "def broken(:\n"), [])

    def test_sql_built_with_percent_formatting_is_caught(self):
        """The oldest way to build a query, and the first version missed it."""
        source = ('def f(name, c):\n'
                  '    return c.execute("SELECT * FROM t WHERE n = \'%s\'" % name)\n')
        self.assertIn("sql_injection", kinds(cyber.scan_file("q.py", source)))

    def test_sql_built_with_an_fstring_is_caught(self):
        source = ('def f(name, c):\n'
                  '    return c.execute(f"SELECT * FROM t WHERE n = {name}")\n')
        self.assertIn("sql_injection", kinds(cyber.scan_file("q.py", source)))


# --- easy: does it stay quiet on safe code ----------------------------------

class NoFalsePositiveTest(unittest.TestCase):
    def test_safe_code_produces_nothing(self):
        directory = project(SAFE)
        self.addCleanup(shutil.rmtree, directory, True)
        self.assertEqual(cyber.scan(directory), [])

    def test_a_literal_shell_command_is_not_flagged(self):
        source = 'import subprocess\ndef f():\n    subprocess.run("ls -l", shell=True)\n'
        self.assertNotIn("command_injection", kinds(cyber.scan_file("a.py", source)))

    def test_a_literal_sql_statement_is_not_flagged(self):
        source = 'def f(c):\n    return c.execute("SELECT * FROM users")\n'
        self.assertNotIn("sql_injection", kinds(cyber.scan_file("a.py", source)))

    def test_placeholder_secrets_are_not_flagged(self):
        for value in ("changeme", "your-api-key-here", "PLACEHOLDER",
                      "${SECRET}", "TODO", "xxxxxxxx"):
            source = 'API_KEY = %r\n' % value
            self.assertNotIn("hardcoded_secret", kinds(cyber.scan_file("a.py", source)),
                             value)

    def test_a_real_looking_secret_is_flagged(self):
        source = 'API_KEY = "sk_live_9f3a2b7c1d8e4f6a"\n'
        self.assertIn("hardcoded_secret", kinds(cyber.scan_file("a.py", source)))

    def test_random_outside_a_secret_context_is_only_medium(self):
        source = 'import random\ndef pick():\n    return random.choice([1, 2])\n'
        found = cyber.scan_file("a.py", source)
        self.assertTrue(all(f.severity in ("medium", "low") for f in found))

    def test_yaml_safe_load_is_not_flagged(self):
        source = 'import yaml\ndef f(t):\n    return yaml.safe_load(t)\n'
        self.assertNotIn("deserialisation", kinds(cyber.scan_file("a.py", source)))


# --- medium: the verdicts ---------------------------------------------------

class VerdictTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = project(VULNERABLE)
        cls.kept, cls.dropped = cyberproof.verify(cyber.scan(cls.dir), cls.dir)
        cls.by_kind = {f.kind: f for f in cls.kept}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_command_injection_is_proven_by_running_it(self):
        finding = self.by_kind.get("command_injection")
        self.assertIsNotNone(finding, "command injection was dropped")
        self.assertEqual(finding.verdict, cyber.PROVEN)
        self.assertIn("PROVEN", finding.proof)

    def test_code_injection_is_proven(self):
        self.assertEqual(self.by_kind["code_injection"].verdict, cyber.PROVEN)

    def test_pickle_deserialisation_is_proven(self):
        self.assertEqual(self.by_kind["deserialisation"].verdict, cyber.PROVEN)

    def test_sql_injection_is_proven_with_real_rows(self):
        finding = self.by_kind["sql_injection"]
        self.assertEqual(finding.verdict, cyber.PROVEN)
        self.assertIn("rows", finding.proof)

    def test_path_traversal_is_proven_by_reading_outside_the_root(self):
        finding = self.by_kind.get("path_traversal")
        self.assertIsNotNone(finding, "a real traversal was dropped")
        self.assertEqual(finding.verdict, cyber.PROVEN)
        self.assertIn("escaped the root", finding.proof)

    def test_inspection_findings_are_labelled_differently(self):
        for kind in ("hardcoded_secret", "weak_hash", "assert_auth",
                     "timing_leak", "weak_random"):
            self.assertEqual(self.by_kind[kind].verdict, cyber.CONFIRMED, kind)

    def test_nothing_that_was_planted_is_dropped(self):
        self.assertEqual(self.dropped, [], [f.title for f in self.dropped])

    def test_the_report_separates_proven_from_confirmed(self):
        text = cyberproof.report(self.kept, self.dropped, self.dir)
        self.assertIn("PROVEN", text)
        self.assertIn("CONFIRMED", text)
        self.assertIn("proven by execution", text)


# --- medium: safe code survives verification too ----------------------------

class SafeCodeVerdictTest(unittest.TestCase):
    def test_hardened_code_yields_no_report_at_all(self):
        directory = project(SAFE)
        self.addCleanup(shutil.rmtree, directory, True)
        kept, dropped = cyberproof.verify(cyber.scan(directory), directory)
        self.assertEqual(kept, [])
        self.assertEqual(dropped, [])

    def test_a_guarded_traversal_is_not_proven(self):
        """The guard is the difference; the shape of the code is identical."""
        source = textwrap.dedent('''\
            import os
            ROOT = os.path.dirname(os.path.abspath(__file__))

            def read_upload(filename):
                resolved = os.path.realpath(os.path.join(ROOT, filename))
                if os.path.commonpath([resolved, ROOT]) != ROOT:
                    raise ValueError("outside")
                return open(resolved, encoding="utf-8").read()
        ''')
        directory = project(source)
        self.addCleanup(shutil.rmtree, directory, True)
        kept, dropped = cyberproof.verify(cyber.scan(directory), directory)
        self.assertEqual([f for f in kept if f.kind == "path_traversal"], [])


# --- complex: the whole audit -----------------------------------------------

class WholeAuditTest(unittest.TestCase):
    def test_a_mixed_project_reports_only_what_it_proved(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        os.makedirs(os.path.join(directory, "safe"))
        os.makedirs(os.path.join(directory, "risky"))
        with open(os.path.join(directory, "safe", "ok.py"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write(SAFE)
        with open(os.path.join(directory, "risky", "bad.py"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write(VULNERABLE)

        kept, dropped = cyberproof.verify(cyber.scan(directory), directory)
        self.assertTrue(kept)
        for finding in kept:
            self.assertIn("risky", finding.path,
                          "reported something in the safe half: %s" % finding.title)

    def test_an_empty_project_is_handled(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        kept, dropped = cyberproof.verify(cyber.scan(directory), directory)
        self.assertEqual((kept, dropped), ([], []))
        self.assertIn("Nothing could be proven",
                      cyberproof.report(kept, dropped, directory))

    def test_a_project_of_only_broken_files_does_not_crash(self):
        directory = project("def broken(:\n    pass\n")
        self.addCleanup(shutil.rmtree, directory, True)
        kept, dropped = cyberproof.verify(cyber.scan(directory), directory)
        self.assertEqual(kept, [])

    def test_proofs_do_not_leak_between_findings(self):
        """One proof's marker must not vouch for the next finding."""
        source = textwrap.dedent('''\
            import subprocess

            def really_vulnerable(host):
                return subprocess.run("ping " + host, shell=True).returncode

            def looks_similar_but_is_safe(host):
                return subprocess.run(["ping", host]).returncode
        ''')
        directory = project(source)
        self.addCleanup(shutil.rmtree, directory, True)
        kept, _ = cyberproof.verify(cyber.scan(directory), directory)
        proven = [f for f in kept if f.verdict == cyber.PROVEN]
        self.assertEqual(len(proven), 1, [f.function for f in proven])
        self.assertEqual(proven[0].function, "really_vulnerable")

    def test_the_sandbox_is_removed_afterwards(self):
        directory = project(VULNERABLE)
        self.addCleanup(shutil.rmtree, directory, True)
        sandbox = cyberproof.Sandbox(directory)
        path = sandbox.path
        self.assertTrue(os.path.isdir(path))
        sandbox.cleanup()
        self.assertFalse(os.path.isdir(path))

    def test_the_original_project_is_never_modified(self):
        directory = project(VULNERABLE)
        self.addCleanup(shutil.rmtree, directory, True)
        before = sorted(os.listdir(directory))
        with open(os.path.join(directory, "app.py"), encoding="utf-8") as fh:
            source_before = fh.read()

        cyberproof.verify(cyber.scan(directory), directory)

        self.assertEqual(sorted(os.listdir(directory)), before)
        with open(os.path.join(directory, "app.py"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), source_before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
