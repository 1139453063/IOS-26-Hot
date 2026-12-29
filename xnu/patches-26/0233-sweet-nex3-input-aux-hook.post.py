#!/usr/bin/env python3
"""0233: run sweet_nex3_init() in the normal ufsaux=1 path.

0182 added the NEX3 (Y761 touch + PM8150/TLMM keys) bring-up only inside the
`if (!aux) { ... return 0; }` block.  Current boot-args use ufsaux=1 (GPU,
USB, cpufreq, ...), so sweet_nex3_init() was never called and the board fell
back to the old RMX1931/SWEET input drivers (RMX I2C init times out, no touch).
Gate on nex3input=1: call sweet_nex3_init() and skip the legacy input probes
they conflict with the Y761 on GPIO54/55/56/122.
"""
from pathlib import Path

p = Path("bsd/dev/sweet_ufs.c")
s = p.read_text()
if "0233 sweet nex3 input in aux path" in s:
    print("0233: sweet_ufs.c already applied")
else:
    old = '''\tSWEET_STEP("keys", sweet_keys_init());
\tSWEET_STEP("touch", sweet_touch_init());
\tSWEET_STEP("fts", sweet_fts_init());
\tSWEET_STEP("rmx1931_touch", rmx1931_touch_init());
'''
    new = '''\t/* 0233 sweet nex3 input in aux path: Y761 touch + NEX3 keys replace legacy inputs */
\tuint32_t nex3 = 0;
\tbool nex3_on = PE_parse_boot_argn("nex3input", &nex3, sizeof(nex3)) && nex3;
\tif (nex3_on) {
\t\textern void sweet_nex3_init(void);
\t\tSWEET_STEP("nex3input", sweet_nex3_init());
\t} else {
\t\tSWEET_STEP("keys", sweet_keys_init());
\t\tSWEET_STEP("touch", sweet_touch_init());
\t\tSWEET_STEP("fts", sweet_fts_init());
\t\tSWEET_STEP("rmx1931_touch", rmx1931_touch_init());
\t}
'''
    assert s.count(old) == 1, s.count(old)
    s = s.replace(old, new, 1)
    p.write_text(s)
    print("0233: sweet_ufs.c patched")
