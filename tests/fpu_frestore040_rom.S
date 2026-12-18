| Test Kickstart for a 68040 FRESTORE of a busy or unimplemented instruction
| frame with E1 or E3 set (tests/fpu_frestore040_test.py).
|
| A 512 KB ROM image for an A4000 with a 68040. It turns the overlay off and
| sends the floating-point exception vectors (48-54) to one handler. For each
| case in `cases` (6 long words: frame kind, E1/E3 long word, NMNEXC/NMCEXC
| long word, FPCR, FPSR, 0) it copies a frame template to FRAME, puts the case's
| E1/E3 and NMNEXC/NMCEXC long words in it, sets FPCR and FPSR, and runs
|   FRESTORE (FRAME); MOVEQ #1,D1; ADDQ.L #1,D1; FMOVE.X FP0,FP2
| (OPADDR is the address of the FRESTORE). The handler does FSAVE first and
| returns to `after`, which ends with an FSAVE of its own. One 0x40 slot per
| case at RESULTS:
|   +0x00  floating-point exceptions taken
|   +0x04  the exception frame's format/vector word
|   +0x08  the stacked PC minus OPADDR
|   +0x0c  D1 in the handler (0 before the MOVEQ, 2 after the ADDQ)
|   +0x10  the handler's FSAVE frame: long word 0 (version, size)
|   +0x14  ... busy E1/E3 long word ($48)
|   +0x18  ... busy WBTEMP ($18), unimplemented E1/E3 long word ($18)
|   +0x1c  ... unimplemented FPTEMP ($1c)
|   +0x20  ... busy NMNEXC/NMCEXC ($38)
|   +0x24  ... busy CMDREG3B ($34), unimplemented CMDREG3B ($04)
|   +0x28  FPSR in `after`
|   +0x2c  long word 0 of the FSAVE at the end of `after`
| Frame kinds: 0 busy ($41, $60), 1 unimplemented instruction ($41, $30).
| DONE (0xfff4) is set to 0x600df00d at the end; UNEXP (0xfff0) is set by any
| other exception (vector offset in the low word) and the ROM stops.
|
| Build: m68k-linux-gnu-as -m68040 -o rom.o fpu_frestore040_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	OPADDR, 0xfff8
	.set	STACKTOP, 0x1f000
	.set	RESULTS, 0x40000
	.set	FRAME, 0x3f800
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

	| every vector to unexp, the floating-point ones (48-54) to fph
	lea	0,%a0
	lea	unexp,%a1
	move.w	#255,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b
	lea	48*4,%a0
	lea	fph,%a1
	moveq	#6,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b

	lea	cases,%a3
	lea	RESULTS,%a5
loop:
	move.l	(%a3),%d0
	bmi	end
	| the frame: the template, then the case's E1/E3 and NMNEXC/NMCEXC
	lea	busy,%a0
	moveq	#0x48,%d2		| E1/E3 offset
	moveq	#0x38,%d3		| NMNEXC/NMCEXC offset
	tst.l	%d0
	beq.s	1f
	lea	unimp,%a0
	moveq	#0x18,%d2
	moveq	#0x08,%d3
1:	lea	FRAME,%a1
	moveq	#0x64/4-1,%d1
2:	move.l	(%a0)+,(%a1)+
	dbra	%d1,2b
	lea	FRAME,%a1
	move.l	4(%a3),(%a1,%d2.l)
	move.l	8(%a3),(%a1,%d3.l)
	fmove.l	#0,%fpcr
	fmove.x	one,%fp0
	moveq	#0,%d1
	lea	op,%a0
	move.l	%a0,OPADDR
	fmove.l	12(%a3),%fpcr
	fmove.l	16(%a3),%fpsr
op:	frestore (%a1)
	moveq	#1,%d1
	addq.l	#1,%d1
	fmove.x	%fp0,%fp2
after:
	fmove.l	%fpsr,0x28(%a5)
	fmove.l	#0,%fpcr
	lea	INLSAVE,%a0
	fsave	(%a0)
	move.l	(%a0),0x2c(%a5)
	lea	0x40(%a5),%a5
	lea	0x18(%a3),%a3
	bra	loop

end:
	move.l	#0x600df00d,DONE
2:	bra.s	2b

	| floating-point exception: FSAVE first, then count it, keep the frame
	| word, the stacked PC, D1 and the FSAVE frame's fields, and return to
	| `after` without FRESTORE
fph:
	movem.l	%d0/%a0,-(%sp)
	lea	FSBUF,%a0
	fsave	(%a0)
	addq.l	#1,(%a5)
	moveq	#0,%d0
	move.w	8+6(%sp),%d0
	move.l	%d0,4(%a5)
	move.l	8+2(%sp),%d0
	sub.l	OPADDR,%d0
	move.l	%d0,8(%a5)
	move.l	%d1,12(%a5)
	move.l	(%a0),0x10(%a5)
	move.l	0x48(%a0),0x14(%a5)
	move.l	0x18(%a0),0x18(%a5)
	move.l	0x1c(%a0),0x1c(%a5)
	move.l	0x38(%a0),0x20(%a5)
	cmp.b	#0x60,1(%a0)
	beq.s	1f
	move.l	0x04(%a0),0x24(%a5)
	bra.s	2f
1:	move.l	0x34(%a0),0x24(%a5)
2:	move.l	#after,8+2(%sp)
	movem.l	(%sp)+,%d0/%a0
	rte

unexp:
	move.w	6(%sp),%d0
	and.l	#0xfff,%d0
	or.l	#0xdead0000,%d0
	move.l	%d0,UNEXP
2:	bra.s	2b

	.balign	4
one:	.long	0x3fff0000, 0x80000000, 0x00000000

	| frame templates, E1/E3 and NMNEXC/NMCEXC clear: CMDREG3B and CMDREG1B
	| of FMUL.X FP1,FP0, WBTEMP, FPTEMP and ETEMP recognisable values
busy:
	.long	0x41600000, 0, 0, 0, 0, 0
	.long	0x3f800000, 0x80000000, 0x00000000	| $18 WBTEMP
	.long	0, 0, 0, 0				| $24
	.long	0x00230000, 0				| $34 CMDREG3B, $38
	.long	0, 0x04230000, 0, 0			| $3c STAG, CMDREG1B, DTAG, E1/E3
	.long	0x3ffe0000, 0xc0000000, 0x00000000	| $4c FPTEMP
	.long	0x3c010000, 0xa0000000, 0x00000000	| $58 ETEMP
unimp:
	.long	0x41300000, 0x00230000, 0		| $00, $04 CMDREG3B, $08
	.long	0, 0x04230000, 0, 0			| $0c STAG, CMDREG1B, DTAG, E1/E3
	.long	0x3ffe0000, 0xc0000000, 0x00000000	| $1c FPTEMP
	.long	0x3c010000, 0xa0000000, 0x00000000	| $28 ETEMP
	.long	0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0	| padding to 0x64

	| frame kind, E1/E3 long word, NMNEXC/NMCEXC, FPCR, FPSR, 0
	| (E1 is bit 26, E3 bit 25; NMCEXC SNAN/OPERR/OVFL/UNFL in bits 19-16)
	.balign	4
cases:
	.long	0, 0x02000000, 0x00000000, 0x0800, 0x00000a00, 0	| busy E3, UNFL enabled
	.long	0, 0x02000000, 0x00000000, 0x1000, 0x00001200, 0	| busy E3, OVFL enabled
	.long	0, 0x02000000, 0x00000000, 0x0200, 0x00001200, 0	| busy E3, OVFL, INEX2 enabled
	.long	0, 0x04000000, 0x00000000, 0x2000, 0x00002000, 0	| busy E1, OPERR enabled
	.long	0, 0x04000000, 0x00010000, 0x0200, 0x00000a00, 0	| busy E1, NMCEXC UNFL, INEX2 enabled
	.long	0, 0x02000000, 0x00000000, 0x0000, 0x00000a00, 0	| busy E3, UNFL disabled
	.long	0, 0x00000000, 0x00000000, 0x0800, 0x00000a00, 0	| busy, no E1/E3, UNFL enabled
	.long	1, 0x02000000, 0x00000000, 0x0800, 0x00000a00, 0	| unimp E3, UNFL enabled
	.long	1, 0x04000000, 0x00000000, 0x0400, 0x00000400, 0	| unimp E1, DZ enabled
	.long	1, 0x04000000, 0x00000000, 0x0000, 0x00000400, 0	| unimp E1, DZ disabled
	.long	-1, 0, 0, 0, 0, 0
