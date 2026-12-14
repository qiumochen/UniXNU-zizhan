/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DU-810 Experiment O-1 Hypothesis 2/3: opt-in (zizhan_outer_native=1, default 0)
 * userland CADisplay mode switcher driven by kern.zizhan_outer_mode or disp0
 * IORegistry property ZizhanWantedOuterMode (1=inner 2160x1916, 2=outer 1080x2520).
 *
 * When zizhan_outer_native=0 (default on main), nothing in this file activates.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint32_t width;
    uint32_t height;
    uint32_t preferred_scale;
} ZizhanCaModeDesc;

/* Pure-C mode matcher tested on host under ASan/UBSan.
 * mode_id: 1 = inner (2160x1916), 2 = outer (1080x2520).
 * Returns index in [0, count-1], or -1 if no mode matches. */
static inline int zizhan_outer_native18_pick_mode_index(const ZizhanCaModeDesc *modes,
                                                        size_t count,
                                                        int target_mode_id,
                                                        uint32_t inner_w,
                                                        uint32_t inner_h) {
    if (!modes || count == 0u) {
        return -1;
    }
    uint32_t want_w = 0u, want_h = 0u;
    if (target_mode_id == 1) {
        want_w = inner_w ? inner_w : 2160u;
        want_h = inner_h ? inner_h : 1916u;
    } else if (target_mode_id == 2) {
        want_w = 1080u;
        want_h = 2520u;
    } else {
        return -1;
    }
    int best = -1;
    uint64_t best_scale = 0ull;
    for (size_t i = 0u; i < count; ++i) {
        const int direct = (modes[i].width == want_w && modes[i].height == want_h);
        const int swapped = (modes[i].width == want_h && modes[i].height == want_w);
        if (direct || swapped) {
            /* Prefer exact orientation match, then higher scale (e.g. @3x for outer). */
            const uint64_t rank = (direct ? 100ull : 10ull) + (uint64_t)modes[i].preferred_scale;
            if (best < 0 || rank > best_scale) {
                best = (int)i;
                best_scale = rank;
            }
        }
    }
    return best;
}

#ifndef ZIZHAN_OUTER_NATIVE18_HOST_TEST

#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <dispatch/dispatch.h>

typedef struct {
    double x, y, w, h;
} ZizhanCaRect;

static int g_zizhan_outer_native18_started = 0;
static int g_zizhan_outer_native18_last_mode = 1;
static int g_zizhan_outer_native18_logged_modes = 0;
static int g_zizhan_outer_native18_sysctl_err_logged = 0;
static int g_zizhan_outer_native18_ioreg_ok_logged = 0;
static uint32_t g_zizhan_outer_native18_mfb_svc = 0u;

static int zizhan_outer_native18_read_wanted_mode(int *out_mode) {
    if (!out_mode) {
        return 0;
    }
    /* Path 1: sysctl (fast when allowed by process sandbox) */
    int mode = 0;
    size_t sz = sizeof(mode);
    if (sysctlbyname("kern.zizhan_outer_mode", &mode, &sz, NULL, 0) == 0 &&
        (mode == 1 || mode == 2)) {
        *out_mode = mode;
        return 1;
    }
    if (!g_zizhan_outer_native18_sysctl_err_logged) {
        g_zizhan_outer_native18_sysctl_err_logged = 1;
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: sysctl kern.zizhan_outer_mode failed errno=%d; using IORegistry fallback\n",
                errno);
    }

    /* Path 2: IORegistry property ZizhanWantedOuterMode on IOMobileFramebuffer (sandbox-safe) */
    typedef CFMutableDictionaryRef (*matching_fn_t)(const char *);
    typedef uint32_t (*get_svc_fn_t)(uint32_t, CFDictionaryRef);
    typedef CFTypeRef (*create_prop_fn_t)(uint32_t, CFStringRef, CFAllocatorRef, uint32_t);
    static matching_fn_t fn_match = NULL;
    static get_svc_fn_t fn_get_svc = NULL;
    static create_prop_fn_t fn_prop = NULL;
    static int resolved = 0;
    if (!resolved) {
        resolved = 1;
        fn_match = (matching_fn_t)dlsym(RTLD_DEFAULT, "IOServiceMatching");
        fn_get_svc = (get_svc_fn_t)dlsym(RTLD_DEFAULT, "IOServiceGetMatchingService");
        fn_prop = (create_prop_fn_t)dlsym(RTLD_DEFAULT, "IORegistryEntryCreateCFProperty");
    }
    if (!fn_match || !fn_get_svc || !fn_prop) {
        return 0;
    }
    if (g_zizhan_outer_native18_mfb_svc == 0u) {
        CFMutableDictionaryRef dict = fn_match("IOMobileFramebuffer");
        if (dict) {
            g_zizhan_outer_native18_mfb_svc = fn_get_svc(0u, dict);
        }
    }
    if (g_zizhan_outer_native18_mfb_svc == 0u) {
        return 0;
    }
    CFTypeRef prop = fn_prop(g_zizhan_outer_native18_mfb_svc,
                             CFSTR("ZizhanWantedOuterMode"),
                             kCFAllocatorDefault, 0u);
    if (!prop) {
        return 0;
    }
    int ok = 0;
    if (CFGetTypeID(prop) == CFNumberGetTypeID()) {
        int32_t v = 0;
        if (CFNumberGetValue((CFNumberRef)prop, kCFNumberSInt32Type, &v) && (v == 1 || v == 2)) {
            *out_mode = (int)v;
            ok = 1;
            if (!g_zizhan_outer_native18_ioreg_ok_logged) {
                g_zizhan_outer_native18_ioreg_ok_logged = 1;
                fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: IORegistry ZizhanWantedOuterMode readable (val=%d)\n", (int)v);
            }
        }
    }
    CFRelease(prop);
    return ok;
}

static void zizhan_outer_native18_log_uiscreen(const char *tag) {
    Class scr_cls = objc_getClass("UIScreen");
    if (!scr_cls) {
        return;
    }
    SEL main_sel = sel_registerName("mainScreen");
    if (!class_getClassMethod(scr_cls, main_sel)) {
        return;
    }
    id scr = ((id (*)(id, SEL))objc_msgSend)((id)scr_cls, main_sel);
    if (!scr) {
        return;
    }
    SEL b_sel = sel_registerName("bounds");
    SEL nb_sel = sel_registerName("nativeBounds");
    SEL sc_sel = sel_registerName("scale");
    ZizhanCaRect b = {0, 0, 0, 0}, nb = {0, 0, 0, 0};
    double sc = 0.0;
    if (class_getInstanceMethod(object_getClass(scr), b_sel)) {
        b = ((ZizhanCaRect (*)(id, SEL))objc_msgSend)(scr, b_sel);
    }
    if (class_getInstanceMethod(object_getClass(scr), nb_sel)) {
        nb = ((ZizhanCaRect (*)(id, SEL))objc_msgSend)(scr, nb_sel);
    }
    if (class_getInstanceMethod(object_getClass(scr), sc_sel)) {
        sc = ((double (*)(id, SEL))objc_msgSend)(scr, sc_sel);
    }
    fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: UIScreen[%s] bounds=%.0fx%.0f native=%.0fx%.0f scale=%.1f\n",
            tag, b.w, b.h, nb.w, nb.h, sc);
}

static void zizhan_outer_native18_apply_on_main(void *ctx) {
    const int target_mode = (int)(intptr_t)ctx;
    Class ca_display_cls = objc_getClass("CADisplay");
    if (!ca_display_cls) {
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: CADisplay class missing\n");
        return;
    }
    SEL main_sel = sel_registerName("mainDisplay");
    if (!class_getClassMethod(ca_display_cls, main_sel)) {
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: +mainDisplay missing\n");
        return;
    }
    id disp = ((id (*)(id, SEL))objc_msgSend)((id)ca_display_cls, main_sel);
    if (!disp) {
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: mainDisplay is nil\n");
        return;
    }
    SEL avail_sel = sel_registerName("availableModes");
    SEL cur_sel = sel_registerName("currentMode");
    SEL set_sel = sel_registerName("setCurrentMode:");
    SEL count_sel = sel_registerName("count");
    SEL obj_at_sel = sel_registerName("objectAtIndex:");
    SEL w_sel = sel_registerName("width");
    SEL h_sel = sel_registerName("height");
    SEL sc_sel = sel_registerName("preferredScale");
    SEL bounds_sel = sel_registerName("bounds");

    if (!class_getInstanceMethod(object_getClass(disp), avail_sel)) {
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: availableModes selector missing\n");
        return;
    }
    id modes_arr = ((id (*)(id, SEL))objc_msgSend)(disp, avail_sel);
    size_t n = modes_arr ? ((size_t (*)(id, SEL))objc_msgSend)(modes_arr, count_sel) : 0u;
    if (n > 16u) {
        n = 16u;
    }
    ZizhanCaModeDesc descs[16];
    id mode_objs[16];
    memset(descs, 0, sizeof(descs));
    memset(mode_objs, 0, sizeof(mode_objs));

    for (size_t i = 0u; i < n; ++i) {
        id m = ((id (*)(id, SEL, size_t))objc_msgSend)(modes_arr, obj_at_sel, i);
        mode_objs[i] = m;
        if (m) {
            descs[i].width = (uint32_t)((size_t (*)(id, SEL))objc_msgSend)(m, w_sel);
            descs[i].height = (uint32_t)((size_t (*)(id, SEL))objc_msgSend)(m, h_sel);
            descs[i].preferred_scale = (uint32_t)((size_t (*)(id, SEL))objc_msgSend)(m, sc_sel);
        }
    }

    if (!g_zizhan_outer_native18_logged_modes) {
        g_zizhan_outer_native18_logged_modes = 1;
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: CADisplay.availableModes count=%zu\n", n);
        for (size_t i = 0u; i < n; ++i) {
            fprintf(stderr, "ZIZHAN_OUTER_NATIVE18:   mode[%zu] = %ux%u @%ux\n",
                    i, descs[i].width, descs[i].height, descs[i].preferred_scale);
        }
        zizhan_outer_native18_log_uiscreen("init");
    }

    const int has_cur = class_getInstanceMethod(object_getClass(disp), cur_sel) != NULL;
    id cur = has_cur ? ((id (*)(id, SEL))objc_msgSend)(disp, cur_sel) : nil;
    uint32_t cw = cur ? (uint32_t)((size_t (*)(id, SEL))objc_msgSend)(cur, w_sel) : 0u;
    uint32_t ch = cur ? (uint32_t)((size_t (*)(id, SEL))objc_msgSend)(cur, h_sel) : 0u;
    uint32_t csc = cur ? (uint32_t)((size_t (*)(id, SEL))objc_msgSend)(cur, sc_sel) : 0u;

    int idx = zizhan_outer_native18_pick_mode_index(descs, n, target_mode, 2160u, 1916u);
    if (idx < 0 || !mode_objs[idx]) {
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: no matching mode for target=%d (cur=%ux%u, avail=%zu)\n",
                target_mode, cw, ch, n);
        return;
    }

    if (descs[idx].width == cw && descs[idx].height == ch && descs[idx].preferred_scale == csc) {
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: already at target=%d (%ux%u @%ux)\n",
                target_mode, cw, ch, csc);
        return;
    }
    if (!class_getInstanceMethod(object_getClass(disp), set_sel)) {
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: setCurrentMode: selector missing\n");
        return;
    }
    fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: switching target=%d %ux%u @%ux -> mode[%d] %ux%u @%ux\n",
            target_mode, cw, ch, csc, idx, descs[idx].width, descs[idx].height, descs[idx].preferred_scale);
    ((void (*)(id, SEL, id))objc_msgSend)(disp, set_sel, mode_objs[idx]);

    /* Also log CADisplay post-switch state and UIScreen.mainScreen state */
    id after = has_cur ? ((id (*)(id, SEL))objc_msgSend)(disp, cur_sel) : nil;
    uint32_t aw = after ? (uint32_t)((size_t (*)(id, SEL))objc_msgSend)(after, w_sel) : 0u;
    uint32_t ah = after ? (uint32_t)((size_t (*)(id, SEL))objc_msgSend)(after, h_sel) : 0u;
    ZizhanCaRect b = {0, 0, 0, 0};
    if (class_getInstanceMethod(object_getClass(disp), bounds_sel)) {
        b = ((ZizhanCaRect (*)(id, SEL))objc_msgSend)(disp, bounds_sel);
    }
    fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: post-switch cur=%ux%u bounds=%.0fx%.0f\n",
            aw, ah, b.w, b.h);
    zizhan_outer_native18_log_uiscreen(target_mode == 2 ? "outer" : "inner");
}

static void *zizhan_outer_native18_worker(void *arg) {
    (void)arg;
    /* Wait 6s so SpringBoard finishes startup & clears the +5s ZIZHAN_HOT_UI main-queue check first. */
    sleep(6);
    dispatch_async_f(dispatch_get_main_queue(), (void *)(intptr_t)1,
                     zizhan_outer_native18_apply_on_main);
    for (;;) {
        int mode = 1;
        if (zizhan_outer_native18_read_wanted_mode(&mode) &&
            (mode == 1 || mode == 2) && mode != g_zizhan_outer_native18_last_mode) {
            g_zizhan_outer_native18_last_mode = mode;
            dispatch_async_f(dispatch_get_main_queue(), (void *)(intptr_t)mode,
                             zizhan_outer_native18_apply_on_main);
        }
        usleep(250000);
    }
    return NULL;
}

static inline void zizhan_outer_native18_start_springboard(void) {
    if (__atomic_exchange_n(&g_zizhan_outer_native18_started, 1, __ATOMIC_ACQ_REL) != 0) {
        return;
    }
    pthread_t th;
    if (pthread_create(&th, NULL, zizhan_outer_native18_worker, NULL) == 0) {
        pthread_detach(th);
        fprintf(stderr, "ZIZHAN_OUTER_NATIVE18: SpringBoard mode watcher started\n");
    }
}

#endif /* !ZIZHAN_OUTER_NATIVE18_HOST_TEST */
