#!/usr/bin/env python3
"""0253: make AppleCLCD vsync notifications use Apple/ios-hyper payload order.

The six 32-bit slots are three little-endian 64-bit values:
  (refresh host time, presented host time, vsync count)
Sending (count, now, period) made CoreAnimation's WindowServer fall into a
steady ~10 Hz display-link cadence on sweet even though the GPU took <1 ms per
frame.  ios-hyper sends (now, now, count); match that here.
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()
old = """\t/*
\t * CA::WindowServer::IOMFBServer::vsync_callback(fb, a1, a2, a3, refcon): a1 only goes to kdebug, a2 is
\t * the vsync's host time and a2 + a3 the next one (a3 = the refresh period, also CA's CVTimeStamp
\t * videoRefreshPeriod). a3 was 0: CA saw every frame's deadline as already past.
\t */
\tuint64_t period = fb->fVsyncAbs;
\tuint64_t values[6] = {
\t\t(uint32_t)count, (uint32_t)(count >> 32),
\t\t(uint32_t)now, (uint32_t)(now >> 32),
\t\t(uint32_t)period, (uint32_t)(period >> 32),
\t};
"""
new = """\t/*
\t * Apple IOMobileFramebuffer's vsync payload is six 32-bit halves forming three 64-bit numbers:
\t * (refresh host time, presented host time, vsync count), matching ios-hyper.
\t * Sending (count, now, period) here left CoreAnimation at a steady ~10 Hz cadence.
\t */
\tuint64_t values[6] = {
\t\t(uint32_t)now, (uint32_t)(now >> 32),
\t\t(uint32_t)now, (uint32_t)(now >> 32),
\t\t(uint32_t)count, (uint32_t)(count >> 32),
\t};
"""
n = s.count(old)
if n != 1:
    raise SystemExit("0253: SweetFramebuffer vsync block count=%d" % n)
p.write_text(s.replace(old, new, 1))
print("0253: vsync payload reordered to (now, now, count)")
