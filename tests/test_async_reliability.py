"""Exercise cross-thread boundaries without a network or attached devices."""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import CancelledError
from io import BytesIO

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def app(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from etools import config

    monkeypatch.setattr(config, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "_config", config.AppConfig(auto_probe_scan=False))
    return QApplication.instance() or QApplication([])


def wait_for(app, test):
    limit = time.monotonic() + 3
    while not test():
        assert time.monotonic() < limit
        app.processEvents()
        time.sleep(0.003)


def test_runner_accepts_reentrant_start_without_swapping_callbacks(app):
    from etools.ui.runtime import OpRunner

    runner = OpRunner()
    results = []
    second = []

    def schedule_next(busy):
        if not busy and not second:
            second.append(True)
            assert runner.start(lambda: 2, lambda v: results.append(("second", v)))

    runner.busy_changed.connect(schedule_next)
    assert runner.start(lambda: 1, lambda v: results.append(("first", v)))
    wait_for(app, lambda: len(results) == 2)
    assert results == [("first", 1), ("second", 2)]
    assert not runner.busy


def test_shutdown_drops_stale_queued_result(app):
    from etools.ui.runtime import OpRunner

    results = []
    runner = OpRunner()
    assert runner.start(lambda: "old", results.append)
    assert runner._thread.wait(1000)
    assert runner.shutdown()
    assert runner.start(lambda: "new", results.append)
    wait_for(app, lambda: not runner.busy)
    assert results == ["new"]


def test_cancellation_preserves_positional_business_args(app):
    from etools.ui.runtime import Worker

    def work(address=42, *, cancel_event=None):
        return address, cancel_event

    w = Worker(work)
    assert w._invoke() == (42, w.cancel_event)


def test_task_start_notification_observes_running_task(app):
    from etools.ui.runtime import TaskManager

    tasks = TaskManager()
    started, cancelled = [], []
    tasks.task_started.connect(lambda key: started.append(tasks.cancel(key)))
    tasks.task_cancelled.connect(cancelled.append)
    assert tasks.start("read", lambda cancel_event: cancel_event.wait(1))
    wait_for(app, lambda: not tasks.any_running())
    assert started == [True]
    assert cancelled == ["read"]


def test_partial_or_cancelled_download_preserves_cache(tmp_path, monkeypatch):
    from etools.core import updater

    dest = tmp_path / "test.deb"
    dest.write_bytes(b"existing")

    def open_short(*a, **kw):
        stream = BytesIO(b"short")
        stream.headers = {"Content-Length": "60"}
        return stream

    monkeypatch.setattr(updater.urllib.request, "urlopen", open_short)
    with pytest.raises(OSError):
        updater.download_file("https://example.invalid", dest)
    stop = threading.Event()
    with pytest.raises(CancelledError):
        updater.download_file(
            "https://example.invalid",
            dest,
            cancel_event=stop,
            chunk=2,
            progress=lambda n, _: stop.set() if n else None,
        )
    assert dest.read_bytes() == b"existing"
    assert list(tmp_path.iterdir()) == [dest]


def test_cancelled_download_cannot_install_even_if_it_finishes(app, monkeypatch, tmp_path):
    from etools.ui.widgets import update_dialog as upd

    done = []
    started = threading.Event()
    release = threading.Event()

    def download(*args, **kwargs):
        started.set()
        release.wait(2)
        return tmp_path / "demo.deb"

    asset = {
        "name": "demo.deb",
        "browser_download_url": "https://example.invalid",
        "digest": "sha256:" + "a" * 64,
    }
    monkeypatch.setattr(upd, "pick_best_asset", lambda _: asset)
    monkeypatch.setattr(upd, "download_file", download)
    monkeypatch.setattr(upd.QStandardPaths, "writableLocation", lambda *a: str(tmp_path))
    dialog = upd.UpdateAvailableDialog(upd.UpdateInfo("1", "2", True))
    monkeypatch.setattr(dialog, "_on_dl_done", done.append)
    dialog._start_download()
    try:
        assert started.wait(1)
        dialog._progress.canceled.emit()
        assert not dialog.download_btn.isEnabled()
    finally:
        release.set()
    wait_for(app, lambda: not dialog._runner.busy)
    assert not done and not dialog.install_started
    assert dialog.download_btn.isEnabled()
    dialog.close()


def test_network_dialog_waits_for_running_check_on_close(app, monkeypatch):
    from etools.ui.widgets import net_diag_dialog as net

    release = threading.Event()
    monkeypatch.setattr(net, "check_tcp_port", lambda *a: (release.wait(2), 2, "ok"))
    dialog = net.NetDiagDialog()
    dialog.show()
    dialog._check()
    dialog.reject()
    release.set()
    wait_for(app, lambda: not dialog.isVisible())
    assert not dialog._runner.busy


@pytest.mark.parametrize("verified", [False, True])
def test_installer_requires_published_hash_and_confirmation(app, monkeypatch, tmp_path, verified):
    from etools.ui.widgets import update_dialog as upd

    asset = {"name": "demo.deb", "browser_download_url": "https://example.invalid"}
    if verified:
        asset["digest"] = "sha256:" + "a" * 64
    monkeypatch.setattr(upd, "pick_best_asset", lambda _: asset)
    monkeypatch.setattr(upd, "is_frozen", lambda: True)
    monkeypatch.setattr(upd, "can_auto_install", lambda _: True)
    monkeypatch.setattr(upd, "download_file", lambda *a, **kw: tmp_path / "demo.deb")
    monkeypatch.setattr(upd.QStandardPaths, "writableLocation", lambda *a: str(tmp_path))
    boxes = []
    monkeypatch.setattr(upd.QMessageBox, "exec", lambda box: boxes.append(box.icon()))
    dialog = upd.UpdateAvailableDialog(upd.UpdateInfo("1", "2", True))
    installed = []
    monkeypatch.setattr(dialog, "_apply_install", installed.append)
    dialog._start_download()
    wait_for(app, lambda: not dialog._runner.busy)
    assert (upd.QMessageBox.Icon.Question in boxes) == verified
    assert not installed and dialog.downloaded_path == str(tmp_path / "demo.deb")
    dialog.close()


def test_silent_udp_is_inconclusive(app):
    from etools.ui.widgets.net_diag_dialog import NetDiagDialog

    dialog = NetDiagDialog()
    dialog._on_done(True, 1000, "no-reply")
    assert dialog.result.objectName() == "statusWarn"
    assert "1000" in dialog.result.text()
    dialog.close()


def test_main_window_waits_for_pack_change_before_closing(app, monkeypatch):
    from etools.core import targets
    from etools.ui.main_window import MainWindow
    from etools.ui.widgets import device_manager as dm

    monkeypatch.setattr(targets, "has_pack_index", lambda: False)
    monkeypatch.setattr(MainWindow, "_start_scan", lambda *a, **kw: None)
    monkeypatch.setattr(MainWindow, "_schedule_startup_update_check", lambda *a: None)
    release = threading.Event()
    monkeypatch.setattr(dm, "install_pack", lambda _: (False, str(release.wait(2))))
    window = MainWindow()
    window.show()
    try:
        assert window.device_manager._start_pack_job("install", "demo")
        assert not window.close()
        assert not window.isEnabled() and window.isVisible()
    finally:
        release.set()
    wait_for(app, lambda: not window.isVisible())
    assert not window.device_manager.busy
