"""Model transport built on urllib only.

Three wire protocols are supported behind one interface: Ollama's native
NDJSON chat API, the OpenAI chat-completions SSE API (which also covers Groq,
Together, OpenRouter, vLLM, LM Studio, ...), and Anthropic's messages API.

`stream()` yields normalised events so the agent loop never sees protocol
differences:

    ("text", str)        assistant prose
    ("thinking", str)    reasoning trace, when the model exposes one
    ("tool_calls", [ToolCall])
    ("usage", {"in": int, "out": int})
"""

import json
import time

from . import __version__

RETRY_STATUS = (408, 409, 429, 500, 502, 503, 504, 529)
MOST_WAITING = 180          # seconds spent on per-minute limits for one request


class ProviderError(Exception):
    """A request failed in a way the agent loop should surface to the user."""


class ToolCall:
    __slots__ = ("id", "name", "args")

    def __init__(self, id, name, args):
        self.id = id
        self.name = name
        self.args = args if isinstance(args, dict) else _loads(args)

    def __repr__(self):
        return "ToolCall(%s, %r)" % (self.name, self.args)


def _loads(raw):
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {"value": val}
    except (ValueError, TypeError):
        return {}


class Client:
    def __init__(self, cfg):
        self.cfg = cfg
        self.kind = cfg.kind
        self.base = cfg.base_url
        self.key = cfg.api_key
        self.timeout = cfg.timeout
        self.usage = {"in": 0, "out": 0, "requests": 0}
        self.on_wait = None         # called with the seconds of a rate-limit wait
        self.last_error = None      # the most recent failure, for callers that batch

    # -- public ---------------------------------------------------------

    def stream(self, messages, tools=None, model=None, cancel=None,
               temperature=None, max_tokens=None):
        """Yield normalised streaming events for one assistant turn."""
        model = model or self.cfg.model
        url, body, headers = self._build(
            messages, tools, model, True,
            self.cfg.temperature if temperature is None else temperature,
            self.cfg.max_tokens if max_tokens is None else max_tokens,
        )
        try:
            resp = self._request(url, body, headers)
        except _RejectedToolCall as rejected:
            # The server refused a call to a tool it was not given. That is
            # exactly the mistake the repair layer exists to absorb, so hand
            # the call over as if it had arrived normally.
            self.usage["requests"] += 1
            yield ("tool_calls", rejected.calls)
            return
        parser = {
            "ollama": self._parse_ollama,
            "openai": self._parse_openai,
            "anthropic": self._parse_anthropic,
        }[self.kind]
        try:
            for event in parser(resp, cancel):
                if event[0] == "usage":
                    self.usage["in"] += event[1].get("in", 0)
                    self.usage["out"] += event[1].get("out", 0)
                yield event
        except _RejectedToolCall as rejected:
            # The same refusal, but sent after the answer had begun.
            yield ("tool_calls", rejected.calls)
        finally:
            self.usage["requests"] += 1
            try:
                resp.close()
            except Exception:
                pass

    def complete(self, messages, model=None, max_tokens=1024, temperature=0.0):
        """Non-streaming helper used for compaction and session titles."""
        parts = []
        for kind, payload in self.stream(
            messages, tools=None, model=model,
            temperature=temperature, max_tokens=max_tokens,
        ):
            if kind == "text":
                parts.append(payload)
        return "".join(parts)

    def models(self):
        """Best-effort model listing; returns [] when unsupported."""
        import urllib.request
        paths = {"ollama": "/api/tags", "openai": "/v1/models",
                 "anthropic": "/v1/models"}
        req = urllib.request.Request(
            self.base + paths[self.kind], headers=self._headers(), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:
            return []
        items = data.get("models") or data.get("data") or []
        names = []
        for item in items:
            if isinstance(item, str):
                names.append(item)
            else:
                names.append(item.get("name") or item.get("model") or item.get("id"))
        return sorted(n for n in names if n)

    # -- transport ------------------------------------------------------

    def _headers(self):
        headers = {"Content-Type": "application/json",
                   "User-Agent": "ajna/" + __version__, "Accept": "*/*"}
        if self.kind == "anthropic":
            headers["x-api-key"] = self.key
            headers["anthropic-version"] = "2023-06-01"
        elif self.key:
            headers["Authorization"] = "Bearer " + self.key
        return headers

    def _request(self, url, body, headers, attempt=0, waited=0):
        # Imported here, not at the top: urllib.request drags in http.client
        # and the email package, ~65 ms that every `ajna --version` and every
        # prompt-before-first-request was paying for nothing.
        import urllib.error
        import urllib.request
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            # Not plain urlopen. With HTTP_PROXY set -- normal in an office --
            # urllib sends *everything* through it, including a model running
            # on this machine and an ajna proxy on the LAN. See netinfo.
            from . import netinfo
            return netinfo.open_url(req, timeout=self.timeout, url=url)
        except urllib.error.HTTPError as exc:
            raw = exc.read(65536).decode("utf-8", "replace")
            detail = raw[:400]
            if exc.code == 400 and self.kind == "openai":
                rejected = _rejected_tool_call(raw)
                if rejected:
                    raise _RejectedToolCall(rejected)
                if ('"output_parse_failed"' in raw or '"tool_use_failed"' in raw) and attempt < 2:
                    # Groq: the model's output did not parse this time. It is
                    # sampling, so the same request usually succeeds next time.
                    return self._request(url, body, headers, attempt + 1)
            wait = _advertised_wait(exc, raw)
            if exc.code == 429 and wait and (wait > 60 or waited + wait > MOST_WAITING):
                # A daily or hourly cap. Three quick retries cannot succeed
                # and only burn minutes; say how long instead.
                self.last_error = ("rate limited: the provider says try again in "
                                   "%s" % _minutes(wait))
                raise ProviderError("%s (HTTP 429 from %s)\n%s"
                                    % (self.last_error, url, detail))
            if exc.code == 429 and wait:
                # A limit per minute. The server says when there is room, so
                # wait that long, and say so: a silent minute looks like a hang.
                if self.on_wait:
                    self.on_wait(wait)
                time.sleep(wait + 0.5)
                return self._request(url, body, headers, attempt, waited + wait + 0.5)
            if exc.code in RETRY_STATUS and attempt < 3:
                delay = min(2 ** attempt, 8)
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                if retry_after:
                    try:
                        delay = min(float(retry_after), 20)
                    except ValueError:
                        pass
                time.sleep(delay)
                return self._request(url, body, headers, attempt + 1, waited)
            self.last_error = "HTTP %d" % exc.code
            raise ProviderError("HTTP %d from %s\n%s" % (exc.code, url, detail))
        except urllib.error.URLError as exc:
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                return self._request(url, body, headers, attempt + 1)
            raise ProviderError("cannot reach %s: %s" % (url, exc.reason))

    # -- request construction -------------------------------------------

    def _build(self, messages, tools, model, stream, temperature, max_tokens):
        headers = self._headers()
        if self.kind == "ollama":
            body = {
                "model": model,
                "messages": _to_ollama(messages),
                "stream": stream,
                "options": {"temperature": temperature, "num_predict": max_tokens},
            }
            if tools:
                body["tools"] = _openai_tools(tools)
            return self.base + "/api/chat", body, headers

        if self.kind == "openai":
            body = {
                "model": model,
                "messages": _to_openai(messages),
                "stream": stream,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if stream:
                body["stream_options"] = {"include_usage": True}
            if tools:
                body["tools"] = _openai_tools(tools)
            return self.base + "/v1/chat/completions", body, headers

        system, msgs = _to_anthropic(messages)
        body = {
            "model": model,
            "messages": msgs,
            "stream": stream,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [
                {"name": t["name"], "description": t["description"],
                 "input_schema": t["parameters"]}
                for t in tools
            ]
        return self.base + "/v1/messages", body, headers

    # -- response parsing -----------------------------------------------

    def _parse_ollama(self, resp, cancel):
        calls = []
        for line in resp:
            if cancel is not None and cancel.is_set():
                break
            line = line.strip()
            if not line:
                continue
            try:
                chunk = json.loads(line)
            except ValueError:
                continue
            if chunk.get("error"):
                raise ProviderError(str(chunk["error"]))
            msg = chunk.get("message") or {}
            if msg.get("thinking"):
                yield ("thinking", msg["thinking"])
            if msg.get("content"):
                yield ("text", msg["content"])
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                calls.append(ToolCall(
                    call.get("id") or "call_%d" % len(calls),
                    fn.get("name", ""), fn.get("arguments"),
                ))
            if chunk.get("done"):
                if calls:
                    yield ("tool_calls", calls)
                    calls = []
                yield ("usage", {"in": chunk.get("prompt_eval_count", 0),
                                 "out": chunk.get("eval_count", 0)})
        if calls:
            yield ("tool_calls", calls)

    def _parse_openai(self, resp, cancel):
        acc = {}       # index -> {id, name, args}
        used = None    # Groq sends the same count twice, so only the last is kept
        for line in resp:
            if cancel is not None and cancel.is_set():
                break
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                break
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue
            if chunk.get("error"):
                rejected = _rejected_tool_call(payload)
                if rejected:
                    raise _RejectedToolCall(rejected)
                raise ProviderError(json.dumps(chunk["error"])[:300])
            if chunk.get("usage"):
                used = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("reasoning_content"):
                    yield ("thinking", delta["reasoning_content"])
                if delta.get("content"):
                    yield ("text", delta["content"])
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    slot = acc.setdefault(idx, {"id": "", "name": "", "args": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["args"] += fn["arguments"]
        if used:
            yield ("usage", {"in": used.get("prompt_tokens") or 0,
                             "out": used.get("completion_tokens") or 0})
        if acc:
            yield ("tool_calls", [
                ToolCall(s["id"] or "call_%d" % i, s["name"], s["args"])
                for i, s in sorted(acc.items())
            ])

    def _parse_anthropic(self, resp, cancel):
        blocks = {}
        for line in resp:
            if cancel is not None and cancel.is_set():
                break
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            try:
                chunk = json.loads(line[5:].strip())
            except ValueError:
                continue
            etype = chunk.get("type")
            if etype == "content_block_start":
                block = chunk.get("content_block") or {}
                if block.get("type") == "tool_use":
                    blocks[chunk["index"]] = {
                        "id": block.get("id", ""), "name": block.get("name", ""),
                        "args": "",
                    }
            elif etype == "content_block_delta":
                delta = chunk.get("delta") or {}
                dtype = delta.get("type")
                if dtype == "text_delta":
                    yield ("text", delta.get("text", ""))
                elif dtype == "thinking_delta":
                    yield ("thinking", delta.get("thinking", ""))
                elif dtype == "input_json_delta":
                    slot = blocks.get(chunk["index"])
                    if slot is not None:
                        slot["args"] += delta.get("partial_json", "")
            elif etype in ("message_delta", "message_start"):
                usage = (chunk.get("usage")
                         or (chunk.get("message") or {}).get("usage") or {})
                if usage:
                    yield ("usage", {"in": usage.get("input_tokens", 0),
                                     "out": usage.get("output_tokens", 0)})
            elif etype == "error":
                raise ProviderError(json.dumps(chunk.get("error", {}))[:300])
        if blocks:
            yield ("tool_calls", [
                ToolCall(s["id"], s["name"], s["args"])
                for _, s in sorted(blocks.items())
            ])


# --- message serialisation --------------------------------------------------

def _openai_tools(tools):
    return [{"type": "function",
             "function": {"name": t["name"], "description": t["description"],
                          "parameters": t["parameters"]}}
            for t in tools]


def _to_ollama(messages):
    out = []
    for msg in messages:
        role = msg["role"]
        if role == "tool":
            out.append({"role": "tool", "tool_name": msg.get("name", ""),
                        "content": msg.get("content", "")})
        elif role == "assistant":
            entry = {"role": "assistant", "content": msg.get("content") or ""}
            if msg.get("tool_calls"):
                entry["tool_calls"] = [
                    {"function": {"name": tc["name"], "arguments": tc["args"]}}
                    for tc in msg["tool_calls"]
                ]
            out.append(entry)
        else:
            out.append({"role": role, "content": msg.get("content") or ""})
    return out


def _to_openai(messages):
    out = []
    for msg in messages:
        role = msg["role"]
        if role == "tool":
            out.append({"role": "tool", "tool_call_id": msg.get("id", ""),
                        "content": msg.get("content", "")})
        elif role == "assistant":
            entry = {"role": "assistant", "content": msg.get("content") or None}
            if msg.get("tool_calls"):
                entry["tool_calls"] = [
                    {"id": tc["id"], "type": "function",
                     "function": {"name": tc["name"],
                                  "arguments": json.dumps(tc["args"])}}
                    for tc in msg["tool_calls"]
                ]
            out.append(entry)
        else:
            out.append({"role": role, "content": msg.get("content") or ""})
    return out


def _to_anthropic(messages):
    """Anthropic keeps system separate and carries tool results as user blocks."""
    system_parts, out = [], []
    for msg in messages:
        role = msg["role"]
        if role == "system":
            system_parts.append(msg.get("content") or "")
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": msg.get("id", ""),
                     "content": msg.get("content", "")}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif role == "assistant":
            content = []
            if msg.get("content"):
                content.append({"type": "text", "text": msg["content"]})
            for tc in msg.get("tool_calls") or []:
                content.append({"type": "tool_use", "id": tc["id"],
                                "name": tc["name"], "input": tc["args"]})
            out.append({"role": "assistant",
                        "content": content or [{"type": "text", "text": "..."}]})
        else:
            out.append({"role": "user", "content": msg.get("content") or ""})
    return "\n\n".join(p for p in system_parts if p), out


class _RejectedToolCall(Exception):
    def __init__(self, calls):
        Exception.__init__(self, "rejected tool call")
        self.calls = calls


def _rejected_tool_call(raw):
    """Calls a server refused because their tool name was not in the request.

    Groq validates tool calls server-side and answers 400 `tool_use_failed`
    with the model's attempt in `failed_generation` -- a call to `open_file`
    when the tool is `read`, say. Without this the turn simply failed, and on
    a small model that was most of the turns.
    """
    try:
        error = json.loads(raw).get("error") or {}
    except (ValueError, AttributeError):
        return None
    if not isinstance(error, dict) or error.get("code") != "tool_use_failed":
        return None
    generation = error.get("failed_generation")
    if not isinstance(generation, str) or not generation.strip():
        return None
    try:
        parsed = json.loads(generation)
    except ValueError:
        # Qwen and some Llama builds write calls as tagged text instead:
        #   <tool_call><function=sheet><parameter name="path">a.xlsx</parameter>
        return _tagged_calls(generation)
    items = parsed if isinstance(parsed, list) else [parsed]
    calls = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        name = item.get("name") or (item.get("function") or {}).get("name")
        args = item.get("arguments", item.get("parameters", {}))
        if isinstance(args, dict):
            args = json.dumps(args)
        if name:
            calls.append(ToolCall("call_rejected_%d" % i, str(name), args or "{}"))
    return calls or None


def _advertised_wait(exc, body):
    """Seconds the server asks us to wait, from Retry-After or the message."""
    import re
    header = exc.headers.get("Retry-After") if exc.headers else None
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", body or "")
    if m and any(m.groups()):
        h, mins, secs = (float(g) if g else 0.0 for g in m.groups())
        return h * 3600 + mins * 60 + secs
    return None


def _minutes(seconds):
    if seconds >= 3600:
        return "%.1f hours" % (seconds / 3600)
    if seconds >= 60:
        return "%d min" % round(seconds / 60)
    return "%d s" % seconds


def _tagged_calls(text):
    """Tool calls written as <function=name><parameter name="k">v</parameter>."""
    import re
    calls = []
    blocks = re.split(r"<\s*function\s*=\s*", text)[1:]
    for i, block in enumerate(blocks):
        m = re.match(r"([\w.-]+)\s*>", block)
        if not m:
            continue
        name, body = m.group(1), block[m.end():]
        body = re.split(r"<\s*/\s*function\s*>", body)[0]
        args = {}
        for p in re.finditer(r"<\s*param(?:eter)?\s+name\s*=\s*[\"']?([\w-]+)[\"']?\s*>(.*?)"
                             r"(?:<\s*/\s*param(?:eter)?\s*>|(?=<\s*param)|$)", body, re.S):
            value = p.group(2).strip()
            try:
                value = json.loads(value)
            except ValueError:
                pass
            args[p.group(1)] = value
        if not args and body.strip().startswith("{"):
            try:
                args = json.loads(body.strip())
            except ValueError:
                args = {}
        calls.append(ToolCall("call_tagged_%d" % i, name, json.dumps(args)))
    return calls or None
