"""An HTTP client for looking at what a server actually said.

`fetch` already exists and is a different job: it pulls a page and strips it
to readable text. This one is for the other half of the work -- what status
came back, which headers, how long it took, and what a POST does -- and it
shows the answer as it arrived rather than tidying it.

Two things here are deliberately unlike the tool it is named after.

**Credentials are dropped on a cross-host redirect.** Send an `Authorization`
header to `api.example.com`, get a 302 to `evil.example.net`, and the default
behaviour of most clients is to send the header again, to the new host. That
is how a token leaks. Redirects are followed manually here so that anything
sensitive is stripped the moment the host changes, and the caller is told it
happened.

**A body is never guessed at.** If a request carries data, the content type
is stated or it is not sent. Silently choosing `application/json` because the
string parsed as JSON is the kind of helpfulness that produces a bug report
about a server "randomly" rejecting requests.
"""

import json as jsonlib
import time
import urllib.error
import urllib.parse
import urllib.request
from . import capped

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

# Headers that authorise the request rather than describe it. These are what
# must not survive a hop to a different host.
SENSITIVE = {"authorization", "cookie", "proxy-authorization",
             "x-api-key", "api-key", "x-auth-token"}

MAX_BODY = 4 * 1024 * 1024
MAX_REDIRECTS = 5
DEFAULT_TIMEOUT = 30


class Response:
    __slots__ = ("status", "reason", "headers", "body", "url", "elapsed",
                 "redirects", "stripped")

    def __init__(self):
        self.status = 0
        self.reason = ""
        self.headers = []
        self.body = b""
        self.url = ""
        self.elapsed = 0.0
        self.redirects = []      # every hop taken
        self.stripped = []       # headers dropped, and where

    @property
    def text(self):
        charset = "utf-8"
        for name, value in self.headers:
            if name.lower() == "content-type" and "charset=" in value.lower():
                charset = value.lower().split("charset=")[-1].split(";")[0].strip()
                break
        try:
            return self.body.decode(charset or "utf-8", "replace")
        except LookupError:
            return self.body.decode("utf-8", "replace")

    def json(self):
        return jsonlib.loads(self.text)


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Hand redirects back to the caller instead of following them.

    urllib follows redirects itself and re-sends every header, including the
    ones that authorise the request. Taking them one at a time is the only
    way to decide what to carry across a change of host.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(url):
    from . import netinfo

    # A local URL must not be handed to a corporate proxy; a public one must.
    return netinfo.opener_for(url, NoRedirects)


def request(url, method="GET", headers=None, body=None,
            timeout=DEFAULT_TIMEOUT, follow=True, max_redirects=MAX_REDIRECTS):
    """Perform one HTTP request, following redirects by hand.

    Returns a Response. HTTP error statuses are returned, not raised: a 404
    is an answer, and a client that raises on it makes the caller work to
    find out what the server said.
    """
    method = (method or "GET").upper()
    headers = dict(headers or {})
    started = time.time()

    response = Response()
    current = url
    seen = set()

    for hop in range(max_redirects + 1):
        parsed = urllib.parse.urlparse(current)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("only http and https URLs are supported")
        if not parsed.netloc:
            raise ValueError("malformed URL: %s" % current)
        if current in seen:
            raise ValueError("redirect loop at %s" % current)
        seen.add(current)

        req = urllib.request.Request(current, data=body, method=method)
        for name, value in headers.items():
            req.add_header(name, value)
        if "user-agent" not in {k.lower() for k in headers}:
            req.add_header("User-Agent", "ajna/0.1")

        try:
            with _opener(current).open(req, timeout=timeout) as raw:
                response.status = raw.status
                response.reason = raw.reason or ""
                response.headers = list(raw.headers.items())
                response.body = capped.read(raw, MAX_BODY)[:MAX_BODY]
                response.url = current
                break
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers else None
            if follow and exc.code in (301, 302, 303, 307, 308) and location:
                target = urllib.parse.urljoin(current, location)
                headers, dropped = _carry(headers, current, target)
                if dropped:
                    response.stripped.append(
                        (urllib.parse.urlparse(target).netloc, sorted(dropped)))
                response.redirects.append((exc.code, current, target))
                # 303, and 301/302 in practice, turn the follow-up into a GET.
                if exc.code == 303 or (exc.code in (301, 302)
                                       and method not in SAFE_METHODS):
                    method = "GET"
                    body = None
                current = target
                continue
            response.status = exc.code
            response.reason = exc.reason or ""
            response.headers = list(exc.headers.items()) if exc.headers else []
            response.body = capped.read(exc, MAX_BODY)[:MAX_BODY] if hasattr(exc, "read") else b""
            response.url = current
            break
    else:
        raise ValueError("more than %d redirects" % max_redirects)

    response.elapsed = time.time() - started
    return response


def _carry(headers, source, target):
    """Which headers survive a redirect. Returns (headers, dropped names)."""
    if urllib.parse.urlparse(source).netloc == \
            urllib.parse.urlparse(target).netloc:
        return headers, set()
    kept = {}
    dropped = set()
    for name, value in headers.items():
        if name.lower() in SENSITIVE:
            dropped.add(name)
        else:
            kept[name] = value
    return kept, dropped


def parse_headers(items):
    """["Accept: application/json", ...] -> a dict, or an error string."""
    headers = {}
    for item in items or ():
        if ":" not in item:
            return None, ("%r is not a header; they look like "
                          "'Name: value'" % item)
        name, value = item.split(":", 1)
        name = name.strip()
        if not name:
            return None, "a header with no name: %r" % item
        headers[name] = value.strip()
    return headers, None


def build_body(data=None, json_data=None, form=None, headers=None):
    """Turn whatever the caller gave into bytes plus a content type.

    Nothing is inferred. A string passed as `data` is sent as given, with
    whatever type the caller named -- guessing `application/json` because it
    happens to parse is how a request starts failing for reasons nobody can
    see in the code they wrote.
    """
    headers = dict(headers or {})
    have_type = any(k.lower() == "content-type" for k in headers)

    if json_data is not None:
        payload = json_data
        if isinstance(payload, str):
            try:
                payload = jsonlib.loads(payload)
            except ValueError as exc:
                return None, headers, "the json argument is not JSON: %s" % exc
        if not have_type:
            headers["Content-Type"] = "application/json"
        return jsonlib.dumps(payload).encode("utf-8"), headers, None

    if form is not None:
        if isinstance(form, str):
            pairs = urllib.parse.parse_qsl(form, keep_blank_values=True)
        else:
            pairs = list(form.items())
        if not have_type:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        return urllib.parse.urlencode(pairs).encode("utf-8"), headers, None

    if data is not None:
        return (data.encode("utf-8") if isinstance(data, str) else data,
                headers, None)

    return None, headers, None


# --- rendering --------------------------------------------------------------

# Headers worth putting first: the ones that decide how to read the body, and
# the ones that explain a status nobody expected.
FIRST = ("content-type", "content-length", "location", "retry-after",
         "www-authenticate", "set-cookie", "cache-control")


def status_tone(status):
    if 200 <= status < 300:
        return "bgreen"
    if 300 <= status < 400:
        return "bcyan"
    if 400 <= status < 500:
        return "byellow"
    return "bred"


def render(response, show_headers=True, limit=4000, colour=True):
    """The response as a person would want to read it.

    Anything that was dropped on a redirect is reported before the body,
    because a request that quietly lost its credentials and came back 401 is
    otherwise a mystery: the header is right there in the command that was
    typed.
    """
    from . import ui

    def paint(text, kind):
        return ui.c(text, kind) if colour else text

    lines = [""]
    lines.append("  %s %s  %s" % (
        paint(str(response.status), status_tone(response.status)),
        paint(response.reason, "grey"),
        paint("%.0f ms" % (response.elapsed * 1000), "grey")))

    for code, source, target in response.redirects:
        lines.append("  %s %s -> %s" % (paint(str(code), "bcyan"),
                                        paint(source, "grey"), target))
    for host, dropped in response.stripped:
        lines.append("  " + paint(
            "dropped %s on the hop to %s -- a credential does not follow a "
            "redirect to another host" % (", ".join(dropped), host), "byellow"))

    if show_headers and response.headers:
        lines.append("")
        known = {name.lower(): (name, value) for name, value in response.headers}
        shown = []
        for key in FIRST:
            if key in known:
                shown.append(known.pop(key))
        shown += sorted(known.values())
        for name, value in shown:
            lines.append("    %s %s" % (paint((name + ":").ljust(20), "bcyan"),
                                        value[:100]))

    text = response.text
    if text:
        lines.append("")
        ctype = ""
        for name, value in response.headers:
            if name.lower() == "content-type":
                ctype = value.lower()
                break
        if "json" in ctype:
            try:
                text = jsonlib.dumps(response.json(), indent=2)
            except ValueError:
                pass          # served as JSON, is not JSON; show what came
        if len(text) > limit:
            text = text[:limit] + "\n  ... (%d more bytes)" % (
                len(response.body) - limit)
        for line in text.splitlines():
            lines.append("  " + line)

    lines.append("")
    return lines
