"""Build the ajna-code-check agent skill from ajna's own source.

    python scripts/build_skill.py            writes dist-skill/ajna-code-check.zip

A skill marketplace runs each script by itself, so a script cannot import
ajna or another script. Rather than keep a second copy of the checks, this
lifts the functions they need out of the modules here and adds a small command
line. tests/test_skill.py runs the result against ajna's own answers.
"""

import ast
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "ajna-code-check"


def short_docstrings(source):
    """First paragraph only. The history of each rule lives in ajna's source;
    whoever reads the skill needs what the function does."""
    lines = source.split("\n")
    for node in sorted((n for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.FunctionDef, ast.ClassDef))),
                       key=lambda n: -n.lineno):
        doc = node.body[0]
        if ast.get_docstring(node) and "\n\n" in doc.value.value:
            pad = " " * doc.col_offset
            first = [l.strip() for l in doc.value.value.split("\n\n")[0].strip().split("\n")]
            text = pad + '"""' + ("\n" + pad).join(first) + '"""'
            lines[doc.lineno - 1:doc.end_lineno] = text.split("\n")
    return "\n".join(lines)


def pieces(path, wanted=None):
    """Top-level statements of a module as text, with the comments above them.
    `wanted` limits it to those names; imports and the docstring are left out."""
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        source = fh.read()
    lines = source.split("\n")
    out, seen = [], set()
    for node in ast.parse(source).body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        names = {getattr(node, "name", None)}
        if isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
        if wanted is not None and not names & set(wanted):
            continue
        seen |= names
        start = node.lineno - 1
        for d in getattr(node, "decorator_list", []):
            start = min(start, d.lineno - 1)
        while start and lines[start - 1].startswith("#") and "---" not in lines[start - 1]:
            start -= 1
        out.append("\n".join(lines[start:node.end_lineno]))
    missing = set(wanted or ()) - seen
    if missing:
        raise SystemExit("%s no longer has: %s" % (path, ", ".join(sorted(missing))))
    return short_docstrings("\n\n\n".join(out))


ARGS = '''

def arguments(argv):
    """(project folder, other arguments, want json). Exits with 2 on bad use."""
    if "-h" in argv or "--help" in argv:
        print(__doc__.strip())
        sys.exit(0)
    as_json = "--json" in argv
    rest = [a for a in argv if a != "--json"]
    unknown = [a for a in rest if a.startswith("-")]
    root = os.path.abspath(rest[0]) if rest else os.getcwd()
    if unknown or not os.path.exists(root):
        print("unknown option " + unknown[0] if unknown else "no such path: " + root, file=sys.stderr)
        sys.exit(2)
    return root, rest[1:], as_json


def finish(found, clean, as_json):
    """Print findings and exit: 0 nothing found, 1 something found."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if as_json:
        print(json.dumps(found, indent=2, ensure_ascii=False))
    elif not found:
        print(clean)
    else:
        for f in found:
            print("%s:%s  %s" % (f["file"], f["line"], f["message"]))
    sys.exit(1 if found else 0)


def shown(path, root):
    base = root if os.path.isdir(root) else os.path.dirname(root)
    return os.path.relpath(path, base).replace(os.sep, "/")
'''


def script(doc, imports, parts, main):
    text = '"""%s"""\n\n%s\n\n' % (doc.strip() + "\n", "\n".join("import " + i for i in imports))
    text += "\n\n\n".join(p.strip("\n") for p in parts + [ARGS, main]) + "\n"
    ast.parse(text)
    return text


STATIC = "ajna/tools/staticcheck.py"


def scripts():
    walk = [pieces("ajna/tools/__init__.py", ["SKIP_DIRS"]),
            pieces(STATIC, ["MAX_FILES", "MAX_BYTES", "_walk", "_read"])]
    check = script('''
Find what is visibly broken in a project, without running any of it.

    check_project.py [folder or file] [--json]

Reports files that do not parse (Python, JSON, TOML, XML, notebooks), merge
conflict markers left behind, Python imports that are not installed here,
JavaScript imports missing from package.json, and forgotten debugger calls.
Only reads files. Exit code: 0 clean, 1 problems found, 2 bad usage.
''', ["ast", "json", "os", "re", "sys"], walk + [
        pieces("ajna/repair.py", ["validate_syntax"]),
        pieces(STATIC, ["PIP_NAMES", "NODE_BUILTINS", "_JS_IMPORT", "_stdlib", "_local_modules",
                        "_VERSION_TESTS", "_guarded_imports", "_python_problems", "_package_json", "_js_problems",
                        "_CONFLICT", "CHECKED_EXT", "scan_project"])], '''
def main():
    target, _rest, as_json = arguments(sys.argv[1:])
    root = target if os.path.isdir(target) else os.path.dirname(target)
    found, scanned = scan_project(target, root)
    finish([{"file": shown(path, root), "line": line, "level": level, "message": message}
            for level, path, line, message in found],
           "Checked %d files: nothing broken that reading can show. This does not prove "
           "the code runs correctly." % scanned, as_json)


if __name__ == "__main__":
    main()''')

    secret = script('''
Find credentials before they are committed or shared.

    find_secrets.py [folder or file] [--json]

Looks for cloud and API provider keys, tokens, private keys, passwords in
connection strings, and high-entropy values assigned to names like `token`.
What it finds is masked in the output. Also lists .env files, so you can check
that they are ignored by version control. Only reads files on this machine.
Exit code: 0 clean, 1 something found, 2 bad usage.
''', ["json", "math", "os", "re", "sys"], walk + [
        pieces(STATIC, ["TEXT_EXT", "LOCK_FILES", "SECRET_PATTERNS", "_ASSIGN", "_PLACEHOLDER",
                        "entropy", "mask", "scan_text", "is_env_file", "scan_secrets"])], '''
def main():
    target, _rest, as_json = arguments(sys.argv[1:])
    hits, count = scan_secrets(target)
    found = [{"file": shown(path, target), "line": line, "message": "%s  %s" % (kind, masked)}
             for path, line, kind, masked in hits]
    found += [{"file": shown(path, target), "line": 0,
               "message": "environment file: make sure version control ignores it"}
              for path in _walk(target) if is_env_file(path)]
    finish(found, "No credentials found in %d files." % count, as_json)


if __name__ == "__main__":
    main()''')

    weak = script('''
Find tests that pass whatever the code does.

    weak_tests.py [folder or test file] [--json]

Reads Python test files and reports tests whose assertions can never run (for
example only inside an except block that is not reached), tests with no
assertion at all, and helpers that can hang the whole suite. Decided from the
syntax tree; nothing is run. Exit code: 0 clean, 1 weak tests found, 2 bad usage.
''', ["ast", "json", "os", "sys"], walk + [pieces("ajna/testcheck.py")], '''
def main():
    target, _rest, as_json = arguments(sys.argv[1:])
    found, files = [], 0
    for path in _walk(target):
        if not is_test_file(path) and path != target:
            continue
        files += 1
        for problem in check_file(path):
            found.append({"file": shown(path, target), "line": problem.line,
                          "test": problem.function, "message": problem.message})
    finish(found, "Checked %d test files: every test can fail." % files if files
           else "No Python test files found.", as_json)


if __name__ == "__main__":
    main()''')

    affected = script('''
List the test files a change can break, so you run those instead of all or none.

    affected_tests.py <project folder> <changed file> [more files...] [--json]

Follows Python imports from the changed files to the tests that reach them,
directly or through other modules, including src/ layouts and conftest.py.
When it cannot be sure, it lists every test and says why. Only reads files; it
does not run the tests. Exit code: 0 answered, 2 bad usage.
''', ["ast", "json", "os", "re", "sys"], [pieces("ajna/impact.py")], '''
def main():
    root, changed, as_json = arguments(sys.argv[1:])
    if not changed or not os.path.isdir(root):
        print("usage: affected_tests.py <project folder> <changed file>...", file=sys.stderr)
        sys.exit(2)
    graph = Graph(root).scan()
    tests, reason = graph.tests_for(changed)
    files = sorted(shown(graph.modules[t], root) for t in tests)
    if as_json:
        print(json.dumps({"tests": files, "of": len(graph.tests), "whole_suite_because": reason}, indent=2))
    elif not files:
        print("No test reaches these files. A mistake in them would not be caught: add a test.")
    else:
        print("Run all %d test files: %s." % (len(files), reason) if reason else
              "%d of %d test files can be affected:" % (len(files), len(graph.tests)))
        print("\\n".join("  " + f for f in files))
    sys.exit(0)


if __name__ == "__main__":
    main()''')
    return {"scripts/check_project.py": check, "scripts/find_secrets.py": secret,
            "scripts/weak_tests.py": weak, "scripts/affected_tests.py": affected}


def build(out=None):
    out = out or os.path.join(ROOT, "dist-skill")
    folder = os.path.join(out, NAME)
    files = scripts()
    for name, source in (("SKILL.md", "skill/SKILL.md"), ("LICENSE", "LICENSE")):
        with open(os.path.join(ROOT, source), encoding="utf-8") as fh:
            files[name] = fh.read()
    for name, text in files.items():
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    archive = os.path.join(out, NAME + ".zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files, key=lambda n: (n != "SKILL.md", n)):     # SKILL.md at the root
            zf.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), files[name].encode("utf-8"),
                        zipfile.ZIP_DEFLATED)
    return archive


if __name__ == "__main__":
    path = build(sys.argv[1] if len(sys.argv) > 1 else None)
    print(path)
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            print("  %6d  %s" % (info.file_size, info.filename))
