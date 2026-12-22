#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-cam-orient4-avmux3m.py (UAT-26/27)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import threading
from types import SimpleNamespace
import unittest
import urllib.parse
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-cam-orient4-avmux3m.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_cam_orient4_avmux3m_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_png_bytes(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for _y in range(height):
        rows.append(0)
        rows.extend(bytes(rgb) * width)
    idat = zlib.compress(bytes(rows))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_fake_boot_image(
    root: Path,
    *,
    name: str = "cam-avmux-silent-test",
    toml_args: str = "-v keepsyms=1 cpus=8 pong_gpu_pool_mib=1536 pong_autoreset=420",
    chosen_args: str = "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
) -> Path:
    img_dir = root / name
    stage_dir = img_dir / "stage/EFI/UniXNU"
    stage_dir.mkdir(parents=True, exist_ok=True)
    img = img_dir / "pong-xnu-initial.img"
    img.write_bytes(b"ANDROID!FAKEBOOTIMAGE")
    (stage_dir / "unixnu.toml").write_text(f'args = "{toml_args}"\n', encoding="utf-8")
    (root / f"{name}.chosen-bootargs.txt").write_text(chosen_args + "\0", encoding="utf-8")
    return img


class _MockCamDevice:
    def __init__(
        self,
        *,
        drift_ms: float = 1.5,
        tkhd_rot: int = 90,
        mem_leak: bool = False,
        omit_exif_ori: int | None = None,
        bo_fell_back: int = 0,
        emit_orient_status: bool = False,
        orient_lag_polls: int = 0,
        photos_ori1_black_first: bool = False,
        emit_auto_stop: bool = False,
        segment_auto_stop_s: float | None = None,
        segment_drifts_ms: list[float] | None = None,
        clock_ref: list[float] | None = None,
    ) -> None:
        self.drift_ms = drift_ms
        self.tkhd_rot = tkhd_rot
        self.mem_leak = mem_leak
        self.omit_exif_ori = omit_exif_ori
        self.bo_fell_back = bo_fell_back
        self.emit_orient_status = emit_orient_status
        self.orient_lag_polls = orient_lag_polls
        self.photos_ori1_black_first = photos_ori1_black_first
        self.emit_auto_stop = emit_auto_stop
        self.segment_auto_stop_s = segment_auto_stop_s
        self.segment_drifts_ms = list(segment_drifts_ms) if segment_drifts_ms is not None else None
        self.clock_ref = clock_ref
        self.lock = threading.Lock()
        self.cur_ori = 4
        self.prev_ori = 4
        self.orient_poll_count_for_ori = 0
        self.in_video_mode = False
        self.recording = False
        self.auto_stopped = False
        self.rec_seg_start_t = 0.0
        self.seg_saved_count = 0
        self.mem_tick = 0
        self.video_shutter_taps = 0
        self.opened_targets: list[str] = []
        self.opened_timestamps: list[tuple[str, float]] = []
        self.taps: list[tuple[int, int]] = []
        self.shot_count = 0
        self.ori1_photos_shots = 0
        self.in_photos = False
        self.klog_lines: list[str] = [
            "Darwin Kernel Version 24.6.0: arm64",
            "Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages",
            "PongWifi: runtime link=up ip=10.0.0.42",
            f"PONG GPU BO: m2 120 x 140 us (max 1800); pool 1536 MiB, in use 480 peak 640, pooled +120 fell back +{bo_fell_back}, scattered +0",
            "PONG ZC: frames=1400 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
        ]
        self.srv: ThreadingHTTPServer | None = None
        self.port = 0

    def _klog_bytes(self) -> bytes:
        with self.lock:
            return ("\n".join(self.klog_lines) + "\n").encode("utf-8")

    def start(self) -> None:
        dev = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path in ("/api/status", "/health"):
                    with dev.lock:
                        dev.mem_tick += 1
                        used_mib = 510 + (dev.mem_tick * 15 if dev.mem_leak else (dev.mem_tick % 2))
                        now_clk = float(dev.clock_ref[0]) if dev.clock_ref is not None else 0.0
                        if (
                            dev.segment_auto_stop_s is not None
                            and dev.recording
                            and (now_clk - dev.rec_seg_start_t) >= dev.segment_auto_stop_s
                        ):
                            dev.recording = False
                            dev.seg_saved_count += 1
                            seg_drift = (
                                dev.segment_drifts_ms[min(dev.seg_saved_count - 1, len(dev.segment_drifts_ms) - 1)]
                                if dev.segment_drifts_ms
                                else dev.drift_ms
                            )
                            dev.klog_lines.append(
                                "ZIZHAN_STOCK_CAMERA: VIDEO auto-stop reason=3 frames=900 elapsed_ms=60012 free_mib=8192"
                            )
                            dev.klog_lines.append(
                                f"ZIZHAN_STOCK_CAMERA: VIDEO saved=2457600B frames=900 pcm_samples=2880000 "
                                f"drift_ms={seg_drift} lens=1 codec=sw-mjpeg-lpcm-passthrough count={dev.seg_saved_count}"
                            )
                        elif dev.emit_auto_stop and dev.recording and not dev.auto_stopped and dev.mem_tick >= 3:
                            dev.auto_stopped = True
                            dev.recording = False
                            dev.seg_saved_count += 1
                            dev.klog_lines.append(
                                "ZIZHAN_STOCK_CAMERA: VIDEO auto-stop reason=3 frames=900 elapsed_ms=60012 free_mib=8192"
                            )
                            dev.klog_lines.append(
                                f"ZIZHAN_STOCK_CAMERA: VIDEO saved=2457600B frames=900 pcm_samples=2880000 "
                                f"drift_ms={dev.drift_ms} lens=1 codec=sw-mjpeg-lpcm-passthrough count={dev.seg_saved_count}"
                            )
                    klen = len(dev._klog_bytes())
                    body = json.dumps(
                        {
                            "ok": True,
                            "uptime_ms": 95000,
                            "klog_total_bytes": klen,
                            "autoreset_rem_s": 320,
                            "inner_display_pwr": 1,
                            "mem_used_mib": used_mib,
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/api/klog":
                    since = int((qs.get("since") or ["0"])[0])
                    raw = dev._klog_bytes()
                    chunk = raw[since:] if since < len(raw) else b""
                    self.send_response(200)
                    self.send_header("X-Zizhan-Next-Seq", str(len(raw)))
                    self.send_header("X-Zizhan-Total-Seq", str(len(raw)))
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                if parsed.path == "/api/screenshot":
                    with dev.lock:
                        dev.shot_count += 1
                        rgb = (60, 120, 180)
                        if dev.photos_ori1_black_first and dev.in_photos and dev.cur_ori == 1:
                            dev.ori1_photos_shots += 1
                            if dev.ori1_photos_shots == 1:
                                rgb = (0, 0, 0)
                    png = _make_png_bytes(108, 96, rgb)
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path == "/api/input":
                    op = (qs.get("op") or [""])[0]
                    with dev.lock:
                        if op == "accel":
                            ax = int((qs.get("x") or ["0"])[0])
                            ay = int((qs.get("y") or ["0"])[0])
                            dev.prev_ori = dev.cur_ori
                            dev.orient_poll_count_for_ori = 0
                            if ax > 0:
                                dev.cur_ori = 1
                            elif ax < 0:
                                dev.cur_ori = 2
                            elif ay < 0:
                                dev.cur_ori = 3
                            elif ay > 0:
                                dev.cur_ori = 4
                        elif op == "tap":
                            tx = int((qs.get("x") or ["0"])[0]) // 2
                            ty = int((qs.get("y") or ["0"])[0]) // 2
                            dev.taps.append((tx, ty))
                            expected_shutter = {
                                1: (540, 904),
                                2: (540, 54),
                                3: (54, 479),
                                4: (1026, 479),
                            }
                            if (tx, ty) == (639, 884) and dev.cur_ori == 1:
                                dev.in_video_mode = not dev.in_video_mode
                                dev.klog_lines.append(
                                    f"ZIZHAN_STOCK_CAMERA: MODE={'video' if dev.in_video_mode else 'photo'}"
                                )
                            elif dev.in_video_mode and (tx, ty) == (540, 904):
                                dev.video_shutter_taps += 1
                                if not dev.recording:
                                    dev.recording = True
                                    dev.rec_seg_start_t = float(dev.clock_ref[0]) if dev.clock_ref is not None else 0.0
                                    dev.klog_lines.append(
                                        f"ZIZHAN_STOCK_CAMERA: VIDEO start seq={dev.seg_saved_count + 1} lens=1 codec=sw-mjpeg-lpcm-passthrough"
                                    )
                                    dev.klog_lines.append(
                                        f"ZIZHAN_STOCK_CAMERA: VIDEO tkhd rot={dev.tkhd_rot} mirror=0 lid=0 win_ori=1 lens=1"
                                    )
                                else:
                                    dev.recording = False
                                    dev.seg_saved_count += 1
                                    seg_drift = (
                                        dev.segment_drifts_ms[min(dev.seg_saved_count - 1, len(dev.segment_drifts_ms) - 1)]
                                        if dev.segment_drifts_ms
                                        else dev.drift_ms
                                    )
                                    dev.klog_lines.append(
                                        f"ZIZHAN_STOCK_CAMERA: VIDEO saved=2457600B frames=900 pcm_samples=2880000 "
                                        f"drift_ms={seg_drift} lens=1 codec=sw-mjpeg-lpcm-passthrough count={dev.seg_saved_count}"
                                    )
                            elif not dev.in_video_mode and (tx, ty) == expected_shutter.get(dev.cur_ori):
                                ori = dev.cur_ori
                                if dev.omit_exif_ori != ori:
                                    dev.klog_lines.append(
                                        f"Zizhan avcap18: PHOTO_EXIF ori=1 pos=0 lid=0 win_ori={ori} bytes=412000"
                                    )
                                dev.klog_lines.append(
                                    f"ZIZHAN_STOCK_CAMERA: PHOTO saved=412000B lens=1 count={ori} pending=0"
                                )
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path in ("/api/keepalive", "/api/open"):
                    if parsed.path == "/api/open":
                        target = (qs.get("target") or [""])[0]
                        with dev.lock:
                            dev.opened_targets.append(target)
                            if dev.clock_ref is not None:
                                dev.opened_timestamps.append((target, float(dev.clock_ref[0])))
                            if target == "bundle:com.apple.mobileslideshow":
                                dev.in_photos = True
                            elif target == "bundle:com.apple.camera":
                                dev.in_photos = False
                            elif target == "orient-status" and dev.emit_orient_status:
                                dev.orient_poll_count_for_ori += 1
                                reported_ori = (
                                    dev.prev_ori
                                    if dev.orient_poll_count_for_ori <= dev.orient_lag_polls
                                    else dev.cur_ori
                                )
                                dev.klog_lines.append(
                                    f"Zizhan scene18: orient-status locked=0 lock_ori=0 active_ori={reported_ori} cc_state=0"
                                )
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.srv.server_address[1])
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.srv is not None:
            self.srv.shutdown()
            self.srv.server_close()


class TestWaveCamOrient4Avmux3m(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_silent_guard_and_autoreset_duration_budget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            good = _make_fake_boot_image(root, name="good420")
            ok, msg, meta = self.mod.verify_silent_wave_image(good)
            self.assertTrue(ok, msg)
            self.assertEqual(meta["cpus"], 8)
            self.assertEqual(meta["autoreset_s"], 420)

            good_soak = _make_fake_boot_image(
                root,
                name="good3600",
                toml_args="-v keepsyms=1 cpus=8 pong_gpu_pool_mib=1536 pong_autoreset=3600",
            )
            ok_soak, msg_soak, meta_soak = self.mod.verify_silent_wave_image(good_soak)
            self.assertTrue(ok_soak, msg_soak)
            self.assertEqual(meta_soak["autoreset_s"], 3600)

            bad_over = _make_fake_boot_image(
                root,
                name="badover",
                toml_args="-v keepsyms=1 cpus=8 pong_gpu_pool_mib=1536 pong_autoreset=4000",
            )
            ok_over, _, _ = self.mod.verify_silent_wave_image(bad_over)
            self.assertFalse(ok_over)

            bad_att = _make_fake_boot_image(
                root, name="badatt", chosen_args="zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=1"
            )
            ok2, _, _ = self.mod.verify_silent_wave_image(bad_att)
            self.assertFalse(ok2)

            bad_cpu = _make_fake_boot_image(
                root, name="badcpu", toml_args="-v cpus=4 pong_autoreset=420"
            )
            ok3, _, _ = self.mod.verify_silent_wave_image(bad_cpu)
            self.assertFalse(ok3)

        self.assertGreaterEqual(self.mod.RETURN_MARGIN_S, 85.0)
        eff_420, clamped_420 = self.mod.compute_safe_record_duration_s(180.0, autoreset_s=420, uat26_planned=True)
        self.assertTrue(clamped_420)
        self.assertLessEqual(eff_420, 200.0)
        # Even after UAT-26 has run (~65s), 420s image must clamp 180s to leave >=85s return margin.
        eff_420_live, clamped_420_live = self.mod.compute_safe_record_duration_s(
            180.0, autoreset_s=420, elapsed_since_boot_s=65.0, uat26_planned=False
        )
        self.assertTrue(clamped_420_live)
        self.assertLess(eff_420_live, 180.0)
        eff_900, clamped_900 = self.mod.compute_safe_record_duration_s(180.0, autoreset_s=900, uat26_planned=True)
        self.assertFalse(clamped_900)
        self.assertEqual(eff_900, 180.0)
        eff_3600, clamped_3600 = self.mod.compute_safe_record_duration_s(180.0, autoreset_s=3600, uat26_planned=True)
        self.assertFalse(clamped_3600)
        self.assertEqual(eff_3600, 180.0)

    def test_dry_run_and_no_fastboot_atomic_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root, name="dry-img")
            out_dir = root / "out"

            def fake_cmd(cmd, *, env, timeout=60.0):
                self.assertGreater(timeout, 0)
                if "daily-use-regression.py" in " ".join(cmd):
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK", stderr="")
                if "lan-rescue.py" in " ".join(cmd):
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"status": {"uptime_s": 3000, "batt_temp_dc": 300}}), stderr="")
                if "usb-attach.py" in " ".join(cmd):
                    self.assertEqual(env.get("ZIZHAN_BOOT_NO_RETRY"), "1")
                    return SimpleNamespace(returncode=1, stdout="NO_FASTBOOT", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            rc_dry = self.mod.run_wave_main(["--image", str(img), "--out", str(out_dir), "--dry-run"], run_cmd_fn=fake_cmd)
            self.assertEqual(rc_dry, 0)

            rc_nf = self.mod.run_wave_main(["--image", str(img), "--out", str(out_dir)], run_cmd_fn=fake_cmd)
            self.assertEqual(rc_nf, 1)
            summ = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summ["status"], "NO_FASTBOOT")
            self.assertTrue(summ["no_retry_aborted"])

    def test_end_to_end_pass_and_failure_gates(self) -> None:
        dev = _MockCamDevice(drift_ms=2.4, tkhd_rot=90, mem_leak=False)
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "wave-pass"
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=out_dir,
                    autoreset_s=600,
                    record_duration_s=180.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                self.assertTrue(rep["stages"]["uat26_cam_orient4"]["ok"])
                self.assertEqual(rep["stages"]["uat26_cam_orient4"]["orientations_passed"], 4)
                self.assertTrue(rep["stages"]["uat27_avmux_3m"]["ok"])
                self.assertTrue(rep["stages"]["uat27_avmux_3m"]["tkhd_ok"])
                self.assertTrue(rep["stages"]["uat27_avmux_3m"]["drift_ok"])
                self.assertGreaterEqual(rep["stages"]["uat27_avmux_3m"]["wake_keepalive_calls"], 6)
                self.assertGreaterEqual(dev.opened_targets.count("wake"), 10)
        finally:
            dev.stop()

        # Verify > 80ms drift + memory leak fail strictly
        dev_bad = _MockCamDevice(drift_ms=95.0, tkhd_rot=90, mem_leak=True)
        dev_bad.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "wave-fail"
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev_bad.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=out_dir,
                    autoreset_s=600,
                    record_duration_s=180.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep["wave_verdict"]["ok"])
                self.assertFalse(rep["stages"]["uat27_avmux_3m"]["drift_ok"])
                self.assertTrue(rep["stages"]["uat27_avmux_3m"]["memory_slope"]["leak_detected"])
        finally:
            dev_bad.stop()

    def test_calibrated_22h374_coords_orient_poll_and_cold_photos_retry(self) -> None:
        spec = self.mod.ORIENT_ACCEL_SPEC
        self.assertEqual(spec[1]["shutter_xy"], (540, 904))
        self.assertEqual(spec[1]["thumb_xy"], (441, 904))
        self.assertEqual(spec[1]["mode_video_xy"], (639, 884))
        self.assertEqual(spec[2]["shutter_xy"], (540, 54))
        self.assertEqual(spec[2]["thumb_xy"], (639, 54))
        self.assertEqual(spec[3]["shutter_xy"], (54, 479))
        self.assertEqual(spec[3]["thumb_xy"], (54, 380))
        self.assertEqual(spec[4]["shutter_xy"], (1026, 479))
        self.assertEqual(spec[4]["thumb_xy"], (1026, 578))

        dev = _MockCamDevice(
            drift_ms=1.8,
            tkhd_rot=0,
            emit_orient_status=True,
            orient_lag_polls=2,
            photos_ori1_black_first=True,
        )
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=Path(td) / "wave-orient-poll",
                    autoreset_s=3600,
                    record_duration_s=180.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                st26 = rep["stages"]["uat26_cam_orient4"]
                self.assertEqual(st26["orientations_passed"], 4)
                for ori in ("1", "2", "3", "4"):
                    self.assertEqual(st26["orientations"][ori]["orient_status"]["active_ori"], int(ori))
                    self.assertGreaterEqual(st26["orientations"][ori]["orient_polls"], 3)
                    self.assertEqual(st26["orientations"][ori]["photo_saved_count"], 1)
                self.assertGreaterEqual(dev.ori1_photos_shots, 2)
        finally:
            dev.stop()

    def test_uat27_auto_stop_does_not_restart_recording(self) -> None:
        dev = _MockCamDevice(drift_ms=2.0, tkhd_rot=90, emit_auto_stop=True)
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=Path(td) / "wave-autostop",
                    autoreset_s=3600,
                    record_duration_s=180.0,
                    skip_uat26=True,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                st27 = rep["stages"]["uat27_avmux_3m"]
                self.assertTrue(st27["stopped_by_auto_stop"])
                self.assertEqual(dev.video_shutter_taps, 1)
        finally:
            dev.stop()

    def test_open_target_pacing_and_uat27_hid_keepalive_3_segment_continuation(self) -> None:
        # 1. Direct single-slot `/api/open` anti-overwrite pacing check + 3-segment 180s recording
        t_now = [0.0]

        def _vsleep(sec: float) -> None:
            t_now[0] += float(sec)

        dev = _MockCamDevice(
            drift_ms=2.0,
            tkhd_rot=90,
            emit_orient_status=True,
            segment_auto_stop_s=60.0,
            segment_drifts_ms=[1.8, 2.5, 3.1],
            clock_ref=t_now,
        )
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = self.mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=dev.port,
                    timeout=5.0,
                    settle_scale=1.0,
                    sleep_fn=_vsleep,
                    clock_fn=lambda: t_now[0],
                )
                cli.open_target("wake")
                t_after_wake = t_now[0]
                cli.open_target("unlock")
                self.assertGreaterEqual(t_now[0] - t_after_wake, self.mod.OPEN_TARGET_MIN_GAP_S - 1e-6)
                cli.open_target("bundle:com.apple.camera")
                t_after_bundle = t_now[0]
                cli.open_target("orient-status")
                self.assertGreaterEqual(
                    t_now[0] - t_after_bundle,
                    self.mod.OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S - 1e-6,
                )

                # Reset clock and run full UAT-26 + 180s UAT-27 session
                t_now[0] = 0.0
                dev.opened_timestamps.clear()
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=Path(td) / "wave-3seg",
                    autoreset_s=3600,
                    record_duration_s=180.0,
                    settle_scale=1.0,
                    sleep_fn=_vsleep,
                    clock_fn=lambda: t_now[0],
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                st27 = rep["stages"]["uat27_avmux_3m"]
                self.assertGreaterEqual(st27["hid_keepalive_taps"], 4)
                self.assertIn(self.mod.HID_KEEPALIVE_TAP_XY, dev.taps)
                self.assertEqual(st27["segment_restarts"], 2)
                self.assertEqual(st27["segments_saved"], 3)
                self.assertEqual(st27["tkhd_records_count"], 3)
                self.assertTrue(st27["tkhd_ok"])
                self.assertTrue(st27["drift_ok"])
                # Verify EVERY consecutive `/api/open` obeyed single-slot pacing
                for (prev_t, prev_ts), (_cur_t, cur_ts) in zip(dev.opened_timestamps, dev.opened_timestamps[1:]):
                    req = (
                        self.mod.OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S
                        if prev_t.startswith("bundle:")
                        else self.mod.OPEN_TARGET_MIN_GAP_S
                    )
                    self.assertGreaterEqual(
                        cur_ts - prev_ts,
                        req - 1e-6,
                        f"open_target gap violated after {prev_t!r}: {cur_ts - prev_ts:.3f}s < {req}s",
                    )
        finally:
            dev.stop()

        # 2. Any single segment exceeding 80ms drift must fail drift_ok strictly even if final segment is clean
        t_bad = [0.0]

        def _vsleep_bad(sec: float) -> None:
            t_bad[0] += float(sec)

        dev_bad = _MockCamDevice(
            drift_ms=1.5,
            tkhd_rot=90,
            segment_auto_stop_s=60.0,
            segment_drifts_ms=[1.8, 92.0, 1.5],
            clock_ref=t_bad,
        )
        dev_bad.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli_bad = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev_bad.port, timeout=5.0)
                rep_bad = self.mod.run_wave_session(
                    client=cli_bad,
                    out_dir=Path(td) / "wave-bad-seg2",
                    autoreset_s=3600,
                    record_duration_s=180.0,
                    skip_uat26=True,
                    settle_scale=1.0,
                    sleep_fn=_vsleep_bad,
                    clock_fn=lambda: t_bad[0],
                )
                self.assertFalse(rep_bad["wave_verdict"]["ok"])
                self.assertEqual(rep_bad["stages"]["uat27_avmux_3m"]["segments_saved"], 3)
                self.assertFalse(rep_bad["stages"]["uat27_avmux_3m"]["drift_ok"])
        finally:
            dev_bad.stop()

    def test_uat27_15fps_drift_quantization_and_steady_memory_slope_replay(self) -> None:
        self.assertEqual(self.mod.DEFAULT_MAX_AV_DRIFT_MS, 80.0)
        parsed = self.mod.build_parser().parse_args([])
        self.assertEqual(parsed.max_av_drift_ms, 80.0)

        # 1. Replay observed UAT-27 warmup-then-plateau 17-sample curve (508 -> 601, then 603.0 x 8)
        observed_samples = [
            {"t_s": 10.05, "used_mib": 508.0},
            {"t_s": 20.31, "used_mib": 516.0},
            {"t_s": 30.48, "used_mib": 524.0},
            {"t_s": 40.79, "used_mib": 536.0},
            {"t_s": 51.06, "used_mib": 544.0},
            {"t_s": 61.21, "used_mib": 552.0},
            {"t_s": 73.92, "used_mib": 581.0},
            {"t_s": 84.07, "used_mib": 593.0},
            {"t_s": 94.12, "used_mib": 601.0},
            {"t_s": 104.31, "used_mib": 603.0},
            {"t_s": 114.62, "used_mib": 603.0},
            {"t_s": 124.66, "used_mib": 603.0},
            {"t_s": 137.45, "used_mib": 603.0},
            {"t_s": 148.37, "used_mib": 603.0},
            {"t_s": 158.54, "used_mib": 603.0},
            {"t_s": 168.83, "used_mib": 603.0},
            {"t_s": 178.99, "used_mib": 603.0},
        ]
        ms_ok = self.mod.analyze_memory_slope(observed_samples)
        self.assertGreater(ms_ok["overall_slope_mib_per_min"], 30.0)
        self.assertLessEqual(ms_ok["steady_slope_mib_per_min"], 2.0)
        self.assertEqual(ms_ok["tail_span_mib"], 0.0)
        self.assertFalse(ms_ok["strictly_monotonic_climb"])
        self.assertFalse(ms_ok["leak_detected"])
        self.assertTrue(ms_ok["mem_slope_ok"])
        self.assertTrue(ms_ok["ok"])

        # 2. True sustained leak: second half keeps climbing monotonically at 25 MiB/min -> MUST FAIL
        leak_after_warmup = [
            {"t_s": 10.0 * (i + 1), "used_mib": 508.0 + 11.0 * i}
            for i in range(9)
        ] + [
            {"t_s": 100.0 + 10.0 * j, "used_mib": round(600.0 + (25.0 / 6.0) * (j + 1), 2)}
            for j in range(8)
        ]
        ms_leak1 = self.mod.analyze_memory_slope(leak_after_warmup)
        self.assertGreater(ms_leak1["steady_slope_mib_per_min"], 20.0)
        self.assertGreater(ms_leak1["tail_span_mib"], 15.0)
        self.assertTrue(ms_leak1["leak_detected"])
        self.assertFalse(ms_leak1["mem_slope_ok"])
        self.assertFalse(ms_leak1["ok"])

        # 3. Late-onset leak: flat first half, 25 MiB/min monotonic climb in second half -> MUST FAIL
        late_leak = [
            {"t_s": 10.0 * (i + 1), "used_mib": 500.0}
            for i in range(8)
        ] + [
            {"t_s": 90.0 + 10.0 * j, "used_mib": round(500.0 + (25.0 / 6.0) * (j + 1), 2)}
            for j in range(9)
        ]
        ms_leak2 = self.mod.analyze_memory_slope(late_leak)
        self.assertGreater(ms_leak2["steady_slope_mib_per_min"], 20.0)
        self.assertTrue(ms_leak2["leak_detected"])
        self.assertFalse(ms_leak2["ok"])

        # 4. Replay 3-segment observed 15fps drifts [-33.0, -7.0, 66.0] ms -> MUST PASS with summary stats
        t_rep = [0.0]

        def _vsleep_rep(sec: float) -> None:
            t_rep[0] += float(sec)

        dev_rep = _MockCamDevice(
            drift_ms=0.0,
            tkhd_rot=270,
            segment_auto_stop_s=60.0,
            segment_drifts_ms=[-33.0, -7.0, 66.0],
            clock_ref=t_rep,
        )
        dev_rep.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli_rep = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev_rep.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli_rep,
                    out_dir=Path(td) / "wave-replay-15fps",
                    autoreset_s=3600,
                    record_duration_s=180.0,
                    skip_uat26=True,
                    settle_scale=1.0,
                    sleep_fn=_vsleep_rep,
                    clock_fn=lambda: t_rep[0],
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                st27 = rep["stages"]["uat27_avmux_3m"]
                self.assertTrue(st27["drift_ok"])
                self.assertEqual(st27["max_av_drift_ms"], 80.0)
                self.assertEqual(st27["per_segment_drift_ms"], [-33.0, -7.0, 66.0])
                self.assertAlmostEqual(st27["mean_abs_drift_ms"], 35.333, places=2)
                self.assertEqual(st27["max_abs_drift_ms"], 66.0)
        finally:
            dev_rep.stop()


if __name__ == "__main__":
    unittest.main()
