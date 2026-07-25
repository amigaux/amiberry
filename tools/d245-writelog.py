#!/usr/bin/env python3
"""d245-writelog.py -- read and analyse an Amiberry D245 disk-I/O capture.

The capture is produced by the opt-in instrumentation in src/d245_writelog.cpp
(enabled with AMIBERRY_D245_LOG=<prefix>); see docs/d245-writelog.md for the
record format and the environment variables.

What it is for.  A guest wrote a file to an emulated hard disk and the file came
out corrupt.  Two explanations fit -- the guest produced bad bytes, or the
emulator mis-stored good ones -- and guest-side evidence cannot separate them,
because the guest reads the disk back through the same emulated path.  The
capture can, via three questions this tool answers:

  verify   Replaying every logged write onto the pre-run image must reproduce
           the post-run image byte for byte.  If it does not, the emulator's
           backing-store path did something it was never told to do.
  match    Do the corrupt bytes appear in the payload of the writes?  If the
           emulator was handed the damage, the damage predates the disk path.
  region   What was written to a given disk range, in order?  A range that no
           write ever covered, yet whose on-disk content changed, is a third
           thing again.

Subcommands (all take the log prefix or explicit .d245w files):

  stats    record counts, byte totals, units seen, time span
  units    the unit descriptor records (backing path, sizes)
  verify   --before IMG --after IMG   replay-and-compare, report differing runs
  replay   --before IMG --out IMG     write the reconstructed image
  match    --file F [--block N]       find F's blocks in the write payloads
  region   --unit U --offset O --len L    every write overlapping a disk range
  marks    the free-text marker records, and any guest-written text payloads
           matching --grep (useful for recovering round boundaries from a run
           whose harness wrote a progress file to the same disk)

`verify` and `readcheck` rebuild a whole disk image to compare against.  That
scratch copy goes to $AMIBERRY_D245_SCRATCH, else the checkout's testdata/,
else $TMPDIR -- never beside an input image, because --before is routinely a
golden master in a shared store.  --out overrides the choice.

Exit 0 on success, 1 on a usage or data error.
"""
import argparse
import binascii
import glob
import hashlib
import os
import shutil
import struct
import sys
import tempfile

MAGIC = b"D245WLOG"
HDR_LEN = 48
REC_LEN = 56
BLK = 512

REC_UNIT = ord('U')
REC_WRITE = ord('W')
REC_READ = ord('R')
REC_DMA = ord('D')
REC_MARK = ord('M')
TYPE_NAME = {REC_UNIT: "unit", REC_WRITE: "write", REC_READ: "read",
             REC_DMA: "dma", REC_MARK: "mark"}

F_PAYLOAD_DATA = 0x01
F_PAYLOAD_HASH = 0x02


_FNV_C = r"""
#include <stdint.h>
uint64_t fnv1a64(const unsigned char *p, uint64_t n)
{
    uint64_t h = 1469598103934665603ULL;
    for (uint64_t i = 0; i < n; i++) { h ^= p[i]; h *= 1099511628211ULL; }
    return h;
}
"""
_fnv_impl = None


def fnv1a64(data):
    """FNV-1a 64 of `data`, matching the emulator's read-record hash.

    Read records carry a hash rather than the bytes, so a long run stays small.
    A pure-Python FNV is ~1 us/byte, which cannot check a multi-gigabyte
    capture, so a tiny C helper is compiled on first use and the slow path is
    kept only as a fallback (bounded by --max-bytes at the call sites).
    """
    global _fnv_impl
    if _fnv_impl is None:
        _fnv_impl = _build_fnv() or _fnv_python
    return _fnv_impl(data)


def _fnv_python(data):
    h = 1469598103934665603
    for b in data:
        h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def _build_fnv():
    import ctypes
    import subprocess
    try:
        d = tempfile.mkdtemp(prefix="d245fnv")
        csrc = os.path.join(d, "f.c")
        sopath = os.path.join(d, "f.so")
        with open(csrc, "w") as fh:
            fh.write(_FNV_C)
        cc = os.environ.get("CC", "cc")
        subprocess.run([cc, "-O2", "-shared", "-fPIC", "-o", sopath, csrc],
                       check=True, capture_output=True)
        lib = ctypes.CDLL(sopath)
        lib.fnv1a64.restype = ctypes.c_uint64
        lib.fnv1a64.argtypes = [ctypes.c_char_p, ctypes.c_uint64]

        def f(data):
            return lib.fnv1a64(data, len(data))
        return f
    except Exception as exc:
        sys.stderr.write("note: no C accelerator for the read hash (%s); "
                         "falling back to slow Python\n" % exc)
        return None


class Record(object):
    __slots__ = ("type", "flags", "seq", "t_us", "a", "b", "c", "d",
                 "payload", "segment", "pos")

    def __init__(self, type_, flags, seq, t_us, a, b, c, d, payload,
                 segment, pos):
        self.type = type_
        self.flags = flags
        self.seq = seq
        self.t_us = t_us
        self.a, self.b, self.c, self.d = a, b, c, d
        self.payload = payload
        self.segment = segment
        self.pos = pos

    # convenience accessors, named per record type
    @property
    def unit(self):
        return self.a

    @property
    def offset(self):
        return self.b

    @property
    def length(self):
        return self.c

    @property
    def ret(self):
        return self.d - (1 << 64) if self.d >= (1 << 63) else self.d


def segment_files(args_paths):
    """Expand a log prefix (or explicit files) into segment files, in order."""
    files = []
    for p in args_paths:
        if os.path.isfile(p) and p.endswith(".d245w"):
            files.append(p)
        else:
            files.extend(sorted(glob.glob(p + ".*.d245w")))
    if not files:
        sys.stderr.write("no .d245w segments found for: %s\n" % " ".join(args_paths))
        sys.exit(1)
    # segment index is in the name AND the header; the name is enough to order
    return sorted(set(files))


def read_log(paths, want_payload=True):
    """Yield Records across every segment, in write order.

    A truncated trailing record (the emulator was killed mid-flush) is dropped
    with a warning rather than treated as data -- the capture is still valid up
    to that point and silently accepting a short record would corrupt a replay.
    """
    for path in segment_files(paths):
        with open(path, "rb") as fh:
            hdr = fh.read(HDR_LEN)
            if len(hdr) < HDR_LEN or hdr[:8] != MAGIC:
                sys.stderr.write("%s: not a d245 write log\n" % path)
                sys.exit(1)
            version, hlen, seg, pid = struct.unpack_from("<IIII", hdr, 8)
            if version != 1:
                sys.stderr.write("%s: unsupported format version %d\n"
                                 % (path, version))
                sys.exit(1)
            if hlen != HDR_LEN:
                fh.seek(hlen)
            while True:
                pos = fh.tell()
                raw = fh.read(REC_LEN)
                if not raw:
                    break
                if len(raw) < REC_LEN:
                    sys.stderr.write("%s: truncated record header at %d "
                                     "(capture ends here)\n" % (path, pos))
                    break
                (type_, flags, _rsv, plen, sq, t_us, a, b, c,
                 d) = struct.unpack("<BBHIQQQQQQ", raw)
                if plen:
                    if want_payload:
                        payload = fh.read(plen)
                        if len(payload) < plen:
                            sys.stderr.write("%s: truncated payload at %d "
                                             "(capture ends here)\n"
                                             % (path, pos))
                            break
                    else:
                        payload = None
                        fh.seek(plen, os.SEEK_CUR)
                        if fh.tell() > os.fstat(fh.fileno()).st_size:
                            break
                else:
                    payload = b""
                yield Record(type_, flags, sq, t_us, a, b, c, d, payload,
                             seg, pos)


def unit_map(paths):
    """unit id -> dict(path, virtual_size, physsize, blocksize)."""
    units = {}
    for rec in read_log(paths):
        if rec.type == REC_UNIT:
            units[rec.a] = {
                "path": rec.payload.decode("utf-8", "replace"),
                "virtual_size": rec.b,
                "physsize": rec.c,
                "blocksize": rec.d,
            }
    return units


def pick_units(units, requested):
    """Unit ids to consider, as a set, plus the backing path they share.

    A unit id identifies one open of a backing file, not the file: the emulator
    re-opens its hardfiles across a reset, so a single run normally yields
    several ids for one image.  Everything downstream cares about the FILE, so
    selection is by path and all ids that share it are folded together.  Their
    records still carry a global sequence number, which is what orders a replay.
    """
    if requested is not None:
        if requested not in units:
            sys.stderr.write("no unit %d in this log\n" % requested)
            sys.exit(1)
        return {requested}, units[requested]["path"]
    paths = sorted({u["path"] for u in units.values()})
    if len(paths) != 1:
        sys.stderr.write("log holds %d distinct backing files; pass --unit "
                         "(see `units`):\n  %s\n" % (len(paths),
                                                     "\n  ".join(paths)))
        sys.exit(1)
    return set(units), paths[0]


# ------------------------------------------------------------------ scratch --
SCRATCH_ENV = "AMIBERRY_D245_SCRATCH"


def scratch_dir():
    """Where the disposable reconstructions of `verify`/`readcheck` are built.

    They are copies of a whole disk image, so this is hundreds of megabytes per
    run.  Resolution order:

      1. $AMIBERRY_D245_SCRATCH, created if missing -- the explicit answer for a
         host whose temp directory is a small tmpfs;
      2. the checkout's own testdata/ (gitignored), if this script is still
         sitting in its tools/ directory;
      3. the platform temp directory ($TMPDIR).

    What it must never be is a directory derived from an input image.  A
    `--before` image is typically a pristine golden master kept in a shared
    image store, and naming the scratch file after it -- as this tool used to --
    drops a ~1 GB file next to the master it was supposed to leave alone.
    """
    d = os.environ.get(SCRATCH_ENV)
    if not d:
        here = os.path.dirname(os.path.abspath(__file__))
        testdata = os.path.join(os.path.dirname(here), "testdata")
        d = testdata if os.path.isdir(testdata) else tempfile.gettempdir()
    return os.path.abspath(d)


def _same_dir(path_a, path_b):
    try:
        return os.path.samefile(path_a, path_b)
    except OSError:
        return os.path.normcase(path_a) == os.path.normcase(path_b)


def scratch_file(suffix, inputs, need_bytes=0):
    """Create an empty scratch file for a reconstruction, and return its path.

    mkstemp, so concurrent runs cannot collide and an existing file is never
    silently overwritten.  Refuses to sit in the directory of any input image
    even if pointed there, and refuses up front if the filesystem cannot hold
    the reconstruction -- running out of space mid-replay yields a diff full of
    phantom mismatches, which is worse than not running at all.
    """
    d = scratch_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as exc:
        sys.stderr.write("cannot create scratch directory %s: %s\n" % (d, exc))
        sys.exit(1)
    for src in inputs:
        src_dir = os.path.dirname(os.path.abspath(src)) or os.curdir
        if _same_dir(d, src_dir):
            sys.stderr.write(
                "refusing to build the scratch image in %s: that is the "
                "directory of the input image %s, and the reconstruction is as "
                "large as the image itself.  Set %s to a disposable location, "
                "or pass --out.\n" % (d, src, SCRATCH_ENV))
            sys.exit(1)
    if need_bytes:
        free = shutil.disk_usage(d).free
        if free < need_bytes:
            sys.stderr.write(
                "scratch directory %s has %.1f GiB free, the reconstruction "
                "needs %.1f GiB.  Set %s to a roomier location, or pass "
                "--out.\n" % (d, free / 1073741824.0,
                              need_bytes / 1073741824.0, SCRATCH_ENV))
            sys.exit(1)
    fd, path = tempfile.mkstemp(prefix="d245-", suffix=suffix, dir=d)
    os.close(fd)
    return path


# ------------------------------------------------------------------ commands --
def cmd_stats(args):
    counts, bytes_by_type = {}, {}
    first_t = last_t = None
    units = set()
    for rec in read_log(args.log, want_payload=False):
        counts[rec.type] = counts.get(rec.type, 0) + 1
        if rec.type in (REC_WRITE, REC_READ):
            bytes_by_type[rec.type] = bytes_by_type.get(rec.type, 0) + rec.length
            units.add(rec.unit)
        if first_t is None:
            first_t = rec.t_us
        last_t = rec.t_us
    print("segments : %d" % len(segment_files(args.log)))
    for t in sorted(counts):
        line = "%-8s : %d" % (TYPE_NAME.get(t, chr(t)), counts[t])
        if t in bytes_by_type:
            line += "   (%.1f MiB transferred)" % (bytes_by_type[t] / 1048576.0)
        print(line)
    print("units    : %s" % ", ".join(str(u) for u in sorted(units)))
    if first_t is not None:
        print("time span: %.1f s" % ((last_t - first_t) / 1e6))
    return 0


def cmd_units(args):
    units = unit_map(args.log)
    if not units:
        print("no unit records")
        return 0
    for uid in sorted(units):
        u = units[uid]
        print("unit %d: %s" % (uid, u["path"]))
        print("        virtual_size=%d physsize=%d blocksize=%d"
              % (u["virtual_size"], u["physsize"], u["blocksize"]))
    return 0


def do_replay(args, out_path):
    """Copy --before to out_path and apply every logged write to it.

    Writes are applied at (offset - virtual_size), which is the backing-file
    offset the emulator would have used; virtual_size is 0 for a plain image
    with a real RDB and non-zero only when the emulator synthesises one.
    """
    units = unit_map(args.log)
    ids, path = pick_units(units, args.unit)
    print("replaying writes for %s (unit ids %s)"
          % (path, ",".join(str(i) for i in sorted(ids))))

    with open(args.before, "rb") as src, open(out_path, "wb") as dst:
        while True:
            chunk = src.read(1 << 22)
            if not chunk:
                break
            dst.write(chunk)
    applied = short = skipped = 0
    with open(out_path, "r+b") as dst:
        for rec in read_log(args.log):
            if rec.type != REC_WRITE or rec.unit not in ids:
                continue
            if rec.ret <= 0:
                skipped += 1
                continue
            data = rec.payload
            if rec.ret < rec.length:
                # the backing store accepted less than it was given: only the
                # accepted prefix reached the file
                data = data[:rec.ret]
                short += 1
            dst.seek(rec.offset - units[rec.unit]["virtual_size"])
            dst.write(data)
            applied += 1
    return applied, short, skipped


def diff_runs(path_a, path_b, max_report):
    """Byte-diff two files, returning contiguous differing runs."""
    runs = []
    size_a, size_b = os.path.getsize(path_a), os.path.getsize(path_b)
    if size_a != size_b:
        runs.append(("size", size_a, size_b))
    with open(path_a, "rb") as fa, open(path_b, "rb") as fb:
        pos = 0
        run_start = None
        while True:
            ba, bb = fa.read(1 << 22), fb.read(1 << 22)
            if not ba or not bb:
                break
            n = min(len(ba), len(bb))
            if ba[:n] != bb[:n]:
                for i in range(n):
                    if ba[i] != bb[i]:
                        if run_start is None:
                            run_start = pos + i
                    elif run_start is not None:
                        runs.append(("diff", run_start, pos + i - run_start))
                        run_start = None
                        if len(runs) >= max_report:
                            return runs
            elif run_start is not None:
                runs.append(("diff", run_start, pos - run_start))
                run_start = None
            pos += n
        if run_start is not None:
            runs.append(("diff", run_start, pos - run_start))
    return runs


def cmd_replay(args):
    applied, short, skipped = do_replay(args, args.out)
    print("replayed %d writes (%d short, %d failed/skipped) -> %s"
          % (applied, short, skipped, args.out))
    return 0


def cmd_verify(args):
    tmp = args.out or scratch_file(".d245replay", (args.before, args.after),
                                   os.path.getsize(args.before))
    print("reconstructing into %s" % tmp)
    applied, short, skipped = do_replay(args, tmp)
    print("replayed %d writes (%d short, %d failed/skipped)"
          % (applied, short, skipped))
    runs = diff_runs(tmp, args.after, args.max_runs)
    if not runs:
        print("VERDICT: replay of the write log reproduces the post-run image "
              "EXACTLY -- the emulator's backing-store path wrote precisely "
              "what it was told to write.")
    else:
        print("VERDICT: replay DIFFERS from the post-run image in %d run(s) "
              "(showing up to %d):" % (len(runs), args.max_runs))
        for kind, a, b in runs[:args.max_runs]:
            if kind == "size":
                print("  size mismatch: replay=%d after=%d" % (a, b))
            else:
                print("  offset 0x%x (%d)  length %d  [sector %d, +0x%x into it]"
                      % (a, a, b, a // BLK, a % BLK))
    if not args.keep:
        os.unlink(tmp)
    else:
        print("(replayed image kept at %s)" % tmp)
    return 0


def cmd_readcheck(args):
    """Check every logged read against the disk state reconstructed so far.

    The other half of `verify`.  `verify` proves the emulator wrote what it was
    told to; this proves it read back what was there.  A single forward pass
    maintains the image from --before by applying each write, and every read
    record's hash is recompared against the reconstruction at that offset.  A
    mismatch means the guest was handed bytes the backing file did not hold --
    which would put a corrupt build's *input*, not just its output, on the
    emulator's side of the line.
    """
    units = unit_map(args.log)
    ids, path = pick_units(units, args.unit)
    tmp = args.out or scratch_file(".d245state", (args.before,),
                                   os.path.getsize(args.before))
    print("reconstructing into %s" % tmp)
    with open(args.before, "rb") as src, open(tmp, "wb") as dst:
        while True:
            chunk = src.read(1 << 22)
            if not chunk:
                break
            dst.write(chunk)

    checked = mismatched = skipped = hashed_bytes = 0
    bad = []
    with open(tmp, "r+b") as img:
        for rec in read_log(args.log):
            if rec.unit not in ids:
                continue
            if rec.type == REC_WRITE:
                if rec.ret > 0:
                    img.seek(rec.offset - units[rec.unit]["virtual_size"])
                    img.write(rec.payload[:rec.ret])
                continue
            if rec.type != REC_READ:
                continue
            if rec.seq < args.from_seq or (args.to_seq and rec.seq > args.to_seq):
                continue
            if not (rec.flags & F_PAYLOAD_HASH) or rec.ret <= 0:
                skipped += 1
                continue
            if args.max_bytes and hashed_bytes >= args.max_bytes:
                skipped += 1
                continue
            img.seek(rec.offset - units[rec.unit]["virtual_size"])
            here = img.read(rec.length)
            hashed_bytes += len(here)
            checked += 1
            want = struct.unpack("<Q", rec.payload[:8])[0]
            if len(here) != rec.length or fnv1a64(here) != want:
                mismatched += 1
                if len(bad) < args.max_hits:
                    bad.append((rec.seq, rec.offset, rec.length, rec.t_us))
    if not args.keep:
        os.unlink(tmp)
    else:
        print("(reconstructed image kept at %s)" % tmp)
    print("read records checked: %d (%d skipped, %.1f MiB hashed)"
          % (checked, skipped, hashed_bytes / 1048576.0))
    if checked == 0:
        print("NOTE: no hashed read records in this capture "
              "(AMIBERRY_D245_LOG_READS was not set to 'hash')")
    elif mismatched == 0:
        print("VERDICT: every logged read returned exactly the bytes the "
              "reconstructed disk held -- the emulator's read path handed the "
              "guest disk truth.")
    else:
        print("VERDICT: %d read(s) returned bytes the reconstructed disk did "
              "NOT hold:" % mismatched)
        for seq, off, length, t_us in bad:
            print("  seq %-9d t=%9.3fs disk 0x%010x len %d"
                  % (seq, t_us / 1e6, off, length))
    return 0


def cmd_match(args):
    """Find the blocks of a file among the logged write payloads.

    Streams the log once against a set of block digests, so memory is bounded
    by the size of the file being looked for, not by the size of the capture.
    """
    with open(args.file, "rb") as fh:
        target = fh.read()
    blocks = {}
    for i in range(0, len(target), args.block):
        blk = target[i:i + args.block]
        if len(blk) < args.block:
            break
        blocks.setdefault(hashlib.blake2b(blk, digest_size=16).digest(),
                          []).append(i)
    # A block that recurs inside the file (a run of zeros, most often) matches
    # everywhere and says nothing; keeping it would swamp the hit list with
    # meaningless coincidences.
    degenerate = {k for k, v in blocks.items() if len(v) > args.max_dup}
    dropped = sum(len(blocks[k]) for k in degenerate)
    for k in degenerate:
        del blocks[k]
    print("%s: %d bytes, %d full %d-byte blocks (%d distinct%s)"
          % (args.file, len(target), len(target) // args.block, args.block,
             len(blocks),
             "" if not degenerate else
             "; %d block(s) dropped as recurring >%d times inside the file, "
             "covering %d file positions" % (len(degenerate), args.max_dup,
                                             dropped)))

    hits = []
    seen_indices = set()
    for rec in read_log(args.log):
        if rec.type != REC_WRITE:
            continue
        if args.unit is not None and rec.unit != args.unit:
            continue
        payload = rec.payload
        for off in range(0, len(payload) - args.block + 1, args.block):
            dig = hashlib.blake2b(payload[off:off + args.block],
                                  digest_size=16).digest()
            idxs = blocks.get(dig)
            if idxs is None:
                continue
            for idx in idxs:
                hits.append((rec.seq, rec.unit, rec.offset + off, idx, rec.t_us))
                seen_indices.add(idx)
    print("matched %d of %d file blocks in %d write-payload positions"
          % (len(seen_indices), len(target) // args.block, len(hits)))
    if args.list:
        for seq, unit, disk_off, file_off, t_us in hits[:args.max_hits]:
            print("  seq %-9d unit %d disk 0x%010x  file 0x%08x  t=%.3fs"
                  % (seq, unit, disk_off, file_off, t_us / 1e6))
    # a compact picture of coverage: which stretches of the file were never
    # seen in any write payload at all
    total = len(target) // args.block
    indexed = {i for idxs in blocks.values() for i in idxs}
    missing = [i for i in range(total)
               if i * args.block in indexed and i * args.block not in seen_indices]
    if missing:
        print("file blocks NEVER seen in any write payload: %d of %d"
              % (len(missing), total))
        runs, start, prev = [], missing[0], missing[0]
        for m in missing[1:]:
            if m != prev + 1:
                runs.append((start, prev))
                start = m
            prev = m
        runs.append((start, prev))
        for a, b in runs[:args.max_hits]:
            print("  file offset 0x%08x .. 0x%08x" % (a * args.block,
                                                      (b + 1) * args.block - 1))
    return 0


def cmd_region(args):
    end = args.offset + args.len
    units = unit_map(args.log)
    ids, _path = pick_units(units, args.unit)
    n = 0
    for rec in read_log(args.log):
        if rec.type != REC_WRITE or rec.unit not in ids:
            continue
        w_start, w_end = rec.offset, rec.offset + rec.length
        if w_end <= args.offset or w_start >= end:
            continue
        n += 1
        lo, hi = max(w_start, args.offset), min(w_end, end)
        piece = rec.payload[lo - w_start:hi - w_start]
        print("seq %-9d t=%9.3fs  disk 0x%010x len %-6d ret %-6d  "
              "overlap 0x%010x..0x%010x  sha1 %s"
              % (rec.seq, rec.t_us / 1e6, rec.offset, rec.length, rec.ret,
                 lo, hi, hashlib.sha1(piece).hexdigest()[:16]))
        if args.dump:
            print(binascii.hexlify(piece[:args.dump]).decode())
    print("%d write(s) overlapped 0x%x..0x%x" % (n, args.offset, end))
    return 0


def cmd_marks(args):
    pat = args.grep.encode() if args.grep else None
    for rec in read_log(args.log):
        if rec.type == REC_MARK:
            print("seq %-9d t=%9.3fs  MARK %s"
                  % (rec.seq, rec.t_us / 1e6,
                     rec.payload.decode("utf-8", "replace")))
        elif pat and rec.type == REC_WRITE and pat in rec.payload:
            text = rec.payload
            idx = text.find(pat)
            lo = max(0, idx - 40)
            snippet = text[lo:idx + 120].decode("latin1", "replace")
            snippet = snippet.replace("\n", "\\n").replace("\r", "")
            print("seq %-9d t=%9.3fs  disk 0x%010x  ...%s..."
                  % (rec.seq, rec.t_us / 1e6, rec.offset, snippet))
    return 0


def main(argv):
    ap = argparse.ArgumentParser(prog="d245-writelog.py",
                                 description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")

    def add(name, fn, **kw):
        p = sub.add_parser(name, **kw)
        p.add_argument("log", nargs="+",
                       help="log prefix (AMIBERRY_D245_LOG) or .d245w files")
        p.set_defaults(func=fn)
        return p

    add("stats", cmd_stats, help="record counts and totals")
    add("units", cmd_units, help="unit descriptor records")

    p = add("replay", cmd_replay, help="reconstruct the post-run image")
    p.add_argument("--before", required=True, help="pre-run image")
    p.add_argument("--out", required=True, help="reconstructed image to write")
    p.add_argument("--unit", type=int, default=None)

    p = add("verify", cmd_verify,
            help="replay and compare against the real post-run image")
    p.add_argument("--before", required=True, help="pre-run image")
    p.add_argument("--after", required=True, help="post-run image")
    p.add_argument("--unit", type=int, default=None)
    p.add_argument("--out", default=None,
                   help="build the replay at this exact path instead of a "
                        "scratch file (see $" + SCRATCH_ENV + ")")
    p.add_argument("--keep", action="store_true")
    p.add_argument("--max-runs", type=int, default=50)

    p = add("readcheck", cmd_readcheck,
            help="check logged reads against the reconstructed disk")
    p.add_argument("--before", required=True, help="pre-run image")
    p.add_argument("--unit", type=int, default=None)
    p.add_argument("--out", default=None,
                   help="build the reconstruction at this exact path instead "
                        "of a scratch file (see $" + SCRATCH_ENV + ")")
    p.add_argument("--keep", action="store_true")
    p.add_argument("--from-seq", type=int, default=0)
    p.add_argument("--to-seq", type=int, default=0)
    p.add_argument("--max-bytes", type=int, default=0,
                   help="stop hashing after this many bytes (0 = no limit)")
    p.add_argument("--max-hits", type=int, default=40)

    p = add("match", cmd_match, help="find a file's blocks in write payloads")
    p.add_argument("--file", required=True)
    p.add_argument("--block", type=int, default=BLK)
    p.add_argument("--unit", type=int, default=None)
    p.add_argument("--list", action="store_true")
    p.add_argument("--max-hits", type=int, default=40)
    p.add_argument("--max-dup", type=int, default=8,
                   help="ignore blocks that recur more than this often in the "
                        "file (zero-fill and friends)")

    p = add("region", cmd_region, help="writes overlapping a disk range")
    p.add_argument("--offset", type=lambda s: int(s, 0), required=True)
    p.add_argument("--len", type=lambda s: int(s, 0), required=True)
    p.add_argument("--unit", type=int, default=None)
    p.add_argument("--dump", type=int, default=0,
                   help="hex-dump this many bytes of each overlap")

    p = add("marks", cmd_marks, help="marker records and matching text writes")
    p.add_argument("--grep", default=None,
                   help="also show writes whose payload contains this text")

    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
