#!/usr/bin/env python3
"""Behavioral test for FPU state that a guest kernel saves and restores.

Boots headless A4000s on a small test Kickstart, tests/fpu_state_rom.S, and
checks, on a 68030 with a 68882 and with a 68881, a 68040 and a 68060, with
fpu_strict off and on:

- extended moves are bit-exact in every rounding mode: FMOVEM.X load and
  store (FPCR RN, RZ, RM, RP in extended precision, RP in single and in
  double precision), FMOVE.X load and store (extended precision), and 64
  FMOVEM.X load/store cycles, in supervisor and in user mode, for operands
  that fit a double and for ones that need all 64 mantissa bits or the
  extended exponent range;
- FPIAR (MC68881/MC68882 User's Manual 2.4, MC68040UM 9.2.4, MC68060UM
  6.1.4): the 68881/68882 loads it for an arithmetic instruction only when an
  arithmetic exception is enabled in the FPCR, the 68040 and 68060 for every
  instruction that can raise one; FMOVEM and control register moves never;
- an enabled DZ, OPERR or OVFL exception is taken once, through its vector
  (50, 52, 53), at the next floating-point instruction;
- the FSAVE frame of a reset FPU is a null frame (version byte 0 on the
  68881/68882, MC68881UM 6.4.2; format byte 0 on the 68040 and 68060).

The legacy key fpu_softfloat=true is run as well (it selects the exact core).
Runs with fpu_core=host are informational: the host core holds a double, has
no 64-bit mantissa and raises no enabled exception.
With AMIBERRY_BASELINE_BIN set, the same runs are made on that binary and
their failures listed (informational).

Usage: fpu_state_test.py <path-to-amiberry>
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
ROM_SOURCE = os.path.join(HERE, "fpu_state_rom.S")
ROM_SIZE = 512 * 1024
ROM_BASE = 0xf80000

RESULTS = 0x40000
FPCRS = [("RN", 0x00), ("RZ", 0x10), ("RM", 0x20), ("RP", 0x30), ("RP single", 0x70), ("RP double", 0xb0)]
PATS = [
    (0x3fff0000, 0x80000000, 0x12300000),
    (0xbffe0000, 0xaaaaaaaa, 0xaaaaa800),
    (0x40000000, 0xc90fdaa2, 0x2168c235),
    (0x3fff0000, 0xffffffff, 0xffffffff),
    (0x7ffe0000, 0x80000000, 0x00000001),
    (0x00010000, 0x80000000, 0x00000800),
]
# name, FPCR enable bit, vector offset
EXCEPTIONS = [("DZ (1/0)", 0x0400, 50 * 4), ("OPERR (0/0)", 0x2000, 52 * 4), ("OVFL (max*max)", 0x1000, 53 * 4)]

RUNS = [
    # name, cpu, fpu, extra config lines, checked
    ("68030/68882 default", "68030", "68882", ["fpu_strict=false"], True),
    ("68030/68882 default strict", "68030", "68882", ["fpu_strict=true"], True),
    ("68030/68882 fpu_softfloat", "68030", "68882", ["fpu_softfloat=true", "fpu_strict=false"], True),
    ("68030/68881 default", "68030", "68881", ["fpu_strict=false"], True),
    ("68040 default", "68040", "68040", ["fpu_strict=false"], True),
    ("68040 default strict", "68040", "68040", ["fpu_strict=true"], True),
    ("68060 default", "68060", "68060", ["fpu_strict=false"], True),
    ("68060 default strict", "68060", "68060", ["fpu_strict=true"], True),
    ("68060 fpu_softfloat", "68060", "68060", ["fpu_softfloat=true", "fpu_strict=false"], True),
    ("68030/68882 host", "68030", "68882", ["fpu_core=host", "fpu_strict=false"], False),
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
        check("embedded ROM bytes match tests/fpu_state_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
        check("embedded ROM labels match tests/fpu_state_rom.S",
              all(syms.get(k) == v for k, v in LABELS.items()))
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    path = os.path.join(work, "fpu_state.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def read_results(emu):
    r = {}
    r["fsave0"] = tuple(emu.read32(RESULTS + i * 4) for i in range(4))
    r["fsave1"] = emu.read32(RESULTS + 0x100)
    r["fpiar"] = tuple(emu.read32(RESULTS + 0x200 + i * 4) for i in range(7))
    r["exc"] = [tuple(emu.read32(RESULTS + 0x300 + n * 0x20 + i * 4) for i in range(7))
                for n in range(len(EXCEPTIONS))]
    for mode, base in (("supervisor", 0x1000), ("user", 0x2000)):
        for f in range(len(FPCRS)):
            for p in range(len(PATS)):
                a = RESULTS + base + (f * len(PATS) + p) * 0x40
                words = [emu.read32(a + i * 4) for i in range(10)]
                r[(mode, f, p)] = (tuple(words[0:3]), tuple(words[3:6]), tuple(words[6:9]), words[9])
    return r


def fmt(v):
    return " ".join(f"{w:08x}" for w in v)


def judge(r, fpu):
    """A list of (check name, ok, detail lines)."""
    out = []
    bad = []
    for mode in ("supervisor", "user"):
        for f, (fname, _) in enumerate(FPCRS):
            for p, pat in enumerate(PATS):
                fmovem, fmove, cycles, _ = r[(mode, f, p)]
                if fmovem != pat:
                    bad.append(f"{mode} {fname} {fmt(pat)}: FMOVEM.X in/out {fmt(fmovem)}")
                if cycles != pat:
                    bad.append(f"{mode} {fname} {fmt(pat)}: 64 FMOVEM.X cycles {fmt(cycles)}")
                if f < 4 and fmove != pat:
                    bad.append(f"{mode} {fname} {fmt(pat)}: FMOVE.X in/out {fmt(fmove)}")
    out.append(("extended moves bit-exact in RN/RZ/RM/RP (FMOVEM.X, FMOVE.X, 64 cycles; "
                f"supervisor and user; {2 * len(FPCRS) * len(PATS)} operands)", not bad, bad))

    f3a, f3b, f3c = LABELS["f3a"], LABELS["f3b"], LABELS["f3c"]
    fp = r["fpiar"]
    if fpu in ("68881", "68882"):
        want = (0x11111111, f3a, f3b, f3b, 0x22222222, 0x33333333, f3c)
        rule = "68881/68882: FPIAR loaded only with an exception enabled"
    else:
        want = (f3a, f3a, f3b, f3b, 0x22222222, f3c, f3c)
        rule = f"{fpu}: FPIAR loaded by every arithmetic instruction"
    names = ["FMOVE.X, none enabled", "", "FMOVE.X, OVFL enabled", "", "after FMOVEM.X", "FADD.X, none enabled", ""]
    bad = [f"{names[i]}: {fp[i]:08x} want {want[i]:08x}" for i in (0, 2, 4, 5) if fp[i] != want[i]]
    out.append((rule + "; never by FMOVEM", not bad, bad))

    for n, (ename, _, vec) in enumerate(EXCEPTIONS):
        count, frame, pc, fsave, op, nxt, fpsr = r["exc"][n]
        detail = [f"taken {count}, frame word {frame:04x}, stacked PC {pc:08x} (op {op:08x}, next FP {nxt:08x}), "
                  f"FSAVE {fsave:08x}, FPSR {fpsr:08x}"]
        ok = count == 1 and (frame & 0xfff) == vec and pc == nxt
        out.append((f"enabled {ename}: vector {vec // 4} taken once, at the next FP instruction", ok, detail))

    f0 = r["fsave0"][0]
    null = (f0 >> 24) == 0 if fpu in ("68881", "68882") else ((f0 >> 8) & 0xff) == 0 if fpu == "68060" else f0 == 0
    out.append(("FSAVE of a reset FPU is a null frame", null,
                [f"reset {fmt(r['fsave0'])}, after one instruction {r['fsave1']:08x}"]))
    return out


def run_one(binary, env, work, rom, name, cpu, fpu, extra, label):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"{label}_{name}")
    cfg = write_config(work, tag, rom, cpu, fpu, extra)
    emu = Emulator(binary, env, cfg, work, tag)
    try:
        emu.wait_done()
        return read_results(emu)
    finally:
        emu.quit()


def report(tag, results, fpu, checked):
    for cname, ok, detail in judge(results, fpu):
        if checked:
            check(f"{tag}: {cname}", ok)
        else:
            print(f"note {tag}: {cname}: {'as on a real FPU' if ok else 'differs'}")
        for line in detail if (not ok or "FSAVE" in cname or "enabled" in cname) else []:
            print(f"     {tag}: {line}")


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    binary = sys.argv[1]
    work = tempfile.mkdtemp(prefix="amiberry-fpustate-")
    env = dict(os.environ)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    env.pop("AMIBERRY_CONFIG_DIR", None)
    keep = os.environ.get("FPU_STATE_TEST_KEEP")
    baseline = os.environ.get("AMIBERRY_BASELINE_BIN")
    try:
        rom = rom_image(work)
        for name, cpu, fpu, extra, checked in RUNS:
            res = run_one(binary, env, work, rom, name, cpu, fpu, extra, "test")
            report(name, res, fpu, checked)
            if baseline:
                ref = run_one(baseline, env, work, rom, name, cpu, fpu, extra, "base")
                report("baseline " + name, ref, fpu, False)
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} FPU state check(s) failed")
    print("FPU state behavioral test passed")


LABELS = {"f3a": 0xf80174, "f3b": 0xf80194, "f3c": 0xf801ce}
ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f900040000323c0bff429851c9fffc41f8000043fa02b0323c00ff20c951c9fffc43fa"
    "029c21c9001070004e7a0808088000014e7b080843fa028c21c9001041f900040000f310f23c40800000000141f90004"
    "0100f310f35049f900040200f23c900000000000f23c408000000001f23c840011111111f2000480f214a40041fafff6"
    "29480004f23c900000001000f23c840011111111f2000480f22ca400000841fafff42948000cf23c84002222222241f9"
    "0003f000f210f040f22ca4000010f23c900000000000f23c840033333333f2000522f22ca400001441fafff429480018"
    "41f800c043fa01a6720620c951c9fffc4bf900040300f23c900000000000f23c408000000001f23c410000000000f23c"
    "880000000000f23c900000000400f20008a04e71f2800000f23c90000000000041faffec2b48001041faffea2b480014"
    "4bf900040320f23c900000000000f23c410000000000f23c880000000000f23c900000002000f20009204e71f2800000"
    "f23c90000000000041faffec2b48001041faffea2b4800144bf900040340f23c900000000000f239d04000f803e8f23c"
    "880000000000f23c900000001000f20004a34e71f2800000f23c90000000000041faffec2b48001041faffea2b480014"
    "f23c90000000000049f9000410006100002441f90001e0004e60027cdfff49f9000420006100000e23fc600df00d0000"
    "fff460fe45fa00ee760047fa01007800f2129000f23c880000000000f213d080f214f08020120280000000c06610f213"
    "4880f22ca8000024f22c6880000c29530018296b0004001c296b0008002041ec00187a3ff210d020f210f02051cdfff6"
    "f23c90000000000049ec004047eb000c52840c84000000066600ff96588a52830c83000000066600ff824e755295302f"
    "000602800000ffff2b4000042b6f0002000841f90003f000f3102b50000cf22da800001841fa0026f3504e7358af0002"
    "4e73302f0006028000000fff0080dead000023c00000fff060fe00000000000000000000000000007ffe0000ffffffff"
    "ffffffff0000000000000010000000200000003000000070000000b03fff00008000000012300000bffe0000aaaaaaaa"
    "aaaaa80040000000c90fdaa22168c2353fff0000ffffffffffffffff7ffe000080000000000000010001000080000000"
    "00000800"
)

if __name__ == "__main__":
    main()
