#!/usr/bin/env python3
"""0246: drive the panel's real backlight (MIPI DCS 0x51) from CoreBrightness.

Until now AppleARMBacklight only darkened the scanout in software (LM alpha); the AMOLED panel
stayed at full 2047 DBV and the brightness slider/auto-brightness changed a composited overlay.
0242 added sweet_dsi_set_brightness() and the manual "dcsbl <raw>" command (DMA accepted,
done=1).  Now applyNitsQ16() sends that hardware level whenever it changes and drops the software
alpha to 0; if the DSI command fails (controller not enabled / DMA error) it falls back to the old
software dim so a panel that cannot take the command still has a working slider.
Boot-arg "sweetblhw=0" forces the software path (for A/B comparison).
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()
if "0246 sweet_bl_hw" in s:
    print("0246: already applied")
    raise SystemExit(0)

anchor = "class AppleARMBacklight : public IOService {"
if s.count(anchor) != 1:
    raise SystemExit("0246: class anchor count=%d" % s.count(anchor))
s = s.replace(anchor,
    "extern \"C\" int sweet_dsi_set_brightness(uint32_t raw);\n"
    "/* 0246 sweet_bl_hw: real panel brightness via DCS 0x51 (0 = software dim fallback). */\n"
    "static int sweet_bl_hw_enabled(void)\n"
    "{\n"
    "\tstatic int en = -1;\n"
    "\tif (en < 0) {\n"
    "\t\tuint32_t v = 1;\n"
    "\t\tPE_parse_boot_argn(\"sweetblhw\", &v, sizeof(v));\n"
    "\t\ten = v ? 1 : 0;\n"
    "\t}\n"
    "\treturn en;\n"
    "}\n\n" + anchor, 1)

old = """	uint32_t alpha;
	if (rawQ16 == 0) {
		alpha = 255;	/* True AMOLED 0-nit black (0xff000000) on lock/sleep */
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
"""
new = """	uint32_t alpha;
	int hw_ok = 0;
	if (rawQ16 == 0) {
		alpha = 255;	/* True AMOLED 0-nit black (0xff000000) on lock/sleep */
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
"""
if s.count(old) != 1:
    raise SystemExit("0246: applyNitsQ16 body anchor count=%d" % s.count(old))
s = s.replace(old, new, 1)

old_log = """	if (fLogCount < 8) {
		fLogCount++;
		IOLog("SWEET BL: nits_q16=%u (%u mNits) -> sRGB %u/256 dim_alpha=%u\\n",
		    rawQ16, fMillinits, scale256, alpha);
	}
"""
new_log = """	if (fLogCount < 16) {
		fLogCount++;
		IOLog("SWEET BL: nits_q16=%u (%u mNits) -> raw=%u hw=%d sRGB %u/256 dim_alpha=%u\\n",
		    rawQ16, fMillinits, fRawLevel, hw_ok, scale256, alpha);
	}
"""
if s.count(old_log) != 1:
    raise SystemExit("0246: log anchor count=%d" % s.count(old_log))
s = s.replace(old_log, new_log, 1)
p.write_text(s)

# board/display.c: coalesce repeated DBV values so CoreBrightness ramps do not flood DSI.
p = Path("bsd/dev/board/sweet/display.c")
s = p.read_text()
if "0246 dcs_last_raw" in s:
    print("0246: board display already changed")
else:
    anchor = """int
sweet_dsi_set_brightness(uint32_t raw)
{
	uint32_t ctrl, status, len, i, intr;
	uint64_t pa;
	uint8_t *p = dsi_dma_pkt;
"""
    repl = """static uint32_t dcs_last_raw = 0xffffffffu;	/* 0246 dcs_last_raw */

int
sweet_dsi_set_brightness(uint32_t raw)
{
	uint32_t ctrl, status, len, i, intr;
	uint64_t pa;
	uint8_t *p = dsi_dma_pkt;
"""
    if s.count(anchor) != 1:
        raise SystemExit("0246: display anchor count=%d" % s.count(anchor))
    s = s.replace(anchor, repl, 1)
    anchor2 = """	if (raw < dd.bl_min) raw = dd.bl_min;
	if (raw > dd.bl_max) raw = dd.bl_max;

	memset(p, 0xff, sizeof(dsi_dma_pkt));
"""
    repl2 = """	if (raw < dd.bl_min) raw = dd.bl_min;
	if (raw > dd.bl_max) raw = dd.bl_max;
	if (raw == dcs_last_raw) {
		return 0;	/* 0246 dcs_last_raw: same DBV already on the panel */
	}

	memset(p, 0xff, sizeof(dsi_dma_pkt));
"""
    if s.count(anchor2) != 1:
        raise SystemExit("0246: display clamp anchor count=%d" % s.count(anchor2))
    s = s.replace(anchor2, repl2, 1)
    # mark last raw right after the DMA-done check
    old3 = """	int done = 0;
	for (i = 0; i < 50; i++) {
		if (dd_rd(dd.dsi, DSI_INT_CTRL) & 1u) {
			done = 1;
			break;
		}
		delay(100);
	}
"""
    if s.count(old3) != 1:
        raise SystemExit("0246: done loop anchor count=%d" % s.count(old3))
    old4 = """	return done ? 0 : -4;
}
"""
    if s.count(old4) != 1:
        raise SystemExit("0246: return anchor count=%d" % s.count(old4))
    s = s.replace(old4, """	if (done) {
		dcs_last_raw = raw;
	}
	return done ? 0 : -4;
}
""", 1)
    # clear the coalescing cache on display off so the next wake re-sends the same DBV
    old5 = """void
sweet_display_off(void)
{
	vm_offset_t v = dd.mdp + DD_VIG_BASE, sc = v + DD_VIG_QSEED;
	vm_offset_t lm = dd.mdp + DD_LM0;

	if (!dd.showing || !dd.mdp_ok) {
		return;
	}
"""
    if s.count(old5) != 1:
        raise SystemExit("0246: display_off anchor count=%d" % s.count(old5))
    s = s.replace(old5, """void
sweet_display_off(void)
{
	vm_offset_t v = dd.mdp + DD_VIG_BASE, sc = v + DD_VIG_QSEED;
	vm_offset_t lm = dd.mdp + DD_LM0;

	dcs_last_raw = 0xffffffffu;	/* 0246 dcs_last_raw: re-send DBV after panel wake */
	if (!dd.showing || !dd.mdp_ok) {
		return;
	}
""", 1)
    p.write_text(s)
print("0246: hardware DCS brightness wired into AppleARMBacklight with software fallback")