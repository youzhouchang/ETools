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


if __name__ == "__main__":
    raise SystemExit(check_protobuf() if sys.argv[1:] == ["--self-test-protobuf"] else main())
