# Changelog

This file lists this fork's own changes against upstream Amiberry (BlitterStudio/amiberry); the upstream commit last merged is `9a509cc`. More detail is in [docs/amix-fork.md](docs/amix-fork.md).

## 2026-12-23 — A4091 board: ROM reads stay inside the ROM buffer (30d1669)

ncr_scsi: reads from the A4091 board's ROM window now repeat the ROM instead of reading past its buffer. Before this, a read above board offset 0x40000 went past the 256 KiB buffer, and the A4092 42.39 ROM in the A4091 slot crashed the emulator with SIGSEGV when it probed its SPI flash port at 0x7fffe0. With the fix both A4092 42.39 ROMs boot Amix's loader from a4092.device (debug build); the Commodore A4091 40.13 ROM boots as before.

## 2026-12-22 — 68060 FPSR: integer FMOVE overflow INEX2, FCMP of equal negative values (6a9e22e, 115402a)

- On a 68060, FMOVE.{B,W,L} FPn,<ea> of a value out of the destination's range now sets INEX2 and AINEX together with OPERR and IOP when the value is not an integer (FPSR 00002288), as a real 68060 does: 70000.7 to a byte or word and -129.5 to a byte, in every rounding mode, measured on an A4000T. An integer, infinity or NaN out of range still sets OPERR alone. The stored integer is unchanged. The 68040 (whose FPSP sets OPERR alone) and the 68881/68882 are not changed. Test: `tests/test_fpu_intout060.sh`. The .l case and a value that overflows only after rounding follow the rule but are not measured on hardware.
- On a 68060, FCMP of two equal negative finite nonzero values (-1.0, -pi, a negative denormal through the FPSP) now sets N together with Z, as a real 68060 does (49 of 9216 measured compares). The FBcc predicates are unchanged. The 68040, 68881/68882 and the host core are not changed. Test: `tests/test_fpu_fcmp.sh`. Exact and softfloat cores. Not in upstream.

## 2026-12-22 — Z3660 ethernet raises INT6 (df6ecb3, f3b23d6)

- With `eth_tap=`, the ETH interrupt now raises INT6 while CONFIG bit 0 enables it. It goes up when a frame lands in an empty backlog, when an ETH_RX leaves frames behind, and every 16 lines (about 1 ms, the firmware's nag) while frames wait. CONFIG 0 or 8|16 drops it. With the interrupt off, polled drivers see no change.
- A frame takes its serial before the 32-slot free-slot check, so a frame dropped on a full backlog leaves a gap in the serials, as in firmware ethernet.c. Filtered and oversized frames take no serial.
- The backlog and interrupt logic is in `src/include/z3660_eth_model.h`, with the host test `tests/test_z3660_eth_model.sh`. The exit log adds `backlog full` and `int6` counters.
- Not modelled (docs/z3660-scsi.md): the nag's load-dependent period and its debug-console setting; a lost eth_rxkick; the z3660cfg.txt ethernet keys, which are fixed at their defaults; firmware without ETH_RXRING; the AUDIO and USB bits that share INT6. Not in upstream.

## 2026-12-18 — 68040 FRESTORE of a frame holding an exception (94b8074, a5f9f1c)

- The M68040 FPSP reports an enabled exception of an instruction it emulates (FMOD, FREM, FSCALE and the other unimplemented ones) by setting E3 or E1 in the 68040 busy frame and restoring it with FRESTORE; the FPU then takes the exception at the next floating-point instruction, and that handler writes the destination from the frame. The emulated 68040 dropped such a frame: with UNFL or OVFL enabled, FMOD/FREM/FSCALE raised no exception, and FSCALE left its own source operand in FP0.
- A busy or unimplemented-instruction frame with E1 or E3 set now leaves its exception pending as a pre-instruction exception (format $0) at the next FP instruction. The vector is a nonmaskable one held in NMCEXC, else the highest exception enabled by FPCR in FPSR or in the frame's FPSR copy. A later FSAVE gives the frame back, including the FPSR copy, NMNEXC/NMCEXC and the S/X bits. Sources: MC68040UM 9.7 and the FPSP's gen_except.sa; no 68040 hardware was at hand. 68060 and 6888x are unchanged.
- Test: `tests/test_fpu_frestore040.sh` (30 checks on a 68040; 27 fail without the change). Not in upstream.
- Limit: a savestate taken between such an FRESTORE and the handler's FSAVE keeps the pending vector, the E bits and WBTEMP/FPTEMP, but not the FPSR copy, NMNEXC/NMCEXC and S/X.

## 2026-12-18 — 68060 deferred OVFL/UNFL: FMOVE.X cases, FSAVE and FMOVEM (8cc694e)

- `tests/test_fpu_unfl060.sh` also covers rounding to single or double: FMOVE.X FP0,FP0 and FMOVE.X <mem>,FP0 producing a disabled UNFL or OVFL, followed by FSAVE (EXCP frame with the exception; nothing is taken afterwards) or FMOVEM (format $0 pre-instruction exception at the FMOVEM, register unchanged), after MC68060UM 6.6.4, 6.6.5 and 6.7. One case is the M68060SP's FMOD/FREM sequence for an infinite divisor. 93 checks; 39 fail on the build before 48c6fd4. No emulator change. Not in upstream.

## 2026-12-18 — 68060: a disabled OVFL/UNFL waits for the next FP instruction (48c6fd4)

- A 68060 still takes an OVFL or UNFL exception when the FPCR does not enable it, so that the M68060 FPSP can supply the result. When the destination is an FP data register, that exception is now held until the next floating-point instruction and taken there as a pre-instruction exception (format $0, with that instruction's PC), the same way an enabled one already was; an FSAVE before then saves it in an EXCP frame instead. Before this change the emulator took it at once as a post-instruction exception (format $3), which inside the FPSP's own supervisor code (for example its FSCALE emulation) became a kernel fault that a real 68060 never shows. FMOVE out (opclass 3) still takes it at once. Sources: MC68060UM 6.6.4 and 6.6.5, fpsp.s `_fpsp_unfl`, and a real 68060. The 68040 and 68881/68882 are not changed. Exact and softfloat cores; the host core takes no FP exceptions.
- Test: `tests/test_fpu_unfl060.sh` (58 checks on a 68060 and a 68040; 18 fail without this change). Not in upstream.
- Open: an opclass 0/2 unsupported-data-type exception on a 68060 stacks format $3 where the manual gives $0; with INEX2 enabled a dyadic instruction writes its destination before the trap.

## 2026-12-16 — 68030 MMU: fixup step without a negative shift (e9477d9)

The register fixup step, used when framing and when undoing a held prefetch fault, is computed by shifting the positive operand size and then applying the sign; shifting a negative value is undefined in C++17. Upstream follow-up by Dimitris Panokostas (6ad0ebb) to the merged pull request; behaviour unchanged, and the 68030 rig rows are identical.

## 2026-12-15 — 68040 underflow frames: FMOVE.S/D FPTEMP, E1/E3 for FDMOVE and FSSQRT/FDSQRT (da327e1, b484d21)
- On a 68040, FMOVE.{S,D} FPn,<ea> of a value too small for the format takes the UNFL exception even with it disabled, and the M68040 FPSP denormalizes, rounds and stores FPTEMP from the FSAVE frame. FPTEMP was left zero, so with the FPSP every single or double underflow stored +0, whatever the value, sign or rounding mode. FPTEMP now holds the source before rounding, as MC68040UM table 9-16 gives it, and the FPSP stores the correctly rounded denormal.
- An UNFL, OVFL or INEX exception of FDMOVE now gives the E1 unimplemented frame of FMOVE to a register, and one of FSSQRT and FDSQRT the E3 busy frame (WBTEMP, CMDREG3B) of FSQRT; the two were swapped. The FPSP's stored result was the same either way here.
- FMOVE out of an extended denormal or unnormal (unsupported data type) and FMOVE.S/D overflow already gave the frames the FPSP needs; the test checks them too. Exact and softfloat FPU cores; the host core takes no such exceptions.
- Test: `tests/test_fpu_unfl040.sh` (360 checks on a 68040; 164 fail without these changes). Not in upstream.

## 2026-12-15 — 68040 integer FMOVE OPERR frame (5c66f69)
- On a 68040, FMOVE.{B,W,L} FPn,<ea> of a value that does not fit takes the OPERR exception even with it disabled, and the M68040 FPSP stores the result from FPTEMP in the FSAVE frame. FPTEMP was left zero, so with the FPSP an overflowing FMOVE.L stored 0 and FMOVE.W/B of a negative value stored the positive maximum. FPTEMP now holds the conversion image `x_operr.sa` describes (the source's sign, exponent $4000 + true exponent - 31/15/7, the rounded integer), and the FPSP stores 7fffffff/80000000, 7fff/8000, 7f/80 by sign. Exact FPU core only; the host core takes no such exception.
- Test: `tests/test_fpu_operr040.sh` (116 checks on a 68040; 84 fail without this change). Not in upstream.

## 2026-12-15 — Test emulators stay off the desktop (49b4672, 6809ecd)
- `tests/run_tests.sh` and `tests/ipc_actions_test.py` start emulators without `DISPLAY`, `WAYLAND_DISPLAY` and `XAUTHORITY` and with a session bus address that leads nowhere. Before, the `CHOOSE_MEDIA` step of `test_ipc_actions.sh` asked the desktop portal for a file chooser.
- With SDL's offscreen or dummy video driver the native file dialog is not set up (its portal backend connects to the session bus) and the built-in file browser is used. Not in upstream.

## 2026-12-15 — 68040/060 instruction cache: trap prefill, CINV/CPUSH on both caches (935e283, 464459c, 31cc6d3; merged as 057bca8)
- With the 68040/060 MMU, an exception no longer fills the instruction cache at the new PC as if it were a physical address; the MMU core fills it through the MMU on the next fetch.
- A line or page CINV/CPUSH with both caches selected and the data cache modelled now works on the given address in the instruction cache too; before, it worked on the next line or page and left the selected lines valid.
- The CPUSHL/CPUSHP fix on the instruction cache (e82bc3c) is the same as upstream's `7165b42`, which the branch already has.
- Test: `tests/test_cpu_cache040.sh` (53 checks on a 68040 and a 68060; 12 fail without these changes). Not in upstream.

## 2026-12-14 — WD33C93 count overrun, bus-free and DMA-stall options (7705220)
- A DATA IN count overrun now reads CP `0x46` (was `0x45`), as measured on a WD33C93A in an A3000. The target keeps the bus, and the release sequence (Assert ATN, Negate ACK, PIO drain, ABORT, bus free) is answered as on the real chip.
- `wd33c93_busfree=<id>[,<n>[,cdb|select]]` ends a Select-and-Transfer in an unexpected bus free; `dmac_nodma=stall` stops the DMAC at memory it cannot reach, with its FIFO held. Both are off by default and settable over the IPC socket.
- See [docs/wd33c93-a3000.md](docs/wd33c93-a3000.md) and `tests/test_wd33c93.sh`.

## 2026-12-14 — FPU state test (bdcb251)
`tests/test_fpu_state.sh` checks extended moves in all four rounding modes, FPIAR, enabled DZ/OPERR/OVFL exceptions and the null FSAVE frame on a 68030 with 68881/68882, a 68040 and a 68060. The default (exact) FPU core passes.

## 2026-12-14 — Upstream master 9a509cc merged (997fb3e)
Upstream v8.5.0 and later work is merged in. Upstream's slirp and FPU code replace this fork's fixes there (see *Now in upstream*). The exact 80-bit FPU core is now the default and the CPU runs on its own thread. `ROMTYPE_Z3660` moved to `0x0010009a`.

## 2026-12-11 — Fork documentation (d6e61d9, c320297, 0fe2f95, cd3060e, 195ae0a, b564219, 9877cc1, 264cbb3, f8ce49e, 21f8399, 727920c)
[docs/amix-fork.md](docs/amix-fork.md) with build notes and a README pointer to it, first written on 2026-09-01; the Z3660 SCSI notes.

## 2026-12-09 — Hardfile writes flushed before completion (aac41cd)
Hardfile writes are flushed to the OS before the guest sees them complete, so a killed emulator no longer loses them. Test: `tests/test_hardfile_write_flush.sh`. Not in upstream.

## 2026-12-08 — 68030 MMU: undo the fixups of a held-back prefetch fault (6cb3876)
When an opcode prefetch faults and the fault is held back, the running instruction's (An)+/-(An) adjustment is now undone. Before, `MOVE.L Dn,-(A7)` could leave A7 4 bytes low. Not in upstream.

## 2026-11-27 — FPU tests and reproducible build date (dc390d7, 4ab684a, bd03458, c33ab14, 7fa1772)
- Tests for FCMP/FTST on infinities, zeros and NaN, FMOVE.X/FMOVEM.X round trips, and NaN results with SNAN/OPERR status. They now check the default and exact cores.
- With `SOURCE_DATE_EPOCH` set, the build date is taken from it in UTC, so two builds of one commit are byte-identical. Upstream ignores it for the date.

## 2026-11-15 — Bus error regions (438dc4f, 56a7d38)
`buserror_region=<start>,<len>` (up to 8, also over IPC) makes CPU data accesses in a physical range end in a bus error on the 68030, 68040 and 68060 MMU cores, with the CPU's own fault frame. Off by default. See [docs/buserror-region.md](docs/buserror-region.md).

## 2026-11-15 — X-Surf-100 link status and strict-board options (f1421d7, d20f842)
- The X-Surf-100 answers register `0x17` with the AX88796B Device Status Register. `ne2000_link_down` (config and IPC) unplugs an NE2000-family board's cable.
- `xsurf100_*` options make the model refuse what a real board may refuse (one-lane register words, Zorro III byte writes, a busy reset, broken long-word windows) and can log chip accesses. All off by default.

## 2026-11-14 — A2065 beside an NE2000 board; named network devices (f8afec0, 1a0aa34, 0d29a0d, 886debc, 8dc4ad9, c66cf5f, b1511e7)
- An A2065 may sit beside one NE2000-family board, each on its own back end.
- The NE2000-family boards poll the host receive queue; before, they received nothing on a tap or pcap back end.
- A network device named in the config is found by name beyond the host device list, and a missing one is logged for every board.

## 2026-10-25 — Z3660 SCSI boot ROM (7193830)
`z3660_rom_options=autoboot` runs the board's boot ROM as the real card does: it loads the ROM driver and walks the RDB partitions. RDB filesystems are not loaded. Off by default.

## 2026-10-19 — Upstream merges (1140aaa, 51ed914, bbb676c, eb621e1)
Upstream `808881e` was merged on 2026-09-14 and v8.4.2 on 2026-10-19. The Z3660 RTG board was adapted to upstream's ZZ9000 VRAM mapping.

## 2026-10-07 — Z3660 RTG: AutoConfig board and GFXData mailbox (033088c, 0f417de, 3da5bad, 085b741)
The Z3660 RTG can be the 5195/1 AutoConfig board that the AmigaOS `Z3660.card` looks for, with its GFXData mailbox, custom modes, a modelled vblank and a configurable MONITOR_SWITCH register.

## 2026-10-02 — ATAPI BSY kept until DRQ or completion (5da6def)
BSY stays set until the data phase or the end of a packet command, so a polling host never sees BSY and DRQ both clear mid-command. Upstream `e4c4ab0` carries the memory-ordering part; the rest is not in upstream.

## 2026-09-29 — chipset_rtc_adjust kept on load (98b1aae)
A config listing `chipset_rtc_adjust` before `chipset_compatible` no longer loses it. Not in upstream.

## 2026-09-28 — Z3660 ethernet (3692c64, b6dceb8, e182ec6, cb39173, 297652c)
The Z3660 ethernet registers answer as an idle NIC with no link, or carry frames on a host tap with `z3660_rom_options eth_tap=`. Debug builds count Z3660 SCSI commands.

## 2026-09-15 — Z3660 RTG stand-in; ZZ9000 pan width (814d25c, 2fb657a, 71e7527)
The Z3660 accelerator's RTG as its firmware presents it: a 128 MB window with a ZZ9000-style register file. On the ZZ9000, a zero panning width now means the mode's own width, not a pitch of 0; that fix is not in upstream.

## 2026-08-28 — CPU tester generator build (71d4ba1)
`-DBUILD_CPUTEST_GEN=ON` builds the 680x0 CPU tester corpus generator as a host tool. Off by default.

## 2026-08-27 — Small emulator fixes (905f36f, e904cbd, 4b754a5)
uaenet logs frames the back end fails to send; the WD33C93 worker thread is stopped before its state is freed; a 68060 without an FPU takes the unimplemented-EA exception. None is in upstream.

## 2026-07-26 — Disk I/O capture and 68030 MMU fault counters (4ecae29, d8df805, 5d51368, 9073364, 5f6f07c)
Opt-in, environment-controlled instruments for a disk-corruption investigation: a block-level capture of emulated disk I/O with analysers in `tools/`, and counters for the 68030 MMU fault-resume paths. Off and free by default. Notes on Amix guest RAM and `cycle_exact` sit beside them in `docs/`.

## 2026-07-11 — Z3660 native SCSI (389145a, 81caff1)
The Z3660 accelerator's SCSI mailbox as a Zorro III board over hardfile and ISO backing, with optional tracing (`-DZ3660_DEBUG`).

## Now in upstream
- The A2065 receive poll from the hsync handler is upstream `9890eec`; `src/a2065.cpp` is upstream's. The transmit-log gating `919b274` is upstream `92e90ea`.
- The 68030 MMU fault-resume fixes from the disk-corruption investigation are upstream `e1fc1c7` and `135c94d` (patch notes `9fdfa54`); the RTE fixup on A7, `1621e26`, is upstream `94ec8e8`.
- The A2090 8727 direction bit, `8d0fa02`, is upstream `85c43b9`.
- The slirp SIGPIPE fix `6c092ad` (test `b866eff`) and the ip_reass aliasing fix `5980de9`/`4d6f289` are replaced by upstream `fad903a` and `149dd7a`.
- The native FPU fixes `e8c9b00`, `6449383` and `4437df4` are replaced by upstream's exact FPU core (`0e94ef4`), now the default.
