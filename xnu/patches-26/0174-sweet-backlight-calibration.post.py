#!/usr/bin/env python3
"""0174: publish backlight-calibration-parameters on the sweet AppleARMBacklight service.

k32 (stage67) traced backboardd's SIGSEGV to CoreBrightness:
  -[CBDisplayModuleiOS initWithBacklight:queue:display:] -> _DisplayCreateWithCapabilitiesAndID
  -> [CBBacklightNode getBacklightCalibration:] returned NO (no
     "backlight-calibration-parameters" property in the DT/IORegistry chain)
  -> default fills, then a first __DisplaySliderToLogicalBrightnessInternal() call at
     0x1e1fc1294 that dereferences ctx+0x48 (slider table, still NULL at this point)
     at 0x1e1fc5924 -> SIGSEGV.
On a real iPhone the calibration dict exists (exported by Apple's own backlight
driver); CoreBrightness's "no calibration" branch is then never taken and its
NULL-table dereference is unreachable.  The sweet driver only sets
IODisplayParameters + brightness-nits.  Add the dictionary (same 10 Q16.16 keys
CoreBrightness reads: I_max/I_mid/Ihw_max, L products, L panels, mA->nits scale)
matching our 625-nit marketing table so getBacklightCalibration: returns YES.
"""
import pathlib
import sys

p = pathlib.Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()
if "sweet_publishCalibration" in s:
    print("0174: already applied")
    sys.exit(0)

anchor = """bool
AppleARMBacklight::start(IOService *provider)
{
"""
if s.count(anchor) != 1:
    print(f"0174: start anchor count={s.count(anchor)}")
    sys.exit(1)

helper = """static void
sweet_publishCalibration(IOService *svc)
{
	struct { const char *key; uint32_t val; } kv[] = {
		{ "current-for-max-backlight",     25u << 16 },
		{ "current-for-mid-backlight",     10u << 16 },
		{ "hardware-max-current-limit",    30u << 16 },
		{ "lMaxProduct",                   625u << 16 },
		{ "lMidProduct",                   155u << 16 },
		{ "lMinProduct",                   2u << 16 },
		{ "lMaxPanel",                     625u << 16 },
		{ "lMidPanel",                     155u << 16 },
		{ "lMinPanel",                     2u << 16 },
		{ "milliAmps2NitsScaleFactor",     65536u },
	};
	OSDictionary *calib = OSDictionary::withCapacity(10);
	if (calib == NULL) {
		return;
	}
	for (size_t i = 0; i < sizeof(kv) / sizeof(kv[0]); i++) {
		OSNumber *n = OSNumber::withNumber((uint64_t)kv[i].val, 32);
		if (n != NULL) {
			calib->setObject(kv[i].key, n);
			n->release();
		}
	}
	svc->setProperty("backlight-calibration-parameters", calib);
	calib->release();
	IOLog("SWEET BL: backlight-calibration-parameters published\\n");
}

"""

s = s.replace(anchor, helper + anchor, 1)

call_anchor = """	publishDisplayParams();
	gMainBacklight = this;
"""
if s.count(call_anchor) != 1:
    print(f"0174: call anchor count={s.count(call_anchor)}")
    sys.exit(1)
s = s.replace(call_anchor,
              "	publishDisplayParams();\n	sweet_publishCalibration(this);\n	gMainBacklight = this;\n",
              1)
p.write_text(s)
print("0174: patched SweetFramebuffer.cpp")