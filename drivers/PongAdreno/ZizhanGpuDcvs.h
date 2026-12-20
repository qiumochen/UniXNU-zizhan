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

enum {
    ZIZHAN_GPU_DCVS_POLL_ACTIVE_MS     = 16u,
    ZIZHAN_GPU_DCVS_POLL_OFF_IDLE_MS   = 64u,
    ZIZHAN_GPU_DCVS_POLL_ON_FLOOR_MS   = 80u,
    ZIZHAN_GPU_DCVS_MICRO_BUSY_NS      = 500000ull,
    ZIZHAN_GPU_DCVS_HEAVY_BUSY_NS      = 1500000ull,
    ZIZHAN_GPU_DCVS_IDLE_FLOOR_DEBOUNCE_NS = 80000000ull,
    ZIZHAN_GPU_DCVS_WAKE_HOLD_NS       = 50000000ull,
    ZIZHAN_GPU_DCVS_FLOOR_220_MHZ      = 220u,
    ZIZHAN_GPU_DCVS_LIGHT_WAKE_MHZ     = 439u,
    ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ = 578u
};

static inline uint64_t zizhan_gpu_dcvs_delta_ns(uint64_t now_ns, uint64_t prev_ns)
{
    if (now_ns <= prev_ns) {
        return 0ull;
    }
    return now_ns - prev_ns;
}

static inline uint64_t zizhan_gpu_dcvs_deadline_add(uint64_t now_ns, uint64_t dur_ns)
{
    if (dur_ns > UINT64_MAX - now_ns) {
        return UINT64_MAX;
    }
    return now_ns + dur_ns;
}

static inline int zizhan_gpu_dcvs_idle_drop_ready(uint64_t now_ns,
                                                  uint64_t idle_since_ns,
                                                  uint64_t debounce_ns)
{
    if (now_ns < idle_since_ns) {
        return 0;
    }
    return (now_ns - idle_since_ns) >= debounce_ns ? 1 : 0;
}

static inline int zizhan_gpu_dcvs_util_ge_pct(uint64_t busy_ns,
                                              uint64_t win_ns,
                                              unsigned pct)
{
    if (win_ns == 0ull || pct > 100u) {
        return 0;
    }
    if (pct == 0u) {
        return 1;
    }
    if (busy_ns >= win_ns) {
        return 1;
    }
    const uint64_t q = win_ns / 100ull;
    const uint64_t r = win_ns % 100ull;
    const uint64_t thresh = q * (uint64_t)pct + (r * (uint64_t)pct + 99ull) / 100ull;
    return busy_ns >= thresh ? 1 : 0;
}

static inline uint64_t zizhan_gpu_dcvs_need_mhz(uint64_t busy_ns,
                                                uint64_t win_ns,
                                                unsigned cur_mhz)
{
    if (win_ns == 0ull || cur_mhz == 0u) {
        return 0ull;
    }
    uint64_t sb = busy_ns > win_ns ? win_ns : busy_ns;
    uint64_t sw = win_ns;
    const uint64_t scale = (uint64_t)cur_mhz * 2ull;
    if (sb == sw) {
        return scale;
    }
    while (sb > UINT64_MAX / scale) {
        sb >>= 1u;
        sw >>= 1u;
    }
    if (sw == 0ull) {
        return scale;
    }
    return (sb * scale) / sw;
}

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
        win_ns > 0ull && busy_ns <= win_ns / 20ull && want_level == floor_level) {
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
    if (in_off_state && idle && cur_level <= floor_level &&
        (!sleep_zero_bus || cur_bus == 0u)) {
        return ZIZHAN_GPU_DCVS_POLL_OFF_IDLE_MS;
    }
    if (!in_off_state && idle && cur_level <= floor_level) {
        return ZIZHAN_GPU_DCVS_POLL_ON_FLOOR_MS;
    }
    return ZIZHAN_GPU_DCVS_POLL_ACTIVE_MS;
}

/* zizhan P0-5: computes target MHz for DCVS wake-boost.
 * Returns 0 when non-touch micro-submissions (< 500 us) should stay at floor
 * without arming a 50 ms wake-boost hold, preventing 3% background widget work
 * from ratcheting 324 -> 645..900 MHz while keeping full >= 578 MHz doubling on
 * touch or >= 1.5 ms heavy render frames. */
static inline unsigned zizhan_gpu_dcvs_wake_target_mhz(unsigned wake_mhz_arg,
                                                       int legacy_wake,
                                                       int touch_active,
                                                       uint64_t busy_ns,
                                                       unsigned cur_mhz,
                                                       unsigned floor_mhz)
{
    if (wake_mhz_arg != 0u) {
        return wake_mhz_arg;
    }
    if (legacy_wake || touch_active || busy_ns >= ZIZHAN_GPU_DCVS_HEAVY_BUSY_NS) {
        const unsigned doubled = cur_mhz > (~0u / 2u) ? ~0u : (cur_mhz * 2u);
        return doubled > ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ
                   ? doubled
                   : ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ;
    }
    if (busy_ns < ZIZHAN_GPU_DCVS_MICRO_BUSY_NS) {
        return 0u;
    }
    return ZIZHAN_GPU_DCVS_LIGHT_WAKE_MHZ > floor_mhz
               ? ZIZHAN_GPU_DCVS_LIGHT_WAKE_MHZ
               : floor_mhz;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_GPU_DCVS_H */
