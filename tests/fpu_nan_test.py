#!/usr/bin/env python3
"""Behavioral test for NaN results and the SNAN/OPERR status bits.

Boots headless A4000s on a small test Kickstart, tests/fpu_nan_rom.S, which
runs invalid operations (inf - inf, 0 / 0, inf * 0, sqrt(-1), ...), FADD,
FSUB, FMUL, FDIV, FSQRT, FMOVE, FNEG and FABS on quiet and signalling NaNs
in extended, single and double precision, FMOVEM.X of NaNs, and FTST and
FCMP of NaNs, and stores the FPSR and the result as extended and as double.
Every run is checked against the MC68881/MC68882/68040/68060 rules:
  - an invalid operation sets OPERR and gives the default NaN, positive with
    all fraction bits set (7fff0000 ffffffff ffffffff, 7fffffffffffffff as a
    double);
  - with a NaN operand the result is that NaN, the destination's before the
    source's, made quiet by setting fraction bit 62; its payload and sign
    are kept, also by FNEG and FABS;
  - a signalling NaN operand sets SNAN; SNAN and OPERR set the accrued IOP;
  - a NaN loaded as single or double is the fraction left-justified;
  - FMOVEM.X moves the 96 bits untouched and sets nothing.
Cases 0-5 are the sequences of a C test program run on a real 68060 (FMOVE.X
in and out, FSUB/FDIV/FMUL), whose values they expect.
Runs as tests/fpu_fcmp_test.py. The explicit integer bit of a NaN is not
compared (the exact core clears it on a single or double NaN); a run with
fpu_core=host (none by default) must give every bit.
With AMIBERRY_BASELINE_BIN set, the cases whose results differ from that
binary's are listed (informational).

Usage: fpu_nan_test.py <path-to-amiberry>
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # no __pycache__ in the source tree
from fpu_fcmp_test import Emulator, RUNS, write_config  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "fpu_nan_rom.S")
ROM_SIZE = 512 * 1024

RESULTS = 0x40000

CC_N, CC_NAN = 0x08000000, 0x01000000
EX_SNAN, EX_OPERR, AE_IOP = 0x00004000, 0x00002000, 0x00000080

QUIET = 1 << 62
INT_BIT = 1 << 63
DEFAULT_NAN = (0x7fff, 0xffffffffffffffff)


def x(w1, w2, w3):
    """An extended operand as (sign/exponent, 64-bit mantissa)."""
    return (w1 >> 16, (w2 << 32) | w3)


def from_single(w):
    return (((w >> 16) & 0x8000) | 0x7fff, INT_BIT | ((w & 0x7fffff) << 40))


def from_double(hi, lo):
    return (((hi >> 16) & 0x8000) | 0x7fff, INT_BIT | ((((hi & 0xfffff) << 32) | lo) << 11))


PINF = x(0x7fff0000, 0, 0)
NINF = x(0xffff0000, 0, 0)
PZERO = x(0, 0, 0)
ONE = x(0x3fff0000, 0x80000000, 0)
MONE = x(0xbfff0000, 0x80000000, 0)
DNAN = x(0x7fff0000, 0xffffffff, 0xffffffff)
QNAN = x(0x7fff0000, 0xc0000000, 0x12345678)
NQNAN = x(0xffff0000, 0xc1234567, 0x89abcdef)
SNAN = x(0x7fff0000, 0xa0000000, 0x00000000)
SNAN2 = x(0x7fff0000, 0xa1234567, 0x89abcdef)
SNANLOW = x(0x7fff0000, 0x80000000, 0x00000001)
S_SNAN = from_single(0x7fa00000)
S_NQNAN = from_single(0xffc12345)
D_SNAN = from_double(0x7ff40000, 0x00000000)
D_QNAN = from_double(0xfff92345, 0x6789abcd)


def is_nan(v):
    return (v[0] & 0x7fff) == 0x7fff and bool(v[1] & ~INT_BIT)


def is_snan(v):
    return is_nan(v) and not v[1] & QUIET


def quiet(v):
    return (v[0], v[1] | QUIET)


def dyadic(d, s):
    """(exception bits, result) of an operation whose result is a NaN."""
    if is_nan(d) or is_nan(s):
        exc = EX_SNAN if is_snan(d) or is_snan(s) else 0
        return exc, quiet(d if is_nan(d) else s)
    return EX_OPERR, DEFAULT_NAN


def monadic(s):
    return dyadic(PZERO, s)


def cc(v):
    return CC_NAN | (CC_N if v[0] & 0x8000 else 0)


def fpsr(cc_bits, exc):
    return cc_bits | exc | (AE_IOP if exc else 0)


def words(v):
    return ((v[0] << 16) & 0xffffffff, v[1] >> 32, v[1] & 0xffffffff)


def double(v):
    d = ((v[0] & 0x8000) << 48) | (0x7ff << 52) | ((v[1] & ~INT_BIT) >> 11)
    return (d >> 32, d & 0xffffffff)


def result(exc, v):
    return fpsr(cc(v), exc), words(v), double(v)


def rt(v):
    # FPSR read after the store: the exception byte is clear again
    exc, r = monadic(v)
    return fpsr(cc(r), exc) & ~0xff00, words(r), double(r)


# name, (FPSR, FMOVE.X bytes or None, FMOVE.D bytes or None), in ROM order
CASES = [
    ("rt dnan", rt(DNAN)),
    ("rt qnan 7fff0000 c0000000 12345678", rt(QNAN)),
    ("rt snan 7fff0000 a0000000 00000000", rt(SNAN)),
    ("inf - inf", result(EX_OPERR, DEFAULT_NAN)),
    ("0 / 0", result(EX_OPERR, DEFAULT_NAN)),
    ("inf * 0", result(EX_OPERR, DEFAULT_NAN)),
    ("fsqrt -1", result(EX_OPERR, DEFAULT_NAN)),
    ("inf + -inf", result(EX_OPERR, DEFAULT_NAN)),
    ("-inf / inf", result(EX_OPERR, DEFAULT_NAN)),
    ("-qnan + qnan", result(*dyadic(NQNAN, QNAN))),
    ("1 + -qnan", result(*dyadic(ONE, NQNAN))),
    ("qnan - 1", result(*dyadic(QNAN, ONE))),
    ("dnan + qnan", result(*dyadic(DNAN, QNAN))),
    ("snan * qnan", result(*dyadic(SNAN2, QNAN))),
    ("qnan * snan", result(*dyadic(QNAN, SNAN2))),
    ("1 / snan", result(*dyadic(ONE, SNAN2))),
    ("snan (low bit) + 1", result(*dyadic(SNANLOW, ONE))),
    ("1 + single snan", result(*dyadic(ONE, S_SNAN))),
    ("1 - double -qnan", result(*dyadic(ONE, D_QNAN))),
    ("fmove.x snan", result(*monadic(SNAN2))),
    ("fmove.s snan", result(*monadic(S_SNAN))),
    ("fmove.s -qnan", result(*monadic(S_NQNAN))),
    ("fmove.d snan", result(*monadic(D_SNAN))),
    ("fmove.d -qnan", result(*monadic(D_QNAN))),
    ("fsqrt snan", result(*monadic(SNAN))),
    ("fsqrt qnan", result(*monadic(QNAN))),
    ("fneg -qnan", result(*monadic(NQNAN))),
    ("fabs -qnan", result(*monadic(NQNAN))),
    ("fmove fp1 (snan),fp0", result(*monadic(SNAN2))),
    ("fadd fp1 (snan),fp0 (qnan)", result(*dyadic(quiet(SNAN2), SNAN))),
    ("fmovem snan", (0, words(SNAN2), None)),
    ("fmovem qnan", (0, words(QNAN), None)),
    ("fmovem snan (low bit)", (0, words(SNANLOW), None)),
    ("ftst snan", (fpsr(cc(SNAN), EX_SNAN), None, None)),
    ("ftst -qnan", (fpsr(cc(NQNAN), 0), None, None)),
    ("fcmp 1,snan", (fpsr(CC_NAN, EX_SNAN), None, None)),
    ("fcmp qnan,1", (fpsr(CC_NAN, 0), None, None)),
]

failures = []


def check(name, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + name + (f" ({detail})" if detail else ""), flush=True)
    if not condition:
        failures.append(name)


def assemble(work):
    tools = ["m68k-linux-gnu-as", "m68k-linux-gnu-ld", "m68k-linux-gnu-objcopy"]
    if not all(shutil.which(t) for t in tools):
        return None
    obj, elf, binf = (os.path.join(work, n) for n in ("rom.o", "rom.elf", "rom.bin"))
    subprocess.run([tools[0], "-m68030", "-m68882", "-o", obj, ROM_SOURCE], check=True)
    subprocess.run([tools[1], "-e", "0xf80000", "-Ttext=0xf80000", "-o", elf, obj], check=True)
    subprocess.run([tools[2], "-O", "binary", elf, binf], check=True)
    with open(binf, "rb") as f:
        return f.read()


def rom_image(work):
    code = assemble(work)
    embedded = bytes.fromhex(ROM_HEX)
    if code is not None:
        check("embedded ROM bytes match tests/fpu_nan_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    path = os.path.join(work, "fpu_nan.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def read_results(emu):
    out = []
    for n in range(len(CASES)):
        addr = RESULTS + n * 0x20
        out.append((emu.read32(addr),
                    tuple(emu.read32(addr + 4 + i * 4) for i in range(3)),
                    tuple(emu.read32(addr + 16 + i * 4) for i in range(2))))
    return out


def fmt(v):
    return " ".join(f"{w:08x}" for w in v) if isinstance(v, tuple) else f"{v:08x}"


def no_integer_bit(v):
    if (v[0] & 0x7fff0000) == 0x7fff0000:
        return (v[0], v[1] & 0x7fffffff, v[2])
    return v


def check_results(tag, res, native):
    bad = []
    for (name, want), got in zip(CASES, res):
        for field, w, g in zip(("FPSR", "FMOVE.X", "FMOVE.D"), want, got):
            if w is None:
                continue
            if field == "FMOVE.X" and not native:
                same = no_integer_bit(g) == no_integer_bit(w)
            else:
                same = g == w
            if not same:
                bad.append(f"{name}: {field} {fmt(g)} want {fmt(w)}")
    for line in bad:
        print("     " + tag + ": " + line)
    check(f"{tag}: NaN results, SNAN and OPERR ({len(CASES)} cases)", not bad, f"{len(bad)} wrong")


def run_one(binary, env, work, rom, name, cpu, fpu, extra, label):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"{label}_{name}")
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
    work = tempfile.mkdtemp(prefix="amiberry-nan-")
    env = dict(os.environ)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    env.pop("AMIBERRY_CONFIG_DIR", None)
    keep = os.environ.get("FPU_NAN_TEST_KEEP")
    baseline = os.environ.get("AMIBERRY_BASELINE_BIN")
    try:
        rom = rom_image(work)
        for name, cpu, fpu, extra in RUNS:
            native = "fpu_core=host" in extra
            res = run_one(binary, env, work, rom, name, cpu, fpu, extra, "test")
            check_results(name, res, native)
            if baseline:
                ref = run_one(baseline, env, work, rom, name, cpu, fpu, extra, "base")
                diff = [n for n in range(len(CASES)) if res[n] != ref[n]]
                print(f"note {name}: {len(diff)} case(s) differ from AMIBERRY_BASELINE_BIN")
                for n in diff:
                    print(f"     {CASES[n][0]}: " + "; ".join(
                        f"{fmt(a)} -> {fmt(b)}" for a, b in zip(ref[n], res[n]) if a != b))
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} NaN check(s) failed")
    print("NaN behavioral test passed")


ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f8000043fa05dc323c00ff20c951c9fffc43fa05c821c9001070004e7a080808800001"
    "4e7b080843fa05b821c9001049f900040000323c00ff429c51c9fffcf23c90000000000049f90004000043fa05e8f23c"
    "880000000000f2114800f22c68000004f214a800f22c7400001049ec002043fa05d0f23c880000000000f2114800f22c"
    "68000004f214a800f22c7400001049ec002043fa05c4f23c880000000000f2114800f22c68000004f214a800f22c7400"
    "001049ec002041fa054043fa053cf23c880000000000f2104800f2114828f214a800f22c68000004f22c7400001049ec"
    "002041fa052c43fa0528f23c880000000000f2104800f2114820f214a800f22c68000004f22c7400001049ec002041fa"
    "04e843fa04fcf23c880000000000f2104800f2114823f214a800f22c68000004f22c7400001049ec002043fa04ecf23c"
    "880000000000f2114804f214a800f22c68000004f22c7400001049ec002041fa049843fa04a0f23c880000000000f210"
    "d080f2114822f214a800f22c68000004f22c7400001049ec002041fa047843fa0468f23c880000000000f210d080f211"
    "4820f214a800f22c68000004f22c7400001049ec002041fa049443fa0484f23c880000000000f210d080f2114822f214"
    "a800f22c68000004f22c7400001049ec002041fa043843fa0464f23c880000000000f210d080f2114822f214a800f22c"
    "68000004f22c7400001049ec002041fa043043fa0408f23c880000000000f210d080f2114828f214a800f22c68000004"
    "f22c7400001049ec002041fa03f843fa0400f23c880000000000f210d080f2114822f214a800f22c68000004f22c7400"
    "001049ec002041fa03fc43fa03d4f23c880000000000f210d080f2114823f214a800f22c68000004f22c7400001049ec"
    "002041fa03ac43fa03ccf23c880000000000f210d080f2114823f214a800f22c68000004f22c7400001049ec002041fa"
    "035c43fa03a0f23c880000000000f210d080f2114820f214a800f22c68000004f22c7400001049ec002041fa038443fa"
    "032cf23c880000000000f210d080f2114822f214a800f22c68000004f22c7400001049ec002041fa030443fa0360f23c"
    "880000000000f210d080f2114422f214a800f22c68000004f22c7400001049ec002041fa02d843fa0344f23c88000000"
    "0000f210d080f2115428f214a800f22c68000004f22c7400001049ec002043fa02f4f23c880000000000f2114800f214"
    "a800f22c68000004f22c7400001049ec002043fa02e8f23c880000000000f2114400f214a800f22c68000004f22c7400"
    "001049ec002043fa02c8f23c880000000000f2114400f214a800f22c68000004f22c7400001049ec002043fa02a8f23c"
    "880000000000f2115400f214a800f22c68000004f22c7400001049ec002043fa028cf23c880000000000f2115400f214"
    "a800f22c68000004f22c7400001049ec002043fa0234f23c880000000000f2114804f214a800f22c68000004f22c7400"
    "001049ec002043fa01f8f23c880000000000f2114804f214a800f22c68000004f22c7400001049ec002043fa01e0f23c"
    "880000000000f211481af214a800f22c68000004f22c7400001049ec002043fa01bcf23c880000000000f2114818f214"
    "a800f22c68000004f22c7400001049ec002043fa01b0f23c880000000000f211d040f2000400f214a800f22c68000004"
    "f22c7400001049ec002043fa017cf23c880000000000f211d040f2000422f214a800f22c68000004f22c7400001049ec"
    "002043fa0160f23c880000000000f211d040f22cf0400004f214a80049ec002043fa011ef23c880000000000f211d040"
    "f22cf0400004f214a80049ec002043fa0130f23c880000000000f211d040f22cf0400004f214a80049ec002043fa00fa"
    "f23c880000000000f211483af214a80049ec002043fa00d6f23c880000000000f211483af214a80049ec002041fa008e"
    "43fa00c6f23c880000000000f210d080f2114838f214a80049ec002041fa009243fa006af23c880000000000f210d080"
    "f2114838f214a80049ec002023fc600df00d0000fff460fe58af00024e73302f0006028000000fff0080dead000023c0"
    "0000fff060fe00007fff00000000000000000000ffff000000000000000000000000000000000000000000003fff0000"
    "8000000000000000bfff000080000000000000007fff0000ffffffffffffffff7fff0000c000000012345678ffff0000"
    "c123456789abcdef7fff0000a0000000000000007fff0000a123456789abcdef7fff000080000000000000017fa00000"
    "ffc123457ff4000000000000fff923456789abcd"
)

if __name__ == "__main__":
    main()
