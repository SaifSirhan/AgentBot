"""Passive, sanitized capability-health aggregation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

import audit_tools
import config


class HealthState(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class HealthCheck:
    id: str
    label: str
    group: str
    state: HealthState
    reason: str
    safe_action: str
    critical: bool = False

    def __post_init__(self):
        object.__setattr__(self, "state", HealthState(self.state))


@dataclass(frozen=True)
class HealthReport:
    checks: tuple[HealthCheck, ...]
    checked_at: str

    @property
    def overall(self):
        if any(check.critical and check.state is HealthState.UNAVAILABLE
               for check in self.checks):
            return HealthState.UNAVAILABLE
        if any(check.state is not HealthState.HEALTHY for check in self.checks):
            return HealthState.DEGRADED
        return HealthState.HEALTHY

    @property
    def counts(self):
        counts = {state: 0 for state in HealthState}
        for check in self.checks:
            counts[check.state] += 1
        return counts


def build_report(checks, checked_at=None):
    stamp = checked_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    return HealthReport(tuple(checks), stamp)


def format_report(report):
    lines = [
        f"Capability health: {report.overall.value.upper()}",
        f"Checked: {report.checked_at}",
    ]
    groups = sorted({check.group for check in report.checks})
    for group in groups:
        counts = {state: 0 for state in HealthState}
        for check in report.checks:
            if check.group == group:
                counts[check.state] += 1
        lines.append(
            f"{group}: {counts[HealthState.HEALTHY]} healthy, "
            f"{counts[HealthState.DEGRADED]} degraded, "
            f"{counts[HealthState.UNAVAILABLE]} unavailable")

    problems = [check for check in report.checks
                if check.state is not HealthState.HEALTHY]
    if problems:
        for check in problems:
            lines.append(
                f"- [{check.state.value.upper()}] {check.label}: "
                f"{check.reason} Safe action: {check.safe_action}")
    else:
        lines.append("All checked capabilities are healthy.")
    return "\n".join(lines)


def dependency_check(name, available, critical=False):
    if available:
        return HealthCheck(
            id=f"dependency:{name}", label=name, group="Dependencies",
            state=HealthState.HEALTHY,
            reason="Dependency is available.",
            safe_action="No action needed.", critical=critical)
    return HealthCheck(
        id=f"dependency:{name}", label=name, group="Dependencies",
        state=HealthState.UNAVAILABLE,
        reason=f"Optional dependency '{name}' is not available."
        if not critical else f"Required dependency '{name}' is not available.",
        safe_action="Install or repair the dependency in Kestrel's Python "
                    "environment, then refresh.",
        critical=critical)


_PROVIDER_REASONS = {
    "missing_credential": (
        "Provider credential is not configured.",
        "Add the provider credential in Settings, then refresh."),
    "auth": (
        "Provider rejected the configured credential.",
        "Check the provider credential in Settings, then refresh."),
    "not_found": (
        "Provider endpoint or model was not found.",
        "Check the provider configuration, then refresh."),
    "rate_limit": (
        "Provider is cooling down after a rate limit.",
        "Wait for the cooldown to finish, then refresh."),
    "billing": (
        "Provider is cooling down after a billing or quota error.",
        "Check the provider account quota or billing, then refresh."),
    "forbidden": (
        "Provider access is temporarily forbidden.",
        "Check provider access and account status, then refresh."),
    "server": (
        "Provider reported a temporary server error.",
        "Wait for the provider to recover, then refresh."),
    "timeout": (
        "The last provider request timed out.",
        "Check the network connection, then refresh."),
    "connection": (
        "The last provider connection failed; live reachability was not probed.",
        "Check the network connection or VPN, then refresh."),
    "ready": (
        "Provider is configured with no recorded failure.",
        "No action needed."),
    "dead": (
        "Provider is marked unavailable.",
        "Check the provider configuration and account, then refresh."),
    "unknown": (
        "Provider reported an unclassified failure.",
        "Check the provider configuration, then refresh."),
}


def provider_check(snapshot):
    state = HealthState(snapshot.get("state", "unavailable"))
    reason_code = snapshot.get("reason_code") or "unknown"
    reason, action = _PROVIDER_REASONS.get(
        reason_code, _PROVIDER_REASONS["unknown"])
    cooldown = snapshot.get("cooldown_seconds")
    if state is HealthState.DEGRADED and isinstance(cooldown, int) and cooldown > 0:
        reason += f" Cooldown: {cooldown}s."
    return HealthCheck(
        id=f"provider:{snapshot.get('name', 'unknown')}",
        label=str(snapshot.get("name", "Provider")),
        group="Provider", state=state, reason=reason, safe_action=action,
        critical=True)


def _config_check(diagnostic):
    category = diagnostic.get("category", "read_error")
    if category == "missing":
        reason = "No config file; defaults are in use."
    elif category == "ok":
        reason = "Configuration file is valid."
    elif category == "json_syntax":
        reason = (
            "Configuration file is malformed JSON at line "
            f"{diagnostic.get('line')}, column {diagnostic.get('column')}.")
    elif category == "wrong_root":
        reason = "Configuration root must be a JSON object."
    elif category == "permission":
        reason = "Configuration file could not be read."
    elif category == "decoding":
        reason = "Configuration file is not valid UTF-8."
    else:
        reason = "Configuration file could not be read."
    return HealthCheck(
        id="config", label="Configuration", group="Config",
        state=HealthState(diagnostic.get("status", "degraded")),
        reason=reason,
        safe_action="No action needed." if category in {"missing", "ok"}
        else "Open Settings and correct the configuration file, then refresh.",
        critical=False)


def _storage_check(diagnostic):
    category = diagnostic.get("category", "inaccessible")
    reasons = {
        "ok": "AgentMemory is accessible.",
        "missing": "AgentMemory directory does not exist yet.",
        "not_directory": "AgentMemory path is not a directory.",
        "inaccessible": "AgentMemory directory is not accessible.",
        "invalid_path": "AgentMemory path is invalid.",
    }
    return HealthCheck(
        id="storage", label="AgentMemory", group="Storage",
        state=HealthState(diagnostic.get("status", "unavailable")),
        reason=reasons.get(category, reasons["inaccessible"]),
        safe_action="No action needed." if category == "ok"
        else "Choose or restore a writable AgentMemory location in Settings, "
             "then refresh.",
        critical=category != "missing")


def _tool_checks(agent_module):
    try:
        results = audit_tools.audit_wiring_all(agent_module)
    except Exception:
        return [HealthCheck(
            id="tools", label="Tool wiring", group="Tools",
            state=HealthState.DEGRADED,
            reason="Tool wiring could not be inspected.",
            safe_action="Restart Kestrel after checking the installation, "
                        "then refresh.", critical=False)]

    broken = [(name, status, detail)
              for name, status, detail in results if status != "OK"]
    checks = [HealthCheck(
        id="tools", label="Tool wiring", group="Tools",
        state=HealthState.DEGRADED if broken else HealthState.HEALTHY,
        reason=(f"{len(broken)} tools need attention."
                if broken else f"All {len(results)} tools are wired."),
        safe_action="Review the listed tools, then refresh." if broken
        else "No action needed.",
        critical=False)]
    for name, status, _detail in broken:
        if status == "UNVERIFIED":
            reason = "Implementation is not loaded; wiring was not verified."
            action = "Refresh after the tool has been loaded by normal use."
        else:
            reason = ("Implementation is missing or not callable."
                      if status == "MISSING" else "Tool probe failed.")
            action = "Repair the tool wiring or dependency, then refresh."
        checks.append(HealthCheck(
            id=f"tool:{name}", label=name, group="Tools",
            state=HealthState.UNAVAILABLE if status == "MISSING"
            else HealthState.DEGRADED,
            reason=reason,
            safe_action=action,
            critical=False))
    return checks


def collect_health(agent_module=None, service_checks=(), config_path=None,
                   memory_dir=None):
    checks = []
    try:
        checks.append(_config_check(config.inspect_config(config_path)))
    except Exception:
        checks.append(HealthCheck(
            id="config", label="Configuration", group="Config",
            state=HealthState.DEGRADED,
            reason="Configuration diagnostics could not be collected.",
            safe_action="Check the configuration file, then refresh.",
            critical=False))
    try:
        checks.append(_storage_check(config.inspect_storage(
            memory_dir=memory_dir, config_path=config_path)))
    except Exception:
        checks.append(HealthCheck(
            id="storage", label="AgentMemory", group="Storage",
            state=HealthState.UNAVAILABLE,
            reason="Storage diagnostics could not be collected.",
            safe_action="Choose a writable AgentMemory location, then refresh.",
            critical=True))

    if agent_module is not None:
        checks.extend(_tool_checks(agent_module))
        try:
            snapshots = agent_module.provider_health_snapshot()
        except Exception:
            snapshots = [{
                "name": "Provider", "state": "degraded",
                "reason_code": "unknown", "credential_present": False,
            }]
        checks.extend(provider_check(snapshot) for snapshot in snapshots)

    checks.extend(service_checks)
    return build_report(checks)
