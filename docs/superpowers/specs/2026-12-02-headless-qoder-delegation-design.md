# Headless Qoder Delegation — Task Master Slice 4

**Date:** 2026-12-02

**Status:** Approved rulings; spec written for review; not implemented

**Scope:** Replace the Qoder IDE keystroke/screenshot delegation path with one headless `qodercli` subprocess whose completion is decided from effects on disk

**Builds on:** Task Master ledger, `AgentBot-qoder-workspace` worktree, the `QoderMonitor` bounded-thread contract, the inline Qt approval card

**Supersedes:** `docs/superpowers/specs/2026-11-30-qoder-delegation-design.md` §6 (raw `delegate_to_qoder`), §8.4 (opening Qoder IDE), §9.2 (submitted prompt), §10 (monitoring contract), §11 (the "Qoder may still be running" hedge), §15.1 workspace/submission tests

**Authority:** `.superpowers/sdd/2026-12-02-headless-qoder-delegation/rulings.md` (R1–R10, measured CLI facts). Every decision below is a transcription of a ruling; where the rulings are silent, the gap is recorded as an open question in §16 rather than resolved here.

## 1. Goal

Delegate one active Task Master task to Qoder by launching `qodercli -p "<task>" -w <worktree> -o stream-json` as a child process, read its JSONL event stream, and decide the terminal status from measured effects on the worktree — a diff against a recorded base commit and the exit code of a human-approved verification command.

## 2. Problem: what Slice 3 got wrong

Slice 3 submits a task by fake-typing into a Qoder IDE window (`Ctrl+L`, `Ctrl+V`, `Enter`) and then decides completion by screenshotting that window's rectangle every 30 seconds and asking a paid vision model whether it is done. Two defects are proven, not suspected.

**Defect 1 — unverified submission.** `qoder_delegate.submit_task_prompt` fakes keystrokes and returns `"Prompt sent to Qoder IDE. Waiting for completion."` after settle sleeps. Nothing confirms the keystrokes reached Qoder's chat input. The module's own docstring concedes it: the chat input's focus "cannot be confirmed without vision; the loop's screenshot step catches it." The step that catches it is the step that cannot tell a submitted prompt from a prompt typed into whatever window happened to hold focus.

**Defect 2 — Z-order decides the pixels.** `qoder_delegate.capture_workspace_window` calls `mss.grab` on a window *rect* (`left`, `top`, `width`, `height`). A rect is a screen region, not a window. Whatever is painted on top of that region is what the vision model reads and what lands in `task_ledger.json` as `last_observation`. This is how unrelated Desktop chat text was quoted into the ledger. The code documents the choice as intentional (`Focus is deliberately not required`), which is exactly why the defect survives review: the capture cannot know it photographed the wrong thing.

A third, structural problem follows from both: completion is payload-based. The monitor trusts a vision model's reading of a screenshot for goal-shaped words. Measured proof that the payload is not the work: spike run B returned `subtype='success'`, `is_error=False`, `num_turns=6`, and left the file unmodified.

Deleting the IDE route (R4) makes defect 2 unrepresentable — there is no rect and no pixel. Rewriting completion onto disk effects (R1) makes defect 1 irrelevant — there is no keystroke to verify, only a process whose spawn either succeeded or raised.

## 3. Scope and non-goals

### 3.1 In scope

1. New module `qoder_runner.py`: a pure JSONL interpreter and a subprocess supervisor.
2. Completion decided from a measured diff and a verify-command exit code (R1, R1a).
3. Always-on `--permission-mode bypass_permissions` with the approval popup as the only veto (R2).
4. Ledger schema version 3 with v1/v2 read tolerance and `None` backfill (R3).
5. `preflight_workspace` gains dirty-path listing, `base_commit` capture, CLI-presence and authentication checks, and the concurrency refusal (R5).
6. Approval card gains an editable verify-command field and a blunt powers statement (R6).
7. Hard cancellation through a Windows Job Object (R7).
8. `delegate_task` gains an optional `verify_cmd`; `delegate_to_qoder` is deleted outright (R4).
9. `skills/core_tools/SKILL.md` delegation blocks rewritten under a measured no-growth rule (R8).

### 3.2 Explicit non-goals

| Non-goal | Reason |
|---|---|
| Any Qoder IDE window discovery, focus, clipboard, or keyboard path | Deleted by R4; the rect-capture defect cannot recur if no rect exists. |
| `mss` region capture and the vision `analyze` wiring for delegation | Same. |
| Keeping `delegate_to_qoder` as an ad hoc tool | R4 deletes it outright. The roadmap and manual references go with it. |
| Automatic retry or re-submission | R9 forbids it. |
| Per-task worktrees, branches, or automatic merge/commit/push/reset/clean | Unchanged from Slice 3; one reusable workspace, all Git writes stay manual. |
| Automatic Task Master completion | Delegation status is evidence about Qoder, not proof the task is done. |
| A Qoder Agent SDK, ACP, or Cloud Agents integration | No Windows wheel for the Python SDK (measured 2026-12-02); a subprocess with a JSONL pipe is the whole boundary needed. |
| Cost accounting from the CLI | `total_cost_usd=0` and all token counts 0 for a run that executed. Telemetry is unusable. |
| Sandboxing the delegate's file access | R2: the delegate runs with the user's own file access. See §6. |
| New pages, windows, splitters, or TaskWorkspace layout changes | One main screen. The card gains fields inside its existing frame. |
| Changes to `/task` or `/autonomous` behavior | Untouched. |
| Automatic repair of user data | Standing constraint. |

## 4. The headless run

```text
delegate_task(task_title, goal, verify_cmd?)
  1 preflight   repo root + workspace path + branch + clean + base_commit
                qodercli present (--version) + authenticated
  2 approve     inline Qt card, 180-second veto from payload["timeout_seconds"], verify_cmd editable
  3 spawn       qoder_runner.run_task -> Popen(qodercli -p <task> -w <worktree>
                -o stream-json --permission-mode bypass_permissions)
                in a scrubbed environment inside a kill-on-close Job Object
  4 stream      read stdout lines -> qoder_runner.interpret_stream -> RunOutcome
  5 exit        wait for the process, or kill it on Stop/kill-switch/30-minute
                ceiling, polling at about 1 second
  6 diff        git diff --name-only/--stat against base_commit
  7 verify      run the approved command in the workspace, record its exit code
  8 record      status from the R1 matrix -> TaskLedger.finish_delegation
```

Steps 3–8 run on the `QoderMonitor` thread. Step 1 and step 2 run inside the tool call, which returns once the monitor is registered and started. `delegate_task` does not wait for the run.

Ownership:

- `qoder_runner.py` owns the CLI boundary. Two clearly separated halves: `interpret_stream(lines) -> RunOutcome` is pure, consumes JSONL lines, and returns the stream facts `{subtype, is_error, num_turns, duration_ms, session_id, result_text, permission_denials, tool_uses, events}`; `run_task(...)` owns the subprocess, the scrubbed environment, the job object, the deadline, cancellation, and then the verify command and the diff probe. `RunOutcome` also carries the effect facts `changed_files`, `diff_stat`, `verify_exit`, `exit_code`, `status` that R1 needs.
- `qoder_delegate.py` keeps `preflight_workspace` and gains the dirty, base-commit, and authentication checks; loses `submit_task_prompt`, `capture_workspace_window`, `delegate_to_qoder`, `find_qoder_windows`, `find_workspace_window`, `open_workspace_window`, `resolve_qoder_executable`, and the IDE launcher probing.
- `qoder_monitor.py` keeps the thread contract; loses capture and analysis.
- `agent.py` owns the tool, the exact-title resolution, and the ledger/record binding.
- `agent_gui_qt.py` owns the card, the bridge, and Stop/shutdown wiring.

Reuse `QoderMonitor` rather than renaming it away: its bounds are the safety story.

## 5. Completion rule

R1 — completion is evidence-based, never payload-based. `result.subtype == "success"` and `is_error == false` are recorded as metadata only. They must never influence status.

| Process ended | Diff vs `base_commit` | Verify | Status |
|---|---|---|---|
| by itself | empty | (any) | `failed` — "nothing changed" |
| by itself | non-empty | not supplied | `unobserved` |
| by itself | non-empty | exit 0 | `completed` |
| by itself | non-empty | non-zero | `failed` |
| killed by Kestrel, or 30-minute ceiling | (not consulted) | (not run) | `cancelled` |

**R1a — effect beats exit code.** If the process exits non-zero but the diff is non-empty and the verify command passes, record `completed` and keep the odd exit code as detail. This is a user-approved ruling, and it is the reason the exit-code traps in §15.2 do not produce a false `failed`.

`unobserved` is the honest state for "the file changed and nothing checked it". It is not a failure and not a success, and the ledger already has the value, so no new status is introduced.

`interpret_stream` never derives status. `run_task` derives it from the diff and verify facts after the stream is closed.

## 6. Permission scope and the honest containment limit

R2 — every headless run uses `--permission-mode bypass_permissions`.

This is not a choice made for convenience. Headless `-p` has no interactive approval channel: measured run A could edit files but could not run its own verification command, because the permission prompt had nobody to answer it. Any narrower mode produces a run that edits and cannot check.

Consequence, stated plainly: **the delegate runs with the user's file access.** `bypass_permissions` means Qoder may read, write, and delete anything the Kestrel process itself can reach. There is no OS-level jail. The child is not a separate user, not a container, and not a restricted token. Its working directory is not a boundary; `cwd` does not confine an absolute path.

The barrier is therefore procedural, and it has three parts:

1. **The worktree copy.** The run edits `AgentBot-qoder-workspace`, not `C:\Users\USER\AgentBot`. The main checkout is never the delegate's `-w`.
2. **The measured diff.** `git diff` against the recorded `base_commit` is the only thing that can produce a `completed` status, so the change set is enumerated rather than described.
3. **Human review before merge.** Nothing in this slice merges, commits, pushes, resets, or cleans. The work becomes real only when the user does something with it.

The approval popup is the only veto, so R6 requires it to state the granted powers rather than ask a question. The card's `policy` string becomes the concrete granted scope, not a promise about Qoder's own permission prompts.

**Known residual risk, accepted by the user:** a delegate that writes outside the worktree — an absolute path, `%LOCALAPPDATA%`, a credential file — is not prevented by this design. The tool-layer enforcement measured in §15.2 (`--disallowed-tools Write --disallowed-tools Edit` produced `dirty=False`) proves the CLI honors a tool list, and it is the mitigation the next slice should evaluate; it is out of scope here because removing Write also removes the point of the delegation.

## 7. Preflight refusals

R5 keeps one reusable workspace, `AgentBot-qoder-workspace` on branch `kestrel-qoder` (`qoder_delegate.WORKSPACE_NAME`, `qoder_delegate.WORKSPACE_BRANCH`), pinned by base commit. `preflight_workspace` refuses, before approval is requested, and never repairs:

| Refusal | Evidence in the error |
|---|---|
| (a) dirty worktree | the changed paths, listed |
| (b) second concurrent delegation | that a delegation is active |
| (c) missing CLI | the resolved path `%USERPROFILE%\.qoder\bin\qodercli\qodercli.exe` |
| (d) unauthenticated CLI | that `qodercli` is not logged in |

`base_commit` is the worktree HEAD sha, recorded before submitting, and is the diff target for R1. Existing refusals survive unchanged: missing workspace when `create=False`, path that is not the Git worktree root, a workspace belonging to another Git repository, a branch other than `kestrel-qoder`, and a workspace behind `main`.

Every refusal is an error return with no delegation record and no approval popup. R5 also binds the tests: **never modify `AgentBot-qoder-workspace` contents from this slice's tests.** Live workspace stores belong to a running app; do not overwrite them while a runner is alive.

## 8. Approval popup

R6 — the popup shows powers, not a question.

Fields, in the existing card:

1. the exact task text;
2. workspace path, branch, and `base_commit`;
3. the verify command, **editable in the popup** — Kestrel proposes it, the human may rewrite it;
4. one blunt line stating that the delegate may edit files and run commands in that copy without asking again until it finishes, Stop is pressed, or 30 minutes pass.

Changed: the approval timeout is now a **180-second** veto window read from one place — `payload["timeout_seconds"]`, the field that also drives the card's visible countdown — and the bridge still waits that value plus its existing grace. Unchanged: `resolved = Signal(bool)`, the countdown label, the Enter-suppressing event filter, and the single-card guard that denies a new request while one is on screen. No new windows, no new pages, no splitter, no layout change to the task workspace.

If an `unobserved` record already exists, the existing warning survives: approval is the user's confirmation that a previous session was checked and stopped.

Denial or timeout creates no delegation record and does not create a missing workspace.

## 9. Ledger schema version 3

R3 — `SCHEMA_VERSION = 3`.

Delegation records gain five keys: `session_id`, `exit_code`, `num_turns`, `verify_exit`, `base_commit`.

```json
{
  "status": "completed",
  "workspace": "C:/Users/USER/AgentBot-qoder-workspace",
  "started_at": "2026-12-02T10:00:00+00:00",
  "updated_at": "2026-12-02T10:06:30+00:00",
  "finished_at": "2026-12-02T10:06:30+00:00",
  "last_observation": "3 files changed; verify exit 0.",
  "error": null,
  "goal_sha256": "e3b0…",
  "goal_chars": 120,
  "session_id": "8f2c…",
  "exit_code": 0,
  "num_turns": 6,
  "verify_exit": 0,
  "base_commit": "340ff99…"
}
```

Backfill rules:

- `DELEGATION_KEYS` is validated as an exact key set (`task_ledger.py:425`), so a version 2 record read after the change would fail that check. Older records are therefore backfilled with `None` for the five new keys **on load**, and written as version 3 on the next save.
- The loader accepts version in (1, 2, 3). The current guard is `version not in (1, SCHEMA_VERSION)`, which tolerates `1` and `SCHEMA_VERSION` only; with `SCHEMA_VERSION = 3` that expression yields (1, 3) and **rejects 2**. It must become an explicit supported-version set. Recorded as contradiction C4 in the docs report.
- Version 1 ledgers keep their existing behavior: no `delegations` map, read without rewriting, migrated on the next successful mutation.
- A read never rewrites the file. Unsupported versions still fail closed without overwriting.
- `goal_sha256` and `goal_chars` remain the only goal-derived fields. Goal text and raw task text stay out of the ledger.

`recover_delegations()` keeps its shape: active records become `unobserved` with `MONITORING_LOST_ON_RESTART`. Slice 4 adds no automatic repair.

## 10. Cancellation

R7 — hard cancellation through a Windows Job Object, measured on this machine.

Probe `%TEMP%/s4_job_probe3.py` result: `self_in_job: False`, `create_job: True`, `set_kill_on_close: True`, `assign_child: True`, control `parent=True grandchild=True` alive before `CloseHandle`, after close `parent=False grandchild=False` → **JOB_OBJECT_KILLS_TREE**.

Implementation:

1. `CreateJobObjectW` before `Popen`;
2. set `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`0x2000`);
3. `AssignProcessToJobObject` on the child handle;
4. `CloseHandle` on Stop, on the kill switch, on the 30-minute ceiling, and on teardown — closing the handle is what kills the tree.

Fallback: if assignment ever fails, `taskkill /PID <pid> /T /F`. `self_in_job: False` is why the assignment path is expected to work; a process already inside another job would have needed job nesting, which older Windows builds refuse.

Kill-switch and Stop checks poll at **about 1 second**. Slice 3's effective cancellation latency was bounded by the 30-second screenshot interval (`POLL_INTERVAL_SECONDS = 30`); with no screenshot, the poll is the only latency.

Cancellation semantics change with the mechanism. `MONITORING_CANCELLED_QODER_MAY_CONTINUE` said "we stopped watching; the IDE might still be running". After R7 the honest observation is that the tree was killed, so `STOP_CANCELLED`/`KILL_SWITCH_CANCELLED` remain the reason codes, status stays `cancelled`, and the observation states the kill. If the job-object path degraded to no-assignment and `taskkill` also failed, the observation says the process may still be running — do not claim a kill that was not measured.

The GUI contract survives: Stop/Escape, the global kill switch, and shutdown deny any pending approval, set the stop event, and finish the record. Shutdown uses best-effort bounded joins and daemon-thread semantics; it must not block the Qt thread.

## 11. Failure and error handling

Fail closed with concise, non-sensitive errors. No error path retries (R9), repairs the workspace, changes task status, or overwrites corrupt ledger data.

| Condition | Result |
|---|---|
| task missing, duplicated, not active | `ERROR:` before approval, no record |
| another delegation active | `ERROR:` before approval (R5b) |
| workspace dirty / wrong branch / behind `main` / foreign repo | `ERROR:` with the listed paths, no record (R5a) |
| `qodercli` missing or version unverifiable | `ERROR:`, no record (R5c) |
| `qodercli` not logged in | `ERROR:`, no record (R5d) |
| approval denied or timed out | plain return, no record, no workspace created |
| `Popen` raises (no process at all) | record finished `failed` with a spawn error; nothing was submitted, so no credit was spent |
| stream closed with no `result` event | status from the R1 matrix only; the absence of a `result` is recorded as metadata, never as success |
| malformed/non-JSON stdout line | skipped and counted in `events`; never fatal, never a success signal |
| diff probe itself fails (git error) | `failed` — the effect cannot be measured, so nothing can be claimed |
| verify command cannot start | `unobserved` — there is a change, but no measurement of it |
| 30-minute ceiling or Kestrel kill | `cancelled` (R1) |
| ledger read/validation/atomic-write failure | `ERROR:`, existing ledger error surface, file untouched |
| monitor thread dies unexpectedly | `unobserved` with the exception type, guard released |

Error text, ledger observations, and progress lines pass through `qoder_monitor.redact_text` and `bounded_observation` before leaving the module. No secret, credential value, or environment value may appear in a log, the ledger, or UI text. Nothing under `%LOCALAPPDATA%\Kestrel\AgentMemory` is read or printed by this feature — metadata only. `.env` is presence/shape only.

## 12. Prompt-budget rule

R8 — measured now: `_build_plan_prompt("hello","")` = **15,939 chars = 3,984.8 estimated tokens**. The binding guards are the two hardcoded 4,100 ceilings at `tests/test_kali_routing.py:86` and `tests/test_skills_integration.py:186`, leaving about **461 chars** of room. The 7,800-ceiling guard (`tests/test_skills_integration.py:32`) is not binding.

Tool *schemas* are not in the system prompt: the prompt lists tool names only, and exact input formats come from a manually loaded skill file. Growth is therefore confined to `skills/core_tools/SKILL.md` (currently 40,865 chars), where R4 deletes more than the new delegation text adds.

Rule: **the loaded manual must not grow, enforced by a new assertion that measures it.** Adding the `verify_cmd` property to the `delegate_task` ToolSpec costs nothing in the prompt; the manual is the only surface that can move. If the manual cannot be rewritten without growth, the implementation stops and reports the measured delta rather than raising the cap or trimming unrelated rules.

## 13. No-retry policy

R9 — one submission per approval. Never resubmit on `failed`, on a non-zero exit, or on an empty stream.

Measured justification: a fruitless run burned 87 seconds of model time on shell workarounds. Silent re-running would spend quota the user did not authorise. The only repetition available to the user is a new `delegate_task` call with a new approval.

## 14. Testing strategy

Baseline before any change: 11 suites / 245 tests OK — `test_task_ledger` 21, `test_task_ledger_delegations` 9, `test_qoder_delegate` 28, `test_qoder_monitor` 33, `test_qoder_workspace` 33, `test_qoder_delegation_integration` 10, `test_gui_task_ledger` 22, `test_browser_integration` 8, `test_skills_integration` 27, `test_kali_routing` 18, `test_prompt_router` 36.

| Suite | Change | Why |
|---|---|---|
| `tests/test_qoder_runner.py` | **new** | The only place the CLI boundary can be tested without spending credits: pure `interpret_stream` cases from recorded fixtures, the two exit-code traps, permission-denied-reported-as-success, job-object kill with a stub executable, the R1 matrix, timeout → `cancelled`, dirty refusal. |
| `tests/test_task_ledger_delegations.py` | extended | v2→v3 backfill with `None`, v1 unchanged, exact-key acceptance, round-trip of the five new keys. |
| `tests/test_qoder_delegate.py` | retargeted | 28 tests exercise clipboard/keyboard submission, window focus, and `delegate_to_qoder`, all of which R4 deletes. Surviving tests cover `preflight_workspace` and the delegation guard. |
| `tests/test_qoder_monitor.py` | retargeted | The capture/analysis loop and the vision-response parser are deleted; the bounds, redaction, cancellation, and release-guard tests are retargeted onto `run_task` injection. |
| `tests/test_qoder_workspace.py` | retargeted | IDE launcher probing and workspace-window selection go; base-commit, dirty-path-listing, CLI-presence, and auth checks arrive. |
| `tests/test_qoder_delegation_integration.py` | retargeted | The end-to-end path no longer contains a window, a clipboard, or a screenshot; it contains a fake `run_task`. |
| `tests/test_gui_task_ledger.py` | extended | The editable verify field and the powers line, offscreen. |
| `tests/test_skills_integration.py`, `tests/test_kali_routing.py` | assertions added | The measured manual no-growth guard; both 4,100-token guards must stay green. |
| `tests/test_browser_integration.py`, `tests/test_prompt_router.py` | unchanged | Run as a non-regression gate. |

Deletion reaches past the suites above. `delegate_to_qoder` is also referenced in `autonomous_loop.py:171`, `goal_verification.py:535`, `native_tools.py:22`, `prompt_catalog.py:24,101,170`, `skills/qoder_delegate/SKILL.md`, and in `tests/test_autonomous_integration.py`, `tests/test_autonomous_state.py`, `tests/test_goal_verification.py`, `tests/test_native_tools.py` — none of which are in the 245-test baseline set. Those suites must be retargeted in the same change or they break on import/behavior.

Store isolation guards added in Slice 3 must not be weakened. Never run two sweeps at once. Qt tests run with `QT_QPA_PLATFORM=offscreen`; interpreter `C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe`, invoked per module as `python -m unittest tests.<module>` (pytest is not installed).

## 15. Measured CLI facts appendix

All measured on this machine with qodercli 1.1.103, Windows x64, browser login.

### 15.1 Flags and subcommands

Used by this slice: `-p "<task>"`, `-w <dir>`, `-o stream-json`, `--permission-mode bypass_permissions`.

Verified present, not used: `--allowed-tools` / `--disallowed-tools` / `--tools`, `--max-output-tokens`, `--max-model-request-retries`, `--session-id`, `-r`/`--resume`, `--list-sessions`, `--no-session-persistence`, `--mcp-config`, `--strict-mcp-config`, `--system-prompt`, `--append-system-prompt`, `--output-style`, `--worktree`, `--agent`/`--agents`, `--list-models`, `--remote`.

Subcommands: `login status mcp agents skills hooks commit security feedback update rollback sites wiki`.

### 15.2 Event taxonomy and exit-code traps

Stream shape measured: 22 events for a small fix. Event types `system/init`, `system/artifacts_update`, `system/hook_diagnostics`, `assistant`, `user`, `result`.

- `system/init` carries `protocol_version "1.5.0"`, `cwd`, `tools[]`, `apiKeySource`.
- `result` carries `subtype, is_error, num_turns, duration_ms, duration_api_ms, result, session_id, permission_denials, modelUsage, stop_reason, total_cost_usd, total_credits, usage, fast_mode_state, uuid`.

Tool-layer enforcement is real: `--disallowed-tools Write --disallowed-tools Edit` prevented the edit (`dirty=False`). This proves the CLI respects a tool allowlist and, at the same time, proves a run can report success while achieving nothing.

**Trap 1 — success does not mean work happened.** spike run B: `subtype='success'`, `is_error=False`, `num_turns=6`, file unmodified. Hence R1.

**Trap 2 — exit code does not mean failure happened.** Unauthenticated `-p` prints `Not logged in · Please run /login` and exits **0**. Hence R1a and the rule that a wrapper asserts on payload and on disk effects, never on the return code.

### 15.3 Environment scrub requirement and the working allowlist

**The environment must be scrubbed.** A child inheriting the Desktop agent's `QODER_AGENT_SDK_*`, `QODER_SDK_AUTH_PAYLOAD_FILE`, or `QODER_SESSION_TYPE` dies with `sdk_worker_removed`, exit 42.

Allowlist that preserved login:

```text
SYSTEMROOT WINDIR COMSPEC PATHEXT PATH TEMP TMP USERPROFILE HOME APPDATA
LOCALAPPDATA ProgramData USERNAME USERDOMAIN HOMEDRIVE HOMEPATH SYSTEMDRIVE
NUMBER_OF_PROCESSORS PROCESSOR_ARCHITECTURE
```

plus `QODER_CONFIG_DIR=%USERPROFILE%\.qoder`. No other variable is passed. Values are never printed.

Resolve the executable as `%USERPROFILE%\.qoder\bin\qodercli\qodercli.exe` and verify with `--version` (measured `1.1.103`) rather than trusting `qoder` on PATH.

### 15.4 Timing and cost

35.3 s wall versus 20.5 s in-session → budget about **15 s of fixed process startup**. The 30-minute ceiling leaves room for that; a per-turn tool timeout must not be confused with it.

Cost telemetry is unusable: `total_cost_usd=0` and all token counts 0 for a run that executed. Quota is therefore governed procedurally (R10), not measured: a live smoke run costs real Qoder credits, and the slice is proven with **one** live run — "do not commit until the live smoke test proves it can launch Qoder, monitor a run, and parse a real diff" — announced immediately before that one submission.

## 16. Open questions

The rulings are silent on these. They are not decided here.

- **OQ1** — `RunOutcome` shape: R-`interpret_stream` names 8 stream facts and R1 needs 5 effect facts on the same object. Is one dataclass with effect fields defaulting to `None` acceptable, or two types?
- **OQ2** — The exact wording of the R6 blunt powers line is not supplied.
- **OQ3** — Does the human-edited verify command run in the same scrubbed environment as the CLI, or in Kestrel's own environment? §15.3 mandates scrubbing for the child `qodercli` only.
- **OQ4** — No timeout is specified for the verify command. The 30-minute ceiling is described for the run.
- **OQ5** — Return channel for an edited verify command while `resolved = Signal(bool)` is frozen: the card cannot carry a payload on that signal.
- **OQ6** — R1 says "diff vs `base_commit` empty". Whether newly created **untracked** files count as a non-empty diff is not stated.
- **OQ7** — On `cancelled` (kill or ceiling), is the diff still recorded as metadata, or is the probe skipped entirely?
- **OQ8** — How the 245-test floor is applied when R4 deletes APIs and their tests. Whether deletions are netted against the total or per-suite.
- **OQ9** — After `submit_task_prompt` is deleted, does `begin_task_delegation()` / `_delegate_lock` stay as the R5b concurrency mechanism?
- **OQ10** — The `qodercli status` output shape is not recorded; the auth preflight needs a parseable signal.
- **OQ11** — R3 says backfill with `None`; are the five new keys type-validated (e.g. `exit_code` int-or-`None`) or unvalidated?
- **OQ12** — Progress throttle interval for the supervisor: R7 fixes Stop/kill polling at ~1 s, but not how often a progress line is published.
- **OQ13** — Whether the existing "behind `main`" refusal survives now that `base_commit` pins the diff target.
- **OQ14** — No maximum length is given for `verify_cmd`. The plan reuses the existing 500-character field family (`MAX_OBSERVATION_CHARS`, `MAX_DELEGATION_ERROR_CHARS`) as `MAX_VERIFY_CMD_CHARS = 500`.
- **OQ15** — `goal_verification.py:535` requires post-delegation visual evidence for a run whose tool is named `delegate_to_qoder`. R4 deletes the tool but says nothing about that verifier branch. The plan retargets it to `delegate_task` rather than deleting it, to avoid silently dropping a safety check.
- **OQ16** — `autonomous_loop.py:171` defaults `delegation_tool` to `"delegate_to_qoder"`. Whether the autonomous loop should now default to `delegate_task` (and keep its post-evidence rule) or to `None` is not ruled. The plan sets `None` because the constraint forbids changing `/autonomous` behavior without a ruling.

## 17. Acceptance criteria

1. `delegate_to_qoder` does not exist in any production module, tool catalog, or manual.
2. A delegation launches a `qodercli` subprocess in a scrubbed environment with `--permission-mode bypass_permissions` and never touches a Qoder IDE window.
3. Status comes only from the diff and the verify exit code; `subtype`/`is_error` are stored and never consulted.
4. A run that reports success and changes nothing is recorded `failed`.
5. A non-zero exit with a non-empty diff and a passing verify is recorded `completed`.
6. Stop, the kill switch, and the 30-minute ceiling kill the process tree through the job object.
7. The card shows the powers line and lets the human rewrite the verify command.
8. Version 2 ledgers load, are backfilled with `None`, and save as version 3.
9. The loaded manual does not grow; the 4,100-token guards stay green.
10. One live smoke run proves launch, monitoring, and a real parsed diff — and exactly one submission occurs.
11. Nothing is committed without the controller's verification.

## 18. Commit boundary

This spec is written for review and is not committed. No production code, test code, dependency installation, commit, or push is authorized by this document alone.
