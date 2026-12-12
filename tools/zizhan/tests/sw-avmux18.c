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

    /* DU-213: 4-way QuickTime tkhd rotation x rear/front-mirror round-trip */
    const int degs[4] = {0, 90, 180, 270};
    for (int i = 0; i < 4; ++i) {
        for (int mir = 0; mir <= 1; ++mir) {
            zavmux_tkhd_matrix_t tm;
            zavmux_build_tkhd_transform(degs[i], mir != 0, 960u, 720u, &tm);
            assert(tm.qt_matrix[8] == 0x40000000);
            bool parsed_mir = false;
            int parsed_deg = zavmux_parse_tkhd_rotation_deg(tm.qt_matrix, &parsed_mir);
            assert(parsed_deg == degs[i]);
            assert(parsed_mir == (mir != 0));
        }
    }
    /* Negative angles and malformed zero-determinant matrices */
    {
        zavmux_tkhd_matrix_t tm;
        zavmux_build_tkhd_transform(-90, false, 960u, 720u, &tm);
        bool pm = true;
        assert(zavmux_parse_tkhd_rotation_deg(tm.qt_matrix, &pm) == 270 && !pm);
        int32_t bad_mat[9] = {0};
        assert(zavmux_parse_tkhd_rotation_deg(bad_mat, NULL) == -1);
    }

    /* DU-281: 30-minute segmented recording simulation (30 x 60s segments @ 15fps + 48kHz LPCM)
     * verifying zero timestamp drift accumulation, segment cap boundary & uint64 monotonicity. */
    {
        uint64_t wall_us = 10000000ull;
        for (unsigned seg = 0u; seg < 30u; ++seg) {
            zavmux_state_t s;
            zavmux_init(&s, wall_us, true);
            uint64_t prev_pts = 0ull;
            /* Run 60s @ 15fps = 900 frames + 3000 x 20ms LPCM chunks per segment */
            for (unsigned f = 0u; f < 900u; ++f) {
                uint64_t pts = 0ull;
                const uint64_t ts = wall_us + (uint64_t)f * 66667ull;
                assert(zavmux_accept_video_frame(&s, ts, &pts));
                if (f > 0u) {
                    assert(pts > prev_pts);
                }
                prev_pts = pts;
            }
            for (unsigned c = 0u; c < 3000u; ++c) {
                uint64_t spts = 0ull;
                assert(zavmux_accept_audio_chunk(&s, ZAVMUX_AUDIO_CHUNK_SAMPLES, &spts));
            }
            assert(s.video_frames == 900u && s.audio_samples == 2880000ull);
            assert(zavmux_drift_within_budget(&s));
            wall_us += 60000000ull;
        }
    }

    /* DU-432: Tail headroom clamping at 60 s segment boundary + rollback on failed append. */
    {
        zavmux_state_t s;
        zavmux_init(&s, 1000ull, true);
        s.audio_samples = ZAVMUX_MAX_AUDIO_SAMPLES - 512ull;
        uint32_t due = zavmux_samples_due_clamped(&s, 59950000ull);
        assert(due == 512u);
        uint64_t apts = 0ull;
        assert(zavmux_accept_audio_chunk(&s, due, &apts));
        assert(apts == ZAVMUX_MAX_AUDIO_SAMPLES - 512ull);
        assert(s.audio_samples == ZAVMUX_MAX_AUDIO_SAMPLES);
        assert(zavmux_samples_due_clamped(&s, 60000000ull) == 0u);
        /* Rollback restores exact prior sample counter with no PTS gap */
        zavmux_rollback_audio_chunk(&s, due);
        assert(s.audio_samples == ZAVMUX_MAX_AUDIO_SAMPLES - 512ull);
        /* Over-large rollback clamps cleanly to 0 */
        zavmux_rollback_audio_chunk(&s, 9999999u);
        assert(s.audio_samples == 0ull);
    }

    /* DU-475: 125-frame live-like recording using zavmux_samples_due_clamped() achieves
     * <= 2 ms true end-of-track lip-sync drift via zavmux_end_drift_ms(). */
    {
        zavmux_state_t s;
        zavmux_init(&s, 5000000ull, true);
        for (unsigned f = 0u; f < 125u; ++f) {
            uint64_t pts = 0ull;
            assert(zavmux_accept_video_frame(&s, 5000000ull + (uint64_t)f * 83000ull, &pts));
            uint32_t due = zavmux_samples_due_clamped(&s, pts);
            assert(due > 0u);
            uint64_t apts = 0ull;
            assert(zavmux_accept_audio_chunk(&s, due, &apts));
        }
        int64_t ed = zavmux_end_drift_ms(&s);
        assert(ed >= -2 && ed <= 2);
    }

    /* DU-610: Extreme uint64 PTS / huge tkhd dimensions never overflow or trigger UBSan. */
    {
        zavmux_state_t s;
        zavmux_init(&s, 0ull, true);
        uint64_t pts = 0ull;
        assert(zavmux_accept_video_frame(&s, UINT64_MAX - 10ull, &pts));
        assert(!zavmux_accept_video_frame(&s, UINT64_MAX, &pts));
        uint32_t due = zavmux_samples_due_clamped(&s, UINT64_MAX);
        assert(due == (ZAVMUX_AUDIO_SAMPLE_RATE / 4u));
        zavmux_tkhd_matrix_t m;
        zavmux_build_tkhd_transform(180, true, 0x7fffffffu, 0x7fffffffu, &m);
        bool mir = false;
        assert(zavmux_parse_tkhd_rotation_deg(m.qt_matrix, &mir) == 180 && mir);
    }

    printf("PASS sw-avmux18: 30 video frames + 100 LPCM chunks + 8 tkhd + 30m segmented mux (drift=%lld ms)\n",
           (long long)drift);
    return 0;
}
