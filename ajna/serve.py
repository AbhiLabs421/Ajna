"""Ajna as a small web service, so a machine with nothing can still use it.

The situation this exists for: one machine has Python, a model and a network.
Another has a browser and that is all. The second should still be able to get
work done.

**The work happens on the host, not on the visitor.** That sentence is the
whole design, and the difference between this and a backdoor. A page cannot
run commands on the computer that opened it -- browsers prevent that on
purpose -- and any arrangement that gets around it is a remote access trojan
whatever it is called. So the agent runs here, on files here, and the visitor
sees the result.

That still hands anyone with the link the power to run an agent on this
machine, which is not a small thing. Four defences, none of them optional:

  **A token.** Generated per run, compared with `hmac.compare_digest`, and
  required on every request. Without it the answer is 404 rather than 403 --
  a 403 confirms there is something here to guess at.

  **A workspace per visitor.** Each session gets its own directory and a
  confined context, so `../../..` is refused rather than resolved. Confinement
  is off in ordinary local use and on here, because here the person steering
  the agent is not the person who owns the disk.

  **Localhost by default.** Serving to the network is a separate, explicit
  choice, and it says plainly what it is doing when you make it.

  **The host sees everything.** Every prompt and every command appears in the
  terminal running the server. An agent working on your machine for someone
  else should never be quiet about it.
"""

import hmac
import json
import os
import secrets
import shutil
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import HOME_DIR

SERVED_DIR = os.path.join(HOME_DIR, "served")

# What a visitor's agent is allowed to do.
MODES = {
    # Read and write inside the workspace. No shell, no network.
    "safe": {"tools": {"read", "write", "edit", "ls", "glob", "grep", "todo",
                       "docs", "notebook", "imagine", "recolour", "restyle"},
             "label": "files only, inside the workspace"},
    # Everything, but each shell command waits for the host to allow it.
    "ask": {"tools": None,
            "label": "everything, with the host approving each command"},
    # Everything, no approval. Explicit, and warned about.
    "open": {"tools": None,
             "label": "everything, unattended"},
}

MAX_SESSIONS = 24
MAX_PROMPT = 8000
IDLE_SECONDS = 3600


class Turn:
    __slots__ = ("id", "events", "done", "error", "started", "trace")

    def __init__(self, turn_id):
        self.id = turn_id
        self.events = []
        self.done = False
        self.error = None
        self.trace = ""
        self.started = time.time()


class Session:
    """One visitor: their workspace, their agent, their history."""

    def __init__(self, sid, workspace, agent, ctx):
        self.id = sid
        self.workspace = workspace
        self.agent = agent
        self.ctx = ctx
        self.turns = []
        self.lock = threading.Lock()
        self.busy = False
        self.touched = time.time()

    def turn(self, turn_id):
        for turn in self.turns:
            if turn.id == turn_id:
                return turn
        return None


class Service:
    """Sessions, workspaces and the one lock that keeps them apart."""

    def __init__(self, cfg, mode="safe", on_note=None, root=None):
        self.cfg = cfg
        self.mode = mode if mode in MODES else "safe"
        self.token = secrets.token_urlsafe(24)
        self.sessions = {}
        self.lock = threading.Lock()
        self.on_note = on_note or (lambda *a: None)
        self.root = root or SERVED_DIR
        os.makedirs(self.root, exist_ok=True)

    # -- authentication ------------------------------------------------

    def authorised(self, given):
        """Constant-time compare. A `==` here leaks the token one byte at a
        time to anyone patient enough to measure."""
        return bool(given) and hmac.compare_digest(str(given), self.token)

    # -- sessions ------------------------------------------------------

    def session(self, sid, create=True):
        with self.lock:
            existing = self.sessions.get(sid)
            if existing is not None:
                existing.touched = time.time()
                return existing
            if not create:
                return None
            self._evict()
            if len(self.sessions) >= MAX_SESSIONS:
                return None
            session = self._build(sid)
            self.sessions[sid] = session
            return session

    def _evict(self):
        stale = [sid for sid, s in self.sessions.items()
                 if not s.busy and time.time() - s.touched > IDLE_SECONDS]
        for sid in stale:
            self._drop(sid)

    def _drop(self, sid):
        session = self.sessions.pop(sid, None)
        if session is not None:
            shutil.rmtree(session.workspace, ignore_errors=True)
            self.on_note("closed", sid, "")

    def close(self, sid):
        with self.lock:
            self._drop(sid)

    def _build(self, sid):
        from .agent import Agent
        from .tools import Context

        workspace = os.path.join(self.root, sid)
        os.makedirs(workspace, exist_ok=True)

        settings = MODES[self.mode]
        ctx = Context(workspace, self.cfg,
                      permit=self._permission(sid),
                      confine=True)
        agent = Agent(self.cfg, ctx,
                      tool_filter=settings["tools"],
                      show_text=False)
        return Session(sid, workspace, agent, ctx)

    def _permission(self, sid):
        """Who is asked when a served agent wants to do something.

        In `safe` mode nothing that needs asking is reachable at all. In
        `ask` mode the question goes to the host's terminal, because the
        visitor cannot answer for a machine that is not theirs. In `open`
        mode there is no question, which is why choosing it takes a flag and
        prints a warning.
        """
        if self.mode == "open":
            return lambda *a, **k: True

        def ask(kind, subject, preview=None):
            answer = self.on_note("permission", sid,
                                  "%s %s" % (kind, subject))
            return bool(answer)

        return ask

    # -- running -------------------------------------------------------

    def ask(self, session, prompt):
        """Start a turn. Returns the turn, already running in a thread."""
        turn = Turn(len(session.turns) + 1)
        session.turns.append(turn)

        def emit(kind, payload):
            if kind == "text":
                turn.events.append({"kind": "text", "text": str(payload)})
            elif kind == "tool_start":
                turn.events.append({"kind": "tool",
                                    "text": _label(payload)})
            elif kind == "tool_end":
                call, result = payload
                turn.events.append({
                    "kind": "tool_done",
                    "text": _label(call),
                    "error": bool(getattr(result, "error", False))})

        def work():
            session.busy = True
            try:
                session.agent.on_event = emit
                answer = session.agent.run(prompt)
                turn.events.append({"kind": "answer", "text": answer or ""})
            except Exception as exc:                            # noqa: BLE001
                import traceback
                turn.error = "%s: %s" % (type(exc).__name__, exc)
                turn.trace = traceback.format_exc()
                turn.events.append({"kind": "error", "text": turn.error})
            finally:
                turn.done = True
                session.busy = False
                session.touched = time.time()

        threading.Thread(target=work, daemon=True).start()
        return turn


def _label(call):
    name = getattr(call, "name", "tool")
    try:
        from . import tools as tools_mod
        tool = tools_mod.REGISTRY.get(name)
        if tool is not None:
            return tool.label(getattr(call, "args", {}) or {})
    except Exception:                                           # noqa: BLE001
        pass
    return name


# --- files a visitor brings with them ---------------------------------------

MAX_UPLOAD = 8 * 1024 * 1024
MAX_FILES = 200


def safe_name(name):
    """A filename that cannot escape the workspace, or None.

    Everything about a name that arrives over the network is untrusted: the
    separators, the dots, the drive letter, the length. Taking `basename` is
    not enough on its own -- `..` survives it, and on Windows so does `C:x`.

    The rule in two steps, and the order matters. First the path is thrown
    away and only the last component kept, so `../../etc/passwd` becomes
    `passwd` and lands in the workspace like anything else. Then that
    component must survive an allowlist -- no leading dot, no colon, nothing
    outside a short set of characters, nothing over 120 long -- and if it
    does not, it is refused rather than scrubbed. A silently "cleaned up"
    name writes to a file the person did not ask for.
    """
    if not name or not isinstance(name, str):
        return None
    name = name.replace("\\", "/").split("/")[-1].strip()
    if not name or name in (".", "..") or name.startswith("."):
        return None
    if ":" in name or len(name) > 120:
        return None
    kept = "".join(c for c in name
                   if c.isalnum() or c in "._- ()[]+,@")
    return kept if kept == name else None


def list_files(session):
    """What is in this visitor's workspace, newest first."""
    out = []
    root = session.workspace
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            full = os.path.join(base, name)
            try:
                stat = os.stat(full)
            except OSError:
                continue
            out.append({"name": os.path.relpath(full, root).replace("\\", "/"),
                        "bytes": stat.st_size,
                        "at": stat.st_mtime})
    out.sort(key=lambda item: -item["at"])
    return out[:MAX_FILES]


def store_upload(session, name, data):
    """Write one uploaded file into the session workspace.

    Returns (stored name, error). The workspace is the only place it can
    land: `safe_name` has already refused anything with a separator in it,
    and the join happens against this session's directory and no other.
    """
    clean = safe_name(name)
    if clean is None:
        return None, ("%r is not a name this will write. Letters, digits, "
                      "dots, dashes and spaces only, and no folders."
                      % (name or "")[:60])
    if len(data) > MAX_UPLOAD:
        return None, "that file is larger than %d MB" % (MAX_UPLOAD // 1048576)
    if len(list_files(session)) >= MAX_FILES:
        return None, "this workspace already holds %d files" % MAX_FILES

    path = os.path.join(session.workspace, clean)
    try:
        with open(path, "wb") as fh:
            fh.write(data)
    except OSError as exc:
        return None, "could not write it: %s" % exc
    return clean, None


def read_file(session, name):
    """Read one file out of the workspace, or (None, why not)."""
    clean = safe_name(name)
    if clean is None:
        return None, "no such file"
    path = os.path.join(session.workspace, clean)
    if not os.path.isfile(path):
        return None, "no such file"
    try:
        if os.path.getsize(path) > MAX_UPLOAD:
            return None, "that file is too large to send back"
        with open(path, "rb") as fh:
            return fh.read(), None
    except OSError as exc:
        return None, str(exc)


# --- handing over the real thing --------------------------------------------

# Where package.py leaves its builds. Offered for download when one is there.
HANDOUTS = (
    ("ajna.exe", "one file, runs on Windows with no Python",
     "application/vnd.microsoft.portable-executable"),
    ("ajna.pyz", "one file, needs Python on your machine",
     "application/octet-stream"),
)


def handouts(dist=None):
    """Builds sitting in `dist/` that a visitor could be given.

    This page cannot run anything on the machine that opened it. No page can:
    browsers have no API for it, and a permission dialog would not change
    that -- if a page could ask for and get a shell, every page could.

    What it *can* do is hand over the program. A visitor downloads it, runs
    it themselves, and from that moment the commands run on their machine, on
    their files, under their own account. The consent is real because the act
    is theirs, which is the same reason this is not a backdoor.
    """
    dist = dist or os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "dist")
    found = []
    for name, note, kind in HANDOUTS:
        path = os.path.join(dist, name)
        if os.path.isfile(path):
            found.append({"name": name, "note": note, "kind": kind,
                          "bytes": os.path.getsize(path), "path": path})
    return found


def handout_path(name, dist=None):
    for item in handouts(dist):
        if item["name"] == name:
            return item
    return None


# --- the HTTP layer ---------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    service = None
    server_version = "ajna"
    sys_version = ""

    def log_message(self, *args):
        pass          # the service prints what matters; this prints noise

    # -- helpers -------------------------------------------------------

    def _token(self, query):
        header = self.headers.get("X-Ajna-Token")
        if header:
            return header
        return (query.get("t") or [None])[0]

    def _send(self, code, body, content_type="application/json"):
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        # Nothing here should be embedded, cached, or sniffed into being
        # something else.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, code, payload):
        self._send(code, json.dumps(payload))

    def _nothing_here(self):
        """The answer to a bad or missing token.

        404, not 403. A 403 says "there is something here and you guessed
        wrong", which is an invitation to keep guessing.
        """
        self._send(404, "Not found", "text/plain; charset=utf-8")

    # -- routes --------------------------------------------------------

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if not self.service.authorised(self._token(query)):
            return self._nothing_here()

        if parsed.path in ("/", "/index.html"):
            return self._send(200, PAGE.replace("__TOKEN__", self.service.token)
                              .replace("__MODE__", self.service.mode)
                              .replace("__MODE_LABEL__",
                                       MODES[self.service.mode]["label"]),
                              "text/html; charset=utf-8")

        if parsed.path == "/api/events":
            sid = (query.get("session") or [""])[0]
            session = self.service.session(sid, create=False)
            if session is None:
                return self._json(404, {"error": "no such session"})
            try:
                turn_id = int((query.get("turn") or ["0"])[0])
                start = int((query.get("from") or ["0"])[0])
            except ValueError:
                return self._json(400, {"error": "turn and from must be numbers"})
            turn = session.turn(turn_id)
            if turn is None:
                return self._json(404, {"error": "no such turn"})

            # Wait briefly for something new rather than returning empty and
            # inviting the browser to hammer the server.
            deadline = time.time() + 20
            while len(turn.events) <= start and not turn.done \
                    and time.time() < deadline:
                time.sleep(0.1)
            return self._json(200, {
                "events": turn.events[start:],
                "next": len(turn.events),
                "done": turn.done,
                "error": turn.error})

        if parsed.path == "/api/files":
            sid = (query.get("session") or [""])[0]
            session = self.service.session(sid, create=False)
            if session is None:
                return self._json(200, {"files": []})
            return self._json(200, {"files": list_files(session)})

        if parsed.path == "/api/handouts":
            return self._json(200, {"builds": [
                {"name": h["name"], "note": h["note"], "bytes": h["bytes"]}
                for h in handouts()]})

        if parsed.path == "/api/build":
            item = handout_path((query.get("name") or [""])[0])
            if item is None:
                return self._json(404, {"error": "no such build"})
            try:
                with open(item["path"], "rb") as fh:
                    data = fh.read()
            except OSError as exc:
                return self._json(500, {"error": str(exc)})
            self.send_response(200)
            self.send_header("Content-Type", item["kind"])
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % item["name"])
            self.end_headers()
            self.wfile.write(data)
            return

        if parsed.path == "/api/download":
            sid = (query.get("session") or [""])[0]
            session = self.service.session(sid, create=False)
            if session is None:
                return self._json(404, {"error": "no such session"})
            name = (query.get("name") or [""])[0]
            data, problem = read_file(session, name)
            if problem:
                return self._json(404, {"error": problem})
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            # The filename is quoted and already known to hold no separators
            # or quotes -- safe_name refused anything else before it was
            # written.
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % safe_name(name))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return

        return self._json(404, {"error": "no such endpoint"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if not self.service.authorised(self._token(query)):
            return self._nothing_here()

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "bad Content-Length"})
        # base64 costs a third on top, and an upload travels inside the
        # JSON body, so the cap has to be the file limit plus that.
        if length > MAX_UPLOAD * 4 // 3 + 8192:
            return self._json(413, {"error": "that is too much to send"})
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(400, {"error": "body is not JSON"})

        if parsed.path == "/api/ask":
            sid = str(payload.get("session") or "")[:64]
            if not sid.replace("-", "").replace("_", "").isalnum():
                return self._json(400, {"error": "bad session id"})
            prompt = str(payload.get("prompt") or "").strip()
            if not prompt:
                return self._json(400, {"error": "empty prompt"})
            if len(prompt) > MAX_PROMPT:
                return self._json(413, {"error": "prompt is too long"})

            session = self.service.session(sid)
            if session is None:
                return self._json(503, {"error": "too many sessions open"})
            if session.busy:
                return self._json(409, {"error": "this session is still working"})

            self.service.on_note("ask", sid, prompt)
            turn = self.service.ask(session, prompt)
            return self._json(200, {"turn": turn.id})

        if parsed.path == "/api/upload":
            sid = str(payload.get("session") or "")[:64]
            if not sid.replace("-", "").replace("_", "").isalnum():
                return self._json(400, {"error": "bad session id"})
            session = self.service.session(sid)
            if session is None:
                return self._json(503, {"error": "too many sessions open"})
            import base64 as b64
            try:
                data = b64.b64decode(payload.get("data") or "")
            except Exception:                                   # noqa: BLE001
                return self._json(400, {"error": "the file did not decode"})
            stored, problem = store_upload(session, payload.get("name"), data)
            if problem:
                return self._json(400, {"error": problem})
            self.service.on_note("upload", sid,
                                 "%s (%d bytes)" % (stored, len(data)))
            return self._json(200, {"stored": stored})

        if parsed.path == "/api/close":
            sid = str(payload.get("session") or "")[:64]
            self.service.close(sid)
            return self._json(200, {"closed": True})

        return self._json(404, {"error": "no such endpoint"})


def start(cfg, host="127.0.0.1", port=0, mode="safe", on_note=None):
    """Start the service. Returns (server, service, url)."""
    service = Service(cfg, mode=mode, on_note=on_note)
    handler = type("BoundHandler", (Handler,), {"service": service})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    if host in ("0.0.0.0", "::"):
        from . import netinfo
        shown = netinfo.routed_address() or "127.0.0.1"
    else:
        shown = host
    url = "http://%s:%d/?t=%s" % (shown, server.server_port, service.token)
    return server, service, url


PAGE = """<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ajna</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; background:#0d1117; color:#c9d1d9; font:15px/1.6
         ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  header { padding:14px 20px; border-bottom:1px solid #21262d;
           display:flex; gap:14px; align-items:baseline; flex-wrap:wrap; }
  header b { color:#58a6ff; letter-spacing:.5px; }
  header span { color:#8b949e; font-size:13px; }
  #log { padding:20px; max-width:900px; }
  .turn { margin-bottom:26px; }
  .you { color:#7ee787; white-space:pre-wrap; margin-bottom:10px; }
  .you::before { content:"> "; color:#3fb950; }
  .tool { color:#8b949e; font-size:13px; }
  .tool.err { color:#f85149; }
  .out { white-space:pre-wrap; margin-top:8px; }
  .err { color:#f85149; white-space:pre-wrap; }
  form { position:sticky; bottom:0; background:#0d1117;
         border-top:1px solid #21262d; padding:14px 20px; display:flex;
         gap:10px; max-width:900px; }
  textarea { flex:1; background:#161b22; color:#c9d1d9; border:1px solid #30363d;
             border-radius:6px; padding:10px; font:inherit; resize:vertical;
             min-height:44px; }
  button { background:#238636; color:#fff; border:0; border-radius:6px;
           padding:0 20px; font:inherit; cursor:pointer; }
  button:disabled { background:#30363d; color:#8b949e; cursor:default; }
  #files { padding:0 20px 4px; max-width:900px; }
  #drop { display:block; border:1px dashed #30363d; border-radius:6px;
          padding:12px; text-align:center; color:#8b949e; font-size:13px;
          cursor:pointer; }
  #drop.over { border-color:#3fb950; color:#7ee787; }
  #have { margin-top:8px; font-size:13px; }
  #have a { color:#58a6ff; text-decoration:none; margin-right:14px; }
  #have a:hover { text-decoration:underline; }
  #have span { color:#8b949e; }
  #builds { padding:0 20px 10px; max-width:900px; font-size:13px; }
  #builds .why { color:#8b949e; margin:10px 0 6px; line-height:1.5; }
  #builds .build { display:block; color:#58a6ff; text-decoration:none;
                   padding:6px 0; }
  #builds .build:hover { text-decoration:underline; }
</style>
<header>
  <b>ajna</b>
  <span>running on the host machine &mdash; __MODE_LABEL__</span>
</header>
<div id="log"></div>
<div id="files">
  <label id="drop">
    <input type="file" id="pick" multiple hidden>
    <span>drop your files here, or click to choose</span>
  </label>
  <div id="have"></div>
</div>
<div id="builds"></div>
<form id="f">
  <textarea id="q" placeholder="ask for something&hellip;" autofocus></textarea>
  <button id="go">send</button>
</form>
<script>
const TOKEN = "__TOKEN__";
const SESSION = (localStorage.getItem("ajna-session") ||
  (Math.random().toString(36).slice(2) + Date.now().toString(36)));
localStorage.setItem("ajna-session", SESSION);

const log = document.getElementById("log");
const form = document.getElementById("f");
const box = document.getElementById("q");
const go = document.getElementById("go");

function el(cls, text) {
  const node = document.createElement("div");
  node.className = cls;
  node.textContent = text;
  return node;
}

async function post(path, body) {
  const res = await fetch(path + "?t=" + encodeURIComponent(TOKEN), {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body)
  });
  return {ok: res.ok, data: await res.json().catch(() => ({}))};
}

async function follow(turn, into) {
  let from = 0;
  const out = el("out", "");
  for (;;) {
    const res = await fetch("/api/events?t=" + encodeURIComponent(TOKEN) +
      "&session=" + SESSION + "&turn=" + turn + "&from=" + from);
    if (!res.ok) { into.appendChild(el("err", "lost the connection")); return; }
    const data = await res.json();
    for (const event of data.events) {
      if (event.kind === "text") {
        if (!out.parentNode) into.appendChild(out);
        out.textContent += event.text;
      } else if (event.kind === "tool") {
        into.appendChild(el("tool", "\\u25cf " + event.text));
      } else if (event.kind === "tool_done" && event.error) {
        into.appendChild(el("tool err", "  " + event.text + " failed"));
      } else if (event.kind === "answer") {
        if (!out.parentNode && event.text) {
          into.appendChild(el("out", event.text));
        }
      } else if (event.kind === "error") {
        into.appendChild(el("err", event.text));
      }
    }
    from = data.next;
    window.scrollTo(0, document.body.scrollHeight);
    if (data.done) return;
  }
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const prompt = box.value.trim();
  if (!prompt) return;
  box.value = "";
  go.disabled = true;

  const turnBox = el("turn", "");
  turnBox.appendChild(el("you", prompt));
  log.appendChild(turnBox);
  window.scrollTo(0, document.body.scrollHeight);

  const {ok, data} = await post("/api/ask", {session: SESSION, prompt});
  if (!ok) {
    turnBox.appendChild(el("err", data.error || "the host refused that"));
  } else {
    await follow(data.turn, turnBox);
  }
  go.disabled = false;
  box.focus();
  refresh();
});

box.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
});

const drop = document.getElementById("drop");
const pick = document.getElementById("pick");
const have = document.getElementById("have");

function size(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  return (n / 1048576).toFixed(1) + " MB";
}

async function refresh() {
  const res = await fetch("/api/files?t=" + encodeURIComponent(TOKEN) +
    "&session=" + SESSION);
  if (!res.ok) return;
  const data = await res.json();
  have.textContent = "";
  if (!data.files.length) return;
  for (const file of data.files) {
    const a = document.createElement("a");
    a.href = "/api/download?t=" + encodeURIComponent(TOKEN) +
      "&session=" + SESSION + "&name=" + encodeURIComponent(file.name);
    a.textContent = file.name;
    a.title = "download";
    have.appendChild(a);
    const s = document.createElement("span");
    s.textContent = size(file.bytes) + "   ";
    have.appendChild(s);
  }
}

async function send(file) {
  const buffer = await file.arrayBuffer();
  let binary = "";
  const bytes = new Uint8Array(buffer);
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
  }
  const {ok, data} = await post("/api/upload", {
    session: SESSION, name: file.name, data: btoa(binary)});
  if (!ok) {
    log.appendChild(el("err", file.name + ": " + (data.error || "refused")));
  }
}

async function take(files) {
  for (const file of files) await send(file);
  await refresh();
}

drop.addEventListener("click", () => pick.click());
pick.addEventListener("change", () => { take(pick.files); pick.value = ""; });
["dragenter", "dragover"].forEach(name =>
  drop.addEventListener(name, e => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach(name =>
  drop.addEventListener(name, e => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", e => take(e.dataTransfer.files));

refresh();

const builds = document.getElementById("builds");

async function offerBuilds() {
  const res = await fetch("/api/handouts?t=" + encodeURIComponent(TOKEN));
  if (!res.ok) return;
  const data = await res.json();
  if (!data.builds.length) return;

  const intro = document.createElement("p");
  intro.className = "why";
  intro.textContent =
    "Everything above runs on the host machine. This page cannot run " +
    "anything on yours — no page can. If you want the commands to run " +
    "here, on your own files, download it and run it yourself:";
  builds.appendChild(intro);

  for (const build of data.builds) {
    const a = document.createElement("a");
    a.className = "build";
    a.href = "/api/build?t=" + encodeURIComponent(TOKEN) +
      "&name=" + encodeURIComponent(build.name);
    a.textContent = build.name + "  ·  " +
      (build.bytes / 1048576).toFixed(1) + " MB  ·  " + build.note;
    builds.appendChild(a);
  }

  const how = document.createElement("p");
  how.className = "why";
  how.textContent = "Then run it with the URL and token you were given, and " +
    "it will use this machine's model while working on yours.";
  builds.appendChild(how);
}

offerBuilds();
</script>
"""
