"""Manual GUI smoke for the `gmail` cluster (roadmap Phase 1 step 6, fifth cluster).

Runs eleven gmail-cluster requests through AgentWindow._start_agent_turn with the real
dispatcher, the real verification adapter, the real `gmail_tool` response parsing and the
real OAuth token-loading path. Three things are stubbed, each for a stated reason:

* `agent.get_valid_action` is scripted, as every cluster smoke scripts it. `agent.ask_llm_direct`
  is recorded and counted at zero, and the provider floor underneath the autonomous path is
  replaced too: `agent._autonomous_native_reply` answers "DONE" and `agent._call_deepseek_native`
  raises, so a rejected claim cannot quietly spend a call.
* The boundaries that leave the machine. `gmail_tool.build` is the Gmail API client,
  `gmail_tool.Request` is the token refresh, and `gmail_tool.InstalledAppFlow` is the browser
  OAuth consent: the first is replaced by a fake service that answers like the real resource
  (synthetic messages, real base64 payloads), the other two raise so an auth prompt or a refresh
  request fails the smoke loudly instead of leaving the box. No credential of the user's is read:
  `LOCALAPPDATA` points at a temporary directory before `agent` is imported, so `gmail_token.json`
  is written and read inside the throwaway store, never in `Kestrel\\AgentMemory`. The repo does
  carry a real `credentials.json`, which is exactly why the consent path needs a tripwire rather
  than an assumption.
* Nothing else. `check_unread`, `read_email`, `search_emails`, `_header` and `_decode_body` run
  for real, so the subject/sender/date formatting and the base64 body decode are exercised rather
  than assumed.

What the legs cover is what this collapse could silently lose: an unlisted action running no
handler, the three verbs keeping their own grammars (an optional count, a message id, a query),
the retired spellings reaching the same handler with the same text, and the read evidence arriving
through the alias hop rather than the name.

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

    def users(self):
        return self

    def messages(self):
        return self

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

    # 1. Fail closed: an action the cluster does not know runs no handler, and the schema
    #    it echoes back is what teaches the model which three are legal.
    steps = drive("Read my Gmail calendar", call("frobnicate", "x"))
    refused = assert_dispatched(steps, "gmail[frobnicate]", "Invalid input for gmail")
    for verb in ('"unread"', '"read"', '"search"'):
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
    steps = drive("Open that invoice", call("read", "18fd3c2a9b91c4d0"),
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

    # 9. The scope really is the read-only one the cluster's effect class claims.
    assert gmail_tool.SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"], gmail_tool.SCOPES

    # 10. Printed, not asserted: the widening this collapse introduces. Pre-collapse the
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
print("\nOK: 10 gmail-cluster legs, real handlers over a synthetic API, no OAuth flow, "
      "no provider spend, no mail left this machine.")
print(f"    store: {STORE}")

agent.ask_llm_direct = real_llm
agent._autonomous_native_reply = real_native
agent._call_deepseek_native = real_transport
