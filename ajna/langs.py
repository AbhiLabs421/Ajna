"""Symbol extraction for languages other than Python.

Python gets a real parser, because the standard library ships one. For
everything else, writing a parser per language is not the job — an index needs
a name, a signature and a line number, and a careful regex gets those for the
declaration forms people actually write.

The trade is stated plainly: this misses unusual formulations and will
occasionally catch something that is not a declaration. That is acceptable
for search, where a wrong entry costs one ignored result, and unacceptable for
anything that edits code, which is why nothing here is used for editing.

A leading comment block becomes the doc text, since that is where the
explanation lives in these languages.
"""

import re

# Everything a comment can start with, per family.
_LINE_COMMENT = ("//", "#", "--", ";")


def _doc_above(lines, index, limit=12):
    """The comment block immediately above a declaration, cleaned up."""
    collected = []
    i = index - 1
    # A /** ... */ block ends just above; walk back to its opening.
    if i >= 0 and lines[i].strip().endswith("*/"):
        while i >= 0:
            collected.append(lines[i])
            if "/*" in lines[i]:
                break
            i -= 1
            if index - i > limit:
                break
        collected.reverse()
    else:
        while i >= 0 and len(collected) < limit:
            stripped = lines[i].strip()
            if not stripped.startswith(_LINE_COMMENT):
                break
            collected.append(stripped)
            i -= 1
        collected.reverse()

    text = " ".join(collected)
    text = re.sub(r"/\*+|\*+/|^\s*\*+", " ", text)
    text = re.sub(r"^\s*(//+|#+|--+|;+)", " ", text)
    text = re.sub(r"\s*(//+|\*+)\s*", " ", text)
    return " ".join(text.split())[:260]


# Each pattern captures (name) and optionally (params). `kind` is what to
# record; `self_index` marks patterns whose first group is a receiver.
RULES = {
    "js": [
        ("function", re.compile(
            r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*"
            r"([A-Za-z_$][\w$]*)\s*(\([^)]*\))")),
        ("function", re.compile(
            r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*"
            r"(?::[^=]+)?=\s*(?:async\s*)?(\([^)]*\))\s*=>")),
        ("class", re.compile(
            r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+"
            r"([A-Za-z_$][\w$]*)()")),
        ("class", re.compile(
            r"^\s*(?:export\s+)?(?:interface|type)\s+([A-Za-z_$][\w$]*)()")),
        ("method", re.compile(
            r"^\s{2,}(?:public\s+|private\s+|protected\s+|static\s+|async\s+)*"
            r"([A-Za-z_$][\w$]*)\s*(\([^)]*\))\s*(?::[^{;]+)?\{")),
    ],
    "go": [
        ("method", re.compile(
            r"^\s*func\s+\((?:\w+\s+)?\*?(\w+)\)\s*(\w+)(\([^)]*\))")),
        ("function", re.compile(r"^\s*func\s+([A-Za-z_]\w*)(\([^)]*\))")),
        ("class", re.compile(
            r"^\s*type\s+([A-Za-z_]\w*)\s+(struct|interface)\b()")),
    ],
    "rust": [
        ("function", re.compile(
            r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+"
            r"([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*(\([^)]*\))")),
        ("class", re.compile(
            r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+"
            r"([A-Za-z_]\w*)()")),
    ],
    "java": [
        ("class", re.compile(
            r"^\s*(?:public\s+|protected\s+|private\s+|abstract\s+|final\s+|static\s+)*"
            r"(?:class|interface|enum|record)\s+([A-Za-z_]\w*)()")),
        ("method", re.compile(
            r"^\s+(?:public\s+|protected\s+|private\s+|static\s+|final\s+"
            r"|synchronized\s+|abstract\s+)+"
            r"(?:<[^>]+>\s*)?[\w.<>\[\],\s]+?\s+([A-Za-z_]\w*)\s*(\([^)]*\))\s*"
            r"(?:throws [\w.,\s]+)?[{;]")),
    ],
    "c": [
        ("function", re.compile(
            r"^[A-Za-z_][\w \t*]*?\b([A-Za-z_]\w*)\s*(\([^;{)]*\))\s*\{")),
        ("class", re.compile(r"^\s*(?:typedef\s+)?struct\s+([A-Za-z_]\w*)()")),
    ],
    "ruby": [
        ("function", re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!=]?)\s*(\([^)]*\))?")),
        ("class", re.compile(r"^\s*(?:class|module)\s+([A-Z]\w*)()")),
    ],
    "php": [
        ("function", re.compile(
            r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|final\s+)*"
            r"function\s+([A-Za-z_]\w*)\s*(\([^)]*\))")),
        ("class", re.compile(r"^\s*(?:abstract\s+|final\s+)*(?:class|interface|trait)"
                             r"\s+([A-Za-z_]\w*)()")),
    ],
}

EXTENSIONS = {
    ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js",
    ".ts": "js", ".tsx": "js", ".mts": "js",
    ".vue": "js", ".svelte": "js",
    ".go": "go",
    ".rs": "rust",
    ".java": "java", ".kt": "java", ".scala": "java", ".cs": "java",
    ".c": "c", ".h": "c", ".cpp": "c", ".hpp": "c", ".cc": "c", ".m": "c",
    ".rb": "ruby",
    ".php": "php",
}

MAX_LINES = 20000


def language_for(path):
    import os
    return EXTENSIONS.get(os.path.splitext(path)[1].lower())


def extract(source, path, module, language=None):
    """Symbols from a non-Python file. Same shape as the Python extractor."""
    language = language or language_for(path)
    rules = RULES.get(language)
    if not rules:
        return []

    lines = source.splitlines()
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES]

    found = []
    seen = set()
    for number, line in enumerate(lines):
        if len(line) > 400:
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith(_LINE_COMMENT) or stripped.startswith("*"):
            continue
        for kind, pattern in rules:
            match = pattern.match(line)
            if not match:
                continue
            groups = [g for g in match.groups() if g is not None]
            if not groups:
                continue
            if language == "go" and kind == "method" and len(groups) >= 3:
                receiver, name, params = groups[0], groups[1], groups[2]
                full = "%s.%s.%s" % (module, receiver, name)
            else:
                name = groups[0]
                params = groups[1] if len(groups) > 1 and groups[1].startswith("(") else ""
                full = "%s.%s" % (module, name)
            if not name or name in _KEYWORDS:
                break
            key = (full, number)
            if key in seen:
                break
            seen.add(key)
            found.append({
                "k": kind, "n": full, "s": params or "",
                "d": _doc_above(lines, number), "l": number + 1,
            })
            break
    return found


# Control-flow keywords that look like calls and are not declarations.
_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "else", "do", "try",
    "case", "with", "in", "of", "new", "typeof", "await", "yield", "throw",
    "func", "fn", "def", "class", "struct", "enum", "match", "loop", "impl",
    "public", "private", "protected", "static", "final", "const", "let", "var",
}
