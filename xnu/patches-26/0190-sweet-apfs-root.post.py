#!/usr/bin/env python3
"""0190: sweet APFS + ramfs read-only root support (ported from ios-hyper).

Runs as a post hook in the XNU source root after patches-26.  Copies
fs/apfs and fs/ramfs from the repo's xnu/apfs-root staging tree, adds
them to bsd/conf/files and config/MASTER, and registers both in
vfs_conf.c (APFS before mockfs so apfs_mountroot is tried for rd=...).
"""
import os
import pathlib
import shutil
import sys

ROOT = pathlib.Path.cwd()
cands = []
ws = os.environ.get("GITHUB_WORKSPACE")
if ws:
    cands.append(pathlib.Path(ws) / "xnu/apfs-root/fs")
cands += [ROOT.parent.parent / "xnu/apfs-root/fs", ROOT / "xnu/apfs-root/fs"]
src = next((p for p in cands if p.is_dir()), None)
if src is None:
    print("0190: no xnu/apfs-root/fs staging tree found; candidates:", cands)
    sys.exit(1)

for name in ("apfs", "ramfs"):
    dst = ROOT / "bsd/miscfs" / name
    if dst.exists():
        print(f"0190: {dst} exists (keep existing)")
    else:
        shutil.copytree(src / name, dst)
        print(f"0190: staged {dst}")


def patch(path, fn):
    p = ROOT / path
    s = p.read_text()
    ns = fn(s)
    if ns == s:
        print(f"0190: {path} unchanged (already patched or anchor not hit)")
        return
    p.write_text(ns)
    print(f"0190: patched {path}")


def files_fn(s):
    marker = "/* 0190 apfs/ramfs */"
    if marker in s:
        return s
    lines = (marker + "\n"
             "bsd/miscfs/apfs/apfs_deflate.c\t\toptional apfs\n"
             "bsd/miscfs/apfs/apfs_zbitmap.c\t\toptional apfs\n"
             "bsd/miscfs/apfs/apfs_lib.c\t\toptional apfs\n"
             "bsd/miscfs/apfs/apfs_write.c\t\toptional apfs\n"
             "bsd/miscfs/apfs/apfs_store.c\t\toptional apfs\n"
             "bsd/miscfs/apfs/apfs_vfsops.c\t\toptional apfs\n"
             "bsd/miscfs/apfs/apfs_vnops.c\t\toptional apfs\n"
             "bsd/miscfs/ramfs/ramfs.c\t\toptional ramfs\n")
    anchor = "bsd/miscfs/mockfs/mockfs_vfsops.c\t\toptional mockfs\n"
    if anchor in s:
        return s.replace(anchor, anchor + lines, 1)
    # fallback: before routefs
    anchor = "bsd/miscfs/routefs/routefs_ops.c"
    i = s.find(anchor)
    if i < 0:
        return s
    return s[:i] + lines + s[i:]


def makefile_fn(s):
    if "apfs_deflate.o_CFLAGS_ADD" in s:
        return s
    anchor = "fbt_arm.o_CFLAGS_ADD += $(CFLAGS_NOLTO_FLAG)\n"
    add = ("\n# 0190: libdeflate arm headers include the compiler resource headers\n"
           "apfs_deflate.o_CFLAGS_ADD += -idirafter $(shell $(CC) -print-resource-dir)/include\n")
    if anchor in s:
        return s.replace(anchor, anchor + add, 1)
    return s


def master_fn(s):
    if "options\t\tAPFS" in s or "\noptions\t\tAPFS" in s:
        return s
    anchor = "options\t\tMOCKFS"
    i = s.find(anchor)
    if i < 0:
        return s
    j = s.find("\n", i)
    return s[:j + 1] + "options\t\tAPFS\t\t# Apple File System, read only\t# <apfs>\noptions\t\tRAMFS\t\t# Read-write filesystem in memory\t# <ramfs>\n" + s[j + 1:]


def vfs_conf_fn(s):
    if "FT_APFS" in s:
        return s
    # 1) externs after MOCKFS extern block
    a = "#if MOCKFS\nextern  struct vfsops mockfs_vfsops;\nextern  int mockfs_mountroot(mount_t, vnode_t, vfs_context_t);\n#endif /* MOCKFS */\n"
    assert s.count(a) == 1, "mockfs extern anchor"
    s = s.replace(a, a + "\n#if RAMFS\nextern  struct vfsops ramfs_vfsops;\n#endif /* RAMFS */\n\n#if APFS\nextern  struct vfsops apfs_vfsops;\nextern  int apfs_mountroot(mount_t, vnode_t, vfs_context_t);\n#endif /* APFS */\n", 1)
    # 2) enum fs_type_num
    old = "\tFT_MOCKFS  = 0x6D6F636B\n};"
    assert s.count(old) == 1, "enum fs_type_num anchor"
    s = s.replace(old, "\tFT_MOCKFS  = 0x6D6F636B,\n\tFT_RAMFS   = 0x72616D66,\n\tFT_APFS    = 0x61706673\n};", 1)
    # 3) vfstbllist entries before #if MOCKFS
    old = "#if MOCKFS\n\t/* If we are configured for it, mockfs should always be the last standard entry (and thus the last FS we attempt mountroot with) */"
    assert s.count(old) == 1, "vfstbllist anchor"
    entries = """#if RAMFS
\t{
\t\t.vfc_vfsops = &ramfs_vfsops,
\t\t.vfc_name = "ramfs",
\t\t.vfc_typenum = FT_RAMFS,
\t\t.vfc_refcount = 0,
\t\t.vfc_flags = MNT_LOCAL,
\t\t.vfc_mountroot = NULL,
\t\t.vfc_next = NULL,
\t\t.vfc_reserved1 = 0,
\t\t.vfc_reserved2 = 0,
\t\t.vfc_vfsflags = VFC_VFSGENERICARGS | VFC_VFS64BITREADY | VFC_VFSNATIVEXATTR,
\t\t.vfc_descptr = NULL,
\t\t.vfc_descsize = 0,
\t\t.vfc_sysctl = NULL
\t},
#endif /* RAMFS */

#if APFS
\t{
\t\t.vfc_vfsops = &apfs_vfsops,
\t\t.vfc_name = "apfs",
\t\t.vfc_typenum = FT_APFS,
\t\t.vfc_refcount = 0,
\t\t.vfc_flags = MNT_LOCAL | MNT_RDONLY,
\t\t.vfc_mountroot = apfs_mountroot,
\t\t.vfc_next = NULL,
\t\t.vfc_reserved1 = 0,
\t\t.vfc_reserved2 = 0,
\t\t.vfc_vfsflags = VFC_VFSGENERICARGS | VFC_VFS64BITREADY | VFC_VFSNATIVEXATTR,
\t\t.vfc_descptr = NULL,
\t\t.vfc_descsize = 0,
\t\t.vfc_sysctl = NULL
\t},
#endif /* APFS */

"""
    s = s.replace(old, entries + old, 1)
    # 4) opv desc externs
    old = "#if MOCKFS\nextern const struct vnodeopv_desc mockfs_vnodeop_opv_desc;\n#endif /* MOCKFS */\n"
    assert s.count(old) == 1, "opv extern anchor"
    s = s.replace(old, old + "\n#if RAMFS\nextern const struct vnodeopv_desc ramfs_vnodeop_opv_desc;\nextern const struct vnodeopv_desc ramfs_fifoop_opv_desc;\n#endif /* RAMFS */\n\n#if APFS\nextern const struct vnodeopv_desc apfs_vnodeop_opv_desc;\n#endif /* APFS */\n", 1)
    # 5) opv list
    old = "#if MOCKFS\n\t&mockfs_vnodeop_opv_desc,\n#endif /* MOCKFS */\n\tNULL\n};"
    assert s.count(old) == 1, "opv list anchor"
    s = s.replace(old, "#if MOCKFS\n\t&mockfs_vnodeop_opv_desc,\n#endif /* MOCKFS */\n#if RAMFS\n\t&ramfs_vnodeop_opv_desc,\n#if FIFO && SOCKETS\n\t&ramfs_fifoop_opv_desc,\n#endif\n#endif /* RAMFS */\n#if APFS\n\t&apfs_vnodeop_opv_desc,\n#endif /* APFS */\n\tNULL\n};", 1)
    return s


patch("bsd/conf/files", files_fn)
patch("bsd/conf/Makefile.arm64", makefile_fn)
patch("config/MASTER", master_fn)
patch("bsd/vfs/vfs_conf.c", vfs_conf_fn)
print("0190: done")
