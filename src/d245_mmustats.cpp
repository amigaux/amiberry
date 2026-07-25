/*
 * Opt-in 68030 MMU fault-path counters - see d245_mmustats.h for what they are
 * for, and docs/d245-mmu030-comparison.md for the defects they are counting.
 *
 * Why this exists.  An audit of the emulator's 68030 demand-paging code found
 * three genuine defects, all of them on paths that only execute when a page
 * fault has to be resumed.  Whether any of them can explain a particular guest
 * corruption depends on something the source cannot say: whether the workload
 * takes those paths at all.  Counting is far cheaper than fixing and reasoning
 * backwards from an unchanged result, and an all-zero count is a real answer -
 * it excludes the defect as an explanation without excluding it as a defect.
 *
 * Design: one predictable branch per counted event, no allocation on the hot
 * path, and a text output that is a header plus one CSV row per dump, so the
 * series can be differenced per interval and lined up by wall clock against
 * whatever the host-side harness recorded.
 */

#include "sysconfig.h"
#include "sysdeps.h"

#include "options.h"
#include "memory.h"
#include "newcpu.h"
#include "cpummu030.h"
#include "d245_mmustats.h"

#include <chrono>
#include <cstdio>
#include <cstdlib>

int d245_mmu_on = 0;
uae_u64 d245_mmu_ctr[D245M_COUNT];
int d245_mmu_in_resume = 0;
int d245_mmu_in_rte_access = 0;

namespace {

const char *const ctr_name[D245M_COUNT] = {
	"catch",
	"frame_a",
	"frame_b",
	"frame_b_prefetch",
	"frame_b_data",
	"rte_a",
	"rte_b",
	"resume",
	"refault_in_resume",
	"rte_access",
	"rte_access_fault",
	"fmovem_built",
	"fmovem_local_set",
	"fmovem_global_set",
	"fmovem_lost",
};

bool init_done = false;
FILE *out = nullptr;
int idx_hw = -1;          /* high-water mark of mmu030_idx at fault time      */
int idx_done_hw = -1;     /* ...and of mmu030_idx_done: candidate-3 evidence  */
unsigned since_check = 0;
unsigned dump_secs = 5;
std::chrono::steady_clock::time_point t0, last_dump;

uae_u64 wall_us(void)
{
	return (uae_u64)std::chrono::duration_cast<std::chrono::microseconds>(
		std::chrono::system_clock::now().time_since_epoch()).count();
}

uae_u64 mono_us(void)
{
	return (uae_u64)std::chrono::duration_cast<std::chrono::microseconds>(
		std::chrono::steady_clock::now() - t0).count();
}

void dump_at_exit(void)
{
	d245_mmu_dump("exit");
	if (out) {
		fclose(out);
		out = nullptr;
	}
	d245_mmu_on = 0;
}

} /* namespace */

void d245_mmu_stats_init(void)
{
	if (init_done)
		return;
	init_done = true;

	const char *path = getenv("AMIBERRY_D245_MMUSTATS");
	if (!path || !*path)
		return;

	const char *secs = getenv("AMIBERRY_D245_MMUSTATS_SECS");
	if (secs && *secs) {
		long v = atol(secs);
		if (v >= 1 && v <= 3600)
			dump_secs = (unsigned)v;
	}

	out = fopen(path, "w");
	if (!out) {
		write_log(_T("d245: cannot open MMU stats file '%s' - counters disabled\n"), path);
		return;
	}

	t0 = std::chrono::steady_clock::now();
	last_dump = t0;

	fprintf(out, "#d245-mmustats v1 pid=%d interval_s=%u\n", (int)getpid(), dump_secs);
	fprintf(out, "#fields wall_us,mono_us,reason,idx_hw,idx_done_hw");
	for (int i = 0; i < D245M_COUNT; i++)
		fprintf(out, ",%s", ctr_name[i]);
	fprintf(out, "\n");
	fflush(out);

	d245_mmu_on = 1;
	atexit(dump_at_exit);
	write_log(_T("d245: 68030 MMU fault counters to %s every %us\n"), path, dump_secs);
	d245_mmu_dump("start");
}

void d245_mmu_dump(const char *reason)
{
	if (!out)
		return;
	fprintf(out, "%llu,%llu,%s,%d,%d",
		(unsigned long long)wall_us(), (unsigned long long)mono_us(),
		reason ? reason : "", idx_hw, idx_done_hw);
	for (int i = 0; i < D245M_COUNT; i++)
		fprintf(out, ",%llu", (unsigned long long)d245_mmu_ctr[i]);
	fprintf(out, "\n");
	fflush(out);
}

void d245_mmu_note_frame(int format, uae_u32 ssw)
{
	if (!d245_mmu_on)
		return;

	if (format == 0xa) {
		d245_mmu_ctr[D245M_FRAME_A]++;
	} else {
		d245_mmu_ctr[D245M_FRAME_B]++;
		/* mmu030_opcode == -1 is the run loop's "the fault happened while
		 * filling the prefetch, before any opcode was in hand" state - the
		 * same condition the frame builder turns into the ps bit-31
		 * sentinel. */
		if (mmu030_opcode == -1)
			d245_mmu_ctr[D245M_FRAME_B_PREFETCH]++;
		if (ssw & MMU030_SSW_DF)
			d245_mmu_ctr[D245M_FRAME_B_DATA]++;
		/* The store side of defect C: the frame really is carrying FMOVEM
		 * continuation state, so a restore that drops it loses something. */
		if (mmu030_state[1] & MMU030_STATEFLAG1_FMOVEM)
			d245_mmu_ctr[D245M_FMOVEM_BUILT]++;
	}

	/* Access-slot high-water marks.  mmu030_ad[] has MAX_MMU030_ACCESS entries
	 * and is written unchecked in the frame builder; if idx_done_hw stays well
	 * below the bound, the overflow candidate is unreachable on this workload. */
	if (mmu030_idx > idx_hw)
		idx_hw = mmu030_idx;
	if (mmu030_idx_done > idx_done_hw)
		idx_done_hw = mmu030_idx_done;

	/* Checking the clock on every fault would be its own perturbation; every
	 * 256th is still far finer than the dump interval. */
	if (++since_check >= 256) {
		since_check = 0;
		std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now();
		if (now - last_dump >= std::chrono::seconds(dump_secs)) {
			last_dump = now;
			d245_mmu_dump("tick");
		}
	}
}

void d245_mmu_note_catch(void)
{
	if (!d245_mmu_on)
		return;

	/* Counted independently rather than as an if/else: the two conditions can
	 * overlap (an RTE that was itself resumed after its frame read faulted),
	 * and each names the frame field the fault is about to mis-attribute. */
	d245_mmu_ctr[D245M_CATCH]++;
	if (d245_mmu_in_rte_access)
		d245_mmu_ctr[D245M_RTE_ACCESS_FAULT]++;
	if (d245_mmu_in_resume)
		d245_mmu_ctr[D245M_REFAULT_IN_RESUME]++;

	/* The fault left m68k_do_rte_mmu030 by longjmp, so nothing there will
	 * clear this. */
	d245_mmu_in_rte_access = 0;
}
