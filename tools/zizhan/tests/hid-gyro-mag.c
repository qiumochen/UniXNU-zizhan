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

    printf("PASS hid-gyro-mag host tests\n");
    return 0;
}
