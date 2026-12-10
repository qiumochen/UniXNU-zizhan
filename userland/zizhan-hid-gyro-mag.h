/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Opt-in virtual HID bridge helpers for SLPI gyro (mrad/s) & magnetometer (milli-uT) -> CoreMotion (DU-150).
 * Default OFF (enabled only when boot-args contain token "zizhan_hid_gyro_mag=1") to preserve the
 * verified 40 Hz accelerometer + orientation + <1 W deep-sleep baseline. */
#ifndef ZIZHAN_HID_GYRO_MAG_H
#define ZIZHAN_HID_GYRO_MAG_H

#include <stdint.h>
#include <string.h>

#define ZIZHAN_HID_USAGE_COMPASS 0x08u /* kHIDUsage_AppleVendor_Compass */
#define ZIZHAN_HID_USAGE_GYRO    0x09u /* kHIDUsage_AppleVendor_Gyro */

static inline int zizhan_hid_gyro_mag_enabled(const char *bootargs)
{
    if (!bootargs) {
        return 0;
    }
    const char *needle = "zizhan_hid_gyro_mag=1";
    const size_t nlen = strlen(needle);
    const char *p = bootargs;
    while ((p = strstr(p, needle)) != NULL) {
        const int left_ok = (p == bootargs) || (p[-1] == ' ') || (p[-1] == '\t');
        const char next = p[nlen];
        const int right_ok = (next == '\0') || (next == ' ') || (next == '\t');
        if (left_ok && right_ok) {
            return 1;
        }
        p += nlen;
    }
    return 0;
}

/* SLPI ZIZHAN_SENSOR_GYRO reports mrad/s in Android coordinates; iOS HID gyro expects deg/s
 * with axis sign inversion matching ZIZHAN_SENSOR_ACCEL. Clamped to [-4000, +4000] deg/s. */
static inline double zizhan_gyro_mrad_to_dps(int32_t mrad_s)
{
    const double scale = 180.0 / (1000.0 * 3.14159265358979323846);
    double v = -(double)mrad_s * scale;
    if (v > 4000.0) {
        v = 4000.0;
    } else if (v < -4000.0) {
        v = -4000.0;
    }
    return v;
}

/* SLPI ZIZHAN_SENSOR_MAG reports milli-uT in Android coordinates; iOS HID compass expects uT
 * with axis sign inversion matching ZIZHAN_SENSOR_ACCEL. Clamped to [-5000, +5000] uT. */
static inline double zizhan_mag_milli_ut_to_ut(int32_t milli_ut)
{
    double v = -(double)milli_ut / 1000.0;
    if (v > 5000.0) {
        v = 5000.0;
    } else if (v < -5000.0) {
        v = -5000.0;
    }
    return v;
}

#endif /* ZIZHAN_HID_GYRO_MAG_H */
