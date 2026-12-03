"""Manual GUI smoke for the `screen` cluster (roadmap Phase 1 step 2 gate).

Runs four screen-cluster requests through AgentWindow._start_agent_turn with the
real dispatcher, the real desktop and the real hide/show bridge. Only the planner
and the vision model are stubbed: a live call would make this smoke measure the
model instead of the plumbing, and the cluster's own dispatch is what changed.

Run directly: python tests/gui_screen_cluster_smoke.py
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
import os_control  # noqa: E402

app = QApplication([])
w = g.AgentWindow()
w.show()


def pump(times=10, pause=0.01):
    for _ in range(times):
        app.processEvents()
        time.sleep(pause)


pump(30)
assert w.isVisible(), "window never showed"

# Record the bridge the way production reaches it: the handlers os_control holds
# are the window's bound methods, so the trackers replace them at the registry.
bridge_log = []
_real_hide, _real_show = os_control._visibility_handlers()


def _tracked_hide():
    bridge_log.append(("hide", w.isVisible()))
    return _real_hide()


def _tracked_show():
    bridge_log.append(("show", w.isVisible()))
    return _real_show()


os_control.set_gui_visibility_handlers(_tracked_hide, _tracked_show)
pump(5)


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
    print(f"\n--- {request} ({action['action']})")
    for line in steps:
        print("   ", line[:160])
    return steps


def assert_dispatched(steps, action_name, needle):
    """Since `d46e5d3` the loop logs `Action: screen[read](input)`, so the head
    itself names the act and the result text does not have to."""
    screen_lines = [line for line in steps
                    if f"Action: screen[{action_name}](" in line]
    assert len(screen_lines) == 1, f"expected one screen call: {steps}"
    result = screen_lines[0].split("Result:", 1)[-1]
    assert needle in result, f"screen/{action_name} did not run: {result[:300]}"
    assert not result.strip().startswith("ERROR"), result[:300]
    return result


def assert_accepted(steps, request):
    """The verification engine must believe the claim; a retry line means it did not."""
    rejected = [line for line in steps if "verification engine" in line]
    assert not rejected, f"verification rejected the claim for {request}: {rejected}"


# 1. read_only: OCR the live desktop through the cluster.
steps = drive("What does my screen say right now?",
              {"tool": "screen", "action": "read", "input": ""})
assert_dispatched(steps, "read", "Text visible on screen")
assert w.isVisible(), "a read must never touch the window"

# 2. write: the action owes a file, and goal verification has to see that file.
steps = drive("Take a screenshot and save it to my pictures folder",
              {"tool": "screen", "action": "save", "input": ""})
saved = assert_dispatched(steps, "save", "Screenshot saved")
assert_accepted(steps, "screen(save)")
path = saved.split("Screenshot saved", 1)[1].strip().splitlines()[0].lstrip(":").strip()
assert Path(path).exists(), f"no PNG written by screen(save): {path}"
print("    wrote:", path)

# 3. system_control + polling: a named target makes the action hide the GUI,
#    capture the monitor, and restore it. Without a title the handler captures
#    the AgentBot window itself and never touches the bridge, so the title here
#    is the point of the turn; it names no real app to leave the desktop as is.
real_vision = agent.describe_image
agent.describe_image = lambda text: "stub vision: a desktop with windows"
try:
    steps = drive("Take a screenshot in the background without opening it",
                  {"tool": "screen", "action": "screenshot",
                   "input": "Nonexistent Window Zzz"})
finally:
    agent.describe_image = real_vision
shot = assert_dispatched(steps, "screenshot", "Screenshot saved")
assert "VISION:" in shot, f"screen(screenshot) skipped the vision path: {shot[:300]}"
assert "primary monitor" in shot, f"screen(screenshot) did not use the monitor: {shot[:300]}"
assert_accepted(steps, "screen(screenshot)")
assert ("hide", True) in bridge_log, f"bridge never hid the window: {bridge_log}"
assert ("show", False) in bridge_log, f"bridge never restored the window: {bridge_log}"
assert w.isVisible(), "window left hidden after screen(screenshot)"

# 4. system_control + a read claim: `analyze` hides the GUI the same way and
#    writes its own PNG, but the only claim it must substantiate is "I looked".
#    Its effect class says non-read, so the evidence has to come from the action
#    table; if it does not, this reply is rejected and the turn calls an honest
#    agent a fabricator. Removing ("screen", "analyze") from
#    verification_adapter.DOMAIN_ACTION_EVIDENCE makes this leg fail.
bridge_log.clear()
real_vision = agent.describe_image
agent.describe_image = lambda text: "stub vision: a desktop with windows"
try:
    steps = drive(
        "Look at my screen and tell me what the window says",
        {"tool": "screen", "action": "analyze",
         "input": "Nonexistent Window Zzz|What does the window say?"},
        finish={"tool": "done",
                "input": "Done - I checked the screen and it shows a desktop "
                         "with windows."})
finally:
    agent.describe_image = real_vision
shot = assert_dispatched(steps, "analyze", "VISION:")
assert ("hide", True) in bridge_log, f"analyze never hid the window: {bridge_log}"
assert ("show", False) in bridge_log, f"analyze never restored the window: {bridge_log}"
assert_accepted(steps, "screen(analyze)")
assert w.isVisible(), "window left hidden after screen(analyze)"

os_control.set_gui_visibility_handlers(_real_hide, _real_show)
pump(10)
assert w.isVisible(), "window not visible at the end of the smoke"
print("\nGUI screen-cluster smoke passed. bridge:", bridge_log)
