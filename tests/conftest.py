"""Pytest configuration."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Ensure project root is importable when running `pytest` from anywhere
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def isolate_user_config(tmp_path_factory, monkeypatch):
    """No test may read or write the developer's real ETools config."""
    from etools import config

    home = tmp_path_factory.mktemp("etools_cfg")
    monkeypatch.setattr(config, "_app_data_dir", lambda: home)
    monkeypatch.setattr(config, "_config", None)
    monkeypatch.setattr(config, "_load_warning", "")


@pytest.fixture(autouse=True)
def isolate_ui_hardware(request, monkeypatch):
    if not {"qapp", "app"}.intersection(request.fixturenames):
        return
    from etools.core.pyocd_driver import PyOCDDriver
    from etools.ui.main_window import MainWindow

    monkeypatch.setattr(PyOCDDriver, "discover", lambda self: [])
    monkeypatch.setattr(MainWindow, "_start_scan", lambda self, silent=False: None)
    monkeypatch.setattr(MainWindow, "_schedule_startup_update_check", lambda self: None)
