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

old_pwr = """			if (off != fFB->fPowerOff) {
				fFB->fPowerOff = off;
				fFB->fFadeStep = 0;
				if (!off && fFB->fHasSwap) {
					memcpy(fFB->fPending, fFB->fLastRec, SWEET_FB_SWAP_REC_SIZE);
				}
				fFB->fDirty = true;	/* on: redraw the latest frame */
			}
			IOLockUnlock(fFB->fLock);
			IOLog("SWEET FB: display %s\n", off ? "off" : "on");
"""
new_pwr = """			bool blank = false;
			if (off != fFB->fPowerOff) {
				fFB->fPowerOff = off;
				fFB->fFadeStep = 0;
				if (!off && fFB->fHasSwap) {
					memcpy(fFB->fPending, fFB->fLastRec, SWEET_FB_SWAP_REC_SIZE);
				}
				fFB->fDirty = true;	/* on: redraw the latest frame */
				blank = off;
			}
			IOLockUnlock(fFB->fLock);
			if (blank) {
				IOLockLock(fFB->fPresentLock);
				if (fFB->fPixels) {
					bzero((void *)fFB->fPixels, (size_t)fFB->fRowBytes * fFB->fHeight);
				}
				sweet_display_off();
				IOLockUnlock(fFB->fPresentLock);
			}
			IOLog("SWEET FB: display %s\n", off ? "off" : "on");
"""
assert s.count(old_pwr) == 1, s.count(old_pwr)
s = s.replace(old_pwr, new_pwr, 1)
p.write_text(s)
print("0240: SweetFramebuffer power blank patched")
