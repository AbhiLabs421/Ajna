"""HTTP as a tool: any method, and the answer as it arrived.

`fetch` is the other one, and they do not overlap. `fetch` pulls a page and
strips it to readable prose, which is what you want when the question is
"what does this documentation say". This is what you want when the question
is "what does this API actually return", and the status line and the headers
are half the answer.

Permission is asked twice over, differently:

  the host, always, because a request tells someone that this machine is
  interested in them;

  the method, separately, when it is not a read. A GET can be retried; a
  POST may have created something, and no amount of care afterwards undoes
  it. So the confirmation for a write names the method and the host in the
  prompt, rather than looking like every other network call.
"""

import json as jsonlib
import urllib.parse

from . import Result, register
from .. import ui


@register(
    "curl",
    """
    Make one HTTP request and return the status, headers and body as they
    came back. Use this for APIs: checking an endpoint, reading a JSON
    response, seeing why a call returns 401.

    Use `fetch` instead for reading a web page as prose.

    Body: pass exactly one of `json`, `form` or `data`. The content type is
    never guessed -- name it in `headers` if you need a specific one.

    A credential in `headers` is dropped if a redirect crosses to a
    different host, and the result says so when that happens.
    """,
    {
        "url": {"type": "string", "description": "Full http or https URL."},
        "method": {"type": "string",
                   "description": "GET, POST, PUT, PATCH, DELETE, HEAD. Default GET."},
        "headers": {"type": "object",
                    "description": 'Request headers, e.g. {"Accept": "application/json"}.'},
        "json": {"type": "object",
                 "description": "Body to send as JSON."},
        "form": {"type": "object",
                 "description": "Body to send as a URL-encoded form."},
        "data": {"type": "string",
                 "description": "Body to send exactly as given."},
        "timeout": {"type": "integer",
                    "description": "Seconds to wait (default 30, max 300)."},
        "include_headers": {"type": "boolean",
                            "description": "Include response headers in the result."},
    },
    required=["url"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "curl %s %s" % (
        (a.get("method") or "GET").upper(), (a.get("url") or "?")[:60]),
)
def curl(ctx, url, method="GET", headers=None, json=None, form=None,
         data=None, timeout=30, include_headers=False):
    from .. import curl as client

    method = (method or "GET").upper()
    parsed = urllib.parse.urlparse(url or "")
    if parsed.scheme not in ("http", "https"):
        return Result.fail("only http and https URLs are supported")
    if not parsed.netloc:
        return Result.fail("malformed URL: %s" % url)

    given = [name for name, value in
             (("json", json), ("form", form), ("data", data))
             if value is not None]
    if len(given) > 1:
        return Result.fail(
            "pass one body, not %s. They mean different content types and "
            "only one can be sent." % " and ".join(given))

    try:
        timeout = max(1, min(int(timeout or 30), 300))
    except (TypeError, ValueError):
        return Result.fail("timeout wants a number of seconds")

    body, headers, problem = client.build_body(
        data=data, json_data=json, form=form, headers=headers or {})
    if problem:
        return Result.fail(problem)

    if method in client.SAFE_METHODS:
        prompt = ui.c("  %s %s" % (method, url), "byellow")
    else:
        # Named separately because it is a different decision. This may
        # change something on a machine that is not this one, and it cannot
        # be taken back once it has been sent.
        prompt = ui.c("  %s %s%s" % (
            method, url,
            "  (%d bytes of body)" % len(body) if body else ""), "byellow")
    if not ctx.permit("fetch", parsed.netloc, prompt):
        return Result.fail("user declined the %s to %s"
                           % (method, parsed.netloc))

    try:
        response = client.request(url, method, headers, body, timeout=timeout)
    except ValueError as exc:
        return Result.fail(str(exc))
    except Exception as exc:                                    # noqa: BLE001
        return Result.fail("could not reach %s: %s" % (parsed.netloc, exc))

    return Result(_describe(response, include_headers),
                  display=ui.c("  %d %s  %.0f ms" % (
                      response.status, response.reason,
                      response.elapsed * 1000),
                      "grey" if 200 <= response.status < 400 else "byellow"),
                  meta={"status": response.status,
                        "elapsed": response.elapsed})


def _describe(response, include_headers):
    """What the model reads. Facts first, and every caveat stated."""
    parts = ["HTTP %d %s in %.0f ms" % (response.status, response.reason,
                                        response.elapsed * 1000)]

    for code, source, target in response.redirects:
        parts.append("redirect %d: %s -> %s" % (code, source, target))
    for host, dropped in response.stripped:
        parts.append(
            "Dropped %s before following the redirect to %s. A credential "
            "does not travel to a different host; if the request now fails "
            "with 401 that is why, and the fix is to call the final URL "
            "directly." % (", ".join(dropped), host))

    if include_headers and response.headers:
        parts.append("")
        for name, value in response.headers:
            parts.append("%s: %s" % (name, value))

    text = response.text
    if text:
        ctype = ""
        for name, value in response.headers:
            if name.lower() == "content-type":
                ctype = value.lower()
                break
        if "json" in ctype:
            try:
                text = jsonlib.dumps(response.json(), indent=2)
            except ValueError:
                parts.append("(served as JSON, but the body is not JSON)")
        parts.append("")
        if len(text) > 20000:
            parts.append(text[:20000])
            parts.append("... (%d more bytes not shown)"
                         % (len(response.body) - 20000))
        else:
            parts.append(text)
    elif response.status != 204:
        parts.append("(empty body)")

    return "\n".join(parts)
