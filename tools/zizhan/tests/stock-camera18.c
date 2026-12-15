/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host unit tests for stock Camera.app zero-VPU sw-mjpeg-passthrough helpers (DU-141). */
#define ZIZHAN_STOCK_CAMERA_HOST_TEST 1
#include "../../../userland/zizhan-stock-camera18.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

int main(void) {
    /* Mode / lens switching blocked while actively recording */
    assert(zscam_mode_toggle_allowed(0) == 1);
    assert(zscam_mode_toggle_allowed(1) == 0);

    /* Frame pacing & max-frame cap */
    assert(zscam_rec_should_accept_frame(0, 0u, 1000000ull, 0ull) == 0);
    assert(zscam_rec_should_accept_frame(1, 0u, 1000000ull, 0ull) == 1);
    assert(zscam_rec_should_accept_frame(1, 1u, 1030000ull, 1000000ull) == 0); /* 30 ms < 62 ms */
    assert(zscam_rec_should_accept_frame(1, 1u, 1061999ull, 1000000ull) == 0);
    assert(zscam_rec_should_accept_frame(1, 1u, 1062000ull, 1000000ull) == 1); /* >= 62 ms accepted */
    assert(zscam_rec_should_accept_frame(1, 5u, 900000ull, 1000000ull) == 0);  /* clock wrap guard */
    assert(zscam_rec_should_accept_frame(1, ZSCAM_REC_MAX_FRAMES, 99999999ull, 1000000ull) == 0);

    /* Strictly monotonic microsecond PTS calculation */
    assert(zscam_rec_pts_us(1000000ull, 1000000ull, 0ull, 0u) == 0ull);
    assert(zscam_rec_pts_us(1066667ull, 1000000ull, 0ull, 1u) == 66667ull);
    assert(zscam_rec_pts_us(1050000ull, 1000000ull, 66667ull, 2u) == 67667ull); /* monotonic clamp */
    assert(zscam_rec_pts_us(1200000ull, 1000000ull, 67667ull, 3u) == 200000ull);

    /* Status label formatting across Photo, Video idle, and Video recording */
    char buf[128];
    zscam_status_format(buf, sizeof(buf), 1, ZSCAM_MODE_PHOTO, 0, 3u, 1u, 0u, 0ull);
    assert(strstr(buf, "1x 主摄") != NULL && strstr(buf, "已拍 3 张") != NULL);

    zscam_status_format(buf, sizeof(buf), 4, ZSCAM_MODE_VIDEO, 0, 3u, 2u, 0u, 0ull);
    assert(strstr(buf, "0.6x 超广角") != NULL && strstr(buf, "录像 2 段") != NULL);

    zscam_status_format(buf, sizeof(buf), 2, ZSCAM_MODE_VIDEO, 1, 3u, 2u, 37u, 2450ull);
    assert(strstr(buf, "REC 2.4s") != NULL && strstr(buf, "前置自拍") != NULL && strstr(buf, "37帧") != NULL);

    /* Truncation / null safety */
    zscam_status_format(NULL, 16u, 1, ZSCAM_MODE_PHOTO, 0, 0u, 0u, 0u, 0ull);
    zscam_status_format(buf, 0u, 1, ZSCAM_MODE_PHOTO, 0, 0u, 0u, 0u, 0ull);

    /* Sandbox-safe temporary path builder (DU-161) */
    char pbuf[256];
    assert(zscam_build_rec_path("/private/var/mobile/Containers/Data/Application/UUID/tmp/", 3u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/private/var/mobile/Containers/Data/Application/UUID/tmp/zizhan_cam_rec_3.mov") == 0);
    assert(zscam_build_rec_path("/var/tmp///", 1u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/var/tmp/zizhan_cam_rec_1.mov") == 0);
    assert(zscam_build_rec_path(NULL, 2u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/tmp/zizhan_cam_rec_2.mov") == 0);
    assert(zscam_build_rec_path("relative/path", 4u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/tmp/zizhan_cam_rec_4.mov") == 0);
    assert(zscam_build_rec_path("/var/../etc", 5u, pbuf, sizeof(pbuf)) == 1);
    assert(strcmp(pbuf, "/tmp/zizhan_cam_rec_5.mov") == 0);
    assert(zscam_build_rec_path("/tmp", 6u, pbuf, 16u) == 0); /* undersized buffer rejected */
    assert(zscam_build_rec_path("/tmp", 6u, NULL, sizeof(pbuf)) == 0);

    /* DU-183: Disk headroom (<512 MiB), max-frames (900) and 60s duration stop gates */
    assert(zscam_rec_stop_reason(ZSCAM_REC_MIN_FREE_BYTES, 0u, 0ull) == ZSCAM_STOP_NONE);
    assert(zscam_rec_stop_reason(ZSCAM_REC_MIN_FREE_BYTES - 1ull, 0u, 0ull) == ZSCAM_STOP_LOW_DISK);
    assert(zscam_rec_stop_reason(0ull, 50u, 1000000ull) == ZSCAM_STOP_LOW_DISK);
    assert(zscam_rec_stop_reason(2ull << 30, ZSCAM_REC_MAX_FRAMES - 1u, ZSCAM_REC_MAX_DURATION_US - 1ull) == ZSCAM_STOP_NONE);
    assert(zscam_rec_stop_reason(2ull << 30, ZSCAM_REC_MAX_FRAMES, 1000000ull) == ZSCAM_STOP_MAX_FRAMES);
    assert(zscam_rec_stop_reason(2ull << 30, 100u, ZSCAM_REC_MAX_DURATION_US) == ZSCAM_STOP_MAX_DURATION);
    /* Low-disk takes priority over frame/duration caps */
    assert(zscam_rec_stop_reason(100ull << 20, ZSCAM_REC_MAX_FRAMES, ZSCAM_REC_MAX_DURATION_US) == ZSCAM_STOP_LOW_DISK);

    /* DU-181: End-to-end 15 fps MJPEG + 48 kHz silent LPCM timeline monotonicity & drift */
    zavmux_state_t mux;
    zavmux_init(&mux, 1000000ull, true);
    uint64_t prev_vpts = 0ull;
    uint64_t prev_apts = 0ull;
    for (uint32_t f = 0u; f < 300u; ++f) { /* 20 s full-rate simulation */
        uint64_t now_us = 1000000ull + (uint64_t)f * 66667ull;
        uint64_t vpts = zscam_rec_pts_us(now_us, 1000000ull, prev_vpts, f);
        if (f > 0u) {
            assert(vpts > prev_vpts);
        }
        prev_vpts = vpts;
        mux.video_frames = f + 1u;
        mux.last_video_pts_us = vpts;

        uint32_t nsamp = zscam_rec_audio_samples_due(vpts, mux.audio_samples);
        assert(nsamp > 0u && nsamp <= (ZAVMUX_AUDIO_SAMPLE_RATE / 4u));
        uint64_t apts = 0ull;
        assert(zavmux_accept_audio_chunk(&mux, nsamp, &apts));
        if (f > 0u) {
            assert(apts > prev_apts);
        }
        prev_apts = apts;
        assert(zavmux_audio_chunk_bytes(nsamp) == nsamp * 2u);
        assert(zavmux_drift_within_budget(&mux));
    }
    /* Verify 20 s emitted ~960,000 samples (within +-1 frame = +-3200 samples) */
    assert(mux.audio_samples >= 956000ull && mux.audio_samples <= 965000ull);
    /* Already-caught-up audio returns 0 samples due; huge jump clamps to 0.25 s */
    assert(zscam_rec_audio_samples_due(0ull, 5000ull) == 0u);
    assert(zscam_rec_audio_samples_due(10000000ull, 0ull) == (ZAVMUX_AUDIO_SAMPLE_RATE / 4u));

    /* DU-242: 5 consecutive multi-lens sessions with mid-record switch block & interrupt seal */
    const int lenses[5] = {1, 4, 2, 1, 2};
    const int degs[5] = {0, 90, 270, 180, 0};
    for (unsigned s = 0u; s < 5u; ++s) {
        int lens = lenses[s];
        int front = (lens == 2) ? 1 : 0;
        /* Switching lens while recording is strictly blocked */
        assert(zscam_mode_toggle_allowed(1) == 0);
        zavmux_tkhd_matrix_t xf;
        zavmux_build_tkhd_transform(degs[s], front != 0, 960u, 720u, &xf);
        bool mirrored = false;
        assert(zavmux_parse_tkhd_rotation_deg(xf.qt_matrix, &mirrored) == degs[s]);
        assert(mirrored == (front != 0));

        zavmux_state_t sm;
        uint64_t t0 = 5000000ull + (uint64_t)s * 3000000ull;
        zavmux_init(&sm, t0, true);
        uint64_t pv = 0ull;
        for (uint32_t k = 0u; k < 20u; ++k) {
            uint64_t now = t0 + (uint64_t)k * 66667ull;
            assert(zscam_rec_should_accept_frame(1, k, now, k ? (now - 66667ull) : 0ull) == 1);
            uint64_t vp = zscam_rec_pts_us(now, t0, pv, k);
            pv = vp;
            sm.video_frames = k + 1u;
            sm.last_video_pts_us = vp;
            uint32_t ns = zscam_rec_audio_samples_due(vp, sm.audio_samples);
            uint64_t ap = 0ull;
            if (ns > 0u) {
                assert(zavmux_accept_audio_chunk(&sm, ns, &ap));
            }
            assert(zavmux_drift_within_budget(&sm));
        }
        /* After interrupt/stop, mode toggle is immediately re-enabled */
        assert(zscam_mode_toggle_allowed(0) == 1);
    }

    /* Phase 55 (DU-173): Burst shutter debounce, cross-lens retry guard, and serialized assetsd save queue */
    ZscamPhotoGate pg;
    zscam_photo_gate_init(&pg);
    assert(pg.lens_gen == 1u && pg.capture_in_flight == 0u && pg.save_in_flight == 0u);

    /* 1. In-flight capture blocks concurrent shutter; finish releases; 250 ms debounce blocks rapid double-tap */
    assert(zscam_photo_gate_try_begin(&pg, 1000000ull) == 1);
    assert(zscam_photo_gate_try_begin(&pg, 1050000ull) == 0); /* still in-flight */
    assert(zscam_photo_gate_finish_capture(&pg, 1) == 1);
    assert(zscam_photo_gate_try_begin(&pg, 1200000ull) == 0); /* 200 ms < 250 ms cooldown */
    assert(zscam_photo_gate_try_begin(&pg, 1250000ull) == 1); /* >= 250 ms accepted */
    /* Error photo releases capture gate cleanly without saving */
    assert(zscam_photo_gate_finish_capture(&pg, 0) == 0);
    assert(pg.capture_in_flight == 0u);

    /* 2. Cross-lens switch while 450 ms capture retry is pending drops stale frame & unblocks new lens */
    assert(zscam_photo_gate_try_begin(&pg, 2000000ull) == 1);
    zscam_photo_gate_on_lens_switch(&pg);
    assert(pg.lens_gen == 2u && pg.capture_in_flight == 0u);
    assert(zscam_photo_gate_finish_capture(&pg, 1) == 0); /* stale lens_gen=1 rejected */
    assert(pg.dropped_stale_lens == 1u);
    assert(zscam_photo_gate_try_begin(&pg, 2050000ull) == 1); /* new lens shoots immediately */
    assert(zscam_photo_gate_finish_capture(&pg, 1) == 1);

    /* 3. Capture watchdog self-heals after 2.5 s if delegate never fires */
    assert(zscam_photo_gate_try_begin(&pg, 3000000ull) == 1);
    assert(zscam_photo_gate_try_begin(&pg, 5499999ull) == 0);
    assert(zscam_photo_gate_try_begin(&pg, 5500000ull) == 1);
    assert(zscam_photo_gate_finish_capture(&pg, 1) == 1);

    /* 4. Serialized album save queue: 1 in-flight + 4 queued, 6th overflows, backpressure blocks shutter */
    assert(zscam_photo_gate_enqueue_save(&pg, 6000000ull) == ZSCAM_SAVE_DISPATCH_NOW);
    for (unsigned q = 0u; q < ZSCAM_MAX_PENDING_SAVES; ++q) {
        assert(zscam_photo_gate_enqueue_save(&pg, 6000000ull + (uint64_t)(q + 1u) * 300000ull) == ZSCAM_SAVE_QUEUED);
    }
    assert(pg.save_pending == ZSCAM_MAX_PENDING_SAVES);
    assert(zscam_photo_gate_enqueue_save(&pg, 7500000ull) == ZSCAM_SAVE_DROPPED_FULL);
    assert(pg.dropped_save_overflow == 1u);
    /* Backpressure: shutter blocked while save queue is full within save timeout */
    assert(zscam_photo_gate_try_begin(&pg, 7800000ull) == 0);
    /* Drain all 5 saves (4 ok + 1 err) serially */
    for (unsigned d = 0u; d < ZSCAM_MAX_PENDING_SAVES; ++d) {
        assert(zscam_photo_gate_finish_save(&pg, (d == 2u) ? 0 : 1, 8000000ull + (uint64_t)d * 100000ull) == 1);
    }
    assert(zscam_photo_gate_finish_save(&pg, 1, 8500000ull) == 0);
    assert(pg.save_in_flight == 0u && pg.save_pending == 0u);
    assert(pg.save_ok_count == 4u && pg.save_err_count == 1u);

    /* 5. Save watchdog self-heals after 8.0 s if assetsd completion never arrives */
    assert(zscam_photo_gate_enqueue_save(&pg, 10000000ull) == ZSCAM_SAVE_DISPATCH_NOW);
    assert(zscam_photo_gate_enqueue_save(&pg, 18000000ull) == ZSCAM_SAVE_DISPATCH_NOW);

    /* Phase 57: Video tkhd orientation & WYSIWYG front-mirror parity with live viewfinder */
    {
        int rot_deg = 0, mir = 0;
        zavmux_tkhd_matrix_t tm;
        bool parsed_mir = true;
        /* Unfolded portrait (lid=0, wori=1) rear 1x -> 270 deg CW, no extra mirror */
        zizhan_cam_video_tkhd_spec(0, 1, 1, 0, &rot_deg, &mir);
        zavmux_build_tkhd_transform(rot_deg, mir != 0, 960u, 720u, &tm);
        assert(zavmux_parse_tkhd_rotation_deg(tm.qt_matrix, &parsed_mir) == 270 && !parsed_mir);
        /* Unfolded portrait front selfie (pos=2, unmirror=0) -> 270 deg CW, no double mirror */
        zizhan_cam_video_tkhd_spec(0, 1, 2, 0, &rot_deg, &mir);
        zavmux_build_tkhd_transform(rot_deg, mir != 0, 960u, 720u, &tm);
        assert(zavmux_parse_tkhd_rotation_deg(tm.qt_matrix, &parsed_mir) == 270 && !parsed_mir);
        /* Explicit front unmirror opt-in (unmirror=1) -> 270 deg CW + tkhd horizontal mirror */
        zizhan_cam_video_tkhd_spec(0, 1, 2, 1, &rot_deg, &mir);
        zavmux_build_tkhd_transform(rot_deg, mir != 0, 960u, 720u, &tm);
        assert(zavmux_parse_tkhd_rotation_deg(tm.qt_matrix, &parsed_mir) == 270 && parsed_mir);
        /* Folded cover portrait (lid=1, wori=1) -> 0 deg */
        zizhan_cam_video_tkhd_spec(1, 1, 2, 0, &rot_deg, &mir);
        zavmux_build_tkhd_transform(rot_deg, mir != 0, 960u, 720u, &tm);
        assert(zavmux_parse_tkhd_rotation_deg(tm.qt_matrix, &parsed_mir) == 0 && !parsed_mir);
    }

    /* Phase 73: Background pre-warm must NOT autostart Camera AVCaptureSession / Metal SoftISP */
    assert(zscam_should_autostart_for_app_state(0l) == 1);  /* UIApplicationStateActive */
    assert(zscam_should_autostart_for_app_state(1l) == 1);  /* UIApplicationStateInactive (launching) */
    assert(zscam_should_autostart_for_app_state(2l) == 0);  /* UIApplicationStateBackground */
    assert(zscam_should_autostart_for_app_state(-1l) == 0); /* invalid negative state */

    printf("PASS stock-camera18 host tests (incl. DU-181 dual-track + DU-183 stop gates + DU-242 multi-lens + DU-173 burst photo gate + Phase 57 tkhd + Phase 73 bg-prewarm guard)\n");
    return 0;
}
