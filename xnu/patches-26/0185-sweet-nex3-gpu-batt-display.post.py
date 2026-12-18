#!/usr/bin/env python3
"""NEX3 (PD1923 / V1923A): GPU bring-up for this board, panel size, PM8150B battery.

- sweet_a6xx: panel framebuffer physical (0x9d000000 -> 0x9c000000) and the
  pil_gpu_region reserved memory (0x99515000 -> 0x98715000) become per-board
  fields of struct a6_gpu, overridden by sweetfbpa= / sweetzap= boot args.
- sweet_gpu: reads those boot args; panel is 1080x2256 (PD1923 SOFEG04), so the
  GPU fit keeps the whole 1125x2499 frame on the visible panel.
- SweetHID: digitizer range gives 1080x2256, crop offsets stay on 1080x2340.
- sweet_spmi: allow PM8150B SID 2 peripherals 0x40/0x41 (FG gen4 batt_soc /
  batt_info) for the read-only battery poll.
- SweetBattery: sweetbattery=2 reads SMB5 charger state + FG gen4 SOC / voltage
  / current / temperature; invalid or no telemetry no longer claims AC + full.
"""
from pathlib import Path


def sub(path, old, new, count=1):
    p = Path(path)
    s = p.read_text()
    assert s.count(old) == count, f"{path}: anchor count {s.count(old)} != {count}: {old[:60]!r}"
    s = s.replace(old, new, count)
    p.write_text(s)


# ---------------- sweet_a6xx.h ----------------
sub("bsd/dev/sweet_a6xx.h",
    "#define A6_FB_SIZE\t\t0xa00000ull\t/* mapped for the GPU: 5 x 2 MB */\n",
    "#define A6_FB_SIZE\t\t0xa00000ull\t/* mapped for the GPU: 5 x 2 MB */\n"
    "#define A6_ZAP_REGION\t\t0x99515000ull\t/* RMX1931 reserved-memory pil_gpu_region; sweetzap= overrides */\n")

sub("bsd/dev/sweet_a6xx.h",
    "struct a6_gpu {\n\tuint64_t pool_pa;\n",
    "struct a6_gpu {\n\tuint64_t pool_pa;\n"
    "\tuint64_t fb_pa;\t\t\t/* panel framebuffer the GPU blits into (default A6_FB_PA) */\n"
    "\tuint64_t zap_region;\t\t/* reserved-memory for the zap shader (default A6_ZAP_REGION) */\n")

# ---------------- sweet_a6xx.c ----------------
sub("bsd/dev/sweet_a6xx.c",
    "\tmemset(g, 0, sizeof(*g));\n\tg->pool_pa = pool_pa;\n",
    "\tmemset(g, 0, sizeof(*g));\n\tg->pool_pa = pool_pa;\n"
    "\tg->fb_pa = A6_FB_PA;\n\tg->zap_region = A6_ZAP_REGION;\n")

sub("bsd/dev/sweet_a6xx.c",
    "\tfor (uint64_t o = 0; o < A6_FB_SIZE; o += 0x200000)\n"
    "\t\twr64(l2 + 8 * (((A6_GVA_FB + o) >> 21) & 0x1ff),\n"
    "\t\t     (A6_FB_PA + o) | (1u << 10) | (3u << 8) | (1u << 6) | 1u);\n",
    "\tfor (uint64_t o = 0; o < A6_FB_SIZE; o += 0x200000)\n"
    "\t\twr64(l2 + 8 * (((A6_GVA_FB + o) >> 21) & 0x1ff),\n"
    "\t\t     (g->fb_pa + o) | (1u << 10) | (3u << 8) | (1u << 6) | 1u);\n")

sub("bsd/dev/sweet_a6xx.c",
    "#define PAS_GPU\t\t13\n"
    "#define ZAP_REGION\t0x99515000ull\t/* RMX1931 reserved-memory pil_gpu_region */\n"
    "#define ZAP_SIZE\t0x2000u\n",
    "#define PAS_GPU\t\t13\n"
    "#define ZAP_SIZE\t0x2000u\t\t/* pil_gpu_region size (NEX3 DT: 0x98715000 + 0x2000) */\n")

sub("bsd/dev/sweet_a6xx.c",
    "\tif (!mdt || !b02 || slen > ZAP_SIZE)\n"
    "\t\treturn -1;\n"
    "\ta6_write(a6_pool_pa(g, A6_OFF_ZAP_META), mdt, mlen);\n",
    "\tif (!mdt || !b02 || slen > ZAP_SIZE)\n"
    "\t\treturn -1;\n"
    "\ta6_log(\"zap: region %llx size %u, mdt %u b02 %u\\n\",\n"
    "\t       (unsigned long long)g->zap_region, ZAP_SIZE, mlen, slen);\n"
    "\ta6_write(a6_pool_pa(g, A6_OFF_ZAP_META), mdt, mlen);\n")

sub("bsd/dev/sweet_a6xx.c",
    "\trc = scm(2, 3, PAS_GPU, ZAP_REGION, ZAP_SIZE, &r1);\n",
    "\trc = scm(2, 3, PAS_GPU, g->zap_region, ZAP_SIZE, &r1);\n")

sub("bsd/dev/sweet_a6xx.c",
    "\ta6_write(ZAP_REGION, seg, ZAP_SIZE);\n",
    "\ta6_write(g->zap_region, seg, ZAP_SIZE);\n")

# ---------------- sweet_gpu.c ----------------
sub("bsd/dev/sweet_gpu.c",
    "\ta6_init_state(&gpu, ptoa_64(pn));\n",
    "\ta6_init_state(&gpu, ptoa_64(pn));\n"
    "\tuint64_t fbpa = 0, zapr = 0;\n"
    "\tif (PE_parse_boot_argn(\"sweetfbpa\", &fbpa, sizeof(fbpa)) && fbpa) {\n"
    "\t\tgpu.fb_pa = fbpa;\n"
    "\t}\n"
    "\tif (PE_parse_boot_argn(\"sweetzap\", &zapr, sizeof(zapr)) && zapr) {\n"
    "\t\tgpu.zap_region = zapr;\n"
    "\t}\n")

sub("bsd/dev/sweet_gpu.c",
    "#define PANEL_W\t\t1080\n#define PANEL_H\t\t2400\n",
    "#define PANEL_W\t\t1080\n#define PANEL_H\t\t2256\t/* NEX3 PD1923 panel (was 2400 on RMX1931) */\n")

sub("bsd/dev/sweet_gpu.c",
    "/* ABL scans out through VIG0 + VIG1 (540 columns each); autorefresh picks a flushed change up. */\n"
    "void\nsweet_gpu_panel_stride(uint32_t stride)\n{\n"
    "\ta6_wr(SSPP_VIG(0) + SSPP_YSTRIDE0, stride);\n"
    "\ta6_wr(SSPP_VIG(1) + SSPP_YSTRIDE0, stride);\n"
    "\ta6_wr(CTL0_FLUSH, 0x3);\n",
    "/* ABL scans out through VIG0 (+ VIG1 on RMX1931, 540 columns each); autorefresh picks a flushed change up. */\n"
    "void\nsweet_gpu_panel_stride(uint32_t stride)\n{\n"
    "\ta6_wr(SSPP_VIG(0) + SSPP_YSTRIDE0, stride);\n"
    "\tif (a6_rd(SSPP_VIG(1)) != 0) {\t/* VIG1 programmed: RMX1931 only; NEX3 scans VIG0 alone */\n"
    "\t\ta6_wr(SSPP_VIG(1) + SSPP_YSTRIDE0, stride);\n"
    "\t}\n"
    "\ta6_wr(CTL0_FLUSH, 0x3);\n")

# ---------------- SweetHID.cpp ----------------
sub("iokit/Kernel/arm/hid/SweetHID.cpp",
    "/* Touch reports panel pixels; flame's panel is 1080x2280 (SWEET.h). */\n"
    "#define SWEET_PANEL_W 1080\n"
    "#define SWEET_PANEL_H 2400\n",
    "/* Touch reports panel pixels; NEX3 PD1923's panel is 1080x2256 (SOFEG04). The boot\n"
    " * framebuffer / logical canvas is the panel itself (1080x2256): the ABL fb is\n"
    " * 1080x2340, so a 2340-tall logical canvas loses the bottom 84 rows on the panel. */\n"
    "#define SWEET_PANEL_W 1080\n"
    "#define SWEET_PANEL_H 2256\n"
    "#define SWEET_FB_W    1080\n"
    "#define SWEET_FB_H    2256\n")

sub("iokit/Kernel/arm/hid/SweetHID.cpp",
    "\tfLogicalW = native ? 1080 : 1125;\n"
    "\tfLogicalH = native ? SWEET_PANEL_H : 2499;\n"
    "\tfOffX = (fLogicalW - SWEET_PANEL_W) / 2;\n"
    "\tfOffY = (fLogicalH - SWEET_PANEL_H) / 2;\n",
    "\tfLogicalW = native ? SWEET_FB_W : 1125;\n"
    "\tfLogicalH = native ? SWEET_FB_H : 2499;\n"
    "\tfOffX = (fLogicalW - SWEET_FB_W) / 2;\n"
    "\tfOffY = (fLogicalH - SWEET_FB_H) / 2;\n")

# ---------------- sweet_spmi.c ----------------
sub("bsd/dev/sweet_spmi.c",
    "\tcase 2:\n"
    "\t\treturn peripheral == 0x10 || peripheral == 0x11 || peripheral == 0x12 ||\n"
    "\t\t       peripheral == 0x13 || peripheral == 0x16 || peripheral == 0x24;\n",
    "\tcase 2:\n"
    "\t\treturn peripheral == 0x10 || peripheral == 0x11 || peripheral == 0x12 ||\n"
    "\t\t       peripheral == 0x13 || peripheral == 0x16 || peripheral == 0x24 ||\n"
    "\t\t       peripheral == 0x40 || peripheral == 0x41; /* PM8150B FG gen4 batt_soc / batt_info */\n")

# ---------------- SweetBattery.cpp ----------------
B = "iokit/Kernel/arm/SweetBattery.cpp"

sub(B,
    " * sweetbattery=1: read-only PM6150/PM8150 polling every 30 seconds when no\n"
    " * dedicated board gauge is active.\n",
    " * sweetbattery=1: read-only PM6150/PM8150 polling every 30 seconds when no\n"
    " * dedicated board gauge is active.\n"
    " * sweetbattery=2 (NEX3): read-only PM8150B SID 2 poll of the SMB5 charger and\n"
    " * the FG gen4 gauge (SOC, voltage, current, battery temperature).\n")

sub(B,
    "\tbool fTimerAdded, fRunning, fReal, fHasBoardGauge;\n"
    "\tint fLastMode;\n",
    "\tbool fTimerAdded, fRunning, fReal, fHasBoardGauge;\n"
    "\tbool fNex3, fNex3Logged;\n"
    "\tunsigned fMaxMah;\n"
    "\tint fTempCenti;\n"
    "\tbool fTempValid;\n"
    "\tint fLastMode;\n")

sub(B,
    "\tvoid poll(void);\n",
    "\tvoid poll(void);\n\tvoid pollNex3(void);\n")

sub(B,
    "\tstatic bool readWord(unsigned address, uint16_t *value);\n",
    "\tstatic bool readWord(unsigned sid, unsigned address, uint16_t *value);\n")

sub(B,
    "\tfLoop = NULL;\n\tfTimer = NULL;\n"
    "\tfTimerAdded = fRunning = fReal = fHasBoardGauge = false;\n",
    "\tfLoop = NULL;\n\tfTimer = NULL;\n"
    "\tfTimerAdded = fRunning = fReal = fHasBoardGauge = false;\n"
    "\tfNex3 = fNex3Logged = false;\n"
    "\tfMaxMah = 5020;\n"
    "\tfTempCenti = 2500;\n"
    "\tfTempValid = false;\n")

sub(B,
    "\t/* Use consistent mAh units (DT nominal=5020). powerd computes C*100/M. */\n"
    "\tconst unsigned capacity = (5020u * percent + 50u) / 100u;\n"
    "\tsetBatteryInstalled(true);\n"
    "\tsetCurrentCapacity(capacity);\n"
    "\tsetMaxCapacity(5020);\n",
    "\t/* Use consistent mAh units (DT nominal: RMX1931 5020, NEX3 4500). powerd computes C*100/M. */\n"
    "\tconst unsigned capacity = (fMaxMah * percent + 50u) / 100u;\n"
    "\tsetBatteryInstalled(true);\n"
    "\tsetCurrentCapacity(capacity);\n"
    "\tsetMaxCapacity(fMaxMah);\n")

sub(B,
    "\tputNumber(\"AppleRawMaxCapacity\", 5020);\n"
    "\tputNumber(\"DesignCapacity\", 5020);\n",
    "\tputNumber(\"AppleRawMaxCapacity\", fMaxMah);\n"
    "\tputNumber(\"DesignCapacity\", fMaxMah);\n")

sub(B,
    "\t/* iOS battery convention: centidegrees C; fixed 25 C, NOT measured. */\n"
    "\tputNumber(\"Temperature\", 2500);\n",
    "\t/* iOS battery convention: centidegrees C (25.00 C unless the gauge reported one). */\n"
    "\tputNumber(\"Temperature\", (UInt32)fTempCenti);\n")

sub(B,
    "\tputBool(\"SweetBatteryTemperatureEstimated\", true);\n"
    "\tputBool(\"SweetBatteryFallback\", !measured);\n",
    "\tputBool(\"SweetBatteryTemperatureEstimated\", !fTempValid);\n"
    "\tputBool(\"SweetBatteryFallback\", !measured);\n")

sub(B,
    "\t\tUInt32 values[] = {capacity, 5020, mv, (UInt32)ma, 0,\n",
    "\t\tUInt32 values[] = {capacity, fMaxMah, mv, (UInt32)ma, 0,\n")

sub(B,
    "\t\tIOLog(\"SWEET BATTERY: %s, %u%% %umV external=%d charging=%d\\n\",\n"
    "\t\t    measured ? \"PM6150 / estimated SOC\" : \"static fallback\",\n"
    "\t\t    percent, mv, external, charging);\n",
    "\t\tIOLog(\"SWEET BATTERY: %s, %u%% %umV %dmA %d.%02dC external=%d capable=%d charging=%d full=%d\\n\",\n"
    "\t\t    measured ? (fNex3 ? \"NEX3 PM8150B SMB5/FG4\" : \"PM6150 / estimated SOC\") : \"static fallback\",\n"
    "\t\t    percent, mv, ma, fTempCenti / 100, fTempCenti % 100,\n"
    "\t\t    external, capable, charging, full);\n")

sub(B,
    "bool\nSweetBattery::readWord(unsigned address, uint16_t *value)\n{\n"
    "\tuint16_t previous = 0;\n"
    "\tfor (unsigned attempt = 0; attempt < 4; ++attempt) {\n"
    "\t\tuint8_t lo, hi;\n"
    "\t\tif (sweet_spmi_read(0, address, &lo) ||\n"
    "\t\t    sweet_spmi_read(0, address + 1, &hi)) {\n",
    "bool\nSweetBattery::readWord(unsigned sid, unsigned address, uint16_t *value)\n{\n"
    "\tuint16_t previous = 0;\n"
    "\tfor (unsigned attempt = 0; attempt < 4; ++attempt) {\n"
    "\t\tuint8_t lo, hi;\n"
    "\t\tif (sweet_spmi_read(sid, address, &lo) ||\n"
    "\t\t    sweet_spmi_read(sid, address + 1, &hi)) {\n")

sub(B,
    "\tif (fHasBoardGauge) {\n\t\treturn;\n\t}\n"
    "\tuint8_t type, present, usb, path, charger, error, temperature;\n"
    "\tuint16_t rawVoltage;\n"
    "\tbool valid = fReal &&\n"
    "\t    !sweet_spmi_read(0, 0x4804, &type) && type == 0x0d &&\n"
    "\t    !sweet_spmi_read(0, 0x4808, &present) && (present & 1u) &&\n"
    "\t    readWord(0x48c0, &rawVoltage) && rawVoltage != 0x8000 &&\n",
    "\tif (fNex3) {\n\t\tpollNex3();\n\t\treturn;\n\t}\n"
    "\tif (fHasBoardGauge) {\n\t\treturn;\n\t}\n"
    "\tuint8_t type, present, usb, path, charger, error, temperature;\n"
    "\tuint16_t rawVoltage;\n"
    "\tbool valid = fReal &&\n"
    "\t    !sweet_spmi_read(0, 0x4804, &type) && type == 0x0d &&\n"
    "\t    !sweet_spmi_read(0, 0x4808, &present) && (present & 1u) &&\n"
    "\t    readWord(0, 0x48c0, &rawVoltage) && rawVoltage != 0x8000 &&\n")

sub(B,
    "\tif (!valid) {\n"
    "\t\tpublish(100, 4200, 0, true, true, false, true, false, false);\n"
    "\t\treturn;\n"
    "\t}\n",
    "\tif (!valid) {\n"
    "\t\t/* No telemetry: neutral state (no AC, not charging), never a fake charger. */\n"
    "\t\tfTempValid = false;\n"
    "\t\tfTempCenti = 2500;\n"
    "\t\tpublish(100, 4200, 0, false, false, false, false, false, false);\n"
    "\t\treturn;\n"
    "\t}\n")

sub(B,
    "\tbool currentValid = !sweet_spmi_read(0, 0x4805, &subtype) &&\n"
    "\t    (subtype == 3 || subtype == 4) && readWord(0x48c2, &rawCurrent) &&\n"
    "\t    rawCurrent != 0x8000;\n",
    "\tbool currentValid = !sweet_spmi_read(0, 0x4805, &subtype) &&\n"
    "\t    (subtype == 3 || subtype == 4) && readWord(0, 0x48c2, &rawCurrent) &&\n"
    "\t    rawCurrent != 0x8000;\n")

NEX3_POLL = r'''
/*
 * NEX3 (PD1923): PM8150B at SPMI SID 2 -- SMB5 charger (0x1000..) and FG gen4
 * (batt_soc 0x4000 subtype 0x10, batt_info 0x4100 subtype 0x11). Read-only.
 * Addresses / scaling from drivers/power/supply/qcom (smb5-reg.h, fg-reg.h,
 * fg-util.c, qpnp-fg-gen4.c, android-msm-bramble-4.19):
 *   BATT_SOC_FG_MONOTONIC_SOC 0x4009 (copy 0x400A): raw SOC 0..255
 *   BATT_INFO_VBATT 0x41A0 (copy 0x41A6): uV = raw * 122070 / 1000
 *   BATT_INFO_IBATT 0x41A2 (copy 0x41A8): s16, uA = raw * 488281 / 1000,
 *       negative = charging (fg-gen4), IOPMPowerSource wants positive = charging
 *   BATT_INFO_BATT_TEMP 0x4150/0x4151: 10-bit signed, 0.25 C (centi = raw * 25)
 *   SMB5 0x1310 USBIN_INT_RT_STS bit4, 0x110B POWER_PATH_STATUS
 *       (bit4 USE_USBIN, bit0 VALID_INPUT, bit6 USBIN_SUSPEND),
 *       0x1006 CHARGING_STATUS_1 state (1..4 charging, 5 terminate),
 *       0x1007 status2 bit1 BAT_OV, 0x100D status7 bits3:2 too hot/cold.
 */
void
SweetBattery::pollNex3(void)
{
	uint8_t subtype = 0, socLo = 0, socHi = 0;
	uint8_t usb = 0, path = 0, charger = 0, error = 0, temperature = 0;
	uint16_t vraw = 0, vcp = 0, iraw = 0, icp = 0, traw = 0;

	bool fgOk = fReal &&
	    !sweet_spmi_read(2, 0x4005, &subtype) && (subtype & 0x1fu) == 0x10 &&
	    !sweet_spmi_read(2, 0x4009, &socLo) && !sweet_spmi_read(2, 0x400A, &socHi) &&
	    socLo == socHi;
	bool vOk = readWord(2, 0x41A0, &vraw) && readWord(2, 0x41A6, &vcp) && vraw == vcp;
	unsigned mv = vOk ? (unsigned)(((uint64_t)vraw * 122070u) / 1000000u) : 0;
	bool voltageOk = vOk && mv >= 2800 && mv <= 4600;
	bool iOk = readWord(2, 0x41A2, &iraw) && readWord(2, 0x41A8, &icp) && iraw == icp;
	int ma = 0;
	if (iOk) {
		int sraw = (iraw & 0x8000u) ? (int)iraw - 65536 : (int)iraw;
		/* negative raw = charging; IOPMPowerSource positive = charging, mA */
		ma = (int)(-((int64_t)sraw * 488281) / 1000000);
	}
	bool chOk = !sweet_spmi_read(2, 0x1310, &usb) && !sweet_spmi_read(2, 0x110b, &path) &&
	    !sweet_spmi_read(2, 0x1006, &charger) && !sweet_spmi_read(2, 0x1007, &error) &&
	    !sweet_spmi_read(2, 0x100d, &temperature);
	bool external = false, capable = false, charging = false, full = false;
	if (chOk) {
		external = (usb & 0x10u) != 0;
		capable = external && (path & 0x10u) && (path & 1u) && !(path & 0x40u);
		unsigned state = charger & 7u;
		charging = capable && state >= 1 && state <= 4 && !(error & 2u) && !(temperature & 0x0cu);
		full = external && state == 5 && !(error & 2u);
	}
	bool tOk = readWord(2, 0x4150, &traw);
	int t10 = (int)(traw & 0x3ffu);
	if (t10 & 0x200) {
		t10 -= 0x400;
	}
	int centi = t10 * 25;
	bool tempOk = tOk && centi >= 0 && centi <= 8000;
	fTempValid = tempOk;
	fTempCenti = tempOk ? centi : 2500;

	if (!fNex3Logged) {
		fNex3Logged = true;
		IOLog("SWEET BATTERY: NEX3 raw subtype=%#x fgOk=%d soc=%#x/%#x vraw=%u vcp=%u mv=%u iraw=%u icp=%u ma=%d "
		      "chOk=%d usb=%#x path=%#x chgr=%#x err=%#x tsts=%#x traw=%#x\n",
		    subtype, fgOk, socLo, socHi, vraw, vcp, mv, iraw, icp, ma,
		    chOk, usb, path, charger, error, temperature, traw);
	}

	if (!fgOk || !voltageOk) {
		/* Gauge not answering or implausible: neutral, not "AC + full". */
		fTempValid = false;
		fTempCenti = 2500;
		publish(100, 4200, 0, false, false, false, false, false, false);
		return;
	}
	/* fg_get_msoc(): 255 -> 100, 0 -> 0, else round((raw - 1) * 98 / 253) + 1 */
	unsigned rawSoc = socLo;
	unsigned soc = rawSoc == 255 ? 100u :
	    rawSoc == 0 ? 0u : (unsigned)(((rawSoc - 1) * 98u + 126u) / 253u) + 1u;
	publish(full ? 100 : soc, mv, ma, external, capable, charging, full, true, iOk);
}

'''

sub(B,
    "void\nSweetBattery::timerFired(OSObject *owner, IOTimerEventSource *sender)\n",
    NEX3_POLL.lstrip("\n") + "void\nSweetBattery::timerFired(OSObject *owner, IOTimerEventSource *sender)\n")

sub(B,
    "\tint real = 0;\n"
    "\t(void)PE_parse_boot_argn(\"sweetbattery\", &real, sizeof(real));\n"
    "\tfReal = real == 1 && sweet_spmi_init() == 0;\n",
    "\tint real = 0;\n"
    "\t(void)PE_parse_boot_argn(\"sweetbattery\", &real, sizeof(real));\n"
    "\tfNex3 = (real == 2);\n"
    "\tif (fNex3) {\n"
    "\t\tfMaxMah = 4500; /* NEX3 PD1923 battery (DT 4103178_bbk_pd19245g_4500mah) */\n"
    "\t}\n"
    "\tfReal = (real == 1 || real == 2) && sweet_spmi_init() == 0;\n")

print("nex3 gpu/battery/panel staged")