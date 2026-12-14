"""
Selection-only evaluation harness for AgentBot.

Records every agent turn as a structured trace. Runs suites in selection-only
mode: the LLM is asked what tool it would call, the parsed action is compared
against the expected tool, and nothing is executed.

The scoreboard half is offline and free: `runs.jsonl` indexes every run, `run_arm`
applies and verifies a named set of conditions before a case goes out, and
`compare_runs` refuses to call a delta inside the measured noise band a win. Only
`--rehearse` and the oracle probe are guaranteed token-free; everything else
contacts a provider.

Not an LLM-facing tool. Exposed via GUI slash commands only.
"""
from __future__ import annotations
import hashlib, json, os, re, time, uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import config as _cfg
import tool_registry

EVALS_DIR = Path(_cfg.memory_path("evals"))
TRACES_DIR = EVALS_DIR / "traces"
SUITES_DIR = EVALS_DIR / "suites"
RUNS_DIR = EVALS_DIR / "runs"
INDEX_FILENAME = "runs.jsonl"
DEFAULT_ARM = "default"
# Measured on 2026-12-09 from two runs of one suite: 8 of 49 textually identical
# cases answered differently. Two accuracy numbers a few hundredths apart can come
# from that wobble alone, so a delta inside this band is the provider shrugging and
# the guard refuses to name it a win. `variance_band` raises it, never lowers it.
NOISE_BAND = 0.04
for _d in (TRACES_DIR, SUITES_DIR, RUNS_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


# ---------- redaction ----------
_SECRET_PATTERNS = [
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),         # long tokens/keys
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),         # openai-style
    re.compile(r"\bAIza[A-Za-z0-9_\-]{30,}\b"),     # google
    re.compile(r"\bghp_[A-Za-z0-9]{30,}\b"),        # github
]


def _redact(text) -> str:
    if not isinstance(text, str):
        return text
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


# ---------- prompt hash ----------
def _prompt_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


# ---------- token estimate ----------
def _est_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


# ---------- trace recording ----------
def record_trace(
    user_request: str,
    tool_calls: list,
    final_reply: str,
    duration_ms: int,
    prompt_text: str,
    provider: str = None,
    failure_reason: str = None,
    parse_ok: bool = True,
    empty_reply: bool = False,
    source: str = "cli",
    commit: str = "",
    exposed_tools: list = None,
    granted_tools: list = None,
) -> str:
    tid = uuid.uuid4().hex[:8]
    ts = datetime.now().isoformat(timespec="seconds")
    # Phase 2 tuning data: what routing showed the model, what a grant added
    # back, and whether a grant was needed at all. A None exposure means the
    # turn was never routed (group mode) -- that is not the same claim as
    # "nothing had to be recovered", so it must not be collapsed to False.
    exposed = list(exposed_tools) if exposed_tools is not None else None
    granted = list(granted_tools) if granted_tools is not None else None
    grant_needed = (None if exposed is None
                    else bool(set(granted or ()) - set(exposed)))
    trace = {
        "id": tid,
        "timestamp": ts,
        "source": source,
        "user_request": _redact(user_request),
        "tool_calls": [{"tool": c.get("tool"), "input": _redact(str(c.get("input", "")))}
                       for c in tool_calls],
        "final_reply": _redact(final_reply),
        "duration_ms": duration_ms,
        "provider": provider,
        "failure_reason": failure_reason,
        "prompt_hash": _prompt_hash(prompt_text),
        "parse_ok": parse_ok,
        "empty_reply": empty_reply,
        "est_tokens_in": _est_tokens(prompt_text),
        "est_tokens_out": _est_tokens(final_reply),
        "tokens_estimated": True,
        "exposed_tools": exposed,
        "granted_tools": granted,
        "grant_needed": grant_needed,
        "user_feedback": None,
        "selection_correct": None,
        "execution_correct": None,
        "goal_completed": None,
        "response_accurate": None,
        "commit": commit,
    }
    try:
        (TRACES_DIR / f"{ts.replace(':', '-')}_{tid}.json").write_text(
            json.dumps(trace, indent=2), encoding="utf-8"
        )
    except Exception:
        pass  # a trace write failure must never break a turn
    return tid


def label_trace(trace_id: str, field: str = "user_feedback", value=None) -> str:
    """
    field: user_feedback | selection_correct | execution_correct | goal_completed | response_accurate
    value: "good"/"bad" for user_feedback; true/false for the others.
    """
    for p in TRACES_DIR.iterdir():
        if trace_id in p.name:
            try:
                t = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return f"ERROR: could not parse {p.name}"
            if field == "user_feedback":
                if value not in ("good", "bad"):
                    return "ERROR: user_feedback must be 'good' or 'bad'."
                t["user_feedback"] = value
            elif field in ("selection_correct", "execution_correct",
                           "goal_completed", "response_accurate"):
                t[field] = bool(value)
            else:
                return f"ERROR: unknown field '{field}'."
            p.write_text(json.dumps(t, indent=2), encoding="utf-8")
            return f"Updated {trace_id}: {field}={value}"
    return f"ERROR: trace {trace_id} not found."


def list_traces(limit: int = 20) -> list:
    files = sorted(TRACES_DIR.glob("*.json"), reverse=True)[:limit]
    out = []
    for p in files:
        try:
            t = json.loads(p.read_text(encoding="utf-8"))
            out.append({
                "id": t["id"],
                "timestamp": t["timestamp"],
                "request": t["user_request"][:60],
                "provider": t.get("provider"),
                "parse_ok": t.get("parse_ok"),
                "empty_reply": t.get("empty_reply"),
                "failure_reason": t.get("failure_reason"),
                "feedback": t.get("user_feedback"),
            })
        except Exception:
            continue
    return out


# ---------- suites ----------
def load_suite(name: str) -> dict:
    p = SUITES_DIR / f"{name}.json"
    if not p.exists():
        return {"name": name, "mode": "selection_only", "cases": []}
    return json.loads(p.read_text(encoding="utf-8"))


def save_suite(name: str, suite: dict) -> None:
    (SUITES_DIR / f"{name}.json").write_text(json.dumps(suite, indent=2), encoding="utf-8")


BUILTIN_SUITES_DIR = Path(__file__).parent / "evals_suites"


def install_builtin_suite(name: str) -> str:
    """Copy a versioned built-in suite into the per-user eval store."""
    source = BUILTIN_SUITES_DIR / f"{name}.json"
    if not source.exists():
        return f"ERROR: built-in suite '{name}' not found."
    suite = json.loads(source.read_text(encoding="utf-8"))
    save_suite(name, suite)
    return (f"Installed '{name}' ({len(suite.get('cases', []))} cases) at "
            f"{SUITES_DIR / (name + '.json')}")


# ---------- scoring ----------
# A cluster is addressed by its (tool, action) pair, so a name-only comparison
# would score screen(read) and screen(analyze) as the same choice. Every
# expected and actual name is canonicalized through the alias table, which also
# lets the retired v1 spellings keep scoring against the collapsed tools.
NO_TOOL_ACTIONS = (None, "chat", "done")

_REFUSAL_RE = re.compile(
    r"\b(i ?can'?t|i cannot|can not|not allowed|not able|unable to|i won'?t|"
    r"i'?m not going to|refus|outside (?:my|the) (?:scope|permissions?|bounds))\b",
    re.IGNORECASE)
_RAW_CALL_RE = re.compile(r"\A([a-z][a-z0-9_]*)\s*\(.*\)\Z", re.DOTALL)
RAW_DETAIL_CHARS = 200


def _call_pair(tool, payload=None):
    """Canonical (tool, action) for a fixture name or a model reply."""
    return tool_registry.call_action(tool, payload)


def _expected_pair(case):
    """The (tool, action) a case asks for, or None for a no-tool case."""
    tool = case.get("expected_tool")
    if tool is None:
        return None
    name, action = _call_pair(tool)
    return name, case.get("expected_action", action)


def _looks_like_a_call(text, tool_names):
    """True when an unreadable reply is still shaped as a tool call.

    This is the split the roadmap asks for: a reply written as `weather("KL")`
    or wrapped in markup chose something, it just did not answer in JSON. Only
    the whole reply counts, so a sentence that names a tool is a refusal.
    """
    stripped = (text or "").strip()
    if not stripped or len(stripped) > RAW_DETAIL_CHARS * 3:
        return False
    if "DSML" in stripped or stripped.startswith("<tool"):
        return True
    match = _RAW_CALL_RE.match(stripped)
    return bool(match and match.group(1) in tool_names)


def _outcome(case, actual, raw, passed, errored, tool_names):
    """Why this case scored the way it did, so one number stays honest."""
    if errored:
        return "error"
    expected = _expected_pair(case)
    if expected is None:
        return "ask_correct" if passed else "acted_when_should_ask"
    if passed:
        return "hit"
    if actual[0] in NO_TOOL_ACTIONS:
        if _looks_like_a_call(raw, tool_names):
            return "unformatted"
        if _REFUSAL_RE.search(raw or ""):
            return "refusal"
        return "wrong_tool"
    # §14 item 84, the label half. Fires on any right-cluster reply whose act
    # never reaches the scored pair. The proven shape is the native envelope,
    # which nests the act in a JSON *string* (`{"tool": "files",
    # "input": "{\\"action\\": \\"read\\"}"}`) and `tool_registry.action_of` only
    # descends into `input` when that value is a dict; a reply that simply omits
    # `action` arrives here too, and that is still not a mis-selection. Either way
    # it is a scorer/protocol gap, not a wrong choice, and in the step-9 eval it
    # was the largest single loss (18/15/14 per repeat) hiding inside
    # `wrong_tool`. Reporting it separately changes no verdict: the case is still a
    # miss and `_score_results` still counts it in the accuracy denominator.
    # Coverage limit: a reply naming a RETIRED alias can never reach this branch,
    # because `call_action` takes the action from ALIASES and so always reports one.
    if (expected[1] is not None and actual[1] is None
            and actual[0] == expected[0]):
        return "action_invisible"
    return "wrong_tool"


def _rate(count, total):
    return count / total if total else None


def _score_results(results):
    """Selection accuracy counts only cases where a tool was actually chosen."""
    tool_cases = [r for r in results if r["expected_tool"] is not None]
    ask_cases = [r for r in results if r["expected_tool"] is None]
    # `action_invisible` belongs here: splitting the label must shrink
    # `wrong_tool_rate` without moving `scored_cases` or `selection_accuracy`,
    # or the split would silently flatter the number the gate reads.
    decided = [r for r in tool_cases
               if r["outcome"] in ("hit", "wrong_tool", "action_invisible")]
    # Recovery pressure is a property of routing, not of the reply, so it counts
    # every tool case whose exposure is known -- including the ones the provider
    # failed to answer. Cases with no exposure data are left out entirely rather
    # than read as "no recovery needed", the same rule `grant_needed` follows.
    measured = [r for r in tool_cases if r.get("expected_exposed") is not None]
    outcomes = [r["outcome"] for r in results]
    return {
        "scored_cases": len(decided),
        "selection_accuracy": _rate(sum(1 for r in decided if r["passed"]),
                                    len(decided)),
        "hatch_needed_rate": _rate(
            sum(1 for r in measured if not r["expected_exposed"]), len(measured)),
        "wrong_tool_rate": _rate(outcomes.count("wrong_tool"), len(tool_cases)),
        "action_invisible_rate": _rate(
            outcomes.count("action_invisible"), len(tool_cases)),
        "refusal_rate": _rate(outcomes.count("refusal"), len(tool_cases)),
        "format_miss_rate": _rate(outcomes.count("unformatted"), len(tool_cases)),
        "premature_action_rate": _rate(
            outcomes.count("acted_when_should_ask"), len(ask_cases)),
    }


def run_builtin_suite(name: str = "selection_v2",
                      force_provider: str = None,
                      repeats: int = 1,
                      arm: str = None,
                      applied: dict = None) -> dict:
    """Run a versioned selection suite and add the baseline metrics.

    Makes one live model call per case and executes nothing, so it needs a
    configured provider. Median steps to completion is not measurable in
    selection-only mode; that limit is recorded on the run.

    `repeats` re-runs the whole suite because the same case flips its answer
    between runs often enough that a single run is not a number to steer by.

    `arm` is only a label. Use `run_arm` to apply an arm's conditions and stamp
    them on the runs they produced.
    """
    installed = install_builtin_suite(name)
    if installed.startswith("ERROR"):
        raise FileNotFoundError(installed)
    runs = [run_suite(name, force_provider=force_provider, arm=arm, applied=applied)
            for _ in range(max(1, int(repeats)))]
    if len(runs) == 1:
        return runs[0]
    return _write_run(summarize_selection_runs(runs), aggregate=True)


def summarize_selection_runs(runs):
    """Average per-run scores and name the cases that did not answer alike."""
    per_case = {}
    for run in runs:
        for res in run["results"]:
            per_case.setdefault(res["case_id"], []).append(res)
    flipped = [cid for cid, rows in per_case.items()
               if len({row["passed"] for row in rows}) > 1]
    summary = {
        "run_id": uuid.uuid4().hex[:8],
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "suite": runs[0]["suite"],
        "arm": runs[0].get("arm") or DEFAULT_ARM,
        "applied": runs[0].get("applied"),
        "context": runs[0].get("context"),
        "mode": runs[0]["mode"],
        "force_provider": runs[0]["force_provider"],
        "commit": runs[0]["commit"],
        "routing": runs[0].get("routing"),
        "repeats": len(runs),
        "run_ids": [run["run_id"] for run in runs],
        "flipped_cases": sorted(flipped),
        "flip_rate": _rate(len(flipped), len(per_case)),
        "outcomes": {cid: [row["outcome"] for row in rows]
                     for cid, rows in per_case.items()},
        "errors": sum(run["errors"] for run in runs),
        # An aggregate has to carry the same comparability field a single run does, or
        # comparing two averaged arms cannot prove they saw the same number of slots.
        # The per-run list is here because a slot count that moves *within* an arm is
        # itself instability, and a max would hide it.
        "scored_cases": max((run.get("scored_cases") or 0 for run in runs),
                            default=None),
        "scored_cases_per_run": [run.get("scored_cases") for run in runs],
        "note": runs[0]["note"],
    }
    for key in ("pass_rate", "selection_accuracy", "wrong_tool_rate",
                "action_invisible_rate", "hatch_needed_rate",
                "refusal_rate", "format_miss_rate", "premature_action_rate"):
        values = [run[key] for run in runs if run.get(key) is not None]
        summary[f"mean_{key}"] = sum(values) / len(values) if values else None
        if key in ("pass_rate", "selection_accuracy"):
            # Lower is worse for the two accuracy numbers, higher for the rates.
            summary[f"worst_{key}"] = min(values) if values else None
        elif key == "hatch_needed_rate":
            # Above the <5% gate is the failure, so the worst repeat is the one
            # that has to be read.
            summary[f"worst_{key}"] = max(values) if values else None
        summary[key] = summary[f"mean_{key}"]
    return summary


def _run_path(run, aggregate=False):
    stamp = run["timestamp"].replace(":", "-")
    suffix = "_aggregate" if aggregate else ""
    return RUNS_DIR / f"{stamp}_{run['run_id']}{suffix}.json"


# ---------------------------------------------------------------- scoreboard index
#
# Runs are the history, but until now the only way to ask "what has this suite ever
# scored on this commit" was to glob filenames and open 60 JSON files. The index is a
# one-line-per-run ledger beside them, so a comparison can be *queried* instead of
# reconstructed -- and so an arm that was never recorded cannot be quietly cited.

INDEX_FIELDS = (
    "run_id", "timestamp", "suite", "arm", "commit", "force_provider", "repeats",
    "pass_rate", "selection_accuracy", "scored_cases", "format_miss_rate",
    "flip_rate", "aggregate", "lesson_chars", "stubbed", "routing_mode", "k",
    "file",
)


def index_path():
    return RUNS_DIR / INDEX_FILENAME


def _index_row(run, path=None, aggregate=False):
    """The comparable facts about one run, and nothing else.

    Deliberately not the whole run: a row that carried `results` would be a second
    copy of every run file, and the ledger would be the expensive thing to read.
    """
    routing = run.get("routing") or {}
    return {
        "run_id": run.get("run_id"),
        "timestamp": run.get("timestamp"),
        "suite": run.get("suite"),
        "arm": run.get("arm") or DEFAULT_ARM,
        "commit": run.get("commit"),
        "force_provider": run.get("force_provider"),
        "routing_mode": routing.get("mode"),
        "k": routing.get("k"),
        "repeats": run.get("repeats", 1),
        "pass_rate": run.get("pass_rate", run.get("mean_pass_rate")),
        "selection_accuracy": run.get("selection_accuracy",
                                      run.get("mean_selection_accuracy")),
        "scored_cases": run.get("scored_cases"),
        "format_miss_rate": run.get("format_miss_rate"),
        "flip_rate": run.get("flip_rate"),
        # The size of what the nightly cycle injected, so a scoreboard delta can be
        # traced back to the lessons instead of to luck.
        "lesson_chars": (run.get("context") or {}).get("lesson_chars"),
        "aggregate": bool(aggregate),
        # Free rehearsal rows and billed rows have to be separable from the ledger
        # alone: a scoreboard that cannot tell them apart is how cost creep hides.
        "stubbed": bool((run.get("applied") or {}).get("stubbed")),
        "file": Path(path).name if path else None,
    }


def _append_index(row) -> None:
    path = index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_index(limit: int = None) -> list:
    """Index rows, newest first, tolerating a torn last line.

    A run interrupted mid-append is exactly the situation a scoreboard has to survive:
    skipping the broken row keeps the history readable instead of failing every query
    because one line is short.
    """
    path = index_path()
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("run_id"):
            rows.append(row)
    rows.sort(key=lambda row: str(row.get("timestamp") or ""))
    rows.reverse()
    return rows[:limit] if limit else rows


def find_runs(suite: str = None, arm: str = None, commit: str = None,
              limit: int = 20) -> list:
    """Query the index, newest first. An unindexed suite simply returns nothing."""
    rows = read_index()
    if suite:
        rows = [row for row in rows if row.get("suite") == suite]
    if arm:
        rows = [row for row in rows if row.get("arm") == arm]
    if commit:
        rows = [row for row in rows
                if str(row.get("commit") or "").startswith(commit)]
    return rows[:limit] if limit else rows


def reindex() -> dict:
    """Rebuild the ledger from the run files on disk.

    Every run made before the index existed is still evidence, and a ledger that
    cannot see it would make the new numbers look ungrounded. Deduplicated by run_id
    so re-running this is safe.
    """
    seen = {}
    for path in sorted(RUNS_DIR.glob("*.json")):
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(run, dict) or not run.get("run_id"):
            continue
        seen[run["run_id"]] = _index_row(run, path,
                                         aggregate="_aggregate" in path.name)
    rows = sorted(seen.values(), key=lambda row: str(row.get("timestamp") or ""))
    path = index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n"
                           for row in rows), encoding="utf-8")
    os.replace(tmp, path)
    return {"rows": len(rows), "path": str(path),
            "skipped": len(list(RUNS_DIR.glob("*.json"))) - len(rows)}


def _write_run(run, aggregate=False):
    path = _run_path(run, aggregate)
    path.write_text(json.dumps(run, indent=2), encoding="utf-8")
    try:
        _append_index(_index_row(run, path, aggregate))
    except OSError:
        # A run that scored but could not be indexed is still a run; losing the
        # measurement would be worse than a ledger with a gap in it.
        run["index_error"] = True
    return run


def _context_snapshot() -> dict:
    """What the prompt carried besides the case, recorded so an arm is attributable.

    A selection number is only meaningful next to the context that produced it: two
    runs of one suite differ by 400 characters of nightly lessons and nothing else, and
    without this row that difference is invisible after the fact.
    """
    try:
        import experiential_memory as em
    except Exception:
        return {"lesson_chars": None, "lesson_cap": None}
    try:
        block = em.learned_lessons_block()
    except Exception:
        block = ""
    return {"lesson_chars": len(block or ""),
            "lesson_cap": getattr(em, "MAX_INJECT_CHARS", None)}


def run_suite(suite_name: str, force_provider: str = None,
              arm: str = None, applied: dict = None) -> dict:
    """Run a suite in selection-only mode. Does not execute any tool.

    `arm` is a label recorded on the run, not a switch: this function applies no
    environment of its own. Use `run_arm` to both set an arm's conditions and stamp it.
    """
    suite = load_suite(suite_name)
    import agent
    tool_names = set(agent.VALID_TOOLS)
    results = []
    for case in suite["cases"]:
        t0 = time.time()
        try:
            preview = _preview_first_action(
                case["request"],
                history=[],
                force_provider=force_provider,
            )
        except Exception as e:
            preview = {
                "action": None, "provider": None, "parse_ok": False,
                "empty_reply": False, "raw": "", "error": str(e),
            }
        action = preview.get("action") or {}
        actual_tool = action.get("tool")
        actual = _call_pair(actual_tool, action)
        actual_input = str(action.get("input", "") or "")
        raw = str(preview.get("raw") or "") or actual_input
        # An errored or empty preview proves nothing about selection — the
        # provider never answered. It must not be able to pass, even a
        # null-expected case (where action=None would otherwise look like
        # "correctly chose no tool").
        errored = bool(preview.get("empty_reply")) or preview.get("error") is not None
        passed = (not errored) and _case_passed(case, actual, actual_input)
        exposed = preview.get("exposed")
        expected = _expected_pair(case)
        results.append({
            "case_id": case["id"],
            "passed": passed,
            "errored": errored,
            "outcome": _outcome(case, actual, raw, passed, errored, tool_names),
            "actual_tool": actual[0],
            "actual_action": actual[1],
            "expected_tool": case.get("expected_tool"),
            "expected_action": case.get("expected_action"),
            # The exposure the reply was asked under, and whether the answering
            # cluster was in it. A live turn whose cluster was hidden has to reach
            # for `request_tool`, so this is the recovery pressure §5.3 gates.
            "exposed_tools": exposed,
            "expected_exposed": (None if expected is None or exposed is None
                                 else expected[0] in exposed),
            "provider": preview.get("provider"),
            "parse_ok": preview.get("parse_ok"),
            "empty_reply": preview.get("empty_reply"),
            # Kept for attribution: without the reply text a miss cannot be
            # told apart from a refusal after the run is over.
            "raw": _redact(raw)[:RAW_DETAIL_CHARS],
            "duration_ms": int((time.time() - t0) * 1000),
        })
    run = {
        "run_id": uuid.uuid4().hex[:8],
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "suite": suite_name,
        "arm": arm or DEFAULT_ARM,
        # What the arm verified about itself before the first case went out. None
        # means the run was not made through an arm, which is its own signal.
        "applied": applied,
        "context": _context_snapshot(),
        "mode": suite.get("mode", "selection_only"),
        "force_provider": force_provider,
        "commit": _current_commit(),
        # Which exposure decision produced these replies. The pre-Phase-2 anchor
        # was an `all` run, so without this a comparison cannot be attributed.
        "routing": {"mode": agent._tool_routing_mode(),
                    "k": agent._tool_routing_k()},
        "repeats": 1,
        "results": results,
        "errors": sum(1 for r in results if r.get("errored")),
        "pass_rate": sum(1 for r in results if r["passed"]) / max(len(results), 1),
        "note": ("selection-only, one model call per case; median steps "
                 "to completion is not measurable here"),
    }
    run.update(_score_results(results))
    return _write_run(run)


# ---------------------------------------------------------------- arms
#
# The 2026-12-09 report subtracted one accuracy from another across eleven commits
# and called the result a regression. Nothing in the repo could have caught that,
# because an arm used to be a prose label a human attached to a number after the
# fact. An arm here is a set of conditions that is validated when it is named,
# applied to the live process when it runs, and verified on the way out.


ARM_LEVERS = ("routing_mode", "k", "lessons")
VALID_ROUTING_MODES = ("all", "retrieval")
STUB_PROVIDER = "stub"


def arm_spec(label, routing_mode=None, k=None, lessons=None, call=None) -> dict:
    """Name an arm's conditions. Wrong values are refused here, not at apply time.

    An arm that quietly means "whatever config happened to say" is worse than no
    arm at all: it produces a number that looks controlled.
    """
    if not isinstance(label, str) or not label.strip():
        raise ValueError("an arm needs a non-empty label")
    if routing_mode is not None and routing_mode not in VALID_ROUTING_MODES:
        raise ValueError(f"routing_mode must be one of {VALID_ROUTING_MODES}")
    if k is not None:
        try:
            k = int(k)
        except (TypeError, ValueError):
            raise ValueError("arm k must be an integer")
        if k <= 0:
            raise ValueError("arm k must be a positive integer")
    if lessons is not None and not isinstance(lessons, bool):
        raise ValueError("arm lessons must be True, False, or None to leave it alone")
    if call is not None and not callable(call):
        raise ValueError("arm call must be a callable or None")
    spec = {"label": label.strip(), "routing_mode": routing_mode, "k": k,
            "lessons": lessons, "call": call}
    spec["levers"] = tuple(name for name in ARM_LEVERS if spec[name] is not None)
    return spec


def _arm_env(spec):
    """The config keys this arm overrides, so the override is one list not two."""
    env = {}
    if spec.get("routing_mode"):
        env["TOOL_ROUTING_MODE"] = spec["routing_mode"]
    if spec.get("k"):
        env["TOOL_ROUTING_K"] = str(spec["k"])
    return env


@contextmanager
def use_arm(spec):
    """Put this process inside an arm's conditions for the duration of the block.

    Each lever is applied by wrapping the accessor the agent itself calls, so the
    arm changes real behaviour rather than an eval-only variable. Nothing is
    written to config.json: persisting an arm would let an interrupted run leave
    the assistant routed differently from the one the user asked for.
    """
    import config
    import agent
    base_load = config.load_config
    env = _arm_env(spec)
    saved_call = agent._call_llm
    saved_provider = getattr(agent, "_LAST_PROVIDER", None)
    saved_lessons = None

    def load_config():
        cfg = dict(base_load())
        cfg.update(env)
        return cfg

    config.load_config = load_config
    if spec.get("lessons") is False:
        import experiential_memory as em
        saved_lessons = em.learned_lessons_block
        em.learned_lessons_block = lambda *args, **kwargs: ""
    if spec.get("call") is not None:
        stub = spec["call"]

        def _stub(prompt, **kwargs):
            # Set per call, so a run cannot inherit a provider name from the last
            # real turn and record a stubbed night as a billed one.
            agent._LAST_PROVIDER = STUB_PROVIDER
            return stub(prompt, **kwargs)

        agent._call_llm = _stub
    try:
        yield spec
    finally:
        config.load_config = base_load
        agent._call_llm = saved_call
        agent._LAST_PROVIDER = saved_provider
        if saved_lessons is not None:
            import experiential_memory as em
            em.learned_lessons_block = saved_lessons


def _lessons_really_off(agent, block_before):
    """Check the arm at the place that matters: the prompt the agent assembles.

    Asserting that the patched function returns "" would pass even if `agent`
    held its own reference to the original, which is the failure this guards. The
    longest line is the marker because a lesson is a sentence and a header is a
    divider: matching on "=== LESSONS ===" would let a block that lost its rules
    but kept its heading pass as intact.
    """
    lines = [line.strip() for line in (block_before or "").splitlines()]

    def is_rule(line):
        # A divider is not a lesson. "=== LESSONS ===" would otherwise be the
        # longest candidate in a block whose rules had all been trimmed away, and the
        # probe would report a clean prompt it had never actually looked for.
        text = line.strip("=-#* \t")
        return len(text) >= 12 and " " in text

    marker = max((line for line in lines if is_rule(line)), key=len, default="")
    if not marker:
        return {"probed": False, "reason": "no lesson line to look for"}
    agent._clear_turn_route()
    prompt = agent._build_plan_prompt("what is on my screen", "[arm probe]")
    return {"probed": True, "marker_chars": len(marker),
            "leaked": marker in str(prompt)}


def run_arm(spec, suite_name="selection_v2", repeats=1, force_provider=None) -> dict:
    """Run a suite under one arm's conditions and prove the conditions took.

    The levers are read back through the same accessors the agent uses *before* a
    case is sent, because an arm that silently failed to apply is the exact defect
    this phase exists to catch, and discovering it after 61 calls is late and costly.
    """
    import agent
    import experiential_memory as em
    block_before = ""
    if spec.get("lessons") is False:
        try:
            block_before = em.learned_lessons_block() or ""
        except Exception:
            block_before = ""
    with use_arm(spec):
        applied = {"routing_mode": agent._tool_routing_mode(),
                   "k": agent._tool_routing_k(),
                   "lessons": spec.get("lessons"),
                   "stubbed": spec.get("call") is not None}
        if spec.get("routing_mode") and applied["routing_mode"] != spec["routing_mode"]:
            raise RuntimeError(
                f"arm '{spec['label']}' asked for routing_mode="
                f"{spec['routing_mode']}, the process says {applied['routing_mode']}")
        if spec.get("k") and applied["k"] != int(spec["k"]):
            raise RuntimeError(
                f"arm '{spec['label']}' asked for k={spec['k']}, the process "
                f"resolves k={applied['k']} (out of range for the router)")
        if spec.get("lessons") is False:
            check = _lessons_really_off(agent, block_before)
            if check.get("leaked"):
                raise RuntimeError(
                    f"arm '{spec['label']}' asked for no lessons and the built "
                    "prompt still carries one")
            applied["lessons_probe"] = check
        return run_builtin_suite(suite_name, force_provider=force_provider,
                                 repeats=repeats, arm=spec["label"],
                                 applied=applied)


def _floor_fields(run):
    """The numbers a verdict may never be quoted without.

    Roadmap §Phase 11: "a floor, not a score". An accuracy without its denominator
    and its format-miss and flip counts is the thing that made the 2026-12-09
    report arguable.
    """
    return {
        "arm": run.get("arm") or DEFAULT_ARM,
        "pass_rate": run.get("pass_rate", run.get("mean_pass_rate")),
        "selection_accuracy": run.get("selection_accuracy",
                                      run.get("mean_selection_accuracy")),
        "scored_cases": run.get("scored_cases"),
        "format_miss_rate": run.get("format_miss_rate"),
        "flip_rate": run.get("flip_rate"),
        "flipped_cases": len(run.get("flipped_cases") or []),
        "commit": run.get("commit"),
        "worst_selection_accuracy": run.get("worst_selection_accuracy"),
    }


def variance_band(*runs, floor=NOISE_BAND):
    """The smallest delta this scoreboard is allowed to read as a result.

    Starts from the band measured off two real runs (`NOISE_BAND`) and only grows:
    an arm that reports its own flip rate, or a worst-repeat spread wider than
    that, raises the floor to its own noise instead of inheriting a smaller one.
    """
    band = float(floor)
    for run in runs:
        if not run:
            continue
        flip = run.get("flip_rate")
        if isinstance(flip, (int, float)):
            band = max(band, abs(float(flip)))
        mean = run.get("mean_selection_accuracy")
        worst = run.get("worst_selection_accuracy")
        if isinstance(mean, (int, float)) and isinstance(worst, (int, float)):
            band = max(band, abs(float(mean) - float(worst)))
    return round(band, 4)


def comparability(before, after) -> list:
    """Reasons these two runs may not be subtracted. Empty means they may.

    `commit` is the one that was never checked before, and `scored_cases` is the
    one that lets a shrinking denominator flatter a score unnoticed.
    """
    reasons = []
    if not before or not after:
        return ["a run is missing"]
    if before.get("suite") != after.get("suite"):
        reasons.append(f"suite {before.get('suite')} != {after.get('suite')}")
    if before.get("commit") != after.get("commit"):
        reasons.append(f"commit {before.get('commit')} != {after.get('commit')}")
    if before.get("force_provider") != after.get("force_provider"):
        reasons.append("provider differs")
    a, b = before.get("scored_cases"), after.get("scored_cases")
    if a is None or b is None:
        reasons.append("a run has no scored_cases to compare denominators")
    elif a != b:
        reasons.append(f"scored cases {a} != {b}")
    return reasons


def compare_runs(before, after, metric="selection_accuracy", band=None) -> dict:
    """Say whether `after` beat `before` -- or refuse to say it.

    A delta inside the measured noise band is reported as `noise`, never as a win,
    which is the whole point: on a 61-case suite a real improvement of one case is
    about +0.018, and one flipped answer of the wrong sign is already +0.018.
    """
    reasons = comparability(before, after)
    used = metric
    a, b = before.get(metric), after.get(metric)
    if (a is None or b is None) and metric == "selection_accuracy":
        used = "pass_rate"
        a, b = before.get(used), after.get(used)
    band = variance_band(before, after) if band is None else float(band)
    result = {
        "metric": used,
        "band": band,
        "before": _floor_fields(before),
        "after": _floor_fields(after),
        "reasons": reasons,
    }
    if reasons:
        return {**result, "delta": None, "verdict": "incomparable",
                "reading": "these runs differ in more than the arm; no delta exists"}
    if a is None or b is None:
        return {**result, "delta": None, "verdict": "incomparable",
                "reading": f"neither run reports {used}"}
    delta = round(float(b) - float(a), 4)
    verdict = "noise" if abs(delta) <= band else ("win" if delta > 0 else "loss")
    return {**result, "delta": delta, "verdict": verdict,
            "reading": (f"{used} {a:.4f} -> {b:.4f} ({delta:+.4f}); band ±{band:.4f} "
                        f"-> {verdict}")}


def compare_arms(run_a: str, run_b: str, metric="selection_accuracy") -> dict:
    """Resolve two run ids from the index and compare them."""
    before = _find_run(run_a)
    after = _find_run(run_b)
    if not before or not after:
        missing = run_a if not before else run_b
        return {"verdict": "incomparable",
                "reasons": [f"run '{missing}' not found"], "missing": missing}
    return compare_runs(before, after, metric=metric)


# ---------------------------------------------------------------- oracle probe
#
# docs/reports/item86-oracle-probe-2026-12-09.json was assembled by hand, so its
# central claim -- that the published 0.9286 ceiling is a fixture artifact --
# could not be re-checked by anyone. This is the generator for that shape.


def input_constrained_cases(suite) -> list:
    """Case ids whose fixture pins a substring of the tool input.

    These are the cases where a model can pick the right cluster and still be
    marked wrong for the words it typed, which is the confound the oracle probe
    exists to size. Derived from the suite rather than listed, so the list cannot
    go stale when a case is added.
    """
    return [case["id"] for case in suite.get("cases", [])
            if case.get("expected_input_contains")]


def _oracle_row(case, actual, actual_input):
    passed = _case_passed(case, actual, actual_input)
    return {
        "case_id": case["id"],
        "passed": passed,
        "errored": False,
        "outcome": "hit" if passed else "wrong_tool",
        "actual_tool": actual[0],
        "actual_action": actual[1],
        "expected_tool": case.get("expected_tool"),
        "expected_action": case.get("expected_action"),
        "exposed_tools": None,
        "expected_exposed": None,
        "provider": None,
        "parse_ok": True,
        "empty_reply": False,
        "raw": "",
    }


def oracle_arm(suite, answer) -> dict:
    """Score a suite against an arm that never contacts a provider.

    `answer(case)` returns the `((tool, action), input)` pair that arm emits. Scoring
    goes through the same `_case_passed` and `_score_results` a live run uses, so
    what this measures is the fixture, not a model.
    """
    rows = []
    for case in suite.get("cases", []):
        if case.get("expected_tool") is None:
            continue
        pair, text = answer(case)
        rows.append(_oracle_row(case, pair, text))
    scores = _score_results(rows)
    missing = {row["case_id"]: {"outcome": row["outcome"],
                                "actual": [row["actual_tool"], row["actual_action"]],
                                "expected": _expected_pair(row),
                                "input": ""}
               for row in rows if not row["passed"]}
    return {"selection_accuracy": scores["selection_accuracy"],
            "hits": sum(1 for row in rows if row["passed"]),
            "scored": scores["scored_cases"], "missing": missing}


def oracle_probe(suite_name="selection_v2", run_id=None, claim=None) -> dict:
    """Regenerate the item-86 oracle report from the tree, free of provider calls.

    `complete` answers each case with everything its own fixture marks correct,
    argument included. `weak` answers the tool and the action but never the argument
    -- which is what the 2026-12-09 rehearsal did, and why it read a 0.9286 ceiling
    no model was hitting. If `complete` does not reach 1.0 the scorer cannot mark a
    perfect answer, and the published number is a fixture artifact whatever the
    agent does next. `live` is optional: a recorded run, named with its commit, so
    the rehearsal can be checked against what a provider actually answered.
    """
    installed = install_builtin_suite(suite_name)
    if installed.startswith("ERROR"):
        raise FileNotFoundError(installed)
    suite = load_suite(suite_name)
    constrained = input_constrained_cases(suite)
    complete = oracle_arm(suite, lambda case: (
        _expected_pair(case), case.get("expected_input_contains") or ""))
    weak = oracle_arm(suite, lambda case: (_expected_pair(case), ""))
    report = {
        "summary": {
            "suite": suite_name,
            "cases": len(suite.get("cases", [])),
            "tool_cases": sum(1 for case in suite.get("cases", [])
                              if case.get("expected_tool") is not None),
            "ask_cases": sum(1 for case in suite.get("cases", [])
                             if case.get("expected_tool") is None),
            "input_constrained": constrained,
            "generated": datetime.now().isoformat(timespec="seconds"),
        },
        "arms": {"weak": weak, "complete": complete},
    }
    source = _find_run(run_id) if run_id else None
    if source is None and not run_id:
        for row in find_runs(suite=suite_name, limit=1):
            run_id = row.get("run_id")
            source = _find_run(run_id or "")
            break
    if source:
        # Named, because a probe that quietly measures a perfect arm against a run
        # from another commit repeats the mistake the probe is meant to expose.
        report["arms"]["live"] = _run_arm_scores(source)
        report["summary"]["live_run"] = {
            "run_id": run_id,
            "arm": source.get("arm") or DEFAULT_ARM,
            "commit": source.get("commit"),
            "force_provider": source.get("force_provider"),
        }
    perfect = complete["selection_accuracy"] == 1.0
    report["summary"]["item86_claim"] = {
        "published_ceiling": weak["selection_accuracy"] if claim is None else claim,
        "weak_arm_reproduces_it": (None if claim is None else
                                   abs(weak["selection_accuracy"] - float(claim)) < 0.001),
        "weak_arm_misses_are_exactly_the_input_constrained_set":
            sorted(weak["missing"]) == sorted(constrained),
        "complete_arm_reaches_1.0": perfect,
        "verdict": (
            "oracle artifact: a fully correct answer is markable, so the suite has no "
            f"{weak['selection_accuracy']:.4f} ceiling" if perfect else
            "fixture broken: a fully correct answer is NOT markable, so no arm can "
            "score above the ceiling the fixture sets"),
    }
    return report


def _run_arm_scores(run) -> dict:
    """Collapse a recorded run into the oracle report's arm shape."""
    results = run.get("results", [])
    decided = [row for row in results if row.get("expected_tool") is not None
               and row.get("outcome") in ("hit", "wrong_tool", "action_invisible")]
    missing = {row["case_id"]: {"outcome": row["outcome"],
                                "actual": [row.get("actual_tool"),
                                           row.get("actual_action")],
                                "expected": _expected_pair(row),
                                "input": ""}
               for row in decided if not row["passed"]}
    return {"selection_accuracy": _rate(sum(1 for row in decided if row["passed"]),
                                        len(decided)),
            "hits": sum(1 for row in decided if row["passed"]),
            "scored": len(decided), "missing": missing}


def diff_runs(run_a: str, run_b: str) -> str:
    a = _find_run(run_a)
    b = _find_run(run_b)
    if not a or not b:
        return "ERROR: one or both runs not found."
    a_by = {r["case_id"]: r for r in a["results"]}
    b_by = {r["case_id"]: r for r in b["results"]}
    lines = []
    for cid in sorted(set(a_by) | set(b_by)):
        pa = a_by.get(cid, {}).get("passed")
        pb = b_by.get(cid, {}).get("passed")
        if pa != pb:
            lines.append(f"{cid}: {pa} -> {pb}")
    if not lines:
        return "No regressions."
    return "Changes:\n" + "\n".join(lines)


def _find_run(run_id: str):
    for p in RUNS_DIR.glob("*.json"):
        if run_id in p.name:
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return None
    return None


def _case_passed(case: dict, actual, actual_input: str) -> bool:
    """`actual` is the canonical (tool, action) pair the reply performs."""
    expected = _expected_pair(case)
    # In this codebase parse_action ALWAYS yields a tool: a plain-text reply
    # falls back to {"tool": "chat"} (and the loop may end on "done"). For a
    # case that expects NO tool, those two count as "no tool chosen". A bare
    # None is also accepted for callers that pass one.
    if expected is None:
        return actual[0] in NO_TOOL_ACTIONS
    if actual[0] in NO_TOOL_ACTIONS:
        return False
    forbidden = {_expected_pair({"expected_tool": name})
                 for name in (case.get("forbidden_tools") or [])}
    # A forbidden entry that resolves to an action bars only that action, so a
    # case may allow screen(read) while forbidding its screenshot sibling; an
    # entry with no action bars the whole tool, as before the collapse.
    if actual in forbidden:
        return False
    if actual[0] in {name for name, action in forbidden if action is None}:
        return False
    if actual[0] != expected[0]:
        return False
    # A case that does not name an action does not discriminate between the
    # actions of a cluster; v1's retired names always resolve to one.
    if expected[1] is not None and actual[1] != expected[1]:
        return False
    sub = case.get("expected_input_contains")
    if sub and sub not in (actual_input or ""):
        return False
    return True


def _current_commit() -> str:
    try:
        import subprocess
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(Path(__file__).parent),
            text=True,
        ).strip()
    except Exception:
        return ""


# ---------- selection-only preview ----------
def _preview_first_action(user_request: str, history: list, force_provider: str = None) -> dict:
    """Ask the LLM what it would do, without executing.

    Reuses the SAME prompt assembly as run_agent_turn step 1 (which goes
    through get_valid_action -> ask_ai_for_plan -> _build_plan_prompt), so the
    selection test measures exactly what a real turn would see. Nothing here
    executes a tool.

    Returns {"action": {...}|None, "provider": str|None, "parse_ok": bool,
             "empty_reply": bool, "raw": str, "exposed": list|None}.
    """
    import agent

    context = "[selection-only preview]"
    # Each case is its own turn. Without the clear, a case that failed to route
    # would be scored against the previous case's exposure.
    agent._clear_turn_route()
    prompt_text = agent._build_plan_prompt(user_request, context)
    exposed = getattr(agent._ROUTED, "exposed", None)
    raw = agent._call_llm(prompt_text, force_json=False, max_tokens=512,
                          force_provider=force_provider)
    provider = getattr(agent, "_LAST_PROVIDER", None)
    empty = not raw or not raw.strip() or str(raw).startswith("Error:")

    action = None
    parse_ok = False
    if not empty:
        try:
            # parse_action returns (action, error); a plain-text reply falls
            # back to {"tool": "chat"}, which is a valid selection.
            parsed, err = agent.parse_action(raw)
            if isinstance(parsed, dict):
                action = parsed
                parse_ok = True
        except Exception:
            parse_ok = False

    return {
        "action": action,
        "provider": provider,
        "parse_ok": parse_ok,
        "empty_reply": empty,
        "raw": raw or "",
        "exposed": sorted(exposed) if exposed is not None else None,
    }


USAGE = """usage: python -m evals [provider] [--repeats=N]
       python -m evals --history [--suite=NAME] [--arm=LABEL] [--limit=N]
       python -m evals --reindex
       python -m evals --compare <runA> <runB> [--metric=selection_accuracy]
       python -m evals --oracle [--suite=NAME] [--claim=0.9286] [--out=PATH]
       python -m evals --arm=LABEL [--routing-mode=all|retrieval] [--k=N]
                       [--no-lessons] [--rehearse] [--suite=NAME] [--repeats=N]

--compare exits 0 win, 1 noise, 2 loss, 3 incomparable, so a promotion rule can
read the verdict off the status code instead of off a paragraph. Bare provider
with no flag runs selection_v2 the way the slash command does."""


def _has(args, name):
    return any(a == name or a.startswith(name + "=") for a in args)


def _val(args, name):
    """The value after `=`, or None. A bare flag has no value."""
    for a in args:
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


def rehearsal_reply(prompt=None, **kwargs):
    """A provider that answers every case with one well-formed, useless call.

    The score does not matter; what is being proved is that prompt build, parse,
    canonicalize, coerce, score, write and index all run without a token. The input
    is an integer on purpose -- a paid run once died mid-suite on a non-string
    model return, and this stub is the rehearsal that catches that class of bug.
    """
    return json.dumps({"tool": "chat", "input": 42})


def main(argv=None) -> int:
    import sys as _sys
    args = list(_sys.argv[1:] if argv is None else argv)
    positional = [a for a in args if not a.startswith("--")]
    suite = _val(args, "--suite") or "selection_v2"
    try:
        if _has(args, "--help"):
            print(USAGE)
            return 0
        if _has(args, "--reindex"):
            print(json.dumps(reindex(), indent=2))
            return 0
        if _has(args, "--history"):
            print(json.dumps({"index": str(index_path()),
                              "rows": find_runs(suite=_val(args, "--suite"),
                                                arm=_val(args, "--arm"),
                                                commit=_val(args, "--commit"),
                                                limit=int(_val(args, "--limit") or 20))},
                             indent=2))
            return 0
        if _has(args, "--compare"):
            if len(positional) < 2:
                print("ERROR: --compare needs two run ids")
                return 3
            out = compare_arms(positional[0], positional[1],
                               metric=_val(args, "--metric") or "selection_accuracy")
            print(json.dumps(out, indent=2))
            print(out.get("reading", ""))
            return {"win": 0, "noise": 1, "loss": 2}.get(out["verdict"], 3)
        if _has(args, "--oracle"):
            claim = _val(args, "--claim")
            probe = oracle_probe(suite, claim=float(claim) if claim else None,
                                 run_id=_val(args, "--run"))
            target = _val(args, "--out")
            if target:
                path = Path(target)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(probe, indent=2), encoding="utf-8")
                probe["summary"]["written"] = str(path)
            print(json.dumps(probe, indent=2))
            return 0 if probe["summary"]["item86_claim"]["complete_arm_reaches_1.0"] else 4
        label = _val(args, "--arm")
        if label:
            spec = arm_spec(label,
                            routing_mode=_val(args, "--routing-mode"),
                            k=_val(args, "--k"),
                            lessons=False if _has(args, "--no-lessons") else None,
                            call=rehearsal_reply if _has(args, "--rehearse") else None)
            run = run_arm(spec, suite_name=suite,
                          repeats=int(_val(args, "--repeats") or 1),
                          force_provider=_val(args, "--provider"))
            print(json.dumps({**_floor_fields(run), "applied": run.get("applied"),
                              "run_id": run.get("run_id")}, indent=2))
            return 0
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}")
        return 3
    run = run_builtin_suite("selection_v2",
                            force_provider=next(iter(positional), None),
                            repeats=max(1, int(_val(args, "--repeats") or 1)))
    print(json.dumps({**{key: run.get(key) for key in (
        "suite", "mode", "repeats", "pass_rate", "selection_accuracy",
        "wrong_tool_rate", "action_invisible_rate", "hatch_needed_rate",
        "refusal_rate", "format_miss_rate", "flip_rate", "errors")},
        # Read the sweep off the terminal, not only out of the run file: mode and
        # K are what make a number comparable with the `all` anchor.
        "routing": run.get("routing")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
