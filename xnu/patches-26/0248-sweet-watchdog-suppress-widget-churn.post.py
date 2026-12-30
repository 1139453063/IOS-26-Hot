#!/usr/bin/env python3
"""0248: stop the widget/extension watchdog-kill relaunch churn completely.

stage545 stayed GPU-alive for 900+ s (9000+ fences, no SMMU fault), but UI under continuous
swipe was still ~15-20 fps.  backboardd only submitted ~20 frames/s while the GPU was 13% busy
(mean 6 ms, longest 9 ms), so the GPU is not the limit: the CPU side is.  Logs still show
59 OS_REASON_WATCHDOG kills in 850 s (35 grace + 25 allowed), each one relaunching a Widget/
Extension and re-importing its textures.  The pre-stage543 kernel suppressed all watchdog kills
and was the build that verified 60 fps; 0220 narrowed it to core daemons and the churn returned.

Restore the blanket suppression (with a distinct log tag) before 0220's core-only block; 0245's
graced ALLOW code remains in the file but is now unreachable for OS_REASON_WATCHDOG.
"""
from pathlib import Path
p = Path("bsd/kern/kern_sig.c")
s = p.read_text()
if "WATCHDOG-KILL-SUPPRESS-ALL-0248" in s:
    print("0248: already patched")
    raise SystemExit(0)
anchor = "\t/* WATCHDOG-KILL-SUPPRESS-CORE-ONLY: keep only core UI daemons alive */\n"
if s.count(anchor) != 1:
    raise SystemExit(f"0248: anchor count={s.count(anchor)}")
ins = '''	/* WATCHDOG-KILL-SUPPRESS-ALL-0248: keep slow Widget/Extension jobs alive; killing them
	 * only relaunches the same work and burns the CPU that the UI needs. */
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
s = s.replace(anchor, ins + anchor, 1)
p.write_text(s)
print("0248: blanket watchdog kill suppression restored")
