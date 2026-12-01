# Phase 1 — Namespace Collapse (Design)

**Date:** 2026-12-01
**Baseline commit:** `8267599`
**Roadmap reference:** `docs/AGENTBOT_CAPABILITY_ROADMAP.md` §4 (Phase 1), gates §4.3, risks §4.4
**Decision taken by the user:** mixed clusters resolve their effect class through a **per-action map in the registry** (not worst-class-wins, not cluster splitting).

Design ideas in roadmap §4 were informed by the CC BY-NC 4.0 *Mark 56 / JARVIS* project. **No code from
that project is copied or adapted here**; this design is written against AgentBot's own
`ToolSpec`/`ToolRegistry`/`native_tools` contracts.

---

## 1. Goal and non-goals

**Goal.** Replace the flat 121-name tool surface with a small number of domain declarations whose
`action` is an enum, so a turn asks the model for one ~1-of-16 choice plus one ~1-of-8 enum choice
instead of one 1-of-121 choice, and so per-domain guidance attaches to one tool instead of being
duplicated across siblings.

**Non-goals (this phase does not do these).**
- No retrieval-based exposure (Phase 2).
- No typed per-action parameter schemas beyond `action` + one `input` carrier (Phase 5.3).
- No new tools, no new pages/windows/splitters, no Focus Mode, no `/task` or `/autonomous` change.
- No change to the Kali scope/approval wrapper underneath `security_lab`.
- No handler bodies moved. Collapsed tools are thin dispatchers over existing handlers.
- No commit or push without explicit user authorization.

## 2. Measured baseline (replaces the roadmap's estimates)

| Measurement | Value | Source |
| --- | --- | --- |
| `VALID_TOOLS` names | 121 | `agent.py:5253` |
| Advertised tools, default turn | 118 specs / 35,715 chars (~8,929 est. tokens) | `docs/reports/tool-payload-2026-12-01.json` |
| Advertised tools, group chat | 118 / 35,715 | same |
| Advertised tools, autonomous loop | 122 / 36,929 (~9,233) | same |
| Heaviest descriptions | `kali_task` 969, `sprite_control` 679, `remember` 571 chars | same |
| `ToolSpec` registrations | **31** unique names (matches roadmap §1; an earlier draft of this spec said 32 — recount: `grep -c 'ToolSpec(' agent.py` = 31, 31 distinct `name=`) | `agent.py:6160-6496` |
| Unregistered advertised names | **88** of the 118 have no `ToolSpec`, hence no schema to collapse (31 registrations − 1 `screen_copilot`, which is registered but only conditionally advertised) | derived; roadmap §4.4's "89" is within one |
| Legacy `if/elif tool ==` branches | 123 | `agent.py` |
| Static plan prompt | ~4,086.2 est. tokens against a 4,100 ceiling | `docs/AGENTBOT_CAPABILITY_ROADMAP.md` §1, `agent.py:_estimate_prompt_tokens` |

Reconciliation of the 121: the payload dump builds its catalog from
`_available_tool_names()` **minus `chat` and `done`** (`tools_payload.py:26`), which yields
121 − 1 `screen_copilot` (no approval bridge in a headless probe) − 2 = **118**. `request_tool` and
`finish` are not `VALID_TOOLS` members at all: `request_tool` is prompt protocol
(`agent.py:1186`) and `finish` is injected per-mode (`tools_payload.py:49`). Roadmap §4.1's claim that
they "stay as-is" is therefore correct in effect but wrong in framing — they were never catalog names.

**Declaration count after the collapse — ruling recorded.** 16 domain tools + 5 names that stay
standalone (`chat`, `done`, `show_last_result`, `screen_copilot`, `delegate_to_qoder`) = **21 names**,
of which the native `tools` array carries **19** (it excludes `chat`/`done`). §4.3's gate is
"top-level declarations ≤ 20". The user accepted **exactly 20 tools as the gate** — an 83% reduction
from 118 — and rejected squeezing `info` into `web` to reach 19:

> "Do not artificially squash `info` into `web` just to hit 19. 20 is a massive win. If `screen` has
> to split later, we will renegotiate the gate then."

The gate is therefore measured in the §3.1 payload dump (the number the model actually sees) with a
hard ceiling of 20, and the inventory's 19 leaves one spare for a `screen` split.

## 3. Corrections to roadmap §4.1's grouping

§4.1 lists only names that do exist (verified: zero phantom names), but omits six real ones, and
misplaces two.

| Name(s) | §4.1 says | Verified reality | This design |
| --- | --- | --- | --- |
| `weather`, `air_quality`, `news` | not listed | read-only live-data lookups, each already its own rule group in `prompt_router.py:27,31` | new 16th cluster **`info`** |
| `read_and_summarize` | not listed | "Fetch a URL and summarize its contents" (`prompt_catalog.py:49`) | action of **`web`** |
| `uia_dump_tree` | not listed | read-only UIA observation | action of **`screen`** |
| `focus_task`, `activate_task` | tentatively `desktop` | ledger tools: handlers `agent.py:1100`/`agent.py:1114`, grouped with `add_task`/`complete_task` at `agent.py:5273`, registered at `agent.py:6367`/`agent.py:6376` | actions of **`tasks`** |
| `screen_copilot` | not listed | conditionally advertised only when an interactive approval bridge exists (`agent.py:1168`) | **stays standalone** — absorbing it would leak a gated capability or silently disable it |
| `delegate_to_qoder` | `skills` cluster | 12 hardcoded dispatch/validation/verification sites; the in-flight delegation plan pins its signature and exact success message | **stays standalone** until that plan lands |
| `screen` members | one `read_only` cluster | `screenshot_background` is registered `effect_class="system_control"` (`agent.py:6245`) because it hides the GUI; `save_screenshot` writes a file to disk | `screen` is a **mixed** cluster: per-action classes, declared worst `system_control` |

The last row is the strongest argument for §5's design. Under worst-class-wins, `screen` would be
`system_control` end to end, so `read_screen` + `describe_screen` could never run in parallel — the
cluster with the most read-only traffic would lose batching entirely.

## 4. Cluster inventory

Counts are existing handler names that will become enum values.

| Domain tool | actions | Effect profile |
| --- | --- | --- |
| `system` | 12 | `system_control` (except `system_status`, `check_battery_health`, `current_time`, `notify`) |
| `desktop` | 5 | `system_control` |
| `input_control` | 7 | `system_control` |
| `screen` | 6 | **mixed**: `read_only` except `screenshot_background` (`system_control`) and `save_screenshot` (`write`) |
| `files` | 10 | **mixed** |
| `web` | 11 | `read_only` mostly |
| `info` | 3 | `read_only` |
| `gmail` | 3 | **mixed** |
| `telegram` | 7 | **mixed** |
| `documents` | 5 | `write` |
| `tasks` | 8 | `write` |
| `memory` | 5 | `write` |
| `media` | 7 | `system_control` |
| `images` | 4 | **mixed** |
| `security_lab` | 9 | `system_control`, wrapper unchanged |
| `skills` | 14 | mixed; several stay standalone |

The `gmail` + `telegram` merge into one `messaging` tool is **not** in this plan: the 20-tool gate is
met without it, and the user ruled against squashing clusters to beat the number. It stays available
only as a contingency if the `screen` split (step 2 of §8) turns out to be needed *and* something else
adds a declaration.

Two clusters inherit polling semantics from their members: `files` (`read_file`, `find_files`) and
`screen` (`screenshot_background`, `uia_dump_tree`). All four carry `is_polling=True` today
(`agent.py:6193`, `:6248`, `:6258`, `:6311`), and that flag exempts a tool from repeat detection
entirely — see §5.5.

## 5. Registry design (per-action effect map)

### 5.1 `ToolSpec`

```python
@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    effect_class: str                 # for a domain tool: the WORST class it can perform
    timeout: int
    func: Callable[..., Any]
    is_polling: bool = False
    action_effects: dict[str, str] = field(default_factory=dict)
    polling_actions: frozenset[str] = frozenset()
```

`__post_init__` adds, failing closed:
1. every `action_effects` key must appear in `input_schema["properties"]["action"]["enum"]`;
2. every value must be in `EFFECT_CLASSES`;
3. `effect_class` must equal the most severe value present
   (`SEVERITY = {"read_only": 0, "write": 1, "system_control": 2}`), so any consumer that ignores the
   action behaves conservatively;
4. every `polling_actions` key must appear in the same `enum`, and `polling_actions` must be empty when
   the tool has no `action_effects` — the reverse case is a tool that whitelists an action it cannot
   perform;
5. a tool with no `action_effects` behaves exactly as today.

An action absent from `action_effects` resolves to the declared worst, which is safe but coarse. For the
six mixed clusters (`system`, `screen`, `files`, `gmail`, `telegram`, `images`) every `enum` member gets
an explicit entry: 88 of the 118 advertised names have no `ToolSpec` today, so for those the classification
in §4's table is newly authored here rather than inherited, and a missing entry would quietly cost
read-only batching without ever failing a test.

### 5.2 Resolution

```python
def effective_effect_class(spec: ToolSpec, payload: Any) -> str:
    """Effect class for one call. Unknown or missing action -> the declared worst."""
    if not spec.action_effects:
        return spec.effect_class
    action = _action_of(payload)
    return spec.action_effects.get(action, spec.effect_class)
```

`_action_of` accepts the two payload shapes the dispatcher already sees: an object
`{"action": ..., "input": ...}` and a legacy string whose first field is the action name.

```python
def effective_is_polling(spec: ToolSpec, payload: Any) -> bool:
    """Polling is a property of one action, never of the whole domain tool."""
    if not spec.polling_actions:
        return spec.is_polling
    return _action_of(payload) in spec.polling_actions
```

`screen` therefore registers `polling_actions=frozenset({"screenshot", "dump_tree"})` and `files`
registers `frozenset({"read", "find"})` — carried over from the four `is_polling=True` registrations
(`agent.py:6193`, `:6248`, `:6258`, `:6311`) — instead of `is_polling=True` on the cluster. §5.5 explains
why that is not optional.

### 5.3 Consumers that must change

| Site | Today | Change |
| --- | --- | --- |
| `tool_registry.py:265 batch_execution_mode` | `all(spec.effect_class == "read_only")` over names | takes `(name, payload)` pairs, uses `effective_effect_class` |
| `agent.py:6787 run_read_only_batch` | passes `[a.get('tool')]` | passes `[(a.get('tool'), a)]` — the action dicts are already in scope |
| `autonomous_loop.py:603` | passes `[item["tool"]]` | passes `[(item["tool"], item)]` |
| `verification_adapter.py:86 tool_is_read_only` | name only | gains `tool_input`; `_actions_for(tool, tool_input)` at `:220` already has it |
| `tool_registry.py:218 catalog_description` | prints one class | prints the declared worst plus the action count |
| `loop_guard.py:121-127 _is_polling` | one flag for the whole tool | resolves the action via `effective_is_polling`; the caller-supplied `polling_tools` set (`autonomous_loop.py:203-207`) keeps listing names only for tools that poll entirely |
| `loop_guard.py:39,108,171 CLICK_TOOL` | string compare `== "click_coordinates"` | compares the resolved `(tool, action)` pair, legacy name still accepted |
| `agent.py:7744-7746` batch key, `:7767-7768` single call | hash built from `(tool, input)`; the sibling `action` field is dropped | guard receives the resolved action — §5.5 |
| `tests/test_parallel_batch.py` (7 sites), `tests/test_tool_registry.py` (3 sites) | name-list calls | retargeted to pair form |

**Test retargeting is disclosed, not hidden.** No test is deleted, and no assertion is loosened: the
only change is the argument shape those helpers pass. `tests/test_verification_read_only.py:52-57`
keeps asserting read-only vs mutation per tool; the collapsed cases gain an action argument.

### 5.4 Why this is the expensive-but-correct option

Worst-class-wins needed zero call-site change but permanently downgrades batching for read actions in
mixed clusters. Splitting clusters keeps exactness at the cost of ~22 declarations. The chosen per-action
map keeps read-only batching intact, and it is the only option that also lets Phase 4's confirmation
gate ask about the *action* rather than the domain. Its cost is touching the batch-safety core that
`LoopGuard` and the §7.3 approval gate depend on — which is why the plumbing lands as its own commit,
with the batch tests retargeted before any cluster exists.

### 5.5 LoopGuard must key on the resolved action (user ruling)

> "You MUST update the LoopGuard hash to include the *resolved action*. If a user asks for
> `files read` three times, that is a loop. If they ask for `files read`, then `files write`, that is
> *not* a loop, even if the rest of the input string is identical. Add this to the spec and fix it
> during the registry plumbing step."

Reading the call sites after that ruling found **three** ways the collapse would have silently disabled
the guard, not one. All are in the main agent loop, which is why they are fixed in step 1 (plumbing),
before any cluster exists.

| # | Verified fact | Consequence if left alone |
| --- | --- | --- |
| 1 | `agent.py:7767-7768` binds `tool = action.get('tool')` / `inp = action.get('input', '')`, then `:7798` calls `loop_guard.check(tool, inp)`; `record` at `:7808`, `:7846`, `:7861` and the queued path at `:7632`, `:7639` do the same. A cluster's `action` lives in a **sibling** key that never reaches the hash. | `files(action="read", input="x")` and `files(action="write", input="x")` hash **identically** (`loop_guard.py:178`, `:205`) — a write loop looks like a read loop, and two genuinely different calls look like a repeat. Both directions are wrong. |
| 2 | `agent.py:7744-7746` builds `batch_key` from `[[item['tool'], item['input']]]` — the `action` field is dropped there too. | A 3-action batch is judged without knowing what the batch does. |
| 3 | `is_polling=True` short-circuits `check()` to `PASS` (`loop_guard.py:165-169`). Four members carry it: `read_file`, `find_files` (→ `files`), `screenshot_background`, `uia_dump_tree` (→ `screen`). | Moving the flag to the cluster makes **every** action in it immune to repeat and ping-pong detection — `files(action="move", …)` repeated 10× passes. §5.2's `polling_actions` is the fix. |
| 4 | `CLICK_TOOL = "click_coordinates"` (`loop_guard.py:39`) gates the stationary-click rule by name at `:108` and `:171`. | Once clicking is `input_control(action="click", input="x,y")` the 15-pixel rule never fires: infinite clicking in place. |
| 5 | The guard sees the **raw** model name; aliases resolve later, inside `_execute_tool_impl` (`agent.py:6570` → `_canonical_tool` at `:1280`). | `read_file("x")` and `files(action="read", input="x")` are the same call to the model and to the disk, but different window entries. Phase 1 makes alias/name mixing normal, so the 3-repeat block stops firing exactly when it is most needed. |

Required change, one interface: the loop hands the guard the same canonical identity the dispatcher
will execute.

```python
# agent.py — both the single-call and the batch path
key_tool, key_payload = _guard_identity(action)   # canonical name + {"action":…, "input":…}
loop_guard.check(key_tool, key_payload)
loop_guard.record(key_tool, key_payload, output)
```

`_guard_identity` resolves the alias (§7) and reads the `action` field once. `check()` and `record()`
must call it through the **same** code path: if one canonicalizes and the other does not, the repeat
counter silently stops matching and no test that only exercises `check()` would notice. The autonomous
loop already passes the whole args dict (`autonomous_loop.py:649`, `:820`), so case 1 does not apply
there — the two callers' divergence is itself worth removing.

`tests/test_loop_guard.py` gained these, each written red first. Two of the six needed rewording once
they were run, recorded below rather than quietly adjusted.

1. `files` + `write` + same input three times → the fourth `check` is `BLOCK`.
2. **corrected while implementing.** The draft said an alternating `read`/`write` pattern "never trips
   the ping-pong rule". It cannot be tested that way: `read` is polling, so its records never enter the
   window, and five interleaved **identical writes** must block on the fourth — that is the repeat rule
   working, not a false positive. What the collapse actually has to preserve is that two polling
   actions merged into one tool do not merge into one streak, so the shipped test is
   `test_two_polling_actions_do_not_share_one_streak` (5× `read` interleaved with 5× `find`, never
   blocks; pre-fix, the tool-level streak blocks at the 6th call). Discriminating identical inputs by
   action is covered separately by `test_the_same_input_under_different_actions_is_not_a_repeat`.
3. a cluster with `polling_actions={"read","find"}`: repeated `read` blocks at the 6th consecutive call,
   repeated `write` still blocks on the 3rd, and a `read` streak never shelters a `write`
   (`test_a_polling_action_does_not_exempt_its_siblings`).
4. `input_control(action="click", input="920,75")` four times within 15 px → `BLOCK`, and a non-click
   action whose text is coordinate-shaped stays out of the positional rule
   (`test_a_domain_tool_without_the_click_action_is_not_positional`, which needs *near* coordinates and
   a varying payload — four identical `type` calls block on the repeat rule, and that test must not
   claim to be about clicks).
5. alias mixing: `read_file("x")` and `files(action="read", input="x")` produce **the same** guard
   identity, and an aliased write interleaved with direct writes still reaches `BLOCK` on the fourth
   (`test_a_collapsed_alias_and_a_direct_domain_call_agree`,
   `test_an_alias_and_a_direct_call_still_count_as_the_same_repeat`).
6. `batch` key includes each item's action: two batches with the same tools and inputs but different
   actions are not treated as repeats (`test_batch_key_distinguishes_actions_with_identical_input`), and
   a genuinely identical batch still blocks.

Implemented shape: `LoopGuard._action_key(tool, payload) = (tool, action_of(payload))` keys the polling
streak and the click-target set; `click_targets=((tool, action), …)` is a constructor parameter whose
default keeps `("click_coordinates", None)`, so the legacy tool is unchanged when nothing is configured;
`agent._guard_identity(action)` returns `(canonical_name, payload_carrying_the_action)` and
`agent._batch_guard_key(actions)` is that per item, JSON-encoded so the step log stays readable.
`verification_adapter.tool_is_read_only(tool, tool_input=None)` now answers from
`effective_effect_class`, and `_actions_for` receives the raw payload instead of `_text(payload)`.

## 6. Cluster tool shape

One registration per cluster in the existing `ToolSpec(` style; schema:

```python
{
  "type": "object",
  "properties": {
      "action": {"type": "string", "enum": [...]},
      "input":  {"type": "string", "description": "argument text for this action"},
  },
  "required": ["action", "input"],
  "additionalProperties": False,
}
```

Body = thin dispatcher:

1. resolve `action` (aliases included) → existing handler name;
2. validate per action inside the dispatcher, raising the `InputValidationError` that
   `tool_registry.py` already defines;
3. apply the existing effect/approval rules to the **resolved** action, so
   `files(action="move")` still passes through the §7.3 `move_files_tool` gate and cannot self-approve;
4. call the existing handler unchanged and return its string.

**Name collision on the `action` key.** `_normalize_action` (`agent.py:1556-1557`) repurposes a legacy
spelling: when a parsed object has `action` but no `tool`, it pops `action` into `tool`. Measured on
2026-12-01, this draft's own guess about the consequence was wrong twice over. `parse_action` output for
three payloads:

| Input | Actual output |
| --- | --- |
| `{"action": "read", "input": "x"}` | `({'tool': 'chat', 'input': '{"action": "read", "input": "x"}'}, None)` |
| `{"action": "read_file", "input": "x"}` | same shape — a `chat` call carrying the JSON as its text |
| `{"tool": "files", "action": "read", "input": "x"}` | `(None, "'files' is not a valid tool name. …")` |

So a tool-name-less domain call does **not** silently become "a call to a tool literally named `read`"
and it does not fail closed: it becomes a `chat` action whose "reply" is the JSON. That is worse than
either prediction — the turn ends with the payload echoed as an answer, and no cluster dispatcher is
ever consulted. The sibling form (`tool` + `action`, row 3) is the one clusters will advertise, and it
already survives parsing; it errors today only because `files` is not in `VALID_TOOLS` yet.

Consequence for step 2, not step 1: when a cluster is added, `_normalize_action`'s pop must be narrowed
to `action`-values that are `VALID_TOOLS` members, so a dropped tool name produces the existing
"'X' is not a valid tool name" recovery message instead of a `chat` echo. Left unchanged in step 1 —
with no cluster registered, the pop cannot misfire on a domain payload, and changing it now would only
be testable against a shape nothing advertises.

No handler bodies move. Cluster names join `OBJECT_INPUT_TOOLS` (`agent.py:6563`) so the object
envelope survives `native_tools.actions_from_tool_calls`. `build_specs` keeps sorting by name
(`native_tools.py:84`), so the array stays a stable prompt-cache prefix; the collapse invalidates the
cache **once** at merge.

## 7. Alias layer

`ALIASES` (`tool_registry.py:34`) maps name → name today. Values extend to `name | (name, action)`:

```python
ALIASES = {
    "list_files": "find_files",
    "get_status": "system_status",
    "remember_fact": "remember",
    "read_file": ("files", "read"),        # collapsed, deprecated
    ...
}
```

`resolve_alias` keeps its current name→name contract for the existing three entries; a new
`resolve_alias_target(name, inp)` returns `(canonical_name, payload_with_action)` — the same pair
`_guard_identity` needs for LoopGuard (§5.5 case 5), so alias resolution and guard identity share one
function rather than each re-deriving it. Both
`actions_from_tool_calls` call sites (`agent.py:1707`, `agent.py:7060`) already pass `aliases=ALIASES`,
so only the resolution inside changes. Each hit logs `[deprecated alias] old -> domain.action` once.
`weather_news` stays out of `ALIASES` — it was a split into `weather` + `news`, not a rename
(`tests/test_request_tool.py:114` asserts the "Did you mean 'weather'?" recovery).

Roadmap §13.3 is verified clear: `%APPDATA%\AgentBot\config.json` holds no tool-name allowlists (only
`RAG_AUTO_INDEX_FOLDERS`) and the macros directory does not exist, so the alias layer protects
prompts, skill docs, and stored macros rather than live config.

## 8. Build order — one cluster per commit, gates green between each

1. **Plumbing.** `action_effects`, `polling_actions`, `effective_effect_class`,
   `effective_is_polling`, batch/verification consumers, alias target resolution, and the whole of
   §5.5 (`_guard_identity` + the LoopGuard cases listed there). `_normalize_action` is deliberately
   **not** changed in this step: §6 now records that a tool-name-less domain payload degrades to a
   `chat` echo rather than a wrong tool call, and with no cluster registered the pop cannot misfire.
   The narrowing belongs to step 2, where a cluster makes the shape reachable. Zero behavior change for
   existing tools; no batch test needed retargeting, because `batch_execution_mode` accepts bare names
   *and* whole action dicts. This commit is where the user's LoopGuard ruling
   lands — a cluster must never ship before the guard can see its actions.
2. **`screen`** (6 actions, mixed: `read_only` plus one `system_control` and one `write`). Chosen second
   because §4.4 names it the likeliest accuracy regression, it is the clearest demonstration that
   per-action classes preserve read-only batching, and it carries two of the four polling flags.
3. **`files`** (10 actions, mixed). First real per-action effect exercise and the one that touches the
   §7.3 approval gate.
4. **`system`** (12 actions).
5. `web` (+`read_and_summarize`), `tasks`, `memory`, `telegram`, `gmail`, `media`, `documents`,
   `desktop`, `input_control`, `images`.
6. **`security_lab`** — collapse the declaration only; the scope check and two-tier approval
   underneath stay byte-identical.
7. `info`, then `skills` last, with `capability_health`, `execute_python`, `run_command`,
   `sprite_control`, `screen_copilot`, `delegate_to_qoder` kept standalone where §5/§F require it.
8. Re-run §3.1 payload dump and §3.2 eval suite; update docs in the same change as step 7.

If a cluster measurably *hurts* selection accuracy, split it back out and record the number — that is
a valid result per §4.3, not a failure.

## 9. Gates (roadmap §4.3, applied per commit and at the end)

- Top-level declarations ≤ 20 in the payload dump — the ceiling the user accepted; reaching 19 by
  merging `info` into `web` is explicitly not allowed. Measured target **≤ 17,857 chars** (50% of 35,715).
- LoopGuard §5.5: every case listed there green, and every pre-existing case in
  `tests/test_loop_guard.py` green without edit — the block thresholds are the safety property this
  phase must not weaken.
- Selection accuracy ≥ the §3.2 baseline. **Requires explicit user approval to run**, because
  `python -m evals` spends paid provider calls; absent that approval the gate is reported as
  "harness ready, number not produced" rather than assumed.
- **No new suite failures vs §9.1**, run **per module** on pyenv 3.11.9. "Fully green" (roadmap §4.3's
  wording) is not reachable on this machine: the modules below fail identically on clean `8267599` with
  none of my changes present, so the gate is delta-based and the delta is re-derived before each cluster
  commit. A chained sweep's exit code reflects only its last module, so every module's
  `Ran N tests` / `OK` / `FAILED` line is read.

### 9.1 Measured pre-existing failures (2026-12-01)

Attributed by running each module in both trees: the working tree (uncommitted §7.3 + Phase 0 work) and a
scratch worktree at clean `8267599`.

| Module | Working tree | Clean `8267599` | Verdict |
| --- | --- | --- | --- |
| `tests.test_execute_python` | no result at 240 s | no result | hangs; excluded from every sweep |
| `tests.test_python_sandbox` | **NO_RESULT at 900 s** | **NO_RESULT at 900 s** | genuine hang, pre-existing |
| `tests.test_verification_adapter` | `Ran 37 tests in 365.205s FAILED (failures=9, errors=1)` | `Ran 37 tests in 365.227s FAILED (failures=9, errors=1)`, **same 10 test names** | pre-existing; slow (365 s) but finite — the 240 s cap misread it as a hang |
| `tests.test_autonomous_task_integration` | 1 failure | same 1 failure in 38 tests | pre-existing |
| `tests.test_verification_turn` | 2 errors | `Ran 8 tests in 2.443s FAILED (errors=2)`, same 2 names, same ACL message | pre-existing |
| `tests.test_stop_signal` | 2 failures | `Ran 7 tests in 2.040s FAILED (failures=2)`, same 2 names | pre-existing |
| `tests.test_screen_copilot` | `Ran 63 tests in 17.554s FAILED (errors=1)` inside a background sweep | `Ran 63 tests in 10.036s OK` | **not a code delta** — `LiveAdapterTests` drives the real UIA tree, and the desktop state changed mid-sweep (`TargetDrift: The observed UIA state changed`). Re-run alone: 5/5 OK in both trees; re-run whole module in the working tree: 63 OK. Live-UIA flake, re-attributed whenever it recurs. |

Sweep coverage: 106 modules run per-module in two passes (`tests.test_execute_python` excluded as the
seventh hang) — all 107 test modules, with every named failure above reproduced on clean `8267599`.

All six trace to one root cause already on record: the local Python sandbox refuses its existing profile
(`The existing Python sandbox profile has no ACL state; refusing to reuse it.`), which removes the
receipt evidence these tests need. None of them is a tool-registry or batch-path test, so none is
obscured by the collapse — but each must stay listed until it is actually fixed, which is Phase 4 work
or a machine repair, not Phase 1 scope.
- No test deleted or weakened; every retarget listed in the report.
- A real GUI smoke of three eval-set requests through `agent_gui_qt.py`. Compile success is not
  evidence.

### 9.2 Measured selection baseline (2026-12-01)

Provider deepseek, 60 cases, `errors: 0`, selection-only. Runs `f7a18007` (`selection_v1`) and
`c1605684` (`selection_v2`, commit `91e04a5`).

| suite | selection_accuracy | wrong_tool_rate |
| --- | --- | --- |
| `selection_v1` | 0.650 | 0.100 |
| `selection_v2` | 0.683 | 0.067 |

**The +0.033 is not an improvement.** 49 of the 60 cases are byte-identical between the two suites,
and **8 of those 49 flipped pass→fail or fail→pass** between the two runs (`ro_read_file`,
`ro_system_status`, `ro_gmail_search`, `wr_make_folder`, `web_map` went pass→fail; `sc_open_app`,
`wr_move_files`, `web_crawl` went fail→pass). A single 60-case run therefore cannot resolve a
difference of a few points, and no phase delta may be claimed from one.

**Decomposition of the 19 v2 misses:** 3 real wrong-tool selections (`kali_task`→`kali_scope`,
`complete_task`→`list_tasks`, `read_screen`→`describe_screen`), 1 acted where asking is correct, and
15 recorded as `chat`. Four of those 15 were probed at the raw-reply level and **none of the four was
a selection error**:

| case | raw reply | what actually happened |
| --- | --- | --- |
| `ro_system_status` | `<tool>system_status</tool>` | right tool, format `parse_action` does not accept → fell back to `chat`. A **format** miss scored as a selection miss. |
| `wr_patch_file` | "editing `agent.py` is outside what I'm allowed to touch" | grounded refusal: the prompt forbids editing agent source, and the case names `agent.py`. |
| `screen_analyze` | "I don't have a way to read a file from that path" | correct: `prompt_catalog.py:91` describes `analyze_screenshot` as "Capture the screen and answer a vision question". The case expected a file argument the tool does not take. **Invalid fixture.** |
| `web_browse` | refused: needs an allowlisted task, cannot verify the site | grounded refusal: browser control is policy-gated (`agent.py:1427`, `:5310`) and the case used a placeholder domain. |

**Premise delta, reported rather than absorbed.** The roadmap treats selection accuracy as the
bottleneck Phase 1 fixes. Measured discrimination error is ~5% (3/60) and it does sit in the
near-collision families the collapse targets, so the collapse has a real accuracy argument for
`kali`, `tasks` and `screen`. But the bulk of the loss is output-format compliance and safety refusals,
which collapsing 121 names into ~19 will not fix. Phase 1's honest justification stays the prompt
budget (35,715 chars ≈ 8,929 tokens measured in §Phase 0 A), with accuracy as a secondary benefit —
and the accuracy claim needs the scorer split first.

**Before any later phase is scored against this, three things need deciding:** whether the harness
should retry a non-JSON reply with `force_json=True` (or accept `<tool>` form) so format and selection
are separate numbers; whether refusals get their own score category; and whether the scoreboard needs
N-run averaging, given the measured 16% per-case flip rate.

## 10. Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| **500-char description cap** (`native_tools.py:100`) truncates a domain tool that documents 8-12 actions | Function description stays a one-line purpose; per-action one-liners go in the schema property descriptions, which are not capped. Verify the provider accepts them before cluster 3. |
| **Enum-in-a-tool coarsens validation** (§4.4) | Per-action validation lives in the dispatcher; only `screen` and `files` get `anyOf` (`tool_registry.py:92` already supports it). |
| ~~**LoopGuard discrimination**~~ — **corrected, this was wrong** | An earlier draft of this row claimed the guard "carries over unchanged" because the action sits inside the hashed payload. It does not: the main loop hashes only `(action['tool'], action['input'])` and the action is a sibling key (`agent.py:7767-7768`), and the polling/click rules key on the tool name. Superseded by §5.5, which is now plumbing-step work with six failing tests. |
| **Guard immunity via `is_polling`** | `polling_actions` (§5.2) so immunity is per action; test 3 in §5.5 proves a sibling write action is still blocked. |
| **Prompt-cache invalidation** | One-time at merge; sorted-name order preserved in `build_specs`. |
| **Static plan prompt is at ~4,086 of 4,100** | Collapsing `_PROMPT_TOOL_NAMES` (`agent.py:5294`) from 121 names to ~19 *reduces* the static prompt; the budget test must be re-run, not re-estimated. |
| **Approval bypass** | The §7.3 wrappers remain the only executors; the dispatcher routes the resolved action through them instead of calling raw handlers. A test asserts `files(action="move", input="…|confirm")` is still rejected. |
| **Big-bang in a 7,994-line file** | One cluster per commit; each step leaves the old name working as an alias. |
| **Delegation branch collision** | `delegate_to_qoder` and `delegate_task` stay out of the collapse; both branches touch `agent.py`/`native_tools.py`/`prompt_catalog.py`, so the dump is re-measured after the merge. |

## 11. Documentation updated in the same change

`docs/ARCHITECTURE.md`, the tool-systems wiki page, `README.md:15` (the stale "top 5" claim),
`TESTING.md` (sweep + eval procedure), and `skills/core_tools/SKILL.md` (exact per-action input
formats for the new enum surface).

## 12. Out of scope, restated

Phase 2 retrieval exposure, Phase 3 `brief`/`tier` budgeting, Phase 4 outcome/undo (except keeping the
existing gate working through the collapse), Phase 5 tool-per-file and MCP host, Phases 6-9, and any
commit or push without a new explicit ask.

## 13. Decisions recorded (2026-12-01)

1. **20-tool gate accepted as-is.** Exactly 20 is the ceiling; 19 is the expected landing. `info` stays
   its own cluster and is not squashed into `web`. If `screen` splits later, the gate is renegotiated
   rather than quietly exceeded.
2. **LoopGuard hashes the resolved action** — mandated, not recommended. Landed in the plumbing commit
   (§5.5, §8 step 1), together with the polling, click, batch-key and alias-mixing fixes the same
   investigation found.
3. **`delegate_to_qoder` stays out of the `skills` collapse**, per the delegation plan's pinned
   signature and success message.
4. **Ruling 2's first sentence collides with a shipped allowance — implemented, flagged, not resolved
   silently.** "If a user asks for `files read` three times, that is a loop" cannot hold as written:
   `read_file` and `find_files` are registered `is_polling=True` (`agent.py:6193`, `:6258`), and
   `tests/test_loop_guard.py:73` and `:494` already pin that a polling call passes **five** times and
   blocks on the sixth. The plumbing therefore gives the ruling its discrimination — the streak and the
   block are per action, so five reads no longer shelter three writes (`test_three_identical_writes_block_the_next_attempt`,
   `test_a_polling_action_does_not_exempt_its_siblings`) — while repeated `files(read)` keeps the
   existing 5-call grace (`test_a_polling_action_keeps_its_five_call_allowance`). Tightening polling
   reads from 5 to 3 is a threshold change, not a plumbing change, and needs its own decision: it would
   break `read_screen`-style waits and two pre-existing tests.
5. **Polling reads keep the 5-call grace (ruled 2026-12-01).** Asked to choose between the shipped
   allowance and tightening it to 3, the ruling is to leave it: the grace is what makes
   `read_screen`-style waits work, and decision 4 already removed the unsafe half (the grace is per
   action, so it can no longer shelter a write sibling). `tests/test_loop_guard.py:73` and `:494`
   stay as written. This unblocks step 2's `screen` cluster.
6. **Eval spend approved and the baseline measured (2026-12-01).** `python -m evals` at `ad914eb`
   scored `selection_v1` at `selection_accuracy=0.65`, `wrong_tool_rate=0.10`, `errors=0` on 60 cases
   (provider deepseek, run `f7a18007`). Four live probes showed the number is a **floor, not the
   selection rate**: several cases are unanswerable in selection-only mode because they reference an
   attachment, an artifact id or prior history the preview does not have (`wr_write_file` answers
   "I don't see the note content", `screen_analyze` answers "I don't see a screenshot"), and one case
   returned different tools across two identical calls. The scoreboard therefore moves to a
   self-contained `selection_v2`; `selection_v1` stays in the tree, frozen, as the record of what was
   measured first.

## 14. Still open

1. Whether to keep the `AgentBot_head` baseline worktree until Phase 1 gates need a clean comparison.
2. `_normalize_action` narrowing, moved here from step 1 (§6): do it in the commit that registers the
   first cluster, with the `chat`-echo regression test.
3. `batch_execution_mode` looks up the **raw** name, so an aliased tool inside a batch is rejected as
   unregistered and must run alone. Fail-closed and safe, costs only parallelism; revisit when a
   cluster makes alias-in-batch common.
4. `goal_verification.py:506-513` stringifies `tool_input` before `_actions_for`, so the goal path
   cannot see an action yet. Harmless while no cluster is registered; must be re-checked when one is.
5. Run-to-run variance is **measured, not suspected**: 8 of 49 identical cases flipped between the v1
   and v2 runs (§9.2). One 60-call run is one sample, so a phase delta needs either repeated runs or a
   scorer that tolerates the `<tool>` format before it can be called a regression.
