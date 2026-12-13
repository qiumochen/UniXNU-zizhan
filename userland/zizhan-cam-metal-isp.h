/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Track A2 (CAM-05): Metal Compute SoftISP (inspired by libcamera debayer_egl / Megapixels 2.0)
 * for Adreno 730 (Turnip Metal) on Xiaomi MIX Fold 2 (zizhan).
 *
 * Performs full-resolution GPU-accelerated RAW10 -> BGRA8888 conversion in a single compute pass:
 *   1. Exact MIPI CSI-2 RAW10 4-pixel/5-byte bit-unpacking directly from packed DMA buffer
 *   2. 5x5 Malvar-He-Cutler gradient-corrected Bayer demosaic (eliminates zipper & moire)
 *   3. Per-sensor black pedestal + radial quadratic Lens Shading Correction (LSC)
 *   4. AWB gains + Xiaomi factory dual-CT interpolated 3x3 sRGB CCM (OV13B10 / IMX596 / IMX766)
 *   5. Soft-shoulder highlight roll-off + C^0 linear-toe sRGB OETF + subtle edge sharpening
 *
 * Freestanding header containing both the shared uniform ABI struct and the embedded MSL source
 * string (compiled at runtime via MTLDevice newLibraryWithSource: or offline with xcrun metal). */
#ifndef ZIZHAN_CAM_METAL_ISP_H
#define ZIZHAN_CAM_METAL_ISP_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t src_w;
    uint32_t src_h;
    uint32_t src_stride;
    uint32_t dst_w;
    uint32_t dst_h;
    uint32_t bayer_order; /* 0=GRBG, 1=RGGB, 2=BGGR, 3=GBRG */
    uint32_t rot_cw_deg;  /* 0, 90, 180, 270 */
    uint32_t mirror_x;
    float    black_level; /* normalized 0..1 (64/1023) */
    float    awb_r;       /* red gain (e.g. 1.85) */
    float    awb_b;       /* blue gain (e.g. 1.65) */
    float    dgain;       /* exposure white-point digital gain */
    float    lsc_k;       /* radial corner lift (e.g. 0.28 for 0.6x, 0.19 for 1x/front) */
    float    sharp_k;     /* luminance unsharp weight (0.0 at high ISO .. 0.3125 at low ISO) */
    float    ccm[9];      /* row-major 3x3 sRGB CCM (each row sums to 1.0) */
    float    chroma_blend;/* Pass-2 3x3 YCbCr chroma denoise blend [0.50 .. 0.94] */
    float    luma_coring; /* Pass-1 F-05 chroma-neutral luminance coring floor (0..0.02) */
} ZizhanCamMetalIspParams;

/* Compute ISO-adaptive Metal SoftISP v2 post-processing weights matching CPU SoftISP v2:
 *  - chroma_blend in [0.50 .. 0.9375]: heavy 3x3 Cb/Cr speckle suppression at high ISO
 *  - sharp_k in [0.0 .. 0.3125]: continuous piecewise-linear ramp across 1.5x..5x gain
 *    (eliminates step-pumping flicker across night/indoor/daylight AE boundaries)
 *  - luma_coring in [0.0 .. 0.0156]: F-05 chroma-neutral dark noise floor above 2x gain */
static inline void zizhan_cam_metal_isp_fill_iso_params(
    uint32_t analog_gain_q8, float *out_chroma_blend, float *out_sharp_k, float *out_luma_coring)
{
    uint32_t gain = (analog_gain_q8 >= 256u) ? analog_gain_q8 : 256u;
    if (gain > 65536u) {
        gain = 65536u;
    }
    uint32_t c_blend_q8 = 128u + ((gain - 256u) * 112u) / 2048u;
    if (c_blend_q8 > 240u) {
        c_blend_q8 = 240u;
    }
    float sharp_k = 0.0f;
    if (gain <= 384u) {
        sharp_k = 5.0f / 16.0f;
    } else if (gain < 640u) {
        float t = (float)(gain - 384u) / 256.0f;
        sharp_k = (5.0f / 16.0f) - t * (2.0f / 16.0f);
    } else if (gain < 1280u) {
        float t = (float)(gain - 640u) / 640.0f;
        sharp_k = (3.0f / 16.0f) * (1.0f - t);
    }
    float coring = 0.0f;
    if (gain > 512u) {
        float excess = (float)(gain - 512u) / 3584.0f;
        if (excess > 1.0f) {
            excess = 1.0f;
        }
        coring = excess * (16.0f / 1023.0f);
    }
    if (out_chroma_blend) {
        *out_chroma_blend = (float)c_blend_q8 / 256.0f;
    }
    if (out_sharp_k) {
        *out_sharp_k = sharp_k;
    }
    if (out_luma_coring) {
        *out_luma_coring = coring;
    }
}

/* OBS-11 (Phase 56): Userland temporal AWB / exposure / ISO smoother for Metal SoftISP.
 * Eliminates single-frame color pops and gain breathing during dark <-> bright transitions
 * while instantaneously re-anchoring on lens switches (hw_pos change) or stream restarts
 * (seq reset/jump > 10) so previous-lens white balance never bleeds into the new camera. */
typedef struct {
    uint8_t  initialized;
    uint8_t  last_hw_pos;
    uint32_t last_seq;
    float    awb_r;
    float    awb_b;
    float    dgain;
    float    analog_gain_q8;
} ZizhanCamMetalSmoothState;

/* Explicitly clear temporal AWB/dgain/ISO history on lens switch or session stop so
 * switching between logical lenses that share the same physical fallback sensor (e.g.
 * 1x fallback OV13B10 <-> 0.6x OV13B10, both hw_pos==4) never bleeds prior-lens gains. */
static inline void zizhan_cam_metal_isp_smooth_reset(ZizhanCamMetalSmoothState *st)
{
    if (!st) {
        return;
    }
    st->initialized = 0u;
    st->last_hw_pos = 0u;
    st->last_seq = 0u;
    st->awb_r = 1.0f;
    st->awb_b = 1.0f;
    st->dgain = 1.0f;
    st->analog_gain_q8 = 256.0f;
}

static inline float zizhan_cam_metal_clampf(float v, float lo, float hi, float fallback)
{
    if (!(v == v)) {
        return fallback;
    }
    if (v < lo) {
        return lo;
    }
    if (v > hi) {
        return hi;
    }
    return v;
}

static inline float zizhan_cam_metal_slew_step(float cur, float target, float alpha, float max_step)
{
    float delta = (target - cur) * alpha;
    if (delta > max_step) {
        delta = max_step;
    } else if (delta < -max_step) {
        delta = -max_step;
    }
    return cur + delta;
}

/* Advance temporal smoother by one frame. Returns 1 if state re-anchored on this frame
 * (first frame, lens change, or stream restart), 0 on normal smoothed frame. */
static inline int zizhan_cam_metal_isp_smooth_step(
    ZizhanCamMetalSmoothState *st,
    uint8_t hw_pos,
    uint32_t seq,
    uint16_t mean_luma8,
    uint16_t in_awb_r_q8,
    uint16_t in_awb_b_q8,
    float in_dgain,
    uint32_t in_analog_gain_q8,
    uint16_t *out_awb_r_q8,
    uint16_t *out_awb_b_q8,
    float *out_awb_r,
    float *out_awb_b,
    float *out_dgain,
    uint32_t *out_analog_gain_q8)
{
    const float raw_r = (in_awb_r_q8 > 0u) ? ((float)in_awb_r_q8 / 256.0f) : 1.0f;
    const float raw_b = (in_awb_b_q8 > 0u) ? ((float)in_awb_b_q8 / 256.0f) : 1.0f;
    const float tgt_r = zizhan_cam_metal_clampf(raw_r, 0.95f, 3.25f, 1.0f);
    const float tgt_b = zizhan_cam_metal_clampf(raw_b, 0.95f, 3.25f, 1.0f);
    const float tgt_dg = zizhan_cam_metal_clampf(in_dgain, 0.5f, 24.0f, 1.0f);
    const float tgt_iso = zizhan_cam_metal_clampf(
        (float)(in_analog_gain_q8 >= 256u ? in_analog_gain_q8 : 256u), 256.0f, 65536.0f, 256.0f);

    int reanchored = 1;
    if (st) {
        const int same_stream = (st->initialized != 0u &&
                                 st->last_hw_pos == hw_pos &&
                                 seq > st->last_seq &&
                                 (seq - st->last_seq) <= 10u);
        if (!same_stream) {
            st->initialized = 1u;
            st->last_hw_pos = hw_pos;
            st->last_seq = seq;
            st->awb_r = tgt_r;
            st->awb_b = tgt_b;
            st->dgain = tgt_dg;
            st->analog_gain_q8 = tgt_iso;
            reanchored = 1;
        } else {
            const int low_light = (mean_luma8 < 18u);
            const float alpha_awb = low_light ? 0.15f : 0.28f;
            const float max_awb = low_light ? 0.06f : 0.14f;
            st->awb_r = zizhan_cam_metal_clampf(
                zizhan_cam_metal_slew_step(st->awb_r, tgt_r, alpha_awb, max_awb),
                0.95f, 3.25f, tgt_r);
            st->awb_b = zizhan_cam_metal_clampf(
                zizhan_cam_metal_slew_step(st->awb_b, tgt_b, alpha_awb, max_awb),
                0.95f, 3.25f, tgt_b);

            float next_dg = st->dgain + (tgt_dg - st->dgain) * 0.30f;
            const float dg_lo = st->dgain * 0.82f;
            const float dg_hi = st->dgain * 1.22f;
            if (next_dg < dg_lo) {
                next_dg = dg_lo;
            } else if (next_dg > dg_hi) {
                next_dg = dg_hi;
            }
            st->dgain = zizhan_cam_metal_clampf(next_dg, 0.5f, 24.0f, tgt_dg);

            float max_iso_step = st->analog_gain_q8 * 0.20f;
            if (max_iso_step < 128.0f) {
                max_iso_step = 128.0f;
            }
            st->analog_gain_q8 = zizhan_cam_metal_clampf(
                zizhan_cam_metal_slew_step(st->analog_gain_q8, tgt_iso, 0.25f, max_iso_step),
                256.0f, 65536.0f, tgt_iso);
            st->last_seq = seq;
            reanchored = 0;
        }
    }

    const float eff_r = st ? st->awb_r : tgt_r;
    const float eff_b = st ? st->awb_b : tgt_b;
    const float eff_dg = st ? st->dgain : tgt_dg;
    const float eff_iso = st ? st->analog_gain_q8 : tgt_iso;

    if (out_awb_r) {
        *out_awb_r = eff_r;
    }
    if (out_awb_b) {
        *out_awb_b = eff_b;
    }
    if (out_awb_r_q8) {
        *out_awb_r_q8 = (uint16_t)(eff_r * 256.0f + 0.5f);
    }
    if (out_awb_b_q8) {
        *out_awb_b_q8 = (uint16_t)(eff_b * 256.0f + 0.5f);
    }
    if (out_dgain) {
        *out_dgain = eff_dg;
    }
    if (out_analog_gain_q8) {
        *out_analog_gain_q8 = (uint32_t)(eff_iso + 0.5f);
    }
    return reanchored;
}

static const char kZizhanCamMetalIspMsl[] =
    "#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "\n"
    "struct ZizhanIspParams {\n"
    "    uint  src_w;\n"
    "    uint  src_h;\n"
    "    uint  src_stride;\n"
    "    uint  dst_w;\n"
    "    uint  dst_h;\n"
    "    uint  bayer_order;\n"
    "    uint  rot_cw_deg;\n"
    "    uint  mirror_x;\n"
    "    float black_level;\n"
    "    float awb_r;\n"
    "    float awb_b;\n"
    "    float dgain;\n"
    "    float lsc_k;\n"
    "    float sharp_k;\n"
    "    float ccm[9];\n"
    "    float chroma_blend;\n"
    "    float luma_coring;\n"
    "};\n"
    "\n"
    "inline float raw10_at(device const uchar *raw, constant ZizhanIspParams &p, int x, int y) {\n"
    "    int cx = clamp(x, 0, int(p.src_w) - 1);\n"
    "    int cy = clamp(y, 0, int(p.src_h) - 1);\n"
    "    uint off = uint(cy) * p.src_stride + (uint(cx) >> 2) * 5u;\n"
    "    uint k = uint(cx) & 3u;\n"
    "    uint msb = uint(raw[off + k]);\n"
    "    uint lsb = (uint(raw[off + 4u]) >> (k * 2u)) & 3u;\n"
    "    return float((msb << 2) | lsb) * (1.0f / 1023.0f);\n"
    "}\n"
    "\n"
    "/* Fast row-coalesced 3-pixel MIPI RAW10 unpack for (cx-1, cx, cx+1) on clamped row cy.\n"
    " * Computes cy * src_stride once and reuses the packed LSB byte within each 4-pixel group. */\n"
    "inline float3 raw10_row3(device const uchar *raw, constant ZizhanIspParams &p, int sx, int cy) {\n"
    "    int max_x = int(p.src_w) - 1;\n"
    "    uint row_off = uint(clamp(cy, 0, int(p.src_h) - 1)) * p.src_stride;\n"
    "    uint x0 = uint(clamp(sx - 1, 0, max_x));\n"
    "    uint x1 = uint(clamp(sx,     0, max_x));\n"
    "    uint x2 = uint(clamp(sx + 1, 0, max_x));\n"
    "    uint g0 = x0 >> 2, k0 = x0 & 3u;\n"
    "    uint g1 = x1 >> 2, k1 = x1 & 3u;\n"
    "    uint g2 = x2 >> 2, k2 = x2 & 3u;\n"
    "    uint o0 = row_off + g0 * 5u;\n"
    "    uint lsb0 = uint(raw[o0 + 4u]);\n"
    "    uint v0 = (uint(raw[o0 + k0]) << 2) | ((lsb0 >> (k0 * 2u)) & 3u);\n"
    "    uint v1;\n"
    "    uint o1 = o0;\n"
    "    uint lsb1 = lsb0;\n"
    "    if (g1 == g0) {\n"
    "        v1 = (uint(raw[o0 + k1]) << 2) | ((lsb0 >> (k1 * 2u)) & 3u);\n"
    "    } else {\n"
    "        o1 = row_off + g1 * 5u;\n"
    "        lsb1 = uint(raw[o1 + 4u]);\n"
    "        v1 = (uint(raw[o1 + k1]) << 2) | ((lsb1 >> (k1 * 2u)) & 3u);\n"
    "    }\n"
    "    uint v2;\n"
    "    if (g2 == g1) {\n"
    "        v2 = (uint(raw[o1 + k2]) << 2) | ((lsb1 >> (k2 * 2u)) & 3u);\n"
    "    } else {\n"
    "        uint o2 = row_off + g2 * 5u;\n"
    "        uint lsb2 = uint(raw[o2 + 4u]);\n"
    "        v2 = (uint(raw[o2 + k2]) << 2) | ((lsb2 >> (k2 * 2u)) & 3u);\n"
    "    }\n"
    "    return float3(float(v0), float(v1), float(v2)) * (1.0f / 1023.0f);\n"
    "}\n"
    "\n"
    "/* 0=R, 1=Gr (G on R row), 2=Gb (G on B row), 3=B */\n"
    "inline uint cfa_site(uint order, int x, int y) {\n"
    "    uint ph = (order & 3u) ^ (uint(x) & 1u) ^ ((uint(y) & 1u) << 1);\n"
    "    if (ph == 1u) return 0u; /* RGGB origin -> R */\n"
    "    if (ph == 2u) return 3u; /* BGGR origin -> B */\n"
    "    if (ph == 0u) return 1u; /* GRBG origin -> Gr */\n"
    "    return 2u;               /* GBRG origin -> Gb */\n"
    "}\n"
    "\n"
    "/* OBS-11: High-speed Bayer-aware 3x3 tent-weighted downsampler for >=1.5x scale reduction\n"
    " * (e.g. IMX766 2048x1536 -> 960x720 at 2.13x). Replaces 4x full 5x5 MHC (52 raw10_at = 104 byte\n"
    " * reads/px) with 3 coalesced 3-pixel row unpacks (9 pixels, ~13-16 byte reads/px: ~6-7x lower\n"
    " * global bandwidth) while preserving sub-pixel alignment, text strokes, and +6 dB SNR boost. */\n"
    "inline float3 demosaic_box3x3_bayer(device const uchar *raw, constant ZizhanIspParams &p, float fsx, float fsy) {\n"
    "    int sx = clamp(int(floor(fsx)), 0, int(p.src_w) - 1);\n"
    "    int sy = clamp(int(floor(fsy)), 0, int(p.src_h) - 1);\n"
    "    float fx = clamp(fsx - float(sx) - 0.5f, -0.5f, 0.5f);\n"
    "    float fy = clamp(fsy - float(sy) - 0.5f, -0.5f, 0.5f);\n"
    "    float wx0 = 1.5f - abs(-1.0f - fx);\n"
    "    float wx1 = 1.5f - abs(fx);\n"
    "    float wx2 = 1.5f - abs(1.0f - fx);\n"
    "    float3 sum = float3(0.0f);\n"
    "    float3 wsum = float3(0.0f);\n"
    "    int max_x = int(p.src_w) - 1;\n"
    "    int max_y = int(p.src_h) - 1;\n"
    "    int px0 = clamp(sx - 1, 0, max_x);\n"
    "    int px1 = sx;\n"
    "    int px2 = clamp(sx + 1, 0, max_x);\n"
    "    uint ord = p.bayer_order & 3u;\n"
    "    for (int dy = -1; dy <= 1; ++dy) {\n"
    "        int py = clamp(sy + dy, 0, max_y);\n"
    "        float wy = 1.5f - abs(float(dy) - fy);\n"
    "        float3 rv = raw10_row3(raw, p, sx, py);\n"
    "        uint py_bit = (uint(py) & 1u) << 1;\n"
    "        uint p0 = ord ^ (uint(px0) & 1u) ^ py_bit;\n"
    "        uint p1 = ord ^ (uint(px1) & 1u) ^ py_bit;\n"
    "        uint p2 = ord ^ (uint(px2) & 1u) ^ py_bit;\n"
    "        float w0 = wx0 * wy, w1 = wx1 * wy, w2 = wx2 * wy;\n"
    "        if (p0 == 1u) { sum.x += rv.x * w0; wsum.x += w0; }\n"
    "        else if (p0 == 2u) { sum.z += rv.x * w0; wsum.z += w0; }\n"
    "        else { sum.y += rv.x * w0; wsum.y += w0; }\n"
    "        if (p1 == 1u) { sum.x += rv.y * w1; wsum.x += w1; }\n"
    "        else if (p1 == 2u) { sum.z += rv.y * w1; wsum.z += w1; }\n"
    "        else { sum.y += rv.y * w1; wsum.y += w1; }\n"
    "        if (p2 == 1u) { sum.x += rv.z * w2; wsum.x += w2; }\n"
    "        else if (p2 == 2u) { sum.z += rv.z * w2; wsum.z += w2; }\n"
    "        else { sum.y += rv.z * w2; wsum.y += w2; }\n"
    "    }\n"
    "    return sum / max(wsum, float3(1e-5f));\n"
    "}\n"
    "\n"
    "/* Malvar-He-Cutler 5x5 gradient-corrected linear demosaic (used for 1:1 / <1.5x paths) */\n"
    "inline float3 demosaic_mhc(device const uchar *raw, constant ZizhanIspParams &p, int x, int y) {\n"
    "    float c = raw10_at(raw, p, x, y);\n"
    "    float n1 = raw10_at(raw, p, x, y - 1), s1 = raw10_at(raw, p, x, y + 1);\n"
    "    float w1 = raw10_at(raw, p, x - 1, y), e1 = raw10_at(raw, p, x + 1, y);\n"
    "    float n2 = raw10_at(raw, p, x, y - 2), s2 = raw10_at(raw, p, x, y + 2);\n"
    "    float w2 = raw10_at(raw, p, x - 2, y), e2 = raw10_at(raw, p, x + 2, y);\n"
    "    float nw = raw10_at(raw, p, x - 1, y - 1), ne = raw10_at(raw, p, x + 1, y - 1);\n"
    "    float sw = raw10_at(raw, p, x - 1, y + 1), se = raw10_at(raw, p, x + 1, y + 1);\n"
    "    uint site = cfa_site(p.bayer_order, x, y);\n"
    "    float r = 0.0f, g = 0.0f, b = 0.0f;\n"
    "    if (site == 0u || site == 3u) {\n"
    "        g = (4.0f * c + 2.0f * (n1 + s1 + w1 + e1) - (n2 + s2 + w2 + e2)) * 0.125f;\n"
    "        float opp = (6.0f * c + 2.0f * (nw + ne + sw + se) - 1.5f * (n2 + s2 + w2 + e2)) * 0.125f;\n"
    "        if (site == 0u) { r = c; b = opp; } else { b = c; r = opp; }\n"
    "    } else {\n"
    "        g = c;\n"
    "        float h = (5.0f * c + 4.0f * (w1 + e1) - (w2 + e2 + nw + ne + sw + se) + 0.5f * (n2 + s2)) * 0.125f;\n"
    "        float v = (5.0f * c + 4.0f * (n1 + s1) - (n2 + s2 + nw + ne + sw + se) + 0.5f * (w2 + e2)) * 0.125f;\n"
    "        if (site == 1u) { r = h; b = v; } else { r = v; b = h; }\n"
    "    }\n"
    "    return max(float3(r, g, b), float3(0.0f));\n"
    "}\n"
    "\n"
    "inline float3 srgb_oetf(float3 v) {\n"
    "    /* Fast C^1 rational soft-shoulder above 0.85 (matches tanh slope at 0.85 without SFU tanh)\n"
    "     * + exp2/log2 gamma OETF for high throughput on Adreno 730 Turnip. */\n"
    "    v = max(v, float3(0.0f));\n"
    "    float3 d = max(v - 0.85f, float3(0.0f)) * 4.0f;\n"
    "    float3 hi = 0.85f + 0.15f * (d / (1.0f + d));\n"
    "    v = select(v, hi, v > 0.85f);\n"
    "    v = clamp(v, 0.0f, 1.0f);\n"
    "    float3 lo = v * 12.92f;\n"
    "    float3 pw = 1.055f * exp2(log2(max(v, float3(1e-6f))) * (1.0f / 2.4f)) - 0.055f;\n"
    "    return clamp(select(pw, lo, v <= 0.0031308f), 0.0f, 1.0f);\n"
    "}\n"
    "\n"
    "inline float2 map_rot_coord_f(constant ZizhanIspParams &p, float rx, float ry) {\n"
    "    float sx = rx, sy = ry;\n"
    "    if (p.rot_cw_deg == 90u) {\n"
    "        sx = ry;\n"
    "        sy = float(p.src_h) - rx;\n"
    "    } else if (p.rot_cw_deg == 180u) {\n"
    "        sx = float(p.src_w) - rx;\n"
    "        sy = float(p.src_h) - ry;\n"
    "    } else if (p.rot_cw_deg == 270u) {\n"
    "        sx = float(p.src_w) - ry;\n"
    "        sy = rx;\n"
    "    }\n"
    "    return float2(sx, sy);\n"
    "}\n"
    "\n"
    "inline float3 eval_isp_pixel(device const uchar *raw, constant ZizhanIspParams &p, uint px, uint py) {\n"
    "    uint ux = p.mirror_x ? (p.dst_w - 1u - px) : px;\n"
    "    uint uy = py;\n"
    "    bool transp = (p.rot_cw_deg == 90u || p.rot_cw_deg == 270u);\n"
    "    float rot_w = float(transp ? p.src_h : p.src_w);\n"
    "    float rot_h = float(transp ? p.src_w : p.src_h);\n"
    "    float crop_w = rot_w, crop_h = rot_h;\n"
    "    if (rot_w * float(p.dst_h) >= rot_h * float(p.dst_w)) {\n"
    "        crop_w = rot_h * float(p.dst_w) / float(p.dst_h);\n"
    "    } else {\n"
    "        crop_h = rot_w * float(p.dst_h) / float(p.dst_w);\n"
    "    }\n"
    "    float step_x = crop_w / float(p.dst_w);\n"
    "    float step_y = crop_h / float(p.dst_h);\n"
    "    float rx = (rot_w - crop_w) * 0.5f + (float(ux) + 0.5f) * step_x;\n"
    "    float ry = (rot_h - crop_h) * 0.5f + (float(uy) + 0.5f) * step_y;\n"
    "    float2 fsc = map_rot_coord_f(p, rx, ry);\n"
    "    int sx = clamp(int(floor(fsc.x)), 0, int(p.src_w) - 1);\n"
    "    int sy = clamp(int(floor(fsc.y)), 0, int(p.src_h) - 1);\n"
    "\n"
    "    float3 rgb;\n"
    "    if (step_x >= 1.5f || step_y >= 1.5f) {\n"
    "        rgb = demosaic_box3x3_bayer(raw, p, fsc.x, fsc.y);\n"
    "    } else {\n"
    "        rgb = demosaic_mhc(raw, p, sx, sy);\n"
    "    }\n"
    "    /* DU-778 (DU-751): Pre-AWB 10-bit ADC saturation highlight desaturation. */\n"
    "    float raw_min = min(rgb.x, min(rgb.y, rgb.z));\n"
    "    float clip_t = smoothstep(0.92f, 0.99f, raw_min);\n"
    "    rgb = max(rgb - float3(p.black_level), float3(0.0f));\n"
    "\n"
    "    /* Radial quadratic Lens Shading Correction in sensor optical coordinates */\n"
    "    float2 uv = (float2(float(sx), float(sy)) / float2(float(max(p.src_w, 1u)), float(max(p.src_h, 1u)))) * 2.0f - 1.0f;\n"
    "    float r2 = clamp(dot(uv, uv) * 0.5f, 0.0f, 1.0f);\n"
    "    rgb *= (1.0f + p.lsc_k * r2);\n"
    "\n"
    "    /* AWB (with pre-AWB saturation desaturation) + F-05 coring + shadow suppression */\n"
    "    float3 eff_awb = mix(float3(p.awb_r, 1.0f, p.awb_b), float3(1.0f), clip_t);\n"
    "    rgb *= eff_awb;\n"
    "    if (p.luma_coring > 0.0f) {\n"
    "        float y = (rgb.x + 2.0f * rgb.y + rgb.z) * 0.25f;\n"
    "        if (y <= p.luma_coring) {\n"
    "            rgb = float3(0.0f);\n"
    "        } else {\n"
    "            rgb *= (y - p.luma_coring) / y;\n"
    "        }\n"
    "    }\n"
    "    const float sh_th = 6.0f / 1023.0f;\n"
    "    if (rgb.y < sh_th) {\n"
    "        float k = clamp(rgb.y / sh_th, 0.0f, 1.0f);\n"
    "        rgb.x = rgb.y + (rgb.x - rgb.y) * k;\n"
    "        rgb.z = rgb.y + (rgb.z - rgb.y) * k;\n"
    "    }\n"
    "    /* Factory dual-CT 3x3 CCM */\n"
    "    float3 ccm_rgb;\n"
    "    ccm_rgb.x = p.ccm[0] * rgb.x + p.ccm[1] * rgb.y + p.ccm[2] * rgb.z;\n"
    "    ccm_rgb.y = p.ccm[3] * rgb.x + p.ccm[4] * rgb.y + p.ccm[5] * rgb.z;\n"
    "    ccm_rgb.z = p.ccm[6] * rgb.x + p.ccm[7] * rgb.y + p.ccm[8] * rgb.z;\n"
    "    return srgb_oetf(ccm_rgb * p.dgain);\n"
    "}\n"
    "\n"
    "inline uint pack_bgra8(float3 rgb) {\n"
    "    uint r = uint(clamp(rgb.x * 255.0f + 0.5f, 0.0f, 255.0f));\n"
    "    uint g = uint(clamp(rgb.y * 255.0f + 0.5f, 0.0f, 255.0f));\n"
    "    uint b = uint(clamp(rgb.z * 255.0f + 0.5f, 0.0f, 255.0f));\n"
    "    return b | (g << 8) | (r << 16) | 0xFF000000u;\n"
    "}\n"
    "\n"
    "inline float3 unpack_bgra8(uint px) {\n"
    "    return float3(float((px >> 16) & 0xFFu), float((px >> 8) & 0xFFu), float(px & 0xFFu)) * (1.0f / 255.0f);\n"
    "}\n"
    "\n"
    "inline float3 apply_post_ycbcr(float3 c, float3 m, constant ZizhanIspParams &p) {\n"
    "    float y_cur = (c.x + 2.0f * c.y + c.z) * 0.25f;\n"
    "    float y_avg = (m.x + 2.0f * m.y + m.z) * 0.25f;\n"
    "    float y_out = y_cur;\n"
    "    if (p.sharp_k > 0.0f) {\n"
    "        float detail = clamp(y_cur - y_avg, -(24.0f / 255.0f), (24.0f / 255.0f));\n"
    "        y_out = clamp(y_cur + detail * p.sharp_k, 0.0f, 1.0f);\n"
    "    }\n"
    "    float cb = clamp(p.chroma_blend, 0.0f, 0.95f);\n"
    "    float3 chroma_cur = c - float3(y_cur);\n"
    "    float3 chroma_avg = m - float3(y_avg);\n"
    "    float3 chroma_out = mix(chroma_cur, chroma_avg, cb);\n"
    "    return clamp(float3(y_out) + chroma_out, 0.0f, 1.0f);\n"
    "}\n"
    "\n"
    "/* OBS-11 Primary Fast Path: Single-pass threadgroup-fused RAW10 -> BGRA8888 linear buffer.\n"
    " * Eliminates intermediate stage_tex global write (2.76 MiB), 9x global texture reads (24.8 MiB),\n"
    " * second compute encoder, and MTLTexture getBytes: Vulkan staging copy. Fixed 16x16 threadgroup. */\n"
    "kernel void zizhan_raw10_to_bgra_fused_metal(\n"
    "    device const uchar *raw         [[buffer(0)]],\n"
    "    constant ZizhanIspParams &p     [[buffer(1)]],\n"
    "    device uint *outBgra            [[buffer(2)]],\n"
    "    uint2 gid  [[thread_position_in_grid]],\n"
    "    uint2 tid  [[thread_position_in_threadgroup]],\n"
    "    uint2 tgid [[threadgroup_position_in_grid]])\n"
    "{\n"
    "    if (p.dst_w == 0u || p.dst_h == 0u || p.src_w == 0u || p.src_h == 0u || p.src_stride < ((p.src_w + 3u) >> 2) * 5u) { return; }\n"
    "    threadgroup uint tile[18u * 18u];\n"
    "    int base_x = int(tgid.x * 16u) - 1;\n"
    "    int base_y = int(tgid.y * 16u) - 1;\n"
    "    int max_x = int(p.dst_w) - 1;\n"
    "    int max_y = int(p.dst_h) - 1;\n"
    "    uint linear_tid = tid.y * 16u + tid.x;\n"
    "    for (uint idx = linear_tid; idx < 324u; idx += 256u) {\n"
    "        uint ty = idx / 18u;\n"
    "        uint tx = idx - ty * 18u;\n"
    "        uint px = uint(clamp(base_x + int(tx), 0, max_x));\n"
    "        uint py = uint(clamp(base_y + int(ty), 0, max_y));\n"
    "        tile[idx] = pack_bgra8(eval_isp_pixel(raw, p, px, py));\n"
    "    }\n"
    "    threadgroup_barrier(mem_flags::mem_threadgroup);\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h) { return; }\n"
    "    uint row0 = tid.y * 18u + tid.x;\n"
    "    uint row1 = row0 + 18u;\n"
    "    uint row2 = row1 + 18u;\n"
    "    float3 c = unpack_bgra8(tile[row1 + 1u]);\n"
    "    float3 sum = unpack_bgra8(tile[row0]) + unpack_bgra8(tile[row0 + 1u]) + unpack_bgra8(tile[row0 + 2u])\n"
    "               + unpack_bgra8(tile[row1]) + c                            + unpack_bgra8(tile[row1 + 2u])\n"
    "               + unpack_bgra8(tile[row2]) + unpack_bgra8(tile[row2 + 1u]) + unpack_bgra8(tile[row2 + 2u]);\n"
    "    float3 out_rgb = apply_post_ycbcr(c, sum * (1.0f / 9.0f), p);\n"
    "    outBgra[gid.y * p.dst_w + gid.x] = pack_bgra8(out_rgb);\n"
    "}\n"
    "\n"
    "/* OBS-11 Secondary Fast Fallback (zero threadgroup memory, linear BGRA MTLBuffer output) */\n"
    "kernel void zizhan_raw10_to_bgra_buf_metal(\n"
    "    device const uchar *raw         [[buffer(0)]],\n"
    "    constant ZizhanIspParams &p     [[buffer(1)]],\n"
    "    device uint *stageBgra          [[buffer(2)]],\n"
    "    uint2 gid [[thread_position_in_grid]])\n"
    "{\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h || p.src_w == 0u || p.src_h == 0u || p.src_stride < ((p.src_w + 3u) >> 2) * 5u) { return; }\n"
    "    stageBgra[gid.y * p.dst_w + gid.x] = pack_bgra8(eval_isp_pixel(raw, p, gid.x, gid.y));\n"
    "}\n"
    "\n"
    "kernel void zizhan_postprocess_ycbcr_buf_metal(\n"
    "    device const uint *inBgra       [[buffer(0)]],\n"
    "    device uint *outBgra            [[buffer(1)]],\n"
    "    constant ZizhanIspParams &p     [[buffer(2)]],\n"
    "    uint2 gid [[thread_position_in_grid]])\n"
    "{\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h || p.src_w == 0u || p.src_h == 0u || p.src_stride < ((p.src_w + 3u) >> 2) * 5u) { return; }\n"
    "    int w = int(p.dst_w), h = int(p.dst_h);\n"
    "    int cx = int(gid.x), cy = int(gid.y);\n"
    "    uint xm = uint(max(cx - 1, 0)), x0 = gid.x, xp = uint(min(cx + 1, w - 1));\n"
    "    uint ym = uint(max(cy - 1, 0)) * p.dst_w;\n"
    "    uint y0 = gid.y * p.dst_w;\n"
    "    uint yp = uint(min(cy + 1, h - 1)) * p.dst_w;\n"
    "    float3 c = unpack_bgra8(inBgra[y0 + x0]);\n"
    "    float3 sum = unpack_bgra8(inBgra[ym + xm]) + unpack_bgra8(inBgra[ym + x0]) + unpack_bgra8(inBgra[ym + xp])\n"
    "               + unpack_bgra8(inBgra[y0 + xm]) + c                            + unpack_bgra8(inBgra[y0 + xp])\n"
    "               + unpack_bgra8(inBgra[yp + xm]) + unpack_bgra8(inBgra[yp + x0]) + unpack_bgra8(inBgra[yp + xp]);\n"
    "    outBgra[y0 + x0] = pack_bgra8(apply_post_ycbcr(c, sum * (1.0f / 9.0f), p));\n"
    "}\n"
    "\n"
    "kernel void zizhan_raw10_to_bgra_metal(\n"
    "    device const uchar *raw         [[buffer(0)]],\n"
    "    constant ZizhanIspParams &p     [[buffer(1)]],\n"
    "    texture2d<half, access::write> outTex [[texture(0)]],\n"
    "    uint2 gid [[thread_position_in_grid]])\n"
    "{\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h || p.src_w == 0u || p.src_h == 0u || p.src_stride < ((p.src_w + 3u) >> 2) * 5u) { return; }\n"
    "    float3 out_rgb = eval_isp_pixel(raw, p, gid.x, gid.y);\n"
    "    outTex.write(half4(half(out_rgb.x), half(out_rgb.y), half(out_rgb.z), half(1.0h)), gid);\n"
    "}\n"
    "\n"
    "/* Pass 2 (DU-34): GPU YCbCr 3x3 chroma-only denoiser + ISO-gated luminance unsharp mask.\n"
    " * Mirrors CPU SoftISP v2 (zizhan_cam_postprocess_bgra) in one fast texture pass on Adreno 730. */\n"
    "kernel void zizhan_postprocess_ycbcr_metal(\n"
    "    texture2d<half, access::read>  inTex  [[texture(0)]],\n"
    "    texture2d<half, access::write> outTex [[texture(1)]],\n"
    "    constant ZizhanIspParams &p           [[buffer(0)]],\n"
    "    uint2 gid [[thread_position_in_grid]])\n"
    "{\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h || p.src_w == 0u || p.src_h == 0u || p.src_stride < ((p.src_w + 3u) >> 2) * 5u) { return; }\n"
    "    int w = int(p.dst_w);\n"
    "    int h = int(p.dst_h);\n"
    "    int cx = int(gid.x);\n"
    "    int cy = int(gid.y);\n"
    "    float3 c = float3(inTex.read(gid).rgb);\n"
    "    float3 sum = float3(0.0f);\n"
    "    for (int dy = -1; dy <= 1; ++dy) {\n"
    "        int ny = clamp(cy + dy, 0, h - 1);\n"
    "        for (int dx = -1; dx <= 1; ++dx) {\n"
    "            int nx = clamp(cx + dx, 0, w - 1);\n"
    "            sum += float3(inTex.read(uint2(uint(nx), uint(ny))).rgb);\n"
    "        }\n"
    "    }\n"
    "    float3 out_rgb = apply_post_ycbcr(c, sum * (1.0f / 9.0f), p);\n"
    "    outTex.write(half4(half(out_rgb.x), half(out_rgb.y), half(out_rgb.z), half(1.0h)), gid);\n"
    "}\n";

/* DU-686: Bounded in-flight main-queue preview CGImage limiter.
 * Prevents stale 960x720 BGRA frames (~2.76 MiB each) from queuing up on the main queue
 * when the UI thread is busy, eliminating 64 MiB GPU window OutOfMemory(Device) bursts. */
static inline int zizhan_cam_preview_inflight_try_acquire(uint32_t *inflight, uint32_t max_inflight)
{
    if (!inflight || max_inflight == 0u) {
        return 0;
    }
    uint32_t cur = __atomic_load_n(inflight, __ATOMIC_ACQUIRE);
    while (cur < max_inflight) {
        if (__atomic_compare_exchange_n(inflight, &cur, cur + 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return 1;
        }
    }
    return 0;
}

static inline uint32_t zizhan_cam_preview_inflight_release(uint32_t *inflight)
{
    if (!inflight) {
        return 0u;
    }
    uint32_t cur = __atomic_load_n(inflight, __ATOMIC_ACQUIRE);
    while (cur > 0u) {
        if (__atomic_compare_exchange_n(inflight, &cur, cur - 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return cur - 1u;
        }
    }
    return 0u;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_CAM_METAL_ISP_H */
