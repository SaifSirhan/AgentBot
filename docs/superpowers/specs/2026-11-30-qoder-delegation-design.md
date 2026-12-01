# Qoder Delegation — Task Master Slice 3

**Date:** 2026-11-30

**Status:** Approved design; implementation plan written

**Scope:** Local Qoder IDE delegation for one active Task Master task at a time

**Builds on:** persistent Task Master ledger, native chat tools, `delegate_to_qoder`, and the existing single-window Qt activity surface

## 1. Goal

Let Kestrel delegate one active Task Master task to Qoder IDE, monitor the visible Qoder session, and retain delegation state in the existing task ledger.

The slice reuses the proven GUI delegation path. It does not introduce the Qoder Agent SDK, a JSONL broker, a custom subprocess supervisor, per-task worktrees, or a second persistence file.

Success means Kestrel can submit a bounded coding task to Qoder IDE in one reusable workspace, show progress in the existing TaskWorkspace, persist the delegation lifecycle, and stop monitoring honestly without pretending that Qoder IDE itself was terminated.

## 2. In scope

1. Add one native `delegate_task(task_title, goal)` tool.
2. Resolve the task by exact whitespace-normalized title under the ledger lock.
3. Require the task to be active before delegation.
4. Require one inline Kestrel approval before submission.
5. Reuse the existing Qoder IDE window discovery, focus checks, clipboard submission, focus-loss handling, clipboard restoration, and kill-switch checks.
6. Use one persistent `AgentBot-qoder-workspace` Git worktree and one `kestrel-qoder` branch.
7. Allow Qoder IDE to use its normal coding tools, including Bash, under Qoder IDE's own permission prompts.
8. Persist delegation metadata in `task_ledger.json` schema version 2.
9. Read schema version 1 ledgers without modification and migrate them on the next successful mutation.
10. Monitor the Qoder IDE window with the existing screenshot and vision-analysis path.
11. Show progress in the existing TaskWorkspace activity area.
12. Include delegation status in `list_tasks` output.
13. Stop monitoring from Stop/Escape, the global kill switch, and application shutdown.
14. Preserve uncertain state after restart instead of claiming that Qoder IDE stopped.

## 3. Out of scope

| Capability | Reason |
|---|---|
| Qoder Agent SDK, ACP, standalone CLI delegation, Cloud Agents | The existing IDE path is sufficient for this slice and avoids a new runtime boundary. |
| Hard termination of Qoder IDE or its child processes | The GUI path cannot guarantee process-tree cancellation. |
| Kestrel-enforced Bash command allowlists | Qoder IDE owns its tool permissions; Kestrel authorizes the delegation task, not individual Qoder commands. |
| Per-task worktrees or branches | One reusable workspace prevents branch sprawl. |
| Automatic reset, deletion, commit, push, merge, or rebase | These can destroy or publish work and require separate user action. |
| Automatic repair, retry, or re-delegation | Fail closed and report the observed state. |
| Automatic Task Master completion | Delegation completion is evidence about Qoder, not proof that the task is done. |
| Concurrent Task Master delegations | One workspace and one visible Qoder session are supported. |
| New pages, windows, splitters, or TaskWorkspace layout changes | Reuse the existing single-window activity and approval surfaces. |
| Changes to `/task` or `/autonomous` behavior | Existing autonomous flows remain intact. |
| Phone integration | Remains deferred. |
| Relying on `qoder chat` for headless completion | The installed IDE exposes the subcommand, but its blocking and completion behavior has not been verified live. |

## 4. Existing implementation and evidence

The following behavior already exists and is reused:

- `qoder_delegate.py` discovers windows whose title and owning process both identify Qoder, prefers explicit Qoder IDE windows, verifies foreground identity before each input, submits with `Ctrl+L`, `Ctrl+V`, and `Enter`, restores the clipboard, and honors the global kill switch.
- `agent.py` dispatches the existing `delegate_to_qoder` tool and blocks it in group chats.
- `autonomous_loop.py` already treats `delegate_to_qoder` as a delegation action and requires later screenshot/terminal evidence before success.
- `tests/test_qoder_delegate.py` and `tests/test_autonomous_integration.py` provide 63 passing regression tests for the current submission and monitoring contracts.
- The installed Qoder IDE documents `qoder.exe [options] [paths...]` and `--new-window`, so Kestrel can open the fixed workspace directly.

The existing `_delegate_lock` only covers clipboard and keyboard submission. It does not cover Qoder's whole run. Schema version 2 therefore owns the longer-lived active-delegation invariant for Task Master.

## 5. Architecture

```text
AgentWorker thread
  -> agent.delegate_task(task_title, goal)
    -> TaskLedger v2
      -> resolve active task
      -> check no active delegation
    -> read-only workspace preflight when the workspace already exists
    -> Qoder approval handler
      -> Qt inline approval card
    -> TaskLedger v2 start_delegation
      -> recheck task and active-delegation invariant under the write lock
    -> qoder_delegate workspace helpers
      -> verify or create the one worktree
      -> recheck clean and current workspace
      -> open/focus the Qoder IDE workspace window
      -> submit through the existing clipboard path
    -> qoder_monitor.QoderMonitor thread
      -> bounded Qoder-window screenshots
      -> existing vision-analysis callable
      -> TaskLedger v2 updates
      -> Qt progress and ledger_updated signals
```

Responsibilities:

- `task_ledger.py` owns persistent task and delegation state, validation, locking, and atomic writes.
- `qoder_delegate.py` owns Qoder IDE discovery, workspace lifecycle, and prompt submission.
- `qoder_monitor.py` owns bounded observation, status interpretation, and monitor cancellation.
- `agent.py` owns the native tool, exact-title resolution, runtime context, and tool output.
- `agent_gui_qt.py` owns approval presentation, Qt signal delivery, Stop/shutdown wiring, and existing activity display.
- Tests replace window, clipboard, keyboard, capture, analysis, and timing boundaries without replacing production control flow.

## 6. Native tool contract

Add one tool:

```text
delegate_task(task_title: string, goal: string) -> string
```

Validation:

- `task_title` uses the same 1–200 character and whitespace-normalization rules as existing task tools.
- `goal` is non-empty text of at most 4,000 characters.
- Missing titles, duplicate titles, unknown tasks, and non-active tasks fail without writing or notifying.
- The tool is `system_control` and therefore runs sequentially with other write/control actions.
- The tool waits at most 90 seconds for approval and submission, then returns a run summary. It does not wait for Qoder to finish.
- A successful return means the prompt was submitted and monitoring started, not that the task is complete.

`list_tasks` keeps its existing input contract. Its text output gains a bounded delegation suffix for tasks that have a record, for example:

```text
[active] Fix parser — Qoder: running; Tests are still running.
```

No second status tool is added. This limits prompt-budget growth to one new tool schema.

The existing `delegate_to_qoder` tool remains available for ad hoc builds. Its public signature and exact success message remain unchanged. While a Task Master delegation is active, the shared Qoder submission guard rejects another submission with a busy error.

## 7. Ledger schema version 2

### 7.1 Shape

```json
{
  "version": 2,
  "focused_task_id": null,
  "tasks": [],
  "delegations": {
    "task-01": {
      "status": "running",
      "workspace": "C:/Users/USER/AgentBot-qoder-workspace",
      "started_at": "2026-11-30T12:00:00+00:00",
      "updated_at": "2026-11-30T12:00:30+00:00",
      "finished_at": null,
      "last_observation": "Qoder is running the focused Python tests.",
      "error": null,
      "goal_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "goal_chars": 120
    }
  }
}
```

Task records remain exactly the schema version 1 task records. Delegation state is a top-level map keyed by task ID so task validation and lifecycle behavior do not acquire optional per-task fields.

### 7.2 Statuses

| Status | Meaning |
|---|---|
| `starting` | Approved; workspace/submission is in progress. |
| `running` | Prompt submitted; monitoring is active. |
| `completed` | Monitor observed explicit goal evidence. The Task Master task is not completed. |
| `failed` | Monitor observed explicit failure evidence or submission failed after approval. |
| `cancelled` | Kestrel stopped monitoring. Qoder IDE may still be running. |
| `unobserved` | Monitoring was lost, timed out, or interrupted by restart. Qoder IDE may still be running. |

`starting` and `running` are active states. At most one delegation record may be active.

### 7.3 Validation

Schema version 2 must validate:

- `delegations` is a JSON object.
- Every key refers to an existing task.
- Every record has exactly the documented keys.
- `status` is one of the documented values.
- `workspace` is non-empty text.
- All timestamps are timezone-aware ISO 8601 text.
- Active records have `finished_at: null`.
- Terminal records have a valid `finished_at`.
- `last_observation` is at most 500 characters.
- `error` is null or at most 500 characters.
- `goal_sha256` is 64 lowercase hexadecimal characters.
- `goal_chars` is an integer from 1 through 4,000.
- No more than one record is active.

Raw prompts, raw tool inputs, raw tool outputs, screenshots, credentials, and config values are not stored in the ledger.

### 7.4 Migration and recovery

- Version 1 remains readable and is never rewritten merely by opening it.
- The next successful mutation writes version 2 with an empty `delegations` map when migrating from version 1.
- Unsupported versions still fail closed without overwriting the file.
- `recover_delegations()` runs once at GUI startup after a successful ledger load.
- Recovery changes `starting` and `running` records to `unobserved`, sets `finished_at`, and records `MONITORING_LOST_ON_RESTART`.
- Recovery uses the normal ledger lock and atomic write.
- If recovery fails, the existing ledger error surface displays the failure; the file is not overwritten outside the atomic path.

### 7.5 Ledger methods

Add focused methods:

- `start_delegation(task_id, workspace, goal_sha256, goal_chars)`
- `update_delegation(task_id, status, last_observation, error=None)`
- `finish_delegation(task_id, status, last_observation, error=None)`
- `get_delegation(task_id)`
- `list_delegations()`
- `recover_delegations()`

All methods use the existing per-path reentrant lock and atomic replacement. `start_delegation()` rechecks task existence, active task status, and the one-active-delegation invariant under the same lock.

`delete_task()` removes the task's delegation record in the same atomic commit. Existing focus, activate, complete, and reopen operations preserve delegation records.

## 8. Workspace contract

### 8.1 Location and branch

Default workspace:

```text
<repository-parent>/AgentBot-qoder-workspace
```

For the current repository this is:

```text
C:\Users\USER\AgentBot-qoder-workspace
```

Branch:

```text
kestrel-qoder
```

The workspace is created lazily on the first approved delegation.

### 8.2 Creation and verification

- If absent, create it once with `git worktree add -b kestrel-qoder <path> HEAD`.
- If the branch already exists, attach the existing branch with `git worktree add <path> kestrel-qoder`.
- If the path exists, verify that Git reports it as the workspace root and that HEAD is on `kestrel-qoder`.
- If the path is registered to another worktree, refuse.
- If the branch or path is inconsistent, refuse without repairing it automatically.

### 8.3 Preflight

Before every delegation:

1. Verify the workspace root and branch.
2. Run `git status --porcelain` in the workspace.
3. Refuse if any tracked or untracked change is present, excluding ignored files such as `.venv`.
4. Verify the branch is not behind `main`.
5. Refuse with actionable instructions if the workspace is dirty or behind.

Kestrel does not automatically reset, clean, fast-forward, merge, rebase, or delete the workspace. Those actions can destroy Qoder's work and remain manual.

### 8.4 Opening Qoder IDE

- Resolve the Qoder IDE executable from `QODER_IDE_PATH` when set, otherwise from the known Windows install location, then PATH as a final fallback.
- Verify the candidate supports the IDE `--new-window <path>` form before using it.
- Prefer an already-open verified Qoder IDE window whose title contains the workspace folder name.
- If none exists, launch `qoder --new-window <workspace>` and wait up to 10 seconds for a verified workspace window.
- If no verified workspace window appears, refuse before copying or typing.

The submission path remains the existing verified clipboard and keyboard sequence.

## 9. Approval and prompt policy

### 9.1 Approval payload

The inline approval card must show:

- task title
- goal
- workspace path and branch
- statement that Qoder IDE may edit files and use Bash under its own permission prompts
- requirement to use a workspace-local `.venv` for dependency changes
- prohibition on commits, pushes, merges, rebases, destructive commands, secret access, and changes outside the workspace
- 30-minute monitoring limit
- explicit cancellation limitation

The approval timeout is 60 seconds. Denial or timeout creates no delegation record and does not create a missing workspace.

If an `unobserved` record already exists, the approval card must warn that a previous Qoder session may still be running. The user's approval is the explicit confirmation that the previous Qoder session has been checked and stopped; otherwise they must deny the request.

### 9.2 Submitted prompt

The prompt contains:

- the task title and goal verbatim
- the absolute workspace path
- the policy in section 9.1
- an instruction to run relevant tests and report exact commands and results
- an instruction not to claim completion without evidence
- an instruction to stop and report if blocked rather than taking unsafe actions

The prompt and raw goal are not persisted in the ledger. Only the normalized goal's SHA-256 hash and character count are stored.

## 10. Monitoring contract

Create `qoder_monitor.py` with a bounded, interruptible worker.

Constants:

```text
POLL_INTERVAL_SECONDS = 30
MAX_DURATION_SECONDS = 1800
MAX_OBSERVATIONS = 60
MAX_CONSECUTIVE_FAILURES = 3
MAX_OBSERVATION_CHARS = 500
```

Inputs:

- ledger and task ID
- goal text
- stop event
- workspace-window capture callable
- screenshot-analysis callable
- progress callback

Loop behavior:

1. Wait interruptibly for the next poll.
2. Stop immediately if cancellation is requested.
3. Capture only the verified Qoder IDE workspace window.
4. Ask the existing vision path for one of `RUNNING`, `WAITING`, `DONE`, or `FAILED`, plus the shortest supporting terminal evidence.
5. Treat malformed or unsupported output as unknown; do not infer success.
6. Update the ledger with a bounded, redacted observation.
7. Emit a `Qoder:`-prefixed progress line through the Qt signal path.
8. Continue until terminal evidence, cancellation, failure threshold, duration limit, or observation limit.

Status interpretation:

- `DONE` requires non-empty evidence containing the goal's meaningful terms or an explicit success marker such as `tests passed`, `build successful`, or `server running`.
- `FAILED` requires quoted failure evidence.
- `WAITING` remains `running` and reports that Qoder needs user input or approval.
- Three consecutive capture/analysis failures finish as `unobserved` with `MONITOR_UNAVAILABLE`.
- Duration or observation exhaustion finishes as `unobserved` with `MONITOR_LIMIT_REACHED`.
- Cancellation finishes as `cancelled` with `MONITORING_CANCELLED_QODER_MAY_CONTINUE`.

The monitor never retries delegation, repairs code, runs Git writes, or completes the Task Master task.

Progress text is truncated and redacted before it reaches the ledger, Qt signals, chat, or logs. Screenshots are not persisted by this feature.

## 11. Cancellation and shutdown

Stop/Escape, the global kill switch, and application shutdown must:

1. Deny any pending Qoder approval.
2. Set the monitor stop event.
3. Prevent further Qoder submissions.
4. Update the delegation to `cancelled` when the monitor confirms it has stopped.
5. Display the exact user-facing warning: `Monitoring stopped; Qoder may still be running.`

The GUI must not block on an in-flight vision call. Shutdown uses best-effort bounded joins and daemon-thread semantics.

If the global kill switch interrupts clipboard or keyboard submission after the delegation record was created, Kestrel marks the record `cancelled` with the same warning. If submission fails for another reason after approval, it marks the record `failed` with `SUBMIT_FAILED`.

Kestrel does not claim that Qoder IDE or its child processes were terminated. Hard cancellation is explicitly deferred.

## 12. GUI integration

- Reuse the existing inline approval-card pattern and resolved signal.
- Add the approval handler to the agent worker runtime context.
- Extend the shared `ledger_updated` payload with a `delegations` map; existing consumers may ignore the additional key.
- Feed monitor progress through the existing worker-step/activity path.
- Reuse the existing TaskWorkspace summary and activity labels; add no page, window, splitter, or new layout.
- Show focused-task delegation status in the existing ledger summary when available.
- Stop and shutdown call the monitor cancellation path.
- All widget updates occur on the Qt GUI thread through signals.

## 13. Error behavior

Fail closed with concise, non-sensitive errors for:

- task missing, duplicated, or not active
- another delegation active
- approval denied or timed out
- Qoder IDE executable missing or invalid
- workspace missing, invalid, dirty, behind, or registered elsewhere
- Qoder workspace window not found or lost
- clipboard or keyboard submission failure
- ledger read, validation, or atomic-write failure
- monitor capture or analysis failure
- monitoring limit reached

No error path automatically retries, repairs, resets the workspace, changes task status, or overwrites corrupt ledger data.

## 14. Prompt budget

The full native tool catalog remains visible on every turn.

Adding `delegate_task` must not raise the static plan prompt above the existing 4,100 estimated-token ceiling. The implementation must compact other static prompt text by at least the added tool cost while preserving:

- the always-on RAG search and citation directive
- all existing tool semantics
- identity and safety behavior
- stable full-catalog visibility

If the budget cannot be met without semantic loss, implementation stops and reports the measured delta rather than hiding tools or raising the cap.

## 15. Testing and verification

### 15.1 Unit tests

Ledger:

- version 1 reads without rewriting
- first mutation migrates to version 2
- version 2 round-trips delegation records
- invalid status, timestamps, references, hashes, and multiple active records fail without rewriting
- delete removes the delegation atomically
- startup recovery marks active records `unobserved`
- existing task lifecycle tests remain green

Workspace and submission:

- workspace is created once
- dirty workspace is refused
- behind-main workspace is refused
- wrong branch or root is refused
- missing Qoder IDE is refused
- workspace window is verified before input
- existing clipboard, focus-loss, kill-switch, and busy-guard tests remain green
- raw `delegate_to_qoder` behavior remains backward compatible

Approval and active guard:

- denial and timeout create no record or workspace
- approval starts exactly one record
- concurrent starts allow one winner
- raw submission is blocked while a Task Master delegation is active

Monitor:

- each status transition
- evidence requirement for `DONE`
- malformed analysis fails closed
- consecutive-failure threshold
- duration and observation limits
- cancellation and restart semantics
- progress redaction and length bounds
- no automatic Task Master completion

GUI:

- offscreen approval card approve/deny/timeout
- progress appears in TaskWorkspace
- ledger signal includes delegation state
- Stop cancels monitoring
- shutdown does not block the GUI thread

Prompt:

- static prompt remains below 4,100 estimated tokens
- RAG/citation directive remains present

### 15.2 Integration verification

- Fake-window end-to-end test from `delegate_task` through ledger, approval, submission, monitor, and final status.
- Existing 63 Qoder delegation/autonomous integration tests.
- Task ledger, task tool, GUI task ledger, prompt-budget, and adjacent regression suites.
- `py_compile` and `git diff --check`.

A real Qoder IDE smoke requires separate approval because it uses the external Qoder service and may consume account quota. It must verify workspace opening, prompt submission, Bash/test visibility, monitoring, and the Stop warning in that order.

## 16. Acceptance criteria

1. The user can ask Kestrel to delegate an active task and approve it inline.
2. Qoder IDE opens the single `AgentBot-qoder-workspace` workspace and receives the task prompt.
3. Qoder IDE can use Bash and run tests under its own permission prompts.
4. A second delegation is refused while one is active.
5. A dirty or behind workspace is refused without automatic repair.
6. Delegation status persists in `task_ledger.json` schema version 2.
7. Version 1 ledgers remain readable and migrate only on a successful mutation.
8. TaskWorkspace shows bounded live progress.
9. `list_tasks` includes delegation status without adding another tool.
10. Stop/Escape and shutdown stop monitoring and warn that Qoder may still be running.
11. Restart marks lost monitoring as `unobserved` rather than claiming success or cancellation.
12. No SDK dependency, sidecar store, per-task worktree, automatic commit/push/merge/reset, automatic repair, or automatic task completion is introduced.
13. Focused and adjacent regressions pass, with the known pre-existing sandbox ACL failure handled according to the user's standing instruction.

## 17. Commit boundary

This spec is written for review and is not committed. No production code, dependency installation, commit, or push is authorized by this document alone.
