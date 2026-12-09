#!/usr/bin/env bash
set -euo pipefail

# Hardfile writes reach the host file when they complete: compiles the
# production hdf_write_target()/hdf_resize_target() from
# src/osdep/amiberry_hardfile.cpp, writes through them in a child process and
# kills it with SIGKILL straight away. Nothing may be left in a stdio buffer.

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
    source = (ROOT / "src/osdep/amiberry_hardfile.cpp").read_text(encoding="utf-8")
    io = between(source, "static int hdf_seek(", "int get_guid_target(")
    fixture = r'''
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <vector>
#include <signal.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

typedef char TCHAR;
typedef uint8_t uae_u8;
typedef uint64_t uae_u64;
typedef int64_t uae_s64;
#define _T(x) x
#define _fseeki64(x, y, z) fseeko(x, y, z)
#define _ftelli64(x) ftello(x)
#define xmalloc(T, N) static_cast<T*>(malloc(sizeof(T) * (N)))
#define xfree(p) free(p)
#define HDF_HANDLE_ZFILE 2
#define HDF_HANDLE_LINUX 3
#define CACHE_SIZE 16384
struct zfile;
size_t zfile_fread(void *, size_t, size_t, zfile *) { return 0; }
size_t zfile_fwrite(const void *, size_t, size_t, zfile *) { return 0; }
int zfile_fseek(zfile *, uae_s64, int) { return -1; }
uae_s64 zfile_ftell(zfile *) { return -1; }
void write_log(const char *, ...) {}
void gui_message(const char *, ...) {}
struct hardfilehandle { int zfile; struct zfile *zf; FILE *h; };
// Same fields as the production struct that the extracted code uses.
struct hardfiledata {
    struct { int blocksize = 512; bool readonly = false; } ci;
    uae_u64 physsize = 0, offset = 0, virtual_size = 0, cache_offset = 0;
    int handle_valid = 0, cache_valid = 0, drive_empty = 0, dangerous = 0;
    uae_u8 *cache = nullptr;
    TCHAR *emptyname = nullptr;
    hardfilehandle *handle = nullptr;
};
''' + io + r'''
static int failures;
static void expect(bool condition, const char *message) { if (!condition) { std::cerr << message << '\n'; ++failures; } }
static const uae_u64 disk_size = 1024 * 1024;

static std::vector<uae_u8> pattern(int len, int salt)
{
    std::vector<uae_u8> v(len);
    for (int i = 0; i < len; i++)
        v[i] = uae_u8(i * 7 + salt) | 1;
    return v;
}

// Write in a child that is killed as soon as the call returns, like a host
// that loses the emulator process: what the guest saw complete must be in
// the file.
static void killed_after_write(const char *path, uae_u64 offset, int len, int salt)
{
    FILE *f = fopen(path, "w+b");
    std::vector<uae_u8> zero(disk_size);
    fwrite(zero.data(), 1, zero.size(), f);
    fclose(f);
    auto data = pattern(len, salt);
    pid_t pid = fork();
    if (pid == 0) {
        hardfilehandle handle{};
        hardfiledata hfd;
        handle.h = fopen(path, "r+b");
        hfd.handle = &handle;
        hfd.handle_valid = HDF_HANDLE_LINUX;
        hfd.physsize = disk_size;
        hfd.cache = xmalloc(uae_u8, CACHE_SIZE);
        // Read first, as a guest does, so the stream holds a read buffer too.
        uae_u8 block[512];
        hdf_read_target(&hfd, block, offset, sizeof block);
        if (hdf_write_target(&hfd, data.data(), offset, len) != len)
            _exit(2);
        kill(getpid(), SIGKILL);
        _exit(3);
    }
    int status = 0;
    waitpid(pid, &status, 0);
    expect(WIFSIGNALED(status) && WTERMSIG(status) == SIGKILL, "writer did not complete its write");
    std::vector<uae_u8> got(len);
    f = fopen(path, "rb");
    fseeko(f, offset, SEEK_SET);
    expect(fread(got.data(), 1, len, f) == size_t(len), "short read back");
    fclose(f);
    if (got != data) {
        std::cerr << "write of " << len << " bytes at " << offset << " lost after SIGKILL\n";
        ++failures;
    }
}

static void killed_after_resize(const char *path)
{
    FILE *f = fopen(path, "w+b");
    std::vector<uae_u8> zero(disk_size);
    fwrite(zero.data(), 1, zero.size(), f);
    fclose(f);
    pid_t pid = fork();
    if (pid == 0) {
        hardfilehandle handle{};
        hardfiledata hfd;
        handle.h = fopen(path, "r+b");
        hfd.handle = &handle;
        hfd.handle_valid = HDF_HANDLE_LINUX;
        hfd.physsize = disk_size;
        if (!hdf_resize_target(&hfd, disk_size + 65536))
            _exit(2);
        kill(getpid(), SIGKILL);
        _exit(3);
    }
    int status = 0;
    waitpid(pid, &status, 0);
    expect(WIFSIGNALED(status) && WTERMSIG(status) == SIGKILL, "resize did not complete");
    struct stat st;
    expect(stat(path, &st) == 0 && uae_u64(st.st_size) == disk_size + 65536, "resize lost after SIGKILL");
}

int main(int argc, char **argv)
{
    const char *path = argv[argc - 1];
    for (int len : { 512, 1024, 4096 + 512, 16384, 65536 }) {
        killed_after_write(path, 0, len, 1);
        killed_after_write(path, 64 * 512, len, 2);
        killed_after_write(path, 4096 + 512, len, 3);
    }
    killed_after_resize(path);
    if (!failures)
        std::cout << "hardfile write flush: all tests passed\n";
    return failures ? 1 : 0;
}
'''
    with tempfile.TemporaryDirectory(prefix="amiberry-hdf-flush-") as tmp:
        cpp = Path(tmp) / "test.cpp"
        exe = Path(tmp) / "test"
        cpp.write_text(fixture, encoding="utf-8")
        subprocess.run(shlex.split(os.environ.get("CXX", "c++"))
                       + ["-std=c++17", "-Wall", "-Wextra", "-Wno-unused-variable",
                          "-Wno-unused-parameter", "-Wno-unused-function",
                          "-Wno-format", "-Wno-sign-compare", str(cpp), "-o", str(exe)],
                       check=True)
        subprocess.run([str(exe), str(Path(tmp) / "disk.hdf")], check=True)


if __name__ == "__main__":
    main()
PY
