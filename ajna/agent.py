"""The agent loop: stream a turn, run the tools it asks for, repeat."""

import json
import os
import re
import threading
import time

from . import prompt as prompt_mod
from . import repair
from . import tools as tools_mod
from . import ui
from .provider import Client, ProviderError

MAX_DEPTH = 2   # a sub-agent may not spawn sub-agents of its own


def estimate_tokens(messages):
    """Rough token count. Cheap and good enough for compaction decisions."""
    total = 0
    for msg in messages:
        total += len(msg.get("content") or "") // 4 + 4
        for call in msg.get("tool_calls") or []:
            total += len(json.dumps(call.get("args") or {})) // 4 + 8
    return total


# Light enough that pale text on it disappears. Measured, not guessed: the
# rule that broke the dashboard was #f9fafb at 0.98.
_TOO_LIGHT = 0.65

_LIGHT_WORDS = {
    "white": 1.0, "snow": 0.99, "ivory": 0.99, "floralwhite": 0.98,
    "ghostwhite": 0.98, "whitesmoke": 0.96, "seashell": 0.96,
    "linen": 0.95, "beige": 0.94, "gainsboro": 0.86,
    "lightgray": 0.83, "lightgrey": 0.83, "silver": 0.75,
}


def _luma(value):
    """Perceived lightness of the first colour literal in a CSS value."""
    match = re.search(r"#([0-9a-fA-F]{3,8})\b", value)
    if match:
        digits = match.group(1)
        if len(digits) in (3, 4):
            digits = "".join(d * 2 for d in digits[:3])
        if len(digits) < 6:
            return None
        rgb = [int(digits[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]

    match = re.search(r"rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)", value)
    if match:
        rgb = [min(float(n), 255.0) / 255.0 for n in match.groups()]
        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]

    for word, level in _LIGHT_WORDS.items():
        if re.search(r"\b%s\b" % word, value, re.I):
            return level
    return None


def _without_dark_block(text):
    """The page with its dark-mode rules cut out, braces matched.

    A regex cannot do this: `@media (...) { :root { ... } }` nests, and
    stopping at the first `}` leaves half the block behind and reads it as
    ordinary CSS.
    """
    out = []
    at = 0
    for match in re.finditer(r"@media[^{]*prefers-color-scheme[^{]*\{", text,
                             re.I):
        if match.start() < at:
            continue
        out.append(text[at:match.start()])
        depth, i = 1, match.end()
        while i < len(text) and depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        at = i
    out.append(text[at:])
    return "".join(out)


def _dark_block_bodies(text):
    """The inside of each prefers-color-scheme: dark block, braces matched."""
    bodies = []
    for match in re.finditer(r"@media[^{]*prefers-color-scheme[^{]*\{", text,
                             re.I):
        depth, i = 1, match.end()
        while i < len(text) and depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        bodies.append(text[match.end():i - 1])
    return bodies


def _hardcoded_light_backgrounds(text):
    """Pale backgrounds that the dark block never gets to touch.

    This is the failure the dark-mode check created. Before it, a page with
    no dark block stayed light everywhere and stayed readable. Now the block
    is always there, so the surfaces flip -- and any background left as a
    literal instead of a variable stays pale while the text colour above it
    turns pale too. The row is not ugly, it is blank.

    It never shows up for whoever wrote the page; they are on light. It shows
    up for the reader, which is why it ships.
    """
    if "prefers-color-scheme" not in text.lower():
        return []                       # nothing to be inconsistent with

    body = _without_dark_block(text)
    seen = []
    for match in re.finditer(
            r"background(?:-color)?\s*:\s*([^;}\"'>]+)", body, re.I):
        value = match.group(1)
        if "var(" in value:
            continue
        # A ::before or ::after is a drawn shape -- a toggle knob, a caret,
        # a divider. No text sits on it, so a hardcoded white there is a
        # decision rather than an oversight, and flagging it was this
        # check's one false positive: it failed a correct toggle in two
        # different pages at once.
        opened = body.rfind("{", 0, match.start())
        selector = body[max(body.rfind("}", 0, opened),
                            body.rfind("{", 0, opened)) + 1:opened]
        if re.search(r"::?(?:before|after)\b", selector, re.I):
            continue
        level = _luma(value)
        if level is not None and level > _TOO_LIGHT:
            literal = value.strip()[:40]
            if literal not in seen:
                seen.append(literal)
    return seen


def _channel(byte):
    """One sRGB channel, linearised. WCAG's formula, not an approximation."""
    level = byte / 255.0
    if level <= 0.03928:
        return level / 12.92
    return ((level + 0.055) / 1.055) ** 2.4


def _relative_luminance(hexcode):
    digits = hexcode.lstrip("#")
    if len(digits) == 3:
        digits = "".join(d * 2 for d in digits)
    if len(digits) < 6:
        return None
    rgb = [int(digits[i:i + 2], 16) for i in (0, 2, 4)]
    return (0.2126 * _channel(rgb[0]) + 0.7152 * _channel(rgb[1]) +
            0.0722 * _channel(rgb[2]))


def _contrast(one, two):
    a, b = _relative_luminance(one), _relative_luminance(two)
    if a is None or b is None:
        return None
    lighter, darker = max(a, b), min(a, b)
    return (lighter + 0.05) / (darker + 0.05)


def _root_variables(css):
    """Every --name: #hex defined in a :root block of this css."""
    found = {}
    for match in re.finditer(r":root[^{]*\{([^}]*)\}", css, re.I):
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+)",
                                      match.group(1)):
            value = value.strip()
            if re.fullmatch(r"#[0-9a-fA-F]{3,8}", value):
                found[name] = value
    return found


def _body_colours(css):
    """The colour and background the body rule asks for, unresolved."""
    match = re.search(r"(?:^|[},])\s*body\s*\{([^}]*)\}", css, re.I)
    if not match:
        return None, None
    block = match.group(1)
    ink = re.search(r"(?<!-)\bcolor\s*:\s*([^;]+)", block, re.I)
    bg = re.search(r"background(?:-color)?\s*:\s*([^;]+)", block, re.I)
    return (ink.group(1).strip() if ink else None,
            bg.group(1).strip() if bg else None)


def _resolve(value, variables):
    if value is None:
        return None
    match = re.search(r"var\(\s*(--[\w-]+)", value)
    if match:
        return variables.get(match.group(1))
    match = re.search(r"#[0-9a-fA-F]{3,8}", value)
    return match.group(0) if match else None


def _contrast_problems(shown, html):
    """Body text you cannot read against the body background.

    Only the body pair, and only when both sides resolve to a literal. A
    page that themes some other way returns nothing rather than a guess: a
    contrast number computed from colours that were never actually used
    would be worse than no number, because it reads as authoritative.

    4.5 is the WCAG AA threshold for ordinary text. Below it the text is not
    a matter of taste, it is a page some people cannot read.
    """
    # The light theme has to be read from the page with the dark block cut
    # out. Reading the whole file for it lets the dark `:root` overwrite the
    # light one, and then both passes grade the same pair -- which is what
    # the first version did, reporting a dark-only fault twice and calling
    # one of them "light mode".
    light_css = _without_dark_block(html)
    themes = {"light": _root_variables(light_css)}
    for block in _dark_block_bodies(html):
        themes.setdefault("dark", dict(themes["light"]))
        themes["dark"].update(_root_variables(block))

    ink_value, background_value = _body_colours(light_css)

    problems = []
    for theme, variables in themes.items():
        ink = _resolve(ink_value, variables)
        background = _resolve(background_value, variables)
        if not ink or not background:
            continue
        ratio = _contrast(ink, background)
        if ratio is not None and ratio < 4.5:
            problems.append(
                "%s sets body text %s on %s in %s mode. That is a contrast "
                "ratio of %.1f to 1, below the 4.5 that ordinary text needs "
                "-- this is not a matter of taste, it is text some people "
                "cannot read. Darken the ink or lighten the background."
                % (shown, ink, background, theme, ratio))
    return problems


def _craft_problems(shown, html):
    """Things a page is not broken without, and is worse for lacking.

    Narrower than it could be. Numeric columns wanting `text-align: right`
    and tabular figures is a real rule and it is not here, because in both
    dashboards the table rows are built by JavaScript and the static file
    holds no <td> at all. A check that reads the markup would score every
    such page on a table it cannot see. A wrong number is worse than none.
    """
    problems = []

    interactive = re.search(r"<(?:button|input|select|textarea|a\s)", html,
                            re.I)
    if interactive and re.search(r"outline\s*:\s*(?:none|0)\b", html, re.I) \
            and not re.search(r":focus", html, re.I):
        problems.append(
            "%s removes the focus outline and puts nothing back, so anyone "
            "moving through the page with Tab cannot see where they are. "
            "Add a :focus-visible rule with a visible outline or ring."
            % shown)

    unlabelled = []
    for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", html, re.I):
        kind = re.search(r'type\s*=\s*["\']?(\w+)', tag, re.I)
        if kind and kind.group(1).lower() in (
                "hidden", "submit", "button", "reset", "image"):
            continue
        if re.search(r"aria-label(?:ledby)?\s*=", tag, re.I):
            continue
        ident = re.search(r'\bid\s*=\s*["\']([^"\']+)', tag, re.I)
        if ident and re.search(r'<label[^>]+for\s*=\s*["\']%s["\']'
                               % re.escape(ident.group(1)), html, re.I):
            continue
        before = html[:html.index(tag)]
        if before.rfind("<label") > before.rfind("</label>"):
            continue                    # wrapped in a label
        unlabelled.append(tag[:50])
    if unlabelled:
        problems.append(
            "%s has %d field%s with no label a screen reader can read: %s. "
            "A placeholder is not a label -- it disappears the moment "
            "somebody types. Add aria-label=\"...\" or a <label for=\"id\">."
            % (shown, len(unlabelled), "" if len(unlabelled) == 1 else "s",
               "; ".join(unlabelled[:2])))

    problems.extend(_contrast_problems(shown, html))
    return problems


def _page_problems(shown, path, text):
    """Three things a finished page is broken without.

    The system prompt already gives all three as exact lines to copy, and the
    model usually does. "Usually" is the problem: across six runs of the same
    prompt, one page came back with no dark mode, and there is no wording
    that turns a five-out-of-six into a six. Asking harder is not a mechanism.

    So the harness reads the file it just wrote and states what is missing.
    That is the same move that fixed the model printing files instead of
    writing them, and it works for the same reason -- it is a fact about the
    file on disk, not a request for more care.

    Deliberately three, and deliberately only for a whole page. A fragment,
    a template, an email body, a snippet someone asked to see: none of these
    want a viewport tag, and a check that fires on them would be noise.
    """
    if not path.lower().endswith((".html", ".htm")):
        return []
    low = text.lower()
    if "<html" not in low and "<!doctype html" not in low:
        return []

    problems = []
    if not re.search(r'<meta[^>]+name=["\']viewport["\']', text, re.I):
        problems.append(
            '%s has no viewport tag, so it renders at desktop width on a '
            'phone. Add to the head: '
            '<meta name="viewport" content="width=device-width, '
            'initial-scale=1">' % shown)

    for match in re.finditer(r"localStorage\s*\.\s*(?:get|set)Item", text):
        before = text[max(0, match.start() - 400):match.start()]
        after = text[match.end():match.end() + 300]
        if before.count("try") - before.count("catch") < 1 \
                and "catch" not in after:
            problems.append(
                "%s calls localStorage outside a try block. It throws in a "
                "private window, and an unguarded call on the way in kills "
                "the whole script, so every feature below it stops working "
                "at once. Wrap each access in try { } catch (e) { }." % shown)
            break

    if "prefers-color-scheme" not in low and re.search(
            r"background\s*:|background-color\s*:", low):
        problems.append(
            "%s sets its own colours but ignores the reader's theme, so it "
            "stays white at night. Add: @media (prefers-color-scheme: dark) "
            "{ :root { ... } } and read the colours from variables."
            % shown)

    pale = _hardcoded_light_backgrounds(text)
    if pale:
        problems.append(
            "%s has a dark-mode block, but %s %s set outside it as a literal "
            "instead of a variable, so %s stays pale in dark mode while the "
            "text above turns pale too -- that content becomes unreadable, "
            "not merely ugly. Move %s into the :root variables and use "
            "var(--name) here."
            % (shown,
               " and ".join(pale[:3]),
               "is" if len(pale) == 1 else "are",
               "it" if len(pale) == 1 else "they",
               "it" if len(pale) == 1 else "them"))

    problems.extend(_craft_problems(shown, text))
    return problems


class Agent:
    def __init__(self, cfg, ctx, client=None, on_event=None, system=None,
                 tool_filter=None, prefix="", show_text=True, model=None,
                 depth=0, max_steps=None):
        self.cfg = cfg
        self.ctx = ctx
        self.client = client or Client(cfg)
        self.messages = []
        self.on_event = on_event or (lambda *a: None)
        self.cancel = threading.Event()
        self.steps = 0
        self.system = system or prompt_mod.build(ctx.root, cfg)
        self.compactions = 0
        self.model = model or cfg.model
        self.depth = depth
        self.prefix = prefix              # indent for nested sub-agent output
        self.show_text = show_text        # sub-agents report only their summary
        self.tool_filter = tool_filter    # None means every registered tool
        # Tools beyond the core set whose schemas are now being sent: added
        # when a request's wording calls for them or the model uses one.
        self.extra_tools = set()
        self._sent = []                   # their order in the request, which never changes
        self.max_steps = max_steps or cfg.max_steps
        self.turn = 0
        # When set (by cli, to the session id), every compaction archives the
        # history it drops so a cut loses nothing. Sub-agents leave it None:
        # they are ephemeral and their whole report is their result.
        self.recall_id = None
        self._touched = []
        self._checked = True
        self._nudged = 0
        # Set by cli.one_shot. With a person at the keyboard, stopping to ask
        # what they want is right; in `-p` there is nobody to ask and the
        # question is simply the end of the run.
        self.unattended = False

        if depth == 0:
            # Sub-agents reach the parent through the shared context.
            ctx.spawn = self.spawn

    # -- history --------------------------------------------------------

    def _wire_messages(self):
        return [{"role": "system", "content": self.system}] + self.messages

    def _schemas(self):
        every = tools_mod.schemas()
        if self.tool_filter is None:
            lean = (self.cfg.get("tool_set") or "lean") != "all"
            core = set(tools_mod.CORE)
            wanted = core | tools_mod.ALWAYS | self.extra_tools
            sending = [s for s in every
                       if not (s["name"] == "agent" and self.depth >= MAX_DEPTH - 1)
                       and (not lean or s["name"] in wanted)]
            # What was sent before keeps its place and new tools go last:
            # servers reuse the part of a request that has not changed, and
            # Groq does not count that part against the limit.
            for s in sorted(sending, key=lambda s: s["name"] not in core):
                if s["name"] not in self._sent:
                    self._sent.append(s["name"])
            return sorted(sending, key=lambda s: self._sent.index(s["name"]))
        return [s for s in every if s["name"] in self.tool_filter]

    # -- sub-agents -----------------------------------------------------

    def spawn(self, task, tool_names, system, label, model=None, max_steps=25):
        """Run a child agent on `task` and return its closing report."""
        child_ctx = self.ctx.child()
        child = Agent(
            self.cfg, child_ctx, client=self.client,
            system=system, tool_filter=set(tool_names),
            prefix=self.prefix + ui.c("│ ", "grey"),
            show_text=False, model=model or self.model,
            depth=self.depth + 1, max_steps=max_steps,
        )
        child.cancel = self.cancel
        report = child.run(task)
        # Anything the child read, the parent may now safely edit.
        self.ctx.read_files.update(child_ctx.read_files)
        return report, child.steps

    def add_user(self, text):
        self.messages.append({"role": "user", "content": text})

    def reset(self):
        self.messages = []
        self.ctx.read_files.clear()
        self.ctx.todos = []

    def tokens(self):
        return estimate_tokens(self._wire_messages())

    # -- main loop ------------------------------------------------------

    def run(self, user_input=None):
        """Run one exchange to completion. Returns the final assistant text."""
        if user_input:
            self.add_user(user_input)
            if self.tool_filter is None:
                self.extra_tools |= tools_mod.triggered(user_input)
                if len(user_input) < 2000 and tools_mod.is_a_sum(user_input):
                    # A real model read "never work a number out in your
                    # head" in the system prompt, did, and was 1.00 out.
                    self.messages[-1]["content"] += "\n\n[Work the figures out with `calc`.]"

        self.cancel.clear()
        self.steps = 0
        self.turn += 1
        final_text = ""
        schemas = self._schemas()
        self._touched = []        # files changed this turn, in order
        self._hooks = None        # loaded lazily, once per turn
        self._checked = True      # a check has happened since the last change
        self._nudged = 0          # how many times the check has spoken
        self._turn_hooks_fired = False
        self.ctx.removed_names = set()

        while self.steps < self.max_steps:
            self.steps += 1
            self._maybe_compact()
            schemas = self._schemas()     # a tool used last step is sent from now on

            text, calls = self._one_turn(schemas)
            if self.cancel.is_set():
                self.messages.append({
                    "role": "user",
                    "content": "[The user interrupted. Stop and wait for direction.]",
                })
                return final_text

            entry = {"role": "assistant", "content": text}
            if calls:
                entry["tool_calls"] = [
                    {"id": c.id, "name": c.name, "args": c.args} for c in calls
                ]
            self.messages.append(entry)

            if text.strip():
                final_text = text

            if not calls:
                if self._touched and not self._turn_hooks_fired:
                    self._turn_hooks_fired = True
                    report = self._fire_hooks("after_turn")
                    if report:
                        self.messages.append({
                            "role": "user",
                            "content": "[Automatic project check]" + report})
                        continue
                nudge = self._completeness_nudge(final_text)
                if nudge:
                    self.messages.append({"role": "user", "content": nudge})
                    continue
                return final_text

            results = self._run_tools(calls)
            for call, result in zip(calls, results):
                self.messages.append({
                    "role": "tool", "id": call.id, "name": call.name,
                    "content": result.content,
                })
            if self.cancel.is_set():
                return final_text

        ui.warn("stopped after %d steps — the task may be incomplete" % self.steps)
        return final_text

    def _one_turn(self, schemas):
        """Stream a single assistant message. Returns (text, tool_calls)."""
        renderer = ui.StreamRenderer()
        spinner = ui.Spinner("thinking")
        spinner.start()

        def waiting(seconds):
            said = "the provider's limit per minute is used up; waiting %d s" % max(1, round(seconds))
            if spinner._active:
                spinner.update(said)
            else:
                ui.note(said)
        self.client.on_wait = waiting

        text_parts, calls = [], []
        thinking_shown = False
        started = False

        try:
            for kind, payload in self.client.stream(
                self._wire_messages(), tools=schemas, cancel=self.cancel,
                model=self.model,
            ):
                if kind == "thinking":
                    if not thinking_shown:
                        spinner.update("reasoning")
                        thinking_shown = True
                elif kind == "text":
                    text_parts.append(payload)
                    # Announced before the terminal check, because a caller
                    # that is not a terminal -- the web server -- still wants
                    # the words as they arrive.
                    self.on_event("text", payload)
                    if not self.show_text:
                        continue
                    if not started:
                        spinner.stop()
                        started = True
                    renderer.feed(payload)
                elif kind == "tool_calls":
                    calls.extend(payload)
        except ProviderError as exc:
            spinner.stop()
            renderer.close()
            ui.err(exc)
            return "", []
        except KeyboardInterrupt:
            self.cancel.set()
            spinner.stop()
            renderer.close()
            ui.out("")
            ui.info("interrupted")
            return "".join(text_parts), []
        finally:
            spinner.stop()

        renderer.close()
        if started:
            ui.out("")
        return "".join(text_parts), calls

    # -- tools ----------------------------------------------------------

    def _run_tools(self, calls):
        """Execute tool calls, fanning out the ones that are safe in parallel."""
        for call in calls:
            self._repair(call)

        results = [None] * len(calls)
        batch = []   # indices of adjacent concurrent-safe calls

        def flush():
            if not batch:
                return
            if len(batch) == 1:
                idx = batch[0]
                results[idx] = self._invoke(calls[idx])
            else:
                self._invoke_parallel(calls, batch, results)
            batch.clear()

        for i, call in enumerate(calls):
            tool = tools_mod.get(call.name)
            if tool is not None and tool.concurrent:
                batch.append(i)
                continue
            flush()
            results[i] = self._invoke(call)
            if self.cancel.is_set():
                break
        flush()

        for i, result in enumerate(results):
            if result is None:
                results[i] = tools_mod.Result.fail("not executed (interrupted)")
        return results

    def _invoke_parallel(self, calls, indices, results):
        from concurrent.futures import ThreadPoolExecutor

        for i in indices:
            self._announce(calls[i])
        spinner = ui.Spinner("running %d tools" % len(indices))
        spinner.start()
        try:
            with ThreadPoolExecutor(max_workers=min(8, len(indices))) as pool:
                futures = {pool.submit(self._call_tool, calls[i]): i for i in indices}
                for future, i in futures.items():
                    results[i] = future.result()
        finally:
            spinner.stop()
        for i in indices:
            self._report(calls[i], results[i], announced=True)

    def _invoke(self, call):
        self._announce(call)
        spinner = ui.Spinner(call.name)
        tool = tools_mod.get(call.name)
        # A permission prompt would fight with the spinner for the line.
        quiet = tool is not None and tool.mutating
        if not quiet:
            spinner.start()
        try:
            result = self._call_tool(call)
        finally:
            spinner.stop()
        self._report(call, result, announced=True)

        if (not result.error and call.name in ("write", "edit")
                and isinstance(call.args, dict)):
            report = self._fire_hooks("after_edit", call.args.get("path"))
            if report:
                result.content += report
                result.error = True
        return result

    def _completeness_nudge(self, final_text=""):
        """Facts, not homework, when the model stops right after editing.

        The first version of this asked the model to go and verify its work.
        It lifted the larger model from 80% to 95% on the benchmark and pushed
        the small one from 90% down to 65%: told to check, a weak model reads
        that as "keep editing", and it broke files that were already correct.

        So the harness does the checking itself and speaks only when it has
        something concrete — a file that no longer parses, or a name that was
        renamed in one place and left behind in another. When the checks come
        back clean, the turn simply ends.
        """
        if self._nudged >= 2:
            return None

        if not self._touched:
            return self._printed_instead_of_wrote(final_text)

        problems = self._objective_problems()
        if problems:
            self._nudged += 1
            return (
                "[Automatic check of the files you just changed found real "
                "problems:\n\n%s\n\nFix exactly these. Change nothing else.]"
                % "\n".join("- " + p for p in problems[:8]))

        if self._checked or self._nudged:
            return None

        if not self._has_tests():
            return None

        self._nudged += 1
        return (
            "[You changed %s and did not run anything afterwards. This project "
            "has tests: run them and report the real output. Do not edit any "
            "file unless a test actually fails.]"
            % ", ".join(dict.fromkeys(self._touched)))

    # Asked to build a page, the model wrote a complete, genuinely good
    # index.html -- viewport tag, dark mode, guarded storage, the lot -- and
    # then printed it into the conversation and said it was done. The folder
    # was empty. It read as success and left nothing behind.
    #
    # No amount of prompt wording fixes this reliably, because the model is
    # not disobeying: it believes showing the file is delivering the file. So
    # the harness checks instead. The rule is mechanical and narrow, because
    # a wrong nudge here interrupts someone who only asked to be shown some
    # code: nothing written this turn, a block long enough to be a whole
    # file, and a request that asked for something to be made.
    ASKED_TO_MAKE = re.compile(
        r"\b(?:creat|build|mak(?:e|ing)\b|writ|generat|implement|bana|likh)", re.I)
    ASKED_TO_ADD = re.compile(r"\badd(?:s|ing)?\b", re.I)      # not "address"

    def _was_asked_to_make_something(self):
        """Did the last thing the user said ask for something to exist?"""
        for message in reversed(self.messages):
            if message.get("role") == "user":
                wanted = str(message.get("content", ""))
                if self.ASKED_TO_MAKE.search(wanted):
                    return True
                # "add 18% to 1200" wants a figure, not a file.
                return bool(self.ASKED_TO_ADD.search(wanted)) and not tools_mod.is_a_sum(wanted)
        return False

    def _printed_instead_of_wrote(self, final_text):
        """Asked to build something, and the turn ended with nothing built.

        Two shapes, and they need different things said to them.

        The first prints the whole file into the reply and calls it done.

        The second declines. Asked for an exact copy of a real site, the
        model fetched it, worked out that a perfect single-file copy was not
        possible, offered to build a simpler version instead, and asked
        which one was wanted. Every part of that is reasonable -- and in a
        `-p` run there is nobody to answer, so the folder stayed empty. Two
        of three runs ended exactly there.

        The second branch only fires unattended. With a person at the
        keyboard a clarifying question is the right move, and interrupting
        it would be the check making the agent worse rather than better.
        """
        if self._nudged or not final_text:
            return None
        if os.environ.get("AJNA_NO_WRITE_NUDGE"):
            return None                 # the control arm of the benchmark
        if not self._was_asked_to_make_something():
            return None

        blocks = re.findall(r"```[^\n]*\n(.*?)```", final_text, re.S)
        longest = max((b for b in blocks), key=len, default="")

        if longest.count("\n") >= 15:
            self._nudged += 1
            return (
                "[You printed %d lines of a file into the conversation and "
                "created nothing. Nothing was written to disk and the folder "
                "is still empty, so none of that reached the user. Call the "
                "write tool now with that exact content. Do not print it "
                "again.]" % (longest.count("\n") + 1))

        if not self.unattended:
            return None

        self._nudged += 1
        return (
            "[This is a single-shot run with nobody at the keyboard: there "
            "is no one to answer a question and there will be no second "
            "turn. You created no file, so this request produced nothing at "
            "all. Build the best version you can with what you already have "
            "-- a partial answer is worth far more than none -- write it to "
            "a file now, and then say in one line what you left out and "
            "why.]")

    def _objective_problems(self):
        """Checks the harness can make itself, with no model judgement."""
        from .tools import files as files_mod

        problems = []
        for path in dict.fromkeys(self._touched):
            full = self.ctx.resolve(path)
            text, _style, error = files_mod._read_text(full)
            if error or text is None:
                continue
            bad = repair.validate_syntax(full, text)
            if bad:
                problems.append("%s no longer parses: %s" % (self.ctx.rel(full), bad))
            problems.extend(_page_problems(self.ctx.rel(full), path, text))

        names = sorted(self.ctx.removed_names)
        if names:
            for hit in files_mod._dangling_references(self.ctx, "", names):
                problems.append(
                    "%s — that name was removed, so this call site is now broken"
                    % hit)
        return problems

    def _has_tests(self):
        """Whether running a test suite is even a meaningful suggestion."""
        import os

        try:
            for name in os.listdir(self.ctx.root):
                low = name.lower()
                if low.startswith("test") or low.endswith("_test.py") or low == "tests":
                    return True
        except OSError:
            pass
        return False

    def _fire_hooks(self, event, file=None):
        """Run the project's hooks and fold any failure into the model's view.

        A rule the model has to remember is not a rule. This is the harness
        enforcing it, and the report lands in the tool result so the lint error
        arrives while the change is still what the model is thinking about.
        """
        if self._hooks is None:
            from . import hooks as hooks_mod
            self._hooks = hooks_mod.load(self.ctx.root, self.cfg)
        if not self._hooks.get(event):
            return ""

        from . import hooks as hooks_mod
        label = "%s hook" % event.replace("_", " ")
        spinner = ui.Spinner(label)
        spinner.start()
        try:
            report = hooks_mod.run(
                event, self._hooks, self.ctx.root, self.cfg,
                file=file, files=dict.fromkeys(self._touched),
                permit=self.ctx.permit)
        except Exception as exc:
            report = "\n\n(%s could not run: %s)" % (label, exc)
        finally:
            spinner.stop()

        if report:
            ui.out(self.prefix + ui.c("  %s reported a problem" % label, "byellow"))
        return report

    def _note_tool_effect(self, call, result):
        """Track whether the turn has changed files without checking them."""
        if result.error:
            return
        tool = tools_mod.get(call.name)
        if tool is not None and tool.mutating and call.name in ("write", "edit"):
            path = call.args.get("path") if isinstance(call.args, dict) else None
            self._touched.append(str(path or call.name))
            self._checked = False
        elif call.name in ("shell", "grep", "agent"):
            # Only these can show that a change is complete; re-reading the
            # file you just wrote proves nothing about the rest of the project.
            self._checked = True

    def _repair(self, call):
        """Correct near-miss tool names and argument names before dispatch.

        Done up front so the line the user sees names the tool that actually
        ran, and so a small model's habits cost nothing.
        """
        known = set(self._visible_tools())
        name, note = repair.fix_name(call.name, known)
        if note:
            call.name = name
            self._note = note
        tool = tools_mod.get(call.name)
        if tool is not None:
            call.args, _ = repair.fix_args(tool, call.args)
            if self.tool_filter is None and call.name not in tools_mod.CORE:
                self.extra_tools.add(call.name)

    def _visible_tools(self):
        tools_mod.load()
        if self.tool_filter is None:
            return set(tools_mod.REGISTRY)
        return set(self.tool_filter) & set(tools_mod.REGISTRY)

    def _call_tool(self, call):
        visible = self._visible_tools()
        tool = tools_mod.get(call.name) if call.name in visible else None
        if tool is None:
            return tools_mod.Result.fail(
                "unknown tool %r. Available tools: %s"
                % (call.name, ", ".join(sorted(visible))))

        args = call.args if isinstance(call.args, dict) else {}
        missing = [k for k in tool.parameters.get("required", []) if k not in args]
        if missing:
            spec = tool.parameters.get("properties", {})
            hint = "; ".join(
                "%s (%s): %s" % (k, spec.get(k, {}).get("type", "string"),
                                 spec.get(k, {}).get("description", ""))
                for k in missing)
            return tools_mod.Result.fail(
                "missing required argument(s) for %s: %s" % (call.name, hint))
        kwargs = dict(args)

        started = time.time()
        try:
            result = tool.fn(self.ctx, **kwargs)
        except tools_mod.OutsideWorkspace as exc:
            return tools_mod.Result.fail(str(exc))
        except TypeError as exc:
            return tools_mod.Result.fail("bad arguments for %s: %s" % (call.name, exc))
        except KeyboardInterrupt:
            self.cancel.set()
            return tools_mod.Result.fail("interrupted by user")
        except Exception as exc:
            return tools_mod.Result.fail(
                "%s raised %s: %s" % (call.name, type(exc).__name__, exc))

        if not isinstance(result, tools_mod.Result):
            result = tools_mod.Result(str(result))
        result.meta["duration"] = time.time() - started
        return result

    def _announce(self, call):
        tool = tools_mod.get(call.name)
        label = tool.label(call.args) if tool else call.name
        ui.out("%s%s %s" % (self.prefix, ui.c("●", "bcyan"), label))
        self.on_event("tool_start", call)

    def _report(self, call, result, announced=False):
        self._note_tool_effect(call, result)
        if result.error:
            ui.out(self.prefix + ui.c("  " + _why_it_failed(result)[:300], "bred"))
        elif result.display:
            for line in result.display.split("\n"):
                ui.out(self.prefix + line)
        self.on_event("tool_end", (call, result))

    # -- context management ---------------------------------------------

    def _maybe_compact(self):
        budget = self.cfg.context_tokens * self.cfg.compact_at
        if self.tokens() < budget or len(self.messages) < 6:
            return
        self.compact()

    def compact(self):
        """Replace old history with a summary, keeping the recent tail intact."""
        if len(self.messages) < 4:
            return False

        keep = 4
        head, tail = self.messages[:-keep], self.messages[-keep:]
        # Never begin the retained tail with an orphaned tool result.
        while tail and tail[0]["role"] == "tool":
            head.append(tail.pop(0))
        if not head:
            return False

        # Archive before summarising, not after: the messages in `head` are
        # about to stop existing, and this is the only moment they can still
        # be saved whole. `to_drop` leaves out the leading summary from the
        # previous compaction, whose originals are already on disk.
        if self.recall_id:
            from . import recall
            recall.append(self.recall_id,
                          recall.to_drop(head, self.compactions))

        ui.info("compacting context (%d tokens)…" % self.tokens())
        transcript = _flatten(head)
        try:
            summary = self.client.complete(
                [{"role": "user",
                  "content": transcript + "\n\n---\n\n" + prompt_mod.COMPACT_PROMPT}],
                model=self.cfg.small_model or self.cfg.model,
                max_tokens=1500,
            )
        except ProviderError as exc:
            ui.warn("compaction failed (%s), trimming instead" % exc)
            summary = ""

        if summary.strip():
            replacement = [{"role": "user",
                            "content": "[Summary of earlier work in this session]\n\n"
                                       + summary.strip()}]
        else:
            replacement = [{"role": "user",
                            "content": "[Earlier conversation was dropped to free context.]"}]

        self.messages = replacement + tail
        self.compactions += 1
        ui.info("context compacted to %d tokens" % self.tokens())
        return True


def _why_it_failed(result):
    """The line of a failed result that says what went wrong.

    Printing the first line was wrong for the results that succeed at the
    mechanical act and fail at the point of it. A write that produces a test
    which cannot fail comes back as `Created test_shortn.py (98 lines)`
    followed by the reason — and only the first line reached the screen, so
    the user watched a red line saying the file was created.
    """
    lines = [l for l in (result.content or "").splitlines() if l.strip()]
    if not lines:
        return "failed"
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(("Error:", "WARNING", "This ", "NOTE:")):
            return stripped
        low = stripped.lower()
        if ("cannot fail" in low or "syntax error" in low
                or "unparseable" in low or "still referenced" in low):
            return stripped
    return lines[0]


def _flatten(messages, limit=60000):
    """Render history as plain text for the summariser."""
    chunks = []
    for msg in messages:
        role = msg["role"]
        if role == "tool":
            body = (msg.get("content") or "")[:1500]
            chunks.append("[tool %s]\n%s" % (msg.get("name", "?"), body))
        else:
            body = msg.get("content") or ""
            for call in msg.get("tool_calls") or []:
                body += "\n[called %s(%s)]" % (
                    call["name"], json.dumps(call.get("args") or {})[:300])
            chunks.append("[%s]\n%s" % (role, body.strip()))
    text = "\n\n".join(chunks)
    return text[-limit:]
