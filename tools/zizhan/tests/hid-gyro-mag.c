/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host unit tests for opt-in SLPI gyro/mag virtual HID bridge helpers (DU-150). */
#include "../../../userland/zizhan-hid-gyro-mag.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>

int main(void) {
    /* Default-ON daily profile for SLPI VirtualHID + 40 Hz gyro/legacy compass,
     * with explicit =0 / non-4 / pong_adsp=1 / zizhan_daily=0 clean fallbacks. */
    assert(zizhan_hid_slpi_enabled(NULL) == 1);
    assert(zizhan_hid_slpi_enabled("") == 1);
    assert(zizhan_hid_slpi_enabled("zizhan_pulse_dry=1 zizhan_haptics_dry=1") == 1);
    assert(zizhan_hid_slpi_enabled("zizhan_slpi=4") == 1);
    assert(zizhan_hid_slpi_enabled("zizhan_daily=0") == 0);
    assert(zizhan_hid_slpi_enabled("zizhan_slpi=0") == 0);
    assert(zizhan_hid_slpi_enabled("zizhan_slpi=1") == 0);
    assert(zizhan_hid_slpi_enabled("pong_adsp=1") == 0);
    assert(zizhan_hid_slpi_enabled("zizhan_daily=0 zizhan_slpi=4") == 1);
    assert(zizhan_hid_slpi_enabled("zizhan_daily=0 zizhan_gnss=2") == 1);

    assert(zizhan_hid_gyro_mag_enabled(NULL) == 1);
    assert(zizhan_hid_gyro_mag_enabled("") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_slpi=4 zizhan_sensors_all=1") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_daily=0") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_daily=0 zizhan_hid_gyro_mag=1") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=0") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_slpi=4 zizhan_hid_gyro_mag=0 pong_vrr=1") == 0);
    assert(zizhan_hid_gyro_mag_enabled("xzizhan_hid_gyro_mag=0") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=10") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=1") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_slpi=4 zizhan_hid_gyro_mag=1 pong_vrr=1") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_slpi=4 zizhan_hid_gyro_mag=1") == 1);

    /* OBS-15 (15-B): Gyro defaults to positive right-hand sign (+1.0): 1000 mrad/s -> +57.2957795 deg/s;
     * explicit invert=1 (zizhan_gyro_invert=1) restores legacy -1.0 sign. Clamped to +/-4000 dps. */
    assert(zizhan_hid_gyro_invert_enabled(NULL) == 0);
    assert(zizhan_hid_gyro_invert_enabled("") == 0);
    assert(zizhan_hid_gyro_invert_enabled("zizhan_gyro_invert=0") == 0);
    assert(zizhan_hid_gyro_invert_enabled("zizhan_gyro_invert=1") == 1);
    assert(zizhan_hid_gyro_invert_enabled("zizhan_gyro_invert=1 zizhan_gyro_invert=0") == 0);
    double dps = zizhan_gyro_mrad_to_dps(1000);
    assert(fabs(dps - 57.295779513) < 1e-4);
    assert(fabs(zizhan_gyro_mrad_to_dps_signed(1000, 1) - (-57.295779513)) < 1e-4);
    assert(fabs(zizhan_gyro_mrad_to_dps(0)) < 1e-9);
    assert(zizhan_gyro_mrad_to_dps(-100000000) == -4000.0);
    assert(zizhan_gyro_mrad_to_dps(100000000) == 4000.0);
    assert(zizhan_gyro_mrad_to_dps_signed(-100000000, 1) == 4000.0);
    assert(zizhan_gyro_mrad_to_dps_signed(100000000, 1) == -4000.0);

    /* OBS-15 (15-B): Magnetometer defaults to positive right-hand sign (+1.0): 45250 milli-uT -> +45.25 uT;
     * explicit invert=1 restores legacy -45.25 uT. Clamped to +/-5000 uT. */
    assert(fabs(zizhan_mag_milli_ut_to_ut(45250) - 45.25) < 1e-6);
    assert(fabs(zizhan_mag_milli_ut_to_ut_signed(45250, 1) - (-45.25)) < 1e-6);
    assert(fabs(zizhan_mag_milli_ut_to_ut(0)) < 1e-9);
    assert(zizhan_mag_milli_ut_to_ut(-99999999) == -5000.0);
    assert(zizhan_mag_milli_ut_to_ut(99999999) == 5000.0);
    assert(zizhan_mag_milli_ut_to_ut_signed(-99999999, 1) == 5000.0);
    assert(zizhan_mag_milli_ut_to_ut_signed(99999999, 1) == -5000.0);

    /* DU-264: 10,000-sample 40 Hz drift / saturation clamp & 4-way axis symmetry audit */
    double gyro_sum = 0.0;
    double mag_sum = 0.0;
    for (int i = -5000; i < 5000; ++i) {
        const int32_t g_mrad = i * 20; /* -100,000 .. +99,980 mrad/s (~ +/-5729 dps, exercises +/-4000 clamp) */
        const double g_out = zizhan_gyro_mrad_to_dps(g_mrad);
        assert(!isnan(g_out) && !isinf(g_out));
        assert(g_out >= -4000.0 && g_out <= 4000.0);
        /* Exact odd symmetry across opposite-sign rotations */
        if (i != -5000) {
            assert(fabs(g_out + zizhan_gyro_mrad_to_dps(-g_mrad)) < 1e-9);
        }
        gyro_sum += g_out;

        const int32_t m_mut = i * 1500; /* -7.5e6 .. +7.5e6 milli-uT (exercises +/-5000 uT clamp) */
        const double m_out = zizhan_mag_milli_ut_to_ut(m_mut);
        assert(!isnan(m_out) && !isinf(m_out));
        assert(m_out >= -5000.0 && m_out <= 5000.0);
        if (i != -5000) {
            assert(fabs(m_out + zizhan_mag_milli_ut_to_ut(-m_mut)) < 1e-9);
        }
        mag_sum += m_out;
    }
    /* Symmetric sweep leaves only the single unpaired -5000 endpoint (-4000 dps / -5000 uT) */
    assert(fabs(gyro_sum - (-4000.0)) < 1e-4);
    assert(fabs(mag_sum - (-5000.0)) < 1e-4);

    /* DU-501: INT32_MIN / INT32_MAX signed-negation safety, tab delimiters, & vec3 conversion */
    assert(zizhan_hid_gyro_mag_enabled("foo=1\tzizhan_hid_gyro_mag=1\tbar=2") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=10 zizhan_hid_gyro_mag=1") == 1);
    double gx = 0.0, gy = 0.0, gz = 0.0;
    zizhan_gyro_mag_convert_vec3(INT32_MIN, 0, INT32_MAX, 1, &gx, &gy, &gz);
    assert(!isnan(gx) && !isinf(gx) && gx == -4000.0);
    assert(gy == 0.0);
    assert(!isnan(gz) && !isinf(gz) && gz == 4000.0);
    double mx = 0.0, my = 0.0, mz = 0.0;
    zizhan_gyro_mag_convert_vec3(INT32_MIN, 45250, INT32_MAX, 0, &mx, &my, &mz);
    assert(!isnan(mx) && !isinf(mx) && mx == -5000.0);
    assert(fabs(my - 45.25) < 1e-6);
    assert(!isnan(mz) && !isinf(mz) && mz == 5000.0);
    zizhan_gyro_mag_convert_vec3_signed(INT32_MIN, 45250, INT32_MAX, 0, 1, &mx, &my, &mz);
    assert(mx == 5000.0 && fabs(my - (-45.25)) < 1e-6 && mz == -5000.0);
    /* Null output pointers must not crash */
    zizhan_gyro_mag_convert_vec3(100, 200, 300, 1, NULL, NULL, NULL);

    /* OBS-15 (15-C): Tablet low-tilt orientation filter (0.36g / 0.15g hysteresis / 0.90 flat)
     * plus zizhan_orient_low_tilt=0 rollback switch. */
    assert(zizhan_hid_orient_low_tilt_enabled(NULL) == 1);
    assert(zizhan_hid_orient_low_tilt_enabled("zizhan_orient_low_tilt=1") == 1);
    assert(zizhan_hid_orient_low_tilt_enabled("zizhan_orient_low_tilt=0") == 0);
    assert(zizhan_hid_orient_low_tilt_enabled("zizhan_orient_low_tilt=0 zizhan_orient_low_tilt=1") == 1);
    ZizhanOrientFilter of = {0, 0, 0};
    /* Flat face-up (0, 0, -1g) -> 5 after 12 samples */
    for (int i = 0; i < 11; ++i) {
        assert(zizhan_orient_filter_step(&of, 0.03, -0.03, -1.0, 1) == 0);
    }
    assert(zizhan_orient_filter_step(&of, 0.03, -0.03, -1.0, 1) == 5);
    /* 18 deg slight tilt (sin=0.309 <= 0.36, cos=0.951 > 0.90) stays FaceUp (5) */
    for (int i = 0; i < 20; ++i) {
        assert(zizhan_orient_filter_step(&of, 0.309, 0.0, -0.951, 1) == 5);
    }
    /* 25 deg tilts (sin=0.4226 > 0.36, cos=0.9063) cleanly rotate through 4 -> 1 -> 3 -> 2 -> 4 */
    const double s25 = 0.422618, c25 = 0.906308;
    const double seq[5][3] = {
        { +s25,  0.0, -c25 }, /* 4: upright inner panel */
        {  0.0, -s25, -c25 }, /* 1: CCW 90 deg */
        { -s25,  0.0, -c25 }, /* 3: upside down */
        {  0.0, +s25, -c25 }, /* 2: CW 90 deg */
        { +s25,  0.0, -c25 }, /* 4: back to upright */
    };
    const int exp_ori[5] = {4, 1, 3, 2, 4};
    for (int p = 0; p < 5; ++p) {
        int res = 0;
        for (int i = 0; i < 12; ++i) {
            res = zizhan_orient_filter_step(&of, seq[p][0], seq[p][1], seq[p][2], 1);
        }
        assert(res == exp_ori[p]);
    }
    /* 45 deg diagonal (ax=ay=0.60, diff=0 <= 0.15) holds current orientation without jitter */
    for (int i = 0; i < 20; ++i) {
        assert(zizhan_orient_filter_step(&of, -0.60, -0.60, -0.53, 1) == 4);
    }
    /* Shake/free-fall (norm2 < 0.49 or > 2.25) holds current orientation */
    for (int i = 0; i < 20; ++i) {
        assert(zizhan_orient_filter_step(&of, 0.0, -0.2, 0.0, 1) == 4);
        assert(zizhan_orient_filter_step(&of, 0.0, -2.0, 0.0, 1) == 4);
    }
    /* Rollback mode (low_tilt=0): 25 deg tilt is treated as FaceUp (az=0.906 > 0.85), while 0.75g rotates */
    ZizhanOrientFilter of_old = {0, 0, 0};
    for (int i = 0; i < 12; ++i) {
        (void)zizhan_orient_filter_step(&of_old, s25, 0.0, -c25, 0);
    }
    assert(of_old.current == 5);
    for (int i = 0; i < 12; ++i) {
        (void)zizhan_orient_filter_step(&of_old, 0.75, 0.0, -0.66, 0);
    }
    assert(of_old.current == 4);

    /* DU-531: Opt-in typed compass event selector (zizhan_hid_gyro_mag=2 / zizhan_compass_type=2) */
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=2") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_slpi=4 zizhan_hid_gyro_mag=2 pong_vrr=1") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=20") == 0);
    assert(zizhan_hid_compass_typed_enabled(NULL) == 0);
    assert(zizhan_hid_compass_typed_enabled("") == 0);
    assert(zizhan_hid_compass_typed_enabled("zizhan_hid_gyro_mag=1") == 0);
    assert(zizhan_hid_compass_typed_enabled("zizhan_compass_type=1") == 0);
    assert(zizhan_hid_compass_typed_enabled("zizhan_compass_type=20") == 0);
    assert(zizhan_hid_compass_typed_enabled("xzizhan_compass_type=2") == 0);
    assert(zizhan_hid_compass_typed_enabled("zizhan_hid_gyro_mag=2") == 1);
    assert(zizhan_hid_compass_typed_enabled("zizhan_hid_gyro_mag=1 zizhan_compass_type=2") == 1);
    assert(zizhan_hid_compass_typed_enabled("a=1\tzizhan_compass_type=2\tb=3") == 1);
    assert(ZIZHAN_HID_COMPASS_TYPE_CALIBRATED == 2u);
    assert(ZIZHAN_HID_COMPASS_SUBTYPE_DEFAULT == 1u);

    /* Phase 61: Last-writer-wins override semantics (trailing =0 or =1 overrides earlier enable). */
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=1 zizhan_hid_gyro_mag=0") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=2 zizhan_hid_gyro_mag=0") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=0 zizhan_hid_gyro_mag=1") == 1);
    assert(zizhan_hid_slpi_enabled("zizhan_slpi=4 zizhan_slpi=0") == 0);
    assert(zizhan_hid_slpi_enabled("zizhan_slpi=0 zizhan_slpi=4") == 1);
    assert(zizhan_hid_compass_typed_enabled("zizhan_hid_gyro_mag=2 zizhan_hid_gyro_mag=1") == 0);
    assert(zizhan_hid_compass_typed_enabled("zizhan_compass_type=2 zizhan_compass_type=0") == 0);

    /* Phase 101A (OBS-15/16): Unfolded upright seed (wori=4), filter seeding, & symmetric 42 pt 4-edge tip. */
    assert(zizhan_hid_unfolded_seed_enabled(NULL) == 1);
    assert(zizhan_hid_unfolded_seed_enabled("") == 1);
    assert(zizhan_hid_unfolded_seed_enabled("zizhan_unfolded_seed_ori=1") == 1);
    assert(zizhan_hid_unfolded_seed_enabled("zizhan_unfolded_seed_ori=0") == 0);
    assert(zizhan_hid_unfolded_seed_enabled("zizhan_unfolded_seed_ori=0 zizhan_unfolded_seed_ori=1") == 1);
    assert(zizhan_hid_initial_seed_orient(1, 0) == 4);
    assert(zizhan_hid_initial_seed_orient(1, 1) == 0);
    assert(zizhan_hid_initial_seed_orient(0, 0) == 0);

    /* Seeded filter starts at 4, holds 4 across brief FaceUp samples (<12) and switches cleanly on real tilt. */
    ZizhanOrientFilter of_seed = {0, 0, 0};
    zizhan_orient_filter_seed(&of_seed, 4);
    assert(of_seed.current == 4 && of_seed.candidate == 0 && of_seed.stable == 0);
    /* Invalid seed values ignored */
    zizhan_orient_filter_seed(&of_seed, 0);
    zizhan_orient_filter_seed(&of_seed, 5);
    assert(of_seed.current == 4);
    /* First 11 flat FaceUp samples keep current=4; 12th enters 5 (which SpringBoard ignores as flat, holding wori=4) */
    for (int i = 0; i < 11; ++i) {
        assert(zizhan_orient_filter_step(&of_seed, 0.02, -0.02, -0.99, 1) == 4);
    }
    assert(zizhan_orient_filter_step(&of_seed, 0.02, -0.02, -0.99, 1) == 5);
    /* Subsequent real tilt to wori=1 (25 deg) transitions immediately after 12 samples */
    for (int i = 0; i < 11; ++i) {
        (void)zizhan_orient_filter_step(&of_seed, 0.0, -s25, -c25, 1);
    }
    assert(zizhan_orient_filter_step(&of_seed, 0.0, -s25, -c25, 1) == 1);

    /* Symmetric 42 pt 4-edge DIGITIZER_FROM_EDGE_TIP (0x800) on unfolded 1080x958 pt panel */
    assert(zizhan_hid_edge_tip_legacy_enabled(NULL) == 0);
    assert(zizhan_hid_edge_tip_legacy_enabled("") == 0);
    assert(zizhan_hid_edge_tip_legacy_enabled("zizhan_edge_tip_legacy=0") == 0);
    assert(zizhan_hid_edge_tip_legacy_enabled("zizhan_edge_tip_legacy=1") == 1);
    assert(zizhan_hid_edge_tip_legacy_enabled("zizhan_edge_tip_legacy=1 zizhan_edge_tip_legacy=0") == 0);

    /* 20 pt (status-bar hotzone, > legacy 18.88 pt EDGE_TOP) & 32 pt from all 4 edges MUST trigger on unfolded */
    const double x20 = 20.0 / 1080.0;
    const double y20 = 20.0 / 958.0;
    assert(zizhan_touch_is_edge(x20, 0.5, 0, 0) == 1);
    assert(zizhan_touch_is_edge(0.5, y20, 0, 0) == 1);
    assert(zizhan_touch_is_edge(1.0 - x20, 0.5, 0, 0) == 1);
    assert(zizhan_touch_is_edge(0.5, 1.0 - y20, 0, 0) == 1);
    /* Legacy EDGE_TOP (16/812 = 18.88 pt) strictly FAILS at 20 pt on ny=20/958! */
    assert(zizhan_touch_is_edge(0.5, y20, 0, 1) == 0);

    const double x32 = 32.0 / 1080.0;
    const double y32 = 32.0 / 958.0;
    assert(zizhan_touch_is_edge(x32, 0.5, 0, 0) == 1);        /* wori=4 top edge (x=32 pt) */
    assert(zizhan_touch_is_edge(0.5, y32, 0, 0) == 1);        /* wori=1 top edge (y=32 pt) */
    assert(zizhan_touch_is_edge(1.0 - x32, 0.5, 0, 0) == 1);  /* wori=3 top edge (x=1048 pt) */
    assert(zizhan_touch_is_edge(0.5, 1.0 - y32, 0, 0) == 1);  /* wori=2 top edge (y=926 pt) */
    /* 50 pt interior from all 4 edges MUST NOT trigger edge tip */
    const double x50 = 50.0 / 1080.0;
    const double y50 = 50.0 / 958.0;
    assert(zizhan_touch_is_edge(x50, 0.5, 0, 0) == 0);
    assert(zizhan_touch_is_edge(0.5, y50, 0, 0) == 0);
    assert(zizhan_touch_is_edge(1.0 - x50, 0.5, 0, 0) == 0);
    assert(zizhan_touch_is_edge(0.5, 1.0 - y50, 0, 0) == 0);
    /* Legacy or folded outer cover retains narrow EDGE_TOP (16/812 = 0.0197 < y32=0.0334) */
    assert(zizhan_touch_is_edge(0.5, y32, 0, 1) == 0);
    assert(zizhan_touch_is_edge(0.5, y32, 1, 0) == 0);
    assert(zizhan_touch_is_edge(0.5, 0.01, 1, 0) == 1);

    /* Phase 101C: Darwin notify handshake state machine (5->4 edge, real tilt permanently yields, lid=1 never fires). */
    ZizhanUnfoldedSeedState st = {0, 0, 0, 0u};
    assert(zizhan_hid_seed_should_fire(&st, 1, 0, 0) == 1);
    assert(zizhan_hid_seed_should_fire(&st, 0, 0, 0) == 0); /* rollback switch disables */
    assert(zizhan_hid_seed_should_fire(&st, 1, 1, 0) == 0); /* folded outer cover never fires */
    assert(zizhan_hid_seed_should_fire(&st, 1, 0, 1) == 0); /* orient test mode never fires */
    /* Brief FaceUp deferral after 5->4 handshake never blocks real tilts 1..4 */
    st.hold_faceup_samples = 2u;
    assert(zizhan_hid_seed_should_defer_flat(&st, 1) == 0);
    assert(zizhan_hid_seed_should_defer_flat(&st, 5) == 1);
    assert(zizhan_hid_seed_should_defer_flat(&st, 5) == 1);
    assert(zizhan_hid_seed_should_defer_flat(&st, 5) == 0); /* budget exhausted -> FaceUp passes */
    /* Handshake cap at 3 */
    st.handshakes_done = 3;
    assert(zizhan_hid_seed_should_fire(&st, 1, 0, 0) == 0);
    st.handshakes_done = 1;
    /* Observing FaceUp=5 does NOT mark real tilt; observing 1..4 permanently yields */
    zizhan_hid_seed_observe_tilt(&st, 5);
    assert(st.seen_real_tilt == 0 && zizhan_hid_seed_should_fire(&st, 1, 0, 0) == 1);
    st.hold_faceup_samples = 5u;
    zizhan_hid_seed_observe_tilt(&st, 3);
    assert(st.seen_real_tilt == 1 && st.hold_faceup_samples == 0u);
    assert(zizhan_hid_seed_should_fire(&st, 1, 0, 0) == 0);
    assert(zizhan_hid_seed_should_defer_flat(&st, 5) == 0);

    /* Phase 102 (OBS-15): Post-tilt SpringBoard reassert holds FaceUp briefly until real tilt arrives */
    st.hold_faceup_samples = 2u;
    assert(zizhan_hid_seed_should_defer_flat(&st, 5) == 1);
    assert(zizhan_hid_seed_should_defer_flat(&st, 4) == 0);
    assert(zizhan_hid_seed_should_defer_flat(&st, 5) == 1);
    assert(zizhan_hid_seed_should_defer_flat(&st, 5) == 0);

    /* Phase 102 (OBS-15): Casual-pickup diagonal jerk & gyro swing rejection */
    assert(zizhan_hid_orient_gyro_gate_enabled(NULL) == 1);
    assert(zizhan_hid_orient_gyro_gate_enabled("zizhan_orient_gyro_gate=0") == 0);
    assert(zizhan_hid_orient_gyro_gate_enabled("zizhan_orient_gyro_gate=0 zizhan_orient_gyro_gate=1") == 1);
    assert(zizhan_orient_gyro_is_swinging(1, 110.0, 200000000ULL, 100000000ULL) == 1);
    assert(zizhan_orient_gyro_is_swinging(1, 40.0, 200000000ULL, 100000000ULL) == 0);
    assert(zizhan_orient_gyro_is_swinging(1, 150.0, 500000000ULL, 100000000ULL) == 0); /* stale > 250ms never blocks */
    assert(zizhan_orient_gyro_is_swinging(0, 150.0, 200000000ULL, 100000000ULL) == 0);

    ZizhanOrientFilter of_pick = {0, 0, 0};
    zizhan_orient_filter_seed(&of_pick, 4);
    /* Casual diagonal pickup from klog-1530 (0.675, -0.576, -0.582: |x|-|y|=0.099 < 0.18) & 1.2g linear jerk rejected */
    for (int i = 0; i < 25; ++i) {
        assert(zizhan_orient_filter_step_gated(&of_pick, 0.675, -0.576, -0.582, 1, 0) == 4);
        assert(zizhan_orient_filter_step_gated(&of_pick, 0.0, 0.85, -0.85, 1, 0) == 4); /* norm2=1.445 > 1.32 */
        assert(zizhan_orient_filter_step_gated(&of_pick, 0.0, s25, -c25, 1, 1) == 4);   /* active hand swing > 75 dps */
    }
    /* Once hand stops swinging at 90 deg CW (0, +s25, -c25), switches cleanly to 2 in 12 samples */
    for (int i = 0; i < 11; ++i) {
        assert(zizhan_orient_filter_step_gated(&of_pick, 0.0, s25, -c25, 1, 0) == 4);
    }
    assert(zizhan_orient_filter_step_gated(&of_pick, 0.0, s25, -c25, 1, 0) == 2);

    printf("PASS hid-gyro-mag host tests (10000-sample drift/clamp/symmetry + DU-501 extremes + DU-531 typed compass + Phase101A/C/102 seed/edge/pickup OK)\n");
    return 0;
}
