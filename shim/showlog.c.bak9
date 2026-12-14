/*
 * Show-log mode (built with -DSHIM_SHOWLOG): put the logs an earlier run left
 * at the end of userdata on the screen, page by page, for the camera that
 * films the phone (tools/watch-boot.sh), then reset into fastboot. Needs no
 * Linux and writes nothing to UFS.
 *
 * Pages: the shim log of the previous run, then the tail of the XNU
 * persistent console ring (SHOWLOG_XNU_TAIL bytes). Every page starts with a
 * yellow title "<what> <page>/<pages> @<byte offset>".
 */
#include <stdint.h>
#include "console.h"
#include "log.h"
#include "showlog.h"
#include "ufs.h"
#include "util.h"

#ifndef SHOWLOG_XNU_TAIL
#define SHOWLOG_XNU_TAIL	(32 * 1024)
#endif
#ifndef SHOWLOG_PAGE_MS
#define SHOWLOG_PAGE_MS		4000
#endif

#define BLOCK		4096u
#define XNU_RING_SIZE	(4u << 20)	/* sweet_ufs.c SWEET_LOG_SIZE */
#define XNU_MIRROR_PA	0x1fe000000UL	/* sweet_ufs.c SWEET_MIRROR_PA */
#define XNU_CURSOR_OFF	(0x1000u + XNU_RING_SIZE)

static char text[UFS_SCRATCH_BLOCKS * BLOCK] __attribute__((aligned(4096)));
static char cblock[BLOCK] __attribute__((aligned(4096)));
static unsigned text_len;

struct sweetlog_header {
	char magic[8];
	uint32_t version, size;
	uint64_t total, seq;
};

/* Must match struct sweet_cursor in bsd/dev/sweet_ufs.c. */
struct sweet_cursor {
	char magic[8];
	uint32_t seq, bytes;
	uint64_t total;
	uint32_t err, flushes;
	uint64_t err_lba, ring_size;
	char data[BLOCK - 48];
};

/* what: page title, at most one console row ("<what> <page>/<pages> @<offset>"). */
static void show(const char *what, const char *s, unsigned len, uint32_t bg)
{
	unsigned starts[256], pages = 0, pos = 0;
	while (pos < len && pages < 256) {
		starts[pages++] = pos;
		con_home();
		con_skip();	/* the title row */
		pos += con_text(s + pos, len - pos, 0);
	}
	if (!pages)
		starts[pages++] = len;
	for (unsigned p = 0; p < pages; p++) {
		char title[64];
		unsigned n = fmt_snprintf(title, sizeof(title), "%s %u/%u @%u", what, p + 1, pages,
					  starts[p]);
		con_clear(bg);
		con_text(title, n, YELLOW);
		unsigned end = p + 1 < pages ? starts[p + 1] : len;
		con_text(s + starts[p], end - starts[p], WHITE);
		delay_ms(SHOWLOG_PAGE_MS);
	}
}

static unsigned printable_len(const char *s, unsigned max)
{
	unsigned n = 0;
	while (n < max && s[n])
		n++;
	return n;
}

static void show_shim_log(void)
{
	for (uint32_t i = 0; i < UFS_SCRATCH_BLOCKS; i += 16)
		if (ufs_scratch_read(i, 16, text + i * BLOCK)) {
			show("SHIMLOG read err", "", 0, 0xff400000);
			return;
		}
	text_len = printable_len(text, sizeof(text));
	show("SHIMLOG", text, text_len, 0xff102040);
}

static void show_xnu_log(void)
{
	static char blk[BLOCK] __attribute__((aligned(4096)));
	char msg[96];
	if (ufs_scratch_read(UFS_SCRATCH_BLOCKS, 1, blk)) {
		show("XNULOG read err", "", 0, 0xff400000);
		return;
	}
	struct sweetlog_header h;
	vcopy(&h, blk, sizeof(h));
	static const char want[8] = { 'S', 'W', 'E', 'E', 'T', 'L', 'O', 'G' };
	for (int i = 0; i < 8; i++)
		if (h.magic[i] != want[i]) {
			unsigned n = fmt_snprintf(msg, sizeof(msg), "no SWEETLOG header (%x %x %x %x)",
						  (uint8_t)blk[0], (uint8_t)blk[1], (uint8_t)blk[2],
						  (uint8_t)blk[3]);
			show("XNULOG", msg, n, 0xff402000);
			return;
		}
	unsigned n = fmt_snprintf(msg, sizeof(msg), "sweetlog v%u size %x total %lu seq %lu\n",
				  h.version, h.size, h.total, h.seq);
	if (h.size != XNU_RING_SIZE || !h.total) {
		show("XNULOG", msg, n, 0xff402000);
		return;
	}
	/* The last SHOWLOG_XNU_TAIL bytes, whole blocks, oldest first. */
	uint64_t want_bytes = h.total < SHOWLOG_XNU_TAIL ? h.total : SHOWLOG_XNU_TAIL;
	uint64_t from = h.total - want_bytes;
	vcopy(text, msg, n);
	text_len = n;
	for (uint64_t pos = from; pos < h.total;) {
		uint32_t off = pos % XNU_RING_SIZE, b = off / BLOCK;
		if (ufs_scratch_read(UFS_SCRATCH_BLOCKS + 1 + b, 1, blk)) {
			show("XNULOG read err", msg, n, 0xff400000);
			return;
		}
		uint32_t take = BLOCK - off % BLOCK;
		if (take > h.total - pos)
			take = h.total - pos;
		vcopy(text + text_len, blk + off % BLOCK, take);
		text_len += take;
		pos += take;
	}
	show("XNULOG", text, text_len, 0xff000000);
}

static int cur_magic_ok(const char *m)
{
	static const char want[8] = { 'S', 'W', 'E', 'E', 'T', 'C', 'U', 'R' };
	for (int i = 0; i < 8; i++)
		if (m[i] != want[i])
			return 0;
	return 1;
}

/* One "cursor" block (RAM mirror or UFS): metadata line plus the ring tail. */
static void show_cursor(const char *what, const char *src)
{
	char msg[128];
	vcopy(cblock, src, BLOCK);
	struct sweet_cursor *c = (struct sweet_cursor *)cblock;
	if (!cur_magic_ok(c->magic)) {
		unsigned n = fmt_snprintf(msg, sizeof(msg), "no SWEETCUR %x %x %x %x %x %x %x %x",
		    (uint8_t)c->magic[0], (uint8_t)c->magic[1], (uint8_t)c->magic[2],
		    (uint8_t)c->magic[3], (uint8_t)c->magic[4], (uint8_t)c->magic[5],
		    (uint8_t)c->magic[6], (uint8_t)c->magic[7]);
		show(what, msg, n, 0xff402000);
		return;
	}
	unsigned n = fmt_snprintf(msg, sizeof(msg), "seq %u bytes %u total %lu err %u flush %u lba %lx\n",
	    c->seq, c->bytes, c->total, c->err, c->flushes, c->err_lba);
	vcopy(text, msg, n);
	text_len = n;
	unsigned bytes = c->bytes > (unsigned)sizeof(c->data) ? (unsigned)sizeof(c->data) : c->bytes;
	vcopy(text + text_len, c->data, bytes);
	text_len += bytes;
	show(what, text, text_len, 0xff000000);
}

/* The RAM-log rescue area: header "SWEETRSC", u64 total, u32 bytes, then the
 * last bytes of the previous kernel's ring, written by ramlog.c before this
 * boot loads anything over that memory. */
static void show_rescue(void)
{
	struct { char magic[8]; uint64_t total; uint32_t bytes; } h;
	char msg[128];
	unsigned n;
	static const char want[8] = { 'S', 'W', 'E', 'E', 'T', 'R', 'S', 'C' };

	if (ufs_rescue_read(0, 1, text)) {
		show("RESCUE", "read err", 8, 0xff400000);
		return;
	}
	vcopy(&h, text, sizeof(h));
	for (int i = 0; i < 8; i++) {
		if (h.magic[i] != want[i]) {
			n = fmt_snprintf(msg, sizeof(msg), "no SWEETRSC %x %x %x %x %x %x %x %x",
			    (uint8_t)h.magic[0], (uint8_t)h.magic[1], (uint8_t)h.magic[2],
			    (uint8_t)h.magic[3], (uint8_t)h.magic[4], (uint8_t)h.magic[5],
			    (uint8_t)h.magic[6], (uint8_t)h.magic[7]);
			show("RESCUE", msg, n, 0xff402000);
			return;
		}
	}
	uint32_t tail = h.bytes < 12288u ? h.bytes : 12288u;
	uint64_t start = 4096u + (uint64_t)h.bytes - tail;
	n = fmt_snprintf(msg, sizeof(msg), "total %lu bytes %u\n", h.total, h.bytes);
	vcopy(text, msg, n);
	text_len = n;
	uint32_t got = 0;
	while (got < tail) {
		uint64_t at = start + got;
		uint32_t blk = (uint32_t)(at / BLOCK), off = (uint32_t)(at % BLOCK);
		uint32_t take = BLOCK - off < tail - got ? BLOCK - off : tail - got;
		if (ufs_rescue_read(blk, 1, cblock)) {
			show("RESCUE", "read err", 8, 0xff400000);
			return;
		}
		vcopy(text + text_len, cblock + off, take);
		text_len += take;
		got += take;
	}
	show("RESCUE", text, text_len, 0xff001040);
}

/* Write self-test. The kernel has never put a single block at the end of
 * userdata, and every board that logs from XNU depends on that write path, so
 * prove it from the shim, where the SCSI result can actually be printed:
 * build a cursor block, write it to scratch block 62 (63 stays the kernel's),
 * read it back with a fresh command and compare. wr/rd are 0 on success or the
 * negated scsi() stage: -1 timed out, -(0x100|ocs), -3 bad UPIU,
 * -(0x200|asc<<8|ascq). */
static void show_ufstest(void)
{
	static char wblock[BLOCK] __attribute__((aligned(4096)));
	static char rblock[BLOCK] __attribute__((aligned(4096)));
	static const char magic[8] = { 'S', 'W', 'E', 'E', 'T', 'C', 'U', 'R' };
	static const char tag[] = "SHIMTEST WRITE OK";
	static const char hex[] = "0123456789abcdef";
	const unsigned taglen = sizeof(tag) - 1;
	unsigned idx = UFS_SCRATCH_BLOCKS - 2;
	char msg[192], *p;
	unsigned i;

	vzero(wblock, BLOCK);
	struct sweet_cursor *w = (struct sweet_cursor *)wblock;
	vcopy(w->magic, magic, 8);
	w->seq = 0x51;
	w->total = 0x51;
	w->bytes = taglen;
	vcopy(w->data, tag, taglen);

	int wrc = ufs_scratch_write(idx, 1, wblock);
	int rrc = ufs_scratch_read(idx, 1, rblock);

	struct sweet_cursor *r = (struct sweet_cursor *)rblock;
	int match = rrc == 0 && cur_magic_ok(r->magic) && r->bytes == taglen;
	for (i = 0; match && i < taglen; i++)
		if (r->data[i] != tag[i])
			match = 0;

	p = msg + fmt_snprintf(msg, sizeof(msg), "wr %d rd %d match %d\n", wrc, rrc, match);
	for (i = 0; i < 16; i++) {
		*p++ = hex[(uint8_t)rblock[i] >> 4];
		*p++ = hex[(uint8_t)rblock[i] & 15];
		*p++ = ' ';
	}
	*p++ = '\n';
	for (i = 0; i < taglen && i < sizeof(r->data); i++)
		*p++ = (char)r->data[i];
	show("UFSTEST", msg, (unsigned)(p - msg), 0xff002060);
}

void showlog_run(int ufs_ok)
{
	if (!ufs_ok) {
		show("SHOWLOG no UFS", "", 0, 0xff400000);
		return;
	}
	show_shim_log();
	/* Straight out of DRAM, rescued before this boot overwrote it: this is
	 * the only copy of a run that hung before it could write anything. */
	show_rescue();
	/* RAM mirror first: it is written straight from the ring with no locks
	 * and no I/O, so it holds the true tail of a run that hung. */
	show_cursor("MIRCUR", (const char *)(XNU_MIRROR_PA + XNU_CURSOR_OFF));
	{
		/* The kernel's ring writer also drops the same block at scratch
		 * block 63; that copy survives if the RAM mirror does not. */
		if (ufs_scratch_read(UFS_SCRATCH_BLOCKS - 1, 1, text)) {
			show("DISKCUR", "read err", 8, 0xff400000);
		} else {
			show_cursor("DISKCUR", text);
		}
	}
	show_ufstest();
	show_xnu_log();
	con_clear(0xff004000);
	con_text("SHOWLOG done", 12, YELLOW);
	delay_ms(SHOWLOG_PAGE_MS);
}
