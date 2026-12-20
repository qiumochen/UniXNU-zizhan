/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure C decision, TLMM pin mask, watchdog/autoreset guard, and coulomb-counter power math for SM8475 zizhan
 * platform sleep (POWER-02). Host-tested with ASan/UBSan by tools/zizhan/tests/zizhan-sleep.c. */
#ifndef ZIZHAN_SLEEP_PLAN_H
#define ZIZHAN_SLEEP_PLAN_H
#include <stdint.h>

/* SM8475 cape-pinctrl (audio-dma-live-dt-v1.dts): 210 GPIOs (0..209), TLMM summary SPI 208 (INTID 240),
 * qcom,gpios-reserved = <0x1c..0x1f, 0x24..0x27> (28..31 and 36..39), Hall lid sensor = GPIO 62 (active low). */
#define ZIZHAN_SLEEP_GPIO_COUNT 210u
#define ZIZHAN_SLEEP_LID_GPIO 62u
#define ZIZHAN_SLEEP_LID_INTID (32u + 208u)

#define ZIZHAN_SLEEP_INTR_ENABLE 1u
#define ZIZHAN_SLEEP_INTR_POLARITY (1u << 1)
#define ZIZHAN_SLEEP_INTR_DETECTION (3u << 2)
#define ZIZHAN_SLEEP_INTR_TARGET(cfg) (((cfg) >> 5) & 7u)
#define ZIZHAN_SLEEP_TARGET_AP 3u

enum zizhan_wake_source {
    ZizhanWakeNone = 0,
    ZizhanWakeLid = 1,
    ZizhanWakePower = 2,
    ZizhanWakeDeadline = 3
};

static inline int zizhan_sleep_pin_usable(uint32_t gpio)
{
    if (gpio >= ZIZHAN_SLEEP_GPIO_COUNT) { return 0; }
    if (gpio >= 28u && gpio <= 31u) { return 0; }
    if (gpio >= 36u && gpio <= 39u) { return 0; }
    return 1;
}

static inline void zizhan_sleep_tlmm_keep(const uint32_t cfg[ZIZHAN_SLEEP_GPIO_COUNT],
                                          uint32_t out[ZIZHAN_SLEEP_GPIO_COUNT])
{
    if (!cfg || !out) {
        return;
    }
    for (uint32_t i = 0; i < ZIZHAN_SLEEP_GPIO_COUNT; ++i) {
        if (!zizhan_sleep_pin_usable(i)) {
            out[i] = 0u;
            continue;
        }
        const int other_ap = (i != ZIZHAN_SLEEP_LID_GPIO) && (ZIZHAN_SLEEP_INTR_TARGET(cfg[i]) == ZIZHAN_SLEEP_TARGET_AP);
        out[i] = other_ap ? (cfg[i] & ~ZIZHAN_SLEEP_INTR_ENABLE) : cfg[i];
    }
}

/* Program GPIO 62 (active-low Hall lid: 0 = closed, 1 = open) to level-trigger on the opposite state
 * routed to AP (target 3) so EITHER unfolding from closed OR folding from open raises INTID 240. */
static inline uint32_t zizhan_sleep_lid_cfg(uint32_t cfg, int closed_at_sleep)
{
    uint32_t base = cfg & ~(ZIZHAN_SLEEP_INTR_DETECTION | ZIZHAN_SLEEP_INTR_POLARITY | (7u << 5));
    base |= (ZIZHAN_SLEEP_TARGET_AP << 5) | ZIZHAN_SLEEP_INTR_ENABLE;
    if (closed_at_sleep) {
        base |= ZIZHAN_SLEEP_INTR_POLARITY; /* level high = lid opened */
    }
    return base;
}

static inline int zizhan_sleep_lid_closed(uint32_t lid_io)
{
    return (lid_io & 1u) == 0u ? 1 : 0;
}

static inline int zizhan_sleep_lid_changed(uint32_t lid_io, int closed_at_sleep)
{
    return zizhan_sleep_lid_closed(lid_io) != (closed_at_sleep ? 1 : 0);
}

/* Gunyah watchdog is armed for 60 s; ping every 10 s (every 100 ticks at 100 ms/tick), and wake 8 s before
 * pong_autoreset deadline so the pinger thread flushes UFS klog cleanly before warm reset. */
static inline int zizhan_sleep_tick_plan(uint32_t tick_index, uint32_t tick_ms,
                                         int deadline_due_soon, int power_pressed, int lid_changed,
                                         int *do_wdt_ping)
{
    const uint32_t ticks_per_10s = (tick_ms && tick_ms <= 10000u) ? (10000u / tick_ms) : 1u;
    if (do_wdt_ping) {
        *do_wdt_ping = (ticks_per_10s > 0u && (tick_index % ticks_per_10s) == 0u) ? 1 : 0;
    }
    if (deadline_due_soon) { return ZizhanWakeDeadline; }
    if (power_pressed) { return ZizhanWakePower; }
    if (lid_changed) { return ZizhanWakeLid; }
    return ZizhanWakeNone;
}

static inline const char *zizhan_sleep_wake_name(uint32_t armcpu_reason, int board_source)
{
    if (board_source == ZizhanWakePower) { return "power-key"; }
    if (board_source == ZizhanWakeLid) { return "hall-lid"; }
    if (board_source == ZizhanWakeDeadline) { return "autoreset-guard"; }
    if (armcpu_reason == 2u) { return "timer"; }
    if (armcpu_reason == 3u) { return "storm"; }
    return "none";
}

typedef struct {
    int valid;
    int32_t delta_uah;     /* positive = net discharge (q0_uah - q1_uah) */
    int32_t avg_ma;        /* negative = discharge, matching PongBattery convention */
    int32_t avg_mw;        /* positive = discharge power in mW */
} ZizhanSleepPowerSummary;

static inline ZizhanSleepPowerSummary zizhan_sleep_avg_power(int32_t q0_uah, int32_t q1_uah,
                                                             int32_t v0_mv, int32_t v1_mv,
                                                             uint64_t elapsed_ms)
{
    ZizhanSleepPowerSummary out = {0, 0, 0, 0};
    if (q0_uah <= 0 || q1_uah <= 0 || v0_mv < 2500 || v1_mv < 2500 ||
        elapsed_ms < 5000ull || elapsed_ms > (uint64_t)INT64_MAX) {
        return out;
    }
    const int64_t dq = (int64_t)q0_uah - (int64_t)q1_uah; /* uAh discharged */
    if (dq < -500000ll || dq > 500000ll) {
        return out;
    }
    /* uAh * 3600 s/h / (ms / 1000) = uAh * 3600000 / ms -> uA; divide by 1000 -> mA: uAh * 3600 / ms */
    const int64_t discharge_ma = (dq * 3600ll) / (int64_t)elapsed_ms;
    const int64_t avg_mv = ((int64_t)v0_mv + (int64_t)v1_mv) / 2ll;
    const int64_t mw64 = (discharge_ma * avg_mv) / 1000ll;
    if (mw64 < INT32_MIN || mw64 > INT32_MAX) {
        return out;
    }
    out.valid = 1;
    out.delta_uah = (int32_t)dq;
    out.avg_ma = (int32_t)(-discharge_ma);
    out.avg_mw = (int32_t)mw64;
    return out;
}

static inline int zizhan_autosleep_due(int display_off, int sleep_in_progress, int hold_legacy,
                                       int audio_busy, int cam_busy, int deadline_soon,
                                       uint32_t off_seconds, uint32_t autosleep_s)
{
    if (!autosleep_s || !display_off || sleep_in_progress || hold_legacy || audio_busy || cam_busy || deadline_soon) {
        return 0;
    }
    return off_seconds >= autosleep_s ? 1 : 0;
}

static inline int zizhan_autosleep_due_vpu(int display_off, int sleep_in_progress, int hold_legacy,
                                           int audio_busy, int cam_busy, int vpu_busy, int deadline_soon,
                                           uint32_t off_seconds, uint32_t autosleep_s)
{
    if (vpu_busy) {
        return 0;
    }
    return zizhan_autosleep_due(display_off, sleep_in_progress, hold_legacy,
                                audio_busy, cam_busy, deadline_soon, off_seconds, autosleep_s);
}

/* [Gate B 6.0] Reset idle display-off countdown while audio, camera, or VPU hardware is active so
 * autosleep_s measures genuine post-activity idle time rather than firing 0 ms after PM_OFF. */
static inline uint32_t zizhan_autosleep_step_idle_seconds(int display_off, int cover_hold,
                                                          int audio_busy, int cam_busy,
                                                          int vpu_busy, uint32_t prev_off_seconds)
{
    if (!display_off || cover_hold || audio_busy || cam_busy || vpu_busy) {
        return 0u;
    }
    return (prev_off_seconds < 0xffffffffu) ? (prev_off_seconds + 1u) : 0xffffffffu;
}

/* OUTER-05: Hold auto-sleep while the folded outer lock-screen clock is actively shown during its
 * bounded viewing window (unless an unattended sleep cycle/AB benchmark is running). Once the user
 * short-presses power to blank the outer panel or the 12s clock window expires, auto-sleep proceeds. */
static inline int zizhan_cover_autosleep_blocked(int lid_closed, int outer_clock_awake, int unattended_test)
{
    if (unattended_test || !lid_closed) {
        return 0;
    }
    return outer_clock_awake ? 1 : 0;
}

static inline int zizhan_sleep_wake_cover_clock(int wake_source, int lid_closed_now)
{
    return (wake_source == ZizhanWakePower && lid_closed_now) ? 1 : 0;
}

/* Thread-context effective lid-closed state:
 * - If waking on Hall GPIO62 (ZizhanWakeLid) and GPIO62 is physically open (!gpio62_closed), return 0
 *   immediately so unfold-wake is not suppressed by a pre-debounce outer_lid_closed / SLPI state.
 * - Otherwise combine raw GPIO62, latched outer fold state, and SLPI hinge angle so bare-phone folding
 *   without a magnetic case preserves K-P1-05 (userWake=0) and the 12 s cover clock hold window. */
static inline int zizhan_sleep_effective_lid_closed(int wake_source, int gpio62_closed,
                                                    int outer_lid_closed, int slpi_hinge_closed)
{
    if (wake_source == ZizhanWakeLid && !gpio62_closed) {
        return 0;
    }
    return (gpio62_closed || outer_lid_closed != 0 || slpi_hinge_closed == 1) ? 1 : 0;
}

/* Decide whether pmNotify(kIOMessageSystemWillPowerOn) should claim a user-active wake
 * on IOPMrootDomain. While folded (lid_closed_now != 0), NEVER claim user_active=1:
 * zizhan_outer_wake_to_clock() lights only the outer DSI1 cover clock, whereas user_active=1
 * would make IODisplayWrangler power ON the inner 8.02" DSI0 OLED inside the closed hinge! */
static inline int zizhan_sleep_claim_user_wake(int wake_source, uint32_t last_reason,
                                               int lid_closed_now, int wake_light_display)
{
    if (lid_closed_now) {
        return 0;
    }
    if (wake_source == ZizhanWakePower || wake_source == ZizhanWakeLid) {
        return 1;
    }
    if (last_reason == 2u && wake_light_display) {
        return 1;
    }
    return 0;
}

/* Phase 58: Decide whether kIOMessageSystemHasPoweredOn (after tasks_system_resume unfreezes
 * backboardd/SpringBoard) should spawn lightDisplayAfterWake():
 * - Unfolded (!lid_closed_now): light on power-key, hall-lid unfold, or non-benchmark timer wake.
 * - Folded (lid_closed_now != 0): ONLY light logically (inner DSI0 already cover-muted!) when an
 *   active outer desktop view (outer_active_view >= 2, e.g. O-2/O-3 native wake) woke via power key.
 *   Legacy Cover Clock (outer_active_view == 1) and blanked cover (0) keep display OFF (0). */
static inline int zizhan_sleep_should_light_display(int lid_closed_now,
                                                    uint32_t outer_active_view,
                                                    int wake_source,
                                                    uint32_t last_reason,
                                                    int wake_light_display,
                                                    int unattended_test)
{
    if (!lid_closed_now) {
        if (wake_source == ZizhanWakePower || wake_source == ZizhanWakeLid) {
            return 1;
        }
        if (last_reason == 2u && wake_light_display && !unattended_test) {
            return 1;
        }
        return 0;
    }
    if (outer_active_view >= 2u && wake_source == ZizhanWakePower) {
        return 1;
    }
    return 0;
}

/* Safe bounded cursor advance for repeated snprintf(buf + k, cap - k, ...) loops.
 * Prevents size_t underflow (cap - k -> ~0ULL) when snprintf truncates and returns n >= cap - k. */
static inline unsigned zizhan_snprintf_advance(unsigned k, unsigned cap, int n)
{
    if (cap <= 1u || k >= cap - 1u || n <= 0) {
        return k;
    }
    const unsigned rem = cap - 1u - k;
    return k + ((unsigned)n < rem ? (unsigned)n : rem);
}

/* Pure-C model of patch 0048's post-sleep power-key swallow filter in bsd/dev/pong_buttons.c:
 * Ensures waking via power key suppresses HID/cover-toggle edges on that press+release while STILL
 * updating *key_down_io from raw physical pdown so holding >= 3000 ms always triggers warm reset!
 * Returns 1 when the debounced edge should be dispatched to HID/cover-hook, 0 when swallowed/unchanged. */
static inline int zizhan_sleep_power_key_step(int *swallow_io, int *key_last_io, int *key_down_io, int pdown)
{
    if (!swallow_io || !key_last_io || !key_down_io) {
        return 0;
    }
    const int d = pdown ? 1 : 0;
    if (!d && !(*key_down_io) && *swallow_io) {
        *swallow_io = 0;
    }
    const int steady = (*key_last_io == d) ? 1 : 0;
    *key_last_io = d;
    if (!steady || *key_down_io == d) {
        return 0;
    }
    *key_down_io = d;
    if (*swallow_io) {
        if (!d) {
            *swallow_io = 0;
        }
        return 0;
    }
    return 1;
}

/* POWER-08 & OUTER-05: Outer L18 secondary 6.56" AMOLED (DSI1 0xae96000 + INTF_2 0xae37000) power policy.
 * When outer_power_enabled is 0 or a diagnostic outer probe is active, keep UEFI's always-on state (1).
 * Otherwise, power the outer panel ON only when folded (lid_closed != 0), cover_visible != 0 (clock or
 * desktop active; 0 means user blanked cover via power key or clock timed out), and not in system sleep. */
static inline int zizhan_outer_panel_wanted_view(int outer_power_enabled, int lid_closed,
                                                 int cover_visible, int system_asleep, int probe_active)
{
    if (!outer_power_enabled || probe_active) {
        return 1;
    }
    if (system_asleep || !lid_closed || !cover_visible) {
        return 0;
    }
    return 1;
}

static inline int zizhan_outer_panel_wanted(int outer_power_enabled, int lid_closed,
                                            int system_asleep, int probe_active)
{
    return zizhan_outer_panel_wanted_view(outer_power_enabled, lid_closed, 1, system_asleep, probe_active);
}

/* Encode a 1-byte DCS short write (0x05) into an even pair of Qualcomm DSI FIFO words. */
static inline void zizhan_dsi_dcs_short0_words(uint8_t dcs_cmd, uint32_t out_words[2])
{
    if (!out_words) {
        return;
    }
    out_words[0] = (1u << 31) | (0x05u << 16) | (uint32_t)dcs_cmd;
    out_words[1] = 0u;
}

/* Encode a 12-bit swapped-DBV DCS brightness write (0x51, big-endian payload on L18 prim/sec panels)
 * matching PongBacklight.cpp's verified 0xc0390003u / 0xff000051u | (wire << 8) format. */
static inline void zizhan_dsi_dcs_dbv_words(uint32_t dbv_12bit, int swapped_dbv, uint32_t out_words[2])
{
    if (!out_words) {
        return;
    }
    const uint32_t clamped = dbv_12bit > 0x0fffu ? 0x0fffu : dbv_12bit;
    const uint32_t wire = swapped_dbv ? (((clamped & 0xffu) << 8) | ((clamped >> 8) & 0xffu)) : clamped;
    out_words[0] = 0xc0390003u;
    out_words[1] = 0xff000051u | (wire << 8);
}

/* Sleep-entry cancellation guard (2026-12-06 Sleep/Wake hang fix):
 * Auto-sleep requests kIOPMSleepNow 4 s after display-off, after which IOPMrootDomain waits on user-space
 * clients (powerd, SpringBoard, locationd) for 2..10+ s before entering ON_STATE->SLEEP_STATE. If the user
 * presses power or wakes the display during that window, continuing into SLEEP_STATE suspends user tasks
 * (tasks_system_suspend) over an active UI/camera/GPU session and panics after 35 s (Sleep/Wake hang).
 * Cancel cleanly in IOPMrootDomain::askChangeDownDone() and distinguish aborted vs completed sleep in
 * kIOMessageSystemHasPoweredOn. */
enum zizhan_sleep_abort_reason {
    ZizhanSleepAbortNone = 0,
    ZizhanSleepAbortDisplayOn = 1,
    ZizhanSleepAbortPowerKey = 2,
    ZizhanSleepAbortWakeSignal = 3,
    ZizhanSleepAbortCoverHold = 4,
    ZizhanSleepAbortAudioBusy = 5,
    ZizhanSleepAbortCamBusy = 6,
    ZizhanSleepAbortVpuBusy = 7
};

enum zizhan_wake_action {
    ZizhanWakeActionIgnore = 0,
    ZizhanWakeActionAborted = 1,
    ZizhanWakeActionWoke = 2
};

static inline const char *zizhan_sleep_abort_name(int reason)
{
    switch (reason) {
    case ZizhanSleepAbortDisplayOn: return "display-on";
    case ZizhanSleepAbortPowerKey: return "power-key";
    case ZizhanSleepAbortWakeSignal: return "wake-signal";
    case ZizhanSleepAbortCoverHold: return "cover-hold";
    case ZizhanSleepAbortAudioBusy: return "audio-busy";
    case ZizhanSleepAbortCamBusy: return "cam-busy";
    case ZizhanSleepAbortVpuBusy: return "vpu-busy";
    default: return "none";
    }
}

static inline int zizhan_sleep_should_abort(int guard_enabled, int disp_state,
                                            int power_seq_changed, int wake_signal,
                                            int cover_hold, int audio_busy,
                                            int cam_busy, int vpu_busy)
{
    if (!guard_enabled) {
        return ZizhanSleepAbortNone;
    }
    if (disp_state > 0) {
        return ZizhanSleepAbortDisplayOn;
    }
    if (power_seq_changed) {
        return ZizhanSleepAbortPowerKey;
    }
    if (wake_signal) {
        return ZizhanSleepAbortWakeSignal;
    }
    if (cover_hold) {
        return ZizhanSleepAbortCoverHold;
    }
    if (audio_busy) {
        return ZizhanSleepAbortAudioBusy;
    }
    if (cam_busy) {
        return ZizhanSleepAbortCamBusy;
    }
    if (vpu_busy) {
        return ZizhanSleepAbortVpuBusy;
    }
    return ZizhanSleepAbortNone;
}

static inline int zizhan_sleep_has_powered_on_action(uint32_t was_sleeping,
                                                     uint32_t entries_at_will_sleep,
                                                     uint32_t entries_now)
{
    if (!was_sleeping) {
        return ZizhanWakeActionIgnore;
    }
    if (entries_now == entries_at_will_sleep) {
        return ZizhanWakeActionAborted;
    }
    return ZizhanWakeActionWoke;
}

/* DU-155: Guard against high-frequency auto-sleep churn colliding with background camera/VPU/audio
 * teardown (observed on DU-80 R7 after 52 back-to-back 15 s timer wakes + camera/stop -> 30 s
 * IOPMrootDomain hang). Normal display-off sleep (no subsystem activity, wake_cooldown_s=0) stays
 * at the exact existing autosleep_s (4 s) for <1 W deep sleep; after a subsystem busy 1 -> 0 edge,
 * hold off auto-sleep for post_busy_settle_s extra seconds before counting autosleep_s. */
typedef struct {
    uint32_t off_seconds;
    uint32_t cooldown_rem_s;
    int prev_subsys_busy;
} ZizhanAutosleepGuard;

static inline void zizhan_autosleep_guard_on_wake(ZizhanAutosleepGuard *g, uint32_t wake_cooldown_s)
{
    if (!g) {
        return;
    }
    g->off_seconds = 0u;
    if (wake_cooldown_s > g->cooldown_rem_s) {
        g->cooldown_rem_s = wake_cooldown_s;
    }
}

static inline uint32_t zizhan_autosleep_guard_step(ZizhanAutosleepGuard *g, int display_off,
                                                   int cover_hold, int audio_busy,
                                                   int cam_busy, int vpu_busy,
                                                   uint32_t post_busy_settle_s)
{
    if (!g) {
        return 0u;
    }
    const int busy_now = (audio_busy || cam_busy || vpu_busy) ? 1 : 0;
    if (busy_now) {
        g->prev_subsys_busy = 1;
        g->off_seconds = 0u;
        return 0u;
    }
    if (g->prev_subsys_busy) {
        g->prev_subsys_busy = 0;
        if (post_busy_settle_s > g->cooldown_rem_s) {
            g->cooldown_rem_s = post_busy_settle_s;
        }
    }
    if (!display_off || cover_hold) {
        g->off_seconds = 0u;
        if (!display_off) {
            g->cooldown_rem_s = 0u;
        }
        return 0u;
    }
    if (g->cooldown_rem_s > 0u) {
        g->cooldown_rem_s--;
        g->off_seconds = 0u;
        return 0u;
    }
    g->off_seconds = zizhan_autosleep_step_idle_seconds(1, 0, 0, 0, 0, g->off_seconds);
    return g->off_seconds;
}

/* Defer 4 s auto-sleep while Wi-Fi is actively mid-DHCP handshake (e.g. initial boot lock-screen
 * timeout hitting right between DHCP OFFER and ACK), bounded by max_hold_s (45 s) so an offline
 * environment without a DHCP server never blocks deep sleep indefinitely. */
static inline int zizhan_dhcp_sleep_hold_step(uint32_t *held_s,
                                              int display_off,
                                              int dhcp_busy,
                                              uint32_t max_hold_s)
{
    if (!held_s) {
        return 0;
    }
    if (!display_off || !dhcp_busy) {
        *held_s = 0u;
        return 0;
    }
    if (*held_s >= max_hold_s) {
        return 0;
    }
    (*held_s)++;
    return 1;
}

/* DU-789 follow-up (verified on wave-phase49-v28-r1):
 * 1) After DHCP ACK clears dhcp_busy while display_off=1, hold auto-sleep for post_dhcp_s (12 s)
 *    so wifi-service18 finishes applying live route+DNS before WILL_SLEEP.
 * 2) When boot_grace_rem_s > 0 (e.g. zizhan_debugd=1 explicit test/dev boot, default 0 on main),
 *    count down once per second and defer auto-sleep until the initial boot grace window expires. */
static inline int zizhan_boot_network_sleep_hold_step(uint32_t *dhcp_held_s,
                                                      uint32_t *post_dhcp_rem_s,
                                                      uint32_t *boot_grace_rem_s,
                                                      int display_off,
                                                      int dhcp_busy,
                                                      uint32_t dhcp_max_s,
                                                      uint32_t post_dhcp_s)
{
    int hold = 0;
    if (boot_grace_rem_s && *boot_grace_rem_s > 0u) {
        (*boot_grace_rem_s)--;
        if (display_off) {
            hold = 1;
        }
    }
    if (!display_off) {
        if (dhcp_held_s) {
            *dhcp_held_s = 0u;
        }
        if (post_dhcp_rem_s) {
            *post_dhcp_rem_s = 0u;
        }
        return 0;
    }
    if (zizhan_dhcp_sleep_hold_step(dhcp_held_s, display_off, dhcp_busy, dhcp_max_s)) {
        if (post_dhcp_rem_s && post_dhcp_s > *post_dhcp_rem_s) {
            *post_dhcp_rem_s = post_dhcp_s;
        }
        return 1;
    }
    if (post_dhcp_rem_s && *post_dhcp_rem_s > 0u) {
        (*post_dhcp_rem_s)--;
        return 1;
    }
    return hold;
}

/* DU-616: Deferred RPMh bus & CX/MX sleep floor state machine.
 * During ON_STATE->SLEEP_STATE, IOPMrootDomain runs disk_sync_callout() (sync_internal()) under a
 * 30 s Sleep/Wake hang watchdog. Keep full DDR/SNOC bandwidth (MC0/SH0/SN2/SN7) and CX/MX voltage
 * active across disk_sync_callout by boosting in WILL_SLEEP (prepare) and dropping to the <1 W
 * deep-sleep floor in ArmDTPlatform::sleepKernel() right before IOCPUSleepKernel() (commit). */
typedef struct {
    int sleep_active;
    int floor_pending;
    int bus_low;
    int cx_low;
} ZizhanRpmhSleepState;

typedef struct {
    int raise_cx;
    int raise_bus;
    int lower_bus;
    int lower_cx;
    int bump_wake_gen;
} ZizhanRpmhSleepActions;

static inline ZizhanRpmhSleepActions zizhan_rpmh_sleep_prepare(ZizhanRpmhSleepState *s,
                                                               int has_bus_low,
                                                               int has_cx_low)
{
    ZizhanRpmhSleepActions act = {0, 0, 0, 0, 0};
    if (!s || s->sleep_active) {
        return act;
    }
    if (has_cx_low || s->cx_low) {
        act.raise_cx = 1;
    }
    if (has_bus_low || s->bus_low) {
        act.raise_bus = 1;
    }
    s->sleep_active = 1;
    s->floor_pending = 1;
    s->bus_low = 0;
    s->cx_low = 0;
    return act;
}

static inline ZizhanRpmhSleepActions zizhan_rpmh_sleep_commit(ZizhanRpmhSleepState *s,
                                                              unsigned sleep_bw_mask,
                                                              uint32_t sleep_cx)
{
    ZizhanRpmhSleepActions act = {0, 0, 0, 0, 0};
    if (!s || !s->sleep_active || !s->floor_pending) {
        return act;
    }
    s->floor_pending = 0;
    if ((sleep_bw_mask & 3u) != 0u) {
        act.lower_bus = 1;
        s->bus_low = 1;
    }
    if (sleep_cx > 0u) {
        act.lower_cx = 1;
        s->cx_low = 1;
    }
    return act;
}

static inline ZizhanRpmhSleepActions zizhan_rpmh_sleep_early(ZizhanRpmhSleepState *s,
                                                             unsigned sleep_bw_mask,
                                                             uint32_t sleep_cx)
{
    ZizhanRpmhSleepActions act = {0, 0, 0, 0, 0};
    if (!s || s->sleep_active) {
        return act;
    }
    s->sleep_active = 1;
    s->floor_pending = 0;
    if ((sleep_bw_mask & 3u) != 0u) {
        act.lower_bus = 1;
        s->bus_low = 1;
    }
    if (sleep_cx > 0u) {
        act.lower_cx = 1;
        s->cx_low = 1;
    }
    return act;
}

static inline ZizhanRpmhSleepActions zizhan_rpmh_sleep_wake(ZizhanRpmhSleepState *s,
                                                            int has_bus_low,
                                                            int has_cx_low)
{
    ZizhanRpmhSleepActions act = {0, 0, 0, 0, 0};
    if (!s || !s->sleep_active) {
        return act;
    }
    if (s->cx_low || has_cx_low) {
        act.raise_cx = 1;
    }
    if (s->bus_low || has_bus_low) {
        act.raise_bus = 1;
    }
    s->sleep_active = 0;
    s->floor_pending = 0;
    s->bus_low = 0;
    s->cx_low = 0;
    act.bump_wake_gen = 1;
    return act;
}

/* Continuous arch-timer seconds (CNTVCT_EL0 / CNTFRQ_EL0) that keep ticking across IOPMrootDomain
 * deep sleep, unlike mach_absolute_time() / clock_get_system_microtime() which pause in sleep. */
static inline int zizhan_rtc_continuous_sec(uint64_t ticks, uint64_t freq, uint64_t *out_sec)
{
    if (!out_sec || freq == 0ull) {
        return 0;
    }
    *out_sec = ticks / freq;
    return 1;
}

#endif /* ZIZHAN_SLEEP_PLAN_H */
