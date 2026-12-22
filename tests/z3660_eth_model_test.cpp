#include "z3660_eth_model.h"

#include <cassert>
#include <cstdint>
#include <vector>

using z3660_eth::Backlog;

namespace {

std::vector<uint8_t> ring(z3660_eth::rx_slots * z3660_eth::frame_size);

Backlog fresh()
{
    Backlog b;
    b.frames = ring.data();
    b.reset();
    return b;
}

void frame(Backlog &b, uint8_t tag, int len = 64)
{
    std::vector<uint8_t> f(len, tag);
    b.receive(f.data(), len);
}

uint16_t serial_at(const Backlog &b, int slot)
{
    const uint8_t *s = b.slot(slot);
    return static_cast<uint16_t>((s[2] << 8) | s[3]);
}

// the driver's drain: release every stored frame
void drain(Backlog &b)
{
    while (b.backlog > 0)
        b.release();
}

void ticks(Backlog &b, unsigned n)
{
    for (unsigned i = 0; i < n; ++i)
        b.tick();
}

// Polled operation: the interrupt never comes up.
void test_polled_never_raises()
{
    Backlog b = fresh();
    b.config_write(0);
    for (int i = 0; i < 5; ++i)
        frame(b, i);
    ticks(b, 1000);
    assert(b.int_status() == 0 && !b.eth);
    b.release();
    ticks(b, 1000);
    assert(b.int_status() == 0 && b.raised == 0);
    assert(b.rx_offset() == z3660_eth::frame_size);
}

// Slot layout: [len.w][serial.w][frame], short frames padded to 60.
void test_slot_layout()
{
    Backlog b = fresh();
    frame(b, 0xab, 42);
    const uint8_t *s = b.slot(0);
    assert(((s[0] << 8) | s[1]) == 60);
    assert(serial_at(b, 0) == 1);
    assert(s[4] == 0xab && s[4 + 41] == 0xab && s[4 + 42] == 0);
}

// The module's level-6 path: enable, INT6 on a frame, CONFIG 0 acknowledges
// and masks, drain, enable again.
void test_int6_disable_ack_sequence()
{
    Backlog b = fresh();
    b.config_write(z3660_eth::config_enable);
    assert(!b.eth);
    frame(b, 1);
    b.tick();							// eth_rxkick: the next pass raises it
    assert(b.eth && b.int_status() == z3660_eth::int_eth && b.raised == 1);
    b.config_write(0);					// ZZ_CONFIG_DISABLE
    assert(!b.eth && b.int_status() == 0);
    frame(b, 2);						// arrives while masked
    ticks(b, 100);
    assert(!b.eth);
    drain(b);
    assert(!b.eth);						// no reraise while disabled
    b.config_write(z3660_eth::config_enable);
    ticks(b, 100);
    assert(!b.eth);						// empty backlog: nothing to say
    frame(b, 3);
    b.tick();
    assert(b.eth && b.raised == 2);
}

// The static path: 8|16 acknowledges and keeps the interrupt enabled.
void test_ack_reraise_and_nag()
{
    Backlog b = fresh();
    b.config_write(z3660_eth::config_enable);
    frame(b, 1);
    frame(b, 2);
    frame(b, 3);
    b.tick();
    assert(b.eth);
    b.config_write(z3660_eth::config_ack | z3660_eth::config_ack_eth);
    assert(!b.eth && b.enabled);
    b.config_write(z3660_eth::config_ack);	// ack without the ETH bit: no-op
    b.release();						// frames remain: eth_reraise
    assert(b.eth);
    b.config_write(z3660_eth::config_ack | z3660_eth::config_ack_eth);
    // frames still waiting: the nag raises it again within its period
    for (unsigned i = 0; i < z3660_eth::nag_lines + 1 && !b.eth; ++i)
        b.tick();
    assert(b.eth);
    // draining does not drop it; only the acknowledge does
    drain(b);
    assert(b.eth);
    b.config_write(z3660_eth::config_ack | z3660_eth::config_ack_eth);
    ticks(b, 1000);
    assert(!b.eth);
}

// A frame into a full backlog is dropped but has used a serial.
void test_full_backlog_consumes_serial()
{
    Backlog b = fresh();
    for (int i = 0; i < z3660_eth::rx_slots; ++i)
        frame(b, i);
    assert(b.backlog == z3660_eth::rx_slots);
    assert(serial_at(b, z3660_eth::rx_slots - 1) == 32);
    frame(b, 0xee);						// the 33rd
    assert(b.backlog == z3660_eth::rx_slots && b.dropped == 1);
    assert(b.serial == 33);
    for (int i = 0; i < z3660_eth::rx_slots; ++i)
        assert(serial_at(b, i) == i + 1);	// stored frames untouched
    drain(b);
    assert(b.backlog == 0 && serial_at(b, 0) == 32);	// released serial copied
    frame(b, 0x34);
    assert(serial_at(b, 0) == 34);		// the driver sees 32 -> 34: one drop
    assert(b.stored == 33 && b.dropped == 1);
}

void test_reset()
{
    Backlog b = fresh();
    b.config_write(z3660_eth::config_enable);
    frame(b, 1);
    b.tick();
    assert(b.eth);
    b.reset();
    assert(!b.eth && !b.enabled && b.backlog == 0 && b.serial == 0);
    assert(serial_at(b, 0) == 0);
}

} // namespace

int main()
{
    test_polled_never_raises();
    test_slot_layout();
    test_int6_disable_ack_sequence();
    test_ack_reraise_and_nag();
    test_full_backlog_consumes_serial();
    test_reset();
    return 0;
}
