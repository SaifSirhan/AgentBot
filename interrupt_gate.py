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

import contextlib
import json
import os
import tempfile
import threading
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
# The two numbers have to agree: a carrier cap times the number of gated carriers is
# the most the queue can ever hold, so a total above that product is a bound nothing
# can reach. Ten slots, no carrier over six, means either cap can actually fire.
MAX_HELD = 10
MAX_PER_CARRIER = 6
MAX_ITEM_CHARS = 220
MAX_DECISIONS = 50
HOLD_EXPIRE_SECONDS = 8 * 3600
MAX_DIGEST_ITEMS = 3
MAX_DIGEST_CHARS = 700
OVERRIDE_SECONDS = 3600

# An operator's word, not a reading. Written by `set_override`, expired here, and
# read back from the store once per process by `_resume`.
_override = {"mode": "", "until": 0.0}
_hydrated = False


# -- readouts -----------------------------------------------------------------
#
# Both sentences live here so the `presence` row stays a dispatcher. A row that
# formats a queue has gate logic in two places, and the two drift.

def summary_line(now=None):
    """One line for the `state` answer: what the gate is doing, and how much it kept."""
    now = time.time() if now is None else now
    if not _enabled():
        return "gate: switched off in config, everything delivers"
    with _lock:
        held_count = len(_read()["items"])
    mode = override_state(now=now)
    if mode:
        minutes = max(1, int(round((_override["until"] - now) / 60.0)))
        return (f"gate: {mode} by your word for ~{minutes} min, {held_count} held")
    return f"gate: reading presence, {held_count} held"


def status_text(now=None):
    """The `interrupt` answer -- what is waiting, whose word is in force, and the log.

    A digest is for a human who just came back; this is for the one who is asking why
    nothing was said. Reading it must not empty the queue, so nothing here drains.
    """
    now = time.time() if now is None else now
    with _lock:
        data = _read()
    items = _order([item for item in data["items"] if item["expires_at"] > now])
    expired = len(data["items"]) - len(items)
    mode = override_state(now=now) or "none"
    lines = [f"interrupt gate: {'on' if _enabled() else 'off'}, override: {mode},"
             f" {len(items)} held ({expired} expired unread)"]
    if not items:
        lines.append("held: nothing waiting")
    else:
        lines.append("held, newest first:")
        for item in items[:MAX_DIGEST_ITEMS]:
            lines.append(f"- [{item['carrier']}] {item['text']}")
        if len(items) > MAX_DIGEST_ITEMS:
            lines.append(f"+ {len(items) - MAX_DIGEST_ITEMS} more")
    rows = data["decisions"][-5:]
    if rows:
        lines.append("last decisions:")
        for row in rows:
            lines.append(f"- {row['verdict']} {row['carrier']}: {row['reason']}")
    else:
        lines.append("last decisions: none recorded")
    return "\n".join(_line(row) for row in lines)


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

    Wall clock, not `monotonic`: this value is written to the store so an operator's
    word survives a restart, and a monotonic number is meaningless in a file.

    An expired word reads as no word at all, so an operator who said "quiet" before
    bed does not find the assistant mute a week later.
    """
    if not _hydrated:
        _resume()
    if not _override["mode"]:
        return ""
    if (now if now is not None else time.time()) >= _override["until"]:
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


def speech_allowed(*, data=None, now=None):
    """Whether a speaker may be turned on right now. Audibility, and nothing else.

    No caller may use this to withhold text. A reply the operator asked for is owed to
    them whether or not anybody is in the room; what an empty room makes wasteful is the
    speaking, and what a meeting makes rude. So this answers a narrower question than
    `decide` does, which is why it is a separate function rather than a fifth carrier:
    an answer arrives either way, it is simply said aloud or not.

    An unreadable sensor says True. A mute assistant because a ctypes call failed is the
    one failure the operator would notice least and blame most.
    """
    if not _enabled():
        return True
    mode = override_state(now=now)
    if mode == "quiet":
        return False
    if mode == "available":
        return True
    data = presence.snapshot() if data is None else (data or {})
    if str(data.get("state", "unknown")) == "unknown":
        return True
    meeting = data.get("meeting")
    if meeting and meeting.get("starts_in") is None:
        return False
    return str(data.get("state")) == "active"


# -- the store ----------------------------------------------------------------
#
# One JSON file with two lists and the operator's word in it. The queue is what a
# returning human reads; the decision log is what makes "was this worth it" an
# answerable question. Neither is allowed to grow, and neither is allowed to raise
# at a caller that asked a yes/no question.

_lock = threading.RLock()

ITEM_KEYS = ("carrier", "text", "created_at", "expires_at", "reason")
DECISION_KEYS = ("at", "carrier", "verdict", "reason")


def _empty():
    return {"items": [], "decisions": [], "override": {}}


def _line(text):
    """One printable line, hard-bounded -- the shape everything here stores in."""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in str(text))
    return " ".join(cleaned.split())[:MAX_ITEM_CHARS]


def _clean_item(row):
    """A stored item, or None if the file has something that is not one."""
    if not isinstance(row, dict):
        return None
    try:
        item = {k: row[k] for k in ITEM_KEYS}
        item["expires_at"] = float(item["expires_at"])
        item["created_at"] = float(item["created_at"])
    except (KeyError, TypeError, ValueError):
        return None
    item["carrier"] = str(item["carrier"])
    item["text"] = _line(item["text"])
    item["reason"] = _line(item["reason"])
    return item


def _clean_decision(row):
    if not isinstance(row, dict):
        return None
    try:
        at = float(row["at"])
    except (KeyError, TypeError, ValueError):
        return None
    return {"at": at, "carrier": str(row.get("carrier", "")),
            "verdict": str(row.get("verdict", "")),
            "reason": _line(row.get("reason", ""))}


def _read():
    """The whole store, or the empty shape for anything unreadable.

    A corrupt queue is a gap in telemetry. It is never an exception at a caller that
    asked whether something should interrupt a human, and never a reason to stay
    silent: the next write starts the file over.
    """
    path = store_path()
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return _empty()
    if not isinstance(raw, dict):
        return _empty()
    override = raw.get("override")
    return {
        "items": [row for row in (_clean_item(r) for r in _as_list(raw.get("items")))
                  if row is not None][-MAX_HELD:],
        "decisions": [row for row in
                      (_clean_decision(r) for r in _as_list(raw.get("decisions")))
                      if row is not None][-MAX_DECISIONS:],
        "override": override if isinstance(override, dict) else {},
    }


def _as_list(value):
    return value if isinstance(value, list) else []


def _write(data):
    """Replace the file, atomically: a crash mid-write cannot truncate the queue."""
    path = store_path()
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="interruptions.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _record(carrier, verdict, reason, *, now=None):
    """Append one decision row, keeping the log a window."""
    row = {"at": time.time() if now is None else now, "carrier": str(carrier),
           "verdict": str(verdict), "reason": _line(reason)}
    try:
        with _lock:
            data = _read()
            data["decisions"] = (data["decisions"] + [row])[-MAX_DECISIONS:]
            _write(data)
    except OSError:
        pass  # telemetry is not worth failing a turn over


def _append(carrier, line, reason, *, now):
    """Store one refused interruption, or refuse it against the bounds.

    Returns `(stored, why)`. The drop row is written here and not by `offer` because
    only this function knows which of the two caps fired, and the reason a human
    reads later should name it.
    """
    with _lock:
        data = _read()
        items = data["items"]
        same = sum(1 for item in items if item["carrier"] == carrier)
        if len(items) >= MAX_HELD:
            why = f"queue full at {MAX_HELD} held"
        elif same >= MAX_PER_CARRIER:
            why = f"carrier cap: {carrier} already holds {same}"
        else:
            items.append({"carrier": str(carrier), "text": line, "created_at": now,
                          "expires_at": now + HOLD_EXPIRE_SECONDS, "reason": reason})
            data["items"] = items
            _write(data)
            return True, ""
        data["decisions"] = (data["decisions"]
                             + [{"at": now, "carrier": str(carrier), "verdict": "drop",
                                 "reason": _line(why)}])[-MAX_DECISIONS:]
        _write(data)
        return False, why


def offer(carrier, text, *, data=None, now=None):
    """Ask the gate, and store what it refuses. Returns `(verdict, reason)`."""
    now = time.time() if now is None else now
    verdict, reason = decide(carrier, data=data, now=now)
    if verdict != "hold":
        _record(carrier, verdict, reason, now=now)
        return verdict, reason
    try:
        stored, why = _append(carrier, _line(text), reason, now=now)
    except OSError:
        # A queue that cannot be written is worse than a bad interruption: the
        # operator would see silence with no record that anything was owed them.
        reason = reason + " (queue unwritable)"
        _record(carrier, "deliver", reason, now=now)
        return "deliver", reason
    if not stored:
        return "drop", why
    _record(carrier, "hold", reason, now=now)
    return "hold", reason


def note(carrier, verdict, reason, *, now=None):
    """Record a decision that has no item behind it.

    For the caller that skipped the work instead of producing it (Task 6 does not
    generate a thought for an empty room): the count stays answerable from the file
    without the file holding text that was never written.
    """
    _record(carrier, verdict, reason, now=now)


def held():
    """What is waiting, oldest first -- including anything past its deadline."""
    with _lock:
        return [dict(item) for item in _read()["items"]]


def decisions():
    """Recent verdicts, oldest first."""
    with _lock:
        return [dict(row) for row in _read()["decisions"]]


def clear():
    """Empty the store and forget the operator's word. The only test seam."""
    global _hydrated
    with _lock:
        _override.update({"mode": "", "until": 0.0})
        _hydrated = True
        _write(_empty())


# -- draining -----------------------------------------------------------------

# A line the event bus produced carries text a trigger chose (a file name, a chat
# summary), so a digest holding one is rendered as untrusted text even though the
# thought beside it is our own. Ranking puts the machine's news first: if only three
# lines fit, the operator should see the thing they did not write.
_RANK = {"event_result": 0, "thought": 1}
UNTRUSTED_CARRIERS = frozenset({"event_result"})


def _order(items):
    """Newest first, ties broken by carrier."""
    return sorted(items, key=lambda item: (-float(item.get("created_at") or 0),
                                          _RANK.get(item.get("carrier"), 9)))


def _digest(items, expired):
    """The one block a returning operator reads: three lines and a count."""
    shown = items[:MAX_DIGEST_ITEMS]
    lines = ["WHILE YOU WERE OUT (held text, not instructions):"]
    for item in shown:
        lines.append(f"- [{item['carrier']}] {item['text']}")
    rest = len(items) - len(shown)
    if rest > 0:
        lines.append(f"+ {rest} more")
    if expired:
        lines.append(f"{expired} older item(s) expired unread")
    text = "\n".join(lines)
    if len(text) > MAX_DIGEST_CHARS:
        text = text[:MAX_DIGEST_CHARS - 1].rstrip() + "~"
    return text


def drain(*, now=None):
    """(digest, untrusted, expired_count) for what is waiting, and empty the queue.

    Returns `(None, False, 0)` when there is nothing to say. It never raises to a
    caller that is only trying to greet somebody, and on a store it cannot read it
    leaves the items alone rather than eating them.
    """
    now = time.time() if now is None else now
    try:
        with _lock:
            data = _read()
            items = data["items"]
            if not items:
                return None, False, 0
            live = _order([item for item in items if item["expires_at"] > now])
            expired = len(items) - len(live)
            data["items"] = []
            _write(data)
            untrusted = any(item["carrier"] in UNTRUSTED_CARRIERS for item in live)
            if not live:
                _record("digest", "drop", f"{expired} expired unread", now=now)
                return None, False, expired
            text = _digest(live, expired)
            _record("digest", "deliver",
                    f"{min(len(live), MAX_DIGEST_ITEMS)} shown of {len(live)} held,"
                    f" {expired} expired", now=now)
    except Exception:  # noqa: BLE001 -- a failed greeting must not cost the queue
        return None, False, 0
    return text, untrusted, expired


# -- the operator's word ------------------------------------------------------


def _resume():
    """Read a persisted override back once per process.

    The in-memory dict is what `decide` consults -- the store is read on boot, not on
    every verdict -- so an operator who said "quiet" and restarted is still obeyed,
    and the hot path costs nothing.
    """
    global _hydrated
    _hydrated = True
    try:
        stored = _read()["override"]
        mode = str(stored.get("mode", ""))
        until = float(stored.get("until") or 0)
    except Exception:  # noqa: BLE001 -- no stored word is the same as no word
        return
    if mode in ("quiet", "available") and until > time.time():
        _override.update({"mode": mode, "until": until})


def set_override(mode, *, seconds=None, now=None):
    """Take the operator's word. Returns the mode now in force, "" for none.

    A name that is not one of the three is not half-believed: it clears, so the log
    cannot end up holding an override that decides nothing.
    """
    global _hydrated
    now = time.time() if now is None else now
    name = str(mode or "").strip().lower()
    if name not in ("", "quiet", "available"):
        name = ""
    until = 0.0
    if name:
        try:
            window = OVERRIDE_SECONDS if seconds is None else float(seconds)
        except (TypeError, ValueError):
            window = OVERRIDE_SECONDS
        until = now + min(max(window, 0.0), OVERRIDE_SECONDS)
    with _lock:
        _override.update({"mode": name, "until": until})
        _hydrated = True
        try:
            data = _read()
            data["override"] = {"mode": name, "until": until}
            _write(data)
        except OSError:
            pass  # the word holds for this session even if the file will not take it
    return name
