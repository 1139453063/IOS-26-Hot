#!/usr/bin/env python3
"""0218: on SIGKILL to lsd, dump user stacks via sweet_sample_task so we can see
the exact user caller that kills lsd."""
from pathlib import Path
p = Path("bsd/kern/kern_sig.c")
s = p.read_text()
if "SIGDIAG-BT" in s:
    print("0218: already patched")
    raise SystemExit(0)
anchor = '''		printf("SIGDIAG: target=%s[%d] sender=%s[%d] ns=%d code=0x%llx flavor=0x%x\\n",
		    p->p_name, proc_getpid(p),
		    (sig_snd != PROC_NULL) ? sig_snd->p_name : "kernel",
		    (sig_snd != PROC_NULL) ? proc_getpid(sig_snd) : 0,
		    sig_ns, sig_code, flavor);
'''
repl = anchor + '''		/* SIGDIAG-BT: dump user stacks for lsd kills */
		if (strncmp(p->p_name, "lsd", 3) == 0) {
			extern void sweet_sample_task(const char *name, int pid, task_t task);
			sweet_sample_task("SIGDIAG", proc_getpid(p), proc_task(p));
		}
'''
if s.count(anchor) != 1:
    raise SystemExit("0218: anchor count=%d" % s.count(anchor))
s = s.replace(anchor, repl, 1)
p.write_text(s)
print("0218: patched")
