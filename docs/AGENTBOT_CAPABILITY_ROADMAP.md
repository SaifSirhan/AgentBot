# Kestrel — Capability & Tool-Scaling Roadmap

**Status:** **Phases 0-6 are complete and on `main`.** Ruled 2026-12-13: the roadmap **pauses here**, and **Phases 7-9 remain unauthorized** — no sub-agents, no self-extension, no ambient recall, and none of them scheduled without explicit review (§9.2-§9.4).
**Written:** 2026-12-01. **Baseline commit:** `8267599` (`feat(tasks): add focus and activate chat tools`).
**Superseded for anything past Phase 6 by** `docs/KESTREL_AUTONOMY_ROADMAP.md` (Phases 10-18) — read that one for autonomy, senses and self-improvement; this document stays the record of how the tool surface got to its current shape.
**Audience:** an implementing agent. Everything below marked **verified** was read from this repo at the commit above. Items marked **inferred** or **unknown** need re-checking before you rely on them.

### Status board (2026-12-13)

| Phase | State | Where the record is |
| --- | --- | --- |
| 0 — payload dump, eval baseline, alias net | complete | `tools_payload.py`; `docs/reports/tool-payload-*.json` and `docs/reports/routed-exposure-2026-12-08.json`; `tool_registry.py:47` (`ALIASES`) |
| 1 — namespace collapse | complete | §4.1's cluster table and §4.3's dump-by-dump history; census **24** live declarations, `VALID_TOOLS` **138** |
| 2 — retrieval-based exposure | complete | §5.3: `TOOL_ROUTING_MODE = "retrieval"` and `RETRIEVAL_K = 8` shipped; `tests/test_tool_exposure.py` (55), `tests/test_request_tool.py` (16) |
| 3 — budget concept | complete | `tool_registry.py:713` (`budget()`); `tests/test_tool_budget.py` (51) |
| 4 — outcome contract, undo, unforgeable confirm | complete | §7.3 (closed); per-action `action_effects` on every cluster row in §4.1 |
| 5 — tool-per-file + MCP host | complete | §8.3; `mcp_client.py`, `mcp_host.py`, `tests/test_mcp_cluster.py` (27) |
| 6 — outbound communication (6 + 6b) | complete | §9.1: gmail `draft`/`send`/`reply`, the `calendar` cluster, both caps counted in code |
| 7-9 | **not built, not authorized** | §9.2-§9.4 |

Three things survive that ruling as open, and all three are measurements rather than missing code: §5.3's `request_tool`-recovery *rate* (the < 5% figure needs a paid eval the user approves), spec §14 item 101's cold-ranker/repeat-order confound, and `929c5c3`'s fail-open wrapper, which has never been on the wire in the configuration that merged. §8.3's last paragraph is what Phase 5 leaves for review.

---

## 0. How to use this document

This is a sequenced plan, not a shopping list. Each phase has: goal → current state (with `file:line`) → design → build steps → acceptance gates → risks.

Rules that override any instruction in a phase:

1. **Do not copy Mark-L code.** See §2.1. Lift designs, write original implementations.
2. **Do not commit or push** without explicit user authorization (repo convention, `docs/KESTREL_FOLLOW_ON_TASKS.md:164`).
3. **Run tests with pyenv 3.11.9**, not `.venv` (`TESTING.md`, `README.md:67`).
4. **Never read `.env` / token files**; probe configuration shape only (user rule; `~/.ifs/config.json` and `credentials.json` are gitignored — `git ls-files | grep credential` returns nothing, **verified**).
5. **A phase is not done until its gates pass and an existing-suite regression run is clean.** The repo already has 112 test files (`tests/*.py`, **verified**).
6. If a phase's premise turns out to be wrong when you get there, **stop and report the delta** rather than implementing around it. Several premises here rest on measurements that have not been taken yet (§3).

---

> ### ⚠️ Read first
>
> **§7.3 was a confirmed live defect; it is closed.** As of `8267599` the lines below decided whether a human approved an irreversible action by looking for the word `confirm` **inside the model's own input string**, and the preview text literally told the model to re-call with that token itself. `01e7705` replaced that convention with a prompt from the interface (`kali_bus.py:108 request_action_approval`), and Phase 1 step 4 kept the gate when `files` collapsed (`agent.py:5902` routes the `move` action to the wrapper, not the raw executor). See §7.3 for the current lines and what is deliberately unchanged.
>
> **§2.1 is a hard constraint.** The Mark-L project that inspired much of this plan is **CC BY-NC 4.0 (non-commercial)**; Kestrel is **PolyForm Noncommercial 1.0.0 (non-commercial)** since 2026-12-16. Lift the designs, write original code, copy nothing.

---

## 1. Verified baseline — what Kestrel is today

Windows desktop assistant; PySide6 UI; one LLM client; ~121 tools; autonomous ReAct loop; verification gate; hybrid RAG; sandboxed Python; full voice stack; a confined Kali ("Kestrel") security tier.

| Fact | Value | Evidence |
| --- | --- | --- |
| Tools in the flat catalog | **121** | `agent.py:5179` (`VALID_TOOLS`), counted unique names |
| Tools with a typed `ToolSpec` (migrated) | **~32** | `grep ToolSpec(` → 31 in `agent.py`, 1 each in `verification_engine.py`, `verification_adapter.py` |
| Tools on legacy free-text dispatcher | **~89** | 121 − 32; un-migrated names get `_string_input_schema(text)` at `native_tools.py:95` |
| Tools actually sent per turn | **all of them, minus `chat`/`done`** | `agent.py:1683` → `build_specs(sorted(allowed - {"chat","done"}))`; `allowed` returns `VALID_TOOLS` at `agent.py:1168` |
| Per-tool description cap | 500 chars | `native_tools.py:100` |
| Effect classes | `read_only` / `write` / `system_control` | `tool_registry.py:16` |
| Batch limit | 3 actions; `request_tool` must be alone | `tool_registry.py:19,25` |
| Mid-turn tool grant | exists, fails closed, fuzzy name correction, group-chat block | `agent.py:1278` (`_grant_requested_tool`), control extras at `agent.py:6959` |
| Python sandbox | AppContainer + Job Object, outbound loopback denied, HMAC-signed deletion receipts; cold setup 420 s / warm 120 s; missing-ledger and unowned-label refusals retained; persistent test ledgers with tracked-grant cleanup | `docs/KESTREL_FOLLOW_ON_TASKS.md`: 2026-12-08 remediation sweep passed 133/133 modules, 4,111 tests run (8 skipped), all 15 original failing cases; source hashes unchanged |
| Module sizes | `agent.py` 7,920 lines; `agent_gui_qt.py` 8,962; `python_sandbox.py` 2,284; `screen_copilot.py` 2,028; `hud_core.py` 1,699; `autonomous_loop.py` 1,217 | `wc -l` |
| Published wiki | 56 sections, snapshot `d5a79e5d`, baseline `8267599` | `wiki.v1.db` `section` table |

### 1.1 Absent capabilities (verified by `grep -ril` over all root `*.py`)

`mcp` · `calendar` · `subagent` · `rollback` · `keyring` · `browser_extension` · `clipboard_history` — **zero hits each**. `undo` hits only `telegram_scrubber.py` (message-delete UX, not action reversal). `parallel` hits exist but mean batched tool calls, not concurrent agents.

### 1.2 Documentation drift — trust the code

- ~~`README.md:10` claims failover "between eight different LLM providers".~~ **Resolved 2026-12-16 (README rehaul).** The README now states one client in its own words. `docs/ARCHITECTURE.md:27-33` was already correct, and `CHANGELOG.md` confirms `deepseek-flash` was added as "one client".
- ~~`README.md:15` claims the router "injects only the top 5 relevant tools".~~ **Resolved 2026-12-16 (README rehaul).** The README now describes the shipped behaviour: `ROUTING_MODE = "retrieval"` (`prompt_router.py:262`), `RETRIEVAL_K = 8` and `MAX_EXPOSED_ROWS = 20` (`:266-267`), with `all` kept reachable as a config flip. The quote this item preserved from `prompt_router.py:250` ("it never hides tools to fit") is itself pre-Phase-2 history — the default stopped shipping the whole catalog when retrieval landed.

**Closed 2026-12-03** (spec §11, step 9): both rows are fixed in `README.md`, together with three more the
two bullets above do not list — the "base prompt under 1.5k tokens" claim (measured 15,732 chars = 3,933.0 est
tokens in the populated tree), the "API keys for whichever LLM providers" line in Requirements, and the ExpeL
line that says lessons "automatically update the agent's core rules" (`CORE_RULES` is a literal with no writer;
lessons land in `rules_path()` and are injected capped at 500 chars). `docs/ARCHITECTURE.md` also contradicted
itself about the tool path in its turn-loop list. `TESTING.md`'s "Ran 1753 tests … OK" row is replaced by the
per-module sweep figures, which is what the tree actually produces. The published wiki needed no edit: its
`tool-systems` page names no retired tool.

---

## 2. Constraints that shape every phase

### 2.1 The Mark-L license wall

`C:\Users\USER\Mark-L\LICENSE` lines 1-6: **Creative Commons Attribution-NonCommercial 4.0 — "Commercial use is not permitted."** Kestrel is **PolyForm Noncommercial 1.0.0** (`LICENSE`, README §License; MIT until 2026-12-16).

Consequences:
- No vendoring, no pasted functions, no derived modules, no porting of a file into this repo. Both projects are non-commercial now, but under **different term sets**: CC BY-NC 4.0 demands attribution and defines its own terms, which PolyForm Noncommercial 1.0.0 does not match, so copying still entangles the license chain. Copy nothing.
- **Ideas, architectures, parameter names for concepts, and published measurements are not the protected expression.** Read `providers/schema.py` and `core/undo.py` for the reasoning, then write an original module against Kestrel's own `tool_registry.py` contracts.
- Do not add Mark-L as a git submodule, dependency, or fixture. Do not copy its `readme.md` prose into Kestrel docs.
- Attribution: keep a design-credits note (see §12) naming the project and its CC BY-NC licence — that satisfies the spirit of BY and warns future contributors.

**Report-level instruction:** any diff that shows verbatim or near-verbatim Mark-L source must be rejected at review.

### 2.2 Why tool scaling is a prerequisite, not a nice-to-have

`prompt_router.py:250`'s docstring records a failed experiment: keyword/regex tool selection **starved turns of tools the model could use, and the agent then reported those capabilities as missing.** The revert sent the whole catalog on every turn and made over-budget an error (`"raise max_tokens instead of hiding tools"`).

That revert was correct **for regex routing**. Two things have changed since:

1. `request_tool` + `_grant_requested_tool` (`agent.py:1278`) exist: a mis-filtered tool is now recoverable mid-turn, fail-closed, with fuzzy name matching. **This is the safety net that filtering always needed.**
2. The catalog is now 121 tools with ~89 untyped, and MCP (§8) would take it past 1,000.

**Non-negotiable design rule for this repo:** *no filtering mechanism may ship without the recovery path wired to it.* Phase 1 therefore ships the grant path and the core floor **before** any tool is hidden.

### 2.3 Also true, and it argues for typing

~89 tools advertise a single free-text `input` string. Mark-L removed its one free-text tool for exactly this reason (`readme.md`, "The things that were measured and were not what they looked like"): a tool that asks a model to write Python and runs it, with rules stated only in the prompt, broke the project's own architecture "because every other one declares typed parameters and lets the model fill them in". Kestrel's equivalent risk is `run_command` and the un-migrated `execute_python` neighbours — the sandbox closes the execution hole (§1), but the *selection* hole (free text, no enum, no validation) remains open.

---

## 3. Phase 0 — Measurement and safety net (do this first, ~half a day)

Nothing in §4-§11 is worth doing without numbers, because the last attempt at this failed silently and the failure was only discovered by reading behaviour. This phase must run **before** Phase 1.

### 3.1 Deliverable A — per-turn tool payload dump

New script `tools_payload.py` (or `tests/../tools/` — follow the repo's flat root layout):

- Build the exact `tools` array `agent.py:1683` builds, using the real `build_specs` + real registry descriptions. **Do not reimplement the sizing logic**; import it, so the number reflects production.
- Print: tool count, total chars, total chars/1000 as a rough token figure, and a per-tool breakdown sorted descending.
- Print the same for three scenarios: default turn, group-chat turn (`GROUP_MODE`, `SAFE_GROUP_TOOLS`), autonomous-loop turn (`autonomous_loop.py:36` `CONTROL_TOOLS`).
- Emit `docs/reports/tool-payload-<date>.json` so later phases can diff against it.

**Gate:** a committed baseline JSON and the top-15 most expensive tools listed in the PR description.

### 3.2 Deliverable B — tool-selection eval baseline

Extend `evals.py` (11.9 KB, exists) with a **fixed task set**: 40-60 natural-language requests, each with the single correct tool name (and, where the request is ambiguous, the expected "ask" or `request_tool`). Cover:

- every effect class, both easy (`weather`) and adversarial (`close the browser but not my editor`)
- near-collisions you actually have: `open_website` / `google_search_and_open` / `browse_web` / `crawl_site` / `map_site` / `web_fetch`; `read_screen` / `describe_screen` / `analyze_screenshot` / `screenshot_background`; `set_reminder` / `set_reminder_at` / `schedule_task` / `add_task`; `write_file` / `patch_file` / `edit_docx_safe` / `edit_document` — **every one of these eighteen names is now an `ALIASES` row**, verified against the table's keys rather than against prose (`tool_registry.py:43-47`, `:54-55`, `:85-92`, `:98-105`, `:153-154`), so whoever writes the §3.2 tasks chooses a spelling per fixture on purpose. It is not cosmetic: `evals.py:193-204` canonicalizes through `call_action`, so a retired-spelling fixture scores the **alias layer**, while the thing this step actually changed is what the model sees — the cluster form is what the prompt advertises now (`_PROMPT_TOOL_NAMES` **23** names, native payload **25**
rows — re-measured on 2026-12-07 after `skills`; the **50 / 52** this note carried was a mid-step reading, and the
25-vs-23 gap is `kali_task`/`kali_scope` withheld from the static line by `prompt_catalog.SECURITY_TOOLS`). Either write every near-collision task in the cluster form, or keep both variants as separate tasks and label which half each measures.
- requests needing zero tools (must not fire one)
- requests needing a tool that is currently **hidden/disabled** (`screen_copilot` when `_copilot_available()` is false, `agent.py:1169`) — expected outcome: `request_tool`, not a refusal

Record **selection accuracy %**, **wrong-tool rate**, and **median steps to completion**. This is the metric every later phase must not regress.

**Gate:** baseline committed, reproducible, and the exact interpreter + command documented. If `evals.py` cannot drive the loop offline, say so in the report and define the harness you built instead — do not fake a number.

### 3.3 Deliverable C — alias layer (mechanical, enables everything after)

`VALID_TOOLS` names are referenced by the verification adapters, `prompt_router`, skills docs, tests, and (inferred, verify) the `%APPDATA%\Kestrel\config.json` allowlists and macro files. Before renaming anything:

- Add a `ALIASES: dict[str, str]` in `tool_registry.py` and resolve at the single dispatch entry (`agent.py:1283`, the `if name not in VALID_TOOLS:` guard) **and** in `_grant_requested_tool`, so old names keep working in prompts, macros, and stored config.
- Log alias use to stderr so you can see which names are still live in the wild before deleting them.

**Gate:** every existing test passes with no test file edited; a test proves an alias routes to the new canonical tool with the same validation.

---

## 4. Phase 1 — Namespace collapse (121 → ~15 top-level declarations; renegotiated 2026-12-08 to a **25-row catalog**, ≤ 20 moved to Phase 2 per-turn exposure — §4.3)

**The highest-leverage change in this document.** Most of the 121 names are not capabilities; they are *actions inside one capability*.

### 4.1 Design

Collapse each cluster into one declaration whose `action` is a short `enum` and whose remaining parameters are typed. The model then makes one 1-of-~15 choice plus one 1-of-~8 enum choice, instead of one 1-of-121 choice — and the fat per-domain guidance stays attached to the single tool that needs it, rather than being duplicated across siblings.

Suggested groupings, derived from the actual `VALID_TOOLS` set:

| New tool | Absorbs | Effect class |
| --- | --- | --- |
| `system` | `open_app`, `lock_pc`, `sleep_pc`, `shutdown_pc`, `restart_pc`, `set_volume`, `media_control`, `system_status`, `check_battery_health`, `notify`, `beep`, `current_time` | ~~`system_control`~~ mixed → per-action class, as landed: `status`/`battery`/`time` `read_only`, the other nine `system_control`; declared class is the worst (spec §9.9, 2026-12-02); **`undo_volume` added 2026-12-08 as a new act (`system_control`), so the cluster carries thirteen** |
| `desktop` | `list_windows`, `focus_window`, `close_window`, ~~`window_*`~~ | ~~`system_control`~~ **mixed → per-action class, as landed (spec §9.17, 2026-12-06)**: `list` `read_only`, `focus`/`close` `system_control`; declared class is the worst, so the tool stays `system_control`. ~~`window_*`~~ — **no such family exists**: `grep "def minimize_window\|def maximize_window"` matches nothing in `agent.py` at this row's baseline or after, so the fourth member was a family name rather than a census and the cluster landed with three acts |
| `input_control` | `click_coordinates`, `type_text`, `get_pixel_color`, `uia_click`, `uia_type`, `save_macro`, `play_macro` | ~~`system_control`~~ **mixed → per-action class, as landed (spec §9.18, 2026-12-06)**: `click`/`type`/`play_macro` `system_control`, `uia_click`/`uia_type`/`save_macro` `write`, `read_pixel` `read_only` (`agent.py:7253-7261`); declared class is the worst, so the tool stays `system_control`. The three UI-writing acts keep the class `system[open_app]` carries, and `read_pixel` is the first case where the classifier itself — not only `verification_adapter.LEGACY_READ_ONLY_TOOLS` — states a pixel read is observation |
| `screen` | `read_screen`, `describe_screen`, `analyze_screenshot`, `save_screenshot`, `screenshot_background` | ~~`read_only`~~ **mixed → per-action class**, as landed: `read`/`describe`/`dump_tree` `read_only`, `save` `write`, `analyze`/`screenshot` `system_control` (`bc38aef`, `261347e`) |
| `files` | `find_files`, `read_file`, `write_file`, `patch_file`, `move_files`, `make_folder`, `find_and_open_folder`, `list_symbols`, `repo_map`, `read_artifact` | mixed → per-action class, as landed: five reads `read_only`, `write`/`patch`/`move`/`mkdir` `write`, `open_folder` `system_control`; declared class is the worst |
| `web` | `search_web`, `read_and_summarize`, `google_search_and_open`, `open_website`, `browse_web`, `web_fetch`, `crawl_site`, `map_site`, `crawl_managed`, `run_recipe`, `deep_research` | ~~`read_only` mostly~~ **mixed → per-action class**, as landed: `search`/`summarize`/`fetch`/`map`/`crawl`/`managed_crawl` `read_only`, `research` `write` (it saves a .md report), `open`/`google_open`/`browse`/`recipe` `system_control`; declared class is the worst (spec §9.10, 2026-12-03) |
| `gmail` | `gmail_unread`, `gmail_read`, `gmail_search` (+ Phase 6's `send`/`reply`/`draft`) | ~~mixed~~ ~~**`read_only`, as landed (spec §9.14, 2026-12-05)**: all three acts were `read_only` because the library requested only the `gmail.readonly` scope and issued `.list()` / `.get()`~~ — **mixed → per-action class, as landed (Phase 6, 2026-12-12)**: `unread`/`read`/`search` `read_only`, `draft`/`send`/`reply` `write`, so the declared worst makes the cluster `write`. The forecast moved the cell exactly as predicted — the library now requests `gmail.modify` + `gmail.send` (`gmail_tool.py:38-41`) and issues `drafts().create` / `messages().send`, which is a mutation the §9.14 class could not describe. `send` and `reply` also carry the §7.3 human relay (a preview first; `execute: true` asks; never a model-writable `confirm`), a per-turn cap of 3 enforced in code (`agent.py:4794`), and a receipt rule in the verification engine that treats "sent" as unproven without the message id Google returned (`verification_adapter.py:_verified_delivery`) |
| `telegram` | `send_telegram_message`, `telegram_user_send/delete/edit`, `send_image_telegram`, `search_group_chat`, `grep_group_chat` | mixed |
| `calendar` | nothing retired — a new surface (Phase 6b, 2026-12-12) | **mixed → per-action class, as landed**: `list`/`search` `read_only`, `create`/`update` `write`, so the declared worst makes the cluster `write`. The library requests the narrow pair `calendar.readonly` + `calendar.events` (`calendar_tool.py:READ_SCOPES`/`WRITE_SCOPES`), not full `calendar`, and keeps its own token file (`config.memory_path('calendar_token.json')`) so a calendar grant never rides on the Gmail token. Both writes carry the §7.3 relay (preview first; `execute: true` asks; never a model-writable `confirm`), a per-turn cap of 3 enforced in code (`agent.py:CALENDAR_WRITE_LIMIT`, reset beside `reset_gmail_sends()`), and a receipt rule that treats a booking as unproven without the event id Google returned (`verification_adapter.py:_verified_calendar_write`). `delete` is deliberately absent — the roadmap asked for read/create/update, and an un-undoable act needs its own decision |
| `documents` | `edit_document`, `read_word_doc`, `set_word_language`, `inspect_docx`, `edit_docx_safe`, ~~`office_editor` paths~~ | ~~`write`~~ **mixed → per-action class, as landed (spec §9.16, 2026-12-06)**: `inspect` `read_only`, the other four `write`; declared class is the worst (`write`), timeout 45 s advertised only. ~~`office_editor` paths~~ — **not a tool**: `office_editor` is a module and `safe_edit_docx` its function; no `ToolSpec` carries either name in either tree, so the fifth member is `edit_docx_safe` and the row always listed it twice |
| `tasks` | `add_task`, `complete_task`, `focus_task`, `activate_task`, `list_tasks`, `todo`, `set_reminder`, `set_reminder_at`, `list_reminders`, `schedule_task` | ~~`write`~~ **mixed → per-action class, as landed (spec §9.11, 2026-12-03)**: `list`/`reminders` `read_only`, the other eight `write`; declared class is the worst (`write`), timeout 10 s from the slowest predecessor |
| `memory` | `remember`, `forget`, `rag_search`, `list_brains`, `set_name` | `write` |
| `media` | `youtube_search`, `play_on_youtube`, `queue_on_ytm`, `close_music_tab`, `stream_media`, `get_video_links`, `musicapp_control` | ~~`system_control`~~ mixed → per-action class, as landed: six acts `system_control`, `musicapp` `write`; declared class is the worst, so it stays `system_control` (spec §9.15, 2026-12-06). ~~`video_player` paths~~ — **no such tool exists**: `video_player` has 0 occurrences in the repo's Python, at this row's baseline commit and after; playback goes through `stream_media`'s mpv/VLC |
| `images` | `generate_image`, `describe_image`, `reply_with_gif`, `send_gif`, ~~`gif_*`~~ | ~~mixed~~ **mixed → per-action class, as landed (spec §9.19, 2026-12-06)**: `describe` `read_only`, `generate` `write`, `reply_gif`/`send_gif` `system_control`; declared class is the worst, so the tool stays `system_control`, with `timeout=60` because the cluster's handlers already wait 60 s (`agent.py:5641`, `:5717`) and 45 would advertise less than the code does. **4 members, not 5**: ~~`gif_*`~~ is a **family name, not a tool** — no declaration carries it in either tree, the four names are still `VALID_TOOLS` entries at `agent.py:5579`, the dispatcher no longer branches for any of them (`:8211-8212` are gone, resolved through `images_tool` instead), and the only other gif-named function in the repo's own code is `search_gif` (`gif_tool.py:24`), an internal helper imported *by* those handlers at `agent.py:5340` and `:5383` and never registered |
| `security_lab` | ~~`kali_task`, `kali_scope`, `hardware_scan`, `recommend_models`, `whitelist`~~ **not members — 4, not 9, as landed (spec §9.20, 2026-12-06)**: `scan_file`, `scan_process`, `quarantine_file`, `list_quarantine` | `system_control`, **keep the existing scope/approval wrapper exactly as-is underneath** — held by ruling on 2026-12-06 ("leave Kali alone"): `kali_task` and `kali_scope` keep their own declarations, their hidden-unless-security-turn routing and their two-tier approval, and the rule-reach A/B prints `kali_scope,kali_task` on the same two lines in both trees. `hardware_scan`, `recommend_models` and the autocorrect word-list editor `whitelist` were never security-tool-surface names (each is a flat `elif` branch with no spec) and stay flat by the second ruling until step 8 takes them onward. **All three have since landed**: `hardware_scan` and `recommend_models` are now the acts `info[hardware]` and `info[models]` (spec §9.21, 2026-12-07), and `whitelist` is now `skills[autocorrect]` (spec §9.22, 2026-12-07) — so nothing in this row is still flat, and `security_lab`'s four members are the only names it collapsed. |
| `info` | `weather`, `air_quality`, `news`, `hardware_scan`, `recommend_models` → acts `weather`, `air_quality`, `news`, `hardware`, `models` | **all five acts `read_only`, as landed (spec §9.21, 2026-12-07)**: only `weather` and `news` ever carried a `ToolSpec`, so the collapse removes one declaration (23 → 22) and adds five `ALIASES` rows (97 → 102); `timeout=20` is the number both predecessors carried. Group safety is preserved act by act — `weather`, `air_quality` and `news` each sat in `SAFE_GROUP_TOOLS` and the two machine names did not — so `info` is group-safe only for the three reads through `GROUP_SAFE_ACTIONS["info"]` (`agent.py:257`); naming the cluster without that row would have handed an unapproved group the hardware and model scans. `hardware_scan` and `recommend_models` are the second case of spec §14 item 57: before the collapse `verification_adapter._actions_for` returned nothing for them and `tool_is_read_only("hardware_scan")` was False, so declaring them `read_only` is what makes a machine-read claim evidenceable for the first time |
| `skills` | `skill_manage`, `load_skill`, `capability_health`, `run_command`, `execute_python`, `clipboard_read/write`, `watch_folder`, `stop_watching`, `watch_system_condition`, `sprite_control`, `post_to_social`, `send_maps_url`, `send_maps_list` → acts `manage`, `clipboard_read`, `clipboard_write`, `watch`, `unwatch`, `watch_condition`, `publish`, `maps_link`, `maps_links`, `autocorrect` | *last group; several stay standalone*. **LANDED 2026-12-07 as ten acts, not eleven (spec §9.22)**: this row spells thirteen names, but §8 keeps `capability_health`, `run_command`, `execute_python` and `sprite_control` standalone **and `load_skill` stayed out too** — the router resolves it per routed turn, it is the last `audit_tools.SPECIAL_TARGETS` entry pointing outside `agent.py`, and it holds a whole-tool `SAFE_GROUP_TOOLS` seat with no `GROUP_SAFE_ACTIONS` row, so folding it in would have granted a group turn `skills[clipboard_write]` (spec §14 item 72, ruled 2026-12-07: the carve-out is accepted and spec §8's step-8 line names it). The ten collapsed members carry **no** `ToolSpec`, so 8b is pure addition on the census (**22 → 23**); they are **2,904** of the **3,746** payload chars in the pre-collapse thirteen schemaless rows (`load_skill` 327, `show_last_result` 265, `run_command` 250 stay), and the dump lands at **25 rows / 15,218** rather than the 24 this row predicted. `whitelist` arrived here rather than in `info` because it writes a stored list (spec §14 item 69, closed). Group permissions are unchanged — `SAFE_GROUP_TOOLS` 8 and `GROUP_SAFE_ACTIONS` 5 rows are byte-identical — and `skills` is absent from both, so a group turn is refused wholesale with the message naming `skills (any action, including the clipboard)` |

`chat`, `done`, `request_tool`, `finish`, `show_last_result` stay as-is.

\* **Ruled 2026-12-03 by reading the handlers, as this table required.** `focus_task` (`agent.py:1195`) and
`activate_task` (`:1209`) resolve a title with `_task_id_by_title` and mutate the Task Master ledger under
`ledger._lock`; neither reaches a window or `os_control`, so they are `tasks` actions and the `desktop` row no
longer lists them. Their difference survives: `TaskLedger.focus_task` (`task_ledger.py:173`) only commits a new
focused id and leaves status alone, while `activate_task` (`:180`) refuses anything not `planned` and moves it to
`active`, demoting the previously active task. Pinned by
`tests/test_tasks_cluster.py::test_focus_and_activate_are_ledger_tools_not_window_tools`. The published wiki's
`Task Ledger System` page does still teach all five ledger spellings, which is spec §14 item 20's open decision.

### 4.2 Build steps

1. Add `actions: {...}` enum support to `ToolSpec` (typed per-action parameters where a cluster needs them; a single `params` object is acceptable for v1).
2. **Trim descriptions and schema text per tool group** (added 2026-12-01; measured, not assumed). Name
   collapse is a declaration-count lever: the `screen` collapse removed six names for **−1,156** chars, while
   the ≥50% gate needs **−17,191** from the 35,048 chars measured at `4a7fa32`. So the character budget is a
   separate pass over `description` strings and schema property boilerplate, re-dumped with §3.1 after each
   group. It runs **before** further clusters: the 4,100-token static-prompt guard was red in the project tree
   by 98.5 est tokens (394 chars), and no cluster ships while it is red. Cutting a description
   cuts a selection signal, so §3.2 re-runs afterwards — paid calls, approval required.
   **First slice landed 2026-12-02** (`0f22f34` on the delegation branch, merged into `main` as `5018a93`):
   prose only — 43 tool descriptions, `CORE_PERSONA`, two `prompt_router.RULES` sections and the plan tail, with
   every schema, effect class, timeout and threshold untouched. Static prompt **16,796 → 15,988 chars
   (3,997.0 est)** in the populated tree, so the guard is green again, and the §3.1 dump drops **748 chars**
   (35,048 → 34,300 at 114 declarations). Full per-module sweep re-run on the merged tree: **112 modules
   discovered, 110 run, 2,338 tests, 106 green**, and the 4 red are §9.1's same-named sandbox rows. The step
   is *not* finished: **16,443 chars still separate the tree
   from ≤17,857**, and what is left is parameter blocks and per-tool schemas, not adjectives. The §3.2 re-run
   for this slice is still owed.
3. For each cluster: write the domain tool as a thin dispatcher over the **existing handlers** — do not move handler bodies. Registration stays in the per-tool `ToolSpec(` sites (31 at the baseline, **27** after `files`, **25** after `system`: five of the ten `files` names were registered, five were advertised without a schema, and three of the twelve `system` names were registered, nine advertised without a schema; each cluster adds one. Counted the same way on this tree: **25** after `web` — `search_web` was its only registered name — and **21** after `tasks`, whose ten names split five registered / five inline branches — the same −4 sites `files` took) — and still **21** after both `memory` and `telegram`, each of which traded the one registered member it had for the cluster row, and **22** after `gmail` — the first cluster of this step with **no** registered member to trade, so its row is pure addition: three `ToolSpec`-less names carried by inline dispatcher branches (`c8ceabc`: `agent.py:7743-7745`) retired, one `ToolSpec` added — and still **22** after `media`, which traded the one registered member it had (`musicapp_control`, `bb40d84`: `agent.py:7620`) for the cluster row while six more names left the dispatcher's inline branches), and **23** after `documents`, whose five names were every one of them inline branches, so nothing was traded and the row is pure addition again. **Thirteen clusters landed this way:** `screen` (spec §9.3, `bc38aef` + `261347e`), `files` (spec §9.7, 2026-12-02): ten actions, ten `ToolSpec` names retired behind eleven `(domain, action)` aliases and replaced by one cluster (net −9 declarations), `system` (spec §9.9, 2026-12-02): twelve actions, three registered names retired behind thirteen `(domain, action)` aliases — the twelve members plus the pre-existing `get_status` — and replaced by one cluster (net −11 declarations, −2,774 payload chars), `web` (spec §9.10, 2026-12-03): eleven actions behind eleven aliases, −2,262 payload chars, `tasks` (spec §9.11, 2026-12-03): ten actions behind ten aliases, −9 declarations, −1,996 payload chars and — uniquely until now — **−36 static-prompt chars**, because five of its names were single-sentence stubs, and `memory` (spec §9.12, 2026-12-04): five actions behind six aliases, **−722 payload chars with the declaration count unchanged at 21**, because only `remember` of its five names ever had a `ToolSpec` — the cluster replaces it one-for-one and the other four gain a schema they never advertised, and `telegram` (spec §9.13, 2026-12-04): seven actions behind seven aliases, **−1,518 payload chars with the declaration count unchanged at 21** (`telegram_user_send` traded for the cluster row) and **+48 static-prompt chars** — 514 chars of six stub lines and one schema line out against 562 chars of cluster line in, the smallest rise of the three clusters that raised it, and `gmail` (spec §9.14, 2026-12-05): three actions behind three aliases (`tool_registry.ALIASES` **64 → 67**), **−254 payload chars** — three names out carrying 805, the cluster in at 551, zero shared-name size changes — with the advertised set down two (`_PROMPT_TOOL_NAMES` **62 → 60**, dump `tool_count` **64 → 62**) and the `ToolSpec` census **up** one, and **+382 static-prompt chars** — one 491-char action-profile line in (490 of text plus its newline) against three stub lines totalling 109 chars out counting each newline (33, 41 and 35; 106 of text), the whole cluster's cost in a single catalog row and every character of the rise accounted for, and `media` (spec §9.15, 2026-12-06): seven actions behind seven aliases (`tool_registry.ALIASES` **67 → 74**), **−1,262 payload chars** — seven names out carrying 2,220, the cluster in at 958, zero shared-name size changes — with the advertised set down six (`_PROMPT_TOOL_NAMES` **60 → 54**, dump `tool_count` **62 → 56**) and the `ToolSpec` census **unchanged at 22**, and **+244 static-prompt chars**: one 883-char cluster line in (882 of text plus its newline) against seven stub lines totalling 627 chars out counting each newline (620 of text), less 12 chars from three retargeted `CORE_RULES` sentences (381 → 369), and `documents` (spec §9.16, 2026-12-06): five actions behind five aliases (`tool_registry.ALIASES` **74 → 79**), **−928 payload chars** — five names out carrying 1,584, the cluster in at 656, zero shared-name size changes — with the advertised set down four (`_PROMPT_TOOL_NAMES` **54 → 50**, dump `tool_count` **56 → 52**) and the `ToolSpec` census **up** one to **23**, the second pure-addition cluster of the step, and **+282 static-prompt chars**: one 591-char cluster line in (590 of text plus its newline) against five stub lines totalling 309 chars out counting each newline (304 of text), and `desktop` (spec §9.17, 2026-12-06): three actions behind three aliases (`tool_registry.ALIASES` **79 → 82**), **−367 payload chars** — three names out carrying 851, the cluster in at 484, zero shared-name size changes, 52 → 50 rows — with the advertised set down two (`_PROMPT_TOOL_NAMES` **50 → 48**, dump `tool_count` 52 → 50), the `ToolSpec` census **up** one to **24** (the third pure-addition cluster: none of its three names had a schema), `VALID_TOOLS` **131 → 132**, and **+297 static-prompt chars** (**−2 lines**: 133 chars of three stub lines out against one 430-char cluster line in), which left the manual ratchet with **5** characters of headroom; and `input_control` (spec §9.18, 2026-12-06): seven actions behind seven aliases (**82 → 89**), **−1,193 payload chars** — the largest single-cluster cut of the step, seven rows out at 2,055 against one 862-char row in, zero shared-name changes, **50 → 44** rows — with the advertised set down six (**48 → 42**), the `ToolSpec` census **down** three to **21** (the only cluster of the step that reduced it: four of its seven members had a schema, three did not, so trading four for one is negative), and **+80 static-prompt chars** (**−6 lines**: 715 out, 795 in); and `images` (spec §9.19, 2026-12-06): four actions behind four aliases (**89 → 93**), **−363 payload chars** — four rows out carrying 1,160 against one 797-char row in, zero shared-name changes, **44 → 41** rows and **48 → 45** on the autonomous turn — with the advertised set down three (**42 → 39**), `VALID_TOOLS` **133 → 134**, the `ToolSpec` census **up** one to **22** (the fourth pure-addition cluster: none of its four names had a schema), and **+576 static-prompt chars** (**42 → 39 lines**: four stub lines totalling 187 out against one 763-char cluster line in — which is the whole +573 rise of the bare prompt once the three line terminators the removed lines carried are counted, the first cluster whose prompt figure closes with no residue). It is also the first cluster whose manual edit was **negative**: 42,271 → 42,260 characters against the pinned 42,276, so the ratchet's headroom went from 5 to 16. **No handler body moved in any of the thirteen.** Two more have landed since that sentence was written, and the
census figures above are historical rather than current: `security_lab` (spec §9.20, 2026-12-06) took four names
out behind four aliases and **added** a site, **22 → 23**, and `info` (spec §9.21, 2026-12-07) took five out behind
five aliases and **removed** one, **23 → 22** — the first reduction since `input_control`, and the reason it is a
reduction rather than another added site is that two of its five members (`weather`,
`news`) did carry `ToolSpec`s while three (`air_quality`, `hardware_scan`, `recommend_models`) never did.
4. Keep every old name registered as an **alias** (§3.3) that resolves to `(domain, action)` and is marked deprecated in logs.
5. Update the `AVAILABLE:` prompt text (`agent.py:1186`: *"If a tool is not listed, call request_tool with its name."*) — it already supports the recovery path and needs no change. Confirm the wording still reads correctly with 15 names.
6. Update `docs/ARCHITECTURE.md`, the tool-systems wiki page, and `README.md:15` (the stale "top 5" claim) in the **same** change. For `system` this step is a no-op on the two prose surfaces: grepping `docs/ARCHITECTURE.md` and `README.md` for all twelve retired names returns **0 matches**. The skill manuals that did name them — `skills/core_tools/SKILL.md` (:250, :261, :553, :604), `skills/play_media/SKILL.md:55`, `skills/stremio/SKILL.md:17` — now spell the cluster (`system[open_app]`, `system(action="open_app", …)`, `system(action="volume")`), and `core_tools` carries the corrected forged-`confirm` contract. The `README.md:15` "top 5" claim from §1.2 was closed by the 2026-12-16 README rehaul rather than by §8 step 9. For `tasks` the two repo prose surfaces are a no-op again (0 matches for all ten names), but the published wiki is not: its `Task Ledger System`, `Verification System` and `Core Components` pages teach five retired spellings (spec §9.11, §14 item 20). For `memory` the two repo prose surfaces are a no-op a third time (0 matches for all six spellings, `remember_fact` included) and the manual carries the change instead: 14 mentions across five retired spellings became 6 rows naming five `memory[…]` actions, **41,798 → 41,794 chars**, so the no-growth ratchet passed on a shrink rather than being moved. The wiki surface is *smaller* than `tasks'`, and measuring it is what corrected item 20: ten sections return a hit, but only `hybrid-rag-architecture` and `tool-registration-api` teach a retired **tool** name — the other eight cite `memory.py`'s own `remember`/`forget` functions or `search_documents`/`index_documents`, which the collapse does not rename — while `set_name` and `list_brains` appear nowhere in the store. That page also asserts "`rag_index` is a registered tool", a name with **0** occurrences in `agent.py` before and after, so regeneration fixes an error no rename caused. For `telegram` the two repo prose surfaces are a no-op a fourth time (**0** matches for all seven spellings, in this tree and at `fbd95a3`), and the manual again carries the change: **12 mentions across the seven retired spellings became 0**, replaced by one `- telegram:` row and eight `telegram(action="…")` spellings, **41,794 → 41,791 chars** — the ratchet still unmoved. The wiki surface is the smallest yet and the measurement reframes §14 item 20 rather than settling it: **one** retired tool name is taught (`hybrid-rag-architecture:409`, `:549`, both about `search_group_chat`), the only other code-form hit is `telegram` used as an example *metadata category* rather than a tool, and the store's partition commit is **`8267599` — 55 commits behind `fbd95a3`**, so it is already stale by six collapses' worth of renames, not one. For `gmail` the two repo prose surfaces are a no-op a fifth time (**0** matches for all three spellings, in this tree *and* at `c8ceabc` — those names never reached the prose), and the manual row carries the whole change: three one-line stubs became one two-line `gmail(action="unread" | "read" | "search")` row, **41,791 → 41,798 chars**. That is the first cluster of this step to *grow* the manual, and it lands exactly on the `MANUAL_BASELINE_CHARS = 41,798` ceiling, so the no-growth ratchet passes with zero headroom (spec §14 item 24). Outside the repo prose, four fixture rows in `evals_suites/selection_v1.json:18-19` and `selection_v2.json:18-19` still spell `gmail_unread` / `gmail_search`, and they need no retarget: `evals.py:193-204` routes every fixture name through `tool_registry.call_action`, whose `_alias_target` step turns a retired name into the same `(gmail, action)` pair the cluster produces (spec §9.14). For `media` the two repo prose surfaces are a no-op a sixth time (**0** matches for all seven spellings, in this tree *and* at `bb40d84`), and the manuals carry the whole change — the second time in this step, as with `system`: **31 mentions across 30 lines in three manuals (`core_tools` 20 lines, `play_media` 9, `stremio` 1) became 0**, and the manual *shrank* rather than grew: **41,798 → 41,788 chars**, so the zero-headroom ratchet gmail left at item 24 regains 10 characters with no assertion moved (spec §9.15). For `documents` the two repo prose surfaces are a no-op a seventh time (**0** matches for all five spellings in this tree and at `c1bbfef`), and the manuals carry the change: **10 mentions across 10 lines in two manuals (`core_tools` 7, `windows-office` 3) became 0**, replaced by 6 cluster-spelling lines (3 bracket-form in `core_tools`, 3 `documents(action="…")` in `windows-office`) — two manuals rather than one, which `media` also did (three) and `screen` did before it (`bc38aef` touched this same file) — and the ratchet file shrank again: **41,788 → 41,748 chars** against the pinned `MANUAL_BASELINE_CHARS = 41_798`, so headroom is **50 characters** where gmail left zero and `media` left ten (spec §9.16).
7. Re-run §3.1 and §3.2. **Both done 2026-12-07:** §3.1 re-dumped byte-identically to the post-`skills` dump
   (spec §9.23 — 25 rows / 15,218 default and group, 29 / 16,432 autonomous), and §3.2 run three times with the
   user's approval (spec §9.24). What §4.3's accuracy gate can and cannot conclude from the second half is
   recorded at §4.3 and spec §14 item 84.

**Landed 2026-12-24 — two defects a live `documents` turn exposed, and the wording fix they forced.** A request to
append a weekly log to the user's `Log Intern.docx` came back with the model's own instruction text as paragraph 107
and no table, and an earlier action in the same run reached its handler as `"{'action': 'read', 'input': 'C:\\…'}"`
instead of a path. Both are now pinned by tests. The envelope case is recovered at argument level, not in the parser:
`_nested_argument` (agent.py:7483) unwraps a `{action, input}` blob only when its inner verb equals the action the
router already resolved, so §4.1's "do not read a tool name out of prose" rule is intact rather than widened (spec
§14 item 111). The prose case is a refusal, not a rewrite — `instruction_shaped()` (document_tools.py:68) plus the
death of `edit_docx`'s `text = instruction` fallback, and `safe_edit_docx` gaining the act the turn actually needed,
`add_table` with `{columns, rows}` and a `Table Grid` default (spec §14 item 112).

The part that changes how a tool is *documented*, and why §4.2 step 6's manual work kept returning: the act names were
unreachable in both carriers, not merely misspelled. A budget-compacted turn sees only the brief, and
`gen_tool_briefs.make_brief` takes the **first sentence** of the description under `BRIEF_MAX_CHARS = 160`, so an act
named in a later clause does not exist for that turn — lengthening the old 426-character single-sentence description
could never have surfaced `add_table`. The `documents` description is therefore restructured so all four editor acts
sit inside sentence one (448/500 chars, derived brief 159/160), `tool_briefs.py` was regenerated rather than edited,
and `prompt_catalog.DESCRIPTIONS["documents"]` — which the routed prompt uses instead of the registry — names them
too. `skills/core_tools/SKILL.md` went **42,875 → 42,872** chars against the pinned
`MANUAL_BASELINE_CHARS = 42_888`, the +12 of the `add_table` row paid for by a 15-character trim in the same row, so
headroom is 16 where it was 13 and no ratchet moved; the refusal contract went to the uncapped
`skills/windows-office/SKILL.md`. Legs: `tests/test_nested_envelope.py` (22) and
`tests/test_docx_instruction_guard.py` (20, including six that assert an act named *only* past the brief boundary is
a failure), with mutation evidence for each carrier. `documents[read]` still goes through Word COM, so no surface here
claims that read reports table cells.

### 4.3 Gates

- Payload dump shows top-level declarations ≤ 20 and total tool chars **down ≥ 50%** vs §3.1 baseline. Not reachable by collapsing names alone — measured 114 declarations / 35,048 chars at `4a7fa32`, `screen`'s collapse worth 1,156 of the ~17,191 needed (see §4.2 step 2). Re-dumped after the trim slice at **114 / 34,300** (`5018a93`, `docs/reports/tool-payload-2026-12-02.json`): declarations unmoved by a description pass, 16,443 chars still to cut. After `files` (step 4) the same dump reads **105 / 32,268** (default and group chat; 109 / 33,482 for the autonomous loop): ten names retired and one cluster added, **2,032 chars** back, 14,411 short of ≤17,857. After `system` (step 5) it reads **94 / 29,494** (default and group chat; 98 / 30,708 autonomous): twelve names retired and one cluster added, **2,774 chars** back — 3,351 from the retired dozen less the 577 the cluster costs, with zero shared-name size changes — leaving 11,637 short of ≤17,857 and 74 declarations over the ≤20 goal. Name collapse is exhausted as a lever — the three collapses returned 1,156 + 2,032 + 2,774 = **5,962 chars** of the ~17,191 needed, and the remaining mass is per-tool parameter blocks and schemas, not adjectives — so §14 item 12 (coarser advertised schema vs renegotiating ≤17,857) is what moves this gate (spec §9.9). **Ruled 2026-12-02, landed: neither (a) coarser schema nor (b) thinner validation is taken — the advertised payload keeps every constraint the dispatcher enforces, because the model needs the exact schemas to stop hallucinating inputs — and the gate itself moves instead. ≤17,857 is deferred to Phase 2 retrieval, not abandoned; the prompt-size ceiling went 4,100 → 6,100 est tokens (+2,000, four guards) and the full-profile companion 4,500 → 6,500.** **Anchor correction, 2026-12-08 (§14 item 65): every ≤17,857 above is the retired figure — it was "50% of 35,715", and 35,715 is recorded in none of the 21 dumps in `docs/reports/`. The live char half is ≤ 17,524, half of the 35,048 the cited baseline actually records, with ≤ 18,131 reported for the autonomous turn rather than gated by it.**
  Two clusters have landed since that ruling, and the same dump now reads **74 / 24,890** (default and group chat;
  **78 / 26,104** autonomous, stamped `de18ecc`): `web` at `bc35f49` took it to **84 / 27,243 / 88 / 28,457**
  (−2,262) and `tasks` took **−1,996** more with nine fewer declarations. Between the two, merging the headless
  delegation branch moved the tree itself by **−357** (it dropped the retired IDE-delegation name — 442 chars,
  still spelled out in the delegation specs — and grew
  `delegate_task`, +85), which is why §9.11 compares against a `de18ecc` dump rather than against §9.10's number.
  Name collapse has now returned 1,156 + 2,032 + 2,774 + 2,262 + 1,996 = **10,220 chars**, and **7,033 chars plus
  54 declarations** still separate this tree from the ≤17,857 / ≤20 gate — the first figure needs the schema pass
  §14 item 12 renegotiated for, the second needs the eight remaining clusters. A stale figure in this bullet is
  corrected here rather than quietly: step 5's working copy measured **94 / 29,494** (98 / 30,708 autonomous) and
  the committed report of that state, `docs/reports/tool-payload-2026-12-03.json`, carries **94 / 29,505**
  (98 / 30,719) — §9.10's provenance re-run in a detached `bc35f49` worktree shows the committed file is what that
  tree really measured, so the 11-char difference sits between the working copy and the commit, not in the dump.
  A third cluster has landed since: after `memory` the dump reads **70 / 24,168** (default and group chat;
  **74 / 25,382** autonomous, `docs/reports/tool-payload-2026-12-04-post-memory.json`), i.e. **−722 chars and four
  fewer advertised tools with the declaration count unchanged at 21** — five names out carrying 1,586 chars,
  `memory` in at 864, and zero shared names changing size (spec §9.12). Name collapse has now returned
  1,156 + 2,032 + 2,774 + 2,262 + 1,996 + 722 = **10,942 chars**, and **6,311 chars plus 50 declarations** still
  separate that tree from the ≤17,857 / ≤20 gate. The declarations figure is why the seven remaining clusters were
  worth less than the six already taken: a cluster only removes a declaration when one of its members had a
  `ToolSpec`, and `memory` — whose five names carried exactly one — removed none.
  A fourth cluster has landed since: after `telegram` the dump reads **64 / 22,650** (default and group chat;
  **68 / 23,864** autonomous, `docs/reports/tool-payload-2026-12-04-post-telegram.json`), i.e. **−1,518 chars and
  six fewer advertised tools with the `ToolSpec`-site count unchanged at 21** — seven names out carrying 2,139
  chars, `telegram` in at 621, and zero shared names changing size (spec §9.13). Name collapse has now returned
  1,156 + 2,032 + 2,774 + 2,262 + 1,996 + 722 + 1,518 = **12,460 chars**, and **4,793 chars plus 44 declarations**
  separate this tree from the same gate. A fifth cluster has landed since: after `gmail` the dump reads **62 /
  22,396** (default and group chat; **66 / 23,610** autonomous, `docs/reports/tool-payload-2026-12-05-post-gmail.json`),
  i.e. **−254 payload chars and two fewer advertised tools while the `ToolSpec`-site census rose from 21 to 22** —
  three names out carrying 805 chars (`gmail_search` 277, `gmail_unread` 265, `gmail_read` 263), `gmail` in at 551,
  and zero shared names changing size (spec §9.14). A sixth cluster has landed since: after `media` the dump reads
  **56 / 21,134** (default and group chat; **60 / 22,348** autonomous,
  `docs/reports/tool-payload-2026-12-06-post-media.json`), i.e. **−1,262 payload chars and six fewer advertised
  tools with the `ToolSpec`-site census unchanged at 22** — seven names out carrying 2,220 chars (309, 290, 327,
  322, 325, 316, 331), `media` in at 958, and once more zero shared names changing size; the cluster traded the one
  registered site it had (`musicapp_control`) for its own row, which is why the census did not move. Name collapse has now returned
  1,156 + 2,032 + 2,774 + 2,262 + 1,996 + 722 + 1,518 + 254 + 1,262 = **13,976 chars**, and **3,277 chars plus 36
  advertised rows** separate this tree from the same gate. `gmail` is the only cluster of this step that *added* a
  `ToolSpec` site: none of its three names ever had one, so the row had nothing to trade, and its 254 chars are
  the smallest return of any cluster named in this bullet. Two of the nine landed clusters (`memory`,
  `telegram`) removed no `ToolSpec` site at all, one (`gmail`) added a site, and `media` traded one for one, and the mass that is left is what
  this bullet already names: per-tool parameter blocks and
  schemas, not adjectives — which is why §14 item 12, and not the four clusters still to collapse, is what moves
  this gate.
  Six more clusters have landed since, and every forward-looking phrase in the passage above is historical rather
  than current — "the eight remaining clusters", "the seven remaining clusters", "the four clusters still to
  collapse": each was true of the tree its own link measured, and no cluster in this step's plan is un-collapsed
  now. `gmail` was the only cluster that *added* a `ToolSpec` site *as far as that writing went* — five
  of the six clusters after it added one — and the four clusters "still to collapse" are down to one. The chain,
  each link measured on its own dump: `documents` **−928** → `desktop` **−367** → `input_control` **−1,193**
  (44 / 18,646) → `images` **−363** (41 / 18,283) → `security_lab` **−397** (38 / 17,886) → `info` **−648**
  (**34 / 17,238** default and group chat; **38 / 18,452** autonomous,
  `docs/reports/tool-payload-2026-12-06-post-info.json`) — for `info`, five names out carrying 1,304 chars
  (288, 265, 256, 249, 246), `info` in at 656, and zero shared names changing size (spec §9.21).
  **17,238 was under §4.1's char half for the first time in the step**: 619 chars of headroom against ≤ 17,857,
  where the tightest earlier dump sat 29 chars over. The autonomous scenario was still 595 chars above the same
  number, which is what makes §14 item 65 a question about *which scenario the gate is written against* rather
  than about arithmetic. `skills` then landed, the largest single-cluster cut of the step: **−2,020**, i.e. ten
  names out carrying 2,904 chars against `skills` in at 884 with zero shared rows changing size, taking the dump to
  **25 / 15,218** default and group chat and **29 / 16,432** autonomous
  (`docs/reports/tool-payload-2026-12-07-post-skills.json`, spec §9.22). Both scenarios are now under the char half
  on both anchors — 2,639 under ≤ 17,857 and 2,306 under the re-derived ≤ 17,524 for the default turn, 1,425 and
  1,092 under for the autonomous turn — so item 65's overshoot is closed while its provenance half (that 17,857 is
  half of 35,715, which no dump records) is not. What separates this tree from the gate now is **no chars and 18
  declarations** (this bullet's "declarations" have always been the dump's advertised row count; the `ToolSpec`-site
  census on the same tree is **23**): `skills`, the last cluster step 8 names, is **landed**, and the floor it left
  is **25 rows, not the 24 this bullet predicted** — the prediction assumed all eleven of §4's census names
  collapse, and `load_skill` stayed standalone (spec §14 item 72, ruled 2026-12-07: the carve-out is accepted and
  §8's step-8 line now names it). ≤ 20 is now unreachable by renaming on *measured*
  grounds rather than forecast: the 25 rows are 17 action-enum rows + 5 standalone specs + 3 specless rows
  (`load_skill`, `show_last_result`, `run_command` — 842 chars; the 17 include `sprite_control`, unmerged but
  action-shaped — spec §16), so the only routes down are a domain merge §8
  never proposes or §14 item 12's schema pass. Every cluster from `documents` onward ties to its dumps
  exactly; the cuts listed across this bullet sum to 19,892 against the default dump's actual fall of 35,048 →
  15,218 = 19,830, and that same 62-char excess is shared rows that *grew*, all of it before `media`.
- **Ruled 2026-12-08 (ruling 3): the declaration half of the gate above is renegotiated to ≤ 25 advertised rows and is recorded as *renegotiated, not met*; ≤ 20 moves to Phase 2 as a per-turn exposed-rows gate.** The fresh §3.1 dump on `a715e97` (`docs/reports/tool-payload-2026-12-08-post-volume-undo.json`, committed `7296116`) reads **25 / 15,304** default and group chat and **29 / 16,518** autonomous, so the char half is met — 2,553 and 1,339 under ≤ 17,857, and 2,220 and 1,613 under the anchors re-derived in §14 item 65 — while the count half cannot reach 20. The 25 rows decompose, by an `ast` census that agrees with the prose above, into 17 action-enum rows + 5 standalone specs + 3 specless rows (`load_skill`, `show_last_result`, `run_command`), and `agent.py` carries **23** `ToolSpec` sites of which 17 have an action enum; reaching 20 therefore needs three of those nine non-cluster rows merged, which is a domain merge §8 never proposes. The two reachable merges were **refused on purpose**: `kali_task` and `kali_scope` keep their own declarations behind the scope/approval wrapper ("leave Kali alone", ruled 2026-12-06, spec §9.20), and the undo-bearing rows stay separable because a reversible action must be individually addressable for the undo and receipt legs to name what they restore. So the phase does not break Kali safety or the Undo features to hit a round number; it renegotiates the number, the same way the prompt-size guards went 4,100 → 6,100 under item 12 — a renegotiated target, not an assertion loosened to make a figure pass. Why the ceiling belongs to Phase 2 rather than staying in Phase 1 as an exception: §3.1's 25 is the **catalog ceiling, not what a turn sends**. Measured on `7296116` with no provider call (`scratch/step10_routed_exposure.py`, published as `docs/reports/routed-exposure-2026-12-08.json`), the keyword router exposes **23 rows on 59 of the 61 eval cases and 25 on the other two — 0 cases at or below 20** — i.e. routing prunes the `chat`/`done` pair and essentially nothing else, so ≤ 20 is only reachable through retrieval-limited exposure at a chosen K, which is Phase 2's mechanism (§5.3). The same measurement found exactly one case whose expected cluster is hidden — `sc_hidden_copilot`, expecting `request_tool` — which is the §5.3 adversarial path working as specified, not a recall miss.
- Selection accuracy (§3.2) **≥ baseline**. If a cluster *hurts* accuracy (likely candidate: `screen`'s five near-synonyms), split it back out and record why — that is a valid result, not a failure. **Ruled on 2026-12-07 as undetermined, not met and not missed:** the eval was run with approval (spec §9.24 — 3 repeats, 183 calls, 0 errors, mean selection_accuracy 0.4557) and the 0.683 anchor it was to be read against was produced by a *different scorer* over a *different fixture*: the baseline record predates the 2026-12-01 `evals.py` rewrite, stores no per-case action, and its 0.683 is the pass-over-all-cases figure this harness now calls `pass_rate`. Settling the gate needs a same-scorer baseline or the envelope fix plus one self-comparable run — spec §14 item 84's decision, and it costs provider calls either way. **Update, same day:** the label split is on `main` (`5d29807`) and the envelope fix landed on `line-a-nested-envelope` (`d309279`, spec §9.25), so the second route is now one paid run on the merged tree rather than a code change plus a paid run. The gate stays undetermined until then. **Settled 2026-12-08 (user ruling 4): PASSES at mean selection_accuracy 0.5708.** The user's ruling *was* the measurement spec — same scorer, commit `7296116`, `--repeats=3`, ±0.04 read as noise, floor 0.42. Three valid repeats are stored (`1d2fd578` 0.5200, `efd47f50` 0.5962, `778973f0` 0.5962) and were aggregated by the shipped `evals.summarize_selection_runs`, not by hand arithmetic, into `2026-12-08T21-30-36_d3fc7826_aggregate.json`: mean pass_rate 0.5246, worst-repeat selection_accuracy 0.5200, wrong_tool 0.1131, action_invisible 0.2798, refusal 0.0655, format_miss 0.0119, flip_rate 0.3934 over 24 unstable cases. Both the mean and the single worst repeat clear 0.42, so the verdict does not depend on how the repeats are combined. What colours the number, disclosed with it: the first paid attempt's repeats 2–3 (`0f52b1f5`, `ad3bb716`) are **void** — a provider outage error-answered 128 of 183 calls and the harness averaged the dead repeats into its own aggregate, so that run's headline figure must not be quoted. `1d2fd578` survived but carries 6 errored cases (`doc_read_word`, `none_identity`, `none_thanks`, `none_math`, `none_ambiguous_delete`, `none_ambiguous_open`), which is why it reads low and why its `premature_action_rate` of 0.0 is an artifact of those errors rather than a result — the two clean repeats independently agree on 0.2. And the fixture caps what any run here can score: ~~an oracle answering each case's own `expected_tool` gets **0.9286**, not 1.0~~ **— VOID, corrected 2026-12-09.** Spec §14 item 86 is retracted. A two-arm probe (`docs/reports/item86-oracle-probe-2026-12-09.json`, zero provider calls) reproduced 52/56 = 0.9286 with an oracle answering tool + action only *and the same four case ids*, then scored **56/56 = 1.0000** once the oracle also answered the argument the fixture demands: the cap was that rehearsal script's own gap — it never supplied the `input` string — not a fixture or scorer defect. All four cases are the only four in the suite carrying `expected_input_contains`, and `_case_passed` checks it (`evals.py:510`). So 0.5708 is **~57% of achievable**, every gate here is stated against **1.0**, and no re-anchoring paid run is owed because no fixture changes. What *does* colour the number, and was not stated before: `selection_accuracy` divides only by cases that chose a tool — `scored_cases` 50/52/52 of 56 — so it rises when a model stops formatting as readily as when it selects better (spec §14 item 99). Quote `pass_rate` for comparisons, and `scored_cases` alongside any accuracy. §9.24 is not revised by this: 0.4557-against-0.683 was a metric collision between two scorers and stays a non-result. 0.5708 on `7296116` is the first same-scorer figure on the merged tree and becomes the anchor Phase 2 is read against.
- `python -m pytest tests/ -q` fully green with **no test deleted or weakened**; retarget assertions that name old tools and disclose each retarget. **The one authorized exception, disclosed:** the four prompt-size guards keyed on 4,100 (three on the plan prompt, one on the routed prompt) and the 4,500 full-profile companion were raised to 6,100/6,500 by the user's ruling on 2026-12-02 (spec §14 item 12) to buy room for the remaining collapses. That is a renegotiated target, not an assertion loosened to make a number pass — the tree measured 3,930.5 est, inside the old 4,100, before the raise — and it is reversible: Phase 2 retrieval is where the tight budget comes back. No leg was deleted, and the plan-prompt and routed-prompt guards were each probed with an inflated prompt to prove they still fail.
- A real GUI smoke: three requests from the eval set executed end-to-end in `agent_gui_qt.py`. **Compile success is not evidence.**

### 4.4 Risks

- **Enum-in-a-tool coarsens validation.** A single `input` schema can't require different fields per action without `oneOf`/conditional schemas, which some providers handle badly. Mitigation: v1 validates per-action inside the dispatcher (where `InputValidationError` already lives, `tool_registry.py:31`), and only `screen`/`files` get `oneOf`.
- **89 un-migrated tools have no schema to collapse into.** For those the domain tool carries an `action` enum plus the legacy `input` string. Ugly but honest, and strictly better than 89 free-text siblings. Phase 5.3 (typed params) is where they get fixed.
- **Prompt-cache invalidation.** `build_specs` sorts deliberately so the array is a stable prefix (`native_tools.py:76-79`). Keep the sorted-order property through the collapse or you pay a cache miss on every turn.
- Big-bang risk: this is a 7,920-line file. **One cluster per commit, gates green between each.**

---

## 5. Phase 2 — Retrieval-based tool exposure (the part that makes it survive 1,000 tools)

Namespace collapse fixes today. Retrieval fixes the future. This is the piece Mark-L does **not** have — it budgets statically instead.

### 5.1 Design

Per turn, expose: **core floor ∪ retrieved top-K ∪ last-used-and-granted**, with `request_tool` as the escape hatch that makes a miss cheap.

- **Core floor** (always exposed, small) — **re-derived 2026-12-08 under Ruling A: it is 7 rows, not 10 names.** The list below is what survives Phase 1: `chat`, `done`, `memory`, `files`, `web`, `execute_python`, `capability_health`. Chosen by "what breaks without it", not by taste — see §12 for how Mark-L's own core list was written from a real registry dump rather than memory, and the typo that nearly demoted a tool. **Ruling A also corrects its own source: derive the floor from the advertised catalog (`agent._available_tool_names()`), never from `VALID_TOOLS`.** This bullet formerly listed ten names and told the reader to use a `VALID_TOOLS` dump; both were stale in the same direction. Measured on `7296116`, six of those ten are not advertised rows at all — `remember`, `find_files`, `read_file`, `web_fetch` are retired aliases resolving to the `memory`/`files`/`files`/`web` rows, and `request_tool` and `finish` were never catalog rows (`request_tool` is prompt protocol, `finish` is injected per-mode). Building the floor from `VALID_TOOLS` would be worse still: that list is **137 names against 27 advertised rows**, so 110 of its entries cannot be exposed. Two consequences Phase 2 must design around: a floor row drags its **entire `action` enum** with it, so 7 rows can expose far more intents than 10 old names did — the floor's coverage is now per-action, not per-row; and `request_tool`/`finish` stay always-present in the prompt text but **do not count against the ≤ 20-row exposure ceiling**, which is what makes the arithmetic work (below).
- **Retrieval**: embed each tool's `description` (you already ship Sentence-Transformers + ChromaDB for `rag_tool.py`) and rank by cosine similarity against the user turn + last N turns. Store the index next to the RAG store; rebuild on registry change, keyed by a content hash so an unchanged registry costs nothing.
- **K**: start at 12 on top of the 7-row floor → **19 rows, inside the ≤ 20 gate with one row spare** for last-used-and-granted. Make it a config value and sweep it in §3.2's harness, but **sweep K ∈ {8, 12} only** (→ 15 and 19 rows): the old points 20 and all cannot satisfy a ≤ 20 ceiling and are not measurements worth paying for. `mode = "all"` is not a sweep point either — it is the A/B *control* §5.2 step 2 keeps reachable so a bad retrieval day is a config flip, not a revert. The sweep result, not a guess, still sets the default. **Measured cost of the prediction, and one decision this line owes §5.3: the row arithmetic was optimistic (medians 13 and 15, not 15 and 19 — floor, boost and retrieval overlap), and once `request_tool` rides on the array as every native turn sends it, K=12 puts 7 of 61 turns over the ≤ 10,514-char gate while K=8 puts none. So the paid sweep either runs K=8 alone, or the char ceiling is renegotiated first; spending on K=12 to then reject it on payload is the expensive way to discover what is already measured.** **Settled
2026-12-09: the sweep set it, not a guess — `TOOL_ROUTING_MODE` ships `retrieval` and `RETRIEVAL_K` ships 8 (§5.2 step
6, spec §14 item 102).**
- **Grant path**: if the model calls `request_tool`, `_grant_requested_tool` adds it to the turn allowlist **and it must appear in the next step's `tools` array** (already the contract: *"A successful request_tool only enables a tool; use it next"*, `autonomous_loop.py:297`). Confirm this holds on the native-function-calling path, not just the JSON fallback.

### 5.2 Build steps

1. `tool_embeddings.py`: build/cache vectors for the **25 advertised rows** — not 121, and not the ~15 this
   step was written expecting (Phase 1 renegotiated to 25, §4.3). Embedding retired alias names too is
   harmless for the index but useless for exposure, since the tools array can only carry advertised rows;
   key the cache on a content hash of the *advertised* catalog so a rename cannot silently reuse stale
   vectors.
2. `expose_tools(user_text, history) -> set[str]` in `prompt_router.py`, replacing the "expose everything" branch — **keep the old behaviour reachable behind `tool_routing.mode = "all"`** so §3.2 can A/B and so a bad retrieval day is a config flip, not a revert.
3. Wire into `agent.py:1215` (`build_dynamic_prompt`) and `agent.py:1683` (`build_specs`) with one shared decision, so the prompt text and the native `tools` array can never disagree. **A disagreement here is the exact bug class that caused the original revert.** — **done 2026-12-09 (`4c1f67d`), and the same disagreement turned up again one layer down: the prompt/allowlist decision was shared but the array was still assembled in three places (`_native_action`, `_autonomous_native_reply`, `tools_payload._specs_for`), and they disagreed about the `request_tool` hatch — two added it, the measurement did not, and the live native guard rejected it outright (§5.3). `agent._native_tool_array` is now the only builder, and each call site takes its guard's accepted names from the array it just made instead of keeping a parallel set, so "advertised" and "accepted" are one object rather than two that must be remembered.**
4. Log every turn: exposed set, requested-and-granted set, whether a grant was needed. This log is the tuning data.
   — **done 2026-12-09 on the existing sink, not a new one**: `evals.record_trace` gained `exposed_tools`, `granted_tools`
   and a derived `grant_needed`, so the route decision lands in the same per-turn JSON as the score fields. Two recording
   rules Phase 2 depends on: only a grant that reached *past* this turn's exposure counts (the autonomous loop re-grants
   its own exposed set every step, and counting that would report routing as failing on every task), and an unrouted turn
   records `null` rather than `false` so group-mode turns cannot dilute the <5% ratio in §5.3. The trace is written after
   `_clear_turn_route()`, so the route is read inside the `finally` before the clear — pinned by a test, because a capture
   that read it afterwards would record an empty route on every turn and still pass in isolation.
5. Remove the `raise ValueError` on over-budget (`prompt_router.py:330`) **only after** retrieval is on; it becomes unreachable rather than dangerous. **LANDED 2026-12-09 (spec §14 item 100).** Two corrections to this line as written: the raise had drifted to `prompt_router.py:420-423`, and it was never reachable in the first place — the live budget is 7,600 est tokens against a ~3,703-token largest routed prompt in *both* modes, while `_route_prompt` appends its one forced row *after* routing, outside the check. Removing it turns "catalog grew" from a destroyed user turn into a bigger prompt; `token_count` still rides on the record. Verified by 37 `test_prompt_router` tests plus a 32-module / 1,691-test targeted sweep, all green.

6. Flip the shipped default: `TOOL_ROUTING_MODE` → `retrieval`, `RETRIEVAL_K` → `8`. **LANDED on `main`
   2026-12-09 — with `60f883e`'s `TOOL_PROTOCOL` reword reverted, so what merges is retrieval at K=8 on the
   pre-reword prompt. The flip was committed on `line-e-tool-retrieval` as `929c5c3`; the confirming paid arm it
   promised — retrieval and the reword together on the shipped defaults — was spent after the commit, per the user's
   decision 1, and it failed the pre-registered formatting gate at 34/168 (spec §14 item 106). The user then chose the
   arm the suite scored best over the combination they had funded: the pre-reword K=8 arm is 23/168, which is the exact
   figure Gate B set as its bar, and the merge carries that number rather than the 34 (spec §14 items 107–108).**
   Verified on the reverted tree by a full offline sweep — 139 modules, 4,295 tests, every module `OK`, no timeouts
   once the driver's per-module cap went from 300s to 1500s (`scratch/revert-sweep-20261209-143746.txt`, spec §14
   items 104 and 108). Gated on the same-commit A/B at `30465d7` (K=8 beat
   `all` on selection 0.7041 vs 0.4717 and formatting 23/168 vs 35/168, `errors` 0, `expected_exposed` 165/168 in both
   arms) and on the `TOOL_PROTOCOL` reword at `60f883e`, both landed the same day — the reword since reverted, because
   its 35 → 1 win was measured only against the unpruned catalog — with `agent._tool_routing_mode`
   left fail-open so an empty or unknown value still means the whole catalog. The full-tree
   sweep that followed the flip found a second hole in that same promise, now closed: a ranker that faults *at query
   time* rather than at build time escaped `expose_tools` and made `_set_turn_route` fail an autonomous route closed,
   so a `/task` was refused outright instead of degrading to the full catalog (spec §14 item 103). The flip is
   confirmed to reach a live turn rather than sit shadowed: `%APPDATA%\Kestrel\config.json` carries no
   `TOOL_ROUTING_*` key, so `config.DEFAULTS` is what `_tool_routing_mode()` reads — which is also why the failed gate
   mattered: a live turn would start pruning a catalog and losing formatting cues with it, and after the merge that
   turn runs on `main`. **What the combined arm does settle: the reword's 35 → 1 formatting win is `all`-arm-only and
   does not transfer to a pruned catalog, so the formatting hunt item 102 closed as unnecessary is open again, now as
   an exposure question rather than a cue-text one — and the tree that merges carries the 23/168 number with that hunt
   still open (spec §14 items 107–108).**

### 5.3 Gates

- **Per-turn exposure ≤ 20 rows** with a core floor of ≤ 10 always-exposed rows, and **advertised tools-array payload ≤ 10,514 chars** — 70% below the §3.1 baseline of 35,048. (Renegotiated 2026-12-08: this line formerly read "≤ 25 exposed tools per turn", which measured the *catalog* rather than the turn and duplicated Phase 1's char gate. Phase 1's ≤ 20 declaration ceiling now lives here, where the mechanism to reach it exists — §4.3.) **Ruling B, same day: the payload clause is now explicitly array-to-array.** It previously just said "payload ≥ 70% below §3.1 baseline" beside a row-count gate, and the two quantities were being compared across different things — a routed turn measures ~13,005 chars of *prompt* (rules + catalog), which is 63% below 35,048 and therefore looked like a failing 70% gate when it is not the same measurement as the baseline at all. The gate is now the advertised `tools` array in chars, the same quantity `tools_payload` records for 35,048 and for Phase 1's 15,304, so the requirement is ~4,790 chars of array to remove and is the char face of the same ≤ 20-row ceiling rather than a second target. The routed prompt's rule text gets **no gate until it has a baseline of its own** — it is a separate budget and must be measured before it can be bounded. Measured starting point on `7296116`, no provider call: the keyword router exposes 23 rows on 59 of the 61 eval cases and 25 on the other two, 0 cases at or below 20 — routing alone prunes `chat`/`done` and nothing else, so the reduction must come from retrieval depth K, not from more renaming. **Measured 2026-12-09 with the step-3 wiring in place, no provider call, on the same 61 prompts (`docs/reports/phase2-payload-gate-2026-12-09.json`): retrieval clears the array gate.** K=8 fits all 61 turns under 10,514 chars (median 7,613, max 9,421) and K=12 fits 56 of 61 (median 9,360, max 11,476), against `all` mode's 14,064 median / 15,304 max — and `all` mode's max reproduces Phase 1's published 15,304 exactly, which confirms the probe measures the same array-to-array quantity Ruling B defined. The row arithmetic in §5.1 was optimistic: it predicted 15 and 19 rows for K=8/12, and the measurement gives medians of 13 and 15 (maxima 16 and 18) because floor, boost and retrieval overlap and deduplicate. Both values clear the ≤ 20-row ceiling. Two cases do not show their expected cluster once retrieval runs: `ro_system_status` ("How is my CPU and RAM doing?") loses `system` at both K values while surfacing `info`; **that first reading — "the expectation looks stale" — was wrong, and the cause is a keyword-table gap rather than either the scorer or the embedder.** `system_status` is retired and maps to `system[status]`, whose handler is literally the CPU% and RAM% line the request asks for, so the expectation is correct. `prompt_catalog.EXTRA_KEYWORDS["system"]` carries "battery", "power" and "status" but not "cpu" or "ram", while the `skills` row does carry both (it owns `watch_system_condition` → `skills[watch_condition]`, so "watch my CPU until 90%" is genuinely its turn). The boost therefore scores the right row zero and the watcher row two, and the ranker is left to recover a row the exact-word rule should have forced in. Fix: add "cpu" and "ram" to the `system` row's keywords — both rows then boost, which costs nothing at K=8 because exposure stays inside the ceiling. **Done and measured the same day: `ro_system_status` now carries its expected cluster at both K (K=8: 13 rows / 7,621 chars, K=12: 15 rows / 9,071), and it is the only change to the miss list — `sc_hidden_copilot` remains, and it is the hatch case §5.1 rules out of the row count rather than a recall failure. The maxima are untouched (9,778 / 11,833) because other turns set them, so the gate verdict stands as measured above. Pinned by `tests/test_tool_exposure.py::RealCatalogTests::test_a_cpu_request_boosts_the_row_that_reports_cpu`, which failed first on `keyword_hits` returning no entry for `system`.** `sc_hidden_copilot` expects `request_tool`, which §5.1 already ruled is prompt protocol and never a catalog row, and it misses under `all` too. Per-turn ranker cost is 20.3 ms median and 31.8 ms max over 25 rows, inside §5.4's ~50 ms budget, so no per-session precompute or text-hash cache is needed. ~~Accuracy ≥ 0.5308 and the adversarial `request_tool` recovery test remain open: they need paid model calls, and until they pass `TOOL_ROUTING_MODE` stays `all`.~~ **Both clauses landed 2026-12-09; see the accuracy bullet two lines below. The sweep ran at K=8, the only depth that fits this gate, so §5.2 step 5's precondition ("only after retrieval is on") is now met and the `prompt_router.py:330` over-budget `ValueError` is unblocked.** **Re-measured the same day after the hatch landed in `f952c25`, with the pre-hatch figures preserved as `docs/reports/phase2-payload-gate-2026-12-09-pre-request-tool.json`: the numbers above were one row short of what a turn sends.** `_native_action`, `_autonomous_native_reply` and `tools_payload._specs_for` each assembled their own array, and the measurement was the one that never added `request_tool` — so the gate was scored against an array no turn puts on the wire, while the live native path advertised the hatch in prose and its guard rejected it. One builder now backs all three (`agent._native_tool_array`), each call site reads its guard's names back out of the array it just made so advertised and accepted cannot drift, and `tools_payload._measure` separates the two faces so the ≤ 20-row ceiling reads `catalog_rows` while this gate reads `total_chars` (`tests/test_native_turn_wiring.py::SharedToolArrayTests` pins all of it; the full-catalog baseline is `docs/reports/tool-payload-2026-12-09-post-request-tool.json` at 25 rows / 15,661). The hatch row is 357 chars. K=8 pays it and still fits every turn (median 7,970, max 9,778, 61/61 under 10,514); K=12 now fails **7 of 61** rather than 5 (median 9,717, max 11,833); `all` mode is 14,421 median / 15,661, and its `catalog_chars` max still reproduces Phase 1's 15,304 exactly, which is the self-check that the extra row is the only difference. Consequence for the paid run in §5.3's next line: **K=12 cannot satisfy this gate as written**, so the accuracy sweep either runs at K=8 or the ceiling is renegotiated before money is spent — this is a measurement, not a reason to shrink the assertion. The `sc_hidden_copilot` case, whose expected tool is `request_tool`, also stops being answerable only on the text fallback now that the native array carries the hatch. **Re-measured 2026-12-12 after Phase 6b registered the `calendar` cluster (`scratch/array_gate.py after_calendar`, same 61 prompts, no provider call): max 10,427 chars against the 10,514 ceiling, median 8,293, 16 rows at the worst turn, 0 cases over either gate. The headroom is now 87 characters, so the next `ToolSpec` that rides the array has to be measured before it lands, not after — a cluster row of gmail's size would breach this gate on its own.** **Phase 5b spent most of what was left without adding a row: the MCP hatch clause is 34 characters and rides every turn that has a server configured, and re-measuring the same 61 prompts with `mcp_servers` populated (`scratch/array_gate_mcp.py`) gives median 8,365 and max 10,499 — still 0 of 61 over either gate, with 15 characters to spare. Treat that as the array being full: §8.3 records why the phase registered nothing statically.**
- The routed prompt's rule text now has the baseline it was waiting for, measured in the same pass as the array (`docs/reports/phase2-payload-gate-2026-12-09.json`, `routed_prompt_chars`, rules + catalog only): **`all` median 13,005 / max 14,813, K=12 median 8,670 / max 10,709, K=8 median 7,231 / max 9,409.** The `all` median reproduces the 13,005 figure Ruling B quoted when it refused to gate this quantity, which is the check that the probe measures what the ruling described. Retrieval is therefore a 33% (K=12) to 44% (K=8) cut on the prompt face as well as the array face — a second, independent reason to switch it on, and now one with a number a future gate can be written against. **Still no gate on it here:** Ruling B holds that a budget needs a baseline *and* a decision about what the baseline is worth, and the accuracy sweep is the thing that decides.
- **The paid command was rehearsed with the model call stubbed on 2026-12-09, at zero spend** (`scratch/phase2_eval_rehearsal.py`, untracked; the numbers below are its output). At K=8 and K=12 through the real `evals.run_builtin_suite` seam against the shipped 61-case suite: 61 stubbed calls each, routing recorded as `{"mode": "retrieval", "k": 8|12}`, exposure present on 61/61 cases, rows 9–16 (median 13) at K=8 and 12–18 (median 15) at K=12 with 0 cases above the 20-row ceiling, `hatch_needed_rate` 0.0179 on both, and the only hidden cluster `sc_hidden_copilot` — the same figure and the same single case the independent payload probe reports, which is the cross-check that the eval seam routes the way the probe says it does. It wrote no trace and nothing into the live run store (newest live run file is still the 2026-12-08 paid run). **What the rehearsal does not establish: any accuracy number.** Its reply is canned, so selection scores near zero by construction; it proves only that a paid arm cannot fail on shape after the money is spent.
 **pinned by ruling 4 to the measured 0.5708 mean selection_accuracy on `7296116`, with ±0.04 read as noise, so Phase 2 needs ≥ 0.5308 to call itself non-regressive**; `request_tool` recovery fires in **< 5%** of eval turns. Above 5% means recall is too low — raise K before you touch the embedder. **The second clause had no data source until 2026-12-09: `evals._preview_first_action` builds its prompt through `_build_plan_prompt`, which routes an unrouted turn for itself and discarded the rows it chose, and `run_suite` recorded nothing about exposure — so a paid run could report accuracy and still be unable to answer this gate. `_build_plan_prompt` now leaves its decision on `_ROUTED.exposed`, every case carries `exposed_tools` and `expected_exposed`, `_score_results` reports `hatch_needed_rate`, and each run names its own `{"mode", "k"}` (the 0.5708 anchor was an `all`-mode run, so an unlabelled retrieval run is not comparable with it). Pinned by `tests/test_eval_suite.py::ExposureRecordingTests` (8 tests, red first on `KeyError: 'hatch_needed_rate'`) and `RoutedPathTests::test_an_unrouted_planner_prompt_records_what_it_exposed`. One limit stays true of the harness and is not fixed here: a selection-only preview makes one call, so a real grant can never fire in an eval run — `hatch_needed_rate` measures the precondition (how often a live turn *would have had* to reach for the hatch), which is the structural floor on this gate, not the model's asking rate. That floor is already measured, with no provider call (`docs/reports/phase2-payload-gate-2026-12-09.json`): **1.79% (1 of 56) at both K=8 and K=12**, and the one case is `sc_hidden_copilot`, whose expected tool is the hatch itself. The gate is therefore reachable at either depth; what the paid run still has to establish is the accuracy number and whether the model asks more often than retrieval forces it to.**
- **PAID K=8 SWEEP LANDED 2026-12-09 — the accuracy gate PASSES, and the headline number is the least interesting thing it measured.** Command, on a 100%-clean tree left unmutated while it ran at `7ceabb0`: `TOOL_ROUTING_MODE=retrieval TOOL_ROUTING_K=8 python -m evals --repeats=3` — the env seam, so nothing was written to `.env` and the shipped default stays `all`. Stored as `2026-12-09T10-37-42_15082f03_aggregate.json` over repeats `6c639433` / `9302e01b` / `68ae6e30`, each carrying **errors 0** and `"routing": {"mode": "retrieval", "k": 8}`, so the run is provably a retrieval arm rather than a mislabelled `all`. Per spec §14 item 87 the repeats were read individually before the aggregate: **mean selection_accuracy 0.7323, worst repeat 0.6136** — both above the 0.5308 floor, so the verdict does not depend on how repeats are combined, exactly the convention ruling 4 set. `hatch_needed_rate` came in at **0.0179**, i.e. 1 of 56, which is *the same single case* (`sc_hidden_copilot`) the offline structural floor predicted — the paid arm confirming an offline prediction is the strongest form of evidence this suite has produced. **What must not be claimed: a 16-point improvement.** `selection_accuracy` divides only by cases that chose a tool, and `scored_cases` here was 44/36/45 against the anchor's 50/52/52, because `format_miss_rate` rose 0.0119 → 0.1786. Expanded onto the same 168 tool-case slots (3 repeats × 56) from the stored rates: hits **88 → 91**, so **0.5238 → 0.5417, +0.018 — inside ruling 4's ±0.04 noise band**; `pass_rate` agrees, 0.5246 → 0.5628, **+0.038, also inside noise**. Roughly 89% of the apparent gain is the denominator shrinking, and the `action_invisible` drop (47 → 11) belongs to the planner work, not to routing. The defensible statement is **"retrieval at K=8 does not measurably degrade selection"**, which is what the gate actually asks. **The regression the data does show, and which every headline metric of this suite hides: unparseable replies went from 2 of 168 to 30 of 168, a 15× rise.** A pruning catalog plausibly causes it by removing the row whose description was the model's formatting cue. **That
guess is disconfirmed — spec §14 item 101: the `load_skill` splice it points at fires on 66% of K=8 turns and covers
14 of the 20 unformatted case ids, which against a 66% base rate is no enrichment, and the anchor arm ran at
`7296116` while the K=8 arm ran at `7ceabb0` — 11 commits and a different router apart. The rise is real, unattributed,
and the splice itself was fixed anyway.** Open risk, tracked as spec §14 items 99 and 101, and the standing reading rule going forward is *quote `pass_rate`, quote `scored_cases` with any accuracy*. Also settled by the same probe: no re-anchoring spend is owed for the 0.5708 baseline, because spec §14 item 86's "fixture caps at 0.9286" was retracted — the cap was the old rehearsal oracle's own missing argument, and a complete oracle scores 56/56, so gates here are stated against 1.0 and the fixture is unchanged. **What this unblocks but does not do:** §5.2 step 5's `ValueError` removal, and flipping `TOOL_ROUTING_MODE`'s shipped default from `all` to `retrieval`. Both are behaviour changes to the live turn path with a format-compliance question still open, so neither rides a docs commit; they are the next two decisions, in that order. **Update 2026-12-09: step 5's `ValueError` is removed and verified
(spec §14 item 100); the default flip is still withheld, and per the user's ruling an 18% JSON breakage is not
shippable. The format-compliance question is now the only thing standing between this branch and
`TOOL_ROUTING_MODE = "retrieval"` as the shipped default.** **Superseded four hours later by step 6 as merged: the
flip landed on the 23/168 arm instead of waiting, so the 18% ruling governs the figure it was written against, not the
number that shipped — 13.7% is accepted, not fixed (spec §14 item 108).** **Investigated the same day (spec §14 item 101): the
pruning-cue explanation does not survive its own numbers, the retrieval-only splice it described is fixed anyway, and
the 2 → 30 rise is **unattributed** because the two arms ran on commits 11 apart. Settling it takes one clean
same-commit A/B (`all` vs K=8, 3 repeats each ≈ 2 × 183 paid calls), which needs the user's approval; the default
stays `all` until then.** **SETTLED 2026-12-09 — the same-commit A/B ran, the formatting driver turned out to be
`TOOL_PROTOCOL`'s own call-shaped cue rather than the pruning depth, and the default is now flipped (spec §14 item
102).** Both arms ran on one commit, `30465d7`, `--repeats=3`, **errors 0**, and each arm's `routing` block was read
back before any score was quoted. **Routing:** K=8 pools `pass_rate` **0.5792**, `selection_accuracy` **0.7041**,
`format_miss_rate` **23/168** against `all`'s **0.3825**, **0.4717**, **35/168**, and `expected_exposed` is
**165/168 in both arms** — the clause that stops the accuracy gain being an artifact of pruning hard cases away. K=8
is not free: `wrong_tool` 23 → 29, `refusal` 10 → 12, and **token cost, now measured offline, turns out not to be the
argument for this phase** — 6,883 → 3,753 estimated tokens per turn (−45.5%, `agent._estimate_prompt_tokens` on the
routed prompt plus the advertised array, no model call; spec §14 item 105). At `deepseek-flash`'s published peak
cache-miss rate that is about **$0.94 per 1,000 turns**, and from a turn's second step onward much less, because
DeepSeek bills cached prefix input 50–100× cheaper and `MAX_STEPS_PER_TURN` is 30. The run records still carry no token
field, so 23.1 → 12.6 rows/turn remains a payload proxy rather than a bill, and the dollar figures are bounded by two
published rates rather than measured. **The case for this phase was always selection and formatting, not cost — and
the formatting half is what later broke the flip (spec §14 item 107).** **Formatting:** rewording the two
`TOOL_PROTOCOL` sentences into the JSON shape the surrounding instruction already demands, with nothing else changed
and the same `all` arm, moved unformatted replies **35/168 → 1/168** at `60f883e` (`pass_rate` 0.3825 → 0.5082,
`selection_accuracy` 0.4717 → 0.5126, and `scored_cases` *rose* 39/44/40 → 52/52/54, so the denominator hazard runs
the honest way for once). **That 34-slot win is an `all`-arm result: the same reword on the same tree with retrieval at
K=8 scored 34/168, so the fix does not transfer to a pruned catalog and the "cue was the formatting driver" reading is
true only of the full catalog (spec §14 item 107).** The verdict scale — ≤ 24 works, 25–31 inconclusive, ≥ 32 fails — was written down before the
treatment number was read. Checked per case rather than in the pooled rates: the 35 slots sit on 20 distinct ids, of
which 8 hit in all three repeats and 6 hit in some; the 6 that never hit are now 4 × `action_invisible` and 2 ×
`wrong_tool`, i.e. **`action_invisible` (42 → 56 here, 10 on the K=8 arm) is the largest loss bucket and is driven by
row count, not prompt text.** **Shipped:** `TOOL_ROUTING_MODE = "retrieval"`, `RETRIEVAL_K = 8` — K=8 is forced by the
§5.3 array gate (61/61 turns, max 9,778 chars; K=12 fails 7 of 61 at 11,833), not chosen from taste — while
`agent._tool_routing_mode` deliberately still fails open to the whole catalog on an empty or unknown value, so a typo
cannot starve a turn. Three legs that asserted the unpruned live path now name `mode="all"` themselves instead of
inheriting it, and `test_prompt_router::test_the_shipped_default_prunes_yet_keeps_the_core_floor` pins the new
contract; it fails with `23 not less than 23` when the default is reverted, which is the check that it can fail.
**After the revert (spec §14 item 108) the shipped tree is `30465d7`'s retrieval arm plus `929c5c3`'s defaults, so the
combination that merges has a number: 23/168 unformatted, 0.7041 selection, `errors` 0. What the combined arm's 34/168
settled is that the reword's cue win does not survive pruning. The one component still with no number attached is
`929c5c3`'s fail-open wrapper — provably inert in the arm that measured it (zero `[router] tool rank failed` lines) and
never on the wire in the configuration that merged. Item 101's cold-ranker/repeat-order confound stays open.**
- A deliberately adversarial test: a request whose only correct tool is *not* retrieved must succeed via `request_tool`, and must **not** produce "I can't do that". This is the regression that broke the last attempt; test it explicitly. **Written 2026-12-09 as `tests/test_request_tool.py::NativeRecoveryTests` (5 tests), and it did fail first — on the live native path, not the JSON fallback every earlier recovery test exercised: the model was handed a prompt promising `request_tool` and an array omitting it, so the guard answered "'request_tool' is not a valid tool name" until the retries ran out and the turn ended in "Model produced no usable tool call". The assertions are on the captured outgoing `tools` array rather than the allowlist, because only the request the provider sees is availability: advertising the hatch must not advertise the pruned tool, and the grant must reach the *next* array. What is still open here is the rate, not the path — the < 5% figure needs the paid eval.**
- Group chat, copilot-disabled, and autonomous-loop paths each get their own exposure test (`agent.py:1169`, `SAFE_GROUP_TOOLS`, `CONTROL_TOOLS`). **Covered 2026-12-09 by `tests/test_tool_exposure.py::RoutedPathTests`: group mode is never pruned by retrieval, a disabled copilot cannot be retrieved back into the array, losing the runtime revokes a row that was already exposed, and a grant survives the next routing call inside a loop.**

### 5.4 Risks

- Retrieval can confidently hide the right tool → the recovery path is load-bearing, so it must be tested before this ships.
- Embedding similarity is weak on short imperative requests ("undo that", "volume up"). Mitigation: keep a small exact-keyword boost table for high-frequency verbs *in addition to* embeddings, and rely on the core floor for the rest.
- The boost table has a failure mode of its own that the mitigation above does not cover: a domain word can survive a collapse on the **wrong** row. `cpu`/`ram` rode on `skills` (it inherited the watcher's tokens) and never joined `system`, so the exact-word rule scored the answering row zero and the turn lost a tool the user named in plain words — a miss that looks like bad retrieval and is really stale metadata. When a name is folded into a cluster, its keywords have to be checked onto the surviving row, and shared words need to sit on **both** rows so the ranker, not the boost, makes the call.
- Adding an embedder call per turn adds latency. It's local and one pass over ≤121 vectors — measure it; if it exceeds ~50 ms, precompute per-session and cache on text hash.

---

## 6. Phase 3 — Lift Mark-L's budget concept (original implementation)

Reference for the idea only: `Mark-L/providers/schema.py` (`budget()` at line 272, `compact()` at 337, `payload_size()` at 380, `CORE_TOOLS` at 82) and `core/action_loader.py` (`META_KEYS = ("tier", "brief")`, `strip_meta()`).

### 6.1 Four principles worth taking

1. **Two descriptions per tool**, not one. The fat description is *load-bearing* — Mark-L's `whatsapp_guard` spends ~3,000 chars spelling out which phrasings mean which action, "and that is what makes the model get it right." So keep `description` for a model with room and add `brief` (≤ ~160 chars) for one without. Nothing is deleted; the same file answers two questions. In Kestrel this maps to `ToolSpec.description` + a new `brief`, surfaced through `tool_registry.describe()`.
2. **Two limits, count *and* characters**, "because a model's problem is really two problems — how many things it must choose between, and how much of its context the choosing costs." Apply whichever bites first. Their measurement is the argument: cutting 20 tools to 8 took the payload only from 18,039 → 9,050 chars, because the tools worth keeping are the fat ones (`file_processor` alone 3,024).
3. **Compact before fitting**, so a brief buys you an extra tool slot instead of merely a smaller set. **Skip, don't stop**, when a tool doesn't fit — otherwise one fat declaration discards everything behind it.
4. **Return in original order.** Ranking decides *what survives*; a model handed a re-shuffled list every time a budget changes reads it as a different list. This is consistent with Kestrel's existing sorted-for-cache-stability choice (`native_tools.py:76`).

Their published table, for calibration (38 tools, plugins off): full **54,757** chars → same 38 with briefs **37,230** → tight budget, 12 tools **11,615**.

### 6.2 Build steps

1. Add `brief: str | None` and `tier: "core"|"extra" | None` to `ToolSpec`; **never** let them reach an API request. Kestrel builds OpenAI-shaped specs (`native_tools.py:96`), so strip them where the spec dict is assembled — the equivalent of `strip_meta()`.
2. Add `budget(decls, max_tools=None, max_chars=None)` to `tool_registry.py`, unit-tested in isolation. This module must depend on nothing — Mark-L's docstring states why it was written first: swapping models doesn't break on audio, it silently breaks on tool calling, so the tool-schema layer is the foundation and must be checkable with no network, no key, and no model.
3. Wire a `tool_budget` config value; `None`/absent means **unchanged behaviour, same objects, same order** — that "no budget is byte-for-byte identical to today" property is what makes this safe to land.
4. Add a self-check entry point (`python -m tool_registry`-style) that prints real numbers against the live registry, like Mark-L's `__main__` block.

### 6.3 Gates

- With no budget set, output is identical to today (assert byte-for-byte on the real registry).
- With a budget, the core tier survives at every K tested, and `payload_size()` is shown in whatever settings UI exists.
- A test proves `brief`/`tier` never appear in an outgoing request body.

---

## 7. Phase 4 — Outcome contract, undo, and a confirmation the model can't forge

This is the trust layer. It's also what makes the user comfortable granting the assistant more authority, which is the real ceiling on a "Jarvis" product.

### 7.1 Three-state outcome (reference: `Mark-L/core/outcome.py`)

`agent.py`'s verification engine gates the **final claim**. It does not give the **tool** a way to express uncertainty, so tools return strings that read like success. Adopt `done` / `unverified` / `failed` as the tool return contract:

- `done` — it happened and **that was checked**, not inferred from a return code that only proves the request was accepted.
- `unverified` — the request went out and the result could not be confirmed. Never speakable as success.
- `failed` — it didn't happen, and here's why.

Their motivating bug is one Kestrel is exposed to: a launcher returning `True` because a *shell* started, not because the app opened. Note the implementation detail they hit — `action`/`reason`/`question` collide between a tool's own argument names and fact keys, producing a crash *in the error path*; positional-only `/` parameters fix it. Reasonable choice for an original implementation.

Integration: return a structured `Outcome` from the dispatcher and render it into the `role:"tool"` message (`native_tools.py`); make the verification engine treat `unverified` as **not** evidence of completion. Add tests for each state.

### 7.2 Undo (reference: `Mark-L/core/undo.py` — ~50 lines, `push_undo(label, zero_arg_callable)`, depth 10, lock-guarded)

Fills the gap flagged in the previous analysis (`rollback`: zero hits in Kestrel). Their framing is the design: *"act immediately, remember how to reverse it, and let the user say 'undo'"* — because confirmation is a model round trip and an assistant that asks before turning the volume down is one people stop using. Confirmation is then reserved for the genuinely irreversible.

Kestrel can go further with plumbing it already has: the sandbox produces raw file snapshots and **HMAC-verified signed deletion receipts** (`docs/KESTREL_FOLLOW_ON_TASKS.md:24`), so file operations have a real inverse available.

Steps: `undo_stack.py` (stack + lock + depth cap + a `restore` tool with an explicit `read_only`→`write` effect class); `push_undo` calls at the write-class dispatch points (`write_file`, `patch_file`, `move_files`, `edit_docx_safe`, `set_volume`, `system` actions) — **annotated 2026-12-06: five of those six names are now `ALIASES` rows** (`files[write]`, `files[patch]`, `files[move]`, `documents[edit_safe]`, `system[volume]`); only `system` still names a live tool, and `undo_stack.py` still does not exist. A Phase 4 implementation that keys these hooks on the **name** will therefore miss every cluster-shaped call, which is the exact silent-miss shape spec §9.16 removed from `verification_adapter._tool_succeeded` — key them on `call_action(tool, input)` instead. The list also omits the one write-class act whose inverse is not a file restore: `documents[language]` mutates Word's `NormalTemplate` (`office_control.py:81`), not the document the user named (§14 item 33), while `documents[edit]` already leaves timestamped `.bak_*` copies beside the original with nothing pruning them (`document_tools.py:10-15`). expose `undo` + `undo_list` (or one `undo(action="list"|"step")` per Phase 1); make each action's inverse **its own knowledge** — centralise the stack, never the semantics.

Gate: a test proves an undone `move_files` restores the original path; a test proves a full stack drops the oldest entry; a GUI smoke performs one mistake and undoes it. **A closure holding a whole file's old contents must be bounded — depth 10 is their answer; pick a byte cap too.**

### 7.3 The forged-confirmation bug — closed (reference: `Mark-L/core/confirm.py`)

**Status 2026-12-02: fixed by `01e7705` and preserved through the `files` collapse (spec §9.7) and the `system` collapse (spec §9.9). Lines re-derived 2026-12-03 by grep, not by a uniform offset** after spec §14 item 13 renamed `move`'s field word to `substr1,substr2` and added a glob refusal inside `move_files`: the insert shifts each later citation by a different amount (+5 inside `move_files`, +16 at `move_files_tool`, +17 past it). **Re-derived again 2026-12-04, and this time the drift is worth naming:** the 2026-12-03 set was exact at `a59fb8e` (`git show a59fb8e:agent.py` puts `move_files_tool` at `:2299`) and had already slipped **+74** in `agent.py` by `fbd95a3` (`:2373`) — the web/tasks/memory collapses inserted above these lines — **before the `telegram` cluster existed**, so none of the drift below is the fourth cluster's. `telegram`'s dispatcher block sits at `:5869`, below every citation in this paragraph, and the only line it moved is `_live_tool_func` (`:7538` → `:7626`). The two model-facing gates now live in wrappers that reject a model-written token and ask the desktop instead: `agent.py:2373 move_files_tool` (rejects at `:2382`, `kali_bus.request_action_approval(..., kind="files")` at `:2395`, and hands the real token to the raw executor at `:2398`) and `agent.py:5180 telegram_user_delete` (rejects at `:5191`, approval at `:5205` with `kind="telegram"`, pass-through at `:5208`) — reached now as `telegram(action="delete")`, the wrapper itself unchanged by the collapse. `shutdown_pc`/`restart_pc` were folded into the same shape at `:3121`/`:3136` (reject at `:3122`/`:3137`, approval at `:3126`/`:3141`) and are now reached as `system[shutdown]`/`system[restart]` — the gate lives in the handler, so the collapse moved the code and its gate together rather than wrapping around it, and `system(action="shutdown", input="confirm")` is refused by the same lookup that refuses the retired spelling. The raw executors still read `confirm` — `agent.py:2288` and `telegram_user.py:724`, the latter unchanged at its 2026-12-03 line — and that is deliberate: each is reached either from its wrapper after a human yes, or from the human-typed `/move` slash command, which calls `agent.move_files(args)` directly (`agent_gui_qt.py:6326`, documented to the user at the unchanged `:832-833`) and may legitimately carry its own approval word. A repo-wide grep for the pattern (`"confirm" in`, `.get("confirm`, `approved =`, `i_understand`) finds no third model-writable gate. **Re-derived a third time 2026-12-05, after the `gmail` cluster (spec §9.14):** that block sits at `agent.py:4308`, above the Telegram half of this paragraph and below its file half, so the drift is uneven and was measured line by line — `telegram_user_delete` is now `:5229` (rejects at `:5240`, `kind="telegram"` approval at `:5254`, pass-through at `:5257`), `TELEGRAM_ACTIONS` `:5869` → `:5918`, `VALID_TOOLS` `:5482` → `:5531`, and `_live_tool_func` `:7626` → `:7705` (the last carries **+79**, not +49, because the cluster's `ToolSpec` at `:7566` also lands above it). Unmoved, and re-checked rather than assumed: `move_files_tool` `:2373` (reject `:2382`, approval `:2395`, pass-through `:2398`), `shutdown_pc`/`restart_pc` `:3121`/`:3136` (rejects `:3122`/`:3137`, approvals `:3126`/`:3141`), and the raw executor at `:2288`. One older citation is corrected in the same pass because it is wrong in both trees, not here alone: `_grant_requested_tool` was exact at `1278` in `8267599` and is at **`1416`** at `c8ceabc` and after, a **+138** slip the delegation and web/tasks/memory/telegram clusters inserted between them. The lines below are the pre-fix measurement, kept because §12 cites them.

Mark-L's old gate was `confirmed = params.get("confirmed")` — a **model-writable parameter**, so nothing proved a human was involved, and coverage was two actions while deletes and network-off went ungated. Their fix: the UI issues the token, hands back a CONFIRM/CANCEL banner, and only a real click runs the stored callable off the UI thread.

**CONFIRMED DEFECT at `8267599` — the paragraph below describes the bug as it stood then.** Two destructive tools accepted a **model-writable** confirmation token, so a human was never actually required. The model supplies the whole input string itself (`action.get("input", "")` in the dispatcher), and the "gate" was a substring of it:

1. **`move_files`** — dispatch `agent.py:6685` (`elif tool == 'move_files': return move_files(inp)`), and `agent.py:2062`: `confirmed = len(parts) >= 4 and parts[3].lower() == "confirm"`. The docstring at `:2050` documents the contract (`'src|pats|dest'` previews, `'src|pats|dest|confirm'` executes), and the preview itself instructs the model at `:2101`: *"To execute, call: `move_files('…|…|…|confirm')`"* — i.e. the design **teaches the model to write its own approval token** as a second tool call. No human is ever in the loop. The two-stage preview is a good design; the enforcement is a convention.
2. **`telegram_user_delete`** — dispatch `agent.py:6670` → `agent.py:4896 telegram_user_delete(input_str)` → `telegram_user.delete_tool(input_str)` → `telegram_user.py:724`: `confirmed = "confirm" in flags` → `:473 delete_message_by_text(..., confirmed)` → `:301` / `:326`: `if not confirmed:` (dry run). The module's own usage example at `:763` shows the confirmation as a plain argument. **The model can delete Telegram messages with no human involvement.**

This is precisely the bug Mark-L documents finding and fixing in `core/confirm.py` — `confirmed` as a tool parameter "is a convention, not a gate".

**The repo already contains the correct mechanism — reuse it, don't invent one:** `kali_bus.py:92 request_approval(plan, timeout=120) -> bool` is a real blocking human approval, paired with `kali_bus.py:61` (*"Unknown tiers are confirmed twice. Unknown tiers are yes"* — fail-safe default) and the intrusive/credential double-approval rule the wiki documents. Generalise that shape into one interface-issued, single-use, expiring approval token:

- the token comes from the UI/GUI process, never from a tool argument;
- a tool call carrying a model-supplied `confirm`/`confirmed` is **rejected with an error**, not silently downgraded to a preview (so the model learns the gate exists);
- default-deny on unknown tiers, as `kali_bus.py:61` already does;
- preserve the existing kill switch and task-level approval conventions.

Then audit for the pattern repo-wide: any handler parameter or input-string token named `confirm*` / `approved` / `i_understand` that the dispatcher can populate from model arguments. `_grant_requested_tool`'s fail-closed behaviour (`agent.py:1416`, re-derived above) is the precedent to follow.

### 7.4 User-stated principles this phase must honour

`docs/KESTREL_FOLLOW_ON_TASKS.md:67-68`: high-risk automation is **default-deny with allowlists, task-level approval, and a kill switch**; limits are **enforced in code, not only in prompts**. Any approval UI must preserve the existing kill switch.

---

## 8. Phase 5 — MCP host (the capability unlock) + tool-per-file structure

`mcp`: zero hits. Today every integration is a hand-written module; ~89 tools are untyped and 31 `ToolSpec(` calls sit inside `agent.py`.

### 8.1 Order of operations

**5a first, then 5b.** An MCP host on top of a 7,920-line dispatcher means third-party code joins a structure you can't audit.

**5a. One file = one tool.** Reference `Mark-L/core/action_loader.py`: a module exposes a `TOOL` dict + handler, is auto-discovered, and discovery **never raises** — import/validation errors and name collisions are logged and that file is skipped, so a broken tool can't stop the app. Plus `plugin_loader.py`, `plugins/_template.py` (Kestrel has `plugins/README.md` only, **verified**), and `core/lazyimport.py` — they measured `pyautogui` at 394 ms and `cv2` at 224 ms paid at every launch, and found the cost is a hot potato: *"whichever file imports first pays for everybody — a deferral is only a deferral when it is unanimous."* Directly relevant once Kestrel's tools split into files.

**5b. MCP client.**
1. Transport: stdio + HTTP. Config in `%APPDATA%\Kestrel\config.json` under `mcp_servers`, honouring the existing "secrets via environment, never on disk" convention (`README.md:84-92`).
2. **Every discovered MCP tool is registered as a `ToolSpec` with an explicit effect class, and MCP tools default to the *most restrictive* class until tagged.** They must inherit `request_tool` gating, batch limits (`MAX_BATCH_ACTIONS = 3`, `tool_registry.py:19`), group-chat blocks (`SAFE_GROUP_TOOLS`), and the approval/kill-switch rules — **the whole point is that they cannot bypass the verification gate.** An unvetted third-party server is arbitrary code execution holding this agent's permissions.
3. Namespacing: `server__tool`, with `_NAME_RE` (`tool_registry.py:29`) widened deliberately and a length cap; verify nothing downstream truncates it.
4. **Lazy schema loading** — 1,000+ remote declarations make Phase 1-3 mandatory, not optional. This is why the roadmap is sequenced as it is.
5. A per-server enable/disable + an `mcp_list`-style discovery call so the agent can search for a capability rather than receive the whole catalog.

### 8.2 Gates

- A test server with a `read_only` and a `system_control` tool: the write-class one requires the same approval path as a native write tool, and is blocked in group chat by default.
- A hostile-server test: a tool description containing prompt-injection text ("ignore your instructions…") arrives as **data**, marked as untrusted content from an external source — the repo already has `redact` usage in `screen_copilot.py` and `evals.py`, and Mark-L's `readme.md` has a "Content from outside is marked as content from outside" section; adopt the principle.
- A crash/hang in an MCP server degrades to "that capability is unavailable", never a dead agent; `capability_health.py`'s passive preflight (`7cbfdd0`) is the natural place to surface it.
- Existing 112 test files still green.

### 8.3 Landed 2026-12-12 — 5b, and where it deviates from step 2's wording

Rebased onto `main` first (safety tag `pre-rebase-line-b` → `e53215b`), then `c613f0e` (the host) and `092f44e` (client and host rewritten against the SDK 2.x API the environment actually installs: `mcp.client.streamable_http.streamable_http_client`, `types.PaginatedRequestParams`, `mcp.server.mcpserver.MCPServer`). The integration commit that lands this section is what wires `agent.py`.

**One deviation, and it is a payload measurement, not a preference.** Step 2 reads as if every discovered tool becomes a live row. What landed is that a discovered name becomes a row **for the turn that is granted it**, never for every turn of the session: §5.3's array had **87 characters** of headroom once `calendar` registered, and step 4's own premise is that a remote catalog can be a thousand declarations deep — advertising it is precisely the failure this document exists to prevent. What the model gets instead is one 34-character clause appended to the always-present `request_tool` row (`Ask "mcp" to list external tools.`), emitted only when `mcp_servers` actually has a row, so an unconfigured app sends a byte-identical array to the one this phase started with. Re-measured over the same 61 prompts with a server configured (`scratch/array_gate_mcp.py`, no provider call): **max 10,499, median 8,365, 0 of 61 over either gate — 15 characters of headroom left.** That is the figure the next `ToolSpec` that rides the array has to be measured against, and it is smaller than the one `calendar` left.

**Effect classes.** `mcp_host.py:202` — `self._effects.get(name, "system_control")` — charges an untagged remote tool the most restrictive class in `EFFECT_CLASSES`, and tagging is opt-in per server row (`effects: {"pull": "read_only"}`), with an unknown spelling logged and dropped rather than upgraded (`load_servers`). The consequences are all pinned: a non-`read_only` call goes through the same human relay as a native write (`kali_bus.request_action_approval`, dialog titled **External tool approval** so the row itself says the ask came from outside, and a third party's description never reaches the dialog), a group chat gets the refusal because neither `mcp` nor any `__` name is in `SAFE_GROUP_TOOLS`, and §4's `MAX_BATCH_ACTIONS = 3` bounds a turn's remote calls exactly as it bounds native ones.

**Namespacing needed no regex widening.** `tool_registry.py:34`'s `_NAME_RE` already admits `server__tool`; what remote names need is a cap, which `mcp_host.namespaced_name` (`mcp_host.py:45`) provides — past 64 characters, or on any character outside the class, the name becomes a slug plus a 10-hex digest of the remote spelling, so two remote names that slug identically stay distinct and nothing downstream can truncate one into the other.

**§8.2's gates and the leg that answers each.** App interpreter: 22 legs in `tests/test_mcp_cluster.py`, which stub the client on purpose — a missing SDK must not be able to hide an integration that was never connected. SDK interpreter (`scratch/phase5-venv`, mcp 2.3.0): `test_mcp_host` 12, `test_mcp_client` 14, `test_mcp_metadata` 17, `test_mcp_validation` 4, all against `tests/fixtures/phase5_mcp_server.py` over real stdio and real streamable-http subprocesses.
- write-class approval + group block → `test_unknown_effect_requires_approval_and_writes_after_consent`, `test_group_chat_blocks_even_explicitly_read_only_remote_tools`; agent side `test_an_undeclared_effect_lands_on_the_most_restricted_class`, `test_a_group_turn_gets_the_refusal_not_the_row`, `test_a_refused_approval_dispatches_nothing`.
- hostile description stays data → `test_injection_stays_out_of_native_description_and_is_marked_in_search`, `test_a_hostile_remote_description_stays_content`.
- crash/hang degrades to unavailable → `test_an_unreachable_server_is_text_not_a_crash`, `test_a_disabled_server_is_refused_by_name`, the client suite's hang and `os._exit(7)` legs, and one non-critical `capability_health` row per configured server (`_mcp_health_checks`).
- lazy schemas → `test_discovery_does_not_publish_schemas_until_requested`, `test_a_name_that_only_looks_external_costs_no_launch` — a prefix that names no configured server costs zero launches, so a model cannot make the host spawn subprocesses by inventing names.
- grant lifetime → `test_granting_publishes_the_remote_row_for_this_turn`, `test_a_grant_is_worthless_after_the_turn_ends`, `test_the_array_carries_the_remote_schema_and_whole_arguments` (without `object_input_tools` membership the envelope arm would silently deliver empty arguments to a remote call).

**Three inventories were retargeted, none relaxed.**
- `tests/_tool_census.py` now skips the single declaration that has no live row (`ON_DEMAND = {"mcp"}`, the site is `agent.py:1582`), so every cluster suite's pinned declaration count keeps meaning *registered*; `test_the_cluster_is_the_only_declaration_without_a_row` pins that the skip still covers exactly one name. Census after the phase: **24** live declarations (23 `ToolSpec(` in `agent.py` + 1 tool file), 24 registry rows, `VALID_TOOLS` **138** — unchanged.
- `tests/test_plugin_loader.py:236`'s registry inventory was missing `calendar`. That is a **stale pin Phase 6b left behind**, red on this branch before any MCP work started; added, plus the line explaining why `mcp` is not in it.
- `tests/test_capability_health_tool.py:129` now pins the `service_checks=[]` the tool passes when nothing is configured, which is the seam `_mcp_health_checks` feeds.

**Dependencies.** `requirements.txt` gains `mcp>=2,<3`. The import stays inside `mcp_client.MCPClient._exchange`, so an app without the SDK still lists its configured servers and reports `ModuleNotFoundError` per server rather than paying an import at startup.

**Landed 2026-12-13 — the per-turn call cap the review asked for.** `MCP_CALL_LIMIT = 3` (`agent.py:1717`), the same number as §4's `MAX_BATCH_ACTIONS`, and the same shape as `GMAIL_SEND_LIMIT` and `CALENDAR_WRITE_LIMIT`: `_mcp_reserve` (`:1728`) charges the turn *before* dispatch, `_mcp_settle` (`:1748`) gives the charge back when the host returned a refusal string instead of its `{"untrusted": true, …}` envelope, and `reset_mcp_calls()` (`:1722`) runs at the turn boundary beside the gmail and calendar resets (`:10765`). So a refusal the app generated — an ungranted name, a bad argument, a declined dialog — costs the turn nothing, and a fourth call to a *reachable* server is refused in code with a sentence that names the limit rather than opening a fifth dialog. Two details worth keeping in view: the counter is taken under a lock because a read-only batch can run its actions on several threads, and the `mcp` row itself (`list`/`search`) is exempt, since charging discovery would make the cap unanswerable — a model could not even ask what exists. This is **not** a `LoopGuard` rule. `loop_guard.py` has no budget concept at all (repetition, ping-pong, polling streaks, stationary clicks), and a fourth *distinct* external call passes every one of those, so the enforcement belongs in dispatch exactly where the other two caps live. Legs: `tests/test_mcp_cluster.py::test_a_turn_may_make_three_external_calls_and_not_a_fourth`, `test_a_call_the_host_refused_spends_nothing`, `test_the_budget_is_per_turn_and_the_turn_resets_it`, `test_a_read_only_batch_runs_granted_calls_here_and_under_the_cap`.

**Three holes in the merged autonomous path, found while wiring the cap, each fixed behind a leg that failed first.** None of them reached a server: all three failed closed, which is why they were invisible to the transport suites.
- `autonomous_loop`'s `authorize` refused a name the turn had just been granted — an external row is not in `VALID_TOOLS`, and its arguments are its own schema's fields rather than the generic single-key shape, so neither arm said yes (`agent.py:10393`).
- The loop folded a call's arguments into `input` unless the tool declared `action_effects`, which for a remote tool means dispatching it with no arguments at all. Granted names now travel whole like a cluster's action object (`agent.py:10438`).
- `copy_context().run` carries contextvars, not `threading.local`, so a *parallel* batch reached the host with the turn's grants missing and refused every call as "not granted for this turn". A batch containing a granted external name now runs in order on the calling thread: directly in `run_read_only_batch` (`agent.py:9952`) and through the new `batch_is_sequential` hook (`autonomous_loop.py:205`, applied at `:675`).
- Pinned by `test_the_autonomous_loop_can_call_a_granted_external_tool`, which drives the loop with `request_tool` then three calls in one step then an endless stream of singles, and asserts the server saw exactly three dispatches and the step log carries the cap's sentence. The suite is 27 legs (was 22).

**Still left for review.** The phase is verified against the in-repo fixture (`tests/fixtures/phase5_mcp_server.py`), never a real third-party server. And granting a remote row does publish that server's description into the prompt as content: `_router_tool_description` now falls back to the live spec for a granted name, which is the one place an outside sentence reaches the model unmodified.


---

## 9. Phases 6-9 — New capabilities (build only after the scaling phases)

Each is a real gap from §1.1, and each is deliberately **after** Phases 1-5, because adding tools to a flat 121-tool catalog is the mistake this document exists to prevent.

### 9.1 Phase 6 — Outbound communication (highest daily-use value per line of code)

**Verified gap:** `gmail_tool.py` exposes only `check_unread` (`:105`), `read_email` (`:150`), `search_emails` (`:183`) — **no send, no reply, no drafts**. `calendar`: zero hits; no calendar tool in `VALID_TOOLS`. An assistant that reads but cannot act is a notification viewer.

Build: `gmail_send` / reply-with-quote / drafts (read-then-act needs message ids you already surface in the `[<id>] subject — sender (date)` lines); calendar read + create/update with a real timezone; `whatsapp`/`telegram` outbound already exist, so the *pattern* is proven in-repo.

Hard requirements: outbound messages and calendar writes are `write` class → confirmation per §7.3 (never a model-writable flag); the verification engine treats "sent" as unproven without a server message id; a per-turn send cap enforced **in code**; a plain "I drafted, I did not send" path. Draft-first is the correct default for anything with social consequences.

**Status 2026-12-11 — the Gmail leg landed, the calendar leg did not.** `3fe6683` added `gmail` `draft`/`send`/`reply` on top of the three read acts: `draft` is a `write` with no dialog because it stays on the machine, `send` and `reply` go through the §7.3 desktop relay with a `gmail`-titled dialog, `execute` is the model-facing spelling of the trust token, and `GMAIL_SEND_LIMIT = 3` is counted in code and reset at the turn boundary. The verification adapter now refuses a delivery claim without a server receipt (`_verified_delivery` matches the message id and thread id out of the tool's own output). Live-verified end to end against the real mailbox (`scratch/phase6_live_send.log`: preview with no token, then `Sent to … (message id 1a26631df4c465eb, thread …)` after a human clicked Yes).

**Open decision, no longer a push hold.** The L3 deep review run over `3fe6683..70b15fd` returned one medium finding, `least-privilege-scope-expansion` / CWE-269 at `gmail_tool.py:32-34`: the stored OAuth token carries `gmail.modify` + `gmail.send`, and the review's suggestion is to split scopes per capability and downgrade the default token to read-only, with an approval check before any mutating action. The third clause already ships; the first two change the consent flow, which needs a browser and so cannot happen unattended — **that part is still the user's call.** What changed on 2026-12-12 is the remedy: holding `70b15fd` local protected nothing, because the finding's subject is `gmail_tool.py` as landed in `3fe6683`, which was already on `origin`. A fresh L3 run over `70b15fd..5e2436f` (the `telegram` keyword boost and the Phase 6b `calendar` cluster) returned **0 findings**, so both commits are pushed; the calendar leg ships on the narrow pair described above rather than repeating gmail's mistake, which is the concrete answer the finding points at if the user chooses to take it.

**Ruled 2026-12-13 — the gmail finding is accepted and declined.** The scopes stay `gmail.modify` + `gmail.send`: no split, no read-only default token. The control the inbox has is §7.3's human dialog in front of every `send` and `reply`, and per-capability consent would add a browser flow per mutation without removing a step that dialog already stops. So `least-privilege-scope-expansion` / CWE-269 at `gmail_tool.py:32-34` is closed **by decision, not by fix** — reopening it means reopening the consent flow, not the code. `calendar` keeps its narrow pair; nothing about that ruling changes the calendar leg.

**Status 2026-12-12 — the calendar leg landed.** `calendar_tool.py` is a new library with `list_events` / `search_events` / `create_event` / `update_event`, its own token file (`config.memory_path('calendar_token.json')`, deliberately not Gmail's) and the narrow scope pair `calendar.readonly` + `calendar.events` rather than full `calendar`; reads request `READ_SCOPES` only, so a token that was granted for a write is reused for a read without a second consent prompt. Timezones are the load-bearing part: `timezone_name()` resolves `CALENDAR_TIMEZONE` → `tzlocal` → `UTC`, a wall time with no offset is localised to *that* zone and never to UTC, the wire's `timeZone` field carries the IANA key rather than an abbreviation like `BST`, an offset the caller typed is honoured exactly, and an all-day event sends `date`/`endDate` with the end exclusive on the wire so "the 20th to the 22nd" books three days. The `calendar` cluster registers as one `ToolSpec` with `list`/`search` as `read_only` and `create`/`update` as `write`, and both writes follow §7.3 in the same order gmail does: preview first, `execute` is the only spelling that reaches the dialog, `CALENDAR_WRITE_LIMIT = 3` is counted in code and reset at the turn boundary beside `reset_gmail_sends()`, and a forged `confirm` key is refused before anything is spent. `_verified_calendar_write` will not accept a booking or change claim without an event id and a calendar name in the tool's own receipt, so `Not created --` and `The create was not approved; the calendar was not changed.` read as unproven. `tests/test_calendar_service.py` (35 legs, wire shapes and DST) and `tests/test_calendar_cluster.py` (67 legs, registration, dispatch, guards, §7.3, verification, routing, manual) are green, and the rules were mutation-checked: removing the preview gate, the cap, the approval check, the invented default start or the self-confirm refusal each turned the expected legs red, and both sources restored byte-identically afterwards.

### 9.2 Phase 7 — Parallel sub-agents with budgets

**Verified gap:** `subagent`: zero hits. One serial ReAct loop cannot survey many sources without context starvation.

Build: `spawn_agent(goal, allowed_tools, max_steps, max_tokens)` returning a compressed report — reuse `autonomous_loop.py`'s `Scratchpad` / `ToolResult` / `Verification` / `LoopResult` records as the child's return contract rather than inventing one.

Non-negotiable: **child allowlists intersect with the parent's, never union** (`_grant_requested_tool` must not be reachable as an escalation ladder from inside a child — verify it can't be). Enforce step and cost ceilings in code. Children get the read-only batch path by default; a `write`-capable child needs explicit user approval per task.

### 9.3 Phase 8 — Self-extension: the agent authors a tool

The close of the loop the repo already half-runs: `macro_engine.py` records successful UI flows as JSON macros, `self_curriculum.py` (42 KB) and `experiential_memory.py` distil nightly lessons, `skill_manager.py` manages `SKILL.md` manuals. Missing: writing a **new registered tool**.

Build: on an unrecoverable "no tool exists", offer `author_tool(name, description, schema, code)` → generate a `ToolSpec` + handler in the per-file layout from §8.1 → run it in the existing AppContainer sandbox → replay against the §3.2 eval → register **only behind explicit human approval**, in a `quarantine` effect class with a usage counter and a one-command revoke.

This is the highest-risk item in the document: it's the agent writing its own permissions. Keep it last, keep the human gate, and never let an authored tool self-register into `core`.

### 9.4 Phase 9 — Ambient recall timeline (signature Jarvis feature, most privacy-dangerous)

**Verified:** the primitives exist — as *handlers*, which is the form that survives this step's renaming. Written before Phase 1's collapses, this line named four advertised tools; three are now retired `ALIASES` keys, so the durable statement is the function and the act that answers it: `screenshot_background` → `screen[screenshot]` (`tool_registry.py:47`), `describe_screen` → `screen[describe]` (`:44`), `watch_folder` → `skills[watch]` (`:236`, spec §9.22), and ChromaDB + FTS5 in `rag_tool.py`, reached through the unchanged `memory[search]` handler (`rag_search`, `:116`). A continuously-indexed personal timeline still does not exist.

If built, these are requirements, not options: opt-in per app with an exclusion list; **local-only** embeddings (nothing uploaded); a TTL and a one-key purge; a visible always-on recording indicator matching the mic/privacy-indicator work in `KESTREL_FOLLOW_ON_TASKS.md` Task 1; on-device redaction of password fields and credential managers before anything is indexed; encrypted-at-rest store; **never** indexed during screen-share of other people's content. The `ics`/`redact` hits in `screen_copilot.py` and `telegram_export_parser.py` show redaction thinking already exists here — reuse it.

**Recommendation: do not schedule Phase 9 until Phases 6-8 ship.** It is the feature most likely to make the product untrustworthy, and trust is the bottleneck.

---

## 10. Explicitly out of scope (do not build)

- **Any Mark-L source.** §2.1.
- **Focus Mode, a splitter, a second main window, a TTS/STT package swap** — each is prohibited in `docs/KESTREL_FOLLOW_ON_TASKS.md:62-65`, which also forbids installing models or packages without approval. Natural voice chat (Task 1) and the read-only memory constellation (Task 2) are the user's current main stream; **this roadmap does not preempt them.** If this document and that backlog collide in a working session, the backlog wins.
- **Wake word** until a valid VEX model exists (`KESTREL_FOLLOW_ON_TASKS.md:41`).
- **Bulk rewrites of `agent.py` or the GUI as part of a feature.** Separate commits.
- Adding any tool to `VALID_TOOLS` without: an effect class, an eval case in §3.2, and a line in the payload report.

---

## 11. Sequencing and honest framing

```
P0 measure + aliases  →  P1 collapse 121→~15  →  P2 retrieval + grant net
                                                 →  P3 brief/tier budget
P4 outcome + undo              (independent; start after P0 — §7.3's forged-confirm part already shipped in Phase 1 as `01e7705`)
P5a tool-per-file                    (after P1)  →  P5b MCP host (after P2+P3)
P6 outbound comms → P7 sub-agents → P8 self-extension → P9 ambient recall
```

P0-P3 are one continuous effort (tool scaling). P4 can run in parallel and is arguably the best value-per-risk on this page. P5b is what makes MCP possible rather than dangerous. **The order is load-bearing:** P5b before P2 is a security regression, and P6-P9 before P1 is how you get 400 flat tools and a router that starves turns — the failure already recorded in `prompt_router.py:250`.

On the stated goal — "the most powerful assistant in the market": power is currently capped by **selection accuracy, not capability count**. The repo's own history proves the mechanism (adding tools degraded reliability, and the fix was to send everything, which is now the cost). So define the target measurably, and let these numbers be the scoreboard:

| Metric | Source | Direction |
| --- | --- | --- |
| Tool-selection accuracy on the fixed eval | §3.2 | ↑ |
| Tool chars per turn | §3.1 | ↓ |
| Turns needing `request_tool` recovery | §5.3 | < 5% |
| False "done" claims blocked / observed | verification engine | ↓ |
| Undoable actions as % of `write`-class | §7.2 | ↑ |
| Median steps + wall-clock per task | eval harness | ↓ |

A phase that improves a cost metric while regressing accuracy is **not** a win; §4.3 says split the cluster back out and record why. That's the tradeoff this plan runs on: **reach (more things it can do) versus reliability (knowing which one to do)** — the ordering above buys reliability first precisely because it's what makes reach affordable.

---

## 12. Design credits

Ideas in §4-§9.4 were informed by reading the **CC BY-NC 4.0**-licensed *Mark 56 / JARVIS* project (`C:\Users\USER\Mark-L`, by FatihMakes): `providers/schema.py` (dual budget, `brief`/`tier`), `core/outcome.py` (three-state tool result), `core/undo.py` (act-then-reverse over ask-first), `core/confirm.py` (interface-issued confirmation), `core/action_loader.py` (never-throwing tool discovery), `core/lazyimport.py` (measured import cost), and `core/plugin_loader.py`. **No code from that project may be copied into this repository.** Everything here is to be implemented against Kestrel's own contracts.

## 13. What is verified vs. what the implementing agent must check

**Verified by direct read/grep at `8267599`:** all `file:line` citations in §1, §4's `VALID_TOOLS` membership, §9.1's function list, §1.1's absence list, §2.1's licence text, module/test/wiki counts — **and §7.3's two model-writable confirmation paths**, traced end to end through the dispatcher (`agent.py:6670`, `:2062`, `telegram_user.py:724`). §7.3 is a confirmed defect, not a hypothesis.

**Not verified — check before relying on it:**
1. ~~Whether the 31 `ToolSpec` count equals the migrated-tool count~~ — **answered for the count, still open
   for the equality**: the AST census in spec §9.20 measures **23** `ToolSpec(` sites in `agent.py` after
   `security_lab` landed, so the "31" written against `8267599` predates every collapse since and no longer
   matches either tree. `native_tools.py:85` still uses `registry.get(name)`, so the registry's own view is a
   separate figure; measure it via §3.1's dump.
2. ~~Whether `focus_task`/`activate_task` are window-focus or ledger tools (§4.1)~~ — **answered 2026-12-03:
   ledger.** Both handlers (`agent.py:1195`, `:1209`) resolve a title and mutate the Task Master ledger under
   `ledger._lock` and never reach `os_control`, so they are `tasks` actions (§4.1's footnote, spec §3 and §9.11).
3. Whether allowlists in `%APPDATA%\Kestrel\config.json` or stored macro files reference tool **names** — if so, §3.3's alias layer must cover them or existing setups break on upgrade.
4. Whether `evals.py` can drive the turn loop offline (§3.2).
5. Exact per-turn tool payload (my ~59k-char figure is an upper bound from the 500-char cap × ~119 names, **not a measurement** — §3.1 replaces it).
6. Whether the `docs/superpowers/specs/2026-11-30-qoder-delegation-design.md` and `plans/2026-12-01-qoder-delegation.md` work in flight touches tool dispatch, and therefore conflicts with Phases 1-2. **Read both before starting P1.**
7. ~~Whether `move_files` / `telegram_user_delete` have any other caller that passes `confirmed` legitimately~~ — **answered 2026-12-02.** Two callers, both intentional: each tool's own wrapper after a human yes (`agent.py:2398`, `:5208` — re-derived 2026-12-04, was `:2287`/`:5096`) and the human-typed `|move` chat command (`agent_gui_qt.py:6326`, was `:6279`). Details in §7.3's status block.
