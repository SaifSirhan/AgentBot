"""Manual GUI smoke for the `memory` cluster (roadmap Phase 1 step 6, third cluster).

Runs nine memory-cluster requests through AgentWindow._start_agent_turn with the real
dispatcher, the real verification adapter and the real fact store. Three things are
stubbed, each for a stated reason:

* `agent.get_valid_action` is scripted, exactly as the `web` and `files` smokes scripted
  it. The planner is a model call, so leaving it live would spend provider credit and
  measure the model instead of the plumbing. `agent.ask_llm_direct` is replaced by a
  recorder as well, and the final assertion counts it at zero: no memory action reaches
  a model, so "no provider spend" is measured, not claimed.
* `LOCALAPPDATA` points at a temporary directory before `agent` is imported. The facts,
  the RAG index and `agent_name.json` all resolve through `config.memory_dir()`, so the
  run writes a real store without touching the user's. `AGENT_NAME_FILE` is bound at
  import, which is why the patch is above the import and not inside a `with`.
* `rag_tool.index_documents` seeds one document for the search legs. Indexing is not a
  tool the collapse exposes (`rag_index` was never in VALID_TOOLS), so the smoke calls
  the library to create the precondition and leaves `memory[search]` as the thing under
  test: it runs the real handler over the real index.

The legs are the properties this collapse could silently lose: an unlisted action
running no handler, the write actions keeping their verbs, the flat provenance object a
retired name passed as its whole input still validating, both read spellings reaching
the same handler with the same evidence, the rename surviving the envelope, and the
self-evidence row being what makes an honest "I saved that" pass.

Run directly: python tests/gui_memory_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

STORE = tempfile.mkdtemp(prefix="kestrel_memory_smoke_")
os.environ["LOCALAPPDATA"] = STORE

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import memory  # noqa: E402
import rag_tool  # noqa: E402
import verification_adapter  # noqa: E402

assert str(agent.AGENT_NAME_FILE).startswith(STORE), agent.AGENT_NAME_FILE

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
    """The loop logs `Action: memory[search](q)`, so the head names the act."""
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
    return {"tool": "memory", "action": action, "input": text}


def facts():
    return [r["content"] for r in memory.list_memories(include_all=True)]


# 1. Fail closed: an action the cluster does not know runs no handler at all, and the
#    enum the schema echoes is what teaches the model a legal action.
steps = drive("Frobnicate my memory", call("frobnicate", "x"))
refused = assert_dispatched(steps, "memory[frobnicate]", "ERROR:")
assert "Invalid input for memory" in refused, refused[:300]
for verb in ('"remember"', '"forget"', '"search"', '"name"', '"brains"'):
    assert verb in refused, f"{verb} missing from the echoed enum: {refused[:400]}"

# 2. A write through the cluster lands in the store and evidences its own verb. The
#    finish line claims the act in the user's words, so the verifier has something to
#    check; a neutral sentence would make the acceptance vacuous.
storable = "My sister teaches at UiTM Shah Alam"
SAVE_CLAIM = {"tool": "done", "input": "Done - I saved that fact."}
steps = drive("Remember that my sister teaches at UiTM", call("remember", storable),
              finish=SAVE_CLAIM)
assert_dispatched(steps, "memory[remember]", "Remembered")
assert storable in facts(), facts()
assert verification_adapter._actions_for("memory", call("remember", storable)) == {"save"}
assert_accepted(steps, "memory(remember)")

# 3. The retired spelling that passed a structured object as its whole input. `remember`
#    took {fact, source} before the collapse and a cluster gives one `input` field to
#    five actions, so the object must survive re-nesting instead of spreading across the
#    envelope, where additionalProperties rejects it.
web_fact = {"fact": "Gold orb alerts use EMA 50", "source": "web"}
steps = drive("Save that web fact with remember",
              {"tool": "remember", "input": web_fact}, finish=SAVE_CLAIM)
assert_dispatched(steps, "remember[remember]", "Remembered")
assert "Invalid input" not in str(steps), "the flat provenance object was rejected"
record = [r for r in memory.list_memories(include_all=True)
          if r["content"] == web_fact["fact"]]
assert record and record[-1]["source"] == "web", record
assert verification_adapter._actions_for("remember", web_fact) == {"save"}
assert_accepted(steps, "remember -> memory(remember)")

# 4. A read over the real index: seed one document through the library, then let the
#    cluster's search handler find it. `index_documents` loads the index in-process, so
#    the leg below is warm and prints a fraction of a second; the cold load is not what
#    this smoke measures, and the timing line is there to show it was not skipped.
doc = Path(STORE) / "notes" / "orb_rules.md"
doc.parent.mkdir(parents=True, exist_ok=True)
doc.write_text("The gold orb alert fires when price closes above the EMA 50 orb.\n",
               encoding="utf-8")
seeded = rag_tool.index_documents(str(doc))
assert "Error" not in seeded, seeded[:200]
t0 = time.time()
steps = drive("Search my notes for the orb rule", call("search", "gold orb ema"))
searched = assert_dispatched(steps, "memory[search]", "From:")
print(f"    search after that in-process load: {time.time() - t0:.1f} s")
assert "orb" in searched.lower(), searched[:300]
assert verification_adapter._actions_for("memory", call("search", "gold orb ema")) == {"read"}

# 5. The retired read spelling reaches the same handler and keeps its own name on the
#    step line, which is what the HUD's reading pose is keyed on.
steps = drive("Find the orb rule with rag_search", {"tool": "rag_search", "input": "gold orb ema"})
line = [l for l in steps if "Action: rag_search[" in l]
assert len(line) == 1, f"no retired step line: {steps}"
assert "rag_search[search](" in line[0], line[0][:200]
retired = line[0].split("Result:", 1)[-1]
assert "From:" in retired, retired[:300]
assert retired.strip() == searched.strip(), "the two spellings returned different results"
assert verification_adapter._actions_for("rag_search", "gold orb ema") == {"read"}

# 6. The rename is a write with a file behind it, and its verbs come from the row.
steps = drive("Call yourself Bender from now on", call("name", "Bender"),
              finish={"tool": "done", "input": "Done - I renamed myself."})
assert_dispatched(steps, "memory[name]", "Bender")
assert json.loads(Path(agent.AGENT_NAME_FILE).read_text(encoding="utf-8"))["name"] == "Bender"
assert verification_adapter._actions_for("memory", call("name", "Bender")) == {"edit", "rename"}
assert_accepted(steps, "memory(name)")

# 7. The read that evidenced nothing at all before the collapse. The judgement here is
#    the dispatch plus the evidence set; a read has no artifact claim to test.
steps = drive("List which brains are available", call("brains"))
assert_dispatched(steps, "memory[brains]", "Brain status")
assert verification_adapter._actions_for("memory", call("brains")) == {"read"}
assert verification_adapter._actions_for("list_brains", "") == {"read"}

# 8. A delete that really deletes, so the pair is not just a verb on paper.
steps = drive("Forget that my sister teaches at UiTM", call("forget", storable),
              finish={"tool": "done", "input": "Done - I forgot that fact."})
assert_dispatched(steps, "memory[forget]", "Forgot")
assert storable not in facts(), facts()
assert verification_adapter._actions_for("memory", call("forget", storable)) == {"delete"}
assert_accepted(steps, "memory(forget)")

# 9. Negative control: with the row deleted, the same honest sentence leg 2 used is
#    refused. Leg 2's acceptance therefore rests on the row, not on the verb the matcher
#    reads, and no fallback rescues it: `memory` is declared a write, so the read-only
#    path cannot supply evidence for it either.
key = ("memory", "remember")
row = verification_adapter.DOMAIN_ACTION_EVIDENCE.pop(key)
try:
    again = "The kettle boiler is on a smart plug"
    steps = drive("Remember the kettle is on a smart plug", call("remember", again),
                  finish=SAVE_CLAIM)
    assert_dispatched(steps, "memory[remember]", "Remembered")
    assert again in facts(), facts()
    assert verification_adapter._actions_for("memory", call("remember", again)) == frozenset()
    assert_rejected(steps, "memory(remember) with its evidence row removed")
finally:
    verification_adapter.DOMAIN_ACTION_EVIDENCE[key] = row
assert verification_adapter.DOMAIN_ACTION_EVIDENCE[key] is row

assert not llm_calls, f"expected no model calls, got {len(llm_calls)}"
print("\nOK: 9 memory-cluster legs, one seeded index, no provider spend.")
print(f"    store: {STORE}")

agent.ask_llm_direct = real_llm
