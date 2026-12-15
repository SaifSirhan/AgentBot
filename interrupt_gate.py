"""The interruption gate: may this reach the operator right now?

`presence.py` answers whether a human is at this machine. This module turns that
answer into a decision about an interruption, and holds what it refuses so the
operator reads it once on return instead of never.

Three things this deliberately does not do. It never sends anything anywhere --
the verdict only ever gates a message already bound for this screen. It never
speaks, never builds a prompt, and never decides from the *content* of an
interruption; carrier and physical state are the whole model, because inferring
importance from stranger-written text is the same mistake the 2026-12-15 prompt
review caught. Held text reaches a human or nobody, never the system prompt.

The one asymmetric ruling is fail-open on an unreadable sensor. Silence from a
ctypes failure is invisible and reads as a dead schedule; chattiness is obvious
and self-correcting. Outbound effects fail closed for the opposite reason: the
cost of guessing wrong there leaves the machine.
"""
from __future__ import annotations

import time

import presence

LEVELS = {
    "answer": "now",       # a reply to the operator: never withheld
    "wake_ack": "now",     # acknowledging the wake word proves presence
    "reminder": "now",     # a time the operator chose themselves
    "event_result": "soon",
    "thought": "soon",
}

# The set the tests iterate, and the only place the word "soon" is spelled once.
GATED_CARRIERS = frozenset(k for k, v in LEVELS.items() if v == "soon")

# The buckets come from the sensor rather than being restated here: two copies of
# "how long is away" is how a gate starts disagreeing with the thing it reads.
ACTIVE_MAX_SECONDS = presence.ACTIVE_MAX_SECONDS
IDLE_MAX_SECONDS = presence.IDLE_MAX_SECONDS

# Queue bounds. A gate that holds without limit turns a weekend away into an
# unbounded file, and a digest nobody can read in one screen is not a digest.
MAX_HELD = 12
MAX_PER_CARRIER = 4
MAX_ITEM_CHARS = 220
MAX_DECISIONS = 50
HOLD_EXPIRE_SECONDS = 8 * 3600
MAX_DIGEST_ITEMS = 3
MAX_DIGEST_CHARS = 700
OVERRIDE_SECONDS = 3600

# An operator's word, not a reading. Written by `set_override` and expired here.
_override = {"mode": "", "until": 0.0}


def store_path():
    """Where held interruptions live -- beside the other AgentMemory stores."""
    import config
    return config.memory_path("interruptions.json")


def _enabled():
    """The operator's kill switch, defaulting to on.

    Any failure to read the config means the switch could not be pulled, which is
    not the same as having pulled it. A broken config file must not become a mute
    button by accident.
    """
    try:
        import config
        return bool(config.load_config().get("INTERRUPT_GATE_ENABLED", True))
    except Exception:  # noqa: BLE001 -- unreadable config is not a disabled gate
        return True


def _age(seconds):
    """How long the keyboard has been quiet, for the reason string only."""
    if seconds is None:
        return "unknown"
    try:
        return f"{max(0, int(seconds))}s"
    except (TypeError, ValueError):
        return "unknown"


def override_state(now=None):
    """The active override: "" | "quiet" | "available".

    An expired word reads as no word at all, so an operator who said "quiet" before
    bed does not find the assistant mute a week later.
    """
    if not _override["mode"]:
        return ""
    if (now if now is not None else time.monotonic()) >= _override["until"]:
        return ""
    return _override["mode"]


def decide(carrier, *, data=None, now=None):
    """(verdict, reason) for one interruption. Pure: it stores nothing.

    Order is override, then level, then sensor, so a human's word outranks a
    reading -- but only outranks a *proactive* one. `quiet` never touches a reply.
    """
    name = str(carrier or "").strip().lower()
    level = LEVELS.get(name)
    if level is None:
        return "deliver", f"unknown carrier {name!r} (fail open)"
    if not _enabled():
        return "deliver", "gate disabled"
    mode = override_state(now=now)
    if mode == "quiet" and level == "now":
        return "deliver", f"level now outranks quiet ({name})"
    if mode == "quiet":
        return "hold", "operator set quiet"
    if mode == "available":
        return "deliver", "operator set available"
    if level != "soon":
        return "deliver", f"level now ({name})"
    data = presence.snapshot() if data is None else (data or {})
    meeting = data.get("meeting")
    if meeting and meeting.get("starts_in") is None:
        return "hold", "meeting in progress"
    state = str(data.get("state", "unknown"))
    if state == "unknown":
        return "deliver", "presence unreadable (fail open)"
    if state == "active":
        return "deliver", "user is at the keyboard"
    return "hold", f"{state} for {_age(data.get('idle_seconds'))}"
