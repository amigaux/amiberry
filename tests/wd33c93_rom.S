| Test Kickstart for the A3000 onboard SCSI, WD33C93 + SDMAC
| (tests/wd33c93_test.py).
|
| A 512 KB ROM image for an A3000 (68030). It turns the overlay off, resets
| the WD33C93 and runs Select-and-Transfer READ(10) commands through the
| SDMAC, each into a buffer pre-filled with 0xeeeeeeee:
|   case 0  target 0 (disk), LBA 0, 512 bytes into chip RAM
|   case 1  target 3 (CD), LBA 16, 2048 bytes into chip RAM
|   case 2  target 3 (CD), LBA 16, one 2048-byte block with a count of 512
|           (the target holds more data than the count); then the release
|           an A3000 driver uses: Assert ATN, Negate ACK, a PIO Transfer Info
|           of 0x800 that discards bytes until the phase changes, and one
|           message byte, ABORT (0x06), in MESSAGE OUT
|   case 3  target 0, LBA 1, 512 bytes into chip RAM
|   case 4  target 0, LBA 2, 512 bytes into chip RAM
|   case 5  target 0, LBA 3, 512 bytes to 0x08000000 (motherboard RAM)
|   then the SDMAC is stopped and the WD reset, and
|   case 6  target 0, LBA 4, 512 bytes into chip RAM
| Each case stores at RESULTS + n * 0x40:
|     +0x00  1 if the WD interrupted, 0 if it did not within the time out
|     +0x04  SCSI status register        +0x08  command phase register
|     +0x0c  transfer count               +0x10  SDMAC address register
|     +0x14  ISTR read after the SDMAC was stopped
|     +0x18  the buffer's first long word +0x1c  target LUN register
|            (the status byte)
|     +0x20  case 2 only: auxiliary status after Assert ATN, status after
|            Negate ACK (+0x24), bytes discarded (+0x28), status that ended
|            the discard (+0x2c), status after the ABORT message (+0x30),
|            auxiliary status after it (+0x34)
| DONE (0xfff4) is set to 0x600df00d at the end; UNEXP (0xfff0) is set by any
| exception (vector offset in the low word) and the ROM stops.
|
| Build: m68k-linux-gnu-as -m68030 -o rom.o wd33c93_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	STACKTOP, 0x1f000
	.set	RESULTS, 0x40000
	.set	BUF, 0x20000
	.set	FARBUF, 0x08000000

	.set	DMAC, 0xdd0000
	.set	CNTR, DMAC+0x0a
	.set	ACRH, DMAC+0x0c
	.set	ACRL, DMAC+0x0e
	.set	ST_DMA, DMAC+0x12
	.set	ISTR, DMAC+0x1e
	.set	SP_DMA, DMAC+0x3e
	.set	SASR, DMAC+0x41
	.set	SCMD, DMAC+0x43

	.set	WAIT, 400000		| polls of the auxiliary status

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

	lea	RESULTS,%a0
	move.w	#0x400/4-1,%d1
1:	clr.l	(%a0)+
	dbra	%d1,1b

	lea	0,%a0
	lea	unexp,%a1
	move.w	#255,%d1
1:	move.l	%a1,(%a0)+
	dbra	%d1,1b

	bsr	wdreset

	lea	RESULTS+0x000,%a1	| case 0: disk, LBA 0
	moveq	#0,%d2
	move.l	#512,%d3
	lea	cdb_disk0,%a2
	lea	BUF,%a3
	bsr	doread

	lea	RESULTS+0x040,%a1	| case 1: CD, LBA 16, 2048
	moveq	#3,%d2
	move.l	#2048,%d3
	lea	cdb_cd16,%a2
	lea	BUF,%a3
	bsr	doread

	lea	RESULTS+0x080,%a1	| case 2: CD, one block, count 512
	moveq	#3,%d2
	move.l	#512,%d3
	lea	cdb_cd16,%a2
	lea	BUF,%a3
	bsr	doread
	bsr	release

	lea	RESULTS+0x0c0,%a1	| case 3: disk, LBA 1
	moveq	#0,%d2
	move.l	#512,%d3
	lea	cdb_disk1,%a2
	lea	BUF,%a3
	bsr	doread

	lea	RESULTS+0x100,%a1	| case 4: disk, LBA 2
	moveq	#0,%d2
	move.l	#512,%d3
	lea	cdb_disk2,%a2
	lea	BUF,%a3
	bsr	doread

	lea	RESULTS+0x140,%a1	| case 5: disk, LBA 3, to 0x08000000
	moveq	#0,%d2
	move.l	#512,%d3
	lea	cdb_disk3,%a2
	lea	FARBUF,%a3
	bsr	doread

	move.w	#0,SP_DMA
	bsr	wdreset

	lea	RESULTS+0x180,%a1	| case 6: disk, LBA 4, after the reset
	moveq	#0,%d2
	move.l	#512,%d3
	lea	cdb_disk4,%a2
	lea	BUF,%a3
	bsr	doread

	move.l	#0x600df00d,DONE
2:	bra.s	2b

| WD register d0 = d1
wdwr:
	move.b	%d0,SASR
	move.b	%d1,SCMD
	rts

| d1 = WD register d0
wdrd:
	move.b	%d0,SASR
	moveq	#0,%d1
	move.b	SCMD,%d1
	rts

| d4 = 1 when the WD interrupts, 0 after WAIT polls
waitint:
	move.l	#WAIT,%d5
1:	btst	#7,SASR
	bne.s	2f
	subq.l	#1,%d5
	bne.s	1b
	moveq	#0,%d4
	rts
2:	moveq	#1,%d4
	rts

| the overrun release of case 2 (a1 = its result slot)
release:
	moveq	#0x18,%d0		| Assert ATN
	moveq	#0x02,%d1
	bsr	wdwr
	bsr	settle
	move.b	SASR,%d1
	and.l	#0xff,%d1
	move.l	%d1,0x20(%a1)
	moveq	#0x18,%d0		| Negate ACK
	moveq	#0x03,%d1
	bsr	wdwr
	bsr	waitint
	moveq	#0x17,%d0
	bsr	wdrd
	move.l	%d1,0x24(%a1)
	moveq	#0x01,%d0		| PIO
	moveq	#0x0c,%d1
	bsr	wdwr
	moveq	#0x12,%d0		| TC = 0x800
	moveq	#0,%d1
	bsr	wdwr
	moveq	#0x13,%d0
	moveq	#8,%d1
	bsr	wdwr
	moveq	#0x14,%d0
	moveq	#0,%d1
	bsr	wdwr
	moveq	#0x18,%d0		| Transfer Info
	moveq	#0x20,%d1
	bsr	wdwr
	moveq	#0,%d6			| bytes discarded
	move.l	#WAIT,%d5
1:	move.b	SASR,%d1
	btst	#0,%d1			| DBR
	beq.s	2f
	moveq	#0x19,%d0
	bsr	wdrd
	addq.l	#1,%d6
	move.l	#WAIT,%d5
	bra.s	1b
2:	btst	#7,%d1			| INT: the phase changed
	bne.s	3f
	subq.l	#1,%d5
	bne.s	1b
3:	move.l	%d6,0x28(%a1)
	moveq	#0x17,%d0
	bsr	wdrd
	move.l	%d1,0x2c(%a1)
	moveq	#0x12,%d0		| TC = 1
	moveq	#0,%d1
	bsr	wdwr
	moveq	#0x13,%d0
	bsr	wdwr
	moveq	#0x14,%d0
	moveq	#1,%d1
	bsr	wdwr
	moveq	#0x18,%d0		| single-byte Transfer Info
	move.l	#0xa0,%d1
	bsr	wdwr
	move.l	#WAIT,%d5
4:	btst	#0,SASR
	bne.s	5f
	subq.l	#1,%d5
	bne.s	4b
5:	moveq	#0x19,%d0		| SCSI ABORT
	moveq	#0x06,%d1
	bsr	wdwr
	bsr	waitint
	moveq	#0x17,%d0
	bsr	wdrd
	move.l	%d1,0x30(%a1)
	bsr	settle
	move.b	SASR,%d1
	and.l	#0xff,%d1
	move.l	%d1,0x34(%a1)
	rts

| a short wait for a command that does not interrupt
settle:
	move.l	#2000,%d5
1:	subq.l	#1,%d5
	bne.s	1b
	rts

| reset the WD (own ID 7) and take its interrupt
wdreset:
	moveq	#0x00,%d0
	moveq	#0x07,%d1
	bsr	wdwr
	moveq	#0x18,%d0
	moveq	#0x00,%d1
	bsr	wdwr
	bsr	waitint
	moveq	#0x17,%d0
	bra	wdrd

| READ(10) through the SDMAC: a1 result slot, d2 target, d3 count,
| a2 the 10-byte CDB, a3 the buffer
doread:
	move.l	#0xeeeeeeee,(%a3)
	move.w	#0,SP_DMA
	move.w	#0,CNTR			| from SCSI to memory, no interrupt
	move.l	%a3,%d0
	swap	%d0
	move.w	%d0,ACRH
	swap	%d0
	move.w	%d0,ACRL
	move.w	#0,ST_DMA
	moveq	#0x01,%d0		| control: DMA mode
	move.l	#0x80,%d1
	bsr	wdwr
	moveq	#0x02,%d0		| time out period
	moveq	#0x20,%d1
	bsr	wdwr
	moveq	#0x15,%d0
	move.l	%d2,%d1
	bsr	wdwr
	moveq	#0x0f,%d0
	moveq	#0,%d1
	bsr	wdwr
	moveq	#0x10,%d0
	moveq	#0,%d1
	bsr	wdwr
	moveq	#0x12,%d0
	move.l	%d3,%d1
	swap	%d1
	bsr	wdwr
	moveq	#0x13,%d0
	move.l	%d3,%d1
	lsr.l	#8,%d1
	bsr	wdwr
	moveq	#0x14,%d0
	move.l	%d3,%d1
	bsr	wdwr
	moveq	#0x03,%d0		| the CDB, registers 0x03-0x0c
	moveq	#9,%d6
1:	move.b	(%a2)+,%d1
	bsr	wdwr
	addq.l	#1,%d0
	dbra	%d6,1b
	moveq	#0x18,%d0		| Select-and-Transfer
	moveq	#0x09,%d1
	bsr	wdwr
	bsr	waitint
	move.l	%d4,(%a1)
	moveq	#0x17,%d0
	bsr	wdrd
	move.l	%d1,4(%a1)
	moveq	#0x10,%d0
	bsr	wdrd
	move.l	%d1,8(%a1)
	moveq	#0x12,%d0
	bsr	wdrd
	move.l	%d1,%d7
	lsl.l	#8,%d7
	moveq	#0x13,%d0
	bsr	wdrd
	or.l	%d1,%d7
	lsl.l	#8,%d7
	moveq	#0x14,%d0
	bsr	wdrd
	or.l	%d1,%d7
	move.l	%d7,12(%a1)
	move.w	ACRH,%d7
	swap	%d7
	move.w	ACRL,%d7
	move.l	%d7,16(%a1)
	move.w	#0,SP_DMA
	moveq	#0,%d7
	move.w	ISTR,%d7
	move.l	%d7,20(%a1)
	move.l	(%a3),24(%a1)
	moveq	#0x0f,%d0
	bsr	wdrd
	move.l	%d1,28(%a1)
	rts

unexp:
	move.w	6(%sp),%d0
	and.l	#0xfff,%d0
	or.l	#0xdead0000,%d0
	move.l	%d0,UNEXP
2:	bra.s	2b

	| READ(10): 28, flags, LBA (4), group, count (2), control
cdb_disk0:
	.byte	0x28, 0, 0, 0, 0, 0, 0, 0, 1, 0
cdb_disk1:
	.byte	0x28, 0, 0, 0, 0, 1, 0, 0, 1, 0
cdb_disk2:
	.byte	0x28, 0, 0, 0, 0, 2, 0, 0, 1, 0
cdb_disk3:
	.byte	0x28, 0, 0, 0, 0, 3, 0, 0, 1, 0
cdb_disk4:
	.byte	0x28, 0, 0, 0, 0, 4, 0, 0, 1, 0
cdb_cd16:
	.byte	0x28, 0, 0, 0, 0, 16, 0, 0, 1, 0
