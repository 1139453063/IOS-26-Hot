#!/usr/bin/env python3
"""0250: ios-hyper style backlight power / screen-off without stopping the panel.

ios-hyper's backlight turns the screen dark by sending MIPI DCS 0x51 brightness 0
and leaves the panel stream scanning, so waking only restores the last brightness.
Our 0240/0246 path instead restored VIG0 to the PE framebuffer and cleared the
panel's visible buffer on RequestPowerChange(0), while CoreBrightness's
DisplayBrightnessFactor never reached a driver.  This patch:

- adds a single hw.backlight controller around sweet_dsi_set_brightness():
  power 0 = raw 0 (dark, panel still scanning), 1 = last user level, 2 = dimmed;
  sysctl hw.backlight.power (any user) mirrors ios-hyper's contract;
- makes applyNitsQ16() update that controller (including raw 0) instead of
  sending DCS directly, and remembers the last positive level so wake restores it;
- makes IOMobileFramebuffer::setProperties accept DisplayBrightnessFactor
  (0 => power 0, nonzero => power 1) and log the first keys CoreBrightness sends;
- makes RequestPowerChange(0/1) only drive backlight power, not stop VIG0 or
  zero the frame, matching ios-hyper's apply_dark()/power-on behavior;
- lets sweet_dsi_set_brightness() pass raw 0 through (the panel's dark level),
  keeping the bl_min clamp for every other value.
"""
from pathlib import Path

def sub(path, old, new, count=1):
    p = Path(path)
    s = p.read_text()
    n = s.count(old)
    if n != count:
        raise SystemExit(f"0250: {path}: anchor count {n} != {count}: {old[:90]!r}")
    p.write_text(s.replace(old, new, count))

f = "iokit/Kernel/arm/SweetFramebuffer.cpp"

# 0) declare IOMobileFramebuffer::setProperties
sub(f,
    "class IOMobileFramebuffer : public IOService {\n"
    "\tOSDeclareDefaultStructors(IOMobileFramebuffer);\n"
    "};\n",
    "class IOMobileFramebuffer : public IOService {\n"
    "\tOSDeclareDefaultStructors(IOMobileFramebuffer);\n"
    "public:\n"
    "\tvirtual IOReturn setProperties(OSObject *properties) APPLE_KEXT_OVERRIDE;\n"
    "};\n")

# 1) includes for sysctl and OSCollectionIterator
sub(f,
    "#include <sys/proc.h>\n",
    "#include <sys/proc.h>\n"
    "#include <sys/sysctl.h>\n"
    "#include <libkern/c++/OSCollectionIterator.h>\n"
    "static int sweet_bl_set_power(int power);\n")

# 2) hw.backlight controller just before AppleARMBacklight (after 0246's sweet_bl_hw_enabled)
anchor = "\nclass AppleARMBacklight : public IOService {"
controller = r'''
/* 0250 hw.backlight: one controller for CoreBrightness, BLSH power and sysctl.
 * Dark = DCS raw 0 while the panel stream keeps scanning (ios-hyper apply_dark). */
static IOLock *sweet_bl_lock;
static volatile uint32_t sweet_bl_user_raw = 2047;
static volatile uint32_t sweet_bl_last_pos_raw = 2047;
static volatile uint32_t sweet_bl_user_alpha = 0;
static volatile int sweet_bl_power = 1;
static volatile int sweet_bl_last_ret = -1;
static unsigned sweet_bl_logs;

static void
sweet_bl_ensure_lock(void)
{
	if (sweet_bl_lock == NULL) {
		sweet_bl_lock = IOLockAlloc();
	}
}

static int
sweet_bl_apply(void)
{
	int power = sweet_bl_power, old_power = power;
	uint32_t raw = sweet_bl_user_raw, alpha = sweet_bl_user_alpha;
	int ret = -1, alpha_changed = 0;
	uint32_t want_alpha;

	if (power < 0 || power > 2) {
		power = 1;
	}
	if (power == 0) {
		raw = 0;
	} else if (power == 2 && raw > 300) {
		raw = 300;
	}
	sweet_bl_ensure_lock();
	if (sweet_bl_lock != NULL) {
		IOLockLock(sweet_bl_lock);
	}
	if (sweet_bl_hw_enabled()) {
		ret = sweet_dsi_set_brightness(raw);
	}
	sweet_bl_last_ret = ret;
	want_alpha = (power == 0) ? 255u : (ret == 0 ? 0u : alpha);
	if (sweet_backlight_alpha != want_alpha) {
		sweet_backlight_alpha = want_alpha;
		alpha_changed = 1;
	}
	if (sweet_bl_lock != NULL) {
		IOLockUnlock(sweet_bl_lock);
	}
	if (sweet_bl_logs < 48 || power != old_power) {
		sweet_bl_logs++;
		IOLog("SWEET BL: hw.backlight power=%d user_raw=%u raw=%u ret=%d alpha=%u\n",
		    power, sweet_bl_user_raw, raw, ret, want_alpha);
	}
	if (alpha_changed && gMainFB != NULL) {
		gMainFB->refreshBrightness();
	}
	return ret;
}

static int
sweet_bl_set_user(uint32_t raw, uint32_t user_alpha)
{
	if (raw > 0) {
		sweet_bl_last_pos_raw = raw;
	}
	sweet_bl_user_raw = raw;
	sweet_bl_user_alpha = user_alpha;
	return sweet_bl_apply();
}

static int
sweet_bl_set_power(int power)
{
	int old = sweet_bl_power;

	if (power < 0) {
		power = 0;
	} else if (power > 2) {
		power = 1;
	}
	if (power != 0 && old == 0 && sweet_bl_user_raw == 0) {
		/* waking from a 0-nit fade: restore the last lit level at once */
		sweet_bl_user_raw = sweet_bl_last_pos_raw;
	}
	sweet_bl_power = power;
	return sweet_bl_apply();
}

static int
sysctl_sweet_bl_power SYSCTL_HANDLER_ARGS
{
#pragma unused(oidp, arg1, arg2)
	int value = sweet_bl_power, changed = 0;
	int error = sysctl_io_number(req, value, sizeof(value), &value, &changed);

	if (error != 0 || !changed) {
		return error;
	}
	(void)sweet_bl_set_power(value);
	return 0;
}

SYSCTL_NODE(_hw, OID_AUTO, backlight, CTLFLAG_RW | CTLFLAG_LOCKED, 0, "the panel's light");
SYSCTL_PROC(_hw_backlight, OID_AUTO, power, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_ANYBODY | CTLFLAG_LOCKED,
    NULL, 0, sysctl_sweet_bl_power, "I", "display power: 0 dark (DCS 0), 1 lit, 2 dimmed");

/* CoreBrightness can also set DisplayBrightnessFactor on the framebuffer itself. */
IOReturn
IOMobileFramebuffer::setProperties(OSObject *properties)
{
	OSDictionary *dict = OSDynamicCast(OSDictionary, properties);
	OSCollectionIterator *keys;
	OSObject *next;
	static unsigned logged;
	static int64_t last_factor = -1;

	if (dict == NULL) {
		return kIOReturnBadArgument;
	}
	keys = OSCollectionIterator::withCollection(dict);
	if (keys == NULL) {
		return kIOReturnNoMemory;
	}
	while ((next = keys->getNextObject()) != NULL) {
		const OSSymbol *key = OSDynamicCast(OSSymbol, next);
		OSObject *value = key != NULL ? dict->getObject(key) : NULL;
		OSNumber *num = OSDynamicCast(OSNumber, value);

		if (key == NULL || value == NULL) {
			continue;
		}
		if (key->isEqualTo("DisplayBrightnessFactor") && num != NULL) {
			int64_t now = (int64_t)num->unsigned64BitValue();
			if (last_factor < 0 || (now == 0) != (last_factor == 0)) {
				int ret = sweet_bl_set_power(now == 0 ? 0 : 1);
				IOLog("SWEET FB: DisplayBrightnessFactor %lld -> %lld: backlight power=%d ret=%d\n",
				    last_factor, now, now == 0 ? 0 : 1, ret);
			}
			last_factor = now;
		} else if (logged < 80) {
			logged++;
			if (num != NULL) {
				IOLog("SWEET FB: setProperties %s = %llu\n", key->getCStringNoCopy(), num->unsigned64BitValue());
			} else {
				IOLog("SWEET FB: setProperties %s (non-number)\n", key->getCStringNoCopy());
			}
		}
		setProperty(key, value);
	}
	keys->release();
	return kIOReturnSuccess;
}
'''
sub(f, anchor, controller + anchor)

# 3) applyNitsQ16: route all levels (including 0) through the controller
old_apply = """	uint32_t alpha;
	int hw_ok = 0;
	if (rawQ16 == 0) {
		alpha = 255;\t/* True AMOLED 0-nit black (0xff000000) on lock/sleep */
		fMillinits = 0;
		fRawLevel = 0;
	} else {
		alpha = scale256 >= 256 ? 0 : (256u - scale256);
		if (alpha > 236) {
			alpha = 236;
		}
		fMillinits = (uint32_t)((clamped * 1000ULL) >> 16);
		if (fMillinits < 2000) {
			fMillinits = 2000;
		}
		fRawLevel = (uint32_t)(6u + ((uint64_t)scale256 * 2041ULL) / 256ULL);
		if (fRawLevel > 2047) {
			fRawLevel = 2047;
		}
		/* 0246 sweet_bl_hw: the panel's own DBV carries the level; alpha only as fallback. */
		if (sweet_bl_hw_enabled() && sweet_dsi_set_brightness(fRawLevel) == 0) {
			alpha = 0;
			hw_ok = 1;
		}
	}
	uint32_t prev = sweet_backlight_alpha;
	sweet_backlight_alpha = alpha;
"""
new_apply = """	uint32_t alpha;
	int hw_ok = 0;
	if (rawQ16 == 0) {
		alpha = 255;\t/* 0-nit black: DCS 0 via the controller; panel keeps scanning */
		fMillinits = 0;
		fRawLevel = 0;
	} else {
		alpha = scale256 >= 256 ? 0 : (256u - scale256);
		if (alpha > 236) {
			alpha = 236;
		}
		fMillinits = (uint32_t)((clamped * 1000ULL) >> 16);
		if (fMillinits < 2000) {
			fMillinits = 2000;
		}
		fRawLevel = (uint32_t)(6u + ((uint64_t)scale256 * 2041ULL) / 256ULL);
		if (fRawLevel > 2047) {
			fRawLevel = 2047;
		}
	}
	/* 0250: route the level through the hw.backlight controller (power 0 stays dark). */
	(void)sweet_bl_set_user(fRawLevel, alpha);
	hw_ok = (sweet_bl_last_ret == 0);
	if (hw_ok) {
		alpha = (rawQ16 == 0) ? 255 : 0;
	}
	uint32_t prev = sweet_backlight_alpha;
	sweet_backlight_alpha = alpha;
"""
sub(f, old_apply, new_apply)

# 4) RequestPowerChange: only backlight power; keep the panel scanning
old_pwr = """\t\t\tbool blank = false;
\t\t\tif (off != fFB->fPowerOff) {
\t\t\t\tfFB->fPowerOff = off;
\t\t\t\tfFB->fFadeStep = 0;
\t\t\t\tif (!off && fFB->fHasSwap) {
\t\t\t\t\tmemcpy(fFB->fPending, fFB->fLastRec, SWEET_FB_SWAP_REC_SIZE);
\t\t\t\t}
\t\t\t\tfFB->fDirty = true;\t/* on: redraw the latest frame */
\t\t\t\tblank = off;
\t\t\t}
\t\t\tIOLockUnlock(fFB->fLock);
\t\t\tif (blank) {
\t\t\t\tIOLockLock(fFB->fPresentLock);
\t\t\t\tif (fFB->fPixels) {
\t\t\t\t\tbzero((void *)fFB->fPixels, (size_t)fFB->fRowBytes * fFB->fHeight);
\t\t\t\t}
\t\t\t\tsweet_display_off();
\t\t\t\tIOLockUnlock(fFB->fPresentLock);
\t\t\t}
\t\t\tIOLog("SWEET FB: display %s\\n", off ? "off" : "on");
"""
new_pwr = """\t\t\tif (off != fFB->fPowerOff) {
\t\t\t\tfFB->fPowerOff = off;
\t\t\t\tfFB->fFadeStep = 0;
\t\t\t\tif (!off && fFB->fHasSwap) {
\t\t\t\t\tmemcpy(fFB->fPending, fFB->fLastRec, SWEET_FB_SWAP_REC_SIZE);
\t\t\t\t}
\t\t\t\tfFB->fDirty = true;\t/* on: redraw the latest frame */
\t\t\t}
\t\t\tIOLockUnlock(fFB->fLock);
\t\t\t/* 0250: ios-hyper style: dark = DCS 0, panel keeps scanning; no VIG0 restore */
\t\t\tint bl_ret = sweet_bl_set_power(off ? 0 : 1);
\t\t\tIOLog("SWEET FB: display %s (backlight power=%d ret=%d, panel scanout kept)\\n",
\t\t\t    off ? "off" : "on", off ? 0 : 1, bl_ret);
"""
sub(f, old_pwr, new_pwr)

# 5) board display.c: accept DCS raw 0 (panel dark) while keeping min clamp otherwise
disp = "bsd/dev/board/sweet/display.c"
sub(disp,
    "\tif (raw < dd.bl_min) raw = dd.bl_min;\n",
    "\tif (raw != 0 && raw < dd.bl_min) raw = dd.bl_min;\t/* 0250: raw 0 = dark (panel scan kept) */\n")

print("0250: hw.backlight power controller + keep-scanning screen-off + framebuffer factor hook")
