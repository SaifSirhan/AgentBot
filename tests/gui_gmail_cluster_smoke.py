"""Manual GUI smoke for the `gmail` cluster (roadmap Phase 1 step 6, fifth cluster;
Phase 6 added the outbound legs).

Seventeen gmail-cluster requests run through AgentWindow._start_agent_turn with the real
dispatcher, the real verification adapter, the real `gmail_tool` response parsing and the
real OAuth token-loading path. Four things are stubbed, each for a stated reason:

* `agent.get_valid_action` is scripted, as every cluster smoke scripts it. `agent.ask_llm_direct`
  is recorded and counted at zero, and the provider floor underneath the autonomous path is
  replaced too: `agent._autonomous_native_reply` answers "DONE" and `agent._call_deepseek_native`
  raises, so a rejected claim cannot quietly spend a call.
* The boundaries that leave the machine. `gmail_tool.build` is the Gmail API client,
  `gmail_tool.Request` is the token refresh, and `gmail_tool.InstalledAppFlow` is the browser
  OAuth consent: the first is replaced by a fake service that answers like the real resource
  (synthetic messages, real base64 payloads, a `send` that records the RFC 2822 text instead of
  transmitting it), the other two raise so an auth prompt or a refresh request fails the smoke
  loudly instead of leaving the box. No credential of the user's is read:
  `LOCALAPPDATA` points at a temporary directory before `agent` is imported, so `gmail_token.json`
  is written and read inside the throwaway store, never in `Kestrel\\AgentMemory`. The repo does
  carry a real `credentials.json`, which is exactly why the consent path needs a tripwire rather
  than an assumption.
* `agent.kali_bus.request_action_approval`, the §7.3 desktop relay. An offscreen window cannot
  answer a dialog, so the outbound legs script the answer and record the ask. Every one of them
  asserts the ask happened, which is the stronger position: a relay that stopped asking would fail
  the leg rather than silently approve it.
* Nothing else. `check_unread`, `read_email`, `search_emails`, `send_email`, `create_draft`,
  `reply_to_email`, `_compose`, `_message`, `_header` and `_decode_body` run for real, so the
  subject/sender/date formatting, the base64 body decode and the threading headers are exercised
  rather than assumed.

What the legs cover is what this cluster could silently lose: an unlisted action running no
handler, the three reads keeping their own grammars (an optional count, a message id, a query),
the retired spellings reaching the same handler with the same text, the read evidence arriving
through the alias hop rather than the name, and - since Phase 6 - that a `send` previews before it
asks, asks before it leaves, refuses a `confirm` it was never given, stops at a `no`, and only then
puts a message on the wire.

One measurement is printed rather than asserted because the cluster introduces it instead of
carrying it: the three reads now evidence a `read` they proved nothing of before the collapse. The
baseline half of that claim is measured in a detached c8ceabc worktree, not assumed.

Run directly: python tests/gui_gmail_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

STORE = tempfile.mkdtemp(prefix="kestrel_gmail_smoke_")
os.environ["LOCALAPPDATA"] = STORE

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import gmail_tool  # noqa: E402
import prompt_router  # noqa: E402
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

native_calls = []
real_native = agent._autonomous_native_reply


def _stub_native_reply(messages):
    native_calls.append(len(messages))
    return "DONE"


def _no_transport(*args, **kwargs):
    raise AssertionError("a gmail smoke leg reached the provider transport")


agent._autonomous_native_reply = _stub_native_reply
real_transport = agent._call_deepseek_native
agent._call_deepseek_native = _no_transport


def _no_oauth_flow(*args, **kwargs):
    raise AssertionError("the smoke reached the browser OAuth consent flow")


class _NoOAuth:
    """`InstalledAppFlow` as gmail_tool uses it: a classmethod entry point.

    A plain Mock would let `from_client_secrets_file(...).run_local_server(port=0)`
    return another Mock, which is how the first version of this smoke reached
    `f.write(creds.to_json())` with a Mock instead of raising.
    """

    @staticmethod
    def from_client_secrets_file(*args, **kwargs):
        return _no_oauth_flow()


class _NoRefresh:
    def __init__(self, *args, **kwargs):
        raise AssertionError("the smoke tried to refresh a token over the network")


# Synthetic token in the throwaway store: the real loader path runs, and the file
# is never the user's. `expiry` has to be in the future, because google-auth marks
# a stored token without one as expired - and `credentials.json` really does exist
# in this repo, so an expired token would open a browser at Google consent.
Path(gmail_tool.TOKEN_FILE).parent.mkdir(parents=True, exist_ok=True)
Path(gmail_tool.TOKEN_FILE).write_text(json.dumps({
    "token": "smoke-access-token",
    "refresh_token": "smoke-refresh-token",
    "client_id": "smoke.client.apps.googleusercontent.com",
    "client_secret": "smoke-secret",
    "token_uri": "https://oauth2.googleapis.com/token",
    "scopes": gmail_tool.SCOPES,
    "expiry": "2999-01-01T00:00:00Z",
}), encoding="utf-8")

MESSAGES = {
    "18fd3c2a9b91c4d0": {
        "subject": "Xray invoice for November",
        "from": "billing@orb.example",
        "date": "Mon, 30 Nov 2026 09:14:00 +0800",
        "body": "Total due: 41 ringgit. Reference ORB-7712.",
    },
    "19ab00f1c2d3e4f5": {
        "subject": "Kestrel nightly build passed",
        "from": "ci@example",
        "date": "Fri, 04 Dec 2026 22:01:00 +0800",
        "body": "756 legs green in 17.3 s.",
    },
}
import base64  # noqa: E402


def _meta(msg_id):
    m = MESSAGES[msg_id]
    return {"id": msg_id, "payload": {"headers": [
        {"name": "Subject", "value": m["subject"]},
        {"name": "From", "value": m["from"]},
        {"name": "Date", "value": m["date"]},
    ]}}


def _full(msg_id):
    m = _meta(msg_id)
    m["payload"]["headers"].append({"name": "To", "value": "me@example"})
    raw = base64.urlsafe_b64encode(MESSAGES[msg_id]["body"].encode()).decode()
    m["payload"]["body"] = {"data": raw.rstrip("=")}
    return m


class ApiCalls:
    """Records every fake-API argument so the shape is checked, not assumed."""

    def __init__(self):
        self.list_args = []
        self.get_args = []
        self.send_args = []
        self.draft_args = []

    def users(self):
        return self

    def messages(self):
        return self

    def drafts(self):
        return self

    def reset(self):
        """Forget the recorded calls, so each leg asserts on its own turn.

        An empty `send_args` has to mean "this leg sent nothing", not "nothing has
        ever been sent" — the earlier legs in this file really do send.
        """
        self.list_args.clear()
        self.get_args.clear()
        self.send_args.clear()
        self.draft_args.clear()

    def send(self, **kwargs):
        self.send_args.append(kwargs)

        class _Send:
            def execute(self_inner):
                return {"id": "sent-1", "threadId": "thread-1"}

        return _Send()

    def create(self, **kwargs):
        self.draft_args.append(kwargs)

        class _Create:
            def execute(self_inner):
                return {"id": "draft-77", "message": {"id": "m-77"}}

        return _Create()

    def list(self, **kwargs):
        self.list_args.append(kwargs)

        class _List:
            def execute(self_inner):
                query = (kwargs.get("q") or "").lower()
                if query == "is:unread":
                    ids = list(MESSAGES)
                elif "invoice" in query:
                    ids = ["18fd3c2a9b91c4d0"]
                elif "build" in query:
                    ids = ["19ab00f1c2d3e4f5"]
                else:
                    ids = []
                return {"messages": [{"id": i} for i in ids]}

        return _List()

    def get(self, **kwargs):
        self.get_args.append(kwargs)
        msg_id = kwargs["id"]

        class _Get:
            def execute(self_inner):
                return _full(msg_id) if kwargs.get("format") == "full" else _meta(msg_id)

        return _Get()


api = ApiCalls()


class BuildRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append(args)
        kwargs.pop("credentials", None)
        return api


build = BuildRecorder()

with mock.patch.object(gmail_tool, "build", build), \
        mock.patch.object(gmail_tool, "Request", _NoRefresh), \
        mock.patch.object(gmail_tool, "InstalledAppFlow", _NoOAuth):

    def drive(request, action, timeout=240, finish=None):
        seen = {"n": 0}
        final = finish or {"tool": "done", "input": "smoke finished"}
        settle = time.time() + 30
        while w._processing and time.time() < settle:
            pump(5)
        assert not w._processing, f"the previous turn never released the window: {request}"

        def scripted(user_request, context, max_retries=2):
            seen["n"] += 1
            if seen["n"] == 1:
                return action, None
            return final, None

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
        assert seen["n"] >= 1, (
            f"the loop never asked for an action; steps={list(w._live_steps)[-4:]}")
        steps = list(w._live_steps)
        print(f"\n--- {request} ({action.get('action') or action.get('tool')})")
        for line in steps:
            print("   ", line[:160])
        return steps

    def assert_dispatched(steps, head, needle):
        lines = [line for line in steps if f"Action: {head}(" in line]
        assert len(lines) == 1, f"expected one {head} call: {steps}"
        result = lines[0].split("Result:", 1)[-1]
        assert needle in result, f"{head} did not run: {result[:300]}"
        return result

    def assert_accepted(steps, note):
        rejected = [line for line in steps if "verification engine" in line]
        assert not rejected, f"verification rejected the claim for {note}: {rejected}"

    def call(action, text=""):
        return {"tool": "gmail", "action": action, "input": text}

    dialog = []

    def ask(answer):
        """Script the §7.3 relay for the legs inside it and record what it showed.

        Patched rather than rendered: an offscreen window cannot answer a dialog,
        and the smoke must not wait on one. Every outbound leg asserts the ask
        happened, so a gate that quietly stopped asking fails here.
        """
        def _approve(objective, actions, kind="action", timeout=120):
            dialog.append((kind, objective, actions))
            return answer
        return mock.patch.object(agent.kali_bus, "request_action_approval",
                                 side_effect=_approve)

    def wire(kwargs):
        """The RFC 2822 text one outbound API call carried, decoded.

        `gmail_tool._message` base64url-encodes it, so the assertion has to read the
        message the way Google would rather than trusting the wrapper's own text. The
        two endpoints wrap it differently: `messages().send` takes the message as the
        whole body, `drafts().create` puts it in a `message` field.
        """
        body = kwargs["body"]
        raw = (body["message"] if "message" in body else body)["raw"]
        return base64.urlsafe_b64decode(raw + "===").decode("utf-8", "replace")

    # One send contract reused by the outbound legs. No pipe, no newline tricks: the
    # body is exactly what a mail body may contain.
    MAIL = {"to": "bob@example.com", "subject": "Quarterly numbers",
            "body": "Attached are the quarterly numbers."}

    # 1. Fail closed: an action the cluster does not know runs no handler, and the schema
    #    it echoes back is what teaches the model which six are legal.
    steps = drive("Run a frobnicate on my Gmail", call("frobnicate", "x"))
    refused = assert_dispatched(steps, "gmail[frobnicate]", "Invalid input for gmail")
    for verb in ('"unread"', '"read"', '"search"', '"draft"', '"send"', '"reply"'):
        assert verb in refused, f"{verb} missing from the echoed enum: {refused[:500]}"
    assert not api.list_args and not api.get_args, "an unlisted action reached the API"
    assert not build.calls, "an unlisted action built an API client"

    # 2. `unread` with a count: the count travels as text, the handler parses it, and
    #    maxResults is what the API is actually asked for.
    steps = drive("Any new mail?", call("unread", "3"),
                  finish={"tool": "done", "input": "Done - two unread."})
    listed = assert_dispatched(steps, "gmail[unread]", "unread email(s)")
    assert api.list_args[-1]["q"] == "is:unread", api.list_args
    assert api.list_args[-1]["maxResults"] == 3, api.list_args
    assert "Xray invoice" in listed and "18fd3c2a9b91c4d0" in listed, listed[:300]
    assert verification_adapter._actions_for("gmail", call("unread", "3")) == {"read"}
    assert_accepted(steps, "gmail(unread)")

    # 3. `read` decodes the base64 body through the real payload walker.
    steps = drive("Open that invoice email", call("read", "18fd3c2a9b91c4d0"),
                  finish={"tool": "done", "input": "Done - 41 ringgit."})
    body = assert_dispatched(steps, "gmail[read]", "Total due: 41 ringgit")
    assert api.get_args[-1] == {"userId": "me", "id": "18fd3c2a9b91c4d0",
                                "format": "full"}, api.get_args
    assert "Subject: Xray invoice for November" in body, body[:300]
    assert verification_adapter._actions_for(
        "gmail", call("read", "18fd3c2a9b91c4d0")) == {"read"}
    assert_accepted(steps, "gmail(read)")

    # 4. `search` passes the query through untouched, Gmail syntax included.
    steps = drive("Find the build mail", call("search", "subject:build"),
                  finish={"tool": "done", "input": "Done - found it."})
    searched = assert_dispatched(steps, "gmail[search]", "match(es) for")
    assert api.list_args[-1]["q"] == "subject:build", api.list_args
    assert "Kestrel nightly build passed" in searched, searched[:300]
    assert verification_adapter._actions_for(
        "gmail", call("search", "subject:build")) == {"read"}
    assert_accepted(steps, "gmail(search)")

    # 5. The retired spellings resolve to the same handlers and the same text; only the
    #    step head differs, which is what the HUD keys on.
    steps = drive("Search it with the old name",
                  {"tool": "gmail_search", "input": "subject:build"},
                  finish={"tool": "done", "input": "Done - found it."})
    line = [l for l in steps if "Action: gmail_search[" in l]
    assert len(line) == 1, f"no retired step line: {steps}"
    assert "gmail_search[search](" in line[0], line[0][:200]
    retired = line[0].split("Result:", 1)[-1]
    assert retired.strip() == searched.strip(), "the two spellings returned different results"
    assert verification_adapter._actions_for("gmail_search", "subject:build") == {"read"}

    steps = drive("Unread with the old name", {"tool": "gmail_unread", "input": "1"})
    line = [l for l in steps if "Action: gmail_unread[" in l]
    assert "gmail_unread[unread](" in line[0], line[0][:200]
    assert api.list_args[-1]["maxResults"] == 1, api.list_args

    steps = drive("Read with the old name", {"tool": "gmail_read", "input": "18fd3c2a9b91c4d0"})
    line = [l for l in steps if "Action: gmail_read[" in l]
    assert "gmail_read[read](" in line[0], line[0][:200]
    assert "Total due: 41 ringgit" in line[0], line[0][:300]

    # 6. Empty `unread` input is legal and lands on the documented default of 5.
    steps = drive("Any new mail at all?", call("unread", ""))
    assert_dispatched(steps, "gmail[unread]", "unread email(s)")
    assert api.list_args[-1]["maxResults"] == 5, api.list_args

    # 7. A read that matches nothing is still a read, and the text says so rather than
    #    erroring - the collapse must not turn an empty result into a failure.
    steps = drive("Search for a made-up subject", call("search", "zzqx-not-a-real-subject"))
    empty = assert_dispatched(steps, "gmail[search]", "No emails matching")
    assert "ERROR" not in empty, empty[:200]

    # 8. Negative control: with one alias gone, the retired spelling evidences nothing
    #    while the cluster spelling still does. The alias hop is load-bearing.
    alias = tool_registry.ALIASES.pop("gmail_search")
    try:
        assert verification_adapter._actions_for("gmail_search", "subject:build") == frozenset()
        assert verification_adapter._actions_for("gmail", call("search", "subject:build")) == {"read"}
    finally:
        tool_registry.ALIASES["gmail_search"] = alias
    assert tool_registry.ALIASES["gmail_search"] is alias

    # 9. The scopes are the outbound pair, not the read-only one this cluster used to
    #    claim: gmail.modify already covers reading, and send is what a send needs. The
    #    synthetic token above records exactly these, so the consent tripwire stays cold.
    assert gmail_tool.SCOPES == [
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/gmail.send",
    ], gmail_tool.SCOPES

    # 10. `draft` is a write that stays on the mailbox, so §7.3 does not gate it: it
    #     reaches the drafts API with the relay never opening and the send API cold.
    dialog.clear()
    api.reset()
    steps = drive("Draft a Gmail message to bob about the quarterly numbers",
                  call("draft", MAIL),
                  finish={"tool": "done", "input": "Done - created a draft for bob."})
    drafted = assert_dispatched(steps, "gmail[draft]", "Draft draft-77")
    assert dialog == [], f"a draft opened the approval relay: {dialog}"
    assert api.send_args == [], "a draft put a message on the wire"
    assert api.draft_args[-1]["userId"] == "me", api.draft_args
    assert "not sent and nothing reached the recipients" in drafted, drafted[:300]
    assert "To: bob@example.com" in wire(api.draft_args[-1]), wire(api.draft_args[-1])[:200]
    assert verification_adapter._actions_for("gmail", call("draft", MAIL)) == {"create"}
    assert_accepted(steps, "gmail(draft)")

    # 11. `send` without `execute` is a preview: cheap, repeatable, and it asks nobody.
    dialog.clear()
    api.reset()
    steps = drive("Email bob the quarterly numbers on Gmail", call("send", MAIL))
    previewed = assert_dispatched(steps, "gmail[send]", "Not sent")
    assert dialog == [], f"a preview opened the relay: {dialog}"
    assert api.send_args == [], "a preview reached the send API"
    assert "bob@example.com" in previewed and "Quarterly numbers" in previewed, previewed[:300]
    assert "execute" in previewed, f"the preview does not teach `execute`: {previewed[:300]}"

    # 12. The relay is what stands between `execute` and the wire, and a `no` is
    #     terminal: nothing is sent and no budget slot is spent.
    dialog.clear()
    api.reset()
    with ask(False):
        steps = drive("Send that Gmail to bob now",
                      call("send", {**MAIL, "execute": True}))
    refused = assert_dispatched(steps, "gmail[send]", "not approved")
    assert len(dialog) == 1, dialog
    assert dialog[0][0] == "gmail", f"the relay was asked as {dialog[0][0]!r}"
    assert "bob@example.com" in dialog[0][1], dialog[0][1]
    assert api.send_args == [], "a denied send reached the API"
    assert refused.strip().endswith("nothing was sent."), refused

    # 13. An approved send goes out for real: the same handler, the composed message,
    #     and the engine accepting the claim the dialog made true.
    dialog.clear()
    api.reset()
    with ask(True):
        steps = drive("Send it to bob on Gmail",
                      call("send", {**MAIL, "execute": True}),
                      finish={"tool": "done", "input": "Done - emailed bob."})
    sent = assert_dispatched(steps, "gmail[send]", "Sent to bob@example.com")
    assert len(dialog) == 1, dialog
    assert "Sent to bob@example.com (message id sent-1" in sent, sent[:300]
    text = wire(api.send_args[-1])
    assert "To: bob@example.com" in text, text[:200]
    assert "Subject: Quarterly numbers" in text, text[:200]
    assert "Attached are the quarterly numbers." in text, text[:300]
    assert verification_adapter._actions_for(
        "gmail", call("send", {**MAIL, "execute": True})) == {"send"}
    assert_accepted(steps, "gmail(send)")

    # 14. A call that tries to approve itself never reaches the gate. `confirm` is not
    #     a declared field, so the schema refuses it before the handler, the dialog or
    #     the wire are touched.
    dialog.clear()
    api.reset()
    steps = drive("Send the Gmail to bob with confirm set",
                  call("send", {**MAIL, "execute": True, "confirm": True}))
    assert_dispatched(steps, "gmail[send]", "Invalid input for gmail")
    assert dialog == [], f"a self-approving call reached the relay: {dialog}"
    assert api.send_args == [], "a self-approving call reached the API"

    # 15. A second send turn after a first one: the dialog opens again and the
    #     follow-up reaches the wire. That the budget is spent per turn rather than
    #     per process is proven in `tests/test_gmail_cluster.py`
    #     ::test_the_cap_resets_at_the_turn_boundary, which exhausts three sends and
    #     then resets; this leg cannot show it, because one send in the previous turn
    #     leaves two slots either way.
    dialog.clear()
    api.reset()
    with ask(True):
        steps = drive("Email bob again on Gmail about the same numbers",
                      call("send", {**MAIL, "body": "Following up on those numbers.",
                                    "execute": True}),
                      finish={"tool": "done", "input": "Done - followed up."})
    assert_dispatched(steps, "gmail[send]", "Sent to bob@example.com")
    assert len(api.send_args) == 1, f"this turn sent more than once: {api.send_args}"
    assert "Following up on those numbers." in wire(api.send_args[-1]), api.send_args[-1]

    # 16. `reply` needs the same yes, threads onto the original, and quotes it.
    dialog.clear()
    api.reset()
    with ask(True):
        steps = drive("Reply on Gmail to that invoice with the total",
                      call("reply", {"uid": "18fd3c2a9b91c4d0",
                                     "body": "The total is 41 ringgit.",
                                     "execute": True}),
                      finish={"tool": "done", "input": "Done - replied to billing."})
    replied = assert_dispatched(steps, "gmail[reply]", "Replied to billing@orb.example")
    assert len(dialog) == 1, dialog
    assert "18fd3c2a9b91c4d0" in str(dialog[0][2]), dialog[0][2]
    text = wire(api.send_args[-1])
    assert "To: billing@orb.example" in text, text[:200]
    assert "Subject: Re: Xray invoice for November" in text, text[:200]
    assert "The total is 41 ringgit." in text, text[:300]
    assert "--- original ---" in text, text[-400:]
    assert "Replied to billing@orb.example" in replied, replied[:300]
    assert verification_adapter._actions_for(
        "gmail", call("reply", {"uid": "18fd3c2a9b91c4d0", "body": "x"})) == {"send"}
    assert_accepted(steps, "gmail(reply)")

    # 17. Printed, not asserted: the widening this collapse introduces. Pre-collapse the
    #     same honest read claim had no evidence row at all.
    print("\n    evidence now, cluster spelling:",
          verification_adapter._actions_for("gmail", call("unread", "5")))
    print("    evidence now, retired spelling:",
          verification_adapter._actions_for("gmail_unread", "5"))
    print("    API list calls:", len(api.list_args), "| get calls:", len(api.get_args),
          "| clients built:", len(build.calls))

assert not llm_calls, f"expected no planner calls, got {len(llm_calls)}"
assert agent._call_deepseek_native is _no_transport, "the transport floor was lost"
print("    blocked-claim autonomous fallbacks:", len(native_calls),
      "(all answered by the stub, none reaching a provider)")
print("\nOK: 17 gmail-cluster legs, real handlers over a synthetic API, no OAuth flow, "
      "no provider spend. The three outbound legs ran against a scripted approval relay, "
      "so nothing left this machine even though the send path ran end to end.")
print(f"    store: {STORE}")

agent.ask_llm_direct = real_llm
agent._autonomous_native_reply = real_native
agent._call_deepseek_native = real_transport
