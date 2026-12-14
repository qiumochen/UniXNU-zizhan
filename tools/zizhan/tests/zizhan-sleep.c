/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host unit tests for ArmCpuSleep.h and ZizhanSleepPlan.h (Track 1 POWER-02). */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../../../drivers/ArmCpu/ArmCpuSleep.h"
#include "../../../drivers/ArmDTPlatform/ZizhanSleepPlan.h"

static void set_bit(uint32_t words[ARMCPU_SLEEP_SPI_WORDS], uint32_t intid)
{
    words[intid / 32u] |= 1u << (intid % 32u);
}

static int has_bit(const uint32_t words[ARMCPU_SLEEP_SPI_WORDS], uint32_t intid)
{
    return (words[intid / 32u] >> (intid % 32u)) & 1u;
}

static void test_armcpu_sleep(void)
{
    assert(sizeof(struct armcpu_sleep_board) == ARMCPU_SLEEP_BOARD_SIZE);
    assert(sizeof(struct armcpu_sleep_stats) == ARMCPU_SLEEP_STATS_SIZE);

    uint32_t owned[ARMCPU_SLEEP_SPI_WORDS] = {0}, keep[ARMCPU_SLEEP_SPI_WORDS];
    set_bit(owned, 240u);
    set_bit(owned, 172u);
    const uint32_t wake[] = {240u, 513u, 15u, 2000u};
    armcpu_sleep_keep_owned(owned, wake, 4u, keep);
    assert(has_bit(keep, 240u));
    assert(!has_bit(keep, 172u));
    assert(!has_bit(keep, 513u));
    assert(keep[0] == 0u);
    assert(armcpu_sleep_armed(keep) == 1);

    assert(armcpu_sleep_decide(240u, 1, 27u) == ArmcpuWakeSource);
    assert(armcpu_sleep_decide(27u, 0, 27u) == ArmcpuWakeTimer);
    assert(armcpu_sleep_decide(240u, 0, 27u) == ArmcpuWakeNone);

    assert(armcpu_sleep_deadline(1000ull, 0u, 19200000ull) == ARMCPU_SLEEP_NEVER);
    assert(armcpu_sleep_deadline(1000ull, 3600u, 19200000ull) == 1000ull + 3600ull * 19200000ull);
    assert(armcpu_sleep_tick_interval(100u, 19200000ull) == 1920000ull);

    uint64_t tick_at = 500ull;
    assert(armcpu_sleep_timer(520ull, 1000ull, &tick_at, 100ull) == ArmcpuTimerTick);
    assert(tick_at == 620ull);
    assert(armcpu_sleep_timer(1000ull, 1000ull, &tick_at, 100ull) == ArmcpuTimerWake);

    uint32_t pending[ARMCPU_SLEEP_SPI_WORDS] = {0};
    set_bit(pending, 172u);
    assert(armcpu_sleep_pending_source(pending, keep) == ARMCPU_SLEEP_SPURIOUS);
    set_bit(pending, 240u);
    assert(armcpu_sleep_pending_source(pending, keep) == 240u);

    struct armcpu_sleep_storm storm = {0, 0, 0};
    for (unsigned i = 1; i < ARMCPU_SLEEP_STORM_LIMIT; ++i) {
        assert(armcpu_sleep_storm(&storm, 240u, i * 2ull, 10ull) == 0);
    }
    assert(armcpu_sleep_storm(&storm, 240u, ARMCPU_SLEEP_STORM_LIMIT * 2ull, 10ull) == 1);
}

static void test_zizhan_sleep_plan(void)
{
    /* Reserved SM8475 zizhan GPIOs: 28..31 and 36..39 must never be touched! */
    assert(zizhan_sleep_pin_usable(0u) == 1);
    assert(zizhan_sleep_pin_usable(27u) == 1);
    for (uint32_t g = 28u; g <= 31u; ++g) assert(zizhan_sleep_pin_usable(g) == 0);
    assert(zizhan_sleep_pin_usable(32u) == 1);
    for (uint32_t g = 36u; g <= 39u; ++g) assert(zizhan_sleep_pin_usable(g) == 0);
    assert(zizhan_sleep_pin_usable(62u) == 1);
    assert(zizhan_sleep_pin_usable(209u) == 1);
    assert(zizhan_sleep_pin_usable(210u) == 0);

    uint32_t saved[ZIZHAN_SLEEP_GPIO_COUNT] = {0}, asleep[ZIZHAN_SLEEP_GPIO_COUNT] = {0};
    saved[10] = (3u << 5) | 1u; /* AP-targeted enabled IRQ -> disabled while asleep */
    saved[12] = (2u << 5) | 1u; /* DSP-targeted enabled IRQ -> preserved */
    saved[28] = 0xffu;          /* reserved -> zeroed */
    saved[62] = (3u << 5) | (3u << 2);
    zizhan_sleep_tlmm_keep(saved, asleep);
    assert((asleep[10] & 1u) == 0u);
    assert(asleep[12] == saved[12]);
    assert(asleep[28] == 0u);

    /* Lid GPIO 62 polarity: closed (0) -> level high (polarity=1); open (1) -> level low (polarity=0) */
    const uint32_t cfg_closed = zizhan_sleep_lid_cfg(0u, 1);
    assert((cfg_closed & ZIZHAN_SLEEP_INTR_ENABLE) != 0u);
    assert((cfg_closed & ZIZHAN_SLEEP_INTR_POLARITY) != 0u);
    assert((cfg_closed & ZIZHAN_SLEEP_INTR_DETECTION) == 0u);

    const uint32_t cfg_open = zizhan_sleep_lid_cfg(0xffu, 0);
    assert((cfg_open & ZIZHAN_SLEEP_INTR_ENABLE) != 0u);
    assert((cfg_open & ZIZHAN_SLEEP_INTR_POLARITY) == 0u);
    assert((cfg_open & ZIZHAN_SLEEP_INTR_DETECTION) == 0u);

    assert(zizhan_sleep_lid_closed(0u) == 1);
    assert(zizhan_sleep_lid_closed(1u) == 0);
    assert(zizhan_sleep_lid_changed(1u, 1) == 1);
    assert(zizhan_sleep_lid_changed(0u, 1) == 0);
    assert(zizhan_sleep_lid_changed(0u, 0) == 1);

    /* Watchdog 10 s cadence across 100 ms ticks & autoreset deadline guard */
    int ping = 0;
    assert(zizhan_sleep_tick_plan(0u, 100u, 0, 0, 0, &ping) == ZizhanWakeNone && ping == 1);
    assert(zizhan_sleep_tick_plan(50u, 100u, 0, 0, 0, &ping) == ZizhanWakeNone && ping == 0);
    assert(zizhan_sleep_tick_plan(100u, 100u, 0, 0, 0, &ping) == ZizhanWakeNone && ping == 1);
    assert(zizhan_sleep_tick_plan(12u, 100u, 0, 1, 0, &ping) == ZizhanWakePower);
    assert(zizhan_sleep_tick_plan(12u, 100u, 0, 0, 1, &ping) == ZizhanWakeLid);
    assert(zizhan_sleep_tick_plan(12u, 100u, 1, 1, 1, &ping) == ZizhanWakeDeadline);

    /* Coulomb-counter sleep discharge math: 2000 uAh over 90000 ms (90 s) = 80 mA -> -80 mA, ~336 mW @ 4200 mV */
    const ZizhanSleepPowerSummary p = zizhan_sleep_avg_power(4000000, 3998000, 4200, 4200, 90000ull);
    assert(p.valid == 1);
    assert(p.delta_uah == 2000);
    assert(p.avg_ma == -80);
    assert(p.avg_mw == 336);

    /* Auto-sleep gating */
    assert(zizhan_autosleep_due(1, 0, 0, 0, 0, 0, 4u, 4u) == 1);
    assert(zizhan_autosleep_due(1, 0, 0, 1, 0, 0, 10u, 4u) == 0); /* audio busy holds off */
    assert(zizhan_autosleep_due(1, 0, 1, 0, 0, 0, 10u, 4u) == 0); /* legacy A/B hold */
    assert(zizhan_autosleep_due(0, 0, 0, 0, 0, 0, 10u, 4u) == 0); /* display on */
    assert(zizhan_autosleep_due_vpu(1, 0, 0, 0, 0, 0, 0, 4u, 4u) == 1);
    assert(zizhan_autosleep_due_vpu(1, 0, 0, 0, 0, 1, 0, 10u, 4u) == 0); /* VPU busy holds off */
    assert(zizhan_autosleep_step_idle_seconds(1, 0, 0, 0, 0, 3u) == 4u);
    assert(zizhan_autosleep_step_idle_seconds(1, 0, 0, 0, 1, 7u) == 0u); /* VPU busy resets idle countdown */
    assert(zizhan_autosleep_step_idle_seconds(1, 0, 1, 0, 0, 5u) == 0u); /* audio busy resets idle countdown */
    assert(zizhan_autosleep_step_idle_seconds(1, 0, 0, 1, 0, 5u) == 0u); /* camera busy resets idle countdown */
    assert(zizhan_autosleep_step_idle_seconds(1, 1, 0, 0, 0, 5u) == 0u); /* cover hold resets idle countdown */
    assert(zizhan_autosleep_step_idle_seconds(0, 0, 0, 0, 0, 5u) == 0u); /* display on resets idle countdown */

    /* POWER-08: 250 ms sleep tick cadence (40 ticks = 10 s watchdog keepalive) */
    assert(armcpu_sleep_tick_interval(250u, 19200000ull) == 4800000ull);
    assert(zizhan_sleep_tick_plan(0u, 250u, 0, 0, 0, &ping) == ZizhanWakeNone && ping == 1);
    assert(zizhan_sleep_tick_plan(20u, 250u, 0, 0, 0, &ping) == ZizhanWakeNone && ping == 0);
    assert(zizhan_sleep_tick_plan(40u, 250u, 0, 0, 0, &ping) == ZizhanWakeNone && ping == 1);

    /* POWER-08 & OUTER-05: Outer DSI1 panel target state, cover blanking, clock hold & DCS FIFO word encoding */
    assert(zizhan_outer_panel_wanted(0, 0, 1, 0) == 1); /* disabled -> keep UEFI state */
    assert(zizhan_outer_panel_wanted(1, 0, 0, 1) == 1); /* probe active -> keep on */
    assert(zizhan_outer_panel_wanted(1, 0, 0, 0) == 0); /* unfolded awake -> outer OFF */
    assert(zizhan_outer_panel_wanted(1, 0, 1, 0) == 0); /* unfolded asleep -> outer OFF */
    assert(zizhan_outer_panel_wanted(1, 1, 0, 0) == 1); /* folded awake -> outer ON */
    assert(zizhan_outer_panel_wanted(1, 1, 1, 0) == 0); /* folded deep sleep -> outer OFF */
    assert(zizhan_outer_panel_wanted_view(1, 1, 0, 0, 0) == 0); /* folded cover blank (active_view=0) -> outer OFF */
    assert(zizhan_outer_panel_wanted_view(1, 1, 1, 0, 0) == 1); /* folded cover clock/desktop -> outer ON */
    assert(zizhan_outer_panel_wanted_view(1, 1, 1, 1, 0) == 0); /* folded system sleep -> outer OFF */
    assert(zizhan_cover_autosleep_blocked(1, 1, 0) == 1);       /* cover clock window holds auto-sleep */
    assert(zizhan_cover_autosleep_blocked(1, 0, 0) == 0);       /* cover blank releases auto-sleep */
    assert(zizhan_cover_autosleep_blocked(1, 1, 1) == 0);       /* unattended benchmark never blocked */
    assert(zizhan_cover_autosleep_blocked(0, 1, 0) == 0);       /* unfolded never blocked */
    assert(zizhan_sleep_wake_cover_clock(ZizhanWakePower, 1) == 1);
    assert(zizhan_sleep_wake_cover_clock(ZizhanWakePower, 0) == 0);
    assert(zizhan_sleep_wake_cover_clock(ZizhanWakeLid, 1) == 0);

    /* K-P1-05 regression: waking while folded (lid_closed_now == 1) MUST NEVER claim userWake=1
     * on IOPMrootDomain, otherwise IODisplayWrangler lights the inner 8.02" DSI0 OLED inside the fold! */
    assert(zizhan_sleep_claim_user_wake(ZizhanWakePower, 1u, 1, 1) == 0);
    assert(zizhan_sleep_claim_user_wake(ZizhanWakeLid, 1u, 1, 1) == 0);
    assert(zizhan_sleep_claim_user_wake(ZizhanWakeNone, 2u, 1, 1) == 0);
    assert(zizhan_sleep_claim_user_wake(ZizhanWakePower, 1u, 0, 0) == 1);
    assert(zizhan_sleep_claim_user_wake(ZizhanWakeLid, 1u, 0, 0) == 1);
    assert(zizhan_sleep_claim_user_wake(ZizhanWakeNone, 2u, 0, 1) == 1);
    assert(zizhan_sleep_claim_user_wake(ZizhanWakeNone, 2u, 0, 0) == 0);
    assert(zizhan_sleep_claim_user_wake(ZizhanWakeDeadline, 1u, 0, 1) == 0);

    /* Phase 58: Post-HasPoweredOn display-wake gate across unfolded + folded O-2/O-3 vs legacy Cover Clock */
    assert(zizhan_sleep_should_light_display(0, 0u, ZizhanWakePower, 1u, 0, 0) == 1);
    assert(zizhan_sleep_should_light_display(0, 0u, ZizhanWakeLid, 1u, 0, 0) == 1);
    assert(zizhan_sleep_should_light_display(0, 0u, ZizhanWakeNone, 2u, 1, 0) == 1);
    assert(zizhan_sleep_should_light_display(0, 0u, ZizhanWakeNone, 2u, 1, 1) == 0); /* unattended benchmark stays dark */
    assert(zizhan_sleep_should_light_display(0, 0u, ZizhanWakeDeadline, 1u, 1, 0) == 0);
    assert(zizhan_sleep_should_light_display(1, 0u, ZizhanWakePower, 1u, 1, 0) == 0); /* folded blank -> stays off */
    assert(zizhan_sleep_should_light_display(1, 1u, ZizhanWakePower, 1u, 1, 0) == 0); /* folded legacy Cover Clock -> disp=0 */
    assert(zizhan_sleep_should_light_display(1, 2u, ZizhanWakePower, 1u, 0, 0) == 1); /* folded O-2/O-3 desktop -> light (inner DSI0 cover-muted) */
    assert(zizhan_sleep_should_light_display(1, 3u, ZizhanWakePower, 1u, 0, 0) == 1);
    assert(zizhan_sleep_should_light_display(1, 3u, ZizhanWakeNone, 2u, 1, 0) == 0);  /* folded timer wake -> no display */
    assert(zizhan_sleep_should_light_display(1, 3u, ZizhanWakeDeadline, 1u, 1, 0) == 0);

    /* Bare-phone hinge-only fold regression (no magnetic case -> GPIO62 reads open=0, while SLPI hinge
     * or outer fold state is closed=1): must still report effective lid closed so power-key wake lights
     * ONLY the outer cover clock (userWake=0, K-P1-05) and holds the 12 s cover clock window; conversely,
     * unfolding from Hall sleep (ZizhanWakeLid + !gpio62_closed) immediately reports open (0). */
    {
        const int bare_slpi = zizhan_sleep_effective_lid_closed(ZizhanWakePower, 0, 0, 1);
        const int bare_outer = zizhan_sleep_effective_lid_closed(ZizhanWakePower, 0, 1, -1);
        assert(bare_slpi == 1 && bare_outer == 1);
        assert(zizhan_sleep_wake_cover_clock(ZizhanWakePower, bare_slpi) == 1);
        assert(zizhan_sleep_claim_user_wake(ZizhanWakePower, 1u, bare_slpi, 1) == 0);
        assert(zizhan_cover_autosleep_blocked(bare_slpi, 1, 0) == 1);
        /* SLPI stub -1 (reduced kernel / DSP off) with open GPIO62 & open outer state -> open (0) */
        assert(zizhan_sleep_effective_lid_closed(ZizhanWakeNone, 0, 0, -1) == 0);
        /* Hall unfold wake overrides pre-debounce outer_lid_closed=1 / slpi=1 */
        assert(zizhan_sleep_effective_lid_closed(ZizhanWakeLid, 0, 1, 1) == 0);
        /* Hall fold-close wake with physical GPIO62 closed reports closed (1) */
        assert(zizhan_sleep_effective_lid_closed(ZizhanWakeLid, 1, 0, 0) == 1);
    }

    /* K-P0-03 regression: negative Mach kern_return_t (-536870212) across 16 iterations into a 64-byte
     * stack buffer must never wrap sizeof(buf) - k or write past buf[63] under ASan/UBSan. */
    {
        char buf[64] = "";
        unsigned k = 0u;
        assert(buf[0] == '\0');
        for (unsigned cpu = 2u; cpu < 18u; ++cpu) {
            if (k + 1u < (unsigned)sizeof(buf)) {
                k = zizhan_snprintf_advance(
                    k, (unsigned)sizeof(buf),
                    snprintf(buf + k, sizeof(buf) - k, " %u:%d", cpu, -536870212));
            }
            assert(k < (unsigned)sizeof(buf));
        }
        assert(k == (unsigned)(sizeof(buf) - 1u));
        assert(buf[sizeof(buf) - 1u] == '\0');
        assert(strlen(buf) == sizeof(buf) - 1u);
        assert(zizhan_snprintf_advance(10u, 64u, -1) == 10u);
        assert(zizhan_snprintf_advance(0u, 0u, 5) == 0u);
        assert(zizhan_snprintf_advance(0u, 1u, 5) == 0u);
        assert(zizhan_snprintf_advance(~0u, 64u, 10) == ~0u);
        assert(zizhan_snprintf_advance(~0u, ~0u, 10) == ~0u);
        assert(zizhan_snprintf_advance(~0u - 2u, ~0u, 10) == ~0u - 1u);
    }

    /* CRITICAL-1 safety regression: waking from <1W deep sleep with physical power button held >= 3000 ms
     * MUST swallow the wake HID/cover edge while STILL setting key_down=1 so pong_button_reset fires! */
    {
        /* Case A: Held across sleep -> wake -> >=3s continuous hold */
        int swallow = 1, last = 0, down = 0;
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 1) == 0); /* debounce poll 1 */
        assert(down == 0 && swallow == 1);
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 1) == 0); /* steady poll 2: swallowed! */
        assert(down == 1 && swallow == 1); /* key_down IS 1 -> 3000 ms pong_button_reset timer runs! */
        /* Release after short wake press: UP is also swallowed and clears swallow=0 */
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 0) == 0);
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 0) == 0);
        assert(down == 0 && swallow == 0);
        /* Subsequent awake short press dispatches normally (returns 1 on DOWN and 1 on UP) */
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 1) == 0);
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 1) == 1 && down == 1);
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 0) == 0);
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 0) == 1 && down == 0);

        /* Case B: Sub-16ms tap during wake where button is already released before keys_thread's first poll */
        swallow = 1; last = 0; down = 0;
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 0) == 0);
        assert(swallow == 0 && down == 0);
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 1) == 0);
        assert(zizhan_sleep_power_key_step(&swallow, &last, &down, 1) == 1 && down == 1);
    }

    uint32_t w[2] = {0, 0};
    zizhan_dsi_dcs_short0_words(0x28u, w);
    assert(w[0] == 0x80050028u && w[1] == 0u);
    zizhan_dsi_dcs_short0_words(0x10u, w);
    assert(w[0] == 0x80050010u && w[1] == 0u);
    zizhan_dsi_dcs_dbv_words(0u, 1, w);
    assert(w[0] == 0xc0390003u && w[1] == 0xff000051u);
    zizhan_dsi_dcs_dbv_words(0x0133u, 1, w);
    assert(w[0] == 0xc0390003u && w[1] == 0xff330151u);

    /* 2026-12-06 Sleep/Wake hang race regression:
     * Power key or display-on arriving during the kIOMessageSystemWillSleep -> ON_STATE->SLEEP_STATE window
     * MUST cancel sleep cleanly before tasks_system_suspend(), distinguish aborted vs completed sleep in
     * kIOMessageSystemHasPoweredOn, and ignore the follow-up Dark->Full HasPoweredOn notification. */
    {
        /* Clean display-off sleep: no abort */
        assert(zizhan_sleep_should_abort(1, 0, 0, 0, 0, 0, 0, 0) == ZizhanSleepAbortNone);
        /* Display-power disabled (-1) must NOT spuriously abort */
        assert(zizhan_sleep_should_abort(1, -1, 0, 0, 0, 0, 0, 0) == ZizhanSleepAbortNone);
        /* Guard opt-out (zizhan_sleep_cancel_guard=0) disables abort */
        assert(zizhan_sleep_should_abort(0, 1, 1, 1, 1, 1, 1, 1) == ZizhanSleepAbortNone);
        /* Display turned ON (1) or transitioning (2) during WILL_SLEEP wait -> abort */
        assert(zizhan_sleep_should_abort(1, 1, 0, 0, 0, 0, 0, 0) == ZizhanSleepAbortDisplayOn);
        assert(zizhan_sleep_should_abort(1, 2, 0, 0, 0, 0, 0, 0) == ZizhanSleepAbortDisplayOn);
        assert(strcmp(zizhan_sleep_abort_name(ZizhanSleepAbortDisplayOn), "display-on") == 0);
        /* Physical power key pressed before backboardd finishes selector 12 -> abort */
        assert(zizhan_sleep_should_abort(1, 0, 1, 0, 0, 0, 0, 0) == ZizhanSleepAbortPowerKey);
        assert(strcmp(zizhan_sleep_abort_name(ZizhanSleepAbortPowerKey), "power-key") == 0);
        /* Display-wake signal latched -> abort */
        assert(zizhan_sleep_should_abort(1, 0, 0, 1, 0, 0, 0, 0) == ZizhanSleepAbortWakeSignal);
        assert(strcmp(zizhan_sleep_abort_name(ZizhanSleepAbortWakeSignal), "wake-signal") == 0);
        /* Cover clock / audio / camera / VPU becoming busy during WILL_SLEEP wait -> abort */
        assert(zizhan_sleep_should_abort(1, 0, 0, 0, 1, 0, 0, 0) == ZizhanSleepAbortCoverHold);
        assert(zizhan_sleep_should_abort(1, 0, 0, 0, 0, 1, 0, 0) == ZizhanSleepAbortAudioBusy);
        assert(zizhan_sleep_should_abort(1, 0, 0, 0, 0, 0, 1, 0) == ZizhanSleepAbortCamBusy);
        assert(zizhan_sleep_should_abort(1, 0, 0, 0, 0, 0, 0, 1) == ZizhanSleepAbortVpuBusy);
        assert(strcmp(zizhan_sleep_abort_name(ZizhanSleepAbortCamBusy), "cam-busy") == 0);
        assert(strcmp(zizhan_sleep_abort_name(99), "none") == 0);

        /* HasPoweredOn dispatch:
         * 1. Aborted sleep (was_sleeping=1, entries unchanged 1->1) -> ZizhanWakeActionAborted
         * 2. Follow-up Dark->Full HasPoweredOn (was_sleeping=0) -> ZizhanWakeActionIgnore
         * 3. Completed hardware sleep (was_sleeping=1, entries advanced 1->2) -> ZizhanWakeActionWoke */
        assert(zizhan_sleep_has_powered_on_action(1u, 1u, 1u) == ZizhanWakeActionAborted);
        assert(zizhan_sleep_has_powered_on_action(0u, 1u, 1u) == ZizhanWakeActionIgnore);
        assert(zizhan_sleep_has_powered_on_action(1u, 1u, 2u) == ZizhanWakeActionWoke);
    }

    /* DU-155: High-frequency auto-sleep churn & post-subsystem teardown cooldown guard */
    {
        /* Normal display-off sleep (no subsystem busy, wake_cooldown=0) fires at exact 4 s */
        ZizhanAutosleepGuard g = {0u, 0u, 0};
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 1u);
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 2u);
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 3u);
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 4u);

        /* Background camera teardown (cam_busy 1 -> 0) holds off 4 s settle + 4 s idle = 8 s */
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 1, 0, 4u) == 0u);
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 0u); /* settle 4->3 */
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 0u); /* settle 3->2 */
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 0u); /* settle 2->1 */
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 0u); /* settle 1->0 */
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 1u);
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 2u);

        /* Post-wake cooldown throttles tight timer-wake loops, and display-on clears cooldown */
        zizhan_autosleep_guard_on_wake(&g, 3u);
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 0u); /* rem 3->2 */
        assert(zizhan_autosleep_guard_step(&g, 0, 0, 0, 0, 0, 4u) == 0u); /* display ON clears cooldown */
        assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 1u); /* immediate normal countdown */

        /* Null pointer safety */
        zizhan_autosleep_guard_on_wake(NULL, 5u);
        assert(zizhan_autosleep_guard_step(NULL, 1, 0, 0, 0, 0, 4u) == 0u);

        /* DU-166: 100-cycle deterministic stress/fuzz across busy 1->0, cooldown & cancel-sleep */
        ZizhanAutosleepGuard fg = {0u, 0u, 0};
        for (unsigned cyc = 0u; cyc < 100u; ++cyc) {
            const int audio_b = ((cyc % 3u) == 0u) ? 1 : 0;
            const int cam_b   = ((cyc % 5u) == 0u) ? 1 : 0;
            const int vpu_b   = ((cyc % 7u) == 0u) ? 1 : 0;
            const int any_b   = (audio_b || cam_b || vpu_b) ? 1 : 0;
            const unsigned settle = (cyc % 4u) + 1u;
            /* Busy tick always holds idle counter at 0 */
            if (any_b) {
                assert(zizhan_autosleep_guard_step(&fg, 1, 0, audio_b, cam_b, vpu_b, settle) == 0u);
                /* Immediate 1->0 drop MUST hold for exactly `settle` ticks before counting */
                for (unsigned s = 0u; s < settle; ++s) {
                    assert(zizhan_autosleep_guard_step(&fg, 1, 0, 0, 0, 0, settle) == 0u);
                }
                assert(zizhan_autosleep_guard_step(&fg, 1, 0, 0, 0, 0, settle) == 1u);
            } else {
                zizhan_autosleep_guard_on_wake(&fg, 2u);
                assert(zizhan_autosleep_guard_step(&fg, 1, 0, 0, 0, 0, settle) == 0u);
                assert(zizhan_autosleep_guard_step(&fg, 1, 0, 0, 0, 0, settle) == 0u);
                assert(zizhan_autosleep_guard_step(&fg, 1, 0, 0, 0, 0, settle) == 1u);
            }
            /* Display-on reset clears all pending counters cleanly */
            assert(zizhan_autosleep_guard_step(&fg, 0, 0, 0, 0, 0, settle) == 0u);
        }

        /* DU-192: 1000-cycle formal state-machine fuzz (WILL_SLEEP / CANCEL / boardPrepare / WAKE,
         * uint32_t entry-counter wraparound, post_busy_s / cooldown saturation & clock wrap). */
        ZizhanAutosleepGuard fz = {0u, 0u, 0};
        uint32_t entries = 0xfffffff0u; /* crosses 32-bit wrap boundary during fuzz */
        uint32_t state = 0x13579bdfu;
        for (unsigned iter = 0u; iter < 1000u; ++iter) {
            state = state * 1664525u + 1013904223u;
            const int disp_off = (int)((state >> 0) & 1u);
            const int audio_b  = (int)((state >> 1) & 1u);
            const int cam_b    = (int)((state >> 2) & 1u);
            const int vpu_b    = (int)((state >> 3) & 1u);
            const int pkey     = (int)((state >> 4) & 1u);
            const int wake_sig = (int)((state >> 5) & 1u);
            const int cover_h  = (int)((state >> 6) & 1u);
            const unsigned settle = ((iter % 100u) == 99u) ? 60u : ((state >> 8) & 7u);
            unsigned idle = zizhan_autosleep_guard_step(&fz, disp_off, 0, audio_b, cam_b, vpu_b, settle);
            if (!disp_off || audio_b || cam_b || vpu_b) {
                assert(idle == 0u);
            }
            /* Model WILL_SLEEP -> abort check -> boardPrepare / WAKE transition */
            const int abort_r = zizhan_sleep_should_abort(1, disp_off ? 0 : 1, pkey, wake_sig,
                                                          cover_h, audio_b, cam_b, vpu_b);
            if (!disp_off || pkey || wake_sig || cover_h || audio_b || cam_b || vpu_b) {
                assert(abort_r != ZizhanSleepAbortNone);
                /* Cancelled sleep leaves entries unchanged -> HasPoweredOn classifies as Aborted */
                assert(zizhan_sleep_has_powered_on_action(1u, entries, entries) == ZizhanWakeActionAborted);
                assert(zizhan_sleep_has_powered_on_action(0u, entries, entries) == ZizhanWakeActionIgnore);
            } else {
                assert(abort_r == ZizhanSleepAbortNone);
                const uint32_t before = entries;
                entries = entries + 1u; /* intentional uint32_t wrap check */
                assert(zizhan_sleep_has_powered_on_action(1u, before, entries) == ZizhanWakeActionWoke);
                zizhan_autosleep_guard_on_wake(&fz, (state >> 12) & 3u);
            }
        }
        /* Extreme post_busy_s saturation & clock-wrap safety */
        ZizhanAutosleepGuard sat = {0u, 0u, 0};
        assert(zizhan_autosleep_guard_step(&sat, 1, 0, 0, 1, 0, ~0u) == 0u);
        assert(zizhan_autosleep_guard_step(&sat, 1, 0, 0, 0, 0, ~0u) == 0u);
        assert(zizhan_autosleep_guard_step(&sat, 0, 0, 0, 0, 0, ~0u) == 0u); /* display ON clears even ~0u */
        assert(zizhan_autosleep_guard_step(&sat, 1, 0, 0, 0, 0, 4u) == 1u);

        /* DU-261: 12 x 5-min (60m) virtual timeline simulation interleaving camera/VPU/Wi-Fi wakes,
         * post_busy_s=4 teardown guard, and 0053 cancel-sleep windows (0 deadlock, 0 starvation). */
        ZizhanAutosleepGuard sim = {0u, 0u, 0};
        uint32_t sim_entries = 0u;
        unsigned sim_wokes = 0u;
        unsigned sim_aborts = 0u;
        for (unsigned seg = 0u; seg < 12u; ++seg) {
            /* Phase A: Active burst (camera on even seg, VPU on odd seg) -> display turns off */
            const int cam_active = ((seg & 1u) == 0u) ? 1 : 0;
            const int vpu_active = ((seg & 1u) == 1u) ? 1 : 0;
            assert(zizhan_autosleep_guard_step(&sim, 0, 0, 0, cam_active, vpu_active, 4u) == 0u);
            /* Display off while subsystem still tearing down -> held at 0 */
            assert(zizhan_autosleep_guard_step(&sim, 1, 0, 0, cam_active, vpu_active, 4u) == 0u);
            /* Subsystem finishes -> post_busy_s=4 must hold idle=0 for exact 4 ticks */
            for (unsigned h = 0u; h < 4u; ++h) {
                assert(zizhan_autosleep_guard_step(&sim, 1, 0, 0, 0, 0, 4u) == 0u);
            }
            /* Every 3rd segment injects a 0053 power-key cancel-sleep race during WILL_SLEEP */
            if ((seg % 3u) == 0u) {
                assert(zizhan_sleep_should_abort(1, 0, 1, 0, 0, 0, 0, 0) == ZizhanSleepAbortPowerKey);
                assert(zizhan_sleep_has_powered_on_action(1u, sim_entries, sim_entries) == ZizhanWakeActionAborted);
                ++sim_aborts;
                /* Screen turns ON briefly then OFF again */
                assert(zizhan_autosleep_guard_step(&sim, 0, 0, 0, 0, 0, 4u) == 0u);
            }
            /* Idle countdown reaches 4 s without starvation */
            unsigned idle_t = 0u;
            for (unsigned tick = 0u; tick < 4u; ++tick) {
                idle_t = zizhan_autosleep_guard_step(&sim, 1, 0, 0, 0, 0, 4u);
            }
            assert(idle_t == 4u);
            assert(zizhan_sleep_should_abort(1, 0, 0, 0, 0, 0, 0, 0) == ZizhanSleepAbortNone);
            const uint32_t prev = sim_entries++;
            assert(zizhan_sleep_has_powered_on_action(1u, prev, sim_entries) == ZizhanWakeActionWoke);
            assert(zizhan_sleep_has_powered_on_action(0u, sim_entries, sim_entries) == ZizhanWakeActionIgnore);
            zizhan_autosleep_guard_on_wake(&sim, 2u);
            ++sim_wokes;
        }
        assert(sim_wokes == 12u && sim_aborts == 4u && sim_entries == 12u);
    }

    /* DU-444: 24-hour virtual standby (96 x 15 min periodic RTC wakes, zero drift/overflow/starvation) */
    {
        ZizhanAutosleepGuard g = {0};
        uint32_t entries = 0u;
        for (unsigned w = 0u; w < 96u; ++w) {
            /* Brief 3 s background Wi-Fi/NTP check on wake, then idle 4 s back to deep sleep */
            zizhan_autosleep_guard_on_wake(&g, 2u);
            for (unsigned b = 0u; b < 3u; ++b) {
                assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 1, 0, 4u) == 0u);
            }
            /* 4 s post_busy_s guard holds idle_t at 0, then 4 idle ticks reach idle_t == 4 */
            for (unsigned c = 0u; c < 4u; ++c) {
                assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 0u);
            }
            unsigned idle_t = 0u;
            for (unsigned t = 0u; t < 4u; ++t) {
                idle_t = zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u);
            }
            assert(idle_t == 4u);
            assert(zizhan_sleep_should_abort(1, 0, 0, 0, 0, 0, 0, 0) == ZizhanSleepAbortNone);
            const uint32_t prev = entries++;
            assert(zizhan_sleep_has_powered_on_action(1u, prev, entries) == ZizhanWakeActionWoke);
        }
        assert(entries == 96u);
    }
}

static void test_rpmh_deferred_sleep(void)
{
    /* NULL safety */
    ZizhanRpmhSleepActions a = zizhan_rpmh_sleep_prepare(NULL, 1, 1);
    assert(!a.raise_cx && !a.raise_bus && !a.lower_bus && !a.lower_cx && !a.bump_wake_gen);
    a = zizhan_rpmh_sleep_commit(NULL, 3u, 32u);
    assert(!a.lower_bus && !a.lower_cx);
    a = zizhan_rpmh_sleep_early(NULL, 3u, 32u);
    assert(!a.lower_bus && !a.lower_cx);
    a = zizhan_rpmh_sleep_wake(NULL, 1, 1);
    assert(!a.raise_cx && !a.raise_bus && !a.bump_wake_gen);

    /* Case 1: Display-off lowered buses -> WILL_SLEEP boosts back for disk_sync_callout ->
     * sleepKernel() commits deep-sleep floor -> wake restores CX + bus. */
    ZizhanRpmhSleepState s = {0, 0, 0, 0};
    a = zizhan_rpmh_sleep_prepare(&s, 1, 0);
    assert(a.raise_cx == 0 && a.raise_bus == 1 && a.lower_bus == 0 && a.lower_cx == 0);
    assert(s.sleep_active == 1 && s.floor_pending == 1 && s.bus_low == 0 && s.cx_low == 0);

    /* Double prepare is idempotent. */
    a = zizhan_rpmh_sleep_prepare(&s, 1, 1);
    assert(!a.raise_cx && !a.raise_bus && !a.lower_bus && !a.lower_cx);

    /* Commit right before IOCPUSleepKernel drops bus & CX. */
    a = zizhan_rpmh_sleep_commit(&s, 3u, 32u);
    assert(a.lower_bus == 1 && a.lower_cx == 1 && !a.raise_cx && !a.raise_bus);
    assert(s.sleep_active == 1 && s.floor_pending == 0 && s.bus_low == 1 && s.cx_low == 1);

    /* Double commit is idempotent. */
    a = zizhan_rpmh_sleep_commit(&s, 3u, 32u);
    assert(!a.lower_bus && !a.lower_cx);

    /* Wake restores CX + bus and bumps wake_gen. */
    a = zizhan_rpmh_sleep_wake(&s, 1, 1);
    assert(a.raise_cx == 1 && a.raise_bus == 1 && a.bump_wake_gen == 1);
    assert(s.sleep_active == 0 && s.floor_pending == 0 && s.bus_low == 0 && s.cx_low == 0);

    /* Double wake is a clean no-op. */
    a = zizhan_rpmh_sleep_wake(&s, 0, 0);
    assert(!a.raise_cx && !a.raise_bus && !a.bump_wake_gen);

    /* Case 2: Display-off lowered BOTH bus and CX (gTarget > 0) -> prepare raises both. */
    memset(&s, 0, sizeof(s));
    a = zizhan_rpmh_sleep_prepare(&s, 1, 1);
    assert(a.raise_cx == 1 && a.raise_bus == 1 && s.floor_pending == 1);
    /* Sleep aborted before sleepKernel() -> wake clears active with 0 redundant RPMh writes. */
    a = zizhan_rpmh_sleep_wake(&s, 0, 0);
    assert(a.raise_cx == 0 && a.raise_bus == 0 && a.bump_wake_gen == 1);
    assert(s.sleep_active == 0 && s.floor_pending == 0);
    /* Stale commit after abort is ignored. */
    a = zizhan_rpmh_sleep_commit(&s, 3u, 32u);
    assert(!a.lower_bus && !a.lower_cx);

    /* Case 3: Fast sleep before display-off lowered bus -> prepare does 0 writes, commit lowers. */
    memset(&s, 0, sizeof(s));
    a = zizhan_rpmh_sleep_prepare(&s, 0, 0);
    assert(a.raise_cx == 0 && a.raise_bus == 0 && s.floor_pending == 1);
    a = zizhan_rpmh_sleep_commit(&s, 0u, 32u);
    assert(a.lower_bus == 0 && a.lower_cx == 1);
    a = zizhan_rpmh_sleep_wake(&s, 0, 1);
    assert(a.raise_cx == 1 && a.raise_bus == 0 && a.bump_wake_gen == 1);

    /* Case 4: Legacy zizhan_sleep_rpmh_early=1 path. */
    memset(&s, 0, sizeof(s));
    a = zizhan_rpmh_sleep_early(&s, 3u, 32u);
    assert(a.lower_bus == 1 && a.lower_cx == 1 && s.sleep_active == 1 && s.floor_pending == 0);
    a = zizhan_rpmh_sleep_commit(&s, 3u, 32u);
    assert(a.lower_bus == 0 && a.lower_cx == 0);
    a = zizhan_rpmh_sleep_wake(&s, 1, 1);
    assert(a.raise_cx == 1 && a.raise_bus == 1 && a.bump_wake_gen == 1);

    /* Case 5: 1000-step deterministic fuzz preserving hardware bus/CX invariants. */
    uint32_t rng = 0x616u;
    int hw_bus_low = 0, hw_cx_low = 0;
    memset(&s, 0, sizeof(s));
    for (unsigned step = 0u; step < 1000u; ++step) {
        rng = rng * 1664525u + 1013904223u;
        const unsigned op = (rng >> 16) % 5u;
        if (op == 0u && !s.sleep_active) {
            /* Display-off standby lowers bus/CX. */
            hw_bus_low = (rng & 1u) ? 1 : 0;
            hw_cx_low = (rng & 2u) ? 1 : 0;
        } else if (op == 1u) {
            a = zizhan_rpmh_sleep_prepare(&s, hw_bus_low, hw_cx_low);
            if (a.raise_cx) { hw_cx_low = 0; }
            if (a.raise_bus) { hw_bus_low = 0; }
            /* Whenever floor_pending is set (disk_sync_callout window), hardware MUST be high! */
            if (s.floor_pending) {
                assert(hw_bus_low == 0 && hw_cx_low == 0);
            }
        } else if (op == 2u) {
            a = zizhan_rpmh_sleep_commit(&s, 3u, 32u);
            if (a.lower_bus) { hw_bus_low = 1; }
            if (a.lower_cx) { hw_cx_low = 1; }
        } else if (op == 3u) {
            a = zizhan_rpmh_sleep_wake(&s, hw_bus_low, hw_cx_low);
            if (a.raise_cx) { hw_cx_low = 0; }
            if (a.raise_bus) { hw_bus_low = 0; }
            if (a.bump_wake_gen) {
                assert(hw_bus_low == 0 && hw_cx_low == 0 && s.sleep_active == 0 && s.floor_pending == 0);
            }
        } else {
            a = zizhan_rpmh_sleep_early(&s, 3u, 32u);
            if (a.lower_bus) { hw_bus_low = 1; }
            if (a.lower_cx) { hw_cx_low = 1; }
        }
    }
}

static void test_dhcp_autosleep_hold(void)
{
    uint32_t held = 0u;
    ZizhanAutosleepGuard g = {0u, 0u, 0};

    /* 1. Display on -> never holds, counter stays 0 */
    assert(zizhan_dhcp_sleep_hold_step(&held, 0, 1, 45u) == 0);
    assert(held == 0u);

    /* 2. Display off + active DHCP handshake -> holds auto-sleep up to completion */
    for (uint32_t s = 1u; s <= 10u; ++s) {
        int hold = zizhan_dhcp_sleep_hold_step(&held, 1, 1, 45u);
        assert(hold == 1 && held == s);
        assert(zizhan_autosleep_guard_step(&g, 1, hold, 0, 0, 0, 4u) == 0u);
    }

    /* 3. DHCP ACK arrives (dhcp_busy -> 0) -> resets counter and resumes normal 4 s auto-sleep */
    assert(zizhan_dhcp_sleep_hold_step(&held, 1, 0, 45u) == 0);
    assert(held == 0u);
    assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 1u);
    assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 2u);
    assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 3u);
    assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 4u);

    /* 4. Unreachable DHCP server -> hard-capped at 45 s so deep sleep is never blocked forever */
    held = 0u;
    g.off_seconds = 0u;
    for (uint32_t s = 1u; s <= 45u; ++s) {
        assert(zizhan_dhcp_sleep_hold_step(&held, 1, 1, 45u) == 1);
    }
    assert(held == 45u);
    assert(zizhan_dhcp_sleep_hold_step(&held, 1, 1, 45u) == 0);
    assert(zizhan_autosleep_guard_step(&g, 1, 0, 0, 0, 0, 4u) == 1u);

    /* 5. Post-DHCP settle (12 s) holds auto-sleep so wifi-service18 finishes applying route/DNS */
    uint32_t d_held = 0u, post_rem = 0u, grace_rem = 0u;
    assert(zizhan_boot_network_sleep_hold_step(&d_held, &post_rem, &grace_rem, 1, 1, 45u, 12u) == 1);
    assert(d_held == 1u && post_rem == 12u);
    for (uint32_t s = 0u; s < 12u; ++s) {
        assert(zizhan_boot_network_sleep_hold_step(&d_held, &post_rem, &grace_rem, 1, 0, 45u, 12u) == 1);
    }
    assert(post_rem == 0u);
    assert(zizhan_boot_network_sleep_hold_step(&d_held, &post_rem, &grace_rem, 1, 0, 45u, 12u) == 0);

    /* 6. Boot grace (debugd=1 -> 90 s; production main -> 0 s) counts down once and expires */
    d_held = 0u; post_rem = 0u; grace_rem = 5u;
    assert(zizhan_boot_network_sleep_hold_step(&d_held, &post_rem, &grace_rem, 0, 0, 45u, 12u) == 0);
    assert(grace_rem == 4u);
    for (uint32_t s = 0u; s < 4u; ++s) {
        assert(zizhan_boot_network_sleep_hold_step(&d_held, &post_rem, &grace_rem, 1, 0, 45u, 12u) == 1);
    }
    assert(grace_rem == 0u);
    assert(zizhan_boot_network_sleep_hold_step(&d_held, &post_rem, &grace_rem, 1, 0, 45u, 12u) == 0);

    /* Phase 61: Continuous CNTVCT_EL0 / CNTFRQ_EL0 wall clock advances across frozen mach_absolute_time() */
    uint64_t sec0 = 0ull, sec1 = 0ull;
    const uint64_t freq = 19200000ull;
    assert(zizhan_rtc_continuous_sec(0ull, 0ull, &sec0) == 0);
    assert(zizhan_rtc_continuous_sec(100ull * freq, freq, &sec0) == 1 && sec0 == 100ull);
    assert(zizhan_rtc_continuous_sec((100ull + 3600ull) * freq, freq, &sec1) == 1 && (sec1 - sec0) == 3600ull);
}

int main(void)
{
    test_armcpu_sleep();
    test_zizhan_sleep_plan();
    test_rpmh_deferred_sleep();
    test_dhcp_autosleep_hold();
    puts("PASS zizhan-sleep");
    return 0;
}
