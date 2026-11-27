| Test Kickstart for NaN results and the SNAN/OPERR status bits
| (tests/fpu_nan_test.py).
|
| A 512 KB ROM image for an A4000 with any 680x0 from the 68020 up and a
| 68881/68882, 68040 or 68060 FPU. It turns the overlay off, enables the
| 68060 FPU (PCR; skipped on the other CPUs), then runs the cases below,
| each into a 0x20-byte record at RESULTS + n * 0x20:
|   +0x00  FPSR
|   +0x04  FP0 stored with FMOVE.X (12 bytes)
|   +0x10  FP0 stored with FMOVE.D (8 bytes)
| The FPSR is cleared before each case. A destination operand is loaded
| with FMOVEM.X, which moves a signalling NaN untouched and sets no status.
| The FPSR is read right after the operation, except in the RT cases, which
| read it after the store as a C program does (the store clears the
| exception byte; the accrued byte keeps what the load raised).
| DONE (0xfff4) is set to 0x600df00d when every case is stored; UNEXP
| (0xfff0) is set by any exception (vector offset in the low word) and the
| ROM stops.
|
| Build: m68k-linux-gnu-as -m68030 -m68882 -o rom.o fpu_nan_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	STACKTOP, 0x1f000
	.set	RESULTS, 0x40000

	| FMOVE.X <mem>,FP0; FMOVE.X FP0,<mem>; FPSR afterwards
	.macro	RT src
	lea	\src,%a1
	fmove.l	#0,%fpsr
	fmove.x	(%a1),%fp0
	fmove.x	%fp0,4(%a4)
	fmove.l	%fpsr,(%a4)
	fmove.d	%fp0,16(%a4)
	lea	32(%a4),%a4
	.endm

	| FMOVE.X <dst>,FP0; <op>.X <src>,FP0
	.macro	OP insn, dst, src
	lea	\dst,%a0
	lea	\src,%a1
	fmove.l	#0,%fpsr
	fmove.x	(%a0),%fp0
	\insn	(%a1),%fp0
	fmove.l	%fpsr,(%a4)
	fmove.x	%fp0,4(%a4)
	fmove.d	%fp0,16(%a4)
	lea	32(%a4),%a4
	.endm

	| FMOVEM.X <dst>,FP0; <op> <src>,FP0
	.macro	DY insn, dst, src
	lea	\dst,%a0
	lea	\src,%a1
	fmove.l	#0,%fpsr
	fmovem.x (%a0),%fp0
	\insn	(%a1),%fp0
	fmove.l	%fpsr,(%a4)
	fmove.x	%fp0,4(%a4)
	fmove.d	%fp0,16(%a4)
	lea	32(%a4),%a4
	.endm

	| <op> <src>,FP0
	.macro	MO insn, src
	lea	\src,%a1
	fmove.l	#0,%fpsr
	\insn	(%a1),%fp0
	fmove.l	%fpsr,(%a4)
	fmove.x	%fp0,4(%a4)
	fmove.d	%fp0,16(%a4)
	lea	32(%a4),%a4
	.endm

	| FMOVEM.X <src>,FP1; <op> FP1,FP0
	.macro	RR insn, src
	lea	\src,%a1
	fmove.l	#0,%fpsr
	fmovem.x (%a1),%fp1
	\insn	%fp1,%fp0
	fmove.l	%fpsr,(%a4)
	fmove.x	%fp0,4(%a4)
	fmove.d	%fp0,16(%a4)
	lea	32(%a4),%a4
	.endm

	| FMOVEM.X <src>,FP1; FMOVEM.X FP1,<mem>: FPSR and the 12 bytes only
	.macro	MM src
	lea	\src,%a1
	fmove.l	#0,%fpsr
	fmovem.x (%a1),%fp1
	fmovem.x %fp1,4(%a4)
	fmove.l	%fpsr,(%a4)
	lea	32(%a4),%a4
	.endm

	| FTST <src>: FPSR only
	.macro	TS src
	lea	\src,%a1
	fmove.l	#0,%fpsr
	ftst.x	(%a1)
	fmove.l	%fpsr,(%a4)
	lea	32(%a4),%a4
	.endm

	| FMOVEM.X <dst>,FP0; FCMP.X <src>,FP0: FPSR only
	.macro	CM dst, src
	lea	\dst,%a0
	lea	\src,%a1
	fmove.l	#0,%fpsr
	fmovem.x (%a0),%fp0
	fcmp.x	(%a1),%fp0
	fmove.l	%fpsr,(%a4)
	lea	32(%a4),%a4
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

	| clear the result area
	lea	RESULTS,%a4
	move.w	#0x400/4-1,%d1
1:	clr.l	(%a4)+
	dbra	%d1,1b

	fmove.l	#0,%fpcr		| round to nearest, extended, no traps
	lea	RESULTS,%a4

	| the sequences of a C test program (fmove.x in and out, arithmetic)
	RT	x_dnan				| 0
	RT	x_qnan				| 1
	RT	x_snan				| 2
	OP	fsub.x, x_pinf, x_pinf		| 3  inf - inf
	OP	fdiv.x, x_pzero, x_pzero	| 4  0 / 0
	OP	fmul.x, x_pinf, x_pzero		| 5  inf * 0
	| invalid operations
	MO	fsqrt.x, x_mone			| 6  sqrt(-1)
	DY	fadd.x, x_pinf, x_ninf		| 7  inf + -inf
	DY	fdiv.x, x_ninf, x_pinf		| 8  -inf / inf
	| NaN operands: the destination's NaN before the source's
	DY	fadd.x, x_nqnan, x_qnan		| 9
	DY	fadd.x, x_one, x_nqnan		| 10
	DY	fsub.x, x_qnan, x_one		| 11
	DY	fadd.x, x_dnan, x_qnan		| 12
	DY	fmul.x, x_snan2, x_qnan		| 13 signalling destination
	DY	fmul.x, x_qnan, x_snan2		| 14 signalling source
	DY	fdiv.x, x_one, x_snan2		| 15
	DY	fadd.x, x_snanlow, x_one	| 16 fraction in the low bits only
	DY	fadd.s, x_one, s_snan		| 17 single signalling source
	DY	fsub.d, x_one, d_qnan		| 18 double quiet source
	| loads and monadic operations
	MO	fmove.x, x_snan2		| 19
	MO	fmove.s, s_snan			| 20
	MO	fmove.s, s_nqnan		| 21
	MO	fmove.d, d_snan			| 22
	MO	fmove.d, d_qnan			| 23
	MO	fsqrt.x, x_snan			| 24
	MO	fsqrt.x, x_qnan			| 25
	MO	fneg.x, x_nqnan			| 26
	MO	fabs.x, x_nqnan			| 27
	RR	fmove.x, x_snan2		| 28 register to register
	RR	fadd.x, x_snan			| 29 FP0 (case 28's NaN) + signalling
	| FMOVEM.X keeps the 96 bits
	MM	x_snan2				| 30
	MM	x_qnan				| 31
	MM	x_snanlow			| 32
	| FTST, FCMP
	TS	x_snan				| 33
	TS	x_nqnan				| 34
	CM	x_one, x_snan			| 35
	CM	x_qnan, x_one			| 36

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

	| extended: sign/exponent, zero pad, explicit integer bit + 63-bit fraction
	.balign	4
x_pinf:	.long	0x7fff0000, 0x00000000, 0x00000000
x_ninf:	.long	0xffff0000, 0x00000000, 0x00000000
x_pzero: .long	0x00000000, 0x00000000, 0x00000000
x_one:	.long	0x3fff0000, 0x80000000, 0x00000000
x_mone:	.long	0xbfff0000, 0x80000000, 0x00000000
x_dnan:	.long	0x7fff0000, 0xffffffff, 0xffffffff	| default NaN
x_qnan:	.long	0x7fff0000, 0xc0000000, 0x12345678	| quiet, with a payload
x_nqnan: .long	0xffff0000, 0xc1234567, 0x89abcdef	| negative quiet
x_snan:	.long	0x7fff0000, 0xa0000000, 0x00000000	| signalling
x_snan2: .long	0x7fff0000, 0xa1234567, 0x89abcdef	| signalling, with a payload
x_snanlow: .long 0x7fff0000, 0x80000000, 0x00000001	| signalling, low bit only
s_snan:	.long	0x7fa00000				| single signalling
s_nqnan: .long	0xffc12345				| single negative quiet
d_snan:	.long	0x7ff40000, 0x00000000			| double signalling
d_qnan:	.long	0xfff92345, 0x6789abcd			| double negative quiet
