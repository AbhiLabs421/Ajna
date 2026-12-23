"""Which re-ranking signal actually helps, and how much of it?

Three signals sit on top of BM25 and they are measured one at a time, because
the first attempt gated all three behind one flag and the resulting collapse
could not be attributed to any of them.

  proximity  — distance from the code being written (project > imported >
               stdlib > merely installed)
  name       — the symbol's own name matching the query
  signature  — the symbol's parameters matching the query

Two query distributions, because they are different tasks:

  uniform  — the answer is any symbol in the corpus, mostly site-packages.
  local    — the answer is in this project or a package it imports, which is
             what an agent actually asks about.

Both generators strip the answer's own identifier out of the query, so the
`name` signal is being measured on the hard case where the user did not name
what they wanted. A separate run with `--named` puts the name back.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ajna import index as idx                    # noqa: E402
from search_eval import evaluate, make_queries   # noqa: E402

_BY_NAME = {}


def _find(index, name):
    if not _BY_NAME:
        for i, d in enumerate(index.docs):
            _BY_NAME.setdefault(d["n"], i)
    return _BY_NAME.get(name)


def local_queries(index, count, seed=11):
    near = {i for i, d in enumerate(index.docs)
            if d.get("near", 3) <= idx.NEAR_IMPORTED}
    return make_queries(index, count, seed, restrict=near)


def with_names(queries):
    """Put the identifier back, as a user who knows what they want would."""
    return [(answer.rsplit(".", 1)[-1] + " " + query, answer)
            for query, answer in queries]


def row(label, index, queries, **weights):
    scores = evaluate(index, queries, **weights)
    return "  %-34s r@1 %.3f  r@5 %.3f  MRR %.3f" % (
        label, scores["recall@1"], scores["recall@5"], scores["mrr"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=200)
    parser.add_argument("--named", action="store_true",
                        help="queries that include the symbol's own name")
    args = parser.parse_args()

    index = idx.Index.load(idx.index_path("."))
    if index is None:
        print("no index — build one first")
        return 2

    uniform = make_queries(index, args.n, seed=7)
    local = local_queries(index, max(30, args.n // 4), seed=11)
    if args.named:
        uniform, local = with_names(uniform), with_names(local)

    for title, queries in (("uniform (answer anywhere)", uniform),
                           ("local (project + imports)", local)):
        if not queries:
            continue
        print("=" * 74)
        print("%s — %d queries%s"
              % (title, len(queries), ", name included" if args.named else ""))
        print("=" * 74)
        off = dict(proximity=0.0, name_weight=0.0, signature_weight=0.0)
        print(row("BM25 alone", index, queries, **off))
        print(row("+ name only", index, queries,
                  **dict(off, name_weight=1.0)))
        print(row("+ signature only", index, queries,
                  **dict(off, signature_weight=1.0)))
        for strength in (0.25, 0.5, 1.0):
            print(row("+ proximity only (%.2f)" % strength, index, queries,
                      **dict(off, proximity=strength)))
        print(row("all three", index, queries,
                  proximity=1.0, name_weight=1.0, signature_weight=1.0))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
