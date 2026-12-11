# The D245 fix is transparent to guest output

The D245 fix changed how the 68030 MMU resumes a faulted instruction — masking
the frame word that packs `wb3_status` beside `mmu030_state[2]`, written up in
[`d245-fixup-defect.md`](d245-fixup-defect.md). The run below measured the form
landed on the investigation branch (not published); this branch carries upstream's
byte-identical form instead (`e1fc1c7`, `cpummu30.cpp:2999`).

That is not a peripheral code path: every guest memory access on this branch's
bench profile goes through it, and a fault-resume defect had already been shown
to alter bytes the guest writes to disk. So a fix there is only safe once
something has checked that the *undamaged* path still produces exactly what it
produced before.

This note records that check. It is one run, and its result is a single number.

## What the check is

The Amiga Unix install tooling that runs on this emulator has a reference
fingerprint for a completed base-OS install: `altroot-attest`, which reduces the
installed tree's package database to one canonical record per object

```
path \0 ftype \0 mode \0 uid \0 gid \0 size \0 linktarget \0 rdev \n
```

sorted bytewise and md5'd. The digest is a pure function of what the guest's
`pkgadd` recorded while installing — thousands of files unpacked, checksummed,
chowned and registered by guest code running on this CPU emulation. The same
install has been performed on real Amiga hardware and produced the same digest,
so the number is not self-referential: it is a hardware-anchored statement about
what the guest is supposed to compute.

That makes it a good end-to-end oracle for a CPU change. A displaced copy, a
rewound address register, one wrong byte in one of ~4800 objects — any of it
moves the digest.

## What was run

Emulator, built from this branch with no instrumentation enabled:

```
binary   build/amiberry
sha256   d337dc1238d34e3818517f52728ac8a85ad658d1a03ce5fbda452a7270572633
commit   on the investigation branch, not published; Release, no extra defines
```

The capture, MMU-counter and fixup-event instrumentation added on this branch is
compiled in but inert: each arm is gated on its own `AMIBERRY_D245_*` environment
variable and none was set for this run. This is the ordinary build.

Guest profile — the standing bench rig, unchanged by the fix:

```
A3000 + A4091, Kickstart 2.04, ECS, 68030 + 68030 MMU, 16 MB Fast RAM
target disk   scsi6_a3000  (c6d0), freshly authored, 100 MB
install CD    scsi3_a4091  (addressed by the guest as cdfs 1,3)
boot media    the fd0unix install floppy, then the install miniroot
```

Procedure — the established one, not a new one: boot the install kernel, mount
the CD, run the installer driver against the canonical bench profile, halt,
remove the media, cold-boot the target. Then pull the installed tree's package
database plus its `/etc/passwd` and `/etc/group` off the running box and run
`altroot-attest` on them host-side.

## Result

```
full base set   4859 objects   ec31a72291e01382ab4b97403f6dad13
core..sysadm    4793 objects   86e1ceb144f1328bf441c5df38fc2798
```

Both are byte-identical to the references recorded before the fix — the second
being the narrower continuity digest that has held across several earlier
generations of the install set. **Parity holds.** The change is transparent to
guest output.

Supporting observations from the same run, all as expected: the guest reported
16 MB; all eight packages installed without error; the guest's own integrity
check of its package database was clean; the boot chain written to the target
verified on-target; the first cold boot baked the box's identity and reached
multiuser, and the second cold boot did not repeat it.

## Trusting the numbers

The digest inputs are pulled over the guest's 1991 FTP daemon, which truncates a
large fraction of big transfers into a byte-identical prefix — a failure that
looks exactly like clean data. The package database (354934 bytes) truncated on
every attempt. It was therefore split guest-side, fetched in pieces each small
enough to arrive whole, reassembled, and the reassembly gated on the guest's own
`sum -r` of the original (58747) before anything was computed from it. The two
smaller inputs were checked the same way. A digest computed from a silently
short file would have been meaningless.

## Teardown

The bench was brought down through the probe's confirm-down ladder — guest halt,
polled grace, the down script's `SIGTERM`, confirm, and only then `SIGKILL`. On
this run the emulator was confirmed gone 22 seconds in, at the confirm step: the
`SIGKILL` escalation was not reached. That ladder had previously only been
exercised against a stub, so this is its first observation against a real bench.
