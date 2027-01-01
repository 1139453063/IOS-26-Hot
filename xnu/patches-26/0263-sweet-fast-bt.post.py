#!/usr/bin/env python3
"""0263: fast sampler frame-pointer backtrace for locating vImage callers."""
from pathlib import Path
p = Path("osfmk/kern/exception.c")
s = p.read_text()
if "SWEET_FAST_BT" in s:
    print("0263: already patched"); raise SystemExit(0)
old = '''/* SWEET_FAST_SAMPLER: pc/lr only, low overhead. */
void
sweet_sample_fast_task(const char *name, int pid, __unused task_t task_arg)
{
\ttask_t task = task_arg;
\tthread_t thread;
\tint tn = 0;
\ttask_lock(task);
\tqueue_iterate(&task->threads, thread, thread_t, task_threads) {
\t\tarm_saved_state_t *ss = find_user_regs(thread);
\t\tif (ss == NULL || !is_saved_state64(ss)) {
\t\t\tcontinue;
\t\t}
\t\tprintf("SMPF %s[%d] t%d pc 0x%llx lr 0x%llx\\n", name, pid, tn++,
\t\t    get_saved_state_pc(ss), get_saved_state_lr(ss));
\t}
\ttask_unlock(task);
}'''
new = '''/* SWEET_FAST_BT: fast sampler with up to 6 frame-pointer return addresses. */
void
sweet_sample_fast_task(const char *name, int pid, __unused task_t task_arg)
{
\ttask_t task = task_arg;
\tvm_map_t map = get_task_map(task);
\tthread_t thread;
\tint tn = 0;
\ttask_lock(task);
\tqueue_iterate(&task->threads, thread, thread_t, task_threads) {
\t\tarm_saved_state_t *ss = find_user_regs(thread);
\t\tuint64_t fp;
\t\tif (ss == NULL || !is_saved_state64(ss)) {
\t\t\tcontinue;
\t\t}
\t\tfp = get_saved_state_fp(ss);
\t\tprintf("SMPF %s[%d] t%d pc 0x%llx lr 0x%llx sp 0x%llx bt", name, pid, tn++,
\t\t    get_saved_state_pc(ss), get_saved_state_lr(ss), get_saved_state_sp(ss));
\t\tfor (int i = 0; i < 6 && fp != 0 && (fp & 7) == 0; i++) {
\t\t\tuint64_t frame[2];
\t\t\tif (vm_map_read_user(map, fp, frame, sizeof(frame)) != KERN_SUCCESS) {
\t\t\t\tbreak;
\t\t\t}
\t\t\tprintf(" 0x%llx", frame[1]);
\t\t\tif (frame[0] <= fp) {
\t\t\t\tbreak;
\t\t\t}
\t\t\tfp = frame[0];
\t\t}
\t\tprintf("\\n");
\t}
\ttask_unlock(task);
}'''
if old not in s:
    print("0263: fast function not found"); raise SystemExit(1)
p.write_text(s.replace(old, new, 1))
print("0263: patched")
