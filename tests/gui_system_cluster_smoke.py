"""Manual GUI smoke for the `system` cluster (roadmap Phase 1 step 5 gate).

Runs nine system-cluster requests through AgentWindow._start_agent_turn with the
real dispatcher, the real verification adapter and the real machine. Only the
planner is stubbed: a live call would make this smoke measure the model instead
of the plumbing, and the cluster's dispatch is what changed. Nothing here costs a
provider call — every turn ends with a scripted `done`.

The legs are the properties this collapse could silently lose: an unlisted action
running no handler, the polling read keeping its carrier, a retired spelling
reaching the cluster it now belongs to, a write whose effect the machine can
confirm and undo, the undo returning the mixer to the state it observed rather
than to a remembered number, and the §7.3 power gate surviving both the dispatcher
and the approval relay. The two power legs stub `subprocess.Popen` deliberately:
the smoke must be able to prove the gate fired without being able to shut the PC off
if it did not.

The volume and notify legs assert evidence *acceptance*, which they did not until
§14 item 15 was ruled on 2026-12-02: a mixer level and a toast leave no artifact the
goal verifier can replay, so a successful call and its own return string are now the
evidence and an honest report is not punished for the missing file. Before that
change these two legs pinned the opposite — `_actions_for` returned `frozenset()`
for `set_volume` and `notify` at `d46e5d3`, so a completion claim about them was
rejected as unprovable. The fabrication guards are untouched: with no call behind the
sentence, or with an `ERROR:` return string, the same claims are still refused.

Run directly: python tests/gui_system_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import os
import sys
import time
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import kali_bus  # noqa: E402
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
assert agent.PYCAW_AVAILABLE, "pycaw is required for the volume leg to be real"
assert agent.WINOTIFY_AVAILABLE, "winotify is required for the notify leg to be real"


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
    """The loop logs `Action: system[volume](45)`, so the head names the act."""
    lines = [line for line in steps if f"Action: {head}(" in line]
    assert len(lines) == 1, f"expected one {head} call: {steps}"
    result = lines[0].split("Result:", 1)[-1]
    assert needle in result, f"{head} did not run: {result[:300]}"
    return result


def assert_accepted(steps, note):
    """The verification engine must believe the claim; a retry line means it did not."""
    rejected = [line for line in steps if "verification engine" in line]
    assert not rejected, f"verification rejected the claim for {note}: {rejected}"


def call(action, text=""):
    return {"tool": "system", "action": action, "input": text}


# 1. Fail closed: an action the cluster does not know runs no handler at all.
steps = drive("Report the system frobnication level", call("frobnicate", "x"))
refused = assert_dispatched(steps, "system[frobnicate]", "ERROR:")
assert "unknown system action" in refused or "Invalid input" in refused, refused[:300]

# 2. read_only + the polling carrier: the status read returns live numbers.
steps = drive("How is the machine doing right now?", call("status"))
status = assert_dispatched(steps, "system[status]", "CPU:")
assert "Battery:" in status, status[:300]
assert_accepted(steps, "system(status)")

# 3. The retired spelling reaches the cluster and keeps its own name on the line.
steps = drive("What is the date and time?", {"tool": "current_time", "input": ""})
line = [l for l in steps if "Action: current_time[" in l]
assert len(line) == 1, f"no retired step line: {steps}"
assert "current_time[time](" in line[0], line[0][:200]
assert "December" in line[0].split("Result:", 1)[-1], line[0][:200]
assert_accepted(steps, "current_time -> system(time)")

# 4. system_control write, measured on the machine and restored. Since the
#    §14 item 15 ruling the verifier accepts the handler's own return string for
#    a mixer level, so this leg asserts acceptance of the honest report.
vol = agent._get_volume_interface()
before_level, before_mute = vol.GetMasterVolumeLevelScalar(), vol.GetMute()
try:
    steps = drive("Set my volume to 40 percent",
                  call("volume", "40"),
                  finish={"tool": "done",
                          "input": "Done - I changed your volume to 40%."})
    assert_dispatched(steps, "system[volume]", "Volume set to 40%.")
    pump(10)
    assert abs(vol.GetMasterVolumeLevelScalar() - 0.40) < 0.01, "volume did not move"
    assert_accepted(steps, "system(volume)")
    cluster = verification_adapter._actions_for(
        "system", {"action": "volume", "input": "40"})
    assert cluster == verification_adapter._actions_for("set_volume", "40") \
        == {"edit"}
finally:
    vol.SetMasterVolumeLevelScalar(before_level, None)
    vol.SetMute(int(before_mute), None)
pump(10)
assert abs(vol.GetMasterVolumeLevelScalar() - before_level) < 0.01, "volume not restored"
assert vol.GetMute() == before_mute, "mute state not restored"

# 4b. The undo act, measured on the mixer rather than in a record: the dispatcher
#     moves the volume, then `undo_volume` returns it to what was observed before
#     that move. The evidence row is what lets the honest report through the engine,
#     so this leg asserts acceptance as well as the physical effect.
undo_baseline = (vol.GetMasterVolumeLevelScalar(), vol.GetMute())
try:
    steps = drive("Set my volume to 55 percent",
                  call("volume", "55"),
                  finish={"tool": "done",
                          "input": "Done - I changed your volume to 55%."})
    assert_dispatched(steps, "system[volume]", "Volume set to 55%.")
    pump(10)
    assert abs(vol.GetMasterVolumeLevelScalar() - 0.55) < 0.01, "volume did not move"
    steps = drive("Undo that volume change",
                  call("undo_volume"),
                  finish={"tool": "done",
                          "input": "Done - I restored your previous volume."})
    assert_dispatched(steps, "system[undo_volume]",
                      "Restored the previous volume and mute settings.")
    pump(10)
    assert abs(vol.GetMasterVolumeLevelScalar() - undo_baseline[0]) < 0.01, (
        f"undo did not return the mixer: {vol.GetMasterVolumeLevelScalar()}")
    assert vol.GetMute() == undo_baseline[1], "undo did not restore the mute state"
    assert_accepted(steps, "system(undo_volume)")
    assert verification_adapter._actions_for(
        "system", {"action": "undo_volume", "input": ""}) == {"restore", "edit"}
finally:
    vol.SetMasterVolumeLevelScalar(undo_baseline[0], None)
    vol.SetMute(int(undo_baseline[1]), None)
pump(10)

# 5. A text-taking action whose argument the handler actually parses. A toast
#    leaves no artifact, so `notify` now evidences `send` from its own return
#    string and the leg asserts acceptance rather than the old parity.
steps = drive("Tell me the system cluster smoke ran",
              call("notify", "Kestrel smoke|system cluster GUI smoke"),
              finish={"tool": "done",
                      "input": "Done - I sent you a notification about the smoke."})
assert_dispatched(steps, "system[notify]", "Notification sent")
assert_accepted(steps, "system(notify)")
assert verification_adapter._actions_for(
    "system", {"action": "notify", "input": "Kestrel smoke|x"}) == \
    verification_adapter._actions_for(
        "notify", "Kestrel smoke|system cluster GUI smoke") == {"send", "publish"}

# 6. The §7.3 gate through the cluster: a model-written token is refused before
#    the executor is reachable, so the PC cannot be signalled by this leg.
with mock.patch.object(agent.subprocess, "Popen",
                       side_effect=AssertionError("the PC was signalled")):
    steps = drive("Shut down the PC", call("shutdown", "confirm"))
refused = assert_dispatched(steps, "system[shutdown]", "ERROR:")
assert "not user approval" in refused, refused[:300]
assert "system" in refused, f"refusal does not teach the cluster: {refused[:300]}"

# 7. An approved power action asks once, is labelled as system work, and reaches
#    the executor exactly once. Popen stays stubbed: the smoke proves the path by
#    recording the command line, never by powering the machine off.
window_listener = kali_bus._listener
seen_plans = []


def approve(plan, timeout):
    seen_plans.append(plan)
    return True


kali_bus.register(approve)
try:
    with mock.patch.object(agent.subprocess, "Popen",
                           return_value=None) as popen:
        steps = drive("Shut down the PC",
                      call("shutdown"),
                      finish={"tool": "done",
                              "input": "Done - I stopped the machine, it goes "
                                       "down in 10 seconds."})
finally:
    kali_bus.register(window_listener)
assert_dispatched(steps, "system[shutdown]", "Shutting down in 10 seconds.")
assert popen.call_count == 1, f"executor ran {popen.call_count} times"
assert "/s" in popen.call_args[0][0], popen.call_args
assert len(seen_plans) == 1, f"expected one approval request: {seen_plans}"
assert seen_plans[0]["kind"] == "system", seen_plans[0]
assert_accepted(steps, "system(shutdown)")

pump(10)
assert w.isVisible(), "window not visible at the end of the smoke"
print("\nGUI system-cluster smoke passed. approvals:", seen_plans)
