#!/usr/bin/env python3
"""0237: make the sweet UFS path usable for cold LaunchServices scans.

Three bring-up leftovers were serialising every APFS block read behind the
persistent-log writer and an old pattern probe:

  1. sweet_trace() called sweet_log_flush(false) after EVERY line.  The UFS
     strategy traces ("STRAT rd..." / "STRAT map") therefore turned each
     4 KiB read into ring write + header write + SYNCHRONIZE CACHE on the
     same single-command UFS slot.  A cold boot emitted >100k such flushes
     before the UI came up.  Keep traces in the ring; the 10 s log thread,
     shutdown path and panic hook still flush it.

  2. ufs_read_blocks() filled and verified the bounce window with PAT_MARK on
     every read (leftover 0169 probe).  Drop that from the hot path.

  3. ufswait=1 by default put every command that took >50 us to sleep for a
     200 us timer; on this port that added milliseconds per command.  Poll
     by default (wait=0); ufswait=1 still selects the sleep path.

Also remove the two STRAT trace lines from sweet_ufs_strategy(); they are
what made the 4 MiB persistent ring roll over every ~45 s during boot.
"""
from pathlib import Path


def sub(path, old, new, count=1):
    p = Path(path)
    s = p.read_text()
    assert s.count(old) == count, f"{path}: anchor count {s.count(old)} != {count}: {old[:80]!r}"
    p.write_text(s.replace(old, new, count))


f = "bsd/dev/sweet_ufs.c"

# 1) No synchronous disk flush from every trace line.
sub(f,
    "\t\tsweet_log_append(buf, n);\n"
    "\t\t/* Push it to UFS right away: whoever prints is alive, so the log\n"
    "\t\t * can never fall behind the last thing we actually executed. */\n"
    "\t\t(void)sweet_log_flush(false);\n",
    "\t\tsweet_log_append(buf, n);\n"
    "\t\t/* 0237: no synchronous disk write+flush per trace line.  The log\n"
    "\t\t * thread flushes every ufslogsecs, and panic/shutdown paths still\n"
    "\t\t * call sweet_log_flush_panic()/sweet_log_flush_now(). */\n")

# 2) Drop the per-read STRAT traces (they flooded the ring and the log disk).
sub(f,
    "\tsweet_trace(\"STRAT rd=%d off=%llu cnt=%u\\n\", rd, off, count);\n",
    "")
sub(f,
    "\tsweet_trace(\"STRAT map\\n\");\n",
    "")

# 3) Pattern probe is opt-in only; no fill/clean/check around every read.
sub(f,
    "static void\nsweet_pattern_fill(void)\n",
    "static void __attribute__((unused))\nsweet_pattern_fill(void)\n")
sub(f,
    "static void\nsweet_pattern_check(uint64_t lba, uint32_t count)\n",
    "static void __attribute__((unused))\nsweet_pattern_check(uint64_t lba, uint32_t count)\n")
sub(f,
    "\tint err;\n"
    "\tsweet_pattern_fill();\n"
    "\terr = ufs_scsi(cdb, sizeof(cdb), count * UFS_BLOCK, false);\n"
    "\tsweet_pattern_check(lba, count);\n"
    "\treturn err;\n",
    "\treturn ufs_scsi(cdb, sizeof(cdb), count * UFS_BLOCK, false);\n")

# 4) Poll by default; ufswait=1 keeps the sleep path.
sub(f,
    "\tuint32_t cache = 1, wait = 1;\n"
    "\tPE_parse_boot_argn(\"ufscache\", &cache, sizeof(cache));\n"
    "\tPE_parse_boot_argn(\"ufswait\", &wait, sizeof(wait));\n",
    "\tuint32_t cache = 1, wait = 0;   /* 0237: poll (spin) is much faster than timer sleep */\n"
    "\tPE_parse_boot_argn(\"ufscache\", &cache, sizeof(cache));\n"
    "\tPE_parse_boot_argn(\"ufswait\", &wait, sizeof(wait));\n")

print("0237: sweet_ufs fast I/O patch applied")
