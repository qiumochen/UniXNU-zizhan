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
 *  - sharp_k in {0.3125 (<2x), 0.1875 (<4x), 0.0 (>=4x)}: Y-only unsharp mask at low/mid ISO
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
    if (gain < 512u) {
        sharp_k = 5.0f / 16.0f;
    } else if (gain < 1024u) {
        sharp_k = 3.0f / 16.0f;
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
    "/* 0=R, 1=Gr (G on R row), 2=Gb (G on B row), 3=B */\n"
    "inline uint cfa_site(uint order, int x, int y) {\n"
    "    uint ph = (order & 3u) ^ (uint(x) & 1u) ^ ((uint(y) & 1u) << 1);\n"
    "    if (ph == 1u) return 0u; /* RGGB origin -> R */\n"
    "    if (ph == 2u) return 3u; /* BGGR origin -> B */\n"
    "    if (ph == 0u) return 1u; /* GRBG origin -> Gr */\n"
    "    return 2u;               /* GBRG origin -> Gb */\n"
    "}\n"
    "\n"
    "/* Malvar-He-Cutler 5x5 gradient-corrected linear demosaic */\n"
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
    "    /* Soft-shoulder highlight roll-off above 0.85 prevents clipped pastel artifacts */\n"
    "    v = max(v, float3(0.0f));\n"
    "    float3 hi = 0.85f + 0.15f * tanh((v - 0.85f) * 4.0f);\n"
    "    v = select(v, hi, v > 0.85f);\n"
    "    v = clamp(v, 0.0f, 1.0f);\n"
    "    float3 lo = v * 12.92f;\n"
    "    float3 pw = 1.055f * pow(max(v, float3(1e-6f)), float3(1.0f / 2.4f)) - 0.055f;\n"
    "    return clamp(select(pw, lo, v <= 0.0031308f), 0.0f, 1.0f);\n"
    "}\n"
    "\n"
    "inline int2 map_rot_coord(constant ZizhanIspParams &p, float rx, float ry) {\n"
    "    int sx = int(rx), sy = int(ry);\n"
    "    if (p.rot_cw_deg == 90u) {\n"
    "        sx = int(ry);\n"
    "        sy = int(p.src_h) - 1 - int(rx);\n"
    "    } else if (p.rot_cw_deg == 180u) {\n"
    "        sx = int(p.src_w) - 1 - int(rx);\n"
    "        sy = int(p.src_h) - 1 - int(ry);\n"
    "    } else if (p.rot_cw_deg == 270u) {\n"
    "        sx = int(p.src_w) - 1 - int(ry);\n"
    "        sy = int(rx);\n"
    "    }\n"
    "    return int2(sx, sy);\n"
    "}\n"
    "\n"
    "kernel void zizhan_raw10_to_bgra_metal(\n"
    "    device const uchar *raw         [[buffer(0)]],\n"
    "    constant ZizhanIspParams &p     [[buffer(1)]],\n"
    "    texture2d<half, access::write> outTex [[texture(0)]],\n"
    "    uint2 gid [[thread_position_in_grid]])\n"
    "{\n"
    "    if (gid.x >= p.dst_w || gid.y >= p.dst_h || p.src_w == 0u || p.src_h == 0u || p.src_stride < ((p.src_w + 3u) >> 2) * 5u) { return; }\n"
    "    uint ux = p.mirror_x ? (p.dst_w - 1u - gid.x) : gid.x;\n"
    "    uint uy = gid.y;\n"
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
    "    int2 sc = map_rot_coord(p, rx, ry);\n"
    "    int sx = sc.x, sy = sc.y;\n"
    "\n"
    "    /* OBS-11 / DU-14: Adaptive 2x2 linear-domain box supersampling when downscaling >= 1.5x\n"
    "     * (IMX766 2048x1536 -> 960x720 at 1.6x..2.13x, IMX596 1920x1080 -> 960x720 at 1.5x..2.0x).\n"
    "     * Eliminates nearest-neighbor text aliasing/moire and boosts SNR by +6 dB with zero cost at 1x. */\n"
    "    float3 rgb;\n"
    "    if (step_x >= 1.5f || step_y >= 1.5f) {\n"
    "        float ox = max(step_x * 0.25f, 0.5f);\n"
    "        float oy = max(step_y * 0.25f, 0.5f);\n"
    "        int2 s00 = map_rot_coord(p, rx - ox, ry - oy);\n"
    "        int2 s10 = map_rot_coord(p, rx + ox, ry - oy);\n"
    "        int2 s01 = map_rot_coord(p, rx - ox, ry + oy);\n"
    "        int2 s11 = map_rot_coord(p, rx + ox, ry + oy);\n"
    "        rgb = (demosaic_mhc(raw, p, s00.x, s00.y) +\n"
    "               demosaic_mhc(raw, p, s10.x, s10.y) +\n"
    "               demosaic_mhc(raw, p, s01.x, s01.y) +\n"
    "               demosaic_mhc(raw, p, s11.x, s11.y)) * 0.25f;\n"
    "    } else {\n"
    "        rgb = demosaic_mhc(raw, p, sx, sy);\n"
    "    }\n"
    "    /* DU-778 (DU-751): Pre-AWB 10-bit ADC saturation highlight desaturation.\n"
    "     * When all three raw channels approach 10-bit full-well clip (>= 0.92), chromaticity is\n"
    "     * physically lost; smoothly relax AWB gains toward 1.0 so clipped highlights stay pure\n"
    "     * white (clipC <= 0.01) instead of turning magenta under high R/B AWB gains. */\n"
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
    "    float3 out_rgb = srgb_oetf(ccm_rgb * p.dgain);\n"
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
    "    float3 m = sum * (1.0f / 9.0f);\n"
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
    "    float3 out_rgb = clamp(float3(y_out) + chroma_out, 0.0f, 1.0f);\n"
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
