#!/usr/bin/env python3
"""0219: diagnose resource-limit fatal-port SIGKILL on daemons.
Print which of kqworkloop/port/fd limit trips, and do not kill via the
TASK_FATAL no-senders path during bring-up (resource notify port is absent)."""
from pathlib import Path

p = Path("osfmk/kern/task.c")
s = p.read_text()
if "SIGRES:" in s:
    print("0219: already patched")
    raise SystemExit(0)

# 1) fatal port no_senders: log and skip kill
old = '''\tassert(token != NULL);
\tif (token) {
\t\tkr = task_identity_token_try_sigkill(token); /* takes a reference on task */
\t\ttask_id_token_release(token); /* consumes ref given by notification */
\t}
'''
new = '''\tassert(token != NULL);
\tif (token) {
\t\tprintf("SIGRES: FATALPORT no_senders curpid=%d token_pid=%d uniqueid=0x%llx\\n",
\t\t    proc_selfpid(), token->ident.p_pid, token->task_uniqueid);
\t\t/* 0219: resource notify port is absent; do not SIGKILL the task */
\t\tkr = KERN_SUCCESS;
\t\t(void)kr;
\t\ttask_id_token_release(token); /* consumes ref given by notification */
\t}
'''
if s.count(old) != 1:
    raise SystemExit("0219: fatalport anchor count=%d" % s.count(old))
s = s.replace(old, new, 1)

# 2) kqworkloop limit notification (the likely path: libdispatch kevent_id creates workloops)
old = '''SENDING_NOTIFICATION__THIS_PROCESS_HAS_TOO_MANY_KQWORKLOOPS(task_t task, int current_size, int soft_limit, int hard_limit)
{
\tint pid = 0;
'''
new = '''SENDING_NOTIFICATION__THIS_PROCESS_HAS_TOO_MANY_KQWORKLOOPS(task_t task, int current_size, int soft_limit, int hard_limit)
{
\tprintf("SIGRES: KQWORKLOOPS taskpid=%d cur=%d soft=%d hard=%d selfpid=%d\\n",
\t    task_pid(task), current_size, soft_limit, hard_limit, proc_selfpid());
\tint pid = 0;
'''
if s.count(old) != 1:
    raise SystemExit("0219: kqwl anchor count=%d" % s.count(old))
s = s.replace(old, new, 1)

# 3) mach port limit notification
old = '''SENDING_NOTIFICATION__THIS_PROCESS_HAS_TOO_MANY_MACH_PORTS(task_t task, uint32_t current_size, uint32_t soft_limit, uint32_t hard_limit)
{
\tint pid = 0;
'''
new = '''SENDING_NOTIFICATION__THIS_PROCESS_HAS_TOO_MANY_MACH_PORTS(task_t task, uint32_t current_size, uint32_t soft_limit, uint32_t hard_limit)
{
\tprintf("SIGRES: MACH_PORTS taskpid=%d cur=%u soft=%u hard=%u selfpid=%d\\n",
\t    task_pid(task), current_size, soft_limit, hard_limit, proc_selfpid());
\tint pid = 0;
'''
if s.count(old) != 1:
    raise SystemExit("0219: ports anchor count=%d" % s.count(old))
s = s.replace(old, new, 1)

# 4) file descriptor limit notification
old = '''SENDING_NOTIFICATION__THIS_PROCESS_HAS_TOO_MANY_FILE_DESCRIPTORS(task_t task, int current_size, int soft_limit, int hard_limit)
{
\tint pid = 0;
'''
new = '''SENDING_NOTIFICATION__THIS_PROCESS_HAS_TOO_MANY_FILE_DESCRIPTORS(task_t task, int current_size, int soft_limit, int hard_limit)
{
\tprintf("SIGRES: FILE_DESCRIPTORS taskpid=%d cur=%d soft=%d hard=%d selfpid=%d\\n",
\t    task_pid(task), current_size, soft_limit, hard_limit, proc_selfpid());
\tint pid = 0;
'''
if s.count(old) != 1:
    raise SystemExit("0219: fds anchor count=%d" % s.count(old))
s = s.replace(old, new, 1)

p.write_text(s)
print("0219: patched osfmk/kern/task.c")
