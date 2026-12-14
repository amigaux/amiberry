| Test Kickstart for FPU state: extended moves in every rounding mode, FPIAR,
| enabled arithmetic exceptions and the FSAVE frame of a reset FPU
| (tests/fpu_state_test.py).
|
| A 512 KB ROM image for an A4000 with a 68020 or 68030 and a 68881/68882,
| a 68040 or a 68060. It turns the overlay off and enables the 68060 FPU
| (PCR; skipped on the other CPUs), then stores:
|   RESULTS+0x000  FSAVE of the FPU before its first instruction (16 bytes
|                  are compared, the rest of the area is left zero)
|   RESULTS+0x100  FSAVE after FMOVE.L #1,FP1 (first long word only)
|   RESULTS+0x200  FPIAR, preset to a marker before each step:
|     +0x00  after FMOVE.X FP1,FP1 with every FPCR exception disabled
|     +0x04  the address of that FMOVE.X
|     +0x08  after FMOVE.X FP1,FP1 with OVFL enabled (no exception occurs)
|     +0x0c  the address of that FMOVE.X
|     +0x10  after FMOVEM.X FP1,<mem> (marker 0x22222222)
|     +0x14  after FADD.X FP1,FP2 with every exception disabled
|     +0x18  the address of that FADD.X
|   RESULTS+0x300  one 0x20 slot per enabled exception (DZ: 1/0, OPERR: 0/0,
|                  OVFL: max*max), each with only that FPCR enable bit set:
|     +0x00  exceptions taken
|     +0x04  the frame's format/vector word
|     +0x08  the stacked PC
|     +0x0c  the first long word of the handler's FSAVE
|     +0x10  the address of the arithmetic instruction
|     +0x14  the address of the next floating-point instruction (FNOP)
|     +0x18  FPSR read in the handler after its FSAVE
|   RESULTS+0x1000 (supervisor) and RESULTS+0x2000 (user mode): for each FPCR
|   in fpcrs (RN/RZ/RM/RP extended, RP single, RP double) and each operand
|   in pats, one 0x40 slot:
|     +0x00  FMOVEM.X <mem>,FP0 then FMOVEM.X FP0,<mem>
|     +0x0c  FMOVE.X <mem>,FP1 then FMOVE.X FP1,<mem> (extended precision
|            only: FMOVE.X rounds to the FPCR precision; zero otherwise)
|     +0x18  the operand after 64 FMOVEM.X load/store cycles in place
|     +0x24  FPSR after that FMOVE.X load (cleared before it; extended only)
| DONE (0xfff4) is set to 0x600df00d at the end; UNEXP (0xfff0) is set by any
| other exception (vector offset in the low word) and the ROM stops.
|
| Build: m68k-linux-gnu-as -m68030 -m68882 -o rom.o fpu_state_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	STACKTOP, 0x1f000
	.set	USERSTACK, 0x1e000
	.set	RESULTS, 0x40000
	.set	FSBUF, 0x3f000
	.set	NPAT, 6
	.set	NFPCR, 6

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
	move.w	#0x3000/4-1,%d1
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

	| FSAVE of the FPU as reset left it, then after one instruction
	lea	RESULTS,%a0
	fsave	(%a0)
	fmove.l	#1,%fp1
	lea	RESULTS+0x100,%a0
	fsave	(%a0)
	frestore (%a0)

	| FPIAR
	lea	RESULTS+0x200,%a4
	fmove.l	#0,%fpcr
	fmove.l	#1,%fp1
	fmove.l	#0x11111111,%fpiar
f3a:	fmove.x	%fp1,%fp1
	fmove.l	%fpiar,(%a4)
	lea	f3a,%a0
	move.l	%a0,4(%a4)
	fmove.l	#0x00001000,%fpcr	| OVFL enabled
	fmove.l	#0x11111111,%fpiar
f3b:	fmove.x	%fp1,%fp1
	fmove.l	%fpiar,8(%a4)
	lea	f3b,%a0
	move.l	%a0,12(%a4)
	fmove.l	#0x22222222,%fpiar
	lea	FSBUF,%a0
	fmovem.x %fp1,(%a0)
	fmove.l	%fpiar,16(%a4)
	fmove.l	#0,%fpcr
	fmove.l	#0x33333333,%fpiar
f3c:	fadd.x	%fp1,%fp2
	fmove.l	%fpiar,20(%a4)
	lea	f3c,%a0
	move.l	%a0,24(%a4)

	| enabled arithmetic exceptions: vectors 48-54 to fpexc
	lea	0xc0,%a0
	lea	fpexc,%a1
	moveq	#6,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b

	lea	RESULTS+0x300,%a5	| DZ: 1/0
	fmove.l	#0,%fpcr
	fmove.l	#1,%fp1
	fmove.l	#0,%fp2
	fmove.l	#0,%fpsr
	fmove.l	#0x00000400,%fpcr
e1:	fdiv.x	%fp2,%fp1
	nop
e1n:	fnop
	fmove.l	#0,%fpcr
	lea	e1,%a0
	move.l	%a0,16(%a5)
	lea	e1n,%a0
	move.l	%a0,20(%a5)

	lea	RESULTS+0x320,%a5	| OPERR: 0/0
	fmove.l	#0,%fpcr
	fmove.l	#0,%fp2
	fmove.l	#0,%fpsr
	fmove.l	#0x00002000,%fpcr
e2:	fdiv.x	%fp2,%fp2
	nop
e2n:	fnop
	fmove.l	#0,%fpcr
	lea	e2,%a0
	move.l	%a0,16(%a5)
	lea	e2n,%a0
	move.l	%a0,20(%a5)

	lea	RESULTS+0x340,%a5	| OVFL: max * max
	fmove.l	#0,%fpcr
	fmovem.x xmax,%fp1
	fmove.l	#0,%fpsr
	fmove.l	#0x00001000,%fpcr
e3:	fmul.x	%fp1,%fp1
	nop
e3n:	fnop
	fmove.l	#0,%fpcr
	lea	e3,%a0
	move.l	%a0,16(%a5)
	lea	e3n,%a0
	move.l	%a0,20(%a5)

	| extended moves in every rounding mode, supervisor then user mode
	fmove.l	#0,%fpcr
	lea	RESULTS+0x1000,%a4
	bsr	moves
	lea	USERSTACK,%a0
	move.l	%a0,%usp
	andi.w	#0xdfff,%sr		| to user mode
	lea	RESULTS+0x2000,%a4
	bsr	moves

	move.l	#0x600df00d,DONE
2:	bra.s	2b

moves:
	lea	fpcrs,%a2
	moveq	#0,%d3
mf:	lea	pats,%a3
	moveq	#0,%d4
mp:	fmove.l	(%a2),%fpcr
	fmove.l	#0,%fpsr
	fmovem.x (%a3),%fp0
	fmovem.x %fp0,(%a4)
	move.l	(%a2),%d0
	and.l	#0xc0,%d0		| FMOVE.X rounds to the FPCR precision:
	bne.s	2f			| extended precision only
	fmove.x	(%a3),%fp1
	fmove.l	%fpsr,0x24(%a4)
	fmove.x	%fp1,0x0c(%a4)
2:
	move.l	(%a3),0x18(%a4)
	move.l	4(%a3),0x1c(%a4)
	move.l	8(%a3),0x20(%a4)
	lea	0x18(%a4),%a0
	moveq	#63,%d5
1:	fmovem.x (%a0),%fp2
	fmovem.x %fp2,(%a0)
	dbra	%d5,1b
	fmove.l	#0,%fpcr
	lea	0x40(%a4),%a4
	lea	12(%a3),%a3
	addq.l	#1,%d4
	cmp.l	#NPAT,%d4
	bne	mp
	addq.l	#4,%a2
	addq.l	#1,%d3
	cmp.l	#NFPCR,%d3
	bne	mf
	rts

	| an enabled arithmetic exception: count it, keep the frame word, the
	| stacked PC and the FSAVE word, then reset the FPU (null FRESTORE)
fpexc:
	addq.l	#1,(%a5)
	move.w	6(%sp),%d0
	and.l	#0xffff,%d0
	move.l	%d0,4(%a5)
	move.l	2(%sp),8(%a5)
	lea	FSBUF,%a0
	fsave	(%a0)
	move.l	(%a0),12(%a5)
	fmove.l	%fpsr,24(%a5)
	lea	nullframe,%a0
	frestore (%a0)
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
nullframe:
	.long	0, 0, 0
xmax:
	.long	0x7ffe0000, 0xffffffff, 0xffffffff

	| RN, RZ, RM, RP in extended precision; RP in single and double
fpcrs:
	.long	0x00, 0x10, 0x20, 0x30, 0x70, 0xb0

	| sign/exponent, zero pad, explicit integer bit + 63-bit fraction
pats:
	.long	0x3fff0000, 0x80000000, 0x12300000	| fits a double
	.long	0xbffe0000, 0xaaaaaaaa, 0xaaaaa800	| fits a double
	.long	0x40000000, 0xc90fdaa2, 0x2168c235	| pi, 64 bits
	.long	0x3fff0000, 0xffffffff, 0xffffffff	| 64 bits
	.long	0x7ffe0000, 0x80000000, 0x00000001	| beyond a double's range
	.long	0x00010000, 0x80000000, 0x00000800	| beyond a double's range
