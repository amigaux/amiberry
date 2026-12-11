#!/bin/sh
# Behavioral test for the 68040/68060 instruction cache model: physical tags,
# CINV/CPUSH by line, page and all, and no fill at an exception's logical PC.
# Starts headless emulators on a small test Kickstart; see tests/cpu_cache040_test.py.
#
# Usage: AMIBERRY_BIN=<path-to-amiberry> tests/test_cpu_cache040.sh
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

exec "$python" "$(dirname "$0")/cpu_cache040_test.py" "$AMIBERRY_BIN"
