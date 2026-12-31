#!/usr/bin/env python3
"""0256: give each IOMFB notification type its own Mach port and use the
scheduled vsync deadline as the notification timestamp (ios-hyper parity).

IOMobileFramebuffer.framework enables several notifications on the same user
client (VSync type 5, Power 4, HotPlug 2, NeedSwap 3, ...), each through its
own IOConnectSetNotificationPort(conn, type, port).  Our user client kept a
single fPort field and ignored the type argument, releasing the previous
port on every registration.  The port registered for CoreAnimation's vsync
callback was therefore replaced/released as soon as another notification
type was set up, so the 60 Hz vsync notifications stopped reaching
backboardd and its display link fell back to a ~10 Hz timer.

Mirror ios-hyper's IOMobileFramebufferUserClient: fPorts[8] indexed by
notification type, release only the old port of that type, and send to
fPorts[type].  Also send the tick's scheduled deadline (not the late timer
entry time) as the refresh timestamp, as ios-hyper does.
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()


def rep(old, new, what):
    global s
    n = s.count(old)
    if n != 1:
        raise SystemExit("0256: %s count=%d" % (what, n))
    s = s.replace(old, new, 1)


# 1) per-type ports field
rep("\tmach_port_t         fPort;\n",
    "\tmach_port_t         fPorts[SWEET_FB_NOTIFY_TYPES];\n",
    "fPort field")

# 2) zero-init all ports in initWithTask
rep("""	fTask = owningTask;
	return true;
}

bool
IOMobileFramebufferUserClient::start(IOService *provider)
""",
"""	fTask = owningTask;
	for (unsigned int i = 0; i < SWEET_FB_NOTIFY_TYPES; i++) {
		fPorts[i] = MACH_PORT_NULL;
	}
	return true;
}

bool
IOMobileFramebufferUserClient::start(IOService *provider)
""", "initWithTask")

# 3) release every type's port on close
rep("""		IOLockLock(fFB->fLock);
		mach_port_t old = fPort;
		fPort = MACH_PORT_NULL;
		IOLockUnlock(fFB->fLock);
		if (old != MACH_PORT_NULL) {
			releaseNotificationPort(old);
		}
""",
"""		mach_port_t old[SWEET_FB_NOTIFY_TYPES];
		IOLockLock(fFB->fLock);
		for (unsigned int i = 0; i < SWEET_FB_NOTIFY_TYPES; i++) {
			old[i] = fPorts[i];
			fPorts[i] = MACH_PORT_NULL;
		}
		IOLockUnlock(fFB->fLock);
		for (unsigned int i = 0; i < SWEET_FB_NOTIFY_TYPES; i++) {
			if (old[i] != MACH_PORT_NULL) {
				releaseNotificationPort(old[i]);
			}
		}
""", "clientClose")

# 4) store the port for the requested notification type only
rep("""IOReturn
IOMobileFramebufferUserClient::registerNotificationPort(mach_port_t port, __unused UInt32 type,
    __unused io_user_reference_t refCon)
{
	mach_port_t old;
	IOLockLock(fFB->fLock);
	old = fPort;
	fPort = port;
	IOLockUnlock(fFB->fLock);
	if (old != MACH_PORT_NULL) {
		releaseNotificationPort(old);
	}
	return kIOReturnSuccess;
}
""",
"""IOReturn
IOMobileFramebufferUserClient::registerNotificationPort(mach_port_t port, UInt32 type,
    __unused io_user_reference_t refCon)
{
	mach_port_t old;

	if (type >= SWEET_FB_NOTIFY_TYPES) {
		return kIOReturnBadArgument;
	}
	IOLockLock(fFB->fLock);
	old = fPorts[type];
	fPorts[type] = port;
	IOLockUnlock(fFB->fLock);
	if (old != MACH_PORT_NULL) {
		releaseNotificationPort(old);
	}
	if (type == SWEET_FB_NOTIFY_VSYNC) {
		char name[32];
		proc_selfname(name, sizeof(name));
		IOLog("SWEET FB: %s vsync port %s\\n", name, port != MACH_PORT_NULL ? "registered" : "cleared");
	}
	return kIOReturnSuccess;
}
""", "registerNotificationPort")

# 5) send through the port registered for this notification type
rep("""	if (type >= SWEET_FB_NOTIFY_TYPES || fFunc[type] == 0 || fPort == MACH_PORT_NULL) {
		return;
	}
	bzero(ref, sizeof(ref));
	setAsyncReference64(ref, fPort, (mach_vm_address_t)fFunc[type], fRefcon[type], fTask);
""",
"""	if (type >= SWEET_FB_NOTIFY_TYPES || fFunc[type] == 0 || fPorts[type] == MACH_PORT_NULL) {
		return;
	}
	bzero(ref, sizeof(ref));
	setAsyncReference64(ref, fPorts[type], (mach_vm_address_t)fFunc[type], fRefcon[type], fTask);
""", "notify port")

# 6) send the scheduled deadline of this tick as the vsync host time
rep("""	fb->fNextVsync += fb->fVsyncAbs;
	if (fb->fNextVsync <= now) {
		fb->fNextVsync = now + fb->fVsyncAbs;
	}
	sender->wakeAtTime(fb->fNextVsync);
""",
"""	uint64_t due = fb->fNextVsync;
	fb->fNextVsync += fb->fVsyncAbs;
	if (fb->fNextVsync <= now) {
		fb->fNextVsync = now + fb->fVsyncAbs;
		due = now;
	}
	sender->wakeAtTime(fb->fNextVsync);
""", "vsync deadline")

rep("""	uint64_t values[6] = {
		(uint32_t)now, (uint32_t)(now >> 32),
		(uint32_t)now, (uint32_t)(now >> 32),
		(uint32_t)count, (uint32_t)(count >> 32),
	};
""",
"""	uint64_t values[6] = {
		(uint32_t)due, (uint32_t)(due >> 32),
		(uint32_t)due, (uint32_t)(due >> 32),
		(uint32_t)count, (uint32_t)(count >> 32),
	};
""", "vsync values")

p.write_text(s)
print("0256: per-type notification ports + scheduled vsync timestamp")
