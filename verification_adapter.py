"""Host adapter that connects AgentBot's turn log to VerificationEngine.

The engine verifies recorded executions, so this adapter replays the turn's
successful tool outputs as evidence. Mutating tools evidence their own action;
read-only tools evidence `READ_ACTION`, which is what a reply like "I searched
the web" actually claims. A tool that only looked at something still proves
nothing about a mutation.
"""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import os
import re
import stat
import traceback
from collections.abc import Iterable
from threading import Event

from verification_engine import (
    _ACTION_FORMS,
    _COMPLETION,
    _FIRST_PERSON,
    ERROR_REPLY,  # noqa: F401  re-export: agent.py, tests/test_provider_stop.py, tests/test_verification_turn.py read verification_adapter.ERROR_REPLY
    ToolResult,
    ToolSpec,
    VerificationEngine,
    _check_cancelled,
)
from tool_registry import call_action, effective_effect_class
from tool_outcome import ToolOutcome

RETRY_MESSAGE = (
    "ERROR: Your claim was rejected by the verification engine because you "
    "did not actually run the tool. Try again."
)
MAX_RETRIES = 1

_PYTHON_RECEIPT_KEY = os.urandom(32)
_PYTHON_RECEIPT_MARKER = "[KESTREL_PYTHON_RECEIPT] "
_PYTHON_MAX_TARGETS = 64
_PYTHON_MAX_HASH_BYTES = 32 * 1024 * 1024
_PYTHON_MAX_RECEIPT_BYTES = 512 * 1024
_PYTHON_STATE_KEYS = frozenset({
    "kind", "size", "mtime_ns", "dev", "ino", "sha256", "link_target",
})
_PYTHON_FILE_ACTIONS = frozenset({"save", "create", "edit", "delete"})
_PYTHON_PATH_PATTERN = re.compile(
    r"(?P<quoted>[\"'`](?P<quoted_path>(?:[A-Za-z]:[\\/]|\\\\|\.{1,2}[\\/])"
    r"[^\"'\r\n`]+)[\"'`])"
    r"|(?P<absolute>(?:[A-Za-z]:[\\/]|\\\\)[^\s\"'`<>|]+)"
    r"|(?P<relative>(?:\.{1,2}[\\/])?(?:[A-Za-z0-9_.-]+[\\/])+"
    r"[A-Za-z0-9_.-]+)"
    r"|(?P<filename>(?<![A-Za-z0-9_.-])[A-Za-z0-9_-]+"
    r"(?:\.[A-Za-z0-9_-]+)+)(?![A-Za-z0-9_-])"
)
_PYTHON_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)

ENFORCED_ACTIONS = frozenset({
    "translate",
    "save", "create", "edit", "delete", "move", "copy", "send", "publish",
    "run", "schedule", "install", "download", "upload", "deploy", "convert",
    "rename", "compress", "extract", "restart", "stop", "backup", "restore",
    "connect", "configure", "enable", "disable", "apply", "format", "clean",
})

# The action a successful observation evidences. Deliberately absent from
# ENFORCED_ACTIONS: it satisfies "I searched / I read / I checked" and can
# never satisfy a mutation claim.
READ_ACTION = "read"

# Names the registry has not migrated yet. Registered tools report their own
# effect_class, so this list only covers the legacy dispatcher.
# `describe_image` left with the `images` collapse: `images[describe]` states
# read_only in `IMAGES_ACTION_EFFECTS`, so the spec answers it and keeping the name
# here too is the double-listing the `read_pixel` ruling in the `input_control`
# block below argued against.
# `describe_images` stays: it is the plural batch helper in `agent.py`, never a tool
# name, and nothing resolves it.
# `clipboard_read` left with the `skills` collapse for the same reason
# `describe_image` did: `skills[clipboard_read]` states read_only in
# `SKILLS_ACTION_EFFECTS`, so the spec answers it. The name never had a flat verb row,
# which is why the act evidences `read` through `tool_is_read_only` rather than
# through `DOMAIN_ACTION_EVIDENCE` below.
LEGACY_READ_ONLY_TOOLS = frozenset({
    "rag_search", "web_fetch", "map_site", "crawl_site", "crawl_managed",
    "describe_images", "ocr_image",
    "extract_text", "scrutinize_text",
    "show_last_result", "inspect_docx",
    "list_symbols", "repo_map", "list_dir", "system_status",
    "check_battery_health", "weather", "air_quality", "news", "search_web",
    "serp_search", "read_file", "find_files", "current_time", "read_artifact",
    "uia_get_text", "watch_folder_list",
})


def tool_is_read_only(tool: str, tool_input=None) -> bool:
    """True when the call only observes. The registry answers for itself.

    A domain tool's declared class is its worst action, so the payload decides
    when it carries an action: `files(read)` observes, `files(write)` does not.
    """
    try:
        import agent
        # Resolve first: a retired name is the cluster call it aliases, and the
        # alias outranks a stray action key in the payload.
        tool, action = call_action(tool, tool_input)
        spec = agent.TOOL_REGISTRY.get(tool)
    except Exception:
        spec = None
    if spec is not None:
        return effective_effect_class(
            spec, {"action": action} if action else tool_input) == "read_only"
    return tool in LEGACY_READ_ONLY_TOOLS


def _first_person_claim(action: str, reply: str) -> bool:
    """Whether the reply says the *agent* performed this action.

    The engine matches bare past tense ("published") with no subject check, so
    a sentence reporting someone else's action reads as the agent's claim.
    Mutation verbs keep their own guard; this only tells "DeepSeek published a
    paper" apart from "I published the site".
    """
    forms = _ACTION_FORMS.get(action)
    if not forms:
        return True
    base, past = forms
    pattern = re.compile(
        rf"{_FIRST_PERSON}[^.!?]{{0,40}}\b(?:{base}|{past})\b", re.IGNORECASE)
    return bool(pattern.search(reply))


def _reported_actions(reply: str, enforced, sources) -> set:
    """Enforced verbs that a successful observation's own text reports.

    Exempting these cannot weaken a real claim: it requires a read-only tool
    that ran, returned the verb in its output, and a reply that never says the
    agent did it.
    """
    if not sources:
        return set()
    reported = set()
    for action in enforced:
        forms = _ACTION_FORMS.get(action)
        if not forms:
            continue
        base, past = forms
        if _first_person_claim(action, reply):
            continue
        verb = re.compile(rf"\b(?:{base}|{past})\b", re.IGNORECASE)
        if any(verb.search(source) for source in sources):
            reported.add(action)
    return reported


def _post_to_social(tool_input):
    """Only the spelling that asked a human can evidence a publish.

    Phase 10 made the retired `post` token a preview: the draft is not on the
    service yet, so a call that only showed the text proves nothing about a post.
    """
    action = tool_input.split("|", 1)[0].strip().lower()
    return {"publish"} if action == "execute" else set()


def _telegram_delete(tool_input):
    parts = tool_input.split("|")
    confirm = parts[-1].strip().lower() if len(parts) > 1 else ""
    return {"delete"} if confirm in ("confirm", "all") else set()


def _schedule_task(tool_input):
    action = tool_input.split("|", 1)[0].strip().lower()
    return set() if action in ("list", "remove") else {"schedule"}


def _whitelist(tool_input):
    # `whitelist` takes a space-separated grammar (`add <word>` / `remove <word>`
    # / `list`, agent.py:5405), unlike the pipe-grained callables above it. This
    # split said "pipe" until §14 item 77 was ruled on 2026-12-07, which meant a
    # real removal evidenced nothing while a pipe spelling the handler rejects
    # evidenced a delete. An empty argument is reachable from the act's own
    # probes, hence the fallback token rather than indexing `split()` directly.
    action = (tool_input.split() or [""])[0].lower()
    return {"delete"} if action == "remove" else set()


def _skill_manage(tool_input):
    action = tool_input.split("|", 1)[0].strip().lower()
    return {"create": {"create"}, "update": {"edit"}, "delete": {"delete"}}.get(action, set())


def _todo(tool_input):
    action = tool_input.split(":", 1)[0].strip().lower()
    return {"delete"} if action in ("remove", "clear") else set()


def _media_control(tool_input):
    return {"stop"} if tool_input.strip().lower() == "stop" else set()


TOOL_EVIDENCE = {
    "write_file": frozenset({"save", "create"}),
    "patch_file": frozenset({"edit"}),
    "make_folder": frozenset({"create"}),
    "move_files": frozenset({"move"}),
    "edit_document": frozenset({"edit", "save"}),
    "edit_docx_safe": frozenset({"edit", "save"}),
    "post_to_social": _post_to_social,
    "send_telegram_message": frozenset({"send"}),
    "telegram_user_send": frozenset({"send"}),
    "telegram_user_edit": frozenset({"edit"}),
    "telegram_user_delete": _telegram_delete,
    "send_image_telegram": frozenset({"send"}),
    "send_gif": frozenset({"send"}),
    "reply_with_gif": frozenset({"send"}),
    "send_maps_url": frozenset({"send"}),
    "send_maps_list": frozenset({"send"}),
    "generate_image": frozenset({"create"}),
    "save_macro": frozenset({"save"}),
    "play_macro": frozenset({"run"}),
    "run_recipe": frozenset({"run"}),
    "run_command": frozenset({"run"}),
    "execute_python": frozenset({"run"}),
    "set_reminder": frozenset({"schedule"}),
    "set_reminder_at": frozenset({"schedule"}),
    "schedule_task": _schedule_task,
    "remember": frozenset({"save"}),
    "forget": frozenset({"delete"}),
    "whitelist": _whitelist,
    "skill_manage": _skill_manage,
    "todo": _todo,
    "set_name": frozenset({"edit", "rename"}),
    "watch_folder": frozenset({"start"}),
    "stop_watching": frozenset({"stop"}),
    "play_on_youtube": frozenset({"start"}),
    "stream_media": frozenset({"start"}),
    "quarantine_file": frozenset({"move"}),
    "deep_research": frozenset({"save", "create"}),
}

# Evidence for one action of a cluster tool, keyed on the resolved
# (tool, action) pair. Without it a collapsed name's verb is lost, and a read
# action would inherit whatever its most mutating sibling can claim.
DOMAIN_ACTION_EVIDENCE = {
    ("screen", "save"): frozenset({"save", "create"}),
    # The capture path writes a PNG too and reports its path, so a screenshot
    # claim is as provable as a save claim. `screenshot_background` never had
    # this entry; the collapse is where the gap became visible.
    ("screen", "screenshot"): frozenset({"save", "create"}),
    # `analyze` is classed with the captures because it hides the GUI, but the
    # only claim it can substantiate is that it looked: it reports text, not a
    # file it promised. Listed here because a non-read_only class removes it
    # from tool_is_read_only's fallback, and that fallback is not evidence.
    ("screen", "analyze"): frozenset({READ_ACTION}),
    # The `desktop` cluster. One row, for the one act whose receipt states the
    # effect it checked: `move` re-reads the window's rectangle and only names the
    # display when the window is inside it, so a non-error line is a placement the
    # machine measured rather than a request it sent. `close` and `focus` keep no
    # row — neither retired name ever had one, and `close`/`focus` are not verbs in
    # the engine's vocabulary at all, so "I closed it" was never a claim the
    # verifier could test. `list` needs none: it declares read_only and falls
    # through to `read`.
    ("desktop", "move"): frozenset({"move"}),
    # The `files` cluster: each entry is the verb its retired name already had,
    # carried onto the resolved action so a collapse cannot silently widen or
    # lose a claim. `open_folder` has none, exactly as the standalone name had
    # none: it opens a window, which no enforced verb describes.
    ("files", "write"): frozenset({"save", "create"}),
    ("files", "patch"): frozenset({"edit"}),
    ("files", "mkdir"): frozenset({"create"}),
    ("files", "move"): frozenset({"move"}),
    # The `system` cluster. A power action stops the machine, so it keeps the
    # verb `shutdown_pc` and friends already carried; `media` stays a callable
    # because only a `stop` argument proves playback stopped.
    ("system", "restart"): frozenset({"restart"}),
    ("system", "shutdown"): frozenset({"stop"}),
    ("system", "sleep"): frozenset({"stop"}),
    ("system", "lock"): frozenset({"stop"}),
    ("system", "media"): _media_control,
    # The four actions whose effect the machine does not keep: a mixer level, a
    # toast, a tone, a launched window. Nothing here can be replayed against a
    # goal, so a successful call and its own return string are the evidence, and
    # an agent that reports one honestly is not punished for the missing artifact.
    # The verbs are the ones those sentences were measured to claim, and each is
    # the action's own vocabulary: `volume` never evidences `save`, `notify` never
    # evidences `delete`. `start` is not in ENFORCED_ACTIONS, so for the tone and
    # the launcher it carries a "Done -" completion without being demandable. The
    # grant is a turn's verb set, not a verb-and-object match, so a toast vouches
    # for `send` whatever the sentence's object is; that cost is ruled on and
    # measured in the Phase 1 design spec, §14 item 15.
    ("system", "volume"): frozenset({"edit"}),
    ("system", "undo_volume"): frozenset({"restore", "edit"}),
    # The stack undo carries the same two verbs as the volume slot it imitates,
    # and deliberately not `move`, `create` or `delete`: rolling a move back is
    # not evidence the move the goal asked for happened, and undoing a write that
    # created a file must not vouch for a deletion the user wanted.
    ("system", "undo"): frozenset({"restore", "edit"}),
    ("system", "notify"): frozenset({"send", "publish"}),
    ("system", "beep"): frozenset({"start"}),
    ("system", "open_app"): frozenset({"start"}),
    # The `web` cluster. The six read actions and the four that only drive a
    # browser need no row: the first fall through `tool_is_read_only` to `read`,
    # the second prove nothing, exactly as `open_website` and `browse_web` proved
    # nothing alone. These two are the actions whose own name carried a verb.
    ("web", "recipe"): TOOL_EVIDENCE["run_recipe"],
    ("web", "research"): TOOL_EVIDENCE["deep_research"],
    # The `tasks` cluster. The four rows are the members whose own name carried a
    # verb, carried onto the resolved action so a collapse cannot silently widen
    # or lose a claim. `schedule` and `todo` stay callables because only their
    # create argument proves anything: `todo("remove: 0")` evidences a delete and
    # `todo("list")` evidences nothing. The eight ledger actions need no row,
    # exactly as `add_task` needed none before it had a spec. The two listing
    # actions fall through `tool_is_read_only` to `read`, and that is new for
    # `reminders`: it had no spec and is not in the legacy list, so it evidenced
    # nothing at all until the cluster declared what it does.
    ("tasks", "remind"): TOOL_EVIDENCE["set_reminder"],
    ("tasks", "remind_at"): TOOL_EVIDENCE["set_reminder_at"],
    ("tasks", "schedule"): TOOL_EVIDENCE["schedule_task"],
    ("tasks", "todo"): TOOL_EVIDENCE["todo"],
    # The `memory` cluster. Three rows, one per action whose standalone name
    # carried a verb, so the collapse loses none of them. The two reads need no
    # row: `search` fell through the legacy read-only list before and falls
    # through the action table now. `brains` is the change, and it is deliberate:
    # `list_brains` had no spec and no legacy row, so an honest "I checked which
    # providers are up" evidenced nothing at all until the cluster declared what
    # the action does.
    ("memory", "remember"): TOOL_EVIDENCE["remember"],
    ("memory", "forget"): TOOL_EVIDENCE["forget"],
    ("memory", "name"): TOOL_EVIDENCE["set_name"],
    # The `telegram` cluster. Five rows, one per outward act, carried by identity
    # from the flat table rather than restated, so `delete` keeps reading the
    # trailing token the same way and the two tables cannot drift apart. The two
    # group-chat reads need no row: they fall through `tool_is_read_only` to
    # `read`, and that is the change, and it is deliberate. Neither name had a
    # spec, a flat row, or a legacy read-only row, so an honest "I searched the
    # export" evidenced nothing at all until the cluster declared the action
    # read_only.
    ("telegram", "notify"): TOOL_EVIDENCE["send_telegram_message"],
    ("telegram", "send"): TOOL_EVIDENCE["telegram_user_send"],
    ("telegram", "edit"): TOOL_EVIDENCE["telegram_user_edit"],
    ("telegram", "image"): TOOL_EVIDENCE["send_image_telegram"],
    ("telegram", "delete"): TOOL_EVIDENCE["telegram_user_delete"],
    # The `gmail` cluster. Six rows, and since Phase 6 all six are load-bearing.
    # While the cluster was classed `read_only` end to end, the three reads needed
    # no row: they fell through `tool_is_read_only` to `read`. A write cluster has no
    # such fallback, so a missing row would evidence nothing — the safe direction, but
    # it would silently un-prove an honest "I checked your unread mail". The writes
    # keep their own vocabulary: a draft's receipt says "It was not sent and nothing
    # reached the recipients", so it vouches for `create` and never for `send`.
    ("gmail", "unread"): frozenset({READ_ACTION}),
    ("gmail", "read"): frozenset({READ_ACTION}),
    ("gmail", "search"): frozenset({READ_ACTION}),
    ("gmail", "draft"): frozenset({"create"}),
    ("gmail", "send"): frozenset({"send"}),
    ("gmail", "reply"): frozenset({"send"}),
    # The `calendar` cluster (roadmap Phase 6b). The reads need their rows for the
    # gmail reason: a write-classed cluster has no `tool_is_read_only` fallback, so
    # an unevidenced "you have three events on Thursday" would prove nothing. The
    # writes vouch for the verb the receipt actually uses -- both answer with a
    # server event id, which is the only thing separating a booked event from a
    # preview that said "Not created".
    ("calendar", "list"): frozenset({READ_ACTION}),
    ("calendar", "search"): frozenset({READ_ACTION}),
    ("calendar", "create"): frozenset({"create"}),
    ("calendar", "update"): frozenset({"edit"}),
    # The `media` cluster. Two rows, carried by identity from the flat table for
    # the only two members that had a verb at all. The other five need no row and
    # gain none: none of them was listed as read-only, so an "I queued it" or an
    # "I closed the tab" evidenced nothing before the collapse and still does.
    # `links` is the near-miss worth remembering — reading a search page is not a
    # read the machine can prove, and `get_video_links` drives Selenium to get it.
    ("media", "play"): TOOL_EVIDENCE["play_on_youtube"],
    ("media", "stream"): TOOL_EVIDENCE["stream_media"],
    # The `documents` cluster. Two rows, carried by identity from the flat table
    # for the two members that had a verb at all. The other three need no row and
    # gain none: `inspect` already fell through the legacy read-only list to
    # `read`, and neither `read` nor `language` was listed anywhere, so an "I read
    # the file" or "I set the locale" evidenced nothing before and still does.
    # `read` is the parity trap worth remembering — the act is named for reading
    # but opens Word through COM, so it keeps the `write` class its standalone
    # name had rather than buying a read exemption the machine cannot support.
    ("documents", "edit"): TOOL_EVIDENCE["edit_document"],
    ("documents", "edit_safe"): TOOL_EVIDENCE["edit_docx_safe"],
    # The `input_control` cluster. Two rows, carried by identity from the flat
    # table for the only two members that had a verb at all. The other five need
    # no row and gain none: `click`, `type` and the UIA pair drive the machine but
    # report nothing replayable, so a click claim was unprovable before and stays
    # unprovable. `read_pixel` is the parity case worth naming — it falls through
    # the action table to `read` now instead of the legacy list it used to be in,
    # which is why its name left that list rather than staying in both places.
    ("input_control", "save_macro"): TOOL_EVIDENCE["save_macro"],
    ("input_control", "play_macro"): TOOL_EVIDENCE["play_macro"],
    # The `images` cluster. Three rows, carried by identity from the flat table for
    # the only three members that had a verb at all. `describe` needs none and gains
    # none: it is the cluster's read_only act, so it falls through to `read` exactly
    # as `files[read]` does, and giving it a verb would let an observation support a
    # mutation claim.
    ("images", "generate"): TOOL_EVIDENCE["generate_image"],
    ("images", "reply_gif"): TOOL_EVIDENCE["reply_with_gif"],
    ("images", "send_gif"): TOOL_EVIDENCE["send_gif"],
    # The `security_lab` cluster. One row, carried by identity from the flat table for
    # the only member that had a verb at all. The three reads need no row and gain
    # `read` through `tool_is_read_only`, which is the change this spec introduces:
    # none of the three was listed as read-only anywhere, so an honest "I scanned the
    # file" evidenced nothing at all before the cluster declared the acts read_only.
    ("security_lab", "quarantine"): TOOL_EVIDENCE["quarantine_file"],
    # The `skills` cluster. Seven rows, carried by identity from the flat table for
    # the only seven members that had a verb at all. Three need no row and gain none:
    # `clipboard_read` falls through the spec's own class to `read`, and
    # `clipboard_write` and `watch_condition` never had a verb, so a "I copied it" or
    # "I set a threshold alert" evidenced nothing before the collapse and still does.
    # Stating those two would be inventing an effect the retired names never declared.
    #
    # `autocorrect` was the one act whose callable did not speak its handler's
    # grammar: the flat `_whitelist` split its argument on a pipe while
    # `whitelist` takes `add <word>` / `remove <word>` / `list` with a space, so
    # a real removal evidenced nothing and only a pipe spelling the handler
    # rejects returned `delete`. The callable is fixed rather than worked around
    # (§14 item 77, ruled 2026-12-07); the row still rides it by identity so the
    # retired flat spelling and the act cannot drift apart, and
    # `tests/test_skills_cluster.py` pins all four spellings.
    ("skills", "manage"): TOOL_EVIDENCE["skill_manage"],
    ("skills", "watch"): TOOL_EVIDENCE["watch_folder"],
    ("skills", "unwatch"): TOOL_EVIDENCE["stop_watching"],
    ("skills", "publish"): TOOL_EVIDENCE["post_to_social"],
    ("skills", "maps_link"): TOOL_EVIDENCE["send_maps_url"],
    ("skills", "maps_links"): TOOL_EVIDENCE["send_maps_list"],
    ("skills", "autocorrect"): TOOL_EVIDENCE["whitelist"],
}


def _action_input(tool_input) -> str:
    """The argument a cluster call carries, as the standalone name received it.

    A domain payload is an object, so handing it to an evidence callable would
    stringify the whole envelope instead of the `media` argument it inspects.
    """
    if isinstance(tool_input, dict):
        return _text(tool_input.get("input", ""))
    return _text(tool_input)


def _actions_for(tool, tool_input):
    """Evidence actions for one recorded call.

    `tool_input` stays raw so a domain tool's own action can decide whether the
    call observed or mutated; the evidence callables still receive text.
    """
    entry = TOOL_EVIDENCE.get(tool)
    if entry is None:
        entry = DOMAIN_ACTION_EVIDENCE.get(call_action(tool, tool_input))
        if entry is not None:
            if callable(entry):
                return frozenset(entry(_action_input(tool_input)))
            return entry
        if tool_is_read_only(tool, tool_input):
            return frozenset({READ_ACTION})
        return frozenset()
    if callable(entry):
        return frozenset(entry(_action_input(tool_input)))
    return entry


def _text(output):
    if output is None:
        return ""
    return output if isinstance(output, str) else str(output)


def _source_text(execution) -> str:
    """The recorded output as plain text, for verb matching.

    The engine stores it JSON-encoded, so a bare `execution.output` does not
    exist — reading the wrong attribute here would raise inside
    reply_is_supported's catch-all and silently block every reply.
    """
    raw = getattr(execution, "output_json", None)
    if raw is None:
        return ""
    try:
        return _text(json.loads(raw))
    except (TypeError, ValueError):
        return _text(raw)


def _verified(_arguments, result):
    return (
        result.success is True
        and isinstance(result.output, str)
        and bool(result.output.strip())
    )


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_identity(saved_stat):
    return (
        saved_stat.st_dev,
        saved_stat.st_ino,
        saved_stat.st_size,
        saved_stat.st_mtime_ns,
    )


def _open_python_file_no_follow(path):
    if os.name == "nt":
        import msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
            ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
        ]
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        handle = kernel.CreateFileW(
            os.fspath(path), 0x80000000, 0x00000007, None, 3,
            0x00200000 | 0x02000000, None,
        )
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY)
        except Exception:
            kernel.CloseHandle(handle)
            raise
        try:
            return os.fdopen(descriptor, "rb")
        except Exception:
            os.close(descriptor)
            raise
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    return os.fdopen(os.open(path, flags), "rb")


def _python_state(saved_stat, kind, *, sha256=None, link_target=None):
    return {
        "kind": kind,
        "size": saved_stat.st_size,
        "mtime_ns": saved_stat.st_mtime_ns,
        "dev": saved_stat.st_dev,
        "ino": saved_stat.st_ino,
        "sha256": sha256,
        "link_target": link_target,
    }


def _python_file_state(path):
    try:
        saved_stat = os.lstat(path)
    except FileNotFoundError:
        return None
    if getattr(saved_stat, "st_file_attributes", 0) & 0x400:
        link_target = os.readlink(path)
        if _file_identity(os.lstat(path)) != _file_identity(saved_stat):
            raise OSError("reparse point changed while it was being receipted")
        return _python_state(saved_stat, "reparse", link_target=link_target)
    if stat.S_ISDIR(saved_stat.st_mode):
        return _python_state(saved_stat, "directory")
    if not stat.S_ISREG(saved_stat.st_mode):
        raise OSError("not a regular file or directory")
    if saved_stat.st_size > _PYTHON_MAX_HASH_BYTES:
        raise OSError("file too large to receipt")
    digest = hashlib.sha256()
    with _open_python_file_no_follow(path) as source:
        opened_stat = os.fstat(source.fileno())
        if not stat.S_ISREG(opened_stat.st_mode) \
                or _file_identity(opened_stat) != _file_identity(saved_stat):
            raise OSError("file identity changed while it was being receipted")
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
        if _file_identity(os.fstat(source.fileno())) != _file_identity(opened_stat):
            raise OSError("file changed while it was being receipted")
    return _python_state(saved_stat, "file", sha256=digest.hexdigest())


def snapshot_python_file(path):
    return _python_file_state(path)


def _python_receipt_signature(payload):
    canonical = json.dumps(
        payload, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(_PYTHON_RECEIPT_KEY, canonical, hashlib.sha256).hexdigest()


def append_python_receipts(output, before):
    output = output.replace(_PYTHON_RECEIPT_MARKER, "[untrusted receipt marker removed]")
    if len(before) > _PYTHON_MAX_TARGETS:
        return "ERROR: Python mutation receipt target limit exceeded."
    receipts = []
    try:
        for key, previous in before.items():
            current = _python_file_state(key)
            if previous is None and current is None:
                continue
            if previous is not None and previous == current:
                continue
            receipts.append({"path": key, "before": previous, "after": current})
    except Exception as exc:  # noqa: BLE001 - incomplete snapshots cannot prove mutations
        return f"ERROR: Python mutation receipt snapshot failed: {type(exc).__name__}."
    if not receipts:
        return output
    payload = {"receipts": receipts}
    envelope = {
        "payload": payload,
        "signature": _python_receipt_signature(payload),
    }
    marker = _PYTHON_RECEIPT_MARKER + json.dumps(
        envelope, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    )
    if len(marker.encode("utf-8")) > _PYTHON_MAX_RECEIPT_BYTES:
        return "ERROR: Python mutation receipt size limit exceeded."
    return f"{output}\n\n{marker}"


def _valid_python_state(state):
    if state is None:
        return True
    if not isinstance(state, dict) or set(state) != _PYTHON_STATE_KEYS:
        return False
    if state["kind"] not in ("file", "directory", "reparse"):
        return False
    if any(type(state[key]) is not int or state[key] < 0
           for key in ("size", "mtime_ns", "dev", "ino")):
        return False
    if state["kind"] == "file":
        return (
            isinstance(state["sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", state["sha256"]) is not None
            and state["link_target"] is None
        )
    if state["sha256"] is not None:
        return False
    if state["kind"] == "directory":
        return state["link_target"] is None
    return isinstance(state["link_target"], str) and bool(state["link_target"])


def split_python_receipt(output):
    if not isinstance(output, str) or output.count(_PYTHON_RECEIPT_MARKER) != 1:
        return output, ""
    body, receipt = output.split(_PYTHON_RECEIPT_MARKER, 1)
    return body, _PYTHON_RECEIPT_MARKER + receipt


def _verified_python_receipts(output):
    if not isinstance(output, str):
        return ()
    if output.count(_PYTHON_RECEIPT_MARKER) != 1:
        return ()
    marker_at = output.find(_PYTHON_RECEIPT_MARKER)
    receipt_text = output[marker_at + len(_PYTHON_RECEIPT_MARKER):]
    if len(receipt_text.encode("utf-8")) > _PYTHON_MAX_RECEIPT_BYTES:
        return ()
    try:
        envelope = json.loads(receipt_text)
    except (TypeError, ValueError):
        return ()
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        return ()
    payload = envelope["payload"]
    signature = envelope["signature"]
    if not isinstance(payload, dict) or set(payload) != {"receipts"}:
        return ()
    if not isinstance(signature, str) \
            or re.fullmatch(r"[0-9a-f]{64}", signature) is None:
        return ()
    try:
        expected = _python_receipt_signature(payload)
    except (TypeError, ValueError):
        return ()
    if hmac.compare_digest(signature, expected) is not True:
        return ()
    receipts = payload["receipts"]
    if not isinstance(receipts, list) or not 1 <= len(receipts) <= _PYTHON_MAX_TARGETS:
        return ()
    verified = []
    seen = set()
    for receipt in receipts:
        if not isinstance(receipt, dict) \
                or set(receipt) != {"path", "before", "after"}:
            return ()
        path = receipt["path"]
        before = receipt["before"]
        after = receipt["after"]
        if not isinstance(path, str) or not path or "\x00" in path \
                or not os.path.isabs(path):
            return ()
        normalized = os.path.normcase(path)
        if normalized in seen:
            return ()
        seen.add(normalized)
        if not _valid_python_state(before) or not _valid_python_state(after):
            return ()
        if before == after:
            return ()
        try:
            if _python_file_state(path) != after:
                return ()
        except Exception:  # noqa: BLE001 - unavailable state invalidates the receipt
            return ()
        if after is None:
            actions = frozenset({"delete"})
        else:
            actions = frozenset({
                "save", "create" if before is None else "edit",
            })
        verified.append((path, actions))
    return tuple(verified)


def verified_python_actions(output):
    return frozenset().union(*(
        actions for _path, actions in _verified_python_receipts(output)
    ))


def _verified_python(_arguments, result):
    return _verified(_arguments, result) and bool(verified_python_actions(result.output))


def _verified_docx(_arguments, result):
    """Require a receipt that still matches the file on disk."""
    if not _verified(_arguments, result):
        return False
    try:
        payload = json.loads(result.output)
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return False
    changes = payload.get("changes")
    if type(changes) is not int or changes <= 0:
        return False
    receipt = payload.get("receipt")
    if not isinstance(receipt, dict):
        return False
    path = receipt.get("path")
    size = receipt.get("size")
    mtime_ns = receipt.get("mtime_ns")
    sha256 = receipt.get("sha256")
    if not isinstance(path, str) or not path:
        return False
    if type(size) is not int or size < 0:
        return False
    if type(mtime_ns) is not int or mtime_ns < 0:
        return False
    if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
        return False
    try:
        saved_stat = os.stat(path)
        if not stat.S_ISREG(saved_stat.st_mode):
            return False
        if saved_stat.st_size != size or saved_stat.st_mtime_ns != mtime_ns:
            return False
        return _sha256_file(path) == sha256
    except OSError:
        return False


def _edit_safe_call(tool, tool_input=None):
    """Whether one recorded call performs the locked Word edit.

    Keyed on the resolved pair rather than the name: `edit_docx_safe` is an alias
    row now, and an arm that read only `tool` would stop matching as soon as the
    cluster spelling reached it. That silent miss turns `{"ok": false}` back into
    a plain non-error string, so a refused edit would count as a success.
    """
    return call_action(tool, tool_input) == ("documents", "edit_safe")


# The receipt Gmail itself writes: `send_email` and `reply_to_email` both end with
# the id and thread the API returned. `None` in either slot means the response
# carried no token, which is the case this pattern has to refuse.
_DELIVERY_RECEIPT = re.compile(
    r"^(?:Sent|Replied) to .+ \(message id (?P<id>[^,)]+), "
    r"thread (?P<thread>[^)]+)\)\.")


def _gmail_delivery_call(tool, tool_input=None):
    """Whether one recorded call was asked to make mail leave the mailbox.

    `draft` stays out of here. Its own receipt says "It was not sent and nothing
    reached the recipients", it evidences `create` rather than `send`, and §9.1
    asks for a server message id only from the acts that mail someone.
    """
    return call_action(tool, tool_input) in (("gmail", "send"), ("gmail", "reply"))


def _verified_delivery(_arguments, result):
    """Require the message id Google handed back, not the wrapper's good news.

    Roadmap §9.1: the verification engine treats "sent" as unproven without a
    server message id. The generic verifier cannot tell these apart because every
    one of them is a successful call that returned text — the preview §7.3 wants
    the model to make first, the denial the user chose, and a `send` whose API
    response came back without an id. Only a real `messages.send` yields an id.
    """
    if not _verified(_arguments, result):
        return False
    match = _DELIVERY_RECEIPT.match(result.output.strip())
    if not match:
        return False
    return all(match.group(name).strip().lower() != "none"
               for name in ("id", "thread"))


# Phase 6b: the calendar write must come back with the id Google assigned. A
# preview says "Not created"/"Not changed", a refusal says ERROR, and both are
# successful calls that returned text, which is exactly what the generic verifier
# cannot tell apart from a booking.
_CALENDAR_WRITE_RECEIPT = re.compile(
    r'''^(?:Created|Updated) ".+" on .+ \(event id (?P<id>[^,)]+), '''
    r'''calendar (?P<calendar>[^)]+)\)\.''')


def _calendar_write_call(tool, tool_input=None):
    """Whether one recorded call was asked to move the user's calendar."""
    return call_action(tool, tool_input) in (("calendar", "create"),
                                             ("calendar", "update"))


def _verified_calendar_write(_arguments, result):
    """Require the event id and calendar the server named, not the wrapper's news."""
    if not _verified(_arguments, result):
        return False
    match = _CALENDAR_WRITE_RECEIPT.match(result.output.strip())
    if not match:
        return False
    return all(match.group(name).strip().lower() != "none"
               for name in ("id", "calendar"))


# Phase 10: the draft id Typefully writes back. A preview says "Not posted", a denial
# says "not approved", a missing key says ERROR, and all three are successful calls
# that returned text -- the same shape `_verified_delivery` had to refuse for Gmail. The
# partial failure line is "Draft created (d1) but scheduling failed: ...", where the
# word "created" lands in the id slot and nothing after it is one of the two endings,
# so a draft that never got a publish time does not evidence a scheduled post.
_TYPEFULLY_PUBLISH_RECEIPT = re.compile(
    r'^Draft (?P<id>\S+) (?:scheduled for (?P<when>.+)|created \(not yet '
    r'scheduled\))\.$')


def _publish_call(tool, tool_input=None):
    """Whether one recorded call was asked to put a post on Typefully."""
    return call_action(tool, tool_input) == ("skills", "publish")


def _verified_typefully_publish(_arguments, result):
    """Require the draft id the service named, not the wrapper's good news."""
    if not _verified(_arguments, result):
        return False
    match = _TYPEFULLY_PUBLISH_RECEIPT.match(result.output.strip())
    if not match:
        return False
    if match.group("id").strip().lower() in ("", "none"):
        return False
    when = match.group("when")
    return when is None or when.strip().lower() not in ("", "none")


def _tool_succeeded(tool, text, tool_input=None):
    if _edit_safe_call(tool, tool_input):
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            return False
        return isinstance(payload, dict) and payload.get("ok") is True
    return bool(text.strip()) and not text.lstrip().lower().startswith("error:")


def build_engine(executions: Iterable[tuple[str, object, object]],
                 stop_event: Event | None = None) -> VerificationEngine:
    _check_cancelled(stop_event)
    tools = {}
    pending = []
    for index, (tool, tool_input, output) in enumerate(executions):
        _check_cancelled(stop_event)
        actions = _actions_for(tool, tool_input)
        text = _text(output)
        python_actions = verified_python_actions(text) if tool == "execute_python" else frozenset()
        actions = actions | python_actions
        if not actions:
            continue
        launch = call_action(tool, tool_input) == ("system", "open_app")
        if isinstance(output, ToolOutcome):
            success = output.completed
        else:
            success = not launch and _tool_succeeded(tool, text, tool_input)
        arguments = {"tool_input": _text(tool_input)}
        if launch:
            arguments["_launch_outcome"] = {
                "state": output.state if isinstance(output, ToolOutcome) else "unverified",
                "target": _action_input(tool_input),
            }
        if _edit_safe_call(tool, tool_input):
            verifier = _verified_docx
        elif _gmail_delivery_call(tool, tool_input):
            verifier = _verified_delivery
        elif _calendar_write_call(tool, tool_input):
            verifier = _verified_calendar_write
        elif _publish_call(tool, tool_input):
            verifier = _verified_typefully_publish
        elif tool == "execute_python" and python_actions:
            verifier = _verified_python
        else:
            verifier = _verified
        key = f"{tool}:{index}"
        tools[key] = ToolSpec(
            run=(lambda _arguments, _text=text, _success=success: ToolResult(
                _success,
                _text if _success else None,
                None if _success else "tool reported an error",
            )),
            verifiers={action: verifier for action in actions},
        )
        pending.append((key, arguments))
    engine = VerificationEngine(tools, stop_event=stop_event)
    for key, arguments in pending:
        _check_cancelled(stop_event)
        engine.execute_tool(key, arguments)
    _check_cancelled(stop_event)
    return engine


def _extract_python_path_targets(text):
    url_spans = [match.span() for match in _PYTHON_URL_PATTERN.finditer(text)]
    targets = []
    for match in _PYTHON_PATH_PATTERN.finditer(text):
        if any(start <= match.start() < end for start, end in url_spans):
            continue
        value = match.group("quoted_path") or match.group("absolute") \
            or match.group("relative") or match.group("filename")
        value = value.strip().rstrip(".,;:!?)]}")
        if value:
            targets.append(value)
    return targets


def _python_path_matches(target, receipt_path):
    if re.match(r"^[A-Za-z]:[\\/]", target) or target.startswith("\\\\"):
        return os.path.normcase(os.path.normpath(target)) \
            == os.path.normcase(os.path.normpath(receipt_path))
    normalized = os.path.normcase(os.path.normpath(target))
    receipt = os.path.normcase(os.path.normpath(receipt_path))
    if "/" not in target and "\\" not in target:
        return os.path.basename(receipt) == normalized
    return receipt.endswith(os.sep + normalized)


def _claimed_python_file_targets(reply, actions):
    matches = []
    for action in actions:
        base, past = _ACTION_FORMS[action]
        pattern = re.compile(
            rf"\b(?:{past})\b|{_FIRST_PERSON}(?:{base})\b", re.IGNORECASE)
        matches.extend(
            (match.start(), match.end(), action) for match in pattern.finditer(reply))
    matches.sort(key=lambda match: match[0])
    targets = {action: set() for action in actions}
    for index, (start, end, action) in enumerate(matches):
        following = re.search(r"(?:[.!?](?=\s|$)|\n)", reply[end:])
        sentence_end = end + following.start() if following else len(reply)
        next_start = matches[index + 1][0] if index + 1 < len(matches) else sentence_end
        segment = reply[end:min(next_start, sentence_end)]
        found = _extract_python_path_targets(segment)
        if not found:
            preceding = list(re.finditer(
                r"(?:[.!?](?=\s|$)|\n)", reply[:start]))
            sentence_start = preceding[-1].end() if preceding else 0
            found = _extract_python_path_targets(reply[sentence_start:start])
        targets[action].update(found)
    return targets


def _python_actions_for_reply(reply, actions, receipts):
    if not receipts:
        return frozenset()
    available = frozenset().union(*(actions for _path, actions in receipts))
    targets = _claimed_python_file_targets(reply, actions)
    supported = set()
    for action in actions & available:
        required = targets[action]
        if all(any(action in receipt_actions and _python_path_matches(target, path)
                   for path, receipt_actions in receipts)
               for target in required):
            supported.add(action)
    return frozenset(supported)


def _launch_claims_supported(engine, reply):
    launches = {}
    for execution in engine.executions:
        engine.check_cancelled()
        outcome = json.loads(execution.arguments_json).get("_launch_outcome")
        if outcome is not None:
            target = VerificationEngine._normalize(outcome["target"]).strip().casefold()
            launches[target] = outcome["state"] == "done" and execution.success
    if not launches:
        return True
    text = VerificationEngine._normalize(reply).casefold()
    if _COMPLETION.search(text) and not all(launches.values()):
        return False
    claims = re.compile(
        rf"\b(?:opened|launched|started)\b|{_FIRST_PERSON}(?:did\s+)?(?:open|launch|start)\b"
        r"|\b(?:is|are|was|were)\s+(?:now\s+)?(?:open|running)\b")
    negative = re.compile(
        r"(?:\b(?:not|never|cannot)|n['’]t)\s+"
        r"(?:(?!but\b|and\b)\w+\s+){0,3}$")
    for clause in re.split(r"[.!?;\n]|\bbut\b", text):
        for claim in claims.finditer(clause):
            if negative.search(clause[:claim.start()]):
                continue
            mentioned = []
            for target, completed in launches.items():
                if not target:
                    continue
                for match in re.finditer(r"(?<!\w)" + re.escape(target) + r"(?!\w)", clause):
                    if not negative.search(clause[:match.start()]):
                        mentioned.append(completed)
            if mentioned:
                if not all(mentioned):
                    return False
            elif not (all(launches.values()) and re.search(
                    r"\b(?:it|them|apps?|applications?|programs?)\b", clause)):
                return False
    return True


def reply_is_supported(engine: VerificationEngine, reply: str,
                       stop_event: Event | None = None) -> bool:
    """True when the reply may be sent; faults fail closed, cancellation propagates."""
    def check():
        _check_cancelled(stop_event)
        engine.check_cancelled()

    try:
        check()
        if not isinstance(reply, str):
            return False
        # The engine runs first: a fault in this adapter's pre-check must not
        # preempt the engine's own cancellation, which fails open otherwise.
        engine.filter_reply(reply)
        check()
        if not _launch_claims_supported(engine, reply):
            return False
        claimed = engine.claimed_actions(reply)
        evidenced = set()
        non_python_evidenced = set()
        python_receipts = []
        sources = []
        for execution in engine.executions:
            check()
            if execution.success and execution.has_output:
                evidenced.update(execution.verified_actions)
                if execution.tool_name.split(":", 1)[0] == "execute_python":
                    python_receipts.extend(_verified_python_receipts(
                        _source_text(execution)))
                    non_python_evidenced.update(
                        execution.verified_actions - _PYTHON_FILE_ACTIONS)
                else:
                    non_python_evidenced.update(execution.verified_actions)
                if READ_ACTION in execution.verified_actions:
                    sources.append(_source_text(execution))
        enforced = claimed & ENFORCED_ACTIONS
        python_supported = _python_actions_for_reply(
            reply, claimed & _PYTHON_FILE_ACTIONS, python_receipts)
        check()
        # A verb that the observed source itself reports, in a sentence that
        # never says the agent did it, is quotation — not a claim to prove.
        unmet = enforced - non_python_evidenced - python_supported \
            - _reported_actions(reply, enforced, sources)
        check()
        if _COMPLETION.search(VerificationEngine._normalize(reply)):
            return bool(evidenced) and not unmet
        return not unmet
    except InterruptedError:
        raise
    except Exception:
        # Cancellation wins even when a callback reports a different failure.
        try:
            check()
        except InterruptedError:
            raise
        except Exception:
            pass
        traceback.print_exc()
        return False
