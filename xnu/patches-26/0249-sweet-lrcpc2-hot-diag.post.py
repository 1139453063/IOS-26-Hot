#!/usr/bin/env python3
"""0249: identify the hot LRCPC2 emulation sites (pid, pc, instruction) behind the
~250k traps/s storm (stage545: UserEventAgent pid27 + logd_helper pid52 = 79% of samples)."""
from pathlib import Path
p = Path("osfmk/arm64/sleh.c")
s = p.read_text()
if "SWEET LRCPC2 HOT" in s:
    print("0249: already patched")
    raise SystemExit(0)
anchor = '''struct sweet_lr_slot {
	int pid;
	uint64_t count;
};
'''
if s.count(anchor) != 1:
    raise SystemExit("0249: slot anchor count=%d" % s.count(anchor))
add = '''struct sweet_lr_hot_slot {
	int pid;
	uint32_t insn;
	uint64_t pc;
	uint64_t count;
};
static struct sweet_lr_hot_slot sweet_lr_hot[16];
static uint64_t sweet_lr_hot_print_at = 5000000ULL;

static inline void
sweet_lr_hot_note(int pid, uint64_t pc, uint32_t insn)
{
	unsigned min_i = 0;
	uint64_t min_c = ~0ULL;
	for (unsigned i = 0; i < 16; i++) {
		if (sweet_lr_hot[i].pc == pc && sweet_lr_hot[i].pid == pid) {
			sweet_lr_hot[i].count++;
			return;
		}
	}
	for (unsigned i = 0; i < 16; i++) {
		if (sweet_lr_hot[i].pid == 0) {
			sweet_lr_hot[i].pid = pid;
			sweet_lr_hot[i].pc = pc;
			sweet_lr_hot[i].insn = insn;
			sweet_lr_hot[i].count = 1;
			return;
		}
		if (sweet_lr_hot[i].count < min_c) {
			min_c = sweet_lr_hot[i].count;
			min_i = i;
		}
	}
	if (min_c < 8) {
		sweet_lr_hot[min_i].pid = pid;
		sweet_lr_hot[min_i].pc = pc;
		sweet_lr_hot[min_i].insn = insn;
		sweet_lr_hot[min_i].count = 1;
	}
}

'''
s = s.replace(anchor, anchor + add, 1)
# call from the sampled block 0243 added
old = '''	if (cat == SWEET_EMU_LRCPC2 && (sweet_emu_pcpu[cpu].counts[cat] & 63ULL) == 0) {
		sweet_lr_note(task_pid(current_task()));
	}
'''
new = '''	if (cat == SWEET_EMU_LRCPC2 && (sweet_emu_pcpu[cpu].counts[cat] & 63ULL) == 0) {
		int hot_pid = task_pid(current_task());
		sweet_lr_note(hot_pid);
		sweet_lr_hot_note(hot_pid, pc, insn);
	}
'''
if s.count(old) != 1:
    raise SystemExit("0249: record block count=%d" % s.count(old))
s = s.replace(old, new, 1)
# print in summary (after 0243 by-pid line)
old2 = '''		printf("\\n");
	}
}
'''
# the above matches likely multiple? search after "SWEET LRCPC2 BY PID"
idx = s.find('SWEET LRCPC2 BY PID')
if idx < 0:
    raise SystemExit("0249: by-pid block not found")
tail = '''		printf("\\n");
	}
}
'''
pos = s.find(tail, idx)
if pos < 0:
    raise SystemExit("0249: summary tail not found")
# insert INSIDE the else-if block (where sums[] is declared), not after its closing brace
endpos = s.find('\t}\n}\n', pos)
if endpos < 0:
    raise SystemExit("0249: summary brace not found")
# insert before the inner brace, where sums[] is in scope
pos = endpos
ins = '''		{
			extern uint64_t sweet_emu_lr_hot_total_probe(void);
		}
'''
# print gate uses sums[SWEET_EMU_LRCPC2]
ins = '''		if (sums[SWEET_EMU_LRCPC2] >= sweet_lr_hot_print_at) {
			sweet_lr_hot_print_at = sums[SWEET_EMU_LRCPC2] + 20000000ULL;
			for (unsigned k = 0; k < 16; k++) {
				if (sweet_lr_hot[k].pid != 0 && sweet_lr_hot[k].count != 0) {
					printf("SWEET LRCPC2 HOT: pid=%d pc=%#llx insn=%#x n=%llu\\n",
					    sweet_lr_hot[k].pid,
					    (unsigned long long)sweet_lr_hot[k].pc,
					    sweet_lr_hot[k].insn,
					    (unsigned long long)sweet_lr_hot[k].count);
				}
			}
		}
'''
s = s[:pos] + ins + s[pos:]
p.write_text(s)
print("0249: LRCPC2 hot site diagnostic added")
