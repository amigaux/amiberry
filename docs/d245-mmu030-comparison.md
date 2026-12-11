# The 68030 MMU under demand paging: what the bench actually runs

Written while chasing D245 — an emulation-only corruption of a linker's output that
appears only when the guest is paging. This note records which 68030 MMU code path
the bench engages, and compares it against a sibling 68030 PMMU emulator of the same
UAE lineage whose demand-paging bugs were root-caused on real Amiga Unix hardware.

Nothing here is a fix. It is the map that says where to look.

> **Status 2026-07-26: both live defects this note raised were fixed upstream.**
> `135c94d` re-points `regs.opcode`/`regs.irc` at the resumed instruction — in
> *both* RTE variants, not just the one §B proposes it for — and gates the FMOVEM
> restore on the frame's state word rather than the per-instruction global (§C).
> The third defect, A, was withdrawn here and never was one. The separate
> address-register fixup defect that this campaign went on to find got its own
> upstream fix the same day, `e1fc1c7` (see `d245-fixup-defect.md`). Both commits
> are in this branch's base, upstream `v8.3.0` (`110ab1b`), so this tree carries
> **upstream's fix, not a local patch** — `upstream-patchset-mmu030.md` records
> what was sent and what came back. What follows is the audit as it stood before
> that, with the verdict column corrected and dated notes added where the source
> has since moved.

## What the bench engages

The bench profile is a 68030 with a 68030 MMU, `cpu_compatible=false`,
`cpu_cycle_exact=false`, `cachesize=0` (no JIT), `cpu_data_cache=false`. That
selects, in order:

| step | result | where |
|---|---|---|
| run loop | `m68k_run_mmu030` | `newcpu.cpp:6966` selects it; body at `newcpu.cpp:6232` |
| instruction table | mode 5 → `op_smalltbl_32` | `build_cpufunctbl`, `newcpu.cpp:1890`+ |
| generated handlers | `cpuemu_32.cpp` (`op_XXXX_32_ff`) | `x_cp_*` bound to `*_mmu030_state`, `newcpu.cpp:306` |
| fault → frame | `Exception_mmu030` → `Exception_build_stack_frame` | `newcpu.cpp:2972`, `newcpu_common.cpp` case `0xA`/`0xB` |
| resume | `m68k_do_rte_mmu030` | `cpummu30.cpp:2890` |

None of the `cpu_compatible` (`*_mmu030c_*`) variants run here.

### How a page fault is resumed

Worth stating plainly, because two of the defects below are only visible once it is.

Each memory access an instruction makes is numbered. `mmu030_idx` counts accesses in
the current attempt; `mmu030_idx_done` counts how many completed before the fault, and
their values live in `mmu030_ad[]` (`cpummu030.h:284`-`318`). On a fault the run loop's
`CATCH` (`newcpu.cpp:6344`) restores the condition codes, undoes any `(An)+`/`-(An)`
side effect via `cpu_restore_fixup()`, and builds a 68030 bus-fault frame carrying that
progress state in the frame's internal-register fields.

When the guest's handler executes `RTE`, `m68k_do_rte_mmu030` reloads the progress
state, performs the access that faulted, and sets `mmu030_retry`. Control returns into
the **inner retry loop** at `newcpu.cpp:6285`, which re-dispatches the *original*
faulting instruction — accesses below `mmu030_idx_done` replay their recorded values
instead of touching memory, so the instruction resumes rather than restarts.

The inner loop is entered only this way: `mmu030_retry = true` is set in
`m68k_do_rte_mmu030` and nowhere else (`cpummu30.cpp:2916`).

Nine slots sound too few for that — a `MOVEM` moves sixteen registers, and a
double memory-indirect `MOVE` fetches eleven instruction words. Two escapes keep
the count down, and knowing them is what makes the ranking below possible:

* `MOVEM` never uses `mmu030_ad[]`. It records a *register counter* in
  `mmu030_state[0]` and re-runs its loop skipping transfers below it
  (`cpuemu_32.cpp:18631`-`18655`).
* Effective-address computation does not consume slots either. `get_disp_ea_020_mmu030`
  performs its extension-word fetches and any memory-indirect read, then **rewinds**
  `mmu030_idx` and `mmu030_idx_done` to their entry values and stores just the
  computed address in `mmu030_disp_store[idx]`, with a flag in `mmu030_state[1]` and
  the PC advance in `mmu030_state[2]` (`cpummu30.cpp:3173`, `3223`-`3225`). The
  replay path returns that address and re-advances the PC without touching the index
  at all (`3168`-`3171`), so both paths leave `mmu030_idx` where they found it.

What is left to record is the opcode word and the operand accesses — a handful.

## Comparison against the sibling 68030 PMMU port

The sibling emulator is a UAE-derived 68030 PMMU that boots Amiga Unix on real
hardware, and states its own provenance as this codebase's v5.6.0 core (= WinUAE
4.4.0). Its thirteen MMU commits are therefore directly comparable. The dominant
observation is structural: in the version of that port we compared, the format-`$B`
frame builder stored zeros in fields where upstream stores internal state, and most of
its MMU commits bring upstream's behaviour back. Those are not defects here — this tree
still has the upstream code.

| # | sibling fix | what it restored/changed | here? | evidence |
|---|---|---|---|---|
| 1 | `Exception(2)` must use the engine's SSW/fault address; frame `0x14` = opcode, `0x18` = pending write; `mmufixup[2]`; MMU reset on CPU reset | upstream | **present** | `newcpu.cpp:3000`-`3005` picks `$A`/`$B` by `LASTWRITE` and stacks `regs.mmu_ssw`; `newcpu_common.cpp:1583` `regs.wb3_data`; `newcpu.cpp:143` `mmufixup[2]`; `newcpu.cpp:3712` `mmu030_reset` |
| 2a | IACK autovector must not walk user page tables | new | **n/a** | `iack_cycle` returns before any memory access for `cpu_model >= 68020` (`newcpu.cpp:2754`) |
| 2b | MOVES `(An)+` write handlers advanced PC before the faulting store | consequence of their simplified frame | **n/a** | advancing PC before a last write is *correct* here: `$A` means the instruction is complete but for the write, and the write is replayed by the RTE with `mmu030_retry=false` (`cpummu30.cpp:3134`). No restart, so nothing to roll back |
| 2c | bitfield ops bypassed the PMMU | new | **n/a** | `x_get_bitfield`/`x_put_bitfield` (`newcpu_common.cpp:338`) go through `x_cp_get_*`, bound to `*_mmu030_state` at `newcpu.cpp:306` |
| 3 | roll back MOVES `(An)+` on a write fault | consequence of 2b | **n/a** | as 2b; `cpu_restore_fixup()` here is real (`newcpu_common.cpp:1663`), not a stub |
| 4 | restart faulting `(An)` writes from instruction-start PC | consequence of 2b | **n/a** | their blanket "always rebuild from instruction start" would be *wrong* here — it would break the `$A` last-write case |
| 5 | stage-B address field stacked 0 for instruction faults | upstream | **present, and stronger** | `newcpu_common.cpp:1562` stacks a tracked `mm030_stageb_address`, not a reused fault address |
| 6 | prefetch-fault sentinel (`ps` bit 31) and opcode slot | upstream | **present** | `newcpu_common.cpp:1555` sets bit 31 when `mmu030_opcode == -1`; `1586` stacks `mmu030_opcode` for `$B`, `regs.irc` for `$A` |
| 7 | full `$B` frame storage — `mmu030_ad[]`, the `0x36` index word, `mmu030_state[]`, `disp_store[]` | upstream | **present** | `newcpu_common.cpp:1508`-`1544` |
| 8 | gate `$A` restart by PC advance; `$A` `0x08` = `mmu030_state[1]`; real `cpu_restore_fixup` | mix of upstream + consequence of their restart model | **present / n/a** | `0x08` = `regs.wb2_address` at `newcpu_common.cpp:1599`; `cpu_restore_fixup` real at `1663`. The restart gate is moot — `$A` never restarts here |
| 9 | PMOVE config exception no longer also raises F-line (upstream `a333766b`, post-4.4.0) | upstream, newer than 4.4.0 | **present** | `mmu_op30_pmove` already returns `int` tri-state (`cpummu30.cpp:337`, `cpummu030.h:72`) |
| 10 | diagnostics only | — | **n/a** | the sibling's own ledger marks it drop |
| 11 | **multi-fault continuation corrupts the frame PC** | genuine against 4.4.0-era code | **not present — checked and withdrawn** | see A below |
| 12 | scope-gating of their own changes | — | **n/a** | |
| 13 | **in-RTE retry-access re-fault mis-attributes the frame** | genuine | **was present; fixed upstream (`135c94d`)** | see B below |

So of thirteen, twelve are already-present upstream code, artefacts of the sibling's
simplified frame, or — number 11 — a defect this tree does not have. **One described a
defect this tree had when the audit was written**, number 13, in the multi-fault path:
the one part of the machinery the sibling reached only after its frame builder was
complete, i.e. the part its campaign explored *beyond* upstream. It was reported and is
now fixed upstream (`135c94d`); §B below is kept as the analysis that found it.

Number 11 was carried here as a second such defect for a while, and it is not one.
Section A below was written as a defect report and has been rewritten to say why it
fell; the verdict in the table is the corrected one.

A further defect was found here independently and has no sibling counterpart (C).

## The defects

### A. A second fault in one instruction frames the wrong PC — CHECKED AND WITHDRAWN

**This is not a defect in this tree, and no patch for it should be sent anywhere.**
The section is kept, and kept in this position, because the reasoning that produced it
is sound as far as it goes and anyone auditing this path will produce it again. What
follows is that reasoning, and then the thing it misses.

The reasoning. `regs.instruction_pc` is sampled once per *instruction*, at the outer
loop (`newcpu.cpp:6245`):

```c
insretry:
    regs.instruction_pc = m68k_getpc ();
```

The inner retry loop (`newcpu.cpp:6285`-`6314`) re-dispatches the resumed instruction
without re-sampling it, and the inner loop is only ever reached *through an RTE*. So on
the face of it, by the time the resumed instruction runs, `regs.instruction_pc` holds
the PC of the guest's `RTE`, inside the kernel's fault handler. If that instruction then
faults again — a `MOVEM` crossing into a second not-yet-resident page is the canonical
case — the `CATCH` does `m68k_setpci(regs.instruction_pc)` (`newcpu.cpp:6363`) and
`Exception_mmu030` stacks `m68k_getpc()` as the frame PC (`newcpu.cpp:2974`,
`newcpu_common.cpp:1608`), pairing a *kernel* PC with the faulting task's *user* SR.

**What it misses: `regs.instruction_pc` does not still hold the RTE's PC.**
`m68k_setpci()` assigns it together with `regs.pc` (`src/include/newcpu.h:513`):

```c
STATIC_INLINE void m68k_setpci(uaecptr newpc)
{
	regs.instruction_pc = regs.pc = newpc;
}
```

and `m68k_do_rte_mmu030` calls it with the frame's own PC (`cpummu30.cpp:3072`) —
before it performs the replayed access, and before it returns. Nothing between that call
and the re-dispatch writes `regs.instruction_pc`: the generated RTE handler returns
immediately for `$A` and `$B` frames, and the inner loop assigns only
`regs.opcode`/`regs.irc` and clears `mmu030_idx`. The value is already the resumed
instruction's own PC, which is exactly what the "fix" would have restored.

Two compiler proofs, either sufficient on its own:

* adding `regs.instruction_pc = pc;` immediately after that `m68k_setpci(pc)` produces a
  **byte-identical** `cpummu30.cpp.o` — all 67 functions, `-O3`, no debug info;
* removing the re-sample from the continuation point changes exactly one function in
  `newcpu.cpp.o`, `m68k_run_mmu030`, by exactly the four instructions of the inlined
  `m68k_getpc()` and its store — 1276 → 1260 bytes, with no other symbol's size or
  content moved.

Both assignments were landed on the investigation branch (not published) and then
taken out again: one commit added the re-sample, another carried the RTE-side store,
and two corrective commits removed them.

Why the sibling's finding was real anyway — this is the part worth keeping. That port
states its provenance as this codebase's v5.6.0 core, i.e. **WinUAE 4.4.0**, and it
root-caused this defect on real Amiga Unix hardware under fork/exec load, at a constant
wild PC. Both can be true: that finding was made against the version of the port
that was compared here, and this note does not establish what in that code differs
from current source on this path. Against current source there is nothing to fix. The *Limits* section below flagged precisely
this risk — "every 'present' verdict is a reading of the current source, not of history"
— and A is the entry where it bit.

### B. The in-RTE retry access re-faults under the RTE's identity

`m68k_do_rte_mmu030` performs the faulted access *inside* the RTE
(`cpummu30.cpp:3058`-`3125`), after `m68k_setpci(pc)` at `3051`. If that access faults
again — the page is still not resident — the frame is rebuilt while `regs.opcode` and
`regs.irc` are still `0x4E73`: the inner loop assigned
`regs.opcode = regs.irc = mmu030_opcode` at `newcpu.cpp:6286` for the RTE's own
dispatch, and `m68k_do_rte_mmu030` never re-points them.

`regs.irc` is what the `$A` builder stacks in the opcode slot
(`newcpu_common.cpp:1588`), so an `$A` rebuild here records `RTE` as the faulting
instruction. Format `$B` rebuilds are unaffected — they stack `mmu030_opcode`, restored
from the frame a few lines earlier. The frame *PC* is not affected either, for the
reason §A turns on: `m68k_setpci(pc)` has already set `regs.instruction_pc` to the
frame's PC.

Fix shape: immediately after `m68k_setpci(pc)`, add
`regs.opcode = regs.irc = mmu030_opcode;`, guarded on `mmu030_opcode != -1` for the
prefetch-fault case where no opcode was ever in hand. `regs.irc` is the load-bearing
half; `regs.opcode` is assigned with it only to match what the run loop does. Not
applied to the `mmu030c` twin (`cpummu30.cpp:3320`): `regs.irc` is a live
prefetch-pipeline word on that path, so the same write there would trade one defect for
another.

> As shipped upstream in `135c94d`, the guarded write **is** in both variants —
> `cpummu30.cpp:3073` and `:3553` in the current worktree. The reservation above was
> ours and upstream did not share it; a reader following the line numbers will find
> the twin patched.

### C. FMOVEM continuation state is saved but never restored

The `$B` builder stashes `mmu030_fmovem_store[0..1]` in the last two access slots when
the live state says the faulting instruction was an FMOVEM (`newcpu_common.cpp:1521`) —
correct, the state is live at fault time. The reader guards the matching load on the
*global* `mmu030_state[1]` instead of the frame-local `mmu030_state_1` it read two
lines earlier (`cpummu30.cpp:2968`, and identically at `3416`):

```c
uae_u32 mmu030_state_1 = get_word_mmu030(a7 + 0x32);   /* 2961: the frame's value */
...
if (mmu030_state[1] & MMU030_STATEFLAG1_FMOVEM) {      /* 2968: the global's value */
```

The globals are zeroed at the top of every instruction (`newcpu.cpp:6254`), and the
instruction executing here is the guest's `RTE`, which sets no FMOVEM flag. The test is
therefore always false and `mmu030_fmovem_store[]` always restores as zero: a faulted
FMOVEM resumes with its register/address continuation state lost. One-word fix —
`mmu030_state_1`.

## Ranking these against the D245 signature

D245's signature is unusually restrictive: thousands of address-sized words holding
*wrong values* in a linker's output, the guest's own checkers pass, and nothing faults.
Silence is the discriminator, and it is what makes the ranking uncomfortable.

| rank | candidate | fit | reasoning |
|---|---|---|---|
| 1 | **C — FMOVEM restore** | silent, but narrow | The only confirmed defect whose failure mode is *wrong data with no exception*. Against it: the guest must execute an FMOVEM that faults, which on this workload means FP context save/restore, and a linker's address arithmetic is integer. Cheap to fix regardless |
| 2 | **B — in-RTE retry mis-attribution** | severe, but loud | Confirmed present, and reachable in a sibling under the same OS and the same workload class (fork/exec + stack growth). But the predicted failure mode is loud — a frame naming `RTE` as the faulting instruction, and (as A had it, before A was withdrawn) a user process resuming at a kernel address: SIGSEGV/SIGBUS, which the guest reports. D245 reports nothing. This cannot *be* D245 unless a benign landing exists |
| 3 | `mmu030_ad[]` overflow | silent if reachable | `newcpu_common.cpp:1511` writes `mmu030_ad[mmu030_idx_done]` and `1513` stacks `mmu030_idx_done + 1` longs, both unchecked: the bounds tests at `1504` and `cpummu30.cpp:3128` are inside `#if MMU030_DEBUG`, and `MMU030_DEBUG` is `0` (`cpummu030.h:4`). The array is 10 entries and is immediately followed by `ismoves030, islrmw030` (`cpummu30.cpp:80`-`81`) — flags that decide MOVES and locked-RMW semantics. An overflow would corrupt them silently. **Reachability is unproven**: no instruction has been shown to exceed nine tracked accesses before faulting |
| 4 | ordinal replay desync | silent if reachable | Replay is by access *ordinal*, not address (`cpummu030.h:284`). Any path where a resumed instruction issues a different sequence of accesses than its first attempt would feed a recorded value to the wrong operand. Nothing found that does this — the `CATCH` restores flags and undoes fixups, so the re-run should be deterministic — but it is the shape that would produce exactly D245's symptom |

The honest reading: **the CPU/MMU hypothesis is not confirmed by this comparison.** The
frame machinery here is the complete upstream implementation, not the stripped one the
sibling had to rebuild, and the defects the sibling found beyond upstream have a loud
signature that D245 lacks — one of them, A, turned out not to be here at all.
Candidates 3 and 4 fit the signature but have no demonstrated trigger.

## Limits of this comparison

Two, both worth knowing before trusting the table.

*Upstream history was not consulted.* This checkout is a shallow clone, so
`git log` over the MMU sources reaches back only a handful of commits and cannot
say when any of the code above arrived, or whether a later upstream release
changed it. Every "present" verdict is a reading of the current source, not of
history. There is one direct sign that this tree is ahead of the 4.4.0 baseline
the sibling names: `mmu_op30_pmove` already returns the tri-state `int`
(`cpummu30.cpp:337`) that upstream introduced *after* 4.4.0 to stop an MMU
configuration exception also raising an F-line. So "we are at 4.4.0" is a floor,
not a description, and defect A and B should be re-checked against current
upstream before being fixed here — an upstream fix, if one exists, is the better
thing to take.

> That warning was written before either was fixed, and it was right twice over.
> It was right about A, which the current source already handles (§A), and it was
> checked too late: A was landed as a fix first and withdrawn afterwards. And its
> "if one exists" is now settled — B and C were reported upstream and fixed there
> on 2026-07-26 (`e1fc1c7`, `135c94d`), so the better thing to take does exist and
> is what this branch carries. Read this paragraph as a standing instruction, not
> a caveat: the shallow clone is still shallow, and every "present" verdict above
> is still a reading of source rather than of history.

*Only the non-`cpu_compatible` path was audited in depth.* The bench does not set
`cpu_compatible`, so `m68k_do_rte_mmu030c` and the `*_mmu030c_state` accessors do
not execute here. Defect C was confirmed to exist in both variants
(`cpummu30.cpp:2968` and `3416`); A and B were traced only through the variant the
bench runs. A was afterwards shown to be no defect in either (§A); B's fix is
deliberately not applied to the `mmu030c` twin.

## The plan

Ordered so that the cheapest disconfirming evidence comes first.

1. **Instrument before fixing.** Add counters, behind the existing opt-in env-var
   pattern, for: entries into the inner retry loop; second-and-later faults within one
   instruction; in-RTE retry-access re-faults; `mmu030_idx_done` high-water mark; and
   FMOVEM faults. One capture run answers, for a few lines of code and no risk,
   whether any of these paths is taken during a D245 round at all. If the multi-fault
   counters read zero across a corrupting round, A and B are excluded as D245 causes
   (they remain worth fixing) and the high-water mark settles candidate 3.
2. **Fix C** — one word, `cpummu30.cpp:2968` and `3416`. No blast radius beyond
   faulted FMOVEM.
3. **Fix A and B** — a line in the inner loop, two in each RTE variant. Blast radius is
   confined to the multi-fault path, which by construction is unreachable unless an
   instruction faults twice; single-fault paging, by far the common case, is untouched.
   Both are correctness fixes on their own merits: a sibling proved the same defects
   crash real Amiga Unix under fork/exec load, which is a reason to land them whatever
   D245 turns out to be.
   *(As planned, not as it ended: A is not a defect here and was withdrawn — see §A.
   What actually stands is B's one guarded line in `m68k_do_rte_mmu030`.)*
4. **Re-measure with the D245 harness.** The bar is the existing one: at 8 MB the
   corruption rate is 28–85 % per round today; the fix must produce 0 across a run long
   enough that the upper bound of the binomial confidence interval sits below the
   observed floor. A null result here is informative, not a failure — it moves the
   remaining suspects to the linker's own computation and the guest's VM.
5. **Only then** consider hardening candidate 3 (compile the bounds checks in
   unconditionally, or make the overflow a hard stop rather than a silent write). Doing
   it earlier would mask the high-water-mark measurement from step 1.

## What was measured

Steps 1–4 were carried out on 2026-07-25. The counters are `AMIBERRY_D245_MMUSTATS`
(`src/d245_mmustats.cpp`); the workload is the standard D245 relink at 8 MB against
the golden build image.

### Phase 1 — counters on the unfixed code

One capture-mode run: `--batch 1`, disk capture on, the probe's own
`--stop-on-corrupt`. It stopped itself at round 4, the first corrupt one
(box `sum -r` 59670 against a reference 44396; first differing byte at
`0x1691a4`). Four rounds linked, 70,479 bus faults.

Per round, as deltas between counter dumps:

| round | verdict | faults | resumes | RTE replayed accesses | in-RTE re-faults (`rte_access_fault`, **B**) | re-faults in resume (`refault_in_resume`) |
|---|---|---|---|---|---|---|
| ref | — | 2,560 | 1,289 | 2,267 | 1 | 0 |
| 1 | clean | 14,080 | 4,270 | 12,992 | **695** | 1 |
| 2 | clean | 14,080 | 4,939 | 13,315 | 2 | 3 |
| 3 | clean | 18,176 | 5,381 | 16,960 | **1,333** | 1 |
| 4 | **corrupt** | 13,568 | 5,049 | 12,820 | 6 | 2 |

(The last column was headed "**A** re-faults" when this was written. It counts
multi-fault resumes, which are real; the defect A attributed to them is not — §A.)

Reading it defect by defect:

* **C — FMOVEM restore: never executes.** Every FMOVEM counter is zero, in every
  window and across the whole run, and stayed zero across a further ~1.65 M faults
  in phase 2. The frame builder never once had the FMOVEM flag live, so the
  broken restore is never reached. Whatever D245 is, it is not this. The rank-1
  placement above was wrong, and for the reason the entry itself flagged: a
  linker's address arithmetic is integer.
* **The multi-fault resume path: reachable, but rare and flat.** A resumed
  instruction faults again 9 times in 70,479 faults, 1/3/1/2 of them inside the
  four round windows and the other two between them. No relationship to the
  corrupt round. This is the population defect A claimed to mis-frame; the claim
  has since been withdrawn (§A) but the traffic measurement stands.
* **B — in-RTE retry access: very reachable, and it *anti*-correlates.** 2,037
  events, 3.1 % of replayed accesses — an upper bound on B's mis-attribution,
  since only the `$A` subset of the rebuilt frames stacks `regs.irc`. But they
  arrive in bursts, and the bursts land on the *clean* rounds: 695 and 1,333 in
  clean rounds 1 and 3, against 6 in the corrupt round. The two heaviest B rounds
  produced byte-perfect output.
* **Candidate 3 — `mmu030_ad[]` overflow: unreachable.** High-water marks are
  `mmu030_idx` 4 and `mmu030_idx_done` 3, against a bound of
  `MAX_MMU030_ACCESS` 9, in every run measured. No instruction on this workload
  comes close to the unchecked write. Step 5 is unnecessary.

Sanity of the instrumentation: `catch` equals `frame_a + frame_b` exactly
(70,479 = 40,574 + 29,905), and the RTEs that performed no replayed access
(70,478 − 65,646 = 4,832) match the prefetch-fault frame count (4,785) to within
47 — a prefetch fault has no data access to replay, so those are the same
population. The counters are counting what they claim to.

**Phase-1 verdict: the CPU/MMU-defect hypothesis is weakened, not supported.**
Of the three candidates, C never runs at all; the path A named runs at noise
level, and A itself later proved not to be a defect (§A); B runs hard and does so
most on the rounds that come out clean. The fourth suspect is out of reach by a
factor of two. Nothing here names a mechanism for D245.

### Phase 2 — the fixes, and the ablation

All three were fixed anyway, on their own merits (three commits on an
investigation branch, not published). Then a 40-round rate run of the fixed build, and — because the
existing pre-fix baselines were measured hours earlier in a different build
directory — a matched pre-fix control immediately afterwards: same arm, same
`.uae`, same golden, the same binary with only the three fix commits reverted.

One correction to what "the three fixes" means, established after this was run
and not changing any number in it: of the three commits reverted for the control,
A's was a no-op (§A) and C's never executes on this workload (phase 1). The
execution difference measured below is therefore the work of a *single* change —
B's `regs.irc` re-pointing — which makes this a cleaner single-variable ablation
than it was designed to be.

| run | corrupt / linked | rate |
|---|---|---|
| pre-fix, `control-8mb` 12:35 | 11 / 39 | 28 % |
| pre-fix, `control-8mb-b2b` 13:31 | 7 / 20 | 35 % |
| pre-fix, `rate-8mb` 13:47 | 9 / 20 | 45 % |
| **pre-fix, matched control 19:36** | **23 / 39** | **59 %** |
| **post-fix 19:02** | **22 / 40** | **55 %** |

**The rate does not move**: 59 % → 55 %, z = −0.36. (The matched control also
shows how wide this workload's run-to-run spread is — 28 % to 59 % pre-fix — and
is the reason not to read the post-fix 55 % against the midday 28 %.)

What makes this a real ablation rather than a change that did nothing: the fix
**did** measurably alter execution. Between the matched pair, total bus faults
rose 21 % (749,379 → 903,902) and the share of in-RTE replayed accesses that
fault again rose from 20.4 % to 34.9 %, while resumptions stayed level (247,118
→ 245,956). That is the expected shape — with the frame correctly attributed the
guest re-attempts the same access instead of being sent elsewhere, so genuine
multi-fault sequences now run to completion. The emulator's paging behaviour
changed substantially and the corruption rate did not follow it.

(All four figures are the `exit` row of each run's `mmustats.csv`. An earlier
draft quoted the control's last periodic `tick` row instead — 748,544 faults and
246,919 resumptions — which undercounts the tail of the run. The percentages are
unaffected.)

It is also worth recording plainly, because it contradicts the "loud" prediction
in the ranking above: across those 39 rounds the unfixed build took **142,365**
in-RTE re-faults — that is `rte_access_fault`, *every* replayed access that
faulted again — and the guest still linked 16 of the 39 rounds byte-perfectly,
with no fault reported.

That count is an **upper bound on the mis-attribution, not a measurement of it**.
Only a rebuilt format-`$A` frame stacks `regs.irc` and so only that subset can
name `RTE` as the faulting instruction; `$B` rebuilds stack `mmu030_opcode` and
are correct either way. The counters are not broken down by frame format, so the
`$A` share of those 142,365 is uncounted. For scale, `$A` frames were 40,574 of
the 70,479 frames built in the phase-1 run.

Whatever that subset is, this guest absorbs it benignly at very high rates.
Loudness was the reason A and B were ranked below C; the ranking was wrong about
that too, and with A withdrawn the conclusion is simply that B is not D245.

### Where that leaves D245

All four candidates this comparison raised are now excluded as D245's mechanism:
A is not a defect in this tree at all, C never runs, candidate 3 is unreachable,
and B survives a direct ablation with the rate unchanged. Candidate 4 — ordinal
replay desync — remains undemonstrated; nothing found so far issues a different
access sequence on re-run, and the resumption counters give no hint of one.

Two of the three fixes stay: B's `regs.irc` re-pointing, which the sibling port
hit on real Amiga Unix hardware (a user `clr.b` recorded in the frame as
`0x4E73`), and C's one-word FMOVEM restore. Both are correct and cost nothing on
the common single-fault path. A's was withdrawn — there was nothing there to fix.
None of them is the answer to this question. The remaining suspects are the ones
the plan named for a null result: the linker's own computation and the guest's
VM.

## Addendum: the descriptor M bit, audited and cleared

The obvious next MMU suspect after the fault-resume paths is the descriptor
**M (modified) bit** — if any write path let a store succeed without M reaching
guest memory, the guest's VM would steal the page believing it clean and a later
fault would reload stale content. That is a silent, pressure-dependent,
emulation-only failure, which is the profile D245 has.

It was audited path by path and it is clean; the table is in
`d245-damage-shape.md`. The load-bearing case — a page read first, then written —
is handled correctly at `cpummu30.cpp:2079`-`2088`: an ATC entry whose
`physical.modified` is false is *invalidated* on a write lookup, forcing
`mmu030_table_search(..., write=true)`, which sets `DESCR_M` and writes the
descriptor back (`:1503`-`1517`) before the store happens. The split
`atc_data_cache_read` / `atc_data_cache_write` fast caches keep that guarantee
intact. Two genuine latent defects turned up (`mmu030_translate` re-walking with
`write=false`, and a root pointer that is itself a page descriptor skipping the
whole U/M/status block) — both end in an out-of-bounds `atc[-1]`, and neither is
reachable from the current callers or from a demand-paging guest's table shape.

That audit was prompted by, and is superseded in importance by, a measurement on
the existing captures: the D245 damage is not wrong values but **byte-exact
copies of content displaced from earlier in the same file**, with displacements
that are never a multiple of the guest's page size and that hold constant across
page boundaries. No page-granular mechanism — lost dirty page, wrong swap slot,
stale frame, mis-translated ATC entry — can produce that. See
`d245-damage-shape.md`; it also names the next place to look, which is the
address-register fixup in the fault path (`cpu_restore_fixup`) rather than
translation.
