#!/usr/bin/env python3
"""0178: enlarge the arm64 shared region from 6 GiB to 8 GiB (iOS 27 dyld cache).

Context: on iOS 27.2.1 the split dyld shared cache spans
0x180000000 .. 0x310254000 (last subcache dyldlinkedit maps
0x2e6a10000 size 0x29844000).  With SHARED_REGION_SIZE_ARM64 = 0x180000000
the shared region ends at 0x300000000, so dyld's
shared_region_map_and_slide_np() for that mapping fails with
KERN_INVALID_ADDRESS (vm_shared_region_map_file() failed kr=0x1), and
launchd dies with "dyld cache '(null)' not loaded".

Bump SHARED_REGION_SIZE_ARM64 to 0x200000000ULL (region ends 0x380000000).
SHARED_REGION_NESTING_SIZE_ARM64 aliases this macro, so nesting moves too.
Static asserts in osfmk/arm64/sptm/pmap/pmap.c (and osfmk/arm/pmap/pmap.c):
  ARM64_MIN_MAX_ADDRESS = 0x180000000 + 0x200000000 + 0x20000000 = 0x3a0000000
  ARM64_MAX_OFFSET_DEVICE_LARGE  = 0x3a0000000 + 0x138000000 = 0x4d8000000
both stay below MACH_VM_MAX_ADDRESS (0xfc0000000 / 0x7ffffe000000).
"""
import pathlib
import re
import sys

p = pathlib.Path("osfmk/mach/shared_region.h")
if not p.exists():
    print(f"0178: missing {p}")
    sys.exit(1)
s = p.read_text()
if "/* 0178: 8GiB shared region for iOS 27 dyld cache */" in s:
    print(f"0178: {p} already patched")
else:
    pat = re.compile(r"^(#define\s+SHARED_REGION_SIZE_ARM64\s+)0x180000000ULL\b", re.M)
    m = pat.search(s)
    if not m:
        print("0178: anchor not found")
        sys.exit(1)
    s = s[:m.start()] + m.group(1) + "0x200000000ULL /* 0178: 8GiB shared region for iOS 27 dyld cache */" + s[m.end():]
    p.write_text(s)
    print(f"0178: patched {p}")

print("0178: done")