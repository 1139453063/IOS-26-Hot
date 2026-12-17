#!/usr/bin/env python3
"""0177: sweetlogfind=<tok>[:sweetlogfind2=<tok2>] -- start the previous-boot
log dump at the LAST occurrence of a token instead of a blind KiB window.

The iOS 27 panic log ends with a long kernel panic dump; the interesting
dyld / libignition lines sit right BEFORE the panic text, at an unknown
offset.  Rather than sweeping sweetlogoff KiB windows (each boot also
re-appends its own dump to the ring), scan the saved ring backwards
(block-aligned chunks through the UFS bounce path) for a token such as
"ignite()" or "shared cache", remember the last match, and make that the
start of the normal sweetlogdump window.

Also records the positions in globals and prints a footer line after the
dump text so the numbers stay visible on the last screen line:
  [0177] tot=<total> from=<from> len=<len> f1=<pos1|~0> f2=<pos2|~0>
"""
import pathlib
import sys

p = pathlib.Path("bsd/dev/sweet_ufs.c")
s = p.read_text()
if "0177 sweet_find_last" in s:
    print("0177: sweet_ufs.c already applied")
    sys.exit(0)

# ---- 1. globals ------------------------------------------------------------
a = "static bool sweet_prev_log_ok;\n"
if s.count(a) != 1:
    print(f"0177: globals anchor count={s.count(a)}")
    sys.exit(1)
s = s.replace(a, a +
    "static uint64_t sweet_prev_log_from;\n"
    "static uint64_t sweet_find_pos1;\n"
    "static uint64_t sweet_find_pos2;\n", 1)

# ---- 2. backward scanner helper --------------------------------------------
a = "static void\nsweet_capture_prev_log(void)\n{\n"
if s.count(a) != 1:
    print(f"0177: capture anchor count={s.count(a)}")
    sys.exit(1)
helper = r"""/* 0177: last occurrence of tok in the saved ring's last scan_kib KiB. */
static uint64_t
sweet_find_last(uint64_t base, void *view, uint64_t total, const char *tok,
    uint32_t scan_kib, uint32_t *found_out)
{
	uint64_t scan = (uint64_t)scan_kib * 1024ULL;
	uint64_t scan_start, pos;
	uint64_t found = 0;
	uint32_t tl = 0, matched = 0;
	int err = 0;

	*found_out = 0;
	while (tok[tl] != 0 && tl < 40) {
		tl++;
	}
	if (tl == 0 || total == 0) {
		return 0;
	}
	scan_start = total > scan ? total - scan : 0;
	pos = scan_start - (scan_start % UFS_BLOCK);
	while (pos < total) {
		uint32_t blk = (uint32_t)((pos % SWEET_LOG_SIZE) / UFS_BLOCK);
		uint32_t n = 16;
		uint64_t chunk, i;
		const char *b;

		if (n > SWEET_LOG_SIZE / UFS_BLOCK - blk) {
			n = SWEET_LOG_SIZE / UFS_BLOCK - blk;
		}
		lck_mtx_lock(&sweet_ufs_lock);
		err = ufs_read_blocks(base + 1 + blk, n);
		if (!err) {
			dma_in((void *)su.stage, view, (size_t)n * UFS_BLOCK);
		}
		lck_mtx_unlock(&sweet_ufs_lock);
		if (err) {
			break;
		}
		chunk = (uint64_t)n * UFS_BLOCK;
		if (pos + chunk > total) {
			chunk = total - pos;
		}
		b = (const char *)su.stage;
		for (i = 0; i < chunk; i++) {
			char c = b[i];
			if (c == tok[matched]) {
				matched++;
				if (matched == tl) {
					found = pos + i + 1 - tl;
					*found_out = 1;
					matched = 0;
				}
			} else {
				matched = (c == tok[0]) ? 1 : 0;
			}
		}
		pos += chunk;
	}
	return found;
}

"""
s = s.replace(a, helper + a, 1)

# ---- 3. hook into the dumpkib branch ---------------------------------------
a = "\t\tsweet_prev_log_seq = h.seq;\n\t} else {\n"
if s.count(a) != 1:
    print(f"0177: seq anchor count={s.count(a)}")
    sys.exit(1)
hook = r"""		sweet_prev_log_seq = h.seq;
		/* 0177: sweetlogfind=<tok> / sweetlogfind2=<tok2>: start the dump
		 * at the last occurrence of the token. */
		{
			char tok1[48], tok2[48];
			uint32_t scan = 1024, back = 0, f1 = 0, f2 = 0;
			uint64_t p1 = 0, p2 = 0;

			tok1[0] = 0;
			tok2[0] = 0;
			PE_parse_boot_argn("sweetlogfind", tok1, sizeof(tok1));
			PE_parse_boot_argn("sweetlogfind2", tok2, sizeof(tok2));
			PE_parse_boot_argn("sweetlogfindscan", &scan, sizeof(scan));
			PE_parse_boot_argn("sweetlogfindback", &back, sizeof(back));
			if (tok1[0] != 0) {
				p1 = sweet_find_last(base, view, total, tok1, scan, &f1);
			}
			if (tok2[0] != 0) {
				p2 = sweet_find_last(base, view, total, tok2, scan, &f2);
			}
			sweet_find_pos1 = f1 ? p1 : ~0ULL;
			sweet_find_pos2 = f2 ? p2 : ~0ULL;
			if (f1 || f2) {
				uint64_t p = f1 ? p1 : p2;
				uint64_t b = (uint64_t)back * 1024ULL;

				from = p > b ? p - b : 0;
				slice = want;
				if (from + slice > total) {
					slice = total > from ? total - from : 0;
				}
			}
		}
	} else {
"""
s = s.replace(a, hook, 1)

# ---- 4. remember the dump start --------------------------------------------
a = "\tsweet_prev_log_total = total;\n\tsweet_prev_log_len = (uint32_t)emitted;\n"
if s.count(a) != 1:
    print(f"0177: tail anchor count={s.count(a)}")
    sys.exit(1)
s = s.replace(a, "\tsweet_prev_log_from = from;\n" + a, 1)

# ---- 5. footer after the emitted text --------------------------------------
a = "\tsweet_log_emit(sweet_prev_log_buf, sweet_prev_log_len);\n"
if s.count(a) != 1:
    print(f"0177: emit anchor count={s.count(a)}")
    sys.exit(1)
s = s.replace(a, a +
    "\tprintf(\"\\n[0177] tot=%llu from=%llu len=%u f1=%llu f2=%llu\\n\",\n"
    "\t    (unsigned long long)sweet_prev_log_total,\n"
    "\t    (unsigned long long)sweet_prev_log_from, sweet_prev_log_len,\n"
    "\t    (unsigned long long)sweet_find_pos1,\n"
    "\t    (unsigned long long)sweet_find_pos2);\n", 1)

p.write_text(s)
print("0177: sweetlogfind staged")