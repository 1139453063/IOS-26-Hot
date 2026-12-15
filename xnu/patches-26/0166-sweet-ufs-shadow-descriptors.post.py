#!/usr/bin/env python3
"""0166: keep the UTRD/UCD in cacheable shadows and mirror init traces.

Runs after the patch loop (cwd = xnu checkout). Idempotent on anchors, so it
does not depend on the exact context lines the earlier patches leave behind.
"""
import pathlib
import sys

path = pathlib.Path("bsd/dev/sweet_ufs.c")
s = path.read_text()
if "ufs_utrd" in s:
    print("0166: already applied")
    sys.exit(0)


def replace(old, new, what):
    global s
    if s.count(old) != 1:
        print(f"0166: anchor failed: {what} ({s.count(old)} hits)")
        sys.exit(1)
    s = s.replace(old, new, 1)


replace(
    'static LCK_GRP_DECLARE(sweet_ufs_grp, "sweet_ufs");',
    'bool sweet_show = true;                 /* mirror init traces to the console */\n'
    '\n'
    'static LCK_GRP_DECLARE(sweet_ufs_grp, "sweet_ufs");',
    "sweet_show flag",
)

helpers = '''/*
 * Build the UTRD/UCD in ordinary cacheable memory and copy them across with
 * 32-bit accesses only: the ml_io_map window is device memory, and clang turns
 * memcpy/bzero over these structures into wider stores at offsets that the
 * architecture refuses there.
 */
static struct utrd ufs_utrd;
static struct ucd ufs_ucd;

static void
dma_out(void *dst_io, const void *src, size_t len)
{
	volatile uint32_t *d = (volatile uint32_t *)dst_io;
	const uint32_t *s = (const uint32_t *)src;
	for (size_t i = 0; i < len / 4; i++) {
		d[i] = s[i];
	}
}

static void
dma_in(void *dst, const void *src_io, size_t len)
{
	uint32_t *d = (uint32_t *)dst;
	const volatile uint32_t *s = (const volatile uint32_t *)src_io;
	for (size_t i = 0; i < len / 4; i++) {
		d[i] = s[i];
	}
}

'''

replace(
    "static int\nufs_scsi(const uint8_t *cdb, unsigned cdb_len, uint32_t len, bool write)",
    helpers + "static int\nufs_scsi(const uint8_t *cdb, unsigned cdb_len, uint32_t len, bool write)",
    "helpers",
)

replace(
    "\tstruct utrd *utrd = (struct utrd *)(su.dma + DMA_UTRL);\n"
    "\tstruct ucd *ucd = (struct ucd *)(su.dma + DMA_UCD);",
    "\tstruct utrd *utrd = &ufs_utrd;\n"
    "\tstruct ucd *ucd = &ufs_ucd;",
    "shadow pointers",
)

replace(
    "\tif (su.cache) {\n\t\tdma_clean(DMA_UTRL, sizeof(*utrd));",
    "\t/* Hand the descriptors over with aligned 32-bit stores only. */\n"
    "\tdma_out((void *)(su.dma + DMA_UTRL), utrd, sizeof(*utrd));\n"
    "\tdma_out((void *)(su.dma + DMA_UCD), ucd, sizeof(*ucd));\n"
    "\n"
    "\tif (su.cache) {\n\t\tdma_clean(DMA_UTRL, sizeof(*utrd));",
    "descriptor handoff",
)

replace(
    "\tuint32_t ocs = utrd->dw2 & 0xff;",
    "\tdma_in(utrd, (const void *)(su.dma + DMA_UTRL), sizeof(*utrd));\n"
    "\tdma_in(ucd, (const void *)(su.dma + DMA_UCD), sizeof(*ucd));\n"
    "\n"
    "\tuint32_t ocs = utrd->dw2 & 0xff;",
    "response copy back",
)

replace(
    "\t\tsweet_log_append(buf, n);",
    "\t\textern bool sweet_show;\n"
    "\t\tif (sweet_show) {\n"
    "\t\t\tprintf(\"%s\", buf);\n"
    "\t\t}\n"
    "\t\tsweet_log_append(buf, n);",
    "console mirror",
)

replace(
    '\tuint32_t aux = 0;\n\tPE_parse_boot_argn("ufsaux", &aux, sizeof(aux));',
    "\tsweet_show = false;                 /* the driver is up: stop mirroring */\n"
    '\tuint32_t aux = 0;\n\tPE_parse_boot_argn("ufsaux", &aux, sizeof(aux));',
    "mirror off",
)

path.write_text(s)
print("0166: applied")