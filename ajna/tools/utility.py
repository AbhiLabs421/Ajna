"""`calc` and `convert`: the small exact jobs models get wrong.

A language model does arithmetic by guessing what the digits usually look
like, does not know today's date, and will happily "compute" a SHA-256. Each
of those is one line of Python -- but through `shell` it is a permission
prompt and a command that runs arbitrary code. These evaluate nothing but
what they parse: `calc` walks the expression's syntax tree and allows only
numbers, operators and a fixed list of math functions.
"""

import base64
import binascii
import datetime
import hashlib
import io
import json
import math
import operator
import os
import re

from . import Result, register
from .. import lazy

ast = lazy.module("ast")
csv = lazy.module("csv")
html = lazy.module("html")
uuid = lazy.module("uuid")
urllib_parse = lazy.module("urllib.parse")

# --- calc -------------------------------------------------------------------

_TABLES = None


def _tables():
    """The allowed operators, built on first use (ast loads lazily)."""
    global _TABLES
    if _TABLES is None:
        ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
               ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
               ast.Mod: operator.mod, ast.Pow: operator.pow}
        unary = {ast.UAdd: operator.pos, ast.USub: operator.neg}
        cmp = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
               ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}
        _TABLES = (ops, unary, cmp)
    return _TABLES


def _guard_factorial(n):
    if not float(n).is_integer() or n < 0 or n > 5000:
        raise ValueError("factorial needs a whole number from 0 to 5000")
    return math.factorial(int(n))


FUNCS = {
    "sqrt": math.sqrt, "cbrt": lambda x: math.copysign(abs(x) ** (1 / 3), x),
    "log": lambda x, b=math.e: math.log(x, b), "ln": math.log, "log10": math.log10,
    "log2": math.log2, "exp": math.exp, "sin": math.sin, "cos": math.cos,
    "tan": math.tan, "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "atan2": math.atan2, "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "radians": math.radians, "degrees": math.degrees, "floor": math.floor,
    "ceil": math.ceil, "round": round, "abs": abs, "min": min, "max": max,
    "sum": lambda *a: sum(a), "avg": lambda *a: sum(a) / len(a), "mean": lambda *a: sum(a) / len(a),
    "hypot": math.hypot, "gcd": math.gcd, "factorial": _guard_factorial,
    "comb": math.comb if hasattr(math, "comb") else None,
    "perm": math.perm if hasattr(math, "perm") else None,
    "int": int, "float": float, "pow": pow,
}
FUNCS = {k: v for k, v in FUNCS.items() if v is not None}
CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau, "inf": math.inf}


def _eval(node):
    _OPS, _UNARY, _CMP = _tables()
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)) \
            and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name) and node.id in CONSTS:
        return CONSTS[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > 10000 or (abs(left) > 1 and abs(right) * math.log10(abs(left) or 1) > 10000):
                raise ValueError("result would have more than 10000 digits")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMP:
        return _CMP[type(node.ops[0])](_eval(node.left), _eval(node.comparators[0]))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS \
            and not node.keywords:
        return FUNCS[node.func.id](*[_eval(a) for a in node.args])
    raise ValueError("not allowed in calc: %s" % type(node).__name__)


def _prepare(expr):
    expr = expr.strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    expr = re.sub(r"(\d),(\d{3})(?!\d)", r"\1\2", expr)         # 1,200 -> 1200
    expr = re.sub(r"(\d)_(\d)", r"\1\2", expr)
    # "15% of 2400" and "2400 + 18%"
    expr = re.sub(r"([\d.]+)\s*%\s*of\s*", r"(\1/100)*", expr, flags=re.I)
    expr = re.sub(r"([\d.]+)\s*%", r"(\1/100)", expr)
    return expr


def evaluate(expr):
    text = _prepare(expr)
    if len(text) > 500:
        raise ValueError("expression too long")
    tree = ast.parse(text, mode="eval")
    return _eval(tree)


def _fmt(value):
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e16:
            return "{:,}".format(int(value)) + "  (%d)" % int(value)
        return repr(round(value, 12))
    if isinstance(value, int):
        return "{:,}".format(value) + ("  (%d)" % value if abs(value) >= 1000 else "")
    return str(value)


# dates

_UNITS = {"d": "days", "day": "days", "days": "days", "w": "weeks", "week": "weeks",
          "weeks": "weeks", "h": "hours", "hour": "hours", "hours": "hours",
          "min": "minutes", "mins": "minutes", "minute": "minutes", "minutes": "minutes",
          "m": "months", "mo": "months", "month": "months", "months": "months",
          "y": "years", "yr": "years", "year": "years", "years": "years"}


def _parse_when(text, now):
    text = text.strip().lower()
    if text in ("now", ""):
        return now
    if text == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if text == "tomorrow":
        return (now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if text == "yesterday":
        return (now - datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if re.match(r"^\d{9,11}(\.\d+)?$", text):
        return datetime.datetime.fromtimestamp(float(text))
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
        try:
            return datetime.datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError("cannot read %r as a date (use YYYY-MM-DD, today, now)" % text)


def _add_months(when, n):
    month = when.month - 1 + n
    year = when.year + month // 12
    month = month % 12 + 1
    days = [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28,
            31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return when.replace(year=year, month=month, day=min(when.day, days))


def date_expr(text, now=None):
    now = now or datetime.datetime.now()
    # "A - B" between two dates
    m = re.match(r"^\s*(.+?)\s+(?:-|to|until)\s+(\d{4}-\d{2}-\d{2}.*|today|now|tomorrow|yesterday)\s*$",
                 text, re.I)
    if m and not re.match(r"^\s*\d+\s*[a-z]+\s*$", m.group(2), re.I):
        a, b = _parse_when(m.group(1), now), _parse_when(m.group(2), now)
        delta = a - b
        days = delta.total_seconds() / 86400
        return "%s days (%.1f weeks); %s to %s" % (
            ("%d" % days) if days == int(days) else "%.2f" % days, days / 7,
            b.date().isoformat(), a.date().isoformat())
    # The base is a keyword or an ISO date; only what follows it is offsets,
    # so the dashes inside 2026-03-31 are never read as subtraction.
    base = re.match(r"^\s*(now|today|tomorrow|yesterday|\d{4}-\d{2}-\d{2}"
                    r"(?:[ T]\d{2}:\d{2}(?::\d{2})?)?|\d{9,11})", text, re.I)
    if base:
        when = _parse_when(base.group(1), now)
        tail = text[base.end():]
    else:
        when, tail = _parse_when(text, now), ""
    pos = 0
    for m2 in re.finditer(r"\s*([+-])\s*(\d+)\s*([a-z]+)", tail, re.I):
        if m2.start() != pos or m2.group(3).lower() not in _UNITS:
            raise ValueError("cannot read %r; use e.g. +30d, -2w, +3 months" % tail.strip())
        pos = m2.end()
        n = int(m2.group(2)) * (1 if m2.group(1) == "+" else -1)
        unit = _UNITS[m2.group(3).lower()]
        if unit == "months":
            when = _add_months(when, n)
        elif unit == "years":
            when = _add_months(when, 12 * n)
        else:
            when = when + datetime.timedelta(**{unit: n})
    if tail[pos:].strip():
        raise ValueError("cannot read %r; use e.g. +30d, -2w, +3 months" % tail.strip())
    utc = datetime.datetime.now(datetime.timezone.utc)
    lines = ["%s  (%s, ISO week %d)" % (when.strftime("%Y-%m-%d %H:%M:%S"), when.strftime("%A"),
                                         when.isocalendar()[1])]
    if text.strip().lower() == "now":
        lines.append("UTC: %s" % utc.strftime("%Y-%m-%d %H:%M:%S"))
        lines.append("Unix time: %d" % int(utc.timestamp()))
    return "\n".join(lines)


@register(
    "calc",
    """
    Exact arithmetic and dates. Use it instead of working numbers out yourself.

    expression: math like "(1250*12) * 1.18", "15% of 2400", "sqrt(2)**10",
      "log(1000, 10)", "comb(10,3)", "avg(3,4,8)". Only numbers, operators
      and math functions; nothing else is evaluated.
    date: "now", "today + 45d", "2026-03-31 - 2025-12-25", "today + 3 months",
      a unix timestamp.
    """,
    {
        "expression": {"type": "string", "description": "A math expression."},
        "date": {"type": "string", "description": "A date expression."},
    },
    summary=lambda a: "calc %s" % (a.get("expression") or a.get("date") or ""),
)
def calc(ctx, expression=None, date=None):
    if date:
        try:
            return Result(date_expr(date))
        except (ValueError, OverflowError) as exc:
            return Result.fail(str(exc))
    if not expression:
        return Result.fail("give an expression or a date")
    try:
        value = evaluate(str(expression))
    except ZeroDivisionError:
        return Result.fail("division by zero")
    except (ValueError, TypeError, OverflowError, SyntaxError) as exc:
        return Result.fail("cannot calculate %r: %s" % (expression, exc))
    return Result("%s = %s" % (expression.strip(), _fmt(value)))


# --- convert ------------------------------------------------------------------

def _json_query(data, query):
    """a.b[0].c, a["key with space"], [*].name"""
    tokens = re.findall(r"""\.?([A-Za-z_$][\w$-]*)|\[(\d+|-\d+|\*)\]|\[["']([^"']+)["']\]""", query)
    current = [data]
    for name, index, quoted in tokens:
        nxt = []
        for item in current:
            if index == "*":
                nxt.extend(item if isinstance(item, list) else list(item.values()) if isinstance(item, dict) else [])
            elif index:
                if isinstance(item, list) and -len(item) <= int(index) < len(item):
                    nxt.append(item[int(index)])
            else:
                key = name or quoted
                if isinstance(item, dict) and key in item:
                    nxt.append(item[key])
        current = nxt
    return current


def _input(ctx, text, path, binary=False):
    if path:
        target = ctx.resolve(path)
        if not os.path.isfile(target):
            raise ValueError("%s is not a file" % ctx.rel(target))
        if os.path.getsize(target) > 50 * 1024 * 1024:
            raise ValueError("%s is over 50 MB" % ctx.rel(target))
        with open(target, "rb") as fh:
            data = fh.read()
        return data if binary else data.decode("utf-8", "replace")
    if text is None:
        raise ValueError("give text or path")
    return text.encode("utf-8") if binary else text


ACTIONS = ["base64-encode", "base64-decode", "url-encode", "url-decode", "hex-encode",
           "hex-decode", "html-escape", "html-unescape", "hash", "uuid", "json-format",
           "json-minify", "json-query", "csv-to-json", "json-to-csv", "jwt", "timestamp"]


@register(
    "convert",
    """
    Encode, decode, hash and reshape data exactly, from `text` or a file `path`.

    actions: base64-encode, base64-decode, url-encode, url-decode, hex-encode,
    hex-decode, html-escape, html-unescape, hash (md5/sha1/sha256/sha512 via
    `algorithm`; of a file too), uuid (`count`), json-format, json-minify,
    json-query (`query` like "users[0].email" or "items[*].id"), csv-to-json,
    json-to-csv, jwt (decode without verifying, shows expiry), timestamp
    (unix seconds <-> ISO date).
    """,
    {
        "action": {"type": "string", "enum": ACTIONS, "description": "What to do."},
        "text": {"type": "string", "description": "The input."},
        "path": {"type": "string", "description": "Or read the input from this file."},
        "algorithm": {"type": "string", "description": "For hash: md5, sha1, sha256 (default), sha512."},
        "query": {"type": "string", "description": "For json-query."},
        "count": {"type": "integer", "description": "For uuid: how many."},
    },
    required=["action"],
    summary=lambda a: "convert %s" % a.get("action", "?"),
)
def convert(ctx, action, text=None, path=None, algorithm="sha256", query=None, count=1):
    action = (action or "").strip().lower().replace("_", "-")
    try:
        if action == "uuid":
            n = max(1, min(int(count or 1), 100))
            return Result("\n".join(str(uuid.uuid4()) for _ in range(n)))
        if action == "hash":
            algo = (algorithm or "sha256").lower().replace("-", "")
            if algo not in ("md5", "sha1", "sha224", "sha256", "sha384", "sha512", "blake2b", "sha3_256"):
                return Result.fail("unknown algorithm %r" % algorithm)
            data = _input(ctx, text, path, binary=True)
            return Result("%s %s" % (algo, hashlib.new(algo, data).hexdigest()))
        if action == "timestamp":
            value = (text or "").strip()
            if not value or value == "now":
                now = datetime.datetime.now(datetime.timezone.utc)
                return Result("%d  =  %s" % (now.timestamp(), now.isoformat()))
            if re.match(r"^-?\d+(\.\d+)?$", value):
                seconds = float(value)
                if seconds > 1e11:
                    seconds /= 1000.0           # milliseconds
                when = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
                local = datetime.datetime.fromtimestamp(seconds)
                return Result("%s UTC\n%s local" % (when.isoformat(), local.isoformat(sep=" ")))
            when = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.astimezone()
            return Result("%d" % when.timestamp())
        if action == "jwt":
            from .. import jwt as jwtlib
            return Result(jwtlib.report((text or "").strip()))

        data = _input(ctx, text, path, binary=action in ("base64-encode", "hex-encode"))
        if action == "base64-encode":
            return Result(base64.b64encode(data).decode("ascii"))
        if action == "base64-decode":
            raw = re.sub(r"\s", "", data)
            raw += "=" * (-len(raw) % 4)
            decoded = base64.urlsafe_b64decode(raw.replace("+", "-").replace("/", "_"))
            try:
                return Result(decoded.decode("utf-8"))
            except UnicodeDecodeError:
                return Result("(binary, %d bytes) hex: %s" % (len(decoded), decoded[:512].hex()))
        if action == "hex-encode":
            return Result(data.hex())
        if action == "hex-decode":
            decoded = binascii.unhexlify(re.sub(r"[^0-9A-Fa-f]", "", data))
            return Result(decoded.decode("utf-8", "replace"))
        if action == "url-encode":
            return Result(urllib_parse.quote(data, safe=""))
        if action == "url-decode":
            return Result(urllib_parse.unquote_plus(data))
        if action == "html-escape":
            return Result(html.escape(data))
        if action == "html-unescape":
            return Result(html.unescape(data))
        if action in ("json-format", "json-minify", "json-query", "json-to-csv"):
            try:
                parsed = json.loads(data)
            except ValueError as exc:
                return Result.fail("not valid JSON: %s" % exc)
            if action == "json-format":
                return Result(json.dumps(parsed, indent=2, ensure_ascii=False))
            if action == "json-minify":
                return Result(json.dumps(parsed, separators=(",", ":"), ensure_ascii=False))
            if action == "json-query":
                if not query:
                    return Result.fail("json-query needs query")
                hits = _json_query(parsed, query)
                if not hits:
                    return Result("(no match for %s)" % query)
                out = hits[0] if len(hits) == 1 else hits
                return Result(json.dumps(out, indent=2, ensure_ascii=False))
            rows = parsed if isinstance(parsed, list) else [parsed]
            header = []
            for r in rows:
                for k in (r.keys() if isinstance(r, dict) else []):
                    if k not in header:
                        header.append(k)
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(header)
            for r in rows:
                if isinstance(r, dict):
                    w.writerow([json.dumps(r.get(k)) if isinstance(r.get(k), (dict, list))
                                else ("" if r.get(k) is None else r.get(k)) for k in header])
            return Result(buf.getvalue())
        if action == "csv-to-json":
            reader = csv.DictReader(io.StringIO(data))
            return Result(json.dumps(list(reader), indent=2, ensure_ascii=False))
    except (ValueError, binascii.Error, UnicodeError, OSError) as exc:
        return Result.fail("%s failed: %s" % (action, exc))
    return Result.fail("unknown action %r; one of: %s" % (action, ", ".join(ACTIONS)))
