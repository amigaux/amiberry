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

	D245M_COUNT
};

extern int d245_mmu_on;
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

#define D245_MMU_COUNT(ev) do { if (d245_mmu_on) d245_mmu_ctr[ev]++; } while (0)

#endif /* AMIBERRY_D245_MMUSTATS_H */
