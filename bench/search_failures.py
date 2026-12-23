"""Look at the queries retrieval gets wrong, instead of reporting the average.

`search_eval.py` says recall@1 is 0.83. That number is only useful if you
know what the other 17% look like, and there are two very different things it
could be hiding:

  a genuinely ambiguous query, where several symbols are equally good answers
  and calling one of them "correct" is an artefact of how the set was built;

  a real retrieval failure, where the right answer was findable and something
  in the ranking put it below things that are plainly worse.

Only the second kind is worth fixing, and the difference is invisible in an
average. So this prints them, sorted by how badly they missed, with what came
back instead.

    python bench/search_failures.py
    python bench/search_failures.py --show 40
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ajna import index as idx                                   # noqa: E402
from search_eval import make_queries                            # noqa: E402

GREY = "\033[90m"
RED = "\033[31m"
YELLOW = "\033[33m"
GREEN = "\033[32m"
BOLD = "\033[1m"
OFF = "\033[0m"


def short(name, width=46):
    if len(name) <= width:
        return name
    return "..." + name[-(width - 3):]


def classify(query, answer, results):
    """Why did this one miss?

    The distinction that matters is whether the top hit is *wrong* or merely
    *different*. A query drawn from a docstring can describe a whole family
    of near-identical functions -- a package's `main`, a dozen `__init__`s,
    four overloads of `read` across sibling modules -- and in that case the
    ground truth is one arbitrary member of a set that any of which would
    have served the caller.
    """
    if not results:
        return "nothing came back"

    top = results[0]
    top_name = top.get("n", "")
    answer_leaf = answer.rsplit(".", 1)[-1]
    top_leaf = top_name.rsplit(".", 1)[-1]

    if top_leaf == answer_leaf:
        return "same name, different module"
    if answer.rsplit(".", 1)[0] == top_name.rsplit(".", 1)[0]:
        return "same module, sibling symbol"
    if len(query.split()) <= 4:
        return "query too short to disambiguate"
    return "unrelated hit ranked first"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=300)
    parser.add_argument("--show", type=int, default=25)
    parser.add_argument("--root", default=os.getcwd())
    args = parser.parse_args()

    index = idx.Index.load(idx.index_path(args.root))
    if index is None:
        print("no index for %s - run a search once to build it" % args.root)
        return 2
    queries = make_queries(index, args.n)

    misses = []
    for query, answer in queries:
        results = index.search(query, limit=10)
        rank = None
        for position, hit in enumerate(results, 1):
            if hit.get("n") == answer:
                rank = position
                break
        if rank != 1:
            misses.append((rank, query, answer, results))

    print("=" * 78)
    print("  %sretrieval misses%s  -  %d of %d queries did not rank first"
          % (BOLD, OFF, len(misses), len(queries)))
    print("=" * 78)

    reasons = {}
    for rank, query, answer, results in misses:
        reasons[classify(query, answer, results)] = \
            reasons.get(classify(query, answer, results), 0) + 1

    for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
        share = count * 100.0 / max(1, len(misses))
        print("  %-34s %4d  %4.0f%% of misses" % (reason, count, share))
    print("-" * 78)

    # Worst first: the ones that did not make the top ten at all.
    misses.sort(key=lambda m: (999 if m[0] is None else m[0]), reverse=True)
    for rank, query, answer, results in misses[:args.show]:
        place = "not in top 10" if rank is None else "rank %d" % rank
        colour = RED if rank is None else YELLOW
        print("  %s%-14s%s %s" % (colour, place, OFF, short(answer, 58)))
        print("    %squery:%s %s" % (GREY, OFF, query[:96]))
        if results:
            print("    %sgot  :%s %s" % (GREY, OFF, short(results[0].get("n", "?"), 58)))
        print()

    print("=" * 78)
    print("  %sread these before trying to raise the average.%s A miss that is"
          % (GREY, OFF))
    print("  %stwo names for the same thing is not a bug in the ranking.%s"
          % (GREY, OFF))
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
