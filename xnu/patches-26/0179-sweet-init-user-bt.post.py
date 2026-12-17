#!/usr/bin/env python3
"""0179: dump initproc user backtrace + loaded image table before panic.

k39 run: iOS 27 launchd now boots past early boot tasks, logs "Early boot
complete. Continuing system boot." and then dies of SIGABRT
("initproc exited -- exit reason namespace 2 subcode 0x6").  No message on
the serial console says where.

Hook into proc_handle_critical_exit(), right after the generic "pid %d
exited" printf and before the coredump/sync/panic: walk launchd's user
stack with backtrace_user() (same helper stackshot uses) and map every
frame to the containing loaded image (offset from its load address), using
the dyld_all_image_infos table in launchd.  Printed as SWEETUBT: lines.
"""
import pathlib
import sys

p = pathlib.Path("bsd/kern/kern_exit.c")
if not p.exists():
    print(f"0179: missing {p}")
    sys.exit(1)
s = p.read_text()
if "SWEETUBT" in s:
    print("0179: already patched")
    sys.exit(0)

anchor = '\t\t    exit_reason_desc : "none");\n\t}\n\n\tconst char *prefix_str;'
idx = s.find(anchor)
if idx < 0 or s.count(anchor) != 1:
    print("0179: anchor not found / not unique", s.count(anchor))
    sys.exit(1)

code = r'''
	/* 0179: dump initproc user backtrace + image mapping before panic */
	if (p == initproc) {
		typedef uintptr_t sweet_ubt_t __kernel_data_semantics;
		sweet_ubt_t sbt[24];
		struct backtrace_user_info sbi = BTUINFO_INIT;
		unsigned int sbn;
		int si;
		for (si = 0; si < 24; si++) {
			sbt[si] = 0;
		}
		sbn = backtrace_user(sbt, 24, NULL, &sbi);
		printf("SWEETUBT: n=%u err=%d info=0x%x\n", sbn, sbi.btui_error, sbi.btui_info);
		{
			struct user64_dyld_all_image_infos sai;
			struct user64_dyld_image_info *sii = NULL;
			uint32_t scnt = 0;
			memset(&sai, 0, sizeof(sai));
			if (copyin((user_addr_t)task_get_all_image_info_addr(current_task()), &sai, sizeof(sai)) != 0) {
				printf("SWEETUBT: ai copyin failed\n");
			} else {
				printf("SWEETUBT: aiver=%u dyld=0x%llx slide=0x%llx scbase=0x%llx nimg=%u nuuid=%llu\n",
				    sai.version, (unsigned long long)sai.dyldImageLoadAddress,
				    (unsigned long long)sai.sharedCacheSlide,
				    (unsigned long long)sai.sharedCacheBaseAddress,
				    sai.infoArrayCount, (unsigned long long)sai.uuidArrayCount);
				scnt = sai.infoArrayCount;
				if (scnt > 1200) {
					scnt = 1200;
				}
				if (scnt > 0) {
					sii = kalloc_data(scnt * sizeof(*sii), Z_WAITOK | Z_ZERO);
					if (sii != NULL &&
					    copyin((user_addr_t)sai.infoArray, sii, scnt * sizeof(*sii)) != 0) {
						printf("SWEETUBT: infoarray copyin failed\n");
						kfree_data(sii, scnt * sizeof(*sii));
						sii = NULL;
					}
				}
			}
			for (unsigned int b = 0; b < sbn; b++) {
				uint64_t f = (uint64_t)sbt[b];
				int best = -1;
				uint64_t bestaddr = 0;
				if (sii != NULL) {
					for (uint32_t k = 0; k < scnt; k++) {
						uint64_t la = (uint64_t)sii[k].imageLoadAddress;
						if (la != 0 && la <= f && la > bestaddr) {
							bestaddr = la;
							best = (int)k;
						}
					}
				}
				if (best >= 0) {
					char spb[96];
					spb[0] = 0;
					(void)copyin((user_addr_t)sii[best].imageFilePath, spb, sizeof(spb) - 1);
					spb[sizeof(spb) - 1] = 0;
					printf("SWEETUBT: [%u] 0x%llx %s+0x%llx\n", b, f, spb, f - bestaddr);
				} else {
					printf("SWEETUBT: [%u] 0x%llx\n", b, f);
				}
			}
			if (sii != NULL) {
				kfree_data(sii, scnt * sizeof(*sii));
			}
		}
	}
'''

s = s[:idx + len(anchor)] + code + s[idx + len(anchor):]
p.write_text(s)
print(f"0179: patched {p}")
print("0179: done")