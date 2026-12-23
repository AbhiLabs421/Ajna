"""Show which parts of a codebase are defended, and which are not.

Every project has code you can change without fear and code where you are
working in the dark, and the difference is invisible until something breaks.
It is not complexity and it is not size. It is this: **how much depends on
this file, and how many tests would notice if it broke.**

So the map has two axes and no more:

  reach     how many other modules import this one, transitively. A file
            with forty dependents is not more complicated than one with
            two -- it is more dangerous, because a mistake in it travels.

  guard     how many test modules are in its blast radius. Not coverage of
            lines: coverage of *consequence*. A file can be exercised by a
            hundred assertions that all pass whatever it does.

Reach high and guard low is the only combination that should frighten you,
and it is the one nothing in an ordinary toolchain shows.

The picture is a claim, not decoration, and it is falsifiable: a module this
calls undefended should let a deliberately broken function survive its
tests, and a defended one should not. `bench/impact_eval.py` breaks functions
on purpose and reports exactly that, so the colours can be checked against
what actually happens rather than believed.
"""

import ast
import os

from . import impact

# Reach is heavily skewed -- a handful of modules are imported by everything
# and most by nothing -- so the bands are set by rank, not by value. Fixed
# thresholds would paint one project entirely red and another entirely green.
BANDS = 5

BLOCKS = " ▁▂▃▄▅▆▇█"


class Module:
    __slots__ = ("name", "path", "reach", "guard", "lines", "risk")

    def __init__(self, name, path):
        self.name = name
        self.path = path
        self.reach = 0
        self.guard = 0
        self.lines = 0
        self.risk = 0.0

    @property
    def short(self):
        return self.name.split(".", 1)[-1] if "." in self.name else self.name


def is_a_bare_reexport(path):
    """True for an `__init__.py` that only imports and documents.

    `ajna.imaging` and `ajna.imaging.png` are one row's worth of information
    when the package body does nothing of its own, and showing both makes the
    map look busier than the project is.
    """
    if os.path.basename(path) != "__init__.py":
        return False
    try:
        with open(path, "rb") as fh:
            source = fh.read().decode("utf-8", "replace")
    except OSError:
        return False
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Expr) and \
                isinstance(getattr(node, "value", None), ast.Constant) and \
                isinstance(node.value.value, str):
            continue                          # the module docstring
        return False
    return True


def survey(root, package=None):
    """Reach, guard and risk for every module in the project.

    `package` limits the survey to one top-level name, which is almost always
    what a caller wants: a project's own code, not its tests and not whatever
    else happens to live in the tree.
    """
    graph = impact.Graph(root).scan()
    modules = []
    for name, path in sorted(graph.modules.items()):
        if name in graph.tests:
            continue
        if package and not name.startswith(package):
            continue
        if is_a_bare_reexport(path):
            continue
        module = Module(name, path)
        # dependents() includes the module itself; reach is what it can break
        # *elsewhere*, so it does not count.
        #
        # `direct_only` matters more than it looks. The full graph counts an
        # import written inside a function, which is correct for "what might
        # break" and useless for a picture: one registry that imports every
        # tool inside `load()` made seven unrelated modules all report a reach
        # of 52 to 58 out of 68, and the map went flat. On module-level edges
        # the same modules read 0, 1, 7, 17 and 37, which is a map.
        # Test modules are excluded from reach on purpose. A test depending
        # on this file is not "how far a mistake travels" -- it is exactly
        # what `guard` measures, and counting it in both makes a well-tested
        # module look dangerous for being well tested.
        reached = graph.dependents(name, direct_only=True)
        module.reach = len([r for r in reached
                            if r != name and r not in graph.tests])
        tests, reason = graph.tests_for([os.path.relpath(path, graph.root)])
        module.guard = 0 if reason else len(tests)
        try:
            with open(path, "rb") as fh:
                module.lines = fh.read().count(b"\n") + 1
        except OSError:
            module.lines = 0
        modules.append(module)

    _score(modules)
    return modules, graph


def _score(modules):
    """Risk, on a scale where only the ordering is claimed.

    A ratio of reach to guard is the obvious formula and it is wrong at both
    ends: it makes a module nothing imports look perfectly safe when it is
    merely irrelevant, and it divides by zero on the exact case that matters
    most. So reach is ranked, guard is ranked, and risk is the gap between
    the two ranks -- which says only "this is further out on reach than it is
    on guard", and that is all the data supports.
    """
    if not modules:
        return
    reach_rank = _ranks([m.reach for m in modules])
    guard_rank = _ranks([m.guard for m in modules])
    for module in modules:
        module.risk = reach_rank[module.reach] - guard_rank[module.guard]


def _ranks(values):
    """value -> position in [0, 1], with ties sharing one position.

    Ties are the whole difficulty. Twenty-one modules sit at the same guard
    count here, and giving them twenty-one consecutive ranks spreads them
    across the entire defence scale on no evidence at all -- which painted a
    module with the *highest* guard in the project red, because it happened
    to land at the bottom of its own tie group.
    """
    unique = sorted(set(values))
    if len(unique) <= 1:
        return {value: 0.5 for value in unique}
    span = float(len(unique) - 1)
    return {value: i / span for i, value in enumerate(unique)}


def band(value, low, high):
    """Which of BANDS bins `value` falls in."""
    if high <= low:
        return 0
    step = (high - low) / float(BANDS)
    for i in range(BANDS - 1, -1, -1):
        if value >= low + step * i:
            return i
    return 0


def bar(value, most, width=10):
    """A block bar, one column per unit, sub-character resolution at the end."""
    if most <= 0:
        return " " * width
    filled = value * float(width) / most
    whole = int(filled)
    out = "█" * min(whole, width)
    if whole < width:
        fraction = filled - whole
        out += BLOCKS[int(fraction * 8)]
        out += " " * (width - len(out))
    return out[:width]


# --- rendering --------------------------------------------------------------

def render(modules, width=None, limit=None, colour=True):
    """The map, as lines of text.

    Two bars per module growing toward each other from the name in the
    middle: reach to the left, guard to the right. A balanced module is a
    symmetrical row and reads as nothing at all, which is the point -- the
    eye is being asked to find asymmetry, which it does without being told
    what the numbers mean.

    Sorted by risk, so the rows worth worrying about are at the top and the
    shape of the list itself is the summary.
    """
    from . import ui

    if not modules:
        return ["  nothing to map"]

    modules = sorted(modules, key=lambda m: -m.risk)
    # Scale against the whole project, not against whatever `limit` kept.
    # Otherwise trimming the list silently rescales every bar and the same
    # module looks twice as dangerous in a shorter view than a longer one.
    most_reach = max(m.reach for m in modules) or 1
    most_guard = max(m.guard for m in modules) or 1
    if limit:
        modules = modules[:limit]

    name_width = min(24, max(len(m.short) for m in modules) + 1)
    bar_width = 18
    if width:
        bar_width = max(6, (width - name_width - 14) // 2)

    def paint(text, kind):
        return ui.c(text, kind) if colour else text

    lines = []
    header = "%s %s %s" % (
        "reach".rjust(bar_width),
        "".center(name_width),
        "guard".ljust(bar_width))
    lines.append("  " + paint(header, "grey"))

    for module in modules:
        left = bar(module.reach, most_reach, bar_width)[::-1]
        right = bar(module.guard, most_guard, bar_width)

        if module.risk > 0.25:
            tone, mark = "bred", "!"
        elif module.risk > 0.10:
            tone, mark = "byellow", " "
        elif module.risk < -0.10:
            tone, mark = "bgreen", " "
        else:
            tone, mark = "grey", " "

        lines.append("  %s %s%s %s  %s" % (
            paint(left, tone),
            paint(module.short.center(name_width), tone),
            mark,
            paint(right, "bgreen" if module.guard else "bred"),
            paint("%d/%d" % (module.reach, module.guard), "grey")))

    undefended = [m for m in modules if m.guard == 0 and m.reach > 0]
    lines.append("")
    if undefended:
        lines.append("  " + paint(
            "%d module%s weight with no test in %s blast radius: %s"
            % (len(undefended),
               " carries" if len(undefended) == 1 else "s carry",
               "its" if len(undefended) == 1 else "their",
               ", ".join(m.short for m in undefended[:5])), "bred"))
    lines.append("  " + paint(
        "left bar = how far a mistake here travels.  "
        "right bar = how much would notice.", "grey"))
    return lines


def shockwave(root, target, colour=True):
    """What a change to one file reaches, in rings.

    A list of forty module names is not something anyone reads. The rings
    are: what imports it directly, what imports those, and so on -- so the
    shape shows at a glance whether a change is contained or whether it goes
    all the way out to everything.
    """
    from . import ui

    graph = impact.Graph(root).scan()
    module = impact._module_name(target, graph.root)
    if module is None or module not in graph.modules:
        return ["  %s is not a Python module in this project" % target]

    reverse = graph.importers()
    rings = []
    seen = {module}
    frontier = {module}
    while frontier:
        nxt = set()
        for current in frontier:
            for importer in reverse.get(current, ()):
                if importer not in seen:
                    seen.add(importer)
                    nxt.add(importer)
        if nxt:
            rings.append(sorted(nxt))
        frontier = nxt

    def paint(text, kind):
        return ui.c(text, kind) if colour else text

    tests, reason = graph.tests_for([os.path.relpath(
        graph.modules[module], graph.root)])

    lines = ["", "  " + paint(module, "bold")]
    if not rings:
        lines.append("  " + paint("nothing imports it; a change here is "
                                  "contained to this file", "bgreen"))
    for depth, ring in enumerate(rings, 1):
        guarded = [m for m in ring if m in graph.tests]
        plain = [m for m in ring if m not in graph.tests]
        lines.append("  %s%s %s" % (
            paint("  " * depth + "└─ ", "grey"),
            paint("%d" % len(ring), "bold"),
            paint("at depth %d" % depth, "grey")))
        if plain:
            lines.append("     " + "  " * depth
                         + paint(", ".join(m.split(".")[-1] for m in plain[:8])
                                 + (" ..." if len(plain) > 8 else ""), "grey"))
        if guarded:
            lines.append("     " + "  " * depth
                         + paint("%d test module%s" % (
                             len(guarded), "" if len(guarded) == 1 else "s"),
                             "bgreen"))

    lines.append("")
    if reason:
        lines.append("  " + paint("the whole suite: %s" % reason, "byellow"))
    elif tests:
        lines.append("  " + paint(
            "%d of %d test modules would notice a mistake here"
            % (len(tests), len(graph.tests)), "bgreen"))
    else:
        lines.append("  " + paint(
            "no test would notice a mistake here", "bred"))
    return lines
