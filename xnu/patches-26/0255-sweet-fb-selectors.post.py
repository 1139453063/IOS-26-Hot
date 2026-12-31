#!/usr/bin/env python3
"""0255: IOMobileFramebuffer user-client selectors CA uses for display modes.

Same lightweight handlers as ios-hyper's MiniIOMobileFramebuffer:
SupportedFrameInfo (74) answers zero tag count, GetCurrentAbsoluteTime (77)
returns mach_absolute_time(), GetBlock (79) for block 0x40 returns the current
mode's color/timing IDs {1,1}, and the swap control / ChangeFrameInfo calls
are accepted.  Without GetBlock(0x40) CoreAnimation cannot resolve the current
mode to the TimingElements/ColorElements published by 0254.
"""
from pathlib import Path

p = Path("iokit/Kernel/arm/SweetFramebuffer.cpp")
s = p.read_text()

old_enum = "\tkSweetFBGetDotPitch             = 28,\n\tkSweetFBNotifications           = 72,\n"
new_enum = """\tkSweetFBGetDotPitch             = 28,
\tkSweetFBSwapSignal              = 20,
\tkSweetFBSwapCancel              = 52,
\tkSweetFBChangeFrameInfo         = 73,
\tkSweetFBSupportedFrameInfo      = 74,
\tkSweetFBGetCurrentAbsoluteTime  = 77,
\tkSweetFBGetBlock                = 79,
\tkSweetFBSwapCancelAll           = 81,
\tkSweetFBNotifications           = 72,
"""
if s.count(old_enum) != 1:
    raise SystemExit("0255: enum count=%d" % s.count(old_enum))
s = s.replace(old_enum, new_enum, 1)

old_vars = "\tuint64_t out[2] = { 0, 0 };\n\tuint32_t outCount = 0;\n"
new_vars = "\tuint64_t out[2] = { 0, 0 };\n\tuint32_t outCount = 0;\n\tbool keepStructure = false;\n"
if s.count(old_vars) != 1:
    raise SystemExit("0255: vars count=%d" % s.count(old_vars))
s = s.replace(old_vars, new_vars, 1)

old_case = "\tcase kSweetFBRequestPowerChange:\n"
new_case = """\tcase kSweetFBSwapSignal:
\tcase kSweetFBSwapCancel:
\tcase kSweetFBSwapCancelAll:
\tcase kSweetFBChangeFrameInfo:
\t\tbreak;
\tcase kSweetFBSupportedFrameInfo:
\t\tout[0] = 0;
\t\toutCount = 1;
\t\tbreak;
\tcase kSweetFBGetCurrentAbsoluteTime:
\t\tout[0] = mach_absolute_time();
\t\toutCount = 1;
\t\tbreak;
\tcase kSweetFBGetBlock:
\t\tif (args->structureOutput == NULL) {
\t\t\tret = kIOReturnBadArgument;
\t\t\tbreak;
\t\t}
\t\tbzero(args->structureOutput, args->structureOutputSize);
\t\tif (args->scalarInputCount >= 1 && args->scalarInput[0] == 0x40 &&
\t\t    args->structureOutputSize >= 12) {
\t\t\tuint32_t ids[2] = { 1, 1 };	/* kSweetFBColorID, kSweetFBGetBlock timing ID */
\t\t\tmemcpy((uint8_t *)args->structureOutput + 4, ids, sizeof(ids));
\t\t}
\t\tkeepStructure = true;
\t\tbreak;
\tcase kSweetFBRequestPowerChange:
"""
if s.count(old_case) != 1:
    raise SystemExit("0255: power case count=%d" % s.count(old_case))
s = s.replace(old_case, new_case, 1)

old_bz = "\tif (args->structureOutputDescriptor == NULL && args->structureOutput != NULL) {\n\t\tbzero(args->structureOutput, args->structureOutputSize);\n\t}\n"
new_bz = "\tif (args->structureOutputDescriptor == NULL && args->structureOutput != NULL && !keepStructure) {\n\t\tbzero(args->structureOutput, args->structureOutputSize);\n\t}\n"
if s.count(old_bz) != 1:
    raise SystemExit("0255: bzero count=%d" % s.count(old_bz))
s = s.replace(old_bz, new_bz, 1)

p.write_text(s)
print("0255: added GetBlock(0x40)/SupportedFrameInfo/GetCurrentAbsoluteTime and swap-control selectors")
