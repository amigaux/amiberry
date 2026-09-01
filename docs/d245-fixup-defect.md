# The 68030 fault-resume defect behind D245

`d245-damage-shape.md` measured what the damaged bytes are — a byte-exact copy
of earlier same-file content, displaced by a longword-granular amount that is
never a multiple of the page size and never changes across a page boundary —
and said that shape is the signature of a fault-and-resume restoring an address
register wrongly. This note is the measurement that followed, and it names the
defect.

The short version: a bus-fault stack frame packs **two unrelated fields into one
16-bit word**, and the RTE that reads one of them puts the whole word back into
the global that owns the other. If the resumed instruction faults a second time,
the next frame it builds carries the *old* field again — so a postincrement
side effect that has already been undone is undone once more. Each occurrence
silently rewinds an address register by 4 bytes. The guest's kernel copy loop
then produces exactly `4 × occurrences` bytes of displacement in its output.

That number was measured on both sides in two independent runs and matched to
the unit.

## The frame word that holds two things

`Exception_build_stack_frame`, format `$B` (`newcpu_common.cpp:1540`):

```c
m68k_areg(regs, 7) -= 2;
x_put_word(m68k_areg(regs, 7), mmu030_state[2] | (regs.wb3_status << 8));
```

Two fields share the word:

* the **low byte** is `mmu030_state[2]`, the extension-word PC advance recorded
  by `get_disp_ea_020_mmu030` — one nibble per addressing-mode slot, and there
  are only two slots (`cpummu30.cpp:3263`, `idx` is 0 or 1 in every generated
  call), so the legitimate width really is 8 bits;
* the **high byte** is `regs.wb3_status`, the encoded `mmufixup[1]` entry — which
  address register the instruction postincremented or predecremented, and by how
  much.

The RTE takes them apart correctly and then puts them back together wrongly
(`cpummu30.cpp:2999`, `3047`):

```c
regs.wb3_status = mmu030_state_2 >> 8;          /* correct */
mmu030fixupmod(regs.wb3_status, 1, -1);         /* correct: undo the side effect */
...
mmu030_state[2] = mmu030_state_2;               /* the defect: the whole word */
```

`mmu030_state[2]` is now carrying someone else's field. It is cleared at the top
of each instruction (`newcpu.cpp:6259`), so for a fault that resumes cleanly
nothing comes of it. The path that does have consequences is the one that faults
again before the instruction ever restarts.

## How it turns into a rewind

`m68k_do_rte_mmu030` does not merely restore state — it *performs the access
that faulted*, inside the RTE (`cpummu30.cpp:3084`-`3162`). That access can
fault again, and on this workload it usually does: 4133 of the run's 24 326
`$B` frames were built from inside an RTE's retry access.

So the sequence for `MOVES.L (A0)+,Rn`, which is what the guest kernel's
user-space copy loop is built from:

| step | what happens | A0 |
|---|---|---|
| 1 | the source read faults. `mmu030_page_fault` encodes `mmufixup[1]` into `regs.wb3_status` = `0x50` (A0, long, postincrement) and applies the side effect (`cpummu30.cpp:1833`-`1836`) | +4 |
| 2 | the `$B` frame stores `mmu030_state[2] \| (0x50 << 8)` = `0x5000` | |
| 3 | the guest handler pages in and `RTE`s. `mmu030fixupmod(0x50, 1, -1)` undoes the side effect — **correctly, once** | −4 |
| 4 | `mmu030_state[2] = 0x5000` — the wb3 field is now in the state global | |
| 5 | the RTE's retry access faults again. A new frame is built; `regs.wb3_status` is legitimately 0 this time (nothing is postincremented — we are inside an RTE), but the builder writes `0x5000 \| (0 << 8)` = `0x5000` | |
| 6 | the next `RTE` reads `wb3_status = 0x50` and undoes the side effect **a second time** | **−4** |
| 7 | steps 5–6 repeat for as long as the retry keeps faulting | −4 each |

Step 6 is the whole bug. Nothing incremented A0; the fixup at step 3 already
balanced step 1. Every extra pass subtracts another 4.

When the instruction finally resumes, its faulted access replays the *recorded*
value, so the longword that reaches the destination is the right one — and then
`m68k_areg(regs, dstreg) += 4` leaves A0 short by 4 per phantom. The copy loop
carries that lag for the rest of the transfer: from that point on it re-reads
what it already read, and every byte it writes comes from `4 × occurrences`
earlier in the source. Which is the damage, exactly as `d245-damage-shape.md`
described it: displaced by a multiple of 4, unrelated to the page size, constant
across page boundaries, and running to the end of the transfer.

## The mmufixup lifecycle, audited

Written before the measurement, to decide where the events should go. The
68030 path is `cpuemu_32.cpp` / `m68k_run_mmu030` (`d245-mmu030-comparison.md`
establishes that).

| stage | where | what happens |
|---|---|---|
| created | `gencpu.cpp:498` `addmmufixup()`, called from `genamode2` at `gencpu.cpp:3754` | emitted before every `(An)+` / `-(An)` operand access: `mmufixup[N].reg = <reg> \| flags; .value = m68k_areg(...)`. `flags` carry the mode (0x100 postinc, 0x200 predec) and size (0x400 word, 0x800 long) — **only when `cpu_level == 3`** (`gencpu.cpp:503`), which is why the 68030 frame can encode them at all |
| never created | `gencpu.cpp:3754` `if (!movem && ...)` | **MOVEM takes no fixup.** Its continuation is the `mmu030_state[0]` transfer counter instead (`gencpu.cpp:4449`-`4507`), so the `(An)+` form cannot suffer a fixup defect |
| never created | `gencpu.cpp:484`-`493` | `LINK` / `RTD` / `RTR` / `RTE` / `RTS` are excluded for 68030 |
| second slot | `gencpu.cpp:9195`, `9199`, `9213`, `9217`; MOVES at `gencpu.cpp:7289` | slot 1 is taken when an instruction has two such operands. For 68030 both stay live at once — `gencpu.cpp:3940` clears slot 0 after the second `genamode` **only** for 68040 |
| cleared, normal exit | `gencpu.cpp:9897`-`9898` (end of handler), `gencpu.cpp:732`-`733` (every early return) | `mmufixup[N].reg = -1` |
| applied, fault | `cpummu30.cpp:1829`-`1848` | `mmu030fixupreg()` (`:1780`) encodes the entry into `regs.wb2_status` / `wb3_status`; `mmu030fixupmod(...,0,i)` (`:1798`) adds the side effect to the register **and** to `mmufixup[i].value` |
| applied, catch | `newcpu_common.cpp:1663` `cpu_restore_fixup()`, from `newcpu.cpp:6379` | writes `mmufixup[i].value` into the register and clears the entry. For 68030 this is a no-op in the correct case, because the fault-time adjustment already moved both to the same value |
| discarded | `newcpu.cpp:6365`-`6371` | prefetch fault, or `LASTWRITE` (format `$A`): entries dropped without restoring. Correct — `$A` means the register update belongs to the completed instruction |
| stacked | `newcpu_common.cpp:1537` (wb2 in the high byte of the 0x36 word — a field of its own, no aliasing) and `:1540` (**wb3 aliased onto `mmu030_state[2]`**) | |
| re-applied, RTE | `cpummu30.cpp:2998`-`3001`, and `:3468`-`3471` for the `cpu_compatible` variant | both statuses read back out of the frame; `mmu030fixupmod(...,1,-1)` undoes the side effect |
| restored | `cpummu30.cpp:3047`, `:3535` | **the defect** |

Three further things the audit turned up, kept separate because the measurement
says they are not this bug:

* **`fpuop_scc()` leaks a fixup entry.** `src/fpp.cpp:2283` sets `mmufixup[0]`
  for the `-(An)` form and `:2290` clears only `fpu_mmu_fixup`, never
  `mmufixup[0].reg`. The entry outlives its instruction, and the next fault's
  `cpu_restore_fixup()` would write its saved value into an address register.
  That is a genuine leak; it is also the only unbalanced create/clear pair in
  the tree. The workload never executes it — see below.
* **`mmu030fixupmod()` gets byte-size `(A7)+` wrong.** It computes the
  adjustment as `1 << size` (`cpummu30.cpp:1807`), but a byte access through A7
  moves the stack pointer by 2, which is what the generated code does
  (`areg_byteinc[]`, e.g. `gencpu.cpp:9200`). Off by one, for byte accesses
  through A7 only.
* **`mmu030_state[2]`'s low byte is ORed, not assigned** (`cpummu30.cpp:3263`).
  With the fix below the surviving low byte is the instruction's own, so this is
  correct; it is noted because it is what makes the masked restore safe rather
  than merely narrower.

## What the counters and events measured

`AMIBERRY_D245_MMUEVENTS` records every fixup applied at fault time, every one
re-applied at RTE time, every write `cpu_restore_fixup()` makes, and every
frame built over a stale `wb3_status` — with the register, the values, and the
difference. `tools/d245-mmuevents.py` reads it.

Two 8 MB runs, each stopped at its first corrupt round:

| | rounds | faults | fixups at fault | fixups at RTE | **excess** | stale-wb3 frames | leaked entries |
|---|---|---|---|---|---|---|---|
| A | 1, corrupt | 36 464 | 3129 | 13 391 | **10 262** | 10 262 | 0 |
| B | 3, last corrupt | 54 543 | 7514 | 8829 | **1315** | 1315 | 0 |

Every fixup applied while framing a fault must be undone exactly once when its
frame is resumed. The excess is fixups undone with nothing to undo.

Run B resolves per round, and the control is clean:

| window | fixups at fault | at RTE | phantom | stale-wb3 frames | phantom × 4 |
|---|---|---|---|---|---|
| boot + reference link | 1338 | 1338 | 0 | 0 | 0 |
| round 1 — clean | 1801 | 1801 | 0 | 0 | 0 |
| round 2 — clean | 2046 | 2046 | 0 | 0 | 0 |
| **round 3 — corrupt** | 2324 | 3639 | **1315** | 1315 | **5260** |

And the damage in that round, measured independently with
`tools/d245-damage.py shape`:

```
region 0x1121a4..0x114000  len 7772
     byte-exact copy of REF[0x110d17..0x112b74]  delta -5260
```

**5260.** One region, one displacement, equal to four times the phantom count of
the round that produced it, with zero phantoms in every clean round of the same
run.

Run A is seven regions rather than one, and the same identity holds over the
set:

```
deltas   3964  6476  6848  6928  5244  4948  6640      sum 41048
/4        991  1619  1712  1732  1311  1237  1660      sum 10262
phantom fixups in the run                              10262
```

The total lag the phantom fixups inject into the address register equals the
total displacement of the damage, byte for byte, in both runs.

### They are not spread out — they run away

The identity above is a sum, and a sum can be a coincidence. The timestamps are
not. All 1315 of run B's phantoms land inside **12 milliseconds**, at t=166.055s,
with no gap between them longer than 30 µs. One instruction is bouncing: its
retry access faults, the frame is rebuilt over the stale field, the RTE rewinds
the register by 4 and retries, and the retry faults again — round and round,
each pass costing another 4 bytes.

That is why the displacement is *constant* across a damage region rather than
growing through it: the whole lag is established in one burst, before the
transfer carrying it is written out.

Why the retry access re-faults so persistently is a separate question this
measurement does not answer, and does not need to. The re-fault loop is still
there in the fixed build — 14 308 in-RTE retry faults over the first thirteen
rounds of the validation run — and now costs nothing.

Run A settles it completely. Split its 10 262 phantoms wherever the gap between
consecutive events exceeds 200 µs (the 99.9th percentile is 28 µs, so the split
is unambiguous) and they fall into bursts — which line up one-for-one with the
seven damage regions, in the same order, with the same sizes:

| burst | phantoms | damage region (file order) | delta | delta/4 |
|---|---|---|---|---|
| 1 | 991 | `0x1231a4..0x124001` | 3964 | 991 |
| 2+3 | 699 + 920 = 1619 | `0x1259a4..0x126001` | 6476 | 1619 |
| 4 | 1712 | `0x1279a4..0x128001` | 6848 | 1712 |
| 5 | 1732 | `0x14f9a4..0x150001` | 6928 | 1732 |
| 6 | 1311 | `0x1599a3..0x15a001` | 5244 | 1311 |
| 7 | 1237 | `0x1639a4..0x164001` | 4948 | 1237 |
| 8 | 1660 | `0x1659a4..0x166001` | 6640 | 1660 |

(Bursts 2 and 3 are separated by 753 µs — one runaway that paused — and their
region's displacement is their sum.)

Seven runaway episodes, seven damaged transfers, matching sizes in matching
order. There is nothing left to attribute elsewhere.

### What the events ruled out at the same time

The other three things the instrumentation was pointed at all read zero, and
they were the leading hypotheses going in:

* **No leaked fixup entries at all**, in either run — every instruction started
  with both slots free. The `fpuop_scc` leak above is real code but dead
  workload: the guest never executes `FScc -(An)`.
* **`cpu_restore_fixup()` never moved a register**, in either run. Every one of
  the 10 643 entries it wrote back was already equal to the register's value.
  The "stale saved value" hypothesis is dead as measured, not merely unproven.
* **No fault inside a MOVEM with a postincrement operand.** All 879 mid-MOVEM
  faults across both runs were the `-(An)` form, and MOVEM takes no fixup
  anyway. The `(An)+` MOVEM continuation, the other suspect named in
  `d245-damage-shape.md`, is not involved.

The copy loop is not MOVEM. Every stale-wb3 frame in run A — all 10 262 — was
built at one guest address, `0x07800544`, executing opcode `0x0e98`:
`MOVES.L (A0)+,Rn`, the kernel's user-space copy primitive.

## The fix

*(As written here, and as landed on the investigation branch. It is **not** what
this branch carries — upstream fixed it independently the same day, in a
different but equivalent place. See "Outcome" at the end before matching any of
the line numbers below against the source.)*

Restore only the byte that belongs to `mmu030_state[2]`
(`cpummu30.cpp:3047` and the `cpu_compatible` variant at `:3535`):

```c
mmu030_state[2] = mmu030_state_2 & 0x00ff;
```

`regs.wb3_status` is still taken from the high byte just above, so the frame
being resumed is honoured exactly as before; what stops is the field surviving
into the *next* frame the same instruction builds. That frame then carries the
`wb3_status` its own fault computed — which for an in-RTE retry fault is 0,
because at that point the side effect has already been undone and there is
nothing to record.

Masking to 8 bits is the field's real width: `mmu030_state[2]` holds
`pcadd << (idx * 4)` for `idx` in {0, 1}, and `pcadd` is at most 5.

## Validation

A 40-round rate run of the fixed build, same 8 MB configuration, same workload,
`--stop-on-corrupt 0` so it measures a rate rather than stopping at the first
hit (`testdata/d245/rate8mb-wb3fix`, 1996 s):

| build | rounds linked | corrupt | rate |
|---|---|---|---|
| before, run 1 | 40 | 22 | **55%** |
| before, run 2 | 39 | 23 | **59%** |
| **after** | **39** | **0** | **0%** |

Every one of the 39 links produced `sum -r` 44396 — the reference value, byte
for byte. The two baselines are matched runs taken the same day on the same
image and the same emulator, differing only in the earlier fault-resume fixes,
which had moved the rate not at all.

The counters say the same thing from the other side. Over 699 254 faults:

```
fixup_fault  101630
fixup_rte    101630      <- equal; every fixup undone exactly once
wb3_stale         0
fixup_leak        0
restore_moved     0
```

Worth noting what did **not** change: `rte_access_fault` is 91 877 in the fixed
run, so the in-RTE retry access still re-faults constantly. The loop that used
to drive the corruption is still running — it simply no longer costs an address
register 4 bytes a turn. The fix removes the damage, not the traffic, which is
the right shape for a fix to a field-aliasing bug.

## What this does and does not settle

It settles the mechanism for the displaced-copy damage: an emulator defect, in
the 68030 fault-resume path, reachable only when a bus fault's retry access
faults again — which is why it needs memory pressure to show, why it is
invisible to every guest-side check, and why real hardware never shows it.

It does not claim to be the only defect in that path. The two loose ends above
(`fpuop_scc`, byte-size `(A7)+`) are real and unfixed; both are unreachable on
this workload, and neither should be fixed blind on the strength of this
campaign.

## Reproducing

```sh
export AMIBERRY_D245_MMUSTATS=mmustats.csv
export AMIBERRY_D245_MMUEVENTS=mmuevents.csv
# ...run the workload...

tools/d245-mmuevents.py summary mmuevents.csv
tools/d245-mmuevents.py deltas  mmuevents.csv
tools/d245-mmuevents.py match   mmuevents.csv --ref ref.unix --bad bad.unix
```

The counter to watch is the difference between `fixup_rte` and `fixup_fault` in
`mmustats.csv`, which on a correct build is 0 and on a build with this defect is
the damage displacement divided by four.

## Outcome: fixed upstream, 2026-07-26

The defect was reported upstream and fixed there the same day, so **this fork
carries no local patch for it**. Upstream's commits are in `v8.3.0`'s history
(`110ab1b`) and therefore in this branch:

* `e1fc1c7` — "68030 MMU MMU030_REG_FIXUP possible fix when bus error handler
  exceptions are stacked": the same one-liner in `m68k_do_rte_mmu030`, placed at
  the *extraction* rather than at the write-back —

  ```c
  regs.wb3_status = mmu030_state_2 >> 8;
  mmu030_state_2 &= 0x00ff;          /* cpummu30.cpp:2999 */
  ```

  which is exactly equivalent: between that point and `mmu030_state[2] =
  mmu030_state_2;` at `:3047`, the local has no other reader in the function.
* `135c94d` — the same line for the `cpu_compatible` twin, `:3461`, feeding the
  store at `:3527`. That variant was section 1 of the follow-up patch set
  (`upstream-patchset-mmu030.md`), which upstream took whole.

So a reader who goes to `cpummu30.cpp:3047` looking for the mask above will not
find it there; it is 48 lines up. What the mask does, and why the field must not
outlive its frame, is unchanged.

The measurement in *Validation* stands as it was taken — 55 % and 59 % corrupt on
two matched pre-fix baselines against 0 of 39 after — and is now validation of
upstream's code rather than of ours, the two being byte-identical objects (the
comparison is in `upstream-patchset-mmu030.md`).
