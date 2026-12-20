/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure C11/C++17 header-only RX/TX ring batching and adaptive MSI coalescing
 * policy for PongWifi / QCA6490 (UAT-49). Zero IOKit or OS headers so kernel
 * PongWifiPlatform.cpp and host ASan/UBSan stress harnesses compile the exact
 * same implementation.
 *
 * Low-power invariant: whenever batching is disabled (zizhan_wifi_batch=0),
 * the system enters sleep, the display turns off, or the link becomes idle,
 * coalescing immediately drops to 0 us and flushes pending ring watermarks so
 * PCIe ASPM L1 and < 1 W deep-sleep gating are never delayed. */
#ifndef PONG_WIFI_BATCH_PLAN_H
#define PONG_WIFI_BATCH_PLAN_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    PONG_WIFI_BATCH_RX_RING_DEFAULT       = 256u,
    PONG_WIFI_BATCH_RX_REPLENISH_WM_DEF   = 16u,
    PONG_WIFI_BATCH_RX_REPLENISH_WM_MIN   = 4u,
    PONG_WIFI_BATCH_RX_REPLENISH_WM_MAX   = 64u,
    PONG_WIFI_BATCH_RX_LOW_WATER_MIN      = 8u,
    PONG_WIFI_BATCH_RX_REAP_MIN_DEF       = 16u,
    PONG_WIFI_BATCH_RX_REAP_MAX_DEF       = 64u,
    PONG_WIFI_BATCH_TX_DOORBELL_DEF       = 8u,
    PONG_WIFI_BATCH_TX_DOORBELL_MAX       = 32u,
    PONG_WIFI_BATCH_TX_COALESCE_US_DEF    = 80u,
    PONG_WIFI_BATCH_TX_COALESCE_US_MAX    = 250u,
    PONG_WIFI_BATCH_MSI_FRAME_LOW_DEF     = 4u,
    PONG_WIFI_BATCH_MSI_FRAME_HIGH_DEF    = 32u,
    PONG_WIFI_BATCH_MSI_WINDOW_STEP_US    = 50u,
    PONG_WIFI_BATCH_MSI_WINDOW_MAX_DEF    = 200u,
    PONG_WIFI_BATCH_MSI_WINDOW_MAX_HARD   = 500u,
    PONG_WIFI_BATCH_BURST_LEVEL_MAX       = 4u,
    PONG_WIFI_BATCH_BUSY_STEPS_BASE       = 16u,
    PONG_WIFI_BATCH_BUSY_STEPS_MAX        = 32u,
    PONG_WIFI_BATCH_BUSY_US_BASE          = 500u,
    PONG_WIFI_BATCH_BUSY_US_MAX           = 800u
};

typedef struct {
    uint32_t enabled;
    uint32_t rx_replenish_watermark;
    uint32_t rx_low_water_floor;
    uint32_t rx_reap_min;
    uint32_t rx_reap_max;
    uint32_t tx_doorbell_thresh;
    uint32_t tx_coalesce_us;
    uint32_t msi_frame_low;
    uint32_t msi_frame_high;
    uint32_t msi_window_max_us;
} PongWifiBatchConfig;

typedef struct {
    PongWifiBatchConfig cfg;
    uint32_t rx_pending_replenish;
    uint32_t tx_pending_submit;
    uint64_t tx_first_pending_us;
    uint32_t burst_level;
    uint32_t msi_deferred_frames;
    uint64_t msi_window_start_us;
    uint64_t last_sample_us;
    uint32_t active_window_us;
    uint64_t rx_doorbell_writes;
    uint64_t tx_doorbell_writes;
    uint64_t msi_coalesced_count;
    uint64_t msi_flushed_count;
    uint64_t clock_rollback_resets;
} PongWifiBatchState;

static inline uint32_t pong_wifi_batch_clamp_u32(uint32_t val, uint32_t lo, uint32_t hi)
{
    if (val < lo) {
        return lo;
    }
    if (val > hi) {
        return hi;
    }
    return val;
}

static inline uint32_t pong_wifi_batch_sat_add_u32(uint32_t a, uint32_t b)
{
    if (a > UINT32_MAX - b) {
        return UINT32_MAX;
    }
    return a + b;
}

static inline void pong_wifi_batch_default_config(PongWifiBatchConfig *cfg, int enabled)
{
    if (cfg == NULL) {
        return;
    }
    cfg->enabled = enabled ? 1u : 0u;
    cfg->rx_replenish_watermark = PONG_WIFI_BATCH_RX_REPLENISH_WM_DEF;
    cfg->rx_low_water_floor = PONG_WIFI_BATCH_RX_LOW_WATER_MIN;
    cfg->rx_reap_min = PONG_WIFI_BATCH_RX_REAP_MIN_DEF;
    cfg->rx_reap_max = PONG_WIFI_BATCH_RX_REAP_MAX_DEF;
    cfg->tx_doorbell_thresh = PONG_WIFI_BATCH_TX_DOORBELL_DEF;
    cfg->tx_coalesce_us = PONG_WIFI_BATCH_TX_COALESCE_US_DEF;
    cfg->msi_frame_low = PONG_WIFI_BATCH_MSI_FRAME_LOW_DEF;
    cfg->msi_frame_high = PONG_WIFI_BATCH_MSI_FRAME_HIGH_DEF;
    cfg->msi_window_max_us = PONG_WIFI_BATCH_MSI_WINDOW_MAX_DEF;
}

static inline void pong_wifi_batch_sanitize_config(PongWifiBatchConfig *cfg)
{
    if (cfg == NULL) {
        return;
    }
    cfg->enabled = cfg->enabled ? 1u : 0u;
    cfg->rx_replenish_watermark = pong_wifi_batch_clamp_u32(
        cfg->rx_replenish_watermark,
        PONG_WIFI_BATCH_RX_REPLENISH_WM_MIN,
        PONG_WIFI_BATCH_RX_REPLENISH_WM_MAX);
    if (cfg->rx_low_water_floor < 1u) {
        cfg->rx_low_water_floor = 1u;
    }
    if (cfg->rx_low_water_floor > PONG_WIFI_BATCH_RX_RING_DEFAULT / 2u) {
        cfg->rx_low_water_floor = PONG_WIFI_BATCH_RX_RING_DEFAULT / 2u;
    }
    cfg->rx_reap_min = pong_wifi_batch_clamp_u32(cfg->rx_reap_min, 4u, PONG_WIFI_BATCH_RX_REAP_MAX_DEF);
    cfg->rx_reap_max = pong_wifi_batch_clamp_u32(cfg->rx_reap_max, cfg->rx_reap_min, 128u);
    cfg->tx_doorbell_thresh = pong_wifi_batch_clamp_u32(cfg->tx_doorbell_thresh, 1u, PONG_WIFI_BATCH_TX_DOORBELL_MAX);
    cfg->tx_coalesce_us = pong_wifi_batch_clamp_u32(cfg->tx_coalesce_us, 0u, PONG_WIFI_BATCH_TX_COALESCE_US_MAX);
    if (cfg->msi_frame_low < 1u) {
        cfg->msi_frame_low = 1u;
    }
    if (cfg->msi_frame_high < cfg->msi_frame_low) {
        cfg->msi_frame_high = cfg->msi_frame_low;
    }
    cfg->msi_window_max_us = pong_wifi_batch_clamp_u32(
        cfg->msi_window_max_us, 0u, PONG_WIFI_BATCH_MSI_WINDOW_MAX_HARD);
}

static inline void pong_wifi_batch_init_with_config(PongWifiBatchState *s,
                                                    const PongWifiBatchConfig *cfg)
{
    if (s == NULL) {
        return;
    }
    memset(s, 0, sizeof(*s));
    if (cfg != NULL) {
        s->cfg = *cfg;
    } else {
        pong_wifi_batch_default_config(&s->cfg, 1);
    }
    pong_wifi_batch_sanitize_config(&s->cfg);
}

static inline void pong_wifi_batch_init(PongWifiBatchState *s, int enabled)
{
    if (s == NULL) {
        return;
    }
    PongWifiBatchConfig cfg;
    pong_wifi_batch_default_config(&cfg, enabled);
    pong_wifi_batch_init_with_config(s, &cfg);
}

/* Immediately drop all coalescing state for ASPM L1 / deep sleep entry. */
static inline void pong_wifi_batch_on_sleep(PongWifiBatchState *s)
{
    if (s == NULL) {
        return;
    }
    s->burst_level = 0u;
    s->active_window_us = 0u;
    s->msi_deferred_frames = 0u;
    s->msi_window_start_us = 0ull;
    s->tx_first_pending_us = 0ull;
}

/* Record consumed RX descriptors and decide whether to write the CE/SRNG RX
 * replenish doorbell now. Returns the exact descriptor count to replenish in a
 * single batched doorbell write (0 means defer until watermark or low-water).
 * Always prevents ring starvation by flushing whenever ring_avail <= low_water. */
static inline uint32_t pong_wifi_batch_rx_record_consumed(PongWifiBatchState *s,
                                                          uint32_t consumed,
                                                          uint32_t ring_avail,
                                                          uint32_t ring_size,
                                                          int force_flush)
{
    if (s == NULL) {
        return consumed;
    }
    s->rx_pending_replenish = pong_wifi_batch_sat_add_u32(s->rx_pending_replenish, consumed);
    if (s->rx_pending_replenish == 0u) {
        return 0u;
    }

    uint32_t low_water = s->cfg.rx_low_water_floor;
    uint32_t half_ring = 0u;
    if (ring_size > 0u) {
        const uint32_t quarter = ring_size / 4u;
        half_ring = ring_size / 2u;
        if (quarter > low_water) {
            low_water = quarter;
        }
        if (half_ring > 0u && low_water > half_ring) {
            low_water = half_ring;
        }
        if (low_water >= ring_size) {
            low_water = (ring_size > 1u) ? (ring_size - 1u) : 0u;
        }
    }

    int should_flush = 0;
    if (s->cfg.enabled == 0u || force_flush != 0) {
        should_flush = 1;
    } else if (ring_size > 0u && ring_avail <= low_water) {
        should_flush = 1;
    } else if (s->rx_pending_replenish >= s->cfg.rx_replenish_watermark) {
        should_flush = 1;
    } else if (half_ring > 0u && s->rx_pending_replenish >= half_ring) {
        should_flush = 1;
    }

    if (should_flush == 0) {
        return 0u;
    }
    const uint32_t out = s->rx_pending_replenish;
    s->rx_pending_replenish = 0u;
    s->rx_doorbell_writes++;
    return out;
}

/* Compute adaptive RX reap budget per poll cycle. */
static inline uint32_t pong_wifi_batch_rx_reap_budget(const PongWifiBatchState *s,
                                                      uint32_t backlog,
                                                      int display_off,
                                                      int system_asleep)
{
    if (s == NULL || s->cfg.enabled == 0u) {
        return PONG_WIFI_BATCH_RX_REAP_MIN_DEF;
    }
    if (system_asleep != 0) {
        return s->cfg.rx_reap_max;
    }
    if (display_off != 0) {
        return s->cfg.rx_reap_min;
    }
    uint32_t budget = s->cfg.rx_reap_min;
    const uint32_t span = s->cfg.rx_reap_max - s->cfg.rx_reap_min;
    if (span > 0u) {
        uint32_t level = s->burst_level;
        if (backlog >= s->cfg.rx_reap_max && level < PONG_WIFI_BATCH_BURST_LEVEL_MAX) {
            level = PONG_WIFI_BATCH_BURST_LEVEL_MAX;
        } else if (backlog >= s->cfg.rx_reap_min * 2u && level < 2u) {
            level = 2u;
        }
        if (level > PONG_WIFI_BATCH_BURST_LEVEL_MAX) {
            level = PONG_WIFI_BATCH_BURST_LEVEL_MAX;
        }
        budget = s->cfg.rx_reap_min + (span * level) / PONG_WIFI_BATCH_BURST_LEVEL_MAX;
    }
    return pong_wifi_batch_clamp_u32(budget, s->cfg.rx_reap_min, s->cfg.rx_reap_max);
}

/* Accumulate TX frames and decide whether to write the TX ring doorbell now.
 * Returns number of queued TX frames flushed to hardware (0 means coalesced).
 * Always flushes immediately on batch disabled, sleep, display-off, empty queue,
 * threshold reached, coalesce timeout elapsed, or 64-bit clock rollback. */
static inline uint32_t pong_wifi_batch_tx_submit(PongWifiBatchState *s,
                                                 uint32_t frames,
                                                 uint64_t now_us,
                                                 int queue_empty,
                                                 int display_off,
                                                 int system_asleep)
{
    if (s == NULL) {
        return frames;
    }
    if (frames > 0u) {
        if (s->tx_pending_submit == 0u) {
            s->tx_first_pending_us = now_us;
        }
        s->tx_pending_submit = pong_wifi_batch_sat_add_u32(s->tx_pending_submit, frames);
    }
    if (s->tx_pending_submit == 0u) {
        return 0u;
    }

    int clock_rollback = 0;
    uint64_t elapsed_us = 0ull;
    if (now_us < s->tx_first_pending_us) {
        clock_rollback = 1;
        s->clock_rollback_resets++;
    } else {
        elapsed_us = now_us - s->tx_first_pending_us;
    }

    int should_ring = 0;
    if (s->cfg.enabled == 0u || system_asleep != 0 || display_off != 0 ||
        queue_empty != 0 || clock_rollback != 0) {
        should_ring = 1;
    } else if (s->tx_pending_submit >= s->cfg.tx_doorbell_thresh) {
        should_ring = 1;
    } else if (s->cfg.tx_coalesce_us == 0u || elapsed_us >= (uint64_t)s->cfg.tx_coalesce_us) {
        should_ring = 1;
    }

    if (should_ring == 0) {
        return 0u;
    }
    const uint32_t out = s->tx_pending_submit;
    s->tx_pending_submit = 0u;
    s->tx_first_pending_us = 0ull;
    s->tx_doorbell_writes++;
    return out;
}

/* Compute adaptive MSI coalescing window (in microseconds) from recent frame
 * cadence. Drops immediately to 0 us on batch disabled, sleep, display-off,
 * idle link, or clock rollback so ASPM L1 and interactive latency stay crisp. */
static inline uint32_t pong_wifi_batch_msi_window_us(PongWifiBatchState *s,
                                                     uint32_t frames_delta,
                                                     uint64_t now_us,
                                                     int display_off,
                                                     int system_asleep,
                                                     int link_idle)
{
    if (s == NULL) {
        return 0u;
    }
    if (s->cfg.enabled == 0u || system_asleep != 0 || display_off != 0 || link_idle != 0) {
        pong_wifi_batch_on_sleep(s);
        s->last_sample_us = now_us;
        return 0u;
    }
    if (s->last_sample_us != 0ull && now_us < s->last_sample_us) {
        s->clock_rollback_resets++;
        s->burst_level = 0u;
        s->active_window_us = 0u;
        s->msi_window_start_us = 0ull;
        s->msi_deferred_frames = 0u;
        s->last_sample_us = now_us;
        return 0u;
    }
    s->last_sample_us = now_us;

    if (frames_delta >= s->cfg.msi_frame_high) {
        s->burst_level = PONG_WIFI_BATCH_BURST_LEVEL_MAX;
    } else if (frames_delta >= s->cfg.msi_frame_low) {
        if (s->burst_level < PONG_WIFI_BATCH_BURST_LEVEL_MAX) {
            s->burst_level++;
        }
    } else if (s->burst_level > 0u) {
        s->burst_level--;
    }

    if (s->burst_level == 0u || s->cfg.msi_window_max_us == 0u) {
        s->active_window_us = 0u;
        return 0u;
    }
    uint32_t win = s->burst_level * (uint32_t)PONG_WIFI_BATCH_MSI_WINDOW_STEP_US;
    if (win > s->cfg.msi_window_max_us) {
        win = s->cfg.msi_window_max_us;
    }
    s->active_window_us = win;
    return win;
}

/* Decide whether an emulated/driver IRQ raise can be coalesced within the
 * current adaptive window. Returns 1 to defer, 0 to raise immediately. */
static inline int pong_wifi_batch_msi_should_defer(PongWifiBatchState *s,
                                                   uint64_t now_us,
                                                   uint32_t pending_frames,
                                                   int display_off,
                                                   int system_asleep,
                                                   int link_idle,
                                                   int force_wake)
{
    if (s == NULL) {
        return 0;
    }
    if (s->cfg.enabled == 0u || force_wake != 0 || system_asleep != 0 ||
        display_off != 0 || link_idle != 0 || s->active_window_us == 0u) {
        if (system_asleep != 0 || display_off != 0 || link_idle != 0) {
            pong_wifi_batch_on_sleep(s);
        } else {
            s->msi_window_start_us = 0ull;
            s->msi_deferred_frames = 0u;
        }
        s->msi_flushed_count++;
        return 0;
    }
    if (s->msi_window_start_us == 0ull) {
        s->msi_window_start_us = now_us;
        s->msi_deferred_frames = pending_frames;
        if (s->msi_deferred_frames >= s->cfg.msi_frame_high) {
            s->msi_window_start_us = 0ull;
            s->msi_deferred_frames = 0u;
            s->msi_flushed_count++;
            return 0;
        }
        s->msi_coalesced_count++;
        return 1;
    }
    if (now_us < s->msi_window_start_us) {
        s->clock_rollback_resets++;
        s->msi_window_start_us = 0ull;
        s->msi_deferred_frames = 0u;
        s->msi_flushed_count++;
        return 0;
    }
    s->msi_deferred_frames = pong_wifi_batch_sat_add_u32(s->msi_deferred_frames, pending_frames);
    const uint64_t elapsed_us = now_us - s->msi_window_start_us;
    if (elapsed_us >= (uint64_t)s->active_window_us ||
        s->msi_deferred_frames >= s->cfg.msi_frame_high) {
        s->msi_window_start_us = 0ull;
        s->msi_deferred_frames = 0u;
        s->msi_flushed_count++;
        return 0;
    }
    s->msi_coalesced_count++;
    return 1;
}

/* Compute bounded worker inline drain steps & microsecond budget. */
static inline void pong_wifi_batch_busy_budget(const PongWifiBatchState *s,
                                               int display_off,
                                               int system_asleep,
                                               uint32_t *max_steps_out,
                                               uint32_t *max_us_out)
{
    uint32_t steps = PONG_WIFI_BATCH_BUSY_STEPS_BASE;
    uint32_t budget_us = PONG_WIFI_BATCH_BUSY_US_BASE;
    if (s != NULL && s->cfg.enabled != 0u && display_off == 0 && system_asleep == 0 &&
        s->burst_level >= 2u) {
        const uint32_t extra_steps =
            ((PONG_WIFI_BATCH_BUSY_STEPS_MAX - PONG_WIFI_BATCH_BUSY_STEPS_BASE) * s->burst_level) /
            PONG_WIFI_BATCH_BURST_LEVEL_MAX;
        const uint32_t extra_us =
            ((PONG_WIFI_BATCH_BUSY_US_MAX - PONG_WIFI_BATCH_BUSY_US_BASE) * s->burst_level) /
            PONG_WIFI_BATCH_BURST_LEVEL_MAX;
        steps = PONG_WIFI_BATCH_BUSY_STEPS_BASE + extra_steps;
        budget_us = PONG_WIFI_BATCH_BUSY_US_BASE + extra_us;
    }
    if (max_steps_out != NULL) {
        *max_steps_out = steps;
    }
    if (max_us_out != NULL) {
        *max_us_out = budget_us;
    }
}

#ifdef __cplusplus
}
#endif

#endif /* PONG_WIFI_BATCH_PLAN_H */
