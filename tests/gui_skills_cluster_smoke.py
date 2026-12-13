"""Manual smoke for the `skills` cluster (roadmap Phase 1 step 8b gate).

Run directly: python tests/gui_skills_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.

Drives all ten acts through the real dispatcher, the real group gates, the real
step-line renderer, the real verification adapter and the real handlers. Seven of
the ten reach a real boundary here -- both clipboard acts against the *real*
Windows clipboard (saved and restored by this file), `watch`/`unwatch` against a
*real* observer on a temp directory with a *real* file created in it, `manage`
against a *real* create/read/delete round trip in the skills store, `autocorrect`
against a *real* add/remove on the live whitelist, and `watch_condition` live but
armed on an unreachable target (`ram|100`), because `system_watcher` has no stop
call: a watch that could fire would toast the desktop during the run, and a daemon
thread that polls every 30 s dies with this process. Three acts leave the machine
for good -- `publish` posts to Typefully and both maps acts send through the
Telegram user session -- so those are structural: their network boundary is
replaced by a recorder that proves the
dispatcher -> alias -> adapter -> transport argument path without sending anything.

Nothing here reaches a provider. The two paid answer-boundaries are stubbed with
recorders -- including `_autonomous_native_reply`, which a refused claim still
reaches when the turn loop decides to answer on its own -- and the native
transport raises on contact, so a leg that accidentally dials the model fails
loudly instead of spending money. The Telegram and Typefully boundaries are recorders too, so "no message left this
machine" is a counted fact, not an assumption. Since Phase 10 the desktop approval
relay is a recorder as well: this file runs a real Qt window, so an ungated
outbound act would open a modal dialog and stop the run on a human, and the
counted asks are what prove the gate ran in order.

The four couplings this collapse could have broken quietly are pinned as live
effects: the handler is resolved *by name at call time*, so a patched
`agent.watch_folder` must still answer `skills[watch]` -- that is what keeps every
retired spelling working and what a table of captured references would have lost;
the three grammars (pad-to-three, exactly-three, branch-on-leading-token) moved
into named adapters, so each is tested on its own edge rather than as one shape;
seven `DOMAIN_ACTION_EVIDENCE` rows are carried *by identity* from the flat table,
so the collapse can neither widen a claim nor lose one; and the cluster has no
group seat at all, which is a *narrowing risk in reverse* -- `load_skill` kept its
whole-tool seat while none of the ten ever had one, so naming `skills` in
`SAFE_GROUP_TOOLS` would have handed a group turn clipboard reads, folder watchers,
the autocorrect dictionary, skill deletion and a public post.

One finding is reported rather than gated: the group refusal quotes an act only for
a cluster that has a `GROUP_SAFE_ACTIONS` row, so `skills` is refused by its bare
name and the prompt's block list has to match that idiom. Its companion -- the
`autocorrect` evidence callable splitting on a pipe while the grammar is
`add <word>` / `remove <word>` with a space -- was a note when this smoke was
written and is gate 9c now, because §14 item 77 was ruled to fix the callable
rather than carry the defect (2026-12-07). The inherited-note channel that leg
reported through is removed with it: no other leg in this smoke used it, so the
list and its two report lines would have been a path nothing writes to.
"""
import os
import sys
import tempfile
import threading
import time
import unittest  # noqa: F401  (kept for parity with the other smokes' imports)
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import autocorrect_msg  # noqa: E402
import prompt_router  # noqa: E402
import telegram_user  # noqa: E402
import typefully_tool  # noqa: E402
import verification_adapter as va  # noqa: E402
import watcher  # noqa: E402
from tool_registry import ALIASES, batch_execution_mode  # noqa: E402

app = QApplication([])
w = g.AgentWindow()
w.show()

CLUSTER = "skills"
RETIRED = ("skill_manage", "clipboard_read", "clipboard_write", "watch_folder",
           "stop_watching", "watch_system_condition", "post_to_social",
           "send_maps_url", "send_maps_list", "whitelist")
ACTS = ("manage", "clipboard_read", "clipboard_write", "watch", "unwatch",
        "watch_condition", "publish", "maps_link", "maps_links", "autocorrect")
OLD_FOR = {
    "manage": "skill_manage", "clipboard_read": "clipboard_read",
    "clipboard_write": "clipboard_write", "watch": "watch_folder",
    "unwatch": "stop_watching", "watch_condition": "watch_system_condition",
    "publish": "post_to_social", "maps_link": "send_maps_url",
    "maps_links": "send_maps_list", "autocorrect": "whitelist",
}
# The act -> the module attribute its adapter resolves by name at call time.
# `publish` is absent: it imports `typefully_tool` inside the function body.
HANDLERS = {
    "manage": "skill_manage", "clipboard_read": "clipboard_read",
    "clipboard_write": "clipboard_write", "watch": "watch_folder",
    "unwatch": "stop_watching", "watch_condition": "watch_system_condition",
    "maps_link": "send_telegram_message", "maps_links": "send_telegram_message",
    "autocorrect": "whitelist",
}

results = []
skips = []
provider_hits = []
transport_hits = []
library_calls = []
sent_telegram = []
sent_typefully = []
approvals = []
approval_answer = {"value": False}
watch_events = []
code = 1


def pump(times=10, pause=0.01):
    for _ in range(times):
        app.processEvents()
        time.sleep(pause)


pump(30)
assert w.isVisible(), "window never showed"


def check(label, got, want):
    ok = got == want
    results.append((label, ok, got))
    print("%-52s %s  got=%r" % (label, "PASS" if ok else "FAIL", got))


def check_true(label, got):
    check(label, bool(got), True)


def live(label, predicate, detail):
    """A boundary leg: PASS/FAIL only when the call actually went out."""
    if detail is None:
        skips.append(label)
        print("%-52s LIVE-SKIPPED  (boundary unavailable)" % label)
        return
    ok = predicate(detail)
    results.append((label, ok, detail[:120]))
    print("%-52s %s  got=%r" % (label, "PASS" if ok else "FAIL", detail[:120]))


def call(action, text=None):
    payload = {"tool": CLUSTER, "action": action}
    if text is not None:
        payload["input"] = text
    return payload


def retired(name, text=None):
    return {"tool": name, "input": text if text is not None else ""}


# ---------------- recorders at the library boundary -------------------------
def _rec_skill_manage(action, name="", content=""):
    library_calls.append(("skill_manage", action, name, content))
    return f"STUB MANAGE {action}|{name}|{content}"


def _rec_watch_folder(folder):
    library_calls.append(("watch_folder", folder))
    return f"STUB WATCH {folder}"


def _rec_stop_watching():
    library_calls.append(("stop_watching",))
    return "STUB STOP"


def _rec_watch_condition(condition, target, message):
    library_calls.append(("watch_condition", condition, target, message))
    return f"STUB CONDITION {condition}|{target}|{message}"


def _rec_clipboard_write(text):
    library_calls.append(("clipboard_write", text))
    return f"STUB COPIED {text}"


def _rec_clipboard_read():
    library_calls.append(("clipboard_read",))
    return "STUB CLIP"


def _rec_whitelist(text):
    library_calls.append(("whitelist", text))
    return f"STUB AUTOCORRECT {text}"


def _rec_send_telegram(msg):
    sent_telegram.append(msg)
    return "STUB SENT"


def _rec_typefully_post(content, schedule=None):
    sent_typefully.append(("post", content, schedule))
    return "STUB POST"


def _rec_typefully_queue():
    sent_typefully.append(("queue",))
    return "STUB QUEUE"


def _rec_approval(objective, actions, kind="action", timeout=120):
    """The desktop relay, answered from a switch instead of a window.

    This smoke runs a real Qt window, so an ungated outbound act would open a modal
    dialog and stop the run on a human. The recorder answers from
    `approval_answer` and records what it was shown, so a leg can prove the ask
    happened before the boundary -- and that no ask means no send.
    """
    approvals.append((kind, objective, tuple(actions)))
    return approval_answer["value"]


def _rec_watch_event(msg):
    watch_events.append(msg)


real = {
    "skill_manage": agent.skill_manage,
    "watch_folder": agent.watch_folder,
    "stop_watching": agent.stop_watching,
    "watch_system_condition": agent.watch_system_condition,
    "clipboard_read": agent.clipboard_read,
    "clipboard_write": agent.clipboard_write,
    "whitelist": agent.whitelist,
    "send_telegram_message": agent.send_telegram_message,
    "tg_tool": telegram_user.send_telegram_tool,
    "tf_post": typefully_tool.post_to_social,
    "tf_queue": typefully_tool.list_queue,
    "approval": agent.kali_bus.request_action_approval,
    "watch_cb": agent._global_watcher_handler,
    "llm": agent.ask_llm_direct,
    "native": agent._autonomous_native_reply,
    "transport": agent._call_deepseek_native,
    "group": agent.GROUP_MODE,
}


def _stub_llm(prompt):
    provider_hits.append(("ask_llm_direct", prompt))
    return "stubbed"


def _stub_native(messages):
    provider_hits.append(("autonomous", len(messages)))
    return "DONE"


def _no_transport(*a, **k):
    transport_hits.append(a)
    raise AssertionError("a skills smoke leg reached the provider transport")


def _no_tg_tool(text):
    sent_telegram.append(("send_telegram_tool", text))
    return "STUB SENT"


def install_recorders():
    agent.skill_manage = _rec_skill_manage
    agent.watch_folder = _rec_watch_folder
    agent.stop_watching = _rec_stop_watching
    agent.watch_system_condition = _rec_watch_condition
    agent.clipboard_write = _rec_clipboard_write
    agent.clipboard_read = _rec_clipboard_read
    agent.whitelist = _rec_whitelist
    agent.send_telegram_message = _rec_send_telegram
    telegram_user.send_telegram_tool = _no_tg_tool
    typefully_tool.post_to_social = _rec_typefully_post
    typefully_tool.list_queue = _rec_typefully_queue
    agent.kali_bus.request_action_approval = _rec_approval


install_recorders()
agent.ask_llm_direct = _stub_llm
agent._autonomous_native_reply = _stub_native
agent._call_deepseek_native = _no_transport
agent.register_watcher_callback(_rec_watch_event)


def drive(request, action, timeout=120):
    """One real turn whose planner is scripted to the given action."""
    seen = {"n": 0}
    final = {"tool": "done", "input": "smoke finished"}

    def scripted(user_request, context, max_retries=2):
        seen["n"] += 1
        return (action, None) if seen["n"] == 1 else (final, None)

    assert not prompt_router.requires_react_loop(request), (
        f"{request!r} routes to the autonomous loop, not this turn")
    real_planner = agent.get_valid_action
    agent.get_valid_action = scripted
    try:
        w._start_agent_turn(request, persist_history=False)
        deadline = time.time() + timeout
        while w._processing and time.time() < deadline:
            pump(5)
    finally:
        agent.get_valid_action = real_planner
    assert not w._processing, f"turn did not finish: {request}"
    assert seen["n"] >= 1, "the loop never asked for an action"
    steps = list(w._live_steps)
    print(f"\n--- {request}")
    for line in steps:
        print("   ", line[:170])
    return steps


def heads(steps):
    return [line.split(" -> ")[0][len("Action: "):]
            for line in steps if line.startswith("Action: ")]


try:
    # 1. The spec itself: ten acts, one name, the slowest member's budget.
    spec = agent.TOOL_REGISTRY.get(CLUSTER)
    check("cluster_has_one_spec", bool(spec), True)
    check("spec_enum_is_ten_acts", sorted(spec.input_schema["properties"]
                                         ["action"]["enum"]), sorted(ACTS))
    check("spec_declares_every_act_effect",
          sorted(spec.action_effects), sorted(ACTS))
    check("worst_act_classes_the_cluster", spec.effect_class, "system_control")
    check("cluster_timeout_is_the_maps_budget", spec.timeout, 45)
    check("cluster_is_object_input", CLUSTER in agent.OBJECT_INPUT_TOOLS, True)
    check("cluster_is_advertised_once",
          [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")].count(CLUSTER), 1)
    check("ten_members_are_aliased_to_the_cluster",
          sorted((n, ALIASES[n]) for n in RETIRED if ALIASES.get(n, ("",))[0] != CLUSTER),
          [])
    check("each_alias_names_its_own_act",
          sorted((a, ALIASES[o][1]) for a, o in OLD_FOR.items() if ALIASES[o][1] != a),
          [])
    check("load_skill_is_not_aliased", "load_skill" in ALIASES, False)

    # 2. The live clipboard round trip. The act is real: this writes to the actual
    #    Windows clipboard and restores whatever was there, because a recorder
    #    cannot show `pyperclip` is wired to the right handler.
    prior = None
    pyclip = getattr(agent, "pyperclip", None)
    if pyclip is None or not agent.PYPERCLIP_AVAILABLE:
        skips.append("clipboard_round_trip")
        skips.append("retired_clipboard_spelling_reads_the_same")
        skips.append("clipboard_restored")
        print("clipboard legs                                           LIVE-SKIPPED  (no pyperclip)")
    else:
        try:
            prior = pyclip.paste()
        except Exception as exc:
            print(f"clipboard unreadable before the run: {type(exc).__name__}: {exc}")
        # The recorders are lifted for this leg only: the cluster resolves its
        # handler by name at call time, so a patched `agent.clipboard_write` would
        # make this a recorder test wearing a live label.
        agent.clipboard_read = real["clipboard_read"]
        agent.clipboard_write = real["clipboard_write"]
        MARK = "KESTREL-SMOKE-STEP8B-42"
        wrote = agent.execute_tool(call("clipboard_write", MARK))
        read_back = agent.execute_tool(call("clipboard_read"))
        check("clipboard_write_names_the_text", MARK in wrote, True)
        check("clipboard_read_returns_what_was_written", MARK in read_back, True)
        check("retired_clipboard_spelling_reads_the_same",
              MARK in agent.execute_tool(retired("clipboard_read")), True)
        if prior is not None:
            pyclip.copy(prior)
            check("clipboard_restored", pyclip.paste() == prior, True)
        else:
            skips.append("clipboard_restored")
            print("clipboard_restored                                     LIVE-SKIPPED")
        install_recorders()

    # 3. Every act forwards its argument to the function the retired arm called,
    #    and the three silent acts are called with nothing.
    forwarded = {}
    for act in ACTS:
        library_calls.clear()
        sent_typefully.clear()
        sent_telegram.clear()
        agent.execute_tool(call(act, "PROBE"))
        forwarded[act] = (list(library_calls), list(sent_typefully),
                          list(sent_telegram))
    check("manage_forwards_a_bare_argument_as_one_field",
          forwarded["manage"][0], [("skill_manage", "PROBE", "", "")])
    check("watch_reaches_watch_folder", forwarded["watch"][0],
          [("watch_folder", "PROBE")])
    check("unwatch_takes_no_argument", forwarded["unwatch"][0],
          [("stop_watching",)])
    check("clipboard_write_reaches_its_handler", forwarded["clipboard_write"][0],
          [("clipboard_write", "PROBE")])
    check("clipboard_read_takes_no_argument", forwarded["clipboard_read"][0],
          [("clipboard_read",)])
    check("autocorrect_reaches_whitelist", forwarded["autocorrect"][0],
          [("whitelist", "PROBE")])
    check("watch_condition_refuses_one_field",
          agent.execute_tool(call("watch_condition", "battery")).startswith(
              "ERROR: skills[watch_condition] needs"), True)
    check("refused_condition_ran_no_handler",
          forwarded["watch_condition"][0], [])
    check("maps_link_sends_exactly_one_message",
          len(forwarded["maps_link"][2]), 1)
    check_true("maps_link_message_is_a_search_url",
               forwarded["maps_link"][2][0].startswith("*Map: PROBE*"))
    check_true("maps_link_does_not_touch_the_user_session_transport",
               all(not isinstance(m, tuple) for m in forwarded["maps_link"][2]))
    # "PROBE" is not a list, so the plural act refuses it and nothing is sent: the
    # two acts reach two different transports, which is why one malformed argument
    # cannot be mistaken for the other's success.
    check("maps_links_sends_nothing_for_a_non_list_argument",
          forwarded["maps_links"][2], [])
    check("maps_links_refuses_without_a_pipe",
          forwarded["maps_links"][0], [])

    # 4. The three grammars, on their own edges.
    library_calls.clear()
    agent.execute_tool(call("manage", "create|alpha|body text|extra"))
    check("manage_splits_at_most_twice",
          library_calls[-1], ("skill_manage", "create", "alpha", "body text|extra"))
    library_calls.clear()
    agent.execute_tool(call("watch_condition", "battery|20|Low battery"))
    check("watch_condition_needs_all_three",
          library_calls[-1], ("watch_condition", "battery", "20", "Low battery"))
    sent_typefully.clear()
    approvals.clear()
    check("publish_lists_the_queue",
          agent.execute_tool(call("publish", "queue")), "STUB QUEUE")
    check("queue_branch_reaches_list_queue", sent_typefully[-1], ("queue",))
    check("queue_read_never_asks", approvals, [])
    sent_typefully.clear()
    preview = agent.execute_tool(call("publish", "post|hello|2026-01-01T10:00"))
    check("publish_previews_the_split_fields",
          ("hello" in preview, "2026-01-01T10:00" in preview), (True, True))
    check("publish_preview_reaches_no_library", sent_typefully, [])
    check("publish_preview_asks_nothing", approvals, [])
    check("publish_refuses_blank_content",
          agent.execute_tool(call("publish", "post|")),
          "ERROR: skills[publish] needs content.")

    # 4b. Phase 10: the gate on the one act in this file that leaves the machine. The
    #     desktop relay is a recorder here (see `_rec_approval`), because a live dialog
    #     would stop the run on a human. Each leg proves the order the §7.3 contract is
    #     made of: an ask before any draft, a refusal that spends neither, a cap that
    #     blocks the dialog instead of opening one it will not honour.
    sent_typefully.clear()
    approvals.clear()
    check("publish_refuses_a_model_written_confirm",
          agent.execute_tool(call("publish", "confirm|hello")).startswith("ERROR:"),
          True)
    check("a_written_confirm_never_reaches_the_dialog", approvals, [])
    approval_answer["value"] = False
    approvals.clear()
    check("publish_denial_posts_nothing",
          agent.execute_tool(call("publish", "execute|hello|now")),
          "Publish was not approved; nothing was posted.")
    check("publish_denial_asked_once", [k for k, _, _ in approvals], ["typefully"])
    check("publish_denial_reached_no_library", sent_typefully, [])
    approval_answer["value"] = True
    approvals.clear()
    check("publish_approval_posts_once",
          agent.execute_tool(call("publish", "execute|hello|now")), "STUB POST")
    check("publish_approval_carries_the_text", sent_typefully[-1],
          ("post", "hello", "now"))
    check("publish_cap_leaves_room_for_two_more",
          [agent.execute_tool(call("publish", "execute|hello|now")) == "STUB POST"
           for _ in range(2)], [True, True])
    check("publish_cap_blocks_the_fourth",
          agent.execute_tool(call("publish", "execute|hello|now")).startswith("ERROR:"),
          True)
    check("publish_cap_opened_no_fourth_dialog",
          [k for k, _, _ in approvals].count("typefully"),
          agent.TYPEFULLY_PUBLISH_LIMIT)
    agent.reset_typefully_publishes()
    check("publish_cap_resets_at_the_turn_boundary",
          agent.execute_tool(call("publish", "execute|hello|now")), "STUB POST")
    approval_answer["value"] = False
    agent.reset_typefully_publishes()
    sent_telegram.clear()
    agent.execute_tool(call("maps_link", "dir:Shah Alam|Putrajaya"))
    check("maps_link_directions_branch",
          "maps/dir/?api=1" in sent_telegram[-1] and "origin=Shah%20Alam" in
          sent_telegram[-1], True)
    sent_telegram.clear()
    agent.execute_tool(call("maps_links", "Ali|KLCC|Central Market"))
    check("maps_links_uses_the_user_session_transport",
          sent_telegram[-1][0], "send_telegram_tool")
    check("maps_links_sends_one_message", len(sent_telegram), 1)
    check("maps_links_sends_both_links_in_it",
          sent_telegram[-1][1].count("maps/search/?api=1"), 2)
    check("maps_links_refuses_without_a_pipe",
          agent.execute_tool(call("maps_links", "KLCC")).startswith("ERROR:"), True)

    # 5. Each retired spelling resolves to the same handler and the same answer.
    per_name = {}
    for old in RETIRED:
        library_calls.clear()
        sent_telegram.clear()
        sent_typefully.clear()
        text = agent.execute_tool(retired(old, "PROBE"))
        per_name[old] = (text, list(library_calls), list(sent_telegram),
                         list(sent_typefully))
    drift = []
    for act in ACTS:
        old = OLD_FOR[act]
        library_calls.clear()
        sent_telegram.clear()
        sent_typefully.clear()
        new = agent.execute_tool(call(act, "PROBE"))
        same = (new == per_name[old][0]
                and list(library_calls) == per_name[old][1]
                and list(sent_telegram) == per_name[old][2]
                and list(sent_typefully) == per_name[old][3])
        if not same:
            drift.append(act)
    check("no_drift_between_cluster_and_retired_spelling", drift, [])

    # 6. The handler is resolved by name at call time, which is what makes the
    #    retired spellings and any future patch reach the live function.
    agent.watch_folder = lambda folder: f"LATE BIND {folder}"
    check("late_patched_handler_answers_the_act",
          agent.execute_tool(call("watch", "X")), "LATE BIND X")
    install_recorders()
    check("recorder_restored_after_the_bind_probe",
          agent.execute_tool(call("watch", "X")), "STUB WATCH X")

    # 7. An unknown act is refused before any handler runs. Through the dispatcher
    #    the schema answers first (the enum sees the act), and the handler's own
    #    sentence is proven by calling it directly.
    library_calls.clear()
    bad = agent.execute_tool(call("screenshot", "today"))
    check("unknown_act_is_refused_by_the_schema",
          bad.startswith("ERROR: Invalid input for skills."), True)
    check("schema_refusal_lists_every_act",
          sorted(a for a in ACTS if a in bad), sorted(ACTS))
    check("refusal_ran_no_handler", library_calls, [])
    direct = agent.skills_tool({"action": "screenshot", "input": "today"})
    check("the_handler_refuses_an_unknown_act_too",
          direct.startswith("ERROR: unknown skills action"), True)
    check("handler_refusal_lists_every_act",
          sorted(a for a in ACTS if a in direct), sorted(ACTS))
    bare = agent.execute_tool({"tool": CLUSTER, "input": "watch"})
    check("bare_cluster_without_action_is_refused",
          bare.startswith("ERROR: Invalid input for skills."), True)
    check("a_dict_argument_cannot_reach_a_handler",
          agent.execute_tool(call("clipboard_write", {"x": 1})).startswith(
              "ERROR: Invalid input for skills."), True)

    # 8. Group gate. None of the ten ever held a seat, and the cluster gets none,
    #    so a group turn is no more able to read a clipboard than to post publicly.
    agent.GROUP_MODE = True
    refusals = {}
    for act in ACTS:
        library_calls.clear()
        text = agent.execute_tool(call(act, "PROBE"))
        refusals[act] = (text.startswith("ERROR: Tool 'skills' is disabled"),
                         list(library_calls))
    check("group_refuses_every_act",
          sorted(a for a in ACTS if refusals[a][0]), sorted(ACTS))
    check("group_refusal_ran_no_handler",
          [list(library_calls) for a in ACTS if refusals[a][1]], [])
    retired_group = agent.execute_tool(retired("watch_folder", "PROBE"))
    check("group_refuses_a_retired_spelling_too",
          retired_group.startswith("ERROR: Tool 'skills' is disabled"), True)
    check("refusal_quotes_the_bare_cluster_not_an_act",
          "'skills[watch]'" in retired_group, False)
    check("cluster_is_out_of_the_group_allowlist", CLUSTER in agent.SAFE_GROUP_TOOLS,
          False)
    check("cluster_has_no_safe_action_row", CLUSTER in agent.GROUP_SAFE_ACTIONS, False)
    check("carved_out_name_keeps_its_whole_tool_seat",
          agent._group_call_allowed("load_skill", "core_tools"), True)
    block = agent._build_plan_prompt("hello", "")
    block = block[block.index("BLOCKED in groups"):]
    check("prompt_block_names_the_cluster_whole",
          ", skills (any action, including the clipboard)" in block, True)
    check("prompt_block_teaches_no_retired_spelling",
          [n for n in RETIRED if n in block], [])
    agent.GROUP_MODE = False

    # 9. The verifier. Seven rows are carried by identity; three acts need none.
    check("seven_domain_rows_exist",
          sorted(a for a in ACTS if (CLUSTER, a) in va.DOMAIN_ACTION_EVIDENCE),
          sorted(["manage", "watch", "unwatch", "publish", "maps_link",
                  "maps_links", "autocorrect"]))
    carried = [a for a in ACTS
               if (CLUSTER, a) in va.DOMAIN_ACTION_EVIDENCE
               and va.DOMAIN_ACTION_EVIDENCE[(CLUSTER, a)] is
               va.TOOL_EVIDENCE[OLD_FOR[a]]]
    check("rows_are_carried_by_identity", sorted(carried),
          sorted(["manage", "watch", "unwatch", "publish", "maps_link",
                  "maps_links", "autocorrect"]))
    check("no_fresh_verb_table_was_invented",
          [a for a in ACTS if (CLUSTER, a) in va.DOMAIN_ACTION_EVIDENCE
           and id(va.DOMAIN_ACTION_EVIDENCE[(CLUSTER, a)]) not in
           {id(v) for v in va.TOOL_EVIDENCE.values()}], [])
    check("three_acts_have_no_row_and_gain_no_verb",
          [a for a in ("clipboard_read", "clipboard_write", "watch_condition")
           if (CLUSTER, a) in va.DOMAIN_ACTION_EVIDENCE], [])
    check("clipboard_read_is_read_only_to_the_verifier",
          va.tool_is_read_only(CLUSTER, call("clipboard_read")), True)
    check("clipboard_write_is_not_read_only",
          va.tool_is_read_only(CLUSTER, call("clipboard_write", "x")), False)
    check("network_acts_are_not_read_only",
          [va.tool_is_read_only(CLUSTER, call(a, "x")) for a in
           ("maps_link", "maps_links", "publish")], [False, False, False])
    check("clipboard_read_dropped_the_legacy_row",
          "clipboard_read" in va.LEGACY_READ_ONLY_TOOLS, False)
    drift = []
    for act in ACTS:
        sample = {"manage": "create|alpha|body", "clipboard_write": "text",
                  "watch": "C:/Temp/step8b", "watch_condition": "battery|20|Low",
                  "publish": "execute|hello", "maps_link": "KLCC",
                  "maps_links": "Ali|KLCC", "autocorrect": "add smokezword",
                  "clipboard_read": "", "unwatch": ""}[act]
        cluster_side = sorted(va._actions_for(CLUSTER, call(act, sample)))
        retired_side = sorted(va._actions_for(OLD_FOR[act], {"input": sample}))
        if cluster_side != retired_side:
            drift.append((act, cluster_side, retired_side))
    check("no_verifier_drift_between_spellings", drift, [])

    # 9b. The one real regression this collapse caused, proven live. Once a flat
    #     name carries an alias row, `goal_verification` stops unwrapping `input`,
    #     so the verb matchers receive the envelope unless the adapter unwraps it.
    envelope = []
    for old in va.TOOL_EVIDENCE:
        if old not in RETIRED:
            continue
        text = "execute|hello|now" if old == "post_to_social" else "create|alpha|body"
        if sorted(va._actions_for(old, {"input": text})) != sorted(
                va._actions_for(old, text)):
            envelope.append(old)
    check("flat_names_still_evidence_inside_an_envelope", envelope, [])

    # 9c. §14 item 77, ruled 2026-12-07: this matcher split on a pipe while the
    #     handler's grammar is `add <word>` / `remove <word>` with a space, so
    #     neither direction of a real call evidenced anything. The callable now
    #     speaks the real grammar, so this is a gate rather than a note.
    add = sorted(va._actions_for(CLUSTER, call("autocorrect", "add smokezword")))
    rem = sorted(va._actions_for(CLUSTER, call("autocorrect", "remove smokezword")))
    check("autocorrect_removal_is_distinguishable", (add, rem), ([], ["delete"]))

    # 10. Batch mode: the only read act batches in parallel, and a retired spelling
    #     is classified by its resolved act rather than as an unknown tool.
    modes = {}
    for label, items in (
            ("two_clipboard_reads", [call("clipboard_read"), call("clipboard_read")]),
            ("read_and_write", [call("clipboard_read"),
                                call("clipboard_write", "x")]),
            ("read_and_publish", [call("clipboard_read"), call("publish", "post|hi")]),
            ("retired_read_pair", [retired("clipboard_read"),
                                   retired("clipboard_read")]),
            ("retired_write_pair", [retired("clipboard_write", "x"),
                                    retired("whitelist", "add a")])):
        mode, rejection = batch_execution_mode(items, agent.TOOL_REGISTRY)
        modes[label] = (mode, rejection)
    check("read_pairs_run_parallel",
          [modes[k][0] for k in ("two_clipboard_reads", "retired_read_pair")],
          ["parallel", "parallel"])
    check("any_mutation_makes_a_pair_sequential",
          [modes[k][0] for k in ("read_and_write", "read_and_publish",
                                 "retired_write_pair")],
          ["sequential", "sequential", "sequential"])
    check("no_skills_pair_is_rejected", [v[1] for v in modes.values()],
          [None] * len(modes))

    # 11. The catalog: cluster advertised, ten members not, `load_skill` still yes.
    advertised = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
    check("cluster_is_advertised", CLUSTER in advertised, True)
    check("retired_names_are_not_advertised",
          [n for n in RETIRED if n in advertised], [])
    check("load_skill_is_still_advertised", "load_skill" in advertised, True)
    import prompt_catalog as pc
    built = {t.name: t for t in pc.build_tools(frozenset(agent.VALID_TOOLS))}
    check("cluster_is_in_the_built_catalog", CLUSTER in built, True)
    check("cluster_rule_groups", list(built[CLUSTER].rule_groups), ["os", "python"])
    tokens = set(built[CLUSTER].keywords)
    check("the_cluster_carries_its_act_tokens",
          sorted(t for t in ("skills", "clipboard", "watch", "publish", "maps",
                             "autocorrect", "condition", "folder")
                 if t not in tokens), [])
    check("no_member_survives_as_a_description_row",
          [n for n in RETIRED if n in pc.DESCRIPTIONS], [])
    check("members_left_the_os_and_file_groups",
          [n for n in ("watch_folder", "stop_watching", "clipboard_read",
                       "clipboard_write") if n in pc.OS_TOOLS or n in pc.FILE_TOOLS],
          [])
    check("skills_group_holds_only_the_cluster", set(pc.SKILLS_TOOLS), {CLUSTER})
    check_true("explicit_mention_still_routes",
               CLUSTER in prompt_router.explicitly_requested_tool_names(
                   "use skills to read my clipboard", agent.VALID_TOOLS))
    retired_mention = prompt_router.explicitly_requested_tool_names(
        "use watch_folder to track downloads", agent.VALID_TOOLS)
    check("a_retired_mention_names_the_retired_tool",
          "watch_folder" in retired_mention, True)
    check("a_retired_mention_does_not_name_the_cluster",
          CLUSTER in retired_mention, False)

    # 12. Real folder watch: an observer on a temp directory, a file created in it,
    #     and the callback this smoke registered. Restored and stopped at the end.
    #     `watcher.is_watching()` answers `(active, path)`, not a bare bool.
    agent.register_watcher_callback(_rec_watch_event)
    agent.watch_folder = real["watch_folder"]
    agent.stop_watching = real["stop_watching"]
    with tempfile.TemporaryDirectory(prefix="agentbot-step8b-") as tmp:
        out = agent.execute_tool(call("watch", tmp))
        check_true("watch_reports_a_started_watch", not out.startswith("ERROR:"))
        check("watch_is_registered", watcher.is_watching(), (True, tmp))
        watch_events.clear()
        (Path(tmp) / "drop-me.txt").write_text("step8b", encoding="utf-8")
        deadline = time.time() + 20
        while not watch_events and time.time() < deadline:
            pump(20)
        live("watch_sees_a_real_file",
             lambda m: "drop-me" in str(m), watch_events[0] if watch_events else None)
        stop = agent.execute_tool(call("unwatch"))
        check_true("unwatch_reports_a_stop", not stop.startswith("ERROR:"))
        check("watch_is_stopped", watcher.is_watching(), (False, None))
        again = agent.execute_tool(retired("watch_folder", tmp))
        check_true("retired_watch_folder_starts_the_same_watch",
                   not again.startswith("ERROR:"))
        check("retired_watch_is_registered", watcher.is_watching()[0], True)
        agent.execute_tool(retired("stop_watching"))
        check("retired_stop_leaves_nothing_watched", watcher.is_watching(),
              (False, None))
        check("watch_slot_is_free_after_stop",
              agent.execute_tool(call("watch", tmp)).startswith("Now watching:"), True)
        agent.execute_tool(call("unwatch"))
    install_recorders()

    # 13. Real skill store round trip, on a slug this file owns and removes. The
    #     user's own skills are never listed, read, or printed by this smoke.
    slug = "zz_step8b_smoke_probe"
    body = "---\nname: step8b smoke\ndescription: throwaway\n---\nMARKER-42\n"
    agent.skill_manage = real["skill_manage"]
    made = agent.execute_tool(call("manage", f"create|{slug}|{body}"))
    check_true("manage_create_succeeds", not made.startswith("ERROR:"))
    check("probe_skill_dir_exists", (agent.SKILLS_DIR / slug).is_dir(), True)
    read = agent.execute_tool(call("manage", f"read|{slug}"))
    check("manage_read_returns_the_created_body", "MARKER-42" in read, True)
    check("read_through_the_retired_spelling_matches",
          agent.execute_tool(retired("skill_manage", f"read|{slug}")), read)
    gone = agent.execute_tool(call("manage", f"delete|{slug}"))
    check_true("manage_delete_succeeds", not gone.startswith("ERROR:"))
    check("probe_skill_dir_is_gone", (agent.SKILLS_DIR / slug).exists(), False)
    install_recorders()

    # 14. Real autocorrect dictionary, restored to its own prior count. Only the
    #     count is reported: the list output is never captured or printed.
    word = "step8bsmokezword"
    agent.whitelist = real["whitelist"]
    before = autocorrect_msg.reload_whitelist()
    agent.execute_tool(call("autocorrect", f"add {word}"))
    autocorrect_msg.reload_whitelist()
    during = len(autocorrect_msg._USER_WHITELIST)
    has_word = word in autocorrect_msg._USER_WHITELIST
    agent.execute_tool(call("autocorrect", f"remove {word}"))
    autocorrect_msg.reload_whitelist()
    after = len(autocorrect_msg._USER_WHITELIST)
    check("autocorrect_add_reaches_the_dictionary", during, before + 1)
    check("the_added_word_is_the_one_asked_for", has_word, True)
    check("autocorrect_remove_restores_the_dictionary", after, before)
    check("autocorrect_still_lists_after_the_round_trip",
          len(autocorrect_msg._USER_WHITELIST), before)
    listed = agent.execute_tool(call("autocorrect", "list"))
    check_true("autocorrect_list_answers_without_error",
               not listed.startswith("ERROR:"))
    install_recorders()

    # 15. Threshold act, armed on a target that cannot be reached, because the
    #     watcher has no stop call. A toast during a smoke run would be a real
    #     desktop side effect for no evidence gain.
    agent.watch_system_condition = real["watch_system_condition"]
    cond = agent.execute_tool(call("watch_condition", "ram|100|SMOKE NEVER FIRES"))
    if cond.startswith("ERROR: winotify"):
        skips.append("watch_condition_arms_a_watcher")
        print("watch_condition_arms_a_watcher                         "
              "LIVE-SKIPPED  (no notifier)")
    else:
        live("watch_condition_arms_a_watcher",
             lambda t: "Watching ram for 100%" in t, cond)
        check_true("watch_condition_thread_is_a_daemon",
                   any(t.name == "watch-ram" and t.daemon for t in threading.enumerate()))
        check_true("watch_condition_speaks_in_human_units",
                   "30 seconds" in cond and "%" in cond)
    install_recorders()

    # 16. Live network legs, recorders removed. An unreachable network is a skip
    #     with its own count, never a pass.
    agent.send_telegram_message = real["send_telegram_message"]
    telegram_user.send_telegram_tool = real["tg_tool"]
    typefully_tool.post_to_social = real["tf_post"]
    typefully_tool.list_queue = real["tf_queue"]
    for label, payload in (
            ("live_typefully_queue_lists", call("publish", "queue")),):
        try:
            text = agent.execute_tool(payload)
        except Exception as exc:
            text = f"ERROR: {type(exc).__name__}: {exc}"
        if text.startswith("ERROR:"):
            skips.append(label)
            print(f"{label:52s} LIVE-SKIPPED  {text[:70]!r}")
        else:
            live(label, lambda t: len(t) > 4, text)
    install_recorders()

    # 17. Two real turns through the GUI, so the step-line renderer is proven on
    #     both spellings. The renderer writes `name(act)(args) -> Result:`, and the
    #     retired spelling keeps its own name with the resolved act in brackets.
    for request, action, want in (
            ("watch my Downloads folder for new files",
             call("watch", "C:/Temp/step8b-drive"), f"{CLUSTER}[watch]("),
            ("watch my Music folder for new files",
             retired("watch_folder", "C:/Temp/step8b-drive"),
             "watch_folder[watch](")):
        library_calls.clear()
        try:
            steps = drive(request, action)
        except AssertionError as exc:
            results.append((f"turn_runs_{want}", False, str(exc)[:120]))
            print(f"turn_runs_{want:28s} FAIL  {exc}")
            continue
        rendered = " ".join(heads(steps))
        check(f"turn_head_renders_{want}", want in rendered, True)
        check(f"turn_hit_the_handler_{want}",
              [c[0] for c in library_calls if c and c[0] == "watch_folder"],
              ["watch_folder"])

    # 18. No provider was dialled and the transport floor is still installed, so a
    #     leg that swapped it out cannot hide.
    check("paid_boundaries_never_ran", provider_hits, [])
    check("provider_transport_never_ran", transport_hits, [])
    check("transport_floor_held_to_the_end",
          agent._call_deepseek_native is _no_transport, True)

    failed = [label for label, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed"
          + (f", {len(skips)} live-skipped" if skips else ", no live skips"))
    for label in failed:
        got = next(g for l, o, g in results if l == label)
        print("  FAILED:", label, "got=", repr(got)[:200])
    for label in skips:
        print("  LIVE-SKIPPED:", label)
    code = 0 if not failed else 1
finally:
    agent.skill_manage = real["skill_manage"]
    agent.watch_folder = real["watch_folder"]
    agent.stop_watching = real["stop_watching"]
    agent.watch_system_condition = real["watch_system_condition"]
    agent.clipboard_read = real["clipboard_read"]
    agent.clipboard_write = real["clipboard_write"]
    agent.whitelist = real["whitelist"]
    agent.send_telegram_message = real["send_telegram_message"]
    telegram_user.send_telegram_tool = real["tg_tool"]
    typefully_tool.post_to_social = real["tf_post"]
    typefully_tool.list_queue = real["tf_queue"]
    agent.kali_bus.request_action_approval = real["approval"]
    agent.register_watcher_callback(real["watch_cb"])
    agent.ask_llm_direct = real["llm"]
    agent._autonomous_native_reply = real["native"]
    agent._call_deepseek_native = real["transport"]
    agent.GROUP_MODE = real["group"]
    if watcher.is_watching()[0]:
        watcher.stop_watch()
    if (agent.SKILLS_DIR / "zz_step8b_smoke_probe").exists():
        import shutil
        shutil.rmtree(agent.SKILLS_DIR / "zz_step8b_smoke_probe")
    print("\nrecorders restored:",
          agent.skill_manage is real["skill_manage"]
          and agent.watch_folder is real["watch_folder"]
          and agent.stop_watching is real["stop_watching"]
          and agent.watch_system_condition is real["watch_system_condition"]
          and agent.clipboard_read is real["clipboard_read"]
          and agent.clipboard_write is real["clipboard_write"]
          and agent.whitelist is real["whitelist"]
          and agent.send_telegram_message is real["send_telegram_message"]
          and telegram_user.send_telegram_tool is real["tg_tool"]
          and typefully_tool.post_to_social is real["tf_post"]
          and typefully_tool.list_queue is real["tf_queue"]
          and agent.kali_bus.request_action_approval is real["approval"]
          and agent.ask_llm_direct is real["llm"]
          and agent._autonomous_native_reply is real["native"]
          and agent._call_deepseek_native is real["transport"]
          and agent.GROUP_MODE is real["group"])
    print("side-effect counters: telegram_messages_sent=%d typefully_calls=%d "
          "approval_asks=%d provider=%d transport=%d watch_events=%d"
          % (len(sent_telegram), len(sent_typefully), len(approvals),
             len(provider_hits), len(transport_hits), len(watch_events)))

sys.exit(code)
