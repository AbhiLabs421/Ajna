"""Configuration: layered resolution from defaults -> file -> env -> CLI flags."""

import json
import os

HOME_DIR = os.path.join(os.path.expanduser("~"), ".ajna")
CONFIG_PATH = os.path.join(HOME_DIR, "config.json")
SESSION_DIR = os.path.join(HOME_DIR, "sessions")

# Provider presets. `kind` selects the wire protocol implementation.
PROVIDERS = {
    "ollama": {
        "kind": "ollama",
        "base_url": "https://ollama.com",
        "key_env": "OLLAMA_API_KEY",
        "default_model": "gpt-oss:120b",
    },
    "ollama-local": {
        "kind": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "key_env": "OLLAMA_API_KEY",
        "default_model": "qwen3:8b",
    },
    "openai": {
        "kind": "openai",
        "base_url": "https://api.openai.com",
        "key_env": "OPENAI_API_KEY",
        "default_model": "gpt-4o-mini",
    },
    "anthropic": {
        "kind": "anthropic",
        "base_url": "https://api.anthropic.com",
        "key_env": "ANTHROPIC_API_KEY",
        "default_model": "claude-sonnet-4-5",
    },
    "groq": {
        "kind": "openai",
        "base_url": "https://api.groq.com/openai",
        "key_env": "GROQ_API_KEY",
        "default_model": "openai/gpt-oss-20b",
    },
    "together": {
        "kind": "openai",
        "base_url": "https://api.together.xyz",
        "key_env": "TOGETHER_API_KEY",
        "default_model": "Qwen/Qwen2.5-Coder-32B-Instruct",
    },
    "openrouter": {
        "kind": "openai",
        "base_url": "https://openrouter.ai/api",
        "key_env": "OPENROUTER_API_KEY",
        "default_model": "qwen/qwen-2.5-coder-32b-instruct",
    },
}

DEFAULTS = {
    "provider": "ollama",
    "base_url": "",          # blank -> take from provider preset
    "api_key": "",
    "model": "",             # blank -> take from provider preset
    "small_model": "gpt-oss:20b",   # used for compaction / titles
    "temperature": 0.3,
    "max_tokens": 8192,
    "context_tokens": 120000,
    "compact_at": 0.75,      # fraction of context before auto-compaction
    "stream": True,
    "max_steps": 60,         # tool-loop safety valve
    "timeout": 300,
    "color": "auto",         # auto | always | never
    "auto_approve": [],      # persisted permission rules, e.g. "shell:git *"
    "yolo": False,           # skip all permission prompts
    "mcp_servers": {},       # name -> {url, headers} or {command, args, env, cwd}; disabled
    "checkpoints": True,     # snapshot files before changing them, for /undo
    "shell": "",             # "" = ask once, then powershell | cmd | bash | sh | auto
    "search_provider": "",   # "" = your key, else free ones; brave | tavily | serper | google | exa | duckduckgo | searxng | wikipedia | off
    "search_api_key": "",    # or set the provider's own env var
    "search_cx": "",         # google custom search engine id
    "searxng_url": "",       # self-hosted SearXNG, no key needed
    "hooks": {},             # after_edit / after_turn commands
    "api_key_required": None,  # None = decide from the endpoint; False = never ask
    "require_proof": False,  # a fix must be demonstrated with `prove` before it is claimed
    "language": "",          # hinglish | hindi | english | auto | free text
    "tool_set": "lean",      # lean: core tools + those a task needs | all: every schema, every request
}


class Config(dict):
    """A dict with attribute access and layered loading."""

    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key)

    def __setattr__(self, key, value):
        self[key] = value

    @property
    def kind(self):
        return PROVIDERS.get(self["provider"], PROVIDERS["ollama"])["kind"]

    def save(self):
        os.makedirs(HOME_DIR, exist_ok=True)
        # Only persist keys that differ from defaults, keeps the file readable.
        out = {k: v for k, v in self.items() if k in DEFAULTS and v != DEFAULTS[k]}
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=2)
        os.replace(tmp, CONFIG_PATH)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass  # best effort; Windows ACLs differ


def save_setting(key, value):
    """Change one setting in the user's file and leave the rest as it is.

    `Config.save` writes what is in force, which includes a key that came from
    the environment or the command line; registering a server must not put
    that on disk.
    """
    os.makedirs(HOME_DIR, exist_ok=True)
    kept = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            kept = json.load(fh)        # unreadable: say so, never overwrite it
        if not isinstance(kept, dict):
            raise ValueError("%s does not hold settings" % CONFIG_PATH)
    kept[key] = value
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(kept, fh, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, CONFIG_PATH)


def bundled():
    """Settings baked in when this copy was built for someone.

    `package.py --proxy ...` writes `ajna/_bundled.py` into the artefact, so
    a colleague can be handed one .exe and run it with nothing to configure:
    it already knows which machine is lending it a model.

    It sits *below* the user's own config on purpose. Whoever receives the
    build must be able to point it somewhere else without rebuilding, and a
    baked-in value that cannot be overridden is not a default, it is a
    restriction.
    """
    try:
        from . import _bundled
    except ImportError:
        return {}
    values = getattr(_bundled, "DEFAULTS", None)
    return dict(values) if isinstance(values, dict) else {}


def load(overrides=None):
    """Resolve configuration.

    Precedence: CLI > env > the user's config file > anything baked into this
    build > the provider preset.
    """
    cfg = Config(DEFAULTS)
    cfg.update(bundled())

    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as fh:
                cfg.update(json.load(fh))
        except (OSError, ValueError):
            pass  # a corrupt config should never block startup

    # Another provider for this run (--provider, AJNA_PROVIDER): the saved
    # address, key and model belong to the saved one. Kept, they sent requests
    # to the old address, or one company's key to another.
    asked = (overrides or {}).get("provider") or os.environ.get("AJNA_PROVIDER")
    if asked and asked != cfg["provider"]:
        for key in ("base_url", "api_key", "model", "small_model", "api_key_required"):
            cfg[key] = DEFAULTS[key]

    for key in DEFAULTS:
        env = os.environ.get("AJNA_" + key.upper())
        if env is not None:
            cfg[key] = _coerce(DEFAULTS[key], env)

    if overrides:
        cfg.update({k: v for k, v in overrides.items() if v is not None})

    preset = PROVIDERS.get(cfg["provider"], PROVIDERS["ollama"])
    if not cfg["base_url"]:
        cfg["base_url"] = preset["base_url"]
    if not cfg["model"]:
        cfg["model"] = preset["default_model"]
    if not cfg["api_key"]:
        cfg["api_key"] = os.environ.get(preset["key_env"], "")
    if preset["kind"] != "ollama" and cfg["small_model"] == DEFAULTS["small_model"]:
        cfg["small_model"] = cfg["model"]       # that default only exists at ollama
    cfg["base_url"] = cfg["base_url"].rstrip("/")
    return cfg


LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]",
               "host.docker.internal")


def needs_key(cfg):
    """Whether this endpoint actually requires an API key.

    Demanding one unconditionally was wrong twice over. `ollama-local` never
    wanted a key, and neither does an OpenAI-compatible server the user runs
    themselves — LM Studio, vLLM, llama.cpp, Ollama's own OpenAI endpoint, a
    company's internal gateway. Being asked for a credential that does not
    exist, on every start, with no way to say "there isn't one", is a bug.

    So: an explicit `api_key_required: false` settles it, a local or private
    address never needs one, and a base_url the user set themselves is
    presumed to be theirs.
    """
    if cfg.get("api_key"):
        return False
    if cfg.get("api_key_required") is False:
        return False

    base = (cfg.get("base_url") or "").strip().lower()
    host = base.split("//", 1)[-1].split("/", 1)[0].split(":")[0]
    if host in LOCAL_HOSTS or host.endswith(".local"):
        return False
    if _is_private(host):
        return False

    preset = PROVIDERS.get(cfg.get("provider"), {})
    if base and base != (preset.get("base_url") or "").lower():
        # A base_url the user supplied is their own server; warn, do not block.
        return False
    return True


def _is_private(host):
    """A LAN address — someone's own machine on their own network."""
    parts = host.split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return False
    a, b = int(parts[0]), int(parts[1])
    return (a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)
            or a == 127)


def _coerce(template, raw):
    """Cast an env-var string to the type of its default."""
    if isinstance(template, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(template, int):
        try:
            return int(raw)
        except ValueError:
            return template
    if isinstance(template, float):
        try:
            return float(raw)
        except ValueError:
            return template
    if isinstance(template, list):
        return [p for p in raw.split(",") if p]
    return raw
