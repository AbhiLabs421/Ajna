"""A multi-agent security audit of this project: map, hunt, try to disprove,
report.

`/cyber` proves a narrow set of Python bugs by running them. This covers the
rest of a codebase -- any language, ten attack classes -- with sub-agents,
in six phases:

  1. recon       map the project without a model: languages, entry points,
                 manifests, which attack classes are even relevant here, and
                 which files each one should start from. One agent then
                 writes the architecture notes.
  2. hunt        one isolated hunter per attack class, read-only, each told
                 only its own class. A deep audit runs a second wave told what
                 the first found, so it looks somewhere else.
  3. validate    every candidate goes to a fresh verifier whose job is to
                 prove it wrong.
  4. findings    findings.json, each one confirmed / needs_validation /
                 rejected, with the reason.
  5. re-verify   (deep) a second independent verifier for each confirmed
                 finding; if they disagree it is downgraded, not kept.
  6. report      REPORT.md, FINDINGS-DETAIL.md, NEEDS-VALIDATION.md.

Where this differs from running a prompt and trusting it:

  - A finding must quote the line it is about, and the quote must be in the
    file within a few lines of where it says. Models invent plausible code;
    those findings are rejected before a verifier is paid to read them.
  - Python candidates the static scanner recognises are proven by execution
    in a throwaway copy (cyberproof), which outranks any model's opinion.
  - The budget is a count of agent calls enforced here, not a request the
    model may ignore. Whatever it cannot afford to verify is reported as
    needs_validation, never silently as confirmed.
  - Runs are compared: a finding from the previous run whose code is gone is
    listed as fixed, so a re-run after a fix says whether the fix worked.
  - Hunters and verifiers get read, ls, glob and grep only. No shell, no
    writes, no network: the audit cannot change the project or reach a
    server, so it is safe to point at your own code without a sandbox.

Only the workspace is examined. There is no notion of a remote target.
"""

import bisect
import hashlib
import json
import os
import re
import time

from . import capped
from .tools import SKIP_DIRS

READ_ONLY = ("read", "ls", "glob", "grep")
CONFIRMED, NEEDS, REJECTED = "confirmed", "needs_validation", "rejected"
SEVERITIES = ("critical", "high", "medium", "low")

PROFILES = {
    #            classes      waves  budget  re-verify  steps per agent
    "quick":    {"classes": 3, "waves": 1, "budget": 12, "recheck": False, "steps": 14},
    "standard": {"classes": 10, "waves": 1, "budget": 35, "recheck": False, "steps": 20},
    "deep":     {"classes": 10, "waves": 2, "budget": 90, "recheck": True, "steps": 28},
}

MAX_FILES_SCANNED = 6000
MAX_SCAN_BYTES = 400_000
FOCUS_FILES = 12

CODE_EXT = {
    ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript", ".go": "Go",
    ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".cs": "C#", ".php": "PHP",
    ".rb": "Ruby", ".c": "C", ".h": "C", ".cc": "C++", ".cpp": "C++", ".hpp": "C++",
    ".swift": "Swift", ".m": "Objective-C", ".scala": "Scala", ".html": "HTML",
    ".vue": "Vue", ".svelte": "Svelte", ".sql": "SQL", ".sh": "Shell", ".ps1": "PowerShell",
    ".tf": "Terraform", ".yaml": "YAML", ".yml": "YAML", ".json": "JSON", ".toml": "TOML",
    ".xml": "XML", ".gradle": "Gradle", ".dockerfile": "Docker", ".proto": "Protobuf",
}


# --- attack classes ------------------------------------------------------------

class AttackClass:
    def __init__(self, key, title, signals, files, checklist):
        self.key = key
        self.title = title
        self.signals = [re.compile(s, re.I) for s in signals]
        self.files = [re.compile(f, re.I) for f in files]
        self.checklist = checklist


CLASSES = [
    AttackClass(
        "web-auth", "Web requests, sessions and authentication",
        [r"@(app|router|bp|blueprint)\.(route|get|post|put|delete|patch)\b",
         r"\b(express|fastapi|flask|django|koa|hapi|gin|echo|spring)\b",
         r"\b(login|logout|session|cookie|jwt|oauth|csrf|password|bearer|authori[sz]ation)\b",
         r"\burlpatterns\b|\bapp\.(get|post|use)\("],
        [r"(route|view|controller|handler|auth|login|session|middleware|api)"],
        "Authentication bypass (a route that should check identity and does not; "
        "a check done on the client only; comparing secrets with == instead of a "
        "constant-time compare); broken session handling (predictable or "
        "non-expiring tokens, cookies without HttpOnly/Secure/SameSite, JWT "
        "accepted with alg none or without signature verification); missing "
        "authorization on object access (IDOR: an id from the request used "
        "without checking ownership); CSRF on state-changing routes; open "
        "redirects; request smuggling or header injection; caching of "
        "authenticated responses."),
    AttackClass(
        "data-isolation", "Data isolation, injection and storage",
        [r"\b(select|insert|update|delete)\b.+\b(from|into|set|where)\b",
         r"\b(execute|executemany|raw|query|cursor|knex|sequelize|prisma|sqlalchemy|mongoose)\b",
         r"\b(sqlite3|psycopg2?|pymysql|mysql|mongodb|redis|subprocess|os\.system)\b",
         r"\b(tenant|org_id|account_id|owner_id|user_id|workspace_id)\b",
         r"\b(export|backup|dump|restore|purge|soft_delete)\b"],
        [r"(model|db|repo|store|dao|query|sql|migration|export|backup)"],
        "SQL/NoSQL/command injection where request data reaches a query or a "
        "shell; one tenant's data reachable by another (queries missing the "
        "tenant filter, cache keys without the tenant); exports, backups or "
        "logs that include other users' data or secrets; deletion that leaves "
        "data reachable; path traversal in file storage; mass assignment of "
        "fields such as is_admin or owner_id from request bodies."),
    AttackClass(
        "ai-llm", "AI and LLM features",
        [r"\b(openai|anthropic|langchain|llama_index|ollama|groq|gemini|mistral|cohere)\b",
         r"\b(system_prompt|prompt|completion|chat\.completions|messages\.create)\b",
         r"\b(tool_call|function_call|tools=|agent)\b"],
        [r"(llm|ai|agent|prompt|chat|tool|assistant|rag|embedding)"],
        "Prompt injection: untrusted text (user input, web pages, files, emails, "
        "tool output) placed into a prompt where it can override instructions; "
        "model output trusted as code, SQL, shell, file paths, URLs or HTML "
        "without validation; tools the model can call that reach beyond what "
        "the user is allowed to do (excessive agency); secrets or other users' "
        "data placed in prompts or logs; no limit on model spend per user."),
    AttackClass(
        "client-side", "Browser and client-side code",
        [r"\b(innerHTML|outerHTML|dangerouslySetInnerHTML|document\.write|v-html|insertAdjacentHTML)\b",
         r"\b(postMessage|addEventListener\(['\"]message|localStorage|sessionStorage)\b",
         r"\beval\(|new Function\(|\bsetTimeout\(\s*['\"]"],
        [r"\.(js|jsx|ts|tsx|html|vue|svelte)$"],
        "DOM XSS (untrusted data into innerHTML, document.write, framework escape "
        "hatches, href/src with javascript: URLs); postMessage handlers that do "
        "not check event.origin; tokens kept in localStorage; prototype "
        "pollution through deep merge of request JSON; clickjacking (no "
        "frame-ancestors / X-Frame-Options on sensitive pages); secrets shipped "
        "in client bundles."),
    AttackClass(
        "supply-chain", "Dependencies, CI and release",
        [r"\b(dependencies|devDependencies|install_requires|requirements)\b",
         r"\b(on:\s*pull_request_target|actions/checkout|secrets\.|curl .*\|\s*(sh|bash))\b",
         r"\b(postinstall|preinstall|setup\.py|publish|twine|npm publish)\b"],
        [r"(package\.json|requirements.*\.txt|pyproject\.toml|setup\.py|go\.mod|cargo\.toml|"
         r"gemfile|pom\.xml|build\.gradle|\.github/workflows/|dockerfile|makefile)"],
        "CI workflows that run untrusted pull-request code with secrets "
        "(pull_request_target plus checkout of the PR head); secrets echoed to "
        "logs; actions or images referenced by mutable tag instead of digest; "
        "curl | sh during build; unpinned or typo-squatted dependencies; "
        "install hooks that execute code; release steps without provenance."),
    AttackClass(
        "cloud-deploy", "Cloud, containers and infrastructure as code",
        [r"\b(resource\s+\"aws_|google_|azurerm_|kind:\s*(Deployment|Pod|Role)|serverless)\b",
         r"\b(privileged:\s*true|0\.0\.0\.0/0|\"Action\":\s*\"\*\"|public-read|USER root)\b",
         r"^FROM\s"],
        [r"(\.tf$|dockerfile|docker-compose|k8s|kubernetes|helm|serverless|\.ya?ml$|iam)"],
        "Over-broad IAM (wildcard actions or resources); storage buckets or "
        "databases open to the internet; containers running as root or "
        "privileged; secrets baked into images or committed in config; security "
        "groups open to 0.0.0.0/0 on admin ports; debug modes enabled in "
        "production configuration."),
    AttackClass(
        "protocols-rpc", "APIs, RPC, queues and webhooks",
        [r"\b(grpc|protobuf|webhook|websocket|socket\.io|graphql|kafka|rabbitmq|celery|sqs|pubsub)\b",
         r"\b(hmac|signature|x-hub-signature|stripe-signature)\b",
         r"\b(pickle\.loads|yaml\.load|unserialize|ObjectInputStream|Marshal\.load)\b"],
        [r"(webhook|rpc|grpc|graphql|queue|worker|consumer|socket|\.proto$)"],
        "Webhooks accepted without verifying their signature or with a "
        "non-constant-time compare; replay without timestamps; GraphQL without "
        "depth or cost limits, or with introspection and auth gaps; unsafe "
        "deserialization of messages (pickle, yaml.load, Java serialization); "
        "queue consumers trusting message fields for authorization; SSRF where "
        "a URL from a request or message is fetched by the server."),
    AttackClass(
        "memory-safety", "Native code and memory safety",
        [r"\b(strcpy|strcat|sprintf|gets|memcpy|alloca|malloc|free)\s*\(",
         r"\bunsafe\s*\{", r"\b(ctypes|cffi|JNI|extern \"C\")\b"],
        [r"\.(c|h|cc|cpp|hpp|rs|go|zig)$"],
        "Buffer overflows from unchecked lengths; use-after-free and double "
        "free; integer overflow in size calculations; format strings built "
        "from input; unsafe Rust blocks whose invariants are not upheld; FFI "
        "boundaries that trust lengths or pointers from the other side."),
    AttackClass(
        "desktop-mobile", "Desktop, mobile and local IPC",
        [r"\b(AndroidManifest|exported=\"true\"|Info\.plist|CFBundleURLSchemes|electron|ipcMain|ipcRenderer)\b",
         r"\b(nodeIntegration:\s*true|contextIsolation:\s*false|webSecurity:\s*false)\b",
         r"\b(deeplink|deep_link|custom url scheme|named pipe|unix socket)\b"],
        [r"(androidmanifest\.xml|info\.plist|electron|preload|main\.(js|ts)|ipc)"],
        "Deep links and custom URL schemes that trigger actions without "
        "confirmation; exported Android components; Electron with "
        "nodeIntegration or without contextIsolation, or IPC handlers that "
        "run arbitrary paths or commands from the renderer; local servers "
        "listening on all interfaces without auth; secrets in local storage."),
    AttackClass(
        "resource-exhaustion", "Resource exhaustion and spend",
        [r"\b(upload|multipart|max_content_length|limit|rate.?limit|throttle|timeout)\b",
         r"\b(while\s+true|for\s*\(\s*;\s*;\s*\)|re\.compile|new RegExp)\b",
         r"\b(paginate|page_size|per_page|limit=)\b"],
        [r"(upload|api|route|handler|worker|queue|search)"],
        "Unbounded request bodies, uploads, pagination or batch sizes; "
        "regular expressions with catastrophic backtracking on user input; "
        "missing timeouts on outbound calls; expensive operations (model calls, "
        "emails, exports) with no per-user rate limit or quota; zip or XML "
        "bombs accepted for parsing."),
]
CLASS_BY_KEY = {c.key: c for c in CLASSES}

# The static scanner's kinds, mapped onto these classes.
STATIC_CLASS = {
    "sql_injection": "data-isolation", "command_injection": "data-isolation",
    "path_traversal": "data-isolation", "code_injection": "protocols-rpc",
    "deserialisation": "protocols-rpc", "hardcoded_secret": "supply-chain",
    "weak_hash": "web-auth", "timing_leak": "web-auth", "assert_auth": "web-auth",
    "weak_random": "web-auth", "tls_disabled": "protocols-rpc",
    "debug_server": "cloud-deploy",
}


# --- phase 1: recon ----------------------------------------------------------------

class Recon:
    def __init__(self, root):
        self.root = root
        self.languages = {}
        self.files = []
        self.manifests = []
        self.scores = {c.key: 0 for c in CLASSES}
        self.hits = {c.key: {} for c in CLASSES}

    def scan(self):
        count = 0
        for base, dirs, names in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(names):
                path = os.path.join(base, name)
                rel = os.path.relpath(path, self.root).replace("\\", "/")
                ext = os.path.splitext(name)[1].lower()
                if name.lower() == "dockerfile":
                    ext = ".dockerfile"
                if ext not in CODE_EXT:
                    continue
                count += 1
                if count > MAX_FILES_SCANNED:
                    return self
                self.files.append(rel)
                self.languages[CODE_EXT[ext]] = self.languages.get(CODE_EXT[ext], 0) + 1
                self._classify(path, rel)
        # .github is skipped by the dot-directory rule above but matters here.
        workflows = os.path.join(self.root, ".github", "workflows")
        if os.path.isdir(workflows):
            for name in sorted(os.listdir(workflows)):
                path = os.path.join(workflows, name)
                rel = os.path.relpath(path, self.root).replace("\\", "/")
                self.files.append(rel)
                self._classify(path, rel)
        return self

    def _classify(self, path, rel):
        try:
            with open(path, "rb") as fh:
                text = capped.read(fh, MAX_SCAN_BYTES)[:MAX_SCAN_BYTES].decode("utf-8", "replace")
        except OSError:
            return
        lower_rel = rel.lower()
        if re.search(CLASS_BY_KEY["supply-chain"].files[0], lower_rel):
            self.manifests.append(rel)
        for cls in CLASSES:
            score = 0
            for pattern in cls.signals:
                score += min(len(pattern.findall(text)), 20)
            if any(p.search(lower_rel) for p in cls.files):
                score += 3 if score else 1
            if score:
                self.scores[cls.key] += score
                self.hits[cls.key][rel] = score

    def relevant(self, limit):
        ranked = sorted((k for k, v in self.scores.items() if v >= 2),
                        key=lambda k: -self.scores[k])
        return ranked[:limit]

    def focus(self, key, n=FOCUS_FILES):
        hits = self.hits.get(key, {})
        return sorted(hits, key=lambda f: -hits[f])[:n]

    def summary(self):
        langs = ", ".join("%s (%d)" % kv for kv in
                          sorted(self.languages.items(), key=lambda kv: -kv[1])[:8])
        lines = ["Files examined: %d" % len(self.files),
                 "Languages: %s" % (langs or "none recognised")]
        if self.manifests:
            lines.append("Manifests and CI: %s" % ", ".join(self.manifests[:15]))
        lines.append("Attack-class signal (higher = more surface):")
        for key in sorted(self.scores, key=lambda k: -self.scores[k]):
            if self.scores[key]:
                lines.append("  %-20s %4d  e.g. %s" % (key, self.scores[key],
                                                      ", ".join(self.focus(key, 3))))
        return "\n".join(lines)


# --- json from model replies -------------------------------------------------------

def parse_json(text, want):
    """The last JSON value of type `want` (list or dict) in a reply."""
    if not text:
        return None
    candidates = re.findall(r"```(?:json)?\s*(.*?)```", text, re.S)
    candidates.append(text)
    decoder = json.JSONDecoder()
    for chunk in candidates:
        found = None
        for i, ch in enumerate(chunk):
            if ch not in "[{":
                continue
            try:
                value, _end = decoder.raw_decode(chunk[i:])
            except ValueError:
                continue
            if isinstance(value, want):
                found = value
            elif want is list and isinstance(value, dict) and isinstance(value.get("findings"), list):
                found = value["findings"]
        if found is not None:
            return found
    return None


# --- findings -----------------------------------------------------------------------

class Finding:
    def __init__(self, data, source):
        self.cls = str(data.get("class") or data.get("attack_class") or "").strip()
        self.title = str(data.get("title") or "untitled").strip()[:200]
        sev = str(data.get("severity") or "medium").lower().strip()
        self.severity = sev if sev in SEVERITIES else "medium"
        self.file = str(data.get("file") or data.get("path") or "").strip().replace("\\", "/")
        try:
            self.line = int(str(data.get("line") or 0).split("-")[0])
        except ValueError:
            self.line = 0
        self.evidence = str(data.get("evidence") or data.get("code") or "").strip()
        self.scenario = str(data.get("exploit") or data.get("scenario") or
                            data.get("exploit_scenario") or "").strip()
        self.fix = str(data.get("fix") or data.get("remediation") or "").strip()
        self.cwe = str(data.get("cwe") or "").strip()
        self.source = source
        self.verdict = NEEDS
        self.reason = ""
        self.proof = ""
        self.checks = []

    def fingerprint(self):
        norm = re.sub(r"\s+", " ", self.evidence).strip().lower()
        raw = "%s|%s|%s" % (self.cls, self.file.lower(), norm)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]

    def to_json(self):
        return {"id": self.fingerprint(), "class": self.cls, "title": self.title,
                "severity": self.severity, "file": self.file, "line": self.line,
                "cwe": self.cwe, "evidence": self.evidence, "exploit": self.scenario,
                "fix": self.fix, "verdict": self.verdict, "reason": self.reason,
                "proof": self.proof, "source": self.source, "checks": self.checks}


def _norm(text):
    return re.sub(r"\s+", " ", text).strip()


def ground(finding, root):
    """Is the quoted code really there? Fixes the line number when the quote
    is found nearby; returns the reason it is not grounded, or ''."""
    if not finding.file:
        return "no file given"
    path = os.path.normpath(os.path.join(root, finding.file))
    if os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) != os.path.abspath(root):
        return "file is outside the project"
    if not os.path.isfile(path):
        return "cited file does not exist"
    if not finding.evidence:
        return "no code quoted as evidence"
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return "cannot read cited file: %s" % exc
    # Models quote loosely in two harmless ways: they join consecutive lines
    # into one ("if x: f(y)" for an if and its body), and they swap quote
    # characters. Both are allowed for; changing the code itself is not.
    # So the whole file is flattened to one whitespace-normalised string, the
    # quote is looked for in it, and the hit is mapped back to a line.
    def flat(text):
        return _norm(text).replace("'", '"').replace("`", '"')

    quote = flat(finding.evidence)
    if not quote:
        return "no code quoted as evidence"
    starts, pieces, pos = [], [], 0
    for line in lines:
        piece = flat(line)
        starts.append(pos)
        pieces.append(piece)
        pos += len(piece) + 1
    joined = " ".join(pieces)
    # A long quote is matched on its first 200 characters: a model that
    # copies the line exactly but trims the end has still found the line.
    needle = quote[:200]
    hits = [m.start() for m in re.finditer(re.escape(needle), joined)]
    if not hits:
        return "the quoted code is not in %s (the hunter invented it)" % finding.file
    line_of = [bisect.bisect_right(starts, h) for h in hits]
    best = min(line_of, key=lambda n: abs(n - finding.line))
    finding.line = best
    finding.file = os.path.relpath(path, root).replace("\\", "/")
    return ""


def merge(findings):
    """Drop duplicates: same class, file and line within three, or same quote."""
    kept = []
    for f in findings:
        dup = None
        for k in kept:
            if f.file == k.file and (
                    (abs(f.line - k.line) <= 3 and (f.cls == k.cls or not f.cls or not k.cls))
                    or (_norm(f.evidence) and _norm(f.evidence) == _norm(k.evidence))):
                dup = k
                break
        if dup is None:
            kept.append(f)
        else:
            # Keep the first, but take what the duplicate knows that it does not.
            if SEVERITIES.index(f.severity) < SEVERITIES.index(dup.severity):
                dup.severity = f.severity
            dup.scenario = dup.scenario or f.scenario
            dup.fix = dup.fix or f.fix
            dup.cwe = dup.cwe or f.cwe
            if f.source not in dup.source:
                dup.source += "+" + f.source
    return kept


# --- prompts --------------------------------------------------------------------------

RECON_SYSTEM = """\
You are mapping a codebase for a security review. You only read; you cannot
change anything. Produce concise architecture notes: what the system does,
its components, where untrusted input enters (HTTP routes, CLI arguments,
files, messages, model output), the trust boundaries between components,
where secrets and user data live, and what authentication exists. Cite paths.
Keep it under 400 words. Plain markdown, no preamble."""

HUNTER_SYSTEM = """\
You are a security hunter auditing code its owner asked you to audit. You
cover exactly one attack class and ignore everything else. You only read; you
have no shell and no network, and you must not ask for them.

Find real, reachable vulnerabilities: untrusted input that reaches something
dangerous without an adequate check. Not style, not best-practice notes, not
"could be risky if". Trace the path from where the input enters to where it
does harm before you report it.

Every finding must quote the exact line of code it is about, copied
character for character from the file, with that file's path and line number.
A finding whose quote is not in the file is discarded automatically.

End your reply with a JSON array, and nothing after it:
```json
[{"title": "...", "severity": "critical|high|medium|low", "file": "path/from/root",
  "line": 42, "evidence": "the exact line of code", "cwe": "CWE-89",
  "exploit": "how an attacker triggers it, step by step",
  "fix": "the concrete change"}]
```
If you find nothing real, end with []. An empty array is a good result."""

VERIFIER_SYSTEM = """\
You are a skeptical security verifier. Someone claims the code below has a
vulnerability. Your job is to try to prove the claim wrong. You only read.

Check, by reading the actual code:
- Can an attacker really control the input? Follow it back to where it enters.
- Is there validation, escaping, parameterisation, an auth check, a framework
  default, or a configuration that stops it?
- Is the code reachable at all (dead code, tests, examples, dev-only)?

Verdicts:
- "rejected": you found the reason it is not exploitable, or it is not reachable.
- "confirmed": you traced a concrete path from attacker-controlled input to the
  harm and found nothing that stops it.
- "needs_validation": plausible, but it depends on runtime behaviour or
  configuration you cannot see by reading.

End your reply with one JSON object and nothing after it:
```json
{"verdict": "confirmed|needs_validation|rejected", "severity": "critical|high|medium|low",
 "reason": "the specific evidence, with file:line"}
```"""


# --- the run ---------------------------------------------------------------------------

class Budget:
    def __init__(self, calls):
        self.limit = calls
        self.used = 0

    def take(self):
        if self.used >= self.limit:
            return False
        self.used += 1
        return True

    @property
    def left(self):
        return self.limit - self.used


class Audit:
    """One audit run. `spawn(task, tool_names, system, label, max_steps)`
    returns (report text, steps) -- Agent.spawn, or a stand-in in tests."""

    def __init__(self, root, spawn, profile="standard", budget=None, out=None,
                 progress=None, prove=True, now=None, static=True, client=None):
        if profile not in PROFILES:
            raise ValueError("profile must be one of %s" % ", ".join(PROFILES))
        self.root = os.path.abspath(root)
        self.spawn = spawn
        self.profile = profile
        self.settings = PROFILES[profile]
        self.budget = Budget(budget or self.settings["budget"])
        self.out = out or default_out(self.root)
        self.progress = progress or (lambda *_: None)
        self.prove = prove
        self.static = static
        self.client = client         # to notice a provider that has stopped answering
        self.halted = ""
        self.now = now or time.time
        self.findings = []
        self.rejected = []
        self.ledger = {}
        self.notes = ""
        self.recon = None
        self.started = self.now()

    def _call(self, task, system, label):
        if self.halted or not self.budget.take():
            return None
        if self.client is not None:
            self.client.last_error = None
        try:
            report, _steps = self.spawn(task, READ_ONLY, system, label,
                                        max_steps=self.settings["steps"])
        except TypeError:
            report, _steps = self.spawn(task, READ_ONLY, system, label)
        except Exception as exc:          # one agent failing must not end the audit
            return "(agent failed: %s)" % exc
        error = getattr(self.client, "last_error", None) if self.client is not None else None
        if error and error.startswith("rate limited"):
            # Every further call would fail the same way: stop paying for them.
            self.halted = error
            self.progress("stopped", error)
            return None
        return report or ""

    # phase 1
    def run_recon(self):
        self.progress("recon", "mapping the project")
        self.recon = Recon(self.root).scan()
        classes = self.recon.relevant(self.settings["classes"])
        for key in CLASS_BY_KEY:
            self.ledger[key] = {"title": CLASS_BY_KEY[key].title,
                                "signal": self.recon.scores[key],
                                "status": "queued" if key in classes else "not relevant here",
                                "focus": self.recon.focus(key) if key in classes else [],
                                "candidates": 0}
        summary = self.recon.summary()
        notes = self._call("Map this codebase for a security review.\n\n"
                           "What a file scan found:\n" + summary, RECON_SYSTEM, "recon")
        self.notes = (notes or "").strip() or "(no architecture notes: budget or model unavailable)"
        return classes

    # phase 2
    def run_hunt(self, classes):
        seeds = self._static_seeds()
        found = list(seeds)
        for wave in range(1, self.settings["waves"] + 1):
            for key in classes:
                cls = CLASS_BY_KEY[key]
                if self.budget.left <= 0 or self.halted:
                    self.ledger[key]["status"] = "skipped: %s" % (self.halted or "budget")
                    continue
                self.progress("hunt", "wave %d: %s" % (wave, key))
                known = [f for f in found if f.cls == key]
                task = self._hunter_task(cls, wave, known)
                reply = self._call(task, HUNTER_SYSTEM, "hunt:" + key)
                if reply is None:
                    self.ledger[key]["status"] = "skipped: %s" % (self.halted or "budget")
                    continue
                items = parse_json(reply, list) or []
                for item in items:
                    if isinstance(item, dict):
                        f = Finding(item, "hunter:%s:wave%d" % (key, wave))
                        f.cls = f.cls if f.cls in CLASS_BY_KEY else key
                        found.append(f)
                        self.ledger[key]["candidates"] += 1
                self.ledger[key]["status"] = "hunted (%d wave%s)" % (wave, "" if wave == 1 else "s")
        return found

    def _hunter_task(self, cls, wave, known):
        lines = ["Attack class: %s -- %s" % (cls.key, cls.title), "",
                 "What to look for:", cls.checklist, "",
                 "Architecture notes:", self.notes[:3000], "",
                 "Start with these files (most signal first); grep for more:"]
        lines += ["  " + f for f in self.ledger[cls.key]["focus"]] or ["  (no obvious files; search)"]
        if wave > 1:
            lines += ["", "This is a second pass. These were already found; do not "
                      "report them again, look in different files and code paths:"]
            lines += ["  - %s:%d %s" % (f.file, f.line, f.title) for f in known[:30]] or ["  (none)"]
        return "\n".join(lines)

    def _static_seeds(self):
        """Python patterns the static scanner knows, proven by execution."""
        seeds = []
        if not self.static:
            return seeds
        try:
            from . import cyber, cyberproof
            candidates = cyber.scan(self.root)
        except Exception:
            return seeds
        if not candidates:
            return seeds
        proven = {}
        if self.prove:
            self.progress("prove", "%d static candidates, proving by execution" % len(candidates))
            try:
                kept, _dropped = cyberproof.verify(candidates, self.root)
                proven = {id(f): f for f in kept}
            except Exception:
                proven = {}
        for c in candidates:
            f = Finding({"title": c.title, "severity": c.severity,
                         "file": os.path.relpath(c.path, self.root).replace("\\", "/"),
                         "line": c.line, "evidence": c.snippet.strip(), "cwe": c.cwe,
                         "fix": getattr(c, "fix", "")},
                        "static:" + c.kind)
            f.cls = STATIC_CLASS.get(c.kind, "data-isolation")
            if id(c) in proven and c.verdict in (cyber.PROVEN, cyber.CONFIRMED):
                f.verdict = CONFIRMED
                f.reason = ("proven by executing a proof of concept against a throwaway copy"
                            if c.verdict == cyber.PROVEN else
                            "decided by the code itself (e.g. a literal secret)")
                f.proof = c.proof or ""
                f.checks.append("execution:%s" % c.verdict)
            seeds.append(f)
        return seeds

    # phase 3 (+5)
    def run_validate(self, found):
        grounded = []
        for f in found:
            problem = ground(f, self.root)
            if problem:
                f.verdict, f.reason = REJECTED, problem
                f.checks.append("grounding: failed")
                self.rejected.append(f)
            else:
                f.checks.append("grounding: quote found at line %d" % f.line)
                grounded.append(f)
        unique = merge(grounded)
        for f in unique:
            if f.verdict == CONFIRMED and f.proof:
                continue                      # execution outranks opinion
            self.progress("validate", "%s %s:%d" % (f.cls, f.file, f.line))
            self._verify(f, "verifier")
        if self.settings["recheck"]:
            for f in [f for f in unique if f.verdict == CONFIRMED and not f.proof]:
                self.progress("re-verify", "%s:%d" % (f.file, f.line))
                before = f.verdict
                self._verify(f, "re-verifier", second=True)
                if f.verdict != CONFIRMED and before == CONFIRMED:
                    f.verdict = NEEDS
                    f.reason = "verifiers disagree: " + f.reason
        self.findings = [f for f in unique if f.verdict != REJECTED]
        self.rejected += [f for f in unique if f.verdict == REJECTED]

    def _verify(self, f, label, second=False):
        task = ("Claimed vulnerability (%s):\n%s\n\nFile: %s line %d\nQuoted code: %s\n"
                "Claimed exploit: %s\n\nRead the code and try to prove this wrong."
                % (f.cls, f.title, f.file, f.line, f.evidence, f.scenario or "(none given)"))
        reply = self._call(task, VERIFIER_SYSTEM, label + ":" + f.cls)
        if reply is None:
            if not second:
                f.verdict = NEEDS
                f.reason = ("not verified: " + self.halted if self.halted else
                            "not verified: the agent-call budget ran out")
            f.checks.append("%s: skipped (budget)" % label)
            return
        result = parse_json(reply, dict) or {}
        verdict = str(result.get("verdict", "")).strip().lower()
        if verdict not in (CONFIRMED, NEEDS, REJECTED):
            verdict = NEEDS
            result.setdefault("reason", "verifier gave no usable verdict")
        f.checks.append("%s: %s" % (label, verdict))
        if second:
            if verdict != CONFIRMED:
                f.verdict = verdict if verdict == REJECTED else NEEDS
                f.reason = str(result.get("reason", ""))[:1200]
            return
        f.verdict = verdict
        f.reason = str(result.get("reason", ""))[:1200]
        sev = str(result.get("severity", "")).lower()
        if sev in SEVERITIES:
            f.severity = sev

    # phases 4 and 6
    def write(self):
        os.makedirs(self.out, exist_ok=True)
        previous = load_previous(self.out)
        current_ids = {f.fingerprint() for f in self.findings}
        fixed = []
        for old in previous:
            if old.get("verdict") != CONFIRMED or old.get("id") in current_ids:
                continue
            still = Finding(old, "previous")
            if ground(still, self.root):          # the quoted code is gone
                fixed.append(old)

        def by_severity(f):
            return (SEVERITIES.index(f.severity), f.file, f.line)

        findings = sorted(self.findings, key=by_severity)
        doc = {"project": self.root, "profile": self.profile,
               "agent_calls": self.budget.used, "budget": self.budget.limit,
               "seconds": round(self.now() - self.started, 1),
               "findings": [f.to_json() for f in findings],
               "rejected": [f.to_json() for f in self.rejected],
               "fixed_since_last_run": fixed}
        _dump(os.path.join(self.out, "findings.json"), doc)
        _dump(os.path.join(self.out, "coverage-ledger.json"), self.ledger)
        _text(os.path.join(self.out, "architecture.md"),
              "# Architecture notes\n\n%s\n\n## File scan\n\n```\n%s\n```\n"
              % (self.notes, self.recon.summary() if self.recon else ""))
        _text(os.path.join(self.out, "REPORT.md"), self._report(findings, fixed))
        _text(os.path.join(self.out, "FINDINGS-DETAIL.md"),
              _details("Confirmed findings", [f for f in findings if f.verdict == CONFIRMED]))
        _text(os.path.join(self.out, "NEEDS-VALIDATION.md"),
              _details("Needs validation", [f for f in findings if f.verdict == NEEDS],
                       intro="Plausible, but not established by reading alone. Check each "
                             "one by running it against a local copy, or re-run with "
                             "the deep profile."))
        return doc

    def _report(self, findings, fixed):
        confirmed = [f for f in findings if f.verdict == CONFIRMED]
        needs = [f for f in findings if f.verdict == NEEDS]
        lines = ["# Security audit", "",
                 "Project: `%s`  " % self.root,
                 "Profile: %s, %d of %d agent calls used, %.0fs" % (
                     self.profile, self.budget.used, self.budget.limit, self.now() - self.started),
                 "",
                 "| | count |", "|---|---|",
                 "| confirmed | %d |" % len(confirmed),
                 "| needs validation | %d |" % len(needs),
                 "| rejected (incl. invented quotes) | %d |" % len(self.rejected),
                 "| fixed since last run | %d |" % len(fixed), ""]
        if confirmed:
            lines += ["## Confirmed", ""]
            for f in confirmed:
                lines.append("- **[%s] %s** `%s:%d` (%s)%s" % (
                    f.severity.upper(), f.title, f.file, f.line, f.cls,
                    " -- proven by execution" if f.proof else ""))
            lines.append("")
        if needs:
            lines += ["## Needs validation", ""]
            for f in needs:
                lines.append("- [%s] %s `%s:%d`" % (f.severity, f.title, f.file, f.line))
            lines.append("")
        if fixed:
            lines += ["## Fixed since the last run", ""]
            lines += ["- %s `%s`" % (o.get("title"), o.get("file")) for o in fixed]
            lines.append("")
        lines += ["## Coverage", "", "| class | signal | status | candidates |", "|---|---|---|---|"]
        for key, row in self.ledger.items():
            lines.append("| %s | %d | %s | %d |" % (key, row["signal"], row["status"], row["candidates"]))
        if self.halted:
            lines += ["", "**Stopped early:** %s. Re-run later to finish." % self.halted]
        lines += ["", "One run does not find everything: run it again, or with the deep "
                  "profile, and compare. Only this project's files were read; nothing "
                  "was executed except proofs for Python findings, in a throwaway copy."]
        return "\n".join(lines) + "\n"

    def run(self):
        classes = self.run_recon()
        found = self.run_hunt(classes)
        self.run_validate(found)
        return self.write()


def _details(title, findings, intro=""):
    lines = ["# %s" % title, ""]
    if intro:
        lines += [intro, ""]
    if not findings:
        lines.append("None.")
    for f in findings:
        lines += ["## [%s] %s" % (f.severity.upper(), f.title), "",
                  "- **Where:** `%s:%d`" % (f.file, f.line),
                  "- **Class:** %s%s" % (f.cls, (" (%s)" % f.cwe) if f.cwe else ""),
                  "- **Verdict:** %s -- %s" % (f.verdict, f.reason or "(no reason given)"),
                  "", "```", f.evidence, "```", ""]
        if f.scenario:
            lines += ["**How it is exploited:** %s" % f.scenario, ""]
        if f.proof:
            lines += ["**Proof (executed):**", "", "```", f.proof.strip()[:3000], "```", ""]
        if f.fix:
            lines += ["**Fix:** %s" % f.fix, ""]
        lines += ["Checks: %s" % "; ".join(f.checks), ""]
    return "\n".join(lines)


def _dump(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def _text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def default_out(root):
    """~/.ajna/audits/<project>/run-N, the next free N."""
    base = os.path.join(os.path.expanduser("~"), ".ajna", "audits",
                        os.path.basename(os.path.abspath(root)) or "project")
    n = 1
    while os.path.exists(os.path.join(base, "run-%d" % n)):
        n += 1
    return os.path.join(base, "run-%d" % n)


def load_previous(out):
    """Findings of the most recent earlier run next to `out`."""
    parent = os.path.dirname(os.path.abspath(out))
    me = os.path.basename(os.path.abspath(out))
    runs = []
    if os.path.isdir(parent):
        for name in os.listdir(parent):
            m = re.match(r"^run-(\d+)$", name)
            if m and name != me and os.path.isfile(os.path.join(parent, name, "findings.json")):
                runs.append((int(m.group(1)), name))
    if not runs:
        return []
    try:
        with open(os.path.join(parent, max(runs)[1], "findings.json"), encoding="utf-8") as fh:
            return json.load(fh).get("findings", [])
    except (OSError, ValueError):
        return []


def summary_line(doc):
    counts = {CONFIRMED: 0, NEEDS: 0}
    for f in doc["findings"]:
        counts[f["verdict"]] = counts.get(f["verdict"], 0) + 1
    return ("%d confirmed, %d need validation, %d rejected, %d fixed since last run "
            "(%d agent calls)" % (counts[CONFIRMED], counts[NEEDS], len(doc["rejected"]),
                                  len(doc["fixed_since_last_run"]), doc["agent_calls"]))
