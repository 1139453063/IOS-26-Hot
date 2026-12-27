#!/usr/bin/env python3
"""0224: extract runmigrator from /chosen/sweet-overlay into ramfs.

The APFS root is read-only and the generic overlay extractor is skipped on
this route (0204).  0208 pulls liblogdhid/librootfix9 out of the overlay;
hook the same file walk to also install private/var/local/bin/runmigrator
with mode 0755 so launchd's com.apple.sweet-migrator job can exec it.

The job runs in the mobile user domain (uid 501), so make /private/var/local
world-writable in ramfs to let runmigrator write its one-shot marker
/private/var/local/runmigrator.done.
"""
from pathlib import Path

p = Path("bsd/vfs/vfs_syscalls.c")
s = p.read_text()
if "0224 runmigrator ramfs" in s:
    print("0224: vfs_syscalls.c already applied")
else:
    old = """\t\tconst char *base = NULL;
\t\tif (strcmp(rp, "usr/local/lib/liblogdhid.dylib") == 0) {
\t\t\tbase = "liblogdhid.dylib";
"""
    new = """\t\t/* 0224 runmigrator ramfs: install the LaunchServices migrator
\t\t * helper for the com.apple.sweet-migrator launchd job. */
\t\tif (strcmp(rp, "private/var/local/bin/runmigrator") == 0) {
\t\t\tchar rmpath[64] = "/private/var/local/bin/runmigrator";
\t\t\tsweet_ov_mkdirs_parent(rmpath);
\t\t\tint rmerr = sweet_ov_write_file(rmpath, bytes + data_pos, fsize, 0755, 0, 0);
\t\t\tif (rmerr == 0) {
\t\t\t\tsweet_ov_setattr("/private/var/local", 0777, 0, 0);
\t\t\t\textracted++;
\t\t\t\tprintf("SWEET OVERLAY: runmigrator ramfs %llu bytes\\n",
\t\t\t\t    (unsigned long long)fsize);
\t\t\t} else {
\t\t\t\tlast_err = rmerr;
\t\t\t}
\t\t\tcontinue;
\t\t}
\t\tconst char *base = NULL;
\t\tif (strcmp(rp, "usr/local/lib/liblogdhid.dylib") == 0) {
\t\t\tbase = "liblogdhid.dylib";
"""
    assert s.count(old) == 1, s.count(old)
    s = s.replace(old, new, 1)
    p.write_text(s)
    print("0224: vfs_syscalls.c patched")