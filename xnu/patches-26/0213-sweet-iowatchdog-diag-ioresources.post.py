#!/usr/bin/env python3
"""0213: also force IOResources registration and log IOWatchdog status after boot.

Kernel442 (0212) still shows watchdogd exiting exit(0) after ~33 s, meaning
its IOServiceGetMatchingService("IOWatchdog") still returned 0.  Add a
delayed diagnostic thread (so the message lands after KLOG capture starts)
and explicitly register IOResources before explicit IOWatchdog start, in
case IOResources was never registered by the early publishResource("IORTC").
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetWatchdog.cpp")
s = p.read_text()
if "SWEET WDT DIAG" in s:
    print("0213: SweetWatchdog.cpp already patched")
else:
    anchor = "static IOWatchdog *gSweetWatchdogInstance;\n"
    if s.count(anchor) != 1:
        raise SystemExit("0213: instance anchor count=%d" % s.count(anchor))
    add = anchor + r'''
static int gSweetWdtInit = -1;
static int gSweetWdtAttach = -1;
static int gSweetWdtStart = -1;

static void *
sweet_wdt_diag_thread(void *arg)
{
	(void)arg;
	IOSleep(10000);
	IOLog("SWEET WDT DIAG: init=%d attach=%d start=%d inst=%p res=%p root=%p\n",
	    gSweetWdtInit, gSweetWdtAttach, gSweetWdtStart,
	    gSweetWatchdogInstance, IOService::getResourceService(),
	    IOService::getServiceRoot());
	return NULL;
}
'''
    s = s.replace(anchor, add, 1)

    old = '''	IOLog("SWEET WDT: explicit register enter res=%p\\n", res);
	if (res == NULL) {
		IOLog("SWEET WDT: no IOResources, cannot register\\n");
		return;
	}
'''
    new = '''	IOLog("SWEET WDT: explicit register enter res=%p\\n", res);
	IOCreateThread(sweet_wdt_diag_thread, NULL);
	if (res == NULL) {
		IOLog("SWEET WDT: no IOResources, cannot register\\n");
		return;
	}
'''
    if s.count(old) != 1:
        raise SystemExit("0213: enter anchor count=%d" % s.count(old))
    s = s.replace(old, new, 1)

    old = '''	if (!w->init()) {
		IOLog("SWEET WDT: init failed\\n");
		w->release();
		return;
	}
	bool attached = w->attach(res);
	bool started = false;
	if (attached) {
		started = w->start(res);
	}
'''
    new = '''	if (!w->init()) {
		IOLog("SWEET WDT: init failed\\n");
		w->release();
		return;
	}
	gSweetWdtInit = 1;
	bool attached = w->attach(res);
	gSweetWdtAttach = attached ? 1 : 0;
	bool started = false;
	if (attached) {
		started = w->start(res);
	}
	gSweetWdtStart = started ? 1 : 0;
'''
    if s.count(old) != 1:
        raise SystemExit("0213: start anchor count=%d" % s.count(old))
    s = s.replace(old, new, 1)
    p.write_text(s)
    print("0213: SweetWatchdog.cpp patched")

p = Path("iokit/Kernel/arm/SweetPlatformExpert.cpp")
s = p.read_text()
if "SWEET WDT: registering IOResources" in s:
    print("0213: SweetPlatformExpert.cpp already patched")
else:
    old = "\tsweet_watchdog_register();\n"
    new = '''	{
		IOService *wdt_res = IOService::getResourceService();
		if (wdt_res != NULL) {
			IOLog("SWEET WDT: registering IOResources %p\\n", wdt_res);
			wdt_res->registerService();
		}
	}
	sweet_watchdog_register();
'''
    if s.count(old) != 1:
        raise SystemExit("0213: platform call anchor count=%d" % s.count(old))
    s = s.replace(old, new, 1)
    p.write_text(s)
    print("0213: SweetPlatformExpert.cpp patched")

print("0213: done")