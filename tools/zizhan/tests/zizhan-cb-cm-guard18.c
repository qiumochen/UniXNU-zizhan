/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "zizhan-cb-cm-guard18.h"

static void test_cb_telemetry_guard(void)
{
    /* DisplayBrightness scalar NSNumber (not NSDictionary) -> MUST skip */
    assert(zizhan_cb_telemetry_should_skip(false, true, false, false, false));
    /* DisplayBrightness is dict, RLuxStats is non-dict -> MUST skip */
    assert(zizhan_cb_telemetry_should_skip(false, true, true, true, false));
    /* Both absent (nil) -> safe to let original handle nil */
    assert(!zizhan_cb_telemetry_should_skip(false, false, false, false, false));
    /* Both proper dictionaries -> allow original */
    assert(!zizhan_cb_telemetry_should_skip(false, true, true, true, true));
    /* Opt-out boot-arg zizhan_cb_telemetry_guard=0 -> never skip */
    assert(!zizhan_cb_telemetry_should_skip(true, true, false, true, false));
}

static void test_coremotion_send_config_guard(void)
{
    /* Null notifier or null orientation HID device at +0x180 -> MUST skip */
    assert(zizhan_coremotion_should_skip_send_config(false, 0, 0));
    assert(zizhan_coremotion_should_skip_send_config(false, 0x12340000ULL, 0));
    assert(zizhan_coremotion_should_skip_send_config(false, 0, 0x56780000ULL));
    /* Valid notifier and non-null orientation device -> allow original */
    assert(!zizhan_coremotion_should_skip_send_config(false, 0x12340000ULL, 0x56780000ULL));
    /* Opt-out boot-arg zizhan_coremotion_guard=0 -> never skip */
    assert(!zizhan_coremotion_should_skip_send_config(true, 0x12340000ULL, 0));

    /* Exact 22H374 CoreMotion instruction fingerprint matching */
    uint32_t entry[4];
    uint32_t deref[2];
    memcpy(entry, ZIZHAN_CM_22H374_SEND_CONFIG_EXPECTED, sizeof(entry));
    memcpy(deref, ZIZHAN_CM_22H374_DEREF_EXPECTED, sizeof(deref));
    assert(zizhan_coremotion_code_matches(entry, deref));
    assert(!zizhan_coremotion_code_matches(NULL, deref));
    assert(!zizhan_coremotion_code_matches(entry, NULL));

    /* Any single-word mismatch in entry or deref site must refuse patching */
    entry[2] ^= 1u;
    assert(!zizhan_coremotion_code_matches(entry, deref));
    entry[2] ^= 1u;
    deref[1] ^= 1u;
    assert(!zizhan_coremotion_code_matches(entry, deref));

    /* Exact 22H374 locationd statically-linked CLOrientationNotifier::sendConfiguration() */
    uint32_t loc_entry[4];
    memcpy(loc_entry, ZIZHAN_LOC_22H374_SEND_CONFIG_EXPECTED, sizeof(loc_entry));
    memcpy(deref, ZIZHAN_CM_22H374_DEREF_EXPECTED, sizeof(deref));
    assert(zizhan_locationd_code_matches(loc_entry, deref));
    assert(!zizhan_locationd_code_matches(NULL, deref));
    assert(!zizhan_locationd_code_matches(loc_entry, NULL));
    assert(!zizhan_locationd_code_matches(entry, deref));
    loc_entry[0] ^= 1u;
    assert(!zizhan_locationd_code_matches(loc_entry, deref));
    loc_entry[0] ^= 1u;
    deref[0] ^= 1u;
    assert(!zizhan_locationd_code_matches(loc_entry, deref));
    assert((ZIZHAN_LOC_22H374_SEND_CONFIG_OFF & 0xfffULL) <= 0x1000ULL - 16ULL);

    /* Struct ABI check: TrackedState is 4 packed booleans */
    assert(sizeof(struct zizhan_cb_tracked_state) == 4u);
    assert(ZIZHAN_TOUCH_OPEN_TENTHS >= 50);
}

static void test_cametal_xr_guard(void)
{
    assert(zizhan_cametal_xr_fallback_format(false, ZIZHAN_MTL_PF_BGRA10_XR) == ZIZHAN_MTL_PF_BGRA8_UNORM);
    assert(zizhan_cametal_xr_fallback_format(false, ZIZHAN_MTL_PF_BGR10_XR) == ZIZHAN_MTL_PF_BGRA8_UNORM);
    assert(zizhan_cametal_xr_fallback_format(false, ZIZHAN_MTL_PF_RGBA16_FLOAT) == ZIZHAN_MTL_PF_BGRA8_UNORM);
    assert(zizhan_cametal_xr_fallback_format(false, ZIZHAN_MTL_PF_BGRA10_XR_SRGB) == ZIZHAN_MTL_PF_BGRA8_UNORM_SRGB);
    assert(zizhan_cametal_xr_fallback_format(false, ZIZHAN_MTL_PF_BGR10_XR_SRGB) == ZIZHAN_MTL_PF_BGRA8_UNORM_SRGB);
    /* Normal SDR formats pass through untouched */
    assert(zizhan_cametal_xr_fallback_format(false, ZIZHAN_MTL_PF_BGRA8_UNORM) == ZIZHAN_MTL_PF_BGRA8_UNORM);
    assert(zizhan_cametal_xr_fallback_format(false, ZIZHAN_MTL_PF_BGRA8_UNORM_SRGB) == ZIZHAN_MTL_PF_BGRA8_UNORM_SRGB);
    /* Opt-out preserves original XR format */
    assert(zizhan_cametal_xr_fallback_format(true, ZIZHAN_MTL_PF_BGRA10_XR) == ZIZHAN_MTL_PF_BGRA10_XR);
    assert(zizhan_cametal_xr_fallback_format(true, ZIZHAN_MTL_PF_BGRA10_XR_SRGB) == ZIZHAN_MTL_PF_BGRA10_XR_SRGB);

    /* Metal descriptor XR clamp maps 10-bit XR to 8-bit SDR while preserving RGBA16Float offscreen */
    assert(zizhan_mtl_xr_fallback_format(false, ZIZHAN_MTL_PF_BGR10_XR_SRGB) == ZIZHAN_MTL_PF_BGRA8_UNORM_SRGB);
    assert(zizhan_mtl_xr_fallback_format(false, ZIZHAN_MTL_PF_BGRA10_XR_SRGB) == ZIZHAN_MTL_PF_BGRA8_UNORM_SRGB);
    assert(zizhan_mtl_xr_fallback_format(false, ZIZHAN_MTL_PF_BGR10_XR) == ZIZHAN_MTL_PF_BGRA8_UNORM);
    assert(zizhan_mtl_xr_fallback_format(false, ZIZHAN_MTL_PF_BGRA10_XR) == ZIZHAN_MTL_PF_BGRA8_UNORM);
    assert(zizhan_mtl_xr_fallback_format(false, ZIZHAN_MTL_PF_RGBA16_FLOAT) == ZIZHAN_MTL_PF_RGBA16_FLOAT);
    assert(zizhan_mtl_xr_fallback_format(true, ZIZHAN_MTL_PF_BGR10_XR_SRGB) == ZIZHAN_MTL_PF_BGR10_XR_SRGB);
}

int main(void)
{
    test_cb_telemetry_guard();
    test_coremotion_send_config_guard();
    test_cametal_xr_guard();
    puts("PASS: CoreBrightness telemetry, CoreMotion sendConfiguration & CAMetalLayer XR guards verified");
    return 0;
}
