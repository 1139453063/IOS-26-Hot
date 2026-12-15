#!/usr/bin/env python3
"""0167: revert the uncached DMA window (back to the k15 cached model),
keep the cacheable shadows/staging, and add a rootdev-entry console marker.

Runs after the patch loop (cwd = xnu checkout). Idempotent.
"""
import pathlib
import sys

path = pathlib.Path("bsd/dev/sweet_ufs.c")
s = path.read_text()
if "rootdev enter" in s:
    print("0167: already applied")
    sys.exit(0)

# 1. Drop the ml_io_map replacement for the DMA block: su.dma keeps the
#    cached contig VA returned by kmem_alloc_contig (the k15 model that
#    mounted root and ran the probes).
old_map = """\tsu.dma = ml_io_map(su.dma_pa, DMA_SIZE);
\tif (!su.dma) {
\t\tsweet_trace("SWEET UFS: no uncached window for the DMA block\\n");
\t\treturn ENOMEM;
\t}
"""
if s.count(old_map) != 1:
    print(f"0167: dma map anchor failed ({s.count(old_map)})")
    sys.exit(1)
s = s.replace(old_map, "", 1)

# 2. Marker at the very first entry of rootdev, printed to the console.
old_root = """sweet_ufs_rootdev(dev_t *dev)
{
\tif (!su.ready) {"""
new_root = """sweet_ufs_rootdev(dev_t *dev)
{
\tprintf("SWEET UFS: rootdev enter\\n");
\tif (!su.ready) {"""
if s.count(old_root) != 1:
    print(f"0167: rootdev anchor failed ({s.count(old_root)})")
    sys.exit(1)
s = s.replace(old_root, new_root, 1)

path.write_text(s)
print("0167: applied")