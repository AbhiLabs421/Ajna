"""Test cases from a requirements document (see ajna/testcases.py)."""

import os

from . import Result, register
from .. import ui


@register(
    "testcases",
    """Write software test cases from a requirements document (BRS, SRS, FRS, user stories) into an Excel file, or a blank BRS to fill in.

    actions:
      make   read `source` (.docx, .pdf, .md, .txt, .xlsx), write test cases to
             `path` (.xlsx). With `template`, the company's own .xlsx is filled
             and keeps its design. Reports which requirements have no case.
      brs    write a blank BRS document with sample rows to `path` (.docx)
    """,
    {
        "action": {"type": "string", "enum": ["make", "brs"], "description": "Default: make."},
        "path": {"type": "string", "description": "The file to create. It must not exist yet."},
        "source": {"type": "string", "description": "For make: the requirements document."},
        "template": {"type": "string", "description": "For make: an .xlsx whose test case table is to be filled."},
    },
    required=["path"],
    concurrent=False,
    mutating=True,
    summary=lambda a: "testcases %s -> %s" % (a.get("source") or a.get("action") or "", a.get("path", "?")),
)
def testcases_tool(ctx, path, action=None, source=None, template=None):
    from .. import office, testcases
    from ..provider import Client
    target = ctx.resolve(path)
    wanted = ".docx" if action == "brs" else ".xlsx"
    if not target.lower().endswith(wanted):
        return Result.fail("path has to end in " + wanted)
    if os.path.exists(target):
        return Result.fail("%s exists already and was left alone; give another name" % ctx.rel(target))
    if action != "brs":
        if not source:
            return Result.fail("make needs `source`, the requirements document")
        source = ctx.resolve(source)
        template = ctx.resolve(template) if template else None
        for needed in (source, template):
            if needed and not os.path.isfile(needed):
                return Result.fail("%s does not exist" % ctx.rel(needed))
    if ctx.permit and not ctx.permit("write", ctx.rel(target)):
        return Result.fail("user declined writing " + ctx.rel(target))
    try:
        if action == "brs":
            testcases.new_brs(target)
            return Result("Wrote %s, a BRS with sample rows to replace." % ctx.rel(target))
        client = Client(ctx.cfg)
        client.on_wait = lambda s: ui.note("the provider's limit per minute is used up; waiting %d s" % max(1, round(s)))
        cases, cover, notes = testcases.make(
            source, target, lambda m: client.complete(m, max_tokens=4000), template)
    except (office.OfficeError, OSError, ValueError) as exc:
        return Result.fail(str(exc))
    if not cases:
        return Result.fail("no test cases were written. " + "; ".join(notes))
    return Result("Wrote %s: %s\n%s" % (ctx.rel(target), testcases.summary(cases, cover), "\n".join(notes)),
                  display=ui.c("  " + testcases.summary(cases, cover).splitlines()[0], "grey"))
