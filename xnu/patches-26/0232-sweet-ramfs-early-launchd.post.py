#!/usr/bin/env python3
"""0232: ios-hyper style early var_store restore inside launchd.darwin.

Extract libhot_early.dylib from /chosen/sweet-overlay into
/private/var/local/lib and add it to the exec_inject conf for
launchd.darwin.  The kernel lazy extractor runs during stage0's execve of
/sbin/launchd.darwin (after stage0 mounted ramfs on /private/var and copied
the skeleton), so the library is present before dyld runs its constructor in
launchd.darwin.  That constructor synchronously runs `var_store load` and
lays the 24C101 migration-done markers before launchd main() starts any
daemon (matching ios-hyper init/init.c restore_var ordering).
"""
from pathlib import Path

p = Path("bsd/vfs/vfs_syscalls.c")
s = p.read_text()
if "0232 launchd early varstore" in s:
    print("0232: vfs_syscalls.c already applied")
else:
    old_conf = '\t    "/private/var/local/lib/librootfix9.dylib com.apple.migrationpluginwrapper\\n";\n'
    new_conf = ('\t    "/private/var/local/lib/librootfix9.dylib com.apple.migrationpluginwrapper\\n"\n'
                '\t    /* 0232 launchd early varstore: restore /private/var before launchd main() */\n'
                '\t    "/private/var/local/lib/libhot_early.dylib launchd.darwin\\n";\n')
    assert s.count(old_conf) == 1, s.count(old_conf)
    s = s.replace(old_conf, new_conf, 1)

    old_match = ('\t\tif (strcmp(rp, "usr/local/lib/liblogdhid.dylib") == 0) {\n'
                 '\t\t\tbase = "liblogdhid.dylib";\n'
                 '\t\t} else if (strcmp(rp, "usr/local/lib/librootfix9.dylib") == 0) {\n'
                 '\t\t\tbase = "librootfix9.dylib";\n'
                 '\t\t} else {\n')
    new_match = ('\t\tif (strcmp(rp, "usr/local/lib/liblogdhid.dylib") == 0) {\n'
                 '\t\t\tbase = "liblogdhid.dylib";\n'
                 '\t\t} else if (strcmp(rp, "usr/local/lib/librootfix9.dylib") == 0) {\n'
                 '\t\t\tbase = "librootfix9.dylib";\n'
                 '\t\t} else if (strcmp(rp, "usr/local/lib/libhot_early.dylib") == 0) {\n'
                 '\t\t\tbase = "libhot_early.dylib";\n'
                 '\t\t} else {\n')
    assert s.count(old_match) == 1, s.count(old_match)
    s = s.replace(old_match, new_match, 1)

    old_count = ('\tif (extracted >= 2) {\n'
                 '\t\tprintf("SWEET OVERLAY: extra libs ramfs %d files\\n", extracted);\n')
    new_count = ('\t/* 0232 launchd early varstore: liblogdhid + librootfix9 + libhot_early */\n'
                 '\tif (extracted >= 3) {\n'
                 '\t\tprintf("SWEET OVERLAY: extra libs ramfs %d files\\n", extracted);\n')
    assert s.count(old_count) == 1, s.count(old_count)
    s = s.replace(old_count, new_count, 1)
    s = s.replace(' * 0208 extra inject libs: extract liblogdhid.dylib and librootfix9.dylib\n',
                  ' * 0208 extra inject libs: extract liblogdhid, librootfix9 and libhot_early\n', 1)
    p.write_text(s)
    print("0232: vfs_syscalls.c patched")