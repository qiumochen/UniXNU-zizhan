/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdio.h>
#include "zizhan-sw-avmux18.h"

int main(void) {
    zavmux_state_t st;
    zavmux_init(&st, 1000000ull, true);

    /* 2 seconds of 15 fps video (30 frames) + 48 kHz 20 ms mono LPCM (100 chunks = 96,000 samples) */
    uint64_t prev_v = 0ull;
    for (unsigned i = 0; i < 30u; ++i) {
        uint64_t pts = 0ull;
        uint64_t ts = 1000000ull + (uint64_t)i * 66667ull;
        assert(zavmux_accept_video_frame(&st, ts, &pts));
        if (i > 0u) {
            assert(pts > prev_v);
        }
        prev_v = pts;
        /* Sub-threshold duplicate frame 10 ms later must be throttled */
        uint64_t dup = 0ull;
        assert(!zavmux_accept_video_frame(&st, ts + 10000ull, &dup));
    }
    assert(st.video_frames == 30u);

    uint64_t expected_sample = 0ull;
    for (unsigned c = 0; c < 100u; ++c) {
        uint64_t spts = 0ull;
        assert(zavmux_accept_audio_chunk(&st, ZAVMUX_AUDIO_CHUNK_SAMPLES, &spts));
        assert(spts == expected_sample);
        expected_sample += ZAVMUX_AUDIO_CHUNK_SAMPLES;
    }
    assert(st.audio_samples == 96000ull);
    assert(zavmux_audio_chunk_bytes(ZAVMUX_AUDIO_CHUNK_SAMPLES) == 1920u);

    /* Drift between 2000 ms audio and 1933 ms last-video-frame is ~67 ms (within 120 ms budget) */
    int64_t drift = zavmux_drift_ms(&st);
    assert(drift >= 60 && drift <= 75);
    assert(zavmux_drift_within_budget(&st));

    /* Oversized or zero audio chunk must be rejected */
    uint64_t bad = 0ull;
    assert(!zavmux_accept_audio_chunk(&st, 0u, &bad));
    assert(!zavmux_accept_audio_chunk(&st, 20000u, &bad));

    /* Audio-disabled mode rejects audio cleanly and reports 0 drift */
    zavmux_state_t v_only;
    zavmux_init(&v_only, 500ull, false);
    assert(!zavmux_accept_audio_chunk(&v_only, ZAVMUX_AUDIO_CHUNK_SAMPLES, &bad));
    assert(zavmux_drift_ms(&v_only) == 0);

    /* Hard 60 s duration caps */
    zavmux_state_t cap;
    zavmux_init(&cap, 0ull, true);
    cap.video_frames = ZAVMUX_MAX_VIDEO_FRAMES;
    assert(!zavmux_accept_video_frame(&cap, 99999999ull, &bad));
    cap.audio_samples = ZAVMUX_MAX_AUDIO_SAMPLES;
    assert(!zavmux_accept_audio_chunk(&cap, ZAVMUX_AUDIO_CHUNK_SAMPLES, &bad));

    printf("PASS sw-avmux18: 30 video frames + 100 LPCM chunks (drift=%lld ms, bounds enforced)\n",
           (long long)drift);
    return 0;
}
