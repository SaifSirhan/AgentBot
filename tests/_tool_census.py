"""Where tool rows are declared, counted from source instead of from memory.

Phase 5a split the catalog in two places: most rows are still `ToolSpec(...)`
calls inside agent.py, and a migrated tool declares a module-level `TOOL` dict in
`tools/`. A census that reads only agent.py starts under-counting the moment a
tool moves file, which is exactly the mistake a refactor is most likely to make
silently. The count these helpers produce is the sum of both.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_PY = ROOT / "agent.py"
TOOLS_DIR = ROOT / "tools"

# Tool rows that are declared in source but deliberately absent from the registry
# until something grants them. Phase 5b's `mcp` row is the only one: an external
# server list is not a capability the model may assume, so the row appears only in
# a turn that asked for a tool by name. Counting it with the live rows would make
# every cluster's declaration number depend on a tool that is not there.
ON_DEMAND = frozenset({"mcp"})


def agent_sites(*, include_on_demand=False):
    """`file:line` for every `ToolSpec(` call in agent.py.

    A call whose `name=` is a literal in `ON_DEMAND` is skipped unless asked for,
    because it declares a row that registration has not accepted yet.
    """
    tree = ast.parse(AGENT_PY.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "ToolSpec"):
            continue
        if not include_on_demand:
            declared = next((keyword.value.value for keyword in node.keywords
                             if keyword.arg == "name"
                             and isinstance(keyword.value, ast.Constant)
                             and isinstance(keyword.value.value, str)), None)
            if declared in ON_DEMAND:
                continue
        found.append(f"agent.py:{node.lineno}")
    return found


def on_demand_sites():
    """The declared-but-unregistered sites, so a suite can pin what they are."""
    live = set(agent_sites())
    return [site for site in agent_sites(include_on_demand=True) if site not in live]


def file_sites():
    """Path for every tool file that declares a module-level `TOOL` dict.

    Files starting with an underscore are templates, not tools, which is the
    same rule `plugin_loader.discover` applies.
    """
    found = []
    for path in sorted(TOOLS_DIR.glob("*.py")):
        if path.name.startswith("_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if (isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name)
                            and target.id == "TOOL"
                            for target in node.targets)
                    and isinstance(node.value, ast.Dict)):
                found.append(str(path.relative_to(ROOT)).replace("\\", "/"))
                break
    return found


def sites():
    """Every declaration backing a live row, in one list, whatever file it is in."""
    return agent_sites() + file_sites()
