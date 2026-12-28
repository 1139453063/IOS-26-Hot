#!/usr/bin/env python3
"""0227: list ATTR_CMN_FULLPATH as a valid common attribute on every volume.

ios-hyper 0019: Darwin 27's CoreServicesInternal reads the root volume's
ATTR_VOL_ATTRIBUTES once and drops from every URL resource property's
attribute group what the volume does not list as valid.  Without
ATTR_CMN_FULLPATH no bundle had a canonical path, LaunchServices could not
make a node for any bundle (registered no application: lsfix total=0) and
SpringBoard died of "Got nil for _systemAppInfo".
"""
from pathlib import Path
p = Path("bsd/vfs/vfs_attrlist.c")
s = p.read_text()
new = "\t                         ATTR_CMN_DATA_PROTECT_FLAGS | ATTR_CMN_FULLPATH)\n"
if new in s:
    print("0227: already patched")
    raise SystemExit(0)
old = "\t                         ATTR_CMN_DATA_PROTECT_FLAGS)\n"
if s.count(old) != 1:
    raise SystemExit("0227: VFS_DFLT_ATTR_CMN tail count=%d" % s.count(old))
s = s.replace(old, new, 1)
p.write_text(s)
print("0227: patched vfs_attrlist.c (VFS_DFLT_ATTR_CMN + ATTR_CMN_FULLPATH)")
