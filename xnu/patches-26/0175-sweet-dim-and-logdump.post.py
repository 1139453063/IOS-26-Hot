#!/usr/bin/env python3
"""0175: burn-in guard + previous-boot log tail on the glass.

User feedback after k33 (stage68): the panel is very bright (white console
text at full scale, full-size white logo during migration).  This hook:

1. SweetFramebuffer.cpp: cap the AppleARMBacklight software dimming level.
   boot-arg "sweetblmaxpct" (default 40, percent of linear nits) clamps every
   brightness request (CoreBrightness, setProperties, setPercent) and sets
   the initial level at AppleARMBacklight::start(), so nothing on the panel
   runs above ~40% pixel scale any more.

2. video_console.c: dim the kernel text console foreground colour.
   boot-arg "sweetconpct" (default 50): white 0xFFFFFF becomes 0x7F7F7F.

3. sweet_ufs.c: gate the 0170/0171 per-exec dumps (PATD/RAWCHK) behind
   "sweetpatdump=1" so the console is quiet again like k30.

4. sweet_ufs.c: at sweet_log_start(), boot-arg "sweetlogdump=KiB" (and
   optional "sweetlogoff=KiB") prints that window of the PREVIOUS boot's
   persistent console log (the last 4100 KiB of userdata, still on disk
   because the new boot's flush thread has not started yet), then sets
   sweet_console_muted so the last screenful stays on the glass for a photo
   until backboardd draws the GUI (panics still draw).
"""
import pathlib
import sys

# ---- 1. SweetFramebuffer.cpp: brightness cap --------------------------------
p = pathlib.Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()
if "0175 sweet_bl_cap" in s:
    print("0175: SweetFramebuffer.cpp already applied")
else:
    anchor = """void
AppleARMBacklight::applyNitsQ16(uint32_t rawQ16)
{
	const uint64_t maxQ16 = 625ULL * 65536ULL;
	uint64_t clamped = rawQ16 > maxQ16 ? maxQ16 : (uint64_t)rawQ16;
"""
    if s.count(anchor) != 1:
        print(f"0175: applyNitsQ16 anchor count={s.count(anchor)}")
        sys.exit(1)
    repl = """void
AppleARMBacklight::applyNitsQ16(uint32_t rawQ16)
{
	const uint64_t maxQ16 = 625ULL * 65536ULL;
	/* 0175 sweet_bl_cap: never let the panel go above sweetblmaxpct (default 40). */
	{
		static int sweet_bl_cap = -1;
		if (sweet_bl_cap < 0) {
			uint32_t v = 40;
			PE_parse_boot_argn("sweetblmaxpct", &v, sizeof(v));
			if (v < 1) {
				v = 1;
			}
			if (v > 100) {
				v = 100;
			}
			sweet_bl_cap = (int)v;
		}
		{
			uint64_t limQ16 = (maxQ16 * (uint64_t)sweet_bl_cap) / 100ULL;
			if ((uint64_t)rawQ16 > limQ16) {
				rawQ16 = (uint32_t)limQ16;
			}
		}
	}
	uint64_t clamped = rawQ16 > maxQ16 ? maxQ16 : (uint64_t)rawQ16;
"""
    s = s.replace(anchor, repl, 1)

    anchor2 = """	gMainBacklight = this;
	registerService();
	IOLog("SWEET BL: AppleARMBacklight registered on /backlight (max 625 nits)\\n");
	return true;
"""
    if s.count(anchor2) != 1:
        print(f"0175: start tail anchor count={s.count(anchor2)}")
        sys.exit(1)
    repl2 = """	gMainBacklight = this;
	registerService();
	IOLog("SWEET BL: AppleARMBacklight registered on /backlight (max 625 nits)\\n");
	/* 0175: start dimmed instead of full brightness until CoreBrightness talks. */
	{
		uint32_t cap = 40;
		PE_parse_boot_argn("sweetblmaxpct", &cap, sizeof(cap));
		if (cap < 1) {
			cap = 1;
		}
		if (cap > 100) {
			cap = 100;
		}
		setPercent(cap);
	}
	return true;
"""
    s = s.replace(anchor2, repl2, 1)
    p.write_text(s)
    print("0175: SweetFramebuffer.cpp brightness cap staged")

# ---- 2. video_console.c: dim console text -----------------------------------
p = pathlib.Path("osfmk/console/video_console.c")
s = p.read_text()
if "0175 sweet_dim_console_color" in s:
    print("0175: video_console.c already applied")
else:
    anchor = """static void
vc_update_color(int color, boolean_t fore)
{
	if (!vinfo.v_depth) {
		return;
	}
	if (fore) {
		vc_color_fore = vc_colors[color][vc_color_index_table[vinfo.v_depth]];
	} else {
		vc_color_back = vc_colors[color][vc_color_index_table[vinfo.v_depth]];
	}
}
"""
    if s.count(anchor) != 1:
        print(f"0175: vc_update_color anchor count={s.count(anchor)}")
        sys.exit(1)
    repl = """#if defined(ARM64_BOARD_CONFIG_SWEET)
/* 0175 sweet_dim_console_color: scale a 32-bit console colour by sweetconpct (default 50). */
static uint32_t
sweet_dim_console_color(uint32_t c)
{
	static int sweet_con_pct = -1;
	uint32_t r, g, b;

	if (sweet_con_pct < 0) {
		uint32_t v = 50;
		PE_parse_boot_argn("sweetconpct", &v, sizeof(v));
		if (v > 100) {
			v = 100;
		}
		sweet_con_pct = (int)v;
	}
	r = ((c >> 16) & 0xff) * (uint32_t)sweet_con_pct / 100;
	g = ((c >> 8) & 0xff) * (uint32_t)sweet_con_pct / 100;
	b = (c & 0xff) * (uint32_t)sweet_con_pct / 100;
	return (c & 0xff000000u) | (r << 16) | (g << 8) | b;
}
#endif

static void
vc_update_color(int color, boolean_t fore)
{
	if (!vinfo.v_depth) {
		return;
	}
	if (fore) {
		uint32_t c = vc_colors[color][vc_color_index_table[vinfo.v_depth]];
#if defined(ARM64_BOARD_CONFIG_SWEET)
		if (vinfo.v_depth == 32) {
			c = sweet_dim_console_color(c);
		}
#endif
		vc_color_fore = c;
	} else {
		vc_color_back = vc_colors[color][vc_color_index_table[vinfo.v_depth]];
	}
}
"""
    s = s.replace(anchor, repl, 1)
    p.write_text(s)
    print("0175: video_console.c console dim staged")

# ---- 3/4. sweet_ufs.c: gate PATD/RAWCHK, dump previous log -----------------
p = pathlib.Path("bsd/dev/sweet_ufs.c")
s = p.read_text()
if "0175 sweet_log_dump_saved" in s:
    print("0175: sweet_ufs.c already applied")
else:
    # 3a. gate sweet_pat_dump
    a = "void\nsweet_pat_dump(void)\n{\n"
    if s.count(a) != 1:
        print(f"0175: sweet_pat_dump anchor count={s.count(a)}")
        sys.exit(1)
    s = s.replace(a, a + """	/* 0175: quiet unless sweetpatdump=1 (was the per-exec console spam). */
	{
		uint32_t _sweet_on = 0;
		if (!PE_parse_boot_argn("sweetpatdump", &_sweet_on, sizeof(_sweet_on)) || !_sweet_on) {
			return;
		}
	}
""", 1)

    # 3b. gate sweet_rawcheck_dump
    a = "void\nsweet_rawcheck_dump(void)\n{\n"
    if s.count(a) != 1:
        print(f"0175: sweet_rawcheck_dump anchor count={s.count(a)}")
        sys.exit(1)
    s = s.replace(a, a + """	/* 0175: quiet unless sweetpatdump=1. */
	{
		uint32_t _sweet_on = 0;
		if (!PE_parse_boot_argn("sweetpatdump", &_sweet_on, sizeof(_sweet_on)) || !_sweet_on) {
			return;
		}
	}
""", 1)

    # 4. dump helper + call
    # 4a. forward declaration for the early capture (defined after the header struct)
    fwd_anchor = "static void sweet_log_start(void);\n"
    if s.count(fwd_anchor) != 1:
        print(f"0175: sweet_log_start decl anchor count={s.count(fwd_anchor)}")
        sys.exit(1)
    s = s.replace(fwd_anchor, "static void sweet_capture_prev_log(void);\n" + fwd_anchor, 1)

    # 4b. snapshot the previous boot's log tail BEFORE this boot's first flush
    # (the first sweet_trace after su.ready=1 rewrites the on-disk header).
    ready_anchor = "\tsu.writable = (rw != 0);\n\tsu.ready = true;\n"
    if s.count(ready_anchor) != 1:
        print(f"0175: su.ready anchor count={s.count(ready_anchor)}")
        sys.exit(1)
    s = s.replace(ready_anchor, "\tsweet_capture_prev_log();\n" + ready_anchor, 1)

    # 4c. helpers before sweet_log_start
    anchor = """static void
sweet_log_start(void)
{
"""
    if s.count(anchor) != 1:
        print(f"0175: sweet_log_start anchor count={s.count(anchor)}")
        sys.exit(1)
    helper = r"""/* 0175: snapshot of the previous boot's saved console log, taken before
 * this boot's first flush (any sweet_trace after su.ready=1) overwrites the
 * on-disk log block. Printed from memory later in sweet_log_start().
 * Also supports raw ring windows (sweetlograw=KiB) and a per-128KiB
 * timestamp map of the raw ring (sweetlogmap=1) to recover a log whose
 * header was already overwritten by an earlier boot.
 */
#define SWEET_DUMP_MAX (16u * 1024)
static char sweet_prev_log_buf[SWEET_DUMP_MAX];
static uint32_t sweet_prev_log_len;
static uint64_t sweet_prev_log_total;
static uint32_t sweet_prev_log_seq;
static bool sweet_prev_log_ok;

#define SWEET_MAP_SEG_BYTES (128u * 1024u)
#define SWEET_MAP_SEGS      (SWEET_LOG_SIZE / SWEET_MAP_SEG_BYTES)
static uint32_t sweet_map_tmin[SWEET_MAP_SEGS], sweet_map_tmax[SWEET_MAP_SEGS], sweet_map_cnt[SWEET_MAP_SEGS];
static uint32_t sweet_map_valid, sweet_map_err;

static void
sweet_log_map_scan(uint64_t base, void *view)
{
	uint32_t bps = SWEET_MAP_SEG_BYTES / UFS_BLOCK;
	int err = 0;

	for (uint32_t s = 0; s < SWEET_MAP_SEGS; s++) {
		uint32_t n = bps, tmin = 0, tmax = 0, cnt = 0;
		const char *b;
		uint32_t len;
		bool bol = true;

		lck_mtx_lock(&sweet_ufs_lock);
		err = ufs_read_blocks(base + 1 + (uint64_t)s * bps, n);
		if (!err) {
			dma_in((void *)su.stage, view, (size_t)n * UFS_BLOCK);
		}
		lck_mtx_unlock(&sweet_ufs_lock);
		if (err) {
			break;
		}
		b = (const char *)su.stage;
		len = n * UFS_BLOCK;
		for (uint32_t i = 0; i < len; i++) {
			if (bol && b[i] == '[') {
				uint32_t j = i + 1, v = 0, nd = 0;
				while (j < len && b[j] >= '0' && b[j] <= '9' && nd < 7) {
					v = v * 10 + (uint32_t)(b[j] - '0');
					j++;
					nd++;
				}
				if (nd > 0 && j < len && b[j] == '.') {
					if (cnt == 0 || v < tmin) {
						tmin = v;
					}
					if (cnt == 0 || v > tmax) {
						tmax = v;
					}
					cnt++;
				}
			}
			bol = (b[i] == '\n');
		}
		sweet_map_tmin[s] = tmin;
		sweet_map_tmax[s] = tmax;
		sweet_map_cnt[s] = cnt;
	}
	sweet_map_err = (uint32_t)err;
	sweet_map_valid = 1;
}

static void
sweet_capture_prev_log(void)
{
	uint32_t dumpkib = 0, offkib = 0, rawkib = 0, domap = 0;
	struct sweet_log_header h;
	uint64_t base = su.first_block + su.nblocks - SWEET_LOG_BLOCKS;
	void *view = (void *)(su.dma + DMA_BOUNCE);
	uint64_t total = 0, from = 0, slice = 0, want = 0, emitted = 0;
	uint32_t skip, blk, nblk, done = 0;
	int err;

	PE_parse_boot_argn("sweetlogmap", &domap, sizeof(domap));
	PE_parse_boot_argn("sweetlograw", &rawkib, sizeof(rawkib));
	PE_parse_boot_argn("sweetlogdump", &dumpkib, sizeof(dumpkib));

	if (domap) {
		sweet_log_map_scan(base, view);
	}
	if (rawkib > 0) {
		if (dumpkib == 0) {
			dumpkib = 6;
		}
		want = (uint64_t)dumpkib * 1024ULL;
		if (want > SWEET_DUMP_MAX) {
			want = SWEET_DUMP_MAX;
		}
		from = (uint64_t)(rawkib % (SWEET_LOG_SIZE / 1024u)) * 1024ULL;
		slice = want;
		total = from;
	} else if (dumpkib > 0) {
		PE_parse_boot_argn("sweetlogoff", &offkib, sizeof(offkib));
		want = (uint64_t)dumpkib * 1024ULL;
		if (want > SWEET_DUMP_MAX) {
			want = SWEET_DUMP_MAX;
		}
		lck_mtx_lock(&sweet_ufs_lock);
		err = ufs_read_blocks(base, 1);
		if (!err) {
			dma_in((void *)su.stage, view, UFS_BLOCK);
		}
		lck_mtx_unlock(&sweet_ufs_lock);
		if (err) {
			return;
		}
		memcpy(&h, (void *)su.stage, sizeof(h));
		if (memcmp(h.magic, "SWEETLOG", 8) != 0 || h.version != 1 || h.size != SWEET_LOG_SIZE) {
			return;
		}
		total = h.total;
		{
			uint64_t off = (uint64_t)offkib * 1024ULL;
			uint64_t endpos = total > off ? total - off : 0;
			uint64_t startpos = endpos > want ? endpos - want : 0;
			from = startpos;
			slice = endpos - startpos;
		}
		sweet_prev_log_seq = h.seq;
	} else {
		return;
	}
	if (slice == 0) {
		return;
	}
	skip = (uint32_t)(from % UFS_BLOCK);
	blk = (uint32_t)((from % SWEET_LOG_SIZE) / UFS_BLOCK);
	{
		uint64_t end = slice + skip;
		nblk = (uint32_t)((end + UFS_BLOCK - 1) / UFS_BLOCK);
	}
	while (nblk > 0 && emitted < slice) {
		uint32_t n = nblk;
		uint32_t p0, plen;

		if (n > BOUNCE_SIZE / UFS_BLOCK) {
			n = BOUNCE_SIZE / UFS_BLOCK;
		}
		if (blk + n > SWEET_LOG_SIZE / UFS_BLOCK) {
			n = SWEET_LOG_SIZE / UFS_BLOCK - blk;
		}
		lck_mtx_lock(&sweet_ufs_lock);
		err = ufs_read_blocks(base + 1 + blk, n);
		if (!err) {
			dma_in((void *)su.stage, view, (size_t)n * UFS_BLOCK);
		}
		lck_mtx_unlock(&sweet_ufs_lock);
		if (err) {
			return;
		}
		p0 = done ? 0 : skip;
		plen = n * UFS_BLOCK - p0;
		if (plen > slice - emitted) {
			plen = (uint32_t)(slice - emitted);
		}
		if (emitted + plen > SWEET_DUMP_MAX) {
			plen = (uint32_t)(SWEET_DUMP_MAX - emitted);
		}
		if (plen == 0) {
			break;
		}
		memcpy(sweet_prev_log_buf + emitted, (const char *)su.stage + p0, plen);
		emitted += plen;
		blk += n;
		if (blk >= SWEET_LOG_SIZE / UFS_BLOCK) {
			blk = 0;
		}
		nblk -= n;
		done = 1;
	}
	sweet_prev_log_total = total;
	sweet_prev_log_len = (uint32_t)emitted;
	sweet_prev_log_ok = true;
}

/* 0175: print a byte slice of saved console text line by line. */
static void
sweet_log_emit(const char *p, uint32_t len)
{
	char line[256];
	uint32_t n = 0;

	for (uint32_t i = 0; i < len; i++) {
		char c = p[i];
		if (c == '\r') {
			continue;
		}
		line[n++] = c;
		if (c == '\n' || n >= sizeof(line) - 1) {
			line[n] = 0;
			printf("%s", line);
			n = 0;
		}
	}
	if (n > 0) {
		line[n] = 0;
		printf("%s\n", line);
	}
}

/* 0175 sweet_log_dump_saved: print map / previous boot's saved log tail. */
static void
sweet_log_dump_saved(uint32_t kib, uint32_t offkib)
{
	(void)kib;
	(void)offkib;
	if (sweet_map_valid) {
		printf("SWEETLOGMAP seg=%uKiB err=%u\n",
		    (unsigned)(SWEET_MAP_SEG_BYTES / 1024), sweet_map_err);
		for (uint32_t s = 0; s < SWEET_MAP_SEGS; s++) {
			printf("SEG%02u blk%03u t=%u..%u n=%u\n", s,
			    (unsigned)(s * (SWEET_MAP_SEG_BYTES / UFS_BLOCK)),
			    sweet_map_tmin[s], sweet_map_tmax[s], sweet_map_cnt[s]);
		}
	}
	if (!sweet_prev_log_ok) {
		if (!sweet_map_valid) {
			printf("SWEETLOGDUMP: no saved log captured\n");
		}
		return;
	}
	printf("SWEETLOGDUMP: total=%llu seq=%u len=%u\n",
	    (unsigned long long)sweet_prev_log_total, sweet_prev_log_seq, sweet_prev_log_len);
	sweet_log_emit(sweet_prev_log_buf, sweet_prev_log_len);
}

"""
    s = s.replace(anchor, helper + anchor, 1)

    call_anchor = "\tPE_parse_boot_argn(\"ufslogsecs\", &sweet_log_secs, sizeof(sweet_log_secs));\n"
    if s.count(call_anchor) != 1:
        print(f"0175: ufslogsecs anchor count={s.count(call_anchor)}")
        sys.exit(1)
    call_blk = """	/* 0175: dump a window of the previous boot's saved console log, then freeze it. */
	{
		uint32_t dumpkib = 0, rawkib = 0, domap = 0;
		extern int sweet_console_muted;
		PE_parse_boot_argn("sweetlogmap", &domap, sizeof(domap));
		PE_parse_boot_argn("sweetlograw", &rawkib, sizeof(rawkib));
		PE_parse_boot_argn("sweetlogdump", &dumpkib, sizeof(dumpkib));
		if (domap || rawkib > 0 || dumpkib > 0) {
			uint32_t offkib = 0;
			PE_parse_boot_argn("sweetlogoff", &offkib, sizeof(offkib));
			sweet_log_dump_saved(dumpkib, offkib);
			sweet_console_muted = 1;
		}
	}
"""
    s = s.replace(call_anchor, call_blk + call_anchor, 1)
    p.write_text(s)
    print("0175: sweet_ufs.c gates + log dump staged")

print("0175: done")
