#!/usr/bin/env python3
"""0234: move NEX3 input to board-level package (board.dts/soc.dtsi -> board.c/input.c).

Board data lives in xnu/board/sweet/{board.dts,soc.dtsi}; the generated
board_data.h and the board init table are compiled into the kernel.  The
legacy bsd/dev/sweet_nex3.c path and its ufsaux call are replaced by
sweet_board_init().
"""
import os, shutil, subprocess, sys
from pathlib import Path

repo = Path(os.environ.get("GITHUB_WORKSPACE", ""))
if not (repo / "xnu/board/sweet/board.dts").exists():
    # fallback for local runs from the xnu source dir
    here = Path.cwd().resolve()
    for p in [here] + list(here.parents):
        if (p / "xnu/board/sweet/board.dts").exists():
            repo = p; break
assert (repo / "xnu/board/sweet/board.dts").exists(), f"board package not found (GITHUB_WORKSPACE={os.environ.get('GITHUB_WORKSPACE')})"

dst = Path("bsd/dev/board/sweet")
dst.mkdir(parents=True, exist_ok=True)
for name in ("board.h", "board.c", "input.c", "display.c"):
    shutil.copyfile(repo / "xnu/board/sweet" / name, dst / name)

subprocess.check_call([sys.executable, str(repo / "xnu/board/sweet/gen_board.py"),
                       str(repo / "xnu/board/sweet/soc.dtsi"),
                       str(repo / "xnu/board/sweet/board.dts"),
                       str(dst / "board_data_gen.h")])
# board.c includes board_data_gen.h
bc = (dst / "board.c").read_text()
if '#include "board_data_gen.h"' not in bc:
    bc = bc.replace('#include "board.h"\n', '#include "board.h"\n#include "board_data_gen.h"\n', 1)
    (dst / "board.c").write_text(bc)

# conf/files: swap legacy sweet_nex3.c for the board package
cf = Path("bsd/conf/files")
s = cf.read_text()
old = "bsd/dev/sweet_nex3.c\t\t\tstandard\n"
assert old in s, "sweet_nex3.c entry missing from bsd/conf/files"
new = ("bsd/dev/board/sweet/board.c\t\tstandard\n"
       "bsd/dev/board/sweet/input.c\t\tstandard\n"
       "bsd/dev/board/sweet/display.c\t\tstandard\n")
if "bsd/dev/board/sweet/board.c" not in s:
    s = s.replace(old, new, 1)
    cf.write_text(s)
old_src = Path("bsd/dev/sweet_nex3.c")
if old_src.exists():
    old_src.unlink()

# sweet_ufs.c: call the board init table instead of the driver directly
ufs = Path("bsd/dev/sweet_ufs.c")
u = ufs.read_text()
u = u.replace("extern void sweet_nex3_init(void);", "extern void sweet_board_init(void);")
u = u.replace('SWEET_STEP("nex3input", sweet_nex3_init());', 'SWEET_STEP("board", sweet_board_init());')
u = u.replace("sweet_nex3_init();", "sweet_board_init();")
ufs.write_text(u)
print("0234: board package staged at bsd/dev/board/sweet, sweet_ufs calls sweet_board_init()")
