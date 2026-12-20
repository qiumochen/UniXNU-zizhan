/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include "ZizhanSlpiSensors.h"

using namespace zizhan_slpi_sensors;

static void test_milli_f32() {
  assert(milli_from_f32(0x00000000u) == 0);
  assert(milli_from_f32(0x7fc00000u) == 0);  /* NaN */
  assert(milli_from_f32(0x3f800000u) == 1000);  /* 1.0f */
  assert(milli_from_f32(0xbf800000u) == -1000); /* -1.0f */
  assert(milli_from_f32(0x411ce80au) >= 9806 && milli_from_f32(0x411ce80au) <= 9807); /* 9.80665f */
  assert(milli_from_f32(0x43a2c000u) == 325500); /* 325.5f lux */
}

static void test_autobright_hysteresis_and_override() {
  assert(lux_to_dbv(0) == 56u);
  assert(lux_to_dbv(2000) == 120u);
  assert(lux_to_dbv(200000) == 700u);
  assert(lux_to_dbv(10000000) == 2047u);

  AutoBrightness ab{};
  uint32_t target = 0;
  /* Initial seed at 200 lux (700 DBV) when current backlight is 1024 */
  assert(step_autobright(ab, 200000, 1024, 1000, &target));
  assert(target == 700u && ab.updates == 1);

  /* Minor 10% jitter (220 lux) must NOT trigger flicker */
  assert(!step_autobright(ab, 220000, 700, 5000, &target));

  /* Large jump to 1000 lux (1180 DBV): debounced until >= 2500 ms */
  assert(!step_autobright(ab, 1000000, 700, 6000, &target));
  assert(!step_autobright(ab, 1000000, 700, 8400, &target));
  assert(step_autobright(ab, 1000000, 700, 8600, &target));
  assert(target == 1180u && ab.updates == 2);

  /* User drags slider manually to 1600 -> override respected for moderate lux changes */
  assert(!step_autobright(ab, 1500000, 1600, 12000, &target));
  assert(ab.user_override);

  /* Walking into 8000 lux (>4x shift) clears override after debounce */
  assert(!step_autobright(ab, 8000000, 1600, 15000, &target));
  assert(step_autobright(ab, 8000000, 1600, 17600, &target));
  assert(!ab.user_override && target > 1800u);
}

static void test_quiesce_state() {
  QuiesceState q{};
  assert(poll_sleep_ms(q, true) == 1u);
  assert(poll_sleep_ms(q, false) == 25u);

  /* Transient <500ms off glitch ignored */
  assert(step_quiesce(q, true, 0, 1000) == QuiesceAction::None);
  assert(step_quiesce(q, true, 0, 1400) == QuiesceAction::None);
  assert(step_quiesce(q, true, 1, 1450) == QuiesceAction::None);
  assert(!q.quiesced && q.pauses == 0);

  /* Sustained >=500ms display off pauses streams and relaxes polling to 250ms */
  assert(step_quiesce(q, true, 0, 2000) == QuiesceAction::None);
  assert(step_quiesce(q, true, 0, 2500) == QuiesceAction::Pause);
  assert(q.quiesced && q.pauses == 1);
  assert(poll_sleep_ms(q, false) == 250u);

  /* Display wake resumes immediately (0ms delay) */
  assert(step_quiesce(q, true, 1, 10000) == QuiesceAction::Resume);
  assert(!q.quiesced && q.resumes == 1);
  assert(poll_sleep_ms(q, false) == 25u);
}

static void test_mag_pressure_and_hinge_helpers() {
  /* 30 uT, 40 uT, 0 uT -> 50 uT (50,000 milli-uT) */
  assert(mag_norm_milli_ut(30000, -40000, 0) == 50000u);
  assert(mag_plausible(30000, -40000, 12000));
  assert(!mag_plausible(0, 0, 0));

  /* Barometer: 1013.25 hPa (1,013,250 milli-hPa) -> 101,325 Pa */
  assert(pressure_to_pa(1013250) == 101325u);
  assert(pressure_plausible_pa(101325u));
  /* Also accepts sensors reporting directly in Pa (101,325,000 milli-Pa) */
  assert(pressure_to_pa(101325000) == 101325u);
  assert(pressure_to_pa(-100) == 0u);
  assert(!pressure_plausible_pa(0u));

  /* Hinge angle: 0 deg folded, 90 deg tent, 179.5 deg flat */
  assert(hinge_angle_plausible(0) && hinge_posture(0) == 0);
  assert(hinge_angle_plausible(90000) && hinge_posture(90000) == 1);
  assert(hinge_angle_plausible(179500) && hinge_posture(179500) == 2);
  assert(!hinge_angle_plausible(250000));

  /* Proximity (msg_id 769/1031 varint event_type 1=near, 0=far; fallback 1025 cm*1000 < 3000) */
  assert(proximity_is_near(769u, 1u, 0));
  assert(!proximity_is_near(769u, 0u, 0));
  assert(proximity_is_near(1031u, 1u, 0));
  assert(proximity_is_near(1025u, 0u, 1200));
  assert(!proximity_is_near(1025u, 0u, 5000));
  assert(proximity_keep_on_in_standby(1));
  assert(!proximity_keep_on_in_standby(0));

  /* ALS-linked outer cover night-dimming Q8 scale */
  assert(outer_cover_scale_q8(-1) == 256u);
  assert(outer_cover_scale_q8(50000) == 256u);
  assert(outer_cover_scale_q8(15000) == 208u);
  assert(outer_cover_scale_q8(1200) == 144u);
}

static void test_hinge_fold_hysteresis() {
  HingeFoldState hs{};
  assert(hs.closed == -1);
  assert(!step_hinge_fold(hs, 250000));
  assert(hs.closed == -1);

  /* Boot flat on desk (video-1 #1: 177.0 deg = 177000 mdeg) -> open (0) */
  assert(step_hinge_fold(hs, 177000));
  assert(hs.closed == 0 && hs.transitions == 0);

  /* Half-open 45 deg while folding -> stays open (0) due to 35..55 deg hysteresis */
  assert(!step_hinge_fold(hs, 45000));
  assert(hs.closed == 0 && hs.transitions == 0);

  /* Folded <= 35 deg (e.g. 5 deg) -> closed (1), transition #1 */
  assert(step_hinge_fold(hs, 5000));
  assert(hs.closed == 1 && hs.transitions == 1);

  /* Slight clasp flex at 42 deg while folded -> stays closed (1) */
  assert(!step_hinge_fold(hs, 42000));
  assert(hs.closed == 1 && hs.transitions == 1);

  /* Unfolded >= 55 deg (e.g. 80 deg, then 176 deg) -> open (0), transition #2 */
  assert(step_hinge_fold(hs, 80000));
  assert(hs.closed == 0 && hs.transitions == 2);
  assert(!step_hinge_fold(hs, 176000));
  assert(hs.closed == 0 && hs.transitions == 2);
}

static void test_imu_rotation_alignment() {
  int32_t out[3] = {};
  /* video-1 #1040: phone held normally upright (USB-C down, camera bar +Y_slpi up) */
  rotate_imu_axes(-1061, 9358, 3439, kDefaultImuRot, out);
  assert(out[0] == -9358 && out[1] == -1061 && out[2] == 3439);

  /* video-1 #3: flat face-up on desk (camera bump raises +Y_slpi by ~6 deg) */
  rotate_imu_axes(-391, 1079, 9818, kDefaultImuRot, out);
  assert(out[0] == -1079 && out[1] == -391 && out[2] == 9818);

  /* 4-quadrant group check + INT32_MIN saturation safety */
  rotate_imu_axes(0, 9807, 0, 0u, out);
  assert(out[0] == 0 && out[1] == 9807 && out[2] == 0);
  rotate_imu_axes(9807, 0, 0, 1u, out);
  assert(out[0] == 0 && out[1] == 9807 && out[2] == 0);
  rotate_imu_axes(0, 9807, 0, 2u, out);
  assert(out[0] == 0 && out[1] == -9807 && out[2] == 0);
  rotate_imu_axes(0, 9807, 0, 3u, out);
  assert(out[0] == 9807 && out[1] == 0 && out[2] == 0);
  rotate_imu_axes(10, INT32_MIN, -5, 1u, out);
  assert(out[0] == INT32_MAX && out[1] == 10 && out[2] == -5);
}

static void test_du244_sensor_stall_and_clock_wrap_isolation() {
  /* DU-244: Invalid/stalled hinge & pressure readings must never corrupt active posture or ALS */
  HingeFoldState hs{};
  assert(step_hinge_fold(hs, 178000));
  assert(hs.closed == 0);
  /* 20 stalled/invalid hinge samples (<-5 deg or >190 deg) leave posture intact */
  for (int i = 0; i < 20; ++i) {
    assert(!step_hinge_fold(hs, -6000 - i * 100));
    assert(!step_hinge_fold(hs, 200000 + i * 1000));
  }
  assert(hs.closed == 0 && hs.transitions == 0);
  /* Stalled 0-Pa barometer never passes plausibility; valid 101325 Pa immediately recovers */
  assert(!pressure_plausible_pa(pressure_to_pa(0)));
  assert(!pressure_plausible_pa(pressure_to_pa(-5000)));
  assert(pressure_plausible_pa(pressure_to_pa(101325000)));
  /* ALS negative/stalled lux safely defaults to full brightness scale (256/256) */
  assert(outer_cover_scale_q8(-1) == 256u);
  assert(outer_cover_scale_q8(INT32_MIN) == 256u);
}

static void test_du297_monotonic_clock_rewind_and_burst_isolation() {
  /* 1. Quiesce clock rewind must NOT underflow (now_ms - off_since_ms) into spurious Pause */
  QuiesceState q{};
  assert(step_quiesce(q, true, 0, 10000ull) == QuiesceAction::None);
  assert(step_quiesce(q, true, 0, 9500ull) == QuiesceAction::None);
  assert(!q.quiesced && q.pauses == 0 && q.off_since_ms == 9500ull);
  assert(step_quiesce(q, true, 0, 9900ull) == QuiesceAction::None);
  assert(!q.quiesced && q.pauses == 0);
  assert(step_quiesce(q, true, 0, 10000ull) == QuiesceAction::Pause);
  assert(q.quiesced && q.pauses == 1);
  assert(step_quiesce(q, true, 1, 10050ull) == QuiesceAction::Resume);
  assert(!q.quiesced && q.resumes == 1);

  /* 2. AutoBrightness clock rewind & huge forward jump near UINT64_MAX */
  AutoBrightness ab{};
  uint32_t target = 0u;
  assert(step_autobright(ab, 200000, 1024, 50000ull, &target));
  assert(!step_autobright(ab, 1000000, 700, 60000ull, &target));
  /* Clock jumps backward to 55000 -> must NOT falsely satisfy 2500 ms debounce */
  assert(!step_autobright(ab, 1000000, 700, 55000ull, &target));
  assert(ab.updates == 1u);
  /* Valid forward advance to 63000 -> commits cleanly */
  assert(step_autobright(ab, 1000000, 700, 63000ull, &target));
  assert(ab.updates == 2u && target == 1180u);

  /* 3. 1,000-sample FIFO burst with alternating invalid spikes leaves hinge state consistent */
  HingeFoldState hs{};
  assert(step_hinge_fold(hs, 175000));
  for (unsigned i = 0; i < 1000u; ++i) {
    if ((i % 50u) == 25u) {
      assert(step_hinge_fold(hs, hs.closed ? 160000 : 10000));
    } else if ((i % 7u) == 0u) {
      assert(!step_hinge_fold(hs, 300000)); /* out-of-range spike ignored */
    } else {
      (void)step_hinge_fold(hs, hs.closed ? 20000 : 170000);
    }
  }
  assert(hs.transitions == 20u);
}

static void test_du359_f32_monotonic_clamp_and_autobright_rewind() {
  /* DU-359 bug 1: e==20 large mantissa previously returned 2,097,151,875 while e==21 returned 2,000,000,000. */
  const uint32_t max_e20_pos = (147u << 23) | 0x7fffffu; /* ~2.097e6 */
  const uint32_t min_e21_pos = (148u << 23);             /* 2.097152e6 */
  assert(milli_from_f32(max_e20_pos) == 2000000000);
  assert(milli_from_f32(min_e21_pos) == 2000000000);
  assert(milli_from_f32(max_e20_pos | 0x80000000u) == -2000000000);
  assert(milli_from_f32(0x7fc00000u) == 0); /* qNaN */
  assert(milli_from_f32(0x7f800000u) == 0); /* +Inf */
  assert(milli_from_f32(0xff800000u) == 0); /* -Inf */

  /* DU-359 bug 2: step_autobright clock rewind must re-anchor candidate_since_ms instead of wedging forever. */
  AutoBrightness ab{};
  uint32_t out = 0;
  assert(step_autobright(ab, 30000, 700, 10000, &out));
  /* Start bright candidate at t=50000 ms */
  assert(!step_autobright(ab, 1000000, out, 50000, &out));
  assert(ab.candidate_since_ms == 50000ull);
  /* Clock rewinds to t=5000 ms -> re-anchors candidate_since_ms to 5000 instead of wedging until 52500 */
  assert(!step_autobright(ab, 1000000, out, 5000, &out));
  assert(ab.candidate_since_ms == 5000ull);
  /* 2500 ms after re-anchored timestamp -> converges cleanly */
  assert(step_autobright(ab, 1000000, out, 7500, &out));
  assert(out == lux_to_dbv(1000000));

  /* OBS-15 (15-B): Folded outer-screen effective_imu_rot sync for gyro/mag/accel */
  assert(effective_imu_rot(kDefaultImuRot, 0) == 1u);
  assert(effective_imu_rot(kDefaultImuRot, 1) == 0u);
  assert(effective_imu_rot(3u, 0) == 3u);
  assert(effective_imu_rot(3u, 1) == 0u);
  assert(effective_imu_rot(5u, 0) == 1u);
}

static void test_phase101a_four_posture_imu_to_hid_chain() {
  /* Phase 101A end-to-end 4-posture proof on unfolded inner panel (effective_imu_rot(1, 0) == 1):
   * SLPI right-hand raw (m/s^2 * 1000) -> rotate_imu_axes(..., 1, out) -> iOS HID accel (-out / 9807)
   * -> expected UIDeviceOrientation (1=Portrait, 2=UpsideDown, 3=LandscapeLeft, 4=LandscapeRight).
   * Note: HID/SpringBoard mapping for MIX Fold 2 inner panel:
   *   - Upright normal hold (camera bar top, USB-C bottom): raw=(0, +9807, 0) -> out=(-9807, 0, 0)
   *     -> HID=(+1, 0, 0) -> UIDeviceOrientationLandscapeRight (4) -> UIInterfaceOrientationLandscapeLeft (wori=4).
   *   - Rotate 90 deg CCW: raw=(-9807, 0, 0) -> out=(0, -9807, 0) -> HID=(0, +1, 0) -> wori=2? Wait:
   *     check exact signs: out[0]=-raw[1], out[1]=raw[0], hid=(-out[0], -out[1], -out[2])/9807
   *     = (+raw[1], -raw[0], -raw[2])/9807.
   *     In ZizhanOrientFilter: -y -> 1, +y -> 2, -x -> 3, +x -> 4. */
  struct PostureCase {
    int32_t raw_x, raw_y, raw_z;
    int32_t exp_out_x, exp_out_y, exp_out_z;
    int exp_hid_dom_axis; /* 0=x, 1=y */
    int exp_hid_sign;     /* +1 or -1 */
    int exp_wori;
  };
  const PostureCase cases[4] = {
      /* 1. Normal upright inner hold (USB-C bottom, camera bar top): +Y_slpi up -> hid (+1, 0, 0) -> wori=4 */
      {     0,  9807, 0, -9807,     0, 0, 0, +1, 4},
      /* 2. Rotated 90 deg CW (USB-C left, native fb top): +X_slpi up -> hid (0, -1, 0) -> wori=1 */
      {  9807,     0, 0,     0,  9807, 0, 1, -1, 1},
      /* 3. Upside-down inner hold (USB-C top, camera bar bottom): -Y_slpi up -> hid (-1, 0, 0) -> wori=3 */
      {     0, -9807, 0,  9807,     0, 0, 0, -1, 3},
      /* 4. Rotated 90 deg CCW (USB-C right): -X_slpi up -> hid (0, +1, 0) -> wori=2 */
      { -9807,     0, 0,     0, -9807, 0, 1, +1, 2},
  };
  const uint32_t rot_unfolded = effective_imu_rot(kDefaultImuRot, 0);
  assert(rot_unfolded == 1u);
  for (int i = 0; i < 4; ++i) {
    int32_t v[3] = {};
    rotate_imu_axes(cases[i].raw_x, cases[i].raw_y, cases[i].raw_z, rot_unfolded, v);
    assert(v[0] == cases[i].exp_out_x);
    assert(v[1] == cases[i].exp_out_y);
    assert(v[2] == cases[i].exp_out_z);
    /* iOS HID negates SLPI proper acceleration: hx = -v[0]/9807, hy = -v[1]/9807 */
    const int32_t hid[2] = {-v[0], -v[1]};
    const int axis = cases[i].exp_hid_dom_axis;
    assert(hid[axis] == cases[i].exp_hid_sign * 9807);
    assert(hid[1 - axis] == 0);
    int wori = 0;
    if (axis == 1) {
      wori = (hid[1] < 0) ? 1 : 2;
    } else {
      wori = (hid[0] < 0) ? 3 : 4;
    }
    assert(wori == cases[i].exp_wori);
  }

  /* Folded outer screen (lid=1): effective_imu_rot forces 0 (no 90 deg rotation) so upright outer
   * hold (raw=(0, +9807, 0)) yields out=(0, +9807, 0) -> HID=(0, -1, 0) -> Portrait wori=1. */
  const uint32_t rot_folded = effective_imu_rot(kDefaultImuRot, 1);
  assert(rot_folded == 0u);
  int32_t v_fold[3] = {};
  rotate_imu_axes(0, 9807, 0, rot_folded, v_fold);
  assert(v_fold[0] == 0 && v_fold[1] == 9807 && v_fold[2] == 0);
  assert(-v_fold[1] == -9807); /* Portrait (-y) */
}

int main() {
  test_milli_f32();
  test_autobright_hysteresis_and_override();
  test_quiesce_state();
  test_mag_pressure_and_hinge_helpers();
  test_hinge_fold_hysteresis();
  test_imu_rotation_alignment();
  test_du244_sensor_stall_and_clock_wrap_isolation();
  test_du297_monotonic_clock_rewind_and_burst_isolation();
  test_du359_f32_monotonic_clamp_and_autobright_rewind();
  test_phase101a_four_posture_imu_to_hid_chain();
  printf("slpi-sensors: PASS\n");
  return 0;
}
