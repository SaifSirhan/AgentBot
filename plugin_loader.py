"""Tool-per-file discovery: a tool is a file, and a bad file is not an outage.

A tool file in `tools/` declares two module-level names — `TOOL`, the fields
`tool_registry.ToolSpec` takes, and `handle(inp)`, the dispatcher — and needs no
edit to agent.py to exist. agent.py calls `discover()` once, after it has
declared its own rows, so an inline tool and a file tool differ only in where
they are written.

The contract that makes this safe is that `discover` never raises. A tool file
that throws on import, forgot its handler, or reuses a name is logged and
skipped, and every other file still loads: the cost of one bad tool is that one
tool, not a Kestrel that will not boot. Skipping is loud for exactly that
reason — a silently missing tool reads to the model as a capability that was
never shipped.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from tool_registry import ToolSpec

TOOLS_DIR = Path(__file__).resolve().parent / "tools"

# Loaded by path, not by package, so discovery does not depend on the working
# directory or on `tools/` being importable. The prefix keeps a tool file out of
# the plain-name namespace where a same-named dependency would collide.
_MODULE_PREFIX = "kestrel_tool_"


def _log(message):
    print(f"[tools] {message}", flush=True)


def _import(stem, path):
    """Execute one tool file, returning (module, reason)."""
    name = _MODULE_PREFIX + stem
    cached = sys.modules.get(name)
    if cached is not None and getattr(cached, "__file__", None) == str(path):
        return cached, ""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None, "cannot be loaded as a module"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 -- any file may be broken
        sys.modules.pop(name, None)
        return None, f"{type(exc).__name__}: {exc}"
    return module, ""


def _skip(report, failures, stem, path, reason):
    failures.append((stem, reason))
    report(f"skipped {path.name}: {reason}")


def _why_skipped(registry, decl, handler):
    """Why this file cannot become a row, or "" when it can."""
    if not isinstance(decl, dict):
        return "declares no TOOL dict"
    name = decl.get("name")
    if not name:
        return "declares a TOOL dict with no name"
    if not callable(handler):
        return f"tool '{name}' declares no callable handle"
    if name in registry:
        return f"name collision with the already-registered '{name}'"
    return ""


def discover(registry, directory=None, log=None, host=None):
    """Register every valid tool file in `directory` into `registry`.

    Returns [(file stem, reason)] for each file that was skipped. Files starting
    with an underscore are never tools, which is how `tools/_template.py` can sit
    beside real tools without being imported at boot.

    `host` is the caller's own namespace, passed as `globals()`. A tool that
    needs agent.py's helpers reads them off `HOST` rather than importing agent,
    which would both be circular at boot and wrong under the suites that exec
    agent.py under a private name: `globals()` is the running copy either way.
    """
    report = log or _log
    directory = Path(directory or TOOLS_DIR)
    failures = []
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        stem = path.stem
        module, reason = _import(stem, path)
        if module is None:
            _skip(report, failures, stem, path, reason)
            continue
        decl = getattr(module, "TOOL", None)
        handler = getattr(module, "handle", None)
        reason = _why_skipped(registry, decl, handler)
        if reason:
            _skip(report, failures, stem, path, reason)
            continue
        if host is not None:
            module.HOST = host
        try:
            registry.register(ToolSpec(**decl, func=handler))
        except (TypeError, ValueError) as exc:
            # ToolSpec.__post_init__ owns what a declaration must contain; its
            # message already names the field, so it travels verbatim.
            _skip(report, failures, stem, path, str(exc))
    return failures
