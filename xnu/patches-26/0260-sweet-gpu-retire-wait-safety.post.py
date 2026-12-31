#!/usr/bin/env python3
"""0260: never unmap/free GPU BOs or reuse an IOVA while a retired entry may
still be read by the GPU.

stage610 faulted in backboardd's window0 at 554.5 s while the GPU ring was
backlogged by seconds (fence waits 2.4 s+).  The async retire path introduced
by 0144 had three unsafe bail-outs after one 2 s timeout:
  * sweet_v2_reap_for_iova() broke out when reap returned 0 and let BoMap
    overwrite an IOVA whose old retired entry was still pending; when that old
    entry was later reaped it cleared the new BO's PTEs -> SMMU fault on live
    texture pages (mapped=0/mapped=1 mix).
  * sweet_v2_retire_bo() freed/unmapped the dead BO directly when the retire
    ring was full and one wait failed.
  * free() and sweet_v2_reap_window() released BOs/window after a single 2 s
    wait instead of waiting for the fence; reap_window also took entries
    regardless of fence state.
Make all of these wait for the actual fence (which is forced done when the GPU
is detected lost/offline, so recovery still breaks the wait).
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetAccelerator.cpp")
s = p.read_text()
if "0260 safe retire waits" in s:
    print("0260: already applied")
    raise SystemExit(0)


def one(old, new, tag):
    global s
    n = s.count(old)
    if n != 1:
        raise SystemExit("0260: %s count=%d" % (tag, n))
    s = s.replace(old, new, 1)


# 1) BoMap wait for overlapping retired entries: never break while overlap remains.
one(
    "\t\tif (wait_fence != 0) {\n"
    "\t\t\t(void)sweet_gpu_wait_fence_ns(wait_fence, 2000000000ULL);\n"
    "\t\t}\n"
    "\t\tif (sweet_v2_reap_retired() == 0) {\n"
    "\t\t\tbreak;\n"
    "\t\t}\n"
    "\t}\n"
    "}\n",
    "\t\tif (!told) {\n"
    "\t\t\ttold = true;\n"
    "\t\t\tIOLog(\"SWEET MTL: 0260 safe retire waits: BoMap %llx+%llx waiting on retired overlap fence %u\\n\",\n"
    "\t\t\t    iova, bytes, wait_fence);\n"
    "\t\t}\n"
    "\t\tif (wait_fence != 0) {\n"
    "\t\t\t(void)sweet_gpu_wait_fence_ns(wait_fence, 2000000000ULL);\n"
    "\t\t}\n"
    "\t\t/* 0260 safe retire waits: if the old entry was not reaped (backlog or\n"
    "\t\t * hang under recovery), wait again; mapping over its still-live PTEs\n"
    "\t\t * lets the later reap clear the new BO's PTEs -> SMMU fault. */\n"
    "\t\t(void)sweet_v2_reap_retired();\n"
    "\t}\n"
    "}\n",
    "reap_for_iova",
)

# add the `told` flag at the top of sweet_v2_reap_for_iova
one(
    "static void\n"
    "sweet_v2_reap_for_iova(uint64_t iova, uint64_t bytes)\n"
    "{\n"
    "\t(void)sweet_v2_reap_retired();\n",
    "static void\n"
    "sweet_v2_reap_for_iova(uint64_t iova, uint64_t bytes)\n"
    "{\n"
    "\tstatic bool told;\n"
    "\t(void)sweet_v2_reap_retired();\n",
    "reap_for_iova_told",
)

# 2) retire ring full: wait until a slot is free, never drop the BO directly.
one(
    "\t\tIOLockUnlock(sweet_retire_lock);\n"
    "\t\tif (!sweet_v2_wait_oldest_retired()) {\n"
    "\t\t\tif (dead->iova != 0) {\n"
    "\t\t\t\tsweet_gpu_unmap_at(dead->iova, dead->bytes);\n"
    "\t\t\t}\n"
    "\t\t\tstruct sweet_v2_retired one = {\n"
    "\t\t\t\tdead->md, dead->bytes, dead->iova, dead->pool_pa, 0, dead->imported\n"
    "\t\t\t};\n"
    "\t\t\tsweet_v2_finish_retired_batch(&one, 1);\n"
    "\t\t\treturn;\n"
    "\t\t}\n"
    "\t}\n"
    "}\n",
    "\t\tIOLockUnlock(sweet_retire_lock);\n"
    "\t\t/* 0260 safe retire waits: ring full under GPU backlog.  Wait for the\n"
    "\t\t * oldest retired fence to complete and retry a slot; the old code\n"
    "\t\t * unmapped and freed this BO after one 2 s timeout while still live. */\n"
    "\t\tstatic bool told_full;\n"
    "\t\tif (!told_full) {\n"
    "\t\t\ttold_full = true;\n"
    "\t\t\tIOLog(\"SWEET MTL: 0260 safe retire waits: retire ring full, waiting for fence\\n\");\n"
    "\t\t}\n"
    "\t\t(void)sweet_v2_wait_oldest_retired();\n"
    "\t}\n"
    "}\n",
    "retire_ring_full",
)

# 3) reap_window: only take entries whose fence is done (or need none).
one(
    "\t\t\tif (n < SWEET_V2_REAP_BATCH && cur.iova >= win_base && cur.iova < win_end) {\n",
    "\t\t\tconst bool cur_done = cur.fence == 0 || sweet_gpu_fence_done(cur.fence);\n"
    "\t\t\tif (n < SWEET_V2_REAP_BATCH && cur_done && cur.iova >= win_base && cur.iova < win_end) {\n"
    "\t\t\t\t/* 0260 safe retire waits: pending entries stay in the ring for\n"
    "\t\t\t\t * the normal fence-ordered reap; do not unmap them here. */\n",
    "reap_window_done",
)

# 4) client free: wait out the close fence instead of one 2 s timeout.
one(
    "\tuint32_t closeFence = fV2 ? sweet_gpu_last_fence() : fLastFence;\n"
    "\tif (closeFence != 0 && (fV2 ? sweet_gpu_wait_fence_ns(closeFence, 2000000000ULL) : sweet_gpu_wait_fence(closeFence, 2000))) {\n"
    "\t\tIOLog(\"SWEET MTL: client freed with fence %u still pending\\n\", closeFence);\n"
    "\t}\n",
    "\tuint32_t closeFence = fV2 ? sweet_gpu_last_fence() : fLastFence;\n"
    "\tif (fV2) {\n"
    "\t\t/* 0260 safe retire waits: under GPU backlog a single 2 s wait timed out\n"
    "\t\t * and the client's remaining BOs/window were freed with live PTEs. */\n"
    "\t\twhile (closeFence != 0 && !sweet_gpu_fence_done(closeFence)) {\n"
    "\t\t\t(void)sweet_gpu_wait_fence_ns(closeFence, 2000000000ULL);\n"
    "\t\t}\n"
    "\t} else if (closeFence != 0 && sweet_gpu_wait_fence(closeFence, 2000)) {\n"
    "\t\tIOLog(\"SWEET MTL: client freed with fence %u still pending\\n\", closeFence);\n"
    "\t}\n",
    "free_wait",
)

p.write_text(s)
print("0260: SweetAccelerator.cpp patched (safe retire waits)")
