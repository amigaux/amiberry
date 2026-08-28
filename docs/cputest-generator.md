# The 680x0 CPU tester corpus generator (`cputest_gen`)

An optional host tool, off by default. It generates the `.dat` corpora that
Toni Wilen's UAE CPU tester replays on a real or emulated 680x0 to verify that
CPU against the UAE CPU core, instruction by instruction: every register, the
CCR, the exception taken and its stack frame, and every memory write.

The generator, the CPU description it reads, and the pre-generated test core it
drives have all been in this tree since it forked from WinUAE. Only the build
wiring was missing. Nothing here changes the emulator: `cputest_gen` is a
separate target, `BUILD_CPUTEST_GEN` defaults to `OFF`, and none of its sources
are part of the `amiberry` target.

## What is here and what is not

| Piece | Where | Built by |
|---|---|---|
| Generator | `src/cputest.cpp`, `src/cputest_support.cpp`, `src/include/cputest.h` | this target |
| gencpu `CPU_TEST` core (pre-generated) | `src/cpuemu_9{0..5}_test.cpp`, `src/cpustbl_test.cpp`, `src/cputbl_test.h` | this target |
| Instruction table / its compiler | `src/table68k`, `src/build68k.cpp`, `src/cpudefs.cpp` | not needed - `cpudefs.cpp` is checked in already generated |
| Host-build shims | `src/include/cputest_host.h` | this target |
| Target-side runner (an m68k program) | `src/cputest/` (`main.c`, `amiga.S`, `atari.S`, `adis/`, `makefile`) | **not built here** - needs an m68k cross compiler; see `src/cputest/readme.txt` |
| Upstream reference config | `src/cputest/cputestgen.ini` | - |
| 68030 / 68040 configs | `src/cputest/cputestgen-68030.ini`, `-68040.ini` | - |

`src/gencpu.cpp` and `src/build68k.cpp` are the code generators that *produced*
`cpuemu_9x_test.cpp` and `cpudefs.cpp`. Their output is checked in, so neither
has to run to build the generator, and neither is wired up here. They would
only be needed to regenerate the test core after a change to `table68k` or to
`gencpu.cpp` itself.

## Building

```sh
cmake -S . -B build-cputest -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_CPUTEST_GEN=ON
cmake --build build-cputest --target cputest_gen
```

The result is `build-cputest/cputest_gen`. It is deliberately not installed.

Two things to know about the target:

* It is a **host** tool - it runs on the build machine. When cross-compiling
  Amiberry, configure a separate native build tree for it.
* It is compiled with `-O2` regardless of `CMAKE_BUILD_TYPE`. That is a build
  requirement, not a preference: the tool links only a slice of the emulator,
  and several inline-only accessors in `memory.h` reference emulator globals
  (`mem_banks`, `special_mem`) that the slice does not define. Optimised, they
  vanish; at `-O0` they are emitted and the link fails.

## Running it

The generator takes no arguments. It reads `cputestgen.ini` **from the current
directory** and writes under the `path=` given in that file. The output
directory's parent must already exist - the generator creates
`<path>/<n>_<GROUP>/` but not `<path>` itself, and aborts if it cannot open a
file there.

```sh
mkdir -p /var/tmp/cputest030 && cd /var/tmp/cputest030
cp /path/to/amiberry/src/cputest/cputestgen-68030.ini cputestgen.ini
mkdir -p data
/path/to/amiberry/build-cputest/cputest_gen
```

Verified invocation, exactly as above, with the shipped 68030 config: 1072
tests for `TST.B`, into

```
data/3_SMOKE/lmem.dat            32768        low-memory region image
data/3_SMOKE/tmem.dat          2097152        test-memory image (= test_memory_size)
data/3_SMOKE/TST.B/0000.dat      26227        the test slice
```

The directory name is `<(cpu_model - 68000) / 10>_<preset name>`, so `3_SMOKE`
for the 68030 config and `4_SMOKE` for the 68040 one. Slice files start with
the `0xAF 'M' 'R' 'G'` container magic and carry `DATA_VERSION` from
`src/cputest/cputest_defines.h` (24 in this tree); the runner in `src/cputest/`
refuses a corpus whose version it does not know.

To run a corpus: copy the whole `data/<n>_<GROUP>/` tree and the target-side
`cputest` binary onto the target machine keeping the directory structure, then
`cputest SMOKE/all`, `cputest SMOKE/tst.b`, or `cputest SMOKE/neg*`. It stops
at the first mismatch and prints the opcode, the disassembly, the registers
before and after, and the expected against the returned stack frame.
`src/cputest/readme.txt` is the reference for the runner's own options.

## The two configs

`src/cputest/cputestgen-68030.ini` and `src/cputest/cputestgen-68040.ini` are
trimmed, commented derivatives of the upstream `cputestgen.ini`. Both ship with
only a `SMOKE` preset enabled (`mode=tst.b`, a couple of seconds, ~2 MB), so
running one by accident costs nothing. The real groups - `BASIC`, `EXTSRC`,
`EXTDST`, `FBASIC` - are present and disabled.

Three knobs decide whether a corpus is meaningful on a given machine:

**`test_memory_start` / `test_memory_size`.** The tested instruction, its
operands and the test stack all live here, and it has to be free RAM on the
*target*. Both configs use the upstream default `0x00500000` + 2 MB. This is
the one value to check per rig against that rig's memory map before generating
anything; a larger region also makes it easier for the generator to land a
random effective address inside test memory. 128 KB is the floor.

**`test_low_memory_start` / `..._end`.** Absolute-word addressing with a
positive displacement, i.e. the bottom of the address space. The runner
`AllocAbs()`es it. Keeping it enabled is better coverage; commenting the pair
out is the escape hatch if the target will not hand that region over.

**`fpu`.** This is the real-CPU distinction and it is not cosmetic. Both
configs declare `fpu=` (empty) at the top level so the integer presets cannot
emit FPU tests, and each FPU preset re-declares `fpu=` for itself:

* 68030 with an external 68881/68882 - enable `FBASIC` / `FCPX` (`fpu=68882`).
* 68030 without a coprocessor - leave every FPU preset disabled. There is
  nothing to compare: each FPU test would legitimately take an F-line
  exception.
* 68040 with the on-chip FPU - enable `FBASIC` / `FINT` (`fpu=68040`).
* 68LC040, or any part whose FPU is emulated in software - integer only. With
  a 68040/68060 support library or MMU library resident the unimplemented
  instruction traps are serviced in software, and the run then measures that
  library rather than the CPU. `src/cputest/readme.txt` states the requirement:
  no 68040/68060 or MMU support library loaded when testing an FPU.

Two more knobs dominate corpus size. `feature_flags_mode=1` tests only
all-zero and all-one CCR (2 loops instead of 32); setting it to 0 costs roughly
an order of magnitude. `test_rounds` and `min_opcode_test_rounds` multiply
directly. A full integer 68040 `BASIC`-class corpus runs to hundreds of
megabytes across hundreds of slices - generate a group at a time and measure
before committing to the whole set.

## Interpreting the generator's own output

With `verbose=1` each generated test prints a line ending in
`EX=<n> <addr> <pc> <ipc>`, where `EX` is the exception the tested instruction
produced. `EX=4` on an instruction that cannot fault is not an anomaly: each
test is terminated by an `ILLEGAL` opcode (`0x4AFC`), so a test whose
instruction completes normally ends on vector 4. A `DIVU.W` corpus, by
contrast, comes out overwhelmingly `EX=5` - divide by zero - with the
instruction-end PC in the address field.

Model selection is visible in the output and worth checking on a new config:
the same `mode=tst.b` yields 936 tests for `cpu=68000` and 1072 for
`cpu=68020` and up, the difference being the PC-relative and immediate source
forms (`4A3A`, `4A3B`, `4A3C`) that only exist from the 68020.

## License

Stated plainly, because it is not clean.

The WinUAE repository carries no `LICENSE` or `COPYING` file, and none of the
cputest sources - `src/cputest.cpp`, `src/cputest_support.cpp`,
`src/include/cputest.h`, `src/cputest/main.c`, `src/cputest/asm.S`,
`src/cputest/amiga.S`, `src/cputest/cputest_defines.h`, `src/cputest/adis/*` -
carry a copyright or license header. `src/cputest/atari.S` carries an
attribution line only. `src/cputest/inflate.S` is the one clearly licensed
file: public domain / Unlicense.

The generator is nevertheless inseparable from the GPL'd UAE CPU core it links
(`cputbl_test.h` from gencpu, `fpp.h`, `softfloat/`, `options.h`), so the binary
this target produces is in practice GPL-encumbered, on the same footing as the
emulator itself. Building it and running it locally as a development tool is
unproblematic - it is not redistributed.

**Whether a generated corpus may be redistributed is a separate question, and
this document does not answer it.** There is no license statement covering the
generated data anywhere in `readme.txt` or the sources. Community practice
(packs that ship `cputestgen.exe` and a full corpus with no license file) says
something about practice and nothing about permission. Anyone intending to
publish a corpus should ask the upstream author rather than infer.
