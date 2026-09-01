# Emulated-disk I/O capture (the "D245 write log")

Opt-in, off by default, and free when off: diagnostic instrumentation that records
every block transfer the emulator performs against a hardfile backing store, with
enough fidelity to reconstruct byte-for-byte what the backing file should contain
after a run.

## Why it exists

A guest can write a file to an emulated hard disk and find it corrupt afterwards
while every guest-side check passes. Two very different explanations fit that
observation:

* the guest produced bad bytes and the emulator stored them faithfully, or
* the guest produced good bytes and the emulator mis-stored them.

No amount of guest-side evidence separates the two, because the guest can only
read the disk back through the same emulated path that is under suspicion. A
host-side capture does separate them, because it makes three independent
questions answerable:

| question | how the capture answers it |
|---|---|
| Did the backing store receive the corruption? | Look at the payload of the writes that covered the damaged region. |
| Did the backing store apply the writes faithfully? | Replay the whole capture onto the pre-run image; it must reproduce the post-run image exactly. |
| Did the guest ever read something the disk did not hold? | Recompare each read record's hash against the state reconstructed at that point in the run. |

The capture is taken at `hdf_write()` / `hdf_read()` in `src/hardfile.cpp` — the
single funnel every hardfile controller reaches — so it is controller-agnostic
(A3000/A2091 WD33C93, A4091, IDE, Z3660, the uaehf filesystem path) and records
what the emulator was *told* to put on the disk. Everything downstream of that
point is then checked by replay; everything upstream is what the analysis is
trying to attribute.

## Enabling it

Nothing happens unless `AMIBERRY_D245_LOG` is set. With it unset, each entry
point returns after a single load-and-branch: no allocation, no syscall, no
change to emulator behaviour, output or timing.

| variable | meaning |
|---|---|
| `AMIBERRY_D245_LOG` | **required to enable.** Path *prefix*; segments are written as `<prefix>.NNNNNN.d245w`. The directory must exist. |
| `AMIBERRY_D245_LOG_UNITS` | substring of the backing path; only matching units are captured (default: all) |
| `AMIBERRY_D245_LOG_READS` | `hash` (record a FNV-1a-64 of each read), `full` (record the bytes), `0`/unset (skip reads — the default) |
| `AMIBERRY_D245_LOG_DMA` | `1` to also record one record per contiguous DMA gather segment on the Commodore (A2091/A3000) SCSI path: guest address, SCSI-buffer offset, length |
| `AMIBERRY_D245_LOG_SEGMB` | megabytes per segment file before rotating (default 1024) |
| `AMIBERRY_D245_LOG_BUFKB` | output buffer, KB (default 4096) |

Writes carry their full payload, so budget roughly the volume the guest actually
writes plus 56 bytes per transfer. Read records with `hash` cost 64 bytes each
and no payload, which is what makes a long batch affordable.

The stream is flushed at least every two seconds, so killing the emulator (as a
teardown script does) costs at most the last moments of the run; a truncated
trailing record is detected and dropped by the analyser rather than being
mistaken for data.

### The companion 68030 MMU counters

A second, independent instrument lives in `src/d245_mmustats.cpp`: fault-path
counters and a fixup event log, used to decide whether a suspect MMU path runs
at all during a workload. It is gated the same way and by its own variables —
the disk capture above neither enables nor needs it. What it counts and what it
settled is in [`d245-fixup-defect.md`](d245-fixup-defect.md) and
[`d245-mmu030-comparison.md`](d245-mmu030-comparison.md); the knobs are:

| variable | meaning |
|---|---|
| `AMIBERRY_D245_MMUSTATS` | **required to enable the counters.** Path of the CSV they are dumped to; rows are tagged `start`, `tick` and `exit` |
| `AMIBERRY_D245_MMUSTATS_SECS` | seconds between `tick` rows (default 5; accepted range 1-3600, a value outside it keeps the default) |
| `AMIBERRY_D245_MMUEVENTS` | **required to enable the event log**, and only honoured when the counters are already on. Path of the per-event CSV |
| `AMIBERRY_D245_MMUEVENTS_MAX` | row cap for that log (default 4000000; accepted range 1000-200000000). On reaching it the file is closed and event recording stops for the rest of the run - a bound on disk use, not a ring buffer |

## Record format

Little-endian throughout. Each segment begins with a 48-byte header:

| offset | size | field |
|---|---|---|
| 0 | 8 | magic `D245WLOG` |
| 8 | 4 | format version (1) |
| 12 | 4 | header length (48) |
| 16 | 4 | segment index |
| 20 | 4 | pid |
| 24 | 8 | wall-clock microseconds since the epoch at segment open |
| 32 | 8 | monotonic microseconds since capture start at segment open |

Then a sequence of records, each a uniform 56-byte fixed part followed by
`payload_len` payload bytes:

| offset | size | field |
|---|---|---|
| 0 | 1 | type: `U` unit, `W` write, `R` read, `D` dma, `M` mark |
| 1 | 1 | flags: 0x01 payload is the transferred bytes, 0x02 payload is an 8-byte FNV-1a-64 of them |
| 2 | 2 | reserved |
| 4 | 4 | payload length |
| 8 | 8 | sequence number (global, monotonic, orders a replay) |
| 16 | 8 | monotonic microseconds since capture start |
| 24 | 8 | field a |
| 32 | 8 | field b |
| 40 | 8 | field c |
| 48 | 8 | field d |

| type | a | b | c | d | payload |
|---|---|---|---|---|---|
| `U` unit | unit id | virtual_size | physsize | blocksize | backing path (UTF-8) |
| `W` write | unit id | offset | length | bytes accepted (signed) | the bytes written |
| `R` read | unit id | offset | length | bytes returned (signed) | hash, or the bytes |
| `D` dma | guest address | SCSI-buffer offset | length | direction (>0 = to device) | — |
| `M` mark | — | — | — | — | free text |

`offset` is the hardfile-relative offset as `hdf_write()` sees it; the backing
file offset is `offset - virtual_size`, and `virtual_size` is recorded with the
unit (it is 0 for a plain image with a real RDB, non-zero only when the emulator
synthesises one).

**A unit id identifies one open of a backing file, not the file.** The emulator
re-opens its hardfiles across a reset, so a single run normally yields several
ids for one image; the analyser folds together every id sharing a path and orders
their records by the global sequence number.

## Analysing a capture

`tools/d245-writelog.py` reads the stream. Every subcommand takes the log prefix
(or explicit `.d245w` files).

```sh
tools/d245-writelog.py stats  LOGPREFIX
tools/d245-writelog.py units  LOGPREFIX

# Did the backing-store path apply the writes faithfully?
tools/d245-writelog.py verify LOGPREFIX --before pre-run.hdf --after post-run.hdf

# Did the read path ever hand the guest something the disk did not hold?
tools/d245-writelog.py readcheck LOGPREFIX --before pre-run.hdf

# Was a (corrupt) file's content already present in the write payloads?
tools/d245-writelog.py match  LOGPREFIX --file suspect.bin --list

# What was written to a disk range, in order?
tools/d245-writelog.py region LOGPREFIX --offset 0x1fd75800 --len 0x2000

# Recover host-side or guest-side event boundaries from the stream itself
tools/d245-writelog.py marks  LOGPREFIX --grep 'round='
```

`verify` is the load-bearing one: it copies the pre-run image, applies every
logged write in sequence order, and byte-diffs the result against the real
post-run image. An exact match means the emulator put on disk precisely what it
was told to; any differing run is a defect in the backing-store path itself
(offset arithmetic, a short or lost write, ordering) and is reported with its
offset both absolutely and as a position inside its 512-byte sector.

`match` streams the capture against the block digests of the file you are
chasing, so its memory cost is set by that file and not by the size of the
capture. Blocks that recur inside the file (zero-fill, mostly) are dropped —
they match everywhere and mean nothing.

`readcheck` compiles a small C helper for the read hash on first use, because a
pure-Python FNV-1a cannot chew through a multi-gigabyte capture; it falls back to
Python (bound it with `--max-bytes` or a `--from-seq`/`--to-seq` window) if no
compiler is available.

Both `verify` and `readcheck` rebuild a whole disk image to compare against, so
each run costs as much scratch space as the image is large. That copy goes to
`$AMIBERRY_D245_SCRATCH` if set, else the checkout's gitignored `testdata/`,
else `$TMPDIR` — and never into the directory of an input image, which is
refused outright. `--before` is normally a pristine golden master in a shared
image store, and the point of the scratch file is to leave that master alone.
Pass `--out` to place the reconstruction somewhere specific, `--keep` to keep
it; either way the path is printed before the work starts.

## Running a campaign under capture

An intermittent fault needs many repetitions of the workload before it shows, so
the usual shape is one long unattended run under one capture. Three artefacts
have to survive that run together, because the analysis needs all three:

| keep | why |
|---|---|
| the pre-run image | `--before`: the replay has no starting state without it |
| the post-run image | `--after`: what the replay is compared against |
| every `.d245w` segment | the replay needs all of them, ordered by sequence number |

Boot from a *copy* of the image. The run has to be free to mutate what it boots —
that mutation is precisely what `verify` checks — so the pristine original stays
out of the emulator's hands and doubles as the `--before` image.

Settings that hold up for hours:

```sh
export AMIBERRY_D245_LOG=/path/to/capture/log
export AMIBERRY_D245_LOG_DMA=1        # guest addresses behind each write
export AMIBERRY_D245_LOG_READS=hash   # cheap enough to leave on all run
export AMIBERRY_D245_LOG_SEGMB=512    # rotate every 512 MB
amiberry -G -f config.uae             # env is read once, at the first transfer
```

Budget disk from what the guest writes, not from how long the run lasts. A
repeated native-compile-and-link workload measured ~7.4 MB of capture per
iteration with these settings: 996 MB of write payload plus 474 MB of read
records over 200 iterations, in three segments. `READS=full` replaces those
64-byte read records with the bytes themselves, which for a build workload is
the same order again as the write volume — use it only for a short, targeted
window.

Rotation is by size, so a segment boundary means nothing; the analyser stitches
segments together and orders everything by the global sequence number. The
guest's own units of work are recoverable instead from the stream: point
`marks --grep` at whatever progress or log file the workload writes to the same
disk, and its sequence numbers partition the run.

Tear the emulator down however the harness normally does. The two-second flush
bounds what a hard kill costs, and a half-written trailing record is dropped by
the analyser rather than read as data. Then, with the run over:

```sh
tools/d245-writelog.py stats  capture/log            # sanity: records, time span
tools/d245-writelog.py verify capture/log --before pristine.hdf --after booted.hdf
```

An exact `verify` clears the backing-store path for the whole run and moves the
question upstream, to what the guest handed `hdf_write()` — which is what `match`
and `region` are for. Both scale: on that 200-iteration capture, `verify`
replayed all 515 120 writes onto the pre-run image and reproduced the post-run
image byte for byte, and `readcheck` rehashed all 251 656 reads against the
reconstruction with no mismatch.

## A worked example: what one capture settled

The workload was an SVR4 guest relinking its own ~1.4 MB kernel over and over on
an emulated A3000 (WD33C93 + Commodore DMAC, one hardfile), each link compared
byte for byte against a known-good link of the same tree. Some links come out
corrupt. With 16 MB of motherboard RAM the fault is rare; with 8 MB it is
frequent, so 8 MB is where a capture is affordable — and 8 MB was also the
configuration the earlier, longer capture had *not* covered.

A campaign was armed for 40 rounds and stopped at the first corrupt one, which
was round 2. That is the whole point of stopping early: the replay window stays
short. The capture was a single 31 MB segment — 152 s, 13 506 writes (26.1 MiB
of payload), 53 469 reads, 13 506 DMA segment records.

The three questions, in order:

**Did the backing store apply the writes faithfully?** `verify` replayed all
13 506 writes onto the pre-run image and reproduced the post-run image exactly.
The backing-store path is therefore not a candidate for anything seen on disk in
this run.

**Did the read path ever hand the guest something the disk did not hold?**
`readcheck` rehashed all 53 469 reads against the reconstruction: no mismatch.
So the corrupt link's *inputs* came off the disk intact too — a stale read under
memory pressure is ruled out, not merely unobserved.

**Was the damage already in the payloads?** 64 of the kernel's 2 889 512-byte
blocks differed from the known-good link. For all 64, the *corrupt* content is
present in the payload of a round-2 write, at exactly the disk offset where the
*correct* content had been present in a round-1 write. `region` on one such
block shows the whole story in two lines — the block was written exactly twice
in the entire run, once per round:

```
seq 61526  t= 91.870s  disk 0x1f6fd000 len 2048  sha1 be77b3cbdba3ec74   (round 1, clean)
seq 73732  t=126.985s  disk 0x1f6fd000 len 2048  sha1 db9efe4b2655911a   (round 2, corrupt)
```

There is no third write to overwrite a good block with a bad one, and no missing
write leaving a stale block behind. The emulator was handed the damage. The
verdict is guest-side, and the capture is what makes that a measurement rather
than an inference.

`AMIBERRY_D245_LOG_DMA=1` closes the last gap upstream of `hdf_write()`. Every
one of the 13 506 writes is immediately preceded by its own DMA record, each a
single contiguous 2048-byte gather from one guest address, and every gather
address lies inside the guest's RAM window. Nothing in the SCSI DMA path
gathered from anywhere unexpected or re-arranged the bytes on the way in.

A capture is also worth more than its subcommands, because the replay machinery
reconstructs the disk *at any point in the run* — so two points can be compared.
Here the guest recompiles the same sources every round, which means its inputs to
the link ought to be byte-identical from one round to the next, and that is
checkable without decoding a single filesystem structure. Reconstructing at both
link points and diffing: of the 16 638 blocks round 2 rewrote, 7 642 were
rewritten with byte-identical content, and of what did change, 4.4 MB was the
paging area (the guest is deliberately short of RAM — that is what makes the
fault frequent), 66 KB was the two copies of the kernel, and the remaining 90 KB
was 98 scattered extents with a median size of one sector. Re-checking every
block the guest *read* during round 2 against what the disk held at the round-1
link point, only 44 distinct blocks differed outside the paging area, in 32
groups of 512 to 1536 bytes — the granularity of inode and directory updates,
which the round's own file deletions account for, rather than of object-file
data. The link therefore consumed the same bytes in both rounds and emitted
different ones. (That last step is an inference from size and scatter: the
capture does not decode the filesystem, so it can say the differing blocks are
not shaped like file data, not that no file data differed.)

Two details of the damage are worth recording because they show what the capture
buys beyond the verdict. First, the guest's own symbol-level checks (`nm -u`
empty, and the SVR4 kernel's own `checkunix`) passed on the corrupt link —
byte comparison against a known-good link was the only arm that saw anything,
which is exactly why the on-disk question had to be asked host-side. Second, the
damage is sparse and structured: 15 108 bytes differ across a 257 627-byte span,
touching 6 077 32-bit words, and 6 074 of those words keep their most
significant byte — every touched word is a value below 0x01000000, an
address-sized field in a table near the end of the file.

> **Later correction.** This paragraph originally read those surviving most
> significant bytes as evidence that the words held *different* addresses rather
> than the same addresses moved. That was wrong. The table holds addresses below
> 0x01000000, so displacing it leaves the top byte zero either way and the
> residue proves nothing about recomputation. The damage is in fact ten
> byte-exact *displaced copies* of content from earlier in the same file, each
> with its own displacement — which is why the whole-file alignment test that
> was run found nothing. See `d245-damage-shape.md`, and reach for
> `tools/d245-damage.py shape` before drawing conclusions from a raw diff.

## Caveats worth knowing before quoting a result

* **Capture perturbs.** Every logged write costs a buffer copy and eventually a
  host write. If the behaviour under investigation is timing-sensitive, the act
  of capturing can change its frequency. Record the capture settings alongside
  any rate you quote, and compare only like with like. How much it perturbs is
  not predictable from the settings: with the same settings the worked example
  above reproduced its fault on the second round, while a longer capture of the
  same workload in a different guest-memory configuration ran its whole length
  without one. A null result under capture is therefore weak evidence on its
  own — it needs an uninstrumented run at the same cadence to mean anything.
* **`hdf_write()` is a boundary, not an origin.** A payload that is already
  corrupt proves the damage predates the backing store; it does not by itself
  distinguish "the guest computed bad bytes" from "something upstream of
  `hdf_write` mangled good ones". `AMIBERRY_D245_LOG_DMA=1` narrows that
  further on the Commodore SCSI path by recording where in guest memory each
  gather segment came from.
* **Round boundaries come for free.** If the guest writes a progress or log file
  to the same disk, those writes are in the capture: `marks --grep` finds them
  and their sequence numbers partition the stream into the guest's own units of
  work. No emulator-side marker mechanism is needed.
