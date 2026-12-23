"""Tests that pass without checking anything.

A green test run is the evidence everything else rests on, so a test that
cannot fail is worse than no test: it removes the question rather than
answering it. These are not style opinions — each pattern here is a test that
passes on broken code, decided by reading the syntax tree, with no judgement
about what the test was trying to do.

The one that started this was written by an agent building a URL shortener:

    try:
        urllib.request.urlopen(req)
    except urllib.error.HTTPError as e:
        self.assertEqual(e.code, 302)
        self.assertEqual(e.headers['Location'], url)

`urlopen` follows a 302 rather than raising on it, so the handler never runs
and neither does a single assertion. The test passed. It happened to fail on
the machine it was written on, for an unrelated reason — the redirect target
was blocked — and that accident is the only thing that revealed it.
"""

import ast
import os

ASSERT_PREFIX = "assert"
# Context managers that make a test meaningful without a visible assertion.
RAISE_HELPERS = {"assertRaises", "assertRaisesRegex", "assertWarns",
                 "assertWarnsRegex", "assertLogs", "assertNoLogs", "raises",
                 "warns", "deprecated_call"}
BROAD = {"Exception", "BaseException", "AssertionError"}

# The second check, kept behind a switch until it earns its place. It
# cannot see through a helper that does the asserting, and a check that
# cries wolf on a good test gets ignored along with everything else it
# says. `unreachable_assertions` has no such weakness and is always on.
_CHECK_NO_ASSERTIONS = True


class Problem:
    __slots__ = ("kind", "function", "line", "message")

    def __init__(self, kind, function, line, message):
        self.kind = kind
        self.function = function
        self.line = line
        self.message = message


_seen = {}


def _nodes(node):
    """ast.walk, same order, several times faster, remembered per file: each
    rule here walks the same function again."""
    found = _seen.get(id(node))
    if found is None:
        found = [node]
        for item in found:                  # grows while it is read
            for field in item._fields:
                value = getattr(item, field, None)
                if isinstance(value, ast.AST):
                    found.append(value)
                elif isinstance(value, list):
                    found.extend(v for v in value if isinstance(v, ast.AST))
        _seen[id(node)] = found
    return found


def _called(node):
    func = node.func
    return getattr(func, "attr", None) or getattr(func, "id", None) or ""


def _asserting_helpers(tree):
    """Names of functions in this file that assert, directly or through one
    another. A test that hands its result to one is checking it."""
    calls, asserting = {}, set()
    for node in _nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inside = _nodes(node)
            if any(_is_assertion(n) for n in inside) or _uses_raise_helper(node):
                asserting.add(node.name)
            calls.setdefault(node.name, set()).update(_called(n) for n in inside if isinstance(n, ast.Call))
    while True:
        more = {name for name, used in calls.items() if used & asserting} - asserting
        if not more:
            return asserting
        asserting |= more


def is_test_file(path):
    name = os.path.basename(path).lower()
    if not name.endswith(".py"):
        return False
    if name.startswith("test_") or name.endswith("_test.py") or name == "tests.py":
        return True
    parts = {p.lower() for p in os.path.normpath(path).split(os.sep)}
    return bool(parts & {"tests", "test"})


def _raises_assertion(node):
    """`raise AssertionError(...)`: fail(), spelled out."""
    if not isinstance(node, ast.Raise) or node.exc is None:
        return False
    exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
    return getattr(exc, "id", "") == "AssertionError"


def _is_fixture(function):
    """A pytest fixture may be called test_something; it is not a test."""
    return any("fixture" in (getattr(d, "attr", "") or getattr(d, "id", ""))
               for deco in function.decorator_list for d in _nodes(deco))


def _is_assertion(node):
    """An assert statement, or a call to something named assertSomething."""
    if isinstance(node, ast.Assert) or _raises_assertion(node):
        return True
    if not isinstance(node, ast.Call):
        return False
    name = node.func.attr if isinstance(node.func, ast.Attribute) else (
        node.func.id if isinstance(node.func, ast.Name) else "")
    if name in RAISE_HELPERS:
        return False        # counted separately; they are their own check
    return name.lstrip("_").startswith(ASSERT_PREFIX) or name in ("fail", "failIf")


def _is_failure_call(node):
    """`self.fail(...)`, `pytest.fail(...)` — a deliberate "should not be here"."""
    if _raises_assertion(node):
        return True
    if not isinstance(node, ast.Call):
        return False
    name = (node.func.attr if isinstance(node.func, ast.Attribute)
            else node.func.id if isinstance(node.func, ast.Name) else "")
    return name in ("fail", "failIf")


def _is_value_assertion(node):
    """An assertion about a value, as opposed to a bare failure.

    `self.fail()` inside a handler is the correct way to say "this must not
    raise", so it is not what makes a handler suspicious. `assertEqual` is.
    """
    return _is_assertion(node) and not _is_failure_call(node)


def _forces_the_exception(node):
    """Does this try/except make the exception compulsory?

    Two forms do: a `fail()` as the last thing in the try body, and an `else`
    clause that fails. Either way, not raising is itself a test failure, so
    the handler is reachable by construction.
    """
    if node.body and _ends_in_failure(node.body[-1]):
        return True
    for statement in node.orelse:
        for child in _nodes(statement):
            if _is_failure_call(child) or _is_assertion(child):
                return True
    return False


def _ends_in_failure(statement):
    """Does this statement fail outright if control reaches it?

    Looking only at a bare `fail()` missed the common shape:

        try:
            with urlopen(request) as response:
                self.fail("that should not have worked")
        except HTTPError as exc:
            self.assertEqual(exc.code, 413)

    The `fail()` is inside a `with`, so the last statement of the try body is
    a `With` node and the rule did not see it. The handler is plainly
    reachable, and the test was flagged as vacuous.

    Descending is only safe through statements whose body always runs. A
    `with` qualifies. An `if` does not -- `if x: self.fail()` fails
    conditionally, and treating that as compulsory would blind the check to
    the exact pattern it exists to catch.
    """
    if _raises_assertion(statement):
        return True
    if isinstance(statement, ast.Expr):
        return _is_failure_call(statement.value)
    if isinstance(statement, (ast.With, ast.AsyncWith)):
        return bool(statement.body) and _ends_in_failure(statement.body[-1])
    return False


PIPE_READS = {"readline", "read", "readlines", "recv", "accept"}
PIPES = {"stdout", "stderr", "stdin"}


def _read_is_handed_to_a_bounded_thread(function):
    """Is every pipe read here off the main thread, behind a bounded join?

    Both halves are required. A thread alone does not help if the test then
    joins it without a timeout — that blocks exactly as long as the read
    would have. So this looks for a `Thread(...)` and a `join(...)` that was
    given an argument, and only then steps aside.
    """
    threads = set()
    for node in _nodes(function):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        call = node.value.func
        name = call.attr if isinstance(call, ast.Attribute) else \
            getattr(call, "id", None)
        if name != "Thread":
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                threads.add(target.id)
    if not threads:
        return False

    # The join has to be on one of those threads. `"\n".join(lines)` and
    # `os.path.join(a, b)` are calls named join with arguments too, and
    # accepting them would exempt most of the suite by accident.
    for node in _nodes(function):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Attribute) or node.func.attr != "join":
            continue
        owner = node.func.value
        if not isinstance(owner, ast.Name) or owner.id not in threads:
            continue
        if node.args or node.keywords:
            return True
    return False


def _blocking_pipe_reads(function):
    """Reads on a subprocess pipe, which have no timeout and never will.

    The hang that prompted this looked careful:

        start = time.time()
        while True:
            line = self.server.stdout.readline()
            ...
            if time.time() - start > 5:
                self.fail("server did not start")

    There is a deadline, and it is unreachable. `readline()` on a pipe blocks
    until a line arrives or the process exits; a server that starts silently
    and stays up satisfies neither, so the loop never gets back to the clock.
    The whole suite stops, and a suite that never finishes reports nothing at
    all — worse than one that fails.

    Only pipes are flagged. Reading a file cannot block like this, so the
    check looks specifically for a read on something's `.stdout`/`.stderr`.

    One shape is exempt, because it is the fix rather than the bug: the read
    handed to a thread whose `join` carries a timeout. The thread may block
    for ever and the test still moves on. Without this exemption the check
    flags the remedy it recommends, which is how a good rule teaches people
    to ignore it — found when a test written for `orphans.py` did exactly
    that.
    """
    if _read_is_handed_to_a_bounded_thread(function):
        return []

    problems = []
    for node in _nodes(function):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in PIPE_READS:
            continue
        target = node.func.value
        if not (isinstance(target, ast.Attribute) and target.attr in PIPES):
            continue
        problems.append(Problem(
            "blocking_pipe_read", function.name, node.lineno,
            "line %d in %s() reads from a subprocess pipe. A pipe read has no "
            "timeout, so if the process prints nothing and does not exit, this "
            "blocks for ever and the whole suite stops — any deadline further "
            "down the loop is never reached. Poll for what you need instead: "
            "wait on the port, or have the process write to a file you can "
            "check." % (node.lineno, function.name)))
    return problems


def _delegates(function, helpers=frozenset()):
    """Does this test hand its checking to a helper?

    `self.check_clean(...)` asserts as surely as `self.assertEqual(...)` does,
    and there is no way from here to tell the two apart. So a test that calls
    any method on itself is left alone. This costs recall — a helper that
    checks nothing is missed — and buys precision, which is the trade a check
    like this has to make: one false alarm on a good test and people stop
    reading the output.
    """
    for node in _nodes(function):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            value = node.func.value
            if isinstance(value, ast.Name) and value.id in ("self", "cls"):
                return True
        # A helper in this file that asserts, or an imported one that by its
        # name exists to check (`check_estimator`, `verify_response`).
        if isinstance(node, ast.Call):
            name = _called(node)
            if name in helpers or name.lstrip("_").split("_")[0] in ("check", "verify", "validate", "expect"):
                return True
    return False


def _uses_raise_helper(node):
    for child in _nodes(node):
        if isinstance(child, ast.Call):
            name = (child.func.attr if isinstance(child.func, ast.Attribute)
                    else child.func.id if isinstance(child.func, ast.Name) else "")
            if name in RAISE_HELPERS:
                return True
    return False


def _handler_bodies(function):
    """Every node that sits inside an `except` handler within this function."""
    inside = set()
    for node in _nodes(function):
        if isinstance(node, ast.ExceptHandler):
            for child in node.body:
                for descendant in _nodes(child):
                    inside.add(id(descendant))
    return inside


def _catches_broadly(handler):
    """A handler that would swallow the AssertionError a test raises."""
    if handler.type is None:
        return True         # bare except
    names = []
    target = handler.type
    if isinstance(target, ast.Tuple):
        candidates = target.elts
    else:
        candidates = [target]
    for candidate in candidates:
        if isinstance(candidate, ast.Name):
            names.append(candidate.id)
        elif isinstance(candidate, ast.Attribute):
            names.append(candidate.attr)
    return any(name in BROAD for name in names)


def check_source(source, path=""):
    """Every way this file's tests could pass without checking anything."""
    try:
        tree = ast.parse(source, filename=path or "<test>")
    except (SyntaxError, ValueError, RecursionError):
        return []
    _seen.clear()
    _link_tries(tree)
    helpers = _asserting_helpers(tree)

    problems = []
    for node in _nodes(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name.startswith("test") and not _is_fixture(node):
            problems.extend(_check_function(node, helpers))
        else:
            # A helper is where setup lives, and a hang in setUp or in a
            # start_server() takes the suite down just as surely. The
            # assertion checks only make sense on a test; this one does not.
            problems.extend(_blocking_pipe_reads(node))
    _seen.clear()                           # keyed by id(): only valid while the tree lives
    return problems


def _check_function(function, helpers=frozenset()):
    """The rule, arrived at by getting it wrong twice.

    First attempt: flag a test whose assertions are *all* inside `except`.
    That missed the case it was written for, because the real test also had
    assertions outside the handler — only the ones about the exception were
    unreachable.

    Second problem: `self.fail()` inside a handler is the *correct* way to say
    "this must not raise", and counting it as an assertion flagged a good test.

    So the rule is narrower and exact: a handler that checks *values* is
    unreachable unless something forces the exception to happen. `assertRaises`
    forces it. A `fail()` at the end of the `try`, or an `else` that fails,
    forces it. Nothing else does.
    """
    problems = []
    in_handler = _handler_bodies(function)

    for node in _nodes(function):
        if not isinstance(node, ast.Try):
            continue
        if _forces_the_exception(node):
            continue
        for handler in node.handlers:
            checks = [child for statement in handler.body
                      for child in _nodes(statement)
                      if _is_value_assertion(child)]
            if checks:
                problems.append(Problem(
                    "unreachable_assertions", function.name, checks[0].lineno,
                    "the assertions at line %d in %s() only run if the call "
                    "above raises. Nothing makes it raise, so if it succeeds "
                    "the test passes having checked none of them. Use "
                    "`with self.assertRaises(...)`, or call self.fail() at the "
                    "end of the try block."
                    % (checks[0].lineno, function.name)))

    problems.extend(_blocking_pipe_reads(function))

    if _CHECK_NO_ASSERTIONS:
        assertions = [n for n in _nodes(function) if _is_assertion(n)]
        if (not assertions and not _uses_raise_helper(function)
                and not _delegates(function, helpers)):
            problems.append(Problem(
                "no_assertions", function.name, function.lineno,
                "%s() contains no assertion, so it passes as long as nothing "
                "raises. It runs code without checking anything about the "
                "result." % function.name))

    # A handler that catches the AssertionError the assertions themselves
    # raise turns a failing test green.
    for node in _nodes(function):
        if not isinstance(node, ast.ExceptHandler) or not _catches_broadly(node):
            continue
        guarded = getattr(node, "parent_try", None)
        body = guarded.body if guarded else []
        if any(_is_assertion(child)
               for statement in body for child in _nodes(statement)):
            problems.append(Problem(
                "swallows_assertion_errors", function.name, node.lineno,
                "the `except` at line %d in %s() catches the AssertionError "
                "its own assertions raise, so a failing check passes silently. "
                "Catch the specific exception the code under test raises."
                % (node.lineno, function.name)))
    return problems


def _link_tries(tree):
    """Give each handler a reference to its try, which ast does not."""
    for node in _nodes(tree):
        if isinstance(node, ast.Try):
            for handler in node.handlers:
                handler.parent_try = node


def check_file(path, source=None):
    """Check one file, reading it if the source is not already to hand."""
    if source is None:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                source = fh.read()
        except OSError:
            return []
    return check_source(source, path)


def report(problems, path=""):
    """The message that goes back in the tool result."""
    if not problems:
        return ""
    name = os.path.basename(path) if path else "this file"
    lines = ["This test cannot fail, so it is not evidence of anything:"]
    for problem in problems[:6]:
        lines.append("  %s:%d  %s" % (name, problem.line, problem.message))
    if len(problems) > 6:
        lines.append("  … and %d more" % (len(problems) - 6))
    return "\n".join(lines)
