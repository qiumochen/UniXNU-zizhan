/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "../../../userland/zizhan-ui-proc-policy18.h"
#include "../../../userland/zizhan-gestalt-cam18.h"
#include <assert.h>
#include <stdio.h>

int main(void)
{
    /* 1. Photos AND MobileSlideShow must NOT be treated as core daemons/shells,
     * and MUST receive BOTH photos_context_image AND outer 9:16 app_sandbox_compat + location hooks! */
    const char *photos_names[2] = {"Photos", "MobileSlideShow"};
    for (unsigned i = 0u; i < 2u; ++i) {
        assert(!zizhan_ui18_is_core_daemon_or_shell(photos_names[i]));
        assert(zizhan_ui18_is_photos_process(photos_names[i]));
        ZizhanUi18ProcPlan p = zizhan_ui18_classify_process(photos_names[i]);
        assert(p.is_core_daemon_or_shell == 0u);
        assert(p.is_photos_app == 1u);
        assert(p.install_photos_context_hook == 1u);
        assert(p.install_app_sandbox_cover_hook == 1u);
        assert(p.install_cllocation_hook == 1u);
        assert(p.install_avcapture_hook == 1u);
        assert(p.early_exit_only == 0u);
    }

    /* 2. SpringBoard and Preferences stay core phone shells without app-sandbox cover hooks */
    const char *shells[2] = {"SpringBoard", "Preferences"};
    for (unsigned i = 0u; i < 2u; ++i) {
        assert(zizhan_ui18_is_core_daemon_or_shell(shells[i]));
        assert(!zizhan_ui18_is_photos_process(shells[i]));
        ZizhanUi18ProcPlan p = zizhan_ui18_classify_process(shells[i]);
        assert(p.is_core_daemon_or_shell == 1u);
        assert(p.is_phone_ui_shell == 1u);
        assert(p.install_photos_context_hook == 0u);
        assert(p.install_app_sandbox_cover_hook == 0u);
        assert(p.install_assistant_defaults == 1u);
    }

    /* 3. Core background daemons stay isolated from app-sandbox hooks */
    const char *daemons[] = {
        "backboardd", "containermanagerd", "containermanagerd_system",
        "usermanagerd", "lsd", "installd", "pkd", "runningboardd", "PosterBoard", "weatherd"
    };
    for (unsigned i = 0u; i < sizeof(daemons) / sizeof(daemons[0]); ++i) {
        assert(zizhan_ui18_is_core_daemon_or_shell(daemons[i]));
        ZizhanUi18ProcPlan p = zizhan_ui18_classify_process(daemons[i]);
        assert(p.is_core_daemon_or_shell == 1u);
        assert(p.install_app_sandbox_cover_hook == 0u);
        assert(p.install_photos_context_hook == 0u);
    }

    /* 4. Third-party and stock non-Photos apps (including Safari & Notes) get outer 9:16 cover + location + avcapture */
    const char *apps[] = {"MobileSafari", "MobileNotes", "AppStore", "WeChat", "ZizhanCompatSuite"};
    for (unsigned i = 0u; i < sizeof(apps) / sizeof(apps[0]); ++i) {
        assert(!zizhan_ui18_is_core_daemon_or_shell(apps[i]));
        assert(!zizhan_ui18_is_photos_process(apps[i]));
        ZizhanUi18ProcPlan p = zizhan_ui18_classify_process(apps[i]);
        assert(p.is_core_daemon_or_shell == 0u);
        assert(p.is_photos_app == 0u);
        assert(p.install_photos_context_hook == 0u);
        assert(p.install_app_sandbox_cover_hook == 1u);
        assert(p.install_cllocation_hook == 1u);
        assert(p.install_avcapture_hook == 1u);
    }

    /* 5. InputUI early exit installs assistant defaults only */
    ZizhanUi18ProcPlan in_ui = zizhan_ui18_classify_process("InputUI");
    assert(in_ui.early_exit_only == 1u && in_ui.install_assistant_defaults == 1u);
    assert(in_ui.install_app_sandbox_cover_hook == 0u);

    /* 6. DU-685, OBS-06 & UAT-44: Media/photo/vision analysis & Spotlight/search daemons early-exit with MPS/Metal guards only */
    const char *media_daemons[] = {
        "mediaanalysisd-service", "mediaanalysisd", "photoanalysisd",
        "Spotlight", "searchd", "corespotlightd", "MediaRemoteUI",
        "spotlightknowledged", "mediaartworkd", "ImageConversionService",
        "VideoConversionService", "visionhwserverd"
    };
    for (unsigned i = 0u; i < sizeof(media_daemons) / sizeof(media_daemons[0]); ++i) {
        assert(zizhan_ui18_is_media_analysis_process(media_daemons[i]));
        assert(!zizhan_ui18_is_photos_process(media_daemons[i]));
        ZizhanUi18ProcPlan p = zizhan_ui18_classify_process(media_daemons[i]);
        assert(p.is_core_daemon_or_shell == 1u);
        assert(p.early_exit_only == 1u);
        assert(p.install_app_sandbox_cover_hook == 0u);
        assert(p.install_cllocation_hook == 0u);
        assert(p.install_avcapture_hook == 0u);
        assert(p.install_photos_context_hook == 0u);
    }
    assert(!zizhan_ui18_is_media_analysis_process(NULL));
    assert(!zizhan_ui18_is_media_analysis_process(""));
    assert(!zizhan_ui18_is_media_analysis_process("MobileSlideShow"));

    /* 7. OBS-08: MobileGestalt camera capability keys & boot-arg opt-out switches */
    const char *cam_keys[] = {
        "still-camera", "nv4RoLkNoPT0/rsO8Yaiew",
        "rear-facing-camera", "dp7SlZZQotrh8McQoH1xFA",
        "front-facing-camera", "mAAbkChrX3bpxPIffHG1BQ",
        "video-camera", "nteaxwXwZWYUI9z46VDRnA",
        "auto-focus-camera", "o0axLo6LGt8HbuEWdLZ92Q",
        "CameraCapability", "uOwIrmQD0GqKtBErL94XJg",
        "RearFacingCameraCapability", "qdJCWc+PSnu2Bpa6755rWQ",
        "FrontFacingCameraCapability", "hVVttq0KhS190K5SkaajpQ"
    };
    for (unsigned i = 0u; i < sizeof(cam_keys) / sizeof(cam_keys[0]); ++i) {
        assert(zizhan_gestalt_is_camera_cap_key(cam_keys[i]));
    }
    assert(!zizhan_gestalt_is_camera_cap_key(NULL));
    assert(!zizhan_gestalt_is_camera_cap_key(""));
    assert(!zizhan_gestalt_is_camera_cap_key("HasBaseband"));
    assert(!zizhan_gestalt_is_camera_cap_key("DeviceSupportsASTC"));
    assert(zizhan_gestalt_camera_caps_enabled(""));
    assert(zizhan_gestalt_camera_caps_enabled("-v keepsyms=1"));
    assert(!zizhan_gestalt_camera_caps_enabled("zizhan_cam_stream=0"));
    assert(!zizhan_gestalt_camera_caps_enabled("zizhan_gestalt_camera=0"));
    assert(!zizhan_gestalt_camera_caps_enabled("zizhan_daily=0"));
    assert(zizhan_gestalt_camera_caps_enabled("zizhan_daily=0 zizhan_gestalt_camera=1"));

    puts("PASS photos-proc-match: Photos/Spotlight MPS policy & OBS-08 MobileGestalt camera keys");
    return 0;
}
