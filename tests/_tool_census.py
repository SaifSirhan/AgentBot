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


def agent_sites():
    """`file:line` for every `ToolSpec(` call in agent.py."""
    tree = ast.parse(AGENT_PY.read_text(encoding="utf-8"))
    return [
        f"agent.py:{node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "ToolSpec"
    ]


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
    """Every declaration, in one list, whatever file it lives in."""
    return agent_sites() + file_sites()
