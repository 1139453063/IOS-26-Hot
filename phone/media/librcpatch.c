/* librcpatch.dylib - global per-process LRCPC2 (LDAPUR) -> LDUR rewrite.
 *
 * The Snapdragon 855 (Cortex-A76, ARMv8.2) lacks FEAT_LRCPC2.  iOS 27
 * system libraries contain LDAPUR acquire loads that trap into the kernel
 * sleh emulator millions of times per second.  SpringBoard/backboardd
 * already carry an in-process scan in libhot_sysfix; this small dylib is
 * injected into every process (via the exec_inject @all rule) and patches
 * only the hottest offenders, CoreData and IDSFoundation, in that process's
 * own COW mapping of the dyld shared cache.
 *
 * LDAPUR and LDAPURSW are replaced by the matching LDUR forms with the same
 * Rn/Rt/imm (opcode XOR 0x21000000).  On our single-cache-coherent A76
 * plain loads preserve value semantics and remove every per-access trap.
 */
#include <mach/mach.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <unistd.h>
#include <fcntl.h>

static bool
rc_is_ldapur(uint32_t w)
{
	uint32_t hi = w & 0xFFC00000u;

	return hi == 0xD9400000u || hi == 0x99400000u || hi == 0x99800000u ||
	    hi == 0x59400000u || hi == 0x59C00000u ||
	    hi == 0x19400000u || hi == 0x19C00000u;
}

static void
rc_flush_icache(void *p, size_t len)
{
	uintptr_t start = (uintptr_t)p & ~(uintptr_t)15;
	uintptr_t end = ((uintptr_t)p + len + 15) & ~(uintptr_t)15;

	for (uintptr_t a = start; a < end; a += 16) {
		__asm__ volatile("dc cvau, %0" :: "r"(a));
	}
	__asm__ volatile("dsb ish" ::: "memory");
	for (uintptr_t a = start; a < end; a += 16) {
		__asm__ volatile("ic ivau, %0" :: "r"(a));
	}
	__asm__ volatile("dsb ish" ::: "memory");
	__asm__ volatile("isb" ::: "memory");
}

static bool
rc_is_target_name(const char *name)
{
	static const char *const suffixes[] = {
		"/CoreData",
		"/IDSFoundation",
	};
	size_t nlen;

	if (name == NULL) {
		return false;
	}
	nlen = strlen(name);
	for (size_t i = 0; i < sizeof(suffixes) / sizeof(suffixes[0]); i++) {
		size_t slen = strlen(suffixes[i]);
		if (nlen >= slen && strcmp(name + nlen - slen, suffixes[i]) == 0) {
			return true;
		}
	}
	return false;
}

static void
rc_patch_image(const struct mach_header *mh)
{
	const struct mach_header_64 *mh64;
	const struct load_command *lc;
	uint64_t header_vmaddr = 0;
	bool have_text = false;
	long ps = sysconf(_SC_PAGESIZE);
	unsigned patched = 0, failed = 0, sections = 0;
	const char *name = NULL;
	uint32_t icount;

	if (mh == NULL || mh->magic != MH_MAGIC_64) {
		return;
	}
	icount = _dyld_image_count();
	for (uint32_t k = 0; k < icount; k++) {
		if (_dyld_get_image_header(k) == mh) {
			name = _dyld_get_image_name(k);
			break;
		}
	}
	if (!rc_is_target_name(name)) {
		return;
	}
	mh64 = (const struct mach_header_64 *)mh;
	if (ps <= 0) {
		ps = 16384;
	}

	lc = (const struct load_command *)((const uint8_t *)mh + sizeof(*mh64));
	for (uint32_t c = 0; c < mh64->ncmds; c++) {
		if (lc->cmd == LC_SEGMENT_64) {
			const struct segment_command_64 *seg = (const void *)lc;
			if (strncmp(seg->segname, "__TEXT", 16) == 0) {
				header_vmaddr = seg->vmaddr;
				have_text = true;
				break;
			}
		}
		if (lc->cmdsize == 0) {
			break;
		}
		lc = (const struct load_command *)((const uint8_t *)lc + lc->cmdsize);
	}
	if (!have_text) {
		return;
	}

	lc = (const struct load_command *)((const uint8_t *)mh + sizeof(*mh64));
	for (uint32_t c = 0; c < mh64->ncmds; c++) {
		if (lc->cmd == LC_SEGMENT_64) {
			const struct segment_command_64 *seg = (const void *)lc;
			const struct section_64 *sects = (const void *)(seg + 1);
			for (uint32_t s = 0; s < seg->nsects; s++) {
				const struct section_64 *sec = &sects[s];
				if ((sec->flags & (S_ATTR_PURE_INSTRUCTIONS |
				    S_ATTR_SOME_INSTRUCTIONS)) == 0 || sec->size < 4) {
					continue;
				}
				if (sec->addr < header_vmaddr) {
					continue;
				}
				uintptr_t base = (uintptr_t)mh + (uintptr_t)(sec->addr - header_vmaddr);
				size_t nins = (size_t)sec->size / 4;
				volatile uint32_t *wp = (volatile uint32_t *)base;
				unsigned hits = 0;
				for (size_t i = 0; i < nins; i++) {
					if (rc_is_ldapur(wp[i])) {
						hits++;
					}
				}
				if (hits == 0) {
					continue;
				}
				sections++;
				vm_address_t pstart = (vm_address_t)base & ~((vm_address_t)ps - 1);
				vm_address_t pend = ((vm_address_t)base + (vm_size_t)sec->size + ps - 1) & ~((vm_address_t)ps - 1);
				kern_return_t kr = vm_protect(mach_task_self(), pstart,
				    pend - pstart, FALSE,
				    VM_PROT_READ | VM_PROT_WRITE | VM_PROT_EXECUTE | VM_PROT_COPY);
				if (kr != KERN_SUCCESS) {
					failed += hits;
					continue;
				}
				for (size_t i = 0; i < nins; i++) {
					uint32_t cur = wp[i];
					if (rc_is_ldapur(cur)) {
						wp[i] = cur ^ 0x21000000u;
						patched++;
					}
				}
				rc_flush_icache((void *)base, (size_t)sec->size);
				(void)vm_protect(mach_task_self(), pstart, pend - pstart, FALSE,
				    VM_PROT_READ | VM_PROT_EXECUTE);
			}
		}
		if (lc->cmdsize == 0) {
			break;
		}
		lc = (const struct load_command *)((const uint8_t *)lc + lc->cmdsize);
	}

	if (patched != 0 || failed != 0) {
		char line[256];
		int n = snprintf(line, sizeof(line),
		    "rcpatch pid=%d %s: patched=%u failed=%u sections=%u\n",
		    (int)getpid(), name, patched, failed, sections);
		if (n > 0) {
			int fd = open("/private/var/local/rcpatch.log",
			    O_WRONLY | O_CREAT | O_APPEND, 0644);
			if (fd >= 0) {
				(void)write(fd, line, (size_t)n);
				(void)close(fd);
			}
		}
	}
}

static void
rc_image_added(const struct mach_header *mh, intptr_t slide)
{
	(void)slide;
	rc_patch_image(mh);
}

__attribute__((constructor))
static void
rc_init(void)
{
	/* Never let our injected environment leak into children; the kernel
	 * inserts the library again for every exec anyway. */
	(void)unsetenv("DYLD_INSERT_LIBRARIES");
	_dyld_register_func_for_add_image(rc_image_added);
}
