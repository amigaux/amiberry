#!/usr/bin/env python3
"""Behavioral test for the extended-precision load and store conversions.

Boots headless A4000s on a small test Kickstart, tests/fpu_exten_rom.S, which
loads +-inf, quiet and signalling NaNs with payloads, +-0, a denormal and two
normal values in extended precision with FMOVE.X and with FMOVEM.X, stores
them back the same way, and stores the FPSR after each load; then loads
+-inf, +-NaN, +-0 and -1.5 as doubles and stores them with FMOVE.X and
FMOVEM.X. Runs as tests/fpu_fcmp_test.py:
  - 68030 + 68882, the native FPU code with fpu_strict off and on, and the
    softfloat code (fpu_softfloat);
  - 68030 + 68881, native;
  - 68040 and 68060 with their FPUs, native and softfloat; here with
    fpu_no_unimplemented off, so the denormal is converted instead of
    trapping to the (absent) FPSP.
The softfloat runs are checked against the MC68881/MC68882 behaviour:
FMOVE.X keeps the value and the NaN payload, a signalling NaN is loaded
quiet (fraction bit 62 set) with SNAN and IOP, FMOVEM.X moves the 96 bits
untouched and leaves the FPSR alone, an infinity is stored with a zero
fraction. The native code keeps values in host doubles and NaNs whole beside
them, so its NaNs are checked against the same MC68881/MC68882 behaviour
(a NaN loaded as a double gets its explicit integer bit set), and the rest
against what a double can hold: an extended denormal is below the double
range and becomes zero, pi is rounded to 53 bits, FMOVEM.X of a number
converts like FMOVE.X. Infinities, zeros, NaN-ness, signs and the condition
codes must be exact in every run.
With AMIBERRY_BASELINE_BIN set, the cases whose results differ from that
binary's are listed (informational).

Usage: fpu_exten_test.py <path-to-amiberry>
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
ROM_SOURCE = os.path.join(HERE, "fpu_exten_rom.S")
ROM_SIZE = 512 * 1024

RESULTS = 0x40000

# FPSR: condition codes, exception byte, accrued exceptions
CC_N, CC_Z, CC_I, CC_NAN = 0x08000000, 0x04000000, 0x02000000, 0x01000000
EX_SNAN, EX_UNFL, AE_IOP = 0x00004000, 0x00000800, 0x00000080

# The ROM's extended operands: name, the 96 bits in memory, the extended
# value a 68881/68882 holds and stores, the value native (double) code holds
# and stores, the FPSR after FMOVE.X on a 68881/68882 and native. The
# integer bit of an infinity or a NaN is a don't-care and is not compared on
# the softfloat runs (the 68881/68882 softfloat core keeps it as loaded, the
# 68060 one clears it on an infinity); the native code must store the forms
# below exactly. A denormal result sets the UNFL exception bit; accrued UNFL
# also needs INEX2, so it stays clear for an exact load.
INF = (0x7fff0000, 0x00000000, 0x00000000)
NINF = (0xffff0000, 0x00000000, 0x00000000)
DNAN = (0x7fff0000, 0xffffffff, 0xffffffff)
NDNAN = (0xffff0000, 0xffffffff, 0xffffffff)
ZERO = (0x00000000, 0x00000000, 0x00000000)
NZERO = (0x80000000, 0x00000000, 0x00000000)
X_OPS = [
    ("+inf", INF, INF, INF, CC_I, CC_I),
    ("-inf", NINF, NINF, NINF, CC_N | CC_I, CC_N | CC_I),
    ("+inf (integer bit set)", (0x7fff0000, 0x80000000, 0x00000000),
     (0x7fff0000, 0x80000000, 0x00000000), INF, CC_I, CC_I),
    ("quiet NaN c1234567 89abcdef", (0x7fff0000, 0xc1234567, 0x89abcdef),
     (0x7fff0000, 0xc1234567, 0x89abcdef), (0x7fff0000, 0xc1234567, 0x89abcdef), CC_NAN, CC_NAN),
    ("signalling NaN a1234567 89abcdef", (0x7fff0000, 0xa1234567, 0x89abcdef),
     (0x7fff0000, 0xe1234567, 0x89abcdef), (0x7fff0000, 0xe1234567, 0x89abcdef),
     CC_NAN | EX_SNAN | AE_IOP, CC_NAN | EX_SNAN | AE_IOP),
    ("NaN ffffffff ffffffff", DNAN, DNAN, DNAN, CC_NAN, CC_NAN),
    ("-NaN ffffffff ffffffff", NDNAN, NDNAN, NDNAN, CC_N | CC_NAN, CC_N | CC_NAN),
    ("+0", ZERO, ZERO, ZERO, CC_Z, CC_Z),
    ("-0", NZERO, NZERO, NZERO, CC_N | CC_Z, CC_N | CC_Z),
    ("denormal 2^-16384", (0x00000000, 0x40000000, 0x00000000),
     (0x00000000, 0x40000000, 0x00000000), ZERO, EX_UNFL, CC_Z),
    ("pi", (0x40000000, 0xc90fdaa2, 0x2168c235),
     (0x40000000, 0xc90fdaa2, 0x2168c235), (0x40000000, 0xc90fdaa2, 0x2168c000), 0, 0),
    ("-1.5", (0xbfff0000, 0xc0000000, 0x00000000),
     (0xbfff0000, 0xc0000000, 0x00000000), (0xbfff0000, 0xc0000000, 0x00000000), CC_N, CC_N),
]

# The ROM's double operands: name, extended stored by a 68881/68882, by
# native code, FPSR after FMOVE.D.
D_OPS = [
    ("+inf", INF, INF, CC_I),
    ("-inf", NINF, NINF, CC_N | CC_I),
    ("NaN", (0x7fff0000, 0x7fffffff, 0xfffff800), (0x7fff0000, 0xffffffff, 0xfffff800), CC_NAN),
    ("-NaN", (0xffff0000, 0x7fffffff, 0xfffff800), (0xffff0000, 0xffffffff, 0xfffff800), CC_N | CC_NAN),
    ("+0", ZERO, ZERO, CC_Z),
    ("-0", NZERO, NZERO, CC_N | CC_Z),
    ("-1.5", (0xbfff0000, 0xc0000000, 0x00000000), (0xbfff0000, 0xc0000000, 0x00000000), CC_N),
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
        check("embedded ROM bytes match tests/fpu_exten_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    path = os.path.join(work, "fpu_exten.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def read_results(emu):
    """{(block, n, field): value}; fields 'fpsr', 'fmove', 'fpsr.m', 'fmovem'."""
    out = {}
    for block, base, count in (("x", 0x000, len(X_OPS)), ("d", 0x400, len(D_OPS))):
        for n in range(count):
            addr = RESULTS + base + n * 0x20
            out[(block, n, "fpsr")] = emu.read32(addr)
            out[(block, n, "fmove")] = tuple(emu.read32(addr + 4 + i * 4) for i in range(3))
            out[(block, n, "fpsr.m")] = emu.read32(addr + 0x10)
            out[(block, n, "fmovem")] = tuple(emu.read32(addr + 0x14 + i * 4) for i in range(3))
    return out


def expected(block, n, native):
    if block == "x":
        _, mem, ext, nat, fpsr_ext, fpsr_nat = X_OPS[n]
        return {
            "fpsr": fpsr_nat if native else fpsr_ext,
            "fmove": nat if native else ext,
            "fpsr.m": 0,
            # FMOVEM.X moves a NaN's 96 bits untouched in the native code too
            "fmovem": nat if native and not is_nan(mem) else mem,
        }
    _, ext, nat, fpsr = D_OPS[n]
    return {"fpsr": fpsr, "fmove": nat if native else ext, "fpsr.m": 0, "fmovem": nat if native else ext}


FIELD_NAMES = {
    "x": {"fpsr": "FPSR after FMOVE.X in", "fmove": "FMOVE.X in/out",
          "fpsr.m": "FPSR after FMOVEM.X in", "fmovem": "FMOVEM.X in/out"},
    "d": {"fpsr": "FPSR after FMOVE.D in", "fmove": "FMOVE.D in, FMOVE.X out",
          "fpsr.m": "zero", "fmovem": "FMOVE.D in, FMOVEM.X out"},
}


def fmt(v):
    return " ".join(f"{w:08x}" for w in v) if isinstance(v, tuple) else f"{v:08x}"


def case_name(block, n, field):
    ops = X_OPS if block == "x" else D_OPS
    return f"{ops[n][0]}: {FIELD_NAMES[block][field]}"


def is_nan(v):
    return (v[0] & 0x7fff0000) == 0x7fff0000 and bool((v[1] & 0x7fffffff) | v[2])


def dont_care_integer_bit(v):
    """An infinity or NaN with its explicit integer bit cleared."""
    if isinstance(v, tuple) and (v[0] & 0x7fff0000) == 0x7fff0000:
        return (v[0], v[1] & 0x7fffffff, v[2])
    return v


def check_results(tag, res, native):
    bad = []
    for (block, n, field), got in sorted(res.items()):
        want = expected(block, n, native)[field]
        same = got == want if native else dont_care_integer_bit(got) == dont_care_integer_bit(want)
        if not same:
            bad.append(f"{case_name(block, n, field)}: {fmt(got)} want {fmt(want)}")
    for line in bad:
        print("     " + tag + ": " + line)
    check(f"{tag}: extended load/store of +-inf, NaNs, +-0, denormal, normals ({len(res)} values)",
          not bad, f"{len(bad)} wrong")


def run_one(binary, env, work, rom, name, cpu, fpu, extra, label):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"{label}_{name}")
    if cpu in ("68040", "68060"):
        # The real 68040/68060 trap on a denormal operand (unimplemented data
        # type, left to the FPSP); let the emulated FPU convert it instead.
        extra = list(extra) + ["fpu_no_unimplemented=false"]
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
    work = tempfile.mkdtemp(prefix="amiberry-exten-")
    env = dict(os.environ)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    env.pop("AMIBERRY_CONFIG_DIR", None)
    keep = os.environ.get("FPU_EXTEN_TEST_KEEP")
    baseline = os.environ.get("AMIBERRY_BASELINE_BIN")
    try:
        rom = rom_image(work)
        for name, cpu, fpu, extra in RUNS:
            native = "fpu_softfloat=true" not in extra
            res = run_one(binary, env, work, rom, name, cpu, fpu, extra, "test")
            check_results(name, res, native)
            if baseline:
                ref = run_one(baseline, env, work, rom, name, cpu, fpu, extra, "base")
                diff = [k for k in sorted(res) if res[k] != ref[k]]
                print(f"note {name}: {len(diff)} value(s) differ from AMIBERRY_BASELINE_BIN")
                for k in diff:
                    print(f"     {case_name(*k)}: {fmt(ref[k])} -> {fmt(res[k])}")
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} extended load/store check(s) failed")
    print("extended load/store behavioral test passed")


ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f8000043fa00cc323c00ff20c951c9fffc43fa00b821c9001070004e7a080808800001"
    "4e7b080843fa00a821c90010f23c90000000000049f90004000047fa00ac7400f23c880000000000f2134800f21ca800"
    "f214680049ec000cf23c880000000000f213d040f21ca800f214f04049ec000c47eb000c52820c820000000c6600ffc2"
    "49f90004040047fa00f07400f23c880000000000f2135400f21ca800f214680049ec000c429cf214f08049ec000c508b"
    "52820c82000000076600ffd223fc600df00d0000fff460fe58af00024e73302f0006028000000fff0080dead000023c0"
    "0000fff060fe00007fff00000000000000000000ffff000000000000000000007fff000080000000000000007fff0000"
    "c123456789abcdef7fff0000a123456789abcdef7fff0000ffffffffffffffffffff0000ffffffffffffffff00000000"
    "000000000000000080000000000000000000000000000000400000000000000040000000c90fdaa22168c235bfff0000"
    "c0000000000000007ff0000000000000fff00000000000007fffffffffffffffffffffffffffffff0000000000000000"
    "8000000000000000bff8000000000000"
)

if __name__ == "__main__":
    main()
