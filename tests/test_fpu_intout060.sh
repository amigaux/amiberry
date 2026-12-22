#!/bin/sh
# Behavioral test for the FPSR of an integer FMOVE out on the 68060: an
# out-of-range value that is not an integer sets INEX2 with OPERR. Starts
# headless emulators on a small test Kickstart; see
# tests/fpu_intout060_test.py.
#
# Usage: AMIBERRY_BIN=<path-to-amiberry> tests/test_fpu_intout060.sh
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

exec "$python" "$(dirname "$0")/fpu_intout060_test.py" "$AMIBERRY_BIN"
