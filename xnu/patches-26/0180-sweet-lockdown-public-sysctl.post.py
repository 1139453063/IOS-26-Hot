#!/usr/bin/env python3
"""0180: register security.mac.lockdown_mode_state_public sysctl.

k40 SWEETUBT backtrace decoded with the iOS 27 dyld shared cache shows
launchd's SIGABRT chain:

  launchd (logging job spawn state) -> _os_lockdown_mode_enabled()
  -> dispatch_once -> os_lockdown_mode_enabled_block_invoke
  -> sysctlbyname("security.mac.lockdown_mode_state_public", &v, &sz, 0, 0)
  -> returns -1 (ENOENT: iOS 26 xnu only has ..._lockdown_mode_state)
  -> block takes the failure branch -> __assert_rtn-style logger
  -> snprintf -> abort() -> raise(SIGABRT) -> pthread_kill -> svc #0x148

iOS 27's libsystem_darwin treats a failed sysctlbyname as fatal.  Register
the public alias as an int carrying the same lockdown_mode_state value
(default 0 = off), so the lookup succeeds and the block reads 0.
"""
import pathlib
import sys

p = pathlib.Path("bsd/kern/lockdown_mode.c")
if not p.exists():
    print(f"0180: missing {p}")
    sys.exit(1)
s = p.read_text()
if "lockdown_mode_state_public" in s:
    print("0180: already patched")
    sys.exit(0)

anchor = 'SYSCTL_INT(_security_mac, OID_AUTO, lockdown_mode_state, CTLFLAG_RD | CTLFLAG_LOCKED, &lockdown_mode_state, 0, "Lockdown Mode state");\n'
if s.count(anchor) != 1:
    print("0180: anchor not found / not unique", s.count(anchor))
    sys.exit(1)

add = (
    '/* 0180: public alias read by iOS 27 libsystem_darwin os_lockdown_mode_enabled */\n'
    'SYSCTL_INT(_security_mac, OID_AUTO, lockdown_mode_state_public, CTLFLAG_RD | CTLFLAG_LOCKED, &lockdown_mode_state, 0, "Public Lockdown Mode state");\n'
)
s = s.replace(anchor, anchor + add, 1)
p.write_text(s)
print(f"0180: patched {p}")
print("0180: done")