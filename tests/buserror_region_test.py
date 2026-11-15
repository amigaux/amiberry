#!/usr/bin/env python3
"""Behavioral test for the buserror_region option.

Boots a headless 68030 A4000 (16 MB motherboard RAM at 0x07000000, a 16 MB
Zorro III RAM board at 0x40000000) on a small test Kickstart,
tests/buserror_region_rom.S, which runs a script of CPU accesses each time the
host asks over the IPC socket and stores, per access, whether it completed or
bus-errored and the exception frame. Checks:
  - regions from the .uae config: reads, writes, TAS and MOVES inside a region
    bus-error with the 68030 frame (fault address, SSW, data output buffer),
    inside a board's decode, in unassigned space and through an MMU mapping
    (the frame names the logical address, PTEST still reports the page
    resident); accesses next to a region complete; the per-region counters;
  - SET_CONFIG/GET_CONFIG: buserror_region, _add, _remove, _clear, _hits, and
    their errors; a cleared list gives the run of an emulator without regions;
  - a handler that waits until the host removes the region and returns with
    RTE: the read or write is rerun through the MMU mapping and completes;
  - the 68040 and 68060 cores (MMU off): access-error frames;
  - with no region, the stored results equal those of a reference binary
    (AMIBERRY_BASELINE_BIN, optional: an earlier build without the option).

Usage: buserror_region_test.py <path-to-amiberry>
"""

import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "buserror_region_rom.S")
ROM_SIZE = 512 * 1024

UNEXP, DONE, READY, NOPHASEB, GO = 0xfff0, 0xfff4, 0xfff8, 0xffec, 0xfffc
RETRY, WAITING, STAGE = 0xffdc, 0xffd4, 0xffd0
RESULTS = 0x40000
COMPLETED, FAULTED = 0x0000beef, 0xb0e00002

# The ROM code from tests/buserror_region_rom.S, assembled (see the build
# line there). Used when no m68k assembler is installed; when one is, the
# source is assembled and must give these bytes.
ROM_HEX = None  # set at the end of this file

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
        check("embedded ROM bytes match tests/buserror_region_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    path = os.path.join(work, "buserror_region.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


class Emulator:
    def __init__(self, binary, env, config, work, name):
        self.output = []
        self.log = os.path.join(work, name + ".log")
        self.proc = subprocess.Popen(
            [binary, "--log", "-f", config, "-G"], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        threading.Thread(target=self._drain, daemon=True).start()
        deadline = time.monotonic() + 60
        self.endpoint = None
        while self.endpoint is None and time.monotonic() < deadline and self.proc.poll() is None:
            for line in list(self.output):
                m = re.search(r"IPC: Listening on (\S+)", line)
                if m:
                    self.endpoint = m.group(1)
            time.sleep(0.05)
        if self.endpoint is None:
            self.kill()
            sys.exit("IPC endpoint never reported; output:\n" + "".join(self.output[-40:]))
        self.sock = None
        deadline = time.monotonic() + 30
        while self.sock is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(self.endpoint)
                s.settimeout(20)
                self.sock = s
            except OSError:
                s.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.buf = b""

    def _drain(self):
        for raw in self.proc.stdout:
            self.output.append(raw.decode(errors="replace"))

    def request(self, *parts):
        self.sock.sendall("\t".join(parts).encode() + b"\n")
        while b"\n" not in self.buf:
            data = self.sock.recv(65536)
            if not data:
                raise RuntimeError("IPC connection closed")
            self.buf += data
        line, self.buf = self.buf.split(b"\n", 1)
        return line.decode(errors="replace")

    def read32(self, addr):
        reply = self.request("READ_MEM", hex(addr), "4")
        if not reply.startswith("OK\t"):
            raise RuntimeError(f"READ_MEM {addr:#x}: {reply}")
        return int(reply.split("\t")[1]) & 0xffffffff

    def write32(self, addr, value):
        reply = self.request("WRITE_MEM", hex(addr), "4", str(value))
        if not reply.startswith("OK"):
            raise RuntimeError(f"WRITE_MEM {addr:#x}: {reply}")

    def wait_ready(self):
        deadline = time.monotonic() + 60
        while self.read32(READY) != 1:
            if time.monotonic() > deadline:
                raise RuntimeError("test ROM never set READY")
            time.sleep(0.05)

    def run(self, n, step=None):
        """Run the access script once (run number n); results per slot.
        step(emu) is called while waiting, for the host side of phase C."""
        self.write32(GO, n)
        deadline = time.monotonic() + 30
        while self.read32(DONE) != n:
            if step:
                step(self)
            unexp = self.read32(UNEXP)
            if unexp:
                raise RuntimeError(f"unexpected exception, UNEXP={unexp:#010x}")
            if time.monotonic() > deadline:
                raise RuntimeError(f"run {n} never finished")
            time.sleep(0.02)
        base = RESULTS + (n - 1) * 0x1000
        slots = {}
        for t in range(32):
            words = [self.read32(base + t * 0x80 + i * 4) for i in range(26)]
            slots[t] = {"status": words[0], "value": words[1],
                        "frame": b"".join(struct.pack(">I", w) for w in words[2:])}
        return slots

    def quit(self):
        try:
            self.request("QUIT")
            self.proc.wait(20)
        except Exception:
            pass
        self.kill()
        with open(self.log, "w") as f:
            f.write("".join(self.output))

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


def frame030(slot):
    f = slot["frame"]
    sr, pc, fv, iw, ssw = struct.unpack(">HIHHH", f[:12])
    return {"sr": sr, "pc": pc, "format": fv >> 12, "vector": fv & 0xfff, "ssw": ssw,
            "addr": struct.unpack(">I", f[16:20])[0], "dob": struct.unpack(">I", f[24:28])[0]}


def frame040(slot):
    f = slot["frame"]
    sr, pc, fv, ea, ssw = struct.unpack(">HIHIH", f[:14])
    return {"format": fv >> 12, "vector": fv & 0xfff, "ea": ea, "ssw": ssw,
            "fa": struct.unpack(">I", f[20:24])[0]}


def frame060(slot):
    f = slot["frame"]
    sr, pc, fv, fa, fslw = struct.unpack(">HIHII", f[:16])
    return {"format": fv >> 12, "vector": fv & 0xfff, "fa": fa, "fslw": fslw}


# 68030 SSW: DF 0x0100 (+ the emulator's internal 0x0200), RM 0x80, RW 0x40,
# SIZE 0x30 (B 0x10, W 0x20, L 0x00), FC 0x07
def expect_fault030(slots, t, name, addr, ssw, fmt=0xB, dob=None):
    s = slots[t]
    if s["status"] != FAULTED:
        check(name, False, f"status {s['status']:#010x}")
        return
    f = frame030(s)
    ok = f["vector"] == 8 and f["format"] == fmt and f["addr"] == addr and f["ssw"] == ssw
    if dob is not None:
        ok = ok and f["dob"] == dob
    check(name, ok, f"format {f['format']:X} vector {f['vector']:#x} fault address {f['addr']:#010x} "
          f"SSW {f['ssw']:#06x} DOB {f['dob']:#010x}")


def expect_done(slots, t, name, value=None):
    s = slots[t]
    ok = s["status"] == COMPLETED and (value is None or s["value"] == value)
    check(name, ok, f"status {s['status']:#010x} value {s['value']:#010x}")


def write_config(work, name, rom, cpu="68030", extra=()):
    lines = [
        "config_description=buserror_region test",
        f"kickstart_rom_file={rom}",
        "chipset_compatible=A4000", "chipset=aga",
        f"cpu_model={cpu}", f"mmu_model={cpu}",
        "cpu_24bit_addressing=false", "cycle_exact=false", "cpu_cycle_exact=false",
        "cpu_compatible=false", "cpu_speed=max",
        "chipmem_size=4", "a3000mem_size=16", "z3mem_size=16",
        "nr_floppies=0", "floppy0type=-1", "sound_output=none",
    ]
    if cpu in ("68040", "68060"):
        lines.append(f"fpu_model={cpu}")
    lines += list(extra)
    path = os.path.join(work, name + ".uae")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


REGIONS = ["0x07001000,0x1000", "0xfffff000,0x1000", "0x40010000,0x1000"]


def phase_a_030(slots, tag, board_region=True):
    expect_fault030(slots, 31, f"{tag}: write inside, before the run", 0x07001004, 0x0305, 0xA, 0x11111111)
    expect_fault030(slots, 0, f"{tag}: read.l inside motherboard RAM", 0x07001004, 0x0345)
    expect_done(slots, 1, f"{tag}: read.l next to the region completes", 0x12345678)
    expect_fault030(slots, 2, f"{tag}: read.w at the region's last word", 0x07001ffe, 0x0365)
    expect_fault030(slots, 3, f"{tag}: read.b at the region's last byte", 0x07001fff, 0x0355)
    expect_fault030(slots, 4, f"{tag}: write.l inside, last write: short frame", 0x07001008, 0x0305, 0xA, 0xcafebabe)
    expect_fault030(slots, 5, f"{tag}: read.w of 0xfffffffa, unassigned space", 0xfffffffa, 0x0365)
    expect_done(slots, 6, f"{tag}: read below the unassigned region completes")
    if board_region:
        expect_fault030(slots, 7, f"{tag}: read.l inside the Zorro III board", 0x40010100, 0x0345)
    expect_done(slots, 8, f"{tag}: read.l of the board next to the region completes", 0x40011000)
    # the second bus cycle of a misaligned long: 2 bytes left, SIZE word
    expect_fault030(slots, 9, f"{tag}: misaligned read.l: the second word faults", 0x07001000, 0x0365)
    expect_fault030(slots, 10, f"{tag}: TAS inside: read-modify-write", 0x07001010, 0x03d5)
    expect_fault030(slots, 11, f"{tag}: MOVES with SFC=1", 0x07001004, 0x0341)
    expect_done(slots, 12, f"{tag}: read.l just below the region completes", 0x0ffc0ffc)
    expect_fault030(slots, 13, f"{tag}: write.w inside", 0x07001010, 0x0325, 0xA, None)


def phase_b_030(slots, tag):
    expect_fault030(slots, 16, f"{tag}: MMU on: read.l names the logical address", 0x50001004, 0x0345)
    mmusr = slots[17]["value"] & 0xffff
    check(f"{tag}: MMU on: PTEST says the page is resident (no B, L, S, W, I)", (mmusr & 0xec00) == 0,
          f"MMUSR {mmusr:#06x}")
    expect_done(slots, 18, f"{tag}: MMU on: read next to the region completes", 0x12345678)
    expect_fault030(slots, 19, f"{tag}: MMU on: write.w names the logical address", 0x50001ffe, 0x0325, 0xA)
    expect_fault030(slots, 20, f"{tag}: MMU on: read.w of 0xfffffffa", 0xfffffffa, 0x0365)
    expect_fault030(slots, 21, f"{tag}: MMU on: user-mode read, FC 1", 0x50001004, 0x0341)


def phase_c_step(e, hits):
    """Host side of phase C: add the region at each STAGE, remove it (all
    regions) while the handler waits, then let the handler return."""
    stage, waiting = e.read32(STAGE), e.read32(WAITING)
    if stage in (1, 3):
        e.request("SET_CONFIG", "buserror_region_add", "0x07003000,0x1000")
        e.write32(STAGE, stage + 1)
    elif waiting:
        hits.append(e.request("GET_CONFIG", "buserror_region_hits"))
        e.request("SET_CONFIG", "buserror_region_clear", "1")
        e.write32(WAITING, 0)


def phase_c_check(slots, hits, tag):
    check(f"{tag}: RTE: each access faulted once before the region went",
          len(hits) == 2 and all(h.endswith("0x07003000,0x1000=1") for h in hits), repr(hits))
    for t, what, value, fmt, ssw in ((24, "read", 0x7e7e7e7e, 0xB, 0x0345), (25, "write", 0, 0xA, 0x0305)):
        f = frame030(slots[t])
        check(f"{tag}: RTE: the {what} of logical 0x50003004 faulted ({fmt:X}, SSW {ssw:#06x})",
              f["format"] == fmt and f["vector"] == 8 and f["addr"] == 0x50003004 and f["ssw"] == ssw,
              f"format {f['format']:X} fault address {f['addr']:#010x} SSW {f['ssw']:#06x}")
        expect_done(slots, t, f"{tag}: RTE: the {what} is rerun and completes", value)
    expect_done(slots, 26, f"{tag}: RTE: the rerun write reached the RAM", 0x5a5a5a5a)


def all_completed(slots, tests):
    return all(slots[t]["status"] == COMPLETED for t in tests)


TESTS_A = [31] + list(range(0, 14))
TESTS_B = [16, 18, 19, 20, 21]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    binary = sys.argv[1]
    work = tempfile.mkdtemp(prefix="amiberry-berr-")
    env = dict(os.environ)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    env.pop("AMIBERRY_CONFIG_DIR", None)
    keep = os.environ.get("BUSERROR_TEST_KEEP")
    emus = []
    try:
        rom = rom_image(work)

        # --- 68030, regions from the config ---
        cfg = write_config(work, "on030", rom, extra=[f"buserror_region={r}" for r in REGIONS])
        emu = Emulator(binary, env, cfg, work, "on030")
        emus.append(emu)
        emu.wait_ready()
        reply = emu.request("GET_CONFIG", "buserror_region")
        check("GET_CONFIG buserror_region lists the config's regions",
              reply == "OK\t0x07001000,0x1000;0xfffff000,0x1000;0x40010000,0x1000", reply)
        slots = emu.run(1)
        phase_a_030(slots, "030 config")
        phase_b_030(slots, "030 config")
        reply = emu.request("GET_CONFIG", "buserror_region_hits")
        check("per-region counters", reply == "OK\t0x07001000,0x1000=12;0xfffff000,0x1000=2;0x40010000,0x1000=1",
              reply)

        # cleared at run time: every access completes
        check("SET_CONFIG buserror_region_clear", emu.request("SET_CONFIG", "buserror_region_clear", "1") == "OK")
        check("GET_CONFIG after clear", emu.request("GET_CONFIG", "buserror_region") == "OK\tnone")
        cleared = emu.run(2)
        check("cleared: every access completes", all_completed(cleared, TESTS_A + TESTS_B),
              ", ".join(f"{t}:{cleared[t]['status']:#x}" for t in TESTS_A + TESTS_B if cleared[t]["status"] != COMPLETED))
        expect_done(cleared, 0, "cleared: read.l inside reads the RAM", 0x11111111)
        expect_done(cleared, 16, "cleared: MMU on: read through the mapping reads the RAM", 0x11111111)

        # set at run time, one region
        check("SET_CONFIG buserror_region_add",
              emu.request("SET_CONFIG", "buserror_region_add", "$40010000,4096") == "OK")
        reply = emu.request("GET_CONFIG", "buserror_region_hits")
        check("added region starts at zero", reply == "OK\t0x40010000,0x1000=0", reply)
        slots = emu.run(3)
        expect_fault030(slots, 7, "runtime add: read.l inside the board", 0x40010100, 0x0345)
        check("runtime add: everything else completes", all_completed(slots, [t for t in TESTS_A + TESTS_B if t != 7]))
        check("SET_CONFIG buserror_region (list)",
              emu.request("SET_CONFIG", "buserror_region", "0xfffff000,0x1000;0x07001000,0x1000") == "OK")
        reply = emu.request("GET_CONFIG", "buserror_region_hits")
        check("replaced list: counters of dropped regions go", reply == "OK\t0xfffff000,0x1000=0;0x07001000,0x1000=0", reply)
        slots = emu.run(4)
        phase_a_030(slots, "030 runtime list", board_region=False)
        expect_done(slots, 7, "runtime list: the board is no longer a region")
        phase_b_030(slots, "030 runtime list")
        check("SET_CONFIG buserror_region_remove",
              emu.request("SET_CONFIG", "buserror_region_remove", "0x07001000,0x1000") == "OK")
        check("remove of a missing region is refused",
              emu.request("SET_CONFIG", "buserror_region_remove", "0x07001000,0x1000").startswith("ERROR"))
        check("buserror_region_hits 0 zeroes the counters",
              emu.request("SET_CONFIG", "buserror_region_hits", "0") == "OK" and
              emu.request("GET_CONFIG", "buserror_region_hits") == "OK\t0xfffff000,0x1000=0")
        for bad in ["0x1000", "0x1000,0", "0xfffff000,0x2000", "x,1", "0x1000,0x10,3", "-1,4"]:
            check(f"invalid region '{bad}' refused",
                  emu.request("SET_CONFIG", "buserror_region_add", bad).startswith("ERROR"))
        emu.request("SET_CONFIG", "buserror_region_clear", "1")
        for i in range(8):
            emu.request("SET_CONFIG", "buserror_region_add", f"0x{0x60000000 + i * 0x1000:x},0x1000")
        check("a ninth region is refused",
              emu.request("SET_CONFIG", "buserror_region_add", "0x70000000,0x1000").startswith("ERROR"))
        check("re-adding a listed region is accepted once",
              emu.request("SET_CONFIG", "buserror_region_add", "0x60000000,0x1000") == "OK" and
              emu.request("GET_CONFIG", "buserror_region").count(";") == 7)
        emu.request("SET_CONFIG", "buserror_region_clear", "1")
        emu.quit()
        with open(emu.log) as f:
            log = f.read()
        check("the log names the first hits", "buserror_region 0: read.L logical 07001004 physical 07001004" in log)
        check("the log names logical and physical under the MMU",
              "logical 50001004 physical 07001004" in log)

        # --- 68030 without regions; same results as the reference binary ---
        cfg = write_config(work, "off030", rom)
        emu = Emulator(binary, env, cfg, work, "off030")
        emus.append(emu)
        emu.wait_ready()
        check("no regions: GET_CONFIG buserror_region", emu.request("GET_CONFIG", "buserror_region") == "OK\tnone")
        off = emu.run(1)

        # phase C: the handler returns with RTE once the host has removed the
        # region; the access is rerun and completes
        emu.write32(RETRY, 1)
        hits = []
        retry = emu.run(2, lambda e: phase_c_step(e, hits))
        emu.quit()
        phase_c_check(retry, hits, "030")

        check("no regions: every access completes", all_completed(off, TESTS_A + TESTS_B))
        # MMUSR M (0x0200) in the PTEST record: run 1 of the first instance
        # wrote the page (the write faulted on the bus, after the table walk)
        cleared[17] = dict(cleared[17], value=cleared[17]["value"] & ~0x0200)
        diff = [t for t in TESTS_A + TESTS_B + [17] if off[t] != cleared[t]]
        check("no regions: same stored results as after buserror_region_clear", not diff,
              "; ".join(f"{t}: {off[t]['status']:#x}/{off[t]['value']:#x} vs {cleared[t]['status']:#x}/{cleared[t]['value']:#x}"
                        for t in diff))
        baseline = os.environ.get("AMIBERRY_BASELINE_BIN")
        if baseline:
            emu = Emulator(baseline, env, cfg, work, "base030")
            emus.append(emu)
            emu.wait_ready()
            ref = emu.run(1)
            emu.quit()
            check("no regions: stored results equal the reference binary's", ref == off)

        # --- 68030 core with cpu_compatible (prefetch / state paths) ---
        cfg = write_config(work, "on030c", rom, extra=["cpu_compatible=true"] + [f"buserror_region={r}" for r in REGIONS])
        emu = Emulator(binary, env, cfg, work, "on030c")
        emus.append(emu)
        emu.wait_ready()
        emu.write32(RETRY, 1)
        hits = []
        slots = emu.run(1, lambda e: phase_c_step(e, hits))
        emu.quit()
        phase_a_030(slots, "030 compatible")
        phase_b_030(slots, "030 compatible")
        phase_c_check(slots, hits, "030 compatible")

        # --- 68040 and 68060, MMU off ---
        for cpu in ("68040", "68060"):
            cfg = write_config(work, "on" + cpu, rom, cpu, [f"buserror_region={r}" for r in REGIONS])
            emu = Emulator(binary, env, cfg, work, "on" + cpu)
            emus.append(emu)
            emu.wait_ready()
            emu.write32(NOPHASEB, 1)
            slots = emu.run(1)
            reply = emu.request("GET_CONFIG", "buserror_region_hits")
            emu.quit()
            check(f"{cpu}: counters", reply.startswith("OK\t0x07001000,0x1000="), reply)
            cases = [(0, 0x07001004, False, 2), (2, 0x07001ffe, False, 1), (3, 0x07001fff, False, 0),
                     (4, 0x07001008, True, 2), (5, 0xfffffffa, False, 1), (7, 0x40010100, False, 2)]
            for t, addr, write, size in cases:
                s = slots[t]
                if s["status"] != FAULTED:
                    check(f"{cpu}: access {t} bus-errors", False, f"status {s['status']:#010x}")
                    continue
                if cpu == "68040":
                    f = frame040(s)
                    want = (0x40 if size == 1 else 0x20 if size == 0 else 0) | (0 if write else 0x100) | 5
                    check(f"{cpu}: access {t}: format 7, FA {addr:#010x}, SSW without ATC",
                          f["format"] == 7 and f["vector"] == 8 and f["fa"] == addr and f["ssw"] == want,
                          f"format {f['format']} FA {f['fa']:#010x} SSW {f['ssw']:#06x}")
                else:
                    f = frame060(s)
                    sz = {0: 0x00200000, 1: 0x00400000, 2: 0}[size]
                    want = (0x00800000 | 0x10 if write else 0x01000000 | 0x20) | 0x00050000 | sz
                    check(f"{cpu}: access {t}: format 4, FA {addr:#010x}, FSLW {'WE' if write else 'RE'}",
                          f["format"] == 4 and f["vector"] == 8 and f["fa"] == addr and f["fslw"] == want,
                          f"format {f['format']} FA {f['fa']:#010x} FSLW {f['fslw']:#010x}")
            expect_done(slots, 1, f"{cpu}: read next to the region completes", 0x12345678)
            expect_done(slots, 8, f"{cpu}: read of the board next to the region completes", 0x40011000)
    finally:
        for e in emus:
            e.kill()
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} buserror_region check(s) failed")
    print("buserror_region behavioral test passed")


ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "4e7b000241f8000043fa0528323c00ff20c951c9fffc43fa04b621c9000843fa050421c900bc42b90000fff042b90000"
    "fff442b90000fffc42b90000ffe842b90000ffec42b90000ffdc42b90000ffd842b90000ffd442b90000ffd033fc4000"
    "ff000044610004e423fc000000010000fff820390000fffcb0b90000ffe867f223c00000ffe85380720ce3a806800004"
    "00002840227c0700200022bc12345678227c07000ffc22bc0ffc0ffc227c4001100022bc40011000227c07001004243c"
    "111111114dec0f80429641fa001623c80000ffe0700022822cbc0000beef2d400004227c070010044dd4429641fa0016"
    "23c80000ffe0700020112cbc0000beef2d400004227c070020004dec0080429641fa001623c80000ffe0700020112cbc"
    "0000beef2d400004227c07001ffe4dec0100429641fa001623c80000ffe0700030112cbc0000beef2d400004227c0700"
    "1fff4dec0180429641fa001623c80000ffe0700010112cbc0000beef2d400004227c07001008243ccafebabe4dec0200"
    "429641fa001623c80000ffe0700022822cbc0000beef2d400004227cfffffffa4dec0280429641fa001623c80000ffe0"
    "700030112cbc0000beef2d400004227cffffeffc4dec0300429641fa001623c80000ffe0700020112cbc0000beef2d40"
    "0004227c400101004dec0380429641fa001623c80000ffe0700020112cbc0000beef2d400004227c400110004dec0400"
    "429641fa001623c80000ffe0700020112cbc0000beef2d400004227c07000ffe4dec0480429641fa001623c80000ffe0"
    "700020112cbc0000beef2d400004227c070010104dec0500429641fa001623c80000ffe070004ad12cbc0000beef2d40"
    "000472014e7b1000227c070010044dec0580429641fa001823c80000ffe070000e9100002cbc0000beef2d4000047205"
    "4e7b1000227c07000ffc4dec0600429641fa001623c80000ffe0700020112cbc0000beef2d400004227c07001010343c"
    "5a5a4dec0680429641fa001623c80000ffe0700032822cbc0000beef2d4000044ab90000ffec660001c841f900022000"
    "f0104c00f0002400f02840000008227c500010044dec0800429641fa001623c80000ffe0700020112cbc0000beef2d40"
    "00044dec0880227c50001004f0119e15f02e620000062cbc0000beef227c500020004dec0900429641fa001623c80000"
    "ffe0700020112cbc0000beef2d400004227c50001ffe343c12344dec0980429641fa001623c80000ffe0700032822cbc"
    "0000beef2d400004227cfffffffa4dec0a00429641fa001623c80000ffe0700030112cbc0000beef2d40000441f90001"
    "e0004e6041fa003223c80000ffe4227c500010044dec0a80429641fa001a23c80000ffe07000027cdfff20112cbc0000"
    "beef2d4000044e4f4ab90000ffdc670000b0227c0700300422bc7e7e7e7e23fc000000010000ffd00cb9000000020000"
    "ffd066f423fc000000010000ffd8227c500030044dec0c00429641fa001623c80000ffe0700020112cbc0000beef2d40"
    "000423fc000000030000ffd00cb9000000040000ffd066f4243c5a5a5a5a4dec0c80429641fa001623c80000ffe07000"
    "22822cbc0000beef2d40000442b90000ffd84dec0d00429641fa001623c80000ffe0700020112cbc0000beef2d400004"
    "41f900022000f0284000000cf000240023f90000ffe80000fff46000fba64ab90000ffd86622204f43ee0008721722d8"
    "51c9fffc2cbcb0e0000220790000ffe04ff90001f0004ed048e740c041ef000c43ee0008721722d851c9fffc23fc0000"
    "00010000ffd44ab90000ffd466f84cdf03024e7320790000ffe44ff90001f0004ed0302f0006028000000fff0080dead"
    "000023c00000fff060fe41f9000200007000323c00ff240000820000004120c206800100000051c9ffee23fc00021002"
    "0002014041f900021000323c01ff429851c9fffc23fc070000410002100041f90002200020bc7fff0002217c00020000"
    "0004217c80f08900000842a8000c4e75"
)

if __name__ == "__main__":
    main()
