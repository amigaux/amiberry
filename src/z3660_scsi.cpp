/*
 * Amiberry - Z3660 accelerator native SCSI ("piscsi" mailbox) emulation.
 *
 * The Z3660 accelerator does not carry a real SCSI chip. Its onboard SCSI is
 * the PiStorm "piscsi" mailbox protocol, ported to the Z3660's Zynq ARM. It is
 * a tiny, synchronous MMIO register file plus a shared 64KB bounce buffer:
 * there is no SCSI bus, no phases, no interrupt and no polled status. A single
 * write to the READ/WRITE command register both triggers and completes a whole
 * block transfer (on real hardware the ARM finishes the transfer before the
 * Zorro III bus cycle returns), so we perform the file I/O inline in the put
 * handler - instant in guest time, which is faithful to the blocking cycle.
 *
 * All non-data SCSI commands (INQUIRY, READ CAPACITY, MODE SENSE, TEST UNIT
 * READY, REQUEST SENSE, CD write-reject, ...) are synthesised on the Amiga side
 * by the drivers from the geometry / device-type registers - both the native
 * AMIX kernel driver and the AmigaOS z3660_scsi.device do this. Consequently
 * this model needs no SCSI/CDB parsing whatsoever: it is a register file plus a
 * block read/write engine over raw hardfile / ISO backing.
 *
 * Board identity: Zorro III AutoConfig, manufacturer 0x144B, product 0x01. The
 * register window is at board_base + 0x2000; the bounce buffer at
 * board_base + 0x80000 (64KB). The board is a large Z3 window; the firmware's
 * ethernet register file (board_base + 0x104..0x1A8) and its frame windows
 * (board_base + 0x07ED0000..) are modelled as an idle NIC with no link, or
 * with eth_tap=<ifname> as a NIC on a host tap - see "Ethernet" below.
 *
 * Register map and transfer semantics are the protocol owned by the Z3660
 * firmware (repo Z3660: z3660-firmware/.../scsi/scsi.c + z3660_scsi_enums.h) and
 * consumed by amix-z3660scsi/src/z3660.c and z3660-drivers/scsi/z3660_scsi.c.
 */

#include "sysconfig.h"
#include "sysdeps.h"

#ifdef WITH_Z3660

#include "options.h"
#include "memory.h"
#include "newcpu.h"
#include "custom.h"
#include "autoconf.h"
#include "rommgr.h"
#include "devices.h"
#include "filesys.h"
#include "blkdev.h"
#include "gui.h"
#include "ethernet.h"
#include "uaenet.h"
#include "z3660_scsi.h"

/* --- Board geometry ------------------------------------------------------ */

#define Z3660_MANUFACTURER	0x144B
#define Z3660_PRODUCT		0x01
#define Z3660_BOARD_SIZE	0x08000000		/* 128 MB Z3 window */
#define Z3660_BOARD_MASK	(Z3660_BOARD_SIZE - 1)

#define PISCSI_OFFSET		0x00002000		/* register window base   */
#define PISCSI_REGSIZE		0x00010000		/* register window length */
#define PISCSI_CMD_ROM		0x00004000		/* ROM appears at reg+0x4000 (= board+0x6000) */
#define BOUNCE_OFFSET		0x00080000		/* shared bounce buffer   */
#define BOUNCE_SIZE			0x00010000		/* 64 KB                  */
#define BOUNCE_THRESH		0x08000000		/* buffers below this are bounced */

#define Z3660_ROM_SIZE		16384			/* z3660_scsi.rom is 16 KB */
#define Z3660_TMPBUF_SIZE	0x00200000		/* staging for direct (non-bounce) DMA */

#define Z3660_NUM_UNITS		8

/* piscsi command-register offsets (from the register-window base) */
#define PI_WRITE		0x00		/* trigger block WRITE  (value = unit) */
#define PI_READ			0x04		/* trigger block READ   (value = unit) */
#define PI_DRVNUM		0x08		/* select unit (clamped > 16 -> 255)   */
#define PI_DRVTYPE		0x0C		/* read: 1 present, 0 absent           */
#define PI_BLOCKS		0x10		/* read: block count of selected unit  */
#define PI_CYLS			0x14
#define PI_HEADS		0x18
#define PI_SECS			0x1C
#define PI_READ_ADDR1	0x20		/* block / byte offset (low) */
#define PI_READ_ADDR2	0x24		/* byte length               */
#define PI_READ_ADDR3	0x28		/* guest buffer address      */
#define PI_READ_ADDR4	0x2C		/* byte offset high (READ64) */
#define PI_DEBUGME		0x30
#define PI_WRITE64		0x60		/* trigger WRITE64 (byte offset ADDR4:ADDR1) */
#define PI_READ64		0x64		/* trigger READ64                            */
#define PI_READBYTES	0x88		/* trigger READ  (ADDR1 = byte offset)  */
#define PI_WRITEBYTES	0x8C		/* trigger WRITE (ADDR1 = byte offset)  */
#define PI_DRVNUMX		0x90		/* select unit (no clamp) */
#define PI_USED_DMA		0x9C		/* read after READ: !=0 -> bounce used  */
#define PI_PDT			0xA0		/* read-only device type: 0 disk, 5 CD  */
#define PI_EXPBASE		0x290
#define PI_BLOCKSIZE0	0x200		/* + unit*4, read: block size (selects unit) */
#define PI_BLOCKS0		0x220		/* + unit*4, read: block count (selects unit) */
#define PI_WRITE_ADDR1	0x240
#define PI_WRITE_ADDR2	0x244
#define PI_WRITE_ADDR3	0x248
#define PI_WRITE_ADDR4	0x24C

/* the boot-ROM half of the protocol (firmware scsi.c, PISCSI_CMD_*) */
#define PI_DRIVER		0x50		/* W: copy + relocate the ROM driver to the value  */
#define PI_NEXTPART		0x54		/* W: next boot partition                         */
#define PI_GETPART		0x58		/* R: parameter packet of the current one, 0 = end */
#define PI_GETPRIO		0x5C		/* R: its boot priority (-128 if not bootable)     */
#define PI_GETFS		0x70		/* R: DosType of the current RDB filesystem, 0 = end */
#define PI_NEXTFS		0x74
#define PI_COPYFS		0x78
#define PI_FSSIZE		0x7C
#define PI_SETFSH		0x80		/* W: DeviceNode of the current partition          */
#define PI_BLOCKSIZE	0x84		/* R: block size of the selected unit              */
#define PI_LOADFS		0x94
#define PI_GET_FS_INFO	0x98

/*
 * Boot ROM layout (z3660-drivers/scsi/bootrom.asm, firmware scsi.c): the
 * DiagArea is at ROM offset 0, served at board+0x6000 (er_InitDiagVec), and
 * the ROM finds its registers at (PC & 0xffff0000) + 0x2000. The driver is a
 * hunk file at ROM offset 0x1000 that the firmware copies, relocated in
 * place, into memory the ROM allocates; the firmware's ROM area is 128 KB,
 * zero past the file, and the partition parameter packets follow it.
 */
#define Z3660_DIAGVEC		0x6000
#define BOOT_DRIVER_OFFSET	0x1000
#define BOOT_ROM_AREA		0x20000
#define BOOT_DEVNAME_OFF	(BOOT_ROM_AREA - 0x100)
#define BOOT_PART_SLOT		0x100
#define BOOT_MAX_PARTS		128
#define BOOT_UNIT_PARTS		16
#define BOOT_MAX_RELOCS		4096
#define BOOT_MAX_HUNKS		16

#define PDT_DISK		0x00
#define PDT_CDROM		0x05

/*
 * Ethernet register file (board-relative, 32-bit big-endian ports) and frame
 * windows, as the firmware lays them out (z3660-drivers/common/z3660_regs.h,
 * firmware rtg/rtg.c read_rtg_register()/write_rtg_register(), memorymap.h).
 */
#define ZZ_CONFIG		0x104		/* W: int enable / ack; no read case  */
#define ZZ_ETH_TX		0x190		/* W length = send; R = send result   */
#define ZZ_ETH_RX		0x194		/* W = consume the current RX slot    */
#define ZZ_ETH_MAC_HI	0x198		/* R/W: MAC[0..1]                     */
#define ZZ_ETH_MAC_LO	0x19C		/* R/W: MAC[2..5]                     */
#define ZZ_ETH_RX_ADDR	0x1A4		/* R: board offset of current RX slot */
#define ZZ_INT_STATUS	0x1A8		/* R: pending ETH=1 AUDIO=2 USB=4     */
#define ZZ_ETH_REGS_END	0x200
#define ETH_RX_BACKLOG	0x07ED0000	/* RX backlog ring, 2 KB slots        */
#define ETH_FRAMES_END	0x07F00000	/* + TX frame 0x07EE0000, GEM RX 0x07EF0000 */
#define ETH_TX_NO_LINK	1			/* ethernet_send_frame(): GEM not ready */
#define ETH_LOG_LIMIT	32

enum z3660_eth_mode {
	Z3660_ETH_IDENTITY = 0,			/* default: MAC + idle NIC, no link   */
	Z3660_ETH_NONE = 1,				/* unmodelled: every read returns 0   */
	Z3660_ETH_TAP = 2				/* eth_tap=<ifname>: frames on a host tap */
};

static const uae_u8 z3660_eth_default_mac[6] = { 0x02, 0x00, 0x00, 0x00, 0x36, 0x60 };

/* Optional verbose tracing of the mailbox (probe + block I/O). Off by default;
 * build with -DZ3660_DEBUG to follow the driver conversation during bring-up. */
#ifdef Z3660_DEBUG
#define Z3660_DBG(...)	write_log(__VA_ARGS__)
#else
#define Z3660_DBG(...)	do { } while (0)
#endif

#ifdef Z3660_DEBUG
/*
 * Per-command accounting. Every trigger write is one command; it is "issued"
 * when the write arrives and "completed" when the transfer (or the firmware's
 * no-op for an unmapped unit / zero length / read-only medium) has returned.
 * The model is synchronous, so the two must match whenever the guest is not
 * inside a trigger write; the running totals make a missing completion
 * visible in the log instead of inferred from gaps in the IO trace.
 */
static uae_u64 z3660_cmd_issued, z3660_cmd_completed;
static uae_u32 z3660_unmodelled_reads;

static void z3660_dbg_counts(const TCHAR *why)
{
	write_log(_T("Z3660: commands issued=%llu completed=%llu (%s)\n"),
		(unsigned long long)z3660_cmd_issued,
		(unsigned long long)z3660_cmd_completed, why);
}
#endif

/* --- State --------------------------------------------------------------- */

struct z3660_unit {
	bool present;
	bool is_cd;
	bool readonly;
	struct hardfiledata hfd;		/* raw backing (hardfile or ISO) */
	uae_u8 pdt;						/* PDT_DISK / PDT_CDROM */
	uae_u32 block_size;
	uae_u32 blocks;					/* total blocks (device capacity) */
	uae_u32 c, h, s;				/* CHS geometry (for the AmigaOS ROM driver) */
};

struct z3660_state {
	bool enabled;
	int configured;
	uaecptr baseaddress;
	uae_u32 board_mask;

	uae_u8 *rom;
	int rom_size;
	uae_u32 rom_mask;

	uae_u8 *bounce;					/* board+0x80000, 64 KB */
	uae_u8 *tmpbuf;					/* staging for direct DMA */

	struct z3660_unit units[Z3660_NUM_UNITS];

	/* latched mailbox registers */
	int cur_drive;
	uae_u32 read_addr[4];
	uae_u32 write_addr[4];
	uae_u32 used_dma;

	/* ethernet (z3660_rom_options: eth_identity|eth_none, mac=, eth_tap=) */
	int eth_mode;
	uae_u8 eth_mac[6];
	uae_u32 eth_config;
	uae_u32 eth_tx_result;
	int eth_logged;
	/* eth_tap: host backend and the firmware's backlog state */
	TCHAR eth_tapname[64];
	struct netdriverdata *eth_ndd;
	void *eth_sysdata;
	uae_u8 *eth_frames;				/* board+0x07ED0000..0x07F00000 */
	int eth_backlog;				/* frames_backlog */
	int eth_consumed;				/* frames_received_from_backlog */
	uae_u16 eth_serial;				/* frame_serial */
	bool eth_int_pending;
	int eth_tx_len;
	uae_u32 eth_rx_frames, eth_rx_filtered, eth_rx_dropped;
	uae_u32 eth_tx_frames, eth_tx_nolink, eth_tx_errors;

	/* boot ROM (z3660_rom_options=autoboot) */
	bool autoboot;
	uae_u8 autoconfig[16];
	bool drv_parsed;				/* the ROM driver's hunk table is valid */
	uae_u32 drv_nhunks;
	uae_u32 drv_hunk_off[BOOT_MAX_HUNKS];
	uae_u32 drv_nrelocs;
	struct { uae_u16 src, dst; uae_u32 off; } drv_relocs[BOOT_MAX_RELOCS];
	uae_u32 boot_part[BOOT_MAX_PARTS + 1];	/* parameter packets, 0-terminated */
	uae_s32 boot_prio[BOOT_MAX_PARTS + 1];
	int boot_cur_part;
};

static struct z3660_state z3660;

static bool unit_ok(int u)
{
	return u >= 0 && u < Z3660_NUM_UNITS && z3660.units[u].present;
}

/* --- Guest memory access for direct (non-bounce) DMA --------------------- */

static void z3660_copy_to_guest(uaecptr addr, const uae_u8 *src, int len)
{
	if (valid_address(addr, len)) {
		memcpy(get_real_address(addr), src, len);
	} else {
		for (int i = 0; i < len; i++)
			dma_put_byte(addr + i, src[i]);
	}
}

static void z3660_copy_from_guest(uaecptr addr, uae_u8 *dst, int len)
{
	if (valid_address(addr, len)) {
		memcpy(dst, get_real_address(addr), len);
	} else {
		for (int i = 0; i < len; i++)
			dst[i] = dma_get_byte(addr + i);
	}
}

/* --- Block I/O engine ---------------------------------------------------- */

/*
 * Run one block READ or WRITE, exactly as the firmware does. The command opcode
 * selects how the file offset is derived from the latched address registers:
 *   READ/WRITE (0x04/0x00)         : ADDR1 is a BLOCK number  -> off = ADDR1 * bs
 *   READBYTES/WRITEBYTES (0x88/8C) : ADDR1 is a BYTE offset    -> off = ADDR1
 *   READ64/WRITE64 (0x64/0x60)     : ADDR4:ADDR1 byte offset   -> off = (ADDR4<<32)|ADDR1
 * ADDR2 = byte length, ADDR3 = guest buffer physical address.
 *
 * Bounce contract (lockstep with the drivers, keyed on BOUNCE_THRESH):
 *   guest addr <  0x08000000 -> data goes via board+0x80000, used_dma = guest addr
 *   guest addr >= 0x08000000 -> data goes directly to/from guest RAM, used_dma = 0
 */
static void z3660_do_io(int unit, bool write, uae_u32 cmd)
{
	if (!unit_ok(unit))				/* unmapped drive: firmware no-ops the I/O */
		return;

	struct z3660_unit *u = &z3660.units[unit];
	uae_u32 *ap = write ? z3660.write_addr : z3660.read_addr;
	uae_u32 len = ap[1];
	uaecptr guest = ap[2];
	uae_u64 off;

	if (cmd == PI_READ || cmd == PI_WRITE)
		off = (uae_u64)ap[0] * u->block_size;
	else if (cmd == PI_READBYTES || cmd == PI_WRITEBYTES)
		off = ap[0];
	else /* READ64 / WRITE64 */
		off = ((uae_u64)ap[3] << 32) | ap[0];

	if (len == 0)
		return;

	bool bounced = guest < BOUNCE_THRESH;

	Z3660_DBG(_T("Z3660: IO unit=%d %s cmd=0x%02x lba=%llu len=%u guest=0x%08x %s #%llu\n"),
		unit, write ? _T("WRITE") : _T("READ"), cmd,
		(unsigned long long)(off / (u->block_size ? u->block_size : 512)), len, (uae_u32)guest,
		bounced ? _T("bounce") : _T("direct"), (unsigned long long)z3660_cmd_issued);

	if (write) {
		if (u->is_cd || u->readonly) {
			/* CD / read-only medium: never touch it (driver already CHECK
			 * CONDITIONs the WRITE). Match the firmware: no I/O, just log. */
			write_log(_T("Z3660: WRITE rejected to read-only unit %d (off=%llu len=%u)\n"),
				unit, (unsigned long long)off, len);
			z3660.used_dma = bounced ? guest : 0;
			return;
		}
		if (bounced) {
			if (len > BOUNCE_SIZE) {
				write_log(_T("Z3660: bounced WRITE len %u > bounce %u, clamped\n"), len, BOUNCE_SIZE);
				len = BOUNCE_SIZE;
			}
			hdf_write(&u->hfd, z3660.bounce, off, len);
			z3660.used_dma = guest;
		} else {
			uae_u32 done = 0;
			while (done < len) {
				uae_u32 chunk = len - done;
				if (chunk > Z3660_TMPBUF_SIZE)
					chunk = Z3660_TMPBUF_SIZE;
				z3660_copy_from_guest(guest + done, z3660.tmpbuf, chunk);
				hdf_write(&u->hfd, z3660.tmpbuf, off + done, chunk);
				done += chunk;
			}
			z3660.used_dma = 0;
		}
	} else {
		if (bounced) {
			if (len > BOUNCE_SIZE) {
				write_log(_T("Z3660: bounced READ len %u > bounce %u, clamped\n"), len, BOUNCE_SIZE);
				len = BOUNCE_SIZE;
			}
			hdf_read(&u->hfd, z3660.bounce, off, len);
			z3660.used_dma = guest;			/* nonzero -> driver copies out of bounce */
		} else {
			uae_u32 done = 0;
			while (done < len) {
				uae_u32 chunk = len - done;
				if (chunk > Z3660_TMPBUF_SIZE)
					chunk = Z3660_TMPBUF_SIZE;
				hdf_read(&u->hfd, z3660.tmpbuf, off + done, chunk);
				z3660_copy_to_guest(guest + done, z3660.tmpbuf, chunk);
				done += chunk;
			}
			z3660.used_dma = 0;
		}
	}
}

/* --- Boot ROM protocol ---------------------------------------------------- */

/*
 * With z3660_rom_options=autoboot the board advertises DIAGVALID and its
 * DiagArea (er_Type $93, the type the real card's ext-ROM ConfigDev carries),
 * and Kickstart runs z3660_scsi.rom the way it runs on the card. The ROM asks
 * the firmware for the rest through the registers below; this is the
 * firmware's side of that conversation (scsi.c, PISCSI_CMD_DRIVER ff.):
 *
 *   DRIVER  w  copy ROM+0x1000.. (the driver hunk file, 128 KB area) to the
 *              written address, relocate it in place, and lay out one
 *              MakeDosNode() parameter packet per RDB partition behind it
 *   GETPART r  the current packet (0 = no more), GETPRIO its boot priority,
 *   NEXTPART w the next one; SETFSH w the DeviceNode MakeDosNode() returned
 *   GETFS   r  0: filesystems stored in the RDB (FSHD/LSEG) are not loaded,
 *              so SETFSH gives every partition the firmware's "no handler"
 *              answer (dn_SegList 0, dn_GlobalVec -1) and Kickstart's own
 *              filesystem serves DOS partitions
 */

static uae_u32 be32(const uae_u8 *p)
{
	return ((uae_u32)p[0] << 24) | ((uae_u32)p[1] << 16) | ((uae_u32)p[2] << 8) | p[3];
}

static void put_be32(uae_u8 *p, uae_u32 v)
{
	p[0] = (uae_u8)(v >> 24);
	p[1] = (uae_u8)(v >> 16);
	p[2] = (uae_u8)(v >> 8);
	p[3] = (uae_u8)v;
}

/*
 * Parse the driver hunk file at ROM+0x1000 as the firmware's process_hunks()
 * does: a hunk's offset is the file offset just past its size word (so a BSS
 * hunk points at whatever follows it in the file, as on the card), and the
 * RELOC32 entries are kept for the copy. Parsing ends at the first word that
 * is not a hunk id, the ROM's zero padding.
 */
static void boot_parse_driver(void)
{
	const uae_u8 *rom = z3660.rom;
	const uae_u32 end = (uae_u32)z3660.rom_size;
	uae_u32 p = BOOT_DRIVER_OFFSET, cur = 0, id, n, table, first, last;

	z3660.drv_parsed = false;
	z3660.drv_nhunks = 0;
	z3660.drv_nrelocs = 0;
#define BOOT_RL(v) do { if (p + 4 > end) goto done; (v) = be32(rom + p); p += 4; } while (0)
	BOOT_RL(id);
	if (id != 0x3f3)
		goto bad;
	do {
		BOOT_RL(n);
		p += n * 4;					/* resident library names */
	} while (n);
	BOOT_RL(table);
	BOOT_RL(first);
	BOOT_RL(last);
	if (last < first || last - first + 1 > BOOT_MAX_HUNKS)
		goto bad;
	z3660.drv_nhunks = last - first + 1;
	p += table * 4;
	for (;;) {
		BOOT_RL(id);
		switch (id & 0x3fffffff) {
		case 0x3e9:					/* CODE */
		case 0x3ea:					/* DATA */
		case 0x3eb:					/* BSS  */
			BOOT_RL(n);
			if (cur >= BOOT_MAX_HUNKS)
				goto bad;
			z3660.drv_hunk_off[cur] = p - BOOT_DRIVER_OFFSET;
			if ((id & 0x3fffffff) != 0x3eb)
				p += (n & 0x3fffffff) * 4;
			break;
		case 0x3ec:					/* RELOC32 */
			for (;;) {
				uae_u32 cnt, target, off;
				BOOT_RL(cnt);
				if (!cnt)
					break;
				BOOT_RL(target);
				for (uae_u32 i = 0; i < cnt; i++) {
					BOOT_RL(off);
					if (z3660.drv_nrelocs >= BOOT_MAX_RELOCS)
						goto bad;
					z3660.drv_relocs[z3660.drv_nrelocs].src = (uae_u16)cur;
					z3660.drv_relocs[z3660.drv_nrelocs].dst = (uae_u16)target;
					z3660.drv_relocs[z3660.drv_nrelocs].off = off;
					z3660.drv_nrelocs++;
				}
			}
			break;
		case 0x3f0:					/* SYMBOL */
			for (;;) {
				BOOT_RL(n);
				if (!n)
					break;
				p += n * 4 + 4;
			}
			break;
		case 0x3f2:					/* END */
			cur++;
			break;
		default:
			goto done;
		}
	}
done:
#undef BOOT_RL
	if (z3660.drv_nhunks == 0 || cur < z3660.drv_nhunks)
		goto bad;
	for (uae_u32 i = 0; i < z3660.drv_nrelocs; i++) {
		if (z3660.drv_relocs[i].src >= z3660.drv_nhunks || z3660.drv_relocs[i].dst >= z3660.drv_nhunks)
			goto bad;
	}
	z3660.drv_parsed = true;
	write_log(_T("Z3660: boot ROM driver: %u hunks, %u relocations\n"), z3660.drv_nhunks, z3660.drv_nrelocs);
	return;
bad:
	write_log(_T("Z3660: boot ROM driver at ROM+0x%x is not a hunk file this model can relocate\n"), BOOT_DRIVER_OFFSET);
	z3660.drv_nhunks = 0;
	z3660.drv_nrelocs = 0;
}

/* Read len bytes at a byte offset of a unit's backing file. */
static bool boot_read(struct z3660_unit *u, uae_u64 off, uae_u8 *buf, uae_u32 len)
{
	return hdf_read(&u->hfd, buf, off, len) == (int)len;
}

/*
 * Find a unit's RigidDiskBlock the way the firmware's rdb_scan() does for an
 * image file: sector 0 on its magic alone; otherwise, when sector 0 is empty,
 * sectors 1..15 that carry the magic and a valid checksum (an Amix root).
 * Returns the sector, or -1.
 */
static int boot_find_rdb(struct z3660_unit *u, uae_u8 *blk)
{
	if (!boot_read(u, 0, blk, 512))
		return -1;
	if (be32(blk) == 0x5244534b)	/* 'RDSK' */
		return 0;
	for (int i = 0; i < 512; i++) {
		if (blk[i])
			return -1;
	}
	for (int s = 1; s < 16; s++) {
		if (!boot_read(u, (uae_u64)s * 512, blk, 512))
			return -1;
		uae_u32 summed = be32(blk + 4), sum = 0;
		if (be32(blk) != 0x5244534b || summed < 2 || summed > 128)
			continue;
		for (uae_u32 j = 0; j < summed; j++)
			sum += be32(blk + j * 4);
		if (sum == 0)
			return s;
	}
	return -1;
}

/*
 * One MakeDosNode() parameter packet per RDB partition of every disk unit, in
 * unit order, BOOT_PART_SLOT bytes each from base: the drive name, then at +0x20
 * {name, device name, unit, flags 0, DosEnvec}. A name already used by an
 * earlier partition gets "_<n>" appended, as the firmware does.
 */
static void boot_build_partitions(uaecptr base)
{
	static char names[BOOT_MAX_PARTS][40];
	int used[BOOT_MAX_PARTS];
	int nnames = 0, n = 0;
	uaecptr devname = base + BOOT_DEVNAME_OFF;
	uaecptr slot = base + BOOT_ROM_AREA;
	uae_u8 blk[512], pkt[BOOT_PART_SLOT];

	memset(z3660.boot_part, 0, sizeof z3660.boot_part);
	memset(z3660.boot_prio, 0, sizeof z3660.boot_prio);
	z3660.boot_cur_part = 0;

	for (int unit = 0; unit < Z3660_NUM_UNITS && n < BOOT_MAX_PARTS; unit++) {
		struct z3660_unit *u = &z3660.units[unit];
		if (!u->present || u->is_cd)
			continue;
		int at = boot_find_rdb(u, blk);
		if (at < 0)
			continue;
		uae_u32 bs = be32(blk + 16);			/* rdb_BlockBytes */
		uae_u32 next = be32(blk + 28);			/* rdb_PartitionList */
		if (bs < 256 || bs > 65536)
			bs = 512;
		for (int k = 0; k < BOOT_UNIT_PARTS && next != 0xffffffff && n < BOOT_MAX_PARTS; k++) {
			if (!boot_read(u, (uae_u64)next * bs, blk, 512) || be32(blk) != 0x50415254)	/* 'PART' */
				break;
			char name[40];
			int len = blk[36] < 31 ? blk[36] : 31;
			memcpy(name, blk + 37, len);
			name[len] = 0;
			int dup = -1;
			for (int i = 0; i < nnames; i++) {
				if (!strcmp(names[i], name))
					dup = i;
			}
			if (dup >= 0) {
				used[dup]++;
				snprintf(name + strlen(name), sizeof name - strlen(name), "_%d", used[dup]);
			} else {
				strcpy(names[nnames], name);
				used[nnames++] = 0;
			}
			uae_u32 envlongs = be32(blk + 128) + 1;	/* de_TableSize + 1 */
			if (envlongs > (BOOT_PART_SLOT - 0x30) / 4)
				envlongs = (BOOT_PART_SLOT - 0x30) / 4;
			memset(pkt, 0, sizeof pkt);
			strcpy((char *)pkt, name);
			put_be32(pkt + 0x20, slot);
			put_be32(pkt + 0x24, devname);
			put_be32(pkt + 0x28, unit);
			put_be32(pkt + 0x2c, 0);
			memcpy(pkt + 0x30, blk + 128, envlongs * 4);
			z3660_copy_to_guest(slot, pkt, sizeof pkt);

			uae_u32 flags = be32(blk + 20);			/* pb_Flags */
			uae_u32 dostype = be32(blk + 128 + 16 * 4);	/* de_DosType */
			z3660.boot_prio[n] = (flags & 1) ? (uae_s32)be32(blk + 128 + 15 * 4) : -128;
			z3660.boot_part[n] = slot + 0x20;
			write_log(_T("Z3660: boot partition %d: unit %d '%s' dostype %08x%s prio %d\n"),
				n, unit, name, dostype, (flags & 1) ? _T("") : _T(" (not bootable)"), z3660.boot_prio[n]);
			n++;
			slot += BOOT_PART_SLOT;
			next = be32(blk + 16);					/* pb_Next */
		}
	}
	z3660.boot_part[n] = 0;
}

static void boot_driver(uaecptr dst)
{
	const uae_u32 size = BOOT_ROM_AREA - BOOT_DRIVER_OFFSET;
	uae_u8 *buf = xcalloc(uae_u8, size);
	static const char devname[] = "z3660_scsi.device";

	for (uae_u32 i = 0; i < size && BOOT_DRIVER_OFFSET + i < (uae_u32)z3660.rom_size; i++)
		buf[i] = z3660.rom[BOOT_DRIVER_OFFSET + i];
	for (uae_u32 i = 0; i < z3660.drv_nrelocs; i++) {
		uae_u32 at = z3660.drv_hunk_off[z3660.drv_relocs[i].src] + z3660.drv_relocs[i].off;
		if (at + 4 <= size)
			put_be32(buf + at, be32(buf + at) + dst + z3660.drv_hunk_off[z3660.drv_relocs[i].dst]);
	}
	z3660_copy_to_guest(dst, buf, size);
	xfree(buf);
	z3660_copy_to_guest(dst + BOOT_DEVNAME_OFF, (const uae_u8 *)devname, sizeof devname);
	write_log(_T("Z3660: boot ROM driver copied to 0x%08x%s\n"), dst,
		z3660.drv_parsed ? _T(" and relocated") : _T(", NOT relocated"));
	boot_build_partitions(dst);
}

/* SETFSH with no RDB filesystem loaded: the firmware's "no handler" arm. */
static void boot_set_fs_handler(uaecptr node)
{
	static const uae_u8 seglist_globvec[8] = { 0, 0, 0, 0, 0xff, 0xff, 0xff, 0xff };
	z3660_copy_to_guest(node + 32, seglist_globvec, sizeof seglist_globvec);
}

/* --- Register file ------------------------------------------------------- */

static uae_u32 z3660_reg_read(uae_u32 reg)
{
	int u = z3660.cur_drive;

	if (reg >= PI_READ_ADDR1 && reg <= PI_READ_ADDR4)
		return z3660.read_addr[(reg - PI_READ_ADDR1) / 4];
	if (reg >= PI_WRITE_ADDR1 && reg <= PI_WRITE_ADDR4)
		return z3660.write_addr[(reg - PI_WRITE_ADDR1) / 4];
	if (reg >= PI_BLOCKSIZE0 && reg < PI_BLOCKSIZE0 + Z3660_NUM_UNITS * 4) {
		z3660.cur_drive = (reg - PI_BLOCKSIZE0) / 4;		/* firmware side-effect */
		return unit_ok(z3660.cur_drive) ? z3660.units[z3660.cur_drive].block_size : 0;
	}
	if (reg >= PI_BLOCKS0 && reg < PI_BLOCKS0 + Z3660_NUM_UNITS * 4) {
		z3660.cur_drive = (reg - PI_BLOCKS0) / 4;			/* firmware side-effect */
		return unit_ok(z3660.cur_drive) ? z3660.units[z3660.cur_drive].blocks : 0;
	}

	switch (reg) {
	case PI_DRVNUM:
		return z3660.cur_drive;
	case PI_DRVTYPE:
		Z3660_DBG(_T("Z3660: DRVTYPE probe unit=%d -> %d\n"), u, unit_ok(u) ? 1 : 0);
		return unit_ok(u) ? 1 : 0;
	case PI_PDT:
		Z3660_DBG(_T("Z3660: PDT unit=%d -> 0x%02x\n"), u, unit_ok(u) ? z3660.units[u].pdt : 0);
		return unit_ok(u) ? z3660.units[u].pdt : 0;
	case PI_BLOCKS:
		return unit_ok(u) ? z3660.units[u].blocks : 0;
	case PI_CYLS:
		return unit_ok(u) ? z3660.units[u].c : 0;
	case PI_HEADS:
		return unit_ok(u) ? z3660.units[u].h : 0;
	case PI_SECS:
		return unit_ok(u) ? z3660.units[u].s : 0;
	case PI_USED_DMA: {
		uae_u32 v = z3660.used_dma;
		z3660.used_dma = 0;					/* reading clears it */
		return v;
	}
	case PI_BLOCKSIZE:
		return unit_ok(u) ? z3660.units[u].block_size : 0;
	case PI_GETPART:
		return z3660.boot_part[z3660.boot_cur_part];
	case PI_GETPRIO:
		return (uae_u32)z3660.boot_prio[z3660.boot_cur_part];
	case PI_GETFS:
	case PI_FSSIZE:
		return 0;							/* no RDB filesystem loaded */
	case PI_GET_FS_INFO:
		return 1;							/* no handler for the partition's DosType */
	default:
		return 0;
	}
}

static void z3660_trigger(int unit, bool write, uae_u32 cmd)
{
#ifdef Z3660_DEBUG
	z3660_cmd_issued++;
#endif
	z3660_do_io(unit, write, cmd);
#ifdef Z3660_DEBUG
	z3660_cmd_completed++;
	if ((z3660_cmd_completed & 1023) == 0)
		z3660_dbg_counts(_T("periodic"));
#endif
}

static void z3660_reg_write(uae_u32 reg, uae_u32 val)
{
	if (reg >= PI_READ_ADDR1 && reg <= PI_READ_ADDR4) {
		z3660.read_addr[(reg - PI_READ_ADDR1) / 4] = val;
		return;
	}
	if (reg >= PI_WRITE_ADDR1 && reg <= PI_WRITE_ADDR4) {
		z3660.write_addr[(reg - PI_WRITE_ADDR1) / 4] = val;
		return;
	}

	switch (reg) {
	case PI_DRVNUM:
		z3660.cur_drive = (val > 16) ? 255 : (int)val;
		break;
	case PI_DRVNUMX:
		z3660.cur_drive = (int)val;
		break;
	case PI_READ:
	case PI_READBYTES:
	case PI_READ64:
		z3660_trigger((int)val, false, reg);
		break;
	case PI_WRITE:
	case PI_WRITEBYTES:
	case PI_WRITE64:
		z3660_trigger((int)val, true, reg);
		break;
	case PI_DEBUGME:
		write_log(_T("Z3660: DEBUGME %u\n"), val);
		break;
	case PI_EXPBASE:
		/* AmigaOS ROM driver announces mountlist device names; no-op here. */
		break;
	/* the boot ROM's side of the protocol: only with autoboot, i.e. only
	 * when this board's DiagArea is what is talking */
	case PI_DRIVER:
		if (z3660.autoboot)
			boot_driver(val);
		break;
	case PI_NEXTPART:
		if (z3660.boot_part[z3660.boot_cur_part])
			z3660.boot_cur_part++;
		break;
	case PI_SETFSH:
		if (z3660.autoboot && val)
			boot_set_fs_handler(val);
		break;
	case PI_LOADFS:
		z3660.read_addr[3] = 0xffffffff;	/* nothing in the board's fs storage */
		break;
	default:
		/* NEXTFS/COPYFS never come (GETFS reads 0); anything else is ignored
		 * so a driver probing for it cannot destabilise the machine */
		break;
	}
}

/* --- Ethernet ------------------------------------------------------------- */

/*
 * Two models of the firmware's ethernet, chosen by z3660_rom_options:
 *
 * Identity (default). What a driver's probe and idle poll see on a board whose
 * PHY has no link: a stable station address, an empty RX backlog and a send
 * path that answers "not ready". Nothing reaches a host network.
 *
 *   MAC_HI/LO   read the station address; writes replace it (SetMac)
 *   CONFIG      writes kept (interrupt enable/ack); no read case, all ones
 *   ETH_TX      a length write sends: here dropped, and the result register
 *               reads ETH_TX_NO_LINK (1), the firmware's "GEM not ready"
 *   ETH_RX      consume strobe: the backlog is empty, so nothing moves
 *   RX_ADDR     the cursor stays on backlog slot 0 (board+0x07ED0000)
 *   INT_STATUS  never asserts
 *   frames      0x07ED0000..0x07F00000 read as zeros, so slot 0's serial is 0
 *               and a driver starting from serial 0 sees an empty ring;
 *               writes (the TX staging frame) are dropped
 *
 * Tap (eth_tap=<ifname>). The same register file with a link: frames go to
 * and come from a host tap (or a bridge, on which a tap is created) through
 * the uaenet backend. The frame model is the firmware's (ethernet.c,
 * rtg/rtg.c, memorymap.h):
 *
 *   RX backlog  board+0x07ED0000, 2048-byte slots; a received frame is stored
 *               at slot[backlog] as [len.w][serial.w][frame] (RX_FRAME_PAD 4),
 *               payload first, len and serial last; serial is a 16-bit count
 *               of every received frame, starting at 1 (ethernet.c
 *               xEmacPsRecvHandler)
 *   RX_ADDR     backlog + consumed*2048 (ethernet_current_receive_ptr)
 *   ETH_RX      ethernet_receive_frame(): consumed++; once consumed reaches
 *               backlog both reset to 0 and the consumed slot's serial is
 *               copied into slot 0, so a driver comparing serials stops there
 *   filter      the GEM's default options: own unicast MAC and broadcast
 *               only, FCS stripped; frames shorter than 60 bytes are padded
 *               to the wire minimum
 *   ETH_TX      the frame staged at board+0x07EE0000 is sent with the written
 *               length; the register then reads 0 (sent)
 *   INT_STATUS  ETH (bit 0) pends while the ETH interrupt is enabled
 *               (CONFIG bit 0) and the backlog is not empty; CONFIG 8|16 acks
 *
 * Approximated: the backlog holds 32 slots (the 64 KB the memory map gives
 * it and the bound drivers check against; the firmware counts to 64 into
 * the TX area) and a frame arriving at a full backlog is dropped, where the
 * firmware drops it and restarts the backlog at slot 0. The ETH interrupt is
 * a status bit only: INT6 is not raised (the Amix driver polls). A reset
 * clears the backlog and restarts the serial count.
 *
 * eth_none restores the unmodelled window (all reads 0), which is what makes a
 * driver's "no ethernet" path reachable on the bench.
 */
#define ETH_TX_FRAME	0x07EE0000	/* TX staging frame                    */
#define ETH_FRAME_SIZE	2048
#define ETH_RX_PAD		4			/* [len.w][serial.w] slot header        */
#define ETH_RX_SLOTS	32
#define ETH_MIN_FRAME	60
#define ETH_MAX_FRAME	1518
#define ETH_WINDOW_SIZE	(ETH_FRAMES_END - ETH_RX_BACKLOG)
#define ETH_INT_ETH		1

static bool eth_on(void)
{
	return z3660.eth_mode != Z3660_ETH_NONE;
}

static bool eth_tap_up(void)
{
	return z3660.eth_mode == Z3660_ETH_TAP && z3660.eth_ndd && z3660.eth_sysdata;
}

static bool eth_window(uae_u32 off)
{
	return (off >= ZZ_CONFIG && off < ZZ_ETH_REGS_END) ||
		(off >= ETH_RX_BACKLOG && off < ETH_FRAMES_END);
}

static void eth_log(const TCHAR *dir, uae_u32 off, int size, uae_u32 v)
{
#ifdef Z3660_DEBUG
	if (z3660.eth_logged >= ETH_LOG_LIMIT)
		return;
	z3660.eth_logged++;
	write_log(_T("Z3660 eth: %s board+0x%08x size %d = 0x%08x%s\n"), dir, off, size, v,
		z3660.eth_logged == ETH_LOG_LIMIT ? _T(" (further accesses not logged)") : _T(""));
#endif
}

static uae_u8 *eth_slot(int n)
{
	return z3660.eth_frames + n * ETH_FRAME_SIZE;
}

/* uaenet delivers host frames here, on the emulation thread (receive_poll). */
static void eth_gotfunc(void *dev, const uae_u8 *data, int len)
{
	const uae_u8 *m = z3660.eth_mac;
	static const uae_u8 bcast[6] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff };

	if (!z3660.eth_frames || len < 14)
		return;
	if (memcmp(data, m, 6) && memcmp(data, bcast, 6)) {
		z3660.eth_rx_filtered++;
		return;
	}
	if (len > ETH_MAX_FRAME || z3660.eth_backlog >= ETH_RX_SLOTS) {
		z3660.eth_rx_dropped++;
		return;
	}
	uae_u8 *s = eth_slot(z3660.eth_backlog);
	int flen = len < ETH_MIN_FRAME ? ETH_MIN_FRAME : len;
	memcpy(s + ETH_RX_PAD, data, len);
	if (flen > len)
		memset(s + ETH_RX_PAD + len, 0, flen - len);
	z3660.eth_serial++;
	s[0] = flen >> 8;
	s[1] = flen & 0xff;
	s[2] = z3660.eth_serial >> 8;
	s[3] = z3660.eth_serial & 0xff;
	z3660.eth_backlog++;
	z3660.eth_rx_frames++;
}

/* uaenet asks for the frame to send (ethernet_trigger, emulation thread). */
static int eth_getfunc(void *dev, uae_u8 *d, int *len)
{
	int n = z3660.eth_tx_len;
	if (n <= 0 || n > *len)
		return 0;
	memcpy(d, z3660.eth_frames + (ETH_TX_FRAME - ETH_RX_BACKLOG), n);
	*len = n;
	z3660.eth_tx_len = 0;
	return 1;
}

static void eth_hsync(void)
{
	if (!eth_tap_up())
		return;
	ethernet_receive_poll(z3660.eth_ndd, z3660.eth_sysdata);
	/* rtg.c ethernet_thread: re-assert ETH while enabled and frames wait */
	if ((z3660.eth_config & 1) && z3660.eth_backlog > 0)
		z3660.eth_int_pending = true;
}

/* ethernet.c ethernet_receive_frame() */
static void eth_rx_strobe(void)
{
	if (z3660.eth_backlog > 0) {
		uae_u8 *old = eth_slot(z3660.eth_consumed);
		z3660.eth_consumed++;
		if (z3660.eth_consumed >= z3660.eth_backlog) {
			uae_u8 s2 = old[2], s3 = old[3];
			z3660.eth_backlog = 0;
			z3660.eth_consumed = 0;
			eth_slot(0)[2] = s2;
			eth_slot(0)[3] = s3;
		}
	} else {
		z3660.eth_consumed = 0;
	}
}

static uae_u32 eth_reg_read(uae_u32 reg)
{
	const uae_u8 *m = z3660.eth_mac;

	switch (reg) {
	case ZZ_ETH_MAC_HI:
		return (m[0] << 8) | m[1];
	case ZZ_ETH_MAC_LO:
		return ((uae_u32)m[2] << 24) | (m[3] << 16) | (m[4] << 8) | m[5];
	case ZZ_ETH_TX:
		return z3660.eth_tx_result;
	case ZZ_ETH_RX_ADDR:
		return ETH_RX_BACKLOG + z3660.eth_consumed * ETH_FRAME_SIZE;
	case ZZ_INT_STATUS:
		if (eth_tap_up() && (z3660.eth_config & 1) && z3660.eth_int_pending)
			return ETH_INT_ETH;
		return 0;
	default:
		return 0xffffffff;			/* CONFIG and unlisted: no read case */
	}
}

static void eth_send(uae_u32 len)
{
	if (!eth_tap_up()) {
		z3660.eth_tx_result = ETH_TX_NO_LINK;	/* frame dropped */
		z3660.eth_tx_nolink++;
		return;
	}
	if (len == 0 || len > ETH_FRAME_SIZE) {
		z3660.eth_tx_result = 2;				/* firmware: BdRingAlloc error */
		z3660.eth_tx_errors++;
		return;
	}
	z3660.eth_tx_len = len;
	ethernet_trigger(z3660.eth_ndd, z3660.eth_sysdata);
	z3660.eth_tx_len = 0;
	z3660.eth_tx_result = 0;
	z3660.eth_tx_frames++;
}

static void eth_reg_write(uae_u32 reg, uae_u32 val)
{
	uae_u8 *m = z3660.eth_mac;

	switch (reg) {
	case ZZ_CONFIG:
		/* rtg.c: bit 3 = ack (bit 4 ETH), else bit 0 = ETH interrupt enable */
		if (val & 8) {
			if (val & 16)
				z3660.eth_int_pending = false;
		} else {
			z3660.eth_config = val;
			if (!(val & 1))
				z3660.eth_int_pending = false;
		}
		break;
	case ZZ_ETH_TX:
		eth_send(val);
		break;
	case ZZ_ETH_RX:
		if (eth_tap_up())
			eth_rx_strobe();
		break;
	case ZZ_ETH_MAC_HI:
		m[0] = (val >> 8) & 0xff;
		m[1] = val & 0xff;
		break;
	case ZZ_ETH_MAC_LO:
		m[2] = (val >> 24) & 0xff;
		m[3] = (val >> 16) & 0xff;
		m[4] = (val >> 8) & 0xff;
		m[5] = val & 0xff;
		break;
	default:
		break;
	}
}

static uae_u32 eth_read(uae_u32 off, int size)
{
	uae_u32 v = 0;
	if (off < ZZ_ETH_REGS_END) {
		uae_u32 rv = eth_reg_read(off & ~3u);
		int boff = off & 3;
		if (size == 4)
			v = rv;
		else if (size == 2)
			v = (rv >> (8 * (2 - boff))) & 0xffff;
		else
			v = (rv >> (8 * (3 - boff))) & 0xff;
	} else if (z3660.eth_frames) {
		uae_u32 fo = off - ETH_RX_BACKLOG;
		for (int i = 0; i < size; i++)
			v = (v << 8) | (fo + i < ETH_WINDOW_SIZE ? z3660.eth_frames[fo + i] : 0);
	}
	eth_log(_T("R"), off, size, v);
	return v;
}

static void eth_write(uae_u32 off, uae_u32 val, int size)
{
	eth_log(_T("W"), off, size, val);
	if (off < ZZ_ETH_REGS_END) {
		if (size == 4 && (off & 3) == 0)
			eth_reg_write(off, val);
	} else if (z3660.eth_frames) {
		uae_u32 fo = off - ETH_RX_BACKLOG;
		for (int i = 0; i < size; i++) {
			if (fo + i < ETH_WINDOW_SIZE)
				z3660.eth_frames[fo + i] = (val >> (8 * (size - 1 - i))) & 0xff;
		}
	}
}

static void eth_ring_reset(void)
{
	if (z3660.eth_frames)
		memset(z3660.eth_frames, 0, ETH_WINDOW_SIZE);
	z3660.eth_backlog = 0;
	z3660.eth_consumed = 0;
	z3660.eth_serial = 0;
	z3660.eth_int_pending = false;
	z3660.eth_config = 0;
	z3660.eth_tx_result = 0;
	z3660.eth_tx_len = 0;
}

static void eth_close(void)
{
	if (z3660.eth_ndd) {
		ethernet_close(z3660.eth_ndd, z3660.eth_sysdata);
		write_log(_T("Z3660: ethernet tap '%s' closed: rx %u (filtered %u, dropped %u), tx %u (no link %u, errors %u)\n"),
			z3660.eth_tapname, z3660.eth_rx_frames, z3660.eth_rx_filtered, z3660.eth_rx_dropped,
			z3660.eth_tx_frames, z3660.eth_tx_nolink, z3660.eth_tx_errors);
	}
	xfree(z3660.eth_sysdata);
	xfree(z3660.eth_frames);
	z3660.eth_sysdata = NULL;
	z3660.eth_frames = NULL;
	z3660.eth_ndd = NULL;
}

/* Bind a host tap (or bridge) by name. Returns false with the reason logged. */
static bool eth_tap_open(const TCHAR *name)
{
#ifdef WITH_UAENET_TAP
	struct netdriverdata *ndd = uaenet_tap_enumerate(name);
	if (!ndd || !ndd->active || !ndd->name || _tcsicmp(ndd->name, name)) {
		write_log(_T("Z3660: ethernet tap '%s' not found (no such tap or bridge in /sys/class/net)\n"), name);
		return false;
	}
	z3660.eth_sysdata = xcalloc(uae_u8, ethernet_getdatalength(ndd));
	z3660.eth_frames = xcalloc(uae_u8, ETH_WINDOW_SIZE);
	if (!z3660.eth_sysdata || !z3660.eth_frames ||
		!ethernet_open(ndd, z3660.eth_sysdata, NULL, eth_gotfunc, eth_getfunc, 0, z3660.eth_mac)) {
		write_log(_T("Z3660: ethernet tap '%s' could not be opened\n"), name);
		eth_close();
		return false;
	}
	z3660.eth_ndd = ndd;
	return true;
#else
	write_log(_T("Z3660: ethernet tap '%s' requested but this build has no tap backend\n"), name);
	return false;
#endif
}

static void eth_setup(struct romconfig *rc)
{
	const TCHAR *mac = NULL, *tap = NULL;

	eth_close();
	z3660.eth_mode = rc ? (rc->device_settings & 1) : Z3660_ETH_IDENTITY;
	if (rc) {
		/* configtext holds the string settings in order: mac, then eth_tap */
		mac = rc->configtext;
		tap = mac + _tcslen(mac) + 1;
		if (tap >= rc->configtext + ROMCONFIG_CONFIGTEXT_LEN)
			tap = NULL;
	}
	memcpy(z3660.eth_mac, z3660_eth_default_mac, sizeof z3660.eth_mac);
	if (mac && mac[0] && !ethernet_getmac(z3660.eth_mac, mac)) {
		write_log(_T("Z3660: ethernet mac '%s' is not xx:xx:xx:xx:xx:xx, using the default\n"), mac);
		memcpy(z3660.eth_mac, z3660_eth_default_mac, sizeof z3660.eth_mac);
	}
	z3660.eth_logged = 0;
	z3660.eth_rx_frames = z3660.eth_rx_filtered = z3660.eth_rx_dropped = 0;
	z3660.eth_tx_frames = z3660.eth_tx_nolink = z3660.eth_tx_errors = 0;
	z3660.eth_tapname[0] = 0;

	if (tap && tap[0]) {
		if (z3660.eth_mode == Z3660_ETH_NONE) {
			write_log(_T("Z3660: ethernet eth_tap=%s ignored, eth_none is set\n"), tap);
		} else {
			_tcsncpy(z3660.eth_tapname, tap, sizeof z3660.eth_tapname / sizeof(TCHAR) - 1);
			if (eth_tap_open(tap)) {
				z3660.eth_mode = Z3660_ETH_TAP;
			} else {
				write_log(_T("Z3660: *** ethernet tap '%s' unavailable, FALLING BACK to identity (no link) ***\n"), tap);
				z3660.eth_mode = Z3660_ETH_IDENTITY;
			}
		}
	}
	eth_ring_reset();

	const uae_u8 *m = z3660.eth_mac;
	if (z3660.eth_mode == Z3660_ETH_TAP) {
		write_log(_T("Z3660: ethernet tap '%s' bound, %02x:%02x:%02x:%02x:%02x:%02x\n"),
			z3660.eth_tapname, m[0], m[1], m[2], m[3], m[4], m[5]);
		write_log(_T("Z3660: ethernet link up\n"));
	} else if (z3660.eth_mode == Z3660_ETH_IDENTITY) {
		write_log(_T("Z3660: ethernet identity %02x:%02x:%02x:%02x:%02x:%02x, idle, no link\n"),
			m[0], m[1], m[2], m[3], m[4], m[5]);
	} else {
		write_log(_T("Z3660: ethernet not modelled (eth_none)\n"));
	}
}

/* --- Address-bank handlers ----------------------------------------------- */

static uae_u32 z3660_read(uaecptr addr, int size)
{
	uae_u32 off = addr & z3660.board_mask;

	/* register window (with the ROM window folded in at reg+0x4000) */
	if (off >= PISCSI_OFFSET && off < PISCSI_OFFSET + PISCSI_REGSIZE) {
		uae_u32 sub = off - PISCSI_OFFSET;
		if (sub >= PISCSI_CMD_ROM) {
			uae_u32 ro = sub - PISCSI_CMD_ROM;
			uae_u32 v = 0;
			for (int i = 0; i < size; i++) {
				uae_u8 b = (z3660.rom && ro + i < (uae_u32)z3660.rom_size) ? z3660.rom[(ro + i) & z3660.rom_mask] : 0xff;
				v = (v << 8) | b;
			}
			return v;
		}
		/* registers are 32-bit ports; assemble the requested width big-endian */
		uae_u32 rv = z3660_reg_read(sub & ~3u);
		int boff = sub & 3;
		if (size == 4)
			return rv;
		if (size == 2)
			return (rv >> (8 * (2 - boff))) & 0xffff;
		return (rv >> (8 * (3 - boff))) & 0xff;
	}

	/* shared bounce buffer (byte image, big-endian assembly) */
	if (off >= BOUNCE_OFFSET && off < BOUNCE_OFFSET + BOUNCE_SIZE) {
		uae_u32 bo = off - BOUNCE_OFFSET;
		uae_u32 v = 0;
		for (int i = 0; i < size; i++) {
			uae_u8 b = (bo + i < BOUNCE_SIZE) ? z3660.bounce[bo + i] : 0;
			v = (v << 8) | b;
		}
		return v;
	}

	if (eth_on() && eth_window(off))
		return eth_read(off, size);

#ifdef Z3660_DEBUG
	/* The rest of the window is not modelled and reads as 0 (with eth_none,
	 * that includes the ethernet register file). Say so, so a guest probe
	 * that fails on it is visible in the log. */
	if (z3660_unmodelled_reads++ < 64)
		write_log(_T("Z3660: read of unmodelled board+0x%08x (size %d) -> 0\n"), off, size);
#endif
	return 0;
}

static void z3660_write(uaecptr addr, uae_u32 val, int size)
{
	uae_u32 off = addr & z3660.board_mask;

	if (off >= PISCSI_OFFSET && off < PISCSI_OFFSET + PISCSI_REGSIZE) {
		uae_u32 sub = off - PISCSI_OFFSET;
		if (sub >= PISCSI_CMD_ROM)
			return;						/* ROM is read-only */
		/* the drivers only ever long-write registers (value = unit / latch) */
		if (size == 4 && (sub & 3) == 0)
			z3660_reg_write(sub, val);
		return;
	}

	if (off >= BOUNCE_OFFSET && off < BOUNCE_OFFSET + BOUNCE_SIZE) {
		uae_u32 bo = off - BOUNCE_OFFSET;
		for (int i = 0; i < size; i++) {
			if (bo + (size - 1 - i) < BOUNCE_SIZE)
				z3660.bounce[bo + (size - 1 - i)] = (val >> (8 * i)) & 0xff;
		}
		return;
	}

	if (eth_on() && eth_window(off))
		eth_write(off, val, size);
}

static uae_u32 REGPARAM2 z3660_lget(uaecptr addr) { return z3660_read(addr, 4); }
static uae_u32 REGPARAM2 z3660_wget(uaecptr addr) { return z3660_read(addr, 2); }
static uae_u32 REGPARAM2 z3660_bget(uaecptr addr) { return z3660_read(addr, 1); }
static void REGPARAM2 z3660_lput(uaecptr addr, uae_u32 v) { z3660_write(addr, v, 4); }
static void REGPARAM2 z3660_wput(uaecptr addr, uae_u32 v) { z3660_write(addr, v, 2); }
static void REGPARAM2 z3660_bput(uaecptr addr, uae_u32 v) { z3660_write(addr, v, 1); }

/* The boot ROM's Init runs in place at board+0x6000.., so instruction
 * fetches and the CPU's direct-pointer path must reach the ROM window. */
static bool z3660_rom_offset(uaecptr addr, uae_u32 size, uae_u32 *ro)
{
	uae_u32 off = addr & z3660.board_mask;

	if (!z3660.rom || off < PISCSI_OFFSET + PISCSI_CMD_ROM)
		return false;
	*ro = off - (PISCSI_OFFSET + PISCSI_CMD_ROM);
	return *ro + size <= (uae_u32)z3660.rom_size;
}

static uae_u8 *REGPARAM2 z3660_xlate(uaecptr addr)
{
	uae_u32 ro;
	if (z3660_rom_offset(addr, 0, &ro))
		return z3660.rom + ro;
	return default_xlate(addr);
}

static int REGPARAM2 z3660_check(uaecptr addr, uae_u32 size)
{
	uae_u32 ro;
	return z3660_rom_offset(addr, size, &ro);
}

static uae_u32 REGPARAM2 z3660_lgeti(uaecptr addr) { return z3660_read(addr, 4); }
static uae_u32 REGPARAM2 z3660_wgeti(uaecptr addr) { return z3660_read(addr, 2); }

static addrbank z3660_bank = {
	z3660_lget, z3660_wget, z3660_bget,
	z3660_lput, z3660_wput, z3660_bput,
	z3660_xlate, z3660_check, NULL, NULL, _T("Z3660 SCSI"),
	z3660_lgeti, z3660_wgeti,
	ABFLAG_IO | ABFLAG_SAFE, S_READ, S_WRITE
};

/* --- Lifecycle ----------------------------------------------------------- */

static void z3660_free_units(void)
{
	for (int i = 0; i < Z3660_NUM_UNITS; i++) {
		if (z3660.units[i].present) {
			hdf_close(&z3660.units[i].hfd);
			memset(&z3660.units[i], 0, sizeof(struct z3660_unit));
		}
	}
}

static void z3660_free(void)
{
#ifdef Z3660_DEBUG
	z3660_dbg_counts(_T("exit"));
#endif
	z3660_free_units();
	eth_close();
	xfree(z3660.rom);
	xfree(z3660.bounce);
	xfree(z3660.tmpbuf);
	z3660.rom = NULL;
	z3660.bounce = NULL;
	z3660.tmpbuf = NULL;
	z3660.enabled = false;
	z3660.configured = 0;
}

static void z3660_reset(int hardreset)
{
#ifdef Z3660_DEBUG
	z3660_dbg_counts(_T("reset"));
#endif
	z3660.configured = 0;
	z3660.cur_drive = 0;
	z3660.used_dma = 0;
	memset(z3660.read_addr, 0, sizeof z3660.read_addr);
	memset(z3660.write_addr, 0, sizeof z3660.write_addr);
	memset(z3660.boot_part, 0, sizeof z3660.boot_part);
	z3660.boot_cur_part = 0;
	eth_ring_reset();
}

/* --- AutoConfig ---------------------------------------------------------- */

/*
 * Explicit AutoConfig ID: manufacturer 0x144B, product 0x01, Zorro III, 128 MB.
 * The z3660_scsi.rom carries no AutoConfig header of its own (ROMINFO=0 on real
 * hardware - a PAL supplies it), so we do not derive AutoConfig from the ROM.
 *
 * By default DIAGVALID and the InitDiag vector are off: the board presents as a
 * plain AutoConfig SCSI board (found via the AMIX bootinfo autocon table) and
 * the machine boots from another controller. z3660_rom_options=autoboot sets
 * DIAGVALID with er_InitDiagVec 0x6000, er_Type $93 like the card's ext-ROM
 * ConfigDev, so Kickstart runs the boot ROM's DiagArea and the board boots
 * from its own disks (see "Boot ROM protocol"). It needs the ROM file; with
 * :ENABLED there is no DiagArea to advertise and the option is refused.
 */
static const uae_u8 z3660_autoconfig[16] = {
	0x80 | 0x03,			/* Z3 (0x80), 128 MB size code (3) with ext_size */
	Z3660_PRODUCT,			/* product 0x01 */
	0x20,					/* er_Flags: ext_size (use the extended size table) */
	0x00,
	(Z3660_MANUFACTURER >> 8) & 0xff,	/* 0x14 */
	Z3660_MANUFACTURER & 0xff,			/* 0x4B */
	0x00, 0x00, 0x00, 0x00,	/* serial */
	0x00, 0x00,				/* InitDiag vector (autoboot: 0x6000) */
	0x00, 0x00, 0x00, 0x00
};

#define Z3660_OPT_AUTOBOOT	2	/* z3660_settings bit 1 */

static void z3660_set_autoconfig(bool autoboot)
{
	memcpy(z3660.autoconfig, z3660_autoconfig, sizeof z3660.autoconfig);
	z3660.autoboot = autoboot;
	if (autoboot) {
		z3660.autoconfig[0] |= 0x10;		/* ERTF_DIAGVALID */
		z3660.autoconfig[10] = (Z3660_DIAGVEC >> 8) & 0xff;
		z3660.autoconfig[11] = Z3660_DIAGVEC & 0xff;
	}
}

bool z3660_scsi_init(struct autoconfig_info *aci)
{
	if (aci->postinit) {
		z3660.baseaddress = expamem_board_pointer;
		z3660.configured = 1;
		return true;
	}

	device_add_reset(z3660_reset);

	bool autoboot = aci->rc && (aci->rc->device_settings & Z3660_OPT_AUTOBOOT);

	if (!aci->doinit) {
		z3660_set_autoconfig(autoboot);
		memcpy(aci->autoconfig_bytes, z3660.autoconfig, sizeof aci->autoconfig_bytes);
		aci->autoconfigp = aci->autoconfig_bytes;
		aci->label = _T("Z3660");
		return true;
	}

	if (!z3660.bounce)
		z3660.bounce = xcalloc(uae_u8, BOUNCE_SIZE);
	if (!z3660.tmpbuf)
		z3660.tmpbuf = xcalloc(uae_u8, Z3660_TMPBUF_SIZE);

	if (!z3660.rom) {
		z3660.rom = xcalloc(uae_u8, Z3660_ROM_SIZE);
		memset(z3660.rom, 0xff, Z3660_ROM_SIZE);
		z3660.rom_size = Z3660_ROM_SIZE;
		z3660.rom_mask = Z3660_ROM_SIZE - 1;
		/* optional: z3660_scsi.rom served at board+0x6000 */
		load_rom_rc(aci->rc, ROMTYPE_Z3660, Z3660_ROM_SIZE, 0, z3660.rom, Z3660_ROM_SIZE, LOADROM_FILL);
	}

	z3660.enabled = true;
	z3660.board_mask = Z3660_BOARD_MASK;
	z3660.configured = 0;
	eth_setup(aci->rc);

	if (autoboot && z3660.rom[0] == 0xff) {
		write_log(_T("Z3660: autoboot needs z3660_rom_file to name the boot ROM; DIAGVALID not set\n"));
		autoboot = false;
	}
	z3660_set_autoconfig(autoboot);
	if (autoboot) {
		boot_parse_driver();
		write_log(_T("Z3660: autoboot: DIAGVALID, DiagArea at board+0x%04x\n"), Z3660_DIAGVEC);
	}

	aci->addrbank = &z3660_bank;
	aci->autoconfig_automatic = true;
	aci->autoconfigp = z3660.autoconfig;
	aci->label = _T("Z3660");

	device_add_exit(z3660_free, NULL);
	device_add_reset(z3660_reset);
	device_add_hsync(eth_hsync);
	return true;
}

/* --- Unit attach (hardfile controller mechanism) ------------------------- */

static void z3660_geometry(struct z3660_unit *u)
{
	/* Benign CHS the way the firmware makes them up (keeps the AmigaOS ROM
	 * driver's geometry maths away from divide-by-zero). The AMIX kernel
	 * driver ignores CHS and uses block count / block size directly. */
	u->h = 16;
	u->s = 63;
	if (u->blocks == 0)
		u->c = 1;
	else {
		u->c = u->blocks / (u->h * u->s);
		if (u->c == 0)
			u->c = 1;
	}
}

static void z3660_add_hd(int ch, struct uaedev_config_info *ci)
{
	if (ch < 0 || ch >= Z3660_NUM_UNITS)
		return;
	struct z3660_unit *u = &z3660.units[ch];
	if (u->present) {
		hdf_close(&u->hfd);
		memset(u, 0, sizeof *u);
	}

	memset(&u->hfd, 0, sizeof u->hfd);
	memcpy(&u->hfd.ci, ci, sizeof(struct uaedev_config_info));
	u->hfd.ci.readonly = ci->readonly;
	if (!hdf_open(&u->hfd, ci->rootdir)) {
		write_log(_T("Z3660: unit %d could not open hardfile '%s'\n"), ch, ci->rootdir);
		return;
	}
	u->present = true;
	u->is_cd = false;
	u->readonly = ci->readonly != 0;
	u->pdt = PDT_DISK;
	u->block_size = ci->blocksize ? ci->blocksize : 512;
	u->blocks = (uae_u32)(u->hfd.virtsize / u->block_size);
	z3660_geometry(u);
	z3660.enabled = true;
	write_log(_T("Z3660: unit %d = HD '%s' (%u blocks of %u)\n"),
		ch, ci->rootdir, u->blocks, u->block_size);
}

static void z3660_add_cd(int ch, struct uaedev_config_info *ci)
{
	if (ch < 0 || ch >= Z3660_NUM_UNITS)
		return;
	struct z3660_unit *u = &z3660.units[ch];
	if (u->present) {
		hdf_close(&u->hfd);
		memset(u, 0, sizeof *u);
	}

	/* The CD image is a raw ISO/UDF file; open it read-only as a plain
	 * hardfile and serve 2048-byte sectors. Path comes from the CD slot. */
	const TCHAR *iso = NULL;
	if (ci->device_emu_unit >= 0 && ci->device_emu_unit < MAX_TOTAL_SCSI_DEVICES)
		iso = currprefs.cdslots[ci->device_emu_unit].name;
	if (!iso || iso[0] == 0) {
		write_log(_T("Z3660: unit %d CD has no image (cd slot %d empty)\n"), ch, ci->device_emu_unit);
		return;
	}

	memset(&u->hfd, 0, sizeof u->hfd);
	u->hfd.ci.readonly = true;
	u->hfd.ci.blocksize = 2048;
	if (!hdf_open(&u->hfd, iso)) {
		write_log(_T("Z3660: unit %d could not open CD image '%s'\n"), ch, iso);
		return;
	}
	u->present = true;
	u->is_cd = true;
	u->readonly = true;
	u->pdt = PDT_CDROM;
	u->block_size = 2048;
	u->blocks = (uae_u32)(u->hfd.virtsize / u->block_size);
	z3660_geometry(u);
	z3660.enabled = true;
	write_log(_T("Z3660: unit %d = CD '%s' (%u blocks of %u)\n"),
		ch, iso, u->blocks, u->block_size);
}

void z3660_add_scsi_unit(int ch, struct uaedev_config_info *ci, struct romconfig *rc)
{
	if (ch < 0)
		return;						/* board-init probe with no unit */
	if (ci->type == UAEDEV_CD)
		z3660_add_cd(ch, ci);
	else if (ci->type == UAEDEV_HDF)
		z3660_add_hd(ch, ci);
}

#endif /* WITH_Z3660 */
