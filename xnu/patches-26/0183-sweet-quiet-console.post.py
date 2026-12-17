#!/usr/bin/env python3
"""Quiet the console so SpringBoard's UI is not overwritten by debug streams.

Routes silenced (in vprintf_internal, the funnel for printf/kprintf):
  prefixes: EXECDIAG / EXITDIAG (0160, 0181), NEX3 ... (0182),
            SWEET HID: touch ... (defensive), exec <name> (0042 short exec log)
  exact:    " %02x" and "\n"  (leftover fragments of 0160's EXECDIAG header dump:
            its first printf is filtered by prefix, but the byte-loop and the
            trailing newline use their own format strings)
IOLog console output (SweetHID touch tracing etc.) is suppressed separately
with boot-arg serial=0x11 (SERIALMODE_OUTPUT|SERIALMODE_NO_IOLOG).

Run with boot-arg `sweetdiag=1` to disable the filter for debugging.
"""
from pathlib import Path

p = Path("osfmk/kern/printf.c")
s = p.read_text()

anchor = """__printflike(1, 0)
static int
vprintf_internal(const char *fmt, va_list ap_in, void *caller)
{
	if (fmt) {
		struct console_printbuf_state info_data;
"""
assert s.count(anchor) == 1, "vprintf_internal anchor not unique"

helper = """#if defined(ARM64_BOARD_CONFIG_SWEET)
extern boolean_t PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_len);

static int
sweet_streq(const char *a, const char *b)
{
	while (*a && *a == *b) {
		a++;
		b++;
	}
	return *a == *b;
}

static int
sweet_quiet_fmt(const char *s)
{
	static const char *const noisy_prefix[] = {
		"EXECDIAG", "EXITDIAG", "NEX3 ", "SWEET HID: touch", "exec ",
	};
	static const char *const noisy_exact[] = {
		" %02x", "\\n",
	};
	for (unsigned int i = 0; i < sizeof(noisy_prefix) / sizeof(noisy_prefix[0]); i++) {
		const char *p = noisy_prefix[i];
		const char *q = s;

		while (*p && *q == *p) {
			q++;
			p++;
		}
		if (*p == 0) {
			return 1;
		}
	}
	for (unsigned int i = 0; i < sizeof(noisy_exact) / sizeof(noisy_exact[0]); i++) {
		if (sweet_streq(s, noisy_exact[i])) {
			return 1;
		}
	}
	return 0;
}

static int
sweet_quiet_console(void)
{
	static int sw = -1;

	if (sw < 0) {
		int v = 0;

		sw = 1;
		if (PE_parse_boot_argn("sweetdiag", &v, sizeof(v)) && v) {
			sw = 0;
		}
	}
	return sw;
}
#endif

"""

replacement = helper + """__printflike(1, 0)
static int
vprintf_internal(const char *fmt, va_list ap_in, void *caller)
{
	if (fmt) {
#if defined(ARM64_BOARD_CONFIG_SWEET)
		if (sweet_quiet_console() && sweet_quiet_fmt(fmt)) {
			return 0;
		}
#endif
		struct console_printbuf_state info_data;
"""

s = s.replace(anchor, replacement, 1)

p.write_text(s)
print("printf.c: sweet quiet console filter staged (v2)")