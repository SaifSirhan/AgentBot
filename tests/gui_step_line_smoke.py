"""Manual GUI smoke for the annotated step line (spec §14 item 14 gate).

Four turns run through AgentWindow._start_agent_turn with the real dispatcher,
the real verification adapter, the real disk and the real pet widget. Only the
planner is stubbed, so nothing here costs a provider call: the contract under
test is how a turn is *recorded and displayed*, not what the model chose.

The legs are the four surfaces that read an `Action:` head: the live step list
the task workspace shows, the collapsed activity chip, the pet's reading pose,
and the reply extraction that locates the answer by the literal
`Action: chat(` prefix.

Run directly: python tests/gui_step_line_smoke.py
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
from unittest import mock  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402


def _no_provider(*_args, **_kwargs):
    raise AssertionError("the smoke reached a transport; the planner must be stubbed")


# Enforced, not assumed: every text and native transport raises for the whole
# file, so a leg that starts costing a provider call fails here instead of
# quietly spending one.
agent._dispatch_provider = _no_provider
agent._call_deepseek_native = _no_provider

app = QApplication([])
w = g.AgentWindow()
w.show()


def pump(times=10, pause=0.01):
    for _ in range(times):
        app.processEvents()
        time.sleep(pause)


pump(30)
assert w.isVisible(), "window never showed"

WORK = ROOT / "scratch" / "gui_step_line_smoke"
SENTINEL = "KESTREL-STEP-LINE-SMOKE-7F22"
if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)


def drive(request, action, finish=None, timeout=240):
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
        while w._processing and time.time() < deadline:
            pump(5)
    finally:
        agent.get_valid_action = real_planner
    assert not w._processing, f"turn did not finish: {request}"
    assert seen["n"] >= 1, "the loop never asked for an action"
    steps = list(w._live_steps)
    print(f"\n--- {request}")
    for line in steps:
        print("   ", line[:160])
    return steps


def surfaces(steps):
    """What the user would see: the chip text and the pose the transcript buys."""
    chip = g.activity_summary(steps)
    w._processing = True
    w._recording = False
    w._continuous_listening = False
    with mock.patch.object(g, "_tts_is_speaking", return_value=False):
        w.set_status("Thinking…", busy=True)
        pose = w.owl_stage.pet.pet_state
        w._processing = False
    print(f"    chip={chip!r} pose={pose!r}")
    return chip, pose


def only_action_line(steps, needle):
    lines = [line for line in steps if needle in line]
    assert len(lines) == 1, f"expected one {needle!r} line: {steps}"
    return lines[0]


# 1. A cluster read: the head says which act ran, and the read still buys the book.
target = WORK / "note.txt"
target.write_text(f"header\n{SENTINEL}\nfooter\n", encoding="utf-8")
steps = drive(f"Show me the contents of {target}",
              {"tool": "files", "action": "read", "input": str(target)})
line = only_action_line(steps, "Action: files[")
assert line.startswith(f"Action: files[read]({target}) -> Result: "), line[:200]
assert SENTINEL in line, f"the read did not return the file: {line[:200]}"
chip, pose = surfaces(steps)
assert chip == "used files[read]  ·  1 step", chip
assert pose == "reading", pose

# 2. A cluster write on the same tool name must not read as a read.
created = WORK / "memo.txt"
steps = drive(
    "Save a note saying HELLO-SMOKE into my scratch folder",
    {"tool": "files", "action": "write", "input": f"{created}|HELLO-SMOKE"},
    finish={"tool": "done", "input": f"Done - I saved the file {created}."})
line = only_action_line(steps, "Action: files[")
assert line.startswith(f"Action: files[write]({created}|HELLO-SMOKE) -> Result: "), line[:200]
assert created.exists() and created.read_text(encoding="utf-8") == "HELLO-SMOKE"
chip, pose = surfaces(steps)
assert chip == "used files[write]  ·  1 step", chip
assert pose == "thinking", pose

# 3. A retired spelling keeps the name the model wrote and gains the alias's action.
steps = drive(f"Read {target} again",
              {"tool": "read_file", "input": str(target)})
line = only_action_line(steps, "Action: read_file[")
assert line.startswith(f"Action: read_file[read]({target}) -> Result: "), line[:200]
assert SENTINEL in line, f"the alias did not read the file: {line[:200]}"
chip, pose = surfaces(steps)
assert chip == "used read_file[read]  ·  1 step", chip
assert pose == "reading", pose

# 4. A tool that is not a cluster keeps its old head, byte for byte. The carrier is
#    `whitelist`, re-picked on 2026-12-06 because this leg used to name `system_status`,
#    which has been `ALIASES["system_status"] == ("system", "status")` since the `system`
#    collapse — so its head is `system_status[status](` and the old prefix could never
#    match. A retired alias cannot carry this leg either: `step_head` gives every alias
#    the `name[action]` shape by design. `whitelist` is neither: no `ToolSpec`, no alias,
#    and not read-only, which is what keeps the `thinking` pose below meaningful.
#    Because `whitelist` carries no verifier row, this turn's `done` claim is rejected
#    and the extra `Action: chat(verification-blocked)` line below is expected: the
#    scripted sentence claims an operation nothing evidences. The leg reads the step
#    head and the chip, so the rejection changes neither.
steps = drive("Show me the autocorrect whitelist entries",
              {"tool": "whitelist", "input": "list"})
line = only_action_line(steps, "Action: whitelist(")
assert line.startswith("Action: whitelist(list) -> Result: "), line[:200]
assert "[" not in line.split(" -> ")[0], line[:200]
chip, pose = surfaces(steps)
assert chip == "used whitelist  ·  1 step", chip
assert pose == "thinking", pose

# 5. The reply is still found by the literal chat prefix, so the annotated head
#    did not hide the answer from any of the four prefix consumers.
assert any(l.startswith("Action: chat(") or l.startswith("Done: ")
           for l in steps), steps
reply_lines = [entry for entry in w.chat.chat_log if entry[0] == "agent"]
assert reply_lines, f"no reply reached the transcript: {w.chat.chat_log}"

shutil.rmtree(WORK, ignore_errors=True)
pump(10)
assert w.isVisible(), "window not visible at the end of the smoke"
print("\nGUI step-line smoke passed. last reply:", reply_lines[-1][1][:80])
