"""Packaging entry — used by PyInstaller on Windows/Linux."""

import sys
from pathlib import Path

from etools.app import main


def check_protobuf():
    """Exercise the bundled compiler and runtime without opening devices or the GUI."""
    from etools.core.proto_codec import protobuf

    schema = Path(sys._MEIPASS) / "docs" / "examples" / "bench.proto"
    name = "bench.Reading"
    wire = protobuf(schema, name, b'rpm: 150 id: "A"', encode=True)
    text = protobuf(schema, name, wire, encode=False)
    return 0 if wire.hex() == "089601120141" and b"rpm: 150" in text else 1


def check_packs():
    """Parse the shipped device archives without hardware or network access."""
    import cmsis_pack_manager

    from etools.core import device_packs as packs

    cmsis_pack_manager.Cache(True, True)
    parts = packs.active_parts([packs.inspect_pack(p) for p in packs.BUNDLED.glob("*.pack")])
    return 0 if {"stm32g474retx", "nrf52840_xxaa"} <= parts.keys() and packs.presets() else 1


def check_https():
    """Check the frozen interpreter's native SSL linkage without network I/O."""
    import ssl
    import urllib.request

    ssl.create_default_context()
    return 0 if hasattr(urllib.request, "HTTPSHandler") else 1


def check_bench():
    """Boot the packaged workbench with isolated preferences and run a local Lua case."""
    import os
    import tempfile
    import time

    with tempfile.TemporaryDirectory() as home:
        os.environ.update(HOME=home, APPDATA=home, QT_QPA_PLATFORM="offscreen")
        from PySide6.QtWidgets import QApplication

        from etools.config import get_config
        from etools.core.bench_plan import prepare
        from etools.ui.main_window import MainWindow

        app = QApplication([])
        cfg = get_config()
        cfg.auto_probe_scan = False
        cfg.extra["auto_check_update"] = False
        window = MainWindow()
        window._probe_timer.stop()
        window._show_activity(6)
        runner = window.mcp_service.plans
        plan = {
            "cases": [{"source": 'assert(not etools.serial.opened()); print("rc")', "expect": "rc"}]
        }
        runner.start(plan, prepare(plan))
        deadline = time.monotonic() + 15
        while runner.job.state == "running" and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        passed = runner.job.state == "done" and runner.report.get("ok")
        window.close()
        app.processEvents()
        return 0 if passed else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test-https"]:
        raise SystemExit(check_https())
    if sys.argv[1:] == ["--self-test-packs"]:
        raise SystemExit(check_packs())
    if sys.argv[1:] == ["--self-test-bench"]:
        raise SystemExit(check_bench())
    raise SystemExit(check_protobuf() if sys.argv[1:] == ["--self-test-protobuf"] else main())
