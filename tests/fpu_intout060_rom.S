| Test Kickstart for the FPSR of an integer FMOVE out on the 68060
| (tests/fpu_intout060_test.py).
|
| A 512 KB ROM image for an A4000 with a 68060, or a 68020/68030 with a
| 68881/68882. It turns the overlay off, enables the 68060 FPU (PCR; skipped
| on the other CPUs), then for each case in `cases` (0x20 bytes: the operand
| as extended, FPCR, kind, two pad longs) loads FP0 with FMOVEM (no FPSR
| change), clears the FPSR, sets the FPCR (every exception disabled) and
| runs FMOVE.{L,W,B} FP0,<ea>. One 0x10 slot per case at RESULTS:
|   +0x00  FPSR after the move
|   +0x04  the destination long after the move (preset 0x5a5a5a5a; a word
|          or byte move writes its high bytes, the rest stays 5a)
| Kinds: 0 FMOVE.L to memory, 1 FMOVE.W, 2 FMOVE.B, 3 FMOVE.B to D1 (its low
| byte, stored to the destination as a long).
| DONE (0xfff4) is set to 0x600df00d at the end; UNEXP (0xfff0) is set by any
| exception (vector offset in the low word) and the ROM stops.
|
| Build: m68k-linux-gnu-as -m68030 -m68882 -o rom.o fpu_intout060_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	STACKTOP, 0x1f000
	.set	RESULTS, 0x40000
	.set	DEST, 0x3f800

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
	| illegal instruction on the other CPUs; that handler skips it.
	lea	skip4,%a1
	move.l	%a1,0x10
	moveq	#0,%d0
	.word	0x4e7a, 0x0808		| movec %pcr,%d0
	bclr	#1,%d0
	.word	0x4e7b, 0x0808		| movec %d0,%pcr
	lea	unexp,%a1
	move.l	%a1,0x10

	lea	cases,%a3
	lea	RESULTS,%a5
	lea	DEST,%a1
loop:
	move.l	16(%a3),%d0
	bmi	end
	fmove.l	#0,%fpcr
	fmovem.x (%a3),%fp0
	move.l	#0x5a5a5a5a,%d1
	move.l	%d1,(%a1)
	fmove.l	12(%a3),%fpcr
	fmove.l	#0,%fpsr
	tst.l	%d0
	beq.s	op_l
	cmp.l	#1,%d0
	beq.s	op_w
	cmp.l	#2,%d0
	beq.s	op_b
op_d:	fmove.b	%fp0,%d1
	nop
	move.l	%d1,(%a1)
	bra.s	after
op_l:	fmove.l	%fp0,(%a1)
	nop
	bra.s	after
op_w:	fmove.w	%fp0,(%a1)
	nop
	bra.s	after
op_b:	fmove.b	%fp0,(%a1)
	nop
after:
	fmove.l	%fpsr,(%a5)
	fmove.l	#0,%fpcr
	move.l	(%a1),4(%a5)
	lea	0x10(%a5),%a5
	lea	0x20(%a3),%a3
	bra	loop

end:
	move.l	#0x600df00d,DONE
2:	bra.s	2b

skip4:
	addq.l	#4,2(%sp)
	rte

unexp:
	move.w	6(%sp),%d0
	and.l	#0xfff,%d0
	or.l	#0xdead0000,%d0
	move.l	%d0,UNEXP
2:	bra.s	2b

	| operand (extended), FPCR, kind, pad
	.balign	4
cases:
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x00, 2, 0, 0, 0	| B 70000.7 RN
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x10, 2, 0, 0, 0	| B 70000.7 RZ
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x20, 2, 0, 0, 0	| B 70000.7 RM
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x30, 2, 0, 0, 0	| B 70000.7 RP
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x00, 1, 0, 0, 0	| W 70000.7 RN
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x10, 1, 0, 0, 0	| W 70000.7 RZ
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x20, 1, 0, 0, 0	| W 70000.7 RM
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x30, 1, 0, 0, 0	| W 70000.7 RP
	.long	0x400f0000, 0x88b8b333, 0x33333333, 0x00, 0, 0, 0, 0	| L 70000.7 RN
	.long	0xc0060000, 0x81800000, 0x00000000, 0x00, 2, 0, 0, 0	| B -129.5 RN
	.long	0xc0060000, 0x81800000, 0x00000000, 0x10, 2, 0, 0, 0	| B -129.5 RZ
	.long	0xc0060000, 0x81800000, 0x00000000, 0x20, 2, 0, 0, 0	| B -129.5 RM
	.long	0xc0060000, 0x81800000, 0x00000000, 0x30, 2, 0, 0, 0	| B -129.5 RP
	.long	0xc0060000, 0x81800000, 0x00000000, 0x00, 1, 0, 0, 0	| W -129.5 RN
	.long	0xc0060000, 0x81800000, 0x00000000, 0x00, 3, 0, 0, 0	| B -129.5 RN to D1
	.long	0x40200000, 0x9502f900, 0x00000000, 0x00, 2, 0, 0, 0	| B 1e10
	.long	0x40200000, 0x9502f900, 0x00000000, 0x00, 1, 0, 0, 0	| W 1e10
	.long	0x40200000, 0x9502f900, 0x00000000, 0x00, 0, 0, 0, 0	| L 1e10
	.long	0x7ffe0000, 0xffffffff, 0xffffffff, 0x00, 2, 0, 0, 0	| B largest extended
	.long	0x7fff0000, 0x00000000, 0x00000000, 0x00, 2, 0, 0, 0	| B +inf
	.long	0x7fff0000, 0xc0000000, 0x00000000, 0x00, 2, 0, 0, 0	| B NaN
	.long	0x40050000, 0xff000000, 0x00000000, 0x00, 2, 0, 0, 0	| B 127.5 RN
	.long	0x401e0000, 0xb2d05e00, 0x80000000, 0x00, 0, 0, 0, 0	| L 3000000000.5 RN
	.long	0, 0, 0, 0, -1, 0, 0, 0
