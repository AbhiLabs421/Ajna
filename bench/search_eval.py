"""Retrieval evaluation for the local index.

Queries are generated from ground truth rather than written by hand, so the
set cannot be tuned against by accident. For a symbol with a docstring, the
docstring's first sentence becomes the query and the symbol is the one correct
answer. The symbol's own name is stripped out of the query, otherwise the task
degenerates into string matching.

Reported: recall@1, recall@5, recall@10 and MRR. Run it before and after any
change to the ranking, and keep the change only if the numbers move.

    python bench/search_eval.py                 default settings
    python bench/search_eval.py --ablate        with and without proximity
    python bench/search_eval.py --n 400
"""

import argparse
import os
import random
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import index as idx     # noqa: E402

STOP = {
    "the", "a", "an", "of", "to", "in", "for", "and", "or", "is", "are", "be",
    "this", "that", "it", "if", "on", "as", "by", "with", "from", "at", "not",
    "return", "returns", "given", "use", "used", "using", "will", "can", "may",
}


def make_queries(index, count, seed=7, restrict=None):
    """(query, correct symbol name) pairs drawn from docstrings.

    `restrict` limits the answers to a set of doc ids, which is how the local
    distribution is sampled. Filtering a uniform sample afterwards does not
    work: symbols near the project are a fraction of a percent of the corpus,
    so a thousand draws yielded eight usable queries.
    """
    rng = random.Random(seed)
    candidates = []
    for doc_id, doc in enumerate(index.docs):
        if restrict is not None and doc_id not in restrict:
            continue
        if doc["k"] == "module":
            continue
        candidates.append(doc_id)

    rng.shuffle(candidates)
    queries = []
    for doc_id in candidates:
        # The packed index stores a file and a line, not the text, so the
        # docstring a query is built from has to be read back first.
        doc = index.hydrate(index.docs[doc_id])
        if len(doc.get("d") or "") < 40:
            continue
        sentence = re.split(r"(?<=[.!?])\s", doc["d"])[0]
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9_]*", sentence)
                 if w.lower() not in STOP]

        # Remove any word that is part of the answer's own name, so the query
        # cannot be solved by copying the identifier.
        forbidden = set(idx.tokenize(doc["n"]))
        words = [w for w in words if w.lower() not in forbidden]
        if len(words) < 4:
            continue
        queries.append((" ".join(words[:12]), doc["n"]))
        if len(queries) >= count:
            break
    return queries


def evaluate(index, queries, limit=10, **weights):
    hits = {1: 0, 5: 0, 10: 0}
    reciprocal = 0.0
    elapsed = 0.0

    for query, answer in queries:
        started = time.time()
        results = index.search(query, limit=limit, **weights)
        elapsed += time.time() - started
        rank = None
        for position, row in enumerate(results, 1):
            if row["n"] == answer:
                rank = position
                break
        if rank is None:
            continue
        reciprocal += 1.0 / rank
        for cutoff in (1, 5, 10):
            if rank <= cutoff:
                hits[cutoff] += 1

    total = len(queries) or 1
    return {
        "recall@1": hits[1] / total,
        "recall@5": hits[5] / total,
        "recall@10": hits[10] / total,
        "mrr": reciprocal / total,
        "ms": 1000 * elapsed / total,
    }


def show(label, scores):
    print("  %-22s r@1 %.3f   r@5 %.3f   r@10 %.3f   MRR %.3f   %.0f ms/query"
          % (label, scores["recall@1"], scores["recall@5"],
             scores["recall@10"], scores["mrr"], scores["ms"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=300)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--ablate", action="store_true",
                        help="also score with proximity switched off")
    parser.add_argument("--root", default=".")
    args = parser.parse_args()

    path = idx.index_path(args.root)
    index = idx.Index.load(path)
    if index is None:
        print("no index at %s — build one first" % path)
        return 2

    queries = make_queries(index, args.n, args.seed)
    print("=" * 78)
    print("search eval — %d queries over %d symbols"
          % (len(queries), len(index.docs)))
    print("=" * 78)

    if args.ablate:
        show("BM25 alone", evaluate(index, queries, proximity=0.0,
                                    name_weight=0.0, signature_weight=0.0))
    show("full ranking", evaluate(index, queries))
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
