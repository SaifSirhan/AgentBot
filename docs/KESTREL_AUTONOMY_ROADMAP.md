# Kestrel — Autonomy, Senses & Self-Improvement Roadmap

**Status:** Partially built. Phase 10 and both Phase 14 slices — the macro bridge and its production call site — landed 2026-12-13; **Phase 12 landed the same day** (`4322725`), with the curriculum leg refused by design; **Phase 11's offline half landed 2026-12-14** — the run index, the arm runner and the variance guard, so Phase 12's auto-injected lessons are now measurable without spending anything, while the paid re-baseline (step 1) stays deferred by ruling. **Phase 12's artifact ceiling was fixed the same day** — a night that filled it used to refuse its own workspace record. **Phase 10 closed the same day** with the Instagram door: the gateway now asks before any message leaves, including the one method that had no gate at all. Phases 15-18 remain unauthorized to build; **Phase 13 was authorized on 2026-12-14** for after P10 closed (see §7(h)). See each phase's **Landed** / **Ruled** note for what is actually in the tree.
**Written:** 2026-12-13. **Baseline commit:** `220e14f` (`docs(roadmap): record Phases 0-6 complete and pause before 7-9`).
**Successor to:** `docs/AGENTBOT_CAPABILITY_ROADMAP.md`, whose Phases 0-6 are closed. That document's §9.2-§9.4 (sub-agents, self-extension, ambient recall) are **still ruled unauthorized**; this one re-lists them as Phases 16-18 with the specific evidence each one needs before it can be approved, which is not the same as approving them.
**Audience:** an implementing agent. **verified** = read from this repo at `220e14f`. **inferred** / **unknown** = re-check before relying on it.

---

## 0. How to use this document

Rules that override any instruction in a phase — all inherited from the closed roadmap:

1. **Do not commit or push** without explicit user authorization (`AGENTBOT_CAPABILITY_ROADMAP.md:31`, `KESTREL_FOLLOW_ON_TASKS.md:164`).
2. **Run tests with pyenv 3.11.9**, not `.venv`; the suite runs per-module sequentially, and `unittest` discovery reports `Ran 0 tests … OK` on pytest-style modules, so trust exit codes not the word "OK".
3. **Never read `.env` / token files.** Probe configuration shape only.
4. **Do not copy Mark-L source** (CC BY-NC 4.0 vs this repo's MIT).
5. A phase is not done until its gates pass **and** a full per-module regression sweep is clean against the recorded baseline.
6. If a phase's premise turns out wrong, **stop and report the delta.** Several premises below rest on numbers this document does not have.

Three rules this document adds:

7. **Autonomy is a permission, not a flag.** Anything that starts an agent turn without a user message must declare, in code, which of the §7.3 approval relays it still goes through. A background path that can write without the dialog is the single worst failure mode available here.
8. **A self-modification must be measured before it is promoted.** No phase may let the agent change prompt text, tool exposure, or skills without the Phase 11 scoreboard existing first. This is why 11 precedes 12. **Waived for Phase 12 by ruling 2026-12-13:** the user directed auto-injection of distilled lessons while Phase 11 stayed deferred, so the cap at `MAX_INJECT_CHARS = 500` is the only defence this ordering was meant to avoid relying on. Revisit if selection accuracy moves. That revisit is now instrumented: since 2026-12-14 a lessons-on versus lessons-off comparison can be adjudicated by `evals.compare_runs`, and a delta inside ±0.04 comes back `noise` rather than progress.
9. **Every ambient sense is opt-in per source, local-only by default, and has a visible indicator.** The mic indicator at `agent_gui_qt.py:5210-5227` is the precedent to copy, not the exception.

Each phase has: goal → verified state (`file:line`) → design → build steps → acceptance gates → risks.

---

## 1. Verified baseline — what Kestrel is today

| Fact | Value | Evidence |
| --- | --- | --- |
| Flat catalog entries | **138** | `agent.py:6786-6829` (`VALID_TOOLS`) |
| Live cluster action tables | **16** (`*_ACTIONS` + paired `*_ACTION_EFFECTS`) | gmail `agent.py:5336`, calendar `:5547`, telegram `:7179`, files `:7376`, system `:7433`, web `:7527`, tasks `:7586`, memory `:7656`, documents `:8199`, media `:8336`, desktop `:8404`, input_control `:8452`, images `:8518`, security_lab `:8572`, info `:8629`, skills `:8719` |
| Rows advertised per turn | **25 catalog + 1 protocol** (default/group), **27 + 2** (autonomous) | `docs/reports/tool-payload-2026-12-09-post-request-tool.json` at commit `f952c25` |
| Retired-name aliases | **112** | `tool_registry.py:47` (`ALIASES`) |
| Routing mode / depth | `"retrieval"`, `RETRIEVAL_K = 8`, `MAX_EXPOSED_ROWS = 20`, `CORE_FLOOR` 7 names | `prompt_router.py:263,266,267,257`; config keys `config.py:33,36`; readers `agent.py:1831` (**fail-open to `"all"`**), `:1843` |
| Batch ceiling | 3 actions; `request_tool` must be alone | `tool_registry.py:22`, enforced `agent.py:10243` |
| Effect classes | `read_only` / `write` / `system_control` | `tool_registry.py:17` |
| Mid-turn grant | `_grant_requested_tool` mutates `_ROUTED.allowed`, appends a prompt line, adds the loop spec | `agent.py:2070-2123` |
| Payload budget stage | `budget()` full → briefs → drop extras; core tier never dropped | `tool_registry.py:713`, `BudgetPlan` `:697`, `BRIEF_MAX_CHARS = 160` `:39`; `TOOL_BUDGET_MAX_TOOLS/_MAX_CHARS` both unset `config.py:41-42` |
| Prompt walls | production `MAX_PROMPT_TOKENS = 7800` with `reserve_tokens = 200`; test guards assert `len/4 < 6100` static / `6500` full-profile | `agent.py:1179,1956-1957`, guard `prompt_router.py:370`; guards `tests/test_prompt_router.py:431`, `tests/test_tool_registry.py:890`, `tests/test_skills_integration.py:32` |
| Steps per turn | 30 | `agent.py:260` |
| Loop guard | `PASS/WARN/BLOCK`; same `(tool,input)` 3× in a 10-window blocks; A-B-A-B-A-B over 5; `MAX_CONSECUTIVE_POLLS = 5`; 3 stationary clicks within 15 px | `loop_guard.py:15-18,58-59,46,47-49` |
| Verification | `ENFORCED_ACTIONS` + per-tool evidence; delivery needs a server receipt; file writes need an HMAC python receipt; fails closed | `verification_adapter.py:61-64,200,776,791,813,1042-1059`, `MAX_RETRIES = 1` `:39` |
| Outbound caps enforced in code | Gmail 3/turn, Calendar 3/turn, MCP 3/turn, Instagram 10/hour, copilot 5 steps | `agent.py:5227,5420,1717`, `gateway.py:228-232`, `screen_copilot.py:21-33` |
| Eval harness | `python -m evals` / `python evals.py [provider] --repeats=N`; runs are JSON files under `RUNS_DIR`; metrics include `selection_accuracy`, `pass_rate`, `scored_cases`, `format_miss_rate`, `flip_rate` | `evals.py:18-21,273,326,373,379,576-590` |
| Scheduler | daily / one-shot / 5-field cron, 5 s tick, **starts a full agent turn with no user message** | `scheduler.py:278,294,29-70,92,230` → `agent_gui_qt.py:8431,9149,9166`, `SCHEDULED_QUEUE_CAP` `:9168` |
| Event bus | 3 sources (`file_watch`, `telegram_listen`, `battery_watch`), LRU dedupe at 1024, queue 32, and **`run_agent_turn(..., read_only=True)`** | `event_bus.py:41-64,195-206,76,262-276` |
| Sandbox | AppContainer + Job Object, outbound loopback denied, HMAC deletion receipts | closed roadmap §1, `docs/KESTREL_FOLLOW_ON_TASKS.md` 2026-12-08 sweep (133 modules / 4,111 tests) |
| GUI shell | one `QMainWindow`; no `QSplitter`; no `RightPanel` | asserted by `tests/test_gui_single_screen.py:59-63` |

### 1.1 Load-bearing absences (all verified by grep over root `*.py`)

- **No production caller of `self_curriculum.run_curriculum`** — only `tests/test_self_curriculum.py` and `scratch/`. The entry point is `_cli` at `self_curriculum.py:967`. The curriculum generator exists and nothing runs it. **Still true after P12:** the nightly curriculum leg stops at a refusal (`nightly.py:475-480`) because the sandbox writes outside the cycle's jail, so building P12 did not close this absence.
- **~~No reader for the macro payload `autonomous_loop.silent_learn_macro` writes.~~** Resolved 2026-12-13 (P14, first slice): the trace is translated into `macro_engine`'s grammar by `macro_engine.save_recording` (`macro_engine.py:280`), called from the learner (`autonomous_loop.py:1066`), and the memory sentence now names the slug that plays (`:1083`) instead of a uuid no store held. What is **still** true: the two systems' *drift* behaviour is unmerged, and `autonomous_loop.run_agent_turn` still has no production caller (below).
- **~~No production caller for the macro learner either.~~** Resolved 2026-12-13 (P14, second slice). `agent._macro_learn_lines` (`agent.py:10416`) is called from the live turn at `agent.py:10662` on `result.status == "success"`, and the consent gate is `kind="macro"` on the existing desktop relay (`kali_bus.py:316`). What that wiring exposed: the live dispatcher had never filled `ToolResult.replay_args` (`autonomous_loop.py:155`), so every production trace was unlearnable *before* the missing call site mattered — fixed at `agent.py:10629`. `autonomous_loop.run_agent_turn` (`:1153`) is still only reached by `run_demo`; production calls `silent_learn_macro` directly.
- **No network / Wi-Fi / Bluetooth / device-presence sense of any kind.** `grep -i "wifi|ssdp|bluetooth|proximity|zeroconf|upnp|netsh wlan|lan scan"` → the only hits open Windows Settings panes (`agent.py:5920-5924`). No device-list key in `config.DEFAULTS` (`config.py:13-101`).
- **No continuous screen capture.** Only on-demand acts (`tools/screen.py:20-27`) plus a 2-hourly proactive timer that is **default-off** (`SPONTANEOUS_INTERVAL_MS` `agent_gui_qt.py:222`, `SPONTANEOUS_THOUGHTS_ENABLED: False` `config.py:95`).
- **No system/loopback audio, deliberately.** `voice.py` rejects virtual input devices (`_VIRTUAL_INPUT_HINTS:37`, `_is_virtual_input:80`) and refuses a loopback default (`:177`); `config.py:85` says auto-pick skips VB-Audio/CABLE. This is a prior decision, not an omission.
- **No password-field or credential-manager masking in the screen path.** `screen_copilot.py` redacts *audit keys* only (`AUDIT_RAW_KEYS:55-76`, `_redact_audit_value:564`); `uia_control.py` has none. The only PII regexes in the repo are Telegram-export-scoped (`telegram_scrubber.py:20-40`).
- **The task ledger holds no goal body that the prompt can see.** `SCHEMA_VERSION = 3` with `MAX_GOAL_CHARS = 4000` (`task_ledger.py:15`, caps `:39-44`), but `grep -n "focused_task_id" *.py` hits only `task_ledger.py` and `agent_gui_qt.py`; `_build_plan_prompt` injects memory facts and learned lessons (`agent.py:2250`) and nothing from the ledger. A "standing goal" today cannot survive into the next turn's context except as transcript text.
- **~~Two outbound channels are ungated against the repo's own Phase 6 standard:~~** resolved across 2026-12-13 and 14 (P10). `typefully_tool` publishes only behind `kind="typefully"` with a 3/turn cap, `whatsapp_tool.send_message` behind `kind="whatsapp"` (`whatsapp_tool.py:120`), and the Instagram gateway behind `kind="instagram"` with a sliding 10/hour window on every path, including the one that had neither (`gateway.py:234`). Gmail and Calendar were already there (`agent.py:5283-5300`, `:5485-5499`). What is **still** true: there is no shared helper holding that shape, so each channel re-states its own constants.
- **No A/B arm support in the eval harness.** `evals.py` has per-case `diff_runs` (`:456`) and multi-repeat `summarize_selection_runs` (`:326`), but the only two-arm record in the repo is `docs/reports/item86-oracle-probe-2026-12-09.json`, and **its generator is not in the tree** (`grep -rln "item86|oracle_probe|weak_arm" scratch/*.py` → nothing). The comparison method is unrepeatable.
- **Runs are not indexed.** `_find_run` is a substring glob (`evals.py:474`). There is no queryable history to build a promotion rule on.

### 1.2 Documentation drift — trust the code

- The published wiki's `/Architecture Overview` still says *"Every available tool remains visible to the model"* (lines 125, 526) and *"Full tool catalogs improve model capability but raise token costs"*. That was true before Phase 2. As of `prompt_router.py:263` the default mode is `retrieval` with **K=8** and **≤20 rows**. Fix the wiki page, not the code.
- Same page, `/Tool Systems` line 162, says "22 of the 23 registered tools" carry a brief. That counts the `ToolSpec`-migrated subset, not the 138-entry catalog. A reader will take it for the whole tool surface.
- `agent.py:1831` `_tool_routing_mode` **fails open to `"all"`** on unparsable config. Under a retrieval roadmap that is a payload cliff one typo away, and it contradicts the fail-closed convention used everywhere else (`kali_bus.py:92-106`, `agent.py:1463`). Revisit in Phase 11.
- The module card for the GUI layer names a **`gui_hud.py`** that does not exist in this tree (`find -iname "*gui_hud*"` → only `scratch/gui_hud_shot.py`). The HUD is `hud_core.py` (`ReactorHud:348`, `PetWidget:898`) plus `StateBar` inside `agent_gui_qt.py:3461`. Any phase that needs to surface state should target `StateBar`, not a phantom module.

---

## 2. Constraints that shape every phase

**2.1 `read_only=True` is the only reason background turns are safe today.** `event_bus.py:262-276` forces it. Any phase wanting autonomous *writes* must either keep that or introduce an explicit, code-enforced, per-source grant — and the grant must not become reachable from a prompt (`agent.py:2070-2123` mutates the turn allowlist; it is the escalation ladder to protect).

**2.2 The prompt has ~2,170 estimated tokens of headroom, and it is shared.** Guards bind at 6,100 est (static) / 6,500 (full-profile) against a 7,800 production wall. Registry descriptions embed the whole `input_schema`, so every new cluster row and every injected block spends the same budget. New senses must expose **one row with actions**, never N rows — the Phase 1 lesson.

**2.3 The eval noise floor is larger than most deltas you will want to claim.** Recorded: 8 of 49 textually identical cases flipped between two runs; a ±0.04 band on a fixed denominator; and the 2026-12-09 "anchor 0.5708 vs K=8 0.7323" pair sits 11 commits apart on different routers, so it measures nothing. Any promotion gate that cannot beat its own repeat variance is theatre. See `config.py:28-32` (same-commit A/B requirement) and `prompt_router.py:264-266`.

**2.4 `selection_v2`'s published numbers are stale.** 0.683 / 0.067 predates the action-resolving scorer, and 7 of its 61 cases expect `files` with an explicit action. Re-measure before citing; frozen suites are never edited to make a run pass — a new version is added.

**2.5 The shell is one window and the backlog outranks this document.** `KESTREL_FOLLOW_ON_TASKS.md:80,95,96,145` forbid a second main window, a splitter, and Focus Mode. Task 1 (natural voice) and Task 2 (memory constellation) are the user's main stream; if a phase here collides with them in a working session, **the backlog wins.**

**2.6 `agent.py` is 7,900+ lines and `agent_gui_qt.py` is 8,900+.** New capability lands in its own module and registers a row, per the Phase 5 tool-per-file layout. No bulk rewrite rides along with a feature.

---

## 3. What "more powerful" means measurably here

The closed roadmap's scoreboard still governs, and its conclusion still holds: **reach is capped by selection accuracy, not capability count.** This document adds three axes, because the phases below are about *when the agent acts* and *whether it gets better unattended* — neither of which the old metrics can see.

| Metric | Source | Direction | Notes |
| --- | --- | --- | --- |
| Tool-selection accuracy on a fixed eval | `evals.py:273` | ↑ | always quote `pass_rate` + `scored_cases` beside it |
| Tool chars per turn | `tools_payload.py:67-109` | ↓ | |
| Turns needing `request_tool` recovery | §5.3 of the closed doc | < 5% | **still unmeasured — needs a paid run the user approves** |
| False "done" claims blocked / observed | `verification_adapter.py:1042-1059` | ↓ | |
| Undoable actions as % of `write`-class | closed roadmap §7.2 | ↑ | |
| **Unattended turns that needed human rescue** | new: nightly report (§4 P12) | ↓ | the honesty metric for autonomy |
| **Unattended cost per useful artifact** | new: run record | ↓ | tokens + wall-clock per lesson/skill/finding produced |
| **Interventions the user rejected** | new: presence model (§4 P13) | ↓ | a "helpful" agent that interrupts 3× too often is a worse agent |
| **Replay success rate after UI drift** | new: macro gate (§4 P14) | ↑ | the only number that distinguishes muscle memory from a broken recording |

The framing to keep: the previous roadmap traded **reach against reliability**. This one trades **autonomy against trust**, and trust is the current bottleneck. An agent that acts while you sleep is only an asset if you can prove what it did, that it cost what you expected, and that it stopped when it should have.

---

## 4. Phases

Order is load-bearing. 10-11 are cheap and unlock honest measurement; 12 is the signature capability; 13-15 are the visible "powers"; 16-17 need a ruling, not just a build; 18 is a recommendation not to.

### Phase 10 — Close the outbound gate gap (small; do this first)

**Goal:** every channel that can reach a human outside this machine uses the same four-step shape Gmail already proved, with the cap counted in code.

**Verified state:** Gmail and Calendar implement preview → forged-`confirm` refusal → cap-before-dialog → `kali_bus.request_action_approval` → counter-increment-on-approval (`agent.py:5283-5300`, `:5485-5499`). Typefully has none of it (`typefully_tool.py:18`, key `TYPEFULLY_KEY` `config.py:46`). WhatsApp has none (`whatsapp_tool.py:102`). Desktop toasts have none and need none (`agent.py:4213-4219`). Instagram's cap exists but is inline arithmetic (`gateway.py:217-220`).

**Design:** extract the shape that is already duplicated twice in `agent.py` into one helper (say `outbound_gate(tool, kind, objective, actions, limit, counter)` in a new small module) and route gmail/calendar/typefully/whatsapp through it. Do **not** invent a new approval mechanism; `request_action_approval` (`kali_bus.py:108`) with its scrubbing (`:126-169`) and no-listener-means-no default (`:92-106`) is the contract.

**Build steps:**
1. Write the failing test first: `typefully post_to_social` with no approval listener must return a refusal, not a publish. Then make it pass.
2. Same for `whatsapp send_message`.
3. Lift the gmail/calendar limit constants into a per-channel table with a shared turn-boundary reset beside `reset_gmail_sends()`.
4. Give Instagram's inline cap a test that proves the window slides (10 sends in 3600 s, not 10 per hour on the hour).
5. Mutation-check: removing the preview gate, the cap, or the approval check must turn the expected legs red for **each** channel, not just one.

**Gates:** all four channels refuse a forged `confirm`; each has a code-counted per-turn cap; each increments only on approval; the verification adapter refuses a "posted"/"sent" claim without a channel receipt for the two new ones (mirror `_DELIVERY_RECEIPT:776`); per-module sweep clean against the recorded baseline; `python -c "import agent"` succeeds.

**Risks:** low. The one to watch is over-gating — a human approval per toast would make the agent unusable, so the rule is *only* channels that reach a third party.

**Landed 2026-12-13.** Typefully is gated in `_skills_publish` (`agent.py:8740`) with `TYPEFULLY_PUBLISH_LIMIT = 3` (`:8713`) reset beside `reset_gmail_sends()`, and the ask is a leading token — `execute|<text>[|<when>]` — because `publish` already splits its input into three positional parts and an object payload would have loosened the `skills` schema for nine unrelated acts. Every other leading verb, including the `post` that used to publish, now previews. Evidence follows the gate: `_post_to_social` (`verification_adapter.py:159`) credits only the `execute` spelling, and `_verified_typefully_publish` (`:856`) requires the `Draft <id> …` receipt, so a preview, a denial and an id-less success all fail to support "I published". `kali_bus.APPROVAL_TITLES` gained `typefully` and `whatsapp`.

**Premise correction — WhatsApp was not a live risk.** This section asserted "WhatsApp has none (`whatsapp_tool.py:102`)". True, and moot: nothing outside `whatsapp_tool.py` imports it, it has no `VALID_TOOLS` row and no cluster action, so the model cannot reach a send today. The gate was therefore placed at the function boundary (`whatsapp_tool.send_message(contact, message, execute=False)`, `:120`) rather than inventing a dispatcher cap for an unwired module — the ask arrives with the row whenever one is added. Instagram's sliding window (step 4) and the shared `outbound_gate` helper (step 3, Design) were **not** built; gmail/calendar/typefully still each carry their own three constants, which is a duplication worth one refactor when a fourth channel actually lands.

**Found re-reading this phase 2026-12-14, not fixed at the time (parked by ruling, closed the same day — see the next block).** Two things the section above does not record. (1) `gateway.py` has **no test module at all** — `grep "import gateway" tests/` is empty — so the only path that messages a human from an unattended poll has never been exercised, including the cap at `gateway.py:217-220` whose list-pruning is the whole sliding window. (2) `send_to_self` (`gateway.py:233`) calls `client.direct_send` **without `_can_send()` and without the approval relay**: the cap lives in `_send`, and this is a second, uncapped door. It has no caller anywhere in the repo today — verified by grep — so like WhatsApp it is a loaded gun rather than a live risk, and the fix belongs with step 4: gate or delete it before anything learns to call it.

**Landed 2026-12-14 — the second door is closed (step 4 and the `send_to_self` fix).** One funnel now: `_deliver` (`gateway.py:234`) is the only place in the module that touches `client.direct_send`, and both `_send` (`:276`) and `send_to_self` (`:279`) delegate to it, so a method added later has no shorter path. Inside it the order is empty-text refusal → a length bound (`:248`) → window (`:228-232`, now the named `SEND_LIMIT`/`SEND_WINDOW_SECONDS` at `:45-46` instead of inline arithmetic) → `kali_bus.request_action_approval(..., kind="instagram")` (`:261`) → send → **count only on success**. The length bound is `kali_bus.MAX_TOKEN_CHARS` (300, `kali_bus.py:43`): a longer reply would render in the dialog as its first 300 characters plus an "omitted" marker, so a yes on it is not a yes on the message — it is refused instead, before a slot is spent. `kali_bus.APPROVAL_TITLES` gained `instagram` (`kali_bus.py:338`), so the window reads "Instagram message approval" rather than the generic frame.

**The behaviour change, said plainly.** Replies are gated too, which is what "no Instagram path bypasses the gate" costs: the relay is fail-closed, so with no GUI listener attached — or while a nightly cycle is live — an inbound DM is read, answered, and **not sent**, after the 120 s timeout or immediately. Unattended auto-reply from Instagram is therefore switched off by this change; the module docstring's old promise ("Only replies to inbound messages") was true of intent only, and the reply path had a cap but no consent, which is how a stranger's DM could pull an agent answer out of the machine ten times an hour. Restoring that convenience needs a ruling and a shape that does not weaken the gate — a thread allowlist, say — not an exemption written into `_deliver`. Two consequences of the same choice: a denial or a failed send spends no window slot, so an hour of nos cannot lock the channel; and a denied reply is no longer appended to `conversation_instagram.json` (`:224`), because the history feeds the next turn and an unsent answer would read as one already given. The ask also parks the poll thread for up to its 120 s timeout, so an unanswered dialog delays the rest of that pass — ten an hour is the ceiling the window already puts on that.

**Gate results.** `tests/test_instagram_gateway.py` is the module's first test file — 24 legs, green: the window slides and is not reset by a fresh send, ten allowed and the eleventh refused before a dialog opens, denial/no-listener/failure/over-length all cost nothing, the text shown is the text that goes out, `send_to_self` asks and shares the window, and one structural leg asserts that every `self.client.direct_send(` call site in the file sits inside `_deliver`. Mutation evidence (`scratch/gateway_mutation.py`, **15/15 caught**, bytes restored): the shipped bypass back = 6 red, cap removed = 4, limit 1000 = 6, window shrunk to a minute = 2, approval removed = 7, wrong `kind` = 3, empty-text guard removed = 4, denial costs a slot = 4, failure costs a slot = 1, a sender call outside the funnel = 16, text truncated after the yes = 1, reply sent to `user_ids` = 1, denied reply recorded anyway = 1, dialog bound removed = 1, wrong dialog title = 2. Adjacent suites: `tests.test_kali_bus` (49) and `tests.test_whatsapp_gate` (7) green with the new table row; `python -c "import agent"` clean. Full per-module sweep (`scratch/full_sweep_phase10.txt`, 156 modules): **147 OK**, three anomalies — `test_autonomous_task_integration` 1 failure at 112 s, `test_verification_adapter` 1 failure at 983 s, `test_python_sandbox` no summary inside the loop's 1500 s cap. All three were green solo and sequentially (`scratch/rerun_phase10_reds.txt`): 38/38 at 95 s, 37/37 at 822 s, 101/101 at 1390 s. Both red legs are real-subprocess sandbox legs running inside a loop that had already doubled their wall time, so the attribution is contention, and neither module imports `gateway` or `kali_bus`; the sandbox module is byte-identical to the baseline commit (`git diff 220e14f -- tests/test_python_sandbox.py` is empty), though it collected 101 legs against the older sweep's 100 — unexplained, and outside this slice. Tests redirect the four `AgentMemory` paths and patch `Client`, so nothing logs in and the operator's real `ig_activity.log` is untouched (its mtime predates the run).

**Not built, and what this does not cover.** Step 3's shared `outbound_gate` helper stays deferred until a fourth gated channel lands; gmail/calendar/typefully still carry their own constants. The GUI reaches the gateway only through `/ig status` and `/ig restart` (`agent_gui_qt.py:6564-6583`), so `send_to_self` still has no caller — this closes the door rather than wiring it. `instagrapi` is **not installed** in this venv, so the real `direct_send` signature was never exercised: the legs pin the call shape the shipped code already used (`thread_ids=` for a reply, `user_ids=` for a note to self), and a live send has not been tested end to end.

### Phase 11 — Make the scoreboard queryable and comparable (medium)

**Goal:** turn the eval from a script that writes JSON files into an instrument a promotion rule can depend on. Nothing in Phases 12-17 is trustworthy without this.

**Verified state:** runs land at `RUNS_DIR/<timestamp>_<run_id>[_aggregate].json` (`evals.py:373`), are found by substring glob (`:474`), scored by `_score_results:273`, aggregated across repeats by `summarize_selection_runs:326` (which already yields `flip_rate`, `mean_*`, `worst_*`), and compared per-case by `diff_runs:456`. There is no two-arm runner and no index. `tests/test_eval_suite.py:637` pins the CLI metric names. *(Superseded 2026-12-14 by the Landed note below: an index, an arm runner and a variance guard now exist; the line above describes the tree this phase was written against.)*

**Design:** three additions, all offline-capable, no provider spend to build.
- **Index:** a `runs.jsonl` append-on-write beside `_write_run`, carrying `{run_id, timestamp, suite, commit, provider, routing_mode, k, repeats, pass_rate, scored_cases, format_miss_rate, flip_rate}`. Queryable history is the feature.
- **Two-arm runner:** `python -m evals --compare <commitA> <commitB> --suite <name> --repeats 3`, which forces both arms onto the **same commit tree, same case slot count** — because the recorded 2026-12-09 failure was exactly comparing arms 11 commits apart. This replaces the unreproducible oracle-probe report.
- **A floor, not a score:** every reported accuracy must be emitted with `pass_rate`, `scored_cases`, `format_miss_rate` and the flip count, and the tool must **refuse to call a delta a win** unless the delta exceeds the measured repeat variance.

**Build steps:**
1. Re-measure `selection_v1` (frozen) and `selection_v2` (61 cases) with the action-resolving scorer, 3 runs, same commit. Publish to `docs/reports/eval-baseline-<date>.json`, matching the dated-file convention already in `docs/reports/`. **This is the first paid run of this roadmap and needs explicit user approval before spending.**
2. Rehearse it offline first with a stubbed provider and every shipped case through the scorer, coercing tool input to string — a paid run previously aborted mid-way on a non-string model return.
3. Add the index, the runner, the variance guard.
4. Cut `selection_v3` only if step 1 confirms a fixture confound is still loading the number (the deictic-case problem: "the screenshot I just took" can only be answered by asking, which scores as a miss).
5. Decide and record what `_tool_routing_mode`'s fail-open at `agent.py:1831` should do — this document's position is fail-closed to `retrieval`, matching `prompt_router.py:370`'s raise-instead-of-hide convention. **This is a user decision (§7 item a).**

**Gates:** the same tree run twice reproduces the same conclusion (no flip-flop on "did this change help"); a stubbed-provider run costs zero tokens; the variance guard demonstrably rejects a synthetic +0.01 "improvement"; the oracle-probe shape now has a generator **in the repo**.

**Risks:** the eval is only 61 cases, so "statistically meaningful" is aspirational here. Mitigation is to report bands, never points, and to grow the suite only in versioned additions.

**Ruled 2026-12-13: deferred, and no paid run.** "Do NOT spend money on a paid eval run right now. We will defer Phase 11 until we actually need to measure a change." So step 1 (the 3 × 61 re-baseline, §7 item f) stays unspent, and every number this document quotes from 2026-12-09/12-10 remains the standing figure until a change actually needs measuring. The offline half of this phase — the `runs.jsonl` index, the two-arm runner, the variance guard — was not ruled out; it just has no reason to be built yet, since there is no candidate change to compare.

**Landed 2026-12-14 — the offline half, still unspent.** The ruling's waiting condition has arrived: Phase 12 ships auto-injected lessons, so a candidate change exists and has to be measurable before anyone pays to measure it. Steps 2 and 3 are built; step 1 (paid), step 4 (`selection_v3`) and step 5 (§7 item a) are untouched.

- **Index:** `_write_run` (`evals.py:530`) appends one row per run to `evals/runs/runs.jsonl` (`_index_path:418`), beside the run JSON files it indexes. Row shape is `INDEX_FIELDS:409` — `run_id, timestamp, suite, arm, commit, force_provider, repeats, pass_rate, selection_accuracy, scored_cases, format_miss_rate, flip_rate, aggregate, lesson_chars, stubbed, routing_mode, k, file`. Queryable through `read_index:462` / `find_runs:488`, rebuildable through `reindex:502`, which dedupes by `run_id` so the 62 runs predating the index came in without double-counting. A torn last line is skipped rather than failing every query; an index that cannot be written sets `index_error` and keeps the measurement.
- **Arms:** `arm_spec:662` validates the levers when the arm is *named* (bad routing mode, `k <= 0`, non-boolean lessons, non-callable stub all raise), `use_arm:700` applies them by wrapping `config.load_config`, `experiential_memory.learned_lessons_block` and `agent._call_llm`, and `run_arm:774` reads the levers back through the agent's own accessors **before the first case goes out** and refuses the run if they did not take. Nothing is written to config.json — a crashed arm must not leave the assistant routed differently.
- **Variance guard:** `variance_band:835` starts at the measured `NOISE_BAND = 0.04` (`:35`) and only grows, raised by any arm's own `flip_rate` or its mean-to-worst spread. `comparability:856` blocks a subtraction across differing suite, commit, provider or `scored_cases`; `compare_runs:879` returns `win` / `loss` / **`noise`** / `incomparable` and quotes `_floor_fields` (pass rate, denominator, format-miss rate, flip count, commit) on both sides rather than a bare number. `main:1225` maps the verdict to an exit code — 0 win, 1 noise, 2 loss, 3 incomparable — so a promotion rule can read status instead of prose.
- **Oracle generator:** `oracle_probe:987` regenerates `docs/reports/item86-oracle-probe-2026-12-09.json` from the tree at zero cost. Republished as `docs/reports/oracle-probe-2026-12-14.json`, and it reproduces the hand-made numbers exactly: `complete` 56/56, `weak` 52/56 = 0.9286, and the four `weak` misses are precisely the four cases carrying `expected_input_contains`.

**Gate results.** *Same tree twice reproduces the conclusion:* the same stubbed arm run twice on one commit compares as `delta 0.0 → noise`, both directions. *A stubbed run costs zero tokens:* the whole `selection_v2` suite runs under `--rehearse` with `agent._call_llm` replaced; every test module in the suite additionally patches the real transport to raise, so a leak fails the run rather than billing it. *The guard rejects a synthetic +0.01:* 0.8571 → 0.8671 on identical metadata comes back `noise`, and a worsening of the same size is `noise` rather than a regression. *The oracle shape has a repo generator:* above. 45 legs in `tests/test_eval_scoreboard.py`, all red-then-green under a 20-mutation sweep (`scratch/scoreboard_mutation.py`, untracked; 20/20 caught, including "noise band dropped to zero", "commit differences ignored" and "a silent arm still scores"). The free rehearsal of the whole path over the shipped suite is `scratch/scoreboard_rehearsal.py`, also untracked.

**What the index found immediately.** Two recorded runs on the *same* commit `929c5c3`, eleven minutes apart, published 0.6098 and 0.6757 selection accuracy — with denominators of 41 and 37. Under the new rule they are `incomparable`, not a 6.6-point swing: `selection_accuracy` divides only by cases that chose a tool, so what moved was partly how often the provider chose one. That is the 2026-12-09 failure mode in miniature, and it was invisible while comparisons were prose.

**Not proven.** The ±0.04 band is inherited from a 49-case observation on 2026-12-09 and has not been re-measured across 61 cases or under the collapsed action-addressed scorer; re-measuring it is exactly what step 1 costs money to do. The rehearsal arms measure the harness, not the agent — a `fixture-echo` arm scores 1.0 by construction. `run_arm` has only ever been executed against stubs, so the paid path through an arm (real provider, real retrieval ranker) is unrehearsed end to end, and `--repeats>1` under an arm has not been run at all.

### Phase 12 — The nightly cycle: go to sleep, wake up better (medium-large)

**Goal:** the signature power. Unattended, the agent distils lessons, exercises the curriculum generator, and produces a morning artifact — while being forbidden to touch anything outside the machine.

**Verified state:** every ingredient exists and nothing composes them.
- Lesson distillation: `experiential_memory.py` reads `AgentMemory/evals/traces/*.json` (`:61`), extracts 1-3 rules (`extract_lessons:302`), stores them as `kind="lesson"` (`:214`), injects capped at **500 chars** (`MAX_INJECT_CHARS`, `:28-35`, clamp `:343`), consumed at `agent.py:2250`. It is driven by a **QTimer inside the GUI process** (`agent_gui_qt.py:5267-5282`, `LESSONS_INTERVAL_MS = 24h`, startup delay 10 min, `:210-211`) — so it only runs while the window is open.
- Curriculum generation: `self_curriculum.run_curriculum` (`:848`) writes a challenge plus a draft `SKILL.md` into **quarantine** (`_write_quarantine:805`), never into `skills/`, with `MAX_ATTEMPTS = 3`, `MAX_STEPS = 12`, and byte caps at `:33-39`. Manual only (§1.1).
- A runner that starts turns unattended: `scheduler.py:278` → `_on_scheduled_trigger` → `_start_agent_turn` (`agent_gui_qt.py:9149,9166`), with tray persistence documented as exactly that mechanism (`tray.py:1-10`, native `QSystemTrayIcon` at `agent_gui_qt.py:8774`).

**Design:** one new module `nightly.py` with a `run_nightly_cycle()` that the scheduler calls, plus a report file the GUI surfaces in the existing `StateBar` (`agent_gui_qt.py:3461`) — **no new window, panel, or splitter** (§2.5).

Hard requirements, all enforced in code:
- **Zero outbound sends.** Every channel from Phase 10's gate table refuses unconditionally during a cycle, independent of the approval relay, and the refusal is logged. Do not rely on `read_only=True` alone: the event-bus flag is not on the scheduler path.
- **Zero writes outside its own stores.** Ruled 2026-12-13: a cycle "may only read, analyze, and write to its own internal memory/quarantine". So the allowed roots are `AgentMemory/lessons`, `AgentMemory/quarantine`, and `AgentMemory/nightly` — no file tool, no config write, no macro save (which is why P14's learner must stay human-approved even here), and the ceiling belongs in code rather than in the cycle's prompt.
- **Ceilings:** max LLM calls, max tokens, max wall-clock, max artifacts written. `MAX_STEPS_PER_TURN = 30` (`agent.py:260`) is a per-turn cap, not a per-night budget; add the latter.
- **Quarantine in, human out.** Lessons and skill drafts land in the stores they already land in (`memory` lessons, skills **quarantine**). Promotion into `CORE_RULES`-adjacent prompt text requires the user, exactly as `self_curriculum` already refuses to write `skills/`.
- **A morning changelog:** what ran, what it cost, what it proposed, what it refused, and the Phase 11 numbers if the eval leg ran. The artifact is the point — an unattended cycle you cannot audit is a liability.
- **Kill switch honoured.** The `Ctrl+Alt+Shift+Esc` guard (`os_control.py:241-360`) aborts a running cycle, and one cycle runs at a time (single-flight, like `CopilotBusy` at `screen_copilot.py:2016`).

**Build steps:**
1. `nightly.py` with a pure orchestration core that takes injected callables (`llm`, `sandbox`, `clock`, `budget`) so every leg is testable without a provider, matching how `run_curriculum` already takes `llm`/`sandbox`/`loop_factory`.
2. Freeze the outbound channels for the cycle duration; prove it by attempting a gmail send from inside a cycle in a test.
3. Wire `run_curriculum` in behind a config default of **off** (`self_curriculum.py:848` finally gets a production caller).
4. Move lesson distillation behind the same entry point so it runs headless, not only under a Qt timer.
5. Emit `AgentMemory/nightly/<date>.json` + a one-line summary; surface `NIGHTLY // <state>` in the existing `StateBar`.
6. Add a `SLEEP` config block: enabled, hour, token ceiling, step ceiling, outbound policy.

**Gates:** with providers stubbed, a full cycle completes deterministically; real run cost ≤ configured ceiling and the report states actuals; a refused outbound attempt appears in the report; killing the cycle mid-run leaves no partial lesson and no orphaned quarantine dir; the cycle is reproducible from the report alone; sweep clean.

**Risks:** the honest one is that nightly distillation degrades selection accuracy by stuffing the prompt with mediocre rules — the 500-char cap is currently the only defence (`experiential_memory.py:28-35`). This is why Phase 11 comes first: the cycle's output must be *measurable* before it is allowed to accumulate, and a bad batch must be revocable in one command. Second risk is silent cost creep; mitigated by ceilings in code plus the morning actuals line. Third: the GUI-process dependency means a crash mid-cycle — hence "no partial lesson".

**Landed 2026-12-13** (`4322725`, `nightly.py` + `tests/test_nightly.py`, design at `docs/superpowers/specs/2026-12-13-nightly-cycle-design.md`). The trigger is **not** a new scheduler: it is one reserved cron row whose request literal is `nightly.SENTINEL` (`nightly.py:33`), installed by `ensure_job:368` and routed away from `_start_agent_turn` in `_is_nightly_sentinel` (`agent_gui_qt.py:5281`) → `_start_nightly_cycle:5295`, because reaching the turn path would hand the cycle the full tool surface it is banned from. Since cron dedupes on `last_fired_minute` and therefore back-fills nothing, boot runs a bounded catch-up instead (`start_nightly_boot:5254`, gated by `due_catchup:337`). Four legs run in order — `inventory`, `payload`, `lessons`, `curriculum` (`LEG_ORDER:43`, `LEGS:483`) — each taking injected `budget`/`llm`/`clock`, with `Budget:221` and `CountingLLM:273` as the cycle's only route to a model; ceilings come from the new `SLEEP_*` block (`config.py:104-118`), not from prose. The kill switch is honoured between legs (`_abort_requested:293` → `os_control.kill_switch_active()`, checked at `:630`), one cycle holds a `BoundedSemaphore(1)` slot, and the report is written temp-then-replace (`jail_write:202`) so a mid-write abort cannot corrupt the file the morning line is read out of.

**Zero outbound is enforced at the choke point, not per channel.** All ten gated kinds funnel through `kali_bus.request_approval`, so one guard clause there (`_nightly_refusal`, `kali_bus.py:92`, called at `:118`) refuses instead of asking while a cycle is live: no dialog can reach a sleeping user, no 120 s block, and each refusal is recorded in the report with its kind. The test drives this from inside a leg — it attempts a gmail and a whatsapp approval mid-cycle and asserts both come back `False`, nothing reached the listener, and both rows appear under `refused` — which is the §7(c) ruling made checkable rather than hoped for.

**Premise corrections.** (1) The Design block's allowed roots named `AgentMemory/lessons`, which does not exist: lessons are `kind="lesson"` rows in the memory store. `allowed_roots` (`nightly.py:170`) is therefore `AgentMemory/nightly`, `facts.json`, `learned_rules.json`, `task_ledger.json`, and the curriculum quarantine dir — still no `skills/`, no macros, no config, no document directory. (2) The curriculum leg ships **refused by design** (`CURRICULUM_DEFERRED:41`): `self_curriculum` writes challenge sandboxes under `SANDBOX_ROOT`, outside that jail, so wiring it as step 3 assumed would have broken step 1's ban. The leg reports the refusal and a test proves it stays refused even when docker answers. (3) Step 5's `NIGHTLY // <state>` StateBar mode was **ruled out** — the user is asleep. Results land as a closed row in the task workspace (`_write_ledger_task`, verdict carried in the title) plus one chat line from `morning_line:722`, written *before* the JSON so the report on disk carries its own task id. (4) Step 4's "move distillation behind the same entry point" meant **deleting** the GUI `QTimer` (ruling 2), not duplicating it: `LESSONS_INTERVAL_MS` is gone from `agent_gui_qt.py`, and `should_extract` (`experiential_memory.py:316`) with `LESSON_INTERVAL_SECONDS:35` now belongs to the cycle alone. Catch-up windowing was added to `read_successful_traces:86` as a `max_age_seconds` filter, and it measures age from the trace body rather than mtime (`_trace_time:123`) because `label_trace` rewrites files and would date a month-old trace as fresh.

**Live dry run 2026-12-13, providers unstubbed** (`python -m nightly catchup`): status `ok`, 1 DeepSeek call, 76 metered tokens, 3.14 s, `+3 lessons` over 24 stored, 0 refused, 0 errors, report at `AgentMemory/nightly/2026-12-13.json` and a closed `Nightly distillation …` task in the workspace. It cost what the ceiling said it would and the morning line reproduced from disk. **It also found three defects the stubs could not**, all fixed in the same slice:

1. The task title read `0 calls` on a night that made one, and would have read `0 refused` on any night, because both numbers were settled *after* `_write_ledger_task` ran. Budget and seconds now land in the report first (`run_nightly_cycle:603`), and the title counts live `refusals()` — each pinned by a leg that is red against the pre-fix module.
2. **One file per date meant a second cycle destroyed the first record** — a boot catch-up and the 03:30 row share a day, and the audit trail silently became whichever ran last. `report_name` (`nightly.py:518`) now stamps the run's own start time; verified live, where the earlier report survived alongside `2026-12-14T000016.json`. `MAX_REPORTS = 14` therefore counts cycles, not nights.
3. The morning line said `25 fresh traces` about a night that distilled **19**. The inventory leg counts files by mtime (cheap across 1,367 of them) while distillation counts by the timestamp inside the trace, and re-labelled traces make the two disagree. The summary now reports the distilled count when the lessons leg ran, and `inventory.window_basis` names the basis of the other number.

Two things the run made visible. (1) The artifact ceiling was spent by lesson rows *and* by the workspace task, so the record was the thing that ran out — fixed below. (2) The auto-injected block is already at **442 of the 500-char cap** with 24 lessons stored, unchanged since — the cap is doing the work §0 rule 8 said the scoreboard should have been measuring.

**Fixed 2026-12-14 — a productive night no longer deletes its own record.** `SLEEP_MAX_ARTIFACTS` (`config.py:115`, default 4) gated exactly one thing: whether the cycle wrote its workspace task (`nightly.py:662` before the fix, `:680` after). The lessons leg charged `len(added)` first (`:472`), and `experiential_memory.MAX_NEW_RULES` is 3, so the default ceiling was **3 lessons + 1 record with zero slack** — the best night of the month was the night that left `ledger_task: ""` and an `"artifact"` refusal. Any operator who lowered the ceiling to 3 or less lost the record every night, silently, and the one place a refusal was visible was the report nobody reads because the task is missing.

- The audit trail is out of the ceiling's reach: the task row (`run_nightly_cycle:680`) and the report file are one fixed write per cycle, and a fixed cost charged against a work ceiling is what starved it. `MAX_NEW_RULES` caps what a night can add, so nothing unbounded was ever being protected against.
- The ceiling now binds the **work** instead: `leg_lessons:442` refuses to distil once it is spent (`:452`), returning `skipped / "artifact ceiling spent"` before the trace window is read or a metered call is spent. Lowering `SLEEP_MAX_ARTIFACTS` now buys what its name says — fewer writes — rather than less evidence.
- Deliberately **not** in `Budget.spenders():248`: that list is what flips a night's status to `ceiling`, and a cycle that finished its work inside every real limit must not be filed as a stopped night. The overage is reported as `budget.actuals.artifacts > ceilings.artifacts` instead.

Pinned by 5 new legs in `tests/test_nightly.py` (`ArtifactCeilingTests`: a ceiling-filling night writes the task, an over-ceiling night is still recorded with the overage visible, a spent ceiling stops the distillation and not the record, the record costs no slot, and the configured ceiling is the one the leg consults — the last proven with no injected `Budget`, so it measures the wiring rather than the assignment). Mutation-checked 8/8 (`scratch/nightly_artifact_mutation.py`, untracked; the restored bug turns 4 legs red, deleting the pre-check turns 2, `spend_artifact` → no-op turns 3). Suite: 65 OK, plus `test_experiential_memory` 39, `test_approval_gate` 17, `test_task_ledger` 21, `test_tasks_cluster` 97, and `import agent`. **What this does not fix:** the 03:30 cron fire and `start_nightly_boot` are still stub-only evidence, and the ceiling still cannot stop a night mid-distillation — `extract_lessons` writes what `MAX_NEW_RULES` allows and the leg charges after, so the honest reading of the knob is "the smallest bound that bites", not "a hard stop".


**Still not exercised.** No real 03:30 cron fire inside the GUI process with the tray resident, and no boot seam run for real: the cycle above was driven through `python -m nightly` in a terminal, so `start_nightly_boot` and the sentinel routing are proven only by their stubbed legs in `tests/test_experiential_memory.py`. The first real night is still the evidence for those.

### Phase 13 — Presence and the interruption model (small-medium; the cheapest "magic")

**Goal:** Kestrel knows whether you are at the machine, whether you are free, and routes output accordingly — and mostly chooses *not* to speak.

**Verified state:** no environment sense beyond 30-second CPU/RAM/battery polling that fires one toast and exits the thread (`system_watcher.py:12,14,52-60`), the file watcher with 3-second dedupe (`watcher.py:29`), and the default-off 2-hourly spontaneous thought (`agent_gui_qt.py:222`, `config.py:95`). **Nothing** detects a device, a network, or whether you are in the room (§1.1). The output side is real: Kokoro TTS (`voice_output.py`), toasts (`agent.py:4213-4219`), chat (`chat` remains excluded from the batch path).

**Design:** one new module `presence.py` exposing **one cluster row** `presence` with actions `state` / `where` / `quiet` (read_only except `quiet`, which is `system_control`), so §2.2's payload ceiling is respected. It registers as a new `EventBus` source type, which means `event_bus.py:41-64` validation gains a branch — keep the forced `read_only=True` on the resulting turn (`:262-276`).

Signals, cheapest first:
1. **Input idle** — last keyboard/mouse event via Win32 `GetLastInputInfo`. No new dependency to install for this if it can be done with `ctypes`; if `requirements.txt` must grow, ask first (`KESTREL_FOLLOW_ON_TASKS.md:97` forbids silent package installs).
2. **Session state** — lock/unlock and display-off events; already the difference between "away" and "present but busy".
3. **Calendar proximity** — `calendar_tool.py:256,282` already read events; "in a meeting 5 minutes from now" is derivable today.
4. **Device presence** — LAN/ARP or paired-device reachability for "my phone is home". **Unknown:** whether the user's home network layout supports a stable device list, and whether a cheap SIM changes it. Probe `config.DEFAULTS` shape only; never token files.

Then the policy: `interrupt_gate(level, reason)` consulted by the three places Kestrel speaks on its own — spontaneous thought, event-bus results, TTS. Default **suppress**, not allow: a proactive feature that requires opt-in to be quiet is the wrong default.

**Gates:** with the policy set to `busy`, a spontaneous thought and an event-bus notification are both suppressed and the suppression is *logged with its reason*; with `available`, both arrive; TTS reroutes to toast when a headset is absent; the presence cluster is one row in `tools_payload.py` output and ≤ 20 rows still exposed; no screen content, no audio, and no keystroke is ever persisted by this module.

**Risks:** presence inference is surveillance-shaped even when it helps. Keep it local, no cloud, and — because §1.1 shows there is **no** screen redaction layer — do not let this phase "borrow" screenshots to infer presence. Polling for presence must not degrade into an ambient capture pipeline.

**Probe result 2026-12-14 (`scratch/presence_probe.py`, free and read-only, no package consulted).** Signal 1 works with `ctypes` alone, so `requirements.txt` does not grow: `GetLastInputInfo` + a tick counter gave 8562 → 10562 → 12562 → 14562 ms at 2.0 s spacing, exact 2000 ms deltas, millisecond resolution, no drift. A 20,419,920-iteration CPU spin moved it by exactly the wall gap and nothing more, which is the property the interruption model needs — a busy agent thread never reads as a present human, and "the machine is working" cannot be mistaken for "the user is here". `SM_REMOTESESSION` = 0 and `WTSGetActiveConsoleSessionId()` = 1, so the process runs on the local console session.

Two traps the probe found before any code could ship with them:

- **The tick counter is 32-bit and wraps.** `LASTINPUTINFO.dwTime` is a `DWORD`; measured uptime was 173 h of a 49.7-day cycle. Subtracting it from a 64-bit `GetTickCount64` yields a garbage idle at the boundary (negative, or ~49.7 days of "away"). Use 32-bit modular subtraction against `GetTickCount()` — both operands wrap together — and clamp. And bind `GetTickCount64` on **kernel32**: on user32 it raises `AttributeError`, which is how this was first caught.
- **Signal 2 is not reachable this way from a plain process.** `OpenInputDesktop` returns a handle and `GetUserObjectInformationW` reports success with `n needed = 12`, but writes twelve zero bytes: the desktop name is unreadable for the secure desktop, verified with `byref` and a raw byte read to rule out a bad binding. So locked-vs-unlocked cannot be sniffed from a worker thread; it has to come from the GUI process through `WTSRegisterSessionNotification` on its message window, which is the supported route and is where `agent_gui_qt.py` already lives. **Untested:** idle behaviour across a real lock and a display-off — that needs the machine locked, which the probe did not do.

Net for the build: `presence.py` can ship signal 1 with zero dependencies and signal 3 from the existing calendar reads (`calendar_tool.py:256,282`); signal 2 needs a GUI-side registration rather than a poll, and signal 4 (device presence) is still open — nothing was probed there.

### Phase 14 — Muscle memory: make recorded flows replay and survive drift (medium-large)

**Goal:** watch a UI flow once, then do it again tomorrow when the window has moved.

**Verified state:** two disjoint macro systems (§1.1). `macro_engine` replays literal coordinates with `{{VAR}}` substitution only (`:54,113,153,181,198`, caps `:27-29`), and honours the kill switch (`:217`). `silent_learn_macro` captures real tool history from `run_agent_turn` (`autonomous_loop.py:960,1060,1107`, requires ≥3 consecutive input tools `:996`, gated by an explicit `approve_task_name` `:972`) and **nothing reads it**. Meanwhile the re-anchoring primitives already exist: `uia_control.find_element` (`:113`), `dump_tree` (`:158`, `MAX_ELEMENTS = 300` `:16`), the copilot's `observation_digest`/`control_hash` revalidation (`screen_copilot.py:345,370`), `target_is_eligible` (`:313`), and a vision locator (`_execute_vision_click:1559`).

**Design:** this is a **merge**, not a third system. Give the v1 payload a reader that, per step, attempts semantic re-anchor first (`find_element` by automation id / name), falls back to the vision locator, and only then to the recorded coordinate — emitting `TargetDrift` (`screen_copilot.py:82-102`) rather than clicking a wrong spot when both fail. Reuse the copilot's approval and single-flight path instead of inventing a replay runtime; a macro is a plan, so make the copilot consume plans.

**Build steps:**
1. Write the reader against the existing v1 schema; assert the two formats round-trip.
2. Define the drift contract: re-anchor → vision → refuse. **Never** silent-coordinate fallback.
3. Record `attempts` and `anchor_method` per step into the artifact store so the replay-success metric is computable (§3).
4. Keep `approve_task_name` (`autonomous_loop.py:972`) as the only way a recording becomes runnable, and make replay of a `write`-class step go through the approval relay like every other write.
5. Raise `MAX_STEPS` deliberately, or reject long recordings with a message; 100 steps (`macro_engine.py:27`) against the copilot's 5 (`:21-33`) means a "macro" today cannot express itself either way. **Decide which limit is the real one** (§7 item b).

**Gates:** a recording made in one window geometry replays successfully after the target moves by a measured offset; when neither anchor nor vision can resolve, the run **stops** and says so; every `write` step in a replay needed a human; the metric exists in a report; sweep clean.

**Risks:** brittle by nature, and this is the phase most likely to produce confident wrong clicks. The `TargetDrift` refusal path is the load-bearing part — test it hardest, and gate the whole feature default-off until the replay-success number clears whatever bar the user sets.

**Landed 2026-12-13 — the merge, not the senses.** The v1 trace now has a reader. `macro_engine.step_from_recorded` (`macro_engine.py:227`) maps one recorded call to one input event, reading the **act** out of the payload before the tool name (`recorded_verb`, `:196`) because a production recording is `input_control{"action":"click","input":"x,y"}` and the tool name only picks the dispatcher. `save_recording` (`:280`) stores it through `save_macro`, and `macro_path`/`save_macro`/`load_macro`/`run_macro` took a `directory` argument so the learner writes where it was handed rather than beside the real store. `slug_for_task` (`:179`) turns a sentence-shaped label into a legal name — `learned-save-hello-a1b2c3d4` — and that slug, not the trace uuid, is what the memory line quotes, so the sentence the agent remembers is a sentence it can act on.

Two refusals are the safety content of this slice. An act that *claims* to be input but has lost its payload — a click keyed to a window title, a type with no text — aborts the whole macro rather than becoming a skipped step: a macro that types the surviving half into whatever window has focus is worse than no macro. And a bridge that raises leaves the trace on disk (it is the record of a label the user approved) while withholding the memory line, so nothing is promised that does not exist. `run_demo`'s fake clicks were given coordinates so the demo demonstrates the replay instead of quietly demonstrating the dead end.

**Still open, unchanged from the design above:** semantic re-anchoring (`find_element` → vision → refuse), the `TargetDrift` contract, per-step `anchor_method` accounting, and the §7(b) step-limit ruling — the bridge inherits `macro_engine.MAX_STEPS = 100` and refuses longer traces at validation. The §1.1 caller gap is closed (next paragraph), so what remains is the *drift* half of the merge, not the plumbing.

**Landed 2026-12-13 — the wire, and the second dead joint.** `agent._macro_learn_lines` (`agent.py:10416`) now runs at the end of a verified-success autonomous turn (`agent.py:10629`, `:10662`), so a flow the agent just proved it can do is offered to the user as a macro. Two findings shaped this slice. First, `ToolResult.replay_args` (`autonomous_loop.py:155`) is the dispatcher's own statement about which arguments may be repeated, and the live dispatcher had never filled one in — the learner was unreachable twice over, and the fix is `_macro_replay_args` (`agent.py:10380`) delegating to `macro_engine.step_from_recorded` rather than restating its rules, so what the dialog shows is what the file stores. Second, the learner's old rule required *every* recorded step to carry `replay_args`; a real turn starts by granting itself a tool, so that rule alone would have kept production dead after the call site landed. Having a replayable payload is now the live dispatcher's own statement (`agent.py:10380`, applied at `:10629`) rather than a learner-side precondition (`autonomous_loop.py:1023`), and the stricter, write-free pre-check `trace_is_learnable` (`:965`) is what the turn consults before it interrupts anyone — a dialog that could only be answered no is how the real ones get ignored.

Consent content, because a macro is a file that moves the mouse later: the dialog (`kind="macro"`, `kali_bus.py:316`) carries the task label, the first six replay rows with typed text shown verbatim up to 40 characters, and a plain statement that keystrokes are stored unencrypted on this PC. The relay's own fail-closed rule does the rest — no desktop listening means no dialog and no file, which is exactly what §0 rule 7 needs of an unattended path. Nothing here replays anything: recording a flow cannot click for it (`tests/test_autonomous_integration.py::MacroWiringTests::test_recording_a_macro_never_replays_it`).

### Phase 15 — Standing goals with a heartbeat (medium-large)

**Goal:** the agent keeps a goal alive across turns and hours, checks it on a timer, escalates when blocked, and stops when it should.

**Verified state:** the ledger is real but inert — planned/active/done with one-active-task validation (`task_ledger.py:17,498`), delegation tracking that marks active delegations `"unobserved"` on restart (`recover_delegations:396`, `MONITORING_LOST_ON_RESTART`), and no goal body visible to the prompt (§1.1). Resume machinery exists for the autonomous loop: `_task_snapshot` (`agent.py:10068`), `checkpoint()` (`:10316-10328`), `_latest_task_checkpoint:10057`, `_resume_autonomous_task:10081` — but resuming requires a continuation phrase from the user. `autonomous_loop.run` takes `initial_history`/`initial_notes`/`on_checkpoint` (`:307-314`) with a **300 s wall clock** (`:34`). Loop guard will actively fight a heartbeat: 5 consecutive polls block (`loop_guard.py:46`).

**Design:** the minimum honest version is *not* "more autonomy", it is *making the goal visible and bounded*:
1. **Ledger v3 → v4**: a goal body with `budget`, `stop_conditions`, `check_interval`, `state` (per-check notes). Bump `SCHEMA_VERSION`, keep `{1,2,3}` readers, and validate on load like every other store here.
2. **Inject the focused goal into the plan prompt** — a capped block beside the learned-lessons block (`agent.py:2250`), with its own char cap so §2.2's budget stays enforced by the existing 6,100/6,500 guards. This is the whole unlock: the ledger stops being a UI list.
3. **Heartbeat as a scheduler entry**, not a new daemon: reuse `scheduler.py:230` cron, and give each goal its **own `LoopGuard(state_id)`** instance so a legitimate periodic check is not mistaken for a stuck loop (`loop_guard.py:58-59`; the constructor already takes a state id).
4. **Escalation:** a blocked goal sends a chat line, or a Telegram message *only* through the Phase 10 gate — meaning still capped, still approved.
5. **Budgets enforced in code**, per §7.3's precedent (`GMAIL_SEND_LIMIT`-style counters at `agent.py:5227`), not as prompt instructions. The repo already records that prompt-only rules are advisory (`agent.py:1750-1758`).

**Gates:** a goal created today is present in the plan prompt tomorrow **and the payload report proves the char delta**; a restart leaves an active goal recoverable rather than silently `"unobserved"`; a goal that exceeds its budget stops by itself and says why; the loop guard neither blocks a legitimate heartbeat nor permits a genuine stuck one (both directions tested); `MAX_GOAL_CHARS` and every new cap are mutation-checked.

**Risks:** long-horizon autonomy is where an assistant becomes a liability, and the existing per-turn caps (`MAX_STEPS_PER_TURN = 30`, 300 s loop timeout) are what keep a bad day cheap. Removing them for "standing goals" is the trap. Second risk: prompt budget — a goal block plus lessons plus traits can bust the 6,500 full-profile guard, which raises rather than hides (`prompt_router.py:370`), turning a soft regression into a hard failure.

### Phase 16 — Parallel sub-agents with budgets (large; needs a ruling)

Carries the closed roadmap's §9.2 forward unchanged. Still unbuilt; still unauthorized as of 2026-12-13.

What must be true before approval, with the specific evidence: `spawn_agent(goal, allowed_tools, max_steps, max_tokens)` returning a compressed report — reuse `autonomous_loop`'s `Scratchpad`/`ToolResult`/`Verification`/`LoopResult` as the return contract rather than inventing one. **Non-negotiable:** the child allowlist *intersects* with the parent's and never unions, and `_grant_requested_tool` (`agent.py:2070-2123`) is provably unreachable from inside a child — it mutates the live turn's `_ROUTED.allowed`, so without a boundary this becomes an escalation ladder. Write the exploit test **before** the feature. Children default to the read-only batch path (`tool_registry.py:22` already forbids mixed write batches); a `write`-capable child needs per-task human approval through `kali_bus.py:108`. Also decide what `LoopGuard` state ids children get, and whether `MAX_STEPS_PER_TURN = 30` bounds the parent or each child.

### Phase 17 — Self-extension: the agent authors a tool (large; needs a ruling; highest risk in the document)

Carries §9.3 forward. This is the agent writing its own permissions.

Two facts make it less exotic than it sounds: `self_curriculum` already writes **draft skills into quarantine** (`:805`) and never into `skills/`, and `security_tools.py` already has a quarantine directory concept. So the repo has the reflex. What is missing is a `quarantine` effect class (`tool_registry.py:17` has three classes today), a usage counter, a one-command revoke, and a hard rule that an authored tool can never self-register into the `core` tier that `budget()` refuses to drop (`tool_registry.py:713`, `CORE_FLOOR` at `prompt_router.py:257`).

Before approval, the same three questions as Phase 16 plus: which eval arm proves an authored tool did not regress selection accuracy (Phase 11 makes that answerable), and who signs the registration — a background cycle never should, per Phase 12's rule.

### Phase 18 — Ambient recall: recommendation is *still* do not build

Carries §9.4 forward, and this draft now has concrete evidence for the recommendation rather than a preference. §9.4's own requirement list is unmet on a point that was previously assumed:

> "on-device redaction of password fields and credential managers **before** anything is indexed"

There is no such layer. `screen_copilot.py` redacts audit *keys* only (`:55-76`, `:564`); `uia_control.py` redacts nothing; the repo's only PII logic is Telegram-export regex (`telegram_scrubber.py:20-40`). There is also no continuous capture today (§1.1), so this phase would first build the capture pipeline — the permanently-on screenshotter — and only then discover it has nowhere safe to put the contents. Combined with the closed roadmap's own note that this is "the feature most likely to make the product untrustworthy, and trust is the bottleneck", the honest sequence is: **Phase 13's presence model delivers most of the felt benefit of ambient awareness at a fraction of the risk, and a real redaction layer is a prerequisite phase in its own right, not a bullet inside this one.**

---

## 5. Deferred, blocked, and declined

- **Meeting mode / system-audio transcription — blocked on a prior decision, not on code.** Loopback is deliberately refused (`voice.py:37,80,177`; `config.py:85`) and persisting transcripts is forbidden without an explicit ask (`KESTREL_FOLLOW_ON_TASKS.md:89`). Building it means reversing two decisions the user made. Alternative that needs neither: **mic-only room transcription**, which still has to honour `:89`, the visible mic indicator (`agent_gui_qt.py:5210-5227`), and `:108` (no stream survives close).
- **Social proxy (it phones and negotiates for you)** — depends on the dedicated Android track in the user's notes, not on this repo. Keep it as a design client for Phase 10's gate table: whatever speaks to a human outside the machine uses that shape.
- **Belief layer with confidence scores; people graph; flight recorder / auto-postmortem** — strong candidates, unphased. The flight recorder is the most attractive of the three because `record_trace` (`evals.py:58`) already captures `prompt_hash`, `est_tokens_in/out`, `exposed_tools`, `granted_tools`, `selection_correct`, `execution_correct`, `goal_completed` — the substrate exists and the artifacts store is real. Ask for one of these to be phased if Phases 10-12 land well.
- **Persona fine-tune / on-device adapter, digital twin for decision rehearsal, self-modifying runtime** — named for completeness. The last is declined outright: the human gate at `kali_bus.py:108` exists because a model must not decide its own permissions, and a self-editing loop guard defeats that. Do not build it.

---

## 6. Sequencing

```
P10 outbound gate      (LANDED 2026-12-13/14; the shared helper is the only piece left)
P11 eval instrument    (offline half LANDED; the baseline number needs one paid run)
        └─→ P12 nightly cycle (LANDED) ─→ P15 standing goals
              └─→ P16 sub-agents ─→ P17 self-extension
P13 presence           (independent; cheapest visible win)
P14 muscle memory      (independent of 12-15, but needs 10 for write-gating)
P18 ambient recall     (do not schedule; needs a redaction prerequisite phase)
```

P10 and P11 are one weekend and both are unglamorous; they are what makes P12 honest rather than decorative. P13 can start anytime and is the one that will feel like the product gained a sense. P16-P17 are gated on the user's ruling, not on P12 finishing — do not treat their position in the diagram as pre-approval.

P12 shipped on 2026-12-13 with P11 still deferred, which is the sequencing this section argued against and the user's ruling accepted: the cycle was honest about what it refuses and what it costs, but its output was unmeasured. That gap closed on 2026-12-14 for everything that can be closed free — P11's index, arms and variance guard are in the tree, so a lessons-on versus lessons-off question now has an instrument and an exit code. What is still missing is the one thing that costs money: a real baseline number to point the instrument at. Any subsequent change to lesson quality or prompt payload should reopen P11 step 1 before P15 or P16 land.

---

## 7. Decisions the user must make before any of this is buildable

Written here so the document does not smuggle them in as defaults:

- **(a)** Should `_tool_routing_mode` fail closed to `retrieval` instead of open to `"all"` (`agent.py:1831`)? This draft assumes yes, in P11.
- **(b)** Which step limit is real for macros — `macro_engine.MAX_STEPS = 100` (`:27`) or the copilot's `MAX_STEPS = 5` (`screen_copilot.py:21-33`)? P14 cannot be designed until one wins.
- **(c)** Does a nightly cycle get to send **nothing**, or may it send one morning summary to Telegram? P12 is written assuming nothing, per rule 7. **Ruled 2026-12-13:** *"It is strictly forbidden from sending outbound messages (email, WhatsApp, etc.) or modifying files. It may only read, analyze, and write to its own internal memory/quarantine."* No morning summary, so the P12 morning artifact stays a file the GUI reads, never a message. The file-modification ban is narrower than the gate table: P10's gates ask a human, a nightly cycle must not reach the ask at all. **Now enforced in code, not policy** — `kali_bus._nightly_refusal` refuses every gated kind while a cycle holds the slot, and the refusal lands in the report.
- **(d)** Are Phases 16 and 17 still unauthorized, or does the 2026-12-13 pause lift once P10-P12 ship? This document does not change that ruling.
- **(e)** Is the loopback-audio exclusion (`voice.py:177`) open for reconsideration? If no, meeting mode stays in §5 forever.
- **(f)** Is a paid eval run (3 × 61 cases, both suites) approved as P11 step 1? Everything measurable downstream costs more without it. **Ruled 2026-12-13: no** — deferred until a specific change needs measuring. See the note at the end of P11.
- **(g)** *New, opened by P14's first slice:* does the production autonomous turn get to call `silent_learn_macro`? ~~The call site does not.~~ **Authorized and landed 2026-12-13:** the live turn asks, and the ask is a `kind="macro"` row on the desktop relay, shown *with* the exact keystrokes the file will hold, so a label or a password is refused by the person who typed it. A turn with nothing replayable never opens the dialog, and no listener means no macro.
- **(h)** Are Phases 13 onward still unauthorized after P10 closes? **Ruled 2026-12-14:** *"Once Phase 10 is closed, we will move to Phase 13 (Presence awareness). Go!"* — so P13 is authorized, and 15-18 are not; this document does not read that `Go` as covering them. P13's first step stays the free probe its Design section names: `GetLastInputInfo` through `ctypes` before any dependency is proposed, because that section already requires asking before `requirements.txt` grows.

---

## 8. What is verified vs. what the implementing agent must check

**Verified at `220e14f` by reading the named lines:** every `file:line` and count in §1, §1.1, and the "verified state" block of each phase, including the grep results for absent capabilities and the two disjoint macro formats. The Phase 10/12 **Landed** anchors were re-read at `4322725`; the Phase 11 **Landed** anchors were read at `f65b7ab` on 2026-12-14. A phase's "verified state" block is a snapshot of the tree *before* that phase built, so where the two disagree for P11 and P12 — the absent index and runner, the `AgentMemory/lessons` root, the QTimer at `agent_gui_qt.py:5267-5282` — the Landed note is current and the block is history.

**Inferred, and check before relying on it:**
- That the current per-turn payload is still within the 6,100/6,500 guards. The figures quoted here date to 2026-12-09/12-10 (`prompt_router.py:264-266`, `tools_payload.py:67-109`); re-run `tools_payload.py` before adding a row.
- That `selection_v2` is 61 cases today: **confirmed 2026-12-14** from `evals_suites/selection_v2.json` — 56 tool cases, 5 ask cases, 4 carrying `expected_input_contains`. What its score is under the action-resolving scorer is still **unknown until P11 step 1 runs**; the rehearsal arms score the harness, not the agent.
- The ±0.04 noise band and the 8/49 flip rate: recorded observations from single-day runs, not measured properties of the suite. Treat them as the reason for repeats, not as a threshold. `evals.NOISE_BAND` now encodes 0.04 as a *floor* that `variance_band` raises from a run's own flip rate, never lowers, so the caveat survives being written into code.
- ~~Whether `GetLastInputInfo`-style idle detection is achievable with `ctypes` alone.~~ **Measured 2026-12-14:** yes, at millisecond resolution and with no dependency — see Phase 13's **Probe result** block, which also records the 32-bit tick wrap and the fact that lock state is *not* reachable from a plain process.
- Home-network topology and whether device-presence detection works at all. **Unknown**; no config key exists (§1.1).
- Which test modules currently fail on a full sweep, and the exact baseline counts. `step10-sweep-*.json` records one shape of that answer; it is not today's state.
