"""Lend your model access to another machine without lending your key.

The situation: this machine can reach a model. Another one on the same
network cannot -- no account, no key, maybe no route to the internet at all.
Ajna runs fine over there (the portable bundle needs nothing), but it has
nothing to talk to.

So this listens on this machine, takes the model requests, adds the real
credential, forwards them, and streams the answer back.

The part that matters is what does **not** travel. The other machine is given
a token that this proxy invented, and that token is worth nothing anywhere
else: it is not the API key, it cannot be spent, and revoking it is stopping
this process. Handing out the real key would work just as well and would be
irreversible -- a key that has been copied onto a colleague's laptop is a key
you no longer control.

Two refusals built in, both because a forwarder is an attractive thing to
find on a network:

  **It forwards to one place only.** The upstream is whatever this machine is
  already configured to use, fixed when the proxy starts. A relay that
  forwards wherever the request names is an open proxy, and an open proxy on
  someone's LAN is a gift to whoever finds it.

  **It carries no headers across.** The request that leaves here is built
  fresh: the path, the body, and this machine's own credential. Nothing a
  caller sets can reach the upstream.
"""

import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The paths a model endpoint actually answers on. Anything else is refused
# rather than passed along to find out.
ALLOWED_PATHS = (
    "/api/chat",             # ollama
    "/api/tags",             # ollama, model list
    "/api/show",
    "/v1/chat/completions",  # openai-shaped
    "/v1/models",
    "/v1/messages",          # anthropic
)

MAX_BODY = 8 * 1024 * 1024
UPSTREAM_TIMEOUT = 300


class Proxy:
    """One upstream, one token, and a count of what went through."""

    def __init__(self, base_url, key, kind="ollama", on_note=None):
        self.base = (base_url or "").rstrip("/")
        self.key = key or ""
        self.kind = kind
        self.token = secrets.token_urlsafe(18)
        self.on_note = on_note or (lambda *a: None)
        self.requests = 0
        self.refused = 0
        self.bytes_out = 0
        self.lock = threading.Lock()

    def authorised(self, header):
        """The token arrives where the API key normally would.

        That is deliberate: it means the other machine needs no special
        support, no extra flag, nothing. It passes `--key <token>` and every
        existing code path works, while the value it holds is useless
        anywhere but here.
        """
        import hmac

        if not header:
            return False
        given = header[7:].strip() if header.lower().startswith("bearer ") \
            else header.strip()
        return hmac.compare_digest(given, self.token)

    def headers_for(self):
        """The credential this machine holds, and nothing from the caller."""
        headers = {"Content-Type": "application/json", "User-Agent": "ajna/0.1"}
        if self.kind == "anthropic":
            if self.key:
                headers["x-api-key"] = self.key
            headers["anthropic-version"] = "2023-06-01"
        elif self.key:
            headers["Authorization"] = "Bearer " + self.key
        return headers

    def note(self, kind, detail):
        with self.lock:
            if kind in ("request", "first"):
                self.requests += 1
            elif kind == "refused":
                self.refused += 1
        self.on_note(kind, detail)


class Handler(BaseHTTPRequestHandler):
    proxy = None
    protocol_version = "HTTP/1.1"
    server_version = "ajna-proxy"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _refuse(self, code, message):
        self.proxy.note("refused", "%d %s %s" % (code, self.path, message))
        body = json.dumps({"error": message}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._forward(b"")

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._refuse(400, "bad Content-Length")
        if length > MAX_BODY:
            return self._refuse(413, "request too large")
        self._forward(self.rfile.read(length) if length else b"")

    def _forward(self, body):
        proxy = self.proxy
        if not proxy.authorised(self.headers.get("Authorization")):
            # Same reasoning as the served UI: 401 confirms there is
            # something here worth guessing at.
            return self._refuse(404, "not found")

        path = urllib.parse.urlparse(self.path).path
        if path not in ALLOWED_PATHS:
            return self._refuse(
                404, "this proxy answers model endpoints only, not %s" % path)

        model = ""
        if body:
            try:
                model = str(json.loads(body).get("model", ""))[:60]
            except ValueError:
                pass
        # The first one is announced separately. An operator watching a
        # silent proxy has no way to tell "nobody has connected yet" from
        # "it is broken", and those need completely different actions.
        first = proxy.requests == 0
        proxy.note("first" if first else "request",
                   "%s %s from %s" % (path, model, self.client_address[0]))

        request = urllib.request.Request(
            proxy.base + path,
            data=body if body else None,
            headers=proxy.headers_for(),
            method="POST" if body else "GET")

        try:
            from . import netinfo
            upstream = netinfo.open_url(request, timeout=UPSTREAM_TIMEOUT,
                                        url=proxy.base + path)
        except urllib.error.HTTPError as exc:
            # The upstream's own error is the useful answer; passing it
            # through unchanged is what lets the other machine debug its own
            # request instead of debugging this proxy.
            payload = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type",
                             exc.headers.get("Content-Type", "application/json")
                             if exc.headers else "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        except Exception as exc:                                # noqa: BLE001
            return self._refuse(502, "could not reach the model: %s" % exc)

        self.send_response(upstream.status)
        content_type = upstream.headers.get("Content-Type", "application/json")
        self.send_header("Content-Type", content_type)
        # The answer streams, so its length is not known in advance. Chunked
        # is the only honest framing; buffering it all first would make every
        # reply arrive at once, which for a model is the whole experience.
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        sent = 0
        try:
            while True:
                chunk = upstream.read(8192)
                if not chunk:
                    break
                self.wfile.write(b"%X\r\n" % len(chunk) + chunk + b"\r\n")
                self.wfile.flush()
                sent += len(chunk)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass          # the caller hung up; nothing to say about it
        finally:
            upstream.close()
            with proxy.lock:
                proxy.bytes_out += sent


def start(cfg, host="127.0.0.1", port=0, on_note=None):
    """Start forwarding. Returns (server, proxy, base url for the other machine)."""
    proxy = Proxy(cfg.base_url, cfg.get("api_key"),
                  kind=cfg.get("provider", "ollama"), on_note=on_note)
    handler = type("BoundHandler", (Handler,), {"proxy": proxy})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    if host in ("0.0.0.0", "::"):
        # Serving on every interface, so there is no single right address to
        # print. `netinfo` offers them all; guessing one is how a colleague
        # gets a link to a VMware adapter and no explanation.
        from . import netinfo
        shown = netinfo.routed_address() or "127.0.0.1"
    else:
        shown = host
    return server, proxy, "http://%s:%d" % (shown, server.server_port)
