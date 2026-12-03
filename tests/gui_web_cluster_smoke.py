"""Manual GUI smoke for the `web` cluster (roadmap Phase 1 step 6, first cluster).

Runs seven web-cluster requests through AgentWindow._start_agent_turn with the real
dispatcher, the real verification adapter and the real network. Only two things are
stubbed, and both are stubbed for a reason:

* `agent.ask_llm_direct` is replaced by a recorder. `read_and_summarize` ends in a
  model call, so leaving it live would make this smoke spend a provider call and
  measure the model instead of the plumbing. The final assertion counts the recorder
  so "no provider call" is a measured fact rather than a claim: exactly two calls, and
  both are the page summary in legs 5 and 5b.
* `agent.get_driver` returns None, so a page is fetched over `requests` instead of
  raising a Selenium Chrome. The fetch is still a real HTTPS round trip.

`_open_in_new_tab` and the browser executor are stubbed on their own legs for the same
reason §9.9's smoke stubbed `subprocess.Popen`: a leg must be able to prove a launcher
was reached without opening the user's browser, and the browse leg must prove the
config gate fired without driving a window.

The legs are the properties this collapse could silently lose: an unlisted action
running no handler, the two group-safe reads still working, a retired spelling
reaching the cluster, per-action batch evidence, the deliberate `summarize` widening
being the thing that makes an honest report pass, and the browser gate surviving the
dispatcher.

Run directly: python tests/gui_web_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import os
import sys
import time
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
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


def fake_llm(prompt):
    llm_calls.append(prompt)
    return "- Stubbed bullet from the page text\nTL;DR: stubbed"


real_llm = agent.ask_llm_direct
real_driver = agent.get_driver
agent.ask_llm_direct = fake_llm
agent.get_driver = lambda: None


def drive(request, action, timeout=240, finish=None):
    """One scripted turn. Returns the activity lines the GUI rendered."""
    seen = {"n": 0}
    final = finish or {"tool": "done", "input": "smoke finished"}

    def scripted(user_request, context, max_retries=2):
        seen["n"] += 1
        if seen["n"] == 1:
            return action, None
        return final, None

    real_planner = agent.get_valid_action
    agent.get_valid_action = scripted
    try:
        w._start_agent_turn(request, persist_history=False)
        deadline = time.time() + timeout
        last = 0.0
        while w._processing and time.time() < deadline:
            pump(5)
            if time.time() - last > 10:
                last = time.time()
                alive = getattr(w._worker, "_thread", None)
                print(f"    ...still processing: planner_calls={seen['n']} "
                      f"steps={len(w._live_steps)} "
                      f"worker_alive={alive.is_alive() if alive else None}")
                for line in w._live_steps[-2:]:
                    print("       ", line[:200])
    finally:
        agent.get_valid_action = real_planner
    assert not w._processing, f"turn did not finish: {request}"
    assert seen["n"] >= 1, "the loop never asked for an action"
    steps = list(w._live_steps)
    print(f"\n--- {request} ({action.get('action') or action.get('tool')})")
    for line in steps:
        print("   ", line[:160])
    return steps


def assert_dispatched(steps, head, needle):
    """The loop logs `Action: web[search](q)`, so the head names the act."""
    lines = [line for line in steps if f"Action: {head}(" in line]
    assert len(lines) == 1, f"expected one {head} call: {steps}"
    result = lines[0].split("Result:", 1)[-1]
    assert needle in result, f"{head} did not run: {result[:300]}"
    return result


def assert_accepted(steps, note):
    """The verification engine must believe the claim; a retry line means it did not."""
    rejected = [line for line in steps if "verification engine" in line]
    assert not rejected, f"verification rejected the claim for {note}: {rejected}"


def assert_rejected(steps, note):
    rejected = [line for line in steps if "verification engine" in line]
    assert rejected, f"verification accepted the claim for {note}: {steps}"
    return rejected


def call(action, text=""):
    return {"tool": "web", "action": action, "input": text}


SEARCH_ARGS = {"action": "search", "input": "Universiti Malaya student events December 2026"}
SUMMARIZE_ARGS = {"action": "summarize", "input": "https://quotes.toscrape.com"}

# 1. Fail closed: an action the cluster does not know runs no handler at all. The
#    schema answers before web_tool's own prose does, and the enum it echoes is what
#    teaches the model a legal action.
steps = drive("Report the web frobnication level", call("frobnicate", "x"))
refused = assert_dispatched(steps, "web[frobnicate]", "ERROR:")
assert "Invalid input for web" in refused, refused[:300]
assert '"search"' in refused and '"browse"' in refused, refused[:300]

# 2. read_only through the cluster, over the real network.
steps = drive("Search for Universiti Malaya student events", call("search", SEARCH_ARGS["input"]))
searched = assert_dispatched(steps, "web[search]", "https://")
assert "Real search results" in searched, searched[:300]
assert verification_adapter._actions_for("web", SEARCH_ARGS) == {"read"}
assert_accepted(steps, "web(search)")

# 3. The retired spelling reaches the cluster and keeps its own name on the line.
steps = drive("Look up the UM event list with search_web",
              {"tool": "search_web", "input": "Universiti Malaya student events"})
line = [l for l in steps if "Action: search_web[" in l]
assert len(line) == 1, f"no retired step line: {steps}"
assert "search_web[search](" in line[0], line[0][:200]
assert "https://" in line[0].split("Result:", 1)[-1], line[0][:200]
assert verification_adapter._actions_for("search_web", "Universiti Malaya") == {"read"}
assert_accepted(steps, "search_web -> web(search)")

# 4. A second read action, and the evidence is the pair's own.
steps = drive("Fetch https://example.com", call("fetch", "https://example.com"))
fetched = assert_dispatched(steps, "web[fetch]", "Fetched")
assert verification_adapter._actions_for("web", {"action": "fetch", "input": "https://example.com"}) \
    == verification_adapter._actions_for("web_fetch", "https://example.com") == {"read"}
assert "domain" in fetched.lower(), fetched[:300]

# 5. The widening this cluster ships with, and the reason it is load-bearing.
#    `read_and_summarize` proved nothing before the collapse (no evidence row and not
#    classified read_only), so this same honest sentence was refused. With the pair
#    resolving through the registry it now evidences `read`.
steps = drive("Summarize https://quotes.toscrape.com",
              call("summarize", SUMMARIZE_ARGS["input"]),
              finish={"tool": "done", "input": "Done - I read the page and summarised it."})
assert_dispatched(steps, "web[summarize]", "Summary of")
assert verification_adapter._actions_for("web", SUMMARIZE_ARGS) == {"read"}
assert verification_adapter._actions_for("read_and_summarize", "https://quotes.toscrape.com") \
    == {"read"}
assert_accepted(steps, "web(summarize)")

# 5b. Negative control: take the read classification away and the same claim is
#     refused, so leg 5's acceptance rests on the effect class and not on a verb the
#     matcher ignores.
with mock.patch.object(verification_adapter, "tool_is_read_only",
                       side_effect=lambda *a, **k: False):
    assert verification_adapter._actions_for("web", SUMMARIZE_ARGS) == frozenset()
    steps = drive("Summarize the quotes page again",
                  call("summarize", SUMMARIZE_ARGS["input"]),
                  finish={"tool": "done", "input": "Done - I read the page and summarised it."})
assert_rejected(steps, "web(summarize) without the read classification")

# 6. A control-class action routes through the cluster and reaches the launcher once.
opened = []
with mock.patch.object(agent, "_open_in_new_tab",
                       side_effect=lambda url, label=None: opened.append(url) or "Opened in a new tab.") as tab:
    steps = drive("Open https://quotes.toscrape.com in my browser", call("open", "https://quotes.toscrape.com"))
assert_dispatched(steps, "web[open]", "Opened")
assert opened == ["https://quotes.toscrape.com"], opened
assert tab.call_count == 1, tab.call_count
# A browser drive proves nothing the verifier can replay, so the pair carries no verbs
# and an `open` claim is refused. Measured at bc35f49: `_actions_for("open_website", …)`
# and `_actions_for("browse_web", …)` were both empty too, so the refusal is parity,
# not a hole this cluster dug. §14 item 17 records the gap as web's own debt.
assert verification_adapter._actions_for("web", {"action": "open", "input": "https://x"}) == frozenset()
assert_rejected(steps, "web(open): a launched tab leaves no artifact")

# 7. The browser gate survives the dispatcher: a disabled config refuses before the
#    executor is reachable, so this leg cannot drive a window.
import browser_agent

boom = mock.Mock(side_effect=AssertionError("the browser was driven"))
with mock.patch.object(browser_agent, "load_settings",
                       return_value=browser_agent.BrowserSettings(enabled=False)), \
     mock.patch.object(browser_agent, "run_task_sync", boom):
    steps = drive("Browse https://quotes.toscrape.com and sign in",
                  call("browse", "https://quotes.toscrape.com | sign in"))
refused = assert_dispatched(steps, "web[browse]", "ERROR:")
assert "disabled" in refused, refused[:300]
boom.assert_not_called()

assert len(llm_calls) == 2, (
    f"expected legs 5 and 5b to be the only model calls, got {len(llm_calls)}")
for prompt in llm_calls:
    assert "Summarize the following webpage" in prompt, prompt[:120]
    assert "quotes.toscrape.com" in prompt, prompt[:120]
print("\nOK: 7 web-cluster legs, two stubbed page summaries, no provider spend.")

agent.ask_llm_direct = real_llm
agent.get_driver = real_driver
