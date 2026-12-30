#!/usr/bin/env python3
"""0220: limit OS_REASON_WATCHDOG SIGKILL suppression to the core UI daemons.

Originally suppressed every watchdog kill during bring-up because backboardd
blocked >30 s in CA shader warmup.  That leaves hung Widget/Extension jobs
alive forever: RunningBoard keeps waiting for their scenes/checkins and
SpringBoard's main thread stalls on the home screen (observed: dozens of
`SIGRES: SUPPRESS WATCHDOG KILL target=*Widget*` per minute, swaps stop while
swiping).  Keep only SpringBoard/backboardd/lsd/RunningBoard/watchdogd alive;
let normal watchdog kills take their course so hung widgets/extensions are
torn down and relaunched by RunningBoard.
"""
from pathlib import Path
p = Path("bsd/kern/kern_sig.c")
s = p.read_text()
if "WATCHDOG-KILL-SUPPRESS-CORE-ONLY" in s:
    print("0220: already patched")
    raise SystemExit(0)
# Remove the old blanket suppression block if present, then insert the new one.
old = '''	/* WATCHDOG-KILL-SUPPRESS: ignore OS_REASON_WATCHDOG kills during bring-up */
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
if old in s:
    s = s.replace(old, "", 1)
anchor = '''	if ((u_int)signum >= NSIG || signum == 0) {
		panic("psignal: bad signal number %d", signum);
	}
'''
if s.count(anchor) != 1:
    raise SystemExit("0220: anchor count=%d" % s.count(anchor))
ins = '''	/* WATCHDOG-KILL-SUPPRESS-CORE-ONLY: keep only core UI daemons alive */
	if (signum == SIGKILL && signal_reason != NULL && p != PROC_NULL &&
	    signal_reason->osr_namespace == OS_REASON_WATCHDOG) {
		const char *pn = p->p_name;
		bool core = (strncmp(pn, "SpringBoard", 11) == 0 ||
		    strncmp(pn, "backboardd", 10) == 0 ||
		    strncmp(pn, "lsd", 3) == 0 ||
		    strncmp(pn, "RunningBoard", 12) == 0 ||
		    strncmp(pn, "watchdogd", 9) == 0);
		if (core) {
			printf("SIGRES: KEEP CORE WATCHDOG KILL target=%s[%d] sender=%s[%d] ns=%d code=0x%llx\\n",
			    p->p_name, proc_getpid(p),
			    current_proc()->p_name, proc_getpid(current_proc()),
			    signal_reason->osr_namespace, signal_reason->osr_code);
			os_reason_free(signal_reason);
			return;
		}
		printf("SIGRES: ALLOW WATCHDOG KILL target=%s[%d] sender=%s[%d] ns=%d code=0x%llx\\n",
		    p->p_name, proc_getpid(p),
		    current_proc()->p_name, proc_getpid(current_proc()),
		    signal_reason->osr_namespace, signal_reason->osr_code);
	}

'''
s = s.replace(anchor, anchor + ins, 1)
p.write_text(s)
print("0220: patched kern_sig.c (core-only watchdog suppression)")
