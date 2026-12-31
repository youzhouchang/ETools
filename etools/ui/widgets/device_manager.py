"""Device manager: browse vendors/MCUs, custom targets, CMSIS packs."""

from __future__ import annotations

import threading
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from packaging.version import Version
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from etools.core import device_packs as packs
from etools.core import targets as catalog
from etools.core.targets import (
    add_custom_target,
    custom_targets,
    group_targets_by_vendor,
    hidden_targets,
    hidden_vendors,
    hide_target,
    hide_vendor,
    install_pack,
    invalidate_target_cache,
    list_installed_packs,
    list_target_choices,
    remove_custom_target,
    unhide_all_targets,
)
from etools.i18n import tr
from etools.logger import get_logger
from etools.ui.icons import set_button_icon
from etools.ui.ui_loader import embed_form

log = get_logger("ui.devices")

VENDOR_ALL = "*"

# Jobs are not parented to the panel: pack install can outlive the window,
# and destroying a running QThread with its parent crashes Qt.
_LIVE_JOBS: set[_PackJob] = set()
_LIVE_LOCK = threading.Lock()


class _PackJob(QThread):
    """Run CMSIS-Pack operations off the GUI thread."""

    finished_ok = Signal(str, object)

    def __init__(self, kind: str, pack_id: object) -> None:
        super().__init__()
        self._kind = kind
        self._pack_id = pack_id

    names: tuple[str, ...] | None = None

    archives = None

    def run(self) -> None:
        try:
            if self._kind == "install":
                result = install_pack(self._pack_id)
            elif self._kind == "search":
                result = packs.search(self._pack_id)
                if not result and not packs.has_index():
                    catalog.update_pack_index()
                    result = packs.search(self._pack_id)
            elif self._kind == "engine":
                result = packs.latest_engine()
            elif self._kind == "import":
                result = packs.import_pack(Path(self._pack_id))
            elif self._kind == "export":
                source, dest = self._pack_id
                packs.export_pack(source, dest)
                result = dest.name
            elif self._kind == "activate":
                packs.activate(self._pack_id)
                result = self._pack_id.filename
            elif self._kind == "update":
                result = catalog.update_pack_index()
            elif self._kind == "scan":
                result = None
            else:
                result = list_installed_packs()
                self.archives = packs.inventory()
            if self._kind in ("scan", "update", "import", "activate") or (
                self._kind == "install" and result[0]
            ):
                self.names = catalog.scan_pack_targets()
        except Exception as exc:
            result = exc
        self.finished_ok.emit(self._kind, result)


def _release_job(job: _PackJob) -> None:
    with _LIVE_LOCK:
        _LIVE_JOBS.discard(job)
    job.deleteLater()


class DeviceManagerPanel(QWidget):
    """Fourth main tab — manage supported vendors and MCU target list."""

    catalog_changed = Signal()
    busy_changed = Signal(bool)
    target_selected = Signal(str)

    @property
    def busy(self):
        return self._pack_job is not None

    @property
    def job_running(self) -> bool:
        """Only live I/O needs to delay shutdown, not a queued catalogue repaint."""
        return self._pack_job is not None and self._pack_job.isRunning()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._form = embed_form(self, "device_manager")
        self.mode = "local"
        self._bind()
        self._support_bar()
        self._wire()
        self.retranslate()
        self.reload()
        if catalog.has_pack_index():
            self._start_pack_job("scan")

    def _bind(self) -> None:
        f = self._form
        self.vendor_list: QListWidget = f.findChild(QListWidget, "vendorList")
        self.device_tree: QTreeWidget = f.findChild(QTreeWidget, "deviceTree")
        self.filter_edit: QLineEdit = f.findChild(QLineEdit, "filterEdit")
        self.refresh_btn: QPushButton = f.findChild(QPushButton, "refreshBtn")
        self.custom_name: QLineEdit = f.findChild(QLineEdit, "customNameEdit")
        self.custom_label: QLineEdit = f.findChild(QLineEdit, "customLabelEdit")
        self.custom_vendor: QLineEdit = f.findChild(QLineEdit, "customVendorEdit")
        self.add_custom_btn: QPushButton = f.findChild(QPushButton, "addCustomBtn")
        self.pack_edit: QLineEdit = f.findChild(QLineEdit, "packEdit")
        self.install_pack_btn: QPushButton = f.findChild(QPushButton, "installPackBtn")
        self.update_pack_btn = f.findChild(QPushButton, "updatePackBtn")
        self.list_pack_btn: QPushButton = f.findChild(QPushButton, "listPackBtn")
        self.hint: QLabel = f.findChild(QLabel, "hintLabel")

        self.title = f.findChild(QLabel, "panelTitle")
        if self.hint:
            self.hint.setObjectName("hint")
        self.refresh_btn.setObjectName("ghost")
        self.add_custom_btn.setObjectName("accent")
        self.install_pack_btn.setObjectName("accent")
        self.update_pack_btn.setObjectName("ghost")
        self.list_pack_btn.setObjectName("ghost")
        set_button_icon(self.refresh_btn, "refresh", 16)
        set_button_icon(self.add_custom_btn, "chip", 16)
        set_button_icon(self.install_pack_btn, "save", 16)
        set_button_icon(self.list_pack_btn, "info", 16)

        self.device_tree.setRootIsDecorated(False)
        self.device_tree.setAlternatingRowColors(True)
        self.device_tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.device_tree.setUniformRowHeights(True)
        self.device_tree.setHorizontalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.filter_edit.setClearButtonEnabled(True)

    def _support_bar(self):
        bar = QHBoxLayout()
        bar.setSpacing(6)
        root = self._form.layout()
        root.removeWidget(self.title)
        root.insertLayout(0, bar)
        bar.addWidget(self.title)
        try:
            self.engine = version("pyocd")
        except PackageNotFoundError:
            self.engine = "—"
        self.version_label = QLabel(f"pyOCD {self.engine}")
        self.version_label.setObjectName("engineVersion")
        bar.addWidget(self.version_label)
        bar.addStretch()
        self.actions = {}
        for key, slot in [
            ("check", lambda: self._run("engine")),
            ("import", self._import),
            ("export", self._export),
            ("activate", self._activate),
            ("search", self._search),
        ]:
            button = QPushButton()
            button.setObjectName("ghost")
            button.clicked.connect(slot)
            self.actions[key] = button
            if key != "search":
                bar.addWidget(button)
        set_button_icon(self.actions["import"], "open")
        set_button_icon(self.actions["search"], "scan")
        bar.addWidget(self.list_pack_btn)
        self.manage = QPushButton()
        self.manage.setObjectName("manageDevices")
        menu = QMenu(self.manage)
        self.manage.setMenu(menu)
        self.management = {}
        for key, slot in [
            ("add_custom", self._show_custom),
            ("remove_custom", self._on_remove_custom),
            ("hide", self._on_hide_selected),
            ("hide_vendor", self._on_hide_vendor),
            ("unhide", self._on_unhide_all),
        ]:
            if key == "hide":
                menu.addSeparator()
            action = menu.addAction("")
            action.triggered.connect(slot)
            self.management[key] = action
        self.management["add_custom"].setCheckable(True)
        bar.addWidget(self.manage)
        filters = self._form.findChild(QHBoxLayout, "filterRow")
        filters.insertWidget(1, self.actions["search"])
        self.use_target = QPushButton()
        self.use_target.setObjectName("accent")
        self.use_target.clicked.connect(self._use_selection)
        filters.addWidget(self.use_target)
        self.activity = QProgressBar()
        self.activity.setRange(0, 0)
        self.activity.setTextVisible(False)
        self.activity.setFixedHeight(3)
        self.activity.hide()
        root.insertWidget(2, self.activity)
        self.custom_name.returnPressed.connect(self._on_add_custom)
        self.custom_name.textChanged.connect(
            lambda text: self.add_custom_btn.setEnabled(bool(text.strip()))
        )
        self.add_custom_btn.setEnabled(False)
        self.device_tree.itemSelectionChanged.connect(self._select)
        self.device_tree.itemActivated.connect(self._use_target)
        self._select()

    def _show_custom(self, checked):
        row = self._form.findChild(QHBoxLayout, "customRow")
        for i in range(row.count()):
            row.itemAt(i).widget().setVisible(checked)
        if checked:
            self.custom_name.setFocus()

    def _use_selection(self):
        item = self.device_tree.currentItem()
        if item and item.isSelected():
            self._use_target(item, 0)

    def _run(self, kind, arg=""):
        if self._start_pack_job(kind, arg):
            self.hint.setText(tr("devices.working"))

    def _search(self):
        query = self.filter_edit.text().strip() or self.pack_edit.text().strip()
        if len(query) < 2:
            self.hint.setText(tr("devices.search_hint"))
            self.filter_edit.setFocus()
            return
        self._run("search", query)

    def _selected_data(self):
        row = self.device_tree.currentItem()
        return row.data(0, Qt.ItemDataRole.UserRole) if row and row.isSelected() else None

    def _select(self):
        data = self._selected_data()
        idle = not getattr(self, "_pack_job", None)
        selected = isinstance(data, packs.Archive) and idle
        name = data if isinstance(data, str) else ""
        local = self.mode == "local"
        self.management["hide"].setEnabled(local and bool(name))
        self.management["hide_vendor"].setEnabled(
            local and self._selected_vendor() not in (VENDOR_ALL, "Generic")
        )
        self.management["remove_custom"].setEnabled(
            local and any(t["name"] == name for t in custom_targets())
        )
        self.management["unhide"].setEnabled(bool(hidden_targets() or hidden_vendors()))
        ready = bool(name) and (
            local or bool(self.device_tree.currentItem().data(0, Qt.ItemDataRole.UserRole + 1))
        )
        self.use_target.setEnabled(idle and ready)
        for key in ("export", "activate"):
            self.actions[key].setVisible(self.mode == "list")
            self.actions[key].setEnabled(bool(selected))
        if self.mode == "search" and name and idle and self.sender() is self.device_tree:
            self.pack_edit.setText(name)

    def _use_target(self, item, column):
        from pyocd.target import normalise_target_type_name

        if self.busy:
            return
        name = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(name, str):
            return
        if self.mode == "search":
            name = normalise_target_type_name(name)
            if name not in catalog.pack_targets and name not in catalog.builtin_target_names():
                self.hint.setText(tr("devices.choose_install"))
                return
        display = "Cortex_M" if name == "cortex_m" else name.upper()
        self.hint.setText(tr("devices.selected", name=display))
        self.target_selected.emit(name)

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("devices.trusted"), "", "CMSIS (*.pack)")
        if path:
            self._run("import", path)

    def _export(self):
        pack = self._selected_data()
        if isinstance(pack, packs.Archive):
            path, _ = QFileDialog.getSaveFileName(
                self, tr("devices.export"), pack.filename, "CMSIS (*.pack)"
            )
            if path:
                self._run("export", (pack.path, Path(path)))

    def _activate(self):
        pack = self._selected_data()
        if isinstance(pack, packs.Archive):
            self._run("activate", pack)

    def _columns(self, mode):
        self.mode = mode
        self.vendor_list.setVisible(mode == "local")
        self.manage.setVisible(mode == "local")
        self.use_target.setVisible(mode != "list")
        self.list_pack_btn.setVisible(mode != "list")
        if mode != "local":
            self.management["add_custom"].setChecked(False)
        if not self.management["add_custom"].isChecked():
            self._show_custom(False)
        self.refresh_btn.setText(tr("devices.refresh_local" if mode == "local" else "devices.back"))
        self.device_tree.clear()
        headers = tr("devices.columns_" + mode).split("|")
        self.device_tree.setColumnCount(len(headers))
        self.device_tree.setHeaderLabels(headers)
        for i, width in enumerate(
            {
                "local": [180, 200, 90],
                "search": [152, 102, 83, 83, 92, 290],
                "list": [320, 140, 120],
            }[mode]
        ):
            self.device_tree.setColumnWidth(i, width)
        self._select()

    def _show_results(self, parts):
        from pyocd.target import normalise_target_type_name

        def fmt(n):
            return f"{n / 1024:g} KiB" if n else "—"

        self._columns("search")
        supported = set(catalog.builtin_target_names()) | set(catalog.pack_targets)
        for part in parts:
            ok = normalise_target_type_name(part.name) in supported
            row = QTreeWidgetItem(
                [
                    part.name.upper(),
                    part.core or "—",
                    fmt(part.flash),
                    fmt(part.ram),
                    tr("devices.ready" if ok else "devices.absent"),
                    part.pack,
                ]
            )
            row.setData(0, Qt.ItemDataRole.UserRole, part.name)
            row.setData(0, Qt.ItemDataRole.UserRole + 1, ok)
            row.setToolTip(5, part.pack)
            self.device_tree.addTopLevelItem(row)
        self.hint.setText(tr("devices.results", n=len(parts)))

    def _wire(self) -> None:
        self.refresh_btn.clicked.connect(self._refresh_catalog)
        self.update_pack_btn.clicked.connect(self._update_index)
        self.filter_edit.returnPressed.connect(self._search)
        self.filter_edit.textChanged.connect(lambda _=None: self._fill_tree())
        self.vendor_list.currentTextChanged.connect(lambda _=None: self._fill_tree())
        self.add_custom_btn.clicked.connect(self._on_add_custom)
        self.install_pack_btn.clicked.connect(self._on_install_pack)
        self.list_pack_btn.clicked.connect(self._on_list_packs)
        self._pack_job: _PackJob | None = None

    # ----- data -----

    def retranslate(self) -> None:
        self.title.setText(tr("devices.title"))
        self.manage.setText(tr("devices.manage"))
        self.use_target.setText(tr("devices.use"))
        self.custom_name.setPlaceholderText(tr("devices.custom_target"))
        self.custom_label.setPlaceholderText(tr("devices.custom_label"))
        self.custom_vendor.setPlaceholderText(tr("devices.vendor"))
        self._form.findChild(QLabel, "lblCustom").setText(tr("devices.src_custom"))
        self.add_custom_btn.setText(tr("devices.add"))
        for key, action in self.management.items():
            action.setText(tr("devices." + key))
        for key, button in self.actions.items():
            button.setText(tr("devices." + key))
        self.filter_edit.setPlaceholderText(tr("devices.query"))
        self.pack_edit.setPlaceholderText(tr("devices.part"))
        self.install_pack_btn.setText(tr("devices.install"))
        self.list_pack_btn.setText(tr("devices.installed"))
        self.update_pack_btn.setText(tr("devices.update"))
        first = self.vendor_list.item(0)
        if first is not None:
            count = first.text().rsplit(" (", 1)[-1]
            first.setText(f"{tr('devices.all')} ({count}")
            self._fill_tree()

    def _refresh_catalog(self) -> None:
        if self.mode != "local":
            self._fill_tree()
            return
        if self._start_pack_job("scan"):
            self.hint.setText(tr("devices.working"))

    def _update_index(self) -> None:
        if self._start_pack_job("update"):
            self.hint.setText(tr("devices.updating"))

    def reload(self) -> None:
        invalidate_target_cache()
        groups = group_targets_by_vendor()
        self.vendor_list.blockSignals(True)
        self.vendor_list.clear()
        total_n = sum(len(v) for v in groups.values())
        self.vendor_list.addItem(QListWidgetItem(f"{tr('devices.all')} ({total_n})"))
        for vendor in sorted(groups.keys(), key=lambda v: (v == "Other", v)):
            self.vendor_list.addItem(QListWidgetItem(f"{vendor} ({len(groups[vendor])})"))
        self.vendor_list.setCurrentRow(0)
        self.vendor_list.blockSignals(False)
        self._fill_tree()

    def _selected_vendor(self) -> str:
        item = self.vendor_list.currentItem()
        if not item or self.vendor_list.currentRow() <= 0:
            return VENDOR_ALL
        return item.text().rsplit(" (", 1)[0]

    def _fill_tree(self) -> None:
        groups = group_targets_by_vendor()
        vendor = self._selected_vendor()
        keyword = self.filter_edit.text().strip().lower()
        custom_names = {t["name"] for t in custom_targets()}

        # name -> source
        managed = set(catalog.pack_targets)
        builtin = set()
        try:
            from pyocd.target.builtin import BUILTIN_TARGETS

            builtin = set(BUILTIN_TARGETS.keys())
        except Exception:
            pass

        self._columns("local")
        hidden_n = len(hidden_targets())
        hid_v = len(hidden_vendors())
        items: list[QTreeWidgetItem] = []
        for v, targets in groups.items():
            if vendor != VENDOR_ALL and v != vendor:
                continue
            for name, label in targets:
                model = label.split(" · ", 1)[-1] if " · " in label else label
                if keyword and keyword not in name.lower() and keyword not in label.lower():
                    continue
                if name in custom_names:
                    source = tr("devices.src_custom")
                elif name in builtin:
                    source = tr("devices.src_builtin")
                elif name in managed:
                    source = "Pack"
                else:
                    source = tr("devices.src_candidate")
                if name == "cortex_m":
                    row = QTreeWidgetItem(["Generic", "Cortex_M", source])
                else:
                    row = QTreeWidgetItem([model.upper(), name.upper(), source])
                row.setData(0, Qt.ItemDataRole.UserRole, name)
                items.append(row)
        self.device_tree.addTopLevelItems(items)
        self.hint.setText(
            tr(
                "devices.summary",
                matched=len(items),
                total=len(list_target_choices()),
                custom=len(custom_names),
                hidden=hidden_n,
                hidden_vendors=hid_v,
                vendor=tr("devices.all") if vendor == VENDOR_ALL else vendor,
            )
        )

    # ----- actions -----

    def _on_add_custom(self) -> None:
        if self.busy:
            return
        name = self.custom_name.text().strip()
        label = self.custom_label.text().strip()
        vendor = self.custom_vendor.text().strip() or "Custom"
        if not name:
            return
        if add_custom_target(name, label, vendor):
            self.management["add_custom"].setChecked(False)
            self.custom_name.clear()
            self.custom_label.clear()
            self.custom_vendor.clear()
            self.reload()
            self.catalog_changed.emit()
        else:
            self.hint.setText(tr("devices.add_fail", name=name))

    def _on_remove_custom(self) -> None:
        item = self.device_tree.currentItem()
        if self.mode != "local" or not item:
            return
        name = item.data(0, Qt.ItemDataRole.UserRole)
        if remove_custom_target(str(name)):
            self.reload()
            self.catalog_changed.emit()
        else:
            self.hint.setText(tr("devices.remove_only_custom"))

    def _selected_target_name(self) -> str:
        item = self.device_tree.currentItem()
        if self.mode != "local" or not item:
            return ""
        return str(item.data(0, Qt.ItemDataRole.UserRole) or "")

    def _on_hide_selected(self) -> None:
        """Hide currently selected device row (one target)."""
        name = self._selected_target_name()
        if not name:
            self.hint.setText(tr("devices.select_model"))
            return
        if hide_target(name):
            self.reload()
            self.catalog_changed.emit()
            self.hint.setText(tr("devices.hidden_model", name=name))
        else:
            self.hint.setText(tr("devices.hide_fail", name=name))

    def _on_hide_vendor(self) -> None:
        """Hide the currently selected vendor (all its targets)."""
        vendor = self._selected_vendor()
        if not vendor or vendor == VENDOR_ALL:
            self.hint.setText(tr("devices.select_vendor"))
            return
        if hide_vendor(vendor):
            n = self.vendor_list.currentItem().text() if self.vendor_list.currentItem() else ""
            self.reload()
            self.catalog_changed.emit()
            self.hint.setText(tr("devices.hidden_vendor", vendor=vendor, n=n))
        else:
            self.hint.setText(tr("devices.hide_vendor_fail", vendor=vendor))

    def _on_unhide_all(self) -> None:
        unhide_all_targets()
        self.reload()
        self.catalog_changed.emit()
        self.hint.setText(tr("devices.unhidden"))

    def shutdown(self) -> None:
        """Drop the result handler. A running pack job is left to finish on its own."""
        job = self._pack_job
        self._pack_job = None
        if job is None:
            return
        try:
            job.finished_ok.disconnect(self._apply_pack)
        except (RuntimeError, TypeError):
            pass

    def _on_install_pack(self) -> None:
        pack = self.pack_edit.text().strip()
        if not pack:
            self.hint.setText(tr("devices.pack_need_id"))
            return
        if not self._start_pack_job("install", pack):
            return
        self.hint.setText(tr("devices.pack_installing", pack=pack))

    def _on_list_packs(self) -> None:
        if not self._start_pack_job("list"):
            return
        self.hint.setText(tr("devices.pack_listing"))

    def _start_pack_job(self, kind: str, pack_id: object = "") -> bool:
        if self._pack_job is not None:
            return False
        job = _PackJob(kind, pack_id)
        with _LIVE_LOCK:
            _LIVE_JOBS.add(job)
        job.finished_ok.connect(self._apply_pack)
        job.finished.connect(lambda j=job: _release_job(j))
        self._pack_job = job
        self._set_pack_busy(True)
        job.start()
        return True

    def _set_pack_busy(self, busy: bool) -> None:
        self.busy_changed.emit(busy)
        self.activity.setVisible(busy)
        self.manage.setEnabled(not busy)
        for edit in (self.custom_name, self.custom_label, self.custom_vendor):
            edit.setEnabled(not busy)
        self.add_custom_btn.setEnabled(not busy and bool(self.custom_name.text().strip()))
        self.pack_edit.setReadOnly(busy)
        for button in self.actions.values():
            button.setEnabled(not busy)
        self._select()
        self.filter_edit.setReadOnly(busy)
        self.vendor_list.setEnabled(not busy)
        self.refresh_btn.setEnabled(not busy)
        self.update_pack_btn.setEnabled(not busy)
        self.install_pack_btn.setEnabled(not busy)
        self.list_pack_btn.setEnabled(not busy)

    def _apply_pack(self, kind: str, result: object) -> None:
        if self._pack_job is None:
            return
        archives = self._pack_job.archives
        names = self._pack_job.names
        self._pack_job = None
        self._set_pack_busy(False)
        if isinstance(result, Exception):
            self.hint.setText(tr("devices.pack_error", err=result))
            return
        if names is not None:
            catalog.set_pack_targets(names)
            self.reload()
            self.catalog_changed.emit()
        if kind == "search":
            self._show_results(result)
            return
        if kind == "engine":
            newer = self.engine == "—" or Version(result) > Version(self.engine)
            self.hint.setText(tr("devices.newer" if newer else "devices.latest", v=result))
            return
        if kind in ("import", "activate", "export"):
            self.hint.setText(tr("devices." + kind + "_done", file=result))
            return
        if kind == "scan":
            return
        if kind == "update":
            self.hint.setText(tr("devices.updated", n=result))
            return
        if kind == "install":
            self._show_install_result(result)
            return
        self._show_pack_list(result, archives)

    def _show_install_result(self, result: object) -> None:
        if not (isinstance(result, tuple) and len(result) == 2):
            self.hint.setText(tr("devices.pack_error", err=result))
            return
        ok, msg = result
        last = str(msg).splitlines()[-1] if msg else ""
        self.hint.setText(tr("devices.pack_ok" if ok else "devices.pack_fail", msg=last))

    def _show_pack_list(self, result: object, archives) -> None:
        if not isinstance(result, list):
            self.hint.setText(tr("devices.pack_list_fail", err=result))
            return
        lines = result
        self.vendor_list.blockSignals(True)
        self.vendor_list.setCurrentRow(0)
        self.vendor_list.blockSignals(False)
        self._columns("list")
        if not lines:
            self.hint.setText(tr("devices.pack_none"))
            return
        all_packs, active, errors = archives
        by_name = {a.filename[:-5]: a for a in all_packs}
        for ln in lines:
            pack = by_name.get(ln)
            if not pack:
                self.device_tree.addTopLevelItem(QTreeWidgetItem([ln[:80], ln, "Pack"]))
                continue
            row = QTreeWidgetItem(
                [
                    pack.family,
                    pack.version,
                    tr("devices.active" if pack in active else "devices.inactive"),
                ]
            )
            row.setData(0, Qt.ItemDataRole.UserRole, pack)
            row.setToolTip(0, str(pack.path))
            self.device_tree.addTopLevelItem(row)
        self.hint.setText(
            tr("devices.pack_count", n=len(lines)) + (f" · {errors[0]}" if errors else "")
        )
