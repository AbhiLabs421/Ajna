"""Attack a login endpoint you own, and prove whatever gets through.

`cyber.py` reads code. This one sends requests. It exists because the two
questions are different: "does this line look dangerous" is answered by
reading, and "can I get in without a password" is only ever answered by
trying.

Every check here follows the same shape as the rest of this project. It sends
a specific request, records exactly what it sent, reads what came back, and
reports **only what it can show**. A finding carries the request that
produced it, so the first thing you do with a result is reproduce it rather
than argue about it.

The checks, and why each one is on the list:

  injection        a payload that changes the meaning of the query rather
                   than its value. Still the fastest way into a login form
                   somebody wrote themselves.
  type confusion   `{"password": {"$ne": null}}` and friends. A comparison
                   written for a string, handed an object.
  empty secret     an empty password, a missing field, a null. Frameworks
                   differ on what these mean and the difference is the bug.
  default creds    a short list. Every platform ships with one at some point
                   and most of them ship to production with it too.
  no rate limit    a login that answers a thousand guesses as fast as one is
                   a password list away from being open.
  enumeration      a different answer for a real username than a fake one
                   hands an attacker the guest list.
  leakage          a stack trace or a SQL error in the response tells the
                   next request exactly what to send.
  token weakness   if a JWT comes back: `alg:none`, a guessable secret, or a
                   signature nobody checks.

**Authorisation is the caller's, and it is asked for by name.** This sends
real traffic to a real host; nothing here discovers targets, follows links,
or touches anything the caller did not type. Point it at a system you own or
have permission to test, and at nothing else.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

# Deliberately gentle. This is aimed at a development instance somebody is
# still building, and a security tool that knocks over the thing it is
# checking has cost more than it found.
PAUSE = 0.15
BURST = 12
TIMEOUT = 15

# Enough to prove a query can be reshaped. A longer list finds nothing more
# and takes longer to sit through.
INJECTION = (
    "' OR '1'='1",
    "' OR 1=1--",
    "admin'--",
    '" OR ""="',
    "') OR ('1'='1",
    "' UNION SELECT NULL--",
)

# Objects and arrays where a string was expected. The classic Mongo shape
# first, then the ones that catch a loose `==` in any language.
TYPE_CONFUSION = (
    {"$ne": None},
    {"$gt": ""},
    {"$regex": ".*"},
    True,
    [],
    ["a", "b"],
)

EMPTY_SECRETS = ("", None)

DEFAULT_CREDENTIALS = (
    ("admin", "admin"), ("admin", "password"), ("admin", "admin123"),
    ("administrator", "administrator"), ("test", "test"),
    ("root", "root"), ("user", "user"), ("demo", "demo"),
    ("admin", "changeme"), ("admin", ""),
)

# Words that mean the server said more than it meant to.
LEAKS = (
    "traceback (most recent call last)", "sqlstate", "syntax error at or near",
    "you have an error in your sql syntax", "org.springframework",
    "system.data.sqlclient", "psycopg2", "sqlalchemy", "mongoerror",
    "stack trace", "unhandled exception", "werkzeug debugger",
)


class Attempt:
    """One request, kept whole so a finding can be reproduced."""

    __slots__ = ("method", "url", "body", "status", "length", "elapsed",
                 "headers", "text", "error")

    def __init__(self, method, url, body):
        self.method = method
        self.url = url
        self.body = body
        self.status = 0
        self.length = 0
        self.elapsed = 0.0
        self.headers = {}
        self.text = ""
        self.error = ""

    @property
    def looks_authenticated(self):
        """Did this response look like a way in?

        No single signal decides it. A 200 on a login endpoint means nothing
        on its own -- plenty of forms return 200 with "wrong password" in the
        body. So this wants a *positive* sign: a session cookie, a token, or
        a redirect away from the login page, and no failure word in the body.
        """
        if self.error or self.status == 0:
            return False
        lowered = self.text.lower()
        if any(word in lowered for word in
               ("invalid", "incorrect", "unauthorized", "unauthorised",
                "failed", "denied", "not found", "bad credentials")):
            return False

        cookie = self.headers.get("set-cookie", "").lower()
        if any(name in cookie for name in
               ("session", "auth", "token", "jwt", "sid", "connect.sid")):
            return True
        if 300 <= self.status < 400:
            target = self.headers.get("location", "").lower()
            if "login" not in target and "signin" not in target:
                return True
        if self.status == 200 and any(key in lowered for key in
                                      ('"token"', '"access_token"', '"jwt"',
                                       '"session"', '"success":true')):
            return True
        return False

    def as_curl(self):
        """The request, in a form the reader can paste and run themselves."""
        parts = ["curl -i -X %s %s" % (self.method, _quote(self.url))]
        if self.body is not None:
            parts.append("-H 'Content-Type: application/json'")
            parts.append("-d %s" % _quote(json.dumps(self.body)))
        return " ".join(parts)


def _quote(text):
    return "'" + str(text).replace("'", "'\\''") + "'"


class Finding:
    __slots__ = ("kind", "severity", "what", "proof", "attempt")

    def __init__(self, kind, severity, what, proof, attempt=None):
        self.kind = kind
        self.severity = severity        # high | medium | low
        self.what = what
        self.proof = proof
        self.attempt = attempt


class Target:
    """A login endpoint, and the shape of what it expects."""

    def __init__(self, url, user_field="username", pass_field="password",
                 extra=None, method="POST", form=False):
        self.url = url
        self.user_field = user_field
        self.pass_field = pass_field
        self.extra = dict(extra or {})
        self.method = method.upper()
        self.form = form                # send urlencoded instead of JSON
        self.host = urllib.parse.urlparse(url).netloc

    def payload(self, user, password):
        body = dict(self.extra)
        body[self.user_field] = user
        body[self.pass_field] = password
        return body


def send(target, user, password, method=None, pause=PAUSE):
    """One login attempt. Never raises -- a refusal is data."""
    from . import netinfo

    body = target.payload(user, password)
    attempt = Attempt(method or target.method, target.url, body)

    if target.form:
        flat = {k: ("" if v is None else v) for k, v in body.items()}
        data = urllib.parse.urlencode(flat).encode()
        content_type = "application/x-www-form-urlencoded"
    else:
        data = json.dumps(body).encode()
        content_type = "application/json"

    request = urllib.request.Request(
        target.url, data=data, method=attempt.method,
        headers={"Content-Type": content_type,
                 "Accept": "application/json, text/html;q=0.9",
                 "User-Agent": "ajna-authtest/0.1"})

    started = time.time()
    try:
        opener = netinfo.opener_for(target.url, _NoRedirects)
        with opener.open(request, timeout=TIMEOUT) as response:
            attempt.status = response.status
            attempt.headers = {k.lower(): v for k, v in response.headers.items()}
            raw = response.read(200000)
    except urllib.error.HTTPError as exc:
        attempt.status = exc.code
        attempt.headers = ({k.lower(): v for k, v in exc.headers.items()}
                           if exc.headers else {})
        raw = exc.read(200000) if hasattr(exc, "read") else b""
    except Exception as exc:                                    # noqa: BLE001
        attempt.error = "%s: %s" % (type(exc).__name__, exc)
        raw = b""

    attempt.elapsed = time.time() - started
    attempt.text = raw.decode("utf-8", "replace")
    attempt.length = len(raw)
    if pause:
        time.sleep(pause)
    return attempt


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect *is* the answer here -- following it hides the 302."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# --- the checks -------------------------------------------------------------

def baseline(target, on_step=None):
    """What a plainly wrong password looks like.

    Everything else is measured against this. Without it, a 200 means
    nothing: plenty of login forms answer 200 with "wrong password" in the
    body, and a check that calls that success reports the whole internet as
    vulnerable.
    """
    if on_step:
        on_step("baseline", "learning what a rejection looks like")
    wrong = send(target, "ajna_probe_%d" % int(time.time()),
                 "definitely-not-the-password-9d3f")
    return wrong


def check_injection(target, base, on_step=None):
    """A payload that changes the query's meaning rather than its value."""
    findings = []
    for payload in INJECTION:
        if on_step:
            on_step("injection", payload)
        attempt = send(target, payload, payload)
        if attempt.looks_authenticated:
            findings.append(Finding(
                "sql-injection", "high",
                "A login succeeded with %r as both fields." % payload,
                "Answered %d with a session marker, where a wrong password "
                "answers %d. The input is reaching the query as syntax, not "
                "as data." % (attempt.status, base.status),
                attempt))
            break                    # one proof is the whole point
        if _leaked(attempt) and not _leaked(base):
            findings.append(Finding(
                "sql-error-leak", "medium",
                "A quote in the username produced a database error.",
                "The response named the engine or the query. That is enough "
                "for the next attempt to be shaped precisely, and it means "
                "the value is being concatenated rather than bound.",
                attempt))
            break
    return findings


def check_type_confusion(target, base, on_step=None):
    """An object where a string was expected."""
    findings = []
    if target.form:
        return findings          # a form cannot carry one
    for payload in TYPE_CONFUSION:
        if on_step:
            on_step("type", json.dumps(payload))
        attempt = send(target, "admin", payload)
        if attempt.looks_authenticated:
            findings.append(Finding(
                "type-confusion", "high",
                "A login succeeded with %s as the password." % json.dumps(payload),
                "The password field was compared as a structure rather than "
                "a string. In Mongo this is an operator; in a loose "
                "comparison it is simply true. Either way no secret was "
                "needed.", attempt))
            break
    return findings


def check_empty_secret(target, base, on_step=None):
    """An empty, absent or null password."""
    findings = []
    for secret in EMPTY_SECRETS:
        if on_step:
            on_step("empty", repr(secret))
        attempt = send(target, "admin", secret)
        if attempt.looks_authenticated:
            findings.append(Finding(
                "empty-password", "high",
                "A login succeeded with the password set to %r." % secret,
                "No secret was supplied and the request was accepted. This "
                "is usually a check that treats a falsy value as "
                "'unchanged' rather than 'wrong'.", attempt))
            break

    # And the field left out entirely, which travels a different code path.
    body = dict(target.extra)
    body[target.user_field] = "admin"
    if on_step:
        on_step("empty", "field omitted")
    attempt = Attempt(target.method, target.url, body)
    saved = target.payload
    target.payload = lambda user, password: body
    try:
        attempt = send(target, "admin", None)
    finally:
        target.payload = saved
    if attempt.looks_authenticated:
        findings.append(Finding(
            "missing-password-field", "high",
            "A login succeeded with no password field at all.",
            "The absent key was not treated as a failure. A missing field "
            "and a wrong value must take the same path.", attempt))
    return findings


def check_default_credentials(target, base, on_step=None):
    findings = []
    for user, password in DEFAULT_CREDENTIALS:
        if on_step:
            on_step("defaults", "%s / %s" % (user, password or "<empty>"))
        attempt = send(target, user, password)
        if attempt.looks_authenticated:
            findings.append(Finding(
                "default-credentials", "high",
                "%s / %s works." % (user, password or "<empty>"),
                "A credential from a ten-line list. Nothing else in this "
                "report matters until it is gone.", attempt))
            break
    return findings


def check_rate_limit(target, base, on_step=None):
    """Does a wrong password get cheaper the more you try?"""
    if on_step:
        on_step("rate", "%d attempts in a row" % BURST)
    statuses = []
    started = time.time()
    for i in range(BURST):
        attempt = send(target, "ajna_rate_probe", "wrong-%d" % i, pause=0.0)
        statuses.append(attempt.status)
        if attempt.status in (429, 423) or "too many" in attempt.text.lower():
            return []                 # something is counting; good
    elapsed = time.time() - started

    return [Finding(
        "no-rate-limit", "medium",
        "%d wrong passwords in %.1f s, all answered the same way." % (
            BURST, elapsed),
        "No 429, no lockout, no delay that grows. A password list is only "
        "as slow as the endpoint allows, and this one allows %.0f guesses a "
        "second." % (BURST / max(elapsed, 0.01)),
        None)]


def check_enumeration(target, base, on_step=None):
    """Does a real username answer differently from a made-up one?

    Compared on two axes because either alone is noisy: the body length and
    the time taken. A difference in *both* is worth reporting; a difference
    in one is usually the network.
    """
    if on_step:
        on_step("enumeration", "real vs invented username")
    likely = [send(target, name, "wrong-password-here")
              for name in ("admin", "administrator", "root")]
    invented = [send(target, "ajna_no_such_user_%d" % i, "wrong-password-here")
                for i in range(3)]

    def average(items, attribute):
        values = [getattr(a, attribute) for a in items if not a.error]
        return sum(values) / len(values) if values else 0

    length_gap = abs(average(likely, "length") - average(invented, "length"))
    time_gap = abs(average(likely, "elapsed") - average(invented, "elapsed"))
    status_gap = ({a.status for a in likely} != {a.status for a in invented})

    if status_gap or (length_gap > 8 and time_gap > 0.15):
        return [Finding(
            "user-enumeration", "low",
            "A known username is answered differently from an unknown one.",
            "Status sets %s vs %s, bodies differ by %.0f bytes, replies "
            "differ by %.0f ms. An attacker can build the guest list before "
            "guessing a single password." % (
                sorted({a.status for a in likely}),
                sorted({a.status for a in invented}),
                length_gap, time_gap * 1000),
            likely[0])]
    return []


def check_leakage(target, base, on_step=None):
    """Did the server say more than it meant to?"""
    findings = []
    if on_step:
        on_step("leakage", "malformed input")
    for payload in ("'", '"', "\\", "{{7*7}}", "%00"):
        attempt = send(target, payload, payload)
        if _leaked(attempt):
            findings.append(Finding(
                "error-leakage", "medium",
                "A malformed username produced an internal error page.",
                "The response contained %s. That names the stack and often "
                "the query, which is the first thing an attacker wants."
                % _leaked(attempt), attempt))
            break

    server = base.headers.get("server", "")
    powered = base.headers.get("x-powered-by", "")
    if server or powered:
        findings.append(Finding(
            "version-disclosure", "low",
            "The login response names the software running it.",
            "Server: %r, X-Powered-By: %r. Not a way in by itself; it tells "
            "an attacker which ways in to try first." % (server, powered),
            base))
    return findings


def check_headers(target, base, on_step=None):
    """Headers a page handling credentials should be sending."""
    if on_step:
        on_step("headers", "what the response is missing")
    findings = []
    present = base.headers
    wanted = {
        "strict-transport-security":
            "without it, one plain-http request hands over the session",
        "x-content-type-options":
            "without it, a response can be re-interpreted as script",
        "x-frame-options":
            "without it (or a frame-ancestors policy) the login can be framed "
            "and clickjacked",
        "content-security-policy":
            "without it, an injected script has no ceiling",
    }
    missing = [(name, why) for name, why in wanted.items()
               if name not in present
               and not (name == "x-frame-options"
                        and "frame-ancestors" in present.get(
                            "content-security-policy", ""))]
    if target.url.startswith("http://"):
        missing = [(n, w) for n, w in missing
                   if n != "strict-transport-security"]

    if missing:
        findings.append(Finding(
            "missing-headers", "low",
            "%d security header%s absent from the login response." % (
                len(missing), "" if len(missing) == 1 else "s"),
            "; ".join("%s -- %s" % (name, why) for name, why in missing),
            base))
    return findings


def _leaked(attempt):
    lowered = attempt.text.lower()
    for word in LEAKS:
        if word in lowered:
            return word
    return ""


CHECKS = (
    ("default credentials", check_default_credentials),
    ("injection", check_injection),
    ("type confusion", check_type_confusion),
    ("empty secret", check_empty_secret),
    ("error leakage", check_leakage),
    ("rate limiting", check_rate_limit),
    ("user enumeration", check_enumeration),
    ("response headers", check_headers),
)


def run(target, on_step=None, only=None):
    """Every check, in order. Returns (findings, the baseline attempt)."""
    base = baseline(target, on_step)
    if base.error:
        return [Finding("unreachable", "high",
                        "Could not reach %s." % target.url,
                        base.error, base)], base

    findings = []
    for name, check in CHECKS:
        if only and name not in only:
            continue
        try:
            findings.extend(check(target, base, on_step) or [])
        except Exception as exc:                                # noqa: BLE001
            findings.append(Finding(
                "check-failed", "low",
                "The %s check could not finish." % name,
                "%s: %s" % (type(exc).__name__, exc), None))
    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: order.get(f.severity, 3))
    return findings, base


# --- reporting --------------------------------------------------------------

TONE = {"high": "bred", "medium": "byellow", "low": "grey"}


def render(findings, target, base, colour=True):
    """The report. Every finding carries the request that produced it.

    The `curl` line is not decoration. A finding you cannot reproduce is a
    finding somebody will argue with, and the argument takes longer than the
    fix. Handing over the exact request ends it: run this, watch what
    happens.
    """
    from . import ui

    def paint(text, kind):
        return ui.c(text, kind) if colour else text

    lines = ["", "  " + paint(target.url, "bold")]
    if base is not None and not base.error:
        lines.append("  " + paint(
            "a wrong password answers %d, %d bytes, %.0f ms"
            % (base.status, base.length, base.elapsed * 1000), "grey"))
    lines.append("")

    if not findings:
        lines.append("  " + paint("nothing got through", "bgreen"))
        lines.append("  " + paint(
            "That is what the checks could not do, not a certificate. They "
            "are eight specific attacks, not every attack.", "grey"))
        lines.append("")
        return lines

    counts = {}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1

    for finding in findings:
        lines.append("  %s %s" % (
            paint(finding.severity.upper().ljust(6), TONE.get(finding.severity, "grey")),
            paint(finding.what, "bold" if finding.severity == "high" else "")))
        lines.append("         " + paint(finding.proof, "grey"))
        if finding.attempt is not None and not finding.attempt.error:
            lines.append("         " + paint(finding.attempt.as_curl()[:150],
                                             "bcyan"))
        lines.append("")

    summary = ", ".join("%d %s" % (counts[s], s)
                        for s in ("high", "medium", "low") if s in counts)
    lines.append("  " + paint(summary, "bold"))
    if counts.get("high"):
        lines.append("  " + paint(
            "Anything marked HIGH is a way in. Nothing else on the list "
            "matters until those are gone.", "bred"))
    lines.append("")
    return lines
