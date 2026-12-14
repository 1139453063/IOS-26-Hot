#!/usr/bin/env python3
"""Census of decmpfs (transparently compressed) files under an apfs-fuse mount.

  decmpfs-census.py MOUNT_DIR

Walks MOUNT_DIR/root and reports, per decmpfs compression type, how many files
carry a com.apple.decmpfs xattr, what apfs-fuse reports as their size, and how
many files are zero length without such an xattr (i.e. data apfs-fuse lost).
"""
import collections
import os
import struct
import sys

root = sys.argv[1]
hist = collections.Counter()
examples = collections.defaultdict(list)
zeros = 0
files = 0

for dp, _dns, fns in os.walk(os.path.join(root, "root")):
    for fn in fns:
        p = os.path.join(dp, fn)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        files += 1
        try:
            blob = os.getxattr(p, "com.apple.decmpfs")
        except OSError:
            blob = None
        if blob and len(blob) >= 8:
            magic, typ = struct.unpack("<II", blob[:8])
            hist[typ] += 1
            if len(examples[typ]) < 4:
                examples[typ].append((p[len(root):], st.st_size, len(blob)))
        elif st.st_size == 0:
            zeros += 1

print("files", files, "zero-size-without-decmpfs", zeros)
for typ, n in hist.most_common(16):
    print("decmpfs type", typ, "count", n)
for typ in sorted(examples):
    for e in examples[typ]:
        print("  type", typ, e)