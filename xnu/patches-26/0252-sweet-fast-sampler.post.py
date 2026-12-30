#!/usr/bin/env python3
"""0252: high-rate PC sampler for frame-time attribution.

Existing SMP sampler takes 1 stack snapshot every 120s, far too sparse to
tell where backboardd/SpringBoard spend their time during a swipe.  Boot args
sweetsample_fast=<ms> sweetsample_fast_n=<count> sweetsample_delay=<sec>
start a burst of pc/lr-only snapshots after delay seconds (first snapshot is
the normal full-stack sample with slide/mh headers).
"""
from pathlib import Path

p = Path("bsd/dev/sweet_sample.c")
s = p.read_text()
if "SWEET_FAST_SAMPLER" in s:
    print("0252: already patched")
    raise SystemExit(0)

def one(old, new, tag):
    global s
    n = s.count(old)
    if n != 1:
        raise SystemExit("0252: %s count=%d" % (tag, n))
    s = s.replace(old, new, 1)

one(
    "extern void sweet_sample_task(const char *name, int pid, task_t task);  /* osfmk/kern/exception.c */\n",
    "extern void sweet_sample_task(const char *name, int pid, task_t task);  /* osfmk/kern/exception.c */\n"
    "extern void sweet_sample_fast_task(const char *name, int pid, task_t task);\n",
    "decl")

one(
    "static void\nsweet_sample_thread(__unused void *arg, __unused wait_result_t wr)\n",
    "/* SWEET_FAST_SAMPLER: compact pc/lr snapshot iterator. */\n"
    "static int\nsweet_sample_fast_proc(proc_t p, __unused void *arg)\n"
    "{\n"
    "\tchar name[32];\n"
    "\tproc_name(proc_pid(p), name, sizeof(name));\n"
    "\tif (sweet_sample_wanted(name)) {\n"
    "\t\ttask_t task = proc_task(p);\n"
    "\t\tif (task != TASK_NULL) {\n"
    "\t\t\tsweet_sample_fast_task(name, proc_pid(p), task);\n"
    "\t\t}\n"
    "\t}\n"
    "\treturn PROC_RETURNED;\n"
    "}\n"
    "\n"
    "static void\nsweet_sample_thread(__unused void *arg, __unused wait_result_t wr)\n",
    "fast_proc")

one(
    "\tif (sweet_sample_names[0] == '-') {\n"
    "\t\treturn;\n"
    "\t}\n"
    "\t(void)tsleep(&chan, PZERO, \"sweetsmp\", 90 * hz);\n",
    "\tif (sweet_sample_names[0] == '-') {\n"
    "\t\treturn;\n"
    "\t}\n"
    "\t{\n"
    "\t\tint fast_ms = 0, fast_n = 0, delay = 90;\n"
    "\t\tPE_parse_boot_argn(\"sweetsample_fast\", &fast_ms, sizeof(fast_ms));\n"
    "\t\tPE_parse_boot_argn(\"sweetsample_fast_n\", &fast_n, sizeof(fast_n));\n"
    "\t\tPE_parse_boot_argn(\"sweetsample_delay\", &delay, sizeof(delay));\n"
    "\t\tif (fast_ms > 0 && fast_n > 0) {\n"
    "\t\t\tint ticks = (fast_ms * hz + 999) / 1000;\n"
    "\t\t\tif (ticks < 1) ticks = 1;\n"
    "\t\t\tif (delay < 0) delay = 0;\n"
    "\t\t\tif (delay > 0) (void)tsleep(&chan, PZERO, \"sweetsmp\", delay * hz);\n"
    "\t\t\tprintf(\"SMPF --- start ms %d n %d delay %d hz %d\\n\", fast_ms, fast_n, delay, hz);\n"
    "\t\t\tproc_iterate(PROC_ALLPROCLIST, sweet_sample_proc, NULL, NULL, NULL);\n"
    "\t\t\tfor (int s = 0; s < fast_n; s++) {\n"
    "\t\t\t\t(void)tsleep(&chan, PZERO, \"sweetsmp\", ticks);\n"
    "\t\t\t\tprintf(\"SMPF --- %d\\n\", s);\n"
    "\t\t\t\tproc_iterate(PROC_ALLPROCLIST, sweet_sample_fast_proc, NULL, NULL, NULL);\n"
    "\t\t\t}\n"
    "\t\t\tprintf(\"SMPF --- done\\n\");\n"
    "\t\t\treturn;\n"
    "\t\t}\n"
    "\t}\n"
    "\t(void)tsleep(&chan, PZERO, \"sweetsmp\", 90 * hz);\n",
    "thread")
p.write_text(s)

p = Path("osfmk/kern/exception.c")
s = p.read_text()
one(
    "\ttask_unlock(task);\n"
    "}\n"
    "\n"
    "#endif /* ARM64_BOARD_CONFIG_SWEET */\n",
    "\ttask_unlock(task);\n"
    "}\n"
    "\n"
    "/* SWEET_FAST_SAMPLER: pc/lr only, low overhead. */\n"
    "void\n"
    "sweet_sample_fast_task(const char *name, int pid, __unused task_t task_arg)\n"
    "{\n"
    "\ttask_t task = task_arg;\n"
    "\tthread_t thread;\n"
    "\tint tn = 0;\n"
    "\ttask_lock(task);\n"
    "\tqueue_iterate(&task->threads, thread, thread_t, task_threads) {\n"
    "\t\tarm_saved_state_t *ss = find_user_regs(thread);\n"
    "\t\tif (ss == NULL || !is_saved_state64(ss)) {\n"
    "\t\t\tcontinue;\n"
    "\t\t}\n"
    "\t\tprintf(\"SMPF %s[%d] t%d pc 0x%llx lr 0x%llx\\n\", name, pid, tn++,\n"
    "\t\t    get_saved_state_pc(ss), get_saved_state_lr(ss));\n"
    "\t}\n"
    "\ttask_unlock(task);\n"
    "}\n"
    "\n"
    "#endif /* ARM64_BOARD_CONFIG_SWEET */\n",
    "fast_func")
p.write_text(s)
print("0252: patched")
