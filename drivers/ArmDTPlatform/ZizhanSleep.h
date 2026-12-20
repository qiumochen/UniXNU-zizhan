/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Track 1 (POWER-02): Deep screen-off platform sleep coordinator for Xiaomi MIX Fold 2 (SM8475).
 * Connects ArmCpu's platform sleep hook (armcpu_sleep_register) and IOPMrootDomain's sleep/wake
 * notifications to SM8475 wake sources (Hall lid GPIO 62 on TLMM summary INTID 240, PMK8350 PON
 * power key via SPMI observer, and CNTV wake/watchdog timer), peripheral quiesce/resume (L3/CPU
 * floor, CX/MX + NoC/DDR BCM votes, Wi-Fi 802.11 PS, ZizhanCpuOffline handoff), and fuel-gauge
 * coulomb-counter A/B battery telemetry. */
#pragma once
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOMessage.h>
#include <IOKit/pwr_mgt/RootDomain.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#include "PongBootReset.h"
#include "ZizhanCpuOffline.h"
#include "ZizhanSleepPlan.h"

struct armcpu_sleep_board {
  void (*prepare)(void);
  int (*should_wake)(uint32_t intid);
  void (*restore)(void);
  const uint32_t *wake_spis;
  uint32_t wake_spi_count;
  int (*tick)(void);
  uint32_t tick_ms;
};
struct armcpu_sleep_stats {
  uint32_t phase, entries, spurious, last_intid, last_reason, cpu_off_failures;
  uint64_t asleep_ticks;
  uint32_t masked, ticks, unarmed;
};
static_assert(sizeof(armcpu_sleep_board) == 56, "armcpu_sleep_board layout mismatch");
static_assert(sizeof(armcpu_sleep_stats) == 48, "armcpu_sleep_stats layout mismatch");

extern "C" {
int armcpu_spi_attach(uint32_t intid, bool edge, void (*handler)(void *), void *context,
                      uint32_t *readback, uint64_t *router);
void armcpu_spi_set_awake_enable(uint32_t intid, bool enable);
int armcpu_sleep_enabled(void);
void armcpu_sleep_set_wake_after(uint32_t seconds);
int armcpu_sleep_register(const struct armcpu_sleep_board *board);
extern volatile struct armcpu_sleep_stats armcpu_sleep_stats;

int zizhan_pmrd_boot_complete(void);
int zizhan_pmrd_request_sleep(void);
void zizhan_pmrd_claim_wake(const char *reason, int user_active);
void zizhan_pmrd_set_sleep_cancel_hook(int (*hook)(void)) __attribute__((weak));

int pong_buttons_ready(void);
int pong_buttons_sleep_check(void);
uint32_t pong_buttons_power_seq(void) __attribute__((weak));
void pong_touch_post(uint32_t type, uint32_t finger, uint32_t x, uint32_t y);
int zizhan_display_power_state(void);
extern volatile uint32_t pong_zc_flipped_tag __attribute__((weak));

void pong_cpu_policy_set_sleep(int asleep);
void pong_cpu_policy_enter_sleep_floor_irqoff(void);
void zizhan_standby_rpmh_sleep(int low);
void zizhan_standby_rpmh_prepare_sleep(void);
void zizhan_standby_rpmh_commit_sleep(void);
void pong_wifi_set_system_sleep(int asleep);
int pong_wifi_dhcp_handshake_busy(void);
void zizhan_mpss_set_system_sleep(int asleep);
void zizhan_outer_panel_sleep(int asleep);
void zizhan_outer_wake_to_clock(void);
int zizhan_outer_clock_awake(void);
uint32_t zizhan_outer_active_view(void) __attribute__((weak));
int zizhan_outer_lid_closed(void) __attribute__((weak));
int zizhan_slpi_hinge_closed(void) __attribute__((weak));
int pong_battery_request_refresh(int slow);
int pong_battery_gauge_snapshot(int32_t *charge_uah, int32_t *volt_mv, int32_t *curr_ma, uint32_t *cycles);
int zizhan_audio_sleep_busy(void);
int zizhan_cam_sleep_busy(void);
int zizhan_vpu_sleep_busy(void);
void zizhan_vpu_sleep_preempt(void);
void zizhan_vpu_sleep_wake(void);
int zizhan_sleep_in_progress(void);
void zizhan_sleep_on_display_wake(void);
void pong_gpu_dcvs_wake(void);
}

namespace zizhan_sleep {

constexpr uint64_t kTlmmPhys = 0x0f100000ULL;
constexpr uint32_t kGpioStride = 0x1000U;
constexpr uint32_t kIo = 0x4U, kIntrCfg = 0x8U, kIntrStatus = 0xcU;
static uint32_t gTickMs = 250U;

static IOMemoryMap *gTlmmMap;
static uintptr_t gTlmm;
static uint32_t gSavedCfg[ZIZHAN_SLEEP_GPIO_COUNT];
static uint32_t gAsleepCfg[ZIZHAN_SLEEP_GPIO_COUNT];
static const uint32_t kWakeSpis[] = {ZIZHAN_SLEEP_LID_INTID};

static volatile int gLidClosedAtSleep;
static volatile int gGpio62ClosedAtSleep;
static volatile int gWakeSource;
static volatile uint32_t gTickCount;
static volatile uint32_t gWdtPingsInSleep;
static volatile uint32_t gSleepInProgress;
static volatile uint32_t gSleepRequestArmed;
static volatile uint32_t gSubsystemsSleeping;
static volatile uint32_t gSleepAbortRequested;
static volatile uint32_t gPowerSeqAtSleepReq;
static volatile uint32_t gEntriesAtWillSleep;
static volatile int gAbortReason;
static volatile uint32_t gHoldLegacy;
static volatile uint32_t gWakeCompletedCount;
static volatile uint32_t gAbortCompletedCount;
static volatile uint64_t gSleepEntryCntv;
static volatile uint64_t gLastAsleepMs;
static uint32_t gAutoSleepS = 4;
static uint32_t gAutoSleepCooldownS = 0;
static uint32_t gAutoSleepPostBusyS = 4;
static uint32_t gBootGraceS = 0;
static uint32_t gWakeAfterS = 0;
static uint32_t gCycles = 0;
static uint32_t gRaceTestCycles = 0;
static uint32_t gStartDelayS = 15;
static uint32_t gAwakeBetweenS = 8;
static uint32_t gAbWindowS = 0;
static uint32_t gWakeLightDisplay = 1;
static uint32_t gSleepCancelGuard = 1;
static uint32_t gStayAwake = 0;

static uint32_t tlmmRead(uint32_t gpio, uint32_t off) {
  uint32_t v;
  __asm__ volatile("ldr %w0, [%1]" : "=r"(v) : "r"(gTlmm + uintptr_t(gpio) * kGpioStride + off) : "memory");
  return v;
}
static void tlmmWrite(uint32_t gpio, uint32_t off, uint32_t v) {
  __asm__ volatile("str %w0, [%1]" :: "r"(v), "r"(gTlmm + uintptr_t(gpio) * kGpioStride + off) : "memory");
}
static uint64_t cntfrq() {
  uint64_t hz = 0;
  __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));
  return hz ? hz : 19200000ULL;
}
static uint64_t cntvct() {
  uint64_t v = 0;
  __asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(v));
  return v;
}
static uint64_t wallMs(uint64_t deltaTicks) {
  const uint64_t hz = cntfrq();
  return (deltaTicks * 1000ULL) / hz;
}

static void tlmmWakeIrq(void *) {
  /* Masked immediately if it ever fires after wake before GICD_ISENABLER restore completes. */
  armcpu_spi_set_awake_enable(ZIZHAN_SLEEP_LID_INTID, false);
}

static int tlmmGpio62Closed() {
  if (!gTlmm) { return 0; }
  return zizhan_sleep_lid_closed(tlmmRead(ZIZHAN_SLEEP_LID_GPIO, kIo));
}

static int effectiveLidClosedNow() {
  const int gpioClosed = tlmmGpio62Closed();
  const int outerClosed = (zizhan_outer_lid_closed && zizhan_outer_lid_closed() != 0) ? 1 : 0;
  const int slpiClosed = (zizhan_slpi_hinge_closed && zizhan_slpi_hinge_closed() == 1) ? 1 : 0;
  return zizhan_sleep_effective_lid_closed(gWakeSource, gpioClosed, outerClosed, slpiClosed);
}

static void boardPrepare() {
  gWakeSource = ZizhanWakeNone;
  gTickCount = 0;
  /* Drop CPU/L3 to sleep floor here (after disk_sync_callout + tasks_system_suspend complete)
   * so heavy APFS dirty-page flushes never hit IOPMrootDomain's 30 s sleep watchdog at 300 MHz. */
  pong_cpu_policy_enter_sleep_floor_irqoff();
  if (!gTlmm) { return; }
  for (uint32_t i = 0; i < ZIZHAN_SLEEP_GPIO_COUNT; ++i) {
    gSavedCfg[i] = zizhan_sleep_pin_usable(i) ? tlmmRead(i, kIntrCfg) : 0u;
  }
  zizhan_sleep_tlmm_keep(gSavedCfg, gAsleepCfg);
  const int closed = gGpio62ClosedAtSleep || tlmmGpio62Closed();
  gGpio62ClosedAtSleep = closed;
  gAsleepCfg[ZIZHAN_SLEEP_LID_GPIO] = zizhan_sleep_lid_cfg(gSavedCfg[ZIZHAN_SLEEP_LID_GPIO], closed);
  for (uint32_t i = 0; i < ZIZHAN_SLEEP_GPIO_COUNT; ++i) {
    if (zizhan_sleep_pin_usable(i) && gAsleepCfg[i] != gSavedCfg[i]) {
      tlmmWrite(i, kIntrCfg, gAsleepCfg[i]);
    }
  }
  tlmmWrite(ZIZHAN_SLEEP_LID_GPIO, kIntrStatus, 0u);
  __asm__ volatile("dsb sy" ::: "memory");
}

static int boardShouldWake(uint32_t intid) {
  if (intid == ZIZHAN_SLEEP_LID_INTID && gTlmm) {
    if (zizhan_sleep_lid_changed(tlmmRead(ZIZHAN_SLEEP_LID_GPIO, kIo), gGpio62ClosedAtSleep)) {
      gWakeSource = ZizhanWakeLid;
      tlmmWrite(ZIZHAN_SLEEP_LID_GPIO, kIntrStatus, 0u);
      __asm__ volatile("dsb sy" ::: "memory");
      return 1;
    }
    tlmmWrite(ZIZHAN_SLEEP_LID_GPIO, kIntrStatus, 0u);
    __asm__ volatile("dsb sy" ::: "memory");
  }
  return 0;
}

static int boardTick() {
  const uint32_t idx = gTickCount++;
  const int deadlineSoon = pong_boot_reset::deadline_due_soon(8u) ? 1 : 0;
  const uint32_t seqNow = pong_buttons_power_seq ? pong_buttons_power_seq() : 0u;
  const int lateAbort = gSleepCancelGuard &&
                        (zizhan_display_power_state() > 0 ||
                         seqNow != __atomic_load_n(&gPowerSeqAtSleepReq, __ATOMIC_ACQUIRE) ||
                         __atomic_load_n(&gSleepAbortRequested, __ATOMIC_ACQUIRE) != 0u);
  const int pwr = lateAbort ? 1 : pong_buttons_sleep_check();
  const int lid = gTlmm ? zizhan_sleep_lid_changed(tlmmRead(ZIZHAN_SLEEP_LID_GPIO, kIo), gGpio62ClosedAtSleep) : 0;
  int doPing = 0;
  const int src = zizhan_sleep_tick_plan(idx, gTickMs, deadlineSoon, pwr, lid, &doPing);
  if (doPing) {
    pong_boot_reset::ping_from_sleep();
    gWdtPingsInSleep = gWdtPingsInSleep + 1;
  }
  if (src != ZizhanWakeNone) {
    gWakeSource = src;
    return 1;
  }
  return 0;
}

static void boardRestore() {
  if (!gTlmm) { return; }
  tlmmWrite(ZIZHAN_SLEEP_LID_GPIO, kIntrStatus, 0u);
  for (uint32_t i = 0; i < ZIZHAN_SLEEP_GPIO_COUNT; ++i) {
    if (zizhan_sleep_pin_usable(i) && gAsleepCfg[i] != gSavedCfg[i]) {
      tlmmWrite(i, kIntrCfg, gSavedCfg[i]);
    }
  }
  __asm__ volatile("dsb sy" ::: "memory");
}

static armcpu_sleep_board gBoard = {
    boardPrepare,
    boardShouldWake,
    boardRestore,
    kWakeSpis,
    1u,
    boardTick,
    250U,
};

static void postShortPowerKey() {
  pong_touch_post(4u, 0u, 0u, 0u);
  IOSleep(90);
  pong_touch_post(5u, 0u, 0u, 0u);
}

static void lightDisplayAfterWake(void *arg, wait_result_t) {
  const int wakeSource = static_cast<int>(reinterpret_cast<intptr_t>(arg));
  IOSleep(400);
  const int lidNow = effectiveLidClosedNow();
  const uint32_t outerView = zizhan_outer_active_view ? zizhan_outer_active_view() : 0u;
  if (zizhan_display_power_state() == 0 && (!lidNow || outerView >= 2u)) {
    IOLog("ZIZHAN_SLEEP: lighting display after wake (source=%s folded_desk=%d)\n",
          zizhan_sleep_wake_name(armcpu_sleep_stats.last_reason, wakeSource),
          (lidNow && outerView >= 2u) ? 1 : 0);
    postShortPowerKey();
  }
  if (gWakeSource == wakeSource && !__atomic_load_n(&gSleepInProgress, __ATOMIC_ACQUIRE)) {
    gWakeSource = ZizhanWakeNone;
  }
  thread_terminate(current_thread());
  thread_block(THREAD_CONTINUE_NULL);
}

static int evalAbortReason() {
  const int disp = zizhan_display_power_state();
  const uint32_t seqNow = pong_buttons_power_seq ? pong_buttons_power_seq() : 0u;
  const int seqChanged = (seqNow != __atomic_load_n(&gPowerSeqAtSleepReq, __ATOMIC_ACQUIRE)) ? 1 : 0;
  const int wakeSig = (__atomic_load_n(&gSleepAbortRequested, __ATOMIC_ACQUIRE) != 0u) ? 1 : 0;
  const int coverHold = zizhan_cover_autosleep_blocked(
      effectiveLidClosedNow(), zizhan_outer_clock_awake(), (gCycles > 0 || gRaceTestCycles > 0 || gAbWindowS >= 15) ? 1 : 0);
  return zizhan_sleep_should_abort(
      gSleepCancelGuard ? 1 : 0,
      disp,
      seqChanged,
      wakeSig,
      coverHold,
      zizhan_audio_sleep_busy(),
      zizhan_cam_sleep_busy(),
      zizhan_vpu_sleep_busy());
}

static void restoreSubsystemsIdempotent(bool wakeOuterToClock, bool releaseCpuOffline) {
  if (__atomic_exchange_n(&gSubsystemsSleeping, 0u, __ATOMIC_ACQ_REL) != 0u) {
    zizhan_standby_rpmh_sleep(0);
    pong_cpu_policy_set_sleep(0);
    pong_gpu_dcvs_wake();
    pong_wifi_set_system_sleep(0);
    zizhan_mpss_set_system_sleep(0);
    zizhan_vpu_sleep_wake();
    if (wakeOuterToClock) {
      zizhan_outer_wake_to_clock();
    } else {
      zizhan_outer_panel_sleep(0);
    }
  }
  if (releaseCpuOffline) {
    zizhan_cpu_offline::finish_system_wake();
  }
}

static int shouldCancelSleep() {
  const int reason = evalAbortReason();
  if (reason == ZizhanSleepAbortNone) {
    return 0;
  }
  __atomic_store_n(&gAbortReason, reason, __ATOMIC_RELEASE);
  __atomic_store_n(&gSleepAbortRequested, 1u, __ATOMIC_RELEASE);
  restoreSubsystemsIdempotent(false, true);
  const uint32_t seqNow = pong_buttons_power_seq ? pong_buttons_power_seq() : 0u;
  IOLog("ZIZHAN_SLEEP: CANCEL_SLEEP reason=%s disp=%d pwr_seq=%u->%u\n",
        zizhan_sleep_abort_name(reason),
        zizhan_display_power_state(),
        __atomic_load_n(&gPowerSeqAtSleepReq, __ATOMIC_ACQUIRE),
        seqNow);
  return 1;
}

static int requestPlatformSleep() {
  const uint32_t seq = pong_buttons_power_seq ? pong_buttons_power_seq() : 0u;
  __atomic_store_n(&gPowerSeqAtSleepReq, seq, __ATOMIC_RELEASE);
  __atomic_store_n(&gSleepAbortRequested, 0u, __ATOMIC_RELEASE);
  __atomic_store_n(&gAbortReason, ZizhanSleepAbortNone, __ATOMIC_RELEASE);
  __atomic_store_n(&gSleepRequestArmed, 1u, __ATOMIC_RELEASE);
  const int rc = zizhan_pmrd_request_sleep();
  if (rc != 0) {
    __atomic_store_n(&gSleepRequestArmed, 0u, __ATOMIC_RELEASE);
  }
  return rc;
}

static void onDisplayWake() {
  if (!gSleepCancelGuard) {
    return;
  }
  const bool active = (__atomic_load_n(&gSleepInProgress, __ATOMIC_ACQUIRE) != 0u) ||
                      (__atomic_load_n(&gSleepRequestArmed, __ATOMIC_ACQUIRE) != 0u);
  if (!active) {
    return;
  }
  __atomic_store_n(&gAbortReason, ZizhanSleepAbortDisplayOn, __ATOMIC_RELEASE);
  const uint32_t prevAbort = __atomic_exchange_n(&gSleepAbortRequested, 1u, __ATOMIC_ACQ_REL);
  const bool restored = (__atomic_load_n(&gSubsystemsSleeping, __ATOMIC_ACQUIRE) != 0u);
  restoreSubsystemsIdempotent(false, true);
  if (prevAbort == 0u || restored) {
    IOLog("ZIZHAN_SLEEP: ABORT_ON_DISPLAY_ON restored=%d in_prog=%u armed=%u\n",
          restored ? 1 : 0,
          __atomic_load_n(&gSleepInProgress, __ATOMIC_ACQUIRE),
          __atomic_load_n(&gSleepRequestArmed, __ATOMIC_ACQUIRE));
  }
}

static IOReturn pmNotify(void *, void *, natural_t message, IOService *, void *, vm_size_t) {
  switch (message) {
  case kIOMessageSystemWillSleep: {
    __atomic_store_n(&gEntriesAtWillSleep, armcpu_sleep_stats.entries, __ATOMIC_RELEASE);
    /* Set gSleepInProgress BEFORE clearing gSleepRequestArmed so onDisplayWake() never observes
     * a window where both flags are 0 and drops an abort signal. */
    __atomic_store_n(&gSleepInProgress, 1u, __ATOMIC_RELEASE);
    const uint32_t armed = __atomic_exchange_n(&gSleepRequestArmed, 0u, __ATOMIC_ACQ_REL);
    if (!armed) {
      const uint32_t seq = pong_buttons_power_seq ? pong_buttons_power_seq() : 0u;
      __atomic_store_n(&gPowerSeqAtSleepReq, seq, __ATOMIC_RELEASE);
      __atomic_store_n(&gSleepAbortRequested, 0u, __ATOMIC_RELEASE);
      __atomic_store_n(&gAbortReason, ZizhanSleepAbortNone, __ATOMIC_RELEASE);
    }
    const int abortNow = evalAbortReason();
    if (abortNow != ZizhanSleepAbortNone) {
      __atomic_store_n(&gAbortReason, abortNow, __ATOMIC_RELEASE);
      __atomic_store_n(&gSleepAbortRequested, 1u, __ATOMIC_RELEASE);
      IOLog("ZIZHAN_SLEEP: WILL_SLEEP_ABORT_PENDING reason=%s disp=%d\n",
            zizhan_sleep_abort_name(abortNow), zizhan_display_power_state());
      break;
    }
    zizhan_vpu_sleep_preempt();
    for (unsigned w = 0u; w < 120u && (zizhan_cam_sleep_busy() != 0 || zizhan_vpu_sleep_busy() != 0); ++w) {
      IOSleep(5);
    }
    const int abortPostPreempt = evalAbortReason();
    if (abortPostPreempt != ZizhanSleepAbortNone) {
      zizhan_vpu_sleep_wake();
      __atomic_store_n(&gAbortReason, abortPostPreempt, __ATOMIC_RELEASE);
      __atomic_store_n(&gSleepAbortRequested, 1u, __ATOMIC_RELEASE);
      IOLog("ZIZHAN_SLEEP: WILL_SLEEP_ABORT_PENDING reason=%s disp=%d\n",
            zizhan_sleep_abort_name(abortPostPreempt), zizhan_display_power_state());
      break;
    }
    gWakeSource = ZizhanWakeNone;
    gGpio62ClosedAtSleep = tlmmGpio62Closed();
    gLidClosedAtSleep = effectiveLidClosedNow();
    gSleepEntryCntv = cntvct();
    /* Re-online any user-offlined cores so IOCPUSleepKernel cleanly puts all 7 secondary cores (1..7)
     * into REASON_SYSTEM PSCI CPU_OFF and wakes all 7 on resume. */
    zizhan_cpu_offline::prepare_system_sleep();
    pong_wifi_set_system_sleep(1);
    zizhan_mpss_set_system_sleep(1);
    zizhan_outer_panel_sleep(1);
    uint32_t cpuEarly = 0u;
    (void)PE_parse_boot_argn("zizhan_sleep_cpu_early", &cpuEarly, sizeof(cpuEarly));
    if (cpuEarly != 0u) {
      pong_cpu_policy_set_sleep(1);
    }
    uint32_t rpmhEarly = 0u;
    (void)PE_parse_boot_argn("zizhan_sleep_rpmh_early", &rpmhEarly, sizeof(rpmhEarly));
    if (rpmhEarly != 0u) {
      zizhan_standby_rpmh_sleep(1);
    } else {
      zizhan_standby_rpmh_prepare_sleep();
    }
    __atomic_store_n(&gSubsystemsSleeping, 1u, __ATOMIC_RELEASE);
    if (__atomic_load_n(&gSleepAbortRequested, __ATOMIC_ACQUIRE) != 0u) {
      restoreSubsystemsIdempotent(false, true);
    }
    IOLog("ZIZHAN_SLEEP: WILL_SLEEP lid=%s power_key_ready=%d wake_after=%us tick_ms=%u\n",
          gLidClosedAtSleep ? "closed" : "open", pong_buttons_ready(), gWakeAfterS, gTickMs);
    break;
  }
  case kIOMessageSystemWillNotSleep: {
    const uint32_t wasSleeping = __atomic_exchange_n(&gSleepInProgress, 0u, __ATOMIC_ACQ_REL);
    __atomic_store_n(&gSleepRequestArmed, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gSleepAbortRequested, 0u, __ATOMIC_RELEASE);
    restoreSubsystemsIdempotent(false, true);
    gWakeSource = ZizhanWakeNone;
    const int lidNow = effectiveLidClosedNow();
    IOLog("ZIZHAN_SLEEP: WILL_NOT_SLEEP rollback=%u lid=%s\n",
          wasSleeping, lidNow ? "closed" : "open");
    break;
  }
  case kIOMessageSystemWillPowerOn: {
    const uint32_t entriesBefore = __atomic_load_n(&gEntriesAtWillSleep, __ATOMIC_ACQUIRE);
    const bool actuallySlept = (armcpu_sleep_stats.entries != entriesBefore);
    if (!actuallySlept) {
      restoreSubsystemsIdempotent(false, true);
      break;
    }
    const int lidNow = effectiveLidClosedNow() ? 1 : 0;
    const bool wakeCoverClock = (zizhan_sleep_wake_cover_clock(gWakeSource, lidNow) != 0);
    restoreSubsystemsIdempotent(wakeCoverClock, false);
    const char *why = zizhan_sleep_wake_name(armcpu_sleep_stats.last_reason, gWakeSource);
    const int userWake = zizhan_sleep_claim_user_wake(
        gWakeSource, armcpu_sleep_stats.last_reason, lidNow, gWakeLightDisplay ? 1 : 0);
    zizhan_pmrd_claim_wake(why, userWake);
    break;
  }
  case kIOMessageSystemHasPoweredOn: {
    const uint32_t wasSleeping = __atomic_exchange_n(&gSleepInProgress, 0u, __ATOMIC_ACQ_REL);
    const uint32_t entriesBefore = __atomic_load_n(&gEntriesAtWillSleep, __ATOMIC_ACQUIRE);
    const int action = zizhan_sleep_has_powered_on_action(
        wasSleeping, entriesBefore, armcpu_sleep_stats.entries);
    if (action == ZizhanWakeActionIgnore) {
      break;
    }
    __atomic_store_n(&gSleepRequestArmed, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gSleepAbortRequested, 0u, __ATOMIC_RELEASE);
    if (action == ZizhanWakeActionAborted) {
      restoreSubsystemsIdempotent(false, true);
      gWakeSource = ZizhanWakeNone;
      __atomic_fetch_add(&gAbortCompletedCount, 1u, __ATOMIC_ACQ_REL);
      const int reason = __atomic_exchange_n(&gAbortReason, ZizhanSleepAbortNone, __ATOMIC_ACQ_REL);
      IOLog("ZIZHAN_SLEEP: ABORTED reason=%s disp=%d entries=%u\n",
            zizhan_sleep_abort_name(reason),
            zizhan_display_power_state(),
            armcpu_sleep_stats.entries);
      break;
    }
    const uint64_t asleepMs = wallMs(armcpu_sleep_stats.asleep_ticks);
    __atomic_store_n(&gLastAsleepMs, asleepMs, __ATOMIC_RELEASE);
    zizhan_cpu_offline::finish_system_wake();
    const int wakeSrc = gWakeSource;
    const char *why = zizhan_sleep_wake_name(armcpu_sleep_stats.last_reason, wakeSrc);
    IOLog("ZIZHAN_SLEEP: WOKE source=%s intid=%u asleep_ms=%llu entries=%u ticks=%u wdt_pings=%u spurious=%u masked=%u cpu_off_fail=%u\n",
          why, armcpu_sleep_stats.last_intid, static_cast<unsigned long long>(asleepMs),
          armcpu_sleep_stats.entries, armcpu_sleep_stats.ticks, gWdtPingsInSleep,
          armcpu_sleep_stats.spurious, armcpu_sleep_stats.masked, armcpu_sleep_stats.cpu_off_failures);
    __atomic_fetch_add(&gWakeCompletedCount, 1u, __ATOMIC_ACQ_REL);
    const int closedNow = effectiveLidClosedNow() ? 1 : 0;
    const uint32_t outerViewNow = zizhan_outer_active_view ? zizhan_outer_active_view() : 0u;
    const bool wantLight = zizhan_sleep_should_light_display(
        closedNow,
        outerViewNow,
        wakeSrc,
        armcpu_sleep_stats.last_reason,
        gWakeLightDisplay ? 1 : 0,
        (gAbWindowS != 0u || gCycles != 0u) ? 1 : 0) != 0;
    bool startedLight = false;
    if (wantLight) {
      thread_t th = THREAD_NULL;
      if (kernel_thread_start(lightDisplayAfterWake,
                              reinterpret_cast<void *>(static_cast<intptr_t>(wakeSrc)),
                              &th) == KERN_SUCCESS) {
        thread_deallocate(th);
        startedLight = true;
      }
    }
    if (!startedLight) {
      gWakeSource = ZizhanWakeNone;
    }
    break;
  }
  default:
    break;
  }
  return kIOReturnSuccess;
}

static bool sampleBatteryFresh(int32_t *q_uah, int32_t *v_mv, int32_t *i_ma) {
  uint32_t before = 0, cur = 0;
  (void)pong_battery_gauge_snapshot(nullptr, nullptr, nullptr, &before);
  if (pong_battery_request_refresh(0) == 0) {
    for (unsigned i = 0; i < 25; ++i) {
      IOSleep(100);
      if (pong_battery_gauge_snapshot(q_uah, v_mv, i_ma, &cur) == 0 && cur > before) {
        return true;
      }
    }
  }
  return pong_battery_gauge_snapshot(q_uah, v_mv, i_ma, &cur) == 0;
}

static bool waitDesktopReady() {
  for (unsigned i = 0; i < 600; ++i) {
    if (&pong_zc_flipped_tag && __atomic_load_n(&pong_zc_flipped_tag, __ATOMIC_ACQUIRE)) {
      return true;
    }
    IOSleep(100);
  }
  return false;
}

static void runAbBenchmark() {
  if (!waitDesktopReady()) {
    IOLog("ZIZHAN_SLEEP_AB: SKIP desktop-timeout\n");
    return;
  }
  IOSleep(25000); /* allow USB off (ZIZHAN_USB_OFF_AT=15), Wi-Fi, and ADSP battery to settle */
  /* Phase A: Legacy display-off standby (CPUs 2..7 off, CPU 0+1 & XNU awake) */
  __atomic_store_n(&gHoldLegacy, 1u, __ATOMIC_RELEASE);
  if (zizhan_display_power_state() != 0) postShortPowerKey();
  IOSleep(4000);
  int32_t qa0 = 0, va0 = 0, ia0 = 0, qa1 = 0, va1 = 0, ia1 = 0;
  const bool haveA0 = sampleBatteryFresh(&qa0, &va0, &ia0);
  const uint64_t ta0 = cntvct();
  IOLog("ZIZHAN_SLEEP_AB: phase=legacy_standby start dur_s=%u q0_uah=%d v0_mv=%d i0_ma=%d\n",
        gAbWindowS, qa0, va0, ia0);
  int64_t sumIa = 0, sumVa = 0;
  uint32_t cntA = 0;
  for (uint32_t s = 0; s < gAbWindowS && !pong_boot_reset::deadline_due_soon(25u); ++s) {
    IOSleep(1000);
    if ((s % 5u) == 4u) {
      int32_t qs = 0, vs = 0, is_ma = 0;
      uint32_t cyc = 0;
      if (pong_battery_gauge_snapshot(&qs, &vs, &is_ma, &cyc) == 0 && vs > 2500) {
        sumIa += is_ma;
        sumVa += vs;
        ++cntA;
      }
    }
  }
  const uint64_t dtA_ms = wallMs(cntvct() - ta0);
  const bool haveA1 = sampleBatteryFresh(&qa1, &va1, &ia1);
  /* Xiaomi SM8475 BmCharge reports mAh (1000 uAh steps), so combine gauge current mean with coulomb delta */
  const int32_t meanIa_ma = cntA ? int32_t(sumIa / cntA) : ((ia0 + ia1) / 2);
  const int32_t meanVa_mv = cntA ? int32_t(sumVa / cntA) : ((va0 + va1) / 2);
  const int32_t legacyDischargeMa = (meanIa_ma < 0) ? -meanIa_ma : 0;
  const int32_t legacyMw = int32_t((int64_t(legacyDischargeMa) * meanVa_mv + 500ll) / 1000ll);
  IOLog("ZIZHAN_SLEEP_AB: phase=legacy_standby end dt_ms=%llu q_mah=%d->%d v_mv=%d i_end_ma=%d samples=%u avg_ma=%d avg_mw=%d\n",
        static_cast<unsigned long long>(dtA_ms), qa0, qa1, meanVa_mv, ia1, cntA, legacyDischargeMa, legacyMw);

  /* Brief wake between A and B, then unlock IOPMrootDomain System Boot Complete for Phase B */
  if (zizhan_display_power_state() == 0) postShortPowerKey();
  IOSleep(6000);
  (void)zizhan_pmrd_boot_complete();
  IOSleep(1000);

  /* Phase B: True IOPMrootDomain platform sleep (CPUs 1..7 PSCI CPU_OFF, CPU 0 masked WFI, L3/CX/MX/Bus lowered) */
  __atomic_store_n(&gHoldLegacy, 0u, __ATOMIC_RELEASE);
  gWakeAfterS = gAbWindowS;
  armcpu_sleep_set_wake_after(gAbWindowS);
  if (zizhan_display_power_state() != 0) postShortPowerKey();
  IOSleep(2500);
  int32_t qb0 = 0, vb0 = 0, ib0 = 0, qb1 = 0, vb1 = 0, ib1 = 0;
  const bool haveB0 = sampleBatteryFresh(&qb0, &vb0, &ib0);
  (void)haveA0; (void)haveA1; (void)haveB0;
  const uint64_t tb0 = cntvct();
  const uint32_t wakesBefore = __atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE);
  IOLog("ZIZHAN_SLEEP_AB: phase=platform_sleep start dur_s=%u q0_mah=%d v0_mv=%d i0_ma=%d\n",
        gAbWindowS, qb0, vb0, ib0);
  const int reqRc = requestPlatformSleep();
  if (reqRc == 0) {
    for (unsigned w = 0; w < (gAbWindowS + 30u) * 10u; ++w) {
      if (__atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE) > wakesBefore) break;
      IOSleep(100);
    }
  }
  const uint64_t dtB_ms = wallMs(cntvct() - tb0);
  IOSleep(250); /* sample PM8350B IBAT EMA immediately on wake while display is still off */
  const bool haveB1 = sampleBatteryFresh(&qb1, &vb1, &ib1);
  (void)haveB1;
  /* Hardware PM8350B fuel gauge updates IBAT continuously across sleep; ib1 is the wake-instant sleep discharge */
  const int32_t sleepDischargeMa = (ib1 < 0) ? -ib1 : 0;
  const int32_t meanVb_mv = (vb0 > 2500 && vb1 > 2500) ? ((vb0 + vb1) / 2) : 4300;
  const int32_t sleepMw = int32_t((int64_t(sleepDischargeMa) * meanVb_mv + 500ll) / 1000ll);
  IOLog("ZIZHAN_SLEEP_AB: phase=platform_sleep end req_rc=%d dt_ms=%llu asleep_ms=%llu q_mah=%d->%d v1_mv=%d i1_ma=%d avg_ma=%d avg_mw=%d\n",
        reqRc, static_cast<unsigned long long>(dtB_ms),
        static_cast<unsigned long long>(__atomic_load_n(&gLastAsleepMs, __ATOMIC_ACQUIRE)),
        qb0, qb1, vb1, ib1, sleepDischargeMa, sleepMw);

  if (zizhan_display_power_state() == 0) postShortPowerKey();
  const int32_t savedPct = (legacyMw > 0 && sleepMw > 0)
      ? int32_t(((int64_t)(legacyMw - sleepMw) * 100ll) / legacyMw)
      : 0;
  IOLog("ZIZHAN_SLEEP_AB_SUMMARY: legacy_ma=%d legacy_mw=%d deep_sleep_ma=%d deep_sleep_mw=%d reduction_pct=%d wakes=%u\n",
        legacyDischargeMa, legacyMw, sleepDischargeMa, sleepMw, savedPct,
        __atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE) - wakesBefore);
  __atomic_store_n(&gHoldLegacy, 1u, __ATOMIC_RELEASE); /* keep awake after benchmark finishes */
}

static void runCyclesTest() {
  if (!waitDesktopReady()) {
    IOLog("ZIZHAN_SLEEP_CYCLES: SKIP desktop-timeout\n");
    return;
  }
  __atomic_store_n(&gHoldLegacy, 1u, __ATOMIC_RELEASE); /* coordinator drives explicit sleep requests per cycle */
  IOSleep(gStartDelayS * 1000u);
  if (gStartDelayS > 20u) {
    (void)zizhan_pmrd_boot_complete();
    IOSleep(500);
  }
  const uint32_t sleepS = gWakeAfterS ? gWakeAfterS : 12u;
  armcpu_sleep_set_wake_after(sleepS);
  gWakeAfterS = sleepS;

  uint32_t passed = 0;
  for (uint32_t c = 1; c <= gCycles && !pong_boot_reset::deadline_due_soon(20u); ++c) {
    const uint32_t wakes0 = __atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE);
    if (zizhan_display_power_state() != 0) {
      postShortPowerKey();
      for (unsigned w = 0; w < 40 && zizhan_display_power_state() != 0; ++w) IOSleep(100);
    }
    IOSleep(800);
    int32_t qc0 = 0, vc0 = 0, ic0 = 0, qc1 = 0, vc1 = 0, ic1 = 0;
    (void)sampleBatteryFresh(&qc0, &vc0, &ic0);
    const int rc = requestPlatformSleep();
    for (unsigned w = 0; w < (sleepS + 25u) * 10u; ++w) {
      if (__atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE) > wakes0) break;
      IOSleep(100);
    }
    const bool woke = __atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE) > wakes0;
    IOSleep(250);
    (void)sampleBatteryFresh(&qc1, &vc1, &ic1);
    const int32_t cycMa = (ic1 < 0) ? -ic1 : 0;
    const int32_t cycMw = int32_t((int64_t(cycMa) * ((vc1 > 2500) ? vc1 : 4300) + 500ll) / 1000ll);
    IOLog("ZIZHAN_SLEEP_BATT: cycle=%u/%u asleep_ms=%llu q_mah=%d->%d v_mv=%d->%d i0_ma=%d i1_ma=%d deep_sleep_ma=%d deep_sleep_mw=%d\n",
          c, gCycles, static_cast<unsigned long long>(__atomic_load_n(&gLastAsleepMs, __ATOMIC_ACQUIRE)),
          qc0, qc1, vc0, vc1, ic0, ic1, cycMa, cycMw);
    const uint32_t flip0 = &pong_zc_flipped_tag ? __atomic_load_n(&pong_zc_flipped_tag, __ATOMIC_ACQUIRE) : 0u;
    if (zizhan_display_power_state() == 0) {
      postShortPowerKey();
      for (unsigned w = 0; w < 40 && zizhan_display_power_state() != 1; ++w) IOSleep(100);
    }
    IOSleep(1500);
    const uint32_t flip1 = &pong_zc_flipped_tag ? __atomic_load_n(&pong_zc_flipped_tag, __ATOMIC_ACQUIRE) : 0u;
    const int dispOn = zizhan_display_power_state() == 1 ? 1 : 0;
    const bool ok = (rc == 0) && woke && dispOn;
    if (ok) ++passed;
    IOLog("ZIZHAN_SLEEP_CYCLES: cycle=%u/%u rc=%d woke=%d disp_on=%d flips=%u->%u asleep_ms=%llu %s\n",
          c, gCycles, rc, woke ? 1 : 0, dispOn, flip0, flip1,
          static_cast<unsigned long long>(__atomic_load_n(&gLastAsleepMs, __ATOMIC_ACQUIRE)),
          ok ? "PASS" : "FAIL");
    if (c < gCycles) {
      IOSleep(gAwakeBetweenS * 1000u);
    }
  }
  IOLog("ZIZHAN_SLEEP_CYCLES: DONE passed=%u/%u entries=%u cpu_off_fail=%u\n",
        passed, gCycles, armcpu_sleep_stats.entries, armcpu_sleep_stats.cpu_off_failures);
}

static void runRaceSelfTest() {
  if (!waitDesktopReady()) {
    IOLog("ZIZHAN_SLEEP_RACE: SKIP desktop-timeout\n");
    return;
  }
  __atomic_store_n(&gHoldLegacy, 1u, __ATOMIC_RELEASE);
  IOSleep(gStartDelayS * 1000u);
  const uint32_t sleepS = gWakeAfterS ? gWakeAfterS : 12u;
  armcpu_sleep_set_wake_after(sleepS);
  gWakeAfterS = sleepS;

  uint32_t racePassed = 0u, deepPassed = 0u;
  for (uint32_t r = 1u; r <= gRaceTestCycles && !pong_boot_reset::deadline_due_soon(25u); ++r) {
    /* Part 1: Trigger sleep then press power key mid-WILL_SLEEP (reproducing 2026-12-06 hang race). */
    if (zizhan_display_power_state() != 0) {
      postShortPowerKey();
      for (unsigned w = 0u; w < 40u && zizhan_display_power_state() != 0; ++w) {
        IOSleep(100);
      }
    }
    IOSleep(800);
    const uint32_t aborts0 = __atomic_load_n(&gAbortCompletedCount, __ATOMIC_ACQUIRE);
    const uint32_t entries0 = armcpu_sleep_stats.entries;
    const int rcRace = requestPlatformSleep();
    for (unsigned w = 0u; w < 60u && __atomic_load_n(&gSleepInProgress, __ATOMIC_ACQUIRE) == 0u; ++w) {
      IOSleep(50);
    }
    IOSleep(250);
    /* Inject power key while IOPMrootDomain is in WILL_SLEEP waiting on user-space daemons. */
    postShortPowerKey();
    for (unsigned w = 0u; w < 220u; ++w) {
      if (__atomic_load_n(&gAbortCompletedCount, __ATOMIC_ACQUIRE) > aborts0 &&
          __atomic_load_n(&gSleepInProgress, __ATOMIC_ACQUIRE) == 0u) {
        break;
      }
      /* Keep Lock Screen idle-dim timer awake while waiting for locationd PM timeout (~8-10 s). */
      if (w > 0u && (w % 20u) == 0u) {
        const uint32_t tx = 480u + ((w * 3u) & 0x3fu);
        pong_touch_post(1u, 0u, tx, 500u);
        IOSleep(60);
        pong_touch_post(3u, 0u, tx, 500u);
      } else {
        IOSleep(100);
      }
    }
    const uint32_t flip0 = &pong_zc_flipped_tag ? __atomic_load_n(&pong_zc_flipped_tag, __ATOMIC_ACQUIRE) : 0u;
    pong_touch_post(1u, 0u, 520u, 520u);
    IOSleep(60);
    pong_touch_post(3u, 0u, 520u, 520u);
    IOSleep(2500);
    const uint32_t flip1 = &pong_zc_flipped_tag ? __atomic_load_n(&pong_zc_flipped_tag, __ATOMIC_ACQUIRE) : 0u;
    const int dispOnRace = (zizhan_display_power_state() == 1) ? 1 : 0;
    const bool abortedOk = (__atomic_load_n(&gAbortCompletedCount, __ATOMIC_ACQUIRE) > aborts0) &&
                           (armcpu_sleep_stats.entries == entries0) &&
                           (__atomic_load_n(&gSleepInProgress, __ATOMIC_ACQUIRE) == 0u);
    const bool rOk = (rcRace == 0) && abortedOk && dispOnRace;
    if (rOk) {
      ++racePassed;
    }
    IOLog("ZIZHAN_SLEEP_RACE: round=%u/%u rc=%d aborted=%d disp_on=%d flips=%u->%u entries=%u->%u %s\n",
          r, gRaceTestCycles, rcRace, abortedOk ? 1 : 0, dispOnRace, flip0, flip1,
          entries0, armcpu_sleep_stats.entries, rOk ? "PASS" : "FAIL");

    /* Part 2: Follow immediately with a real <1W deep sleep + timer wake to prove clean PM recovery. */
    IOSleep(2000);
    if (zizhan_display_power_state() != 0) {
      postShortPowerKey();
      for (unsigned w = 0u; w < 40u && zizhan_display_power_state() != 0; ++w) {
        IOSleep(100);
      }
    }
    IOSleep(800);
    const uint32_t wakes0 = __atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE);
    const int rcDeep = requestPlatformSleep();
    for (unsigned w = 0u; w < (sleepS + 25u) * 10u; ++w) {
      if (__atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE) > wakes0) {
        break;
      }
      IOSleep(100);
    }
    const bool wokeOk = (__atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE) > wakes0);
    if (zizhan_display_power_state() == 0) {
      postShortPowerKey();
      for (unsigned w = 0u; w < 40u && zizhan_display_power_state() != 1; ++w) {
        IOSleep(100);
      }
    }
    IOSleep(1500);
    const int dispOnDeep = (zizhan_display_power_state() == 1) ? 1 : 0;
    const bool dOk = (rcDeep == 0) && wokeOk && dispOnDeep;
    if (dOk) {
      ++deepPassed;
    }
    IOLog("ZIZHAN_SLEEP_RACE_DEEP: round=%u/%u rc=%d woke=%d disp_on=%d asleep_ms=%llu %s\n",
          r, gRaceTestCycles, rcDeep, wokeOk ? 1 : 0, dispOnDeep,
          static_cast<unsigned long long>(__atomic_load_n(&gLastAsleepMs, __ATOMIC_ACQUIRE)),
          dOk ? "PASS" : "FAIL");
    if (r < gRaceTestCycles) {
      IOSleep(3000);
    }
  }
  IOLog("ZIZHAN_SLEEP_RACE: DONE race_passed=%u/%u deep_passed=%u/%u entries=%u aborts=%u cpu_off_fail=%u\n",
        racePassed, gRaceTestCycles, deepPassed, gRaceTestCycles,
        armcpu_sleep_stats.entries,
        __atomic_load_n(&gAbortCompletedCount, __ATOMIC_ACQUIRE),
        armcpu_sleep_stats.cpu_off_failures);
}

static void coordinator(void *, wait_result_t) {
  thread_set_thread_name(current_thread(), "zizhan_sleep");
  uint32_t rb = 0;
  uint64_t route = 0;
  const int spiRc = armcpu_spi_attach(ZIZHAN_SLEEP_LID_INTID, false, tlmmWakeIrq, nullptr, &rb, &route);
  if (spiRc == kIOReturnSuccess) {
    armcpu_spi_set_awake_enable(ZIZHAN_SLEEP_LID_INTID, false);
  }
  const int regRc = armcpu_sleep_register(&gBoard);
  if (zizhan_pmrd_set_sleep_cancel_hook) {
    zizhan_pmrd_set_sleep_cancel_hook(gSleepCancelGuard ? shouldCancelSleep : nullptr);
  }
  IONotifier *notifier = nullptr;
  for (unsigned tries = 0; tries < 120 && !notifier; ++tries) {
    if (IOService::getPMRootDomain()) {
      notifier = registerSleepWakeInterest(pmNotify, nullptr, nullptr);
    }
    if (!notifier) IOSleep(250);
  }
  /* Wait until desktop is up. Hold off zizhan_pmrd_boot_complete() during Phase A when running A/B benchmark. */
  (void)waitDesktopReady();
  IOSleep(5000);
  int bootRc = 0;
  if (gAbWindowS < 15 && !(gCycles > 0 && gStartDelayS > 20u)) {
    bootRc = zizhan_pmrd_boot_complete();
    IOSleep(500);
  }
  IOLog("ZIZHAN_SLEEP: RUNNING spi240=%d reg=%d notifier=%d pmrd_boot=%d autosleep_s=%u wake_s=%u cycles=%u ab_s=%u tick_ms=%u\n",
        spiRc, regRc, notifier ? 1 : 0, bootRc, gAutoSleepS, gWakeAfterS, gCycles, gAbWindowS, gTickMs);
  if (regRc != 0 || !notifier) {
    IOLog("ZIZHAN_SLEEP: FAIL prerequisite reg=%d notifier=%d\n", regRc, notifier ? 1 : 0);
    thread_terminate(current_thread());
    thread_block(THREAD_CONTINUE_NULL);
    return;
  }

  if (gAbWindowS >= 15) {
    runAbBenchmark();
  } else if (gRaceTestCycles > 0) {
    runRaceSelfTest();
  } else if (gCycles > 0) {
    runCyclesTest();
  } else if (gStayAwake != 0u) {
    __atomic_store_n(&gHoldLegacy, 1u, __ATOMIC_RELEASE);
    IOLog("ZIZHAN_SLEEP: zizhan_stay_awake=1 holding platform awake for LAN debugd/remote-reboot\n");
  }

  ZizhanAutosleepGuard autoGuard = {0u, 0u, 0};
  uint32_t dhcpHoldS = 0u;
  uint32_t postDhcpRemS = 0u;
  uint32_t bootGraceRemS = gBootGraceS;
  uint32_t seenWakeCount = __atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE);
  int loggedPostDhcp = 0;
  int loggedBootGrace = 0;
  for (;;) {
    IOSleep(1000);
    const uint32_t wakeNow = __atomic_load_n(&gWakeCompletedCount, __ATOMIC_ACQUIRE);
    if (wakeNow != seenWakeCount) {
      seenWakeCount = wakeNow;
      dhcpHoldS = 0u;
      postDhcpRemS = 0u;
      loggedPostDhcp = 0;
      zizhan_autosleep_guard_on_wake(&autoGuard, gAutoSleepCooldownS);
    }
    const int dispOff = (zizhan_display_power_state() == 0) ? 1 : 0;
    const int dhcpBusy = pong_wifi_dhcp_handshake_busy() ? 1 : 0;
    const uint32_t prevPostDhcp = postDhcpRemS;
    const uint32_t prevBootGrace = bootGraceRemS;
    const int netHold = zizhan_boot_network_sleep_hold_step(
        &dhcpHoldS, &postDhcpRemS, &bootGraceRemS, dispOff, dhcpBusy, 45u, 12u);
    if (netHold && dhcpHoldS == 1u) {
      IOLog("ZIZHAN_SLEEP: deferring auto-sleep while Wi-Fi DHCP handshake completes (cap 45s)\n");
    }
    if (netHold && dhcpHoldS == 0u && prevPostDhcp > 0u && !loggedPostDhcp) {
      loggedPostDhcp = 1;
      IOLog("ZIZHAN_SLEEP: post-DHCP route/DNS settle hold (%us)\n", prevPostDhcp);
    }
    if (netHold && prevBootGrace > 0u && !loggedBootGrace) {
      loggedBootGrace = 1;
      IOLog("ZIZHAN_SLEEP: deferring auto-sleep during initial boot grace (%us rem)\n", prevBootGrace);
    }
    if (!dispOff) {
      loggedPostDhcp = 0;
    }
    const int coverHold = zizhan_cover_autosleep_blocked(
        effectiveLidClosedNow(), zizhan_outer_clock_awake(), (gCycles > 0 || gRaceTestCycles > 0 || gAbWindowS >= 15) ? 1 : 0);
    const int audioBusy = zizhan_audio_sleep_busy();
    const int camBusy = zizhan_cam_sleep_busy();
    const int vpuBusy = zizhan_vpu_sleep_busy();
    const uint32_t offSeconds = zizhan_autosleep_guard_step(
        &autoGuard, dispOff, (coverHold || netHold) ? 1 : 0, audioBusy, camBusy, vpuBusy, gAutoSleepPostBusyS);
    if (offSeconds == 0u) {
      continue;
    }
    const int sleepBusy = (__atomic_load_n(&gSleepInProgress, __ATOMIC_ACQUIRE) != 0u ||
                           __atomic_load_n(&gSleepRequestArmed, __ATOMIC_ACQUIRE) != 0u) ? 1 : 0;
    const int due = zizhan_autosleep_due_vpu(
        dispOff,
        sleepBusy,
        int(__atomic_load_n(&gHoldLegacy, __ATOMIC_ACQUIRE)),
        audioBusy,
        camBusy,
        vpuBusy,
        pong_boot_reset::deadline_due_soon(15u) ? 1 : 0,
        offSeconds,
        gAutoSleepS);
    if (due) {
      autoGuard.off_seconds = 0u;
      IOLog("ZIZHAN_SLEEP: auto-sleep triggered after %us display-off\n", gAutoSleepS);
      (void)requestPlatformSleep();
    }
  }
}

static void on_sleep_kernel_enter() {
  if (__atomic_load_n(&gSubsystemsSleeping, __ATOMIC_ACQUIRE) != 0u) {
    zizhan_standby_rpmh_commit_sleep();
  }
}

static void start(IOService *) {
  if (!armcpu_sleep_enabled()) { return; }
  if (PE_parse_boot_argn("zizhan_sleep_tick_ms", &gTickMs, sizeof(gTickMs))) {
    if (gTickMs < 50U) { gTickMs = 50U; }
    if (gTickMs > 1000U) { gTickMs = 1000U; }
  }
  gBoard.tick_ms = gTickMs;
  (void)PE_parse_boot_argn("zizhan_autosleep_s", &gAutoSleepS, sizeof(gAutoSleepS));
  if (PE_parse_boot_argn("zizhan_autosleep_cooldown_s", &gAutoSleepCooldownS, sizeof(gAutoSleepCooldownS))) {
    if (gAutoSleepCooldownS > 60U) { gAutoSleepCooldownS = 60U; }
  }
  if (PE_parse_boot_argn("zizhan_autosleep_post_busy_s", &gAutoSleepPostBusyS, sizeof(gAutoSleepPostBusyS))) {
    if (gAutoSleepPostBusyS > 30U) { gAutoSleepPostBusyS = 30U; }
  }
  uint32_t debugdOn = 0U;
  if (PE_parse_boot_argn("zizhan_debugd", &debugdOn, sizeof(debugdOn)) && debugdOn != 0U) {
    gBootGraceS = 90U;
  }
  if (PE_parse_boot_argn("zizhan_sleep_boot_grace_s", &gBootGraceS, sizeof(gBootGraceS))) {
    if (gBootGraceS > 300U) { gBootGraceS = 300U; }
  }
  if (!PE_parse_boot_argn("zizhan_sleep_wake_s", &gWakeAfterS, sizeof(gWakeAfterS))) {
    (void)PE_parse_boot_argn("platform-sleep-wake-after", &gWakeAfterS, sizeof(gWakeAfterS));
  }
  (void)PE_parse_boot_argn("zizhan_sleep_cycles", &gCycles, sizeof(gCycles));
  (void)PE_parse_boot_argn("zizhan_sleep_race_test", &gRaceTestCycles, sizeof(gRaceTestCycles));
  if (gRaceTestCycles > 10u) {
    gRaceTestCycles = 10u;
  }
  (void)PE_parse_boot_argn("zizhan_sleep_start_s", &gStartDelayS, sizeof(gStartDelayS));
  (void)PE_parse_boot_argn("zizhan_sleep_awake_s", &gAwakeBetweenS, sizeof(gAwakeBetweenS));
  (void)PE_parse_boot_argn("zizhan_sleep_ab", &gAbWindowS, sizeof(gAbWindowS));
  (void)PE_parse_boot_argn("zizhan_sleep_wake_display", &gWakeLightDisplay, sizeof(gWakeLightDisplay));
  (void)PE_parse_boot_argn("zizhan_sleep_cancel_guard", &gSleepCancelGuard, sizeof(gSleepCancelGuard));
  (void)PE_parse_boot_argn("zizhan_stay_awake", &gStayAwake, sizeof(gStayAwake));
  if (gCycles > 50) { gCycles = 50; }
  if (gStartDelayS < 3) { gStartDelayS = 3; }
  if (gStartDelayS > 600) { gStartDelayS = 600; }
  if (gAwakeBetweenS < 3) { gAwakeBetweenS = 3; }

  IODeviceMemory *mem = IODeviceMemory::withRange(kTlmmPhys, IOByteCount(ZIZHAN_SLEEP_GPIO_COUNT) * kGpioStride);
  gTlmmMap = mem ? mem->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
  if (mem) { mem->release(); }
  gTlmm = gTlmmMap ? static_cast<uintptr_t>(gTlmmMap->getVirtualAddress()) : 0;
  if (!gTlmm) {
    IOLog("ZIZHAN_SLEEP: FAIL tlmm-map\n");
    return;
  }
  thread_t th = THREAD_NULL;
  if (kernel_thread_start(coordinator, nullptr, &th) == KERN_SUCCESS) {
    thread_deallocate(th);
  }
}

} // namespace zizhan_sleep

extern "C" int zizhan_sleep_in_progress(void) {
  return __atomic_load_n(&zizhan_sleep::gSleepInProgress, __ATOMIC_ACQUIRE) != 0u ? 1 : 0;
}

extern "C" void zizhan_sleep_on_display_wake(void) {
  zizhan_sleep::onDisplayWake();
}
