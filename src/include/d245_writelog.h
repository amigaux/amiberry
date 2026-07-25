/*
 * Opt-in emulated-disk I/O capture ("D245 write log").
 *
 * Diagnostic instrumentation for chasing a corruption that appears in files a
 * guest writes to an emulated hard disk.  It records, host-side, every block
 * transfer the emulator performs against a hardfile backing store, with enough
 * fidelity to reconstruct byte-for-byte what the backing file should contain
 * after a run - and therefore to decide whether a corrupt on-disk result was
 * already present in the bytes the guest handed us, or was introduced by the
 * emulator's own disk path.
 *
 * OFF BY DEFAULT AND FREE WHEN OFF.  Nothing happens unless the environment
 * variable AMIBERRY_D245_LOG is set; with it unset every entry point below
 * returns after a single load-and-branch and no emulator behaviour, timing or
 * output changes.  See docs/d245-writelog.md for the record format, the
 * environment variables and the host-side analyser.
 */

#ifndef AMIBERRY_D245_WRITELOG_H
#define AMIBERRY_D245_WRITELOG_H

struct hardfiledata;

/* True once AMIBERRY_D245_LOG has been seen and a segment file is open.
 * Cheap enough to call on every block transfer. */
bool d245_log_enabled(void);

/* A block write about to be handed to the backing store.  `offset` is the
 * hardfile-relative byte offset as seen by hdf_write() (the analyser subtracts
 * the unit's virtual_size, which is recorded with the unit).  `ret` is the
 * value hdf_write() is about to return, so short writes are visible. */
void d245_log_hdf_write(struct hardfiledata *hfd, const void *buffer,
                        uae_u64 offset, int len, int ret);

/* A block read that was just satisfied from the backing store.  Payload is a
 * hash by default and the full bytes when AMIBERRY_D245_LOG_READS=full. */
void d245_log_hdf_read(struct hardfiledata *hfd, const void *buffer,
                       uae_u64 offset, int len, int ret);

/* One contiguous DMA gather/scatter segment: `len` bytes moved between guest
 * address `addr` and offset `bufoff` of the controller's SCSI buffer.
 * dir > 0 = guest memory to device (a write), dir < 0 = device to guest. */
void d245_log_dma_segment(uae_u32 addr, uae_u32 bufoff, uae_u32 len, int dir);

/* Free-text marker record, for correlating the log with host-side events. */
void d245_log_mark(const char *text);

#endif /* AMIBERRY_D245_WRITELOG_H */
