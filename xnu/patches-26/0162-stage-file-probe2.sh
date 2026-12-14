#!/bin/bash
# Second-round file-data probes: is the zero data offset-aligned or is the
# file's data simply missing past some point on the device?
set -euo pipefail

[[ -f bsd/kern/kern_exec.c ]] || { echo "not in an xnu source root: $PWD" >&2; exit 1; }
[[ -f bsd/kern/kern_exec.c.0162 ]] && exit 0

python3 - <<'PY'
from pathlib import Path

p = Path("bsd/kern/kern_exec.c")
s = p.read_text()

helper = r'''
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
		printf("PROBE %s off=%lld lookup err %d\n", path, (long long)off, err);
		return;
	}
	memset(buf, 0xcc, sizeof(buf));
	err = vn_rdwr(UIO_READ, vp, buf, sizeof(buf), off, UIO_SYSSPACE,
	    IO_NODELOCKED, cr, &resid, vfs_context_proc(ctx));
	printf("PROBE %s off=%lld err=%d resid=%d b=%02x%02x%02x%02x %02x%02x%02x%02x\n",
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
assert s.count(anchor) == 1
if "sweet_probe_file" not in s:
    s = s.replace(anchor, helper.lstrip("\n"), 1)

anchor2 = "load_init_program(proc_t p)\n{\n"
assert s.count(anchor2) == 1
s = s.replace(anchor2, anchor2 + """	/* Which offsets of a file read back real bytes? */
	sweet_probe_file("/sbin/launchd", 0);
	sweet_probe_file("/sbin/launchd", 1);
	sweet_probe_file("/sbin/launchd", 8192);
	sweet_probe_file("/sbin/launchd", 200000);
	sweet_probe_file("/sbin/launchd", 400000);
	sweet_probe_file("/sbin/launchd", 550000);
	sweet_probe_file("/sbin/launchd", 600000);
	sweet_probe_file("/sbin/launchd", 619000);
	sweet_probe_file("/usr/lib/dyld", 0);
	sweet_probe_file("/usr/lib/dyld", 700000);
	sweet_probe_file("/usr/lib/dyld", 1300000);
	sweet_probe_file("/System/Library/CoreServices/SystemVersion.plist", 0);
""", 1)

p.write_text(s)
print("kern_exec.c: probe round 2 staged")
PY
