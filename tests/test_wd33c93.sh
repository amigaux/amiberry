#!/bin/sh
# Behavioral test for the A3000 onboard SCSI (WD33C93 + SDMAC): reads from
# a disk and a CD, a count overrun, an injected bus free (wd33c93_busfree)
# and DMA to memory that does not take it (dmac_nodma). Starts headless
# emulators on a small test Kickstart; see
# tests/wd33c93_test.py.
#
# Usage: AMIBERRY_BIN=<path-to-amiberry> tests/test_wd33c93.sh
# Optional: AMIBERRY_BASELINE_BIN=<another amiberry> also reports that
# binary's results (informational).
set -eu

if [ -z "${AMIBERRY_BIN:-}" ]; then
	echo "AMIBERRY_BIN is not set" >&2
	exit 1
fi

python=""
for candidate in python3 python; do
	if command -v "$candidate" > /dev/null 2>&1 && "$candidate" -c '' > /dev/null 2>&1; then
		python="$candidate"
		break
	fi
done
if [ -z "$python" ]; then
	echo "python3 is required" >&2
	exit 1
fi

exec "$python" "$(dirname "$0")/wd33c93_test.py" "$AMIBERRY_BIN"
