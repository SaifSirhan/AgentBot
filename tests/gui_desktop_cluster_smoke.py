"""Manual GUI smoke for the `desktop` cluster (roadmap Phase 1 step 6 gate).

Drives the desktop cluster through AgentWindow._start_agent_turn with the real
dispatcher, the real verification adapter and the real window manager. Only the
planner is stubbed: a live call would make this smoke measure the model instead of
the plumbing, and the cluster's dispatch is what changed. Nothing here costs a
provider call — every turn ends with a scripted `done`, and the transport under both
paid boundaries raises rather than dialing out, so a stub miss fails loudly instead
of spending a call.

The legs are the properties this collapse could silently lose: an unlisted action
running no handler, the listing act still ignoring text it is handed, a retired
spelling reaching the cluster it now belongs to, and the one behaviour this cluster
changes on purpose. `gw.getWindowsWithTitle("")` returns the whole desktop — 27
matches on this machine when the floor was probed — so before the collapse an empty
`focus_window` could activate and an empty `close_window` could shut a window the
model never named. The floor now refuses that, and the refusal binds the retired
spelling too.

Every mutating leg names a window this process created and destroys itself: the
sentinel Tk window. No user window is ever a candidate. Verdicts are effect-based,
not return-string-based: `focus` is confirmed with `gw.getActiveWindow()` and
`close` by the title disappearing from a fresh listing, which is the only way a
handler that lies about its own work cannot pass.

The last legs carry the two verifier changes this collapse makes, both measured
against the pre-collapse spellings by `scratch/desktop_evidence_ab.py`: a completion
claim after `desktop[close]` is still unsupported, exactly as `close_window` was, and
a completion claim after `desktop[list]` is now supported because the listing act is
declared read_only where `list_windows` declared nothing.

Run directly: python tests/gui_desktop_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import kali_bus  # noqa: E402
import prompt_router  # noqa: E402
import verification_adapter  # noqa: E402

app = QApplication([])
w = g.AgentWindow()
w.show()
_tk = {"root": None}


def pump(times=10, pause=0.01):
    """Qt events and Tk events are pumped together on purpose. `close_window` posts
    WM_CLOSE, and Tk only acts on it inside Tk's own event loop, so a pump that only
    serviced Qt would leave a genuinely closed window listed as still open."""
    for _ in range(times):
        app.processEvents()
        root = _tk["root"]
        if root is not None:
            try:
                root.update()
            except Exception:
                pass
        time.sleep(pause)


pump(30)
assert w.isVisible(), "window never showed"
assert agent.PYGETWINDOW_AVAILABLE, (
    "pygetwindow is required for the window legs to be real")

import pygetwindow as gw  # noqa: E402
import tkinter as tk  # noqa: E402

SENTINEL = "KESTREL DESKTOP SMOKE 7F21"
SECOND = SENTINEL + " B"
results = []
code = 1


def check(label, got, want):
    ok = got == want
    results.append((label, ok, got))
    print("%-56s %s  got=%r" % (label, "PASS" if ok else "FAIL", got))


def titles():
    return [t for t in gw.getAllTitles() if t.strip()]


def active_title():
    win = gw.getActiveWindow()
    return (win.title or "") if win else ""


def wait_active(title, timeout=4.0):
    """Foreground ownership is asynchronous, so give it a window to settle. A single
    instant read would report a slow activation as a broken handler."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if active_title() == title:
            return title
        pump(5)
    return active_title()


def spawn(title, toplevel=False):
    """A window this process owns, so focus/close can only land on it."""
    if toplevel:
        win = tk.Toplevel(_tk["root"])
    else:
        _tk["root"] = win = tk.Tk(className="kestrelsmoke")
    win.wm_title(title)
    win.update_idletasks()
    win.update()
    pump(5)
    time.sleep(0.5)
    return win


def call(action, text=""):
    return {"tool": "desktop", "action": action, "input": text}


# The planner is stubbed per turn, but a stub miss must not quietly become a paid
# call. Only the transport under both boundaries can prove the turn stayed local, so
# it raises; the two shapelier entry points record instead, which is how the gmail and
# telegram cluster smokes carry the same invariant.
llm_calls = []
planner_calls = []
real_llm = agent.ask_llm_direct
agent.ask_llm_direct = lambda prompt: llm_calls.append(prompt) or "stubbed"

native_calls = []
real_native = agent._autonomous_native_reply


def _stub_native_reply(messages):
    native_calls.append(len(messages))
    return "DONE"


def _no_transport(*args, **kwargs):
    raise AssertionError("a desktop smoke leg reached the provider transport")


agent._autonomous_native_reply = _stub_native_reply
real_transport = agent._call_deepseek_native
agent._call_deepseek_native = _no_transport


def drive(request, action, timeout=120, finish=None):
    """One scripted turn. Returns the activity lines the GUI rendered."""
    seen = {"n": 0}
    final = finish or {"tool": "done", "input": "smoke finished"}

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
        last = 0.0
        while w._processing and time.time() < deadline:
            pump(5)
            if time.time() - last > 10:
                last = time.time()
                print(f"    ...still processing: planner_calls={seen['n']} "
                      f"steps={len(w._live_steps)}")
                for line in w._live_steps[-2:]:
                    print("       ", line[:200])
    finally:
        agent.get_valid_action = real_planner
    assert not w._processing, f"turn did not finish: {request}"
    assert seen["n"] >= 1, "the loop never asked for an action"
    planner_calls.append(seen["n"])
    steps = list(w._live_steps)
    print(f"\n--- {request} ({action and action.get('action')})")
    for line in steps:
        print("   ", line[:160])
    return steps


def step_line(steps, head):
    """The one `Action: <head>(...)` line for a call, or an honest miss."""
    lines = [line for line in steps if line.startswith(f"Action: {head}(")]
    return lines[0].split("Result:", 1)[-1].strip() if len(lines) == 1 else None


try:
    # 1. The listing act is real, and it sees the window this smoke owns.
    spawn(SENTINEL)
    check("list_sees_the_sentinel", SENTINEL in " | ".join(titles()), True)
    out = agent.execute_tool(call("list"))
    check("list_returns_titles", out.startswith("Open windows:"), True)

    # 2. Text handed to `list` is ignored, as the retired branch ignored it. A
    #    collapse may not turn a tolerated extra into a refusal.
    out = agent.execute_tool(call("list", SENTINEL))
    check("list_ignores_its_text", out.startswith("Open windows:"), True)

    # 3. Focus is confirmed by the window manager, not by the handler's sentence.
    agent.execute_tool(call("focus", SENTINEL))
    check("focus_activates", wait_active(SENTINEL), SENTINEL)

    # 4. The retired spelling reaches the same handler through the alias, and it
    #    targets only the second sentinel window.
    second = spawn(SECOND, toplevel=True)
    out = agent.execute_tool({"tool": "focus_window", "input": SECOND})
    check("retired_focus_activates", wait_active(SECOND), SECOND)
    check("retired_focus_returns_its_text", out.startswith("Focused window:"), True)
    second.destroy()
    pump(5)
    time.sleep(0.4)

    # 5. The floor this cluster adds on purpose: a blank title is refused under both
    #    spellings, and neither attempt takes or drops the foreground. The baseline is
    #    re-settled here because destroying the second sentinel can hand foreground to
    #    any window, and that would read as a refusal that moved something.
    agent.execute_tool(call("focus", SENTINEL))
    wait_active(SENTINEL)
    before = active_title()
    blank_new = agent.execute_tool(call("focus", "   "))
    blank_old = agent.execute_tool({"tool": "close_window", "input": ""})
    check("blank_focus_refused", blank_new.startswith("ERROR:"), True)
    check("blank_close_refused_retired", blank_old.startswith("ERROR:"), True)
    check("blank_focus_names_the_window_hint",
          "needs a window title" in blank_new, True)
    check("blank_attempt_moved_nothing", active_title(), before)
    check("sentinel_still_open_after_refusals", SENTINEL in " | ".join(titles()),
          True)

    # 6. An action the enum never listed runs no handler.
    bad = agent.execute_tool(call("minimize", SENTINEL))
    check("unknown_action_refused", bad.startswith("ERROR:"), True)
    check("unknown_action_left_the_window", SENTINEL in " | ".join(titles()),
          True)

    # 7. A real turn closes the window it named. The claim is deliberately not worded
    #    as a completion: `close` carries no evidence row — here or in the tree before
    #    the collapse — so "done" would be rejected for a reason this cluster does not
    #    touch. Leg 9 pins that parity instead of tripping over it.
    steps = drive(
        f"Close the window called {SENTINEL}", call("close", SENTINEL),
        finish={"tool": "done", "input": f"The close handler named {SENTINEL}."})
    result = step_line(steps, "desktop[close]")
    check("turn_logged_the_cluster_step_line", result is not None, True)
    check("turn_result_says_closed", bool(result) and result.startswith("Closed window:"),
          True)
    check("turn_took_only_the_scripted_planner_rounds", planner_calls, [2])
    settle = time.time() + 5.0
    while SENTINEL in " | ".join(titles()) and time.time() < settle:
        pump(5)
    check("turn_closed_the_sentinel", SENTINEL in " | ".join(titles()), False)

    # 8. Evidence parity: `list` is declared read_only and `move` now carries a row
    #    because a placement is readable back off the window; `focus` and `close` never
    #    carried one and the collapse must not invent one.
    check("close_carries_no_evidence_row",
          sorted(verification_adapter._actions_for(
              "desktop", {"action": "close", "input": SENTINEL})), [])
    check("move_carries_its_own_row",
          sorted(verification_adapter._actions_for(
              "desktop", {"action": "move", "input": SENTINEL + " | 2"})), ["move"])
    check("read_act_is_now_read_only",
          verification_adapter.tool_is_read_only("desktop", call("list")), True)
    check("retired_listing_is_read_only_too",
          verification_adapter.tool_is_read_only("list_windows", "x"), True)
    check("write_acts_are_not_read_only",
          [verification_adapter.tool_is_read_only("desktop", call(a, SENTINEL))
           for a in ("focus", "close")], [False, False])
    check("retired_write_is_not_read_only",
          verification_adapter.tool_is_read_only("focus_window", SENTINEL), False)

    # 9. The two things this collapse changes in the verifier, each measured against
    #    the pre-collapse spelling by scratch/desktop_evidence_ab.py: a completion
    #    claim after a close is still unsupported (no evidence row, same as
    #    `close_window` was), and a completion claim after a listing is now
    #    supported, because `desktop[list]` reports read_only where `list_windows`
    #    reported nothing. Both are recorded for a §14 ruling, not asserted away.
    close_engine = verification_adapter.build_engine(
        [("desktop", call("close", "T"), "Closed window: T")])
    check("close_completion_still_unsupported",
          verification_adapter.reply_is_supported(close_engine, "smoke finished"), False)
    list_engine = verification_adapter.build_engine(
        [("desktop", call("list"), "Open windows:\n- T")])
    check("listing_completion_now_supported",
          verification_adapter.reply_is_supported(list_engine, "smoke finished"), True)

    # The floors must have been in place for the whole run: a leg that restored them
    # early would report the same green while having spent a call.
    check("transport_floor_held_to_the_end",
          agent._call_deepseek_native is _no_transport, True)

    print("\n%d/%d legs passed" % (sum(1 for _, ok, _ in results if ok),
                                   len(results)))
    print("provider-side counters: llm_direct=%d autonomous=%d" %
          (len(llm_calls), len(native_calls)))
    for label, ok, got in results:
        if not ok:
            print("  FAILED:", label, "got=", repr(got)[:120])
    code = 0 if all(ok for _, ok, _ in results) else 1
finally:
    agent.ask_llm_direct = real_llm
    agent._autonomous_native_reply = real_native
    agent._call_deepseek_native = real_transport
    if _tk["root"] is not None:
        try:
            _tk["root"].destroy()
        except Exception:
            pass
        _tk["root"] = None
        time.sleep(0.4)
    print("sentinel window gone:", SENTINEL not in " | ".join(titles()))

sys.exit(code)
