/*
 * SWEET board init table.
 *
 * All board drivers are started from here, in order, instead of being
 * scattered through sweet_ufs.c / boot arguments.  A driver decides for
 * itself whether it has anything to do (boot args / board features).
 */
#include <sys/param.h>
#include <sys/systm.h>
#include <pexpert/pexpert.h>

#include "board.h"

extern void sweet_input_init(void);
extern void sweet_display_init(void);

struct sweet_board_driver {
	const char *name;
	void (*init)(void);
};

static const struct sweet_board_driver sweet_board_drivers[] = {
	{ "input", sweet_input_init },
	{ "display", sweet_display_init },
};

const struct sweet_board *
sweet_board_get(void)
{
	return &sweet_board_data;
}

void
sweet_board_init(void)
{
	const struct sweet_board *b = sweet_board_get();

	printf("SWEET BOARD: %s (%s, %s) drivers=%u\n", b->name, b->description,
	    b->soc, (unsigned)(sizeof(sweet_board_drivers) / sizeof(sweet_board_drivers[0])));
	for (unsigned i = 0; i < sizeof(sweet_board_drivers) / sizeof(sweet_board_drivers[0]); i++) {
		printf("SWEET BOARD: init %s\n", sweet_board_drivers[i].name);
		sweet_board_drivers[i].init();
	}
}
