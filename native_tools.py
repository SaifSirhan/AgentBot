"""Translation layer between AgentBot's text contracts and native tool calling.

The turn loop records its work as `step_log` strings ("Action: tool(input) ->
Result: output") and hands the model a flattened prompt. deepseek-flash accepts
the OpenAI-compatible shape instead: a `tools` array of JSON-Schema functions,
`message.tool_calls` on the way out, and `role: "tool"` results on the way back
in. This module converts in both directions and owns no state — the caller
passes the transcript it already has.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterable, Sequence

from tool_outcome import render_tool_output
from tool_registry import PricedDecl, call_action
from tool_registry import budget as select_within_budget

# Tool output goes back to the model verbatim, so one oversized observation
# (a file read, a screen dump) would be re-sent on every remaining step.
MAX_TOOL_MESSAGE_CHARS = 6000

_ACTION_LINE = re.compile(
    r"^Action: (?P<tool>[a-z][a-z0-9_]*)(?:\[(?P<action>[a-z_][a-z0-9_]*)\])?"
    r"\((?P<input>.*)\) -> Result: (?P<result>.*)$",
    re.DOTALL)
_DONE_LINE = "Done: "
_SYSTEM_LINE = "System: "
_CHAT_TOOL = "chat"
_BATCH_TOOL = "batch"
# `Action: chat(...)` and `Action: batch(...)` describe the turn, they are not
# calls the model can make, so the tool-call parser reports them as absent.
_PROSE_TOOLS = frozenset({_CHAT_TOOL, _BATCH_TOOL})


def step_head(tool: Any, payload: Any) -> str:
    """The `Action:` line's head: `files` + a read payload -> `files[read]`.

    A cluster is one tool name for many acts, so the name alone cannot tell a
    reader whether the turn read or wrote. The action goes in the head, before
    the input, because every consumer already splits the line at the first `(`.
    A retired spelling keeps the name the model wrote and gains the action the
    alias resolves to, so `read_file(x)` and `files[read](x)` differ only in
    the spelling that produced them.
    """
    if tool in _PROSE_TOOLS:
        # Consumers find the reply by the literal `Action: chat(` prefix.
        return f"{tool}"
    _, action = call_action(tool, payload)
    return f"{tool}[{action}]" if action else f"{tool}"


def parse_action_line(line: Any) -> dict | None:
    """One `Action:` line -> {"tool", "action", "input", "result"}, or None.

    `action` is None for a line written before the head carried one, which is
    honest: a consumer must not invent `read` for a bare `Action: files(...)`.
    """
    if not isinstance(line, str):
        return None
    match = _ACTION_LINE.match(line)
    if not match or match.group("tool") in _PROSE_TOOLS:
        return None
    return {
        "tool": match.group("tool"),
        "action": match.group("action"),
        "input": match.group("input"),
        "result": match.group("result"),
    }


def _string_input_schema(description: str) -> dict:
    return {
        "type": "object",
        "properties": {"input": {"type": "string", "description": description}},
        "required": ["input"],
        "additionalProperties": False,
    }


def _strict(schema: dict) -> dict:
    """Turn a ToolSpec input schema into a function `parameters` object.

    Registry schemas are written against the tool's input, which for most
    tools is a bare string (`{"type": "string", "minLength": 1}`), not an
    object. OpenAI function schemas must be objects, so a primitive schema is
    wrapped as the `input` property the dispatcher already reads. Passing a
    primitive through unchanged is what made search_web come back with no
    query: the shape was invalid, and the model filled nothing in.
    """
    if schema.get("type") != "object":
        return {
            "type": "object",
            "properties": {"input": dict(schema)},
            "required": ["input"],
            "additionalProperties": False,
        }
    fixed = dict(schema)
    fixed.setdefault("properties", {})
    fixed.setdefault("required", sorted(fixed["properties"]))
    fixed["additionalProperties"] = False
    return fixed


def _wire_entry(name: str, text: str, parameters: dict) -> dict:
    """One OpenAI `tools` row, assembled from named parts.

    The row is built key by key rather than copied off a ToolSpec, which is why
    declaration metadata such as `brief` and `tier` cannot reach a request:
    there is no wholesale dict to leak from, and a test proves the shape.
    """
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": text[:500],
            "parameters": parameters,
        },
    }


def payload_size(specs: Iterable[dict]) -> int:
    """Serialized cost of a tools array, counted the way the dump counts it."""
    return sum(len(json.dumps(spec, ensure_ascii=False)) for spec in specs)


# How a turn ends, how it recovers a withheld tool, and how it learns an input
# format before calling anything. None of these carry a ToolSpec, so no tier can
# be declared for them and no budget may remove them.
PROTECTED_TOOL_NAMES = frozenset(
    {"chat", "done", "finish", "request_tool", "load_skill"})


def _row(name, registry, describe):
    """(fat, brief, tier) for one advertised tool, or None if unknown."""
    spec = registry.get(name) if registry is not None else None
    if spec is not None and getattr(spec, "input_schema", None):
        parameters, description = _strict(spec.input_schema), spec.description
    else:
        parameters, description = None, None

    text = (description or (spec.description if spec is not None else "")
            or describe(name) or name.replace("_", " "))
    parameters = parameters or _string_input_schema(text)
    return ({
        "fat": _wire_entry(name, text, parameters),
        # Read the same defensive way `input_schema` and `tier` are: a spec
        # object that predates the fields simply has no brief, so its row ships
        # fat rather than crashing the whole array.
        "brief": (_wire_entry(name, spec.brief, parameters)
                  if spec is not None and getattr(spec, "brief", None)
                  else None),
        "tier": getattr(spec, "tier", None),
    })


def _chars(entry: dict) -> int:
    return len(json.dumps(entry, ensure_ascii=False))


def price_decls(names: Iterable[str], registry: Any = None,
                describe: Callable[[str], str] = lambda name: "") -> list:
    """Each declaration priced the way it will actually be sent.

    The caller supplies no sizing rule: measuring anything other than the row
    `build_specs` produces would let the budget plan against a shape the
    provider never sees.
    """
    priced = []
    for name in sorted(set(names or ())):
        row = _row(name, registry, describe)
        priced.append(PricedDecl(
            name=name,
            chars=_chars(row["fat"]),
            tier="core" if name in PROTECTED_TOOL_NAMES else row["tier"],
            brief_chars=_chars(row["brief"]) if row["brief"] is not None
            else None,
        ))
    return priced


def build_specs(names: Iterable[str], registry: Any = None,
                describe: Callable[[str], str] = lambda name: "",
                budget: Any = None) -> list[dict]:
    """OpenAI `tools` entries for these tool names, in sorted order.

    Sorted because the array is part of the prompt prefix: a stable order lets
    the provider's prompt cache hit instead of invalidating on every route.
    A migrated tool brings its own JSON Schema from the registry; the rest take
    the single `input` string the legacy dispatcher already expects.

    `budget` is a `tool_registry.Budget` or None. With no budget the array is
    byte for byte what this function always returned; with one, rows are priced
    as they would actually be sent, so a short `brief` buys a slot before any
    tool is dropped and the core tier is never the thing that goes.
    """
    order = sorted(set(names or ()))
    rows = {name: _row(name, registry, describe) for name in order}
    if budget is None or (budget.max_tools is None and budget.max_chars is None):
        return [rows[name]["fat"] for name in order]

    plan = select_within_budget(price_decls(order, registry, describe), budget)
    return [
        rows[name]["brief"] if name in plan.briefs and rows[name]["brief"]
        else rows[name]["fat"]
        for name in plan.names
    ]


def actions_from_tool_calls(message: dict, *, valid_names: Iterable[str],
                            allowed: Iterable[str],
                            object_input_tools: Iterable[str] = (),
                            aliases: dict | None = None) -> tuple:
    """Native `tool_calls` -> the action dicts the dispatcher already accepts.

    Returns (actions, errors). A tool name is checked against both the global
    registry and this turn's allowlist: the provider will happily echo a name
    we never advertised, so the guard belongs here and not in the prompt.
    Any error rejects the whole response — a half-executed batch is worse than
    one more turn.
    """
    calls = (message or {}).get("tool_calls") or []
    if not calls:
        return None, []

    valid = set(valid_names)
    allow = set(allowed)
    envelopes = set(object_input_tools)
    actions, errors = [], []

    for call in calls:
        function = (call or {}).get("function") or {}
        name = str(function.get("name") or "").strip()
        alias_action = None
        if name and aliases:
            # A collapsed name's alias is a (tool, action) pair. The registry and
            # the allowlist hold the domain tool, so the name has to resolve for
            # the checks — and the action has to travel with it, or the cluster
            # dispatcher is handed a payload with no way to pick a handler.
            name, alias_action = call_action(name)
        raw = function.get("arguments")
        if not name:
            errors.append("ERROR: a tool call arrived with no name.")
            continue
        if name not in valid:
            errors.append(f"ERROR: '{name}' is not a valid tool name.")
            continue
        if name not in allow:
            errors.append(f"ERROR: '{name}' is not in this turn's allowlist.")
            continue
        try:
            args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        except (ValueError, TypeError):
            errors.append(f"ERROR: {name} got arguments that are not JSON.")
            continue
        if not isinstance(args, dict):
            errors.append(f"ERROR: {name} got {type(args).__name__} arguments.")
            continue

        if name in envelopes:
            if alias_action and not str(args.get("action") or "").strip():
                # The retired name already chose the action; arguments cannot
                # override it, which is the same precedence the dispatcher uses.
                args = {**args, "action": alias_action}
            actions.append({"tool": name, "input": args})
        else:
            value = args.get("input", "")
            action = {"tool": name,
                      "input": value if isinstance(value, str) else ""}
            if alias_action:
                action["action"] = alias_action
            actions.append(action)

    if errors:
        return [], errors
    return actions, []


def _truncate(text: str) -> str:
    if len(text) <= MAX_TOOL_MESSAGE_CHARS:
        return text
    return (text[:MAX_TOOL_MESSAGE_CHARS]
            + f"\n[truncated {len(text) - MAX_TOOL_MESSAGE_CHARS} chars]")


def messages_from_transcript(step_log: Sequence[str]) -> list[dict]:
    """step_log lines -> assistant/tool messages, in order.

    Ids are positional, so rebuilding from the same transcript produces the same
    conversation: the loop regenerates context on every step and a changing id
    would look like a different tool call each time.
    """
    messages: list[dict] = []
    index = 0

    for line in step_log or ():
        if not isinstance(line, str):
            continue
        if line.startswith(_SYSTEM_LINE):
            messages.append({"role": "user", "content": line})
            continue
        if line.startswith(_DONE_LINE):
            messages.append({"role": "assistant",
                             "content": line[len(_DONE_LINE):].strip()})
            continue

        match = _ACTION_LINE.match(line)
        if not match:
            continue
        tool = match.group("tool")
        result = _truncate(match.group("result"))

        if tool == _CHAT_TOOL:
            messages.append({"role": "assistant", "content": result})
            continue
        if tool == _BATCH_TOOL:
            # A batch rejection is prose about the previous step, not a call.
            messages.append({"role": "user", "content": result})
            continue

        call_id = f"call_{index}"
        index += 1
        arguments = {"input": match.group("input")}
        if match.group("action"):
            arguments = {"action": match.group("action"), **arguments}
        messages.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {
                    "name": tool,
                    "arguments": json.dumps(arguments, ensure_ascii=False),
                },
            }],
        })
        messages.append({"role": "tool", "tool_call_id": call_id,
                         "name": tool, "content": result})

    return messages


def tool_message(call_id: str, name: str, content: object) -> dict:
    """The result the provider asked for, keyed to the call that produced it."""
    return {"role": "tool", "tool_call_id": call_id, "name": name,
            "content": _truncate(render_tool_output(content))}
