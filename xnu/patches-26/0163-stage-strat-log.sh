#!/bin/bash
# 0163: log the byte offsets the VFS asks the driver for, and read raw device
# blocks through /dev/ufsroot0, to separate "driver returns junk" from
# "HFS+ resolves the file to the wrong blocks".
set -euo pipefail

[[ -f bsd/kern/kern_exec.c ]] || { echo "not in an xnu source root: $PWD" >&2; exit 1; }

python3 - <<'PY'
from pathlib import Path

# --- 1. strategy logging hook in sweet_ufs.c ------------------------------
u = Path("bsd/dev/sweet_ufs.c")
s = u.read_text()
if "sweet_strat_log" not in s:
    anchor = "static void\nsweet_ufs_strategy(buf_t bp)\n{\n"
    assert s.count(anchor) == 1, "strategy anchor"
    s = s.replace(anchor, anchor + "\tint slog = sweet_strat_log;\n", 1)
    old = '\tsweet_trace("STRAT rd=%d off=%llu cnt=%u\\n", rd, off, count);\n'
    assert s.count(old) == 1, "trace line"
    s = s.replace(old, old + """	if (slog && slog <= 12) {
		sweet_strat_log = slog + 1;
		printf("STRATLOG rd=%d blkno=%lld sec=%u off=%llu cnt=%u\\n",
		    rd, (long long)buf_blkno(bp), su.secsize,
		    (unsigned long long)off, count);
	}
""", 1)
    anchor2 = 'static LCK_GRP_DECLARE(sweet_ufs_grp, "sweet_ufs");'
    assert s.count(anchor2) == 1
    s = s.replace(anchor2, "int sweet_strat_log;\n\n" + anchor2, 1)
    u.write_text(s)
    print("sweet_ufs.c: strategy log hook")

# --- 2. raw device read helper + calls in kern_exec.c --------------------
p = Path("bsd/kern/kern_exec.c")
s = p.read_text()
if "sweet_probe_raw" not in s:
    anchor = "static const char * init_programs[] = {\n"
    helper = r'''extern int sweet_strat_log;

static void
sweet_probe_raw(off_t rel_off, const char *tag)
{
	vnode_t vp = NULLVP;
	buf_t bp = NULL;
	int err;
	char *d;
	vfs_context_t ctx = vfs_context_current();
	kauth_cred_t cr = vfs_context_ucred(ctx);

	err = vnode_lookup("/dev/ufsroot0", 0, &vp, ctx);
	if (err) {
		printf("RAW %s lookup err %d\n", tag, err);
		return;
	}
	err = buf_bread(vp, rel_off / 512, 4096, cr, &bp);
	if (err) {
		printf("RAW %s off=%lld err=%d\n", tag, (long long)rel_off, err);
		vnode_put(vp);
		return;
	}
	d = (char *)buf_dataptr(bp);
	printf("RAW %s off=%lld b=%02x%02x%02x%02x %02x%02x%02x%02x\n", tag,
	    (long long)rel_off, (unsigned char)d[0], (unsigned char)d[1],
	    (unsigned char)d[2], (unsigned char)d[3], (unsigned char)d[4],
	    (unsigned char)d[5], (unsigned char)d[6], (unsigned char)d[7]);
	buf_brelse(bp);
	vnode_put(vp);
}

static const char * init_programs[] = {
'''
    assert s.count(anchor) == 1
    s = s.replace(anchor, helper, 1)

    anchor2 = "load_init_program(proc_t p)\n{\n"
    assert s.count(anchor2) == 1
    s = s.replace(anchor2, anchor2 + """	/* Raw device reads: is the driver itself returning good data? */
	sweet_probe_raw(1024, "vhdr");
	sweet_probe_raw(8LL * 1024 * 1024 * 1024, "8G");
	sweet_strat_log = 1;
	sweet_probe_file("/sbin/launchd", 0);
	sweet_probe_file("/sbin/launchd", 600000);
	sweet_strat_log = 0;
""", 1)
    p.write_text(s)
    print("kern_exec.c: raw + offset probes staged")
PY
