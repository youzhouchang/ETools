"""Probe connection panel — loads probe_panel.ui."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QWidget,
)

from etools.config import get_config
from etools.core.models import (
    CONNECT_MODES,
    DEFAULT_FREQUENCY_KHZ,
    RESET_TYPES,
    WIRE_PROTOCOLS,
    ProbeInfo,
    TargetInfo,
)
from etools.core.targets import list_target_choices
from etools.i18n import tr
from etools.logger import get_logger
from etools.ui.icons import set_button_icon
from etools.ui.persist import request_save
from etools.ui.ui_loader import embed_form

log = get_logger("ui.probe")


class ProbePanel(QFrame):
    """Left column: probe list + target settings + connect/disconnect toggle."""

    connect_requested = Signal(object, object)  # ProbeInfo, TargetInfo
    disconnect_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ProbePanelHost")
        self.setStyleSheet("QFrame#ProbePanelHost { border: none; background: transparent; }")
        self._probes: list[ProbeInfo] = []
        self._connected = False
        self._connecting = False
        self._form = embed_form(self, "probe_panel")
        self._form.setObjectName("panel")
        self._bind()
        self.bound_uid = str(get_config().extra.get("bound_probe_uid") or "")
        self.pin_probe = QCheckBox(tr("usb.probe"))
        self.pin_probe.setChecked(bool(self.bound_uid))
        self.pin_probe.setEnabled(bool(self.bound_uid))
        self.pin_probe.setToolTip(self.bound_uid)
        self._form.layout().insertWidget(2, self.pin_probe)
        self.pin_probe.toggled.connect(self._pin_changed)
        self.missing_pack = QPushButton()
        self.missing_pack.setObjectName("accent")
        self.missing_pack.hide()
        self._form.layout().insertWidget(3, self.missing_pack)
        self._populate()
        self._wire()
        self.target_combo.editTextChanged.connect(self.check_support)
        self.check_support()

    def _bind(self) -> None:
        f = self._form
        self.probe_combo: QComboBox = f.findChild(QComboBox, "probeCombo")
        self.target_combo: QComboBox = f.findChild(QComboBox, "targetCombo")
        self.mode_combo: QComboBox = f.findChild(QComboBox, "modeCombo")
        self.protocol_combo: QComboBox = f.findChild(QComboBox, "protocolCombo")
        self.freq_spin: QSpinBox = f.findChild(QSpinBox, "freqSpin")
        self.reset_combo: QComboBox = f.findChild(QComboBox, "resetCombo")
        self.connect_btn: QPushButton = f.findChild(QPushButton, "connectBtn")
        self.status_label: QLabel = f.findChild(QLabel, "statusLabel")
        self.detail_label: QLabel = f.findChild(QLabel, "detailLabel")
        missing = [
            n
            for n, w in [
                ("probeCombo", self.probe_combo),
                ("targetCombo", self.target_combo),
                ("modeCombo", self.mode_combo),
                ("protocolCombo", self.protocol_combo),
                ("freqSpin", self.freq_spin),
                ("resetCombo", self.reset_combo),
                ("connectBtn", self.connect_btn),
                ("statusLabel", self.status_label),
                ("detailLabel", self.detail_label),
            ]
            if w is None
        ]
        if missing:
            raise RuntimeError(f"probe_panel.ui missing widgets: {missing}")

    def _populate(self) -> None:
        self.probe_combo.addItem(tr("probe.detecting"))
        self.probe_combo.setEnabled(False)
        self.connect_btn.setEnabled(False)
        for name, label in list_target_choices():
            self.target_combo.addItem(label, name)
        # Editable + substring completer so large chip catalogs stay searchable.
        self.target_combo.setEditable(True)
        self.target_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        completer = self.target_combo.completer()
        if completer is not None:
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCompletionMode(completer.CompletionMode.PopupCompletion)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.target_combo.setCurrentIndex(0)
        self.restore_target(get_config().default_target)
        for value, label in CONNECT_MODES:
            self.mode_combo.addItem(label, value)
        for value, label in WIRE_PROTOCOLS:
            self.protocol_combo.addItem(label, value)
        for value, label in RESET_TYPES:
            self.reset_combo.addItem(label, value)

        cfg = get_config()
        mode = (cfg.default_connect_mode or "halt").lower()
        idx = self.mode_combo.findData(mode)
        if idx >= 0:
            self.mode_combo.setCurrentIndex(idx)
        extra = cfg.extra or {}
        proto = str(extra.get("wire_protocol", "swd")).lower()
        idx = self.protocol_combo.findData(proto)
        if idx >= 0:
            self.protocol_combo.setCurrentIndex(idx)
        reset = str(extra.get("reset_type", "default")).lower()
        idx = self.reset_combo.findData(reset)
        if idx >= 0:
            self.reset_combo.setCurrentIndex(idx)
        freq_khz = int(extra.get("frequency_khz", DEFAULT_FREQUENCY_KHZ) or 0)
        if freq_khz <= 0:
            freq_khz = DEFAULT_FREQUENCY_KHZ
        self.freq_spin.setValue(
            max(self.freq_spin.minimum(), min(freq_khz, self.freq_spin.maximum()))
        )

        self.connect_btn.setObjectName("accent")
        self.status_label.setObjectName("statusWarn")
        self.detail_label.setObjectName("hint")
        self.connect_btn.setFixedHeight(30)
        set_button_icon(self.connect_btn, "connect", 16)
        self.retranslate()

        from etools.ui.styles import apply_combo_style, get_theme

        # Fixed-width combos: fill panel but never grow with long text
        combos = (
            self.probe_combo,
            self.target_combo,
            self.mode_combo,
            self.protocol_combo,
            self.reset_combo,
        )
        for combo in combos:
            combo.setFixedHeight(28)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            # Match the serial form: fill the column, and let long names elide
            # instead of forcing a width that the sidebar then clips.
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(1)
            combo.setMinimumWidth(0)
            combo.setMaxVisibleItems(12)
            combo.view().setTextElideMode(Qt.TextElideMode.ElideMiddle)
            apply_combo_style(combo, get_theme(get_config().theme))

        self.probe_combo.setFixedHeight(28)
        self.target_combo.setFixedHeight(28)
        self.mode_combo.setFixedHeight(28)
        self.protocol_combo.setFixedHeight(28)
        self.reset_combo.setFixedHeight(28)
        self.freq_spin.setFixedHeight(28)
        self.freq_spin.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.freq_spin.setMinimumWidth(0)

    def _pin_changed(self, checked: bool) -> None:
        uid = getattr(self.probe_combo.currentData(), "unique_id", "")
        if checked and (not uid or self.probe_ids().count(uid) != 1):
            self.pin_probe.setChecked(False)
            return
        self.bound_uid = uid if checked else ""
        get_config().extra["bound_probe_uid"] = self.bound_uid
        request_save()
        self.set_probes(self._probes)

    def _update_pin(self) -> None:
        if self._connecting:
            return
        uid = getattr(self.probe_combo.currentData(), "unique_id", "")
        unique = bool(uid and self.probe_ids().count(uid) == 1)
        self.pin_probe.setEnabled(not self._connected and bool(self.bound_uid or unique))
        self.pin_probe.setToolTip(self.bound_uid or uid)
        self.probe_combo.setEnabled(
            not self._connected and bool(self._probes) and not self.bound_uid
        )
        if not self._connected and self.bound_uid:
            matched = unique and uid == self.bound_uid
            self.connect_btn.setEnabled(matched)
            if not matched:
                self.detail_label.setText(tr("usb.wait", identity=self.bound_uid))
        elif not self._connected:
            ambiguous = len(self._probes) > 1 and not unique
            self.connect_btn.setEnabled(bool(self._probes) and not ambiguous)
            if ambiguous:
                self.detail_label.setText(tr("usb.changed"))
            elif self.detail_label.text() == tr("usb.changed"):
                self.detail_label.clear()

    def retranslate(self) -> None:
        self.check_support()
        self.pin_probe.setText(tr("usb.probe"))
        for combo, items, key in (
            (self.protocol_combo, WIRE_PROTOCOLS, "probe.protocol_"),
            (self.reset_combo, RESET_TYPES, "probe.reset_"),
        ):
            for index, (value, _) in enumerate(items):
                if value not in {"swd", "jtag", "sw_sysresetreq"}:
                    combo.setItemText(index, tr(key + value))
        f = self._form
        for obj_name, key in (
            ("lblProbe", "probe.probe"),
            ("lblTarget", "probe.target"),
            ("lblMode", "probe.mode"),
            ("lblProtocol", "probe.protocol"),
            ("lblFreq", "probe.freq"),
            ("lblReset", "probe.reset"),
        ):
            w = f.findChild(QLabel, obj_name)
            if w is not None:
                w.setText(tr(key))
        if self._connecting:
            self.status_label.setText(tr("probe.status_busy"))
        elif self._connected:
            self.connect_btn.setText(tr("probe.disconnect"))
            self.status_label.setText(tr("probe.status_on"))
        else:
            self.connect_btn.setText(tr("probe.connect"))
            if not self._probes:
                self.status_label.setText(tr("probe.status_off"))

    def _wire(self) -> None:
        self.connect_btn.clicked.connect(self._on_toggle)
        self.probe_combo.currentIndexChanged.connect(self._update_pin)
        # Remember the knobs as soon as they change, not only after a successful connect.
        for combo in (
            self.target_combo,
            self.mode_combo,
            self.protocol_combo,
            self.reset_combo,
            self.probe_combo,
        ):
            combo.currentIndexChanged.connect(lambda _i: self._remember_knobs())
        self.target_combo.editTextChanged.connect(lambda _t: self._remember_knobs())
        self.freq_spin.valueChanged.connect(lambda _v: self._remember_knobs())

    def check_support(self):
        from etools.core import targets

        name = self.build_target_info().target_override.lower()
        missing = name not in targets.builtin_target_names() and name not in targets.pack_targets
        self.missing_pack.setText(tr("devices.missing", name=name.upper()[:22]))
        self.missing_pack.setToolTip(name.upper())
        self.missing_pack.setVisible(missing and name != "cortex_m")

    def restore_target(self, name: str) -> None:
        name = (name or "").strip()
        if not name:
            return
        idx = self.target_combo.findData(name)
        if idx >= 0:
            self.target_combo.setCurrentIndex(idx)
            # Re-selecting the same editable row can leave a typed override visible.
            self.target_combo.setEditText(self.target_combo.itemText(idx))
        else:
            # Preserve manual overrides and targets hidden from the catalogue.
            self.target_combo.setEditText(name)

    def _remember_knobs(self) -> None:
        """Write the current probe settings to the config (debounced)."""
        cfg = get_config()
        target = self.build_target_info()
        cfg.default_target = target.target_override
        cfg.default_connect_mode = target.connect_mode
        extra = dict(cfg.extra or {})
        extra["wire_protocol"] = target.wire_protocol
        extra["reset_type"] = target.reset_type
        extra["frequency_khz"] = int(target.frequency_hz // 1000)
        cfg.extra = extra
        data = self.probe_combo.currentData()
        if isinstance(data, ProbeInfo) and data.unique_id:
            cfg.last_probe_uid = data.unique_id
        request_save()

    def reload_targets(self) -> None:
        """Refresh target combo after device catalog changes."""
        current = self.build_target_info().target_override
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        for name, label in list_target_choices():
            self.target_combo.addItem(label, name)
        self.restore_target(current)
        self.target_combo.blockSignals(False)
        self.check_support()

    # ----- public API -----

    def probe_ids(self) -> tuple[str, ...]:
        return tuple(p.unique_id for p in self._probes)

    def set_probes(self, probes: list[ProbeInfo]) -> None:
        """Refresh combo, keep selection by unique_id when possible."""
        if self._connecting or self._connected:
            # A queued scan may finish after the user has committed to a probe.
            return
        prev_uid = ""
        if self.probe_combo.currentData() is not None:
            prev_uid = getattr(self.probe_combo.currentData(), "unique_id", "") or ""
        # First scan after launch: fall back to the probe used last time.
        prev_uid = self.bound_uid or prev_uid or get_config().last_probe_uid

        self._probes = list(probes)
        self.detail_label.clear()
        if not probes:
            self.probe_combo.blockSignals(True)
            self.probe_combo.clear()
            self.probe_combo.blockSignals(False)
            self.probe_combo.addItem(tr("probe.none"))
            self.probe_combo.setEnabled(False)
            self.connect_btn.setEnabled(False)
            self._update_pin()
            return

        self.probe_combo.blockSignals(True)
        self.probe_combo.clear()
        restore = 0
        for i, p in enumerate(probes):
            self.probe_combo.addItem(p.display_name, p)
            if p.unique_id and p.unique_id == prev_uid:
                restore = i
        if self.bound_uid and self.probe_ids().count(self.bound_uid) != 1:
            restore = -1
        self.probe_combo.setCurrentIndex(restore)
        self.probe_combo.blockSignals(False)
        self.connect_btn.setEnabled(True)
        self._update_pin()

    @property
    def connecting(self) -> bool:
        return self._connecting

    def _enable_target_controls(self, enabled: bool) -> None:
        for control in (
            self.target_combo,
            self.mode_combo,
            self.protocol_combo,
            self.freq_spin,
            self.reset_combo,
        ):
            control.setEnabled(enabled)

    def set_connected(self, connected: bool, detail: str = "") -> None:
        self._connecting = False
        self._connected = connected
        self._enable_target_controls(not connected)
        self.connect_btn.setEnabled(True)
        if connected:
            self.connect_btn.setText(tr("probe.disconnect"))
            self.connect_btn.setObjectName("danger")
            set_button_icon(self.connect_btn, "disconnect", 16)
            self.status_label.setText(tr("probe.status_on"))
            self.status_label.setObjectName("statusOk")
            self.detail_label.setText(detail)
        else:
            self.connect_btn.setText(tr("probe.connect"))
            self.connect_btn.setObjectName("accent")
            set_button_icon(self.connect_btn, "connect", 16)
            self.status_label.setText(tr("probe.status_off"))
            self.status_label.setObjectName("statusWarn")
            self.detail_label.setText("")
            self.connect_btn.setEnabled(bool(self._probes))
        self._update_pin()
        self._repolish(self.connect_btn)
        self._repolish(self.status_label)

    def set_error(self, message: str) -> None:
        self._connecting = False
        self._connected = False
        self.connect_btn.setText(tr("probe.connect"))
        self.connect_btn.setObjectName("accent")
        set_button_icon(self.connect_btn, "connect", 16)
        self.connect_btn.setEnabled(bool(self._probes))
        self._enable_target_controls(True)
        self.status_label.setText(tr("probe.status_fail"))
        self.status_label.setObjectName("statusErr")
        self.detail_label.setText(message)
        self._update_pin()
        self._repolish(self.connect_btn)
        self._repolish(self.status_label)

    def set_target_absent(self, message: str) -> None:
        """Probe is on the host, but the chip did not answer. Not a program failure."""
        self.set_error(message)
        self.status_label.setText(tr("probe.status_absent"))
        self.status_label.setObjectName("statusWarn")
        self._repolish(self.status_label)

    def set_connecting(self) -> None:
        self._connecting = True
        self._enable_target_controls(False)
        self.pin_probe.setEnabled(False)
        self.probe_combo.setEnabled(False)
        self.detail_label.clear()
        self.status_label.setText(tr("probe.status_busy"))
        self.status_label.setObjectName("statusWarn")
        self.connect_btn.setEnabled(False)
        self._repolish(self.status_label)

    def set_scanning_hint(self, scanning: bool) -> None:
        """Show a scanning placeholder when no probes are known yet."""
        if not scanning or self._probes:
            return
        self.probe_combo.blockSignals(True)
        self.probe_combo.clear()
        self.probe_combo.addItem(tr("probe.detecting"))
        self.probe_combo.setEnabled(False)
        self.probe_combo.blockSignals(False)

    @staticmethod
    def _repolish(w: QWidget) -> None:
        st = w.style()
        st.unpolish(w)
        st.polish(w)

    def build_target_info(self) -> TargetInfo:
        """The target the panel's controls currently describe."""
        text = self.target_combo.currentText().strip()
        data = self.target_combo.currentData()
        # Prefer exact item data; fall back to matching typed text against labels.
        if data is None or text != self.target_combo.itemText(self.target_combo.currentIndex()):
            data = None
            for i in range(self.target_combo.count()):
                if self.target_combo.itemText(i).strip().lower() == text.lower():
                    data = self.target_combo.itemData(i)
                    break
        # Allow typing a custom pyOCD target name not in the list
        target_name = data if isinstance(data, str) and data else text
        if not target_name:
            target_name = "cortex_m"

        protocol = self.protocol_combo.currentData() or "auto"
        reset_type = self.reset_combo.currentData() or "default"
        frequency_khz = int(self.freq_spin.value())
        if frequency_khz <= 0:
            frequency_khz = DEFAULT_FREQUENCY_KHZ
        return TargetInfo(
            target_override=target_name,
            connect_mode=self.mode_combo.currentData() or "halt",
            description=self.target_combo.currentText(),
            wire_protocol=str(protocol),
            frequency_hz=frequency_khz * 1000,
            reset_type=str(reset_type),
        )

    def apply_target_info(self, target: TargetInfo) -> None:
        """Show *target* in the controls (used when something else drives a connect)."""
        self.restore_target(target.target_override)
        for combo, value in (
            (self.mode_combo, target.connect_mode),
            (self.protocol_combo, target.wire_protocol),
            (self.reset_combo, target.reset_type),
        ):
            i = combo.findData(value)
            if i >= 0:
                combo.setCurrentIndex(i)
        if target.frequency_hz > 0:
            self.freq_spin.setValue(int(target.frequency_hz // 1000))

    def select_probe(self, unique_id: str) -> None:
        """Select the probe with *unique_id* when it is in the list."""
        if self.bound_uid and unique_id != self.bound_uid:
            return
        for i in range(self.probe_combo.count()):
            data = self.probe_combo.itemData(i)
            if isinstance(data, ProbeInfo) and data.unique_id == unique_id:
                self.probe_combo.setCurrentIndex(i)
                return

    def _on_toggle(self) -> None:
        if self._connected:
            self.disconnect_requested.emit()
            return
        probe = self.probe_combo.currentData()
        if not isinstance(probe, ProbeInfo):
            return
        target = self.build_target_info()
        frequency_khz = int(target.frequency_hz // 1000)

        # Persist last-used probe knobs
        cfg = get_config()
        cfg.default_connect_mode = target.connect_mode
        extra = dict(cfg.extra or {})
        extra["wire_protocol"] = target.wire_protocol
        extra["reset_type"] = target.reset_type
        extra["frequency_khz"] = frequency_khz
        cfg.extra = extra
        request_save()

        self.connect_requested.emit(probe, target)
