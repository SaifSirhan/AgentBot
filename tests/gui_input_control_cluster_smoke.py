"""Manual GUI smoke for the `input_control` cluster (roadmap Phase 1 step 6 gate).

Drives all seven acts through the real dispatcher, the real OS-control layer and the
real verification adapter, and reads the outcome off the desktop rather than off the
handler's sentence: a click is confirmed by a Tk binding firing, a type by the text a
widget holds afterwards, a pixel read by a colour this script painted, a macro replay by
the substituted token appearing in the entry. A handler that lies about its own work
cannot pass any of those legs.

Only the planner is stubbed. Nothing here costs a provider call: every turn ends with a
scripted `done`, and the transport under both paid boundaries raises instead of dialing
out, so a stub miss fails loudly rather than spending a call while still printing green.

Two windows are used, and this process owns both. The Tk sentinel is where clicking,
typing, pixel reads and macro replay land. The UIA legs need a widget tree that
pywinauto can actually see, so they run against a PowerShell WinForms fixture — the same
shape `tests/test_uia_control.py` uses, including the title change that proves a click
landed. Nothing here targets a window the user opened.

The legs also pin the two things this collapse changes on purpose: `read_pixel` now
reaches its evidence through the action table instead of the legacy read-only list, and
`save_macro` / `play_macro` carry verifier rows bound by identity. The `variables`
mapping is the one sibling field a cluster payload may carry, so the macro legs prove it
travels under both spellings.

Run directly: python tests/gui_input_control_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import macro_engine  # noqa: E402
import prompt_router  # noqa: E402
import uia_control  # noqa: E402
import verification_adapter  # noqa: E402

app = QApplication([])
w = g.AgentWindow()
w.show()
_tk = {"root": None}
_powershell = {"proc": None, "script": None}
_macro_name = "kestrel_ic_smoke_" + uuid.uuid4().hex[:6]

SENTINEL = "KESTREL INPUT SMOKE 4C09"
UIA_TITLE = "KESTREL UIA SMOKE " + uuid.uuid4().hex[:6]
UIA_INPUT = "Smoke Input"
UIA_BUTTON = "Smoke Button"
PAINTED = "#FF3366"
results = []
code = 1


def pump(times=10, pause=0.01):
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
    "pygetwindow is required for the coordinate legs to be real")
assert getattr(uia_control, "PYWINAUTO_AVAILABLE", False), (
    "pywinauto is required for the UIA legs to be real")

import pygetwindow as gw  # noqa: E402
import tkinter as tk  # noqa: E402

import pyautogui  # noqa: E402


def check(label, got, want):
    ok = got == want
    results.append((label, ok, got))
    print("%-52s %s  got=%r" % (label, "PASS" if ok else "FAIL", got))


def call(action, text=None):
    payload = {"tool": "input_control", "action": action}
    if text is not None:
        payload["input"] = text
    return payload


def geometry(title):
    wins = [win for win in gw.getAllWindows() if win.title == title]
    if not wins:
        return None
    win = wins[0]
    return win.left, win.top, win.width, win.height


def wait_geometry(title, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        box = geometry(title)
        if box and box[2] > 40 and box[3] > 40:
            return box
        pump(5)
        time.sleep(0.25)
    return None


# --- the Tk sentinel: a click counter, a painted patch, an entry ------------------
CLICKS = {"n": 0}
SUBMITS = {"n": 0}
TOKEN = "NARUTO-" + uuid.uuid4().hex[:5]


def spawn_sentinel():
    root = _tk["root"] = tk.Tk(className="kestrelicsmoke")
    root.wm_title(SENTINEL)
    root.geometry("420x300+220+200")
    root.attributes("-topmost", True)
    canvas = tk.Canvas(root, width=420, height=190, bg="white")
    canvas.pack()
    # The painted patch is what read_pixel is checked against: a colour this script
    # chose, sitting at a coordinate it can compute, so the reply is falsifiable.
    canvas.create_rectangle(40, 40, 120, 100, fill=PAINTED, width=0)
    canvas.bind("<Button-1>", lambda _e: CLICKS.update(n=CLICKS["n"] + 1))
    entry = tk.Entry(root, width=40)
    entry.pack(pady=12)
    entry.bind("<Return>", lambda _e: SUBMITS.update(n=SUBMITS["n"] + 1))
    root.update_idletasks()
    root.update()
    return root, canvas, entry


def canvas_point(widget, cx, cy):
    """Screen coordinates of a canvas-relative point."""
    return (widget.winfo_rootx() + cx, widget.winfo_rooty() + cy)


# --- the WinForms fixture for the UIA legs --------------------------------------
UIA_SCRIPT = """
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object System.Windows.Forms.Form
$form.Text = "{title}"
$form.Width = 460
$form.Height = 200
$form.StartPosition = "CenterScreen"
$form.TopMost = $true
$inputBox = New-Object System.Windows.Forms.TextBox
$inputBox.Name = "smokeInput"
$inputBox.AccessibleName = "{input}"
$inputBox.Width = 400
$inputBox.Top = 20
$form.Controls.Add($inputBox)
$button = New-Object System.Windows.Forms.Button
$button.Name = "smokeButton"
$button.AccessibleName = "{button}"
$button.Text = "Press"
$button.Width = 120
$button.Top = 70
$button.Add_Click({{ $form.Text = "{pressed}" }})
$form.Controls.Add($button)
[System.Windows.Forms.Application]::Run($form)
"""
PRESSED = UIA_TITLE + " PRESSED"


def spawn_uia_fixture():
    script = UIA_SCRIPT.format(title=UIA_TITLE, input=UIA_INPUT,
                               button=UIA_BUTTON, pressed=PRESSED)
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".ps1", delete=False, encoding="utf-8")
    handle.write(script)
    handle.close()
    _powershell["script"] = Path(handle.name)
    _powershell["proc"] = subprocess.Popen([
        "powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
        "-WindowStyle", "Hidden", "-File", str(_powershell["script"]),
    ])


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
    raise AssertionError("an input_control smoke leg reached the provider transport")


agent._autonomous_native_reply = _stub_native_reply
real_transport = agent._call_deepseek_native
agent._call_deepseek_native = _no_transport


def drive(request, action, timeout=120, finish=None):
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
    lines = [line for line in steps if line.startswith(f"Action: {head}(")]
    return lines[0].split("Result:", 1)[-1].strip() if len(lines) == 1 else None


def wait_for(predicate, timeout=4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        pump(5)
        time.sleep(0.1)
    return predicate()


try:
    root, canvas, entry = spawn_sentinel()
    spawn_uia_fixture()
    pump(20)
    time.sleep(1.0)

    # 1. A click lands where it was aimed. The binding is the witness, not the
    #    handler's own sentence.
    check("sentinel_is_on_screen", wait_geometry(SENTINEL) is not None, True)
    pyautogui.moveTo(5, 5)
    cx, cy = canvas_point(canvas, 200, 150)
    out = agent.execute_tool(call("click", f"{cx},{cy}"))
    check("click_reports_the_coordinate", out.startswith(f"Clicked ({cx}, {cy})"), True)
    check("click_reached_the_sentinel",
          wait_for(lambda: CLICKS["n"] >= 1), True)
    clicks_after_new = CLICKS["n"]

    # 2. The retired spelling reaches the same handler through the alias.
    out = agent.execute_tool({"tool": "click_coordinates", "input": f"{cx},{cy}"})
    check("retired_click_reports_the_coordinate",
          out.startswith(f"Clicked ({cx}, {cy})"), True)
    check("retired_click_reached_the_same_binding",
          wait_for(lambda: CLICKS["n"] > clicks_after_new), True)

    # 3. `read_pixel` reads the colour this script painted, under both spellings.
    px, py = canvas_point(canvas, 80, 70)
    out = agent.execute_tool(call("read_pixel", f"{px},{py}"))
    check("read_pixel_returns_the_painted_hex", out.startswith(PAINTED.upper()), True)
    out_old = agent.execute_tool({"tool": "get_pixel_color", "input": f"{px},{py}"})
    check("retired_pixel_read_agrees", out_old, out)

    # 4. Typing goes to the focused widget, and `{enter}` submits.
    entry.focus_force()
    root.update()
    time.sleep(0.4)
    out = agent.execute_tool(call("type", f"ic{TOKEN}{{enter}}"))
    check("type_reports_characters", out.startswith("Typed "), True)
    check("type_wrote_into_the_entry",
          wait_for(lambda: TOKEN in entry.get()), True)
    check("enter_submitted", wait_for(lambda: SUBMITS["n"] >= 1), True)
    check("retired_type_writes_too",
          agent.execute_tool({"tool": "type_text", "input": "x"}).startswith("Typed "),
          True)

    # 5. The UIA pair, against the widget tree pywinauto can see.
    check("uia_fixture_is_up", wait_geometry(UIA_TITLE) is not None, True)
    out = agent.execute_tool(call("uia_type", f"{UIA_TITLE}|{UIA_INPUT}|uia-abc"))
    check("uia_type_reports_characters", out.startswith("Typed 7 characters"), True)
    window = uia_control.get_app_window(UIA_TITLE)
    element = uia_control.find_element(window, UIA_INPUT)
    try:
        value = element.get_value()
    except Exception:
        value = element.window_text()
    check("uia_type_wrote_text_that_reads_back", "uia-abc" in value, True)
    out = agent.execute_tool(call("uia_click", f"{UIA_TITLE}|{UIA_BUTTON}"))
    check("uia_click_reports_the_element", out == f"Clicked '{UIA_BUTTON}'.", True)
    check("uia_click_changed_the_form_title",
          wait_for(lambda: PRESSED in [t for t in gw.getAllTitles() if t.strip()],
                   timeout=6.0), True)
    out_retired = agent.execute_tool({"tool": "uia_click",
                                      "input": f"{PRESSED}|{UIA_BUTTON}"})
    check("retired_uia_click_still_dispatches",
          out_retired == f"Clicked '{UIA_BUTTON}'.", True)

    # 6. A macro saved through the cluster replays with its variable substituted.
    steps = [{"action": "click", "x": cx, "y": cy},
             {"action": "type", "text": "M{{TITLE}}"}]
    out = agent.execute_tool(call("save_macro", f"{_macro_name}|{json.dumps(steps)}"))
    check("save_macro_names_the_variable",
          f"Saved macro '{_macro_name}' (2 steps; variables: TITLE)" in out, True)
    entry.delete(0, tk.END)
    entry.focus_force()
    root.update()
    time.sleep(0.4)
    clicks_before_play = CLICKS["n"]
    out = agent.execute_tool({"tool": "input_control", "action": "play_macro",
                              "input": _macro_name, "variables": {"TITLE": TOKEN}})
    check("play_macro_reports_the_steps_it_ran",
          out == f"Played macro '{_macro_name}' (2 steps).", True)
    check("play_macro_clicked_through_the_cluster",
          wait_for(lambda: CLICKS["n"] > clicks_before_play), True)
    check("play_macro_substituted_the_variable",
          wait_for(lambda: f"M{TOKEN}" in entry.get()), True)

    # 7. The same replay through the retired flat spelling, which is the shape the
    #    manual documented before the collapse.
    entry.delete(0, tk.END)
    entry.focus_force()
    root.update()
    time.sleep(0.4)
    out = agent.execute_tool({"tool": "play_macro", "input": _macro_name,
                              "variables": {"TITLE": TOKEN}})
    check("retired_flat_call_kept_its_variables",
          wait_for(lambda: f"M{TOKEN}" in entry.get()), True)

    # 8. An action the enum never listed runs nothing.
    before = (CLICKS["n"], entry.get())
    bad = agent.execute_tool(call("drag", f"{cx},{cy} | {SENTINEL}"))
    check("unknown_action_refused", bad.startswith("ERROR:"), True)
    check("unknown_action_moved_nothing",
          (CLICKS["n"], entry.get()) == before, True)

    # 9. A real turn logs the cluster step head, not a retired tool name.
    entry.delete(0, tk.END)
    entry.focus_force()
    root.update()
    time.sleep(0.4)
    steps = drive(
        f"type {TOKEN} into the window called {SENTINEL}",
        call("type", TOKEN),
        finish={"tool": "done", "input": f"Typed {TOKEN} characters."})
    check("turn_logged_the_cluster_step_head",
          step_line(steps, "input_control[type]") is not None, True)
    check("turn_logged_no_retired_step_head",
          any(line.startswith("Action: type_text[") for line in steps), False)
    check("turn_took_only_the_scripted_planner_rounds", planner_calls, [2])
    check("turn_text_reached_the_entry",
          wait_for(lambda: TOKEN in entry.get()), True)

    # 10. Verifier parity for the rows this collapse moves.
    check("macro_acts_carry_evidence",
          [bool(verification_adapter._actions_for("input_control",
                                                 {"action": act, "input": "m"}))
           for act in ("save_macro", "play_macro")], [True, True])
    check("input_acts_carry_no_evidence",
          [sorted(verification_adapter._actions_for("input_control",
                                                    {"action": act, "input": "1,2"}))
           for act in ("click", "type", "uia_click", "uia_type")],
          [[], [], [], []])
    check("read_pixel_is_read_only_under_both_spellings",
          [verification_adapter.tool_is_read_only("input_control",
                                                  call("read_pixel", "1,2")),
           verification_adapter.tool_is_read_only("get_pixel_color", "1,2")],
          [True, True])
    check("click_is_not_read_only_under_either_spelling",
          [verification_adapter.tool_is_read_only("input_control", call("click", "1,2")),
           verification_adapter.tool_is_read_only("click_coordinates", "1,2")],
          [False, False])

    check("transport_floor_held_to_the_end",
          agent._call_deepseek_native is _no_transport, True)

    print("\n%d/%d legs passed" % (sum(1 for _, ok, _ in results if ok),
                                   len(results)))
    print("provider-side counters: llm_direct=%d autonomous=%d" %
          (len(llm_calls), len(native_calls)))
    for label, ok, got in results:
        if not ok:
            print("  FAILED:", label, "got=", repr(got)[:160])
    code = 0 if all(ok for _, ok, _ in results) else 1
finally:
    agent.ask_llm_direct = real_llm
    agent._autonomous_native_reply = real_native
    agent._call_deepseek_native = real_transport
    macro_engine.macro_path(_macro_name).unlink(missing_ok=True)
    if _powershell["proc"] is not None:
        try:
            _powershell["proc"].terminate()
            _powershell["proc"].wait(timeout=5)
        except Exception:
            pass
    if _powershell["script"] is not None:
        _powershell["script"].unlink(missing_ok=True)
    if _tk["root"] is not None:
        try:
            _tk["root"].destroy()
        except Exception:
            pass
        _tk["root"] = None
        time.sleep(0.4)
    print("sentinel window gone:", SENTINEL not in [t for t in gw.getAllTitles() if t.strip()])
    print("uia window gone:", PRESSED not in [t for t in gw.getAllTitles() if t.strip()])
    print("macro file gone:", not macro_engine.macro_path(_macro_name).exists())

sys.exit(code)
