/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-1): Opt-in SM8475 Iris2 kernel service (ZizhanVpuService + ZizhanVpuUserClient)
 * entrypoints and ZizhanSleep coordination hooks. */
#ifndef ZIZHAN_VPU_SERVICE_H
#define ZIZHAN_VPU_SERVICE_H

#include "ZizhanVpuServiceProto.h"

#ifdef __cplusplus
extern "C" {
#endif

void zizhan_vpu_service_start(void);
int zizhan_vpu_sleep_busy(void);
void zizhan_vpu_sleep_preempt(void);
void zizhan_vpu_sleep_wake(void);

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_VPU_SERVICE_H */
