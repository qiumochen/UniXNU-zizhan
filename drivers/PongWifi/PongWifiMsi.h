/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure-C PCIe0 SPI140 MSI recovery guard (WIFI-01) and system sleep quiesce /
 * post-wake Dark Wake boost policy (WIFI-02). Zero OS headers; host-tested. */
#ifndef PONG_WIFI_MSI_H
#define PONG_WIFI_MSI_H

#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    PONG_WIFI_MSI_EMPTY_LIMIT       = 64u,
    PONG_WIFI_MSI_COOLDOWN_MS       = 100u,
    PONG_WIFI_MSI_MAX_STRIKES       = 8u,
    PONG_WIFI_FALLBACK_IDLE_MS      = 20u,
    PONG_WIFI_FALLBACK_RAISE_MS     = 25u,
    PONG_WIFI_WAKE_BOOST_MS         = 2000u,
    PONG_WIFI_SLEEP_DRAIN_WAIT_MS   = 150u
};

typedef struct {
    uint32_t empty_streak;
    uint32_t masked;
    uint32_t permanent_fallback;
    uint32_t strikes;
    uint32_t arrivals_at_rearm;
    uint64_t rearm_at_ms;
} PongWifiMsiGuard;

static inline void pong_wifi_msi_init(PongWifiMsiGuard *g)
{
    if (g) {
        memset(g, 0, sizeof(*g));
    }
}

/* Called in hard-IRQ context. Returns 1 when caller must mask MsiEnable & ParfMsi0
 * to quench a continuous level-interrupt storm; worker will re-arm after cooldown. */
static inline int pong_wifi_msi_on_irq(PongWifiMsiGuard *g, uint32_t pending)
{
    if (!g) {
        return 0;
    }
    if (pending != 0u) {
        g->empty_streak = 0u;
        return 0;
    }
    if (g->masked) {
        return 0;
    }
    g->empty_streak++;
    if (g->empty_streak >= PONG_WIFI_MSI_EMPTY_LIMIT) {
        g->masked = 1u;
        g->rearm_at_ms = 0ull;
        return 1;
    }
    return 0;
}

/* Called on worker thread. Returns:
 *  0 = no register change
 *  1 = cooldown elapsed, caller should clear stale status and re-enable MsiEnable + ParfMsi0
 *  2 = hit PONG_WIFI_MSI_MAX_STRIKES without a single real MSI arrival; keep MSI masked
 *      and rely on clamped 20/25 ms fast-poll fallback. */
static inline int pong_wifi_msi_worker_step(PongWifiMsiGuard *g,
                                            uint64_t now_ms,
                                            uint32_t msi_arrivals)
{
    if (!g) {
        return 0;
    }
    if (g->strikes > 0u && !g->masked && msi_arrivals != g->arrivals_at_rearm) {
        g->strikes = 0u;
    }
    if (!g->masked || g->permanent_fallback) {
        return 0;
    }
    if (g->rearm_at_ms == 0ull) {
        g->strikes++;
        if (g->strikes >= PONG_WIFI_MSI_MAX_STRIKES) {
            g->permanent_fallback = 1u;
            return 2;
        }
        g->rearm_at_ms = now_ms + PONG_WIFI_MSI_COOLDOWN_MS;
        return 0;
    }
    if (now_ms >= g->rearm_at_ms) {
        g->empty_streak = 0u;
        g->masked = 0u;
        g->rearm_at_ms = 0ull;
        g->arrivals_at_rearm = msi_arrivals;
        return 1;
    }
    return 0;
}

static inline int pong_wifi_in_wake_boost(uint64_t now_ms, uint64_t boost_until_ms)
{
    return (boost_until_ms != 0ull && now_ms < boost_until_ms) ? 1 : 0;
}

static inline int pong_wifi_want_ps(uint32_t ps_mode,
                                    int display_off,
                                    int system_asleep,
                                    int wake_boost)
{
    if (ps_mode == 1u) {
        return 1;
    }
    if (ps_mode != 2u) {
        return 0;
    }
    if (system_asleep) {
        return 1;
    }
    if (wake_boost) {
        return 0;
    }
    return display_off ? 1 : 0;
}

static inline uint32_t pong_wifi_effective_idle_ms(uint32_t base_idle_ms,
                                                   int display_off,
                                                   int wake_boost,
                                                   int msi_masked)
{
    uint32_t eff = (display_off && !wake_boost && base_idle_ms < 50u) ? 50u : base_idle_ms;
    if (msi_masked && eff > PONG_WIFI_FALLBACK_IDLE_MS) {
        eff = PONG_WIFI_FALLBACK_IDLE_MS;
    }
    return eff;
}

static inline uint32_t pong_wifi_effective_raise_ms(uint32_t base_raise_ms,
                                                    int display_off,
                                                    int wake_boost,
                                                    int msi_masked)
{
    uint32_t eff = (display_off && !wake_boost && base_raise_ms < 500u) ? 500u : base_raise_ms;
    if (msi_masked && eff > PONG_WIFI_FALLBACK_RAISE_MS) {
        eff = PONG_WIFI_FALLBACK_RAISE_MS;
    }
    return eff;
}

#ifdef __cplusplus
}
#endif

#endif /* PONG_WIFI_MSI_H */
