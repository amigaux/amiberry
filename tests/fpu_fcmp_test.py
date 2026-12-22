#!/usr/bin/env python3
"""Behavioral test for the FCMP and FTST condition codes.

Boots headless A4000s on a small test Kickstart, tests/fpu_fcmp_rom.S, which
compares every pair of +inf, -inf, +0, -0, +1, -1, -pi and NaN with FCMP
(register to register, then with the double operand in memory), tests each
of them and -NaN with FTST, and stores the FPSR and the FBcc predicates that
branched. Each run is checked against the MC68881/MC68882 FCMP condition-code
table (dst - src: equal infinities and zeros set Z, two zeros take the
destination's sign, an infinite operand sets N or nothing and never I, NaN is
unordered) and against the predicates of an IEEE compare. Two equal negative
finite nonzero values set N with Z on the 68060, as a real 68060 does (-1.0
and -pi, measured on an A4000T); the 68881/68882 and 68040 runs keep Z alone
(not measured). Runs (RUNS):
68030 + 68882 with fpu_strict off and on and with fpu_core=exact, 68030 +
68881, 68040 and 68060, on the FPU core a config without fpu_core gets (the
exact core while the JIT FPU is off) and with fpu_core=exact.
With AMIBERRY_BASELINE_BIN set, the cases whose results differ from that
binary's are listed (informational).

Usage: fpu_fcmp_test.py <path-to-amiberry>
"""

import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "fpu_fcmp_rom.S")
ROM_SIZE = 512 * 1024

UNEXP, DONE, DONE_MAGIC = 0xfff0, 0xfff4, 0x600df00d
RESULTS = 0x40000

# operand order in the ROM's tables
NAMES = ["+inf", "-inf", "+0", "-0", "+1", "-1", "-pi", "NaN", "-NaN"]
VALUES = [float("inf"), float("-inf"), 0.0, -0.0, 1.0, -1.0, -math.pi, float("nan"), float("nan")]
NEG = [False, True, False, True, False, True, True, False, True]
NCMP, NTST = 8, 9

# FPSR condition code byte
CC_N, CC_Z, CC_I, CC_NAN = 0x08000000, 0x04000000, 0x02000000, 0x01000000
CC_MASK = 0x0f000000

# FBcc bit order of the ROM's STORE macro
PREDICATES = ["eq", "ogt", "oge", "olt", "ole", "ogl", "or", "un", "ueq", "ugt", "uge",
              "ult", "ule", "ne", "t", "f", "gt", "ge", "lt", "le", "gl", "gle"]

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
        check("embedded ROM bytes match tests/fpu_fcmp_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    path = os.path.join(work, "fpu_fcmp.rom")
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

    def wait_done(self):
        deadline = time.monotonic() + 60
        while self.read32(DONE) != DONE_MAGIC:
            unexp = self.read32(UNEXP)
            if unexp:
                raise RuntimeError(f"unexpected exception, UNEXP={unexp:#010x}")
            if time.monotonic() > deadline:
                raise RuntimeError("test ROM never finished")
            time.sleep(0.05)

    def results(self):
        """{(block, n): (fpsr, fbcc bits)}"""
        out = {}
        for block, base, count in (("fcmp.x", 0x000, NCMP * NCMP), ("fcmp.d", 0x200, NCMP * NCMP),
                                   ("ftst.x", 0x400, NTST), ("ftst.d", 0x500, NTST)):
            for n in range(count):
                addr = RESULTS + base + n * 8
                out[(block, n)] = (self.read32(addr), self.read32(addr + 4))
        return out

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


def relation(a, b):
    """The IEEE relation of a to b: 'un', 'eq', 'lt' or 'gt'."""
    if a != a or b != b:
        return "un"
    if a == b:
        return "eq"
    return "lt" if a < b else "gt"


def predicates(rel):
    holds = {
        "eq": rel == "eq", "ogt": rel == "gt", "oge": rel in ("gt", "eq"), "olt": rel == "lt",
        "ole": rel in ("lt", "eq"), "ogl": rel in ("lt", "gt"), "or": rel != "un", "un": rel == "un",
        "ueq": rel in ("un", "eq"), "ugt": rel in ("un", "gt"), "uge": rel != "lt",
        "ult": rel in ("un", "lt"), "ule": rel != "gt", "ne": rel != "eq", "t": True, "f": False,
        "gt": rel == "gt", "ge": rel in ("gt", "eq"), "lt": rel == "lt", "le": rel in ("lt", "eq"),
        "gl": rel in ("lt", "gt"), "gle": rel != "un",
    }
    return sum(1 << i for i, p in enumerate(PREDICATES) if holds[p])


def fcmp_cc(d, s, cpu):
    """FCMP condition codes for dst d, src s (operand indexes): the MC68881/MC68882
    table; on the 68060 equal negative values also set N."""
    a, b = VALUES[d], VALUES[s]
    if a != a or b != b:
        return CC_NAN
    if a == 0 and b == 0:
        return CC_Z | (CC_N if NEG[d] else 0)  # the result is a zero with dst's sign
    if a == b:
        neg = a == float("-inf") or (cpu == "68060" and a < 0)  # -inf - -inf: N Z
        return CC_Z | (CC_N if neg else 0)
    return CC_N if a < b else 0


def ftst_cc(k):
    a = VALUES[k]
    neg = CC_N if NEG[k] else 0
    if a != a:
        return CC_NAN | neg
    if a == 0:
        return CC_Z | neg
    if a in (float("inf"), float("-inf")):
        return CC_I | neg
    return neg


def bits_names(bits):
    return ",".join(p for i, p in enumerate(PREDICATES) if bits & (1 << i)) or "-"


def cc_names(fpsr):
    return "".join(n for bit, n in ((CC_N, "N"), (CC_Z, "Z"), (CC_I, "I"), (CC_NAN, "NAN")) if fpsr & bit) or "-"


def case_name(block, n):
    if block.startswith("fcmp"):
        return f"{block} dst {NAMES[n // NCMP]} src {NAMES[n % NCMP]}"
    return f"{block} {NAMES[n]}"


def expected(block, n, cpu):
    if block.startswith("fcmp"):
        d, s = divmod(n, NCMP)
        return fcmp_cc(d, s, cpu), predicates(relation(VALUES[d], VALUES[s]))
    return ftst_cc(n), predicates(relation(VALUES[n], 0.0))


def check_results(tag, cpu, res):
    bad = []
    for (block, n), (fpsr, bits) in sorted(res.items()):
        cc, pred = expected(block, n, cpu)
        if (fpsr & CC_MASK) != cc or bits != pred:
            bad.append(f"{case_name(block, n)}: cc {cc_names(fpsr)} want {cc_names(cc)}, "
                       f"FBcc {bits_names(bits)} want {bits_names(pred)}")
    for line in bad:
        print("     " + tag + ": " + line)
    check(f"{tag}: FCMP/FTST condition codes and FBcc on +-inf, +-0, +-1, -pi, NaN ({len(res)} cases)",
          not bad, f"{len(bad)} wrong")


def write_config(work, name, rom, cpu, fpu, extra=()):
    lines = [
        "config_description=FCMP/FTST test",
        f"kickstart_rom_file={rom}",
        "chipset_compatible=A4000", "chipset=aga",
        f"cpu_model={cpu}", f"fpu_model={fpu}",
        "cpu_24bit_addressing=false", "cycle_exact=false", "cpu_cycle_exact=false",
        "cpu_compatible=false", "cpu_speed=max", "cachesize=0", "compfpu=false",
        "fpu_no_unimplemented=true", "cpu_no_unimplemented=true",
        "chipmem_size=4", "nr_floppies=0", "floppy0type=-1", "sound_output=none",
    ]
    lines += list(extra)
    path = os.path.join(work, name + ".uae")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


RUNS = [
    # name, cpu, fpu, extra config lines. A config without fpu_core runs the
    # exact (80-bit softfloat) core unless the JIT compiles FPU code. The
    # host core (fpu_core=host, the JIT FPU's) is upstream's and is not
    # checked here; a run with "fpu_core=host" is checked as native code.
    ("68030/68882 default", "68030", "68882", ["fpu_strict=false"]),
    ("68030/68882 default strict", "68030", "68882", ["fpu_strict=true"]),
    ("68030/68882 exact", "68030", "68882", ["fpu_core=exact", "fpu_strict=false"]),
    ("68030/68881 default", "68030", "68881", ["fpu_strict=false"]),
    ("68040 default", "68040", "68040", ["fpu_strict=false"]),
    ("68040 exact", "68040", "68040", ["fpu_core=exact"]),
    ("68060 default", "68060", "68060", ["fpu_strict=false"]),
    ("68060 exact", "68060", "68060", ["fpu_core=exact"]),
]


def run_one(binary, env, work, rom, name, cpu, fpu, extra, label):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"{label}_{name}")
    cfg = write_config(work, tag, rom, cpu, fpu, extra)
    emu = Emulator(binary, env, cfg, work, tag)
    try:
        emu.wait_done()
        return emu.results()
    finally:
        emu.quit()


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    binary = sys.argv[1]
    work = tempfile.mkdtemp(prefix="amiberry-fcmp-")
    env = dict(os.environ)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    env.pop("AMIBERRY_CONFIG_DIR", None)
    keep = os.environ.get("FPU_FCMP_TEST_KEEP")
    baseline = os.environ.get("AMIBERRY_BASELINE_BIN")
    try:
        rom = rom_image(work)
        for name, cpu, fpu, extra in RUNS:
            res = run_one(binary, env, work, rom, name, cpu, fpu, extra, "test")
            check_results(name, cpu, res)
            if baseline:
                ref = run_one(baseline, env, work, rom, name, cpu, fpu, extra, "base")
                diff = [k for k in sorted(res) if res[k] != ref[k]]
                print(f"note {name}: {len(diff)} case(s) differ from AMIBERRY_BASELINE_BIN")
                for k in diff:
                    print(f"     {case_name(*k)}: cc {cc_names(ref[k][0])} -> {cc_names(res[k][0])}, "
                          f"FBcc {bits_names(ref[k][1])} -> {bits_names(res[k][1])}")
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} FCMP/FTST check(s) failed")
    print("FCMP/FTST behavioral test passed")


ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f8000043fa04a8323c00ff20c951c9fffc43fa049421c9001070004e7a080808800001"
    "4e7b080843fa048421c90010f23c90000000000049f9000400007400760041fa0484f23054002e00f23054803e00f23c"
    "880000000000f2000438f200a8007200f2810004600408c10000f2820004600408c10001f2830004600408c10002f284"
    "0004600408c10003f2850004600408c10004f2860004600408c10005f2870004600408c10006f2880004600408c10007"
    "f2890004600408c10008f28a0004600408c10009f28b0004600408c1000af28c0004600408c1000bf28d0004600408c1"
    "000cf28e0004600408c1000df28f0004600408c1000ef2800004600408c1000ff2920004600408c10010f29300046004"
    "08c10011f2940004600408c10012f2950004600408c10013f2960004600408c10014f2970004600408c1001528c028c1"
    "52830c83000000086600fef452820c82000000086600fee649f9000402007400760041fa0360f23054002e0043f03e00"
    "f23c880000000000f2115438f200a8007200f2810004600408c10000f2820004600408c10001f2830004600408c10002"
    "f2840004600408c10003f2850004600408c10004f2860004600408c10005f2870004600408c10006f2880004600408c1"
    "0007f2890004600408c10008f28a0004600408c10009f28b0004600408c1000af28c0004600408c1000bf28d00046004"
    "08c1000cf28e0004600408c1000df28f0004600408c1000ef2800004600408c1000ff2920004600408c10010f2930004"
    "600408c10011f2940004600408c10012f2950004600408c10013f2960004600408c10014f2970004600408c1001528c0"
    "28c152830c83000000086600fef652820c82000000086600fee849f900040400740041fa0240f23054002e00f23c8800"
    "00000000f200003af200a8007200f2810004600408c10000f2820004600408c10001f2830004600408c10002f2840004"
    "600408c10003f2850004600408c10004f2860004600408c10005f2870004600408c10006f2880004600408c10007f289"
    "0004600408c10008f28a0004600408c10009f28b0004600408c1000af28c0004600408c1000bf28d0004600408c1000c"
    "f28e0004600408c1000df28f0004600408c1000ef2800004600408c1000ff2920004600408c10010f2930004600408c1"
    "0011f2940004600408c10012f2950004600408c10013f2960004600408c10014f2970004600408c1001528c028c15282"
    "0c82000000096600fefa49f900040500740041fa013043f02e00f23c880000000000f211543af200a8007200f2810004"
    "600408c10000f2820004600408c10001f2830004600408c10002f2840004600408c10003f2850004600408c10004f286"
    "0004600408c10005f2870004600408c10006f2880004600408c10007f2890004600408c10008f28a0004600408c10009"
    "f28b0004600408c1000af28c0004600408c1000bf28d0004600408c1000cf28e0004600408c1000df28f0004600408c1"
    "000ef2800004600408c1000ff2920004600408c10010f2930004600408c10011f2940004600408c10012f29500046004"
    "08c10013f2960004600408c10014f2970004600408c1001528c028c152820c82000000096600fefc23fc600df00d0000"
    "fff460fe58af00024e73302f0006028000000fff0080dead000023c00000fff060fe00007ff0000000000000fff00000"
    "00000000000000000000000080000000000000003ff0000000000000bff0000000000000c00921fb54442d187fffffff"
    "ffffffffffffffffffffffff"
)

if __name__ == "__main__":
    main()
