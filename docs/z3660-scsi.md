# Z3660 native SCSI (the "piscsi" mailbox)

`src/z3660_scsi.cpp` emulates the onboard SCSI of the Z3660 accelerator. This is
a fork-only board: it exists in this tree and nowhere upstream.

The Z3660 carries no SCSI chip. Its "SCSI" is the PiStorm `piscsi` mailbox
protocol running on the card's Zynq ARM — a small MMIO register file plus a
shared 64 KB bounce buffer, with no SCSI bus, no phases, no interrupt and no
polled status. Every non-data SCSI command an Amiga driver needs (INQUIRY, READ
CAPACITY, MODE SENSE, TEST UNIT READY, REQUEST SENSE, the CD write reject) is
synthesised guest-side from the geometry and device-type registers; both the
native Amix kernel driver and the AmigaOS `z3660_scsi.device` do it that way.

So this model parses no CDBs at all. It is a register file plus a block
read/write engine over raw hardfile or ISO backing. The protocol itself is owned
by the Z3660 firmware (public: `z3660-firmware/.../scsi/scsi.c` and
`z3660_scsi_enums.h` in the Z3660 repo); this file is the emulator end of it.

The code is compiled in unconditionally — `WITH_Z3660` is defined in
`src/osdep/sysconfig.h` — and the board does nothing until a config enables it.

## Enabling it

The board is a normal expansion board as far as the config file is concerned, so
one `_rom_file` line brings it up and `scsi<unit>_z3660` attaches units to it. It
is a Zorro III board, so it needs a 32-bit address space; the A3000/A4000-class
machines the bench uses set `z3_autoconfig=true` for themselves.

```ini
# Enable the board. Either a path to a 16 KB z3660_scsi.rom, or the
# no-ROM sentinel - the ROM is optional (see "The ROM window" below).
z3660_rom_file=/path/to/z3660_scsi.rom
# z3660_rom_file=:ENABLED

# Unit 6 = a hardfile.  Fields: hdf,rw,<device>:<path>,<sectors>,<surfaces>,
#   <reserved>,<blocksize>,<bootpri>,<filesys>,<controller>
uaehf1=hdf,rw,DH1:/path/to/root.hdf,32,1,2,512,0,,scsi6_z3660

# Unit 2 = a CD.  The "cd0" token picks CD slot 0, so the image is whatever
# cdimage0 names; the path field is only the directory, and block size is 2048.
cdimage0=/path/to/disc.iso
uaehf2=cd0,ro,:/path/to/,0,0,0,2048,0,,scsi2_z3660
```

Eight units, 0-7 (`Z3660_NUM_UNITS`). A unit with no backing file simply reads
back as absent (`DRVTYPE` 0) and any I/O addressed to it is a no-op, which is
what the firmware does.

Hardfile units take their block size from the config line (default 512) and
their capacity from the file size. CD units are opened read-only as a plain
hardfile at 2048-byte sectors — a raw ISO/UDF image, no track or TOC modelling
— and report device type 5.

Geometry is invented the way the firmware invents it: 16 heads, 63 sectors,
cylinders = blocks / (16 × 63), floored to 1. It exists to keep the AmigaOS ROM
driver's geometry arithmetic away from a divide by zero. The Amix kernel driver
ignores CHS and uses block count and block size directly.

Note that the board does **not** boot AmigaOS on its own — see "What is not
modelled". On the bench it is attached to a machine that boots from some other
controller (the A3000 WD or onboard IDE), and the Amix kernel then roots from a
Z3660 unit.

## The board

Zorro III AutoConfig, manufacturer `0x144B`, product `0x01`, a 128 MB window.
The AutoConfig bytes are given explicitly rather than derived from the ROM,
because the real `z3660_scsi.rom` carries no AutoConfig header (`ROMINFO=0`; a
PAL supplies it on hardware).

| offset from board base | size | what |
|---|---|---|
| `0x002000` | 16 KB | register file |
| `0x006000` | 16 KB | ROM image, read-only; unset bytes read `0xff` |
| `0x080000` | 64 KB | shared bounce buffer, plain byte image |

(The decode window for both is `0x002000`-`0x011FFF`; everything from offset
`0x4000` within it is the ROM.)

The ethernet register file (`0x000104`-`0x0001A8`) and frame windows
(`0x07ED0000`-`0x07EFFFFF`) are modelled as an idle NIC with no link, or as a
NIC on a host tap; see "Ethernet identity" and "Ethernet on a host tap" below. Everything else in the window reads 0 and ignores
writes.

Registers are 32-bit ports. Reads at byte and word width are served by
extracting from the long, big-endian; only a long write with the low two address
bits clear reaches the register file, which is all the drivers ever issue.

## Register map

Offsets are from the register window base (board + `0x2000`).

| offset | name | direction | meaning |
|---|---|---|---|
| `0x00` | `WRITE` | write | trigger a block WRITE; the value is the unit |
| `0x04` | `READ` | write | trigger a block READ; the value is the unit |
| `0x08` | `DRVNUM` | r/w | select unit; a written value > 16 is clamped to 255 |
| `0x0C` | `DRVTYPE` | read | 1 = selected unit present, 0 = absent |
| `0x10` | `BLOCKS` | read | block count of the selected unit |
| `0x14`/`0x18`/`0x1C` | `CYLS`/`HEADS`/`SECS` | read | invented CHS of the selected unit |
| `0x20`-`0x2C` | `READ_ADDR1..4` | r/w | read-side latches: offset low, byte length, guest buffer address, offset high |
| `0x30` | `DEBUGME` | write | logs the value |
| `0x60` | `WRITE64` | write | trigger WRITE with a 64-bit byte offset |
| `0x64` | `READ64` | write | trigger READ with a 64-bit byte offset |
| `0x88` | `READBYTES` | write | trigger READ with `ADDR1` as a byte offset |
| `0x8C` | `WRITEBYTES` | write | trigger WRITE with `ADDR1` as a byte offset |
| `0x90` | `DRVNUMX` | write | select unit, unclamped |
| `0x9C` | `USED_DMA` | read | nonzero after a transfer means the bounce buffer was used; **reading clears it** |
| `0xA0` | `PDT` | read | device type of the selected unit: 0 disk, 5 CD |
| `0x200` + unit×4 | `BLOCKSIZE0` | read | block size of that unit — **and selects it** |
| `0x220` + unit×4 | `BLOCKS0` | read | block count of that unit — **and selects it** |
| `0x240`-`0x24C` | `WRITE_ADDR1..4` | r/w | write-side latches, same four fields |
| `0x290` | `EXPBASE` | write | AmigaOS mountlist device names; accepted and ignored |

The two indexed windows changing the current unit as a side effect of *reading*
is firmware behaviour, not a convenience: drivers rely on it while probing.

## How a transfer runs

Latch, then poke. `ADDR2` is the byte length, `ADDR3` is the guest buffer's
physical address, and the command register that is written decides how the file
offset comes out of `ADDR1`/`ADDR4`:

| command | file offset |
|---|---|
| `READ` / `WRITE` | `ADDR1` × block size — `ADDR1` is a block number |
| `READBYTES` / `WRITEBYTES` | `ADDR1`, a byte offset |
| `READ64` / `WRITE64` | `(ADDR4 << 32) \| ADDR1`, a byte offset |

A single write to the command register both triggers and completes the whole
transfer, so the host-side file I/O is performed **inline in the put handler**.
That is not a shortcut: on hardware the ARM finishes the transfer before the
Zorro III bus cycle returns, so completing it inside the cycle is the faithful
model. There is no queue, no completion interrupt and nothing to poll.

**The bounce contract** is keyed on the guest buffer address against
`0x08000000`, in lockstep with the drivers:

* below `0x08000000` — the data goes through the board's bounce buffer at
  board + `0x80000`, and `USED_DMA` reads back as the guest address, telling the
  driver to copy out of the bounce window. A bounced transfer longer than the
  64 KB buffer is clamped, with a log line.
* at or above `0x08000000` — the data is DMAed straight to or from guest RAM
  (through a 2 MB host staging buffer, in chunks), and `USED_DMA` reads 0.

That threshold is why the bench configs put a RAM window at `0x08000000`: with
no RAM there, every buffer takes the bounce arm and the direct arm is never
exercised. Sizing that window has its own trap —
[`z3660-amix-guest-ram.md`](z3660-amix-guest-ram.md).

Writes to a CD or to a read-only unit are rejected before any I/O happens: the
medium is never touched, `USED_DMA` is still set as if the transfer had run, and
a log line records it. The drivers CHECK CONDITION such a WRITE themselves, so
this only has to be harmless.

## The ROM window

`z3660_rom_file` may name a 16 KB `z3660_scsi.rom`, which is then served at
board + `0x6000`; unset bytes read `0xff`. The ROM is optional and
`z3660_rom_file=:ENABLED` brings the board up without one.

DIAGVALID is deliberately **not** set in the AutoConfig bytes, so Kickstart never
runs the ROM's DiagArea. That DiagArea drives the PiStorm firmware boot protocol
(`PISCSI_CMD_DRIVER`, GETPART/GETFS/COPYFS/SETFSH — the firmware relocating the
driver and parsing RDBs), which is out of scope here; running it against the
stubbed protocol would jump into an uninitialised driver copy and hang the
machine. The board therefore presents as a plain AutoConfig SCSI board, which is
what the Amix bootinfo autocon table needs, and the ROM bytes are there for
inspection only. Enabling autoboot on the board advertises DIAGVALID if you want
a controlled ROM experiment.

## Ethernet identity

The firmware's ethernet is not emulated as a NIC: no frame reaches a host
network. What is modelled is what a guest driver's probe and idle poll see on a
board whose PHY has no link, so a driver such as the Amix `z3660eth` attaches
and plumbs its interface the way it does on metal. The semantics follow the
firmware's `read_rtg_register()`/`write_rtg_register()` (`rtg/rtg.c`):

| board offset | register | here |
|---|---|---|
| `0x104` | `CONFIG` | writes kept; no read case, so it reads `0xFFFFFFFF` |
| `0x190` | `ETH_TX` | a length write "sends": the frame is dropped and the register then reads 1, the firmware's "GEM not ready / no link" |
| `0x194` | `ETH_RX` | consume strobe; the backlog is empty, nothing moves |
| `0x198` | `ETH_MAC_HI` | `MAC[0]<<8 \| MAC[1]`; writable |
| `0x19C` | `ETH_MAC_LO` | `MAC[2..5]`; writable |
| `0x1A4` | `ETH_RX_ADDRESS` | always `0x07ED0000`, backlog slot 0 |
| `0x1A8` | `INT_STATUS` | 0, never asserts |

Other offsets in `0x104`-`0x1FF` read `0xFFFFFFFF`, as unlisted registers do on
metal. The backlog, TX staging and GEM RX frames (`0x07ED0000`-`0x07EFFFFF`)
read as zeros and drop writes, so slot 0's serial reads 0 and a driver that
starts from serial 0 sees an empty ring.

`z3660_rom_options=` only takes effect when it appears AFTER `z3660_rom_file=` in the .uae file, since the board's ROM slot is created on that line and options parsed earlier are dropped (measured: an options line before the rom_file line left the NIC in identity mode).

Two board options, on the `z3660_rom_options` line:

```ini
# default: identity, station address 02:00:00:00:36:60
z3660_rom_options=mac=02:00:00:00:36:61
# leave the ethernet unmodelled (all reads 0), to exercise a driver's
# "no ethernet" path
z3660_rom_options=eth_none
```

The default MAC is locally administered. A driver that treats a zero
`MAC[0..1]` as open bus will call a `mac=00:00:...` board absent.

## Ethernet on a host tap

`eth_tap=<ifname>` gives the same register file a link: frames go to and come
from a host tap device (or, given a bridge, a tap the emulator creates on it)
through the same uaenet backend the `a2065=<ifname>` board uses. The guest's
station address stays what `mac=` says.

```ini
z3660_rom_options=eth_tap=tap0,mac=02:00:00:00:36:61
```

The model is the firmware's (`ethernet.c`, `rtg/rtg.c`, `memorymap.h`):

| what | here |
|---|---|
| RX backlog | `0x07ED0000`, 2048-byte slots; each frame is `[len.w][serial.w][frame]`, serial a 16-bit count of received frames starting at 1 |
| `ETH_RX_ADDRESS` | `0x07ED0000 + consumed * 2048` |
| `ETH_RX` | advances `consumed`; when it reaches the backlog both restart at 0 and the last serial is copied into slot 0, so a driver comparing serials stops |
| receive filter | own unicast MAC and broadcast (the GEM defaults: no multicast, no promiscuous); FCS not included; short frames padded to 60 |
| `ETH_TX` | sends the frame staged at `0x07EE0000` with the written length; reads 0 after a send |
| `INT_STATUS` | ETH (bit 0) while enabled by `CONFIG` bit 0 and frames wait; `CONFIG` `8\|16` acks |

Differences from metal: the backlog holds 32 slots and drops a frame that
arrives when it is full (the firmware counts to 64, into the TX area, then
restarts the backlog); the ETH interrupt is a status bit only, INT6 is not
raised, so a driver must poll (the Amix `z3660eth` does); a reset empties the
backlog and restarts the serial count.

If the tap cannot be found or opened the log says so and the board falls back
to the identity model (no link); `eth_none` overrides `eth_tap`. The log
carries `Z3660: ethernet tap '<name>' bound, <mac>`, `Z3660: ethernet link up`
and, at exit, the RX/TX counters.

## Tracing the mailbox

Build with `-DZ3660_DEBUG` to log the driver conversation — unit probes
(`DRVTYPE`, `PDT`) and one line per transfer giving unit, direction, command,
LBA, length, guest address and whether it bounced. Off in a normal build, where
the log carries only the unit-attach lines, the ethernet identity line, the
`DEBUGME` register and the error paths (rejected write, clamped bounce length, a
backing file that would not open). The debug build also logs the first 32
accesses to the ethernet registers and frames (`Z3660 eth: R|W board+...`) and
the first 64 reads of the unmodelled rest of the window.

Nothing in the build system turns it on, so pass it as a compile flag — in a
separate build directory, so the normal one keeps its normal binary:

```sh
cmake -B build-z3660dbg -G Ninja -DCMAKE_CXX_FLAGS=-DZ3660_DEBUG
ninja -C build-z3660dbg amiberry
```

## What is not modelled

* **Ethernet interrupts.** With `eth_tap` frames move, but INT6 is never
  raised (see "Ethernet on a host tap"); without it, nothing is sent or
  received.
* **A SCSI bus.** No phases, no arbitration, no interrupts, no sense data, no
  CDB parsing — the drivers synthesise all of that from the registers.
* **The PiStorm firmware boot protocol.** Writes to command registers outside
  the block-I/O mailbox are ignored rather than faulted, so a driver that probes
  for them cannot destabilise the machine.
* **Removable-media semantics.** A CD unit is a fixed read-only image; there is
  no eject, no media change and no TOC.
