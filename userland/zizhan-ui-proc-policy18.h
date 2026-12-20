/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DAILY-02 (D2-05): Zizhan UI18 process classification & Photos/MobileSlideShow policy.
 *
 * Fixes two defects in userland/ui_compat18.c (lines 4459-4516):
 *  1. "Photos" was mistakenly listed in is_core_daemon_or_shell(), causing it to bypass
 *     zizhan_app_sandbox_compat_policy() (outer 1080x2520 9:16 centered window constraint
 *     and UIImpactFeedbackGenerator shim) and zizhan_cllocation_policy().
 *  2. Only "!strcmp(name, \"Photos\")" was checked for photos_context_image, missing the
 *     canonical 22H374 bundle executable name "MobileSlideShow", and returning early before
 *     general app compatibility hooks could attach.
 *
 * Gate B merge 2-line hook point in userland/ui_compat18.c:
 *   1. #include "zizhan-ui-proc-policy18.h"  (replace is_core_daemon_or_shell body with zizhan_ui18_is_core_daemon_or_shell)
 *   2. If zizhan_ui18_is_photos_process(name), install photos_context_image via dispatch_once BEFORE
 *      entering the !zizhan_ui18_is_core_daemon_or_shell(name) app-sandbox/cover-9:16 hook block.
 */
#ifndef ZIZHAN_UI_PROC_POLICY18_H
#define ZIZHAN_UI_PROC_POLICY18_H

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint8_t is_core_daemon_or_shell;
    uint8_t is_photos_app;
    uint8_t is_phone_ui_shell;
    uint8_t install_photos_context_hook;
    uint8_t install_app_sandbox_cover_hook;
    uint8_t install_cllocation_hook;
    uint8_t install_avcapture_hook;
    uint8_t install_assistant_defaults;
    uint8_t early_exit_only;
} ZizhanUi18ProcPlan;

static inline bool zizhan_ui18_is_photos_process(const char *name)
{
    if (!name || !name[0]) {
        return false;
    }
    return strcmp(name, "Photos") == 0 || strcmp(name, "MobileSlideShow") == 0;
}

/* DU-685, OBS-06 & Phase 89: Background media/photo analysis XPC daemons, Spotlight/searchd,
 * and MediaRemoteUI (lock-screen artwork Gaussian blur) invoke MetalPerformanceShaders
 * (MPSCNNNeuronLinear / MPSImageGaussianBlur initWithDevice:) and abort at MPSKernel.mm:60
 * on unsupported non-Apple Metal devices. They need ONLY the global _MTLDevice/MPSKernel
 * guard (nb_render_encoder_image) and MUST NOT install UIKit/SpringBoard/AVCapture/outer hooks. */
static inline bool zizhan_ui18_is_media_analysis_process(const char *name)
{
    if (!name || !name[0]) {
        return false;
    }
    return strcmp(name, "mediaanalysisd-service") == 0 ||
           strcmp(name, "mediaanalysisd") == 0 ||
           strcmp(name, "photoanalysisd") == 0 ||
           strcmp(name, "Spotlight") == 0 ||
           strcmp(name, "searchd") == 0 ||
           strcmp(name, "corespotlightd") == 0 ||
           strcmp(name, "spotlightknowledged") == 0 ||
           strcmp(name, "mediaartworkd") == 0 ||
           strcmp(name, "ImageConversionService") == 0 ||
           strcmp(name, "VideoConversionService") == 0 ||
           strcmp(name, "visionhwserverd") == 0 ||
           strcmp(name, "MediaRemoteUI") == 0;
}

static inline bool zizhan_ui18_is_core_daemon_or_shell(const char *name)
{
    static const char *const kCore[] = {
        "SpringBoard",
        "backboardd",
        "Preferences",
        "containermanagerd",
        "containermanagerd_system",
        "usermanagerd",
        "lsd",
        "installd",
        "pkd",
        "runningboardd",
        "PosterBoard",
        "weatherd",
    };
    if (!name || !name[0]) {
        return false;
    }
    for (unsigned i = 0; i < sizeof(kCore) / sizeof(kCore[0]); ++i) {
        if (strcmp(name, kCore[i]) == 0) {
            return true;
        }
    }
    return false;
}

static inline ZizhanUi18ProcPlan zizhan_ui18_classify_process(const char *name)
{
    ZizhanUi18ProcPlan plan;
    memset(&plan, 0, sizeof(plan));
    if (!name || !name[0]) {
        plan.early_exit_only = 1u;
        return plan;
    }
    if (strcmp(name, "weatherd") == 0) {
        plan.is_core_daemon_or_shell = 1u;
        plan.early_exit_only = 1u;
        return plan;
    }
    if (strcmp(name, "InputUI") == 0) {
        plan.install_assistant_defaults = 1u;
        plan.early_exit_only = 1u;
        return plan;
    }
    if (zizhan_ui18_is_media_analysis_process(name)) {
        plan.is_core_daemon_or_shell = 1u;
        plan.early_exit_only = 1u;
        return plan;
    }
    if (zizhan_ui18_is_photos_process(name)) {
        plan.is_photos_app = 1u;
        plan.install_photos_context_hook = 1u;
        plan.install_app_sandbox_cover_hook = 1u;
        plan.install_cllocation_hook = 1u;
        plan.install_avcapture_hook = 1u;
        return plan;
    }
    if (!zizhan_ui18_is_core_daemon_or_shell(name)) {
        plan.install_app_sandbox_cover_hook = 1u;
        plan.install_cllocation_hook = 1u;
        plan.install_avcapture_hook = 1u;
        return plan;
    }
    plan.is_core_daemon_or_shell = 1u;
    if (strcmp(name, "SpringBoard") == 0 || strcmp(name, "Preferences") == 0) {
        plan.is_phone_ui_shell = 1u;
        plan.install_assistant_defaults = 1u;
    }
    return plan;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_UI_PROC_POLICY18_H */
