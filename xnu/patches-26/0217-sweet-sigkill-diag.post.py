#!/usr/bin/env python3
"""0217: log SIGKILL sender/target/reason for lsd/SpringBoard/backboardd and
include lsd in EXITDIAG so we can see who terminates lsd after ~0.4s."""
from pathlib import Path

# --- kern_sig.c: SIGDIAG in psignal_internal ---
p = Path("bsd/kern/kern_sig.c")
s = p.read_text()
if "SIGDIAG:" in s:
    print("0217: kern_sig.c already patched")
else:
    anchor = '''	if ((u_int)signum >= NSIG || signum == 0) {
		panic("psignal: bad signal number %d", signum);
	}
'''
    if s.count(anchor) != 1:
        raise SystemExit("0217: kern_sig anchor count=%d" % s.count(anchor))
    code = r'''	/* 0217: SIGKILL diag for key daemons */
	if (signum == SIGKILL && p != PROC_NULL &&
	    (strncmp(p->p_name, "lsd", 3) == 0 ||
	     strncmp(p->p_name, "SpringBoard", 11) == 0 ||
	     strncmp(p->p_name, "backboardd", 10) == 0)) {
		proc_t sig_snd = current_proc();
		int sig_ns = -1;
		unsigned long long sig_code = 0;
		if (signal_reason != NULL) {
			sig_ns = signal_reason->osr_namespace;
			sig_code = signal_reason->osr_code;
		}
		printf("SIGDIAG: target=%s[%d] sender=%s[%d] ns=%d code=0x%llx flavor=0x%x\n",
		    p->p_name, proc_getpid(p),
		    (sig_snd != PROC_NULL) ? sig_snd->p_name : "kernel",
		    (sig_snd != PROC_NULL) ? proc_getpid(sig_snd) : 0,
		    sig_ns, sig_code, flavor);
	}

'''
    s = s.replace(anchor, anchor + code, 1)
    p.write_text(s)
    print("0217: kern_sig.c patched")

# --- kern_exit.c: include lsd in EXITDIAG condition ---
p = Path("bsd/kern/kern_exit.c")
s = p.read_text()
old = 'strncmp(p->p_name, "logd", 5) == 0 || strncmp(p->p_name, "xpcproxy", 9) == 0'
new = 'strncmp(p->p_name, "logd", 5) == 0 || strncmp(p->p_name, "xpcproxy", 9) == 0 || strncmp(p->p_name, "lsd", 3) == 0'
if old not in s:
    if new in s:
        print("0217: kern_exit.c already patched")
    else:
        raise SystemExit("0217: kern_exit condition not found")
else:
    s = s.replace(old, new, 1)
    p.write_text(s)
    print("0217: kern_exit.c patched")
print("0217: done")
