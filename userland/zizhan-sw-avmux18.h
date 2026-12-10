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

static inline bool zavmux_drift_within_budget(const zavmux_state_t *st) {
    int64_t d = zavmux_drift_ms(st);
    return (d >= -ZAVMUX_MAX_DRIFT_MS) && (d <= ZAVMUX_MAX_DRIFT_MS);
}

#endif /* ZIZHAN_SW_AVMUX18_H */
