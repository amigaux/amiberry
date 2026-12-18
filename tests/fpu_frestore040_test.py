#!/usr/bin/env python3
"""Behavioral test for a 68040 FRESTORE of a frame that holds an exception.

The M68040 FPSP reports an enabled exception of an instruction it emulates
(FSCALE, FMOD, FREM and the other unimplemented ones) by setting E1 or E3 in
the 68040's busy or unimplemented instruction state frame and restoring it
with FRESTORE (gen_except.sa); the FPU then takes the exception at the next
floating-point instruction, and the exception's handler (fpsp_unfl,
fpsp_ovfl, ...) does FSAVE, finds the frame with E3 or E1 and writes the
destination. MC68040UM 9.7 and the state frame description (E1, E3, CMDREG1B,
CMDREG3B, WBTEMP) give what the handler reads.

Boots headless A4000s with a 68040 on a small test Kickstart,
tests/fpu_frestore040_rom.S, which FRESTOREs hand-built frames, then runs two
integer instructions and the next floating-point instruction. It checks that
an E1 or E3 frame with an enabled exception (or a nonmaskable one in
NMCEXC) is taken there, as a pre-instruction exception (format $0, the
stacked PC that instruction's, the integer instructions done), with the
vector of that exception, and that the handler's FSAVE gives the frame back
with its E1/E3 bit, WBTEMP or FPTEMP, CMDREG3B and NMCEXC. A frame with E1
or E3 and no enabled exception, or one without E1 and E3, gives no
exception. Runs with fpu_core=host are informational: the host core raises
no floating-point exception.

Usage: fpu_frestore040_test.py <path-to-amiberry>
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # no __pycache__ in the source tree
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fpu_fcmp_test import Emulator, write_config  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "fpu_frestore040_rom.S")
ROM_SIZE = 512 * 1024
ROM_BASE = 0xf80000
RESULTS = 0x40000
SLOT = 0x40

BUSY, UNIMP = 0, 1
E1, E3 = 1 << 26, 1 << 25
INEX, DZ, UNFL, OPERR, OVFL = 49, 50, 51, 52, 53
IDLE_FRAME, BUSY_FRAME, UNIMP_FRAME = 0x41000000, 0x41600000, 0x41300000

# name, frame kind, E1/E3 long word, NMNEXC/NMCEXC long word, FPCR, FPSR,
# the vector taken (None: no exception)
CASES = [
    ("busy E3, UNFL enabled", BUSY, E3, 0, 0x0800, 0x0a00, UNFL),
    ("busy E3, OVFL enabled", BUSY, E3, 0, 0x1000, 0x1200, OVFL),
    ("busy E3, OVFL, INEX2 enabled", BUSY, E3, 0, 0x0200, 0x1200, INEX),
    ("busy E1, OPERR enabled", BUSY, E1, 0, 0x2000, 0x2000, OPERR),
    ("busy E1, NMCEXC UNFL, INEX2 enabled", BUSY, E1, 0x00010000, 0x0200, 0x0a00, UNFL),
    ("busy E3, UNFL disabled", BUSY, E3, 0, 0x0000, 0x0a00, None),
    ("busy, no E1/E3, UNFL enabled", BUSY, 0, 0, 0x0800, 0x0a00, None),
    ("unimp E3, UNFL enabled", UNIMP, E3, 0, 0x0800, 0x0a00, UNFL),
    ("unimp E1, DZ enabled", UNIMP, E1, 0, 0x0400, 0x0400, DZ),
    ("unimp E1, DZ disabled", UNIMP, E1, 0, 0x0000, 0x0400, None),
]

RUNS = [
    # name, CPU and FPU, extra config lines, checked
    ("68040 default", "68040", ["fpu_strict=false"], True),
    ("68040 exact", "68040", ["fpu_core=exact", "fpu_strict=false"], True),
    ("68040 fpu_softfloat", "68040", ["fpu_softfloat=true", "fpu_strict=false"], True),
    ("68040 host", "68040", ["fpu_core=host", "fpu_strict=false"], False),
]

failures = []


def check(name, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + name + (f" ({detail})" if detail else ""), flush=True)
    if not condition:
        failures.append(name)


def judge(case, r):
    """A list of what is wrong (empty: as expected)."""
    _, kind, e, nm, _, _, vector = case
    frame = BUSY_FRAME if kind == BUSY else UNIMP_FRAME
    bad = []
    if vector is None:
        if r["count"]:
            bad.append(f"{r['count']} exception(s) taken, want none")
        # the frame stays: a later FSAVE gives it back (idle without E1/E3)
        want = frame if e else IDLE_FRAME
        if r["inline"] != want:
            bad.append(f"FSAVE after it {r['inline']:08x}, want {want:08x}")
        return bad
    if r["count"] != 1:
        bad.append(f"{r['count']} exception(s) taken, want 1")
        return bad
    if r["word"] != vector * 4:
        bad.append(f"format/vector {r['word']:04x}, want {vector * 4:04x}")
    if r["pc"] != 6:
        bad.append(f"stacked PC at +{r['pc']:#x}, want +0x6 (the FMOVE after the FRESTORE)")
    if r["d1"] != 2:
        bad.append(f"D1 {r['d1']}, want 2")
    if r["hsave"] != frame:
        bad.append(f"handler FSAVE {r['hsave']:08x}, want {frame:08x}")
    if kind == BUSY:
        if r["ebusy"] & (E1 | E3) != e:
            bad.append(f"handler FSAVE E1/E3 {r['ebusy']:08x}, want {e:08x}")
        if r["w18"] != 0x3f800000:
            bad.append(f"handler FSAVE WBTEMP {r['w18']:08x}, want 3f800000")
        if r["nm"] != nm:
            bad.append(f"handler FSAVE NMNEXC/NMCEXC {r['nm']:08x}, want {nm:08x}")
    else:
        if r["w18"] & (E1 | E3) != e:
            bad.append(f"handler FSAVE E1/E3 {r['w18']:08x}, want {e:08x}")
        if r["w1c"] != 0x3ffe0000:
            bad.append(f"handler FSAVE FPTEMP {r['w1c']:08x}, want 3ffe0000")
    if r["cmd3"] >> 16 != 0x0023:
        bad.append(f"handler FSAVE CMDREG3B {r['cmd3']:08x}, want 0023")
    if r["inline"] != IDLE_FRAME:
        bad.append(f"FSAVE after the handler {r['inline']:08x}, want idle {IDLE_FRAME:08x}")
    return bad


def describe(r):
    if not r["count"]:
        s = "no exception"
    else:
        s = (f"vector {r['word'] & 0xfff:#05x} format {r['word'] >> 12}, PC +{r['pc']:#x}, D1 {r['d1']}, "
             f"handler FSAVE {r['hsave']:08x} E {r['ebusy']:08x} {r['w18']:08x}")
    return s + f", FSAVE after {r['inline']:08x}"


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
        check("embedded ROM bytes match tests/fpu_frestore040_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
        check("embedded ROM labels match tests/fpu_frestore040_rom.S",
              all(syms.get(k) == v for k, v in LABELS.items()))
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    base = LABELS["cases"] - ROM_BASE
    table = []
    for n in range(len(CASES) + 1):
        w = [int.from_bytes(code[base + n * 24 + i * 4:base + n * 24 + i * 4 + 4], "big") for i in range(6)]
        table.append(tuple(w[0:5]))
    check("ROM case table matches CASES",
          table == [tuple(c[1:6]) for c in CASES] + [(0xffffffff, 0, 0, 0, 0)])
    path = os.path.join(work, "fpu_frestore040.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def signed(v):
    return v - (1 << 32) if v & 0x80000000 else v


def read_results(emu):
    out = []
    for n in range(len(CASES)):
        w = [emu.read32(RESULTS + n * SLOT + i * 4) for i in range(12)]
        out.append({"count": w[0], "word": w[1], "pc": signed(w[2]), "d1": w[3], "hsave": w[4],
                    "ebusy": w[5], "w18": w[6], "w1c": w[7], "nm": w[8], "cmd3": w[9], "fpsr": w[10],
                    "inline": w[11]})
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
    work = tempfile.mkdtemp(prefix="amiberry-frestore040-")
    env = dict(os.environ)
    # headless: no display, no session bus (a file dialog cannot reach the desktop)
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "AMIBERRY_CONFIG_DIR"):
        env.pop(var, None)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + os.path.join(work, "no-session-bus"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    keep = os.environ.get("FPU_FRESTORE040_TEST_KEEP")
    try:
        rom = rom_image(work)
        for name, cpu, extra, checked in RUNS:
            results = run_one(binary, env, work, rom, name, cpu, extra)
            for case, r in zip(CASES, results):
                if not checked:
                    print(f"note {name}: {case[0]}: {describe(r)}")
                    continue
                bad = judge(case, r)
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
        sys.exit(f"{len(failures)} 68040 FRESTORE exception check(s) failed")
    print("68040 FRESTORE exception behavioral test passed")


LABELS = {"cases": 0xf80330}
ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f900040000323c03ff429851c9fffc41f8000043fa012c323c00ff20c951c9fffc41f8"
    "00c043fa00b0720620c951c9fffc47fa02004bf90004000020136b00008c41fa0124744876384a80670841fa017c7418"
    "760843f90003f800721822d851c9fffc43f90003f80023ab0004280023ab00083800f23c900000000000f23a480000da"
    "720041fa001423c80000fff8f22b9000000cf22b88000010f35172015281f2000100f22da8000028f23c900000000000"
    "41f90003e000f3102b50002c4bed004047eb00186000ff7223fc600df00d0000fff460fe48e7808041f90003f000f310"
    "52957000302f000e2b400004202f000a90b90000fff82b4000082b41000c2b5000102b68004800142b68001800182b68"
    "001c001c2b68003800200c280060000167082b680004002460062b68003400242f7c00f801a2000a4cdf01014e73302f"
    "0006028000000fff0080dead000023c00000fff060fe00003fff00008000000000000000416000000000000000000000"
    "0000000000000000000000003f8000008000000000000000000000000000000000000000000000000023000000000000"
    "000000000423000000000000000000003ffe0000c0000000000000003c010000a0000000000000004130000000230000"
    "00000000000000000423000000000000000000003ffe0000c0000000000000003c010000a00000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000002000000000000000000080000000a0000000000000000000200000000000000000010000000120000000000"
    "000000000200000000000000000002000000120000000000000000000400000000000000000020000000200000000000"
    "0000000004000000000100000000020000000a00000000000000000002000000000000000000000000000a0000000000"
    "0000000000000000000000000000080000000a00000000000000000102000000000000000000080000000a0000000000"
    "000000010400000000000000000004000000040000000000000000010400000000000000000000000000040000000000"
    "ffffffff0000000000000000000000000000000000000000"
)

if __name__ == "__main__":
    main()
