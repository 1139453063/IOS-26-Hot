#!/usr/bin/env python3
"""0230: enlarge the GPU page-table arena after the iOS 27 wallpaper storm.

sweet_gpu.c gave the 4 GB Turnip windows only 0x800000 bytes (2048 extra
4 KB page tables = 4 GB of 2 MB VA regions) on top of the pool's 254 tables.
iOS 27 launches five v2_turnip clients (backboardd, SpringBoard,
iconservicesagent, WidgetRenderer_Default, MercuryPosterExtension) at once;
after a few hundred MB of BO mappings spread over their windows the arena
hits 0x111cc00000 and logs

    SWEET GPU: map: no page table for 111cc00000 (arena full, or a block there)
    ArcturusEngine[iconservicesagent]: refused: a texture ... No space left on device

turning every later texture allocation into kIOReturnNoMemory and crashing the
poster extensions in a loop (169 fatal signals in the stage514 snapshot).
Allocate 64 MB (16384 page tables = 32 GB of 2 MB regions), halving down to
8 MB if contiguous memory is tight, and report the actual size plus the table
count when a mapping still fails.
"""
from pathlib import Path

p = Path("bsd/dev/sweet_gpu.c")
s = p.read_text()
if "0230: page-table arena 64 MB" in s:
    print("0230: already applied")
    raise SystemExit(0)


def sub(old, new, count=1):
    global s
    n = s.count(old)
    if n != count:
        raise SystemExit(f"0230: anchor count={n} != {count}: {old[:80]!r}")
    s = s.replace(old, new, count)


sub(
    "#define PT_EXTRA_SIZE   0x800000ULL\n",
    "#define PT_EXTRA_SIZE   0x4000000ULL\t/* 0230: page-table arena 64 MB (16384 tables = 32 GB VA) */\n"
    "static uint64_t pt_extra_size;\n",
)

sub(
    "\t       (pt_kva && pa >= pt_pa && pa + len <= pt_pa + PT_EXTRA_SIZE);\n",
    "\t       (pt_kva && pa >= pt_pa && pa + len <= pt_pa + pt_extra_size);\n",
)

sub(
    "\treturn pt_kva && (n + 1) * 0x1000ULL <= PT_EXTRA_SIZE ? pt_pa + n * 0x1000ULL : 0;\n",
    "\treturn pt_kva && (n + 1) * 0x1000ULL <= pt_extra_size ? pt_pa + n * 0x1000ULL : 0;\n",
)

old_init = """\tvm_offset_t pva = 0;
\tif (kmem_alloc_contig(kernel_map, &pva, PT_EXTRA_SIZE, PAGE_MASK, 0, 0,
\t    KMA_DATA | KMA_ZERO | KMA_PERMANENT, VM_KERN_MEMORY_IOKIT) == KERN_SUCCESS) {
\t\tpt_pa = ptoa_64(pmap_find_phys(kernel_pmap, (addr64_t)pva));
\t\tpt_kva = pva;
\t} else {
\t\ta6_log("no contiguous memory for more page tables\\n");
\t}
"""
new_init = """\tvm_offset_t pva = 0;
\tfor (uint64_t want = PT_EXTRA_SIZE; want >= 0x800000ULL; want >>= 1) {
\t\tif (kmem_alloc_contig(kernel_map, &pva, want, PAGE_MASK, 0, 0,
\t\t    KMA_DATA | KMA_ZERO | KMA_PERMANENT, VM_KERN_MEMORY_IOKIT) == KERN_SUCCESS) {
\t\t\tpt_extra_size = want;
\t\t\tpt_pa = ptoa_64(pmap_find_phys(kernel_pmap, (addr64_t)pva));
\t\t\tpt_kva = pva;
\t\t\tbreak;
\t\t}
\t}
\tif (pt_kva) {
\t\ta6_log("GPU page tables: %llu MB extra (%llu tables)\\n",
\t\t    (unsigned long long)(pt_extra_size >> 20),
\t\t    (unsigned long long)(pt_extra_size >> 12));
\t} else {
\t\ta6_log("no contiguous memory for more page tables\\n");
\t}
"""
sub(old_init, new_init)
p.write_text(s)
print("0230: GPU page-table arena enlarged with fallback")

# Include the table counter in the next failure message so logs show the ceiling.
p2 = Path("bsd/dev/sweet_a6xx.c")
s2 = p2.read_text()
old_log = '\t\t\ta6_log("map: no page table for %llx (arena full, or a block there)\\n", (unsigned long long)va);\n'
new_log = '\t\t\ta6_log("map: no page table for %llx (tables used %u)\\n", (unsigned long long)va, g->pt_next);\n'
if old_log in s2:
    s2 = s2.replace(old_log, new_log, 1)
    p2.write_text(s2)
    print("0230: map failure log includes pt_next")
