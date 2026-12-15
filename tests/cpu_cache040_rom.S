| Test Kickstart for the 68040/68060 instruction cache model
| (tests/cpu_cache040_test.py).
|
| A 512 KB ROM image for an A4000 with a 68040 or 68060, its MMU and 16 MB of
| A3000-style fast RAM at 0x07000000. It turns the overlay off, builds 4 KB
| page tables in that RAM, maps everything below 16 MB transparently and
| uncached (ITT0/DTT0), enables translation and the instruction cache (data
| cache off) and maps (all cacheable, write-through):
|   V1   0x07020000 -> P_A   0x07010000   code page, executed
|   V2   0x07021000 -> P_A   0x07010000   the same page: written, executed
|   VJ   0x07022000 -> P_J   0x07030000
|   VVEC 0x07023000 -> P_VEC 0x07033000   vector table (VBR)
|   VSTK 0x07024000 -> P_STK 0x07034000   supervisor stack
|   VH   0x07030000 -> P_H   0x07031000   a trap handler, at the virtual
|                                         address that is P_J's physical one
| Cases 0-11, results at RESULTS + n * 0x10, each at its own offset in P_A:
|   +0x0 code "moveq #1,d0; rts" written by V2, ICache emptied, run by V1
|   +0x4 the code made "moveq #2" by V2, run by V2 (same physical line)
|   +0x8 run by V1 again
|   +0xc run by V1 after the case's cache operation, An = physical address
| Case 12 (RESULTS + 0xc0): "moveq #1" written at P_J, ICache emptied, a trap
| taken to VH, P_J made "moveq #2", then P_J run by VJ.
| DONE (0xfff4) is set to 0x600df00d at the end; UNEXP (0xfff0) is set by any
| exception (vector offset in the low word) and the ROM stops.
|
| Build: m68k-linux-gnu-as -m68040 -o rom.o cpu_cache040_rom.S
|        m68k-linux-gnu-ld -e 0xf80000 -Ttext=0xf80000 -o rom.elf rom.o
|        m68k-linux-gnu-objcopy -O binary rom.elf rom.bin  (pad to 512 KB)

	.set	UNEXP, 0xfff0
	.set	DONE, 0xfff4
	.set	STACK0, 0x1f000
	.set	RESULTS, 0x40000
	.set	ROOT, 0x07000000	| 128 entries, 512-byte aligned
	.set	PTRT, 0x07000200	| 128 entries, 512-byte aligned
	.set	PAGET, 0x07000400	| 64 entries: logical 0x07000000-0x0703ffff
	.set	P_A, 0x07010000
	.set	P_J, 0x07030000
	.set	P_H, 0x07031000
	.set	P_VEC, 0x07033000
	.set	P_STK, 0x07034000
	.set	V1, 0x07020000
	.set	V2, 0x07021000
	.set	VJ, 0x07022000
	.set	VVEC, 0x07023000
	.set	VSTK, 0x07024000
	.set	VH, 0x07030000
	.set	PAGE, 0x001		| page descriptor: resident, cacheable write-through
	.set	TABLE, 0x002		| table descriptor: resident
	.set	TTR0, 0x0000c040	| 0x00xxxxxx, both modes, noncacheable
	.set	OLD, 0x70014e75		| moveq #1,%d0; rts
	.set	NEW, 0x70024e75		| moveq #2,%d0; rts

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
	lea	STACK0,%sp
	moveq	#0,%d0
	movec	%d0,%vbr
	movec	%d0,%cacr
	movec	%d0,%tc
	clr.l	UNEXP
	clr.l	DONE

	| every vector to unexp, in chip RAM (until translation is on) and in P_VEC
	lea	0,%a0
	lea	P_VEC,%a2
	lea	unexp,%a1
	move.w	#255,%d1
1:	move.l	%a1,(%a0)+
	move.l	%a1,(%a2)+
	dbra	%d1,1b

	| clear the tables and the results, then the mappings
	lea	ROOT,%a0
	move.w	#(0x500/4)-1,%d1
1:	clr.l	(%a0)+
	dbra	%d1,1b
	lea	RESULTS,%a0
	move.w	#63,%d1
1:	clr.l	(%a0)+
	dbra	%d1,1b
	move.l	#PTRT+TABLE,ROOT+(0x07000000>>25)*4
	move.l	#PAGET+TABLE,PTRT+((0x07000000>>18)&0x7f)*4
	move.l	#P_A+PAGE,PAGET+((V1>>12)&0x3f)*4
	move.l	#P_A+PAGE,PAGET+((V2>>12)&0x3f)*4
	move.l	#P_J+PAGE,PAGET+((VJ>>12)&0x3f)*4
	move.l	#P_VEC+PAGE,PAGET+((VVEC>>12)&0x3f)*4
	move.l	#P_STK+PAGE,PAGET+((VSTK>>12)&0x3f)*4
	move.l	#P_H+PAGE,PAGET+((VH>>12)&0x3f)*4

	move.l	#TTR0,%d0
	movec	%d0,%itt0
	movec	%d0,%dtt0
	moveq	#0,%d0
	movec	%d0,%itt1
	movec	%d0,%dtt1
	move.l	#ROOT,%d0
	movec	%d0,%urp
	movec	%d0,%srp
	pflusha
	move.l	#0x8000,%d0		| enable, 4 KB pages
	movec	%d0,%tc
	lea	VSTK+0x1000,%sp
	move.l	#VVEC,%d0
	movec	%d0,%vbr
	cinva	%bc
	move.l	#0x8000,%d0		| instruction cache on, data cache off
	movec	%d0,%cacr

	| cases 0-11: the cache operation is run with %a0 = physical address
	.macro	CASE n, insn, ops:vararg
	moveq	#\n,%d3
	bsr	case_pre
	\insn	\ops
	bsr	case_post
	.endm
	CASE	0, cinvl, %ic,(%a0)
	CASE	1, cinvp, %ic,(%a0)
	CASE	2, cpushl, %ic,(%a0)
	CASE	3, cpushp, %ic,(%a0)
	CASE	4, cpushl, %bc,(%a0)
	CASE	5, cpushp, %bc,(%a0)
	CASE	6, cinva, %ic
	CASE	7, cpusha, %ic
	CASE	8, cinvl, %dc,(%a0)	| the data cache only: the old code stays
	CASE	9, nop, 			| none: the old code stays
	CASE	10, cinvl, %bc,(%a0)
	CASE	11, cinvp, %bc,(%a0)

	| case 12: a trap to VH must not cache the line at physical VH (= P_J)
	lea	VJ+0x100,%a1
	lea	VH+0x100,%a2
	move.l	#OLD,(%a1)
	move.l	#0x4e734e71,(%a2)	| rte; nop
	move.l	%a2,VVEC+33*4		| trap #1
	cinva	%ic
	trap	#1
	move.l	#NEW,(%a1)
	jsr	(%a1)
	move.l	%d0,RESULTS+0xc0
	lea	unexp,%a1
	move.l	%a1,VVEC+33*4

	move.l	#0x600df00d,DONE
2:	bra.s	2b

	| %d3 = case: %a1 = V1 + off, %a2 = V2 + off, %a0 = P_A + off, %a4 = results
case_pre:
	move.l	%d3,%d0
	lsl.l	#6,%d0
	add.l	#0x100,%d0		| each case its own lines and sets
	lea	V1,%a1
	add.l	%d0,%a1
	lea	V2,%a2
	add.l	%d0,%a2
	lea	P_A,%a0
	add.l	%d0,%a0
	move.l	%d3,%d0
	lsl.l	#4,%d0
	lea	RESULTS,%a4
	add.l	%d0,%a4
	move.l	#OLD,(%a2)
	cinva	%ic
	jsr	(%a1)
	move.l	%d0,(%a4)+
	move.l	#NEW,(%a2)
	jsr	(%a2)
	move.l	%d0,(%a4)+
	jsr	(%a1)
	move.l	%d0,(%a4)+
	rts

case_post:
	jsr	(%a1)
	move.l	%d0,(%a4)+
	rts

unexp:
	move.w	6(%sp),%d0
	and.l	#0xfff,%d0
	or.l	#0xdead0000,%d0
	move.l	%d0,UNEXP
2:	bra.s	2b
