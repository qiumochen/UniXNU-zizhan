/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Track 3 (CAM-02): Shared kernel/userland camera streaming frame header, real-time closed-loop
 * Auto-Exposure (AE) & Gray-World Auto-White-Balance (AWB) + sRGB gamma RAW10->BGRA8888 soft-ISP,
 * and opt-in ISO QR test overlay (zero OS headers; host-tested under ASan/UBSan). */
#ifndef ZIZHAN_CAM_PROTO_H
#define ZIZHAN_CAM_PROTO_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZIZHAN_CAM_MAGIC              = 0x5a43414du, /* 'ZCAM' */
    ZIZHAN_CAM_VERSION            = 1u,
    ZIZHAN_CAM_CMD_QUERY          = -1,
    ZIZHAN_CAM_CMD_OFF            = 0,
    ZIZHAN_CAM_CMD_BACK           = 1, /* 1x Main IMX766 50MP (with resilient OV13B10 fallback) */
    ZIZHAN_CAM_CMD_FRONT          = 2, /* Front IMX596 selfie */
    ZIZHAN_CAM_CMD_BACK_QR        = 3, /* 1x Main / Ultra live optical + corner ISO QR badge */
    ZIZHAN_CAM_CMD_ULTRA          = 4, /* 0.6x Rear Ultra-Wide OV13B10 */
    ZIZHAN_CAM_CMD_AF             = 5, /* Trigger closed-loop DW9800V VCM autofocus sweep */
    ZIZHAN_CAM_CMD_HAPTIC_BASE    = 0x100, /* 0x101..0x107 -> PM8350B LRA haptic patterns 1..7 */
    ZIZHAN_CAM_CMD_AUDIO_SPEAKER  = 0x200, /* Dual CS35L41 stereo speaker mode */
    ZIZHAN_CAM_CMD_AUDIO_RECEIVER = 0x201, /* Top CS35L41 0x40 earpiece receiver mode (-12 dB) */
    ZIZHAN_CAM_CMD_RAW10_OFF      = 0x300, /* Deliver kernel CPU SoftISP v2 BGRA8888 (default) */
    ZIZHAN_CAM_CMD_RAW10_ON       = 0x301, /* Deliver <=2.64 MiB packed MIPI RAW10 (OV13B10/IMX596) */
    ZIZHAN_CAM_CMD_RAW10_XL       = 0x302, /* Deliver <=4 MiB packed MIPI RAW10 (IMX766 2048x1536 Metal ISP) */
    ZIZHAN_CAM_OUT_W              = 960u,
    ZIZHAN_CAM_OUT_H              = 720u,
    ZIZHAN_CAM_OUT_STRIDE         = 960u * 4u,
    ZIZHAN_CAM_OUT_BYTES          = 960u * 720u * 4u, /* 2,764,800 bytes BGRA8888 */
    ZIZHAN_CAM_TOTAL_BYTES        = 64u + (960u * 720u * 4u),
    ZIZHAN_CAM_RAW10_XL_BYTES     = 4u * 1024u * 1024u, /* 4,194,304 bytes (>= IMX766 3,932,160 B) */
    ZIZHAN_CAM_TOTAL_XL_BYTES     = 64u + (4u * 1024u * 1024u)
};

/* Maximum RAW10 payload allowed for a given negotiated raw10_mode (0=off, 1=legacy 2.64 MiB, 2=XL 4 MiB). */
static inline size_t zizhan_cam_raw10_max_payload(int raw10_mode) {
    if (raw10_mode >= 2) {
        return (size_t)ZIZHAN_CAM_RAW10_XL_BYTES;
    }
    if (raw10_mode == 1) {
        return (size_t)ZIZHAN_CAM_OUT_BYTES;
    }
    return 0u;
}

/* Exact total snapshot size (header + payload) published in a frame pool slot. */
static inline size_t zizhan_cam_slot_total_bytes(int use_raw10, size_t raw_frame_bytes) {
    if (use_raw10) {
        if (raw_frame_bytes == 0u || raw_frame_bytes > (size_t)ZIZHAN_CAM_RAW10_XL_BYTES) {
            return (size_t)ZIZHAN_CAM_TOTAL_BYTES;
        }
        return 64u + raw_frame_bytes;
    }
    return (size_t)ZIZHAN_CAM_TOTAL_BYTES;
}

enum {
    ZIZHAN_CAM_FLAG_OPTICAL     = (1u << 0),
    ZIZHAN_CAM_FLAG_QR_STAMP    = (1u << 1),
    ZIZHAN_CAM_FLAG_FALLBACK    = (1u << 2),
    ZIZHAN_CAM_FLAG_MAIN_IMX766 = (1u << 3),
    ZIZHAN_CAM_FLAG_AF_LOCKED   = (1u << 4),
    ZIZHAN_CAM_FLAG_RAW10       = (1u << 5)  /* payload is MIPI RAW10; reserved[0..9] carries ISP meta */
};

typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t sensor_pos;     /* 1 = back 1x, 2 = front, 4 = back 0.6x ultra */
    uint16_t width;
    uint16_t height;
    uint32_t stride;         /* width * 4 (BGRA8888, little-endian B,G,R,A) */
    uint32_t seq;            /* monotonically increasing frame index */
    uint32_t exposure_lines; /* current sensor coarse integration lines */
    uint32_t analog_gain_q8; /* current sensor analog gain (256 = 1.0x) */
    uint16_t awb_r_q8;       /* Gray-World red gain (256 = 1.0x) */
    uint16_t awb_b_q8;       /* Gray-World blue gain (256 = 1.0x) */
    uint16_t mean_raw10;     /* 0..1023 pre-gamma Bayer mean */
    uint16_t mean_luma8;     /* 0..255 post-ISP BGRA luma mean */
    uint16_t flags;
    uint16_t af_dac;         /* current DW9800V 10-bit VCM DAC code (0 if fixed-focus) */
    uint64_t timestamp_ns;
    uint8_t  reserved[16];
} ZizhanCamFrameHeader;

/* Strict RAW10_XL / BGRA frame header validator (defends against truncated reads,
 * non-4-aligned RAW10 widths, uint16 stride truncation on CPU fallback, and OOB payloads). */
static inline int zizhan_cam_validate_frame_header(const ZizhanCamFrameHeader *hdr,
                                                   size_t got_bytes,
                                                   int expected_pos) {
    if (!hdr || got_bytes < sizeof(ZizhanCamFrameHeader) + 64u) {
        return 0;
    }
    if (hdr->magic != ZIZHAN_CAM_MAGIC || hdr->version != ZIZHAN_CAM_VERSION || hdr->seq == 0u) {
        return 0;
    }
    if (expected_pos != 0 && hdr->sensor_pos != (uint16_t)expected_pos) {
        return 0;
    }
    if (hdr->width < 16u || hdr->width > 4096u || hdr->height < 16u || hdr->height > 3072u) {
        return 0;
    }
    const int is_raw10 = (hdr->flags & ZIZHAN_CAM_FLAG_RAW10) != 0u;
    uint32_t min_stride = 0u;
    size_t max_payload = (size_t)ZIZHAN_CAM_OUT_BYTES;
    if (is_raw10) {
        if ((hdr->width % 4u) != 0u || hdr->stride > 65535u) {
            return 0;
        }
        min_stride = ((uint32_t)hdr->width / 4u) * 5u;
        max_payload = (size_t)ZIZHAN_CAM_RAW10_XL_BYTES;
    } else {
        min_stride = (uint32_t)hdr->width * 4u;
    }
    if (min_stride == 0u || hdr->stride < min_stride) {
        return 0;
    }
    const uint64_t payload = (uint64_t)hdr->stride * (uint64_t)hdr->height;
    if (payload == 0ull || payload > (uint64_t)max_payload) {
        return 0;
    }
    if ((uint64_t)sizeof(ZizhanCamFrameHeader) + payload > (uint64_t)got_bytes) {
        return 0;
    }
    return 1;
}

/* Determine whether a cached preview frame matches the active lens and is fresh enough
 * to satisfy a shutter capture when the live kernel sysctl transiently overlaps a transition. */
static inline int zizhan_cam_photo_cache_is_fresh(int cached_pos,
                                                  int expected_pos,
                                                  uint64_t cached_ns,
                                                  uint64_t now_ns,
                                                  uint64_t max_age_ns) {
    if (cached_pos <= 0 || cached_ns == 0ull || now_ns < cached_ns) {
        return 0;
    }
    if (expected_pos > 0 && cached_pos != expected_pos) {
        return 0;
    }
    return ((now_ns - cached_ns) <= max_age_ns) ? 1 : 0;
}

/* Decide RAW10 negotiation fallback command: XL (4 MiB) -> legacy ON (2.64 MiB) -> OFF (CPU). */
static inline int zizhan_cam_raw10_negotiation_mode(int allow_raw10,
                                                    int xl_ctl_rc,
                                                    int on_ctl_rc) {
    if (!allow_raw10) {
        return 0;
    }
    if (xl_ctl_rc == 0) {
        return 2;
    }
    if (on_ctl_rc == 0) {
        return 1;
    }
    return 0;
}

typedef struct {
    uint32_t exposure_lines;
    uint32_t min_lines;
    uint32_t max_lines;
    uint32_t gain_q8;        /* 256 = 1.0x .. 4096 = 16.0x */
    uint32_t min_gain_q8;
    uint32_t max_gain_q8;
    uint16_t target_raw10;   /* target optical signal above black_level (default 150) */
    uint16_t black_level;    /* sensor black pedestal (64 on 10-bit = 0x40) */
} ZizhanCamAeState;

static inline void zizhan_cam_ae_init(ZizhanCamAeState *ae, uint32_t init_lines, uint32_t max_lines,
                                      uint32_t init_gain_q8, uint32_t max_gain_q8) {
    if (!ae) return;
    ae->exposure_lines = init_lines ? init_lines : 800u;
    ae->min_lines      = 16u;
    ae->max_lines      = max_lines >= 64u ? max_lines : 1580u;
    ae->gain_q8        = init_gain_q8 >= 256u ? init_gain_q8 : 512u;
    ae->min_gain_q8    = 256u;
    ae->max_gain_q8    = max_gain_q8 >= 256u ? max_gain_q8 : 3968u;
    ae->target_raw10   = 160u;
    ae->black_level    = 64u;
}

/* Damped proportional AE step: adjusts exposure lines first (flicker-friendly smooth ramp),
 * then analog gain when exposure reaches max_lines. Returns 1 if sensor regs should update. */
static inline int zizhan_cam_ae_step(ZizhanCamAeState *ae, uint16_t measured_mean10) {
    if (!ae) return 0;
    const int32_t sig = (measured_mean10 > ae->black_level)
                        ? (int32_t)(measured_mean10 - ae->black_level) : 1;
    const int32_t tgt = (ae->target_raw10 > 16u) ? (int32_t)ae->target_raw10 : 160;
    /* Deadband +-15% around target to avoid hunting */
    if (sig * 100 >= tgt * 85 && sig * 100 <= tgt * 115) return 0;

    /* Clamp per-step ratio: allow fast 0.50x pull-down on severe highlight overexposure
     * (sig >= 3x target, e.g. stepping into bright sunlight on large-sensor IMX766) while
     * keeping damped 50%-blend [0.75x..1.50x] ramp for normal/low-light scenes (zero hunting). */
    uint32_t ratio_q8 = (uint32_t)((tgt * 256) / (sig > 4 ? sig : 4));
    if (sig >= tgt * 3) {
        ratio_q8 = 128u;
    } else {
        if (ratio_q8 < 128u) { ratio_q8 = 128u; }
        if (ratio_q8 > 512u) { ratio_q8 = 512u; }
        /* Damped blend: 50% current + 50% desired */
        ratio_q8 = (256u + ratio_q8) / 2u;
    }

    const uint64_t cur_ev = (uint64_t)ae->exposure_lines * (uint64_t)ae->gain_q8;
    uint64_t new_ev = (cur_ev * ratio_q8) >> 8;
    const uint64_t min_ev = (uint64_t)ae->min_lines * (uint64_t)ae->min_gain_q8;
    const uint64_t max_ev = (uint64_t)ae->max_lines * (uint64_t)ae->max_gain_q8;
    if (new_ev < min_ev) new_ev = min_ev;
    if (new_ev > max_ev) new_ev = max_ev;

    uint32_t next_lines = (uint32_t)(new_ev / ae->min_gain_q8);
    uint32_t next_gain  = ae->min_gain_q8;
    if (next_lines > ae->max_lines) {
        next_lines = ae->max_lines;
        next_gain  = (uint32_t)(new_ev / next_lines);
        if (next_gain < ae->min_gain_q8) next_gain = ae->min_gain_q8;
        if (next_gain > ae->max_gain_q8) next_gain = ae->max_gain_q8;
    } else if (next_lines < ae->min_lines) {
        next_lines = ae->min_lines;
    }

    const int changed = (next_lines != ae->exposure_lines) || (next_gain != ae->gain_q8);
    ae->exposure_lines = next_lines;
    ae->gain_q8        = next_gain;
    return changed;
}

/* F-05 / CAM-04: Gray-World AWB gain range. Raw CMOS Bayer data behind an IR-cut filter needs
 * roughly 1.6x..2.6x red/blue gain in daylight and up to ~3x blue gain under warm indoor light.
 * The former 0.55x..1.8x clamp could not neutralise that raw green bias, so indoor frames stayed
 * green. Q8: 128 = 0.5x .. 1024 = 4.0x. */
enum {
    ZIZHAN_CAM_AWB_MIN_Q8 = 128u,
    ZIZHAN_CAM_AWB_MAX_Q8 = 1024u
};

/* Per-sensor neutral prior used when a frame has too little signal for Gray-World statistics
 * (dark rooms, lens covered). Falling back to 1.0x/1.0x renders raw sensor data, which is green.
 * These are typical D50 raw gains for RGB Bayer CMOS modules and are a documented assumption
 * until per-module OTP/Chromatix calibration is wired in; Gray-World replaces them as soon as the
 * scene carries usable signal. */
static inline void zizhan_cam_awb_prior(int hw_pos, uint16_t *r_q8_out, uint16_t *b_q8_out)
{
    uint16_t rq = 480u, bq = 420u;          /* OV13B10 ultra-wide (hw_pos 4) */
    if (hw_pos == 1 || hw_pos == 2) {       /* Sony IMX766 main / IMX596 front */
        rq = 500u;
        bq = 440u;
    }
    if (r_q8_out) { *r_q8_out = rq; }
    if (b_q8_out) { *b_q8_out = bq; }
}

/* Gray-World AWB with an explicit prior for low-signal frames. */
static inline void zizhan_cam_awb_gains_prior(uint16_t mean_r, uint16_t mean_g, uint16_t mean_b,
                                              uint16_t black_level, uint16_t prior_r_q8, uint16_t prior_b_q8,
                                              uint16_t *r_q8_out, uint16_t *b_q8_out) {
    const int32_t r = (int32_t)mean_r - (int32_t)black_level;
    const int32_t g = (int32_t)mean_g - (int32_t)black_level;
    const int32_t b = (int32_t)mean_b - (int32_t)black_level;
    uint32_t rq = prior_r_q8 ? prior_r_q8 : 256u;
    uint32_t bq = prior_b_q8 ? prior_b_q8 : 256u;
    /* Require >= 24 raw10 counts above pedestal (dark readout noise keeps prior) and reject
     * ADC-saturated frames (mean_g >= 960, where R=G=B=1023 would pull gains to 1.0x green cast). */
    if (mean_g < 960u && g >= 24 && r >= 6 && b >= 6) {
        rq = (uint32_t)((g * 256) / r);
        bq = (uint32_t)((g * 256) / b);
    }
    if (rq < ZIZHAN_CAM_AWB_MIN_Q8) { rq = ZIZHAN_CAM_AWB_MIN_Q8; }
    if (rq > ZIZHAN_CAM_AWB_MAX_Q8) { rq = ZIZHAN_CAM_AWB_MAX_Q8; }
    if (bq < ZIZHAN_CAM_AWB_MIN_Q8) { bq = ZIZHAN_CAM_AWB_MIN_Q8; }
    if (bq > ZIZHAN_CAM_AWB_MAX_Q8) { bq = ZIZHAN_CAM_AWB_MAX_Q8; }
    if (r_q8_out) { *r_q8_out = (uint16_t)rq; }
    if (b_q8_out) { *b_q8_out = (uint16_t)bq; }
}

/* Planckian locus AWB clamp: keeps (r_q8, b_q8) within realistic CMOS daylight..tungsten bounds
 * so strongly colored subjects (warm wood, red magnets, dim rooms) cannot pull the frame into
 * extreme green/yellow or magenta casts. Preserves neutral grays verbatim. */
static inline void zizhan_cam_awb_clamp_locus(int hw_pos, uint16_t *r_q8_io, uint16_t *b_q8_io)
{
    if (!r_q8_io || !b_q8_io) { return; }
    uint32_t rq = *r_q8_io;
    uint32_t bq = *b_q8_io;
    uint16_t pr = 480u, pb = 420u;
    zizhan_cam_awb_prior(hw_pos, &pr, &pb);
    /* Clamp individual gains around realistic CMOS IR-cut range [0.95x .. 3.25x] */
    if (rq < 244u) { rq = 244u; }
    if (rq > 832u) { rq = 832u; }
    if (bq < 244u) { bq = 244u; }
    if (bq > 832u) { bq = 832u; }
    /* Planckian hyperbola invariant: r_gain * b_gain stays near prior_r * prior_b (+/- 40%).
     * Under tungsten light b_gain rises as r_gain falls; under shade r_gain rises as b_gain falls. */
    const uint32_t prod_ref = ((uint32_t)pr * (uint32_t)pb) >> 8;
    const uint32_t prod_cur = (rq * bq) >> 8;
    const uint32_t prod_lo = (prod_ref * 62u) / 100u;
    const uint32_t prod_hi = (prod_ref * 145u) / 100u;
    if (prod_cur > 0u && prod_cur < prod_lo) {
        /* Pull softly toward locus (50% correction) to prevent green drift on foliage/dark walls */
        const uint32_t boost_q8 = 256u + ((prod_lo - prod_cur) * 128u) / prod_cur;
        rq = (rq * boost_q8) >> 8;
        bq = (bq * boost_q8) >> 8;
    } else if (prod_cur > prod_hi) {
        const uint32_t cut_q8 = 256u - ((prod_cur - prod_hi) * 128u) / prod_cur;
        rq = (rq * cut_q8) >> 8;
        bq = (bq * cut_q8) >> 8;
    }
    if (rq < 244u) { rq = 244u; }
    if (rq > 832u) { rq = 832u; }
    if (bq < 244u) { bq = 244u; }
    if (bq > 832u) { bq = 832u; }
    *r_q8_io = (uint16_t)rq;
    *b_q8_io = (uint16_t)bq;
}

/* Xiaomi MIX Fold 2 (zizhan) factory-calibrated per-sensor dual-CT 3x3 sRGB CCMs (Q8, each row
 * sums strictly to 256 so neutral gray stays exact). Derived from stock Android CamX Chromatix
 * cc13_ife_v2 tables for OV13B10 (0.6x), IMX596 (front), and IMX766 (1x main), smoothly blended
 * between Daylight (D65) and Warm Indoor (TL84/A) according to the AWB R/B gain ratio. */
static inline void zizhan_cam_sensor_ccm_q8(int hw_pos, uint16_t awb_r_q8, uint16_t awb_b_q8,
                                            int32_t out_ccm[9])
{
    static const int32_t kOv13b10Day[9] = { 422, -189,  23,  -58, 334, -20,  -32, -201, 489 };
    static const int32_t kOv13b10Warm[9] = { 435, -206,  27,  -60, 351, -35,  -16, -164, 436 };
    static const int32_t kImx596Day[9] = { 432, -201,  25,  -87, 341,   2,  -31, -208, 495 };
    static const int32_t kImx596Warm[9] = { 429, -138, -35,  -66, 379, -57,    1, -187, 442 };
    static const int32_t kImx766Day[9] = { 426, -150, -20,  -84, 377, -37,  -18, -179, 453 };
    static const int32_t kImx766Warm[9] = { 396, -111, -29,  -74, 370, -40,   -8, -133, 397 };

    const int32_t *c_day = kOv13b10Day;
    const int32_t *c_warm = kOv13b10Warm;
    if (hw_pos == 2) {
        c_day = kImx596Day;
        c_warm = kImx596Warm;
    } else if (hw_pos == 1) {
        c_day = kImx766Day;
        c_warm = kImx766Warm;
    }

    /* Warm light pushes awb_b_q8 > awb_r_q8; ratio_q8 = (awb_b * 256) / awb_r.
     * Map ratio_q8 in [224 (cool/D65) .. 352 (warm/A)] -> warm_w in [0 .. 256]. */
    const uint32_t r_safe = (awb_r_q8 > 32u) ? (uint32_t)awb_r_q8 : 256u;
    const uint32_t ratio_q8 = ((uint32_t)awb_b_q8 << 8) / r_safe;
    int32_t warm_w = 0;
    if (ratio_q8 >= 352u) {
        warm_w = 256;
    } else if (ratio_q8 > 224u) {
        warm_w = (int32_t)((ratio_q8 - 224u) * 2u);
    }
    const int32_t day_w = 256 - warm_w;
    for (int i = 0; i < 9; ++i) {
        out_ccm[i] = (c_day[i] * day_w + c_warm[i] * warm_w + 128) >> 8;
    }
    /* Re-normalize each row diagonal so row sum is exact 256 (zero neutral-gray tint). */
    out_ccm[0] = 256 - out_ccm[1] - out_ccm[2];
    out_ccm[4] = 256 - out_ccm[3] - out_ccm[5];
    out_ccm[8] = 256 - out_ccm[6] - out_ccm[7];
}

/* Compatibility wrapper: neutral 1.0x prior (only for callers without sensor identity). */
static inline void zizhan_cam_awb_gains(uint16_t mean_r, uint16_t mean_g, uint16_t mean_b,
                                        uint16_t black_level, uint16_t *r_q8_out, uint16_t *b_q8_out) {
    zizhan_cam_awb_gains_prior(mean_r, mean_g, mean_b, black_level, 256u, 256u, r_q8_out, b_q8_out);
}

/* Fast integer sqrt for gamma ~2.0 (maps 0..65535 -> 0..255, zero FPU in kernel). */
static inline uint8_t zizhan_cam_isqrt16(uint32_t v) {
    if (v >= 65025u) { return 255u; }
    uint32_t res = 0u, bit = 1u << 14;
    while (bit > v) { bit >>= 2; }
    while (bit != 0u) {
        if (v >= res + bit) {
            v -= res + bit;
            res = (res >> 1) + bit;
        } else {
            res >>= 1;
        }
        bit >>= 2;
    }
    return (uint8_t)(res > 255u ? 255u : res);
}

/* Soft-toe gamma curve: replaces sqrt's infinite near-zero slope below v=576 (out=24) with a
 * C^0-matched linear toe (v / 24), cutting dark readout noise amplification near black by up to 12x. */
static inline uint8_t zizhan_cam_tone_u8(uint32_t v) {
    if (v < 576u) {
        return (uint8_t)((v + 12u) / 24u);
    }
    return zizhan_cam_isqrt16(v);
}

/* Bayer order enum: 0=SGRBG10 (OV13B10), 1=SRGGB10 (IMX596/IMX766), 2=SBGGR10, 3=SGBRG10 */
enum {
    ZIZHAN_BAYER_GRBG = 0,
    ZIZHAN_BAYER_RGGB = 1,
    ZIZHAN_BAYER_BGGR = 2,
    ZIZHAN_BAYER_GBRG = 3
};

/* One MIPI RAW10 pixel at any (x, y): 4 pixels share 5 bytes, byte 4 carries the 2 LSBs. */
static inline uint16_t zizhan_cam_raw10_px(const uint8_t *row, uint16_t x)
{
    const uint8_t *g = row + (size_t)(x >> 2) * 5u;
    const unsigned k = x & 3u;
    return (uint16_t)(((uint32_t)g[k] << 2) | ((g[4] >> (k * 2u)) & 3u));
}

/* CFA order seen by a 2x2 window whose origin is (x, y). With the enum above, moving the origin by
 * one column swaps the columns (GRBG<->RGGB, BGGR<->GBRG = order ^ 1) and moving it by one row swaps
 * the rows (GRBG<->BGGR, RGGB<->GBRG = order ^ 2). Getting this phase wrong by one pixel reads R/B
 * sites as G and turns the whole frame green or magenta. */
static inline int zizhan_cam_bayer_phase(int bayer_order, uint32_t x, uint32_t y)
{
    return (bayer_order & 3) ^ (int)(x & 1u) ^ (int)((y & 1u) << 1);
}

/* Decode one 2x2 Bayer window in native sensor coordinates BEFORE any rotation/mirroring.
 * (x, y) may be odd: the CFA phase is derived from the window origin, so R/G/B parity is invariant
 * under 90/180/270 deg transposes, mirrors and odd crop offsets. Caller guarantees x+1 < width
 * and y+1 < height. */
static inline void zizhan_cam_read_window_rgb(
    const uint8_t *raw10, uint16_t src_stride, uint16_t x, uint16_t y,
    int bayer_order, uint16_t *r_out, uint16_t *g_out, uint16_t *b_out)
{
    const uint8_t *row0 = raw10 + (size_t)y * src_stride;
    const uint8_t *row1 = row0 + src_stride;
    const uint16_t p00 = zizhan_cam_raw10_px(row0, x);
    const uint16_t p01 = zizhan_cam_raw10_px(row0, (uint16_t)(x + 1u));
    const uint16_t p10 = zizhan_cam_raw10_px(row1, x);
    const uint16_t p11 = zizhan_cam_raw10_px(row1, (uint16_t)(x + 1u));
    const int order = zizhan_cam_bayer_phase(bayer_order, x, y);
    if (order == ZIZHAN_BAYER_RGGB) {
        *r_out = p00;
        *g_out = (uint16_t)((p01 + p10 + 1u) >> 1);
        *b_out = p11;
    } else if (order == ZIZHAN_BAYER_BGGR) {
        *b_out = p00;
        *g_out = (uint16_t)((p01 + p10 + 1u) >> 1);
        *r_out = p11;
    } else if (order == ZIZHAN_BAYER_GBRG) {
        *g_out = (uint16_t)((p00 + p11 + 1u) >> 1);
        *b_out = p01;
        *r_out = p10;
    } else {
        *g_out = (uint16_t)((p00 + p11 + 1u) >> 1);
        *r_out = p01;
        *b_out = p10;
    }
}

/* Decode one even-aligned 2x2 Bayer quad (qx, qy even); kept for statistics and older callers. */
static inline void zizhan_cam_read_quad_rgb(
    const uint8_t *raw10, uint16_t src_stride, uint16_t qx, uint16_t qy,
    int bayer_order, uint16_t *r_out, uint16_t *g_out, uint16_t *b_out)
{
    zizhan_cam_read_window_rgb(raw10, src_stride, (uint16_t)(qx & ~1u), (uint16_t)(qy & ~1u),
                               bayer_order, r_out, g_out, b_out);
}

/* Spatial Bayer-window neighbourhood filter (4 windows at +/-step) with single-hot-window outlier
 * rejection. step = 2 averages a 4x4 area (anti-aliasing while decimating); step = 1 averages a 3x3
 * area (light high-gain denoise while preserving detail). */
static inline void zizhan_cam_sample_filtered_rgb(
    const uint8_t *raw10, uint16_t eff_w, uint16_t eff_h, uint16_t src_stride,
    uint16_t qx, uint16_t qy, int bayer_order, int spatial_denoise,
    int32_t *r_out, int32_t *g_out, int32_t *b_out)
{
    uint16_t r0, g0, b0;
    zizhan_cam_read_window_rgb(raw10, src_stride, qx, qy, bayer_order, &r0, &g0, &b0);
    if (spatial_denoise <= 0 || eff_w < 8u || eff_h < 8u) {
        *r_out = r0;
        *g_out = g0;
        *b_out = b0;
        return;
    }
    const uint16_t step = (spatial_denoise >= 2) ? 2u : 1u;
    const uint16_t qx1 = (qx + step + 1u < eff_w) ? (uint16_t)(qx + step) : qx;
    const uint16_t qy1 = (qy + step + 1u < eff_h) ? (uint16_t)(qy + step) : qy;
    uint16_t r[4], g[4], b[4];
    r[0] = r0; g[0] = g0; b[0] = b0;
    zizhan_cam_read_window_rgb(raw10, src_stride, qx1, qy,  bayer_order, &r[1], &g[1], &b[1]);
    zizhan_cam_read_window_rgb(raw10, src_stride, qx,  qy1, bayer_order, &r[2], &g[2], &b[2]);
    zizhan_cam_read_window_rgb(raw10, src_stride, qx1, qy1, bayer_order, &r[3], &g[3], &b[3]);

    uint32_t sr = (uint32_t)r[0] + r[1] + r[2] + r[3];
    uint32_t sg = (uint32_t)g[0] + g[1] + g[2] + g[3];
    uint32_t sb = (uint32_t)b[0] + b[1] + b[2] + b[3];

    /* Reject a single hot-pixel quad if its luma exceeds the average of the other 3 quads by > 160. */
    unsigned max_i = 0u;
    uint32_t max_lum = (uint32_t)r[0] + 2u * g[0] + b[0];
    uint32_t tot_lum = max_lum;
    for (unsigned i = 1u; i < 4u; ++i) {
        const uint32_t lum = (uint32_t)r[i] + 2u * g[i] + b[i];
        tot_lum += lum;
        if (lum > max_lum) {
            max_lum = lum;
            max_i = i;
        }
    }
    const uint32_t other_avg_lum = (tot_lum - max_lum) / 3u;
    if (max_lum > other_avg_lum + 640u) {
        *r_out = (int32_t)((sr - r[max_i] + 1u) / 3u);
        *g_out = (int32_t)((sg - g[max_i] + 1u) / 3u);
        *b_out = (int32_t)((sb - b[max_i] + 1u) / 3u);
        return;
    }

    *r_out = (int32_t)((sr + 2u) >> 2);
    *g_out = (int32_t)((sg + 2u) >> 2);
    *b_out = (int32_t)((sb + 2u) >> 2);
}

/* CAM-04 Real-time MIPI RAW10 -> BGRA8888 Soft-ISP:
 *  - Native-coord phase-aware 2x2 Bayer window demosaic at the exact source pixel; 4x4 anti-alias box
 *    only while decimating, light 3x3 denoise at >= 8x gain, hot-window rejection
 *  - Exact physical mount rotation (rot_cw_deg = 0/90/180/270) + isotropic aspect-preserving center crop
 *  - 98th-percentile histogram white point (immune to hot pixels) + optional temporal dgain smoothing
 *  - Black level -> white balance -> gain-scaled luminance noise coring (chroma-neutral), deep-shadow
 *    chroma suppression, neutral-preserving Q8 3x3 sRGB CCM, and C^0 linear-toe gamma 2.0 tone curve. */
static inline uint16_t zizhan_cam_isp_raw10_to_bgra_ex(
    const uint8_t *raw10, uint16_t src_w, uint16_t src_h, uint16_t src_stride,
    int bayer_order, int rot_cw_deg, int mirror_x, int flip_y,
    uint16_t black_level, uint16_t awb_r_q8, uint16_t awb_b_q8,
    uint32_t analog_gain_q8, int enable_ccm, uint32_t *io_dgain_q8,
    uint8_t *bgra_out, uint16_t dst_w, uint16_t dst_h,
    uint16_t *out_mean10, uint16_t *out_r10, uint16_t *out_g10, uint16_t *out_b10)
{
    const uint16_t eff_w = (uint16_t)(src_w & ~3u);
    const uint16_t eff_h = (uint16_t)(src_h & ~1u);
    if (!raw10 || !bgra_out || eff_w < 8u || eff_h < 8u || !dst_w || !dst_h ||
        src_stride < (uint32_t)(eff_w / 4u) * 5u) {
        return 0u;
    }

    /* Pass 1: subsampled raw10 stats + 64-bin histogram for 98th-percentile peak + midtone AWB */
    uint64_t sum_r = 0, sum_g = 0, sum_b = 0;
    uint64_t mid_r = 0, mid_g = 0, mid_b = 0;
    uint32_t quads = 0, mid_quads = 0;
    uint32_t hist[64];
    uint16_t bin_max[64];
    memset(hist, 0, sizeof(hist));
    memset(bin_max, 0, sizeof(bin_max));

    const uint32_t step_xy = (eff_w >= 640u && eff_h >= 480u) ? 8u : 4u;
    for (uint32_t y = 0; y + 1u < eff_h; y += step_xy) {
        for (uint32_t x = 0; x + 3u < eff_w; x += step_xy) {
            uint16_t rv = 0, gv = 0, bv = 0;
            zizhan_cam_read_quad_rgb(raw10, src_stride, (uint16_t)x, (uint16_t)y, bayer_order, &rv, &gv, &bv);
            sum_r += rv;
            sum_g += gv;
            sum_b += bv;
            ++quads;
            const unsigned bin = (gv < 1024u) ? (unsigned)(gv >> 4) : 63u;
            ++hist[bin];
            if (gv > bin_max[bin]) {
                bin_max[bin] = gv;
            }
            if (gv > (uint16_t)(black_level + 16u) && rv < 960u && gv < 960u && bv < 960u) {
                mid_r += rv;
                mid_g += gv;
                mid_b += bv;
                ++mid_quads;
            }
        }
    }

    const uint16_t mr = quads ? (uint16_t)(sum_r / quads) : 0u;
    const uint16_t mg = quads ? (uint16_t)(sum_g / quads) : 0u;
    const uint16_t mb = quads ? (uint16_t)(sum_b / quads) : 0u;
    if (out_mean10) {
        *out_mean10 = (uint16_t)((mr + 2u * mg + mb) >> 2);
    }
    if (mid_quads >= 16u) {
        if (out_r10) { *out_r10 = (uint16_t)(mid_r / mid_quads); }
        if (out_g10) { *out_g10 = (uint16_t)(mid_g / mid_quads); }
        if (out_b10) { *out_b10 = (uint16_t)(mid_b / mid_quads); }
    } else {
        if (out_r10) { *out_r10 = mr; }
        if (out_g10) { *out_g10 = mg; }
        if (out_b10) { *out_b10 = mb; }
    }

    /* 98th-percentile white point (top 2% of quads) prevents isolated hot pixels from crushing luma. */
    uint16_t peak = mg;
    if (quads > 0u) {
        const uint32_t target_top = (quads >= 50u) ? (quads / 50u) : 1u;
        uint32_t acc = 0u;
        for (int b = 63; b >= 0; --b) {
            acc += hist[b];
            if (acc >= target_top && bin_max[b] > 0u) {
                peak = bin_max[b];
                break;
            }
        }
    }

    /* Gain-scaled shadow noise coring above sensor black pedestal. Keep the cap modest (6 codes)
     * so dim indoor scenes (20..40 codes above pedestal) retain real luminance and color. */
    const uint32_t eff_gain = (analog_gain_q8 >= 256u) ? analog_gain_q8 : 256u;
    uint32_t noise_cor = 0u;
    if (eff_gain > 320u) {
        noise_cor = ((eff_gain - 320u) * 6u) / 3584u;
        if (noise_cor > 6u) {
            noise_cor = 6u;
        }
    }
    /* White point over the same black level the pixel path subtracts below (noise_cor only cores
     * luminance after white balance, it does not shift the signal), so a peak quad maps to full scale.
     * Floor span at 80 so pitch-dark frames stay bounded while indoor scenes lift to natural luma. */
    const int32_t span_black = (int32_t)black_level;
    uint32_t span = ((int32_t)peak > span_black + 80) ? (uint32_t)((int32_t)peak - span_black) : 80u;
    if (span > 959u) {
        span = 959u;
    }
    uint32_t dgain_q8 = (65025u * 256u) / span;
    if (io_dgain_q8) {
        if (*io_dgain_q8 != 0u) {
            dgain_q8 = ((*io_dgain_q8) * 3u + dgain_q8 + 2u) >> 2;
        }
        *io_dgain_q8 = dgain_q8;
    }

    const int rot = ((rot_cw_deg % 360) + 360) % 360;
    const int transposed = (rot == 90 || rot == 270) ? 1 : 0;
    const uint16_t rot_w = transposed ? eff_h : eff_w;
    const uint16_t rot_h = transposed ? eff_w : eff_h;

    /* Isotropic center-crop inside (rot_w x rot_h) matching dst_w : dst_h aspect ratio (zero stretch!). */
    uint16_t crop_w = rot_w, crop_h = rot_h;
    if ((uint32_t)rot_w * (uint32_t)dst_h >= (uint32_t)rot_h * (uint32_t)dst_w) {
        crop_h = rot_h;
        crop_w = (uint16_t)(((uint32_t)rot_h * (uint32_t)dst_w) / (uint32_t)dst_h);
    } else {
        crop_w = rot_w;
        crop_h = (uint16_t)(((uint32_t)rot_w * (uint32_t)dst_h) / (uint32_t)dst_w);
    }
    if (crop_w < 2u) { crop_w = 2u; }
    if (crop_h < 2u) { crop_h = 2u; }
    const uint16_t crop_x0 = (uint16_t)((rot_w - crop_w) / 2u);
    const uint16_t crop_y0 = (uint16_t)((rot_h - crop_h) / 2u);
    /* F-05: the old renderer snapped every output pixel to an even 2x2 quad and then box-averaged four
     * quads (a 4x4 area), so OV13B10's 768-pixel crop reached the 960-pixel output with only ~192
     * independent samples per row. Sample a phase-aware 2x2 window at the exact source pixel instead,
     * and keep the 4x4 anti-alias box only while decimating (>= 2 source pixels per output pixel);
     * near 1:1 use a light 3x3 denoise only at high analog gain (>= 8x). */
    const uint32_t step_q8 = ((uint32_t)crop_w << 8) / (uint32_t)dst_w;
    int spatial = 0;
    if (step_q8 >= 512u) {
        spatial = 2;
    } else if (eff_gain >= 3072u) {
        spatial = 1;
    }
    const int32_t black = (int32_t)black_level;
    const int32_t cor4 = (int32_t)noise_cor * 4;

    uint64_t luma_sum = 0;
    for (uint32_t oy = 0; oy < dst_h; ++oy) {
        const uint32_t uy = flip_y ? ((uint32_t)dst_h - 1u - oy) : oy;
        const uint16_t ry = (uint16_t)(crop_y0 + ((uy * (uint32_t)crop_h) / (uint32_t)dst_h));
        uint8_t *dst_row = bgra_out + (size_t)oy * dst_w * 4u;

        for (uint32_t ox = 0; ox < dst_w; ++ox) {
            const uint32_t ux = mirror_x ? ((uint32_t)dst_w - 1u - ox) : ox;
            const uint16_t rx = (uint16_t)(crop_x0 + ((ux * (uint32_t)crop_w) / (uint32_t)dst_w));

            uint16_t sx = rx, sy = ry;
            if (rot == 90) {
                sx = ry;
                sy = (uint16_t)((eff_h - 1u) - (rx < eff_h ? rx : (uint16_t)(eff_h - 1u)));
            } else if (rot == 180) {
                sx = (uint16_t)((eff_w - 1u) - (rx < eff_w ? rx : (uint16_t)(eff_w - 1u)));
                sy = (uint16_t)((eff_h - 1u) - (ry < eff_h ? ry : (uint16_t)(eff_h - 1u)));
            } else if (rot == 270) {
                sx = (uint16_t)((eff_w - 1u) - (ry < eff_w ? ry : (uint16_t)(eff_w - 1u)));
                sy = rx;
            }
            uint16_t qx = sx;
            uint16_t qy = sy;
            if (qx + 2u > eff_w) { qx = (uint16_t)(eff_w - 2u); }
            if (qy + 2u > eff_h) { qy = (uint16_t)(eff_h - 2u); }

            int32_t rv = 0, gv = 0, bv = 0;
            zizhan_cam_sample_filtered_rgb(raw10, eff_w, eff_h, src_stride, qx, qy,
                                           bayer_order, spatial, &rv, &gv, &bv);

            /* Black level first (per channel, same pedestal), then white balance. */
            rv -= black; if (rv < 0) { rv = 0; }
            gv -= black; if (gv < 0) { gv = 0; }
            bv -= black; if (bv < 0) { bv = 0; }

            int32_t rw = (int32_t)(((uint32_t)rv * awb_r_q8) >> 8);
            int32_t gw = gv;
            int32_t bw = (int32_t)(((uint32_t)bv * awb_b_q8) >> 8);

            /* F-05: gain-scaled noise coring on luminance AFTER white balance. The former code added
             * the coring offset to the per-channel black level before WB, which removed a much larger
             * fraction of the weak raw R/B signal than of G and turned every high-gain indoor frame
             * green. Scaling all three channels by one factor keeps chroma ratios unchanged. */
            if (cor4 > 0) {
                const int32_t y4 = rw + 2 * gw + bw;
                if (y4 <= cor4) {
                    rw = 0;
                    gw = 0;
                    bw = 0;
                } else {
                    const int32_t f_q8 = ((y4 - cor4) << 8) / y4;
                    rw = (rw * f_q8) >> 8;
                    gw = (gw * f_q8) >> 8;
                    bw = (bw * f_q8) >> 8;
                }
            }

            /* Suppress false-colour chroma speckles only in near-black shadows (gw < 6) so dim
             * indoor scenes preserve real color instead of turning monochrome. */
            if (gw < 6) {
                rw = gw + ((rw - gw) * gw) / 6;
                bw = gw + ((bw - gw) * gw) / 6;
            }

            if (enable_ccm) {
                /* Calibrated sRGB 3x3 CCM (each row sums to 256 so neutral gray stays exact!). */
                const int32_t rc = ( 348 * rw -  72 * gw -  20 * bw + 128) >> 8;
                const int32_t gc = ( -34 * rw + 314 * gw -  24 * bw + 128) >> 8;
                const int32_t bc = ( -18 * rw -  70 * gw + 344 * bw + 128) >> 8;
                rw = rc < 0 ? 0 : (rc > 4095 ? 4095 : rc);
                gw = gc < 0 ? 0 : (gc > 4095 ? 4095 : gc);
                bw = bc < 0 ? 0 : (bc > 4095 ? 4095 : bc);
            }

            const uint8_t r8 = zizhan_cam_tone_u8((uint32_t)(((uint64_t)(uint32_t)rw * dgain_q8) >> 8));
            const uint8_t g8 = zizhan_cam_tone_u8((uint32_t)(((uint64_t)(uint32_t)gw * dgain_q8) >> 8));
            const uint8_t b8 = zizhan_cam_tone_u8((uint32_t)(((uint64_t)(uint32_t)bw * dgain_q8) >> 8));

            uint8_t *px = dst_row + (size_t)ox * 4u;
            px[0] = b8;
            px[1] = g8;
            px[2] = r8;
            px[3] = 255u;
            luma_sum += (uint32_t)(r8 + 2u * g8 + b8) >> 2;
        }
    }
    return (uint16_t)(luma_sum / ((uint32_t)dst_w * (uint32_t)dst_h));
}

static inline uint16_t zizhan_cam_isp_raw10_to_bgra(
    const uint8_t *raw10, uint16_t src_w, uint16_t src_h, uint16_t src_stride,
    int bayer_order, int mirror_x, int flip_y,
    uint16_t black_level, uint16_t awb_r_q8, uint16_t awb_b_q8,
    uint8_t *bgra_out, uint16_t dst_w, uint16_t dst_h,
    uint16_t *out_mean10, uint16_t *out_r10, uint16_t *out_g10, uint16_t *out_b10)
{
    return zizhan_cam_isp_raw10_to_bgra_ex(
        raw10, src_w, src_h, src_stride, bayer_order, 0, mirror_x, flip_y,
        black_level, awb_r_q8, awb_b_q8, 256u, 1, NULL,
        bgra_out, dst_w, dst_h, out_mean10, out_r10, out_g10, out_b10);
}

/* Pack/unpack RAW10 Metal-ISP metadata in ZizhanCamFrameHeader::reserved[0..9] (zero ABI break). */
typedef struct {
    uint8_t  hw_pos;
    uint8_t  bayer_order;
    uint16_t rot_cw_deg;
    uint8_t  mirror_x;
    uint16_t black_level;
    uint32_t dgain_q8;
} ZizhanCamRaw10Meta;

static inline void zizhan_cam_hdr_pack_raw10_meta(ZizhanCamFrameHeader *hdr,
                                                  int hw_pos, int bayer_order, int rot_cw_deg,
                                                  int mirror_x, uint16_t black_level, uint32_t dgain_q8) {
    if (!hdr) {
        return;
    }
    const int rot = ((rot_cw_deg % 360) + 360) % 360;
    hdr->reserved[0] = (uint8_t)(hw_pos & 0xff);
    hdr->reserved[1] = (uint8_t)(bayer_order & 3);
    hdr->reserved[2] = (uint8_t)((rot / 90) & 3);
    hdr->reserved[3] = (uint8_t)(mirror_x ? 1u : 0u);
    hdr->reserved[4] = (uint8_t)(black_level & 0xffu);
    hdr->reserved[5] = (uint8_t)((black_level >> 8) & 0xffu);
    hdr->reserved[6] = (uint8_t)(dgain_q8 & 0xffu);
    hdr->reserved[7] = (uint8_t)((dgain_q8 >> 8) & 0xffu);
    hdr->reserved[8] = (uint8_t)((dgain_q8 >> 16) & 0xffu);
    hdr->reserved[9] = (uint8_t)((dgain_q8 >> 24) & 0xffu);
}

static inline ZizhanCamRaw10Meta zizhan_cam_hdr_unpack_raw10_meta(const ZizhanCamFrameHeader *hdr) {
    ZizhanCamRaw10Meta m;
    memset(&m, 0, sizeof(m));
    if (!hdr) {
        m.black_level = 64u;
        m.dgain_q8 = 17360u;
        return m;
    }
    m.hw_pos      = hdr->reserved[0];
    m.bayer_order = hdr->reserved[1] & 3u;
    m.rot_cw_deg  = (uint16_t)((uint32_t)(hdr->reserved[2] & 3u) * 90u);
    m.mirror_x    = hdr->reserved[3] ? 1u : 0u;
    m.black_level = (uint16_t)((uint16_t)hdr->reserved[4] | ((uint16_t)hdr->reserved[5] << 8));
    m.dgain_q8    = (uint32_t)hdr->reserved[6] |
                    ((uint32_t)hdr->reserved[7] << 8) |
                    ((uint32_t)hdr->reserved[8] << 16) |
                    ((uint32_t)hdr->reserved[9] << 24);
    if (m.black_level == 0u) {
        m.black_level = 64u;
    }
    if (m.dgain_q8 == 0u) {
        m.dgain_q8 = 17360u;
    }
    return m;
}

/* Subsampled RAW10 AE/AWB stats + smoothed dgain_q8 without CPU debayer (for Metal GPU ISP path). */
static inline uint32_t zizhan_cam_raw10_stats(
    const uint8_t *raw10, uint16_t src_w, uint16_t src_h, uint16_t src_stride,
    int bayer_order, uint16_t black_level, uint32_t *io_dgain_q8,
    uint16_t *out_mean10, uint16_t *out_r10, uint16_t *out_g10, uint16_t *out_b10)
{
    const uint16_t eff_w = (uint16_t)(src_w & ~3u);
    const uint16_t eff_h = (uint16_t)(src_h & ~1u);
    if (!raw10 || eff_w < 8u || eff_h < 8u || src_stride < (uint32_t)(eff_w / 4u) * 5u) {
        return 17360u;
    }
    uint64_t sum_r = 0, sum_g = 0, sum_b = 0;
    uint64_t mid_r = 0, mid_g = 0, mid_b = 0;
    uint32_t quads = 0, mid_quads = 0;
    uint32_t hist[64];
    uint16_t bin_max[64];
    memset(hist, 0, sizeof(hist));
    memset(bin_max, 0, sizeof(bin_max));
    const uint32_t step_xy = (eff_w >= 640u && eff_h >= 480u) ? 16u : 4u;
    for (uint32_t y = 0; y + 1u < eff_h; y += step_xy) {
        for (uint32_t x = 0; x + 3u < eff_w; x += step_xy) {
            uint16_t rv = 0, gv = 0, bv = 0;
            zizhan_cam_read_quad_rgb(raw10, src_stride, (uint16_t)x, (uint16_t)y, bayer_order, &rv, &gv, &bv);
            sum_r += rv;
            sum_g += gv;
            sum_b += bv;
            ++quads;
            const unsigned bin = (gv < 1024u) ? (unsigned)(gv >> 4) : 63u;
            ++hist[bin];
            if (gv > bin_max[bin]) {
                bin_max[bin] = gv;
            }
            if (gv > (uint16_t)(black_level + 16u) && rv < 960u && gv < 960u && bv < 960u) {
                mid_r += rv;
                mid_g += gv;
                mid_b += bv;
                ++mid_quads;
            }
        }
    }
    const uint16_t mr = quads ? (uint16_t)(sum_r / quads) : 0u;
    const uint16_t mg = quads ? (uint16_t)(sum_g / quads) : 0u;
    const uint16_t mb = quads ? (uint16_t)(sum_b / quads) : 0u;
    if (out_mean10) {
        *out_mean10 = (uint16_t)((mr + 2u * mg + mb) >> 2);
    }
    if (mid_quads >= 16u) {
        if (out_r10) { *out_r10 = (uint16_t)(mid_r / mid_quads); }
        if (out_g10) { *out_g10 = (uint16_t)(mid_g / mid_quads); }
        if (out_b10) { *out_b10 = (uint16_t)(mid_b / mid_quads); }
    } else {
        if (out_r10) { *out_r10 = mr; }
        if (out_g10) { *out_g10 = mg; }
        if (out_b10) { *out_b10 = mb; }
    }
    uint16_t peak = mg;
    if (quads > 0u) {
        const uint32_t target_top = (quads >= 50u) ? (quads / 50u) : 1u;
        uint32_t acc = 0u;
        for (int b = 63; b >= 0; --b) {
            acc += hist[b];
            if (acc >= target_top && bin_max[b] > 0u) {
                peak = bin_max[b];
                break;
            }
        }
    }
    const int32_t span_black = (int32_t)black_level;
    uint32_t span = ((int32_t)peak > span_black + 80) ? (uint32_t)((int32_t)peak - span_black) : 80u;
    if (span > 959u) {
        span = 959u;
    }
    uint32_t dgain_q8 = (65025u * 256u) / span;
    if (io_dgain_q8) {
        if (*io_dgain_q8 != 0u) {
            dgain_q8 = ((*io_dgain_q8) * 3u + dgain_q8 + 2u) >> 2;
        }
        *io_dgain_q8 = dgain_q8;
    }
    return dgain_q8;
}

/* Calibrated Soft-ISP v2 (Track A1):
 *  - Bilinear fractional sampling across adjacent phase-aware Bayer windows (eliminates jaggedness)
 *  - Per-sensor radial Lens Shading Correction (LSC) in Q8 fixed-point (brightens ultra-wide corners)
 *  - Xiaomi factory dual-CT interpolated 3x3 sRGB CCM (OV13B10 / IMX596 / IMX766)
 *  - Soft highlight roll-off + C^0 linear-toe gamma 2.0 tone curve (zero FPU, ASan/UBSan tested). */
static inline uint16_t zizhan_cam_isp_raw10_to_bgra_calibrated(
    const uint8_t *raw10, uint16_t src_w, uint16_t src_h, uint16_t src_stride,
    int hw_pos, int bayer_order, int rot_cw_deg, int mirror_x, int flip_y,
    uint16_t black_level, uint16_t awb_r_q8, uint16_t awb_b_q8,
    uint32_t analog_gain_q8, int enable_ccm, uint32_t *io_dgain_q8,
    uint8_t *bgra_out, uint16_t dst_w, uint16_t dst_h,
    uint16_t *out_mean10, uint16_t *out_r10, uint16_t *out_g10, uint16_t *out_b10)
{
    const uint16_t eff_w = (uint16_t)(src_w & ~3u);
    const uint16_t eff_h = (uint16_t)(src_h & ~1u);
    if (!raw10 || !bgra_out || eff_w < 8u || eff_h < 8u || !dst_w || !dst_h ||
        src_stride < (uint32_t)(eff_w / 4u) * 5u) {
        return 0u;
    }

    /* Pass 1: subsampled raw10 stats + 64-bin histogram for 98th-percentile peak + midtone AWB */
    uint64_t sum_r = 0, sum_g = 0, sum_b = 0;
    uint64_t mid_r = 0, mid_g = 0, mid_b = 0;
    uint32_t quads = 0, mid_quads = 0;
    uint32_t hist[64];
    uint16_t bin_max[64];
    memset(hist, 0, sizeof(hist));
    memset(bin_max, 0, sizeof(bin_max));

    const uint32_t step_xy = (eff_w >= 640u && eff_h >= 480u) ? 8u : 4u;
    for (uint32_t y = 0; y + 1u < eff_h; y += step_xy) {
        for (uint32_t x = 0; x + 3u < eff_w; x += step_xy) {
            uint16_t rv = 0, gv = 0, bv = 0;
            zizhan_cam_read_quad_rgb(raw10, src_stride, (uint16_t)x, (uint16_t)y, bayer_order, &rv, &gv, &bv);
            sum_r += rv;
            sum_g += gv;
            sum_b += bv;
            ++quads;
            const unsigned bin = (gv < 1024u) ? (unsigned)(gv >> 4) : 63u;
            ++hist[bin];
            if (gv > bin_max[bin]) {
                bin_max[bin] = gv;
            }
            if (gv > (uint16_t)(black_level + 16u) && rv < 960u && gv < 960u && bv < 960u) {
                mid_r += rv;
                mid_g += gv;
                mid_b += bv;
                ++mid_quads;
            }
        }
    }

    const uint16_t mr = quads ? (uint16_t)(sum_r / quads) : 0u;
    const uint16_t mg = quads ? (uint16_t)(sum_g / quads) : 0u;
    const uint16_t mb = quads ? (uint16_t)(sum_b / quads) : 0u;
    if (out_mean10) {
        *out_mean10 = (uint16_t)((mr + 2u * mg + mb) >> 2);
    }
    if (mid_quads >= 16u) {
        if (out_r10) { *out_r10 = (uint16_t)(mid_r / mid_quads); }
        if (out_g10) { *out_g10 = (uint16_t)(mid_g / mid_quads); }
        if (out_b10) { *out_b10 = (uint16_t)(mid_b / mid_quads); }
    } else {
        if (out_r10) { *out_r10 = mr; }
        if (out_g10) { *out_g10 = mg; }
        if (out_b10) { *out_b10 = mb; }
    }

    uint16_t peak = mg;
    if (quads > 0u) {
        const uint32_t target_top = (quads >= 50u) ? (quads / 50u) : 1u;
        uint32_t acc = 0u;
        for (int b = 63; b >= 0; --b) {
            acc += hist[b];
            if (acc >= target_top && bin_max[b] > 0u) {
                peak = bin_max[b];
                break;
            }
        }
    }

    const uint32_t eff_gain = (analog_gain_q8 >= 256u) ? analog_gain_q8 : 256u;
    uint32_t noise_cor = 0u;
    if (eff_gain > 320u) {
        noise_cor = ((eff_gain - 320u) * 6u) / 3584u;
        if (noise_cor > 6u) {
            noise_cor = 6u;
        }
    }
    const int32_t span_black = (int32_t)black_level;
    uint32_t span = ((int32_t)peak > span_black + 80) ? (uint32_t)((int32_t)peak - span_black) : 80u;
    if (span > 959u) {
        span = 959u;
    }
    uint32_t dgain_q8 = (65025u * 256u) / span;
    if (io_dgain_q8) {
        if (*io_dgain_q8 != 0u) {
            dgain_q8 = ((*io_dgain_q8) * 3u + dgain_q8 + 2u) >> 2;
        }
        *io_dgain_q8 = dgain_q8;
    }

    const int rot = ((rot_cw_deg % 360) + 360) % 360;
    const int transposed = (rot == 90 || rot == 270) ? 1 : 0;
    const uint16_t rot_w = transposed ? eff_h : eff_w;
    const uint16_t rot_h = transposed ? eff_w : eff_h;

    uint16_t crop_w = rot_w, crop_h = rot_h;
    if ((uint32_t)rot_w * (uint32_t)dst_h >= (uint32_t)rot_h * (uint32_t)dst_w) {
        crop_h = rot_h;
        crop_w = (uint16_t)(((uint32_t)rot_h * (uint32_t)dst_w) / (uint32_t)dst_h);
    } else {
        crop_w = rot_w;
        crop_h = (uint16_t)(((uint32_t)rot_w * (uint32_t)dst_h) / (uint32_t)dst_w);
    }
    if (crop_w < 2u) { crop_w = 2u; }
    if (crop_h < 2u) { crop_h = 2u; }
    const uint16_t crop_x0 = (uint16_t)((rot_w - crop_w) / 2u);
    const uint16_t crop_y0 = (uint16_t)((rot_h - crop_h) / 2u);

    const uint32_t step_q8 = ((uint32_t)crop_w << 8) / (uint32_t)dst_w;
    const int use_bilinear = (step_q8 < 512u && eff_gain < 3072u) ? 1 : 0;
    int spatial = 0;
    if (step_q8 >= 512u) {
        spatial = 2;
    } else if (eff_gain >= 3072u) {
        spatial = 1;
    }

    int32_t ccm[9];
    zizhan_cam_sensor_ccm_q8(hw_pos, awb_r_q8, awb_b_q8, ccm);
    /* Radial LSC gain strength at corners (Q8: 72 = +28% on 0.6x ultra-wide, 48 = +19% on 1x/front) */
    const uint32_t lsc_k = (hw_pos == 4) ? 72u : 48u;
    const int32_t half_w = (int32_t)(dst_w >> 1);
    const int32_t half_h = (int32_t)(dst_h >> 1);
    const uint32_t max_r2 = (uint32_t)(half_w * half_w + half_h * half_h) + 1u;

    const int32_t black = (int32_t)black_level;
    const int32_t cor4 = (int32_t)noise_cor * 4;
    uint64_t luma_sum = 0;

    for (uint32_t oy = 0; oy < dst_h; ++oy) {
        const uint32_t uy = flip_y ? ((uint32_t)dst_h - 1u - oy) : oy;
        const uint32_t ry_q8 = ((uint32_t)crop_y0 << 8) + ((uy * ((uint32_t)crop_h << 8)) / (uint32_t)dst_h);
        const uint16_t ry = (uint16_t)(ry_q8 >> 8);
        const uint32_t fy_q8 = ry_q8 & 0xffu;
        const int32_t dy = (int32_t)oy - half_h;
        const uint32_t dy2 = (uint32_t)(dy * dy);
        uint8_t *dst_row = bgra_out + (size_t)oy * dst_w * 4u;

        for (uint32_t ox = 0; ox < dst_w; ++ox) {
            const uint32_t ux = mirror_x ? ((uint32_t)dst_w - 1u - ox) : ox;
            const uint32_t rx_q8 = ((uint32_t)crop_x0 << 8) + ((ux * ((uint32_t)crop_w << 8)) / (uint32_t)dst_w);
            const uint16_t rx = (uint16_t)(rx_q8 >> 8);
            const uint32_t fx_q8 = rx_q8 & 0xffu;

            uint16_t sx = rx, sy = ry;
            uint32_t sfx = fx_q8, sfy = fy_q8;
            if (rot == 90) {
                sx = ry;
                sy = (uint16_t)((eff_h - 1u) - (rx < eff_h ? rx : (uint16_t)(eff_h - 1u)));
                sfx = fy_q8;
                sfy = (256u - fx_q8) & 0xffu;
            } else if (rot == 180) {
                sx = (uint16_t)((eff_w - 1u) - (rx < eff_w ? rx : (uint16_t)(eff_w - 1u)));
                sy = (uint16_t)((eff_h - 1u) - (ry < eff_h ? ry : (uint16_t)(eff_h - 1u)));
                sfx = (256u - fx_q8) & 0xffu;
                sfy = (256u - fy_q8) & 0xffu;
            } else if (rot == 270) {
                sx = (uint16_t)((eff_w - 1u) - (ry < eff_w ? ry : (uint16_t)(eff_w - 1u)));
                sy = rx;
                sfx = (256u - fy_q8) & 0xffu;
                sfy = fx_q8;
            }
            uint16_t qx = sx;
            uint16_t qy = sy;
            if (qx + 2u > eff_w) { qx = (uint16_t)(eff_w - 2u); }
            if (qy + 2u > eff_h) { qy = (uint16_t)(eff_h - 2u); }

            int32_t rv = 0, gv = 0, bv = 0;
            if (use_bilinear && qx + 2u < eff_w && qy + 2u < eff_h) {
                uint16_t r00, g00, b00, r10, g10, b10, r01, g01, b01, r11, g11, b11;
                zizhan_cam_read_window_rgb(raw10, src_stride, qx, qy, bayer_order, &r00, &g00, &b00);
                zizhan_cam_read_window_rgb(raw10, src_stride, (uint16_t)(qx + 1u), qy, bayer_order, &r10, &g10, &b10);
                zizhan_cam_read_window_rgb(raw10, src_stride, qx, (uint16_t)(qy + 1u), bayer_order, &r01, &g01, &b01);
                zizhan_cam_read_window_rgb(raw10, src_stride, (uint16_t)(qx + 1u), (uint16_t)(qy + 1u), bayer_order, &r11, &g11, &b11);
                const uint32_t wx0 = 256u - sfx;
                const uint32_t wy0 = 256u - sfy;
                const uint32_t r_top = (r00 * wx0 + r10 * sfx) >> 8;
                const uint32_t r_bot = (r01 * wx0 + r11 * sfx) >> 8;
                const uint32_t g_top = (g00 * wx0 + g10 * sfx) >> 8;
                const uint32_t g_bot = (g01 * wx0 + g11 * sfx) >> 8;
                const uint32_t b_top = (b00 * wx0 + b10 * sfx) >> 8;
                const uint32_t b_bot = (b01 * wx0 + b11 * sfx) >> 8;
                rv = (int32_t)((r_top * wy0 + r_bot * sfy + 128u) >> 8);
                gv = (int32_t)((g_top * wy0 + g_bot * sfy + 128u) >> 8);
                bv = (int32_t)((b_top * wy0 + b_bot * sfy + 128u) >> 8);
            } else {
                zizhan_cam_sample_filtered_rgb(raw10, eff_w, eff_h, src_stride, qx, qy,
                                               bayer_order, spatial, &rv, &gv, &bv);
            }

            /* DU-778 (DU-751): Pre-AWB 10-bit ADC saturation highlight desaturation (fixed-point mirror of Metal ISP). */
            const int32_t raw_min10 = (rv < gv) ? ((rv < bv) ? rv : bv) : ((gv < bv) ? gv : bv);
            uint32_t eff_awb_r_q8 = awb_r_q8;
            uint32_t eff_awb_b_q8 = awb_b_q8;
            if (raw_min10 > 941) {
                uint32_t t_q8 = (uint32_t)((raw_min10 - 941) * 256) / 72u;
                if (t_q8 > 256u) { t_q8 = 256u; }
                eff_awb_r_q8 = ((uint32_t)awb_r_q8 * (256u - t_q8) + 256u * t_q8 + 128u) >> 8;
                eff_awb_b_q8 = ((uint32_t)awb_b_q8 * (256u - t_q8) + 256u * t_q8 + 128u) >> 8;
            }

            /* Black level subtraction -> radial LSC -> AWB */
            rv -= black; if (rv < 0) { rv = 0; }
            gv -= black; if (gv < 0) { gv = 0; }
            bv -= black; if (bv < 0) { bv = 0; }

            const int32_t dx = (int32_t)ox - half_w;
            const uint32_t r2_q8 = (((uint32_t)(dx * dx) + dy2) << 8) / max_r2;
            const uint32_t lsc_q8 = 256u + ((lsc_k * r2_q8) >> 8);
            rv = (int32_t)(((uint32_t)rv * lsc_q8) >> 8);
            gv = (int32_t)(((uint32_t)gv * lsc_q8) >> 8);
            bv = (int32_t)(((uint32_t)bv * lsc_q8) >> 8);

            int32_t rw = (int32_t)(((uint32_t)rv * eff_awb_r_q8) >> 8);
            int32_t gw = gv;
            int32_t bw = (int32_t)(((uint32_t)bv * eff_awb_b_q8) >> 8);

            if (cor4 > 0) {
                const int32_t y4 = rw + 2 * gw + bw;
                if (y4 <= cor4) {
                    rw = 0;
                    gw = 0;
                    bw = 0;
                } else {
                    const int32_t f_q8 = ((y4 - cor4) << 8) / y4;
                    rw = (rw * f_q8) >> 8;
                    gw = (gw * f_q8) >> 8;
                    bw = (bw * f_q8) >> 8;
                }
            }

            if (gw < 6) {
                rw = gw + ((rw - gw) * gw) / 6;
                bw = gw + ((bw - gw) * gw) / 6;
            }

            if (enable_ccm) {
                const int32_t rc = (ccm[0] * rw + ccm[1] * gw + ccm[2] * bw + 128) >> 8;
                const int32_t gc = (ccm[3] * rw + ccm[4] * gw + ccm[5] * bw + 128) >> 8;
                const int32_t bc = (ccm[6] * rw + ccm[7] * gw + ccm[8] * bw + 128) >> 8;
                rw = rc < 0 ? 0 : (rc > 4095 ? 4095 : rc);
                gw = gc < 0 ? 0 : (gc > 4095 ? 4095 : gc);
                bw = bc < 0 ? 0 : (bc > 4095 ? 4095 : bc);
            }

            const uint8_t r8 = zizhan_cam_tone_u8((uint32_t)(((uint64_t)(uint32_t)rw * dgain_q8) >> 8));
            const uint8_t g8 = zizhan_cam_tone_u8((uint32_t)(((uint64_t)(uint32_t)gw * dgain_q8) >> 8));
            const uint8_t b8 = zizhan_cam_tone_u8((uint32_t)(((uint64_t)(uint32_t)bw * dgain_q8) >> 8));

            uint8_t *px = dst_row + (size_t)ox * 4u;
            px[0] = b8;
            px[1] = g8;
            px[2] = r8;
            px[3] = 255u;
            luma_sum += (uint32_t)(r8 + 2u * g8 + b8) >> 2;
        }
    }
    return (uint16_t)(luma_sum / ((uint32_t)dst_w * (uint32_t)dst_h));
}

/* Post-ISP YCbCr chroma-only 3x3 denoiser + ISO-gated luminance unsharp mask (integer-only, zero FPU).
 * scratch_bgra must hold at least (w * h * 4) bytes (reuses heap scratch; zero kernel stack load).
 * Smooths Cb/Cr chroma speckle noise heavily at high ISO while keeping 100% of Y edge sharpness,
 * and applies gentle Y-only edge sharpening at low/medium ISO (< 4x gain). */
static inline void zizhan_cam_postprocess_bgra(
    uint8_t *bgra_io, uint8_t *scratch_bgra, uint16_t w, uint16_t h,
    uint32_t stride, uint32_t analog_gain_q8)
{
    if (!bgra_io || !scratch_bgra || w < 3u || h < 3u || stride < (uint32_t)w * 4u) {
        return;
    }
    for (uint16_t y = 0; y < h; ++y) {
        memcpy(scratch_bgra + (size_t)y * w * 4u, bgra_io + (size_t)y * stride, (size_t)w * 4u);
    }
    const uint32_t gain = (analog_gain_q8 >= 256u) ? analog_gain_q8 : 256u;
    /* Chroma blend weight in [128..240] out of 256: stronger chroma denoise as gain climbs */
    uint32_t c_blend = 128u + ((gain - 256u) * 112u) / 2048u;
    if (c_blend > 240u) { c_blend = 240u; }
    /* Luminance unsharp strength in [0..6] out of 16: active only at low/medium ISO (< 4x) */
    int32_t sharp_k = 0;
    if (gain < 512u) {
        sharp_k = 5;
    } else if (gain < 1024u) {
        sharp_k = 3;
    }

    const size_t row_bytes = (size_t)w * 4u;
    for (uint16_t y = 1u; y + 1u < h; ++y) {
        const uint8_t *r_prev = scratch_bgra + (size_t)(y - 1u) * row_bytes;
        const uint8_t *r_curr = scratch_bgra + (size_t)y * row_bytes;
        const uint8_t *r_next = scratch_bgra + (size_t)(y + 1u) * row_bytes;
        uint8_t *dst_row = bgra_io + (size_t)y * stride;

        for (uint16_t x = 1u; x + 1u < w; ++x) {
            const size_t o0 = (size_t)(x - 1u) * 4u;
            const size_t o1 = (size_t)x * 4u;
            const size_t o2 = (size_t)(x + 1u) * 4u;
            const uint8_t *c = r_curr + o1;
            const int32_t cb0 = (int32_t)c[0];
            const int32_t cg0 = (int32_t)c[1];
            const int32_t cr0 = (int32_t)c[2];
            const int32_t y_cur = (cr0 + 2 * cg0 + cb0) >> 2;

            /* 3x3 average RGB for chroma smoothing & luminance blur */
            const int32_t sb = (int32_t)r_prev[o0] + r_prev[o1] + r_prev[o2] +
                               r_curr[o0] + cb0        + r_curr[o2] +
                               r_next[o0] + r_next[o1] + r_next[o2];
            const int32_t sg = (int32_t)r_prev[o0 + 1u] + r_prev[o1 + 1u] + r_prev[o2 + 1u] +
                               r_curr[o0 + 1u] + cg0        + r_curr[o2 + 1u] +
                               r_next[o0 + 1u] + r_next[o1 + 1u] + r_next[o2 + 1u];
            const int32_t sr = (int32_t)r_prev[o0 + 2u] + r_prev[o1 + 2u] + r_prev[o2 + 2u] +
                               r_curr[o0 + 2u] + cr0        + r_curr[o2 + 2u] +
                               r_next[o0 + 2u] + r_next[o1 + 2u] + r_next[o2 + 2u];
            const int32_t mb = (sb + 4) / 9;
            const int32_t mg = (sg + 4) / 9;
            const int32_t mr = (sr + 4) / 9;
            const int32_t y_avg = (mr + 2 * mg + mb) >> 2;

            /* Smooth chroma (R-Y, G-Y, B-Y) while preserving crisp Y */
            int32_t y_out = y_cur;
            if (sharp_k > 0) {
                int32_t detail = y_cur - y_avg;
                if (detail > 24) { detail = 24; }
                if (detail < -24) { detail = -24; }
                y_out = y_cur + ((detail * sharp_k) >> 4);
                if (y_out < 0) { y_out = 0; }
                if (y_out > 255) { y_out = 255; }
            }
            const int32_t keep_w = 256 - (int32_t)c_blend;
            const int32_t dr = ((cr0 - y_cur) * keep_w + (mr - y_avg) * (int32_t)c_blend) >> 8;
            const int32_t dg = ((cg0 - y_cur) * keep_w + (mg - y_avg) * (int32_t)c_blend) >> 8;
            const int32_t db = ((cb0 - y_cur) * keep_w + (mb - y_avg) * (int32_t)c_blend) >> 8;

            int32_t ro = y_out + dr;
            int32_t go = y_out + dg;
            int32_t bo = y_out + db;
            if (ro < 0) { ro = 0; } else if (ro > 255) { ro = 255; }
            if (go < 0) { go = 0; } else if (go > 255) { go = 255; }
            if (bo < 0) { bo = 0; } else if (bo > 255) { bo = 255; }

            uint8_t *d = dst_row + o1;
            d[0] = (uint8_t)bo;
            d[1] = (uint8_t)go;
            d[2] = (uint8_t)ro;
            d[3] = 255u;
        }
    }
}

/* Motion-adaptive temporal IIR denoiser on BGRA8888 frames:
 * Static pixels (diff <= th_lo) blend 75% history + 25% current (~2.6x extra noise reduction);
 * moving edges/QR codes (diff > th_hi) pass 100% current with zero ghosting. */
static inline void zizhan_cam_temporal_denoise_bgra(
    uint8_t *bgra_io, uint8_t *prev_bgra, uint16_t w, uint16_t h, uint32_t stride,
    uint32_t analog_gain_q8, int *prev_valid_io)
{
    if (!bgra_io || !prev_bgra || !prev_valid_io || !w || !h || stride < (uint32_t)w * 4u) {
        return;
    }
    if (!(*prev_valid_io)) {
        for (uint16_t y = 0; y < h; ++y) {
            memcpy(prev_bgra + (size_t)y * w * 4u, bgra_io + (size_t)y * stride, (size_t)w * 4u);
        }
        *prev_valid_io = 1;
        return;
    }
    const uint32_t gain = (analog_gain_q8 >= 256u) ? analog_gain_q8 : 256u;
    uint32_t th_lo = 10u + ((gain - 256u) * 16u) / 3840u;
    if (th_lo > 20u) { th_lo = 20u; }
    /* F-05: the 50% blend band used to reach 2 * th_lo + 8 (up to 60 levels at 15x gain), smearing
     * every slowly moving hand-held edge. Keep the half blend to a narrow band just above noise. */
    const uint32_t th_hi = th_lo + 8u;

    for (uint16_t y = 0; y < h; ++y) {
        uint8_t *cur = bgra_io + (size_t)y * stride;
        uint8_t *prv = prev_bgra + (size_t)y * w * 4u;
        for (uint16_t x = 0; x < w; ++x) {
            uint8_t *c = cur + (size_t)x * 4u;
            uint8_t *p = prv + (size_t)x * 4u;
            const uint32_t db = (c[0] >= p[0]) ? (uint32_t)(c[0] - p[0]) : (uint32_t)(p[0] - c[0]);
            const uint32_t dg = (c[1] >= p[1]) ? (uint32_t)(c[1] - p[1]) : (uint32_t)(p[1] - c[1]);
            const uint32_t dr = (c[2] >= p[2]) ? (uint32_t)(c[2] - p[2]) : (uint32_t)(p[2] - c[2]);
            uint32_t dm = db > dg ? db : dg;
            if (dr > dm) { dm = dr; }
            if (dm <= th_lo) {
                c[0] = (uint8_t)(((uint32_t)c[0] + 3u * (uint32_t)p[0] + 2u) >> 2);
                c[1] = (uint8_t)(((uint32_t)c[1] + 3u * (uint32_t)p[1] + 2u) >> 2);
                c[2] = (uint8_t)(((uint32_t)c[2] + 3u * (uint32_t)p[2] + 2u) >> 2);
            } else if (dm <= th_hi) {
                c[0] = (uint8_t)(((uint32_t)c[0] + (uint32_t)p[0] + 1u) >> 1);
                c[1] = (uint8_t)(((uint32_t)c[1] + (uint32_t)p[1] + 1u) >> 1);
                c[2] = (uint8_t)(((uint32_t)c[2] + (uint32_t)p[2] + 1u) >> 1);
            }
            p[0] = c[0];
            p[1] = c[1];
            p[2] = c[2];
            p[3] = 255u;
        }
    }
}

/* Preview layer clockwise quarter-turns (0, 1=+90deg, 2=180deg, 3=-90deg) to align a phone-upright
 * camera frame with UIKit's current window interfaceOrientation:
 * - Folded outer cover (lid_closed=1, locked to wori=1): 0 turns (row 0 is already physical top).
 * - Unfolded inner 8.02" OLED (lid_closed=0, 2160x1916 scanout where -x_fb is camera top and -y_fb is
 *   phone right): wori=4 (saf=[0,-1,1,0]) is physical upright -> 0 turns; wori=3 (saf=[0,1,-1,0]) is
 *   upside-down -> 2 turns; wori=1 (saf=[1,0,0,1], phone rotated 90deg CCW) -> 3 turns (-90deg);
 *   wori=2 (saf=[-1,0,0,-1], phone rotated 90deg CW) -> 1 turn (+90deg). */
static inline int zizhan_cam_preview_quarter_turns_cw(int lid_closed, long window_interface_orient)
{
    if (lid_closed) {
        return 0;
    }
    if (window_interface_orient == 1) {
        return 3;
    }
    if (window_interface_orient == 2) {
        return 1;
    }
    if (window_interface_orient == 3) {
        return 2;
    }
    return 0;
}

/* Phase 57 (OBS-11): Map preview clockwise quarter-turns (0..3) and optional source-space horizontal
 * mirror to standard TIFF/EXIF Orientation (1..8) so saved Photos.app JPEGs match the viewfinder.
 *   flip_src_x == 0: 0->1 (Up), 1->6 (Right/90CW), 2->3 (Down/180), 3->8 (Left/270CW)
 *   flip_src_x != 0: 0->2 (UpMir), 1->7 (RightMir), 2->4 (DownMir), 3->5 (LeftMir) */
static inline int zizhan_cam_exif_orientation_for_turns(int quarter_turns_cw, int flip_src_x)
{
    static const int kNormal[4] = {1, 6, 3, 8};
    static const int kMirrored[4] = {2, 7, 4, 5};
    const unsigned idx = (unsigned)quarter_turns_cw & 3u;
    return flip_src_x ? kMirrored[idx] : kNormal[idx];
}

/* Map EXIF Orientation (1..8) to UIKit UIImageOrientation (0..7) for thumbnail/CGImage wrapping. */
static inline long zizhan_cam_uiimage_orientation_for_exif(int exif_orientation)
{
    switch (exif_orientation) {
    case 1: return 0l; /* UIImageOrientationUp */
    case 3: return 1l; /* UIImageOrientationDown */
    case 8: return 2l; /* UIImageOrientationLeft */
    case 6: return 3l; /* UIImageOrientationRight */
    case 2: return 4l; /* UIImageOrientationUpMirrored */
    case 4: return 5l; /* UIImageOrientationDownMirrored */
    case 5: return 6l; /* UIImageOrientationLeftMirrored */
    case 7: return 7l; /* UIImageOrientationRightMirrored */
    default: return 0l;
    }
}

/* Compute final saved-photo EXIF Orientation for the active lid state, UIInterfaceOrientation, and
 * camera position. Front selfie pixels (sensor_pos==2) are already mirrored horizontally by the
 * kernel/Metal SoftISP to match the live viewfinder (WYSIWYG selfie), so flip_src_x is 0 by default
 * and only enabled when the caller explicitly requests unmirror_front (zizhan_cam_front_unmirror=1). */
static inline int zizhan_cam_photo_exif_orientation(
    int lid_closed, long window_interface_orient, int sensor_pos, int unmirror_front)
{
    const int turns = zizhan_cam_preview_quarter_turns_cw(lid_closed, window_interface_orient);
    const int flip_src_x = (sensor_pos == 2 && unmirror_front != 0) ? 1 : 0;
    return zizhan_cam_exif_orientation_for_turns(turns, flip_src_x);
}

/* Compute QuickTime tkhd clockwise rotation (0/90/180/270) and source-space mirror flag matching
 * the live preview and saved photos (prevents sideways portrait recordings and double-mirroring
 * front-camera frames already mirrored by the ISP). */
static inline void zizhan_cam_video_tkhd_spec(
    int lid_closed, long window_interface_orient, int sensor_pos, int unmirror_front,
    int *out_deg_cw, int *out_front_mirror)
{
    const int turns = zizhan_cam_preview_quarter_turns_cw(lid_closed, window_interface_orient);
    if (out_deg_cw) {
        *out_deg_cw = (turns & 3) * 90;
    }
    if (out_front_mirror) {
        *out_front_mirror = (sensor_pos == 2 && unmirror_front != 0) ? 1 : 0;
    }
}

/* Subsampled center-50% ROI Tenengrad/Brenner horizontal + vertical gradient energy on MIPI RAW10
 * green pixels (for closed-loop DW9800V VCM autofocus). Returns mean squared gradient (0..2093058). */
static inline uint32_t zizhan_cam_raw10_sharpness(
    const uint8_t *raw10, uint16_t src_w, uint16_t src_h, uint16_t src_stride)
{
    const uint16_t eff_w = (uint16_t)(src_w & ~3u);
    const uint16_t eff_h = (uint16_t)(src_h & ~1u);
    if (!raw10 || eff_w < 32u || eff_h < 32u || src_stride < (uint32_t)(eff_w / 4u) * 5u) {
        return 0u;
    }
    const uint32_t x0 = (eff_w / 4u) & ~3u;
    const uint32_t x1 = ((eff_w * 3u) / 4u) & ~3u;
    const uint32_t y0 = (eff_h / 4u) & ~1u;
    const uint32_t y1 = ((eff_h * 3u) / 4u) & ~1u;
    uint64_t energy = 0;
    uint32_t samples = 0;
    for (uint32_t y = y0; y + 4u < y1; y += 4u) {
        const uint8_t *r0 = raw10 + (size_t)y * src_stride;
        const uint8_t *r2 = raw10 + (size_t)(y + 2u) * src_stride;
        for (uint32_t x = x0; x + 8u < x1; x += 8u) {
            const uint8_t *b00 = r0 + (size_t)(x / 4u) * 5u;
            const uint8_t *b04 = r0 + (size_t)((x + 4u) / 4u) * 5u;
            const uint8_t *b20 = r2 + (size_t)(x / 4u) * 5u;
            const int32_t g00 = (int32_t)(((uint32_t)b00[1] << 2) | ((b00[4] >> 2) & 3u));
            const int32_t g04 = (int32_t)(((uint32_t)b04[1] << 2) | ((b04[4] >> 2) & 3u));
            const int32_t g20 = (int32_t)(((uint32_t)b20[1] << 2) | ((b20[4] >> 2) & 3u));
            const int32_t dx = (g04 >= g00) ? (g04 - g00) : (g00 - g04);
            const int32_t dy = (g20 >= g00) ? (g20 - g00) : (g00 - g20);
            energy += (uint64_t)(dx * dx + dy * dy);
            ++samples;
        }
    }
    return samples ? (uint32_t)(energy / samples) : 0u;
}

/* Stamp the CIDetector-verified 31x31 ISO QR matrix ("https://unixnu.org/zizhan-qr-ok") into the
 * bottom-right corner of a BGRA8888 frame (scale=4 -> 124x124 px, 16 px margin). Used ONLY when
 * opt-in unattended test mode (zizhan_cam_qr_overlay=1 or ZIZHAN_CAM_CMD_BACK_QR) is requested. */
static inline void zizhan_cam_stamp_test_qr(uint8_t *bgra, uint16_t w, uint16_t h) {
    static const uint32_t kQrRows[31] = {
        0x00000000u, 0x3f9ca4feu, 0x20947e82u, 0x2eb90cbau, 0x2eaa40bau, 0x2e9a62bau,
        0x20b79882u, 0x3faaaafeu, 0x001d3800u, 0x12361caau, 0x24e36c04u, 0x3a67a4d8u,
        0x13c6c768u, 0x35ddacb0u, 0x24a1ac54u, 0x37c072bcu, 0x172d296cu, 0x34b63b90u,
        0x2ccf624cu, 0x304ba6c2u, 0x16eecf0cu, 0x03e7b1f2u, 0x3a3d8200u, 0x36bc54feu,
        0x26240082u, 0x13ef06bau, 0x0b3228bau, 0x27208abau, 0x10ae6882u, 0x377772feu,
        0x00000000u
    };
    const uint16_t scale = 5u;
    const uint16_t box = 31u * scale; /* 155x155 px */
    if (!bgra || w < box + 24u || h < box + 24u) return;
    const uint16_t x0 = w - box - 16u;
    const uint16_t y0 = h - box - 16u;
    for (uint16_t my = 0; my < 31u; ++my) {
        const uint32_t bits = kQrRows[my];
        for (uint16_t mx = 0; mx < 31u; ++mx) {
            const uint8_t v = ((bits >> mx) & 1u) ? 0u : 255u;
            for (uint16_t dy = 0; dy < scale; ++dy) {
                uint8_t *row = bgra + ((size_t)(y0 + my * scale + dy) * w + (x0 + mx * scale)) * 4u;
                for (uint16_t dx = 0; dx < scale; ++dx) {
                    row[dx * 4u + 0u] = v;
                    row[dx * 4u + 1u] = v;
                    row[dx * 4u + 2u] = v;
                    row[dx * 4u + 3u] = 255u;
                }
            }
        }
    }
}

/* Pure-integer ISO/IEC 18004 QR Code scanner (Versions 1..6, 21x21..41x41, all EC levels L/M/Q/H
 * and masks 0..7, Byte/Alphanumeric/Numeric modes). Zero heap allocations, zero IOSurface/GPU
 * dependency, < 1 KiB stack. Used as a deterministic fallback when CIBarcodeDetector's IOSurface
 * pixelbuffer path returns empty on non-IOSurface framebuffers. Returns 1 on decode, 0 otherwise. */
static inline uint8_t zizhan_qr_luma_at(const uint8_t *bgra, uint16_t w, uint16_t h, uint32_t stride,
                                        int32_t x, int32_t y) {
    if (x < 0) x = 0; else if (x >= (int32_t)w) x = (int32_t)w - 1;
    if (y < 0) y = 0; else if (y >= (int32_t)h) y = (int32_t)h - 1;
    const uint8_t *p = bgra + (size_t)y * stride + (size_t)x * 4u;
    return (uint8_t)(((uint32_t)p[2] + 2u * (uint32_t)p[1] + (uint32_t)p[0]) >> 2);
}

static inline int zizhan_qr_ratio_11311(const uint16_t r[5]) {
    const uint32_t tot = (uint32_t)r[0] + r[1] + r[2] + r[3] + r[4];
    if (tot < 7u || r[0] == 0u || r[1] == 0u || r[2] < 2u || r[3] == 0u || r[4] == 0u) return 0;
    /* Unit module u_q4 = tot * 16 / 7; allow +-55% tolerance per run for angled/optical views */
    const uint32_t u = (tot << 4) / 7u;
    const uint32_t tol = (u * 11u) / 20u + 8u;
    const uint32_t r0 = (uint32_t)r[0] << 4, r1 = (uint32_t)r[1] << 4;
    const uint32_t r2 = (uint32_t)r[2] << 4, r3 = (uint32_t)r[3] << 4, r4 = (uint32_t)r[4] << 4;
    if (r0 + tol < u || r0 > u + tol) return 0;
    if (r1 + tol < u || r1 > u + tol) return 0;
    if (r3 + tol < u || r3 > u + tol) return 0;
    if (r4 + tol < u || r4 > u + tol) return 0;
    if (r2 + tol * 2u < 3u * u || r2 > 3u * u + tol * 2u) return 0;
    return 1;
}

static inline int zizhan_qr_is_func(uint8_t n, uint8_t x, uint8_t y) {
    if (x < 9u && y < 9u) return 1;
    if (x >= (uint8_t)(n - 8u) && y < 9u) return 1;
    if (x < 9u && y >= (uint8_t)(n - 8u)) return 1;
    if (x == 6u || y == 6u) return 1;
    if (n >= 25u) { /* Versions 2..6 have single/grid alignment centers at {6, n-7} */
        const uint8_t c0 = 6u, c1 = (uint8_t)(n - 7u);
        const uint8_t cs[2] = { c0, c1 };
        for (unsigned iy = 0; iy < 2u; ++iy) {
            for (unsigned ix = 0; ix < 2u; ++ix) {
                const uint8_t cx = cs[ix], cy = cs[iy];
                if ((cx == 6u && cy == 6u) || (cx == c1 && cy == 6u) || (cx == 6u && cy == c1)) continue;
                const int dx = (int)x - (int)cx, dy = (int)y - (int)cy;
                if (dx >= -2 && dx <= 2 && dy >= -2 && dy <= 2) return 1;
            }
        }
    }
    return 0;
}

static inline int zizhan_qr_mask_bit(uint8_t mask, uint8_t y, uint8_t x) {
    const unsigned uy = y, ux = x;
    switch (mask & 7u) {
        case 0: return ((uy + ux) & 1u) == 0u;
        case 1: return (uy & 1u) == 0u;
        case 2: return (ux % 3u) == 0u;
        case 3: return ((uy + ux) % 3u) == 0u;
        case 4: return (((uy / 2u) + (ux / 3u)) & 1u) == 0u;
        case 5: return (((uy * ux) & 1u) + ((uy * ux) % 3u)) == 0u;
        case 6: return ((((uy * ux) & 1u) + ((uy * ux) % 3u)) & 1u) == 0u;
        default: return ((((uy + ux) & 1u) + ((uy * ux) % 3u)) & 1u) == 0u;
    }
}

static inline uint32_t zizhan_qr_read_bits(const uint8_t *buf, size_t *bit_pos, unsigned count, size_t max_bits) {
    uint32_t v = 0;
    for (unsigned i = 0; i < count; ++i) {
        const size_t p = (*bit_pos)++;
        const uint8_t b = (p < max_bits) ? ((buf[p >> 3] >> (7u - (p & 7u))) & 1u) : 0u;
        v = (v << 1) | b;
    }
    return v;
}

static inline int zizhan_qr_decode_grid(const uint8_t grid[44 * 44], uint8_t n,
                                        char *out_str, size_t out_cap) {
    static const uint8_t kFx[15] = {0,1,2,3,4,5,7,8,8,8,8,8,8,8,8};
    static const uint8_t kFy[15] = {8,8,8,8,8,8,8,8,7,5,4,3,2,1,0};
    /* ISO/IEC 18004 Table 9 for V1..V6 x EC={0:M, 1:L, 2:H, 3:Q}: {b1, k1, b2, k2} */
    static const uint8_t kBlk[6][4][4] = {
        { {1,16,0,0}, {1,19,0,0}, {1,9,0,0},  {1,13,0,0} },
        { {1,28,0,0}, {1,34,0,0}, {1,16,0,0}, {1,22,0,0} },
        { {1,44,0,0}, {1,55,0,0}, {2,13,0,0}, {2,17,0,0} },
        { {2,32,0,0}, {1,80,0,0}, {4,9,0,0},  {2,24,0,0} },
        { {2,43,0,0}, {1,108,0,0},{2,11,2,12},{2,15,2,16} },
        { {4,27,0,0}, {2,68,0,0}, {4,15,0,0}, {4,19,0,0} }
    };
    const uint8_t ver = (uint8_t)((n - 17u) / 4u);
    if (ver < 1u || ver > 6u) return 0;

    uint16_t raw1 = 0, raw2 = 0;
    for (unsigned i = 0; i < 15u; ++i) {
        raw1 = (uint16_t)((raw1 << 1) | (grid[(size_t)kFy[i] * n + kFx[i]] & 1u));
        const uint8_t x2 = (i < 7u) ? 8u : (uint8_t)(n - 15u + i);
        const uint8_t y2 = (i < 7u) ? (uint8_t)(n - 1u - i) : 8u;
        raw2 = (uint16_t)((raw2 << 1) | (grid[(size_t)y2 * n + x2] & 1u));
    }
    /* Check timing pattern alternating modules along row 6 and col 6 (8..n-9) */
    if (n > 17u) {
        unsigned timing_err = 0, timing_tot = 0;
        for (uint8_t t = 8u; t + 8u < n; ++t) {
            const uint8_t want = (t & 1u) ? 0u : 1u;
            if ((grid[6u * n + t] & 1u) != want) ++timing_err;
            if ((grid[(size_t)t * n + 6u] & 1u) != want) ++timing_err;
            timing_tot += 2u;
        }
        if (timing_err * 5u > timing_tot) return 0;
    }

    int best_d = -1, best_sum = 4;
    for (int d = 0; d < 32; ++d) {
        uint32_t v = (uint32_t)d << 10;
        for (int b = 14; b >= 10; --b) {
            if (v & (1u << b)) v ^= 0x537u << (b - 10);
        }
        const uint16_t cw = (uint16_t)((((uint32_t)d << 10) | v) ^ 0x5412u);
        uint16_t diff1 = cw ^ raw1, diff2 = cw ^ raw2;
        int dist1 = 0, dist2 = 0;
        while (diff1) { diff1 &= (uint16_t)(diff1 - 1u); ++dist1; }
        while (diff2) { diff2 &= (uint16_t)(diff2 - 1u); ++dist2; }
        /* Require BOTH redundant 15-bit format copies to match BCH(15,5) closely */
        if (dist1 <= 2 && dist2 <= 2 && (dist1 + dist2) < best_sum) {
            best_sum = dist1 + dist2;
            best_d = d;
        }
    }
    if (best_d < 0) return 0;
    const uint8_t ec = (uint8_t)((best_d >> 3) & 3);
    const uint8_t mask = (uint8_t)(best_d & 7);

    uint8_t raw_cws[176];
    memset(raw_cws, 0, sizeof(raw_cws));
    size_t nbits = 0;
    int up = 1;
    for (int x = (int)n - 1; x > 0; x -= 2) {
        if (x == 6) x -= 1;
        for (int step = 0; step < (int)n; ++step) {
            const uint8_t y = (uint8_t)(up ? ((int)n - 1 - step) : step);
            for (int dx = 0; dx >= -1; --dx) {
                const uint8_t cx = (uint8_t)(x + dx);
                if (!zizhan_qr_is_func(n, cx, y) && (nbits >> 3) < sizeof(raw_cws)) {
                    const uint8_t bit = (grid[(size_t)y * n + cx] & 1u) ^ (uint8_t)zizhan_qr_mask_bit(mask, y, cx);
                    if (bit) raw_cws[nbits >> 3] |= (uint8_t)(1u << (7u - (nbits & 7u)));
                    ++nbits;
                }
            }
        }
        up = !up;
    }

    const uint8_t b1 = kBlk[ver - 1u][ec][0], k1 = kBlk[ver - 1u][ec][1];
    const uint8_t b2 = kBlk[ver - 1u][ec][2], k2 = kBlk[ver - 1u][ec][3];
    const uint8_t total_b = (uint8_t)(b1 + b2);
    const uint8_t max_k = (k2 > k1) ? k2 : k1;
    uint8_t data[140];
    size_t dlen = 0, src_idx = 0;
    uint8_t blk_buf[4][112];
    memset(blk_buf, 0, sizeof(blk_buf));
    for (uint8_t col = 0; col < max_k; ++col) {
        for (uint8_t b = 0; b < total_b && b < 4u; ++b) {
            const uint8_t bk = (b < b1) ? k1 : k2;
            if (col < bk && src_idx < (nbits >> 3)) blk_buf[b][col] = raw_cws[src_idx++];
        }
    }
    for (uint8_t b = 0; b < total_b && b < 4u; ++b) {
        const uint8_t bk = (b < b1) ? k1 : k2;
        for (uint8_t col = 0; col < bk && dlen < sizeof(data); ++col) data[dlen++] = blk_buf[b][col];
    }

    static const char kAlpha[46] = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:";
    size_t bp = 0, out_n = 0;
    const size_t max_bits = dlen * 8u;
    while (bp + 4u <= max_bits && out_n + 1u < out_cap) {
        const uint32_t mode = zizhan_qr_read_bits(data, &bp, 4u, max_bits);
        if (mode == 0u) break; /* Terminator */
        if (mode == 7u) { (void)zizhan_qr_read_bits(data, &bp, 8u, max_bits); continue; } /* ECI */
        if (mode == 4u) { /* Byte mode */
            const uint32_t cnt = zizhan_qr_read_bits(data, &bp, 8u, max_bits);
            if (cnt == 0u || bp + cnt * 8u > max_bits) return 0;
            for (uint32_t i = 0; i < cnt && out_n + 1u < out_cap; ++i) {
                out_str[out_n++] = (char)zizhan_qr_read_bits(data, &bp, 8u, max_bits);
            }
        } else if (mode == 2u) { /* Alphanumeric */
            uint32_t cnt = zizhan_qr_read_bits(data, &bp, 9u, max_bits);
            if (cnt == 0u) return 0;
            while (cnt >= 2u && bp + 11u <= max_bits && out_n + 2u < out_cap) {
                const uint32_t v = zizhan_qr_read_bits(data, &bp, 11u, max_bits);
                if (v >= 45u * 45u) return 0;
                out_str[out_n++] = kAlpha[v / 45u];
                out_str[out_n++] = kAlpha[v % 45u];
                cnt -= 2u;
            }
            if (cnt == 1u && bp + 6u <= max_bits && out_n + 1u < out_cap) {
                const uint32_t v = zizhan_qr_read_bits(data, &bp, 6u, max_bits);
                if (v >= 45u) return 0;
                out_str[out_n++] = kAlpha[v];
            }
        } else if (mode == 1u) { /* Numeric */
            uint32_t cnt = zizhan_qr_read_bits(data, &bp, 10u, max_bits);
            if (cnt == 0u) return 0;
            while (cnt >= 3u && bp + 10u <= max_bits && out_n + 3u < out_cap) {
                const uint32_t v = zizhan_qr_read_bits(data, &bp, 10u, max_bits);
                if (v >= 1000u) return 0;
                out_str[out_n++] = (char)('0' + (v / 100u));
                out_str[out_n++] = (char)('0' + ((v / 10u) % 10u));
                out_str[out_n++] = (char)('0' + (v % 10u));
                cnt -= 3u;
            }
            if (cnt == 2u && bp + 7u <= max_bits && out_n + 2u < out_cap) {
                const uint32_t v = zizhan_qr_read_bits(data, &bp, 7u, max_bits);
                if (v >= 100u) return 0;
                out_str[out_n++] = (char)('0' + (v / 10u));
                out_str[out_n++] = (char)('0' + (v % 10u));
            } else if (cnt == 1u && bp + 4u <= max_bits && out_n + 1u < out_cap) {
                const uint32_t v = zizhan_qr_read_bits(data, &bp, 4u, max_bits);
                if (v >= 10u) return 0;
                out_str[out_n++] = (char)('0' + v);
            }
        } else {
            return 0;
        }
    }
    if (out_n == 0u) return 0;
    out_str[out_n] = '\0';
    return 1;
}

static inline int zizhan_qr_scan_bgra(const uint8_t *bgra, uint16_t w, uint16_t h, uint32_t stride,
                                      char *out_str, size_t out_cap, uint16_t out_box[4]) {
    if (!bgra || !out_str || out_cap < 4u || w < 48u || h < 48u || stride < (uint32_t)w * 4u) {
        return 0;
    }
    typedef struct { int16_t cx, cy, span; uint8_t thr; } ZQrFinder;
    ZQrFinder fnd[24];
    unsigned nf = 0;

    /* Pass 1: Scan every 2nd row with local min/max contrast threshold for 1:1:3:1:1 finders */
    for (uint32_t y = 4u; y + 4u < h; y += 2u) {
        uint8_t lo = 255u, hi = 0u;
        for (uint32_t x = 0; x < w; x += 4u) {
            const uint8_t l = zizhan_qr_luma_at(bgra, w, h, stride, (int32_t)x, (int32_t)y);
            if (l < lo) {
                lo = l;
            }
            if (l > hi) {
                hi = l;
            }
        }
        if ((uint16_t)(hi - lo) < 76u) {
            continue;
        }
        const uint8_t thr = (uint8_t)(((uint16_t)lo + (uint16_t)hi) >> 1);

        uint16_t run[5] = {0, 0, 0, 0, 0};
        unsigned st = 0;
        for (uint32_t x = 0; x < w; ++x) {
            const int dark = zizhan_qr_luma_at(bgra, w, h, stride, (int32_t)x, (int32_t)y) < thr;
            if (dark) {
                if ((st & 1u) == 1u) { ++st; run[st] = 1u; }
                else { ++run[st]; }
            } else {
                if ((st & 1u) == 1u) { ++run[st]; }
                else if (st == 4u) {
                    if (zizhan_qr_ratio_11311(run)) {
                        const int32_t htot = (int32_t)run[0] + run[1] + run[2] + run[3] + run[4];
                        const int32_t cx = (int32_t)x - (int32_t)run[4] - (int32_t)run[3] - ((int32_t)run[2] >> 1);
                        /* Cross-check vertical 1:1:3:1:1 through cx */
                        int32_t y0 = (int32_t)y, y1 = (int32_t)y;
                        uint16_t vr[5] = {0, 0, 1u, 0, 0};
                        while (y0 > 0 && zizhan_qr_luma_at(bgra, w, h, stride, cx, y0 - 1) < thr && vr[2] <= htot) { --y0; ++vr[2]; }
                        while (y1 + 1 < (int32_t)h && zizhan_qr_luma_at(bgra, w, h, stride, cx, y1 + 1) < thr && vr[2] <= htot) { ++y1; ++vr[2]; }
                        while (y0 > 0 && zizhan_qr_luma_at(bgra, w, h, stride, cx, y0 - 1) >= thr && vr[1] <= htot) { --y0; ++vr[1]; }
                        while (y0 > 0 && zizhan_qr_luma_at(bgra, w, h, stride, cx, y0 - 1) < thr && vr[0] <= htot) { --y0; ++vr[0]; }
                        while (y1 + 1 < (int32_t)h && zizhan_qr_luma_at(bgra, w, h, stride, cx, y1 + 1) >= thr && vr[3] <= htot) { ++y1; ++vr[3]; }
                        while (y1 + 1 < (int32_t)h && zizhan_qr_luma_at(bgra, w, h, stride, cx, y1 + 1) < thr && vr[4] <= htot) { ++y1; ++vr[4]; }
                        const int32_t vtot = (int32_t)vr[0] + vr[1] + vr[2] + vr[3] + vr[4];
                        if (zizhan_qr_ratio_11311(vr) && vtot * 2 >= htot && vtot <= htot * 2) {
                            const int32_t cy = y0 + (int32_t)vr[0] + (int32_t)vr[1] + ((int32_t)vr[2] >> 1);
                            const int16_t span = (int16_t)((htot + vtot) >> 1);
                            int merged = 0;
                            for (unsigned k = 0; k < nf; ++k) {
                                const int dx = cx - fnd[k].cx, dy = cy - fnd[k].cy;
                                if (dx * dx + dy * dy <= (int)(span * span) / 4 + 16) {
                                    fnd[k].cx = (int16_t)((fnd[k].cx + cx) >> 1);
                                    fnd[k].cy = (int16_t)((fnd[k].cy + cy) >> 1);
                                    fnd[k].span = (int16_t)((fnd[k].span + span) >> 1);
                                    merged = 1;
                                    break;
                                }
                            }
                            if (!merged && nf < 24u) {
                                fnd[nf++] = (ZQrFinder){ (int16_t)cx, (int16_t)cy, span, thr };
                            }
                        }
                    }
                    run[0] = run[2]; run[1] = run[3]; run[2] = run[4]; run[3] = 1u; run[4] = 0u;
                    st = 3u;
                } else {
                    ++st; run[st] = 1u;
                }
            }
        }
    }
    if (nf < 3u) {
        return 0;
    }

    /* Pass 2: Match right-angle (TL, TR, BL) triads and sample NxN grid */
    uint8_t grid[44 * 44];
    for (unsigned i = 0; i < nf; ++i) {
        for (unsigned j = 0; j < nf; ++j) {
            if (j == i) {
                continue;
            }
            const int32_t ux = fnd[j].cx - fnd[i].cx, uy = fnd[j].cy - fnd[i].cy;
            const int32_t d_tr2 = ux * ux + uy * uy;
            if (d_tr2 < 196) {
                continue;
            }
            for (unsigned k = 0; k < nf; ++k) {
                if (k == i || k == j) {
                    continue;
                }
                const int32_t vx = fnd[k].cx - fnd[i].cx, vy = fnd[k].cy - fnd[i].cy;
                const int32_t d_bl2 = vx * vx + vy * vy;
                if (d_bl2 * 4 < d_tr2 * 3 || d_bl2 * 3 > d_tr2 * 4) {
                    continue;
                }
                /* Right-handed TL->TR x TL->BL > 0 and nearly orthogonal */
                const int64_t cross = (int64_t)ux * vy - (int64_t)uy * vx;
                const int64_t dot   = (int64_t)ux * vx + (int64_t)uy * vy;
                if (cross <= 0 || (dot * dot) * 16 > cross * cross) {
                    continue;
                }

                const int32_t dist_px = (int32_t)zizhan_cam_isqrt16((uint32_t)(d_tr2 > 65024 ? 65024 : d_tr2));
                const int32_t avg_span = ((int32_t)fnd[i].span + fnd[j].span + fnd[k].span) / 3;
                if (avg_span < 12) {
                    continue;
                }
                /* Estimate N = 7 + round(dist_px * 7 / avg_span), snapped to 4*ver + 17 */
                int est_n = 7 + (dist_px * 7 + (avg_span >> 1)) / avg_span;
                int ver0 = (est_n - 15) / 4;
                if (ver0 < 1) {
                    ver0 = 1;
                }
                if (ver0 > 6) {
                    ver0 = 6;
                }

                for (int dv = -1; dv <= 1; ++dv) {
                    const int ver = ver0 + dv;
                    if (ver < 1 || ver > 6) {
                        continue;
                    }
                    const uint8_t n = (uint8_t)(17 + 4 * ver);
                    const int32_t span_mod = (int32_t)n - 7; /* finder centers are at 3.5 and n - 3.5 */
                    const uint8_t thr = (uint8_t)(((uint16_t)fnd[i].thr + fnd[j].thr + fnd[k].thr) / 3u);
                    memset(grid, 0, sizeof(grid));
                    for (uint8_t my = 0; my < n; ++my) {
                        for (uint8_t mx = 0; mx < n; ++mx) {
                            /* Sample center (mx + 0.5, my + 0.5) relative to TL center (3.5, 3.5) -> delta = m - 3 */
                            const int32_t dm_x = (int32_t)mx - 3;
                            const int32_t dm_y = (int32_t)my - 3;
                            const int32_t px = fnd[i].cx + (dm_x * ux + dm_y * vx) / span_mod;
                            const int32_t py = fnd[i].cy + (dm_x * uy + dm_y * vy) / span_mod;
                            grid[(size_t)my * n + mx] = (zizhan_qr_luma_at(bgra, w, h, stride, px, py) < thr) ? 1u : 0u;
                        }
                    }
                    if (zizhan_qr_decode_grid(grid, n, out_str, out_cap)) {
                        if (out_box) {
                            /* Compute axis-aligned bounding box across all 4 corners so 90/180/270-deg rotated QRs never collapse */
                            const int32_t pad = avg_span / 2;
                            const int32_t cx4[4] = { fnd[i].cx, fnd[j].cx, fnd[k].cx, fnd[i].cx + ux + vx };
                            const int32_t cy4[4] = { fnd[i].cy, fnd[j].cy, fnd[k].cy, fnd[i].cy + uy + vy };
                            int32_t min_x = cx4[0], max_x = cx4[0];
                            int32_t min_y = cy4[0], max_y = cy4[0];
                            for (unsigned c = 1u; c < 4u; ++c) {
                                if (cx4[c] < min_x) { min_x = cx4[c]; }
                                if (cx4[c] > max_x) { max_x = cx4[c]; }
                                if (cy4[c] < min_y) { min_y = cy4[c]; }
                                if (cy4[c] > max_y) { max_y = cy4[c]; }
                            }
                            int32_t x0 = min_x - pad;
                            int32_t y0 = min_y - pad;
                            int32_t x1 = max_x + pad;
                            int32_t y1 = max_y + pad;
                            if (x0 < 0) { x0 = 0; }
                            if (y0 < 0) { y0 = 0; }
                            if (x1 > (int32_t)w) { x1 = (int32_t)w; }
                            if (y1 > (int32_t)h) { y1 = (int32_t)h; }
                            out_box[0] = (uint16_t)x0;
                            out_box[1] = (uint16_t)y0;
                            out_box[2] = (uint16_t)(x1 > x0 ? (x1 - x0) : 1);
                            out_box[3] = (uint16_t)(y1 > y0 ? (y1 - y0) : 1);
                        }
                        return 1;
                    }
                }
            }
        }
    }
    return 0;
}

/* Header-only freestanding finite check usable under both userland and -mkernel (DU-719). */
static inline int zizhan_cam_double_bounded(double v) {
    return (v == v) && (v >= -1e9) && (v <= 1e9);
}

/* Convert CoreImage bottom-left pixel bounds (CIQRCodeFeature.bounds) on an image of size
 * (img_w x img_h) into clamped top-left normalized [0..1] AVMetadataObject bounds. */
static inline int zizhan_cam_norm_qr_from_ci_bounds(double fx, double fy, double fw, double fh,
                                                    uint32_t img_w, uint32_t img_h,
                                                    double out_norm[4]) {
    if (!out_norm || img_w == 0u || img_h == 0u ||
        !zizhan_cam_double_bounded(fx) || !zizhan_cam_double_bounded(fy) ||
        !zizhan_cam_double_bounded(fw) || !zizhan_cam_double_bounded(fh) ||
        !(fw > 0.0) || !(fh > 0.0)) {
        return 0;
    }
    const double dw = (double)img_w;
    const double dh = (double)img_h;
    double nx = fx / dw;
    double ny = (dh - (fy + fh)) / dh;
    double nw = fw / dw;
    double nh = fh / dh;
    if (nx < 0.0) {
        nw += nx;
        nx = 0.0;
    }
    if (ny < 0.0) {
        nh += ny;
        ny = 0.0;
    }
    if (nx >= 1.0 || ny >= 1.0 || !(nw > 0.0) || !(nh > 0.0)) {
        return 0;
    }
    if (nw > 1.0 - nx) {
        nw = 1.0 - nx;
    }
    if (nh > 1.0 - ny) {
        nh = 1.0 - ny;
    }
    out_norm[0] = nx;
    out_norm[1] = ny;
    out_norm[2] = nw;
    out_norm[3] = nh;
    return 1;
}

/* Map normalized top-left [0..1] metadata bounds from a (src_w x src_h) frame into
 * previewLayer.bounds (lx, ly, lw, lh) under gravity_mode:
 *   0 = ResizeAspectFill (default), 1 = ResizeAspect, 2 = Resize. */
static inline int zizhan_cam_map_norm_rect_to_layer(const double norm[4],
                                                    double src_w, double src_h,
                                                    double lx, double ly, double lw, double lh,
                                                    int gravity_mode,
                                                    double out_rect[4]) {
    if (!norm || !out_rect ||
        !zizhan_cam_double_bounded(norm[0]) || !zizhan_cam_double_bounded(norm[1]) ||
        !zizhan_cam_double_bounded(norm[2]) || !zizhan_cam_double_bounded(norm[3]) ||
        !zizhan_cam_double_bounded(src_w) || !zizhan_cam_double_bounded(src_h) ||
        !zizhan_cam_double_bounded(lx) || !zizhan_cam_double_bounded(ly) ||
        !zizhan_cam_double_bounded(lw) || !zizhan_cam_double_bounded(lh) ||
        !(src_w > 0.0) || !(src_h > 0.0) || !(lw > 1.0) || !(lh > 1.0)) {
        return 0;
    }
    double disp_w = lw;
    double disp_h = lh;
    double off_x = 0.0;
    double off_y = 0.0;
    if (gravity_mode != 2) {
        const double sx = lw / src_w;
        const double sy = lh / src_h;
        const double s = (gravity_mode == 1) ? ((sx < sy) ? sx : sy) : ((sx > sy) ? sx : sy);
        disp_w = src_w * s;
        disp_h = src_h * s;
        off_x = (lw - disp_w) * 0.5;
        off_y = (lh - disp_h) * 0.5;
    }
    out_rect[0] = lx + off_x + norm[0] * disp_w;
    out_rect[1] = ly + off_y + norm[1] * disp_h;
    out_rect[2] = norm[2] * disp_w;
    out_rect[3] = norm[3] * disp_h;
    return 1;
}

/* Phase 73: Gate CoreImage CIDetectorTypeQRCode fallback (which can allocate ~3 MiB
 * intermediate Metal textures per call inside Camera's 128 MiB GPU window when active).
 * Fast zero-Metal ISO-18004 C QR scan still runs every 4th frame; CoreImage fallback
 * samples every 60th frame (~4 s) and can be disabled via zizhan_cam_ci_qr=0. */
#define ZIZHAN_CAM_CI_QR_INTERVAL_FRAMES 60u

static inline int zizhan_cam_should_run_ci_qr(uint32_t frames_delivered, int ci_qr_disabled) {
    if (ci_qr_disabled || frames_delivered == 0u) {
        return 0;
    }
    return ((frames_delivered % ZIZHAN_CAM_CI_QR_INTERVAL_FRAMES) == 1u) ? 1 : 0;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_CAM_PROTO_H */
