"""
Selection-only evaluation harness for AgentBot.

Records every agent turn as a structured trace. Runs suites in selection-only
mode: the LLM is asked what tool it would call, the parsed action is compared
against the expected tool, and nothing is executed.

Not an LLM-facing tool. Exposed via GUI slash commands only.
"""
from __future__ import annotations
import hashlib, json, re, time, uuid
from datetime import datetime
from pathlib import Path

import config as _cfg
import tool_registry

EVALS_DIR = Path(_cfg.memory_path("evals"))
TRACES_DIR = EVALS_DIR / "traces"
SUITES_DIR = EVALS_DIR / "suites"
RUNS_DIR = EVALS_DIR / "runs"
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
                      repeats: int = 1) -> dict:
    """Run a versioned selection suite and add the baseline metrics.

    Makes one live model call per case and executes nothing, so it needs a
    configured provider. Median steps to completion is not measurable in
    selection-only mode; that limit is recorded on the run.

    `repeats` re-runs the whole suite because the same case flips its answer
    between runs often enough that a single run is not a number to steer by.
    """
    installed = install_builtin_suite(name)
    if installed.startswith("ERROR"):
        raise FileNotFoundError(installed)
    runs = [run_suite(name, force_provider=force_provider)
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


def _write_run(run, aggregate=False):
    _run_path(run, aggregate).write_text(json.dumps(run, indent=2),
                                         encoding="utf-8")
    return run


def run_suite(suite_name: str, force_provider: str = None) -> dict:
    """Run a suite in selection-only mode. Does not execute any tool."""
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


if __name__ == "__main__":
    import sys as _sys
    _args = list(_sys.argv[1:])
    _provider = next((a for a in _args if not a.startswith("--")), None)
    _repeats = next((int(a.split("=", 1)[1]) for a in _args
                     if a.startswith("--repeats=")), 1)
    _run = run_builtin_suite("selection_v2", force_provider=_provider,
                             repeats=max(1, _repeats))
    print(json.dumps({**{key: _run.get(key) for key in (
        "suite", "mode", "repeats", "pass_rate", "selection_accuracy",
        "wrong_tool_rate", "action_invisible_rate", "hatch_needed_rate",
        "refusal_rate", "format_miss_rate", "flip_rate", "errors")},
        # Read the sweep off the terminal, not only out of the run file: mode and
        # K are what make a number comparable with the `all` anchor.
        "routing": _run.get("routing")}, indent=2))
