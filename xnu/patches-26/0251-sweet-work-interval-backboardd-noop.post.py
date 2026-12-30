#!/usr/bin/env python3
"""0251: diagnose/benchmark work_interval_ctl cost for backboardd.

SMP samples during active swipe twice caught backboardd's display/vsync thread
inside ___work_interval_ctl + 8 (IOMFBDisplay::begin_work_interval <- render_for_time
<- IOMFBDisplay::vsync_callback). The syscall appears to consume a large part of
each 33ms frame. Boot arg sweetwinoop=1 makes work_interval_ctl an immediate
success no-op for backboardd only, and logs per-op call counts (1/s) to klog so we
can tell whether it is one slow operation, a blocking op, or a retry loop.
"""
from pathlib import Path

p = Path("bsd/kern/sys_work_interval.c")
s = p.read_text()
if "SWEET_WI_NOOP_DIAG" in s:
    print("0251: already patched")
    raise SystemExit(0)


def one_replace(old, new, tag):
    global s
    n = s.count(old)
    if n != 1:
        raise SystemExit("0251: %s count=%d" % (tag, n))
    s = s.replace(old, new, 1)


one_replace(
    "#include <sys/priv.h>\n",
    "#include <sys/priv.h>\n"
    "#include <sys/proc.h>\n"
    "#include <kern/clock.h>\n"
    "#include <pexpert/pexpert.h>\n",
    "includes")

one_replace(
    "int\nwork_interval_ctl(__unused proc_t p, struct work_interval_ctl_args *uap,",
    "/* SWEET_WI_NOOP_DIAG: per-op counters and optional backboardd bypass. */\n"
    "#define SWEET_WI_MAX_OP 16\n"
    "static int sweet_wi_noop = -1;\n"
    "static uint64_t sweet_wi_calls[SWEET_WI_MAX_OP];\n"
    "static uint64_t sweet_wi_last_ns;\n"
    "static uint64_t\n"
    "sweet_wi_ns(void)\n"
    "{\n"
    "\tuint64_t ns = 0;\n"
    "\tabsolutetime_to_nanoseconds(mach_absolute_time(), &ns);\n"
    "\treturn ns;\n"
    "}\n"
    "\n"
    "int\nwork_interval_ctl(__unused proc_t p, struct work_interval_ctl_args *uap,",
    "globals")

one_replace(
    "\tmach_port_name_t port_name;\n"
    "\n"
    "\tswitch (operation) {",
    "\tmach_port_name_t port_name;\n"
    "\tuint64_t wi_now;\n"
    "\tchar wi_name[20];\n"
    "\n"
    "\tif (sweet_wi_noop < 0) {\n"
    "\t\tint v = 0;\n"
    "\t\tPE_parse_boot_argn(\"sweetwinoop\", &v, sizeof(v));\n"
    "\t\tsweet_wi_noop = v;\n"
    "\t}\n"
    "\tproc_selfname(wi_name, sizeof(wi_name));\n"
    "\tif (sweet_wi_noop && strcmp(wi_name, \"backboardd\") == 0) {\n"
    "\t\tuint64_t i;\n"
    "\t\tif (operation < SWEET_WI_MAX_OP) {\n"
    "\t\t\tsweet_wi_calls[operation]++;\n"
    "\t\t}\n"
    "\t\twi_now = sweet_wi_ns();\n"
    "\t\tif (sweet_wi_last_ns == 0) {\n"
    "\t\t\tsweet_wi_last_ns = wi_now;\n"
    "\t\t} else if (wi_now - sweet_wi_last_ns >= 1000000000ULL) {\n"
    "\t\t\tsweet_wi_last_ns = wi_now;\n"
    "\t\t\tprintf(\"SWEET WI: backboardd noop calls op0=%llu op1=%llu op2=%llu op3=%llu op4=%llu op5=%llu op6=%llu op7=%llu op8=%llu op9=%llu op10=%llu op11=%llu other=%llu\\n\",\n"
    "\t\t\t    sweet_wi_calls[0], sweet_wi_calls[1], sweet_wi_calls[2],\n"
    "\t\t\t    sweet_wi_calls[3], sweet_wi_calls[4], sweet_wi_calls[5],\n"
    "\t\t\t    sweet_wi_calls[6], sweet_wi_calls[7], sweet_wi_calls[8],\n"
    "\t\t\t    sweet_wi_calls[9], sweet_wi_calls[10], sweet_wi_calls[11],\n"
    "\t\t\t    sweet_wi_calls[12]);\n"
    "\t\t\tfor (i = 0; i < SWEET_WI_MAX_OP; i++) {\n"
    "\t\t\t\tsweet_wi_calls[i] = 0;\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t\treturn 0;\n"
    "\t}\n"
    "\n"
    "\tswitch (operation) {",
    "noop")
p.write_text(s)
print("0251: patched")
