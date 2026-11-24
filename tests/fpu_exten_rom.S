| Test Kickstart for the extended-precision load and store conversions
| (tests/fpu_exten_test.py).
|
| A 512 KB ROM image for an A4000 with any 680x0 from the 68020 up and a
| 68881/68882, 68040 or 68060 FPU. It turns the overlay off, enables the
| 68060 FPU (PCR; skipped on the other CPUs), then for each operand below:
|   block 0x000, extended operands (n * 0x20):
|     +0x00  FPSR right after FMOVE.X <mem>,FP0 (cleared before it)
|     +0x04  FMOVE.X FP0,<mem> (12 bytes)
|     +0x10  FPSR right after FMOVEM.X <mem>,FP1 (cleared before it)
|     +0x14  FMOVEM.X FP1,<mem> (12 bytes)
|   block 0x400, double operands loaded with FMOVE.D (n * 0x20):
|     +0x00  FPSR right after FMOVE.D <mem>,FP0 (cleared before it)
|     +0x04  FMOVE.X FP0,<mem> (12 bytes)
|     +0x10  zero
|     +0x14  FMOVEM.X FP0,<mem> (12 bytes)
| DONE (0xfff4) is set to 0x600df00d when every block is stored; UNEXP
| (0xfff0) is set by any exception (vector offset in the low word) and the
| ROM stops.
|
| Build: m68k-linux-gnu-as -m68030 -m68882 -o rom.o fpu_exten_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	STACKTOP, 0x1f000
	.set	RESULTS, 0x40000
	.set	NX, 12			| extended operands
	.set	ND, 7			| double operands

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

	| extended operands: FMOVE.X and FMOVEM.X, in and out
	lea	RESULTS,%a4
	lea	vals_x,%a3
	moveq	#0,%d2
xl:
	fmove.l	#0,%fpsr
	fmove.x	(%a3),%fp0
	fmove.l	%fpsr,(%a4)+
	fmove.x	%fp0,(%a4)
	lea	12(%a4),%a4
	fmove.l	#0,%fpsr
	fmovem.x (%a3),%fp1
	fmove.l	%fpsr,(%a4)+
	fmovem.x %fp1,(%a4)
	lea	12(%a4),%a4
	lea	12(%a3),%a3
	addq.l	#1,%d2
	cmp.l	#NX,%d2
	bne	xl

	| double operands: FMOVE.D in, FMOVE.X and FMOVEM.X out
	lea	RESULTS+0x400,%a4
	lea	vals_d,%a3
	moveq	#0,%d2
dl:
	fmove.l	#0,%fpsr
	fmove.d	(%a3),%fp0
	fmove.l	%fpsr,(%a4)+
	fmove.x	%fp0,(%a4)
	lea	12(%a4),%a4
	clr.l	(%a4)+
	fmovem.x %fp0,(%a4)
	lea	12(%a4),%a4
	addq.l	#8,%a3
	addq.l	#1,%d2
	cmp.l	#ND,%d2
	bne	dl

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

	| sign/exponent, zero pad, explicit integer bit + 63-bit fraction
	.balign	4
vals_x:
	.long	0x7fff0000, 0x00000000, 0x00000000	| +inf
	.long	0xffff0000, 0x00000000, 0x00000000	| -inf
	.long	0x7fff0000, 0x80000000, 0x00000000	| +inf, integer bit set
	.long	0x7fff0000, 0xc1234567, 0x89abcdef	| quiet NaN with payload
	.long	0x7fff0000, 0xa1234567, 0x89abcdef	| signalling NaN with payload
	.long	0x7fff0000, 0xffffffff, 0xffffffff	| default NaN
	.long	0xffff0000, 0xffffffff, 0xffffffff	| -default NaN
	.long	0x00000000, 0x00000000, 0x00000000	| +0
	.long	0x80000000, 0x00000000, 0x00000000	| -0
	.long	0x00000000, 0x40000000, 0x00000000	| denormal 2^-16384
	.long	0x40000000, 0xc90fdaa2, 0x2168c235	| pi
	.long	0xbfff0000, 0xc0000000, 0x00000000	| -1.5

	| +inf, -inf, NaN, -NaN, +0, -0, -1.5
vals_d:
	.long	0x7ff00000, 0x00000000
	.long	0xfff00000, 0x00000000
	.long	0x7fffffff, 0xffffffff
	.long	0xffffffff, 0xffffffff
	.long	0x00000000, 0x00000000
	.long	0x80000000, 0x00000000
	.long	0xbff80000, 0x00000000
