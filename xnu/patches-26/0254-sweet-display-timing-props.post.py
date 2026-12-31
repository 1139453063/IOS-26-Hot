#!/usr/bin/env python3
"""0254: publish CoreAnimation display timing properties from SweetFramebuffer.

CoreAnimation on Darwin 26 derives its display mode and refresh period from
the IOMobileFramebuffer service's IOKit properties.  ios-hyper's
MiniIOMobileFramebuffer publishes TimingElements / ColorElements /
DPTimingModeId / DisplayWidth / DisplayHeight / PixelClock /
DisplayAttributes / IOMFBDisplayRefresh (see refs/ios-hyper
drivers/iokit/MiniIOMobileFramebuffer.cpp publishModes()); without them CA
has no real timing and paces backboardd at ~10 Hz even though the GPU work
is only ~0.2 ms per frame.

The 0253 vsync payload (now, now, count) is kept: it matches ios-hyper's
working Darwin 26 driver (the notes carry refresh time, presented time and
a counter).
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()

# 2) Declare publishModes() on AppleCLCD.
old_decl = "\tint  setPresentMode(const char *mode);\n"
new_decl = "\tint  setPresentMode(const char *mode);\n\tvoid publishModes(void);\n"
if s.count(old_decl) != 1:
    raise SystemExit("0254: setPresentMode decl count=%d" % s.count(old_decl))
s = s.replace(old_decl, new_decl, 1)

# 3) Implement publishModes() before AppleCLCD::start().
anchor = "bool\nAppleCLCD::start(IOService *provider)\n"
publish = r'''#define SWEET_FB_TIMING_ID 1
#define SWEET_FB_COLOR_ID  1

static void
sweet_fb_set_number(OSDictionary *dict, const char *key, uint64_t value)
{
	OSNumber *n;

	if (dict == NULL) {
		return;
	}
	n = OSNumber::withNumber(value, 32);
	if (n != NULL) {
		dict->setObject(key, n);
		n->release();
	}
}

/*
 * Publish the display timing the way CoreAnimation's Darwin 26
 * AppleInternalDisplay expects it (same property layout as ios-hyper's
 * MiniIOMobileFramebuffer::publishModes()).  Without TimingElements and
 * IOMFBDisplayRefresh CA has no valid mode/refresh period and only drives
 * backboardd at about 10 Hz.
 */
void
AppleCLCD::publishModes(void)
{
	const uint32_t w = fLogicalW ? fLogicalW : fWidth;
	const uint32_t h = fLogicalH ? fLogicalH : fHeight;
	uint32_t hz = 60;
	const uint32_t hSync = 32, hBack = 42, hFront = 8;
	const uint32_t vSync = 8, vBack = 42, vFront = 32;
	uint32_t hTotal, vTotal, lineRate, frameRate;
	uint64_t pixelClock, frameTicks;
	uint32_t timingData[20];
	uint8_t colorData[32];
	OSDictionary *timing = NULL, *horizontal = NULL, *vertical = NULL;
	OSDictionary *color = NULL, *refresh = NULL, *attributes = NULL, *product = NULL;
	OSArray *timings = NULL, *colors = NULL, *none = NULL;
	OSData *data;

	PE_parse_boot_argn("sweetfb_hz", &hz, sizeof(hz));
	if (hz == 0) {
		hz = 60;
	}
	hTotal = w + hSync + hBack + hFront;
	vTotal = h + vSync + vBack + vFront;
	pixelClock = (uint64_t)hTotal * vTotal * hz;
	lineRate = (uint32_t)(((pixelClock << 16) / hTotal) / 1000);
	frameRate = hz << 16;

	memset(timingData, 0, sizeof(timingData));
	timingData[1] = hTotal;
	timingData[2] = w;
	timingData[3] = hSync;
	timingData[4] = hBack;
	timingData[5] = hFront;
	timingData[6] = lineRate;
	timingData[7] = 1;
	timingData[9] = vTotal;
	timingData[10] = h;
	timingData[11] = vSync;
	timingData[12] = vBack;
	timingData[13] = vFront;
	timingData[14] = frameRate;
	timingData[15] = 1;
	timingData[17] = (uint32_t)pixelClock;
	timingData[18] = 13;
	memset(colorData, 0, sizeof(colorData));
	colorData[0] = 8;
	colorData[12] = 16;

	timing = OSDictionary::withCapacity(24);
	horizontal = OSDictionary::withCapacity(9);
	vertical = OSDictionary::withCapacity(9);
	color = OSDictionary::withCapacity(12);
	refresh = OSDictionary::withCapacity(6);
	attributes = OSDictionary::withCapacity(1);
	product = OSDictionary::withCapacity(1);
	timings = OSArray::withCapacity(1);
	colors = OSArray::withCapacity(1);
	none = OSArray::withCapacity(1);
	if (timing == NULL || horizontal == NULL || vertical == NULL || color == NULL ||
	    refresh == NULL || attributes == NULL || product == NULL || timings == NULL ||
	    colors == NULL || none == NULL) {
		goto out;
	}

	sweet_fb_set_number(color, "ID", SWEET_FB_COLOR_ID);
	sweet_fb_set_number(color, "ElementType", 1);
	sweet_fb_set_number(color, "StandardType", 0);
	sweet_fb_set_number(color, "PixelEncoding", 0);
	sweet_fb_set_number(color, "Depth", 8);
	sweet_fb_set_number(color, "Colorimetry", 16);
	sweet_fb_set_number(color, "EOTF", 0);
	sweet_fb_set_number(color, "DynamicRange", 0);
	sweet_fb_set_number(color, "SupportsDSC", 0);
	sweet_fb_set_number(color, "Score", 240999);
	color->setObject("IsVirtual", kOSBooleanFalse);
	data = OSData::withBytes(colorData, sizeof(colorData));
	if (data != NULL) {
		color->setObject("ElementData", data);
		data->release();
	}
	colors->setObject(color);

	sweet_fb_set_number(horizontal, "Active", w);
	sweet_fb_set_number(horizontal, "Total", hTotal);
	sweet_fb_set_number(horizontal, "SyncWidth", hSync);
	sweet_fb_set_number(horizontal, "BackPorch", hBack);
	sweet_fb_set_number(horizontal, "FrontPorch", hFront);
	sweet_fb_set_number(horizontal, "SyncPolarity", 1);
	sweet_fb_set_number(horizontal, "PixelRepetition", 0);
	sweet_fb_set_number(horizontal, "SyncRate", lineRate);
	sweet_fb_set_number(horizontal, "PreciseSyncRate", lineRate);
	sweet_fb_set_number(vertical, "Active", h);
	sweet_fb_set_number(vertical, "Total", vTotal);
	sweet_fb_set_number(vertical, "SyncWidth", vSync);
	sweet_fb_set_number(vertical, "BackPorch", vBack);
	sweet_fb_set_number(vertical, "FrontPorch", vFront);
	sweet_fb_set_number(vertical, "SyncPolarity", 1);
	sweet_fb_set_number(vertical, "PixelRepetition", 0);
	sweet_fb_set_number(vertical, "SyncRate", frameRate);
	sweet_fb_set_number(vertical, "PreciseSyncRate", frameRate);
	sweet_fb_set_number(timing, "ID", SWEET_FB_TIMING_ID);
	sweet_fb_set_number(timing, "ElementType", 0);
	sweet_fb_set_number(timing, "StandardType", 0);
	sweet_fb_set_number(timing, "TimingType", 3);
	sweet_fb_set_number(timing, "ScanInformation", 0);
	sweet_fb_set_number(timing, "Score", 16346);
	sweet_fb_set_number(timing, "AspectRatio", 13);
	sweet_fb_set_number(timing, "PreciseAspectRatio", (uint64_t)w * 65536 / h);
	sweet_fb_set_number(timing, "ValidPixelEncodings", 1);
	sweet_fb_set_number(timing, "MinimumVariableRefreshRate", 0);
	sweet_fb_set_number(timing, "MaximumVariableRefreshRate", 0);
	timing->setObject("IsPreferred", kOSBooleanTrue);
	timing->setObject("IsVirtual", kOSBooleanFalse);
	timing->setObject("IsOverscanned", kOSBooleanFalse);
	timing->setObject("IsInterlaced", kOSBooleanFalse);
	timing->setObject("IsSplit", kOSBooleanFalse);
	timing->setObject("IsPromoted", kOSBooleanFalse);
	timing->setObject("HorizontalAttributes", horizontal);
	timing->setObject("VerticalAttributes", vertical);
	timing->setObject("ColorModes", colors);
	timing->setObject("DiscreteMediaRefreshRates", none);
	timing->setObject("UnsafeColorElementIDs", none);
	timing->setObject("DSCRequiredColorElementIDs", none);
	data = OSData::withBytes(timingData, sizeof(timingData));
	if (data != NULL) {
		timing->setObject("ElementData", data);
		data->release();
	}
	timings->setObject(timing);

	setProperty("TimingElements", timings);
	setProperty("ColorElements", colors);
	setProperty("DPTimingModeId", (uint64_t)SWEET_FB_TIMING_ID, 32);
	setProperty("DisplayWidth", (uint64_t)w, 32);
	setProperty("DisplayHeight", (uint64_t)h, 32);
	setProperty("PixelClock", pixelClock, 64);
	attributes->setObject("ProductAttributes", product);
	setProperty("DisplayAttributes", attributes);

	nanoseconds_to_absolutetime(NSEC_PER_SEC / hz, &frameTicks);
	sweet_fb_set_number(refresh, "displayMinRefreshInterval", (1ULL << 32) / hz);
	sweet_fb_set_number(refresh, "displayMaxRefreshInterval", (1ULL << 32) / hz);
	sweet_fb_set_number(refresh, "displayMinRefreshIntervalMachTime", frameTicks);
	sweet_fb_set_number(refresh, "displayMaxRefreshIntervalMachTime", frameTicks);
	sweet_fb_set_number(refresh, "displayRefreshStep", 0);
	sweet_fb_set_number(refresh, "displayRefreshStepMachTime", 0);
	setProperty("IOMFBDisplayRefresh", refresh);
	IOLog("SWEET FB: published mode %ux%u@%uHz pixelClock=%llu lineRate=%u\n",
	    w, h, hz, pixelClock, lineRate);

out:
	OSSafeReleaseNULL(timings);
	OSSafeReleaseNULL(colors);
	OSSafeReleaseNULL(none);
	OSSafeReleaseNULL(timing);
	OSSafeReleaseNULL(horizontal);
	OSSafeReleaseNULL(vertical);
	OSSafeReleaseNULL(color);
	OSSafeReleaseNULL(refresh);
	OSSafeReleaseNULL(attributes);
	OSSafeReleaseNULL(product);
}

'''
if s.count(anchor) != 1:
    raise SystemExit("0254: start anchor count=%d" % s.count(anchor))
s = s.replace(anchor, publish + anchor, 1)

# 4) Call publishModes() before registerService() in AppleCLCD::start().
old_reg = "\tsetProperty(\"DisplayPipePlaneBaseAlignment\", 64ULL, 32);\n\tgMainFB = this;\n\tregisterService();\n"
new_reg = "\tsetProperty(\"DisplayPipePlaneBaseAlignment\", 64ULL, 32);\n\tpublishModes();\n\tgMainFB = this;\n\tregisterService();\n"
if s.count(old_reg) != 1:
    raise SystemExit("0254: registerService anchor count=%d" % s.count(old_reg))
s = s.replace(old_reg, new_reg, 1)

p.write_text(s)
print("0254: SweetFramebuffer publishes TimingElements/ColorElements/IOMFBDisplayRefresh; vsync payload restored")
