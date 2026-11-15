#ifndef HW_NE2000_H
#define HW_NE2000_H 1

#define NE2000_PMEM_SIZE    (32*1024)
#define NE2000_PMEM_START   (16*1024)
#define NE2000_PMEM_END     (NE2000_PMEM_SIZE+NE2000_PMEM_START)
#define NE2000_MEM_SIZE     NE2000_PMEM_END

typedef struct NE2000State {
    MemoryRegion io;
    uint8_t cmd;
    uint32_t start;
    uint32_t stop;
    uint8_t boundary;
    uint8_t tsr;
    uint8_t tpsr;
    uint16_t tcnt;
    uint16_t rcnt;
    uint32_t rsar;
    uint8_t rsr;
    uint8_t rxcr;
	uint8_t txcr;
    uint8_t isr;
    uint8_t dcfg;
    uint8_t imr;
    uint8_t phys[6]; /* mac address */
    uint8_t curpag;
    uint8_t mult[8]; /* multicast mask array */
    qemu_irq irq;
    //NICState *nic;
    NICConf c;
    uint8_t mem[NE2000_MEM_SIZE];
	pci_dev_irq irq_callback;
	uint8_t e9346cr;
	uint8_t config[4];
	uint8_t fifo[8];
	uint32_t fifo_offset;
	void *eeprom;
	bool byteswapsupported;
	uae_u8 idbytes[2];
	bool dp8390;
	uint8_t chip;	/* NE2000_CHIP_*: registers beyond the common set */
	bool link_down;	/* no cable: nothing in, nothing out */
	/* X-Surf-100 strict-board options (the xsurf100_* keys); all clear = the
	   permissive model */
	bool ax_strict_words;	/* a register takes one byte lane; 0x12-0x16 are registers */
	bool ax_lane_lo;	/* that lane is the low half of a 68k word at board+0x800 */
	bool ax_z3_byte_ignore;	/* Zorro III: byte writes to board+0x800-0xFFF dropped */
	uint8_t ax_windows;	/* XSURF100_WINDOWS_* */
	bool ax_log;		/* log every chip access */
	int64_t ax_busy_cycles;	/* a software reset keeps the chip busy this long */
	int64_t ax_busy_until;	/* emulated time the current reset ends */
	uint8_t ax_regs[5];	/* IFGS1, IFGS2, MEMR, BTCR, IFG (0x12-0x16) */
	int64_t ax_log_time;	/* log rate limiter: last refill */
	int32_t ax_log_tokens;
	uint32_t ax_log_lines, ax_log_dropped;
} NE2000State;

#define XSURF100_WINDOWS_OK	0	/* long-word windows work */
#define XSURF100_WINDOWS_DROP	1	/* writes ignored, reads all ones */
#define XSURF100_WINDOWS_CORRUPT 2	/* long reads return the halves swapped */

/* the chip a board carries, where its registers differ from the common model */
#define NE2000_CHIP_GENERIC	0
#define NE2000_CHIP_RTL8019AS	1	/* X-Surf: CONFIG0 BNC on link loss */
#define NE2000_CHIP_AX88796B	2	/* X-Surf-100: Device Status Register at 0x17 */

/* AX88796B registers xsurf100_strict_words decodes at 0x12-0x16 */
#define AX_REG_IFGS1	0x12
#define AX_REG_IFG	0x16

#if 0
void ne2000_setup_io(NE2000State *s, DeviceState *dev, unsigned size);
extern const VMStateDescription vmstate_ne2000;
void ne2000_reset2(NE2000State *s);
int ne2000_can_receive(NetClientState *nc);
ssize_t ne2000_receive(NetClientState *nc, const uint8_t *buf, size_t size_);
#endif

#endif
