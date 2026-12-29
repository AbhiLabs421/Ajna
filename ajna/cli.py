"""Command-line entry point: argument parsing, the REPL, and slash commands."""

import json
import os
import re
import sys
import time

_T0 = time.time()

from . import __version__, commands, config, perm, session, ui
from .agent import Agent
from .checkpoint import Checkpoint
from .provider import Client, ProviderError
from .tools import Context

USAGE = """\
ajna — a fast terminal coding agent

usage:
  ajna                       start an interactive session
  ajna "fix the failing test"
  ajna -p "what does main.py do?"     one-shot, prints and exits
  echo "..." | ajna -p                read the prompt from stdin
  ajna ask ./contracts "what is the notice period?"
                             answer from a folder of documents (PDF, Word,
                             Excel, PowerPoint, text), with every quote
                             checked against the file. Without a model it
                             shows the matching passages.
  ajna search "gold price today"
                             search the web and print the results; no model
                             and no key needed (keep the quotes)
  ajna pdf report.md         make a PDF from a .md, .docx, .txt, .html, .xlsx
                             or .csv file; no model needed
  ajna video script.md       make a narrated video (MP4) from text, markdown or
                             a .json script; `ajna video new` writes a sample,
                             `ajna video avatars` draws the presenters
        --avatar NAME --voice NAME --tall --1080 --theme NAME
  ajna mcp                   review MCP servers or register one by its URL;
                             `ajna mcp add URL` and `ajna mcp check` in one go
  ajna testcases brs.docx [out.xlsx] [--template company.xlsx]
                             write test cases from a requirements document,
                             and list the requirements left without one
  ajna brs new [name.docx]   start a BRS: a Word document with sample rows
  ajna pdf new invoice       start an invoice: fill in invoice.json, then
                             ajna pdf invoice.json

options:
  -p, --print            non-interactive; print the answer and exit
  -m, --model MODEL      model to use for this run
      --provider NAME    ollama | ollama-local | openai | anthropic | groq |
                         together | openrouter
      --base-url URL     override the provider endpoint
      --key KEY          API key for this run
      --no-proxy         ignore this machine's HTTP_PROXY entirely
      --intercept [WHERE]  send every request through a proxy you can read,
                         so Burp or mitmproxy sees the traffic with no
                         certificate setup. Default 127.0.0.1:8080.
                         Turns OFF certificate verification -- say so out
                         loud, and only while you are looking.
      --install          copy this into place and add it to your PATH,
                         so `ajna` works from any terminal
      --uninstall        undo that
  -c, --continue         resume the most recent session in this directory
  -r, --resume [ID]      resume a session by id (no id: pick from a list)
      --plan             read-only: the agent may look but not change anything
      --yolo             skip every permission prompt
  -C, --cwd DIR          run against a different directory
      --shell NAME       powershell | cmd | bash | sh | zsh | auto
      --worktree [NAME]  work in a separate git checkout on its own branch,
                         leaving your files untouched
      --lang STYLE       reply language: hinglish | hindi | english | auto
      --no-key           this endpoint needs no API key (local servers,
                         internal gateways) — stop asking for one
      --setup            configure provider, key, and model
      --no-color         plain output
  -v, --version
  -h, --help

inside a session, type /help for slash commands.
"""

HELP = """\
  /help              this list
  (write @path/to/file anywhere in a message to attach that file)
  /model [name]      show or switch the model
  /models            list models the provider offers
  /clear             wipe the conversation and start fresh
  /compact           summarise the conversation to free context
  /cost              tokens and requests used this session
  /tools             list available tools
  /undo [#n]         revert the file changes from the last turn (or turn n)
  /changes           list the turns that changed files
  /review [what]     send an adversarial reviewer over the changes
  /cyber [dir]       find vulnerabilities and prove each one by running it
  /audit [quick|standard|deep] [dir] [budget=N] [out=DIR]
                     multi-agent security audit: recon, one hunter per attack
                     class, a skeptic verifier per finding, report files
  /attack <url>      attack a login endpoint you own, and prove what gets in
  /forge <url> <tok> does the server verify its tokens, or only decode them?
  /imagine [dir]     make a new image from a folder of PNGs, no model needed
  /library <folder> <question>
                     answer from your documents, every quote checked
  /search <words>    search the web and show the results, without the model
  /testcases <brs> [out.xlsx] [--template x.xlsx]
                     test cases from a requirements document
  /brs new [name]    start a BRS document in Word
  /pdf <file> [out]  make a PDF from a document, sheet or invoice.json
  /video <file>      make a narrated video from a script or text file
  /xray [file]       show what is defended and what is not, or one file's blast radius
  /jwt <token>       decode a JWT here, without pasting it into a website
  /curl <url>        one HTTP request, and exactly what came back
  /cache [clear]     what ajna has stored, and what is safe to delete
  /serve [network]   hand out a URL so a browser-only machine can use this one
  /proxy [network]   lend this machine's model access, without the key
  /decode BLOB       make sense of bytes a proxy showed you: peels
                     base64, gzip, url-encoding, UTF-16, JWTs, then
                     reads the JSON or protobuf inside. @file works.
  /wiretap PROGRAM   run another program with its traffic pointed at
                     Burp (--to), or its TLS keys written out for
                     Wireshark (--keylog FILE). Your own programs only.
  /prove [command]   check the last change against a test, before and after
  /lang [style]      reply language: hinglish, hindi, english, or your own words
  /mcp               review MCP servers, or register one by its URL
                     (/mcp add URL, /mcp check, /mcp help)
  /shell [name]      choose the shell commands run in
  /plan              read-only mode: look but do not touch
  /auto              stop asking for permission this session
  /ask               go back to asking for permission
  /init              write an AJNA.md describing this project
  /sessions          list recent sessions
  /resume <id>       load a previous session
  /cwd [dir]         show or change the working directory
  /config            show the resolved configuration
  /exit              leave (Ctrl-D also works)
"""

FLAGS_WITH_VALUE = {
    "-m": "model", "--model": "model",
    "--provider": "provider", "--base-url": "base_url",
    "--key": "api_key", "-C": "cwd", "--cwd": "cwd",
    "--shell": "shell", "--lang": "language", "--language": "language",
}


def choose_shell(cfg, force=False):
    """Ask once which shell to run commands in, then remember the answer.

    Whatever is chosen is the only shell used — pick cmd and every command
    goes through cmd.exe, and the model is told to write cmd syntax.
    """
    from .tools import shell as shell_mod

    installed = shell_mod.available()
    if not installed:
        return cfg.get("shell") or "auto"
    if cfg.get("shell") and not force:
        return cfg["shell"]
    if not sys.stdin.isatty():
        return cfg.get("shell") or "auto"

    ui.out("")
    ui.out("  " + ui.c("Which shell should ajna run commands in?", "bold"))
    ui.out("  " + ui.c("Only the one you pick is used.", "grey"))
    ui.out("")
    options = list(installed) + ["auto"]
    for i, kind in enumerate(options, 1):
        note = ("follow this machine's default (%s)" % shell_mod.default_kind()
                if kind == "auto" else shell_mod.SHELL_SPECS[kind][2].split(".")[0])
        marker = ui.c(" ← current", "bcyan") if kind == cfg.get("shell") else ""
        ui.out("  %s %-12s %s%s" % (ui.c("%d)" % i, "bcyan"), kind,
                                    ui.c(note, "grey"), marker))
    ui.out("")

    # The default has to be whatever is already in force. It used to be
    # options[0] with a hardcoded "[1]" in the prompt, which meant the menu
    # printed "← current" beside cmd and then pressing Enter silently moved
    # you to PowerShell. A confirmation whose default undoes your setting is
    # worse than no confirmation.
    current = cfg.get("shell")
    default = current if current in options else options[0]
    position = options.index(default) + 1
    try:
        answer = input(ui.c("  choose [%d]: " % position, "byellow")).strip()
    except (EOFError, KeyboardInterrupt):
        ui.out("")
        answer = ""

    chosen = default
    if answer.isdigit() and 1 <= int(answer) <= len(options):
        chosen = options[int(answer) - 1]
    elif answer.lower() in options:
        chosen = answer.lower()

    cfg["shell"] = chosen
    try:
        cfg.save()
    except OSError:
        ui.warn("could not save the shell choice")
    ui.info("shell → %s" % shell_mod.describe(chosen).split(" — ")[0])
    return chosen


def parse_args(argv):
    """Hand-rolled parsing; argparse costs more startup time than it earns."""
    opts = {
        "print": False, "continue": False, "resume": None, "mode": "ask",
        "setup": False, "cwd": None, "color": None, "prompt": [],
        "overrides": {}, "worktree": False, "worktree_name": None,
        "no_key": False,
    }
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            sys.stdout.write(USAGE)
            raise SystemExit(0)
        if arg in ("--install", "--uninstall"):
            from . import install as install_mod
            lines, code = (install_mod.install() if arg == "--install"
                           else install_mod.uninstall())
            for line in lines:
                sys.stdout.write(line + "\n")
            raise SystemExit(code)
        if arg in ("-v", "--version"):
            # The build stamp matters more than the number: every release
            # calls itself 0.1.0, so three colleagues on three different
            # exes all report the same version and a bug report cannot be
            # matched to what they are actually running.
            from . import crash
            sys.stdout.write("ajna %s (build %s)\n"
                             % (__version__, crash.build_stamp()))
            raise SystemExit(0)
        if arg in ("-p", "--print"):
            opts["print"] = True
        elif arg in ("-c", "--continue"):
            opts["continue"] = True
        elif arg in ("-r", "--resume"):
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                i += 1
                opts["resume"] = argv[i]
            else:
                opts["resume"] = "?"
        elif arg == "--intercept":
            # Set in the environment rather than carried through the call
            # chain: every module that talks to the network already reads it
            # there, and it survives into a frozen build unchanged.
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                i += 1
                os.environ["AJNA_INTERCEPT"] = argv[i]
            else:
                os.environ["AJNA_INTERCEPT"] = "1"
        elif arg == "--no-proxy":
            os.environ["AJNA_NO_PROXY"] = "1"
        elif arg == "--plan":
            opts["mode"] = "plan"
        elif arg == "--yolo":
            opts["mode"] = "auto"
        elif arg == "--worktree":
            opts["worktree"] = True
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                i += 1
                opts["worktree_name"] = argv[i]
        elif arg == "--no-key":
            opts["no_key"] = True
        elif arg == "--setup":
            opts["setup"] = True
        elif arg == "--no-color":
            opts["color"] = "never"
        elif arg in FLAGS_WITH_VALUE:
            if i + 1 >= len(argv):
                ui.err("%s needs a value" % arg)
                raise SystemExit(2)
            i += 1
            key = FLAGS_WITH_VALUE[arg]
            if key == "cwd":
                opts["cwd"] = argv[i]
            else:
                opts["overrides"][key] = argv[i]
        elif arg.startswith("--") and "=" in arg:
            key, _, value = arg[2:].partition("=")
            opts["overrides"][key.replace("-", "_")] = value
        elif arg == "--template" and opts["prompt"][:1] == ["testcases"]:
            opts["prompt"].append(arg)
        elif arg in _VIDEO_OPTIONS and _video_arguments(opts["prompt"]):
            opts["prompt"].append(arg)
        elif arg.startswith("-") and len(arg) > 1:
            ui.err("unknown option %s (try --help)" % arg)
            raise SystemExit(2)
        else:
            opts["prompt"].append(arg)
        i += 1
    return opts


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    opts = parse_args(argv)

    if opts["cwd"]:
        try:
            os.chdir(opts["cwd"])
        except OSError as exc:
            ui.err(exc)
            return 2

    cfg = config.load(opts["overrides"])
    ui.init(opts["color"] or cfg.color)

    if opts["setup"]:
        return setup(cfg)

    if opts["no_key"]:
        cfg["api_key_required"] = False
    made = _pdf_arguments(opts["prompt"])
    if made:
        return _pdf(*made)
    if opts["prompt"][:1] == ["search"] and not opts["print"]:
        if len(opts["prompt"]) < 3:
            return _search(cfg, "".join(opts["prompt"][1:]))
        # Not sent to the web: it may be a request such as `search this code for ...`.
        ui.info('taking that as a request to the model. To search the web: ajna search "%s"'
                % " ".join(opts["prompt"][1:]))
    if _brs_arguments(opts["prompt"]):
        return _new_brs(opts["prompt"][2:])
    if _testcase_arguments(opts["prompt"]):
        return _testcases(cfg, opts["prompt"][1:])
    if _video_arguments(opts["prompt"]):
        return _video(opts["prompt"][1:])
    if opts["prompt"][:1] == ["mcp"]:
        from . import mcp, mcpmenu
        if mcpmenu.is_command(opts["prompt"]):
            try:
                return mcpmenu.run(cfg, opts["prompt"][1:])
            except (OSError, ValueError) as exc:
                ui.err(exc)
                return 1
            finally:
                mcp.shutdown()
    asked = _ask_arguments(opts["prompt"])
    if asked:
        return _library(cfg, *asked)
    if config.needs_key(cfg):
        ui.warn("no API key configured for provider %r" % cfg.provider)
        ui.out(ui.c("  if this endpoint does not need one, start with --no-key",
                    "grey"))
        if sys.stdin.isatty():
            return setup(cfg)
        ui.err("set AJNA_API_KEY, pass --no-key, or run: ajna --setup")
        return 2

    # Asked once, on the first interactive run; -p and pipes never block on it.
    if not opts["print"] and sys.stdin.isatty():
        choose_shell(cfg)

    # A session that was killed rather than closed leaves its servers holding
    # their ports, and the next run then fails for no visible reason.
    from . import orphans
    for command in orphans.sweep():
        ui.note("stopped %s, left running by an earlier session" % command)

    tree = None
    if opts["worktree"]:
        from . import worktree as worktree_mod
        try:
            tree = worktree_mod.create(os.getcwd(), opts["worktree_name"])
        except worktree_mod.WorktreeError as exc:
            ui.err(exc)
            return 2
        os.chdir(tree.path)
        ui.info("working in a separate checkout on branch %s" % tree.branch)
        ui.out(ui.c("  %s" % tree.path, "grey"))
        ui.out(ui.c("  your own files are untouched", "grey"))

    root = os.getcwd()
    sid = session.new_id(root)
    permissions = perm.Permissions(cfg, opts["mode"])
    marks = None
    if cfg.get("checkpoints", True):
        from .checkpoint import prune
        prune()
        marks = Checkpoint(sid, root)
    ctx = Context(root, cfg, permit=permissions, checkpoint=marks)
    if cfg.get("mcp_servers"):          # before the agent, whose instructions list the tools
        from . import mcp
        mcp.connect_all(cfg, quiet=True)
        if opts["print"]:
            for name, why in mcp.FAILED.items():
                ui.warn("mcp %s: %s" % (name, why))
    agent = Agent(cfg, ctx)

    if opts["continue"]:
        sid = _restore(agent, session.latest(root)) or sid
    elif opts["resume"]:
        target = opts["resume"]
        if target == "?":
            target = _pick_session(root)
        if target:
            sid = _restore(agent, target) or sid

    # Set after any restore, so recall keeps writing to the session actually
    # in use. From here a compaction archives what it drops instead of losing
    # it; the id is the session id so the two stay together on disk.
    agent.recall_id = sid

    prompt_text = " ".join(opts["prompt"]).strip()
    try:
        if opts["print"] or not sys.stdin.isatty():
            if not prompt_text and not sys.stdin.isatty():
                prompt_text = sys.stdin.read().strip()
            if not prompt_text:
                ui.err("nothing to do: pass a prompt or pipe one in")
                return 2
            return one_shot(agent, sid, root, prompt_text,
                            permissions, marks)

        return repl(agent, sid, root, prompt_text, permissions, marks)
    finally:
        if "ajna.mcp" in sys.modules:       # one may have been registered while running
            sys.modules["ajna.mcp"].shutdown()
        from . import procs
        stopped = procs.stop_all()
        if stopped:
            ui.info("stopped %d background job%s"
                    % (stopped, "" if stopped == 1 else "s"))
        if tree is not None:
            _finish_worktree(tree)


# --- run modes --------------------------------------------------------------

def one_shot(agent, sid, root, prompt_text, permissions=None, marks=None):
    # A slash command is an instruction to ajna, not a question for the
    # model. Without this, `ajna -p "/cache clear"` handed those words to the
    # model, which read them as a request and went and did something else --
    # wrong, and silently so. It also makes the commands reachable from a
    # batch file, which is the only way to use them without a terminal.
    if prompt_text.strip().startswith("/"):
        action = slash(agent, prompt_text.strip(), root, permissions, marks)
        session.save(sid, root, agent.messages, {"model": agent.cfg.model})
        return 0 if action != "unknown" else 2

    # Nobody is going to answer a clarifying question here: whatever this
    # turn leaves behind is the entire result.
    agent.unattended = True
    try:
        text = agent.run(prompt_text)
    except ProviderError as exc:
        ui.err(exc)
        return 1
    except KeyboardInterrupt:
        return 130
    session.save(sid, root, agent.messages, {"model": agent.cfg.model})
    if not text.strip():
        return 1
    return 0


_MENTION = None


def expand_mentions(text, ctx, max_bytes=120000):
    """Inline files the user referred to as @path.

    Saves a round trip — the model would otherwise spend a tool call reading
    what the user has already pointed at — and marks the file as read, so an
    edit to it can go ahead immediately rather than being refused for not
    having been read this session.
    """
    global _MENTION
    if "@" not in text:
        return text, []
    if _MENTION is None:
        import re
        # Deliberately conservative: an @ that starts a word, followed by
        # something that looks like a path. Email addresses and decorators
        # have a character before the @, so they are left alone.
        _MENTION = re.compile(r"(?:^|(?<=\s))@([\w./\\~-]+(?:\.\w+)?)")

    from .tools.files import _read_text

    attached, seen = [], set()
    budget = max_bytes
    for match in _MENTION.finditer(text):
        raw = match.group(1).rstrip(".,;:)")
        target = ctx.resolve(raw)
        if target in seen or not os.path.isfile(target):
            continue
        seen.add(target)
        body, _style, error = _read_text(target)
        if error or body is None:
            ui.warn("could not attach %s: %s" % (raw, error or "unreadable"))
            continue
        if len(body) > budget:
            body = body[:budget] + "\n… (truncated)"
        budget -= len(body)
        try:
            ctx.read_files[target] = os.path.getmtime(target)
        except OSError:
            pass
        attached.append((ctx.rel(target), body))
        if budget <= 0:
            break

    if not attached:
        return text, []

    blocks = "\n\n".join("<file path=%r>\n%s\n</file>" % (path, body)
                         for path, body in attached)
    for path, _ in attached:
        ui.out(ui.c("  attached %s" % path, "grey"))
    return "%s\n\n%s" % (text, blocks), [p for p, _ in attached]


def read_input(prompt):
    """Read one message, which may span several lines.

    A pasted stack trace or code block arrives as many lines in quick
    succession, and plain input() submits the first one as the whole prompt —
    the single most common thing anyone does with a coding agent, broken.

    Two ways in. A line ending in a backslash continues explicitly. Otherwise,
    lines that arrive within a few milliseconds of each other are a paste, not
    typing, so they are gathered until the burst stops. A human cannot type a
    second line that fast; a terminal pasting one always does.
    """
    first = input(prompt)
    if not first.strip():
        return first

    lines = [first]
    if first.rstrip().endswith("\\"):
        lines[0] = first.rstrip()[:-1]
        while True:
            more = input(ui.c("… ", "grey"))
            if not more.rstrip().endswith("\\"):
                lines.append(more)
                break
            lines.append(more.rstrip()[:-1])
        return "\n".join(lines)

    if not sys.stdin.isatty():
        return first

    import select

    while True:
        try:
            if hasattr(select, "select") and os.name != "nt":
                ready, _, _ = select.select([sys.stdin], [], [], 0.02)
                if not ready:
                    break
            else:
                # No select() on Windows pipes, so peek at the buffer instead.
                if not _windows_input_pending():
                    break
            line = sys.stdin.readline()
            if not line:
                break
            lines.append(line.rstrip("\r\n"))
        except (OSError, ValueError):
            break
    return "\n".join(lines)


def _windows_input_pending(timeout=0.02):
    """Is there more already-typed input waiting on the console?"""
    try:
        import msvcrt
    except ImportError:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if msvcrt.kbhit():
            return True
        time.sleep(0.002)
    return False


def repl(agent, sid, root, first_prompt, permissions, marks=None):
    _banner(agent, root)
    _install_readline()
    pending = first_prompt
    interrupts = 0

    while True:
        if pending:
            line, pending = pending, ""
        else:
            try:
                line = read_input(ui.c("› ", "bcyan")).strip()
                interrupts = 0
            except KeyboardInterrupt:
                interrupts += 1
                ui.out("")
                if interrupts >= 2:
                    ui.info("bye")
                    return 0
                ui.info("press Ctrl-C again to exit, or /exit")
                continue
            except EOFError:
                ui.out("")
                return 0

        if not line:
            continue

        if line[:3].lower() == "mcp":       # `mcp on`, without the slash
            from . import mcpmenu
            if mcpmenu.is_command(line.split()):
                line = "/" + line
        if line.startswith("/"):
            action = slash(agent, line, root, permissions, marks)
            if action == "exit":
                _persist(agent, sid, root)
                return 0
            continue

        if marks:
            marks.begin_turn(line[:60])
        prompt_body, _attached = expand_mentions(line, agent.ctx)
        try:
            agent.run(prompt_body)
        except ProviderError as exc:
            ui.err(exc)
        except KeyboardInterrupt:
            agent.cancel.set()
            ui.out("")
            ui.info("interrupted")
        _persist(agent, sid, root)
        _status(agent)


def _persist(agent, sid, root):
    session.save(sid, root, agent.messages,
                 {"model": agent.cfg.model, "usage": agent.client.usage})


# --- slash commands ---------------------------------------------------------

def slash(agent, line, root, permissions, marks=None):
    parts = line[1:].split(None, 1)
    cmd = parts[0].lower() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""
    cfg = agent.cfg

    if cmd in ("exit", "quit", "q"):
        return "exit"

    if cmd == "help":
        ui.out(HELP)
        custom = commands.discover(root)
        if custom:
            ui.out("  " + ui.c("project commands:", "grey"))
            for name in sorted(custom):
                item = custom[name]
                ui.out("  /%-16s %s" % (name, ui.c(item.description[:52], "grey")))
            ui.out("")

    elif cmd == "model":
        if arg:
            cfg.model = arg
            agent.system = _rebuild_prompt(agent, root)
            ui.info("model → " + arg)
        else:
            ui.out("  model: %s\n  small: %s\n  provider: %s"
                   % (cfg.model, cfg.small_model, cfg.provider))

    elif cmd == "models":
        spinner = ui.Spinner("listing models").start()
        names = agent.client.models()
        spinner.stop()
        if not names:
            ui.warn("provider did not return a model list")
        else:
            for name in names:
                mark = ui.c(" ←", "bcyan") if name == cfg.model else ""
                ui.out("  " + name + mark)

    elif cmd == "clear":
        agent.reset()
        ui.info("conversation cleared")

    elif cmd == "compact":
        if not agent.compact():
            ui.info("nothing to compact yet")

    elif cmd == "cost":
        usage = agent.client.usage
        ui.out("  requests: %d\n  input tokens: %s\n  output tokens: %s\n"
               "  context now: ~%s tokens (%d messages)"
               % (usage["requests"], "{:,}".format(usage["in"]),
                  "{:,}".format(usage["out"]),
                  "{:,}".format(agent.tokens()), len(agent.messages)))

    elif cmd == "tools":
        from . import tools as tools_mod
        tools_mod.load()
        for name in tools_mod.ORDER:
            tool = tools_mod.REGISTRY[name]
            head = tool.description.strip().splitlines()[0]
            flag = ui.c(" ✎", "byellow") if tool.mutating else ""
            ui.out("  %-8s%s %s" % (ui.c(name, "bcyan"), flag, ui.c(head, "grey")))

    elif cmd == "plan":
        permissions.mode = "plan"
        ui.info("plan mode: reads and searches only, no changes")

    elif cmd == "auto":
        permissions.mode = "auto"
        ui.warn("auto mode: no permission prompts for this session")

    elif cmd == "ask":
        permissions.mode = "ask"
        ui.info("permission prompts back on")

    elif cmd == "shell":
        from .tools import shell as shell_mod
        if arg:
            if arg.lower() not in shell_mod.CHOICES:
                ui.warn("unknown shell %r — choose from %s"
                        % (arg, ", ".join(shell_mod.CHOICES)))
                return None
            cfg["shell"] = arg.lower()
            cfg.save()
            ui.info("shell → " + arg.lower())
        else:
            choose_shell(cfg, force=True)
        agent.system = _rebuild_prompt(agent, root)

    elif cmd in ("lang", "language"):
        _language(agent, arg, root)

    elif cmd == "prove":
        _prove(agent, arg, marks)

    elif cmd == "cyber":
        _cyber(agent, arg, root)
    elif cmd == "audit":
        _audit(agent, arg, root)

    elif cmd == "attack":
        _attack(arg)

    elif cmd == "forge":
        _forge(arg)

    elif cmd == "imagine":
        _imagine(arg, root)

    elif cmd == "search":
        _search(cfg, arg.strip("\"'"))

    elif cmd == "pdf":
        parts = [p.strip("\"'") for p in _split_arguments(arg)]
        made = _pdf_arguments(["pdf"] + parts)
        if made:
            _pdf(*made)
        else:
            ui.err("/pdf <file> [out.pdf], or /pdf new invoice")
    elif cmd in ("brs", "testcases"):
        parts = [cmd] + [p.strip("\"'") for p in _split_arguments(arg)]
        if _brs_arguments(parts):
            _new_brs(parts[2:])
        elif _testcase_arguments(parts):
            _testcases(agent.cfg, parts[1:], agent.client)
        else:
            ui.err("/brs new [name.docx], or /testcases <brs.docx> [out.xlsx] [--template company.xlsx]")
    elif cmd == "video":
        parts = ["video"] + [p.strip("\"'") for p in _split_arguments(arg)]
        if _video_arguments(parts):
            _video(parts[1:])
        else:
            ui.err("/video <script.json or .md> [out.mp4], /video new, or /video avatars")
    elif cmd == "library":
        parts = _split_arguments(arg)
        if len(parts) < 2:
            ui.err("/library <folder or file> <question>")
        else:
            _library(agent.cfg, parts[0].strip("\"'"), " ".join(parts[1:]).strip("\"'"),
                     agent.client, root)
    elif cmd == "xray":
        _xray(arg, root)

    elif cmd == "jwt":
        _jwt(arg)

    elif cmd == "curl":
        _curl(arg)

    elif cmd == "cache":
        _cache(arg)

    elif cmd == "serve":
        _serve(agent, arg, agent.cfg)

    elif cmd == "proxy":
        _proxy(arg, agent.cfg)

    elif cmd == "wiretap":
        _wiretap(arg)

    elif cmd == "decode":
        _decode(arg, agent.ctx)

    elif cmd == "recall":
        _recall(agent, arg)

    elif cmd == "review":
        _review(agent, arg, marks)

    elif cmd == "undo":
        _undo(marks, arg)

    elif cmd == "changes":
        if not marks or not marks.turns():
            ui.info("no file changes recorded this session")
        else:
            for turn in marks.turns():
                item = marks.summary(turn)
                touched = item["changed"] + ["%s (new)" % p for p in item["created"]]
                ui.out("  %s  %s" % (ui.c("#%d" % turn, "bcyan"),
                                     ui.c(item["label"][:50], "grey")))
                ui.out("      " + ", ".join(touched[:8]))

    elif cmd == "mcp":
        from . import mcpmenu
        before = agent.system

        def refresh():
            agent.system = _rebuild_prompt(agent, root)
        try:
            mcpmenu.run(cfg, _split_arguments(arg), refresh)
        except (OSError, ValueError) as exc:
            agent.system = before
            ui.err(exc)

    elif cmd == "init":
        from .prompt import INIT_PROMPT
        agent.run(INIT_PROMPT)

    elif cmd == "sessions":
        items = session.listing(root)
        if not items:
            ui.info("no saved sessions for this directory")
        for item in items:
            ui.out("  %s  %s  %s" % (
                ui.c(item["id"][:15], "bcyan"),
                ui.c("%d turns" % item["turns"], "grey"),
                item["title"]))

    elif cmd == "resume":
        target = arg or _pick_session(root)
        if target and _restore(agent, target):
            ui.info("resumed %s" % target)

    elif cmd == "cwd":
        if arg:
            try:
                os.chdir(os.path.expanduser(arg))
            except OSError as exc:
                ui.err(exc)
                return None
            agent.ctx.root = os.getcwd()
            agent.system = _rebuild_prompt(agent, agent.ctx.root)
            ui.info("cwd → " + agent.ctx.root)
        else:
            ui.out("  " + os.getcwd())

    elif cmd == "config":
        for key in sorted(config.DEFAULTS):
            value = cfg.get(key)
            if key == "api_key":
                value = (value[:6] + "…" + value[-4:]) if value else "(unset)"
            ui.out("  %-16s %s" % (key, value))
        ui.out(ui.c("  config file      %s" % config.CONFIG_PATH, "grey"))

    else:
        custom = commands.discover(root).get(cmd)
        if custom is not None:
            ui.info("%s  (%s)" % (custom.name, custom.scope))
            prompt_body, _ = expand_mentions(custom.render(arg), agent.ctx)
            agent.run(prompt_body)
            return None
        known = sorted(commands.discover(root))
        hint = ("  project commands: " + ", ".join("/" + n for n in known)
                if known else "")
        ui.warn("unknown command /%s — try /help%s" % (cmd, "\n" + hint if hint else ""))
        return "unknown"
    return None


def _language(agent, arg, root):
    """Show or set the language replies come back in."""
    from . import prompt as prompt_mod

    cfg = agent.cfg
    if not arg:
        current = cfg.get("language") or "auto"
        ui.out("  reply language: " + ui.c(current, "bcyan"))
        ui.out("")
        ui.out("  " + ui.c("hinglish", "bcyan")
               + "   Hindi, written in the Latin alphabet")
        ui.out("  " + ui.c("hindi", "bcyan")
               + "      Hindi, in Devanagari — renders badly in most terminals")
        ui.out("  " + ui.c("english", "bcyan") + "    English")
        ui.out("  " + ui.c("auto", "bcyan")
               + "       whatever the model decides")
        ui.out("")
        ui.out(ui.c("  anything else you type is passed to the model as-is,", "grey"))
        ui.out(ui.c("  e.g. /lang reply in short Hinglish, no long paragraphs",
                    "grey"))
        return

    cfg["language"] = arg.strip()
    try:
        cfg.save()
    except OSError:
        ui.warn("could not save the language setting")
    agent.system = _rebuild_prompt(agent, root)
    ui.info("reply language → %s" % cfg["language"])


def _prove(agent, arg, marks):
    """Run the differential check on whatever the last turn changed."""
    from . import proof

    if marks is None:
        ui.warn("checkpoints are off, so there is no 'before' to compare with")
        return
    snapshot = proof.snapshot_from_checkpoint(marks)
    if not snapshot:
        ui.info("nothing has been changed yet — there is nothing to prove")
        return

    command = arg.strip() or proof.guess_command(agent.ctx.root)
    ui.out("")
    ui.out("  " + ui.c("running the test twice: once on the code as it is, "
                       "once on the code as it was", "grey"))
    ui.out("  " + ui.c(command, "bcyan"))

    spinner = ui.Spinner("proving").start()
    try:
        outcome = proof.differential(agent.ctx.root, snapshot, command,
                                     (), agent.cfg)
    finally:
        spinner.stop()

    colour = {"PROVEN": "bgreen", "VACUOUS": "byellow",
              "REGRESSION": "bred", "NOT FIXED": "bred"}.get(
                  outcome.verdict, "byellow")
    ui.out("")
    for i, line in enumerate(outcome.render().splitlines()):
        ui.out("  " + (ui.c(line, colour, "bold") if i == 0 else line))
    ui.out("")

    if not outcome.proven:
        agent.messages.append({
            "role": "user",
            "content": "[The change was checked against the code as it was "
                       "before it.]\n\n" + outcome.render()})


GENERATED_PREFIX = "imagined_"


SERVE_MODES = ("safe", "ask", "open")


def _recall(agent, arg):
    """Show, or write out, the full conversation compaction has dropped.

    A cut still summarises the live context -- that has to happen, the window
    is finite. What changed is that the dropped history is no longer gone:
    this reassembles it whole, archived part then still-live part, and can
    write it to a file so a session that has compacted several times is still
    completely recoverable.
    """
    from . import recall

    stored = recall.archived(agent.recall_id) if agent.recall_id else []
    if not stored:
        ui.info("nothing has been dropped yet -- no compaction so far, so the "
                "whole conversation is still live.")
        return

    whole = recall.reconstruct(agent.recall_id, agent.messages)
    ui.info("%d messages total: %d recovered from %d cut%s, %d still live"
            % (len(whole), len(stored),
               len(recall.segments(agent.recall_id)),
               "" if len(recall.segments(agent.recall_id)) == 1 else "s",
               len(whole) - len(stored)))

    dest = (arg or "").strip()
    if not dest:
        ui.out(ui.c("  /recall <file>  to write the whole thing out as JSON",
                    "grey"))
        return
    path = agent.ctx.resolve(dest)
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(whole, handle, indent=2)
    except OSError as exc:
        ui.err(exc)
        return
    ui.info("wrote the full conversation to %s" % agent.ctx.rel(path))


def _decode(arg, ctx):
    """Peel a blob a proxy showed you until it is readable."""
    from . import decode as decode_mod

    arg = (arg or "").strip()
    if not arg:
        ui.info("usage: /decode <hex or base64>   |   /decode @file")
        ui.info("  peels base64, gzip, zlib, bzip2, xz, url-encoding,")
        ui.info("  UTF-16 and JWTs, then reads JSON or protobuf inside.")
        return

    if arg.startswith("@"):
        path = ctx.resolve(arg[1:].strip())
        try:
            with open(path, "rb") as handle:
                blob = handle.read()
        except OSError as exc:
            ui.err(exc)
            return
    else:
        blob = arg

    for line in decode_mod.explain(blob):
        ui.out(line)


def _wiretap(arg):
    """Start another program with its traffic pointed somewhere readable."""
    from . import wiretap

    try:
        target, keylog, argv = wiretap.parse(arg)
    except ValueError as exc:
        ui.err(exc)
        return
    if not argv:
        ui.info("usage: /wiretap [--to WHERE] [--keylog FILE] program [args]")
        ui.info("  --to      send its traffic to a proxy (default %s)"
                % wiretap.netinfo.BURP_DEFAULT)
        ui.info("  --keylog  write TLS session keys for Wireshark instead")
        ui.info("")
        ui.info("Only do this to a program you own or have permission to "
                "test.")
        return
    wiretap.run(argv, target, keylog)


def _proxy(arg, cfg):
    """Lend this machine's model access to another one, without the key.

        /proxy                 localhost only
        /proxy network         reachable from the rest of the LAN
        /proxy network port=8800

    The other machine is given a token this proxy invented. It is not the API
    key, it is worth nothing anywhere else, and revoking it is stopping this.
    Copying the real key onto someone's laptop would also work, and could
    never be taken back.
    """
    from . import proxy as proxy_mod

    host = "127.0.0.1"
    port = 0
    for part in (arg or "").split():
        if part in ("network", "lan"):
            host = "0.0.0.0"
        elif part.startswith("port="):
            try:
                port = int(part[5:])
            except ValueError:
                ui.err("port wants a number")
                return
        else:
            ui.err("did not understand %r" % part)
            return

    if not cfg.base_url:
        ui.err("no model endpoint is configured here, so there is nothing "
               "to lend")
        return

    if host != "127.0.0.1":
        ui.out("")
        ui.out("  " + ui.c("Anyone on this network who has the token can "
                           "spend your model quota.", "byellow"))
        ui.out("  " + ui.c("They cannot see your API key, and stopping this "
                           "revokes their access.", "grey"))
        try:
            answer = input(ui.c("  type 'yes' to start: ",
                                "byellow")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            ui.out("")
            answer = ""
        if answer != "yes":
            ui.info("not started")
            return

    def note(kind, detail):
        if kind == "first":
            ui.out("")
            ui.out("  " + ui.c("connected — %s" % detail, "bgreen"))
        elif kind == "request":
            ui.out("  %s %s" % (ui.c("→", "bcyan"), ui.c(detail, "grey")))
        elif kind == "refused":
            ui.out("  %s %s" % (ui.c("×", "bred"), ui.c(detail, "grey")))

    try:
        server, prox, url = proxy_mod.start(cfg, host=host, port=port,
                                            on_note=note)
    except OSError as exc:
        ui.err("could not start the proxy: %s" % exc)
        return

    ui.out("")
    ui.out("  " + ui.c("lending model access", "bold"))
    ui.out("  " + ui.c("upstream: %s" % prox.base, "grey"))
    ui.out("")
    ui.out("  " + ui.c("On the other machine, run one of these:", "bold"))
    ui.out("")
    if host == "127.0.0.1":
        ui.out("    " + ui.c("ajna --base-url %s --key %s"
                             % (url, prox.token), "bgreen"))
    else:
        # This machine has more than one address and only the person handing
        # out the link knows which network their colleague is on. Measured on
        # one laptop: eight IPv4 addresses, of which one was the office
        # network and four were VMware and WSL adapters. Picking one for them
        # is how a link silently fails to open.
        from . import netinfo
        port = int(url.rsplit(":", 1)[1])
        for address, note, _u in netinfo.describe(port):
            ui.out("    " + ui.c("ajna --base-url http://%s:%d --key %s"
                                 % (address, port, prox.token),
                                 "bgreen" if "not reachable" not in note
                                 else "grey"))
            if note:
                ui.out("      " + ui.c(note, "grey"))
        ui.out("")
        ui.out("  " + ui.c("try the first; if it does not connect, your "
                           "colleague is on one of the others", "grey"))
    ui.out("")
    ui.out("  " + ui.c("Run that in a terminal on the OTHER machine — not "
                       "inside ajna.", "byellow"))
    ui.out("  " + ui.c("Typing it here starts a second ajna as a child "
                       "process, which cannot", "grey"))
    ui.out("  " + ui.c("be talked to, and every reply you see comes from "
                       "this session instead.", "grey"))
    ui.out("")
    ui.out("  " + ui.c("nothing has connected yet", "grey"))
    ui.out("  " + ui.c("that token is not your API key and is worth nothing "
                       "elsewhere", "grey"))
    ui.out("  " + ui.c("Ctrl-C to stop — which also revokes it", "grey"))
    ui.out("")

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        ui.out("")
    finally:
        server.shutdown()
        ui.info("stopped — %d request%s forwarded, %d refused"
                % (prox.requests, "" if prox.requests == 1 else "s",
                   prox.refused))


def _serve(agent, arg, cfg):
    """Serve ajna over HTTP so a machine with only a browser can use it.

        /serve                    localhost, files only
        /serve network            reachable from the rest of the LAN
        /serve network mode=ask   everything, but you approve each command

    The work happens here. A visitor's browser cannot run anything on their
    own machine -- that is the browser's doing, not a limitation to route
    around -- so what they get is an agent working on this one, in a
    directory of its own.
    """
    from . import serve as serve_mod

    parts = (arg or "").split()
    host = "127.0.0.1"
    mode = "safe"
    port = 0
    for part in parts:
        if part in ("network", "lan", "open-network"):
            host = "0.0.0.0"
        elif part.startswith("mode="):
            mode = part[5:]
        elif part.startswith("port="):
            try:
                port = int(part[5:])
            except ValueError:
                ui.err("port wants a number")
                return
        else:
            ui.err("did not understand %r" % part)
            return

    if mode not in SERVE_MODES:
        ui.err("mode is one of: %s" % ", ".join(SERVE_MODES))
        return

    if host != "127.0.0.1":
        ui.out("")
        ui.out("  " + ui.c("This will be reachable from every machine on your "
                           "network.", "byellow"))
        ui.out("  " + ui.c("Anyone holding the link can run an agent on this "
                           "computer.", "byellow"))
        if mode == "open":
            ui.out("  " + ui.c("In 'open' mode they will not be asked, and "
                               "neither will you.", "bred"))
        try:
            answer = input(ui.c("  type 'yes' to serve it: ",
                                "byellow")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            ui.out("")
            answer = ""
        if answer != "yes":
            ui.info("not started")
            return

    pending = {}

    def note(kind, sid, text):
        """Everything a visitor does, printed here. This is not optional.

        An agent working on your machine on someone else's behalf should
        never be quiet about it -- you are the one who finds out afterwards
        what it did.
        """
        short = sid[:8]
        if kind == "ask":
            ui.out("")
            ui.out("  %s %s %s" % (ui.c("[%s]" % short, "bcyan"),
                                   ui.c("asks", "grey"), text[:160]))
            return True
        if kind == "permission":
            ui.out("  %s %s %s" % (ui.c("[%s]" % short, "byellow"),
                                   ui.c("wants to", "grey"), text[:120]))
            try:
                reply = input(ui.c("    allow? [y/N] ",
                                   "byellow")).strip().lower()
            except (EOFError, KeyboardInterrupt):
                ui.out("")
                reply = ""
            allowed = reply in ("y", "yes")
            pending[sid] = allowed
            return allowed
        if kind == "closed":
            ui.out("  %s %s" % (ui.c("[%s]" % short, "grey"),
                                ui.c("session closed", "grey")))
        return False

    try:
        server, service, url = serve_mod.start(
            cfg, host=host, port=port, mode=mode, on_note=note)
    except OSError as exc:
        ui.err("could not start the server: %s" % exc)
        return

    ui.out("")
    ui.out("  " + ui.c("ajna is serving", "bold"))
    ui.out("")
    if host == "127.0.0.1":
        ui.out("  " + ui.c(url, "bgreen"))
    else:
        from . import netinfo
        port = int(url.split("/?")[0].rsplit(":", 1)[1])
        for address, note, link in netinfo.describe(port, service.token):
            ui.out("  " + ui.c(link, "bgreen" if "not reachable" not in note
                               else "grey"))
            if note:
                ui.out("    " + ui.c(note, "grey"))
    ui.out("")
    ui.out("  " + ui.c("mode %s — %s"
                       % (mode, serve_mod.MODES[mode]["label"]), "grey"))
    ui.out("  " + ui.c("each visitor gets their own folder under %s"
                       % serve_mod.SERVED_DIR, "grey"))
    ui.out("  " + ui.c("the link is the password; anyone who has it is in",
                       "grey"))
    ui.out("")
    ui.out("  " + ui.c("Ctrl-C to stop", "grey"))
    ui.out("")

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        ui.out("")
    finally:
        server.shutdown()
        for sid in list(service.sessions):
            service.close(sid)
        ui.info("stopped serving")


def _cache(arg):
    """Show what is stored, and clear what is safe to clear.

        /cache              what is there, and what losing each part costs
        /cache clear        the search index only -- it rebuilds itself
        /cache clear all    everything, after saying exactly what goes
        /cache clear sessions checkpoints

    With no argument it deletes nothing. A command that reports and a command
    that destroys should not be the same keystroke.
    """
    from . import cache as cache_mod

    parts = (arg or "").split()
    if not parts:
        for line in cache_mod.render(cache_mod.measure()):
            ui.out(line)
        return

    if parts[0] != "clear":
        ui.err("/cache, or /cache clear [all | name ...]")
        return

    wanted = parts[1:]
    if not wanted:
        names = sorted(cache_mod.DEFAULT)
    elif wanted == ["all"]:
        names = [name for name, _f, _r, _c in cache_mod.STORES]
    else:
        known = {name for name, _f, _r, _c in cache_mod.STORES}
        unknown = [name for name in wanted if name not in known]
        if unknown:
            ui.err("not something ajna stores: %s. Known: %s"
                   % (", ".join(unknown), ", ".join(sorted(known))))
            return
        names = wanted

    stores = {store.name: store for store in cache_mod.measure()}
    costly = [stores[name] for name in names
              if name in stores and stores[name].exists
              and not stores[name].regenerable]

    _removed, would_free, _skipped = cache_mod.clear(names, dry_run=True)
    if would_free == 0 and not costly:
        ui.info("nothing to clear")
        return

    # Anything that does not come back gets named, one line each, before it
    # is touched. "Are you sure?" without a list is not a question.
    if costly:
        ui.out("")
        ui.out("  " + ui.c("this will delete things that do not come back:",
                           "byellow"))
        for store in costly:
            ui.out("    %s  %s  %s" % (
                ui.c(store.name.ljust(12), "byellow"),
                cache_mod.human(store.bytes).rjust(9),
                ui.c(store.cost, "grey")))
        ui.out("")
        try:
            answer = input(ui.c("  type 'yes' to go ahead: ",
                                "byellow")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            ui.out("")
            answer = ""
        if answer != "yes":
            ui.info("nothing was deleted")
            return

    removed, freed, skipped = cache_mod.clear(names)
    if removed:
        ui.info("cleared %s — freed %s"
                % (", ".join(removed), cache_mod.human(freed)))
    for name, reason in skipped:
        ui.out("  " + ui.c("%s: %s" % (name, reason), "grey"))
    if "index" in removed:
        ui.out("  " + ui.c("the index rebuilds itself the next time code is "
                           "searched", "grey"))


def _jwt(arg):
    """Decode a JWT here, on this machine.

        /jwt <token>
        /jwt <token> secret=<shared secret>

    The usual way to read a token is to paste it into a website, which hands
    a stranger a working credential. This does the same job without the
    token leaving the room.
    """
    from . import jwt as jwt_mod

    if not arg:
        ui.err("give me a token: /jwt <token> [secret=...]")
        return

    secret = None
    parts = arg.split()
    token_parts = []
    for part in parts:
        if part.startswith("secret="):
            secret = part[7:]
        else:
            token_parts.append(part)
    token = " ".join(token_parts)

    for line in jwt_mod.render(token, secret):
        ui.out(line)


def _curl(arg):
    """Make one HTTP request and show exactly what came back.

        /curl https://api.example.com/things
        /curl -X POST https://api.example.com/things json={"name":"x"}
        /curl https://api.example.com -H "Authorization: Bearer ..." -i

    Unlike the tool it is named after, a credential is dropped the moment a
    redirect crosses to a different host, and it says so when it happens.
    """
    from . import curl as curl_mod

    if not arg:
        ui.err("give me a URL: /curl [-X METHOD] <url> [-H 'Name: value'] "
               "[json=...] [form=...] [data=...]")
        return

    tokens = _split_arguments(arg)
    method = "GET"
    url = None
    header_items = []
    data = json_body = form = None
    show_headers = False
    timeout = 30

    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in ("-X", "--request") and index + 1 < len(tokens):
            index += 1
            method = tokens[index].upper()
        elif token in ("-H", "--header") and index + 1 < len(tokens):
            index += 1
            header_items.append(tokens[index])
        elif token in ("-i", "--include", "-v"):
            show_headers = True
        elif token.startswith("json="):
            json_body = token[5:]
        elif token.startswith("form="):
            form = token[5:]
        elif token.startswith("data="):
            data = token[5:]
        elif token.startswith("timeout="):
            try:
                timeout = max(1, min(int(token[8:]), 300))
            except ValueError:
                ui.err("timeout wants a number of seconds")
                return
        elif url is None:
            url = token
        else:
            ui.err("did not understand %r" % token)
            return
        index += 1

    if not url:
        ui.err("no URL in that")
        return
    if "://" not in url:
        url = "https://" + url

    headers, problem = curl_mod.parse_headers(header_items)
    if problem:
        ui.err(problem)
        return

    if (json_body or form or data) and method == "GET":
        method = "POST"

    body, headers, problem = curl_mod.build_body(
        data=data, json_data=json_body, form=form, headers=headers)
    if problem:
        ui.err(problem)
        return

    import urllib.parse
    host = urllib.parse.urlparse(url).netloc

    # A GET is a read. Anything else can change something on a machine that
    # is not this one, so it is asked about by name.
    if method not in curl_mod.SAFE_METHODS:
        ui.out("")
        ui.out("  " + ui.c("%s %s" % (method, url), "byellow"))
        if body:
            ui.out("  " + ui.c("with %d bytes of body" % len(body), "grey"))
        try:
            answer = input(ui.c("  send it? [y/N] ", "byellow")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            ui.out("")
            answer = ""
        if answer not in ("y", "yes"):
            ui.info("not sent")
            return

    try:
        response = curl_mod.request(url, method, headers, body, timeout=timeout)
    except ValueError as exc:
        ui.err(str(exc))
        return
    except Exception as exc:                                    # noqa: BLE001
        ui.err("could not reach %s: %s" % (host, exc))
        return

    for line in curl_mod.render(response, show_headers=show_headers):
        ui.out(line)


def _split_arguments(text):
    """Split a command line, keeping quoted runs together."""
    import shlex

    try:
        return shlex.split(text, posix=False)
    except ValueError:
        return text.split()


def _pdf_arguments(words):
    """(source, out) for `ajna pdf FILE [OUT]`, ("new", kind), or None for a prompt."""
    if len(words) not in (2, 3) or words[0] != "pdf":
        return None
    if words[1] == "new":
        return ("new", words[2]) if len(words) == 3 else None
    if len(words) == 3 and not words[2].lower().endswith(".pdf"):
        return None
    if os.path.isfile(words[1]) or re.search(r"\.\w{2,5}$", words[1]) and " " not in words[1]:
        return words[1], words[2] if len(words) == 3 else None
    return None


def _pdf(source, out):
    """Make a PDF from a file, without a model (see ajna/office/topdf.py)."""
    from .office import OfficeError, topdf

    if source == "new":
        if out != "invoice":
            ui.err("ajna pdf new invoice is the only one so far")
            return 2
        if os.path.exists("invoice.json"):
            ui.err("invoice.json is already here; it was left alone")
            return 2
        from .office import invoice
        with open("invoice.json", "w", encoding="utf-8") as fh:
            json.dump(invoice.SAMPLE, fh, indent=2, ensure_ascii=False)
        ui.info("wrote invoice.json with sample values. Change them, then: ajna pdf invoice.json")
        return 0
    if not os.path.isfile(source):
        ui.err("%s does not exist" % source)
        return 2
    target = out or os.path.splitext(source)[0] + ".pdf"
    if os.path.exists(target) and not topdf.is_ours(target):
        ui.err("%s exists and was not made by ajna, so it was left alone. Give another name: "
               "ajna pdf %s other.pdf" % (target, source))
        return 2
    started = time.time()
    try:
        summary, notes = topdf.make(target, source=source)
    except (OfficeError, OSError, ValueError) as exc:
        ui.err(exc)
        return 1
    ui.info("%s: %s, %.2fs" % (target, summary, time.time() - started))
    for note in notes:
        ui.warn(note)
    return 0


def _brs_arguments(words):
    """Is this `ajna brs new [NAME.docx]`? Anything else is a prompt."""
    return words[:2] == ["brs", "new"] and (len(words) == 2 or len(words) == 3 and words[2].lower().endswith(".docx"))


def _new_brs(words):
    from . import testcases
    path = words[0] if words else "brs.docx"
    if os.path.exists(path):
        ui.err("%s is already here; it was left alone" % path)
        return 2
    try:
        testcases.new_brs(path)
    except OSError as exc:
        ui.err(exc)
        return 1
    ui.info("wrote %s with sample rows. Change them, then: ajna testcases %s" % (path, path))
    return 0


def _testcase_arguments(words):
    """(source, out, template) for `ajna testcases FILE [OUT.xlsx] [--template T.xlsx]`, or None."""
    if words[:1] != ["testcases"]:
        return None
    rest, template = list(words[1:]), None
    if "--template" in rest:
        i = rest.index("--template")
        if i + 1 >= len(rest):
            return None
        template = rest[i + 1]
        del rest[i:i + 2]
    if len(rest) not in (1, 2) or len(rest) == 2 and not rest[1].lower().endswith(".xlsx"):
        return None
    if os.path.isfile(rest[0]) or re.search(r"\.\w{2,5}$", rest[0]) and " " not in rest[0]:
        return rest[0], rest[1] if len(rest) == 2 else None, template
    return None


def _testcases(cfg, words, client=None):
    """Write test cases from a requirements document; see ajna/testcases.py."""
    from . import testcases
    from .office import OfficeError

    source, out, template = _testcase_arguments(["testcases"] + list(words))
    for needed in (source, template):
        if needed and not os.path.isfile(needed):
            ui.err("%s does not exist" % needed)
            return 2
    base = os.path.splitext(source)[0] + "-testcases"
    if out is None:
        # Testers record results in these files, so one is never written over.
        out, n = base + ".xlsx", 2
        while os.path.exists(out):
            out, n = "%s-%d.xlsx" % (base, n), n + 1
    elif os.path.exists(out):
        ui.err("%s exists already and was left alone; give another name" % out)
        return 2
    if client is None:
        if config.needs_key(cfg):
            ui.err("this needs a model to write the cases: ajna --setup")
            return 2
        client = Client(cfg)
    spinner = ui.Spinner("reading " + _short(source)).start()

    def waiting(seconds):
        said = "the provider's limit per minute is used up; waiting %d s" % max(1, round(seconds))
        if spinner._active:
            spinner.update(said)
        else:
            ui.note(said)
    client.on_wait = waiting
    try:
        cases, cover, notes = testcases.make(
            source, out, lambda messages: client.complete(messages, max_tokens=4000), template,
            lambda done, total, id: spinner.update("writing cases for %s (%d of %d done)" % (id, done, total)))
    except KeyboardInterrupt:
        spinner.stop()
        ui.warn("stopped; nothing was written")
        return 130
    except (OfficeError, OSError, ValueError) as exc:
        spinner.stop()
        ui.err(exc)
        return 1
    finally:
        spinner.stop()
    if not cases:
        ui.err("no test cases were written")
    else:
        lines = testcases.summary(cases, cover).splitlines()
        ui.info("%s: %s" % (out, lines[0]))
        for line in lines[1:]:
            ui.warn(line)
    for note in notes:
        ui.info(note)
    if cases:
        ui.out(ui.c("  a model wrote these: read them before you rely on them", "grey"))
    return 0 if cases and not any("stopped answering" in n for n in notes) else 1


_VIDEO_OPTIONS = ("--tall", "--1080", "--avatar", "--voice", "--theme")


def _search(cfg, query, limit=5):
    """Search the web and print what came back; no model is involved."""
    import textwrap

    from .tools import web

    def clean(text):
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(text or ""))
        return " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]+", " ", text).split())

    query = " ".join(query.split())
    if not query:
        ui.err('ajna search "what to look for"')
        return 2
    name, key = web.resolve_backend(cfg)
    if name is None:
        ui.err(key)
        return 1
    spinner = ui.Spinner("searching").start()
    try:
        hits, answer, name = web.run(name, key, query, limit, cfg)
    except web.SearchError as exc:
        spinner.stop()
        ui.err(exc)
        return 1
    finally:
        spinner.stop()
    if not hits:
        ui.info("nothing found for %r (%s)" % (query, name))
        return 0
    wide = max(40, min(ui.width(), 100)) - 5
    if answer:
        ui.out("\n" + textwrap.fill(clean(answer), wide, initial_indent="  ", subsequent_indent="  "))
    for n, hit in enumerate(hits[:limit], 1):
        said = clean(hit.get("snippet"))
        said = said[:300].rstrip() + ("…" if len(said) > 300 else "")
        ui.out("\n%s %s" % (ui.c("%2d." % n, "bcyan"), ui.c(clean(hit.get("title"))[:200] or "(untitled)", "bold")))
        ui.out("    " + ui.c(clean(hit.get("url")), "cyan"))
        for line in textwrap.wrap(said, wide):
            ui.out("    " + ui.c(line, "grey"))
    ui.out("\n" + ui.c("  %d result%s from %s" % (len(hits[:limit]), "" if len(hits[:limit]) == 1 else "s", name), "grey"))
    return 0


def _video_arguments(words):
    """True for `ajna video FILE ...`, `video new` and `video avatars`, not for a prompt."""
    if len(words) < 2 or words[0] != "video":
        return False
    if words[1] in ("new", "avatars") and len(words) == 2:
        return True
    return " " not in words[1] and bool(re.search(r"\.(json|md|markdown|txt)$", words[1], re.I))


def _video(words):
    """Make a video from a file, without a model (see ajna/video)."""
    import subprocess

    from . import video

    def fresh(path):
        if os.path.exists(path):
            ui.err("%s is already here; it was left alone" % path)
        return not os.path.exists(path)

    options, files, words = {}, [], list(words)
    while words:
        word = words.pop(0)
        if word == "--tall":
            options["shape"] = "tall"
        elif word == "--1080":
            options["quality"] = 1080
        elif word in ("--avatar", "--voice", "--theme"):
            if not words:
                ui.err("%s needs a name" % word)
                return 2
            options[word[2:]] = words.pop(0)
        elif word.startswith("--") or len(files) == 2:
            ui.err("ajna video does not know %r" % word)
            return 2
        else:
            files.append(word)
    try:
        if files[0] == "new":
            if not fresh("video.json"):
                return 2
            with open("video.json", "w", encoding="utf-8") as fh:
                json.dump(video.SAMPLE, fh, indent=2, ensure_ascii=False)
            ui.info("wrote video.json. Change the words, then: ajna video video.json")
            return 0
        if files[0] == "avatars":
            if not fresh("avatars.png"):
                return 2
            video.presenters("avatars.png")
            ui.info("avatars.png shows them: %s" % ", ".join(video.AVATARS))
            return 0
        source = files[0]
        if not os.path.isfile(source):
            ui.err("%s does not exist" % source)
            return 2
        target = files[1] if len(files) == 2 else os.path.splitext(source)[0] + ".mp4"
        if os.path.exists(target) and not video.is_ours(target):
            ui.err("%s exists and was not made by ajna, so it was left alone. Give another name: "
                   "ajna video %s other.mp4" % (target, source))
            return 2
        spinner = ui.Spinner("getting the voice ready").start()
        try:
            summary, notes = video.make(
                target, source=source, options=options,
                progress=lambda n, total: spinner.update("drawing frame %d of %d" % (n, total)))
        finally:
            spinner.stop()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        ui.err(exc)
        return 1
    ui.info("%s: %s" % (target, summary))
    for note in notes:
        ui.warn(note)
    return 0


def _ask_arguments(words):
    """(path, question) when the command line is `ajna ask PATH QUESTION`.

    A prompt may also just begin with the word "ask", so this is only taken
    as the command when the second word is a real path or looks like one.
    """
    if len(words) < 2 or words[0] != "ask":
        return None
    if len(words) == 2:
        return (".", words[1]) if " " in words[1].strip() else None
    path = os.path.expanduser(words[1])
    if os.path.exists(path) or " " not in path and re.search(r"[\\/]|^\.", path):
        return path, " ".join(words[2:])
    return None


def _library(cfg, path, question, client=None, root=None):
    """Answer from a folder of documents; see ajna/library.py for the promise."""
    from . import library

    target = os.path.abspath(os.path.join(root or os.getcwd(), os.path.expanduser(path)))
    if not os.path.exists(target):
        ui.err("%s does not exist" % path)
        return 2
    if not question.strip():
        ui.err('ajna ask <folder or file> "your question"')
        return 2
    spinner = ui.Spinner("looking at the files").start()
    try:
        with library.Library(target) as lib:
            state = lib.sync(lambda n, total, name: spinner.update(
                "reading %d of %d: %s" % (n, total, _short(name))))
            if not state.passages:
                spinner.stop()
                ui.err("no readable documents in %s" % target)
                _library_notes(state)
                return 2
            if client is None and not config.needs_key(cfg):
                client = Client(cfg)
            answer, trouble = None, "no model is configured (ajna --setup)"
            if client is not None:
                try:
                    answer = library.ask(
                        lib, question,
                        lambda messages: client.complete(messages, max_tokens=2000),
                        spinner.update)
                except ProviderError as exc:
                    trouble = str(exc)
            hits = answer.hits if answer else lib.search(question)
            spinner.stop()
            return _show_library(lib, state, answer, hits, trouble)
    except KeyboardInterrupt:
        spinner.stop()
        ui.warn("stopped; the files already read are kept")
        return 130
    except (OSError, library.sqlite3.Error) as exc:
        spinner.stop()
        ui.err("the document index could not be used: %s" % exc)
        return 2
    finally:
        spinner.stop()


def _show_library(lib, state, answer, hits, trouble):
    status = answer.status if answer else "passages"
    ui.out("")
    if status == "answered":
        for line in answer.text.splitlines():
            ui.out("  " + line)
        for e in answer.evidence:
            ui.out("")
            ui.out("  " + ui.c("\u2713 ", "bgreen") + ui.c(e.file, "bold")
                   + (", " + e.place if e.place else "")
                   + (ui.c("  " + e.heading, "grey") if e.heading else ""))
            if e.header:
                ui.out("    " + ui.c(e.header, "grey"))
            ui.out("    " + " ".join(filter(None, (
                ui.c(e.before, "grey") if e.before else "", ui.c(e.quote, "bgreen"),
                ui.c(e.after, "grey") if e.after else ""))))
        ui.out("")
        if answer.figures:
            ui.warn("not in any line shown above: %s. Check before relying on it."
                    % ", ".join(answer.figures))
        if answer.dropped:
            ui.warn("%d quote%s the model gave %s not in the files, so left out; part of the "
                    "answer may have no proof" % (len(answer.dropped), "" if len(answer.dropped) == 1
                                                  else "s", "is" if len(answer.dropped) == 1 else "are"))
        count = len(answer.evidence)
        ui.out(ui.c("  %d quote%s checked against the file" % (count, "" if count == 1 else "s"), "grey"))
    else:
        ui.warn({
            "unproven": "the model gave an answer but no line in the files backs it, so it is not shown",
            "not_found": "these documents do not seem to answer that",
        }.get(status) or "no answer written: " + trouble)
        ui.out(ui.c("  closest passages:" if hits else "  nothing in the files matches those words", "grey"))
        for hit in hits[:3 if answer else 5]:
            place = lib.place(hit.section, hit.start)
            ui.out("")
            ui.out("  " + ui.c(hit.file, "bold") + (", " + place if place else ""))
            text = " ".join(hit.text.split())
            ui.out("    " + ui.c(text[:300] + ("..." if len(text) > 300 else ""), "grey"))
        ui.out("")
    _library_notes(state)
    return 0 if status in ("answered", "passages") and hits else 1


def _library_notes(state):
    ui.out(ui.c("  %d file%s, %d passages%s" % (
        state.files, "" if state.files == 1 else "s", state.passages,
        "; read %d new or changed in %.1fs" % (state.read, state.seconds) if state.read else ""), "grey"))
    if state.capped:
        ui.warn("only the first %d files were read; ask a smaller folder" % state.files)
    for name, note in state.problems[:6]:
        ui.out(ui.c("  not fully read: %s: %s" % (name, note), "byellow"))
    if len(state.problems) > 6:
        ui.out(ui.c("  ... and %d more not fully read" % (len(state.problems) - 6), "byellow"))


def _xray(arg, root):
    """The map of what a change can reach, and what would notice.

    With no argument it surveys the project: how far each module's mistakes
    travel against how many tests sit in the way. With a file it draws that
    one file's blast radius in rings.

    Needs no model, no network and no index -- it is an import graph read
    with `ast`, which is why it answers in half a second.
    """
    from . import xray

    if arg:
        target = os.path.abspath(os.path.join(root, arg))
        for line in xray.shockwave(root, target):
            ui.out(line)
        return

    started = time.time()
    package = _guess_package(root)
    modules, graph = xray.survey(root, package=package)
    if not modules:
        ui.err("no Python modules found under %s" % root)
        return

    ui.out("")
    ui.out("  " + ui.c("%d modules, %d test modules, %.2fs"
                       % (len(modules), len(graph.tests),
                          time.time() - started), "grey"))
    ui.out("")
    for line in xray.render(modules, width=ui.width(), limit=20):
        ui.out(line)
    ui.out("")


def _guess_package(root):
    """The project's own top-level package, if there is an obvious one."""
    best = None
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if not os.path.isdir(path) or name.startswith((".", "_")):
            continue
        if name in ("tests", "test", "bench", "docs", "dist", "build"):
            continue
        if os.path.isfile(os.path.join(path, "__init__.py")):
            if best is None:
                best = name
            else:
                return None      # more than one; do not guess
    return best


def _imagine(arg, root):
    """Generate images from a folder, without going near the model.

    This is the one capability here that needs no provider at all: the corpus
    is the model. Worth having as a command rather than only a tool, because
    asking a language model to call it is a slow way to say "again".

        /imagine photos
        /imagine photos 3 layout=0.85 size=320x200
    """
    from .imaging import png, synth

    parts = arg.split() if arg else []
    folder = root
    count, layout, width, height = 1, 0.0, None, None

    for part in parts:
        if part.startswith("layout="):
            try:
                layout = max(0.0, min(1.0, float(part[7:])))
            except ValueError:
                ui.err("layout must be a number between 0 and 1")
                return
        elif part.startswith("size="):
            try:
                width, height = (int(v) for v in part[5:].lower().split("x", 1))
            except ValueError:
                ui.err("size looks like size=320x200")
                return
        elif part.isdigit():
            count = max(1, min(int(part), 8))
        else:
            folder = os.path.abspath(os.path.join(root, part))

    if not os.path.isdir(folder):
        ui.err("%s is not a directory" % folder)
        return

    loaded = synth.load_folder(folder)
    # Output lands in the same folder it read, so without this a second run
    # would take its own output as source material and the corpus would
    # slowly become a photocopy of a photocopy.
    fresh = [(n, i) for n, i in loaded if not n.startswith(GENERATED_PREFIX)]
    if not fresh:
        if loaded:
            ui.err("%s holds only images /imagine made earlier. Point it at "
                   "the originals." % folder)
        else:
            ui.err("no readable PNGs in %s (this reads PNG only)" % folder)
        return

    sources = [image for _name, image in fresh]
    ui.out("")
    ui.out("  " + ui.c("%d source%s from %s"
                       % (len(sources), "" if len(sources) == 1 else "s",
                          folder), "bold"))
    ui.out("  " + ui.c("the folder is the model - nothing is downloaded and "
                       "nothing is trained", "grey"))
    ui.out("")

    seed = int(time.time() * 1000) & 0xFFFF
    for n in range(count):
        start = time.time()
        try:
            made = synth.synthesise(sources, width, height,
                                    seed=seed + n, layout=layout)
        except ValueError as exc:
            ui.err(str(exc))
            return
        path = os.path.join(folder, "%s%d.png" % (GENERATED_PREFIX, seed + n))
        png.write(path, made)
        ui.out("  %s %s  %s"
               % (ui.c("*", "bgreen"), os.path.basename(path),
                  ui.c("%dx%d in %.1fs" % (made.width, made.height,
                                           time.time() - start), "grey")))

    if layout == 0.0 and len(sources) > 1:
        ui.out("")
        ui.out("  " + ui.c("layout=0 keeps material and palette, not "
                           "composition. Try layout=0.85 to keep one.", "grey"))
    ui.out("")


def _forge(arg):
    """Test whether a server verifies its tokens or merely decodes them.

        /forge <protected-url> <token>
        /forge <protected-url> <token> header=X-Auth-Token scheme=

    A login that hands out a JWT is rarely beaten at the login. It is beaten
    one step later, on every request afterwards, if the token is read but not
    checked.

    With no URL it only reads the token and says what it carries — that part
    sends nothing and is worth doing first.
    """
    from . import forge as forge_mod

    parts = (arg or "").split()
    if not parts:
        ui.err("give me a token, and optionally a protected URL:")
        ui.err("  /forge <token>                 read it, send nothing")
        ui.err("  /forge <url> <token>           try the forgeries")
        return

    url = None
    token = None
    header_name, scheme = "Authorization", "Bearer"
    for part in parts:
        if part.startswith("header="):
            header_name = part[7:]
        elif part.startswith("scheme="):
            scheme = part[7:]
        elif part.startswith(("http://", "https://")):
            url = part
        elif token is None:
            token = part
    if token is None:
        ui.err("no token in that")
        return

    # Reading is free and sends nothing, so it always happens first.
    try:
        header, payload, siglen, notes = forge_mod.inspect(token)
    except ValueError as exc:
        ui.err(str(exc))
        return

    ui.out("")
    ui.out("  " + ui.c("what this token carries", "bold"))
    ui.out("  " + ui.c("alg %s, %d bytes of signature"
                       % (header.get("alg", "?"), siglen), "grey"))
    ui.out("")
    for level, note in notes:
        tone = {"high": "bred", "medium": "byellow"}.get(level, "grey")
        ui.out("  %s %s" % (ui.c(level.upper().ljust(6), tone),
                            ui.c(note, "grey" if level == "info" else "")))
    ui.out("")

    secret = forge_mod.crack(token)
    if secret:
        ui.out("  " + ui.c("HIGH   the signing secret is %r" % secret, "bred"))
        ui.out("  " + ui.c("       found offline in a moment, against a "
                           "thirty-word list. Nothing on", "grey"))
        ui.out("  " + ui.c("       the server saw it and nothing could have "
                           "rate-limited it.", "grey"))
        ui.out("")

    if not url:
        ui.out("  " + ui.c("Nothing was sent. Give a protected URL to find "
                           "out whether the", "grey"))
        ui.out("  " + ui.c("server checks any of this: /forge <url> <token>",
                           "grey"))
        ui.out("")
        return

    import urllib.parse
    host = urllib.parse.urlparse(url).netloc
    ui.out("  " + ui.c("This will send about six forged tokens to %s" % host,
                       "byellow"))
    ui.out("  " + ui.c("Only do this to a system you own or have permission "
                       "to test.", "byellow"))
    try:
        typed = input(ui.c("  type the host to go ahead: ", "byellow")).strip()
    except (EOFError, KeyboardInterrupt):
        ui.out("")
        typed = ""
    if typed != host:
        ui.info("nothing sent")
        return

    def step(kind, detail):
        ui.raw("\r\x1b[2K  " + ui.c("%-10s %s" % (kind, str(detail)[:60]),
                                    "grey"))

    findings, real = forge_mod.run(url, token, on_step=step,
                                   header_name=header_name, scheme=scheme)
    ui.raw("\r\x1b[2K")
    ui.out("")

    if not findings:
        ui.out("  " + ui.c("every forgery was refused", "bgreen"))
        ui.out("  " + ui.c("The signature is checked, the algorithm is not "
                           "taken from the token, and", "grey"))
        ui.out("  " + ui.c("the expiry is enforced. That is what this endpoint "
                           "should look like.", "grey"))
        ui.out("")
        return

    for finding in findings:
        tone = {"high": "bred", "medium": "byellow"}.get(finding.severity, "grey")
        ui.out("  %s %s" % (ui.c(finding.severity.upper().ljust(6), tone),
                            ui.c(finding.what, "bold")))
        ui.out("         " + ui.c(finding.proof, "grey"))
        if finding.probe is not None:
            ui.out("         " + ui.c(finding.probe.as_curl()[:150], "bcyan"))
        ui.out("")

    if any(f.severity == "high" for f in findings):
        ui.out("  " + ui.c("Authority must be looked up on the server from the "
                           "identity in the token,", "bred"))
        ui.out("  " + ui.c("never read out of the token itself — and the "
                           "signature must be checked", "bred"))
        ui.out("  " + ui.c("before a single claim is believed.", "bred"))
        ui.out("")


def _attack(arg):
    """Attack a login endpoint you own, and prove whatever gets through.

        /attack http://localhost:8000/api/login
        /attack http://localhost:8000/login user=email pass=pwd
        /attack http://localhost:8000/login form

    `/cyber` reads code; this sends requests. It is for the platform you are
    building, checked while you are still building it, which is the only time
    a finding is cheap.
    """
    from . import authtest

    parts = (arg or "").split()
    if not parts:
        ui.err("give me the login endpoint: /attack http://host/api/login")
        return

    url = parts[0]
    if "://" not in url:
        url = "http://" + url
    user_field, pass_field, form = "username", "password", False
    extra = {}
    for part in parts[1:]:
        if part == "form":
            form = True
        elif part.startswith("user="):
            user_field = part[5:]
        elif part.startswith("pass="):
            pass_field = part[5:]
        elif "=" in part:
            key, value = part.split("=", 1)
            extra[key] = value
        else:
            ui.err("did not understand %r" % part)
            return

    import urllib.parse
    host = urllib.parse.urlparse(url).netloc
    if not host:
        ui.err("that is not a URL I can send to")
        return

    # Named out loud, and typed back. This sends real traffic to a real
    # machine; the one thing the tool cannot know is whether the caller is
    # allowed to. Asking them to type the host is not ceremony -- it is the
    # step where a mistyped address gets noticed before it is attacked.
    ui.out("")
    ui.out("  " + ui.c("This will send login attempts to %s" % host, "byellow"))
    ui.out("  " + ui.c("about 45 requests: injection, type confusion, empty "
                       "secrets, default", "grey"))
    ui.out("  " + ui.c("credentials, a burst of 12 wrong passwords, and some "
                       "malformed input.", "grey"))
    ui.out("")
    ui.out("  " + ui.c("Only do this to a system you own or have permission "
                       "to test.", "byellow"))
    try:
        typed = input(ui.c("  type the host to go ahead: ", "byellow")).strip()
    except (EOFError, KeyboardInterrupt):
        ui.out("")
        typed = ""
    if typed != host:
        ui.info("not sent")
        return

    target = authtest.Target(url, user_field=user_field,
                             pass_field=pass_field, extra=extra, form=form)

    def step(kind, detail):
        ui.raw("\r\x1b[2K  " + ui.c("%-12s %s" % (kind, str(detail)[:60]),
                                    "grey"))

    started = time.time()
    findings, base = authtest.run(target, on_step=step)
    ui.raw("\r\x1b[2K")

    for line in authtest.render(findings, target, base):
        ui.out(line)
    ui.out("  " + ui.c("%d checks in %.0fs" % (len(authtest.CHECKS),
                                               time.time() - started), "grey"))
    ui.out("")


def _audit(agent, arg, root):
    """Multi-agent security audit of this project (see ajna/hunt.py)."""
    from . import hunt

    profile, target, budget, out = "standard", root, None, None
    for part in (arg or "").split():
        if part in hunt.PROFILES:
            profile = part
        elif part.startswith("budget="):
            try:
                budget = max(1, int(part[7:]))
            except ValueError:
                ui.err("budget must be a number of agent calls")
                return
        elif part.startswith("out="):
            out = os.path.abspath(os.path.expanduser(part[4:]))
        else:
            target = os.path.abspath(os.path.join(root, part))
    if not os.path.isdir(target):
        ui.err("%s is not a directory" % target)
        return

    settings = hunt.PROFILES[profile]
    ui.out("")
    ui.out("  " + ui.c("security audit of %s" % target, "bold"))
    ui.out("  " + ui.c("profile %s: up to %d agent calls on your model account; "
                       "agents only read, nothing here is changed or sent anywhere"
                       % (profile, budget or settings["budget"]), "grey"))
    ui.out("")

    def progress(phase, detail):
        ui.out("  " + ui.c("%-9s" % phase, "bcyan") + " " + ui.c(detail, "grey"))

    started = time.time()
    try:
        run = hunt.Audit(target, agent.spawn, profile=profile, budget=budget,
                         out=out, progress=progress, client=agent.client)
        doc = run.run()
    except KeyboardInterrupt:
        ui.err("audit interrupted")
        return
    ui.out("")
    ui.info(hunt.summary_line(doc) + " in %.0fs" % (time.time() - started))
    for f in doc["findings"][:12]:
        colour = "bred" if f["verdict"] == hunt.CONFIRMED else "byellow"
        ui.out("  " + ui.c("[%s] %s" % (f["severity"].upper(), f["verdict"]), colour)
               + "  %s  %s:%d" % (f["title"], f["file"], f["line"]))
    ui.out("")
    ui.info("report: %s" % os.path.join(run.out, "REPORT.md"))


def _cyber(agent, arg, root):
    """Audit this project, proving each finding rather than asserting it."""
    from . import cyber, cyberproof

    target = os.path.abspath(os.path.join(root, arg)) if arg else root
    if not os.path.isdir(target):
        ui.err("%s is not a directory" % target)
        return

    ui.out("")
    ui.out("  " + ui.c("auditing %s" % target, "bold"))
    ui.out("  " + ui.c("every finding is executed against a throwaway copy; "
                       "what cannot be demonstrated is dropped", "grey"))
    ui.out("")

    started = time.time()
    spinner = ui.Spinner("scanning").start()
    try:
        candidates = cyber.scan(target)
    finally:
        spinner.stop()

    if not candidates:
        ui.info("nothing to check — no candidate patterns found")
        return
    ui.info("%d candidate%s, now proving them"
            % (len(candidates), "" if len(candidates) == 1 else "s"))

    state = {"spinner": None}

    def progress(index, total, finding):
        if state["spinner"] is None:
            state["spinner"] = ui.Spinner("").start()
        state["spinner"].update("proving %d/%d — %s" % (index, total, finding.kind))

    kept, dropped = cyberproof.verify(candidates, target, progress)
    if state["spinner"]:
        state["spinner"].stop()

    text = cyberproof.report(kept, dropped, target, time.time() - started)
    ui.out("")
    for line in text.splitlines():
        if line.startswith("[CRITICAL]") or line.startswith("[HIGH]"):
            ui.out("  " + ui.c(line, "bred"))
        elif line.startswith("PROVEN"):
            ui.out("  " + ui.c(line, "bred", "bold"))
        elif line.startswith("CONFIRMED") or line.startswith("DROPPED"):
            ui.out("  " + ui.c(line, "byellow"))
        elif line.strip().startswith("verdict:"):
            ui.out("  " + ui.c(line, "bcyan"))
        else:
            ui.out("  " + line)
    ui.out("")

    proven = [f for f in kept if f.verdict == cyber.PROVEN]
    if proven:
        ui.out("  " + ui.c("ask me to fix these and I will work from the proofs.",
                           "grey"))
        agent.messages.append({
            "role": "user",
            "content": "[Security audit of this project. Each finding below "
                       "was demonstrated by executing it, not inferred.]\n\n"
                       + text})
    ui.out("")


def _review(agent, arg, marks):
    """Send an adversarial reviewer over the work, on demand.

    Deliberately not automatic. A check the harness runs for you has to be
    cheap and certain; this one costs a model call and can be wrong, so it
    stays where the user can decide it is worth it.
    """
    from .tools.agents import ROLES

    target = arg.strip()
    if not target:
        touched = []
        if marks:
            for turn in marks.turns():
                item = marks.summary(turn)
                touched += item["changed"] + item["created"]
        touched = list(dict.fromkeys(touched))
        if not touched:
            ui.info("nothing changed this session — say /review <what> to aim it")
            return
        target = "the changes made to: " + ", ".join(touched[:20])

    if agent.ctx.spawn is None:
        ui.warn("sub-agents are unavailable here")
        return

    task = (
        "Review %s in this project.\n\n"
        "Look for what is actually wrong, not what could be prettier. In "
        "particular:\n"
        "- inputs the code accepts that it should reject, and the reverse\n"
        "- error paths that crash instead of failing cleanly\n"
        "- encoding, newline and platform assumptions\n"
        "- cases the tests do not cover that a user would hit\n\n"
        "Read the code, run the tests if there are any, and report findings "
        "most serious first, each with a path, a line, and how it fails. "
        "If you find nothing real, say so." % target)

    spinner = ui.Spinner("reviewing").start()
    try:
        report, steps = agent.ctx.spawn(
            task, ROLES["review"]["tools"], ROLES["review"]["system"], "review")
    except Exception as exc:
        spinner.stop()
        ui.err("review failed: %s" % exc)
        return
    spinner.stop()

    ui.out("")
    for line in (report or "(the reviewer returned nothing)").splitlines():
        ui.out(ui.render_line(line))
    ui.out("")
    ui.info("reviewed in %d steps — findings are suggestions, not facts" % steps)


def _finish_worktree(tree):
    """Say what is in the worktree, and clean it up if it is empty."""
    if tree.is_untouched():
        tree.remove()
        ui.info("nothing was changed, so the worktree and its branch were removed")
        return
    ui.out("")
    ui.out(ui.c("  the work is on its own branch, not in your checkout:", "bold"))
    for line in tree.summary().splitlines():
        ui.out("  " + line)
    ui.out("")


def _undo(marks, arg):
    if not marks:
        ui.warn("checkpoints are disabled, nothing to undo")
        return
    turns = marks.turns()
    if not turns:
        ui.info("no file changes to undo")
        return

    target = turns[0]
    if arg:
        stripped = arg.lstrip("#")
        if not stripped.isdigit() or int(stripped) not in turns:
            ui.warn("no recorded turn %s — try /changes" % arg)
            return
        target = int(stripped)

    item = marks.summary(target)
    touched = item["changed"] + ["%s (delete)" % p for p in item["created"]]
    ui.out("  " + ui.c("about to revert turn #%d: %s" % (target, item["label"][:40]),
                       "byellow"))
    ui.out("  " + ui.c(", ".join(touched[:10]), "grey"))
    if not ui.confirm("revert these files?", default=True):
        ui.info("kept")
        return

    restored, deleted, failed = marks.undo(target)
    for path in restored:
        ui.out("  " + ui.c("reverted " + path, "bgreen"))
    for path in deleted:
        ui.out("  " + ui.c("removed " + path, "bgreen"))
    for path in failed:
        ui.out("  " + ui.c("could not revert " + path, "bred"))
    ui.info("the model is not aware of this revert — tell it what you undid")


def _rebuild_prompt(agent, root):
    from . import prompt as prompt_mod
    return prompt_mod.build(root, agent.cfg)


# --- helpers ----------------------------------------------------------------

def _banner(agent, root):
    ready = (time.time() - _T0) * 1000
    ui.out("")
    ui.out("  %s  %s" % (ui.c("ajna", "bold", "bcyan"),
                         ui.c("v" + __version__, "grey")))
    ui.out("  %s" % ui.c(agent.cfg.model + "  ·  " + _short(root), "grey"))
    if os.environ.get("AJNA_DEBUG"):
        ui.out("  %s" % ui.c("ready in %.0f ms" % ready, "grey"))
    if "ajna.mcp" in sys.modules:
        from . import mcpmenu
        line = mcpmenu.summary()
        if line:
            ui.out("  " + ui.c(line, "grey"))
    ui.out("  %s" % ui.c("/help for commands · Ctrl-C to interrupt", "grey"))
    ui.out("")


def _short(path, limit=48):
    home = os.path.expanduser("~")
    if path.startswith(home):
        path = "~" + path[len(home):]
    return path if len(path) <= limit else "…" + path[-limit:]


def _status(agent):
    used = agent.tokens()
    budget = agent.cfg.context_tokens
    if used > budget * 0.6:
        ui.out(ui.c("  context %d%% full — /compact to reclaim"
                    % int(100 * used / budget), "grey"))


def _restore(agent, session_id):
    if not session_id:
        return None
    data = session.load(session_id)
    if not data:
        ui.warn("no session %r" % session_id)
        return None
    agent.messages = data.get("messages") or []
    ui.info("restored %d messages from %s" % (len(agent.messages), session_id[:15]))
    return session_id


def _pick_session(root):
    items = session.listing(root, limit=10)
    if not items:
        ui.info("no saved sessions here")
        return None
    ui.out("")
    for i, item in enumerate(items, 1):
        ui.out("  %s  %s  %s" % (ui.c("%d)" % i, "bcyan"),
                                 ui.c("%d turns" % item["turns"], "grey"),
                                 item["title"]))
    try:
        choice = input(ui.c("  pick a number (enter to skip): ", "byellow")).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not choice.isdigit() or not 1 <= int(choice) <= len(items):
        return None
    return items[int(choice) - 1]["id"]


def _install_readline():
    """Line editing and history, where the platform provides it."""
    try:
        import readline
    except ImportError:
        return
    history = os.path.join(config.HOME_DIR, "history")
    try:
        os.makedirs(config.HOME_DIR, exist_ok=True)
        readline.read_history_file(history)
    except OSError:
        pass
    readline.set_history_length(1000)
    import atexit
    atexit.register(lambda: _save_history(readline, history))


def _save_history(readline, path):
    try:
        readline.write_history_file(path)
    except OSError:
        pass


# --- setup ------------------------------------------------------------------

def _ask(prompt, default=""):
    """One question, with the current value as the default."""
    shown = "  %s%s: " % (prompt, " [%s]" % default if default else "")
    answer = input(ui.c(shown, "byellow")).strip()
    return answer or default


def _ask_yes_no(prompt, default=True):
    """A yes/no where the default is visible and Enter takes it.

    The bracketed letter is capitalised to show which one Enter picks. A
    prompt whose default is not stated is a prompt people answer wrongly, and
    a `[y/N]` that actually means yes is worse than no prompt at all — the
    shell chooser in this same file had exactly that bug.
    """
    marker = "[Y/n]" if default else "[y/N]"
    answer = input(ui.c("  %s %s: " % (prompt, marker), "byellow")).strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes", "haan", "1", "true")


def setup(cfg):
    """Ask the four things that actually decide whether ajna can talk.

    The old version asked for a provider by name, always demanded an API key,
    and never once asked about the URL — so the one setup that most needed
    help, pointing at somebody else's endpoint, was the one it could not do.

    Now: pick from a numbered list, confirm or replace the URL, say whether a
    key is needed at all, and only then be asked for one.
    """
    ui.out("")
    ui.out("  " + ui.c("ajna setup", "bold", "bcyan"))
    ui.out("")

    names = sorted(config.PROVIDERS)
    options = names + ["shared"]
    for i, name in enumerate(options, 1):
        if name == "shared":
            note = "someone gave me an ajna proxy URL"
        else:
            note = config.PROVIDERS[name]["base_url"]
        marker = ui.c("  <- current", "bcyan") if name == cfg.provider else ""
        ui.out("  %s %-14s %s%s" % (ui.c("%d)" % i, "bcyan"), name,
                                    ui.c(note, "grey"), marker))
    ui.out("")

    try:
        # The default is whatever is already set, at the position it sits in
        # the list. Offering "1" regardless is how a confirmation quietly
        # changes the thing it was confirming.
        current = cfg.provider if cfg.provider in options else options[0]
        position = options.index(current) + 1
        answer = _ask("choose", str(position))

        if answer.isdigit() and 1 <= int(answer) <= len(options):
            chosen = options[int(answer) - 1]
        elif answer in options:
            chosen = answer
        else:
            ui.err("not one of the choices")
            return 2

        if chosen == "shared":
            # Somebody else is running `/proxy`. Their endpoint speaks the
            # ollama shape, and the thing they hand out is a token that goes
            # where a key would.
            cfg.provider = "ollama"
            preset = config.PROVIDERS["ollama"]
            ui.out("")
            ui.out("  " + ui.c("Paste the two things they gave you.", "grey"))
            url = _ask("their URL", "")
            if not url:
                ui.err("no URL, nothing to point at")
                return 2
            if "://" not in url:
                url = "http://" + url
            cfg.base_url = url.rstrip("/")
            token = _ask("their token", "")
            cfg.api_key = token
            cfg["api_key_required"] = bool(token)
        else:
            # Read before overwriting. Setting `cfg.provider` first and then
            # asking whether it changed makes the answer always "no", so
            # picking ollama-local offered `https://ollama.com` as the URL to
            # accept -- one Enter away from being pointed at the wrong host.
            switching = chosen != cfg.provider
            cfg.provider = chosen
            preset = config.PROVIDERS[chosen]
            ui.out("")
            suggested = (preset["base_url"] if switching or not cfg.base_url
                         else cfg.base_url)
            cfg.base_url = _ask("URL", suggested)

            # Asked, not assumed. A local server, a company gateway and an
            # ollama endpoint behind a proxy all take no key, and being told
            # to produce one that does not exist -- on every start, with no
            # way to say "there isn't one" -- was a real complaint.
            probe = dict(cfg)
            probe["api_key"] = ""
            probe["base_url"] = cfg.base_url
            if switching:
                # A "no key" answer given for the previous provider says
                # nothing about this one.
                probe.pop("api_key_required", None)
                # Nor do its key and model. Offered as defaults, one Enter
                # sent one company's key to another, and asked the new
                # provider for a model only the old one has.
                cfg.api_key = ""
                cfg.model = ""
            likely = config.needs_key(probe)
            if _ask_yes_no("does this endpoint need an API key?", likely):
                shown = (cfg.api_key[:6] + "...") if cfg.api_key else ""
                key = _ask("api key", shown)
                if key and not key.endswith("..."):
                    cfg.api_key = key
                cfg["api_key_required"] = True
            else:
                cfg.api_key = ""
                cfg["api_key_required"] = False
                ui.out("  " + ui.c("no key — ajna will stop asking for one",
                                   "grey"))

        ui.out("")
        cfg.model = _ask("model", cfg.model or preset["default_model"])
    except (EOFError, KeyboardInterrupt):
        ui.out("")
        return 1

    ui.out("")
    spinner = ui.Spinner("verifying").start()
    client = Client(cfg)
    try:
        reply = client.complete(
            [{"role": "user", "content": "Reply with the single word: ready"}],
            max_tokens=16)
        spinner.stop()
        ui.out("  " + ui.c("* %s responded" % cfg.model, "bgreen")
               + ui.c("  (%s)" % reply.strip()[:40], "grey"))
    except ProviderError as exc:
        spinner.stop()
        ui.err(exc)
        # Saying which of the four answers is most likely wrong is worth more
        # than "check your settings".
        ui.out("  " + ui.c("the URL, the key, or the model name — in that "
                           "order of likelihood", "grey"))
        ui.warn("saving anyway — rerun --setup to change it")

    cfg.save()
    ui.out("  " + ui.c("saved to %s" % config.CONFIG_PATH, "grey"))
    ui.out("")
    ui.out("  start with: " + ui.c("ajna", "bcyan"))
    ui.out("")
    return 0

