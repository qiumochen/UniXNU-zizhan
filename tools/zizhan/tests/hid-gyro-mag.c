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

    /* Gyro: 1000 mrad/s (= 1 rad/s) -> -57.2957795 deg/s; clamp +/-4000 dps */
    double dps = zizhan_gyro_mrad_to_dps(1000);
    assert(fabs(dps - (-57.295779513)) < 1e-4);
    assert(fabs(zizhan_gyro_mrad_to_dps(0)) < 1e-9);
    assert(zizhan_gyro_mrad_to_dps(-100000000) == 4000.0);
    assert(zizhan_gyro_mrad_to_dps(100000000) == -4000.0);

    /* Magnetometer: 45250 milli-uT -> -45.25 uT; clamp +/-5000 uT */
    assert(fabs(zizhan_mag_milli_ut_to_ut(45250) - (-45.25)) < 1e-6);
    assert(fabs(zizhan_mag_milli_ut_to_ut(0)) < 1e-9);
    assert(zizhan_mag_milli_ut_to_ut(-99999999) == 5000.0);
    assert(zizhan_mag_milli_ut_to_ut(99999999) == -5000.0);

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
    /* Symmetric sweep leaves only the single unpaired -5000 endpoint (+4000 dps / +5000 uT) */
    assert(fabs(gyro_sum - 4000.0) < 1e-4);
    assert(fabs(mag_sum - 5000.0) < 1e-4);

    /* DU-501: INT32_MIN / INT32_MAX signed-negation safety, tab delimiters, & vec3 conversion */
    assert(zizhan_hid_gyro_mag_enabled("foo=1\tzizhan_hid_gyro_mag=1\tbar=2") == 1);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=10 zizhan_hid_gyro_mag=1") == 1);
    double gx = 0.0, gy = 0.0, gz = 0.0;
    zizhan_gyro_mag_convert_vec3(INT32_MIN, 0, INT32_MAX, 1, &gx, &gy, &gz);
    assert(!isnan(gx) && !isinf(gx) && gx == 4000.0);
    assert(gy == 0.0);
    assert(!isnan(gz) && !isinf(gz) && gz == -4000.0);
    double mx = 0.0, my = 0.0, mz = 0.0;
    zizhan_gyro_mag_convert_vec3(INT32_MIN, 45250, INT32_MAX, 0, &mx, &my, &mz);
    assert(!isnan(mx) && !isinf(mx) && mx == 5000.0);
    assert(fabs(my - (-45.25)) < 1e-6);
    assert(!isnan(mz) && !isinf(mz) && mz == -5000.0);
    /* Null output pointers must not crash */
    zizhan_gyro_mag_convert_vec3(100, 200, 300, 1, NULL, NULL, NULL);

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

    printf("PASS hid-gyro-mag host tests (10000-sample drift/clamp/symmetry + DU-501 extremes + DU-531 typed compass OK)\n");
    return 0;
}
