#!/usr/bin/env python3
"""0261: WB->WC managed GPU BOs (ios-hyper gpuMakeMemory pattern), no all-BO flush.

0223 moved v2 BOs to XNU VM pages (correct: the fixed pool overlapped kernel RAM)
but mapped them cacheable and added a full scan of every BO before each submit
and after each fence.  That scan costs milliseconds per submit; turning it off
left CPU cached writes invisible to the non-coherent GPU (icon bars / black
blocks).

Use the ios-hyper allocation instead:
  IOBufferMemoryDescriptor::inTaskWithOptions(NULL,
      kIODirectionInOut | kIOMemoryPageable | kIOMapWriteCombineCache, len, PAGE_SIZE)
prepared and zeroed through one temporary mapping (cleaned), mapped to the
client write-combined, with one DSB before the GPU submit.  No cacheable alias
of the same pages exists, so no per-BO clean/invalidate is needed.
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetAccelerator.cpp")
s = p.read_text()
if "SWEET_V2_WC_BO" in s:
    print("0261: already patched")
    raise SystemExit(0)


def one_replace(old, new, tag):
    global s
    n = s.count(old)
    if n != 1:
        raise SystemExit("0261: %s count=%d" % (tag, n))
    s = s.replace(old, new, 1)


# 1. User mapping of allocated BOs: write-combined (same as ios-hyper *options=0
#    on a WC descriptor; the client asks for kIOMapWriteCombineCache anyway).
one_replace(
    "\t\t*options = (*options & ~kIOMapCacheMask) | kIOMapDefaultCache;\n"
    "\t\t*memory = md;\n",
    "\t\t/* SWEET_V2_WC_BO: write-combined mapping of WC XNU pages (no cacheable alias) */\n"
    "\t\t*options = (*options & ~kIOMapCacheMask) | kIOMapWriteCombineCache;\n"
    "\t\t*memory = md;\n",
    "clientMemoryForType",
)

# 2. BoAlloc: ios-hyper gpuMakeMemory: pageable IOBufferMemoryDescriptor with
#    kIOMapWriteCombineCache, prepared, zeroed through one default-cache map
#    (then cleaned), released.  XNU VM pages, WC user mapping.
one_replace(
    "\t\tIOBufferMemoryDescriptor *bmd = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,\n"
    "\t\t    kIODirectionInOut | kIOMemoryKernelUserShared, len, PAGE_SIZE);\n"
    "\t\tif (bmd == NULL) {\n"
    "\t\t\treturn kIOReturnNoMemory;\n"
    "\t\t}\n"
    "\t\tbzero(bmd->getBytesNoCopy(), len);\n"
    "\t\tIOMemoryDescriptor *md = bmd;\n",
    "\t\t/* SWEET_V2_WC_BO: mirror ios-hyper gpuMakeMemory(): pageable WC descriptor,\n"
    "\t\t * prepared; zero through one temporary map and clean it; map WC to user. */\n"
    "\t\tIOBufferMemoryDescriptor *bmd = IOBufferMemoryDescriptor::inTaskWithOptions(NULL,\n"
    "\t\t    kIODirectionInOut | kIOMemoryPageable | kIOMapWriteCombineCache, len, PAGE_SIZE);\n"
    "\t\tif (bmd == NULL) {\n"
    "\t\t\treturn kIOReturnNoMemory;\n"
    "\t\t}\n"
    "\t\tif (bmd->prepare() != kIOReturnSuccess) {\n"
    "\t\t\tbmd->release();\n"
    "\t\t\treturn kIOReturnNoMemory;\n"
    "\t\t}\n"
    "\t\tIOMemoryMap *passing = bmd->map(kIOMapAnywhere | kIOMapDefaultCache);\n"
    "\t\tif (passing == NULL) {\n"
    "\t\t\tbmd->complete();\n"
    "\t\t\tbmd->release();\n"
    "\t\t\treturn kIOReturnNoMemory;\n"
    "\t\t}\n"
    "\t\tbzero((void *)passing->getVirtualAddress(), len);\n"
    "\t\tflush_dcache64((addr64_t)passing->getVirtualAddress(), (unsigned)len, FALSE);\n"
    "\t\t__asm__ volatile (\"dsb sy\" ::: \"memory\");\n"
    "\t\tpassing->release();\n"
    "\t\tIOMemoryDescriptor *md = bmd;\n",
    "BoAlloc",
)

# 3. The old all-BO clean/invalidate loops are not needed with WC memory:
#    default them off (boot args can still turn them on for an experiment).
one_replace(
    "\t\tint s = 1, w = 1, l = 1;\n",
    "\t\tint s = 0, w = 0, l = 0;\t/* SWEET_V2_WC_BO: no cacheable alias */\n",
    "flush_defaults",
)

# 4. One DSB before the GPU reads the WC host writes (command stream,
#    descriptors, textures).  GPU completion ordering already handles coherency
#    for the GPU->CPU direction: WC is non-cacheable, reads go to memory.
one_replace(
    "\t\tbool busy = false;\n"
    "\t\tuint32_t fence = sweet_gpu_submit_v2(iova, dw, rq->buffer_count, &busy);\n",
    "\t\t/* SWEET_V2_WC_BO: drain the CPU write-combining buffers before submit. */\n"
    "\t\t__asm__ volatile (\"dsb sy\" ::: \"memory\");\n"
    "\t\tbool busy = false;\n"
    "\t\tuint32_t fence = sweet_gpu_submit_v2(iova, dw, rq->buffer_count, &busy);\n",
    "submit_dsb",
)

p.write_text(s)
print("0261: patched SweetAccelerator.cpp (WC managed BOs, DSB before submit, flush defaults off)")
