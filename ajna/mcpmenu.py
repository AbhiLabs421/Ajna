"""`/mcp`: look at the MCP servers, or register a new one and see its tools.

A server is tried before it is saved, and its tools are shown before the model
may use them. Everything here also works as one line (`/mcp add URL`) and
outside a session (`ajna mcp`), where no model or key is needed.
"""

import getpass
import re

from . import config, mcp, ui

USAGE = """  /mcp                    menu: review servers, or register a new one
  /mcp add URL            register a server (a command also works: npx -y ...)
  /mcp check [name]       connect again and list the tools that answer
  /mcp off NAME, on NAME  stop or start using a server, without forgetting it
  /mcp remove NAME        forget it"""
VERBS = ("add", "register", "new", "check", "review", "list", "tools", "on", "off", "remove", "delete", "help")


def is_command(words):
    """True for `mcp`, `mcp on`, `mcp add URL`; not for a sentence that starts with mcp."""
    if not words or words[0].lower() != "mcp":
        return False
    if len(words) == 1:
        return True
    verb = words[1].lower()
    if verb in ("add", "register", "new"):
        return len(words) == 2 or _looks_like_url(words[2]) or words[2] in ("npx", "uvx", "node", "python", "docker")
    return verb in VERBS and len(words) <= 3 and (len(words) == 2 or not _looks_like_url(words[2]))


def run(cfg, words, changed=lambda: None):
    """Do `/mcp ...`. `changed` is called when the set of tools is different."""
    verb = words[0].lower() if words else ""
    rest = words[1:]
    try:
        if verb in ("add", "register", "new"):
            return register(cfg, rest, changed)
        if verb in ("check", "review", "list", "tools"):
            return check(cfg, rest[0] if rest else None, changed)
        if verb in ("on", "off", "remove", "delete") and rest:
            return switch(cfg, rest[0], verb, changed)
        if verb and verb != "on":
            ui.out(USAGE)
            return 0 if verb == "help" else 2
        return menu(cfg, changed)
    except (EOFError, KeyboardInterrupt):
        ui.out("")
        ui.info("nothing was changed")
        return 1


def _specs(cfg):
    specs = cfg.get("mcp_servers")
    return specs if isinstance(specs, dict) else {}


def _save(cfg, specs):
    cfg["mcp_servers"] = specs
    config.save_setting("mcp_servers", specs)


def _clean(text, limit):
    """A server's own words, made safe to print on one line."""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(text or ""))       # colours, cursor moves
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]+", " ", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _state(name, spec):
    if spec.get("disabled"):
        return "off", "grey"
    if name in mcp.SERVERS:
        return "connected, %s" % mcp.count(len(mcp.SERVERS[name].registered)), "bgreen"
    if name in mcp.FAILED:
        return "not connected", "bred"
    return "not checked yet", "grey"


def summary():
    """One line for the start of a session, or ''."""
    if not mcp.SERVERS and not mcp.FAILED:
        return ""
    tools = sum(len(s.registered) for s in mcp.SERVERS.values())
    lost = ", %d not connected" % len(mcp.FAILED) if mcp.FAILED else ""
    return "mcp: %d server%s, %s%s · /mcp" % (len(mcp.SERVERS), "" if len(mcp.SERVERS) == 1 else "s",
                                              mcp.count(tools), lost)


def show_tools(server):
    names = server.registered or [mcp.local_name(server.name, t["name"]) for t in server.tools]
    room = max(30, ui.width() - 6)
    wide = min(max([len(n) for n in names] or [0]), room // 2)
    for name, tool in zip(names, server.tools):
        name = _clean(name, 64)
        ui.out("    %s  %s" % (ui.c(name.ljust(wide), "bcyan"),
                               ui.c(_clean(tool.get("description"), max(10, room - max(wide, len(name)) - 2)), "grey")))


# --- the menu ----------------------------------------------------------------

def menu(cfg, changed):
    specs = _specs(cfg)
    if not specs:
        ui.info("no MCP servers yet")
        return register(cfg, [], changed)
    live = sum(1 for n in specs if n in mcp.SERVERS)
    pick = ui.menu("MCP servers", [
        ("Review", "%d registered, %d connected: see tools, turn off, remove" % (len(specs), live)),
        ("Register a new server", "paste its URL"),
    ])
    if pick is None:
        return 0
    if pick == 1:
        return register(cfg, [], changed)
    names = sorted(specs)
    pick = ui.menu("Which server?", [(n, _state(n, specs[n])[0] + "  " + mcp.Server(n, specs[n]).where())
                                     for n in names])
    if pick is None:
        return 0
    return review(cfg, names[pick], changed)


def review(cfg, name, changed):
    spec = _specs(cfg)[name]
    if name in mcp.SERVERS:
        ui.out("  %s  %s" % (ui.c(name, "bold"), ui.c(mcp.SERVERS[name].where(), "grey")))
        show_tools(mcp.SERVERS[name])
    elif name in mcp.FAILED:
        ui.warn(mcp.FAILED[name])
    off = spec.get("disabled")
    actions = [("Check it now", "connect again and list its tools"),
               ("Turn on", "") if off else ("Turn off", "keep it, but do not use it"),
               ("Remove", "forget it and its token")]
    pick = ui.menu(name, actions)
    if pick is None:
        return 0
    if pick == 0:
        return check(cfg, name, changed)
    if pick == 1:
        return switch(cfg, name, "on" if off else "off", changed)
    if not ui.confirm("forget %s?" % name):
        return 0
    return switch(cfg, name, "remove", changed)


def check(cfg, name, changed):
    """Connect again and say which tools the model now has."""
    specs = _specs(cfg)
    if name and name not in specs:
        ui.err("no MCP server called %r; there %s: %s" % (
            name, "is" if len(specs) == 1 else "are", ", ".join(sorted(specs)) or "none"))
        return 2
    if not specs:
        ui.info("no MCP servers yet. Register one: /mcp add URL")
        return 0
    bad = 0
    for one in [name] if name else sorted(specs):
        spec = specs[one]
        if spec.get("disabled"):
            ui.out("  %s  %s" % (ui.c(one, "bold"), ui.c("off (/mcp on %s)" % one, "grey")))
            continue
        spinner = ui.Spinner("connecting to %s" % one).start()
        try:
            server = mcp.connect(one, spec)
        except mcp.MCPError as exc:
            spinner.stop()
            mcp.disconnect(one)
            mcp.FAILED[one] = str(exc)
            ui.err("%s: %s" % (one, exc))
            bad += 1
            continue
        finally:
            spinner.stop()
        ui.out("  %s %s  %s" % (ui.c("✓", "bgreen"), ui.c(one, "bold"),
                                ui.c("%s registered  %s" % (mcp.count(len(server.registered)), server.where()), "grey")))
        show_tools(server)
    changed()
    return 1 if bad else 0


def switch(cfg, name, verb, changed):
    specs = dict(_specs(cfg))
    if name not in specs:
        ui.err("no MCP server called %r; there are: %s" % (name, ", ".join(sorted(specs)) or "none"))
        return 2
    if verb == "on":
        specs[name] = {k: v for k, v in specs[name].items() if k != "disabled"}
        _save(cfg, specs)
        return check(cfg, name, changed)
    if verb == "off":
        specs[name] = dict(specs[name], disabled=True)
    else:
        del specs[name]
    _save(cfg, specs)
    mcp.disconnect(name)
    changed()
    ui.info("%s is %s" % (name, "off; /mcp on %s brings it back" % name if verb == "off" else "forgotten"))
    return 0


# --- registering -------------------------------------------------------------

def _looks_like_url(text):
    return bool(re.match(r"https?://|(localhost|\d+(\.\d+){3})(:\d+)?(/|$)|[\w-]+(\.[\w-]+)+(:\d+)?/", text, re.I))


def _local(url):
    return bool(re.match(r"https?://(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|\[::1\])", url, re.I))


def read_target(words):
    """What was typed, as a server's settings: a URL, or a command to run here."""
    words = [w.strip("\"'") for w in words if w.strip("\"'")]
    if len(words) == 1 and _looks_like_url(words[0]):
        url = words[0]
        if "://" not in url:
            url = ("http://" if _local("http://" + url) else "https://") + url
        return {"url": url}
    if len(words) == 1 and re.match(r"\w+://", words[0]):
        raise mcp.MCPError("only http and https addresses work, not %s" % words[0])
    return {"command": words[0], "args": words[1:]}


def suggest_name(spec, taken=()):
    if spec.get("url"):
        host = re.sub(r"^https?://([^/@]*@)?", "", spec["url"]).split("/")[0].split(":")[0]
        labels = [p for p in host.split(".") if p not in ("mcp", "www", "api", "com", "org", "net", "dev", "app")]
        name = "local" if _local(spec["url"]) else max(labels or [host], key=len)
    else:
        rest = [a for a in spec.get("args") or [] if not a.startswith("-")]
        name = re.split(r"[/\\]", (rest or [spec["command"]])[0])[-1]
        name = re.sub(r"@[\d.]+$|@latest$|\.\w{1,3}$|\b(mcp|server)\b[-_]?|[-_]?\b(mcp|server)\b", "", name)
    name = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:24] or "server"
    base, n = name, 2
    while name in taken:
        name, n = "%s%d" % (base, n), n + 1
    return name


def _token_header(text):
    match = re.match(r"^([A-Za-z][\w-]*):\s*(\S.*)$", text)     # "X-Api-Key: abc"
    if match:
        return {match.group(1): match.group(2).strip()}
    return {"Authorization": text if text.lower().startswith("bearer ") else "Bearer " + text}


def register(cfg, words, changed):
    specs = dict(_specs(cfg))
    if not words:
        ui.out("  " + ui.c("Paste the server's URL, such as https://mcp.deepwiki.com/mcp", "grey"))
        ui.out("  " + ui.c("(or a command that starts one here, such as: npx -y @scope/server)", "grey"))
        words = input(ui.c("  url: ", "byellow")).split()
        if not words:
            ui.info("nothing was changed")
            return 1
    try:
        spec = read_target(words)
        for name, had in specs.items():
            if had.get("url") == spec.get("url") and had.get("command") == spec.get("command") \
                    and list(had.get("args") or []) == list(spec.get("args") or []):
                ui.info("this one is already registered, as %s" % name)
                return check(cfg, name, changed)
        name = suggest_name(spec, specs)
        server = _try(name, spec)
    except mcp.MCPError as exc:
        ui.err(exc)
        ui.info("nothing was saved")
        return 1
    try:
        if not server.tools:
            ui.warn("it answered, but it offers no tools, so there is nothing to register")
            return 1
        ui.out("  %s %s  %s" % (ui.c("✓", "bgreen"), ui.c("connected", "bold"), ui.c("%s offers %s:" % (
            _clean(server.title, 40) or name, mcp.count(len(server.tools))), "grey")))
        show_tools(server)
        ui.out("  " + ui.c("What you ask of these tools is sent to %s." % server.where(), "grey"))
        if ui.at_keyboard() and not ui.confirm("let ajna use them?", True):
            ui.info("nothing was saved")
            return 1
        typed = input(ui.c("  name [%s]: " % name, "byellow")).strip() if ui.at_keyboard() else ""
        if typed and typed != name:
            server.name = name = suggest_name({"command": typed}, specs)
    except BaseException:
        server.stop()
        raise
    specs[name] = server.spec
    _save(cfg, specs)
    mcp.use(server)
    changed()
    ui.out("  %s %s" % (ui.c("✓", "bgreen"), "%s registered as %s_..." % (mcp.count(len(server.registered)), name)))
    ui.out("  " + ui.c("Now just ask. ajna asks before each call; answer `a` to always allow a tool.", "grey"))
    return 0


def _try(name, spec):
    """Connect, asking for a token if the server wants one."""
    for attempt in range(3):
        server = mcp.Server(name, spec)
        spinner = ui.Spinner("connecting to %s" % server.where()).start()
        try:
            server.start()
            return server
        except mcp.NeedsLogin as exc:
            spinner.stop()
            ui.warn(exc)
            if attempt == 2 or not ui.at_keyboard():
                raise mcp.MCPError("it needs a token. Get one from the service's own settings page")
        finally:
            spinner.stop()
        if spec["url"].lower().startswith("http://") and not _local(spec["url"]):
            raise mcp.MCPError("this address is http, not https, so a token would travel in the open. "
                               "Use its https address")
        ui.out("  " + ui.c("Paste its token or API key (hidden). ${NAME} reads it from the environment instead of "
                           "saving it. ajna cannot sign in through a browser yet.", "grey"))
        token = getpass.getpass("  token: ").strip()
        if not token:
            raise mcp.MCPError("no token was given")
        spec = dict(spec, headers=_token_header(token))
    raise mcp.MCPError("the token was not accepted")
