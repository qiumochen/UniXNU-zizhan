/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host ASan/UBSan unit tests for DU-809 / Experiment O-1 (ZizhanOuterNativePlan.h). */
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <vector>
#include "../../../drivers/ArmDTPlatform/ZizhanOuterNativePlan.h"
#define ZIZHAN_OUTER_NATIVE18_HOST_TEST 1
#include "../../../userland/zizhan-outer-native18.h"

int main() {
  /* 1. Default OFF (enabled=0): rejects all SetDigitalOutMode calls, always returns inner dims */
  assert(zizhan_outer_native_validate_digital_mode(0u, 1u, 1u) == 0);
  assert(zizhan_outer_native_validate_digital_mode(0u, 1u, 2u) == 0);
  uint32_t w = 0u, h = 0u;
  assert(zizhan_outer_native_mode_dims(0u, 1u, 2160u, 1916u, &w, &h) == 1);
  assert(w == 2160u && h == 1916u);
  assert(zizhan_outer_native_mode_dims(0u, 2u, 2160u, 1916u, &w, &h) == 1);
  assert(w == 2160u && h == 1916u);

  /* 2. Opt-in ON (enabled=1): accepts only color=1 & timing in {1, 2} */
  assert(zizhan_outer_native_validate_digital_mode(1u, 1u, 1u) == 1);
  assert(zizhan_outer_native_validate_digital_mode(1u, 1u, 2u) == 1);
  assert(zizhan_outer_native_validate_digital_mode(1u, 2u, 1u) == 0);
  assert(zizhan_outer_native_validate_digital_mode(1u, 1u, 0u) == 0);
  assert(zizhan_outer_native_validate_digital_mode(1u, 1u, 3u) == 0);

  assert(zizhan_outer_native_mode_dims(1u, 1u, 2160u, 1916u, &w, &h) == 1);
  assert(w == 2160u && h == 1916u);
  assert(zizhan_outer_native_mode_dims(1u, 2u, 2160u, 1916u, &w, &h) == 1);
  assert(w == 1080u && h == 2520u);
  assert(zizhan_outer_native_mode_dims(1u, 3u, 2160u, 1916u, &w, &h) == 0);
  assert(zizhan_outer_native_mode_dims(1u, 1u, 0u, 1916u, &w, &h) == 0);

  /* 3. Full-screen 1:1 BGRA blit with dimming and padding clamp */
  const uint32_t sw = 4u, sh = 3u, sstride = 20u;
  const uint32_t dw = 6u, dh = 5u, dstride = 24u;
  std::vector<uint8_t> src(sh * sstride, 0u);
  std::vector<uint8_t> dst(dh * dstride, 0x55u);
  for (uint32_t y = 0u; y < sh; ++y) {
    uint32_t *row = reinterpret_cast<uint32_t *>(src.data() + y * sstride);
    for (uint32_t x = 0u; x < sw; ++x) {
      row[x] = 0xff804020u;
    }
  }
  uint32_t rows = zizhan_outer_native_blit_1to1_bgra(
      src.data(), sstride, sw, sh, dst.data(), dstride, dw, dh, 256u);
  assert(rows == 3u);
  for (uint32_t y = 0u; y < dh; ++y) {
    const uint32_t *row = reinterpret_cast<const uint32_t *>(dst.data() + y * dstride);
    for (uint32_t x = 0u; x < dw; ++x) {
      if (y < sh && x < sw) {
        assert(row[x] == 0xff804020u);
      } else {
        assert(row[x] == 0xff000000u);
      }
    }
  }
  /* 50% dimming (scale_q8 = 128) */
  rows = zizhan_outer_native_blit_1to1_bgra(
      src.data(), sstride, sw, sh, dst.data(), dstride, dw, dh, 128u);
  assert(rows == 3u);
  assert(reinterpret_cast<const uint32_t *>(dst.data())[0] == 0xff402010u);
  /* Invalid stride rejected safely */
  assert(zizhan_outer_native_blit_1to1_bgra(src.data(), 8u, sw, sh, dst.data(), dstride, dw, dh, 256u) == 0u);
  assert(zizhan_outer_native_blit_1to1_bgra(nullptr, sstride, sw, sh, dst.data(), dstride, dw, dh, 256u) == 0u);

  /* 4. 1:1 physical outer touch normalization */
  uint32_t nx = 0u, ny = 0u;
  assert(zizhan_outer_native_touch_norm(0u, 0u, 10800u, 25200u, &nx, &ny) == 1);
  assert(nx == 0u && ny == 0u);
  assert(zizhan_outer_native_touch_norm(5400u, 12600u, 10800u, 25200u, &nx, &ny) == 1);
  assert(nx == 32768u && ny == 32768u);
  assert(zizhan_outer_native_touch_norm(99999u, 99999u, 10800u, 25200u, &nx, &ny) == 1);
  assert(nx == 65535u && ny == 65535u);
  assert(zizhan_outer_native_touch_norm(0u, 0u, 0u, 25200u, &nx, &ny) == 0);

  /* 5. Userland CADisplay mode picker (zizhan-outer-native18.h) */
  const ZizhanCaModeDesc modes[3] = {
      {2160u, 1916u, 2u},
      {1080u, 2520u, 2u},
      {1080u, 2520u, 3u},
  };
  assert(zizhan_outer_native18_pick_mode_index(modes, 3u, 1, 2160u, 1916u) == 0);
  assert(zizhan_outer_native18_pick_mode_index(modes, 3u, 2, 2160u, 1916u) == 2);
  assert(zizhan_outer_native18_pick_mode_index(modes, 3u, 0, 2160u, 1916u) == -1);
  assert(zizhan_outer_native18_pick_mode_index(nullptr, 3u, 2, 2160u, 1916u) == -1);
  const ZizhanCaModeDesc single[1] = {{2160u, 1916u, 2u}};
  assert(zizhan_outer_native18_pick_mode_index(single, 1u, 2, 2160u, 1916u) == -1);

  /* 6. DU-813 Experiment O-3 soft-reload policy */
  assert(zizhan_outer_native_o3_should_reload(0u, 1u, 2u) == 0);
  assert(zizhan_outer_native_o3_should_reload(1u, 1u, 2u) == 0);
  assert(zizhan_outer_native_o3_should_reload(2u, 1u, 2u) == 0);
  assert(zizhan_outer_native_o3_should_reload(2u, 2u, 1u) == 0);
  assert(zizhan_outer_native_o3_should_reload(3u, 1u, 1u) == 0);
  assert(zizhan_outer_native_o3_should_reload(3u, 2u, 2u) == 0);
  assert(zizhan_outer_native_o3_should_reload(3u, 1u, 2u) == 1);
  assert(zizhan_outer_native_o3_should_reload(3u, 2u, 1u) == 1);
  assert(zizhan_outer_native_o3_should_reload(3u, 1u, 9u) == 0);

  /* 7. DU-812 Experiment O-2 hardening (guards against O3-FAIL-01..04 & default-off zero regression) */
  /* Default OFF (cfg=0): keeps legacy cover clock, legacy stray-sleep, legacy blit, legacy touch */
  assert(zizhan_outer_native_is_o2_active(0u, 10u) == 0);
  assert(zizhan_outer_native_allow_stray_inner_sleep(0u) == 1);
  assert(zizhan_outer_native_skip_legacy_clock_on_wake(0u, 10u) == 0);
  assert(zizhan_outer_native_suppress_legacy_blit(0u, 2u, 10u) == 0);
  assert(zizhan_outer_native_use_direct_touch(0u, 2u, 10u) == 0);

  /* O-2 (cfg=2) before dispext0 presents first frame: never kills backboardd, disables stray sleep,
   * falls back cleanly to legacy blit/clock/touch until native_frames > 0 */
  assert(zizhan_outer_native_is_o2_active(2u, 0u) == 0);
  assert(zizhan_outer_native_allow_stray_inner_sleep(2u) == 0);
  assert(zizhan_outer_native_skip_legacy_clock_on_wake(2u, 0u) == 0);
  assert(zizhan_outer_native_suppress_legacy_blit(2u, 1u, 0u) == 0);
  assert(zizhan_outer_native_use_direct_touch(2u, 1u, 0u) == 0);

  /* O-2 (cfg=2) once dispext0 presents frames (primary disp0 stays at timing_id=1!):
   * suppresses legacy 2:1/1:1 blit & old-clock flash, routes 1:1 touch directly, zero backboardd kill */
  assert(zizhan_outer_native_is_o2_active(2u, 1u) == 1);
  assert(zizhan_outer_native_skip_legacy_clock_on_wake(2u, 1u) == 1);
  assert(zizhan_outer_native_suppress_legacy_blit(2u, 1u, 1u) == 1);
  assert(zizhan_outer_native_use_direct_touch(2u, 1u, 1u) == 1);

  /* O-3 (cfg=3) also suppresses stray sleep and legacy clock */
  assert(zizhan_outer_native_allow_stray_inner_sleep(3u) == 0);
  assert(zizhan_outer_native_skip_legacy_clock_on_wake(3u, 0u) == 1);
  assert(zizhan_outer_native_suppress_legacy_blit(3u, 1u, 0u) == 1);

  /* 8. Fold-close target view, rapid fold/unfold hotplug dedup, power-key & notification wake state machine */
  /* Legacy (cfg=0) and O-1 (cfg=1) preserve lock-clock default when direct_desktop=0 */
  assert(zizhan_outer_native_fold_close_target_view(0u, 0u, 3u) == 1u);
  assert(zizhan_outer_native_fold_close_target_view(0u, 1u, 3u) == 3u);
  assert(zizhan_outer_native_fold_close_target_view(1u, 0u, 3u) == 1u);
  /* O-2 (cfg=2) and O-3 (cfg=3) enter desktop directly on fold-close so dispext0 connects without old-clock flash */
  assert(zizhan_outer_native_fold_close_target_view(2u, 0u, 3u) == 3u);
  assert(zizhan_outer_native_fold_close_target_view(2u, 0u, 2u) == 2u);
  assert(zizhan_outer_native_fold_close_target_view(3u, 0u, 3u) == 3u);

  /* Rapid 20-cycle fold/unfold + duplicate signal idempotency */
  uint32_t conn = 0u;
  uint32_t emitted = 0u;
  for (int cyc = 0; cyc < 20; ++cyc) {
    uint32_t next = 0u;
    /* Fold close -> emits once; duplicate fold close -> suppressed (0) */
    assert(zizhan_outer_native_hotplug_transition(conn, ZIZHAN_MFB_TIMING_OUTER, &next) == 1);
    assert(next == 1u);
    conn = next;
    ++emitted;
    assert(zizhan_outer_native_hotplug_transition(conn, ZIZHAN_MFB_TIMING_OUTER, &next) == 0);
    assert(next == 1u);
    assert(zizhan_outer_native_o2_should_present(conn, 1u) == 1);
    assert(zizhan_outer_native_o2_should_present(conn, 0u) == 0);
    /* Fold open -> emits once; duplicate fold open -> suppressed (0) */
    assert(zizhan_outer_native_hotplug_transition(conn, ZIZHAN_MFB_TIMING_INNER, &next) == 1);
    assert(next == 0u);
    conn = next;
    ++emitted;
    assert(zizhan_outer_native_hotplug_transition(conn, ZIZHAN_MFB_TIMING_INNER, &next) == 0);
    assert(next == 0u);
    assert(zizhan_outer_native_o2_should_present(conn, 1u) == 0);
  }
  assert(emitted == 40u);

  /* Folded power-key & lock-screen notification wake matrix */
  /* Default OFF (cfg=0): blank -> clock; clock/desktop -> blank */
  assert(zizhan_outer_native_power_key_plan(0u, 0u, 0u, 0) == ZIZHAN_OUTER_PK_WAKE_CLOCK);
  assert(zizhan_outer_native_power_key_plan(0u, 1u, 0u, 0) == ZIZHAN_OUTER_PK_BLANK);
  assert(zizhan_outer_native_power_key_plan(0u, 3u, 0u, 1) == ZIZHAN_OUTER_PK_BLANK);
  /* O-2 before dispext0 frames: blank wakes clock fallback; after frames: blank wakes desktop directly */
  assert(zizhan_outer_native_power_key_plan(2u, 0u, 0u, 0) == ZIZHAN_OUTER_PK_WAKE_CLOCK);
  assert(zizhan_outer_native_power_key_plan(2u, 0u, 5u, 0) == ZIZHAN_OUTER_PK_WAKE_DESKTOP);
  /* O-2 with dispext0 active & display asleep (e.g. after lock notification dim): wakes display without blanking */
  assert(zizhan_outer_native_power_key_plan(2u, 3u, 5u, 0) == ZIZHAN_OUTER_PK_WAKE_DISPLAY_ONLY);
  /* O-2 with dispext0 active & display awake: power-key blanks cover cleanly */
  assert(zizhan_outer_native_power_key_plan(2u, 3u, 5u, 1) == ZIZHAN_OUTER_PK_BLANK);
  /* O-3 always skips legacy clock */
  assert(zizhan_outer_native_power_key_plan(3u, 0u, 0u, 0) == ZIZHAN_OUTER_PK_WAKE_DESKTOP);
  assert(zizhan_outer_native_power_key_plan(3u, 3u, 0u, 0) == ZIZHAN_OUTER_PK_WAKE_DISPLAY_ONLY);
  assert(zizhan_outer_native_power_key_plan(3u, 3u, 0u, 1) == ZIZHAN_OUTER_PK_BLANK);

  std::puts("PASS outer-native-o1");
  return 0;
}
