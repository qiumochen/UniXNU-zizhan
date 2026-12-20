#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline zero-dependency unit tests for tools/zizhan/mac/zizhan-delivery-gate-audit.py."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = REPO_ROOT / "tools/zizhan/mac/zizhan-delivery-gate-audit.py"


_DROP = object()


def _load_mod():
    spec = importlib.util.spec_from_file_location("zizhan_delivery_gate_audit_test", str(MOD_PATH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_tiny_png(path: Path) -> None:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    raw = b"\x00" + b"\x40\x80\xc0" * 2 + b"\x00" + b"\x40\x80\xc0" * 2
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def _make_clean_doctor(extra_cam: dict | None = None, redline_override: dict | None = None) -> dict:
    cats = {
        k: {"count": 0, "first_line": None, "samples": []}
        for k in (
            "panic",
            "serror",
            "data_abort",
            "vmfault",
            "smmu_fault",
            "irq_storm",
            "jetsam",
            "watchdog",
            "core_daemon_crash",
            "launchd_throttle",
            "objc_uncaught_exc",
            "wifi_dhcp_stall",
            "audio_hal_bindfs_failed",
        )
    }
    total_hits = 0
    overall = "PASS"
    if redline_override:
        for k, cnt in redline_override.items():
            cats[k] = {"count": cnt, "first_line": 10, "samples": ["hit"]}
            total_hits += cnt
        if total_hits > 0:
            overall = "FAIL"
    doc = {
        "overall_verdict": overall,
        "redlines": {
            "verdict": overall,
            "total_redline_hits": total_hits,
            "categories": cats,
        },
    }
    if extra_cam is not None:
        doc["camera_imx766"] = extra_cam
    return doc


def _build_wave1(
    mod,
    root: Path,
    *,
    verdict: str = "PASS",
    rotation: list[int] | None = None,
    redline_override: dict | None = None,
    blocking_crashes: int = 0,
    omit_png: str | None = None,
    empty_png: str | None = None,
) -> Path:
    d = root / "wave1-obs15-16"
    shots = d / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    rot = rotation if rotation is not None else [4, 1, 3, 2, 4]
    for nm in mod.WAVE1_REQUIRED_PNGS:
        if nm == omit_png:
            continue
        if nm == empty_png:
            (shots / nm).write_bytes(b"")
            continue
        _write_tiny_png(shots / nm)

    summary = {
        "cc_first_pull_p1_pixels": {
            "white_pct": 5.236,
            "blue_pixels": 2417,
            "nonblack_pct": 84.98,
            "page1_visible": True,
        },
        "orient_lock_on_status": {"locked": 1, "lock_ori": 4, "active_ori": 4},
        "orient_lock_off_status": {"locked": 0, "lock_ori": 0, "active_ori": 4},
        "cc_p2_media_diff": {"mean_abs_diff": 5.98, "b_nonblack_pct": 95.424},
        "crash_triage": {"rc": 0 if blocking_crashes == 0 else 1, "total": blocking_crashes, "blocking": blocking_crashes},
        "obs15_16_verdict": {
            "verdict": verdict,
            "reasons": [] if verdict == "PASS" else ["forced_fail"],
            "rotation_actual": rot,
            "rotation_expected": [4, 1, 3, 2, 4],
        },
    }
    (d / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (d / "doctor.json").write_text(json.dumps(_make_clean_doctor(redline_override=redline_override)), encoding="utf-8")
    (d / "crash-triage.json").write_text(
        json.dumps({"crash_count": blocking_crashes, "blocking_crash_count": blocking_crashes}),
        encoding="utf-8",
    )
    return d


def _build_wave2(
    mod,
    root: Path,
    *,
    c2_blocked: bool = False,
    bindfs_failed: bool = False,
    omit_png: str | None = None,
) -> Path:
    d = root / "wave2-delivery"
    shots = d / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    req = list(mod.WAVE2_REQUIRED_CORE_PNGS) + ["05-fold-2-outer.png", "05-fold-2-inner.png"]
    for nm in req:
        if nm == omit_png:
            continue
        _write_tiny_png(shots / nm)

    reasons = []
    if c2_blocked:
        reasons = [
            "safari_stage_audio_pcm_missing:nonzero=0",
            "bilibili_stage_stereo_pcm_missing:stereo=0",
        ]
    elif bindfs_failed:
        reasons = ["audio_hal_bindfs_failed:result=-1,errno=1"]

    summary = {
        "apps_18": {
            "total": 18,
            "nonblack_ok": 18,
            "spawned_ok": 18,
            "missing_spawns": [],
            "transition_ok": 18,
            "transition_failed": [],
        },
        "safari_av": {
            "motion": {"ok": True, "moving_pairs": 2},
            "stage_klog": {
                "webkit_media_hits": 120,
                "audio_pcm": {
                    "ok": not c2_blocked and not bindfs_failed,
                    "nonzero_sessions": 0 if (c2_blocked or bindfs_failed) else 1,
                },
            },
        },
        "bilibili_av": {
            "motion": {"ok": True, "moving_pairs": 2},
            "upright_aspect_ok": True,
            "stage_klog": {
                "bili_audio_active_hits": 3,
                "audio_pcm": {
                    "stereo_ok": not c2_blocked and not bindfs_failed,
                    "stereo_sessions": 0 if (c2_blocked or bindfs_failed) else 1,
                },
            },
        },
        "camera_photos": {
            "viewfinder_ok": True,
            "thumb_updated": True,
            "photos_opened": True,
            "opened_via": "camera_thumb",
            "stage_klog": {"open_pass_count": 2, "photo_exif_count": 1},
        },
        "outer_sleep": {"fold_cycles": 2, "outer_ok": True, "sleep_wake_ok": True},
        "klog_invariants": {
            "wifi_dhcp": {"ok": True},
            "bt_ibs": {"ok": True},
            "gpu_bo_pool": {"ok": True, "pool_mib": 1536, "fell_back_max": 0},
            "silence_invariant": {
                "ok": True,
                "prm42_seen": True,
                "amp_dry1_seen": True,
                "live_audio_forbidden_hits": 0,
            },
            "obs01_sleep": {"ok": True, "saved_max": 2047},
        },
        "crash_triage": {"rc": 0, "total": 0, "blocking": 0},
        "delivery_gate_verdict": {
            "verdict": "PASS" if not reasons else "FAIL",
            "reasons": reasons,
        },
    }
    (d / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (d / "doctor.json").write_text(
        json.dumps(
            _make_clean_doctor(
                redline_override={"audio_hal_bindfs_failed": 1} if bindfs_failed else None
            )
        ),
        encoding="utf-8",
    )
    (d / "crash-triage.json").write_text(
        json.dumps({"crash_count": 0, "blocking_crash_count": 0}),
        encoding="utf-8",
    )

    if bindfs_failed:
        klog = (
            "Darwin Kernel Version 24.0.0\n"
            "Pong init: Darwin24 board HAL view result=-1 errno=1\n"
            "ZIZHAN_AUDIO_SESSION: bili-universal category=AVAudioSessionCategoryPlayback ok=1\n"
            "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
        )
    elif c2_blocked:
        klog = (
            "Darwin Kernel Version 24.0.0\n"
            "Pong init: Darwin24 board HAL view result=0 errno=0\n"
            "audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
            "ZizhanAudio HAL: routing mode=builtin-codec\n"
            "Audio Route Updated: Speaker, Volume: 0.5, Latency: 0.304\n"
            "ZIZHAN_AUDIO_SESSION: bili-universal category=AVAudioSessionCategoryPlayback ok=1\n"
            "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
            "SDL_MonitorGetErrorInternal[PlayProblem] block 6116 ms\n"
            "[1000]decode clock 0.278 serial 1 audio size 16384\n"
            "SDL_MonitorGetErrorInternal[PlayProblem] block 3114 ms\n"
            "[4080]decode clock 0.556 serial 1 audio size 16384\n"
            "SDL_MonitorGetErrorInternal[PlayProblem] block 3115 ms\n"
            "[7160]decode clock 0.834 serial 1 audio size 16384\n"
        )
    else:
        klog = (
            "Darwin Kernel Version 24.0.0\n"
            "Pong init: Darwin24 board HAL view result=0 errno=0\n"
            "audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
            "ZizhanAudio HAL: routing mode=builtin-codec\n"
            "Audio Route Updated: Speaker, Volume: 0.5, Latency: 0.304\n"
            "ZIZHAN_AUDIO_SESSION: bili-universal category=AVAudioSessionCategoryPlayback ok=1\n"
            "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0\n"
            "ZizhanAudio HAL: StartIO result=0 client=2 users=1\n"
            "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=100 capture=0 audio_output=0\n"
            "ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=600 read_in=0\n"
            "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 frames=240000 nonzero=210000 max_abs=12000 max_lr=12000/11800 starved=0\n"
        )
    (d / "klog-delivery-gate.txt").write_text(klog, encoding="utf-8")
    return d


def _build_wave3_cam(
    mod,
    root: Path,
    *,
    imx_locked: bool = True,
    fallback_count: int = 0,
    bindfs_failed: bool = False,
) -> Path:
    d = root / "wave3-cam"
    shots = d / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    for nm in mod.WAVE3_REQUIRED_PNGS:
        _write_tiny_png(shots / nm)

    summary = {
        "camera_photos": {
            "viewfinder_ok": True,
            "thumb_updated": True,
            "photos_opened": True,
            "opened_via": "camera_thumb",
            "stage_klog": {"open_pass_count": 2, "photo_exif_count": 1, "imx766_locked_count": 2 if imx_locked else 0},
        },
        "klog_invariants": {
            "camera": {
                "open_pass_count": 3,
                "photo_exif_count": 2,
                "imx766_locked_count": 3 if imx_locked else 0,
            }
        },
        "crash_triage": {"rc": 0, "total": 0, "blocking": 0},
    }
    (d / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (d / "doctor.json").write_text(
        json.dumps(
            _make_clean_doctor(
                extra_cam={
                    "imx766_locked_ife0": imx_locked,
                    "ov13b10_fallback_count": fallback_count,
                }
            )
        ),
        encoding="utf-8",
    )
    (d / "crash-triage.json").write_text(
        json.dumps({"crash_count": 0, "blocking_crash_count": 0}),
        encoding="utf-8",
    )
    klog_lines = ["Darwin Kernel Version 24.0.0"]
    if bindfs_failed:
        klog_lines.append("Pong init: Darwin24 board HAL view result=-1 errno=1")
    else:
        klog_lines.append("Pong init: Darwin24 board HAL view result=0 errno=0")
        klog_lines.append("audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted")
    if imx_locked:
        klog_lines.append(
            "ZIZHAN_CAM_STREAM: IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536 mode=5 wm24=0x9f540000 fifo=0x1"
        )
    (d / "klog-delivery-gate.txt").write_text("\n".join(klog_lines) + "\n", encoding="utf-8")
    return d


class DeliveryGateAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_all_green_wave1_wave2_and_permanent_signoff_guard(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-green-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            out_dir = root / "out"
            out_dir.mkdir()
            (out_dir / "phase89-v63-obs15-16-silent").mkdir()
            (out_dir / "unattended-full-soak-1206").mkdir()
            legacy_att = out_dir / "next-fix-1215-v59-attended"
            legacy_att.mkdir()
            # Backdate legacy pre-freeze dir to 2026-12-15
            legacy_ts = 1797317931.0  # 2026-12-15
            os.utime(legacy_att, (legacy_ts, legacy_ts))

            rep = self.mod.audit_delivery_gate(
                wave_obs15_16=w1,
                wave_delivery=w2,
                out_dir=out_dir,
            )
            self.assertEqual(rep["machine_verdict"], "MACHINE_PASS", rep["blocking_failures"])
            self.assertEqual(rep["blocking_failure_count"], 0)
            self.assertEqual(rep["blocking_failures"], [])
            # Permanent anti-bypass flags MUST always hold even on MACHINE_PASS
            self.assertIs(rep["carbon_visual_signoff_required"], True)
            self.assertIs(rep["final_delivery_gate_ready"], False)
            self.assertTrue(rep["waves"]["wave1_obs15_16"]["ok"])
            self.assertTrue(rep["waves"]["wave2_delivery"]["ok"])
            self.assertEqual(rep["waves"]["wave2_delivery"]["audio_timeline"]["verdict"], "startio_healthy")
            self.assertTrue(rep["out_dir_audit"]["ok"])
            self.assertEqual(rep["out_dir_audit"]["legacy_pre_freeze_attended_count"], 1)
            self.assertGreaterEqual(rep["visual_review_png_count"], len(self.mod.WAVE1_REQUIRED_PNGS) + len(self.mod.WAVE2_REQUIRED_CORE_PNGS))

            # CLI --json returns 0 on MACHINE_PASS
            cp = subprocess.run(
                [
                    sys.executable,
                    str(MOD_PATH),
                    "--wave-obs15-16",
                    str(w1),
                    "--wave-delivery",
                    str(w2),
                    "--out-dir",
                    str(out_dir),
                    "--json",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            parsed = json.loads(cp.stdout)
            self.assertEqual(parsed["machine_verdict"], "MACHINE_PASS")
            self.assertIs(parsed["carbon_visual_signoff_required"], True)
            self.assertIs(parsed["final_delivery_gate_ready"], False)

    def test_single_missing_c2_blocker_fails_precisely(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-c2-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root, c2_blocked=True)

            rep = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
            self.assertEqual(rep["machine_verdict"], "MACHINE_FAIL")
            self.assertIs(rep["carbon_visual_signoff_required"], True)
            self.assertIs(rep["final_delivery_gate_ready"], False)
            self.assertTrue(rep["waves"]["wave1_obs15_16"]["ok"])
            self.assertFalse(rep["waves"]["wave2_delivery"]["ok"])
            self.assertTrue(rep["waves"]["wave2_delivery"]["checks"]["audio_timeline"]["bindfs_ok"])
            self.assertEqual(rep["waves"]["wave2_delivery"]["checks"]["audio_timeline"]["verdict"], "cold_startio_blocked")

            joined = "\n".join(rep["blocking_failures"])
            self.assertIn("OBS-17/C2", joined)
            self.assertIn("cold_startio_blocked", joined)
            self.assertIn("safari_stage_audio_pcm_missing", joined)
            self.assertIn("bilibili_stage_stereo_pcm_missing", joined)

            cp = subprocess.run(
                [sys.executable, str(MOD_PATH), "--wave-obs15-16", str(w1), "--wave-delivery", str(w2)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("MACHINE_FAIL", cp.stdout)
            self.assertIn("Final Delivery Gate Ready   : False", cp.stdout)

    def test_wave1_missing_redline_crash_rotation_and_png_blockers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-w1-") as td:
            root = Path(td)
            w2 = _build_wave2(self.mod, root)

            # 1) Missing Wave 1 directory
            rep_missing = self.mod.audit_delivery_gate(
                wave_obs15_16=root / "nonexistent-w1",
                wave_delivery=w2,
            )
            self.assertEqual(rep_missing["machine_verdict"], "MACHINE_FAIL")
            self.assertTrue(any("missing_directory" in f for f in rep_missing["blocking_failures"]))

            # 2) Doctor redline hit + blocking crash + empty PNG + bad rotation
            w1_bad = _build_wave1(
                self.mod,
                root,
                rotation=[4, 1, 3, 2, 1],
                redline_override={"panic": 1},
                blocking_crashes=2,
                empty_png="02-cc-first-pull-p1.png",
            )
            rep_bad = self.mod.audit_delivery_gate(wave_obs15_16=w1_bad, wave_delivery=w2)
            self.assertEqual(rep_bad["machine_verdict"], "MACHINE_FAIL")
            joined = "\n".join(rep_bad["blocking_failures"])
            for needle in (
                "rotation_mismatch",
                "doctor_redlines_failed",
                "crash_triage_blocking:2",
                "missing_or_empty_pngs:02-cc-first-pull-p1.png",
            ):
                self.assertIn(needle, joined)

    def test_optional_wave3_cam_green_vs_fallback_vs_historical_bindfs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-w3-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)

            # 1) Full 3-wave green -> MACHINE_PASS (still requires Carbon visual signoff)
            w3_ok = _build_wave3_cam(self.mod, root / "ok", imx_locked=True, fallback_count=0, bindfs_failed=False)
            rep_ok = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2, wave_cam=w3_ok)
            self.assertEqual(rep_ok["machine_verdict"], "MACHINE_PASS", rep_ok["blocking_failures"])
            self.assertTrue(rep_ok["waves"]["wave3_cam"]["ok"])
            self.assertTrue(rep_ok["waves"]["wave3_cam"]["core_cam_checks_ok"])
            self.assertEqual(rep_ok["waves"]["wave3_cam"]["checks"]["imx766_ife0_wm24_locked"]["wm24_values"], ["0x9f540000"])
            self.assertIs(rep_ok["final_delivery_gate_ready"], False)

            # 2) Wave 3 OV13B10 fallback > 0 -> MACHINE_FAIL & core_cam_checks_ok=False
            w3_fb = _build_wave3_cam(self.mod, root / "fb", imx_locked=False, fallback_count=1, bindfs_failed=False)
            rep_fb = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2, wave_cam=w3_fb)
            self.assertEqual(rep_fb["machine_verdict"], "MACHINE_FAIL")
            self.assertFalse(rep_fb["waves"]["wave3_cam"]["core_cam_checks_ok"])
            joined_fb = "\n".join(rep_fb["blocking_failures"])
            self.assertIn("imx766_ife0_wm24_lock_missing", joined_fb)
            self.assertIn("ov13b10_fallback_nonzero_or_missing:1", joined_fb)

            # 3) Wave 3 historical v91 bindfs failure: core camera items PASS, bindfs failure surfaced
            w3_v91 = _build_wave3_cam(self.mod, root / "v91", imx_locked=True, fallback_count=0, bindfs_failed=True)
            rep_v91 = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2, wave_cam=w3_v91)
            self.assertEqual(rep_v91["machine_verdict"], "MACHINE_FAIL")
            self.assertTrue(rep_v91["waves"]["wave3_cam"]["core_cam_checks_ok"])
            self.assertFalse(rep_v91["waves"]["wave3_cam"]["checks"]["audio_hal_bindfs"]["ok"])
            self.assertTrue(
                any("wave3_cam:audio_hal_bindfs_failed" in f for f in rep_v91["blocking_failures"]),
                rep_v91["blocking_failures"],
            )

    @staticmethod
    def _patch_doctor(wave_dir: Path, **keys) -> None:
        dj = wave_dir / "doctor.json"
        obj = json.loads(dj.read_text(encoding="utf-8"))
        for k, v in keys.items():
            if v is _DROP:
                obj.pop(k, None)
            else:
                obj[k] = v
        dj.write_text(json.dumps(obj), encoding="utf-8")

    def test_compositor_stall_telemetry_backward_compat_and_hard_block(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-stall-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            w3 = _build_wave3_cam(self.mod, root / "cam")

            # 1) Legacy archives: doctor.json has no compositor_stall / gpu_window_slots keys.
            for w in (w1, w2, w3):
                self._patch_doctor(w, compositor_stall=_DROP, gpu_window_slots=_DROP)
            rep = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2, wave_cam=w3)
            self.assertEqual(rep["machine_verdict"], "MACHINE_PASS", rep["blocking_failures"])
            for wk in ("wave1_obs15_16", "wave2_delivery", "wave3_cam"):
                ck = rep["waves"][wk]["checks"]["compositor_stall"]
                self.assertTrue(ck["ok"])
                self.assertFalse(ck["telemetry_present"])
                self.assertIsNone(ck["detected"])
                self.assertIsNone(ck["compositor_stall"])
                self.assertIsNone(ck["gpu_window_slots"])
            self.assertIn("compositor_stall", self.mod.format_audit_text(rep))

            # 2) New archives with healthy telemetry are passed through verbatim.
            healthy_cs = {"detected": False, "max_streak_frames": 0, "threshold_frames": 1000}
            gw = {"maps_status": "OK_384", "maps_window_mib": 384, "clients": {"Maps": {"max_window_mib": 384, "slot": 2}}}
            for w in (w1, w2, w3):
                self._patch_doctor(w, compositor_stall=healthy_cs, gpu_window_slots=gw)
            rep_ok = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2, wave_cam=w3)
            self.assertEqual(rep_ok["machine_verdict"], "MACHINE_PASS", rep_ok["blocking_failures"])
            ck2 = rep_ok["waves"]["wave2_delivery"]["checks"]["compositor_stall"]
            self.assertTrue(ck2["telemetry_present"])
            self.assertIs(ck2["detected"], False)
            self.assertEqual(ck2["compositor_stall"], healthy_cs)
            self.assertEqual(ck2["gpu_window_slots"], gw)
            self.assertEqual(ck2["maps_status"], "OK_384")

            # 3) detected=True in any wave -> MACHINE_FAIL with `<wave>:compositor_stall_detected:<frames>`.
            stalled = {"detected": True, "max_streak_frames": 6848, "start_frame": 1, "end_frame": 6849}
            for w, wk in ((w1, "wave1_obs15_16"), (w2, "wave2_delivery"), (w3, "wave3_cam")):
                self._patch_doctor(w, compositor_stall=stalled)
                rep_bad = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2, wave_cam=w3)
                self.assertEqual(rep_bad["machine_verdict"], "MACHINE_FAIL")
                self.assertIn(f"{wk}:compositor_stall_detected:6848", rep_bad["blocking_failures"])
                self.assertFalse(rep_bad["waves"][wk]["checks"]["compositor_stall"]["ok"])
                self.assertFalse(rep_bad["waves"][wk]["ok"])
                self._patch_doctor(w, compositor_stall=healthy_cs)

            # 4) Malformed (non-dict) telemetry degrades safely without false positive.
            self._patch_doctor(w1, compositor_stall="garbage", gpu_window_slots=[1, 2])
            rep_mal = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2, wave_cam=w3)
            self.assertEqual(rep_mal["machine_verdict"], "MACHINE_PASS", rep_mal["blocking_failures"])

    def test_out_dir_unauthorized_post_freeze_attended_package_blocked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-out-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            out_dir = root / "out"
            out_dir.mkdir()
            (out_dir / "phase97-v63-attended").mkdir()

            rep = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2, out_dir=out_dir)
            self.assertEqual(rep["machine_verdict"], "MACHINE_FAIL")
            self.assertFalse(rep["out_dir_audit"]["ok"])
            self.assertTrue(
                any("unauthorized_attended_package:phase97-v63-attended" in f for f in rep["blocking_failures"]),
                rep["blocking_failures"],
            )

    def test_wave2_r12_prewarm_and_start_probe_telemetry_and_66681_gate(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-r12-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            klog_p = w2 / "klog-delivery-gate.txt"
            base_klog = klog_p.read_text(encoding="utf-8")

            # 1) R12 stripped prewarm (Phase 97C exact format + skipped_prewarm) + fast rc=0 start probe -> MACHINE_PASS
            klog_p.write_text(
                base_klog
                + "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0\n"
                + "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 skipped_prewarm=1 raw_opts=0x20000000 mode=2\n"
                + "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=0 (0x0) dt_ms=12 avas_active=1\n",
                encoding="utf-8",
            )
            rep_ok = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
            self.assertEqual(rep_ok["machine_verdict"], "MACHINE_PASS", rep_ok["blocking_failures"])
            tl_ck = rep_ok["waves"]["wave2_delivery"]["checks"]["audio_timeline"]
            self.assertEqual(tl_ck["opts_0x20000000_unreleased"], 0)
            self.assertEqual(tl_ck["prewarm_stripped_total"], 1)
            self.assertEqual(tl_ck["prewarm_skipped_total"], 1)
            self.assertEqual(tl_ck["start_probe_ok_count"], 1)
            self.assertEqual(tl_ck["start_probe_err_66681_count"], 0)

            # 2) Any -66681 start probe error degrades audio_timeline and blocks delivery gate with OBS-17/C2 tag
            klog_p.write_text(
                base_klog
                + "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3006 avas_active=1\n",
                encoding="utf-8",
            )
            rep_fail = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
            self.assertEqual(rep_fail["machine_verdict"], "MACHINE_FAIL")
            self.assertFalse(rep_fail["waves"]["wave2_delivery"]["checks"]["audio_timeline"]["ok"])
            self.assertEqual(rep_fail["waves"]["wave2_delivery"]["checks"]["audio_timeline"]["start_probe_err_66681_count"], 1)
            self.assertTrue(
                any("OBS-17/C2" in f and "err_66681=1" in f for f in rep_fail["blocking_failures"]),
                rep_fail["blocking_failures"],
            )

    def test_phase101a_gate7_wave1_anti_false_green_audit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-g7-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            sum_p = w1 / "summary.json"
            base_s = json.loads(sum_p.read_text(encoding="utf-8"))

            # Populate strict Gate #7 passing fields -> MACHINE_PASS
            base_s["boot_orient_status"] = {"locked": 0, "active_ori": 4, "home_ori": 4, "sb_ori": 4}
            base_s["cc_first_pull_p1_status"] = {"locked": 0, "active_ori": 4, "cc_state": 2}
            base_s["cc_after_dismiss_status"] = {"locked": 0, "active_ori": 4, "cc_state": 0}
            base_s["obs15_16_klog"] = {
                "cc_hooks_installed": 4,
                "cc_prewarm_complete": True,
                "slpi_live_accel": {"ok": True, "valid_samples": 3},
            }
            base_s["cc_4way_checks"] = [
                {
                    "ori": o,
                    "pixels": {"page1_visible": True},
                    "pull_status": {"active_ori": o, "cc_state": 2},
                    "dismiss_status": {"cc_state": 0},
                }
                for o in (4, 1, 3, 2)
            ]
            sum_p.write_text(json.dumps(base_s), encoding="utf-8")
            rep_ok = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
            self.assertEqual(rep_ok["machine_verdict"], "MACHINE_PASS", rep_ok["blocking_failures"])

            # Mutate to Gate #6 false-green signature (boot=1, hooks=3, prewarm=False, cc_state=-1) -> MACHINE_FAIL
            bad_s = dict(base_s)
            bad_s["boot_orient_status"] = {"locked": 0, "active_ori": 1}
            bad_s["cc_first_pull_p1_status"] = {"locked": 0, "active_ori": 4, "cc_state": -1}
            bad_s["obs15_16_klog"] = {
                "cc_hooks_installed": 3,
                "cc_prewarm_complete": False,
                "slpi_live_accel": {"ok": False, "valid_samples": 0},
            }
            sum_p.write_text(json.dumps(bad_s), encoding="utf-8")
            rep_bad = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
            self.assertEqual(rep_bad["machine_verdict"], "MACHINE_FAIL")
            bf = rep_bad["blocking_failures"]
            self.assertTrue(any("boot_orient_not_upright_wori4" in x for x in bf), bf)
            self.assertTrue(any("cc_first_pull_state_not_2:-1" in x for x in bf), bf)
            self.assertTrue(any("cc_hooks_not_4:3" in x for x in bf), bf)
            self.assertTrue(any("cc_prewarm_not_complete" in x for x in bf), bf)
            self.assertTrue(any("slpi_live_accel_unhealthy" in x for x in bf), bf)

    def test_phase101h_out_dir_allow_attended_historical_whitelist(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-allow-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            out_dir = root / "out"
            out_dir.mkdir()

            hist_name = "delivery-20261219-v63-v98-attended"
            hist_dir = out_dir / hist_name
            hist_dir.mkdir()
            manifest_p = hist_dir / "DELIVERY_MANIFEST.json"
            manifest_p.write_text(json.dumps({"gate": 6, "signed": True}), encoding="utf-8")

            # 1) Default (empty allowlist) MUST still block post-freeze *-attended package
            rep_def = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16")
            self.assertFalse(rep_def["ok"])
            self.assertEqual(len(rep_def["unauthorized_attended_packages"]), 1)
            self.assertEqual(rep_def["approved_historical_attended"], [])

            # 2) Explicit allowlist + valid DELIVERY_MANIFEST.json -> PASS and recorded in approved_historical_attended
            rep_ok = self.mod.audit_out_dir(
                out_dir, freeze_since="2026-12-16", allowed_attended=[hist_name]
            )
            self.assertTrue(rep_ok["ok"], rep_ok)
            self.assertEqual(rep_ok["unauthorized_attended_packages"], [])
            self.assertEqual(len(rep_ok["approved_historical_attended"]), 1)
            self.assertEqual(rep_ok["approved_historical_attended"][0]["name"], hist_name)
            self.assertEqual(rep_ok["approved_historical_attended"][0]["manifest"], "DELIVERY_MANIFEST.json")

            # CLI --allow-attended end-to-end integration
            rc_cli = self.mod.main(
                [
                    "--wave-obs15-16", str(w1),
                    "--wave-delivery", str(w2),
                    "--out-dir", str(out_dir),
                    "--allow-attended", hist_name,
                    "--json",
                ]
            )
            self.assertEqual(rc_cli, 0)

            # 3a) Allowlisted package missing valid manifest (deleted or empty/invalid JSON) -> MUST STILL BLOCK
            manifest_p.unlink()
            rep_no_man = self.mod.audit_out_dir(
                out_dir, freeze_since="2026-12-16", allowed_attended=[hist_name]
            )
            self.assertFalse(rep_no_man["ok"])
            self.assertEqual(rep_no_man["approved_historical_attended"], [])
            self.assertTrue(
                any("allowlisted_missing_valid_manifest" in f for f in rep_no_man["blocking_failures"]),
                rep_no_man["blocking_failures"],
            )

            # Invalid/empty JSON manifest must also be rejected
            manifest_p.write_text("{}", encoding="utf-8")
            rep_empty_man = self.mod.audit_out_dir(
                out_dir, freeze_since="2026-12-16", allowed_attended=[hist_name]
            )
            self.assertFalse(rep_empty_man["ok"])

            # 3b) Restore valid manifest, add an extra non-allowlisted post-freeze *-attended -> MUST STILL BLOCK
            manifest_p.write_text(json.dumps({"gate": 6, "signed": True}), encoding="utf-8")
            rogue_dir = out_dir / "phase101h-20261220-v67-attended"
            rogue_dir.mkdir()
            (rogue_dir / "DELIVERY_MANIFEST.json").write_text(json.dumps({"rogue": True}), encoding="utf-8")
            rep_rogue = self.mod.audit_out_dir(
                out_dir, freeze_since="2026-12-16", allowed_attended=[hist_name]
            )
            self.assertFalse(rep_rogue["ok"])
            self.assertEqual(len(rep_rogue["approved_historical_attended"]), 1)
            self.assertEqual(len(rep_rogue["unauthorized_attended_packages"]), 1)
            self.assertEqual(rep_rogue["unauthorized_attended_packages"][0]["name"], rogue_dir.name)


    def test_task36_v65_live_window_probe_and_cfsz_hits_observability(self) -> None:
        """Host Task #36: v65 `live_window_probe` + Phase 98D 'cfsz' hits are surfaced (JSON/text/Markdown), never blocking."""
        cf1 = "ZizhanAudio HAL: cfsz query req=512 reply=1024 pid=312\n"
        cf2 = "ZizhanAudio HAL: cfsz query req=4096 reply=1024 pid=312\n"
        cases = (
            ("TRUE_LIVE_DEMAND", 360),
            ("FRAGMENTATION_OR_DEFERRED_REAP", 120),
        )
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-t36-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            klog_p = w2 / "klog-delivery-gate.txt"
            klog_p.write_text(klog_p.read_text(encoding="utf-8") + cf1 + cf2, encoding="utf-8")
            for diag, live_peak in cases:
                lwp = {
                    "observed": True,
                    "clients": {"Maps": {"live_peak_mib": live_peak, "diagnosis": diag}},
                    "maps_diagnosis": diag,
                }
                gw = {"maps_status": "OK_384", "maps_window_mib": 384, "live_window_probe": lwp}
                self._patch_doctor(w2, gpu_window_slots=gw)
                rep = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
                # Observation only: verdict untouched.
                self.assertEqual(rep["machine_verdict"], "MACHINE_PASS", rep["blocking_failures"])
                w2r = rep["waves"]["wave2_delivery"]
                self.assertEqual(
                    w2r["live_window_probe"],
                    {"observed": True, "maps_diagnosis": diag, "maps_live_peak_mib": live_peak},
                )
                self.assertEqual(w2r["cfsz_negotiation_hits"], 2)
                self.assertEqual(w2r["cfsz_negotiation"]["cfsz_distinct_replies"], [1024])
                self.assertEqual(rep["observability"]["cfsz_negotiation_hits_total"], 2)
                self.assertEqual(
                    rep["observability"]["waves"]["wave2_delivery"]["live_window_probe"]["maps_diagnosis"], diag
                )
                # JSON round-trip, text and Markdown all surface both metrics.
                self.assertEqual(json.loads(json.dumps(rep))["waves"]["wave2_delivery"]["cfsz_negotiation_hits"], 2)
                self.assertIn(f"maps_diagnosis={diag}", self.mod.format_audit_text(rep))
                self.assertIn("cfsz_negotiation_hits=2", self.mod.format_audit_text(rep))
                md = self.mod.format_audit_markdown(rep)
                self.assertIn(f"`{diag}`", md)
                self.assertIn(f"| {live_peak} | 2 |", md)
                self.assertIn("`MACHINE_PASS`", md)

            # CLI --markdown
            cp = subprocess.run(
                [sys.executable, str(MOD_PATH), "--wave-obs15-16", str(w1), "--wave-delivery", str(w2), "--markdown"],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertIn("cfsz 命中", cp.stdout)

            # Legacy archive (no live_window_probe, no cfsz lines, no klog in wave1) -> safe defaults, still MACHINE_PASS.
            klog_p.write_text(klog_p.read_text(encoding="utf-8").replace(cf1, "").replace(cf2, ""), encoding="utf-8")
            self._patch_doctor(w2, gpu_window_slots=_DROP)
            legacy = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
            self.assertEqual(legacy["machine_verdict"], "MACHINE_PASS", legacy["blocking_failures"])
            for wk in ("wave1_obs15_16", "wave2_delivery"):
                wr = legacy["waves"][wk]
                self.assertEqual(
                    wr["live_window_probe"],
                    {"observed": False, "maps_diagnosis": "UNOBSERVED", "maps_live_peak_mib": None},
                )
                self.assertEqual(wr["cfsz_negotiation_hits"], 0)
            self.assertEqual(legacy["observability"]["cfsz_negotiation_hits_total"], 0)
            self.assertIn("maps_diagnosis=UNOBSERVED", self.mod.format_audit_text(legacy))

    # ---- Host Task #43: --allow-attended security boundary ------------------------------------------------

    def _boundary_out_dir(self, root: Path) -> tuple[Path, str]:
        out_dir = root / "out"
        out_dir.mkdir()
        name = "delivery-20261220-v67-v101-attended"
        (out_dir / name).mkdir()
        return out_dir, name

    def test_phase43_allow_attended_names_are_exact_never_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-allow-names-") as td:
            root = Path(td)
            out_dir, name = self._boundary_out_dir(root)
            (out_dir / name / "DELIVERY_MANIFEST.json").write_text(json.dumps({"signed": True}), encoding="utf-8")
            # A valid package outside out/ must never be reachable through a crafted allowlist entry.
            outside = root / "elsewhere-attended"
            outside.mkdir()
            (outside / "DELIVERY_MANIFEST.json").write_text(json.dumps({"signed": True}), encoding="utf-8")
            hostile = [
                f"../{name}", f"./{name}", f"{out_dir.name}/{name}", str(out_dir / name), f"{name}/", f"{name}/..",
                "../elsewhere-attended", "..", ".", "/", "", "   ", name.upper(), name[:-1],
            ]
            for entry in hostile:
                rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[entry])
                self.assertFalse(rep["ok"], entry)
                self.assertEqual(rep["approved_historical_attended"], [], entry)
                self.assertEqual([x["name"] for x in rep["unauthorized_attended_packages"]], [name], entry)
            # Only the exact directory name (surrounding blanks are stripped) approves it.
            for entry in (name, f"  {name}\t"):
                rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[entry])
                self.assertTrue(rep["ok"], rep)
                self.assertEqual([x["name"] for x in rep["approved_historical_attended"]], [name])
            # None / empty / non-string entries are tolerated and approve nothing.
            for allowed in (None, [], ("",), [None], [0], set()):
                rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=allowed)
                self.assertFalse(rep["ok"], allowed)

    def test_phase43_allow_attended_rejects_malformed_manifests(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-allow-manifest-") as td:
            root = Path(td)
            out_dir, name = self._boundary_out_dir(root)
            pkg = out_dir / name
            manifest = pkg / "DELIVERY_MANIFEST.json"
            bad_payloads: list[tuple[str, bytes]] = [
                ("empty_file", b""),
                ("blank", b"  \n\t "),
                ("empty_object", b"{}"),
                ("empty_list", b"[]"),
                ("non_empty_list", b'[{"signed": true}]'),
                ("string", b'"str"'),
                ("number", b"1"),
                ("null", b"null"),
                ("truncated", b'{"signed": tr'),
                ("not_json", b"signed=true"),
                ("invalid_utf8", b"\xff\xfe{\"signed\": true}\xc3\x28"),
                ("utf16_bom", '{"signed": true}'.encode("utf-16")),
                ("deeply_nested", b"[" * 200000 + b"]" * 200000),
            ]
            for label, payload in bad_payloads:
                manifest.write_bytes(payload)
                rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[name])
                self.assertFalse(rep["ok"], label)
                self.assertEqual(rep["approved_historical_attended"], [], label)
                self.assertTrue(
                    any("allowlisted_missing_valid_manifest" in f for f in rep["blocking_failures"]), (label, rep["blocking_failures"])
                )
            # A directory (or any non-regular file) named like the manifest is not a manifest either.
            manifest.unlink()
            manifest.mkdir()
            rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[name])
            self.assertFalse(rep["ok"])
            manifest.rmdir()
            # Another canonical manifest name can still carry a valid object.
            (pkg / "build.json").write_text(json.dumps({"built": 1}), encoding="utf-8")
            rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[name])
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["approved_historical_attended"][0]["manifest"], "build.json")
            # A malformed first manifest does not hide a valid later one, nor the reverse.
            manifest.write_bytes(b"[]")
            rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[name])
            self.assertEqual(rep["approved_historical_attended"][0]["manifest"], "build.json")

    def test_phase43_allow_attended_symlinks_cannot_forge_a_manifest(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-allow-symlink-") as td:
            root = Path(td)
            out_dir, name = self._boundary_out_dir(root)
            pkg = out_dir / name
            external = root / "external-valid.json"
            external.write_text(json.dumps({"signed": True}), encoding="utf-8")
            # 1) symlinked manifest pointing at a valid JSON outside the package
            (pkg / "DELIVERY_MANIFEST.json").symlink_to(external)
            rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[name])
            self.assertFalse(rep["ok"], rep)
            self.assertEqual(rep["approved_historical_attended"], [])
            self.assertTrue(any("allowlisted_missing_valid_manifest" in f for f in rep["blocking_failures"]))
            # 2) dangling symlink manifest
            (pkg / "DELIVERY_MANIFEST.json").unlink()
            (pkg / "DELIVERY_MANIFEST.json").symlink_to(root / "does-not-exist.json")
            self.assertFalse(self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[name])["ok"])
            # 3) symlinked package directory (the *-attended entry itself borrows another dir's manifest)
            (pkg / "DELIVERY_MANIFEST.json").unlink()
            pkg.rmdir()
            real_pkg = root / "real-package"
            real_pkg.mkdir()
            (real_pkg / "DELIVERY_MANIFEST.json").write_text(json.dumps({"signed": True}), encoding="utf-8")
            pkg.symlink_to(real_pkg, target_is_directory=True)
            rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[name])
            self.assertFalse(rep["ok"], rep)
            self.assertEqual(rep["approved_historical_attended"], [])
            # 4) a plain `*-attended.img` file can never be approved through the manifest allowlist
            pkg.unlink()
            img = out_dir / "delivery-20261220-v67-attended.img"
            img.write_bytes(b"\0" * 16)
            rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16", allowed_attended=[img.name])
            self.assertFalse(rep["ok"], rep)
            self.assertEqual([x["name"] for x in rep["unauthorized_attended_packages"]], [img.name])

    def test_phase43_unattended_substring_cannot_hide_an_attended_package(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-unattended-") as td:
            root = Path(td)
            out_dir = root / "out"
            out_dir.mkdir()
            for harmless in ("unattended-full-soak-1220", "run-v67-unattended", "v67_unattended_soak", "attendedness-v67"):
                (out_dir / harmless).mkdir()
            sneaky = "delivery-v67-unattended-attended"
            (out_dir / sneaky).mkdir()
            rep = self.mod.audit_out_dir(out_dir, freeze_since="2026-12-16")
            self.assertEqual([x["name"] for x in rep["unauthorized_attended_packages"]], [sneaky])
            self.assertFalse(rep["ok"])
    def test_phase44_poisoned_artifact_is_machine_fail_not_a_traceback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-poison-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            base = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
            self.assertEqual(base["machine_verdict"], "MACHINE_PASS", base["blocking_failures"])
            # a string where the crash triage report keeps its counters used to raise ValueError out of the audit
            (w1 / "crash-triage.json").write_text(
                json.dumps({"crash_count": "x", "blocking_crash_count": "y"}), encoding="utf-8"
            )
            rep = self.mod.audit_delivery_gate(wave_obs15_16=w1, wave_delivery=w2)
            self.assertEqual(rep["machine_verdict"], "MACHINE_FAIL")
            self.assertTrue(
                any(f.startswith("wave1_obs15_16:audit_internal_error:ValueError") for f in rep["blocking_failures"]),
                rep["blocking_failures"],
            )
            self.assertEqual(rep["waves"]["wave1_obs15_16"]["dir_name"], w1.name)
            self.assertFalse(rep["waves"]["wave1_obs15_16"]["ok"])
            # the healthy wave is still audited normally and the report still renders in both output formats
            self.assertTrue(rep["waves"]["wave2_delivery"]["ok"], rep["waves"]["wave2_delivery"]["blocking_failures"])
            self.assertIn("audit_internal_error", self.mod.format_audit_text(rep))
            json.dumps(rep)
            # and the CLI answers with a failing exit code and a parseable verdict, not rc=1 plus a traceback
            rc = self.mod.main(["--wave-obs15-16", str(w1), "--wave-delivery", str(w2), "--json"])
            self.assertEqual(rc, 1)


    def test_task45_wave_guard_composes_with_observability_and_allow_attended(self) -> None:
        """Host Task #45 interaction check: the #44 wave guard, the #36 observability fields and the #73 allowlist together."""
        with tempfile.TemporaryDirectory(prefix="zizhan-audit-t45-") as td:
            root = Path(td)
            w1 = _build_wave1(self.mod, root)
            w2 = _build_wave2(self.mod, root)
            klog_p = w2 / "klog-delivery-gate.txt"
            klog_p.write_text(
                klog_p.read_text(encoding="utf-8") + "ZizhanAudio HAL: cfsz query req=4096 reply=1024 pid=312\n", encoding="utf-8"
            )
            out_dir = root / "out"
            out_dir.mkdir()
            hist = "delivery-20261220-v67-v101-attended"
            (out_dir / hist).mkdir()
            (out_dir / hist / "DELIVERY_MANIFEST.json").write_text(json.dumps({"signed": True}), encoding="utf-8")
            kw = dict(wave_obs15_16=w1, wave_delivery=w2, out_dir=out_dir, allowed_attended=[hist])
            good = self.mod.audit_delivery_gate(**kw)
            self.assertEqual(good["machine_verdict"], "MACHINE_PASS", good["blocking_failures"])
            self.assertEqual(good["waves"]["wave2_delivery"]["cfsz_negotiation_hits"], 1)
            self.assertEqual([x["name"] for x in good["out_dir_audit"]["approved_historical_attended"]], [hist])
            # poison wave 1: only that wave fails (closed); wave 2 observability and the allowlist result are untouched
            (w1 / "crash-triage.json").write_text(json.dumps({"crash_count": "x"}), encoding="utf-8")
            bad = self.mod.audit_delivery_gate(**kw)
            self.assertEqual(bad["machine_verdict"], "MACHINE_FAIL")
            self.assertEqual(
                [f for f in bad["blocking_failures"] if not f.startswith("wave1_obs15_16:audit_internal_error:")], []
            )
            self.assertEqual(bad["waves"]["wave2_delivery"]["cfsz_negotiation_hits"], 1)
            self.assertEqual([x["name"] for x in bad["out_dir_audit"]["approved_historical_attended"]], [hist])
            w1r = bad["waves"]["wave1_obs15_16"]
            self.assertEqual(w1r["live_window_probe"], {"observed": False, "maps_diagnosis": "UNOBSERVED", "maps_live_peak_mib": None})
            self.assertEqual((w1r["cfsz_negotiation_hits"], w1r["cfsz_negotiation"]["klog_found"]), (0, False))
            self.assertEqual(bad["observability"]["cfsz_negotiation_hits_total"], 1)
            self.assertIn("wave1_obs15_16", bad["observability"]["waves"])
            # every output format renders the guarded wave without raising
            self.assertIn("audit_internal_error", self.mod.format_audit_text(bad))
            self.assertIn("audit_internal_error", self.mod.format_audit_markdown(bad))
            json.dumps(bad)


if __name__ == "__main__":
    unittest.main()
