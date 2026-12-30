#!/usr/bin/env python3
"""Generate the SWEET board_data.h from soc.dtsi + board.dts (subset parser)."""
import re, sys
from pathlib import Path

FIELDS = [
    ("name", "name", "str"), ("description", "description", "str"), ("soc", "soc", "str"),
    ("tlmm_north", "north", "int"), ("tlmm_south", "south", "int"), ("gpio_stride", "gpio-stride", "int"),
    ("spmi_core", "core", "int"), ("spmi_cnfg", "cnfg", "int"), ("spmi_observer", "observer", "int"),
    ("touch_i2c_addr", "touch-i2c-addr", "int"), ("touch_reset", "touch-reset", "int"),
    ("touch_sda", "touch-sda", "int"), ("touch_scl", "touch-scl", "int"),
    ("touch_irq", "touch-irq", "int"), ("key_voldown", "key-voldown", "int"),
    ("touch_rail_core", "touch-rail-core", "str"), ("touch_rail_core_mv", "touch-rail-core-mv", "int"),
    ("touch_rail_avdd", "touch-rail-avdd", "str"), ("touch_rail_avdd_mv", "touch-rail-avdd-mv", "int"),
    ("touch_half_us", "touch-half-us", "int"), ("touch_reset_low_us", "touch-reset-low-us", "int"),
    ("touch_boot_us", "touch-boot-us", "int"), ("touch_settle_us", "touch-settle-us", "int"),
    ("touch_ping_swap_us", "touch-ping-swap-us", "int"), ("touch_ping_retry_us", "touch-ping-retry-us", "int"),
    ("touch_poll_ms", "touch-poll-ms", "int"), ("touch_max_x", "touch-max-x", "int"), ("touch_max_y", "touch-max-y", "int"),
    ("key_power_ppid", "key-power-ppid", "int"), ("key_gpio1_ppid", "key-gpio1-ppid", "int"),
    ("key_gpio_ppid", "key-gpio-ppid", "int"),
    ("key_pon_reg", "key-pon-reg", "int"), ("key_gpio1_reg", "key-gpio1-reg", "int"),
    ("key_gpio6_reg", "key-gpio6-reg", "int"), ("key_poll_ms", "key-poll-ms", "int"),
    ("disp_mdp_phys", "mdp-phys", "int"), ("disp_smmu_phys", "smmu-phys", "int"),
    ("disp_dsi_phys", "dsi-phys", "int"),
    ("disp_panel_w", "panel-w", "int"), ("disp_panel_h", "panel-h", "int"),
    ("disp_panel_bl_min", "panel-bl-min", "int"), ("disp_panel_bl_max", "panel-bl-max", "int"),
    ("disp_panel_bl_bytes", "panel-bl-bytes", "int"), ("disp_panel_bl_msb", "panel-bl-msb", "int"),
]

def parse(path):
    vals = {}
    text = Path(path).read_text()
    text = re.sub(r"//[^\n]*", "", text)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    for m in re.finditer(r'([A-Za-z0-9-]+)\s*=\s*(?:<([^>]+)>|"([^"]*)")', text):
        key, num, string = m.group(1), m.group(2), m.group(3)
        if string is not None:
            vals[key] = string
        else:
            vals[key] = int(num.strip(), 0)
    return vals

def main():
    soc, board, out = sys.argv[1:4]
    vals = {}
    vals.update(parse(soc))
    vals.update(parse(board))
    lines = ['/* generated from soc.dtsi + board.dts; do not edit */',
             '#include "board.h"', 'const struct sweet_board sweet_board_data = {']
    missing = []
    for field, key, typ in FIELDS:
        if key not in vals:
            missing.append(key); continue
        v = vals[key]
        if typ == "str":
            lines.append(f'\t.{field} = "{v}",')
        else:
            lines.append(f'\t.{field} = {hex(v)}u,')
    lines.append('};')
    if missing:
        raise SystemExit("missing board.dts keys: " + ", ".join(missing))
    Path(out).write_text("\n".join(lines) + "\n")

if __name__ == "__main__":
    main()
