# This fork: Amiberry as an Amiga Unix bench

Upstream Amiberry is a general-purpose Amiga emulator. This fork exists for one
narrow job on top of that: to be the machine that Amiga Unix (**Amix**, SVR4/68k)
work is developed and tested against — kernel drivers, install media, accelerator
firmware interop — where an emulated Amiga is faster to iterate on than the metal
and can be instrumented in ways the metal cannot.

Everything here is meant to stay a thin layer. Fork changes are either something
upstream has no reason to want (a board only this project cares about, diagnostic
instrumentation for one investigation) or something upstream should simply have,
in which case the right destination is upstream — see *Already upstream* below
for how much of that has already happened.

## Getting and building this branch

This fork lives at <https://github.com/amigaux/amiberry>. Its default branch,
`amix`, is the emulator the Amiga UNIX project develops and tests on; `master`
follows upstream. Build it as upstream documents in
[`README.md`](../README.md#building-from-source) (*Building from Source*):

```sh
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j$(nproc)
```

The Ninja build used for the bench is under *Building the bench binary* below.
Fixes found here are offered to upstream.

## Branch of record

**`amix`** on the published fork; in the working clone the same branch is named
`amix-v842`. It is `amix-v830` with upstream tag `v8.4.2` (`46ffefa`,
2026-10-19) merged in as `bbb676c`, the same merge-not-rebase practice as
before. `amix-v830` started as upstream `v8.3.0` (`110ab1b`, 2026-08-05) plus
the fork's own commits, rebased onto that tag on 2026-08-13, and took one
upstream merge (`1140aaa`, 2026-09-14, BlitterStudio `master` `808881e` =
v8.3.0 + 36); it stays as it was, as the previous base. All fork work lands on
`amix-v842`.

On 2026-12-14 upstream `master` `9a509cc` (v8.5.0 and 338 commits past
`v8.4.2`) was merged into `amix-v842`. Conflicts and how they were resolved:

* `src/slirp/*` — upstream's taken whole. Upstream `fad903a` (#2867) passes
  `MSG_NOSIGNAL` to every slirp `send()`, the fix this branch carried as
  `6c092ad` (without its macOS `SO_NOSIGPIPE` part), and `149dd7a` (#2811)
  is the `ip_reass` aliasing fix this branch carried as `5980de9`.
  `tests/test_slirp_host_send_sigpipe.sh` is dropped; upstream's
  `tests/test_slirp_ftp.sh` checks the same `EPIPE`-without-SIGPIPE case.
* `src/fpp_native.cpp` — upstream's taken whole. Upstream `0e94ef4` (#2643)
  adds an exact 80-bit FPU core (`fpu_core=exact`) and makes it the default
  (`fpu_core=auto` picks it unless the JIT FPU is on); the old double-based
  code is now `fpu_core=host`. The three native-FPU rows below were fixes to
  that code; with the exact core the default, they are not carried forward,
  and `tests/test_fpu_{fcmp,exten,nan}.sh` now check the default and exact
  cores.
* `src/cpummu30.cpp`, `src/include/cpummu.h` — upstream's accessors
  (physical address kept, `islrmw030` branches, `hardware_bus_error`); the
  bus-error-region checks are put back after each translation, and the D245
  fix-up hook and `6cb3876` stay.
* `src/include/rommgr.h` — upstream's new `ROMTYPE_A4092` took `0x00100099`;
  `ROMTYPE_Z3660` is now `0x0010009a`.
* `src/cfgfile.cpp`, `src/include/gfxboard.h`, `CMakeLists.txt`,
  `cmake/SourceFiles.cmake`, `tests/run_tests.sh`, `.gitignore` — both sides
  kept (`cmake/SourceFiles.cmake` takes upstream's wording for the slirp
  `-fno-strict-aliasing` it now has too).
* `src/zz9000.cpp` merged without a conflict but needed the new `masked`
  argument (`9adc26a`) in the Z3660 planar-to-chunky call.

Upstream changes in that merge that matter to the bench:

* The CPU now runs on its own thread by default (`3aba140`); `e7a2b00` keeps
  68030/68040 MMU guests running across thread hand-offs.
* The default FPU is the exact 80-bit core (above). A config wanting the old
  speed trade-off asks for `fpu_core=host`.
* `a2065.cpp` is now identical to upstream: `92e90ea` is this branch's
  transmit-log gating, and `2de3bf8` decodes chip addresses with A15 and
  honours CSR3 BSWP.
* MMU bus errors report the logical fault address (`c8eb0c3`), 68060
  hardware bus errors set RE/WE in the FSLW (`90ed922`).
* An A4092 board (`a4092`), and `a2091.cpp` keeps the 8727 direction bit out
  of the DMA address (`85c43b9`).

The v8.4.2 merge (169 upstream commits past `808881e`) conflicted in five files:

* `src/ide.cpp` — upstream `e4c4ab0` orders the IDE thread's interrupt handoff
  with release/acquire, the same fix the fork's ATAPI commit (`5da6def`) carried
  as fences. Upstream's version is taken; the fork's ATAPI BSY/IREASON changes
  stay on top of it.
* `src/newcpu.cpp` — upstream dropped the x86/ARM split around the flag copy in
  `m68k_run_mmu030()`; the D245 counter hooks sit above it unchanged.
* `src/zz9000.cpp` — upstream `d14abcc` maps ZZ9000 VRAM straight into natmem,
  so `data->memory` now points at the framebuffer (card offset `0x10000`), not
  at the card's start. The Z3660 RTG stand-in keeps its own 128 MB window
  allocation and its `ABFLAG_IO` bank; its `data->memory` points
  `Z3660_RTG_MEMORY_BASE` (`0x200000`) into that window, so the shared blitter
  and scanout code works on both boards unchanged. The board state is now
  allocated with `new`, as upstream's is.
* `src/include/gfxboard.h`, `src/osdep/amiberry_uaenet.cpp` — both sides kept.

Two upstream changes matter to the bench:

* **IPC connections persist** (upstream `2685d3e`). The socket no longer closes a
  connection 100 ms after its last request; it closes it when the client
  half-closes. `printf 'CMD\n' | nc -U amiberry.sock` (OpenBSD nc) now waits
  forever for the close. Use `nc -N -U`, or a client that reads its reply and
  closes the socket.
* **The Z3660 RTG bank still forces `jit_n_addr_unsafe`** (its `S_N_ADDR` JIT
  flags), as the ZZ9000 bank did before `d14abcc`. A JIT config that maps the
  Z3660 RTG board runs the JIT's slower indirect addressing; MMU configs, which
  run the interpreter, are not affected.

`master` on the published fork follows upstream and carries none of the fork's
work.

## What it carries over upstream

| addition | what it is | where |
|---|---|---|
| **Z3660 native SCSI** | The Z3660 accelerator's onboard SCSI — the PiStorm `piscsi` mailbox — as a Zorro III AutoConfig board. No SCSI chip, no CDB parsing: a register file plus a block engine over hardfile/ISO backing. Exists nowhere upstream. | `src/z3660_scsi.cpp`, [`z3660-scsi.md`](z3660-scsi.md) |
| **Z3660 RTG stand-in** | The Z3660 accelerator's onboard RTG as its firmware presents it: a 128 MB window, hard-mapped at `0x10000000` with no AutoConfig entry (`autoconfig_rtg NO`, `Z3660_RTG`) or as the 5195/1 AutoConfig board (`autoconfig_rtg YES`, `Z3660_RTG_AC`), a 32-bit register file that is a re-spin of the ZZ9000's, the framebuffer at `+0x200000`, and the GFXData mailbox the AmigaOS `Z3660.card` draws through. Modelled on the ZZ9000 board's state, blitter and scanout rather than on a copy of them. Exists nowhere upstream. | `src/zz9000.cpp`, [`z3660-rtg.md`](z3660-rtg.md) |
| **D245 disk-I/O capture** | Opt-in host-side capture of every block transfer at `hdf_write()`/`hdf_read()`, with enough fidelity to replay a run and check the backing store byte for byte, plus three Python analysers. | `src/d245_writelog.cpp`, `tools/d245-*.py`, [`d245-writelog.md`](d245-writelog.md) |
| **68030 MMU fault counters** | Opt-in counters and an event log for the 68030 demand-paging fault/resume paths — built to answer "did this suspect path run at all while the corruption happened". | `src/d245_mmustats.cpp` |
| **Standalone emulator fixes** | `a2091` stops the WD33C93 worker thread before freeing its state; `fpp` makes a 68060 without an FPU still take the unimplemented-EA exception; `uaenet` reports frames the backend fails to put on the wire. Each is upstreamable on its own merits. (The fourth, `a2065` hex-dumping every transmitted frame, is upstream `92e90ea`.) | `src/a2091.cpp`, `src/fpp.cpp`, `src/osdep/amiberry_uaenet.cpp` |
| **A2065 beside an NE2000-family board** | Upstream allows one network board per machine and drops the rest, A2065 first. Here the A2065 may sit beside one NE2000-family board (X-Surf, X-Surf-100 Z2/Z3, Ariadne II, AmigaNet, LAN Rover, the NE2000 PCI/PCMCIA/ISA cards), each on its own back end: `a2065=tap-a` plus `xsurf100z2_rom_file=:ENABLED` and `xsurf100z2_rom_options=tap-b` (optionally `mac=xx:xx:xx:xx:xx:xx,tap-b`). Two NE2000-family boards stay exclusive: they share one global core. Give each board its own tap — only one board can use SLIRP. The NE2000 boards also now poll their host receive queue, without which they received nothing on a tap or pcap back end. | `src/cfgfile.cpp`, `src/qemuvga/ne2000.cpp` |
| **Named network device beyond the device list** | The host device list keeps the first 30 bridges and TAP devices in `/sys/class/net` order, and a board's configured device was looked up only in that list, so on a host with more network devices a named tap could be missed and the board fell back to SLIRP. A device named in the configuration is now looked up by name and added to the list (up to 8 such devices); the GUI lists stay as they were. A named device that does not exist is logged for every network board, `<board>: network device '<name>' not found; falling back to slirp`, as the A2065 already did. | `src/osdep/amiberry_uaenet.cpp`, `src/osdep/uaenet_sysfs.h`, `src/expansion.cpp`, `src/cfgfile.cpp` |
| **NE2000-family link status** | The X-Surf-100's AX88796B answers a read of register `0x17` with its Device Status Register (`0x17`: device ready, link up, 100 Mb/s, full duplex) instead of decoding it as the data port, so a driver can read the link without moving the remote DMA; a write there (the chip's back-pressure jam limit) is ignored. Every other offset, and every other NE2000-family board, decodes as before. A cable switch, `ne2000_link_down=true` in the `.uae` config or `SET_CONFIG<TAB>ne2000_link_down<TAB>true|false` over the IPC socket at run time (`GET_CONFIG<TAB>ne2000_link_down` reads it), unplugs the board's cable: nothing is received (queued frames are dropped), nothing transmitted reaches the host, and the DSR reads `0x10`. A transmit still completes (TSR `PTX`): the AX88796B's TSR has no carrier bit and its MAC does not gate on the PHY's link. On the X-Surf's RTL8019AS with CONFIG2 set to auto-detect (PL=00) or 10Base2 (PL=11), the chip reports the coax fallback its datasheet describes: CONFIG0 BNC (bit 2) is set and a transmit aborts with TSR `0Eh` (collisions, aborted) and ISR `TXE`; with the link test disabled (PL=01, the model's reset value) neither changes. Off by default. | `src/qemuvga/ne2000.cpp`, `src/cfgfile.cpp`, `src/osdep/amiberry_ipc_socket.cpp`, `tests/test_ne2000_link.sh` |
| **X-Surf-100 strict-board options** | Switches that make the X-Surf-100 model refuse what a real board may refuse, so a driver's fallbacks can be tried in emulation. Each is a `.uae` key and, at run time, `SET_CONFIG<TAB><key><TAB><value>` / `GET_CONFIG<TAB><key>` over the IPC socket; all off by default, and then the board behaves exactly as before. `xsurf100_strict_words=true`: a word access to a control register at board+`0x800`+4r (or the `0x1800` mirror) reaches register r only, on one byte lane (AX88796B datasheet 5.1, 6.1: control registers are 8 bits wide, only the data port takes 16-bit access); a word read gives the register in that half and `0xFF` in the other, and is one register read. Offsets `0x12`-`0x16` then decode as IFGS1, IFGS2, MEMR, BTCR and IFG (reset values `0Ch 12h 00h 00h 15h`, stored, no effect) instead of the data port. `xsurf100_word_lane=hi|lo` picks the lane at `0x800`: `hi` (default) is the maker's byte-swapped wiring, the chip's SD[7:0] on the high half of the 68k word; the unswapped `0x1800` area has the other half. `xsurf100_z3_byte_writes=accept|ignore`: in Zorro III mode a byte write to board+`0x800`-`0xFFF` is dropped; byte reads work. `xsurf100_reset_busy_us=N` (0-1000000): for N microseconds of emulated time after a software reset (a read of register `0x1F`), DSR D_RDY reads clear, writes to the chip are dropped and ISR RST stays set. `xsurf100_windows=ok|drop|corrupt`: the long-word windows at board+`0x8800`-`0x8FFF`; `drop` ignores writes there and reads all ones without moving the remote DMA, `corrupt` returns long reads with the two 16-bit halves swapped. `xsurf100_log=true` logs every chip access the board passes (size, offset, value, register, and whether it was accepted, narrowed to one lane or dropped and why), at most 256 lines in a burst refilled at one per 100 µs of emulated time (skipped lines are counted) and 100000 in all. The original X-Surf and the other NE2000-family boards ignore all of them. | `src/qemuvga/ne2000.cpp`, `src/cfgfile.cpp`, `src/osdep/amiberry_ipc_socket.cpp`, `tests/test_xsurf100_strict.sh` |
| **Bus error regions** | A test option: CPU data accesses whose physical address falls in a chosen range end in a bus error, so a guest's bus-fault paths can be exercised in emulation (a dead device page inside a board's decode, a read of unassigned space such as `0xfffffffa` that a real A4000/030 bus-errors but the emulator would complete). `buserror_region=<start>,<len>` in the `.uae` config, repeatable up to 8 regions; at run time `SET_CONFIG` `buserror_region` / `_add` / `_remove` / `_clear` / `_hits` and `GET_CONFIG` `buserror_region` / `buserror_region_hits` (per-region counts) over the IPC socket. Checked in the MMU cores (`mmu_model` 68030, 68040, 68060) after translation; the guest gets the CPU's own bus-error frame with the logical address (68030 format $A/$B, 68040 format 7, 68060 format 4) while its mapping stays valid. Instruction fetches are not faulted. Off by default; then one load and a not-taken branch per data access. | `src/buserror_region.cpp`, `src/cpummu30.cpp`, `src/include/cpummu.h`, `src/cfgfile.cpp`, `src/osdep/amiberry_ipc_socket.cpp`, [`buserror-region.md`](buserror-region.md), `tests/test_buserror_region.sh` |
| **WD33C93 count overrun, injected bus free, DMA stall** | The A2091/A3000 WD33C93 model reports a count overrun in DATA IN as a WD33C93A on an A3000 does: status `0x49` with CP `0x46` (was `0x45`), the target keeping the bus with the rest of its data, and the release an A3000 driver uses (Assert ATN, Negate ACK, PIO drain to the block boundary, ABORT, bus free `0x41`) answered as measured. Two fault options, off by default, config and IPC: `wd33c93_busfree=<id>[,<n>[,cdb\|select]]` ends the n-th Select-and-Transfer to a target in unexpected bus free (`0x41`, CP `0x3A` after the CDB or `0x10` after selection); `dmac_nodma=stall` stops the DMAC at memory flagged `nodma` with its address unmoved and bytes held in its FIFO (ISTR FE_FLG clear) instead of dropping the data and moving on. | `src/a2091.cpp`, `src/cfgfile.cpp`, `src/osdep/amiberry_ipc_socket.cpp`, [`wd33c93-a3000.md`](wd33c93-a3000.md), `tests/test_wd33c93.sh` |
| **Native FPU fixes (not carried past the 2026-12-14 merge)** | The next three rows fixed the double-based FPU code that was the default before upstream's exact core; that code is now upstream's `fpu_core=host`, without them. The default (exact) core gives the behaviour they describe. | — |
| **FCMP on infinities and zeros** | The native FPU code (the default, `fpu_softfloat` off) computed FCMP as a subtraction, so two equal infinities compared unordered (`inf - inf` is NaN): `inf == inf` was false and `isnan(inf)` true for code compiled for a 68881/68882, 68040 or 68060. Equal infinities now set Z (and N for -inf), -0 compared with a zero sets N and Z, and an infinite operand sets N or nothing, never I, as the softfloat code does. With `fpu_strict`, +inf compared with a zero set N and -inf did not; both are the other way round now. The equal-infinity case is also WinUAE `b2e6784`. | `src/fpp_native.cpp`, `tests/test_fpu_fcmp.sh` |
| **Extended infinities and NaNs (native FPU)** | The native FPU code converts the 96-bit extended format to and from a host double with `ldexp`/`frexp`, for FMOVE.X and FMOVEM.X both (so also an FSAVE/FMOVEM register save and restore). An extended infinity loaded from memory (`7fff 00000000 00000000`) became 0 and a NaN became an infinity; an infinity stored back came out as `3fff 00000000 00000000` (1.0 with no integer bit) and a NaN lost its sign. An exponent of `7fff` now loads as an infinity (fraction zero, the integer bit ignored) or a NaN, with its sign; an infinity is stored as `7fff 00000000 00000000` and a NaN as `7fff ffffffff ffffffff`, both with their sign. A double holds no extended denormal; that stays as it was (the softfloat code keeps it). NaN payloads and signalling NaNs: next row. The change is upstream Amiberry `0e94ef4` for these functions. | `src/fpp_native.cpp`, `tests/test_fpu_exten.sh` |
| **NaN results and SNAN/OPERR (native FPU)** | The native FPU code took NaNs from the host FPU: an invalid operation (`inf - inf`, `0 / 0`, `inf * 0`, `sqrt(-1)`) gave the x86 default NaN, negative with only the quiet bit (`ffff ffffffff ffffffff` as extended, `fff8000000000000` as a double), and set no status; a quiet NaN lost its payload in FMOVE.X and a signalling NaN was neither quieted nor flagged. NaN results are now made by the 68881/68882/68040/68060 rules, checked against a real 68060: an invalid operation sets OPERR and gives the default NaN, positive with all fraction bits set (`7fff ffffffff ffffffff`, `7fffffffffffffff`); a NaN operand is the result, the destination's before the source's, quieted by setting fraction bit 62, its payload and sign kept; a signalling operand (also of FTST and FCMP) sets SNAN; SNAN and OPERR set the accrued IOP. The whole extended NaN is kept beside the double, so payloads survive FMOVE.X and FMOVEM.X moves the 96 bits untouched. Only NaN operands and results take the new path: an ordinary value costs one compare per operation. The JIT FPU (`compfpu`) is not changed, and enabled SNAN/OPERR traps are still not taken in the native code. | `src/fpp_native.cpp`, `tests/test_fpu_nan.sh` |
| **CPU-tester build wiring** | The 680x0 CPU tester corpus generator built as an optional host tool, `BUILD_CPUTEST_GEN=OFF` by default, with 68030/68040 generator configs. Nothing in the emulator changes. | `cmake/CpuTestGen.cmake`, [`cputest-generator.md`](cputest-generator.md) |

Both D245 instruments are **off by default and free when off**: with their environment
variables unset every call site is a load and a not-taken branch, and no emulator
behaviour, output or timing changes. Nothing in the list above is enabled by a
default build except the Z3660 board, which is compiled in (`WITH_Z3660`) but
inert until a config asks for it.

## slirp and upstream's CPU thread

**slirp survives a host client that hangs up.** With the built-in slirp
network (`a2065=slirp` with port redirects), a host client that closed its
connection while the guest was still sending made slirp's next `send()` raise
SIGPIPE, and the emulator ended with exit status 141 and no log line. This
branch fixed it as `6c092ad`; upstream fixed it the same way in `fad903a`
(#2867), and since the 2026-12-14 merge this branch runs upstream's code. On
macOS upstream does not set `SO_NOSIGPIPE`, which `6c092ad` did.

**Upstream's automatic CPU thread is in this branch since the 2026-12-14
merge.** Upstream `3aba140` (#2641) runs the CPU on its own thread by default.
Upstream source from that commit until `e7a2b00` (#2816, "preserve translated
MMU PC across thread handoffs") halted Amix guests on 68030 and 68040 MMU
configurations with `CPU halted: reason = 11`; this branch has both. A build of
upstream from between the two needs `cpu_threaded=false` in the config.

## FPU state a guest kernel saves

`tests/test_fpu_state.sh` boots a small test Kickstart on a 68030 with a
68881 or 68882, a 68040 and a 68060 and checks what a kernel's FPU context
switch depends on. Before the 2026-12-14 merge the default FPU code held a
host double: an FMOVEM.X load and store with the FPCR rounding toward plus
infinity moved the low mantissa bits (`3fff0000 80000000 12300000` came back
as `...12300800`, and `...12320000` after 64 cycles), values needing more
than 53 mantissa bits or the extended exponent range were lost, and no
enabled arithmetic exception (DZ, OPERR, OVFL, ...) was ever taken.
`fpu_softfloat=true` avoided all of it. The default is now the exact core,
which passes; `fpu_core=host` still holds a double and still takes no enabled
exception (its conversions are exact on x86-64 since upstream `cdf202e`).

Two behaviours a guest may find surprising are the real chips', and the
emulation is left as it is:

* **FPIAR.** The 68881/68882 loads FPIAR for an arithmetic instruction only
  when an arithmetic exception is enabled in the FPCR (MC68881/MC68882 User's
  Manual, 2.4: "before the instruction is executed (unless all arithmetic
  exceptions are disabled)"); the 68040 and 68060 load it for every
  instruction that can raise one (MC68040UM 9.2.4, MC68060UM 6.1.4). FMOVEM
  and control register moves never load it.
* **The null FSAVE frame of a 68881/68882** is `00180000` / `00380000`: the
  version byte 0 makes it null, and the size byte of a null frame is
  undefined and ignored by FRESTORE (MC68881UM 6.4.2, 6.4.2.1). A guest must
  test the version byte only.

## Building the bench binary

Out-of-tree, Ninja:

```sh
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
ninja -C build amiberry
```

The binary is `build/amiberry`. Reconfiguring is only needed after a CMake
change; day to day, `ninja -C build amiberry` is the whole loop.

The build date in the binary (`$VER`, the About text) is taken when CMake
configures. For a reproducible binary, configure with `SOURCE_DATE_EPOCH` set
to the commit time and reconfigure for every commit built; the date is then
the commit's (UTC) and two builds of one commit in the same build directory
are byte-identical:

```sh
export SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
ninja -C build amiberry
```

The date is a compile definition of every source file, so a commit with a
new date rebuilds everything.

On Linux and FreeBSD the build now also defines `AMIBERRY_GLES_FALLBACK`
(`cmake/Dependencies.cmake`), which adds GL context modes 4 and 5 — a GLES 3.0
context — to the end of the ladder tried in `src/osdep/gfx_window.cpp`. A bench
log line `Requesting OpenGL ES 3.0 context (mode=4, ...)` after modes 0-3 have
been tried is that new last-resort tier doing its job, not a regression.

Two switches this fork adds, both off unless asked for:

* `-DBUILD_CPUTEST_GEN=ON` — also build the `cputest_gen` host tool
  ([`cputest-generator.md`](cputest-generator.md)).
* `-DCMAKE_CXX_FLAGS=-DZ3660_DEBUG` — trace the Z3660 mailbox
  ([`z3660-scsi.md`](z3660-scsi.md)). Use a separate build directory for it.

## The fork's documentation

| doc | what it is |
|---|---|
| [`z3660-scsi.md`](z3660-scsi.md) | The Z3660 native SCSI board: enabling it, the register map, transfer and bounce semantics, what is not modelled |
| [`z3660-rtg.md`](z3660-rtg.md) | The Z3660 RTG stand-in: enabling it, its two placements, the register file, the GFXData mailbox, Picasso96 with `Z3660.card`, the mode ids, and the panning-width rule the bench depends on |
| [`z3660-amix-guest-ram.md`](z3660-amix-guest-ram.md) | Sizing the RAM window on the Z3660 rig — why it must exist at `0x08000000`, and the ~128 MB guest ceiling past which an Amix guest dies silently |
| [`amix-guest-cycle-exact.md`](amix-guest-cycle-exact.md) | A hand-written `.uae` that omits `cycle_exact` *selects* the cycle-exact core, which an Amix guest does not survive. Read before writing a config |
| [`d245-writelog.md`](d245-writelog.md) | The emulated-disk I/O capture: what it records, how to enable it, the record format, and how to analyse a capture |
| [`d245-damage-shape.md`](d245-damage-shape.md) | What shape the D245 damage is — displaced byte-exact copies, not wrong values, which excluded every page-granular mechanism |
| [`d245-mmu030-comparison.md`](d245-mmu030-comparison.md) | Which 68030 MMU path the bench runs, and an audit of its fault-resume code against a sibling PMMU port |
| [`d245-fixup-defect.md`](d245-fixup-defect.md) | The defect that turned out to be D245: a frame word packing two fields, one of which outlived its frame |
| [`d245-install-parity.md`](d245-install-parity.md) | Evidence that the fix leaves undamaged guest output bit-identical |
| [`upstream-patchset-mmu030.md`](upstream-patchset-mmu030.md) | The three further MMU patches sent upstream, their measured blast radius, and the fourth candidate withdrawn |
| [`buserror-region.md`](buserror-region.md) | Bus error regions: the config and IPC syntax, what faults, the frames the guest gets on the 68030, 68040 and 68060, the cost when off |
| [`wd33c93-a3000.md`](wd33c93-a3000.md) | The WD33C93 + SDMAC model: the count overrun and its release, the `wd33c93_busfree` and `dmac_nodma` fault options, their IPC keys and the test |
| [`cputest-generator.md`](cputest-generator.md) | The 680x0 CPU tester corpus generator: what is built, what is not, and the licence position |

Everything else in `docs/` is upstream's — including the Jekyll site that builds
`amiberry.com`.

> **Keep GitHub Pages disabled on this fork.** `docs/CNAME` contains
> `amiberry.com`. It is upstream's file and should stay as it is, but a fork that
> turned Pages on would publish a site claiming upstream's domain. The fork docs
> above are deliberately indexed from here rather than added to upstream's card
> grid in `docs/index.md`, for the same reason: that page is upstream's.

## Already upstream — do not re-patch

Three things this project depends on look like fork features and are not. They
are upstream code, reached by staying current with upstream rather than by
carrying a patch:

* **A4091 / 53C710 SCSI, tape and CD.** Upstream work in `src/ncr_scsi.cpp` and
  `src/qemuvga/lsi53c710.cpp` — Bernie Innocenti's PRs #2156, #2157 and #2158,
  plus upstream maintenance since (#2174). This fork has never patched either
  file.
* **The a2065 hsync receive poll.** Merged upstream on 2026-07-08 as `9890eec`
  (PR #2153). The TX log gating this branch carried is upstream `92e90ea`;
  `src/a2065.cpp` is upstream's.
* **The 68030 MMU fault-resume fixes.** Found here, fixed upstream on 2026-07-26
  as `e1fc1c7` and `135c94d`, both in `v8.3.0`; the D245 notes above are the
  investigation, not a patch set. Since then this tree carries two later MMU
  patches of its own: `1621e26` (undo the RTE fixup on the A7 the resumed
  instruction used), merged upstream as #2622 (`94ec8e8`), and `6cb3876` (undo
  the register fixups of a held back prefetch fault), open upstream as #2823.

## History

* **2026-07-11** — Z3660 native SCSI emulation lands, with optional mailbox
  tracing.
* **2026-07-25 – 07-26** — the D245 campaign: an emulation-only corruption of a
  guest linker's output under demand paging. Disk capture and MMU counters
  built, the damage characterised, the mechanism found in the 68030 fault-resume
  path, and the fix measured at 0 corrupt links in 39 against 55 % and 59 % on
  matched controls.
* **2026-07-26** — the resulting patches go upstream and are accepted the same
  day (`e1fc1c7`, `135c94d`), covering both RTE variants. The fork's own MMU
  patches stay on the investigation branch and never reach the branch of record;
  what this tree runs is upstream's code.
* **2026-08-13** — the fork is rebased onto upstream `v8.3.0`; `amix-v830`
  becomes the branch of record.
* **2026-08-16 – 08-27** — four small standalone emulator fixes (a2065, uaenet,
  a2091, fpp).
* **2026-08-28** — the 680x0 CPU tester generator is wired into the build as an
  optional host tool.
* **2026-09-01** — this page, `z3660-scsi.md`, and a pass correcting the MMU
  notes to record that their defects were fixed upstream.
* **2026-09-14** — upstream `master` `808881e` (v8.3.0 + 36 commits) is merged
  into `amix-v830` as `1140aaa`, the first upstream merge since the 08-13 rebase.
  One textual conflict, in `.gitignore`. The change that matters to this bench is
  upstream `06ff250`, *fix(rtg): preserve early startup choices on warm reset*:
  `allocate_expamem()` now calls `memory_hardreset()` only when the RTG board is a
  UAE graphics allocation, so a `GFXBOARD_HARDWARE` board (ZZ9000, A2410 — and
  any other board that owns its VRAM outside `gfxmem_banks[0]`) no longer throws
  away guest boot state when its VRAM size is seen to differ. It lands two lines
  above this fork's Z3660 board entry in `src/expansion.cpp`.
* **2026-09-15** — `zz_set_pan` stops reading a zero panning width as a literal
  pitch of 0, and the Z3660 RTG stand-in lands beside the ZZ9000 model
  ([`z3660-rtg.md`](z3660-rtg.md)) for the `amix-z3660rtg` driver's bench step 2.
* **2026-10-19** — upstream `v8.4.2` is merged into the new branch `amix-v842` as
  `bbb676c`. Five files conflicted (see *Branch of record*); the Z3660 RTG
  stand-in is adapted to upstream's natmem VRAM model.
* **2026-11-14** — an A2065 may be configured beside one NE2000-family board,
  each on its own tap, and the NE2000 boards poll their host receive queue.
* **2026-11-14** — a network device named in the configuration is found even
  when the host has more network devices than the device list keeps.
* **2026-11-15** — the X-Surf-100 reports its link in the AX88796B Device
  Status Register, and a cable switch (`ne2000_link_down`, config and IPC)
  takes an NE2000-family board's link down.
* **2026-11-15** — X-Surf-100 strict-board options (`xsurf100_*`, config and
  IPC): one-lane register words, Zorro III byte writes dropped, a busy reset,
  broken long-word windows, and an access log. Off by default.
* **2026-11-24** — FCMP in the native FPU code compares infinities and zeros as
  the 68881/68882 does: equal infinities are equal, not unordered.
* **2026-11-24** — The native FPU code loads and stores extended infinities and
  NaNs (FMOVE.X, FMOVEM.X) as infinities and NaNs, with their sign.
* **2026-11-27** — The native FPU code makes NaN results as a real 68060 does:
  the positive default NaN and OPERR for an invalid operation, NaN operands
  passed on quiet with their payload, SNAN for a signalling NaN.
* **2026-11-27** — The build date honours `SOURCE_DATE_EPOCH`, so the bench
  binary can be rebuilt byte for byte.
* **2026-12-14** — upstream `master` `9a509cc` (v8.5.0 + upstream work since)
  is merged into `amix-v842`. Upstream's slirp SIGPIPE fix replaces this
  branch's, the exact 80-bit FPU core becomes the default, and the CPU runs on
  its own thread (see *Branch of record*).
* **2026-12-14** — the WD33C93 model reports a DATA IN count overrun with CP
  `0x46` and lets a driver release the target as on a real A3000; two fault
  options, `wd33c93_busfree` and `dmac_nodma=stall`, reproduce an unexpected
  bus free and DMA to memory the DMAC cannot reach. Off by default.
