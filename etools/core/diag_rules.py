"""Rule-based explanation of "why can I not connect to the target".

The rules take plain facts (so they are testable without hardware) and return the
findings an agent or a user should look at first, most likely cause first.
"""

from __future__ import annotations

from typing import Any


def _finding(severity: str, code: str, message: str, fix: str) -> dict[str, str]:
    return {"severity": severity, "code": code, "message": message, "fix": fix}


def diagnose_connection(facts: dict[str, Any]) -> dict[str, Any]:
    """Return ``{"verdict": ..., "findings": [...]}`` from collected facts."""
    findings: list[dict[str, str]] = []
    connected = bool(facts.get("probe_connected"))
    serial = facts.get("serial") or {}
    probes = int(facts.get("probes_found", 0) or 0)
    errors = facts.get("recent_errors") or []
    categories = [str(e.get("category", "")) for e in errors if e.get("category")]

    if facts.get("busy_with"):
        findings.append(
            _finding(
                "warn",
                "probe_busy",
                "Another operation is using the probe: " + ", ".join(facts["busy_with"]) + ".",
                "Wait for it to finish (get_tasks, job_status) before connecting or reading.",
            )
        )

    if connected:
        state = facts.get("core_state") or ""
        findings.append(
            _finding(
                "info",
                "connected",
                f"A probe session is open{f' (core {state})' if state else ''}.",
                "Nothing to fix for the connection itself.",
            )
        )
        if state == "halted":
            findings.append(
                _finding(
                    "warn",
                    "core_halted",
                    "The core is halted; the firmware is not running.",
                    "probe_resume to let it run, unless the halt is intentional.",
                )
            )
        return _result("connected", findings)

    if probes == 0:
        findings.append(
            _finding(
                "error",
                "no_probe",
                "No debug probe was found in the last scan.",
                "Check the USB cable and driver, replug the probe, then call probe_list.",
            )
        )

    if serial.get("open") and (serial.get("dtr") or serial.get("rts")):
        findings.append(
            _finding(
                "warn",
                "serial_lines_asserted",
                f"Serial port {serial.get('port', '?')} is open with DTR/RTS asserted. On many "
                "boards these lines drive NRST or BOOT0 and hold the chip in reset or in the "
                "bootloader, so the probe cannot attach.",
                "serial_set_lines dtr=false rts=false (or serial_close), then probe_connect.",
            )
        )
    if serial.get("open") and serial.get("debug_probe_port"):
        findings.append(
            _finding(
                "info",
                "serial_on_probe_vcp",
                f"{serial.get('port', 'The serial port')} is the probe's own virtual COM port.",
                "Opening it is fine, but keep DTR/RTS low.",
            )
        )

    seen: set[str] = set()
    for category in reversed(categories):
        if category in seen:
            continue
        seen.add(category)
        record = next(e for e in errors if e.get("category") == category)
        findings.append(
            _finding(
                "error" if category in ("target_absent", "usb_busy", "permission") else "warn",
                f"recent_{category}",
                f"Recent log: {record.get('message', '')[:200]} — {record.get('meaning', '')}",
                str(record.get("suggestion", "")),
            )
        )

    if facts.get("target") in ("cortex_m", "", None) and "target_absent" in seen:
        findings.append(
            _finding(
                "info",
                "generic_target",
                "The generic 'cortex_m' target is selected.",
                "Connecting works for debugging; flash operations need the real target name "
                "(pyOCD target, e.g. stm32f407vg).",
            )
        )

    if facts.get("state") == "error" and not findings:
        findings.append(
            _finding(
                "error",
                "driver_error",
                "The probe driver is in an error state.",
                "probe_disconnect, replug the probe, then probe_connect again.",
            )
        )
    if not findings:
        findings.append(
            _finding(
                "info",
                "no_cause_found",
                "No session is open and nothing obvious blocks it.",
                "Call probe_connect, then get_app_log for the exact error.",
            )
        )
    order = {"error": 0, "warn": 1, "info": 2}
    findings.sort(key=lambda f: order.get(f["severity"], 3))
    return _result(findings[0]["code"], findings)


def _result(verdict: str, findings: list[dict[str, str]]) -> dict[str, Any]:
    return {"verdict": verdict, "findings": findings}
