#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-25: Offline RAW10 A/B regression for SoftISP v3 (userland/zizhan-cam-metal-isp.h &
drivers/PongPower/ZizhanCamIsp.h):
  1. Clang C11/C++17 ASan+UBSan A/B benchmark on synthetic RAW10 4-quadrant test chart:
     - Dark-room high-ISO chroma noise std reduction >= 25% vs v2
     - High-contrast text edge luminance gradient retention >= 95% vs v2
     - Highlight [0.85, 1.0+] C^1 soft-knee strict monotonicity & zero hard-clip plateau
     - Large monochrome background (88%/100% yellow wall & blue screen) AWB safety clamp
     - One-click enable_v3=0 rollback parity & NULL/NaN/bounds safety
  2. Real macOS Metal GPU execution of kZizhanCamMetalIspV3Msl vs v2 MSL kernels
  3. arm64-apple-ios18.0 -Werror cross-target syntax verification."""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
METAL_HDR = ROOT / "userland" / "zizhan-cam-metal-isp.h"
ISP_HDR = ROOT / "drivers" / "PongPower" / "ZizhanCamIsp.h"
DRIVERS_INC = ROOT / "drivers" / "PongPower"

C_TEST_SRC = r"""
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "zizhan-cam-metal-isp.h"
#include "ZizhanCamIsp.h"

/* CFA channel at (x, y) for bayer_order: 0=R, 1=G, 2=B */
static int cfa_ch(uint32_t order, uint32_t x, uint32_t y) {
    static const int k[4][4] = {
        {1, 0, 2, 1}, /* GRBG */
        {0, 1, 1, 2}, /* RGGB */
        {2, 1, 1, 0}, /* BGGR */
        {1, 2, 0, 1}, /* GBRG */
    };
    return k[order & 3u][((y & 1u) << 1) | (x & 1u)];
}

static void put_raw10(uint8_t *raw, uint32_t stride, uint32_t x, uint32_t y, uint16_t v) {
    if (v > 1023u) {
        v = 1023u;
    }
    uint8_t *g = raw + (size_t)y * stride + (size_t)(x >> 2) * 5u;
    const uint32_t k = x & 3u;
    g[k] = (uint8_t)(v >> 2);
    g[4] = (uint8_t)((g[4] & ~(3u << (k * 2u))) | ((v & 3u) << (k * 2u)));
}

static uint32_t hash32(uint32_t x, uint32_t y, uint32_t salt) {
    uint32_t h = (x * 73856093u) ^ (y * 19349663u) ^ (salt * 83492791u);
    h ^= h >> 16;
    h *= 0x7feb352du;
    h ^= h >> 15;
    h *= 0x846ca68bu;
    h ^= h >> 16;
    return h;
}

/* Build 256x256 4-quadrant synthetic RAW10 test chart (RGGB, black=64):
 *  - Q1 (x<128, y<128): high-contrast black-on-white vertical & horizontal text bars
 *  - Q2 (x>=128, y<128): dark-room high-gain neutral gray with strong R/B chroma noise
 *  - Q3 (x<128, y>=128): linear highlight ramp from 0.45..1.00 (scaled by dgain -> 0.80..2.20)
 *  - Q4 (x>=128, y>=128): neutral midtone gray reference block */
static void build_test_chart(uint8_t *raw, uint32_t w, uint32_t h, uint32_t stride, uint32_t order) {
    memset(raw, 0, (size_t)h * stride);
    for (uint32_t y = 0u; y < h; ++y) {
        for (uint32_t x = 0u; x < w; ++x) {
            const int ch = cfa_ch(order, x, y);
            int val = 64;
            if (x < w / 2u && y < h / 2u) {
                /* High-contrast text bars: 3px dark strokes every 10px */
                const int dark_v = ((x % 10u) < 3u) ? 1 : 0;
                const int dark_h = (y >= h / 4u && ((y % 10u) < 3u)) ? 1 : 0;
                val = (dark_v || dark_h) ? 96 : 640;
            } else if (x >= w / 2u && y < h / 2u) {
                /* Dark-room neutral base with high-ISO chromatic readout speckle on R/B */
                const int base = 112;
                const int n_rb = (int)(hash32(x >> 1, y >> 1, 11u) % 97u) - 48;
                const int n_g  = (int)(hash32(x, y, 23u) % 9u) - 4;
                if (ch == 0) {
                    val = base + n_rb;
                } else if (ch == 2) {
                    val = base - n_rb;
                } else {
                    val = base + n_g;
                }
            } else if (x < w / 2u && y >= h / 2u) {
                /* Smooth horizontal highlight gradient spanning raw 420..920 */
                const float t = (float)x / (float)(w / 2u - 1u);
                val = (int)(420.0f + t * 500.0f + 0.5f);
            } else {
                val = 384;
            }
            if (val < 64) {
                val = 64;
            }
            if (val > 1023) {
                val = 1023;
            }
            put_raw10(raw, stride, x, y, (uint16_t)val);
        }
    }
}

/* Measure chroma std dev (sqrt(var(R-G) + var(B-G))) in a rectangular ROI. */
static double roi_chroma_std(const uint8_t *bgra, uint32_t w,
                             uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1) {
    double sum_cr = 0.0, sum_cb = 0.0;
    double sum_cr2 = 0.0, sum_cb2 = 0.0;
    uint32_t n = 0u;
    for (uint32_t y = y0; y < y1; ++y) {
        for (uint32_t x = x0; x < x1; ++x) {
            const uint8_t *p = bgra + ((size_t)y * w + x) * 4u;
            const double cr = (double)p[2] - (double)p[1];
            const double cb = (double)p[0] - (double)p[1];
            sum_cr += cr;
            sum_cb += cb;
            sum_cr2 += cr * cr;
            sum_cb2 += cb * cb;
            ++n;
        }
    }
    const double mcr = sum_cr / (double)n;
    const double mcb = sum_cb / (double)n;
    const double vcr = fmax(0.0, (sum_cr2 / (double)n) - mcr * mcr);
    const double vcb = fmax(0.0, (sum_cb2 / (double)n) - mcb * mcb);
    return sqrt(0.5 * (vcr + vcb));
}

/* Measure mean horizontal+vertical luminance gradient magnitude on text strokes. */
static double roi_edge_gradient(const uint8_t *bgra, uint32_t w,
                                uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1) {
    double sum_g = 0.0;
    uint32_t n = 0u;
    for (uint32_t y = y0; y + 1u < y1; ++y) {
        for (uint32_t x = x0; x + 1u < x1; ++x) {
            const uint8_t *p  = bgra + ((size_t)y * w + x) * 4u;
            const uint8_t *px = bgra + ((size_t)y * w + (x + 1u)) * 4u;
            const uint8_t *py = bgra + ((size_t)(y + 1u) * w + x) * 4u;
            const double yc = ((double)p[2]  + 2.0 * (double)p[1]  + (double)p[0])  * 0.25;
            const double yx = ((double)px[2] + 2.0 * (double)px[1] + (double)px[0]) * 0.25;
            const double yy = ((double)py[2] + 2.0 * (double)py[1] + (double)py[0]) * 0.25;
            sum_g += fabs(yx - yc) + fabs(yy - yc);
            ++n;
        }
    }
    return sum_g / (double)n;
}

/* Build a RAW10 scene with a large monochrome background (88% or 100%) + optional neutral patch,
 * simulating a CMOS sensor with daylight sensitivity (R=0.51, G=1.00, B=0.58). */
static void build_monochrome_scene(uint8_t *raw, uint32_t w, uint32_t h, uint32_t stride,
                                   uint32_t order, float bg_r, float bg_g, float bg_b,
                                   int include_gray_patch) {
    memset(raw, 0, (size_t)h * stride);
    const float sens_r = 0.51f;
    const float sens_g = 1.00f;
    const float sens_b = 0.58f;
    for (uint32_t y = 0u; y < h; ++y) {
        for (uint32_t x = 0u; x < w; ++x) {
            float sr = bg_r, sg = bg_g, sb = bg_b;
            /* Corner saturated lamp (top-left 8x8) + dark shadow (top-right 8x8) to test filtering */
            if (x < 8u && y < 8u) {
                sr = 2.5f; sg = 2.5f; sb = 2.5f;
            } else if (x >= w - 8u && y < 8u) {
                sr = 0.005f; sg = 0.005f; sb = 0.005f;
            } else if (include_gray_patch && x >= 16u && x < 56u && y >= 16u && y < 56u) {
                /* ~12% neutral 40% gray patch */
                sr = 0.45f; sg = 0.45f; sb = 0.45f;
            }
            const int ch = cfa_ch(order, x, y);
            const float sig = (ch == 0) ? (sr * sens_r) : ((ch == 1) ? (sg * sens_g) : (sb * sens_b));
            int v = (int)(64.0f + sig * 680.0f + 0.5f);
            if (v > 1023) {
                v = 1023;
            }
            if (v < 0) {
                v = 0;
            }
            put_raw10(raw, stride, x, y, (uint16_t)v);
        }
    }
}

int main(void) {
    /* 1. Highlight soft-knee C^1 continuity & strict monotonicity (float + integer Q16) */
    {
        const float k = 0.85f, h = 0.15f;
        const float eps = 1e-4f;
        const float y_l = zizhan_cam_softisp_v3_soft_knee(k - eps, k, h);
        const float y_0 = zizhan_cam_softisp_v3_soft_knee(k, k, h);
        const float y_r = zizhan_cam_softisp_v3_soft_knee(k + eps, k, h);
        const float slope_l = (y_0 - y_l) / eps;
        const float slope_r = (y_r - y_0) / eps;
        assert(fabsf(y_0 - k) < 1e-6f);
        assert(fabsf(slope_l - 1.0f) < 1e-3f);
        assert(fabsf(slope_r - 1.0f) < 2e-3f);

        ZizhanCamSoftIspV3Config cfg3 = zizhan_cam_softisp_v3_default_config(1u, 1024u, 1);
        float prev_knee = -1.0f;
        float prev_oetf = -1.0f;
        for (int i = 0; i <= 250; ++i) {
            const float x = (float)i * 0.01f; /* 0.00 .. 2.50 */
            const float yk = zizhan_cam_softisp_v3_soft_knee(x, k, h);
            const float yo = zizhan_cam_softisp_v3_srgb_oetf_scalar(x, &cfg3);
            assert(yk > prev_knee || i == 0);
            assert(yo >= prev_oetf);
            assert(yk >= 0.0f && yk < 1.0f);
            assert(yo >= 0.0f && yo <= 1.0f);
            prev_knee = yk;
            prev_oetf = yo;
        }
        /* Must preserve detail above 1.0 (not flat-clipped at 1.0 like hard clamp) */
        const float y_100 = zizhan_cam_softisp_v3_soft_knee(1.00f, k, h);
        const float y_150 = zizhan_cam_softisp_v3_soft_knee(1.50f, k, h);
        const float y_220 = zizhan_cam_softisp_v3_soft_knee(2.20f, k, h);
        assert(y_100 > 0.90f && y_100 < y_150 && y_150 < y_220 && y_220 < 1.0f);

        /* Pure-integer kernel helper zizhan_cam_isp_v3_soft_knee_q16 strict monotonicity */
        uint32_t prev_q = 0u;
        for (uint32_t q = 0u; q <= 200000u; q += 500u) {
            const uint32_t yq = zizhan_cam_isp_v3_soft_knee_q16(q);
            assert(yq >= prev_q && yq <= 65535u);
            if (q <= ZIZHAN_CAM_V3_KNEE_START_Q16) {
                assert(yq == q);
            }
            prev_q = yq;
        }
        assert(zizhan_cam_isp_v3_soft_knee_q16(65536u) < zizhan_cam_isp_v3_soft_knee_q16(131072u));
        assert(zizhan_cam_isp_v3_soft_knee_q16(131072u) < zizhan_cam_isp_v3_soft_knee_q16(262144u));
    }

    /* 2. 4-Quadrant RAW10 A/B comparison: SoftISP v3 vs SoftISP v2 */
    const uint32_t w = 256u, h = 256u, stride = 320u;
    uint8_t *raw = (uint8_t *)calloc((size_t)h * stride, 1u);
    uint8_t *out_v2 = (uint8_t *)calloc((size_t)w * h * 4u, 1u);
    uint8_t *out_v3 = (uint8_t *)calloc((size_t)w * h * 4u, 1u);
    uint8_t *scratch = (uint8_t *)calloc((size_t)w * h * 4u, 1u);
    assert(raw && out_v2 && out_v3 && scratch);

    build_test_chart(raw, w, h, stride, 1u);

    ZizhanCamMetalIspParams p;
    memset(&p, 0, sizeof(p));
    p.src_w = w; p.src_h = h; p.src_stride = stride;
    p.dst_w = w; p.dst_h = h; p.bayer_order = 1u;
    p.black_level = 64.0f / 1023.0f;
    p.awb_r = 1.0f; p.awb_b = 1.0f;
    p.dgain = 2.4f;
    p.lsc_k = 0.0f;
    p.ccm[0] = 1.0f; p.ccm[4] = 1.0f; p.ccm[8] = 1.0f;

    /* Test at BOTH mid-high ISO (1024 = 4x) and high ISO (3072 = 12x) */
    const uint32_t gains[2] = { 1024u, 3072u };
    double drop_pct_min = 100.0;
    double edge_ret_min = 100.0;
    for (unsigned gi = 0u; gi < 2u; ++gi) {
        const uint32_t gq8 = gains[gi];
        zizhan_cam_metal_isp_fill_iso_params(gq8, &p.chroma_blend, &p.sharp_k, &p.luma_coring);

        /* v2 run (enable_v3 = 0) */
        ZizhanCamSoftIspV3Config cfg2 = zizhan_cam_softisp_v3_default_config(1u, gq8, 0);
        assert(zizhan_cam_softisp_v3_raw10_to_bgra(raw, &p, &cfg2, gq8, out_v2, scratch) == 0);

        /* v3 run (enable_v3 = 1) */
        ZizhanCamSoftIspV3Config cfg3 = zizhan_cam_softisp_v3_default_config(1u, gq8, 1);
        assert(zizhan_cam_softisp_v3_raw10_to_bgra(raw, &p, &cfg3, gq8, out_v3, scratch) == 0);

        /* Metric A: Dark-room chroma noise std in Q2 [136..248, 8..120] */
        const double std_v2 = roi_chroma_std(out_v2, w, 136u, 8u, 248u, 120u);
        const double std_v3 = roi_chroma_std(out_v3, w, 136u, 8u, 248u, 120u);
        assert(std_v2 > 1.0);
        const double drop_pct = (std_v2 - std_v3) * 100.0 / std_v2;
        if (drop_pct < drop_pct_min) {
            drop_pct_min = drop_pct;
        }
        assert(drop_pct >= 25.0);

        /* Metric B: High-contrast text edge luminance gradient in Q1 [8..120, 8..120] */
        const double grad_v2 = roi_edge_gradient(out_v2, w, 8u, 8u, 120u, 120u);
        const double grad_v3 = roi_edge_gradient(out_v3, w, 8u, 8u, 120u, 120u);
        assert(grad_v2 > 10.0);
        const double edge_ret = (grad_v3 * 100.0) / grad_v2;
        if (edge_ret < edge_ret_min) {
            edge_ret_min = edge_ret;
        }
        assert(edge_ret >= 95.0);

        /* Metric C: Highlight ramp in Q3 (row y=192, x=4..124) monotonic without inversion,
         * and v3 retains highlight separation where v2 hard-clips at 255! */
        int prev_y = -1;
        int v2_clipped = 0, v3_clipped = 0;
        for (uint32_t x = 4u; x < 124u; ++x) {
            const uint8_t *p3 = out_v3 + ((size_t)192u * w + x) * 4u;
            const uint8_t *p2 = out_v2 + ((size_t)192u * w + x) * 4u;
            const int y3 = ((int)p3[2] + 2 * (int)p3[1] + (int)p3[0]) >> 2;
            const int y2 = ((int)p2[2] + 2 * (int)p2[1] + (int)p2[0]) >> 2;
            assert(y3 >= prev_y); /* zero inversion! */
            prev_y = y3;
            if (y2 >= 255) { ++v2_clipped; }
            if (y3 >= 255) { ++v3_clipped; }
        }
        assert(v2_clipped > 40);
        assert(v3_clipped < v2_clipped);
    }

    /* 3. Extreme monochrome scenes AWB safety clamp (88% & 100% yellow wall / blue screen) */
    const uint32_t mw = 128u, mh = 128u, mstride = 160u;
    uint8_t *mraw = (uint8_t *)calloc((size_t)mh * mstride, 1u);
    assert(mraw != NULL);
    ZizhanCamSoftIspV3Config awb_v2 = zizhan_cam_softisp_v3_default_config(1u, 512u, 0);
    ZizhanCamSoftIspV3Config awb_v3 = zizhan_cam_softisp_v3_default_config(1u, 512u, 1);

    /* 3a. 88% Yellow wall + 12% neutral gray patch (true D65 AWB is R=1/0.51=1.96, B=1/0.58=1.72) */
    build_monochrome_scene(mraw, mw, mh, mstride, 1u, 0.90f, 0.82f, 0.08f, 1);
    float r2_yel = 0.0f, b2_yel = 0.0f, r3_yel = 0.0f, b3_yel = 0.0f;
    uint32_t v_ok = 0u, v_rej = 0u;
    zizhan_cam_softisp_v3_estimate_awb_raw10(mraw, mw, mh, mstride, 1u, &awb_v2, &r2_yel, &b2_yel, NULL, NULL);
    zizhan_cam_softisp_v3_estimate_awb_raw10(mraw, mw, mh, mstride, 1u, &awb_v3, &r3_yel, &b3_yel, &v_ok, &v_rej);
    const float err_v2_yel = fabsf(r2_yel - 1.96f) + fabsf(b2_yel - 1.72f);
    const float err_v3_yel = fabsf(r3_yel - 1.96f) + fabsf(b3_yel - 1.72f);
    assert(v_rej > v_ok);
    assert(err_v3_yel < 0.15f);
    assert(err_v3_yel < err_v2_yel * 0.25f);

    /* 3b. 88% Blue screen + 12% neutral gray patch */
    build_monochrome_scene(mraw, mw, mh, mstride, 1u, 0.08f, 0.24f, 0.92f, 1);
    float r2_blu = 0.0f, b2_blu = 0.0f, r3_blu = 0.0f, b3_blu = 0.0f;
    zizhan_cam_softisp_v3_estimate_awb_raw10(mraw, mw, mh, mstride, 1u, &awb_v2, &r2_blu, &b2_blu, NULL, NULL);
    zizhan_cam_softisp_v3_estimate_awb_raw10(mraw, mw, mh, mstride, 1u, &awb_v3, &r3_blu, &b3_blu, &v_ok, &v_rej);
    const float err_v2_blu = fabsf(r2_blu - 1.96f) + fabsf(b2_blu - 1.72f);
    const float err_v3_blu = fabsf(r3_blu - 1.96f) + fabsf(b3_blu - 1.72f);
    assert(err_v3_blu < 0.15f);
    assert(err_v3_blu < err_v2_blu * 0.25f);

    /* 3c. 100% Pure Yellow wall & 100% Pure Blue screen (zero neutral pixels -> safe prior fallback) */
    build_monochrome_scene(mraw, mw, mh, mstride, 1u, 0.90f, 0.82f, 0.08f, 0);
    float r3_py = 0.0f, b3_py = 0.0f;
    zizhan_cam_softisp_v3_estimate_awb_raw10(mraw, mw, mh, mstride, 1u, &awb_v3, &r3_py, &b3_py, &v_ok, &v_rej);
    assert(v_ok == 0u && fabsf(r3_py - 500.0f / 256.0f) < 0.05f && fabsf(b3_py - 440.0f / 256.0f) < 0.05f);

    build_monochrome_scene(mraw, mw, mh, mstride, 1u, 0.08f, 0.22f, 0.92f, 0);
    float r3_pb = 0.0f, b3_pb = 0.0f;
    zizhan_cam_softisp_v3_estimate_awb_raw10(mraw, mw, mh, mstride, 1u, &awb_v3, &r3_pb, &b3_pb, &v_ok, &v_rej);
    assert(v_ok == 0u && fabsf(r3_pb - 500.0f / 256.0f) < 0.05f && fabsf(b3_pb - 440.0f / 256.0f) < 0.05f);

    /* 3d. Direct extreme R/B ratio clamp (float + pure-integer ZizhanCamIsp.h Q8) */
    float cr = 0.0f, cb = 0.0f;
    zizhan_cam_softisp_v3_awb_clamp(&awb_v3, 0.20f, 9.00f, &cr, &cb);
    const float pr_ratio = (500.0f / 440.0f);
    assert(cr >= 0.95f && cr <= 2.85f && cb >= 0.95f && cb <= 2.85f);
    assert((cr / cb) >= pr_ratio * 0.57f && (cr / cb) <= pr_ratio * 1.73f);

    uint16_t qr = 64u, qb = 2000u;
    zizhan_cam_isp_v3_awb_clamp_q8(1, &qr, &qb);
    assert(qr >= ZIZHAN_CAM_V3_AWB_MIN_Q8 && qr <= ZIZHAN_CAM_V3_AWB_MAX_Q8);
    assert(qb >= ZIZHAN_CAM_V3_AWB_MIN_Q8 && qb <= ZIZHAN_CAM_V3_AWB_MAX_Q8);
    const double q_rel = ((double)qr / (double)qb) / (500.0 / 440.0);
    assert(q_rel >= 0.56 && q_rel <= 1.75);

    /* 3e. NULL / NaN / invalid argument guards */
    assert(zizhan_cam_softisp_v3_raw10_to_bgra(NULL, &p, &awb_v3, 256u, out_v3, scratch) == -1);
    float nan_v = __builtin_nanf("");
    zizhan_cam_softisp_v3_awb_clamp(&awb_v3, nan_v, nan_v, &cr, &cb);
    assert(cr == cr && cb == cb && cr >= 0.95f && cb >= 0.95f);
    assert(zizhan_cam_softisp_v3_soft_knee(nan_v, 0.85f, 0.15f) == 0.0f);
    zizhan_cam_isp_v3_awb_clamp_q8(1, NULL, NULL);

    free(mraw);
    free(raw);
    free(out_v2);
    free(out_v3);
    free(scratch);

    printf("PASS zizhan-cam-softisp-v3 CPU_AB: dark_chroma_drop=%.1f%% edge_grad_ret=%.1f%% yel_err=%.3f->%.3f blu_err=%.3f->%.3f\n",
           drop_pct_min, edge_ret_min, err_v2_yel, err_v3_yel, err_v2_blu, err_v3_blu);
    return 0;
}
"""

METAL_TEST_SRC = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "zizhan-cam-metal-isp.h"

static int cfa_ch(uint32_t order, uint32_t x, uint32_t y) {
    static const int k[4][4] = {
        {1, 0, 2, 1}, {0, 1, 1, 2}, {2, 1, 1, 0}, {1, 2, 0, 1},
    };
    return k[order & 3u][((y & 1u) << 1) | (x & 1u)];
}

static void put_raw10(uint8_t *raw, uint32_t stride, uint32_t x, uint32_t y, uint16_t v) {
    if (v > 1023u) { v = 1023u; }
    uint8_t *g = raw + (size_t)y * stride + (size_t)(x >> 2) * 5u;
    const uint32_t k = x & 3u;
    g[k] = (uint8_t)(v >> 2);
    g[4] = (uint8_t)((g[4] & ~(3u << (k * 2u))) | ((v & 3u) << (k * 2u)));
}

static uint32_t hash32(uint32_t x, uint32_t y, uint32_t salt) {
    uint32_t h = (x * 73856093u) ^ (y * 19349663u) ^ (salt * 83492791u);
    h ^= h >> 16; h *= 0x7feb352du; h ^= h >> 15; h *= 0x846ca68bu; h ^= h >> 16;
    return h;
}

static double roi_chroma_std_u32(const uint32_t *bgra, uint32_t w,
                                 uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1) {
    double scr = 0.0, scb = 0.0, scr2 = 0.0, scb2 = 0.0;
    uint32_t n = 0u;
    for (uint32_t y = y0; y < y1; ++y) {
        for (uint32_t x = x0; x < x1; ++x) {
            uint32_t px = bgra[(size_t)y * w + x];
            double b = (double)(px & 0xFFu);
            double g = (double)((px >> 8) & 0xFFu);
            double r = (double)((px >> 16) & 0xFFu);
            double cr = r - g, cb = b - g;
            scr += cr; scb += cb; scr2 += cr * cr; scb2 += cb * cb;
            ++n;
        }
    }
    double mcr = scr / (double)n, mcb = scb / (double)n;
    double vcr = fmax(0.0, scr2 / (double)n - mcr * mcr);
    double vcb = fmax(0.0, scb2 / (double)n - mcb * mcb);
    return sqrt(0.5 * (vcr + vcb));
}

static double roi_edge_grad_u32(const uint32_t *bgra, uint32_t w,
                                uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1) {
    double sg = 0.0;
    uint32_t n = 0u;
    for (uint32_t y = y0; y + 1u < y1; ++y) {
        for (uint32_t x = x0; x + 1u < x1; ++x) {
            uint32_t p  = bgra[(size_t)y * w + x];
            uint32_t px = bgra[(size_t)y * w + (x + 1u)];
            uint32_t py = bgra[(size_t)(y + 1u) * w + x];
            double yc = ((double)((p >> 16) & 255u) + 2.0 * (double)((p >> 8) & 255u) + (double)(p & 255u)) * 0.25;
            double yx = ((double)((px >> 16) & 255u) + 2.0 * (double)((px >> 8) & 255u) + (double)(px & 255u)) * 0.25;
            double yy = ((double)((py >> 16) & 255u) + 2.0 * (double)((py >> 8) & 255u) + (double)(py & 255u)) * 0.25;
            sg += fabs(yx - yc) + fabs(yy - yc);
            ++n;
        }
    }
    return sg / (double)n;
}

int main(void) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) {
            printf("SKIP_NO_MTL_DEV\n");
            return 0;
        }
        NSError *err = nil;
        id<MTLLibrary> libV2 = [dev newLibraryWithSource:[NSString stringWithUTF8String:kZizhanCamMetalIspMsl] options:nil error:&err];
        assert(libV2 != nil);
        id<MTLLibrary> libV3 = [dev newLibraryWithSource:[NSString stringWithUTF8String:kZizhanCamMetalIspV3Msl] options:nil error:&err];
        if (!libV3) {
            fprintf(stderr, "MSL v3 compile failed: %s\n", err.localizedDescription.UTF8String);
            return 2;
        }
        id<MTLComputePipelineState> pV2_1 = [dev newComputePipelineStateWithFunction:[libV2 newFunctionWithName:@"zizhan_raw10_to_bgra_buf_metal"] error:&err];
        id<MTLComputePipelineState> pV2_2 = [dev newComputePipelineStateWithFunction:[libV2 newFunctionWithName:@"zizhan_postprocess_ycbcr_buf_metal"] error:&err];
        id<MTLComputePipelineState> pV3_1 = [dev newComputePipelineStateWithFunction:[libV3 newFunctionWithName:@"zizhan_raw10_to_bgra_v3_metal"] error:&err];
        id<MTLComputePipelineState> pV3_H = [dev newComputePipelineStateWithFunction:[libV3 newFunctionWithName:@"zizhan_bilateral_chroma_h_v3_metal"] error:&err];
        id<MTLComputePipelineState> pV3_V = [dev newComputePipelineStateWithFunction:[libV3 newFunctionWithName:@"zizhan_bilateral_chroma_v_v3_metal"] error:&err];
        assert(pV2_1 && pV2_2 && pV3_1 && pV3_H && pV3_V);

        const uint32_t w = 256u, h = 256u, stride = 320u;
        id<MTLBuffer> rawBuf = [dev newBufferWithLength:(size_t)h * stride options:MTLResourceStorageModeShared];
        uint8_t *rp = (uint8_t *)rawBuf.contents;
        memset(rp, 0, (size_t)h * stride);
        for (uint32_t y = 0u; y < h; ++y) {
            for (uint32_t x = 0u; x < w; ++x) {
                int ch = cfa_ch(1u, x, y);
                int val = 384;
                if (x < w / 2u && y < h / 2u) {
                    val = ((x % 10u) < 3u || (y >= h / 4u && (y % 10u) < 3u)) ? 96 : 640;
                } else if (x >= w / 2u && y < h / 2u) {
                    int n_rb = (int)(hash32(x >> 1, y >> 1, 11u) % 97u) - 48;
                    int n_g  = (int)(hash32(x, y, 23u) % 9u) - 4;
                    val = (ch == 0) ? (112 + n_rb) : ((ch == 2) ? (112 - n_rb) : (112 + n_g));
                } else if (x < w / 2u && y >= h / 2u) {
                    val = (int)(420.0f + ((float)x / 127.0f) * 500.0f + 0.5f);
                }
                if (val < 64) { val = 64; }
                if (val > 1023) { val = 1023; }
                put_raw10(rp, stride, x, y, (uint16_t)val);
            }
        }

        ZizhanCamMetalIspParams mp;
        memset(&mp, 0, sizeof(mp));
        mp.src_w = w; mp.src_h = h; mp.src_stride = stride;
        mp.dst_w = w; mp.dst_h = h; mp.bayer_order = 1u;
        mp.black_level = 64.0f / 1023.0f;
        mp.awb_r = 1.0f; mp.awb_b = 1.0f; mp.dgain = 2.4f; mp.lsc_k = 0.0f;
        mp.ccm[0] = 1.0f; mp.ccm[4] = 1.0f; mp.ccm[8] = 1.0f;
        zizhan_cam_metal_isp_fill_iso_params(1024u, &mp.chroma_blend, &mp.sharp_k, &mp.luma_coring);

        id<MTLBuffer> pBuf = [dev newBufferWithBytes:&mp length:sizeof(mp) options:MTLResourceStorageModeShared];
        id<MTLBuffer> stV2 = [dev newBufferWithLength:(size_t)w * h * 4u options:MTLResourceStorageModeShared];
        id<MTLBuffer> outV2 = [dev newBufferWithLength:(size_t)w * h * 4u options:MTLResourceStorageModeShared];
        id<MTLBuffer> stV3 = [dev newBufferWithLength:(size_t)w * h * 4u options:MTLResourceStorageModeShared];
        id<MTLBuffer> midV3 = [dev newBufferWithLength:(size_t)w * h * 4u options:MTLResourceStorageModeShared];
        id<MTLBuffer> outV3 = [dev newBufferWithLength:(size_t)w * h * 4u options:MTLResourceStorageModeShared];

        id<MTLCommandQueue> q = [dev newCommandQueue];
        id<MTLCommandBuffer> cb = [q commandBuffer];
        MTLSize grid = MTLSizeMake(w, h, 1);
        MTLSize tg = MTLSizeMake(8, 8, 1);

        id<MTLComputeCommandEncoder> e = [cb computeCommandEncoder];
        [e setComputePipelineState:pV2_1];
        [e setBuffer:rawBuf offset:0 atIndex:0]; [e setBuffer:pBuf offset:0 atIndex:1]; [e setBuffer:stV2 offset:0 atIndex:2];
        [e dispatchThreads:grid threadsPerThreadgroup:tg];
        [e setComputePipelineState:pV2_2];
        [e setBuffer:stV2 offset:0 atIndex:0]; [e setBuffer:outV2 offset:0 atIndex:1]; [e setBuffer:pBuf offset:0 atIndex:2];
        [e dispatchThreads:grid threadsPerThreadgroup:tg];

        [e setComputePipelineState:pV3_1];
        [e setBuffer:rawBuf offset:0 atIndex:0]; [e setBuffer:pBuf offset:0 atIndex:1]; [e setBuffer:stV3 offset:0 atIndex:2];
        [e dispatchThreads:grid threadsPerThreadgroup:tg];
        [e setComputePipelineState:pV3_H];
        [e setBuffer:stV3 offset:0 atIndex:0]; [e setBuffer:midV3 offset:0 atIndex:1]; [e setBuffer:pBuf offset:0 atIndex:2];
        [e dispatchThreads:grid threadsPerThreadgroup:tg];
        [e setComputePipelineState:pV3_V];
        [e setBuffer:stV3 offset:0 atIndex:0]; [e setBuffer:midV3 offset:0 atIndex:1]; [e setBuffer:outV3 offset:0 atIndex:2]; [e setBuffer:pBuf offset:0 atIndex:3];
        [e dispatchThreads:grid threadsPerThreadgroup:tg];
        [e endEncoding];
        [cb commit];
        [cb waitUntilCompleted];
        assert(cb.status == MTLCommandBufferStatusCompleted);

        const uint32_t *u2 = (const uint32_t *)outV2.contents;
        const uint32_t *u3 = (const uint32_t *)outV3.contents;
        double std_v2 = roi_chroma_std_u32(u2, w, 136u, 8u, 248u, 120u);
        double std_v3 = roi_chroma_std_u32(u3, w, 136u, 8u, 248u, 120u);
        double drop_pct = (std_v2 - std_v3) * 100.0 / std_v2;
        double g2 = roi_edge_grad_u32(u2, w, 8u, 8u, 120u, 120u);
        double g3 = roi_edge_grad_u32(u3, w, 8u, 8u, 120u, 120u);
        double edge_ret = (g3 * 100.0) / g2;
        assert(drop_pct >= 25.0);
        assert(edge_ret >= 95.0);
        int prev_y = -1;
        for (uint32_t x = 4u; x < 124u; ++x) {
            uint32_t px = u3[(size_t)192u * w + x];
            int y3 = ((int)((px >> 16) & 255u) + 2 * (int)((px >> 8) & 255u) + (int)(px & 255u)) >> 2;
            assert(y3 >= prev_y);
            prev_y = y3;
        }
        printf("PASS zizhan-cam-softisp-v3 METAL_GPU dev=%s dark_chroma_drop=%.1f%% edge_grad_ret=%.1f%%\n",
               dev.name.UTF8String, drop_pct, edge_ret);
    }
    return 0;
}
"""


def main() -> int:
    cc = shutil.which("clang") or shutil.which("cc") or "cc"
    cxx = shutil.which("clang++") or shutil.which("c++") or "c++"

    with tempfile.TemporaryDirectory(prefix="zizhan-softisp-v3-") as td:
        tdir = pathlib.Path(td)

        # 1. C11 ASan + UBSan A/B regression
        c_src = tdir / "softisp_v3.c"
        c_bin = tdir / "softisp_v3_c"
        c_src.write_text(C_TEST_SRC, encoding="utf-8")
        subprocess.run(
            [
                cc, "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-I", str(ROOT / "userland"), "-I", str(DRIVERS_INC),
                str(c_src), "-lm", "-o", str(c_bin),
            ],
            check=True,
        )
        out_c = subprocess.check_output([str(c_bin)], text=True).strip()
        assert "PASS zizhan-cam-softisp-v3 CPU_AB" in out_c, out_c
        print(out_c)

        # 2. C++17 ASan + UBSan compile + run check (header C++ safety)
        cpp_src = tdir / "softisp_v3.cpp"
        cpp_bin = tdir / "softisp_v3_cpp"
        cpp_src.write_text(C_TEST_SRC, encoding="utf-8")
        subprocess.run(
            [
                cxx, "-std=c++17", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-I", str(ROOT / "userland"), "-I", str(DRIVERS_INC),
                str(cpp_src), "-lm", "-o", str(cpp_bin),
            ],
            check=True,
        )
        out_cpp = subprocess.check_output([str(cpp_bin)], text=True).strip()
        assert "PASS zizhan-cam-softisp-v3 CPU_AB" in out_cpp, out_cpp

        # 3. macOS Metal GPU compile + execution of kZizhanCamMetalIspV3Msl
        if sys.platform == "darwin" and shutil.which("clang"):
            m_src = tdir / "softisp_v3_metal.m"
            m_bin = tdir / "softisp_v3_metal"
            m_src.write_text(METAL_TEST_SRC, encoding="utf-8")
            subprocess.run(
                [
                    "clang", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                    "-I", str(ROOT / "userland"),
                    str(m_src), "-framework", "Foundation", "-framework", "Metal",
                    "-o", str(m_bin),
                ],
                check=True,
            )
            out_m = subprocess.check_output([str(m_bin)], text=True).strip()
            assert "PASS zizhan-cam-softisp-v3 METAL_GPU" in out_m or "SKIP_NO_MTL_DEV" in out_m, out_m
            print(out_m)

        # 4. arm64-apple-ios18.0 -Werror cross-target syntax check
        if sys.platform == "darwin" and shutil.which("xcrun"):
            sdk_p = subprocess.run(
                ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
                capture_output=True, text=True, check=False,
            )
            if sdk_p.returncode == 0 and sdk_p.stdout.strip():
                ios_sdk = sdk_p.stdout.strip()
                syn_c = tdir / "ios_syntax.c"
                syn_c.write_text(
                    '#include "zizhan-cam-metal-isp.h"\n'
                    '#include "ZizhanCamIsp.h"\n'
                    "int zizhan_ios_syntax_anchor(void) {\n"
                    "    ZizhanCamSoftIspV3Config cfg = zizhan_cam_softisp_v3_default_config(1u, 1024u, 1);\n"
                    "    uint16_t rq = 500u, bq = 440u;\n"
                    "    zizhan_cam_isp_v3_awb_clamp_q8(1, &rq, &bq);\n"
                    "    return (int)zizhan_cam_isp_v3_soft_knee_q16(60000u) + (int)cfg.enable_v3 + (int)rq + (int)bq;\n"
                    "}\n",
                    encoding="utf-8",
                )
                subprocess.run(
                    [
                        "xcrun", "--sdk", "iphoneos", "clang",
                        "-target", "arm64-apple-ios18.0", "-isysroot", ios_sdk,
                        "-std=c11", "-fsyntax-only", "-Wall", "-Wextra", "-Werror",
                        "-I", str(ROOT / "userland"), "-I", str(DRIVERS_INC),
                        str(syn_c),
                    ],
                    check=True,
                )
                print("PASS zizhan-cam-softisp-v3 IOS18_SYNTAX (arm64-apple-ios18.0 -Werror)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
