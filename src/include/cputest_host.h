/*
 * Host-build compatibility shims for the UAE 680x0 CPU tester generator.
 *
 * The generator (src/cputest.cpp) is WinUAE code: there TCHAR is wchar_t and
 * the MSVC CRT supplies the wide-character wrappers it calls. Amiberry builds
 * with TCHAR == char on every platform, so the handful of CRT-isms the
 * generator uses have to be mapped onto their narrow-char equivalents.
 *
 * This header is only ever compiled into the optional cputest_gen host tool
 * (cmake -DBUILD_CPUTEST_GEN=ON). Nothing the emulator builds includes it.
 */

#ifndef AMIBERRY_CPUTEST_HOST_H
#define AMIBERRY_CPUTEST_HOST_H

#include "uae/types.h"

#if SIZEOF_TCHAR == 1

#include <cstdarg>
#include <cstdio>
#include <cwchar>
#include <sys/stat.h>
#include <sys/types.h>

/*
 * The generator reports progress and errors with wprintf() throughout. With a
 * narrow TCHAR those format strings are char*, so add an overload rather than
 * touching several hundred call sites.
 */
static inline int wprintf(const char *format, ...)
{
	va_list ap;
	va_start(ap, format);
	const int result = vprintf(format, ap);
	va_end(ap);
	return result;
}

#ifndef _tfopen
#define _tfopen fopen
#endif

/* remove() rather than unlink(): ANSI C, and the generator only deletes files. */
#ifndef _tunlink
#define _tunlink remove
#endif

static inline int cputest_mkdir(const char *path)
{
#ifdef _WIN32
	return mkdir(path);
#else
	return mkdir(path, 0777);
#endif
}

#ifndef _wmkdir
#define _wmkdir cputest_mkdir
#endif

#endif /* SIZEOF_TCHAR == 1 */

#endif /* AMIBERRY_CPUTEST_HOST_H */
