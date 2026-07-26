# Sizing the RAM window for an Amix guest on the Z3660 rig

The Z3660 piscsi emulation in `src/z3660_scsi.cpp` is exercised by a pair of
hand-written configs in the checkout's gitignored `testdata/` — `z3660-test.uae`
(A3000/ECS, the A3000 WD controller as boot vehicle) and `z3660-a4000.uae`
(A4000/AGA, onboard IDE as boot vehicle). Both put a RAM window at
`0x08000000` as a stand-in for the accelerator's DDR.

That window has a lower bound and an upper bound, and both are easy to get
wrong in a way that looks like an emulator or driver bug. This note records
them so the next person sizing it does not have to rediscover either.

> **Before sizing anything, check the other trap in these same configs.** A
> hand-written `.uae` that never mentions cycle-exactness selects the
> cycle-exact 68030 core, which an Amix guest does not survive — and the
> resulting `/sbin/init` bus error was for a day mistaken for a RAM-vs-board
> interaction and sent a `debugmem_size` bisect down a dead end. Every
> hand-written Amix config must pin `cycle_exact=false`:
> [`amix-guest-cycle-exact.md`](amix-guest-cycle-exact.md).

## Why the window has to be there at all

`BOUNCE_THRESH` is `0x08000000`: the driver bounces guest buffers below that
address through the board's 64 KB bounce buffer and DMAs directly to or from
buffers at or above it. If there is no RAM at `0x08000000`, every buffer takes
the bounce arm and the direct arm is never tested — so removing the window is
not a safe simplification, it just silently narrows coverage.

## Why it cannot be large

An Amix (SVR4/68k) guest **cannot describe more than roughly 128 MB of total
RAM**, and it does not fail cleanly when you exceed that.

The kernel's `page_init()` needs one ~60-byte `page` struct per free frame, out
of a kernel virtual map of 2048 pages × 2048 B. That breaks even at about
69 900 describable frames ≈ 136 MB, and the same allocation also has to cover
the page-table array — so the practical ceiling is ≈128 MB of total RAM. Past
it, `rmalloc()` returns NULL, **nothing checks the result**, and `page_init()`
walks its 60-byte stride from physical address 0 instead: straight across chip
RAM, Zorro-II I/O space, the CIAs and the custom chipset. The machine is dead
before console init, so the guest emits no output whatsoever. It presents as a
silent early hang with no evidence pointing anywhere near the real cause.

This is a guest limitation, not an emulator defect. `debugmem` is deliberately
not an AutoConfig RAM board — the emulator only `map_banks()` it — but it lands
immediately above the A3000's 16 MB motherboard region at `0x07000000`, and the
Kickstart sizer walks upward across the two as one contiguous bank. Reporting
the combined region is faithful behaviour; the guest simply cannot describe a
region that big.

## The value to use

**32 MB** (`debugmem_size=32`, in megabytes). It is the only size with positive
boot evidence on this rig: at 32 MB the guest reaches `vfs_mountroot`, and a
SCSI-only kernel gets as far as `/sbin/init` as PID 1. At 512 MB the same
images, same kernels, die in the wild write described above.

With 4 MB chip and 16 MB motherboard RAM that totals 52 MB — well inside the
ceiling, and with the majority of RAM above `BOUNCE_THRESH`, so the direct-DMA
arm still gets exercised. The ceiling would formally allow ~108 MB here, but
nothing above 32 MB has ever been booted; raising it buys no coverage and
re-opens the trap.

The same cap applies to any other knob that hands the guest memory, not just
`debugmem_size` — `z3mem_size` reaches the ceiling faster, since a Zorro III
fastmem board *is* AutoConfig RAM and is counted directly from the memory list.

Full analysis, including the disassembly and the six-run ablation that
identified the mechanism: `docs/kernel-52550-hang.md` in the amix-kerntools
repository.
