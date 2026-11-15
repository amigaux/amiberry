/*
 * Bus error regions - see buserror_region.h and docs/buserror-region.md.
 *
 * The emulator completes an access to unassigned Zorro III space (reads give
 * 0) and has no way to make an access inside a board's own decode fail, so a
 * guest's handling of a real bus error cannot be shown in emulation. This
 * option names physical ranges whose CPU data accesses end in a bus error.
 *
 * Where the check sits. A bus error on these CPUs is reported with the
 * LOGICAL address of the access, and the guest's mapping of it stays valid
 * (PTEST reports a resident page); only the bus cycle fails. So the check runs
 * in the MMU cores' data accessors, after translation, where both addresses
 * are known, and raises the same exception the cores raise for a page fault
 * on that access, built from the logical address: on the 68030 through
 * mmu030_page_fault() (format $A/$B frame, SSW with DF, RW, SIZE, FC, RM), on
 * the 68040 through mmu_bus_error() without the ATC bit (format 7 frame), on
 * the 68060 with FSLW RE or WE (format 4 frame).
 *
 * Off by default. The accessors test buserror_regions_active before calling
 * here: one load and a not-taken branch per data access when no region is set.
 */

#include "sysconfig.h"
#include "sysdeps.h"

#include "options.h"
#include "memory.h"
#include "newcpu.h"
#include "cpummu.h"
#include "cpummu030.h"
#include "buserror_region.h"

#include <cstdlib>

int buserror_regions_active = 0;

static struct buserror_region_pref live[BUSERROR_REGION_MAX];
static uae_u64 hits[BUSERROR_REGION_MAX];
static int log_left;

#define BUSERROR_REGION_LOG_LINES 32

static int region_hit(uaecptr paddr, int bytes)
{
	const uae_u64 a = paddr;
	for (int i = 0; i < buserror_regions_active; i++) {
		const uae_u64 s = live[i].start;
		if (a < s + live[i].len && a + bytes > s)
			return i;
	}
	return -1;
}

static void note_hit(int n, uaecptr laddr, uaecptr paddr, int bytes, bool write)
{
	hits[n]++;
	if (log_left > 0) {
		log_left--;
		write_log(_T("buserror_region %d: %s.%c logical %08x physical %08x PC=%08x (%llu)\n"),
			n, write ? _T("write") : _T("read"), bytes == 1 ? 'B' : (bytes == 2 ? 'W' : 'L'),
			laddr, paddr, M68K_GETPC, static_cast<unsigned long long>(hits[n]));
	}
}

void buserror_region_mmu030(uaecptr laddr, uaecptr paddr, int bytes, bool read, int flags, uae_u32 fc)
{
	// Program space (instruction stream, FC 2/6) is not faulted, nor CPU
	// space (FC 7: interrupt acknowledge, coprocessor), which is not memory.
	if ((fc & 3) == 2 || fc == 7)
		return;
	const int n = region_hit(paddr, bytes);
	if (n < 0)
		return;
	note_hit(n, laddr, paddr, bytes, !read);
	mmu030_page_fault(laddr, read, flags, fc);
}

void buserror_region_mmu040(uaecptr laddr, uaecptr paddr, int bytes, bool write, uae_u32 val, int size, uae_u32 fc)
{
	const int n = region_hit(paddr, bytes);
	if (n < 0)
		return;
	note_hit(n, laddr, paddr, bytes, write);
	// 68040: no SSW ATC bit (not an MMU fault). 68060: FSLW RE/WE, bus error
	// on read/write; mmu_bus_error() ignores the status word on the 68040.
	mmu_bus_error(laddr, val, fc, write, size, write ? MMU_FSLW_WE : MMU_FSLW_RE, true);
}

static bool parse_u32(const TCHAR *s, const TCHAR **end, uae_u64 *v)
{
	while (*s == ' ' || *s == '\t')
		s++;
	int base = 10;
	if (s[0] == '$') {
		base = 16;
		s++;
	} else if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
		base = 16;
		s += 2;
	}
	if (!((*s >= '0' && *s <= '9') || (base == 16 && ((*s >= 'a' && *s <= 'f') || (*s >= 'A' && *s <= 'F')))))
		return false;
	TCHAR *e;
	const unsigned long long x = strtoull(s, &e, base);
	if (x > 0xffffffffULL)
		return false;
	while (*e == ' ' || *e == '\t')
		e++;
	*end = e;
	*v = x;
	return true;
}

bool buserror_region_parse(const TCHAR *s, struct buserror_region_pref *r)
{
	uae_u64 start, len;
	const TCHAR *p;
	if (!parse_u32(s, &p, &start) || *p != ',')
		return false;
	if (!parse_u32(p + 1, &p, &len) || *p != 0)
		return false;
	if (len == 0 || start + len > 0x100000000ULL)
		return false;
	r->start = static_cast<uae_u32>(start);
	r->len = static_cast<uae_u32>(len);
	return true;
}

int buserror_region_pref_add(struct uae_prefs *p, const struct buserror_region_pref *r)
{
	for (int i = 0; i < p->buserror_region_num; i++) {
		if (p->buserror_regions[i].start == r->start && p->buserror_regions[i].len == r->len)
			return 0;
	}
	if (p->buserror_region_num >= BUSERROR_REGION_MAX)
		return -1;
	p->buserror_regions[p->buserror_region_num++] = *r;
	return 1;
}

bool buserror_region_pref_remove(struct uae_prefs *p, const struct buserror_region_pref *r)
{
	for (int i = 0; i < p->buserror_region_num; i++) {
		if (p->buserror_regions[i].start == r->start && p->buserror_regions[i].len == r->len) {
			for (int j = i + 1; j < p->buserror_region_num; j++)
				p->buserror_regions[j - 1] = p->buserror_regions[j];
			p->buserror_region_num--;
			return true;
		}
	}
	return false;
}

void buserror_region_apply(const struct uae_prefs *p)
{
	int num = p->buserror_region_num;
	if (num < 0)
		num = 0;
	if (num > BUSERROR_REGION_MAX)
		num = BUSERROR_REGION_MAX;
	bool same = num == buserror_regions_active;
	for (int i = 0; same && i < num; i++) {
		same = live[i].start == p->buserror_regions[i].start && live[i].len == p->buserror_regions[i].len;
	}
	if (same)
		return;

	struct buserror_region_pref nlive[BUSERROR_REGION_MAX];
	uae_u64 nhits[BUSERROR_REGION_MAX];
	for (int i = 0; i < num; i++) {
		nlive[i] = p->buserror_regions[i];
		nhits[i] = 0;
		for (int j = 0; j < buserror_regions_active; j++) {
			if (live[j].start == nlive[i].start && live[j].len == nlive[i].len)
				nhits[i] = hits[j];
		}
	}
	for (int i = 0; i < num; i++) {
		live[i] = nlive[i];
		hits[i] = nhits[i];
	}
	buserror_regions_active = num;
	log_left = BUSERROR_REGION_LOG_LINES;

	if (!num) {
		write_log(_T("buserror_region: none\n"));
		return;
	}
	for (int i = 0; i < num; i++) {
		write_log(_T("buserror_region %d: %08x-%08x\n"), i, live[i].start,
			static_cast<uae_u32>(live[i].start + (live[i].len - 1)));
	}
	if (!p->mmu_model) {
		write_log(_T("buserror_region: no effect without an MMU CPU core (mmu_model 68030, 68040 or 68060)\n"));
	}
}

uae_u64 buserror_region_hits(int n)
{
	if (n < 0 || n >= buserror_regions_active)
		return 0;
	return hits[n];
}

void buserror_region_reset_hits(void)
{
	for (int i = 0; i < BUSERROR_REGION_MAX; i++)
		hits[i] = 0;
	log_left = BUSERROR_REGION_LOG_LINES;
}

void buserror_region_format(const struct buserror_region_pref *r, TCHAR *out, int outlen)
{
	_sntprintf(out, outlen, _T("0x%08x,0x%x"), r->start, r->len);
}
