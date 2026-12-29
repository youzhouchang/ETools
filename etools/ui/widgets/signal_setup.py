"""One calibration per signal, reused by plots and value cards."""

from __future__ import annotations

import math
from dataclasses import replace

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit

from etools.core.dashboard import DashWidget
from etools.i18n import tr


def defaults(key):
    spec = DashWidget(row_span=10, col_span=4, bind=key, title=key.rsplit(".", 1)[-1])
    if key.endswith(".payload.response.status.supply_mv"):
        spec.scale = 0.001
        spec.unit = "V"
        spec.decimals = 3
    elif key.endswith(".payload.response.status.ntc_centi_c"):
        spec.scale = 0.01
        spec.unit = "°C"
        spec.decimals = 2
    elif key.endswith(".payload.response.status.uptime_ms"):
        spec.scale = 0.001
        spec.unit = "s"
        spec.decimals = 3
    return spec


class SignalSetup(QDialog):
    def __init__(self, parent, spec):
        super().__init__(parent)
        self.setWindowTitle(tr("bench.values"))
        self.setMinimumWidth(445)
        self.spec = replace(spec)
        layout = QFormLayout(self)
        layout.addRow(QLabel(spec.bind))
        self.inputs = {}
        for key in (
            "name",
            "unit",
            "scale",
            "offset",
            "crit_low",
            "warn_low",
            "warn_high",
            "crit_high",
        ):
            attr = "title" if key == "name" else key
            value = getattr(spec, attr)
            edit = QLineEdit("" if value is None else str(value))
            self.inputs[attr] = edit
            layout.addRow(tr("dash." + key), edit)
        self.tip = QLabel(tr("dash.scale_tip"))
        self.tip.setWordWrap(True)
        layout.addRow(self.tip)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.apply)
        box.rejected.connect(self.reject)
        layout.addRow(box)

    def apply(self):
        limits = []
        try:
            for key, edit in self.inputs.items():
                value = edit.text().strip()
                if key not in ("unit", "title"):
                    if not value and key not in ("scale", "offset"):
                        value = None
                    else:
                        value = float(value)
                        if not math.isfinite(value):
                            raise ValueError
                        if key not in ("scale", "offset"):
                            limits.append(value)
                setattr(self.spec, key, value)
            if any(x >= y for x, y in zip(limits, limits[1:], strict=False)):
                raise ValueError
        except ValueError:
            self.tip.setText(tr("bench.levels"))
            return
        self.accept()
