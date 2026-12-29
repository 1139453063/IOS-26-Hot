#!/usr/bin/env python3
"""0236: display engine direct scanout from the iOS IOSurface (zero copy).

SweetFramebuffer::presentGPU() first offers each BGRA frame to the board
display driver (xnu/board/sweet/display.c): SDE VIG0 reads the surface's
physical pages through apps_smmu -> IOVA, QSEED3 scales to the UEFI panel
timing, and a LM0 stage-1 color-fill layer keeps the software brightness dim.
If the board driver refuses (w40a, setup failure, SMMU fault) the existing
GPU blit / CPU paths remain as fallback.  Everything is already gated behind
sweetdd=1 in the board driver.

Also logs the PE console geometry and first swapped formats over printf so
the RNDIS live log shows what iOS presents.
"""
from pathlib import Path


def sub(path, old, new, count=1):
    p = Path(path)
    s = p.read_text()
    assert s.count(old) == count, f"{path}: anchor count {s.count(old)} != {count}: {old[:70]!r}"
    p.write_text(s.replace(old, new, count))


f = "iokit/Kernel/arm/SweetFramebuffer.cpp"

# 1) driver entry points + printf (visible in the RNDIS live log; IOLog is not)
sub(f,
    "void sweet_gpu_panel_stride(uint32_t stride);\n"
    "extern int sweet_display_fit_x, sweet_display_fit_y, sweet_display_fit_w, sweet_display_fit_h;\n"
    "extern volatile uint32_t sweet_backlight_alpha;\n"
    "}\n",
    "void sweet_gpu_panel_stride(uint32_t stride);\n"
    "int sweet_display_map_surface(uint64_t key, const uint64_t *pages, uint32_t npages, uint32_t page_size);\n"
    "int sweet_display_show(uint64_t key, uint32_t offset, uint32_t w, uint32_t h, uint32_t pitch);\n"
    "void sweet_display_off(void);\n"
    "void sweet_display_clean_surface(uintptr_t kva, uint32_t len);\n"
    "extern int sweet_display_fit_x, sweet_display_fit_y, sweet_display_fit_w, sweet_display_fit_h;\n"
    "extern volatile uint32_t sweet_backlight_alpha;\n"
    "int printf(const char *fmt, ...);\n"
    "}\n")

# 2) state flag: VIG0 is currently scanning an iOSurface directly
sub(f,
    "\tbool          fGPU;\t\t/* panel switched to the GPU's stride; frames scaled to fit */\n",
    "\tbool          fGPU;\t\t/* panel switched to the GPU's stride; frames scaled to fit */\n"
    "\tbool          fDirectPanel;\t/* VIG0 scans the iOSurface directly (no GPU blit) */\n")

# 3) log PE geometry over printf (RNDIS visible)
sub(f,
    "\t    fWidth, fHeight, fRowBytes, fPhys, fSurface->id, fLogicalW, fLogicalH, fDirectPresent ? 1 : 0);\n"
    "\treturn true;\n",
    "\t    fWidth, fHeight, fRowBytes, fPhys, fSurface->id, fLogicalW, fLogicalH, fDirectPresent ? 1 : 0);\n"
    "\tprintf(\"SWEET FB: PE %ux%u stride %u phys=%#llx surface=%u presented=%ux%u\\n\",\n"
    "\t    fWidth, fHeight, fRowBytes, fPhys, fSurface->id, fLogicalW, fLogicalH);\n"
    "\treturn true;\n")

# 4) log first swapped surfaces (format/pitch) and map the surface for VIG0
sub(f,
    "\tfLastSurfFmt = s->pixelFormat;\n"
    "\tfLastLayerMask = mask;\n",
    "\tfLastSurfFmt = s->pixelFormat;\n"
    "\tfLastLayerMask = mask;\n"
    "\t{\n"
    "\t\tstatic uint32_t dd_surf_logged;\n"
    "\t\tif (dd_surf_logged < 24) {\n"
    "\t\t\tdd_surf_logged++;\n"
    "\t\t\tprintf(\"SWEET DD: surf %u %ux%u fmt=%#x bpr=%u off=%u elem=%ux%u\\n\",\n"
    "\t\t\t    id, s->width, s->height, s->pixelFormat, s->bytesPerRow, s->offset,\n"
    "\t\t\t    s->elementWidth, s->elementHeight);\n"
    "\t\t}\n"
    "\t}\n")
sub(f,
    "\t\tslot = sweet_gpu_map_surface(key, pages, n, PAGE_SIZE);\n"
    "\t}\n",
    "\t\tslot = sweet_gpu_map_surface(key, pages, n, PAGE_SIZE);\n"
    "\t\tsweet_display_map_surface(key, pages, n, PAGE_SIZE);\n"
    "\t}\n")

# 5) try direct scanout before switching the panel to the GPU stride/blit
sub(f,
    "\tif (slot < 0) {\n"
    "\t\ts->release();\n"
    "\t\treturn gpu_fallback(6, \"GPU mapping failed\");\n"
    "\t}\n"
    "\tif (!fGPU) {\n",
    "\tif (slot < 0) {\n"
    "\t\ts->release();\n"
    "\t\treturn gpu_fallback(6, \"GPU mapping failed\");\n"
    "\t}\n"
    "\t{\n"
    "\t\tint dd_enable = 1;\n"
    "\t\tPE_parse_boot_argn(\"sweetdd\", &dd_enable, sizeof(dd_enable));\n"
    "\t\tif (dd_enable != 0) {\n"
    "\t\t\tbool took_dirty = s->takeCpuDirty();\n"
    "\t\t\tif (took_dirty) {\n"
    "\t\t\t\tsweet_display_clean_surface(s->kernelAddress() + s->offset,\n"
    "\t\t\t\t    s->bytesPerRow * s->height);\n"
    "\t\t\t}\n"
    "\t\t\tif (sweet_display_show(key, s->offset, s->width, s->height, s->bytesPerRow)) {\n"
    "\t\t\t\tif (!fDirectPanel) {\n"
    "\t\t\t\t\tprintf(\"SWEET FB: direct scanout surface %u %ux%u pitch=%u (GPU blit bypassed)\\n\",\n"
    "\t\t\t\t\t    id, s->width, s->height, s->bytesPerRow);\n"
    "\t\t\t\t\tfDirectPanel = true;\n"
    "\t\t\t\t}\n"
    "\t\t\t\tsweet_display_fit_x = 0;\n"
    "\t\t\t\tsweet_display_fit_y = 0;\n"
    "\t\t\t\tsweet_display_fit_w = (int)s->width;\n"
    "\t\t\t\tsweet_display_fit_h = (int)s->height;\n"
    "\t\t\t\ts->release();\n"
    "\t\t\t\treturn true;\n"
    "\t\t\t}\n"
    "\t\t\tif (took_dirty) {\n"
    "\t\t\t\ts->markCpuDirty();\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t}\n"
    "\tif (fDirectPanel) {\n"
    "\t\tsweet_display_off();\n"
    "\t\tfDirectPanel = false;\n"
    "\t}\n"
    "\tif (!fGPU) {\n")

# 6) CPU fallback leaves direct scanout and lets present() repaint the panel
sub(f,
    "\tif (!fForceCPU && sweet_gpu_ready() && presentGPU(rec)) {\n"
    "\t\tfLastPresentGPU = true;\n"
    "\t\tfGpuPresents++;\n"
    "\t\treturn;\n"
    "\t}\n"
    "\tif (fForceCPU) {\n",
    "\tif (!fForceCPU && sweet_gpu_ready() && presentGPU(rec)) {\n"
    "\t\tfLastPresentGPU = true;\n"
    "\t\tfGpuPresents++;\n"
    "\t\treturn;\n"
    "\t}\n"
    "\tif (fDirectPanel) {\n"
    "\t\tsweet_display_off();\n"
    "\t\tfDirectPanel = false;\n"
    "\t}\n"
    "\tif (fForceCPU) {\n")

print("0236: SweetFramebuffer direct scanout hook patched")
# stage537.1: VIG0 BGRA format/unpack/op_mode programmed in display.c
