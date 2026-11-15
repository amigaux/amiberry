/*
 * Bus error regions: a test option that makes CPU data accesses inside chosen
 * physical address ranges end in a bus error, so a guest's bus-fault paths
 * can be exercised in emulation (a dead device page, a read of unassigned
 * space that the real machine bus-errors but the emulator would complete).
 *
 * Config: buserror_region=<start>,<len> (repeatable, up to
 * BUSERROR_REGION_MAX). At run time over the IPC socket: SET_CONFIG /
 * GET_CONFIG with buserror_region, buserror_region_add,
 * buserror_region_remove, buserror_region_clear and buserror_region_hits.
 * See docs/buserror-region.md.
 *
 * The check runs in the MMU CPU cores (mmu_model 68030, 68040, 68060) after
 * address translation, on the physical address of each data access, and the
 * bus error is raised with the logical address, as the CPU reports it.
 * OFF BY DEFAULT: with no region set every hooked access is a load of one int
 * and a not-taken branch.
 */

#ifndef AMIBERRY_BUSERROR_REGION_H
#define AMIBERRY_BUSERROR_REGION_H

/* BUSERROR_REGION_MAX and struct buserror_region_pref are in options.h */

/* number of live regions; 0 = the option is off */
extern int buserror_regions_active;

/* 68030 MMU core: laddr/paddr of an access of 'bytes' bytes; flags are the
 * MMU030_SSW_SIZE_x (and RM) bits the access would fault with; raises the bus
 * error when paddr hits a region, returns otherwise. */
extern void buserror_region_mmu030(uaecptr laddr, uaecptr paddr, int bytes, bool read, int flags, uae_u32 fc);
/* 68040/68060 MMU cores: size is the operand size (sz_byte/sz_word/sz_long)
 * the access faults with, fc its function code. */
extern void buserror_region_mmu040(uaecptr laddr, uaecptr paddr, int bytes, bool write, uae_u32 val, int size, uae_u32 fc);

/* parse "<start>,<len>" (0x/$ hex or decimal); false if malformed or the
 * range is empty or runs past 0xffffffff */
extern bool buserror_region_parse(const TCHAR *s, struct buserror_region_pref *r);
/* add a region to a prefs list: 1 added, 0 already there, -1 list full */
extern int buserror_region_pref_add(struct uae_prefs *p, const struct buserror_region_pref *r);
/* remove a region (exact start and len) from a prefs list; false if absent */
extern bool buserror_region_pref_remove(struct uae_prefs *p, const struct buserror_region_pref *r);
/* make the live table follow p; a region that stays keeps its counter */
extern void buserror_region_apply(const struct uae_prefs *p);
/* bus errors raised in live region n since it was set (or the last reset) */
extern uae_u64 buserror_region_hits(int n);
extern void buserror_region_reset_hits(void);
/* "0x<start>,0x<len>" for a region */
extern void buserror_region_format(const struct buserror_region_pref *r, TCHAR *out, int outlen);

#endif
