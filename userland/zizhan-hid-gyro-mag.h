/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Virtual HID bridge helpers for SLPI sensors + gyro (mrad/s) & magnetometer (milli-uT) -> CoreMotion (DU-150).
 * Default ON under daily profile (SLPI mode 4 + 40 Hz gyro/legacy compass); explicit "=0" or "zizhan_daily=0"
 * disables cleanly. Typed compass events ("=2") remain strictly opt-in until DU-734 live verification. */
#ifndef ZIZHAN_HID_GYRO_MAG_H
#define ZIZHAN_HID_GYRO_MAG_H

#include <stdint.h>
#include <string.h>

#define ZIZHAN_HID_USAGE_COMPASS 0x08u /* kHIDUsage_AppleVendor_Compass */
#define ZIZHAN_HID_USAGE_GYRO    0x09u /* kHIDUsage_AppleVendor_Gyro */

/* DU-531: Optional typed compass event constants for IOHIDEventCreateCompassEventWithType
 * (type=2 calibrated/3D, subType=1 default). Enabled only when boot-args explicitly opt in
 * via "zizhan_hid_gyro_mag=2" or "zizhan_compass_type=2", keeping the verified
 * zizhan_hid_gyro_mag=1 baseline 100% unchanged. */
#define ZIZHAN_HID_COMPASS_TYPE_CALIBRATED 2u
#define ZIZHAN_HID_COMPASS_SUBTYPE_DEFAULT 1u

static inline int zizhan_hid_bootarg_has_token(const char *bootargs, const char *needle)
{
    if (!bootargs || !needle || !needle[0]) {
        return 0;
    }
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

static inline int zizhan_hid_bootarg_has_key(const char *bootargs, const char *key_eq)
{
    if (!bootargs || !key_eq || !key_eq[0]) {
        return 0;
    }
    const size_t klen = strlen(key_eq);
    const char *p = bootargs;
    while ((p = strstr(p, key_eq)) != NULL) {
        const int left_ok = (p == bootargs) || (p[-1] == ' ') || (p[-1] == '\t');
        if (left_ok) {
            return 1;
        }
        p += klen;
    }
    return 0;
}

static inline int zizhan_hid_bootarg_last_value(const char *bootargs,
                                                const char *key_eq,
                                                char *out,
                                                size_t cap)
{
    if (!bootargs || !key_eq || !key_eq[0] || !out || cap < 2u) {
        return 0;
    }
    const size_t klen = strlen(key_eq);
    int found = 0;
    const char *p = bootargs;
    while (*p) {
        while (*p == ' ' || *p == '\t') {
            ++p;
        }
        if (!*p) {
            break;
        }
        const char *tok = p;
        while (*p && *p != ' ' && *p != '\t') {
            ++p;
        }
        const size_t tlen = (size_t)(p - tok);
        if (tlen >= klen && memcmp(tok, key_eq, klen) == 0) {
            size_t vlen = tlen - klen;
            if (vlen >= cap) {
                vlen = cap - 1u;
            }
            memcpy(out, tok + klen, vlen);
            out[vlen] = '\0';
            found = 1;
        }
    }
    return found;
}

/* SLPI VirtualHID bridge (accel/orientation/ALS + gyro/compass):
 * Default ON unless zizhan_daily=0, pong_adsp=1, or an explicit zizhan_slpi=<non-4> override is set.
 * Last explicit occurrence of each key wins (matching XNU / dedupe_boot_args). */
static inline int zizhan_hid_slpi_enabled(const char *bootargs)
{
    char val[32];
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_slpi=", val, sizeof(val))) {
        return strcmp(val, "4") == 0 ? 1 : 0;
    }
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_gnss=", val, sizeof(val))) {
        if (strcmp(val, "1") == 0 || strcmp(val, "2") == 0) {
            return 1;
        }
    }
    if (zizhan_hid_bootarg_last_value(bootargs, "pong_adsp=", val, sizeof(val)) && strcmp(val, "1") == 0) {
        return 0;
    }
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_daily=", val, sizeof(val)) && strcmp(val, "0") == 0) {
        return 0;
    }
    return 1;
}

/* CoreMotion 40 Hz gyro + legacy compass (DU-150):
 * Default ON unless zizhan_daily=0 or an explicit zizhan_hid_gyro_mag=<non-1,non-2> override (e.g. =0) is set.
 * Last explicit occurrence of each key wins. */
static inline int zizhan_hid_gyro_mag_enabled(const char *bootargs)
{
    char val[32];
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_hid_gyro_mag=", val, sizeof(val))) {
        return (strcmp(val, "1") == 0 || strcmp(val, "2") == 0) ? 1 : 0;
    }
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_daily=", val, sizeof(val)) && strcmp(val, "0") == 0) {
        return 0;
    }
    return 1;
}

static inline int zizhan_hid_compass_typed_enabled(const char *bootargs)
{
    char val[32];
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_compass_type=", val, sizeof(val))) {
        if (strcmp(val, "2") == 0) {
            return 1;
        }
        return 0;
    }
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_hid_gyro_mag=", val, sizeof(val))) {
        return strcmp(val, "2") == 0 ? 1 : 0;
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

/* DU-501: Convert a 3-axis SLPI gyro or magnetometer sample safely into bounded iOS HID doubles
 * (handles INT32_MIN/INT32_MAX without signed negation overflow and null output pointers safely). */
static inline void zizhan_gyro_mag_convert_vec3(
    int32_t x, int32_t y, int32_t z, int is_gyro, double *ox, double *oy, double *oz)
{
    double vx = is_gyro ? zizhan_gyro_mrad_to_dps(x) : zizhan_mag_milli_ut_to_ut(x);
    double vy = is_gyro ? zizhan_gyro_mrad_to_dps(y) : zizhan_mag_milli_ut_to_ut(y);
    double vz = is_gyro ? zizhan_gyro_mrad_to_dps(z) : zizhan_mag_milli_ut_to_ut(z);
    if (ox) {
        *ox = vx;
    }
    if (oy) {
        *oy = vy;
    }
    if (oz) {
        *oz = vz;
    }
}

#endif /* ZIZHAN_HID_GYRO_MAG_H */
