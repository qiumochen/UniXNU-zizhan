/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure-C Adreno GMU DDR zero-bandwidth vote & wake-on-submit/display policy (GPU-03).
 * Preserves screen-off idle bus_index -> 0 (< 1 W deep sleep) while preventing
 * zero-bandwidth votes while CP ring or fences are active, and waking DCVS immediately
 * when display powers on or a new GPU job arrives while bus vote is 0. */
#ifndef ZIZHAN_GPU_DCVS_H
#define ZIZHAN_GPU_DCVS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

static inline int zizhan_gpu_dcvs_is_active(uint64_t busy_ns,
                                            uint32_t rptr,
                                            uint32_t wptr,
                                            int fences_valid,
                                            uint32_t fence_submitted,
                                            uint32_t fence_retired)
{
    if (busy_ns > 0ull || rptr != wptr) {
        return 1;
    }
    if (fences_valid && fence_submitted != fence_retired) {
        return 1;
    }
    return 0;
}

static inline unsigned zizhan_gpu_dcvs_want_bus(int in_off_state,
                                                unsigned sleep_zero_bus,
                                                int active,
                                                uint64_t busy_ns,
                                                uint64_t win_ns,
                                                unsigned want_level,
                                                unsigned floor_level,
                                                unsigned default_bus)
{
    if (in_off_state && sleep_zero_bus && !active &&
        busy_ns * 20ull <= win_ns && want_level == floor_level) {
        return 0u;
    }
    return default_bus;
}

static inline unsigned zizhan_gpu_dcvs_sleep_ms(int in_off_state,
                                                int idle,
                                                unsigned cur_level,
                                                unsigned floor_level,
                                                unsigned sleep_zero_bus,
                                                unsigned cur_bus)
{
    if (in_off_state && idle && cur_level == floor_level &&
        (!sleep_zero_bus || cur_bus == 0u)) {
        return 64u;
    }
    return 16u;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_GPU_DCVS_H */
