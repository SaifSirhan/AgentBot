"""The `screen` cluster: one row, seven ways to look at the desktop.

The first tool migrated out of agent.py under roadmap §8, so it is deliberately
half-migrated: the *declaration* and the *dispatch* live here, while the six
handlers (`read_screen`, `describe_screen`, ...) stay in agent.py and are
resolved through the host namespace on each call. That keeps the existing test
seams — `mock.patch.object(agent, "read_screen", ...)` — working, which is the
point of the pilot: prove a tool file can own a registry row without touching
the seams around it. Moving the handlers is a later slice.

Nothing heavy is imported at module scope. `pyautogui` and its `cv2` baggage are
paid for by the handler that needs them, at call time, through `agent._heavy`.
"""

# agent.py's namespace, injected by plugin_loader.discover(host=globals()).
HOST = {}

# (handler name on the host, passes the caller's text, minimum text length), so
# the schema below and the dispatcher cannot drift from each other.
ACTIONS = {
    "read": ("read_screen", False, 0),
    "describe": ("describe_screen", False, 0),
    "save": ("save_screenshot", False, 0),
    "analyze": ("analyze_screenshot", True, 0),
    "screenshot": ("screenshot_background", True, 0),
    "dump_tree": ("uia_dump_tree", True, 1),
    "displays": ("list_displays", False, 0),
}

EFFECTS = {
    "read": "read_only",
    "describe": "read_only",
    "dump_tree": "read_only",
    "displays": "read_only",
    "save": "write",
    # Both captures hide the Kestrel GUI, write a PNG and restore it, so neither
    # is an observation: `read` and `dump_tree` may batch in parallel, a capture
    # may not batch beside anything.
    "analyze": "system_control",
    "screenshot": "system_control",
}

TOOL = {
    "name": "screen",
    "description": (
        "See the desktop: read/describe = text, analyze = vision, "
        "screenshot = app capture (GUI hidden), save = PNG, "
        "dump_tree = window UIA, displays = every monitor."),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": sorted(ACTIONS)},
            "input": {"type": "string"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    "effect_class": "system_control",
    "timeout": 90,
    "action_effects": dict(EFFECTS),
    "polling_actions": frozenset({"screenshot", "dump_tree"}),
}


def handle(inp):
    """Read, describe, capture, save, screenshot, list displays, or dump the screen.

    Input: {"action": one of the screen actions, "input": optional text}. The
    resolved action picks the handler and its own validation, which is why
    `save` still writes a file and `dump_tree` still needs a window.
    """
    data = inp if isinstance(inp, dict) else {"input": inp}
    action = str(data.get("action", "")).strip().lower()
    if action not in ACTIONS:
        return (f"ERROR: unknown screen action {action!r}. Use one of: "
                f"{', '.join(sorted(ACTIONS))}.")
    handler_name, takes_text, min_length = ACTIONS[action]
    text = HOST["_cluster_input_text"](data)
    if takes_text and len(text.strip()) < min_length:
        return (f"ERROR: screen '{action}' needs a window in its input. "
                f'Example: {{"action": "' + action + '", "input": "Notepad"}}')
    handler = HOST["_live_tool_func"](HOST[handler_name])
    return handler(text) if takes_text else handler()
