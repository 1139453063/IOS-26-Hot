#!/usr/bin/env python3
"""0222: in vm_fault_page vmp_error branch, do not free a canonical page that
may still be user-mapped; release it back to the object instead of calling
pmap_disconnect() inside the fault path (0221 tried disconnect and stage470
went silent at ~240s after passing the old 228s panic point).
The page stays resident with vmp_error so later faults get KERN_MEMORY_ERROR;
when the owner task exits its pmap teardown drops the mapping and normal object
teardown can free the page. Also print unconditionally so we can see hits."""
from pathlib import Path
p = Path("osfmk/vm/vm_fault.c")
s = p.read_text()
if "SWEET vmp_error leak" in s:
    print("0222: already patched")
    raise SystemExit(0)
old = '''\t\t\t\t/* SWEET vmp_error disconnect: error page may still be mapped in a user pmap */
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
new = '''\t\t\t\t/* SWEET vmp_error leak: do not free a page that may still be user-mapped */
\t\t\t\tif (vm_page_is_canonical(m)) {
\t\t\t\t\tprintf("SWEET VM: vmp_error leak pa=0x%llx pmapped=%d obj=%p off=0x%llx\\n",
\t\t\t\t\t    (unsigned long long)ptoa(VM_PAGE_GET_PHYS_PAGE(m)), m->vmp_pmapped,
\t\t\t\t\t    (void *)VM_PAGE_OBJECT(m), (unsigned long long)m->vmp_offset);
\t\t\t\t\tvm_fault_page_release_page(m, &clear_absent_on_error);
\t\t\t\t} else {
\t\t\t\t\tVM_PAGE_FREE(m);
\t\t\t\t}
'''
if s.count(old) != 1:
    raise SystemExit("0222: 0221 block count=%d" % s.count(old))
s = s.replace(old, new, 1)
p.write_text(s)
print("0222: patched vm_fault.c")
