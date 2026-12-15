#!/usr/bin/env python3
"""0169: mark the bounce buffer before every READ and report what came back.

k19 mounted the root but every freshly read file block came back as zeros,
while the same blocks read through buf_bread look fine.  Two very different
worlds explain that:

  * the device never writes to the address in the PRDT (the pattern is still
    there afterwards), or
  * the device does write, and the CPU simply cannot see it.

To tell them apart, prefill the first bounce block with 0xa5a5a5a5, clean it
out to DRAM, run the read, then count how many DWORDs still hold the marker.
The line is printed for every read, so the last screenful of the boot video
shows exactly the blocks the exec of /sbin/launchd asked for.
"""
import pathlib
import sys

path = pathlib.Path("bsd/dev/sweet_ufs.c")
s = path.read_text()
if "SWEET PAT" in s:
    print("0169: already applied")
    sys.exit(0)


def rep(old, new, what):
    global s
    if s.count(old) != 1:
        print(f"0169: anchor failed: {what} ({s.count(old)})")
        sys.exit(1)
    s = s.replace(old, new, 1)


rep("""/* READ(10) of count device blocks at lba into the bounce buffer. */
static int
ufs_read_blocks(uint64_t lba, uint32_t count)
{
	if (lba > UINT32_MAX || count > BOUNCE_SIZE / UFS_BLOCK) {
		return EINVAL;
	}""",
    """/* SWEET PAT: is the data the device claims to have read actually there? */
#define PAT_MARK 0xa5a5a5a5u

static void
sweet_pattern_fill(void)
{
	uint32_t *b = (uint32_t *)(su.dma + DMA_BOUNCE);
	for (uint32_t i = 0; i < UFS_BLOCK / 4; i++) {
		b[i] = PAT_MARK;
	}
	/* The marker has to be in DRAM before the device starts overwriting. */
	dma_clean(DMA_BOUNCE, UFS_BLOCK);
}

static void
sweet_pattern_check(uint64_t lba, uint32_t count)
{
	uint32_t *b = (uint32_t *)(su.dma + DMA_BOUNCE);
	uint32_t left = 0;
	for (uint32_t i = 0; i < UFS_BLOCK / 4; i++) {
		if (b[i] == PAT_MARK) {
			left++;
		}
	}
	sweet_trace("SWEET PAT lba %llu cnt %u left %u/1024 %08x %08x %08x %08x"
	    " ph %08x %08x\\n", lba, count, left, b[0], b[1], b[2], b[3],
	    ml_phys_read_64((addr64_t)(su.dma_pa + DMA_BOUNCE)),
	    ml_phys_read_64((addr64_t)(su.dma_pa + DMA_BOUNCE + 4)));
}

/* READ(10) of count device blocks at lba into the bounce buffer. */
static int
ufs_read_blocks(uint64_t lba, uint32_t count)
{
	if (lba > UINT32_MAX || count > BOUNCE_SIZE / UFS_BLOCK) {
		return EINVAL;
	}""",
    "probe helpers")

rep("""	return ufs_scsi(cdb, sizeof(cdb), count * UFS_BLOCK, false);
}""",
    """	int err;
	sweet_pattern_fill();
	err = ufs_scsi(cdb, sizeof(cdb), count * UFS_BLOCK, false);
	sweet_pattern_check(lba, count);
	return err;
}""",
    "read wrapper")

path.write_text(s)
print("0169: applied")