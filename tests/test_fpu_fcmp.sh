#!/bin/sh
# Behavioral test for the FCMP/FTST condition codes on infinities, zeros and
# NaN. Starts headless emulators on a small test Kickstart; see
# tests/fpu_fcmp_test.py.
#
# Usage: AMIBERRY_BIN=<path-to-amiberry> tests/test_fpu_fcmp.sh
# Optional: AMIBERRY_BASELINE_BIN=<another amiberry> also lists the cases
# whose results differ from that binary's.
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

exec "$python" "$(dirname "$0")/fpu_fcmp_test.py" "$AMIBERRY_BIN"
