#!/usr/bin/env python3
"""Behavioral test for the 68040 FSAVE frame of an integer FMOVE OPERR.

On a 68040, FMOVE.{B,W,L} FPn,<ea> of a value that does not fit the integer
takes the OPERR exception even with every FPCR exception disabled, and the
M68040 FPSP (x_operr.sa) stores the result from the unimplemented-instruction
FSAVE frame: for a NaN source the upper mantissa long of ETEMP, otherwise a
value decided from FPTEMP alone, which the 68040 loads with the conversion
image (x_operr.sa notes 1 and 2): the source's sign, exponent $4000 + (true
exponent - 31) for a long (- 15 word, - 7 byte), mantissa the integer rounded
by the FPCR mode as a 64-bit two's complement (-2^31: ffffffff 80000000).

Boots headless A4000s with a 68040 on a small test Kickstart,
tests/fpu_operr040_rom.S, which runs the cases below with no FPSP and saves
the frame in its OPERR handler, and checks for each case: whether the
exception was taken; for a taken one the frame (unimplemented frame, E1 and T
set, CMDREG1B, STAG, the FPTEMP image) and the value the FPSP's decision
(x_operr.sa operr_long/word/byte, modelled below) would store from it, which
must be the largest integer of the source's sign (or ETEMP's upper long for a
NaN); for one not taken the stored integer. The exact FPU core is checked;
fpu_core=host takes no OPERR exception and is reported only.

Usage: fpu_operr040_test.py <path-to-amiberry>
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction

sys.dont_write_bytecode = True  # no __pycache__ in the source tree
from fpu_fcmp_test import Emulator, write_config  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "fpu_operr040_rom.S")
ROM_SIZE = 512 * 1024
ROM_BASE = 0xf80000
RESULTS = 0x40000

RN, RZ, RM, RP = 0x00, 0x10, 0x20, 0x30
L_MEM, W_MEM, B_MEM, L_DN, L_DBL = range(5)
EXT = {L_MEM: 0x6000, L_DN: 0x6000, L_DBL: 0x6000, W_MEM: 0x7000, B_MEM: 0x7800}

# name, operand (extended; for L_DBL the double in the first two longs), FPCR,
# kind, value stored (the FPSP's for a taken exception; None: report only),
# exception taken
CASES = [
    ("L +2718281828.46", (0x401e0000, 0xa205b064, 0x7583f800), RN, L_MEM, 0x7fffffff, True),
    ("L -3e9", (0xc01e0000, 0xb2d05e00, 0x00000000), RN, L_MEM, 0x80000000, True),
    ("L +1e30", (0x40620000, 0xc9f2c9cd, 0x04675000), RN, L_MEM, 0x7fffffff, True),
    ("L +inf", (0x7fff0000, 0x00000000, 0x00000000), RN, L_MEM, 0x7fffffff, True),
    ("L -inf", (0xffff0000, 0x00000000, 0x00000000), RN, L_MEM, 0x80000000, True),
    ("L +2147483647.5 RN", (0x401d0000, 0xffffffff, 0x00000000), RN, L_MEM, 0x7fffffff, True),
    ("L -2^31", (0xc01e0000, 0x80000000, 0x00000000), RN, L_MEM, 0x80000000, False),
    ("L -2147483648.5 RN", (0xc01e0000, 0x80000000, 0x80000000), RN, L_MEM, 0x80000000, False),
    ("L -2147483649", (0xc01e0000, 0x80000001, 0x00000000), RN, L_MEM, 0x80000000, True),
    ("L +2147483647.25 RP", (0x401d0000, 0xfffffffe, 0x80000000), RP, L_MEM, 0x7fffffff, True),
    ("L -2147483648.25 RM", (0xc01e0000, 0x80000000, 0x40000000), RM, L_MEM, 0x80000000, True),
    ("L +2147483647.75 RZ", (0x401d0000, 0xffffffff, 0x80000000), RZ, L_MEM, 0x7fffffff, False),
    ("L -3e9 to Dn", (0xc01e0000, 0xb2d05e00, 0x00000000), RN, L_DN, 0x80000000, True),
    ("L +3e9 to Dn", (0x401e0000, 0xb2d05e00, 0x00000000), RN, L_DN, 0x7fffffff, True),
    ("W +100000", (0x400f0000, 0xc3500000, 0x00000000), RN, W_MEM, 0x7fff, True),
    ("W -100000", (0xc00f0000, 0xc3500000, 0x00000000), RN, W_MEM, 0x8000, True),
    ("W +32767.5 RN", (0x400d0000, 0xffff0000, 0x00000000), RN, W_MEM, 0x7fff, True),
    ("W -32768", (0xc00e0000, 0x80000000, 0x00000000), RN, W_MEM, 0x8000, False),
    ("W -32769", (0xc00e0000, 0x80010000, 0x00000000), RN, W_MEM, 0x8000, True),
    ("W -inf", (0xffff0000, 0x00000000, 0x00000000), RN, W_MEM, 0x8000, True),
    ("B +300", (0x40070000, 0x96000000, 0x00000000), RN, B_MEM, 0x7f, True),
    ("B -300", (0xc0070000, 0x96000000, 0x00000000), RN, B_MEM, 0x80, True),
    ("B +127.5 RN", (0x40050000, 0xff000000, 0x00000000), RN, B_MEM, 0x7f, True),
    ("B -128", (0xc0060000, 0x80000000, 0x00000000), RN, B_MEM, 0x80, False),
    ("B -129", (0xc0060000, 0x81000000, 0x00000000), RN, B_MEM, 0x80, True),
    ("B +inf", (0x7fff0000, 0x00000000, 0x00000000), RN, B_MEM, 0x7f, True),
    ("L extended NaN", (0x7fff0000, 0xffffffff, 0xffffffff), RN, L_MEM, 0xffffffff, True),
    ("L double NaN (FMOVE.D)", (0x7fffffff, 0xffffffff, 0x00000000), RN, L_DBL, None, True),
]

RUNS = [
    # name, extra config lines, checked
    ("68040 default", ["fpu_strict=false"], True),
    ("68040 default strict", ["fpu_strict=true"], True),
    ("68040 exact", ["fpu_core=exact", "fpu_strict=false"], True),
    ("68040 fpu_softfloat", ["fpu_softfloat=true", "fpu_strict=false"], True),
    ("68040 host", ["fpu_core=host", "fpu_strict=false"], False),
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
        check("embedded ROM bytes match tests/fpu_operr040_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
        check("embedded ROM labels match tests/fpu_operr040_rom.S",
              all(syms.get(k) == v for k, v in LABELS.items()))
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    base = LABELS["cases"] - ROM_BASE
    table = []
    for n in range(len(CASES)):
        words = [int.from_bytes(code[base + n * 32 + i * 4:base + n * 32 + i * 4 + 4], "big") for i in range(6)]
        table.append((tuple(words[0:3]), words[3], words[4], words[5]))
    check("ROM case table matches CASES",
          table == [(op, fpcr, kind, EXT[kind]) for _, op, fpcr, kind, _, _ in CASES])
    path = os.path.join(work, "fpu_operr040.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def value_of(op):
    """The exact value of an extended operand (None for inf/NaN)."""
    exp = (op[0] >> 16) & 0x7fff
    if exp == 0x7fff:
        return None
    mant = (op[1] << 32) | op[2]
    v = Fraction(mant, 1 << 63) * Fraction(2) ** (exp - 0x3fff)
    return -v if op[0] & 0x80000000 else v


def round_int(v, fpcr):
    fl = v.numerator // v.denominator
    frac = v - fl
    if frac == 0:
        return fl
    mode = fpcr & 0x30
    if mode == RZ:
        return fl if v > 0 else fl + 1
    if mode == RM:
        return fl
    if mode == RP:
        return fl + 1
    if frac > Fraction(1, 2) or (frac == Fraction(1, 2) and fl & 1):
        return fl + 1
    return fl


def expected_fptemp(op, fpcr, kind):
    """(sign/exponent word, mantissa or None when not defined) of the 68040's FPTEMP."""
    sign = op[0] & 0x80000000
    exp = (op[0] >> 16) & 0x7fff
    if exp == 0x7fff:
        return sign >> 16 | 0x7fff, None
    adjust = {W_MEM: 14, B_MEM: 6}.get(kind, 30)
    ex = (sign >> 16) | (exp - adjust)
    n = round_int(value_of(op), fpcr)
    return ex, (n & (2 ** 64 - 1)) if abs(n) < 2 ** 63 else None


def frame_fields(frame):
    """Fields of an FSAVE frame (bytes) by their offsets from its end (M68040 FPSP fpsp.h)."""
    size = frame[1] + 4
    def at(off, n):
        return int.from_bytes(frame[size + off:size + off + n], "big")
    return {
        "version": frame[0], "size": size,
        "stag": at(-40, 1) & 0xe0, "cmdreg1b": at(-36, 2), "dtag": at(-32, 1) & 0xe0,
        "e1": (at(-28, 1) >> 2) & 1, "e3": (at(-28, 1) >> 1) & 1, "t": (at(-27, 1) >> 4) & 1,
        "fptemp": (at(-24, 4), at(-20, 4), at(-16, 4)), "etemp": (at(-12, 4), at(-8, 4), at(-4, 4)),
    }


def fpsp_store(f):
    """The value the M68040 FPSP's fpsp_operr (x_operr.sa) stores for this frame, sized."""
    size = (f["cmdreg1b"] >> 10) & 7
    nbytes = {0: 4, 4: 2, 6: 1}[size]
    def sized(d0):  # operr_store/mem_write: the first nbytes of d0
        return d0 >> (8 * (4 - nbytes))
    ex, hi, lo = f["fptemp"][0] >> 16, f["fptemp"][1], f["fptemp"][2]
    def store_max():
        return sized(0x80000000 if ex & 0x8000 else 0x7fffffff)
    def check_upper():  # 0: incorrectly signalled
        return 0 if hi == 0xffffffff and ex in (0xc000, 0xbfff) else 1
    if f["stag"] == 0x60:  # operr_nan
        return sized(f["etemp"][1])
    e = ex & 0x7fff
    if size == 0:  # operr_long
        if lo == 0x80000000 and not check_upper():
            return 0x80000000
        if e == 0x3ffe:
            return lo
        if e >= 0x4000:
            return store_max()
        if lo & 0x7fff0000 == 0x7fff0000:
            return lo
        if lo & 0x80000000:
            return lo if hi == 0xffffffff else store_max()
        return lo if hi == 0 else store_max()
    if size == 4:  # operr_word
        if lo == 0xffff8000 and not check_upper():
            return 0x8000
        return lo & 0xffff if e == 0x3ffe else store_max()
    if lo == 0xffffff80 and not check_upper():  # operr_byte
        return 0x80
    return lo & 0xff if e == 0x3ffe else store_max()


def read_results(emu):
    out = []
    for n in range(len(CASES)):
        a = RESULTS + n * 0x80
        words = [emu.read32(a + i * 4) for i in range(4)]
        frame = b"".join(emu.read32(a + 0x40 + i * 4).to_bytes(4, "big") for i in range(13))
        out.append((words[0], words[1], words[2], words[3], frame))
    return out


def stored(kind, dest):
    return {W_MEM: dest >> 16, B_MEM: dest >> 24}.get(kind, dest)


def fmt(v):
    return " ".join(f"{w:08x}" for w in v)


def judge(results):
    out = []
    for (name, op, fpcr, kind, want, trap), (count, vec, dest, fpsr, frame) in zip(CASES, results):
        lines = [f"taken {count}, vector word {vec:04x}, destination {dest:08x}, FPSR {fpsr:08x}"]
        bad = []
        if count != (1 if trap else 0):
            bad.append(f"OPERR taken {count} times, want {1 if trap else 0}")
        if count == 1:
            f = frame_fields(frame)
            lines.append(f"frame {frame[:4].hex()} STAG {f['stag']:02x} CMDREG1B {f['cmdreg1b']:04x} "
                         f"E1 {f['e1']} E3 {f['e3']} T {f['t']} FPTEMP {fmt(f['fptemp'])} ETEMP {fmt(f['etemp'])}")
            if (vec & 0xfff) != 52 * 4:
                bad.append("not vector 52")
            if f["version"] != 0x41 or f["size"] != 0x34:
                bad.append("not a 68040 rev $41 unimplemented frame")
            if (f["e1"], f["e3"], f["t"]) != (1, 0, 1) or f["cmdreg1b"] != EXT[kind]:
                bad.append("E1/E3/T or CMDREG1B wrong")
            is_nan = ((op[0] >> 16) & 0x7fff) == 0x7fff and (op[1] or op[2]) and kind != L_DBL
            is_inf = ((op[0] >> 16) & 0x7fff) == 0x7fff and not (op[1] or op[2])
            if kind == L_DBL:
                pass
            elif is_nan:
                if f["stag"] != 0x60 or f["etemp"] != op:
                    bad.append(f"NaN: STAG {f['stag']:02x}, ETEMP {fmt(f['etemp'])}, want 60, {fmt(op)}")
                if dest != op[1]:
                    bad.append(f"NaN: destination before the FPSP {dest:08x}, want {op[1]:08x}")
            else:
                if f["stag"] != (0x40 if is_inf else 0x00):
                    bad.append(f"STAG {f['stag']:02x}")
                ex, mant = expected_fptemp(op, fpcr, kind)
                lines.append(f"FPTEMP want {ex:04x}0000 " + (f"{mant:016x}" if mant is not None else "(undefined)"))
                if f["fptemp"][0] >> 16 != ex or f["fptemp"][0] & 0xffff:
                    bad.append(f"FPTEMP sign/exponent {f['fptemp'][0]:08x}, want {ex:04x}0000")
                if mant is not None and (f["fptemp"][1] << 32 | f["fptemp"][2]) != mant:
                    bad.append(f"FPTEMP mantissa {f['fptemp'][1]:08x} {f['fptemp'][2]:08x}, want {mant:016x}")
            got = fpsp_store(f)
            lines.append(f"FPSP would store {got:x}" + (f", want {want:x}" if want is not None else ""))
            if want is not None and got != want:
                bad.append(f"FPSP would store {got:x}, want {want:x}")
        elif not trap and stored(kind, dest) != want:
            bad.append(f"stored {stored(kind, dest):x}, want {want:x}")
        out.append((name, not bad, bad, lines))
    return out


def run_one(binary, env, work, rom, name, extra):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", name)
    cfg = write_config(work, tag, rom, "68040", "68040", extra)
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
    work = tempfile.mkdtemp(prefix="amiberry-operr040-")
    env = dict(os.environ)
    # headless: no display, no session bus (a file dialog cannot reach the desktop)
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "AMIBERRY_CONFIG_DIR"):
        env.pop(var, None)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + os.path.join(work, "no-session-bus"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    keep = os.environ.get("FPU_OPERR040_TEST_KEEP")
    try:
        rom = rom_image(work)
        # x_operr.sa notes the 68040's FPTEMP for -2^31, -2^15, -2^7 (it signals OPERR there)
        check("FPTEMP rule gives x_operr.sa's images of -2^31 (L), -2^15 (W), -2^7 (B)",
              expected_fptemp((0xc01e0000, 0x80000000, 0), RN, L_MEM) == (0xc000, 0xffffffff80000000)
              and expected_fptemp((0xc00e0000, 0x80000000, 0), RN, W_MEM) == (0xc000, 0xffffffffffff8000)
              and expected_fptemp((0xc0060000, 0x80000000, 0), RN, B_MEM) == (0xc000, 0xffffffffffffff80))
        for name, extra, checked in RUNS:
            results = run_one(binary, env, work, rom, name, extra)
            if not checked:
                # no exception taken: report what the move itself stored
                for (cname, _, _, kind, want, _), (count, _, dest, fpsr, _) in zip(CASES, results):
                    got = stored(kind, dest)
                    same = ("report only" if want is None else "as an FPSP-backed 68040" if got == want
                            else "differs from an FPSP-backed 68040")
                    print(f"note {name}: {cname}: OPERR taken {count}, stored {got:x} "
                          f"(FPSR {fpsr:08x}), {same}")
                continue
            for cname, ok, bad, lines in judge(results):
                check(f"{name}: {cname}", ok)
                for line in lines:
                    print(f"     {name}: {cname}: {line}")
                for line in bad:
                    print(f"     {name}: {cname}: wrong: {line}")
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} 68040 OPERR frame check(s) failed")
    print("68040 OPERR frame behavioral test passed")


LABELS = {"cases": 0xf8021c}
ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f900040000323c07ff429851c9fffc41f8000043fa00f0323c00ff20c951c9fffc43fa"
    "00b421c900d047fa00f44bf90004000043f90003f800202b00106b00008cf23c9000000000000c80000000046606f213"
    "54006004f213d080223c5a5a5a5a2281f22b9000000cf23c8800000000004a8067180c800000000167180c8000000002"
    "67180c80000000036718f21160004e716018f21170004e716010f21178004e716008f20160004e712281f22da800000c"
    "f23c9000000000002b5100084bed008047eb00206000ff7023fc600df00d0000fff460fe48e780a05295302f00120280"
    "0000ffff2b40000441f90003f000f31045ed0040700c24d851c8fffc4cdf05014e73302f0006028000000fff0080dead"
    "000023c00000fff060fe0000401e0000a205b0647583f8000000000000000000000060000000000000000000c01e0000"
    "b2d05e0000000000000000000000000000006000000000000000000040620000c9f2c9cd046750000000000000000000"
    "0000600000000000000000007fff000000000000000000000000000000000000000060000000000000000000ffff0000"
    "00000000000000000000000000000000000060000000000000000000401d0000ffffffff000000000000000000000000"
    "000060000000000000000000c01e000080000000000000000000000000000000000060000000000000000000c01e0000"
    "80000000800000000000000000000000000060000000000000000000c01e000080000001000000000000000000000000"
    "000060000000000000000000401d0000fffffffe800000000000003000000000000060000000000000000000c01e0000"
    "80000000400000000000002000000000000060000000000000000000401d0000ffffffff800000000000001000000000"
    "000060000000000000000000c01e0000b2d05e00000000000000000000000003000060000000000000000000401e0000"
    "b2d05e00000000000000000000000003000060000000000000000000400f0000c3500000000000000000000000000001"
    "000070000000000000000000c00f0000c3500000000000000000000000000001000070000000000000000000400d0000"
    "ffff0000000000000000000000000001000070000000000000000000c00e000080000000000000000000000000000001"
    "000070000000000000000000c00e000080010000000000000000000000000001000070000000000000000000ffff0000"
    "000000000000000000000000000000010000700000000000000000004007000096000000000000000000000000000002"
    "000078000000000000000000c00700009600000000000000000000000000000200007800000000000000000040050000"
    "ff000000000000000000000000000002000078000000000000000000c006000080000000000000000000000000000002"
    "000078000000000000000000c0060000810000000000000000000000000000020000780000000000000000007fff0000"
    "000000000000000000000000000000020000780000000000000000007fff0000ffffffffffffffff0000000000000000"
    "0000600000000000000000007fffffffffffffff00000000000000000000000400006000000000000000000000000000"
    "000000000000000000000000ffffffff000000000000000000000000"
)

if __name__ == "__main__":
    main()
