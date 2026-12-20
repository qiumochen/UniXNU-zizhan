/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Virtual HID bridge helpers for SLPI sensors + gyro (mrad/s) & magnetometer (milli-uT) -> CoreMotion (DU-150).
 * Default ON under daily profile (SLPI mode 4 + 40 Hz gyro/legacy compass); explicit "=0" or "zizhan_daily=0"
 * disables cleanly. Typed compass events ("=2") remain strictly opt-in until DU-734 live verification. */
#ifndef ZIZHAN_HID_GYRO_MAG_H
#define ZIZHAN_HID_GYRO_MAG_H

#include <math.h>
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

/* OBS-15 (15-B): Gyroscope & magnetometer sign rollback switch.
 * Android SLPI gyro (mrad/s, right-hand CCW positive) and mag (milli-uT) already match
 * Apple CoreMotion's right-hand axes; only the accelerometer requires sign inversion
 * (specific force vs gravity). Default invert=0 (+1.0); explicit zizhan_gyro_invert=1
 * restores legacy -1.0 sign inversion. */
static inline int zizhan_hid_gyro_invert_enabled(const char *bootargs)
{
    char val[32];
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_gyro_invert=", val, sizeof(val))) {
        return strcmp(val, "1") == 0 ? 1 : 0;
    }
    return 0;
}

/* OBS-15 (15-C): Tablet-standard low-tilt orientation switch (default ON: 0.36g / 21.1 deg,
 * 0.15g axis hysteresis, 0.90 flat threshold). Explicit zizhan_orient_low_tilt=0 restores
 * legacy 0.60g / 0.25g / 0.85 thresholds. */
static inline int zizhan_hid_orient_low_tilt_enabled(const char *bootargs)
{
    char val[32];
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_orient_low_tilt=", val, sizeof(val))) {
        return strcmp(val, "0") == 0 ? 0 : 1;
    }
    return 1;
}

/* Phase 101A (OBS-15): Cold-boot unfolded upright orientation seed (wori=4) before SLPI
 * enumerates (18-50s) and during flat/low-tilt FaceUp=5 startup. Default ON; explicit
 * zizhan_unfolded_seed_ori=0 restores legacy unseeded startup (wori=1 sideways). */
static inline int zizhan_hid_unfolded_seed_enabled(const char *bootargs)
{
    char val[32];
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_unfolded_seed_ori=", val, sizeof(val))) {
        return strcmp(val, "0") == 0 ? 0 : 1;
    }
    return 1;
}

/* Phase 101A (OBS-15/16): Symmetric 42 pt 4-edge DIGITIZER_FROM_EDGE_TIP (0x800) thresholds
 * on unfolded 2160x1916 (1080x958 pt) inner screen. Default ON (legacy=0); explicit
 * zizhan_edge_tip_legacy=1 restores legacy iPhone X asymmetric EDGE_SIDE/EDGE_TOP/EDGE_BOTTOM. */
static inline int zizhan_hid_edge_tip_legacy_enabled(const char *bootargs)
{
    char val[32];
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_edge_tip_legacy=", val, sizeof(val))) {
        return strcmp(val, "1") == 0 ? 1 : 0;
    }
    return 0;
}

#define ZIZHAN_SB_ORIENT_READY_NOTIFY     "dev.unixnu.zizhan.sb_orient_ready"
#define ZIZHAN_HID_LAST_TILTED_NOTIFY     "dev.unixnu.zizhan.hid_last_tilted_ori"
#define ZIZHAN_SB_REASSERT_ORIENT_NOTIFY  "dev.unixnu.zizhan.sb_reassert_orient"

/* Phase 102 (OBS-15): Gyroscope angular-rate motion gate during casual pickup / hand swing.
 * Default ON: pauses orientation candidate debounce while |gx|+|gy|+|gz| > 75 deg/s (within 250 ms
 * freshness window) so picking up the unfolded tablet does not false-trigger a 90-deg sideways flip.
 * Explicit zizhan_orient_gyro_gate=0 restores ungated behavior. */
#define ZIZHAN_ORIENT_GYRO_MAX_DPS  75.0
#define ZIZHAN_ORIENT_GYRO_STALE_NS 250000000ULL

static inline int zizhan_hid_orient_gyro_gate_enabled(const char *bootargs)
{
    char val[32];
    if (zizhan_hid_bootarg_last_value(bootargs, "zizhan_orient_gyro_gate=", val, sizeof(val))) {
        return strcmp(val, "0") == 0 ? 0 : 1;
    }
    return 1;
}

static inline int zizhan_orient_gyro_is_swinging(int gate_enabled,
                                                 double gyro_l1_dps,
                                                 uint64_t sample_ns,
                                                 uint64_t last_gyro_ns)
{
    if (!gate_enabled || last_gyro_ns == 0ULL || sample_ns < last_gyro_ns) {
        return 0;
    }
    if ((sample_ns - last_gyro_ns) > ZIZHAN_ORIENT_GYRO_STALE_NS) {
        return 0;
    }
    return gyro_l1_dps > ZIZHAN_ORIENT_GYRO_MAX_DPS ? 1 : 0;
}

/* Phase 101C / 102 (OBS-15): Deterministic unfolded cold-boot seed & dropped-transition reassert
 * handshake state machine. Prevents CoreMotion CLOrientationNotifier deduplication (via 5 -> 60ms -> target)
 * and holds FaceUp/FaceDown briefly right after seed/reassert so SpringBoard completes rotation cleanly. */
typedef struct {
    int seen_real_tilt;
    int handshakes_done;
    int fallback_done;
    unsigned hold_faceup_samples;
} ZizhanUnfoldedSeedState;

static inline int zizhan_hid_seed_should_fire(const ZizhanUnfoldedSeedState *st,
                                              int seed_enabled,
                                              int lid_closed,
                                              int orient_test)
{
    if (!st || !seed_enabled || lid_closed != 0 || orient_test != 0) {
        return 0;
    }
    if (st->seen_real_tilt || st->handshakes_done >= 3) {
        return 0;
    }
    return 1;
}

static inline void zizhan_hid_seed_observe_tilt(ZizhanUnfoldedSeedState *st, int now_held)
{
    if (!st) {
        return;
    }
    if (now_held >= 1 && now_held <= 4) {
        st->seen_real_tilt = 1;
        st->hold_faceup_samples = 0u;
    }
}

/* Decide whether a FaceUp/FaceDown (5/6) transition should be briefly deferred right after a
 * handshake or SpringBoard reassert 5 -> target dispatch so SpringBoard finishes rotating cleanly.
 * Real tilts (1..4) are NEVER suppressed and immediately clear hold_faceup_samples via observe_tilt. */
static inline int zizhan_hid_seed_should_defer_flat(ZizhanUnfoldedSeedState *st, int now_held)
{
    if (!st) {
        return 0;
    }
    if ((now_held == 5 || now_held == 6) && st->hold_faceup_samples > 0u) {
        st->hold_faceup_samples--;
        return 1;
    }
    return 0;
}

/* Return initial HID device orientation usage offset (4 = UIDeviceOrientationLandscapeRight ->
 * UIInterfaceOrientationLandscapeLeft wori=4) on unfolded inner panel, or 0 when disabled or folded. */
static inline int zizhan_hid_initial_seed_orient(int seed_enabled, int lid_closed)
{
    if (!seed_enabled || lid_closed != 0) {
        return 0;
    }
    return 4;
}

#define ZIZHAN_INNER_EDGE_PT 42.0
#define ZIZHAN_INNER_W_PT    1080.0
#define ZIZHAN_INNER_H_PT    958.0
#define ZIZHAN_INNER_EDGE_X  (ZIZHAN_INNER_EDGE_PT / ZIZHAN_INNER_W_PT) /* 0.038889 (42 pt along 1080 pt) */
#define ZIZHAN_INNER_EDGE_Y  (ZIZHAN_INNER_EDGE_PT / ZIZHAN_INNER_H_PT) /* 0.043841 (42 pt along 958 pt) */

/* Decide whether normalized touch-down (nx, ny) in [0, 1]^2 qualifies for DIGITIZER_FROM_EDGE_TIP (0x800).
 * On unfolded inner panel (lid_closed == 0 && !legacy_edge), all 4 physical edges share a symmetric
 * 42 pt (~2.9 mm) hotzone so Control Center / Notification Center pull-down works identically in wori 1/2/3/4.
 * On folded outer cover (lid_closed != 0) or zizhan_edge_tip_legacy=1, keeps original portrait thresholds. */
static inline int zizhan_touch_is_edge(double nx, double ny, int lid_closed, int legacy_edge)
{
    if (legacy_edge || lid_closed != 0) {
        const double edge_side = 16.0 / 375.0;
        const double edge_top = 16.0 / 812.0;
        const double edge_bottom = 34.0 / 812.0;
        return (nx < edge_side || nx > 1.0 - edge_side ||
                ny < edge_top || ny > 1.0 - edge_bottom) ? 1 : 0;
    }
    return (nx < ZIZHAN_INNER_EDGE_X || nx > 1.0 - ZIZHAN_INNER_EDGE_X ||
            ny < ZIZHAN_INNER_EDGE_Y || ny > 1.0 - ZIZHAN_INNER_EDGE_Y) ? 1 : 0;
}

/* SLPI ZIZHAN_SENSOR_GYRO reports mrad/s in right-hand coordinates; iOS HID gyro expects deg/s
 * with matching right-hand sign (sign = +1.0 by default, -1.0 only if invert != 0).
 * Clamped to [-4000, +4000] deg/s. */
static inline double zizhan_gyro_mrad_to_dps_signed(int32_t mrad_s, int invert)
{
    const double scale = 180.0 / (1000.0 * 3.14159265358979323846);
    const double sign = invert ? -1.0 : 1.0;
    double v = sign * (double)mrad_s * scale;
    if (v > 4000.0) {
        v = 4000.0;
    } else if (v < -4000.0) {
        v = -4000.0;
    }
    return v;
}

static inline double zizhan_gyro_mrad_to_dps(int32_t mrad_s)
{
    return zizhan_gyro_mrad_to_dps_signed(mrad_s, 0);
}

/* SLPI ZIZHAN_SENSOR_MAG reports milli-uT in right-hand coordinates; iOS HID compass expects uT
 * with matching right-hand sign (sign = +1.0 by default, -1.0 only if invert != 0).
 * Clamped to [-5000, +5000] uT. */
static inline double zizhan_mag_milli_ut_to_ut_signed(int32_t milli_ut, int invert)
{
    const double sign = invert ? -1.0 : 1.0;
    double v = sign * (double)milli_ut / 1000.0;
    if (v > 5000.0) {
        v = 5000.0;
    } else if (v < -5000.0) {
        v = -5000.0;
    }
    return v;
}

static inline double zizhan_mag_milli_ut_to_ut(int32_t milli_ut)
{
    return zizhan_mag_milli_ut_to_ut_signed(milli_ut, 0);
}

/* DU-501 / OBS-15: Convert a 3-axis SLPI gyro or magnetometer sample safely into bounded iOS HID
 * doubles (handles INT32_MIN/INT32_MAX without signed negation overflow and null output pointers). */
static inline void zizhan_gyro_mag_convert_vec3_signed(
    int32_t x, int32_t y, int32_t z, int is_gyro, int invert, double *ox, double *oy, double *oz)
{
    double vx = is_gyro ? zizhan_gyro_mrad_to_dps_signed(x, invert) : zizhan_mag_milli_ut_to_ut_signed(x, invert);
    double vy = is_gyro ? zizhan_gyro_mrad_to_dps_signed(y, invert) : zizhan_mag_milli_ut_to_ut_signed(y, invert);
    double vz = is_gyro ? zizhan_gyro_mrad_to_dps_signed(z, invert) : zizhan_mag_milli_ut_to_ut_signed(z, invert);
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

static inline void zizhan_gyro_mag_convert_vec3(
    int32_t x, int32_t y, int32_t z, int is_gyro, double *ox, double *oy, double *oz)
{
    zizhan_gyro_mag_convert_vec3_signed(x, y, z, is_gyro, 0, ox, oy, oz);
}

/* OBS-15 (15-C): Pure-C gravity orientation filter with 12-sample debounce.
 * iOS axes: -y down when upright (1=Portrait), +y (2=UpsideDown), -x (3=LandscapeLeft),
 * +x (4=LandscapeRight), -z (5=FaceUp), +z (6=FaceDown).
 * In tablet low-tilt mode (default), check primary-axis tilt (0.36g = 21.1 deg, 0.15g hysteresis)
 * before flat-Z (0.90) so moderate 22-25 deg table/lap tilts reliably rotate while flat/diagonal
 * postures remain stable. When low_tilt == 0 (zizhan_orient_low_tilt=0), preserves legacy 0.85/0.60/0.25. */
typedef struct {
    int current;
    int candidate;
    unsigned stable;
} ZizhanOrientFilter;

static inline void zizhan_orient_filter_seed(ZizhanOrientFilter *f, int initial_orient)
{
    if (!f) {
        return;
    }
    if (initial_orient >= 1 && initial_orient <= 4) {
        f->current = initial_orient;
        f->candidate = 0;
        f->stable = 0;
    }
}

static inline int zizhan_orient_filter_step(ZizhanOrientFilter *f, double x, double y, double z, int low_tilt)
{
    if (!f) {
        return 0;
    }
    const double ax = x < 0.0 ? -x : x;
    const double ay = y < 0.0 ? -y : y;
    const double az = z < 0.0 ? -z : z;
    const double norm2 = x * x + y * y + z * z;
    int now = 0;
    const double min_norm2 = low_tilt ? 0.72 : 0.49;
    const double max_norm2 = low_tilt ? 1.32 : 2.25;
    /* Ignore non-finite / overflowed samples without disturbing running debounce (Host Task #47). */
    if (!isfinite(x) || !isfinite(y) || !isfinite(z) || !isfinite(norm2)) {
        return f->current;
    }
    if (norm2 < min_norm2 || norm2 > max_norm2) {
        if (low_tilt && f->stable > 0u) {
            f->stable--;
        }
        return f->current;
    }
    if (low_tilt) {
        if (ay > 0.36 && ay > ax + 0.18) {
            now = y < 0.0 ? 1 : 2;
        } else if (ax > 0.36 && ax > ay + 0.18) {
            now = x < 0.0 ? 3 : 4;
        } else if (az > 0.90) {
            now = z < 0.0 ? 5 : 6;
        }
    } else {
        if (az > 0.85) {
            now = z < 0.0 ? 5 : 6;
        } else if (ay > 0.6 && ay > ax + 0.25) {
            now = y < 0.0 ? 1 : 2;
        } else if (ax > 0.6 && ax > ay + 0.25) {
            now = x < 0.0 ? 3 : 4;
        }
    }
    if (!now || now == f->current) {
        f->candidate = 0;
        f->stable = 0;
        return f->current;
    }
    if (now != f->candidate) {
        f->candidate = now;
        f->stable = 0;
    }
    if (++f->stable >= 12u) {
        f->current = now;
        f->candidate = 0;
        f->stable = 0;
    }
    return f->current;
}

static inline int zizhan_orient_filter_step_gated(ZizhanOrientFilter *f,
                                                  double x,
                                                  double y,
                                                  double z,
                                                  int low_tilt,
                                                  int gyro_swinging)
{
    if (!f) {
        return 0;
    }
    if (gyro_swinging) {
        if (f->stable > 0u) {
            f->stable--;
        }
        return f->current;
    }
    return zizhan_orient_filter_step(f, x, y, z, low_tilt);
}

#endif /* ZIZHAN_HID_GYRO_MAG_H */
