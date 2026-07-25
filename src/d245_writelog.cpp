/*
 * Opt-in emulated-disk I/O capture ("D245 write log") - see d245_writelog.h
 * for what it is for, and docs/d245-writelog.md for the format and the
 * host-side analyser.
 *
 * Why this exists.  A guest that relinks a large binary onto an emulated hard
 * disk can end up with a corrupt file on disk while every guest-side check
 * passes.  Two very different explanations fit that observation - the guest
 * produced bad bytes, or the emulator mis-stored good ones - and no amount of
 * guest-side evidence separates them, because the guest can only read the disk
 * back through the same emulated path.  Capturing the block transfers host-side
 * does separate them: replaying the capture onto the pre-run image must
 * reproduce the post-run image exactly, and the payload of the writes that
 * covered the damaged region says whether the damage was already there.
 *
 * Design constraints, in priority order:
 *
 *   1. Zero effect when off.  Every entry point begins with one load of a
 *      global flag.  No allocation, no syscall, no timing change.
 *   2. Loss-tolerant when on.  Records are appended to a buffered stream that
 *      is flushed at least every couple of seconds, so a hard kill of the
 *      emulator costs at most the last moments of the run.
 *   3. Uniform, self-describing records.  One 56-byte fixed part for every
 *      record type plus an optional payload, so a partial trailing record is
 *      trivially detectable and the analyser needs no schema negotiation.
 *
 * Capture is deliberately taken at hdf_write(), the single funnel every
 * hardfile controller reaches: it records what the emulator was *told* to put
 * on the disk. Everything downstream of that (offset arithmetic, the backing
 * file's own writes) is then checked by replay against the resulting image,
 * and everything upstream is what the analysis is trying to attribute.
 */

#include "sysconfig.h"
#include "sysdeps.h"

#include "options.h"
#include "filesys.h"
#include "d245_writelog.h"

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#define D245_MAGIC "D245WLOG"
#define D245_FORMAT_VERSION 1

/* record types */
#define D245_REC_UNIT   'U'
#define D245_REC_WRITE  'W'
#define D245_REC_READ   'R'
#define D245_REC_DMA    'D'
#define D245_REC_MARK   'M'

/* record flags */
#define D245_F_PAYLOAD_DATA 0x01  /* payload is the transferred bytes */
#define D245_F_PAYLOAD_HASH 0x02  /* payload is an 8-byte FNV-1a-64 of them */

namespace {

struct d245_record {
	uae_u8  type;
	uae_u8  flags;
	uae_u16 reserved;
	uae_u32 payload_len;
	uae_u64 seq;
	uae_u64 t_us;
	uae_u64 a, b, c, d;
};
static_assert(sizeof(struct d245_record) == 56, "d245 record must stay 56 bytes");

enum read_mode { READS_OFF = 0, READS_HASH = 1, READS_FULL = 2 };

struct d245_state {
	bool active = false;
	bool failed = false;
	std::string prefix;
	std::string unit_filter;
	read_mode reads = READS_OFF;
	bool dma = false;
	uae_u64 segment_max = 1024ull * 1024 * 1024;
	int buffer_size = 4 * 1024 * 1024;

	FILE *fh = nullptr;
	std::vector<char> iobuf;
	unsigned segment = 0;
	uae_u64 segment_bytes = 0;
	uae_u64 seq = 0;
	std::chrono::steady_clock::time_point t0;
	std::chrono::steady_clock::time_point last_flush;

	std::vector<const void *> units;   /* index = unit id, value = the hfd */
	std::mutex lock;
};

d245_state g;
int g_init_done = 0;   /* 0 = not yet looked at the environment */

uae_u64 now_us(void)
{
	return (uae_u64)std::chrono::duration_cast<std::chrono::microseconds>(
		std::chrono::steady_clock::now() - g.t0).count();
}

uae_u64 fnv1a64(const void *p, size_t len)
{
	const uae_u8 *b = (const uae_u8 *)p;
	uae_u64 h = 1469598103934665603ull;
	for (size_t i = 0; i < len; i++) {
		h ^= b[i];
		h *= 1099511628211ull;
	}
	return h;
}

/* Open segment `g.segment`.  Caller holds the lock. */
bool open_segment(void)
{
	char path[MAX_DPATH];
	snprintf(path, sizeof path, "%s.%06u.d245w", g.prefix.c_str(), g.segment);
	g.fh = fopen(path, "wb");
	if (!g.fh) {
		write_log(_T("d245: cannot open write log '%s' - capture disabled\n"), path);
		g.failed = true;
		g.active = false;
		return false;
	}
	if (g.iobuf.size() != (size_t)g.buffer_size)
		g.iobuf.resize((size_t)g.buffer_size);
	setvbuf(g.fh, g.iobuf.data(), _IOFBF, g.iobuf.size());

	/* Segment header: magic, version, header length, segment index, pid, and
	 * both clocks, so segments can be ordered and tied to host-side events. */
	uae_u8 hdr[48];
	memset(hdr, 0, sizeof hdr);
	memcpy(hdr, D245_MAGIC, 8);
	uae_u32 v = D245_FORMAT_VERSION;      memcpy(hdr + 8, &v, 4);
	uae_u32 hl = (uae_u32)sizeof hdr;     memcpy(hdr + 12, &hl, 4);
	uae_u32 sg = g.segment;               memcpy(hdr + 16, &sg, 4);
	uae_u32 pid = (uae_u32)getpid();      memcpy(hdr + 20, &pid, 4);
	uae_u64 wall = (uae_u64)std::chrono::duration_cast<std::chrono::microseconds>(
		std::chrono::system_clock::now().time_since_epoch()).count();
	memcpy(hdr + 24, &wall, 8);
	uae_u64 mono = now_us();              memcpy(hdr + 32, &mono, 8);
	fwrite(hdr, 1, sizeof hdr, g.fh);
	g.segment_bytes = sizeof hdr;
	write_log(_T("d245: capturing to %s\n"), path);
	return true;
}

void close_segment(void)
{
	if (g.fh) {
		fflush(g.fh);
		fclose(g.fh);
		g.fh = nullptr;
	}
}

void at_exit_flush(void)
{
	std::lock_guard<std::mutex> guard(g.lock);
	if (g.active)
		close_segment();
	g.active = false;
}

/* Read the environment once.  Caller holds the lock. */
void init_locked(void)
{
	g_init_done = 1;
	const char *prefix = getenv("AMIBERRY_D245_LOG");
	if (!prefix || !*prefix)
		return;

	g.t0 = std::chrono::steady_clock::now();
	g.last_flush = g.t0;
	g.prefix = prefix;

	const char *f = getenv("AMIBERRY_D245_LOG_UNITS");
	if (f && *f)
		g.unit_filter = f;

	const char *r = getenv("AMIBERRY_D245_LOG_READS");
	if (r && *r) {
		if (!strcmp(r, "full"))
			g.reads = READS_FULL;
		else if (!strcmp(r, "0") || !strcmp(r, "off"))
			g.reads = READS_OFF;
		else
			g.reads = READS_HASH;
	}
	const char *d = getenv("AMIBERRY_D245_LOG_DMA");
	g.dma = d && *d && strcmp(d, "0");

	const char *segmb = getenv("AMIBERRY_D245_LOG_SEGMB");
	if (segmb && *segmb) {
		long long v = atoll(segmb);
		if (v > 0)
			g.segment_max = (uae_u64)v * 1024 * 1024;
	}
	const char *bufkb = getenv("AMIBERRY_D245_LOG_BUFKB");
	if (bufkb && *bufkb) {
		long v = atol(bufkb);
		if (v >= 64 && v <= 262144)
			g.buffer_size = (int)v * 1024;
	}

	g.active = true;
	if (!open_segment())
		return;
	atexit(at_exit_flush);
	write_log(_T("d245: reads=%d dma=%d segment=%lluMB filter='%s'\n"),
		(int)g.reads, g.dma ? 1 : 0,
		(unsigned long long)(g.segment_max / (1024 * 1024)), g.unit_filter.c_str());
}

/* Append one record.  Caller holds the lock and has checked g.active. */
void emit(uae_u8 type, uae_u8 flags, uae_u64 a, uae_u64 b, uae_u64 c, uae_u64 d,
	  const void *payload, uae_u32 payload_len)
{
	if (!g.fh)
		return;
	struct d245_record rec;
	memset(&rec, 0, sizeof rec);
	rec.type = type;
	rec.flags = flags;
	rec.payload_len = payload_len;
	rec.seq = g.seq++;
	rec.t_us = now_us();
	rec.a = a; rec.b = b; rec.c = c; rec.d = d;
	fwrite(&rec, 1, sizeof rec, g.fh);
	if (payload && payload_len)
		fwrite(payload, 1, payload_len, g.fh);
	g.segment_bytes += sizeof rec + payload_len;

	/* Bound data loss if the emulator is killed rather than exiting: the
	 * clock is already in hand for the record stamp, so this is free. */
	std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now();
	if (now - g.last_flush > std::chrono::seconds(2)) {
		fflush(g.fh);
		g.last_flush = now;
	}
	if (g.segment_bytes >= g.segment_max) {
		close_segment();
		g.segment++;
		open_segment();
	}
}

/* Unit id for `hfd`, emitting its descriptor record the first time it is seen.
 * Returns -1 if the unit is excluded by AMIBERRY_D245_LOG_UNITS.
 * Caller holds the lock. */
int unit_id(struct hardfiledata *hfd)
{
	for (size_t i = 0; i < g.units.size(); i++) {
		if (g.units[i] == (const void *)hfd)
			return (int)i;
	}
	const char *path = hfd->ci.rootdir;
	if (!g.unit_filter.empty() && (!path || !strstr(path, g.unit_filter.c_str())))
		return -1;
	g.units.push_back((const void *)hfd);
	int id = (int)g.units.size() - 1;
	emit(D245_REC_UNIT, 0, (uae_u64)id, hfd->virtual_size, hfd->physsize,
	     (uae_u64)hfd->ci.blocksize, path, (uae_u32)(path ? strlen(path) : 0));
	return id;
}

} /* namespace */

bool d245_log_enabled(void)
{
	if (!g_init_done) {
		std::lock_guard<std::mutex> guard(g.lock);
		if (!g_init_done)
			init_locked();
	}
	return g.active;
}

void d245_log_hdf_write(struct hardfiledata *hfd, const void *buffer,
			uae_u64 offset, int len, int ret)
{
	if (!d245_log_enabled() || len <= 0)
		return;
	std::lock_guard<std::mutex> guard(g.lock);
	if (!g.active)
		return;
	int id = unit_id(hfd);
	if (id < 0)
		return;
	emit(D245_REC_WRITE, D245_F_PAYLOAD_DATA, (uae_u64)id, offset,
	     (uae_u64)len, (uae_u64)(uae_s64)ret, buffer, (uae_u32)len);
}

void d245_log_hdf_read(struct hardfiledata *hfd, const void *buffer,
		       uae_u64 offset, int len, int ret)
{
	if (!d245_log_enabled() || len <= 0)
		return;
	std::lock_guard<std::mutex> guard(g.lock);
	if (!g.active || g.reads == READS_OFF)
		return;
	int id = unit_id(hfd);
	if (id < 0)
		return;
	if (g.reads == READS_FULL) {
		emit(D245_REC_READ, D245_F_PAYLOAD_DATA, (uae_u64)id, offset,
		     (uae_u64)len, (uae_u64)(uae_s64)ret, buffer, (uae_u32)len);
	} else {
		uae_u64 h = fnv1a64(buffer, (size_t)len);
		emit(D245_REC_READ, D245_F_PAYLOAD_HASH, (uae_u64)id, offset,
		     (uae_u64)len, (uae_u64)(uae_s64)ret, &h, (uae_u32)sizeof h);
	}
}

void d245_log_dma_segment(uae_u32 addr, uae_u32 bufoff, uae_u32 len, int dir)
{
	if (!d245_log_enabled() || !len)
		return;
	std::lock_guard<std::mutex> guard(g.lock);
	if (!g.active || !g.dma)
		return;
	emit(D245_REC_DMA, 0, (uae_u64)addr, (uae_u64)bufoff, (uae_u64)len,
	     (uae_u64)(uae_s64)dir, nullptr, 0);
}

void d245_log_mark(const char *text)
{
	if (!d245_log_enabled() || !text)
		return;
	std::lock_guard<std::mutex> guard(g.lock);
	if (!g.active)
		return;
	emit(D245_REC_MARK, 0, 0, 0, 0, 0, text, (uae_u32)strlen(text));
}
