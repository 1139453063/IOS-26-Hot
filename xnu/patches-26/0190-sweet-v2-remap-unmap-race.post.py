#!/usr/bin/env python3
"""0190: stop deferred v2 BO unmaps from clearing a newer BO mapped at the same IOVA.

Arcturus/ArcturusEngine gemClose frees its userland IOVA before calling BoFree;
another thread can BoMap a new BO there first.  The old BO's retired unmap then
lands later and clears the new BO's SMMU PTEs, producing GPU translation faults
(SWEET GPU: present: ... smmu fsr 2 far ...) and endless reset/hang cycles.

Track whether a live BO's range was superseded by a newer map; skip its deferred
unmap in that case.  Also arrange that BoMap detaches any pending retired entries
overlapping its range and never unmaps a BO whose fence is still pending just
because the retire ring is full.
"""
import pathlib
import sys

p = pathlib.Path("iokit/Kernel/arm/SweetAccelerator.cpp")
if not p.exists():
    print(f"0190: missing {p}")
    sys.exit(1)
s = p.read_text()
if "superseded" in s:
    print("0190: already patched")
    sys.exit(0)

def rep(old, new):
    global s
    if s.count(old) != 1:
        print(f"0190: anchor count {s.count(old)} for:\n{old[:200]}")
        sys.exit(1)
    s = s.replace(old, new, 1)

rep(
"""\tbool imported;                  /* the client's own pages (no CPU-map token) */
};""",
"""\tbool imported;                  /* the client's own pages (no CPU-map token) */
\tbool superseded;                /* a newer map took this IOVA while this BO was still live */
};""")

rep(
"""\tfBO[i].iova = 0;
\tfBO[i].imported = imported;
\t*handle = i + 1;""",
"""\tfBO[i].iova = 0;
\tfBO[i].imported = imported;
\tfBO[i].superseded = false;
\t*handle = i + 1;""")

rep(
"""\tuint32_t fence;
\tbool imported;
};""",
"""\tuint32_t fence;
\tbool imported;
\tbool skip_unmap;                /* IOVA already remapped: never clear the new BO's PTEs */
};""")

rep(
"""\t\t\tbatch[n] = *e;
\t\t\tif (e->iova != 0) {
\t\t\t\tiovas[unmaps] = e->iova;
\t\t\t\tlens[unmaps] = e->bytes;
\t\t\t\tunmaps++;
\t\t\t}""",
"""\t\t\tbatch[n] = *e;
\t\t\tif (e->iova != 0 && !e->skip_unmap) {
\t\t\t\tiovas[unmaps] = e->iova;
\t\t\t\tlens[unmaps] = e->bytes;
\t\t\t\tunmaps++;
\t\t\t}""")

rep(
"""\tuint64_t end = iova + bytes;
\tfor (;;) {
\t\tuint32_t wait_fence = 0;
\t\tbool overlap = false;
\t\tIOLockLock(sweet_retire_lock);
\t\tfor (uint32_t i = 0; i < sweet_retire_count; i++) {
\t\t\tconst struct sweet_v2_retired *e =
\t\t\t    &sweet_retire_ring[(sweet_retire_head + i) % SWEET_V2_RETIRE_CAP];
\t\t\tif (e->iova != 0 && e->iova < end && iova < e->iova + e->bytes) {
\t\t\t\twait_fence = e->fence;
\t\t\t\toverlap = true;
\t\t\t}
\t\t}
\t\tIOLockUnlock(sweet_retire_lock);
\t\tif (!overlap) {
\t\t\tbreak;
\t\t}
\t\tif (wait_fence != 0) {
\t\t\t(void)sweet_gpu_wait_fence_ns(wait_fence, 2000000000ULL);
\t\t}
\t\tif (sweet_v2_reap_retired() == 0) {
\t\t\tbreak;
\t\t}
\t}""",
"""\tuint64_t end = iova + bytes;
\twhile (__atomic_load_n(&sweet_retire_count, __ATOMIC_ACQUIRE) != 0) {
\t\tuint32_t wait_fence = 0;
\t\tbool overlap = false;
\t\tIOLockLock(sweet_retire_lock);
\t\tfor (uint32_t i = 0; i < sweet_retire_count; i++) {
\t\t\tstruct sweet_v2_retired *e =
\t\t\t    &sweet_retire_ring[(sweet_retire_head + i) % SWEET_V2_RETIRE_CAP];
\t\t\tif (e->iova != 0 && e->iova < end && iova < e->iova + e->bytes) {
\t\t\t\t/* The range is about to be overwritten by a new BoMap. If this old
\t\t\t\t * entry is not reaped now (e.g. the GPU is resetting), its deferred
\t\t\t\t * unmap must not clear the new BO's PTEs later. */
\t\t\t\te->skip_unmap = true;
\t\t\t\toverlap = true;
\t\t\t\tif (e->fence != 0 && (wait_fence == 0 || (int32_t)(e->fence - wait_fence) > 0)) {
\t\t\t\t\twait_fence = e->fence;
\t\t\t\t}
\t\t\t}
\t\t}
\t\tIOLockUnlock(sweet_retire_lock);
\t\tif (!overlap) {
\t\t\tbreak;
\t\t}
\t\tif (wait_fence != 0) {
\t\t\t(void)sweet_gpu_wait_fence_ns(wait_fence, 2000000000ULL);
\t\t}
\t\tif (sweet_v2_reap_retired() == 0) {
\t\t\tbreak;
\t\t}
\t}""")

rep(
"""\t\t\tif (n < SWEET_V2_REAP_BATCH && cur.iova >= win_base && cur.iova < win_end) {
\t\t\t\tbatch[n++] = cur;
\t\t\t\tiovas[unmaps] = cur.iova;
\t\t\t\tlens[unmaps] = cur.bytes;
\t\t\t\tunmaps++;
\t\t\t} else {""",
"""\t\t\tif (n < SWEET_V2_REAP_BATCH && cur.iova >= win_base && cur.iova < win_end) {
\t\t\t\tbatch[n++] = cur;
\t\t\t\tif (!cur.skip_unmap) {
\t\t\t\t\tiovas[unmaps] = cur.iova;
\t\t\t\t\tlens[unmaps] = cur.bytes;
\t\t\t\t\tunmaps++;
\t\t\t\t}
\t\t\t} else {""")

rep(
"""\t\t\tsweet_retire_ring[tail].pool_pa = dead->pool_pa;
\t\t\tsweet_retire_ring[tail].imported = dead->imported;
\t\t\tsweet_retire_ring[tail].fence = dead->iova != 0 ? sweet_gpu_last_fence() : 0;
\t\t\t__atomic_store_n(&sweet_retire_count, sweet_retire_count + 1, __ATOMIC_RELEASE);
\t\t\tIOLockUnlock(sweet_retire_lock);
\t\t\treturn;
\t\t}
\t\tIOLockUnlock(sweet_retire_lock);
\t\tif (!sweet_v2_wait_oldest_retired()) {
\t\t\tif (dead->iova != 0) {
\t\t\t\tsweet_gpu_unmap_at(dead->iova, dead->bytes);
\t\t\t}
\t\t\tstruct sweet_v2_retired one = {
\t\t\t\tdead->md, dead->bytes, dead->iova, dead->pool_pa, 0, dead->imported
\t\t\t};
\t\t\tsweet_v2_finish_retired_batch(&one, 1);
\t\t\treturn;
\t\t}
\t}
}""",
"""\t\t\tsweet_retire_ring[tail].pool_pa = dead->pool_pa;
\t\t\tsweet_retire_ring[tail].imported = dead->imported;
\t\t\tsweet_retire_ring[tail].skip_unmap = dead->superseded;
\t\t\tsweet_retire_ring[tail].fence = dead->iova != 0 ? sweet_gpu_last_fence() : 0;
\t\t\t__atomic_store_n(&sweet_retire_count, sweet_retire_count + 1, __ATOMIC_RELEASE);
\t\t\tIOLockUnlock(sweet_retire_lock);
\t\t\treturn;
\t\t}
\t\tIOLockUnlock(sweet_retire_lock);
\t\t/* Never unmap a BO whose fence is still pending just because the ring is full:
\t\t * keep waiting for the oldest retired entry (its wait recovers a stalled GPU). */
\t\t(void)sweet_v2_wait_oldest_retired();
\t\tdelay(1000);
\t}
}""")

rep(
"""\tif (bo->iova != 0) {
\t\tsweet_gpu_unmap_at(bo->iova, bo->bytes);
\t}""",
"""\tif (bo->iova != 0 && !bo->superseded) {
\t\tsweet_gpu_unmap_at(bo->iova, bo->bytes);
\t}""")

rep(
"""\t\tif (r == kIOReturnSuccess) {
\t\t\tbo->iova = rq->iova;
\t\t\trp->iova = rq->iova;
\t\t} else if (bo != NULL && bo->iova == 0 && r != kIOReturnBadArgument && r != kIOReturnBusy) {""",
"""\t\tif (r == kIOReturnSuccess) {
\t\t\tbo->iova = rq->iova;
\t\t\trp->iova = rq->iova;
\t\t\t/* A client may free its userland IOVA before BoFree reaches the kernel.
\t\t\t * If a new BO maps over a still-live BO of this client, that old BO's later
\t\t\t * BoFree must not clear the PTEs now belonging to the new BO. */
\t\t\tfor (uint32_t i = 0; i < fBOCap; i++) {
\t\t\t\tSweetV2BO *o = &fBO[i];
\t\t\t\tif (o == bo || o->md == NULL || o->iova == 0) {
\t\t\t\t\tcontinue;
\t\t\t\t}
\t\t\t\tif (o->iova < rq->iova + map_bytes && rq->iova < o->iova + o->bytes) {
\t\t\t\t\to->superseded = true;
\t\t\t\t}
\t\t\t}
\t\t} else if (bo != NULL && bo->iova == 0 && r != kIOReturnBadArgument && r != kIOReturnBusy) {""")

p.write_text(s)
print(f"0190: patched {p} ({len(s)} bytes)")
