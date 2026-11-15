# Bus error regions

A test option that makes CPU data accesses inside chosen physical address
ranges end in a bus error, so that a guest's bus-fault paths can be exercised
in emulation.

Without it the emulator cannot show such a path: an access to unassigned
Zorro III space completes (a read gives 0), and nothing makes an access inside
a board's own decode fail. On a real machine both can bus-error — a dead or
removed device, a read of `0xfffffffa` on an A4000/030 — and an operating
system has to survive it (end the faulting process, or recover in the kernel).

Off by default. With no region set the emulator behaves exactly as without the
option (see *Cost* below).

## Setting regions

### In the `.uae` config

```
buserror_region=<start>,<len>
```

`start` and `len` are hexadecimal with a `0x` or `$` prefix, or decimal. The
range is `start` .. `start + len - 1`; `len` must not be 0 and the range must
end at or below `0xffffffff`. The key may be repeated, **up to 8 regions**;
a malformed line, or a ninth region, is logged and ignored. A saved config
writes the list back as `buserror_region=0x<start>,0x<len>` lines.

```
buserror_region=0x40010000,0x1000
buserror_region=0xfffff000,0x1000
```

### At run time, over the IPC socket

Requests are tab-separated (`SET_CONFIG<TAB><option><TAB><value>`). A change
takes effect at once, without a reset, and is also what a saved config keeps.

| request | effect |
|---|---|
| `SET_CONFIG buserror_region <list>` | replace the list; `<list>` is `none` or `<start>,<len>[;<start>,<len>...]` |
| `SET_CONFIG buserror_region_add <start>,<len>` | add one region (an identical one already listed is not added twice); refused when 8 are set |
| `SET_CONFIG buserror_region_remove <start>,<len>` | remove the region with exactly that start and length; refused if there is none |
| `SET_CONFIG buserror_region_clear <any>` | remove all regions (the value is required by the protocol and ignored) |
| `SET_CONFIG buserror_region_hits 0` | zero the counters |
| `GET_CONFIG buserror_region` | `0x<start>,0x<len>;...` or `none` |
| `GET_CONFIG buserror_region_hits` | `0x<start>,0x<len>=<n>;...` or `none` — `n` is the number of bus errors raised in that region |

A region keeps its counter while it stays in the list; one that is removed and
added again starts from 0. Malformed values are refused with an `ERROR` reply
and change nothing.

The first 32 bus errors after each change of the list are also logged:
`buserror_region <n>: read.L logical 50001004 physical 07001004 PC=... (<count>)`.

## What faults

* **CPU data accesses** — reads and writes of a byte, word or long, including
  the halves of a misaligned operand, read-modify-write cycles (`TAS`, `CAS`)
  and `MOVES` with any function code — whose **physical** address range
  overlaps a region. The bus error is raised for the bus cycle that overlaps:
  a misaligned long whose second word enters a region faults on that word,
  with that word's address.
* **Not faulted:** program space (function codes 2 and 6: instruction fetches,
  extension words, the instruction stream) and CPU space (function code 7):
  these are not checked, so code runs from a region as before. Neither are
  accesses that are
  not the CPU's: DMA, the MMU's own table walks, the 68030 data cache's burst
  line fills (a real CPU ignores a bus error on the part of a burst it did not
  ask for), and the IPC `READ_MEM`/`WRITE_MEM` commands.
* On the 68030 a read that hits in the emulated data cache has no bus cycle
  and does not fault, as on the real CPU; on the 68040 and 68060 the check
  comes before the emulated cache, so a hit faults too. Either way, use
  cache-inhibited mappings for a region (as a device page is), or keep the
  data cache off, for the real CPU's behaviour.
* A region can lie anywhere: inside a board's decode (one page of a ZZ9000
  framebuffer at `0x40000000 + 0x10000 + n`), inside RAM, or in unassigned
  space (`0xfffff000,0x1000`).

### CPU cores

The check runs in the MMU-emulating CPU cores, after address translation:
`mmu_model=68030`, `68040` or `68060` in the config (with the MMU enabled or
not by the guest). It needs the MMU core even for a guest that never turns its
MMU on. Other CPU configurations (no `mmu_model`, the JIT, 68000-68020) ignore
the regions and log `buserror_region: no effect without an MMU CPU core`.

## The exception the guest sees

A bus error, vector 2, raised through the same path as the core's own MMU
fault on that access, but with the MMU state untouched: the guest's mapping
stays valid and `PTEST` reports the page resident (no B, L, S, W or I bit).
The fault address is the **logical** address the instruction used.

### 68030

Format `$B` (long bus cycle fault, 92 bytes) for a read or a write that is not
the instruction's last; format `$A` (short, 32 bytes) for a write that is.
Measured with tests/buserror_region_test.py, supervisor mode:

| access | format | SSW | fault address (`+$10`) | data output buffer (`+$18`) |
|---|---|---|---|---|
| `move.l (a1),d0` | `$B` | `$0345` | the logical address | — |
| `move.w (a1),d0` | `$B` | `$0365` | " | — |
| `move.b (a1),d0` | `$B` | `$0355` | " | — |
| `move.l d2,(a1)` | `$A` | `$0305` | " | the value written |
| `move.w d2,(a1)` | `$A` | `$0325` | " | the value written, zero-extended |
| `tas (a1)` | `$B` | `$03d5` | " | — |
| `moves.l (a1),d0`, SFC=1 | `$B` | `$0341` | " | — |
| user-mode `move.l (a1),d0` | `$B` | `$0341` | " | — |
| misaligned `move.l`, 2nd word in the region | `$B` | `$0365` | address of the 2nd word | — |

SSW bits: DF `$0100` (data fault, rerun on RTE), RM `$0080`, RW `$0040` (read),
SIZE `$0030` (`$10` byte, `$20` word, `$00` long; for the second cycle of a
misaligned operand the size left, as dynamic bus sizing reports it), FC `$0007`
(the access's function code). **Bit 9 (`$0200`) is set too:** the emulator
keeps an internal flag there (on a real 68030 that bit is reserved), and the
same bit is set in the SSW of every emulated 68030 MMU fault. A handler that
masks the SSW to the documented bits sees exactly the real CPU's value.

The stacked PC, the pipe stages, the stage B address and the internal words
are those the emulator stores for a 68030 page fault on the same access. An
RTE with DF still set reruns the access through the same translation: when
the region has been removed meanwhile, a read completes with the memory's
value and a write writes the faulted value (both tested through an MMU
mapping); a handler that returns while the region is still there gets the
bus error again, as with a dead device.

### 68040

Format 7 (access error), `FA` = the logical address, SSW without the ATC bit
(a bus error, not an MMU fault): `$0105` read long, `$0145` read word, `$0125`
read byte, `$0005` write long (supervisor data); the write-back fields for a
write are set as for any 68040 access error on a write.

### 68060

Format 4 (access error), `FA` = the logical address, FSLW with RE (bus error on
read, `$20`) or WE (bus error on write, `$10`): `$01050020` read long,
`$01450020` read word, `$01250020` read byte, `$00850010` write long
(supervisor data).

## Cost

With no region set, each hooked data access does one load of an `int`, a test
and a not-taken branch; nothing else changes (the x86-64 build: `mov
buserror_regions_active(%rip),%edx; test %edx,%edx; jne` before the physical
access). With regions set, each data access of an MMU core also runs a loop
over the regions (two 64-bit compares each); a hit costs a log line (the first
32) and the exception. Instruction fetches are never checked.

The behavioral test runs its access script on a binary without the option and
on this one with no region set and compares every stored result.

## Testing

`tests/test_buserror_region.sh` (`AMIBERRY_BIN=<binary>`; part of
`tests/run_tests.sh <binary>`) boots headless 68030, 68040 and 68060 A4000s on
a small test Kickstart, `tests/buserror_region_rom.S`, and checks the frames
above, the IPC requests and their errors, the counters, a handler that
returns with RTE once the host has removed the region (the read or write is
rerun through the MMU mapping and completes), and that with the list cleared
every access completes. With `AMIBERRY_BASELINE_BIN=<a binary without the
option>` it also compares the results with no region set against that
binary's.
