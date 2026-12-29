#!/usr/bin/env python3
"""0235: keep touch LDOA14/LDOA17 RPMh votes active in the TCS.

stage534/535 logs show NEX3 TOUCH rail=0/0 (both votes "succeeded") but
probe/id52=-21/ee0000 (Y761 never ACKs) whereas stage529 had probe=0 and
id52=ac3771.  rh_send_cmds() cleared RH_ENABLE/RH_WAIT/RH_CONTROL after
completion; on RPMh an active vote is the programmed TCS payload (Linux keeps
RSC_DRV_CONTROL=AMC_ENABLE with CMD_ENABLE/WAIT set and only removes the
trigger).  Clearing the TCS withdraws the regulator vote and powers the rail
off.  Keep ACTIVE votes from sweet_rpmh_vreg_enable() live; leave one-shot
sweet_rpmh_write() (GPU BCM/SH0) behaviour unchanged.
"""
from pathlib import Path


def repl(path, old, new):
    p = Path(path)
    s = p.read_text()
    n = s.count(old)
    if n != 1:
        raise SystemExit(f"0235: {path}: anchor count={n}: {old[:90]!r}")
    p.write_text(s.replace(old, new, 1))


repl(
    "bsd/dev/sweet_rpmh.c",
    "static bool rh_poisoned;\n",
    "static bool rh_poisoned;\nstatic bool rh_keep_active;\t/* 0235: keep regulator TCS vote live */\n",
)

repl(
    "bsd/dev/sweet_rpmh.c",
    "\tif (!error) {\n\t\terror = rh_send(address, mv);\n\t}\n",
    "\tif (!error) {\n\t\trh_keep_active = true;\n\t\terror = rh_send(address, mv);\n"
    "\t\trh_keep_active = false;\n\t}\n",
)

repl(
    "bsd/dev/sweet_rpmh.c",
    "\t/* Proven completion: clear trigger before mode, then free only our commands. */\n"
    "\tif (!rh_sync(b + RH_CONTROL, RH_AMC_EN) || !rh_sync(b + RH_CONTROL, 0) ||\n"
    "\t    !rh_sync(b + RH_ENABLE, 0) || !rh_sync(b + RH_WAIT, 0)) {\n"
    "\t\treturn EIO;\n"
    "\t}\n",
    "\t/* 0235: an active regulator vote is the programmed TCS payload.  Clearing\n"
    "\t * ENABLE/WAIT withdraws it and powers LDOA14/17 back off (Y761 probe=-21).\n"
    "\t * Keep AMC mode + CMD_ENABLE + WAIT live, IRQ stays masked for our TCS. */\n"
    "\tif (rh_keep_active) {\n"
    "\t\tif (!rh_sync(b + RH_CONTROL, RH_AMC_EN)) {\n"
    "\t\t\treturn EIO;\n"
    "\t\t}\n"
    "\t\trh_write(rh_tcs, RH_IRQ_CLEAR, bit);\n"
    "\t\trh_poisoned = false;\n"
    "\t\tprintf(\"SWEET RPMH: TCS%u ACTIVE vote retained enable=%#x wait=%#x\\n\",\n"
    "\t\t    t, rh_read(rh_tcs, b + RH_ENABLE), rh_read(rh_tcs, b + RH_WAIT));\n"
    "\t\treturn 0;\n"
    "\t}\n"
    "\t/* Proven completion: clear trigger before mode, then free only our commands. */\n"
    "\tif (!rh_sync(b + RH_CONTROL, RH_AMC_EN) || !rh_sync(b + RH_CONTROL, 0) ||\n"
    "\t    !rh_sync(b + RH_ENABLE, 0) || !rh_sync(b + RH_WAIT, 0)) {\n"
    "\t\treturn EIO;\n"
    "\t}\n",
)
print("0235: keep RPMh ACTIVE regulator votes (touch LDOA14/LDOA17) programmed")