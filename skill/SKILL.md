---
name: ajna-code-check
description: Checks code changes with evidence instead of trust. Use after editing code, before saying a task is done, and before a commit or pull request, to find files that do not parse, missing imports, tests that cannot fail, leaked credentials, and which tests a change can break.
summary: Four read-only checks an agent runs on its own work before calling it done.
version: 1.0.0
license: MIT
tags: [code-quality, testing, security, python, review]
keywords: [verify changes, syntax check, missing imports, weak tests, affected tests, secret scan, pre-commit]
use_cases:
  - Check a change before reporting it as finished
  - Run only the tests a change can break
  - Catch an API key before it is committed
  - Find tests that pass whatever the code does
---

# Ajna code check

"Done" is a claim. These four scripts turn it into something you can show.
They read files and print findings: they never run the project, change a file,
install anything or use the network. They need Python 3.8 or newer and nothing
else.

## When to use it

- After a change to more than one file, and always before saying work is done.
- Before a commit or pull request.
- When the user asks whether a change is safe, which tests to run, or whether
  the tests are any good.

Skip it for a question that changes no code.

## The checks

Each script is self-contained. Pass the project folder as an absolute path.
Add `--json` for machine-readable output.

### 1. What is visibly broken

```
python scripts/check_project.py /path/to/project
```

Files that do not parse (Python, JSON, TOML, XML, notebooks), leftover merge
conflict markers, Python imports that are not installed, JavaScript imports
missing from package.json, forgotten debugger calls.

"Not installed" means in the Python running the script. If the project has its
own virtual environment, run the script with that environment's Python.

### 2. Which tests to run

```
python scripts/affected_tests.py /path/to/project src/app/models.py src/app/api.py
```

Follows Python imports from the changed files to the tests that reach them,
including `src/` layouts and `conftest.py`. Get the changed files from
`git diff --name-only HEAD` plus any new files. Then run the tests it lists.

If it says no test reaches a file, tell the user: nothing would catch a
mistake there. If it lists the whole suite, it says why it could not narrow it.

### 3. Tests that cannot fail

```
python scripts/weak_tests.py /path/to/project
```

Python tests with no assertion, or whose assertions sit where they never run.
A green result from such a test is not evidence. Fix it, or say so.

### 4. Leaked credentials

```
python scripts/find_secrets.py /path/to/project
```

Provider keys, tokens, private keys, passwords in connection strings. Values
are masked. Keep them masked: name the file and line, not the value. If a real
key was ever committed or shared, tell the user to replace it, because deleting
it from the file does not make it safe.

## How to work with the results

1. Run check 1. Fix what the change broke, then run it again.
2. Run check 2 and then the tests it lists, with the project's own test runner.
3. If the change added or edited tests, run check 3.
4. Before a commit, run check 4.
5. Report what ran and what it found, for example: "18 of 50 test files were
   affected; all 18 pass; no secrets; `setup.cfg` was already broken before this
   change". Separate problems this change caused from ones that were there
   before, and do not fix old ones without asking.

Exit codes: 0 nothing found, 1 something found, 2 wrong usage.
`affected_tests.py` returns 0 whenever it can answer.

## Limits

- A clean result means reading found nothing. It does not prove the code works;
  only running the tests does that.
- Checks 2 and 3 are for Python. Check 1 covers JavaScript and TypeScript
  imports but not their syntax.
- Check 4 recognises known key formats and random-looking values. It can miss an
  unusual secret and can flag a harmless one, so look at each line.
