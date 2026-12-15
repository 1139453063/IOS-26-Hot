#!/usr/bin/env python3
"""0172: persist the panic string into the sweetlog ring from the panic path.

k23 (stage58) finally reached launchd, then panicked ~0.1 s later.  The
screen rolled past the first panic() string into the nested-panic cascade
and the UFS sweetlog flush thread's last write was at 46.678 s, so the
panic text never reached flash.

This hook appends sweet_log_flush_panic() (try-lock synchronous ring flush,
same path sweet_log_flush uses, no new locks) and calls it from debug.c:
  - right after the first panic string is printed to the console
  - after the "Nested panic detected ..." line
  - after SavePanicInfo() returns
so the next boot's showlog XNULOG pages carry the panic string even if the
screen/video misses it.
"""
import pathlib
import sys

u = pathlib.Path("bsd/dev/sweet_ufs.c")
s = u.read_text()
if "sweet_log_flush_panic" in s:
    print("0172: ufs part already applied")
else:
    s = s.rstrip() + "\n" + """

/* 0172: best-effort synchronous flush of the persistent ring from panic paths. */
void
sweet_log_flush_panic(void)
{
	(void)sweet_log_flush(false);
}
"""
    u.write_text(s)
    print("0172: sweet_log_flush_panic appended")

d = pathlib.Path("osfmk/kern/debug.c")
t = d.read_text()
if "sweet_log_flush_panic" in t:
    print("0172: debug part already applied")
    sys.exit(0)

CALL = "\n#if defined(SWEET)\n\t\t{ extern void sweet_log_flush_panic(void); sweet_log_flush_panic(); }\n#endif\n"
PATCHES = [
    # (anchor, anchor + extra, where)
    ('\t\tpaniclog_append_noflush("\\n");\n\t}\n',
     '\t\tpaniclog_append_noflush("\\n");\n' + CALL + '\t}\n',
     "panic string"),
    ('\t\tpaniclog_append_noflush("Nested panic detected - entry count: %d panic_caller: 0x%016lx\\n", CPUDEBUGGERCOUNT, panic_caller);\n',
     '\t\tpaniclog_append_noflush("Nested panic detected - entry count: %d panic_caller: 0x%016lx\\n", CPUDEBUGGERCOUNT, panic_caller);\n' + CALL,
     "nested panic"),
    ('\t\tSavePanicInfo(debugger_message, debugger_panic_data, debugger_panic_options, debugger_panic_initiator);\n',
     '\t\tSavePanicInfo(debugger_message, debugger_panic_data, debugger_panic_options, debugger_panic_initiator);\n' + CALL,
     "SavePanicInfo"),
]
for anchor, repl, what in PATCHES:
    n = t.count(anchor)
    if n != 1:
        print(f"0172: anchor {what} count={n}")
        sys.exit(1)
    t = t.replace(anchor, repl, 1)

d.write_text(t)
print("0172: panic flush hooks staged in debug.c")