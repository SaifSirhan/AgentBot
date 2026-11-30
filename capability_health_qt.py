"""Qt presentation and worker-thread refresh for passive capability health."""
from __future__ import annotations

import html
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QPushButton

import capability_health


class CapabilityHealthIndicator(QPushButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("capabilityHealth")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Passive capability diagnostics. Click to refresh.")
        self._report = None
        self._set_tone("#8FA0B0")
        self.setText("CAPABILITIES // CHECKING")

    def _set_tone(self, color):
        self.setStyleSheet(
            f"QPushButton#capabilityHealth {{ background: transparent; "
            f"color: {color}; border: 1px solid {color}; border-radius: 8px; "
            f"padding: 4px 9px; font-family: 'Cascadia Mono', 'Consolas', "
            f"monospace; font-size: 9px; font-weight: bold; }}"
            f"QPushButton#capabilityHealth:hover {{ background: #1E2632; }}")

    def set_report(self, report):
        self._report = report
        overall = report.overall
        non_healthy = sum(
            check.state is not capability_health.HealthState.HEALTHY
            for check in report.checks)
        if overall is capability_health.HealthState.UNAVAILABLE:
            self.setText("CAPABILITIES // UNAVAILABLE")
            self._set_tone("#FF6B81")
        elif overall is capability_health.HealthState.DEGRADED:
            self.setText(f"CAPABILITIES // DEGRADED ({non_healthy})")
            self._set_tone("#FFC857")
        else:
            self.setText("CAPABILITIES // HEALTHY")
            self._set_tone("#00E5FF")

        lines = [
            f"<b>Capability health: {overall.value.upper()}</b>",
            f"Checked: {html.escape(str(report.checked_at))}",
        ]
        for group in sorted({check.group for check in report.checks}):
            lines.append(f"<b>{html.escape(group)}</b>")
            for check in report.checks:
                if check.group != group:
                    continue
                lines.append(
                    f"[{check.state.value.upper()}] {html.escape(check.label)}: "
                    f"{html.escape(check.reason)}")
                if check.state is not capability_health.HealthState.HEALTHY:
                    lines.append(
                        f"Safe action: {html.escape(check.safe_action)}")
        self.setToolTip("<br>".join(lines))


class CapabilityHealthWorker(QObject):
    ready = Signal(object)
    finished = Signal(object)

    def __init__(self, collector):
        super().__init__()
        self._collector = collector

    def run(self):
        try:
            report = self._collector()
        except Exception:
            report = capability_health.build_report([
                capability_health.HealthCheck(
                    id="diagnostics", label="Capability diagnostics",
                    group="Diagnostics",
                    state=capability_health.HealthState.UNAVAILABLE,
                    reason="Health diagnostics could not be collected.",
                    safe_action="Restart Kestrel after checking the installation, "
                                "then refresh.",
                    critical=True),
            ])
        self.ready.emit(report)
        self.finished.emit(self)


class CapabilityHealthRefresh(QObject):
    def __init__(self, indicator, collector):
        super().__init__(indicator)
        self._indicator = indicator
        self._collector = collector
        self._worker = None
        self._workers = []
        self._pending = False
        self._closed = False

    def request(self):
        if self._closed:
            return
        if self._worker is not None:
            self._pending = True
            return
        self._pending = False
        self._start_worker()

    def _start_worker(self):
        worker = CapabilityHealthWorker(self._collector)
        worker.ready.connect(self._apply_report, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._forget_worker, Qt.ConnectionType.QueuedConnection)
        self._worker = worker
        self._workers.append(worker)
        thread = threading.Thread(
            target=worker.run, name="capability-health", daemon=True)
        thread.start()

    def _apply_report(self, report):
        if self._closed:
            return
        self._worker = None
        self._indicator.set_report(report)
        if self._pending:
            self._pending = False
            self._start_worker()

    def _forget_worker(self, worker):
        if worker in self._workers:
            self._workers.remove(worker)

    def close(self):
        self._closed = True
        self._pending = False
