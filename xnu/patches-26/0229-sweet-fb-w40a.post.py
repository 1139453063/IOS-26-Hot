#!/usr/bin/env python3
"""0229: show iOS 27.3 wide-gamut (w40a) swaps on the CPU fallback path.

iOS 27.3.1 backboardd presents a 1080x2256 surface in
kCVPixelFormatType_40ARGBLEWideGamut ('w40a', 0x77343061): 8 bytes per pixel,
four little-endian uint16 lanes in B,G,R,A order with the 10-bit value in the
top bits.  The framebuffer only copies 4-byte BGRA surfaces, so presentGPU
falls back with "surface format/size/pitch" and the CPU copy is skipped,
leaving the last kernel console frame frozen on the panel.

Convert each w40a row to BGRA8 (the high byte of each lane) and feed it
through the existing copyRow() path (corner mask + software dimming).
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()
if "0229 w40a" in s:
    print("0229: SweetFramebuffer.cpp already applied")
else:
    present_anchor = """void
AppleCLCD::present(const uint8_t *rec)
{
"""
    if s.count(present_anchor) != 1:
        raise SystemExit(f"0229: present anchor count={s.count(present_anchor)}")
    helper = """/* 0229 w40a: iOS 27 wide gamut 40ARGBLE (4 x uint16 LE, B/G/R/A lanes,
 * 10-bit value in the MSBs of each 16-bit lane).  The high byte of each
 * lane is the BGRA8 component the panel path expects. */
#define SWEET_FB_FORMAT_W40A            0x77343061u

static inline uint32_t
sweet_w40a_pixel(const uint8_t *p)
{
	return (uint32_t)p[1] | ((uint32_t)p[3] << 8) |
	    ((uint32_t)p[5] << 16) | ((uint32_t)p[7] << 24);
}

"""
    s = s.replace(present_anchor, helper + present_anchor, 1)

    old_last = """		uint64_t last = (uint64_t)s->offset + (uint64_t)(sy + h - 1) * s->bytesPerRow +
		    (uint64_t)(sx + w) * 4;"""
    new_last = """		uint64_t last = (uint64_t)s->offset + (uint64_t)(sy + h - 1) * s->bytesPerRow +
		    (uint64_t)(sx + w) * bpe;"""
    if s.count(old_last) != 1:
        raise SystemExit(f"0229: last anchor count={s.count(old_last)}")
    s = s.replace(old_last, new_last, 1)

    old_origin = """		/* Logical (presented) display coordinates -> panel coordinates. */
		dx -= fOffX;
		dy -= fOffY;
		if (dx < 0) {
			sx -= dx;
			w += dx;
			dx = 0;
		}
		if (dy < 0) {
			sy -= dy;
			h += dy;
			dy = 0;
		}"""
    new_origin = """		/*
		 * 0230: iOS 27.3 swaps native 1080x2256 w40a surfaces whose
		 * rectangle is already in panel pixels, not in the 1125x2499
		 * logical canvas.  Applying the old centre crop copied only
		 * 1058x2177 at (0,0) and left the old console on the right
		 * 22 columns (and bottom rows).  Map native surfaces 1:1.
		 */
		bool native = (s->pixelFormat == SWEET_FB_FORMAT_W40A);
		if (!native) {
			/* Logical (presented) display coordinates -> panel coordinates. */
			dx -= fOffX;
			dy -= fOffY;
			if (dx < 0) {
				sx -= dx;
				w += dx;
				dx = 0;
			}
			if (dy < 0) {
				sy -= dy;
				h += dy;
				dy = 0;
			}
		}"""
    if s.count(old_origin) != 1:
        raise SystemExit(f"0229: origin anchor count={s.count(old_origin)}")
    s = s.replace(old_origin, new_origin, 1)

    old_copy = """		if (src != 0 && bpe == 4) {
			for (int32_t y = 0; y < h; y++) {
				copyRow((uint32_t)dx, (uint32_t)(dy + y),
				    (const uint32_t *)(src + s->offset + (uint64_t)(sy + y) * s->bytesPerRow + (uint64_t)sx * 4),
				    (uint32_t)w);
			}
		}"""
    new_copy = """		if (src != 0 && (bpe == 4 || (s->pixelFormat == SWEET_FB_FORMAT_W40A && bpe == 8))) {
			for (int32_t y = 0; y < h; y++) {
				const uint8_t *row = (const uint8_t *)(src + s->offset +
				    (uint64_t)(sy + y) * s->bytesPerRow + (uint64_t)sx * bpe);
				if (bpe == 4) {
					copyRow((uint32_t)dx, (uint32_t)(dy + y),
					    (const uint32_t *)row, (uint32_t)w);
				} else {
					uint32_t wline[1080];
					uint32_t nw = (uint32_t)w;
					if (nw > 1080u) {
						nw = 1080u;
					}
					for (uint32_t px = 0; px < nw; px++) {
						wline[px] = sweet_w40a_pixel(row + (size_t)px * 8u);
					}
					copyRow((uint32_t)dx, (uint32_t)(dy + y), wline, nw);
				}
			}
			if (native && dy + h < (int32_t)fHeight) {
				bzero((void *)(fPixels + (uint64_t)(dy + h) * fRowBytes),
				    (size_t)(fHeight - (dy + h)) * fRowBytes);
			}
		}"""
    if s.count(old_copy) != 1:
        raise SystemExit(f"0229: copy anchor count={s.count(old_copy)}")
    s = s.replace(old_copy, new_copy, 1)
    p.write_text(s)
    print("0229: SweetFramebuffer.cpp w40a support patched")
