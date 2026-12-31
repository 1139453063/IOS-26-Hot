#!/usr/bin/env python3
"""0258: inject librcpatch.dylib into every process and add @all target.

Non-injected daemons were still hitting the LRCPC2 (LDAPUR) sleh trap at
~212k/s, dominated by CoreData/IDSFoundation.  Extract librcpatch.dylib
from the overlay into ramfs, widen exec_inject_env's process matcher with
an @all token, and add one inject.conf rule so every exec gets the small
in-process LDAPUR -> LDUR rewriter.  SpringBoard/backboardd keep their
existing libhot_sysfix injection; the extra library is harmless there.
"""
from pathlib import Path

# ---- vfs_syscalls.c: conf + overlay extractor ----
p = Path("bsd/vfs/vfs_syscalls.c")
s = p.read_text()
if "0258 global lrcpc2 rcpatch" in s:
    print("0258: vfs_syscalls.c already applied")
else:
    old_conf = ('\t    /* 0232 launchd early varstore: restore /private/var before launchd main() */\n'
                '\t    "/private/var/local/lib/libhot_early.dylib launchd.darwin\\n";\n')
    new_conf = ('\t    /* 0232 launchd early varstore: restore /private/var before launchd main() */\n'
                '\t    "/private/var/local/lib/libhot_early.dylib launchd.darwin\\n"\n'
                '\t    /* 0258 global lrcpc2 rcpatch: patch CoreData/IDSFoundation in every process */\n'
                '\t    "/private/var/local/lib/librcpatch.dylib @all\\n";\n')
    assert s.count(old_conf) == 1, s.count(old_conf)
    s = s.replace(old_conf, new_conf, 1)

    old_match = ('\t\t} else if (strcmp(rp, "usr/local/lib/libhot_early.dylib") == 0) {\n'
                 '\t\t\tbase = "libhot_early.dylib";\n'
                 '\t\t} else {\n')
    new_match = ('\t\t} else if (strcmp(rp, "usr/local/lib/libhot_early.dylib") == 0) {\n'
                 '\t\t\tbase = "libhot_early.dylib";\n'
                 '\t\t} else if (strcmp(rp, "usr/local/lib/librcpatch.dylib") == 0) {\n'
                 '\t\t\tbase = "librcpatch.dylib";\n'
                 '\t\t} else {\n')
    assert s.count(old_match) == 1, s.count(old_match)
    s = s.replace(old_match, new_match, 1)

    old_count = ('\t/* 0232 launchd early varstore: liblogdhid + librootfix9 + libhot_early */\n'
                 '\tif (extracted >= 3) {\n'
                 '\t\tprintf("SWEET OVERLAY: extra libs ramfs %d files\\n", extracted);\n')
    new_count = ('\t/* 0232 launchd early varstore: liblogdhid + librootfix9 + libhot_early\n'
                 '\t * 0258 global lrcpc2 rcpatch: + librcpatch */\n'
                 '\tif (extracted >= 4) {\n'
                 '\t\tprintf("SWEET OVERLAY: extra libs ramfs %d files\\n", extracted);\n')
    assert s.count(old_count) == 1, s.count(old_count)
    s = s.replace(old_count, new_count, 1)
    p.write_text(s)
    print("0258: vfs_syscalls.c patched")

# ---- kern_exec.c: @all match token ----
p = Path("bsd/kern/kern_exec.c")
s = p.read_text()
if "0258 @all" in s:
    print("0258: kern_exec.c already applied")
else:
    old = ('\t\t\t\t} else if (wlen == namelen && namelen != 0 &&\n'
           '\t\t\t\t    strncmp(word, name, namelen) == 0) {\n'
           '\t\t\t\t\tmatched = true;\n'
           '\t\t\t\t}\n')
    new = ('\t\t\t\t} else if (wlen == 4 && strncmp(word, "@all", 4) == 0) {\n'
           '\t\t\t\t\t/* 0258 @all: every exec gets librcpatch.dylib */\n'
           '\t\t\t\t\tmatched = true;\n'
           '\t\t\t\t} else if (wlen == namelen && namelen != 0 &&\n'
           '\t\t\t\t    strncmp(word, name, namelen) == 0) {\n'
           '\t\t\t\t\tmatched = true;\n'
           '\t\t\t\t}\n')
    assert s.count(old) == 1, s.count(old)
    s = s.replace(old, new, 1)
    p.write_text(s)
    print("0258: kern_exec.c patched")
