"""Copy this file to `tools/<name>.py` to add a tool. Underscore files are never
discovered, so this one is documentation rather than a registration.

A tool file declares two module-level names and needs no edit to agent.py:
`TOOL` holds exactly the fields `tool_registry.ToolSpec` takes, and `handle` is
the dispatcher. `plugin_loader.discover()` builds `ToolSpec(**TOOL, func=handle)`
and registers it. Whatever the dict leaves out, `ToolSpec.__post_init__` refuses,
and a file it refuses to build is logged and skipped instead of breaking boot —
so a tool that never loads is a bug you find in the log, not in production.

Two rules the registry enforces and a reviewer should not have to rediscover:
`effect_class` must be the worst class any action can perform, and every key in
`action_effects` must appear in the schema's `action` enum.

A tool that needs agent.py's helpers reads them through `HOST`, the namespace of
whichever module called `discover()` — agent.py passes its own `globals()`. Do not
`import agent` instead: suites such as test_autonomous_task_integration exec
agent.py under a private name that never reaches sys.modules, and an imported
`agent` would be a third copy running unpatched against the live desktop.
"""

HOST = {}

TOOL = {
    "name": "example",
    "description": "What this does, and the shape its input takes.",
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["read", "write"]},
            "input": {"type": "string"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    "effect_class": "write",
    "timeout": 30,
    "action_effects": {"read": "read_only", "write": "write"},
}


def handle(inp):
    """Run one action. `inp` is the payload the caller sent, already validated."""
    data = inp if isinstance(inp, dict) else {"input": inp}
    action = str(data.get("action", "")).strip().lower()
    if action not in TOOL["action_effects"]:
        return (f"ERROR: unknown example action {action!r}. Use one of: "
                f"{', '.join(sorted(TOOL['action_effects']))}.")
    return f"TODO: perform {action}"
