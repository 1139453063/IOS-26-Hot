#!/usr/bin/env python3
"""0216: IOWatchdog selector 5 (CheckUserspaceDefanged) returns 1 so watchdogd
runs defanged: it keeps servicing clients but skips taking action/killing
unresponsive daemons during bring-up."""
from pathlib import Path
p = Path("iokit/Kernel/arm/SweetWatchdog.cpp")
s = p.read_text()
if "kIOWatchdogDaemonCheckUserspaceDefanged" in s:
    print("0216: already patched")
else:
    old = '''	if (selector == 0 && args->scalarOutputCount > 0) {
		args->scalarOutput[0] = 1;
	}
'''
    new = '''	if (selector == 0 && args->scalarOutputCount > 0) {
		args->scalarOutput[0] = 1;
	}
	/* selector 5 = kIOWatchdogDaemonCheckUserspaceDefanged: 1 = run defanged */
	if (selector == 5 && args->scalarOutputCount > 0) {
		args->scalarOutput[0] = 1;
	}
'''
    if s.count(old) != 1:
        raise SystemExit("0216: anchor count=%d" % s.count(old))
    s = s.replace(old, new, 1)
    p.write_text(s)
    print("0216: SweetWatchdog.cpp patched")
print("0216: done")
