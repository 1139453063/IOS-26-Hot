/*
 * SWEET NEX3 (vivo NEX 3 / V1923A, SM8150) input bring-up.
 *
 * Keys:  power = PM8150 GPIO1, vol_up = PM8150 GPIO6 (SPMI observer reads,
 *        same read-only arbiter path as sweet_keys.c), vol_down = TLMM GPIO96.
 * Touch: Samsung Y761 (sec_ts protocol) at I2C 0x48, bit-banged over
 *        TLMM GPIO55/56 (qupv3_se17_i2c pins), reset TLMM GPIO54,
 *        IRQ TLMM GPIO122, rails PM8150 L14 1.8V + L17 2.8V via RPMh.
 *
 * Board-level driver: all addresses, pins, rails and timings come from the
 * sweet board package (board.dts / soc.dtsi -> board_data), not this file.
 * Everything is still gated behind nex3input=1 so other boards are untouched.
 */
#if defined(ARM64_BOARD_CONFIG_SWEET)
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/errno.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <machine/machine_routines.h>
#include <pexpert/device_tree.h>
#include <pexpert/pexpert.h>
#include "../../sweet_spmi.h"
#include "board.h"

extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);
extern kern_return_t thread_terminate(thread_t);
extern void sweet_hid_key(int key, int down);
extern void sweet_hid_touch(int finger, int down, int x, int y);
extern int sweet_rpmh_vreg_enable(const char *res, unsigned mv);
void sweet_input_init(void);

/* ---- TLMM (SM8150 pinctrl-msm layout: mux<<2, pull[1:0], drv<<6, oe bit9,
 *      IO reg: in bit0, out bit1; tile bases from mainline sm8150.dtsi). ---- */
#define NEX3_BOARD       sweet_board_get()
#define NEX3_TLMM_NORTH  (NEX3_BOARD->tlmm_north)
#define NEX3_TLMM_SOUTH  (NEX3_BOARD->tlmm_south)
#define NEX3_CFG(pin)    ((uint32_t)(pin) * NEX3_BOARD->gpio_stride)
#define NEX3_IO(pin)     ((uint32_t)(pin) * NEX3_BOARD->gpio_stride + 4u)

#define NEX3_TP_RESET    (NEX3_BOARD->touch_reset)
#define NEX3_TP_SDA      (NEX3_BOARD->touch_sda)
#define NEX3_TP_SCL      (NEX3_BOARD->touch_scl)
#define NEX3_TP_IRQ      (NEX3_BOARD->touch_irq)
#define NEX3_KEY_VOLDOWN (NEX3_BOARD->key_voldown)
#define NEX3_I2C_ADDR    (NEX3_BOARD->touch_i2c_addr)

static vm_offset_t nx_north, nx_south;
static int nx_sleep_chan;

static uint32_t
nx_rd(vm_offset_t base, uint32_t off)
{
	uint32_t v = *(volatile uint32_t *)(base + off);
	__asm__ volatile("dmb oshld" ::: "memory");
	return v;
}

static void
nx_wr(vm_offset_t base, uint32_t off, uint32_t v)
{
	__asm__ volatile("dmb oshst" ::: "memory");
	*(volatile uint32_t *)(base + off) = v;
	__asm__ volatile("dsb osh" ::: "memory");
}

static void
nx_wait_ms(unsigned ms)
{
	uint64_t deadline;
	clock_interval_to_deadline(ms, NSEC_PER_MSEC, &deadline);
	(void)assert_wait_deadline(&nx_sleep_chan, THREAD_UNINT, deadline);
	thread_block(THREAD_CONTINUE_NULL);
}

/* drive a TLMM pin as plain gpio output (function 0, no pull, drv field) */
static void
nx_gpio_out(unsigned pin, bool high, unsigned drv)
{
	uint32_t io = NEX3_IO(pin), v = nx_rd(nx_south, io);
	nx_wr(nx_south, io, high ? (v | 2u) : (v & ~2u));
	uint32_t cfg = nx_rd(nx_south, NEX3_CFG(pin));
	nx_wr(nx_south, NEX3_CFG(pin), ((cfg & ~0x3ffu) | (drv << 6) | (1u << 9)));
}

/* ---- SPMI observer reads (PM8150 @ SID 0): copied from sweet_keys.c ---- */
#define NEX3_SPMI_CORE_PA (NEX3_BOARD->spmi_core)
#define NEX3_SPMI_OBS_PA  (NEX3_BOARD->spmi_observer)
#define NEX3_SPMI_CNFG_PA (NEX3_BOARD->spmi_cnfg)
#define NEX3_NO_APID      0xffffu

static vm_offset_t nx_core, nx_obs, nx_cnfg;
static uint32_t nx_arb_ver, nx_arb_count, nx_last_status;

static uint16_t
nx_find_apid(uint16_t ppid)
{
	uint16_t found = NEX3_NO_APID;
	for (uint32_t i = 0; i < nx_arb_count; ++i) {
		uint32_t map = nx_rd(nx_core, 0x900u + 4u * i);
		if (map == 0 || ((map >> 8) & 0xfffu) != ppid) {
			continue;
		}
		uint32_t owner = nx_rd(nx_cnfg, 0x700u + 4u * i) & 7u;
		if (found == NEX3_NO_APID || owner == 0) {
			found = (uint16_t)i;
		}
	}
	return found;
}

static bool
nx_spmi_read(uint16_t apid, uint16_t addr, uint8_t *out)
{
	if (apid == NEX3_NO_APID) {
		return false;
	}
	uint32_t off = 0x80u * apid;
	uint32_t cmd = (1u << 27) | ((uint32_t)(addr & 0xffu) << 4);
	bool intrs = sweet_spmi_bus_acquire();
	__asm__ volatile("dmb oshst" ::: "memory");
	*(volatile uint32_t *)(nx_obs + off) = cmd;
	__asm__ volatile("dsb osh" ::: "memory");
	for (unsigned i = 0; i < 1000; ++i) {
		nx_last_status = nx_rd(nx_obs, off + 0x08u);
		if (nx_last_status & 1u) {
			if (nx_last_status & 0x0eu) {
				sweet_spmi_bus_release(intrs);
				return false;
			}
			*out = (uint8_t)nx_rd(nx_obs, off + 0x18u);
			sweet_spmi_bus_release(intrs);
			return true;
		}
		delay(1);
	}
	sweet_spmi_bus_release(intrs);
	return false;
}

/* ---- keys ------------------------------------------------------------ */

static void
nx_keys_thread(void *arg, wait_result_t result)
{
	uint16_t apon = nx_find_apid(NEX3_BOARD->key_power_ppid);
	uint16_t agpio1 = nx_find_apid(NEX3_BOARD->key_gpio1_ppid);
	uint16_t agpio6 = nx_find_apid(NEX3_BOARD->key_gpio_ppid);
	int state[4] = {0, 0, 0, 0};
	unsigned errors = 0;
	(void)arg;
	(void)result;
	uint8_t pon = 0, g1 = 0, g6 = 0;
	/* SPMI observer addresses one peripheral by APID and only the low 8 bits
	 * of the register offset; GPIO1 (PPID 0x0c0) and GPIO6 (PPID 0x0c5) are
	 * different APIDs.  stage529 read both through agpio6, so g1 mirrored g6:
	 * pressing vol-up emitted power+vol-up (screenshots!) and real power key
	 * (GPIO1) was never seen. */
	bool okp = nx_spmi_read(apon, NEX3_BOARD->key_pon_reg, &pon);
	bool ok1 = nx_spmi_read(agpio1, NEX3_BOARD->key_gpio1_reg, &g1);
	bool ok6 = nx_spmi_read(agpio6, NEX3_BOARD->key_gpio6_reg, &g6);
	int vd = !(nx_rd(nx_north, NEX3_IO(NEX3_KEY_VOLDOWN)) & 1u);
	uint8_t g1m = 0, g1p = 0, g1e = 0, g6m = 0, g6p = 0, g6e = 0, g1v = 0, g6v = 0;
	bool c1 = nx_spmi_read(agpio1, 0xc040, &g1m) && nx_spmi_read(agpio1, 0xc041, &g1v) &&
	    nx_spmi_read(agpio1, 0xc042, &g1p) && nx_spmi_read(agpio1, 0xc046, &g1e);
	bool c6 = nx_spmi_read(agpio6, 0xc540, &g6m) && nx_spmi_read(agpio6, 0xc541, &g6v) &&
	    nx_spmi_read(agpio6, 0xc542, &g6p) && nx_spmi_read(agpio6, 0xc546, &g6e);
	printf("NEX3 KEYS: pon-apid=%u gpio1-apid=%u gpio6-apid=%u pon=%#x/%d g1=%#x/%d g6=%#x/%d tlmm96-down=%d\n",
	    apon, agpio1, agpio6, pon, okp, g1, ok1, g6, ok6, vd);
	printf("NEX3 KEYS: cfg g1 ok=%d mode=%02x vin=%02x pull=%02x en=%02x | g6 ok=%d mode=%02x vin=%02x pull=%02x en=%02x\n",
	    c1, g1m, g1v, g1p, g1e, c6, g6m, g6v, g6p, g6e);
	uint32_t kpolls = 0;
	for (;;) {
		int now[4];
		okp = nx_spmi_read(apon, NEX3_BOARD->key_pon_reg, &pon);
		ok1 = nx_spmi_read(agpio1, NEX3_BOARD->key_gpio1_reg, &g1);
		ok6 = nx_spmi_read(agpio6, NEX3_BOARD->key_gpio6_reg, &g6);
		/* stage541: NEX3 key wiring decoded from stage540 raw key log:
		 *   physical power key: PON bit0 + bit1 (0x7), GPIO1 stays high
		 *   Action/Jovi button: PON bit0 only (0x5), PM8150 GPIO1 active low
		 *   vol-down:           TLMM GPIO96 active low only (PON bit1 is not
		 *                       a separate volume-down key; it is asserted by
		 *                       the physical power key)
		 *   vol-up:             PM8150 GPIO6 active low
		 * Stage535 treated PON bit0 alone as power and PON bit1 as vol-down,
		 * so physical power emitted power+vol-down together while the custom
		 * button emitted power alone. */
		now[0] = okp && ((pon & 1u) != 0) &&
		         (((pon & 2u) != 0) || (ok1 && (g1 & 1u))); /* physical power */
		now[1] = ok6 && !(g6 & 1u);                  /* vol up */
		now[2] = !(nx_rd(nx_north, NEX3_IO(NEX3_KEY_VOLDOWN)) & 1u); /* vol down */
		now[3] = okp && ok1 && ((pon & 1u) != 0) && ((pon & 2u) == 0) &&
		         !(g1 & 1u);                         /* custom/Action button */
		if (!ok1 || !ok6) {
			if ((errors++ % 250u) == 0) {
				printf("NEX3 KEYS: read error g1-ok=%d g6-ok=%d arb=%#x\n",
				    ok1, ok6, nx_last_status);
			}
		} else {
			errors = 0;
		}
		for (int k = 0; k < 4; ++k) {
			bool valid = (k == 2) ? true : (k == 1) ? ok6 : (k == 3) ? (okp && ok1) : okp;
			if (valid && now[k] != state[k]) {
				state[k] = now[k];
				printf("NEX3 KEYS: key=%d down=%d pon=%#x g1=%#x g6=%#x\n",
				    k, state[k], pon, g1, g6);
				sweet_hid_key(k, state[k]);
			}
		}
		if ((++kpolls % 500u) == 0) {
			printf("NEX3 KEYS: hb polls=%u pon=%#x/%d g1=%#x/%d g6=%#x/%d vd=%d state=%d%d%d%d\n",
			    kpolls, pon, okp, g1, ok1, g6, ok6, vd,
			    state[0], state[1], state[2], state[3]);
		}
		nx_wait_ms(NEX3_BOARD->key_poll_ms);
	}
}

static void
nx_keys_init(void)
{
	thread_t thread;
	int enabled = 1;
	if (PE_parse_boot_argn("nex3keys", &enabled, sizeof(enabled)) && !enabled) {
		printf("NEX3 KEYS: disabled\n");
		return;
	}
	/* TLMM GPIO96: gpio function, pull-up, input */
	nx_wr(nx_north, NEX3_CFG(NEX3_KEY_VOLDOWN), 3u);
	nx_core = ml_io_map(NEX3_SPMI_CORE_PA, 0x2000);
	nx_cnfg = ml_io_map(NEX3_SPMI_CNFG_PA, 0x1000);
	nx_obs = ml_io_map(NEX3_SPMI_OBS_PA, 0x10000);
	if (!nx_core || !nx_cnfg || !nx_obs) {
		printf("NEX3 KEYS: MMIO map failed\n");
		return;
	}
	nx_arb_ver = nx_rd(nx_core, 0);
	nx_arb_count = nx_rd(nx_core, 4) & 0x7ffu;
	printf("NEX3 KEYS: SPMI arb ver=%#x apids=%u tlmm96=%#x io=%#x\n",
	    nx_arb_ver, nx_arb_count,
	    nx_rd(nx_north, NEX3_CFG(NEX3_KEY_VOLDOWN)),
	    nx_rd(nx_north, NEX3_IO(NEX3_KEY_VOLDOWN)));
	/* compact dump of the arbiter map for diagnosis (first 24) */
	printf("NEX3 KEYS: apidmap");
	for (uint32_t i = 0; i < nx_arb_count && i < 24; ++i) {
		printf(" %u:%03x", i, (nx_rd(nx_core, 0x900u + 4u * i) >> 8) & 0xfffu);
	}
	printf("\n");
	kern_return_t kr = kernel_thread_start(nx_keys_thread, NULL, &thread);
	if (kr == KERN_SUCCESS) {
		thread_deallocate(thread);
	} else {
		printf("NEX3 KEYS: thread start failed %d\n", kr);
	}
}

/* ---- touch: bit-banged I2C on TLMM GPIO55/56 ------------------------- */

static unsigned nx_sda, nx_scl;
static unsigned nx_half_us;

static void
bb_drive_low(unsigned pin)
{
	uint32_t io = NEX3_IO(pin);
	nx_wr(nx_south, io, nx_rd(nx_south, io) & ~2u);
	uint32_t cfg = nx_rd(nx_south, NEX3_CFG(pin));
	if (!(cfg & (1u << 9))) {
		nx_wr(nx_south, NEX3_CFG(pin), cfg | (1u << 9));
	}
}

static void
bb_release(unsigned pin)
{
	uint32_t cfg = nx_rd(nx_south, NEX3_CFG(pin));
	if (cfg & (1u << 9)) {
		nx_wr(nx_south, NEX3_CFG(pin), cfg & ~(1u << 9));
	}
}

static int
bb_level(unsigned pin)
{
	return (int)(nx_rd(nx_south, NEX3_IO(pin)) & 1u);
}

static void
bb_wait(void)
{
	delay(nx_half_us);
}

static void
bb_start(void)
{
	bb_release(nx_sda);
	bb_release(nx_scl);
	bb_wait();
	bb_drive_low(nx_sda);
	bb_wait();
	bb_drive_low(nx_scl);
	bb_wait();
}

static void
bb_stop(void)
{
	bb_drive_low(nx_sda);
	bb_wait();
	bb_release(nx_scl);
	bb_wait();
	bb_release(nx_sda);
	bb_wait();
}

static int
bb_write_byte(uint8_t v)
{
	int ack;
	for (int i = 7; i >= 0; --i) {
		if (v & (1u << i)) {
			bb_release(nx_sda);
		} else {
			bb_drive_low(nx_sda);
		}
		bb_wait();
		bb_release(nx_scl);
		bb_wait();
		bb_drive_low(nx_scl);
	}
	bb_wait();
	bb_release(nx_sda);
	bb_wait();
	bb_release(nx_scl);
	bb_wait();
	ack = !bb_level(nx_sda);
	bb_drive_low(nx_scl);
	bb_wait();
	return ack;
}

static uint8_t
bb_read_byte(int ack)
{
	uint8_t v = 0;
	bb_release(nx_sda);
	for (int i = 0; i < 8; ++i) {
		bb_wait();
		bb_release(nx_scl);
		bb_wait();
		v = (uint8_t)((v << 1) | (bb_level(nx_sda) ? 1u : 0u));
		bb_drive_low(nx_scl);
	}
	if (ack) {
		bb_drive_low(nx_sda);
	} else {
		bb_release(nx_sda);
	}
	bb_wait();
	bb_release(nx_scl);
	bb_wait();
	bb_drive_low(nx_scl);
	bb_wait();
	bb_release(nx_sda);
	return v;
}

/* address probe: START, 0x48 write byte, STOP; 0 on ACK */
static int
bb_ping(void)
{
	int ack;
	bb_start();
	ack = bb_write_byte((uint8_t)(NEX3_I2C_ADDR << 1));
	bb_stop();
	return ack ? 0 : -1;
}

/* sec_ts framing: write = [reg, data...] in one message; read = write reg,
 * repeated start, read n bytes. */
static int
sec_write(uint8_t reg, const uint8_t *data, unsigned n)
{
	uint8_t buf[8];
	if (n > 7) {
		return -1;
	}
	buf[0] = reg;
	for (unsigned i = 0; i < n; ++i) {
		buf[1 + i] = data[i];
	}
	bb_start();
	if (!bb_write_byte((uint8_t)(NEX3_I2C_ADDR << 1))) {
		bb_stop();
		return -11;
	}
	for (unsigned i = 0; i < n + 1; ++i) {
		if (!bb_write_byte(buf[i])) {
			bb_stop();
			return -12;
		}
	}
	bb_stop();
	return 0;
}

static int
sec_read(uint8_t reg, uint8_t *out, unsigned n)
{
	bb_start();
	if (!bb_write_byte((uint8_t)(NEX3_I2C_ADDR << 1))) {
		bb_stop();
		return -21;
	}
	if (!bb_write_byte(reg)) {
		bb_stop();
		return -22;
	}
	bb_start();
	if (!bb_write_byte((uint8_t)((NEX3_I2C_ADDR << 1) | 1))) {
		bb_stop();
		return -23;
	}
	for (unsigned i = 0; i < n; ++i) {
		out[i] = bb_read_byte(i + 1 < n);
	}
	bb_stop();
	return 0;
}

static int
sec_read_retry(uint8_t reg, uint8_t *out, unsigned n)
{
	for (int i = 0; i < 3; ++i) {
		int r = sec_read(reg, out, n);
		if (r == 0) {
			return 0;
		}
		delay(NEX3_BOARD->touch_settle_us);
	}
	return sec_read(reg, out, n);
}

static uint8_t nx_touch_events_printed;
static uint32_t nx_touch_coords, nx_touch_errors;
static int nx_touch_maxx, nx_touch_maxy;      /* screen-space max (1079/2255) */
static int nx_touch_rawx = 1439, nx_touch_rawy = 3119; /* chip raw max, panel info overrides */
static int nx_rail_core_rc = -999, nx_rail_avdd_rc = -999;
static int nx_diag_r22, nx_diag_r52, nx_diag_r21, nx_diag_r55, nx_diag_r23, nx_diag_r30, nx_diag_r10;
static unsigned nx_diag_id52 = 0xeeeeee, nx_diag_boot = 0xee, nx_diag_panelx, nx_diag_panely;
static uint8_t nx_touch_last[8];

static void
nx_touch_event(const uint8_t *b)
{
	unsigned eid = b[0] & 3u;
	if (eid == 0) {
		unsigned action = b[0] >> 6;
		unsigned tid = (b[0] >> 2) & 0xfu;
		int rx = ((unsigned)b[1] << 4) | (b[3] >> 4);
		int ry = ((unsigned)b[2] << 4) | (b[3] & 0xfu);
		int x = rx, y = ry;
		if (nx_touch_rawx > 0 && nx_touch_rawy > 0 &&
		    nx_touch_maxx > 0 && nx_touch_maxy > 0) {
			/* chip raw space -> NEX3 panel pixel space expected by SweetHIDTouch */
			x = (int)(((long long)rx * nx_touch_maxx + nx_touch_rawx / 2) / nx_touch_rawx);
			y = (int)(((long long)ry * nx_touch_maxy + nx_touch_rawy / 2) / nx_touch_rawy);
		}
		if (x < 0) x = 0; else if (x > nx_touch_maxx) x = nx_touch_maxx;
		if (y < 0) y = 0; else if (y > nx_touch_maxy) y = nx_touch_maxy;
		if (nx_touch_events_printed < 120) {
			nx_touch_events_printed++;
			printf("NEX3 TOUCH: coord act=%u tid=%u raw=%d,%d -> %d,%d z=%u b=%02x %02x %02x %02x\n",
			    action, tid, rx, ry, x, y, b[6] & 0x3f, b[0], b[1], b[2], b[3]);
		}
		if (tid >= 1 && tid <= 10) {
			int f = (int)tid - 1;
			nx_touch_coords++;
			if (action == 3) {
				sweet_hid_touch(f, 0, x, y);
			} else if (action == 1 || action == 2) {
				sweet_hid_touch(f, 1, x, y);
			}
		}
	} else {
		printf("NEX3 TOUCH: status %02x %02x %02x %02x %02x %02x %02x %02x\n",
		    b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7]);
	}
}

static void
nx_touch_poll(void)
{
	uint8_t ev[8];
	int r = sec_read(0x60, ev, 8);
	if (r != 0) {
		if ((nx_touch_errors++ % 50u) == 0) {
			printf("NEX3 TOUCH: event read rc=%d errs=%u irq-pin=%d\n",
			    r, nx_touch_errors, bb_level(NEX3_TP_IRQ));
		}
		return;
	}
	if (ev[0] == 0) {
		return;
	}
	for (int i = 0; i < 8; ++i) nx_touch_last[i] = ev[i];
	unsigned left = ev[7] & 0x3fu;
	nx_touch_event(ev);
	if (left > 0 && left <= 31) {
		uint8_t more[31 * 8];
		if (sec_read(0x61, more, left * 8u) == 0) {
			for (unsigned i = 0; i < left; ++i) {
				nx_touch_event(&more[i * 8]);
			}
		}
	}
}

static void
nx_touch_thread(void *arg, wait_result_t result)
{
	uint8_t id22[5] = {0}, id52[3] = {0}, integ = 0, boot = 0, tsst[4] = {0};
	uint8_t panel[11] = {0}, rd[4] = {0};
	int r22, r52, r21, r55, raf, r23, r24, r30, r10;
	uint32_t polls = 0;
	(void)arg;
	(void)result;

	/* rails were voted synchronously in nx_touch_init() before GPU/other RPMh users */
	printf("NEX3 TOUCH: rails(core=%d avdd=%d) sda=%d scl=%d irq=%d rst=%d\n",
	    nx_rail_core_rc, nx_rail_avdd_rc,
	    bb_level(NEX3_TP_SDA), bb_level(NEX3_TP_SCL), bb_level(NEX3_TP_IRQ), bb_level(NEX3_TP_RESET));

	/* reset: assert low, wait, release high, wait 140 ms for chip boot */
	nx_gpio_out(NEX3_TP_RESET, false, 3);
	delay(NEX3_BOARD->touch_reset_low_us);
	nx_gpio_out(NEX3_TP_RESET, true, 3);
	delay(NEX3_BOARD->touch_boot_us);

	/* IRQ pin: input, pull-up, 8mA */
	nx_wr(nx_south, NEX3_CFG(NEX3_TP_IRQ), 3u | (3u << 6));
	/* I2C pins: gpio function, pull-up, input (open drain) */
	nx_wr(nx_south, NEX3_CFG(NEX3_TP_SDA), 3u);
	nx_wr(nx_south, NEX3_CFG(NEX3_TP_SCL), 3u);
	delay(NEX3_BOARD->touch_settle_us);

	printf("NEX3 TOUCH: pins gpio55=%d gpio56=%d gpio122(irq)=%d gpio54(rst)=%d cfg55=%#x cfg56=%#x\n",
	    bb_level(NEX3_TP_SDA), bb_level(NEX3_TP_SCL), bb_level(NEX3_TP_IRQ), bb_level(NEX3_TP_RESET),
	    nx_rd(nx_south, NEX3_CFG(NEX3_TP_SDA)), nx_rd(nx_south, NEX3_CFG(NEX3_TP_SCL)));

	/* find which pin is SDA / SCL by pinging 0x48 in both orientations */
	int tried_other = 0, acked = 0;
	unsigned sda0 = nx_sda, scl0 = nx_scl;
	for (int attempt = 0; attempt < 24 && !acked; ++attempt) {
		int pr = bb_ping();
		if (pr == 0) {
			acked = 1;
			break;
		}
		if (attempt == 4 && !tried_other) {
			tried_other = 1;
			unsigned t = nx_sda; nx_sda = nx_scl; nx_scl = t;
			delay(NEX3_BOARD->touch_ping_swap_us);
		}
		delay(NEX3_BOARD->touch_ping_retry_us);
	}
	printf("NEX3 TOUCH: ping ack=%d sda=%u scl=%u tried_other=%d\n",
	    acked, nx_sda, nx_scl, tried_other);
	if (!acked) {
		nx_sda = sda0;
		nx_scl = scl0;
	}

	id22[0] = 0xee;
	r22 = sec_read_retry(0x22, id22, 5);
	nx_diag_r22 = r22;
	printf("NEX3 TOUCH: probe sda=%u scl=%u rc=%d id22=%02x %02x %02x %02x %02x\n",
	    nx_sda, nx_scl, r22, id22[0], id22[1], id22[2], id22[3], id22[4]);

	/* dump what the chip answers regardless of whether 0x22 worked */
	id52[0] = 0xee;
	r52 = sec_read_retry(0x52, id52, 3);
	integ = 0xee;
	r21 = sec_read_retry(0x21, &integ, 1);
	boot = 0xee;
	r55 = sec_read_retry(0x55, &boot, 1);
	raf = sec_read_retry(0xaf, tsst, 4);
	nx_diag_r52 = r52; nx_diag_r21 = r21; nx_diag_r55 = r55;
	nx_diag_id52 = ((unsigned)id52[0] << 16) | ((unsigned)id52[1] << 8) | id52[2];
	nx_diag_boot = boot;
	printf("NEX3 TOUCH: id52 rc=%d %02x %02x %02x | integ rc=%d %02x | boot rc=%d %02x | ts rc=%d %02x %02x %02x %02x\n",
	    r52, id52[0], id52[1], id52[2], r21, integ, r55, boot,
	    raf, tsst[0], tsst[1], tsst[2], tsst[3]);
	r23 = sec_read_retry(0x23, panel, 11);
	nx_diag_r23 = r23;
	nx_diag_panelx = ((unsigned)panel[0] << 8) | panel[1];
	nx_diag_panely = ((unsigned)panel[2] << 8) | panel[3];
	printf("NEX3 TOUCH: panel rc=%d rX=%u rY=%u nTX=%u nRX=%u raw %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x %02x\n",
	    r23, ((unsigned)panel[0] << 8) | panel[1], ((unsigned)panel[2] << 8) | panel[3],
	    panel[8], panel[9], panel[0], panel[1], panel[2], panel[3], panel[4],
	    panel[5], panel[6], panel[7], panel[8], panel[9], panel[10]);
	r24 = sec_read_retry(0x24, rd, 4);
	printf("NEX3 TOUCH: core-config rc=%d %02x %02x %02x %02x\n",
	    r24, rd[0], rd[1], rd[2], rd[3]);

	if (r23 == 0 && nx_diag_panelx > 0 && nx_diag_panely > 0) {
		nx_touch_rawx = (int)nx_diag_panelx;
		nx_touch_rawy = (int)nx_diag_panely;
	}
	printf("NEX3 TOUCH: coords raw=%dx%d screen=%dx%d\n",
	    nx_touch_rawx + 1, nx_touch_rawy + 1, nx_touch_maxx + 1, nx_touch_maxy + 1);

	/* enable touch reporting: TOUCH only (mainline S6SY761_MASK_TOUCH = BIT(0)), sense on */
	uint8_t tf[2] = {0x01, 0x00};
	r30 = sec_write(0x30, tf, 2);
	nx_diag_r30 = r30;
	r10 = sec_write(0x10, NULL, 0);
	nx_diag_r10 = r10;
	printf("NEX3 TOUCH: set func rc=%d sense_on rc=%d; polling\n", r30, r10);

	for (;;) {
		nx_touch_poll();
		if ((++polls % 500u) == 0) {
			printf("NEX3 TOUCH: hb polls=%u coords=%u errs=%u irq=%d lines=%d%d%d rail=%d/%d probe=%d/%d/%d/%d id52=%06x boot=%02x panel=%ux%u set=%d/%d last=%02x%02x%02x%02x%02x%02x%02x%02x\n",
			    polls, nx_touch_coords, nx_touch_errors, bb_level(NEX3_TP_IRQ),
			    bb_level(NEX3_TP_SDA), bb_level(NEX3_TP_SCL), bb_level(NEX3_TP_RESET),
			    nx_rail_core_rc, nx_rail_avdd_rc,
			    nx_diag_r22, nx_diag_r52, nx_diag_r55, nx_diag_r23,
			    nx_diag_id52, nx_diag_boot, nx_diag_panelx, nx_diag_panely,
			    nx_diag_r30, nx_diag_r10,
			    nx_touch_last[0], nx_touch_last[1], nx_touch_last[2], nx_touch_last[3],
			    nx_touch_last[4], nx_touch_last[5], nx_touch_last[6], nx_touch_last[7]);
		}
		nx_wait_ms(NEX3_BOARD->touch_poll_ms);
	}
	(void)thread_terminate;
}

static void
nx_touch_init(void)
{
	thread_t thread;
	int enabled = 1;
	if (PE_parse_boot_argn("nex3touch", &enabled, sizeof(enabled)) && !enabled) {
		printf("NEX3 TOUCH: disabled\n");
		return;
	}
	nx_sda = NEX3_BOARD->touch_sda;
	nx_scl = NEX3_BOARD->touch_scl;
	nx_touch_maxx = NEX3_BOARD->touch_max_x;
	nx_touch_maxy = NEX3_BOARD->touch_max_y;
	/* Vote touch rails here, synchronously, before the GPU thread can race the
	 * single RPMh TCS lock.  The old in-thread calls got EBUSY and left the
	 * Y761 unpowered (SDA/SCL/IRQ clamped low, all-zero reads). */
	for (int i = 0; i < 200; ++i) {
		nx_rail_core_rc = sweet_rpmh_vreg_enable(NEX3_BOARD->touch_rail_core,
		    NEX3_BOARD->touch_rail_core_mv);
		if (nx_rail_core_rc != EBUSY) break;
		delay(5000);
	}
	for (int i = 0; i < 200; ++i) {
		nx_rail_avdd_rc = sweet_rpmh_vreg_enable(NEX3_BOARD->touch_rail_avdd,
		    NEX3_BOARD->touch_rail_avdd_mv);
		if (nx_rail_avdd_rc != EBUSY) break;
		delay(5000);
	}
	printf("NEX3 TOUCH: rpmh rails core(%s)=%d avdd(%s)=%d\n",
	    NEX3_BOARD->touch_rail_core, nx_rail_core_rc,
	    NEX3_BOARD->touch_rail_avdd, nx_rail_avdd_rc);
	if (!(PE_parse_boot_argn("nex3half", &nx_half_us, sizeof(nx_half_us)) &&
	      nx_half_us > 0 && nx_half_us <= 100)) {
		nx_half_us = NEX3_BOARD->touch_half_us;
	}
	int swap = 0;
	if (PE_parse_boot_argn("nex3swap", &swap, sizeof(swap)) && swap) {
		nx_sda = NEX3_TP_SCL;
		nx_scl = NEX3_TP_SDA;
	}
	kern_return_t kr = kernel_thread_start(nx_touch_thread, NULL, &thread);
	if (kr == KERN_SUCCESS) {
		thread_deallocate(thread);
	} else {
		printf("NEX3 TOUCH: thread start failed %d\n", kr);
	}
}

void
sweet_input_init(void)
{
	int enabled = 0;
	if (!PE_parse_boot_argn("nex3input", &enabled, sizeof(enabled)) || !enabled) {
		return;
	}
	printf("SWEET BOARD input: NEX3 Y761 touch + PM8150/TLMM keys (half=%u us)\n",
	    nx_half_us);
	nx_south = ml_io_map(NEX3_TLMM_SOUTH, 0x100000);
	nx_north = ml_io_map(NEX3_TLMM_NORTH, 0x100000);
	if (!nx_south || !nx_north) {
		printf("NEX3 INPUT: TLMM map failed\n");
		return;
	}
	nx_touch_init();
	nx_keys_init();
}
#endif /* ARM64_BOARD_CONFIG_SWEET */
