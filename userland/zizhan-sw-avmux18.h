/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure-C dual-track MJPEG + 48 kHz 16-bit mono LPCM passthrough timing &
 * framing helper for zero-VPU software camera recording (DU-142 -> Phase 8).
 *
 * Keeps video and audio PTS strictly monotonic on a shared 1 MHz / 48 kHz
 * timeline, computes A/V drift in milliseconds, and enforces hard bounds on
 * recording duration and PCM packet sizes so AVAssetWriter passthrough
 * (`outputSettings: nil`) never invokes VTCompressionSession or hardware encoders.
 */
#ifndef ZIZHAN_SW_AVMUX18_H
#define ZIZHAN_SW_AVMUX18_H

#include <stdbool.h>
#include <stdint.h>

#define ZAVMUX_AUDIO_SAMPLE_RATE 48000u
#define ZAVMUX_AUDIO_CHANNELS 1u
#define ZAVMUX_AUDIO_BYTES_PER_SAMPLE 2u
#define ZAVMUX_AUDIO_CHUNK_SAMPLES 960u /* 20 ms at 48 kHz */
#define ZAVMUX_MAX_VIDEO_FRAMES 900u    /* 60 s at 15 fps */
#define ZAVMUX_MAX_AUDIO_SAMPLES (ZAVMUX_AUDIO_SAMPLE_RATE * 60u)
#define ZAVMUX_MIN_VIDEO_GAP_US 66000ull
#define ZAVMUX_MAX_DRIFT_MS 120

typedef struct {
    uint64_t start_us;
    uint64_t last_video_pts_us;
    uint32_t video_frames;
    uint64_t audio_samples;
    bool active;
    bool audio_enabled;
} zavmux_state_t;

static inline void zavmux_init(zavmux_state_t *st, uint64_t start_us, bool audio_enabled) {
    if (!st) {
        return;
    }
    st->start_us = start_us;
    st->last_video_pts_us = 0ull;
    st->video_frames = 0u;
    st->audio_samples = 0ull;
    st->active = true;
    st->audio_enabled = audio_enabled;
}

static inline bool zavmux_accept_video_frame(zavmux_state_t *st, uint64_t now_us, uint64_t *out_pts_us) {
    if (!st || !st->active || !out_pts_us) {
        return false;
    }
    if (st->video_frames >= ZAVMUX_MAX_VIDEO_FRAMES) {
        return false;
    }
    uint64_t rel_us = (now_us >= st->start_us) ? (now_us - st->start_us) : 0ull;
    if (st->video_frames > 0u) {
        if (st->last_video_pts_us > UINT64_MAX - ZAVMUX_MIN_VIDEO_GAP_US) {
            return false;
        }
        if (rel_us < st->last_video_pts_us + ZAVMUX_MIN_VIDEO_GAP_US) {
            return false;
        }
    }
    *out_pts_us = rel_us;
    st->last_video_pts_us = rel_us;
    st->video_frames++;
    return true;
}

static inline bool zavmux_accept_audio_chunk(zavmux_state_t *st, uint32_t num_samples, uint64_t *out_sample_pts) {
    if (!st || !st->active || !st->audio_enabled || !out_sample_pts) {
        return false;
    }
    if (num_samples == 0u || num_samples > (ZAVMUX_AUDIO_SAMPLE_RATE / 4u)) {
        return false;
    }
    if (st->audio_samples + (uint64_t)num_samples > ZAVMUX_MAX_AUDIO_SAMPLES) {
        return false;
    }
    *out_sample_pts = st->audio_samples;
    st->audio_samples += (uint64_t)num_samples;
    return true;
}

/* DU-432: Compute clamped 48 kHz audio samples due for a given video PTS, bounded both
 * by the per-chunk cap (250 ms) and remaining ZAVMUX_MAX_AUDIO_SAMPLES headroom so the
 * final frame near the 60 s segment cap never drops its tail LPCM chunk. */
static inline uint32_t zavmux_samples_due_clamped(const zavmux_state_t *st, uint64_t video_pts_us) {
    if (!st || !st->active || !st->audio_enabled) {
        return 0u;
    }
    if (st->audio_samples >= ZAVMUX_MAX_AUDIO_SAMPLES) {
        return 0u;
    }
    uint64_t target_samples = ZAVMUX_MAX_AUDIO_SAMPLES;
    if (video_pts_us <= 60000000ull) {
        target_samples = ((video_pts_us + 66667ull) * ZAVMUX_AUDIO_SAMPLE_RATE) / 1000000ull;
        if (target_samples > ZAVMUX_MAX_AUDIO_SAMPLES) {
            target_samples = ZAVMUX_MAX_AUDIO_SAMPLES;
        }
    }
    if (target_samples <= st->audio_samples) {
        return 0u;
    }
    uint64_t delta = target_samples - st->audio_samples;
    const uint64_t max_chunk = (uint64_t)(ZAVMUX_AUDIO_SAMPLE_RATE / 4u);
    if (delta > max_chunk) {
        delta = max_chunk;
    }
    const uint64_t rem = ZAVMUX_MAX_AUDIO_SAMPLES - st->audio_samples;
    if (delta > rem) {
        delta = rem;
    }
    return (uint32_t)delta;
}

/* DU-432: Roll back a tentatively accepted audio chunk if AVAssetWriterInput
 * appendSampleBuffer: or CMBlockBuffer creation fails, preventing permanent PTS gaps. */
static inline void zavmux_rollback_audio_chunk(zavmux_state_t *st, uint32_t num_samples) {
    if (!st) {
        return;
    }
    if (st->audio_samples >= (uint64_t)num_samples) {
        st->audio_samples -= (uint64_t)num_samples;
    } else {
        st->audio_samples = 0ull;
    }
}

static inline uint32_t zavmux_audio_chunk_bytes(uint32_t num_samples) {
    return num_samples * ZAVMUX_AUDIO_CHANNELS * ZAVMUX_AUDIO_BYTES_PER_SAMPLE;
}

static inline int64_t zavmux_drift_ms(const zavmux_state_t *st) {
    if (!st || !st->audio_enabled || st->video_frames == 0u || st->audio_samples == 0ull) {
        return 0;
    }
    int64_t v_ms = (int64_t)(st->last_video_pts_us / 1000ull);
    int64_t a_ms = (int64_t)((st->audio_samples * 1000ull) / ZAVMUX_AUDIO_SAMPLE_RATE);
    return a_ms - v_ms;
}

/* DU-475: True end-of-track A/V lip-sync drift comparing audio duration against
 * video track end (last_video_pts_us + nominal 15 fps frame duration 66.667 ms).
 * With zavmux_samples_due_clamped(), |end_drift_ms| stays within <= 2 ms. */
static inline int64_t zavmux_end_drift_ms(const zavmux_state_t *st) {
    if (!st || !st->audio_enabled || st->video_frames == 0u || st->audio_samples == 0ull) {
        return 0;
    }
    int64_t v_end_ms = (int64_t)((st->last_video_pts_us + 66667ull) / 1000ull);
    int64_t a_end_ms = (int64_t)((st->audio_samples * 1000ull) / ZAVMUX_AUDIO_SAMPLE_RATE);
    return a_end_ms - v_end_ms;
}

static inline bool zavmux_drift_within_budget(const zavmux_state_t *st) {
    int64_t d = zavmux_drift_ms(st);
    return (d >= -ZAVMUX_MAX_DRIFT_MS) && (d <= ZAVMUX_MAX_DRIFT_MS);
}

/* DU-213: QuickTime `tkhd` 3x3 fixed-point matrix (16.16 for a,b,c,d,tx,ty;
 * 2.30 for u,v,w) and matching CoreGraphics CGAffineTransform components for
 * 4-way camera recording orientation + front-camera horizontal mirror. */
typedef struct {
    double a;
    double b;
    double c;
    double d;
    double tx;
    double ty;
    int32_t qt_matrix[9]; /* [a, b, u, c, d, v, tx, ty, w] */
} zavmux_tkhd_matrix_t;

static inline int zavmux_norm_deg(int deg_cw) {
    int m = deg_cw % 360;
    if (m < 0) {
        m += 360;
    }
    if (m == 90 || m == 180 || m == 270) {
        return m;
    }
    return 0;
}

static inline void zavmux_build_tkhd_transform(int deg_cw, bool front_mirror,
                                               uint32_t width, uint32_t height,
                                               zavmux_tkhd_matrix_t *out) {
    if (!out) {
        return;
    }
    const int rot = zavmux_norm_deg(deg_cw);
    double a = 1.0, b = 0.0, c = 0.0, d = 1.0, tx = 0.0, ty = 0.0;
    const uint32_t cw = (width > 32767u) ? 32767u : width;
    const uint32_t ch = (height > 32767u) ? 32767u : height;
    const double w = (double)cw;
    const double h = (double)ch;
    if (rot == 90) {
        a = 0.0; b = 1.0; c = -1.0; d = 0.0; tx = h; ty = 0.0;
    } else if (rot == 180) {
        a = -1.0; b = 0.0; c = 0.0; d = -1.0; tx = w; ty = h;
    } else if (rot == 270) {
        a = 0.0; b = -1.0; c = 1.0; d = 0.0; tx = 0.0; ty = w;
    }
    if (front_mirror) {
        /* Mirror horizontally in source pixel space: x' = w - x -> pre-multiply by [-1 0; 0 1; w 0] */
        const double ma = -a;
        const double mb = -b;
        const double mtx = a * w + tx;
        const double mty = b * w + ty;
        a = ma;
        b = mb;
        tx = mtx;
        ty = mty;
    }
    out->a = a;
    out->b = b;
    out->c = c;
    out->d = d;
    out->tx = tx;
    out->ty = ty;
    out->qt_matrix[0] = (int32_t)(a * 65536.0);
    out->qt_matrix[1] = (int32_t)(b * 65536.0);
    out->qt_matrix[2] = 0;
    out->qt_matrix[3] = (int32_t)(c * 65536.0);
    out->qt_matrix[4] = (int32_t)(d * 65536.0);
    out->qt_matrix[5] = 0;
    out->qt_matrix[6] = (int32_t)(tx * 65536.0);
    out->qt_matrix[7] = (int32_t)(ty * 65536.0);
    out->qt_matrix[8] = 0x40000000; /* 1.0 in 2.30 fixed-point */
}

/* Parse clockwise rotation (0/90/180/270) and mirror flag back from a QuickTime tkhd 3x3 matrix. */
static inline int zavmux_parse_tkhd_rotation_deg(const int32_t qt_matrix[9], bool *out_mirrored) {
    if (!qt_matrix) {
        return -1;
    }
    const int64_t a = qt_matrix[0] / 65536;
    const int64_t b = qt_matrix[1] / 65536;
    const int64_t c = qt_matrix[3] / 65536;
    const int64_t d = qt_matrix[4] / 65536;
    const int64_t det = a * d - b * c;
    if (det != 1 && det != -1) {
        return -1;
    }
    const bool mirrored = (det < 0);
    if (out_mirrored) {
        *out_mirrored = mirrored;
    }
    const int64_t ua = mirrored ? -a : a;
    const int64_t ub = mirrored ? -b : b;
    if (ua == 1 && ub == 0 && c == 0 && d == 1) {
        return 0;
    }
    if (ua == 0 && ub == 1 && c == -1 && d == 0) {
        return 90;
    }
    if (ua == -1 && ub == 0 && c == 0 && d == -1) {
        return 180;
    }
    if (ua == 0 && ub == -1 && c == 1 && d == 0) {
        return 270;
    }
    return -1;
}

#endif /* ZIZHAN_SW_AVMUX18_H */
