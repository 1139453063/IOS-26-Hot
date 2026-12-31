#!/usr/bin/env python3
"""0257: send the refresh period (not the frame counter) as the third vsync value.

Disassembly of callers inside iOS 27.3.1 CoreAnimation shows
CA::WindowServer::IOMFBServer::vsync_callback(fb, a1, a2, a3, refcon):

  * a2 is this refresh's host time (stored in server+0x5b8, passed to
    wait_for_relbuf_info and IOMFBDisplay::timing_reference, and converted
    to seconds for Server::render_for_time).
  * a3 is the refresh period in host ticks: CATimeWithHostTime(a3) *
    1e9 is stored in CVTimeStamp.videoRefreshPeriod, and a2 + a3 is the
    next refresh host time (CVTimeStamp.hostTime and the AGX timing hint).
  * a1 only reaches kdebug signposts.

IOMFBServer::timer_callback builds the same call from its fallback
_CADisplayTimer with a3 = timing serials multiplied (the refresh period),
never a frame counter.  Passing fVSyncCount as a3 made CA believe the
panel refreshes every ~count ticks.  Restore a3 = fb->fVsyncAbs while
keeping 0256's scheduled deadline in a2.
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()

old = """\t/*
\t * Apple IOMobileFramebuffer's vsync payload is six 32-bit halves forming three 64-bit numbers:
\t * (refresh host time, presented host time, vsync count), matching ios-hyper.
\t * Sending (count, now, period) here left CoreAnimation at a steady ~10 Hz cadence.
\t */
\tuint64_t values[6] = {
\t\t(uint32_t)due, (uint32_t)(due >> 32),
\t\t(uint32_t)due, (uint32_t)(due >> 32),
\t\t(uint32_t)count, (uint32_t)(count >> 32),
\t};
"""

new = """\t/*
\t * vsync payload: three 64-bit values split into six 32-bit halves
\t * (refresh host time, refresh host time, refresh period in host ticks).
\t * CA::WindowServer::IOMFBServer::vsync_callback adds a3 to a2 for the next
\t * refresh deadline and stores CATimeWithHostTime(a3) * 1e9 into
\t * CVTimeStamp.videoRefreshPeriod, so a3 must be the panel period, not a
\t * frame counter (see 0257 analysis).
\t */
\tuint64_t period = fb->fVsyncAbs;
\tuint64_t values[6] = {
\t\t(uint32_t)due, (uint32_t)(due >> 32),
\t\t(uint32_t)due, (uint32_t)(due >> 32),
\t\t(uint32_t)period, (uint32_t)(period >> 32),
\t};
"""

n = s.count(old)
if n != 1:
    raise SystemExit("0257: vsync values block count=%d" % n)
p.write_text(s.replace(old, new, 1))
print("0257: vsync a3 restored to refresh period")
