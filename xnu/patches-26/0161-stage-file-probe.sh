#!/bin/bash
# File-data probes for "exec of /sbin/launchd read 4096 bytes of zeros".
#
# k12 proved the vnode is right (size 620432, mode 755, resid 0) but the first
# 4 KiB came back all zeros, so the question is whether *any* file data reads
# work, or only this file's blocks.  Read a few known files at several offsets
# with the buffer pre-filled with 0xcc, so 0xcc means "nothing was written"
# and 00 means "the filesystem handed us zeros".
set -euo pipefail

[[ -f bsd/kern/kern_exec.c ]] || { echo "not in an xnu source root: $PWD" >&2; exit 1; }

python3 - <<'PY'
from pathlib import Path

p = Path("bsd/kern/kern_exec.c")
s = p.read_text()

helper = '''
static void
sweet_probe_file(const char *path, off_t off)
{
	vnode_t vp = NULLVP;
	int err, resid = 0;
	char buf[16];
	vfs_context_t ctx = vfs_context_current();
	kauth_cred_t cr = vfs_context_ucred(ctx);

	err = vnode_lookup(path, 0, &vp, ctx);
	if (err) {
		printf("PROBE %s off=%lld lookup err %d\\n", path, (long long)off, err);
		return;
	}
	memset(buf, 0xcc, sizeof(buf));
	err = vn_rdwr(UIO_READ, vp, buf, sizeof(buf), off, UIO_SYSSPACE,
	    IO_NODELOCKED, cr, &resid, vfs_context_proc(ctx));
	printf("PROBE %s off=%lld err=%d resid=%d b=%02x%02x%02x%02x %02x%02x%02x%02x\\n",
	    path, (long long)off, err, resid,
	    (unsigned char)buf[0], (unsigned char)buf[1],
	    (unsigned char)buf[2], (unsigned char)buf[3],
	    (unsigned char)buf[4], (unsigned char)buf[5],
	    (unsigned char)buf[6], (unsigned char)buf[7]);
	vnode_put(vp);
}

static const char * init_programs[] = {
'''

anchor = "static const char * init_programs[] = {\n"
assert s.count(anchor) == 1, "init_programs anchor not unique"
s = s.replace(anchor, helper.lstrip("\n"), 1)

anchor2 = "load_init_program(proc_t p)\n{\n"
assert s.count(anchor2) == 1, "load_init_program anchor not unique"
s = s.replace(anchor2, anchor2 + """	/* What do file data reads actually return at this point? */
	sweet_probe_file("/sbin/launchd", 0);
	sweet_probe_file("/sbin/launchd", 4096);
	sweet_probe_file("/sbin/launchd", 65536);
	sweet_probe_file("/sbin/launchd", 600000);
	sweet_probe_file("/usr/lib/dyld", 0);
	sweet_probe_file("/usr/lib/dyld", 4096);
	sweet_probe_file("/System/Library/CoreServices/SystemVersion.plist", 0);
	sweet_probe_file("/private/var/keybags/systembag.kb", 0);
""", 1)

p.write_text(s)
print("kern_exec.c: file probes staged")
PY