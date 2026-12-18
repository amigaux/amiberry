#!/usr/bin/env python3
"""Behavioral test for when the 68060 takes an OVFL or UNFL exception that the
FPCR does not enable.

The 68060 has no denormalized results and no overflow default results in
hardware: it takes an UNFL (OVFL) exception for every underflow (overflow),
enabled or not, and the M68060 FPSP supplies the result (MC68060UM 6.6.4,
6.6.5; fpsp.s _fpsp_unfl, _fpsp_ovfl). With a floating-point data register
destination the exception is a pre-instruction exception reported at the
next floating-point instruction (format $0 frame, the stacked PC that
instruction's), the register is not changed, and an FSAVE before then saves
it in an EXCP frame instead (the FPSP's own t_catch2 relies on that). Only
FMOVE out (opclass 3) takes it at once, as a post-instruction exception
(format $3, with the effective address). This is the same whether the
exception is enabled or not (MC68060UM 6.6.5.2 for the enabled case).

Boots headless A4000s on a small test Kickstart, tests/fpu_unfl060_rom.S,
which runs each instruction followed by two integer instructions and the
next floating-point instruction, with no FPSP, and records the exception.
On the 68060 it checks the vector, the frame format, the stacked PC, how far
the integer instructions ran, FPIAR, the handler's FSAVE frame (EXCP, with
the vector) and that FP0 is not changed. The 68040 runs check that its
timing is the one this emulator had before: a disabled exception
(nonmaskable on the 68040 too) is taken at once as a post-instruction
exception, an enabled one at the next floating-point instruction.
Runs with fpu_core=host are informational: the host core holds a double and
raises no floating-point exception.

Usage: fpu_unfl060_test.py <path-to-amiberry>
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # no __pycache__ in the source tree
from fpu_fcmp_test import Emulator, write_config  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "fpu_unfl060_rom.S")
ROM_SIZE = 512 * 1024
ROM_BASE = 0xf80000
RESULTS = 0x40000
SLOT = 0x40
DEST = 0x3f800

UNFL, OVFL = 51, 53
MUL, MUL_FSAVE, OUT_S, DIV, MOV_FSAVE, MOV_FMOVEM, MOV_MEM, MEM_FMOVEM = 0, 1, 2, 3, 4, 5, 6, 7

TINY = (0x017f0000, 0x80000000, 0x00000001)      # 2^-16000 (1 + 2^-63)
TINY_EXACT = (0x017f0000, 0x80000000, 0x00000000)
P2_M400 = (0x3e6f0000, 0x80000000, 0x00000000)
P2_400 = (0x418f0000, 0x80000000, 0x00000000)
HUGE = (0x670f0000, 0x80000000, 0x00000000)      # 2^10000
P2_7000 = (0x5b570000, 0x80000000, 0x00000000)
S_TINY = (0x3f7a0000, 0x84000000, 0x00800000)    # a single denormal, inexact
S_HUGE = (0x40c70000, 0xc0000000, 0x00000000)    # 1.5 * 2^200
ONE_HALF = (0x3fff0000, 0xc0000000, 0x00000000)  # 1.5
D_TINY = (0x3bdb0000, 0x90000000, 0x00000004)    # 2^-1060 (1 + 2^-3 + 2^-61)
S_TINY_N = (0xbf730000, 0x80000000, 0x00000001)  # -2^-140 (1 + 2^-63)
D_HUGE = (0x43fe0000, 0xffffffff, 0xffffffff)    # just below 2^1024
S_MIN_N = (0xbf6a0000, 0x80000000, 0x00000000)   # -2^-149, the least single denormal
P2_128 = (0x407f0000, 0x80000000, 0x00000000)    # 2^128
ZERO = (0, 0, 0)

# name, operand 1 (FP0), operand 2 (FP1), FPCR, kind, the exception (vector or
# None), whether the FPCR enables it
CASES = [
    ("FMUL tiny, enables 0", TINY, P2_M400, 0x0000, MUL, UNFL, False),
    ("FMUL tiny, UNFL enabled", TINY_EXACT, P2_M400, 0x0800, MUL, UNFL, True),
    ("FMUL tiny, INEX2 enabled", TINY, P2_M400, 0x0200, MUL, UNFL, False),
    ("FMUL tiny, enables 0, FSAVE next", TINY, P2_M400, 0x0000, MUL_FSAVE, UNFL, False),
    ("FDIV tiny, enables 0", TINY, P2_400, 0x0000, DIV, UNFL, False),
    ("FMUL huge, enables 0", HUGE, P2_7000, 0x0000, MUL, OVFL, False),
    ("FMUL huge, OVFL enabled", HUGE, P2_7000, 0x1000, MUL, OVFL, True),
    ("FMUL huge, enables 0, FSAVE next", HUGE, P2_7000, 0x0000, MUL_FSAVE, OVFL, False),
    ("FMOVE.S out tiny, enables 0", S_TINY, ZERO, 0x0000, OUT_S, UNFL, False),
    ("FMOVE.S out huge, enables 0", S_HUGE, ZERO, 0x0000, OUT_S, OVFL, False),
    ("FMUL 1.5*1.5, enables 0", ONE_HALF, ONE_HALF, 0x0000, MUL, None, False),
    # rounding to single or double precision (FPCR 0x60: single, RM)
    ("FMOVE.X FP0,FP0 sgl RM tiny, FSAVE next", D_TINY, ZERO, 0x0060, MOV_FSAVE, UNFL, False),
    ("FMOVE.X FP0,FP0 dbl RM tiny, FMOVEM next", D_TINY, ZERO, 0x00a0, MOV_FMOVEM, UNFL, False),
    ("FMOVE.X FP0,FP0 sgl RN tiny, FMOVEM next", S_TINY_N, ZERO, 0x0040, MOV_FMOVEM, UNFL, False),
    ("FMOVE.X <mem>,FP0 dbl RM tiny", D_TINY, ZERO, 0x00a0, MOV_MEM, UNFL, False),
    ("FMOVE.X FP0,FP0 dbl RP huge, FMOVEM next", D_HUGE, ZERO, 0x00b0, MOV_FMOVEM, OVFL, False),
    # the M68060SP's FMOD/FREM with an infinite divisor: FMOVE.X <mem>,FP0 with
    # the caller's FPCR, then FMOVEM.X FP0 (store_fpreg)
    ("FMOVE.X <mem>,FP0 sgl RM -2^-149, FMOVEM next", ONE_HALF, S_MIN_N, 0x0060, MEM_FMOVEM, UNFL, False),
    ("FMOVE.X <mem>,FP0 sgl RN 2^128, FMOVEM next", ONE_HALF, P2_128, 0x0040, MEM_FMOVEM, OVFL, False),
]

RUNS = [
    # name, CPU and FPU, extra config lines, checked
    ("68060 default", "68060", ["fpu_strict=false"], True),
    ("68060 exact", "68060", ["fpu_core=exact", "fpu_strict=false"], True),
    ("68060 fpu_softfloat", "68060", ["fpu_softfloat=true", "fpu_strict=false"], True),
    ("68040 default", "68040", ["fpu_strict=false"], True),
    ("68040 exact", "68040", ["fpu_core=exact", "fpu_strict=false"], True),
    ("68060 host", "68060", ["fpu_core=host", "fpu_strict=false"], False),
]

failures = []


def check(name, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + name + (f" ({detail})" if detail else ""), flush=True)
    if not condition:
        failures.append(name)


def expected(cpu, case):
    """What the run must show: {field: value}."""
    _, op1, _, _, kind, vector, enabled = case
    if vector is None:
        return {"count": 0}
    if kind == OUT_S:
        # FMOVE out: post-instruction, at once, on both CPUs
        return {"count": 1, "word": 0x3000 | vector * 4, "pc": 4, "d1": 0, "ea": DEST}
    if cpu == "68060":
        if kind in (MUL_FSAVE, MOV_FSAVE):
            # pending until the FSAVE, which saves it: no exception
            return {"count": 0, "inline": vector}
        return {"count": 1, "word": vector * 4, "pc": 8, "d1": 2, "fp0": op1}
    if enabled:
        return {"count": 1, "word": vector * 4, "pc": 8, "d1": 2}
    return {"count": 1, "word": 0x3000 | vector * 4, "pc": 4, "d1": 0}


def judge(cpu, case, r):
    """A list of what is wrong (empty: as expected)."""
    want = expected(cpu, case)
    bad = []
    if r["count"] != want["count"]:
        bad.append(f"{r['count']} exception(s) taken, want {want['count']}")
    if want["count"]:
        if r["word"] != want["word"]:
            bad.append(f"format/vector {r['word']:04x}, want {want['word']:04x}")
        if r["pc"] != want["pc"]:
            bad.append(f"stacked PC at +{r['pc']:#x}, want +{want['pc']:#x}")
        if r["d1"] != want["d1"]:
            bad.append(f"D1 {r['d1']}, want {want['d1']}")
        if r["fpiar"] != 0:
            bad.append(f"FPIAR at +{r['fpiar']:#x}, want the instruction")
        if "ea" in want and r["ea"] != want["ea"]:
            bad.append(f"frame address {r['ea']:#x}, want {want['ea']:#x}")
        if cpu == "68060":
            f = r["hsave"]
            if (f >> 8) & 0xff != 0xe0 or f & 7 != want["word"] // 4 & 7:
                bad.append(f"handler FSAVE {f:08x}, want an EXCP frame (e0) for vector {want['word'] // 4}")
    if "inline" in want:
        f = r["inline"]
        if (f >> 8) & 0xff != 0xe0 or f & 7 != want["inline"] & 7:
            bad.append(f"FSAVE after the instruction {f:08x}, want an EXCP frame (e0) "
                       f"for vector {want['inline']}")
    if "fp0" in want and r["fp0"] != want["fp0"]:
        bad.append("FP0 " + " ".join(f"{w:08x}" for w in r["fp0"]) + ", want it unchanged")
    return bad


def describe(r):
    if not r["count"]:
        s = "no exception"
    else:
        s = (f"vector {r['word'] & 0xfff:#05x} format {r['word'] >> 12}, PC +{r['pc']:#x}, D1 {r['d1']}, "
             f"handler FSAVE {r['hsave']:08x}")
    if r["inline"]:
        s += f", FSAVE after it {r['inline']:08x}"
    return s + f", FPSR {r['fpsr']:08x}, FP0 " + " ".join(f"{w:08x}" for w in r["fp0"])


# ---------------------------------------------------------------- the run

def assemble(work):
    tools = ["m68k-linux-gnu-as", "m68k-linux-gnu-ld", "m68k-linux-gnu-objcopy", "m68k-linux-gnu-nm"]
    if not all(shutil.which(t) for t in tools):
        return None, None
    obj, elf, binf = (os.path.join(work, n) for n in ("rom.o", "rom.elf", "rom.bin"))
    subprocess.run([tools[0], "-m68040", "-o", obj, ROM_SOURCE], check=True)
    subprocess.run([tools[1], "-e", hex(ROM_BASE), f"-Ttext={ROM_BASE:#x}", "-o", elf, obj], check=True)
    subprocess.run([tools[2], "-O", "binary", elf, binf], check=True)
    syms = {}
    for line in subprocess.run([tools[3], elf], check=True, capture_output=True, text=True).stdout.splitlines():
        parts = line.split()
        if len(parts) == 3:
            syms[parts[2]] = int(parts[0], 16)
    with open(binf, "rb") as f:
        return f.read(), syms


def rom_image(work):
    code, syms = assemble(work)
    embedded = bytes.fromhex(ROM_HEX)
    if code is not None:
        check("embedded ROM bytes match tests/fpu_unfl060_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
        check("embedded ROM labels match tests/fpu_unfl060_rom.S",
              all(syms.get(k) == v for k, v in LABELS.items()))
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    base = LABELS["cases"] - ROM_BASE
    table = []
    for n in range(len(CASES) + 1):
        w = [int.from_bytes(code[base + n * 32 + i * 4:base + n * 32 + i * 4 + 4], "big") for i in range(8)]
        table.append((tuple(w[0:3]), tuple(w[3:6]), w[6], w[7]))
    check("ROM case table matches CASES",
          table == [(c[1], c[2], c[3], c[4]) for c in CASES] + [(ZERO, ZERO, 0, 0xffffffff)])
    path = os.path.join(work, "fpu_unfl060.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def signed(v):
    return v - (1 << 32) if v & 0x80000000 else v


def read_results(emu):
    out = []
    for n in range(len(CASES)):
        w = [emu.read32(RESULTS + n * SLOT + i * 4) for i in range(13)]
        out.append({"count": w[0], "word": w[1], "pc": signed(w[2]), "d1": w[3], "fpiar": signed(w[4]),
                    "hsave": w[5], "ea": w[6], "inline": w[7], "fpsr": w[8], "fp0": tuple(w[9:12]),
                    "dest": w[12]})
    return out


def run_one(binary, env, work, rom, name, cpu, extra):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", name)
    cfg = write_config(work, tag, rom, cpu, cpu, extra)
    emu = Emulator(binary, env, cfg, work, tag)
    try:
        emu.wait_done()
        return read_results(emu)
    finally:
        emu.quit()


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    binary = sys.argv[1]
    work = tempfile.mkdtemp(prefix="amiberry-unfl060-")
    env = dict(os.environ)
    # headless: no display, no session bus (a file dialog cannot reach the desktop)
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "AMIBERRY_CONFIG_DIR"):
        env.pop(var, None)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + os.path.join(work, "no-session-bus"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    keep = os.environ.get("FPU_UNFL060_TEST_KEEP")
    try:
        rom = rom_image(work)
        for name, cpu, extra, checked in RUNS:
            results = run_one(binary, env, work, rom, name, cpu, extra)
            for case, r in zip(CASES, results):
                if not checked:
                    print(f"note {name}: {case[0]}: {describe(r)}")
                    continue
                bad = judge(cpu, case, r)
                check(f"{name}: {case[0]}", not bad)
                if bad:
                    print(f"     {name}: {case[0]}: {describe(r)}")
                for line in bad:
                    print(f"     {name}: {case[0]}: wrong: {line}")
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} 68060 OVFL/UNFL exception timing check(s) failed")
    print("68060 OVFL/UNFL exception timing behavioral test passed")


LABELS = {"cases": 0xf802fc}
ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f900040000323c03ff429851c9fffc41f8000043fa01b2323c00ff20c951c9fffc43fa"
    "019e21c9001070004e7a0808088000014e7b080843fa018e21c9001041f800c043fa011a720720c951c9fffc47fa01ae"
    "4bf90004000043f90003f80045f90003e000202b001c6b0000e8f23c900000000000f213d080f22bd040000c22bc5a5a"
    "5a5a4292720041fa015420700c0023c80000fff849eb000cf22b90000018f23c8800000000004ed0f200042372015281"
    "f200010060000072f200042372015281f312f200010060000060f211640072015281f200010060000050f20000007201"
    "5281f312f211f0806000003ef200000072015281f211f0806000002ef213480072015281f20001006000001ef2144800"
    "72015281f211f0806000000ef200042072015281f2000100f22da8000020f23c900000000000f22df08000242b510030"
    "2b52001c4bed004047eb00206000ff1423fc600df00d0000fff460fe48e780a041f90003f000f31052957000302f0012"
    "2b400004202f000e90b90000fff82b4000082b41000cf200a40090b90000fff82b4000102b50001442ad0018302f0012"
    "0240f0000c40300066062b6f001400182f7c00f80228000e4cdf05014e7358af00024e73302f0006028000000fff0080"
    "dead000023c00000fff060fe00f801a800f801b800f801ca00f8021c00f801da00f801ec00f801fc00f8020c017f0000"
    "80000000000000013e6f000080000000000000000000000000000000017f000080000000000000003e6f000080000000"
    "000000000000080000000000017f000080000000000000013e6f000080000000000000000000020000000000017f0000"
    "80000000000000013e6f000080000000000000000000000000000001017f00008000000000000001418f000080000000"
    "000000000000000000000003670f000080000000000000005b57000080000000000000000000000000000000670f0000"
    "80000000000000005b57000080000000000000000000100000000000670f000080000000000000005b57000080000000"
    "0000000000000000000000013f7a00008400000000800000000000000000000000000000000000000000000240c70000"
    "c00000000000000000000000000000000000000000000000000000023fff0000c0000000000000003fff0000c0000000"
    "0000000000000000000000003bdb0000900000000000000400000000000000000000000000000060000000043bdb0000"
    "9000000000000004000000000000000000000000000000a000000005bf73000080000000000000010000000000000000"
    "0000000000000040000000053bdb00009000000000000004000000000000000000000000000000a00000000643fe0000"
    "ffffffffffffffff000000000000000000000000000000b0000000053fff0000c000000000000000bf6a000080000000"
    "0000000000000060000000073fff0000c000000000000000407f00008000000000000000000000400000000700000000"
    "000000000000000000000000000000000000000000000000ffffffff"
)

if __name__ == "__main__":
    main()
