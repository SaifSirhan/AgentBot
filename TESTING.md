# Testing

## The command that actually runs the suite

```bash
python -m unittest discover -s tests -t tests -p "test_*.py"
```

Run it from the repository root. This is the command that imports and runs the
project's tests at all; for how the whole tree is gated, see *Expected result*.

## Interpreter — this is the part that trips people up

Use the **pyenv Python 3.11.9** interpreter (`python` on a normal shell here).
That is the environment that has the runtime dependencies the tests import:
`requests`, `telethon`, `openai`, `pyautogui`, `sounddevice`, `PySide6`.

**Do not use `.venv` for tests.** `.venv` has `pytest` installed but is missing
most of the runtime dependencies above, so the suite collects nothing and the
run looks like a pass while executing zero tests. If you see `0 tests` or
`35 errors during collection`, you are on the wrong interpreter — not on a
broken test suite.

## Why `-t tests` is required

`tests/` has no `__init__.py` — the file exists in zero commits across the whole
history — so `tests` is not an importable package. The default discovery
invocation fails outright:

```bash
python -m unittest discover -s tests -t . -p "test_*.py"
# ImportError: Start directory is not importable: '...\AgentBot\tests'
```

Passing `-t tests` makes `tests` the top-level directory, so each test module is
imported by its own filename. Every test module adds the repository root to
`sys.path` itself (e.g. `tests/test_parallel_batch.py:12`), which is how the
project modules under test become importable.

## Expected result

The whole tree is verified **one module per subprocess**, not inside one shared
process. Two measured reasons:

- `tests/test_system_watcher.py:41` asserts at *import* time that `agent.py`'s
  cached store paths point into its own temp dir. Under single-process discovery
  an earlier module has already imported `agent` without that redirect, so the
  assert trips and discovery ends `FAILED (errors=1)` instead of `OK`.
- `tests.test_python_sandbox` and `tests.test_execute_python` never return, so a
  shared-process run has no summary line to read.

The per-module run is a loop over `tests/test_*.py` that executes
`python -m unittest tests.<module>` on the pyenv interpreter and keeps each
module's own `Ran N tests` / verdict line. Figures below are the 2026-12-03
measurement of the current tree:

| | |
|---|---|
| Modules | 117 discovered, 115 run (the two hangs above excluded) |
| Tests | **2531**, summed from each module's `Ran N tests` line |
| Duration | ~712 s of summed test time; `tests.test_verification_adapter` alone is 366 s |
| Outcome | 111 green, 4 red, 0 modules with no result |

The four red modules share one root cause already on record — the local Python
sandbox refuses its existing profile, which removes the receipt evidence these
tests need — and are attributed by test name in
[`docs/superpowers/specs/2026-12-01-phase1-namespace-collapse-design.md`](docs/superpowers/specs/2026-12-01-phase1-namespace-collapse-design.md)
§9.1: `tests.test_verification_adapter`, `tests.test_autonomous_task_integration`,
`tests.test_stop_signal`, `tests.test_verification_turn`. They are Phase 4 / machine-repair
work, not new regressions.

When you sum the counts, match `Ran (\d+) tests?` — one module prints the singular
`Ran 1 test`, and a pattern that requires the `s` drops it from the total silently.

The Kali side is a second, separate suite (it tests the wrapper that runs on the
VM, and imports nothing from `agent.py`):

```
python -m unittest discover -s kali/tests
```

| | |
|---|---|
| Tests | **230**, 3 skipped |
| Duration | ~6 s |
| Outcome | `Ran 230 tests in ...` then `OK (skipped=3)`, exit code 0 |

The three skips are cases that need the live VM, and one that needs POSIX
`resource(3)` for the child file-size limit; they run in the VM, not on Windows.

The voice/wake/TTS modules open real microphones and audio devices, so the run
prints non-fatal lines such as `[voice] mic open failed (1/2): device busy` and
`[wake] wake flow failed: mic busy`. Those are the tests exercising failure
paths; judge the run only by the final `Ran N tests` / `OK` / `FAILED` summary.

One known flake: `tests/test_uia_control.py:100`
(`LiveWindowTests.test_uia_type_writes_text_that_can_be_read_back`) types into a
live window, so under load it can drop or interleave keystrokes and fail with
`'hello from UIA' not found in 'hello from UIcAan'`, or the keystrokes can land
nowhere and fail with `'hello from UIA' not found in ''` while
`input_control[uia_type]` still
reports success. Both are timing/focus artifacts of the real desktop, not code
regressions. Re-running does not always clear it — if it fails repeatedly,
confirm against a clean checkout (`git worktree add ../head HEAD`) before
treating it as a regression.

## `pytest tests` is not supported here

Running pytest fails at import time rather than reporting real results:

```
ModuleNotFoundError: No module named 'requests'
Interrupted: 35 errors during collection !
```

That is 0 tests executed, not 35 failures. **Do not add pytest configuration
(`pytest.ini`, `pyproject.toml` markers, a `conftest.py`) to "fix" this** — the
suite is unittest-based, and the underlying issue is the interpreter's missing
dependencies, not test discovery.

## Running a single module

```bash
python -m unittest tests.test_parallel_batch -v      # as the module docstring suggests
python -m unittest discover -s tests -t tests -p "test_prompt_router.py"
```

## Selection eval baseline (roadmap Phase 0)

`evals_suites/selection_v2.json` (61 cases) is the scoreboard; `python -m evals`
runs it. `evals_suites/selection_v1.json` is frozen as the record of the first
measurement and scores 0.65, which is a floor rather than a selection rate:
several v1 cases point at an attachment, an artifact or prior history that a
selection-only preview does not have, so the model can only ask for them. v2
keeps v1's tool coverage and rewrites those cases to name their own target.
`tests/test_eval_suite.py` validates both files and lints v2 for that rule.

Running either suite needs a configured provider: each case makes one live
model call and **executes nothing**. Selection-only mode cannot measure steps
to completion, so that metric is not produced.

```bash
python -m evals               # selection_v2
python -m evals --repeats=3   # answers each case 3 times and reports flip_rate
```

A positional provider name (`python -m evals groq`) is still accepted and
**ignored**: `agent._call_llm` has a single client, and `force_provider` exists
only so a stale provider string in an old config or an `/eval` run cannot select
something that no longer exists.

`run_builtin_suite(name=...)` installs the suite into the per-user eval store,
runs it, and records `pass_rate`, `scored_cases`, `selection_accuracy`,
`wrong_tool_rate`, `action_invisible_rate`, `refusal_rate`, `format_miss_rate`,
`premature_action_rate` and `errors` in the run JSON. Every miss carries one
`outcome`: the wrong cluster (`wrong_tool`), the right cluster with an action
that never reached the scored pair (`action_invisible` — see the phase-1 spec,
§14 item 84), a reply that chose nothing (`refusal`), or a reply that was not
JSON (`unformatted`). Only `hit` and `wrong_tool` are counted as a decided
selection, so an invisible action cannot deflate `selection_accuracy`. Do not
edit a suite's cases to make a run pass — add a new versioned suite instead, and
re-run the same version on both sides of a change.
