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
import sys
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


class RunWaveDeliveryGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_app_matrix_and_no_stale_cc_coordinates(self) -> None:
        self.assertEqual(len(self.mod.DELIVERY_APPS_18), 18)
        slugs = [s for s, _ in self.mod.DELIVERY_APPS_18]
        targets = [t for _, t in self.mod.DELIVERY_APPS_18]
        self.assertEqual(len(set(slugs)), 18)
        self.assertEqual(len(set(targets)), 18)
        for req in ("safari", "bilibili", "camera", "photos", "settings", "wechat"):
            self.assertIn(req, slugs)
        self.assertGreaterEqual(self.mod.MIN_HEAVY_DWELL_S, 6.0)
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

            # 1) Default silent image (cam_ife0 omitted) -> PASS
            toml.write_text(
                'args = "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1"\n',
                encoding="utf-8",
            )
            ok, why, meta = self.mod.verify_silent_image(img)
            self.assertTrue(ok, why)
            self.assertFalse(meta["cam_ife0_enabled"])
            self.assertEqual(meta["pong_autoreset_s"], 420)

            # 2) v62-cam silent image (zizhan_cam_ife0=1 + 100% silent) -> PASS
            toml.write_text(
                'args = "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_cam_ife0=1"\n',
                encoding="utf-8",
            )
            ok, why, meta = self.mod.verify_silent_image(img, allow_cam_ife0=True)
            self.assertTrue(ok, why)
            self.assertTrue(meta["cam_ife0_enabled"])
            ok_no_cam, _, _ = self.mod.verify_silent_image(img, allow_cam_ife0=False)
            self.assertFalse(ok_no_cam)

            # 3) Attended audio / user_present / unbounded autoreset / O-3 / cmdline>1020 -> FAIL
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

    def test_motion_and_thumbnail_roi_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 108, 96  # 1/10 scale matching 1080x958 aspect
            base = bytearray([16, 16, 20] * (w * h))
            _fill_rect(base, w, 10, 10, 98, 86, (40, 60, 90))
            f1 = d / "f1.png"
            _write_rgb_png(f1, w, h, base)

            # Static duplicate frame -> motion FAIL
            f2_static = d / "f2_static.png"
            _write_rgb_png(f2_static, w, h, bytearray(base))
            res_static = self.mod.evaluate_motion_sequence([f1, f2_static])
            self.assertFalse(res_static["ok"])
            self.assertEqual(res_static["moving_pairs"], 0)

            # Moving video frame inside ROI -> motion PASS
            moved = bytearray(base)
            _fill_rect(moved, w, 14, 30, 60, 60, (220, 180, 40))
            f2_move = d / "f2_move.png"
            _write_rgb_png(f2_move, w, h, moved)
            res_move = self.mod.evaluate_motion_sequence([f1, f2_move], roi_norm=self.mod.SAFARI_VIDEO_ROI_NORM)
            self.assertTrue(res_move["ok"], res_move)
            self.assertGreater(res_move["max_mean_abs_diff"], 1.5)
            self.assertLess(res_move["min_psnr_db"], 42.0)

            # Camera thumbnail ROI change detection
            cam_before = bytearray([10, 10, 10] * (w * h))
            _fill_rect(cam_before, w, 48, 86, 60, 94, (240, 240, 240))  # shutter button
            cam_after = bytearray(cam_before)
            # Populate bottom-left thumbnail ROI ~(41..47, 84..90)
            _fill_rect(cam_after, w, 41, 84, 48, 91, (200, 120, 80))
            p_cam1 = d / "cam1.png"
            p_cam2 = d / "cam2.png"
            _write_rgb_png(p_cam1, w, h, cam_before)
            _write_rgb_png(p_cam2, w, h, cam_after)
            tdiff = self.mod.compute_frame_motion(p_cam1, p_cam2, roi_norm=self.mod.CAM_THUMB_ROI_NORM, diff_thresh=8)
            self.assertTrue(tdiff["ok"])
            self.assertGreater(tdiff["mean_abs_diff"], 20.0)

            # Black frame detection
            blk = d / "black.png"
            _write_rgb_png(blk, w, h, bytearray([0, 0, 0] * (w * h)))
            blk_info = self.mod.analyze_png(blk)
            self.assertTrue(blk_info["valid_png"])
            self.assertFalse(blk_info["ok"])

    def test_klog_invariants_and_audio_pcm_parsing(self) -> None:
        sample_klog = "\n".join(
            [
                "ZIZHAN_AUDIO_PRM: mode=42 framework_query=1 framework_verified=0",
                "ZIZHAN_AUDIO_DAEMON_AMP: armed dry=1 lvl=0",
                "PongWifi[6]: wifi-net: dhcp link#1 direct first-out 1 out 2 (discover 1 request 1) in offer 1 nak 0 ack-after 2715 ms",
                "ZIZHAN_BT_PROBE: bridge attach=0 (bluetoothd may now power the radio)",
                "ZIZHAN_BT_PROBE: bridge rx=34975 tx=7272 hci forwarded=143 shimmed=262 cmdmask=1 ibs wake_ind=543 wake_ack=34 sleep_ind=355 wakes=34 fail=0",
                "PONG GPU BO: m2 8 x 688 us (max 2596) m3 69 x 1406 us (max 6554) m4 62 x 1532 us (max 26437) m13 8 x 3 us (max 4) m14 0 x 0 us (max 0); pool 1536 MiB, in use 743 peak 960, pooled +8 fell back +0, scattered +0 (0 spans)",
                "ZIZHAN_VPU_SERVICE: PM_ACTIVE bank=69 slots=108,107 irq206=1 ons=1",
                "ZIZHAN_VPU_VT: dsta sess=1 codec=0x1 1920x1080 pix=0x34323076 vrc=0",
                "ZIZHAN_BILI_COMPAT: IJKOpt key=vtb_enable_sample_buffer val=0->1",
                "ZIZHAN_BILI_AUDIO: setActive=1 opts=0x0 ok=1 err=0",
                "ZIZHAN_AUDIO_DAEMON: session=1 PASS has_out=1 in_active=1 submitted=383 completed=383 frames=183840 nonzero=41323 max_abs=1018 max_lr=1018/1018 starved=0 cap_frames=205056 audio_output=0",
                "ZIZHAN_CAM_STREAM: IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536",
                "ZIZHAN_CAM_STREAM: OPEN PASS req_pos=1 hw_pos=1 res=2048x1536->960x720",
                "ZIZHAN_STOCK_CAM: PHOTO_EXIF ori=8 lid=0 win_ori=4",
                "ZIZHAN_DISPLAY_POWER: PASS target=off sequence=9 saved=2047 state=0 cover_muted=0",
                "ZIZHAN_DISPLAY_POWER: wake-120hz sent=9 rc=0",
                "ZIZHAN_SLEEP: asleep_ms=10012",
            ]
        )
        inv = self.mod.analyze_delivery_klog(sample_klog)
        self.assertTrue(inv["wifi_dhcp"]["ok"])
        self.assertEqual(inv["wifi_dhcp"]["last"]["ack_ms"], 2715)
        self.assertTrue(inv["bt_ibs"]["ok"])
        self.assertTrue(inv["gpu_bo_pool"]["ok"])
        self.assertEqual(inv["gpu_bo_pool"]["pool_mib"], 1536)
        self.assertEqual(inv["gpu_bo_pool"]["fell_back_max"], 0)
        self.assertTrue(inv["silence_invariant"]["ok"])
        self.assertTrue(inv["audio_pcm"]["ok"])
        self.assertTrue(inv["audio_pcm"]["stereo_ok"])
        self.assertEqual(inv["camera"]["imx766_locked_count"], 1)
        self.assertTrue(inv["obs01_sleep"]["ok"])

        # Live audio leak must break silence_invariant
        leaked = sample_klog + "\nZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 nonzero=10 max_lr=5/5 starved=0 audio_output=1\n"
        inv_leaked = self.mod.analyze_delivery_klog(leaked)
        self.assertFalse(inv_leaked["silence_invariant"]["ok"])
        self.assertEqual(inv_leaked["silence_invariant"]["live_audio_forbidden_hits"], 1)

    def test_evaluate_verdict_pass_and_degraded_failures(self) -> None:
        good_klog_inv = {
            "wifi_dhcp": {"ok": True},
            "bt_ibs": {"ok": True},
            "gpu_bo_pool": {"ok": True, "pool_mib": 1536, "fell_back_max": 0},
            "silence_invariant": {"ok": True},
            "audio_pcm": {"ok": True, "stereo_ok": True, "nonzero_sessions": 2, "stereo_sessions": 2},
            "video_pipeline": {"webkit_media_hits": 4, "vpu_active_count": 2},
            "camera": {"open_pass_count": 1, "photo_exif_count": 1, "imx766_locked_count": 1},
            "obs01_sleep": {"ok": True, "saved_max": 2047},
        }
        v_pass = self.mod.evaluate_delivery_gate_verdict(
            apps_18_report={"total": 18, "nonblack_ok": 18},
            safari_av={"motion": {"ok": True, "max_mean_abs_diff": 12.4, "min_psnr_db": 18.2}},
            bilibili_av={"motion": {"ok": True, "max_mean_abs_diff": 9.8, "min_psnr_db": 21.0}, "upright_aspect_ok": True},
            camera_photos={"viewfinder_ok": True, "thumb_updated": True, "photos_opened": True, "opened_via": "camera_thumb"},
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

        # Degraded failure cases: static video, fallback Photos, blocking crash, failed redline, zero PCM
        bad_inv = dict(
            good_klog_inv,
            audio_pcm={"ok": False, "stereo_ok": False, "nonzero_sessions": 0, "stereo_sessions": 0},
            camera={"open_pass_count": 1, "photo_exif_count": 0, "imx766_locked_count": 0},
        )
        v_fail = self.mod.evaluate_delivery_gate_verdict(
            apps_18_report={"total": 18, "nonblack_ok": 16},
            safari_av={"motion": {"ok": False, "max_mean_abs_diff": 0.0, "min_psnr_db": 99.0}},
            bilibili_av={"motion": {"ok": False, "max_mean_abs_diff": 0.1, "min_psnr_db": 60.0}, "upright_aspect_ok": False},
            camera_photos={"viewfinder_ok": True, "thumb_updated": False, "photos_opened": True, "opened_via": "bundle_fallback"},
            outer_sleep={"outer_ok": False, "sleep_wake_ok": False},
            klog_invariants=bad_inv,
            health_rc=1,
            health_text="Verdict: FAIL  Crashes: 2",
            doctor_rc=1,
            doctor_report={"overall_verdict": "FAIL", "redlines": {"panic": {"failed": True}}},
            crash_triage_rc=0,
            crash_triage_report={"crash_count": 2, "blocking_crash_count": 1},
            require_cam_ife0_lock=True,
        )
        self.assertEqual(v_fail["verdict"], "FAIL")
        self.assertGreaterEqual(len(v_fail["reasons"]), 11)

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

            # Wrong SHA-256 prefix must fail closed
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

            # Verify real zizhan-klog-doctor.py --strict and zizhan-crash-triage.py postprocessing emit valid JSON
            out_dir = d / "gate-out"
            out_dir.mkdir(parents=True, exist_ok=True)
            klog_path = out_dir / "klog-delivery-gate.txt"
            klog_path.write_text(
                "ZIZHAN_DAILY: profile=1\n"
                "ZIZHAN_AUDIO_PRM: mode=42\n"
                "ZIZHAN_AUDIO_DAEMON_AMP: armed dry=1 lvl=0\n"
                "PONG GPU BO: m2 1 x 10 us (max 10) m3 1 x 10 us (max 10) m4 1 x 10 us (max 10) m13 1 x 1 us (max 1) m14 0 x 0 us (max 0); pool 1536 MiB, in use 100 peak 120, pooled +1 fell back +0, scattered +0 (0 spans)\n",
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


if __name__ == "__main__":
    unittest.main()
