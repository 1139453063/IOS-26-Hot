#!/usr/bin/env python3
"""0247: stage544 proved the fault diagnostics and showed CP init still timing out after reset.

D:\\iOS\\k544_load.log:
  fault[0] fsr 2 far 254280 syn 10002 mapped=0
  fault[1] fsr 2 far 1000254280 syn 10003 mapped=1
  fault[2..5] fsr 2 far 1027683380/3fc0 syn 10003 mapped=0
  recover: bus halt acks rbbm 1 gbif 3
  ring me_init: rptr 0 wptr 9 status 800005 int 0 hwfault 0 cp_status1 81000006 TIMEOUT
  recover: soft reset + CP init -> -1 (rptr 0 rbbm 800005 cp_status1 81000006)

ios-hyper's step_core_start() sleeps 20 ms after CP_SQE_CNTL=1 before ringing ME_INIT and
logs RBBM_STATUS/CP_HW_FAULT/CP_INTERRUPT_STATUS/CP_PROTECT_STATUS plus GMU power status.
Add the same delay and full diagnostics, and if the GMU SPTPRAC_PWR_CLK_STATUS says GX lost
power/clock (bits 6/7) after reset, re-request GX power via gmu_hfi() and retry CP init.
"""
from pathlib import Path


def rep(path, old, new, count=1):
    p = Path(path)
    s = p.read_text()
    n = s.count(old)
    if n != count:
        raise SystemExit(f"0247: {path}: anchor count={n} != {count}: {old[:100]!r}")
    p.write_text(s.replace(old, new, count))


# 1) 20 ms settle after CP_SQE_CNTL=1 (as ios-hyper step_core_start) + status log for boot & recovery
rep(
    "bsd/dev/sweet_a6xx.c",
    "\twr32(GREG(CP_SQE_CNTL), 1);\n\n\tuint32_t me_init[] =",
    "\twr32(GREG(CP_SQE_CNTL), 1);\n"
    "\ta6_delay_ms(20);\n"
    "\ta6_log(\"cp_init: resume=%d after 20ms: status %x int %x hwfault %x prot %x rptr %x sqe_cntl %x gmu_pwr %x gmu_busy %x cx %d gx %d\\n\",\n"
    "\t    resume, rd32(GREG(RBBM_STATUS)), rd32(GREG(0x823)), rd32(GREG(CP_HW_FAULT)), rd32(GREG(0x824)),\n"
    "\t    rd32(GREG(CP_RB_RPTR)), rd32(GREG(CP_SQE_CNTL)), rd32(GMU_REG(0x1f8d0)),\n"
    "\t    rd32(GMU_REG(0x23b0c)), a6_cx_up(), a6_gx_up());\n\n"
    "\tuint32_t me_init[] =",
)

# 2) pre-reset state
rep(
    "bsd/dev/sweet_a6xx.c",
    "\tint wait;\n"
    "\t(void)a6_clear_fault(g);\n"
    "\t/* Hold the SQE, keep GMU powering the core, then halt both halves of the bus. */\n",
    "\tint wait;\n"
    "\t(void)a6_clear_fault(g);\n"
    "\ta6_log(\"recover: pre status %x int %x rptr %x wptr %x sqe_cntl %x instr %x rb_base %x rb_cntl %x gmu_pwr %x gmu_busy %x fence %x\\n\",\n"
    "\t    rd32(GREG(RBBM_STATUS)), rd32(GREG(RBBM_INT_STATUS)), rd32(GREG(CP_RB_RPTR)), g->wptr,\n"
    "\t    rd32(GREG(CP_SQE_CNTL)), rd32(GREG(CP_SQE_INSTR_BASE)), rd32(GREG(CP_RB_BASE)),\n"
    "\t    rd32(GREG(CP_RB_CNTL)), rd32(GMU_REG(0x1f8d0)), rd32(GMU_REG(0x23b0c)), rd32(GMU_REG(0x23b13)));\n"
    "\t/* Hold the SQE, keep GMU powering the core, then halt both halves of the bus. */\n",
)

# 3) post-reset state
rep(
    "bsd/dev/sweet_a6xx.c",
    "\twr32(GREG(RBBM_INT_CLEAR_CMD), rd32(GREG(RBBM_INT_STATUS)));\n"
    "\ta6_recovering = 1;\n",
    "\twr32(GREG(RBBM_INT_CLEAR_CMD), rd32(GREG(RBBM_INT_STATUS)));\n"
    "\ta6_log(\"recover: post_reset status %x sqe_cntl %x rptr %x gmu_pwr %x gmu_busy %x fence_status %x fence_ctrl %x\\n\",\n"
    "\t    rd32(GREG(RBBM_STATUS)), rd32(GREG(CP_SQE_CNTL)), rd32(GREG(CP_RB_RPTR)),\n"
    "\t    rd32(GMU_REG(0x1f8d0)), rd32(GMU_REG(0x23b0c)), rd32(GMU_REG(0x23b13)), rd32(GMU_REG(0x23b10)));\n"
    "\ta6_recovering = 1;\n",
)

# 4) final log with GMU power state, plus re-request GX power via HFI if GMU says it was lost
rep(
    "bsd/dev/sweet_a6xx.c",
    "\ta6_recovering = 0;\n"
    "\twr32(GMU_REG(GMU_PWR_COL_KEEPALIVE), 0);\n"
    "\ta6_log(\"recover: soft reset + CP init -> %d (rptr %x rbbm %x cp_status1 %x)\\n\", rc,\n"
    "\t    rd32(GREG(CP_RB_RPTR)), rd32(GREG(RBBM_STATUS)), rd32(GREG(CP_STATUS_1)));\n"
    "\treturn rc;\n",
    "\ta6_recovering = 0;\n"
    "\ta6_log(\"recover: soft reset + CP init -> %d (rptr %x rbbm %x cp_status1 %x gmu_pwr %x gmu_busy %x cx %d gx %d)\\n\", rc,\n"
    "\t    rd32(GREG(CP_RB_RPTR)), rd32(GREG(RBBM_STATUS)), rd32(GREG(CP_STATUS_1)),\n"
    "\t    rd32(GMU_REG(0x1f8d0)), rd32(GMU_REG(0x23b0c)), a6_cx_up(), a6_gx_up());\n"
    "\tif (rc && (rd32(GMU_REG(0x1f8d0)) & 0xc0u)) {\n"
    "\t\ta6_log(\"recover: GX power/clk lost (gmu_pwr %x); re-requesting via HFI\\n\", rd32(GMU_REG(0x1f8d0)));\n"
    "\t\t(void)gmu_hfi(g);\n"
    "\t\ta6_log(\"recover: after HFI gmu_pwr %x gmu_busy %x cx %d gx %d\\n\", rd32(GMU_REG(0x1f8d0)),\n"
    "\t\t    rd32(GMU_REG(0x23b0c)), a6_cx_up(), a6_gx_up());\n"
    "\t\ta6_recovering = 1;\n"
    "\t\trc = gpu_cp_init(g, true);\n"
    "\t\ta6_recovering = 0;\n"
    "\t\ta6_log(\"recover: second CP init -> %d (rptr %x rbbm %x cp_status1 %x gmu_pwr %x)\\n\", rc,\n"
    "\t\t    rd32(GREG(CP_RB_RPTR)), rd32(GREG(RBBM_STATUS)), rd32(GREG(CP_STATUS_1)), rd32(GMU_REG(0x1f8d0)));\n"
    "\t}\n"
    "\twr32(GMU_REG(GMU_PWR_COL_KEEPALIVE), 0);\n"
    "\treturn rc;\n",
)
print("0247: 20ms CP settle delay + post-reset diagnostics + GX power re-request on recovery")
