#!/usr/bin/env python3
"""Build the iOS 27 ustar /chosen/sweet-overlay with container dirs and sysfix inject.

Packed into the boot payload with tools/mkpayload.py --overlay; the kernel's
sweet_apply_overlay() unpacks it onto the mounted rootfs before load_init_program,
then sweet_exec_inject_init() reads /private/var/local/inject.conf.
"""
import argparse
import io
import tarfile

MOBILE = 501
SYSTEM_GROUP_LOGDIRS = (
    'private/var/containers/Shared/SystemGroup/systemgroup.com.apple.installcoordinationd',
    'private/var/containers/Shared/SystemGroup/systemgroup.com.apple.installcoordinationd/Library',
    'private/var/containers/Shared/SystemGroup/systemgroup.com.apple.installcoordinationd/Library/InstallCoordination',
)

# (relative path, uid, gid, mode)
DIRS = [
    ('private/var/local', 0, 0, 0o777),
    ('usr', 0, 0, 0o755),
    ('usr/local', 0, 0, 0o755),
    ('usr/local/lib', 0, 0, 0o755),
    ('private/var/containers', 0, 0, 0o755),
    ('private/var/containers/Bundle', 33, 33, 0o755),
    ('private/var/containers/Data', 0, 0, 0o755),
    ('private/var/containers/Data/System', 0, 0, 0o755),
    ('private/var/containers/Shared', 0, 0, 0o755),
    ('private/var/containers/Shared/SystemGroup', 0, 0, 0o755),
    ('private/var/containers/Temp', 0, 0, 0o755),
    ('private/var/mobile', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Bundle', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Data', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Data/Application', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Data/PluginKitPlugin', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Data/InternalDaemon', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Data/XPCServices', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Data/Temp', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Shared', MOBILE, MOBILE, 0o755),
    ('private/var/mobile/Containers/Shared/AppGroup', MOBILE, MOBILE, 0o755),
] + [(d, MOBILE, MOBILE, 0o777) for d in SYSTEM_GROUP_LOGDIRS]

DEFAULT_TARGETS = ("containermanagerd", "containermanagerd_system",
                   "backboardd", "SpringBoard", "akd", "cdpd")


def make_inject_conf(targets):
    lines = ["# iOS27 userland fixes (RMX1931/SWEET libhot_sysfix)"]
    lines += [f"/usr/local/lib/libhot_sysfix.dylib {t}" for t in targets]
    return (("\n".join(lines) + "\n").encode())


def make_tar(dylib_path, targets=DEFAULT_TARGETS):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w', format=tarfile.USTAR_FORMAT) as tf:
        for rel, uid, gid, mode in DIRS:
            ti = tarfile.TarInfo(rel)
            ti.type = tarfile.DIRTYPE
            ti.mode = mode
            ti.uid, ti.gid = uid, gid
            ti.uname = ti.gname = ''
            ti.mtime = 0
            tf.addfile(ti)
        entries = [
            ('usr/local/lib/libhot_sysfix.dylib', open(dylib_path, 'rb').read(), 0, 0, 0o755),
            ('private/var/local/inject.conf', make_inject_conf(targets), 0, 0, 0o644),
            ('private/var/local/mcm.log', b'', 0, 0, 0o666),
            ('private/var/local/hotauth.log', b'', 0, 0, 0o666),
        ]
        for rel, data, uid, gid, mode in entries:
            ti = tarfile.TarInfo(rel)
            ti.type = tarfile.REGTYPE
            ti.mode = mode
            ti.uid, ti.gid = uid, gid
            ti.uname = ti.gname = ''
            ti.mtime = 0
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dylib', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--inject-targets', default=','.join(DEFAULT_TARGETS))
    a = ap.parse_args()
    targets = tuple(x.strip() for x in a.inject_targets.split(',') if x.strip())
    data = make_tar(a.dylib, targets)
    with open(a.out, 'wb') as f:
        f.write(data)
    print(f'wrote {a.out}: {len(data)} bytes (dylib {len(open(a.dylib, "rb").read())} bytes)')


if __name__ == '__main__':
    main()