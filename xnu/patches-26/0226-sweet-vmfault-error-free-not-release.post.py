#!/usr/bin/env python3
"""0226: fix 0222 vmp_error handling.

vm_fault_page() reaches the m->vmp_error branch only after the busy-page
wait at the top of the lookup loop, so m is NOT busy there.  Calling
vm_fault_page_release_page() -> vm_page_wakeup_done() asserts m->vmp_busy
and panics (stage499: vm_object.c:8616 assertion in var_store load while
restoring /private/var from the UFS var_store archive).

Free the error page as upstream does, but disconnect any remaining user
pmap mapping first so VM_PAGE_FREE() does not trip pmap_assert_free.
"""
from pathlib import Path
p = Path("osfmk/vm/vm_fault.c")
s = p.read_text()
if "SWEET vmp_error release-on-error" in s:
    print("0226: already patched")
    raise SystemExit(0)
old = '''\t\t\t\t/* SWEET vmp_error leak: do not free a page that may still be user-mapped */
\t\t\t\tif (vm_page_is_canonical(m)) {
\t\t\t\t\tprintf("SWEET VM: vmp_error leak pa=0x%llx pmapped=%d obj=%p off=0x%llx\\n",
\t\t\t\t\t    (unsigned long long)ptoa(VM_PAGE_GET_PHYS_PAGE(m)), m->vmp_pmapped,
\t\t\t\t\t    (void *)VM_PAGE_OBJECT(m), (unsigned long long)m->vmp_offset);
\t\t\t\t\tvm_fault_page_release_page(m, &clear_absent_on_error);
\t\t\t\t} else {
\t\t\t\t\tVM_PAGE_FREE(m);
\t\t\t\t}
'''
new = '''\t\t\t\t/* SWEET vmp_error release-on-error: m is not busy here (busy pages
\t\t\t\t * were waited for above); disconnect a live user mapping, then free. */
\t\t\t\tif (vm_page_is_canonical(m)) {
\t\t\t\t\tppnum_t sweet_pn = VM_PAGE_GET_PHYS_PAGE(m);
\t\t\t\t\tif (m->vmp_pmapped) {
\t\t\t\t\t\tprintf("SWEET VM: vmp_error pmapped pa=0x%llx obj=%p off=0x%llx -> pmap_disconnect+free\\n",
\t\t\t\t\t\t    (unsigned long long)ptoa(sweet_pn), (void *)VM_PAGE_OBJECT(m),
\t\t\t\t\t\t    (unsigned long long)m->vmp_offset);
\t\t\t\t\t\tpmap_disconnect(sweet_pn);
\t\t\t\t\t} else {
\t\t\t\t\t\tprintf("SWEET VM: vmp_error free pa=0x%llx obj=%p off=0x%llx\\n",
\t\t\t\t\t\t    (unsigned long long)ptoa(sweet_pn), (void *)VM_PAGE_OBJECT(m),
\t\t\t\t\t\t    (unsigned long long)m->vmp_offset);
\t\t\t\t\t}
\t\t\t\t\tVM_PAGE_FREE(m);
\t\t\t\t} else {
\t\t\t\t\tVM_PAGE_FREE(m);
\t\t\t\t}
'''
if s.count(old) != 1:
    raise SystemExit("0226: 0222 block count=%d" % s.count(old))
s = s.replace(old, new, 1)
p.write_text(s)
print("0226: patched vm_fault.c")
