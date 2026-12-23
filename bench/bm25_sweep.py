"""Sweep the two BM25 constants, because they were never measured here.

`k1` and `b` have sat at 1.5 and 0.75 since the index was written. Those are
the textbook defaults, chosen for prose — news articles, web pages — and
there is no reason a corpus of function docstrings should want the same ones.
Docstrings are short, wildly uneven in length, and full of repeated
identifiers, which is precisely the situation `b` exists to control.

The failure that prompted this: a query taken from
`logging.config.fileConfig` -- "Read configuration ConfigParser format" --
returns `idlelib.config.IdleConfParser` first. The right answer is indexed
and ranks first for its own name, so nothing is missing. It loses on length
normalisation: the wrong answer is a shorter document, and at b=0.75 that is
worth more than being right.

Whether lowering `b` helps overall is a different question from whether it
fixes that one query, and only the sweep answers it. A change that repairs
the example you were staring at and costs a point of recall everywhere else
is the most common way ranking work goes wrong.

    python bench/bm25_sweep.py
    python bench/bm25_sweep.py --n 500
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import index as idx                                   # noqa: E402
from search_eval import make_queries                            # noqa: E402

GREEN = "\033[32m"
GREY = "\033[90m"
BOLD = "\033[1m"
OFF = "\033[0m"


def score(index, queries, k1, b):
    """recall@1, recall@5, MRR at one setting."""
    at1 = at5 = 0
    reciprocal = 0.0
    for query, answer in queries:
        tokens = idx.tokenize(query)
        scores = index.bm25(tokens, k1=k1, b=b)
        top = sorted(scores.items(), key=lambda kv: -kv[1])[:10]
        names = [index.docs[doc_id]["n"] for doc_id, _s in top]
        rank = None
        for position, name in enumerate(names, 1):
            if name == answer:
                rank = position
                break
        if rank:
            reciprocal += 1.0 / rank
            if rank == 1:
                at1 += 1
            if rank <= 5:
                at5 += 1
    n = float(len(queries))
    return at1 / n, at5 / n, reciprocal / n


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=300)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--root", default=os.getcwd())
    args = parser.parse_args()

    index = idx.Index.load(idx.index_path(args.root))
    if index is None:
        print("no index for %s - run a search once to build it" % args.root)
        return 2
    queries = make_queries(index, args.n, args.seed)

    print("=" * 78)
    print("  %sBM25 sweep%s - %d queries over %d symbols"
          % (BOLD, OFF, len(queries), len(index.docs)))
    print("  %sb controls length normalisation: 0 ignores document length "
          "entirely,%s" % (GREY, OFF))
    print("  %s1 divides it out completely. The default 0.75 comes from "
          "prose.%s" % (GREY, OFF))
    print("=" * 78)
    print("  %-6s %-6s %8s %8s %8s %8s" %
          ("k1", "b", "r@1", "r@5", "MRR", "time"))
    print("-" * 78)

    best = None
    rows = []
    for k1 in (0.9, 1.2, 1.5, 2.0):
        for b in (0.0, 0.25, 0.5, 0.75, 1.0):
            started = time.time()
            at1, at5, mrr = score(index, queries, k1, b)
            elapsed = time.time() - started
            rows.append((mrr, at1, k1, b))
            marker = ""
            if best is None or mrr > best[0]:
                best = (mrr, at1, k1, b)
                marker = " <-"
            print("  %-6.1f %-6.2f %8.3f %8.3f %8.3f %7.1fs%s"
                  % (k1, b, at1, at5, mrr, elapsed, marker))

    print("-" * 78)
    default = [r for r in rows if r[2] == 1.5 and r[3] == 0.75][0]
    print("  current  k1=1.5 b=0.75   r@1 %.3f  MRR %.3f"
          % (default[1], default[0]))
    print("  %sbest%s     k1=%.1f b=%.2f   r@1 %.3f  MRR %.3f"
          % (GREEN, OFF, best[2], best[3], best[1], best[0]))
    gain = best[0] - default[0]
    print()
    if gain < 0.005:
        print("  %sThe defaults are already at the top. Change nothing.%s"
              % (GREY, OFF))
    else:
        print("  MRR gain %+.3f, recall@1 %+.3f. Worth taking only if it "
              "holds" % (gain, best[1] - default[1]))
        print("  on a second sample -- rerun with --n %d before touching the "
              "index." % (args.n * 2))
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
