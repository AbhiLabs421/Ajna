"""A search engine for the code that is actually on this machine.

A coding agent almost never needs the web. It needs the signature of the
function it is about to call, in the version installed right here. Google
cannot answer that: it does not know what is installed, so it returns a blog
post about whichever version its author had.

What this does instead is index the code on disk -- this project, the packages
it imports, and the standard library -- with `ast`, so nothing is executed and
nothing can be out of date. Retrieval is BM25.

On the honest history of the ranking, because it is the useful part:

Three re-ranking signals were tried on top of BM25, all of which sounded
obviously right. Proximity: rank by distance from the code being written
rather than by global popularity. Name: reward a symbol the query names.
Signature: reward parameters that match the query. Measured on
bench/search_eval.py, all three came out neutral or worse than plain BM25, and
the name bonus was catastrophic -- recall@1 from 0.825 to 0.610, because
generic identifiers like `get` and `run` collect the bonus on every query.

The thing that actually worked was not a ranking change at all. Indexing every
installed distribution produced 352,728 symbols, took 378 seconds, occupied
190 MB and needed 19 seconds to load. Indexing only what this project imports
gives 14,555 symbols in 11 seconds, 5.5 MB, and 0.28 seconds to load -- with
*better* accuracy (MRR 0.900 against 0.734) and queries in 1-6 ms instead of
42. The proximity intuition was right; the place to apply it was the corpus,
not the score, where it is 35x cheaper and strictly better.

So the tiers survive as metadata, because a caller wants to know whether a hit
is their own code or the standard library. They are not weighted, because
weighting them did not measure. `search()` still accepts all three weights so
the experiment can be repeated -- see bench/search_sweep.py.

The one ranking change that did measure was not a signal at all. BM25's two
constants had been left at the textbook 1.5 and 0.75, which are values chosen
for prose. Sweeping them on this corpus moved recall@1 from 0.830 to 0.877
and recall@10 to 1.000 -- see the note above K1 and B, and
bench/bm25_sweep.py. The lesson is narrow and worth stating: the numbers you
inherited without measuring are as much a choice as the ones you argued
about.
"""

import ast
import json
import math
import os
import re
import sys
import sysconfig
import time

from .config import HOME_DIR
from . import capped

INDEX_DIR = os.path.join(HOME_DIR, "index")
FORMAT = 3

MAX_FILE_BYTES = 400000
DOC_CHARS = 260
READ_THREADS = 16

SKIP_DIRS = {
    "__pycache__", ".git", ".hg", ".svn", "node_modules", ".venv", "venv",
    "build", "dist", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    # site-packages lives *inside* the stdlib directory on Windows, so walking
    # the stdlib re-walks every installed distribution. Skipping it as a
    # subdirectory is safe: when it is wanted it is passed as a root, and
    # os.walk never prunes its own starting point.
    "site-packages", "dist-packages",
}
# Vendored copies and test trees add tens of thousands of files and almost no
# answers, because nobody asks how a library's own test helper works.
SKIP_PARTS = {"tests", "test", "testing", "_vendor", "vendored", "third_party"}

# Distance from the code being written. Lower is closer.
NEAR_PROJECT = 0      # defined in this checkout
NEAR_IMPORTED = 1     # in a package this checkout imports
NEAR_STDLIB = 2       # always available, zero install cost

NEAR_INSTALLED = 3    # present, but nothing here uses it

# Multipliers applied to the BM25 score. Tuned on the eval in bench/search_eval.py;
# the ordering matters far more than the exact values.
PROXIMITY_WEIGHT = {
    NEAR_PROJECT: 3.2,
    NEAR_IMPORTED: 2.1,
    NEAR_STDLIB: 1.35,
    NEAR_INSTALLED: 1.0,
}

# Chosen on bench/search_sweep.py, not by taste. Three re-ranking ideas were
# tried; two of them are switched off because measurement said so.
#
#   proximity 0.0 -- on the full unscoped corpus this gained 0.046 MRR on local
#     queries. Once the corpus itself is scoped to what the project imports,
#     the prior is redundant: +0.005 on local, -0.005 on uniform, which is
#     noise. Scoping had already done its job, better. Off.
#   name 0.0 -- rewarding a symbol the query names helps by 0.025 MRR when the
#     query does name it, and costs 0.365 when it does not, because generic
#     identifiers (get, run, parse, dict) collect the bonus on every query.
#     BM25 already scores the name, which sits in the document text. Off.
#   signature 0.0 -- matching parameter names to the query lost accuracy in
#     every condition measured. Parameter names are short and shared across
#     thousands of symbols, so the signal is almost pure noise. Off.
# Below this many documents, treating a common term as a stopword removes the
# only evidence there is.
MIN_DOCS_FOR_STOPWORD_CUT = 500

# BM25's two constants, measured rather than inherited. The textbook values
# are k1=1.5, b=0.75, and they come from prose -- news articles, web pages.
# This corpus is function docstrings: short, wildly uneven in length, and
# thick with repeated identifiers, which is exactly the situation `b` exists
# to control.
#
# `bench/bm25_sweep.py` scores twenty settings. Lower `b` wins at every `k1`,
# monotonically, which is what a real effect looks like rather than a lucky
# point. Confirmed on two independent samples:
#
#     300 queries, seed 7        recall@1 0.830 -> 0.877   MRR 0.894 -> 0.927
#     600 queries, seed 424242   recall@1 0.810 -> 0.875   MRR 0.888 -> 0.928
#
# The reason is visible in a single failure. A query from
# `logging.config.fileConfig` returned `idlelib.config.IdleConfParser` first:
# the right answer was indexed and ranked first for its own name, but lost on
# length normalisation, because at b=0.75 being shorter outweighed being
# right.
K1 = 0.9
B = 0.25

DEFAULT_PROXIMITY = 0.0
DEFAULT_NAME = 0.0
DEFAULT_SIGNATURE = 0.0

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


def tokenize(text):
    """Words, plus the pieces of every identifier.

    `JSONDecodeError` has to match a query for "json decode error", and
    `read_text` a query for "read text", or a developer search engine is
    useless. So each identifier contributes both itself and its parts.
    """
    out = []
    for word in _WORD.findall(text or ""):
        lowered = word.lower()
        out.append(lowered)
        if "_" in word:
            out.extend(p for p in lowered.split("_") if p)
        parts = _CAMEL.findall(word)
        if len(parts) > 1:
            out.extend(p.lower() for p in parts)
    return out


# --- extraction -------------------------------------------------------------

def _signature(node):
    """Render a def's parameter list without importing the module."""
    args = node.args
    pieces = []

    def render(arg, default=None):
        text = arg.arg
        if arg.annotation is not None:
            try:
                text += ": " + ast.unparse(arg.annotation)
            except Exception:
                pass
        if default is not None:
            try:
                text += "=" + ast.unparse(default)
            except Exception:
                text += "=..."
        return text

    positional = list(getattr(args, "posonlyargs", [])) + list(args.args)
    padding = [None] * (len(positional) - len(args.defaults))
    for arg, default in zip(positional, padding + list(args.defaults)):
        pieces.append(render(arg, default))
    if args.vararg:
        pieces.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        pieces.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        pieces.append(render(arg, default))
    if args.kwarg:
        pieces.append("**" + args.kwarg.arg)

    text = "(%s)" % ", ".join(pieces)
    if node.returns is not None:
        try:
            text += " -> " + ast.unparse(node.returns)
        except Exception:
            pass
    return text


def _doc(node):
    text = ast.get_docstring(node, clean=True) or ""
    text = " ".join(text.split())
    return text[:DOC_CHARS]


def extract(source, path, module):
    """Symbols worth indexing from one file.

    Python is parsed with `ast` rather than imported, so indexing a package
    with side effects at import time — and there are many — cannot execute
    anything. Other languages go through langs.py, which matches declaration
    forms with regexes: good enough to find a symbol, never used to edit one.
    """
    if not path.endswith((".py", ".pyw", ".pyi")):
        from . import langs
        if langs.language_for(path):
            return langs.extract(source, path, module)
        return []

    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError, RecursionError):
        return []

    found = []

    def add(kind, name, signature, doc, lineno):
        found.append({"k": kind, "n": name, "s": signature,
                      "d": doc, "l": lineno})

    module_doc = _doc(tree)
    if module_doc:
        add("module", module, "", module_doc, 1)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            add("function", "%s.%s" % (module, node.name),
                _signature(node), _doc(node), node.lineno)
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("_"):
                continue
            bases = []
            for base in node.bases:
                try:
                    bases.append(ast.unparse(base))
                except Exception:
                    pass
            add("class", "%s.%s" % (module, node.name),
                "(%s)" % ", ".join(bases) if bases else "",
                _doc(node), node.lineno)
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if sub.name.startswith("_") and sub.name != "__init__":
                        continue
                    add("method", "%s.%s.%s" % (module, node.name, sub.name),
                        _signature(sub), _doc(sub), sub.lineno)
    return found


def _module_name(path, root):
    rel = os.path.relpath(path, root)
    rel = os.path.splitext(rel)[0]
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) if parts else os.path.basename(root)


def _LANG_EXTS_KNOWN(name):
    from . import langs
    return langs.language_for(name) is not None


def _walk(root):
    from .tools import long_safe, short_form

    # Forced, not length-checked: a short root that descends past the limit
    # is exactly the case that fails, and by then it is too late to add.
    for base, dirs, names in os.walk(long_safe(root, force=True)):
        dirs[:] = [d for d in dirs
                   if d not in SKIP_DIRS and d.lower() not in SKIP_PARTS]
        for name in names:
            if name.endswith(".py") or _LANG_EXTS_KNOWN(name):
                # Yield the ordinary form; module names and relative paths are
                # computed from it, and long_safe puts the prefix back to open.
                yield short_form(os.path.join(base, name))


# --- what this project actually uses ----------------------------------------

def project_imports(project_root, cap=4000):
    """Top-level package names imported anywhere in this checkout.

    This is the whole point of proximity: the same query should rank
    differently in a project that imports `requests` than in one that does
    not, because the useful answer genuinely is different.
    """
    names = set()
    seen = 0
    for path in _walk(project_root):
        seen += 1
        if seen > cap:
            break
        try:
            with open(path, "rb") as fh:
                blob = capped.read(fh, MAX_FILE_BYTES)[:MAX_FILE_BYTES]
            tree = ast.parse(blob.decode("utf-8", "replace"), filename=path)
        except (OSError, SyntaxError, ValueError, RecursionError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    names.add(node.module.split(".")[0])
    return names


def _roots(project_root, imported, scope="project"):
    """(label, path) pairs to index, nearest first.

    With the default scope, site-packages contributes only the distributions
    this project actually imports. Indexing all of it cost 308 seconds, 190 MB
    and nine seconds to load, to make searchable a tier of symbols the ranking
    experiment showed to be the least useful of the four. Scope "all" keeps the
    old behaviour for anyone who wants to search the whole machine.
    """
    out = [("project", os.path.abspath(project_root))]
    stdlib = os.path.dirname(os.__file__)
    site = sysconfig.get_paths().get("purelib")

    if site and os.path.isdir(site):
        if scope == "all":
            out.append(("installed", site))
        else:
            try:
                entries = sorted(os.listdir(site))
            except OSError:
                entries = []
            for name in entries:
                base = name.split("-")[0].split(".")[0]
                if base not in imported:
                    continue
                full = os.path.join(site, name)
                if os.path.isdir(full) or name.endswith(".py"):
                    out.append(("installed", full))
    if os.path.isdir(stdlib):
        out.append(("stdlib", stdlib))
    return out


# --- the index --------------------------------------------------------------

class Index:
    def __init__(self):
        self.docs = []            # list of dicts
        self.postings = {}        # term -> [(doc_id, tf), ...]
        self.lengths = []         # token count per doc
        self.avg_length = 1.0
        self.built = 0.0
        self.project_root = ""
        self._hydration_cache = {}

    # -- construction ---------------------------------------------------

    def add(self, doc, tokens):
        doc_id = len(self.docs)
        self.docs.append(doc)
        counts = {}
        for token in tokens:
            counts[token] = counts.get(token, 0) + 1
        for token, freq in counts.items():
            self.postings.setdefault(token, []).append((doc_id, freq))
        self.lengths.append(max(1, len(tokens)))
        return doc_id

    def finalise(self):
        self.avg_length = (sum(self.lengths) / len(self.lengths)
                           if self.lengths else 1.0)
        self.built = time.time()

    # -- retrieval ------------------------------------------------------

    def bm25(self, query_tokens, k1=K1, b=B, cap=400):
        """Classic BM25. Returns {doc_id: score}."""
        total = len(self.docs)
        if not total:
            return {}
        scores = {}
        for token in set(query_tokens):
            posting = self.postings.get(token)
            if not posting:
                continue
            # A term in almost every document carries no information, and its
            # posting list is the expensive one to walk. The cut is a fraction,
            # so it only means anything once there are enough documents for the
            # fraction to be a statistic: on a nine-document index every term
            # exceeded it and every query returned nothing.
            if total >= MIN_DOCS_FOR_STOPWORD_CUT and len(posting) > total * 0.35:
                continue
            idf = math.log(1 + (total - len(posting) + 0.5) / (len(posting) + 0.5))
            for doc_id, freq in posting:
                length = self.lengths[doc_id]
                norm = freq * (k1 + 1) / (
                    freq + k1 * (1 - b + b * length / self.avg_length))
                scores[doc_id] = scores.get(doc_id, 0.0) + idf * norm
        if len(scores) > cap:
            top = sorted(scores.items(), key=lambda kv: -kv[1])[:cap]
            scores = dict(top)
        return scores

    def search(self, query, limit=8, kind=None,
               proximity=DEFAULT_PROXIMITY, name_weight=DEFAULT_NAME,
               signature_weight=DEFAULT_SIGNATURE):
        """Ranked results.

        The three re-ranking signals are separately weighted, and each one has
        to earn its keep on bench/search_eval.py. They were originally behind a
        single on/off flag, which made the first ablation meaningless: turning
        "proximity" off also turned off two unrelated bonuses, so a collapse in
        the numbers said nothing about which of the three caused it.

        Setting all three to 0.0 gives plain BM25.
        """
        tokens = tokenize(query)
        if not tokens:
            return []
        query_words = set(tokens)
        scored = []

        for doc_id, base in self.bm25(tokens).items():
            doc = self.docs[doc_id]
            if kind and doc["k"] != kind:
                continue
            score = base
            if proximity:
                weight = PROXIMITY_WEIGHT.get(doc.get("near", NEAR_INSTALLED), 1.0)
                score *= 1.0 + (weight - 1.0) * proximity
            if name_weight:
                score *= 1.0 + name_weight * _name_bonus(doc["n"], query_words)
            if signature_weight:
                score *= 1.0 + signature_weight * _signature_bonus(
                    doc.get("s", ""), query_words)
            scored.append((score, doc_id))

        scored.sort(key=lambda item: (-item[0], item[1]))

        out = []
        for score, doc_id in scored[:limit]:
            doc = self.docs[doc_id]
            out.append(dict(doc, score=round(score, 4),
                            coverage=self.coverage(doc_id, query_words)))
        return out

    def coverage(self, doc_id, query_words):
        """Fraction of the query's terms this document actually contains.

        BM25 will happily return the best of a bad lot. Asked for "kubernetes
        ingress controller" against a corpus with none of it, it returned
        NimController and FilterVisibilityController -- one term in three,
        ranked confidently. Coverage is what separates "this is the answer"
        from "this is the closest thing here", and the caller needs to know
        which it is holding.
        """
        if not query_words:
            return 0.0
        present = 0
        for token in query_words:
            posting = self.postings.get(token)
            if posting and any(d == doc_id for d, _ in posting):
                present += 1
        return round(present / len(query_words), 3)

    # -- hydration ------------------------------------------------------

    def hydrate(self, doc, cache=None):
        """Fill in signature and docstring by reading the source file.

        The packed index stores a file and a line, not the text. The text is
        already on disk; copying it into the index cost 1.15 MB to save a read
        that takes a fraction of a millisecond, and only ever for the handful
        of symbols a query actually returns.
        """
        if doc.get("s") is not None and doc.get("d") is not None:
            return doc
        table = cache if cache is not None else self._hydration_cache
        path = doc.get("p") or ""
        symbols = table.get(path)
        if symbols is None:
            symbols = {}
            try:
                with open(path, "rb") as fh:
                    source = capped.read(fh, MAX_FILE_BYTES)[:MAX_FILE_BYTES].decode("utf-8", "replace")
                module = doc["n"].rsplit(".", 1)[0]
                for item in extract(source, path, module.split(".")[0]):
                    symbols[item["l"]] = (item["s"], item["d"])
            except (OSError, KeyError):
                symbols = {}
            if len(table) > 400:
                table.clear()
            table[path] = symbols
        signature, docstring = symbols.get(doc.get("l", 1), ("", ""))
        doc["s"] = signature
        doc["d"] = docstring
        return doc

    # -- persistence ----------------------------------------------------

    def save(self, path):
        from . import packed
        return packed.dump(self, path)

    @classmethod
    def load(cls, path):
        from . import packed
        return packed.load(path, cls)


def _name_bonus(name, query_words):
    """Reward a symbol the query actually names.

    Only a whole-identifier match counts. An earlier version also gave partial
    credit for each overlapping word, which was catastrophic: on queries that
    do not name the symbol -- the majority -- it fired on almost everything and
    took recall@1 from 0.653 to 0.247. "The user typed this exact name" is a
    strong signal; "one word of this name appears somewhere" is noise.
    """
    tail = name.rsplit(".", 1)[-1].lower()
    if tail in query_words:
        return 1.4
    parts = set(tokenize(tail))
    if len(parts) > 1 and parts <= query_words:
        return 0.6
    return 0.0


def _signature_bonus(signature, query_words):
    """Reward a signature whose parameters match the query.

    Kept for the ablation and switched off by default. It looked obviously
    right -- matching the installed signature ought to mean the answer fits
    this machine -- and it lost accuracy in every condition measured, because
    parameter names are short, generic and shared across thousands of symbols.
    """
    if not signature:
        return 0.0
    params = set(tokenize(signature))
    overlap = len(params & query_words)
    return min(0.45, 0.15 * overlap)


# --- building ---------------------------------------------------------------

def build(project_root, progress=None, file_cap=40000, scope="project"):
    """Index this project, the packages it imports, and the standard library."""
    from concurrent.futures import ThreadPoolExecutor

    index = Index()
    index.project_root = os.path.abspath(project_root)
    imported = project_imports(project_root)
    seen_files = set()
    total = 0

    for label, root in _roots(project_root, imported, scope):
        paths = []
        for path in _walk(root):
            real = os.path.normcase(os.path.abspath(path))
            if real in seen_files:
                continue
            seen_files.add(real)
            paths.append(path)
            if len(paths) + total > file_cap:
                break
        if not paths:
            continue

        # Reading dominates and is I/O bound: 15 ms a file serially, 0.25 ms
        # across sixteen threads. Parsing is 2 ms and holds the GIL, so it
        # stays on this thread.
        def read(path):
            from .tools import long_safe

            try:
                with open(long_safe(path), "rb") as fh:
                    return path, capped.read(fh, MAX_FILE_BYTES)[:MAX_FILE_BYTES]
            except OSError:
                return path, None

        with ThreadPoolExecutor(max_workers=READ_THREADS) as pool:
            for path, blob in pool.map(read, paths):
                if blob is None:
                    continue
                module = _module_name(
                    path, root if label != "installed" else os.path.dirname(root)
                    if os.path.isdir(root) and root != sysconfig.get_paths().get("purelib")
                    else root)
                if not module:
                    continue
                near = _distance(label, module, imported)
                for item in extract(blob.decode("utf-8", "replace"), path, module):
                    item["p"] = path
                    item["near"] = near
                    index.add(item, tokenize(
                        item["n"] + " " + item["s"] + " " + item["d"]))
                total += 1
                if progress and total % 2000 == 0:
                    progress(total, len(index.docs))

    index.finalise()
    return index


def _distance(label, module, imported):
    if label == "project":
        return NEAR_PROJECT
    top = module.split(".")[0]
    if top in imported:
        return NEAR_IMPORTED
    if label == "stdlib":
        return NEAR_STDLIB
    return NEAR_INSTALLED


def index_path(project_root):
    """Per-project index file, so proximity is per-project too."""
    import hashlib
    key = hashlib.sha1(os.path.abspath(project_root).encode("utf-8")).hexdigest()[:16]
    return os.path.join(INDEX_DIR, key + ".idx")


def prune_stale(keep=12):
    """Drop indexes that no loader will ever accept again.

    A format change makes every older file unreadable, and the loader simply
    rebuilds. Without this they sit in ~/.ajna/index forever -- three files of
    the previous JSON format, 5.3 MB each, were still there after the switch.
    """
    from . import packed

    try:
        names = os.listdir(INDEX_DIR)
    except OSError:
        return 0

    removed = 0
    survivors = []
    for name in names:
        path = os.path.join(INDEX_DIR, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as fh:
                head = fh.read(len(packed.MAGIC))
        except OSError:
            continue
        if head != packed.MAGIC:
            try:
                os.remove(path)
                removed += 1
            except OSError:
                pass
        else:
            survivors.append(path)

    if len(survivors) > keep:
        survivors.sort(key=lambda p: os.path.getmtime(p))
        for path in survivors[:len(survivors) - keep]:
            try:
                os.remove(path)
                removed += 1
            except OSError:
                pass
    return removed


def load_or_build(project_root, max_age_days=14, progress=None, force=False,
                  scope="project"):
    """Return (index, was_built)."""
    path = index_path(project_root)
    if not force:
        index = Index.load(path)
        if index is not None:
            age = (time.time() - index.built) / 86400.0
            if age <= max_age_days:
                return index, False
    index = build(project_root, progress=progress, scope=scope)
    try:
        index.save(path)
    except OSError:
        pass
    return index, True
