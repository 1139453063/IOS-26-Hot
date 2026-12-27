#!/usr/bin/env python3
"""0220: suppress OS_REASON_WATCHDOG SIGKILL during bring-up.
backboardd blocks in CA MetalContext::warmup_shaders > 30s, so it cannot answer
watchdogd pings yet; watchdogd then kills it every ~40s. Ignore watchdog kills
so warmup can finish (and after warmup the normal checkin can resume)."""
from pathlib import Path
p = Path("bsd/kern/kern_sig.c")
s = p.read_text()
if "WATCHDOG-KILL-SUPPRESS" in s:
    print("0220: already patched")
    raise SystemExit(0)
anchor = '''	if ((u_int)signum >= NSIG || signum == 0) {
		panic("psignal: bad signal number %d", signum);
	}
'''
if s.count(anchor) != 1:
    raise SystemExit("0220: anchor count=%d" % s.count(anchor))
ins = '''	/* WATCHDOG-KILL-SUPPRESS: ignore OS_REASON_WATCHDOG kills during bring-up */
	if (signum == SIGKILL && signal_reason != NULL && p != PROC_NULL &&
	    signal_reason->osr_namespace == OS_REASON_WATCHDOG) {
		printf("SIGRES: SUPPRESS WATCHDOG KILL target=%s[%d] sender=%s[%d] ns=%d code=0x%llx\\n",
		    p->p_name, proc_getpid(p),
		    current_proc()->p_name, proc_getpid(current_proc()),
		    signal_reason->osr_namespace, signal_reason->osr_code);
		os_reason_free(signal_reason);
		return;
	}

'''
s = s.replace(anchor, anchor + ins, 1)
p.write_text(s)
print("0220: patched kern_sig.c")
