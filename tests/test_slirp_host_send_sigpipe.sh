#!/usr/bin/env bash
set -euo pipefail

# slirp writes to a host TCP socket whose peer has gone away: compiles the
# production sbappend()/sbappendsb() from src/slirp/sbuf.cpp and
# sosendoob()/sowrite()/so_nosigpipe() from src/slirp/socket.cpp, points them
# at a loopback socket whose peer has reset or that slirp has shut down, and
# runs each case in a child with the default SIGPIPE action. The writes must
# fail with an error that tears the connection down; SIGPIPE would end the
# emulator.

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
    header = (ROOT / "src/slirp/socket.h").read_text(encoding="utf-8")
    sbuf = (ROOT / "src/slirp/sbuf.cpp").read_text(encoding="utf-8")
    socket = (ROOT / "src/slirp/socket.cpp").read_text(encoding="utf-8")
    flag = between(header, "#ifdef MSG_NOSIGNAL", "#endif") + "#endif\n"
    eagain = between(socket, "#ifdef _WIN32\n#define IS_EAGAIN", "void so_init")
    append = between(sbuf, "void sbappend(struct socket *so, struct mbuf *m)", "/*\n * Copy data from sbuf")
    write = between(socket, "int sosendoob(struct socket *so)", "/*\n * recvfrom() a UDP socket")
    nosigpipe = socket[socket.index("void so_nosigpipe(SLIRP_SOCKET s)"):]
    fixture = r'''
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <netinet/in.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <unistd.h>
#include <arpa/inet.h>

typedef unsigned int u_int;
#define SLIRP_SOCKET int
#define WSAGetLastError() (int)(errno)
#define DEBUG_CALL(x)
#define DEBUG_ARG(x, y)
#define DEBUG_MISC(x)
#define DEBUG_ERROR(x)
''' + flag + eagain + r'''
// Same fields as the production structs that the extracted code uses.
struct sbuf { u_int sb_cc, sb_datalen; char *sb_wptr, *sb_rptr, *sb_data; };
struct mbuf { char *m_data; size_t m_len; };
struct socket { int s; int so_urgc; int so_state; sbuf so_rcv; };
struct tcpcb { int closed; };
#define SS_NOFDREF 0x001
#define SS_ISFCONNECTING 0x002
#define SS_ISFCONNECTED 0x004
#define SS_FCANTRCVMORE 0x008
#define SS_FCANTSENDMORE 0x010
#define SS_FWDRAIN 0x040

static tcpcb the_tcpcb;
static int cantsendmore_calls, mbufs_live;
#define sototcpcb(so) (&the_tcpcb)
static void tcp_sockclosed(tcpcb *tp) { tp->closed++; }
// As production: FIN to the host peer, then the state change.
static void sofcantsendmore(struct socket *so)
{
    cantsendmore_calls++;
    if ((so->so_state & SS_NOFDREF) == 0)
        shutdown(so->s, SHUT_WR);
    so->so_state &= ~SS_ISFCONNECTING;
    if (so->so_state & SS_FCANTRCVMORE)
        so->so_state = SS_NOFDREF;
    else
        so->so_state |= SS_FCANTSENDMORE;
}
static void m_free(mbuf *m) { mbufs_live--; free(m->m_data); free(m); }
static mbuf *m_with(size_t len, char fill)
{
    mbuf *m = static_cast<mbuf *>(malloc(sizeof(mbuf)));
    m->m_data = static_cast<char *>(malloc(len));
    memset(m->m_data, fill, len);
    m->m_len = len;
    mbufs_live++;
    return m;
}
void sbappendsb(struct sbuf *sb, struct mbuf *m);
int sosendoob(struct socket *so);
''' + append + write + nosigpipe + r'''
static int failures;
static void expect(bool condition, const char *message) { if (!condition) { std::cerr << message << '\n'; ++failures; } }

// A connected loopback pair: slirp's host socket and the host client.
static void tcp_pair(int &host, int &client)
{
    int listener = socket(AF_INET, SOCK_STREAM, 0);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t len = sizeof(addr);
    if (listener < 0 || bind(listener, (sockaddr *)&addr, sizeof(addr)) != 0 || listen(listener, 1) != 0
        || getsockname(listener, (sockaddr *)&addr, &len) != 0) {
        perror("listener");
        exit(2);
    }
    client = socket(AF_INET, SOCK_STREAM, 0);
    if (client < 0 || connect(client, (sockaddr *)&addr, sizeof(addr)) != 0) {
        perror("connect");
        exit(2);
    }
    host = accept(listener, nullptr, nullptr);
    if (host < 0) {
        perror("accept");
        exit(2);
    }
    close(listener);
    so_nosigpipe(host);
}

static void client_resets(int client)
{
    linger l{1, 0};
    setsockopt(client, SOL_SOCKET, SO_LINGER, &l, sizeof(l));
    close(client);
    usleep(20000);
}

enum peer { PEER_RESET, PEER_CLOSED, SLIRP_SHUT };

// Child exit codes: 0 all as expected, 10+ which expectation failed.
static int run_case(peer how, bool urgent)
{
    signal(SIGPIPE, SIG_DFL);
    int host, client;
    tcp_pair(host, client);
    static char data[65536];
    struct socket so{};
    so.s = host;
    so.so_state = SS_ISFCONNECTED;
    so.so_rcv.sb_data = so.so_rcv.sb_rptr = so.so_rcv.sb_wptr = data;
    so.so_rcv.sb_datalen = sizeof(data);
    if (how == PEER_RESET) {
        client_resets(client);
    } else if (how == PEER_CLOSED) {
        // The host client closes while the guest is still sending: the first
        // write draws the reset, the ones after it would raise SIGPIPE.
        close(client);
        usleep(20000);
    } else {
        sofcantsendmore(&so);
        cantsendmore_calls = 0;
    }
    if (urgent)
        so.so_urgc = 16;
    // The guest keeps sending: tcp_input hands every segment to sbappend.
    for (int i = 0; i < 8; i++) {
        sbappend(&so, m_with(1024, 'a' + i));
        usleep(5000);
    }
    if (mbufs_live != 0)
        return 10;
    if (so.so_rcv.sb_cc == 0 && how != SLIRP_SHUT)
        return 11;
    // The main loop drains so_rcv while the socket can still send.
    int rounds = 0;
    while ((so.so_state & (SS_FCANTSENDMORE | SS_ISFCONNECTED)) == SS_ISFCONNECTED && so.so_rcv.sb_cc) {
        int r = sowrite(&so);
        if (r < 0)
            break;
        if (++rounds > 100)
            return 12; // a write loop that never ends
        usleep(5000);
    }
    if (how != SLIRP_SHUT) {
        if (cantsendmore_calls != 1 || the_tcpcb.closed != 1)
            return 13; // the connection was not torn down exactly once
        if (!(so.so_state & SS_FCANTSENDMORE))
            return 14;
    }
    close(host);
    return 0;
}

static void check(const char *name, peer how, bool urgent)
{
    fflush(nullptr);
    pid_t pid = fork();
    if (pid == 0)
        _exit(run_case(how, urgent));
    int status = 0;
    waitpid(pid, &status, 0);
    if (WIFSIGNALED(status)) {
        std::cerr << name << ": killed by signal " << WTERMSIG(status)
                  << (WTERMSIG(status) == SIGPIPE ? " (SIGPIPE)" : "") << '\n';
        ++failures;
    } else {
        expect(WIFEXITED(status) && WEXITSTATUS(status) == 0, name);
        if (WIFEXITED(status) && WEXITSTATUS(status))
            std::cerr << "  expectation " << WEXITSTATUS(status) << " failed\n";
    }
}

int main()
{
    check("host peer reset, guest keeps sending", PEER_RESET, false);
    check("host peer closed, guest keeps sending", PEER_CLOSED, false);
    check("host side shut down by slirp, guest keeps sending", SLIRP_SHUT, false);
    check("host peer reset, urgent data", PEER_RESET, true);
    check("host side shut down by slirp, urgent data", SLIRP_SHUT, true);
    if (!failures)
        std::cout << "slirp host send SIGPIPE: all tests passed\n";
    return failures ? 1 : 0;
}
'''
    with tempfile.TemporaryDirectory(prefix="amiberry-slirp-sigpipe-") as tmp:
        cpp = Path(tmp) / "test.cpp"
        exe = Path(tmp) / "test"
        cpp.write_text(fixture, encoding="utf-8")
        subprocess.run(shlex.split(os.environ.get("CXX", "c++"))
                       + ["-std=c++17", "-Wall", "-Wextra", "-Wno-unused-variable",
                          "-Wno-unused-parameter", "-Wno-unused-function",
                          "-Wno-unused-but-set-variable", "-Wno-sign-compare",
                          str(cpp), "-o", str(exe)],
                       check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    main()
PY
