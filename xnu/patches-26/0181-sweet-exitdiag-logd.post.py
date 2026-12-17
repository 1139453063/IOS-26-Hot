#!/usr/bin/env python3
"""0181: EXITDIAG -- print exit status/reason for logd and xpcproxy.

k41 run: launchd gets past the lockdown sysctl abort and spawns the early
daemons (homed, configd, wifid, bluetoothd, tccd, healthd...).  From about
t=64s the EXECDIAG stream turns into an endless loop of
  EXECDIAG: /usr/libexec/xpcproxy ... exec xpcproxy
  EXECDIAG: /usr/libexec/logd size=304560 ... exec logd
i.e. logd gets re-spawned over and over (crash loop).  Add a printf in
proc_prepareexit() for logd / xpcproxy showing rv (sig/exit code), csflags
and the os_reason namespace/code so the next run shows why logd dies.
"""
import pathlib
import sys

p = pathlib.Path("bsd/kern/kern_exit.c")
if not p.exists():
    print(f"0181: missing {p}")
    sys.exit(1)
s = p.read_text()
if "EXITDIAG" in s:
    print("0181: already patched")
    sys.exit(0)

anchor = "\tif (p->p_crash_behavior != 0 || p == initproc) {\n\t\tproc_handle_critical_exit(p, rv);\n\t}\n"
if s.count(anchor) != 1:
    print("0181: anchor not found / not unique", s.count(anchor))
    sys.exit(1)

code = r'''	/* 0181: EXITDIAG for logd / xpcproxy exits */
	if (strncmp(p->p_name, "logd", 5) == 0 || strncmp(p->p_name, "xpcproxy", 9) == 0) {
		int diag_ns = -1;
		unsigned long long diag_code = 0;
		if (p->p_exit_reason != OS_REASON_NULL) {
			diag_ns = p->p_exit_reason->osr_namespace;
			diag_code = p->p_exit_reason->osr_code;
		}
		printf("EXITDIAG: %s[%d] rv=%d sig=%d exit=%d csflags=0x%x ns=%d code=0x%llx\n",
		    p->p_name, proc_getpid(p), rv, WTERMSIG(rv), WEXITSTATUS(rv),
		    proc_getcsflags(p), diag_ns, diag_code);
	}

'''
s = s.replace(anchor, code + anchor, 1)
p.write_text(s)
print(f"0181: patched {p}")
print("0181: done")