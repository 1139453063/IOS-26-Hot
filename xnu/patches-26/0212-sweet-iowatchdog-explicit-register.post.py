#!/usr/bin/env python3
"""0212: register IOWatchdog explicitly from SweetPlatformExpert::start.

KLOG shows no "SWEET WDT: IOWatchdog registered" and watchdogd's
IOServiceGetMatchingService("IOWatchdog") returns 0, so it logs
"failed to discover watchdog KEXT service", sees the VM environment and
exits(0) after ~33 s.  Once watchdogd exits, every job with an oswatchdog
endpoint (runningboardd, SpringBoard, backboardd, lsd, ...) is SIGKILLed
(launchd logs "sent by <self>"); RunningBoard then dies every ~0.4 s and
SpringBoard blocks in -[RBSConnection _connection] waiting for it.

Bypass IOResources personality matching and instantiate/start IOWatchdog
directly right after the platform expert is up, with checkpoints.
"""
from pathlib import Path

# 1. Add explicit registration helper to SweetWatchdog.cpp.
p = Path("iokit/Kernel/arm/SweetWatchdog.cpp")
s = p.read_text()
if "sweet_watchdog_register" in s:
    print("0212: SweetWatchdog.cpp already patched")
else:
    anchor = "#endif /* SWEET */"
    if s.count(anchor) != 1:
        raise SystemExit("0212: SweetWatchdog #endif count=%d" % s.count(anchor))
    helper = r'''
static IOWatchdog *gSweetWatchdogInstance;

extern "C" void
sweet_watchdog_register(void)
{
	if (gSweetWatchdogInstance != NULL) {
		IOLog("SWEET WDT: explicit register already done (%p)\n",
		    gSweetWatchdogInstance);
		return;
	}
	IOService *res = IOService::getResourceService();
	IOLog("SWEET WDT: explicit register enter res=%p\n", res);
	if (res == NULL) {
		IOLog("SWEET WDT: no IOResources, cannot register\n");
		return;
	}
	IOWatchdog *w = new IOWatchdog;
	if (w == NULL) {
		IOLog("SWEET WDT: alloc failed\n");
		return;
	}
	if (!w->init()) {
		IOLog("SWEET WDT: init failed\n");
		w->release();
		return;
	}
	bool attached = w->attach(res);
	bool started = false;
	if (attached) {
		started = w->start(res);
	}
	IOLog("SWEET WDT: explicit attach=%d start=%d\n", attached ? 1 : 0,
	    started ? 1 : 0);
	if (started) {
		gSweetWatchdogInstance = w;
	} else {
		if (attached) {
			w->detach(res);
		}
		w->release();
	}
}

'''
    s = s.replace(anchor, helper + anchor, 1)
    p.write_text(s)
    print("0212: SweetWatchdog.cpp patched")

# 2. Call it right after the platform expert super-start returns (setPlatform
#    has run by then; gIOResources exists and is attached to the service root).
p = Path("iokit/Kernel/arm/SweetPlatformExpert.cpp")
s = p.read_text()
if "sweet_watchdog_register" in s:
    print("0212: SweetPlatformExpert.cpp already patched")
else:
    old = '''	IOLog("SWEET: starting device-tree platform expert\\n");
	if (!IODTPlatformExpert::start(provider)) {
		return false;
	}
'''
    new = '''	IOLog("SWEET: starting device-tree platform expert\\n");
	if (!IODTPlatformExpert::start(provider)) {
		return false;
	}
	sweet_watchdog_register();
'''
    if s.count(old) != 1:
        raise SystemExit("0212: SweetPlatformExpert start anchor count=%d" % s.count(old))
    s = s.replace(old, new, 1)
    proto = 'extern "C" void sweet_watchdog_register(void);\n\n'
    start_anchor = 'bool\nSweetPlatformExpert::start(IOService *provider)\n'
    if proto not in s:
        if s.count(start_anchor) != 1:
            raise SystemExit("0212: SweetPlatformExpert start decl count=%d" % s.count(start_anchor))
        s = s.replace(start_anchor, proto + start_anchor, 1)
    p.write_text(s)
    print("0212: SweetPlatformExpert.cpp patched")

print("0212: done")