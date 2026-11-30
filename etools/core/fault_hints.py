"""Plain-language reading of a decoded Cortex-M fault.

The rules follow the ARMv7-M / ARMv8-M fault status register descriptions. They turn
the set bits into the likely cause so an agent does not have to recall the manual.
"""

from __future__ import annotations

from collections.abc import Iterable

_HINTS: dict[str, str] = {
    "UFSR.DIVBYZERO": "Integer division by zero (the core traps it because CCR.DIV_0_TRP is set).",
    "UFSR.UNALIGNED": "Unaligned memory access with trapping enabled (CCR.UNALIGN_TRP), or "
    "an unaligned access to LDM/STM/LDRD.",
    "UFSR.UNDEFINSTR": "Undefined instruction: execution reached data or garbage (corrupted "
    "return address / function pointer) or an instruction this core does not have.",
    "UFSR.INVSTATE": "Invalid execution state: a branch target had bit 0 clear (Thumb bit), "
    "typically a bad function pointer or a corrupted return address.",
    "UFSR.INVPC": "Invalid PC load on exception return: corrupted stacked frame or bad "
    "EXC_RETURN value.",
    "UFSR.NOCP": "Coprocessor access while disabled: floating-point code ran without enabling "
    "the FPU (set CP10/CP11 in CPACR at startup).",
    "UFSR.STKOF": "Stack overflow detected by the hardware stack limit (ARMv8-M).",
    "BFSR.IBUSERR": "Instruction fetch bus error: the PC points to memory that does not exist "
    "or is not accessible.",
    "BFSR.PRECISERR": "Precise data bus error: the faulting instruction is the stacked PC and "
    "BFAR (when valid) is the address it accessed.",
    "BFSR.IMPRECISERR": "Imprecise bus error: a buffered write failed after the instruction "
    "finished, so the stacked PC is NOT the culprit. Set ACTLR.DISDEFWBUF to make it precise.",
    "BFSR.STKERR": "Bus error while stacking the exception frame: SP points to invalid memory "
    "(stack overflow or corrupted SP).",
    "BFSR.UNSTKERR": "Bus error while unstacking on exception return: SP was changed in the "
    "handler or the stacked frame is gone.",
    "BFSR.LSPERR": "Bus error during lazy FPU state preservation.",
    "MMFSR.IACCVIOL": "MPU / execute-never violation fetching an instruction.",
    "MMFSR.DACCVIOL": "MPU data access violation; MMFAR (when valid) is the address.",
    "MMFSR.MSTKERR": "MPU violation while stacking: the stack region is not accessible "
    "(overflow or misconfigured MPU).",
    "MMFSR.MUNSTKERR": "MPU violation while unstacking on exception return.",
    "HFSR.FORCED": "A configurable fault (MemManage / BusFault / UsageFault) was escalated to "
    "HardFault: the CFSR bits above are the real cause.",
    "HFSR.VECTTBL": "Bus error reading the vector table during exception entry: VTOR points "
    "to invalid memory or the table is missing.",
    "HFSR.DEBUGEVT": "A debug event caused the HardFault.",
}


def describe_address(address: int) -> str:
    """What a data address most likely is."""
    if address == 0:
        return "address 0: a NULL pointer was dereferenced"
    if address < 0x1000:
        return "a tiny address: probably a NULL pointer plus a structure offset"
    if address >= 0xFFFF_0000:
        return "top of the address space: an uninitialised or -1 pointer"
    if 0x2000_0000 <= address < 0x2800_0000:
        return "SRAM region"
    if 0x4000_0000 <= address < 0x6000_0000:
        return "peripheral region: the peripheral clock may be disabled or the register absent"
    if 0x6000_0000 <= address < 0xA000_0000:
        return "external memory / FMC region: the controller may not be configured"
    if 0xE000_0000 <= address:
        return "core system area (needs privileged access)"
    if 0x0800_0000 <= address < 0x1000_0000:
        return "flash region"
    return "an address outside the usual memory regions"


def explain_fault(
    flags: Iterable[str],
    *,
    mmfar: int | None = None,
    bfar: int | None = None,
    pc_symbol: str = "",
    stacked_pc_symbol: str = "",
    lr: int | None = None,
) -> list[str]:
    """Sentences explaining the asserted fault bits, most informative first."""
    names = list(flags)
    out: list[str] = []
    if "HFSR.FORCED" in names and not any(
        n.startswith(("MMFSR.", "BFSR.", "UFSR.")) for n in names
    ):
        out.append(_HINTS["HFSR.FORCED"] + " (CFSR is clear; read it before it is cleared.)")
    for name in names:
        hint = _HINTS.get(name)
        if hint and not (name == "HFSR.FORCED" and out):
            out.append(f"{name}: {hint}")
    if bfar is not None:
        out.append(f"BFAR 0x{bfar:08X}: {describe_address(bfar)}.")
    if mmfar is not None:
        out.append(f"MMFAR 0x{mmfar:08X}: {describe_address(mmfar)}.")
    if stacked_pc_symbol:
        precise = "BFSR.IMPRECISERR" not in names
        out.append(
            f"Faulting instruction (stacked PC) is in {stacked_pc_symbol}"
            + ("." if precise else ", but the fault is imprecise so the real culprit is earlier.")
        )
    elif pc_symbol:
        out.append(f"The core stopped in {pc_symbol}.")
    if lr is not None and (lr & 0xFF00_0000) == 0xFF00_0000:
        mode = "PSP (thread mode, task stack)" if lr & 0x4 else "MSP"
        origin = "thread" if lr & 0x8 else "handler"
        out.append(f"EXC_RETURN 0x{lr:08X}: the fault interrupted {origin} code using {mode}.")
    if not out:
        out.append("No fault bits are set; the core may have stopped for another reason.")
    return out
