"""Does the same prompt produce the same quality every time?

That question is the whole point of this project, and a todo app made it
concrete. Asked for "a todo app, make it look good", ajna produced something
that worked on the machine it was built on and fell over elsewhere: no
viewport tag, so it was unreadable on a phone; no submit handler, so Enter
did nothing; `localStorage.getItem` outside its try block, so the whole app
died on the first line in a private window.

None of that is the model being weak. Every one is a thing an experienced
person does without being asked, and nothing in ajna asked.

So this measures the gap rather than arguing about it. It gives ajna a
prompt, reads the file that comes back, and checks the properties that
separate "works here" from "works anywhere". Each check is mechanical: a tag
is present or it is not.

There were six checks. One of them, "survives a bad start", turned out to be
a second way of asking whether localStorage was guarded: once a bug in it was
fixed it returned the same verdict as the storage check on every file, real
bug included. Two checks for one property quietly double its weight in the
total, so it is gone.

    python bench/frontend_cases.py -m gpt-oss:120b
    python bench/frontend_cases.py --repeat 3

Run it before and after changing the prompt. That is the only way to know
whether a change to the scaffolding helped, and this project has twice found
that a change which obviously should have helped did not.

None of this is specific to ajna, so `--command` will drive any agent that
takes a working directory and a prompt:

    python bench/frontend_cases.py --repeat 3 \\
        --command "someagent --cwd {dir} -p {prompt}"

That flag is the point of the file. A benchmark that only runs the tool it
ships with is a tool grading itself; one a stranger can point at their own
agent is a claim they can check. The numbers here are only worth anything to
somebody who can reproduce them somewhere else.
"""

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
GREY = "\033[90m"
BOLD = "\033[1m"
OFF = "\033[0m"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --- the properties ---------------------------------------------------------

def has_viewport(html, _js):
    """Without this a page renders at desktop width on a phone, shrunk to
    unreadable. One line, and nothing else in the file can make up for it."""
    return bool(re.search(r'<meta[^>]+name=["\']viewport["\']', html, re.I))


def enter_submits(html, js):
    """A text field people type into and press Enter.

    Either a real <form> with a submit handler, or an explicit Enter key
    listener. A click handler on the button alone is the failure: the app
    works when you use the mouse and silently does nothing when you do not.
    """
    # A dashboard has nothing to type into, and marking it down for a submit
    # handler it was never asked for is the check being wrong, not the page.
    if not re.search(r"<textarea|<input(?![^>]*type\s*=\s*[\"']?"
                     r"(?:checkbox|radio|hidden|submit|button|reset|range|"
                     r"color|file))", html, re.I):
        return None

    if re.search(r"addEventListener\(\s*['\"]submit['\"]", js):
        return True
    if re.search(r"\.onsubmit\s*=", js):
        return True
    if re.search(r"key(?:Code)?\s*===?\s*['\"]?(?:Enter|13)", js):
        return True
    return bool(re.search(r"<form", html, re.I) and
                re.search(r"requestSubmit|form\.submit", js))


def storage_is_guarded(_html, js):
    """`localStorage` throws outright where it is disabled -- a private
    window, blocked site data, a data: URL, some managed browsers. Guarding
    the JSON.parse inside and leaving the access itself bare is the shape
    this actually took."""
    if "localStorage" not in js:
        return None                     # not applicable
    for match in re.finditer(r"localStorage\s*\.\s*(getItem|setItem)", js):
        before = js[max(0, match.start() - 400):match.start()]
        after = js[match.end():match.end() + 400]
        opens = before.count("try") - before.count("catch")
        if opens < 1 and "catch" not in after[:200]:
            return False
    return True


def has_dark_mode(html, _js):
    return "prefers-color-scheme" in html


def icon_buttons_are_labelled(html, _js):
    """A button whose whole content is an icon or a symbol says nothing to a
    screen reader, and nothing in a search of the page."""
    buttons = re.findall(r"<button[^>]*>(.*?)</button>", html,
                         re.I | re.S)
    naked = 0
    for button in buttons:
        text = re.sub(r"<[^>]+>", "", button).strip()
        if len(text) <= 2 and text:
            naked += 1
    if not naked:
        return None                     # nothing to label
    return html.lower().count("aria-label") >= naked


def is_self_contained(html, _js):
    """It was asked for. A CDN link is a page that stops working on the
    machine that has no internet, which is the machine this is for."""
    for pattern in (r'<script[^>]+src=["\']https?:',
                    r'<link[^>]+href=["\']https?:',
                    r'@import\s+url\(["\']?https?:'):
        if re.search(pattern, html, re.I):
            return False
    return True


def theme_is_complete(html, _js):
    """A dark block that some of the page ignores.

    Deliberately written from scratch rather than importing the agent's own
    version. A benchmark that calls the code it is grading cannot fail when
    that code is wrong -- it agrees with it instead. These two have to be
    able to disagree, and on the first run they did: this one passed the
    dashboard whose rows were visibly unreadable, because a stray byte had
    turned `\b` in its regex into a literal backspace. One implementation
    would have reported a clean six out of six.

    The rule: with a dark block present, a pale background set outside it
    stays pale while the text above it turns pale too. That row goes blank.
    """
    if "prefers-color-scheme" not in html.lower():
        return None                     # reported by the dark-mode check

    outside, depth, keep = [], 0, True
    for token in re.split(r"([{}]|@media[^{]*prefers-color-scheme[^{]*(?=\{))",
                          html, flags=re.I):
        if token.lower().startswith("@media"):
            keep, depth = False, 0
            continue
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
            if not keep and depth <= 0:
                keep = True
                continue                # the dark block's own closing brace
        if keep:
            # Braces are kept, not just counted. The first version dropped
            # them, and then the selector lookback below had no rule
            # boundaries to find -- it read `</script></html>` as a selector
            # and failed a page whose toggle was correct.
            outside.append(token)

    css = "".join(outside)
    for match in re.finditer(r"background(?:-color)?\s*:\s*([^;}<>]+)",
                             css, re.I):
        value = match.group(1)
        if "var(" in value:
            continue
        # Pseudo-elements are drawn shapes with no text on them -- a toggle
        # knob, a caret. A literal white there is deliberate.
        rule_start = css.rfind("{", 0, match.start())
        prior = max(css.rfind("}", 0, rule_start), css.rfind(";", 0,
                                                             rule_start))
        if re.search(r"::?(before|after)\b", css[prior + 1:rule_start], re.I):
            continue
        for digits in re.findall(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})", value):
            if len(digits) == 3:
                digits = "".join(d * 2 for d in digits)
            channels = [int(digits[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
            if sum(channels) / 3 > 0.75:
                return False
        if re.search(r"\b(white|whitesmoke|ivory|snow|ghostwhite)\b",
                     value, re.I):
            return False
    return True


def _wcag_luma(hexcode):
    """WCAG relative luminance. Written out here rather than imported: the
    benchmark has to be able to disagree with the agent, and last time these
    two were written separately they did -- one of them was wrong."""
    digits = hexcode.lstrip("#")
    if len(digits) == 3:
        digits = digits[0] * 2 + digits[1] * 2 + digits[2] * 2
    if len(digits) < 6:
        return None
    total = 0.0
    for shift, weight in ((0, 0.2126), (2, 0.7152), (4, 0.0722)):
        level = int(digits[shift:shift + 2], 16) / 255.0
        linear = (level / 12.92 if level <= 0.03928
                  else ((level + 0.055) / 1.055) ** 2.4)
        total += weight * linear
    return total


def _themes(html):
    """(light vars, dark vars) as two plain dicts of --name -> #hex."""
    dark_at = html.lower().find("prefers-color-scheme")
    light_src = html if dark_at < 0 else html[:dark_at]
    light, dark = {}, {}
    for target, src in ((light, light_src),
                        (dark, "" if dark_at < 0 else html[dark_at:])):
        for block in re.findall(r":root[^{]*\{([^}]*)\}", src, re.I):
            for name, value in re.findall(r"(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{3,8})",
                                          block):
                target[name] = value
    merged = dict(light)
    merged.update(dark)
    return light, (merged if dark else {})


def text_has_contrast(html, _js):
    """Body text you cannot read against the body background.

    4.5:1 is the WCAG AA threshold for ordinary text. Below it the page is
    not ugly, it is unreadable for some people -- and for a dark-only
    failure, unreadable for nobody who tested it.
    """
    rule = re.search(r"(?:^|[};])\s*body\s*\{([^}]*)\}", html, re.I)
    if not rule:
        return None
    ink = re.search(r"(?<!-)\bcolor\s*:\s*([^;]+)", rule.group(1), re.I)
    paper = re.search(r"background(?:-color)?\s*:\s*([^;]+)", rule.group(1),
                      re.I)
    if not ink or not paper:
        return None

    light, dark = _themes(html)
    for variables in (light, dark):
        if not variables:
            continue
        pair = []
        for found in (ink.group(1), paper.group(1)):
            name = re.search(r"var\(\s*(--[\w-]+)", found)
            literal = (variables.get(name.group(1)) if name
                       else (re.search(r"#[0-9a-fA-F]{3,8}", found) or
                             [None]) and None)
            if literal is None and not name:
                direct = re.search(r"#[0-9a-fA-F]{3,8}", found)
                literal = direct.group(0) if direct else None
            pair.append(literal)
        if None in pair:
            continue
        one, two = (_wcag_luma(pair[0]), _wcag_luma(pair[1]))
        if one is None or two is None:
            continue
        ratio = (max(one, two) + 0.05) / (min(one, two) + 0.05)
        if ratio < 4.5:
            return False
    return True


def focus_is_visible(html, _js):
    """Tab through the page and see where you are."""
    if not re.search(r"<(button|input|select|textarea|a\s)", html, re.I):
        return None
    if not re.search(r"outline\s*:\s*(none|0)\b", html, re.I):
        return True                     # never removed, nothing to restore
    return bool(re.search(r":focus", html, re.I))


def fields_are_labelled(html, _js):
    """Every field a screen reader can name.

    A placeholder does not count. It vanishes as soon as somebody types,
    which is the moment they would want to check what the field was for.
    """
    fields = re.findall(r"<(?:input|select|textarea)\b[^>]*>", html, re.I)
    fields = [f for f in fields
              if not re.search(r'type\s*=\s*.?(hidden|submit|button|reset)',
                               f, re.I)]
    if not fields:
        return None
    labelled_ids = set(re.findall(r'<label[^>]+for\s*=\s*["\']([^"\']+)',
                                  html, re.I))
    for field in fields:
        if re.search(r"aria-label", field, re.I):
            continue
        ident = re.search(r'\bid\s*=\s*["\']([^"\']+)', field, re.I)
        if ident and ident.group(1) in labelled_ids:
            continue
        head = html[:html.index(field)]
        if head.rfind("<label") > head.rfind("</label>"):
            continue
        return False
    return True


CHECKS = (
    ("viewport tag", has_viewport,
     "unreadable on a phone without it"),
    ("Enter submits", enter_submits,
     "the mouse works and the keyboard silently does not"),
    ("storage guarded", storage_is_guarded,
     "throws outright in a private window"),
    ("self-contained", is_self_contained,
     "a CDN link breaks the machine this is for"),
    ("dark mode", has_dark_mode,
     "a white page at night is a real complaint"),
    ("theme is complete", theme_is_complete,
     "half a dark mode hides text instead of just looking wrong"),
    ("icon buttons labelled", icon_buttons_are_labelled,
     "a bare glyph says nothing to a screen reader"),
    ("text has contrast", text_has_contrast,
     "below 4.5:1 the page is unreadable, not ugly"),
    ("focus is visible", focus_is_visible,
     "no ring means keyboard users navigate blind"),
    ("fields are labelled", fields_are_labelled,
     "a placeholder vanishes the moment you type"),
)


TASKS = (
    ("todo",
     "Build a todo app as a single self-contained index.html file. It must "
     "work by opening the file directly in a browser: no build step, no CDN, "
     "no external requests. Requirements: add a task, mark it done, delete "
     "it, filter by all/open/done, and remember tasks in localStorage. Make "
     "it look good - spend real effort on the visual design, spacing and "
     "typography."),
    ("notes",
     "Build a note-taking page as a single self-contained index.html file. "
     "It must work by opening the file directly in a browser: no build step, "
     "no CDN. Requirements: write a note, list saved notes, delete one, "
     "search them, and keep them in localStorage. Make it look good."),
)


def read_output(folder):
    """The HTML the agent produced, and its scripts."""
    for name in sorted(os.listdir(folder)):
        if name.lower().endswith((".html", ".htm")):
            with open(os.path.join(folder, name), encoding="utf-8",
                      errors="replace") as fh:
                html = fh.read()
            js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html,
                                      re.I | re.S))
            return name, html, js
    return None, "", ""


def build_argv(command, workdir, model, prompt):
    """The command line for one run.

    `command` is a template with {dir} and {prompt} in it, so this can drive
    any agent that takes a working directory and a prompt, not just ajna.
    That matters more than it looks: a benchmark that only runs the tool it
    ships with is a tool making a claim about itself. One that a stranger can
    point at their own agent is a claim they can check, and only the second
    kind is worth publishing.
    """
    if not command:
        return [sys.executable, "-m", "ajna", "-C", workdir, "--yolo",
                "-m", model, "-p", prompt]
    argv = []
    for piece in shlex.split(command, posix=True):
        # Substituted per argument, never re-split, so a prompt with spaces
        # and quotes in it stays exactly one argument.
        argv.append(piece.replace("{dir}", workdir).replace("{prompt}", prompt))
    return argv


def run_task(prompt, model, timeout=600, command=None):
    workdir = tempfile.mkdtemp(prefix="ajna_front_")
    argv = build_argv(command, workdir, model, prompt)
    started = time.time()
    output = ""
    try:
        # Captured, not discarded. The first version of this threw the output
        # away and then reported "produced no html at all" for every run --
        # which was true, and said nothing about why. A harness that hides
        # the error reports a number that means nothing.
        result = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, timeout=timeout)
        output = result.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or b"").decode("utf-8", "replace")
    return workdir, time.time() - started, output


def score(folder):
    name, html, js = read_output(folder)
    if not name:
        return None, {}
    results = {}
    for label, check, _why in CHECKS:
        try:
            results[label] = check(html, js)
        except Exception:                                       # noqa: BLE001
            results[label] = False
    return name, results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("-m", "--model", default="gpt-oss:120b")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--command", default=None, help=(
        "shell command to score instead of ajna. Use {dir} for the working "
        "directory and {prompt} for the task, e.g. "
        "--command 'someagent --cwd {dir} -p {prompt}'"))
    args = parser.parse_args()

    print("=" * 78)
    who = args.command or ("ajna, %s" % args.model)
    print("  %sfrontend quality%s - %s, %d task%s x %d"
          % (BOLD, OFF, who, len(TASKS),
             "" if len(TASKS) == 1 else "s", args.repeat))
    print("  %sthings an experienced person does unasked. Each one is a tag "
          "or a handler%s" % (GREY, OFF))
    print("  %sthat is present or absent -- nothing here is a matter of "
          "taste.%s" % (GREY, OFF))
    print("=" * 78)

    tally = {label: [0, 0] for label, _c, _w in CHECKS}
    runs = 0

    for name, prompt in TASKS:
        for attempt in range(args.repeat):
            folder, elapsed, output = run_task(prompt, args.model,
                                               command=args.command)
            filename, results = score(folder)
            runs += 1
            if filename is None:
                print("  %s%-8s%s produced no html at all  %.0fs"
                      % (RED, name, OFF, elapsed))
                tail = [line for line in output.strip().splitlines()
                        if line.strip()][-3:]
                for line in tail:
                    # The console here is cp1252. An agent transcript is full
                    # of box characters and emoji, and printing one raw ends
                    # the whole run in a UnicodeEncodeError -- losing every
                    # result already collected.
                    safe = line[:100].encode("ascii", "replace").decode()
                    print("           %s%s%s" % (GREY, safe, OFF))
                if args.keep:
                    path = os.path.join(folder, "_transcript.txt")
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(output)
                    print("           kept %s" % folder)
                for label in tally:
                    tally[label][1] += 1
                continue

            passed = [k for k, v in results.items() if v is True]
            failed = [k for k, v in results.items() if v is False]
            for label, value in results.items():
                if value is None:
                    continue
                tally[label][1] += 1
                if value:
                    tally[label][0] += 1

            print("  %-8s %s%2d ok%s  %s%2d missing%s  %5.0fs   %s"
                  % (name, GREEN, len(passed), OFF,
                     RED if failed else GREY, len(failed), OFF,
                     elapsed, ", ".join(sorted(failed)) or "-"))
            if args.keep:
                print("           kept %s" % folder)
            else:
                shutil.rmtree(folder, ignore_errors=True)

    print("-" * 78)
    print("  %-24s %8s   %s" % ("", "passed", "why it matters"))
    total_ok = total = 0
    for label, _check, why in CHECKS:
        got, seen = tally[label]
        if not seen:
            continue
        total_ok += got
        total += seen
        tone = GREEN if got == seen else (RED if got == 0 else YELLOW)
        print("  %-24s %s%d/%d%s      %s%s%s"
              % (label, tone, got, seen, OFF, GREY, why, OFF))

    print("=" * 78)
    if total:
        print("  %s%d of %d%s across %d run%s"
              % (BOLD, total_ok, total, OFF, runs,
                 "" if runs == 1 else "s"))
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
