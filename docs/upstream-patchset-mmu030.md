# 68030 MMU fault-resume: three more patches

Follow-up to the address-register fixup report, and to your fix for it.

That fix is validated here. 40 kernel relinks at 8 MB, all 40 byte-perfect,
against 23/39 and 22/40 corrupt on matched controls built from the same tree
with only that line removed. The counters agree from the other side: over
795,760 bus faults, `fixup_fault` and `fixup_rte` are both 101,423 — every
fixup undone exactly once — and no frame was built over a stale `wb3_status`.
Your spelling (`mmu030_state_2 &= 0x00ff;` next to the `>> 8`) and the one we
had been testing (masking at the `mmu030_state[2] = ` store) compile to
byte-identical objects.

The three below are what the same audit turned up beside it. **None of them is
the corruption.** We ablated the second one against the corruption rate before
your fix existed and the rate did not move — 59 % to 55 %, z = -0.36 — even
though the emulator's paging behaviour changed a lot (details in that section).
They are separate defects that the measurement exonerated as the cause, which
is why they are in a separate note.

**Base.** Diffs are against amiberry master `8c54198` (v8.2.2). amiberry
carries `cpummu30.cpp`, `newcpu.cpp` and `newcpu_common.cpp` unmodified from
WinUAE, so the line numbers are amiberry's but the code should be yours. Every
hunk is anchored on text that occurs once per function, and `diff -p` names the
function in the hunk header, which matters because two of these sites exist
twice — once in `m68k_do_rte_mmu030` and once in `m68k_do_rte_mmu030c`. All
three touch only `cpummu30.cpp` and none depends on the others; they can be
taken in any order or separately.

**How each was checked.** Each patch was compiled on its own against that base
with the project's flags (g++ 15.2, `-O3 -DNDEBUG -ffunction-sections`) and the
resulting object compared function by function against the unpatched object.
The blast-radius numbers below are measured that way, not asserted. No patch
introduces a new `-Wall -Wextra` warning.

**Where the numbers come from.** 68030 with 68030 MMU, `cpu_compatible=false`,
no JIT, no data cache, 8 MB Fast, running Amiga Unix (SVR4/68k) under demand
paging — repeated kernel relinks, which is the workload that made the
corruption reproducible. The counters quoted below are local opt-in
instrumentation and are not part of these patches. The profile matters: it
never executes any `*_mmu030c_*` path, so anything said about the
`cpu_compatible` variant is reading, not measurement.

---

## 1. The same fix in `m68k_do_rte_mmu030c`

**No evidence behind this one beyond symmetry — our profile never runs this
function, so we have never seen it misbehave.** The argument is only that the
code is the same code.

`m68k_do_rte_mmu030c` restores the same frame with the same two fields packed
into the word at `0x34`: it takes `regs.wb3_status` out of the high byte at
`cpummu30.cpp:3429` and then puts the whole word back into `mmu030_state[2]` at
:3495, exactly as the non-`c` variant did at :2981 / :3029. The frame builder
is shared — `Exception_build_stack_frame` writes `mmu030_state[2] |
(regs.wb3_status << 8)` for both — and the `c` variant performs the same
replayed access inside the RTE (:3540-3599), which is the step that lets a
second fault build a frame over the surviving field. `mmu030_state_2` has
exactly three uses in each function (the `get_word`, the `>> 8`, and the
store), so the mask is safe in the same way and in the same place.

We checked the object code of the build we validated your fix on: with your
hunk applied to `m68k_do_rte_mmu030` only, `m68k_do_rte_mmu030c` is
byte-identical to the unfixed build. Whatever the exposure of the
`cpu_compatible` path is, it is currently unchanged.

```diff
--- a/src/cpummu30.cpp
+++ b/src/cpummu30.cpp
@@ -3427,6 +3427,7 @@ void m68k_do_rte_mmu030c (uaecptr a7)
 
 		regs.wb2_status = v >> 8;
 		regs.wb3_status = mmu030_state_2 >> 8;
+		mmu030_state_2 &= 0x00ff;
 		mmu030fixupmod(regs.wb2_status, 1, -1);
 		mmu030fixupmod(regs.wb3_status, 1, -1);
 
```

Blast radius: 66 of the 67 functions in `cpummu30.cpp.o` are byte-identical.
`m68k_do_rte_mmu030c` stays 3451 bytes (one added instruction, absorbed into
alignment padding).

---

## 2. The replayed access inside the RTE is framed under the RTE's opcode

`m68k_do_rte_mmu030` performs the faulted access itself, at
`cpummu30.cpp:3053-3132`, after `m68k_setpci(pc)`. At that moment `regs.irc`
still holds `0x4E73`: the run loop set `regs.opcode = regs.irc = mmu030_opcode`
at `newcpu.cpp:6286` to dispatch the RTE, and this function never re-points
either — it does not touch `regs.irc`, `regs.opcode` or the prefetch at all.

If that replayed access faults again, the rebuilt frame is format `$A` whenever
the frame being resumed was format `$A`, because `mmu030_state[1]` was restored
from it and still carries `MMU030_STATEFLAG1_LASTWRITE`. The `$A` builder
stacks `regs.irc` in the opcode-storage longword at `0x14`
(`newcpu_common.cpp:1588`), so the guest is handed a frame that says `RTE` was
the faulting instruction. Format `$B` rebuilds are fine — they stack
`mmu030_opcode`, which this function restored from the frame a few lines
earlier.

Frequency: the path is heavily used, but we can only bound the harmful subset.
In a 70,479-fault run of the unfixed build there were 2,037 in-RTE re-faults,
3.1 % of the 65,646 replayed accesses; across a 39-round run of the same build
(749,379 faults) there were 142,365. It does not go away once the fixup bug is
fixed either — the validation run shows 170,331 over 795,760 faults. Those
counts are not broken down by frame format, and only the `$A` share
mis-attributes, so they are an upper bound and not a measurement of the defect
itself. For scale, `$A` frames were 40,574 of the 70,479 frames built in the
first run, and every one of them was resumed by an RTE (`rte_a` equals
`frame_a` exactly).

What this is not: we ran the ablation before your fix existed, on the workload
that was corrupting. Fixing this changed execution substantially — total bus
faults rose 21 % (749,379 to 903,902) and the share of replayed accesses that
fault again rose from 20.4 % to 34.9 %, with resumption counts flat, which is
the shape you would expect when the guest starts re-attempting the same access
instead of being sent elsewhere. The corruption rate did not follow: 59 % to 55
%, z = -0.36. And on the unfixed build the guest linked 16 of 39 rounds
byte-perfectly with no fault reported, so whatever it does with a frame naming
`RTE`, it very often absorbs it. This is a correctness fix, not a fix for
anything we can show going wrong.

```diff
--- a/src/cpummu30.cpp
+++ b/src/cpummu30.cpp
@@ -3050,6 +3050,10 @@ void m68k_do_rte_mmu030 (uaecptr a7)
 	}
 	m68k_setpci(pc);
 
+	// retried access below is the resumed instruction's, not this RTE's
+	if (mmu030_opcode != -1)
+		regs.opcode = regs.irc = mmu030_opcode;
+
 	if ((ssw & MMU030_SSW_DF) && (ssw & MMU030_SSW_RM)) {
 
 		// Locked-Read-Modify-Write restarts whole instruction.
```

`regs.irc` is the load-bearing half; `regs.opcode` is set with it only to match
what the run loop does, and can be dropped. The guard is for the prefetch-fault
case, where `mmu030_opcode` was restored as -1 and there is no opcode to name.

We deliberately did **not** apply this to `m68k_do_rte_mmu030c`. On that path
`regs.irc` is a live prefetch-pipeline word —
`fill_prefetch_030_ntx_continue()` runs just after `m68k_setpci(pc)` at
:3519-3533 and refills from the resumed instruction's PC — so the same write
looks either wrong or pointless there. That is a reading, not a measurement;
you would know.

Blast radius: 66 of 67 functions byte-identical, `m68k_do_rte_mmu030` 5281 ->
5297 bytes. The five added instructions are a load of `mmu030_opcode`, a
compare against -1, a branch, and two 16-bit stores.

---

## 3. The FMOVEM continuation restore is gated on the wrong variable

**This never executes on our workload.** Every FMOVEM counter reads zero across
1.65 M bus faults — no frame was ever built with the FMOVEM flag live, so the
broken restore is never reached. Inspection only: no reproduction, no observed
failure. It is here because it is provably dead as written, not because
anything went wrong.

The reader takes the frame's own state word into `mmu030_state_1` at
`cpummu30.cpp:2961` and then gates the `mmu030_fmovem_store[]` load on the
**global** `mmu030_state[1]` at :2968. The globals are zeroed at the top of
every instruction (`newcpu.cpp:6254`) and the instruction executing at that
point is the guest's `RTE`, which sets no FMOVEM flag, so the test is always
false and both longwords restore as zero. The builder side is right — it gates
on the live global at fault time (`newcpu_common.cpp:1521`), when the state
does belong to the faulting instruction. Same line, same mistake, in the `c`
variant at :3416.

If it were reached, a faulted FMOVEM would resume having lost the register and
address it had got to, with no exception raised.

```diff
--- a/src/cpummu30.cpp
+++ b/src/cpummu30.cpp
@@ -2965,7 +2965,7 @@ void m68k_do_rte_mmu030 (uaecptr a7)
 
 		uae_u32 mmu030_fmovem_store_0 = 0;
 		uae_u32 mmu030_fmovem_store_1 = 0;
-		if (mmu030_state[1] & MMU030_STATEFLAG1_FMOVEM) {
+		if (mmu030_state_1 & MMU030_STATEFLAG1_FMOVEM) {
 			mmu030_fmovem_store_0 = get_long_mmu030(a7 + 0x5c - (7 + 1) * 4);
 			mmu030_fmovem_store_1 = get_long_mmu030(a7 + 0x5c - (8 + 1) * 4);
 		}
@@ -3413,7 +3413,7 @@ void m68k_do_rte_mmu030c (uaecptr a7)
 
 		uae_u32 mmu030_fmovem_store_0 = 0;
 		uae_u32 mmu030_fmovem_store_1 = 0;
-		if (mmu030_state[1] & MMU030_STATEFLAG1_FMOVEM) {
+		if (mmu030_state_1 & MMU030_STATEFLAG1_FMOVEM) {
 			mmu030_fmovem_store_0 = get_long_mmu030c(a7 + 0x5c - (7 + 1) * 4);
 			mmu030_fmovem_store_1 = get_long_mmu030c(a7 + 0x5c - (8 + 1) * 4);
 		}
```

Blast radius: 65 of 67 functions byte-identical. `m68k_do_rte_mmu030` stays
5281 bytes — the test now reads the stack slot it had already loaded instead of
reloading the global. `m68k_do_rte_mmu030c` drops from 3451 to 3424 bytes for
the same reason.

---

## Checked and withdrawn: the multi-fault frame PC

Included because we went looking for it on good grounds and it is not there,
and because the reason it is not there may be worth knowing.

`regs.instruction_pc` is sampled once per instruction, at the top of the mmu030
run loop's outer loop (`newcpu.cpp:6246`). The inner retry loop re-dispatches a
resumed instruction without re-sampling it, and the inner loop is reached only
through an RTE — so on the face of it a second fault in the same instruction
would build its frame from the PC of the guest's `RTE`, in the kernel's fault
handler, while carrying the faulting task's SR.

It does not, because `m68k_setpci()` assigns `regs.instruction_pc`
(`newcpu.h:513`), and `m68k_do_rte_mmu030` calls it with the frame's PC at
`cpummu30.cpp:3051` — before the replayed access and before it returns. Nothing
between there and the re-dispatch writes `regs.instruction_pc`: the generated
RTE handler returns immediately after `m68k_do_rte_mmu030` for frames `$A` and
`$B`, and the inner loop only re-assigns `regs.opcode`/`regs.irc` and clears
`mmu030_idx`. The compiler confirms it — adding `regs.instruction_pc = pc;`
right after that `m68k_setpci(pc)` produces a byte-identical object, all 67
functions.

What put us onto it: the defect is real, and was root-caused on real Amiga Unix
hardware under fork/exec load, in a 68030 PMMU emulator derived from the 4.4.0
core (a fork of the Z3660 accelerator firmware). So either their port had
dropped the `instruction_pc` assignment out of `m68k_setpci`, or it arrived
upstream after 4.4.0. Either way, current source is fine and we are not sending
a patch for it.

---

## Outcome: accepted upstream, 2026-07-26

All three landed the same day they were sent, in two upstream commits by
Dimitris Panokostas:

| here | upstream | where it sits now |
|---|---|---|
| 1 — frame-word aliasing in the `c` twin | `135c94d` | `cpummu30.cpp:3461`, `mmu030_state_2 &= 0x00ff;` (the non-`c` variant had already got it in `e1fc1c7`, `:2999`) |
| 2 — re-point `regs.opcode`/`regs.irc` at the resumed instruction | `135c94d` | `:3073` and `:3553`, both RTE variants, under the comment "Restore PC and current opcode to retried instruction" |
| 3 — gate the FMOVEM restore on the frame's state word | `135c94d` | `:2985` and `:3447`, both variants, `if (mmu030_state_1 & MMU030_STATEFLAG1_FMOVEM)` |

`e1fc1c7` ("68030 MMU MMU030_REG_FIXUP possible fix when bus error handler
exceptions are stacked") is the fix for the address-register fixup report this
note follows up on, written the way section 1 above predicted it would be —
masking next to the `>> 8` rather than at the `mmu030_state[2] =` store.

This fork therefore carries **no local 68030 MMU patch**. Everything the
campaign produced reached this tree through upstream, in `v8.3.0`'s history
(`110ab1b`), and the line numbers above are readings of the current worktree.
