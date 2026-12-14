"""The `presence` row: one question, asked before an interruption.

The signal work lives in the repository's `presence.py`, because the same answer is
printed into the system prompt every turn and read by the gateway's untrusted-turn
guard. This file is only the registry row and the dispatcher: it turns a validated
`{"action": ...}` envelope into the text the model sees.

Read-only, and deliberately the only action. The roadmap's `quiet` (suppress
interruptions) waits for the gate that would honour it, and `where` (which device is
near) waits for a signal that is not reachable from this process.
"""

# agent.py's namespace, injected by plugin_loader.discover(host=globals()).
HOST = {}

EFFECTS = {"state": "read_only"}

TOOL = {
    "name": "presence",
    "description": (
        "Ask whether a human is at this machine before interrupting them. "
        "state = keyboard/mouse idle time (active/idle/away), plus a meeting in "
        'progress or starting within ten minutes. Input: {"action": "state"}.'),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": sorted(EFFECTS)},
            "input": {"type": "string"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    "effect_class": "read_only",
    # The answer is a tick read, or a cached calendar read bounded by presence's own
    # budget. Anything slower than this is a calendar that stopped answering.
    "timeout": 10,
    "action_effects": dict(EFFECTS),
}


def handle(inp):
    """Report presence, or refuse an action this row does not have."""
    data = inp if isinstance(inp, dict) else {"input": inp}
    action = str(data.get("action", "")).strip().lower()
    if action not in EFFECTS:
        return (f"ERROR: unknown presence action {action!r}. Use one of: "
                f"{', '.join(sorted(EFFECTS))}.")
    import presence
    return presence.tool_text()
