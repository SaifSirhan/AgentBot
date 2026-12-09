"""Per-turn tool payload measurement (roadmap Phase 0, deliverable A).

Builds the exact `tools` array the turn loop sends, through production
`agent._native_tool_array`, then writes a baseline JSON so later phases can diff
against it. Nothing here reimplements the sizing logic: a number that disagrees
with production would be worse than no number.

Run: python tools_payload.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import agent
import autonomous_loop
import native_tools
from tool_registry import Budget

REPORT_DIR = Path(__file__).resolve().parent / "docs" / "reports"

# Ruling A: these are prompt protocol, not catalog rows. They ride in the array,
# so the payload gate counts their chars, and they stay out of the row ceiling.
PROTOCOL_ROWS = frozenset({agent.REQUEST_TOOL, "finish"})


def _specs_for(names):
    return agent._native_tool_array(names)


def _default_names():
    return set(agent._available_tool_names())


def _group_names():
    previous = agent.GROUP_MODE
    agent.GROUP_MODE = True
    try:
        return set(agent._available_tool_names())
    finally:
        agent.GROUP_MODE = previous


def _autonomous_names():
    # The loop's next move gets the turn allowlist plus its control tools and
    # the `finish` signal (agent._autonomous_native_reply). Offline the routed
    # allowlist is the full catalog, which is the default scenario.
    names = set(agent._available_tool_names())
    names |= set(autonomous_loop.CONTROL_TOOLS)
    names.add("finish")
    return names


def _autonomous_specs(names):
    return [agent._AUTONOMOUS_FINISH
            if spec["function"]["name"] == "finish" else spec
            for spec in _specs_for(names)]


def _serialize(spec):
    return json.dumps(spec, ensure_ascii=False)


def _measure(specs):
    rows = [{"name": spec["function"]["name"], "chars": len(_serialize(spec))}
            for spec in specs]
    rows.sort(key=lambda row: (-row["chars"], row["name"]))
    total = sum(row["chars"] for row in rows)
    protocol = [row for row in rows if row["name"] in PROTOCOL_ROWS]
    protocol_chars = sum(row["chars"] for row in protocol)
    return {
        "tool_count": len(rows),
        "catalog_rows": len(rows) - len(protocol),
        "protocol_rows": len(protocol),
        "total_chars": total,
        "catalog_chars": total - protocol_chars,
        "protocol_chars": protocol_chars,
        "est_tokens_chars_div_4": (total + 3) // 4,
        "tools": rows,
    }


def _commit():
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(Path(__file__).parent), text=True).strip()
    except Exception:
        return ""


def build_report():
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": _commit(),
        "interpreter": sys.version.split()[0],
        "counter": "chars = len(json.dumps(spec, ensure_ascii=False)); "
                   "est tokens = chars / 4; the array is built by production's "
                   "_native_tool_array, so it carries the protocol rows named "
                   "in PROTOCOL_ROWS",
        "scenarios": {
            "default": _measure(_specs_for(_default_names())),
            "group_chat": _measure(_specs_for(_group_names())),
            "autonomous_loop": _measure(_autonomous_specs(_autonomous_names())),
        },
    }


# The hard count the self-check measures against. Eight is Mark-L's calibration
# point (roadmap §6.1), and it is the number their argument rests on, so a self-check
# at this K answers "does the core floor hold where they claim it matters".
SELF_CHECK_MAX_TOOLS = 8


def self_check():
    """Real numbers for the live payload, measured with no key and no call.

    The array here is the array a turn sends: same names, same registry, same
    builder. One name set is used for every figure below; pricing the `chat` and
    `done` prose rows that the payload excludes is how a self-check comes out
    with a shorter total than the array it claims to measure.
    """
    names = sorted(set(_default_names()) - {"chat", "done"})
    specs = _specs_for(names)
    decls = native_tools.price_decls(
        names, agent.TOOL_REGISTRY, agent._router_tool_description)
    # Rows that carry declaration metadata into the request would let a `tier`
    # decide what the model sees twice: once here and once in the provider's
    # schema, which accepts neither key.
    rows_with_meta = sum(
        1 for spec in specs
        if "brief" in spec or "tier" in spec
        or "brief" in spec["function"] or "tier" in spec["function"])
    brief_projection = sum(
        min(decl.chars, decl.brief_chars)
        if decl.brief_chars is not None else decl.chars
        for decl in decls)
    # `core` is counted over the shipped array, not over the protected names:
    # the floor a self-check reports has to be the floor a turn loses tools to.
    core = {decl.name for decl in decls if decl.tier == "core"}
    limits = agent._tool_budget()
    hard = native_tools.build_specs(
        names, agent.TOOL_REGISTRY, agent._router_tool_description,
        budget=Budget(max_tools=SELF_CHECK_MAX_TOOLS))
    return {
        "rows": len(specs),
        "chars": native_tools.payload_size(specs),
        "configured": None if limits is None else {
            "max_tools": limits.max_tools, "max_chars": limits.max_chars},
        "briefable_rows": sum(1 for decl in decls
                              if decl.brief_chars is not None),
        "brief_projection_chars": brief_projection,
        "rows_with_meta": rows_with_meta,
        "budget_check": {
            "max_tools": SELF_CHECK_MAX_TOOLS,
            "specs": hard,
            "chars": native_tools.payload_size(hard),
            "core_rows": len(core),
            "core_survivors": len(core & {
                spec["function"]["name"] for spec in hard}),
        },
    }


def print_self_check(report):
    """Render the measurement. Deliberately nothing but numbers and one verdict."""
    saved = report["chars"] - report["brief_projection_chars"]
    check = report["budget_check"]
    floor = "holds" if check["core_survivors"] == check["core_rows"] else "BROKE"
    print(f"rows shipped: {report['rows']}")
    print(f"payload_size: {report['chars']} chars "
          f"(~{(report['chars'] + 3) // 4} tokens)")
    print(f"budget configured: {report['configured'] or 'none — every row ships full'}")
    if report["briefable_rows"]:
        print(f"briefable rows: {report['briefable_rows']} — all brief would ship "
              f"{report['brief_projection_chars']} chars (-{saved})")
    else:
        print("briefable rows: 0 — no live tool declares a brief, so compaction "
              "saves nothing yet")
    print(f"metadata leak: {report['rows_with_meta']} rows carry brief/tier")
    print(f"at max_tools={check['max_tools']}: {len(check['specs'])} rows, "
          f"{check['chars']} chars; core floor {check['core_survivors']}/"
          f"{check['core_rows']} {floor}")


def main(argv=None):
    if "--self-check" in list(argv if argv is not None else sys.argv[1:]):
        report = self_check()
        print_self_check(report)
        return report
    report = build_report()
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f"tool-payload-{date.today().isoformat()}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    for name, data in report["scenarios"].items():
        print(f"{name}: {data['catalog_rows']} catalog rows + "
              f"{data['protocol_rows']} protocol, {data['total_chars']} chars "
              f"(~{data['est_tokens_chars_div_4']} tokens)")
    print("\nTop 15 by serialized size (default turn):")
    for index, row in enumerate(report["scenarios"]["default"]["tools"][:15], 1):
        print(f"{index:>2}. {row['name']:<28} {row['chars']:>6}")
    print(f"\nbaseline: {path}")
    return path


if __name__ == "__main__":
    main()
