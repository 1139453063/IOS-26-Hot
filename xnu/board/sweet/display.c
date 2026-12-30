/*
 * SWEET NEX3 (vivo NEX 3 / V1923A, SM8150) display direct scanout.
 *
 * The SM8150 SDE (MDP) VIG0 pipe reads the iOS surface straight from its
 * physical pages through the apps_smmu display context bank and scales it with
 * QSEED3 to the panel timing UEFI left in the pipe.  No GPU blit, no CPU copy:
 * the GPU path in SweetFramebuffer remains the fallback (and is used for
 * formats this v1 does not scan directly, e.g. w40a).
 *
 * Board addresses/panel geometry come from the sweet board package
 * (board.dts / soc.dtsi -> board_data).  Everything is gated behind
 * sweetdd=1 (default on; sweetdd=0 restores the old GPU/CPU present path).
 */
#if defined(ARM64_BOARD_CONFIG_SWEET)
#include <sys/param.h>
#include <sys/systm.h>
#include <kern/clock.h>
#include <machine/machine_routines.h>
#include <arm/caches_internal.h>
#include <vm/pmap.h>
#include <libkern/libkern.h>
#include <pexpert/pexpert.h>
#include <pexpert/device_tree.h>
#include "board.h"

extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);
extern addr64_t kvtophys(vm_offset_t va);
void sweet_display_init(void);
int sweet_display_map_surface(uint64_t key, const uint64_t *pages, uint32_t npages, uint32_t pg_size);
int sweet_display_show(uint64_t key, uint32_t offset, uint32_t w, uint32_t h, uint32_t pitch);
void sweet_display_off(void);
void sweet_display_clean_surface(uintptr_t kva, uint32_t len);
extern volatile uint32_t sweet_backlight_alpha;

/* SM8150 display blocks (offsets verified against sm8150-sde.dtsi). */
#define DD_MDP_SIZE        0x100000u   /* mdp_phys 0xae00000, SDE blocks up to 0x84208 */
#define DD_SMMU_GR_SIZE    0x20000u    /* GR0 + GR1 (4K or 64K page shift) */
#define DD_SMMU_CTX_HALF   0x80000u    /* context banks start at resource_size / 2 */

#define DD_VIG_BASE        0x5000u
#define DD_VIG_STRIDE      0x2000u
#define DD_VIG_QSEED       0xa00u
#define DD_CTL0            0x2000u
#define DD_LM0             0x45000u

#define DD_IOVA_BASE       0x10000000ull  /* below RAM and DT reserves, inside first 1 GB */
#define DD_SLOTS           6u
#define DD_SLOT_TABLES     8u             /* 8 x 2 MB = 16 MB per surface slot */
#define DD_SLOT_BYTES      (DD_SLOT_TABLES * 0x200000ull)
#define DD_TABLES          (2u + DD_SLOTS * DD_SLOT_TABLES)
#define DD_ATTR            ((1u << 10) | (3u << 8) | (1u << 6)) /* AF, SH=outer, AP=EL1 RW, MAIR0 attr0 */
/* SDE SSPP linear 8-bit RGB, B,G,R,A byte order in memory (ARGB8888 in
 * sde_format_map == iOS 'BGRA' surfaces).  0x03020001 is the exact pattern
 * UEFI leaves in the PE console VIG0 for the same format. */
#define DD_SRC_FORMAT_BGRA 0x000237ffu
#define DD_UNPACK_BGRA     0x03020001u
#define DD_OP_FLIP_LR      (1u << 13)
#define DD_OP_FLIP_UD      (1u << 14)
#define DD_OP_BWC_EN       (1u << 0)
#define DD_OP_PE_OVERRIDE  (1u << 31)

struct dd_slot {
	uint64_t key;
	uint32_t bytes;
	uint32_t used;
	bool     valid;
};

struct dd_saved {
	/* VIG0 record + scaler */
	uint32_t src_size, src_xy, out_size, out_xy, src0;
	uint32_t ystride0, ystride1;
	uint32_t src_format, unpack, op_mode;
	uint32_t sc_op, sc_step_yh, sc_step_yv, sc_step_uvh, sc_step_uvv;
	uint32_t sc_preload, sc_src_y, sc_src_uv, sc_dst;
	uint32_t sc_phase_yh, sc_phase_yv, sc_phase_uvh, sc_phase_uvv;
	uint32_t lm_op, lm_out_size;
	uint32_t lm_s1_op, lm_s1_const, lm_s1_c0, lm_s1_c1, lm_s1_size, lm_s1_xy;
};

static struct {
	bool inited;
	bool mdp_ok;
	vm_offset_t mdp;
	vm_offset_t smmu;
	uint32_t mdp_phys;
	uint32_t smmu_phys;
	uint32_t dsi_phys;
	vm_offset_t dsi;
	uint32_t panel_w, panel_h;
	uint32_t bl_min, bl_max, bl_bytes, bl_msb;
	uint32_t groups, banks, pgshift;
	bool stream_found;
	uint32_t group, bank, cbar;
	vm_offset_t cb;
	bool have_saved_bank;
	uint32_t bank_sctlr, bank_ttbr0_lo, bank_ttbr0_hi;
	uint32_t bank_tcr, bank_tcr2, bank_mair0;
	bool setup_tried, setup_ok, failed;
	bool showing;
	uint32_t out_w, out_h;
	uint32_t frames, faults, latched, kicked, unlatched;
	uint32_t dim, last_dim_alpha;
	bool dim_valid;
	struct dd_saved saved;
	struct dd_slot slot[DD_SLOTS];
} dd;

/* 50 tables: 2 root + 6 slots x 8 L3 tables = 200 KB, 16 KB aligned. */
static uint64_t dd_tables[DD_TABLES][512] __attribute__((aligned(16384)));
static uint64_t dd_table_pa[DD_TABLES];

static inline uint32_t
dd_rd(vm_offset_t base, uint32_t off)
{
	uint32_t v = *(volatile uint32_t *)(base + off);
	__asm__ volatile("dmb oshld" ::: "memory");
	return v;
}

static inline void
dd_wr(vm_offset_t base, uint32_t off, uint32_t v)
{
	__asm__ volatile("dmb oshst" ::: "memory");
	*(volatile uint32_t *)(base + off) = v;
	__asm__ volatile("dsb osh" ::: "memory");
}

/* SM8150 DSI controller (dsi_ctrl_reg.h, 6G v2.x: DSI0 at 0xae94000). */
#define DSI_HW_VERSION          0x000u
#define DSI_CTRL                0x004u
#define DSI_STATUS              0x008u
#define DSI_COMMAND_MODE_DMA_CTRL 0x03cu
#define DSI_DMA_CMD_OFFSET      0x048u
#define DSI_DMA_CMD_LENGTH      0x04cu
#define DSI_DMA_FIFO_CTRL       0x050u
#define DSI_TRIG_CTRL           0x084u
#define DSI_CMD_MODE_DMA_SW_TRIGGER 0x090u
#define DSI_INT_CTRL            0x110u
#define DSI_VERSION             0x1f4u

static uint8_t dsi_dma_pkt[64] __attribute__((aligned(4096)));
static uint32_t dsi_dma_pa;
static int dsi_bl_calls;

static void
dsi_probe(void)
{
	if (dd.dsi == 0 && dd.dsi_phys != 0) {
		dd.dsi = ml_io_map((vm_offset_t)dd.dsi_phys, 0x500);
	}
	if (dd.dsi == 0) {
		printf("SWEET DSI: no controller mapped (phys=%#x)\n", dd.dsi_phys);
		return;
	}
	printf("SWEET DSI: phys=%#x hw=%#x ctrl=%#x status=%#x ver=%#x int=%#x trig=%#x dma=%#x\n",
	    dd.dsi_phys, dd_rd(dd.dsi, DSI_HW_VERSION), dd_rd(dd.dsi, DSI_CTRL),
	    dd_rd(dd.dsi, DSI_STATUS), dd_rd(dd.dsi, DSI_VERSION),
	    dd_rd(dd.dsi, DSI_INT_CTRL), dd_rd(dd.dsi, DSI_TRIG_CTRL),
	    dd_rd(dd.dsi, DSI_COMMAND_MODE_DMA_CTRL));
}

/*
 * Send DCS 0x51 (set brightness) to the panel through the DSI command DMA.
 * Physical address is identity-mapped by the display SMMU context (0-4 GB),
 * so kvtophys() of the packet page is a valid IOVA.  Board profile:
 * panel-bl-{min,max,bytes,msb} in board.dts.  Returns 0 on DMA done.
 */
int
sweet_dsi_set_brightness(uint32_t raw)
{
	uint32_t ctrl, status, len, i, intr;
	uint64_t pa;
	uint8_t *p = dsi_dma_pkt;

	if (dd.dsi == 0) {
		dsi_probe();
	}
	if (dd.dsi == 0) {
		return -1;
	}
	ctrl = dd_rd(dd.dsi, DSI_CTRL);
	if ((ctrl & 1u) == 0 || dd_rd(dd.dsi, DSI_VERSION) == 0xffffffffu) {
		printf("SWEET DSI: controller not enabled (ctrl=%#x ver=%#x)\n",
		    ctrl, dd_rd(dd.dsi, DSI_VERSION));
		return -2;
	}
	if (dd.bl_min == 0 || dd.bl_max <= dd.bl_min) {
		dd.bl_min = 6;
		dd.bl_max = 2047;
		dd.bl_bytes = 2;
		dd.bl_msb = 1;
	}
	if (raw < dd.bl_min) raw = dd.bl_min;
	if (raw > dd.bl_max) raw = dd.bl_max;

	memset(p, 0xff, sizeof(dsi_dma_pkt));
	if (dd.bl_bytes == 1) {
		p[0] = 2; p[1] = 0; p[2] = 0x39; p[3] = 0xc0;
		p[4] = 0x51; p[5] = (uint8_t)raw; p[6] = 0xff; p[7] = 0xff;
		len = 8;
	} else {
		p[0] = 3; p[1] = 0; p[2] = 0x39; p[3] = 0xc0;
		p[4] = 0x51;
		p[5] = dd.bl_msb ? (uint8_t)(raw >> 8) : (uint8_t)raw;
		p[6] = dd.bl_msb ? (uint8_t)raw : (uint8_t)(raw >> 8);
		p[7] = 0xff;
		len = 8;
	}
	clean_dcache64((addr64_t)(uintptr_t)dsi_dma_pkt, 64, FALSE);
	pa = kvtophys((vm_offset_t)(uintptr_t)dsi_dma_pkt);
	if (pa == 0 || pa >= 0x100000000ULL) {
		printf("SWEET DSI: packet PA %#llx unusable\n", (unsigned long long)pa);
		return -3;
	}
	dsi_dma_pa = (uint32_t)pa;
	__asm__ volatile("dsb sy" ::: "memory");

	for (i = 0; i < 100; i++) {
		status = dd_rd(dd.dsi, DSI_STATUS);
		if ((status & (1u << 2)) == 0) {
			break;
		}
		delay(50);
	}
	/* embedded command-DMA from memory, HS (not LPM), single master */
	uint32_t dma = dd_rd(dd.dsi, DSI_COMMAND_MODE_DMA_CTRL);
	dma &= ~((1u << 29) | (1u << 24) | (1u << 26) | (1u << 31));
	dma |= (1u << 28) | (1u << 30);
	dd_wr(dd.dsi, DSI_COMMAND_MODE_DMA_CTRL, dma);
	uint32_t ff = dd_rd(dd.dsi, DSI_DMA_FIFO_CTRL);
	dd_wr(dd.dsi, DSI_DMA_FIFO_CTRL, ff | (1u << 20) | (1u << 16));
	dd_wr(dd.dsi, DSI_TRIG_CTRL, dd_rd(dd.dsi, DSI_TRIG_CTRL) | (1u << 12));
	intr = dd_rd(dd.dsi, DSI_INT_CTRL);
	dd_wr(dd.dsi, DSI_INT_CTRL, intr | 1u);          /* clear DMA_DONE */
	dd_wr(dd.dsi, DSI_DMA_CMD_OFFSET, dsi_dma_pa);
	dd_wr(dd.dsi, DSI_DMA_CMD_LENGTH, len);
	__asm__ volatile("dsb sy" ::: "memory");
	dd_wr(dd.dsi, DSI_CMD_MODE_DMA_SW_TRIGGER, 1u);

	int done = 0;
	for (i = 0; i < 50; i++) {
		if (dd_rd(dd.dsi, DSI_INT_CTRL) & 1u) {
			done = 1;
			break;
		}
		delay(100);
	}
	intr = dd_rd(dd.dsi, DSI_INT_CTRL);
	status = dd_rd(dd.dsi, DSI_STATUS);
	dd_wr(dd.dsi, DSI_INT_CTRL, intr | 1u);
	if (dsi_bl_calls++ < 12 || !done) {
		printf("SWEET DSI: bl raw=%u len=%u pa=%#x done=%d status=%#x int=%#x ctrl=%#x\n",
		    raw, len, dsi_dma_pa, done, status, intr, dd_rd(dd.dsi, DSI_CTRL));
	}
	return done ? 0 : -4;
}

static void
dd_tlb_flush(void)
{
	if (dd.cb == 0) {
		return;
	}
	dd_wr(dd.cb, 0x618, 0);          /* CB S1_TLBIALL */
	dd_wr(dd.cb, 0x7f0, 0xffffffff); /* CB TLBSYNC */
	for (int i = 0; i < 1000 && (dd_rd(dd.cb, 0x7f4) & 1); i++) {
		delay(10);
	}
}

static void
dd_flush_wait(uint32_t bits)
{
	vm_offset_t ctl = dd.mdp + DD_CTL0;

	/*
	 * stage540: never poll CTL_FLUSH to completion here.  On this SDE the
	 * VIG0/LM0 flush bits read back set for most frames even after kick
	 * (stage538 log: take=4292/8613/7998 at frame 12289), and the old two
	 * 25 ms waits made every unlatched present block for 50 ms: avg_present
	 * 55.9 ms, 10 fps, while the GPU was idle.  Write the flush and let the
	 * SDE latch it asynchronously, as stage537.4 did; the frame is still
	 * scanned at the next vsync.
	 */
	dd_wr(ctl, 0x18, bits | (1u << 17));
	dd.kicked++;
}

static void
dd_clean_tables(unsigned first, unsigned count)
{
	flush_dcache64((addr64_t)(uintptr_t)&dd_tables[first][0],
	    (unsigned)(count * 4096u), FALSE);
}

static void
dd_probe_mdp(void)
{
	vm_offset_t ctl = dd.mdp + DD_CTL0;

	printf("SWEET DD: MDP hw=%#x ctl_top=%#x flush=%#x start=%#x layer0=%#x ext0=%#x intf=%#x\n",
	    dd_rd(dd.mdp, 0x0), dd_rd(ctl, 0x14), dd_rd(ctl, 0x18), dd_rd(ctl, 0x1c),
	    dd_rd(ctl, 0x0), dd_rd(ctl, 0x40), dd_rd(ctl, 0xf4));
	for (unsigned p = 0; p < 4; p++) {
		vm_offset_t v = dd.mdp + DD_VIG_BASE + DD_VIG_STRIDE * p;
		uint32_t sz = dd_rd(v, 0x0), out = dd_rd(v, 0x0c), addr = dd_rd(v, 0x14);
		if (sz == 0 && out == 0 && addr == 0) {
			continue;
		}
		printf("SWEET DD: VIG%u src=%#x xy=%#x out=%#x outxy=%#x addr=%#x y0=%u y1=%u fmt=%#x unpack=%#x op=%#x\n",
		    p, sz, dd_rd(v, 0x8), out, dd_rd(v, 0x10), addr,
		    dd_rd(v, 0x24), dd_rd(v, 0x28), dd_rd(v, 0x30), dd_rd(v, 0x34), dd_rd(v, 0x38));
		if (p == 0) {
			vm_offset_t sc = v + DD_VIG_QSEED;
			printf("SWEET DD: VIG0 QSEED ver=%#x op=%#x step=%#x/%#x/%#x/%#x preload=%#x src=%#x/%#x dst=%#x phase=%#x/%#x/%#x/%#x\n",
			    dd_rd(sc, 0x0), dd_rd(sc, 0x4), dd_rd(sc, 0x10), dd_rd(sc, 0x14),
			    dd_rd(sc, 0x18), dd_rd(sc, 0x1c), dd_rd(sc, 0x20), dd_rd(sc, 0x40),
			    dd_rd(sc, 0x44), dd_rd(sc, 0x48), dd_rd(sc, 0x90), dd_rd(sc, 0x94),
			    dd_rd(sc, 0x98), dd_rd(sc, 0x9c));
		}
	}
	for (unsigned m = 0; m < 6; m++) {
		vm_offset_t lm = dd.mdp + DD_LM0 + 0x1000 * m;
		uint32_t out = dd_rd(lm, 0x4);
		if (out == 0 && dd_rd(lm, 0x0) == 0) {
			continue;
		}
		printf("SWEET DD: LM%u op=%#x out=%#x s0=%#x/%#x s1=%#x/%#x s2=%#x/%#x size1=%#x\n",
		    m, dd_rd(lm, 0x0), out, dd_rd(lm, 0x20), dd_rd(lm, 0x24),
		    dd_rd(lm, 0x38), dd_rd(lm, 0x3c), dd_rd(lm, 0x50), dd_rd(lm, 0x54),
		    dd_rd(lm, 0x48));
	}
}

static void
dd_probe_smmu(void)
{
	uint32_t id0, id1, id2, scr0;

	dd.smmu = ml_io_map((vm_offset_t)dd.smmu_phys, DD_SMMU_GR_SIZE);
	if (dd.smmu == 0) {
		printf("SWEET DD: SMMU map failed at %#x\n", dd.smmu_phys);
		return;
	}
	id0 = dd_rd(dd.smmu, 0x20);
	id1 = dd_rd(dd.smmu, 0x24);
	id2 = dd_rd(dd.smmu, 0x28);
	scr0 = dd_rd(dd.smmu, 0x0);
	dd.groups = id0 & 0xffu;
	dd.banks = id1 & 0xffu;
	dd.pgshift = (id1 & (1u << 31)) ? 16u : 12u;
	printf("SWEET DD: SMMU %#x sCR0=%#x ID0=%#x ID1=%#x ID2=%#x groups=%u banks=%u pgshift=%u\n",
	    dd.smmu_phys, scr0, id0, id1, id2, dd.groups, dd.banks, dd.pgshift);
	for (uint32_t n = 0; n < dd.groups && n < 128; n++) {
		uint32_t smr = dd_rd(dd.smmu, 0x800u + 4u * n);
		uint32_t mask, id, s2cr;
		bool match;
		if (!(smr & (1u << 31))) {
			continue;
		}
		id = smr & 0x7fffu;
		mask = (smr >> 16) & 0x7fffu;
		match = ((id ^ 0x800u) & ~mask & 0x7ffcu) == 0;
		s2cr = dd_rd(dd.smmu, 0xc00u + 4u * n);
		printf("SWEET DD: SMMU grp%u smr=%#x (id=%#x mask=%#x) s2cr=%#x type=%u cb=%u match=%u\n",
		    n, smr, id, mask, s2cr, (s2cr >> 16) & 3u, s2cr & 0xffu, match ? 1 : 0);
		if (match && !dd.stream_found && ((s2cr >> 16) & 3u) == 0) {
			uint32_t cbndx = s2cr & 0xffu;
			if (cbndx >= dd.banks) {
				continue;
			}
			dd.group = n;
			dd.bank = cbndx;
			dd.stream_found = true;
		}
	}
	if (!dd.stream_found) {
		printf("SWEET DD: SMMU no translating bank for stream 0x800\n");
		return;
	}
	dd.cbar = dd_rd(dd.smmu, (1u << dd.pgshift) + 4u * dd.bank);
	dd.cb = ml_io_map((vm_offset_t)(dd.smmu_phys + DD_SMMU_CTX_HALF +
	    ((vm_offset_t)dd.bank << dd.pgshift)), (vm_size_t)(1u << dd.pgshift));
	if (dd.cb == 0) {
		printf("SWEET DD: SMMU CB%u map failed\n", dd.bank);
		return;
	}
	printf("SWEET DD: SMMU bank %u CBAR=%#x type=%u SCTLR=%#x TTBR0=%#x%08x TCR=%#x TCR2=%#x MAIR0=%#x FSR=%#x FAR=%#x%08x PAR=%#x\n",
	    dd.bank, dd.cbar, (dd.cbar >> 16) & 3u, dd_rd(dd.cb, 0x0),
	    dd_rd(dd.cb, 0x24), dd_rd(dd.cb, 0x20), dd_rd(dd.cb, 0x30),
	    dd_rd(dd.cb, 0x10), dd_rd(dd.cb, 0x38), dd_rd(dd.cb, 0x58),
	    dd_rd(dd.cb, 0x64), dd_rd(dd.cb, 0x60), dd_rd(dd.cb, 0x50));
}

void
sweet_display_init(void)
{
	const struct sweet_board *b = sweet_board_get();
	PE_Video video;
	int enable = 1;

	if (dd.inited) {
		return;
	}
	dd.inited = true;
	if (!PE_parse_boot_argn("sweetdd", &enable, sizeof(enable))) {
		enable = 1;
	}
	if (enable == 0) {
		printf("SWEET DD: disabled by sweetdd=0\n");
		return;
	}
	dd.mdp_phys = b->disp_mdp_phys;
	dd.smmu_phys = b->disp_smmu_phys;
	dd.dsi_phys = b->disp_dsi_phys;
	dd.panel_w = b->disp_panel_w;
	dd.panel_h = b->disp_panel_h;
	dd.bl_min = b->disp_panel_bl_min;
	dd.bl_max = b->disp_panel_bl_max;
	dd.bl_bytes = b->disp_panel_bl_bytes;
	dd.bl_msb = b->disp_panel_bl_msb;
	dd.dim = 1;
	PE_parse_boot_argn("sweetdd_dim", &dd.dim, sizeof(dd.dim));

	PE_current_console(&video);
	printf("SWEET DD: pe fb phys=%#llx %ux%u stride=%u panel=%ux%u board=%s\n",
	    (unsigned long long)video.v_baseAddr, (unsigned)video.v_width,
	    (unsigned)video.v_height, (unsigned)video.v_rowBytes,
	    dd.panel_w, dd.panel_h, b->name);

	dd.mdp = ml_io_map((vm_offset_t)dd.mdp_phys, DD_MDP_SIZE);
	if (dd.mdp == 0) {
		printf("SWEET DD: MDP map failed at %#x\n", dd.mdp_phys);
		return;
	}
	dd.mdp_ok = true;
	dd_probe_mdp();
	dd_probe_smmu();
	dsi_probe();
}

static void
dd_save_vig(void)
{
	vm_offset_t v = dd.mdp + DD_VIG_BASE, sc = v + DD_VIG_QSEED;
	vm_offset_t lm = dd.mdp + DD_LM0;

	dd.saved.src_size = dd_rd(v, 0x0);
	dd.saved.src_xy = dd_rd(v, 0x8);
	dd.saved.out_size = dd_rd(v, 0xc);
	dd.saved.out_xy = dd_rd(v, 0x10);
	dd.saved.src0 = dd_rd(v, 0x14);
	dd.saved.ystride0 = dd_rd(v, 0x24);
	dd.saved.ystride1 = dd_rd(v, 0x28);
	dd.saved.src_format = dd_rd(v, 0x30);
	dd.saved.unpack = dd_rd(v, 0x34);
	dd.saved.op_mode = dd_rd(v, 0x38);
	dd.saved.sc_op = dd_rd(sc, 0x4);
	dd.saved.sc_step_yh = dd_rd(sc, 0x10);
	dd.saved.sc_step_yv = dd_rd(sc, 0x14);
	dd.saved.sc_step_uvh = dd_rd(sc, 0x18);
	dd.saved.sc_step_uvv = dd_rd(sc, 0x1c);
	dd.saved.sc_preload = dd_rd(sc, 0x20);
	dd.saved.sc_src_y = dd_rd(sc, 0x40);
	dd.saved.sc_src_uv = dd_rd(sc, 0x44);
	dd.saved.sc_dst = dd_rd(sc, 0x48);
	dd.saved.sc_phase_yh = dd_rd(sc, 0x90);
	dd.saved.sc_phase_yv = dd_rd(sc, 0x94);
	dd.saved.sc_phase_uvh = dd_rd(sc, 0x98);
	dd.saved.sc_phase_uvv = dd_rd(sc, 0x9c);
	dd.saved.lm_op = dd_rd(lm, 0x0);
	dd.saved.lm_out_size = dd_rd(lm, 0x4);
	dd.saved.lm_s1_op = dd_rd(lm, 0x38);
	dd.saved.lm_s1_const = dd_rd(lm, 0x3c);
	dd.saved.lm_s1_c0 = dd_rd(lm, 0x40);
	dd.saved.lm_s1_c1 = dd_rd(lm, 0x44);
	dd.saved.lm_s1_size = dd_rd(lm, 0x48);
	dd.saved.lm_s1_xy = dd_rd(lm, 0x4c);
}

static void
dd_restore_bank(void)
{
	if (!dd.have_saved_bank || dd.cb == 0) {
		return;
	}
	dd_wr(dd.cb, 0x0, 0);
	__asm__ volatile("dsb sy" ::: "memory");
	dd_wr(dd.cb, 0x10, dd.bank_tcr2);
	dd_wr(dd.cb, 0x30, dd.bank_tcr);
	dd_wr(dd.cb, 0x20, dd.bank_ttbr0_lo);
	dd_wr(dd.cb, 0x24, dd.bank_ttbr0_hi);
	dd_wr(dd.cb, 0x38, dd.bank_mair0);
	dd_wr(dd.cb, 0x58, 0xffffffffu);
	__asm__ volatile("dsb sy" ::: "memory");
	dd_tlb_flush();
	dd_wr(dd.cb, 0x0, dd.bank_sctlr);
	__asm__ volatile("dsb sy" ::: "memory");
}

static bool
dd_setup(void)
{
	uint32_t sctlr;

	dd.setup_tried = true;
	if (!dd.mdp_ok || !dd.stream_found || dd.cb == 0) {
		printf("SWEET DD: setup skipped (mdp=%d stream=%d cb=%#llx)\n",
		    dd.mdp_ok ? 1 : 0, dd.stream_found ? 1 : 0,
		    (unsigned long long)dd.cb);
		dd.failed = true;
		return false;
	}
	sctlr = dd_rd(dd.cb, 0x0);
	if (((dd.cbar >> 16) & 3u) != 1u || (sctlr & 1u) != 0) {
		printf("SWEET DD: bank %u not stage-1/off (CBAR=%#x type=%u SCTLR=%#x), direct off\n",
		    dd.bank, dd.cbar, (dd.cbar >> 16) & 3u, sctlr);
		dd.failed = true;
		return false;
	}
	dd.bank_sctlr = sctlr;
	dd.bank_ttbr0_lo = dd_rd(dd.cb, 0x20);
	dd.bank_ttbr0_hi = dd_rd(dd.cb, 0x24);
	dd.bank_tcr = dd_rd(dd.cb, 0x30);
	dd.bank_tcr2 = dd_rd(dd.cb, 0x10);
	dd.bank_mair0 = dd_rd(dd.cb, 0x38);
	dd.have_saved_bank = true;

	/* Keep slot L3 tables already filled by sweet_display_map_surface(); only
	 * the two root tables are (re)built here. */
	memset(&dd_tables[0][0], 0, sizeof(dd_tables[0]));
	memset(&dd_tables[1][0], 0, sizeof(dd_tables[1]));
	for (unsigned n = 0; n < DD_TABLES; n++) {
		dd_table_pa[n] = kvtophys((vm_offset_t)(uintptr_t)&dd_tables[n][0]);
		if (dd_table_pa[n] == 0 || (dd_table_pa[n] & 0xfffull) != 0) {
			printf("SWEET DD: table %u PA %#llx bad\n", n,
			    (unsigned long long)dd_table_pa[n]);
			dd.failed = true;
			return false;
		}
	}
	/* L1: 0-1 GB via L2 table, 1-4 GB 1:1 in 1 GB blocks. */
	dd_tables[0][0] = dd_table_pa[1] | 3u;
	for (uint64_t g = 1; g < 4; g++) {
		dd_tables[0][g] = (g << 30) | DD_ATTR | 1u;
	}
	/* L2: 2 MB blocks 1:1 except slot IOVAs which go through L3 tables. */
	for (uint64_t m = 0; m < 512; m++) {
		uint64_t iova = m << 21;
		if (iova >= DD_IOVA_BASE && iova < DD_IOVA_BASE + (uint64_t)DD_SLOTS * DD_SLOT_BYTES) {
			unsigned t = 2u + (unsigned)((iova - DD_IOVA_BASE) >> 21);
			dd_tables[1][m] = dd_table_pa[t] | 3u;
		} else {
			dd_tables[1][m] = iova | DD_ATTR | 1u;
		}
	}
	dd_clean_tables(0, DD_TABLES);

	dd_wr(dd.cb, 0x10, 7u << 15 | 2u);       /* TCR2: 40-bit output */
	dd_wr(dd.cb, 0x20, (uint32_t)dd_table_pa[0]);
	dd_wr(dd.cb, 0x24, (uint32_t)(dd_table_pa[0] >> 32));
	dd_wr(dd.cb, 0x30, 32u | (1u << 23));    /* TCR: T0SZ 32 (4 GB), 4 KB, walks uncached */
	dd_wr(dd.cb, 0x38, 0x44u);               /* MAIR0 attr0: normal uncached */
	dd_wr(dd.cb, 0x58, 0xffffffffu);
	__asm__ volatile("dsb sy" ::: "memory");
	if ((((uint64_t)dd_rd(dd.cb, 0x24) << 32) | dd_rd(dd.cb, 0x20)) != dd_table_pa[0] ||
	    dd_rd(dd.cb, 0x30) != (32u | (1u << 23))) {
		printf("SWEET DD: bank %u refused tables (TTBR0=%#x%08x TCR=%#x)\n",
		    dd.bank, dd_rd(dd.cb, 0x24), dd_rd(dd.cb, 0x20), dd_rd(dd.cb, 0x30));
		dd_restore_bank();
		dd.failed = true;
		return false;
	}
	dd_tlb_flush();
	/* Translation, TEX remap, AF, faults reported and terminated. */
	dd_wr(dd.cb, 0x0, (1u << 0) | (1u << 1) | (1u << 2) | (1u << 5) | (1u << 6));
	__asm__ volatile("dsb sy" ::: "memory");
	delay(20000);
	uint32_t fsr = dd_rd(dd.cb, 0x58);
	if ((dd_rd(dd.cb, 0x0) & 1u) == 0 || (fsr & 0x1feu) != 0) {
		printf("SWEET DD: bank %u translation faulted SCTLR=%#x FSR=%#x FAR=%#x%08x, restoring\n",
		    dd.bank, dd_rd(dd.cb, 0x0), fsr, dd_rd(dd.cb, 0x64), dd_rd(dd.cb, 0x60));
		dd_restore_bank();
		dd.failed = true;
		return false;
	}
	dd_save_vig();
	dd.out_w = dd.saved.out_size & 0xffffu;
	dd.out_h = (dd.saved.out_size >> 16) & 0xffffu;
	uint32_t uefi_out_w = dd.out_w, uefi_out_h = dd.out_h;
	/*
	 * stage540: the ABL PE console runs 1080x2340 while the NEX3 4G panel is
	 * 1080x2256 (the GPU present path already fitted every frame to 2256).
	 * Programming VIG0 OUT_SIZE with the UEFI 2340 stretched the 1080x2256
	 * iOS surface by 3.7% vertically and pushed the bottom 84 rows off the
	 * visible glass.  Always scan the panel's real geometry 1:1; keep a
	 * boot-arg escape hatch (sweetdd_uefi_out=1) for A/B.
	 */
	int use_uefi_out = 0;
	PE_parse_boot_argn("sweetdd_uefi_out", &use_uefi_out, sizeof(use_uefi_out));
	if (!use_uefi_out && dd.panel_w >= 2 && dd.panel_h >= 2 &&
	    dd.panel_w <= 2160 && dd.panel_h <= 3840) {
		dd.out_w = dd.panel_w;
		dd.out_h = dd.panel_h;
	} else if (dd.out_w == 0 || dd.out_h == 0 || dd.out_w > 2160 || dd.out_h > 3840) {
		dd.out_w = dd.panel_w;
		dd.out_h = dd.panel_h;
	}
	dd.setup_ok = true;
	printf("SWEET DD: direct ready bank=%u tables=%#llx out=%ux%u (uefi_out=%ux%u panel=%ux%u) dim=%u saved src_format=%#x unpack=%#x op=%#x\n",
	    dd.bank, (unsigned long long)dd_table_pa[0], dd.out_w, dd.out_h,
	    uefi_out_w, uefi_out_h, dd.panel_w, dd.panel_h, dd.dim,
	    dd.saved.src_format, dd.saved.unpack, dd.saved.op_mode);
	return true;
}

static int
dd_slot_find(uint64_t key)
{
	for (unsigned s = 0; s < DD_SLOTS; s++) {
		if (dd.slot[s].valid && dd.slot[s].key == key) {
			return (int)s;
		}
	}
	return -1;
}

int
sweet_display_map_surface(uint64_t key, const uint64_t *pages, uint32_t npages, uint32_t pg_size)
{
	uint64_t bytes;
	uint32_t per, n4k;
	int s;

	if (!dd.mdp_ok || pages == NULL || npages == 0 || pg_size < 0x1000 ||
	    (pg_size & 0xfffu) != 0 || key == 0) {
		return -1;
	}
	bytes = (uint64_t)npages * pg_size;
	if (bytes == 0 || bytes > DD_SLOT_BYTES) {
		return -1;
	}
	s = dd_slot_find(key);
	if (s >= 0 && dd.slot[s].bytes >= (uint32_t)bytes) {
		return s;
	}
	if (s < 0) {
		for (unsigned i = 0; i < DD_SLOTS; i++) {
			if (!dd.slot[i].valid) {
				s = (int)i;
				break;
			}
		}
		if (s < 0) {
			unsigned oldest = 0;
			for (unsigned i = 1; i < DD_SLOTS; i++) {
				if (dd.slot[i].used < dd.slot[oldest].used) {
					oldest = i;
				}
			}
			s = (int)oldest;
		}
		dd.slot[s].key = key;
		dd.slot[s].valid = true;
	}
	dd.slot[s].used = dd.frames + 1;
	dd.slot[s].bytes = (uint32_t)bytes;
	/* clear all L3 tables of the slot, then expand 4K mappings */
	for (unsigned t = 0; t < DD_SLOT_TABLES; t++) {
		memset(&dd_tables[2 + (unsigned)s * DD_SLOT_TABLES + t][0], 0,
		    sizeof(dd_tables[0]));
	}
	if (pg_size != 0x1000 && pg_size != 0x4000) {
		return -1;
	}
	per = pg_size >> 12; /* 1 (4 KB) or 4 (16 KB XNU pages) */
	n4k = (uint32_t)(bytes >> 12);
	for (uint32_t i = 0; i < n4k; i++) {
		uint64_t base_pa = pages[i / per];
		uint64_t pa = base_pa + (uint64_t)(i % per) * 0x1000;
		if (base_pa == 0 || (base_pa & 0xfffull) != 0) {
			return -1;
		}
		dd_tables[2 + (unsigned)s * DD_SLOT_TABLES + i / 512][i % 512] =
		    (pa & ~0xfffull) | DD_ATTR | 3u;
	}
	dd_clean_tables(2 + (unsigned)s * DD_SLOT_TABLES, DD_SLOT_TABLES);
	if (dd.setup_ok) {
		dd_tlb_flush();
	}
	return s;
}

static bool
dd_program_dim(void)
{
	vm_offset_t lm = dd.mdp + DD_LM0;
	uint32_t alpha;

	if (!dd.dim) {
		return false;
	}
	alpha = sweet_backlight_alpha;
	if (alpha > 255u) {
		alpha = 255u;
	}
	if (dd.dim_valid && dd.last_dim_alpha == alpha) {
		return false;
	}
	dd.dim_valid = true;
	dd.last_dim_alpha = alpha;
	if (alpha == 0) {
		dd_wr(lm, 0x38, 0);
		return true;
	}
	dd_wr(lm, 0x40, 0);                         /* color_0: blue/green */
	dd_wr(lm, 0x44, (alpha & 0xffu) << 20);     /* color_1: 12-bit red + alpha */
	dd_wr(lm, 0x48, (dd.out_h << 16) | dd.out_w);
	dd_wr(lm, 0x4c, 0);
	dd_wr(lm, 0x3c, (alpha << 16) | (0xffu - alpha));
	/* stage 1 non-exclusive color-fill dim: enable bit16, FG/BG const alpha */
	dd_wr(lm, 0x38, (1u << 16) | (1u << 8));
	return true;
}

int
sweet_display_show(uint64_t key, uint32_t offset, uint32_t w, uint32_t h, uint32_t pitch)
{
	int s;
	uint64_t iova;
	uint32_t step_h, step_v, fmask;
	vm_offset_t vig = dd.mdp + DD_VIG_BASE, sc = vig + DD_VIG_QSEED;
	vm_offset_t ctl = dd.mdp + DD_CTL0;

	if (!dd.inited || dd.failed || w < 2 || h == 0 || pitch < w * 4u || w > 2160 || h > 3840) {
		return 0;
	}
	if (!dd.setup_ok && !dd_setup()) {
		return 0;
	}
	s = dd_slot_find(key);
	if (s < 0) {
		return 0;
	}
	uint64_t end = (uint64_t)offset + (uint64_t)pitch * (h - 1) + (uint64_t)w * 4u;
	if (end > dd.slot[s].bytes || (offset & 3u) != 0) {
		return 0;
	}
	iova = DD_IOVA_BASE + (uint64_t)s * DD_SLOT_BYTES + offset;
	if ((iova >> 32) != 0) {
		return 0;
	}
	dd.slot[s].used = dd.frames + 1;

	step_h = (uint32_t)(((uint64_t)w << 21) / dd.out_w);
	step_v = (uint32_t)(((uint64_t)h << 21) / dd.out_h);

	dd_wr(vig, 0x0, (h << 16) | w);            /* SRC_SIZE */
	dd_wr(vig, 0x8, 0);                        /* SRC_XY */
	dd_wr(vig, 0xc, (dd.out_h << 16) | dd.out_w);
	dd_wr(vig, 0x10, 0);                       /* OUT_XY */
	dd_wr(vig, 0x14, (uint32_t)iova);          /* SRC0_ADDR */
	dd_wr(vig, 0x24, pitch);                   /* YSTRIDE0 */
	dd_wr(vig, 0x28, 0);                      /* YSTRIDE1: single linear plane */
	dd_wr(vig, 0x30, DD_SRC_FORMAT_BGRA);     /* linear 8-bit RGB (B,G,R,A in memory) */
	dd_wr(vig, 0x34, dd.saved.unpack ? dd.saved.unpack : DD_UNPACK_BGRA);
	dd_wr(vig, 0x38, (dd.saved.op_mode &
	    ~(DD_OP_FLIP_LR | DD_OP_FLIP_UD | DD_OP_BWC_EN | DD_OP_PE_OVERRIDE)) |
	    DD_OP_PE_OVERRIDE);
	dd_wr(sc, 0x90, 0);
	dd_wr(sc, 0x94, 0);
	dd_wr(sc, 0x98, 0);
	dd_wr(sc, 0x9c, 0);
	dd_wr(sc, 0x10, step_h);
	dd_wr(sc, 0x14, step_v);
	dd_wr(sc, 0x18, step_h);
	dd_wr(sc, 0x1c, step_v);
	dd_wr(sc, 0x20, 0x03040304u);              /* preload 4,3,4,3 */
	dd_wr(sc, 0x40, (h << 16) | w);
	dd_wr(sc, 0x44, (h << 16) | w);
	dd_wr(sc, 0x48, (dd.out_h << 16) | dd.out_w);
	/* enable, RGB bilinear, blend, not DX, alpha bilinear (same as ios-hyper) */
	dd_wr(sc, 0x4, 1u | (3u << 16) | (1u << 31) | (1u << 14) | (1u << 10) | (1u << 29));

	fmask = 1u << 0;                           /* VIG0 */
	if (dd_program_dim()) {
		fmask |= 1u << 6;                  /* LM0 stage1 dim changed */
	}
	__asm__ volatile("dsb sy" ::: "memory");
	dd_flush_wait(fmask);
	dd.showing = true;
	dd.frames++;

	if ((dd.frames & 1023u) == 1u) {
		uint32_t fsr = dd_rd(dd.cb, 0x58);
		printf("SWEET DD: %s %ux%u pitch=%u -> %ux%u IOVA=%#llx frame=%u FSR=%#x flush=%#x take=%u/%u/%u\n",
		    dd.showing ? "show" : "first", w, h, pitch, dd.out_w, dd.out_h,
		    (unsigned long long)iova, dd.frames, fsr, dd_rd(ctl, 0x18),
		    dd.latched, dd.kicked, dd.unlatched);
		if ((fsr & 0x1feu) != 0) {
			dd.faults++;
			printf("SWEET DD: fault FSR=%#x FAR=%#x%08x, restoring fallback\n",
			    fsr, dd_rd(dd.cb, 0x64), dd_rd(dd.cb, 0x60));
			/* leave direct for the GPU path on the next present */
			sweet_display_off();
			dd.failed = true;
			return 0;
		}
	}
	return 1;
}

void
sweet_display_clean_surface(uintptr_t kva, uint32_t len)
{
	if (kva != 0 && len != 0) {
		clean_dcache64((addr64_t)kva, (unsigned)len, FALSE);
	}
}

void
sweet_display_off(void)
{
	vm_offset_t v = dd.mdp + DD_VIG_BASE, sc = v + DD_VIG_QSEED;
	vm_offset_t lm = dd.mdp + DD_LM0;

	if (!dd.showing || !dd.mdp_ok) {
		return;
	}
	dd_wr(v, 0x0, dd.saved.src_size);
	dd_wr(v, 0x8, dd.saved.src_xy);
	dd_wr(v, 0xc, dd.saved.out_size);
	dd_wr(v, 0x10, dd.saved.out_xy);
	dd_wr(v, 0x14, dd.saved.src0);
	dd_wr(v, 0x24, dd.saved.ystride0);
	dd_wr(v, 0x28, dd.saved.ystride1);
	dd_wr(v, 0x30, dd.saved.src_format);
	dd_wr(v, 0x34, dd.saved.unpack);
	dd_wr(v, 0x38, dd.saved.op_mode);
	dd_wr(sc, 0x10, dd.saved.sc_step_yh);
	dd_wr(sc, 0x14, dd.saved.sc_step_yv);
	dd_wr(sc, 0x18, dd.saved.sc_step_uvh);
	dd_wr(sc, 0x1c, dd.saved.sc_step_uvv);
	dd_wr(sc, 0x20, dd.saved.sc_preload);
	dd_wr(sc, 0x40, dd.saved.sc_src_y);
	dd_wr(sc, 0x44, dd.saved.sc_src_uv);
	dd_wr(sc, 0x48, dd.saved.sc_dst);
	dd_wr(sc, 0x90, dd.saved.sc_phase_yh);
	dd_wr(sc, 0x94, dd.saved.sc_phase_yv);
	dd_wr(sc, 0x98, dd.saved.sc_phase_uvh);
	dd_wr(sc, 0x9c, dd.saved.sc_phase_uvv);
	dd_wr(sc, 0x4, dd.saved.sc_op);
	dd_wr(lm, 0x38, dd.saved.lm_s1_op);
	dd_wr(lm, 0x3c, dd.saved.lm_s1_const);
	dd_wr(lm, 0x40, dd.saved.lm_s1_c0);
	dd_wr(lm, 0x44, dd.saved.lm_s1_c1);
	dd_wr(lm, 0x48, dd.saved.lm_s1_size);
	dd_wr(lm, 0x4c, dd.saved.lm_s1_xy);
	__asm__ volatile("dsb sy" ::: "memory");
	dd_flush_wait((1u << 0) | (1u << 6));
	dd.showing = false;
	dd.dim_valid = false;
	printf("SWEET DD: off, VIG0 restored to %#x/%#x/%#x\n", dd.saved.src_size,
	    dd.saved.out_size, dd.saved.src0);
}
#endif /* ARM64_BOARD_CONFIG_SWEET */