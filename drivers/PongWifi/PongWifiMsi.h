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
    PONG_WIFI_ACTIVE_BURST_MS       = 120u,
    PONG_WIFI_ACTIVE_IDLE_MS        = 2u,
    PONG_WIFI_ACTIVE_RAISE_MS       = 2u,
    PONG_WIFI_WAKE_BOOST_MS         = 2000u,
    PONG_WIFI_SLEEP_DRAIN_WAIT_MS   = 150u,
    PONG_WIFI_BUSY_BURST_MAX        = 16u,
    PONG_WIFI_BUSY_BUDGET_US        = 500u,
    PONG_WIFI_UNASSOC_IDLE_MIN_MS   = 25u
};

typedef struct {
    uint32_t empty_streak;
    uint32_t masked;
    uint32_t permanent_fallback;
    uint32_t strikes;
    uint32_t real_wake;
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
        __atomic_store_n(&g->empty_streak, 0u, __ATOMIC_RELAXED);
        __atomic_store_n(&g->real_wake, 1u, __ATOMIC_RELEASE);
        return 0;
    }
    if (__atomic_load_n(&g->masked, __ATOMIC_ACQUIRE) != 0u) {
        return 0;
    }
    const uint32_t cur_streak = __atomic_load_n(&g->empty_streak, __ATOMIC_RELAXED);
    const uint32_t streak = (cur_streak < UINT32_MAX) ? (cur_streak + 1u) : UINT32_MAX;
    __atomic_store_n(&g->empty_streak, streak, __ATOMIC_RELAXED);
    if (streak >= PONG_WIFI_MSI_EMPTY_LIMIT) {
        __atomic_store_n(&g->masked, 1u, __ATOMIC_RELEASE);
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
    const uint32_t masked = __atomic_load_n(&g->masked, __ATOMIC_ACQUIRE);
    const uint32_t strikes = __atomic_load_n(&g->strikes, __ATOMIC_RELAXED);
    const uint32_t real_wake = __atomic_load_n(&g->real_wake, __ATOMIC_ACQUIRE);
    if (strikes > 0u && masked == 0u &&
        (real_wake != 0u || msi_arrivals != g->arrivals_at_rearm)) {
        __atomic_store_n(&g->strikes, 0u, __ATOMIC_RELAXED);
        __atomic_store_n(&g->real_wake, 0u, __ATOMIC_RELAXED);
    }
    if (masked == 0u || g->permanent_fallback != 0u) {
        return 0;
    }
    if (g->rearm_at_ms == 0ull) {
        const uint32_t cur_strikes = __atomic_load_n(&g->strikes, __ATOMIC_RELAXED);
        const uint32_t next_strikes = (cur_strikes < UINT32_MAX) ? (cur_strikes + 1u) : UINT32_MAX;
        __atomic_store_n(&g->strikes, next_strikes, __ATOMIC_RELAXED);
        if (next_strikes >= PONG_WIFI_MSI_MAX_STRIKES) {
            g->permanent_fallback = 1u;
            return 2;
        }
        g->rearm_at_ms = (now_ms > UINT64_MAX - (uint64_t)PONG_WIFI_MSI_COOLDOWN_MS)
                             ? UINT64_MAX
                             : (now_ms + (uint64_t)PONG_WIFI_MSI_COOLDOWN_MS);
        return 0;
    }
    if (now_ms >= g->rearm_at_ms) {
        g->rearm_at_ms = 0ull;
        g->arrivals_at_rearm = msi_arrivals;
        __atomic_store_n(&g->real_wake, 0u, __ATOMIC_RELAXED);
        __atomic_store_n(&g->empty_streak, 0u, __ATOMIC_RELAXED);
        __atomic_store_n(&g->masked, 0u, __ATOMIC_RELEASE);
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

static inline int pong_wifi_want_ps_dhcp(uint32_t ps_mode,
                                         int display_off,
                                         int system_asleep,
                                         int wake_boost,
                                         int dhcp_pending)
{
    return pong_wifi_want_ps(ps_mode, display_off, system_asleep,
                             (wake_boost || dhcp_pending) ? 1 : 0);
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

static inline int pong_wifi_in_active_burst(uint64_t now_ms, uint64_t last_activity_ms)
{
    return (last_activity_ms != 0ull && now_ms >= last_activity_ms &&
            (now_ms - last_activity_ms) < (uint64_t)PONG_WIFI_ACTIVE_BURST_MS) ? 1 : 0;
}

static inline uint32_t pong_wifi_effective_idle_ms_state(uint32_t base_idle_ms,
                                                         int display_off,
                                                         int wake_boost,
                                                         int msi_masked,
                                                         int unassoc_idle)
{
    uint32_t eff = pong_wifi_effective_idle_ms(base_idle_ms, display_off, wake_boost, msi_masked);
    if (unassoc_idle && !wake_boost && !msi_masked && eff < PONG_WIFI_UNASSOC_IDLE_MIN_MS) {
        eff = PONG_WIFI_UNASSOC_IDLE_MIN_MS;
    }
    return eff;
}

static inline uint32_t pong_wifi_effective_idle_ms_active(uint32_t base_idle_ms,
                                                          int display_off,
                                                          int wake_boost,
                                                          int msi_masked,
                                                          int unassoc_idle,
                                                          int active_burst)
{
    uint32_t eff = pong_wifi_effective_idle_ms_state(base_idle_ms, display_off, wake_boost, msi_masked, unassoc_idle);
    if (active_burst && !display_off && !unassoc_idle && eff > PONG_WIFI_ACTIVE_IDLE_MS) {
        eff = PONG_WIFI_ACTIVE_IDLE_MS;
    }
    return eff;
}

static inline uint32_t pong_wifi_effective_raise_ms_active(uint32_t base_raise_ms,
                                                           int display_off,
                                                           int wake_boost,
                                                           int msi_masked,
                                                           int active_burst)
{
    uint32_t eff = pong_wifi_effective_raise_ms(base_raise_ms, display_off, wake_boost, msi_masked);
    if (active_burst && !display_off && eff > PONG_WIFI_ACTIVE_RAISE_MS) {
        eff = PONG_WIFI_ACTIVE_RAISE_MS;
    }
    return eff;
}

typedef struct {
    uint64_t last_raise_ms;
    uint32_t seen_arrivals;
    uint32_t dbi_w1c_wakes;
    uint32_t fallback_raises;
    uint8_t initialized;
} PongWifiIrqGate;

static inline void pong_wifi_irq_gate_init(PongWifiIrqGate *gate)
{
    if (gate) {
        memset(gate, 0, sizeof(*gate));
    }
}

/* zizhan P0-1: decides whether lx_pump() raises emulated ath11k/MHI interrupts.
 *  - legacy_or_force != 0 (zizhan_wifi_legacy_step=1, cold init, or sleep drain):
 *    raises immediately.
 *  - msi_arrivals != gate->seen_arrivals (GIC SPI140 MSI delivered): raises immediately.
 *  - msi_arrivals == 0 && dbi_msi_status != 0 (local SoC RC DBI 0x830 latched endpoint
 *    MSI bits without waking SPI140): sets *w1c_out = dbi_msi_status for local W1C clear
 *    without crossing the PCIe link, and raises immediately.
 *  - Otherwise raises only after eff_raise_ms (100 ms screen-on / 500 ms screen-off). */
static inline int pong_wifi_irq_gate_due(PongWifiIrqGate *gate,
                                         uint64_t now_ms,
                                         uint32_t msi_arrivals,
                                         uint32_t dbi_msi_status,
                                         uint32_t eff_raise_ms,
                                         int legacy_or_force,
                                         uint32_t *w1c_out)
{
    if (w1c_out) {
        *w1c_out = 0u;
    }
    if (!gate) {
        return 1;
    }
    if (legacy_or_force) {
        gate->seen_arrivals = msi_arrivals;
        gate->last_raise_ms = now_ms;
        gate->initialized = 1u;
        return 1;
    }
    if (msi_arrivals != gate->seen_arrivals) {
        gate->seen_arrivals = msi_arrivals;
        gate->last_raise_ms = now_ms;
        gate->initialized = 1u;
        return 1;
    }
    if (msi_arrivals == 0u && dbi_msi_status != 0u) {
        if (w1c_out) {
            *w1c_out = dbi_msi_status;
        }
        gate->dbi_w1c_wakes++;
        gate->last_raise_ms = now_ms;
        gate->initialized = 1u;
        return 1;
    }
    if (gate->initialized && now_ms < gate->last_raise_ms) {
        gate->last_raise_ms = now_ms;
        return 0;
    }
    if (!gate->initialized || (now_ms - gate->last_raise_ms) >= (uint64_t)eff_raise_ms) {
        gate->fallback_raises++;
        gate->last_raise_ms = now_ms;
        gate->initialized = 1u;
        return 1;
    }
    return 0;
}

typedef struct {
    uint32_t streak;
    uint64_t burst_start_us;
} PongWifiBusyBudget;

static inline void pong_wifi_busy_reset(PongWifiBusyBudget *b)
{
    if (b) {
        b->streak = 0u;
        b->burst_start_us = 0ull;
    }
}

/* zizhan P0-1: allows up to 16 inline drain steps (bounded by 500 us) while RX/TX
 * rings remain busy before yielding via IOSleep(1). */
static inline int pong_wifi_busy_should_yield(PongWifiBusyBudget *b,
                                              int busy,
                                              uint64_t now_us,
                                              int legacy_step)
{
    if (!b || !busy) {
        if (b) {
            b->streak = 0u;
            b->burst_start_us = 0ull;
        }
        return 0;
    }
    if (legacy_step) {
        b->streak = 0u;
        b->burst_start_us = 0ull;
        return 1;
    }
    if (b->streak == 0u) {
        b->burst_start_us = now_us;
    }
    if (b->streak < UINT32_MAX) {
        b->streak++;
    }
    if (b->streak >= PONG_WIFI_BUSY_BURST_MAX ||
        (now_us >= b->burst_start_us &&
         (now_us - b->burst_start_us) >= (uint64_t)PONG_WIFI_BUSY_BUDGET_US)) {
        b->streak = 0u;
        b->burst_start_us = 0ull;
        return 1;
    }
    return 0;
}

#ifdef __cplusplus
}
#endif

#endif /* PONG_WIFI_MSI_H */
