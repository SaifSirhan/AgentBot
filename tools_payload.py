"""Per-turn tool payload measurement (roadmap Phase 0, deliverable A).

Builds the exact `tools` array the turn loop sends, using production
`build_specs` and the registry's own descriptions, then writes a baseline JSON
so later phases can diff against it. Nothing here reimplements the sizing
logic: a number that disagrees with production would be worse than no number.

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

REPORT_DIR = Path(__file__).resolve().parent / "docs" / "reports"


def _specs_for(names):
    return native_tools.build_specs(
        sorted(set(names) - {"chat", "done"}),
        agent.TOOL_REGISTRY, agent._router_tool_description)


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
    return {
        "tool_count": len(rows),
        "total_chars": total,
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
                   "est tokens = chars / 4",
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
        print(f"{name}: {data['tool_count']} tools, "
              f"{data['total_chars']} chars (~{data['est_tokens_chars_div_4']} tokens)")
    print("\nTop 15 by serialized size (default turn):")
    for index, row in enumerate(report["scenarios"]["default"]["tools"][:15], 1):
        print(f"{index:>2}. {row['name']:<28} {row['chars']:>6}")
    print(f"\nbaseline: {path}")
    return path


if __name__ == "__main__":
    main()
