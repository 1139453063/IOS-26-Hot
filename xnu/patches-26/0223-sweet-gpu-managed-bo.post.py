#!/usr/bin/env python3
"""0223: v2 GPU BOs from XNU VM pages instead of the fixed 944 MB pool.

The pool ranges (0xc4000000.., 0xe1000000..) are inside XNU's managed RAM on
sweet, so GPU BOs overlapped user pages (pmap_assert_free at 0xc4140000, and
backboardd's 228s BoAlloc warnings at 0xc41c0000).  Allocate each v2 BO as a
wired kernel+user IOBufferMemoryDescriptor (XNU VM pages), map it cacheably to
the user, and do the non-coherent GPU cache maintenance in the kernel:
clean+invalidate all managed BOs before a submit, and invalidate again after a
fence completes so CPU reads see GPU writes.  BO free releases the descriptor
back to XNU VM.
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetAccelerator.cpp")
s = p.read_text()
if "SWEET_V2_MANAGED_BO" in s:
    print("0223: already patched")
    raise SystemExit(0)


def one_replace(old, new, tag):
    global s
    n = s.count(old)
    if n != 1:
        raise SystemExit("0223: %s count=%d" % (tag, n))
    s = s.replace(old, new, 1)


# 1. CPU mappings of allocated BOs must be cacheable now (XNU managed pages;
#    WC alias of cacheable managed RAM loses writes).
one_replace(
    "\t\t*options = (*options & ~kIOMapCacheMask) | kIOMapWriteCombineCache;\n"
    "\t\t*memory = md;\n",
    "\t\t/* SWEET_V2_MANAGED_BO: cacheable mapping; the kernel maintains dcache \n"
    "\t\t * around submits and fence completion because the GPU does not snoop. */\n"
    "\t\t*options = (*options & ~kIOMapCacheMask) | kIOMapDefaultCache;\n"
    "\t\t*memory = md;\n",
    "clientMemoryForType",
)

# 2. Free path: pool_pa == 0 now means an XNU IOBufferMemoryDescriptor BO;
#    dropping our reference returns its wired pages to XNU VM.
one_replace(
    "\t\tif (batch[i].imported) {\n"
    "\t\t\tbatch[i].md->complete();\n"
    "\t\t\tbatch[i].md->release();\n"
    "\t\t} else {\n"
    "\t\t\tsweet_pool_release(batch[i].md, batch[i].pool_pa);\n"
    "\t\t}\n",
    "\t\tif (batch[i].imported) {\n"
    "\t\t\tbatch[i].md->complete();\n"
    "\t\t\tbatch[i].md->release();\n"
    "\t\t} else if (batch[i].pool_pa != 0) {\n"
    "\t\t\tsweet_pool_release(batch[i].md, batch[i].pool_pa);\n"
    "\t\t} else {\n"
    "\t\t\t/* SWEET_V2_MANAGED_BO: release IOBufferMemoryDescriptor back to XNU VM */\n"
    "\t\t\tbatch[i].md->release();\n"
    "\t\t}\n",
    "retired_batch",
)

one_replace(
    "\t} else {\n"
    "\t\tfPoolBytes -= bo->md->getLength();\n"
    "\t\tsweet_pool_release(bo->md, bo->pool_pa);\n"
    "\t}\n",
    "\t} else if (bo->pool_pa != 0) {\n"
    "\t\tfPoolBytes -= bo->md->getLength();\n"
    "\t\tsweet_pool_release(bo->md, bo->pool_pa);\n"
    "\t} else {\n"
    "\t\t/* SWEET_V2_MANAGED_BO */\n"
    "\t\tfPoolBytes -= bo->md->getLength();\n"
    "\t\tbo->md->release();\n"
    "\t}\n",
    "v2Release",
)

# 3. BoAlloc: allocate wired XNU VM pages (kernel+user shared buffer) instead
#    of taking physical pages from the overlapping fixed pool.
one_replace(
    "\t\t/* memory XNU does not manage (sweet_gpu.c: no cacheable alias), zeroed through a WC kernel view */\n"
    "\t\t(void)sweet_v2_reap_retired();\n"
    "\t\tsweet_zombie_sweep();\n"
    "\t\tuint64_t len = round_page_64(rq->bytes), pa = 0;\n"
    "\t\tuint64_t cap_bytes = 0, reserve_bytes = 0;\n"
    "\t\tsweet_v2_pool_limits(&cap_bytes, &reserve_bytes);\n"
    "\t\twhile (!fSystem && fPoolBytes + len <= cap_bytes &&\n"
    "\t\t    sweet_gpu_pool_avail() < len + reserve_bytes &&\n"
    "\t\t    sweet_v2_wait_oldest_retired()) {\n"
    "\t\t}\n"
    "\t\tif (!v2PoolAllowed(len)) {\n"
    "\t\t\treturn kIOReturnNoMemory;\n"
    "\t\t}\n"
    "\t\twhile (sweet_gpu_pool_try_alloc(len, &pa)) {\n"
    "\t\t\tif (!sweet_v2_wait_oldest_retired()) {\n"
    "\t\t\t\tif (sweet_gpu_pool_alloc(len, &pa)) {\n"
    "\t\t\t\t\treturn kIOReturnNoMemory;\n"
    "\t\t\t\t}\n"
    "\t\t\t\tbreak;\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t\tIOMemoryDescriptor *md = IOMemoryDescriptor::withPhysicalAddress(pa, len, kIODirectionInOut);\n"
    "\t\tIOMemoryMap *km = md != NULL ? md->map(kIOMapWriteCombineCache) : NULL;\n"
    "\t\tif (km == NULL) {\n"
    "\t\t\tOSSafeReleaseNULL(md);\n"
    "\t\t\tsweet_gpu_pool_free(pa, len);\n"
    "\t\t\treturn kIOReturnNoMemory;\n"
    "\t\t}\n"
    "\t\tbzero((void *)km->getVirtualAddress(), len);\n"
    "\t\t__asm__ volatile (\"dsb sy\" ::: \"memory\");\n"
    "\t\tkm->release();\n"
    "\t\tIOLockLock(fLock);\n"
    "\t\tuint64_t h = 0;\n"
    "\t\tIOReturn r = v2NewSlot(md, rq->bytes, false, &h);\n"
    "\t\tif (r == kIOReturnSuccess) {\n"
    "\t\t\tfBO[h - 1].pool_pa = pa;\n"
    "\t\t\tfPoolBytes += len;\n"
    "\t\t\tif (fPoolBytes > fPoolPeak) {\n"
    "\t\t\t\tuint64_t prevPeak = fPoolPeak;\n"
    "\t\t\t\tfPoolPeak = fPoolBytes;\n"
    "\t\t\t\tif ((fPoolPeak >> 26) != (prevPeak >> 26)) {\n"
    "\t\t\t\t\tIOLog(\"SWEET MTL: v2 %s peak %llu MB of GPU pool\\n\", fName, fPoolPeak >> 20);\n"
    "\t\t\t\t}\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t\tIOLockUnlock(fLock);\n"
    "\t\tif (r != kIOReturnSuccess) {\n"
    "\t\t\tmd->release();\n"
    "\t\t\tsweet_gpu_pool_free(pa, len);\n"
    "\t\t\treturn r;\n"
    "\t\t}\n"
    "\t\trp->handle = h;\n"
    "\t\treturn kIOReturnSuccess;\n",
    "\t\t/* SWEET_V2_MANAGED_BO: BO pages come from XNU VM as a wired kernel+user\n"
    "\t\t * IOBufferMemoryDescriptor; each GPU IOVA is mapped 4K per page in BoMap. */\n"
    "\t\t(void)sweet_v2_reap_retired();\n"
    "\t\tsweet_zombie_sweep();\n"
    "\t\tuint64_t len = round_page_64(rq->bytes);\n"
    "\t\tIOBufferMemoryDescriptor *bmd = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,\n"
    "\t\t    kIODirectionInOut | kIOMemoryKernelUserShared, len, PAGE_SIZE);\n"
    "\t\tif (bmd == NULL) {\n"
    "\t\t\treturn kIOReturnNoMemory;\n"
    "\t\t}\n"
    "\t\tbzero(bmd->getBytesNoCopy(), len);\n"
    "\t\tIOMemoryDescriptor *md = bmd;\n"
    "\t\tIOLockLock(fLock);\n"
    "\t\tuint64_t h = 0;\n"
    "\t\tIOReturn r = v2NewSlot(md, rq->bytes, false, &h);\n"
    "\t\tif (r == kIOReturnSuccess) {\n"
    "\t\t\tfBO[h - 1].pool_pa = 0;\n"
    "\t\t\tfPoolBytes += len;\n"
    "\t\t\tif (fPoolBytes > fPoolPeak) {\n"
    "\t\t\t\tuint64_t prevPeak = fPoolPeak;\n"
    "\t\t\t\tfPoolPeak = fPoolBytes;\n"
    "\t\t\t\tif ((fPoolPeak >> 26) != (prevPeak >> 26)) {\n"
    "\t\t\t\t\tIOLog(\"SWEET MTL: v2 %s managed BO peak %llu MB (%llu MB buffer)\\n\", fName, fPoolPeak >> 20, len >> 20);\n"
    "\t\t\t\t}\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t\tIOLockUnlock(fLock);\n"
    "\t\tif (r != kIOReturnSuccess) {\n"
    "\t\t\tmd->release();\n"
    "\t\t\treturn r;\n"
    "\t\t}\n"
    "\t\trp->handle = h;\n"
    "\t\treturn kIOReturnSuccess;\n",
    "BoAlloc",
)

# 4. Cache maintenance helpers + hooks around submit / wait fence.
one_replace(
    "/* Unmap from the GPU, unwire, drop (pool memory: once no task maps it any more) */\n",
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
    "}\n"
    "\n"
    "/* Unmap from the GPU, unwire, drop (pool memory: once no task maps it any more) */\n",
    "flush_helper",
)

one_replace(
    "\t\tif (rq->wait_fence != 0 && sweet_gpu_wait_fence_ns((uint32_t)rq->wait_fence, rq->wait_timeout_ns)) {\n"
    "\t\t\treturn kIOReturnTimeout;\n"
    "\t\t}\n"
    "\t\tbool busy = false;\n",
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
    "submit_flush",
)

one_replace(
    "\tcase NativeAdrenoMethodWaitFence: {\n"
    "\t\tV2_IN(NativeAdrenoAbiWaitFence);\n"
    "\t\treturn sweet_gpu_wait_fence_ns((uint32_t)rq->fence, rq->timeout_ns) ? kIOReturnTimeout : kIOReturnSuccess;\n"
    "\t}\n",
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
    "waitfence_flush",
)

p.write_text(s)
print("0223: patched SweetAccelerator.cpp (managed BOs + cache maintenance)")