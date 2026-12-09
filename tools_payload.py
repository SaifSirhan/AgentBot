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


def main():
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
