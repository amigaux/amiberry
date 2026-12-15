#!/usr/bin/env python3
"""Behavioral test for the 68040 FSAVE frames of UNFL, OVFL and unsupported
data type exceptions, judged by what the M68040 FPSP stores from them.

The 68040 has no denormalized results in hardware: an underflow traps to the
FPSP's UNFL handler (x_unfl.sa) even with UNFL disabled, and the handler
denormalizes and rounds the exceptional operand from the FSAVE frame (FPTEMP
for an E1 exception, WBTEMP for E3) and stores it. Overflow goes to
x_ovfl.sa, which takes only the sign (ETEMP for E1, WBTEMP for E3). A
denormalized or unnormalized source of FMOVE FPn,<ea> traps as an
unsupported data type; x_unsupp.sa (get_op.sa, res_func.sa) works from
ETEMP and STAG. The MC68040 user's manual, table 9-16, gives the frame
contents per exception.

Boots headless A4000s with a 68040 on a small test Kickstart,
tests/fpu_unfl040_rom.S, which runs the cases below with no FPSP and saves
the frame in its handler. For each case it checks the vector, the frame
fields the FPSP reads, and that the FPSP's result, modelled below from the
Motorola sources, is the IEEE result (computed independently here):
- FMOVE.S/D FPn,<ea> underflow: E1 unimplemented frame, T set, FPTEMP the
  unrounded source with FPTE15 set; x_unfl.sa unf_res (round.sa denorm,
  round; x_store.sa dest_sgl/dest_dbl).
- FMOVE.S/D FPn,<ea> overflow: ETEMP the source; util.sa ovf_r_x3.
- FMOVE out of an extended denormal or unnormal: busy frame, ETEMP the
  source, STAG 100; get_op.sa mk_norm, res_func.sa mv_out.
- FMOVE/FSMOVE/FDMOVE/FABS/FNEG to a register: E1, FPTEMP the unrounded
  result; FADD/FSUB/FMUL/FDIV/FSQRT (FSSQRT, FDSQRT): E3 busy frame,
  WBTEMP the result before rounding (15-bit exponent), WBTE15, guard/round/
  sticky.
The exact FPU core is checked; fpu_core=host is reported only.

Usage: fpu_unfl040_test.py <path-to-amiberry>
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction

sys.dont_write_bytecode = True  # no __pycache__ in the source tree
from fpu_fcmp_test import Emulator, write_config  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROM_SOURCE = os.path.join(HERE, "fpu_unfl040_rom.S")
ROM_SIZE = 512 * 1024
ROM_BASE = 0xf80000
RESULTS = 0x40000
SLOT = 0x100

RN, RZ, RM, RP = 0x00, 0x10, 0x20, 0x30
PSGL, PDBL = 0x40, 0x80
EN_OVFL, EN_UNFL, EN_INEX2 = 0x1000, 0x0800, 0x0200
(S_MEM, D_MEM, X_MEM, L_MEM, W_MEM, B_MEM, MOVE, SMOVE, DMOVE, ABS, NEG, MUL, DIV,
 SSQRT, DSQRT) = range(15)
EXT = {S_MEM: 0x6400, D_MEM: 0x7400, X_MEM: 0x6800, L_MEM: 0x6000, W_MEM: 0x7000,
       B_MEM: 0x7800, MOVE: 0x0080, SMOVE: 0x00c0, DMOVE: 0x00c4, ABS: 0x0098,
       NEG: 0x009a, MUL: 0x00a3, DIV: 0x00a0, SSQRT: 0x00c1, DSQRT: 0x00c5}
OPCLASS3 = (S_MEM, D_MEM, X_MEM, L_MEM, W_MEM, B_MEM)
E3_OPS = (MUL, DIV, SSQRT, DSQRT)  # MC68040UM table 9-16: E3 for FADD..FSQRT
UNFL, OVFL, UNSUPP = 51, 53, 55
MASK64 = (1 << 64) - 1


def ext(v, sign=0):
    """The extended words of a nonzero value (Fraction) exactly representable
    with a normalized 64-bit mantissa."""
    v = Fraction(v)
    e = v.numerator.bit_length() - v.denominator.bit_length()
    if Fraction(2) ** e > v:
        e -= 1
    m = v / Fraction(2) ** (e - 63)
    assert m.denominator == 1 and (1 << 63) <= m.numerator < (1 << 64), v
    m = m.numerator
    return ((sign << 31) | ((e + 0x3fff) << 16), m >> 32, m & 0xffffffff)


def raw(ex, hi, lo, sign=0):
    return ((sign << 31) | (ex << 16), hi, lo)


def neg(op):
    return (op[0] ^ 0x80000000, op[1], op[2])


P2 = lambda n: Fraction(2) ** n  # noqa: E731
A_S = P2(-133) * (1 + P2(-5) + P2(-40))   # single denormal, inexact
B_D = P2(-1060) * (1 + P2(-3) + P2(-61))  # double denormal, inexact
ZERO = (0, 0, 0)
EDEN = raw(0, 0, 0x12345)                 # extended denormal
U_HALF = raw(0x3fff, 0x40000000, 0)       # unnormal 0.5
U_124 = raw(0x3f8a, 0x01000000, 0)        # unnormal 2^-124
U_144 = raw(0x3f70, 0x40000000, 0)        # unnormal 2^-144
U_TINY = raw(0x0005, 0, 1)                # unnormal that stays denormal

# name, operand 1 (FP0), operand 2 (FP1), FPCR, kind, vector expected
# (None: taken or not; the stored value is checked either way)
CASES = [
    # FMOVE.S/D FPn,<ea> underflow
    ("S +A RN", ext(A_S), ZERO, RN, S_MEM, UNFL),
    ("S +A RZ", ext(A_S), ZERO, RZ, S_MEM, UNFL),
    ("S +A RM", ext(A_S), ZERO, RM, S_MEM, UNFL),
    ("S +A RP", ext(A_S), ZERO, RP, S_MEM, UNFL),
    ("S -A RN", ext(A_S, 1), ZERO, RN, S_MEM, UNFL),
    ("S -A RZ", ext(A_S, 1), ZERO, RZ, S_MEM, UNFL),
    ("S -A RM", ext(A_S, 1), ZERO, RM, S_MEM, UNFL),
    ("S -A RP", ext(A_S, 1), ZERO, RP, S_MEM, UNFL),
    ("S +2^-150 RN (tie to 0)", ext(P2(-150)), ZERO, RN, S_MEM, UNFL),
    ("S -2^-150 RN (tie to 0)", ext(P2(-150), 1), ZERO, RN, S_MEM, UNFL),
    ("S +2^-150 RP", ext(P2(-150)), ZERO, RP, S_MEM, UNFL),
    ("S +3*2^-151 RN", ext(3 * P2(-151)), ZERO, RN, S_MEM, UNFL),
    ("S +2^-200 RN (to 0)", ext(P2(-200)), ZERO, RN, S_MEM, UNFL),
    ("S +2^-200 RP", ext(P2(-200)), ZERO, RP, S_MEM, UNFL),
    ("S -2^-200 RM", ext(P2(-200), 1), ZERO, RM, S_MEM, UNFL),
    ("S -2^-200 RZ", ext(P2(-200), 1), ZERO, RZ, S_MEM, UNFL),
    ("S +2^-126(1-2^-30) RN (to normal)", ext(P2(-126) * (1 - P2(-30))), ZERO, RN, S_MEM, None),
    ("S +2^-126(1-2^-30) RZ", ext(P2(-126) * (1 - P2(-30))), ZERO, RZ, S_MEM, UNFL),
    ("S +2^-140 RN (exact)", ext(P2(-140)), ZERO, RN, S_MEM, UNFL),
    ("S +A RN, UNFL enabled", ext(A_S), ZERO, RN | EN_UNFL, S_MEM, UNFL),
    ("S -A RM, INEX2 enabled", ext(A_S, 1), ZERO, RM | EN_INEX2, S_MEM, UNFL),
    ("S +A RP, UNFL+INEX2 enabled", ext(A_S), ZERO, RP | EN_UNFL | EN_INEX2, S_MEM, UNFL),
    ("D +B RN", ext(B_D), ZERO, RN, D_MEM, UNFL),
    ("D +B RZ", ext(B_D), ZERO, RZ, D_MEM, UNFL),
    ("D +B RM", ext(B_D), ZERO, RM, D_MEM, UNFL),
    ("D +B RP", ext(B_D), ZERO, RP, D_MEM, UNFL),
    ("D -B RN", ext(B_D, 1), ZERO, RN, D_MEM, UNFL),
    ("D -B RZ", ext(B_D, 1), ZERO, RZ, D_MEM, UNFL),
    ("D -B RM", ext(B_D, 1), ZERO, RM, D_MEM, UNFL),
    ("D -B RP", ext(B_D, 1), ZERO, RP, D_MEM, UNFL),
    ("D +2^-1075 RN (tie to 0)", ext(P2(-1075)), ZERO, RN, D_MEM, UNFL),
    ("D -2^-1075 RN (tie to 0)", ext(P2(-1075), 1), ZERO, RN, D_MEM, UNFL),
    ("D +2^-1100 RP", ext(P2(-1100)), ZERO, RP, D_MEM, UNFL),
    ("D -2^-1100 RM", ext(P2(-1100), 1), ZERO, RM, D_MEM, UNFL),
    ("D +2^-1022(1-2^-60) RN (to normal)", ext(P2(-1022) * (1 - P2(-60))), ZERO, RN, D_MEM, None),
    ("D -B RN, UNFL enabled", ext(B_D, 1), ZERO, RN | EN_UNFL, D_MEM, UNFL),
    # FMOVE.S/D FPn,<ea> overflow
    ("S +1.5*2^200 RN", ext(3 * P2(199)), ZERO, RN, S_MEM, OVFL),
    ("S +1.5*2^200 RZ", ext(3 * P2(199)), ZERO, RZ, S_MEM, OVFL),
    ("S +1.5*2^200 RM", ext(3 * P2(199)), ZERO, RM, S_MEM, OVFL),
    ("S +1.5*2^200 RP", ext(3 * P2(199)), ZERO, RP, S_MEM, OVFL),
    ("S -1.5*2^200 RN", ext(3 * P2(199), 1), ZERO, RN, S_MEM, OVFL),
    ("S -1.5*2^200 RZ", ext(3 * P2(199), 1), ZERO, RZ, S_MEM, OVFL),
    ("S -1.5*2^200 RM", ext(3 * P2(199), 1), ZERO, RM, S_MEM, OVFL),
    ("S -1.5*2^200 RP", ext(3 * P2(199), 1), ZERO, RP, S_MEM, OVFL),
    ("S +1.5*2^200 RN, OVFL enabled", ext(3 * P2(199)), ZERO, RN | EN_OVFL, S_MEM, OVFL),
    ("D +2^1100 RN", ext(P2(1100)), ZERO, RN, D_MEM, OVFL),
    ("D -2^1100 RZ", ext(P2(1100), 1), ZERO, RZ, D_MEM, OVFL),
    ("D +2^1100 RM", ext(P2(1100)), ZERO, RM, D_MEM, OVFL),
    ("D -2^1100 RP", ext(P2(1100), 1), ZERO, RP, D_MEM, OVFL),
    # FMOVE FPn,<ea> of an extended denormal or unnormal (unsupported data type)
    ("S +denormal RN", EDEN, ZERO, RN, S_MEM, UNSUPP),
    ("S +denormal RP", EDEN, ZERO, RP, S_MEM, UNSUPP),
    ("S -denormal RM", neg(EDEN), ZERO, RM, S_MEM, UNSUPP),
    ("S -denormal RZ", neg(EDEN), ZERO, RZ, S_MEM, UNSUPP),
    ("D +denormal RP", EDEN, ZERO, RP, D_MEM, UNSUPP),
    ("D -denormal RN", neg(EDEN), ZERO, RN, D_MEM, UNSUPP),
    ("X +denormal RN", EDEN, ZERO, RN, X_MEM, UNSUPP),
    ("X -denormal RZ", neg(EDEN), ZERO, RZ, X_MEM, UNSUPP),
    ("L +denormal RN", EDEN, ZERO, RN, L_MEM, UNSUPP),
    ("L +denormal RP", EDEN, ZERO, RP, L_MEM, UNSUPP),
    ("L -denormal RM", neg(EDEN), ZERO, RM, L_MEM, UNSUPP),
    ("W -denormal RM", neg(EDEN), ZERO, RM, W_MEM, UNSUPP),
    ("B +denormal RP", EDEN, ZERO, RP, B_MEM, UNSUPP),
    ("S unnormal 0.5 RN", U_HALF, ZERO, RN, S_MEM, UNSUPP),
    ("D unnormal 0.5 RN", U_HALF, ZERO, RN, D_MEM, UNSUPP),
    ("X unnormal 0.5 RN", U_HALF, ZERO, RN, X_MEM, UNSUPP),
    ("L unnormal 0.5 RN", U_HALF, ZERO, RN, L_MEM, UNSUPP),
    ("L unnormal 0.5 RP", U_HALF, ZERO, RP, L_MEM, UNSUPP),
    ("W unnormal -0.5 RM", neg(U_HALF), ZERO, RM, W_MEM, UNSUPP),
    ("S unnormal 2^-124 RN", U_124, ZERO, RN, S_MEM, UNSUPP),
    ("S unnormal 2^-144 RN", U_144, ZERO, RN, S_MEM, UNSUPP),
    ("S unnormal staying denormal RP", U_TINY, ZERO, RP, S_MEM, UNSUPP),
    ("X unnormal staying denormal RN", U_TINY, ZERO, RN, X_MEM, UNSUPP),
    # register destination (opclass 0), E1
    ("FMOVE.X sgl RN +A", ext(A_S), ZERO, RN | PSGL, MOVE, UNFL),
    ("FMOVE.X dbl RM -B", ext(B_D, 1), ZERO, RM | PDBL, MOVE, UNFL),
    ("FSMOVE RP -0.3*2^-149", ext(P2(-151) + P2(-153), 1), ZERO, RP, SMOVE, UNFL),
    ("FDMOVE RZ +B", ext(B_D), ZERO, RZ, DMOVE, UNFL),
    ("FABS sgl RZ -A", ext(A_S, 1), ZERO, RZ | PSGL, ABS, UNFL),
    ("FNEG dbl RN +B", ext(B_D), ZERO, RN | PDBL, NEG, UNFL),
    ("FMOVE.X sgl RN +2^140", ext(P2(140)), ZERO, RN | PSGL, MOVE, OVFL),
    ("FNEG dbl RM +2^1100", ext(P2(1100)), ZERO, RM | PDBL, NEG, OVFL),
    # register destination (opclass 0), E3
    ("FMUL ext RN tiny", ext(3 * P2(-10001)), ext(P2(-6400) * (1 + P2(-63))), RN, MUL, UNFL),
    ("FMUL sgl RN tiny", ext(P2(-100) * (1 + P2(-30))), ext(3 * P2(-41)), RN | PSGL, MUL, UNFL),
    ("FDIV ext RP tiny", ext(7 * P2(498)), ext(P2(-16000), 1), RP, DIV, UNFL),
    ("FSSQRT RN tiny", ext(3 * P2(-281)), ZERO, RN, SSQRT, UNFL),
    ("FDSQRT RZ tiny", ext(3 * P2(-2101)), ZERO, RZ, DSQRT, UNFL),
    # sqrt just above a tie of the denormalized single, 2.5*2^-149: rounded to
    # 64 bits first it is the tie itself, so only the sticky bit rounds it up
    ("FSSQRT RN above a tie", ext((25 * 2 ** 59 + 1) * P2(-359)), ZERO, RN, SSQRT, UNFL),
    ("FDSQRT RN above a tie", ext((25 * 2 ** 59 + 1) * P2(-2209)), ZERO, RN, DSQRT, UNFL),
    ("FMUL ext RN huge", ext(P2(10000)), ext(P2(7000)), RN, MUL, OVFL),
    ("FMUL ext RZ -huge", ext(P2(10000)), ext(P2(7000), 1), RZ, MUL, OVFL),
]

RUNS = [
    # name, extra config lines, checked
    ("68040 default", ["fpu_strict=false"], True),
    ("68040 default strict", ["fpu_strict=true"], True),
    ("68040 exact", ["fpu_core=exact", "fpu_strict=false"], True),
    ("68040 fpu_softfloat", ["fpu_softfloat=true", "fpu_strict=false"], True),
    ("68040 host", ["fpu_core=host", "fpu_strict=false"], False),
]

failures = []


def check(name, condition, detail=""):
    print(("ok   " if condition else "FAIL ") + name + (f" ({detail})" if detail else ""), flush=True)
    if not condition:
        failures.append(name)


# ---------------------------------------------------------------- values

def value_of(op):
    """(sign, exact magnitude) of an extended operand; Motorola extended:
    exponent 0 is 2^-16383 like exponent 1 less one, no hidden bit."""
    sign = op[0] >> 31
    ex = (op[0] >> 16) & 0x7fff
    m = (op[1] << 32) | op[2]
    return sign, Fraction(m) * P2(ex - 0x3fff - 63)


def ilog2(v):
    e = v.numerator.bit_length() - v.denominator.bit_length()
    return e - 1 if P2(e) > v else e


def round_mag(q, sign, mode):
    """Round a nonnegative Fraction q to an integer by the FPCR mode."""
    fl = q.numerator // q.denominator
    frac = q - fl
    if frac == 0:
        return fl
    up = {RZ: False, RM: bool(sign), RP: not sign}.get(mode)
    if up is None:
        up = frac > Fraction(1, 2) or (frac == Fraction(1, 2) and fl & 1)
    return fl + 1 if up else fl


FORMATS = {  # precision in bits, minimum normal exponent, maximum exponent
    "S": (24, -126, 127), "D": (53, -1022, 1023), "X": (64, -16383, 16383)}


def ieee_round(sign, v, fmt, mode):
    """(kind, magnitude) of v rounded to the format: 'zero', 'num', 'inf'."""
    p, emin, emax = FORMATS[fmt]
    if v == 0:
        return "zero", Fraction(0)
    e = max(ilog2(v), emin)
    q = P2(e - (p - 1))
    r = round_mag(v / q, sign, mode) * q
    big = (P2(p) - 1) * P2(emax - (p - 1))
    if r > big:
        to_inf = {RN: True, RZ: False, RM: bool(sign), RP: not sign}[mode]
        return ("inf", None) if to_inf else ("num", big)
    return ("zero" if r == 0 else "num"), r


def bits_of(sign, kind, mag, fmt):
    """IEEE single/double bit pattern."""
    p, emin, _ = FORMATS[fmt]
    ebits, width = (8, 32) if fmt == "S" else (11, 64)
    out = sign << (width - 1)
    if kind == "inf":
        return out | (((1 << ebits) - 1) << (p - 1))
    if kind == "zero":
        return out
    e = ilog2(mag)
    if e < emin:
        return out | int(mag / P2(emin - (p - 1)))
    return out | ((e - emin + 1) << (p - 1)) | (int(mag / P2(e - (p - 1))) - (1 << (p - 1)))


def int_round(sign, v, mode, nbytes):
    n = round_mag(v, sign, mode)
    n = -n if sign else n
    return n & ((1 << (8 * nbytes)) - 1)


def precision(fpcr, kind):
    if kind == SMOVE or kind == SSQRT:
        return "S"
    if kind == DMOVE or kind == DSQRT:
        return "D"
    return {0x00: "X", PSGL: "S", PDBL: "D"}[fpcr & 0xc0]


def exact_result(op1, op2, kind):
    """(sign, exact magnitude, or None when not exact (square root))."""
    s1, v1 = value_of(op1)
    s2, v2 = value_of(op2)
    if kind in (MOVE, SMOVE, DMOVE) or kind in OPCLASS3:
        return s1, v1
    if kind == ABS:
        return 0, v1
    if kind == NEG:
        return s1 ^ 1, v1
    if kind == MUL:
        return s1 ^ s2, v1 * v2
    if kind == DIV:
        return s1 ^ s2, v2 / v1
    return s1, None


def sqrt_floor(v, scale_bits):
    """floor(sqrt(v) * 2^scale_bits) and whether it is exact."""
    n = v * P2(2 * scale_bits)
    i = n.numerator // n.denominator
    r = int(i ** 0.5)
    while r * r > i:
        r -= 1
    while (r + 1) * (r + 1) <= i:
        r += 1
    return r, r * r == n


def expected(case):
    """What an FPSP-backed 68040 must leave: ('mem', bytes...) or ('reg', sign, kind, mag)."""
    name, op1, op2, fpcr, kind, _ = case
    mode = fpcr & 0x30
    if kind in OPCLASS3:
        sign, v = value_of(op1)
        if kind in (S_MEM, D_MEM):
            fmt = "S" if kind == S_MEM else "D"
            return ("bits", bits_of(sign, *ieee_round(sign, v, fmt, mode), fmt))
        if kind == X_MEM:
            return ("reg", sign, "zero" if v == 0 else "num", v)
        nbytes = {L_MEM: 4, W_MEM: 2, B_MEM: 1}[kind]
        return ("int", int_round(sign, v, mode, nbytes))
    fmt = precision(fpcr, kind)
    sign, v = exact_result(op1, op2, kind)
    if v is None:  # square root: enough bits for a correct rounding
        s1, v1 = value_of(op1)
        p, emin, _ = FORMATS[fmt]
        e = ilog2(v1) // 2
        scale = max(-e, -emin) + p + 8
        r, exact = sqrt_floor(v1, scale)
        v = (Fraction(r) + (0 if exact else Fraction(1, 2))) / P2(scale)
    k, mag = ieee_round(sign, v, fmt, mode)
    return ("reg", sign, k, mag)


# ---------------------------------------------------------------- frames

def frame_fields(frame):
    """Fields of an FSAVE frame (bytes) by their offsets from its end (M68040 FPSP fpsp.h)."""
    size = frame[1] + 4

    def at(off, n):
        return int.from_bytes(frame[size + off:size + off + n], "big")

    stag_byte, e_byte = at(-40, 1), at(-28, 1)
    f = {
        "version": frame[0], "size": size,
        "stag": stag_byte & 0xe0, "ete15": (stag_byte >> 4) & 1,
        "grs": ((stag_byte & 3) << 1) | (at(-39, 1) >> 7),
        "cmdreg1b": at(-36, 2), "dtag": at(-32, 1) & 0xe0, "fpte15": (at(-32, 1) >> 4) & 1,
        "wbte15": (at(-31, 1) >> 4) & 1,
        "e1": (e_byte >> 2) & 1, "e3": (e_byte >> 1) & 1, "t": (at(-27, 1) >> 4) & 1,
        "fptemp": (at(-24, 4), at(-20, 4), at(-16, 4)), "etemp": (at(-12, 4), at(-8, 4), at(-4, 4)),
    }
    if size == 0x64:
        f["cmdreg3b"] = at(-48, 2)
        f["wbtemp"] = (at(-76, 4), at(-72, 4), at(-68, 4))
    return f


def cmdreg3b_of(ext_word):
    """CMDREG1B to CMDREG3B (MC68040UM figure 9-11, gen_except.sa unsE3)."""
    return (ext_word & 0x3c3) | ((ext_word & 0x038) >> 1) | ((ext_word & 0x004) << 3)


# ---------------------------------------------------------------- FPSP model
# Operands in the FPSP's internal form: (sign, exponent as an int, 64-bit mantissa).

def internal(op):
    return op[0] >> 31, (op[0] >> 16) & 0x7fff, (op[1] << 32) | op[2]


def g_rndpr(f, fpcr):
    """util.sa g_rndpr: rounding precision 0 ext, 1 sgl, 2 dbl."""
    if not f["e3"] and f["cmdreg1b"] >> 13 == 3:
        return {1: 1, 5: 2}.get((f["cmdreg1b"] >> 10) & 7, 0)  # g_dfmtou
    if f["e3"]:
        c = f["cmdreg3b"]
        if (c >> 5) & 3 == 2:
            return 1
        if (c >> 5) & 3 == 3:
            return 2
        if c & 0x7f in (0x33, 0x30):
            return 0
    else:
        c = f["cmdreg1b"]
        if c & 0x44 == 0x40:
            return 1
        if c & 0x44 == 0x44:
            return 2
        if c & 0x7f in (0x27, 0x24):
            return 0
    return (fpcr >> 6) & 3


def dnrm_lp(ex, m, thresh, grs):
    """round.sa dnrm_lp: shift right to the threshold; returns (ex, m, grs)."""
    d = thresh - ex
    if d <= 0:
        return ex, m, grs
    x = (m << 3) | grs
    new = x >> (d + 3)
    g = (x >> (d + 2)) & 1
    r = (x >> (d + 1)) & 1
    s = 1 if (x & ((1 << (d + 1)) - 1)) or grs else 0
    return thresh, new, (g << 2) | (r << 1) | s


def denorm(ex, m, prec, grs):
    """round.sa denorm (with dnrm_lp)."""
    ex &= 0x7fff
    if ex & 0x4000:
        ex -= 0x8000  # sign extend exponents $4000-$7fff
    if prec == 0:
        return dnrm_lp(ex, m, 0, grs)
    thresh = 0x3f81 if prec == 1 else 0x3c01
    if thresh - ex >= 67:  # chk_stky
        return thresh, 0, 1 if m else 0
    return dnrm_lp(ex, m, thresh, grs)


def round_op(sign, ex, m, prec, mode, grs):
    """round.sa round: (ex, m) rounded to the precision (64, 24 or 53 bits)."""
    k = {0: 0, 1: 40, 2: 11}[prec]
    if k:
        g, r = (m >> (k - 1)) & 1, (m >> (k - 2)) & 1
        s = 1 if (m & ((1 << (k - 2)) - 1)) or grs else 0
    else:
        g, r, s = (grs >> 2) & 1, (grs >> 1) & 1, grs & 1
    m &= ~((1 << k) - 1) & MASK64
    if g or r or s:
        add = {RN: g, RZ: 0, RM: sign, RP: 1 - sign}[mode]
        if add:
            m += 1 << k
            if mode == RN and not (r or s):
                m &= ~(1 << k)
            if m >> 64:
                m, ex = 1 << 63, ex + 1
    return ex, m


def dest_sgl(sign, ex, m):
    """x_store.sa dest_sgl."""
    d0 = (ex - 0x3fff) & 0xffff
    if d0 == 0x4000:
        return (sign << 31) | 0x7f800000
    d0 = (((d0 + 0x7f) & 0xffff) << 23) & 0xffffffff
    return d0 | (sign << 31) | ((m >> 40) & 0x7fffff)


def dest_dbl(sign, ex, m):
    """x_store.sa dest_dbl."""
    d0 = (ex - 0x3fff) & 0xffff
    if d0 == 0x4000:
        return (sign << 63) | (0x7ff << 52)
    d0 = (((d0 + 0x3ff) & 0xffff) << 20) & 0xffffffff
    hi = d0 | (sign << 31) | ((m >> 43) & 0xfffff)
    lo = (m >> 11) & 0xffffffff
    return (hi << 32) | lo


def reg_value(sign, ex, m):
    """An FP register written by fmovem.x of the internal operand."""
    v = Fraction(m) * P2((ex & 0x7fff) - 0x3fff - 63)
    return ("reg", sign, "zero" if v == 0 else "num", v)


def fpsp_unfl(f, fpcr):
    """x_unfl.sa unf_res: the stored result."""
    mode = fpcr & 0x30
    prec = g_rndpr(f, fpcr)
    if f["e3"]:
        op = internal(f["wbtemp"])
        dprec = prec
        if f["cmdreg3b"] & 0x7f in (0x30, 0x33):  # fsgldiv/fsglmul: denormalize as ext, round sgl
            dprec, prec = 0, 1
        grs = f["grs"]
    else:
        op, dprec, grs = internal(f["fptemp"]), prec, 0
    sign, ex, m = op
    ex, m, grs = denorm(ex, m, dprec, grs)
    ex, m = round_op(sign, ex, m, prec, mode, grs)
    if not f["e3"] and f["cmdreg1b"] >> 13 == 3:  # opc011
        fmt = (f["cmdreg1b"] >> 10) & 7
        if fmt in (1, 5) and not (m >> 63):
            ex -= 1
        if fmt == 1:
            return ("bits", dest_sgl(sign, ex, m))
        if fmt == 5:
            return ("bits", dest_dbl(sign, ex, m))
        return reg_value(sign, ex, m)
    return reg_value(sign, ex, m)


LARGEST = {0: (0x7ffe, MASK64), 1: (0x407e, 0xffffff0000000000), 2: (0x43fe, 0xfffffffffffff800)}


def fpsp_ovfl(f, fpcr):
    """x_ovfl.sa ovf_adj (util.sa ovf_r_x2/ovf_r_x3, ovf_res) and store."""
    mode = fpcr & 0x30
    sign = (f["wbtemp"] if f["e3"] else f["etemp"])[0] >> 31
    opclass3 = not f["e3"] and f["cmdreg1b"] >> 13 == 3
    if opclass3:
        prec = {1: 1, 5: 2}.get((f["cmdreg1b"] >> 10) & 7, 0)
    elif f["e3"]:
        c = f["cmdreg3b"]
        prec = {0x40: 1, 0x60: 2}.get(c & 0x60, -1)
        if prec < 0:
            prec = 0 if c & 0x7f in (0x33, 0x30) else (fpcr >> 6) & 3
    else:
        c = f["cmdreg1b"]
        prec = {0x40: 1, 0x44: 2}.get(c & 0x44, -1)
        if prec < 0:
            prec = 0 if c & 0x7f in (0x27, 0x24) else (fpcr >> 6) & 3
    to_inf = {RN: True, RZ: False, RM: bool(sign), RP: not sign}[mode]
    ex, m = (0x7fff, 0) if to_inf else LARGEST[prec]
    if opclass3:
        fmt = (f["cmdreg1b"] >> 10) & 7
        if fmt == 1:
            return ("bits", dest_sgl(sign, ex, m))
        if fmt == 5:
            return ("bits", dest_dbl(sign, ex, m))
    if ex == 0x7fff:
        return ("reg", sign, "inf", None)
    return reg_value(sign, ex, m)


def nrm_zero(ex, m):
    """round.sa nrm_zero: normalize until the msb is set or the exponent is 0."""
    if m == 0:
        return 0, 0
    lz = 64 - m.bit_length()
    if ex >= 64 or ex >= lz:
        return ex - lz, (m << lz) & MASK64
    return 0, (m << ex) & MASK64


def fpsp_unsupp_out(f, fpcr):
    """x_unsupp.sa for FMOVE FPn,<ea>: get_op.sa opclass3/mk_norm, res_func.sa mv_out."""
    mode = fpcr & 0x30
    sign, ex, m = internal(f["etemp"])
    stag = f["stag"]
    if ex != 0:  # src_ex_dnrm: an unnormal is normalized (uns_op3)
        ex, m = nrm_zero(ex, m)
        stag = 0x00 if m >> 63 else 0x80
    fmt = (f["cmdreg1b"] >> 10) & 7
    if fmt in (0, 4, 6):  # li, wi, bi
        nbytes = {0: 4, 4: 2, 6: 1}[fmt]
        if stag & 0x80:  # int_dnrm
            n = 0
            if mode == RM and sign:
                n = -1
            elif mode == RP and not sign:
                n = 1
            return ("int", n & ((1 << (8 * nbytes)) - 1))
        return ("int", int_round(sign, Fraction(m) * P2(ex - 0x3fff - 63), mode, nbytes))
    if fmt == 2:  # xp
        if stag & 0x80:  # xdnrm: stored as it is
            return reg_value(sign, ex, m)
        ex, m = round_op(sign, ex, m, 0, mode, 0)
        return reg_value(sign, ex, m)
    prec = 1 if fmt == 1 else 2
    lo, hi, catas = (0x3f81, 0x407e, 0x3f6a) if prec == 1 else (0x3c01, 0x43fe, 0x3bcd)
    dest = dest_sgl if prec == 1 else dest_dbl
    if stag & 0x80 or ex < catas:  # sp_catas/dp_catas: util.sa unf_sub
        small = {RN: False, RZ: False, RM: bool(sign), RP: not sign}[mode]
        m = (1 << 40 if prec == 1 else 1 << 11) if small else 0
        return ("bits", dest(sign, lo - 1, m))
    if ex < lo:  # sp_under/dp_under: dpspdnrm
        ex, m, grs = dnrm_lp(ex, m, lo, 0)
        ex, m = round_op(sign, ex, m, prec, mode, grs)
        return ("bits", dest(sign, ex - 1, m))
    if ex > hi:
        to_inf = {RN: True, RZ: False, RM: bool(sign), RP: not sign}[mode]
        ex, m = (0x7fff, 0) if to_inf else LARGEST[prec]
        return ("bits", dest(sign, ex, m))
    ex, m = round_op(sign, ex, m, prec, mode, 0)
    return ("bits", dest(sign, ex, m))


# ---------------------------------------------------------------- the run

def assemble(work):
    tools = ["m68k-linux-gnu-as", "m68k-linux-gnu-ld", "m68k-linux-gnu-objcopy", "m68k-linux-gnu-nm"]
    if not all(shutil.which(t) for t in tools):
        return None, None
    obj, elf, binf = (os.path.join(work, n) for n in ("rom.o", "rom.elf", "rom.bin"))
    subprocess.run([tools[0], "-m68040", "-o", obj, ROM_SOURCE], check=True)
    subprocess.run([tools[1], "-e", hex(ROM_BASE), f"-Ttext={ROM_BASE:#x}", "-o", elf, obj], check=True)
    subprocess.run([tools[2], "-O", "binary", elf, binf], check=True)
    syms = {}
    for line in subprocess.run([tools[3], elf], check=True, capture_output=True, text=True).stdout.splitlines():
        parts = line.split()
        if len(parts) == 3:
            syms[parts[2]] = int(parts[0], 16)
    with open(binf, "rb") as f:
        return f.read(), syms


def rom_image(work):
    code, syms = assemble(work)
    embedded = bytes.fromhex(ROM_HEX)
    if code is not None:
        check("embedded ROM bytes match tests/fpu_unfl040_rom.S", code == embedded,
              f"assembled {len(code)} bytes, embedded {len(embedded)}")
        check("embedded ROM labels match tests/fpu_unfl040_rom.S",
              all(syms.get(k) == v for k, v in LABELS.items()))
    else:
        print("note: no m68k-linux-gnu binutils; using the embedded ROM bytes")
        code = embedded
    base = LABELS["cases"] - ROM_BASE
    table = []
    for n in range(len(CASES)):
        w = [int.from_bytes(code[base + n * 32 + i * 4:base + n * 32 + i * 4 + 4], "big") for i in range(8)]
        table.append((tuple(w[0:3]), tuple(w[3:6]), w[6], w[7]))
    check("ROM case table matches CASES",
          table == [(op1, op2, fpcr, kind) for _, op1, op2, fpcr, kind, _ in CASES])
    path = os.path.join(work, "fpu_unfl040.rom")
    with open(path, "wb") as f:
        f.write(code + b"\0" * (ROM_SIZE - len(code)))
    return path


def table_lines():
    """The ROM's case table (for tests/fpu_unfl040_rom.S)."""
    out = []
    for name, op1, op2, fpcr, kind, _ in CASES:
        words = ", ".join(f"0x{w:08x}" for w in op1 + op2)
        out.append(f"\t.long\t{words}, 0x{fpcr:04x}, {kind}\t| {name}")
    return "\n".join(out)


def read_results(emu):
    out = []
    for n in range(len(CASES)):
        a = RESULTS + n * SLOT
        w = [emu.read32(a + i * 4) for i in range(10)]
        frame = b"".join(emu.read32(a + 0x40 + i * 4).to_bytes(4, "big") for i in range(25))
        out.append({"count": w[0], "vec": w[1], "dest": (w[2], w[3], w[4]), "fpsr": w[5],
                    "fp1": (w[6], w[7], w[8]), "hfpsr": w[9], "frame": frame})
    return out


def fmt(v):
    return " ".join(f"{w:08x}" for w in v)


def show(res):
    if res[0] == "bits":
        return f"{res[1]:x}"
    if res[0] == "int":
        return f"{res[1]:x}"
    _, sign, kind, mag = res
    if kind != "num":
        return ("-" if sign else "+") + kind
    e = ilog2(mag)
    return ("-" if sign else "+") + f"{float(mag / P2(e)):.17g}*2^{e}"


def same(a, b):
    if a[0] != b[0]:
        return False
    if a[0] in ("bits", "int"):
        return a[1] == b[1]
    return a[1:] == b[1:]


def dest_store(kind, dest):
    if kind == S_MEM:
        return ("bits", dest[0])
    if kind == D_MEM:
        return ("bits", (dest[0] << 32) | dest[1])
    if kind == X_MEM:
        return reg_value(*internal(dest))
    if kind == L_MEM:
        return ("int", dest[0])
    if kind == W_MEM:
        return ("int", dest[0] >> 16)
    return ("int", dest[0] >> 24)


def unrounded(op1, op2, kind):
    """The exact intermediate as extended words with a 64-bit mantissa
    (truncated) and a 15-bit exponent, and whether bits were dropped."""
    sign, v = exact_result(op1, op2, kind)
    if v is None:
        s1, v1 = value_of(op1)
        e = ilog2(v1) // 2
        r, exact = sqrt_floor(v1, 70 - e)
        v = Fraction(r) / P2(70 - e)
        inexact = not exact
    else:
        inexact = False
    e = ilog2(v)
    q = v / P2(e - 63)
    m = q.numerator // q.denominator
    inexact = inexact or q.denominator != 1
    return ((sign << 31) | (((e + 0x3fff) & 0x7fff) << 16), m >> 32, m & 0xffffffff), inexact


def ulp_up(img):
    """The extended image one unit up in the last mantissa place. The
    emulator's square root may leave its pre-rounding mantissa one above the
    truncated one; the dropped bits are below the FPSP's rounding point."""
    m = ((img[1] << 32) | img[2]) + 1
    return (img[0], m >> 32, m & 0xffffffff)


def judge(results):
    out = []
    for case, r in zip(CASES, results):
        name, op1, op2, fpcr, kind, vector = case
        want = expected(case)
        lines = [f"taken {r['count']}, vector word {r['vec']:04x}, destination {fmt(r['dest'])}, "
                 f"FPSR {r['fpsr']:08x}, FP1 {fmt(r['fp1'])}"]
        bad = []
        if r["count"] == 0:
            if vector is not None:
                bad.append(f"no exception, want vector {vector}")
            got = dest_store(kind, r["dest"]) if kind in OPCLASS3 else reg_value(*internal(r["fp1"]))
            lines.append(f"stored {show(got)}, want {show(want)}")
            if not same(got, want):
                bad.append(f"stored {show(got)}, want {show(want)}")
            out.append((name, not bad, bad, lines))
            continue
        vec = (r["vec"] & 0xfff) // 4
        if r["count"] != 1:
            bad.append(f"{r['count']} exceptions")
        if vector is not None and vec != vector:
            bad.append(f"vector {vec}, want {vector}")
        f = frame_fields(r["frame"])
        lines.append(f"frame {r['frame'][:4].hex()} E1 {f['e1']} E3 {f['e3']} T {f['t']} STAG {f['stag']:02x} "
                     f"ETE15 {f['ete15']} DTAG {f['dtag']:02x} FPTE15 {f['fpte15']} WBTE15 {f['wbte15']} "
                     f"GRS {f['grs']:03b} CMDREG1B {f['cmdreg1b']:04x} FPTEMP {fmt(f['fptemp'])} "
                     f"ETEMP {fmt(f['etemp'])}" + (f" CMDREG3B {f['cmdreg3b']:04x} WBTEMP {fmt(f['wbtemp'])}"
                                                   if "wbtemp" in f else "") + f", handler FPSR {r['hfpsr']:08x}")
        e3 = kind in E3_OPS
        busy = vec == UNSUPP or e3
        if f["version"] != 0x41 or f["size"] != (0x64 if busy else 0x34):
            bad.append(f"frame {f['version']:02x}/{f['size']:02x}, want 41/{0x64 if busy else 0x34:02x}")
        elif vec == UNSUPP:
            if (f["t"], f["e3"], f["cmdreg1b"]) != (1, 0, EXT[kind]):
                bad.append("T/E3/CMDREG1B wrong")
            if f["stag"] != 0x80 or f["etemp"] != op1:
                bad.append(f"STAG {f['stag']:02x} ETEMP {fmt(f['etemp'])}, want 80 {fmt(op1)}")
        elif e3:
            if (f["e3"], f["e1"], f["cmdreg3b"]) != (1, 0, cmdreg3b_of(EXT[kind])):
                bad.append(f"E3/E1/CMDREG3B wrong, want 1/0/{cmdreg3b_of(EXT[kind]):04x}")
            img, inexact = unrounded(op1, op2, kind)
            if vec == UNFL:
                if f["wbtemp"] != img and not (kind in (SSQRT, DSQRT) and f["wbtemp"] == ulp_up(img)):
                    bad.append(f"WBTEMP {fmt(f['wbtemp'])}, want {fmt(img)}")
                if f["wbte15"] != 1 or (inexact and not f["grs"]):
                    bad.append(f"WBTE15 {f['wbte15']} GRS {f['grs']:03b}, want 1 and sticky for dropped bits")
            elif f["wbtemp"][0] >> 31 != img[0] >> 31 or f["wbte15"] != 0:
                bad.append("WBTEMP sign or WBTE15 wrong")
        else:
            t = 1 if kind in OPCLASS3 else 0
            if (f["e1"], f["e3"], f["t"], f["cmdreg1b"], f["stag"]) != (1, 0, t, EXT[kind], 0):
                bad.append(f"E1/E3/T/CMDREG1B/STAG wrong, want 1/0/{t}/{EXT[kind]:04x}/00")
            img, _ = unrounded(op1, op2, kind)
            if vec == UNFL and f["fptemp"] != img:
                bad.append(f"FPTEMP {fmt(f['fptemp'])}, want {fmt(img)}")
            if vec == OVFL and f["etemp"][0] >> 31 != img[0] >> 31:
                bad.append("ETEMP sign wrong")
        if vec in (UNFL, OVFL, UNSUPP) and f["version"] == 0x41 and (not f["e3"] or f["size"] == 0x64):
            model = {UNFL: fpsp_unfl, OVFL: fpsp_ovfl, UNSUPP: fpsp_unsupp_out}[vec]
            got = model(f, fpcr)
            lines.append(f"FPSP would store {show(got)}, want {show(want)}")
            if not same(got, want):
                bad.append(f"FPSP would store {show(got)}, want {show(want)}")
        if kind in OPCLASS3 and vec in (UNFL, OVFL):
            lines.append(f"(before the FPSP the destination holds {show(dest_store(kind, r['dest']))})")
        out.append((name, not bad, bad, lines))
    return out


def run_one(binary, env, work, rom, name, extra):
    tag = re.sub(r"[^A-Za-z0-9]+", "_", name)
    cfg = write_config(work, tag, rom, "68040", "68040", extra)
    emu = Emulator(binary, env, cfg, work, tag)
    try:
        emu.wait_done()
        return read_results(emu)
    finally:
        emu.quit()


def self_check():
    """The models against values worked out by hand from the sources."""
    # x_unfl.sa with FPTEMP = 2^-150: denormalized by 25 to $3f81, RN tie to even: +0
    f = {"e3": 0, "cmdreg1b": 0x6400, "fptemp": ext(P2(-150)), "grs": 0}
    ok = fpsp_unfl(f, RN) == ("bits", 0) and fpsp_unfl(f, RP) == ("bits", 1)
    # FPTEMP zero (a frame without the operand): +0 whatever the value
    f0 = dict(f, fptemp=ZERO)
    ok = ok and fpsp_unfl(f0, RP) == ("bits", 0)
    # 2^-126(1-2^-30) RN rounds up to the smallest normal, 00800000; RZ 007fffff
    f1 = dict(f, fptemp=ext(P2(-126) * (1 - P2(-30))))
    ok = ok and fpsp_unfl(f1, RN) == ("bits", 0x00800000) and fpsp_unfl(f1, RZ) == ("bits", 0x007fffff)
    # unf_sub: smallest single/double denormals
    fu = {"stag": 0x80, "cmdreg1b": 0x6400, "etemp": EDEN}
    ok = ok and fpsp_unsupp_out(fu, RP) == ("bits", 1)
    ok = ok and fpsp_unsupp_out(dict(fu, cmdreg1b=0x7400, etemp=neg(EDEN)), RM) == ("bits", (1 << 63) | 1)
    check("FPSP model gives the hand-worked results (2^-150 tie, zero FPTEMP, catastrophic underflow)", ok)


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--table":
        print(table_lines())
        return
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    binary = sys.argv[1]
    work = tempfile.mkdtemp(prefix="amiberry-unfl040-")
    env = dict(os.environ)
    # headless: no display, no session bus (a file dialog cannot reach the desktop)
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "AMIBERRY_CONFIG_DIR"):
        env.pop(var, None)
    env.update({"HOME": work, "XDG_RUNTIME_DIR": work, "XDG_CONFIG_HOME": os.path.join(work, "config"),
                "XDG_DATA_HOME": os.path.join(work, "data"), "AMIBERRY_HOME_DIR": os.path.join(work, "home"),
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + os.path.join(work, "no-session-bus"),
                "SDL_VIDEODRIVER": "offscreen", "SDL_AUDIODRIVER": "dummy"})
    keep = os.environ.get("FPU_UNFL040_TEST_KEEP")
    try:
        self_check()
        rom = rom_image(work)
        for name, extra, checked in RUNS:
            results = run_one(binary, env, work, rom, name, extra)
            judged = judge(results)
            if not checked:
                for cname, ok, bad, lines in judged:
                    print(f"note {name}: {cname}: " + ("as an FPSP-backed 68040" if ok else "differs: " + "; ".join(bad)))
                continue
            for cname, ok, bad, lines in judged:
                check(f"{name}: {cname}", ok)
                for line in lines:
                    print(f"     {name}: {cname}: {line}")
                for line in bad:
                    print(f"     {name}: {cname}: wrong: {line}")
    finally:
        if keep:
            print("kept", work)
        else:
            shutil.rmtree(work, ignore_errors=True)

    if failures:
        sys.exit(f"{len(failures)} 68040 UNFL/OVFL/unsupported data type check(s) failed")
    print("68040 UNFL/OVFL/unsupported data type frame behavioral test passed")


LABELS = {"cases": 0xf802ec}
ROM_HEX = (
    "11144ef900f800d000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000046fc270041f900bfe001117c0003020010bc00024ff90001f00070004e7b0801"
    "42b90000fff042b90000fff441f900040000323c1fff429851c9fffc41f8000043fa0186323c00ff20c951c9fffc41f8"
    "00c043fa012a720720c951c9fffc47fa01bc4bf90004000043f90003f800202b001c6b0000fef23c900000000000f213"
    "d080f22bd040000c223c5a5a5a5a22812341000423410008f22b90000018f23c88000000000041fa013820700c004ed0"
    "f21164004e716000008af21174004e7160000080f21168004e7160000076f21160004e716000006cf21170004e716000"
    "0062f21178004e7160000058f20000804e716000004ef20000c04e7160000044f20000c44e716000003af20000984e71"
    "60000030f200009a4e7160000026f20000a34e716000001cf20000a04e7160000012f20000c14e7160000008f20000c5"
    "4e71f22da8000014f23c900000000000f22df04000182b5100082b690004000c2b69000800104bed010047eb00206000"
    "fefe23fc600df00d0000fff460fe48e780a041f90003f0007018429851c8fffc41f90003f000f3105295302f00120280"
    "0000ffff2b400004f22da800002445ed0040701824d851c8fffc2f7c00f80212000e4cdf05014e73302f000602800000"
    "0fff0080dead000023c00000fff060fe00f8018000f8018a00f8019400f8019e00f801a800f801b200f801bc00f801c6"
    "00f801d000f801da00f801e400f801ee00f801f800f8020200f8020c3f7a000084000000008000000000000000000000"
    "0000000000000000000000003f7a0000840000000080000000000000000000000000000000000010000000003f7a0000"
    "840000000080000000000000000000000000000000000020000000003f7a000084000000008000000000000000000000"
    "000000000000003000000000bf7a000084000000008000000000000000000000000000000000000000000000bf7a0000"
    "84000000008000000000000000000000000000000000001000000000bf7a000084000000008000000000000000000000"
    "000000000000002000000000bf7a0000840000000080000000000000000000000000000000000030000000003f690000"
    "80000000000000000000000000000000000000000000000000000000bf69000080000000000000000000000000000000"
    "0000000000000000000000003f690000800000000000000000000000000000000000000000000030000000003f690000"
    "c00000000000000000000000000000000000000000000000000000003f37000080000000000000000000000000000000"
    "0000000000000000000000003f37000080000000000000000000000000000000000000000000003000000000bf370000"
    "80000000000000000000000000000000000000000000002000000000bf37000080000000000000000000000000000000"
    "0000000000000010000000003f800000fffffffc0000000000000000000000000000000000000000000000003f800000"
    "fffffffc0000000000000000000000000000000000000010000000003f73000080000000000000000000000000000000"
    "0000000000000000000000003f7a000084000000008000000000000000000000000000000000080000000000bf7a0000"
    "840000000080000000000000000000000000000000000220000000003f7a000084000000008000000000000000000000"
    "0000000000000a30000000003bdb0000900000000000000400000000000000000000000000000000000000013bdb0000"
    "900000000000000400000000000000000000000000000010000000013bdb000090000000000000040000000000000000"
    "0000000000000020000000013bdb000090000000000000040000000000000000000000000000003000000001bbdb0000"
    "90000000000000040000000000000000000000000000000000000001bbdb000090000000000000040000000000000000"
    "000000000000001000000001bbdb000090000000000000040000000000000000000000000000002000000001bbdb0000"
    "900000000000000400000000000000000000000000000030000000013bcc000080000000000000000000000000000000"
    "000000000000000000000001bbcc0000800000000000000000000000000000000000000000000000000000013bb30000"
    "80000000000000000000000000000000000000000000003000000001bbb3000080000000000000000000000000000000"
    "0000000000000020000000013c000000fffffffffffffff00000000000000000000000000000000000000001bbdb0000"
    "9000000000000004000000000000000000000000000008000000000140c70000c0000000000000000000000000000000"
    "00000000000000000000000040c70000c000000000000000000000000000000000000000000000100000000040c70000"
    "c000000000000000000000000000000000000000000000200000000040c70000c0000000000000000000000000000000"
    "000000000000003000000000c0c70000c0000000000000000000000000000000000000000000000000000000c0c70000"
    "c0000000000000000000000000000000000000000000001000000000c0c70000c0000000000000000000000000000000"
    "000000000000002000000000c0c70000c000000000000000000000000000000000000000000000300000000040c70000"
    "c0000000000000000000000000000000000000000000100000000000444b000080000000000000000000000000000000"
    "000000000000000000000001c44b000080000000000000000000000000000000000000000000001000000001444b0000"
    "80000000000000000000000000000000000000000000002000000001c44b000080000000000000000000000000000000"
    "000000000000003000000001000000000000000000012345000000000000000000000000000000000000000000000000"
    "000000000001234500000000000000000000000000000030000000008000000000000000000123450000000000000000"
    "000000000000002000000000800000000000000000012345000000000000000000000000000000100000000000000000"
    "000000000001234500000000000000000000000000000030000000018000000000000000000123450000000000000000"
    "000000000000000000000001000000000000000000012345000000000000000000000000000000000000000280000000"
    "000000000001234500000000000000000000000000000010000000020000000000000000000123450000000000000000"
    "000000000000000000000003000000000000000000012345000000000000000000000000000000300000000380000000"
    "000000000001234500000000000000000000000000000020000000038000000000000000000123450000000000000000"
    "00000000000000200000000400000000000000000001234500000000000000000000000000000030000000053fff0000"
    "400000000000000000000000000000000000000000000000000000003fff000040000000000000000000000000000000"
    "0000000000000000000000013fff0000400000000000000000000000000000000000000000000000000000023fff0000"
    "400000000000000000000000000000000000000000000000000000033fff000040000000000000000000000000000000"
    "000000000000003000000003bfff0000400000000000000000000000000000000000000000000020000000043f8a0000"
    "010000000000000000000000000000000000000000000000000000003f70000040000000000000000000000000000000"
    "000000000000000000000000000500000000000000000001000000000000000000000000000000300000000000050000"
    "000000000000000100000000000000000000000000000000000000023f7a000084000000008000000000000000000000"
    "000000000000004000000006bbdb00009000000000000004000000000000000000000000000000a000000006bf680000"
    "a00000000000000000000000000000000000000000000030000000073bdb000090000000000000040000000000000000"
    "000000000000001000000008bf7a0000840000000080000000000000000000000000000000000050000000093bdb0000"
    "9000000000000004000000000000000000000000000000800000000a408b000080000000000000000000000000000000"
    "000000000000004000000006444b00008000000000000000000000000000000000000000000000a00000000a18ef0000"
    "c00000000000000026ff00008000000000000001000000000000000b3f9b000080000002000000003fd70000c0000000"
    "00000000000000400000000b41f30000e000000000000000817f00008000000000000000000000300000000c3ee70000"
    "c000000000000000000000000000000000000000000000000000000d37cb0000c0000000000000000000000000000000"
    "00000000000000100000000e3ed70000c800000000000001000000000000000000000000000000000000000d379d0000"
    "c800000000000001000000000000000000000000000000000000000e670f000080000000000000005b57000080000000"
    "00000000000000000000000b670f00008000000000000000db5700008000000000000000000000100000000b00000000"
    "000000000000000000000000000000000000000000000000ffffffff"
)

if __name__ == "__main__":
    main()
