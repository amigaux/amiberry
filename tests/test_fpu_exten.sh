#!/bin/sh
# Behavioral test for the extended-precision load and store conversions
# (FMOVE.X, FMOVEM.X) of infinities, NaNs, zeros, a denormal and normal
# values. Starts headless emulators on a small test Kickstart; see
# tests/fpu_exten_test.py.
#
# Usage: AMIBERRY_BIN=<path-to-amiberry> tests/test_fpu_exten.sh
# Optional: AMIBERRY_BASELINE_BIN=<another amiberry> also lists the values
# that differ from that binary's.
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

exec "$python" "$(dirname "$0")/fpu_exten_test.py" "$AMIBERRY_BIN"
