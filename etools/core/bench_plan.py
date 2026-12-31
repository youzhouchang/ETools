"""Serializable device groups and bounded, project-local Lua test plans."""

from __future__ import annotations

from etools.core import script_store
from etools.core.lua_host import LuaHost

SLOTS = ("serial", *(f"serial{i}" for i in range(2, 9)))
MAX_SOURCE_BYTES = 200 * 1024


def valid_name(text, limit=64):
    return (
        isinstance(text, str)
        and 0 < len(text) <= limit
        and text.strip() == text
        and text.isprintable()
    )


def validate_bench(ws):
    groups = ws.get("groups", {})
    if not isinstance(groups, dict) or any(
        slot not in SLOTS or not valid_name(group, 32) for slot, group in groups.items()
    ):
        raise ValueError("Invalid device group")
    suites = ws.get("suites", {})
    if not isinstance(suites, dict) or len(suites) > 32:
        raise ValueError("Invalid suite library")
    for name, plan in suites.items():
        if not valid_name(name):
            raise ValueError("Invalid suite name")
        validate_plan(plan, stored=True)


def validate_plan(plan, *, stored=False):
    if not isinstance(plan, dict) or set(plan) - {"cases", "repeat", "timeout_s", "fail_fast"}:
        raise ValueError("Unknown test plan setting")
    cases = plan.get("cases")
    repeat = plan.get("repeat", 1)
    timeout = plan.get("timeout_s", 10)
    if (
        not isinstance(cases, list)
        or not 1 <= len(cases) <= 32
        or type(repeat) is not int
        or not 1 <= repeat * len(cases) <= 1000
    ):
        raise ValueError("Provide 1..32 cases and at most 1000 runs")
    if type(timeout) is not int or not 1 <= timeout <= 60:
        raise ValueError("Use timeout_s between 1 and 60")
    if type(plan.get("fail_fast", False)) is not bool:
        raise ValueError("Invalid fail_fast flag")
    for case in cases:
        if (
            not isinstance(case, dict)
            or set(case) - {"name", "label", "expect", "source"}
            or not all(isinstance(v, str) for v in case.values())
            or ("name" in case) == ("source" in case)
            or ("source" in case and (stored or not case["source"].strip()))
            or ("name" in case and not valid_name(case["name"], 160))
            or len(case.get("expect", "")) > 1024
            or len(case.get("label", "")) > 128
        ):
            raise ValueError(
                "Invalid case. Use a saved name or inline Lua and optional label/expect"
            )


def prepare(plan):
    """Snapshot and compile *all* scripts before the first side effect."""
    validate_plan(plan)
    checked = []
    for case in plan["cases"]:
        label = case.get("label") or case.get("name", "inline")
        source = case.get("source")
        if source is None:
            source = script_store.load_script(case["name"])
        if len(source.encode()) > MAX_SOURCE_BYTES:
            raise ValueError(f"{label}: script exceeds 200 KiB")
        error = LuaHost.check_syntax(source)
        if error:
            raise ValueError(f"{label}: Lua syntax error: {error}")
        checked.append((label, source, case.get("expect", "")))
    return checked


class GroupWindow:
    """First matching reception per slot after a shared host-side marker."""

    def __init__(self, group, slots, marker, pattern=b"", window_ms=2000):
        if not group or not slots or len(pattern) > 256 or not 1 <= window_ms <= 60000:
            raise ValueError("Check group, pattern (0–256 bytes) and window (1–60000 ms)")
        self.group = group
        self.marker = marker
        self.deadline = marker.elapsed_us + window_ms * 1000
        self.pattern = pattern
        self.slots = tuple(slots)
        self.matches = {}
        self.tails = {}
        self.errors = {}

    def feed(self, event):
        slot = event.slot
        if (
            event.seq <= self.marker.seq
            or not self.marker.elapsed_us <= event.elapsed_us <= self.deadline
            or event.source != "serial"
            or event.direction != "RX"
            or not event.data
            or event.group != self.group
            or slot not in self.slots
            or slot in self.matches
            or slot in self.errors
        ):
            return
        key = (slot, event.peer, event.session)
        tail = self.tails.get(key, b"")
        if (
            self.pattern not in event.data
            and self.pattern not in tail + event.data[: len(self.pattern)]
        ):
            n = len(self.pattern) - 1
            if n:
                self.tails[key] = (tail + event.data[-n:])[-n:]
            return
        self.matches[slot] = dict(
            seq=event.seq,
            peer=event.peer,
            delay_ms=(event.elapsed_us - self.marker.elapsed_us) / 1000,
        )

    def result(self):
        times = [row["delay_ms"] for row in self.matches.values()]
        return dict(
            group=self.group,
            after_seq=self.marker.seq,
            matches=dict(self.matches),
            missing=[s for s in self.slots if s not in self.matches],
            errors=dict(self.errors),
            skew_ms=round(max(times) - min(times), 3) if len(times) > 1 else None,
        )
