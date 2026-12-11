/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DU-209: Pure-C window geometry & zero-size/NaN/Stage-Manager guard for
 * outer-screen narrow aspect fitting (1080x2520 / 540x958) in ui_compat18.c. */
#ifndef ZIZHAN_OUTER_FIT18_H
#define ZIZHAN_OUTER_FIT18_H

#include <math.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct ZizhanOuterRect {
    double x;
    double y;
    double w;
    double h;
} ZizhanOuterRect;

typedef enum ZizhanOuterFitAction {
    ZIZHAN_OUTER_FIT_NOOP = 0,
    ZIZHAN_OUTER_FIT_APPLY = 1,
    ZIZHAN_OUTER_FIT_RESTORE = 2
} ZizhanOuterFitAction;

static inline int zizhan_outer_rect_valid(ZizhanOuterRect r)
{
    if (!isfinite(r.x) || !isfinite(r.y) || !isfinite(r.w) || !isfinite(r.h)) {
        return 0;
    }
    if (r.w < 64.0 || r.h < 64.0 || r.w > 8192.0 || r.h > 8192.0) {
        return 0;
    }
    return 1;
}

static inline int zizhan_outer_rects_equal(ZizhanOuterRect a, ZizhanOuterRect b)
{
    return fabs(a.x - b.x) < 0.5 && fabs(a.y - b.y) < 0.5 &&
           fabs(a.w - b.w) < 0.5 && fabs(a.h - b.h) < 0.5;
}

/*
 * Compute safe target frame when outer 1:1 cover mode toggles.
 * - Rejects zero-size, negative, or NaN/Inf screen or window frames.
 * - Preserves Stage Manager / Split View / Slide Over floating windows
 *   (any non-fullscreen window that was not previously fitted by us).
 * - Centers 540 pt narrow strip on inner 1080x958 (or proportional 50%
 *   strip on rotated 958x1080) and preserves native 1080x2520 outer aspect.
 */
static inline ZizhanOuterFitAction zizhan_outer_fit_compute(
    int fit916,
    int was_fit,
    ZizhanOuterRect screen_bounds,
    ZizhanOuterRect cur_frame,
    ZizhanOuterRect *out_target)
{
    if (!out_target) {
        return ZIZHAN_OUTER_FIT_NOOP;
    }
    if (!zizhan_outer_rect_valid(screen_bounds)) {
        if (!fit916 && was_fit) {
            out_target->x = 0.0;
            out_target->y = 0.0;
            out_target->w = 1080.0;
            out_target->h = 958.0;
            return ZIZHAN_OUTER_FIT_RESTORE;
        }
        return ZIZHAN_OUTER_FIT_NOOP;
    }
    if (!fit916) {
        if (!was_fit) {
            return ZIZHAN_OUTER_FIT_NOOP;
        }
        *out_target = screen_bounds;
        return ZIZHAN_OUTER_FIT_RESTORE;
    }
    if (!zizhan_outer_rect_valid(cur_frame)) {
        return ZIZHAN_OUTER_FIT_NOOP;
    }
    /* Native tall outer display (e.g. 1080x2520 or 540x1260): already narrow portrait. */
    if (screen_bounds.h > screen_bounds.w * 1.8) {
        return ZIZHAN_OUTER_FIT_NOOP;
    }
    /* DU-714: Never halve an already-small screen bounds (even when was_fit!=0),
     * ensuring target_w can never fall below zizhan_outer_rect_valid() minimum. */
    if (screen_bounds.w < 900.0 || screen_bounds.h < 900.0) {
        return ZIZHAN_OUTER_FIT_NOOP;
    }
    /* Preserve Stage Manager / Split View / Slide Over non-fullscreen windows. */
    const int is_full_win =
        (was_fit != 0) ||
        (fabs(cur_frame.x - screen_bounds.x) <= 4.0 &&
         fabs(cur_frame.y - screen_bounds.y) <= 4.0 &&
         cur_frame.w >= screen_bounds.w - 2.0 &&
         cur_frame.h >= screen_bounds.h - 2.0);
    if (!is_full_win) {
        return ZIZHAN_OUTER_FIT_NOOP;
    }
    const double target_w = (screen_bounds.w >= 1000.0) ? 540.0 : (screen_bounds.w * 0.5);
    ZizhanOuterRect target;
    target.x = screen_bounds.x + (screen_bounds.w - target_w) * 0.5;
    target.y = screen_bounds.y;
    target.w = target_w;
    target.h = screen_bounds.h;
    if (!zizhan_outer_rect_valid(target)) {
        return ZIZHAN_OUTER_FIT_NOOP;
    }
    if (zizhan_outer_rects_equal(cur_frame, target)) {
        return ZIZHAN_OUTER_FIT_NOOP;
    }
    *out_target = target;
    return ZIZHAN_OUTER_FIT_APPLY;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_OUTER_FIT18_H */
