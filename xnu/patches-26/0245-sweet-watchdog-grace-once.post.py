#!/usr/bin/env python3
"""0245: give a non-core process one extra 10 s watchdog window before SIGKILL.

stage543 logs show 70+ Widget/WidgetRenderer launches and 40+ kills in ~300 s: each extension
misses the 10 s scene-create watchdog, gets SIGKILLed, and RunningBoard/SpringBoard rebuilds
its widgets (backboardd re-imports textures, iconservicesagent churns icons), which both
starves the UI and feeds the SMMU/GPU reset path.  The old blanket suppression in 0220 let truly
hung widgets live forever and stalled SpringBoard; core-only kills (current) let every slow
extension die and relaunch in a loop.

Grace exactly one watchdog kill per pid: the same pid's next watchdog SIGKILL is allowed
through, so a really hung extension still dies (~20 s), while one that only needs a little
longer to finish its first scene/Metal setup survives and stops the churn.
"""
from pathlib import Path

p = Path("bsd/kern/kern_sig.c")
s = p.read_text()
old = '''		printf("SIGRES: ALLOW WATCHDOG KILL target=%s[%d] sender=%s[%d] ns=%d code=0x%llx\\n",
		    p->p_name, proc_getpid(p),
		    current_proc()->p_name, proc_getpid(current_proc()),
		    signal_reason->osr_namespace, signal_reason->osr_code);
'''
new = '''		/* WATCHDOG-GRACE-ONCE: one extra 10 s window per pid, then let the next kill through. */
		static pid_t graced_pids[64];
		static unsigned graced_next;
		pid_t tpid = proc_getpid(p);
		bool was_graced = false;
		for (unsigned gi = 0; gi < 64; gi++) {
			if (graced_pids[gi] == tpid) {
				was_graced = true;
				break;
			}
		}
		if (!was_graced) {
			graced_pids[graced_next++ & 63] = tpid;
			printf("SIGRES: GRACE WATCHDOG KILL target=%s[%d] sender=%s[%d] ns=%d code=0x%llx\\n",
			    p->p_name, tpid, current_proc()->p_name, proc_getpid(current_proc()),
			    signal_reason->osr_namespace, signal_reason->osr_code);
			os_reason_free(signal_reason);
			return;
		}
		printf("SIGRES: ALLOW WATCHDOG KILL target=%s[%d] sender=%s[%d] ns=%d code=0x%llx\\n",
		    p->p_name, tpid, current_proc()->p_name, proc_getpid(current_proc()),
		    signal_reason->osr_namespace, signal_reason->osr_code);
'''
if "WATCHDOG-GRACE-ONCE" in s:
    print("0245: already patched")
    raise SystemExit(0)
if s.count(old) != 1:
    raise SystemExit("0245: anchor count=%d" % s.count(old))
p.write_text(s.replace(old, new, 1))
print("0245: kern_sig.c patched (one watchdog grace per pid)")