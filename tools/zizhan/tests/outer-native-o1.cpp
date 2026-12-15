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
   * suppresses legacy 1:1-full/2:1 cover_desktop_worker blit unconditionally (Phase 71 race fix)
   * so dispext0 swap #1 never races legacy letterbox writes; keeps clock/touch fallback until frame #1 */
  assert(zizhan_outer_native_is_o2_active(2u, 0u) == 0);
  assert(zizhan_outer_native_allow_stray_inner_sleep(2u) == 0);
  assert(zizhan_outer_native_skip_legacy_clock_on_wake(2u, 0u) == 0);
  assert(zizhan_outer_native_suppress_legacy_blit(2u, 1u, 0u) == 1);
  assert(zizhan_outer_native_suppress_legacy_blit(2u, 2u, 0u) == 1);
  assert(zizhan_outer_native_use_direct_touch(2u, 1u, 0u) == 0);
  /* Default OFF (cfg=0) and O-1 (cfg=1) suppress_legacy_blit invariants remain 100% untouched */
  assert(zizhan_outer_native_suppress_legacy_blit(0u, 1u, 0u) == 0);
  assert(zizhan_outer_native_suppress_legacy_blit(0u, 2u, 0u) == 0);
  assert(zizhan_outer_native_suppress_legacy_blit(1u, 1u, 10u) == 0);
  assert(zizhan_outer_native_suppress_legacy_blit(1u, 2u, 0u) == 0);
  assert(zizhan_outer_native_suppress_legacy_blit(1u, 2u, 1u) == 1);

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

  /* 9. ZizhanHallProbe fold-close direct-desktop guard (prevents Action::PressSleep bounce in O-2/O-3) */
  assert(zizhan_outer_native_use_direct_desktop(0u, 0u) == 0);
  assert(zizhan_outer_native_use_direct_desktop(0u, 1u) == 1);
  assert(zizhan_outer_native_use_direct_desktop(1u, 0u) == 0);
  assert(zizhan_outer_native_use_direct_desktop(1u, 1u) == 1);
  assert(zizhan_outer_native_use_direct_desktop(2u, 0u) == 1);
  assert(zizhan_outer_native_use_direct_desktop(3u, 0u) == 1);

  /* 10. O-2 dispext0 SWAP_SOURCE / SWAP_DEST viewport presentation (full 1080x2520, GPU-cloned 1080x958@y781, and 2:1 box-filter) */
  {
    const uint32_t pw = 8u, ph = 10u, pstride = 32u;
    std::vector<uint8_t> panel(ph * pstride, 0x77u);
    /* Case A: CAWindowServer GPU-cloned centered viewport (8x4 -> dst {0, 3, 8, 4}) */
    std::vector<uint8_t> clone_src(4u * 32u, 0u);
    for (uint32_t y = 0u; y < 4u; ++y) {
      uint32_t *r = reinterpret_cast<uint32_t *>(clone_src.data() + y * 32u);
      for (uint32_t x = 0u; x < 8u; ++x) {
        r[x] = 0xff604020u;
      }
    }
    const int32_t srect_clone[4] = {0, 0, 8, 4};
    const int32_t drect_clone[4] = {0, 3, 8, 4};
    uint32_t vx = 99u, vy = 99u, vw = 0u, vh = 0u;
    uint32_t prows = zizhan_outer_native_blit_swap_bgra(
        clone_src.data(), 32u, 8u, 4u, srect_clone,
        panel.data(), pstride, pw, ph, drect_clone,
        256u, 1, &vx, &vy, &vw, &vh);
    assert(prows == 4u);
    assert(vx == 0u && vy == 3u && vw == 8u && vh == 4u);
    for (uint32_t y = 0u; y < ph; ++y) {
      const uint32_t *r = reinterpret_cast<const uint32_t *>(panel.data() + y * pstride);
      for (uint32_t x = 0u; x < pw; ++x) {
        if (y >= 3u && y < 7u) {
          assert(r[x] == 0xff604020u);
        } else {
          assert(r[x] == 0xff000000u);
        }
      }
    }
    /* Steady-state clear_margins=0 preserves existing sentinel outside [vy..vy+vh) */
    reinterpret_cast<uint32_t *>(panel.data())[0] = 0xff112233u;
    prows = zizhan_outer_native_blit_swap_bgra(
        clone_src.data(), 32u, 8u, 4u, srect_clone,
        panel.data(), pstride, pw, ph, drect_clone,
        128u, 0, &vx, &vy, &vw, &vh);
    assert(prows == 4u);
    assert(reinterpret_cast<const uint32_t *>(panel.data())[0] == 0xff112233u);
    assert(reinterpret_cast<const uint32_t *>(panel.data() + 3u * pstride)[0] == 0xff302010u);

    /* Case B: 2:1 Retina box-average fallback (16x8 -> dst {0, 3, 8, 4}) */
    std::vector<uint8_t> hi_src(8u * 64u, 0u);
    for (uint32_t y = 0u; y < 8u; ++y) {
      uint32_t *r = reinterpret_cast<uint32_t *>(hi_src.data() + y * 64u);
      for (uint32_t x = 0u; x < 16u; ++x) {
        r[x] = ((x + y) & 1u) ? 0xffc0c0c0u : 0xff404040u;
      }
    }
    const int32_t srect_hi[4] = {0, 0, 16, 8};
    prows = zizhan_outer_native_blit_swap_bgra(
        hi_src.data(), 64u, 16u, 8u, srect_hi,
        panel.data(), pstride, pw, ph, drect_clone,
        256u, 1, &vx, &vy, &vw, &vh);
    assert(prows == 4u);
    assert(reinterpret_cast<const uint32_t *>(panel.data() + 3u * pstride)[0] == 0xff808080u);
    assert(reinterpret_cast<const uint32_t *>(panel.data())[0] == 0xff000000u);

    /* Case C: negative / out-of-bounds destination clip safety */
    const int32_t drect_neg[4] = {-2, -1, 6, 4};
    prows = zizhan_outer_native_blit_swap_bgra(
        clone_src.data(), 32u, 8u, 4u, srect_clone,
        panel.data(), pstride, pw, ph, drect_neg,
        256u, 1, &vx, &vy, &vw, &vh);
    assert(prows == 3u && vx == 0u && vy == 0u && vw == 4u && vh == 3u);
    const int32_t drect_off[4] = {99, 99, 4, 4};
    assert(zizhan_outer_native_blit_swap_bgra(
               clone_src.data(), 32u, 8u, 4u, srect_clone,
               panel.data(), pstride, pw, ph, drect_off,
               256u, 1, nullptr, nullptr, nullptr, nullptr) == 0u);
  }

  /* 11. Viewport-aware outer touch normalization ({0, 0, 1080, 2520} vs {0, 781, 1080, 958}) */
  {
    uint32_t vx = 0u, vy = 0u;
    /* Full 1080x2520 external scene matches 1:1 touch norm */
    assert(zizhan_outer_native_touch_norm_viewport(
               5400u, 12600u, 10800u, 25200u, 1080u, 2520u,
               0u, 0u, 1080u, 2520u, &vx, &vy) == 1);
    assert(vx == 32768u && vy == 32768u);

    /* Centered 1080x958@y781 GPU-cloned viewport: center (540, 1260), top<=781 -> 0, bottom>=1739 -> 65535 */
    assert(zizhan_outer_native_touch_norm_viewport(
               5400u, 12600u, 10800u, 25200u, 1080u, 2520u,
               0u, 781u, 1080u, 958u, &vx, &vy) == 1);
    assert(vx == 32768u && vy == 32768u);
    assert(zizhan_outer_native_touch_norm_viewport(
               5400u, 7810u, 10800u, 25200u, 1080u, 2520u,
               0u, 781u, 1080u, 958u, &vx, &vy) == 1);
    assert(vy == 0u);
    assert(zizhan_outer_native_touch_norm_viewport(
               5400u, 6000u, 10800u, 25200u, 1080u, 2520u,
               0u, 781u, 1080u, 958u, &vx, &vy) == 1);
    assert(vy == 0u);
    assert(zizhan_outer_native_touch_norm_viewport(
               5400u, 17390u, 10800u, 25200u, 1080u, 2520u,
               0u, 781u, 1080u, 958u, &vx, &vy) == 1);
    assert(vy == 65535u);
    assert(zizhan_outer_native_touch_norm_viewport(
               5400u, 20000u, 10800u, 25200u, 1080u, 2520u,
               0u, 781u, 1080u, 958u, &vx, &vy) == 1);
    assert(vy == 65535u);
  }

  /* 12. Phase 58: O-2 sleep/blank present gate + lock-free 64-bit viewport pack/unpack */
  {
    /* Only presents when secondary_connected=1, lid_closed=1, active_view!=0, system_asleep=0 */
    assert(zizhan_outer_native_o2_can_present(1u, 1u, 3u, 0u) == 1);
    assert(zizhan_outer_native_o2_can_present(1u, 1u, 2u, 0u) == 1);
    assert(zizhan_outer_native_o2_can_present(1u, 1u, 0u, 0u) == 0); /* blanked cover */
    assert(zizhan_outer_native_o2_can_present(1u, 1u, 3u, 1u) == 0); /* system asleep */
    assert(zizhan_outer_native_o2_can_present(1u, 0u, 3u, 0u) == 0); /* unfolded */
    assert(zizhan_outer_native_o2_can_present(0u, 1u, 3u, 0u) == 0); /* dispext0 disconnected */

    /* Atomic 64-bit viewport round-trip for centered clone, full panel, and 16-bit clamp */
    uint32_t vx = 0u, vy = 0u, vw = 0u, vh = 0u;
    const uint64_t p_clone = zizhan_outer_native_pack_viewport(0u, 781u, 1080u, 958u);
    zizhan_outer_native_unpack_viewport(p_clone, &vx, &vy, &vw, &vh);
    assert(vx == 0u && vy == 781u && vw == 1080u && vh == 958u);

    const uint64_t p_full = zizhan_outer_native_pack_viewport(0u, 0u, 1080u, 2520u);
    zizhan_outer_native_unpack_viewport(p_full, &vx, &vy, &vw, &vh);
    assert(vx == 0u && vy == 0u && vw == 1080u && vh == 2520u);

    const uint64_t p_clamp = zizhan_outer_native_pack_viewport(70000u, 65536u, 100000u, 0xffffffffu);
    zizhan_outer_native_unpack_viewport(p_clamp, &vx, &vy, &vw, &vh);
    assert(vx == 0xffffu && vy == 0xffffu && vw == 0xffffu && vh == 0xffffu);
    zizhan_outer_native_unpack_viewport(p_clone, nullptr, nullptr, nullptr, nullptr);
  }

  /* 13. Phase 71: O-2 multi-fold 1:1-full residue suppression & black-clear race guard */
  {
    assert(zizhan_outer_native_o2_should_clear_black(0u, 0u) == 0);
    assert(zizhan_outer_native_o2_should_clear_black(1u, 0u) == 0);
    assert(zizhan_outer_native_o2_should_clear_black(2u, 0u) == 1);
    assert(zizhan_outer_native_o2_should_clear_black(2u, 1u) == 0);
    assert(zizhan_outer_native_o2_should_clear_black(2u, 99u) == 0);
    assert(zizhan_outer_native_o2_should_clear_black(3u, 0u) == 1);
    assert(zizhan_outer_native_o2_should_clear_black(3u, 1u) == 0);

    /* Simulate 6 fold/unfold cycles where native_frames resets to 0 on every unfold and
     * cover_desktop_worker races against dispext0 swap #1 (either worker-first or swap-first). */
    const uint32_t pw = 8u, ph = 12u, pstride = 32u;
    std::vector<uint8_t> fb(ph * pstride, 0x33u);
    std::vector<uint8_t> src(4u * 32u, 0u);
    for (uint32_t y = 0u; y < 4u; ++y) {
      uint32_t *r = reinterpret_cast<uint32_t *>(src.data() + y * 32u);
      for (uint32_t x = 0u; x < 8u; ++x) {
        r[x] = 0xff22aaeeu;
      }
    }
    const int32_t srect[4] = {0, 0, 8, 4};
    const int32_t drect[4] = {0, 4, 8, 4};
    for (int cyc = 0; cyc < 6; ++cyc) {
      /* Unfold resets native_frames=0 and native_vp_cleared=0 */
      uint32_t native_frames = 0u;
      uint32_t vp_cleared = 0u;
      /* Fold close: O-2 MUST suppress legacy 1:1-full blit immediately even at native_frames==0 */
      assert(zizhan_outer_native_suppress_legacy_blit(2u, ZIZHAN_MFB_TIMING_INNER, native_frames) == 1);
      auto clear_black = [&]() {
        if (zizhan_outer_native_o2_should_clear_black(2u, native_frames) != 0) {
          for (uint32_t y = 0u; y < ph; ++y) {
            uint32_t *r = reinterpret_cast<uint32_t *>(fb.data() + y * pstride);
            for (uint32_t x = 0u; x < pw; ++x) {
              r[x] = 0xff000000u;
            }
          }
        }
      };
      auto present_swap = [&]() {
        uint32_t vx = 0u, vy = 0u, vw = 0u, vh = 0u;
        const int need_clear = (vp_cleared == 0u) ? 1 : 0;
        const uint32_t prows = zizhan_outer_native_blit_swap_bgra(
            src.data(), 32u, 8u, 4u, srect,
            fb.data(), pstride, pw, ph, drect,
            256u, need_clear, &vx, &vy, &vw, &vh);
        assert(prows == 4u && vx == 0u && vy == 4u && vw == 8u && vh == 4u);
        vp_cleared = 1u;
        ++native_frames;
      };
      if ((cyc & 1) == 0) {
        /* Order A: cover_desktop_worker enters first, clears black, then dispext0 presents swap #1/#2 */
        clear_black();
        present_swap();
        present_swap();
      } else {
        /* Order B: dispext0 presents swap #1 first, then cover_desktop_worker enters (must NOT wipe frame #1!) */
        present_swap();
        clear_black();
        present_swap();
      }
      /* Verify active viewport is intact and top/bottom letterbox margins are 100% pure black */
      for (uint32_t y = 0u; y < ph; ++y) {
        const uint32_t *r = reinterpret_cast<const uint32_t *>(fb.data() + y * pstride);
        for (uint32_t x = 0u; x < pw; ++x) {
          if (y >= 4u && y < 8u) {
            assert(r[x] == 0xff22aaeeu);
          } else {
            assert(r[x] == 0xff000000u);
          }
        }
      }
    }
  }

  std::puts("PASS outer-native-o1");
  return 0;
}
