#!/usr/bin/env python3
"""0242: add `dcsbl <raw>` to the TCP 2223 command path for DSI DCS 0x51 tests."""
from pathlib import Path
p = Path("bsd/dev/sweet_usb.c")
s = p.read_text()
if "SWEET CMD: dcsbl" in s:
    print("0242: already patched")
    raise SystemExit(0)
anchor = '''	if (strncmp(cmd, "brightness ", 11) == 0) {
		const char *p = cmd + 11;
		int pct = ud_num(&p);
		int rc = sweet_backlight_set_pct((uint32_t)(pct < 0 ? 0 : (pct > 100 ? 100 : pct)));
		printf("SWEET CMD: brightness %d%% -> %d\\n", pct, rc);
		lck_mtx_unlock(&ud_cmd_mtx);
		return;
	}
'''
add = '''	if (strncmp(cmd, "dcsbl ", 6) == 0) {
		const char *p = cmd + 6;
		int raw = ud_num(&p);
		extern int sweet_dsi_set_brightness(uint32_t raw);
		int rc = sweet_dsi_set_brightness((uint32_t)(raw < 0 ? 0 : raw));
		printf("SWEET CMD: dcsbl %d -> %d\\n", raw, rc);
		lck_mtx_unlock(&ud_cmd_mtx);
		return;
	}
'''
if s.count(anchor) != 1:
    raise SystemExit("0242: brightness anchor count=%d" % s.count(anchor))
s = s.replace(anchor, anchor + add, 1)
p.write_text(s)
print("0242: sweet_usb.c patched (dcsbl command)")
