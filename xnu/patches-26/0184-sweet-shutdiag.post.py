#!/usr/bin/env python3
"""Who asked for the shutdown/restart? (k43 panic: "Halt/Restart Timed Out")

- bsd/kern/kern_xxx.c sys_reboot(): log opt + calling process.
- iokit/Kernel/IOPlatformExpert.cpp PEHaltRestartInternal(): log type + caller.
Prefix SWEETSHUT is NOT filtered by 0183, so these lines stay visible.
"""
from pathlib import Path

p = Path("bsd/kern/kern_xxx.c")
s = p.read_text()
anchor = """	AUDIT_ARG(cmd, uap->opt);

	if ((error = suser(kauth_cred_get(), &p->p_acflag))) {
"""
assert s.count(anchor) == 1, "sys_reboot anchor not unique"
s = s.replace(anchor, """	AUDIT_ARG(cmd, uap->opt);

	printf("SWEETSHUT: reboot opt=%#x pid=%d comm=%s\\n",
	    uap->opt, p->p_pid, p->p_comm);

	if ((error = suser(kauth_cred_get(), &p->p_acflag))) {
""", 1)
p.write_text(s)

p = Path("iokit/Kernel/IOPlatformExpert.cpp")
s = p.read_text()
anchor2 = """	if (type == kPEHaltCPU || type == kPERestartCPU || type == kPEUPSDelayHaltCPU) {
		/* If we're in the panic path, the locks and memory allocations required below
"""
assert s.count(anchor2) == 1, "PEHaltRestartInternal anchor not unique"
s = s.replace(anchor2, """	if (type == kPEHaltCPU || type == kPERestartCPU || type == kPEUPSDelayHaltCPU) {
		printf("SWEETSHUT: haltrestart type=%u caller=%p\\n", type, __builtin_return_address(0));
		/* If we're in the panic path, the locks and memory allocations required below
""", 1)
p.write_text(s)
print("shutdiag staged")