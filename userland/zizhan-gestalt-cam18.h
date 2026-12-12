/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* OBS-08: MobileGestalt camera capability answer policy for SpringBoard & lsd.
 *
 * Stock /Applications/Camera.app declares SBAppTags = ["still-camera"]. On SM8475
 * (iPad7,12 ADT without an Apple ISP IORegistry node), libMobileGestalt returns false
 * for still-camera / rear-facing-camera / front-facing-camera / video-camera, causing
 * SpringBoard to hide Camera.app from both the Home Screen and App Library even though
 * zizhan exposes live OV13B10 + IMX596 cameras through ZizhanCamStream + AVFoundation.
 *
 * Obfuscated keys are base64(MD5("MGCopyAnswer" + key))[:22], matching libMobileGestalt.
 * Pure C header so host unit tests and arm64 iOS 18 libpong-ui18.dylib share one table.
 */
#ifndef ZIZHAN_GESTALT_CAM18_H
#define ZIZHAN_GESTALT_CAM18_H

#include <stdbool.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

static inline bool zizhan_gestalt_is_camera_cap_key(const char *key)
{
    static const char *const kCameraKeys[] = {
        /* Plain MobileGestalt / SBAppTags capability names */
        "still-camera",
        "rear-facing-camera",
        "front-facing-camera",
        "video-camera",
        "auto-focus-camera",
        "CameraCapability",
        "StillCameraCapability",
        "VideoCameraCapability",
        "RearFacingCameraCapability",
        "FrontFacingCameraCapability",
        /* Obfuscated MobileGestalt keys: base64(MD5("MGCopyAnswer" + key))[:22] */
        "nv4RoLkNoPT0/rsO8Yaiew", /* still-camera */
        "dp7SlZZQotrh8McQoH1xFA", /* rear-facing-camera */
        "mAAbkChrX3bpxPIffHG1BQ", /* front-facing-camera */
        "nteaxwXwZWYUI9z46VDRnA", /* video-camera */
        "o0axLo6LGt8HbuEWdLZ92Q", /* auto-focus-camera */
        "uOwIrmQD0GqKtBErL94XJg", /* CameraCapability */
        "Tu6qpKhMmoKQgOMTB317gQ", /* StillCameraCapability */
        "ZGBeuNOKXTFmdM4TwXsaKQ", /* VideoCameraCapability */
        "qdJCWc+PSnu2Bpa6755rWQ", /* RearFacingCameraCapability */
        "hVVttq0KhS190K5SkaajpQ", /* FrontFacingCameraCapability */
    };
    if (!key || !key[0]) {
        return false;
    }
    for (unsigned i = 0u; i < (unsigned)(sizeof(kCameraKeys) / sizeof(kCameraKeys[0])); ++i) {
        if (strcmp(key, kCameraKeys[i]) == 0) {
            return true;
        }
    }
    return false;
}

static inline bool zizhan_gestalt_has_token(const char *bootargs, const char *token)
{
    if (!bootargs || !token || !token[0]) {
        return false;
    }
    const size_t tlen = strlen(token);
    const char *p = bootargs;
    while ((p = strstr(p, token)) != NULL) {
        const bool left_ok = (p == bootargs || p[-1] == ' ' || p[-1] == '\t');
        const char endc = p[tlen];
        const bool right_ok = (endc == '\0' || endc == ' ' || endc == '\t' || endc == '\n' || endc == '\r');
        if (left_ok && right_ok) {
            return true;
        }
        p += tlen;
    }
    return false;
}

/* Enabled by default under daily profile; opt-out via zizhan_cam_stream=0,
 * zizhan_gestalt_camera=0, or zizhan_daily=0. */
static inline bool zizhan_gestalt_camera_caps_enabled(const char *bootargs)
{
    if (!bootargs) {
        return true;
    }
    if (zizhan_gestalt_has_token(bootargs, "zizhan_gestalt_camera=0")) {
        return false;
    }
    if (zizhan_gestalt_has_token(bootargs, "zizhan_cam_stream=0")) {
        return false;
    }
    if (zizhan_gestalt_has_token(bootargs, "zizhan_daily=0") &&
        !zizhan_gestalt_has_token(bootargs, "zizhan_gestalt_camera=1") &&
        !zizhan_gestalt_has_token(bootargs, "zizhan_cam_stream=1")) {
        return false;
    }
    return true;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_GESTALT_CAM18_H */
