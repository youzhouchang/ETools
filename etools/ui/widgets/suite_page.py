"""Project suites of saved Lua scripts. Execution is shared with MCP test_plan."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from etools.core import script_store
from etools.core.bench_plan import prepare, validate_bench
from etools.core.mcp_server import ToolError
from etools.i18n import tr
from etools.ui.styles import get_theme
from etools.ui.widgets.bench import export, label, tree


def action(key, callback, *, accent=False):
    button = QPushButton(label(key))
    if accent:
        button.setObjectName("accent")
    button.clicked.connect(callback)
    return button


def toolbar(layout, *widgets):
    line = QHBoxLayout()
    line.setSpacing(6)
    for widget in widgets:
        if widget is None:
            line.addStretch()
        else:
            line.addWidget(widget)
    layout.addLayout(line)


def note(text=""):
    widget = QLabel(text)
    widget.setWordWrap(True)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName("hint")
    return widget


class SuitePage(QWidget):
    def __init__(self, dialog):
        super().__init__()
        self.dialog = dialog
        self.center = dialog.center
        self.runner = self.center.window.mcp_service.plans
        layout = QVBoxLayout(self)
        self.name = QComboBox()
        self.name.setEditable(True)
        self.name.setInsertPolicy(QComboBox.NoInsert)
        self.name.lineEdit().setMaxLength(64)
        self.name.lineEdit().setPlaceholderText(label("suite_name"))
        self.name.setMinimumWidth(170)
        self.name.activated.connect(self.load)
        self.name.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.repeat = QSpinBox()
        self.repeat.setRange(1, 1000)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 60)
        self.timeout.setValue(10)
        self.timeout.setSuffix(" s")
        self.fast = QCheckBox(label("fast"))
        toolbar(
            layout,
            self.name,
            action("save_suite", self.save_suite),
            action("delete", self.delete),
            None,
            QLabel(label("repeat")),
            self.repeat,
            QLabel(label("timeout")),
            self.timeout,
            self.fast,
        )
        self.script = QComboBox()
        self.script.setMinimumWidth(175)
        self.script.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.add = action("add_case", self.add_case)
        self.run = action("run_plan", self.start, accent=True)
        self.stop = action("stop", self.stop_job)
        toolbar(
            layout,
            self.script,
            self.add,
            action("move_up", lambda: self.move(-1)),
            action("move_down", lambda: self.move(1)),
            action("remove", self.remove),
            action("clear_cases", self.clear_cases),
            None,
            self.run,
            self.stop,
        )
        self.cases = QTableWidget(0, 3)
        self.cases.setHorizontalHeaderLabels([tr("tool.script"), label("case"), label("expect")])
        self.cases.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.cases.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.cases.setSelectionMode(QAbstractItemView.SingleSelection)
        self.cases.setAlternatingRowColors(True)
        self.cases.setShowGrid(False)
        self.cases.horizontalHeader().setDefaultAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        layout.addWidget(self.cases, 2)
        layout.addWidget(note(label("suite_tip")))
        self.status = note()
        self.status.setObjectName("benchSummary")
        self.status.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.csv = action("export", self.export_csv)
        self.json = action("json", self.export_json)
        toolbar(layout, self.status, self.csv, self.json)
        self.headers = [
            "#",
            label("case"),
            label("state"),
            label("checks"),
            label("elapsed"),
            label("detail"),
        ]
        self.log = tree(self.headers)
        for i, width in enumerate((48, 180, 94, 100, 98)):
            self.log.setColumnWidth(i, width)
        self.log.itemActivated.connect(self.locate)
        layout.addWidget(self.log, 3)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_state)
        self.timer.setInterval(250)
        self.runner.changed.connect(self.render)
        self.job_id = None
        self.reset()
        self.render()

    def reset(self):
        self.name.clear()
        self.name.addItems(sorted(self.center.suites))
        self.cases.setRowCount(0)
        self.load()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        previous = self.script.currentText()
        self.script.clear()
        self.script.addItems(script_store.list_scripts())
        self.script.setCurrentText(previous)
        self.update_state()
        self.timer.start()

    def hideEvent(self, event):  # noqa: N802
        self.timer.stop()
        super().hideEvent(event)

    def update_state(self):
        self.add.setEnabled(bool(self.script.currentText()) and self.cases.rowCount() < 32)
        self.run.setEnabled(
            bool(self.cases.rowCount())
            and not self.runner.service.running
            and self.dialog.capture.offline is None
        )
        self.stop.setEnabled(self.runner.service.plan is not None)

    def load(self, *_):
        config = self.center.suites.get(self.name.currentText(), {})
        self.cases.setRowCount(0)
        for case in config.get("cases", ()):
            self.add_case(case=case)
        self.timeout.setValue(config.get("timeout_s", 10))
        self.repeat.setValue(config.get("repeat", 1))
        self.fast.setChecked(config.get("fail_fast", False))
        self.update_state()

    def add_case(self, checked=False, *, case=None):
        i = self.cases.rowCount()
        if i >= 32:
            return
        case = case or {"name": self.script.currentText()}
        self.cases.insertRow(i)
        for j, field in enumerate(("name", "label", "expect")):
            value = case.get(field, case["name"] if field == "label" else "")
            item = QTableWidgetItem(value)
            if j == 0:
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.cases.setItem(i, j, item)
        self.cases.selectRow(i)
        self.update_state()

    def move(self, delta):
        current = self.cases.currentRow()
        target = current + delta
        if current < 0 or not 0 <= target < self.cases.rowCount():
            return
        for col in range(3):
            item = self.cases.takeItem(current, col)
            self.cases.setItem(current, col, self.cases.takeItem(target, col))
            self.cases.setItem(target, col, item)
        self.cases.selectRow(target)

    def remove(self):
        if self.cases.currentRow() >= 0:
            self.cases.removeRow(self.cases.currentRow())
        self.update_state()

    def clear_cases(self):
        self.cases.setRowCount(0)
        self.update_state()

    def config(self):
        return dict(
            cases=[
                dict(
                    zip(
                        ("name", "label", "expect"),
                        (self.cases.item(i, j).text() for j in range(3)),
                        strict=True,
                    )
                )
                for i in range(self.cases.rowCount())
            ],
            repeat=self.repeat.value(),
            timeout_s=self.timeout.value(),
            fail_fast=self.fast.isChecked(),
        )

    def save_suite(self):
        name = self.name.currentText().strip()
        if not name:
            self.status.setText(label("suite_name"))
            return
        suites = {**self.center.suites, name: self.config()}
        try:
            validate_bench({"suites": suites})
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.center.suites = suites
        if self.name.findText(name) < 0:
            self.name.addItem(name)
        self.name.setCurrentIndex(self.name.findText(name))
        self.status.setText(tr("bench.saved_suite", name=name))

    def delete(self):
        name = self.name.currentText()
        if (
            name in self.center.suites
            and QMessageBox.question(self, label("suites"), tr("bench.delete_suite", name=name))
            == QMessageBox.Yes
        ):
            del self.center.suites[name]
            self.reset()

    def start(self):
        if self.dialog.capture.offline is not None:
            return
        try:
            plan = self.config()
            self.runner.start(plan, prepare(plan), name=self.name.currentText().strip())
        except (ToolError, RuntimeError, ValueError, OSError) as exc:
            self.status.setText(str(exc)[:300])

    def stop_job(self):
        if self.runner.service.plan is self.runner.job and self.runner.job:
            self.runner.service.stop()

    def render(self):
        report = self.runner.report
        rows = report.get("rows", [])
        self.csv.setEnabled(bool(rows))
        self.json.setEnabled(bool(report) and report["state"] != "running")
        self.update_state()
        if self.job_id != report.get("job_id"):
            self.log.clear()
            self.job_id = report.get("job_id")
        if not report:
            self.status.setText(label("suite_empty"))
            return
        for row in rows[self.log.topLevelItemCount() :]:
            checks = row["checks"]
            item = QTreeWidgetItem(
                self.log,
                [
                    str(row["index"]),
                    row["label"],
                    label("pass" if row["ok"] else "fail"),
                    f"{checks['total'] - checks['failed']}/{checks['total']}",
                    f"{row['duration_ms']:.2f}",
                    row["message"] or row["output"],
                ],
            )
            theme = get_theme()
            item.setForeground(2, QColor(theme.success if row["ok"] else theme.danger))
            item.setToolTip(5, row["message"] + "\n" + row["output"])
            item.setData(0, Qt.UserRole, (row["after_seq"], row["through_seq"]))
            self.log.scrollToBottom()
        passed = sum(r["ok"] for r in rows)
        tone = (
            "error"
            if report.get("error") or passed < len(rows)
            else "ok"
            if report.get("ok")
            else ""
        )
        if self.status.property("tone") != tone:
            self.status.setProperty("tone", tone)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
        text = tr(
            "bench.plan_stats",
            state=label("plan_" + report["state"]),
            n=len(rows),
            total=report["planned"],
            passed=passed,
            failed=len(rows) - passed,
        )
        if report.get("p95_run_ms") is not None:
            text += f"    P95 {report['p95_run_ms']:.2f} ms"
        self.status.setText(text + "  " + report.get("error", "")[:128])

    def locate(self, item, column):
        after, through = item.data(0, Qt.UserRole)
        events = self.center.timeline.events
        match = next((e for e in events if after < e.seq <= through), None)
        if match and self.dialog.capture.offline is None:
            self.dialog.locate(match.seq)
        else:
            self.status.setText(label("no_traffic"))

    def export_csv(self):
        export(
            self,
            [*self.headers, "after_seq", "through_seq"],
            [
                [
                    *(self.log.topLevelItem(i).text(j) for j in range(6)),
                    *map(str, self.log.topLevelItem(i).data(0, Qt.UserRole)),
                ]
                for i in range(self.log.topLevelItemCount())
            ],
        )

    def export_json(self):
        report = self.runner.report
        file, _ = QFileDialog.getSaveFileName(self, label("json"), "suite.json", "JSON (*.json)")
        if file:
            try:
                Path(file).write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except OSError as exc:
                QMessageBox.warning(self, label("json"), str(exc))
