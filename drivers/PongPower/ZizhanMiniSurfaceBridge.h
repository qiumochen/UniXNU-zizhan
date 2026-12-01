/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-2): Kernel MiniIOSurface header bridge for PongPower VPU & VideoToolbox drivers.
 * Includes XNU's patched iokit/Kernel/MiniIOSurface.h directly during kernel builds (and host stub
 * MiniIOSurface.h during standalone -mkernel tests) and asserts exact 22H374 structure sizes. */
#ifndef ZIZHAN_MINI_SURFACE_BRIDGE_H
#define ZIZHAN_MINI_SURFACE_BRIDGE_H

#if __has_include("MiniIOSurface.h")
#include "MiniIOSurface.h"
#elif __has_include(<IOKit/MiniIOSurface.h>)
#include <IOKit/MiniIOSurface.h>
#else
#error "MiniIOSurface.h missing from include path"
#endif

static_assert(sizeof(struct minisurf_plane) == 0x80u, "minisurf_plane must match 0x80 XNU layout");
static_assert(sizeof(struct minisurf_result) == 0x68u, "minisurf_result must match 0x68 XNU layout");

#endif /* ZIZHAN_MINI_SURFACE_BRIDGE_H */
