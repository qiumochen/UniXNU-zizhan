/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "../../../userland/zizhan-cam-proto.h"
#include "../../../userland/zizhan-cam-metal-isp.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void pack_raw10_quad(uint8_t *raw, uint16_t stride, uint16_t x, uint16_t y,
                            uint16_t p00, uint16_t p01, uint16_t p10, uint16_t p11) {
    uint8_t *r0 = raw + (size_t)y * stride + (size_t)(x / 4u) * 5u;
    uint8_t *r1 = raw + (size_t)(y + 1u) * stride + (size_t)(x / 4u) * 5u;
    const unsigned sub = x & 2u;
    r0[sub + 0u] = (uint8_t)(p00 >> 2);
    r0[sub + 1u] = (uint8_t)(p01 >> 2);
    r0[4u] = (uint8_t)((r0[4u] & ~(0xfu << (sub * 2u))) |
                       (((p00 & 3u) | ((p01 & 3u) << 2)) << (sub * 2u)));
    r1[sub + 0u] = (uint8_t)(p10 >> 2);
    r1[sub + 1u] = (uint8_t)(p11 >> 2);
    r1[4u] = (uint8_t)((r1[4u] & ~(0xfu << (sub * 2u))) |
                       (((p10 & 3u) | ((p11 & 3u) << 2)) << (sub * 2u)));
}

static void test_ae_closed_loop(void) {
    ZizhanCamAeState ae;
    zizhan_cam_ae_init(&ae, 400u, 1500u, 256u, 3840u);

    /* Dark scene (mean10 = 80, signal = 16 vs target 160): AE increases exposure lines first */
    for (int i = 0; i < 6; ++i) {
        (void)zizhan_cam_ae_step(&ae, 80u);
    }
    assert(ae.exposure_lines > 1000u);

    /* Very dark scene saturates exposure at max_lines=1500, then increases analog gain > 1.0x */
    for (int i = 0; i < 6; ++i) {
        (void)zizhan_cam_ae_step(&ae, 75u);
    }
    assert(ae.exposure_lines == 1500u);
    assert(ae.gain_q8 > 512u);

    /* Within +-15% deadband of target (64 + 160 = 224): AE returns 0 (no hunting) */
    const uint32_t hold_lines = ae.exposure_lines, hold_gain = ae.gain_q8;
    assert(zizhan_cam_ae_step(&ae, 224u) == 0);
    assert(ae.exposure_lines == hold_lines && ae.gain_q8 == hold_gain);

    /* Overexposed scene (mean10 = 900): AE steps down gain & exposure */
    assert(zizhan_cam_ae_step(&ae, 900u) == 1);
    assert((uint64_t)ae.exposure_lines * ae.gain_q8 < (uint64_t)hold_lines * hold_gain);
}

static void test_awb_and_isp_bgra(void) {
    const uint16_t sw = 320u, sh = 240u, stride = 400u;
    uint8_t *raw = (uint8_t *)calloc(1, (size_t)stride * sh);
    uint8_t *bgra = (uint8_t *)calloc(1, 160u * 120u * 4u);
    assert(raw && bgra);

    /* Warm indoor tungsten cast on GRBG Bayer: R=364, G=264, B=164 (above black=64 -> R=300, G=200, B=100) */
    for (uint16_t y = 0; y < sh; y += 2u) {
        for (uint16_t x = 0; x < sw; x += 2u) {
            pack_raw10_quad(raw, stride, x, y, 264u, 364u, 164u, 264u);
        }
    }

    uint16_t mean10 = 0, r10 = 0, g10 = 0, b10 = 0;
    (void)zizhan_cam_isp_raw10_to_bgra(raw, sw, sh, stride, ZIZHAN_BAYER_GRBG, 0, 0,
                                       64u, 256u, 256u, bgra, 160u, 120u,
                                       &mean10, &r10, &g10, &b10);
    assert(r10 == 364u && g10 == 264u && b10 == 164u);

    uint16_t rq = 256u, bq = 256u;
    zizhan_cam_awb_gains(r10, g10, b10, 64u, &rq, &bq);
    /* Expected: rq = 200*256/300 = 170, bq = 200*256/100 = 512 (F-05: 2.0x is inside the 0.5x..4x
     * range; the former 1.8x clamp left this warm scene uncorrected) */
    assert(rq >= 168u && rq <= 172u);
    assert(bq == 512u);

    const uint16_t luma = zizhan_cam_isp_raw10_to_bgra(
        raw, sw, sh, stride, ZIZHAN_BAYER_GRBG, 0, 0,
        64u, rq, bq, bgra, 160u, 120u, &mean10, NULL, NULL, NULL);
    assert(luma > 100u);
    /* Neutralized pixel: R andG should now be within 2 levels of each other */
    const int diff_rg = (int)bgra[2] - (int)bgra[1];
    assert(diff_rg >= -3 && diff_rg <= 3 && bgra[3] == 255u);

    /* Also test QR stamp bounds + pure-C ISO-18004 QR scanner on noisy optical 960x720 BGRA frame */
    uint8_t *f960 = (uint8_t *)calloc(1, ZIZHAN_CAM_OUT_BYTES);
    assert(f960 != NULL);
    for (size_t i = 0; i < ZIZHAN_CAM_OUT_BYTES; i += 4u) {
        f960[i + 0u] = (uint8_t)(40u + ((i * 17u) & 63u));
        f960[i + 1u] = (uint8_t)(60u + ((i * 31u) & 63u));
        f960[i + 2u] = (uint8_t)(50u + ((i * 13u) & 63u));
        f960[i + 3u] = 255u;
    }
    zizhan_cam_stamp_test_qr(f960, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H);
    /* Bottom-right quiet zone pixel (W-17, H-17) must be white (255,255,255,255) */
    const uint8_t *qz = f960 + ((size_t)(ZIZHAN_CAM_OUT_H - 17u) * ZIZHAN_CAM_OUT_W + (ZIZHAN_CAM_OUT_W - 17u)) * 4u;
    assert(qz[0] == 255u && qz[1] == 255u && qz[2] == 255u && qz[3] == 255u);

    char qr_msg[128] = {0};
    uint16_t qr_box[4] = {0};
    const int qr_ok = zizhan_qr_scan_bgra(f960, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H,
                                          ZIZHAN_CAM_OUT_STRIDE, qr_msg, sizeof(qr_msg), qr_box);
    assert(qr_ok == 1);
    assert(strcmp(qr_msg, "https://unixnu.org/zizhan-qr-ok") == 0);
    assert(qr_box[0] >= 740u && qr_box[1] >= 520u && qr_box[2] >= 120u && qr_box[3] >= 120u);

    /* Test RAW10 Tenengrad AF sharpness metric: sharp high-frequency checkerboard >> flat blurred frame */
    memset(raw, 0, (size_t)stride * sh);
    for (uint16_t y = 0; y < sh; y += 2u) {
        for (uint16_t x = 0; x < sw; x += 2u) {
            pack_raw10_quad(raw, stride, x, y, 250u, 252u, 248u, 250u);
        }
    }
    const uint32_t blur_sh = zizhan_cam_raw10_sharpness(raw, sw, sh, stride);
    for (uint16_t y = 0; y < sh; y += 2u) {
        for (uint16_t x = 0; x < sw; x += 2u) {
            const uint16_t hi = (((x >> 2) ^ (y >> 1)) & 1u) ? 780u : 120u;
            pack_raw10_quad(raw, stride, x, y, hi, hi, hi, hi);
        }
    }
    const uint32_t sharp_sh = zizhan_cam_raw10_sharpness(raw, sw, sh, stride);
    assert(sharp_sh > 100000u && sharp_sh > blur_sh * 100u);

    free(f960);
    free(bgra);
    free(raw);
}

static void test_cam04_orientation_bayer_hotpixel_and_denoise(void) {
    /* 1. Verify 90 deg CW rear mount rotation + native Bayer parity invariance:
     *    Raw sensor is 160x120 (even). Under 90 deg CW rotation -> 120x160 upright portrait:
     *    - Raw bottom-left (x=0..18, y=100..118) moves to output TOP-LEFT (ox=4, oy=4)!
     *    - Raw top-left (x=0..18, y=0..18) moves to output TOP-RIGHT (ox=115, oy=4)!
     *    Pack pure RED (R=700, G=100, B=100) at raw bottom-left and pure BLUE (R=100, G=100, B=700)
     *    at raw top-left in GRBG order, and verify NO R/B channel swap occurs after 90 deg CW! */
    const uint16_t sw = 160u, sh = 120u, stride = 200u;
    uint8_t *raw = (uint8_t *)calloc(1, (size_t)stride * sh);
    uint8_t *out_rear = (uint8_t *)calloc(1, 120u * 160u * 4u);
    assert(raw && out_rear);
    for (uint16_t y = 0; y < sh; y += 2u) {
        for (uint16_t x = 0; x < sw; x += 2u) {
            uint16_t r = 240u, g = 240u, b = 240u;
            if (x < 24u && y >= 96u) {
                r = 720u; g = 110u; b = 110u; /* raw bottom-left = RED */
            } else if (x < 24u && y < 24u) {
                r = 110u; g = 110u; b = 720u; /* raw top-left = BLUE */
            }
            /* GRBG: p00=G, p01=R, p10=B, p11=G */
            pack_raw10_quad(raw, stride, x, y, g, r, b, g);
        }
    }
    uint32_t dgain = 0;
    (void)zizhan_cam_isp_raw10_to_bgra_ex(
        raw, sw, sh, stride, ZIZHAN_BAYER_GRBG, 90, 0, 0,
        64u, 256u, 256u, 256u, 1, &dgain, out_rear, 120u, 160u,
        NULL, NULL, NULL, NULL);
    const uint8_t *tl = out_rear + (4u * 120u + 4u) * 4u;
    const uint8_t *tr = out_rear + (4u * 120u + 115u) * 4u;
    const uint8_t *mid = out_rear + (80u * 120u + 60u) * 4u;
    /* BGRA layout: [0]=B, [1]=G, [2]=R, [3]=A */
    assert(tl[2] > 200u && tl[2] > tl[0] + 100u && tl[2] > tl[1] + 80u); /* Top-left is RED */
    assert(tr[0] > 200u && tr[0] > tr[2] + 100u && tr[0] > tr[1] + 80u); /* Top-right is BLUE */
    /* CCM neutral-gray invariance: mid gray (240,240,240) stays strictly R==G==B! */
    assert(abs((int)mid[0] - (int)mid[1]) <= 1 && abs((int)mid[2] - (int)mid[1]) <= 1);

    /* 2. Verify 270 deg CW + horizontal selfie mirror on RGGB (IMX596 front camera):
     *    Raw bottom-right (x=136..158, y=96..118) -> unmirrored 270 CW top-right -> mirrored TOP-LEFT! */
    memset(raw, 0, (size_t)stride * sh);
    for (uint16_t y = 0; y < sh; y += 2u) {
        for (uint16_t x = 0; x < sw; x += 2u) {
            uint16_t r = 220u, g = 220u, b = 220u;
            if (x >= 136u && y >= 96u) {
                r = 120u; g = 740u; b = 120u; /* raw bottom-right = GREEN */
            }
            /* RGGB: p00=R, p01=G, p10=G, p11=B */
            pack_raw10_quad(raw, stride, x, y, r, g, g, b);
        }
    }
    dgain = 0;
    (void)zizhan_cam_isp_raw10_to_bgra_ex(
        raw, sw, sh, stride, ZIZHAN_BAYER_RGGB, 270, 1, 0,
        64u, 256u, 256u, 256u, 1, &dgain, out_rear, 120u, 160u,
        NULL, NULL, NULL, NULL);
    assert(tl[1] > 200u && tl[1] > tl[0] + 80u && tl[1] > tl[2] + 80u); /* Mirrored top-left is GREEN */

    /* 3. Hot-pixel immunity + high-gain dark-frame noise coring + temporal IIR denoiser:
     *    Indoor mid-dark scene (raw=140) with isolated 1023 hot pixels must NOT crush luma,
     *    and dark-cap high-gain noise (64 +- 18, gain=3840) must core cleanly near black. */
    for (uint16_t y = 0; y < sh; y += 2u) {
        for (uint16_t x = 0; x < sw; x += 2u) {
            uint16_t v = 160u;
            if (x == 32u && y == 32u) { v = 1023u; } /* isolated saturated hot quad */
            pack_raw10_quad(raw, stride, x, y, v, v, v, v);
        }
    }
    dgain = 0;
    const uint16_t hot_luma = zizhan_cam_isp_raw10_to_bgra_ex(
        raw, sw, sh, stride, ZIZHAN_BAYER_GRBG, 90, 0, 0,
        64u, 256u, 256u, 1024u, 1, &dgain, out_rear, 120u, 160u,
        NULL, NULL, NULL, NULL);
    assert(hot_luma >= 120u); /* Previously single 1023 hot pixel crushed luma < 85! */

    /* High-gain dark cap (mean 64 +- 14 readout noise at 15x gain=3840): output mean luma <= 6 */
    for (uint16_t y = 0; y < sh; y += 2u) {
        for (uint16_t x = 0; x < sw; x += 2u) {
            const uint16_t n0 = (uint16_t)(54u + (((x * 13u + y * 7u) % 21u)));
            const uint16_t n1 = (uint16_t)(54u + (((x * 17u + y * 11u) % 21u)));
            pack_raw10_quad(raw, stride, x, y, n0, n1, n0, n1);
        }
    }
    uint16_t mr = 0, mg = 0, mb = 0, rq = 0, bq = 0;
    dgain = 0;
    const uint16_t dark_luma = zizhan_cam_isp_raw10_to_bgra_ex(
        raw, sw, sh, stride, ZIZHAN_BAYER_GRBG, 90, 0, 0,
        64u, 256u, 256u, 3840u, 1, &dgain, out_rear, 120u, 160u,
        NULL, &mr, &mg, &mb);
    zizhan_cam_awb_gains(mr, mg, mb, 64u, &rq, &bq);
    assert(rq == 256u && bq == 256u); /* Dark noise must NOT skew AWB away from neutral */
    assert(dark_luma <= 6u);

    /* Temporal denoiser preserves sharp high-contrast motion while smoothing small static noise */
    uint8_t *prev = (uint8_t *)calloc(1, 120u * 160u * 4u);
    assert(prev != NULL);
    int valid = 0;
    memset(out_rear, 100, 120u * 160u * 4u);
    zizhan_cam_temporal_denoise_bgra(out_rear, prev, 120u, 160u, 120u * 4u, 2048u, &valid);
    assert(valid == 1 && prev[0] == 100u);
    out_rear[0] = 112u; /* +12 static noise -> blended to ~103 */
    out_rear[4] = 240u; /* +140 motion edge -> preserved 100% at 240 */
    zizhan_cam_temporal_denoise_bgra(out_rear, prev, 120u, 160u, 120u * 4u, 2048u, &valid);
    assert(out_rear[0] == 103u);
    assert(out_rear[4] == 240u);

    /* Preview layer orientation mapping across folded (wori=1) and unfolded (wori=1..4),
     * plus exact 2x2 matrix composition proof against live SpringBoard saf transforms:
     *   wori=1: saf=[ 1, 0, 0, 1]  wori=2: saf=[-1, 0, 0,-1]
     *   wori=3: saf=[ 0, 1,-1, 0]  wori=4: saf=[ 0,-1, 1, 0]
     * For every unfolded wori in 1..4, saf(R(turns * pi/2) * v_img) must map:
     *   Image TOP (0, -1) -> (-1, 0)_fb (physical camera top)
     *   Image RIGHT (+1, 0) -> (0, -1)_fb (physical phone right / selfie user right) */
    assert(zizhan_cam_preview_quarter_turns_cw(1, 1) == 0);
    assert(zizhan_cam_preview_quarter_turns_cw(0, 4) == 0);
    assert(zizhan_cam_preview_quarter_turns_cw(0, 1) == 3);
    assert(zizhan_cam_preview_quarter_turns_cw(0, 3) == 2);
    assert(zizhan_cam_preview_quarter_turns_cw(0, 2) == 1);

    static const int kSaf[5][4] = {
        { 0,  0,  0,  0},
        { 1,  0,  0,  1}, /* wori=1 */
        {-1,  0,  0, -1}, /* wori=2 */
        { 0,  1, -1,  0}, /* wori=3 */
        { 0, -1,  1,  0}, /* wori=4 */
    };
    static const int kCos[4] = { 1,  0, -1,  0};
    static const int kSin[4] = { 0,  1,  0, -1};
    for (long wori = 1; wori <= 4; ++wori) {
        const int t = zizhan_cam_preview_quarter_turns_cw(0, wori) & 3;
        /* CoreGraphics row-vector rotation: (x', y') = (x*cos - y*sin, x*sin + y*cos) */
        const int top_wx = 0 * kCos[t] - (-1) * kSin[t];
        const int top_wy = 0 * kSin[t] + (-1) * kCos[t];
        const int top_fx = top_wx * kSaf[wori][0] + top_wy * kSaf[wori][2];
        const int top_fy = top_wx * kSaf[wori][1] + top_wy * kSaf[wori][3];
        assert(top_fx == -1 && top_fy == 0);

        const int rt_wx = 1 * kCos[t] - 0 * kSin[t];
        const int rt_wy = 1 * kSin[t] + 0 * kCos[t];
        const int rt_fx = rt_wx * kSaf[wori][0] + rt_wy * kSaf[wori][2];
        const int rt_fy = rt_wx * kSaf[wori][1] + rt_wy * kSaf[wori][3];
        assert(rt_fx == 0 && rt_fy == -1);
    }

    free(prev);
    free(out_rear);
    free(raw);
}

static void test_stride_guards_and_rotated_qr_bbox(void) {
    /* 1. Soft-ISP, sharpness & QR scanner must reject under-sized strides without OOB reads */
    uint8_t tiny_raw[200];
    uint8_t tiny_bgra[64 * 64 * 4];
    char qr_msg[128] = {0};
    uint16_t qr_box[4] = {0};
    memset(tiny_raw, 0x55, sizeof(tiny_raw));
    memset(tiny_bgra, 0xff, sizeof(tiny_bgra));

    assert(zizhan_cam_isp_raw10_to_bgra(tiny_raw, 64u, 64u, 16u, ZIZHAN_BAYER_GRBG, 0, 0,
                                        64u, 256u, 256u, tiny_bgra, 32u, 32u,
                                        NULL, NULL, NULL, NULL) == 0u);
    assert(zizhan_cam_raw10_sharpness(tiny_raw, 64u, 64u, 16u) == 0u);
    assert(zizhan_qr_scan_bgra(tiny_bgra, 64u, 64u, 32u, qr_msg, sizeof(qr_msg), qr_box) == 0);

    /* 2. Rotate a stamped QR frame by 90, 180 and 270 deg CW:
     *    scanner must decode AND report a full non-degenerate bounding box (>=120x120),
     *    never collapsing to 1x1 when TL sits to the right/bottom of BR! */
    const uint16_t side = 320u;
    uint8_t *orig = (uint8_t *)malloc((size_t)side * side * 4u);
    uint8_t *rot  = (uint8_t *)malloc((size_t)side * side * 4u);
    assert(orig && rot);
    memset(orig, 220, (size_t)side * side * 4u);
    zizhan_cam_stamp_test_qr(orig, side, side);

    for (int turns = 1; turns <= 3; ++turns) {
        for (uint32_t y = 0; y < side; ++y) {
            for (uint32_t x = 0; x < side; ++x) {
                uint32_t sx = x, sy = y;
                if (turns == 1) { /* 90 deg CW */
                    sx = y;
                    sy = side - 1u - x;
                } else if (turns == 2) { /* 180 deg */
                    sx = side - 1u - x;
                    sy = side - 1u - y;
                } else { /* 270 deg CW */
                    sx = side - 1u - y;
                    sy = x;
                }
                memcpy(rot + (y * side + x) * 4u, orig + (sy * side + sx) * 4u, 4u);
            }
        }
        memset(qr_msg, 0, sizeof(qr_msg));
        memset(qr_box, 0, sizeof(qr_box));
        assert(zizhan_qr_scan_bgra(rot, side, side, side * 4u, qr_msg, sizeof(qr_msg), qr_box) == 1);
        assert(strcmp(qr_msg, "https://unixnu.org/zizhan-qr-ok") == 0);
        assert(qr_box[2] >= 120u && qr_box[3] >= 120u);
        assert((uint32_t)qr_box[0] + qr_box[2] <= side);
        assert((uint32_t)qr_box[1] + qr_box[3] <= side);
    }
    free(rot);
    free(orig);
}

#ifdef ZIZHAN_AVCAP_OBJC_TEST
#include <mach-o/loader.h>
#include <stdbool.h>
static bool boot_option(const char *opt) {
    (void)opt;
    return false;
}
#include "../../../userland/zizhan-avcapture18.h"
#endif

static void test_ci_qr_norm_and_layer_transform_math(void) {
    /* 1. CoreImage bottom-left pixel rect -> top-left normalized [0..1] bounds:
     *    Image 960x720, QR at bottom-right in top-left coords (x=720..912, top_y=480..672)
     *    has CoreImage bottom-left y = 720 - 672 = 48, height = 192. */
    double norm[4] = {0.0, 0.0, 0.0, 0.0};
    assert(zizhan_cam_norm_qr_from_ci_bounds(720.0, 48.0, 192.0, 192.0, 960u, 720u, norm) == 1);
    assert(norm[0] > 0.749 && norm[0] < 0.751); /* 720 / 960 = 0.75 */
    assert(norm[1] > 0.666 && norm[1] < 0.667); /* 480 / 720 = 0.6667 */
    assert(norm[2] > 0.199 && norm[2] < 0.201); /* 192 / 960 = 0.20 */
    assert(norm[3] > 0.266 && norm[3] < 0.267); /* 192 / 720 = 0.2667 */

    /* Out-of-range CoreImage rect clamps cleanly to [0..1]; degenerate rects return 0 */
    assert(zizhan_cam_norm_qr_from_ci_bounds(-20.0, -10.0, 1000.0, 750.0, 960u, 720u, norm) == 1);
    assert(norm[0] == 0.0 && norm[1] == 0.0 && norm[2] == 1.0 && norm[3] == 1.0);
    assert(zizhan_cam_norm_qr_from_ci_bounds(10.0, 10.0, 0.0, 50.0, 960u, 720u, norm) == 0);
    assert(zizhan_cam_norm_qr_from_ci_bounds(10.0, 10.0, 50.0, 50.0, 0u, 720u, norm) == 0);

    /* 2. Preview layer coordinate mapping across ResizeAspect, ResizeAspectFill & Resize */
    const double n_center[4] = { 0.25, 0.25, 0.50, 0.50 };
    double mapped[4] = {0.0, 0.0, 0.0, 0.0};
    /* ResizeAspect (mode 1) of 960x720 (4:3) inside 480x480 square -> disp 480x360, off_y = +60 */
    assert(zizhan_cam_map_norm_rect_to_layer(n_center, 960.0, 720.0, 0.0, 0.0, 480.0, 480.0, 1, mapped) == 1);
    assert(mapped[0] > 119.9 && mapped[0] < 120.1); /* 0 + 0.25 * 480 = 120 */
    assert(mapped[1] > 149.9 && mapped[1] < 150.1); /* 60 + 0.25 * 360 = 150 */
    assert(mapped[2] > 239.9 && mapped[2] < 240.1); /* 0.50 * 480 = 240 */
    assert(mapped[3] > 179.9 && mapped[3] < 180.1); /* 0.50 * 360 = 180 */

    /* ResizeAspectFill (mode 0) of 960x720 inside 480x480 -> disp 640x480, off_x = -80 */
    assert(zizhan_cam_map_norm_rect_to_layer(n_center, 960.0, 720.0, 0.0, 0.0, 480.0, 480.0, 0, mapped) == 1);
    assert(mapped[0] > 79.9 && mapped[0] < 80.1);   /* -80 + 0.25 * 640 = 80 */
    assert(mapped[1] > 119.9 && mapped[1] < 120.1); /* 0 + 0.25 * 480 = 120 */
    assert(mapped[2] > 319.9 && mapped[2] < 320.1);

    /* Unsized layer (0x0) safely declines transform */
    assert(zizhan_cam_map_norm_rect_to_layer(n_center, 960.0, 720.0, 0.0, 0.0, 0.0, 0.0, 0, mapped) == 0);

    /* Phase 73: CoreImage CIDetectorTypeQRCode cadence & opt-out gate */
    assert(zizhan_cam_should_run_ci_qr(0u, 0) == 0);
    assert(zizhan_cam_should_run_ci_qr(1u, 0) == 1);
    assert(zizhan_cam_should_run_ci_qr(21u, 0) == 0);
    assert(zizhan_cam_should_run_ci_qr(60u, 0) == 0);
    assert(zizhan_cam_should_run_ci_qr(61u, 0) == 1);
    assert(zizhan_cam_should_run_ci_qr(1u, 1) == 0);
    assert(zizhan_cam_should_run_ci_qr(61u, 1) == 0);
}

#ifdef ZIZHAN_AVCAP_OBJC_TEST
static unsigned g_reentrant_out_deallocs;
static id g_reentrant_sess_weak;

static void reentrant_out_dealloc(id self, SEL _cmd) {
    ++g_reentrant_out_deallocs;
    id sess = objc_loadWeakRetained(&g_reentrant_sess_weak);
    /* Even if session is already deallocating (sess == nil), verify ctx->state_lock is NOT held
     * by calling session methods on any reachable session or checking associated weak box == nil! */
    assert(zcam_load_weak_assoc_retained(self, &kKeyPreviewSession) == nil);
    if (sess) {
        ((void(*)(id, SEL, id))objc_msgSend)(sess, sel_registerName("removeOutput:"), self);
        ((void(*)(id, SEL))objc_msgSend)(sess, sel_registerName("release"));
    }
    zcam_out_dealloc(self, _cmd);
}

OBJC_EXPORT void *objc_autoreleasePoolPush(void);
OBJC_EXPORT void objc_autoreleasePoolPop(void *pool);

static id make_exact_inst(Class cls) {
    id obj = class_createInstance(cls, 0);
    return obj ? ((id(*)(id, SEL))objc_msgSend)(obj, sel_registerName("init")) : nil;
}

static void test_objc_weak_lifecycle_and_reentrant_dealloc(void) {
    (void)zizhan_avcapture_image;
    zizhan_avcapture_policy();
    assert(avcap_policy_installed);

    Class nsoCls = objc_lookUpClass("NSObject");
    Class sessCls = objc_lookUpClass("AVCaptureSession");
    Class prevCls = objc_lookUpClass("AVCaptureVideoPreviewLayer");
    Class voutCls = objc_lookUpClass("AVCaptureVideoDataOutput");
    Class trCls = objc_lookUpClass("CATransaction");
    assert(nsoCls && sessCls && prevCls && voutCls);

    /* 1. ZizhanOutDelegate weak delegate zeroing & teardown */
    id outObj = make_exact_inst(voutCls);
    id delObj = ((id(*)(Class, SEL))objc_msgSend)(nsoCls, sel_registerName("new"));
    dispatch_queue_t q = dispatch_queue_create("com.zizhan.test.del", DISPATCH_QUEUE_SERIAL);
    zcam_out_del_update(outObj, &kKeyVoutState, delObj, q);
    ZizhanOutDelegate *vd = zcam_out_del(outObj, &kKeyVoutState, false);
    assert(vd != NULL);
    {
        id snapDel = nil;
        dispatch_queue_t snapQ = NULL;
        zcam_out_del_snapshot(vd, &snapDel, &snapQ);
        assert(snapDel == delObj && snapQ == q);
        ((void(*)(id, SEL))objc_msgSend)(snapDel, sel_registerName("release"));
        dispatch_release(snapQ);
    }
    /* Deallocate delegate WITHOUT calling setSampleBufferDelegate:nil -> weak slot MUST auto-zero! */
    ((void(*)(id, SEL))objc_msgSend)(delObj, sel_registerName("release"));
    {
        id snapDel = nil;
        dispatch_queue_t snapQ = NULL;
        zcam_out_del_snapshot(vd, &snapDel, &snapQ);
        assert(snapDel == nil);
        if (snapQ) {
            dispatch_release(snapQ);
        }
    }
    dispatch_release(q);
    ((void(*)(id, SEL))objc_msgSend)(outObj, sel_registerName("release"));

    /* 2. PreviewLayer weak slot array compaction + session switching + kKeyPreviewSession weak box */
    id sess1 = make_exact_inst(sessCls);
    id sess2 = make_exact_inst(sessCls);
    id layer1 = nil;
    id layer2 = nil;
    void *pool = objc_autoreleasePoolPush();
    layer1 = ((id(*)(Class, SEL))objc_msgSend)(prevCls, sel_registerName("alloc"));
    layer1 = ((id(*)(id, SEL, id))objc_msgSend)(layer1, sel_registerName("initWithSession:"), sess1);
    layer2 = ((id(*)(Class, SEL))objc_msgSend)(prevCls, sel_registerName("alloc"));
    layer2 = ((id(*)(id, SEL, id))objc_msgSend)(layer2, sel_registerName("initWithSession:"), sess1);
    assert(layer1 && layer2);

    ZizhanSessionCtx *ctx1 = zcam_get_sess_ctx(sess1, false);
    assert(ctx1 != NULL);
    assert(ctx1->preview_layer_used[0] == 1u && ctx1->preview_layer_used[1] == 1u);

    /* Release layer1 and flush implicit CATransaction + autorelease pool -> zcam_prev_dealloc detaches cleanly */
    ((void(*)(id, SEL))objc_msgSend)(layer1, sel_registerName("release"));
    if (trCls) {
        ((void(*)(Class, SEL))objc_msgSend)(trCls, sel_registerName("flush"));
    }
    objc_autoreleasePoolPop(pool);
    assert(ctx1->preview_layer_used[0] == 0u && ctx1->preview_layer_used[1] == 1u);

    /* Also verify direct weak-slot auto-zeroing + lazy compaction when an unhooked object dies */
    {
        id eph = ((id(*)(Class, SEL))objc_msgSend)(nsoCls, sel_registerName("new"));
        pthread_mutex_lock(&ctx1->state_lock);
        (void)objc_storeWeak(&ctx1->preview_layers[0], eph);
        ctx1->preview_layer_used[0] = 1u;
        pthread_mutex_unlock(&ctx1->state_lock);
        ((void(*)(id, SEL))objc_msgSend)(eph, sel_registerName("release"));
        assert(objc_loadWeakRetained(&ctx1->preview_layers[0]) == nil);
    }

    pool = objc_autoreleasePoolPush();
    /* Switch layer2 from sess1 -> sess2 (also compacts zeroed slot 0 on sess1!) and verify transform */
    ((void(*)(id, SEL, id))objc_msgSend)(layer2, sel_registerName("setSession:"), sess2);
    assert(ctx1->preview_layer_used[0] == 0u && ctx1->preview_layer_used[1] == 0u);
    {
        id gotSess = zcam_load_weak_assoc_retained(layer2, &kKeyPreviewSession);
        assert(gotSess == sess2);
        ((void(*)(id, SEL))objc_msgSend)(gotSess, sel_registerName("release"));
    }
    ((void(*)(id, SEL, CGRect))objc_msgSend)(layer2, sel_registerName("setFrame:"), CGRectMake(0.0, 0.0, 480.0, 360.0));
    if (gZizhanCamQrMetaCls) {
        id qr = ((id(*)(Class, SEL))objc_msgSend)(gZizhanCamQrMetaCls, sel_registerName("alloc"));
        qr = ((id(*)(id, SEL))gNsObjectInitImp)(qr, sel_registerName("init"));
        objc_setAssociatedObject(qr, &kKeyQrString, zizhan_nsstr("https://unixnu.org"), OBJC_ASSOCIATION_COPY_NONATOMIC);
        id rv = zcam_box_cgrect(CGRectMake(0.25, 0.25, 0.50, 0.50));
        objc_setAssociatedObject(qr, &kKeyQrBounds, rv, OBJC_ASSOCIATION_RETAIN_NONATOMIC);

        id xformed = zcam_prev_transform_meta(layer2, sel_registerName("transformedMetadataObjectForMetadataObject:"), qr);
        assert(xformed != nil && xformed != qr);
        CGRect origB = zcam_qr_bounds(qr, sel_registerName("bounds"));
        CGRect xfB = zcam_qr_bounds(xformed, sel_registerName("bounds"));
        assert(origB.size.width > 0.49 && origB.size.width < 0.51); /* original stays normalized! */
        assert(xfB.size.width > 239.9 && xfB.size.width < 240.1);  /* transformed in layer pts! */
        ((void(*)(id, SEL))objc_msgSend)(qr, sel_registerName("release"));
    }

    /* Release sess2 BEFORE layer2 -> layer2's kKeyPreviewSession weak box auto-zeroes to nil! */
    ((void(*)(id, SEL))objc_msgSend)(sess2, sel_registerName("release"));
    assert(zcam_load_weak_assoc_retained(layer2, &kKeyPreviewSession) == nil);
    ((void(*)(id, SEL))objc_msgSend)(layer2, sel_registerName("release"));
    if (trCls) {
        ((void(*)(Class, SEL))objc_msgSend)(trCls, sel_registerName("flush"));
    }
    objc_autoreleasePoolPop(pool);

    /* 3. Session dealloc with output deallocating outside ctx->state_lock (no deadlock) */
    Class reOutCls = objc_allocateClassPair(voutCls, "PongZizhanReentrantTestOut18", 0);
    assert(reOutCls != Nil);
    class_addMethod(reOutCls, sel_registerName("dealloc"), (IMP)reentrant_out_dealloc, "v@:");
    objc_registerClassPair(reOutCls);

    (void)objc_storeWeak(&g_reentrant_sess_weak, sess1);
    id reOut = make_exact_inst(reOutCls);
    ((void(*)(id, SEL, id))objc_msgSend)(sess1, sel_registerName("addOutput:"), reOut);
    /* Drop caller reference so sess1->outputs holds the SOLE strong reference to reOut! */
    ((void(*)(id, SEL))objc_msgSend)(reOut, sel_registerName("release"));
    assert(g_reentrant_out_deallocs == 0u);

    /* Releasing sess1 triggers zcam_sess_dealloc -> unlocks state_lock -> CFRelease(oldOutputs) -> reentrant_out_dealloc */
    ((void(*)(id, SEL))objc_msgSend)(sess1, sel_registerName("release"));
    assert(g_reentrant_out_deallocs == 1u);
    assert(objc_loadWeakRetained(&g_reentrant_sess_weak) == nil);
    objc_destroyWeak(&g_reentrant_sess_weak);

    /* DU-477: zcam_clamp_norm_rect clamps out-of-range, negative, oversized and NaN QR rects into [0,1]. */
    CGRect c1 = zcam_clamp_norm_rect(CGRectMake(-0.2, 0.8, 1.5, 0.5));
    assert(c1.origin.x == 0.0 && c1.origin.y == 0.8 && c1.size.width == 1.0 &&
           c1.size.height > 0.199 && c1.size.height < 0.201);
    double nan_v = 0.0 / 0.0;
    CGRect c2 = zcam_clamp_norm_rect(CGRectMake(nan_v, -1.0, -0.5, nan_v));
    assert(c2.origin.x == 0.0 && c2.origin.y == 0.0 && c2.size.width == 0.0 && c2.size.height == 0.0);

    /* Phase 80: Concurrent startRunning/stopRunning race test (verifies timer is never released while
     * suspended and never UAF'd across zcam_sess_start/zcam_sess_stop), plus q==NULL dealloc cleanup. */
    {
        id raceSess = make_exact_inst(sessCls);
        assert(raceSess != nil);
        ZizhanSessionCtx *rctx = zcam_get_sess_ctx(raceSess, true);
        assert(rctx != NULL);
        dispatch_group_t grp = dispatch_group_create();
        dispatch_queue_t gq = dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0);
        dispatch_group_async(grp, gq, ^{
            for (int it = 0; it < 40; ++it) {
                zcam_sess_start(raceSess, sel_registerName("startRunning"));
            }
        });
        dispatch_group_async(grp, gq, ^{
            for (int it = 0; it < 40; ++it) {
                zcam_sess_stop(raceSess, sel_registerName("stopRunning"));
            }
        });
        dispatch_group_wait(grp, DISPATCH_TIME_FOREVER);
        dispatch_release(grp);
        zcam_sess_stop(raceSess, sel_registerName("stopRunning"));
        ((void(*)(id, SEL))objc_msgSend)(raceSess, sel_registerName("release"));

        /* Verify zcam_sess_dealloc releases qr_detector & ci_context even when ctx->queue == NULL */
        id nullQSess = make_exact_inst(sessCls);
        ZizhanSessionCtx *nqCtx = zcam_get_sess_ctx(nullQSess, true);
        assert(nqCtx != NULL);
        id dummyCi = ((id(*)(Class, SEL))objc_msgSend)(nsoCls, sel_registerName("new"));
        id dummyQr = ((id(*)(Class, SEL))objc_msgSend)(nsoCls, sel_registerName("new"));
        id weakCi = nil, weakQr = nil;
        (void)objc_storeWeak(&weakCi, dummyCi);
        (void)objc_storeWeak(&weakQr, dummyQr);
        pthread_mutex_lock(&nqCtx->state_lock);
        dispatch_queue_t oldQ = nqCtx->queue;
        nqCtx->queue = NULL;
        nqCtx->ci_context = dummyCi;
        nqCtx->qr_detector = dummyQr;
        pthread_mutex_unlock(&nqCtx->state_lock);
        if (oldQ) {
            dispatch_release(oldQ);
        }
        ((void(*)(id, SEL))objc_msgSend)(nullQSess, sel_registerName("release"));
        assert(objc_loadWeakRetained(&weakCi) == nil);
        assert(objc_loadWeakRetained(&weakQr) == nil);
        objc_destroyWeak(&weakCi);
        objc_destroyWeak(&weakQr);
    }
}
#endif

static void test_du686_preview_inflight_limiter(void) {
    uint32_t inflight = 0u;
    assert(zizhan_cam_preview_inflight_try_acquire(NULL, 1u) == 0);
    assert(zizhan_cam_preview_inflight_try_acquire(&inflight, 0u) == 0);
    assert(zizhan_cam_preview_inflight_release(NULL) == 0u);
    assert(zizhan_cam_preview_inflight_release(&inflight) == 0u);

    /* Single preview layer cap (max=1): second frame drops cleanly until first finishes */
    assert(zizhan_cam_preview_inflight_try_acquire(&inflight, 1u) == 1);
    assert(inflight == 1u);
    assert(zizhan_cam_preview_inflight_try_acquire(&inflight, 1u) == 0);
    assert(inflight == 1u);
    assert(zizhan_cam_preview_inflight_release(&inflight) == 0u);
    assert(inflight == 0u);
    /* Extra release never underflows below 0 */
    assert(zizhan_cam_preview_inflight_release(&inflight) == 0u);
    assert(inflight == 0u);

    /* Dual preview layers cap (max=2) */
    assert(zizhan_cam_preview_inflight_try_acquire(&inflight, 2u) == 1);
    assert(zizhan_cam_preview_inflight_try_acquire(&inflight, 2u) == 1);
    assert(zizhan_cam_preview_inflight_try_acquire(&inflight, 2u) == 0);
    assert(zizhan_cam_preview_inflight_release(&inflight) == 1u);
    assert(zizhan_cam_preview_inflight_try_acquire(&inflight, 2u) == 1);
    assert(zizhan_cam_preview_inflight_release(&inflight) == 1u);
    assert(zizhan_cam_preview_inflight_release(&inflight) == 0u);
}

static void test_du719_qr_nan_inf_bounds(void) {
    const double nan_v = 0.0 / 0.0;
    const double inf_v = 1.0 / 0.0;
    double norm[4] = {0.2, 0.2, 0.4, 0.4};
    double rect[4] = {0.0, 0.0, 0.0, 0.0};
    assert(zizhan_cam_norm_qr_from_ci_bounds(nan_v, 10.0, 50.0, 50.0, 960u, 720u, norm) == 0);
    assert(zizhan_cam_norm_qr_from_ci_bounds(10.0, 10.0, inf_v, 50.0, 960u, 720u, norm) == 0);
    assert(zizhan_cam_norm_qr_from_ci_bounds(10.0, -inf_v, 50.0, 50.0, 960u, 720u, norm) == 0);
    const double bad_norm[4] = {0.1, nan_v, 0.3, 0.3};
    assert(zizhan_cam_map_norm_rect_to_layer(bad_norm, 960.0, 720.0, 0.0, 0.0, 1080.0, 958.0, 0, rect) == 0);
    assert(zizhan_cam_map_norm_rect_to_layer(norm, inf_v, 720.0, 0.0, 0.0, 1080.0, 958.0, 0, rect) == 0);
    assert(zizhan_cam_map_norm_rect_to_layer(norm, 960.0, 720.0, nan_v, 0.0, 1080.0, 958.0, 0, rect) == 0);
    assert(zizhan_cam_map_norm_rect_to_layer(norm, 960.0, 720.0, 0.0, 0.0, 1080.0, 958.0, 0, rect) == 1);
}

static void test_obs11_raw10_xl_header_and_shutter_consistency(void) {
    ZizhanCamFrameHeader hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic = ZIZHAN_CAM_MAGIC;
    hdr.version = ZIZHAN_CAM_VERSION;
    hdr.sensor_pos = 1u;
    hdr.seq = 42u;
    hdr.width = 2048u;
    hdr.height = 1536u;
    hdr.stride = 2560u; /* (2048/4)*5 = 2560; 2560*1536 = 3,932,160 <= 4 MiB RAW10_XL */
    hdr.flags = ZIZHAN_CAM_FLAG_RAW10 | ZIZHAN_CAM_FLAG_MAIN_IMX766;

    const size_t imx766_total = sizeof(ZizhanCamFrameHeader) + 3932160u;
    assert(zizhan_cam_validate_frame_header(&hdr, imx766_total, 1) == 1);
    assert(zizhan_cam_validate_frame_header(&hdr, imx766_total, 0) == 1);
    /* Wrong lens position rejected (prevents stale lens frame leaking into shutter) */
    assert(zizhan_cam_validate_frame_header(&hdr, imx766_total, 4) == 0);
    /* Truncated read rejected */
    assert(zizhan_cam_validate_frame_header(&hdr, imx766_total - 1u, 1) == 0);
    /* Non-4-aligned RAW10 width rejected */
    hdr.width = 2047u;
    assert(zizhan_cam_validate_frame_header(&hdr, imx766_total, 1) == 0);
    hdr.width = 2048u;
    /* Oversized stride (>65535 would truncate on CPU fallback uint16_t) rejected */
    hdr.stride = 65540u;
    assert(zizhan_cam_validate_frame_header(&hdr, (size_t)hdr.stride * hdr.height + 64u, 1) == 0);
    /* Overflowing RAW10_XL (>4 MiB) rejected */
    hdr.width = 2560u;
    hdr.height = 1920u;
    hdr.stride = 3200u; /* 6,144,000 > 4 MiB */
    assert(zizhan_cam_validate_frame_header(&hdr, 7000000u, 1) == 0);

    /* Valid 960x720 BGRA frame accepted; oversized BGRA (>2.64 MiB) rejected */
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic = ZIZHAN_CAM_MAGIC;
    hdr.version = ZIZHAN_CAM_VERSION;
    hdr.sensor_pos = 4u;
    hdr.seq = 7u;
    hdr.width = ZIZHAN_CAM_OUT_W;
    hdr.height = ZIZHAN_CAM_OUT_H;
    hdr.stride = ZIZHAN_CAM_OUT_STRIDE;
    assert(zizhan_cam_validate_frame_header(&hdr, ZIZHAN_CAM_TOTAL_BYTES, 4) == 1);
    hdr.width = 1920u;
    hdr.height = 1080u;
    hdr.stride = 1920u * 4u;
    assert(zizhan_cam_validate_frame_header(&hdr, (size_t)hdr.stride * hdr.height + 64u, 4) == 0);

    /* Shutter preview-cache consistency guard: same lens + fresh (<1.5s) accepted,
     * wrong lens / stale / backwards clock rejected */
    const uint64_t max_age = 1500000000ull;
    assert(zizhan_cam_photo_cache_is_fresh(1, 1, 10000000000ull, 10500000000ull, max_age) == 1);
    assert(zizhan_cam_photo_cache_is_fresh(1, 1, 10000000000ull, 11500000000ull, max_age) == 1);
    assert(zizhan_cam_photo_cache_is_fresh(1, 1, 10000000000ull, 11500000001ull, max_age) == 0);
    assert(zizhan_cam_photo_cache_is_fresh(1, 4, 10000000000ull, 10500000000ull, max_age) == 0);
    assert(zizhan_cam_photo_cache_is_fresh(2, 2, 10000000000ull, 9999999999ull, max_age) == 0);
    assert(zizhan_cam_photo_cache_is_fresh(0, 1, 10000000000ull, 10500000000ull, max_age) == 0);

    /* RAW10 negotiation fallback ladder: XL (2) -> legacy ON (1) -> CPU (0) */
    assert(zizhan_cam_raw10_negotiation_mode(1, 0, 0) == 2);
    assert(zizhan_cam_raw10_negotiation_mode(1, -1, 0) == 1);
    assert(zizhan_cam_raw10_negotiation_mode(1, -1, -1) == 0);
    assert(zizhan_cam_raw10_negotiation_mode(0, 0, 0) == 0);
}

static void test_phase57_photo_exif_and_video_tkhd_orientation(void) {
    /* 1. Exact EXIF Orientation 1..8 mapping across all 4 CW quarter-turns and mirror states */
    assert(zizhan_cam_exif_orientation_for_turns(0, 0) == 1);
    assert(zizhan_cam_exif_orientation_for_turns(1, 0) == 6);
    assert(zizhan_cam_exif_orientation_for_turns(2, 0) == 3);
    assert(zizhan_cam_exif_orientation_for_turns(3, 0) == 8);
    assert(zizhan_cam_exif_orientation_for_turns(0, 1) == 2);
    assert(zizhan_cam_exif_orientation_for_turns(1, 1) == 7);
    assert(zizhan_cam_exif_orientation_for_turns(2, 1) == 4);
    assert(zizhan_cam_exif_orientation_for_turns(3, 1) == 5);
    /* Wrap / negative turns normalize mod 4 */
    assert(zizhan_cam_exif_orientation_for_turns(-1, 0) == 8);
    assert(zizhan_cam_exif_orientation_for_turns(4, 0) == 1);
    assert(zizhan_cam_exif_orientation_for_turns(5, 1) == 7);

    /* 2. Exact EXIF -> UIImageOrientation mapping */
    assert(zizhan_cam_uiimage_orientation_for_exif(1) == 0l);
    assert(zizhan_cam_uiimage_orientation_for_exif(3) == 1l);
    assert(zizhan_cam_uiimage_orientation_for_exif(8) == 2l);
    assert(zizhan_cam_uiimage_orientation_for_exif(6) == 3l);
    assert(zizhan_cam_uiimage_orientation_for_exif(2) == 4l);
    assert(zizhan_cam_uiimage_orientation_for_exif(4) == 5l);
    assert(zizhan_cam_uiimage_orientation_for_exif(5) == 6l);
    assert(zizhan_cam_uiimage_orientation_for_exif(7) == 7l);
    assert(zizhan_cam_uiimage_orientation_for_exif(0) == 0l);
    assert(zizhan_cam_uiimage_orientation_for_exif(99) == 0l);

    /* 3. Unfolded inner OLED (lid=0): portrait (wori=1 -> 270CW -> EXIF 8), upside-down (wori=2 -> EXIF 6),
     *    landscape-left (wori=3 -> EXIF 3), landscape-right (wori=4 -> EXIF 1). */
    assert(zizhan_cam_photo_exif_orientation(0, 1, 1, 0) == 8);
    assert(zizhan_cam_photo_exif_orientation(0, 2, 1, 0) == 6);
    assert(zizhan_cam_photo_exif_orientation(0, 3, 1, 0) == 3);
    assert(zizhan_cam_photo_exif_orientation(0, 4, 1, 0) == 1);
    /* Folded outer cover (lid=1) always stays EXIF 1 (or 2 if front unmirror requested) */
    assert(zizhan_cam_photo_exif_orientation(1, 1, 1, 0) == 1);
    assert(zizhan_cam_photo_exif_orientation(1, 1, 2, 0) == 1);
    assert(zizhan_cam_photo_exif_orientation(1, 1, 2, 1) == 2);
    /* Front selfie (pos=2): WYSIWYG default keeps flip=0 (already mirrored by ISP); unmirror_front=1 flips */
    assert(zizhan_cam_photo_exif_orientation(0, 1, 2, 0) == 8);
    assert(zizhan_cam_photo_exif_orientation(0, 1, 2, 1) == 5);
    /* Rear cameras ignore unmirror_front */
    assert(zizhan_cam_photo_exif_orientation(0, 1, 1, 1) == 8);
    assert(zizhan_cam_photo_exif_orientation(0, 1, 4, 1) == 8);

    /* 4. Video tkhd rotation & mirror spec matches photo EXIF without double-mirroring front camera */
    int deg = -1, mir = -1;
    zizhan_cam_video_tkhd_spec(0, 1, 1, 0, &deg, &mir);
    assert(deg == 270 && mir == 0);
    zizhan_cam_video_tkhd_spec(0, 1, 2, 0, &deg, &mir);
    assert(deg == 270 && mir == 0);
    zizhan_cam_video_tkhd_spec(0, 1, 2, 1, &deg, &mir);
    assert(deg == 270 && mir == 1);
    zizhan_cam_video_tkhd_spec(1, 1, 2, 0, &deg, &mir);
    assert(deg == 0 && mir == 0);

    /* 5. Explicit temporal smoother reset clears prior-lens AWB/dgain even when both logical lenses
     *    share the same fallback physical sensor (e.g. 1x fallback OV13B10 <-> 0.6x OV13B10, hw_pos=4). */
    ZizhanCamMetalSmoothState sm;
    memset(&sm, 0, sizeof(sm));
    uint16_t outR = 0u, outB = 0u;
    float awbR = 0.0f, awbB = 0.0f, dg = 0.0f;
    uint32_t outGain = 0u;
    assert(zizhan_cam_metal_isp_smooth_step(&sm, 4u, 10u, 80u, 640u, 320u, 4.0f, 1024u,
                                            &outR, &outB, &awbR, &awbB, &dg, &outGain) == 1);
    assert(outR == 640u && outB == 320u);
    /* Without reset, consecutive seq on same hw_pos=4 would slew slowly; after explicit lens-switch
     * reset it must re-anchor immediately to the new lens's daylight gains. */
    zizhan_cam_metal_isp_smooth_reset(&sm);
    assert(sm.initialized == 0u);
    assert(zizhan_cam_metal_isp_smooth_step(&sm, 4u, 11u, 120u, 384u, 512u, 1.25f, 256u,
                                            &outR, &outB, &awbR, &awbB, &dg, &outGain) == 1);
    assert(outR == 384u && outB == 512u && outGain == 256u);
    assert(dg > 1.24f && dg < 1.26f);
}

int main(void) {
    assert(sizeof(ZizhanCamFrameHeader) == 64u);
    test_ae_closed_loop();
    test_awb_and_isp_bgra();
    test_cam04_orientation_bayer_hotpixel_and_denoise();
    test_stride_guards_and_rotated_qr_bbox();
    test_ci_qr_norm_and_layer_transform_math();
    test_du686_preview_inflight_limiter();
    test_du719_qr_nan_inf_bounds();
    test_obs11_raw10_xl_header_and_shutter_consistency();
    test_phase57_photo_exif_and_video_tkhd_orientation();
#ifdef ZIZHAN_AVCAP_OBJC_TEST
    test_objc_weak_lifecycle_and_reentrant_dealloc();
#endif
    puts("PASS avcapture18");
    return 0;
}
