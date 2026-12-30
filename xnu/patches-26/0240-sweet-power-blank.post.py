#!/usr/bin/env python3
"""0240: make RequestPowerChange(0) blank the direct-scanout panel and wake cleanly.

Stage540 direct scanout bypassed the old vsync fade path (which only dimmed the
PE framebuffer that VIG0 no longer scanned).  On lock/display-off, switch VIG0
back to a cleared PE framebuffer and skip the fade loop while fDirectPanel is
set; on wake, the existing dirty flag presents fLastRec and re-enters direct
scanout.  This makes the physical power key actually turn the screen off.
"""
from pathlib import Path

f = "iokit/Kernel/arm/SweetFramebuffer.cpp"
p = Path(f)
s = p.read_text()

old_fade = """	if (fb->fPowerOff) {
		/* Fade out: halve every channel each vsync, then black, then idle. */
"""
new_fade = """	if (fb->fPowerOff) {
		if (fb->fDirectPanel) {
			/* VIG0 was restored to the (cleared) PE fb by RequestPowerChange(off);
			 * do not fade the old PE memory while direct scanout is parked. */
			IOLockUnlock(fb->fLock);
			sender->setTimeoutUS(SWEET_FB_VSYNC_US);
			return;
		}
		/* Fade out: halve every channel each vsync, then black, then idle. */
"""
assert s.count(old_fade) == 1, s.count(old_fade)
s = s.replace(old_fade, new_fade, 1)

start = s.index("\t\t\tif (off != fFB->fPowerOff) {")
end = s.index("IOLog(\"SWEET FB: display %s", start)
end = s.index("\n", end) + 1
new_pwr = """\t\t\tbool blank = false;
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
\t\t\tIOLog(\"SWEET FB: display %s\\n\", off ? \"off\" : \"on\");
"""
s = s[:start] + new_pwr + s[end:]
p.write_text(s)
print("0240: SweetFramebuffer power blank patched")
