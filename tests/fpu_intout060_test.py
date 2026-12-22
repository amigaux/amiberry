#!/usr/bin/env python3
"""Behavioral test for the FPSR of FMOVE.{B,W,L} FPn,<ea> on the 68060.

A real 68060 (measured on an A4000T, every FPCR exception disabled) converts
an out-of-range value to the largest integer of its sign and sets OPERR and
IOP; when the value is not an integer (70000.7 to a byte or word, -129.5 to
a byte, in every rounding mode) it also sets INEX2 and AINEX: FPSR 00002288.
An integer out of range (1e10, the largest extended), an infinity or a NaN
sets OPERR and IOP alone (00002080). A value in range that is not an integer
sets INEX2 and AINEX (00000208). Two cases follow the same rule but were not
measured: 127.5 to a byte rounding to nearest (128) and 3000000000.5 to a
long.

Boots headless A4000s on a small test Kickstart, tests/fpu_intout060_rom.S,
which runs each move with the FPSR cleared before it, and checks the FPSR
and the stored integer on the 68060 with the default and the exact FPU core.
The M68040 takes an OPERR exception for these moves and its FPSP sets OPERR
alone (tests/fpu_operr040_test.py); a 68882 and fpu_core=host are reported
only.

Usage: fpu_intout060_test.py <path-to-amiberry>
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
ROM_SOURCE = os.path.join(HERE, "fpu_intout060_rom.S")
ROM_SIZE = 512 * 1024
ROM_BASE = 0xf80000
RESULTS = 0x40000
SLOT = 0x10

RN, RZ, RM, RP = 0x00, 0x10, 0x20, 0x30
L_MEM, W_MEM, B_MEM, B_DN = range(4)

OPERR, INEX2, IOP, AINEX = 0x2000, 0x0200, 0x0080, 0x0008
OVER_INEXACT = OPERR | INEX2 | IOP | AINEX     # 00002288
OVER = OPERR | IOP                             # 00002080
INEXACT = INEX2 | AINEX                        # 00000208

V70000_7 = (0x400f0000, 0x88b8b333, 0x33333333)
M129_5 = (0xc0060000, 0x81800000, 0x00000000)
E10 = (0x40200000, 0x9502f900, 0x00000000)      # 1e10
XMAX = (0x7ffe0000, 0xffffffff, 0xffffffff)
PINF = (0x7fff0000, 0x00000000, 0x00000000)
QNAN = (0x7fff0000, 0xc0000000, 0x00000000)
V127_5 = (0x40050000, 0xff000000, 0x00000000)
V3E9_5 = (0x401e0000, 0xb2d05e00, 0x80000000)   # 3000000000.5

# name, operand, FPCR, kind, FPSR on a 68060, the destination long after the
# move (preset 5a5a5a5a; a word or byte move writes the high bytes)
CASES = [
    ("B 70000.7 RN", V70000_7, RN, B_MEM, OVER_INEXACT, 0x7f5a5a5a),
    ("B 70000.7 RZ", V70000_7, RZ, B_MEM, OVER_INEXACT, 0x7f5a5a5a),
    ("B 70000.7 RM", V70000_7, RM, B_MEM, OVER_INEXACT, 0x7f5a5a5a),
    ("B 70000.7 RP", V70000_7, RP, B_MEM, OVER_INEXACT, 0x7f5a5a5a),
    ("W 70000.7 RN", V70000_7, RN, W_MEM, OVER_INEXACT, 0x7fff5a5a),
    ("W 70000.7 RZ", V70000_7, RZ, W_MEM, OVER_INEXACT, 0x7fff5a5a),
    ("W 70000.7 RM", V70000_7, RM, W_MEM, OVER_INEXACT, 0x7fff5a5a),
    ("W 70000.7 RP", V70000_7, RP, W_MEM, OVER_INEXACT, 0x7fff5a5a),
    ("L 70000.7 RN", V70000_7, RN, L_MEM, INEXACT, 0x00011171),
    ("B -129.5 RN", M129_5, RN, B_MEM, OVER_INEXACT, 0x805a5a5a),
    ("B -129.5 RZ", M129_5, RZ, B_MEM, OVER_INEXACT, 0x805a5a5a),
    ("B -129.5 RM", M129_5, RM, B_MEM, OVER_INEXACT, 0x805a5a5a),
    ("B -129.5 RP", M129_5, RP, B_MEM, OVER_INEXACT, 0x805a5a5a),
    ("W -129.5 RN", M129_5, RN, W_MEM, INEXACT, 0xff7e5a5a),
    ("B -129.5 RN to Dn", M129_5, RN, B_DN, OVER_INEXACT, 0x5a5a5a80),
    ("B 1e10", E10, RN, B_MEM, OVER, 0x7f5a5a5a),
    ("W 1e10", E10, RN, W_MEM, OVER, 0x7fff5a5a),
    ("L 1e10", E10, RN, L_MEM, OVER, 0x7fffffff),
    ("B largest extended", XMAX, RN, B_MEM, OVER, 0x7f5a5a5a),
    ("B +inf", PINF, RN, B_MEM, OVER, 0x7f5a5a5a),
    ("B NaN", QNAN, RN, B_MEM, OVER, 0xc05a5a5a),
    ("B 127.5 RN (not measured)", V127_5, RN, B_MEM, OVER_INEXACT, 0x7f5a5a5a),
    ("L 3000000000.5 RN (not measured)", V3E9_5, RN, L_MEM, OVER_INEXACT, 0x7fffffff),
]

RUNS = [
    # name, CPU, FPU, extra config lines, checked
    ("68060 default", "68060", "68060", ["fpu_strict=false"], True),
    ("68060 exact", "68060", "68060", ["fpu_core=exact", "fpu_strict=false"], True),
    ("68030/68882 exact", "68030", "68882", ["fpu_core=exact", "fpu_strict=false"], False),
    ("68060 host", "68060", "68060", ["fpu_core=host", "fpu_strict=false"], False),
]

failures = []


def check(name, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + name + (f" ({detail})" if detail else ""), flush=True)
    if not condition:
        failures.append(name)


def assemble(work):
    tools = ["m68k-linux-gnu-as", "m68k-linux-gnu-ld", "m68k-linux-gnu-objcopy", "m68k-linux-gnu-nm"]
    if not all(shutil.which(t) for t in tools):
        return None, None
    obj, elf, binf = (os.path.join(work, n) for n in ("rom.o", "rom.elf", "rom.bin"))
    subprocess.run([tools[0], "-m68030", "-m68882", "-o", obj, ROM_SOURCE], check=True)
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
        check("embedded ROM bytes match tests/fpu_intout060_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
        check("embedded ROM labels match tests/fpu_intout060_rom.S",
              all(syms.get(k) == v for k, v in LABELS.items()))
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    base = LABELS["cases"] - ROM_BASE
    table = []
    for n in range(len(CASES) + 1):
        w = [int.from_bytes(code[base + n * 32 + i * 4:base + n * 32 + i * 4 + 4], "big") for i in range(5)]
        table.append((tuple(w[0:3]), w[3], w[4]))
    check("ROM case table matches CASES",
          table == [(c[1], c[2], c[3]) for c in CASES] + [((0, 0, 0), 0, 0xffffffff)])
    path = os.path.join(work, "fpu_intout060.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def read_results(emu):
    return [(emu.read32(RESULTS + n * SLOT), emu.read32(RESULTS + n * SLOT + 4)) for n in range(len(CASES))]


def run_one(binary, env, work, rom, name, cpu, fpu, extra):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", name)
    cfg = write_config(work, tag, rom, cpu, fpu, extra)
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
    work = tempfile.mkdtemp(prefix="amiberry-intout060-")
    env = dict(os.environ)
    # headless: no display, no session bus (a file dialog cannot reach the desktop)
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "AMIBERRY_CONFIG_DIR"):
        env.pop(var, None)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + os.path.join(work, "no-session-bus"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    keep = os.environ.get("FPU_INTOUT060_TEST_KEEP")
    try:
        rom = rom_image(work)
        for name, cpu, fpu, extra, checked in RUNS:
            results = run_one(binary, env, work, rom, name, cpu, fpu, extra)
            for (cname, _, _, _, fpsr_want, dest_want), (fpsr, dest) in zip(CASES, results):
                got = f"FPSR {fpsr:08x}, destination {dest:08x}"
                if not checked:
                    print(f"note {name}: {cname}: {got}")
                    continue
                ok = fpsr == fpsr_want and dest == dest_want
                check(f"{name}: {cname}", ok,
                      "" if ok else f"{got}, want FPSR {fpsr_want:08x}, destination {dest_want:08x}")
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} 68060 integer FMOVE FPSR check(s) failed")
    print("68060 integer FMOVE FPSR behavioral test passed")


LABELS = {"cases": 0xf801f0}
ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f900040000323c03ff429851c9fffc41f8000043fa00c6323c00ff20c951c9fffc43fa"
    "00b221c9001070004e7a0808088000014e7b080843fa00a221c9001047fa00b24bf90004000043f90003f800202b0010"
    "6b000074f23c900000000000f213d080223c5a5a5a5a2281f22b9000000cf23c8800000000004a80671a0c8000000001"
    "671a0c8000000002671af20178004e7122816016f21160004e71600ef21170004e716006f21178004e71f215a800f23c"
    "9000000000002b5100044bed001047eb00206000ff8823fc600df00d0000fff460fe58af00024e73302f000602800000"
    "0fff0080dead000023c00000fff060fe400f000088b8b333333333330000000000000002000000000000000000000000"
    "400f000088b8b333333333330000001000000002000000000000000000000000400f000088b8b3333333333300000020"
    "00000002000000000000000000000000400f000088b8b333333333330000003000000002000000000000000000000000"
    "400f000088b8b333333333330000000000000001000000000000000000000000400f000088b8b3333333333300000010"
    "00000001000000000000000000000000400f000088b8b333333333330000002000000001000000000000000000000000"
    "400f000088b8b333333333330000003000000001000000000000000000000000400f000088b8b3333333333300000000"
    "00000000000000000000000000000000c006000081800000000000000000000000000002000000000000000000000000"
    "c006000081800000000000000000001000000002000000000000000000000000c0060000818000000000000000000020"
    "00000002000000000000000000000000c006000081800000000000000000003000000002000000000000000000000000"
    "c006000081800000000000000000000000000001000000000000000000000000c0060000818000000000000000000000"
    "00000003000000000000000000000000402000009502f900000000000000000000000002000000000000000000000000"
    "402000009502f900000000000000000000000001000000000000000000000000402000009502f9000000000000000000"
    "000000000000000000000000000000007ffe0000ffffffffffffffff0000000000000002000000000000000000000000"
    "7fff0000000000000000000000000000000000020000000000000000000000007fff0000c00000000000000000000000"
    "0000000200000000000000000000000040050000ff000000000000000000000000000002000000000000000000000000"
    "401e0000b2d05e0080000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "ffffffff000000000000000000000000"
)

if __name__ == "__main__":
    main()
