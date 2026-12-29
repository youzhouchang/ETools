"""An outdated source environment must still be able to use serial tools."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("missing", ["google", "grpc_tools"])
def test_start_without_protobuf(tmp_path, missing):
    # A separate interpreter avoids contaminating other tests' module caches.
    code = """
import sys
sys.modules[sys.argv[1]] = None
from etools.ui.main_window import MainWindow
from etools.core.proto_codec import message_class, unwrap_detex, wrap_detex
from etools.ui.widgets.protocol_lab import ProtoPage
from PySide6.QtWidgets import QApplication

assert unwrap_detex(wrap_detex(b"abc")) == b"abc"
try:
    message_class("missing.proto", "Request")
except ValueError as exc:
    assert "python -m pip install" in str(exc)
else:
    raise AssertionError("Expected a dependency error")
app = QApplication([])
from etools.ui.runtime import TaskManager
page = ProtoPage(TaskManager())
page.editor()
assert "grpcio-tools" in page.status.text()
"""
    subprocess.run(
        [sys.executable, "-c", code, missing],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "HOME": str(tmp_path)},
        check=True,
        timeout=30,
    )
