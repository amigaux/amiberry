| Test Kickstart for the 68040 FSAVE frame of an integer FMOVE OPERR
| (tests/fpu_operr040_test.py).
|
| A 512 KB ROM image for an A4000 with a 68040. FMOVE.{L,W,B} FP0,<ea> with
| a source out of the destination's range, infinite, a NaN, or at the
| boundary, with every FPCR exception disabled: the 68040 still takes the
| OPERR exception (vector 52) for an integer overflow, and its FSAVE frame
| must carry what the M68040 FPSP (x_operr.sa) needs to store the result.
| No FPSP here: the handler saves the frame and returns. For each case in
| `cases` (0x20 bytes: the operand as extended, FPCR, kind, the extension
| word, two pad longs) one 0x80 slot at RESULTS:
|   +0x00  OPERR exceptions taken
|   +0x04  the exception frame's format/vector word
|   +0x08  the destination long after the move (preset 0x5a5a5a5a; for a
|          word or byte move the high bytes, the rest stays 5a)
|   +0x0c  FPSR after the move
|   +0x40  the first 0x34 bytes of the handler's FSAVE frame
| Kinds: 0 FMOVE.L to memory, 1 FMOVE.W, 2 FMOVE.B, 3 FMOVE.L to D1,
| 4 FMOVE.L to memory of the double in the operand's first 8 bytes, loaded
| with FMOVE.D.
| DONE (0xfff4) is set to 0x600df00d at the end; UNEXP (0xfff0) is set by any
| other exception (vector offset in the low word) and the ROM stops.
|
| Build: m68k-linux-gnu-as -m68040 -o rom.o fpu_operr040_rom.S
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
	move.w	#0x2000/4-1,%d1
1:	clr.l	(%a0)+
	dbra	%d1,1b

	| every vector to unexp, OPERR to operr
	lea	0,%a0
	lea	unexp,%a1
	move.w	#255,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b
	lea	operr,%a1
	move.l	%a1,52*4

	lea	cases,%a3
	lea	RESULTS,%a5
	lea	DEST,%a1
loop:
	move.l	16(%a3),%d0
	bmi	end
	fmove.l	#0,%fpcr
	cmp.l	#4,%d0
	bne.s	1f
	fmove.d	(%a3),%fp0
	bra.s	2f
1:	fmovem.x (%a3),%fp0
2:	move.l	#0x5a5a5a5a,%d1
	move.l	%d1,(%a1)
	fmove.l	12(%a3),%fpcr
	fmove.l	#0,%fpsr
	tst.l	%d0
	beq.s	op_l
	cmp.l	#1,%d0
	beq.s	op_w
	cmp.l	#2,%d0
	beq.s	op_b
	cmp.l	#3,%d0
	beq.s	op_d
op_l:	fmove.l	%fp0,(%a1)
	nop
	bra.s	after
op_w:	fmove.w	%fp0,(%a1)
	nop
	bra.s	after
op_b:	fmove.b	%fp0,(%a1)
	nop
	bra.s	after
op_d:	fmove.l	%fp0,%d1
	nop
	move.l	%d1,(%a1)
after:
	fmove.l	%fpsr,12(%a5)
	fmove.l	#0,%fpcr
	move.l	(%a1),8(%a5)
	lea	0x80(%a5),%a5
	lea	0x20(%a3),%a3
	bra	loop

end:
	move.l	#0x600df00d,DONE
2:	bra.s	2b

	| OPERR: count it, keep the frame word and the FSAVE frame, return
	| without FRESTORE (the FPSP's own exit when OPERR is not enabled)
operr:
	movem.l	%d0/%a0/%a2,-(%sp)
	addq.l	#1,(%a5)
	move.w	12+6(%sp),%d0
	and.l	#0xffff,%d0
	move.l	%d0,4(%a5)
	lea	FSBUF,%a0
	fsave	(%a0)
	lea	0x40(%a5),%a2
	moveq	#12,%d0
1:	move.l	(%a0)+,(%a2)+
	dbra	%d0,1b
	movem.l	(%sp)+,%d0/%a0/%a2
	rte

unexp:
	move.w	6(%sp),%d0
	and.l	#0xfff,%d0
	or.l	#0xdead0000,%d0
	move.l	%d0,UNEXP
2:	bra.s	2b

	| operand (extended), FPCR, kind, extension word, pad
	.balign	4
cases:
	.long	0x401e0000, 0xa205b064, 0x7583f800, 0x00, 0, 0x6000, 0, 0	| L 2718281828.459045
	.long	0xc01e0000, 0xb2d05e00, 0x00000000, 0x00, 0, 0x6000, 0, 0	| L -3e9
	.long	0x40620000, 0xc9f2c9cd, 0x04675000, 0x00, 0, 0x6000, 0, 0	| L 1e30
	.long	0x7fff0000, 0x00000000, 0x00000000, 0x00, 0, 0x6000, 0, 0	| L +inf
	.long	0xffff0000, 0x00000000, 0x00000000, 0x00, 0, 0x6000, 0, 0	| L -inf
	.long	0x401d0000, 0xffffffff, 0x00000000, 0x00, 0, 0x6000, 0, 0	| L 2147483647.5 RN
	.long	0xc01e0000, 0x80000000, 0x00000000, 0x00, 0, 0x6000, 0, 0	| L -2^31
	.long	0xc01e0000, 0x80000000, 0x80000000, 0x00, 0, 0x6000, 0, 0	| L -2147483648.5 RN
	.long	0xc01e0000, 0x80000001, 0x00000000, 0x00, 0, 0x6000, 0, 0	| L -2147483649
	.long	0x401d0000, 0xfffffffe, 0x80000000, 0x30, 0, 0x6000, 0, 0	| L 2147483647.25 RP
	.long	0xc01e0000, 0x80000000, 0x40000000, 0x20, 0, 0x6000, 0, 0	| L -2147483648.25 RM
	.long	0x401d0000, 0xffffffff, 0x80000000, 0x10, 0, 0x6000, 0, 0	| L 2147483647.75 RZ
	.long	0xc01e0000, 0xb2d05e00, 0x00000000, 0x00, 3, 0x6000, 0, 0	| L -3e9 to D1
	.long	0x401e0000, 0xb2d05e00, 0x00000000, 0x00, 3, 0x6000, 0, 0	| L 3e9 to D1
	.long	0x400f0000, 0xc3500000, 0x00000000, 0x00, 1, 0x7000, 0, 0	| W 100000
	.long	0xc00f0000, 0xc3500000, 0x00000000, 0x00, 1, 0x7000, 0, 0	| W -100000
	.long	0x400d0000, 0xffff0000, 0x00000000, 0x00, 1, 0x7000, 0, 0	| W 32767.5 RN
	.long	0xc00e0000, 0x80000000, 0x00000000, 0x00, 1, 0x7000, 0, 0	| W -32768
	.long	0xc00e0000, 0x80010000, 0x00000000, 0x00, 1, 0x7000, 0, 0	| W -32769
	.long	0xffff0000, 0x00000000, 0x00000000, 0x00, 1, 0x7000, 0, 0	| W -inf
	.long	0x40070000, 0x96000000, 0x00000000, 0x00, 2, 0x7800, 0, 0	| B 300
	.long	0xc0070000, 0x96000000, 0x00000000, 0x00, 2, 0x7800, 0, 0	| B -300
	.long	0x40050000, 0xff000000, 0x00000000, 0x00, 2, 0x7800, 0, 0	| B 127.5 RN
	.long	0xc0060000, 0x80000000, 0x00000000, 0x00, 2, 0x7800, 0, 0	| B -128
	.long	0xc0060000, 0x81000000, 0x00000000, 0x00, 2, 0x7800, 0, 0	| B -129
	.long	0x7fff0000, 0x00000000, 0x00000000, 0x00, 2, 0x7800, 0, 0	| B +inf
	.long	0x7fff0000, 0xffffffff, 0xffffffff, 0x00, 0, 0x6000, 0, 0	| L extended NaN
	.long	0x7fffffff, 0xffffffff, 0x00000000, 0x00, 4, 0x6000, 0, 0	| L double NaN
	.long	0, 0, 0, 0, -1, 0, 0, 0
