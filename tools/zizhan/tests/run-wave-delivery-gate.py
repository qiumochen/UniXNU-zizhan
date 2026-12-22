#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline zero-dependency unit tests for tools/zizhan/mac/run-wave-delivery-gate.py."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = REPO_ROOT / "tools/zizhan/mac/run-wave-delivery-gate.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_delivery_gate_test_mod", str(MOD_PATH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_rgb_png(path: Path, w: int, h: int, rgb: bytearray) -> None:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw_rows = bytearray()
    stride = w * 3
    for y in range(h):
        raw_rows.append(0)
        raw_rows.extend(rgb[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw_rows)))
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def _fill_rect(
    rgb: bytearray,
    w: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    color: tuple[int, int, int],
) -> None:
    r, g, b = color
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1):
            off = row + x * 3
            rgb[off] = r
            rgb[off + 1] = g
            rgb[off + 2] = b


def _draw_synthetic_springboard_alert(w: int, h: int, sep_y: int) -> bytearray:
    """Synthesize a dark-mode centered SpringBoard 2-button alert matching 22H374 geometry."""
    rgb = bytearray([14, 14, 18] * (w * h))
    cx0 = int(round(0.375 * w))
    cx1 = int(round(0.625 * w))
    cy0 = max(0, sep_y - int(round(0.086 * h)))
    btn_h = max(10, int(round(0.046 * h)))
    cy1 = min(h, sep_y + btn_h)
    _fill_rect(rgb, w, cx0, cy0, cx1, cy1, (36, 36, 40))
    # Horizontal 1-px button separator line
    _fill_rect(rgb, w, cx0, sep_y, cx1, sep_y + 1, (82, 82, 88))
    # Centered vertical divider between left and right buttons
    mid_x = w // 2
    _fill_rect(rgb, w, mid_x, sep_y + 1, mid_x + 1, cy1, (82, 82, 88))
    # Blue button text blocks in left and right halves
    lbl_y0 = sep_y + max(3, btn_h // 3)
    lbl_y1 = min(cy1 - 2, lbl_y0 + max(3, btn_h // 3))
    _fill_rect(rgb, w, int(round(0.42 * w)), lbl_y0, int(round(0.46 * w)), lbl_y1, (20, 125, 250))
    _fill_rect(rgb, w, int(round(0.54 * w)), lbl_y0, int(round(0.58 * w)), lbl_y1, (20, 125, 250))
    return rgb


class RunWaveDeliveryGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_app_matrix_bundle_ids_and_no_stale_cc_coordinates(self) -> None:
        self.assertEqual(len(self.mod.DELIVERY_APPS_18), 18)
        slugs = [s for s, _ in self.mod.DELIVERY_APPS_18]
        targets = [t for _, t in self.mod.DELIVERY_APPS_18]
        self.assertEqual(len(set(slugs)), 18)
        self.assertEqual(len(set(targets)), 18)
        app_map = dict(self.mod.DELIVERY_APPS_18)
        # B2: kumone MUST match on-device installed bundle ID sb.moe.kumone (KumoneIOS)
        self.assertEqual(app_map["kumone"], "bundle:sb.moe.kumone")
        self.assertNotIn("bundle:com.netease.cloudmusic", targets)
        self.assertNotIn("bundle:com.kumone.netease", targets)
        for req in ("safari", "bilibili", "camera", "photos", "settings", "wechat", "kumone"):
            self.assertIn(req, slugs)
        self.assertGreaterEqual(self.mod.MIN_HEAVY_DWELL_S, 6.0)
        self.assertGreaterEqual(self.mod.PHOTOS_COLD_DWELL_S, 6.5)
        self.assertGreaterEqual(self.mod.SAFARI_LOAD_DWELL_S, 11.0)
        self.assertGreaterEqual(self.mod.BILI_COLD_DWELL_S, 11.0)
        self.assertEqual(self.mod.ALERT_DISMISS_2LINE_TAP, (607, 508))
        self.assertEqual(self.mod.ALERT_DISMISS_3LINE_TAP, (605, 535))
        self.assertEqual(self.mod.BILI_PLAYER_BACK_TAP, (28, 48))
        # Ensure zero legacy broken Control Center swipe coordinates remain in the delivery runner
        src_text = MOD_PATH.read_text(encoding="utf-8")
        self.assertNotIn("1980", src_text)
        self.assertNotIn("obs16-01-cc-first-pull", src_text)
        self.assertNotIn("WORI4_CC_PULL_SWIPE", src_text)

    def test_verify_silent_image_default_cam_and_rejections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            img = d / "pong-xnu-initial.img"
            img.write_bytes(b"fake-boot-img")
            toml = d / "unixnu.toml"

            toml.write_text(
                'args = "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1"\n',
                encoding="utf-8",
            )
            ok, why, meta = self.mod.verify_silent_image(img)
            self.assertTrue(ok, why)
            self.assertFalse(meta["cam_ife0_enabled"])
            self.assertEqual(meta["pong_autoreset_s"], 420)
            self.assertEqual(meta["sleep_wake_s"], 0)

            toml.write_text(
                'args = "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_cam_ife0=1 zizhan_sleep_wake_s=15"\n',
                encoding="utf-8",
            )
            ok, why, meta = self.mod.verify_silent_image(img, allow_cam_ife0=True)
            self.assertTrue(ok, why)
            self.assertTrue(meta["cam_ife0_enabled"])
            self.assertEqual(meta["sleep_wake_s"], 15)
            ok_no_cam, _, _ = self.mod.verify_silent_image(img, allow_cam_ife0=False)
            self.assertFalse(ok_no_cam)

            for bad_args in (
                "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=1",
                "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=0",
                "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_user_present=1",
                "pong_autoreset=0 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
                "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_outer_native=3",
                "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 " + ("x=1 " * 260),
            ):
                toml.write_text(f'args = "{bad_args}"\n', encoding="utf-8")
                ok_bad, _, _ = self.mod.verify_silent_image(img)
                self.assertFalse(ok_bad, f"expected failure for {bad_args[:80]}")

    def test_b1_system_alert_detection_and_deterministic_dismissal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 540, 479  # half-scale of 1080x958
            clean_rgb = bytearray([30, 50, 70] * (w * h))
            p_clean = d / "clean.png"
            _write_rgb_png(p_clean, w, h, clean_rgb)

            # Clean screen must NOT trigger false positive or any blind tap
            det_clean = self.mod.detect_system_alert(p_clean)
            self.assertFalse(det_clean["detected"], det_clean)
            taps_clean: list[tuple[int, int]] = []
            res_clean = self.mod.dismiss_system_alerts(
                capture_fn=lambda nm: (p_clean, self.mod.analyze_png(p_clean)),
                tap_fn=lambda xy: taps_clean.append(xy),
                sleep_fn=lambda _s: None,
                label="clean",
                initial_shot=(p_clean, self.mod.analyze_png(p_clean)),
            )
            self.assertEqual(res_clean["attempts"], 0)
            self.assertEqual(taps_clean, [])
            self.assertFalse(res_clean["remaining_alert"])

            # 2-line alert (sep_y ~= 485/2 = 242) -> tap near (607, 507)
            p_alert2 = d / "alert2.png"
            _write_rgb_png(p_alert2, w, h, _draw_synthetic_springboard_alert(w, h, 242))
            det2 = self.mod.detect_system_alert(p_alert2)
            self.assertTrue(det2["detected"], det2)
            self.assertGreaterEqual(det2["tap_xy"][0], 600)
            self.assertLessEqual(det2["tap_xy"][0], 615)
            self.assertGreaterEqual(det2["tap_xy"][1], 500)
            self.assertLessEqual(det2["tap_xy"][1], 516)

            # 3-line alert (sep_y ~= 513/2 = 256) -> tap near (607, 535)
            p_alert3 = d / "alert3.png"
            _write_rgb_png(p_alert3, w, h, _draw_synthetic_springboard_alert(w, h, 256))
            det3 = self.mod.detect_system_alert(p_alert3)
            self.assertTrue(det3["detected"], det3)
            self.assertGreaterEqual(det3["tap_xy"][1], 528)
            self.assertLessEqual(det3["tap_xy"][1], 542)

            # Dismiss loop taps exact [取消] button and verifies alert cleared on re-capture
            taps: list[tuple[int, int]] = []
            res_dismiss = self.mod.dismiss_system_alerts(
                capture_fn=lambda nm: (p_clean, self.mod.analyze_png(p_clean)),
                tap_fn=lambda xy: taps.append(xy),
                sleep_fn=lambda _s: None,
                label="xhs",
                initial_shot=(p_alert2, self.mod.analyze_png(p_alert2)),
            )
            self.assertEqual(res_dismiss["attempts"], 1)
            self.assertEqual(res_dismiss["dismissed_count"], 1)
            self.assertFalse(res_dismiss["remaining_alert"])
            self.assertEqual(len(taps), 1)
            self.assertEqual(taps[0], det2["tap_xy"])

    def test_b3_central_roi_two_pair_motion_and_bili_feed_readiness(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 108, 96  # 1/10 scale matching 1080x958 aspect
            base = bytearray([16, 16, 20] * (w * h))
            _fill_rect(base, w, 4, 24, 66, 62, (40, 60, 90))
            f1 = d / "f1.png"
            _write_rgb_png(f1, w, h, base)

            # Control-bar fade-in ONLY at bottom (y=58..63, outside SAFARI_VIDEO_ROI_NORM y=0.34..0.57) -> MUST FAIL
            f2_bar = bytearray(base)
            _fill_rect(f2_bar, w, 6, 58, 62, 62, (230, 230, 230))
            p_bar2 = d / "f2_bar.png"
            p_bar3 = d / "f3_bar.png"
            _write_rgb_png(p_bar2, w, h, f2_bar)
            _write_rgb_png(p_bar3, w, h, f2_bar)
            res_bar = self.mod.evaluate_motion_sequence(
                [f1, p_bar2, p_bar3], roi_norm=self.mod.SAFARI_VIDEO_ROI_NORM, min_moving_pairs=2
            )
            self.assertFalse(res_bar["ok"], res_bar)
            self.assertEqual(res_bar["moving_pairs"], 0)

            # Single moving pair (t1->t2 changes, t2->t3 static) -> MUST FAIL under min_moving_pairs=2
            f2_once = bytearray(base)
            _fill_rect(f2_once, w, 12, 36, 56, 52, (220, 180, 40))
            p_once2 = d / "f2_once.png"
            p_once3 = d / "f3_once.png"
            _write_rgb_png(p_once2, w, h, f2_once)
            _write_rgb_png(p_once3, w, h, bytearray(f2_once))
            res_once = self.mod.evaluate_motion_sequence(
                [f1, p_once2, p_once3], roi_norm=self.mod.SAFARI_VIDEO_ROI_NORM, min_moving_pairs=2
            )
            self.assertFalse(res_once["ok"], res_once)
            self.assertEqual(res_once["moving_pairs"], 1)

            # Sustained two-pair motion inside central video ROI (t1->t2 AND t2->t3) -> PASS
            f3_move = bytearray(f2_once)
            _fill_rect(f3_move, w, 16, 36, 54, 52, (30, 210, 220))
            p_move3 = d / "f3_move.png"
            _write_rgb_png(p_move3, w, h, f3_move)
            res_move = self.mod.evaluate_motion_sequence(
                [f1, p_once2, p_move3], roi_norm=self.mod.SAFARI_VIDEO_ROI_NORM, min_moving_pairs=2
            )
            self.assertTrue(res_move["ok"], res_move)
            self.assertEqual(res_move["moving_pairs"], 2)

            # Bilibili Splash (uniform grey) vs colorful recommendation feed
            p_splash = d / "bili_splash.png"
            _write_rgb_png(p_splash, w, h, bytearray([240, 240, 240] * (w * h)))
            self.assertFalse(self.mod.is_bili_feed_ready(p_splash)["ready"])
            feed_rgb = bytearray([245, 245, 245] * (w * h))
            for stripe in range(0, 34, 4):
                col = (220, 40, 60) if (stripe // 4) % 2 == 0 else (30, 180, 230)
                _fill_rect(feed_rgb, w, 2 + stripe, 10, min(36, 6 + stripe), 32, col)
            p_feed = d / "bili_feed.png"
            _write_rgb_png(p_feed, w, h, feed_rgb)
            self.assertTrue(self.mod.is_bili_feed_ready(p_feed)["ready"])

            # Camera thumbnail ROI change detection
            cam_before = bytearray([10, 10, 10] * (w * h))
            _fill_rect(cam_before, w, 48, 86, 60, 94, (240, 240, 240))
            cam_after = bytearray(cam_before)
            _fill_rect(cam_after, w, 41, 84, 48, 91, (200, 120, 80))
            p_cam1 = d / "cam1.png"
            p_cam2 = d / "cam2.png"
            _write_rgb_png(p_cam1, w, h, cam_before)
            _write_rgb_png(p_cam2, w, h, cam_after)
            tdiff = self.mod.compute_frame_motion(p_cam1, p_cam2, roi_norm=self.mod.CAM_THUMB_ROI_NORM, diff_thresh=8)
            self.assertTrue(tdiff["ok"])
            self.assertGreater(tdiff["mean_abs_diff"], 20.0)

    def test_b4_incremental_klog_stitching_stage_slices_and_bo_pool(self) -> None:
        # Simulate a 2.5 MiB boot stream that would wrap a 2 MiB ring if pulled once at the end
        early = (
            b"Darwin Kernel Version 24.0.0\n"
            b"Pong init: Darwin24 board HAL view result=0 errno=0\n"
            b"Dec 17 13:20:18  audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
            b"ZIZHAN_AUDIO_PRM: mode=42 framework_query=1 framework_verified=0\n"
            b"ZIZHAN_AUDIO_DAEMON_AMP: armed dry=1 lvl=0\n"
            b"PongWifi[6]: wifi-net: dhcp link#1 direct ack-after 2715 ms\n"
            b"ZIZHAN_BT_PROBE: bridge attach=0\n"
            b"ZIZHAN_BT_PROBE: bridge rx=34975 tx=7272 ibs wakes=34 fail=0\n"
            b"PONG GPU BO: m2 1 x 1 us (max 1) m3 1 x 1 us (max 1) m4 1 x 1 us (max 1) m13 0 x 0 us (max 0) m14 0 x 0 us (max 0); "
            b"pool 1536 MiB, in use 743 peak 960, pooled +8 fell back +0, scattered +7 (7 spans)\n"
            b"com.apple.xpc.launchd| (user/501/UIKitApplication:sb.moe.kumone[e924] [626]) <Notice>: service spawned with pid 626\n"
            b"Zizhan avcap18: PHOTO_EXIF ori=8 pos=1 lid=0 win_ori=1 bytes=17731\n"
        )
        noise = b"X" * 120000 + b"\n"
        safari_chunk = (
            b"ZIZHAN_VPU_SERVICE: PM_ACTIVE bank=69 slots=108,107 irq206=1 ons=1\n"
            b"ZIZHAN_VPU_VT: emit sess=1 frames=1 dfrm=1 drop=0 bounce=0 zc=1 1920x1080\n"
            b"ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 in_active=1 submitted=200 completed=200 "
            b"frames=96000 nonzero=32000 max_abs=900 max_lr=900/900 starved=0 audio_output=0\n"
        )
        bili_chunk = (
            b"ZIZHAN_BILI_COMPAT: installed forceSb=4 ijkOpt=2 ori=2 delOri=1 vcOri=0\n"
            b"ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
            b"ZIZHAN_AUDIO_DAEMON: session=3 PASS has_out=1 in_active=1 submitted=240 completed=240 "
            b"frames=115200 nonzero=45000 max_abs=1100 max_lr=1100/1080 starved=0 audio_output=0\n"
        )
        cam_chunk = (
            b"ZIZHAN_CAM_STREAM: IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536\n"
            b"ZIZHAN_CAM_STREAM: OPEN PASS req_pos=1 hw_pos=1 res=2048x1536->960x720\n"
            b"ZIZHAN_STOCK_CAM: PHOTO_EXIF ori=8 lid=0 win_ori=1\n"
            b"ZIZHAN_DISPLAY_POWER: PASS target=off sequence=9 saved=2047 state=0 cover_muted=0\n"
            b"ZIZHAN_DISPLAY_POWER: wake-120hz sent=9 rc=0\n"
            b"ZIZHAN_SLEEP: asleep_ms=12010\n"
        )

        ring_stream = bytearray()

        def _fake_fetch(since: int, max_b: int) -> tuple[bytes, int, int, int]:
            total = len(ring_stream)
            if since >= total:
                return b"", total, total, 0
            chunk = bytes(ring_stream[since : min(total, since + max_b)])
            return chunk, since + len(chunk), total, 0

        col = self.mod.IncrementalKlogCollector(_fake_fetch, max_chunk_bytes=32768)
        ring_stream.extend(early)
        col.pull()
        for _ in range(18):
            ring_stream.extend(noise)
            col.pull()

        saf_s = col.mark("safari_start")
        ring_stream.extend(safari_chunk)
        saf_e = col.mark("safari_end")

        bili_s = col.mark("bili_start")
        ring_stream.extend(bili_chunk)
        bili_e = col.mark("bili_end")

        cam_s = col.mark("cam_start")
        ring_stream.extend(cam_chunk)
        cam_e = col.mark("cam_end")

        full_text = col.full_text()
        self.assertGreater(len(full_text), 2 * 1024 * 1024)
        inv = self.mod.analyze_delivery_klog(full_text)
        # Early boot PRM 42 preserved despite >2 MiB total klog
        self.assertTrue(inv["silence_invariant"]["ok"], inv["silence_invariant"])
        self.assertTrue(inv["silence_invariant"]["prm42_seen"])
        # B4: scattered +7 with fell_back == 0 MUST PASS; fell_back > 0 MUST FAIL
        self.assertTrue(inv["gpu_bo_pool"]["ok"], inv["gpu_bo_pool"])
        self.assertEqual(inv["gpu_bo_pool"]["scattered_max"], 7)
        self.assertEqual(inv["gpu_bo_pool"]["fell_back_max"], 0)
        self.assertIn("sb.moe.kumone", inv["spawned_bundles"])

        bad_bo = self.mod.analyze_delivery_klog(
            "PONG GPU BO: m2 1 x 1 us (max 1) m3 1 x 1 us (max 1) m4 1 x 1 us (max 1) m13 0 x 0 us (max 0) m14 0 x 0 us (max 0); "
            "pool 1536 MiB, in use 743 peak 960, pooled +8 fell back +1, scattered +0 (0 spans)\n"
        )
        self.assertFalse(bad_bo["gpu_bo_pool"]["ok"])

        # Per-stage klog slices isolate Safari, Bilibili, and Camera cleanly
        saf_stage = self.mod.analyze_stage_klog_safari(col.slice_text(saf_s, saf_e))
        self.assertTrue(saf_stage["ok"], saf_stage)
        bili_stage = self.mod.analyze_stage_klog_bilibili(col.slice_text(bili_s, bili_e))
        self.assertTrue(bili_stage["ok"], bili_stage)
        self.assertEqual(bili_stage["bili_audio_active_hits"], 1)
        cam_stage = self.mod.analyze_stage_klog_camera(col.slice_text(cam_s, cam_e))
        self.assertTrue(cam_stage["ok"], cam_stage)
        self.assertEqual(cam_stage["photo_exif_count"], 1)

        # CompatSuite PHOTO_EXIF in early klog must NOT satisfy an empty Camera stage slice
        empty_cam = self.mod.analyze_stage_klog_camera("ZIZHAN_CAM_STREAM: OPEN PASS req_pos=1 hw_pos=1\n")
        self.assertFalse(empty_cam["ok"])
        self.assertEqual(empty_cam["photo_exif_count"], 0)

    def test_evaluate_verdict_stage_slices_spawns_and_degraded_failures(self) -> None:
        good_klog_inv = {
            "wifi_dhcp": {"ok": True},
            "bt_ibs": {"ok": True},
            "gpu_bo_pool": {"ok": True, "pool_mib": 1536, "fell_back_max": 0, "scattered_max": 7},
            "silence_invariant": {"ok": True, "prm42_seen": True, "amp_dry1_seen": True, "live_audio_forbidden_hits": 0},
            "audio_hal": {
                "ok": True,
                "bindfs_observed": True,
                "bindfs_result": 0,
                "bindfs_errno": 0,
                "bindfs_failed": False,
                "factory_accepted_count": 1,
                "factory_accepted": True,
                "has_early_boot": True,
                "not_loaded": False,
            },
            "audio_pcm": {"ok": True, "stereo_ok": True, "nonzero_sessions": 2, "stereo_sessions": 2},
            "video_pipeline": {"webkit_media_hits": 4, "vpu_active_count": 2},
            "camera": {"open_pass_count": 1, "photo_exif_count": 1, "imx766_locked_count": 1},
            "obs01_sleep": {"ok": True, "saved_max": 2047},
        }
        v_pass = self.mod.evaluate_delivery_gate_verdict(
            apps_18_report={"total": 18, "nonblack_ok": 18, "missing_spawns": [], "transition_failed": []},
            safari_av={
                "motion": {"ok": True, "moving_pairs": 2, "max_mean_abs_diff": 12.4, "min_psnr_db": 18.2},
                "stage_klog": {"webkit_media_hits": 2, "audio_pcm": {"ok": True, "nonzero_sessions": 1}},
            },
            bilibili_av={
                "motion": {"ok": True, "moving_pairs": 2, "max_mean_abs_diff": 9.8, "min_psnr_db": 21.0},
                "upright_aspect_ok": True,
                "stage_klog": {"bili_audio_active_hits": 1, "bili_compat_hits": 2, "audio_pcm": {"stereo_ok": True, "stereo_sessions": 1}},
            },
            camera_photos={
                "viewfinder_ok": True,
                "thumb_updated": True,
                "photos_opened": True,
                "opened_via": "camera_thumb",
                "stage_klog": {"open_pass_count": 1, "photo_exif_count": 1},
            },
            outer_sleep={"outer_ok": True, "sleep_wake_ok": True},
            klog_invariants=good_klog_inv,
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_rc=0,
            doctor_report={"overall_verdict": "PASS", "redlines": {"panic": {"failed": False}}},
            crash_triage_rc=0,
            crash_triage_report={"crash_count": 0, "blocking_crash_count": 0},
            require_cam_ife0_lock=True,
        )
        self.assertEqual(v_pass["verdict"], "PASS", v_pass)

        # Missing spawn + stale transition + missing stage-sliced PCM & PHOTO_EXIF must ALL fail
        v_anti_fp = self.mod.evaluate_delivery_gate_verdict(
            apps_18_report={
                "total": 18,
                "nonblack_ok": 18,
                "missing_spawns": ["kumone(sb.moe.kumone)"],
                "transition_failed": ["kumone"],
            },
            safari_av={
                "motion": {"ok": True, "moving_pairs": 2, "max_mean_abs_diff": 5.0, "min_psnr_db": 25.0},
                "stage_klog": {"webkit_media_hits": 1, "audio_pcm": {"ok": False, "nonzero_sessions": 0}},
            },
            bilibili_av={
                "motion": {"ok": True, "moving_pairs": 2, "max_mean_abs_diff": 5.0, "min_psnr_db": 25.0},
                "upright_aspect_ok": True,
                "stage_klog": {"bili_audio_active_hits": 0, "bili_compat_hits": 0, "audio_pcm": {"stereo_ok": False, "stereo_sessions": 0}},
            },
            camera_photos={
                "viewfinder_ok": True,
                "thumb_updated": True,
                "photos_opened": True,
                "opened_via": "camera_thumb",
                "stage_klog": {"open_pass_count": 1, "photo_exif_count": 0},
            },
            outer_sleep={"outer_ok": True, "sleep_wake_ok": True},
            klog_invariants=good_klog_inv,
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_rc=0,
            doctor_report={"overall_verdict": "PASS", "redlines": {"panic": {"failed": False}}},
            crash_triage_rc=0,
            crash_triage_report={"crash_count": 0, "blocking_crash_count": 0},
            require_cam_ife0_lock=False,
        )
        self.assertEqual(v_anti_fp["verdict"], "FAIL")
        joined = " ".join(v_anti_fp["reasons"])
        for needle in (
            "apps_18_missing_spawns",
            "apps_18_transition_stale",
            "safari_stage_audio_pcm_missing",
            "bilibili_stage_stereo_pcm_missing",
            "camera_stage_photo_exif_missing",
        ):
            self.assertIn(needle, joined)

    def test_dry_run_preflight_and_postprocessors_offline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            img = d / "pong-xnu-initial.img"
            img.write_bytes(b"offline-image-bytes")
            img_sha = hashlib.sha256(b"offline-image-bytes").hexdigest()
            (d / "unixnu.toml").write_text(
                'args = "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1"\n',
                encoding="utf-8",
            )
            stock_boot = d / "boot_b.stock.img"
            stock_boot.write_bytes(b"stock-android-boot")

            def _fake_ok_cmd(cmd, *, env=None, timeout=120.0):
                return subprocess.CompletedProcess(cmd, 0, stdout="DRY_RUN OK\n", stderr="")

            pf_ok = self.mod.run_dry_run_preflight(
                image=img,
                stock_boot=stock_boot,
                src_root=d,
                env={},
                expected_sha256_prefix=img_sha[:12],
                check_handoff=False,
                run_cmd_fn=_fake_ok_cmd,
            )
            self.assertTrue(pf_ok["ok"], pf_ok)

            pf_bad_sha = self.mod.run_dry_run_preflight(
                image=img,
                stock_boot=stock_boot,
                src_root=d,
                env={},
                expected_sha256_prefix="deadbeef0000",
                check_handoff=False,
                run_cmd_fn=_fake_ok_cmd,
            )
            self.assertFalse(pf_bad_sha["ok"])

            out_dir = d / "gate-out"
            out_dir.mkdir(parents=True, exist_ok=True)
            klog_path = out_dir / "klog-delivery-gate.txt"
            klog_path.write_text(
                "ZIZHAN_DAILY: profile=1\n"
                "ZIZHAN_AUDIO_PRM: mode=42\n"
                "ZIZHAN_AUDIO_DAEMON_AMP: armed dry=1 lvl=0\n"
                "PONG GPU BO: m2 1 x 10 us (max 10) m3 1 x 10 us (max 10) m4 1 x 10 us (max 10) m13 1 x 1 us (max 1) m14 0 x 0 us (max 0); "
                "pool 1536 MiB, in use 100 peak 120, pooled +1 fell back +0, scattered +7 (7 spans)\n",
                encoding="utf-8",
            )
            doc_rc, doc_obj, tri_rc, tri_obj = self.mod._run_gate_postprocessors(
                klog_path=klog_path, out_dir=out_dir, env=dict(**{"PATH": "/opt/homebrew/bin:/usr/bin:/bin"})
            )
            self.assertEqual(doc_rc, 0, doc_obj)
            self.assertEqual(doc_obj.get("overall_verdict"), "PASS")
            self.assertTrue((out_dir / "doctor.json").is_file())
            self.assertEqual(tri_rc, 0, tri_obj)
            self.assertEqual(int(tri_obj.get("blocking_crash_count") or 0), 0)
            self.assertTrue((out_dir / "crash-triage.json").is_file())

    @staticmethod
    def _green_verdict_kwargs() -> dict:
        return dict(
            apps_18_report={"total": 18, "nonblack_ok": 18, "missing_spawns": [], "transition_failed": []},
            safari_av={
                "motion": {"ok": True, "moving_pairs": 2, "max_mean_abs_diff": 12.4, "min_psnr_db": 18.2},
                "stage_klog": {"webkit_media_hits": 2, "audio_pcm": {"ok": True, "nonzero_sessions": 1}},
            },
            bilibili_av={
                "motion": {"ok": True, "moving_pairs": 2, "max_mean_abs_diff": 9.8, "min_psnr_db": 21.0},
                "upright_aspect_ok": True,
                "stage_klog": {
                    "bili_audio_active_hits": 1,
                    "bili_compat_hits": 2,
                    "audio_pcm": {"stereo_ok": True, "stereo_sessions": 1},
                },
            },
            camera_photos={
                "viewfinder_ok": True,
                "thumb_updated": True,
                "photos_opened": True,
                "opened_via": "camera_thumb",
                "stage_klog": {"open_pass_count": 1, "photo_exif_count": 1},
            },
            outer_sleep={"outer_ok": True, "sleep_wake_ok": True},
            klog_invariants={
                "wifi_dhcp": {"ok": True},
                "bt_ibs": {"ok": True},
                "gpu_bo_pool": {"ok": True, "pool_mib": 1536, "fell_back_max": 0, "scattered_max": 7},
                "silence_invariant": {
                    "ok": True,
                    "prm42_seen": True,
                    "amp_dry1_seen": True,
                    "live_audio_forbidden_hits": 0,
                },
                "audio_hal": {
                    "ok": True,
                    "bindfs_observed": True,
                    "bindfs_result": 0,
                    "bindfs_errno": 0,
                    "bindfs_failed": False,
                    "factory_accepted_count": 1,
                    "factory_accepted": True,
                    "has_early_boot": True,
                    "not_loaded": False,
                },
                "audio_pcm": {"ok": True, "stereo_ok": True, "nonzero_sessions": 2, "stereo_sessions": 2},
                "video_pipeline": {"webkit_media_hits": 4, "vpu_active_count": 2},
                "camera": {"open_pass_count": 1, "photo_exif_count": 1, "imx766_locked_count": 1},
                "obs01_sleep": {"ok": True, "saved_max": 2047},
            },
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_rc=0,
            doctor_report={"overall_verdict": "PASS", "redlines": {"panic": {"failed": False}}},
            crash_triage_rc=0,
            crash_triage_report={"crash_count": 0, "blocking_crash_count": 0},
            require_cam_ife0_lock=False,
        )

    def test_compositor_stall_hard_gate_verdict_and_backward_compat(self) -> None:
        # 1) Legacy doctor report without compositor_stall/gpu_window_slots keys: no false positive.
        v_legacy = self.mod.evaluate_delivery_gate_verdict(**self._green_verdict_kwargs())
        self.assertEqual(v_legacy["verdict"], "PASS", v_legacy)
        self.assertFalse(v_legacy["compositor_stall_detected"])
        self.assertFalse(any("compositor_stall" in r for r in v_legacy["reasons"]))

        # 2) New doctor report with detected=False and telemetry present: PASS.
        kw_ok = self._green_verdict_kwargs()
        kw_ok["doctor_report"] = {
            "overall_verdict": "PASS",
            "redlines": {"panic": {"failed": False}},
            "compositor_stall": {"detected": False, "max_streak_frames": 0, "threshold_frames": 1000},
            "gpu_window_slots": {"maps_status": "OK_384", "maps_window_mib": 384, "clients": {}},
        }
        v_ok = self.mod.evaluate_delivery_gate_verdict(**kw_ok)
        self.assertEqual(v_ok["verdict"], "PASS", v_ok)
        self.assertFalse(v_ok["compositor_stall_detected"])

        # 3) detected=True: explicit failure reason with max_streak_frames, even when doctor rc/verdict look clean.
        kw_stall = self._green_verdict_kwargs()
        kw_stall["doctor_report"] = {
            "overall_verdict": "PASS",
            "redlines": {"panic": {"failed": False}},
            "compositor_stall": {"detected": True, "max_streak_frames": 6848, "start_frame": 100, "end_frame": 6948},
            "gpu_window_slots": {"maps_status": "OK_384", "maps_window_mib": 384, "clients": {}},
        }
        v_stall = self.mod.evaluate_delivery_gate_verdict(**kw_stall)
        self.assertEqual(v_stall["verdict"], "FAIL")
        self.assertIn("compositor_stall_detected:6848", v_stall["reasons"])
        self.assertTrue(v_stall["compositor_stall_detected"])

        # 4) Non-dict / null telemetry must never raise nor false-positive.
        kw_null = self._green_verdict_kwargs()
        kw_null["doctor_report"] = {"overall_verdict": "PASS", "redlines": {}, "compositor_stall": None}
        self.assertEqual(self.mod.evaluate_delivery_gate_verdict(**kw_null)["verdict"], "PASS")

    def test_postprocessor_passes_strict_compositor_stall_and_detects_real_stall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            klog_path = out_dir / "klog-delivery-gate.txt"
            klog_path.write_text("ZIZHAN_DAILY: profile=1\n", encoding="utf-8")
            seen: list[list[str]] = []

            def _fake_cmd(cmd, *, env=None, timeout=120.0):
                seen.append([str(c) for c in cmd])
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            self.mod._run_gate_postprocessors(
                klog_path=klog_path, out_dir=out_dir, env={}, run_cmd_fn=_fake_cmd
            )
            doctor_cmd = next(c for c in seen if any(a.endswith("zizhan-klog-doctor.py") for a in c))
            self.assertIn("--strict", doctor_cmd)
            self.assertIn("--require-audio-hal", doctor_cmd)
            self.assertIn("--strict-compositor-stall", doctor_cmd)

            # Real doctor on a stalled klog (Phase 98G form): mode 2 saved == frames deltas >= 1000 frames.
            zc = "".join(
                f"PONG ZC backboardd: frames {f} in-place 0, fence wait avg 1 max 2 us "
                f"(timeouts 0, mode 2 saved {f})\n"
                for f in (0, 600, 1200, 1800)
            )
            stall_dir = out_dir / "stalled"
            stall_dir.mkdir()
            stall_klog = stall_dir / "klog-delivery-gate.txt"
            stall_klog.write_text(
                "ZIZHAN_DAILY: profile=1\nZIZHAN_AUDIO_PRM: mode=42\n"
                "ZIZHAN_AUDIO_DAEMON_AMP: armed dry=1 lvl=0\n" + zc,
                encoding="utf-8",
            )
            doc_rc, doc_obj, _tri_rc, _tri_obj = self.mod._run_gate_postprocessors(
                klog_path=stall_klog, out_dir=stall_dir, env={"PATH": "/opt/homebrew/bin:/usr/bin:/bin"}
            )
            self.assertTrue((doc_obj.get("compositor_stall") or {}).get("detected"), doc_obj.get("compositor_stall"))
            self.assertEqual(doc_obj.get("overall_verdict"), "FAIL")
            self.assertNotEqual(doc_rc, 0)

    def test_c3_dark_splitview_contacts_pass_vs_wechat_black_reject_and_cold_poll(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 180, 160

            # 1) Gate #3 Contacts.app dark split-view profile: empty black right 2/3 pane,
            #    sparse dark-mode sidebar text in left 1/3 -> full mean_luma < 2.0, col0 >= 0.045/2.5 -> PASS
            contacts_rgb = bytearray([0, 0, 0] * (w * h))
            # Top status bar + bottom home indicator (1px proportional to 1080x958 chrome -> ~0.59 mean_luma)
            _fill_rect(contacts_rgb, w, 4, 2, 20, 3, (210, 210, 210))
            _fill_rect(contacts_rgb, w, 60, h - 3, 120, h - 2, (230, 230, 230))
            # Left 1/3 sidebar UI rows (x in [6, 48], y in [20, 48]) giving ~6% non-black in col 0,
            # while full-frame mean_luma stays < 2.0 (exact Gate #3 Contacts.app dark split-view profile).
            _fill_rect(contacts_rgb, w, 6, 20, 48, 25, (48, 48, 54))
            _fill_rect(contacts_rgb, w, 6, 32, 48, 36, (72, 72, 78))
            _fill_rect(contacts_rgb, w, 6, 44, 48, 48, (48, 48, 54))
            p_contacts = d / "contacts-dark-split.png"
            _write_rgb_png(p_contacts, w, h, contacts_rgb)
            c_info = self.mod.analyze_png(p_contacts)
            self.assertTrue(c_info["valid_png"])
            self.assertLess(c_info["mean_luma"], 2.0, c_info)
            self.assertTrue(c_info["split_column_nonblack"], c_info)
            self.assertTrue(c_info["ok"], c_info)

            # 2) Gate #3 WeChat cold-launch black screen: pure black interior + ONLY status bar & home bar -> FAIL
            wx_black_rgb = bytearray([0, 0, 0] * (w * h))
            _fill_rect(wx_black_rgb, w, 4, 2, 24, 5, (210, 210, 210))
            _fill_rect(wx_black_rgb, w, w - 24, 2, w - 4, 5, (210, 210, 210))
            _fill_rect(wx_black_rgb, w, 60, h - 4, 120, h - 2, (230, 230, 230))
            p_wx_black = d / "wechat-black.png"
            _write_rgb_png(p_wx_black, w, h, wx_black_rgb)
            wb_info = self.mod.analyze_png(p_wx_black)
            self.assertTrue(wb_info["valid_png"])
            self.assertFalse(wb_info["split_column_nonblack"], wb_info)
            self.assertEqual(wb_info["max_col_nonblack_ratio"], 0.0, wb_info)
            self.assertFalse(wb_info["ok"], wb_info)

            # 3) Rendered WeChat screen after cold boot -> PASS
            wx_ready_rgb = bytearray([242, 242, 246] * (w * h))
            p_wx_ready = d / "wechat-ready.png"
            _write_rgb_png(p_wx_ready, w, h, wx_ready_rgb)
            wr_info = self.mod.analyze_png(p_wx_ready)
            self.assertTrue(wr_info["ok"], wr_info)

            # 4) wait_for_app_ready polls WeChat up to 24s and stops immediately once frame is non-black
            calls: list[str] = []
            sleeps: list[float] = []

            def _fake_cap(nm: str):
                calls.append(nm)
                # First 5 captures black (~16.5s), 6th capture (~19.0s) renders ready
                if len(calls) < 6:
                    return p_wx_black, dict(wb_info)
                return p_wx_ready, dict(wr_info)

            p_out, info_out, dwell_out, polls = self.mod.wait_for_app_ready(
                idx=14,
                slug="wechat",
                initial_dwell_s=6.5,
                capture_fn=_fake_cap,
                sleep_fn=lambda s: sleeps.append(float(s)),
            )
            self.assertEqual(p_out, p_wx_ready)
            self.assertTrue(info_out["ok"])
            self.assertEqual(polls, 5)
            self.assertAlmostEqual(dwell_out, 19.0, places=1)
            self.assertEqual(len(calls), 6)
            self.assertLessEqual(sum(sleeps), 24.0)

            # 5) wait_for_app_ready caps total WeChat wait at 24.0s if permanently black
            sleeps_cap: list[float] = []
            _, info_fail, dwell_fail, polls_fail = self.mod.wait_for_app_ready(
                idx=14,
                slug="wechat",
                initial_dwell_s=6.5,
                capture_fn=lambda nm: (p_wx_black, dict(wb_info)),
                sleep_fn=lambda s: sleeps_cap.append(float(s)),
            )
            self.assertFalse(info_fail["ok"])
            self.assertAlmostEqual(dwell_fail, 24.0, places=1)
            self.assertGreaterEqual(polls_fail, 7)

            # 6) Phase 101G: Notes cold-launch polls up to 15.0s and stops early once list renders
            self.assertEqual(self.mod.COLD_POLL_MAX_S.get("notes"), 15.0)
            notes_calls: list[str] = []
            notes_sleeps: list[float] = []

            def _fake_notes_cap(nm: str):
                notes_calls.append(nm)
                # Initial 2.5s + 2 polls (7.5s) still dark chrome; 4th capture (10.0s) renders ready
                if len(notes_calls) < 4:
                    return p_wx_black, dict(wb_info)
                return p_wx_ready, dict(wr_info)

            p_n_out, info_n_out, dwell_n_out, polls_n = self.mod.wait_for_app_ready(
                idx=2,
                slug="notes",
                initial_dwell_s=2.5,
                capture_fn=_fake_notes_cap,
                sleep_fn=lambda s: notes_sleeps.append(float(s)),
            )
            self.assertEqual(p_n_out, p_wx_ready)
            self.assertTrue(info_n_out["ok"])
            self.assertEqual(polls_n, 3)
            self.assertAlmostEqual(dwell_n_out, 10.0, places=1)
            self.assertLessEqual(sum(notes_sleeps), 15.0)

            # Cap Notes wait at 15.0s if permanently dark (never relaxes pixel thresholds)
            _, info_n_fail, dwell_n_fail, polls_n_fail = self.mod.wait_for_app_ready(
                idx=2,
                slug="notes",
                initial_dwell_s=2.5,
                capture_fn=lambda nm: (p_wx_black, dict(wb_info)),
                sleep_fn=lambda s: None,
            )
            self.assertFalse(info_n_fail["ok"])
            self.assertAlmostEqual(dwell_n_fail, 15.0, places=1)
            self.assertEqual(polls_n_fail, 5)

    def test_c2_safari_muted_autoplay_toast_detector(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 216, 192
            # 1) Muted autoplay frame: dark toast box with pink/red "点击恢复音量" text in x=[0.135..0.214], y=[0.532..0.558]
            muted_rgb = bytearray([180, 180, 180] * (w * h))
            _fill_rect(muted_rgb, w, int(0.05 * w), int(0.51 * h), int(0.22 * w), int(0.57 * h), (22, 22, 26))
            _fill_rect(muted_rgb, w, int(0.145 * w), int(0.538 * h), int(0.205 * w), int(0.552 * h), (235, 95, 130))
            p_muted = d / "safari-muted.png"
            _write_rgb_png(p_muted, w, h, muted_rgb)
            m_info = self.mod.detect_safari_muted_toast(p_muted)
            self.assertTrue(m_info["detected"], m_info)
            self.assertEqual(m_info["tap_xy"], self.mod.SAFARI_UNMUTE_TOAST_TAP)

            # 2) Unmuted playing frame: only "试看30秒" pink pill at x>=0.216 -> must NOT trigger
            unmuted_rgb = bytearray([180, 180, 180] * (w * h))
            _fill_rect(unmuted_rgb, w, int(0.05 * w), int(0.51 * h), int(0.28 * w), int(0.57 * h), (22, 22, 26))
            _fill_rect(unmuted_rgb, w, int(0.218 * w), int(0.525 * h), int(0.275 * w), int(0.560 * h), (235, 95, 130))
            p_unmuted = d / "safari-unmuted.png"
            _write_rgb_png(p_unmuted, w, h, unmuted_rgb)
            u_info = self.mod.detect_safari_muted_toast(p_unmuted)
            self.assertFalse(u_info["detected"], u_info)
            self.assertIsNone(u_info["tap_xy"])

    def test_phase92_bili_tail_extension_pass_and_anti_fp_rejections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 108, 96
            roi = self.mod.BILI_VIDEO_ROI_NORM

            def _make_frame(name: str, color: tuple[int, int, int] | None, accent: tuple[int, int, int] | None = None) -> Path:
                rgb = bytearray([0, 0, 0] * (w * h))
                if color is not None:
                    _fill_rect(rgb, w, 12, 6, 58, 38, color)
                if accent is not None:
                    _fill_rect(rgb, w, 20, 12, 48, 30, accent)
                p = d / name
                _write_rgb_png(p, w, h, rgb)
                return p

            p_black = _make_frame("black.png", None)
            p_a = _make_frame("a.png", (60, 120, 60), (200, 80, 40))
            p_b = _make_frame("b.png", (60, 120, 60), (40, 180, 220))
            p_c = _make_frame("c.png", (60, 120, 60), (230, 210, 50))
            p_overlay = _make_frame("overlay.png", (60, 120, 60), (140, 140, 140))

            # 1) Static intro (t1==t2) followed by real playback (t2->t3->t4) -> extends +1 frame and PASS
            seq1 = [p_a, p_a, p_b, p_c]
            sleeps1: list[float] = []
            frames1, m1 = self.mod.sample_motion_with_tail_extension(
                capture_fn=lambda fi: seq1[fi - 1],
                sleep_fn=lambda s: sleeps1.append(float(s)),
                roi_norm=roi,
                initial_frames=3,
                max_extra_frames=1,
                interval_s=2.5,
                min_moving_pairs=2,
                allow_leading_black=True,
            )
            self.assertTrue(m1["ok"], m1)
            self.assertEqual(len(frames1), 4)
            self.assertEqual(m1["extra_frames_captured"], 1)
            self.assertEqual(m1["max_consecutive_moving_pairs"], 2)
            self.assertEqual(sleeps1, [2.5, 2.5, 2.5])

            # 2) Leading 00:00/00:00 black loading frame (t1=black, t2=a, t3=b, t4=c) -> extends +1 frame and PASS
            seq2 = [p_black, p_a, p_b, p_c]
            sleeps2: list[float] = []
            frames2, m2 = self.mod.sample_motion_with_tail_extension(
                capture_fn=lambda fi: seq2[fi - 1],
                sleep_fn=lambda s: sleeps2.append(float(s)),
                roi_norm=roi,
                initial_frames=3,
                max_extra_frames=1,
                interval_s=2.5,
                min_moving_pairs=2,
                allow_leading_black=True,
            )
            self.assertTrue(m2["ok"], m2)
            self.assertEqual(len(frames2), 4)
            self.assertEqual(m2["leading_black_frames"], 1)
            self.assertEqual(m2["extra_frames_captured"], 1)
            self.assertEqual(m2["max_consecutive_moving_pairs"], 2)
            self.assertEqual(sleeps2, [2.5, 2.5, 2.5])

            # 3) Anti-FP: Loading black -> frozen frame 1 (t1=black, t2=a, t3=a) -> MUST FAIL without counting black->a
            seq3 = [p_black, p_a, p_a, p_a]
            frames3, m3 = self.mod.sample_motion_with_tail_extension(
                capture_fn=lambda fi: seq3[fi - 1],
                sleep_fn=lambda _s: None,
                roi_norm=roi,
                initial_frames=3,
                max_extra_frames=1,
                min_moving_pairs=2,
                allow_leading_black=True,
            )
            self.assertFalse(m3["ok"], m3)
            self.assertEqual(len(frames3), 3)
            self.assertEqual(m3["moving_pairs"], 0)
            self.assertEqual(m3["extra_frames_captured"], 0)

            # 4) Anti-FP: Static intro + single transient move + frozen t4 ([F, T, F]) -> MUST FAIL
            seq4 = [p_a, p_a, p_b, p_b]
            frames4, m4 = self.mod.sample_motion_with_tail_extension(
                capture_fn=lambda fi: seq4[fi - 1],
                sleep_fn=lambda _s: None,
                roi_norm=roi,
                initial_frames=3,
                max_extra_frames=1,
                min_moving_pairs=2,
                allow_leading_black=True,
            )
            self.assertFalse(m4["ok"], m4)
            self.assertEqual(len(frames4), 4)
            self.assertEqual(m4["extra_frames_captured"], 1)
            self.assertEqual(m4["max_consecutive_moving_pairs"], 1)

            # 5) Anti-FP: Control overlay fade-in (t1->t2) then frozen (t2->t3) -> MUST FAIL without extending
            seq5 = [p_a, p_overlay, p_overlay, p_a]
            frames5, m5 = self.mod.sample_motion_with_tail_extension(
                capture_fn=lambda fi: seq5[fi - 1],
                sleep_fn=lambda _s: None,
                roi_norm=roi,
                initial_frames=3,
                max_extra_frames=1,
                min_moving_pairs=2,
                allow_leading_black=True,
            )
            self.assertFalse(m5["ok"], m5)
            self.assertEqual(len(frames5), 3)
            self.assertEqual(m5["extra_frames_captured"], 0)
            self.assertEqual(m5["max_consecutive_moving_pairs"], 1)

            # 6) Anti-FP: Non-consecutive overlay fade-in + static + fade-out ([T, F, T]) -> MUST FAIL
            m6 = self.mod.evaluate_motion_sequence(
                [p_a, p_overlay, p_overlay, p_a], roi_norm=roi, min_moving_pairs=2, allow_leading_black=True
            )
            self.assertFalse(m6["ok"], m6)
            self.assertEqual(m6["moving_pairs"], 2)
            self.assertEqual(m6["max_consecutive_moving_pairs"], 1)

            # 7) Anti-FP: Mid-stream black drop ([a, black, b, c]) -> MUST FAIL even with allow_leading_black=True
            m7 = self.mod.evaluate_motion_sequence(
                [p_a, p_black, p_b, p_c], roi_norm=roi, min_moving_pairs=2, allow_leading_black=True
            )
            self.assertFalse(m7["ok"], m7)
            self.assertEqual(m7["leading_black_frames"], 0)

            # 8) Anti-FP: Permanently paused/static player ([a, a, a]) -> MUST FAIL without extending
            frames8, m8 = self.mod.sample_motion_with_tail_extension(
                capture_fn=lambda _fi: p_a,
                sleep_fn=lambda _s: None,
                roi_norm=roi,
                initial_frames=3,
                max_extra_frames=1,
                min_moving_pairs=2,
                allow_leading_black=True,
            )
            self.assertFalse(m8["ok"], m8)
            self.assertEqual(len(frames8), 3)
            self.assertEqual(m8["extra_frames_captured"], 0)

    def test_phase93_audio_hal_bindfs_and_factory_accepted_regression(self) -> None:
        """Phase 93: Wave A-2 (result=0 + factory accepted -> PASS) vs Phase 91 Step 1 (result=-1 errno=1 -> FAIL audio_hal_bindfs_failed) vs missing HAL."""
        base_common = (
            "Darwin Kernel Version 24.0.0: Tue Dec 17 00:00:00 CST 2026\n"
            "ZIZHAN_AUDIO_PRM: mode=42 framework_query=1 framework_verified=0\n"
            "ZIZHAN_AUDIO_DAEMON_AMP: armed dry=1 lvl=0\n"
            "PongWifi[6]: wifi-net: dhcp link#1 direct ack-after 2715 ms\n"
            "ZIZHAN_BT_PROBE: bridge attach=0\n"
            "ZIZHAN_BT_PROBE: bridge rx=34975 tx=7272 ibs wakes=34 fail=0\n"
            "PONG GPU BO: m2 1 x 1 us (max 1) m3 1 x 1 us (max 1) m4 1 x 1 us (max 1) m13 0 x 0 us (max 0) m14 0 x 0 us (max 0); "
            "pool 1536 MiB, in use 743 peak 947, pooled +8 fell back +0, scattered +7 (7 spans)\n"
            "ZIZHAN_VPU_SERVICE: PM_ACTIVE bank=69 slots=108,107 irq206=1 ons=1\n"
            "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 in_active=1 submitted=200 completed=200 "
            "frames=96000 nonzero=32000 max_abs=900 max_lr=900/900 starved=0 audio_output=0\n"
            "ZIZHAN_DISPLAY_POWER: PASS target=off sequence=9 saved=2047 state=0 cover_muted=0\n"
        )

        def _verdict_for(klog_inv, doctor_rc=0, doctor_report=None):
            return self.mod.evaluate_delivery_gate_verdict(
                apps_18_report={"total": 18, "nonblack_ok": 18, "missing_spawns": [], "transition_failed": []},
                safari_av={
                    "motion": {"ok": True, "moving_pairs": 2, "max_mean_abs_diff": 12.0, "min_psnr_db": 18.0},
                    "stage_klog": {"webkit_media_hits": 2, "audio_pcm": {"ok": True, "nonzero_sessions": 1}},
                },
                bilibili_av={
                    "motion": {"ok": True, "moving_pairs": 2, "max_mean_abs_diff": 10.0, "min_psnr_db": 20.0},
                    "upright_aspect_ok": True,
                    "stage_klog": {"bili_audio_active_hits": 1, "bili_compat_hits": 1, "audio_pcm": {"stereo_ok": True, "stereo_sessions": 1}},
                },
                camera_photos={
                    "viewfinder_ok": True,
                    "thumb_updated": True,
                    "photos_opened": True,
                    "opened_via": "camera_thumb",
                    "stage_klog": {"open_pass_count": 1, "photo_exif_count": 1},
                },
                outer_sleep={"outer_ok": True, "sleep_wake_ok": True},
                klog_invariants=klog_inv,
                health_rc=0,
                health_text="Verdict: PASS  Crashes: 0",
                doctor_rc=doctor_rc,
                doctor_report=doctor_report or {"overall_verdict": "PASS", "redlines": {"categories": {"audio_hal_bindfs_failed": {"count": 0}}}},
                crash_triage_rc=0,
                crash_triage_report={"crash_count": 0, "blocking_crash_count": 0},
                require_cam_ife0_lock=False,
            )

        # 1) Wave A-2 real signature: result=0 errno=0 + AudioServerPlugIn factory accepted -> PASS
        wave_a2_klog = (
            base_common
            + "Pong init: Darwin24 board HAL view result=0 errno=0\n"
            + "Dec 17 13:20:18  audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
        )
        inv_a2 = self.mod.analyze_delivery_klog(wave_a2_klog)
        self.assertTrue(inv_a2["audio_hal"]["ok"], inv_a2["audio_hal"])
        self.assertFalse(inv_a2["audio_hal"]["bindfs_failed"])
        self.assertTrue(inv_a2["audio_hal"]["factory_accepted"])
        self.assertFalse(inv_a2["audio_hal"]["not_loaded"])
        v_a2 = _verdict_for(inv_a2)
        self.assertEqual(v_a2["verdict"], "PASS", v_a2)

        # 2) Phase 91 Step 1 real signature: result=-1 errno=1 + 0 HAL lines -> HARD FAIL audio_hal_bindfs_failed
        p91_klog = base_common + "Pong init: Darwin24 board HAL view result=-1 errno=1\n"
        inv_p91 = self.mod.analyze_delivery_klog(p91_klog)
        self.assertFalse(inv_p91["audio_hal"]["ok"], inv_p91["audio_hal"])
        self.assertTrue(inv_p91["audio_hal"]["bindfs_failed"])
        self.assertEqual(inv_p91["audio_hal"]["bindfs_result"], -1)
        self.assertEqual(inv_p91["audio_hal"]["bindfs_errno"], 1)
        self.assertEqual(inv_p91["audio_hal"]["factory_accepted_count"], 0)
        v_p91 = _verdict_for(
            inv_p91,
            doctor_rc=1,
            doctor_report={"overall_verdict": "FAIL", "redlines": {"categories": {"audio_hal_bindfs_failed": {"count": 1}}}},
        )
        self.assertEqual(v_p91["verdict"], "FAIL", v_p91)
        self.assertTrue(any("audio_hal_bindfs_failed" in r for r in v_p91["reasons"]), v_p91["reasons"])
        self.assertIn("audio_hal_bindfs_failed", v_p91["failed_redlines"])

        # 3) Un-wrapped early-boot klog with bindfs result=0 errno=0 but 0 factory accepted -> FAIL audio_hal_not_loaded
        no_hal_klog = base_common + "Pong init: Darwin24 board HAL view result=0 errno=0\n"
        inv_nohal = self.mod.analyze_delivery_klog(no_hal_klog)
        self.assertFalse(inv_nohal["audio_hal"]["ok"], inv_nohal["audio_hal"])
        self.assertFalse(inv_nohal["audio_hal"]["bindfs_failed"])
        self.assertTrue(inv_nohal["audio_hal"]["not_loaded"])
        v_nohal = _verdict_for(inv_nohal)
        self.assertEqual(v_nohal["verdict"], "FAIL", v_nohal)
        self.assertTrue(any("audio_hal_not_loaded" in r for r in v_nohal["reasons"]), v_nohal["reasons"])

        # 4) Postprocessor end-to-end check on real Phase 91 Step 1 vs Wave A-2 klog snippets
        with tempfile.TemporaryDirectory(prefix="zizhan-gate-p93-") as td:
            d = Path(td)
            k_a2 = d / "klog-a2.txt"
            k_a2.write_text(wave_a2_klog, encoding="utf-8")
            doc_rc_a2, doc_obj_a2, _, _ = self.mod._run_gate_postprocessors(
                klog_path=k_a2, out_dir=d / "out-a2", env={"PATH": "/opt/homebrew/bin:/usr/bin:/bin"}
            )
            self.assertEqual(doc_rc_a2, 0, doc_obj_a2)
            self.assertEqual(doc_obj_a2["overall_verdict"], "PASS")
            self.assertEqual(doc_obj_a2["audio_hal"]["status"], "OK")

            k_p91 = d / "klog-p91.txt"
            k_p91.write_text(p91_klog, encoding="utf-8")
            doc_rc_p91, doc_obj_p91, _, _ = self.mod._run_gate_postprocessors(
                klog_path=k_p91, out_dir=d / "out-p91", env={"PATH": "/opt/homebrew/bin:/usr/bin:/bin"}
            )
            self.assertEqual(doc_rc_p91, 1, doc_obj_p91)
            self.assertEqual(doc_obj_p91["overall_verdict"], "FAIL")
            self.assertEqual(doc_obj_p91["redlines"]["categories"]["audio_hal_bindfs_failed"]["count"], 1)

    def test_phase96_safari_muted_speaker_icon_and_ensure_unmuted(self) -> None:
        """Phase 96: Verify 🔇 vs 🔊 vs hidden-bar detection and safe ensure_safari_unmuted() flows."""
        w, h = 540, 479  # 1/2 scale of 1080x958 inner panel

        def _make_safari_frame(
            *,
            pby: int = 302,
            prx: int = 336,
            bar_visible: bool = True,
            muted_icon: bool = False,
            muted_toast: bool = False,
        ) -> bytearray:
            # White page background (Bilibili desktop layout on iPad Safari)
            rgb = bytearray([248, 248, 248] * (w * h))
            # Dark player canvas [x=10..prx, y=120..pby]
            _fill_rect(rgb, w, 10, 120, prx, pby, (28, 30, 36))
            if muted_toast:
                _fill_rect(rgb, w, int(0.05 * w), int(0.51 * h), int(0.22 * w), int(0.57 * h), (20, 20, 24))
                _fill_rect(rgb, w, int(0.145 * w), int(0.538 * h), int(0.205 * w), int(0.552 * h), (235, 95, 130))
            if bar_visible:
                bar_cy = pby - int(round(0.025 * h))
                # Play/Pause icon on far left (x~=22)
                _fill_rect(rgb, w, 19, bar_cy - 4, 21, bar_cy + 5, (235, 235, 235))
                _fill_rect(rgb, w, 23, bar_cy - 4, 25, bar_cy + 5, (235, 235, 235))
                # Gear icon (⚙️) at prx - 0.125*w
                gx = prx - int(round(0.125 * w))
                _fill_rect(rgb, w, gx - 4, bar_cy - 4, gx + 5, bar_cy + 5, (235, 235, 235))
                _fill_rect(rgb, w, gx - 1, bar_cy - 1, gx + 2, bar_cy + 2, (28, 30, 36))
                # Speaker icon at prx - 0.158*w (half-scale match of real 1080x958 Bilibili SVG:
                # compact speaker back box + flared cone + curved dual wave arcs, empty top-left/bottom-right)
                sx = prx - int(round(0.158 * w))
                _fill_rect(rgb, w, sx - 4, bar_cy - 1, sx - 1, bar_cy + 2, (235, 235, 235))
                _fill_rect(rgb, w, sx - 2, bar_cy - 2, sx, bar_cy + 3, (235, 235, 235))
                _fill_rect(rgb, w, sx - 1, bar_cy - 3, sx + 1, bar_cy + 4, (235, 235, 235))
                _fill_rect(rgb, w, sx + 2, bar_cy - 1, sx + 3, bar_cy + 2, (220, 220, 220))
                _fill_rect(rgb, w, sx + 4, bar_cy - 2, sx + 5, bar_cy + 3, (220, 220, 220))
                _fill_rect(rgb, w, sx + 3, bar_cy - 3, sx + 4, bar_cy - 2, (220, 220, 220))
                _fill_rect(rgb, w, sx + 3, bar_cy + 3, sx + 4, bar_cy + 4, (220, 220, 220))
                if muted_icon:
                    # Diagonal mute slash from top-left (-5,-5) through center to bottom-right (+5,+5)
                    for d_px in range(-5, 6):
                        px = sx + d_px
                        py = bar_cy + d_px
                        _fill_rect(rgb, w, px, py, px + 2, py + 1, (245, 245, 245))
            return rgb

        with tempfile.TemporaryDirectory(prefix="zizhan-gate-p96-") as td:
            d = Path(td)
            p_muted = d / "02-safari-05-muted.png"
            p_muted_wide = d / "02-safari-02-muted-pby614.png"
            p_unmuted = d / "02-safari-05-unmuted.png"
            p_hidden = d / "02-safari-05-hidden.png"
            p_toast = d / "02-safari-04-toast.png"

            _write_rgb_png(p_muted, w, h, _make_safari_frame(pby=302, prx=336, bar_visible=True, muted_icon=True))
            _write_rgb_png(p_muted_wide, w, h, _make_safari_frame(pby=307, prx=342, bar_visible=True, muted_icon=True))
            _write_rgb_png(p_unmuted, w, h, _make_safari_frame(pby=302, prx=336, bar_visible=True, muted_icon=False))
            _write_rgb_png(p_hidden, w, h, _make_safari_frame(pby=302, prx=336, bar_visible=False))
            _write_rgb_png(p_toast, w, h, _make_safari_frame(pby=302, prx=336, bar_visible=False, muted_toast=True))

            # 1) Muted speaker icon 🔇 detected accurately (both desktop pby=604 and narrow-header pby=614)
            det_m = self.mod.detect_safari_muted_speaker_icon(p_muted)
            self.assertTrue(det_m["detected"], det_m)
            self.assertTrue(det_m["control_bar_visible"])
            self.assertEqual(det_m["speaker_state"], "muted")
            self.assertIsNotNone(det_m["tap_xy"])
            self.assertGreaterEqual(det_m["tap_xy"][0], 490)
            self.assertLessEqual(det_m["tap_xy"][0], 512)
            self.assertGreaterEqual(det_m["tap_xy"][1], 572)
            self.assertLessEqual(det_m["tap_xy"][1], 588)

            det_mw = self.mod.detect_safari_muted_speaker_icon(p_muted_wide)
            self.assertTrue(det_mw["detected"], det_mw)
            self.assertGreaterEqual(det_mw["tap_xy"][0], 500)
            self.assertLessEqual(det_mw["tap_xy"][0], 522)

            # 2) Unmuted speaker icon 🔊 MUST NOT trigger false positive
            det_u = self.mod.detect_safari_muted_speaker_icon(p_unmuted)
            self.assertFalse(det_u["detected"], det_u)
            self.assertTrue(det_u["control_bar_visible"])
            self.assertEqual(det_u["speaker_state"], "unmuted")
            self.assertIsNone(det_u["tap_xy"])

            # 3) Hidden control bar MUST NOT trigger false positive and provides safe non-Play/Pause reveal tap
            det_h = self.mod.detect_safari_muted_speaker_icon(p_hidden)
            self.assertFalse(det_h["detected"], det_h)
            self.assertFalse(det_h["control_bar_visible"])
            self.assertEqual(det_h["speaker_state"], "bar_hidden")
            self.assertIsNone(det_h["tap_xy"])
            # Safe reveal tap must be far right of Play/Pause (x<=55) and far left of "自动" (x>=350)
            self.assertGreaterEqual(det_h["reveal_tap_xy"][0], 180)
            self.assertLessEqual(det_h["reveal_tap_xy"][0], 320)

            ambient_klog = (
                "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU category=AVAudioSessionCategoryAmbient "
                "mode=AVAudioSessionModeDefault route_policy=0->0 ok=1\n"
            )
            playback_klog = (
                ambient_klog
                + "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU category=AVAudioSessionCategoryPlayback "
                "mode=AVAudioSessionModeDefault route_policy=1->0 ok=1\n"
                + "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU setActive=1 opts=0x0 ok=1 err=0\n"
            )

            # 4) ensure_safari_unmuted: faded toast + visible 🔇 (Phase 91 Step 1 scenario) -> taps 🔇 icon
            taps_m: list[tuple[int, int]] = []
            res_m = self.mod.ensure_safari_unmuted(
                recent_frames=[p_muted],
                all_frames=[p_toast, p_muted],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (p_unmuted, self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_m.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertTrue(res_m["detected"] and res_m["tapped"], res_m)
            self.assertEqual(res_m["method"], "speaker_icon_muted")
            self.assertEqual(res_m["post_speaker_state"], "unmuted")
            self.assertEqual(len(taps_m), 1)
            self.assertEqual(taps_m[0], det_m["tap_xy"])

            # 5) ensure_safari_unmuted: visible 🔊 (Wave A-2 / Gate 3 scenario) -> ZERO taps
            taps_u: list[tuple[int, int]] = []
            res_u = self.mod.ensure_safari_unmuted(
                recent_frames=[p_unmuted],
                all_frames=[p_unmuted],
                klog_slice_fn=lambda: playback_klog,
                capture_fn=lambda nm: (p_unmuted, self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_u.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertFalse(res_u["detected"] or res_u["tapped"], res_u)
            self.assertEqual(res_u["method"], "already_unmuted")
            self.assertEqual(taps_u, [])

            # 6) ensure_safari_unmuted: hidden bar + WebKit.GPU ALREADY Playback (Phase 91 Step 3) -> ZERO taps
            taps_hp: list[tuple[int, int]] = []
            res_hp = self.mod.ensure_safari_unmuted(
                recent_frames=[p_hidden],
                all_frames=[p_hidden],
                klog_slice_fn=lambda: playback_klog,
                capture_fn=lambda nm: (p_unmuted, self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_hp.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertFalse(res_hp["detected"] or res_hp["tapped"], res_hp)
            self.assertEqual(res_hp["method"], "bar_hidden_already_playback")
            self.assertEqual(taps_hp, [])

            # 7) ensure_safari_unmuted: hidden bar + WebKit.GPU stuck in Ambient (Phase 94 scenario)
            #    -> reveals control bar safely at reveal_tap_xy, confirms 🔇, then taps speaker icon
            taps_ha: list[tuple[int, int]] = []
            cap_seq = [p_muted, p_unmuted]
            res_ha = self.mod.ensure_safari_unmuted(
                recent_frames=[p_hidden],
                all_frames=[p_hidden],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (cap_seq.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_ha.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertTrue(res_ha["detected"] and res_ha["tapped"], res_ha)
            self.assertEqual(res_ha["method"], "revealed_speaker_icon_muted")
            self.assertEqual(res_ha["post_speaker_state"], "unmuted")
            self.assertEqual(len(taps_ha), 2)
            self.assertEqual(taps_ha[0], det_h["reveal_tap_xy"])
            self.assertNotEqual(taps_ha[0], self.mod.SAFARI_PLAYER_TAP)
            self.assertEqual(taps_ha[1], det_m["tap_xy"])

            # 8) ensure_safari_unmuted: hidden bar + Ambient -> reveals bar showing 🔊 -> MUST NOT tap speaker
            taps_hau: list[tuple[int, int]] = []
            res_hau = self.mod.ensure_safari_unmuted(
                recent_frames=[p_hidden],
                all_frames=[p_hidden],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (p_unmuted, self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_hau.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertFalse(res_hau["detected"] or res_hau["tapped"], res_hau)
            self.assertEqual(res_hau["method"], "revealed_already_unmuted")
            self.assertEqual(taps_hau, [det_h["reveal_tap_xy"]])

            # 9) Phase 97C: iPadOS Safari :hover-first -> 1st tap leaves muted popup, 2nd tap unmutes
            taps_h2: list[tuple[int, int]] = []
            caps_h2 = [p_muted, p_unmuted]
            sleeps_h2: list[float] = []
            res_h2 = self.mod.ensure_safari_unmuted(
                recent_frames=[p_muted],
                all_frames=[p_muted],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_h2.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_h2.append(xy),
                sleep_fn=lambda s: sleeps_h2.append(s),
            )
            self.assertTrue(res_h2["detected"] and res_h2["tapped"], res_h2)
            self.assertTrue(res_h2["hover_second_tap"], res_h2)
            self.assertNotIn("slider_tap_xy", res_h2)
            self.assertEqual(res_h2["post_speaker_state"], "unmuted")
            self.assertEqual(taps_h2, [det_m["tap_xy"], det_m["tap_xy"]])
            self.assertIn(4.0, sleeps_h2)

            # 10) Phase 97C: iPadOS Safari :hover-first + volume=0 -> 2nd tap still muted, 3rd tap hits volume track (tx, ty-80)
            taps_h3: list[tuple[int, int]] = []
            caps_h3 = [p_muted, p_muted, p_unmuted]
            sleeps_h3: list[float] = []
            res_h3 = self.mod.ensure_safari_unmuted(
                recent_frames=[p_muted],
                all_frames=[p_muted],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_h3.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_h3.append(xy),
                sleep_fn=lambda s: sleeps_h3.append(s),
            )
            self.assertTrue(res_h3["detected"] and res_h3["tapped"], res_h3)
            self.assertTrue(res_h3["hover_second_tap"], res_h3)
            expected_slider = (det_m["tap_xy"][0], max(1, det_m["tap_xy"][1] - 80))
            self.assertEqual(res_h3["slider_tap_xy"], list(expected_slider))
            self.assertEqual(res_h3["post_speaker_state"], "unmuted")
            self.assertEqual(taps_h3, [det_m["tap_xy"], det_m["tap_xy"], expected_slider])
            self.assertIn(4.0, sleeps_h3)

            # 11) Phase 97C Wave 2 catch: muted_toast tap reveals control bar still muted -> chains speaker :hover-first
            det_toast = self.mod.detect_safari_muted_toast(p_toast)
            self.assertTrue(det_toast["detected"], det_toast)
            taps_ts: list[tuple[int, int]] = []
            caps_ts = [p_muted, p_muted, p_unmuted]
            sleeps_ts: list[float] = []
            res_ts = self.mod.ensure_safari_unmuted(
                recent_frames=[p_toast],
                all_frames=[p_toast],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_ts.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_ts.append(xy),
                sleep_fn=lambda s: sleeps_ts.append(s),
            )
            self.assertTrue(res_ts["detected"] and res_ts["tapped"], res_ts)
            self.assertEqual(res_ts["method"], "muted_toast_then_speaker")
            self.assertTrue(res_ts["hover_second_tap"], res_ts)
            self.assertEqual(res_ts["post_speaker_state"], "unmuted")
            self.assertEqual(res_ts["toast_tap_xy"], list(det_toast["tap_xy"]))
            self.assertEqual(taps_ts, [tuple(det_toast["tap_xy"]), det_m["tap_xy"], det_m["tap_xy"]])

            # 12) analyze_stage_klog_safari reports webkit_playback_hits while keeping strict PCM gate
            saf_amb = self.mod.analyze_stage_klog_safari(ambient_klog)
            self.assertEqual(saf_amb["webkit_playback_hits"], 0)
            self.assertFalse(saf_amb["ok"])
            saf_pb_no_pcm = self.mod.analyze_stage_klog_safari(playback_klog)
            self.assertEqual(saf_pb_no_pcm["webkit_playback_hits"], 2)
            self.assertFalse(saf_pb_no_pcm["ok"])

    def test_phase97b_audio_timeline_wrapup_telemetry_and_exception_safety(self) -> None:
        """Phase 97B-Prep: Automatic audio-timeline.json emission, summary['audio_timeline'] fields, and fault isolation."""
        self.assertIn("zizhan-audio-timeline.py", self.mod.REQUIRED_SIBLING_TOOLS)

        with tempfile.TemporaryDirectory(prefix="zizhan-gate-p97b-") as td:
            root = Path(td)

            # 1) Healthy stitched early + full delivery klog -> audio-timeline.json + summary['audio_timeline']
            d_ok = root / "wave-healthy"
            d_ok.mkdir()
            early_lines = (
                "Darwin Kernel Version 24.0.0\n"
                "Pong init: Darwin24 board HAL view result=0 errno=0\n"
                "audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
                "ZizhanAudio HAL: AudioServerPlugIn initialized connected=1\n"
                "ZizhanAudio HAL: routing mode=builtin-codec\n"
                "ZizhanAudio HAL: mute set object=7 muted=1\n"
                "ZizhanAudio HAL: mute set object=7 muted=0\n"
            )
            full_lines = early_lines + (
                "ZIZHAN_AUDIO_SESSION: bili-universal category=AVAudioSessionCategoryPlayback mode=AVAudioSessionModeDefault route_policy=0->0 ok=1\n"
                "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
                "ZizhanAudio HAL: StartIO result=0 client=2 users=1\n"
                "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=100 capture=0 audio_output=0\n"
                "ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=500 read_in=0\n"
                "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 frames=192000 nonzero=185000 max_abs=12000 max_lr=12000/11900 starved=0\n"
            )
            (d_ok / "klog-boot-early.txt").write_text(early_lines, encoding="utf-8")
            (d_ok / "klog-delivery-gate.txt").write_text(full_lines, encoding="utf-8")

            summary_ok: dict = {}
            compact_ok = self.mod.run_audio_timeline_telemetry(
                out_dir=d_ok,
                klog_path=d_ok / "klog-delivery-gate.txt",
                summary=summary_ok,
            )
            tl_file = d_ok / "audio-timeline.json"
            self.assertTrue(tl_file.is_file())
            tl_json = json.loads(tl_file.read_text(encoding="utf-8"))
            self.assertEqual(tl_json["diagnosis"]["verdict"], "startio_healthy")
            self.assertEqual(summary_ok["audio_timeline"], compact_ok)
            self.assertTrue(compact_ok["ok"])
            self.assertEqual(compact_ok["verdict"], "startio_healthy")
            self.assertTrue(compact_ok["hal_loaded"])
            self.assertTrue(compact_ok["bindfs_ok"])
            self.assertEqual(compact_ok["routing_mode"], "builtin-codec")
            self.assertEqual(compact_ok["playback_startio_pass"], 1)
            self.assertEqual(compact_ok["max_playback_nonzero_pcm"], 185000)
            self.assertEqual(compact_ok["decode_clock_stall_pairs"], 0)

            # 2) Cold StartIO blocked (C2 signature) -> verdict == cold_startio_blocked + stall_pairs >= 2
            d_c2 = root / "wave-c2"
            d_c2.mkdir()
            c2_klog = early_lines + (
                "ZIZHAN_AUDIO_SESSION: bili-universal category=AVAudioSessionCategoryPlayback mode=AVAudioSessionModeDefault route_policy=0->0 ok=1\n"
                "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
                "SDL_MonitorGetErrorInternal[PlayProblem] block 6116 ms\n"
                "[1000]decode clock 0.278 serial 1 audio size 16384\n"
                "SDL_MonitorGetErrorInternal[PlayProblem] block 3114 ms\n"
                "[4080]decode clock 0.556 serial 1 audio size 16384\n"
                "SDL_MonitorGetErrorInternal[PlayProblem] block 3115 ms\n"
                "[7160]decode clock 0.834 serial 1 audio size 16384\n"
            )
            (d_c2 / "klog-delivery-gate.txt").write_text(c2_klog, encoding="utf-8")
            summary_c2: dict = {}
            compact_c2 = self.mod.run_audio_timeline_telemetry(
                out_dir=d_c2,
                klog_path=d_c2 / "klog-delivery-gate.txt",
                summary=summary_c2,
            )
            self.assertTrue((d_c2 / "audio-timeline.json").is_file())
            self.assertTrue(compact_c2["ok"])
            self.assertEqual(compact_c2["verdict"], "cold_startio_blocked")
            self.assertTrue(compact_c2["hal_loaded"])
            self.assertEqual(compact_c2["routing_mode"], "builtin-codec")
            self.assertEqual(compact_c2["playback_startio_pass"], 0)
            self.assertEqual(compact_c2["max_playback_nonzero_pcm"], 0)
            self.assertEqual(compact_c2["decode_clock_stall_pairs"], 2)
            self.assertIn("audio_timeline", summary_c2)

            # 3) Fault isolation: loader exception must warn & populate safe fallback without crashing
            d_err = root / "wave-err"
            d_err.mkdir()
            summary_err: dict = {}

            def _boom(_name: str):
                raise RuntimeError("simulated timeline import failure")

            compact_err = self.mod.run_audio_timeline_telemetry(
                out_dir=d_err,
                klog_path=d_err / "missing.txt",
                summary=summary_err,
                load_module_fn=_boom,
            )
            self.assertFalse(compact_err["ok"])
            self.assertEqual(compact_err["verdict"], "error")
            self.assertIn("simulated timeline import failure", compact_err["warning"])
            self.assertEqual(summary_err["audio_timeline"]["verdict"], "error")
            self.assertEqual(compact_err["prewarm_stripped_total"], 0)
            self.assertEqual(compact_err["start_probe_err_66681_count"], 0)

    def test_phase97c_r12_prefix_compat_and_audio_timeline_telemetry_passthrough(self) -> None:
        """Phase 97C: Dual prefix (ZIZHAN_AUDIO_SESSION/ZIZHAN_AVAS) + R12 prewarm/start_probe passthrough."""
        # 1) Stage regexes match both ZIZHAN_AUDIO_SESSION and ZIZHAN_AVAS (and preserve strict PCM gate)
        saf_avas = (
            "ZIZHAN_VPU_SERVICE: PM_ACTIVE bank=69\n"
            "ZIZHAN_AVAS: com.apple.WebKit.GPU category=AVAudioSessionCategoryPlayback ok=1\n"
            "ZIZHAN_AVAS: com.apple.WebKit.GPU setActive=1 opts=0x0->0x0 ok=1 err=0\n"
        )
        saf_res = self.mod.analyze_stage_klog_safari(saf_avas)
        self.assertEqual(saf_res["webkit_playback_hits"], 2)
        self.assertFalse(saf_res["ok"])  # Zero relaxation of PCM hard gate

        bili_avas = (
            "ZIZHAN_AVAS: bili-universal setActive=1 opts=0x0->0x0 ok=1 err=0\n"
            "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0\n"
        )
        bili_res = self.mod.analyze_stage_klog_bilibili(bili_avas)
        self.assertEqual(bili_res["bili_audio_active_hits"], 2)
        self.assertFalse(bili_res["ok"])  # Zero relaxation of stereo PCM hard gate

        # 2) run_audio_timeline_telemetry forwards all R12 metrics for exact Phase 97C live logs
        with tempfile.TemporaryDirectory(prefix="zizhan-gate-p97c-") as td:
            d = Path(td) / "wave-p97c"
            d.mkdir()
            klog = (
                "Darwin Kernel Version 24.0.0\n"
                "Pong init: Darwin24 board HAL view result=0 errno=0\n"
                "audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
                "ZizhanAudio HAL: routing mode=builtin-codec\n"
                "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0\n"
                "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 skipped_prewarm=1 raw_opts=0x20000000 mode=2\n"
                "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
                "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=0 (0x0) dt_ms=14 avas_active=1\n"
                "ZIZHAN_AUDIO_START_PROBE: com.apple.WebKit.GPU fn=AudioOutputUnitStart rc=0 (0x0) dt_ms=9 avas_active=1\n"
                "ZizhanAudio HAL: StartIO result=0 client=2 users=1\n"
                "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=100 capture=0 audio_output=0\n"
                "ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=500 read_in=0\n"
                "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 frames=192000 nonzero=185000 max_abs=12000 max_lr=12000/11900 starved=0\n"
            )
            (d / "klog-delivery-gate.txt").write_text(klog, encoding="utf-8")
            summary: dict = {}
            compact = self.mod.run_audio_timeline_telemetry(
                out_dir=d,
                klog_path=d / "klog-delivery-gate.txt",
                summary=summary,
            )
            self.assertTrue(compact["ok"])
            self.assertEqual(compact["verdict"], "startio_healthy")
            self.assertEqual(compact["opts_0x20000000_unreleased"], 0)
            self.assertEqual(compact["prewarm_stripped_total"], 1)
            self.assertEqual(compact["prewarm_skipped_total"], 1)
            self.assertEqual(compact["start_probe_total"], 2)
            self.assertEqual(compact["start_probe_ok_count"], 2)
            self.assertEqual(compact["start_probe_err_66681_count"], 0)
            self.assertEqual(compact["start_probe_max_dt_ms"], 14)
            self.assertEqual(summary["audio_timeline"], compact)

    def test_phase98e_safari_muted_toast_bar_hidden_fallback(self) -> None:
        """Phase 98E: muted_toast -> post_speaker_state=='bar_hidden' reveal + :hover-first fallback & skip."""
        w, h = 540, 479  # 1/2 scale of 1080x958 inner panel

        def _make_safari_frame(
            *,
            bar_visible: bool = True,
            muted_icon: bool = False,
            muted_toast: bool = False,
        ) -> bytearray:
            pby, prx = 302, 336
            rgb = bytearray([248, 248, 248] * (w * h))
            _fill_rect(rgb, w, 10, 120, prx, pby, (28, 30, 36))
            if muted_toast:
                _fill_rect(rgb, w, int(0.05 * w), int(0.51 * h), int(0.22 * w), int(0.57 * h), (20, 20, 24))
                _fill_rect(rgb, w, int(0.145 * w), int(0.538 * h), int(0.205 * w), int(0.552 * h), (235, 95, 130))
            if bar_visible:
                bar_cy = pby - int(round(0.025 * h))
                _fill_rect(rgb, w, 19, bar_cy - 4, 21, bar_cy + 5, (235, 235, 235))
                _fill_rect(rgb, w, 23, bar_cy - 4, 25, bar_cy + 5, (235, 235, 235))
                gx = prx - int(round(0.125 * w))
                _fill_rect(rgb, w, gx - 4, bar_cy - 4, gx + 5, bar_cy + 5, (235, 235, 235))
                _fill_rect(rgb, w, gx - 1, bar_cy - 1, gx + 2, bar_cy + 2, (28, 30, 36))
                sx = prx - int(round(0.158 * w))
                _fill_rect(rgb, w, sx - 4, bar_cy - 1, sx - 1, bar_cy + 2, (235, 235, 235))
                _fill_rect(rgb, w, sx - 2, bar_cy - 2, sx, bar_cy + 3, (235, 235, 235))
                _fill_rect(rgb, w, sx - 1, bar_cy - 3, sx + 1, bar_cy + 4, (235, 235, 235))
                _fill_rect(rgb, w, sx + 2, bar_cy - 1, sx + 3, bar_cy + 2, (220, 220, 220))
                _fill_rect(rgb, w, sx + 4, bar_cy - 2, sx + 5, bar_cy + 3, (220, 220, 220))
                _fill_rect(rgb, w, sx + 3, bar_cy - 3, sx + 4, bar_cy - 2, (220, 220, 220))
                _fill_rect(rgb, w, sx + 3, bar_cy + 3, sx + 4, bar_cy + 4, (220, 220, 220))
                if muted_icon:
                    for d_px in range(-5, 6):
                        px = sx + d_px
                        py = bar_cy + d_px
                        _fill_rect(rgb, w, px, py, px + 2, py + 1, (245, 245, 245))
            return rgb

        ambient_klog = (
            "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU category=AVAudioSessionCategoryAmbient "
            "mode=AVAudioSessionModeDefault route_policy=0->0 ok=1\n"
        )
        playback_klog = (
            ambient_klog
            + "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU category=AVAudioSessionCategoryPlayback "
            "mode=AVAudioSessionModeDefault route_policy=1->0 ok=1\n"
        )

        with tempfile.TemporaryDirectory(prefix="zizhan-gate-p98e-") as td:
            d = Path(td)
            p_toast = d / "02-safari-04-play-t3.png"
            p_hidden = d / "02-safari-08-hidden.png"
            p_muted = d / "02-safari-08a-muted.png"
            p_unmuted = d / "02-safari-08b-unmuted.png"
            _write_rgb_png(p_toast, w, h, _make_safari_frame(bar_visible=False, muted_toast=True))
            _write_rgb_png(p_hidden, w, h, _make_safari_frame(bar_visible=False))
            _write_rgb_png(p_muted, w, h, _make_safari_frame(bar_visible=True, muted_icon=True))
            _write_rgb_png(p_unmuted, w, h, _make_safari_frame(bar_visible=True, muted_icon=False))

            det_toast = self.mod.detect_safari_muted_toast(p_toast)
            det_hidden = self.mod.detect_safari_muted_speaker_icon(p_hidden)
            det_muted = self.mod.detect_safari_muted_speaker_icon(p_muted)
            self.assertTrue(det_toast["detected"], det_toast)
            self.assertEqual(det_hidden["speaker_state"], "bar_hidden")
            self.assertEqual(det_muted["speaker_state"], "muted")
            toast_xy = tuple(det_toast["tap_xy"])
            reveal_xy = tuple(det_hidden["reveal_tap_xy"])
            spk_xy = tuple(det_muted["tap_xy"])
            self.assertNotEqual(reveal_xy, self.mod.SAFARI_PLAYER_TAP)

            # 1) muted_toast -> bar_hidden -> reveal_bar shows muted -> chains :hover-first 2nd tap -> unmuted
            taps_1: list[tuple[int, int]] = []
            caps_1 = [p_hidden, p_muted, p_muted, p_unmuted]
            sleeps_1: list[float] = []
            res_1 = self.mod.ensure_safari_unmuted(
                recent_frames=[p_toast],
                all_frames=[p_toast],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_1.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_1.append(xy),
                sleep_fn=lambda s: sleeps_1.append(s),
            )
            self.assertTrue(res_1["detected"] and res_1["tapped"], res_1)
            self.assertEqual(res_1["method"], "muted_toast_bar_hidden_then_speaker")
            self.assertEqual(res_1["initial_post_speaker_state"], "bar_hidden")
            self.assertTrue(res_1["reveal_tapped"])
            self.assertEqual(res_1["reveal_tap_xy"], list(reveal_xy))
            self.assertEqual(res_1["revealed_speaker_state"], "muted")
            self.assertTrue(res_1["hover_second_tap"])
            self.assertEqual(res_1["post_speaker_state"], "unmuted")
            self.assertEqual(
                res_1["unmute_action"],
                "muted_toast->bar_hidden->reveal_bar->muted->speaker_hover_click2",
            )
            self.assertEqual(taps_1, [toast_xy, reveal_xy, spk_xy, spk_xy])
            self.assertIn(4.0, sleeps_1)

            # 2) muted_toast -> bar_hidden -> reveal_bar shows ALREADY unmuted -> MUST skip speaker click
            taps_2: list[tuple[int, int]] = []
            caps_2 = [p_hidden, p_unmuted]
            res_2 = self.mod.ensure_safari_unmuted(
                recent_frames=[p_toast],
                all_frames=[p_toast],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_2.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_2.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertTrue(res_2["detected"] and res_2["tapped"], res_2)
            self.assertEqual(res_2["method"], "muted_toast_bar_hidden_confirmed_unmuted")
            self.assertEqual(res_2["initial_post_speaker_state"], "bar_hidden")
            self.assertTrue(res_2["reveal_tapped"])
            self.assertEqual(res_2["revealed_speaker_state"], "unmuted")
            self.assertEqual(res_2["post_speaker_state"], "unmuted")
            self.assertNotIn("hover_second_tap", res_2)
            self.assertEqual(
                res_2["unmute_action"],
                "muted_toast->bar_hidden->reveal_bar->already_unmuted_skip_speaker",
            )
            self.assertEqual(taps_2, [toast_xy, reveal_xy])

            # 3a) muted_toast -> bar_hidden -> reveal_bar still bar_hidden + Ambient -> chains speaker fallback
            taps_3a: list[tuple[int, int]] = []
            caps_3a = [p_hidden, p_hidden, p_muted, p_unmuted]
            res_3a = self.mod.ensure_safari_unmuted(
                recent_frames=[p_toast],
                all_frames=[p_toast],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_3a.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_3a.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(res_3a["method"], "muted_toast_bar_hidden_then_speaker")
            self.assertEqual(res_3a["revealed_speaker_state"], "bar_hidden")
            self.assertTrue(res_3a["hover_second_tap"])
            self.assertEqual(res_3a["post_speaker_state"], "unmuted")
            self.assertEqual(
                res_3a["unmute_action"],
                "muted_toast->bar_hidden->reveal_bar->bar_hidden->speaker_hover_click2",
            )
            self.assertEqual(
                taps_3a,
                [
                    toast_xy,
                    reveal_xy,
                    self.mod.SAFARI_SPEAKER_UNMUTE_TAP,
                    self.mod.SAFARI_SPEAKER_UNMUTE_TAP,
                ],
            )

            # 3b) muted_toast -> bar_hidden -> reveal_bar still bar_hidden + Playback -> skips speaker tap
            taps_3b: list[tuple[int, int]] = []
            caps_3b = [p_hidden, p_hidden]
            res_3b = self.mod.ensure_safari_unmuted(
                recent_frames=[p_toast],
                all_frames=[p_toast],
                klog_slice_fn=lambda: playback_klog,
                capture_fn=lambda nm: (caps_3b.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_3b.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(res_3b["method"], "muted_toast_bar_hidden_already_playback")
            self.assertTrue(res_3b["webkit_playback_seen"])
            self.assertEqual(
                res_3b["unmute_action"],
                "muted_toast->bar_hidden->reveal_bar->bar_hidden_webkit_playback_skip_speaker",
            )
            self.assertEqual(taps_3b, [toast_xy, reveal_xy])

            # 4) Branch 3 revealed_muted_toast -> bar_hidden -> reveal_bar shows muted -> chains speaker
            taps_4: list[tuple[int, int]] = []
            caps_4 = [p_toast, p_hidden, p_muted, p_unmuted]
            res_4 = self.mod.ensure_safari_unmuted(
                recent_frames=[p_hidden],
                all_frames=[p_hidden],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_4.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_4.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(res_4["method"], "revealed_muted_toast_bar_hidden_then_speaker")
            self.assertEqual(res_4["post_speaker_state"], "unmuted")
            self.assertEqual(
                res_4["unmute_action"],
                "revealed_muted_toast->bar_hidden->reveal_bar->muted->speaker_tap",
            )
            self.assertEqual(taps_4, [reveal_xy, toast_xy, reveal_xy, spk_xy])

    def test_phase98f_safari_stopio_20s_window_and_stage_session_decrosstalk(self) -> None:
        """Phase 98F: 20s StopIO tail window + stage-owned session=<N> de-crosstalk (Gate #4 timeline)."""
        self.assertGreaterEqual(self.mod.SAFARI_POST_UNMUTE_DWELL_S, 2.5)
        self.assertGreaterEqual(self.mod.STAGE_AUDIO_STOP_IO_MAX_WAIT_S, 20.0)

        # Verify source wiring for post-unmute dwell, 20s StopIO cap, and no unregistered about:blank open
        src_text = MOD_PATH.read_text(encoding="utf-8")
        self.assertIn("SAFARI_POST_UNMUTE_DWELL_S", src_text)
        self.assertNotIn('"about:blank"', src_text)
        self.assertIn("STAGE_AUDIO_STOP_IO_MAX_WAIT_S", src_text)

        prior_boot = (
            b"ZIZHAN_AUDIO_DAEMON: session=1 start anchor=100 capture=1 audio_output=0\n"
            b"ZIZHAN_AUDIO_DAEMON: session=1 PASS has_out=1 in_active=1 submitted=384 completed=384 "
            b"frames=184320 nonzero=42009 max_abs=1369 max_lr=1369/1369 starved=0 audio_output=0\n"
            b"ZIZHAN_AUDIO_DAEMON: session=2 start anchor=200 capture=1 audio_output=0\n"
            b"ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 in_active=1 submitted=146 completed=146 "
            b"frames=70080 nonzero=0 max_abs=0 max_lr=0/0 starved=0 audio_output=0\n"
        )
        safari_open = (
            b"ZIZHAN_AUDIO_DAEMON: session=3 start anchor=3310314284 capture=1 audio_output=0\n"
            b"ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU setActive=1 opts=0x0 ok=1 err=0\n"
            b"ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU category=AVAudioSessionCategoryPlayback "
            b"mode=AVAudioSessionModeDefault route_policy=1->0 ok=1\n"
        )
        safari_pass_at_13_5s = (
            b"ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU setActive=0 opts=0x0 ok=1 err=0\n"
            b"ZIZHAN_AUDIO_DAEMON: session=3 PASS has_out=1 in_active=1 submitted=4494 completed=4494 "
            b"frames=2157120 nonzero=407558 max_abs=12059 max_lr=12059/12059 starved=0 audio_output=0\n"
        )

        # 1) Reproduce Carbon Gate #4: session=3 PASS arrives at +13.5 s after key home
        #    - Old 10.0 s cap misses it; Phase 98F 20.0 s cap captures it right after 13.5 s
        def _run_safari_wait(max_wait_s: float):
            stream = bytearray(prior_boot)
            now = [0.0]
            injected = [False]
            nudges = [0]

            def _fetch(since: int, max_b: int):
                if not injected[0] and now[0] >= 13.5:
                    stream.extend(safari_pass_at_13_5s)
                    injected[0] = True
                total = len(stream)
                if since >= total:
                    return b"", total, total, 0
                chunk = bytes(stream[since : min(total, since + max_b)])
                return chunk, since + len(chunk), total, 0

            col = self.mod.IncrementalKlogCollector(_fetch)
            col.pull()
            saf_s = col.mark("safari_start")
            stream.extend(safari_open)
            col.pull()

            pcm = self.mod.wait_for_stage_audio_pass(
                col,
                saf_s,
                min_wait_s=3.5,
                max_wait_s=max_wait_s,
                poll_interval_s=1.0,
                nudge_after_s=6.0,
                nudge_fn=lambda: nudges.__setitem__(0, nudges[0] + 1),
                sleep_fn=lambda dt: now.__setitem__(0, now[0] + float(dt)),
                monotonic_fn=lambda: now[0],
            )
            saf_e = col.mark("safari_end")
            stage = self.mod.analyze_stage_klog_safari(
                col.slice_text(saf_s, saf_e),
                prior_klog=col.slice_text(0, saf_s),
            )
            return pcm, stage, now[0], nudges[0]

        pcm_old, st_old, t_old, n_old = _run_safari_wait(10.0)
        self.assertFalse(pcm_old["ok"], pcm_old)
        self.assertEqual(pcm_old["active_session_ids"], [3])
        self.assertFalse(st_old["ok"], st_old)
        self.assertEqual(n_old, 1)
        self.assertGreaterEqual(t_old, 10.0)

        pcm_new, st_new, t_new, n_new = _run_safari_wait(self.mod.STAGE_AUDIO_STOP_IO_MAX_WAIT_S)
        self.assertTrue(pcm_new["ok"], pcm_new)
        self.assertEqual(pcm_new["started_session_ids"], [3])
        self.assertEqual(pcm_new["active_session_ids"], [])
        self.assertEqual(pcm_new["sessions"][0]["session"], 3)
        self.assertEqual(pcm_new["sessions"][0]["nonzero"], 407558)
        self.assertTrue(st_new["ok"], st_new)
        self.assertEqual(n_new, 1)
        self.assertGreaterEqual(t_new, 13.5)
        self.assertLess(t_new, 16.0)

        # 2) De-crosstalk in Bilibili stage: Safari's leaked session=3 PASS lands in bili_start,
        #    followed by Bilibili's session=4 start and session=4 PASS at t=9.0 s.
        #    wait_for_stage_audio_pass MUST NOT exit early at 4.0 s on session=3 PASS!
        bili_stream = bytearray(prior_boot + safari_open)
        bili_now = [0.0]
        bili_s4_closed = [False]

        def _fetch_bili(since: int, max_b: int):
            if not bili_s4_closed[0] and bili_now[0] >= 9.0:
                bili_stream.extend(
                    b"ZIZHAN_AUDIO_DAEMON: session=4 PASS has_out=1 in_active=1 submitted=2628 completed=2628 "
                    b"frames=1261440 nonzero=875803 max_abs=12726 max_lr=12726/12726 starved=0 audio_output=0\n"
                )
                bili_s4_closed[0] = True
            total = len(bili_stream)
            if since >= total:
                return b"", total, total, 0
            chunk = bytes(bili_stream[since : min(total, since + max_b)])
            return chunk, since + len(chunk), total, 0

        col_b = self.mod.IncrementalKlogCollector(_fetch_bili)
        col_b.pull()
        bili_s = col_b.mark("bili_start")
        # Delayed Safari session=3 PASS leaks right at start of Bilibili slice, then Bilibili starts session=4
        bili_stream.extend(safari_pass_at_13_5s)
        bili_stream.extend(
            b"ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
            b"ZIZHAN_AUDIO_DAEMON: session=4 start anchor=4522444988 capture=1 audio_output=0\n"
        )
        col_b.pull()

        bili_pcm = self.mod.wait_for_stage_audio_pass(
            col_b,
            bili_s,
            min_wait_s=4.0,
            max_wait_s=self.mod.STAGE_AUDIO_STOP_IO_MAX_WAIT_S,
            poll_interval_s=1.0,
            nudge_after_s=6.0,
            require_stereo=True,
            nudge_fn=lambda: None,
            sleep_fn=lambda dt: bili_now.__setitem__(0, bili_now[0] + float(dt)),
            monotonic_fn=lambda: bili_now[0],
        )
        self.assertGreaterEqual(bili_now[0], 9.0)
        self.assertTrue(bili_pcm["stereo_ok"], bili_pcm)
        self.assertEqual(bili_pcm["started_session_ids"], [4])
        self.assertEqual(bili_pcm["active_session_ids"], [])
        self.assertEqual([s["session"] for s in bili_pcm["sessions"]], [4])
        self.assertEqual(bili_pcm["sessions"][0]["nonzero"], 875803)
        self.assertEqual([s["session"] for s in bili_pcm["ignored_foreign_sessions"]], [3])

        bili_e = col_b.mark("bili_end")
        bili_stage = self.mod.analyze_stage_klog_bilibili(
            col_b.slice_text(bili_s, bili_e),
            prior_klog=col_b.slice_text(0, bili_s),
        )
        self.assertTrue(bili_stage["ok"], bili_stage)
        self.assertEqual([s["session"] for s in bili_stage["audio_pcm"]["sessions"]], [4])
        self.assertEqual([s["session"] for s in bili_stage["audio_pcm"]["ignored_foreign_sessions"]], [3])

        # 3) Anti-FP: If Bilibili fails StartIO (0 sessions started in slice) and only Safari's
        #    leaked session=3 PASS appears, Bilibili MUST FAIL (never credit foreign session=3)
        leaked_only_bili = (
            safari_pass_at_13_5s.decode("latin-1")
            + "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
        )
        bili_fp = self.mod.analyze_stage_klog_bilibili(
            leaked_only_bili,
            prior_klog=(prior_boot + safari_open).decode("latin-1"),
        )
        self.assertFalse(bili_fp["ok"], bili_fp)
        self.assertFalse(bili_fp["audio_pcm"]["stereo_ok"], bili_fp)
        self.assertEqual(bili_fp["audio_pcm"]["nonzero_sessions"], 0)
        self.assertEqual([s["session"] for s in bili_fp["audio_pcm"]["ignored_foreign_sessions"]], [3])

        # 4) Active unclosed second session guard: if session=3 already passed with nonzero PCM
        #    but session=4 started in the same stage is still active, wait until session=4 closes too
        multi_stream = bytearray()
        multi_now = [0.0]
        multi_s4_closed = [False]

        def _fetch_multi(since: int, max_b: int):
            if not multi_s4_closed[0] and multi_now[0] >= 8.0:
                multi_stream.extend(
                    b"ZIZHAN_AUDIO_DAEMON: session=4 PASS has_out=1 in_active=1 submitted=200 completed=200 "
                    b"frames=96000 nonzero=50000 max_abs=2000 max_lr=2000/2000 starved=0 audio_output=0\n"
                )
                multi_s4_closed[0] = True
            total = len(multi_stream)
            if since >= total:
                return b"", total, total, 0
            chunk = bytes(multi_stream[since : min(total, since + max_b)])
            return chunk, since + len(chunk), total, 0

        col_m = self.mod.IncrementalKlogCollector(_fetch_multi)
        ms = col_m.mark("s")
        multi_stream.extend(
            b"ZIZHAN_AUDIO_DAEMON: session=3 start anchor=1 capture=1 audio_output=0\n"
            b"ZIZHAN_AUDIO_DAEMON: session=3 PASS has_out=1 in_active=1 submitted=100 completed=100 "
            b"frames=48000 nonzero=5000 max_abs=800 max_lr=800/800 starved=0 audio_output=0\n"
            b"ZIZHAN_AUDIO_DAEMON: session=4 start anchor=2 capture=1 audio_output=0\n"
        )
        col_m.pull()
        m_pcm = self.mod.wait_for_stage_audio_pass(
            col_m,
            ms,
            min_wait_s=2.0,
            max_wait_s=15.0,
            poll_interval_s=1.0,
            sleep_fn=lambda dt: multi_now.__setitem__(0, multi_now[0] + float(dt)),
            monotonic_fn=lambda: multi_now[0],
        )
        self.assertGreaterEqual(multi_now[0], 8.0)
        self.assertEqual(m_pcm["active_session_ids"], [])
        self.assertEqual([s["session"] for s in m_pcm["sessions"]], [3, 4])

    def test_phase98h_speaker_hover_bar_hidden_fallback_and_anti_remute(self) -> None:
        """Phase 98H: _tap_speaker_with_hover_fallback handles post_speaker_state=='bar_hidden' (Phase 98G)."""
        w, h = 540, 479

        def _make_safari_frame(*, bar_visible: bool, muted_icon: bool = False) -> bytearray:
            pby, prx = 302, 336
            rgb = bytearray([248, 248, 248] * (w * h))
            _fill_rect(rgb, w, 10, 120, prx, pby, (28, 30, 36))
            if bar_visible:
                bar_cy = pby - int(round(0.025 * h))
                _fill_rect(rgb, w, 19, bar_cy - 4, 21, bar_cy + 5, (235, 235, 235))
                _fill_rect(rgb, w, 23, bar_cy - 4, 25, bar_cy + 5, (235, 235, 235))
                gx = prx - int(round(0.125 * w))
                _fill_rect(rgb, w, gx - 4, bar_cy - 4, gx + 5, bar_cy + 5, (235, 235, 235))
                _fill_rect(rgb, w, gx - 1, bar_cy - 1, gx + 2, bar_cy + 2, (28, 30, 36))
                sx = prx - int(round(0.158 * w))
                _fill_rect(rgb, w, sx - 4, bar_cy - 1, sx - 1, bar_cy + 2, (235, 235, 235))
                _fill_rect(rgb, w, sx - 2, bar_cy - 2, sx, bar_cy + 3, (235, 235, 235))
                _fill_rect(rgb, w, sx - 1, bar_cy - 3, sx + 1, bar_cy + 4, (235, 235, 235))
                _fill_rect(rgb, w, sx + 2, bar_cy - 1, sx + 3, bar_cy + 2, (220, 220, 220))
                _fill_rect(rgb, w, sx + 4, bar_cy - 2, sx + 5, bar_cy + 3, (220, 220, 220))
                _fill_rect(rgb, w, sx + 3, bar_cy - 3, sx + 4, bar_cy - 2, (220, 220, 220))
                _fill_rect(rgb, w, sx + 3, bar_cy + 3, sx + 4, bar_cy + 4, (220, 220, 220))
                if muted_icon:
                    for d_px in range(-5, 6):
                        px = sx + d_px
                        py = bar_cy + d_px
                        _fill_rect(rgb, w, px, py, px + 2, py + 1, (245, 245, 245))
            return rgb

        ambient_klog = (
            "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU category=AVAudioSessionCategoryAmbient "
            "mode=AVAudioSessionModeDefault route_policy=0->0 ok=1\n"
        )
        playback_klog = (
            ambient_klog
            + "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU category=AVAudioSessionCategoryPlayback "
            "mode=AVAudioSessionModeDefault route_policy=1->0 ok=1\n"
        )

        with tempfile.TemporaryDirectory(prefix="zizhan-gate-p98h-hover-") as td:
            d = Path(td)
            p_muted = d / "02-safari-04-play-t3.png"
            p_hidden_hover = d / "02-safari-08-unmuted.png"
            p_unmuted = d / "02-safari-08b-unmuted-click2.png"
            _write_rgb_png(p_muted, w, h, _make_safari_frame(bar_visible=True, muted_icon=True))
            # Simulate Phase 98G 02-safari-08-unmuted.png: bottom bar auto-hides while vertical
            # volume=0 hover popup stays above the speaker icon (`speaker_state == 'bar_hidden'`).
            hidden_rgb = _make_safari_frame(bar_visible=False)
            _fill_rect(hidden_rgb, w, 242, 232, 260, 270, (36, 36, 40))
            _write_rgb_png(p_hidden_hover, w, h, hidden_rgb)
            _write_rgb_png(p_unmuted, w, h, _make_safari_frame(bar_visible=True, muted_icon=False))

            det_m = self.mod.detect_safari_muted_speaker_icon(p_muted)
            det_h = self.mod.detect_safari_muted_speaker_icon(p_hidden_hover)
            self.assertEqual(det_m["speaker_state"], "muted")
            self.assertEqual(det_h["speaker_state"], "bar_hidden")
            spk_xy = tuple(det_m["tap_xy"])
            slider_xy = (spk_xy[0], max(1, spk_xy[1] - 80))

            # 1) 1st speaker tap -> bar_hidden + Ambient -> chains 2nd speaker tap -> unmuted
            taps_1: list[tuple[int, int]] = []
            caps_1 = [p_hidden_hover, p_unmuted]
            sleeps_1: list[float] = []
            res_1 = self.mod.ensure_safari_unmuted(
                recent_frames=[p_muted],
                all_frames=[p_muted],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_1.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_1.append(xy),
                sleep_fn=lambda s: sleeps_1.append(s),
            )
            self.assertTrue(res_1["detected"] and res_1["tapped"], res_1)
            self.assertEqual(res_1["method"], "speaker_icon_muted")
            self.assertEqual(res_1["first_tap_speaker_state"], "bar_hidden")
            self.assertEqual(res_1["hover_trigger_state"], "bar_hidden")
            self.assertTrue(res_1["hover_second_tap"])
            self.assertNotIn("slider_tap_xy", res_1)
            self.assertEqual(res_1["post_speaker_state"], "unmuted")
            self.assertEqual(res_1["unmute_action"], "speaker_icon_muted->speaker_hover_click2")
            self.assertEqual(taps_1, [spk_xy, spk_xy])
            self.assertIn(4.0, sleeps_1)

            # 2) 1st tap -> bar_hidden + Ambient, 2nd tap -> STILL bar_hidden + Ambient -> chains volume slider tap
            taps_2: list[tuple[int, int]] = []
            caps_2 = [p_hidden_hover, p_hidden_hover, p_unmuted]
            res_2 = self.mod.ensure_safari_unmuted(
                recent_frames=[p_muted],
                all_frames=[p_muted],
                klog_slice_fn=lambda: ambient_klog,
                capture_fn=lambda nm: (caps_2.pop(0), self.mod.analyze_png(p_unmuted)),
                tap_fn=lambda xy: taps_2.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertTrue(res_2["hover_second_tap"])
            self.assertEqual(res_2["hover_trigger_state"], "bar_hidden")
            self.assertEqual(res_2["slider_tap_xy"], list(slider_xy))
            self.assertEqual(res_2["extra_taps"], [list(spk_xy), list(slider_xy)])
            self.assertEqual(res_2["unmute_action"], "speaker_icon_muted->speaker_hover_slider")
            self.assertEqual(taps_2, [spk_xy, spk_xy, slider_xy])

            # 3) Anti-re-mute guard: 1st tap -> bar_hidden AND WebKit.GPU ALREADY in Playback -> MUST skip 2nd tap
            taps_3: list[tuple[int, int]] = []
            caps_3 = [p_hidden_hover]
            res_3 = self.mod.ensure_safari_unmuted(
                recent_frames=[p_muted],
                all_frames=[p_muted],
                klog_slice_fn=lambda: playback_klog,
                capture_fn=lambda nm: (caps_3.pop(0), self.mod.analyze_png(p_hidden_hover)),
                tap_fn=lambda xy: taps_3.append(xy),
                sleep_fn=lambda _s: None,
            )
            self.assertFalse(res_3["hover_second_tap"], res_3)
            self.assertTrue(res_3.get("hover_skipped_already_playback"), res_3)
            self.assertEqual(res_3["first_tap_speaker_state"], "bar_hidden")
            self.assertEqual(res_3["unmute_action"], "speaker_icon_muted->speaker_tap")
            self.assertEqual(taps_3, [spk_xy])

    def test_phase98h_motion_cyclic_old_frame_and_stale_prior_guard(self) -> None:
        """Phase 98H: evaluate_motion_sequence rejects cyclic swapchain loops & cross-stage stale hashes."""
        with tempfile.TemporaryDirectory(prefix="zizhan-gate-p98h-motion-") as td:
            d = Path(td)
            w, h = 120, 100
            roi = (0.10, 0.20, 0.90, 0.80)

            def _make_frame(name: str, seed: int) -> Path:
                p = d / name
                rgb = bytearray(w * h * 3)
                for y in range(h):
                    for x in range(w):
                        off = (y * w + x) * 3
                        rgb[off] = (x * 3 + seed * 47) & 0xFF
                        rgb[off + 1] = (y * 5 + seed * 71) & 0xFF
                        rgb[off + 2] = ((x + y) * 2 + seed * 97) & 0xFF
                _write_rgb_png(p, w, h, rgb)
                return p

            fa = _make_frame("frame_a.png", 1)
            fb = _make_frame("frame_b.png", 2)
            fc = _make_frame("frame_c.png", 3)
            fp_unrelated = _make_frame("prior_other.png", 9)

            # 1) Exact Phase 98G 2-buffer swapchain oscillation A -> B -> A MUST FAIL (even with high pixel diff)
            m_aba = self.mod.evaluate_motion_sequence([fa, fb, fa], roi_norm=roi, min_moving_pairs=2)
            self.assertFalse(m_aba["ok"], m_aba)
            self.assertEqual(m_aba["max_consecutive_moving_pairs"], 2)
            self.assertEqual(m_aba["unique_active_frames"], 2)
            self.assertTrue(m_aba["cyclic_frame_repeat"])
            self.assertEqual(m_aba["rejection_reason"], "cyclic_frame_repeat")
            self.assertEqual(len(m_aba["cyclic_hashes"]), 1)

            # 2) 3-buffer swapchain loop A -> B -> C -> A MUST FAIL
            m_abca = self.mod.evaluate_motion_sequence([fa, fb, fc, fa], roi_norm=roi, min_moving_pairs=2)
            self.assertFalse(m_abca["ok"], m_abca)
            self.assertTrue(m_abca["cyclic_frame_repeat"])
            self.assertEqual(m_abca["rejection_reason"], "cyclic_frame_repeat")

            # 3) Cross-stage / pre-player stale hash: A -> B -> C where A appeared in prior_frame_hashes MUST FAIL
            ha_full = self.mod._file_sha256_full(fa)
            m_stale_full = self.mod.evaluate_motion_sequence(
                [fa, fb, fc], roi_norm=roi, min_moving_pairs=2, prior_frame_hashes={ha_full}
            )
            self.assertFalse(m_stale_full["ok"], m_stale_full)
            self.assertTrue(m_stale_full["stale_prior_frame_detected"])
            self.assertEqual(m_stale_full["rejection_reason"], "stale_prior_frame")
            self.assertEqual(m_stale_full["stale_prior_frames"][0]["frame"], "frame_a.png")

            # Also accepts 16-hex prefix hashes from analyze_png()["sha256"]
            m_stale_p16 = self.mod.evaluate_motion_sequence(
                [fa, fb, fc], roi_norm=roi, min_moving_pairs=2, prior_frame_hashes={ha_full[:16]}
            )
            self.assertFalse(m_stale_p16["ok"], m_stale_p16)
            self.assertTrue(m_stale_p16["stale_prior_frame_detected"])

            # 4) sample_motion_with_tail_extension stops immediately without extra shots on cyclic/stale loop
            seq_cyc = [fa, fb, fa, fc]
            captured: list[int] = []
            _, m_ext_cyc = self.mod.sample_motion_with_tail_extension(
                capture_fn=lambda i: (captured.append(i), seq_cyc[i - 1])[1],
                sleep_fn=lambda _s: None,
                roi_norm=roi,
                initial_frames=3,
                max_extra_frames=1,
                min_moving_pairs=2,
            )
            self.assertFalse(m_ext_cyc["ok"], m_ext_cyc)
            self.assertEqual(m_ext_cyc["extra_frames_captured"], 0)
            self.assertEqual(captured, [1, 2, 3])

            # 5) Healthy distinct frames A -> B -> C with unrelated prior hash PASSES
            hp_other = self.mod._file_sha256_full(fp_unrelated)
            m_ok = self.mod.evaluate_motion_sequence(
                [fa, fb, fc], roi_norm=roi, min_moving_pairs=2, prior_frame_hashes={hp_other}
            )
            self.assertTrue(m_ok["ok"], m_ok)
            self.assertEqual(m_ok["unique_active_frames"], 3)
            self.assertFalse(m_ok["cyclic_frame_repeat"])
            self.assertFalse(m_ok["stale_prior_frame_detected"])
            self.assertIsNone(m_ok["rejection_reason"])

            # 6) Healthy static intro + tail extension [A, A, B, C] (adjacent duplicate, NOT cyclic) PASSES
            m_intro = self.mod.evaluate_motion_sequence(
                [fa, fa, fb, fc], roi_norm=roi, min_moving_pairs=2, prior_frame_hashes={hp_other}
            )
            self.assertTrue(m_intro["ok"], m_intro)
            self.assertEqual(m_intro["unique_active_frames"], 3)
            self.assertFalse(m_intro["cyclic_frame_repeat"])
            self.assertFalse(m_intro["stale_prior_frame_detected"])

            # 7) evaluate_delivery_gate_verdict surfaces cyclic/stale rejection_reason in failure reasons
            verdict = self.mod.evaluate_delivery_gate_verdict(
                apps_18_report={"total": 18, "nonblack_ok": 18, "missing_spawns": [], "transition_failed": []},
                safari_av={
                    "motion": m_stale_full,
                    "stage_klog": {"webkit_media_hits": 1, "audio_pcm": {"ok": True, "nonzero_sessions": 1}},
                },
                bilibili_av={
                    "motion": m_aba,
                    "upright_aspect_ok": True,
                    "stage_klog": {"bili_audio_active_hits": 1, "audio_pcm": {"stereo_ok": True, "stereo_sessions": 1}},
                },
                camera_photos={
                    "viewfinder_ok": True,
                    "thumb_updated": True,
                    "photos_opened": True,
                    "opened_via": "camera_thumb",
                    "photos_ok": True,
                    "stage_klog": {"photo_exif_count": 1, "cam_stream_ok": True},
                },
                outer_sleep={"outer_ok": True, "sleep_wake_ok": True},
                klog_invariants={
                    "audio_pcm": {"ok": True, "stereo_ok": True, "nonzero_sessions": 2, "stereo_sessions": 2},
                    "audio_hal": {"ok": True},
                    "gpu_bo": {"ok": True},
                    "wifi_dhcp": {"ok": True},
                    "bt_ibs": {"ok": True},
                    "silent_invariants": {"ok": True},
                },
                health_rc=0,
                health_text="",
                doctor_rc=0,
                doctor_report={"verdict": "PASS", "failed_redlines": []},
                crash_triage_rc=0,
                crash_triage_report={"crash_count": 0, "blocking_crash_count": 0},
            )
            self.assertEqual(verdict["verdict"], "FAIL")
            self.assertTrue(
                any("safari_video_no_motion" in r and "reason=stale_prior_frame" in r for r in verdict["reasons"]),
                verdict["reasons"],
            )
            self.assertTrue(
                any("bilibili_video_no_motion" in r and "reason=cyclic_frame_repeat" in r for r in verdict["reasons"]),
                verdict["reasons"],
            )

    def test_phase101a_gate7_boot_orient_wori4_requirement(self) -> None:
        self.assertEqual(self.mod.WORI4_ACCEL_OVERRIDE, (0, 4145, 8888))
        st = self.mod.parse_last_orient_status(
            "Zizhan scene18: orient-status locked=0 lock_ori=0 active_ori=4 cc_state=0 fold_flag=0 home_ori=4 sb_ori=4 cc_ori=4"
        )
        self.assertEqual(st["active_ori"], 4)
        self.assertEqual(st["home_ori"], 4)
        self.assertEqual(st["sb_ori"], 4)

        base_kw = dict(
            apps_18_report={"total": 18, "nonblack_ok": 18, "missing_spawns": [], "transition_failed": []},
            safari_av={"motion": {"ok": True, "moving_pairs": 2}, "stage_klog": {"webkit_media_hits": 1, "audio_pcm": {"ok": True, "nonzero_sessions": 1}}},
            bilibili_av={"motion": {"ok": True, "moving_pairs": 2}, "upright_aspect_ok": True, "stage_klog": {"bili_audio_active_hits": 1, "audio_pcm": {"stereo_ok": True, "stereo_sessions": 1}}},
            camera_photos={"viewfinder_ok": True, "thumb_updated": True, "photos_opened": True, "opened_via": "camera_thumb", "stage_klog": {"photo_exif_count": 1, "open_pass_count": 1}},
            outer_sleep={"outer_ok": True, "sleep_wake_ok": True},
            klog_invariants={
                "audio_pcm": {"ok": True, "stereo_ok": True, "nonzero_sessions": 2, "stereo_sessions": 2},
                "audio_hal": {"ok": True},
                "gpu_bo_pool": {"ok": True, "pool_mib": 1536, "fell_back_max": 0},
                "wifi_dhcp": {"ok": True},
                "bt_ibs": {"ok": True},
                "silence_invariant": {"ok": True},
                "obs01_sleep": {"ok": True},
            },
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_rc=0,
            doctor_report={"overall_verdict": "PASS", "redlines": {}},
            crash_triage_rc=0,
            crash_triage_report={"crash_count": 0, "blocking_crash_count": 0},
        )
        v_ok = self.mod.evaluate_delivery_gate_verdict(
            **base_kw,
            boot_orient_status={"locked": 0, "active_ori": 4, "home_ori": 4, "sb_ori": 4},
        )
        self.assertEqual(v_ok["verdict"], "PASS", v_ok)

        v_sideways = self.mod.evaluate_delivery_gate_verdict(
            **base_kw,
            boot_orient_status={"locked": 0, "active_ori": 1, "home_ori": 4, "sb_ori": 1},
        )
        self.assertEqual(v_sideways["verdict"], "FAIL")
        self.assertTrue(any("boot_orient_not_upright_wori4" in r for r in v_sideways["reasons"]), v_sideways["reasons"])
        self.assertTrue(any("boot_orient_window_mismatch:sb_ori=1" in r for r in v_sideways["reasons"]), v_sideways["reasons"])

    def test_phase101f_bilibili_sideways_90deg_blocked(self) -> None:
        """Gate #7 anti-false-green: 1080x958 frame with left/right vertical Home Bar must fail upright_aspect_ok."""
        w, h = 270, 240  # Exact 1.125 aspect ratio matching 1080x958 inner panel

        def _make_homebar_png(path: Path, edge: str) -> None:
            buf = bytearray([245, 245, 245] * (w * h))
            # Add colorful feed card interior so analyze_png() marks frame non-black & ok
            for y in range(40, 190):
                for x in range(40, 230):
                    off = (y * w + x) * 3
                    buf[off : off + 3] = bytes([(x * 3) % 220 + 20, (y * 2) % 200 + 30, 140])
            if edge == "bottom":
                for y in range(h - 7, h - 4):
                    for x in range(int(0.39 * w), int(0.61 * w)):
                        off = (y * w + x) * 3
                        buf[off : off + 3] = b"\x00\x00\x00"
            elif edge == "left":
                for y in range(int(0.30 * h), int(0.70 * h)):
                    for x in range(3, 6):
                        off = (y * w + x) * 3
                        buf[off : off + 3] = b"\x00\x00\x00"
            elif edge == "right":
                for y in range(int(0.30 * h), int(0.70 * h)):
                    for x in range(w - 6, w - 3):
                        off = (y * w + x) * 3
                        buf[off : off + 3] = b"\x00\x00\x00"
            _write_rgb_png(path, w, h, bytes(buf))

        with tempfile.TemporaryDirectory() as td:
            p_upright = Path(td) / "bili-upright.png"
            p_left = Path(td) / "bili-sideways-ori3.png"
            p_right = Path(td) / "bili-sideways-ori4.png"
            _make_homebar_png(p_upright, "bottom")
            _make_homebar_png(p_left, "left")
            _make_homebar_png(p_right, "right")

            info_up = self.mod.analyze_png(p_upright)
            chk_up = self.mod.evaluate_bilibili_upright_orientation(info_up, p_upright, [p_upright], expected_ori=1)
            self.assertTrue(chk_up["upright_aspect_ok"], chk_up)
            self.assertFalse(chk_up["sideways_detected"], chk_up)
            self.assertEqual(chk_up["feed"]["edge"], "bottom")

            # Exact wave-c-v66-cam failure mode: physical aspect is 1.125 (passes old check!),
            # but vertical Home Bar on left edge proves 90-deg sideways ori=3 rotation.
            info_left = self.mod.analyze_png(p_left)
            self.assertTrue(1.00 <= info_left["aspect_ratio"] <= 1.25)
            chk_left = self.mod.evaluate_bilibili_upright_orientation(info_left, p_left, [p_left], expected_ori=1)
            self.assertFalse(chk_left["upright_aspect_ok"], chk_left)
            self.assertTrue(chk_left["sideways_detected"], chk_left)
            self.assertEqual(chk_left["feed"]["edge"], "left")

            info_right = self.mod.analyze_png(p_right)
            chk_right = self.mod.evaluate_bilibili_upright_orientation(info_right, p_right, [p_right], expected_ori=1)
            self.assertFalse(chk_right["upright_aspect_ok"], chk_right)
            self.assertTrue(chk_right["sideways_detected"], chk_right)
            self.assertEqual(chk_right["feed"]["edge"], "right")

            # Also verify verdict blocks when sideways_detected=True even if motion/audio passed
            verdict = self.mod.evaluate_delivery_gate_verdict(
                apps_18_report={"total": 18, "nonblack_ok": 18, "missing_spawns": [], "transition_failed": []},
                safari_av={"motion": {"ok": True, "moving_pairs": 2}, "stage_klog": {"webkit_media_hits": 1, "audio_pcm": {"ok": True, "nonzero_sessions": 1}}},
                bilibili_av={
                    "motion": {"ok": True, "moving_pairs": 2},
                    "upright_aspect_ok": chk_left["upright_aspect_ok"],
                    "orientation_check": chk_left,
                    "stage_klog": {"bili_audio_active_hits": 1, "audio_pcm": {"stereo_ok": True, "stereo_sessions": 1}},
                },
                camera_photos={"viewfinder_ok": True, "thumb_updated": True, "photos_opened": True, "opened_via": "camera_thumb", "stage_klog": {"photo_exif_count": 1, "open_pass_count": 1}},
                outer_sleep={"outer_ok": True, "sleep_wake_ok": True},
                klog_invariants={
                    "audio_pcm": {"ok": True, "stereo_ok": True, "nonzero_sessions": 2, "stereo_sessions": 2},
                    "audio_hal": {"ok": True},
                    "gpu_bo_pool": {"ok": True, "pool_mib": 1536, "fell_back_max": 0},
                    "wifi_dhcp": {"ok": True},
                    "bt_ibs": {"ok": True},
                    "silence_invariant": {"ok": True},
                    "obs01_sleep": {"ok": True},
                },
                health_rc=0,
                health_text="Verdict: PASS  Crashes: 0",
                doctor_rc=0,
                doctor_report={"overall_verdict": "PASS", "redlines": {}},
                crash_triage_rc=0,
                crash_triage_report={"crash_count": 0, "blocking_crash_count": 0},
                boot_orient_status={"locked": 0, "active_ori": 4, "home_ori": 4, "sb_ori": 4},
            )
            self.assertEqual(verdict["verdict"], "FAIL")
            self.assertTrue(any("bilibili_sideways_90deg" in r for r in verdict["reasons"]), verdict["reasons"])
            self.assertIn("bilibili_aspect_ratio_invalid", verdict["reasons"])


    # ---- Host Task #43: Home Bar orientation detector + cold-launch poll boundaries -----------------------

    @staticmethod
    def _homebar_buf(w: int, h: int, *, bg: int = 245, pill: int = 0, edges: tuple[str, ...] = ()) -> bytearray:
        buf = bytearray([bg, bg, bg] * (w * h))
        for edge in edges:
            if edge == "bottom":
                _fill_rect(buf, w, int(0.39 * w), h - 7, int(0.61 * w), h - 4, (pill, pill, pill))
            elif edge == "top":
                _fill_rect(buf, w, int(0.39 * w), 4, int(0.61 * w), 7, (pill, pill, pill))
            elif edge == "left":
                _fill_rect(buf, w, 3, int(0.30 * h), 6, int(0.70 * h), (pill, pill, pill))
            elif edge == "right":
                _fill_rect(buf, w, w - 6, int(0.30 * h), w - 3, int(0.70 * h), (pill, pill, pill))
            else:
                raise AssertionError(edge)
        return buf

    def test_phase43_home_bar_detector_four_edges_and_sideways_matrix(self) -> None:
        w, h = 270, 240
        edge_of = {1: "bottom", 2: "top", 3: "left", 4: "right"}
        perp = {"bottom": ("left", "right"), "top": ("left", "right"), "left": ("top", "bottom"), "right": ("top", "bottom")}
        opposite = {"bottom": "top", "top": "bottom", "left": "right", "right": "left"}
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for ori, want in edge_of.items():
                # pill exactly on the expected edge: upright, never sideways
                p = d / f"ori{ori}-ok.png"
                _write_rgb_png(p, w, h, self._homebar_buf(w, h, edges=(want,)))
                r = self.mod.detect_home_bar_orientation(p, expected_ori=ori)
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["edge"], want, (ori, r))
                self.assertTrue(r["upright_ok"] and not r["sideways_detected"], (ori, r))
                self.assertGreaterEqual(r["scores"][want], 60.0)
                # pill on either perpendicular edge: 90-degree sideways, must be blocked
                for bad in perp[want]:
                    pb = d / f"ori{ori}-{bad}.png"
                    _write_rgb_png(pb, w, h, self._homebar_buf(w, h, edges=(bad,)))
                    rb = self.mod.detect_home_bar_orientation(pb, expected_ori=ori)
                    self.assertEqual(rb["edge"], bad, (ori, bad, rb))
                    self.assertTrue(rb["sideways_detected"] and not rb["upright_ok"], (ori, bad, rb))
                # pill on the opposite edge: 180-degree flipped, not "sideways" but still not upright
                po = d / f"ori{ori}-opposite.png"
                _write_rgb_png(po, w, h, self._homebar_buf(w, h, edges=(opposite[want],)))
                ro = self.mod.detect_home_bar_orientation(po, expected_ori=ori)
                self.assertEqual(ro["edge"], opposite[want], (ori, ro))
                self.assertFalse(ro["sideways_detected"])
                self.assertFalse(ro["upright_ok"], (ori, ro))
            # dark pill on a dark app still carries enough contrast only above the 60 threshold
            p_hi = d / "contrast-65.png"
            _write_rgb_png(p_hi, w, h, self._homebar_buf(w, h, bg=65, edges=("left",)))
            self.assertEqual(self.mod.detect_home_bar_orientation(p_hi, expected_ori=1)["edge"], "left")
            p_lo = d / "contrast-55.png"
            _write_rgb_png(p_lo, w, h, self._homebar_buf(w, h, bg=55, edges=("left",)))
            r_lo = self.mod.detect_home_bar_orientation(p_lo, expected_ori=1)
            self.assertEqual(r_lo["edge"], "none")
            self.assertFalse(r_lo["sideways_detected"])
            # an unknown expected orientation falls back to the bottom edge instead of raising
            for odd in (0, 9, -1):
                self.assertEqual(self.mod.detect_home_bar_orientation(d / "ori1-ok.png", expected_ori=odd)["expected_edge"], "bottom")

    def test_phase43_home_bar_detector_does_not_false_positive(self) -> None:
        import random

        w, h = 270, 240
        rng = random.Random(4301)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)

            def _check(name: str, buf: bytearray) -> dict:
                p = d / name
                _write_rgb_png(p, w, h, buf)
                r = self.mod.detect_home_bar_orientation(p, expected_ori=1)
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["edge"], "none", (name, r))
                self.assertFalse(r["sideways_detected"], (name, r))
                self.assertTrue(r["upright_ok"], (name, r))
                return r

            # all black / all white frames: no pill anywhere
            _check("black.png", bytearray(w * h * 3))
            _check("white.png", bytearray([255]) * (w * h * 3))
            # full-length bright strips along every edge (a bright bezel / toolbar): same colour in the centre and
            # the wings, so zero pill contrast
            strips = bytearray([30, 30, 30] * (w * h))
            _fill_rect(strips, w, 0, 0, 12, h, (250, 250, 250))
            _fill_rect(strips, w, w - 12, 0, w, h, (250, 250, 250))
            _fill_rect(strips, w, 0, 0, w, 12, (250, 250, 250))
            _fill_rect(strips, w, 0, h - 12, w, h, (250, 250, 250))
            _check("bright-strips.png", strips)
            # uniform random noise over the whole frame
            _check("noise.png", bytearray(rng.randrange(256) for _ in range(w * h * 3)))
            # bright noisy band along every edge over a gray interior (video grain / checkerboard edges)
            noisy = bytearray([128, 128, 128] * (w * h))
            for y in range(h):
                for x in range(w):
                    if x < 18 or x >= w - 18 or y < 18 or y >= h - 18:
                        v = 150 + rng.randrange(106)
                        o = (y * w + x) * 3
                        noisy[o : o + 3] = bytes((v, v, v))
            _check("noisy-bright-edges.png", noisy)

    def test_phase43_home_bar_detector_bad_inputs_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            tiny = d / "tiny.png"
            _write_rgb_png(tiny, 99, 99, bytearray([200, 200, 200] * (99 * 99)))
            r = self.mod.detect_home_bar_orientation(tiny, expected_ori=1)
            self.assertFalse(r["ok"])
            self.assertTrue(r["error"].startswith("too_small"), r)
            self.assertFalse(r["upright_ok"] or r["sideways_detected"])
            junk = d / "junk.png"
            junk.write_bytes(b"not a png at all")
            rj = self.mod.detect_home_bar_orientation(junk, expected_ori=1)
            self.assertFalse(rj["ok"])
            self.assertTrue(rj["error"].startswith("decode_error"), rj)
            self.assertFalse(rj["upright_ok"])
            rm = self.mod.detect_home_bar_orientation(d / "missing.png", expected_ori=1)
            self.assertFalse(rm["ok"])
            self.assertFalse(rm["upright_ok"])

    def test_phase43_cold_poll_boundaries(self) -> None:
        self.assertEqual(self.mod.COLD_POLL_MAX_S, {"wechat": 24.0, "notes": 15.0})
        black = {"ok": False}
        ready = {"ok": True}

        def _run(slug: str, ready_at: int | None, **kw):
            calls: list[str] = []
            sleeps: list[float] = []

            def cap(name: str):
                calls.append(name)
                return Path(name), dict(ready if ready_at is not None and len(calls) >= ready_at else black)

            out = self.mod.wait_for_app_ready(idx=3, slug=slug, capture_fn=cap, sleep_fn=lambda s: sleeps.append(float(s)), **kw)
            return out, calls, sleeps

        # ready on the first frame: no polling at all
        (_, info, elapsed, polls), calls, sleeps = _run("notes", 1, initial_dwell_s=2.5)
        self.assertTrue(info["ok"])
        self.assertEqual((polls, elapsed, len(calls), sleeps), (0, 2.5, 1, [2.5]))
        # ready on the very last poll still inside the cap: 2.5 + 5 * 2.5 == 15.0 s
        (_, info, elapsed, polls), calls, sleeps = _run("notes", 6, initial_dwell_s=2.5)
        self.assertTrue(info["ok"])
        self.assertEqual((polls, elapsed), (5, 15.0))
        self.assertAlmostEqual(sum(sleeps), 15.0, places=6)
        self.assertEqual(calls[-1], "01-app-03-notes-poll5.png")
        # one frame later is past the cap: stays black, never waits beyond 15.0 s
        (_, info, elapsed, polls), calls, sleeps = _run("notes", 7, initial_dwell_s=2.5)
        self.assertFalse(info["ok"])
        self.assertEqual((polls, elapsed, len(calls)), (5, 15.0, 6))
        self.assertLessEqual(sum(sleeps), 15.0 + 1e-6)
        # a step that does not divide the window is truncated so the cap is never exceeded
        (_, info, elapsed, polls), calls, sleeps = _run("notes", None, initial_dwell_s=2.5, poll_step_s=4.0)
        self.assertEqual(elapsed, 15.0)
        self.assertEqual(sleeps, [2.5, 4.0, 4.0, 4.0, 0.5])
        # WeChat keeps its own 24 s window; an app outside the table gets exactly one retry
        (_, info, elapsed, polls), calls, sleeps = _run("wechat", None, initial_dwell_s=6.5)
        self.assertEqual(elapsed, 24.0)
        self.assertLessEqual(sum(sleeps), 24.0 + 1e-6)
        (_, info, elapsed, polls), calls, sleeps = _run("safari", None, initial_dwell_s=2.5)
        self.assertEqual((polls, elapsed, len(calls)), (1, 5.0, 2))
        self.assertEqual(calls[-1], "01-app-03-safari-retry.png")
        # an initial dwell already past the cap degrades to the single retry, not an unbounded loop
        (_, info, elapsed, polls), calls, sleeps = _run("notes", None, initial_dwell_s=16.0)
        self.assertEqual((polls, elapsed, len(calls)), (1, 18.5, 2))
        # an explicit max_poll_s=0 disables the table for that call
        (_, info, elapsed, polls), calls, sleeps = _run("wechat", None, initial_dwell_s=6.5, max_poll_s=0.0)
        self.assertEqual((polls, len(calls)), (1, 2))


    def test_phase46_is_bili_feed_ready_never_indexes_past_a_small_image(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for w, h in ((1, 1), (2, 3), (3, 3), (4, 2), (5, 7), (8, 8), (64, 4)):
                p = d / f"tiny-{w}x{h}.png"
                _write_rgb_png(p, w, h, bytearray([200, 40, 90] * (w * h)))
                r = self.mod.is_bili_feed_ready(p)
                self.assertIn("ready", r, (w, h))
                self.assertIsInstance(r["ready"], bool, (w, h))
            r1 = self.mod.is_bili_feed_ready(d / "tiny-1x1.png")
            self.assertFalse(r1["ready"])
            self.assertTrue(r1["error"].startswith("roi_outside_image"), r1)
            # unchanged behaviour on a normal frame: a colourful feed card area is ready, a flat splash is not
            w, h = 270, 240
            colourful = bytearray([245, 245, 245] * (w * h))
            for y in range(h):
                for x in range(w):
                    off = (y * w + x) * 3
                    colourful[off : off + 3] = bytes(((x * 19) % 256, (y * 5) % 256, (x * y) % 256))
            p_c = d / "colourful.png"
            _write_rgb_png(p_c, w, h, colourful)
            self.assertTrue(self.mod.is_bili_feed_ready(p_c)["ready"])
            p_f = d / "flat.png"
            _write_rgb_png(p_f, w, h, bytearray([30, 30, 30] * (w * h)))
            self.assertFalse(self.mod.is_bili_feed_ready(p_f)["ready"])

    def test_esp_boot_zero_cooldown_preflight_thermal_guard_and_zero_abl_return(self) -> None:
        import os
        from unittest import mock

        self.assertIn("esp-boot.py", self.mod.REQUIRED_SIBLING_TOOLS)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img_dir = root / "unattended-v71-cam-silent"
            img_dir.mkdir(parents=True, exist_ok=True)
            img = img_dir / "pong-xnu-initial.img"
            img.write_bytes(b"fake-cam-img")
            (img_dir / "unixnu.toml").write_text(
                'args = "cpus=8 pong_autoreset=420 zizhan_cam_ife0=1 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1"\n',
                encoding="utf-8",
            )

            with mock.patch.dict(os.environ, {"ZIZHAN_BOOT_VIA": "esp-boot"}, clear=False):
                self.assertEqual(self.mod._resolve_boot_via_default(), "esp-boot")
                ns = self.mod.build_parser(root).parse_args([])
                self.assertEqual(ns.boot_via, "esp-boot")

            pf_cmds: list[list[str]] = []

            def fake_pf(cmd, *, env=None, timeout=120.0):
                pf_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout='{"status":"PASS"}\n', stderr="")

            pf = self.mod.run_dry_run_preflight(
                image=img,
                stock_boot=root / "nonexistent-stock.img",
                src_root=root,
                env={"PATH": "/usr/bin:/bin"},
                check_handoff=False,
                allow_cam_ife0=True,
                allow_outer_o2=True,
                boot_via="esp-boot",
                run_cmd_fn=fake_pf,
            )
            self.assertTrue(pf["ok"], pf)
            self.assertEqual(pf["status"], "DRY_RUN OK")
            self.assertEqual(pf["boot_via"], "esp-boot")
            self.assertEqual(pf["return_via"], "reboot-android")
            self.assertTrue(pf["zero_abl_fastboot"])
            self.assertTrue(pf["zero_abl_return"])
            self.assertTrue(pf["checks"]["stock_boot"]["skipped_for_zero_abl_return"])
            self.assertTrue(pf["checks"]["esp_boot_preflight"]["ok"])
            self.assertTrue(any("daily-use-regression.py" in str(c) and "--boot-via" in c and "--allow-outer-o2" in c for c in pf_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "preflight" in c and "--allow-outer-o2" in c for c in pf_cmds))

            # Thermal gate still blocks under esp-boot
            hot_cmds: list[list[str]] = []

            def fake_hot(cmd, *, env=None, timeout=120.0):
                hot_cmds.append(list(cmd))
                if any("lan-rescue.py" in str(x) for x in cmd):
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": {"uptime_s": 45, "batt_temp_dc": 390}}), stderr=""
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout='{"status":"PASS"}\n', stderr="")

            rc_hot = self.mod.main(
                [
                    "--boot-via", "esp-boot",
                    "--image", str(img),
                    "--out", str(root / "dg-hot"),
                    "--stock-boot", str(root / "nonexistent-stock.img"),
                    "--skip-handoff-check",
                ],
                run_cmd_fn=fake_hot,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc_hot, 1)
            self.assertFalse(any("esp-boot.py" in str(c) and "boot" in c for c in hot_cmds))
            hot_sum = json.loads((root / "dg-hot/summary.json").read_text(encoding="utf-8"))
            self.assertIn("thermal gate failed", hot_sum["error"])

            # Cool phone with low uptime (45s < 2460s): skips cooldown, boots via esp-boot, saves klog/health before zero-ABL return
            live_cmds: list[list[str]] = []
            out_live = root / "dg-live"

            def fake_live(cmd, *, env=None, timeout=120.0):
                live_cmds.append(list(cmd))
                joined = " ".join(str(x) for x in cmd)
                if "lan-rescue.py" in joined and "status" in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": {"uptime_s": 45, "batt_temp_dc": 305}}), stderr=""
                    )
                if "esp-boot.py" in joined and " boot " in f" {joined} ":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": "PASS", "debugd_host": "192.0.2.88"}), stderr=""
                    )
                if "zctl.py" in joined and "log" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="Darwin Kernel Version 24.6.0\n", stderr="")
                if "zctl.py" in joined and "health" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="Verdict: PASS  Crashes: 0\n", stderr="")
                if "esp-boot.py" in joined and "return-android" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "PASS"}), stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout='{"status":"PASS"}\n', stderr="")

            with mock.patch.object(
                self.mod._load_sibling_module("zctl.py"),
                "load_token",
                side_effect=RuntimeError("simulated post-boot stop"),
            ):
                rc_live = self.mod.main(
                    [
                        "--boot-via", "esp-boot",
                        "--image", str(img),
                        "--out", str(out_live),
                        "--stock-boot", str(root / "nonexistent-stock.img"),
                        "--skip-handoff-check",
                    ],
                    run_cmd_fn=fake_live,
                    sleep_fn=lambda _s: None,
                )
            self.assertEqual(rc_live, 1)
            self.assertFalse(any("usbkick" in " ".join(map(str, c)) or "usb-attach" in " ".join(map(str, c)) or "fastboot" in " ".join(map(str, c)) for c in live_cmds))
            self.assertFalse(any("lan-rescue.py" in " ".join(map(str, c)) and "reboot" in c for c in live_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "boot" in c and str(out_live / "esp-boot") in c for c in live_cmds))
            self.assertTrue(any("zctl.py" in str(c) and "log" in c for c in live_cmds))
            self.assertTrue(any("zctl.py" in str(c) and "health" in c for c in live_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "return-android" in c and str(out_live / "esp-return") in c for c in live_cmds))
            self.assertTrue((out_live / "klog-delivery-gate.txt").is_file())
            self.assertTrue((out_live / "health-pre-return.txt").is_file())
            live_sum = json.loads((out_live / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(live_sum["cooldown_skipped_for_esp_boot"])
            self.assertEqual(live_sum["boot_via"], "esp-boot")
            self.assertEqual(live_sum["return_via"], "reboot-android")
            self.assertTrue(live_sum["android_return"]["zero_abl_return"])

    def test_no_undefined_lexical_symbols_in_delivery_gate(self) -> None:
        """Guard against late-stage NameError (such as post-sleep-wake _discover vs active_discover)."""
        import builtins
        import symtable

        src = MOD_PATH.read_text(encoding="utf-8")
        st = symtable.symtable(src, str(MOD_PATH), "exec")
        allowed = set(dir(builtins)) | {
            "__file__",
            "__name__",
            "__doc__",
            "__package__",
            "__class__",
            "__classdict__",
            "__conditional_annotations__",
        }
        missing: list[tuple[str, int, str]] = []

        def walk(tbl, enclosing: set[str]) -> None:
            local_defs = {
                s.get_name()
                for s in tbl.get_symbols()
                if s.is_assigned() or s.is_imported() or s.is_parameter() or s.is_namespace()
            }
            visible = enclosing | local_defs
            for s in tbl.get_symbols():
                name = s.get_name()
                if s.is_referenced() and not (
                    s.is_assigned() or s.is_imported() or s.is_parameter() or s.is_namespace()
                ):
                    if name not in visible and name not in allowed:
                        missing.append((tbl.get_name(), tbl.get_lineno(), name))
            next_enc = visible if tbl.get_type() != "class" else enclosing
            for child in tbl.get_children():
                walk(child, next_enc)

        walk(st, set())
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
