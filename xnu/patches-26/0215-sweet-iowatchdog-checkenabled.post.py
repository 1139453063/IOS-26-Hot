#!/usr/bin/env python3
"""0215: kIOWatchdogDaemonCheckEnabled selector 0 must return 1.

KLOG 459 showed watchdogd DID open IOWatchdog and call selector 0 successfully,
but our stub zeroed scalarOutput[0].  watchdogd treats 0 as "userspace
monitoring disabled", logs that and exits(0) after ~33 s, taking every
WatchdogClient daemon with it.  Return non-zero for selector 0.
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetWatchdog.cpp")
s = p.read_text()
if "kIOWatchdogDaemonCheckEnabled" in s:
    print("0215: already patched")
else:
    old = '''	for (uint32_t i = 0; i < args->scalarOutputCount; i++) {
		args->scalarOutput[i] = 0;
	}
'''
    new = '''	for (uint32_t i = 0; i < args->scalarOutputCount; i++) {
		args->scalarOutput[i] = 0;
	}
	/* selector 0 = kIOWatchdogDaemonCheckEnabled: 1 = userspace monitoring enabled */
	if (selector == 0 && args->scalarOutputCount > 0) {
		args->scalarOutput[0] = 1;
	}
'''
    if s.count(old) != 1:
        raise SystemExit("0215: anchor count=%d" % s.count(old))
    s = s.replace(old, new, 1)
    p.write_text(s)
    print("0215: SweetWatchdog.cpp patched")
print("0215: done")
