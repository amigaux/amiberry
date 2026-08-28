# cputest_gen - the UAE 680x0 CPU tester corpus generator, built as a host tool.
#
# WHAT THIS IS
#
# src/cputest.cpp is Toni Wilen's cputest generator (WinUAE's "cputestgen"
# project). It runs on the build machine, reads a cputestgen.ini, drives a
# gencpu-generated special test core (the checked-in src/cpuemu_9x_test.cpp /
# src/cpustbl_test.cpp / src/cputbl_test.h) over a chosen instruction set, and
# writes a corpus of .dat files. The corpus is then replayed on a real or
# emulated 680x0 by the native runner in src/cputest/ (that runner is an m68k
# program, built by its own makefile with an m68k cross compiler - it is NOT
# built here).
#
# All of those sources already ship in this tree; only the build wiring was
# missing. This is a HOST tool: it does not link into, alter or affect the
# emulator in any way, and it is OFF by default.
#
#   cmake -B build-cputest -DBUILD_CPUTEST_GEN=ON
#   cmake --build build-cputest --target cputest_gen
#
# When cross-compiling Amiberry, configure a separate NATIVE build tree for
# this target - the generator has to run on the build machine.
#
# See docs/cputest-generator.md for how to run it and for ready 68030/68040
# generation configs.
#
# LICENSE - stated plainly, because it is not clean
#
# The WinUAE repository carries no LICENSE/COPYING file, and none of the
# cputest sources (src/cputest.cpp, src/cputest_support.cpp,
# src/include/cputest.h, src/cputest/*) carry a copyright or license header.
# The generator is nevertheless inseparable from the GPL'd UAE CPU core it
# links, so the binary this target produces is in practice GPL-encumbered, on
# the same footing as the emulator itself. Building and running it locally as
# a development tool is unproblematic. Whether a generated corpus may be
# redistributed is a separate question that this build wiring does not answer
# and does not attempt to settle.

# The BUILD_CPUTEST_GEN option is declared with the rest of the feature options
# in the top-level CMakeLists.txt.
if(NOT BUILD_CPUTEST_GEN)
    return()
endif()

set(CPUTEST_GEN_SOURCES
        # the generator itself
        src/cputest.cpp
        src/cputest_support.cpp
        # the gencpu CPU_TEST core (pre-generated, checked in)
        src/cpuemu_90_test.cpp
        src/cpuemu_91_test.cpp
        src/cpuemu_92_test.cpp
        src/cpuemu_93_test.cpp
        src/cpuemu_94_test.cpp
        src/cpuemu_95_test.cpp
        src/cpustbl_test.cpp
        # shared CPU description, disassembler, FPU and support code
        src/cpudefs.cpp
        src/readcpu.cpp
        src/newcpu_common.cpp
        src/disasm.cpp
        src/fpp.cpp
        src/fpp_softfloat.cpp
        src/softfloat/softfloat.cpp
        src/softfloat/softfloat_decimal.cpp
        src/softfloat/softfloat_fpsp.cpp
        src/ini.cpp
        src/osdep/charset.cpp
        # newcpu_common.cpp calls the opt-in 68030 MMU counters
        src/d245_mmustats.cpp
)

add_executable(cputest_gen ${CPUTEST_GEN_SOURCES})

target_compile_definitions(cputest_gen PRIVATE
        CPU_TESTER
        CPUEMU_90
        CPUEMU_91
        CPUEMU_92
        CPUEMU_93
        CPUEMU_94
        CPUEMU_95
        _FILE_OFFSET_BITS=64
        USE_SDL3
)

target_include_directories(cputest_gen PRIVATE
        src
        src/osdep
        src/include
        src/threaddep
        src/archivers
)

# The tool deliberately links only a slice of the emulator. Several accessors
# in memory.h are inline-only wrappers around emulator globals (mem_banks,
# special_mem) that this slice does not define; at -O0 the compiler emits them
# as out-of-line calls and the link fails. Optimisation is therefore not a
# preference here but a build requirement, whatever CMAKE_BUILD_TYPE says.
if(MSVC)
    target_compile_options(cputest_gen PRIVATE /O2)
else()
    target_compile_options(cputest_gen PRIVATE -O2)
endif()

# SDL3 supplies the string/char helpers uae/string.h maps the _tcs* macros onto.
if(TARGET SDL3::SDL3)
    set(_CPUTEST_SDL_TARGET SDL3::SDL3)
elseif(TARGET SDL3-static)
    set(_CPUTEST_SDL_TARGET SDL3-static)
elseif(TARGET SDL3)
    set(_CPUTEST_SDL_TARGET SDL3)
else()
    message(FATAL_ERROR "cputest_gen: SDL3 target not found")
endif()

target_link_libraries(cputest_gen PRIVATE ${_CPUTEST_SDL_TARGET} ZLIB::ZLIB)

get_target_property(_CPUTEST_SDL_INCLUDE_DIRS ${_CPUTEST_SDL_TARGET} INTERFACE_INCLUDE_DIRECTORIES)
if(_CPUTEST_SDL_INCLUDE_DIRS)
    target_include_directories(cputest_gen PRIVATE ${_CPUTEST_SDL_INCLUDE_DIRS})
endif()

# A development tool, never shipped: no install() rule on purpose.
message(STATUS "cputest_gen: building the 680x0 CPU tester corpus generator (host tool)")
