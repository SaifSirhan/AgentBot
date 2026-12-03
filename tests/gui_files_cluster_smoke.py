"""Manual GUI smoke for the `files` cluster (roadmap Phase 1 step 4 gate).

Runs eight files-cluster requests through AgentWindow._start_agent_turn with the
real dispatcher, the real verification adapter and the real disk. Only the
planner is stubbed: a live call would make this smoke measure the model instead
of the plumbing, and the cluster's own dispatch is what changed. Nothing here
costs a provider call — every turn ends with a scripted `done`.

The legs are the four properties the collapse could silently lose: an unlisted
action refusing to run, the two polling reads keeping their grace, a write
whose file the goal verifier can see, and the §7.3 approval gate surviving the
dispatcher (a preview that moves nothing, a denied execute that moves nothing,
and an approved execute that moves the file once).

Run directly: python tests/gui_files_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import os
import shutil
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

app = QApplication([])
w = g.AgentWindow()
w.show()


def pump(times=10, pause=0.01):
    for _ in range(times):
        app.processEvents()
        time.sleep(pause)


pump(30)
assert w.isVisible(), "window never showed"

# The smoke writes only inside scratch/, which it owns, and removes it at the
# end. `write_file` takes an absolute path so nothing lands in Downloads.
WORK = ROOT / "scratch" / "gui_files_smoke"
SENTINEL = "KESTREL-FILES-SMOKE-9C41"
if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)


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
    print(f"\n--- {request} ({action.get('action')})")
    for line in steps:
        print("   ", line[:160])
    return steps


def assert_dispatched(steps, action_name, needle):
    """Since `d46e5d3` the loop logs `Action: files[read](input)`, so the head
    itself names the act and no result text has to."""
    lines = [line for line in steps if f"Action: files[{action_name}](" in line]
    assert len(lines) == 1, f"expected one files call: {steps}"
    result = lines[0].split("Result:", 1)[-1]
    assert needle in result, f"files/{action_name} did not run: {result[:300]}"
    return result


def assert_accepted(steps, note):
    """The verification engine must believe the claim; a retry line means it did not."""
    rejected = [line for line in steps if "verification engine" in line]
    assert not rejected, f"verification rejected the claim for {note}: {rejected}"


def call(action, text):
    return {"tool": "files", "action": action, "input": text}


# 1. Fail closed: an action the cluster does not know runs no handler at all —
#    whether the schema enum or the dispatcher is what stops it.
steps = drive("Read the file listing for folder Zzz using the files action frobnicate",
              call("frobnicate", "anything"))
refused = assert_dispatched(steps, "frobnicate", "ERROR:")
assert "unknown files action" in refused or "Invalid input" in refused, refused[:300]

# 2. read_only: the sentinel's own text comes back through the cluster.
target = WORK / "note.txt"
target.write_text(f"header\n{SENTINEL}\nfooter\n", encoding="utf-8")
steps = drive(f"Show me the contents of {target}", call("read", str(target)))
assert_dispatched(steps, "read", SENTINEL)
assert_accepted(steps, "files(read)")

# 3. read_only + polling: a name search lists the file it finds.
steps = drive(f"List the txt files in {WORK}",
              call("find", f"{WORK}|txt"))
assert_dispatched(steps, "find", "note.txt")
assert_accepted(steps, "files(find)")

# 4. write: the action owes a file, and goal verification has to see that file.
created = WORK / "memo.txt"
steps = drive(
    "Save a note saying HELLO-SMOKE into my scratch folder",
    call("write", f"{created}|HELLO-SMOKE"),
    finish={"tool": "done", "input": f"Done - I saved the file {created}."})
assert_dispatched(steps, "write", "File written")
assert created.exists(), f"no file written by files(write): {created}"
assert created.read_text(encoding="utf-8") == "HELLO-SMOKE"
assert_accepted(steps, "files(write)")

# 5. write + an edit claim: `patch` evidences an edit, not a create.
steps = drive(
    "Replace HELLO-SMOKE with GOODBYE-SMOKE in my scratch memo",
    call("patch", f"{created}|||HELLO-SMOKE|||GOODBYE-SMOKE"),
    finish={"tool": "done", "input": f"Done - I edited the file {created}."})
assert_dispatched(steps, "patch", "Patched")
assert "GOODBYE-SMOKE" in created.read_text(encoding="utf-8")
assert_accepted(steps, "files(patch)")

# 6. The §7.3 gate, first half: a move without `execute` previews and touches
#    nothing, and the hint has to name the tool the model was actually shown.
src = WORK / "src"
dst = WORK / "dst"
src.mkdir()
moving = src / "package.txt"
moving.write_text("x", encoding="utf-8")
steps = drive(f"Preview moving the txt files from {src} to {dst}",
              call("move", f"{src}|txt|{dst}"))
preview = assert_dispatched(steps, "move", "PREVIEW")
assert moving.exists(), "a preview moved the file"
assert not dst.exists(), "a preview created the destination"
assert 'files(' in preview, f"preview hint does not name the cluster: {preview[:300]}"
assert "move_files(" not in preview, f"preview hint names a retired tool: {preview[:300]}"
assert "|execute" in preview and "|confirm" not in preview, preview[:300]

# 7. An execute with nobody to approve it moves nothing. The window installs its
#    own relay in __init__, and that relay blocks on a dialog this smoke cannot
#    answer, so the listener is detached for this leg: it models a headless
#    process, which is the case kali_bus was written to fail closed for. The
#    dialog itself is covered by tests/test_kali_gui_relay.py.
window_listener = kali_bus._listener
kali_bus.unregister()
try:
    steps = drive(f"Move the txt files from {src} to {dst} now",
                  call("move", f"{src}|txt|{dst}|execute"))
    assert_dispatched(steps, "move", "not approved")
    assert moving.exists(), "an unapproved move took the file"
finally:
    kali_bus.register(window_listener)

# 8. An approved execute reaches the raw executor once, and the plan the desktop
#    saw was labelled as file work rather than a Kali task.
seen_plans = []


def approve(plan, timeout):
    seen_plans.append(plan)
    return True


kali_bus.register(approve)
try:
    steps = drive(f"Move the txt files from {src} to {dst} now",
                  call("move", f"{src}|txt|{dst}|execute"),
                  finish={"tool": "done",
                          "input": f"Done - I moved the files to {dst}."})
finally:
    kali_bus.register(window_listener)
assert_dispatched(steps, "move", "Moved 1 file(s)")
assert len(seen_plans) == 1, f"expected one approval request: {seen_plans}"
assert seen_plans[0]["kind"] == "files", seen_plans[0]
assert not moving.exists(), "the approved move left the source file"
assert (dst / "package.txt").exists(), "the approved move did not place the file"
assert_accepted(steps, "files(move)")

shutil.rmtree(WORK, ignore_errors=True)
pump(10)
assert w.isVisible(), "window not visible at the end of the smoke"
print("\nGUI files-cluster smoke passed. approvals:", seen_plans)
