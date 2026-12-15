#!/usr/bin/env python3
"""Correlate k22 PATD absolute 4K LBAs with the released HFSX raw image.

su.first_block (GPT userdata start) = 2202632 in 4096-byte units, and
ufs_read_blocks() LBAs are also 4096-byte units. Image byte offset for an
absolute LBA is therefore (lba - FIRST) * 4096.

Prints, for every PATD ring entry captured on video IMG_0944, whether the
published image block is zero, plus a whole-image scan for the real
/sbin/launchd Mach header and the off=600000 tail bytes seen on device.
"""
import sys
import struct

RAW = sys.argv[1] if len(sys.argv) > 1 else "/mnt/img/root.img"
FIRST = 2202632
BS = 4096

# (absolute lba, decimal cnt, w0) oldest -> newest, transcribed from PATD
PATS = [
    (5500591, 4, 0x00000000),
    (5135156, 2, 0x746b0000),
    (5134906, 2, 0x9c6a0000),
    (5501866, 4, 0x00000000),
    (5502034, 4, 0x00010000),
    (5502182, 4, 0x2e706d74),
    (2304339, 2, 0x9a6a0000),
    (2306797, 2, 0x59050000),
    (2306733, 2, 0xb3040000),
    (2307067, 2, 0x1b2f0000),
    (2526045, 2, 0x20260000),
    (2607601, 1, 0x00000000),
    (5500459, 4, 0x00000000),
    (5135990, 2, 0x00000000),
    (5136058, 2, 0x00000000),
    (7297404, 1, 0x00000000),
]

LAUNCHD_MAGIC = bytes.fromhex(
    "cffaedfe0c00000102000080020000001a0000006810000085002000")
# bytes the k19/k21/k22 probes reported at launchd file offset 600000
TAIL600K = bytes.fromhex("793e636f6d2e6170")

f = open(RAW, "rb")
f.seek(0, 2)
size = f.tell()
print(f"image size {size} bytes = {size/BS:.1f} 4K blocks")

f.seek(1024)
vh = f.read(512)
sig, ver, attr = struct.unpack(">HHI", vh[:8])
blksize, nblocks = struct.unpack(">II", vh[40:48])
print(f"HFS sig={sig:04x} ver={ver} attr={attr:08x} "
      f"alloc_blk={blksize} nblocks={nblocks}")

print("\n== PATD LBA -> published image ==")
for lba, cnt, w0 in PATS:
    rel = lba - FIRST
    off = rel * BS
    if off < 0 or off + BS > size:
        print(f"lba {lba} c{cnt} devw0={w0:08x} -> rel {rel} OUT OF IMAGE")
        continue
    f.seek(off)
    b = f.read(min(cnt * BS, 64))
    print(f"lba {lba} rel {rel:>8} off {off/1e9:6.3f}G c{cnt} "
          f"devw0={w0:08x} img_nonzero={int(any(b))} "
          f"img0={b[:16].hex()} ascii={b[:16]!r}")

print("\n== scan launchd Mach header ==")
f.seek(0)
overlap = max(len(LAUNCHD_MAGIC), len(TAIL600K)) - 1
chunk = 64 << 20
base = 0
hits = []
tail_hits = []
prev = b""
while True:
    buf = f.read(chunk)
    if not buf:
        break
    data = prev + buf
    adj = len(prev)
    for needle, sink in ((LAUNCHD_MAGIC, hits), (TAIL600K, tail_hits)):
        i = 0
        while True:
            j = data.find(needle, i)
            if j < 0:
                break
            abspos = base - adj + j
            sink.append(abspos)
            if len(sink) <= 12:
                print(f"  {needle[:4].hex()} hit byte {abspos} "
                      f"4Krel {abspos//BS} absLBA {FIRST + abspos//BS} "
                      f"inblock {abspos%BS}")
            i = j + 1
    prev = data[-overlap:]
    base += len(buf)
print(f"magic hits={len(hits)} tail600k hits={len(tail_hits)}")

if hits:
    h = hits[0]
    print(f"\nfirst launchd start byte {h}, rel4K {h//BS}, "
          f"absLBA {FIRST + h//BS}")
    f.seek(h)
    print("  header:", f.read(32).hex())
    f.seek(h + 600000)
    print("  @600000:", f.read(16).hex(),
          "(device reported 793e636f6d2e6170)")
    # which PATD entry covers the launchd first block / 600000 block?
    for label, pos in (("off0", h), ("off600000", h + 600000)):
        abslba = FIRST + pos // BS
        cover = [p for p in PATS if p[0] <= abslba < p[0] + p[1]]
        print(f"  {label} absLBA {abslba} covered by PATD {cover}")

f.close()
