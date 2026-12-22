#ifndef AMIBERRY_Z3660_ETH_MODEL_H
#define AMIBERRY_Z3660_ETH_MODEL_H

/*
 * The Z3660 firmware's ethernet receive backlog and its ETH interrupt, as the
 * Amiga sees them (firmware ethernet.c and rtg/rtg.c, built with ETH_RXRING
 * and the default ethernet keys: eth_taildrop, eth_rxkick and eth_reraise on).
 * No emulator state: z3660_scsi.cpp feeds it host frames and register
 * accesses, and the host test drives it directly.
 *
 * Backlog. Frames are stored at slot[backlog] as [len.w][serial.w][frame].
 * The serial is a 16-bit count of every frame the GEM delivers, taken before
 * the free-slot check, so a frame dropped on a full backlog still uses one
 * and the Amiga sees a gap. Slots are not freed one by one: the backlog only
 * restarts at slot 0 once the Amiga has released every stored frame, and the
 * released frame's serial is then copied into slot 0.
 *
 * Interrupt. CONFIG bit 3 is an acknowledge (bit 4 clears ETH), otherwise
 * bit 0 enables the ETH interrupt and a write without it clears ETH. ETH is
 * raised, only while enabled:
 *   - by the nag: once per nag period while frames wait in the backlog
 *     (rtg.c ethernet_thread, about 1 ms of main-loop passes on the board);
 *   - at once when a frame lands in an empty backlog (eth_rxkick);
 *   - at once when a release leaves frames in the backlog (eth_reraise).
 * ETH stays up, and INT6 with it, until acknowledged or disabled; draining
 * the backlog does not drop it.
 */

#include <cstdint>
#include <cstring>

namespace z3660_eth {

constexpr unsigned frame_size = 2048;
constexpr unsigned rx_pad = 4;			/* [len.w][serial.w] slot header */
constexpr int rx_slots = 32;			/* FRAME_MAX_BACKLOG with ETH_RXRING */
constexpr int min_frame = 60;
constexpr int max_frame = 1518;
constexpr uint32_t int_eth = 1;			/* INT_STATUS bit */
constexpr uint32_t config_enable = 1;
constexpr uint32_t config_ack = 8;
constexpr uint32_t config_ack_eth = 16;
/* nag period in emulated lines: the firmware counts main-loop passes
 * (1500), about 1 ms on the board; 16 PAL lines are 1.02 ms */
constexpr unsigned nag_lines = 16;

struct Backlog {
	uint8_t *frames = nullptr;			/* rx_slots * frame_size bytes */
	int backlog = 0;					/* frames_backlog */
	int consumed = 0;					/* frames_received_from_backlog */
	uint16_t serial = 0;				/* frame_serial */
	bool enabled = false;				/* interrupt_enabled_ethernet */
	bool eth = false;					/* amiga_interrupts & ETH: INT6 */
	unsigned nag = 0;					/* eth_backlog_nag_counter */
	uint32_t stored = 0, dropped = 0, raised = 0;

	uint8_t *slot(int n) const { return frames + n * frame_size; }

	void reset()
	{
		if (frames)
			std::memset(frames, 0, rx_slots * frame_size);
		backlog = consumed = 0;
		serial = 0;
		enabled = eth = false;
		nag = 0;
	}

	void raise()
	{
		if (!eth)
			raised++;
		eth = true;
	}

	/* xEmacPsRecvHandler, one frame the GEM accepted (len <= max_frame).
	 * Returns false when the backlog was full and the frame is dropped. */
	bool receive(const uint8_t *data, int len)
	{
		serial++;
		if (backlog >= rx_slots) {
			dropped++;
			return false;
		}
		uint8_t *s = slot(backlog);
		int flen = len < min_frame ? min_frame : len;
		std::memcpy(s + rx_pad, data, len);
		if (flen > len)
			std::memset(s + rx_pad + len, 0, flen - len);
		s[0] = flen >> 8;
		s[1] = flen & 0xff;
		s[2] = serial >> 8;
		s[3] = serial & 0xff;
		backlog++;
		stored++;
		if (backlog == 1 && enabled)
			nag = nag_lines + 1;		/* eth_rxkick */
		return true;
	}

	/* ethernet_thread, once per emulated line */
	void tick()
	{
		if (enabled && backlog > 0)
			nag++;
		if (nag > nag_lines) {
			nag = 0;
			raise();
		}
	}

	/* ETH_RX write: ethernet_receive_frame() */
	void release()
	{
		if (backlog > 0) {
			uint8_t *old = slot(consumed);
			consumed++;
			if (consumed >= backlog) {
				uint8_t s2 = old[2], s3 = old[3];
				backlog = consumed = 0;
				slot(0)[2] = s2;
				slot(0)[3] = s3;
			} else if (enabled) {
				raise();				/* eth_reraise */
			}
		} else {
			consumed = 0;
		}
	}

	/* CONFIG write: rtg.c REG_ZZ_CONFIG */
	void config_write(uint32_t v)
	{
		if (v & config_ack) {
			if (v & config_ack_eth)
				eth = false;
		} else {
			enabled = (v & config_enable) != 0;
			if (!enabled)
				eth = false;
		}
	}

	uint32_t int_status() const { return eth ? int_eth : 0; }
	uint32_t rx_offset() const { return consumed * frame_size; }
};

} // namespace z3660_eth

#endif
