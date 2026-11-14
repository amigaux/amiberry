// Host network device lookup by name (src/osdep/uaenet_sysfs.h), run against
// scratch sysfs-like trees. The TAP enumeration keeps the first
// MAX_TOTAL_NET_DEVICES bridges and TAP devices in directory order; a device
// named in a configuration must be found however far down that order it is.

#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <string>
#include <sys/stat.h>
#include <vector>

#include "uaenet_sysfs.h"

#ifndef MAX_TOTAL_NET_DEVICES
#error "build with -DMAX_TOTAL_NET_DEVICES=<value from src/include/sana2.h>"
#endif

static int failures;

static void expect(bool condition, const char *message)
{
	if (!condition) {
		fprintf(stderr, "FAIL: %s\n", message);
		failures++;
	}
}

static void put(const std::string &path, const char *text)
{
	FILE *f = fopen(path.c_str(), "w");
	if (!f) {
		fprintf(stderr, "cannot write %s: %s\n", path.c_str(), strerror(errno));
		exit(2);
	}
	fputs(text, f);
	fclose(f);
}

static std::string make_if(const std::string &root, const char *name, const char *tun_flags, bool bridge)
{
	std::string dir = root + "/" + name;
	if (mkdir(dir.c_str(), 0755) != 0) {
		fprintf(stderr, "cannot create %s: %s\n", dir.c_str(), strerror(errno));
		exit(2);
	}
	put(dir + "/mtu", "1500\n");
	if (tun_flags)
		put(dir + "/tun_flags", tun_flags);
	if (bridge)
		mkdir((dir + "/bridge").c_str(), 0755);
	return dir;
}

static std::vector<std::string> dir_order(const std::string &root)
{
	std::vector<std::string> names;
	DIR *d = opendir(root.c_str());
	if (!d)
		return names;
	while (struct dirent *e = readdir(d)) {
		if (e->d_name[0] != '.')
			names.push_back(e->d_name);
	}
	closedir(d);
	return names;
}

int main(int argc, char **argv)
{
	if (argc != 2) {
		fprintf(stderr, "usage: %s <scratch directory>\n", argv[0]);
		return 2;
	}
	const std::string many = std::string(argv[1]) + "/many";
	const std::string kinds = std::string(argv[1]) + "/kinds";
	mkdir(many.c_str(), 0755);
	mkdir(kinds.c_str(), 0755);

	// 60 TAP devices; the wanted one is entry 45 in directory order.
	char name[32];
	for (int i = 0; i < 60; i++) {
		snprintf(name, sizeof name, "tap-rig%02d", i);
		make_if(many, name, "0x1002\n", false);
	}
	std::vector<std::string> order = dir_order(many);
	expect(order.size() == 60, "the scratch tree holds 60 devices");
	if (order.size() != 60)
		return 1;
	const std::string wanted = order[44];

	// What the enumeration keeps: the first MAX_TOTAL_NET_DEVICES usable devices.
	bool in_capped = false;
	int kept = 0;
	for (const std::string &n : order) {
		if (kept >= MAX_TOTAL_NET_DEVICES)
			break;
		if (uaenet_sysfs_kind(many.c_str(), n.c_str()) == UAENET_SYSFS_NONE)
			continue;
		kept++;
		if (n == wanted)
			in_capped = true;
	}
	expect(kept == MAX_TOTAL_NET_DEVICES, "the capped scan stops at MAX_TOTAL_NET_DEVICES");
	expect(!in_capped, "entry 45 is outside the capped scan");

	// A lookup by name finds it regardless.
	expect(uaenet_sysfs_kind(many.c_str(), wanted.c_str()) == UAENET_SYSFS_TAP, "entry 45 is found by name as a TAP device");
	expect(uaenet_sysfs_mtu(many.c_str(), wanted.c_str()) == 1500, "entry 45 has its MTU");
	expect(uaenet_sysfs_kind(many.c_str(), order[59].c_str()) == UAENET_SYSFS_TAP, "the last entry is found by name");
	expect(uaenet_sysfs_kind(many.c_str(), "tap-rig99") == UAENET_SYSFS_NONE, "a missing device is not found");
	expect(uaenet_sysfs_mtu(many.c_str(), "tap-rig99") == -1, "a missing device has no MTU");

	// Names that cannot be an interface are refused, including path tricks.
	make_if(kinds, "tap0", "0x1002\n", false);
	const char *bad[] = { "", ".", "..", "../kinds/tap0", "kinds/tap0", "tap0123456789abc", nullptr };
	for (int i = 0; bad[i]; i++)
		expect(uaenet_sysfs_kind(argv[1], bad[i]) == UAENET_SYSFS_NONE, "an invalid name is refused");
	expect(uaenet_sysfs_kind(argv[1], nullptr) == UAENET_SYSFS_NONE, "a null name is refused");
	expect(uaenet_sysfs_valid_name("tap0123456789ab"), "a 15-character name is valid");

	// Classification.
	make_if(kinds, "br0", nullptr, true);
	make_if(kinds, "br1", "0x1002\n", true);
	make_if(kinds, "tun0", "0x1001\n", false);
	make_if(kinds, "eth0", nullptr, false);
	make_if(kinds, "junk0", "zz\n", false);
	expect(uaenet_sysfs_kind(kinds.c_str(), "tap0") == UAENET_SYSFS_TAP, "IFF_TAP is a TAP device");
	expect(uaenet_sysfs_kind(kinds.c_str(), "br0") == UAENET_SYSFS_BRIDGE, "a bridge directory is a bridge");
	expect(uaenet_sysfs_kind(kinds.c_str(), "br1") == UAENET_SYSFS_BRIDGE, "a bridge wins over tun_flags");
	expect(uaenet_sysfs_kind(kinds.c_str(), "tun0") == UAENET_SYSFS_NONE, "a TUN device is not a TAP device");
	expect(uaenet_sysfs_kind(kinds.c_str(), "eth0") == UAENET_SYSFS_NONE, "a plain interface is neither");
	expect(uaenet_sysfs_kind(kinds.c_str(), "junk0") == UAENET_SYSFS_NONE, "unreadable tun_flags is neither");

	if (failures)
		return 1;
	printf("uaenet_sysfs_test: all tests passed (entry 45 of 60: %s)\n", wanted.c_str());
	return 0;
}
