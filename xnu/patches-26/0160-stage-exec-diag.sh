#!/bin/bash
# Exec diagnostics for the "Process 1 exec failed, errno 8" wall.
#
# errno 8 is ENOEXEC, which in kern_exec.c can only come from
#   - exec_check_permissions(): va_data_size == 0            (zero-length file)
#   - exec_activate_image():    no activator claimed the file (bad magic /
#     filetype, i.e. the first 4 KiB read did not look like a Mach-O)
# so print, for every exec, the path, the vnode size/mode, the read residual
# and the first 16 header bytes, plus each activator's verdict.
set -euo pipefail

[[ -f bsd/kern/kern_exec.c ]] || { echo "not in an xnu source root: $PWD" >&2; exit 1; }

python3 - <<'PY'
from pathlib import Path

p = Path("bsd/kern/kern_exec.c")
s = p.read_text()

# 1. header dump right after the 4 KiB header read in exec_activate_image()
anchor = """	if (resid) {
		memset(imgp->ip_vdata + (PAGE_SIZE - resid), 0x0, resid);
	}

encapsulated_binary:
"""
assert s.count(anchor) == 1, "exec_activate_image read anchor not unique"
diag = """	if (resid) {
		memset(imgp->ip_vdata + (PAGE_SIZE - resid), 0x0, resid);
	}

	{
		int _di;
		printf("EXECDIAG: %s size=%lld mode=%o resid=%d magic", excpath,
		    (long long)imgp->ip_vattr->va_data_size,
		    (int)(imgp->ip_vattr->va_mode & 07777), (int)resid);
		for (_di = 0; _di < 16; _di++) {
			printf(" %02x", ((unsigned char *)imgp->ip_vdata)[_di]);
		}
		printf("\\n");
	}

encapsulated_binary:
"""
s = s.replace(anchor, diag, 1)

# 2. per-activator verdict
anchor2 = """	error = -1;
	for (i = 0; error == -1 && execsw[i].ex_imgact != NULL; i++) {
		error = (*execsw[i].ex_imgact)(imgp);
"""
assert s.count(anchor2) == 1, "activator loop anchor not unique"
s = s.replace(anchor2, anchor2 + "\t\tprintf(\"EXECDIAG: activator %d -> %d\\n\", i, error);\n", 1)

# 3. zero-length rejection in exec_check_permissions()
anchor3 = """	/* Disallow zero length files */
	if (vap->va_data_size == 0) {
		return ENOEXEC;
	}
"""
assert s.count(anchor3) == 1, "zero-length anchor not unique"
s = s.replace(anchor3, """	/* Disallow zero length files */
	if (vap->va_data_size == 0) {
		printf("EXECDIAG: zero-length file, mode %o\\n",
		    (int)(vap->va_mode & 07777));
		return ENOEXEC;
	}
""", 1)

# 4. why exec_mach_imgact() refuses to claim the file
anchor4 = """	if ((mach_header->magic != MH_MAGIC) &&
	    (mach_header->magic != MH_MAGIC_64)) {
		error = -1;
		goto bad;
	}
"""
assert s.count(anchor4) == 1, "mach magic anchor not unique"
s = s.replace(anchor4, """	if ((mach_header->magic != MH_MAGIC) &&
	    (mach_header->magic != MH_MAGIC_64)) {
		printf("EXECDIAG: not a Mach-O, magic %08x\\n", mach_header->magic);
		error = -1;
		goto bad;
	}
""", 1)

anchor5 = """	if (mach_header->filetype != MH_EXECUTE) {
		error = -1;
		goto bad;
	}
"""
assert s.count(anchor5) == 1, "filetype anchor not unique"
s = s.replace(anchor5, """	if (mach_header->filetype != MH_EXECUTE) {
		printf("EXECDIAG: filetype %u != MH_EXECUTE\\n", mach_header->filetype);
		error = -1;
		goto bad;
	}
""", 1)

p.write_text(s)
print("kern_exec.c: exec diagnostics staged")
PY