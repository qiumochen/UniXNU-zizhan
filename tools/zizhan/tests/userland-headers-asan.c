/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host Task #47: compact ASan/UBSan boundary regression for the five pure-C userland headers that run inside
 * SpringBoard / backboardd / locationd:
 *   zizhan-cc-fix18.h, zizhan-scene-orient18.h, zizhan-hid-gyro-mag.h, zizhan-cb-cm-guard18.h, zizhan-cllocation18.h
 * NULL, INT_MIN/INT_MAX, NaN/Inf, invalid enums, exact-size heap buffers (ASan faults on any over-read/-write) and
 * state-machine invariants over exhaustive/pseudo-random sweeps. No hardware, no private frameworks. */
#include "../../../userland/zizhan-cb-cm-guard18.h"
#include "../../../userland/zizhan-cc-fix18.h"
#include "../../../userland/zizhan-cllocation18.h"
#include "../../../userland/zizhan-hid-gyro-mag.h"
#include "../../../userland/zizhan-scene-orient18.h"

#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_checks = 0;

#define CHECK(cond)                                                                       \
    do {                                                                                  \
        ++g_checks;                                                                       \
        if (!(cond)) {                                                                    \
            fprintf(stderr, "CHECK FAILED %s:%d: %s\n", __FILE__, __LINE__, #cond);       \
            exit(1);                                                                      \
        }                                                                                 \
    } while (0)

/* A heap copy of exactly strlen(s)+1 bytes, so ASan sees any read past the terminator. */
static char *exact(const char *s) {
    const size_t n = strlen(s) + 1u;
    char *p = (char *)malloc(n);
    CHECK(p != NULL);
    memcpy(p, s, n);
    return p;
}

static unsigned g_rng = 0x47u;
static unsigned rnd(void) {
    g_rng = g_rng * 1664525u + 1013904223u;
    return g_rng >> 8;
}

static const long kLongs[] = {LONG_MIN, LONG_MIN + 1, -2L, -1L, 0L, 1L, 2L, 3L, 4L, 5L, 6L, 10L, 11L, 14L, 15L, LONG_MAX - 1, LONG_MAX};
#define NLONGS ((int)(sizeof(kLongs) / sizeof(kLongs[0])))

/* ------------------------------------------------------------------ zizhan-cc-fix18.h */
static void test_cc_fix(void) {
    for (int en = 0; en < 2; ++en) {
        for (int done = 0; done < 2; ++done) {
            for (int i = 0; i < NLONGS; ++i) {
                const int r = zizhan_cc_should_prewarm(en, kLongs[i], done);
                CHECK(r == (en && !done && kLongs[i] == 0L ? 1 : 0));
            }
        }
    }
    /* NULL state pointers are inert everywhere. */
    CHECK(zizhan_cc_on_begin_presentation(NULL, 1) == 0);
    CHECK(zizhan_cc_should_suppress_continuation(NULL, 1) == 0);
    zizhan_cc_on_end_presentation(NULL, 2L);

    /* First-pull guard lifecycle, including a cancelled first pull and counter wrap-around. */
    ZizhanCcFirstPullState st;
    memset(&st, 0, sizeof(st));
    CHECK(zizhan_cc_on_begin_presentation(&st, 0) == 0 && st.first_presentation_active == 0);
    CHECK(zizhan_cc_on_begin_presentation(&st, 1) == 1 && st.first_presentation_active == 1);
    CHECK(zizhan_cc_should_suppress_continuation(&st, 0) == 0);
    st.suppress_continuation_count = UINT_MAX;
    CHECK(zizhan_cc_should_suppress_continuation(&st, 1) == 1 && st.suppress_continuation_count == 0u);
    zizhan_cc_on_end_presentation(&st, 0L);                                   /* cancelled back to dismissed */
    CHECK(st.first_presentation_active == 0 && st.first_presentation_completed == 0);
    CHECK(zizhan_cc_on_begin_presentation(&st, 1) == 1);                       /* still protected */
    for (int i = 0; i < NLONGS; ++i) {
        if (kLongs[i] != 2L) {
            ZizhanCcFirstPullState t = st;
            zizhan_cc_on_end_presentation(&t, kLongs[i]);
            CHECK(t.first_presentation_completed == 0);
        }
    }
    zizhan_cc_on_end_presentation(&st, 2L);
    CHECK(st.first_presentation_completed == 1 && st.first_presentation_active == 0);
    CHECK(zizhan_cc_on_begin_presentation(&st, 1) == 0);
    CHECK(zizhan_cc_should_suppress_continuation(&st, 1) == 0);

    /* Repair gating with non-finite progress and extreme counts. */
    const double progs[] = {NAN, -NAN, INFINITY, -INFINITY, -1.0, 0.0, 0.998, 0.999, 1.0, 1e300, -1e300};
    for (size_t i = 0; i < sizeof(progs) / sizeof(progs[0]); ++i) {
        for (int j = 0; j < NLONGS; ++j) {
            CHECK(zizhan_cc_should_repair_modules(0, progs[i], kLongs[j], 0UL) == 0);
            CHECK(zizhan_cc_should_repair_modules(1, progs[i], kLongs[j], 1UL) == 0);
            CHECK(zizhan_cc_should_repair_modules(1, progs[i], kLongs[j], ULONG_MAX) == 0);
            const int want = (progs[i] >= 0.999 || kLongs[j] == 2L) ? 1 : 0;
            CHECK(zizhan_cc_should_repair_modules(1, progs[i], kLongs[j], 0UL) == want);
        }
    }

    /* Container repair: identity is fine; any stuck alpha, non-identity or NON-FINITE value needs repair. */
    CHECK(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 0);
    CHECK(zizhan_cc_needs_container_repair(0.99, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 0);
    CHECK(zizhan_cc_needs_container_repair(0.989, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 1);
    CHECK(zizhan_cc_needs_container_repair(0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 1);
    CHECK(zizhan_cc_needs_container_repair(-INFINITY, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 1);
    CHECK(zizhan_cc_needs_container_repair(NAN, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 1);
    CHECK(zizhan_cc_needs_container_repair(INFINITY, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 1);   /* +Inf alpha is not "visible" */
    const double bad[] = {NAN, INFINITY, -INFINITY, 1e300, -1e300};
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); ++i) {
        CHECK(zizhan_cc_needs_container_repair(1.0, bad[i], 0.0, 0.0, 1.0, 0.0, 0.0) == 1);
        CHECK(zizhan_cc_needs_container_repair(1.0, 1.0, bad[i], 0.0, 1.0, 0.0, 0.0) == 1);
        CHECK(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, bad[i], 1.0, 0.0, 0.0) == 1);
        CHECK(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, 0.0, bad[i], 0.0, 0.0) == 1);
        CHECK(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, 0.0, 1.0, bad[i], 0.0) == 1);
        CHECK(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, 0.0, 1.0, 0.0, bad[i]) == 1);
    }
    CHECK(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, 0.0, 1.0, 0.5, -0.5) == 0);   /* inside the 0.5 pt tolerance */
    CHECK(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, 0.0, 1.0, 0.51, 0.0) == 1);
}

/* ------------------------------------------------------------------ zizhan-scene-orient18.h */
static void test_scene_orient(void) {
    CHECK(zizhan_orient_mask_from_name(NULL) == 0UL);
    CHECK(zizhan_orient_mask_from_name("") == 0UL);
    const char *names[] = {"UIInterfaceOrientationPortrait", "UIInterfaceOrientationPortraitUpsideDown",
                           "UIInterfaceOrientationLandscapeRight", "UIInterfaceOrientationLandscapeLeft"};
    const unsigned long want[] = {2UL, 4UL, 8UL, 16UL};
    for (int i = 0; i < 4; ++i) {
        char *p = exact(names[i]);
        CHECK(zizhan_orient_mask_from_name(p) == want[i]);
        p[strlen(p) - 1] = '\0';                                   /* truncated name */
        CHECK(zizhan_orient_mask_from_name(p) == 0UL || (i == 1 && zizhan_orient_mask_from_name(p) == 0UL));
        free(p);
        char longer[128];
        snprintf(longer, sizeof(longer), "%sX", names[i]);
        CHECK(zizhan_orient_mask_from_name(longer) == 0UL);
    }
    {
        char *big = (char *)malloc(1 << 16);
        CHECK(big != NULL);
        memset(big, 'A', (1 << 16) - 1);
        big[(1 << 16) - 1] = '\0';
        CHECK(zizhan_orient_mask_from_name(big) == 0UL);
        free(big);
    }

    const unsigned long masks[] = {0UL, 1UL, 2UL, 0x1eUL, 0x18UL, 0x06UL, ULONG_MAX};
    for (int pad = 0; pad < 2; ++pad) {
        for (int classic = 0; classic < 2; ++classic) {
            for (int client = 0; client < 2; ++client) {
                for (size_t a = 0; a < sizeof(masks) / sizeof(masks[0]); ++a) {
                    for (size_t b = 0; b < sizeof(masks) / sizeof(masks[0]); ++b) {
                        for (int any = 0; any < 2; ++any) {
                            const unsigned long r = zizhan_effective_pad_orient_mask(pad, classic, client, masks[a], masks[b], any);
                            if (!pad || classic || client) {
                                CHECK(r == masks[a]);
                            } else if (masks[b] != 0UL) {
                                CHECK(r == (masks[a] | masks[b]));
                            } else if (masks[a] == 0UL && !any) {
                                CHECK(r == 0x1eUL);
                            } else {
                                CHECK(r == masks[a]);
                            }
                        }
                    }
                }
            }
        }
    }

    /* Candidate / apply / launch override: out-of-range orientations are never produced. */
    for (int en = 0; en < 2; ++en) {
        for (int ex = 0; ex < 2; ++ex) {
            for (int lk = 0; lk < 2; ++lk) {
                for (int i = 0; i < NLONGS; ++i) {
                    for (int j = 0; j < NLONGS; ++j) {
                        const long c = zizhan_scene_orient_candidate(en, ex, lk, kLongs[i], kLongs[j]);
                        CHECK(c == 0L || (c >= 1L && c <= 4L));
                        if (!en || ex) {
                            CHECK(c == 0L);
                        }
                        for (int sup = 0; sup < 2; ++sup) {
                            for (int k = 0; k < NLONGS; ++k) {
                                const long a = zizhan_scene_orient_apply(kLongs[i], kLongs[k], sup);
                                CHECK(a == 0L || (a == kLongs[i] && kLongs[i] >= 1L && kLongs[i] <= 4L && sup && kLongs[i] != kLongs[k]));
                                const long o = zizhan_scene_launch_orient_override(en, kLongs[k], kLongs[i], lk, kLongs[i], kLongs[j], sup);
                                CHECK(o == kLongs[i] || (o >= 1L && o <= 4L));
                            }
                        }
                    }
                }
            }
        }
    }

    /* Folded-cover lock state machine: pseudo-random walk keeps the saved state and the action in range. */
    CHECK(zizhan_cover_orient_lock_step(1, 1, NULL, NULL, 0, 0L) == 0);
    int dummy = 0;
    CHECK(zizhan_cover_orient_lock_step(1, 1, &dummy, NULL, 0, 0L) == 0);
    CHECK(zizhan_cover_orient_lock_step(1, 1, NULL, &dummy, 0, 0L) == 0);
    CHECK(zizhan_cover_orient_lock_step(0, 1, &dummy, &dummy, 0, 0L) == 0);
    int was = 0, saved = 0;
    for (int n = 0; n < 200000; ++n) {
        const int lid = (int)(rnd() % 3u) - 1;                     /* -1, 0, 1: any non-zero is closed */
        const int locked = (int)(rnd() & 1u);
        const long lo = kLongs[rnd() % (unsigned)NLONGS];
        const int act = zizhan_cover_orient_lock_step(1, lid, &was, &saved, locked, lo);
        CHECK(act == -1 || act == 0 || act == 1 || (act >= 11 && act <= 14));
        CHECK(saved == 0 || saved == 1 || (saved >= 11 && saved <= 14));
        CHECK(was == 0 || was == 1);
    }
    for (int en = 0; en < 2; ++en) {
        for (int lid = 0; lid < 2; ++lid) {
            for (int lk = 0; lk < 2; ++lk) {
                for (int i = 0; i < NLONGS; ++i) {
                    for (int f = 0; f < 2; ++f) {
                        for (int c = 0; c < 2; ++c) {
                            const int a = zizhan_cover_orient_boot_heal_action(en, lid, lk, kLongs[i], f, c);
                            CHECK(a == -1 || a == 0 || a == 1 || a == 2);
                            if (!en || lid) {
                                CHECK(a == 0);
                            }
                        }
                    }
                }
            }
        }
    }

    /* Active-orientation sync target: only 0 or 1..4, never while folded or user-locked, any garbage input. */
    for (int en = 0; en < 2; ++en) {
        for (int lid = -1; lid <= 1; ++lid) {
            for (int lk = 0; lk < 2; ++lk) {
                for (int vis = 0; vis < 2; ++vis) {
                    for (int seed = 0; seed < 2; ++seed) {
                        for (int d = 0; d < NLONGS; ++d) {
                            for (int a = 0; a < NLONGS; ++a) {
                                for (int h = 0; h < NLONGS; ++h) {
                                    const long t = zizhan_sb_orient_sync_target(en, lid, lk, kLongs[d], kLongs[a], kLongs[h], vis, seed);
                                    CHECK(t == 0L || (t >= 1L && t <= 4L));
                                    if (!en || lid != 0 || lk != 0) {
                                        CHECK(t == 0L);
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    for (size_t m = 0; m < sizeof(masks) / sizeof(masks[0]); ++m) {
        for (int wide = 0; wide < 2; ++wide) {
            for (int leg = 0; leg < 2; ++leg) {
                const unsigned long r = zizhan_bili_effective_orient_mask(masks[m], wide, leg);
                if (!wide) {
                    CHECK(r == masks[m]);
                } else if (leg) {
                    CHECK(r == 0x2UL);
                } else {
                    CHECK((r & 0x1eUL) == 0x1eUL);
                }
            }
            const int sup = zizhan_bili_should_suppress_geom_mask(masks[m], wide);
            CHECK(sup == (wide && (masks[m] & 0x06UL) == 0UL && (masks[m] & 0x18UL) != 0UL ? 1 : 0));
        }
    }
}

/* ------------------------------------------------------------------ zizhan-hid-gyro-mag.h */
static void test_hid(void) {
    CHECK(zizhan_hid_bootarg_has_token(NULL, "a") == 0);
    CHECK(zizhan_hid_bootarg_has_token("a", NULL) == 0);
    CHECK(zizhan_hid_bootarg_has_token("a", "") == 0);
    CHECK(zizhan_hid_bootarg_has_key(NULL, "a=") == 0 && zizhan_hid_bootarg_has_key("a=1", "") == 0);
    {
        char *p = exact("zizhan_slpi=4");
        CHECK(zizhan_hid_bootarg_has_token(p, "zizhan_slpi=4") == 1);
        CHECK(zizhan_hid_bootarg_has_token(p, "zizhan_slpi=") == 0);
        CHECK(zizhan_hid_bootarg_has_token(p, "zizhan_slpi=44") == 0);        /* needle longer than the string */
        CHECK(zizhan_hid_bootarg_has_key(p, "zizhan_slpi=") == 1);
        CHECK(zizhan_hid_slpi_enabled(p) == 1);
        free(p);
        p = exact("xzizhan_slpi=0\tzizhan_slpi=4");
        CHECK(zizhan_hid_bootarg_has_token(p, "zizhan_slpi=0") == 0);         /* embedded in another word */
        CHECK(zizhan_hid_slpi_enabled(p) == 1);                               /* last explicit value wins, tab separated */
        free(p);
        p = exact("zizhan_slpi=");
        CHECK(zizhan_hid_slpi_enabled(p) == 0);                               /* empty explicit value is not "4" */
        free(p);
    }
    /* last_value: tiny capacities, truncation and exact-size inputs never write past `cap`. */
    {
        char out[2];
        char *p = exact("key=abcdef other=1");
        CHECK(zizhan_hid_bootarg_last_value(p, "key=", out, 0u) == 0);
        CHECK(zizhan_hid_bootarg_last_value(p, "key=", out, 1u) == 0);
        CHECK(zizhan_hid_bootarg_last_value(p, "key=", NULL, 8u) == 0);
        CHECK(zizhan_hid_bootarg_last_value(NULL, "key=", out, 2u) == 0);
        CHECK(zizhan_hid_bootarg_last_value(p, NULL, out, 2u) == 0);
        CHECK(zizhan_hid_bootarg_last_value(p, "", out, 2u) == 0);
        CHECK(zizhan_hid_bootarg_last_value(p, "key=", out, sizeof(out)) == 1 && out[0] == 'a' && out[1] == '\0');
        free(p);
        char *exact_buf = (char *)malloc(4u);                                 /* ASan guards the 4 bytes */
        CHECK(exact_buf != NULL);
        p = exact("k=0123456789");
        CHECK(zizhan_hid_bootarg_last_value(p, "k=", exact_buf, 4u) == 1);
        CHECK(strcmp(exact_buf, "012") == 0);
        free(p);
        p = exact("k=");
        CHECK(zizhan_hid_bootarg_last_value(p, "k=", exact_buf, 4u) == 1 && exact_buf[0] == '\0');
        free(p);
        p = exact("   \t  ");
        CHECK(zizhan_hid_bootarg_last_value(p, "k=", exact_buf, 4u) == 0);
        free(p);
        free(exact_buf);
    }
    /* A boot-args string far longer than any buffer is fine. */
    {
        const size_t n = 1u << 18;
        char *big = (char *)malloc(n);
        CHECK(big != NULL);
        memset(big, 'z', n - 1u);
        big[n - 1u] = '\0';
        memcpy(big + 100, " zizhan_daily=0 ", 16);
        CHECK(zizhan_hid_gyro_mag_enabled(big) == 0);
        CHECK(zizhan_hid_slpi_enabled(big) == 0);
        free(big);
    }
    CHECK(zizhan_hid_gyro_invert_enabled(NULL) == 0 && zizhan_hid_orient_low_tilt_enabled(NULL) == 1);
    CHECK(zizhan_hid_unfolded_seed_enabled(NULL) == 1 && zizhan_hid_edge_tip_legacy_enabled(NULL) == 0);
    CHECK(zizhan_hid_compass_typed_enabled(NULL) == 0);

    /* Unit conversions: extreme int32 inputs are clamped, finite and sign-correct in both modes. */
    const int32_t ints[] = {INT32_MIN, INT32_MIN + 1, -1, 0, 1, INT32_MAX - 1, INT32_MAX};
    for (size_t i = 0; i < sizeof(ints) / sizeof(ints[0]); ++i) {
        for (int inv = 0; inv < 2; ++inv) {
            const double g = zizhan_gyro_mrad_to_dps_signed(ints[i], inv);
            const double m = zizhan_mag_milli_ut_to_ut_signed(ints[i], inv);
            CHECK(isfinite(g) && g >= -4000.0 && g <= 4000.0);
            CHECK(isfinite(m) && m >= -5000.0 && m <= 5000.0);
            if (ints[i] > 0) {
                CHECK((inv ? g < 0.0 : g > 0.0));
            }
        }
        double x, y, z;
        zizhan_gyro_mag_convert_vec3_signed(ints[i], ints[(i + 1) % 7], ints[(i + 2) % 7], 1, 0, &x, &y, &z);
        CHECK(isfinite(x) && isfinite(y) && isfinite(z));
        zizhan_gyro_mag_convert_vec3_signed(ints[i], ints[i], ints[i], 0, 1, NULL, &y, NULL);
        zizhan_gyro_mag_convert_vec3(ints[i], ints[i], ints[i], 1, NULL, NULL, NULL);
    }

    /* Orientation filter. */
    zizhan_orient_filter_seed(NULL, 4);
    CHECK(zizhan_orient_filter_step(NULL, 0.0, 1.0, 0.0, 1) == 0);
    ZizhanOrientFilter f = {3, 0, 0u};
    const int seeds[] = {INT_MIN, -1, 0, 5, 6, INT_MAX};
    for (size_t i = 0; i < sizeof(seeds) / sizeof(seeds[0]); ++i) {
        zizhan_orient_filter_seed(&f, seeds[i]);
        CHECK(f.current == 3);                                               /* out-of-range seeds are ignored */
    }
    zizhan_orient_filter_seed(&f, 4);
    CHECK(f.current == 4 && f.candidate == 0 && f.stable == 0u);

    /* Non-finite / overflowed samples must neither move the orientation nor disturb the running debounce;
     * finite out-of-range gravity samples (0g free-fall / linear jerk) never move orientation and decay
     * `stable` by 1 in Phase 102 low_tilt mode (without underflowing past 0). */
    {
        ZizhanOrientFilter g = {4, 3, 5u};
        const double nonfinite[] = {NAN, INFINITY, -INFINITY, 1e300, -1e300};
        for (size_t i = 0; i < sizeof(nonfinite) / sizeof(nonfinite[0]); ++i) {
            for (int low = 0; low < 2; ++low) {
                const ZizhanOrientFilter before = g;
                const int r = zizhan_orient_filter_step(&g, nonfinite[i], nonfinite[i], nonfinite[i], low);
                CHECK(r == before.current);
                CHECK(g.current == before.current && g.candidate == before.candidate && g.stable == before.stable);
                CHECK(zizhan_orient_filter_step(&g, NAN, 1.0, 0.0, low) == before.current);
                CHECK(g.candidate == before.candidate && g.stable == before.stable);
                CHECK(zizhan_orient_filter_step(&g, 0.0, INFINITY, 0.0, low) == before.current);
                CHECK(g.candidate == before.candidate && g.stable == before.stable);
            }
        }
        const double oor[] = {1e-300, 0.0};
        for (size_t i = 0; i < sizeof(oor) / sizeof(oor[0]); ++i) {
            ZizhanOrientFilter g_old = {4, 3, 5u};
            CHECK(zizhan_orient_filter_step(&g_old, oor[i], oor[i], oor[i], 0) == 4);
            CHECK(g_old.candidate == 3 && g_old.stable == 5u);
            ZizhanOrientFilter g_low = {4, 3, 2u};
            CHECK(zizhan_orient_filter_step(&g_low, oor[i], oor[i], oor[i], 1) == 4);
            CHECK(g_low.candidate == 3 && g_low.stable == 1u);
            CHECK(zizhan_orient_filter_step(&g_low, oor[i], oor[i], oor[i], 1) == 4);
            CHECK(g_low.candidate == 3 && g_low.stable == 0u);
            CHECK(zizhan_orient_filter_step(&g_low, oor[i], oor[i], oor[i], 1) == 4);
            CHECK(g_low.candidate == 3 && g_low.stable == 0u);
        }
    }
    /* Phase 102 gyro swing gate boundary checks: NULL filter, NaN dps, timestamp inversion, stale window. */
    CHECK(zizhan_orient_filter_step_gated(NULL, 0.0, 1.0, 0.0, 1, 1) == 0);
    CHECK(zizhan_orient_gyro_is_swinging(1, NAN, 200000000ULL, 100000000ULL) == 0);
    CHECK(zizhan_orient_gyro_is_swinging(1, 120.0, 50ULL, 100ULL) == 0);
    CHECK(zizhan_orient_gyro_is_swinging(1, 120.0, UINT64_MAX, 1ULL) == 0);
    CHECK(zizhan_orient_gyro_is_swinging(1, 120.0, UINT64_MAX, UINT64_MAX - 100ULL) == 1);
    /* 12 consecutive upside-down samples flip 4 -> 2; an interrupting NaN does not restart the count. */
    {
        ZizhanOrientFilter g = {4, 0, 0u};
        for (int i = 0; i < 11; ++i) {
            CHECK(zizhan_orient_filter_step(&g, 0.0, 1.0, 0.0, 1) == 4);
            if (i == 5) {
                CHECK(zizhan_orient_filter_step(&g, NAN, NAN, NAN, 1) == 4);
            }
        }
        CHECK(zizhan_orient_filter_step(&g, 0.0, 1.0, 0.0, 1) == 2);
    }
    /* Random sweep including garbage doubles: invariants always hold. */
    {
        ZizhanOrientFilter g = {1, 0, 0u};
        for (int n = 0; n < 300000; ++n) {
            double v[3];
            for (int k = 0; k < 3; ++k) {
                const unsigned sel = rnd() % 9u;
                v[k] = sel == 0 ? NAN : sel == 1 ? INFINITY : sel == 2 ? -INFINITY : ((double)(int)(rnd() % 4001u) - 2000.0) / 1000.0;
            }
            const int r = zizhan_orient_filter_step(&g, v[0], v[1], v[2], (int)(rnd() & 1u));
            CHECK(r >= 0 && r <= 6 && r == g.current);
            CHECK(g.candidate >= 0 && g.candidate <= 6 && g.stable < 12u);
        }
    }

    /* Touch edge: NaN / out-of-range normalised coordinates, folded / legacy modes. */
    CHECK(zizhan_touch_is_edge(NAN, NAN, 0, 0) == 0);
    CHECK(zizhan_touch_is_edge(-INFINITY, 0.5, 0, 0) == 1 && zizhan_touch_is_edge(0.5, INFINITY, 0, 0) == 1);
    CHECK(zizhan_touch_is_edge(0.5, 0.5, 0, 0) == 0 && zizhan_touch_is_edge(0.5, 0.5, 1, 0) == 0 && zizhan_touch_is_edge(0.5, 0.5, 0, 1) == 0);
    CHECK(zizhan_touch_is_edge(0.0, 0.5, 5, 0) == 1);
    /* Seed state machine with NULL and extreme arguments. */
    CHECK(zizhan_hid_seed_should_fire(NULL, 1, 0, 0) == 0);
    zizhan_hid_seed_observe_tilt(NULL, 4);
    CHECK(zizhan_hid_seed_should_defer_flat(NULL, 5) == 0);
    ZizhanUnfoldedSeedState ss = {0, 0, 0, 0u};
    zizhan_hid_seed_observe_tilt(&ss, INT_MIN);
    zizhan_hid_seed_observe_tilt(&ss, INT_MAX);
    CHECK(ss.seen_real_tilt == 0);
    CHECK(zizhan_hid_seed_should_fire(&ss, 1, 0, 0) == 1 && zizhan_hid_seed_should_fire(&ss, 1, INT_MIN, 0) == 0);
    ss.hold_faceup_samples = 1u;
    CHECK(zizhan_hid_seed_should_defer_flat(&ss, 5) == 1 && ss.hold_faceup_samples == 0u);
    CHECK(zizhan_hid_seed_should_defer_flat(&ss, 5) == 0 && ss.hold_faceup_samples == 0u);   /* no unsigned underflow */
    CHECK(zizhan_hid_initial_seed_orient(1, 0) == 4 && zizhan_hid_initial_seed_orient(1, INT_MIN) == 0);
}

/* ------------------------------------------------------------------ zizhan-cb-cm-guard18.h */
static void test_cb_cm(void) {
    for (int mask = 0; mask < 32; ++mask) {
        const int dis = mask & 1, hb = (mask >> 1) & 1, hbd = (mask >> 2) & 1, hr = (mask >> 3) & 1, rd = (mask >> 4) & 1;
        const bool skip = zizhan_cb_telemetry_should_skip(dis, hb, hbd, hr, rd);
        CHECK(skip == (!dis && ((hb && !hbd) || (hr && !rd))));
    }
    const uintptr_t ptrs[] = {0u, 1u, (uintptr_t)-1, (uintptr_t)INTPTR_MAX};
    for (int dis = 0; dis < 2; ++dis) {
        for (size_t i = 0; i < 4; ++i) {
            for (size_t j = 0; j < 4; ++j) {
                CHECK(zizhan_coremotion_should_skip_send_config(dis, ptrs[i], ptrs[j]) == (!dis && (!ptrs[i] || !ptrs[j])));
            }
        }
    }
    /* Exact-size heap arrays: the matchers read exactly 4 entry words and 2 deref words. */
    uint32_t *entry = (uint32_t *)malloc(4 * sizeof(uint32_t));
    uint32_t *deref = (uint32_t *)malloc(2 * sizeof(uint32_t));
    CHECK(entry != NULL && deref != NULL);
    memcpy(entry, ZIZHAN_CM_22H374_SEND_CONFIG_EXPECTED, 4 * sizeof(uint32_t));
    memcpy(deref, ZIZHAN_CM_22H374_DEREF_EXPECTED, 2 * sizeof(uint32_t));
    CHECK(zizhan_coremotion_code_matches(entry, deref) == true);
    CHECK(zizhan_coremotion_code_matches(NULL, deref) == false && zizhan_coremotion_code_matches(entry, NULL) == false);
    CHECK(zizhan_locationd_code_matches(NULL, NULL) == false);
    CHECK(zizhan_locationd_code_matches(entry, deref) == false);          /* CoreMotion prologue is not locationd's */
    for (int w = 0; w < 4; ++w) {
        entry[w] ^= 1u;
        CHECK(zizhan_coremotion_code_matches(entry, deref) == false);
        entry[w] ^= 1u;
    }
    for (int w = 0; w < 2; ++w) {
        deref[w] ^= 0x80000000u;
        CHECK(zizhan_coremotion_code_matches(entry, deref) == false);
        deref[w] ^= 0x80000000u;
    }
    memcpy(entry, ZIZHAN_LOC_22H374_SEND_CONFIG_EXPECTED, 4 * sizeof(uint32_t));
    CHECK(zizhan_locationd_code_matches(entry, deref) == true && zizhan_coremotion_code_matches(entry, deref) == false);
    free(entry);
    free(deref);
    /* The one-byte-offset / uuid tables keep their documented size. */
    CHECK(sizeof(ZIZHAN_CM_22H374_UUID) == 16u && sizeof(ZIZHAN_LOC_22H374_UUID) == 16u);

    const uint64_t pfs[] = {0u, 1u, 79u, 80u, 81u, 114u, 115u, 116u, 551u, 552u, 553u, 554u, 555u, 556u, UINT64_MAX, UINT64_MAX - 1u};
    for (size_t i = 0; i < sizeof(pfs) / sizeof(pfs[0]); ++i) {
        CHECK(zizhan_mtl_xr_fallback_format(true, pfs[i]) == pfs[i]);
        CHECK(zizhan_cametal_xr_fallback_format(true, pfs[i]) == pfs[i]);
        const uint64_t a = zizhan_mtl_xr_fallback_format(false, pfs[i]);
        const uint64_t b = zizhan_cametal_xr_fallback_format(false, pfs[i]);
        CHECK(a != ZIZHAN_MTL_PF_BGRA10_XR && a != ZIZHAN_MTL_PF_BGR10_XR && a != ZIZHAN_MTL_PF_BGRA10_XR_SRGB && a != ZIZHAN_MTL_PF_BGR10_XR_SRGB);
        CHECK(b != ZIZHAN_MTL_PF_RGBA16_FLOAT && b != ZIZHAN_MTL_PF_BGRA10_XR && b != ZIZHAN_MTL_PF_BGR10_XR);
        CHECK(zizhan_mtl_xr_fallback_format(false, a) == a);                    /* idempotent */
    }
    CHECK(zizhan_mtl_xr_fallback_format(false, 552u) == 80u && zizhan_mtl_xr_fallback_format(false, 555u) == 81u);
    CHECK(zizhan_cametal_xr_fallback_format(false, 115u) == 80u);
}

/* ------------------------------------------------------------------ zizhan-cllocation18.h */
static void test_cllocation(void) {
    ZizhanGnssSnapshot s;
    CHECK(zizhan_gnss_unpack(0u, 0u, 0u, 0u, NULL) == 0);
    const int32_t hdgs[] = {INT32_MIN, -1, 0, 1, 3599, 3600, 3601, 4000, INT32_MAX};
    const int32_t spds[] = {INT32_MIN, -1, 0, 1, 65535, 65536, INT32_MAX};
    for (size_t h = 0; h < sizeof(hdgs) / sizeof(hdgs[0]); ++h) {
        for (size_t p = 0; p < sizeof(spds) / sizeof(spds[0]); ++p) {
            const uint64_t vel = zizhan_gnss_pack_vel(spds[p], hdgs[h], 7u);
            CHECK(zizhan_gnss_unpack(zizhan_gnss_pack_sv(1u, 2u, 3u, 4u, 500u, 9u), zizhan_gnss_pack_latlon(300000000, 1000000000),
                                     zizhan_gnss_pack_accalt(50, 100), vel, &s) == 1);
            CHECK(s.speed_cms >= 0 && s.speed_cms <= 65535);
            CHECK(s.heading_ddeg >= -1 && s.heading_ddeg < 3600);
            CHECK(s.sv_used == 7u);
            if (hdgs[h] >= 0 && hdgs[h] < 3600) {
                CHECK(s.heading_ddeg == hdgs[h]);
            } else if (hdgs[h] == 3600) {
                CHECK(s.heading_ddeg == 0);
            } else {
                CHECK(s.heading_ddeg == -1);
            }
            CHECK(s.speed_cms == (spds[p] <= 0 ? 0 : (spds[p] > 65535 ? 65535 : spds[p])));
        }
    }
    /* Coordinate extremes round-trip; out-of-range values are rejected. */
    const int32_t lats[] = {INT32_MIN, -900000001, -900000000, -1, 0, 1, 900000000, 900000001, INT32_MAX};
    const int32_t lons[] = {INT32_MIN, -1800000001, -1800000000, 0, 1, 1800000000, 1800000001, INT32_MAX};
    for (size_t a = 0; a < sizeof(lats) / sizeof(lats[0]); ++a) {
        for (size_t b = 0; b < sizeof(lons) / sizeof(lons[0]); ++b) {
            const int ok = zizhan_gnss_unpack(zizhan_gnss_pack_sv(1u, 2u, 0u, 0u, 0u, 0u), zizhan_gnss_pack_latlon(lats[a], lons[b]),
                                              zizhan_gnss_pack_accalt(INT32_MIN, INT32_MAX), 0u, &s);
            CHECK(s.lat_e7 == lats[a] && s.lon_e7 == lons[b]);
            CHECK(s.hor_unc_dm == 0 && s.alt_dm == INT32_MAX);               /* negative uncertainty clamps to 0 */
            const int valid = lats[a] >= -900000000 && lats[a] <= 900000000 && lons[b] >= -1800000000 && lons[b] <= 1800000000 &&
                              !(lats[a] == 0 && lons[b] == 0);
            CHECK(ok == valid);
        }
    }
    /* No fix, whatever else is set. */
    CHECK(zizhan_gnss_unpack(zizhan_gnss_pack_sv(2u, 0u, 9u, 9u, 9u, 9u), zizhan_gnss_pack_latlon(1, 1), 0u, 0u, &s) == 0);
    /* Arbitrary 64-bit garbage: the output struct invariants always hold. */
    for (int n = 0; n < 200000; ++n) {
        const uint64_t g0 = ((uint64_t)rnd() << 40) ^ ((uint64_t)rnd() << 20) ^ rnd();
        const uint64_t g1 = ((uint64_t)rnd() << 40) ^ ((uint64_t)rnd() << 20) ^ rnd() ^ (g0 << 7);
        const uint64_t g2 = (g0 * 0x9E3779B97F4A7C15ull) ^ g1;
        const uint64_t g3 = (g1 * 0xC2B2AE3D27D4EB4Full) ^ g0;
        const int ok = zizhan_gnss_unpack(n % 7 == 0 ? UINT64_MAX : g0, n % 11 == 0 ? UINT64_MAX : g1, g2, n % 13 == 0 ? UINT64_MAX : g3, &s);
        CHECK(s.hor_unc_dm >= 0);
        CHECK(s.heading_ddeg >= -1 && s.heading_ddeg <= 3599);
        CHECK(s.speed_cms >= 0 && s.speed_cms <= 65535);
        if (ok) {
            CHECK(s.fix_status != 0u && s.lat_e7 >= -900000000 && s.lat_e7 <= 900000000 && s.lon_e7 >= -1800000000 && s.lon_e7 <= 1800000000);
        }
    }
    CHECK(strlen(ZIZHAN_GNSS_NOTIFY_SV) > 0u && sizeof(ZizhanGnssSnapshot) >= 28u);
}

int main(void) {
    test_cc_fix();
    test_scene_orient();
    test_hid();
    test_cb_cm();
    test_cllocation();
    printf("userland-headers-asan: PASS (%d checks)\n", g_checks);
    return 0;
}
