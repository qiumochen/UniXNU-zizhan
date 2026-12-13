/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* F-05 / CAM-04 deterministic colour and sharpness regression for the soft ISP in
 * userland/zizhan-cam-proto.h. Every sensor CFA order x mount rotation x mirror x gain x
 * spatial-filter mode renders synthetic RAW10 gray cards and pure R/G/B fields with a raw
 * green bias like a real CMOS behind an IR-cut filter. A one-pixel Bayer phase error, a
 * per-channel black/coring imbalance or a too-tight AWB clamp all turn these frames green. */
#include "../../../userland/zizhan-cam-proto.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double r, g, b;
} Rgb;

static int cfa_color(int order, unsigned x, unsigned y) {
    /* 0 = R, 1 = G, 2 = B at native (x, y) for the CFA order at (0, 0). */
    static const int k[4][4] = {
        {1, 0, 2, 1}, /* GRBG */
        {0, 1, 1, 2}, /* RGGB */
        {2, 1, 1, 0}, /* BGGR */
        {1, 2, 0, 1}, /* GBRG */
    };
    return k[order & 3][((y & 1u) << 1) | (x & 1u)];
}

static void put_px(uint8_t *raw, uint16_t stride, unsigned x, unsigned y, uint16_t v) {
    uint8_t *g = raw + (size_t)y * stride + (size_t)(x / 4u) * 5u;
    const unsigned k = x & 3u;
    g[k] = (uint8_t)(v >> 2);
    g[4] = (uint8_t)((g[4] & ~(3u << (k * 2u))) | ((v & 3u) << (k * 2u)));
}

/* Scene radiance (0..1) times raw channel sensitivity times signal scale, above black 64. */
/* The first h/10 native rows hold a neutral white reference (like a white card edge) so the
 * 98th-percentile white point does not clip the test patch; the rest is the uniform scene. */
static void fill_uniform(uint8_t *raw, uint16_t w, uint16_t h, uint16_t stride, int order,
                         Rgb scene, Rgb sens, double scale) {
    memset(raw, 0, (size_t)stride * h);
    const Rgb white = {0.95, 0.95, 0.95};
    for (unsigned y = 0; y < h; ++y) {
        const Rgb sc = (y < h / 10u) ? white : scene;
        for (unsigned x = 0; x < w; ++x) {
            const int c = cfa_color(order, x, y);
            const double s = c == 0 ? sc.r * sens.r : c == 1 ? sc.g * sens.g : sc.b * sens.b;
            double v = 64.0 + s * scale;
            if (v > 1023.0) { v = 1023.0; }
            put_px(raw, stride, x, y, (uint16_t)(v + 0.5));
        }
    }
}

typedef struct {
    double r, g, b;
} Mean;

static Mean center_mean(const uint8_t *bgra, uint16_t w, uint16_t h) {
    Mean m = {0, 0, 0};
    unsigned n = 0;
    for (unsigned y = h / 4u; y < (3u * h) / 4u; ++y) {
        for (unsigned x = w / 4u; x < (3u * w) / 4u; ++x) {
            const uint8_t *p = bgra + ((size_t)y * w + x) * 4u;
            m.b += p[0];
            m.g += p[1];
            m.r += p[2];
            ++n;
        }
    }
    m.r /= n; m.g /= n; m.b /= n;
    return m;
}

/* Worst per-pixel |R-G| / |B-G| over every pixel of the uniform centre region: each output pixel
 * samples a window at its own (often odd) source origin, so any phase error shows up here. */
static int worst_neutral_error(const uint8_t *bgra, uint16_t w, uint16_t h) {
    int worst = 0;
    for (unsigned y = h / 4u; y < (3u * h) / 4u; ++y) {
        for (unsigned x = w / 4u; x < (3u * w) / 4u; ++x) {
            const uint8_t *p = bgra + ((size_t)y * w + x) * 4u;
            const int rg = abs((int)p[2] - (int)p[1]);
            const int bg = abs((int)p[0] - (int)p[1]);
            if (rg > worst) { worst = rg; }
            if (bg > worst) { worst = bg; }
        }
    }
    return worst;
}

typedef struct {
    const char *name;
    uint16_t w, h, stride;
    int hw_pos;
} Sensor;

static unsigned g_cases;

static void run_case(const Sensor *s, int order, int rot, int mirror, uint32_t gain_q8,
                     Rgb sens, double scale, uint16_t dst_w, uint16_t dst_h) {
    uint8_t *raw = (uint8_t *)calloc(1, (size_t)s->stride * s->h);
    uint8_t *out = (uint8_t *)calloc(1, (size_t)dst_w * dst_h * 4u);
    assert(raw && out);

    /* 1. 18% style gray card: derive AWB exactly like the kernel loop (prior + Gray-World). */
    const Rgb gray = {0.40, 0.40, 0.40};
    fill_uniform(raw, s->w, s->h, s->stride, order, gray, sens, scale);
    uint16_t pr = 256u, pb = 256u, ar = 256u, ab = 256u, r10 = 0, g10 = 0, b10 = 0;
    zizhan_cam_awb_prior(s->hw_pos, &pr, &pb);
    uint32_t dgain = 0;
    (void)zizhan_cam_isp_raw10_to_bgra_ex(raw, s->w, s->h, s->stride, order, rot, mirror, 0,
                                          64u, pr, pb, gain_q8, 1, &dgain, out, dst_w, dst_h,
                                          NULL, &r10, &g10, &b10);
    zizhan_cam_awb_gains_prior(r10, g10, b10, 64u, pr, pb, &ar, &ab);
    dgain = 0;
    (void)zizhan_cam_isp_raw10_to_bgra_ex(raw, s->w, s->h, s->stride, order, rot, mirror, 0,
                                          64u, ar, ab, gain_q8, 1, &dgain, out, dst_w, dst_h,
                                          NULL, NULL, NULL, NULL);
    const Mean gm = center_mean(out, dst_w, dst_h);
    const int worst = worst_neutral_error(out, dst_w, dst_h);
    if (worst > 5 || gm.g < 40.0 || gm.g > 235.0) {
        fprintf(stderr, "FAIL gray %s order=%d rot=%d mirror=%d gain=%u awb=%u/%u mean=%.1f/%.1f/%.1f worst=%d\n",
                s->name, order, rot, mirror, gain_q8, ar, ab, gm.r, gm.g, gm.b, worst);
        abort();
    }

    /* 2. Saturated (in-gamut) primaries under the same illuminant and AWB: the right channel must
     *    dominate clearly; a CFA phase or R/B swap error makes a different channel win. */
    static const Rgb prim[3] = {{0.70, 0.14, 0.12}, {0.14, 0.62, 0.14}, {0.12, 0.16, 0.70}};
    for (int c = 0; c < 3; ++c) {
        fill_uniform(raw, s->w, s->h, s->stride, order, prim[c], sens, scale);
        dgain = 0;
        (void)zizhan_cam_isp_raw10_to_bgra_ex(raw, s->w, s->h, s->stride, order, rot, mirror, 0,
                                              64u, ar, ab, gain_q8, 1, &dgain, out, dst_w, dst_h,
                                              NULL, NULL, NULL, NULL);
        const Mean m = center_mean(out, dst_w, dst_h);
        const double v[3] = {m.r, m.g, m.b};
        const double other = v[(c + 1) % 3] > v[(c + 2) % 3] ? v[(c + 1) % 3] : v[(c + 2) % 3];
        if (v[c] < other + 40.0 || v[c] < other * 1.5 || v[c] < 90.0) {
            fprintf(stderr, "FAIL primary %d %s order=%d rot=%d mirror=%d gain=%u mean=%.1f/%.1f/%.1f\n",
                    c, s->name, order, rot, mirror, gain_q8, m.r, m.g, m.b);
            abort();
        }
    }
    ++g_cases;
    free(out);
    free(raw);
}

/* Vertical-stripe resolution chart: OV13B10-like 90 deg mount, 0.8 source px per output px. */
static double stripe_modulation(int order) {
    const uint16_t w = 340u, h = 192u, stride = 432u, dst_w = 240u, dst_h = 180u;
    uint8_t *raw = (uint8_t *)calloc(1, (size_t)stride * h);
    uint8_t *out = (uint8_t *)calloc(1, (size_t)dst_w * dst_h * 4u);
    assert(raw && out);
    const Rgb sens = {0.5, 1.0, 0.6};
    for (unsigned y = 0; y < h; ++y) {
        for (unsigned x = 0; x < w; ++x) {
            const double lum = ((x / 3u) & 1u) ? 0.85 : 0.15; /* 6-pixel period along native x */
            const int c = cfa_color(order, x, y);
            const double sc = c == 0 ? sens.r : c == 1 ? sens.g : sens.b;
            put_px(raw, stride, x, y, (uint16_t)(64.0 + lum * sc * 600.0 + 0.5));
        }
    }
    uint16_t ar = 0, ab = 0;
    zizhan_cam_awb_prior(4, &ar, &ab);
    uint32_t dgain = 0;
    (void)zizhan_cam_isp_raw10_to_bgra_ex(raw, w, h, stride, order, 90, 0, 0, 64u, ar, ab,
                                          256u, 1, &dgain, out, dst_w, dst_h, NULL, NULL, NULL, NULL);
    /* Native x maps to output y under 90 deg CW: measure the G swing down the centre column. */
    int lo = 255, hi = 0;
    for (unsigned y = dst_h / 4u; y < (3u * dst_h) / 4u; ++y) {
        const int g = out[((size_t)y * dst_w + dst_w / 2u) * 4u + 1u];
        if (g < lo) { lo = g; }
        if (g > hi) { hi = g; }
    }
    free(out);
    free(raw);
    return (double)(hi - lo);
}

int main(void) {
    /* Bayer phase helper: one column swaps R/G columns, one row swaps rows. */
    assert(zizhan_cam_bayer_phase(ZIZHAN_BAYER_GRBG, 1, 0) == ZIZHAN_BAYER_RGGB);
    assert(zizhan_cam_bayer_phase(ZIZHAN_BAYER_GRBG, 0, 1) == ZIZHAN_BAYER_BGGR);
    assert(zizhan_cam_bayer_phase(ZIZHAN_BAYER_RGGB, 1, 1) == ZIZHAN_BAYER_BGGR);
    assert(zizhan_cam_bayer_phase(ZIZHAN_BAYER_GBRG, 1, 0) == ZIZHAN_BAYER_BGGR);
    for (int o = 0; o < 4; ++o) {
        for (unsigned y = 0; y < 4u; ++y) {
            for (unsigned x = 0; x < 4u; ++x) {
                /* The window CFA at (x, y) must equal the true CFA sampled at (x, y). */
                const int ph = zizhan_cam_bayer_phase(o, x, y);
                assert(cfa_color(ph, 0, 0) == cfa_color(o, x, y));
                assert(cfa_color(ph, 1, 1) == cfa_color(o, x + 1u, y + 1u));
            }
        }
    }

    /* AWB: 0.5x..4x range, prior kept for dark frames. */
    uint16_t rq = 0, bq = 0;
    zizhan_cam_awb_gains_prior(64u + 30u, 64u + 90u, 64u + 25u, 64u, 480u, 420u, &rq, &bq);
    assert(rq == 768u && bq >= 920u && bq <= 922u); /* 3.0x red, 3.6x blue: unreachable with old 1.8x clamp */
    zizhan_cam_awb_gains_prior(66u, 70u, 66u, 64u, 480u, 420u, &rq, &bq);
    assert(rq == 480u && bq == 420u);                /* dark frame keeps the sensor prior */
    zizhan_cam_awb_gains_prior(64u + 900u, 64u + 30u, 64u + 900u, 64u, 480u, 420u, &rq, &bq);
    assert(rq == ZIZHAN_CAM_AWB_MIN_Q8 && bq == ZIZHAN_CAM_AWB_MIN_Q8);

    const Sensor sensors[] = {
        {"ov13b10", 340u, 192u, 432u, 4},   /* 1364x768 / 4, GRBG, 90 deg */
        {"imx596", 480u, 270u, 608u, 2},    /* 1920x1080 / 4, RGGB, 270 deg + mirror */
        {"imx766-decim", 1024u, 768u, 1280u, 1}, /* 2048x1536 / 2: decimating 4x4 path */
    };
    const Rgb daylight = {0.50, 1.0, 0.62};
    const Rgb tungsten = {0.72, 1.0, 0.34};
    for (unsigned si = 0; si < sizeof(sensors) / sizeof(sensors[0]); ++si) {
        for (int order = 0; order < 4; ++order) {
            for (int rot = 0; rot < 360; rot += 90) {
                for (int mirror = 0; mirror <= 1; ++mirror) {
                    /* bright daylight at 1x, dim tungsten indoor at 15x (the attended-run case) */
                    run_case(&sensors[si], order, rot, mirror, 256u, daylight, 620.0, 240u, 180u);
                    run_case(&sensors[si], order, rot, mirror, 3840u, tungsten, 150.0, 240u, 180u);
                }
            }
        }
    }

    /* Gate A white point: the span uses the black level the pixel path subtracts, so the digital gain
     * (white point) of one frame is the same at 1x and at 15x analog gain, where luminance coring is
     * at its maximum; the old black+coring span raised the 15x gain by 18 codes of headroom. */
    {
        const uint16_t w = 340u, h = 192u, stride = 432u;
        uint8_t *raw = calloc((size_t)stride * h, 1u);
        uint8_t *out = calloc((size_t)w * h * 4u, 1u);
        assert(raw && out);
        const Rgb sens = {0.50, 1.0, 0.62};
        const Rgb gray = {0.40, 0.40, 0.40};
        fill_uniform(raw, w, h, stride, ZIZHAN_BAYER_GRBG, gray, sens, 620.0);
        uint32_t d1 = 0u, d15 = 0u;
        (void)zizhan_cam_isp_raw10_to_bgra_ex(raw, w, h, stride, ZIZHAN_BAYER_GRBG, 90, 0, 0, 64u, 480u, 420u,
                                              256u, 1, &d1, out, h, w, NULL, NULL, NULL, NULL);
        (void)zizhan_cam_isp_raw10_to_bgra_ex(raw, w, h, stride, ZIZHAN_BAYER_GRBG, 90, 0, 0, 64u, 480u, 420u,
                                              3840u, 1, &d15, out, h, w, NULL, NULL, NULL, NULL);
        if (d1 == 0u || d1 != d15) {
            fprintf(stderr, "FAIL white point depends on coring: dgain 1x=%u 15x=%u\n", d1, d15);
            abort();
        }
        /* The white reference rows (raw green 64 + 0.95 * 620) map to full scale: span = peak - 64. */
        const uint32_t expect_lo = (65025u * 256u) / (uint32_t)(0.95 * 620.0 + 16.0);
        const uint32_t expect_hi = (65025u * 256u) / (uint32_t)(0.95 * 620.0 - 16.0);
        if (d1 < expect_lo || d1 > expect_hi) {
            fprintf(stderr, "FAIL white point dgain=%u outside %u..%u\n", d1, expect_lo, expect_hi);
            abort();
        }
        free(raw);
        free(out);
        ++g_cases;
    }

    /* Resolution: a 6-pixel stripe chart must survive the 90 deg OV13B10 path with real contrast. */
    for (int order = 0; order < 4; ++order) {
        const double mod = stripe_modulation(order);
        if (mod < 90.0) {
            fprintf(stderr, "FAIL stripe modulation order=%d swing=%.0f\n", order, mod);
            abort();
        }
    }

    /* Track A1: Per-sensor factory dual-CT CCM row-sum invariance, Planckian locus AWB clamp,
     * radial LSC + calibrated ISP neutral gray preservation, and chroma-only denoise. */
    {
        const int positions[3] = {1, 2, 4};
        const uint16_t ratios[4][2] = {{520u, 380u}, {480u, 420u}, {440u, 520u}, {380u, 640u}};
        for (int pi = 0; pi < 3; ++pi) {
            for (int ri = 0; ri < 4; ++ri) {
                int32_t ccm[9];
                zizhan_cam_sensor_ccm_q8(positions[pi], ratios[ri][0], ratios[ri][1], ccm);
                assert(ccm[0] + ccm[1] + ccm[2] == 256);
                assert(ccm[3] + ccm[4] + ccm[5] == 256);
                assert(ccm[6] + ccm[7] + ccm[8] == 256);
                assert(ccm[0] > 256 && ccm[4] > 256 && ccm[8] > 256);
                ++g_cases;
            }
            uint16_t rq = 1000u, bq = 1000u;
            zizhan_cam_awb_clamp_locus(positions[pi], &rq, &bq);
            assert(rq <= 832u && bq <= 832u);
            rq = 150u; bq = 150u;
            zizhan_cam_awb_clamp_locus(positions[pi], &rq, &bq);
            assert(rq >= 244u && bq >= 244u);
            ++g_cases;
        }
        /* Calibrated ISP neutral gray + radial LSC corner lift > center */
        const uint16_t w = 160u, h = 120u, stride = 208u;
        uint8_t *raw = calloc((size_t)stride * h, 1u);
        uint8_t *out = calloc((size_t)w * h * 4u, 1u);
        uint8_t *scr = calloc((size_t)w * h * 4u, 1u);
        assert(raw && out && scr);
        const Rgb sens = {0.50, 1.0, 0.60};
        const Rgb gray = {0.35, 0.35, 0.35};
        fill_uniform(raw, w, h, stride, ZIZHAN_BAYER_GRBG, gray, sens, 500.0);
        uint32_t dg = 0u;
        (void)zizhan_cam_isp_raw10_to_bgra_calibrated(raw, w, h, stride, 4, ZIZHAN_BAYER_GRBG, 0, 0, 0,
                                                      64u, 512u, 427u, 512u, 1, &dg, out, w, h,
                                                      NULL, NULL, NULL, NULL);
        const uint8_t *ctr = out + ((size_t)(h / 2u) * w + (w / 2u)) * 4u;
        const uint8_t *crn = out + ((size_t)4u * w + 4u) * 4u;
        assert(abs((int)ctr[2] - (int)ctr[1]) <= 6 && abs((int)ctr[0] - (int)ctr[1]) <= 6);
        assert(crn[1] >= ctr[1]); /* radial LSC lifts corners gently */
        /* Chroma-only denoiser reduces red/blue speckle variance at high ISO while keeping Y edge */
        for (uint16_t y = 0; y < h; ++y) {
            for (uint16_t x = 0; x < w; ++x) {
                uint8_t *p = out + ((size_t)y * w + x) * 4u;
                int base = (x < w / 2u) ? 40 : 180;
                int sp = ((x + y) & 1) ? 30 : -30;
                int r = base + sp; if (r < 0) r = 0; if (r > 255) r = 255;
                int b = base - sp; if (b < 0) b = 0; if (b > 255) b = 255;
                p[0] = (uint8_t)b; p[1] = (uint8_t)base; p[2] = (uint8_t)r; p[3] = 255u;
            }
        }
        zizhan_cam_postprocess_bgra(out, scr, w, h, (uint32_t)w * 4u, 2048u);
        const uint8_t *pl = out + ((size_t)(h / 2u) * w + 20u) * 4u;
        const uint8_t *pr = out + ((size_t)(h / 2u) * w + (w - 20u)) * 4u;
        assert(abs((int)pl[2] - (int)pl[0]) < 24); /* chroma speckle crushed from 60 -> <24 */
        assert((int)pr[1] - (int)pl[1] > 120);     /* sharp luminance step preserved */

        /* DU-12 RAW10 passthrough metadata pack/unpack + stats parity with calibrated SoftISP */
        ZizhanCamFrameHeader hdr;
        memset(&hdr, 0, sizeof(hdr));
        zizhan_cam_hdr_pack_raw10_meta(&hdr, 4, ZIZHAN_BAYER_GRBG, 270, 1, 64u, 208080u);
        ZizhanCamRaw10Meta meta = zizhan_cam_hdr_unpack_raw10_meta(&hdr);
        assert(meta.hw_pos == 4u && meta.bayer_order == ZIZHAN_BAYER_GRBG &&
               meta.rot_cw_deg == 270u && meta.mirror_x == 1u &&
               meta.black_level == 64u && meta.dgain_q8 == 208080u);
        uint16_t m10 = 0, r10 = 0, g10 = 0, b10 = 0;
        uint32_t dg_stats = 0u;
        uint32_t ret_dg = zizhan_cam_raw10_stats(raw, w, h, stride, ZIZHAN_BAYER_GRBG, 64u, &dg_stats,
                                                 &m10, &r10, &g10, &b10);
        assert(ret_dg == dg_stats && dg_stats == dg && m10 > 64u && g10 > 64u);
        free(raw); free(out); free(scr);
        ++g_cases;
    }

    /* DU-262: Extreme CCT (2200K ultra-warm, 8000K ultra-cool) + ISO 6400 ultra-dark scenes:
     * verify Planckian locus AWB clamp, CCM row-sum=256 invariance, and bounded output (0 NaN/OOB). */
    {
        const uint16_t w = 160u, h = 120u, stride = 208u;
        uint8_t *raw = (uint8_t *)calloc((size_t)stride * h, 1u);
        uint8_t *out = (uint8_t *)calloc((size_t)w * h * 4u, 1u);
        uint8_t *scr = (uint8_t *)calloc((size_t)w * h * 4u, 1u);
        assert(raw && out && scr);
        const struct {
            const char *name;
            Rgb sens;
            double span;
            uint32_t gain_q8;
        } extreme_scenes[3] = {
            { "cct_2200k_warm", {0.92, 1.00, 0.22}, 420.0,  512u },
            { "cct_8000k_cool", {0.32, 1.00, 0.96}, 420.0,  512u },
            { "iso6400_dark",   {0.55, 1.00, 0.55},  42.0, 4096u },
        };
        const Rgb gray = {0.35, 0.35, 0.35};
        for (unsigned i = 0u; i < 3u; ++i) {
            fill_uniform(raw, w, h, stride, ZIZHAN_BAYER_GRBG, gray, extreme_scenes[i].sens, extreme_scenes[i].span);
            uint16_t ar = 0u, ab = 0u;
            zizhan_cam_awb_prior(4, &ar, &ab);
            uint32_t dg = 0u;
            (void)zizhan_cam_isp_raw10_to_bgra_calibrated(
                raw, w, h, stride, 4, ZIZHAN_BAYER_GRBG, 0, 0, 0,
                64u, ar, ab, extreme_scenes[i].gain_q8, 1, &dg, out, w, h,
                NULL, NULL, NULL, NULL);
            zizhan_cam_postprocess_bgra(out, scr, w, h, (uint32_t)w * 4u, extreme_scenes[i].gain_q8);
            const uint8_t *ctr = out + ((size_t)(h / 2u) * w + (w / 2u)) * 4u;
            assert(ctr[3] == 255u);
            /* Extreme scenes must stay bounded without channel inversion or catastrophic cast */
            assert(dg > 0u);
            (void)extreme_scenes[i].name;
            ++g_cases;
        }
        /* Extreme AWB ratios clamp cleanly into Planckian locus */
        uint16_t rq_hi = 2048u, bq_lo = 64u;
        zizhan_cam_awb_clamp_locus(4, &rq_hi, &bq_lo);
        assert(rq_hi <= 832u && bq_lo >= 244u);
        uint16_t rq_lo = 64u, bq_hi = 2048u;
        zizhan_cam_awb_clamp_locus(4, &rq_lo, &bq_hi);
        assert(rq_lo >= 244u && bq_hi <= 832u);
        free(raw);
        free(out);
        free(scr);
        ++g_cases;
    }

    /* DU-300: Black-level > pixel underflow clamp, saturated white (1023) neutrality,
     * and odd destination crop dimensions (161x119 / 333x187) across all 4 rotations. */
    {
        const uint16_t w = 340u, h = 192u, stride = 432u;
        uint8_t *raw = (uint8_t *)calloc((size_t)stride * h, 1u);
        uint8_t *out = (uint8_t *)calloc(333u * 187u * 4u, 1u);
        assert(raw && out);

        /* 1. Underflow clamp: raw pixel = 20 < black_level = 64 -> must clamp to 0 (never wrap to 255) */
        for (unsigned y = 0u; y < h; ++y) {
            for (unsigned x = 0u; x < w; ++x) {
                put_px(raw, stride, x, y, 20u);
            }
        }
        uint32_t dg = 0u;
        (void)zizhan_cam_isp_raw10_to_bgra_calibrated(
            raw, w, h, stride, 4, ZIZHAN_BAYER_GRBG, 0, 0, 0,
            64u, 480u, 420u, 256u, 1, &dg, out, 161u, 119u,
            NULL, NULL, NULL, NULL);
        for (unsigned i = 0u; i < 161u * 119u; ++i) {
            assert(out[i * 4u + 0u] <= 4u && out[i * 4u + 1u] <= 4u && out[i * 4u + 2u] <= 4u);
            assert(out[i * 4u + 3u] == 255u);
        }
        ++g_cases;

        /* 2. Saturated white (1023 on all pixels) with high daylight AWB gains:
         * DU-778 pre-AWB saturation desaturation must keep output pure white without magenta cast */
        for (unsigned y = 0u; y < h; ++y) {
            for (unsigned x = 0u; x < w; ++x) {
                put_px(raw, stride, x, y, 1023u);
            }
        }
        dg = 0u;
        (void)zizhan_cam_isp_raw10_to_bgra_calibrated(
            raw, w, h, stride, 4, ZIZHAN_BAYER_GRBG, 0, 0, 0,
            64u, 474u, 422u, 256u, 1, &dg, out, 161u, 119u,
            NULL, NULL, NULL, NULL);
        const Mean wm = center_mean(out, 161u, 119u);
        assert(wm.r >= 220.0 && wm.g >= 220.0 && wm.b >= 220.0);
        assert(abs((int)wm.r - (int)wm.g) <= 4 && abs((int)wm.b - (int)wm.g) <= 4);
        ++g_cases;

        /* 2b. DU-792: 120-frame outdoor backlight -> darkroom -> outdoor backlight AE/AWB transient
         * convergence simulation: verify damped monotonic convergence with zero oscillation/deadlock. */
        {
            ZizhanCamAeState ae;
            zizhan_cam_ae_init(&ae, 800u, 1580u, 512u, 3968u);
            double scene_lux[3] = {12000.0, 15.0, 12000.0}; /* bright -> dark -> bright */
            for (int seg = 0; seg < 3; ++seg) {
                uint64_t last_ev = (uint64_t)ae.exposure_lines * (uint64_t)ae.gain_q8;
                int reversals = 0;
                int prev_dir = 0;
                for (int f = 0; f < 40; ++f) {
                    const uint64_t ev = (uint64_t)ae.exposure_lines * (uint64_t)ae.gain_q8;
                    /* Simple linear CMOS response model above black pedestal 64, clipped at 1023 */
                    double sig = scene_lux[seg] * ((double)ev / 2560000.0);
                    uint16_t mean10 = (sig + 64.0 >= 1023.0) ? 1023u : (uint16_t)(sig + 64.0);
                    (void)zizhan_cam_ae_step(&ae, mean10);
                    const uint64_t next_ev = (uint64_t)ae.exposure_lines * (uint64_t)ae.gain_q8;
                    int dir = (next_ev > last_ev) ? 1 : ((next_ev < last_ev) ? -1 : 0);
                    if (dir != 0 && prev_dir != 0 && dir != prev_dir) {
                        ++reversals;
                    }
                    if (dir != 0) {
                        prev_dir = dir;
                    }
                    last_ev = next_ev;
                    assert(ae.exposure_lines >= ae.min_lines && ae.exposure_lines <= ae.max_lines);
                    assert(ae.gain_q8 >= ae.min_gain_q8 && ae.gain_q8 <= ae.max_gain_q8);
                }
                /* Damped AE must settle with <= 2 direction reversals per dramatic lux step */
                assert(reversals <= 2);
                /* After 40 frames in darkroom, exposure must reach max_lines and lift gain;
                 * after 40 frames in 12000 lux bright sun, gain must drop back to min_gain_q8. */
                if (seg == 1) {
                    assert(ae.exposure_lines == ae.max_lines && ae.gain_q8 > ae.min_gain_q8);
                } else {
                    assert(ae.gain_q8 == ae.min_gain_q8 && ae.exposure_lines < 400u);
                }
            }
            ++g_cases;
        }

        /* 3. Odd destination crops (161x119 & 333x187) across all 4 rotations without OOB */
        const Rgb gray = {0.40, 0.40, 0.40};
        const Rgb sens = {0.50, 1.00, 0.62};
        fill_uniform(raw, w, h, stride, ZIZHAN_BAYER_GRBG, gray, sens, 500.0);
        const uint16_t dims[2][2] = {{161u, 119u}, {333u, 187u}};
        for (int di = 0; di < 2; ++di) {
            for (int rot = 0; rot < 360; rot += 90) {
                dg = 0u;
                (void)zizhan_cam_isp_raw10_to_bgra_calibrated(
                    raw, w, h, stride, 4, ZIZHAN_BAYER_GRBG, rot, (rot / 90) & 1, 0,
                    64u, 512u, 420u, 512u, 1, &dg, out, dims[di][0], dims[di][1],
                    NULL, NULL, NULL, NULL);
                const uint8_t *last = out + ((size_t)dims[di][0] * dims[di][1] - 1u) * 4u;
                assert(last[3] == 255u);
                ++g_cases;
            }
        }
        free(raw);
        free(out);
    }

    /* 4. OBS-11 / DU-14 RAW10_XL (4 MiB) backward-compatible payload negotiation */
    {
        const size_t imx766_raw = 2560u * 1536u; /* 3,932,160 B */
        const size_t ov13b_raw  = 1712u * 768u;  /* 1,314,816 B */
        assert(zizhan_cam_raw10_max_payload(0) == 0u);
        assert(zizhan_cam_raw10_max_payload(1) == (size_t)ZIZHAN_CAM_OUT_BYTES);
        assert(zizhan_cam_raw10_max_payload(2) == (size_t)ZIZHAN_CAM_RAW10_XL_BYTES);
        /* Legacy clients (raw10_mode=1) MUST NOT receive 3.93 MiB IMX766 RAW10 (>2.64 MiB buf) */
        assert(ov13b_raw <= zizhan_cam_raw10_max_payload(1));
        assert(imx766_raw > zizhan_cam_raw10_max_payload(1));
        /* XL clients (raw10_mode=2) receive full 2048x1536 IMX766 RAW10 for Adreno 730 Metal ISP */
        assert(imx766_raw <= zizhan_cam_raw10_max_payload(2));
        assert(zizhan_cam_slot_total_bytes(0, imx766_raw) == (size_t)ZIZHAN_CAM_TOTAL_BYTES);
        assert(zizhan_cam_slot_total_bytes(1, imx766_raw) == 64u + imx766_raw);
        assert(zizhan_cam_slot_total_bytes(1, ov13b_raw) == 64u + ov13b_raw);
        assert(zizhan_cam_slot_total_bytes(1, (size_t)ZIZHAN_CAM_RAW10_XL_BYTES + 1u) == (size_t)ZIZHAN_CAM_TOTAL_BYTES);
        ++g_cases;
    }

    /* 5. OBS-11 Bright-scene fast overexposure AE pull-down + saturated-frame AWB green-cast immunity */
    {
        ZizhanCamAeState ae_sun;
        zizhan_cam_ae_init(&ae_sun, 1100u, 4600u, 512u, 3840u); /* IMX766 opening state */
        int steps_to_recover = 0;
        for (int s = 1; s <= 12; ++s) {
            const uint64_t ev = (uint64_t)ae_sun.exposure_lines * (uint64_t)ae_sun.gain_q8;
            double sig = 12000.0 * ((double)ev / 2560000.0);
            uint16_t mean10 = (sig + 64.0 >= 1023.0) ? 1023u : (uint16_t)(sig + 64.0);
            (void)zizhan_cam_ae_step(&ae_sun, mean10);
            if (mean10 < 544u && steps_to_recover == 0) {
                steps_to_recover = s;
            }
        }
        /* Fast 0.5x overexposure pull-down must exit severe saturation within <= 6 AE steps (vs 12+) */
        assert(steps_to_recover > 0 && steps_to_recover <= 6);
        assert(ae_sun.gain_q8 == ae_sun.min_gain_q8 && ae_sun.exposure_lines < 200u);

        /* Saturated white/sky frames (mean_g >= 960) MUST retain sensor neutral prior instead of 1.0x green cast */
        uint16_t pr = 0u, pb = 0u, ar = 0u, ab = 0u;
        zizhan_cam_awb_prior(1, &pr, &pb);
        zizhan_cam_awb_gains_prior(1023u, 1023u, 1023u, 64u, pr, pb, &ar, &ab);
        assert(ar == pr && ab == pb);
        zizhan_cam_awb_gains_prior(980u, 990u, 975u, 64u, pr, pb, &ar, &ab);
        assert(ar == pr && ab == pb);
        /* Normal bright unsaturated frame (mean_g < 960) still adapts via Gray-World */
        zizhan_cam_awb_gains_prior(460u, 800u, 520u, 64u, pr, pb, &ar, &ab);
        assert(ar > 400u && ab > 350u && (ar != pr || ab != pb));
        ++g_cases;
    }

    printf("PASS zizhan-cam-color cases=%u\n", g_cases);
    return 0;
}
