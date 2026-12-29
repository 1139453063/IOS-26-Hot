/*
 * Milestone 4: act as iBoot for xnu.
 *
 * mkpayload.py already resolved the kernel's chained fixups and built the
 * ADT, so this only has to: find the payload in the ABL ramdisk, copy the
 * segments to phys_base + (vmaddr - virt_base), place the ADT and
 * boot_args behind the kernel, and jump to the entry point with the MMU
 * and caches off, x0 = boot_args (physical).
 */
#include <stdint.h>
#include "fdt.h"
#include "loader.h"
#include "ramlog.h"
#include "log.h"

#define BOOT_LINE_LENGTH_V1	608
#define BOOT_LINE_LENGTH_V2	1024
#define PAGE_16K		0x4000UL

struct payload_seg {
	uint64_t vmaddr, vmsize, file_off, file_size;
};

struct payload_hdr {
	char magic[8];
	uint32_t version, nsegs;
	uint64_t virt_base, entry_va, adt_off, adt_size, kernel_end;
	uint64_t phys_base, mem_size;
};

struct payload_v1 {
	struct payload_hdr h;
	char cmdline[BOOT_LINE_LENGTH_V1];
	struct payload_seg segs[];
};

struct payload_v2 {
	struct payload_hdr h;
	char cmdline[BOOT_LINE_LENGTH_V2];
	struct payload_seg segs[];
};

/* pexpert/pexpert/arm64/boot.h, Revision/Version 2 (v1 = xnu-8796 608B, v2 = xnu-12377 1024B) */
struct boot_video {
	uint64_t v_baseAddr, v_display, v_rowBytes, v_width, v_height, v_depth;
};

struct boot_args_v1 {
	uint16_t Revision, Version;
	uint64_t virtBase, physBase, memSize, topOfKernelData;
	struct boot_video Video;
	uint32_t machineType;
	uint64_t deviceTreeP;
	uint32_t deviceTreeLength;
	char CommandLine[BOOT_LINE_LENGTH_V1];
	uint64_t bootFlags, memSizeActual;
};

struct boot_args_v2 {
	uint16_t Revision, Version;
	uint64_t virtBase, physBase, memSize, topOfKernelData;
	struct boot_video Video;
	uint32_t machineType;
	uint64_t deviceTreeP;
	uint32_t deviceTreeLength;
	char CommandLine[BOOT_LINE_LENGTH_V2];
	uint64_t bootFlags, memSizeActual;
};

_Static_assert(sizeof(struct payload_hdr) == 0x48, "payload common header layout");
_Static_assert(__builtin_offsetof(struct payload_v1, segs) == 0x2a8, "payload v1 header layout");
_Static_assert(__builtin_offsetof(struct payload_v2, segs) == 0x448, "payload v2 header layout");
_Static_assert(__builtin_offsetof(struct boot_args_v1, Video) == 40, "boot_args v1 Video layout");
_Static_assert(__builtin_offsetof(struct boot_args_v1, CommandLine) == 108, "boot_args v1 CommandLine layout");
_Static_assert(__builtin_offsetof(struct boot_args_v1, bootFlags) == 0x2d0, "boot_args v1 bootFlags layout");
_Static_assert(__builtin_offsetof(struct boot_args_v1, memSizeActual) == 0x2d8, "boot_args v1 memSizeActual layout");
_Static_assert(sizeof(struct boot_args_v1) == 736, "boot_args v1 size");
_Static_assert(__builtin_offsetof(struct boot_args_v2, Video) == 40, "boot_args v2 Video layout");
_Static_assert(__builtin_offsetof(struct boot_args_v2, CommandLine) == 108, "boot_args v2 CommandLine layout");
_Static_assert(__builtin_offsetof(struct boot_args_v2, bootFlags) == 0x470, "boot_args v2 bootFlags layout");
_Static_assert(__builtin_offsetof(struct boot_args_v2, memSizeActual) == 0x478, "boot_args v2 memSizeActual layout");
_Static_assert(sizeof(struct boot_args_v2) == 1152, "boot_args v2 size");

/* MMU off: everything is Device memory, so copy in aligned 8-byte words. */
static void copy64(uintptr_t dst, uintptr_t src, uint64_t n)
{
	volatile uint64_t *d = (volatile uint64_t *)dst;
	volatile const uint64_t *s = (volatile const uint64_t *)src;
	for (uint64_t i = 0; i < (n + 7) / 8; i++)
		d[i] = s[i];
}

static void zero64(uintptr_t dst, uint64_t n)
{
	volatile uint64_t *d = (volatile uint64_t *)dst;
	for (uint64_t i = 0; i < n / 8; i++)
		d[i] = 0;
}

static int magic_ok(const char *m)
{
	static const char want[] = "SWEETXNU";
	for (int i = 0; i < 8; i++)
		if (m[i] != want[i])
			return 0;
	return 1;
}

typedef void (*xnu_entry_t)(uint64_t boot_args_pa);

/* start.S: runtime address of the end of the loaded shim image */
extern char *shim_image_end(void);

static uintptr_t appended_payload(void)
{
	uintptr_t e = (uintptr_t)shim_image_end();
	return (e + 15) & ~(uintptr_t)15;
}

int loader_has_payload(uintptr_t dtb)
{
	uint64_t rd_start;
	if (fdt_chosen_u64(dtb, "linux,initrd-start", &rd_start) &&
	    magic_ok(((const struct payload_hdr *)rd_start)->magic))
		return 1;
	return magic_ok(((const struct payload_hdr *)appended_payload())->magic);
}

const char *loader_boot(uintptr_t dtb, const struct loader_fb *fb)
{
	uint64_t rd_start, rd_end;

	if (!fdt_chosen_u64(dtb, "linux,initrd-start", &rd_start) ||
	    !fdt_chosen_u64(dtb, "linux,initrd-end", &rd_end) ||
	    !magic_ok(((const struct payload_hdr *)rd_start)->magic)) {
		/* payload appended to our own kernel image (ABL pins ramdisk_size) */
		rd_start = appended_payload();
		rd_end = 0;
		log_printf("loader: appended payload at %lx\n", rd_start);
	} else {
		log_printf("loader: initrd %lx-%lx\n", rd_start, rd_end);
	}

	const struct payload_hdr *p = (const struct payload_hdr *)rd_start;
	if (!magic_ok(p->magic))
		return "no SWEETXNU payload";
	if (!rd_end)
		rd_end = rd_start + p->adt_off + p->adt_size;
	if ((p->version != 1 && p->version != 2) || (p->adt_off & 7) || (rd_start & 7))
		return "bad payload header";

	const char *p_cmdline;
	const struct payload_seg *segs;
	uint32_t boot_line_len;
	if (p->version == 1) {
		const struct payload_v1 *p1 = (const struct payload_v1 *)rd_start;
		p_cmdline = p1->cmdline;
		segs = p1->segs;
		boot_line_len = BOOT_LINE_LENGTH_V1;
	} else {
		const struct payload_v2 *p2 = (const struct payload_v2 *)rd_start;
		p_cmdline = p2->cmdline;
		segs = p2->segs;
		boot_line_len = BOOT_LINE_LENGTH_V2;
	}

	uint64_t pa_of_va_base = p->phys_base - p->virt_base;	/* pa = va + this */
	log_printf("loader: v%u phys %lx size %lx virt %lx entry %lx\n", p->version,
		   p->phys_base, p->mem_size, p->virt_base, p->entry_va);

	/* Fingerprint the payload we are about to run, and echo the boot-args it
	 * carries: this is the only way to tell from the next boot's screen
	 * whether the boot image we flashed is the one that actually booted.
	 * stage539: fingerprint a 64 KiB head + 64 KiB tail sample instead of
	 * CRC32-ing every byte of the ~58 MB payload with the MMU and caches off
	 * (that byte loop was ~39 s of pre-Darwin boot time). */
	{
		const unsigned char *q = (const unsigned char *)rd_start;
		uint64_t n = rd_end - rd_start;
		uint64_t head = n < 65536 ? n : 65536;
		uint64_t tail_start = n > 65536 ? n - 65536 : head;
		uint32_t crc = 0xffffffffu;
		for (uint64_t i = 0; i < head; i++) {
			crc ^= q[i];
			for (int b = 0; b < 8; b++)
				crc = (crc >> 1) ^ (0xedb88320u & (uint32_t)(-(int32_t)(crc & 1)));
		}
		for (uint64_t i = tail_start; i < n; i++) {
			crc ^= q[i];
			for (int b = 0; b < 8; b++)
				crc = (crc >> 1) ^ (0xedb88320u & (uint32_t)(-(int32_t)(crc & 1)));
		}
		log_printf("loader: payload len %lx crc %x\n", (uint64_t)n, ~crc);
		log_printf("loader: args %s\n", p_cmdline);
	}

	/* The payload must not overlap where the kernel goes. */
	if (rd_end > p->phys_base && rd_start < p->phys_base + p->mem_size)
		return "ramdisk overlaps kernel memory";

	for (uint32_t i = 0; i < p->nsegs; i++) {
		const struct payload_seg *s = &segs[i];
		uintptr_t dst = s->vmaddr + pa_of_va_base;
		copy64(dst, rd_start + s->file_off, s->file_size);
		if (s->vmsize > s->file_size)
			zero64(dst + ((s->file_size + 7) & ~7UL), s->vmsize - ((s->file_size + 7) & ~7UL));
	}
	log_printf("loader: %u segments, end %lx\n", p->nsegs, p->kernel_end + pa_of_va_base);

	/* ADT, then boot_args, behind the kernel; everything below topOfKernelData is ours. */
	uintptr_t adt_pa = p->kernel_end + pa_of_va_base;
	copy64(adt_pa, rd_start + p->adt_off, p->adt_size);
	uintptr_t ba_pa = (adt_pa + p->adt_size + PAGE_16K - 1) & ~(PAGE_16K - 1);
	uintptr_t top = ba_pa + PAGE_16K;

	zero64(ba_pa, PAGE_16K);
	volatile struct boot_args_v2 *ba = (volatile struct boot_args_v2 *)ba_pa;
	ba->Revision = 2;
	ba->Version = 2;
	ba->virtBase = p->virt_base;
	ba->physBase = p->phys_base;
	ba->memSize = p->mem_size;
	ba->topOfKernelData = top;
	ba->Video.v_baseAddr = fb->base;
	/* v_display 0 => XNU creates its TEXT console (chars drawn into the fb)
	 * instead of the graphics console (progress bar only, no kernel text). */
	ba->Video.v_display = 0;
	ba->Video.v_rowBytes = fb->stride;
	ba->Video.v_width = fb->width;
	ba->Video.v_height = fb->height;
	ba->Video.v_depth = 32;
	ba->deviceTreeP = adt_pa - pa_of_va_base;	/* xnu reads it with the MMU on: a VA */
	ba->deviceTreeLength = (uint32_t)p->adt_size;
	for (uint32_t i = 0; i < boot_line_len; i++)
		ba->CommandLine[i] = p_cmdline[i];
	if (p->version == 1)
		((volatile struct boot_args_v1 *)ba_pa)->memSizeActual = p->mem_size;
	else
		ba->memSizeActual = p->mem_size;
	log_printf("loader: boot_args (v%u) %lx top %lx\n", p->version, (uint64_t)ba_pa, (uint64_t)top);

	/* ring_va, total_va in the last 16 bytes of the cmdline field (mkpayload.py) */
	uint64_t ring_va, total_va;
	__builtin_memcpy(&ring_va, &p_cmdline[boot_line_len - 16], 8);
	__builtin_memcpy(&total_va, &p_cmdline[boot_line_len - 8], 8);
	if (ring_va && total_va)
		ramlog_arm(ring_va + pa_of_va_base, total_va + pa_of_va_base);

	uintptr_t entry_pa = p->entry_va + pa_of_va_base;
	log_printf("loader: jump %lx\n", (uint64_t)entry_pa);
	if (fb->before_jump)
		fb->before_jump();

	/* Everything was written with the MMU and caches off; drop any stale I-cache lines too. */
	__asm__ volatile("dsb sy; ic iallu; dsb sy; isb" ::: "memory");
	((xnu_entry_t)entry_pa)(ba_pa);
	return "xnu returned";
}
