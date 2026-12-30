#!/usr/bin/env python3
"""0224: time and gate the 0223 managed-BO cache maintenance.

Adds boot args:
  sweetv2sflush=0/1  (default 1)  clean all managed BOs before v2 submit
  sweetv2wflush=0/1  (default 1)  clean all managed BOs after v2 WaitFence completes
  sweetv2flushlog=0/1 (default 1) log submit/waitfence breakdown when >=50ms

The log line splits lock wait / flush loop / fence wait so we can tell whether a
second-scale frame is the GPU fence itself or the all-BO dcache maintenance.
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetAccelerator.cpp")
s = p.read_text()
if "SWEET_V2_FLUSH_TIMING" in s:
    print("0224: already patched")
    raise SystemExit(0)


def one_replace(old, new, tag):
    global s
    n = s.count(old)
    if n != 1:
        raise SystemExit("0224: %s count=%d" % (tag, n))
    s = s.replace(old, new, 1)


one_replace(
    "/* SWEET_V2_MANAGED_BO: clean+invalidate one managed BO through its kernel VA. */\n"
    "static void\n"
    "sweet_v2_flush_managed_bo(const SweetV2BO *bo)\n"
    "{\n"
    "\tif (bo->md == NULL || bo->imported || bo->pool_pa != 0) {\n"
    "\t\treturn;\n"
    "\t}\n"
    "\tIOBufferMemoryDescriptor *bmd = OSDynamicCast(IOBufferMemoryDescriptor, bo->md);\n"
    "\tvoid *va = bmd != NULL ? bmd->getBytesNoCopy() : NULL;\n"
    "\tif (va != NULL) {\n"
    "\t\tflush_dcache64((addr64_t)va, (unsigned)bo->bytes, FALSE);\n"
    "\t}\n"
    "}\n",
    "/* SWEET_V2_FLUSH_TIMING: timing split and boot switches for 0223 dcache maintenance. */\n"
    "static int sweet_v2_sflush = -1;\n"
    "static int sweet_v2_wflush = -1;\n"
    "static int sweet_v2_flushlog = -1;\n"
    "static uint64_t sweet_v2_last_flushlog_ns = 0;\n"
    "static uint64_t\n"
    "sweet_v2_now_ns(void)\n"
    "{\n"
    "\tuint64_t ns = 0;\n"
    "\tabsolutetime_to_nanoseconds(mach_absolute_time(), &ns);\n"
    "\treturn ns;\n"
    "}\n"
    "static void\n"
    "sweet_v2_flush_init(void)\n"
    "{\n"
    "\tif (sweet_v2_sflush < 0) {\n"
    "\t\tint s = 1, w = 1, l = 1;\n"
    "\t\t(void)PE_parse_boot_argn(\"sweetv2sflush\", &s, sizeof(s));\n"
    "\t\t(void)PE_parse_boot_argn(\"sweetv2wflush\", &w, sizeof(w));\n"
    "\t\t(void)PE_parse_boot_argn(\"sweetv2flushlog\", &l, sizeof(l));\n"
    "\t\tsweet_v2_sflush = s;\n"
    "\t\tsweet_v2_wflush = w;\n"
    "\t\tsweet_v2_flushlog = l;\n"
    "\t}\n"
    "}\n"
    "static void\n"
    "sweet_v2_flush_log(const char *where, uint64_t lock_ns, uint64_t flush_ns, uint64_t wait_ns,\n"
    "    uint64_t total_ns, uint64_t pool_bytes, uint32_t cap)\n"
    "{\n"
    "\tuint64_t now;\n"
    "\tif (!sweet_v2_flushlog || total_ns < 50000000ULL) {\n"
    "\t\treturn;\n"
    "\t}\n"
    "\tnow = sweet_v2_now_ns();\n"
    "\tif (now - sweet_v2_last_flushlog_ns < 1000000000ULL) {\n"
    "\t\treturn;\n"
    "\t}\n"
    "\tsweet_v2_last_flushlog_ns = now;\n"
    "\tIOLog(\"SWEET MTL: v2 %s TIMING lock %llums flush %llums wait %llums total %llums (pool %llu MB, cap %u)\\n\",\n"
    "\t    where, lock_ns / 1000000ULL, flush_ns / 1000000ULL, wait_ns / 1000000ULL,\n"
    "\t    total_ns / 1000000ULL, pool_bytes >> 20, cap);\n"
    "}\n"
    "\n"
    "/* SWEET_V2_MANAGED_BO: clean+invalidate one managed BO through its kernel VA. */\n"
    "static void\n"
    "sweet_v2_flush_managed_bo(const SweetV2BO *bo)\n"
    "{\n"
    "\tif (bo->md == NULL || bo->imported || bo->pool_pa != 0) {\n"
    "\t\treturn;\n"
    "\t}\n"
    "\tIOBufferMemoryDescriptor *bmd = OSDynamicCast(IOBufferMemoryDescriptor, bo->md);\n"
    "\tvoid *va = bmd != NULL ? bmd->getBytesNoCopy() : NULL;\n"
    "\tif (va != NULL) {\n"
    "\t\tflush_dcache64((addr64_t)va, (unsigned)bo->bytes, FALSE);\n"
    "\t}\n"
    "}\n",
    "timing_helper",
)

one_replace(
    "\t\t/* SWEET_V2_MANAGED_BO: CPU writes are cacheable; clean+invalidate every managed\n"
    "\t\t * BO before the GPU reads command streams/descriptors/textures. */\n"
    "\t\tIOLockLock(fLock);\n"
    "\t\tfor (uint32_t i = 0; i < fBOCap; i++) {\n"
    "\t\t\tsweet_v2_flush_managed_bo(&fBO[i]);\n"
    "\t\t}\n"
    "\t\tIOLockUnlock(fLock);\n"
    "\t\tif (rq->wait_fence != 0 && sweet_gpu_wait_fence_ns((uint32_t)rq->wait_fence, rq->wait_timeout_ns)) {\n"
    "\t\t\treturn kIOReturnTimeout;\n"
    "\t\t}\n"
    "\t\tbool busy = false;\n",
    "\t\t/* SWEET_V2_FLUSH_TIMING: gate + split the all-BO cache maintenance. */\n"
    "\t\tsweet_v2_flush_init();\n"
    "\t\tuint64_t sv0 = sweet_v2_now_ns(), sv_lock1 = sv0, sv_flush1 = sv0;\n"
    "\t\tif (sweet_v2_sflush) {\n"
    "\t\t\tIOLockLock(fLock);\n"
    "\t\t\tsv_lock1 = sweet_v2_now_ns();\n"
    "\t\t\tfor (uint32_t i = 0; i < fBOCap; i++) {\n"
    "\t\t\t\tsweet_v2_flush_managed_bo(&fBO[i]);\n"
    "\t\t\t}\n"
    "\t\t\tsv_flush1 = sweet_v2_now_ns();\n"
    "\t\t\tIOLockUnlock(fLock);\n"
    "\t\t}\n"
    "\t\tuint64_t sv_wait0 = sweet_v2_now_ns();\n"
    "\t\tif (rq->wait_fence != 0 && sweet_gpu_wait_fence_ns((uint32_t)rq->wait_fence, rq->wait_timeout_ns)) {\n"
    "\t\t\treturn kIOReturnTimeout;\n"
    "\t\t}\n"
    "\t\tuint64_t sv_wait1 = sweet_v2_now_ns();\n"
    "\t\tsweet_v2_flush_log(\"submit\", sv_lock1 - sv0, sv_flush1 - sv_lock1, sv_wait1 - sv_wait0,\n"
    "\t\t    sv_wait1 - sv0, fPoolBytes, fBOCap);\n"
    "\t\tbool busy = false;\n",
    "submit_flush",
)

one_replace(
    "\tcase NativeAdrenoMethodWaitFence: {\n"
    "\t\tV2_IN(NativeAdrenoAbiWaitFence);\n"
    "\t\tif (sweet_gpu_wait_fence_ns((uint32_t)rq->fence, rq->timeout_ns)) {\n"
    "\t\t\treturn kIOReturnTimeout;\n"
    "\t\t}\n"
    "\t\t/* SWEET_V2_MANAGED_BO: fence done; invalidate managed BOs so CPU reads see GPU writes. */\n"
    "\t\tIOLockLock(fLock);\n"
    "\t\tfor (uint32_t i = 0; i < fBOCap; i++) {\n"
    "\t\t\tsweet_v2_flush_managed_bo(&fBO[i]);\n"
    "\t\t}\n"
    "\t\tIOLockUnlock(fLock);\n"
    "\t\treturn kIOReturnSuccess;\n"
    "\t}\n",
    "\tcase NativeAdrenoMethodWaitFence: {\n"
    "\t\tV2_IN(NativeAdrenoAbiWaitFence);\n"
    "\t\tsweet_v2_flush_init();\n"
    "\t\tuint64_t sv0 = sweet_v2_now_ns();\n"
    "\t\tif (sweet_gpu_wait_fence_ns((uint32_t)rq->fence, rq->timeout_ns)) {\n"
    "\t\t\treturn kIOReturnTimeout;\n"
    "\t\t}\n"
    "\t\tuint64_t sv_wait1 = sweet_v2_now_ns(), sv_lock1 = sv_wait1, sv_flush1 = sv_wait1;\n"
    "\t\t/* SWEET_V2_MANAGED_BO: fence done; invalidate managed BOs so CPU reads see GPU writes. */\n"
    "\t\tif (sweet_v2_wflush) {\n"
    "\t\t\tIOLockLock(fLock);\n"
    "\t\t\tsv_lock1 = sweet_v2_now_ns();\n"
    "\t\t\tfor (uint32_t i = 0; i < fBOCap; i++) {\n"
    "\t\t\t\tsweet_v2_flush_managed_bo(&fBO[i]);\n"
    "\t\t\t}\n"
    "\t\t\tsv_flush1 = sweet_v2_now_ns();\n"
    "\t\t\tIOLockUnlock(fLock);\n"
    "\t\t}\n"
    "\t\tsweet_v2_flush_log(\"waitfence\", sv_lock1 - sv_wait1, sv_flush1 - sv_lock1, sv_wait1 - sv0,\n"
    "\t\t    sv_flush1 - sv0, fPoolBytes, fBOCap);\n"
    "\t\treturn kIOReturnSuccess;\n"
    "\t}\n",
    "waitfence_flush",
)

p.write_text(s)
print("0224: patched SweetAccelerator.cpp (managed-BO flush timing/gates)")
