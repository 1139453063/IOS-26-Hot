#!/usr/bin/env python3
"""0244: make GPU recovery survive an SMMU fault, plus mapped-state fault logs.

Log evidence (D:\\iOS\\k543_tail2.log):
  [306.922] SWEET GPU: v2 fence wait: GPU hang or fault (fence 2101, done 2100,
            smmu fsr 2 far 201400 fsynr0 10002): reset
  [306.922] ... clearing smmu cb1 fault: fsr 2 far 102598c000 fsynr0 10003
  [309.663] SWEET GPU: ring me_init: rptr 9 wptr 9 status c20001 ... TIMEOUT
  [309.663] SWEET GPU: recover: soft reset + CP init -> -1
  [309.663] SWEET GPU: v2 fence wait: GPU not recovered
  [309.688] ArcturusEngine[backboardd]: ... No space left on device (every request refused)

The fault itself left the GPU wedged in RBBM_STATUS bit 23; a bare GX soft reset did not
clear the GMU AHB fence or stop the bus first, so CP never took ME_INIT again.  ios-hyper's
hakios_gpu_recover() shows the missing sequence: CP halt, GBIF/RBBM bus halt with ACK,
clear GMU AHB fence, line ring WPTR up with RPTR, then reset and re-init.  Do that, and
fall back to a full zap load if the TrustZone resume call is refused.  Also log every queued
SMMU fault and whether its IOVA is still present in the GPU page tables, so the next fault
says whether it is a freed/unmapped BO or a bad/truncated address.
"""
from pathlib import Path


def rep(path, old, new, count=1):
    p = Path(path)
    s = p.read_text()
    n = s.count(old)
    if n != count:
        raise SystemExit(f"0244: {path}: anchor count={n} != {count}: {old[:100]!r}")
    p.write_text(s.replace(old, new, count))


# --- header: a6_iova_mapped() for fault diagnostics ---
rep(
    "bsd/dev/sweet_a6xx.h",
    "int a6_clear_fault(const struct a6_gpu *g);\t/* 1 if an SMMU fault was cleared */\n"
    "uint32_t a6_fault_status(const struct a6_gpu *g, uint64_t *far, uint32_t *fsynr0);\n",
    "int a6_clear_fault(const struct a6_gpu *g);\t/* 1 if an SMMU fault was cleared */\n"
    "int a6_iova_mapped(const struct a6_gpu *g, uint64_t iova);\t/* 1 if the GPU page tables map iova */\n"
    "uint32_t a6_fault_status(const struct a6_gpu *g, uint64_t *far, uint32_t *fsynr0);\n",
)

# --- recovery-in-progress flag visible to a6_ring ---
rep(
    "bsd/dev/sweet_a6xx.c",
    "int a6_ring(struct a6_gpu *g, const uint32_t *dw, uint32_t n, const char *what, unsigned timeout_ms)\n",
    "static int a6_recovering;\n\n"
    "int a6_ring(struct a6_gpu *g, const uint32_t *dw, uint32_t n, const char *what, unsigned timeout_ms)\n",
)

# --- a6_ring: during recovery accept an init packet whose ring pointer was consumed even if
#     RBBM_STATUS bit 23 stays set (the condition that timed out me_init in stage543) ---
rep(
    "bsd/dev/sweet_a6xx.c",
    "\tbool ok = i < timeout_ms * 50 + 8;\n"
    "\tif (what || !ok)\n"
    "\t\ta6_log(\"ring %s: rptr %x wptr %x status %x int %x hwfault %x cp_status1 %x %s\\n\",",
    "\tbool ok = i < timeout_ms * 50 + 8;\n"
    "\tif (!ok && what != NULL && a6_recovering && rd32(GREG(CP_RB_RPTR)) == g->wptr &&\n"
    "\t    !(rd32(GREG(CP_HW_FAULT)) & 0xffffu)) {\n"
    "\t\ta6_log(\"ring %s: rptr %x reached wptr, status %x still busy; accepting during recovery\\n\",\n"
    "\t\t    what, rd32(GREG(CP_RB_RPTR)), rd32(GREG(RBBM_STATUS)));\n"
    "\t\tok = true;\n"
    "\t}\n"
    "\tif (what || !ok)\n"
    "\t\ta6_log(\"ring %s: rptr %x wptr %x status %x int %x hwfault %x cp_status1 %x %s\\n\",",
)

# --- page-table mapping check ---
rep(
    "bsd/dev/sweet_a6xx.c",
    "void a6_unmap_high(struct a6_gpu *g)\n",
    "int a6_iova_mapped(const struct a6_gpu *g, uint64_t iova)\n"
    "{\n"
    "\tif (!g || g->pt_next == 0) {\n"
    "\t\treturn 0;\n"
    "\t}\n"
    "\tuint64_t table = a6_pool_pa(g, A6_OFF_GT_L1), e = 0;\n"
    "\tfor (unsigned level = 0; level < 2; level++) {\n"
    "\t\tunsigned idx = level == 0 ? (unsigned)((iova >> 30) & 0x1ff) : (unsigned)((iova >> 21) & 0x1ff);\n"
    "\t\te = 0;\n"
    "\t\ta6_read(table + 8ull * idx, &e, 8);\n"
    "\t\tif (!(e & 1)) {\n"
    "\t\t\treturn 0;\n"
    "\t\t}\n"
    "\t\tif ((e & 3) == 1) {\n"
    "\t\t\treturn 1;\t/* block */\n"
    "\t\t}\n"
    "\t\ttable = e & 0xfffffff000ull;\n"
    "\t}\n"
    "\te = 0;\n"
    "\ta6_read(table + 8ull * ((iova >> 12) & 0x1ff), &e, 8);\n"
    "\treturn (e & 1) ? 1 : 0;\n"
    "}\n\n"
    "void a6_unmap_high(struct a6_gpu *g)\n",
)

# --- gpu_cp_init: write WPTR reset and try zap load if resume is refused ---
rep(
    "bsd/dev/sweet_a6xx.c",
    "\tg->wptr = 0;\n"
    "\twr32(GREG(CP_SQE_CNTL), 1);\n",
    "\t{\n"
    "\t\t/* Keep the ring aligned with CP's RPTR after a reset: a stale RPTR from before the\n"
    "\t\t * hang otherwise makes the first ME_INIT look already consumed. */\n"
    "\t\tuint32_t rp = resume ? (rd32(GREG(CP_RB_RPTR)) % A6_RING_DW) : 0;\n"
    "\t\tg->wptr = rp;\n"
    "\t\twr32(GREG(CP_RB_WPTR), rp);\n"
    "\t}\n"
    "\twr32(GREG(CP_SQE_CNTL), 1);\n",
)
rep(
    "bsd/dev/sweet_a6xx.c",
    "\tif (resume ? zap_resume() : zap_load(g))\n"
    "\t\treturn -1;\n",
    "\tif (resume) {\n"
    "\t\tif (zap_resume()) {\n"
    "\t\t\ta6_log(\"recover: zap resume failed; trying a full zap load\\n\");\n"
    "\t\t\tif (zap_load(g))\n"
    "\t\t\t\treturn -1;\n"
    "\t\t}\n"
    "\t} else if (zap_load(g)) {\n"
    "\t\treturn -1;\n"
    "\t}\n",
)

# --- a6_recover: full ios-hyper-style halt + GMU fence clear + ring align + reset ---
old_rec = '''/* After a hang or fault: soft reset of the GPU core, then the CP up again (page tables and SMMU banks kept). */
int a6_recover(struct a6_gpu *g)
{
	(void)a6_clear_fault(g);
	wr32(GREG(0x43), 1);			/* RBBM_SW_RESET_CMD */
	(void)rd32(GREG(0x43));
	a6_delay_us(100);
	wr32(GREG(0x43), 0);
	a6_delay_ms(1);
	(void)a6_clear_fault(g);
	int rc = gpu_cp_init(g, true);
	a6_log("recover: soft reset + CP init -> %d\\n", rc);
	return rc;
}
'''
new_rec = '''/*
 * After a hang or fault: halt the core's bus and clear the GMU AHB fence before the GX reset,
 * or writes to CP are dropped and ME_INIT never runs again (ios-hyper hakios_gpu_recover()).
 */
#define RBBM_SW_RESET_CMD	0x43
#define RBBM_INT_CLEAR_CMD	0x37
#define RBBM_GBIF_HALT		0x16
#define RBBM_GBIF_HALT_ACK	0x17
#define GBIF_HALT		0x3c45
#define GBIF_HALT_ACK		0x3c46
#define GMU_AO_AHB_FENCE_CTRL	0x23b10
#define GMU_AHB_FENCE_STATUS_CLR 0x23b14
#define GMU_PWR_COL_KEEPALIVE	0x1f8c3

int a6_recover(struct a6_gpu *g)
{
	int wait;
	(void)a6_clear_fault(g);
	/* Hold the SQE, keep GMU powering the core, then halt both halves of the bus. */
	wr32(GREG(CP_SQE_CNTL), 3);
	wr32(GMU_REG(GMU_PWR_COL_KEEPALIVE), 1);
	wr32(GREG(RBBM_GBIF_HALT), 1);
	for (wait = 0; wait < 10000 && !(rd32(GREG(RBBM_GBIF_HALT_ACK)) & 1u); wait++)
		a6_delay_us(10);
	wr32(GREG(GBIF_HALT), 1);
	for (wait = 0; wait < 10000 && !(rd32(GREG(GBIF_HALT_ACK)) & 1u); wait++)
		a6_delay_us(10);
	wr32(GREG(GBIF_HALT), 2);
	for (wait = 0; wait < 10000 && !(rd32(GREG(GBIF_HALT_ACK)) & 2u); wait++)
		a6_delay_us(10);
	a6_log("recover: bus halt acks rbbm %x gbif %x\\n",
	    rd32(GREG(RBBM_GBIF_HALT_ACK)), rd32(GREG(GBIF_HALT_ACK)));
	wr32(GREG(RBBM_SW_RESET_CMD), 1);
	(void)rd32(GREG(RBBM_SW_RESET_CMD));
	a6_delay_us(101);
	wr32(GREG(RBBM_SW_RESET_CMD), 0);
	(void)rd32(GREG(RBBM_SW_RESET_CMD));
	a6_delay_us(1);
	/* A fence left dropping register writes is the usual reason CP init times out after reset. */
	wr32(GMU_REG(GMU_AHB_FENCE_STATUS_CLR), 7);
	wr32(GMU_REG(GMU_AO_AHB_FENCE_CTRL), 0);
	uint32_t rp = rd32(GREG(CP_RB_RPTR)) % A6_RING_DW;
	g->wptr = rp;
	wr32(GREG(CP_RB_WPTR), rp);
	wr32(GREG(RBBM_INT_CLEAR_CMD), rd32(GREG(RBBM_INT_STATUS)));
	a6_recovering = 1;
	int rc = gpu_cp_init(g, true);
	a6_recovering = 0;
	wr32(GMU_REG(GMU_PWR_COL_KEEPALIVE), 0);
	a6_log("recover: soft reset + CP init -> %d (rptr %x rbbm %x cp_status1 %x)\\n", rc,
	    rd32(GREG(CP_RB_RPTR)), rd32(GREG(RBBM_STATUS)), rd32(GREG(CP_STATUS_1)));
	return rc;
}
'''
rep("bsd/dev/sweet_a6xx.c", old_rec, new_rec)

# --- sweet_gpu.c: dump all queued faults + mapped state before reset ---
old_fault = '''	uint64_t far;
	uint32_t syn, fsr = a6_fault_status(&gpu, &far, &syn), done = a6_fence_read(&gpu);
	a6_log("%s: GPU hang or fault (fence %u, done %u, smmu fsr %x far %llx fsynr0 %x): reset\\n",
	    why, gpu.fence, done, fsr, far, syn);
'''
new_fault = '''	uint64_t far = 0;
	uint32_t syn = 0, fsr = a6_fault_status(&gpu, &far, &syn), done = a6_fence_read(&gpu);
	a6_log("%s: GPU hang or fault (fence %u, done %u, smmu fsr %x far %llx fsynr0 %x): reset\\n",
	    why, gpu.fence, done, fsr, far, syn);
	for (int fi = 0; fi < 6; fi++) {
		uint64_t ffar = 0;
		uint32_t fsyn = 0, ffsr = a6_fault_status(&gpu, &ffar, &fsyn);
		if (!ffsr) {
			break;
		}
		a6_log("%s: fault[%d] fsr %x far %llx syn %x mapped=%d pt_next=%u\\n",
		    why, fi, ffsr, (unsigned long long)ffar, fsyn, a6_iova_mapped(&gpu, ffar), gpu.pt_next);
		(void)a6_clear_fault(&gpu);
	}
'''
rep("bsd/dev/sweet_gpu.c", old_fault, new_fault)
print("0244: GPU recovery sequence + fault mapping diagnostics applied")