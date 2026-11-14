#!/bin/sh
set -eu

# Network device lookup by name against a scratch sysfs-like tree; the host's
# own network configuration is not read.

cxx=${CXX:-c++}
work=$(mktemp -d "${TMPDIR:-/tmp}/uaenet_sysfs_test.XXXXXX")
trap 'rm -rf "$work"' EXIT

cap=$(sed -n 's/^#define MAX_TOTAL_NET_DEVICES \([0-9][0-9]*\).*/\1/p' src/include/sana2.h)
"$cxx" -std=c++17 -Wall -Wextra -Werror -Isrc/osdep -DMAX_TOTAL_NET_DEVICES="$cap" \
	-o "$work/test" tests/uaenet_sysfs_test.cpp
"$work/test" "$work"
