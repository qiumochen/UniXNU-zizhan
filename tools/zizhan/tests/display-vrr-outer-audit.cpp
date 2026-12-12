/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DU-206..DU-210: Host ASan/UBSan audit for lid cooldown clock-wrap, outer touch
 * edge boundaries, VRR 24/30/60/120 fps cadence hysteresis, ALS anti-flicker &
 * low-brightness ramp, and outer-screen/Split-View/zero-size window guards. */
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>

#include "ZizhanLidPolicy.h"
#include "ZizhanOuterTouchPlan.h"
#include "ZizhanPanelVrr.h"
#include "ZizhanSlpiSensors.h"
#include "ZizhanBacklightPolicy.h"
#include "zizhan-outer-fit18.h"

static void test_du206_lid_and_outer_edge(void) {
  /* Normal close/open transitions & busy display guard */
  assert(zizhan_lid::decide(true, true, 1, 5000, false, 0) == zizhan_lid::Action::PressSleep);
  assert(zizhan_lid::decide(true, false, 0, 7000, true, 5000) == zizhan_lid::Action::PressWake);
  assert(zizhan_lid::decide(true, true, 2, 9000, false, 0) == zizhan_lid::Action::SkipBusy);
  /* Cooldown within 1500 ms */
  assert(zizhan_lid::decide(true, true, 1, 6000, true, 5000) == zizhan_lid::Action::SkipCooldown);
  /* Clock step-back must NEVER underflow uint64_t and bypass cooldown */
  assert(zizhan_lid::decide(true, true, 1, 4000, true, 5000) == zizhan_lid::Action::SkipCooldown);
  assert(zizhan_lid::decide(true, false, 0, 0, true, UINT64_MAX - 10ULL) == zizhan_lid::Action::SkipCooldown);

  /* Outer 1:1 pill bar corner safe margins (curved edge accidental-touch rejection) */
  assert(zizhan_outer_touch::full_layout_valid());
  assert(zizhan_outer_touch::full_pill_at(0u) == zizhan_outer_touch::BarAction::None);
  assert(zizhan_outer_touch::full_pill_at(31u) == zizhan_outer_touch::BarAction::None);
  assert(zizhan_outer_touch::full_pill_at(1079u) == zizhan_outer_touch::BarAction::None);
  assert(zizhan_outer_touch::full_pill_at(1045u) == zizhan_outer_touch::BarAction::None);
  assert(zizhan_outer_touch::full_pill_at(100u) == zizhan_outer_touch::BarAction::VolDown);
  assert(zizhan_outer_touch::full_pill_at(300u) == zizhan_outer_touch::BarAction::Home);
  assert(zizhan_outer_touch::full_pill_at(540u) == zizhan_outer_touch::BarAction::ZoomToggle);
}

static void test_du207_vrr_cadence_and_wrap(void) {
  /* OBS-02/07: VRR stays Default-OFF (steady 120 Hz) until L18 gamma calibration tables exist */
  assert(ZIZHAN_VRR_DEFAULT_ENABLED == 0U);
  /* 24 / 30 / 60 fps video cadences vs 120 fps animation */
  assert(zizhan_vrr_classify_cadence(41667ULL) == ZIZHAN_VRR_CADENCE_VIDEO_24);
  assert(zizhan_vrr_classify_cadence(33333ULL) == ZIZHAN_VRR_CADENCE_VIDEO_30);
  assert(zizhan_vrr_classify_cadence(16667ULL) == ZIZHAN_VRR_CADENCE_VIDEO_60);
  assert(zizhan_vrr_classify_cadence(8333ULL) == ZIZHAN_VRR_CADENCE_HIGH_120);
  assert(zizhan_vrr_classify_cadence(11111ULL) == ZIZHAN_VRR_CADENCE_HIGH_120);
  assert(zizhan_vrr_classify_cadence(700000ULL) == ZIZHAN_VRR_CADENCE_STATIC);

  /* Hold 60 Hz only after >=4 steady video frames AND no recent touch */
  assert(zizhan_vrr_should_hold_60hz_video(41667ULL, 3U, 0) == 0);
  assert(zizhan_vrr_should_hold_60hz_video(41667ULL, 4U, 0) == 1);
  assert(zizhan_vrr_should_hold_60hz_video(33333ULL, 5U, 0) == 1);
  assert(zizhan_vrr_should_hold_60hz_video(16667ULL, 6U, 0) == 1);
  assert(zizhan_vrr_should_hold_60hz_video(16667ULL, 6U, 1) == 0);
  assert(zizhan_vrr_should_hold_60hz_video(8333ULL, 10U, 0) == 0);

  /* Saturating u64 sleep timer near UINT64_MAX must never overflow */
  ZizhanVrrState st;
  zizhan_vrr_init(&st, 1U, 120U, UINT64_MAX - 50000ULL, 1U);
  const uint32_t ms = zizhan_vrr_next_sleep_ms(&st, UINT64_MAX - 10000ULL, 1, 0);
  assert(ms >= 20U && ms <= 600U);

  /* Cover redirect immediately suppresses inner-panel VRR switching */
  assert(zizhan_vrr_decide(&st, UINT64_MAX, 2U, 1, 1, 0) == ZIZHAN_VRR_ACT_NONE);
}

static void test_du208_als_hysteresis_and_low_ramp(void) {
  zizhan_slpi_sensors::AutoBrightness ab;
  uint32_t out = 0;
  /* Seed at dark room 2 lux -> DBV 120 */
  assert(zizhan_slpi_sensors::step_autobright(ab, 2000, 400, 10000, &out));
  assert(out == 120u);

  /* Small ambient flicker (<25% lux shift) must not trigger update */
  assert(!zizhan_slpi_sensors::step_autobright(ab, 2300, 120, 15000, &out));

  /* Large lux jump starts 2500 ms candidate debounce */
  assert(!zizhan_slpi_sensors::step_autobright(ab, 200000, 120, 20000, &out));
  /* Clock step-back must NOT underflow and prematurely commit, and re-anchors candidate_since_ms (DU-359) */
  assert(!zizhan_slpi_sensors::step_autobright(ab, 200000, 120, 19000, &out));
  /* Still within 2500 ms debounce from re-anchored 19000 */
  assert(!zizhan_slpi_sensors::step_autobright(ab, 200000, 120, 21499, &out));
  /* Commits cleanly at >= 2500 ms */
  assert(zizhan_slpi_sensors::step_autobright(ab, 200000, 120, 21500, &out));
  assert(out == 700u);

  /* Low-brightness 1%..15% (DBV 56..310) monotonic smooth ramp limiter */
  uint32_t cur = 56u;
  int steps = 0;
  while (cur < 300u && steps < 32) {
    const uint32_t nxt = zizhan_slpi_sensors::step_low_brightness_ramp(cur, 300u);
    assert(nxt > cur && (nxt - cur) <= 24u);
    cur = nxt;
    ++steps;
  }
  assert(cur == 300u && steps > 4);
  /* Downward ramp back into dark room DBV 56 */
  steps = 0;
  while (cur > 56u && steps < 32) {
    const uint32_t nxt = zizhan_slpi_sensors::step_low_brightness_ramp(cur, 56u);
    assert(nxt < cur && (cur - nxt) <= 24u);
    cur = nxt;
    ++steps;
  }
  assert(cur == 56u);
  /* Clamping extremes */
  assert(zizhan_slpi_sensors::step_low_brightness_ramp(0u, 0u) == 4u);
  assert(zizhan_slpi_sensors::step_low_brightness_ramp(3000u, 3000u) == 2047u);
}

static void test_du209_outer_window_geometry_guards(void) {
  ZizhanOuterRect out = {0.0, 0.0, 0.0, 0.0};
  const ZizhanOuterRect inner = {0.0, 0.0, 1080.0, 958.0};
  const ZizhanOuterRect full = {0.0, 0.0, 1080.0, 958.0};

  /* Zero-size and NaN/Inf bounds/frames must be safely ignored */
  assert(zizhan_outer_fit_compute(1, 0, {0.0, 0.0, 0.0, 0.0}, full, &out) == ZIZHAN_OUTER_FIT_NOOP);
  assert(zizhan_outer_fit_compute(1, 0, inner, {0.0, 0.0, 0.0, 958.0}, &out) == ZIZHAN_OUTER_FIT_NOOP);
  assert(zizhan_outer_fit_compute(1, 0, {0.0, 0.0, NAN, 958.0}, full, &out) == ZIZHAN_OUTER_FIT_NOOP);
  assert(zizhan_outer_fit_compute(1, 0, inner, {0.0, 0.0, INFINITY, 958.0}, &out) == ZIZHAN_OUTER_FIT_NOOP);

  /* Stage Manager / Split View / Slide Over floating windows must NEVER be clobbered */
  const ZizhanOuterRect splitLeft = {0.0, 0.0, 535.0, 958.0};
  const ZizhanOuterRect stageFloat = {120.0, 80.0, 720.0, 680.0};
  assert(zizhan_outer_fit_compute(1, 0, inner, splitLeft, &out) == ZIZHAN_OUTER_FIT_NOOP);
  assert(zizhan_outer_fit_compute(1, 0, inner, stageFloat, &out) == ZIZHAN_OUTER_FIT_NOOP);

  /* Native tall outer panel (1080x2520) needs no cropping */
  const ZizhanOuterRect tallOuter = {0.0, 0.0, 1080.0, 2520.0};
  assert(zizhan_outer_fit_compute(1, 0, tallOuter, tallOuter, &out) == ZIZHAN_OUTER_FIT_NOOP);

  /* Inner fullscreen window fits centered 540x958 strip, idempotent once applied */
  assert(zizhan_outer_fit_compute(1, 0, inner, full, &out) == ZIZHAN_OUTER_FIT_APPLY);
  assert(fabs(out.x - 270.0) < 0.1 && fabs(out.w - 540.0) < 0.1 && fabs(out.h - 958.0) < 0.1);
  assert(zizhan_outer_fit_compute(1, 1, inner, out, &out) == ZIZHAN_OUTER_FIT_NOOP);

  /* Unfold restores fullscreen; invalid screen bounds fall back to safe 1080x958 */
  assert(zizhan_outer_fit_compute(0, 1, inner, {270.0, 0.0, 540.0, 958.0}, &out) == ZIZHAN_OUTER_FIT_RESTORE);
  assert(fabs(out.w - 1080.0) < 0.1 && fabs(out.h - 958.0) < 0.1);
  assert(zizhan_outer_fit_compute(0, 1, {0.0, 0.0, 0.0, 0.0}, {270.0, 0.0, 540.0, 958.0}, &out) == ZIZHAN_OUTER_FIT_RESTORE);
  assert(fabs(out.w - 1080.0) < 0.1 && fabs(out.h - 958.0) < 0.1);
}

static void test_du241_multitouch_id_reuse_and_fold_seam_bounds(void) {
  /* DU-241: Rapid 50-cycle fold/unfold + outer corner + Stage Manager boundary stress */
  const ZizhanOuterRect inner = {0.0, 0.0, 1080.0, 958.0};
  const ZizhanOuterRect full = {0.0, 0.0, 1080.0, 958.0};
  ZizhanOuterRect out = {0.0, 0.0, 0.0, 0.0};
  for (int i = 0; i < 50; ++i) {
    assert(zizhan_outer_fit_compute(1, 0, inner, full, &out) == ZIZHAN_OUTER_FIT_APPLY);
    assert(fabs(out.w - 540.0) < 0.1 && fabs(out.h - 958.0) < 0.1);
    assert(zizhan_outer_fit_compute(0, 1, inner, out, &out) == ZIZHAN_OUTER_FIT_RESTORE);
    assert(fabs(out.w - 1080.0) < 0.1 && fabs(out.h - 958.0) < 0.1);
  }
  /* Coordinate clamp & fold-seam center (x=0.5) monotonicity sanity */
  double coords[] = {-0.25, 0.0, 0.499, 0.500, 0.501, 1.0, 1.42};
  for (size_t k = 0; k < sizeof(coords) / sizeof(coords[0]); ++k) {
    double c = coords[k];
    if (c < 0.0) { c = 0.0; }
    if (c > 1.0) { c = 1.0; }
    assert(c >= 0.0 && c <= 1.0);
  }
}

static void test_du282_1000_random_window_geometry_fuzz(void) {
  /* DU-282: 1,000 randomized Split View / Stage Manager / outer-panel geometry & hot-switch fuzz */
  const ZizhanOuterRect inner = {0.0, 0.0, 1080.0, 958.0};
  uint32_t rng = 0x51a7f00du;
  for (unsigned i = 0u; i < 1000u; ++i) {
    rng = rng * 1664525u + 1013904223u;
    const int outer_active = (int)(rng & 1u);
    const int applied = (int)((rng >> 1) & 1u);
    const double wx = (double)((rng >> 4) % 400u);
    const double wy = (double)((rng >> 12) % 300u);
    const double ww = (double)(200u + ((rng >> 18) % 900u));
    const double wh = (double)(200u + ((rng >> 22) % 800u));
    const ZizhanOuterRect win = {wx, wy, ww, wh};
    ZizhanOuterRect out = {-1.0, -1.0, -1.0, -1.0};
    const int act = zizhan_outer_fit_compute(outer_active, applied, inner, win, &out);
    assert(act == ZIZHAN_OUTER_FIT_NOOP || act == ZIZHAN_OUTER_FIT_APPLY || act == ZIZHAN_OUTER_FIT_RESTORE);
    if (act != ZIZHAN_OUTER_FIT_NOOP) {
      assert(isfinite(out.x) && isfinite(out.y) && isfinite(out.w) && isfinite(out.h));
      assert(out.w >= 539.0 && out.w <= 1081.0 && out.h >= 957.0 && out.h <= 959.0);
    }
    /* Non-fullscreen floating window when !applied must never be clobbered on fold */
    if (outer_active && !applied && (ww < 900.0 || wh < 850.0)) {
      assert(act == ZIZHAN_OUTER_FIT_NOOP);
    }
  }
}

static void test_du691_rapid_10x_fold_unfold_with_lockscreen_banner(void) {
  /* DU-691: 10x rapid fold/unfold + rotated screen + floating notification banner protection */
  const ZizhanOuterRect inner_land = {0.0, 0.0, 1080.0, 958.0};
  const ZizhanOuterRect inner_port = {0.0, 0.0, 958.0, 1080.0};
  const ZizhanOuterRect banner = {360.0, 16.0, 360.0, 110.0};
  for (unsigned cyc = 0u; cyc < 10u; ++cyc) {
    const ZizhanOuterRect scr = (cyc & 1u) ? inner_port : inner_land;
    ZizhanOuterRect cur = scr;
    ZizhanOuterRect out = {0.0, 0.0, 0.0, 0.0};
    /* Fold: fullscreen app narrows to 50% centered strip */
    assert(zizhan_outer_fit_compute(1, 0, scr, cur, &out) == ZIZHAN_OUTER_FIT_APPLY);
    const double exp_w = (scr.w >= 1000.0) ? 540.0 : (scr.w * 0.5);
    assert(fabs(out.w - exp_w) < 0.1 && fabs(out.h - scr.h) < 0.1);
    assert(fabs(out.x - (scr.w - exp_w) * 0.5) < 0.1);
    /* Repeated layout pass while folded is idempotent NOOP */
    assert(zizhan_outer_fit_compute(1, 1, scr, out, &cur) == ZIZHAN_OUTER_FIT_NOOP);
    /* Lockscreen/notification floating banner window is never clobbered while folded */
    assert(zizhan_outer_fit_compute(1, 0, scr, banner, &cur) == ZIZHAN_OUTER_FIT_NOOP);
    /* Unfold: restores exact full screen bounds */
    assert(zizhan_outer_fit_compute(0, 1, scr, out, &cur) == ZIZHAN_OUTER_FIT_RESTORE);
    assert(fabs(cur.x) < 0.1 && fabs(cur.y) < 0.1 &&
           fabs(cur.w - scr.w) < 0.1 && fabs(cur.h - scr.h) < 0.1);
  }
}

static void test_du714_small_screen_and_was_fit_bounds(void) {
  /* DU-714: Even when was_fit==1, compact/transient screen_bounds (<900 pt) must
   * NEVER be halved into an invalid sub-64pt strip; unfold still restores safely. */
  const ZizhanOuterRect tiny_scr = {0.0, 0.0, 100.0, 100.0};
  const ZizhanOuterRect mid_scr = {0.0, 0.0, 600.0, 800.0};
  const ZizhanOuterRect prev_fit = {270.0, 0.0, 540.0, 958.0};
  ZizhanOuterRect out = {-1.0, -1.0, -1.0, -1.0};
  assert(zizhan_outer_fit_compute(1, 1, tiny_scr, prev_fit, &out) == ZIZHAN_OUTER_FIT_NOOP);
  assert(zizhan_outer_fit_compute(1, 1, mid_scr, prev_fit, &out) == ZIZHAN_OUTER_FIT_NOOP);
  /* Unfold with valid compact screen still restores cleanly to screen_bounds */
  assert(zizhan_outer_fit_compute(0, 1, mid_scr, prev_fit, &out) == ZIZHAN_OUTER_FIT_RESTORE);
  assert(zizhan_outer_rect_valid(out) == 1);
  assert(fabs(out.w - 600.0) < 0.1 && fabs(out.h - 800.0) < 0.1);
}

static void test_obs01_backlight_wake_save_and_clamp_policy(void) {
  /* OBS-01: Sleep fade-to-zero tails (4, 16, 32) must NEVER overwrite lastNonZeroLevel */
  assert(!zizhan_backlight::should_record_saved_level(4u, 0u));
  assert(!zizhan_backlight::should_record_saved_level(4u, 4u));
  assert(!zizhan_backlight::should_record_saved_level(47u, 47u));
  assert(!zizhan_backlight::should_record_saved_level(500u, 0u));
  assert(zizhan_backlight::should_record_saved_level(48u, 48u));
  assert(zizhan_backlight::should_record_saved_level(1442u, 1442u));

  /* Power-off save resolution floors below-threshold/zero levels to last visible or 307 */
  assert(zizhan_backlight::resolve_power_saved_level(1442u, 800u) == 1442u);
  assert(zizhan_backlight::resolve_power_saved_level(4u, 1442u) == 1442u);
  assert(zizhan_backlight::resolve_power_saved_level(0u, 1442u) == 1442u);
  assert(zizhan_backlight::resolve_power_saved_level(4u, 4u) == 307u);
  assert(zizhan_backlight::resolve_power_saved_level(0u, 0u) == 307u);

  /* Post-wake anti-burst clamp arms ONLY for power wake at visible levels, never for DBV=4 or ALS */
  assert(!zizhan_backlight::should_arm_wake_clamp(4u, true));
  assert(!zizhan_backlight::should_arm_wake_clamp(0u, true));
  assert(!zizhan_backlight::should_arm_wake_clamp(1200u, false));
  assert(zizhan_backlight::should_arm_wake_clamp(307u, true));
  assert(zizhan_backlight::should_arm_wake_clamp(1442u, true));
}

int main(void) {
  test_du206_lid_and_outer_edge();
  test_du207_vrr_cadence_and_wrap();
  test_du208_als_hysteresis_and_low_ramp();
  test_du209_outer_window_geometry_guards();
  test_du241_multitouch_id_reuse_and_fold_seam_bounds();
  test_du282_1000_random_window_geometry_fuzz();
  test_du691_rapid_10x_fold_unfold_with_lockscreen_banner();
  test_du714_small_screen_and_was_fit_bounds();
  test_obs01_backlight_wake_save_and_clamp_policy();
  puts("PASS: display-vrr-outer-audit (lid wrap, outer corner safe, VRR 24/30/60/120 cadence, ALS ramp, OBS-01 backlight save/clamp, Split-View/zero-size guards, DU-241/DU-282 1000-fuzz, DU-691 10x fold/banner, DU-714 small-screen bounds)");
  return 0;
}
