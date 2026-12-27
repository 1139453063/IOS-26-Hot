#!/usr/bin/env python3
"""0221: avoid pmap_assert_free panic when vm_fault_page frees a vmp_error page
that still has a User CPU mapping. The UFS log ring captured:
  panic(cpu 7): pmap_assert_free: Found at least one mapping to 0xc4140000.
  First PTEP (...) is a User CPU mapping @pmap.c:2945
  backtrace: handle_user_abort -> vm_fault -> vm_fault_page -> vm_page_free_unlocked
             -> pmap_recycle_page -> pmap_assert_free
In the vm_fault_page() vmp_error branch, disconnect any remaining pmap mapping
before freeing the page."""
from pathlib import Path
p = Path("osfmk/vm/vm_fault.c")
s = p.read_text()
if "SWEET vmp_error disconnect" in s:
    print("0221: already patched")
    raise SystemExit(0)
old = '''\t\t\t\tif (error_code) {
\t\t\t\t\t*error_code = KERN_MEMORY_ERROR;
\t\t\t\t}
\t\t\t\tVM_PAGE_FREE(m);
'''
new = '''\t\t\t\tif (error_code) {
\t\t\t\t\t*error_code = KERN_MEMORY_ERROR;
\t\t\t\t}
\t\t\t\t/* SWEET vmp_error disconnect: error page may still be mapped in a user pmap */
\t\t\t\tif (vm_page_is_canonical(m)) {
\t\t\t\t\tppnum_t sweet_pn = VM_PAGE_GET_PHYS_PAGE(m);
\t\t\t\t\tif (m->vmp_pmapped) {
\t\t\t\t\t\tprintf("SWEET VM: vmp_error pmapped pa=0x%llx obj=%p off=0x%llx -> pmap_disconnect\\n",
\t\t\t\t\t\t    (unsigned long long)ptoa(sweet_pn), (void *)VM_PAGE_OBJECT(m),
\t\t\t\t\t\t    (unsigned long long)m->vmp_offset);
\t\t\t\t\t}
\t\t\t\t\tpmap_disconnect(sweet_pn);
\t\t\t\t}
\t\t\t\tVM_PAGE_FREE(m);
'''
if s.count(old) != 1:
    raise SystemExit("0221: anchor count=%d" % s.count(old))
s = s.replace(old, new, 1)
p.write_text(s)
print("0221: patched vm_fault.c")
