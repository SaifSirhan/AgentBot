"""Structured tool specs with basic JSON-schema input validation.

The registry is a migration bridge: tools registered here are validated
before execution, while every other tool still uses agent.py's legacy
dispatcher until it is migrated.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from tool_briefs import BRIEFS

EFFECT_CLASSES = frozenset({"read_only", "write", "system_control"})

# Ordering used to derive a domain tool's declared worst effect class.
SEVERITY = {"read_only": 0, "write": 1, "system_control": 2}

MAX_BATCH_ACTIONS = 3
BATCH_PARALLEL = "parallel"
BATCH_SEQUENTIAL = "sequential"
BATCH_SIZE_ERROR = (
    f"ERROR: Cannot batch more than {MAX_BATCH_ACTIONS} actions. "
    "Execute at most three tools per batch.")
BATCH_UNKNOWN_ERROR = (
    "ERROR: Cannot batch an unregistered tool. Execute it on its own.")
BATCH_GRANT_ERROR = (
    "ERROR: request_tool must be the only action in a response; "
    "use the granted tool next turn.")

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# Phase 3 (roadmap §6): every declaration answers two questions — what it does
# at length, and what it does in one line. The cap is enforced in __post_init__
# so a brief cannot grow into the description it was meant to replace.
BRIEF_MAX_CHARS = 160
TIERS = ("core", "extra")

# Names that were renamed after prompts, skills docs, and macros had already
# been written against them. Resolved at the dispatch boundary and when a tool
# is granted, so an old name reaches the canonical handler and its validation.
# A Phase 1 collapse adds (domain, action) targets: the old name keeps working
# while only the domain tool is declared.
ALIASES = {
    "list_files": ("files", "find"),
    # The `screen` cluster (roadmap Phase 1 step 2): each retired name performs
    # exactly one action, so the action travels with the alias.
    "read_screen": ("screen", "read"),
    "describe_screen": ("screen", "describe"),
    "analyze_screenshot": ("screen", "analyze"),
    "save_screenshot": ("screen", "save"),
    "screenshot_background": ("screen", "screenshot"),
    "uia_dump_tree": ("screen", "dump_tree"),
    # The `files` cluster (roadmap Phase 1 step 4). `list_files` was a name to
    # name alias for `find_files`; it now names the cluster directly because an
    # alias is resolved in one hop, and a chain would stop on a retired name.
    "find_files": ("files", "find"),
    "read_file": ("files", "read"),
    "write_file": ("files", "write"),
    "patch_file": ("files", "patch"),
    "move_files": ("files", "move"),
    "make_folder": ("files", "mkdir"),
    "find_and_open_folder": ("files", "open_folder"),
    "list_symbols": ("files", "symbols"),
    "repo_map": ("files", "repo_map"),
    "read_artifact": ("files", "artifact"),
    # The `system` cluster (roadmap Phase 1 step 5). Nine of these twelve names
    # were never registered, so this is also where they gain a schema.
    # `get_status` was the one name-to-name alias left in the table; aimed at a
    # retired name it would now stop short of the cluster, so it carries an
    # action like the rest.
    "get_status": ("system", "status"),
    "system_status": ("system", "status"),
    "check_battery_health": ("system", "battery"),
    "current_time": ("system", "time"),
    "set_volume": ("system", "volume"),
    "media_control": ("system", "media"),
    "notify": ("system", "notify"),
    "beep": ("system", "beep"),
    "open_app": ("system", "open_app"),
    "lock_pc": ("system", "lock"),
    "sleep_pc": ("system", "sleep"),
    "shutdown_pc": ("system", "shutdown"),
    "restart_pc": ("system", "restart"),
    # The `web` cluster (roadmap Phase 1 step 6). Only `search_web` was ever
    # registered, so the other ten names gain their first schema here, along with
    # a per-action effect class and batch verdict.
    "search_web": ("web", "search"),
    "read_and_summarize": ("web", "summarize"),
    "web_fetch": ("web", "fetch"),
    "map_site": ("web", "map"),
    "crawl_site": ("web", "crawl"),
    "crawl_managed": ("web", "managed_crawl"),
    "deep_research": ("web", "research"),
    "open_website": ("web", "open"),
    "google_search_and_open": ("web", "google_open"),
    "browse_web": ("web", "browse"),
    "run_recipe": ("web", "recipe"),
    # The `tasks` cluster (roadmap Phase 1 step 6). Five of these names were
    # registered specs and five were inline dispatcher branches; the branches
    # gained a schema here for the first time, and the five specs left the prompt
    # census for the cluster's action enum.
    "add_task": ("tasks", "add"),
    "complete_task": ("tasks", "complete"),
    "focus_task": ("tasks", "focus"),
    "activate_task": ("tasks", "activate"),
    "list_tasks": ("tasks", "list"),
    "set_reminder": ("tasks", "remind"),
    "set_reminder_at": ("tasks", "remind_at"),
    "schedule_task": ("tasks", "schedule"),
    "todo": ("tasks", "todo"),
    "list_reminders": ("tasks", "reminders"),
    # The `memory` cluster (roadmap Phase 1 step 6). Only `remember` was ever
    # registered; the other four names were inline dispatcher branches. Aiming
    # `remember_fact` at the cluster too retires the last name-to-name row in
    # this table, which is where spec §4's collapse ends: an alias that named
    # another retired name would stop one hop short of the cluster.
    "remember": ("memory", "remember"),
    "remember_fact": ("memory", "remember"),
    "forget": ("memory", "forget"),
    "rag_search": ("memory", "search"),
    "list_brains": ("memory", "brains"),
    "set_name": ("memory", "name"),
    # The `telegram` cluster (roadmap Phase 1 step 6). Six of these seven names
    # were inline dispatcher branches and only `telegram_user_send` carried a
    # spec. The two group-chat reads are here as well as in the schema: they were
    # routed by name alone, with no description and no evidence row, so the
    # cluster row is the first place either says what it does.
    "send_telegram_message": ("telegram", "notify"),
    "telegram_user_send": ("telegram", "send"),
    "telegram_user_delete": ("telegram", "delete"),
    "telegram_user_edit": ("telegram", "edit"),
    "send_image_telegram": ("telegram", "image"),
    "search_group_chat": ("telegram", "search"),
    "grep_group_chat": ("telegram", "grep"),
    # The `gmail` cluster (roadmap Phase 1 step 6). All three names were inline
    # dispatcher branches with no spec, no description of their own in the
    # registry, and no evidence row — so unlike `telegram`, nothing is traded and
    # the cluster row is a new declaration.
    "gmail_unread": ("gmail", "unread"),
    "gmail_read": ("gmail", "read"),
    "gmail_search": ("gmail", "search"),
    # The `media` cluster (roadmap Phase 1 step 6). Six of these seven names were
    # inline dispatcher branches with no spec and no description of their own;
    # `musicapp_control` was the one registration, and it is the only member
    # whose input is a structured object rather than text.
    "youtube_search": ("media", "search"),
    "get_video_links": ("media", "links"),
    "play_on_youtube": ("media", "play"),
    "queue_on_ytm": ("media", "queue"),
    "close_music_tab": ("media", "close"),
    "stream_media": ("media", "stream"),
    "musicapp_control": ("media", "musicapp"),
    # The `documents` cluster (roadmap Phase 1 step 6). All five names were inline
    # dispatcher branches with no spec, so each gains its first schema, effect
    # class and batch verdict here. `edit_docx_safe` is the only member whose
    # input is a structured object rather than text.
    "edit_document": ("documents", "edit"),
    "edit_docx_safe": ("documents", "edit_safe"),
    "read_word_doc": ("documents", "read"),
    "inspect_docx": ("documents", "inspect"),
    "set_word_language": ("documents", "language"),
    # The `desktop` cluster (roadmap Phase 1 step 6). All three names were inline
    # dispatcher branches with no spec, no description of their own in the
    # registry and no evidence row, so each gains its first schema, effect class
    # and batch verdict here. Roadmap §4.1 also spelled a `window_*` fourth member;
    # no such name exists in `VALID_TOOLS`, so the cluster has three.
    "list_windows": ("desktop", "list"),
    "focus_window": ("desktop", "focus"),
    "close_window": ("desktop", "close"),
    # The `input_control` cluster (roadmap Phase 1 step 6). Four of these names had
    # a ToolSpec and three were dispatcher branches with no schema, no effect class
    # and no advertised timeout, so `get_pixel_color`, `save_macro` and `play_macro`
    # get their first validation here. Two of the seven action words are unchanged
    # from the tool they replace: the `uia_` prefix is the distinction the model has
    # to choose (an element, not a coordinate), and a bare `click` beside it would be
    # ambiguous. `save` and `play` keep theirs for the same reason in the other
    # direction — `screen[save]` and `media[play]` already own those words.
    "click_coordinates": ("input_control", "click"),
    "type_text": ("input_control", "type"),
    "get_pixel_color": ("input_control", "read_pixel"),
    "uia_click": ("input_control", "uia_click"),
    "uia_type": ("input_control", "uia_type"),
    "save_macro": ("input_control", "save_macro"),
    "play_macro": ("input_control", "play_macro"),
    # The `images` cluster (roadmap Phase 1 step 6). None of the four names ever had
    # a ToolSpec, so all four arrive with their first schema, effect class, timeout
    # and batch verdict here. `send_gif` keeps its word rather than shrinking to
    # `send`: `telegram[send]` already owns that action, and inside one cluster the
    # distinction that matters is current-chat answer versus a named contact.
    # `reply_with_gif` shortens to `reply_gif` because the `_with_` carried no choice
    # the model had to make.
    "generate_image": ("images", "generate"),
    "describe_image": ("images", "describe"),
    "reply_with_gif": ("images", "reply_gif"),
    "send_gif": ("images", "send_gif"),
    # The `security_lab` cluster (roadmap Phase 1 step 7). None of the four had a
    # ToolSpec, and these are the first collapsed names whose implementations never
    # lived in agent.py: every legacy branch reached into `security_tools` itself.
    # `scan_file` shrinks to `scan` because the cluster has one file inspection and
    # `process` already says what the other one looks at. The quarantine pair keeps
    # both words rather than becoming `quarantine` and `list`: `files[list]`,
    # `tasks[list]` and `media[links]` own a bare `list`, and inside a security
    # namespace the distinction the model has to make is move versus enumerate.
    "scan_file": ("security_lab", "scan"),
    "scan_process": ("security_lab", "process"),
    "quarantine_file": ("security_lab", "quarantine"),
    "list_quarantine": ("security_lab", "quarantine_list"),
    # The `info` cluster (roadmap Phase 1 step 8). Two of the five names had a
    # ToolSpec and lost it for the cluster row; the other three arrive with their
    # first schema, effect class, timeout and batch verdict here. `weather`,
    # `air_quality` and `news` keep their words because each is a distinct question
    # a model picks between. The machine pair shrinks: `hardware_scan` becomes
    # `hardware` and `recommend_models` becomes `models` because inside an `info`
    # namespace there is nothing to scan or recommend -- the act names the fact the
    # caller wants, and `scan` already belongs to `security_lab`.
    "weather": ("info", "weather"),
    "air_quality": ("info", "air_quality"),
    "news": ("info", "news"),
    "hardware_scan": ("info", "hardware"),
    "recommend_models": ("info", "models"),
    # The `skills` cluster (roadmap Phase 1 step 8b). None of the ten had a
    # ToolSpec: every one was an inline dispatcher branch, and three of them were
    # parsed *by the branch* rather than by the handler behind it. Those three keep
    # their grammar inside a named adapter, so the argument a retired spelling
    # sends is still the argument the old branch saw.
    # Four words shrink. `watch_folder` becomes `watch` and `stop_watching`
    # becomes `unwatch` because inside one namespace the pair is the whole
    # lifecycle and `files[list]` already owns `list`. `send_maps_url` and
    # `send_maps_list` become `maps_link` and `maps_links`: the distinction a model
    # makes is one link or several, and `url`/`list` are taken by `web` and by
    # four other clusters. `post_to_social` becomes `publish` because the cluster
    # is not a social namespace, and `whitelist` becomes `autocorrect` because the
    # manual uses "whitelist" as prose about group permissions -- the same collision
    # `input_control` recorded when it kept `uia_` on its element actions.
    # `skill_manage`, `clipboard_read` and `clipboard_write` keep their words: each
    # is a choice the caller still has to make.
    "skill_manage": ("skills", "manage"),
    "clipboard_read": ("skills", "clipboard_read"),
    "clipboard_write": ("skills", "clipboard_write"),
    "watch_folder": ("skills", "watch"),
    "stop_watching": ("skills", "unwatch"),
    "watch_system_condition": ("skills", "watch_condition"),
    "post_to_social": ("skills", "publish"),
    "send_maps_url": ("skills", "maps_link"),
    "send_maps_list": ("skills", "maps_links"),
    "whitelist": ("skills", "autocorrect"),
}


def _alias_target(name: str):
    return ALIASES.get(name, name)


def resolve_alias(name: str) -> str:
    """Canonical tool name for `name`; unknown names pass through."""
    target = _alias_target(name)
    return target[0] if isinstance(target, tuple) else target


def resolve_alias_target(name: str, inp: Any = "") -> tuple[str, Any]:
    """(canonical name, payload) with a collapsed alias's action injected."""
    target = _alias_target(name)
    if isinstance(target, tuple):
        return target[0], {"action": target[1], "input": inp}
    return target, inp


def _clean_action(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _nested_call(value: Any) -> Any:
    """A call object that arrived as a JSON string, or None.

    A model that has seen the native envelope sometimes hands the whole object
    to the text protocol's `input` instead of spreading it beside `tool`. Only a
    string that is entirely one JSON object qualifies: prose that quotes a
    fragment, or a `repr`-style spelling, must stay opaque.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not (text.startswith("{") and text.endswith("}")):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def action_of(payload: Any) -> str | None:
    """The action one call performs, from any payload shape the loops emit.

    The main agent loop keeps `action` beside `tool`; the native object
    envelope and the autonomous loop carry it inside `input` / `args`, and a
    model that flattened that object into a string carries it there too.
    """
    if not isinstance(payload, dict):
        return None
    action = _clean_action(payload.get("action"))
    if action is not None:
        return action
    for key in ("input", "args"):
        inner = payload.get(key)
        if isinstance(inner, dict):
            action = _clean_action(inner.get("action"))
            if action is not None:
                return action
    for key in ("input", "args"):
        inner = _nested_call(payload.get(key))
        if inner is not None:
            action = _clean_action(inner.get("action"))
            if action is not None:
                return action
    return None


def call_action(name: Any, payload: Any = None) -> tuple[Any, str | None]:
    """The (tool, action) pair one recorded or proposed call performs.

    A cluster is addressed three ways, and a consumer that reads the tool name
    alone loses two of them: the domain spelling with a sibling `action`, the
    same action nested in `input` / `args`, and a retired name whose action
    lives in ALIASES. The alias wins over a sibling key because a stored prompt
    written against `read_screen` must not gain a write by accident.
    """
    target = _alias_target(name)
    if isinstance(target, tuple):
        return target
    return target, action_of(payload)


class InputValidationError(ValueError):
    """Raised when a tool input does not match its ToolSpec schema."""


def _type_label(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value))
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "null":
        return value is None
    raise InputValidationError(f"unknown schema type '{expected}'")


def _validate_node(schema: dict, value: Any, path: str) -> None:
    if not isinstance(schema, dict):
        raise InputValidationError("input schema must be an object")

    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                _validate_node(option, value, path)
                return
            except InputValidationError:
                continue
        raise InputValidationError(f"{path} does not match any allowed shape")

    if "enum" in schema and value not in schema["enum"]:
        choices = ", ".join(repr(choice) for choice in schema["enum"])
        raise InputValidationError(f"{path} must be one of: {choices}")

    expected = schema.get("type")
    if expected is not None and not _matches_type(value, expected):
        raise InputValidationError(
            f"{path} must be {expected} (got {_type_label(value)})")

    if expected == "string":
        length = len(value)
        min_length = schema.get("minLength")
        if min_length is not None and length < min_length:
            raise InputValidationError(
                f"{path} must be at least {min_length} character(s)")
        max_length = schema.get("maxLength")
        if max_length is not None and length > max_length:
            raise InputValidationError(
                f"{path} must be at most {max_length} character(s)")
        pattern = schema.get("pattern")
        if pattern and re.search(pattern, value) is None:
            raise InputValidationError(
                f"{path} does not match pattern {pattern!r}")
    elif expected == "integer":
        if "minimum" in schema and value < schema["minimum"]:
            raise InputValidationError(
                f"{path} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise InputValidationError(
                f"{path} must be <= {schema['maximum']}")
    elif expected == "number":
        if "minimum" in schema and value < schema["minimum"]:
            raise InputValidationError(
                f"{path} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise InputValidationError(
                f"{path} must be <= {schema['maximum']}")
    elif expected == "object":
        for key in schema.get("required", ()):
            if key not in value:
                raise InputValidationError(
                    f"{path} is missing required property '{key}'")
        properties = schema.get("properties", {})
        for key, sub_schema in properties.items():
            if key in value:
                _validate_node(sub_schema, value[key], f"{path}.{key}")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(properties))
            if extra:
                raise InputValidationError(
                    f"{path} has unexpected properties: "
                    f"{', '.join(repr(name) for name in extra)}")
    elif expected == "array":
        min_items = schema.get("minItems")
        if min_items is not None and len(value) < min_items:
            raise InputValidationError(
                f"{path} must contain at least {min_items} item(s)")
        max_items = schema.get("maxItems")
        if max_items is not None and len(value) > max_items:
            raise InputValidationError(
                f"{path} must contain at most {max_items} item(s)")
        item_schema = schema.get("items")
        if item_schema:
            for index, item in enumerate(value):
                _validate_node(item_schema, item, f"{path}[{index}]")


def validate_input(schema: dict, value: Any) -> None:
    """Raise InputValidationError when value does not match schema.

    Supports the subset used by ToolSpec: type, enum, anyOf, string
    length/pattern, numeric bounds, object properties/required, and array
    item/count constraints.
    """
    _validate_node(schema, value, "input")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    effect_class: str
    timeout: int
    func: Callable[..., Any]
    is_polling: bool = False
    action_effects: dict[str, str] = field(default_factory=dict)
    polling_actions: frozenset[str] = frozenset()
    brief: str | None = None
    tier: str | None = None

    def _declared_actions(self) -> tuple:
        action_schema = (self.input_schema.get("properties") or {}).get(
            "action") or {}
        enum = action_schema.get("enum")
        return tuple(enum) if isinstance(enum, (list, tuple)) else ()

    def __post_init__(self):
        if not _NAME_RE.fullmatch(self.name or ""):
            raise ValueError(
                f"tool name must be snake_case, got {self.name!r}")
        if not str(self.description or "").strip():
            raise ValueError(f"tool '{self.name}' needs a description")
        if not isinstance(self.input_schema, dict):
            raise TypeError(f"tool '{self.name}' input_schema must be a dict")
        if self.effect_class not in EFFECT_CLASSES:
            raise ValueError(
                f"tool '{self.name}' effect_class must be one of "
                f"{sorted(EFFECT_CLASSES)}")
        if (isinstance(self.timeout, bool)
                or not isinstance(self.timeout, int)
                or self.timeout <= 0):
            raise ValueError(
                f"tool '{self.name}' timeout must be a positive integer")
        if not isinstance(self.is_polling, bool):
            raise TypeError(
                f"tool '{self.name}' is_polling must be a boolean")
        declared = set(self._declared_actions())
        for action, effect in self.action_effects.items():
            if action not in declared:
                raise ValueError(
                    f"tool '{self.name}' maps action '{action}' to an effect "
                    "but its schema does not declare that action")
            if effect not in EFFECT_CLASSES:
                raise ValueError(
                    f"tool '{self.name}' action_effects['{action}'] must be "
                    f"one of {sorted(EFFECT_CLASSES)}")
        if self.action_effects:
            worst = max(self.action_effects.values(),
                        key=lambda effect: SEVERITY[effect])
            if self.effect_class != worst:
                raise ValueError(
                    f"tool '{self.name}' effect_class must be '{worst}', the "
                    "worst class its actions can perform")
        if self.polling_actions:
            if not self.action_effects:
                raise ValueError(
                    f"tool '{self.name}' declares polling_actions with no "
                    "action_effects map")
            unknown = sorted(set(self.polling_actions) - declared)
            if unknown:
                raise ValueError(
                    f"tool '{self.name}' polls undeclared actions: "
                    + ", ".join(repr(action) for action in unknown))
        if self.tier is not None and self.tier not in TIERS:
            raise ValueError(
                f"tool '{self.name}' tier must be one of {list(TIERS)} "
                f"or None, got {self.tier!r}")
        if self.brief is not None:
            if not str(self.brief).strip():
                raise ValueError(
                    f"tool '{self.name}' brief must be non-empty text or None")
            if len(self.brief) > BRIEF_MAX_CHARS:
                raise ValueError(
                    f"tool '{self.name}' brief must be at most "
                    f"{BRIEF_MAX_CHARS} characters, got {len(self.brief)}")
        if not callable(self.func):
            raise TypeError(f"tool '{self.name}' func must be callable")

    def validate(self, value: Any) -> None:
        validate_input(self.input_schema, value)

    def promote_nested_input(self, value: Any) -> dict | None:
        """The call object a stringified `input` carries, if this spec allows it.

        Reading the nested spelling is only half of it. The object may replace
        `input` when its action is one this cluster declares and nothing else:
        an unknown verb, a cluster with no verbs, and a plain string all return
        None, so they fail validation exactly as they did before.
        """
        nested = _nested_call(value)
        if nested is None:
            return None
        action = _clean_action(nested.get("action"))
        if action is None or action not in self._declared_actions():
            return None
        return nested

    def catalog_description(self) -> str:
        """Schema-bearing description shared by the prompt and catalog."""
        schema = json.dumps(
            self.input_schema, sort_keys=True, separators=(",", ":"))
        effect = self.effect_class
        if self.action_effects:
            effect = f"{effect}, {len(self.action_effects)} actions"
        return (f"[{effect}, {self.timeout}s] "
                f"{self.description} input: {schema}")


def effective_effect_class(spec: ToolSpec, payload: Any) -> str:
    """Effect class for one call; an unknown action keeps the declared worst."""
    if not spec.action_effects:
        return spec.effect_class
    return spec.action_effects.get(action_of(payload), spec.effect_class)


def effective_is_polling(spec: ToolSpec, payload: Any) -> bool:
    """Polling belongs to an action, never to a whole domain tool."""
    if not spec.polling_actions:
        return spec.is_polling
    return action_of(payload) in spec.polling_actions


class ToolRegistry:
    """Name-keyed ToolSpec collection with prompt-catalog generation."""

    def __init__(self):
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        if not isinstance(spec, ToolSpec):
            raise TypeError("registry only accepts ToolSpec instances")
        if spec.name in self._specs:
            raise ValueError(f"tool '{spec.name}' is already registered")
        # A spec that declares its own brief keeps it; the generated table only
        # fills the ones that never had one.
        if spec.brief is None and BRIEFS.get(spec.name):
            spec = replace(spec, brief=BRIEFS[spec.name])
        self._specs[spec.name] = spec
        return spec

    def replace(self, spec: ToolSpec) -> ToolSpec:
        """Swap a live name for a new definition of the same tool.

        `register` refuses a name it already holds, which is right for a native
        collision and wrong for re-discovery: an external declaration that changed
        mid-session has to update the row the model is looking at, not strand the
        turn on the stale one.
        """
        if not isinstance(spec, ToolSpec):
            raise TypeError("registry only accepts ToolSpec instances")
        if spec.name not in self._specs:
            raise ValueError(f"tool '{spec.name}' is not registered")
        if spec.brief is None and BRIEFS.get(spec.name):
            spec = replace(spec, brief=BRIEFS[spec.name])
        self._specs[spec.name] = spec
        return spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def describe(self, name: str) -> str | None:
        spec = self.get(name)
        return spec.catalog_description() if spec is not None else None

    def __contains__(self, name: str) -> bool:
        return name in self._specs

    def __len__(self) -> int:
        return len(self._specs)

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(self._specs[name] for name in sorted(self._specs))

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(spec.name for spec in self.specs)

    def catalog_text(self) -> str:
        """Prompt-ready catalog, one bullet per migrated tool."""
        lines = []
        for spec in self.specs:
            lines.append(f"- {spec.name} {spec.catalog_description()}")
        return "\n".join(lines)


@dataclass(frozen=True)
class Budget:
    """The two limits a turn can afford: how many, and how much prose.

    A model's problem is two problems, so either limit can bite first. `None`
    on both means no budget at all, which is the shape this repo runs with
    today and must keep producing byte for byte.
    """
    max_tools: int | None = None
    max_chars: int | None = None

    def __post_init__(self):
        for label, value in (("max_tools", self.max_tools),
                             ("max_chars", self.max_chars)):
            if value is None:
                continue
            if (isinstance(value, bool) or not isinstance(value, int)
                    or value <= 0):
                raise ValueError(
                    f"{label} must be a positive integer or None, got {value!r}")


@dataclass(frozen=True)
class PricedDecl:
    """One declaration as the caller measured it, plus what it can shrink to.

    Prices are supplied rather than computed here: this module cannot import
    the request builder without depending on it, and a budget that sized its
    own shape would drift from the shape actually sent.
    """
    name: str
    chars: int
    tier: str | None = None
    brief_chars: int | None = None


@dataclass(frozen=True)
class BudgetPlan:
    names: tuple[str, ...]
    briefs: frozenset[str]
    dropped: tuple[str, ...]
    chars: int
    fits: bool


def _wire_cost(decl: PricedDecl, use_brief: bool) -> int:
    if use_brief and decl.brief_chars is not None:
        return decl.brief_chars
    return decl.chars


def budget(decls, limits: Budget | None = None) -> BudgetPlan:
    """Choose which declarations a turn affords, and how each one reads.

    Three stages, cheapest consequence last: keep everything at length, then
    keep everything with briefs, then lose `extra` rows. A brief is tried
    before a tool is dropped so the short form buys a slot instead of merely
    leaving a smaller set. Rows that do not fit are skipped, not stopped at,
    and the core tier is never dropped — if the core floor alone will not fit,
    the plan says so through `fits` rather than hiding a core tool.
    """
    decls = list(decls or ())
    order = [decl.name for decl in decls]
    priced = {decl.name: decl for decl in decls}
    has_limits = limits is not None and (
        limits.max_tools is not None or limits.max_chars is not None)
    if not has_limits:
        limits = None

    def _ordered(names) -> list[str]:
        chosen = set(names)
        return [name for name in order if name in chosen]

    def _affords(names, use_brief: bool) -> bool:
        chosen = _ordered(names)
        if limits.max_tools is not None and len(chosen) > limits.max_tools:
            return False
        total = sum(_wire_cost(priced[name], use_brief) for name in chosen)
        return not (limits.max_chars is not None
                    and total > limits.max_chars)

    def _plan(names, use_brief: bool, fits: bool = True) -> BudgetPlan:
        chosen = _ordered(names)
        briefs = frozenset(
            name for name in chosen
            if use_brief and priced[name].brief_chars is not None)
        return BudgetPlan(
            names=tuple(chosen),
            briefs=briefs,
            dropped=tuple(name for name in order if name not in set(chosen)),
            chars=sum(_wire_cost(priced[name], name in briefs)
                      for name in chosen),
            fits=fits)

    if limits is None:
        return _plan(order, False)
    if _affords(order, False):
        return _plan(order, False)
    if _affords(order, True):
        return _plan(order, True)

    core = [name for name in order if priced[name].tier == "core"]
    extras = [name for name in order if priced[name].tier != "core"]

    def _search(use_brief: bool) -> BudgetPlan | None:
        # Each mode drops the row that is dearest in the prose it would send,
        # so a plan that ships fat is never chosen by a brief's price. Losing
        # the dearest optional row buys back the most room per tool dropped;
        # ties go to the one that came first, so the choice is stable.
        keep = list(extras)
        while True:
            if _affords(core + keep, use_brief):
                return _plan(core + keep, use_brief)
            if not keep:
                return None
            keep.remove(max(keep, key=lambda name: _wire_cost(priced[name], use_brief)))

    fat = _search(False)
    briefed = _search(True)
    # A brief is only worth taking when it buys a row the fat plan cannot
    # afford; at the same row count the full description ships. A tool-count
    # limit alone therefore never earns a brief, because short prose only buys
    # something when characters are the scarce resource.
    if fat is not None and (briefed is None or len(fat.names) >= len(briefed.names)):
        return fat
    if briefed is not None:
        return briefed
    return _plan(core, True, fits=False)


def _batch_call(item: Any) -> tuple[Any, Any]:
    """(name, payload) for a batch item given as a name or an action dict."""
    if isinstance(item, dict):
        return item.get("tool"), item
    return item, None


def batch_execution_mode(
        actions, registry: ToolRegistry) -> tuple[str | None, str | None]:
    """Return (mode, rejection); mixed batches run sequentially.

    Items are tool names or whole action dicts. A dict lets a domain tool's
    action pick its own effect class instead of the tool's declared worst, so
    a read action inside a write-class cluster still batches in parallel.

    Unregistered tools fail closed: without a spec the effect class cannot be
    verified, so they may not ride along with any other action.
    """
    items = list(actions)
    if len(items) > MAX_BATCH_ACTIONS:
        return None, BATCH_SIZE_ERROR
    calls = [_batch_call(item) for item in items]
    if any(name == "request_tool" for name, _payload in calls):
        return None, BATCH_GRANT_ERROR
    specs = []
    for name, payload in calls:
        tool, action = call_action(name, payload)
        spec = (
            registry.get(tool)
            if registry is not None and isinstance(tool, str)
            else None
        )
        if spec is None:
            return None, BATCH_UNKNOWN_ERROR
        # A retired name's action lives in ALIASES, not in the item, so the
        # effect class is read from the resolved pair: two screen reads batch
        # in parallel, and a retired write name never batches as a read.
        specs.append((spec, {"action": action} if action else payload))
    if all(effective_effect_class(spec, payload) == "read_only"
           for spec, payload in specs):
        return BATCH_PARALLEL, None
    return BATCH_SEQUENTIAL, None
