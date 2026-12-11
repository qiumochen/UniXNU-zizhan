/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * zizhan P1-5: 60/120 Hz idle-adaptive panel VRR state machine and DSI lease
 * executor wrapper.
 *
 * Hardware truth & default policy:
 * - PongAdrenoScanout.cpp:1017 (`if (panelHzWant != 120) { panelDone = true; return; }`)
 *   and docs/progress/2026-11-05-display-and-backlight.md:66 confirm that
 *   g375-live-60hz only preserved the bootloader's 60 Hz mode at boot without
 *   executing runtime `panelSwitch60 <-> panelSwitch120` transitions on hardware.
 * - Therefore `pong_vrr` defaults to `0` (`ZIZHAN_VRR_DEFAULT_ENABLED = 0`),
 *   keeping the qualified static 120 Hz scanout path 100% untouched by default.
 *   Passing `pong_vrr=1` enables runtime 60/120 Hz switching for opt-in device
 *   qualification, and `pong_vrr=0` serves as the explicit fallback switch.
 */
#ifndef ZIZHAN_PANEL_VRR_H
#define ZIZHAN_PANEL_VRR_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZIZHAN_VRR_DEFAULT_ENABLED = 0U,
    ZIZHAN_VRR_DSI_OWNER_TIMING = 1U,
    ZIZHAN_VRR_FAST_FRAMES_UP = 2U,
    ZIZHAN_VRR_MAX_FAILURES = 3U
};

#define ZIZHAN_VRR_IDLE_DOWN_US 600000ULL
#define ZIZHAN_VRR_MIN_DWELL_US 200000ULL
#define ZIZHAN_VRR_FAST_GAP_US  20000ULL
#define ZIZHAN_VRR_VIDEO60_MIN_GAP_US 14500ULL

typedef enum ZizhanVrrCadence {
    ZIZHAN_VRR_CADENCE_STATIC = 0,
    ZIZHAN_VRR_CADENCE_VIDEO_24 = 24,
    ZIZHAN_VRR_CADENCE_VIDEO_30 = 30,
    ZIZHAN_VRR_CADENCE_VIDEO_60 = 60,
    ZIZHAN_VRR_CADENCE_HIGH_120 = 120
} ZizhanVrrCadence;

typedef enum ZizhanVrrAction {
    ZIZHAN_VRR_ACT_NONE = 0,
    ZIZHAN_VRR_ACT_TO_60 = 60,
    ZIZHAN_VRR_ACT_TO_120 = 120
} ZizhanVrrAction;

typedef enum ZizhanVrrExecResult {
    ZIZHAN_VRR_EXEC_OK = 0,
    ZIZHAN_VRR_EXEC_LEASE_BUSY = 1,
    ZIZHAN_VRR_EXEC_SWITCH_ERR = 2,
    ZIZHAN_VRR_EXEC_RETAINED_QUARANTINE = 3,
    ZIZHAN_VRR_EXEC_SKIPPED = 4
} ZizhanVrrExecResult;

typedef struct ZizhanVrrState {
    uint32_t enabled;
    uint32_t cur_hz;
    uint32_t quarantined;
    uint32_t failures;
    uint32_t last_touch_seq;
    uint32_t touch_pending;
    uint32_t fast_frames;
    uint64_t last_flip_us;
    uint64_t last_touch_us;
    uint64_t last_switch_us;
    uint64_t to60_count;
    uint64_t to120_count;
    uint64_t lease_skips;
} ZizhanVrrState;

typedef bool (*ZizhanVrrLeaseTryFn)(uint32_t owner, void *ctx);
typedef bool (*ZizhanVrrLeaseReleaseFn)(uint32_t owner, void *ctx);
typedef int (*ZizhanVrrSwitchFn)(uint32_t target_hz, bool *out_may_release, void *ctx);

static inline void zizhan_vrr_init(
    ZizhanVrrState *st,
    uint32_t enabled,
    uint32_t initial_hz,
    uint64_t now_us,
    uint32_t touch_seq)
{
    if (st == NULL) {
        return;
    }
    st->enabled = (enabled != 0U) ? 1U : 0U;
    st->cur_hz = (initial_hz == 60U) ? 60U : 120U;
    st->quarantined = 0U;
    st->failures = 0U;
    st->last_touch_seq = touch_seq;
    st->touch_pending = 0U;
    st->fast_frames = 0U;
    st->last_flip_us = now_us;
    st->last_touch_us = now_us;
    st->last_switch_us = now_us;
    st->to60_count = 0ULL;
    st->to120_count = 0ULL;
    st->lease_skips = 0ULL;
}

/*
 * Record a newly offered scanout frame. Returns 1 when VRR is currently at
 * 60 Hz and consecutive fast frames (< 20 ms gap) require an immediate wake
 * to step back up to 120 Hz.
 */
static inline int zizhan_vrr_note_frame(ZizhanVrrState *st, uint64_t now_us)
{
    if (st == NULL || st->enabled == 0U || st->quarantined != 0U) {
        return 0;
    }
    if (st->last_flip_us != 0ULL && now_us >= st->last_flip_us) {
        const uint64_t gap = now_us - st->last_flip_us;
        if (gap < ZIZHAN_VRR_FAST_GAP_US) {
            if (st->fast_frames < 16U) {
                st->fast_frames += 1U;
            }
        } else {
            st->fast_frames = 0U;
        }
    } else {
        st->fast_frames = 0U;
    }
    st->last_flip_us = now_us;
    if (st->cur_hz == 60U && st->fast_frames >= ZIZHAN_VRR_FAST_FRAMES_UP) {
        return 1;
    }
    return 0;
}

static inline int zizhan_vrr_note_touch(
    ZizhanVrrState *st,
    uint32_t touch_seq,
    uint64_t now_us)
{
    if (st == NULL) {
        return 0;
    }
    if (touch_seq != st->last_touch_seq) {
        st->last_touch_seq = touch_seq;
        st->last_touch_us = now_us;
        if (st->cur_hz == 60U) {
            st->touch_pending = 1U;
        }
        return 1;
    }
    return 0;
}

static inline ZizhanVrrAction zizhan_vrr_decide(
    ZizhanVrrState *st,
    uint64_t now_us,
    uint32_t touch_seq,
    int display_on,
    int cover_redirect,
    int flip_in_progress)
{
    if (st == NULL || st->enabled == 0U || st->quarantined != 0U) {
        return ZIZHAN_VRR_ACT_NONE;
    }
    const int touched = zizhan_vrr_note_touch(st, touch_seq, now_us);
    if (display_on == 0 || cover_redirect != 0) {
        st->touch_pending = 0U;
        st->fast_frames = 0U;
        return ZIZHAN_VRR_ACT_NONE;
    }
    if (st->cur_hz == 60U) {
        const int want_up = (touched != 0) ||
            (st->touch_pending != 0U) ||
            (st->fast_frames >= ZIZHAN_VRR_FAST_FRAMES_UP);
        if (want_up == 0) {
            return ZIZHAN_VRR_ACT_NONE;
        }
        if (flip_in_progress != 0) {
            return ZIZHAN_VRR_ACT_NONE;
        }
        /* Touch / animation ramp-up intentionally overrides min dwell. */
        return ZIZHAN_VRR_ACT_TO_120;
    }
    if (st->cur_hz == 120U) {
        st->touch_pending = 0U;
        if (flip_in_progress != 0) {
            return ZIZHAN_VRR_ACT_NONE;
        }
        if (st->last_switch_us != 0ULL && now_us >= st->last_switch_us) {
            if ((now_us - st->last_switch_us) < ZIZHAN_VRR_MIN_DWELL_US) {
                return ZIZHAN_VRR_ACT_NONE;
            }
        }
        const int idle_flip = (now_us >= st->last_flip_us) &&
            ((now_us - st->last_flip_us) >= ZIZHAN_VRR_IDLE_DOWN_US);
        const int idle_touch = (now_us >= st->last_touch_us) &&
            ((now_us - st->last_touch_us) >= ZIZHAN_VRR_IDLE_DOWN_US);
        if (idle_flip != 0 && idle_touch != 0) {
            return ZIZHAN_VRR_ACT_TO_60;
        }
    }
    return ZIZHAN_VRR_ACT_NONE;
}

static inline uint64_t zizhan_vrr_sat_add_u64(uint64_t a, uint64_t b)
{
    return (UINT64_MAX - a < b) ? UINT64_MAX : (a + b);
}

/*
 * DU-207: Classify observed frame-to-frame interval into steady video cadences
 * (24 / 30 / 60 fps) vs high-frame-rate UI animation (> ~69 fps, < 14.5 ms).
 * Pure helper usable for video playback 60 Hz lock hysteresis without perturbing
 * the existing default-off VRR contract.
 */
static inline ZizhanVrrCadence zizhan_vrr_classify_cadence(uint64_t gap_us)
{
    if (gap_us == 0ULL || gap_us >= ZIZHAN_VRR_IDLE_DOWN_US) {
        return ZIZHAN_VRR_CADENCE_STATIC;
    }
    if (gap_us < ZIZHAN_VRR_VIDEO60_MIN_GAP_US) {
        return ZIZHAN_VRR_CADENCE_HIGH_120;
    }
    if (gap_us <= 22000ULL) {
        return ZIZHAN_VRR_CADENCE_VIDEO_60;
    }
    if (gap_us <= 38000ULL) {
        return ZIZHAN_VRR_CADENCE_VIDEO_30;
    }
    if (gap_us <= 50000ULL) {
        return ZIZHAN_VRR_CADENCE_VIDEO_24;
    }
    return ZIZHAN_VRR_CADENCE_STATIC;
}

static inline int zizhan_vrr_should_hold_60hz_video(
    uint64_t gap_us,
    uint32_t consecutive_video_frames,
    int touch_recent)
{
    if (touch_recent != 0) {
        return 0;
    }
    const ZizhanVrrCadence cad = zizhan_vrr_classify_cadence(gap_us);
    if (cad == ZIZHAN_VRR_CADENCE_VIDEO_24 ||
        cad == ZIZHAN_VRR_CADENCE_VIDEO_30 ||
        cad == ZIZHAN_VRR_CADENCE_VIDEO_60) {
        return (consecutive_video_frames >= 4U) ? 1 : 0;
    }
    return 0;
}

static inline uint32_t zizhan_vrr_next_sleep_ms(
    const ZizhanVrrState *st,
    uint64_t now_us,
    int display_on,
    int cover_redirect)
{
    if (st == NULL || st->enabled == 0U || st->quarantined != 0U) {
        return 0U;
    }
    if (display_on == 0 || cover_redirect != 0) {
        return 0U;
    }
    if (st->cur_hz == 60U) {
        if (st->touch_pending != 0U || st->fast_frames >= ZIZHAN_VRR_FAST_FRAMES_UP) {
            return 16U;
        }
        return 1000U;
    }
    uint64_t target_us = zizhan_vrr_sat_add_u64(st->last_flip_us, ZIZHAN_VRR_IDLE_DOWN_US);
    const uint64_t touch_due = zizhan_vrr_sat_add_u64(st->last_touch_us, ZIZHAN_VRR_IDLE_DOWN_US);
    const uint64_t dwell_due = zizhan_vrr_sat_add_u64(st->last_switch_us, ZIZHAN_VRR_MIN_DWELL_US);
    if (touch_due > target_us) {
        target_us = touch_due;
    }
    if (dwell_due > target_us) {
        target_us = dwell_due;
    }
    if (now_us >= target_us) {
        return 25U;
    }
    const uint64_t delta_us = target_us - now_us;
    const uint64_t rem_ms = (delta_us > (UINT64_MAX - 999ULL)) ? 600ULL : ((delta_us + 999ULL) / 1000ULL);
    if (rem_ms < 20ULL) {
        return 20U;
    }
    if (rem_ms > 600ULL) {
        return 600U;
    }
    return (uint32_t)rem_ms;
}

static inline ZizhanVrrExecResult zizhan_vrr_execute_leased(
    ZizhanVrrState *st,
    ZizhanVrrAction action,
    uint64_t now_us,
    ZizhanVrrLeaseTryFn try_acquire,
    ZizhanVrrLeaseReleaseFn release_lease,
    ZizhanVrrSwitchFn do_switch,
    void *ctx)
{
    if (st == NULL || st->enabled == 0U || st->quarantined != 0U ||
        try_acquire == NULL || release_lease == NULL || do_switch == NULL) {
        return ZIZHAN_VRR_EXEC_SKIPPED;
    }
    if (action != ZIZHAN_VRR_ACT_TO_60 && action != ZIZHAN_VRR_ACT_TO_120) {
        return ZIZHAN_VRR_EXEC_SKIPPED;
    }
    if (!try_acquire(ZIZHAN_VRR_DSI_OWNER_TIMING, ctx)) {
        st->lease_skips += 1ULL;
        return ZIZHAN_VRR_EXEC_LEASE_BUSY;
    }
    bool may_release = false;
    const int rc = do_switch((uint32_t)action, &may_release, ctx);
    if (!may_release) {
        /*
         * Retained lease: DSI command DMA did not settle cleanly. Keep
         * PongDsiTiming held so backlight/power cannot collide with in-flight
         * FIFO DMA, and quarantine VRR for the remainder of the boot.
         */
        st->failures += 1U;
        st->quarantined = 1U;
        return ZIZHAN_VRR_EXEC_RETAINED_QUARANTINE;
    }
    if (!release_lease(ZIZHAN_VRR_DSI_OWNER_TIMING, ctx)) {
        st->failures += 1U;
        st->quarantined = 1U;
        return ZIZHAN_VRR_EXEC_RETAINED_QUARANTINE;
    }
    if (rc != 0) {
        st->failures += 1U;
        if (st->failures >= ZIZHAN_VRR_MAX_FAILURES) {
            st->quarantined = 1U;
        }
        return ZIZHAN_VRR_EXEC_SWITCH_ERR;
    }
    st->cur_hz = (uint32_t)action;
    st->last_switch_us = now_us;
    if (action == ZIZHAN_VRR_ACT_TO_60) {
        st->to60_count += 1ULL;
        st->fast_frames = 0U;
    } else {
        st->to120_count += 1ULL;
        st->touch_pending = 0U;
    }
    return ZIZHAN_VRR_EXEC_OK;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_PANEL_VRR_H */
