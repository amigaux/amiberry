#ifndef AMIBERRY_UAENET_SYSFS_H
#define AMIBERRY_UAENET_SYSFS_H

// Classification of host network interfaces through the sysfs net class
// directory (normally /sys/class/net). The directory is a parameter so that
// the lookup can be tested against a scratch tree.

#include <cstdio>
#include <cstring>
#include <sys/stat.h>

#define UAENET_SYSFS_NET "/sys/class/net"

enum uaenet_sysfs_kind_t {
	UAENET_SYSFS_NONE = 0,
	UAENET_SYSFS_TAP = 1,
	UAENET_SYSFS_BRIDGE = 2
};

// A host interface name: 1..15 characters (IFNAMSIZ - 1), not "." or "..",
// no '/'. Anything else cannot name an entry of the net class directory.
inline bool uaenet_sysfs_valid_name(const char *name)
{
	if (!name || !name[0])
		return false;
	size_t len = strlen(name);
	if (len > 15)
		return false;
	if (!strcmp(name, ".") || !strcmp(name, ".."))
		return false;
	return strchr(name, '/') == nullptr;
}

// Builds root/name/leaf; false if it does not fit.
inline bool uaenet_sysfs_path(char *buf, size_t size, const char *root, const char *name, const char *leaf)
{
	int n = snprintf(buf, size, "%s/%s/%s", root, name, leaf);
	return n > 0 && static_cast<size_t>(n) < size;
}

// Returns whether interface `name` under `root` is a bridge, a TAP device
// (tun_flags has IFF_TAP), or neither. A bridge wins, as in the enumeration.
// Looks the name up directly, so it does not depend on the number of other
// interfaces or on their order in the directory.
inline int uaenet_sysfs_kind(const char *root, const char *name)
{
	if (!uaenet_sysfs_valid_name(name))
		return UAENET_SYSFS_NONE;
	char path[512];
	struct stat st;
	if (uaenet_sysfs_path(path, sizeof path, root, name, "bridge")
		&& stat(path, &st) == 0 && S_ISDIR(st.st_mode))
		return UAENET_SYSFS_BRIDGE;
	if (!uaenet_sysfs_path(path, sizeof path, root, name, "tun_flags"))
		return UAENET_SYSFS_NONE;
	FILE *f = fopen(path, "r");
	if (!f)
		return UAENET_SYSFS_NONE;
	unsigned int flags = 0;
	if (fscanf(f, "%x", &flags) != 1)
		flags = 0;
	fclose(f);
	return (flags & 0x0002) ? UAENET_SYSFS_TAP : UAENET_SYSFS_NONE;  // IFF_TAP
}

// Reads the MTU of interface `name` under `root`, or returns -1.
inline long uaenet_sysfs_mtu(const char *root, const char *name)
{
	char path[512];
	if (!uaenet_sysfs_valid_name(name) || !uaenet_sysfs_path(path, sizeof path, root, name, "mtu"))
		return -1;
	FILE *f = fopen(path, "r");
	if (!f)
		return -1;
	long val = 0;
	if (fscanf(f, "%ld", &val) != 1)
		val = -1;
	fclose(f);
	return val;
}

#endif
