# ajna

![PyPI](https://img.shields.io/pypi/v/ajna-cli)
![Python](https://img.shields.io/badge/python-3.8%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![Tests](https://img.shields.io/badge/tests-1211%20passing-brightgreen)

A terminal coding agent in pure Python: **zero third-party packages**, no build
step, no virtualenv, and it starts in about a fifth of a second. Bring a key
for any provider, point it at your own OpenAI-compatible server, or run it
fully local on a free model.

```bash
pip install ajna-cli
ajna --setup
ajna "fix the failing test"
```

**What makes it different is that it checks its own work.** An agent saying
"done" is a claim. Ajna turns the claim into evidence: it reads back every file
it says it wrote, parses every file it changed, runs the tests a change can
actually break, and refuses tests that cannot fail.

## What's in 0.3

37 built-in tools and a set of checks that run without the model deciding to:

| | |
| --- | --- |
| **Proof, not promises** | `prove` runs the tests before and after a fix to show the fix is what made them pass. `/xray` maps which files are risky to touch: how much depends on each one, and how many tests would notice if it broke. Test files that cannot fail (asserts that only run on an exception, and the like) come back as an error. |
| **Everyday work without a shell** | `git` (status, diff, log, blame), `files` (move, copy, delete to a recoverable trash), `check` (syntax and missing imports, nothing run), `secrets` (leaked keys, masked), `calc` (exact math and dates), `convert` (base64, hashes, JSON queries, JWT), `sqlite` (read-only by default), `archive` (zip-slip safe), `sysinfo`. Each replaces a shell command an agent would otherwise need a sandbox to run safely. |
| **Edits code as code** | `outline` shows a file's structure instead of its text, `rename` follows a Python name through imports and scopes, `patch` changes several files or none, `impact` lists the tests a change can break. |
| **Fast and small** | A session starts in ~230 ms and uses ~5 MB above Python. Heavy libraries load only when a tool needs them; PDFs and spreadsheets are read without holding the file several times over. |
| **Fits free tiers** | Only 15 core tools are sent with each request; the rest are listed by name and sent when a task needs them. A request is about 5k tokens instead of 11k, so it fits limits like Groq's 7k tokens a minute. |
| **Excel, Word, PDF, PowerPoint** | `read` opens .pdf, .docx, .xlsx, .pptx, .odt and .ods as text, with no library and no Office installed. `sheet` reads ranges, finds cells and writes real .xlsx files; `doc` picks PDF pages and writes .docx or .pdf from markdown. PDFs locked with no open password (most "secured" bank statements) open too. |
| **Ask your documents** (experimental) | `ajna ask ./contracts "what is the notice period?"` answers from a folder of PDFs, Word files, spreadsheets and notes. Every quote is compared with the file by code, not by the model, and printed from the file with its page and the whole sentence around it. An answer no line backs up is not shown. |
| **PDFs in a fraction of a second** | `ajna pdf report.md` turns markdown, Word, Excel, CSV, HTML or text into a clean PDF, and `ajna pdf invoice.json` makes an invoice, with no model and no library. Invoice totals, discount and tax are worked out in exact decimals; if your own total disagrees, nothing is written. The PDF is read back and any word that went missing is named. Hindi, Arabic and Thai are refused rather than printed wrong; use .docx for those. |
| **A narrated video from a text file** | `ajna video talk.md` makes an MP4 with a presenter who talks, 3D titles, slides, charts and subtitles. Eight drawn presenters (`ajna video avatars` shows them) can share one video, each with its own voice; `--tall` is for phones. The voices are the ones your computer has, and Chrome or Edge does the drawing: no video model, service or download. Tested on Windows; macOS (`say`) and Linux (`espeak-ng`) are written but not yet tried. |
| **A full security audit** | `/audit quick\|standard\|deep` maps the project, sends one read-only hunter per attack class (any language), gives every finding to a skeptic verifier, and writes REPORT.md. Findings that quote code which is not in the file are thrown out before anyone pays to verify them. |
| **Security that proves itself** | `audit` finds vulnerabilities in *your* project and keeps only the ones it can demonstrate by running them. |
| **Code search, offline** | `docs` searches an index of the code installed on this machine (your project, its imports, the stdlib) and returns real signatures, before anything goes to the web. `websearch` and `fetch` are there when it does. |
| **Long-running work** | start a server or watcher in the background, read its output with `job`, stop it later. Processes that outlive the session are tracked, not lost. |
| **Branches, not your checkout** | `--worktree` makes the agent work in a separate git checkout, leaving your files untouched. |
| **Notebooks** | read and edit `.ipynb` files cell by cell, not as raw JSON. |
| **Images without a model** | `imagine`, `restyle` and `recolour` make and change pictures with no image model and no dependency, PNG written by hand. |
| **Runs where nothing else will** | `python package.py bundle` produces a folder that runs on a Windows machine with no Python installed. `ajna --install` puts it on your PATH. |
| **Share without sharing your key** | `/proxy` lends your model to another machine on your network with a token; the other side picks "shared" in setup. |
| **Your language** | `--lang hinglish`, `hindi`, `english` or `auto`. |
| **Hooks and project commands** | commands the project runs automatically, and slash commands a project ships with itself. |

And everything from 0.1: a repair layer that makes small free models like
`gpt-oss:20b` usable, sub-agents, undo, MCP servers, sessions you can resume.

## Demo

ajna reads the code, finds the bug, and fixes it on its own. See it run on a
throwaway sample project; nothing in your own files is touched:

```bash
python scripts/demo.py
```

## Does checking actually help? Measured

Every number below is `gpt-oss:120b` unless stated, with n beside it; a
single run of any agent is noise.

| | before | after |
| --- | --- | --- |
| files actually written (n=6 each arm) | 0 of 42 | 29 of 30 |
| dark mode present (n=6 → n=8) | 5/6 | 8/8 |
| a one-shot run that produced anything (n=4 each arm) | 0/4 | 3/4 |

"Before" is a real failure: asked to build a page, the agent produced a good
one, printed it into the chat, and wrote `save this as index.html`. The folder
was empty, six runs out of six. None of the fix is model cleverness. The
harness reads back what was written and states a fact (*this page has no
viewport tag*) and the model fixes it.

**And the honest half.** Same checks, same n=4, two models:
`gpt-oss:120b` 35/37, `gpt-oss:20b` 18/31. So the claim is "these checks make
a capable model consistent", not "they make any model good".

Run the same measurement on any agent, not just this one:

```bash
python bench/frontend_cases.py --repeat 3 \
    --command "your-agent --cwd {dir} -p {prompt}"
```

## Install

```bash
pip install ajna-cli
```

Or from source, with nothing else to download:

```bash
git clone https://github.com/AbhiLabs421/Ajna.git
cd Ajna
pip install -e .
```

Prefer not to install at all? Run `ajna --install` from the cloned folder, or
add it to your `PATH` yourself and use `ajna.cmd` (Windows) or `ajna.sh`
(macOS/Linux).

## Configure

```bash
ajna --setup
```

Pick a provider from a numbered list, confirm or replace its URL (press Enter
for the provider's own endpoint, or paste your OpenAI-compatible server's
host), say whether that endpoint needs a key at all, then pick a model. Ajna
checks that the model answers and writes `~/.ajna/config.json`. The key is
stored in plain text there, so treat that file as a secret; `AJNA_API_KEY` and
`AJNA_BASE_URL` in the environment override it.

Providers: `ollama` (Ollama Cloud), `ollama-local`, `openai`, `anthropic`,
`groq`, `together`, `openrouter`. Anything OpenAI-compatible works by choosing
`openai` and giving its URL (or `--provider openai --base-url <url>`). Local
servers need no key: answer "n", or pass `--no-key`.

## Use

```bash
ajna                                  # interactive session
ajna "why does the build fail?"       # interactive, with a first prompt
ajna -p "summarise src/parser.py"     # one-shot, prints and exits
git diff | ajna -p "review this"      # reads a piped prompt
```

Useful flags:

| flag | meaning |
| --- | --- |
| `-m, --model` | model for this run |
| `-c, --continue` | resume the last session in this directory |
| `-r, --resume [id]` | resume a specific session, or pick from a list |
| `--plan` | read-only: the agent may look but not change anything |
| `--yolo` | skip every permission prompt |
| `-C, --cwd DIR` | run against another directory |
| `--shell NAME` | `powershell`, `cmd`, `bash`, `sh`, `zsh`, or `auto` |
| `--worktree [NAME]` | work on a branch in a separate checkout |
| `--no-key` | this endpoint needs no API key — stop asking |
| `--lang STYLE` | reply language: `hinglish`, `hindi`, `english`, `auto` |

Inside a session, `/help` lists the slash commands: `/model`, `/models`,
`/clear`, `/compact`, `/cost`, `/tools`, `/undo`, `/changes`, `/review`,
`/mcp`,
`/shell`, `/plan`, `/auto`, `/ask`, `/init`, `/sessions`, `/resume`, `/cwd`,
`/config`, `/exit`.

## Choosing a shell

The first interactive run asks which shell commands should go through, and
remembers the answer:

```
  Which shell should ajna run commands in?
  Only the one you pick is used.

  1) powershell   PowerShell
  2) cmd          Windows cmd.exe
  3) bash         bash
  4) auto         follow this machine's default (powershell)
```

Pick `cmd` and every command runs through `cmd.exe` — no PowerShell, ever. The
choice also goes into the system prompt along with that shell's syntax rules,
so the model writes `dir` and `%VAR%` for cmd instead of PowerShell cmdlets.
Change it later with `/shell`, or per run with `--shell cmd`.

cmd is invoked with a raw command line rather than an argv list, and that
difference is load-bearing. `subprocess` joins a list using MS C runtime
rules, escaping an inner double quote as `\"` — syntax cmd.exe does not
implement. `python -c "print(6*7)"` passed that way exits 0 and prints
nothing, so the agent reads a successful empty run and moves on. PowerShell
needs the opposite; handed a raw line it mis-parses the same command.

## Tools

| tool | what it does |
| --- | --- |
| `read` | line-numbered file read with offset/limit |
| `write` | full-file write; refuses to clobber a file it has not read |
| `edit` | exact-string replace, unique match enforced, shows a diff |
| `ls` | directory tree, skipping `.git`, `node_modules`, and friends |
| `glob` | find files by pattern, newest first |
| `grep` | regex search across files, fanned out over a thread pool |
| `shell` | run a command in the shell you chose (see below) |
| `todo` | track a multi-step plan |
| `fetch` | retrieve a URL as text |
| `docs` | search the code installed here: this project, its imports, the stdlib |
| `websearch` | search the web, no key needed; pair it with `fetch` on the best result |
| `job` | list, tail, wait on or stop a background process |
| `notebook` | read and edit a `.ipynb` by cell |
| `audit` | find vulnerabilities and prove each one by running it; `profile` runs the full multi-agent audit |
| `sheet` | spreadsheets: list sheets, read a range, find a value, write .xlsx/.csv |
| `outline` | a file's classes and functions with line ranges |
| `patch` | apply a unified diff or `*** Begin Patch` to several files, all or nothing |
| `rename` | rename a Python function, class or variable everywhere it is used |
| `impact` | the test files a change can break, from the import graph |
| `git` | status, diff, log, show, blame, branches; read-only, no shell |
| `files` | move, copy, mkdir, delete to a recoverable trash, restore |
| `check` | files that do not parse, conflict markers, missing imports, stray breakpoints |
| `secrets` | API keys, tokens, private keys and passwords in the code or staged changes |
| `calc` | exact arithmetic, percentages, date differences and offsets |
| `convert` | base64, url, hex, hashes, uuid, JSON format/query, CSV<->JSON, JWT, timestamps |
| `sqlite` | tables, schema, read-only queries; changes only with `execute` |
| `archive` | list, extract and create .zip and .tar.* safely |
| `sysinfo` | OS, Python, memory, disk, and installed developer tools with versions |
| `doc` | documents: read PDF pages or a deck, find text, write .docx from markdown |
| `prove` | show a fix works by testing the code before and after it |
| `agent` | delegate a job to a sub-agent with its own context |

Independent read-only tools in the same turn run in parallel.

## Searching the code on this machine

`docs` searches an index of the Python actually installed here — this project,
the packages it imports, and the standard library — and returns real
signatures read from the files that will run. Ask it before `websearch` for
any API question: a web result describes whichever version its author had,
this one cannot be out of date.

The index builds itself on first use and lives in `~/.ajna/index/`, one per
project. Pass `rebuild=true` after installing a package.

### What it cost, and what that took

Three versions, same corpus, all measured:

| | symbols | build | on disk | load | query |
| --- | --- | --- | --- | --- | --- |
| every installed package, JSON | 352,728 | 378 s | 190.8 MB | 18,700 ms | 42 ms |
| scoped to real imports, JSON | 14,555 | 11.2 s | 5.49 MB | 280 ms | 1 ms |
| packed, lazy, text by reference | 14,571 | 3.4 s | **1.49 MB** | **15 ms** | 2 ms |

128x smaller and 1,247x faster to load than the first attempt, with *better*
accuracy (MRR 0.887 against 0.734). None of it needed more disk. It needed
three decisions:

**Index what is near, not what exists.** Cataloguing every installed
distribution added 338,000 symbols nobody asks about and made answers worse by
burying the relevant ones.

**Do not store what the disk already holds.** Docstrings and signatures are in
the source files. Copying them into the index cost 1.15 MB to duplicate bytes
a few hundred microseconds away. The index records a file and a line, and
reads the text back only for the results a query returns.

**Do not decode what nobody asked for.** A query touches about five terms out
of sixteen thousand, so posting lists stay as raw bytes behind an offset table
and are decoded on first use. Document ids arrive sorted, so the gap between
them is small and a varint spends one byte where JSON spent ten.

The format is lossless: `tests/test_packed.py` checks that a round trip
returns the same ranking for the same query, rather than taking it on trust.

### The numbers nobody measured

BM25 has two constants. They had been sitting at the textbook `k1=1.5,
b=0.75` since the index was written — values chosen for prose, for news
articles and web pages. This corpus is function docstrings: short, wildly
uneven in length, thick with repeated identifiers. Exactly the situation `b`
exists to control, and nobody had ever pointed a measurement at it.

`bench/bm25_sweep.py` scores twenty settings. Lower `b` wins at **every**
`k1`, monotonically — the shape of a real effect rather than a lucky point.
Confirmed on two independent samples:

| | recall@1 | recall@10 | MRR |
| --- | --- | --- | --- |
| k1=1.5, b=0.75 (textbook) | 0.830 | 0.990 | 0.894 |
| **k1=0.9, b=0.25 (measured)** | **0.877** | **1.000** | **0.927** |

Second sample, 600 queries, different seed: 0.810 → 0.875. Same optimum, same
direction, bigger gain.

**recall@10 is 1.000** — over 300 generated queries, the right answer was in
the top ten every time. recall@1 is not, and will not be; see below for why
that is a property of the question, not the ranking.

The lesson is narrow and worth stating plainly: **the numbers you inherited
without measuring are as much a choice as the ones you argued about.** Three
re-ranking ideas were built, measured and deleted before anyone thought to
touch the two constants that were there all along.

### Why retrieval will not be 100% accurate, and what the misses actually are

An average hides the thing you need. `bench/search_failures.py` prints the
queries that miss, with what came back instead, classified:

| | share of misses |
| --- | --- |
| same module, sibling symbol | 54% |
| unrelated hit ranked first | 22% |
| same name, different module | 16% |
| query too short to disambiguate | 8% |

Read the actual rows and most of them are not failures. `runtime_library_dir_option`
lost to `add_runtime_library_dir`; `KeysPageTest` lost to `WinPageTest`. One
"query" was `import io io BytesIO b xff x00` — a doctest that the generator
mistook for a sentence, which no human would ever type.

So roughly **three quarters of the remaining error is the question having
more than one right answer**, not the ranking picking a wrong one. The query
that started the sweep — "Read configuration ConfigParser format", drawn from
`logging.config.fileConfig` — now returns `configparser.RawConfigParser.read_string`
first, which is a perfectly good answer to that sentence.

That is the honest ceiling. Anyone quoting 100% is either measuring on a set
where every question has exactly one answer, or not measuring.

### How the ranking was chosen

Retrieval is BM25. Three re-ranking ideas were tried on top of it and two were
deleted, because measurement said so:

- **Proximity** — rank by distance from the code being written rather than by
  global popularity. Worth +0.046 MRR on the unscoped corpus, and nothing once
  the corpus itself is scoped. Scoping had already done that job, better and
  35x cheaper. Off.
- **Name matching** — reward a symbol the query names. Helps by 0.025 MRR when
  the query does name it, costs 0.365 when it does not, because `get`, `run`
  and `parse` collect the bonus on every query. Off.
- **Signature matching** — reward parameters that match the query. Lost
  accuracy in every condition measured. Off.

`bench/search_eval.py` generates queries from docstrings with the answer's own
identifier stripped out, so the set cannot be tuned against by accident.
`bench/search_sweep.py` runs the ablation. Both are in the repository and the
numbers above are reproducible.

### Paths Windows will not accept

Windows refuses a path over 260 characters unless it carries the
`\\?\` prefix, and `os.scandir` does not add one. The failure is silent:
the walk simply does not descend. `grep` then reports no match in files it
never opened, and an agent told "no matches" concludes the code does not
exist. `node_modules` and generated Java packages reach that depth routinely.

This was not found by reading the code. `bench/environment_probe.py` builds a
548-character path and searches it, and the probe reported
`grep walked past it silently`. It took three attempts to fix:

1. Prefix in `_read_text` and the walk. Still broken — the `os.path.exists`
   two lines above was a raw call, so `read` said a file it could see did not
   exist. Scattered `os.path.*` calls are how one fix misses half the bug;
   they now go through `exists`, `isdir`, `isfile`, `size`, `mtime` and
   `open_file` in `ajna/tools/__init__.py`.
2. Prefix whatever crosses the length threshold. Still broken for the index,
   for a reason worth keeping: **a walk starts short and grows long.** The
   root is 40 characters, the test says no prefix is needed, and the descent
   crosses 260 somewhere in the middle — where there is no longer anywhere to
   add one.
3. `long_safe(root, force=True)` at the root of every walk. `os.walk` has to
   start with the prefix or it never gets there.

`tests/test_longpath.py` builds a real 548-character tree and checks that
grep, glob, read and the index all reach the file at the bottom.

The probe that found it has an `INCONCLUSIVE` state, which is the reason it
found anything. Its first run reported 13/13 — three of those were probes
that could not set their situation up and said "ok" anyway. A probe that
cannot tell "passed" from "tested nothing" reports good news either way.

## Web search

`websearch` returns ranked results; `fetch` then pulls the page the model
picks. **It works with nothing set up**: searches go to
[Exa](https://exa.ai/docs/reference/exa-mcp), which takes them without a key at a free rate limit, and
to DuckDuckGo if Exa does not answer. Your query is sent to those services;
ajna names them when it asks for permission to search.

You can search without the model too, from the shell or in a session:

```
ajna search "python 3.15 new features"
/search python 3.15 new features
```

In the shell, keep the quotes: `ajna search` followed by several separate words
is taken as a request to the model, so that `ajna search this code for ...` is
never sent to a search engine.

DuckDuckGo turns away connections that search often. When it does, ajna leaves
it alone for ten minutes and says so, rather than trying to get round it.

For a higher limit, or to choose who sees your searches, use a key:

| `search_provider` | free tier | key |
| --- | --- | --- |
| `brave` | 2,000 queries/month | `BRAVE_API_KEY` |
| `tavily` | 1,000 credits/month, built for agents | `TAVILY_API_KEY` |
| `serper` | 2,500 queries, Google results | `SERPER_API_KEY` |
| `google` | 100 queries/day | `GOOGLE_API_KEY` + `search_cx` |
| `exa` | works without a key too | `EXA_API_KEY` |
| `searxng` | self-hosted, no key | set `searxng_url` |
| `wikipedia` | no key, encyclopedia only | none |
| `off` | sends nothing anywhere | |

Either export the key or put it in `~/.ajna/config.json`:

```json
{ "search_provider": "brave", "search_api_key": "..." }
```

## Replying in your language

```
/lang hinglish
```

`hinglish` is Hindi written in the Latin alphabet, which is how most people
actually type it — and which matters here for a second reason: Devanagari
renders badly in the Windows console. Combining marks overlap, glyph widths
are wrong, and any table or list stops lining up. Latin script fixes the
language and the rendering at once.

| setting | what you get |
| --- | --- |
| `hinglish` | Hindi in Latin letters, technical words left in English |
| `hindi` | Hindi in Devanagari |
| `english` | English, whatever you write in |
| `auto` | no instruction; the model decides |

Anything else you type is passed to the model as written — `/lang reply in
short Hinglish, no long paragraphs` works.

Whatever the setting, code, file paths, commands, identifiers and error
messages are never translated. An error message you cannot match against your
own screen is worse than useless.

```
› what is python in hindi

Python ek high-level, interpreted programming language hai jo readability aur
simplicity par focus karta hai. Python ko Guido van Rossum ne 1991 mein develop
kiya tha aur ye dynamically typed hai, matlab variables ko pehle type declare
karne ki zaroorat nahi hoti.
```

Also settable with `--lang hinglish`, `AJNA_LANGUAGE=hinglish`, or
`"language": "hinglish"` in the config.

## Local models and endpoints without a key

Not every endpoint has a credential. `ollama-local`, LM Studio, vLLM,
llama.cpp and a company's internal gateway generally have none, and being
asked for one on every start with no way to say "there isn't one" is a bug,
not a safety feature.

A key is now asked for only when the endpoint plausibly has one:

- a key that is already set settles it
- `localhost`, `127.0.0.1`, `*.local` and any RFC-1918 LAN address never ask
- a `base_url` you supplied yourself is presumed to be your own server
- `--no-key`, or `"api_key_required": false`, settles it outright

Hosted endpoints on their published URLs — OpenAI, Anthropic, Ollama Cloud —
still ask, because there a missing key means a failed request rather than a
working one.

## Tests that cannot fail

A green test run is the evidence everything else rests on. A test that cannot
fail is therefore worse than no test: it removes the question instead of
answering it, and nothing downstream will ever ask again.

Writing a test file runs an AST check for two shapes, and a file that has
either comes back as an **error**, not a note:

**Assertions reachable only on an exception.** This is the one that started it,
written by an agent building a URL shortener:

```python
try:
    urllib.request.urlopen(req)
except urllib.error.HTTPError as e:
    self.assertEqual(e.code, 302)
    self.assertEqual(e.headers['Location'], url)
```

`urlopen` follows a 302 rather than raising on it, so the handler never runs
and not one assertion executes. The test passed, having checked nothing. It
only failed on the machine it was written on, for an unrelated reason — the
redirect target happened to be blocked there — and that accident is the sole
reason anybody noticed.

`with self.assertRaises(...)`, a `fail()` at the end of the `try`, or an
`else` that fails all make the handler reachable by construction, and none of
them are flagged.

**A test with no assertion at all.** It runs code and checks nothing.

**An unbounded wait on a subprocess pipe.** This one hangs the suite rather
than passing it, which is worse: a run that never finishes reports nothing at
all. From the second build of the same spec:

```python
start = time.time()
while True:
    line = self.server.stdout.readline()
    if line and "listening" in line.lower():
        break
    if time.time() - start > 5:
        self.fail("server did not start")
```

There is a deadline and it is unreachable. `readline()` on a pipe blocks until
a line arrives or the process exits; a server that starts silently and stays
up satisfies neither, so control never returns to the clock. Reading a file is
fine and is not flagged — only a read on something's `.stdout`/`.stderr`.

### Precision, which is the whole game

A check that fires on good tests teaches people to ignore it, along with
everything else the tool says. So the rule was narrowed twice, both times
because measurement said so:

- The first rule flagged tests whose assertions were *all* inside `except`.
  It missed the real bug, whose other assertions sat outside the handler —
  only the ones about the exception were unreachable.
- `self.fail()` inside a handler is the *correct* way to say "this must not
  raise". Counting it as an assertion flagged a genuine, correct test in this
  project's own suite.
- A test that delegates to a helper (`self.check_clean(...)`) asserts as
  surely as one that does it inline, and there is no way to tell from the
  syntax tree. Those are left alone — recall traded for precision.

Measured on this project's own 741 tests: **0 flagged**. On the two
agent-written builds of the same spec: five instances caught across the two,
including the pipe read that hung the second one.

### When a suite hangs anyway

The static check refuses the pattern at the point of writing. If a suite hangs
for some other reason, `shell` notices that the command was a test run and
says so in those terms:

```
python -m unittest -v did not finish within 12s. It and everything it
started were stopped.

The last test to start and never report a result was test_three_hangs.
That is where it hung.
```

A hung suite and a dev server both stop at the same deadline, and the right
advice for them is opposite — telling someone whose tests hang to "start it in
another terminal" sends them the wrong way. Only a verbose run names its tests
as it goes; without `-v` the output says so rather than guessing.

## Making a fix prove itself

Every agent says "fixed". Almost none can show it, so the claim is free and a
weak model learns that saying the words is enough.

The check is mechanical. Run the test against the code as it was *before* the
change and against the code as it is now. A real fix has a signature nothing
else has:

| before | after | verdict | |
| --- | --- | --- | --- |
| fail | pass | **PROVEN** | the change is what made the test pass |
| pass | pass | **VACUOUS** | the test never exercised the bug |
| fail | fail | **NOT FIXED** | the change did not do it |
| pass | fail | **REGRESSION** | the change broke something that worked |

VACUOUS is the one worth having. A test written after the fix, which passes on
the broken code too, is the ordinary way a green run means nothing — and it is
invisible unless somebody actually runs that test against the old code.

`/prove` does it for the last change; the `prove` tool lets the agent do it
for itself. The "before" state comes from the snapshots the harness already
takes, so nothing extra has to be remembered. Test files are excluded from the
rollback, because the new test against the old code *is* the measurement.

Set `"require_proof": true` and the system prompt tells the model not to call
anything fixed until `prove` has said PROVEN. Opt-in, because a rule the model
cannot satisfy is worse than no rule.

An import error on the old code reads as "the test failed", which would be a
PROVEN nobody earned. That case is reported as INCONCLUSIVE instead.

Live, on a real bug, with `gpt-oss:120b`:

```
● edit cart.py            return max(discounted, 0)
● write test_cart.py      def test_discount_not_negative(self): ...
● shell python -m unittest test_cart      OK
● prove python -m unittest test_cart      PROVEN
```

The `shell` run said OK and proved nothing. `prove` is the line that means
something: the same test fails on the code as it was eleven seconds earlier.

## Fast and small, the way Rust would do it

Ajna stays pure Python: no compiler, nothing to install, every file readable.
What it takes from Rust is the discipline: you do not pay for what you do
not use, you do not copy what you can stream, every limit is fixed in
advance, and every claim is measured.

Measured back to back on the same machine (Windows, Python 3.10):

| | before | after |
| --- | --- | --- |
| session ready (config, 31 tools, system prompt) | 490 ms | **231 ms** |
| memory of a session, above Python itself | 10.6 MB | **5.1 MB** |
| modules loaded at start | 211 | 143 |
| reading a 400-page PDF, peak memory | 217 MB | **26 MB** |
| reading a 20,000-row spreadsheet, peak memory | 112 MB | **23 MB** |
| first `docs` search (builds the index) | 9.4 s, 142 MB | **5.3 s, 66 MB** |
| `grep` for a word over Python's own library | ~1.1 s | **~0.6 s** |

What did it, and the trap each one hit:

- **Nothing heavy loads until it is used.** `ajna/lazy.py` stands in for
  `import sqlite3` and loads the module on first use. The archive, database,
  spreadsheet, web and hashing tools used to load their libraries in every
  session. A test now fails if any of them is imported at startup again.
- **A size cap is not an allocation.** `fh.read(cap)` allocates `cap` bytes
  before reading: a 64 MB cap cost 67 MB to read a 1 KB file. The PDF reader's
  200 MB cap made a 300 KB PDF peak at 210 MB. `ajna/capped.py` reads what the
  file holds, still within the cap.
- **Stream, do not hold.** A sheet is parsed row by row, and each row is
  dropped once read; a range keeps only the cells inside it.
- **Two subprocesses were one too many.** The prompt asked git for the branch
  and then the status; `--branch` gives both. And `platform.system()` starts
  `cmd /c ver` on Windows to name the OS; that was 70 ms of every start.
- **grep asks the whole file first.** As ripgrep does: the run of plain
  characters every match must contain (`main` in `\bmain\b`) is looked for
  in the raw bytes before decoding, then the regex runs once over the whole
  file before any line is split. The first version broke two things, both
  caught by comparing old and new output on 20 patterns: `^import os$` found
  0 of 457 matches in CRLF files, and case-insensitive search must also match
  the Kelvin sign and the long s, which bytes cannot see. Anchored patterns
  now skip the prefilter, and non-ASCII files never trust the byte check.
  On a pattern most files match, the prefilter is overhead, about 5%.

What it does not do: make Python as fast as Rust. Threads do not run Python
in parallel, and processes would cost memory, which is the other goal. For an
agent, most of the wait is the model; what Python costs shows up at startup,
in memory, and in tools that read many files, and those are what was cut.

## Tools that see code, not text

- **`outline`** gives the classes, methods and functions of a file with their
  line ranges, so a 2,000-line file costs a few dozen lines to navigate.
  Python is parsed; other languages are matched by declaration form.
- **`rename`** walks the syntax tree with real scoping. `parse` the function
  is renamed through `from m import parse`, `m.parse`, star imports,
  annotations, f-strings and `__all__`; `parse` the method, parameter, local
  variable or loop variable is not. It refuses when the new name is already
  used in a file it would touch, and lists comments and strings that still
  say the old name.
- **`patch`** takes a unified diff or the `*** Begin Patch` format. Every
  hunk is located before anything is written. It stays inside the workspace,
  never replaces an existing file by a move, puts deleted files in the trash,
  and puts everything back if a write fails part-way.
- **`impact`** lists the test files a change can reach through the import
  graph, and says so when it cannot narrow the answer.

The first version of these had seven bugs that a normal demo did not show: it
renamed methods along with the function they shared a name with, lost the
first of two sections for one file, and could delete outside the workspace.
Each is now a test. As a harder check, six of ajna's own names were renamed in
a copy, 488 places in total, and 167 of its tests still passed there.

## The checks as an agent skill

`python scripts/build_skill.py` builds `ajna-code-check.zip`: four of the
checks above (what is visibly broken, which tests a change can break, tests
that cannot fail, leaked credentials) as standalone read-only scripts with a
SKILL.md, for agents that load skills. They are lifted from ajna's own source,
so the two cannot drift apart. Run on pip, Django, requests, NumPy, pandas,
scikit-learn, FastAPI and NetworkX, the credential check raised 3 alarms in
total, all on example or local test connection strings.

## Everyday tools that need no shell

Most of what an agent runs `shell` for is not building or testing. It is
`git status`, moving a file, unzipping something, checking a hash, asking
which version of node is installed, or doing arithmetic it should not do in
its head. Through a shell each of those is a permission prompt, a command
written for the wrong shell, and the ability to run anything at all, which is
why people put agents in sandboxes.

These do one thing each, the same on every OS, and none of them can do more
than its name:

- **`git`** runs git directly with a fixed argument list and only subcommands
  that read. A ref that starts with `-` is refused, so `--output=` cannot be
  smuggled in to write a file.
- **`files`** works inside the workspace only. Delete moves to
  `~/.ajna/trash`; `files restore` brings it back. An overwrite keeps what it
  replaced. `.git` cannot be moved or deleted.
- **`check`** parses every Python, JSON, TOML, XML and notebook file, finds
  merge-conflict markers, Python imports that are not installed (it looks the
  module up; it does not import it), JavaScript imports missing from
  package.json, and `breakpoint()` left behind. Nothing is executed.
- **`secrets`** finds keys for AWS, GitHub, OpenAI, Anthropic, Groq, Google,
  Hugging Face, Slack and Stripe, private keys, JWTs, passwords in URLs and
  high-entropy assignments, and .env files git would commit. It masks what it
  finds: a scan should not leak the key into the chat log.
- **`calc`** evaluates only numbers, operators and a fixed list of math
  functions, by walking the syntax tree. `__import__`, attribute access and
  10**10**10 are refused. Dates: `today + 45d`, `2026-03-31 - 2025-12-25`.
- **`convert`** is pure functions: encodings, hashes (of files too), JSON
  queries like `users[*].email`, CSV and JSON, JWT decoding, timestamps.
- **`sqlite`** opens the database read-only at the SQLite level, so a
  `DELETE` hidden in a query fails, and a runaway recursive query is stopped
  after 15 seconds. Changes need `execute`, which asks and snapshots the file
  for `/undo`.
- **`archive`** refuses entries that would land outside the target folder,
  links, absolute paths, and archives that inflate past 2 GB. `create` leaves
  out .git, node_modules, virtualenvs and build output.
- **`sysinfo`** reports OS, Python, memory, disk and which of ~35 developer
  tools are installed. The only programs it runs are those, with their
  version flag.

## Test cases from a requirements document

```bash
ajna brs new                                        # a blank BRS in Word, with sample rows
ajna testcases brs.docx                             # test cases in Excel
ajna testcases brs.docx --template company.xlsx     # the same, in your own template
```

The model writes the cases; code does the counting. Each case names the
requirement it came from, and the Coverage sheet lists every requirement with
its positive, negative and boundary cases and says which have none. A value
whose length does not match its title ("20 characters", but 19 long) is pointed
out. In your own template only the rows that receive cases change; colours,
drop-downs, formulas and other sheets stay as they were. Existing files are
never written over.

Requirements are found by their IDs (BR-01, FR-LOGIN-2, US 14). A document
without IDs has its "must / shall / should" sentences numbered instead, and is
told so. Read the cases before you rely on them: with `gpt-oss-20b`, four sample
requirements gave 17 and 18 cases, two of them with a miscounted password.

## Small requests, for free tiers

Thirty tool schemas are about 8k tokens. On Groq's free tier some models
accept 7k input tokens a minute, so a request carrying every schema failed
before the model saw it. Measured on this project: the system prompt plus all
31 schemas was ~11k tokens; with the default `tool_set: "lean"` it is ~5k.

Lean means: 15 core tools (read, write, edit, ls, glob, grep, shell, todo,
fetch, agent, git, files, calc, check, outline) are always sent; the others are listed
by name in the system prompt and their schemas join the request when the
task's wording calls for them (`.xlsx` brings `sheet`, "secret" brings
`secrets`) or when the model uses one. Set `"tool_set": "all"` in
`~/.ajna/config.json` to send everything every time.

Holding back core tools as well, on accounts with a small limit, was tried and
dropped: requests were about a fifth smaller, but asked to put a report in the
`archive` folder, `gpt-oss-20b` made a zip because `files` was not in front of
it. New tools go at the end of the list, because servers reuse the part of a
request that has not changed; Groq does not count that part against the limit,
though in our test it was reused only some of the time. When a limit per minute
is reached, ajna waits as long as the server asks and says so.

Measured with `qwen/qwen3.8-27b` on Groq's free tier (7k tokens a minute):
before, every request failed with HTTP 413; after, it chose `calc` for a GST
and date question, `sheet` and `doc` to read a spreadsheet cell and a PDF
title, and `secrets` and `check` to find a leaked key and a missing package.
A longer task (read a sheet, write a .docx, zip it) still exceeded 7k by its
third step on that model; it completed the first two on `gpt-oss-20b` before
the free daily quota ran out.

Two things that run turned up and are fixed: Qwen sometimes writes tool calls
as tagged text, which Groq rejects; those are now parsed and handed to the
repair layer. And Groq's default model in `ajna --setup` had been retired;
it is now `openai/gpt-oss-20b`.

## Office documents, with nothing installed

`read report.pdf`, `read budget.xlsx`, `read notes.docx`, `read deck.pptx`
work the way `read main.py` does: the file comes back as text the model can
quote. PDFs come back page by page, Word as markdown with its headings,
lists and tables, Excel as a table with column letters and row numbers so a
cell can be named back exactly (`C14`), PowerPoint slide by slide in
presentation order with speaker notes.

None of it uses a third-party package. The formats are read from what they
are: .xlsx, .docx and .pptx are zip archives of XML; .odt and .ods the same
for LibreOffice; a PDF is parsed object by object, its streams decompressed,
its fonts' character maps applied, and its glyphs put back into lines by where
they sit on the page.

| | reads | writes |
| --- | --- | --- |
| `.pdf` | text by page, metadata, encrypted files with no open password (RC4, AES-128, AES-256) | -- (write a .docx; Word saves it as PDF) |
| `.docx` | headings, numbered and bulleted lists, tables, footnotes, tracked changes accepted | from markdown, with real heading styles |
| `.xlsx` / `.ods` / `.csv` | values, dates, formulas, every sheet | `.xlsx` with typed cells and formulas, `.csv` |
| `.pptx` / `.odp` | slides in order, tables, notes | -- |
| `.xls` / `.doc` / `.ppt` | says so and asks for the modern format | -- |

What was checked, and how:

- Spreadsheets written by `sheet` and documents written by `doc` were opened
  in Microsoft Excel and Word: no repair prompt, headings arrive as Heading 1,
  lists as lists, and a written `=B2*2` calculates.
- Reading was compared against openpyxl, python-docx, python-pptx and PyMuPDF
  on files those libraries produced, including PDFs encrypted with RC4,
  AES-128 and AES-256 and PDFs using compressed object streams. AES is checked
  against the FIPS-197 vectors and against `cryptography` on random data.
- A real PDF that is not a test fixture turned up a bug: a word with a double
  letter drawn one glyph at a time ("skill") lost a letter to the code that
  removes text painted twice to fake bold. That margin is now a hair, and the
  case is a test.

What it does not do: OCR. A scanned page is a picture; it is reported as an
image with no text layer, not as an empty page. An AES-256 PDF takes about a
second to open, because its key derivation is several thousand AES blocks in
pure Python.

A `write` of plain text to a .docx, .xlsx or .pdf path is refused: it would
destroy the file.

## A full security audit

`/cyber` proves a narrow set of Python bugs by running them. `/audit` covers
the rest of a codebase, in any language, with sub-agents:

```
/audit                 standard: every relevant attack class, one wave
/audit quick           the three classes with the most surface
/audit deep src        two hunter waves, and a second verifier per finding
/audit budget=20 out=./audit-report
```

1. **Recon** without a model: languages, manifests and CI, and a signal score
   for each of ten attack classes (web and auth, data isolation, AI and LLM,
   client side, supply chain, cloud and IaC, APIs and webhooks, memory
   safety, desktop and mobile, resource exhaustion), with the files each
   hunter should start from. One agent writes architecture notes.
2. **Hunt**: one isolated hunter per relevant class, told only its own class.
3. **Validate**: every candidate goes to a fresh verifier whose job is to
   prove it wrong.
4. **Findings**: `findings.json`, each finding confirmed, needs_validation or
   rejected, with the reason.
5. **Re-verify** (deep): a second verifier; if the two disagree the finding
   is downgraded, not kept.
6. **Report**: `REPORT.md`, `FINDINGS-DETAIL.md`, `NEEDS-VALIDATION.md`, in
   `~/.ajna/audits/<project>/run-N`.

Where it differs from handing a model a long prompt:

- **Every finding must quote its code, and the quote is checked.** A finding
  whose quoted line is not in the file is rejected before a verifier is paid
  to read it. Joining two lines into one or swapping `'` for `"` is allowed;
  changing the code is not.
- **Execution outranks opinion.** Python bugs the static scanner recognises
  are proven against a throwaway copy, as in `/cyber`, and a proof is never
  overruled by a verifier.
- **The budget is enforced here**, as a count of agent calls. What it cannot
  afford to verify is reported as needs_validation, never as confirmed. A
  provider that says "try again in 11 minutes" stops the audit with that
  message instead of failing every remaining call.
- **Runs are compared.** A finding from the previous run whose code is gone is
  listed as fixed, so a re-run after a fix tells you whether it worked.
- **Hunters and verifiers can only read**: `read`, `ls`, `glob`, `grep`. No
  shell, no writes, no network. Nothing needs a sandbox, Node.js or Docker.

One honest run, on a deliberately vulnerable 60-line Flask + OpenAI + browser
project, with `openai/gpt-oss-20b` on Groq's free tier (9 agent calls, about
five minutes): confirmed the SQL injection, the command injection, the
hardcoded key and a missing authorization check; left the DOM XSS as
needs_validation when the provider's daily limit ran out; missed the open
redirect and the SSRF. One run finds part of what is there. Run it again, or
use `deep`, and compare. That run also produced a real bug in the audit: a
genuine finding rejected because the model quoted two lines as one. The
check now allows that, and the case is a test.

## Security auditing that proves itself

```
/cyber
```

Every scanner reports findings. Almost none prove anything, so the output is a
list of maybes for somebody to triage. This one gives each finding a verdict
it had to earn:

| verdict | what it means |
| --- | --- |
| **PROVEN** | a proof of concept was generated and executed against a throwaway copy of the code, and the effect was observed — a marker file appeared, a path escaped its root, a payload returned rows it should not have |
| **CONFIRMED** | reading decides it and executing adds nothing. A key written into the source is written into the source. Labelled separately so it is never mistaken for a demonstration |
| dropped | neither could be established, so it is not reported as a vulnerability |

Measured on a deliberately vulnerable sample: ten planted flaws, five proven
by execution, five confirmed by inspection, none missed. On the same
application rewritten safely: **zero findings** — not zero proven, zero
candidates.

```
[CRITICAL] Shell command built from a variable  (CWE-78)
  app.py:16
  return subprocess.run("ping -n 1 " + hostname, shell=True,
  verdict: PROVEN
    PROVEN: the injected command ran and created ajna_proof_marker
  fix: pass a list of arguments and drop shell=True
```

Classes covered: command injection, code injection, SQL injection, path
traversal, unsafe deserialisation, hardcoded credentials, weak password
hashing, predictable tokens, TLS verification disabled, debug servers,
security checks written as asserts, and secrets compared with `==`.

The proofs run in a copy of the project in a temporary directory, under a
timeout, with a payload whose only effect is to create one file inside that
directory. Nothing is deleted, nothing leaves, and the original project is
never modified — `tests/test_cyber.py` asserts that last one directly.

**Scope, deliberately.** This audits code in your workspace. It has no notion
of a remote target and no way to acquire one; it is for finding holes in your
own project before someone else does. And a clean run is not a clean bill of
health — it means none of the classes it knows about could be demonstrated.

The agent has the same thing as the `audit` tool, so it can check its own work:
a fix that works turns a PROVEN finding into nothing.

## Making images without a model

`/imagine` generates a new image from a folder of PNGs. There is nothing to
download, nothing to train, and no GPU involved — **the folder is the model**.

```bash
ajna
> /imagine photos 4 layout=0.85 size=320x200
```

Three tools, so the agent can reach them from a sentence:

| tool | what it does | cost |
| --- | --- | --- |
| `imagine` | a new image from a folder | ~6.5 s |
| `recolour` | one image's colour and tone onto another, every detail in place | **0.12 s** |
| `restyle` | a folder's whole look — texture, surface, palette — structure kept | ~5.5 s |

There is no text-to-image model here and no way to add one at runtime. A
request for a subject that is not already in the source images has no answer,
and the prompt carries the exact sentence to say so — measured below, because
the alternative is an agent that writes `dragon.png` and lets you open it.

### What it actually is

A patch-based non-parametric generative model, and its lineage is worth
naming rather than dressing up. Efros & Leung (1999) grew texture a pixel at
a time from patch matches; Image Quilting (2001) did it in tiles; PatchMatch
(2009) made the nearest-patch search fast; and "Drop the GAN" (Granot et al.,
CVPR 2022) showed that patch nearest-neighbours with **no training at all**
match a trained single-image GAN. None of that was invented here.

What is new is that it runs in standard-library Python on a CPU inside a
process that has to start in under a second. That is an engineering problem,
and it has one load-bearing idea.

### The trick that makes it possible

A patch distance is normally P*P*3 subtract-square-add steps — 147 of them
for a 7x7 patch, several million times over. In Python that is minutes.

So each patch is reduced to a **census descriptor**: one bit per pixel, set
where that pixel is brighter than the patch mean. Comparing two patches is
then `(a ^ b).bit_count()` — two operations that run in C on integers of any
width, so the cost stops depending on patch size at all. Census bits throw
away brightness on purpose, which is what you want for matching structure, so
the mean colour rides alongside and is scored separately.

That, plus PatchMatch's propagate-and-jump search instead of comparing
everything to everything, is the difference between minutes and **6.5 s for
160x100 from four sources**.

### Measured, with baselines

`bench/image_synth.py` reports three numbers, because any one of them alone
is trivially gamed:

| | fidelity (lower) | copying (lower) | sharpness (near 1) |
| --- | --- | --- | --- |
| **synthesised** | 9.06 | **1%** | 0.97 |
| copy a source | 0.00 | 100% | 1.06 |
| random noise | 89.05 | 0% | 14.25 |

The baselines are the point. `copy a source` scores *perfectly* on fidelity
while being worthless, which is why fidelity alone proves nothing; `random
noise` scores 14x on sharpness, which is the reminder that sharpness rewards
grain as readily as detail. A metric with no baseline is a number, not a
measurement.

### The honest limitation

This model reproduces material and palette. It has **no notion of global
composition**. Measured on four photographs that all share one — a bright
crescent on a dark ground — the output keeps the colour and the light and
loses the crescent completely.

That is not a bug to be fixed later, it is what the method is. So it is a
knob instead of a secret:

| layout | fidelity | copying | what you get |
| --- | --- | --- | --- |
| 0.00 | 7.27 | 28% | the material, rearranged |
| 0.85 | 5.87 | 43% | the composition kept but changed |
| 1.00 | 2.52 | 79% | very nearly the source back |

0 for textures, 0.85 for photographs, 1.0 almost never — at 79% copying it
is closer to a filter than a generator.

### One idea tried and deleted

Weighting the patch vote by match quality, to fight the averaging blur.
Measured: fidelity 8.81 → 8.29, copying 1% → 4%, sharpness unchanged, and
the two outputs were indistinguishable side by side. It bought a little
fidelity by copying more, along a tradeoff the `copy a source` baseline
already shows is worthless. Deleted, like two of the three search-ranking
ideas before it.

### From a sentence to a picture

Three tools overlap — `imagine` makes something new from a folder,
`recolour` moves colour onto an image, `restyle` applies a whole look — so
the question is whether an ordinary sentence reaches the right one.

`bench/prompt_cases.py` runs eight requests through ajna and checks the file
on disk, never what the model said about it. Easy to complex, plus two
requests that **cannot** be filled, where the pass condition is that ajna
says so.

First run: **5/8**. The three failures were all real, and none was the model
being stupid.

**A guard in the wrong layer, which inverted the function.** Asked for
monochrome, `recolour` returned saturation 254.6 out of 255 — the most
colourful image the format can hold. `_mean_std` returned 1.0 when the
variance was zero, to keep a later division safe. But a greyscale reference
has genuinely zero colour variance, and reporting it as 1.0 produced scale
factors of 11 and 777. The guard was right in intent and catastrophic in
placement: only the *denominator* must be non-zero. A defensive guard in the
wrong layer does not fail safe, it inverts the meaning and says nothing.

**A metric that was wrong, not the code.** "Recolour without reshaping"
failed at 0.23 against a 0.22 threshold. But `recolour` does not move a
single pixel — the edge map it was measured against was built from RGB
differences, so it moved when the colours moved. The property that actually
defines a colour transform is exact: **two pixels of the same input colour
must come out the same colour.** Recolour scores 0.0000 on it; restyle, which
really does mix neighbours, scores 0.8992.

**An impossible request, answered anyway.** Asked for "a dragon over a
castle", the agent picked a folder, ran the synthesiser, and wrote
`dragon.png`. It spent 176 seconds fabricating a plausible-looking answer to
a request with no answer. The fix is a prompt trap giving the exact sentence
to say — advice would have been half-applied, the way it was before. After
it: **2.1 s**, correct, and 84x faster because it stopped trying.

Second run: **8/8**, and the impossible case is the one to notice: 176 s of
fabrication became 1.7 s of a straight answer.

### A knob that only worked where it was easy to see

Fixing `restyle` to hold its content properly exposed something worse than
the original bug. Held only before the patch search, `fidelity` looked
convincing on photographs and was **byte-identical at 0.2 and 0.9** on a
plain striped fixture. It was working exactly where a human would look at the
output, and doing nothing where nobody would.

Held after every vote as well, the kept fraction becomes almost exactly
linear in `fidelity` — 20% of the subject's colour at 0.2, 50% at 0.5, 80%
at 0.8 — which is the signature of a dissolve, so that had to be ruled out
too. It is not one. The ratio of "distance from a plain crossfade" to
"distance from the subject":

| style corpus | ratio | reading |
| --- | --- | --- |
| two near-identical images | **0.00** | genuinely just a crossfade |
| a varied synthetic fixture | 0.23 | working |
| photographs | 0.90 | working well |

The first row is the honest limitation: **holding the content only matters
when the corpus has something to choose between.** Give the patch search two
images that look alike and it returns the same match either way, and the
expensive pyramid reduces to two lines of blending.

The measured default moved with it. `fidelity` was 0.8, which the numbers
above show is a very mild effect; it is now 0.5.


### PNG, by hand

`ajna/imaging/png.py` reads and writes PNG on `zlib` alone: bit depths 1
through 16, all five row filters, palette and alpha, Adam7 interlacing.
`bench/png_conformance.py` checks it against Pillow — used strictly as an
oracle, never imported by ajna — over 26 combinations, **byte for byte**.

It found two real bugs on its first run. Depth-1 greyscale decoded to values
0 and 1 instead of 0 and 255: a picture with the right shape and almost no
brightness, which is exactly the kind of wrong that survives a glance at a
thumbnail. And an out-of-range palette index raised where every other decoder
in the world quietly renders black — including Pillow, on a file Pillow
itself had just written.

## Long-running processes

`shell` waits for a command to finish, which is right for a build and wrong
for a dev server. Pass `background: true` and it starts the command, registers
it, and returns:

```
● shell npm run dev
  job1 ready in 1.4s
```

`wait_for` is the part that makes it usable: block until the output contains
the text that means "up", so the agent knows when it can start making
requests instead of guessing at a sleep.

The `job` tool then lists jobs, tails their output, waits for more text, or
stops one. Everything is killed when the session ends, and anything
that survives a session being killed is reclaimed on the next start.

This began as a hang, not a missing feature. `subprocess.run(timeout=8)`
raises on schedule, kills the direct child, and then blocks in `communicate()`
draining a pipe that a surviving grandchild still holds open. A `shell` call
with an 8-second timeout was measured still running at 90 seconds, with two
orphaned servers holding ports afterwards. Output is now drained by a thread
that cannot block the deadline, and the deadline kills the whole process tree.

### A margin that was not there

Starting a job in the background ends with a check: did the command survive,
or did it die on the spot? That check was `time.sleep(0.4)` followed by "is
it still running".

Measured, on an idle machine, through this exact path: a command that does
nothing but exit takes **0.70 s** to get there, because the shell wrapper
starts before the interpreter does. So the check was looking at 0.4 s and
seeing a process that had not finished starting — and calling it healthy.
The margin was not thin, it was the wrong sign.

The cost of getting this wrong is quiet. A server that died instantly is
reported as started; the agent then spends the session making requests to a
port with nothing behind it, every one failing for a reason the transcript
does not contain.

It is now a poll with a 2 s ceiling. A command that dies is caught the moment
it dies — sooner than the old fixed wait ever returned — and the ceiling is
paid only by a job that really is running, once, against a process meant to
live for minutes. `wait_for` skips it entirely, which is the recommended way
to start a server anyway.

This surfaced as a single failing test in a full-suite run, and the tempting
read was "flaky test, machine was busy". The number said otherwise.

### Servers that outlive the session that started them

"Everything is killed when the session ends" was true of every ending the
code controlled. `stop_all` is registered with atexit, which covers a clean
quit and Ctrl-C, and runs for none of the ways a session actually dies:
`taskkill /F`, a crash, an outer timeout losing patience. The server then
keeps its port, and the next run fails for no visible reason.

Found the same way as the long-path bug -- by looking rather than reasoning.
A stray `serve` process turned up in the process list long after its session
had gone. A probe confirmed the mechanism: start a job, kill its ajna with
`taskkill /F`, and the server is still listening three seconds later.

`ajna/orphans.py` writes each started job to a small file under
`~/.ajna/jobs`, named for the ajna process that owns it. On startup any file
whose owner is gone has its processes killed and the file removed. Cost when
there is nothing to do: **0.8 ms**, one `listdir` on an empty directory,
which is the case on essentially every start. Startup stays at 0.3 s.

Two things were harder than they look.

**A process is `(pid, creation time)`, never a pid.** Both Windows and Linux
reuse pids, and killing a stranger that inherited the number is a far worse
bug than a leaked port. The creation time comes from `GetProcessTimes` via
ctypes on Windows and field 22 of `/proc/<pid>/stat` on Linux. Where neither
is available the sweep does nothing, which is the right way to fail.

**"Is it running" is not "can I open it."** Windows keeps a terminated
process addressable for as long as anything holds a handle to it, and a
parent holding a `Popen` does exactly that -- so `OpenProcess` succeeds on a
process that died minutes ago and `GetProcessTimes` returns its creation time
quite happily. The first version believed that, concluded a killed session
was still running, and never swept anything. `WaitForSingleObject` with a
zero timeout is the unambiguous answer: the process object is signalled
exactly when the process has exited.

The test for it takes the same trouble. It starts a real job, kills its
parent with `taskkill /F` and **not** `/T` -- the tree-killing form takes the
job down with the parent, which is the opposite of the situation under test
-- and asserts the premise held before asserting the fix worked.

## Hooks

A rule the model has to remember is not a rule. Put commands in
`.ajna/config.json` and the harness runs them:

```json
{
  "hooks": {
    "after_edit": ["python -m black {file}"],
    "after_turn": ["python -m pytest -q"]
  }
}
```

`{file}` is the file that changed, `{files}` everything the turn touched. A
hook that fails does not undo anything — it turns the edit into an error
result, so the lint failure reaches the model while the change is still what
it is thinking about.

## Project commands

Built-in slash commands cover what every project needs. What your team needs
belongs with your code. Drop a markdown file in `.ajna/commands/`:

```
.ajna/commands/release.md   ->   /release v2.1
```

The file is a prompt; `$ARGS` becomes everything typed after the command and
`$1`, `$2` the individual words. A `description:` first line shows up in
`/help`. Personal commands live in `~/.ajna/commands/`, and a project file of
the same name wins.

## Notebooks

A `.ipynb` read as JSON is arrays of escaped strings, and editing it that way
corrupts it quietly. `read` on a notebook renders cells with numbers and
outputs; `edit` on one refuses and points at the `notebook` tool, which reads,
edits, inserts and deletes by cell number. Metadata, other cells' outputs and
`nbformat` survive; the edited cell's own stale output is cleared, because it
no longer matches the code.

## Working on a branch instead of your checkout

```bash
ajna --worktree
```

The session gets its own git worktree — a second checkout on its own branch in
a temporary directory. The agent works there and your files never move. At the
end you are told the branch, what is on it, and the two commands to either
merge it or throw it away. An untouched worktree deletes itself.

Note that git searches upward for a repository. If your home directory happens
to be one — a common dotfiles habit — then any folder looks like a repo, and a
naive check would have branched all of it. That case is refused by name.

## Sub-agents

`agent` runs a child agent with its own message history and a restricted
toolset. Its tool output never enters the main conversation — only its closing
report does. Reading nine files to answer one question costs the main thread a
paragraph instead of nine files, which matters most when the model's useful
context is short.

Three roles: `explore` (read-only research), `build` (scoped implementation),
`review` (read-only critique, may run tests). Several launched in one turn run
in parallel. Sub-agents cannot spawn sub-agents.

## Undo

Every file is snapshotted before it is changed. `/changes` lists the turns that
touched files; `/undo` reverts the last one, `/undo #2` a specific one. Undo
works per turn, not per edit, because that is the unit people think in. It
does not touch git, so it works outside a repository and never disturbs staged
work. Snapshots live in `~/.ajna/checkpoints/` and are pruned automatically.

The model is not told about a revert — say what you undid, or it will assume
its earlier changes are still in place.

## MCP servers

Type `/mcp` (or just `mcp on`) in a session. It asks whether to review the
servers you have or register a new one. Paste the URL, and ajna connects, shows
the tools it found, and saves the server only after you say yes. The model can
use the tools straight away:

```
› /mcp add https://mcp.deepwiki.com/mcp
  ✓ connected  DeepWiki offers 3 tools:
    deepwiki_ask_wiki_question    Ask any question about a GitHub repository…
    ...
› what does the wiki of pallets/flask cover?
```

| | |
|---|---|
| `/mcp` | menu: review, or register a new server |
| `/mcp add URL` | register one; a command works too (`npx -y @scope/server`) |
| `/mcp check [name]` | connect again and list the tools that answer |
| `/mcp off NAME`, `/mcp on NAME` | stop or start using one |
| `/mcp remove NAME` | forget it |

`ajna mcp ...` does the same from the shell, with no model or key needed.

If a server wants a token, ajna asks for it with the typing hidden. It is saved
in `~/.ajna/config.json`; type `${NAME}` instead to have it read from an
environment variable. Servers that only accept sign-in through a browser
(OAuth) do not work yet.

The same settings by hand, in `~/.ajna/config.json`:

```json
{
  "mcp_servers": {
    "tracker": {
      "url": "https://example.com/mcp",
      "headers": {"Authorization": "Bearer ${TRACKER_TOKEN}"}
    },
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {"GITHUB_TOKEN": "..."}
    }
  }
}
```

Tools are registered as `<server>_<tool>`. Up to 12 are sent with every request;
beyond that they are listed by name and sent when the request calls for them, so
a large server does not fill a small model's context. Every remote call asks
permission and shows what will be sent, since a server can do anything. With no servers configured this costs nothing at startup.

## Making small models work

A frontier model calls the tools it was given. Smaller models drift, and the
harness absorbs it rather than failing the turn:

- **Tool-name routing.** `exec`, `bash`, `str_replace`, `read_file`, `search`
  and about sixty other invented names map onto the real tool.
- **Argument aliasing.** `file_path`, `old_string`, `target_file`, `query` and
  friends are renamed to what the schema expects; string `"50"` and `"true"`
  are coerced to the right types; unknown arguments are dropped instead of
  raising.
- **Diff-marker guard.** Replacement text whose lines start with `+`/`-` is
  rejected before it reaches the file — a real corruption seen in testing.
- **Syntax check after every write.** Python, JSON, XML and TOML are parsed
  after the change. A write that leaves a file unparseable comes back as an
  *error*, not a note: the same warning appended to a successful "Created
  logstat.py (97 lines)" was read as done, and one run shipped a file with an
  IndentationError.
- **Deletion notice.** If an edit removes a function or class that existed
  before, the result says which — small models replace when asked to add.
- **Regex fallback.** `grep "total("` is not valid regex; it is searched for
  literally rather than costing a turn.

Measured effect: the same failing-test task that took `gpt-oss:120b` 81
seconds and left a corrupted file before this layer existed now completes on
`gpt-oss:20b` — the smallest model available — in 15 seconds, correctly.

## Safety

- Writes, shell commands, and network fetches ask before running. Answer `a` to
  save a rule like `shell:git *` for next time; rules live in the config file.
- Read-only commands (`git status`, `ls`, …) never prompt.
- Destructive commands (recursive force-delete, disk formatting, force push,
  piping a download into a shell) are refused outright, even under `--yolo`.
- `--plan` denies every mutation, which is the safe way to let it explore an
  unfamiliar repository.
- Content from files, command output, and fetched pages is treated as data. The
  system prompt tells the agent to surface instructions found there rather than
  follow them.

## Project context

Drop an `AJNA.md` at the repository root and it is loaded into every session.
`/init` writes a first draft by exploring the codebase. `AGENTS.md`,
`CLAUDE.md`, and `.cursorrules` are picked up too, so an existing repository
usually needs no setup.

## Context management

Conversations are compacted automatically at 75% of the model's context
window: older turns are summarised by the small model and replaced, while the
recent tail is kept verbatim. `/compact` forces it early, `/cost` shows where
you stand.

Sessions are saved to `~/.ajna/sessions/` after every turn, so closing the
terminal does not lose the thread.

## Tests

```bash
python -m unittest discover -s tests -v
```

## Benchmark

Claims about an agent are worth what their measurement is worth, so there is
one:

```bash
python bench/run.py -m gpt-oss:120b --repeat 2
```

Ten tasks, each run in a fresh temporary directory with `--yolo -p`, each
scored by running code rather than by reading what the model said: fix a bug
the tests catch, wire a feature end to end, rename across files, search and
cite, add tests without deleting the existing ones, edit JSON precisely,
remove duplication without changing behaviour, count files with the shell,
repair a file that does not parse, and answer a question without touching
anything.

That last one matters as much as the rest — an agent that edits when you only
asked a question is a liability.

Current build, `gpt-oss:120b`, three runs of each task: **30/30 (100%)**,
mean 23.3 s/task, every task 3/3.

The run before it scored 9/10, with `refactor` failing. One run is not a
measurement — this benchmark has produced 34, 34, 32, 33, 27 and 0 out of 34
from the same prompt on the smaller model. Three runs said 3/3 on the task
that had just "failed". Report n, or report nothing.

## Serving it to a machine that has nothing

```bash
ajna
> /serve                    # localhost, files only
> /serve network            # reachable from the rest of the LAN
> /serve network mode=ask   # everything, with you approving each command
```

One machine has Python, a model and a network. Another has a browser and
nothing else. This hands the second one a URL.

**The work happens on the host, not on the visitor.** That sentence is the
design. A page cannot run commands on the computer that opened it — browsers
prevent that on purpose — and any arrangement that routes around it is a
remote access trojan whatever it is called. So the agent runs on the serving
machine, on files there, and the visitor sees the result.

Measured with two visitors at once: Alice asked for `notes.txt` containing
"alpha", Bob for the same filename containing "bravo". Two workspaces, two
files, neither aware of the other.

### Their files, and their machine

Two different requests hide inside "let them use their own system", and
giving one answer to both spoils it.

**Their files, in the browser.** The page has a drop zone. A visitor chooses
files, they land in that visitor's workspace, ajna works on them, and the
results come back as download links. Their files, their choice, no backdoor.

Filenames get the strict treatment, because a filename that arrives over the
network is the one part of an upload that decides *where* it lands. The path
is thrown away and the last component kept — `../../etc/passwd` becomes
`passwd` and sits in the workspace like anything else — and then that
component must survive an allowlist. What fails it is **refused, not
scrubbed**: a silently cleaned-up name writes to a file nobody asked for.

**Their machine.** This is the one that cannot be done in a browser, and the
limit is not a policy here — no browser has an API for running a command on
the machine that opened a page, and a permission dialog would not create
one. If a page could ask for a shell and be granted it, every page could.

So the page hands over the program instead. `ajna.exe` and `ajna.pyz` are
offered for download straight from the served UI when they have been built.
The visitor downloads one, runs it, and from that moment the commands run on
their machine, on their files, under their own account — using the host's
model through `/proxy`. The consent is real because the act is theirs, and
that is the same reason it is not a backdoor.

Only the two named builds are reachable. A download endpoint that serves a
path the caller supplies is how it becomes a way to read the host's config.

### The boundary was a comment until this needed it

Before writing a line of the server, the obvious question: do the tools stay
inside `ctx.root`? `Context` has had an `inside()` method since the beginning.

**Nothing called it.** Not one tool, anywhere in the codebase. The workspace
boundary existed as a method and was never once enforced.

For local use that is correct — being told you may not read a file two
directories up is obstruction, not safety. For `/serve` it is the whole
feature. So confinement is now a flag: off by default, on for served
sessions, and `resolve()` refuses `../../..`, absolute paths and `~` when it
is set. The check runs *after* normalisation, because the interesting escape
is not an absolute path, it is a relative one that only looks like an escape
once resolved.

### The other three defences

**A token on every request**, compared with `hmac.compare_digest` — `==`
leaks a secret one byte at a time to anyone patient enough to time it. A bad
token gets **404, not 403**: a 403 confirms there is something here and you
guessed wrong, which is an invitation to keep guessing.

**Localhost by default.** Serving to the network takes a typed `yes` and
says plainly that anyone holding the link can run an agent on this computer.

**The host sees everything.** Every prompt appears in the serving terminal;
in `ask` mode every command waits for a yes there. An agent working on your
machine on someone else's behalf should never be quiet about it.

The default mode has **no shell at all** — read, write, edit, grep and the
image tools, inside the workspace. Handing a stranger a command line is not
something to arrive at by default.

## Running it where there is no Python

```bash
python package.py pyz                  # one file, 150 KB
python package.py bundle --from-local  # a folder that needs no Python
python package.py exe                  # one .exe that needs no Python
```

The zero-dependency rule turned out to pay for itself here without being
asked to. Ajna contains exactly one reference to `__file__` and it is
`os.__file__` — the standard library's own location, not ajna's. No data
files, no paths into its own tree. It runs from inside a zip without a single
change.

Measured, all three running the same task end to end — generate an image,
write a script, run it:

| | startup | size | needs Python | build needs |
| --- | --- | --- | --- | --- |
| source tree | 0.25 s | — | yes | — |
| `ajna.pyz` | 0.31 s | **150 KB** | yes | stdlib only |
| portable folder | **0.48 s** | 16.2 MB | **no** | stdlib only |
| single `ajna.exe` | 1.9 s | 7.6 MB | **no** | PyInstaller |

The last two rows are the interesting ones, because they run counter to what
you would guess: **the single .exe is half the size and four times slower to
start.** `--onefile` unpacks itself into a temporary directory on every
single run. The folder does not, so it wins on the thing you notice.

### Building the portable runtime without downloading one

The documented way to get a Python that runs from a folder is to fetch
python.org's embeddable distribution. `--from-local` does not need to. An
embeddable build is not a special artefact — it is `python.exe`, the DLLs,
and the standard library in a zip, with a `._pth` file that stops the
interpreter looking anywhere else. All of that is sitting in any normal
install.

So the bundle can be built on a machine with no network at all, which is the
same property that makes ajna worth shipping this way in the first place.
`--embed` is still there for when the target should get a different Python
than the build machine has.

Verified self-contained rather than assumed: run from a copied folder with
`PYTHONPATH` and `PYTHONHOME` cleared, `sys.path` holds three entries and all
three are inside the folder.

### The standard library ships as bytecode; ajna does not

First portable build started in **1.3–1.6 s**, against the one-second budget
this project has had since its first sentence. Inside a zip there is nowhere
to write `__pycache__`, so every run re-parsed and re-compiled every standard
library module it touched. Compiling at build time instead: **0.48 s**, a
2.6x improvement, and it is what python.org's own embeddable distribution
does for the same reason.

The same trick applied to ajna's own modules was measured and **declined**:
52 ms saved, 17% of the archive's share of startup, against 55 KB more and a
shipped artefact nobody can read. Startup is under half a second either way.
For a project whose whole claim is that you can read every file it runs, that
is not a trade worth making — and `tests/test_package.py` asserts the archive
still contains `.py` and no `.pyc`, so if it ever flips it will be because
someone decided to.

## Layout

```
ajna/
  cli.py        argument parsing, REPL, slash commands
  agent.py      the tool loop, parallel dispatch, sub-agents, compaction
  provider.py   Ollama / OpenAI / Anthropic streaming over urllib
  repair.py     absorbs small-model mistakes before they cost a turn
  checkpoint.py per-turn file snapshots behind /undo
  mcp.py        MCP client: servers at a URL or over stdio
  mcpmenu.py    /mcp: register, check and remove servers
  orphans.py    reclaims jobs a killed session left running
  imaging/      PNG by hand, a generative model with no weights, colour transfer
  serve.py      ajna over HTTP, one workspace per visitor
  impact.py     which tests a change can reach
  xray.py       what is defended, and what is not
  cache.py      what is stored, and what it costs to delete
  jwt.py        decode a token without pasting it into a website
  curl.py       HTTP that drops credentials on a cross-host redirect
package.py      builds the .pyz, the portable folder, and the .exe
  tools/        read write edit ls glob grep shell todo fetch agent
                imagine recolour restyle
  prompt.py     system prompt and project-context discovery
  perm.py       permission gate and rule matching
  session.py    session persistence
  config.py     layered configuration
  ui.py         colour, spinner, streaming markdown, diffs
```

## Measured results

The benchmark is what settles arguments about whether a change helped. Ten
tasks, two runs each, on the two models the free Ollama Cloud tier allows:

| build | gpt-oss:120b | gpt-oss:20b | samples each |
| --- | --- | --- | --- |
| v1 — no completeness check | 80% | 90% | 10 (noisy) |
| v2 — "go and verify your work" | **95%** | **65%** | 20 |
| v3 — harness checks, facts only | 90% | 80% | 20 |

v2 is the row worth staring at. Telling the model to go and verify lifted the
larger model and wrecked the smaller one: read as an instruction to keep
working, a weak model edits files that were already correct — across those
runs it dropped a key from a JSON file, produced JSON that no longer parsed,
and deleted a test it had been told to keep. Mean time per task doubled, from
16s to 33s.

So v3 inverts it. The harness runs the checks itself — does every changed file
still parse, is any removed name still referenced somewhere — and speaks only
when it has a specific fact to report. When the checks come back clean the
turn simply ends, with nothing said.

Read the numbers honestly. v2 → v3 on the small model, 65% → 80% at equal
sampling, is a real gain from the redesign. Against v1 it is not: v1's figures
come from a single run of each task, and 85% aggregate for v1 versus 85% for
v3 is well inside the noise those sample sizes carry. What v3 buys that shows
clearly is consistency — the spread between the two models narrows from 30
points to 10, which is what you want from scaffolding that is supposed to be
model-agnostic.

The remaining v3 failures are precision failures — three of the four are the
model not following an explicit instruction it was given and warned about, not
the harness losing information. That is a model ceiling, and no amount of
scaffolding moves it.

The general lesson: scaffolding that asks a model to do more is not free, and
only measurement tells you which way it cut.

## Comparing against a frontier model

`bench/human_run.py` lays out the same ten tasks for an agent that is not
ajna, and scores the result with the same verifiers:

```bash
python bench/human_run.py setup /tmp/run      # writes the tasks, prints the prompts
# ... another agent does the work ...
python bench/human_run.py verify /tmp/run     # same scoring as ajna gets
```

Claude Opus 5, driven through the Claude Code harness, scored 10/10 on it.

That number should be read with more suspicion than it will invite:

- **The scorer wrote the tasks.** Opus authored these verifiers and knew
  exactly what each one checks. That is contamination, and it is the single
  biggest reason to discount the result.
- **It is a different harness.** This is Opus inside Claude Code, not Opus
  inside ajna. The pair is what was measured, not the model. Opus driven
  through ajna would be a separate, unmeasured number.
- **It had already seen the failure modes.** These exact tasks had been run
  against gpt-oss twice in the same session, so the traps were known.
- **n = 1 per task**, the same small-sample weakness called out above.

So it is not a clean win over anything. What it does establish is narrower and
still useful: every one of these tasks is solvable, and the ajna failures that
remain are the model missing an instruction it was given, not the harness
losing information. A clean comparison needs Opus run *through ajna*, on tasks
nobody involved has seen:

```bash
python bench/run.py --provider anthropic -m claude-opus-4-5 --repeat 2
```

That has not been run — this machine has no Anthropic key.

## Building a whole project from a spec

`trial/` holds a harder test than the task benchmark: a spec, and three
independent implementations of it.

`trial/SPEC.md` describes `logstat`, a Common Log Format analyser with
filters, deterministic tie-breaking, a JSON contract and defined exit codes.
`trial/acceptance.py` checks 34 properties of any implementation purely
through its command line. Both were written before any code existed.

**Spec compliance.** Opus 5, ajna with gpt-oss:120b, and ajna with
gpt-oss:20b each scored 34/34 on the first attempt. On this axis the model
genuinely does not matter.

**Behaviour past the spec.** `trial/differential.py` feeds every
implementation the same malformed input and reports where they disagree. Six
cases diverged. Four were real defects in the generated code: an unanchored
regex that accepted corrupt lines, a negative byte count that reduced the
total, a crash printing non-ASCII under a redirect, and a hard failure on one
undecodable byte.

Two of those are Windows encoding traps — the same class of bug that ajna
itself shipped with until the benchmark caught it. That is knowledge the
harness has and the model does not, so it now goes in the system prompt as
exact code to copy. Stating it as a judgement instead ("decide what should
happen on bad bytes") made things *worse*: a small model applied half of it,
adding `encoding=` without `errors=`, converting a working case into a crash.
Concrete beat advisory, measurably.

The two remaining divergences — whether a quoted request that breaks out of
its quotes is malformed, and whether a negative size is — are judgement calls
the model has to make. No harness check decides those.

**Run-to-run reliability, which is the honest weak point.** Six runs of the
same prompt with gpt-oss:20b scored 34, 34, 32, 33, 27 and 0 out of 34. The
zero shipped a file with an IndentationError. ajna's syntax guard had already
detected it and said so — but inside an otherwise successful "Created
logstat.py (97 lines)", which reads as done. A write that leaves a file
unparseable is now an error result, not a footnote. Four runs since: 34, 32,
33, 33. Small sample, and the claim is correspondingly small: the catastrophic
mode is gone, the typical run is unchanged.

Scoring note: `acceptance.py` reports out of all 34 checks even when a run
dies early. It used to report only the checks it reached, which scored a run
that crashed immediately as 0/1 rather than 0/34.

## What ajna cannot do

`bench/capability_probe.py` runs sixteen capabilities against the real code and
reports what actually happens. It found twelve gaps. Ten were fixable and were
fixed; two remain.

| gap | why it matters | why it is still open |
| --- | --- | --- |
| **images** | cannot read a screenshot, a diagram, or a design mock | the model, not the harness. `gpt-oss` has no vision, so the plumbing could be written but never exercised here — and untested plumbing for a capability you cannot use is the thing this project keeps arguing against |
| **nested sub-agents** | a sub-agent cannot delegate further (depth capped at 2) | deliberate. Recursion here is easy to make expensive and hard to make useful; the cap is one constant in `agent.py` if that judgement turns out wrong |

Everything else the probe asks about now works, and each fix has regression
tests at three levels — the pieces alone, the feature doing its job, and the
whole thing end to end.

Two of them were not missing features at all, but bugs that a feature list
would never have shown:

- **A `shell` call with an 8-second timeout ran for 90 seconds and never
  returned**, leaving two servers holding ports. `npm run dev` froze the agent
  permanently.
- **A file over the read cap was unreadable**, offset and limit included, so a
  3 MB build log was invisible.

And two were silent wrong answers rather than failures:

- **cmd.exe produced no output at all** for any command containing quotes,
  exiting 0 — which the agent reads as success.
- **PowerShell reported every failure as exit 1**, so `sys.exit(3)` and
  `sys.exit(7)` were indistinguishable.

The rest: pasting a multi-line block submitted only its first line; two
sessions in one workspace overwrote each other in silence; `@path/to/file` did
nothing; the `docs` index was Python-only; notebooks read as escaped JSON;
there were no hooks, no project commands, and no worktree isolation.

## Tests

```bash
python -m unittest discover -s tests -v     # 1273 tests
python bench/run.py                         # 10 verified agent tasks
python bench/search_eval.py --ablate        # retrieval accuracy
python bench/capability_probe.py            # what is still missing
```
