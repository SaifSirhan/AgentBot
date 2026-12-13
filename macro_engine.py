"""Replayable OS-control macros stored as JSON under the memory directory.

A macro is a JSON list of steps:

    [{"action": "hotkey", "keys": ["ctrl", "f"]},
     {"action": "click", "x": 100, "y": 200},
     {"action": "type", "text": "{{TITLE}}"},
     {"action": "wait", "seconds": 1}]

Storage defaults to %LOCALAPPDATA%\\AgentMemory\\macros and follows
AGENT_MEMORY_DIR when configured, because that is the app's active memory root.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, List

import config

MACRO_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
MAX_STEPS = 100
MAX_TYPE_CHARS = 5_000
MAX_WAIT_SECONDS = 60.0


class MacroError(Exception):
    """A macro could not be saved, loaded, or run."""


def macros_dir() -> Path:
    path = Path(config.memory_path("macros"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def normalise_name(name: str) -> str:
    slug = (name or "").strip().lower().replace(" ", "_")
    if not MACRO_NAME_RE.fullmatch(slug):
        raise MacroError(
            "macro name must be letters, digits, _ or - (max 64)")
    return slug


def macro_path(name: str, directory=None) -> Path:
    """Where one macro lives.

    `directory` overrides the memory store for a caller that was handed its own macro
    directory — the learner is given one, and a macro written anywhere else is a file
    nothing will ever read back.
    """
    if directory is None:
        return macros_dir() / f"{normalise_name(name)}.json"
    return Path(directory) / f"{normalise_name(name)}.json"


def _validate_steps(steps: Any) -> List[dict]:
    if not isinstance(steps, list):
        raise MacroError("macro must be a JSON list of steps")
    if not steps:
        raise MacroError("macro has no steps")
    if len(steps) > MAX_STEPS:
        raise MacroError(f"macro has too many steps (max {MAX_STEPS})")

    clean: List[dict] = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise MacroError(f"step {index} is not an object")
        action = step.get("action")
        if action == "click":
            try:
                x = int(step["x"])
                y = int(step["y"])
            except (KeyError, TypeError, ValueError):
                raise MacroError(
                    f"step {index}: click needs integer x and y") from None
            if x < 0 or y < 0:
                raise MacroError(
                    f"step {index}: coordinates must be non-negative")
            clean.append({"action": "click", "x": x, "y": y})
        elif action == "type":
            text = step.get("text")
            if not isinstance(text, str) or not text:
                raise MacroError(f"step {index}: type needs non-empty text")
            if len(text) > MAX_TYPE_CHARS:
                raise MacroError(
                    f"step {index}: text is too long (max {MAX_TYPE_CHARS})")
            clean.append({"action": "type", "text": text})
        elif action == "hotkey":
            keys = step.get("keys")
            if not isinstance(keys, list) or not keys:
                raise MacroError(
                    f"step {index}: hotkey needs a non-empty list of keys")
            clean_keys = []
            for key in keys:
                if not isinstance(key, str) or not key.strip():
                    raise MacroError(
                        f"step {index}: hotkey keys must be non-empty strings")
                clean_keys.append(key.strip().lower())
            clean.append({"action": "hotkey", "keys": clean_keys})
        elif action == "wait":
            try:
                seconds = float(step.get("seconds", 0))
            except (TypeError, ValueError):
                raise MacroError(
                    f"step {index}: wait needs numeric seconds") from None
            if not 0 <= seconds <= MAX_WAIT_SECONDS:
                raise MacroError(
                    f"step {index}: wait must be 0-{MAX_WAIT_SECONDS:g}s")
            clean.append({"action": "wait", "seconds": seconds})
        else:
            raise MacroError(f"step {index}: unknown action {action!r}")
    return clean


def save_macro(name: str, steps: Any, directory=None) -> str:
    """Validate and write one macro. `steps` may be a list or JSON text."""
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except json.JSONDecodeError as exc:
            raise MacroError(f"steps are not valid JSON: {exc}") from exc
    clean = _validate_steps(steps)

    path = macro_path(name, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(clean, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        raise MacroError(f"could not save macro: {exc}") from exc
    variables = required_variables(clean)
    detail = f"; variables: {', '.join(variables)}" if variables else ""
    return (f"Saved macro '{normalise_name(name)}' "
            f"({len(clean)} steps{detail}).")


def load_macro(name: str, directory=None) -> List[dict]:
    path = macro_path(name, directory)
    if not path.is_file():
        raise MacroError(f"macro not found: {normalise_name(name)}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MacroError(f"could not read macro: {exc}") from exc
    return _validate_steps(data)


def list_macros() -> List[str]:
    try:
        return sorted(p.stem for p in macros_dir().glob("*.json") if p.is_file())
    except OSError:
        return []


# ---------------------------------------------------------------------------
# The bridge from a recorded turn to a replayable macro (roadmap Phase 14).
#
# A trace stores the calls an approved turn made: {"tool": ..., "args": {...}}. A macro
# stores input events: click/type/hotkey/wait. Nothing connected the two, so the learner
# wrote files no reader could play and named a uuid the store had never heard of. Only two
# of the recorded verbs survive that trip intact — a click that carries coordinates and a
# type that carries text. Anything else is dropped rather than guessed, because an
# invented coordinate clicks something real on the user's desktop.
# ---------------------------------------------------------------------------

RECORDED_CLICKS = frozenset({"click", "os_click", "click_coordinates"})
RECORDED_TYPES = frozenset({"type", "os_type", "type_text"})
RECORDED_INPUT_VERBS = RECORDED_CLICKS | RECORDED_TYPES
LEARNED_PREFIX = "learned-"


def slug_for_task(task_name: str, token: str) -> str:
    """A legal macro name for a learned task, e.g. `learned-save-hello-a1b2c3d4`.

    `normalise_name` refuses punctuation on purpose: a macro you name by hand should be
    chosen carefully. A learned name comes from a sentence, so it is rewritten here
    instead of rejected. The trailing token keeps two tasks whose labels clean alike apart
    without spending the 64-character budget on a whole uuid.
    """
    words = re.sub(r"[^a-z0-9]+", "-",
                   str(task_name or "").strip().lower()).strip("-")
    base = f"{LEARNED_PREFIX}{words}"[:55].rstrip("-") or LEARNED_PREFIX.rstrip("-")
    return f"{base}-{str(token)[:8]}"


def recorded_verb(step: Any) -> str:
    """The act a recorded call performed.

    A cluster call keeps its act inside the payload — `tool` only picks the dispatcher —
    so reading `action` first is what lets a real `input_control` recording map at all.
    """
    if not isinstance(step, dict):
        return ""
    args = step.get("args")
    if isinstance(args, dict):
        inner = str(args.get("action") or "").strip().lower()
        if inner:
            return inner
    return str(step.get("tool") or "").strip().lower()


def _coords(args: dict):
    """(x, y) from a `{"x":..,"y":..}` payload or a `"120,240"`-style input, else None."""
    x, y = args.get("x"), args.get("y")
    if x is not None and y is not None:
        try:
            return int(str(x).strip()), int(str(y).strip())
        except (TypeError, ValueError):
            return None
    head = str(args.get("input") or args.get("text") or "").split("|", 1)[0]
    parts = [bit.strip() for bit in head.split(",")]
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def step_from_recorded(step: Any) -> dict | None:
    """One recorded tool call as a macro step, or None when it cannot be replayed."""
    if not isinstance(step, dict):
        return None
    args = step.get("args")
    if not isinstance(args, dict):
        return None
    verb = recorded_verb(step)
    if verb in RECORDED_CLICKS:
        coords = _coords(args)
        if coords is None or coords[0] < 0 or coords[1] < 0:
            return None
        return {"action": "click", "x": coords[0], "y": coords[1]}
    if verb in RECORDED_TYPES:
        text = args.get("text") or args.get("input")
        if not isinstance(text, str) or not text.strip():
            return None
        if len(text) > MAX_TYPE_CHARS:
            return None
        return {"action": "type", "text": text}
    return None


def is_input_step(step: Any) -> bool:
    """Whether a recorded call was meant to be an input event.

    Distinguishes a step that is not macro material (a screenshot, a window focus) from a
    step that claims to be a click or a type and has lost the half that makes it one.
    """
    return recorded_verb(step) in RECORDED_INPUT_VERBS


def steps_from_recording(recorded: Any) -> tuple[List[dict], int, int]:
    """(macro steps, steps skipped, input steps that cannot be replayed).

    Accepts a sequence of `{"tool", "args"}` steps or a v1 record holding one.
    """
    if isinstance(recorded, dict):
        recorded = recorded.get("steps")
    steps: List[dict] = []
    skipped = 0
    incomplete = 0
    for item in recorded or ():
        step = step_from_recorded(item)
        if step is not None:
            steps.append(step)
        elif is_input_step(item):
            incomplete += 1
        else:
            skipped += 1
    return steps, skipped, incomplete


def save_recording(name: str, recorded: Any, directory=None) -> str:
    """Store an approved trace as the macro that replays its input events.

    Reads and window titles are skipped: they were never input events. A click that
    carries no coordinates, or a type with no text, aborts the whole macro instead. The
    alternative is a file that plays the keystrokes of a task into whatever window happens
    to have focus, which is exactly what the recording was supposed to make unnecessary.
    """
    steps, skipped, incomplete = steps_from_recording(recorded)
    if incomplete:
        raise MacroError(
            f"recording has {incomplete} input step(s) with no coordinates or text; "
            "saving it would replay a half task")
    if not steps:
        raise MacroError(
            "recording has no replayable steps: nothing it did was a click with "
            "coordinates or a type with text")
    message = save_macro(name, steps, directory=directory)
    if skipped:
        message += f" Skipped {skipped} step(s) with no replayable form."
    return message


def required_variables(steps: List[dict]) -> List[str]:
    """Placeholder names used by type steps, sorted."""
    names = set()
    for step in steps:
        if isinstance(step, dict) and step.get("action") == "type":
            text = str(step.get("text") or "")
            names.update(match.group(1) for match in _PLACEHOLDER_RE.finditer(text))
    return sorted(names)


def _normalise_variables(variables: Any) -> dict:
    if variables is None:
        return {}
    if not isinstance(variables, dict):
        raise MacroError("variables must be a JSON object")
    clean = {}
    for key, value in variables.items():
        if not isinstance(key, str) or not key.strip():
            raise MacroError("variable names must be non-empty strings")
        if isinstance(value, str):
            clean[key] = value
        elif isinstance(value, (int, float, bool)):
            clean[key] = str(value)
        else:
            raise MacroError(f"variable '{key}' must be a string or number")
    return clean


def _substitute(text: str, variables: dict) -> str:
    return _PLACEHOLDER_RE.sub(
        lambda match: variables.get(match.group(1), match.group(0)), text)


def _sleep_interruptible(seconds: float, os_control) -> bool:
    """Sleep in slices; return False when the kill switch latches."""
    end = time.time() + seconds
    while True:
        if os_control.kill_switch_active():
            return False
        remaining = end - time.time()
        if remaining <= 0:
            return True
        time.sleep(min(0.2, remaining))


def run_macro(name: str, variables: Any = None, directory=None) -> str:
    """Execute a saved macro, filling {{VAR}} placeholders in typed text.

    Missing variables abort before any click or keystroke, so a half-filled
    macro can never run. Clicks go through click_coordinates, which performs
    exactly one pyautogui click and a 0.5s post-click settle.
    """
    steps = load_macro(name, directory)
    try:
        variables = _normalise_variables(variables)
    except MacroError as exc:
        return f"ERROR: {exc}"
    missing = [v for v in required_variables(steps) if v not in variables]
    if missing:
        return (f"ERROR: macro '{normalise_name(name)}' needs variables: "
                f"{', '.join(missing)}. Pass them as name|{{\"VAR\":\"value\"}}.")
    import os_control

    for step in steps:
        if os_control.kill_switch_active():
            return "ABORTED: kill switch is latched (Ctrl+Alt+Shift+Esc)."
        action = step["action"]
        if action == "click":
            result = os_control.click_coordinates(f"{step['x']},{step['y']}")
            if result.startswith(("ABORTED", "ERROR")):
                return result
        elif action == "type":
            result = os_control.type_text(_substitute(step["text"], variables))
            if result.startswith(("ABORTED", "ERROR")):
                return result
        elif action == "hotkey":
            result = os_control.hotkey(step["keys"])
            if result.startswith(("ABORTED", "ERROR")):
                return result
        elif action == "wait":
            if not _sleep_interruptible(step["seconds"], os_control):
                return "ABORTED: kill switch is latched (Ctrl+Alt+Shift+Esc)."

    return f"Played macro '{normalise_name(name)}' ({len(steps)} steps)."
