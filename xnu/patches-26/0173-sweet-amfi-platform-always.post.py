#!/usr/bin/env python3
"""0173: always grant CS_PLATFORM_BINARY in the sweet AMFI signature hook,
and log which vnodes pass through it.

k24 (stage59) printed the first userspace panic:

  userspace panic: boot task is not a platform binary (fsck, /sbin/fsck)

launchd runs csops(fsck, CS_OPS_STATUS) and checks bit 26
(CS_PLATFORM_BINARY).  On iOS 16 (patch 0035/0036) the bit came from
sweet_amfi_vnode_check_signature() gated on (vfs_flags(mp) & MNT_ROOTFS).
For fsck on k24 the gated condition evidently did not hold (or the hook was
not reached for fsck's vnode).  Drop the gate: every signature that gets
this far is on the boot root volume, so mark it CS_SIGNED |
CS_PLATFORM_BINARY unconditionally.

Diagnostics: print the vnode name, its mount flags and the resulting
cs_flags for the first 24 signatures, and for every fsck/launchd call, so
the next boot shows whether the hook fires for fsck at all and what
MNT_ROOTFS was.
"""
import pathlib
import sys

p = pathlib.Path("bsd/kern/sweet_amfi.c")
s = p.read_text()
if "SWEET AMFI: sig %s" in s:
    print("0173: already applied")
    sys.exit(0)

inc = "#include <sys/vnode.h>\n"
if "#include <sys/vnode_internal.h>" not in s:
    if s.count(inc) != 1:
        print(f"0173: include anchor count={s.count(inc)}")
        sys.exit(1)
    s = s.replace(inc, inc + "#include <sys/vnode_internal.h>\n")

anchor = """	mount_t mp = vnode_mount(vp);
	*cs_flags |= CS_SIGNED;
	if (mp != NULL && (vfs_flags(mp) & MNT_ROOTFS)) {
		*cs_flags |= CS_PLATFORM_BINARY;
	}
"""
if s.count(anchor) != 1:
    print(f"0173: anchor count={s.count(anchor)}")
    sys.exit(1)

repl = """	mount_t mp = vnode_mount(vp);
	*cs_flags |= CS_SIGNED;
	/* 0173: every signature here belongs to the boot root volume */
	*cs_flags |= CS_PLATFORM_BINARY;
	{
		static int sweet_sig_log;
		const char *nm = vp->v_name ? vp->v_name : "?";
		if (sweet_sig_log < 24 || !strcmp(nm, "fsck") || !strcmp(nm, "launchd")) {
			printf("SWEET AMFI: sig %s mnt=0x%x flags=0x%x\\n", nm,
			    mp ? (unsigned)vfs_flags(mp) : 0u, *cs_flags);
		}
		if (sweet_sig_log < 24) {
			sweet_sig_log++;
		}
	}
"""
s = s.replace(anchor, repl)
p.write_text(s)
print("0173: sweet_amfi.c updated")