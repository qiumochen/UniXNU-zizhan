#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host ASan/UBSan boundary test suite for ArmDTPlatform policy headers (UAT-62).

Covers null pointers, backwards clocks, UINT64_MAX/UINT32_MAX/INT32_MIN/INT32_MAX
extremes, unsigned wrap-around, signed-overflow UB guards, and invalid enum states
across all 11 policy headers under drivers/ArmDTPlatform/.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[3]
ARM_DT = REPO / "drivers/ArmDTPlatform"

STUB_PEXPERT = """\
#pragma once
#include <cstdint>
#include <cstring>

extern "C" {
bool PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_len);
}
"""

STUB_IOLIB = """\
#pragma once
#include <cstdarg>
#include <cstdint>
#include <cstdio>

using IOLock = struct zizhan_fake_lock;
inline IOLock *IOLockAlloc(void) {
  static int dummy = 0;
  return reinterpret_cast<IOLock *>(&dummy);
}
inline void IOLockLock(IOLock *) {}
inline void IOLockUnlock(IOLock *) {}
inline void IOSleep(unsigned) {}
inline void IOLog(const char *fmt, ...) {
  (void)fmt;
}
extern "C" {
uint64_t mach_absolute_time(void);
void absolutetime_to_nanoseconds(uint64_t abstime, uint64_t *result);
}
"""

STUB_THREAD = """\
#pragma once
#include <cstdint>

using kern_return_t = int;
using processor_t = void *;
using thread_t = void *;
using wait_result_t = int;
constexpr kern_return_t KERN_SUCCESS = 0;
constexpr thread_t THREAD_NULL = nullptr;
using thread_continue_t = void (*)(void *, wait_result_t);
inline kern_return_t kernel_thread_start(thread_continue_t, void *, thread_t *out) {
  if (out) {
    *out = nullptr;
  }
  return KERN_SUCCESS;
}
inline void thread_deallocate(thread_t) {}
"""

CPP_TEST = r"""\
#include <algorithm>
#include <cassert>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

// Minimal fake boot-arg and kernel clock hooks for ZizhanDailyProfile.h and ZizhanCpuOffline.h.
static bool g_has_daily_arg = false;
static uint32_t g_daily_arg_val = 1u;
static bool g_has_custom_arg = false;
static uint32_t g_custom_arg_val = 0u;
static uint64_t g_fake_time_seq[4] = {1000000000ull, 500000000ull, 2000000000ull, 3000000000ull};
static unsigned g_fake_time_idx = 0u;
static int g_fake_disp_state = 1;
static int g_exit_calls = 0;
static int g_start_calls = 0;

extern "C" {
bool PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_len) {
  if (!arg_string || !arg_ptr || max_len < static_cast<int>(sizeof(uint32_t))) {
    return false;
  }
  if (std::strcmp(arg_string, "zizhan_daily") == 0 && g_has_daily_arg) {
    std::memcpy(arg_ptr, &g_daily_arg_val, sizeof(uint32_t));
    return true;
  }
  if (std::strcmp(arg_string, "zizhan_test_key") == 0 && g_has_custom_arg) {
    std::memcpy(arg_ptr, &g_custom_arg_val, sizeof(uint32_t));
    return true;
  }
  return false;
}

uint64_t mach_absolute_time(void) {
  const uint64_t v = g_fake_time_seq[g_fake_time_idx % 4u];
  ++g_fake_time_idx;
  return v;
}

void absolutetime_to_nanoseconds(uint64_t abstime, uint64_t *result) {
  if (result) {
    *result = abstime;
  }
}

int zizhan_display_power_state(void) {
  return g_fake_disp_state;
}

void *cpu_to_processor(int cpu) {
  static int slots[8] = {0, 1, 2, 3, 4, 5, 6, 7};
  if (cpu < 0 || cpu >= 8) {
    return nullptr;
  }
  return &slots[cpu];
}

int processor_exit_from_user(void *p) {
  if (!p) {
    return -1;
  }
  ++g_exit_calls;
  return 0;
}

int processor_start_from_user(void *p) {
  if (!p) {
    return -1;
  }
  ++g_start_calls;
  return 0;
}
}  // extern "C"

#include "BootResetCore.h"
#include "ZizhanPowerInjectPlan.h"
#include "ZizhanVolumeInjectPlan.h"
#include "ZizhanThermalPolicy.h"
#include "ZizhanThermalExtended.h"
#include "ZizhanSleepPlan.h"
#include "ZizhanLidPolicy.h"
#include "ZizhanDailyProfile.h"
#include "ZizhanCpuOffline.h"
#include "ZizhanOuterTouchPlan.h"
#include "ZizhanOuterNativePlan.h"

static void test_boot_reset_core() {
  struct br_found f {};
  struct br_arbiter null_arb {nullptr, nullptr, 0};
  assert(br_find(nullptr, nullptr) == 4);
  assert(br_find(nullptr, &f) == 4);
  assert(br_find(&null_arb, &f) == 4);
  assert(br_wait(nullptr) == 3);

  std::vector<uint32_t> core(0x3000u / 4u, 0u);
  std::vector<uint32_t> cnfg(0x4000u / 4u, 0u);
  struct br_arbiter arb {core.data(), cnfg.data(), 0u};
  uint8_t val = 0u, before = 0u, after = 0u;
  assert(br_read8(nullptr, &arb, 0, BR_REBOOT_CELL, &val) == 3);
  assert(br_read8(core.data(), nullptr, 0, BR_REBOOT_CELL, &val) == 3);
  assert(br_read8(core.data(), &arb, -1, BR_REBOOT_CELL, &val) == 3);
  assert(br_read8(core.data(), &arb, 1024, BR_REBOOT_CELL, &val) == 3);
  assert(br_read8(core.data(), &arb, 0, BR_REBOOT_CELL, nullptr) == 3);
  assert(br_write8(nullptr, 0, BR_REBOOT_CELL, 2u) == 3);
  assert(br_write8(core.data(), -5, BR_REBOOT_CELL, 2u) == 3);
  assert(br_write8(core.data(), 2048, BR_REBOOT_CELL, 2u) == 3);
  assert(br_set_reason(core.data(), cnfg.data(), &arb, 0, BR_REBOOT_BOOTLOADER, nullptr, &after) == 13);
  assert(br_set_reason(core.data(), cnfg.data(), &arb, 0, BR_REBOOT_BOOTLOADER, &before, nullptr) == 13);

  core[0] = BR_VERSION_V7_MIN;
  core[BR_FEATURES / 4] = 8u;
  core[(BR_APID_MAP + 4u * 3u) / 4u] = (BR_SDAM_PPID << 8) | 1u;
  cnfg[(BR_CNFG_OWNER + 4u * 3u) / 4u] = 0u;
  assert(br_find(&arb, &f) == 0);
  assert(f.apid == 3 && f.owner == 0);
}

static void test_power_and_volume_inject() {
  assert(zizhan_power_standby_s(0u) == ZizhanPowerStandbyDefaultS);
  assert(zizhan_power_standby_s(1u) == ZizhanPowerStandbyMinS);
  assert(zizhan_power_standby_s(UINT32_MAX) == ZizhanPowerStandbyMaxS);
  assert(zizhan_power_inject_mode(0u, 1u) == ZizhanPowerInjectOff);
  assert(zizhan_power_inject_mode(UINT32_MAX, 1u) == ZizhanPowerInjectSkipMode);
  assert(zizhan_power_inject_mode(ZizhanPowerStandbyMode, 0u) == ZizhanPowerInjectSkipObserve);
  assert(zizhan_power_inject_mode(ZizhanPowerStandbyMode, 1u) == ZizhanPowerInjectRun);
  assert(zizhan_power_inject_gap_ms_s(ZizhanPowerStandbyMode, UINT32_MAX) == ZizhanPowerStandbyMaxS * 1000u);
  assert(zizhan_power_inject_presses(UINT32_MAX) == ZizhanPowerPressCount);

  assert(zizhan_vol_pace_step(nullptr, 1, 100u) == 0u);
  ZizhanVolPace pace {0u, 0u};
  assert(zizhan_vol_pace_step(&pace, 1, UINT32_MAX) == 1u);
  assert(zizhan_vol_pace_step(&pace, 1, UINT32_MAX) == 1u);
  assert(pace.held_ms == 0xffffu);
  assert(zizhan_vol_pace_step(&pace, 1, UINT32_MAX) == 0u);
  assert(zizhan_vol_pace_step(&pace, 0, UINT32_MAX) == 0u);
  assert(zizhan_vol_inject_mode(UINT32_MAX) == ZizhanVolInjectSkipMode);
  assert(zizhan_vol_delay_s(UINT32_MAX) == ZizhanVolDelayMaxS);
  assert(zizhan_vol_after_gap_ms(1u, UINT_MAX) == 0u);
  assert(zizhan_vol_after_gap_ms(0u, UINT_MAX) == 0u);
  assert(zizhan_vol_click_key(1u, UINT_MAX) == 0u);
}

static void test_thermal_policy_and_extended() {
  ZizhanThermalConfig cfg = zizhan_thermal_default_config();
  ZizhanThermalState st {};
  ZizhanThermalSample smp {};
  zizhan_thermal_init(nullptr);
  zizhan_thermal_init(&st);
  assert(zizhan_thermal_step(nullptr, &st, &smp) == ZizhanThermalInvalid);
  assert(zizhan_thermal_step(&cfg, nullptr, &smp) == ZizhanThermalInvalid);
  assert(zizhan_thermal_step(&cfg, &st, nullptr) == ZizhanThermalInvalid);
  assert(zizhan_thermal_time_ok(nullptr, &st, 0ull) == ZizhanThermalClockStale);
  assert(zizhan_thermal_time_ok(&cfg, nullptr, 0ull) == ZizhanThermalClockStale);

  int32_t max_mc = 0;
  int all_v = 0, any_v = 0;
  zizhan_thermal_scan(nullptr, 13u, 1, &max_mc, &all_v, &any_v);
  assert(all_v == 0 && any_v == 0 && max_mc == INT32_MIN);
  zizhan_thermal_scan(&smp, 13u, 1, nullptr, &all_v, &any_v);
  zizhan_thermal_scan_cpu_ext(nullptr, &max_mc, &all_v, &any_v);
  assert(all_v == 0 && any_v == 0);
  zizhan_thermal_scan_cpu_ext(&smp, nullptr, &all_v, &any_v);
  zizhan_thermal_scan_aux(nullptr, &max_mc, &all_v, &any_v);
  assert(all_v == 0 && any_v == 0);
  zizhan_thermal_scan_aux(&smp, nullptr, &all_v, &any_v);

  // Extreme signed critical_margin_mc (INT32_MAX / INT32_MIN) must not trigger signed overflow UB.
  cfg.clamp_step = 2u;
  cfg.critical_margin_mc = INT32_MAX;
  smp.time_us = UINT64_MAX - 10ull;
  smp.bank_valid[0] = 1u;
  smp.bank_valid[1] = 1u;
  smp.valid_mask[0] = 0xffffu;
  smp.valid_mask[1] = 0xffffu;
  smp.temp_mc[0][5] = INT32_MAX;
  smp.temp_mc[0][14] = INT32_MAX;
  assert(zizhan_thermal_step(&cfg, &st, &smp) == ZizhanThermalFresh);
  assert(st.cpu_level == 2u && st.gpu_level == 2u);

  // Backwards timestamp (UINT64_MAX - 10 -> 100) must report Stale and clear streaks without underflow.
  smp.time_us = 100ull;
  smp.temp_mc[0][5] = 40000;
  smp.temp_mc[0][14] = 40000;
  assert(zizhan_thermal_step(&cfg, &st, &smp) == ZizhanThermalStale);

  // Near-UINT64_MAX load_begin must saturate deadline_us instead of wrapping below now_us.
  ZizhanThermalLoad ld {};
  zizhan_thermal_load_begin(&ld, UINT64_MAX - 500ull, 60u);
  assert(ld.deadline_us == UINT64_MAX);
  assert(zizhan_thermal_load_step(&ld, UINT64_MAX - 100ull, 50000, 75000) == ZizhanThermalLoadRun);
  assert(zizhan_thermal_load_step(&ld, UINT64_MAX, 50000, 75000) == ZizhanThermalLoadDeadline);
  assert(zizhan_thermal_cpu_rank(20u, UINT_MAX) > 0u);
  assert(zizhan_thermal_tune(99u, 0u, 0u, 0u, nullptr) == ZizhanThermalTuneBadOutput);

  // ZizhanThermalExtended arbitration with INT32_MAX critical_margin_mc and null battery snapshot.
  ZizhanBatteryThermalConfig bcfg = zizhan_batt_thermal_default_config();
  ZizhanThermalExtState ext {};
  zizhan_thermal_ext_init(nullptr);
  zizhan_thermal_ext_init(&ext);
  assert(zizhan_thermal_ext_arbitrate(nullptr, &bcfg, &ext, &smp, nullptr, UINT64_MAX) == ZizhanThermalInvalid);
  smp.time_us = 1000000ull;
  smp.temp_mc[1][8] = 90000;  // aux video sensor >= 85C
  assert(zizhan_thermal_ext_arbitrate(&cfg, &bcfg, &ext, &smp, nullptr, UINT64_MAX) == ZizhanThermalFresh);
  assert(ext.aux_cpu_level > 0u && ext.effective_cpu_level >= ext.aux_cpu_level);
}

static void test_sleep_plan_and_lid_policy() {
  zizhan_sleep_tlmm_keep(nullptr, nullptr);
  assert(zizhan_sleep_pin_usable(UINT32_MAX) == 0);
  assert(zizhan_sleep_power_key_step(nullptr, nullptr, nullptr, 1) == 0);
  zizhan_dsi_dcs_short0_words(0x28u, nullptr);
  zizhan_dsi_dcs_dbv_words(UINT32_MAX, 1, nullptr);

  // Huge elapsed_ms (> INT64_MAX) must cleanly fail invalid instead of signed negative divide.
  ZizhanSleepPowerSummary pw = zizhan_sleep_avg_power(4000000, 3900000, 4200, 4200, UINT64_MAX);
  assert(pw.valid == 0);
  ZizhanSleepPowerSummary pw_ovf = zizhan_sleep_avg_power(4000000, 3500000, INT32_MAX, INT32_MAX, 5000ull);
  assert(pw_ovf.valid == 0);
  ZizhanSleepPowerSummary pw_ok = zizhan_sleep_avg_power(4000000, 3990000, 4000, 4000, 3600000ull);
  assert(pw_ok.valid == 1 && pw_ok.delta_uah == 10000 && pw_ok.avg_ma == -10 && pw_ok.avg_mw == 40);

  // Unknown enum values return safe strings.
  assert(std::strcmp(zizhan_sleep_wake_name(999u, -99), "none") == 0);
  assert(std::strcmp(zizhan_sleep_abort_name(999), "none") == 0);
  assert(zizhan_rtc_continuous_sec(UINT64_MAX, 0ull, nullptr) == 0);
  uint64_t sec = 0ull;
  assert(zizhan_rtc_continuous_sec(UINT64_MAX, 19200000ull, &sec) == 1 && sec > 0ull);
  assert(zizhan_autosleep_step_idle_seconds(1, 0, 0, 0, 0, UINT32_MAX) == UINT32_MAX);
  assert(zizhan_snprintf_advance(100u, 16u, INT_MAX) == 100u);
  assert(zizhan_snprintf_advance(0u, 16u, -1) == 0u);

  // LidPolicy: backwards clock, UINT64_MAX, invalid display state, invalid Action enum.
  assert(zizhan_lid::decide(true, true, 1, 100ull, true, 5000ull) == zizhan_lid::Action::SkipCooldown);
  assert(zizhan_lid::decide(true, true, 1, UINT64_MAX, true, UINT64_MAX - 10ull) == zizhan_lid::Action::SkipCooldown);
  assert(zizhan_lid::decide(true, true, -1, UINT64_MAX, false, 0ull) == zizhan_lid::Action::None);
  assert(zizhan_lid::decide(true, true, 99, UINT64_MAX, false, 0ull) == zizhan_lid::Action::None);
  assert(std::strcmp(zizhan_lid::name(static_cast<zizhan_lid::Action>(255u)), "none") == 0);
}

static void test_daily_profile_and_cpu_offline() {
  uint32_t out = 77u;
  assert(!zizhan_daily::arg(nullptr, &out, 1u));
  assert(!zizhan_daily::arg("zizhan_test_key", nullptr, 1u));
  g_has_daily_arg = false;
  g_has_custom_arg = false;
  assert(zizhan_daily::arg("zizhan_test_key", &out, 42u) && out == 42u);
  g_has_daily_arg = true;
  g_daily_arg_val = 0u;
  out = 77u;
  assert(!zizhan_daily::arg("zizhan_test_key", &out, 42u) && out == 77u);
  g_has_custom_arg = true;
  g_custom_arg_val = 99u;
  assert(zizhan_daily::arg("zizhan_test_key", &out, 42u) && out == 99u);

  // ZizhanCpuOffline::apply with backwards clock (t0=1e9, t1=5e8) must not underflow.
  g_fake_time_idx = 0u;
  g_exit_calls = 0;
  g_start_calls = 0;
  zizhan_cpu_offline::gLock = nullptr;
  zizhan_cpu_offline::gOffline = 0u;
  zizhan_cpu_offline::prepare_system_sleep();  // null gLock safe no-op
  zizhan_cpu_offline::finish_system_wake();    // null gLock safe no-op
  g_has_daily_arg = false;
  zizhan_cpu_offline::start();
  assert(zizhan_cpu_offline::gLock != nullptr);
  zizhan_cpu_offline::apply(true);
  assert(g_exit_calls == 6 && zizhan_cpu_offline::gOffline == 0xfcu);
  zizhan_cpu_offline::prepare_system_sleep();  // restores offline CPUs before system sleep
  assert(g_start_calls == 6 && zizhan_cpu_offline::gOffline == 0u);
  zizhan_cpu_offline::finish_system_wake();
}

static void test_outer_touch_and_native_plans() {
  zizhan_outer_touch::Tracker tr {};
  uint32_t ox = 0u, oy = 0u;
  assert(!zizhan_outer_touch::map_mode_point(tr, zizhan_outer_touch::MapMode::DesktopViewport, 0u, 0u, true, nullptr, &oy));
  assert(!zizhan_outer_touch::map_mode_point(tr, zizhan_outer_touch::MapMode::DesktopViewport, 0u, 0u, true, &ox, nullptr));

  // Extreme max_y=UINT32_MAX must not wrap band_hi in 32-bit arithmetic.
  tr.max_x = UINT32_MAX;
  tr.max_y = UINT32_MAX;
  (void)zizhan_outer_touch::map_mode_point(tr, zizhan_outer_touch::MapMode::DesktopFull1to1, UINT32_MAX, UINT32_MAX, false, &ox, &oy);
  assert(ox <= zizhan_outer_touch::kNormMax && oy <= zizhan_outer_touch::kNormMax);

  // Near-UINT64_MAX double-tap timestamp must not wrap last_tap_ms + kDoubleTapMinMs.
  tr = zizhan_outer_touch::Tracker{};
  tr.last_tap_ms = UINT64_MAX - 5ull;
  uint8_t ev_down[8] = {0x13u, 0x01u, 0x00u, 0x10u, 0x00u, 0x20u, 0x00u, 0x00u};
  uint8_t ev_up[8] = {0x33u, 0x01u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u};
  (void)zizhan_outer_touch::step(tr, ev_down, zizhan_outer_touch::MapMode::ClockWakeOnly, UINT64_MAX - 2ull);
  auto sr = zizhan_outer_touch::step(tr, ev_up, zizhan_outer_touch::MapMode::ClockWakeOnly, UINT64_MAX);
  assert(!sr.toggle_desktop);

  // Backwards clock on touch release must not underflow held time.
  (void)zizhan_outer_touch::step(tr, ev_down, zizhan_outer_touch::MapMode::ClockWakeOnly, 5000ull);
  (void)zizhan_outer_touch::step(tr, ev_up, zizhan_outer_touch::MapMode::ClockWakeOnly, 1000ull);

  // Extreme calendar_utc8(UINT64_MAX) must not overflow int64_t.
  auto cal = zizhan_outer_touch::calendar_utc8(UINT64_MAX);
  assert(cal.year == 9999u || cal.year == 10000u);
  assert(cal.month >= 1u && cal.month <= 12u);

  // blit_1to1_crop_bgra with crop_x0=UINT32_MAX must clamp to centered crop instead of wrapping.
  std::vector<uint8_t> src(size_t(zizhan_outer_touch::kPanelW) * 4u * 2u, 0x5au);
  std::vector<uint8_t> dst(size_t(zizhan_outer_touch::kPanelW) * 4u * zizhan_outer_touch::kPanelH, 0u);
  assert(zizhan_outer_touch::blit_1to1_crop_bgra(
      src.data(), zizhan_outer_touch::kPanelW * 4u, zizhan_outer_touch::kPanelW, 2u,
      UINT32_MAX, dst.data(), zizhan_outer_touch::kPanelW * 4u, zizhan_outer_touch::kFullY0) == 2u);
  // Stride wrap attack: src_w = 0x40000001u (src_w * 4 wraps to 4) must be rejected.
  assert(zizhan_outer_touch::blit_2to1_bgra(
      src.data(), 64u, 0x40000001u, 2u, dst.data(), zizhan_outer_touch::kPanelW * 4u,
      zizhan_outer_touch::kDesktopY0) == 0u);
  assert(zizhan_outer_touch::blit_1to1_crop_bgra(
      src.data(), 64u, 0x40000001u, 2u, 0u, dst.data(), zizhan_outer_touch::kPanelW * 4u,
      zizhan_outer_touch::kFullY0) == 0u);

  // ZizhanOuterNativePlan: viewport wrap attack (vx=100, vw=UINT32_MAX) and extreme max_x/panel_w.
  uint32_t nx = 0u, ny = 0u;
  assert(zizhan_outer_native_touch_norm_viewport(
      5000u, 10000u, 10800u, 25200u, 1080u, 2520u,
      100u, 100u, UINT32_MAX, UINT32_MAX, &nx, &ny) == 1);
  assert(nx <= 65535u && ny <= 65535u);
  assert(zizhan_outer_native_touch_norm_viewport(
      UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX,
      100u, 100u, UINT32_MAX - 100u, UINT32_MAX - 100u, &nx, &ny) == 1);
  assert(nx == 65535u && ny == 65535u);
  assert(zizhan_outer_native_touch_norm(0u, 0u, 0u, 0u, &nx, &ny) == 0);
  assert(zizhan_outer_native_touch_norm(0u, 0u, 100u, 100u, nullptr, &ny) == 0);

  // Stride wrap attack on native blits.
  assert(zizhan_outer_native_blit_swap_bgra(
      src.data(), 64u, 0x40000001u, 2u, nullptr,
      dst.data(), zizhan_outer_touch::kPanelW * 4u, 1080u, 2520u, nullptr,
      256u, 0, nullptr, nullptr, nullptr, nullptr) == 0u);
  assert(zizhan_outer_native_blit_1to1_bgra(
      src.data(), 64u, 0x40000001u, 2u,
      dst.data(), zizhan_outer_touch::kPanelW * 4u, 1080u, 2520u, 256u) == 0u);

  // Invalid mode/timing IDs and packed viewport saturation.
  assert(zizhan_outer_native_validate_digital_mode(1u, 1u, 99u) == 0);
  assert(zizhan_outer_native_mode_dims(1u, 99u, 2160u, 1916u, &nx, &ny) == 0);
  assert(zizhan_outer_native_o3_should_reload(99u, 1u, 2u) == 0);
  const uint64_t pk = zizhan_outer_native_pack_viewport(UINT32_MAX, UINT32_MAX, UINT32_MAX, UINT32_MAX);
  uint32_t ux = 0u, uy = 0u, uw = 0u, uh = 0u;
  zizhan_outer_native_unpack_viewport(pk, &ux, &uy, &uw, &uh);
  assert(ux == 0xffffu && uy == 0xffffu && uw == 0xffffu && uh == 0xffffu);
  zizhan_outer_native_unpack_viewport(pk, nullptr, nullptr, nullptr, nullptr);
}

int main() {
  test_boot_reset_core();
  test_power_and_volume_inject();
  test_thermal_policy_and_extended();
  test_sleep_plan_and_lid_policy();
  test_daily_profile_and_cpu_offline();
  test_outer_touch_and_native_plans();
  std::printf("armdt-platform-headers-asan: PASS (11 headers, ASan/UBSan boundary suite)\n");
  return 0;
}
"""


def pick_cxx() -> str:
    env_cxx = os.environ.get("CXX")
    if env_cxx:
        return env_cxx
    if shutil.which("clang++"):
        return "clang++"
    return "c++"


def main() -> int:
    cxx = pick_cxx()
    with tempfile.TemporaryDirectory(prefix="zizhan-armdt-asan-") as td:
        tpath = Path(td)
        stub_inc = tpath / "stubs"
        (stub_inc / "pexpert").mkdir(parents=True)
        (stub_inc / "IOKit").mkdir(parents=True)
        (stub_inc / "kern").mkdir(parents=True)
        (stub_inc / "pexpert/pexpert.h").write_text(STUB_PEXPERT, encoding="utf-8")
        (stub_inc / "IOKit/IOLib.h").write_text(STUB_IOLIB, encoding="utf-8")
        (stub_inc / "kern/thread.h").write_text(STUB_THREAD, encoding="utf-8")

        src = tpath / "test_armdt_headers.cpp"
        exe = tpath / "test_armdt_headers"
        src.write_text(CPP_TEST, encoding="utf-8")

        cmd = [
            cxx,
            "-std=c++17",
            "-O1",
            "-g",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Werror=misleading-indentation",
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=undefined",
            f"-I{ARM_DT}",
            f"-I{stub_inc}",
            str(src),
            "-o",
            str(exe),
        ]
        subprocess.run(cmd, check=True, timeout=60)
        res = subprocess.run([str(exe)], check=True, text=True, capture_output=True, timeout=30)
        print(res.stdout, end="")
        if res.stderr:
            print(res.stderr, end="", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
