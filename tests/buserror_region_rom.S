| Test Kickstart for the buserror_region option (tests/buserror_region_test.py).
|
| A 512 KB ROM image for a 68030 A4000 with 16 MB motherboard RAM at
| 0x07000000 and a 16 MB Zorro III RAM board. It turns the overlay off,
| configures the Zorro III board at 0x40000000, sets READY (0xfff8) and then
| runs the access script below once each time the host bumps GO (0xfffc).
| Run n (GO = n) stores test t at 0x40000 + (n-1) * 0x1000 + t * 0x80:
|   +0  status: 0x0000beef the access completed, 0xb0e00002 it bus-errored
|   +4  the value read (or MMUSR for the PTEST record)
|   +8  the exception frame as pushed (0x60 bytes) when it bus-errored
| DONE (0xfff4) = n when run n is finished; UNEXP (0xfff0) is set by any
| other exception (vector offset in the low word) and the ROM stops.
| The bus error handler never returns to the faulting instruction: it saves
| the frame, resets the stack and resumes at the next test. Phase C is the
| exception: there the handler saves the frame, sets WAITING (0xffd4), waits
| for the host to clear it (after removing the region) and returns with RTE,
| so the access is rerun.
|
| Phase A runs with the MMU off (any 680x0 from the 68030 up); phase B
| (68030 only, skipped when the host sets NOPHASEB, 0xffec) maps logical 0x50000000-0x50007fff
| to physical 0x07000000 with a 68030 table (TC 0x80f08900: 32 KB pages,
| TIA 8, TIB 9) and every other 16 MB identity, all cache inhibited.
| Phase C (68030, only when the host sets RETRY, 0xffdc) runs under the same
| mapping, stepping with the host through STAGE (0xffd0): at STAGE 1 the host
| adds a region at 0x07003000 and sets STAGE 2; a read of logical 0x50003004
| faults and is rerun after the RTE (slot 24); at STAGE 3 the host adds the
| region again and sets STAGE 4; a write there faults and is rerun (slot 25);
| slot 26 reads the written value back.
|
| Build: m68k-linux-gnu-as -m68030 -o rom.o buserror_region_rom.S
|        m68k-linux-gnu-ld -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	READY, 0xfff8
	.set	GO, 0xfffc
	.set	RESUME, 0xffe0
	.set	RESUME2, 0xffe4
	.set	RUN, 0xffe8
	.set	NOPHASEB, 0xffec
	.set	RETRY, 0xffdc
	.set	INRETRY, 0xffd8
	.set	WAITING, 0xffd4
	.set	STAGE, 0xffd0
	.set	STACKTOP, 0x1f000
	.set	USERSTACK, 0x1e000
	.set	ROOT, 0x20000
	.set	LEVELB, 0x21000
	.set	MMUREGS, 0x22000
	.set	RESULTS, 0x40000

	| t: slot number; insn: the access, which leaves a value in %d0
	.macro	TEST t, insn
	lea	(\t*0x80)(%a4),%a6
	clr.l	(%a6)
	lea	.Lnext\@,%a0
	move.l	%a0,RESUME
	moveq	#0,%d0
	\insn
	move.l	#0x0000beef,(%a6)
	move.l	%d0,4(%a6)
.Lnext\@:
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
	movec	%d0,%cacr

	| every vector to unexp, bus error to buserr, trap #15 to trap15
	lea	0,%a0
	lea	unexp,%a1
	move.w	#255,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b
	lea	buserr,%a1
	move.l	%a1,8
	lea	trap15,%a1
	move.l	%a1,0xbc

	clr.l	UNEXP
	clr.l	DONE
	clr.l	GO
	clr.l	RUN
	clr.l	NOPHASEB
	clr.l	RETRY
	clr.l	INRETRY
	clr.l	WAITING
	clr.l	STAGE

	| Zorro III autoconfig: the first board at 0x40000000
	move.w	#0x4000,0xff000044

	bsr	build_tables
	move.l	#1,READY

wait:
	move.l	GO,%d0
	cmp.l	RUN,%d0
	beq.s	wait
	move.l	%d0,RUN
	subq.l	#1,%d0
	moveq	#12,%d1
	lsl.l	%d1,%d0
	add.l	#RESULTS,%d0
	move.l	%d0,%a4

	| ---- phase A: MMU off ----
	| patterns outside the regions (and one inside, which may fault)
	move.l	#0x07002000,%a1
	move.l	#0x12345678,(%a1)
	move.l	#0x07000ffc,%a1
	move.l	#0x0ffc0ffc,(%a1)
	move.l	#0x40011000,%a1
	move.l	#0x40011000,(%a1)
	move.l	#0x07001004,%a1
	move.l	#0x11111111,%d2
	TEST	31, "move.l %d2,(%a1)"

	move.l	#0x07001004,%a1
	TEST	0, "move.l (%a1),%d0"
	move.l	#0x07002000,%a1
	TEST	1, "move.l (%a1),%d0"
	move.l	#0x07001ffe,%a1
	TEST	2, "move.w (%a1),%d0"
	move.l	#0x07001fff,%a1
	TEST	3, "move.b (%a1),%d0"
	move.l	#0x07001008,%a1
	move.l	#0xcafebabe,%d2
	TEST	4, "move.l %d2,(%a1)"
	move.l	#0xfffffffa,%a1
	TEST	5, "move.w (%a1),%d0"
	move.l	#0xffffeffc,%a1
	TEST	6, "move.l (%a1),%d0"
	move.l	#0x40010100,%a1
	TEST	7, "move.l (%a1),%d0"
	move.l	#0x40011000,%a1
	TEST	8, "move.l (%a1),%d0"
	move.l	#0x07000ffe,%a1
	TEST	9, "move.l (%a1),%d0"
	move.l	#0x07001010,%a1
	TEST	10, "tas (%a1)"
	moveq	#1,%d1
	movec	%d1,%sfc
	move.l	#0x07001004,%a1
	TEST	11, "moves.l (%a1),%d0"
	moveq	#5,%d1
	movec	%d1,%sfc
	move.l	#0x07000ffc,%a1
	TEST	12, "move.l (%a1),%d0"
	move.l	#0x07001010,%a1
	move.w	#0x5a5a,%d2
	TEST	13, "move.w %d2,(%a1)"

	| ---- phase B: MMU on (68030 only; the host sets NOPHASEB otherwise) ----
	tst.l	NOPHASEB
	bne	user_done2
	lea	MMUREGS,%a0
	pmove	(%a0),%crp
	pflusha
	pmove	8(%a0),%tc

	move.l	#0x50001004,%a1
	TEST	16, "move.l (%a1),%d0"
	lea	(17*0x80)(%a4),%a6	| PTEST of the faulted page: resident?
	move.l	#0x50001004,%a1
	ptestr	#5,(%a1),#7
	pmove	%psr,6(%a6)		| MMUSR
	move.l	#0x0000beef,(%a6)
	move.l	#0x50002000,%a1
	TEST	18, "move.l (%a1),%d0"
	move.l	#0x50001ffe,%a1
	move.w	#0x1234,%d2
	TEST	19, "move.w %d2,(%a1)"
	move.l	#0xfffffffa,%a1
	TEST	20, "move.w (%a1),%d0"
	| user mode read through the mapping; trap #15 returns to supervisor
	lea	USERSTACK,%a0
	move.l	%a0,%usp
	lea	user_done,%a0
	move.l	%a0,RESUME2
	move.l	#0x50001004,%a1
	TEST	21, "andi.w #0xdfff,%sr; move.l (%a1),%d0"
	trap	#15
user_done:
	| ---- phase C: the handler returns with RTE (host-driven) ----
	tst.l	RETRY
	beq	retry_done
	move.l	#0x07003004,%a1
	move.l	#0x7e7e7e7e,(%a1)
	move.l	#1,STAGE
1:	cmp.l	#2,STAGE
	bne.s	1b
	move.l	#1,INRETRY
	move.l	#0x50003004,%a1
	TEST	24, "move.l (%a1),%d0"
	move.l	#3,STAGE
2:	cmp.l	#4,STAGE
	bne.s	2b
	move.l	#0x5a5a5a5a,%d2
	TEST	25, "move.l %d2,(%a1)"
	clr.l	INRETRY
	TEST	26, "move.l (%a1),%d0"
retry_done:
	lea	MMUREGS,%a0
	pmove	12(%a0),%tc		| MMU off
	pflusha
user_done2:

	move.l	RUN,DONE
	bra	wait

buserr:
	tst.l	INRETRY
	bne.s	buserr_retry
	move.l	%sp,%a0
	lea	8(%a6),%a1
	moveq	#23,%d1
1:	move.l	(%a0)+,(%a1)+
	dbra	%d1,1b
	move.l	#0xb0e00002,(%a6)
	move.l	RESUME,%a0
	lea	STACKTOP,%sp
	jmp	(%a0)

buserr_retry:
	movem.l	%d1/%a0-%a1,-(%sp)
	lea	12(%sp),%a0
	lea	8(%a6),%a1
	moveq	#23,%d1
1:	move.l	(%a0)+,(%a1)+
	dbra	%d1,1b
	move.l	#1,WAITING
2:	tst.l	WAITING
	bne.s	2b
	movem.l	(%sp)+,%d1/%a0-%a1
	rte

trap15:
	move.l	RESUME2,%a0
	lea	STACKTOP,%sp
	jmp	(%a0)

unexp:
	move.w	6(%sp),%d0
	and.l	#0xfff,%d0
	or.l	#0xdead0000,%d0
	move.l	%d0,UNEXP
2:	bra.s	2b

build_tables:
	lea	ROOT,%a0
	moveq	#0,%d0
	move.w	#255,%d1
1:	move.l	%d0,%d2
	or.l	#0x41,%d2		| page descriptor, cache inhibit
	move.l	%d2,(%a0)+
	add.l	#0x01000000,%d0
	dbra	%d1,1b
	move.l	#LEVELB+2,ROOT+0x50*4	| short table descriptor
	lea	LEVELB,%a0
	move.w	#511,%d1
2:	clr.l	(%a0)+
	dbra	%d1,2b
	move.l	#0x07000041,LEVELB
	lea	MMUREGS,%a0
	move.l	#0x7fff0002,(%a0)	| CRP: upper limit 0x7fff, short descriptors
	move.l	#ROOT,4(%a0)
	move.l	#0x80f08900,8(%a0)	| TC
	clr.l	12(%a0)			| TC off
	rts
