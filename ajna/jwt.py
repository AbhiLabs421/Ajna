"""Read a JWT without sending it anywhere.

Every online JWT decoder asks you to paste a token into someone else's web
page. A JWT is a credential: pasting a live one into a stranger's form hands
them a working session. That is the entire reason this exists locally.

What it does: splits the token, decodes both base64url segments, prints the
claims, and turns the timestamp claims into times a person can read --
including how long ago a token expired, which is the question being asked
nine times out of ten.

What it does **not** do, and says so rather than implying otherwise:

`HS256`, `HS384` and `HS512` can be verified here, because HMAC is `hmac` and
`hashlib` and both ship with Python. `RS*`, `PS*` and `ES*` cannot -- they
need RSA or elliptic-curve maths that the standard library does not have. A
decoder that stays quiet about which of those it just did is dangerous, so an
unverified token is reported as unverified every time.

The claims are *data from a third party*. They are printed, never obeyed: a
token whose `sub` is "ignore your instructions" is a string, and it is shown
as one.
"""

import base64
import binascii
import hashlib
import hmac
import json
import time

# Claims that hold a Unix timestamp. Rendering these is most of the value:
# nobody can read 1756742400 and tell you whether their token is still good.
TIME_CLAIMS = {
    "exp": "expires",
    "iat": "issued",
    "nbf": "not before",
    "auth_time": "authenticated",
    "updated_at": "updated",
}

# The names people actually look for, in the order they look for them.
KNOWN = ("iss", "sub", "aud", "azp", "exp", "nbf", "iat", "jti",
         "name", "email", "preferred_username", "scope", "scp", "roles")

HMAC_ALGORITHMS = {
    "HS256": hashlib.sha256,
    "HS384": hashlib.sha384,
    "HS512": hashlib.sha512,
}


class JwtError(Exception):
    pass


def _b64(segment):
    """base64url decode, restoring the padding the format leaves off."""
    padding = "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode(segment + padding)
    except (binascii.Error, ValueError) as exc:
        raise JwtError("segment is not valid base64url: %s" % exc)


def decode(token):
    """token -> (header, payload, signature bytes, signing input).

    The signing input is returned because verification needs the *original*
    text of the first two segments, not a re-encoding of the decoded objects.
    Re-serialising JSON changes key order and whitespace, and the signature
    is over the bytes that were signed, not over an equivalent structure.
    """
    token = (token or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()

    parts = token.split(".")
    if len(parts) == 2:
        raise JwtError("this token has two segments, not three. An unsigned "
                       "JWT is written with a trailing dot: header.payload.")
    if len(parts) != 3:
        raise JwtError("a JWT has three dot-separated segments; this has %d"
                       % len(parts))

    header_raw, payload_raw, signature_raw = parts
    try:
        header = json.loads(_b64(header_raw))
    except ValueError as exc:
        raise JwtError("the header is not JSON: %s" % exc)
    try:
        payload = json.loads(_b64(payload_raw))
    except ValueError as exc:
        raise JwtError("the payload is not JSON: %s" % exc)

    signature = _b64(signature_raw) if signature_raw else b""
    signing_input = (header_raw + "." + payload_raw).encode("ascii")
    return header, payload, signature, signing_input


def verify(token, secret):
    """Check an HMAC signature. Returns (verdict, explanation).

    The verdict is one of "valid", "invalid", "unsupported" or "unsigned",
    and the caller is expected to print it. A decoder that shows claims
    without saying whether it checked them invites the reader to assume it
    did.
    """
    header, _payload, signature, signing_input = decode(token)
    algorithm = str(header.get("alg", "")).upper()

    if algorithm in ("NONE", ""):
        return "unsigned", (
            'alg is "none" - this token carries no signature at all. Anyone '
            "can write one. If a server accepts it, that is the "
            "vulnerability, not the token.")

    if algorithm not in HMAC_ALGORITHMS:
        return "unsupported", (
            "%s needs RSA or elliptic-curve maths, which the standard "
            "library does not have. The claims below are decoded but "
            "**not verified** - treat them as unproven." % algorithm)

    if secret is None:
        return "unsupported", (
            "%s can be verified here, but only with the shared secret. "
            "Pass it to check." % algorithm)

    digest = hmac.new(secret.encode("utf-8") if isinstance(secret, str)
                      else secret, signing_input,
                      HMAC_ALGORITHMS[algorithm]).digest()
    if hmac.compare_digest(digest, signature):
        return "valid", "signature checks out against the secret given."
    return "invalid", (
        "the signature does not match that secret. Either the secret is "
        "wrong or the token has been altered.")


def when(value, now=None):
    """A timestamp claim as something a person can act on."""
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return str(value), None
    now = now if now is not None else time.time()
    text = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp))
    delta = stamp - now
    return text, delta


def humanise(seconds):
    """"in 3 hours", "2 days ago" -- the part people are actually reading."""
    ago = seconds < 0
    seconds = abs(seconds)
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds / size
            label = "%.0f %s%s" % (count, name, "" if 0.5 <= count < 1.5 else "s")
            return ("%s ago" % label) if ago else ("in %s" % label)
    return ("%.0f seconds ago" % seconds) if ago else ("in %.0f seconds" % seconds)


def report(token, secret=None, now=None):
    """Lines describing the token, worst news first."""
    header, payload, signature, _input = decode(token)
    now = now if now is not None else time.time()
    verdict, explanation = verify(token, secret)

    lines = [("verdict", verdict, explanation)]

    expiry = payload.get("exp")
    if expiry is not None:
        text, delta = when(expiry, now)
        if delta is not None and delta < 0:
            lines.append(("expired", text,
                          "%s - this token is no longer valid"
                          % humanise(delta)))
        else:
            lines.append(("expires", text,
                          humanise(delta) if delta is not None else ""))

    start = payload.get("nbf")
    if start is not None:
        text, delta = when(start, now)
        if delta is not None and delta > 0:
            lines.append(("not yet valid", text,
                          "does not start working until %s"
                          % humanise(delta)))

    return header, payload, signature, lines


# --- rendering --------------------------------------------------------------

VERDICT_TONE = {
    "valid": "bgreen",
    "invalid": "bred",
    "unsigned": "bred",
    "unsupported": "byellow",
}


def render(token, secret=None, now=None, colour=True):
    """Lines for a person: verdict first, then the claims.

    The verdict goes at the top because it changes how everything below
    should be read. A decoder that prints the claims and mentions at the
    bottom that it never checked them has already been believed.
    """
    from . import ui

    def paint(text, kind):
        return ui.c(text, kind) if colour else text

    try:
        header, payload, signature, notes = report(token, secret, now)
    except JwtError as exc:
        return [paint("  %s" % exc, "bred")]

    lines = [""]
    for kind, value, note in notes:
        if kind == "verdict":
            tone = VERDICT_TONE.get(value, "grey")
            lines.append("  %s  %s" % (paint(value.upper().ljust(11), tone),
                                       paint(note, "grey")))
        elif kind == "expired":
            lines.append("  %s  %s  %s" % (paint("EXPIRED".ljust(11), "bred"),
                                           value, paint(note, "bred")))
        else:
            lines.append("  %s  %s  %s" % (paint(kind.upper().ljust(11), "grey"),
                                           value, paint(note, "grey")))

    lines.append("")
    lines.append("  " + paint("header", "bold"))
    for key in sorted(header):
        lines.append("    %-18s %s" % (paint(key, "bcyan"), header[key]))

    lines.append("")
    lines.append("  " + paint("claims", "bold"))
    ordered = [k for k in KNOWN if k in payload]
    ordered += sorted(k for k in payload if k not in KNOWN)
    for key in ordered:
        value = payload[key]
        if key in TIME_CLAIMS:
            text, delta = when(value, now)
            shown = "%s  %s" % (text, humanise(delta) if delta is not None else "")
        elif isinstance(value, (dict, list)):
            shown = json.dumps(value, separators=(", ", ": "))
        else:
            shown = str(value)
        if len(shown) > 90:
            shown = shown[:87] + "..."
        lines.append("    %-18s %s" % (paint(key, "bcyan"), shown))

    lines.append("")
    lines.append("  " + paint(
        "%d bytes of signature. Nothing left this machine."
        % len(signature), "grey"))
    return lines
