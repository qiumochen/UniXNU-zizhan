/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef ZIZHAN_CB_CM_GUARD18_H
#define ZIZHAN_CB_CM_GUARD18_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* 22H374 (iPadOS 18.7.10) CoreBrightness & CoreMotion crash guards.
 *
 * 1. CoreBrightness CBSliderCommitTelemetry:
 *    -[CBSliderCommitTelemetry fillEntry:withTimestamp:slider:apce:andTrackedState:]
 *    queries [_displayContainer copyPropertyForKey:@"DisplayBrightness"] and
 *    [@"RLuxStats"] and sends -objectForKey: without checking that the result is
 *    an NSDictionary. Without calibrated factory nits tables, DisplayBrightness
 *    returns a scalar NSNumber and crashes backboardd with SIGABRT
 *    (NSInvalidArgumentException), taking down SpringBoard and triggering a
 *    backboardd respawn cascade.
 *
 * 2. CoreMotion CLOrientationNotifier::sendConfiguration() (22H374):
 *    Loads [this + 0x180] (the {0x20, 0x8a} orientation HID device interface)
 *    and dereferences [x0] without a null check. During a backboardd respawn or
 *    orientation virtual HID service re-registration window, CoreMotion clients
 *    (SpringBoard, backboardd, locationd) hit EXC_BAD_ACCESS / SIGSEGV at far=0x0.
 *    Two backboardd crashes within seconds trigger launchd's 8s respawn throttle
 *    (the observed 8s UI freeze after wake/unlock).
 */

/* Exact 22H374 CoreMotion Mach-O UUID: A4C6965C-DAF7-3C11-9FCE-E9C2DBA2C93B */
static const uint8_t ZIZHAN_CM_22H374_UUID[16] = {
    0xa4, 0xc6, 0x96, 0x5c, 0xda, 0xf7, 0x3c, 0x11,
    0x9f, 0xce, 0xe9, 0xc2, 0xdb, 0xa2, 0xc9, 0x3b
};

/* __TEXT base = 0x18f38e000, CLOrientationNotifier::sendConfiguration() = 0x18f6438c0 */
#define ZIZHAN_CM_22H374_SEND_CONFIG_OFF   0x2b58c0ULL
#define ZIZHAN_CM_22H374_DEREF_REL_OFF     0xe8ULL
#define ZIZHAN_CM_22H374_DEV_FIELD_OFF     0x180ULL

/* Four pure callee-saved register stores at entry (no PC-relative instructions). */
static const uint32_t ZIZHAN_CM_22H374_SEND_CONFIG_EXPECTED[4] = {
    0xa9bb67faU, /* stp x26, x25, [sp, #-0x50]! */
    0xa9015ff8U, /* stp x24, x23, [sp, #0x10]   */
    0xa90257f6U, /* stp x22, x21, [sp, #0x20]   */
    0xa9034ff4U  /* stp x20, x19, [sp, #0x30]   */
};

/* Secondary fingerprint at entry + 0xe8 (0x18f6439a8): null deref site. */
static const uint32_t ZIZHAN_CM_22H374_DEREF_EXPECTED[2] = {
    0xf940c260U, /* ldr x0, [x19, #0x180] */
    0xf9400008U  /* ldr x8, [x0]          */
};

/* Exact 22H374 /usr/libexec/locationd Mach-O UUID: 140DD416-ACF5-3587-8D13-867B7AB4D70B.
 * locationd statically links its own copy of CLOrientationNotifier::sendConfiguration()
 * (__TEXT base = 0x100000000, entry = 0x10040eb70, null deref at +0xdc = 0x10040ec4c,
 * same +0x180 hidDriverInterface field offset as CoreMotion.framework). */
static const uint8_t ZIZHAN_LOC_22H374_UUID[16] = {
    0x14, 0x0d, 0xd4, 0x16, 0xac, 0xf5, 0x35, 0x87,
    0x8d, 0x13, 0x86, 0x7b, 0x7a, 0xb4, 0xd7, 0x0b
};

#define ZIZHAN_LOC_22H374_SEND_CONFIG_OFF  0x40eb70ULL
#define ZIZHAN_LOC_22H374_DEREF_REL_OFF    0xdcULL

/* Four pure stack-prologue instructions at 0x10040eb70 (no PC-relative instructions). */
static const uint32_t ZIZHAN_LOC_22H374_SEND_CONFIG_EXPECTED[4] = {
    0xd101c3ffU, /* sub sp, sp, #0x70          */
    0xa9035ff8U, /* stp x24, x23, [sp, #0x30]  */
    0xa90457f6U, /* stp x22, x21, [sp, #0x40]  */
    0xa9054ff4U  /* stp x20, x19, [sp, #0x50]  */
};

/* Virtual HID service open-wait budget in tenths of a second (5.0s vs old 2.0s).
 * Prevents touch.c from tearing down and recreating "Zizhan device orientation"
 * while backboardd is still finishing event-server bring-up. */
#define ZIZHAN_TOUCH_OPEN_TENTHS 50

struct zizhan_cb_tracked_state {
    uint8_t fields[4];
};

static inline bool zizhan_cb_telemetry_should_skip(
    bool guard_disabled,
    bool has_brightness_val,
    bool brightness_is_dict,
    bool has_rlux_val,
    bool rlux_is_dict)
{
    if (guard_disabled) {
        return false;
    }
    if (has_brightness_val && !brightness_is_dict) {
        return true;
    }
    if (has_rlux_val && !rlux_is_dict) {
        return true;
    }
    return false;
}

static inline bool zizhan_coremotion_should_skip_send_config(
    bool guard_disabled,
    uintptr_t notifier_ptr,
    uintptr_t orientation_dev_ptr)
{
    if (guard_disabled) {
        return false;
    }
    if (!notifier_ptr || !orientation_dev_ptr) {
        return true;
    }
    return false;
}

static inline bool zizhan_coremotion_code_matches(
    const uint32_t *entry_words,
    const uint32_t *deref_words)
{
    if (!entry_words || !deref_words) {
        return false;
    }
    for (size_t i = 0; i < 4; ++i) {
        if (entry_words[i] != ZIZHAN_CM_22H374_SEND_CONFIG_EXPECTED[i]) {
            return false;
        }
    }
    for (size_t i = 0; i < 2; ++i) {
        if (deref_words[i] != ZIZHAN_CM_22H374_DEREF_EXPECTED[i]) {
            return false;
        }
    }
    return true;
}

static inline bool zizhan_locationd_code_matches(
    const uint32_t *entry_words,
    const uint32_t *deref_words)
{
    if (!entry_words || !deref_words) {
        return false;
    }
    for (size_t i = 0; i < 4; ++i) {
        if (entry_words[i] != ZIZHAN_LOC_22H374_SEND_CONFIG_EXPECTED[i]) {
            return false;
        }
    }
    for (size_t i = 0; i < 2; ++i) {
        if (deref_words[i] != ZIZHAN_CM_22H374_DEREF_EXPECTED[i]) {
            return false;
        }
    }
    return true;
}

/* 3. CAMetalLayer extended-range pixelFormat fallback (AegirPoster / ClockKitUI on SDR iPad7,12):
 *    -[NUNIAstronomyVistaView initWithFrame:configuration:] -> -[CLKUIMetalQuadView initWithFrame:...]
 *    calls -[CAMetalLayer setPixelFormat:] with BGRA10_XR/BGR10_XR/RGBA16Float, which raises
 *    CAMetalLayerInvalid ('unsupported extended range format') on SDR displays. Map XR formats to
 *    their matching 8-bit SDR counterparts so ClockKitUI builds a matching render pipeline.
 *    Opt-out: zizhan_cametal_xr_guard=0. */
#define ZIZHAN_MTL_PF_BGRA8_UNORM      80ULL
#define ZIZHAN_MTL_PF_BGRA8_UNORM_SRGB 81ULL
#define ZIZHAN_MTL_PF_RGBA16_FLOAT     115ULL
#define ZIZHAN_MTL_PF_BGRA10_XR        552ULL
#define ZIZHAN_MTL_PF_BGRA10_XR_SRGB   553ULL
#define ZIZHAN_MTL_PF_BGR10_XR         554ULL
#define ZIZHAN_MTL_PF_BGR10_XR_SRGB    555ULL

static inline uint64_t zizhan_mtl_xr_fallback_format(bool guard_disabled, uint64_t pixel_format)
{
    if (guard_disabled) {
        return pixel_format;
    }
    if (pixel_format == ZIZHAN_MTL_PF_BGRA10_XR_SRGB ||
        pixel_format == ZIZHAN_MTL_PF_BGR10_XR_SRGB) {
        return ZIZHAN_MTL_PF_BGRA8_UNORM_SRGB;
    }
    if (pixel_format == ZIZHAN_MTL_PF_BGRA10_XR ||
        pixel_format == ZIZHAN_MTL_PF_BGR10_XR) {
        return ZIZHAN_MTL_PF_BGRA8_UNORM;
    }
    return pixel_format;
}

static inline uint64_t zizhan_cametal_xr_fallback_format(bool guard_disabled, uint64_t pixel_format)
{
    if (guard_disabled) {
        return pixel_format;
    }
    if (pixel_format == ZIZHAN_MTL_PF_RGBA16_FLOAT) {
        return ZIZHAN_MTL_PF_BGRA8_UNORM;
    }
    return zizhan_mtl_xr_fallback_format(false, pixel_format);
}

#endif
