#!/usr/bin/env python3
"""0259: bypass VM code-signing fault rejection on SWEET.

librcpatch rewrites ldapur->ldur in per-process COW copies of dyld shared
cache text (libswiftCore/libc++.1).  Processes without dynamic-codesigning
still fault the modified page as CS_INVALID, so AMFI/XNU rejects it and
sends SIGKILL (UserEventAgent crash loop, SpringBoard never reaches UI).
Force the VM fault CS check to accept the page; custom SWEET kernel does
not rely on code-signing enforcement for integrity.
"""
from pathlib import Path

p = Path("osfmk/vm/vm_fault.c")
s = p.read_text()
if "0259 sweet bypass cs fault check" in s:
    print("0259: already applied")
else:
    anchor = """static kern_return_t
vm_fault_cs_check_violation(
\tbool cs_bypass,
\tvm_object_t object,
\tvm_page_t m,
\tpmap_t pmap,
\tvm_prot_t prot,
\tvm_prot_t caller_prot,
\tvm_map_size_t fault_page_size,
\tvm_map_offset_t fault_phys_offset,
\tvm_object_fault_info_t fault_info,
\tbool map_is_switched,
\tbool map_is_switch_protected,
\tbool *cs_violation)
{
"""
    insert = """#if defined(SWEET)
\t/* 0259 sweet bypass cs fault check: permit execution of COW-patched
\t * dyld shared-cache text pages instead of SIGKILL/denying the fault. */
\t*cs_violation = FALSE;
\treturn KERN_SUCCESS;
#endif
"""
    assert s.count(anchor) == 1, s.count(anchor)
    s = s.replace(anchor, anchor + insert, 1)
    p.write_text(s)
    print("0259: vm_fault.c patched")
