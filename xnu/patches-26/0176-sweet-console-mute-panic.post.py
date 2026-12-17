#!/usr/bin/env python3
"""0176: let sweet_console_muted also silence kernel panic text.

Context: iOS 27 dyld dies before launchd, kernel panics at "initproc failed
to start".  To read dyld's own log (libignition messages, ignite() result)
we boot with sweetlogdump=KiB: the kernel prints the previous boot's saved
console log on the glass and sets sweet_console_muted.  Today both console
gates are `sweet_console_muted && !panic_active()` (0067 / 0138), so the
panic repaints the screen and the dumped log is lost before a photo.

This hook drops the `&& !panic_active()` guard from both console transmit
paths, so once sweetlogdump has printed its window the screen stays frozen
(even across a panic) until the phone is power-cycled.  The panic string is
still written to the persistent ring by 0172's sweet_log_flush_panic().
"""
import pathlib
import sys

targets = [
    pathlib.Path("osfmk/console/serial_console.c"),
    pathlib.Path("pexpert/arm/pe_serial.c"),
]

old = "if (sweet_console_muted && !panic_active()) {"
new = "if (sweet_console_muted) { /* 0176: keep screen frozen even during panic */"

for p in targets:
    if not p.exists():
        print(f"0176: missing {p}")
        sys.exit(1)
    s = p.read_text()
    if new in s:
        print(f"0176: {p} already patched")
        continue
    n = s.count(old)
    if n != 1:
        print(f"0176: {p} anchor count={n}")
        sys.exit(1)
    s = s.replace(old, new, 1)
    p.write_text(s)
    print(f"0176: patched {p}")

print("0176: done")