/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* OBS-16: Pure-C state machine for Control Center cold-boot prewarm and first-pull Page 1
 * module container visibility recovery in 22H374 SpringBoard (ControlCenterUI).
 *
 * Root cause (Carbon R10):
 * 1. On cold boot, CCUIPagingViewController never runs viewWillAppear: before the first pull.
 *    fullyDismissedState sets caAnimationContainerView.alpha = 0.0, then snappedPresentationProgress
 *    jumps 0 -> 1 on a 48-64 pt pull, while late-arriving Page 1 modules hit
 *    pagingViewControllerDidAddModuleView: during presenting(1)/presented(2) where 22H374 returns
 *    nil (only matching dismissing==3), leaving Page 1 completely blank (alpha=0).
 * 2. Premature _evaluatePresentationContinuationIntoPagingWithLocation: during the first
 *    presentation cycle can spill the pull straight into the vertical pager.
 *
 * Rollback switch: boot-arg zizhan_cc_first_pull_fix=0 disables all prewarm and swizzle hooks. */
#ifndef ZIZHAN_CC_FIX18_H
#define ZIZHAN_CC_FIX18_H

#include <math.h>
#include <stddef.h>

typedef struct {
    int prewarm_done;
    int first_presentation_active;
    int first_presentation_completed;
    unsigned suppress_continuation_count;
    unsigned repair_passes;
    unsigned repaired_containers;
} ZizhanCcFirstPullState;

/* Trigger one-shot prewarm only while Control Center is fully dismissed (presentationState == 0). */
static inline int zizhan_cc_should_prewarm(int enabled, long presentation_state, int prewarm_done)
{
    if (!enabled || prewarm_done) {
        return 0;
    }
    return presentation_state == 0L ? 1 : 0;
}

/* Called at the start of _beginPresentationAnimated:interactive:.
 * Returns 1 when entering the first-presentation guarded cycle (caller should force
 * scrollToDefaultPageAnimated:NO completion:nil); returns 0 for subsequent presentations. */
static inline int zizhan_cc_on_begin_presentation(ZizhanCcFirstPullState *st, int enabled)
{
    if (!st || !enabled) {
        return 0;
    }
    if (!st->first_presentation_completed) {
        st->first_presentation_active = 1;
        return 1;
    }
    return 0;
}

/* Called inside _evaluatePresentationContinuationIntoPagingWithLocation:.
 * Suppresses premature spillover into paging ONLY during the first presentation cycle;
 * once Control Center finishes presenting (state==2), subsequent swipes page freely to Page 2. */
static inline int zizhan_cc_should_suppress_continuation(ZizhanCcFirstPullState *st, int enabled)
{
    if (!st || !enabled) {
        return 0;
    }
    if (st->first_presentation_active && !st->first_presentation_completed) {
        st->suppress_continuation_count++;
        return 1;
    }
    return 0;
}

/* Decide whether to run module container alpha/transform repair pass.
 * Never touches expanded modules (expanded_module_count > 0). */
static inline int zizhan_cc_should_repair_modules(int enabled,
                                                  double snapped_progress,
                                                  long presentation_state,
                                                  unsigned long expanded_module_count)
{
    if (!enabled || expanded_module_count != 0UL) {
        return 0;
    }
    if (snapped_progress >= 0.999 || presentation_state == 2L) {
        return 1;
    }
    return 0;
}

/* Check whether a module's caAnimationContainerView / c2AnimationContainerView is stuck invisible
 * (alpha < 0.99) or has a non-identity 2D affine transform. */
static inline int zizhan_cc_needs_container_repair(double alpha,
                                                   double a, double b,
                                                   double c, double d,
                                                   double tx, double ty)
{
    if (isnan(alpha) || alpha < 0.99) {
        return 1;
    }
    if (isnan(a) || isnan(b) || isnan(c) || isnan(d) || isnan(tx) || isnan(ty)) {
        return 1;
    }
    if (fabs(a - 1.0) > 1e-3 || fabs(b) > 1e-3 ||
        fabs(c) > 1e-3 || fabs(d - 1.0) > 1e-3 ||
        fabs(tx) > 0.5 || fabs(ty) > 0.5) {
        return 1;
    }
    return 0;
}

/* Called at the end of _endPresentationWithUUID:.
 * Releases the first-presentation continuation guard once presentationState reaches 2 (presented).
 * If the first pull was cancelled back to 0 (dismissed), keeps first_presentation_completed=0
 * so the next full presentation still receives first-pull protection. */
static inline void zizhan_cc_on_end_presentation(ZizhanCcFirstPullState *st, long presentation_state)
{
    if (!st) {
        return;
    }
    if (st->first_presentation_active) {
        st->first_presentation_active = 0;
        if (presentation_state == 2L) {
            st->first_presentation_completed = 1;
        }
    }
}

#endif /* ZIZHAN_CC_FIX18_H */
