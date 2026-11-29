/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host regression test for PongWifiMsi.h (WIFI-01 MSI recovery & WIFI-02 sleep/wake boost). */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include "PongWifiMsi.h"

static void test_wifi01_msi_recovery(void)
{
    PongWifiMsiGuard g;
    pong_wifi_msi_init(&g);

    /* 63 empty SPI140 pulses (e.g. ASPM L1 link events) followed by 1 real MSI never masks MSI */
    for (unsigned i = 0u; i < 63u; ++i) {
        assert(pong_wifi_msi_on_irq(&g, 0u) == 0);
    }
    assert(pong_wifi_msi_on_irq(&g, 1u) == 0);
    assert(__atomic_load_n(&g.empty_streak, __ATOMIC_RELAXED) == 0u);
    assert(__atomic_load_n(&g.masked, __ATOMIC_ACQUIRE) == 0u);
    assert(__atomic_load_n(&g.strikes, __ATOMIC_RELAXED) == 0u);
    assert(__atomic_load_n(&g.real_wake, __ATOMIC_ACQUIRE) == 1u);

    /* Burst of 64 consecutive empty IRQs masks MSI once, then worker re-arms after 100 ms cooldown */
    uint32_t arrivals = 10u;
    for (unsigned i = 0u; i < 63u; ++i) {
        assert(pong_wifi_msi_on_irq(&g, 0u) == 0);
    }
    assert(pong_wifi_msi_on_irq(&g, 0u) == 1);
    assert(__atomic_load_n(&g.masked, __ATOMIC_ACQUIRE) == 1u);
    /* While masked, screen-off poll/raise clamps to <=20/25 ms instead of 50/500 ms */
    assert(pong_wifi_effective_idle_ms(5u, 1, 0, 1) == PONG_WIFI_FALLBACK_IDLE_MS);
    assert(pong_wifi_effective_raise_ms(100u, 1, 0, 1) == PONG_WIFI_FALLBACK_RAISE_MS);

    /* Worker schedules 100 ms cooldown on first step, re-arms at t+100 ms */
    assert(pong_wifi_msi_worker_step(&g, 1000ull, arrivals) == 0);
    assert(__atomic_load_n(&g.strikes, __ATOMIC_RELAXED) == 1u &&
           __atomic_load_n(&g.masked, __ATOMIC_ACQUIRE) == 1u);
    assert(pong_wifi_msi_worker_step(&g, 1099ull, arrivals) == 0);
    assert(pong_wifi_msi_worker_step(&g, 1100ull, arrivals) == 1);
    assert(__atomic_load_n(&g.masked, __ATOMIC_ACQUIRE) == 0u &&
           __atomic_load_n(&g.empty_streak, __ATOMIC_RELAXED) == 0u &&
           __atomic_load_n(&g.real_wake, __ATOMIC_ACQUIRE) == 0u);

    /* One real MSI arrival (via IRQ real_wake + counter) resets strike count to 0 */
    assert(pong_wifi_msi_on_irq(&g, 1u) == 0);
    arrivals++;
    assert(pong_wifi_msi_worker_step(&g, 1200ull, arrivals) == 0);
    assert(__atomic_load_n(&g.strikes, __ATOMIC_RELAXED) == 0u &&
           __atomic_load_n(&g.real_wake, __ATOMIC_ACQUIRE) == 0u &&
           g.permanent_fallback == 0u);

    /* Unrecovered hardware storm (8 consecutive strikes with 0 real MSI arrivals) stays bounded in fast-poll */
    uint64_t t = 2000ull;
    for (unsigned s = 1u; s < PONG_WIFI_MSI_MAX_STRIKES; ++s) {
        for (unsigned i = 0u; i < PONG_WIFI_MSI_EMPTY_LIMIT - 1u; ++i) {
            assert(pong_wifi_msi_on_irq(&g, 0u) == 0);
        }
        assert(pong_wifi_msi_on_irq(&g, 0u) == 1);
        assert(pong_wifi_msi_worker_step(&g, t, arrivals) == 0);
        t += PONG_WIFI_MSI_COOLDOWN_MS;
        assert(pong_wifi_msi_worker_step(&g, t, arrivals) == 1);
        t += 10ull;
    }
    for (unsigned i = 0u; i < PONG_WIFI_MSI_EMPTY_LIMIT - 1u; ++i) {
        assert(pong_wifi_msi_on_irq(&g, 0u) == 0);
    }
    assert(pong_wifi_msi_on_irq(&g, 0u) == 1);
    assert(pong_wifi_msi_worker_step(&g, t, arrivals) == 2);
    assert(g.permanent_fallback == 1u && g.masked == 1u);
    assert(pong_wifi_effective_raise_ms(100u, 1, 0, 1) == PONG_WIFI_FALLBACK_RAISE_MS);
}

static void test_wifi02_sleep_and_dark_wake(void)
{
    /* Screen-off steady state (no wake boost): PS=1, effIdle=50 ms, effRaise=500 ms */
    assert(pong_wifi_in_wake_boost(5000ull, 3000ull) == 0);
    assert(pong_wifi_want_ps(2u, 1, 0, 0) == 1);
    assert(pong_wifi_effective_idle_ms(5u, 1, 0, 0) == 50u);
    assert(pong_wifi_effective_raise_ms(100u, 1, 0, 0) == 500u);

    /* System sleep overrides boost -> PS=1 */
    assert(pong_wifi_want_ps(2u, 0, 1, 1) == 1);

    /* Post-wake Dark Wake 2000 ms boost (display still 0): PS=0, effIdle=5 ms, effRaise=100 ms! */
    const uint64_t boost_until = 10000ull + PONG_WIFI_WAKE_BOOST_MS;
    const int boost = pong_wifi_in_wake_boost(10250ull, boost_until);
    assert(boost == 1);
    assert(pong_wifi_want_ps(2u, 1, 0, boost) == 0);
    assert(pong_wifi_effective_idle_ms(5u, 1, boost, 0) == 5u);
    assert(pong_wifi_effective_raise_ms(100u, 1, boost, 0) == 100u);

    /* Once 2000 ms Dark Wake window expires and display remains off -> returns to PS=1 & 50/500 ms */
    const int expired = pong_wifi_in_wake_boost(12000ull, boost_until);
    assert(expired == 0);
    assert(pong_wifi_want_ps(2u, 1, 0, expired) == 1);
    assert(pong_wifi_effective_idle_ms(5u, 1, expired, 0) == 50u);
    assert(pong_wifi_effective_raise_ms(100u, 1, expired, 0) == 500u);
}

int main(void)
{
    test_wifi01_msi_recovery();
    test_wifi02_sleep_and_dark_wake();
    puts("PASS: Wi-Fi SPI140 MSI recovery and sleep/Dark-Wake boost verified");
    return 0;
}
