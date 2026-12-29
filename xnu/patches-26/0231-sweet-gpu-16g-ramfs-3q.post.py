#!/usr/bin/env python3
"""0231: stop k518's 427 s compositor stall: bigger v2 IOVA window + ramfs headroom.

k518 log evidence (D:\\iOS\\k518_full.log):
  * at 427.268 s ArcturusEngine[backboardd] refused every new IOSurface texture
    with ENOSPC; disassembly of its NativeAdrenoTransport shows the errno comes
    from allocIova() failing, not from IOSurfaceCreate/BoImport: the 4 GB v2
    window (WIN_SIZE=4 GiB) filled with live surface-import IOVAs after ~444
    9.2 MB 1080x2256 imports (surface IDs 1..768);
  * 3.7 s later ramfs hit its 226816/226816 page cap (max_mem/2 = 3.716 GB)
    and clonefile/process startup started failing as well.

Keep the window well inside the 39-bit GPU VA space:
  WIN_BASE 0x1000000000 (64 GB), WIN_SIZE 16 GiB, WIN_COUNT 24
  -> top = 64 + 384 = 448 GB < 512 GB.
Also let the page-table arena try 128 MB (fallback still halves down to 8 MB,
so a tight boot keeps the k518 64 MB or less).
Give /private/var ramfs 3/4 of memory as a ceiling (max usage is still on
demand; k518 needed >3.716 GB by 431 s).
"""
from pathlib import Path


def read(p):
    return Path(p).read_text()


def replace_once(path, old, new):
    p = Path(path)
    s = p.read_text()
    n = s.count(old)
    if n != 1:
        raise SystemExit(f"0231: {path}: anchor count={n} != 1: {old[:100]!r}")
    p.write_text(s.replace(old, new, 1))


# --- v2 GPU IOVA windows: 4 GB x 64 -> 16 GB x 24 (448 GB top, 39-bit safe) ---
replace_once(
    "bsd/dev/sweet_gpu.c",
    "#define WIN_SIZE        0x100000000ULL\n#define WIN_COUNT       64\n",
    "#define WIN_SIZE        0x400000000ULL\t/* 0231: 16 GiB per v2 client */\n"
    "#define WIN_COUNT       24\t\t/* 0231: 24 clients -> 448 GB top, < 512 GB (39-bit) */\n",
)
replace_once(
    "bsd/dev/sweet_gpu.c",
    "\t\t\t*base = WIN_BASE + n * WIN_SIZE;\n\t\t\t*size = WIN_SIZE;\n\t\t\treturn 0;\n",
    "\t\t\t*base = WIN_BASE + n * WIN_SIZE;\n\t\t\t*size = WIN_SIZE;\n"
    "\t\t\ta6_log(\"sweet_gpu: v2 window %llu MB at %#llx\\n\",\n"
    "\t\t\t    (unsigned long long)(WIN_SIZE >> 20), (unsigned long long)*base);\n"
    "\t\t\treturn 0;\n",
)

# --- page-table arena: try 128 MB; 0230's fallback loop still halves to 8 MB ---
replace_once(
    "bsd/dev/sweet_gpu.c",
    "#define PT_EXTRA_SIZE   0x4000000ULL\t/* 0230: page-table arena 64 MB (16384 tables = 32 GB VA) */\n",
    "#define PT_EXTRA_SIZE   0x8000000ULL\t/* 0231: try 128 MB (32768 tables = 64 GB VA); halving fallback */\n",
)

# --- /private/var ramfs ceiling: max_mem/2 = 3.716 GB hit at 431 s in k518 -> 3/4 ---
replace_once(
    "bsd/miscfs/ramfs/ramfs.c",
    "\trm->rm_max_pages = (max_mem / 2) / PAGE_SIZE;\n",
    "\trm->rm_max_pages = (max_mem * 3 / 4) / PAGE_SIZE;\t/* 0231: 3/4 RAM ceiling; k518 hit /2 at 431 s */\n",
)
print("0231: v2 window 16 GB x 24, page-table arena try 128 MB, ramfs ceiling 3/4 RAM")
