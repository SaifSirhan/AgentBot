"""
Central config — reads API keys from a JSON file the user edits via the GUI,
falling back to environment variables.

Location: %APPDATA%\\Kestrel\\config.json
"""
import os
import json

APP_DIR = os.path.join(os.environ.get("APPDATA", ""), "Kestrel")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULTS = {
    "TRIGGERS": [],
    "RAG_AUTO_INDEX_FOLDERS": [
        
        
        
    ],
    # Where conversation/facts/mood/RAG/state live. Empty = %LOCALAPPDATA%\Kestrel\AgentMemory.
    # Point it at a dedicated drive (e.g. D:\AgentBrain); the environment
    # variable of the same name overrides the file.
    "AGENT_MEMORY_DIR": "",
    # Semicolon-separated execute_python writable roots. Empty uses the
    # project, Downloads, Documents and Desktop directories.
    "PYTHON_SANDBOX_ROOTS": "",
    # Per-turn tool exposure (capability roadmap Phase 2). "all" advertises the
    # whole catalog; "retrieval" keeps the core floor, anything the request names
    # outright, and TOOL_ROUTING_K vector matches. "retrieval" ships because the
    # same-commit A/B at 30465d7 beat "all" on both selection and formatting, and
    # only K=8 fits the §5.3 advertised-array gate. An unrecognised value fails
    # open to "all" so a typo cannot starve a turn of a tool.
    "TOOL_ROUTING_MODE": "retrieval",
    # Rows retrieval may pull in. Empty uses prompt_router.RETRIEVAL_K.
    "TOOL_ROUTING_K": "",
    # Per-turn tool payload limits (roadmap Phase 3). Blank means no limit:
    # every advertised tool ships with its full description, exactly as before
    # these keys existed. Set them to make a turn drop the priciest optional
    # tools first and shorten the rest to their briefs; a budget typo is read
    # as "no budget" rather than as a limit of one.
    "TOOL_BUDGET_MAX_TOOLS": "",
    "TOOL_BUDGET_MAX_CHARS": "",
    # One client: deepseek-flash serves text, vision and search/fetch.
    "DEEPSEEK_API_KEY": "",
    "CRAWLBASE_KEY": "",
    "FIRECRAWL_KEY": "",
    "TYPEFULLY_KEY": "",
    "INSTAGRAM_ENABLED": False,
    "INSTAGRAM_USERNAME": "",
    "INSTAGRAM_PASSWORD": "",
    "INSTAGRAM_PROXY": "",
    "INSTAGRAM_POLL_INTERVAL": 15,
    "TELEGRAM_BOT_TOKEN": "",
    "TELEGRAM_USER_ID": "",
    "TELEGRAM_API_ID": "",
    "TELEGRAM_API_HASH": "",
    
    # TTS backend: "kokoro" (local). "none" disables speech output.
    "TTS_BACKEND": "kokoro",
    "TTS_ENABLED": "true",
    "TTS_AUTO_SPEAK": "true",
    "TTS_VOICE": "af_heart",
    "TTS_SPEED": "1.0",
    "TTS_LANG": "a",
    "TTS_MAX_CHARS": "0",
# Section 4 — restricted browser agent. Disabled until both the flag and at
# least one HTTPS origin allowlist entry are set. Vision sends screenshots to
# an external model, so it stays off until explicitly enabled.
"BROWSER_ENABLED": True,
"BROWSER_ALLOWED_ORIGINS": "https://example.com,https://quotes.toscrape.com",
"BROWSER_HEADLESS": False,
"BROWSER_MAX_STEPS": 15,
"BROWSER_TASK_TIMEOUT": 180,
"BROWSER_APPROVAL_TIMEOUT": 120,
"BROWSER_VISION_ENABLED": False,
"BROWSER_VISION_MODEL": "deepseek-flash",
# Option 3 — wake word. Off until a VEX ONNX model is trained; F9
# push-to-talk remains available.
    "WAKE_WORD_ENABLED": False,
    "WAKE_WORD_MODEL": "vex",
    "WAKE_WORD_THRESHOLD": 0.5,
    "WAKE_WORD_DEVICE": "",
    "WAKE_WORD_COOLDOWN": 1.5,
    # Optional STT microphone index or name. Empty = auto-pick a physical
    # microphone, skipping VB-Audio/CABLE and other loopback devices.
    "MIC_DEVICE": "",
    # How long a wake-word trigger listens before auto-releasing F9.
    "WAKE_RECORD_MS": 3500,
    # Hands-free loop: after each reply the mic reopens without the wake
    # word. 60s of silence pauses it and re-arms the wake word. /continuous
    # toggles it at runtime.
    "CONTINUOUS_LISTENING": False,
# Option A — proactive thoughts. Off by default: when enabled, a screenshot
# is sent to the vision model every two hours.
"SPONTANEOUS_THOUGHTS_ENABLED": False,
# The standing-goal clock only runs while the GUI process is alive, so a reboot stops it.
# Off by default: turning it on writes a per-user Startup entry, which is persistence and
# should be an explicit request. Unchecking it removes that entry again.
"GOAL_CLOCK_START_AT_LOGON": False,
# Phase 6c — GUI motion (pulses, fades, transitions). When false, every
# animated element renders in its final state immediately.
"ANIMATIONS_ENABLED": True,
# GUI theme file under themes/ (holographic_dark | brutalist | crt_green).
"GUI_THEME": "holographic_dark",
    # Phase 12 — the nightly cycle. Off by default like every ambient sense: nothing
    # runs unattended until the user turns it on (roadmap §0 rule 9). Ceilings are
    # counted in code from what the legs actually did, never estimated in a prompt,
    # and SLEEP_MAX_SECONDS bounds the cycle so a hung leg cannot hold the slot.
    "SLEEP_ENABLED": False,
    "SLEEP_CRON": "30 3 * * *",
    "SLEEP_CATCHUP": True,
    "SLEEP_LESSONS": True,
    # The curriculum leg stays off: its sandbox writes to C:\Temp\AgentSandbox, which
    # is outside the cycle's write jail, so enabling it only logs a refusal for now.
    "SLEEP_CURRICULUM": False,
    "SLEEP_MAX_LLM_CALLS": "2",
    "SLEEP_MAX_TOKENS": "4000",
    "SLEEP_MAX_SECONDS": "600",
    "SLEEP_MAX_ARTIFACTS": "4",
    # Not a knob. Any other value is written back to "deny" and the attempt is named in
    # the morning report: a permission given in words is not revoked by a typo in JSON.
    "SLEEP_OUTBOUND": "deny",
    # The Qoder tier a delegated run bills, passed to the CLI as -m. Blank means
    # the CLI decides, which measured "auto" and spent credits on a run that
    # never chose a tier. Set it to a name from `qodercli --list-models`.
    "QODER_MODEL": "",
}


def _ensure_dir():
    try:
        os.makedirs(APP_DIR, exist_ok=True)
    except Exception:
        pass


def load_config():
    """Return dict of config values. Missing keys use DEFAULTS."""
    _ensure_dir()
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass
    # Env vars override file (so power users can keep using setx)
    for k in list(cfg.keys()):
        env_val = os.environ.get(k)
        if env_val:
            cfg[k] = env_val
    return cfg


def _read_config_file(path=None):
    target = os.fspath(path or CONFIG_PATH)
    diagnostic = {
        "status": "healthy",
        "category": "ok",
        "line": None,
        "column": None,
    }
    try:
        with open(target, "r", encoding="utf-8") as f:
            values = json.load(f)
    except FileNotFoundError:
        diagnostic["category"] = "missing"
        return {}, diagnostic
    except PermissionError:
        diagnostic.update(status="degraded", category="permission")
        return {}, diagnostic
    except UnicodeDecodeError:
        diagnostic.update(status="degraded", category="decoding")
        return {}, diagnostic
    except json.JSONDecodeError as exc:
        diagnostic.update(
            status="degraded", category="json_syntax",
            line=exc.lineno, column=exc.colno)
        return {}, diagnostic
    except OSError:
        diagnostic.update(status="degraded", category="read_error")
        return {}, diagnostic
    if not isinstance(values, dict):
        diagnostic.update(status="degraded", category="wrong_root")
        return {}, diagnostic
    return values, diagnostic


def inspect_config(path=None):
    """Return non-secret config diagnostics without creating directories."""
    _values, diagnostic = _read_config_file(path)
    return diagnostic


def inspect_storage(memory_dir=None, config_path=None):
    """Return AgentMemory accessibility diagnostics without writing."""
    if memory_dir is None:
        values, _diagnostic = _read_config_file(config_path)
        configured = os.environ.get("AGENT_MEMORY_DIR") or values.get(
            "AGENT_MEMORY_DIR") or ""
        if not isinstance(configured, str):
            return {"status": "unavailable", "category": "invalid_path"}
        if configured.strip():
            path = os.path.abspath(os.path.expandvars(
                os.path.expanduser(configured.strip())))
        else:
            path = DEFAULT_MEMORY_DIR
    else:
        path = os.fspath(memory_dir)

    if not os.path.exists(path):
        return {"status": "degraded", "category": "missing"}
    if not os.path.isdir(path):
        return {"status": "unavailable", "category": "not_directory"}
    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        return {"status": "unavailable", "category": "inaccessible"}
    return {"status": "healthy", "category": "ok"}


def save_config(cfg):
    """Write dict to disk."""
    _ensure_dir()
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        return True, None
    except Exception as e:
        return False, str(e)


def write_keys(updates):
    """Merge the named keys into the config file and keep every other entry.

    ``save_config`` writes whatever dict it is handed, and the dict
    ``load_config`` returns has environment variables overlaid on the file, so a
    caller that round-trips it bakes env-only secrets into the plaintext file.
    This reads the file itself instead, and refuses a file it cannot parse rather
    than replacing an unreadable config with a two-key one.
    """
    _ensure_dir()
    if not isinstance(updates, dict) or not updates:
        return False, "updates must be a non-empty dict"
    values, diagnostic = _read_config_file()
    if os.path.exists(CONFIG_PATH) and diagnostic.get("category") != "ok":
        return False, "config file is not safe to rewrite: " + str(
            diagnostic.get("category"))
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({**values, **updates}, f, indent=2)
        return True, None
    except Exception as e:
        return False, str(e)


def get(key, default=""):
    return load_config().get(key, default)


DEFAULT_MEMORY_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "Kestrel", "AgentMemory",
)


def memory_dir():
    """Return the active AgentMemory directory, creating it when possible."""
    configured = (load_config().get("AGENT_MEMORY_DIR") or "").strip()
    if configured:
        path = os.path.abspath(os.path.expandvars(os.path.expanduser(configured)))
    else:
        path = DEFAULT_MEMORY_DIR
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


def memory_path(*parts):
    """Return a path inside the active AgentMemory directory."""
    return os.path.join(memory_dir(), *parts)
    
    