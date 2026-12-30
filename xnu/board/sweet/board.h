/*
 * SWEET board package (vivo NEX 3 / V1923A, SM8150).
 *
 * Board drivers only describe behaviour; addresses, pins, rails and timings
 * live in board.dts / soc.dtsi and are generated into board_data.h at build
 * time (same idea as ios-hyper drivers/board + arch/.../dts).
 */
#ifndef _SWEET_BOARD_H
#define _SWEET_BOARD_H

#include <sys/types.h>

struct sweet_board {
	const char *name;
	const char *description;
	const char *soc;

	/* soc.dtsi: tlmm { } */
	uint32_t tlmm_north;
	uint32_t tlmm_south;
	uint32_t gpio_stride;

	/* soc.dtsi: spmi { } */
	uint32_t spmi_core;
	uint32_t spmi_cnfg;
	uint32_t spmi_observer;

	/* board.dts: input { } */
	uint32_t touch_i2c_addr;
	uint32_t touch_reset;
	uint32_t touch_sda;
	uint32_t touch_scl;
	uint32_t touch_irq;
	uint32_t key_voldown;

	const char *touch_rail_core;
	uint32_t touch_rail_core_mv;
	const char *touch_rail_avdd;
	uint32_t touch_rail_avdd_mv;

	uint32_t touch_half_us;
	uint32_t touch_reset_low_us;
	uint32_t touch_boot_us;
	uint32_t touch_settle_us;
	uint32_t touch_ping_swap_us;
	uint32_t touch_ping_retry_us;
	uint32_t touch_poll_ms;
	uint32_t touch_max_x;
	uint32_t touch_max_y;

	uint32_t key_power_ppid;
	uint32_t key_gpio1_ppid;
	uint32_t key_gpio_ppid;
	uint32_t key_pon_reg;
	uint32_t key_gpio1_reg;
	uint32_t key_gpio6_reg;
	uint32_t key_poll_ms;

	/* soc.dtsi display { } + board.dts display { } */
	uint32_t disp_mdp_phys;
	uint32_t disp_smmu_phys;
	uint32_t disp_dsi_phys;
	uint32_t disp_panel_w;
	uint32_t disp_panel_h;
	uint32_t disp_panel_bl_min;
	uint32_t disp_panel_bl_max;
	uint32_t disp_panel_bl_bytes;
	uint32_t disp_panel_bl_msb;
};

const struct sweet_board *sweet_board_get(void);
void sweet_board_init(void);

#endif /* _SWEET_BOARD_H */
