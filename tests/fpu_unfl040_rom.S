| Test Kickstart for the 68040 FSAVE frames of UNFL, OVFL and unsupported
| data type exceptions (tests/fpu_unfl040_test.py).
|
| A 512 KB ROM image for an A4000 with a 68040. Each case loads two
| extended operands into FP0 and FP1 with FMOVEM.X (no conversion, so
| denormals and unnormals stay as they are), sets FPCR and runs one
| instruction: FMOVE.{S,D,X,L,W,B} FP0,<ea> (opclass 3) or an opclass 0
| FP0,FP1 operation. No FPSP here: every floating-point exception vector
| goes to one handler that saves the FSAVE frame and resumes after the
| instruction. For each case in `cases` (0x20 bytes: operand 1, operand 2,
| FPCR, kind) one 0x100 slot at RESULTS:
|   +0x00  floating-point exceptions taken
|   +0x04  the exception frame's format/vector word
|   +0x08  the 12 destination bytes after the instruction (preset 5a)
|   +0x14  FPSR after the instruction
|   +0x18  FP1 after the instruction (FMOVEM.X)
|   +0x24  FPSR in the handler, after the FSAVE
|   +0x40  the first 0x64 bytes of the handler's FSAVE frame
| Kinds: 0 FMOVE.S, 1 FMOVE.D, 2 FMOVE.X, 3 FMOVE.L, 4 FMOVE.W, 5 FMOVE.B,
| all FP0 to memory; FP0,FP1 with 6 FMOVE.X, 7 FSMOVE, 8 FDMOVE, 9 FABS,
| 10 FNEG, 11 FMUL, 12 FDIV, 13 FSSQRT, 14 FDSQRT.
| DONE (0xfff4) is set to 0x600df00d at the end; UNEXP (0xfff0) is set by any
| other exception (vector offset in the low word) and the ROM stops.
|
| Build: m68k-linux-gnu-as -m68040 -o rom.o fpu_unfl040_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	STACKTOP, 0x1f000
	.set	RESULTS, 0x40000
	.set	DEST, 0x3f800
	.set	FSBUF, 0x3f000

	.text
	.org	0
	.word	0x1114		| initial SSP 0x11144ef9, initial PC = start
	.word	0x4ef9		| jmp start (absolute long)
	.long	start

	.org	0xd0
start:
	move.w	#0x2700,%sr
	lea	0xbfe001,%a0
	move.b	#3,0x200(%a0)		| CIA-A DDRA: OVL and LED outputs
	move.b	#2,(%a0)		| OVL off: chip RAM at 0
	lea	STACKTOP,%sp
	moveq	#0,%d0
	movec	%d0,%vbr
	clr.l	UNEXP
	clr.l	DONE

	| clear the result area
	lea	RESULTS,%a0
	move.w	#0x8000/4-1,%d1
1:	clr.l	(%a0)+
	dbra	%d1,1b

	| every vector to unexp, the floating-point ones (48-55) to fph
	lea	0,%a0
	lea	unexp,%a1
	move.w	#255,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b
	lea	48*4,%a0
	lea	fph,%a1
	moveq	#7,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b

	lea	cases,%a3
	lea	RESULTS,%a5
	lea	DEST,%a1
loop:
	move.l	28(%a3),%d0
	bmi	end
	fmove.l	#0,%fpcr
	fmovem.x (%a3),%fp0
	fmovem.x 12(%a3),%fp1
	move.l	#0x5a5a5a5a,%d1
	move.l	%d1,(%a1)
	move.l	%d1,4(%a1)
	move.l	%d1,8(%a1)
	fmove.l	24(%a3),%fpcr
	fmove.l	#0,%fpsr
	lea	ops,%a0
	move.l	(%a0,%d0.l*4),%a0
	jmp	(%a0)

op_s:	fmove.s	%fp0,(%a1)
	nop
	bra	after
op_d:	fmove.d	%fp0,(%a1)
	nop
	bra	after
op_x:	fmove.x	%fp0,(%a1)
	nop
	bra	after
op_l:	fmove.l	%fp0,(%a1)
	nop
	bra	after
op_w:	fmove.w	%fp0,(%a1)
	nop
	bra	after
op_b:	fmove.b	%fp0,(%a1)
	nop
	bra	after
op_move: fmove.x %fp0,%fp1
	nop
	bra	after
op_smove: fsmove.x %fp0,%fp1
	nop
	bra	after
op_dmove: fdmove.x %fp0,%fp1
	nop
	bra	after
op_abs:	fabs.x	%fp0,%fp1
	nop
	bra	after
op_neg:	fneg.x	%fp0,%fp1
	nop
	bra	after
op_mul:	fmul.x	%fp0,%fp1
	nop
	bra	after
op_div:	fdiv.x	%fp0,%fp1
	nop
	bra	after
op_ssqrt: fssqrt.x %fp0,%fp1
	nop
	bra	after
op_dsqrt: fdsqrt.x %fp0,%fp1
	nop
after:
	fmove.l	%fpsr,0x14(%a5)
	fmove.l	#0,%fpcr
	fmovem.x %fp1,0x18(%a5)
	move.l	(%a1),8(%a5)
	move.l	4(%a1),12(%a5)
	move.l	8(%a1),16(%a5)
	lea	0x100(%a5),%a5
	lea	0x20(%a3),%a3
	bra	loop

end:
	move.l	#0x600df00d,DONE
2:	bra.s	2b

	| floating-point exception: count it, keep the frame word, the FSAVE
	| frame and FPSR, and return to `after` (pre- or post-instruction
	| alike) without FRESTORE
fph:
	movem.l	%d0/%a0/%a2,-(%sp)
	lea	FSBUF,%a0
	moveq	#24,%d0
1:	clr.l	(%a0)+
	dbra	%d0,1b
	lea	FSBUF,%a0
	fsave	(%a0)
	addq.l	#1,(%a5)
	move.w	12+6(%sp),%d0
	and.l	#0xffff,%d0
	move.l	%d0,4(%a5)
	fmove.l	%fpsr,0x24(%a5)
	lea	0x40(%a5),%a2
	moveq	#24,%d0
1:	move.l	(%a0)+,(%a2)+
	dbra	%d0,1b
	move.l	#after,12+2(%sp)
	movem.l	(%sp)+,%d0/%a0/%a2
	rte

unexp:
	move.w	6(%sp),%d0
	and.l	#0xfff,%d0
	or.l	#0xdead0000,%d0
	move.l	%d0,UNEXP
2:	bra.s	2b

	.balign	4
ops:
	.long	op_s, op_d, op_x, op_l, op_w, op_b, op_move, op_smove
	.long	op_dmove, op_abs, op_neg, op_mul, op_div, op_ssqrt, op_dsqrt

	| operand 1 (extended), operand 2 (extended), FPCR, kind
	.balign	4
cases:
	.long	0x3f7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S +A RN
	.long	0x3f7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0010, 0	| S +A RZ
	.long	0x3f7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0020, 0	| S +A RM
	.long	0x3f7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 0	| S +A RP
	.long	0xbf7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S -A RN
	.long	0xbf7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0010, 0	| S -A RZ
	.long	0xbf7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0020, 0	| S -A RM
	.long	0xbf7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 0	| S -A RP
	.long	0x3f690000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S +2^-150 RN (tie to 0)
	.long	0xbf690000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S -2^-150 RN (tie to 0)
	.long	0x3f690000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 0	| S +2^-150 RP
	.long	0x3f690000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S +3*2^-151 RN
	.long	0x3f370000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S +2^-200 RN (to 0)
	.long	0x3f370000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 0	| S +2^-200 RP
	.long	0xbf370000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0020, 0	| S -2^-200 RM
	.long	0xbf370000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0010, 0	| S -2^-200 RZ
	.long	0x3f800000, 0xfffffffc, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S +2^-126(1-2^-30) RN (to normal)
	.long	0x3f800000, 0xfffffffc, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0010, 0	| S +2^-126(1-2^-30) RZ
	.long	0x3f730000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S +2^-140 RN (exact)
	.long	0x3f7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0800, 0	| S +A RN, UNFL enabled
	.long	0xbf7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0220, 0	| S -A RM, INEX2 enabled
	.long	0x3f7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0a30, 0	| S +A RP, UNFL+INEX2 enabled
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0000, 1	| D +B RN
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0010, 1	| D +B RZ
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0020, 1	| D +B RM
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0030, 1	| D +B RP
	.long	0xbbdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0000, 1	| D -B RN
	.long	0xbbdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0010, 1	| D -B RZ
	.long	0xbbdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0020, 1	| D -B RM
	.long	0xbbdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0030, 1	| D -B RP
	.long	0x3bcc0000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 1	| D +2^-1075 RN (tie to 0)
	.long	0xbbcc0000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 1	| D -2^-1075 RN (tie to 0)
	.long	0x3bb30000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 1	| D +2^-1100 RP
	.long	0xbbb30000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0020, 1	| D -2^-1100 RM
	.long	0x3c000000, 0xffffffff, 0xfffffff0, 0x00000000, 0x00000000, 0x00000000, 0x0000, 1	| D +2^-1022(1-2^-60) RN (to normal)
	.long	0xbbdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0800, 1	| D -B RN, UNFL enabled
	.long	0x40c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S +1.5*2^200 RN
	.long	0x40c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0010, 0	| S +1.5*2^200 RZ
	.long	0x40c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0020, 0	| S +1.5*2^200 RM
	.long	0x40c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 0	| S +1.5*2^200 RP
	.long	0xc0c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S -1.5*2^200 RN
	.long	0xc0c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0010, 0	| S -1.5*2^200 RZ
	.long	0xc0c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0020, 0	| S -1.5*2^200 RM
	.long	0xc0c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 0	| S -1.5*2^200 RP
	.long	0x40c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x1000, 0	| S +1.5*2^200 RN, OVFL enabled
	.long	0x444b0000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 1	| D +2^1100 RN
	.long	0xc44b0000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0010, 1	| D -2^1100 RZ
	.long	0x444b0000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0020, 1	| D +2^1100 RM
	.long	0xc44b0000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 1	| D -2^1100 RP
	.long	0x00000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S +denormal RN
	.long	0x00000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0030, 0	| S +denormal RP
	.long	0x80000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0020, 0	| S -denormal RM
	.long	0x80000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0010, 0	| S -denormal RZ
	.long	0x00000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0030, 1	| D +denormal RP
	.long	0x80000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0000, 1	| D -denormal RN
	.long	0x00000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0000, 2	| X +denormal RN
	.long	0x80000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0010, 2	| X -denormal RZ
	.long	0x00000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0000, 3	| L +denormal RN
	.long	0x00000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0030, 3	| L +denormal RP
	.long	0x80000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0020, 3	| L -denormal RM
	.long	0x80000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0020, 4	| W -denormal RM
	.long	0x00000000, 0x00000000, 0x00012345, 0x00000000, 0x00000000, 0x00000000, 0x0030, 5	| B +denormal RP
	.long	0x3fff0000, 0x40000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S unnormal 0.5 RN
	.long	0x3fff0000, 0x40000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 1	| D unnormal 0.5 RN
	.long	0x3fff0000, 0x40000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 2	| X unnormal 0.5 RN
	.long	0x3fff0000, 0x40000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 3	| L unnormal 0.5 RN
	.long	0x3fff0000, 0x40000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 3	| L unnormal 0.5 RP
	.long	0xbfff0000, 0x40000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0020, 4	| W unnormal -0.5 RM
	.long	0x3f8a0000, 0x01000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S unnormal 2^-124 RN
	.long	0x3f700000, 0x40000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 0	| S unnormal 2^-144 RN
	.long	0x00050000, 0x00000000, 0x00000001, 0x00000000, 0x00000000, 0x00000000, 0x0030, 0	| S unnormal staying denormal RP
	.long	0x00050000, 0x00000000, 0x00000001, 0x00000000, 0x00000000, 0x00000000, 0x0000, 2	| X unnormal staying denormal RN
	.long	0x3f7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0040, 6	| FMOVE.X sgl RN +A
	.long	0xbbdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x00a0, 6	| FMOVE.X dbl RM -B
	.long	0xbf680000, 0xa0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0030, 7	| FSMOVE RP -0.3*2^-149
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0010, 8	| FDMOVE RZ +B
	.long	0xbf7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0050, 9	| FABS sgl RZ -A
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0080, 10	| FNEG dbl RN +B
	.long	0x408b0000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0040, 6	| FMOVE.X sgl RN +2^140
	.long	0x444b0000, 0x80000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x00a0, 10	| FNEG dbl RM +2^1100
	.long	0x18ef0000, 0xc0000000, 0x00000000, 0x26ff0000, 0x80000000, 0x00000001, 0x0000, 11	| FMUL ext RN tiny
	.long	0x3f9b0000, 0x80000002, 0x00000000, 0x3fd70000, 0xc0000000, 0x00000000, 0x0040, 11	| FMUL sgl RN tiny
	.long	0x41f30000, 0xe0000000, 0x00000000, 0x817f0000, 0x80000000, 0x00000000, 0x0030, 12	| FDIV ext RP tiny
	.long	0x3ee70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 13	| FSSQRT RN tiny
	.long	0x37cb0000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0010, 14	| FDSQRT RZ tiny
	.long	0x3ed70000, 0xc8000000, 0x00000001, 0x00000000, 0x00000000, 0x00000000, 0x0000, 13	| FSSQRT RN above a tie
	.long	0x379d0000, 0xc8000000, 0x00000001, 0x00000000, 0x00000000, 0x00000000, 0x0000, 14	| FDSQRT RN above a tie
	.long	0x670f0000, 0x80000000, 0x00000000, 0x5b570000, 0x80000000, 0x00000000, 0x0000, 11	| FMUL ext RN huge
	.long	0x670f0000, 0x80000000, 0x00000000, 0xdb570000, 0x80000000, 0x00000000, 0x0010, 11	| FMUL ext RZ -huge
	.long	0, 0, 0, 0, 0, 0, 0, -1
