#!/usr/bin/env python3
"""Behavioral test for the A3000 onboard SCSI (WD33C93 + SDMAC) model.

Boots headless A3000s on a small test Kickstart, tests/wd33c93_rom.S, with a
disk at SCSI ID 0 and a CD at ID 3 on the onboard controller and 16 MB of
motherboard RAM at 0x08000000, and checks (cases as numbered in the ROM):

- defaults: READ(10) from the disk and the CD land in memory (status 0x16,
  CP 0x60); a READ(10) of one 2048-byte CD block with a count of 512 stops
  with status 0x49 and CP 0x46, as a WD33C93A does when the count runs out
  with the target still in DATA IN; the release an A3000 driver uses then
  works as measured on the real machine: Assert ATN leaves the chip idle,
  Negate ACK gives 0x89, a PIO drain takes the 1536 bytes left in the
  block and ends in MESSAGE OUT (0x4E), an ABORT message gives bus free
  (0x41), and the next command to the disk works;
  no bus free is injected and DMA to 0x08000000 lands;
- mbresmem_options=nodma=true with dmac_nodma at its default (ignore): the
  DMA to that RAM completes and its data is lost, as before;
- dmac_nodma=stall and wd33c93_busfree=0,2,cdb: the second command to ID 0
  ends in status 0x41 (unexpected bus free) with CP 0x3A, the next one
  works; the DMA to 0x08000000 gives no interrupt, leaves the SDMAC address
  where it was and the FIFO not empty (ISTR FE_FLG clear) with 16 bytes
  taken from the count; after a WD reset the disk reads again;
- wd33c93_busfree=0,2,select: the second command ends in 0x41 with CP 0x10.

With AMIBERRY_BASELINE_BIN set, the same runs are made on that binary and
their results listed (informational).

Usage: wd33c93_test.py <path-to-amiberry>
"""

import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # no __pycache__ in the source tree
from fpu_fcmp_test import Emulator  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "wd33c93_rom.S")
ROM_SIZE = 512 * 1024
RESULTS = 0x40000
NCASES = 7
MARK = 0xeeeeeeee
FE_FLG = 0x01


def disk_word(lba):
    return 0xd1500000 + lba


def cd_word(lba):
    return 0xcd000000 + lba


# name, extra config lines, {case: {field: expected}}
OK = {"int": 1, "status": 0x16, "cp": 0x60, "lun": 0}
BASE = {
    0: dict(OK, data=disk_word(0)),
    1: dict(OK, data=cd_word(16)),
    2: {"int": 1, "status": 0x49, "cp": 0x46, "atn_as": 0, "ack_ss": 0x89, "drained": 1536,
        "drain_ss": 0x4e, "abort_ss": 0x41, "abort_as": 0},
    3: dict(OK, data=disk_word(1)),
    4: dict(OK, data=disk_word(2)),
    5: dict(OK, data=disk_word(3), acr=0x08000200),
    6: dict(OK, data=disk_word(4)),
}
RUNS = [
    ("defaults", [], BASE),
    ("nodma, dmac_nodma ignore", ["mbresmem_options=nodma=true"],
     {**BASE, 5: dict(OK, data=MARK, acr=0x08000200)}),
    ("nodma, dmac_nodma=stall, wd33c93_busfree=0,2,cdb",
     ["mbresmem_options=nodma=true", "dmac_nodma=stall", "wd33c93_busfree=0,2,cdb"],
     {**BASE, 3: {"int": 1, "status": 0x41, "cp": 0x3a, "data": MARK},
      5: {"int": 0, "acr": 0x08000000, "fe": 0, "tc": 512 - 16}}),
    ("wd33c93_busfree=0,2,select", ["wd33c93_busfree=0,2,select"],
     {**BASE, 3: {"int": 1, "status": 0x41, "cp": 0x10, "data": MARK}}),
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
    subprocess.run([tools[0], "-m68030", "-o", obj, ROM_SOURCE], check=True)
    subprocess.run([tools[1], "-e", "0xf80000", "-Ttext=0xf80000", "-o", elf, obj], check=True)
    subprocess.run([tools[2], "-O", "binary", elf, binf], check=True)
    with open(binf, "rb") as f:
        return f.read()


def rom_image(work):
    code = assemble(work)
    embedded = bytes.fromhex(ROM_HEX)
    if code is not None:
        check("embedded ROM bytes match tests/wd33c93_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    path = os.path.join(work, "wd33c93.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def media(work):
    disk = os.path.join(work, "disk.hdf")
    with open(disk, "wb") as f:
        for lba in range(2048):
            f.write(struct.pack(">I", disk_word(lba)) + bytes(508))
    cd = os.path.join(work, "cd.iso")
    with open(cd, "wb") as f:
        for lba in range(64):
            f.write(struct.pack(">I", cd_word(lba)) + bytes(2044))
    return disk, cd


def write_config(work, name, rom, disk, cd, extra):
    lines = [
        "config_description=WD33C93 test",
        f"kickstart_rom_file={rom}",
        "chipset_compatible=A3000", "chipset=ecs",
        "cpu_model=68030", "cpu_24bit_addressing=false", "cycle_exact=false", "cpu_cycle_exact=false",
        "cpu_compatible=false", "cpu_speed=max", "cachesize=0",
        "chipmem_size=4", "mbresmem_size=16", "nr_floppies=0", "floppy0type=-1", "sound_output=none",
        "scsi_a3000=true",
        f"uaehf0=hdf,rw,DH0:{disk},0,0,0,512,0,,scsi0_a3000",
        f"cdimage0={cd},image",
        "uaehf1=cd0,ro,:,0,0,0,2048,0,,scsi3_a3000",
    ]
    lines += list(extra)
    path = os.path.join(work, name + ".uae")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


def run_one(binary, env, work, rom, disk, cd, name, extra, label):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"{label}_{name}")
    cfg = write_config(work, tag, rom, disk, cd, extra)
    emu = Emulator(binary, env, cfg, work, tag)
    try:
        emu.wait_done()
        res = {}
        for n in range(NCASES):
            w = [emu.read32(RESULTS + n * 0x40 + i * 4) for i in range(14)]
            res[n] = {"int": w[0], "status": w[1], "cp": w[2], "tc": w[3], "acr": w[4],
                      "fe": w[5] & FE_FLG, "istr": w[5], "data": w[6], "lun": w[7],
                      "atn_as": w[8], "ack_ss": w[9], "drained": w[10], "drain_ss": w[11],
                      "abort_ss": w[12], "abort_as": w[13]}
        hits = emu.request("GET_CONFIG", "wd33c93_busfree_hits")
        return res, hits
    finally:
        emu.quit()


def show(res):
    return "; ".join(f"{n}: int {r['int']} st {r['status']:02x} cp {r['cp']:02x} tc {r['tc']} "
                     f"acr {r['acr']:08x} istr {r['istr']:02x} data {r['data']:08x}"
                     + (f" | atn as {r['atn_as']:02x} ack {r['ack_ss']:02x} drained {r['drained']}"
                        f" end {r['drain_ss']:02x} abort {r['abort_ss']:02x} as {r['abort_as']:02x}"
                        if n == 2 else "")
                     for n, r in sorted(res.items()))


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    binary = sys.argv[1]
    work = tempfile.mkdtemp(prefix="amiberry-wd33c93-")
    env = dict(os.environ)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    env.pop("AMIBERRY_CONFIG_DIR", None)
    keep = os.environ.get("WD33C93_TEST_KEEP")
    baseline = os.environ.get("AMIBERRY_BASELINE_BIN")
    try:
        rom = rom_image(work)
        disk, cd = media(work)
        for name, extra, want in RUNS:
            res, hits = run_one(binary, env, work, rom, disk, cd, name, extra, "test")
            print(f"     {name}: {show(res)}; injected {hits}")
            for n in range(NCASES):
                bad = [f"{k} {res[n][k]:#x} want {v:#x}" for k, v in want[n].items() if res[n][k] != v]
                check(f"{name}: case {n}", not bad, ", ".join(bad))
            if any("busfree" in e for e in extra):
                check(f"{name}: one bus free injected", hits == "OK\t1", hits)
            if baseline:
                ref, _ = run_one(baseline, env, work, rom, disk, cd, name, extra, "base")
                print(f"note baseline {name}: {show(ref)}")
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} WD33C93 check(s) failed")
    print("WD33C93 behavioral test passed")


ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f900040000323c00ff429851c9fffc41f8000043fa0348323c00ff20c951c9fffc6100"
    "022043f9000400007400263c0000020045fa034047f9000200006100021e43f9000400407403263c0000080045fa0356"
    "47f9000200006100020243f9000400807403263c0000020045fa033a47f900020000610001e6610000c443f9000400c0"
    "7400263c0000020045fa02f247f900020000610001c643f9000401007400263c0000020045fa02e047f9000200006100"
    "01aa43f9000401407400263c0000020045fa02ce47f9080000006100018e33fc000000dd003e6100016843f900040180"
    "7400263c0000020045fa02b047f9000200006100016623fc600df00d0000fff460fe13c000dd004113c100dd00434e75"
    "13c000dd00417200123900dd00434e752a3c00061a800839000700dd00416608538566f278004e7578014e7570187202"
    "6100ffc0610000ee123900dd00410281000000ff23410020701872036100ffa46100ffbe70176100ffa8234100247001"
    "720c6100ff8e701272006100ff86701372086100ff7e701472006100ff76701872206100ff6e7c002a3c00061a801239"
    "00dd004108010000671070196100ff6252862a3c00061a8060e4080100076604538566da2346002870176100ff442341"
    "002c701272006100ff2a70136100ff24701472016100ff1c7018223c000000a06100ff102a3c00061a800839000000dd"
    "00416604538566f2701972066100fef46100ff0e70176100fef82341003061000014123900dd00410281000000ff2341"
    "00344e752a3c000007d0538566fc4e75700072076100febc701872006100feb46100fece70176000feb826bceeeeeeee"
    "33fc000000dd003e33fc000000dd000a200b484033c000dd000c484033c000dd000e33fc000000dd00127001223c0000"
    "00806100fe6e700272206100fe66701522026100fe5e700f72006100fe56701072006100fe4e7012220348416100fe44"
    "70132203e0896100fe3a701422036100fe3270037c09121a6100fe28528051cefff6701872096100fe1a6100fe342284"
    "70176100fe1c2341000470106100fe122341000870126100fe082e01e18f70136100fdfe8e81e18f70146100fdf48e81"
    "2347000c3e3900dd000c48473e3900dd000e2347001033fc000000dd003e7e003e3900dd001e2347001423530018700f"
    "6100fdbe2341001c4e75302f0006028000000fff0080dead000023c00000fff060fe2800000000000000010028000000"
    "00010000010028000000000200000100280000000003000001002800000000040000010028000000001000000100"
)

if __name__ == "__main__":
    main()
