#!/usr/bin/env python3
"""Behavioral test for the 68040/68060 instruction cache model.

Boots headless A4000s with a 68040 and a 68060, their MMUs and the cache
model on (cpu_compatible), on a small test Kickstart, tests/cpu_cache040_rom.S.
It maps one physical code page at two logical addresses, runs code there,
rewrites it through the other mapping and runs it again before and after a
cache operation given the physical address. Checks, per CPU:
  - the cache is physically tagged: code cached through one mapping is
    still what runs through the other one after a store (the store does not
    reach the instruction cache), and what runs through the first one;
  - CINVL, CINVP, CPUSHL, CPUSHP on the instruction cache or both caches,
    CINVA and CPUSHA on the instruction cache drop the old code;
  - CINVL on the data cache only, and no operation, leave the old code;
  - taking a trap to a handler at logical address L does not cache the
    line at physical address L.

Usage: cpu_cache040_test.py <path-to-amiberry>
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # no __pycache__ in the source tree
from fpu_fcmp_test import Emulator  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "cpu_cache040_rom.S")
ROM_SIZE = 512 * 1024

RESULTS = 0x40000
OLD, NEW = 1, 2

# case, name, result after the cache operation
CASES = [
    (0, "CINVL IC", NEW),
    (1, "CINVP IC", NEW),
    (2, "CPUSHL IC", NEW),
    (3, "CPUSHP IC", NEW),
    (4, "CPUSHL BC", NEW),
    (5, "CPUSHP BC", NEW),
    (6, "CINVA IC", NEW),
    (7, "CPUSHA IC", NEW),
    (8, "CINVL DC", OLD),
    (9, "no cache operation", OLD),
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
    subprocess.run([tools[0], "-m68040", "-o", obj, ROM_SOURCE], check=True)
    subprocess.run([tools[1], "-e", "0xf80000", "-Ttext=0xf80000", "-o", elf, obj], check=True)
    subprocess.run([tools[2], "-O", "binary", elf, binf], check=True)
    with open(binf, "rb") as f:
        return f.read()


def rom_image(work):
    code = assemble(work)
    embedded = bytes.fromhex(ROM_HEX)
    if code is not None:
        check("embedded ROM bytes match tests/cpu_cache040_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    path = os.path.join(work, "cpu_cache040.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def write_config(work, name, rom, cpu):
    lines = [
        "config_description=68040/68060 instruction cache test",
        f"kickstart_rom_file={rom}",
        "chipset_compatible=A4000", "chipset=aga",
        f"cpu_model={cpu}", f"mmu_model={cpu}", f"fpu_model={cpu}",
        "cpu_24bit_addressing=false", "cycle_exact=false", "cpu_cycle_exact=false",
        "cpu_compatible=true", "cpu_data_cache=false", "cpu_speed=max", "cachesize=0",
        "chipmem_size=4", "a3000mem_size=16",
        "nr_floppies=0", "floppy0type=-1", "sound_output=none",
    ]
    path = os.path.join(work, name + ".uae")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


def run_cpu(binary, env, work, rom, cpu):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"icache_{cpu}")
    emu = Emulator(binary, env, write_config(work, tag, rom, cpu), work, tag)
    try:
        emu.wait_done()
        cases = {n: [emu.read32(RESULTS + n * 0x10 + i * 4) for i in range(4)] for n, _, _ in CASES}
        trap = emu.read32(RESULTS + 0xa0)
    finally:
        emu.quit()
    for n, name, after in CASES:
        r = cases[n]
        check(f"{cpu} {name}: first run {r[0]}, other mapping {r[1]}, first mapping {r[2]}, after {r[3]}",
              r == [OLD, OLD, OLD, after], f"want {OLD} {OLD} {OLD} {after}")
    check(f"{cpu} trap to a handler: no line cached at its logical address as physical, got {trap}",
          trap == NEW, f"want {NEW}")


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    binary = sys.argv[1]
    work = tempfile.mkdtemp(prefix="amiberry-icache-")
    env = dict(os.environ)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    env.pop("AMIBERRY_CONFIG_DIR", None)
    keep = os.environ.get("CPU_CACHE040_TEST_KEEP")
    try:
        rom = rom_image(work)
        for cpu in ("68040", "68060"):
            run_cpu(binary, env, work, rom, cpu)
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} instruction cache check(s) failed")
    print("68040/68060 instruction cache behavioral test passed")


ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "4e7b00024e7b000342b90000fff042b90000fff441f8000045f90703300043fa01da323c00ff20c924c951c9fffa41f9"
    "07000000323c013f429851c9fffc41f900040000323c003f429851c9fffc23fc070002020700000c23fc070004020700"
    "030023fc070100010700048023fc070100010700048423fc070300010700048823fc070330010700048c23fc07034001"
    "0700049023fc07031001070004c0203c0000c0404e7b00044e7b000670004e7b00054e7b0007203c070000004e7b0806"
    "4e7b0807f518203c000080004e7b00034ff907025000203c070230004e7b0801f4d8203c000080004e7b000276006100"
    "00baf488610000fe7601610000aef490610000f27602610000a2f4a8610000e6760361000096f4b0610000da76046100"
    "008af4e8610000ce76056100007ef4f0610000c2760661000072f498610000b6760761000066f4b8610000aa76086100"
    "005af4486100009e76096100004e4e716100009243f90702210045f90703010022bc70014e7524bc4e734e7123ca0702"
    "3084f4984e4122bc70024e754e9123c0000400a043fa006423c90702308423fc600df00d0000fff460fe2003ed880680"
    "0000010043f907020000d3c045f907021000d5c041f907010000d1c02003e98849f900040000d9c024bc70014e75f498"
    "4e9128c024bc70024e754e9228c04e9128c04e754e9128c04e75302f0006028000000fff0080dead000023c00000fff0"
    "60fe"
)

if __name__ == "__main__":
    main()
