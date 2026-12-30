#!/usr/bin/env python3
"""0243: sample LRCPC2 emulation counts per pid and print them with the 1M EMU summary."""
from pathlib import Path
p = Path("osfmk/arm64/sleh.c")
s = p.read_text()
if "SWEET LRCPC2 BY PID" in s:
    print("0243: already patched")
    raise SystemExit(0)
anchor = '''static inline void
sweet_emu_record(enum sweet_emu_cat cat, uint64_t pc, uint32_t insn)
{
'''
add = '''struct sweet_lr_slot {
	int pid;
	uint64_t count;
};
static struct sweet_lr_slot sweet_lr_slots[32];

static inline void
sweet_lr_note(int pid)
{
	for (unsigned i = 0; i < 32; i++) {
		int cur = sweet_lr_slots[i].pid;
		if (cur == pid) {
			sweet_lr_slots[i].count++;
			return;
		}
		if (cur == 0 && __sync_bool_compare_and_swap(&sweet_lr_slots[i].pid, 0, pid)) {
			sweet_lr_slots[i].count = 1;
			return;
		}
	}
}

'''
if s.count(anchor) != 1:
    raise SystemExit("0243: function anchor count=%d" % s.count(anchor))
s = s.replace(anchor, add + anchor, 1)
anchor2 = '''	unsigned cpu = (unsigned)getCpuDatap()->cpu_number & 15u;
	sweet_emu_pcpu[cpu].counts[cat]++;
	uint64_t cpu_tot = ++sweet_emu_pcpu[cpu].total;
'''
repl2 = anchor2 + '''	if (cat == SWEET_EMU_LRCPC2 && (sweet_emu_pcpu[cpu].counts[cat] & 63ULL) == 0) {
		sweet_lr_note(task_pid(current_task()));
	}
'''
if s.count(anchor2) != 1:
    raise SystemExit("0243: record anchor count=%d" % s.count(anchor2))
s = s.replace(anchor2, repl2, 1)
anchor3 = '''		    (unsigned long long)sums[SWEET_EMU_SHA3]);
	}
}
'''
repl3 = '''		    (unsigned long long)sums[SWEET_EMU_SHA3]);
		printf("SWEET LRCPC2 BY PID:");
		for (unsigned k = 0; k < 32; k++) {
			if (sweet_lr_slots[k].pid != 0 && sweet_lr_slots[k].count != 0) {
				printf(" %d=%llu", sweet_lr_slots[k].pid,
				    (unsigned long long)sweet_lr_slots[k].count);
			}
		}
		printf("\\n");
	}
}
'''
if s.count(anchor3) != 1:
    raise SystemExit("0243: summary anchor count=%d" % s.count(anchor3))
s = s.replace(anchor3, repl3, 1)
p.write_text(s)
print("0243: sleh.c patched (per-pid LRCPC2 sample)")
