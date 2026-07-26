# A hand-written `.uae` selects the cycle-exact core, and an Amix guest dies on it

Every hand-written config used to boot an Amix (SVR4/68k) guest **must pin
`cycle_exact=false`**. Omitting it does not leave cycle-exactness at some neutral
setting — it *selects* the cycle-exact 68030 core, and this guest does not
survive that. The rule is not a style preference; it is the difference between a
guest that reaches multiuser and one whose PID 1 dies.

## The default is "on", and omission is not neutral

`default_prefs()` in `src/cfgfile.cpp` initialises

```c
p->cpu_cycle_exact = true;
p->cpu_memory_cycle_exact = true;
p->blitter_cycle_exact = true;
```

so a config that never mentions cycle-exactness keeps all three `true`. Nothing
in the plain config-load path lowers them:

* `buildin_default_prefs()` *does* set all three `false`, but it is reached only
  through `built_in_prefs()`, which the parser calls only for a `quickstart=`
  line. No Amix config here uses `quickstart=`, so that reset never runs.
* `target_default_options()` (`src/osdep/amiberry.cpp`) clears all three, but
  only when the **host's** `amiberry.conf` sets `default_disable_cycle_exact`,
  which itself defaults to `false` (`src/include/options.h`). So the effective
  default is *host-dependent*: the same `.uae` can select different CPU cores on
  two machines. That is a second, independent reason to pin the key in the config
  rather than rely on any default.

## Which key actually governs

The parser reads four keys. They are not equivalent, and picking the wrong one
leaves the trap half-armed:

| key | parsed as | effect |
|---|---|---|
| `cpu_cycle_exact` | yes/no | sets `cpu_cycle_exact`, and copies it to `cpu_memory_cycle_exact`. Leaves `blitter_cycle_exact` alone. |
| `blitter_cycle_exact` | yes/no | sets only the blitter flag. **Does not touch the CPU flags.** |
| `cpu_memory_cycle_exact` | yes/no | when set false, also forces `blitter_cycle_exact` and `cpu_cycle_exact` false. |
| `cycle_exact` | `cfgfile_strval` against `{ "false", "memory", "true" }` | `false` clears **all three** in one line. |

**`cycle_exact=false` is the one key that clears all three by itself**, which is
why it is what to pin. `blitter_cycle_exact=false` alone would leave the
cycle-exact CPU core enabled and fix nothing.

Two details worth knowing. The file is parsed top to bottom and the last matching
key wins — the writer deliberately emits `cycle_exact` *after* the other three
("must be after cpu_cycle_exact, cpu_memory_cycle_exact and blitter_cycle_exact"),
so a GUI-saved config's trailing `cycle_exact` is the authoritative one. And
`cfgfile_strval` falls back to a yes/no/true/false match when the value is not in
the table, so `cycle_exact=no` also works; `false` is the canonical table entry
and the spelling the writer emits.

## Why nobody met the default for so long

A GUI-saved config always writes all four keys out. Every config in this
checkout's `testdata/` that came from the GUI or from a golden image carries
`cycle_exact=false` already — so the default had never been exercised. A
hand-written config does not, and the omission **does not appear in a config diff
against a GUI-saved file as a changed value** — only as one absent key among
~138 other absent keys. That is precisely how it stayed hidden.

## Failure signature

The kernel boots normally: banner, device configuration, root mounted. Then PID 1
dies:

```
NOTICE: User BUS ERROR at E0001770, PC:C100F35E FAULT:6 PID:1 CMD:/sbin/init
```

This looks like a guest, driver or memory-map problem and invites exactly the
wrong investigation — it was on record for a day as a suspected interaction
between the rig's extra RAM at `0x08000000` and the Z3660 board, and a
`debugmem_size` bisect was proposed as the next move. It is neither of those.

### Telling from the host log, before the guest boots

There is a reliable host-side tell. With `sound_output=none` (`produce_sound=0`),
`fixup_prefs()` in `src/main.cpp` emits, right after the config-load line and
before `KS ver =`:

```
Cycle-exact mode requires at least Disabled but emulated sound setting.
```

That line is printed **only** when `cpu_memory_cycle_exact` survived the load, so
on a sound-disabled Amix config it is a direct read-out of whether the trap is
armed. Across the 16 host logs kept from the 2026-07-26 rig work it discriminates
perfectly: present in all 6 runs whose config omitted the key, absent in all 10
runs whose config pinned `cycle_exact=false`. Notably it is present in all three
logs of the `debugmem_size` bisect that was the dead end — the evidence naming the
real cause was in the host log the whole time.

A second, quieter consequence: `fixup_prefs()` also forces `cpu_compatible = true`
whenever `cpu_memory_cycle_exact` is set, so a config asking for
`cpu_compatible=false` silently does not get it.

## The rule

**A hand-written `.uae` is guilty until proven otherwise.** Derive from a
GUI-saved or golden config when you can. When you must hand-write one, pin

```
cycle_exact=false
```

explicitly, with a DO-NOT-REMOVE comment naming the trap. The three hand-written
Amix configs in this checkout's gitignored `testdata/` — `z3660-test.uae`,
`z3660-a4000.uae` and `.amiberry-amix.z3660-test.uae` — now carry it. Because
`testdata/` is gitignored, those fixes do not survive a `git clean`; this doc is
the durable artifact, and re-applying the key is the first thing to do when
regenerating them.

None of this is an emulator defect to fix here. Changing `default_prefs()` would
be an upstream-facing behaviour change affecting every user, and is a separate
decision.

## Where the evidence is

The single-variable ablation that identified the key — 10 boots, same image and
same kernel throughout, including the run that added `cycle_exact=false` to the
hand-written config **and nothing else** and reached multiuser — is
`docs/piscsi-rig.md` §3 in the amix-kerntools repository (commit `c1cd679`). The
same commit corrects two earlier runs in `docs/kernel-52550-hang.md` §5.3 that
were explained by this key.

Sibling trap in the same configs, from the same rig: sizing the guest's RAM
window — [`z3660-amix-guest-ram.md`](z3660-amix-guest-ram.md).
