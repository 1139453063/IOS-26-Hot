#!/usr/bin/env python3
"""0241: sweetfb_native reports the NEX3 active panel (1080x2256), not the ABL PE fb.

The ABL boot framebuffer is 1080x2340, but the SOFEG04 active panel and every
iOS 27.3 CoreAnimation swap surface are 1080x2256.  With sweetfb_native=1 the
old code copied fWidth/fHeight (1080x2340) into fLogicalW/H, which would still
squash the UI vertically.  Report the real panel size so UIKit/CA render 1:1.
"""
from pathlib import Path

f = "iokit/Kernel/arm/SweetFramebuffer.cpp"
p = Path(f)
s = p.read_text()

old = (
    "\tint native = 0;\n"
    "\tPE_parse_boot_argn(\"sweetfb_native\", &native, sizeof(native));\n"
    "\tfLogicalW = fWidth;\n"
    "\tfLogicalH = fHeight;\n"
)
new = old + (
    "\tif (native) {\n"
    "\t\t/* 0241: NEX3 SOFEG04 panel; CA swaps arrive as 1080x2256. */\n"
    "\t\tfLogicalW = 1080;\n"
    "\t\tfLogicalH = 2256;\n"
    "\t}\n"
)
assert s.count(old) == 1, s.count(old)
s = s.replace(old, new, 1)
p.write_text(s)
print("0241: SweetFramebuffer native logical = 1080x2256")
