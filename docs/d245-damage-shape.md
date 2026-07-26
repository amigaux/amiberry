# What shape the D245 damage is

D245 is an emulation-only corruption of a linker's output: an SVR4/68030 guest
relinks its own ~1.4 MB kernel in a loop under memory pressure, and some links
come out wrong while every guest-side check passes. Earlier work established
where the damage is *not*: the emulated disk stack stores and returns exactly
what it is told, in both directions, and the linker's inputs come off the disk
intact (`d245-writelog.md`). That moved the question upstream of `hdf_write()`
without saying anything about what upstream does.

This note is about the damaged bytes themselves. It turns out they are not
wrong values at all — they are *right* values fetched from the wrong offset —
and that single fact excludes a whole class of mechanism without needing a new
experiment.

Everything here was measured host-side from two existing captures, with
`tools/d245-damage.py`. No guest instrumentation, no new bench run.

## The measurement

Two captures of the same workload at 8 MB of guest RAM, each stopped at its
first corrupt round:

| capture | span | writes | reads | corrupt round | damaged bytes |
|---|---|---|---|---|---|
| A | 152 s | 13 506 | 53 469 | 2 of 2 | 15 108 |
| B | 265 s | 29 990 | 63 812 | 4 of 4 | 293 |

Every clean round in both runs produced output byte-identical to the reference
link. So the damage is all-or-nothing per round, and the two captures give 11
independent damage events between them.

## The shape: a displaced copy

Diff a damaged link against the reference and the differences fall into a small
number of contiguous regions — ten in capture A, one in capture B. For **all
eleven**, the damaged bytes are a byte-exact copy of content that legitimately
belongs *earlier in the same file*:

```
region 0x1211a4..0x122001  len 3677   copy of REF[0x1202f0..0x12114d]  delta 3764
region 0x12f19f..0x130001  len 3682   copy of REF[0x12eef3..0x12fd55]  delta  684
region 0x1329a3..0x133fe1  len 5694   copy of REF[0x132367..0x1339a5]  delta 1596
region 0x1499a4..0x14a001  len 1629   copy of REF[0x148ad0..0x14912d]  delta 3796
region 0x14b99f..0x14c003  len 1636   copy of REF[0x14966b..0x149ccf]  delta 9012
region 0x15199f..0x152006  len 1639   copy of REF[0x14fd13..0x15037a]  delta 7308
region 0x1551a3..0x156001  len 3678   copy of REF[0x153523..0x154381]  delta 7296
region 0x1571a4..0x158001  len 3677   copy of REF[0x156360..0x1571bd]  delta 3652
region 0x15d9a4..0x15e001  len 1629   copy of REF[0x15cd64..0x15d3c1]  delta 3136
region 0x15f9a4..0x160001  len 1629   copy of REF[0x15e5b4..0x15ec11]  delta 5104
```

(capture A; capture B's single region is `0x1691a4..0x1693cc`, delta 12.)

Nothing was computed wrongly. A run of bytes was *sourced* from `delta` too far
back, and `delta` held constant for the whole run before the stream re-synced.

This corrects the reading in `d245-writelog.md`, which described the damage as
"different addresses rather than the same addresses moved". The words that keep
their most significant byte do so because the table holds addresses below
0x01000000, so a displacement leaves the top byte zero either way; it is not
evidence that the values were recomputed. They *are* the same addresses moved —
just not by a uniform whole-file shift, which is why a global alignment test
missed it.

The affected regions sit in `.rela.text` (8 events), `.rela.data` (2) and
`.comment` (1) — the parts the linker emits last.

## The three invariants

Across all eleven events, in two independent runs:

1. **`delta` is always a multiple of 4** (12, 684, 1596, 3136, 3652, 3764,
   3796, 5104, 7296, 7308, 9012) — longword-granular pointer arithmetic.
2. **`delta` is never a multiple of the guest page size.** Residues mod 2048 are
   all distinct and all non-zero.
3. **The damage starts at a fixed phase inside a guest page and ends at an
   8 KB file boundary.** Every region begins at file offset ≡ 0x19f..0x1a4
   mod 2048, and in capture A all ten regions end at a multiple of 8192 (capture
   B's ends at end-of-file). The start phase is the same in both captures,
   measured hours apart.

### Where the 2048 comes from

The guest's page size is not assumed here, it is read off the capture. Every
write to the swap partition is exactly 2048 bytes, 2048-aligned, and evenly
split between the two halves of a 4 KB frame (3046 at ≡0, 3039 at ≡2048 mod
4096) — and no write is contiguous with its neighbour. A guest paging in 4 KB
units cannot produce that distribution. **The guest pages in 2048-byte units.**

## What the shape excludes

The hypothesis this campaign set out to test was the **lost-dirty-page** class:
if a guest write ever succeeded without the page's modified state becoming
visible, the VM would steal the page believing it clean and a later fault would
reload stale backing content. It is an attractive theory because it is silent,
pressure-dependent, emulation-only, and invisible to a read-side check.

**The shape refutes it, and refutes every page-frame-substitution mechanism
along with it.** Any such mechanism — a lost dirty page, a wrong swap slot, a
mis-translated ATC entry, a stale page frame — substitutes content at *page*
granularity. It therefore cannot do two things this damage does:

* **It cannot produce a `delta` that is not a multiple of the page size.** All
  eleven are non-multiples (invariant 2). Whole pages moved by whole pages can
  only displace content by whole pages.
* **It cannot hold one `delta` across a page boundary.** Region
  `0x1329a3..0x133fe1` is 5694 bytes and crosses three 2048-byte page boundaries
  with delta 1596 unchanged throughout; region `0x1211a4..0x122001` crosses one
  with delta 3764. Independent per-page substitutions would give an independent
  delta per page, or none at all.

The same argument disposes of the recycled-kernel-buffer variant (a buffer-cache
block handed out still holding another block of the same file): those are 2048
bytes each, so a region spanning three of them would show three deltas, not one.

## The swap forensics

Run for completeness, since the shape argument is negative evidence about a
mechanism rather than direct evidence about the medium. All of it agrees.

**Traffic.** The swap partition is real and busy. In capture A the guest wrote
11.88 MiB to swap and read 3.21 MiB back (6085 / 1642 transfers); in capture B,
21.46 MiB and 8.81 MiB (10988 / 4510). Paging is heavy and concurrent with the
corrupt round — capture A's corrupt link runs at t≈127 s and swap writes land at
t≈126.95 s.

**The damaged bytes never touched swap.** For each damage region, take a 64-byte
run straddling its boundary — 32 legitimate bytes on each side, whose *adjacency*
exists only in the damaged artefact. All eleven such probes are absent from the
reference. Each is then carried by exactly two writes in the whole capture, and
both are writes to the root filesystem: the corrupt link's own output, and the
copy the harness makes of it seconds later.

```
junction at 0x1211a5: 2 carrying write(s)
     seq 73732   t= 126.98s  UNIX_Root  disk 0x01f6fd000 +0x185
     seq 76360   t= 129.34s  UNIX_Root  disk 0x00f185000 +0x185
...
carrying writes by partition: {'UNIX_Root': 20}
```

Zero swap writes carry any junction, in either capture. The damaged page was
never paged out after it went wrong, so swap never carried these bytes.

**The guest never pages in from a slot it did not page out.** Of 1642 swap reads
in capture A, 0 hit a slot the capture had not previously written. In capture B,
2 of 4510 did (slots 2508 and 3420) — consistent with slots written before the
capture opened, not with a page appearing from nowhere.

**Reads returned disk truth.** Already established and unchanged: `readcheck`
rehashed all 53 469 reads in capture A against the disk reconstructed at each
point, with no mismatch.

### What the log cannot settle

Stated plainly, because a negative result is only worth what its limits are.

A page that is *legitimately* clean produces exactly the same log shape as a
lost dirty page: written out once, read back unchanged, no intervening write.
The capture cannot tell those apart, because it cannot see what the guest
believed about the page. So the swap log **on its own** does not exclude the
lost-dirty class — it only shows no anomaly. The exclusion above rests on the
*shape* of the damage, which is independent evidence and much stronger.

The capture also records read *hashes*, not read payloads, so a read's content
is recoverable only by reconstruction, not directly.

## The M-bit audit

The mechanism the lost-dirty hypothesis needs is a write path that succeeds
without the page descriptor's M bit reaching guest memory. `src/cpummu30.cpp` is
the sole 68030 PMMU in this tree — `mmu_set_funcs()` (`cpummu.cpp:1525`)
early-returns for anything but 68040/68060, `mmu030_set_funcs()`
(`cpummu30.cpp:2706`) claims 68030, and JIT plus MMU is refused outright
(`main.cpp:354`), so there is no alternative path to audit.

| write path | file:line | M-bit behaviour | verdict |
|---|---|---|---|
| `mmu030_put_long/word/byte` | `cpummu30.cpp:2112`, `2138`, `2164` | write fast-cache, else ATC lookup with `write=true`, else re-walk with `write=true` | clean |
| `mmu030_put_generic`, `_lrmw` | `cpummu30.cpp:2362`, `2339` | ATC lookup `write=true`, re-walk `write=true` | clean |
| `mmu030_get_generic_lrmw` | `cpummu30.cpp:2391` | locked RMW read treated as a write | clean |
| `uae_mmu030_check_fc` | `cpummu30.cpp:2448` | passes the caller's `write` through | clean |
| ATC hit consumers (`mmu030_put_atc`, `_generic`) | `cpummu30.cpp:1943`, `2018` | check B and WP only — correct, M was checked at lookup | clean |
| table search, page descriptor | `cpummu30.cpp:1503`-`1517` | `if (!(descr[0]&DESCR_M) && write && !write_protected)` → set M, `desc_put_long` back to guest memory | clean |
| table search, table descriptor | `cpummu30.cpp:1358`-`1365` | U only, never M | correct (no M field) |
| transparent translation TT0/TT1 | `cpummu30.cpp:2115` and peers, `681`-`703` | bypasses descriptor, ATC and M entirely | correct per the manual |
| `mmu030_translate(..., write=true)` | `cpummu30.cpp:2665`-`2679` | re-walk hardcoded `write=false` | **latent defect**, no live caller |
| root pointer as early-termination page descriptor | `cpummu30.cpp:1279`-`1281`, `1492` | whole U/M/status block skipped when `descr_num == 0` | **latent defect**, not this guest's table shape |

The load-bearing path is the read-then-write case, and it is correct. A page
read first has its ATC entry filled with `physical.modified = false`
(`cpummu30.cpp:1650`, from `MMUSR_MODIFIED` at `:1528`). A subsequent write
looks the entry up with `write=true`:

```c
2079	            if (!write || mmu030.atc[index].physical.modified ||
2080	                mmu030.atc[index].physical.write_protect ||
2081	                mmu030.atc[index].physical.bus_error) {
...
2086					} else {
2087						mmu030.atc[index].logical.valid = false;
2088					}
```

so the entry is **invalidated**, the lookup returns -1, and the caller is forced
into `mmu030_table_search(addr, fc, true, 0)`, which sets `DESCR_M` and writes
the descriptor back before the store happens. That is exactly the documented
68030 behaviour — M set on the first modifying access, with a hardware re-walk
when the cached entry has M clear. The separate `atc_data_cache_read` /
`atc_data_cache_write` fast caches (`cpummu30.cpp:90`-`100`) are what keeps this
sound: the write cache is populated only from `mmu030_put_atc`, i.e. only for
pages whose M bit is already set.

**No live write path skips the M-bit writeback.** The hypothesis is dead on the
code as well as on the data.

The two latent defects are worth fixing on their own merits but are not this
bug. Both end in `mmu030.atc[-1]` — an out-of-bounds read — and neither is
reachable from the current callers: every caller of `mmu030_translate` passes
`write=false` (`cpummu30.cpp:828`, `newcpu.cpp:6263`, `9174`, `9354`,
`debug.cpp:481`), and a guest that demand-pages cannot have a root pointer that
is itself a page descriptor.

## Where this points instead

The shape describes a sequential copy that lost the correspondence between its
source and its destination — by a longword-aligned amount, at a page boundary,
and kept the wrong correspondence to the end of the transfer. That is the
signature of a **fault-and-resume that restores an address register to a stale
value**, not of anything page-granular.

Two things make that worth pursuing before the guest's own linker:

* the fault-resume machinery already restores address registers, in
  `cpu_restore_fixup()` (`newcpu_common.cpp:1663`), which assigns
  `m68k_areg(regs, mmufixup[i].reg) = mmufixup[i].value` — an arbitrary
  longword-granular rewind of a pointer register is precisely what a stale or
  mis-attributed entry there would produce;
* the previous MMU audit (`d245-mmu030-comparison.md`) covered frame *attribution*
  — which PC, which opcode, which continuation state — and the FMOVEM restore.
  It did not cover the address-register fixup, nor the `(An)+` continuation of
  `MOVEM`, which is what a 68k `bcopy` is built from.

The cheap next measurement, in the established opt-in-counter style, is to count
what the fixup path actually does during a corrupting round: fixups applied per
fault, fixups still live at instruction entry (a leaked entry would prove
mis-attribution outright), and faults taken inside a `MOVEM` with a
postincrement operand. A stale-fixup event is loud in counters and silent in
output, which is the combination D245 has needed all along.

What this does **not** establish: that the mechanism is in the emulator. A guest
kernel's own copy-fault recovery would produce the same shape, and nothing here
distinguishes the two. What has changed is that the shape now names a specific
kind of event to look for, in a specific place, instead of a class of memory
corruption in general.

**That measurement was made, and it found the defect** — in the fault-resume
path, though not in `cpu_restore_fixup()` itself. See `d245-fixup-defect.md`.
The displacement of the damage turns out to equal, to the byte, four times the
number of times the emulator undoes an address-register side effect that it has
already undone; fixing that took the corruption rate at 8 MB from 55–59% to
0 of 39.

## Reproducing

```sh
tools/d245-damage.py parts    work.hdf
tools/d245-damage.py traffic  capture/log --image work.hdf
tools/d245-damage.py swap     capture/log --image work.hdf
tools/d245-damage.py shape    probe/artifacts/ref.unix probe/artifacts/r002.unix
tools/d245-damage.py locate   capture/log --image work.hdf \
        --ref probe/artifacts/ref.unix --bad probe/artifacts/r002.unix
```

`shape` is the one to reach for first on any new corrupt artefact: it answers
"were these bytes computed, or fetched from the wrong place?" in one pass, and
that answer prunes more hypotheses than any other single measurement found so
far.
