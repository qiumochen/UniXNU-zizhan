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

    /* F-02: DHCP pending inhibits 802.11 PS on display-off, but never overrides deep sleep or ps_mode=1 */
    assert(pong_wifi_want_ps_dhcp(2u, 1, 0, 0, 1) == 0);
    assert(pong_wifi_want_ps_dhcp(2u, 1, 0, 0, 0) == 1);
    assert(pong_wifi_want_ps_dhcp(2u, 1, 1, 0, 1) == 1);
    assert(pong_wifi_want_ps_dhcp(1u, 1, 0, 0, 1) == 1);
}

static void test_perf02a_p01_irq_gate_and_busy_budget(void)
{
    PongWifiIrqGate gate;
    pong_wifi_irq_gate_init(&gate);
    uint32_t w1c = 0u;

    /* 1. Uninitialized gate raises once on cold start (t=0 ms), then suppresses inside <100 ms window */
    assert(pong_wifi_irq_gate_due(&gate, 0ull, 0u, 0u, 100u, 0, &w1c) == 1);
    assert(w1c == 0u && gate.initialized == 1u && gate.fallback_raises == 1u);
    assert(pong_wifi_irq_gate_due(&gate, 5ull, 0u, 0u, 100u, 0, &w1c) == 0);
    assert(w1c == 0u);
    assert(pong_wifi_irq_gate_due(&gate, 99ull, 0u, 0u, 100u, 0, &w1c) == 0);
    assert(w1c == 0u);
    assert(pong_wifi_irq_gate_due(&gate, 100ull, 0u, 0u, 100u, 0, &w1c) == 1);
    assert(w1c == 0u && gate.fallback_raises == 2u);

    /* 2. Local SoC RC DBI MsiStatus (0x830) latches 0xc007f while SPI140 arrivals==0: immediate wake + W1C! */
    assert(pong_wifi_irq_gate_due(&gate, 105ull, 0u, 0xc007fu, 100u, 0, &w1c) == 1);
    assert(w1c == 0xc007fu && gate.dbi_w1c_wakes == 1u);
    /* Subsequent idle ticks stay quiet until t + 100 ms from 105 ms */
    assert(pong_wifi_irq_gate_due(&gate, 204ull, 0u, 0u, 100u, 0, &w1c) == 0);
    assert(w1c == 0u);
    assert(pong_wifi_irq_gate_due(&gate, 205ull, 0u, 0u, 100u, 0, &w1c) == 1);
    assert(w1c == 0u && gate.fallback_raises == 3u);

    /* 3. Screen-off (eff_raise_ms=500): suppressed for 499 ms when DBI MsiStatus==0, fires at +500 ms */
    assert(pong_wifi_irq_gate_due(&gate, 704ull, 0u, 0u, 500u, 0, &w1c) == 0);
    assert(pong_wifi_irq_gate_due(&gate, 705ull, 0u, 0u, 500u, 0, &w1c) == 1);

    /* 4. Real GIC SPI140 MSI arrival: wakes immediately and NEVER touches DBI W1C (zero race with hard IRQ) */
    assert(pong_wifi_irq_gate_due(&gate, 706ull, 1u, 0xc007fu, 100u, 0, &w1c) == 1);
    assert(w1c == 0u && gate.seen_arrivals == 1u);

    /* 5. zizhan_wifi_legacy_step=1 / pre-sleep drain force flag bypasses gate cleanly */
    assert(pong_wifi_irq_gate_due(&gate, 707ull, 1u, 0u, 100u, 1, &w1c) == 1);
    assert(w1c == 0u);

    /* 6. Unassociated non-scanning idle floor relaxes worker poll to 25 ms while keeping 5 ms when associated */
    assert(pong_wifi_effective_idle_ms_state(5u, 0, 0, 0, 1) == PONG_WIFI_UNASSOC_IDLE_MIN_MS);
    assert(pong_wifi_effective_idle_ms_state(5u, 0, 0, 0, 0) == 5u);
    assert(pong_wifi_effective_idle_ms_state(5u, 1, 0, 0, 1) == 50u);
    assert(pong_wifi_effective_idle_ms_state(40u, 0, 0, 0, 1) == 40u);

    /* 7. Bounded inline busy drain: up to 16 steps or 500 us before yielding IOSleep(1) */
    PongWifiBusyBudget b;
    pong_wifi_busy_reset(&b);
    for (unsigned i = 1u; i < PONG_WIFI_BUSY_BURST_MAX; ++i) {
        assert(pong_wifi_busy_should_yield(&b, 1, 1000ull + i * 10ull, 0) == 0);
    }
    assert(pong_wifi_busy_should_yield(&b, 1, 1200ull, 0) == 1);
    assert(b.streak == 0u);

    /* Time cap triggers yield at 500 us even if step count < 16 */
    assert(pong_wifi_busy_should_yield(&b, 1, 5000ull, 0) == 0);
    assert(pong_wifi_busy_should_yield(&b, 1, 5000ull + PONG_WIFI_BUSY_BUDGET_US - 1ull, 0) == 0);
    assert(pong_wifi_busy_should_yield(&b, 1, 5000ull + PONG_WIFI_BUSY_BUDGET_US, 0) == 1);
    assert(b.streak == 0u);

    /* Non-busy step resets streak */
    assert(pong_wifi_busy_should_yield(&b, 1, 8000ull, 0) == 0);
    assert(b.streak == 1u);
    assert(pong_wifi_busy_should_yield(&b, 0, 8010ull, 0) == 0);
    assert(b.streak == 0u);

    /* Legacy step fallback yields on the very first busy step */
    assert(pong_wifi_busy_should_yield(&b, 1, 9000ull, 1) == 1);
    assert(b.streak == 0u);

    /* 8. Active traffic burst clamps idle/raise to 1 ms while display is ON, then restores 5/100 ms idle & 50/500 ms screen-off */
    assert(pong_wifi_in_active_burst(1000ull, 0ull) == 0);
    assert(pong_wifi_in_active_burst(1000ull, 900ull) == 1);
    assert(pong_wifi_in_active_burst(1000ull + PONG_WIFI_ACTIVE_BURST_MS, 1000ull) == 0);
    assert(pong_wifi_effective_idle_ms_active(5u, 0, 0, 0, 0, 1) == PONG_WIFI_ACTIVE_IDLE_MS);
    assert(pong_wifi_effective_raise_ms_active(100u, 0, 0, 0, 1) == PONG_WIFI_ACTIVE_RAISE_MS);
    /* Display off or unassoc ignores active burst so ASPM L1 power saving stays untouched */
    assert(pong_wifi_effective_idle_ms_active(5u, 1, 0, 0, 0, 1) == 50u);
    assert(pong_wifi_effective_raise_ms_active(100u, 1, 0, 0, 1) == 500u);
    assert(pong_wifi_effective_idle_ms_active(5u, 0, 0, 0, 1, 1) == PONG_WIFI_UNASSOC_IDLE_MIN_MS);
    /* Burst expired restores 5 ms / 100 ms */
    assert(pong_wifi_effective_idle_ms_active(5u, 0, 0, 0, 0, 0) == 5u);
    assert(pong_wifi_effective_raise_ms_active(100u, 0, 0, 0, 0) == 100u);
}

int main(void)
{
    test_wifi01_msi_recovery();
    test_wifi02_sleep_and_dark_wake();
    test_perf02a_p01_irq_gate_and_busy_budget();
    puts("PASS: Wi-Fi SPI140 MSI recovery, DBI MsiStatus gate, busy budget, and sleep/Dark-Wake boost verified");
    return 0;
}
