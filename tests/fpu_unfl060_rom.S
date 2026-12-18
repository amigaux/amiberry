| Test Kickstart for when the 68060 takes an OVFL or UNFL exception the FPCR
| does not enable (tests/fpu_unfl060_test.py); also run on a 68040.
|
| A 512 KB ROM image for an A4000 with a 68060 or a 68040. It turns the
| overlay off and enables the 68060 FPU (PCR; skipped on the 68040). Each
| case loads two extended operands into FP0 and FP1 with FMOVEM.X, sets FPCR
| and jumps to one of the sequences below: the floating-point instruction
| (4 bytes), MOVEQ #1,D1, ADDQ.L #1,D1, then the next floating-point
| instruction at +8 (no NOP in between: NOP synchronizes the pipeline). No
| FPSP here: every floating-point exception vector goes to one handler that
| records the exception and resumes at `after`. For each case in `cases`
| (0x20 bytes: operand 1, operand 2, FPCR, kind) one 0x40 slot at RESULTS:
|   +0x00  floating-point exceptions taken
|   +0x04  the exception frame's format/vector word
|   +0x08  the stacked PC minus the address of the instruction
|   +0x0c  D1 in the handler (0 before the MOVEQ, 2 after the ADDQ)
|   +0x10  FPIAR in the handler, after its FSAVE, minus that address
|   +0x14  the first long word of the handler's FSAVE frame
|   +0x18  the effective address of a format $3 frame (0 otherwise)
|   +0x1c  the first long word of the FSAVE at +8 (kind 1; 0 otherwise)
|   +0x20  FPSR after the sequence
|   +0x24  FP0 after the sequence (FMOVEM.X)
|   +0x30  the long word at the FMOVE destination (preset 5a5a5a5a)
| Kinds: 0 FMUL.X FP1,FP0 then FMOVE.X FP0,FP2; 1 FMUL.X FP1,FP0 then
| FSAVE; 2 FMOVE.S FP0,<mem> then FMOVE.X FP0,FP2; 3 FDIV.X FP1,FP0 then
| FMOVE.X FP0,FP2; 4 FMOVE.X FP0,FP0 then FSAVE, then FMOVEM.X FP0,<mem>;
| 5 FMOVE.X FP0,FP0 then FMOVEM.X FP0,<mem>; 6 FMOVE.X <mem>,FP0 (operand 1)
| then FMOVE.X FP0,FP2; 7 FMOVE.X <mem>,FP0 (operand 2) then FMOVEM.X
| FP0,<mem>, the sequence the M68060SP's FMOD/FREM use for an infinite
| divisor (smod_nrm/srem_nrm, with the caller's FPCR).
| DONE (0xfff4) is set to 0x600df00d at the end; UNEXP (0xfff0) is set by any
| other exception (vector offset in the low word) and the ROM stops.
|
| Build: m68k-linux-gnu-as -m68040 -o rom.o fpu_unfl060_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	OPADDR, 0xfff8
	.set	STACKTOP, 0x1f000
	.set	RESULTS, 0x40000
	.set	DEST, 0x3f800
	.set	FSBUF, 0x3f000
	.set	INLSAVE, 0x3e000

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
	move.w	#0x1000/4-1,%d1
1:	clr.l	(%a0)+
	dbra	%d1,1b

	| every vector to unexp
	lea	0,%a0
	lea	unexp,%a1
	move.w	#255,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b

	| 68060: clear PCR DFP, the FPU is disabled at reset. MOVEC PCR is an
	| illegal instruction on the 68040; that handler skips it.
	lea	skip4,%a1
	move.l	%a1,0x10
	moveq	#0,%d0
	.word	0x4e7a, 0x0808		| movec %pcr,%d0
	bclr	#1,%d0
	.word	0x4e7b, 0x0808		| movec %d0,%pcr
	lea	unexp,%a1
	move.l	%a1,0x10

	| the floating-point vectors (48-55) to fph
	lea	48*4,%a0
	lea	fph,%a1
	moveq	#7,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b

	lea	cases,%a3
	lea	RESULTS,%a5
	lea	DEST,%a1
	lea	INLSAVE,%a2
loop:
	move.l	28(%a3),%d0
	bmi	end
	fmove.l	#0,%fpcr
	fmovem.x (%a3),%fp0
	fmovem.x 12(%a3),%fp1
	move.l	#0x5a5a5a5a,(%a1)
	clr.l	(%a2)
	moveq	#0,%d1
	lea	ops,%a0
	move.l	(%a0,%d0.l*4),%a0
	move.l	%a0,OPADDR
	lea	12(%a3),%a4
	fmove.l	24(%a3),%fpcr
	fmove.l	#0,%fpsr
	jmp	(%a0)

op_mul:	fmul.x	%fp1,%fp0
	moveq	#1,%d1
	addq.l	#1,%d1
	fmove.x	%fp0,%fp2
	bra	after
op_mulsave: fmul.x %fp1,%fp0
	moveq	#1,%d1
	addq.l	#1,%d1
	fsave	(%a2)
	fmove.x	%fp0,%fp2
	bra	after
op_out:	fmove.s	%fp0,(%a1)
	moveq	#1,%d1
	addq.l	#1,%d1
	fmove.x	%fp0,%fp2
	bra	after
op_movsave: fmove.x %fp0,%fp0
	moveq	#1,%d1
	addq.l	#1,%d1
	fsave	(%a2)
	fmovem.x %fp0,(%a1)
	bra	after
op_movmovem: fmove.x %fp0,%fp0
	moveq	#1,%d1
	addq.l	#1,%d1
	fmovem.x %fp0,(%a1)
	bra	after
op_movmem: fmove.x (%a3),%fp0
	moveq	#1,%d1
	addq.l	#1,%d1
	fmove.x	%fp0,%fp2
	bra	after
op_memmovem: fmove.x (%a4),%fp0
	moveq	#1,%d1
	addq.l	#1,%d1
	fmovem.x %fp0,(%a1)
	bra	after
op_div:	fdiv.x	%fp1,%fp0
	moveq	#1,%d1
	addq.l	#1,%d1
	fmove.x	%fp0,%fp2
after:
	fmove.l	%fpsr,0x20(%a5)
	fmove.l	#0,%fpcr
	fmovem.x %fp0,0x24(%a5)
	move.l	(%a1),0x30(%a5)
	move.l	(%a2),0x1c(%a5)
	lea	0x40(%a5),%a5
	lea	0x20(%a3),%a3
	bra	loop

end:
	move.l	#0x600df00d,DONE
2:	bra.s	2b

	| floating-point exception: count it, keep the frame word, the stacked
	| PC, D1, FPIAR, the FSAVE frame and a format $3 frame's address, and
	| return to `after` without FRESTORE
fph:
	movem.l	%d0/%a0/%a2,-(%sp)
	lea	FSBUF,%a0
	fsave	(%a0)
	addq.l	#1,(%a5)
	moveq	#0,%d0
	move.w	12+6(%sp),%d0
	move.l	%d0,4(%a5)
	move.l	12+2(%sp),%d0
	sub.l	OPADDR,%d0
	move.l	%d0,8(%a5)
	move.l	%d1,12(%a5)
	fmove.l	%fpiar,%d0
	sub.l	OPADDR,%d0
	move.l	%d0,16(%a5)
	move.l	(%a0),20(%a5)
	clr.l	24(%a5)
	move.w	12+6(%sp),%d0
	and.w	#0xf000,%d0
	cmp.w	#0x3000,%d0
	bne.s	1f
	move.l	12+8(%sp),24(%a5)
1:	move.l	#after,12+2(%sp)
	movem.l	(%sp)+,%d0/%a0/%a2
	rte

skip4:
	addq.l	#4,2(%sp)
	rte

unexp:
	move.w	6(%sp),%d0
	and.l	#0xfff,%d0
	or.l	#0xdead0000,%d0
	move.l	%d0,UNEXP
2:	bra.s	2b

	.balign	4
ops:
	.long	op_mul, op_mulsave, op_out, op_div, op_movsave, op_movmovem, op_movmem
	.long	op_memmovem

	| operand 1 (extended), operand 2 (extended), FPCR, kind
	.balign	4
cases:
	.long	0x017f0000, 0x80000000, 0x00000001, 0x3e6f0000, 0x80000000, 0x00000000, 0x0000, 0	| FMUL tiny, enables 0
	.long	0x017f0000, 0x80000000, 0x00000000, 0x3e6f0000, 0x80000000, 0x00000000, 0x0800, 0	| FMUL tiny, UNFL enabled
	.long	0x017f0000, 0x80000000, 0x00000001, 0x3e6f0000, 0x80000000, 0x00000000, 0x0200, 0	| FMUL tiny, INEX2 enabled
	.long	0x017f0000, 0x80000000, 0x00000001, 0x3e6f0000, 0x80000000, 0x00000000, 0x0000, 1	| FMUL tiny, enables 0, FSAVE next
	.long	0x017f0000, 0x80000000, 0x00000001, 0x418f0000, 0x80000000, 0x00000000, 0x0000, 3	| FDIV tiny, enables 0
	.long	0x670f0000, 0x80000000, 0x00000000, 0x5b570000, 0x80000000, 0x00000000, 0x0000, 0	| FMUL huge, enables 0
	.long	0x670f0000, 0x80000000, 0x00000000, 0x5b570000, 0x80000000, 0x00000000, 0x1000, 0	| FMUL huge, OVFL enabled
	.long	0x670f0000, 0x80000000, 0x00000000, 0x5b570000, 0x80000000, 0x00000000, 0x0000, 1	| FMUL huge, enables 0, FSAVE next
	.long	0x3f7a0000, 0x84000000, 0x00800000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 2	| FMOVE.S out tiny, enables 0
	.long	0x40c70000, 0xc0000000, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x0000, 2	| FMOVE.S out huge, enables 0
	.long	0x3fff0000, 0xc0000000, 0x00000000, 0x3fff0000, 0xc0000000, 0x00000000, 0x0000, 0	| FMUL 1.5*1.5, enables 0
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x0060, 4	| FMOVE.X FP0,FP0 sgl RM tiny, FSAVE next
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x00a0, 5	| FMOVE.X FP0,FP0 dbl RM tiny, FMOVEM next
	.long	0xbf730000, 0x80000000, 0x00000001, 0x00000000, 0x00000000, 0x00000000, 0x0040, 5	| FMOVE.X FP0,FP0 sgl RN tiny, FMOVEM next
	.long	0x3bdb0000, 0x90000000, 0x00000004, 0x00000000, 0x00000000, 0x00000000, 0x00a0, 6	| FMOVE.X <mem>,FP0 dbl RM tiny
	.long	0x43fe0000, 0xffffffff, 0xffffffff, 0x00000000, 0x00000000, 0x00000000, 0x00b0, 5	| FMOVE.X FP0,FP0 dbl RP huge, FMOVEM next
	.long	0x3fff0000, 0xc0000000, 0x00000000, 0xbf6a0000, 0x80000000, 0x00000000, 0x0060, 7	| FMOVE.X <mem>,FP0 sgl RM -2^-149, FMOVEM next
	.long	0x3fff0000, 0xc0000000, 0x00000000, 0x407f0000, 0x80000000, 0x00000000, 0x0040, 7	| FMOVE.X <mem>,FP0 sgl RN 2^128, FMOVEM next
	.long	0, 0, 0, 0, 0, 0, 0, -1
