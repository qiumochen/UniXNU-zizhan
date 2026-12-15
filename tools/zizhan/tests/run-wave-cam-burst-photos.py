#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-cam-burst-photos.py (Phase 73 DU-173 & DU-234)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-cam-burst-photos.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_cam_burst_photos_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_png(
    path: Path,
    width: int,
    height: int,
    bg: tuple[int, int, int],
    rect: tuple[int, int, int, int, tuple[int, int, int]] | None = None,
) -> None:
    """Create a valid 8-bit RGB PNG using stdlib only."""
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            if rect is not None and rect[0] <= x < rect[2] and rect[1] <= y < rect[3]:
                rows.extend(rect[4])
            else:
                rows.extend(bg)
    idat = zlib.compress(bytes(rows))
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def _healthy_cam_klog(*, video_fail: bool = False, album_err: bool = False, camera_oom: bool = False) -> str:
    lines = [
        "Darwin Kernel Version 24.6.0: arm64",
        "ZIZHAN_STOCK_CAMERA: READY lens=1 running=1",
    ]
    for i in range(1, 5):
        lines.append(f"Zizhan avcap18: PHOTO_EXIF ori=1 pos=1 lid=0 win_ori=3 bytes={95000 + i * 100}")
        lines.append(f"ZIZHAN_STOCK_CAMERA: PHOTO saved={95000 + i * 100}B lens=1 count={i} pending=0")
    lines.extend([
        "ZIZHAN_STOCK_CAMERA: MODE=video",
        "ZIZHAN_STOCK_CAMERA: VIDEO start seq=1 lens=1 codec=sw-mjpeg-lpcm-passthrough",
        "ZIZHAN_STOCK_CAMERA: VIDEO saved=2450120B frames=48 pcm_samples=168000 drift_ms=4 lens=1 codec=sw-mjpeg-lpcm-passthrough count=1",
        "ZIZHAN_STOCK_CAMERA: VIDEO start seq=2 lens=2 codec=sw-mjpeg-lpcm-passthrough",
        "ZIZHAN_STOCK_CAMERA: VIDEO saved=2180400B frames=44 pcm_samples=156480 drift_ms=-2 lens=2 codec=sw-mjpeg-lpcm-passthrough count=2",
        "ZIZHAN_STOCK_CAMERA: MODE=photo",
    ])
    for idx, lens in ((5, 2), (6, 2), (7, 4), (8, 1)):
        lines.append(f"Zizhan avcap18: PHOTO_EXIF ori=1 pos={lens} lid=0 win_ori=3 bytes={88000 + idx * 50}")
        lines.append(f"ZIZHAN_STOCK_CAMERA: PHOTO saved={88000 + idx * 50}B lens={lens} count={idx} pending=0")
    lines.append("ZIZHAN_STOCK_CAMERA: OPEN_PHOTOS requested saved=8 videos=2")
    if video_fail:
        lines.append("ZIZHAN_STOCK_CAMERA: VIDEO fail status=3 bytes=0 frames=0")
    if album_err:
        lines.append("ZIZHAN_STOCK_CAMERA: PHOTO album_save err (ok=7 err=1)")
    if camera_oom:
        lines.append("Camera[347]: Metal2Vulkan Out of memory (scoped)")
    return "\n".join(lines) + "\n"


class TestRunWaveCamBurstPhotos(unittest.TestCase):
    def test_silence_and_hygiene_invariants(self) -> None:
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in (
            "zizhancompat://audio",
            "zizhancompat://haptics",
            "zizhan_audio_attended",
            "/Users/",
        ):
            self.assertNotIn(forbidden, src)
        self.assertIn("--require-silent-bootargs", src)
        self.assertIn("return_to_android_from_ios", src)
        self.assertIn("--pre-reset-dwc3", src)

    def test_png_roi_and_lit_button_diff(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            p0 = Path(td) / "before.png"
            p1 = Path(td) / "after.png"
            p_blk = Path(td) / "black.png"
            _make_png(p0, 200, 200, (24, 24, 24))
            _make_png(p1, 200, 200, (24, 24, 24), rect=(170, 178, 192, 196, (60, 140, 250)))
            _make_png(p_blk, 200, 200, (0, 0, 0))

            a1 = mod.analyze_png(p1)
            self.assertTrue(a1["ok"])
            self.assertEqual(a1["width"], 200)
            self.assertFalse(mod.analyze_png(p_blk)["ok"])

            hit = mod.detect_lit_button_in_diff(p0, p1, roi_norm=(0.5, 0.85, 0.99, 0.99))
            self.assertTrue(hit["found"])
            self.assertGreaterEqual(hit["cx"], 168)
            self.assertLessEqual(hit["cx"], 194)
            self.assertGreaterEqual(hit["cy"], 176)
            self.assertLessEqual(hit["cy"], 196)

    def test_klog_parser_and_tkhd_derivation(self) -> None:
        mod = _load_mod()
        stats = mod.analyze_cam_burst_klog(_healthy_cam_klog(camera_oom=True))
        self.assertEqual(stats["camera_ready_count"], 1)
        self.assertEqual(stats["photo_saved_count"], 8)
        self.assertEqual(stats["video_saved_count"], 2)
        self.assertEqual(stats["mixed_burst_total"], 10)
        self.assertEqual(stats["rear_dual_track_videos"], 1)
        self.assertEqual(stats["front_dual_track_videos"], 1)
        self.assertEqual(stats["photo_lenses_seen"], [1, 2, 4])
        self.assertEqual(stats["photo_exif_count"], 8)
        self.assertFalse(stats["tkhd_explicit_in_klog"])
        self.assertEqual(stats["derived_tkhd_spec"]["rear_1x"]["rot_deg"], 0)
        self.assertEqual(stats["derived_tkhd_spec"]["front_imx596"]["tkhd_mirror"], 0)
        self.assertEqual(stats["camera_oom_count"], 1)

    def test_mock_session_full_pass_and_failure_gates(self) -> None:
        mod = _load_mod()

        def _run_mock(klog_text: str, *, allow_recover: bool = True, health_rc: int = 0):
            calls: list[tuple[str, ...]] = []

            def _zctl(host: str, *args: str, timeout: float = 30.0):
                calls.append(tuple(args))
                cmd = args[0]
                if cmd == "shot":
                    out_p = Path(args[args.index("-o") + 1])
                    if "01-cam-initial" in out_p.name:
                        _make_png(out_p, 108, 96, (20, 20, 20))
                    elif "02-cam-after-photo1" in out_p.name:
                        # Update thumbnail ROI so thumb_updated=True
                        _make_png(out_p, 108, 96, (20, 20, 20), rect=(41, 87, 48, 94, (220, 180, 90)))
                    elif "12-photos-2-selected" in out_p.name:
                        _make_png(out_p, 108, 96, (30, 30, 30), rect=(95, 86, 106, 94, (80, 150, 255)))
                    else:
                        _make_png(out_p, 108, 96, (30, 30, 30))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "health":
                    crashes = 0 if health_rc == 0 else 1
                    return SimpleNamespace(returncode=health_rc, stdout=f"Crashes: {crashes}\n", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=klog_text, stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            def _ocr(path: Path) -> list[dict]:
                n = path.name
                if n == "10-photos-via-thumb.png":
                    return [
                        {"text": "照片", "cx": 77, "cy": 41},
                        {"text": "31个项目", "cx": 94, "cy": 73},
                        {"text": "选择", "cx": 989, "cy": 42},
                        {"text": "最近的日子", "cx": 97, "cy": 562},
                        {"text": "0:03", "cx": 668, "cy": 515},
                        {"text": "0:04", "cx": 767, "cy": 515},
                    ]
                if n == "11-photos-select-mode.png":
                    return [{"text": "取消", "cx": 989, "cy": 42}]
                if n == "12-photos-2-selected.png":
                    return [{"text": "已选择2个项目", "cx": 540, "cy": 910}, {"text": "取消", "cx": 989, "cy": 42}]
                if n == "13-photos-delete-sheet.png":
                    return [{"text": "删除2个项目", "cx": 540, "cy": 820}]
                if n == "14-photos-after-delete.png":
                    return [{"text": "29个项目", "cx": 94, "cy": 73}, {"text": "照片", "cx": 77, "cy": 41}]
                if n == "15-photos-sidebar.png":
                    return [{"text": "照片", "cx": 120, "cy": 120}, {"text": "最近删除", "cx": 120, "cy": 640}]
                if n == "16-photos-recently-deleted.png":
                    return [{"text": "最近删除", "cx": 420, "cy": 42}, {"text": "选择", "cx": 989, "cy": 42}]
                if n == "17-recently-deleted-select.png":
                    return [{"text": "全部恢复", "cx": 950, "cy": 910}] if allow_recover else []
                if n == "18-recently-deleted-recover-confirm.png":
                    return [{"text": "恢复2个项目", "cx": 540, "cy": 820}]
                if n == "20-photos-after-recover.png":
                    cnt = "31个项目" if allow_recover else "29个项目"
                    return [
                        {"text": cnt, "cx": 94, "cy": 73},
                        {"text": "0:03", "cx": 668, "cy": 515},
                        {"text": "0:04", "cx": 767, "cy": 515},
                    ]
                return []

            with tempfile.TemporaryDirectory() as td:
                _, rep = mod.run_cam_burst_photos_session(
                    host="127.0.0.1",
                    out_dir=Path(td),
                    zctl_fn=_zctl,
                    ocr_fn=_ocr,
                    sleep_fn=lambda _s: None,
                    settle_scale=0.0,
                )
            return rep, calls

        rep_ok, _ = _run_mock(_healthy_cam_klog())
        v = rep_ok["cam_burst_verdict"]
        self.assertTrue(v["ok"], v)
        self.assertTrue(v["du173_full_ok"])
        self.assertTrue(v["du234_ok"])
        self.assertEqual(rep_ok["photos"]["item_count_before"], 31)
        self.assertEqual(rep_ok["photos"]["item_count_after_delete"], 29)
        self.assertEqual(rep_ok["photos"]["item_count_after_recover"], 31)

        rep_norec, _ = _run_mock(_healthy_cam_klog(), allow_recover=False)
        self.assertFalse(rep_norec["cam_burst_verdict"]["ok"])
        self.assertTrue(rep_norec["cam_burst_verdict"]["du173_burst_only_ok"])
        self.assertTrue(rep_norec["cam_burst_verdict"]["du234_ok"])
        self.assertFalse(rep_norec["cam_burst_verdict"]["checks"]["du173_photos_recover_ok"])

        rep_vfail, _ = _run_mock(_healthy_cam_klog(video_fail=True))
        self.assertFalse(rep_vfail["cam_burst_verdict"]["du234_ok"])

        rep_crash, _ = _run_mock(_healthy_cam_klog(), health_rc=1)
        self.assertFalse(rep_crash["cam_burst_verdict"]["checks"]["zero_redline_and_zero_crash_ok"])

        # Phase 74: non-blocking analyticsd telemetry_bg crashes (ui_core=0, health_rc=0, doctor PASS)
        # must NOT false-fail zero_redline_and_zero_crash_ok, while ui_core>0 MUST fail.
        v_tel = mod.evaluate_cam_burst_verdict(
            klog_stats=mod.analyze_cam_burst_klog(_healthy_cam_klog()),
            thumb_updated=True,
            photos_report={"photos_opened": True, "delete_confirmed": True, "recover_confirmed": True},
            health_rc=0,
            health_text="Crashes: 3\nDaemon split:  ui_core=0 telemetry_bg=3 (non-blocking)\n",
            doctor_report={"verdict": "PASS", "redlines": {"total_redline_hits": 0}},
        )
        self.assertTrue(v_tel["ok"], v_tel)
        self.assertEqual(v_tel["ui_core_crashes"], 0)
        self.assertEqual(v_tel["telemetry_bg_crashes"], 3)

        v_core = mod.evaluate_cam_burst_verdict(
            klog_stats=mod.analyze_cam_burst_klog(_healthy_cam_klog()),
            thumb_updated=True,
            photos_report={"photos_opened": True, "delete_confirmed": True, "recover_confirmed": True},
            health_rc=0,
            health_text="Crashes: 4\nDaemon split:  ui_core=1 telemetry_bg=3 (non-blocking)\n",
            doctor_report={"verdict": "PASS", "redlines": {"total_redline_hits": 0}},
        )
        self.assertFalse(v_core["ok"])
        self.assertFalse(v_core["checks"]["zero_redline_and_zero_crash_ok"])

    def test_phase75_delete_popover_and_sidebar_open_guards(self) -> None:
        mod = _load_mod()
        # Real Phase 75 13-photos-delete-sheet.png OCR items: descriptive text sits above the red button
        del_sheet_ocr = [
            {"text": "51个项目", "cx": 374, "cy": 74},
            {"text": "更多项目", "cx": 56, "cy": 842},
            {"text": "已隐藏", "cx": 88, "cy": 929},
            {"text": "这些视频将从图库中删除。", "cx": 863, "cy": 791},
            {"text": "它们将在“最近", "cx": 985, "cy": 789},
            {"text": "删除”中保留30天。", "cx": 909, "cy": 807},
            {"text": "删除2个视频", "cx": 908, "cy": 858},
            {"text": "已选择2个视频", "cx": 699, "cy": 914},
        ]
        hit = mod.find_confirm_action_target(del_sheet_ocr, action="delete", y_min=100)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["text"], "删除2个视频")
        self.assertEqual((hit["cx"], hit["cy"]), (908, 858))
        # parse_photos_item_count must return 51 and ignore bottom '已选择2个视频' / '删除2个视频'
        self.assertEqual(mod.parse_photos_item_count(del_sheet_ocr), 51)
        self.assertIsNone(mod.parse_photos_item_count([
            {"text": "删除2个视频", "cx": 908, "cy": 858},
            {"text": "已选择2个视频", "cx": 699, "cy": 914},
        ]))
        # Sidebar already open must be detected so runner does not collapse it
        self.assertTrue(mod.is_photos_sidebar_visible(del_sheet_ocr))
        self.assertFalse(mod.is_photos_sidebar_visible([
            {"text": "图库", "cx": 97, "cy": 42},
            {"text": "51个项目", "cx": 94, "cy": 73},
        ]))

        # Full mock with sidebar already open on 10b/11/14 (no sidebar toggle tap) & real popover text
        taps: list[tuple[str, ...]] = []

        def _zctl(host: str, *args: str, timeout: float = 30.0):
            if args[0] == "tap":
                taps.append(args)
            if args[0] == "shot":
                out_p = Path(args[args.index("-o") + 1])
                if "01-cam-initial" in out_p.name:
                    _make_png(out_p, 108, 96, (20, 20, 20))
                elif "02-cam-after-photo1" in out_p.name:
                    _make_png(out_p, 108, 96, (20, 20, 20), rect=(41, 87, 48, 94, (220, 180, 90)))
                elif "12-photos-2-selected" in out_p.name:
                    _make_png(out_p, 108, 96, (30, 30, 30), rect=(95, 86, 106, 94, (80, 150, 255)))
                elif "13-photos-delete-sheet" in out_p.name:
                    _make_png(out_p, 108, 96, (30, 30, 30), rect=(75, 75, 104, 88, (220, 50, 50)))
                else:
                    _make_png(out_p, 108, 96, (30, 30, 30))
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "health":
                return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split:  ui_core=0 telemetry_bg=0\n", stderr="")
            if args[0] == "log":
                return SimpleNamespace(returncode=0, stdout=_healthy_cam_klog(), stderr="")
            return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

        def _ocr(path: Path) -> list[dict]:
            n = path.name
            if n == "10-photos-via-thumb.png":
                # No item count on initial Photos page, sidebar visible
                return [
                    {"text": "照片", "cx": 375, "cy": 42},
                    {"text": "更多项目", "cx": 56, "cy": 842},
                    {"text": "已隐藏", "cx": 88, "cy": 929},
                ]
            if n == "11-photos-select-mode.png":
                return [
                    {"text": "51个项目", "cx": 374, "cy": 74},
                    {"text": "取消", "cx": 1026, "cy": 41},
                    {"text": "0:04", "cx": 569, "cy": 554},
                    {"text": "0:04", "cx": 667, "cy": 554},
                ]
            if n == "12-photos-2-selected.png":
                return [
                    {"text": "51个项目", "cx": 374, "cy": 74},
                    {"text": "取消", "cx": 1026, "cy": 41},
                    {"text": "已选择2个视频", "cx": 699, "cy": 914},
                ]
            if n == "13-photos-delete-sheet.png":
                return del_sheet_ocr
            if n == "14-photos-after-delete.png":
                return [
                    {"text": "49个项目", "cx": 374, "cy": 74},
                    {"text": "更多项目", "cx": 56, "cy": 842},
                    {"text": "已隐藏", "cx": 88, "cy": 929},
                ]
            if n == "15b-photos-sidebar-scrolled.png":
                return [
                    {"text": "更多项目", "cx": 56, "cy": 540},
                    {"text": "最近删除", "cx": 94, "cy": 660},
                ]
            if n == "16-photos-recently-deleted.png":
                return [{"text": "最近删除", "cx": 420, "cy": 42}, {"text": "选择", "cx": 989, "cy": 42}]
            if n == "17-recently-deleted-select.png":
                return [{"text": "全部恢复", "cx": 950, "cy": 910}]
            if n == "18-recently-deleted-recover-confirm.png":
                return [{"text": "恢复2个视频", "cx": 908, "cy": 858}]
            if n == "20-photos-after-recover.png":
                return [{"text": "51个项目", "cx": 374, "cy": 74}]
            return []

        with tempfile.TemporaryDirectory() as td:
            _, rep = mod.run_cam_burst_photos_session(
                host="127.0.0.1",
                out_dir=Path(td),
                zctl_fn=_zctl,
                ocr_fn=_ocr,
                sleep_fn=lambda _s: None,
                settle_scale=0.0,
            )
        self.assertTrue(rep["cam_burst_verdict"]["ok"], rep["cam_burst_verdict"])
        self.assertEqual(rep["photos"]["item_count_before"], 51)
        self.assertEqual(rep["photos"]["item_count_after_delete"], 49)
        self.assertEqual(rep["photos"]["item_count_after_recover"], 51)
        # Confirm we tapped the real red button (908, 858), NOT descriptive text (863, 791)
        self.assertTrue(any(t[1:3] == ("908", "858") for t in taps), taps)
        self.assertFalse(any(t[1:3] == ("863", "791") for t in taps), taps)
        # Confirm we did NOT tap sidebar toggle (38, 40) since sidebar was already open
        self.assertFalse(any(t[1:3] == ("38", "40") for t in taps), taps)

    def test_phase77_settings_passcode_unlock_and_idempotency(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            p_on = Path(td) / "sw_on.png"
            p_off = Path(td) / "sw_off.png"
            _make_png(p_on, 1080, 958, (24, 24, 24), rect=(940, 405, 1000, 435, (48, 209, 88)))
            _make_png(p_off, 1080, 958, (24, 24, 24), rect=(940, 405, 1000, 435, (90, 90, 95)))

            st_on = mod.detect_settings_switch_state(p_on, 420)
            self.assertTrue(st_on["ok"])
            self.assertTrue(st_on["is_on"])
            self.assertGreaterEqual(st_on["cx"], 940)
            self.assertLessEqual(st_on["cx"], 1000)

            st_off = mod.detect_settings_switch_state(p_off, 420)
            self.assertTrue(st_off["ok"])
            self.assertFalse(st_off["is_on"])

        # End-to-end mock: Recently Deleted starts locked -> Settings disables '使用密码' -> Photos recovers +2
        def _run_unlock_case(*, switch_initially_on: bool, auth_blocks: bool):
            taps: list[tuple[str, ...]] = []
            opens: list[str] = []

            def _zctl(host: str, *args: str, timeout: float = 30.0):
                if args[0] == "tap":
                    taps.append(args)
                elif args[0] == "open":
                    opens.append(args[1])
                if args[0] == "shot":
                    out_p = Path(args[args.index("-o") + 1])
                    if "01-cam-initial" in out_p.name:
                        _make_png(out_p, 108, 96, (20, 20, 20))
                    elif "02-cam-after-photo1" in out_p.name:
                        _make_png(out_p, 108, 96, (20, 20, 20), rect=(41, 87, 48, 94, (220, 180, 90)))
                    elif "12-photos-2-selected" in out_p.name:
                        _make_png(out_p, 108, 96, (30, 30, 30), rect=(95, 86, 106, 94, (80, 150, 255)))
                    elif "13-photos-delete-sheet" in out_p.name:
                        _make_png(out_p, 108, 96, (30, 30, 30), rect=(75, 75, 104, 88, (220, 50, 50)))
                    elif "16s1-settings-photos-direct" in out_p.name:
                        if switch_initially_on:
                            _make_png(out_p, 1080, 958, (24, 24, 24), rect=(940, 405, 1000, 435, (48, 209, 88)))
                        else:
                            _make_png(out_p, 1080, 958, (24, 24, 24), rect=(940, 405, 1000, 435, (90, 90, 95)))
                    elif "16s6-settings-photos-after-toggle" in out_p.name:
                        if auth_blocks:
                            _make_png(out_p, 1080, 958, (24, 24, 24), rect=(940, 405, 1000, 435, (48, 209, 88)))
                        else:
                            _make_png(out_p, 1080, 958, (24, 24, 24), rect=(940, 405, 1000, 435, (90, 90, 95)))
                    else:
                        _make_png(out_p, 108, 96, (30, 30, 30))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if args[0] == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split:  ui_core=0 telemetry_bg=0\n", stderr="")
                if args[0] == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_cam_klog(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            def _ocr(path: Path) -> list[dict]:
                n = path.name
                if n == "10-photos-via-thumb.png":
                    return [{"text": "照片", "cx": 375, "cy": 42}, {"text": "62个项目", "cx": 374, "cy": 74}, {"text": "更多项目", "cx": 56, "cy": 842}]
                if n == "11-photos-select-mode.png":
                    return [{"text": "62个项目", "cx": 374, "cy": 74}, {"text": "取消", "cx": 1026, "cy": 41}, {"text": "0:04", "cx": 569, "cy": 554}, {"text": "0:04", "cx": 667, "cy": 554}]
                if n == "12-photos-2-selected.png":
                    return [{"text": "62个项目", "cx": 374, "cy": 74}, {"text": "取消", "cx": 1026, "cy": 41}, {"text": "已选择2个视频", "cx": 699, "cy": 914}]
                if n == "13-photos-delete-sheet.png":
                    return [{"text": "62个项目", "cx": 374, "cy": 74}, {"text": "删除2个视频", "cx": 908, "cy": 858}]
                if n == "14-photos-after-delete.png":
                    return [{"text": "60个项目", "cx": 374, "cy": 74}, {"text": "更多项目", "cx": 56, "cy": 842}]
                if n == "15b-photos-sidebar-scrolled.png":
                    return [{"text": "更多项目", "cx": 56, "cy": 440}, {"text": "最近删除", "cx": 94, "cy": 560}]
                if n in ("16-photos-recently-deleted.png", "16b-recently-deleted-unlocked.png"):
                    return [
                        {"text": "最近删除", "cx": 94, "cy": 560},
                        {"text": "输入密码查看此相簿", "cx": 699, "cy": 510},
                        {"text": "查看相簿", "cx": 699, "cy": 560},
                    ]
                if n == "16s1-settings-photos-direct.png":
                    return [
                        {"text": "照片", "cx": 650, "cy": 44},
                        {"text": "显示“已隐藏”相簿", "cx": 480, "cy": 360},
                        {"text": "使用密码", "cx": 440, "cy": 420},
                    ]
                if n == "16s6-settings-photos-after-toggle.png":
                    if auth_blocks:
                        return [
                            {"text": "使用密码", "cx": 440, "cy": 420},
                            {"text": "输入密码", "cx": 540, "cy": 380},
                            {"text": "取消", "cx": 540, "cy": 600},
                        ]
                    return [{"text": "使用密码", "cx": 440, "cy": 420}]
                if n == "16c-photos-after-settings-unlock.png":
                    if auth_blocks:
                        return [
                            {"text": "最近删除", "cx": 94, "cy": 560},
                            {"text": "输入密码查看此相簿", "cx": 699, "cy": 510},
                        ]
                    return [
                        {"text": "最近删除", "cx": 94, "cy": 560},
                        {"text": "个人收藏", "cx": 94, "cy": 480},
                        {"text": "输入密码查看此相簿", "cx": 699, "cy": 510},
                    ]
                if n == "16d-recently-deleted-refreshed.png":
                    return [
                        {"text": "最近删除", "cx": 380, "cy": 42},
                        {"text": "选择", "cx": 1000, "cy": 42},
                    ]
                if n == "17-recently-deleted-select.png":
                    return [{"text": "全部恢复", "cx": 950, "cy": 910}]
                if n == "18-recently-deleted-recover-confirm.png":
                    return [{"text": "恢复2个视频", "cx": 908, "cy": 858}]
                if n == "19b-photos-sidebar-top.png":
                    return [{"text": "照片", "cx": 77, "cy": 94}]
                if n == "20-photos-after-recover.png":
                    cnt = "60个项目" if auth_blocks else "62个项目"
                    return [{"text": cnt, "cx": 374, "cy": 74}]
                return []

            with tempfile.TemporaryDirectory() as td:
                _, rep = mod.run_cam_burst_photos_session(
                    host="127.0.0.1",
                    out_dir=Path(td),
                    zctl_fn=_zctl,
                    ocr_fn=_ocr,
                    sleep_fn=lambda _s: None,
                    settle_scale=0.0,
                )
            return rep, taps, opens

        # Case 1: ON -> toggled OFF -> unlocked -> recovered 60 -> 62
        rep_ok, taps_ok, opens_ok = _run_unlock_case(switch_initially_on=True, auth_blocks=False)
        self.assertIn("pane:PHOTOS", opens_ok)
        su = rep_ok["photos"]["settings_passcode_unlock"]
        self.assertTrue(su["opened_photos_settings"])
        self.assertTrue(su["initial_is_on"])
        self.assertTrue(su["toggled"])
        self.assertFalse(su["final_is_on"])
        self.assertTrue(su["disabled_ok"])
        self.assertFalse(su["blocked_by_auth"])
        self.assertTrue(rep_ok["cam_burst_verdict"]["du173_full_ok"], rep_ok["cam_burst_verdict"])
        self.assertEqual(rep_ok["photos"]["item_count_after_recover"], 62)

        # Case 2: Already OFF -> idempotent (not toggled)
        rep_idem, _, _ = _run_unlock_case(switch_initially_on=False, auth_blocks=False)
        su_idem = rep_idem["photos"]["settings_passcode_unlock"]
        self.assertFalse(su_idem["initial_is_on"])
        self.assertFalse(su_idem["toggled"])
        self.assertTrue(su_idem["disabled_ok"])

        # Case 3: Auth prompt blocks toggle -> honestly recorded, no false-positive recover
        rep_blk, _, _ = _run_unlock_case(switch_initially_on=True, auth_blocks=True)
        su_blk = rep_blk["photos"]["settings_passcode_unlock"]
        self.assertTrue(su_blk["blocked_by_auth"])
        self.assertFalse(su_blk["disabled_ok"])
        self.assertFalse(rep_blk["cam_burst_verdict"]["checks"]["du173_photos_recover_ok"])

        # Case 4: Real Phase 77 Settings -> Apps right-detail-pane navigation (sidebar 'App' -> index 'Z' -> right pane '照片')
        taps_p77: list[tuple[int, int]] = []
        swipes_p77: list[tuple[int, int, int, int]] = []

        with tempfile.TemporaryDirectory() as td:
            p_on = Path(td) / "sw_on.png"
            p_off = Path(td) / "sw_off.png"
            _make_png(p_on, 1080, 958, (24, 24, 24), rect=(940, 405, 1000, 435, (48, 209, 88)))
            _make_png(p_off, 1080, 958, (24, 24, 24), rect=(940, 405, 1000, 435, (90, 90, 95)))

            def _cap_p77(name: str, *, run_ocr: bool = False):
                if name == "16s1-settings-photos-direct.png":
                    return p_off, {"valid_png": True}, [{"text": "设置", "cx": 187, "cy": 47}, {"text": "App", "cx": 91, "cy": 894}]
                if name == "16s3-settings-apps-list.png":
                    return p_off, {"valid_png": True}, [
                        {"text": "设置", "cx": 187, "cy": 47},
                        {"text": "App", "cx": 728, "cy": 47},
                        {"text": "默认 App", "cx": 492, "cy": 128},
                        {"text": "M", "cx": 1065, "cy": 477},
                    ]
                if name == "16s3a-settings-apps-index-jump.png":
                    return p_off, {"valid_png": True}, [{"text": "照片", "cx": 492, "cy": 612}]
                if name == "16s4-settings-photos-pane.png":
                    return p_on, {"valid_png": True}, [{"text": "显示“已隐藏”相簿", "cx": 480, "cy": 360}, {"text": "使用密码", "cx": 440, "cy": 420}]
                if name == "16s6-settings-photos-after-toggle.png":
                    return p_off, {"valid_png": True}, [{"text": "使用密码", "cx": 440, "cy": 420}]
                return p_off, {"valid_png": True}, []

            res_p77 = mod.disable_photos_passcode_lock_via_settings(
                host="127.0.0.1",
                cap_fn=_cap_p77,
                tap_fn=lambda x, y: taps_p77.append((x, y)),
                swipe_fn=lambda x0, y0, x1, y1, _ms: swipes_p77.append((x0, y0, x1, y1)),
                zctl_fn=lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="OK", stderr=""),
                slp_fn=lambda _s: None,
            )
        self.assertTrue(res_p77["opened_photos_settings"], res_p77)
        self.assertTrue(res_p77["disabled_ok"], res_p77)
        self.assertIn((91, 894), taps_p77)
        self.assertIn((1065, 790), taps_p77)
        self.assertIn((492, 612), taps_p77)


if __name__ == "__main__":
    unittest.main()
