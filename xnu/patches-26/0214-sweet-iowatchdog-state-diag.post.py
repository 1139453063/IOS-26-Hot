#!/usr/bin/env python3
"""0214: print IOWatchdog state/path/matching visibility and retry sync register."""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetWatchdog.cpp")
s = p.read_text()
if "SWEET WDT DIAG2" in s:
    print("0214: already patched")
else:
    if "#include <sys/systm.h>" not in s:
        if "#include <sys/proc.h>" not in s:
            raise SystemExit("0214: include anchor missing")
        s = s.replace("#include <sys/proc.h>", "#include <sys/proc.h>\n#include <sys/systm.h>", 1)
    old = '''	IOSleep(10000);
	IOLog("SWEET WDT DIAG: init=%d attach=%d start=%d inst=%p res=%p root=%p\\n",
	    gSweetWdtInit, gSweetWdtAttach, gSweetWdtStart,
	    gSweetWatchdogInstance, IOService::getResourceService(),
	    IOService::getServiceRoot());
	return;
'''
    new = '''	IOSleep(20000);
	IOService *inst = gSweetWatchdogInstance;
	IOService *res = IOService::getResourceService();
	IOService *root = IOService::getServiceRoot();
	unsigned int st0 = inst ? inst->getState() : 0;
	char ipath[128];
	char rpath[128];
	int ilen = sizeof(ipath);
	int rlen = sizeof(rpath);
	ipath[0] = 0;
	rpath[0] = 0;
	if (inst) {
		inst->getPath(ipath, &ilen, gIOServicePlane);
	}
	if (res) {
		res->getPath(rpath, &rlen, gIOServicePlane);
	}
	if (inst) {
		inst->registerService(kIOServiceSynchronous);
	}
	unsigned int st1 = inst ? inst->getState() : 0;
	int match = -1;
	OSDictionary *md = IOService::serviceMatching("IOWatchdog");
	if (md) {
		IOService *found = IOService::copyMatchingService(md);
		match = found ? 1 : 0;
		if (found) {
			found->release();
		}
		md->release();
	}
	printf("SWEET WDT DIAG2: init=%d attach=%d start=%d inst=%p state=%x->%x match=%d ipath=%s rpath=%s res=%p root=%p\\n",
	    gSweetWdtInit, gSweetWdtAttach, gSweetWdtStart, inst, st0, st1, match,
	    ipath, rpath, res, root);
	return;
'''
    if s.count(old) != 1:
        raise SystemExit("0214: diag body anchor count=%d" % s.count(old))
    s = s.replace(old, new, 1)
    # Route all watchdog checkpoints to kernel printf so KLOG captures them.
    s = s.replace("IOLog(", "printf(")
    p.write_text(s)
    print("0214: SweetWatchdog.cpp patched")

q = Path("iokit/Kernel/arm/SweetPlatformExpert.cpp")
t = q.read_text()
t = t.replace('IOLog("SWEET WDT: registering IOResources %p\\n", wdt_res);',
              'printf("SWEET WDT: registering IOResources %p\\n", wdt_res);')
q.write_text(t)
print("0214: done")
