#!/usr/bin/env bash
set -euo pipefail

# X-Surf-100 strict-board options (xsurf100_strict_words, xsurf100_word_lane,
# xsurf100_z3_byte_writes, xsurf100_reset_busy_us, xsurf100_windows,
# xsurf100_log). Compiles the production NE2000 register code and the board
# decode from src/qemuvga/ne2000.cpp against a small fixture and checks:
#   - every option in both settings, through the board's bus accessors;
#   - with every option at its default, a register script over the X-Surf-100
#     (Zorro II and III), the X-Surf, the Ariadne II and a plain NE2000 gives
#     the reads and states of the model before the options existed (commit
#     f1421d7): a digest of that trace, and, where the commit is in the local
#     history, the trace of that commit's code built the same way;
#   - every option switched on changes nothing on the other boards.

if command -v python3 >/dev/null 2>&1; then
	PYTHON=python3
elif command -v python >/dev/null 2>&1; then
	PYTHON=python
else
	echo "python3 or python is required" >&2
	exit 1
fi

$PYTHON - <<'PY'
import hashlib
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

ROOT = Path(".")  # run_tests.sh runs from the repository root
REFERENCE = "f1421d7"
# sha256 of the default-options trace, taken from the code at f1421d7
TRACE_SHA256 = "72476115f5e30df65008450a40b55f077a16b436844e3b205beb0fe744f84c1a"


def between(source, start, end):
    begin = source.index(start)
    return source[begin:source.index(end, begin)]


FIXTURE = r'''
#include <cassert>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <sys/types.h>
using uae_u8 = uint8_t;
using uae_u16 = uint16_t;
using uae_u32 = uint32_t;
using uaecptr = uint32_t;
using hwaddr = uint64_t;
using evt_t = long long;
typedef char TCHAR;
#define _T(s) s
#define REGPARAM2
#define CYCLE_UNIT 512
#define CHIPSET_CLOCK_PAL  3546895
#define CHIPSET_CLOCK_NTSC 3579545
#define xmalloc(type, n) static_cast<type *>(std::malloc((n) * sizeof(type)))
#define xfree(p) std::free(p)
struct MemoryRegion {};
typedef void *qemu_irq;
struct pci_board_state;
struct pci_board;
typedef void (*pci_dev_irq)(struct pci_board_state *, bool);
static std::string logbuf;
static void write_log(const char *fmt, ...)
{
    char line[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    logbuf += line;
}
static evt_t now_cycles;
static evt_t get_cycles(void) { return now_cycles; }
static int log_a2065;
static void *td, *sysdata;
static uae_u8 *transmitbuffer;
static volatile int transmitlen;
static int triggered;
static void ethernet_trigger(void *, void *) { triggered++; transmitlen = 0; }
static uint32_t get_crc32(const uae_u8 *, int) { return 0; }
static uae_u8 eeprom93xx_read_byte(void *, int) { return 0; }
static void eeprom93xx_write(void *, int, int, int) {}
static int eeprom93xx_read(void *) { return 0; }
static bool irqline;
static void irq(struct pci_board_state *, bool on) { irqline = on; }
static uae_u32 xsurf_ide_read(uaecptr, int) { return 0x5a; }
static void xsurf_ide_write(uaecptr, int, uae_u32) {}
'''

PREFS = r'''
struct uae_prefs {
    bool xsurf100_strict_words;
    int xsurf100_word_lane;
    bool xsurf100_z3_byte_writes_ignore;
    int xsurf100_reset_busy_us;
    int xsurf100_windows;
    bool xsurf100_log;
    bool ntscmode;
};
'''

HARNESS = r'''
enum board { XS100Z2, XS100Z3, XSURF, ARIADNE2, PCI };
static std::string out;
static void say(const char *fmt, ...)
{
    char line[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    out += line;
}

static NE2000State *fresh(enum board b)
{
    NE2000State *s = &ne2000state;
    memset(s, 0, sizeof *s);
    memset(&ne2000_data, 0, sizeof ne2000_data);
    ncs.ne2000state = s;
    s->irq_callback = irq;
    for (int i = 0; i < 6; i++)
        s->c.macaddr.a[i] = 0x52 + i;
    ne2000_reset2(s);
    s->idbytes[0] = 0x50;
    s->idbytes[1] = 0x70;
    irqline = false;
    triggered = 0;
    transmitlen = 0;
    now_cycles = 1000000;
    switch (b) {
    case XS100Z2: ne2000_data.ne2000_romtype = ROMTYPE_XSURF100Z2; s->chip = NE2000_CHIP_AX88796B; break;
    case XS100Z3: ne2000_data.ne2000_romtype = ROMTYPE_XSURF100Z3; s->chip = NE2000_CHIP_AX88796B; break;
    case XSURF:
        ne2000_data.ne2000_romtype = ROMTYPE_XSURF;
        s->chip = NE2000_CHIP_RTL8019AS;
        isapnp_init(&ne2000_data.pnp, rtl8019as_pnpdata, sizeof rtl8019as_pnpdata, rt_pnp_init_key, 32);
        ne2000_data.pnp.activated = true;
        ne2000_data.pnp.io_port = 0x300;
        break;
    case ARIADNE2: ne2000_data.ne2000_romtype = ROMTYPE_ARIADNE2; break;
    case PCI: ne2000_data.ne2000_romtype = 0; break;
    }
    return s;
}

static enum board cur;
static uae_u32 bus(char k, int size, uae_u32 addr, uae_u32 v = 0)
{
    if (cur == PCI) {
        if (k == 'r')
            return size == 1 ? ne2000_bget(NULL, addr) : size == 2 ? ne2000_wget(NULL, addr) : ne2000_lget(NULL, addr);
        if (size == 1) ne2000_bput(NULL, addr, v); else if (size == 2) ne2000_wput(NULL, addr, v); else ne2000_lput(NULL, addr, v);
        return 0;
    }
    if (k == 'r')
        return size == 1 ? ariadne2_bget(addr) : size == 2 ? ariadne2_wget(addr) : ariadne2_lget(addr);
    if (size == 1) ariadne2_bput(addr, v); else if (size == 2) ariadne2_wput(addr, v); else ariadne2_lput(addr, v);
    return 0;
}

static uint32_t memsum(NE2000State *s)
{
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < sizeof s->mem; i++)
        h = (h ^ s->mem[i]) * 16777619u;
    return h;
}

static void dump(NE2000State *s)
{
    say(" | cmd %02x pg %x-%x bnry %02x tsr %02x tpsr %02x tcnt %x rcnt %x rsar %x rsr %02x rcr %02x tcr %02x isr %02x dcr %02x imr %02x curr %02x",
        s->cmd, s->start, s->stop, s->boundary, s->tsr, s->tpsr, s->tcnt, s->rcnt, s->rsar, s->rsr,
        s->rxcr, s->txcr, s->isr, s->dcfg, s->imr, s->curpag);
    say(" par");
    for (int i = 0; i < 6; i++) say(" %02x", s->phys[i]);
    say(" mar");
    for (int i = 0; i < 8; i++) say(" %02x", s->mult[i]);
    say(" fifo %u mem %08x tx %d irq %d/%d\n", s->fifo_offset, memsum(s), triggered, irqline, ne2000_data.ariadne2_irq);
}

static uae_u32 op(char k, int size, uae_u32 addr, uae_u32 v = 0)
{
    uae_u32 r = bus(k, size, addr, v);
    if (k == 'r')
        say("%c%d %05x -> %0*x", k, size, addr, size * 2, r);
    else
        say("%c%d %05x <- %0*x", k, size, addr, size * 2, v & (size == 4 ? 0xffffffffu : (1u << (size * 8)) - 1));
    dump(&ne2000state);
    return r;
}

/* the register script: reg(r) is chip register r on the board, data the data port */
static void script(enum board b, uae_u32 (*reg)(int), uae_u32 data, uae_u32 rwin, uae_u32 wwin)
{
    static const uint8_t bcast[64] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 2, 0, 0, 0, 0, 1, 8, 0, 0x45 };
    cur = b;
    say("== board %d\n", (int)b);
    /* probe and reset */
    op('r', 1, reg(0x00));
    op('r', 1, reg(0x1f));
    op('r', 1, reg(0x07));
    op('w', 1, reg(0x1f), 0x00);
    op('w', 1, reg(0x07), 0xff);
    /* station address PROM, byte mode */
    op('w', 1, reg(0x00), 0x21);
    op('w', 1, reg(0x0e), 0x48);
    op('w', 1, reg(0x0a), 0x00);
    op('w', 1, reg(0x0b), 0x00);
    op('w', 1, reg(0x0f), 0x00);
    op('w', 1, reg(0x07), 0xff);
    op('w', 1, reg(0x0c), 0x20);
    op('w', 1, reg(0x0d), 0x02);
    op('w', 1, reg(0x0a), 32);
    op('w', 1, reg(0x0b), 0);
    op('w', 1, reg(0x08), 0);
    op('w', 1, reg(0x09), 0);
    op('w', 1, reg(0x00), 0x0a);
    for (int i = 0; i < 32; i++)
        op('r', 1, data);
    op('r', 1, reg(0x07));
    op('w', 1, reg(0x07), 0x40);
    /* word mode: a remote write of 64 bytes, through the write window when
       there is one, else the data port */
    op('w', 1, reg(0x0e), 0x49);
    op('w', 1, reg(0x08), 0x00);
    op('w', 1, reg(0x09), 0x40);
    op('w', 1, reg(0x0a), 64);
    op('w', 1, reg(0x0b), 0);
    op('w', 1, reg(0x00), 0x12);
    for (int i = 0; i < 16; i++) {
        if (wwin)
            op('w', 4, wwin + 4 * i, 0x01020304u * (i + 1));
        else
            op('w', 4, data, 0x01020304u * (i + 1));
    }
    op('r', 1, reg(0x07));
    /* and read it back: long, word and byte */
    op('w', 1, reg(0x08), 0x00);
    op('w', 1, reg(0x09), 0x40);
    op('w', 1, reg(0x0a), 64);
    op('w', 1, reg(0x0b), 0);
    op('w', 1, reg(0x00), 0x0a);
    for (int i = 0; i < 8; i++)
        op('r', 4, rwin ? rwin + 4 * i : data);
    for (int i = 0; i < 8; i++)
        op('r', 2, data);
    for (int i = 0; i < 16; i++)
        op('r', 1, data);
    op('r', 1, reg(0x07));
    /* word and long accesses to control registers */
    op('w', 2, reg(0x08), 0x1234);
    op('r', 2, reg(0x08));
    op('r', 2, reg(0x09));
    op('w', 4, reg(0x01), 0x11223344);
    op('r', 4, reg(0x01));
    op('r', 2, reg(0x06));
    op('r', 1, reg(0x06));
    op('r', 4, reg(0x03));
    /* 0x11-0x17 and the reset area */
    op('w', 1, reg(0x08), 0x00);
    op('w', 1, reg(0x09), 0x41);
    op('w', 1, reg(0x0a), 0x20);
    op('w', 1, reg(0x0b), 0x00);
    op('w', 1, reg(0x00), 0x0a);
    for (int r = 0x11; r <= 0x17; r++) {
        op('r', 1, reg(r));
        op('r', 2, reg(r));
        op('w', 1, reg(r), 0x80 | r);
        op('w', 2, reg(r), 0x8000 | (r << 8) | r);
        op('r', 4, reg(r));
    }
    /* page 1: station address, current page, multicast */
    op('w', 1, reg(0x00), 0x61);
    for (int i = 1; i <= 6; i++)
        op('w', 1, reg(i), 0x10 + i);
    op('w', 1, reg(0x07), 0x4d);
    for (int i = 8; i < 16; i++)
        op('w', 1, reg(i), 0xff);
    for (int i = 1; i < 16; i++)
        op('r', 1, reg(i));
    /* page 2 and 3 reads */
    op('w', 1, reg(0x00), 0xa1);
    for (int i = 1; i < 16; i++)
        op('r', 1, reg(i));
    op('w', 1, reg(0x00), 0xe1);
    for (int i = 1; i < 8; i++)
        op('r', 1, reg(i));
    /* run: ring 0x4c-0x80, receive a broadcast, read its header */
    op('w', 1, reg(0x00), 0x21);
    op('w', 1, reg(0x01), 0x4c);
    op('w', 1, reg(0x02), 0x80);
    op('w', 1, reg(0x03), 0x7f);
    op('w', 1, reg(0x04), 0x40);
    op('w', 1, reg(0x07), 0xff);
    op('w', 1, reg(0x0f), 0x3f);
    op('w', 1, reg(0x0d), 0x00);
    op('w', 1, reg(0x0c), 0x04);
    op('w', 1, reg(0x00), 0x22);
    say("receive %d\n", (int)ne2000_receive(&ncs, bcast, sizeof bcast));
    dump(&ne2000state);
    op('r', 1, reg(0x07));
    op('w', 1, reg(0x08), 0x00);
    op('w', 1, reg(0x09), 0x4c);
    op('w', 1, reg(0x0a), 4);
    op('w', 1, reg(0x0b), 0);
    op('w', 1, reg(0x00), 0x0a);
    op('r', 2, data);
    op('r', 2, data);
    op('w', 1, reg(0x07), 0x01);
    /* transmit 60 bytes from page 0x40 */
    op('w', 1, reg(0x05), 60);
    op('w', 1, reg(0x06), 0);
    op('w', 1, reg(0x00), 0x26);
    op('r', 1, reg(0x04));
    op('r', 1, reg(0x07));
    op('w', 1, reg(0x07), 0xff);
    /* reset through the other reset offsets and wider reads */
    op('r', 1, reg(0x18));
    op('r', 2, reg(0x1f));
    op('r', 4, reg(0x1f));
    op('r', 1, reg(0x07));
    op('r', 1, reg(0x00));
}

static uae_u32 xs100_reg(int r) { return 0x0800 + 4 * r; }
static uae_u32 xs100_reg_unswapped(int r) { return 0x1800 + 4 * r; }
static uae_u32 xsurf_reg(int r) { return 0x8600 + 2 * r; }
static uae_u32 ariadne2_reg(int r) { return 0x0600 + 2 * r; }
static uae_u32 pci_reg(int r) { return r; }

/* the X-Surf-100 areas the common script does not reach */
static void xs100_extra(enum board b)
{
    cur = b;
    say("== X-Surf-100 extra %d\n", (int)b);
    fresh(b);
    op('w', 1, 0x0838, 0x49);
    op('w', 1, 0x0820, 0x00);
    op('w', 1, 0x0824, 0x40);
    op('w', 1, 0x0828, 0x40);
    op('w', 1, 0x082c, 0x00);
    op('w', 1, 0x0800, 0x0a);
    op('r', 2, 0x0880);
    op('r', 2, 0x08fc);
    op('r', 4, 0x0880);
    op('r', 1, 0x0881);
    op('r', 2, 0x1880);
    op('r', 4, 0x1880);
    op('r', 1, 0x1800);
    op('r', 2, 0x1820);
    op('w', 2, 0x1820, 0xabcd);
    op('r', 2, 0x1820);
    op('r', 1, 0x8800);
    op('r', 2, 0x8820);
    op('r', 4, 0x8c80);
    op('w', 4, 0x8880, 0xcafef00d);
    op('w', 2, 0x8c80, 0x5aa5);
    op('w', 1, 0x8c80, 0x77);
    op('r', 1, 0x9880);
    op('r', 1, 0x0040);
    op('r', 2, 0x0040);
    op('r', 1, 0x00c0);
    op('r', 1, 0x0f00);
    op('w', 1, 0x0100, 0x55);
    op('r', 1, 0x0801);
    op('r', 1, 0x0803);
    op('w', 1, 0x0802, 0x21);
    op('r', 1, 0x0c00);
    op('w', 1, 0x0c1c, 0xff);
}

static std::string trace()
{
    out.clear();
    fresh(XS100Z2); script(XS100Z2, xs100_reg, 0x0840, 0x8880, 0x8c80);
    fresh(XS100Z2); script(XS100Z2, xs100_reg_unswapped, 0x1840, 0, 0);
    fresh(XS100Z3); script(XS100Z3, xs100_reg, 0x0840, 0x8880, 0x8c80);
    xs100_extra(XS100Z2);
    xs100_extra(XS100Z3);
    fresh(XSURF); script(XSURF, xsurf_reg, 0x8620, 0, 0);
    fresh(ARIADNE2); script(ARIADNE2, ariadne2_reg, 0x0620, 0, 0);
    fresh(PCI); script(PCI, pci_reg, 0x10, 0, 0);
    return out;
}

#ifndef STRICT_TESTS
int main()
{
    std::fputs(trace().c_str(), stdout);
    return 0;
}
#else
static struct uae_prefs prefs;
static void apply(void) { ne2000_ax_options(&ne2000state, &prefs); }
static void defaults(void) { memset(&prefs, 0, sizeof prefs); }

/* the other boards with every option on: the same as with every option off */
static std::string others(bool on)
{
    out.clear();
    enum board bs[] = { XSURF, ARIADNE2, PCI };
    uae_u32 (*regs[])(int) = { xsurf_reg, ariadne2_reg, pci_reg };
    uae_u32 datas[] = { 0x8620, 0x0620, 0x10 };
    for (int i = 0; i < 3; i++) {
        fresh(bs[i]);
        defaults();
        if (on) {
            prefs.xsurf100_strict_words = true;
            prefs.xsurf100_word_lane = 1;
            prefs.xsurf100_z3_byte_writes_ignore = true;
            prefs.xsurf100_reset_busy_us = 5000;
            prefs.xsurf100_windows = XSURF100_WINDOWS_DROP;
            prefs.xsurf100_log = true;
            apply();
        }
        script(bs[i], regs[i], datas[i], 0, 0);
    }
    return out;
}

static void strict_words(void)
{
    /* default: a word write writes r and r+1; a word read reads r twice */
    NE2000State *s = fresh(XS100Z2);
    cur = XS100Z2;
    defaults(); apply();
    bus('w', 2, 0x0820, 0x1234);
    assert(s->rsar == 0x3412);
    assert(bus('r', 2, 0x0820) == 0x1212);
    /* 0x12-0x16 are the data port: a read moves the remote DMA */
    s->rsar = 0x4000; s->rcnt = 8; s->mem[0x4000] = 0xa0;
    assert(bus('r', 1, 0x0848) == 0xa0 && s->rsar == 0x4001);

    /* strict, lane hi (the byte-swapped wiring): register r only, in the high half */
    s = fresh(XS100Z2);
    defaults(); prefs.xsurf100_strict_words = true; apply();
    assert(s->ax_strict_words && !s->ax_lane_lo);
    bus('w', 2, 0x0820, 0x1234);
    assert(s->rsar == 0x0012);
    assert(bus('r', 2, 0x0820) == 0x12ff);
    assert(bus('r', 4, 0x0820) == 0x12ff12ffu);
    bus('w', 4, 0x0824, 0x5566aabb);        /* two word writes, the second wins */
    assert(s->rsar == 0xaa12);
    /* the unswapped area at 0x1800 carries the register in the low half */
    bus('w', 2, 0x1820, 0x1234);
    assert((s->rsar & 0xff) == 0x34);
    assert(bus('r', 2, 0x1820) == 0xff34);
    /* byte accesses are unchanged */
    bus('w', 1, 0x0820, 0x77);
    assert((s->rsar & 0xff) == 0x77 && bus('r', 1, 0x0820) == 0x77);
    /* a word read reads the register once: the FIFO pointer moves by one */
    s->fifo_offset = 0;
    bus('r', 2, 0x0818);
    assert(s->fifo_offset == 1);
    /* DSR by word: the register in its lane, a word write there ignored */
    assert(bus('r', 2, 0x085c) == 0x17ff);
    /* the data port keeps 16-bit access, bytes in memory order */
    s->dcfg = 0x49; s->rsar = 0x4000; s->rcnt = 8;
    s->mem[0x4000] = 0xa0; s->mem[0x4001] = 0xa1; s->mem[0x4002] = 0xa2; s->mem[0x4003] = 0xa3;
    assert(bus('r', 2, 0x0840) == 0xa0a1 && s->rsar == 0x4002);
    assert(bus('r', 2, 0x0880) == 0xa2a3 && s->rsar == 0x4004);
    s->rsar = 0x4000; s->rcnt = 8;
    bus('w', 2, 0x0840, 0xb0b1);
    assert(s->mem[0x4000] == 0xb0 && s->mem[0x4001] == 0xb1 && s->rsar == 0x4002);
    /* 0x12-0x16 are registers with their reset values; nothing moves */
    s->rsar = 0x4000; s->rcnt = 8;
    assert(bus('r', 1, 0x0848) == 0x0c);
    assert(bus('r', 1, 0x084c) == 0x12);
    assert(bus('r', 1, 0x0850) == 0x00);
    assert(bus('r', 1, 0x0854) == 0x00);
    assert(bus('r', 1, 0x0858) == 0x15);
    assert(bus('r', 2, 0x0858) == 0x15ff);
    assert(s->rsar == 0x4000 && s->rcnt == 8 && !(s->isr & ENISR_RDC));
    bus('w', 1, 0x0848, 0x8a);              /* bit 7 reserved */
    bus('w', 1, 0x0850, 0xff);              /* MEMR: EEO and MDI read only */
    bus('w', 1, 0x0854, 0x31);
    bus('w', 2, 0x0858, 0x1899);            /* IFG by word: the high half */
    assert(bus('r', 1, 0x0848) == 0x0a && bus('r', 1, 0x0850) == 0xbb);
    assert(bus('r', 1, 0x0854) == 0x31 && bus('r', 1, 0x0858) == 0x18);
    assert(s->rsar == 0x4000 && s->rcnt == 8 && s->mem[0x4000] == 0xb0);
    bus('r', 1, 0x087c);                    /* software reset: reset values back */
    assert(bus('r', 1, 0x0848) == 0x0c && bus('r', 1, 0x0858) == 0x15);

    /* strict, lane lo */
    s = fresh(XS100Z2);
    defaults(); prefs.xsurf100_strict_words = true; prefs.xsurf100_word_lane = 1; apply();
    assert(s->ax_lane_lo);
    bus('w', 2, 0x0820, 0x1234);
    assert(s->rsar == 0x0034);
    assert(bus('r', 2, 0x0820) == 0xff34);
    bus('w', 2, 0x1820, 0x1234);
    assert((s->rsar & 0xff) == 0x12 && bus('r', 2, 0x1820) == 0x12ff);
    /* lane lo without strict words changes nothing */
    s = fresh(XS100Z2);
    defaults(); prefs.xsurf100_word_lane = 1; apply();
    bus('w', 2, 0x0820, 0x1234);
    assert(s->rsar == 0x3412 && bus('r', 2, 0x0820) == 0x1212);
    std::puts("strict words: ok");
}

static void z3_byte_writes(void)
{
    for (int z3 = 0; z3 < 2; z3++) {
        for (int ignore = 0; ignore < 2; ignore++) {
            enum board b = z3 ? XS100Z3 : XS100Z2;
            NE2000State *s = fresh(b);
            cur = b;
            defaults(); prefs.xsurf100_z3_byte_writes_ignore = ignore; apply();
            bool dropped = z3 && ignore;
            bus('w', 1, 0x0820, 0x34);      /* RSAR0 */
            assert((s->rsar == 0x34) == !dropped);
            s->rsar = 0x4000; s->rcnt = 4; s->mem[0x4000] = 0xa0;
            bus('w', 1, 0x0840, 0x99);      /* data port byte */
            assert((s->mem[0x4000] == 0x99) == !dropped);
            bus('w', 1, 0x0f20, 0x56);      /* a mirror inside 0x800-0xfff */
            assert(((s->rsar & 0xff) == 0x56) == !dropped);
            /* reads, word writes and the 0x1800 area are unaffected */
            s->rsar = 0x1100;
            assert(bus('r', 1, 0x0820) == 0x00 && bus('r', 1, 0x0824) == 0x11);
            bus('w', 1, 0x1820, 0x78);
            assert((s->rsar & 0xff) == 0x78);
            bus('w', 2, 0x0824, 0x2200);
            assert((s->rsar >> 8) == 0x22);
        }
    }
    std::puts("z3 byte writes: ok");
}

static void reset_busy(void)
{
    assert(ne2000_us_to_cycles(1000, false) == 3546LL * 512);
    assert(ne2000_us_to_cycles(1000, true) == 3579LL * 512);
    /* 0: the chip is ready at once */
    NE2000State *s = fresh(XS100Z2);
    cur = XS100Z2;
    defaults(); apply();
    bus('r', 1, 0x087c);
    assert(bus('r', 1, 0x085c) == 0x17);
    bus('w', 1, 0x0800, 0x22);
    assert(s->cmd == 0x22 && !(s->isr & ENISR_RESET));
    /* 2000 us: D_RDY clear, writes dropped, ISR RST held */
    s = fresh(XS100Z2);
    defaults(); prefs.xsurf100_reset_busy_us = 2000; apply();
    assert(s->ax_busy_cycles == ne2000_us_to_cycles(2000, false));
    bus('w', 1, 0x0820, 0x34);              /* before the reset: accepted */
    assert(s->rsar == 0x34);
    assert(bus('r', 1, 0x085c) == 0x17);
    bus('r', 1, 0x087c);
    assert(bus('r', 1, 0x085c) == 0x07);
    assert(bus('r', 1, 0x081c) & ENISR_RESET);
    bus('w', 1, 0x0800, 0x22);
    bus('w', 1, 0x081c, 0xff);
    bus('w', 2, 0x0840, 0xbeef);
    bus('w', 1, 0x087c, 0x00);
    assert(s->cmd == 0x00 && (s->isr & ENISR_RESET));
    now_cycles += ne2000_us_to_cycles(1999, false);
    assert(bus('r', 1, 0x085c) == 0x07);
    bus('w', 1, 0x0800, 0x22);
    assert(s->cmd == 0x00);
    now_cycles += ne2000_us_to_cycles(2, false);
    assert(bus('r', 1, 0x085c) == 0x17);
    bus('w', 1, 0x0800, 0x22);
    assert(s->cmd == 0x22 && !(s->isr & ENISR_RESET));
    /* with the link down, D_RDY clear leaves 0x00 */
    s->link_down = true;
    bus('r', 1, 0x087c);
    assert(bus('r', 1, 0x085c) == 0x00);
    s->link_down = false;
    /* switched off at run time: ready at once */
    defaults(); apply();
    assert(bus('r', 1, 0x085c) == 0x17);
    std::puts("reset busy: ok");
}

static void windows(void)
{
    for (int mode = 0; mode < 3; mode++) {
        NE2000State *s = fresh(XS100Z3);
        cur = XS100Z3;
        defaults(); prefs.xsurf100_windows = mode; apply();
        s->dcfg = 0x49;
        for (int i = 0; i < 8; i++)
            s->mem[0x4000 + i] = 0xa0 + i;
        s->rsar = 0x4000; s->rcnt = 8;
        uae_u32 v = bus('r', 4, 0x8880);
        if (mode == XSURF100_WINDOWS_OK) {
            assert(v == 0xa0a1a2a3u && s->rsar == 0x4004);
        } else if (mode == XSURF100_WINDOWS_DROP) {
            assert(v == 0xffffffffu && s->rsar == 0x4000 && s->rcnt == 8);
            assert(bus('r', 2, 0x8880) == 0xffff && bus('r', 1, 0x8800) == 0xff);
            assert(s->rsar == 0x4000);
        } else {
            assert(v == 0xa2a3a0a1u && s->rsar == 0x4004);
        }
        /* the word data port outside the windows is never affected */
        s->rsar = 0x4000; s->rcnt = 8;
        assert(bus('r', 2, 0x0840) == 0xa0a1 && s->rsar == 0x4002);
        /* writes through the write window */
        s->rsar = 0x4100; s->rcnt = 8;
        bus('w', 4, 0x8c80, 0x11223344);
        bus('w', 2, 0x8c80, 0x5566);
        bool wrote = mode != XSURF100_WINDOWS_DROP;
        assert((s->mem[0x4100] == 0x11 && s->mem[0x4101] == 0x22 &&
                s->mem[0x4102] == 0x33 && s->mem[0x4103] == 0x44 &&
                s->mem[0x4104] == 0x55 && s->mem[0x4105] == 0x66) == wrote);
        assert((s->rsar == 0x4106) == wrote);
    }
    std::puts("windows: ok");
}

static void logging(void)
{
    /* off: nothing logged */
    NE2000State *s = fresh(XS100Z3);
    cur = XS100Z3;
    defaults(); prefs.xsurf100_z3_byte_writes_ignore = true; apply();
    logbuf.clear();
    bus('r', 1, 0x0800);
    bus('w', 1, 0x0800, 0x21);
    assert(logbuf.find("XSURF100") == std::string::npos);
    /* on: size, address, value, register, outcome */
    prefs.xsurf100_log = true; apply();
    logbuf.clear();
    bus('r', 1, 0x0800);
    bus('w', 1, 0x0800, 0x21);
    bus('w', 2, 0x0800, 0x2100);
    bus('r', 4, 0x8880);
    assert(logbuf.find("XSURF100 R1 0800 00 reg 00 ok\n") != std::string::npos);
    assert(logbuf.find("XSURF100 W1 0800 21 reg 00 dropped, Z3 byte write\n") != std::string::npos);
    assert(logbuf.find("XSURF100 W2 0800 2100 reg 00 ok\n") != std::string::npos);
    assert(logbuf.find("XSURF100 R4 8880 ") != std::string::npos);
    /* strict words: one lane; reset busy: dropped */
    prefs.xsurf100_strict_words = true; prefs.xsurf100_reset_busy_us = 100; apply();
    logbuf.clear();
    bus('w', 2, 0x0800, 0x2100);
    bus('r', 1, 0x087c);
    bus('w', 2, 0x0800, 0x2200);
    bus('w', 2, 0x0840, 0x1234);
    assert(logbuf.find("XSURF100 W2 0800 2100 reg 00 one lane\n") != std::string::npos);
    assert(logbuf.find("XSURF100 W2 0800 2200 reg 00 dropped, chip in reset\n") != std::string::npos);
    assert(logbuf.find("XSURF100 W2 0840 1234 reg 10 dropped, chip in reset\n") != std::string::npos);
    prefs.xsurf100_windows = XSURF100_WINDOWS_DROP; apply();
    logbuf.clear();
    bus('w', 4, 0x8c80, 1);
    bus('r', 4, 0x8880);
    assert(logbuf.find("XSURF100 W4 8c80 00000001 reg 10 dropped, window off\n") != std::string::npos);
    assert(logbuf.find("XSURF100 R4 8880 ffffffff reg 10 window off, all ones\n") != std::string::npos);
    prefs.xsurf100_windows = XSURF100_WINDOWS_CORRUPT; apply();
    logbuf.clear();
    bus('r', 4, 0x8880);
    assert(logbuf.find("window halves swapped") != std::string::npos);
    /* rate limit: a burst of 256 lines, then skipped and counted */
    s = fresh(XS100Z2);
    cur = XS100Z2;
    defaults(); prefs.xsurf100_log = true; apply();
    logbuf.clear();
    for (int i = 0; i < 300; i++)
        bus('r', 1, 0x081c);
    int lines = 0;
    for (size_t p = 0; (p = logbuf.find("XSURF100 R1", p)) != std::string::npos; p++)
        lines++;
    assert(lines == 256 && s->ax_log_dropped == 44);
    now_cycles += ne2000_us_to_cycles(1000, false);   /* ten lines' worth */
    logbuf.clear();
    for (int i = 0; i < 20; i++)
        bus('r', 1, 0x081c);
    assert(logbuf.find("XSURF100 log: 44 accesses rate-limited\n") == 0);
    lines = 0;
    for (size_t p = 0; (p = logbuf.find("XSURF100 R1", p)) != std::string::npos; p++)
        lines++;
    assert(lines == 10);
    /* cap */
    s->ax_log_lines = XSURF100_LOG_CAP - 1;
    s->ax_log_dropped = 0;
    now_cycles += ne2000_us_to_cycles(100000, false);
    logbuf.clear();
    bus('r', 1, 0x081c);
    bus('r', 1, 0x081c);
    assert(logbuf.find("XSURF100 log: capped at 100000 lines\n") != std::string::npos);
    lines = 0;
    for (size_t p = 0; (p = logbuf.find("XSURF100 R1", p)) != std::string::npos; p++)
        lines++;
    assert(lines == 1);
    /* switching it off and on again starts a new budget */
    defaults(); apply();
    prefs.xsurf100_log = true; apply();
    logbuf.clear();
    bus('r', 1, 0x081c);
    assert(logbuf.find("XSURF100 R1 081c") != std::string::npos);
    /* the original X-Surf never logs */
    s = fresh(XSURF);
    cur = XSURF;
    defaults(); prefs.xsurf100_log = true; apply();
    logbuf.clear();
    bus('r', 1, 0x8600);
    assert(logbuf.find("XSURF100") == std::string::npos);
    std::puts("log: ok");
}

int main(int argc, char **argv)
{
    if (argc > 1 && !strcmp(argv[1], "trace")) {
        /* the defaults go through the same path as the emulator's */
        defaults();
        fresh(XS100Z2); apply();
        std::fputs(trace().c_str(), stdout);
        return 0;
    }
    strict_words();
    z3_byte_writes();
    reset_busy();
    windows();
    logging();
    assert(others(false) == others(true));
    std::puts("other boards with every option on: unchanged");
    return 0;
}
#endif
'''


def build(source, strict, tmp, name):
    types = between(source, "struct NetClientState\n{", '#include "ethernet.h"')
    mcast = between(source, "#define POLYNOMIAL", '//#include "hw/hw.h"')
    model = between(source, "static NetClientState ncs;", "#if 0\nstatic int ne2000_post_load")
    access = between(source, "static uint64_t ne2000_read(", "#if 0\nstatic const MemoryRegionOps")
    pciwrap = between(source, "static void REGPARAM2 ne2000_bput(", "static void ne2000_reset(struct pci_board_state")
    board = between(source, "static const uae_u8 rt_pnp_init_key[]", "static void rethink_ne2000(void)")
    romtypes = "".join(re.findall(r"^#define ROMTYPE_(?:XSURF|XSURF100Z2|XSURF100Z3|ARIADNE2|HYDRA|LANROVER)\s.*\n",
                                  (ROOT / "src/include/rommgr.h").read_text(encoding="utf-8"), re.M))
    options = ""
    if strict:
        options = PREFS + between(source, "static void ne2000_ax_options(", "static bool ne2000_ax_options_changed(")
    program = FIXTURE + romtypes + types + '#define qemu_get_nic_opaque(x) ((x)->ne2000state)\n' + \
        '#include "ne2000.h"\n' + mcast + model + access + pciwrap + board + options + \
        ("#define STRICT_TESTS 1\n" if strict else "") + HARNESS
    src = Path(tmp) / (name + ".cpp")
    exe = Path(tmp) / name
    src.write_text(program, encoding="utf-8")
    cxx = shlex.split(os.environ.get("CXX", "c++"))
    return src, exe, cxx


def main():
    source = (ROOT / "src/qemuvga/ne2000.cpp").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        src, exe, cxx = build(source, True, tmp, "xsurf100_strict_test")
        subprocess.run(cxx + ["-std=c++17", "-w", "-Isrc/qemuvga", "-o", str(exe), str(src)], check=True)
        subprocess.run([str(exe)], check=True)
        trace = subprocess.run([str(exe), "trace"], check=True, capture_output=True).stdout
        digest = hashlib.sha256(trace).hexdigest()
        lines = trace.count(b"\n")
        if os.environ.get("XSURF100_TRACE_OUT"):
            Path(os.environ["XSURF100_TRACE_OUT"]).write_bytes(trace)

        # the same script on the code before the options, when it is here
        ref = None
        try:
            ref = subprocess.run(["git", "show", REFERENCE + ":src/qemuvga/ne2000.cpp"], check=True,
                                 capture_output=True).stdout.decode("utf-8")
            refh = subprocess.run(["git", "show", REFERENCE + ":src/qemuvga/ne2000.h"], check=True,
                                  capture_output=True).stdout.decode("utf-8")
        except (OSError, subprocess.CalledProcessError):
            ref = None
        if ref is not None:
            refdir = Path(tmp) / "ref"
            refdir.mkdir()
            (refdir / "ne2000.h").write_text(refh, encoding="utf-8")
            rsrc, rexe, cxx = build(ref, False, tmp, "xsurf100_reference")
            subprocess.run(cxx + ["-std=c++17", "-w", "-I" + str(refdir), "-o", str(rexe), str(rsrc)], check=True)
            rtrace = subprocess.run([str(rexe)], check=True, capture_output=True).stdout
            if rtrace != trace:
                a, b = trace.splitlines(), rtrace.splitlines()
                n = next(i for i in range(min(len(a), len(b)) + 1) if i >= min(len(a), len(b)) or a[i] != b[i])
                raise SystemExit("default trace differs from %s at line %d:\n  now: %s\n  ref: %s" % (
                    REFERENCE, n + 1, a[n] if n < len(a) else "(end)", b[n] if n < len(b) else "(end)"))
            print("default trace equals %s: %d lines" % (REFERENCE, lines))
        if digest != TRACE_SHA256:
            raise SystemExit("default trace sha256 %s, expected %s (the %s trace)" % (digest, TRACE_SHA256, REFERENCE))
        print("default trace sha256 %s: ok" % digest)


main()
PY

for f in src/cfgfile.cpp src/osdep/amiberry_ipc_socket.cpp; do
	for key in xsurf100_strict_words xsurf100_word_lane xsurf100_z3_byte_writes \
		xsurf100_reset_busy_us xsurf100_windows xsurf100_log; do
		if ! grep -F -q "\"$key\"" "$f"; then
			echo "$f does not handle $key" >&2
			exit 1
		fi
	done
done
