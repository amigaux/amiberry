/*
 * Opt-in 68030 MMU fault-path counters.
 *
 * Diagnostic instrumentation for deciding whether the emulator's 68030
 * demand-paging machinery takes its known-suspect paths during a given guest
 * workload.  Three of those paths are audited defects (see
 * docs/d245-mmu030-comparison.md); the rest are context, so a count can be read
 * as a rate rather than a bare number.
 *
 * The point of counting before fixing: a defect that never executes cannot
 * explain a corruption, however real the defect is.  These counters answer
 * "was this path taken at all, and how often, while the corruption happened"
 * for the cost of one predictable branch per fault.
 *
 * OFF BY DEFAULT AND FREE WHEN OFF.  Nothing happens unless
 * AMIBERRY_D245_MMUSTATS names an output file; with it unset every call site
 * is a load of one int and a not-taken branch.  Counters are dumped
 * periodically with both a wall clock and a monotonic stamp so the series can
 * be lined up against a capture log or a harness round journal, and once more
 * at exit.
 *
 * A second, finer output is the EVENT LOG (AMIBERRY_D245_MMUEVENTS).  Counters
 * say how often a path ran; they cannot say what it did.  The address-register
 * fixup path is one where the value matters more than the frequency: it writes
 * a saved longword back into an address register on every fault resume, and a
 * saved value that belongs to an earlier point in a copy loop would rewind that
 * pointer by an arbitrary multiple of the operand size.  The event log records
 * the register, the value before, the value written and their difference, so a
 * rewind can be compared numerically against the displacement measured in the
 * damaged output (docs/d245-damage-shape.md).  It shares the counters' clock
 * and is likewise inert unless its own environment variable is set.
 */

#ifndef AMIBERRY_D245_MMUSTATS_H
#define AMIBERRY_D245_MMUSTATS_H

enum d245_mmu_counter {
	/* --- context: what the fault traffic looks like at all --- */
	D245M_CATCH,              /* faults caught by the mmu030 run loop        */
	D245M_FRAME_A,            /* format $A (short) bus-fault frames built    */
	D245M_FRAME_B,            /* format $B (long) bus-fault frames built     */
	D245M_FRAME_B_PREFETCH,   /* ...of those, instruction-prefetch faults    */
	D245M_FRAME_B_DATA,       /* ...of those, data faults (SSW DF set)       */
	D245M_RTE_A,              /* RTEs restoring a format $A frame            */
	D245M_RTE_B,              /* RTEs restoring a format $B frame            */

	/* --- defect A: multi-fault frame-PC attribution --- */
	D245M_RESUME,             /* inner-loop re-entries: an instruction
	                           * re-dispatched after being resumed by an RTE */
	D245M_REFAULT_IN_RESUME,  /* a fault taken during such a re-dispatch:
	                           * the exact path that frames a stale PC       */

	/* --- defect B: in-RTE retry access under the RTE's identity --- */
	D245M_RTE_ACCESS,         /* replayed accesses performed inside an RTE   */
	D245M_RTE_ACCESS_FAULT,   /* ...of those, ones that faulted again        */

	/* --- defect C: FMOVEM continuation restore --- */
	D245M_FMOVEM_BUILT,       /* $B frames built with the FMOVEM flag live,
	                           * i.e. carrying real continuation state       */
	D245M_FMOVEM_LOCAL_SET,   /* RTE $B restores where the FRAME's flag says
	                           * continuation state is present               */
	D245M_FMOVEM_GLOBAL_SET,  /* ...where the GLOBAL flag - the one the
	                           * restore is actually gated on - is set       */
	D245M_FMOVEM_LOST,        /* frame says present, global says no: the
	                           * restore silently writes zeros               */

	/* --- the address-register fixup path --- */
	D245M_FIXUP_FAULT,        /* fixup entries adjusted when a fault framed  */
	D245M_FIXUP_RTE,          /* ...and re-adjusted when its RTE resumed     */
	D245M_RESTORE,            /* entries written back by cpu_restore_fixup   */
	D245M_RESTORE_MOVED,      /* ...of those, ones that changed the register */
	D245M_RESTORE_FAR,        /* ...ones that moved it by more than one
	                           * operand (>4 bytes): a rewind, not a fixup   */
	D245M_FIXUP_LEAK,         /* fixup entries still live at instruction
	                           * entry - a leftover from an earlier
	                           * instruction, i.e. proven mis-attribution    */

	/* --- MOVEM, which is what a 68k bcopy is built from --- */
	D245M_MOVEM_FAULT,        /* bus-fault frames built mid-MOVEM            */
	D245M_MOVEM_FAULT_PI,     /* ...of those, with an (An)+ operand          */
	D245M_MOVEM_FAULT_PD,     /* ...with a -(An) operand                     */

	/* --- frame-field aliasing --- */
	D245M_WB3_STALE,          /* a frame built while mmu030_state[2] already
	                           * carried a previous wb3_status in its high
	                           * byte, which the builder ORs into            */

	D245M_COUNT
};

extern int d245_mmu_on;
extern int d245_mmu_ev_on;
extern uae_u64 d245_mmu_ctr[D245M_COUNT];

/* Set while an instruction resumed by an RTE is being re-dispatched, and while
 * m68k_do_rte_mmu030 is performing the replayed access, respectively.  A fault
 * is attributed to defect A or B by reading these in the run loop's CATCH. */
extern int d245_mmu_in_resume;
extern int d245_mmu_in_rte_access;

/* Read the environment.  Idempotent; called from the mmu030 run loop. */
void d245_mmu_stats_init(void);

/* A 68030 bus-fault frame is about to be built.  `format` is 0xa or 0xb.
 * Also samples the mmu030 access-index high-water marks and drives the
 * periodic dump. */
void d245_mmu_note_frame(int format, uae_u32 ssw);

/* A fault reached the run loop's CATCH; attribute it and clear the in-RTE
 * flag, which a longjmp out of the replayed access would otherwise leave set. */
void d245_mmu_note_catch(void);

/* Write one row of counters.  `reason` is recorded with it. */
void d245_mmu_dump(const char *reason);

/* cpu_restore_fixup() is about to write `after` into address register `reg`,
 * which currently holds `before`.  `slot` is the mmufixup index.  This is the
 * one place a saved pointer value re-enters the register file, so it is where
 * a stale save becomes a wrong pointer. */
void d245_mmu_note_restore(int slot, int reg, uae_u32 before, uae_u32 after);

/* mmu030fixupmod() adjusted address register `reg` by `adj`; `dir` is 0 for the
 * adjustment made while framing a fault and 1 for the one made while resuming
 * from it.  These should cancel exactly. */
void d245_mmu_note_fixupmod(int dir, int slot, int reg, int adj, uae_u32 before);

/* At least one mmufixup entry was live when an instruction started.  `resumed`
 * distinguishes a fresh dispatch from an RTE-resumed one.  Reads mmufixup[]
 * itself so the caller stays a bare predicate. */
void d245_mmu_note_leak(int resumed);

#define D245_MMU_COUNT(ev) do { if (d245_mmu_on) d245_mmu_ctr[ev]++; } while (0)

/* An instruction is starting; both fixup slots should be free.  Kept inline so
 * that the common case costs two loads and a not-taken branch - this one sits
 * on the per-instruction path, not the per-fault path. */
#define D245_MMU_ENTRY_CHECK(resumed) \
	do { \
		if (d245_mmu_on && (mmufixup[0].reg >= 0 || mmufixup[1].reg >= 0)) \
			d245_mmu_note_leak(resumed); \
	} while (0)

#endif /* AMIBERRY_D245_MMUSTATS_H */
