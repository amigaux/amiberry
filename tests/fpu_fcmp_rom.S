| Test Kickstart for the FCMP/FTST condition codes (tests/fpu_fcmp_test.py).
|
| A 512 KB ROM image for an A4000 with any 680x0 from the 68020 up and a
| 68881/68882, 68040 or 68060 FPU. It turns the overlay off, enables the
| 68060 FPU (PCR; skipped on the other CPUs), then compares every pair of
| the operands below with FCMP and tests each with FTST, once register to
| register (FPn loaded from the doubles) and once with the double operand
| in memory, and stores per case at RESULTS + block + n * 8:
|   +0  FPSR right after the FCMP/FTST (cleared before it)
|   +4  one bit per FBcc predicate that branched (bit order: the STORE macro)
| Blocks: 0x000 FCMP.X FPm,FPn; 0x200 FCMP.D <mem>,FPn (n = dst * 8 + src);
|         0x400 FTST.X FPn; 0x500 FTST.D <mem> (n = operand).
| Operands are loaded as doubles only: loading an extended infinity or NaN
| from memory is a different conversion, not tested here.
| DONE (0xfff4) is set to 0x600df00d when every block is stored; UNEXP
| (0xfff0) is set by any exception (vector offset in the low word) and the
| ROM stops.
|
| Build: m68k-linux-gnu-as -m68030 -m68882 -o rom.o fpu_fcmp_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	STACKTOP, 0x1f000
	.set	RESULTS, 0x40000
	.set	NCMP, 8			| operands compared with FCMP
	.set	NTST, 9			| operands tested with FTST

	| one FBcc predicate: set bit \bit of %d1 when it branches
	.macro	FB cond, bit
	fb\cond	.Ltaken\@
	bra.s	.Lnext\@
.Ltaken\@:
	bset	#\bit,%d1
.Lnext\@:
	.endm

	| store FPSR and the FBcc bits to (%a4)+
	.macro	STORE
	fmove.l	%fpsr,%d0
	moveq	#0,%d1
	FB	eq, 0
	FB	ogt, 1
	FB	oge, 2
	FB	olt, 3
	FB	ole, 4
	FB	ogl, 5
	FB	or, 6
	FB	un, 7
	FB	ueq, 8
	FB	ugt, 9
	FB	uge, 10
	FB	ult, 11
	FB	ule, 12
	FB	ne, 13
	FB	t, 14
	FB	f, 15
	FB	gt, 16
	FB	ge, 17
	FB	lt, 18
	FB	le, 19
	FB	gl, 20
	FB	gle, 21
	move.l	%d0,(%a4)+
	move.l	%d1,(%a4)+
	.endm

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

	fmove.l	#0,%fpcr		| round to nearest, extended, no traps

	| FCMP.X FPm,FPn: dst %d2, src %d3
	lea	RESULTS,%a4
	moveq	#0,%d2
cx_dst:
	moveq	#0,%d3
cx_src:
	lea	vals_d,%a0
	fmove.d	(%a0,%d2.l*8),%fp0
	fmove.d	(%a0,%d3.l*8),%fp1
	fmove.l	#0,%fpsr
	fcmp.x	%fp1,%fp0
	STORE
	addq.l	#1,%d3
	cmp.l	#NCMP,%d3
	bne	cx_src
	addq.l	#1,%d2
	cmp.l	#NCMP,%d2
	bne	cx_dst

	| FCMP.D <mem>,FPn
	lea	RESULTS+0x200,%a4
	moveq	#0,%d2
cd_dst:
	moveq	#0,%d3
cd_src:
	lea	vals_d,%a0
	fmove.d	(%a0,%d2.l*8),%fp0
	lea	(%a0,%d3.l*8),%a1
	fmove.l	#0,%fpsr
	fcmp.d	(%a1),%fp0
	STORE
	addq.l	#1,%d3
	cmp.l	#NCMP,%d3
	bne	cd_src
	addq.l	#1,%d2
	cmp.l	#NCMP,%d2
	bne	cd_dst

	| FTST.X FPn
	lea	RESULTS+0x400,%a4
	moveq	#0,%d2
tx:
	lea	vals_d,%a0
	fmove.d	(%a0,%d2.l*8),%fp0
	fmove.l	#0,%fpsr
	ftst.x	%fp0
	STORE
	addq.l	#1,%d2
	cmp.l	#NTST,%d2
	bne	tx

	| FTST.D <mem>
	lea	RESULTS+0x500,%a4
	moveq	#0,%d2
td:
	lea	vals_d,%a0
	lea	(%a0,%d2.l*8),%a1
	fmove.l	#0,%fpsr
	ftst.d	(%a1)
	STORE
	addq.l	#1,%d2
	cmp.l	#NTST,%d2
	bne	td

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

	| +inf, -inf, +0, -0, +1, -1, -pi, NaN, -NaN (the last only for FTST)
	.balign	4
vals_d:
	.long	0x7ff00000, 0x00000000
	.long	0xfff00000, 0x00000000
	.long	0x00000000, 0x00000000
	.long	0x80000000, 0x00000000
	.long	0x3ff00000, 0x00000000
	.long	0xbff00000, 0x00000000
	.long	0xc00921fb, 0x54442d18
	.long	0x7fffffff, 0xffffffff
	.long	0xffffffff, 0xffffffff
