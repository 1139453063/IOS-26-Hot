#!/usr/bin/env python3
"""0168: read/write the bounce data through an uncached alias of the same pages.

The cached contig buffer stays the DMA target and still holds the UTRD/UCD
(k19 model, which mounts root).  A second mapping of the very same physical
pages is made with VM_WIMG_IO; every byte the CPU copies in or out of it goes
through aligned 32-bit accesses, so the device-memory alignment rules are
respected and no cache maintenance is needed at all.
"""
import pathlib
import sys

path = pathlib.Path("bsd/dev/sweet_ufs.c")
s = path.read_text()
if "su.view" in s:
    print("0168: already applied")
    sys.exit(0)


def rep(old, new, what):
    global s
    if s.count(old) != 1:
        print(f"0168: anchor failed: {what} ({s.count(old)})")
        sys.exit(1)
    s = s.replace(old, new, 1)


rep("\tvm_offset_t stage;                      /* cacheable copy target for the caller */",
    "\tvm_offset_t stage;                      /* cacheable copy target for the caller */\n"
    "\tvm_offset_t view;                       /* uncached alias of the same DMA pages */",
    "struct field")

rep("\tsu.dma_pa = ptoa_64(pn);",
    "\tsu.dma_pa = ptoa_64(pn);\n"
    "\tsu.view = ml_io_map(su.dma_pa, DMA_SIZE);\n"
    "\tif (!su.view) {\n"
    "\t\tsweet_trace(\"SWEET UFS: no uncached view of the DMA block\\n\");\n"
    "\t\treturn ENOMEM;\n"
    "\t}",
    "view map")

rep("\t\tvoid *bounce = (void *)(su.dma + DMA_BOUNCE);\n",
    "\t\tvoid *view = (void *)(su.view + DMA_BOUNCE);\n",
    "strategy view")

rep("""\t\t\t\t/* The bounce window is device memory: aligned, whole blocks. */
\t\t\t\tbcopy((const void *)bounce, (void *)su.stage,
\t\t\t\t    (size_t)blocks * UFS_BLOCK);""",
    """\t\t\t\t/* Read back through the uncached alias, whole blocks. */
\t\t\t\tdma_in((void *)su.stage, view, (size_t)blocks * UFS_BLOCK);""",
    "read copy")

rep("""\t\t\t\tif (skip || (want % UFS_BLOCK)) {
\t\t\t\t\tbcopy((const void *)bounce, (void *)su.stage,
\t\t\t\t\t    (size_t)blocks * UFS_BLOCK);
\t\t\t\t}
\t\t\t\tmemcpy((char *)su.stage + skip, vaddr + done, want);
\t\t\t\tbcopy((const void *)su.stage, (void *)bounce,
\t\t\t\t    (size_t)blocks * UFS_BLOCK);""",
    """\t\t\t\tif (skip || (want % UFS_BLOCK)) {
\t\t\t\t\tdma_in((void *)su.stage, view,
\t\t\t\t\t    (size_t)blocks * UFS_BLOCK);
\t\t\t\t}
\t\t\t\tmemcpy((char *)su.stage + skip, vaddr + done, want);
\t\t\t\tdma_out(view, (const void *)su.stage,
\t\t\t\t    (size_t)blocks * UFS_BLOCK);""",
    "write copy")

# The persistent console log writer is the other thing that fills the bounce
# buffer; route it through the uncached alias as well.
rep("\tvoid *bounce = (void *)(su.dma + DMA_BOUNCE);\n\tuint64_t total = os_atomic_load(&sweet_log_total, relaxed);",
    "\tvoid *view = (void *)(su.view + DMA_BOUNCE);\n\tuint64_t total = os_atomic_load(&sweet_log_total, relaxed);",
    "log view")

rep("\t\tmemcpy(bounce, sweet_log_ring + (uint64_t)blk * UFS_BLOCK, n * UFS_BLOCK);",
    "\t\t/* Assemble the block in cacheable memory, then push it out aligned. */\n"
    "\t\tmemcpy((void *)su.stage, sweet_log_ring + (uint64_t)blk * UFS_BLOCK, n * UFS_BLOCK);\n"
    "\t\tdma_out(view, (const void *)su.stage, n * UFS_BLOCK);",
    "log data")

rep("\t\tbzero(bounce, UFS_BLOCK);\n\t\tmemcpy(bounce, &h, sizeof(h));",
    "\t\tbzero((void *)su.stage, UFS_BLOCK);\n"
    "\t\tmemcpy((void *)su.stage, &h, sizeof(h));\n"
    "\t\tdma_out(view, (const void *)su.stage, UFS_BLOCK);",
    "log header")

# The bounce data no longer lives in the cached alias, so cache maintenance on
# those pages would only write stale lines back over the data we just pushed
# through the uncached view.  Drop it.
rep("""	if (len) {
		if (su.cache && write) {
			dma_clean(DMA_BOUNCE, len);
		} else {
			dma_sync(DMA_BOUNCE, len);
		}
	}
""",
    """	/* Data is pushed/read through the uncached view: no cache ops needed. */
""",
    "outgoing bounce maintenance")

rep("""	if (len && !(su.cache && write)) {
		dma_sync(DMA_BOUNCE, len);
	}
""",
    "",
    "incoming bounce maintenance")


path.write_text(s)
print("0168: applied")