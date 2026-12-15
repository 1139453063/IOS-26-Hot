#!/usr/bin/env python3
"""0170: keep the last UFS READ bounce results in a ring and dump them from
EXECDIAG via printf.

0169 printed PAT lines through sweet_trace, which after bsd_init only lands in
the persistent trace ring and scrolls off the glass.  The exec-time probes in
kern_exec.c use printf and stay on the panic screen, so record the last few
reads here and let EXECDIAG ask for them.
"""
import pathlib
import sys

# ---- sweet_ufs.c -----------------------------------------------------------
p = pathlib.Path("bsd/dev/sweet_ufs.c")
s = p.read_text()
if "sweet_pat_dump" in s:
    print("0170: ufs part already applied")
else:
    if "PAT_MARK 0xa5a5a5a5u" not in s:
        print("0170: PAT_MARK anchor missing (0169 did not apply?)")
        sys.exit(1)

    old_trace = '''	sweet_trace("SWEET PAT lba %llu cnt %u left %u/1024 %08x %08x %08x %08x"
	    " ph %08x %08x\\n", lba, count, left, b[0], b[1], b[2], b[3],
	    ml_phys_read_64((addr64_t)(su.dma_pa + DMA_BOUNCE)),
	    ml_phys_read_64((addr64_t)(su.dma_pa + DMA_BOUNCE + 4)));
}'''
    if s.count(old_trace) != 1:
        print(f"0170: check() anchor count={s.count(old_trace)}")
        sys.exit(1)

    new_trace = '''	{
		struct pat_ent *e = &sweet_pat_ring[sweet_pat_idx % PAT_RING];
		e->lba = lba;
		e->cnt = count;
		e->left = left;
		e->w0 = b[0]; e->w1 = b[1]; e->w2 = b[2]; e->w3 = b[3];
		e->p0 = ml_phys_read_64((addr64_t)(su.dma_pa + DMA_BOUNCE));
		e->p1 = ml_phys_read_64((addr64_t)(su.dma_pa + DMA_BOUNCE + 4));
		sweet_pat_idx++;
	}
}

void
sweet_pat_dump(void)
{
	uint32_t n = sweet_pat_idx < PAT_RING ? sweet_pat_idx : PAT_RING;
	uint32_t start = sweet_pat_idx < PAT_RING ? 0 : sweet_pat_idx;
	uint32_t i;

	printf("PATD: first_block=%llu secsize=%u dma_pa=%llx\\n",
	    (unsigned long long)su.first_block, su.secsize,
	    (unsigned long long)su.dma_pa);
	printf("PATD: last %u ufs reads (abs lba cnt left w0..w3 phys)\\n", n);
	for (i = 0; i < n; i++) {
		const struct pat_ent *e =
		    &sweet_pat_ring[(start + i) % PAT_RING];
		printf("PATD %llu c%u L%u %08x %08x %08x %08x p%08x %08x\\n",
		    (unsigned long long)e->lba, e->cnt, e->left,
		    e->w0, e->w1, e->w2, e->w3, e->p0, e->p1);
	}
}'''

    s = s.replace(old_trace, new_trace, 1)

    anchor = "#define PAT_MARK 0xa5a5a5a5u\n"
    ring = anchor + '''
#define PAT_RING 16u
struct pat_ent {
	uint64_t lba;
	uint32_t cnt, left;
	uint32_t w0, w1, w2, w3;
	uint32_t p0, p1;
};
static struct pat_ent sweet_pat_ring[PAT_RING];
static uint32_t sweet_pat_idx;
'''
    if s.count(anchor) != 1:
        print("0170: PAT define anchor not unique")
        sys.exit(1)
    s = s.replace(anchor, ring, 1)

    p.write_text(s)
    print("0170: sweet_ufs ring + dump staged")

# ---- kern_exec.c -----------------------------------------------------------
k = pathlib.Path("bsd/kern/kern_exec.c")
t = k.read_text()
if "sweet_pat_dump();" in t:
    print("0170: exec part already applied")
else:
    anchor = '''		for (_di = 0; _di < 16; _di++) {
			printf(" %02x", ((unsigned char *)imgp->ip_vdata)[_di]);
		}
		printf("\\n");
	}
'''
    if t.count(anchor) != 1:
        print(f"0170: EXECDIAG anchor count={t.count(anchor)}")
        sys.exit(1)
    repl = anchor + '''
	{
		extern void sweet_pat_dump(void);
		sweet_pat_dump();
	}
'''
    t = t.replace(anchor, repl, 1)
    k.write_text(t)
    print("0170: EXECDIAG dump call staged")
