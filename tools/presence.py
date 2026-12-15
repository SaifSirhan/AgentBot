"""The `presence` row: the sensor, the operator's word, and the queue.

The signal work lives in the repository's `presence.py`, because the same answer is
printed into the system prompt every turn and read by the gateway's untrusted-turn
guard. The decision about what may reach a human lives in `interrupt_gate.py`. This
file is only the registry row and the dispatcher: it turns a validated
`{"action": ...}` envelope into the text the model sees.

`quiet` and `available` are classified `write`, not `system_control`, on purpose: the
row edits one personal setting with no external effect, and raising an approval dialog
to be told "stop interrupting me" would be the worse interruption. `where` (which
device is near) still waits for a signal that is not reachable from this process.
"""

# agent.py's namespace, injected by plugin_loader.discover(host=globals()).
HOST = {}

EFFECTS = {"state": "read_only", "interrupt": "read_only",
           "quiet": "write", "available": "write"}

TOOL = {
    "name": "presence",
    "description": (
        "Ask whether a human is at this machine, and tell the assistant how to use "
        "that. state = keyboard/mouse idle time (active/idle/away), plus a meeting in "
        "progress or starting within ten minutes, plus what the interruption gate is "
        "doing. interrupt = the withheld items and the recent verdicts. quiet / "
        "available = the operator's own word, which outranks any reading for an hour; "
        'a reply to something they asked is never withheld. Input: {"action": one of '
        'those, "input": optional minutes for quiet}.'),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": sorted(EFFECTS)},
            "input": {"type": "string"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    # A cluster row is classified by its most effectful act, so the row is `write` even
    # though reading stays free. Anything that gates must read action_effects instead.
    "effect_class": "write",
    # The answer is a tick read, or a cached calendar read bounded by presence's own
    # budget. Anything slower than this is a calendar that stopped answering.
    "timeout": 10,
    "action_effects": dict(EFFECTS),
}


def _minutes(data):
    """An optional `input` like "30" is how long the operator means the word to hold."""
    raw = str(data.get("input", "")).strip()
    if not raw:
        return None
    try:
        return float(raw) * 60.0
    except ValueError:
        return None


def handle(inp):
    """Report, override, or refuse an action this row does not have."""
    data = inp if isinstance(inp, dict) else {"input": inp}
    action = str(data.get("action", "")).strip().lower()
    if action not in EFFECTS:
        return (f"ERROR: unknown presence action {action!r}. Use one of: "
                f"{', '.join(sorted(EFFECTS))}.")
    import interrupt_gate
    if action == "state":
        import presence
        return presence.tool_text() + "\n" + interrupt_gate.summary_line()
    if action == "interrupt":
        return interrupt_gate.status_text()
    mode = interrupt_gate.set_override(action, seconds=_minutes(data))
    return (f"interruptions: {mode}. Proactive thoughts and event results are held while "
            "you are away and shown as one digest when you are back; a reply to "
            "something you asked is never withheld. " + interrupt_gate.summary_line())
