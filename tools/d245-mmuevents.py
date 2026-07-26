#!/usr/bin/env python3
"""Read the 68030 MMU fixup event log (AMIBERRY_D245_MMUEVENTS).

The counters in `mmustats.csv` say how often the emulator's fault-resume paths
ran.  This log says what they *did*: every time the fault machinery writes a
saved longword back into an address register, it records the register, the
value it held, the value written, and the difference.

That difference is the point.  A legitimate fixup moves a pointer by exactly
one operand -- 1, 2 or 4 bytes -- because that is all a postincrement or
predecrement side effect can be worth.  A larger move means the saved value did
not belong to the instruction being resumed, and the register has been rewound
to wherever it stood at some earlier moment.  A sequential copy resumed with a
rewound source pointer produces output that is a byte-exact copy of content
from `rewind` bytes earlier -- which is precisely the shape D245's damage has
(docs/d245-damage-shape.md).  So a rewind amount that equals a measured damage
displacement is not a coincidence to be explained away; it is the mechanism.

Subcommands
-----------
  summary  EVENTS [--from US] [--to US]   what happened, by event kind
  deltas   EVENTS [--from US] [--to US]   histogram of register movements
  leaks    EVENTS                         every leaked-fixup event, in full
  match    EVENTS --deltas N,N,...        rewinds against damage displacements
                  [--ref R --bad B]       ...or measure the displacements here

Read-only.  Nothing is written anywhere.
"""

import argparse
import collections
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

FIELDS = ("mono_us", "kind", "slot", "reg", "before", "after", "delta",
          "instruction_pc", "opcode", "state0", "state1", "state2",
          "idx", "idx_done", "extra")

# What a fixup is allowed to be worth: one operand of the largest size, and the
# byte-size (A7) special case is 2, so nothing above 4 is legitimate.
MAX_LEGITIMATE = 4


def _damage():
    """Import the sibling shape analyser (its filename is not an identifier)."""
    path = os.path.join(HERE, "d245-damage.py")
    spec = importlib.util.spec_from_file_location("d245_damage", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load(path, t_from=None, t_to=None):
    rows = []
    with open(path, "r") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            f = line.split(",")
            if len(f) != len(FIELDS):
                continue
            try:
                r = {
                    "mono_us": int(f[0]),
                    "kind": f[1],
                    "slot": int(f[2]),
                    "reg": int(f[3]),
                    "before": int(f[4]),
                    "after": int(f[5]),
                    "delta": int(f[6]),
                    "instruction_pc": int(f[7], 16),
                    "opcode": int(f[8], 16),
                    "state0": int(f[9], 16),
                    "state1": int(f[10], 16),
                    "state2": int(f[11], 16),
                    "idx": int(f[12]),
                    "idx_done": int(f[13]),
                    "extra": int(f[14]),
                }
            except ValueError:
                continue
            if t_from is not None and r["mono_us"] < t_from:
                continue
            if t_to is not None and r["mono_us"] > t_to:
                continue
            rows.append(r)
    return rows


def span(rows):
    if not rows:
        return "(empty)"
    return "%.1fs..%.1fs" % (rows[0]["mono_us"] / 1e6, rows[-1]["mono_us"] / 1e6)


# --------------------------------------------------------------------------

def cmd_summary(args):
    rows = load(args.events, args.t_from, args.t_to)
    print("%s: %d events, %s" % (args.events, len(rows), span(rows)))
    if not rows:
        return
    by_kind = collections.Counter(r["kind"] for r in rows)
    print("\n%-10s %10s" % ("kind", "count"))
    for k, n in sorted(by_kind.items(), key=lambda kv: -kv[1]):
        print("%-10s %10d" % (k, n))

    moves = [r for r in rows if r["kind"] == "restore"]
    far = [r for r in moves if abs(r["delta"]) > MAX_LEGITIMATE]
    print("\nrestore events: %d, of which %d moved the register, %d by more"
          " than %d bytes" % (len(moves),
                              sum(1 for r in moves if r["delta"]),
                              len(far), MAX_LEGITIMATE))
    leaks = [r for r in rows if r["kind"] == "leak"]
    print("leaked fixup entries at instruction entry: %d" % len(leaks))
    movem = [r for r in rows if r["kind"] == "movem"]
    if movem:
        modes = collections.Counter(r["reg"] for r in movem)
        desc = {3: "(An)+", 4: "-(An)"}
        print("faults inside MOVEM: %d  [%s]" % (
            len(movem),
            ", ".join("mode %d %s: %d" % (m, desc.get(m, ""), n)
                      for m, n in sorted(modes.items()))))
    stale = [r for r in rows if r["kind"] == "wb3stale"]
    if stale:
        print("frames built over a stale wb3_status: %d" % len(stale))

    if far:
        print("\n%d ANOMALOUS restore(s) -- a rewind, not a fixup:" % len(far))
        for r in far[:args.limit]:
            print("  t=%9.3fs  A%d  %08x -> %08x  delta %+d  pc=%08x op=%04x"
                  % (r["mono_us"] / 1e6, r["reg"], r["before"], r["after"],
                     r["delta"], r["instruction_pc"], r["opcode"]))
        if len(far) > args.limit:
            print("  ... %d more" % (len(far) - args.limit))


def cmd_deltas(args):
    rows = [r for r in load(args.events, args.t_from, args.t_to)
            if r["kind"] in ("restore", "fixflt", "fixrte")]
    print("%s: %d register-movement events, %s"
          % (args.events, len(rows), span(rows)))
    hist = collections.Counter((r["kind"], r["delta"]) for r in rows)
    print("\n%-8s %10s %10s" % ("kind", "delta", "count"))
    for (k, d), n in sorted(hist.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        flag = "" if abs(d) <= MAX_LEGITIMATE else "   <-- larger than one operand"
        print("%-8s %10d %10d%s" % (k, d, n, flag))


def cmd_leaks(args):
    rows = [r for r in load(args.events) if r["kind"] == "leak"]
    if not rows:
        print("no leaked fixup entries: every instruction started with both"
              " slots free.")
        return
    print("%d leaked fixup entr%s -- each one is a saved value that outlived"
          " its instruction:" % (len(rows), "y" if len(rows) == 1 else "ies"))
    for r in rows[:args.limit]:
        print("  t=%9.3fs slot%d A%d holds %08x, register is %08x"
              " (would rewind %+d)  pc=%08x op=%04x flags=%04x resumed=%d"
              % (r["mono_us"] / 1e6, r["slot"], r["reg"], r["after"],
                 r["before"], r["delta"], r["instruction_pc"], r["opcode"],
                 r["extra"] & 0xff00, r["extra"] & 1))
    if len(rows) > args.limit:
        print("  ... %d more" % (len(rows) - args.limit))


def cmd_match(args):
    want = []
    if args.deltas:
        want = [abs(int(x, 0)) for x in args.deltas.split(",") if x.strip()]
    if args.ref and args.bad:
        dm = _damage()
        ref = open(args.ref, "rb").read()
        bad = open(args.bad, "rb").read()
        for start, end in dm.find_regions(ref, bad):
            exp = dm.explain_displaced(ref, bad, start, end)
            if exp:
                want.append(abs(exp[0]))
        print("measured %d damage displacement(s) from %s vs %s"
              % (len(want), args.ref, args.bad))
    if not want:
        raise SystemExit("nothing to match against: pass --deltas or --ref/--bad")

    rows = load(args.events, args.t_from, args.t_to)
    seen = collections.Counter()
    for r in rows:
        if r["kind"] in ("restore", "fixflt", "fixrte", "leak"):
            seen[abs(r["delta"])] += 1

    print("\n%-12s %-10s %s" % ("displacement", "observed", "verdict"))
    hits = 0
    for d in sorted(set(want)):
        n = seen.get(d, 0)
        if n:
            hits += 1
        print("%-12d %-10d %s" % (d, n, "MATCH" if n else "-"))
    print("\n%d of %d displacement(s) appear as a logged register movement."
          % (hits, len(set(want))))
    if not hits:
        print("No single logged movement equals a damage displacement.  That is"
              " the expected\nanswer when the pointer was moved repeatedly by"
              " one operand at a time rather\nthan once by a lot -- see the"
              " accumulation test below, which is the one that\ndoes not need"
              " the whole displacement to happen in a single step.")
    big = sorted(d for d in seen if d > MAX_LEGITIMATE)
    if big:
        print("\nregister movements larger than one operand, for reference:")
        for d in big[:args.limit]:
            print("  %+d x%d" % (d, seen[d]))

    # The accumulation test.  Every fixup applied while framing a fault has to
    # be undone exactly once when its frame is resumed, so the two counts must
    # agree.  Each one in excess is a pointer moved with nothing to justify it,
    # and every such move has to surface as displacement in the output.
    at_fault = sum(1 for r in rows if r["kind"] == "fixflt")
    at_rte = sum(1 for r in rows if r["kind"] == "fixrte")
    phantom = at_rte - at_fault
    print("\naccumulation test")
    print("  fixups applied while framing a fault : %d" % at_fault)
    print("  fixups undone while resuming         : %d" % at_rte)
    print("  unmatched (undone with nothing to undo): %d" % phantom)
    print("  that is %d bytes of pointer movement" % (phantom * 4))
    print("  total measured displacement            : %d bytes" % sum(want))
    if phantom * 4 == sum(want) and phantom:
        print("\n  EQUAL.  Every phantom fixup surfaces as four bytes of"
              " displacement:\n  the damage is this defect, not a correlate of"
              " it.")
    elif phantom:
        print("\n  Not equal -- %+d bytes unaccounted for."
              % (phantom * 4 - sum(want)))
    else:
        print("\n  No unmatched fixups at all in this window.")


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def timed(p):
        p.add_argument("--from", dest="t_from", type=int, default=None,
                       help="ignore events before this mono_us")
        p.add_argument("--to", dest="t_to", type=int, default=None,
                       help="ignore events after this mono_us")

    p = sub.add_parser("summary", help="what happened, by event kind")
    p.add_argument("events")
    p.add_argument("--limit", type=int, default=40)
    timed(p)
    p.set_defaults(func=cmd_summary)

    p = sub.add_parser("deltas", help="histogram of register movements")
    p.add_argument("events")
    timed(p)
    p.set_defaults(func=cmd_deltas)

    p = sub.add_parser("leaks", help="every leaked-fixup event, in full")
    p.add_argument("events")
    p.add_argument("--limit", type=int, default=100)
    p.set_defaults(func=cmd_leaks)

    p = sub.add_parser("match", help="rewinds against damage displacements")
    p.add_argument("events")
    p.add_argument("--deltas", help="comma-separated displacements to look for")
    p.add_argument("--ref", help="reference artefact (measure them instead)")
    p.add_argument("--bad", help="corrupt artefact")
    p.add_argument("--limit", type=int, default=40)
    timed(p)
    p.set_defaults(func=cmd_match)

    args = ap.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
