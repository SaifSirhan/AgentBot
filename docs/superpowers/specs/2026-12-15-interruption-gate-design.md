# The Interruption Gate — "A sense is only worth what it stops"

Date: 2026-12-15
Status: Built 2026-12-15 on the `interruption-gate` branch. Where this file and the build
disagree, the **As built (2026-12-15)** notes in §1, §2, §3, §4, §5, §6 and §7 are the
correction, and `docs/KESTREL_AUTONOMY_ROADMAP.md` §Phase 13 **Landed** is authoritative.
Scope: roadmap Phase 13's unbuilt half (the gate, its three carriers, the suppression
record, the `quiet`/`available` actions) + Phase 15's two honest limits (unattended goal
write authority, and a clock that only runs while the app runs). No paid eval run. No
Phase 16-18 work.

Rulings taken from the user during the design conversation, verbatim:

> When the gate decides something should not reach you right now, what happens to it?
> — **Hold it, deliver on return.**

> A goal check can fire at 3am when you're asleep and nobody is watching. What should it
> be allowed to touch? — **Per-goal write consent, default off.**

> How should standing goals survive the app being closed? — **Tray-resident plus
> start-at-logon.**

Non-negotiables added at approval:

1. The write-consent gate ships in this batch. An unattended goal must not be able to
   modify files without a consent flag only a human can set, and must be refused outright
   when nothing can ask a human.
2. The widened `presence` row is **measured** against the prompt payload guard, not
   estimated.
3. The deferred queue never enters a system prompt — pinned by a test, not by prose.
4. Mutation evidence before any suite is called green, then the L3 review, then commit and
   push. Stop after that.

## 0. Premise corrections first

Phase 13's design paragraph (`docs/KESTREL_AUTONOMY_ROADMAP.md:250, 321`) was written
before the sensor existed. Four things in it are wrong now that the code has been read.

| Roadmap claim | Reality | Anchor |
|---|---|---|
| Three call sites: "spontaneous thought, event-bus results, TTS" | all three exist, but none of them is where the *decision* is. The thought path decides nothing and delivers straight to the widget; the bus result's visible act is a GUI slot, not a bus method; TTS has one engine and two callers | agent_gui_qt.py:8341-8356, :8779-8800, voice_output.py:640-669 |
| the spontaneous path may reach TTS or an outbound channel | it reaches neither. `QTimer` → worker thread → `chat.add_message(AssistantMessage("[proactive] …"))`. No speech, no toast, no Telegram/WhatsApp/Instagram | agent_gui_qt.py:8283-8356 |
| `quiet` is a `system_control` action | **Rejected.** `system_control` is the class that requires a human approval dialog (tool_registry.py:17, agent.py:1412). Opening a modal to be told "stop interrupting me" is a worse interruption than the one being suppressed. `quiet`/`available` are local preference writes → `write` | tool_registry.py:17-20 |
| "TTS reroutes to toast when a headset is absent" | no headset, volume or device-selection logic exists anywhere in the speech path (`grep volume|headset` in voice_output.py: no hits); `audio_bus.py` is RMS metering only. This gate suppresses speech; it does not move it to another device | voice_output.py:640-669, audio_bus.py:1-65 |

Three facts that change the shape of the design:

1. **Presence must never be read on the GUI thread.** `presence._refresh()` waits
   `FETCH_BUDGET_SECONDS = 2.0` on the *calling* thread (presence.py:66, :263). A gate that
   called `snapshot()` from a Qt slot could freeze the window for two seconds whenever the
   calendar cache was cold. Every gate read therefore happens on the worker thread that
   already owns the interruption, or from a cached value — never from a slot.
2. **The scheduler is GUI-process-bound, and closing the window is not the gap.**
   `start_scheduler` is called only from agent_gui_qt.py:8557-8563; `closeEvent` does
   `event.ignore()` + `hide_to_tray()` (:9068-9073, :8948-8961); `setQuitOnLastWindowClosed(False)`
   (:9468); the scheduler thread is a daemon that is never explicitly stopped
   (scheduler.py:355). So a *closed window* already keeps firing. The only real gap is a
   process that was never started, or was quit from the tray menu.
3. **A standing-goal pass has full tool authority today.** `_run_standing_goal`
   (agent.py:10782-10807) calls `_run_autonomous_goal` with no `read_only` argument and
   without `presence.untrusted_turn()`. `read_only=True` is honoured only by the event-bus
   path (event_bus.py:273 → agent.py:10947-10948), and there it does not restrict a loop —
   it skips the loop entirely and runs a tool-less summary (`_run_read_only_event`,
   agent.py:10853). There is no existing "loop but read-only" mechanism. One has to be
   built, and the place to build it is the loop's own `authorize(tool, args)` closure
   (agent.py:10606), which is already the single choke point every autonomous call passes
   through.

## 1. The decision model

One new root module, `interrupt_gate.py`, shaped like `presence.py`: pure functions, no
Qt, no threads, no LLM, so every leg is testable by patching one seam. It answers one
question per interruption — **deliver, hold, or drop** — and records what it decided.

### Carriers

A carrier is a thing that wants to reach the operator. Four, each declared by its caller:

| carrier | authored by | default level | gated? |
|---|---|---|---|
| `answer` | the agent, replying to a message the operator sent | `now` | **never** |
| `wake_ack` | the agent, acknowledging the wake word | `now` | **never** |
| `reminder` | the clock, at a time the operator chose | `now` | **never** |
| `event_result` | the agent, summarising untrusted external content | `soon` | yes |
| `thought` | the agent, unprompted | `soon` | yes |
| `speech` | wrapper: the spoken form of any of the above | inherits | speech only |

Gating a direct answer is a bug, not a policy: if the operator is typing and the assistant
withholds its reply until they "return", the feature reads as a hang. `speech` is a
modifier, not a source — suppressing speech never suppresses the text underneath it.

**As built (2026-12-15), one carrier row changed shape.** `thought` is not "generated, then
held": the gate is consulted *before* the screenshot and the vision call, so while the
operator is away no thought exists to queue. The table still describes the verdict, but the
hold happens at the top of the path and a second `offer("thought", text)` after generation
catches somebody leaving mid-capture. The reason is cost, not tidiness — a thought about a
screen from two hours ago is worth neither the metered call nor the queue slot.

### The table

The decision reads `presence.snapshot()` and the operator override, never a timer.

| presence state | speech | `soon` carriers |
|---|---|---|
| `active` (< 120 s) | speak | deliver |
| `idle` (120–900 s) | text only | hold |
| `away` (> 900 s) **or** a meeting in progress | none | hold |
| `unknown` (sensor unreadable) | speak | deliver |
| override `quiet` | none | hold |
| override `available` | speak | deliver |

**Fail-open on `unknown` is a ruling, not an oversight.** A broken sensor must not mute the
assistant: silence caused by a ctypes failure is invisible and would be debugged as a
scheduler bug, whereas chattiness is immediately obvious and self-correcting. This is the
opposite of the outbound direction, where every rule in this repo fails closed — because
there the cost of guessing wrong leaves the machine.

`drop` is not a fourth input state. It is the residue of the bounds: an item that expires,
and a new item that arrives when the queue is already at `MAX_HELD` with everything held
being more relevant than it. Both are counted in the suppression record, so "we lost three
of these" is a number rather than a rumour.

Thresholds are imported from `presence`, not restated (`ACTIVE_MAX_SECONDS`,
`IDLE_MAX_SECONDS`), so the prompt line and the gate can never disagree about what "away"
means.

## 2. The queue

Held items go to `AgentMemory/interruptions.json` through `config.memory_path`, written by
the repo's existing atomic pattern (mkstemp → fsync → `os.replace`, the
`task_ledger.py:568-591` shape).

Bounds, all module constants enforced in code:

- `MAX_HELD = 12` items total; `MAX_PER_CARRIER = 4`.
- `HOLD_EXPIRE_SECONDS = 8 * 3600`. Expired items are dropped at enqueue *and* at drain —
  lazily, because nothing wakes this process for them.
- `MAX_ITEM_CHARS = 220`, one line per item, produced by `presence._scrub`.
- `MAX_DIGEST_CHARS = 700` for the rendered digest.

**As built (2026-12-15), the first pair moved to `MAX_HELD = 10` / `MAX_PER_CARRIER = 6`, and
two bounds were added.** 12/4 made the total unreachable: with two gated carriers the store
can never hold more than eight items, so `queue full` was dead code that no leg could enter
and no mutant could kill. 10/6 keeps the file bound, keeps one trigger type from crowding out
thoughts, and lets each cap be pinned by its own leg. `MAX_DIGEST_ITEMS = 3` and
`MAX_DECISIONS = 50` are additions the rendering forced — a digest that reads as five stacked
alerts is the interruption this gate exists to soften, and a decision record with no ceiling is
a store that grows forever to answer a question nobody asks.

### Drain: you showing up, not a poller

**No new timer is introduced.** An item is released the next time the operator does
something real — types a message, presses send, speaks after the wake word, or shows the
hidden window. Those events already exist in the GUI; a presence-polling timer would be a
second clock, a second place to read the sensor wrongly, and a way to interrupt someone who
is "active" but has walked away from the desk.

On drain the operator gets **one** message:

```
WHILE YOU WERE OUT — 5 held, 2 expired (deferred, not new)
  [event] pdf-drop report: …
  [thought] …
  + 3 more, older than these
```

Three items named, the rest counted. A digest that reproduces everything it withheld has
not deferred anything; it has only made the operator read it later. Ordering is
newest-first within a carrier, carriers ranked `event_result` before `thought`.

### Untrusted content, twice bounded

This is the same class of issue the 2026-12-15 security fix closed on the prompt side, so
it is designed in rather than discovered later. An `event_result` line derives from a
stranger's file contents. Therefore:

- the item text is scrubbed to one printable bounded line before it is ever stored;
- the digest is rendered as `UntrustedTextMessage` whenever **any** held line came from
  `event_result`, and as `AssistantMessage` only when every line is agent-authored;
- **the queue is never read by the prompt builder.** `context_line` in
  `interrupt_gate.py` does not exist. The only consumer of held text is the human-facing
  digest, and a test asserts that building a real prompt with a hostile item in the store
  leaves the prompt byte-identical to the same build with an empty store.

### The suppression record

Every decision — deliver, hold, drop, and why — is appended to the same store as a bounded
`decisions` list (last 50 entries, same atomic write). This is the roadmap's "suppression
is logged with its reason" gate. It answers the question the nightly cycle learned to
answer: not *what did you say*, but *what did you decide not to say*.

## 3. Components

`interrupt_gate.py` (root, new):

- `decide(carrier, *, text, now=None)` → `(verdict, reason)` where verdict is
  `"deliver" | "hold" | "drop"`. Reads presence + override; writes the decision record.
- `offer(carrier, text)` → `decide` + store the item on `"hold"`. Returns the verdict so
  the caller knows whether to render now.
- `drain(now=None)` → `(digest_text, had_untrusted)` or `(None, False)`; clears held items,
  drops expired ones, counts what was lost.
- `set_override(mode, *, seconds=OVERRIDE_SECONDS)` / `override_state()` — modes
  `quiet` / `available` / `""`. Overrides **expire** (default 60 min); a sticky "quiet" that
  outlives the meeting it was set for is a bug the operator cannot see.
- `held_count()`, `decisions()` — read-only views for the tool answer.
- `store_path()` — `config.memory_path("interruptions.json")`.
- `clear()` — test seam, the shape `presence.clear_cache()` already uses.

The module must not import `agent`, `standing_goals`, or Qt. `presence` is imported lazily
inside the decision function so a broken calendar chain cannot take the prompt builder down
with it (the `agent.py:79` boot-path rule).

**As built (2026-12-15), `presence` is a module-level import and the rule it was guarding
still holds.** The lazy import was protecting against `presence` pulling in the Google API
chain, and it does not: `presence.py` imports nothing but stdlib and `ctypes` at module level,
and reaches `calendar_tool` lazily inside its own refresh — which is the fix that took
`context_line()` from 1.281 s to 0.0012 s on the hot path. Importing the module is therefore
free, and importing it at the top is better, because `ACTIVE_MAX_SECONDS` and
`IDLE_MAX_SECONDS` are re-exported as module constants so the gate and the prompt line cannot
disagree about what "away" means. `config` stays lazy (`store_path()` and `_enabled()` import it
inside the function), because *that* is the module whose read can fail. The existing
`test_presence` leg that runs a fresh interpreter and fails if `calendar_tool` or `google.*`
appear in `sys.modules` is what keeps this honest, and `scratch/presence_mutation_probe.py`
still aims at that file, so the import shape cannot rot quietly.

## 4. Wiring, and the threading rules that come with it

Four edit sites, each one-line-ish in effect:

1. **Proactive thoughts** — `agent_gui_qt.py:8341-8356`. `_spontaneous_work` already runs on
   a daemon thread, so the gate read there is free of the GUI-thread hazard. Replace the
   direct `chat.add_message` with `offer("thought", text)`; emit only on `"deliver"`.
2. **Event-bus results** — `_show_event_result` at `agent_gui_qt.py:8779-8800` is a Qt slot,
   so it **must not** call `decide()` (which may read presence). The bus worker
   (`event_bus.py:256-281`) is the correct place: decide there, and pass the verdict through
   the existing `on_result` signal alongside the text. A slot then renders or discards.
3. **Speech** — `_speak_reply` (`agent_gui_qt.py:6293-6330`) asks the gate before calling
   `voice_output.speak()`. The caller already knows whether this is a responsive answer; it
   passes `carrier="answer"`, which the table lets through untouched. `_speak_wake_ack` is
   left alone: acknowledging a wake word proves presence.
4. **Drain** — after an operator-initiated turn completes (`_on_turn_completed`, and the
   window-shown path), call `drain()` and render the digest. Draining *after* the reply
   keeps the operator's own question first.

A fifth, smaller rule: the gate is inert when `INTERRUPT_GATE_ENABLED` is false, and inert
means deliver — the kill switch must not become a mute switch.

**As built (2026-12-15), three shape notes on this section.**

- `quiet` and `available` landed on the `presence` row as **`write`**, exactly as §0's rejected
  row said, and `interrupt` as `read_only` — the row stays `read_only`-shaped in effect for
  everything the model can do unattended. `tools/presence.py`'s `EFFECTS` map is the single
  place that is decided, and the module docstring records *why* the classification differs from
  the roadmap's original paragraph, so the next reader does not "correct" it back to
  `system_control` and reintroduce a modal dialog whose only purpose is to be ignored.
- Site 1 gained a second check rather than losing the first: `decide` before the screenshot so
  an absent operator costs nothing, `offer` after the model call in case presence changed
  during it. Both fail open with a printed reason, because a thought path that quietly always
  delivers is indistinguishable from a gate that is switched off.
- Site 4's "window-shown path" has exactly one caller today — the tray. The comment there says
  so instead of claiming coverage the file does not have, and the drain leg pins the
  `_on_turn_completed` route only.

## 5. Standing-goal write consent (non-negotiable)

### Store

`standing_goals.py:232-254` `add_goal` gains `allow_writes=False`, persisted per goal.
Loading a store written before this change treats a missing key as `False` — default-deny on
migration, never default-allow.

**As built (2026-12-15), the schema was bumped anyway, against this plan's own instruction.**
The plan argued — correctly — that a defaultable key needs no stamp, and said do not bump. The
operator then asked for one, so a file written by this build names the shape it holds:
`SCHEMA_VERSION = 2` with `SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2})`, and a leg pins that
a reader accepting only version 2 would make the operator's existing file unreadable. The
default-deny migration rule above is unchanged and is what actually protects the old store; the
stamp is provenance, not a gate. The relaxed shape check is two clauses rather than the one
shorthand written here — `set(goal) - GOAL_KEYS` for foreign keys and
`GOAL_KEYS - set(goal) - {"allow_writes"}` for the one permitted absence — because the shorthand
only ever talked about *missing* keys and an extra `granted_by` would have sailed through.

### Enforcement — two conditions, both in code

`agent._run_standing_goal` sets a `read_only_pass` flag on the turn when **either**:

- the goal's `allow_writes` is false, **or**
- `kali_bus.is_attached()` is false — nobody can be asked (kali_bus.py:87-89, :122-123).

`read_only_pass` is honoured inside `authorize(tool, args)` (agent.py:10606): the resolved
action's effect class is looked up — `TOOL_REGISTRY.get(name).action_effects[action]`,
falling back to `effect_class`, the same resolution the group gate and the verifier already
use so a collapsed cluster cannot bypass it on an alias — and anything other than
`read_only` returns `False` with a step line that names the reason. `scratchpad_write` and
`done` stay allowed; a pass that cannot think or finish is not a pass.

### Who may set it

Not the model. Following the standing rule that a tool call can never approve itself
(`kali_bus.request_action_approval`, the `confirm`-token rejection):

- `goals|add` never sets it. A goal is created without write authority, and its `show`
  output says so.
- `goals|consent` exists as the *ask* shape only: it calls the relay with
  `kind="goals"`, and is refused with an explicit message when no listener is attached.
- The GUI gets the toggle — a checkbox on the goal, labelled with what it permits. A
  human-typed slash command counts as human, like `/move` does today.

The `consent` action's presence in the tool row is deliberate: the model must be able to
tell the operator *how* to grant it, without being able to grant it.

## 6. The clock, made survivable and visible

- `START_AT_LOGON` config key, **default off** (opt-in, like every other capability here).
  When the operator turns it on, the app writes or removes a shortcut in the per-user
  Startup folder — no registry edit, no elevation, reversible from the same checkbox.
- A next-check readout: `[goals] next check 14:30 · clock running` in the window's status
  area, and a matching line in the tray menu. The absence of a fire must be explainable
  from the screen, not from a log.
- The documented gap stays documented, in the roadmap and in the UI copy: a quit app checks
  nothing, and `due_goals` compares wall clock so missed fires collapse into one catch-up
  rather than queueing up five.

**As built (2026-12-15), four shape notes — and the premise moved.**

- The key is `GOAL_CLOCK_START_AT_LOGON`, prefixed like every other goals key in
  `config.DEFAULTS`, and still **default `False`**.
- The entry is a `.bat` file the module renders, not a shell `.lnk`: writing a real shortcut
  needs the COM linker, which is a dependency and an elevation-shaped side effect for something
  that has to be removable from the same checkbox. It is marked with a `rem Installed by
  Kestrel` line so `state()` can tell ours from somebody else's, and **it names
  `agent_gui_qt.py` with absolute paths** — no `%~dp0`, because a Startup folder's working
  directory is the Startup folder. That is precisely how the pre-existing `Agent.bat` broke: it
  pointed at `agent_gui.py`, which `1ffee78` deleted, so the clock had not survived a reboot for
  months and nothing said so. `stale_entries()` is the scanner that now reports it, and reports
  rather than deletes, because the dead file is not ours.
- The readout is a printed line, not a status-bar mode: `[goals] clock: clock running · next
  check in 40m · checks only run while Kestrel is running` at boot and after every fire, plus a
  **disabled** `QAction` in the tray menu repainted on `aboutToShow`, plus the Goals tab. A
  heartbeat that logged into the chat transcript every thirty minutes would fill the transcript
  with a feature that is working correctly.
- `standing_goals.clock_line(store, running=...)` is the single formatter, and its times come
  from the same stamps `due_goals()` compares against. Idle and broken are different sentences —
  `no standing goals` is not `clock stopped`, and an unreadable store says it could not be read
  rather than taking the boot with it.

## 7. Registration surface and measured payload

Widening `presence` touches, in the established order: `EFFECTS` and the `TOOL` enum in
`tools/presence.py:16-40`, `prompt_catalog.DESCRIPTIONS` and `EXTRA_KEYWORDS` text, a
regenerated `tool_briefs.BRIEFS` entry via `python gen_tool_briefs.py`, the cluster suite
pins, and `agent.OBJECT_INPUT_TOOLS` (already contains `presence`). `VALID_TOOLS` gains no
name, so `MAX_*` counts move by zero tools and one action set.

`goals` gains one action (`consent`) on `tools/goals.py:20-28`, same surface: its `EFFECTS`
map, description, brief, and the census pins in the suites that enumerate the alias/action
tables. It stays `write`-class as a row. No name enters `VALID_TOOLS`, and neither row
enters `SAFE_GROUP_TOOLS` — both remain unreachable from a group turn.

**Measured, not estimated** — per the approval constraint. `tools_payload.py` runs before and
after, with the `[LEARNED LESSONS]` block suppressed identically on both sides, and the
result lands in `docs/reports/tool-payload-2026-12-15-presence-gate.json`. The guards are
6,100 est tokens static / 6,500 full-profile, asserted as `len(prompt) / 4`; the delta is
quoted from the file, never from memory.

**As built (2026-12-15), one report per slice rather than one for the batch, on the
`-post-<feature>` naming the repo already uses.** The writes are
`tool-payload-2026-12-15-post-interrupt-gate.json` (commit `0a09b5f`, +326 chars on the default
turn) and `tool-payload-2026-12-15-post-goals-consent.json` (commit `c95ae63`, +11 on top of
that), each against `tool-payload-2026-12-15.json` (`1f4bef8`) as the before. A single
batch-level file would have made the two costs inseparable, and they are different decisions:
one is description text on an existing row, the other is a new act on an existing row.

## 8. Testing

TDD-first: each slice's tests are written before its source, and every suite runs one module
per process with stdin closed.

- **No leg touches the real desktop.** Presence is patched through the `input_ticks` seam, the
  same way `tests/test_presence.py` already does it. No keystroke, no click, no screenshot.
- **No leg reaches a provider.** Anything crossing `_run_autonomous_goal` stubs
  `_autonomous_native_reply` and makes `_call_deepseek_native` raise — the standing rule,
  because a test that pays also returns a verdict that varies.
- **New suites:** `tests/test_interrupt_gate.py` (the module alone: table, bounds, expiry,
  override, digest, the never-in-prompt leg), `tests/test_interrupt_gate_gui.py` (the four
  call sites, offscreen Qt, synchronous thread stand-in, `SystemMessage` patched to identity),
  `tests/test_goal_write_consent.py` (default-deny, migration, both refusal conditions,
  effect-class resolution through a collapsed alias, the consent action refusing headless).
- **Retargeted:** the census legs that learn new actions; `tests/test_goals_cluster.py` and
  `tests/test_standing_goals.py` for the store field; any suite pinning the `presence` row's
  enum or description.
- **Mutation evidence, per slice, in `scratch/`** — the gate's state table inverted, the
  fail-open branch flipped to fail-closed, the expiry check removed, the per-carrier cap
  removed, the untrusted-framing branch removed, `allow_writes` defaulting true, the
  no-listener condition deleted, the effect lookup using the tool name instead of the
  resolved action, the digest cap removed. Each mutant must go red; a survivor is a toothless
  leg and gets a new leg, not a shrug.
- **Full sweep** per-module against the current baseline, reds counted by unittest's own
  `FAIL:`/`ERROR:` headers, each red re-run solo before attribution, known contention flakes
  logged rather than chased.

## 9. Failure behaviour

- Presence unreadable → deliver (fail open, §1).
- Store unreadable or corrupt at enqueue → deliver rather than hold. A queue that cannot be
  written must not become a reason to stay silent.
- Store unreadable at drain → no digest, and the held items are left alone rather than
  deleted.
- The gate module failing to import at boot → the GUI logs it and wires nothing; the assistant
  behaves as it does today. A broken gate must never take a turn down with it.

## 10. Out of scope, deliberately

No speech for held items (a digest is read, not announced). No `where` action — device
presence is still not reachable from this process. No escalation to Telegram, no "message me
if it's important", which needs its own outbound ruling. No poller, no second process, no
headless runner. No priority model beyond carrier + state; inferring *importance* from message
content is a different and much less defensible feature. No change to Phase 16-18, and no
paid eval run.

## 11. Acceptance gates

1. `interrupt_gate` decides from presence state and nothing else, and every row of the table
   in §1 has a leg.
2. A turn that answers the operator is provably never held, including while `quiet` is set.
3. The queue's effect on a built system prompt is **zero**, asserted by building the prompt
   twice with and against a hostile held item.
4. An unattended goal pass with `allow_writes` false cannot invoke a single non-`read_only`
   tool, and the same goal with consent still cannot when no listener is attached. Neither
   result is asserted from a prompt string; both are asserted from `authorize` returning
   `False`.
5. The `presence` payload delta is measured and quoted from a report file.
6. Every suite named in §8 is green with mutation evidence attached, the whole-tree sweep is
   attributed, the L3 review has run, and the roadmap records the landed shape, the measured
   numbers, and the limits that remain.
