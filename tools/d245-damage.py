#!/usr/bin/env python3
"""Attribute on-disk damage seen in a D245 capture.

`d245-writelog.py` answers what the emulator was told to put on the disk.
This tool answers two further questions about the same capture:

  * what *shape* is the damage in a corrupt artefact, and
  * which part of the disk carried the damaged bytes.

Both matter because a shape can rule out a whole class of mechanism on its
own. Bytes that turn out to be a byte-exact copy of content from elsewhere in
the same stream were not *computed* wrongly -- they were *fetched* from the
wrong place, and the offset they came from bounds what could have done it.

Subcommands
-----------
  parts    IMAGE                       RDB partition map (offsets are absolute)
  traffic  LOG --image IMAGE           per-partition read/write volume
  swap     LOG --image IMAGE           swap-slot history + lost-dirty-page checks
  shape    REF BAD                     locate displaced-copy regions in BAD
  locate   LOG --image IMAGE --ref R --bad B
                                       find which writes carried the damage

Every subcommand is read-only. Nothing is written anywhere.
"""

import argparse
import collections
import hashlib
import importlib.util
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _writelog():
    """Import the sibling analyser as a module (its name is not an identifier)."""
    path = os.path.join(HERE, "d245-writelog.py")
    spec = importlib.util.spec_from_file_location("d245_writelog", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------
# RDB
# --------------------------------------------------------------------------

def read_rdb(path):
    """Partitions of an Amiga RDB image, as (name, dostype, start, end) bytes.

    The offsets are absolute byte offsets into the image, which is what the
    capture records (for a plain image with a real RDB, virtual_size is 0).
    """
    parts = []
    with open(path, "rb") as fh:
        blk = None
        for b in range(16):
            fh.seek(b * 512)
            d = fh.read(512)
            if len(d) < 512:
                break
            if d[:4] == b"RDSK":
                blk = d
                break
        if blk is None:
            raise SystemExit("%s: no RDSK block in the first 16 blocks" % path)
        nxt = struct.unpack(">I", blk[28:32])[0]
        seen = set()
        while nxt not in (0xFFFFFFFF, 0) and nxt not in seen:
            seen.add(nxt)
            fh.seek(nxt * 512)
            pb = fh.read(512)
            if pb[:4] != b"PART":
                raise SystemExit("%s: block %d is not a PART block" % (path, nxt))
            nxt = struct.unpack(">I", pb[16:20])[0]
            namelen = min(pb[36], 31)
            name = pb[37:37 + namelen].decode("latin-1")
            env = struct.unpack(">17I", pb[128:196])
            surfaces, sec_per_blk, blk_per_trk = env[3], env[4], env[5]
            lowcyl, highcyl, dostype = env[9], env[10], env[16]
            bpc = surfaces * blk_per_trk * sec_per_blk
            parts.append((name, dostype,
                          lowcyl * bpc * 512, (highcyl + 1) * bpc * 512))
    return parts


def classifier(parts):
    """offset -> partition name ('outside' for anything before the first one)."""
    table = sorted(parts, key=lambda p: p[2])

    def cls(off):
        for name, _dt, start, end in table:
            if start <= off < end:
                return name
        return "outside"
    return cls


def cmd_parts(args):
    for name, dostype, start, end in read_rdb(args.image):
        tag = bytes([(dostype >> 24) & 0xFF, (dostype >> 16) & 0xFF,
                     (dostype >> 8) & 0xFF]).decode("latin-1")
        print("%-12s dostype 0x%08x (%r+%d)  0x%09x..0x%09x  %8.1f MiB"
              % (name, dostype, tag, dostype & 0xFF, start, end,
                 (end - start) / 1048576.0))


# --------------------------------------------------------------------------
# traffic
# --------------------------------------------------------------------------

def cmd_traffic(args):
    wl = _writelog()
    cls = classifier(read_rdb(args.image))
    wn = collections.Counter(); wb = collections.Counter()
    rn = collections.Counter(); rb = collections.Counter()
    wlen = collections.Counter()
    for rec in wl.read_log([args.log], want_payload=False):
        if rec.type == wl.REC_WRITE:
            c = cls(rec.offset)
            wn[c] += 1; wb[c] += rec.length; wlen[rec.length] += 1
        elif rec.type == wl.REC_READ:
            c = cls(rec.offset)
            rn[c] += 1; rb[c] += rec.length
    for c in sorted(set(wn) | set(rn)):
        print("  %-12s W %7d (%8.2f MiB)   R %7d (%8.2f MiB)"
              % (c, wn[c], wb[c] / 1048576.0, rn[c], rb[c] / 1048576.0))
    print("  write lengths: %s" % dict(sorted(wlen.items())))


# --------------------------------------------------------------------------
# swap
# --------------------------------------------------------------------------

def cmd_swap(args):
    """Swap-slot history, aimed at the lost-dirty-page hypothesis.

    A lost dirty page -- the guest modifies a page, the modified state never
    becomes visible, the VM steals the page believing it clean, and a later
    fault reloads stale backing content -- would show up here as a slot read
    back with a generation older than the newest one written, or as a slot
    read that the run never wrote at all.

    Note the limit up front: a page that is *legitimately* clean produces the
    same log shape (write once, read back unchanged). What the log can settle
    is whether a NEWER generation existed on disk and an OLDER one came back,
    and whether the guest ever paged in from a slot this run never wrote.
    """
    wl = _writelog()
    parts = read_rdb(args.image)
    swap = [p for p in parts if args.swap_name.lower() in p[0].lower()]
    if len(swap) != 1:
        raise SystemExit("expected exactly one partition matching %r, found %d"
                         % (args.swap_name, len(swap)))
    name, _dt, lo, hi = swap[0]
    print("swap partition %r: 0x%09x..0x%09x (%.1f MiB)"
          % (name, lo, hi, (hi - lo) / 1048576.0))

    hist = collections.defaultdict(list)
    nw = nr = 0
    for rec in wl.read_log([args.log], want_payload=True):
        if rec.type not in (wl.REC_WRITE, wl.REC_READ):
            continue
        if not (lo <= rec.offset < hi):
            continue
        slot = (rec.offset - lo) // args.slot
        if rec.type == wl.REC_WRITE:
            nw += 1
            hist[slot].append(("W", rec.seq, rec.t_us / 1e6,
                               hashlib.sha1(rec.payload).hexdigest()[:12]))
        else:
            nr += 1
            hist[slot].append(("R", rec.seq, rec.t_us / 1e6, None))

    reads = 0
    read_unwritten = []
    read_stale = []
    rewrite_same = 0
    multi_written = 0
    for slot, ev in hist.items():
        gens = []
        for kind, seq, t, h in ev:
            if kind == "W":
                if gens and gens[-1] == h:
                    rewrite_same += 1
                gens.append(h)
            else:
                reads += 1
                if not gens:
                    read_unwritten.append((slot, seq, t))
        if len(gens) > 1:
            multi_written += 1
    print("  writes %d  reads %d  distinct %d-byte slots touched %d"
          % (nw, nr, args.slot, len(hist)))
    print("  slots written more than once            : %d" % multi_written)
    print("  consecutive writes with identical content: %d" % rewrite_same)
    print("  reads with NO prior write in the capture : %d / %d"
          % (len(read_unwritten), reads))
    for slot, seq, t in read_unwritten[:20]:
        print("      slot %-8d seq %-8d t=%.2fs" % (slot, seq, t))
    print()
    print("  A read that returned a generation older than the newest write to")
    print("  the same slot is NOT detectable here -- `d245-writelog.py")
    print("  readcheck` settles that, by rehashing every read against the disk")
    print("  reconstructed at that point. This subcommand covers the other arm:")
    print("  paging in from a slot the run never paged out to.")


# --------------------------------------------------------------------------
# shape
# --------------------------------------------------------------------------

def find_regions(ref, bad, join_gap=64):
    """Differing byte ranges of BAD against REF, merged across small gaps."""
    n = min(len(ref), len(bad))
    diff = [i for i in range(n) if ref[i] != bad[i]]
    if not diff:
        return []
    regions = []
    start = prev = diff[0]
    for i in diff[1:]:
        if i - prev <= join_gap:
            prev = i
        else:
            regions.append((start, prev + 1))
            start = prev = i
    regions.append((start, prev + 1))
    return regions


def explain_displaced(ref, bad, start, end, probe=256):
    """Is BAD[start:end] a byte-exact copy of REF content from `delta` earlier?

    Returns (delta, run_start, run_end) for the maximal byte-exact run, or None.
    The probe is taken at the first differing byte, so a hit means the damaged
    bytes are content that legitimately belongs at `start - delta`.
    """
    p = bad[start:min(start + probe, end)]
    if len(p) < 16:
        return None
    src = ref.find(p)
    if src < 0:
        return None
    delta = start - src
    if delta == 0:
        return None
    back = 0
    while (start - back - 1 >= 0 and src - back - 1 >= 0
           and bad[start - back - 1] == ref[src - back - 1]):
        back += 1
    fwd = 0
    while (start + fwd < len(bad) and src + fwd < len(ref)
           and bad[start + fwd] == ref[src + fwd]):
        fwd += 1
    return delta, start - back, start + fwd


def cmd_shape(args):
    ref = open(args.ref, "rb").read()
    bad = open(args.bad, "rb").read()
    print("reference %s  (%d bytes)" % (args.ref, len(ref)))
    print("damaged   %s  (%d bytes)" % (args.bad, len(bad)))
    if len(ref) != len(bad):
        print("  NOTE: lengths differ by %d" % (len(bad) - len(ref)))
    regions = find_regions(ref, bad, args.join_gap)
    ndiff = sum(1 for i in range(min(len(ref), len(bad))) if ref[i] != bad[i])
    if not regions:
        print("identical.")
        return
    print("%d differing bytes in %d region(s)\n" % (ndiff, len(regions)))
    displaced = 0
    for start, end in regions:
        exp = explain_displaced(ref, bad, start, end)
        head = ("region 0x%06x..0x%06x  len %6d" % (start, end, end - start))
        if exp is None:
            print("%s   NOT a displaced copy of earlier content" % head)
            continue
        displaced += 1
        delta, rs, re_ = exp
        print("%s\n     byte-exact copy of REF[0x%06x..0x%06x]  delta -%d (0x%x)"
              % (head, rs - delta, re_ - delta, delta, delta))
        print("     run 0x%06x..0x%06x (%d bytes)   start mod %d = 0x%x"
              " | end mod %d = 0x%x"
              % (rs, re_, re_ - rs, args.page, rs % args.page,
                 args.unit, re_ % args.unit))
    print("\n%d of %d region(s) are displaced copies of earlier content."
          % (displaced, len(regions)))
    if displaced:
        print("A displaced copy means the bytes were not computed wrongly but")
        print("fetched from the wrong offset -- and `delta` is how far wrong.")


# --------------------------------------------------------------------------
# locate
# --------------------------------------------------------------------------

def junction_probes(ref, bad, regions, width):
    """Byte runs straddling each damage boundary.

    Such a run exists only in the damaged artefact -- the bytes on each side
    are legitimate, their adjacency is not -- so finding it in the capture
    locates the damage rather than the (ubiquitous) content it is made of.
    """
    probes = []
    for start, _end in regions:
        p = bad[max(0, start - width):start + width]
        if len(p) < 2 * width:
            continue
        if ref.find(p) >= 0:
            continue          # not unique to the damage; useless as a probe
        probes.append((start, p))
    return probes


def cmd_locate(args):
    wl = _writelog()
    cls = classifier(read_rdb(args.image))
    ref = open(args.ref, "rb").read()
    bad = open(args.bad, "rb").read()
    regions = find_regions(ref, bad, args.join_gap)
    probes = junction_probes(ref, bad, regions, args.width)
    print("%d damage region(s); %d yielded a junction probe unique to the "
          "damaged artefact" % (len(regions), len(probes)))
    if not probes:
        return
    hits = collections.defaultdict(list)
    scanned = 0
    for rec in wl.read_log([args.log], want_payload=True):
        if rec.type != wl.REC_WRITE:
            continue
        scanned += 1
        payload = rec.payload
        for start, p in probes:
            pos = payload.find(p)
            if pos >= 0:
                hits[start].append((rec.seq, rec.t_us / 1e6, cls(rec.offset),
                                    rec.offset, pos))
    print("scanned %d write records\n" % scanned)
    carriers = collections.Counter()
    for start, _p in probes:
        h = hits[start]
        print("junction at 0x%06x: %d carrying write(s)" % (start, len(h)))
        for seq, t, part, off, pos in h:
            carriers[part] += 1
            print("     seq %-7d t=%7.2fs  %-10s disk 0x%09x +0x%03x"
                  % (seq, t, part, off, pos))
    print("\ncarrying writes by partition: %s" % dict(carriers))
    print("A partition that carries none of the junctions never held the")
    print("damaged bytes, so it cannot have been the medium that produced them.")


# --------------------------------------------------------------------------

def main(argv):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("parts", help="RDB partition map")
    p.add_argument("image")
    p.set_defaults(fn=cmd_parts)

    p = sub.add_parser("traffic", help="per-partition read/write volume")
    p.add_argument("log")
    p.add_argument("--image", required=True, help="image whose RDB names the partitions")
    p.set_defaults(fn=cmd_traffic)

    p = sub.add_parser("swap", help="swap-slot history and lost-dirty-page checks")
    p.add_argument("log")
    p.add_argument("--image", required=True)
    p.add_argument("--swap-name", default="swap", help="substring of the swap partition name")
    p.add_argument("--slot", type=int, default=2048, help="guest page size (default 2048)")
    p.set_defaults(fn=cmd_swap)

    p = sub.add_parser("shape", help="locate displaced-copy regions")
    p.add_argument("ref")
    p.add_argument("bad")
    p.add_argument("--join-gap", type=int, default=64,
                   help="merge differing bytes separated by at most this many equal ones")
    p.add_argument("--page", type=int, default=2048, help="guest page size, for the alignment column")
    p.add_argument("--unit", type=int, default=8192, help="output unit size, for the alignment column")
    p.set_defaults(fn=cmd_shape)

    p = sub.add_parser("locate", help="find which writes carried the damage")
    p.add_argument("log")
    p.add_argument("--image", required=True)
    p.add_argument("--ref", required=True)
    p.add_argument("--bad", required=True)
    p.add_argument("--join-gap", type=int, default=64)
    p.add_argument("--width", type=int, default=32,
                   help="bytes each side of a damage boundary in the probe")
    p.set_defaults(fn=cmd_locate)

    args = ap.parse_args(argv[1:])
    if not getattr(args, "fn", None):
        ap.print_help()
        return 2
    args.fn(args)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
