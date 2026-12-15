#!/usr/bin/env python3
"""0171: deterministic raw-UFS read check at EXECDIAG time.

k22 PATD showed HFS-driven reads of launchd/code/plist LBAs returning zero
while neighboring metadata LBAs matched the published image byte-for-byte.
This hook bypasses HFS: sweet_rawcheck_dump() issues one-block UFS reads at
absolute 4K LBAs whose expected first 16 bytes were taken from the released
rootfs, and prints RAWCHK PASS/DIFF from the same bounce/physical path.

PASS  -> storage contains the bytes; the zero reads come from HFS block
         mapping / extent logic (wrong LBA requested).
DIFF  -> the LBA really reads as zero/other below HFS: flash content,
         userdata reflash, or UFS data path for those regions.
"""
import pathlib
import sys

ROWS = [
    # launchd Mach header start (file off 0), absLBA 5500443
    (5500443, "cffaedfe0c0000010200008002000000"),
    # launchd __text-ish code at file off 0x10000, absLBA 5500459
    (5500459, "10f200911f2003d56803009008211291"),
    # another Mach-O (MH_DYLIB) block seen zero on device, absLBA 5501866
    (5501866, "cffaedfe0c0000010200008007000000"),
    # XML plist first block, absLBA 7297404
    (7297404, "3c3f786d6c2076657273696f6e3d2231"),
    # XML plist first block, absLBA 2607601
    (2607601, "3c3f786d6c2076657273696f6e3d2231"),
    # HFS catalog dir block known good on device, absLBA 5502182 ("tmp.69")
    (5502182, "746d702e3639005f5f5f626c6f636b5f"),
    # HFS B-tree leaf known good on device, absLBA 5135156
    (5135156, "00006b7400006a9d0002006000000006"),
    # genuinely zero image block near launchd tail, absLBA 5500591
    (5500591, "00000000000000000000000000000000"),
]

p = pathlib.Path("bsd/dev/sweet_ufs.c")
s = p.read_text()
if "sweet_rawcheck_dump" in s:
    print("0171: ufs part already applied")
else:
    init = []
    for lba, hx in ROWS:
        bs = ",".join("0x" + hx[i:i + 2] for i in range(0, 32, 2))
        init.append(f"\t{{{lba}ULL, {{{bs}}}}},")
    rows_c = "\n".join(init)
    func = f'''

/* 0171: fixed-LBA raw read verification, dumped from EXECDIAG. */
void
sweet_rawcheck_dump(void)
{{
	struct rc {{ uint64_t lba; uint8_t e[16]; }};
	static const struct rc rows[] = {{
{rows_c}
	}};
	unsigned i, j;

	printf("RAWCHK: begin first_block=%llu\\n",
	    (unsigned long long)su.first_block);
	lck_mtx_lock(&sweet_ufs_lock);
	for (i = 0; i < sizeof(rows) / sizeof(rows[0]); i++) {{
		int e = ufs_read_blocks(rows[i].lba, 1);
		const uint8_t *b = (const uint8_t *)(su.dma + DMA_BOUNCE);
		uint32_t w0, w1, w2, w3;
		int ok = (e == 0);
		for (j = 0; j < 16; j++) {{
			if (b[j] != rows[i].e[j]) {{
				ok = 0;
			}}
		}}
		memcpy(&w0, b + 0, 4);
		memcpy(&w1, b + 4, 4);
		memcpy(&w2, b + 8, 4);
		memcpy(&w3, b + 12, 4);
		printf("RAWCHK %llu e=%d %08x %08x %08x %08x %s\\n",
		    (unsigned long long)rows[i].lba, e,
		    w0, w1, w2, w3, ok ? "PASS" : "DIFF");
	}}
	lck_mtx_unlock(&sweet_ufs_lock);
}}
'''
    s = s.rstrip() + "\n" + func
    p.write_text(s)
    print("0171: sweet_rawcheck_dump appended")

k = pathlib.Path("bsd/kern/kern_exec.c")
t = k.read_text()
if "sweet_rawcheck_dump();" in t:
    print("0171: exec part already applied")
else:
    anchor = "\t\tsweet_pat_dump();\n"
    if t.count(anchor) != 1:
        print(f"0171: sweet_pat_dump call anchor count={t.count(anchor)}")
        sys.exit(1)
    repl = anchor + (
        "\t\t{ extern void sweet_rawcheck_dump(void);"
        " sweet_rawcheck_dump(); }\n"
    )
    t = t.replace(anchor, repl, 1)
    k.write_text(t)
    print("0171: EXECDIAG rawcheck call staged")
