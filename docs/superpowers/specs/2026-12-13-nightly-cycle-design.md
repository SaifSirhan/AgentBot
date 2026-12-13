# The Nightly Cycle — "Go to sleep, wake up better"

Date: 2026-12-13
Status: Implemented 2026-12-13 in `4322725`. This file is the approved design as written; where
the build departed from it — the catch-up runs all legs under a 48 h window rather than inventory
only, and the curriculum leg ships refused — `docs/KESTREL_AUTONOMY_ROADMAP.md` §Phase 12
**Landed** / **Premise corrections** is authoritative.
Scope: roadmap Phase 12 (all of it) + the free half of Phase 11. No paid eval run.

Standing rulings this design obeys, verbatim:

> It is strictly forbidden from sending outbound messages (email, WhatsApp, etc.) or
> modifying files. It may only read, analyze, and write to its own internal memory/quarantine.

> Do NOT spend money on a paid eval run right now. We will defer Phase 11 until we
> actually need to measure a change.

## 0. Premise corrections first

Phase 12 in `docs/KESTREL_AUTONOMY_ROADMAP.md:167-194` was written from memory and is
wrong about four things that matter to this design. All verified by reading the code today.

| Roadmap claim | Reality | Anchor |
|---|---|---|
| allowed roots are `AgentMemory/lessons`, `AgentMemory/quarantine`, `AgentMemory/nightly` | none of those three paths exist. Lessons are records inside `AgentMemory/facts.json` with `kind="lesson"`; `learned_rules.json` is *only* a cooldown timestamp; the skill quarantine is `<repo>/skill_quarantine` unless `AGENTBOT_SKILL_QUARANTINE` is set | memory.py:107-108, experiential_memory.py:11,35, self_curriculum.py:30-31 |
| `MAX_STEPS_PER_TURN = 30` at `agent.py:260` | `agent.py:261` (the value is right) | agent.py:261 |
| kill switch guard at `os_control.py:241-360` | the guard is one `threading.Event` at `os_control.py:143`, set at :198, read by `kill_switch_active()` :214 | os_control.py:143-214 |
| `CopilotBusy` at `screen_copilot.py:2016` | `screen_copilot.py:114` — and it is an exception class, not a single-flight lock, so it is a bad precedent to copy. `agent.py:10692 _EVENT_SUMMARY_SLOT = BoundedSemaphore(1)` is the right one | screen_copilot.py:114, agent.py:10692 |

Three more facts that change the shape of the design:

1. **The twelve consent gates already converge on one function.** Every gated send and
   mutation — kinds `gmail`, `calendar`, `telegram`, `typefully`, `whatsapp`, `inet`,
   `files`, `system`, `macro`, `mcp` — calls `kali_bus.request_action_approval`
   (agent.py:1464, 3161, 4041, 4056, 5297, 5496, 6510, 8776, 10430; whatsapp_tool.py:137),
   which calls `request_approval` (kali_bus.py:92). §7's still-open "shared outbound_gate
   helper" is therefore **not needed** for this feature: one hook inside `request_approval`
   freezes all of them at once.
2. **The scheduler path runs a full, unguarded turn.** `start_scheduler` (scheduler.py:278,
   started only from the GUI at agent_gui_qt.py:8431) fires into `_on_scheduled_trigger`
   (agent_gui_qt.py:9150), which calls `_start_agent_turn(request_text)` (:9165) with no
   `read_only`. The `read_only=True` protection exists only on the event-bus path
   (event_bus.py:273 → agent.py:10797-10798). So "just schedule a cron job" is **not** a
   safe nightly trigger, exactly as §Phase 12 warned.
3. **Lesson distillation already runs unattended today.** `start_lessons_timer`
   (agent_gui_qt.py:5256-5263) fires `_run_experiential_learning` (:5267) ten minutes after
   boot and every 24 h after, throttled by `should_extract()`
   (experiential_memory.py:290, `LESSON_INTERVAL_SECONDS = 24*60*60` :34), and every rule it
   writes is in the next system prompt automatically via `learned_lessons_block()`
   (experiential_memory.py:338, hard 500-char ceiling :343, consumed at agent.py:2252).
   It leaves no record of what it decided. The nightly cycle is not *adding* that autonomy —
   it is giving it a clock it can rely on and a paper trail.

## 1. How the nightly trigger works

Not Windows Task Scheduler, not a new daemon thread, not a new `event_bus` source type.

**Chosen: one reserved row in the existing cron store, routed away from the turn path.**

`cron_jobs.json` already persists `{cron, request, label, last_fired_minute, created_at}`
(scheduler.py:23, 156-162) and the 5-second loop already matches minute-granularity cron
expressions (scheduler.py:327-342). `nightly.py` registers the row itself with a sentinel
request literal:

```
add_cron_job("30 3 * * *", "NIGHTLY CYCLE", label="nightly cycle")   # scheduler.py:148
```

and `agent_gui_qt.py:_on_scheduled_trigger` grows one branch **before** the full-turn branch,
copying the shape of the existing `REMINDER:` early-return at :9156-9159:

```
if request_text == NIGHTLY_SENTINEL:
    self._start_nightly_cycle()      # worker thread, never _start_agent_turn
    return
```

Why this and not the alternatives:

- **The row is user-owned with tools that already exist.** The `cron` tool
  (agent.py:4458-4474) can list and remove it, so "stop doing that at 3am" is a sentence you
  can say in chat, and there is no bespoke settings UI (§2.5 forbids a new panel).
- **A new `event_bus` source is wrong** even though it would inherit `read_only=True` and the
  per-source opt-in flag (event_bus.py:34-35, 42-68): the read-only path is
  *one summarising LLM call with no tool dispatch*, and the cycle is not a prompt — it is
  orchestration of existing module functions. It would also require widening the closed
  source-type validation set.
- **A bare `QTimer`** (the `start_lessons_timer` pattern) is the fallback if you would rather
  not have the row visible in the cron list. Cost: the schedule stops being user-editable.
- **Task Scheduler / `python -m nightly`** is the only mode that survives the app being
  closed, and it is deliberately **out of scope for this slice** — a second interpreter with
  the whole import graph reachable is a worse risk profile than missing a night.

Two holes to state plainly rather than paper over:

- **A missed minute is never re-fired.** Cron rows are deduped by `last_fired_minute`
  (scheduler.py:334-337); a machine that is asleep or an app that is closed at 03:30 simply
  skips that night. Only reminders back-fill (scheduler.py:318).
- **Therefore the cycle has a second entry point**: on GUI boot, in the agent-init seam that
  already posts "Resumed — N messages" (agent_gui_qt.py:8581-8589), `nightly.py` checks
  whether a report for today or last night exists. If not, and the configured window has
  passed, it runs a **short cycle** (ledger + report only, no distillation, no curriculum) so
  a caught-up night is visibly smaller than a real one. Gated by `SLEEP_CATCHUP`, and the
  report's `trigger` field records `"catchup"` vs `"cron"` so the difference is never hidden.

## 2. What it actually does

One module, `nightly.py`, with a pure orchestration core that takes injected callables —
`run_nightly_cycle(clock=..., llm=..., legs=...)` — matching how `self_curriculum.run_curriculum`
already takes `llm`/`sandbox`/`loop_factory` (self_curriculum.py:848). Legs run in order, each
appending a row to the report; a leg that is switched off still appears in the report as
`skipped`, never as an absent row.

| # | Leg | Work | Provider spend |
|---|---|---|---|
| 0 | gate | config enabled, single-flight `BoundedSemaphore(1)` (agent.py:10692 precedent), kill-switch and ceiling checks | none |
| 1 | inventory | count files and ages in `AgentMemory/evals/traces` (evals.py:18-21), unread `task_ledger.json`, `crash.log` tail, quarantine dir count | none |
| 2 | payload audit (free Phase 11) | run `tools_payload.py`-style measurement: total advertised chars, rows exposed, per-cluster cost → `docs/reports/`-shaped numbers **in the report** | none |
| 3 | distil | `experiential_memory.extract_lessons()` (:302), but **only** if `should_extract()` (:290) passes; snapshot lesson ids before and after so the report names what it added | 1 call, ≤320 max_tokens (:311) |
| 4 | curriculum | `self_curriculum.run_curriculum` (:848) → drafts land in `skill_quarantine/` only, never `skills/` (:805) | off by default |
| 5 | report | atomic write `AgentMemory/nightly/<YYYY-MM-DD>.json` + prune to newest 14 | none |

What is **deliberately not a leg**: any agent turn. No `run_agent_turn`, no
`_start_agent_turn`, no `execute_tool`, no tool catalog built, no eval trace recorded. The
cycle composes four already-tested module functions; it does not improvise.

The scoreboard leg stays structural (payload size, trace counts, cost actuals) rather than
accuracy, because Phase 11's accuracy re-baseline is the paid half you deferred. The report is
therefore honest about what it does not know: it will say "no scored run since <date>", citing
`docs/reports/` where the last measured figures live.

Leg 4 needs a Docker probe before it is allowed to try: `DockerSandbox` shells out to
`docker` (self_curriculum.py:420-475) and nothing in `capability_health.py` checks for it.
Until that probe exists the leg is dead code behind a default-off switch, which is the honest
state and why it is step 5 of the build order rather than step 2.

## 3. How "no outbound actions" is enforced

Five independent layers, all in code, none in a prompt. The top two are structural; the rest
are guards against a future leg that gets clever.

1. **No tool surface exists.** The cycle never enters `run_agent_turn`, so there is no
   dispatcher to send anything through. This is the primary defence and it is a property of
   the call graph, not a check.
2. **Consent is impossible, so consent-gated work is impossible.** A `nightly.active()` flag
   is checked at the top of `kali_bus.request_approval` (kali_bus.py:92), which returns
   `False` without touching the listener and appends a refusal row. Because the listener is a
   modal `QMessageBox` on a GUI that is very likely still sitting in the tray at 03:30, the
   current fail-closed behaviour would *still* pop a dialog and could be dismissed yes by a
   stray click. Returning `False` immediately fixes two things at once: no unattended yes, and
   no 120-second block. This one hook also freezes every one of the ten gated kinds listed in
   §0 — including the `macro` recorder wired up today, whose consent dialog must never appear
   unattended.
3. **A declared-effect guard in `execute_tool`.** If a later slice ever wants a leg that uses
   tools, `agent.execute_tool` (agent.py:9994) refuses any call whose registry effect class is
   not `read_only` while `nightly.active()`, using `EFFECT_CLASSES` / `SEVERITY`
   (tool_registry.py:17-19). Built now, exercised only by tests, so the guarantee holds for the
   next person who adds a leg — that is the "enforce guardrails in code, not prompts" rule.
4. **A write jail.** One internal helper `_write_jail(path, data)` is the only writer in the
   module. It resolves the path and requires one of exactly four prefixes:
   `AgentMemory/nightly/`, `AgentMemory/facts.json` (lessons, reached only through
   `memory.add_memory`), `AgentMemory/learned_rules.json` (the cooldown marker), and
   `QUARANTINE_ROOT` (self_curriculum.py:30-31). Atomic temp-file + `os.replace`, the pattern
   already used for `conversation.json` (agent.py:177-186) and macro saves. Anything else
   raises `NightlyWriteRefused` and lands in the report — including `skills/`, config, macros,
   and every user document directory. "Modifying files" is forbidden, and this is the layer
   that makes that true rather than merely intended.
5. **Budgets and the kill switch.** `SLEEP_*` ceilings (§4) are counted against the injected
   `llm` proxy before each leg, not estimated afterwards, and `os_control.kill_switch_active()`
   (os_control.py:214) is re-read between legs; an abort writes a `status: "aborted"` report
   with the legs completed so far. Because each leg writes only at its own end, an abort
   mid-leg leaves nothing half-written.

The roadmap's own acceptance gate for this section is kept: a test monkeypatches a gmail send
and a WhatsApp send from inside a live cycle and asserts both refuse, and asserts the refusal
appears in the report.

## 4. Config

New keys in `config.DEFAULTS` (config.py:13, env-var override behaviour :123-125), named after
the existing `SPONTANEOUS_THOUGHTS_ENABLED: False` default-off convention (config.py:95):

```
"SLEEP_ENABLED": False,          # opt-in per §0 rule 9
"SLEEP_CRON": "30 3 * * *",
"SLEEP_CATCHUP": True,           # short cycle at boot if tonight was missed
"SLEEP_LESSONS": True,           # leg 3
"SLEEP_CURRICULUM": False,       # leg 4, needs Docker — off until the probe exists
"SLEEP_MAX_LLM_CALLS": "2",
"SLEEP_MAX_TOKENS": "4000",
"SLEEP_MAX_SECONDS": "600",
"SLEEP_MAX_ARTIFACTS": "4",
"SLEEP_OUTBOUND": "deny",        # read but not honoured as configurable
```

`SLEEP_OUTBOUND` is the one key a user cannot raise: any value other than `"deny"` is written
back to `"deny"` and the override attempt is recorded in the report. A permission the user
granted in words should not be revocable by a typo in a JSON file.

## 5. The morning report

`AgentMemory/nightly/<YYYY-MM-DD>.json`, written last, containing:

- `trigger`: `"cron"` or `"catchup"`; `started_at`, `seconds`, `status`
  (`ok` / `ceiling` / `aborted` / `refused-config` / `failed`)
- per-leg rows: name, skipped/ran, cost, artifact paths
- `added_lessons`: `[{id, chars, text}]` — the before/after diff of
  `memory.list_memories(kind="lesson")`, so every injected line is attributable and revocable
- `refused`: outbound and write-jail refusals, with the reason
- `budgets`: ceilings next to actuals, never actuals alone
- `summary`: one ≤400-char line, the string the chat shows

Surfacing, with no new window and no StateBar surgery: at the agent-init boot seam
(agent_gui_qt.py:8581-8589), immediately after the existing `SystemMessage("Resumed — …")`,
`_surface_nightly_report()` posts one `SystemMessage` with the newest report's `summary`, its
date, and the refusal count. That satisfies §0 rule 9's "visible indicator" and answers
"what did you do last night?" from the chat history alone, so it needs no new tool row and
costs nothing against the §2.2 payload ceiling. `AgentMemory/conversation.json` keeps only the
last 40 entries (agent.py:141,175), so the full report is the file, and the message quotes the
file path.

`StateBar` cannot show `NIGHTLY` without widening `STATES` (agent_gui_qt.py:3462), which is a
fourth running state on a bar that today models voice state — see decision D4.

## 6. Build order (each step lands with its own green module)

1. `nightly.py` core: pure legs behind injected callables, the write jail, the budget meter,
   the report writer. New `tests/test_nightly.py`, providers stubbed, frozen clock.
2. The `kali_bus` suppression hook (one guard clause) + its `tests/test_kali_bus.py` legs.
3. The cron row + the sentinel branch in `_on_scheduled_trigger` + a test that the sentinel
   can never reach `_start_agent_turn`.
4. The boot seam: report surfacing + catch-up decision + prune.
5. `SLEEP_CURRICULUM` leg with a Docker probe, only after the probe exists.
6. Roadmap §Phase 12 rewritten against the corrected paths in §0, and the citation drift
   fixed.

## 7. Explicitly out of scope

The paid Phase 11 re-baseline (ruled). Any Telegram/WhatsApp/email morning message (ruled).
Promotion of quarantined skills into `skills/` or `CORE_RULES` — human-only, unchanged. A new
GUI window or panel (§2.5). Ambient presence (Phase 13). `Ctrl+Alt+Shift+Esc` semantics
unchanged. Editing the macro recorder from today's slice, beyond the `SLEEP`-cycle dialog
refusal in §3.2.

## 8. Decisions I need from you

- **D1 — lessons auto-inject the moment they are written.** Leg 3 keeps that, or the cycle
  drafts them into the report as *pending* text and nothing enters the prompt until you say
  yes? My recommendation: keep it auto (it already happens unattended today with no record),
  and lean on `added_lessons` + a revoke command so one night's bad batch is one sentence to
  undo.
- **D2 — who owns distillation.** If nightly runs it, the 10-minutes-after-boot
  `QTimer` path (agent_gui_qt.py:5256-5263) should be retired so one owner holds the 24 h
  cooldown; two owners race the cooldown and the report under-reports. Recommend retire.
- **D3 — catch-up size.** Short catch-up (inventory + report only, my recommendation) or the
  full cycle whenever it finally gets a chance?
- **D4 — indicator.** Chat message only (recommended, zero GUI surface change) or also a new
  `NIGHTLY` `StateBar` state.

Awaiting approval before writing any implementation code.
