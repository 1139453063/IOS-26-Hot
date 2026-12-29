#!/usr/bin/env python3
"""0228: run arm64e ABI v2 extension instructions in the EL0 asm fast path.

27.3.1 userland (arm64e_x1 / ABI v2) emits FEAT_PAuth_LR (paciasppc/pacibsppc,
autiasppc, retaasppc...), FEAT_CPA (ADDPT/SUBPT) and FEAT_CSSC (SMAX/SMIN/UMAX/
UMIN, ABS/CNT/CTZ) on almost every function prologue/epilogue.  Cortex-A76 has
none of them, so every one traps to EL1: patch 0192 emulates them in C
(sweet_emulate_user_arm64_ext) at microseconds per trap, which is what makes
the whole iOS userland 1-2 orders of magnitude slower (LaunchServices cold
rebuild 25-40 min, lsfix 41 min, 29 IOPS UFS readback etc.).

0138's locore.s EL0 fast path already handles classic PAC in assembly (~35
cycles).  This hook appends the ABI v2 instructions to the same classifier and
adds handlers that mirror sweet_emulate_user_arm64_ext() bit-for-bit:

  paciasppc/pacibsppc/pacnbiasppc/pacnbibsppc -> LR = strip(LR); pc += 4
  autiasppc/autibsppc <label>                 -> LR = strip(LR); pc += 4
  autiasppcr/autibsppcr                       -> LR = strip(LR); pc += 4
  retaasppc/retabsppc / retaasppcr/retabsppcr -> pc = strip(LR)
  tchangef/tchangeb                           -> NOP; pc += 4
  ADDPT/SUBPT                                 -> tagged add/sub (rn/rd can be SP)
  SMAX/SMIN/UMAX/UMIN reg+imm                 -> 32/64-bit, signed/unsigned
  ABS/CNT/CTZ                                 -> 32/64-bit

MADDPT/MSUBPT (13k static hits, cold) and MRS/MSR stay on the C path.
"""
import pathlib
import sys

p = pathlib.Path("osfmk/arm64/locore.s")
if not p.exists():
    print("0228: missing", p)
    sys.exit(1)
s = p.read_text()
if "Lsweet_fast_pac_lr_v2" in s:
    print("0228: already patched")
    sys.exit(0)

anchor1 = "\tb.eq\tLsweet_fast_xpac\n\tb\t\tLsweet_fast_slow\n"
if s.count(anchor1) != 1:
    print("0228: classification anchor count:", s.count(anchor1))
    sys.exit(1)

CHAIN = r"""	// ---- ABI v2 (arm64e_x1) extensions (patch 0228) ----
	// 5. paciasppc/pacibsppc/pacnbiasppc/pacnbibsppc: dac1{a3,a7,83,87}fe
	movz	w8, #0xdbff
	movk	w8, #0xffff, lsl #16
	and		w9, w4, w8
	movz	w8, #0x83fe
	movk	w8, #0xdac1, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_pac_lr_v2

	// 6. autiasppc/autibsppc <label>: (w4 & 0xff80001f) == 0xf380001f, bits[22:21] <= 1
	movz	w8, #0x001f
	movk	w8, #0xff80, lsl #16
	and		w9, w4, w8
	movz	w8, #0x001f
	movk	w8, #0xf380, lsl #16
	cmp		w9, w8
	b.ne	Lsweet_v2_chk_autcr
	tbnz	w4, #22, Lsweet_v2_chk_autcr
	b		Lsweet_fast_pac_lr_v2
Lsweet_v2_chk_autcr:
	// 7. autiasppcr/autibsppcr: (w4 & 0xfffffc1f) == 0xdac1901e / 0xdac1941e
	movz	w8, #0xfc1f
	movk	w8, #0xffff, lsl #16
	and		w9, w4, w8
	movz	w8, #0x901e
	movk	w8, #0xdac1, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_pac_lr_v2
	movz	w8, #0x941e
	movk	w8, #0xdac1, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_pac_lr_v2

	// 8. retaasppc/retabsppc: (w4 & 0xff00001f) == 0x5500001f, bits[23:21] <= 1
	movz	w8, #0x001f
	movk	w8, #0xff00, lsl #16
	and		w9, w4, w8
	movz	w8, #0x001f
	movk	w8, #0x5500, lsl #16
	cmp		w9, w8
	b.ne	Lsweet_v2_chk_retcr
	ubfx	w9, w4, #21, #3
	cmp		w9, #1
	b.hi	Lsweet_v2_chk_retcr
	b		Lsweet_fast_reta_v2
Lsweet_v2_chk_retcr:
	// 9. retaasppcr/retabsppcr: (w4 & 0xffffffe0) == 0xd65f0be0 / 0xd65f0fe0
	movz	w8, #0xffe0
	movk	w8, #0xffff, lsl #16
	and		w9, w4, w8
	movz	w8, #0x0be0
	movk	w8, #0xd65f, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_reta_v2
	movz	w8, #0x0fe0
	movk	w8, #0xd65f, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_reta_v2

	// 10. tchangef/tchangeb (NOP): (w4 & 0xfff80000) == 0xd5900000 / 0xd5800000
	movz	w8, #0x0000
	movk	w8, #0xfff8, lsl #16
	and		w9, w4, w8
	movz	w8, #0x0000
	movk	w8, #0xd590, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_pc4_v2
	movz	w8, #0x0000
	movk	w8, #0xd580, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_pc4_v2

	// 11. FEAT_CPA ADDPT/SUBPT: (w4 & 0xbfe0e000) == 0x9a002000
	movz	w8, #0xe000
	movk	w8, #0xbfe0, lsl #16
	and		w9, w4, w8
	movz	w8, #0x2000
	movk	w8, #0x9a00, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_cpa_addsub

	// 12. FEAT_CSSC SMAX/SMIN/UMAX/UMIN (reg): (w4 & 0x7fe0f000) == 0x1ac06000
	movz	w8, #0xf000
	movk	w8, #0x7fe0, lsl #16
	and		w9, w4, w8
	movz	w8, #0x6000
	movk	w8, #0x1ac0, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_cssc_reg

	// 13. FEAT_CSSC SMAX/SMIN/UMAX/UMIN (imm): (w4 & 0x7ff00000) == 0x11c00000
	movz	w8, #0x0000
	movk	w8, #0x7ff0, lsl #16
	and		w9, w4, w8
	movz	w8, #0x0000
	movk	w8, #0x11c0, lsl #16
	cmp		w9, w8
	b.eq	Lsweet_fast_cssc_imm

	// 14. FEAT_CSSC ABS/CNT/CTZ: (w4 & 0x7fff0000) == 0x5ac00000, op in {6,7,8}
	movz	w8, #0x0000
	movk	w8, #0x7fff, lsl #16
	and		w9, w4, w8
	movz	w8, #0x0000
	movk	w8, #0x5ac0, lsl #16
	cmp		w9, w8
	b.ne	Lsweet_v2_nomatch
	ubfx	w9, w4, #10, #6
	sub		w8, w9, #6
	cmp		w8, #2
	b.hi	Lsweet_v2_nomatch
	b		Lsweet_fast_cssc_cnt
Lsweet_v2_nomatch:
	b		Lsweet_fast_slow

"""

chain_rep = "\tb.eq\tLsweet_fast_xpac\n" + CHAIN
s = s.replace(anchor1, chain_rep, 1)

anchor2 = "Lsweet_fast_slow:\n\tldp\t\tx10, x30, [sp, #0x40]\n"
if s.count(anchor2) != 1:
    print("0228: slow label anchor count:", s.count(anchor2))
    sys.exit(1)

HANDLERS = r"""Lsweet_fast_pc4_v2:
	add		x3, x3, #4
	b		Lsweet_fast_eret

Lsweet_fast_pac_lr_v2:
	ldr		x0, [sp, #0x48]
	tbnz	x0, #55, Lsweet_paclr_v2_nostrip
	and		x0, x0, #0x0000ffffffffffff
Lsweet_paclr_v2_nostrip:
	str		x0, [sp, #0x48]
	add		x3, x3, #4
	b		Lsweet_fast_eret

Lsweet_fast_reta_v2:
	ldr		x0, [sp, #0x48]
	tbnz	x0, #55, Lsweet_reta_v2_nostrip
	and		x0, x0, #0x0000ffffffffffff
Lsweet_reta_v2_nostrip:
	mov		x3, x0
	b		Lsweet_fast_eret

Lsweet_fast_cpa_addsub:
	ubfx	w8, w4, #5, #5
	cmp		w8, #31
	b.eq	Lsweet_cpa_v2_sp_rn
	adr		x9, Lsweet_read_gpr
	add		x9, x9, x8, lsl #3
	blr		x9
	mov		x1, x0
	b		Lsweet_cpa_v2_rm
Lsweet_cpa_v2_sp_rn:
	mrs		x1, SP_EL0
Lsweet_cpa_v2_rm:
	ubfx	w8, w4, #16, #5
	adr		x9, Lsweet_read_gpr
	add		x9, x9, x8, lsl #3
	blr		x9
	ubfx	w8, w4, #10, #3
	lsl		x0, x0, x8
	tbnz	w4, #30, Lsweet_cpa_v2_sub
	add		x2, x1, x0
	b		Lsweet_cpa_v2_tag
Lsweet_cpa_v2_sub:
	sub		x2, x1, x0
Lsweet_cpa_v2_tag:
	eor		x8, x2, x1
	lsr		x8, x8, #56
	cbz		x8, Lsweet_cpa_v2_write
	and		x2, x2, #0x00ffffffffffffff
	movz	x8, #0xff00, lsl #48
	orr		x2, x2, x8
Lsweet_cpa_v2_write:
	and		w8, w4, #31
	cmp		w8, #31
	b.eq	Lsweet_cpa_v2_wsp
	adr		x9, Lsweet_write_gpr
	add		x9, x9, x8, lsl #3
	mov		x0, x2
	blr		x9
	add		x3, x3, #4
	b		Lsweet_fast_eret
Lsweet_cpa_v2_wsp:
	msr		SP_EL0, x2
	add		x3, x3, #4
	b		Lsweet_fast_eret

Lsweet_fast_cssc_reg:
	ubfx	w8, w4, #5, #5
	adr		x9, Lsweet_read_gpr
	add		x9, x9, x8, lsl #3
	blr		x9
	mov		x1, x0
	ubfx	w8, w4, #16, #5
	adr		x9, Lsweet_read_gpr
	add		x9, x9, x8, lsl #3
	blr		x9
	mov		x2, x0
	ubfx	w10, w4, #10, #2
	b		Lsweet_cssc_v2_do

Lsweet_fast_cssc_imm:
	ubfx	w8, w4, #5, #5
	adr		x9, Lsweet_read_gpr
	add		x9, x9, x8, lsl #3
	blr		x9
	mov		x1, x0
	ubfx	w2, w4, #10, #8
	tbnz	w4, #18, Lsweet_cssc_v2_imm_uns
	sbfx	x2, x4, #10, #8
Lsweet_cssc_v2_imm_uns:
	ubfx	w10, w4, #18, #2

Lsweet_cssc_v2_do:
	tbnz	w4, #31, Lsweet_cssc_v2_64
	mov		w1, w1
	mov		w2, w2
	tbnz	w10, #1, Lsweet_cssc_v2_32_min
	tbz		w10, #0, Lsweet_cssc_v2_32_smax
	cmp		w1, w2
	csel	w0, w2, w1, lo
	b		Lsweet_cssc_v2_write
Lsweet_cssc_v2_32_smax:
	cmp		w1, w2
	csel	w0, w2, w1, lt
	b		Lsweet_cssc_v2_write
Lsweet_cssc_v2_32_min:
	tbz		w10, #0, Lsweet_cssc_v2_32_smin
	cmp		w1, w2
	csel	w0, w2, w1, hi
	b		Lsweet_cssc_v2_write
Lsweet_cssc_v2_32_smin:
	cmp		w1, w2
	csel	w0, w2, w1, gt
	b		Lsweet_cssc_v2_write
Lsweet_cssc_v2_64:
	tbnz	w10, #1, Lsweet_cssc_v2_64_min
	tbz		w10, #0, Lsweet_cssc_v2_64_smax
	cmp		x1, x2
	csel	x0, x2, x1, lo
	b		Lsweet_cssc_v2_write
Lsweet_cssc_v2_64_smax:
	cmp		x1, x2
	csel	x0, x2, x1, lt
	b		Lsweet_cssc_v2_write
Lsweet_cssc_v2_64_min:
	tbz		w10, #0, Lsweet_cssc_v2_64_smin
	cmp		x1, x2
	csel	x0, x2, x1, hi
	b		Lsweet_cssc_v2_write
Lsweet_cssc_v2_64_smin:
	cmp		x1, x2
	csel	x0, x2, x1, gt
Lsweet_cssc_v2_write:
	and		w8, w4, #31
	adr		x9, Lsweet_write_gpr
	add		x9, x9, x8, lsl #3
	blr		x9
	add		x3, x3, #4
	b		Lsweet_fast_eret

Lsweet_fast_cssc_cnt:
	ubfx	w8, w4, #5, #5
	adr		x9, Lsweet_read_gpr
	add		x9, x9, x8, lsl #3
	blr		x9
	mov		x1, x0
	ubfx	w9, w4, #10, #6
	cmp		w9, #6
	b.eq	Lsweet_cssc_v2_ctz
	cmp		w9, #7
	b.eq	Lsweet_cssc_v2_cnt
	tbnz	w4, #31, Lsweet_cssc_v2_abs64
	mov		w1, w1
	cmp		w1, #0
	cneg	w0, w1, mi
	b		Lsweet_cssc_v2_cnt_write
Lsweet_cssc_v2_abs64:
	cmp		x1, #0
	cneg	x0, x1, mi
	b		Lsweet_cssc_v2_cnt_write

Lsweet_cssc_v2_ctz:
	tbnz	w4, #31, Lsweet_cssc_v2_ctz64
	mov		w1, w1
	cbz		w1, Lsweet_cssc_v2_ctz32_zero
	rbit	w0, w1
	clz		w0, w0
	b		Lsweet_cssc_v2_cnt_write
Lsweet_cssc_v2_ctz32_zero:
	mov		w0, #32
	b		Lsweet_cssc_v2_cnt_write
Lsweet_cssc_v2_ctz64:
	cbz		x1, Lsweet_cssc_v2_ctz64_zero
	rbit	x0, x1
	clz		x0, x0
	b		Lsweet_cssc_v2_cnt_write
Lsweet_cssc_v2_ctz64_zero:
	movz	x0, #64
	b		Lsweet_cssc_v2_cnt_write

Lsweet_cssc_v2_cnt:
	tbnz	w4, #31, Lsweet_cssc_v2_cnt64
	mov		w1, w1
	movz	w8, #0x5555
	movk	w8, #0x5555, lsl #16
	lsr		w9, w1, #1
	and		w9, w9, w8
	sub		w0, w1, w9
	movz	w8, #0x3333
	movk	w8, #0x3333, lsl #16
	lsr		w9, w0, #2
	and		w0, w0, w8
	and		w9, w9, w8
	add		w0, w0, w9
	lsr		w9, w0, #4
	add		w0, w0, w9
	movz	w8, #0x0f0f
	movk	w8, #0x0f0f, lsl #16
	and		w0, w0, w8
	movz	w8, #0x0101
	movk	w8, #0x0101, lsl #16
	mul		w0, w0, w8
	lsr		w0, w0, #24
	b		Lsweet_cssc_v2_cnt_write
Lsweet_cssc_v2_cnt64:
	movz	x8, #0x5555
	movk	x8, #0x5555, lsl #16
	movk	x8, #0x5555, lsl #32
	movk	x8, #0x5555, lsl #48
	lsr		x9, x1, #1
	and		x9, x9, x8
	sub		x0, x1, x9
	movz	x8, #0x3333
	movk	x8, #0x3333, lsl #16
	movk	x8, #0x3333, lsl #32
	movk	x8, #0x3333, lsl #48
	lsr		x9, x0, #2
	and		x0, x0, x8
	and		x9, x9, x8
	add		x0, x0, x9
	lsr		x9, x0, #4
	add		x0, x0, x9
	movz	x8, #0x0f0f
	movk	x8, #0x0f0f, lsl #16
	movk	x8, #0x0f0f, lsl #32
	movk	x8, #0x0f0f, lsl #48
	and		x0, x0, x8
	movz	x8, #0x0101
	movk	x8, #0x0101, lsl #16
	movk	x8, #0x0101, lsl #32
	movk	x8, #0x0101, lsl #48
	mul		x0, x0, x8
	lsr		x0, x0, #56

Lsweet_cssc_v2_cnt_write:
	and		w8, w4, #31
	adr		x9, Lsweet_write_gpr
	add		x9, x9, x8, lsl #3
	blr		x9
	add		x3, x3, #4
	b		Lsweet_fast_eret

"""

s = s.replace(anchor2, HANDLERS + anchor2, 1)
p.write_text(s)
print("0228: patched", p)
print("0228: done")
