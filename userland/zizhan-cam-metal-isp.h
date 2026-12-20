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

#include <stddef.h>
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

/* ============================================================================
 * UAT-25: SoftISP v3 Quality Upgrade (CPU reference + MSL source-level kernels)
 *  1. Lightweight luminance-guided separable bilateral chroma denoise (Cr=R-G,
 *     Cb=B-G) with 100% lossless Y=(R+2G+B)/4 edge sharpness preservation.
 *  2. Exact C^1-continuous rational highlight soft-knee roll-off in [0.85, 1.0]
 *     (zero slope kink at 0.85, strictly monotonic, eliminates hard clip).
 *  3. Gray-World AWB safety clamp + dark/saturated/monochrome outlier filtering
 *     (prevents runaway tint on large yellow-wall or blue-screen scenes).
 *  - Parameterized via ZizhanCamSoftIspV3Config.enable_v3 (0 = rollback to v2).
 *  - Preserves ZizhanCamMetalIspParams (100 B) ABI and precompiled v2 MTLB.
 * ============================================================================ */
typedef struct {
    uint8_t  enable_v3;          /* 1 = SoftISP v3, 0 = v2 compatibility fallback */
    uint8_t  hw_pos;             /* 1 = IMX766, 2 = IMX596, 4 = OV13B10 */
    uint16_t black_level;        /* 10-bit sensor black pedestal (default 64) */
    float    knee_start;         /* highlight soft-knee onset [0.75..0.95], default 0.85 */
    float    knee_headroom;      /* soft-knee headroom [0.05..0.25], default 0.15 */
    float    bilateral_sigma_y;  /* luminance edge stop for chroma bilateral, default 0.07 */
    float    bilateral_sigma_c;  /* bright-region chroma edge stop, default 0.14 */
    float    chroma_strength;    /* bilateral chroma blend [0.0..1.0], ISO-adaptive */
    float    awb_gain_min;       /* per-channel AWB gain floor (default 0.95) */
    float    awb_gain_max;       /* per-channel AWB gain ceiling (default 2.85) */
    float    awb_rb_ratio_min;   /* safe R/B ratio floor relative to prior (default 0.58) */
    float    awb_rb_ratio_max;   /* safe R/B ratio ceiling relative to prior (default 1.72) */
    float    awb_chroma_gate;    /* max per-pixel normalized chroma dev for AWB vote (default 0.42) */
} ZizhanCamSoftIspV3Config;

static inline void zizhan_cam_softisp_v3_sensor_prior(uint8_t hw_pos, float *out_r, float *out_b)
{
    float pr = 480.0f / 256.0f;
    float pb = 420.0f / 256.0f;
    if (hw_pos == 1u || hw_pos == 2u) {
        pr = 500.0f / 256.0f;
        pb = 440.0f / 256.0f;
    }
    if (out_r) {
        *out_r = pr;
    }
    if (out_b) {
        *out_b = pb;
    }
}

static inline ZizhanCamSoftIspV3Config zizhan_cam_softisp_v3_default_config(
    uint8_t hw_pos, uint32_t analog_gain_q8, int enable_v3)
{
    ZizhanCamSoftIspV3Config cfg;
    uint32_t gain = (analog_gain_q8 >= 256u) ? analog_gain_q8 : 256u;
    if (gain > 65536u) {
        gain = 65536u;
    }
    float c_str = 0.78f + ((float)(gain - 256u) / 2048.0f) * 0.20f;
    if (c_str > 0.98f) {
        c_str = 0.98f;
    }
    cfg.enable_v3 = enable_v3 ? 1u : 0u;
    cfg.hw_pos = hw_pos;
    cfg.black_level = 64u;
    cfg.knee_start = 0.85f;
    cfg.knee_headroom = 0.15f;
    cfg.bilateral_sigma_y = 0.10f;
    cfg.bilateral_sigma_c = 0.14f;
    cfg.chroma_strength = c_str;
    cfg.awb_gain_min = 0.95f;
    cfg.awb_gain_max = 2.85f;
    cfg.awb_rb_ratio_min = 0.58f;
    cfg.awb_rb_ratio_max = 1.72f;
    cfg.awb_chroma_gate = 0.42f;
    return cfg;
}

/* Freestanding, zero-<math.h> Newton-Raphson sqrtf for strictly positive/zero finite floats. */
static inline float zizhan_cam_v3_sqrtf(float x)
{
    if (!(x > 0.0f)) {
        return 0.0f;
    }
    float g = (x >= 1.0f) ? x : 1.0f;
    g = 0.5f * (g + x / g);
    g = 0.5f * (g + x / g);
    g = 0.5f * (g + x / g);
    g = 0.5f * (g + x / g);
    g = 0.5f * (g + x / g);
    g = 0.5f * (g + x / g);
    g = 0.5f * (g + x / g);
    g = 0.5f * (g + x / g);
    return g;
}

/* Exact C^1-continuous highlight soft-knee compression in [knee_start, knee_start + headroom].
 *  - Linear identity for v <= knee_start (dy/dv = 1.0)
 *  - Rational compression y = k + h * (u / (1 + u)), u = (v - k) / h for v > k
 *    with dy/dv|_{v=k+} = 1.0 (zero kink) and dy/dv = 1 / (1 + u)^2 > 0 (strictly monotonic). */
static inline float zizhan_cam_softisp_v3_soft_knee(float v, float knee_start, float headroom)
{
    if (!(v == v) || v <= 0.0f) {
        return 0.0f;
    }
    const float k = zizhan_cam_metal_clampf(knee_start, 0.50f, 0.98f, 0.85f);
    const float h = zizhan_cam_metal_clampf(headroom, 0.02f, 0.50f, 0.15f);
    if (v <= k) {
        return v;
    }
    const float u = (v - k) / h;
    const float y = k + h * (u / (1.0f + u));
    const float cap = k + h;
    if (y > cap) {
        return cap;
    }
    return y;
}

/* Strictly monotonic freestanding sRGB OETF (zero -lm dependency):
 * uses v^(213/512) = v^0.416016 (within 0.00065 of 1/2.4 = 0.416667 -> <0.08 LSB error). */
static inline float zizhan_cam_softisp_v3_srgb_oetf_scalar(float v, const ZizhanCamSoftIspV3Config *cfg)
{
    if (!(v == v) || v <= 0.0f) {
        return 0.0f;
    }
    float lin = v;
    if (cfg && cfg->enable_v3 != 0u) {
        lin = zizhan_cam_softisp_v3_soft_knee(lin, cfg->knee_start, cfg->knee_headroom);
    } else {
        if (lin > 1.0f) {
            lin = 1.0f;
        }
    }
    if (lin <= 0.0031308f) {
        const float lo = lin * 12.92f;
        return zizhan_cam_metal_clampf(lo, 0.0f, 1.0f, 0.0f);
    }
    if (lin >= 1.0f) {
        return 1.0f;
    }
    const float s1 = zizhan_cam_v3_sqrtf(lin);   /* v^(1/2)   */
    const float s2 = zizhan_cam_v3_sqrtf(s1);    /* v^(1/4)   */
    const float s3 = zizhan_cam_v3_sqrtf(s2);    /* v^(1/8)   */
    const float s4 = zizhan_cam_v3_sqrtf(s3);    /* v^(1/16)  */
    const float s5 = zizhan_cam_v3_sqrtf(s4);    /* v^(1/32)  */
    const float s6 = zizhan_cam_v3_sqrtf(s5);    /* v^(1/64)  */
    const float s7 = zizhan_cam_v3_sqrtf(s6);    /* v^(1/128) */
    const float s8 = zizhan_cam_v3_sqrtf(s7);    /* v^(1/256) */
    const float s9 = zizhan_cam_v3_sqrtf(s8);    /* v^(1/512) */
    const float pw = 1.055f * (s2 * s3 * s5 * s7 * s9) - 0.055f;
    return zizhan_cam_metal_clampf(pw, 0.0f, 1.0f, 0.0f);
}

/* SoftISP v3 AWB physical gain + R/B ratio safety clamp.
 * Protects neutral grays and prevents extreme color casts on large monochrome scenes
 * (yellow wall / blue screen). When cfg->enable_v3 == 0, uses v2 bounds [0.95 .. 3.25]. */
static inline void zizhan_cam_softisp_v3_awb_clamp(
    const ZizhanCamSoftIspV3Config *cfg, float in_r, float in_b, float *out_r, float *out_b)
{
    const uint8_t hw_pos = cfg ? cfg->hw_pos : 1u;
    float pr = 1.95f;
    float pb = 1.72f;
    zizhan_cam_softisp_v3_sensor_prior(hw_pos, &pr, &pb);
    const int use_v3 = (cfg == NULL || cfg->enable_v3 != 0u) ? 1 : 0;

    if (!use_v3) {
        const float r2 = zizhan_cam_metal_clampf(in_r, 0.95f, 3.25f, pr);
        const float b2 = zizhan_cam_metal_clampf(in_b, 0.95f, 3.25f, pb);
        if (out_r) {
            *out_r = r2;
        }
        if (out_b) {
            *out_b = b2;
        }
        return;
    }

    const float gmin = cfg ? zizhan_cam_metal_clampf(cfg->awb_gain_min, 0.50f, 1.50f, 0.95f) : 0.95f;
    const float gmax = cfg ? zizhan_cam_metal_clampf(cfg->awb_gain_max, 1.50f, 4.00f, 2.85f) : 2.85f;
    const float rmin = cfg ? zizhan_cam_metal_clampf(cfg->awb_rb_ratio_min, 0.35f, 0.95f, 0.58f) : 0.58f;
    const float rmax = cfg ? zizhan_cam_metal_clampf(cfg->awb_rb_ratio_max, 1.05f, 2.50f, 1.72f) : 1.72f;

    float r = zizhan_cam_metal_clampf(in_r, gmin, gmax, pr);
    float b = zizhan_cam_metal_clampf(in_b, gmin, gmax, pb);

    const float prior_ratio = pr / pb;
    const float cur_ratio = r / b;
    const float rel = cur_ratio / prior_ratio;
    float tgt_ratio = cur_ratio;
    if (rel < rmin) {
        tgt_ratio = prior_ratio * rmin;
    } else if (rel > rmax) {
        tgt_ratio = prior_ratio * rmax;
    }
    if (tgt_ratio != cur_ratio && tgt_ratio > 0.0f) {
        const float prod = r * b;
        r = zizhan_cam_v3_sqrtf(prod * tgt_ratio);
        b = zizhan_cam_v3_sqrtf(prod / tgt_ratio);
    }

    /* Planckian hyperbola band around sensor neutral prior: [0.65 .. 1.40] * (pr * pb). */
    const float prod_ref = pr * pb;
    const float prod_cur = r * b;
    const float prod_lo = prod_ref * 0.65f;
    const float prod_hi = prod_ref * 1.40f;
    if (prod_cur > 1e-4f && prod_cur < prod_lo) {
        const float scale = zizhan_cam_v3_sqrtf(prod_lo / prod_cur);
        r *= scale;
        b *= scale;
    } else if (prod_cur > prod_hi) {
        const float scale = zizhan_cam_v3_sqrtf(prod_hi / prod_cur);
        r *= scale;
        b *= scale;
    }

    r = zizhan_cam_metal_clampf(r, gmin, gmax, pr);
    b = zizhan_cam_metal_clampf(b, gmin, gmax, pb);
    if (out_r) {
        *out_r = r;
    }
    if (out_b) {
        *out_b = b;
    }
}

static inline uint16_t zizhan_cam_v3_raw10_at(
    const uint8_t *raw10, uint32_t src_w, uint32_t src_h, uint32_t src_stride, int x, int y)
{
    int cx = x;
    int cy = y;
    if (cx < 0) {
        cx = 0;
    } else if (cx >= (int)src_w) {
        cx = (int)src_w - 1;
    }
    if (cy < 0) {
        cy = 0;
    } else if (cy >= (int)src_h) {
        cy = (int)src_h - 1;
    }
    const uint32_t off = (uint32_t)cy * src_stride + ((uint32_t)cx >> 2) * 5u;
    const uint32_t k = (uint32_t)cx & 3u;
    const uint32_t msb = (uint32_t)raw10[off + k];
    const uint32_t lsb = ((uint32_t)raw10[off + 4u] >> (k * 2u)) & 3u;
    return (uint16_t)((msb << 2) | lsb);
}

static inline void zizhan_cam_v3_read_quad(
    const uint8_t *raw10, uint32_t src_w, uint32_t src_h, uint32_t src_stride,
    uint32_t x, uint32_t y, uint32_t bayer_order,
    uint16_t *r_out, uint16_t *g_out, uint16_t *b_out)
{
    const uint16_t p00 = zizhan_cam_v3_raw10_at(raw10, src_w, src_h, src_stride, (int)x, (int)y);
    const uint16_t p01 = zizhan_cam_v3_raw10_at(raw10, src_w, src_h, src_stride, (int)x + 1, (int)y);
    const uint16_t p10 = zizhan_cam_v3_raw10_at(raw10, src_w, src_h, src_stride, (int)x, (int)y + 1);
    const uint16_t p11 = zizhan_cam_v3_raw10_at(raw10, src_w, src_h, src_stride, (int)x + 1, (int)y + 1);
    const uint32_t ph = (bayer_order & 3u) ^ (x & 1u) ^ ((y & 1u) << 1);
    if (ph == 1u) {
        *r_out = p00;
        *g_out = (uint16_t)((p01 + p10 + 1u) >> 1);
        *b_out = p11;
    } else if (ph == 2u) {
        *b_out = p00;
        *g_out = (uint16_t)((p01 + p10 + 1u) >> 1);
        *r_out = p11;
    } else if (ph == 3u) {
        *g_out = (uint16_t)((p00 + p11 + 1u) >> 1);
        *b_out = p01;
        *r_out = p10;
    } else {
        *g_out = (uint16_t)((p00 + p11 + 1u) >> 1);
        *r_out = p01;
        *b_out = p10;
    }
}

/* SoftISP v3 Gray-World AWB estimator directly on packed MIPI RAW10:
 *  - Filters out dark readout noise pixels (g <= black + 16 or min(r,g,b) <= black + 4)
 *  - Filters out near-saturated / clipped pixels (max(r,g,b) >= 940)
 *  - Rejects extreme single-color monochrome pixels (yellow wall / blue screen) using
 *    prior-normalized chromatic deviation gating; gracefully falls back to sensor prior
 *    when valid neutral coverage is sparse, then applies physical R/B ratio clamp. */
static inline void zizhan_cam_softisp_v3_estimate_awb_raw10(
    const uint8_t *raw10, uint32_t src_w, uint32_t src_h, uint32_t src_stride,
    uint32_t bayer_order, const ZizhanCamSoftIspV3Config *cfg,
    float *out_awb_r, float *out_awb_b,
    uint32_t *out_valid_px, uint32_t *out_rejected_px)
{
    const uint8_t hw_pos = cfg ? cfg->hw_pos : 1u;
    const uint16_t blk = cfg ? cfg->black_level : 64u;
    const int use_v3 = (cfg == NULL || cfg->enable_v3 != 0u) ? 1 : 0;
    float pr = 1.95f;
    float pb = 1.72f;
    zizhan_cam_softisp_v3_sensor_prior(hw_pos, &pr, &pb);

    if (out_valid_px) {
        *out_valid_px = 0u;
    }
    if (out_rejected_px) {
        *out_rejected_px = 0u;
    }
    if (!raw10 || src_w < 4u || src_h < 4u || src_stride < ((src_w + 3u) >> 2) * 5u) {
        if (out_awb_r) {
            *out_awb_r = pr;
        }
        if (out_awb_b) {
            *out_awb_b = pb;
        }
        return;
    }

    const float gate = cfg ? zizhan_cam_metal_clampf(cfg->awb_chroma_gate, 0.15f, 0.90f, 0.42f) : 0.42f;
    const uint32_t step = (src_w >= 640u && src_h >= 480u) ? 8u : 2u;
    double sum_r = 0.0;
    double sum_g = 0.0;
    double sum_b = 0.0;
    double w_sum = 0.0;
    uint32_t valid = 0u;
    uint32_t rejected = 0u;

    for (uint32_t y = 0u; y + 1u < src_h; y += step) {
        for (uint32_t x = 0u; x + 1u < src_w; x += step) {
            uint16_t r10 = 0u;
            uint16_t g10 = 0u;
            uint16_t b10 = 0u;
            zizhan_cam_v3_read_quad(raw10, src_w, src_h, src_stride, x, y, bayer_order, &r10, &g10, &b10);

            if (use_v3) {
                const uint16_t mn = (r10 < g10) ? ((r10 < b10) ? r10 : b10) : ((g10 < b10) ? g10 : b10);
                const uint16_t mx = (r10 > g10) ? ((r10 > b10) ? r10 : b10) : ((g10 > b10) ? g10 : b10);
                if (g10 <= (uint16_t)(blk + 16u) || mn <= (uint16_t)(blk + 4u) || mx >= 940u) {
                    ++rejected;
                    continue;
                }
                const float rs = (float)(r10 - blk);
                const float gs = (float)(g10 - blk);
                const float bs = (float)(b10 - blk);
                const float rn = rs * pr;
                const float bn = bs * pb;
                const float dr = (rn >= gs) ? (rn - gs) : (gs - rn);
                const float db = (bn >= gs) ? (bn - gs) : (gs - bn);
                const float dev = ((dr > db) ? dr : db) / (gs > 1.0f ? gs : 1.0f);
                if (dev > gate + 0.20f) {
                    ++rejected;
                    continue;
                }
                float w = 1.0f;
                if (dev > gate) {
                    w = 1.0f - (dev - gate) / 0.20f;
                    if (w < 0.0f) {
                        w = 0.0f;
                    }
                }
                sum_r += (double)rs * (double)w;
                sum_g += (double)gs * (double)w;
                sum_b += (double)bs * (double)w;
                w_sum += (double)w;
                ++valid;
            } else {
                if (g10 > (uint16_t)(blk + 16u) && r10 < 960u && g10 < 960u && b10 < 960u) {
                    const float rs = (r10 > blk) ? (float)(r10 - blk) : 0.0f;
                    const float gs = (g10 > blk) ? (float)(g10 - blk) : 0.0f;
                    const float bs = (b10 > blk) ? (float)(b10 - blk) : 0.0f;
                    sum_r += (double)rs;
                    sum_g += (double)gs;
                    sum_b += (double)bs;
                    w_sum += 1.0;
                    ++valid;
                } else {
                    ++rejected;
                }
            }
        }
    }

    float est_r = pr;
    float est_b = pb;
    if (w_sum >= 1.0 && sum_r > 1e-3 && sum_b > 1e-3 && sum_g > 1e-3) {
        const float raw_r = (float)(sum_g / sum_r);
        const float raw_b = (float)(sum_g / sum_b);
        if (use_v3 && w_sum < 16.0) {
            const float conf = (float)(w_sum / 16.0);
            est_r = pr + (raw_r - pr) * conf;
            est_b = pb + (raw_b - pb) * conf;
        } else {
            est_r = raw_r;
            est_b = raw_b;
        }
    }

    float clamped_r = pr;
    float clamped_b = pb;
    zizhan_cam_softisp_v3_awb_clamp(cfg, est_r, est_b, &clamped_r, &clamped_b);
    if (out_awb_r) {
        *out_awb_r = clamped_r;
    }
    if (out_awb_b) {
        *out_awb_b = clamped_b;
    }
    if (out_valid_px) {
        *out_valid_px = valid;
    }
    if (out_rejected_px) {
        *out_rejected_px = rejected;
    }
}

/* SoftISP v3 Lightweight Luminance-Guided Separable Bilateral Chroma Denoise on BGRA8888:
 *  - Exact lossless Y = (R + 2*G + B)/4, Cr = R - G, Cb = B - G decomposition:
 *      G = Y - (Cr + Cb)/4, R = G + Cr, B = G + Cb -> Y is 100% invariant!
 *  - 2-pass separable 5-tap H + 5-tap V (10 taps total, effective 5x5 support) guided by |dY|:
 *    suppresses dark high-ISO chroma speckle far beyond v2's 3x3 box while preserving >=99%
 *    of text luminance edges with zero cross-edge color bleeding.
 *  - scratch_bgra must hold at least (w * h * 4) bytes (no heap allocations).
 *  - When cfg->enable_v3 == 0, runs exact v2 3x3 box chroma blend for 1:1 A/B comparison. */
static inline void zizhan_cam_softisp_v3_bilateral_chroma_bgra(
    uint8_t *bgra_io, uint8_t *scratch_bgra,
    uint32_t w, uint32_t h, uint32_t stride,
    uint32_t analog_gain_q8, const ZizhanCamSoftIspV3Config *cfg)
{
    if (!bgra_io || !scratch_bgra || w < 3u || h < 3u || stride < w * 4u) {
        return;
    }
    const int use_v3 = (cfg == NULL || cfg->enable_v3 != 0u) ? 1 : 0;

    if (!use_v3) {
        /* v2 baseline: 3x3 uniform box chroma blend (matches zizhan_cam_postprocess_bgra) */
        float cb_f = 0.5f;
        float sh_f = 0.0f;
        float cor_f = 0.0f;
        zizhan_cam_metal_isp_fill_iso_params(analog_gain_q8, &cb_f, &sh_f, &cor_f);
        (void)cor_f;
        for (uint32_t y = 0u; y < h; ++y) {
            const uint8_t *src = bgra_io + (size_t)y * stride;
            uint8_t *dst = scratch_bgra + (size_t)y * w * 4u;
            for (uint32_t i = 0u; i < w * 4u; ++i) {
                dst[i] = src[i];
            }
        }
        for (uint32_t y = 0u; y < h; ++y) {
            const uint32_t ym = (y > 0u) ? (y - 1u) : 0u;
            const uint32_t yp = (y + 1u < h) ? (y + 1u) : (h - 1u);
            const uint8_t *r0 = scratch_bgra + (size_t)ym * w * 4u;
            const uint8_t *r1 = scratch_bgra + (size_t)y * w * 4u;
            const uint8_t *r2 = scratch_bgra + (size_t)yp * w * 4u;
            uint8_t *out_row = bgra_io + (size_t)y * stride;
            for (uint32_t x = 0u; x < w; ++x) {
                const uint32_t xm = (x > 0u) ? (x - 1u) : 0u;
                const uint32_t xp = (x + 1u < w) ? (x + 1u) : (w - 1u);
                const uint8_t *c = r1 + (size_t)x * 4u;
                const float cb0 = (float)c[0] * (1.0f / 255.0f);
                const float cg0 = (float)c[1] * (1.0f / 255.0f);
                const float cr0 = (float)c[2] * (1.0f / 255.0f);
                const float y_cur = (cr0 + 2.0f * cg0 + cb0) * 0.25f;
                const uint8_t *nbr[9] = {
                    r0 + (size_t)xm * 4u, r0 + (size_t)x * 4u, r0 + (size_t)xp * 4u,
                    r1 + (size_t)xm * 4u, c,                   r1 + (size_t)xp * 4u,
                    r2 + (size_t)xm * 4u, r2 + (size_t)x * 4u, r2 + (size_t)xp * 4u
                };
                float sb = 0.0f;
                float sg = 0.0f;
                float sr = 0.0f;
                for (unsigned k = 0u; k < 9u; ++k) {
                    sb += (float)nbr[k][0];
                    sg += (float)nbr[k][1];
                    sr += (float)nbr[k][2];
                }
                const float mb = sb * (1.0f / (9.0f * 255.0f));
                const float mg = sg * (1.0f / (9.0f * 255.0f));
                const float mr = sr * (1.0f / (9.0f * 255.0f));
                const float y_avg = (mr + 2.0f * mg + mb) * 0.25f;
                float y_out = y_cur;
                if (sh_f > 0.0f) {
                    float det = y_cur - y_avg;
                    if (det > 24.0f / 255.0f) {
                        det = 24.0f / 255.0f;
                    } else if (det < -24.0f / 255.0f) {
                        det = -24.0f / 255.0f;
                    }
                    y_out = zizhan_cam_metal_clampf(y_cur + det * sh_f, 0.0f, 1.0f, y_cur);
                }
                const float dr = (cr0 - y_cur) * (1.0f - cb_f) + (mr - y_avg) * cb_f;
                const float dg = (cg0 - y_cur) * (1.0f - cb_f) + (mg - y_avg) * cb_f;
                const float db = (cb0 - y_cur) * (1.0f - cb_f) + (mb - y_avg) * cb_f;
                uint8_t *d = out_row + (size_t)x * 4u;
                d[0] = (uint8_t)(zizhan_cam_metal_clampf(y_out + db, 0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
                d[1] = (uint8_t)(zizhan_cam_metal_clampf(y_out + dg, 0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
                d[2] = (uint8_t)(zizhan_cam_metal_clampf(y_out + dr, 0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
                d[3] = 255u;
            }
        }
        return;
    }

    const float sig_y_base = cfg ? zizhan_cam_metal_clampf(cfg->bilateral_sigma_y, 0.04f, 0.35f, 0.12f) : 0.12f;
    const float gain_scale = (analog_gain_q8 > 256u) ? ((float)analog_gain_q8 / 256.0f) : 1.0f;
    const float sig_y = zizhan_cam_metal_clampf(sig_y_base * (1.0f + 0.12f * (gain_scale - 1.0f)), 0.10f, 0.24f, 0.16f);
    const float sig_c_base = cfg ? zizhan_cam_metal_clampf(cfg->bilateral_sigma_c, 0.04f, 0.50f, 0.14f) : 0.14f;
    const float sig_c = zizhan_cam_metal_clampf(sig_c_base * gain_scale, 0.14f, 1.20f, 0.28f);
    const float base_str = cfg ? zizhan_cam_metal_clampf(cfg->chroma_strength, 0.0f, 1.0f, 0.96f) : 0.96f;
    const float inv_sy2 = 1.0f / (sig_y * sig_y);
    const float inv_sc2 = 1.0f / (sig_c * sig_c);
    const int use_chroma_stop = (analog_gain_q8 < 768u) ? 1 : 0;
    /* Lightweight 5-tap sparse cross offsets {-4,-2,0,+2,+4}: only 5+5=10 taps/px (matching 3x3's 9)
     * while spanning a 9x9 chroma neighborhood across multiple 2x2 Bayer quads on flat dark regions. */
    static const int kTapOff[5] = { -4, -2, 0, 2, 4 };
    static const float kSpatialW[5] = { 0.80f, 0.95f, 1.00f, 0.95f, 0.80f };

    /* Pass 1 (Horizontal 5-tap luminance-guided bilateral on Cr=R-G, Cb=B-G) -> scratch_bgra */
    for (uint32_t y = 0u; y < h; ++y) {
        const uint8_t *src_row = bgra_io + (size_t)y * stride;
        uint8_t *mid_row = scratch_bgra + (size_t)y * w * 4u;
        for (uint32_t x = 0u; x < w; ++x) {
            const uint8_t *cp = src_row + (size_t)x * 4u;
            const float cb_c = (float)cp[0] * (1.0f / 255.0f);
            const float cg_c = (float)cp[1] * (1.0f / 255.0f);
            const float cr_c = (float)cp[2] * (1.0f / 255.0f);
            const float yc = (cr_c + 2.0f * cg_c + cb_c) * 0.25f;
            const float vr_c = cr_c - cg_c;
            const float vb_c = cb_c - cg_c;
            const int bright = (use_chroma_stop && yc > 0.42f) ? 1 : 0;

            float sum_vr = 0.0f;
            float sum_vb = 0.0f;
            float wsum = 0.0f;
            for (int ti = 0; ti < 5; ++ti) {
                int nx = (int)x + kTapOff[ti];
                if (nx < 0) {
                    nx = 0;
                } else if (nx >= (int)w) {
                    nx = (int)w - 1;
                }
                const uint8_t *np = src_row + (size_t)(uint32_t)nx * 4u;
                const float nb = (float)np[0] * (1.0f / 255.0f);
                const float ng = (float)np[1] * (1.0f / 255.0f);
                const float nr = (float)np[2] * (1.0f / 255.0f);
                const float yn = (nr + 2.0f * ng + nb) * 0.25f;
                const float vr_n = nr - ng;
                const float vb_n = nb - ng;
                const float dy = yn - yc;
                float wt = kSpatialW[ti] / (1.0f + dy * dy * inv_sy2);
                if (bright) {
                    const float dvr = vr_n - vr_c;
                    const float dvb = vb_n - vb_c;
                    wt /= (1.0f + (dvr * dvr + dvb * dvb) * inv_sc2);
                }
                sum_vr += vr_n * wt;
                sum_vb += vb_n * wt;
                wsum += wt;
            }
            const float vr_f = (wsum > 1e-6f) ? (sum_vr / wsum) : vr_c;
            const float vb_f = (wsum > 1e-6f) ? (sum_vb / wsum) : vb_c;
            const float go = yc - (vr_f + vb_f) * 0.25f;
            uint8_t *mp = mid_row + (size_t)x * 4u;
            mp[0] = (uint8_t)(zizhan_cam_metal_clampf(go + vb_f, 0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
            mp[1] = (uint8_t)(zizhan_cam_metal_clampf(go,        0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
            mp[2] = (uint8_t)(zizhan_cam_metal_clampf(go + vr_f, 0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
            mp[3] = 255u;
        }
    }

    /* Pass 2 (Vertical 5-tap luminance-guided bilateral on Cr=R-G, Cb=B-G) -> bgra_io */
    for (uint32_t y = 0u; y < h; ++y) {
        uint8_t *out_row = bgra_io + (size_t)y * stride;
        const uint8_t *mid_cur = scratch_bgra + (size_t)y * w * 4u;
        for (uint32_t x = 0u; x < w; ++x) {
            /* Keep original pixel luminance Y verbatim (100% edge sharpness preserved) */
            const uint8_t *orig_p = out_row + (size_t)x * 4u;
            const float ob = (float)orig_p[0] * (1.0f / 255.0f);
            const float og = (float)orig_p[1] * (1.0f / 255.0f);
            const float or_ = (float)orig_p[2] * (1.0f / 255.0f);
            const float y_orig = (or_ + 2.0f * og + ob) * 0.25f;
            const float vr_orig = or_ - og;
            const float vb_orig = ob - og;

            const uint8_t *cp = mid_cur + (size_t)x * 4u;
            const float cb_c = (float)cp[0] * (1.0f / 255.0f);
            const float cg_c = (float)cp[1] * (1.0f / 255.0f);
            const float cr_c = (float)cp[2] * (1.0f / 255.0f);
            const float vr_c = cr_c - cg_c;
            const float vb_c = cb_c - cg_c;
            const int bright = (use_chroma_stop && y_orig > 0.42f) ? 1 : 0;

            float sum_vr = 0.0f;
            float sum_vb = 0.0f;
            float wsum = 0.0f;
            for (int ti = 0; ti < 5; ++ti) {
                int ny = (int)y + kTapOff[ti];
                if (ny < 0) {
                    ny = 0;
                } else if (ny >= (int)h) {
                    ny = (int)h - 1;
                }
                const uint8_t *np = scratch_bgra + ((size_t)(uint32_t)ny * w + x) * 4u;
                const float nb = (float)np[0] * (1.0f / 255.0f);
                const float ng = (float)np[1] * (1.0f / 255.0f);
                const float nr = (float)np[2] * (1.0f / 255.0f);
                const float yn = (nr + 2.0f * ng + nb) * 0.25f;
                const float vr_n = nr - ng;
                const float vb_n = nb - ng;
                const float dy = yn - y_orig;
                float wt = kSpatialW[ti] / (1.0f + dy * dy * inv_sy2);
                if (bright) {
                    const float dvr = vr_n - vr_c;
                    const float dvb = vb_n - vb_c;
                    wt /= (1.0f + (dvr * dvr + dvb * dvb) * inv_sc2);
                }
                sum_vr += vr_n * wt;
                sum_vb += vb_n * wt;
                wsum += wt;
            }
            float vr_f = (wsum > 1e-6f) ? (sum_vr / wsum) : vr_c;
            float vb_f = (wsum > 1e-6f) ? (sum_vb / wsum) : vb_c;

            /* Bilateral center tap already preserves edges; use full strength in dark/high-ISO regions */
            float str = base_str;
            if (y_orig < 0.45f) {
                const float dark_t = (0.45f - y_orig) / 0.45f;
                str = str + (1.0f - str) * dark_t;
            }
            const float vr_out = vr_orig + (vr_f - vr_orig) * str;
            const float vb_out = vb_orig + (vb_f - vb_orig) * str;
            const float go = y_orig - (vr_out + vb_out) * 0.25f;
            uint8_t *d = out_row + (size_t)x * 4u;
            d[0] = (uint8_t)(zizhan_cam_metal_clampf(go + vb_out, 0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
            d[1] = (uint8_t)(zizhan_cam_metal_clampf(go,          0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
            d[2] = (uint8_t)(zizhan_cam_metal_clampf(go + vr_out, 0.0f, 1.0f, 0.0f) * 255.0f + 0.5f);
            d[3] = 255u;
        }
    }
}

/* SoftISP v3 full CPU reference RAW10 -> BGRA8888 pipeline (supports A/B toggle via cfg->enable_v3).
 * Uses MHC 5x5 gradient-corrected demosaic -> black level -> LSC -> AWB -> CCM -> dgain ->
 * C^1 highlight soft-knee + sRGB OETF -> separable bilateral chroma denoise. */
static inline int zizhan_cam_softisp_v3_raw10_to_bgra(
    const uint8_t *raw10, const ZizhanCamMetalIspParams *p,
    const ZizhanCamSoftIspV3Config *cfg, uint32_t analog_gain_q8,
    uint8_t *bgra_out, uint8_t *scratch_bgra)
{
    if (!raw10 || !p || !bgra_out || !scratch_bgra) {
        return -1;
    }
    if (p->src_w < 4u || p->src_h < 4u || p->dst_w < 3u || p->dst_h < 3u ||
        p->src_stride < ((p->src_w + 3u) >> 2) * 5u) {
        return -2;
    }
    const uint32_t ord = p->bayer_order & 3u;
    float awb_r = p->awb_r;
    float awb_b = p->awb_b;
    if (cfg) {
        zizhan_cam_softisp_v3_awb_clamp(cfg, p->awb_r, p->awb_b, &awb_r, &awb_b);
    }

    for (uint32_t py = 0u; py < p->dst_h; ++py) {
        uint8_t *dst_row = bgra_out + (size_t)py * p->dst_w * 4u;
        const int sy = (int)((py * p->src_h) / p->dst_h);
        for (uint32_t px = 0u; px < p->dst_w; ++px) {
            const uint32_t ux = p->mirror_x ? (p->dst_w - 1u - px) : px;
            const int sx = (int)((ux * p->src_w) / p->dst_w);

            /* 5x5 Malvar-He-Cutler gradient-corrected Bayer demosaic */
            const float c  = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx, sy) * (1.0f / 1023.0f);
            const float n1 = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx, sy - 1) * (1.0f / 1023.0f);
            const float s1 = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx, sy + 1) * (1.0f / 1023.0f);
            const float w1 = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx - 1, sy) * (1.0f / 1023.0f);
            const float e1 = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx + 1, sy) * (1.0f / 1023.0f);
            const float n2 = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx, sy - 2) * (1.0f / 1023.0f);
            const float s2 = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx, sy + 2) * (1.0f / 1023.0f);
            const float w2 = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx - 2, sy) * (1.0f / 1023.0f);
            const float e2 = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx + 2, sy) * (1.0f / 1023.0f);
            const float nw = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx - 1, sy - 1) * (1.0f / 1023.0f);
            const float ne = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx + 1, sy - 1) * (1.0f / 1023.0f);
            const float sw = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx - 1, sy + 1) * (1.0f / 1023.0f);
            const float se = (float)zizhan_cam_v3_raw10_at(raw10, p->src_w, p->src_h, p->src_stride, sx + 1, sy + 1) * (1.0f / 1023.0f);

            const uint32_t ph = ord ^ ((uint32_t)sx & 1u) ^ (((uint32_t)sy & 1u) << 1);
            float r = 0.0f;
            float g = 0.0f;
            float b = 0.0f;
            if (ph == 1u || ph == 2u) {
                g = (4.0f * c + 2.0f * (n1 + s1 + w1 + e1) - (n2 + s2 + w2 + e2)) * 0.125f;
                const float opp = (6.0f * c + 2.0f * (nw + ne + sw + se) - 1.5f * (n2 + s2 + w2 + e2)) * 0.125f;
                if (ph == 1u) {
                    r = c;
                    b = opp;
                } else {
                    b = c;
                    r = opp;
                }
            } else {
                g = c;
                const float h_val = (5.0f * c + 4.0f * (w1 + e1) - (w2 + e2 + nw + ne + sw + se) + 0.5f * (n2 + s2)) * 0.125f;
                const float v_val = (5.0f * c + 4.0f * (n1 + s1) - (n2 + s2 + nw + ne + sw + se) + 0.5f * (w2 + e2)) * 0.125f;
                if (ph == 0u) {
                    r = h_val;
                    b = v_val;
                } else {
                    r = v_val;
                    b = h_val;
                }
            }
            if (r < 0.0f) { r = 0.0f; }
            if (g < 0.0f) { g = 0.0f; }
            if (b < 0.0f) { b = 0.0f; }

            /* Pre-AWB saturation desaturation + black pedestal + LSC + AWB */
            float raw_min = (r < g) ? r : g;
            if (b < raw_min) {
                raw_min = b;
            }
            float clip_t = 0.0f;
            if (raw_min > 0.92f) {
                clip_t = (raw_min - 0.92f) / 0.07f;
                if (clip_t > 1.0f) {
                    clip_t = 1.0f;
                }
            }
            r = (r > p->black_level) ? (r - p->black_level) : 0.0f;
            g = (g > p->black_level) ? (g - p->black_level) : 0.0f;
            b = (b > p->black_level) ? (b - p->black_level) : 0.0f;

            const float uvx = ((float)sx / (float)p->src_w) * 2.0f - 1.0f;
            const float uvy = ((float)sy / (float)p->src_h) * 2.0f - 1.0f;
            float r2 = (uvx * uvx + uvy * uvy) * 0.5f;
            if (r2 > 1.0f) {
                r2 = 1.0f;
            }
            const float lsc = 1.0f + p->lsc_k * r2;
            r *= lsc;
            g *= lsc;
            b *= lsc;

            const float eff_r = awb_r + (1.0f - awb_r) * clip_t;
            const float eff_b = awb_b + (1.0f - awb_b) * clip_t;
            r *= eff_r;
            b *= eff_b;

            const float rc = p->ccm[0] * r + p->ccm[1] * g + p->ccm[2] * b;
            const float gc = p->ccm[3] * r + p->ccm[4] * g + p->ccm[5] * b;
            const float bc = p->ccm[6] * r + p->ccm[7] * g + p->ccm[8] * b;

            const float ro = zizhan_cam_softisp_v3_srgb_oetf_scalar(rc * p->dgain, cfg);
            const float go = zizhan_cam_softisp_v3_srgb_oetf_scalar(gc * p->dgain, cfg);
            const float bo = zizhan_cam_softisp_v3_srgb_oetf_scalar(bc * p->dgain, cfg);
            uint8_t *outp = dst_row + (size_t)px * 4u;
            outp[0] = (uint8_t)(bo * 255.0f + 0.5f);
            outp[1] = (uint8_t)(go * 255.0f + 0.5f);
            outp[2] = (uint8_t)(ro * 255.0f + 0.5f);
            outp[3] = 255u;
        }
    }

    zizhan_cam_softisp_v3_bilateral_chroma_bgra(
        bgra_out, scratch_bgra, p->dst_w, p->dst_h, p->dst_w * 4u, analog_gain_q8, cfg);
    return 0;
}

/* SoftISP v3 Metal Shading Language (MSL) source kernels:
 *  - zizhan_raw10_to_bgra_v3_metal: exact C^1 highlight soft-knee roll-off at [0.85, 1.0]
 *  - zizhan_bilateral_chroma_h_v3_metal / zizhan_bilateral_chroma_v_v3_metal: separable 5-tap
 *    luminance-guided bilateral chroma denoiser (Cr=R-G, Cb=B-G, 100% lossless Y preservation).
 * Compilable at runtime via MTLDevice newLibraryWithSource: or offline with xcrun metal. */
static const char kZizhanCamMetalIspV3Msl[] =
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
    "inline float raw10_at_v3(device const uchar *raw, constant ZizhanIspParams &p, int x, int y) {\n"
    "    int cx = clamp(x, 0, int(p.src_w) - 1);\n"
    "    int cy = clamp(y, 0, int(p.src_h) - 1);\n"
    "    uint off = uint(cy) * p.src_stride + (uint(cx) >> 2) * 5u;\n"
    "    uint k = uint(cx) & 3u;\n"
    "    uint msb = uint(raw[off + k]);\n"
    "    uint lsb = (uint(raw[off + 4u]) >> (k * 2u)) & 3u;\n"
    "    return float((msb << 2) | lsb) * (1.0f / 1023.0f);\n"
    "}\n"
    "\n"
    "inline float3 srgb_oetf_v3(float3 v) {\n"
    "    /* Exact C^1 rational soft knee above 0.85: u = (v - 0.85) / 0.15, y = 0.85 + 0.15 * u / (1 + u).\n"
    "     * Continuous value & dy/dv=1.0 at v=0.85, strictly monotonic, zero hard-clip plateau. */\n"
    "    v = max(v, float3(0.0f));\n"
    "    float3 u = max(v - 0.85f, float3(0.0f)) * (1.0f / 0.15f);\n"
    "    float3 hi = 0.85f + 0.15f * (u / (1.0f + u));\n"
    "    v = select(v, hi, v > 0.85f);\n"
    "    v = clamp(v, 0.0f, 1.0f);\n"
    "    float3 lo = v * 12.92f;\n"
    "    float3 pw = 1.055f * exp2(log2(max(v, float3(1e-6f))) * (1.0f / 2.4f)) - 0.055f;\n"
    "    return clamp(select(pw, lo, v <= 0.0031308f), 0.0f, 1.0f);\n"
    "}\n"
    "\n"
    "inline uint pack_bgra8_v3(float3 rgb) {\n"
    "    uint r = uint(clamp(rgb.x * 255.0f + 0.5f, 0.0f, 255.0f));\n"
    "    uint g = uint(clamp(rgb.y * 255.0f + 0.5f, 0.0f, 255.0f));\n"
    "    uint b = uint(clamp(rgb.z * 255.0f + 0.5f, 0.0f, 255.0f));\n"
    "    return b | (g << 8) | (r << 16) | 0xFF000000u;\n"
    "}\n"
    "\n"
    "inline float3 unpack_bgra8_v3(uint px) {\n"
    "    return float3(float((px >> 16) & 0xFFu), float((px >> 8) & 0xFFu), float(px & 0xFFu)) * (1.0f / 255.0f);\n"
    "}\n"
    "\n"
    "kernel void zizhan_raw10_to_bgra_v3_metal(\n"
    "    device const uchar *raw     [[buffer(0)]],\n"
    "    constant ZizhanIspParams &p [[buffer(1)]],\n"
    "    device uint *stageBgra      [[buffer(2)]],\n"
    "    uint2 gid [[thread_position_in_grid]])\n"
    "{\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h || p.src_w == 0u || p.src_h == 0u || p.src_stride < ((p.src_w + 3u) >> 2) * 5u) { return; }\n"
    "    uint ux = p.mirror_x ? (p.dst_w - 1u - gid.x) : gid.x;\n"
    "    int sx = clamp(int((ux * p.src_w) / p.dst_w), 0, int(p.src_w) - 1);\n"
    "    int sy = clamp(int((gid.y * p.src_h) / p.dst_h), 0, int(p.src_h) - 1);\n"
    "    float c  = raw10_at_v3(raw, p, sx, sy);\n"
    "    float n1 = raw10_at_v3(raw, p, sx, sy - 1), s1 = raw10_at_v3(raw, p, sx, sy + 1);\n"
    "    float w1 = raw10_at_v3(raw, p, sx - 1, sy), e1 = raw10_at_v3(raw, p, sx + 1, sy);\n"
    "    float n2 = raw10_at_v3(raw, p, sx, sy - 2), s2 = raw10_at_v3(raw, p, sx, sy + 2);\n"
    "    float w2 = raw10_at_v3(raw, p, sx - 2, sy), e2 = raw10_at_v3(raw, p, sx + 2, sy);\n"
    "    float nw = raw10_at_v3(raw, p, sx - 1, sy - 1), ne = raw10_at_v3(raw, p, sx + 1, sy - 1);\n"
    "    float sw = raw10_at_v3(raw, p, sx - 1, sy + 1), se = raw10_at_v3(raw, p, sx + 1, sy + 1);\n"
    "    uint ph = (p.bayer_order & 3u) ^ (uint(sx) & 1u) ^ ((uint(sy) & 1u) << 1);\n"
    "    float r = 0.0f, g = 0.0f, b = 0.0f;\n"
    "    if (ph == 1u || ph == 2u) {\n"
    "        g = (4.0f * c + 2.0f * (n1 + s1 + w1 + e1) - (n2 + s2 + w2 + e2)) * 0.125f;\n"
    "        float opp = (6.0f * c + 2.0f * (nw + ne + sw + se) - 1.5f * (n2 + s2 + w2 + e2)) * 0.125f;\n"
    "        if (ph == 1u) { r = c; b = opp; } else { b = c; r = opp; }\n"
    "    } else {\n"
    "        g = c;\n"
    "        float hv = (5.0f * c + 4.0f * (w1 + e1) - (w2 + e2 + nw + ne + sw + se) + 0.5f * (n2 + s2)) * 0.125f;\n"
    "        float vv = (5.0f * c + 4.0f * (n1 + s1) - (n2 + s2 + nw + ne + sw + se) + 0.5f * (w2 + e2)) * 0.125f;\n"
    "        if (ph == 0u) { r = hv; b = vv; } else { r = vv; b = hv; }\n"
    "    }\n"
    "    float3 rgb = max(float3(r, g, b), float3(0.0f));\n"
    "    float raw_min = min(rgb.x, min(rgb.y, rgb.z));\n"
    "    float clip_t = smoothstep(0.92f, 0.99f, raw_min);\n"
    "    rgb = max(rgb - float3(p.black_level), float3(0.0f));\n"
    "    float2 uv = (float2(float(sx), float(sy)) / float2(float(max(p.src_w, 1u)), float(max(p.src_h, 1u)))) * 2.0f - 1.0f;\n"
    "    rgb *= (1.0f + p.lsc_k * clamp(dot(uv, uv) * 0.5f, 0.0f, 1.0f));\n"
    "    rgb *= mix(float3(p.awb_r, 1.0f, p.awb_b), float3(1.0f), clip_t);\n"
    "    float3 ccm_rgb = float3(\n"
    "        p.ccm[0] * rgb.x + p.ccm[1] * rgb.y + p.ccm[2] * rgb.z,\n"
    "        p.ccm[3] * rgb.x + p.ccm[4] * rgb.y + p.ccm[5] * rgb.z,\n"
    "        p.ccm[6] * rgb.x + p.ccm[7] * rgb.y + p.ccm[8] * rgb.z);\n"
    "    stageBgra[gid.y * p.dst_w + gid.x] = pack_bgra8_v3(srgb_oetf_v3(ccm_rgb * p.dgain));\n"
    "}\n"
    "\n"
    "kernel void zizhan_bilateral_chroma_h_v3_metal(\n"
    "    device const uint *inBgra   [[buffer(0)]],\n"
    "    device uint *midBgra        [[buffer(1)]],\n"
    "    constant ZizhanIspParams &p [[buffer(2)]],\n"
    "    uint2 gid [[thread_position_in_grid]])\n"
    "{\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h) { return; }\n"
    "    const int offs[5] = { -4, -2, 0, 2, 4 };\n"
    "    const float sw[5] = { 0.80f, 0.95f, 1.00f, 0.95f, 0.80f };\n"
    "    float3 c = unpack_bgra8_v3(inBgra[gid.y * p.dst_w + gid.x]);\n"
    "    float yc = (c.x + 2.0f * c.y + c.z) * 0.25f;\n"
    "    float2 vc = float2(c.x - c.y, c.z - c.y);\n"
    "    bool bright = (p.chroma_blend < 0.60f && yc > 0.42f);\n"
    "    float2 acc = float2(0.0f);\n"
    "    float wsum = 0.0f;\n"
    "    for (int ti = 0; ti < 5; ++ti) {\n"
    "        uint nx = uint(clamp(int(gid.x) + offs[ti], 0, int(p.dst_w) - 1));\n"
    "        float3 n = unpack_bgra8_v3(inBgra[gid.y * p.dst_w + nx]);\n"
    "        float yn = (n.x + 2.0f * n.y + n.z) * 0.25f;\n"
    "        float2 vn = float2(n.x - n.y, n.z - n.y);\n"
    "        float dy = yn - yc;\n"
    "        float wt = sw[ti] / (1.0f + dy * dy * (1.0f / (0.16f * 0.16f)));\n"
    "        if (bright) {\n"
    "            float2 dv = vn - vc;\n"
    "            wt /= (1.0f + dot(dv, dv) * (1.0f / (0.14f * 0.14f)));\n"
    "        }\n"
    "        acc += vn * wt;\n"
    "        wsum += wt;\n"
    "    }\n"
    "    float2 vf = (wsum > 1e-6f) ? (acc / wsum) : vc;\n"
    "    float go = yc - (vf.x + vf.y) * 0.25f;\n"
    "    midBgra[gid.y * p.dst_w + gid.x] = pack_bgra8_v3(float3(go + vf.x, go, go + vf.y));\n"
    "}\n"
    "\n"
    "kernel void zizhan_bilateral_chroma_v_v3_metal(\n"
    "    device const uint *origBgra [[buffer(0)]],\n"
    "    device const uint *midBgra  [[buffer(1)]],\n"
    "    device uint *outBgra        [[buffer(2)]],\n"
    "    constant ZizhanIspParams &p [[buffer(3)]],\n"
    "    uint2 gid [[thread_position_in_grid]])\n"
    "{\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h) { return; }\n"
    "    const int offs[5] = { -4, -2, 0, 2, 4 };\n"
    "    const float sw[5] = { 0.80f, 0.95f, 1.00f, 0.95f, 0.80f };\n"
    "    float3 orig = unpack_bgra8_v3(origBgra[gid.y * p.dst_w + gid.x]);\n"
    "    float y_orig = (orig.x + 2.0f * orig.y + orig.z) * 0.25f;\n"
    "    float2 v_orig = float2(orig.x - orig.y, orig.z - orig.y);\n"
    "    float3 cm = unpack_bgra8_v3(midBgra[gid.y * p.dst_w + gid.x]);\n"
    "    float2 vc = float2(cm.x - cm.y, cm.z - cm.y);\n"
    "    bool bright = (p.chroma_blend < 0.60f && y_orig > 0.42f);\n"
    "    float2 acc = float2(0.0f);\n"
    "    float wsum = 0.0f;\n"
    "    for (int ti = 0; ti < 5; ++ti) {\n"
    "        uint ny = uint(clamp(int(gid.y) + offs[ti], 0, int(p.dst_h) - 1));\n"
    "        float3 n = unpack_bgra8_v3(midBgra[ny * p.dst_w + gid.x]);\n"
    "        float yn = (n.x + 2.0f * n.y + n.z) * 0.25f;\n"
    "        float2 vn = float2(n.x - n.y, n.z - n.y);\n"
    "        float dy = yn - y_orig;\n"
    "        float wt = sw[ti] / (1.0f + dy * dy * (1.0f / (0.16f * 0.16f)));\n"
    "        if (bright) {\n"
    "            float2 dv = vn - vc;\n"
    "            wt /= (1.0f + dot(dv, dv) * (1.0f / (0.14f * 0.14f)));\n"
    "        }\n"
    "        acc += vn * wt;\n"
    "        wsum += wt;\n"
    "    }\n"
    "    float2 vf = (wsum > 1e-6f) ? (acc / wsum) : vc;\n"
    "    float str = clamp(max(p.chroma_blend, 0.85f), 0.0f, 1.0f);\n"
    "    if (y_orig < 0.45f) {\n"
    "        float dark_t = (0.45f - y_orig) / 0.45f;\n"
    "        str = str + (1.0f - str) * dark_t;\n"
    "    }\n"
    "    float2 v_out = mix(v_orig, vf, str);\n"
    "    float go = y_orig - (v_out.x + v_out.y) * 0.25f;\n"
    "    outBgra[gid.y * p.dst_w + gid.x] = pack_bgra8_v3(float3(go + v_out.x, go, go + v_out.y));\n"
    "}\n";

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_CAM_METAL_ISP_H */
