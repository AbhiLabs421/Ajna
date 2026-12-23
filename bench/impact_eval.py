"""Prove the test selector by breaking things on purpose.

`ajna/impact.py` claims that for a changed file it can name the tests that
could possibly break, so you can run three instead of 531. The claim is worth
nothing on inspection, because the failure mode is silent: a selector that
misses a failing test does not waste your time, it hands back a green tick
that means nothing.

So this damages a function on purpose, asks the selector which tests to run,
runs **only those**, and checks they go red.

The distinction that makes the number honest:

  the selected tests fail            -> the selector did its job
  they pass, and so does the suite   -> that function is untested; the
                                        selector missed nothing, the suite
                                        has a hole
  they pass, and the suite fails     -> **the selector lied**, and this is
                                        the only outcome that counts against
                                        it

Most published test-selection tools report the first number and quietly merge
the other two. Separating them is the whole point, and the middle case turns
out to be a free coverage audit nobody asked for.

    python bench/impact_eval.py
    python bench/impact_eval.py --n 30 --seed 3
"""

import argparse
import ast
import os
import random
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import impact                                         # noqa: E402

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
GREY = "\033[90m"
BOLD = "\033[1m"
OFF = "\033[0m"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def functions_in(path):
    """(name, first body line, indent) for every def with a real body."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            source = fh.read()
        tree = ast.parse(source)
    except (OSError, SyntaxError):
        return []
    lines = source.splitlines()
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.body:
            continue
        first = node.body[0]
        # Skip a docstring: mutating it proves nothing.
        body = node.body[1:] if isinstance(first, ast.Expr) and \
            isinstance(getattr(first, "value", None), ast.Constant) and \
            isinstance(first.value.value, str) else node.body
        if not body:
            continue
        line = body[0].lineno
        if line - 1 >= len(lines):
            continue
        indent = len(lines[line - 1]) - len(lines[line - 1].lstrip())
        if indent == 0:
            continue
        out.append((node.name, line, indent))
    return out


def mutate(path, line, indent):
    """Insert a raise at the top of a function body. Returns the original."""
    with open(path, "rb") as fh:
        original = fh.read()
    text = original.decode("utf-8", "replace")
    lines = text.splitlines(True)
    marker = " " * indent + "raise AssertionError('impact_eval mutant')\n"
    lines.insert(line - 1, marker)
    with open(path, "wb") as fh:
        fh.write("".join(lines).encode("utf-8"))
    return original


def restore(path, original):
    with open(path, "wb") as fh:
        fh.write(original)


TESTS_DIR = os.path.join(ROOT, "tests")


def run_tests(modules, timeout):
    """Run these test modules. True if everything passed.

    Run from inside `tests/`, with bare module names. The obvious form,
    `python -m unittest tests.test_packed` from the project root, does not
    work here -- there is no `tests/__init__.py`, so every such run dies on
    import and returns failure.

    That detail is not trivia. The first version of this file used exactly
    that form, every run failed to import, every mutant therefore looked
    "caught", and the harness reported **100% recall** without executing a
    single test. It was 21 test modules in 0.2 seconds that gave it away.
    """
    if not modules:
        return True, 0.0
    bare = sorted(m.rsplit(".", 1)[-1] for m in modules)
    argv = [sys.executable, "-m", "unittest"] + bare
    started = time.time()
    try:
        result = subprocess.run(
            argv, cwd=TESTS_DIR, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            timeout=timeout)
        return result.returncode == 0, time.time() - started
    except subprocess.TimeoutExpired:
        return False, time.time() - started


def candidate_modules(graph):
    """Project modules worth mutating: ajna's own code, not the tests."""
    out = []
    for module, path in sorted(graph.modules.items()):
        if module in graph.tests:
            continue
        if not module.startswith("ajna"):
            continue
        out.append((module, path))
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    graph = impact.Graph(ROOT).scan()
    modules = candidate_modules(graph)

    print("=" * 78)
    print("  %stest selection, proved by mutation%s" % (BOLD, OFF))
    print("  %s%d modules, %d test modules; a mutant that the selected tests "
          "miss%s" % (GREY, len(graph.modules), len(graph.tests), OFF))
    print("  %sis only a selector failure if the whole suite would have caught "
          "it%s" % (GREY, OFF))
    print("=" * 78)

    caught = 0
    uncovered = 0
    missed = []
    selected_total = 0
    time_selected = 0.0

    attempts = 0
    while caught + uncovered + len(missed) < args.n and attempts < args.n * 6:
        attempts += 1
        module, path = rng.choice(modules)
        options = functions_in(path)
        if not options:
            continue
        name, line, indent = rng.choice(options)

        relative = os.path.relpath(path, ROOT)
        tests, reason = graph.tests_for([relative])
        if reason or not tests:
            continue

        # Before trusting a red, prove the green. If the selected tests do
        # not pass on unmutated source, every "caught" below is meaningless
        # -- which is exactly how the first version of this file reported
        # 100% recall while running nothing at all.
        clean, _ = run_tests(tests, args.timeout)
        if not clean:
            print("  %sskip  %s %-38s %s" % (YELLOW, OFF,
                  "%s.%s" % (module.split(".")[-1], name),
                  "selected tests already fail before mutation"))
            continue

        original = mutate(path, line, indent)
        try:
            passed, elapsed = run_tests(tests, args.timeout)
        finally:
            restore(path, original)

        selected_total += len(tests)
        time_selected += elapsed
        label = "%s.%s" % (module.split(".")[-1], name)

        if not passed:
            caught += 1
            print("  %sok    %s %-38s %2d tests  %5.1fs"
                  % (GREEN, OFF, label, len(tests), elapsed))
            continue

        # The selected tests were happy. Would anything have caught it?
        original = mutate(path, line, indent)
        try:
            suite_passed, _ = run_tests(sorted(graph.tests), args.timeout)
        finally:
            restore(path, original)

        if suite_passed:
            uncovered += 1
            print("  %s-     %s %-38s %s"
                  % (GREY, OFF, label,
                     "no test covers this at all" ))
        else:
            missed.append(label)
            print("  %sMISS  %s %-38s %s"
                  % (RED, OFF, label,
                     "the suite catches it, the selection does not"))

    checked = caught + len(missed)
    print("=" * 78)
    if checked:
        recall = caught * 100.0 / checked
        colour = GREEN if not missed else RED
        print("  %sselector recall %.0f%%%s  (%d caught, %d missed, of %d "
              "mutants the suite can see)"
              % (colour, recall, OFF, caught, len(missed), checked))
    print("  %d mutants landed on code no test covers -- a coverage hole, "
          "not a selection failure" % uncovered)
    if caught:
        average = selected_total / float(caught + len(missed) or 1)
        print("  average selection: %.1f of %d test modules, %.1fs per run"
              % (average, len(graph.tests), time_selected / max(1, caught + len(missed))))
    print("=" * 78)
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
