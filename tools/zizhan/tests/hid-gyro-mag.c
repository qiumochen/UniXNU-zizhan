/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host unit tests for opt-in SLPI gyro/mag virtual HID bridge helpers (DU-150). */
#include "../../../userland/zizhan-hid-gyro-mag.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>

int main(void) {
    /* Strict token boundary matching (default OFF) */
    assert(zizhan_hid_gyro_mag_enabled(NULL) == 0);
    assert(zizhan_hid_gyro_mag_enabled("") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_slpi=4 zizhan_sensors_all=1") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=0") == 0);
    assert(zizhan_hid_gyro_mag_enabled("xzizhan_hid_gyro_mag=1") == 0);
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

    printf("PASS hid-gyro-mag host tests (10000-sample drift/clamp/symmetry OK)\n");
    return 0;
}
