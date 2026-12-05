"""Manual GUI smoke for the `telegram` cluster (roadmap Phase 1 step 6, fourth cluster).

Runs thirteen telegram-cluster requests through AgentWindow._start_agent_turn with the real
dispatcher, the real verification adapter and the real RAG reader. Three things are stubbed,
each for a stated reason:

* `agent.get_valid_action` is scripted, as every cluster smoke scripts it. `agent.ask_llm_direct`
  is recorded and counted at zero, and the provider floor underneath the autonomous path is
  replaced too: `agent._autonomous_native_reply` answers "DONE" and
  `agent._call_deepseek_native` raises. The floor matters specifically here because a rejected
  telegram claim sends the turn into that path, so "no provider spend" is measured rather than
  claimed.
* The two boundaries that leave the machine. `telegram_user.send_telegram_tool`,
  `delete_tool`, `edit_tool` and `send_file_tool` are the Telethon client, and
  `agent.requests.post` is the bot's sendMessage call. Each records its exact argument so the
  contract is checked, not assumed — the delete leg in particular proves the wrapper is the
  only thing that appends `confirm`, and that an approval denial stops the call.
  `agent.TELEGRAM_TOKEN` / `TELEGRAM_USER_ID` are replaced with sentinels, so the notify leg
  exercises the wrapper's real formatting without reading or using a credential.
  `kali_bus.request_action_approval` is the desktop dialog, stubbed to answer both ways.
* `LOCALAPPDATA` points at a temporary directory before `agent` is imported, so `search`
  reads and writes a throwaway Chroma index instead of the user's, and
  `rag_tool.GROUP_EXPORT_ROOT` is redirected to a temp folder holding one synthetic document.
  The real export under `C:\\Users\\USER\\PrivateExport` is never indexed and never quoted.

What the legs cover is what this collapse could silently lose: an unlisted action running no
handler, the seven verbs keeping their own grammars, the preview/confirm/execute contract
surviving one namespace deeper, both read spellings reaching the same handler with the same
evidence, and the delete row — carried by identity from `telegram_user_delete` rather than
copied — being what makes an honest "I deleted it" pass.

Two measurements are printed rather than asserted because the cluster inherits them from the
retired name instead of introducing them (§14 item 22): an approved `execute` delete evidences
nothing, and a `|all` **preview** evidences a delete.

Run directly: python tests/gui_telegram_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

STORE = tempfile.mkdtemp(prefix="kestrel_telegram_smoke_")
os.environ["LOCALAPPDATA"] = STORE

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import kali_bus  # noqa: E402
import prompt_router  # noqa: E402
import rag_tool  # noqa: E402
import telegram_user  # noqa: E402
import tool_registry  # noqa: E402
import verification_adapter  # noqa: E402

app = QApplication([])
w = g.AgentWindow()
w.show()


def pump(times=10, pause=0.01):
    for _ in range(times):
        app.processEvents()
        time.sleep(pause)


pump(30)
assert w.isVisible(), "window never showed"

llm_calls = []
real_llm = agent.ask_llm_direct
agent.ask_llm_direct = lambda prompt: llm_calls.append(prompt) or "stubbed"

# A rejected claim sends the GUI into the autonomous path, which asks the engine for its
# next move through `_autonomous_native_reply`. Recording it is not enough: the floor
# under it has to raise, so "no provider spend" cannot depend on which branch the loop
# happens to take. Same invariant `tests/test_step_line.py` carries.
native_calls = []
real_native = agent._autonomous_native_reply


def _stub_native_reply(messages):
    native_calls.append(len(messages))
    return "DONE"


def _no_transport(*args, **kwargs):
    raise AssertionError("a telegram smoke leg reached the provider transport")


agent._autonomous_native_reply = _stub_native_reply
real_transport = agent._call_deepseek_native
agent._call_deepseek_native = _no_transport

EXPORT = Path(STORE) / "private_export" / "biology_bapak_kau"
EXPORT.mkdir(parents=True)
seed = EXPORT / "2024-06.txt"
seed.write_text("On 2024-06-11 someone wrote: the orb alert fired at 09:30.\n",
                encoding="utf-8")
REAL_EXPORT_ROOT = rag_tool.GROUP_EXPORT_ROOT


def drive(request, action, timeout=240, finish=None):
    """One scripted turn. Returns the activity lines the GUI rendered."""
    seen = {"n": 0}
    final = finish or {"tool": "done", "input": "smoke finished"}

    # A turn's completion signal is delivered on the Qt event loop, so a previous
    # leg can still hold `_processing` when this one is asked for. Starting while
    # busy makes the window drop the request, and the leg would then fail for a
    # reason that has nothing to do with the cluster.
    settle = time.time() + 30
    while w._processing and time.time() < settle:
        pump(5)
    assert not w._processing, f"the previous turn never released the window: {request}"

    def scripted(user_request, context, max_retries=2):
        seen["n"] += 1
        if seen["n"] == 1:
            return action, None
        return final, None

    # A request the router reads as multi-step is handed to the autonomous goal loop
    # instead of the scripted planner, and the leg would then measure the loop rather
    # than the cluster. Guard the wording so a future rephrase cannot change what runs.
    assert not prompt_router.requires_react_loop(request), (
        f"{request!r} routes to the autonomous loop, not this turn")
    real_planner = agent.get_valid_action
    agent.get_valid_action = scripted
    try:
        w._start_agent_turn(request, persist_history=False)
        deadline = time.time() + timeout
        last = time.time()
        while w._processing and time.time() < deadline:
            pump(5)
            if time.time() - last > 10:
                last = time.time()
                alive = getattr(w._worker, "_thread", None)
                print(f"    ...still processing: planner_calls={seen['n']} "
                      f"steps={len(w._live_steps)} "
                      f"worker_alive={alive.is_alive() if alive else None}")
    finally:
        agent.get_valid_action = real_planner
    assert not w._processing, f"turn did not finish: {request}"
    assert seen["n"] >= 1, (f"the loop never asked for an action; steps={list(w._live_steps)[-4:]}")
    steps = list(w._live_steps)
    print(f"\n--- {request} ({action.get('action') or action.get('tool')})")
    for line in steps:
        print("   ", line[:160])
    return steps


def assert_dispatched(steps, head, needle):
    """The loop logs `Action: telegram[send](x)`, so the head names the act."""
    lines = [line for line in steps if f"Action: {head}(" in line]
    assert len(lines) == 1, f"expected one {head} call: {steps}"
    result = lines[0].split("Result:", 1)[-1]
    assert needle in result, f"{head} did not run: {result[:300]}"
    return result


def assert_accepted(steps, note):
    rejected = [line for line in steps if "verification engine" in line]
    assert not rejected, f"verification rejected the claim for {note}: {rejected}"


def assert_rejected(steps, note):
    rejected = [line for line in steps if "verification engine" in line]
    assert rejected, f"verification accepted the claim for {note}: {steps}"
    return rejected


def call(action, text=""):
    return {"tool": "telegram", "action": action, "input": text}


class Recorder:
    """A stand-in for one outbound Telegram call that keeps its argument."""

    def __init__(self, returns):
        self.returns = returns
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append(args[0] if args else kwargs)
        return self.returns


class DeleteRecorder:
    """`delete_tool` as the real one answers: a preview, or a deletion, by argument.

    One canned string would make the executed path print the preview's `|confirm` text and
    look like a leak that the stub itself caused, so the shape follows the argument.
    """

    def __init__(self):
        self.calls = []

    def __call__(self, input_str):
        self.calls.append(input_str)
        parts = [p.strip() for p in (input_str or "").split("|")]
        if "confirm" in [p.lower() for p in parts[2:]]:
            return f"Deleted 1 message matching '{parts[1]}' in {parts[0]}."
        return f"Preview: 1 match for '{parts[1]}' in {parts[0]} (add {parts[0]}|{parts[1]}|confirm to delete)"


sent = Recorder("Message sent to JEE")
deleted = DeleteRecorder()
edited = Recorder("Edited message in JEE")
filed = Recorder("Image sent to JEE")
posts = []


class FakeResponse:
    status_code = 200


with mock.patch.object(telegram_user, "send_telegram_tool", sent), \
        mock.patch.object(telegram_user, "delete_tool", deleted), \
        mock.patch.object(telegram_user, "edit_tool", edited), \
        mock.patch.object(telegram_user, "send_file_tool", filed), \
        mock.patch.object(agent, "TELEGRAM_TOKEN", "smoke-bot-token"), \
        mock.patch.object(agent, "TELEGRAM_USER_ID", "smoke-chat-id"), \
        mock.patch.object(agent.requests, "post",
                          lambda *a, **k: posts.append(k) or FakeResponse()), \
        mock.patch.object(rag_tool, "GROUP_EXPORT_ROOT", str(EXPORT.parent)):

    # 1. Fail closed: an action the cluster does not know runs no handler, and the schema
    #    it echoes back is what teaches the model which seven are legal.
    steps = drive("Frobnicate my Telegram", call("frobnicate", "x"))
    refused = assert_dispatched(steps, "telegram[frobnicate]", "ERROR:")
    assert "Invalid input for telegram" in refused, refused[:300]
    for verb in ('"notify"', '"send"', '"delete"', '"edit"', '"image"', '"search"', '"grep"'):
        assert verb in refused, f"{verb} missing from the echoed enum: {refused[:400]}"
    assert not sent.calls and not deleted.calls, "an unlisted action reached a handler"

    # 2. `notify` goes through the bot wrapper, not the user's account, and keeps its own
    #    grammar: plain text with no `Contact|` prefix, which a shared schema would have
    #    had to accept anyway.
    steps = drive("Telegram me when the build finishes", call("notify", "build done"),
                  finish={"tool": "done", "input": "Done - I messaged you."})
    assert_dispatched(steps, "telegram[notify]", "Sent to phone:")
    assert len(posts) == 1 and posts[0]["json"]["text"] == "build done", posts
    assert posts[0]["json"]["chat_id"] == "smoke-chat-id", posts
    assert not sent.calls, "notify reached the as-user client"
    assert verification_adapter._actions_for("telegram", call("notify", "build done")) == {"send"}
    assert_accepted(steps, "telegram(notify)")

    # 3. The cluster's `send` and the retired spelling reach the same handler with the same
    #    evidence; only the step line differs, which is what the HUD keys on.
    steps = drive("Tell JEE the kettle is on", call("send", "JEE|kettle on"),
                  finish={"tool": "done", "input": "Done - I told JEE."})
    assert_dispatched(steps, "telegram[send]", "Message sent")
    assert sent.calls == ["JEE|kettle on"], sent.calls
    assert verification_adapter._actions_for("telegram", call("send", "JEE|kettle on")) == {"send"}
    assert_accepted(steps, "telegram(send)")

    steps = drive("Use the old name to tell JEE hi",
                  {"tool": "telegram_user_send", "input": "JEE|hi"},
                  finish={"tool": "done", "input": "Done - I told JEE."})
    line = [l for l in steps if "Action: telegram_user_send[" in l]
    assert len(line) == 1, f"no retired step line: {steps}"
    assert "telegram_user_send[send](" in line[0], line[0][:200]
    assert sent.calls == ["JEE|kettle on", "JEE|hi"], sent.calls
    assert verification_adapter._actions_for("telegram_user_send", "JEE|hi") == {"send"}
    assert_accepted(steps, "telegram_user_send -> telegram(send)")

    # 4. A delete the model merely *asked* for is a preview: the raw handler sees no
    #    `confirm`, so the desktop dialog is the only thing that can authorize it.
    steps = drive("Delete that note of mine", call("delete", "JEE|note"))
    preview = assert_dispatched(steps, "telegram[delete]", "Preview")
    assert deleted.calls[-1] == "JEE|note", deleted.calls
    assert "confirm" not in deleted.calls[-1], "the wrapper forged a confirmation"
    # The rewrite runs one namespace deeper: the raw handler still says `|confirm`, the
    # model is shown `|execute`, and no preview path teaches the trust token.
    assert "|execute" in preview, f"the preview does not teach the cluster spelling: {preview[:300]}"
    assert "|confirm" not in preview, f"the preview leaks the trust token: {preview[:300]}"
    assert "asked to approve" in preview, preview[:300]

    # 5. The word `confirm` typed by the model is still not user approval, and the refusal
    #    is the only place the model learns the legal spelling, so it names the cluster.
    steps = drive("Delete it, confirmed", call("delete", "JEE|note|confirm"))
    refused = assert_dispatched(steps, "telegram[delete]", "not user approval")
    assert 'telegram(action="delete"' in refused, refused[:300]
    assert "telegram_user_delete" not in refused, refused[:300]
    assert deleted.calls[-1] == "JEE|note", "a forged confirm reached the client"

    # 6. `execute` without the user's answer stops at the dialog.
    with mock.patch.object(kali_bus, "request_action_approval",
                           Recorder(False)) as denied:
        steps = drive("Delete that note for real", call("delete", "JEE|note|execute"))
        assert_dispatched(steps, "telegram[delete]", "was not approved")
        assert len(denied.calls) == 1, "the dialog was skipped"
    assert deleted.calls[-1] == "JEE|note", "an unapproved delete reached the client"

    # 7. `execute` *with* the user's answer is the one path that sends `confirm` down, and
    #    the verifier's row must not be the thing that notices.
    with mock.patch.object(kali_bus, "request_action_approval", Recorder(True)) as granted:
        steps = drive("Delete that note, I approve it", call("delete", "JEE|note|execute"))
        assert_dispatched(steps, "telegram[delete]", "Deleted 1 message")
        assert len(granted.calls) == 1, "no approval was asked for"
    assert deleted.calls[-1] == "JEE|note|confirm", deleted.calls
    approved = call("delete", "JEE|note|execute")
    print("    evidence for the executed delete:",
          verification_adapter._actions_for("telegram", approved) or "NONE")
    print("    evidence for a |all preview:   ",
          verification_adapter._actions_for("telegram", call("delete", "JEE|note|all")))
    # Printed, not asserted: the asymmetry is the retired name's own rule, carried by
    # identity so the collapse neither creates nor hides it. §14 item 22 is the ruling.

    # 8. `edit` keeps its three-part grammar and its own verb.
    steps = drive("Use telegram edit on JEE's message: teh to the",
          call("edit", "JEE|teh|the"),
                  finish={"tool": "done", "input": "Done - I edited it."})
    assert_dispatched(steps, "telegram[edit]", "Edited")
    assert edited.calls == ["JEE|teh|the"], edited.calls
    assert verification_adapter._actions_for("telegram", call("edit", "JEE|teh|the")) == {"edit"}
    assert_accepted(steps, "telegram(edit)")

    # 9. `image` is the act the manual teaches after generate_image.
    steps = drive("Send JEE the screenshot",
                  call("image", f"JEE|{str(seed)}"),
                  finish={"tool": "done", "input": "Done - I sent the image."})
    assert_dispatched(steps, "telegram[image]", "Image sent")
    assert filed.calls == [f"JEE|{str(seed)}"], filed.calls
    assert verification_adapter._actions_for(
        "telegram", call("image", f"JEE|{str(seed)}")) == {"send"}
    assert_accepted(steps, "telegram(image)")

    # 10. A read over the real RAG reader. The index and the export root both live in the
    #     temp store, so this is the real handler over a synthetic document, never the user's
    #     private export.
    seeded = rag_tool.index_documents(str(seed))
    assert "Error" not in seeded, seeded[:200]
    t0 = time.time()
    steps = drive("Search the group chat for the orb", call("search", "orb alert"))
    searched = assert_dispatched(steps, "telegram[search]", "From:")
    print(f"    search after that in-process load: {time.time() - t0:.1f} s")
    assert "orb" in searched.lower(), searched[:200]
    assert verification_adapter._actions_for("telegram", call("search", "orb alert")) == {"read"}

    # 11. The retired read spelling returns the identical text through the alias hop.
    steps = drive("Search it with the old name", {"tool": "search_group_chat", "input": "orb alert"})
    line = [l for l in steps if "Action: search_group_chat[" in l]
    assert len(line) == 1, f"no retired step line: {steps}"
    assert "search_group_chat[search](" in line[0], line[0][:200]
    retired = line[0].split("Result:", 1)[-1]
    assert retired.strip() == searched.strip(), "the two spellings returned different results"
    assert verification_adapter._actions_for("search_group_chat", "orb alert") == {"read"}

    # 12. `grep` is the exact-substring reader. Its root is hard-coded to the real export
    #     folder, so this asks for a string that cannot appear and asserts only the verdict:
    #     no private line is read into a result or a log.
    steps = drive("Grep the export for a made-up word", call("grep", "zzqx-not-a-real-phrase"))
    grepped = assert_dispatched(steps, "telegram[grep]", "No exact matches")
    assert "ERROR" not in grepped, f"the export folder is not readable: {grepped[:200]}"
    assert verification_adapter._actions_for("telegram", call("grep", "zzqx-not-a-real-phrase")) == {"read"}

    # 13. Negative control A: the read evidence comes from the cluster's declaration. With
    #     the alias gone, the retired spelling resolves to no spec, and the same honest
    #     search evidences nothing — which is the state before the collapse, measured here
    #     rather than asserted from the baseline tree.
    alias = tool_registry.ALIASES.pop("search_group_chat")
    try:
        assert verification_adapter._actions_for("search_group_chat", "orb alert") == frozenset()
        assert verification_adapter._actions_for("telegram", call("search", "orb alert")) == {"read"}
    finally:
        tool_registry.ALIASES["search_group_chat"] = alias
    assert tool_registry.ALIASES["search_group_chat"] is alias

    # 14. Negative control B: with the delete row popped, the same approved delete that
    #     leg 7 really executed is refused for claiming it. The row is carried by identity
    #     from `telegram_user_delete`, so this proves the copy is load-bearing.
    key = ("telegram", "delete")
    row = verification_adapter.DOMAIN_ACTION_EVIDENCE.pop(key)
    try:
        with mock.patch.object(kali_bus, "request_action_approval", Recorder(True)):
            steps = drive("Delete my other note", call("delete", "JEE|other|execute"),
                          finish={"tool": "done", "input": "Done - I deleted it."})
        assert_dispatched(steps, "telegram[delete]", "Deleted 1 message")
        assert deleted.calls[-1] == "JEE|other|confirm", deleted.calls
        assert verification_adapter._actions_for("telegram", call("delete", "JEE|other|execute")) == frozenset()
        rejected = assert_rejected(steps, "telegram(delete) with its evidence row removed")
    finally:
        verification_adapter.DOMAIN_ACTION_EVIDENCE[key] = row
    assert verification_adapter.DOMAIN_ACTION_EVIDENCE[key] is row

assert rag_tool.GROUP_EXPORT_ROOT == REAL_EXPORT_ROOT, "the export root was not restored"

assert not llm_calls, f"expected no planner calls, got {len(llm_calls)}"
assert agent._call_deepseek_native is _no_transport, "the transport floor was lost"
print("    blocked-claim autonomous fallbacks:", len(native_calls),
      "(all answered by the stub, none reaching a provider)")
print("\nOK: 14 telegram-cluster legs, one seeded index, no provider spend, "
      "no message left this machine.")
print(f"    store: {STORE}")

agent.ask_llm_direct = real_llm
agent._autonomous_native_reply = real_native
agent._call_deepseek_native = real_transport
