#!/usr/bin/env bash
set -euo pipefail

# NE2000-family register model: the X-Surf-100 (AX88796B) Device Status
# Register at offset 0x17, the RTL8019AS CONFIG0 BNC bit on link loss, and the
# link-down switch (no receive, no transmit to the host). Compiles the
# production register code from src/qemuvga/ne2000.cpp against a small fixture
# and checks that the plain NE2000 path is unchanged.

if command -v python3 >/dev/null 2>&1; then
	PYTHON=python3
elif command -v python >/dev/null 2>&1; then
	PYTHON=python
else
	echo "python3 or python is required" >&2
	exit 1
fi

$PYTHON - <<'PY'
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

ROOT = Path(".")  # run_tests.sh runs from the repository root


def between(source, start, end):
    begin = source.index(start)
    return source[begin:source.index(end, begin)]


def main():
    source = (ROOT / "src/qemuvga/ne2000.cpp").read_text(encoding="utf-8")
    types = between(source, "struct NetClientState\n{", '#include "ethernet.h"')
    mcast = between(source, "#define POLYNOMIAL", '//#include "hw/hw.h"')
    model = between(source, "static NetClientState ncs;", "#if 0\nstatic int ne2000_post_load")
    access = between(source, "static uint64_t ne2000_read(", "#if 0\nstatic const MemoryRegionOps")
    fixture = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sys/types.h>
using uae_u8 = uint8_t;
using uae_u16 = uint16_t;
using uae_u32 = uint32_t;
using uaecptr = uint32_t;
using hwaddr = uint64_t;
#define _T(s) s
#define CYCLE_UNIT 512
#define CHIPSET_CLOCK_PAL  3546895
#define CHIPSET_CLOCK_NTSC 3579545
static long long get_cycles(void) { return 0; }
#define xmalloc(type, n) static_cast<type *>(std::malloc((n) * sizeof(type)))
#define xfree(p) std::free(p)
struct MemoryRegion {};
typedef void *qemu_irq;
struct pci_board_state;
struct pci_board;
typedef void (*pci_dev_irq)(struct pci_board_state *, bool);
static void write_log(const char *, ...) {}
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
static void irq(struct pci_board_state *, bool) {}
'''
    tests = r'''
static NE2000State *fresh(int chip)
{
    NE2000State *s = &ne2000state;
    memset(s, 0, sizeof *s);
    ncs.ne2000state = s;
    s->irq_callback = irq;
    ne2000_reset2(s);
    s->chip = chip;
    s->start = 0x4000;
    s->stop = 0xc000;
    s->curpag = 0x40;
    s->boundary = 0x40;
    s->rxcr = 0x04;           /* accept broadcast */
    s->dcfg = 0x48;           /* byte wide, normal (not loopback) */
    s->cmd = 0x22;            /* page 0, started, no remote DMA */
    for (int i = 0; i < 16; i++)
        s->mem[0x4000 + i] = 0xa0 + i;
    /* remote read of 4 bytes from 0x4000 */
    s->rsar = 0x4000;
    s->rcnt = 4;
    s->isr = 0;
    return s;
}

static void transmit(NE2000State *s)
{
    s->tpsr = 0x40;
    s->tcnt = 60;
    s->isr = 0;
    triggered = 0;
    ne2000_write(s, 0x00, 0x26, 1);   /* start, transmit */
}

int main()
{
    static const uint8_t bcast[60] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 2, 0, 0, 0, 0, 1 };

    /* X-Surf-100, link up: 0x17 is the DSR and leaves remote DMA alone */
    NE2000State *s = fresh(NE2000_CHIP_AX88796B);
    assert(ne2000_read(s, 0x17, 1) == 0x17);
    assert(ne2000_read(s, 0x17, 2) == 0x17);
    assert(s->rsar == 0x4000 && s->rcnt == 4 && !(s->isr & ENISR_RDC));
    /* the data port still reads packet memory */
    assert(ne2000_read(s, 0x10, 1) == 0xa0);
    assert(s->rsar == 0x4001 && s->rcnt == 3);
    /* 0x11-0x16 behave as before: data port */
    assert(ne2000_read(s, 0x16, 1) == 0xa1);
    assert(s->rsar == 0x4002);
    /* a write to 0x17 (BJLC) moves nothing */
    ne2000_write(s, 0x17, 0x55, 1);
    assert(s->rsar == 0x4002 && s->rcnt == 2 && s->mem[0x4002] == 0xa2);
    /* transmit reaches the host, receive accepted */
    transmit(s);
    assert(triggered == 1 && s->tsr == ENTSR_PTX && (s->isr & ENISR_TX));
    assert(ne2000_receive(&ncs, bcast, sizeof bcast) == (ssize_t)sizeof bcast);

    /* X-Surf-100, link down: D_RDY only, nothing in or out */
    s = fresh(NE2000_CHIP_AX88796B);
    s->link_down = true;
    assert(ne2000_read(s, 0x17, 1) == 0x10);
    assert(s->rsar == 0x4000 && s->rcnt == 4);
    transmit(s);
    assert(triggered == 0 && transmitlen == 0);
    /* AX88796B: the MAC does not see the PHY's link; the transmit completes */
    assert(s->tsr == ENTSR_PTX && (s->isr & ENISR_TX) && !(s->isr & ENISR_TX_ERR));
    assert(ne2000_receive(&ncs, bcast, sizeof bcast) == -1);
    assert(!ne2000_canreceive(&ncs, bcast));

    /* plain NE2000: 0x17 is still the data port, read and write */
    s = fresh(NE2000_CHIP_GENERIC);
    assert(ne2000_read(s, 0x17, 1) == 0xa0);
    assert(s->rsar == 0x4001 && s->rcnt == 3);
    ne2000_write(s, 0x17, 0x55, 1);
    assert(s->mem[0x4001] == 0x55 && s->rsar == 0x4002);
    /* link down on a plain NE2000: no traffic, transmit completes */
    s = fresh(NE2000_CHIP_GENERIC);
    s->link_down = true;
    transmit(s);
    assert(triggered == 0 && s->tsr == ENTSR_PTX);
    assert(ne2000_receive(&ncs, bcast, sizeof bcast) == -1);

    /* X-Surf (RTL8019AS): CONFIG0 on page 3 */
    s = fresh(NE2000_CHIP_RTL8019AS);
    s->cmd = 0xe2;                    /* page 3 */
    assert(ne2000_read(s, 0x03, 1) == 0x00);          /* reset CONFIG2 PL=01 */
    s->config[2] = 0x00;              /* PL=00, auto-detect */
    assert(ne2000_read(s, 0x03, 1) == 0x00);          /* link up: UTP */
    s->link_down = true;
    assert(ne2000_read(s, 0x03, 1) == RTL_CONFIG0_BNC); /* fell back to coax */
    s->config[2] = 0x40;              /* PL=01: link test disabled */
    assert(ne2000_read(s, 0x03, 1) == 0x00);
    s->config[2] = 0xc0;              /* PL=11: 10Base2 */
    assert(ne2000_read(s, 0x03, 1) == RTL_CONFIG0_BNC);
    /* auto-detect, no link, no coax: collisions, transmit aborted */
    s->config[2] = 0x00;
    s->cmd = 0x22;
    transmit(s);
    assert(triggered == 0 && s->tsr == 0x0e);
    assert((s->isr & ENISR_TX_ERR) && !(s->isr & ENISR_TX));
    /* link test disabled: the transmit completes into nothing */
    s->config[2] = 0x40;
    transmit(s);
    assert(triggered == 0 && s->tsr == ENTSR_PTX && (s->isr & ENISR_TX));
    /* the X-Surf has no DSR: 0x17 is the data port */
    s = fresh(NE2000_CHIP_RTL8019AS);
    assert(ne2000_read(s, 0x17, 1) == 0xa0 && s->rsar == 0x4001);

    std::puts("ne2000 link: ok");
    return 0;
}
'''
    program = fixture + types + '#define qemu_get_nic_opaque(x) ((x)->ne2000state)\n' + \
        '#include "ne2000.h"\n' + mcast + model + access + tests
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "ne2000_link_test.cpp"
        exe = Path(tmp) / "ne2000_link_test"
        src.write_text(program, encoding="utf-8")
        cxx = shlex.split(os.environ.get("CXX", "c++"))
        subprocess.run(cxx + ["-std=c++17", "-w", "-Isrc/qemuvga", "-o", str(exe), str(src)], check=True)
        subprocess.run([str(exe)], check=True)


main()
PY

for f in src/cfgfile.cpp src/osdep/amiberry_ipc_socket.cpp; do
	if ! grep -F -q '"ne2000_link_down"' "$f"; then
		echo "$f does not handle ne2000_link_down" >&2
		exit 1
	fi
done
