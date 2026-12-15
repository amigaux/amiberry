#!/bin/sh
# Behavioral test for the 68040 FSAVE frame of an integer FMOVE OPERR:
# FPTEMP carries the conversion image the M68040 FPSP stores the result
# from. Starts headless emulators on a small test Kickstart; see
# tests/fpu_operr040_test.py.
#
# Usage: AMIBERRY_BIN=<path-to-amiberry> tests/test_fpu_operr040.sh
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

exec "$python" "$(dirname "$0")/fpu_operr040_test.py" "$AMIBERRY_BIN"
