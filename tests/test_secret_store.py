"""Remembered passwords: stored apart from config.json, owner-only, opt-in."""

from __future__ import annotations

import json
import os
import stat

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QCheckBox, QLineEdit  # noqa: E402


def test_secret_round_trip_and_permissions(tmp_path, monkeypatch):
    from etools import config
    from etools.core import secret_store

    monkeypatch.setattr(config, "get_config_dir", lambda: tmp_path)
    key = secret_store.secret_key("ssh", "pi", "10.0.0.2", 22)
    assert key == "ssh:pi@10.0.0.2:22"
    assert secret_store.get_secret(key) == ""
    secret_store.set_secret(key, "hunter2")
    secret_store.set_secret("mqtt:a@b:1883", "other")
    assert secret_store.get_secret(key) == "hunter2"
    path = tmp_path / "secrets.json"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))[key] == "hunter2"
    secret_store.delete_secret(key)
    assert secret_store.get_secret(key) == ""
    secret_store.delete_secret("mqtt:a@b:1883")
    assert not path.exists()  # nothing left to protect


def test_secret_store_survives_a_corrupt_file(tmp_path, monkeypatch):
    from etools import config
    from etools.core import secret_store

    monkeypatch.setattr(config, "get_config_dir", lambda: tmp_path)
    (tmp_path / "secrets.json").write_text("{not json", encoding="utf-8")
    assert secret_store.get_secret("x") == ""
    secret_store.set_secret("x", "y")
    assert secret_store.get_secret("x") == "y"


@pytest.fixture
def memory(tmp_path, monkeypatch):
    from etools import config
    from etools.ui.password_memory import PasswordMemory

    monkeypatch.setattr(config, "get_config_dir", lambda: tmp_path)
    QApplication.instance() or QApplication([])
    host, user, password, check = QLineEdit("h1"), QLineEdit("u"), QLineEdit(), QCheckBox()
    mem = PasswordMemory(
        check, password, lambda: f"t:{user.text()}@{host.text()}", watch=(host, user)
    )
    return mem, host, user, password, check, tmp_path


def test_password_is_only_stored_when_the_box_is_ticked(memory):
    mem, _host, _user, password, check, tmp_path = memory
    password.setText("pw")
    mem.remember_now()  # box clear: nothing stored
    assert not (tmp_path / "secrets.json").exists()
    check.setChecked(True)  # ticking stores the typed password
    assert json.loads((tmp_path / "secrets.json").read_text(encoding="utf-8")) == {"t:u@h1": "pw"}
    password.clear()
    mem.restore()
    assert password.text() == "pw"
    check.setChecked(False)  # unticking forgets it at once
    assert not (tmp_path / "secrets.json").exists()


def test_password_follows_the_login_identity(memory):
    mem, host, _user, password, check, _tmp = memory
    check.setChecked(True)
    password.setText("one")
    mem.remember_now()
    host.setText("h2")
    password.clear()
    mem.refill()
    assert password.text() == ""  # other host: nothing stored yet
    password.setText("two")
    mem.remember_now()
    host.setText("h1")
    password.clear()
    mem.refill()
    assert password.text() == "one"


def test_passwords_never_reach_config_or_project_profiles(tmp_path, monkeypatch):
    from etools import config
    from etools.core import project_profiles, secret_store

    monkeypatch.setattr(config, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "_config", None)
    secret_store.set_secret("ssh:pi@h:22", "topsecret")
    cfg = config.get_config()
    cfg.extra["tools"] = {"terminal": {"user": "pi", "remember_password": True}}
    config.save_config()
    assert "topsecret" not in (tmp_path / "config.json").read_text(encoding="utf-8")
    assert "remember_password" not in json.dumps(project_profiles.snapshot())
