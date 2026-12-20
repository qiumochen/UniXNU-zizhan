#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic mock-HTTP and offline host unit tests for tools/zizhan/mac/zizhan-pre-attended-smoke.py."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
import zlib

REPO = Path(__file__).resolve().parents[3]
SMOKE = REPO / "tools/zizhan/mac/zizhan-pre-attended-smoke.py"
DOCTOR_TEST = REPO / "tools/zizhan/tests/zizhan-klog-doctor.py"


def _load_build_klog():
    spec = importlib.util.spec_from_file_location("klog_doc_test", DOCTOR_TEST)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.build_synthetic_klog


BUILD_KLOG = _load_build_klog()


def make_minimal_png(width: int = 8, height: int = 8) -> bytes:
    """Create a valid minimal RGB PNG with non-zero pixel content."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            row.extend([(x * 29 + y * 17) & 0xFF, 0x40, 0x90])
        rows.append(bytes(row))
    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class MockDebugdState:
    def __init__(
        self,
        *,
        token: str = "test_smoke_token_123456",
        user_present: int = 0,
        freeze_compositor_after_wake: bool = False,
        respawn_sb_on_brightness: bool = False,
        inject_crash_on_brightness: bool = False,
        drop_once_during_sleep: bool = False,
        extra_klog_lines: list[str] | None = None,
    ) -> None:
        self.token = token
        self.user_present = user_present
        self.freeze_compositor_after_wake = freeze_compositor_after_wake
        self.respawn_sb_on_brightness = respawn_sb_on_brightness
        self.inject_crash_on_brightness = inject_crash_on_brightness
        self.drop_once_during_sleep = drop_once_during_sleep
        self.extra_klog_lines = list(extra_klog_lines or [])

        self.inner_display_pwr = 1
        self.zc_flipped_tag = 100
        self.hot_ui_sb_execs = 1
        self.woke_once = False
        self.sleep_drop_remaining = 1 if drop_once_during_sleep else 0
        self.inputs: list[dict[str, str]] = []
        self.opened_urls: list[str] = []
        self.reboot_target: str | None = None
        self.png_bytes = make_minimal_png()

    def build_klog(self) -> bytes:
        return BUILD_KLOG(extra_lines=self.extra_klog_lines)

    def status_dict(self) -> dict[str, object]:
        return {
            "uptime_ms": 42000,
            "klog_total_bytes": len(self.build_klog()),
            "pmsg_bytes": 0,
            "autoreset_rem_s": 300,
            "autoreset_pings": 5,
            "batt_soc_pct": 95,
            "batt_mv": 4200,
            "batt_ma": -210,
            "batt_charging": 0,
            "lid_closed": 0,
            "hall_override": -1,
            "outer_active_view": 0,
            "outer_w": 1080,
            "outer_h": 2520,
            "inner_display_pwr": self.inner_display_pwr,
            "zc_flipped_tag": self.zc_flipped_tag,
            "inner_w": 2160,
            "inner_h": 1916,
            "cpu_thermal_lvl": 0,
            "gpu_thermal_lvl": 0,
            "user_present": self.user_present,
            "hot_ui_state": 0,
            "hot_ui_sb_execs": self.hot_ui_sb_execs,
            "hot_ui_rollbacks": 0,
        }


def start_mock_server(state: MockDebugdState) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _check_auth(self) -> bool:
            if not state.token:
                return True
            if self.headers.get("Authorization") != f"Bearer {state.token}":
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"ok":false,"error":"unauthorized"}\n')
                return False
            return True

        def _send_json(self, code: int, payload: object) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlsplit(self.path)
            qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            if parsed.path == "/api/status":
                if state.inner_display_pwr == 0 and state.sleep_drop_remaining > 0:
                    state.sleep_drop_remaining -= 1
                    # Simulate transient deep-sleep disconnect then wake with display off
                    self.connection.close()
                    return
                self._send_json(200, state.status_dict())
                return
            if parsed.path == "/api/screenshot":
                raw = state.png_bytes
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if parsed.path == "/api/klog":
                blob = state.build_klog()
                since = int(qs.get("since", "0"))
                mx = int(qs.get("max", "65536"))
                chunk = blob[since : since + mx]
                nxt = since + len(chunk)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("X-Zizhan-Next-Seq", str(nxt))
                self.send_header("X-Zizhan-Total-Seq", str(len(blob)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self._send_json(404, {"ok": False})

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlsplit(self.path)
            qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            if parsed.path == "/api/keepalive":
                self._send_json(200, {"ok": True})
                return
            if parsed.path == "/api/open":
                target = qs.get("target", "")
                state.opened_urls.append(target)
                if target.startswith("http://127.0.0.1:"):
                    try:
                        with urllib.request.urlopen(target, timeout=2.0) as r:
                            _ = r.read()
                    except Exception:
                        pass
                    state.extra_klog_lines.extend(
                        [
                            "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU route_policy=1->0",
                            "ZIZHAN_AUDIO: StartIO result=0",
                        ]
                    )
                elif target == "zizhancompat://audio/earpiece":
                    state.extra_klog_lines.append(
                        "ZIZHAN_COMPAT_AUTO: audio=earpiece status=category=1 mode=1(AVAudioSessionModeVoiceChat) port=1 active=1(0) aq_start=0 retried=0"
                    )
                elif target == "zizhancompat://audio/speaker":
                    state.extra_klog_lines.append(
                        "ZIZHAN_COMPAT_AUTO: audio=speaker status=category=1 mode=1(AVAudioSessionModeDefault) port=1 active=1(0) aq_start=0 retried=0"
                    )
                elif target == "zizhancompat://camera/sweep":
                    state.extra_klog_lines.extend(
                        [
                            "IMX766 DIAG class=ok frames=12",
                            "ZIZHAN_COMPAT_AUTO: camera_sweep 1x=960x720:42000 06x=960x720:38000 front=960x720:35000 pass=1",
                        ]
                    )
                self._send_json(200, {"ok": True, "dispatched": target})
                return
            if parsed.path == "/api/reboot":
                state.reboot_target = qs.get("target")
                self._send_json(200, {"ok": True})
                return
            if parsed.path == "/api/input":
                state.inputs.append(qs)
                op = qs.get("op")
                if op == "key" and qs.get("name") == "power":
                    if state.inner_display_pwr == 1:
                        state.inner_display_pwr = 0
                    else:
                        state.inner_display_pwr = 1
                        state.woke_once = True
                        if not state.freeze_compositor_after_wake:
                            state.zc_flipped_tag += 4
                elif op in ("swipe", "tap"):
                    if not (state.woke_once and state.freeze_compositor_after_wake):
                        state.zc_flipped_tag += 5
                    # Brightness swipe around x0=1760
                    if op == "swipe" and qs.get("x0") == "1760":
                        if state.respawn_sb_on_brightness:
                            state.hot_ui_sb_execs += 1
                        if state.inject_crash_on_brightness:
                            state.extra_klog_lines.extend(
                                [
                                    "*** Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: '-[__NSCFNumber objectForKey:]: unrecognized selector'",
                                    "*** First throw call stack:",
                                    "(0x1c3fd67f4)",
                                    "com.apple.xpc.launchd|2026-12-03 03:32:39.755922 (user/501/com.apple.backboardd [43]) <Notice>: exited due to SIGABRT | sent by backboardd[43]",
                                    "com.apple.xpc.launchd|2026-12-06 18:48:45.332919 (user/501/com.apple.backboardd) <Notice>: Service only ran for 2 seconds. Pushing respawn out by 8 seconds.",
                                ]
                            )
                self._send_json(200, state.status_dict())
                return
            self._send_json(404, {"ok": False})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, port


_V65_WM = (
    "PONG ADRENO: client Maps slot 3 watermark 100% peak 383/384 MiB live {live} MiB "
    "live_peak {lp} MiB objs 20/30 refused 1 last_req 4096"
)
_V65_CLOSED = (
    "PONG ADRENO: client Maps closed slot 3 peak 383 of 384 MiB "
    "(live_peak {lp} MiB objs_peak 30 refused 1 overflow 0)"
)


def _v65_maps_lines(live_peak: int) -> list[str]:
    return [
        "PONG ADRENO: client Maps slot 3 window 384 MiB",
        _V65_WM.format(live=live_peak - 10, lp=live_peak),
        _V65_CLOSED.format(lp=live_peak),
    ]


class PreAttendedSmokeHostTests(unittest.TestCase):
    def _run_smoke(self, args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("ZIZHAN_DSC_DIR", None)
        env.pop("ZIZHAN_DSC", None)
        env.pop("ZIZHAN_DBG_TOKEN", None)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(SMOKE), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=25,
        )

    def test_live_healthy_soak_auto_wake_and_reboot(self) -> None:
        st = MockDebugdState(drop_once_during_sleep=True)
        srv, port = start_mock_server(st)
        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-smoke-ok-") as td:
                td_p = Path(td)
                out_j = td_p / "smoke.json"
                out_m = td_p / "smoke.md"
                res = self._run_smoke(
                    [
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--label",
                        "smoke-ok",
                        "--out-dir",
                        str(td_p / "art"),
                        "--sleep-mode",
                        "auto-wake",
                        "--sleep-seconds",
                        "0.05",
                        "--poll-interval",
                        "0.05",
                        "--settle-seconds",
                        "0.02",
                        "--open-url",
                        "prefs:root=General",
                        "--reboot-target",
                        "android",
                        "--json",
                        str(out_j),
                        "--md",
                        str(out_m),
                        "--quiet",
                    ],
                    env_extra={"ZIZHAN_DBG_TOKEN": st.token},
                )
                self.assertEqual(res.returncode, 0, res.stderr + out_m.read_text() if out_m.exists() else res.stderr)
                doc = json.loads(out_j.read_text(encoding="utf-8"))
                self.assertEqual(doc["verdict"], "GO")
                self.assertTrue(doc["attended_ready"])
                self.assertIn("prefs:root=General", st.opened_urls)
                self.assertEqual(st.reboot_target, "android")
                self.assertTrue((td_p / "art/smoke-ok-baseline.png").is_file())
                self.assertTrue((td_p / "art/smoke-ok-open-url.png").is_file())
                self.assertTrue((td_p / "art/smoke-ok-post-wake.png").is_file())
                self.assertTrue((td_p / "art/smoke-ok.klog.txt").is_file())
                # Ensure token never leaks into JSON or Markdown
                self.assertNotIn(st.token, out_j.read_text(encoding="utf-8"))
                self.assertNotIn(st.token, out_m.read_text(encoding="utf-8"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_live_blocks_on_post_wake_brightness_crash_and_throttle(self) -> None:
        st = MockDebugdState(inject_crash_on_brightness=True)
        srv, port = start_mock_server(st)
        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-smoke-crash-") as td:
                out_j = Path(td) / "smoke.json"
                res = self._run_smoke(
                    [
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--sleep-mode",
                        "display-toggle",
                        "--sleep-seconds",
                        "0.02",
                        "--poll-interval",
                        "0.05",
                        "--settle-seconds",
                        "0.01",
                        "--json",
                        str(out_j),
                        "--quiet",
                    ],
                    env_extra={"ZIZHAN_DBG_TOKEN": st.token},
                )
                self.assertEqual(res.returncode, 1)
                doc = json.loads(out_j.read_text(encoding="utf-8"))
                self.assertEqual(doc["verdict"], "BLOCK")
                self.assertFalse(doc["attended_ready"])
                self.assertGreaterEqual(doc["doctor_summary"]["redlines"].get("objc_uncaught_exc", 0), 1)
                self.assertGreaterEqual(doc["doctor_summary"]["redlines"].get("core_daemon_crash", 0), 1)
                self.assertGreaterEqual(doc["doctor_summary"]["redlines"].get("launchd_throttle", 0), 1)
                self.assertGreaterEqual(doc["triage_summary"]["crash_count"], 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_live_blocks_on_frozen_compositor_and_sb_respawn_and_user_present(self) -> None:
        st = MockDebugdState(
            user_present=1,
            freeze_compositor_after_wake=True,
            respawn_sb_on_brightness=True,
        )
        srv, port = start_mock_server(st)
        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-smoke-freeze-") as td:
                out_j = Path(td) / "smoke.json"
                res = self._run_smoke(
                    [
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--sleep-mode",
                        "display-toggle",
                        "--sleep-seconds",
                        "0.02",
                        "--poll-interval",
                        "0.05",
                        "--settle-seconds",
                        "0.01",
                        "--json",
                        str(out_j),
                        "--quiet",
                    ],
                    env_extra={"ZIZHAN_DBG_TOKEN": st.token},
                )
                self.assertEqual(res.returncode, 1)
                doc = json.loads(out_j.read_text(encoding="utf-8"))
                by_step = {s["step"]: s["status"] for s in doc["steps"]}
                self.assertEqual(by_step["silence_invariant"], "FAIL")
                self.assertEqual(by_step["compositor_alive"], "FAIL")
                self.assertEqual(by_step["no_springboard_respawn"], "FAIL")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_klog_only_mode_and_wifi_warn_flag(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-smoke-off-") as td:
            td_p = Path(td)
            kp = td_p / "mild-wifi.txt"
            kp.write_bytes(
                BUILD_KLOG(
                    extra_lines=[
                        "PongWifi[6]: wifi-net: dhcp link#1 lost-discover first-out 1 out 3 (discover 2 request 1) in offer 2 nak 0 ack-after 2695 ms"
                    ]
                )
            )
            j1 = td_p / "g1.json"
            r1 = self._run_smoke(["--klog-only", str(kp), "--json", str(j1), "--quiet"])
            self.assertEqual(r1.returncode, 0)
            d1 = json.loads(j1.read_text(encoding="utf-8"))
            self.assertEqual(d1["verdict"], "GO")
            self.assertTrue(any("lost-discover" in w for w in d1["warnings"]))

            j2 = td_p / "g2.json"
            r2 = self._run_smoke(["--klog-only", str(kp), "--fail-on-wifi-warn", "--json", str(j2), "--quiet"])
            self.assertEqual(r2.returncode, 1)
            d2 = json.loads(j2.read_text(encoding="utf-8"))
            self.assertEqual(d2["verdict"], "BLOCK")

    def test_full_soak_stages_pass_against_mock_debugd(self) -> None:
        st = MockDebugdState()
        srv, port = start_mock_server(st)
        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-smoke-full-") as td:
                td_p = Path(td)
                out_j = td_p / "full.json"
                res = self._run_smoke(
                    [
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--label",
                        "mock-full-soak",
                        "--out-dir",
                        str(td_p / "shots"),
                        "--sleep-cycles",
                        "0",
                        "--race-wake-cycles",
                        "2",
                        "--race-wait-s",
                        "0.01",
                        "--cc-stress-cycles",
                        "3",
                        "--safari-video-soak-s",
                        "0.15",
                        "--compat-audio-soak",
                        "--compat-camera-soak",
                        "--outer-fold-soak",
                        "--poll-interval",
                        "0.02",
                        "--settle-seconds",
                        "0.0",
                        "--json",
                        str(out_j),
                        "--quiet",
                    ],
                    env_extra={"ZIZHAN_DBG_TOKEN": st.token},
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                doc = json.loads(out_j.read_text(encoding="utf-8"))
                self.assertEqual(doc["verdict"], "GO")
                by_step = {s["step"]: s["status"] for s in doc["steps"]}
                for req in (
                    "race_wake_1",
                    "race_wake_2",
                    "unlock_and_brightness",
                    "safari_video_soak",
                    "safari_klog_evidence",
                    "compat_audio_soak",
                    "compat_audio_klog_evidence",
                    "compat_camera_soak",
                    "compat_camera_klog_evidence",
                    "outer_fold_soak",
                ):
                    self.assertEqual(by_step.get(req), "PASS", msg=f"step={req} steps={doc['steps']}")
                self.assertIn("zizhancompat://audio/earpiece", st.opened_urls)
                self.assertIn("zizhancompat://audio/speaker", st.opened_urls)
                self.assertIn("zizhancompat://camera/sweep", st.opened_urls)
                self.assertTrue(any(inp.get("op") == "fold" and inp.get("state") == "closed" for inp in st.inputs))
                self.assertTrue(any(inp.get("op") == "fold" and inp.get("state") == "auto" for inp in st.inputs))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_analyze_png_region_color_vs_dark_bands(self) -> None:
        spec = importlib.util.spec_from_file_location("zizhan_smoke_mod", SMOKE)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def build_png(w: int, h: int, px_fn) -> bytes:
            def chunk(tag: bytes, data: bytes) -> bytes:
                crc = zlib.crc32(tag + data) & 0xFFFFFFFF
                return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

            rows = []
            for y in range(h):
                row = bytearray([0])
                for x in range(w):
                    r, g, b = px_fn(x, y)
                    row.extend([r & 0xFF, g & 0xFF, b & 0xFF])
                rows.append(bytes(row))
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
            return (
                b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", ihdr)
                + chunk(b"IDAT", zlib.compress(b"".join(rows)))
                + chunk(b"IEND", b"")
            )

        colorful = build_png(24, 24, lambda x, y: (220 if (x + y) % 2 == 0 else 40, 120, 30))
        m_col = mod.analyze_png_region(colorful)
        self.assertTrue(m_col["ok"])
        self.assertGreater(m_col["mean_chroma"], 40.0)
        self.assertGreater(m_col["sharpness"], 20.0)
        self.assertEqual(m_col["dark_band_rows"], 0)

        banded = build_png(24, 24, lambda x, y: (0, 0, 0) if y % 4 < 2 else (240, 240, 240))
        m_band = mod.analyze_png_region(banded)
        self.assertTrue(m_band["ok"])
        self.assertGreaterEqual(m_band["dark_band_rows"], 6)

    def test_detached_overlay_swap_fails_safari_klog_gate(self) -> None:
        st = MockDebugdState(
            extra_klog_lines=[
                "MiniIOMobileFramebuffer: swap #123: surfaces in layers 0x2",
            ]
        )
        srv, port = start_mock_server(st)
        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-smoke-detach-") as td:
                td_p = Path(td)
                out_j = td_p / "detach.json"
                res = self._run_smoke(
                    [
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--label",
                        "mock-detach-fail",
                        "--sleep-cycles",
                        "0",
                        "--cc-stress-cycles",
                        "0",
                        "--safari-video-soak-s",
                        "0.12",
                        "--poll-interval",
                        "0.02",
                        "--settle-seconds",
                        "0.0",
                        "--json",
                        str(out_j),
                        "--quiet",
                    ],
                    env_extra={"ZIZHAN_DBG_TOKEN": st.token},
                )
                self.assertEqual(res.returncode, 1)
                doc = json.loads(out_j.read_text(encoding="utf-8"))
                self.assertEqual(doc["verdict"], "BLOCK")
                by_step = {s["step"]: s["status"] for s in doc["steps"]}
                self.assertEqual(by_step.get("safari_klog_evidence"), "FAIL")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ui_compat_stock_camera_and_detach_contracts(self) -> None:
        ui_src = (REPO / "userland/ui_compat18.c").read_text(encoding="utf-8")
        self.assertIn("CA_DISABLE_DETACHED", ui_src)
        self.assertIn("zizhan_ca_detach=1", ui_src)
        self.assertIn('#include "zizhan-stock-camera18.h"', ui_src)
        self.assertIn("zizhan_stock_camera_install", ui_src)
        self.assertIn("zizhan_stock_camera=1", ui_src)
        cam_hdr = (REPO / "userland/zizhan-stock-camera18.h").read_text(encoding="utf-8")
        for token in (
            "CAMCaptureEngine",
            "preheatCaptureResources",
            "CAMApplicationDelegate",
            "application:willFinishLaunchingWithOptions:",
            "application:didFinishLaunchingWithOptions:",
            "applicationDidEnterBackground:",
            "ZIZHAN_STOCK_CAMERA: READY",
        ):
            self.assertIn(token, cam_hdr)

    def test_client_set_host_and_409_retry(self) -> None:
        import importlib.util
        import io
        import urllib.error

        spec = importlib.util.spec_from_file_location("zizhan_smoke_mod", SMOKE)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        c = mod.SmokeHttpClient("10.0.0.1", 8089, "tok")
        self.assertEqual(c.base, "http://10.0.0.1:8089")
        c.set_host("10.0.0.42")
        self.assertEqual(c.host, "10.0.0.42")
        self.assertEqual(c.base, "http://10.0.0.42:8089")

        calls = {"n": 0}
        orig_req = c.request

        def flaky_req(method: str, path: str, params: dict[str, object] | None = None, timeout: float | None = None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError("http://x", 409, "Conflict", {}, io.BytesIO(b"busy"))
            return 200, {}, b'{"ok":true}'

        c.request = flaky_req  # type: ignore[method-assign]
        try:
            out = c.send_input(op="swipe", panel="inner")
            self.assertTrue(out["ok"])
            self.assertEqual(calls["n"], 2)
        finally:
            c.request = orig_req  # type: ignore[method-assign]

    def test_resolve_app_smoke_presets_and_daily02_vrr_evaluators(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("zizhan_smoke_mod2", SMOKE)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        core, pf = mod.resolve_app_smoke_targets(preset="core")
        self.assertEqual(len(core), 12)
        self.assertEqual(pf, [])
        all_apps, _ = mod.resolve_app_smoke_targets(preset="all")
        self.assertEqual(len(all_apps), 18)
        explicit, _ = mod.resolve_app_smoke_targets(explicit_list="com.apple.Preferences,com.example.demo")
        self.assertEqual([a["bundle_id"] for a in explicit], ["com.apple.Preferences", "com.example.demo"])

        good_klog = (
            "PongBattery: board ok errors=0 gauges=2\n"
            "PongBattery: cap=88% raw=3012 mAh\n"
            "ZizhanBatteryPolicy: zizhan_chg_ma=1500 fcc=1500000\n"
            "ZizhanThermal: temp=42.0C invalid=0\n"
            "Zizhan TZ: resetSystemTimeZone ok\n"
            "Pong UI18: MobileSlideShow policy active\n"
            "PONG VRR: opt-in enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)\n"
            "PONG VRR: 120 -> 60 Hz switches=4\n"
            "PONG ZC: 120 frames timeouts=0\n"
        )
        d2 = mod.evaluate_daily02_klog(good_klog)
        self.assertTrue(d2["ok"], d2)
        self.assertEqual(d2["raw_mah"], 3012)
        self.assertTrue(d2["has_chg_vote"])
        self.assertTrue(d2["has_tz_wake"])
        self.assertTrue(d2["has_photos_hook"])

        vr = mod.evaluate_vrr_klog(good_klog)
        self.assertTrue(vr["ok"], vr)
        self.assertEqual(vr["switches"], 4)

        bad_vrr = mod.evaluate_vrr_klog("PONG ZC: 10 frames timeouts=1\n")
        self.assertFalse(bad_vrr["ok"])

    def test_app_smoke_matrix_and_safari_cold_stress_mock(self) -> None:
        state = MockDebugdState(
            extra_klog_lines=[
                "Pong UI18: open-bundle com.apple.Preferences returned=1 retry=0 (direct=1)",
                "Pong UI18: open-bundle com.apple.calculator returned=1 retry=0 (direct=1)",
                "Pong UI18: open-bundle com.apple.mobilesafari returned=1 retry=0 (direct=1)",
            ]
        )
        srv, port = start_mock_server(state)
        try:
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                jout = tdp / "apps.json"
                mout = tdp / "apps.md"
                shots = tdp / "shots"
                res = self._run_smoke(
                    [
                        "--host", "127.0.0.1",
                        "--port", str(port),
                        "--label", "apps-mock",
                        "--out-dir", str(shots),
                        "--sleep-cycles", "0",
                        "--cc-stress-cycles", "0",
                        "--settle-seconds", "0",
                        "--poll-interval", "0.01",
                        "--app-smoke-list", "com.apple.Preferences,com.apple.calculator",
                        "--safari-cold-stress", "2",
                        "--json", str(jout),
                        "--md", str(mout),
                        "--quiet",
                    ],
                    env_extra={"ZIZHAN_DBG_TOKEN": state.token},
                )
                self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
                doc = json.loads(jout.read_text(encoding="utf-8"))
                self.assertEqual(doc["verdict"], "GO")
                self.assertEqual(len(doc["app_results"]), 2)
                self.assertTrue(all(a["status"] == "PASS" for a in doc["app_results"]))
                self.assertTrue((shots / "apps-mock-app-settings.png").is_file())
                self.assertTrue((shots / "apps-mock-app-calculator.png").is_file())
                self.assertIn("常见 App 冒烟矩阵", mout.read_text(encoding="utf-8"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_du305_daily02_klog_negative_and_preset_bounds(self) -> None:
        spec = importlib.util.spec_from_file_location("zizhan_smoke_du305", SMOKE)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Missing battery / invalid thermal sensor must fail evaluate_daily02_klog
        bad_thermal = (
            "PongBattery: board ok errors=1 gauges=0\n"
            "ZizhanThermal: temp=42.0C invalid=3\n"
        )
        res_bad = mod.evaluate_daily02_klog(bad_thermal)
        self.assertFalse(res_bad["ok"])

        # Empty klog must fail both daily02 and VRR evaluators
        self.assertFalse(mod.evaluate_daily02_klog("")["ok"])
        self.assertFalse(mod.evaluate_vrr_klog("")["ok"])

        # Explicit whitespace-padded bundle IDs trim cleanly
        explicit, _ = mod.resolve_app_smoke_targets(explicit_list=" com.apple.Preferences , com.apple.mobilesafari ")
        self.assertEqual([a["bundle_id"] for a in explicit], ["com.apple.Preferences", "com.apple.mobilesafari"])

    def test_phase84_telemetry_non_blocking_gate_evaluators_and_cli_validation(self) -> None:
        spec = importlib.util.spec_from_file_location("zizhan_smoke_p84", SMOKE)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory(prefix="zizhan-smoke-p84-") as td:
            tdp = Path(td)
            # 1. P0 fix: healthy klog containing non-blocking analyticsd / audioanalyticsd exit MUST return GO (rc=0)
            kp = tdp / "analyticsd_healthy.txt"
            jp = tdp / "analyticsd_healthy.json"
            kp.write_bytes(
                BUILD_KLOG(
                    extra_lines=[
                        "com.apple.xpc.launchd|2026-12-15 12:00:00.000000 (system/com.apple.analyticsd [123]) <Notice>: exited due to SIGSEGV | sent by analyticsd[123]",
                        "com.apple.xpc.launchd|2026-12-15 12:00:01 (system/com.apple.audioanalyticsd [124]) <Notice>: exited due to SIGSEGV | ran for 1200ms",
                    ]
                )
            )
            res_go = self._run_smoke(["--klog-only", str(kp), "--json", str(jp), "--quiet"])
            self.assertEqual(res_go.returncode, 0, f"stdout={res_go.stdout}\nstderr={res_go.stderr}")
            doc_go = json.loads(jp.read_text(encoding="utf-8"))
            self.assertEqual(doc_go["verdict"], "GO", doc_go)
            self.assertEqual(doc_go["triage_summary"]["blocking_crash_count"], 0, doc_go["triage_summary"])
            self.assertEqual(doc_go["triage_summary"]["telemetry_bg_crash_count"], 2, doc_go["triage_summary"])

            # 2. --allow-daemon-crash matching bundle_id (com.apple.locationd) works consistently across doctor & triage
            kp_loc = tdp / "loc_exempt.txt"
            kp_loc.write_bytes(
                BUILD_KLOG(
                    extra_lines=[
                        "com.apple.xpc.launchd|2026-12-15 12:00:02.000000 (user/501/com.apple.locationd [43]) <Notice>: exited due to SIGABRT | ran for 1000ms",
                    ]
                )
            )
            res_ex = self._run_smoke(
                ["--klog-only", str(kp_loc), "--allow-daemon-crash", r"com\.apple\.locationd", "--quiet"]
            )
            self.assertEqual(res_ex.returncode, 0, f"stdout={res_ex.stdout}\nstderr={res_ex.stderr}")

            # 3. evaluate_daily02_klog takes max errors across lines; evaluate_vrr_klog ignores 120<->60 Hz banner & errors=0
            d2_mixed = mod.evaluate_daily02_klog(
                "ZIZHAN_BATT_HEALTH_DATA: errors=0\n"
                "ZIZHAN_BATT_HEALTH_DATA: errors=5\n"
                "PongBattery: 90% full 3400 design 4500 mAh\n"
                "ZIZHAN_THERMAL: sample invalid=0\n"
            )
            self.assertFalse(d2_mixed["ok"], d2_mixed)
            self.assertEqual(d2_mixed["board_errors"], 5)

            vrr_banner_only = mod.evaluate_vrr_klog(
                "PONG VRR: enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)\n"
                "PONG VRR: summary to60=0 to120=0 errors=0\n"
                "PONG ZC: frames 10 timeouts=0\n"
            )
            self.assertTrue(vrr_banner_only["ok"], vrr_banner_only)
            self.assertEqual(vrr_banner_only["switches"], 0, vrr_banner_only)
            self.assertEqual(vrr_banner_only["vrr_errors"], 0, vrr_banner_only)

            # 4. SmokeHttpClient IPv6 host & non-dict JSON rejection
            c_v6 = mod.SmokeHttpClient("::1", 8089, "")
            self.assertEqual(c_v6.host, "::1")
            self.assertEqual(c_v6.port, 8089)
            self.assertEqual(c_v6.base, "http://[::1]:8089")
            with self.assertRaises(ValueError):
                c_v6._parse_json_dict(b'["not","a","dict"]', "/api/status")

            # 5. CLI parameter validation rejects invalid port, negative/inf timers, and invalid regex with rc=2
            for bad_argv in (
                ["--klog-only", str(kp), "--port", "0", "--quiet"],
                ["--klog-only", str(kp), "--poll-interval", "-1", "--quiet"],
                ["--klog-only", str(kp), "--sleep-seconds", "inf", "--quiet"],
                ["--klog-only", str(kp), "--allow-daemon-crash", "[unclosed", "--quiet"],
            ):
                r_bad = self._run_smoke(bad_argv)
                self.assertEqual(r_bad.returncode, 2, (bad_argv, r_bad.stderr))

    def test_delivery_gate_unlock_hard_lock_and_anti_bypass(self) -> None:
        spec = importlib.util.spec_from_file_location("zizhan_smoke_unlock", SMOKE)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def make_audit(**overrides):
            doc = {
                "schema": "zizhan-delivery-gate-audit-v1",
                "machine_verdict": "MACHINE_PASS",
                "blocking_failure_count": 0,
                "blocking_failures": [],
                "carbon_visual_signoff_required": True,
                "final_delivery_gate_ready": False,
                "waves": {
                    "wave1_obs15_16": {"ok": True, "blocking_failures": []},
                    "wave2_delivery": {"ok": True, "blocking_failures": []},
                    "wave3_cam": {"ok": True, "blocking_failures": []},
                },
                "out_dir_audit": {"ok": True, "blocking_failures": []},
                "visual_review_png_count": 2,
                "visual_review_pngs": [{"name": "a.png"}, {"name": "b.png"}],
            }
            doc.update(overrides)
            return doc

        with tempfile.TemporaryDirectory(prefix="zizhan-smoke-unlock-") as td:
            tdp = Path(td)
            kp_ok = tdp / "healthy.klog"
            kp_ok.write_bytes(BUILD_KLOG())
            kp_bad = tdp / "crash.klog"
            kp_bad.write_bytes(
                BUILD_KLOG(
                    extra_lines=[
                        "com.apple.xpc.launchd|2026-12-18 09:00:00.000000 (user/501/com.apple.backboardd [43]) <Notice>: exited due to SIGABRT | sent by backboardd[43]",
                    ]
                )
            )
            audit_ok = tdp / "audit-pass.json"
            audit_ok.write_text(json.dumps(make_audit()), encoding="utf-8")

            signoff_ok = tdp / "carbon-gate4-signoff.md"
            signoff_ok.write_text(
                "# Carbon Gate #4 Visual Signoff\n"
                "Historical Gate #3 was DELIVERY_GATE_FAIL; Gate #4 frame-by-frame review: DELIVERY_GATE_PASS.\n",
                encoding="utf-8",
            )

            # 1. Without unlock flags: backward-compatible GO, but unlock_verdict remains BLOCKED_BY_CARBON_DELIVERY_GATE
            j_legacy = tdp / "legacy.json"
            r_leg = self._run_smoke(["--klog-only", str(kp_ok), "--json", str(j_legacy), "--quiet"])
            self.assertEqual(r_leg.returncode, 0, r_leg.stderr)
            d_leg = json.loads(j_legacy.read_text(encoding="utf-8"))
            self.assertEqual(d_leg["verdict"], "GO")
            self.assertTrue(d_leg["attended_ready"])
            self.assertEqual(d_leg["unlock_verdict"], "BLOCKED_BY_CARBON_DELIVERY_GATE")
            self.assertFalse(d_leg["delivery_gate_unlock"]["enforced"])

            # 2. Valid MACHINE_PASS audit + valid Carbon signoff file -> ATTENDED_UNLOCK_READY (rc=0)
            j_pass = tdp / "unlock-pass.json"
            m_pass = tdp / "unlock-pass.md"
            r_pass = self._run_smoke(
                [
                    "--klog-only",
                    str(kp_ok),
                    "--delivery-gate-audit",
                    str(audit_ok),
                    "--carbon-signoff-note",
                    str(signoff_ok),
                    "--json",
                    str(j_pass),
                    "--md",
                    str(m_pass),
                    "--quiet",
                ]
            )
            self.assertEqual(r_pass.returncode, 0, r_pass.stderr)
            d_pass = json.loads(j_pass.read_text(encoding="utf-8"))
            self.assertEqual(d_pass["verdict"], "GO")
            self.assertTrue(d_pass["attended_ready"])
            self.assertEqual(d_pass["unlock_verdict"], "ATTENDED_UNLOCK_READY")
            self.assertTrue(d_pass["delivery_gate_unlock"]["unlocked"])
            self.assertEqual(d_pass["delivery_gate_unlock"]["carbon_signoff"]["ref"], "carbon-gate4-signoff.md")
            md_txt = m_pass.read_text(encoding="utf-8")
            self.assertIn("ATTENDED_UNLOCK_READY", md_txt)
            self.assertNotIn(str(tdp), md_txt)

            # 3. Valid MACHINE_PASS audit + structured Carbon signoff ID -> ATTENDED_UNLOCK_READY (rc=0)
            j_id = tdp / "unlock-id.json"
            r_id = self._run_smoke(
                [
                    "--klog-only",
                    str(kp_ok),
                    "--delivery-gate-audit",
                    str(audit_ok),
                    "--carbon-signoff-note",
                    "CARBON-GATE4-20261218-PASS",
                    "--json",
                    str(j_id),
                    "--quiet",
                ]
            )
            self.assertEqual(r_id.returncode, 0, r_id.stderr)
            self.assertEqual(json.loads(j_id.read_text(encoding="utf-8"))["unlock_verdict"], "ATTENDED_UNLOCK_READY")

            # 4. Missing audit or missing signoff or --require-delivery-unlock alone -> BLOCKED_BY_CARBON_DELIVERY_GATE (rc=1)
            for idx, extra in enumerate(
                (
                    ["--require-delivery-unlock"],
                    ["--delivery-gate-audit", str(audit_ok)],
                    ["--carbon-signoff-note", str(signoff_ok)],
                )
            ):
                j_blk = tdp / f"blk-missing-{idx}.json"
                r_blk = self._run_smoke(["--klog-only", str(kp_ok), *extra, "--json", str(j_blk), "--quiet"])
                self.assertEqual(r_blk.returncode, 1, (extra, r_blk.stderr))
                d_blk = json.loads(j_blk.read_text(encoding="utf-8"))
                self.assertEqual(d_blk["verdict"], "BLOCK")
                self.assertFalse(d_blk["attended_ready"])
                self.assertEqual(d_blk["unlock_verdict"], "BLOCKED_BY_CARBON_DELIVERY_GATE")

            # 5. Tampered / failing audit JSON cases -> ALL MUST BLOCK
            bad_audits = [
                ("machine-fail", make_audit(machine_verdict="MACHINE_FAIL", blocking_failure_count=1, blocking_failures=["wave2:c2"])),
                ("nonempty-bfs", make_audit(blocking_failures=["wave2:stale"])),
                ("nonzero-cnt", make_audit(blocking_failure_count=1)),
                ("bad-schema", make_audit(schema="other-v1")),
                ("tampered-policy", make_audit(carbon_visual_signoff_required=False)),
                ("empty-pngs", make_audit(visual_review_png_count=0, visual_review_pngs=[])),
                ("wave2-fail", make_audit(waves={"wave1_obs15_16": {"ok": True, "blocking_failures": []}, "wave2_delivery": {"ok": False, "blocking_failures": ["x"]}})),
                ("wave3-fail", make_audit(waves={"wave1_obs15_16": {"ok": True, "blocking_failures": []}, "wave2_delivery": {"ok": True, "blocking_failures": []}, "wave3_cam": {"ok": False, "blocking_failures": ["cam"]}})),
                ("outdir-fail", make_audit(out_dir_audit={"ok": False, "blocking_failures": ["unauthorized_attended"]})),
            ]
            for name, payload in bad_audits:
                ap = tdp / f"audit-{name}.json"
                ap.write_text(json.dumps(payload), encoding="utf-8")
                res = mod.evaluate_delivery_gate_unlock(ap, str(signoff_ok), smoke_verdict="GO")
                self.assertEqual(res["unlock_verdict"], "BLOCKED_BY_CARBON_DELIVERY_GATE", (name, res))
                self.assertFalse(res["unlocked"], (name, res))

            # Missing or malformed audit JSON file
            corrupt_ap = tdp / "corrupt.json"
            corrupt_ap.write_text("{bad json", encoding="utf-8")
            self.assertFalse(mod.evaluate_delivery_gate_unlock(corrupt_ap, str(signoff_ok))["unlocked"])
            self.assertFalse(mod.evaluate_delivery_gate_unlock(tdp / "nope.json", str(signoff_ok))["unlocked"])

            # 6. Invalid Carbon signoff notes (placeholders, negative keywords, empty/failing/pending/missing files) -> BLOCK
            empty_note = tdp / "empty-signoff.md"
            empty_note.write_text("", encoding="utf-8")
            pending_note = tdp / "pending-signoff.md"
            pending_note.write_text("Carbon review: PENDING frame check.\n", encoding="utf-8")
            fail_note = tdp / "fail-signoff.md"
            fail_note.write_text("Carbon review: DELIVERY_GATE_FAIL\n", encoding="utf-8")
            no_marker_note = tdp / "nomarker-signoff.md"
            no_marker_note.write_text("Looks fine I guess.\n", encoding="utf-8")
            for bad_note in (
                "",
                "TODO",
                "pending",
                "none",
                "bypass",
                "machine_only",
                "carbon-fail-2026",
                "ok",
                str(tdp / "missing-signoff.md"),
                str(empty_note),
                str(pending_note),
                str(fail_note),
                str(no_marker_note),
            ):
                res = mod.evaluate_delivery_gate_unlock(audit_ok, bad_note, smoke_verdict="GO")
                self.assertEqual(res["unlock_verdict"], "BLOCKED_BY_CARBON_DELIVERY_GATE", (bad_note, res))
                self.assertFalse(res["unlocked"], (bad_note, res))

            # 7. Valid audit + valid signoff MUST STILL BLOCK if underlying smoke klog has a crash/redline
            j_smoke_fail = tdp / "smoke-fail.json"
            r_sf = self._run_smoke(
                [
                    "--klog-only",
                    str(kp_bad),
                    "--delivery-gate-audit",
                    str(audit_ok),
                    "--carbon-signoff-note",
                    str(signoff_ok),
                    "--json",
                    str(j_smoke_fail),
                    "--quiet",
                ]
            )
            self.assertEqual(r_sf.returncode, 1)
            d_sf = json.loads(j_smoke_fail.read_text(encoding="utf-8"))
            self.assertEqual(d_sf["verdict"], "BLOCK")
            self.assertEqual(d_sf["unlock_verdict"], "BLOCKED_BY_CARBON_DELIVERY_GATE")
            self.assertIn("smoke_gate_not_go:BLOCK", d_sf["delivery_gate_unlock"]["reasons"])

    def test_v63_gpu_window_36slot_obs15_16_17_and_v61_legacy_compat(self) -> None:
        spec = importlib.util.spec_from_file_location("zizhan_smoke_v63", SMOKE)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        v63_lines = [
            "PONG ADRENO: client backboardd slot 0 window 640 MiB",
            "PONG ADRENO: client WidgetRenderer_Default slot 6 window 128 MiB",
            "PONG ADRENO: client MediaRemoteUI slot 29 window 32 MiB",
            "PONG ADRENO: client cameracaptured slot 35 window 32 MiB",
            "ZIZHAN_HID_ACCEL: sample win_ori=1",
            "ControlCenter orientation_lock=0",
            "ZIZHAN_AUDIO: StartIO result=0",
            "bindfs mount ok=1",
        ]
        v63 = mod.evaluate_v63_window_obs_klog("\n".join(v63_lines))
        self.assertEqual(v63["layout_profile"], "v63_36slot", v63)
        self.assertEqual(v63["target_slot_count"], 36)
        self.assertEqual(v63["max_slot_seen"], 35)
        self.assertTrue(v63["widget_renderer_128m_ok"])
        self.assertEqual(v63["kind_daemon_32m_clients"], ["MediaRemoteUI", "cameracaptured"])
        self.assertEqual(v63["gpu_nospace_hits"], 0)
        self.assertEqual(v63["warnings"], [])
        self.assertGreaterEqual(v63["obs_annotations"]["OBS-15_rotation_hits"], 1)
        self.assertGreaterEqual(v63["obs_annotations"]["OBS-16_control_center_hits"], 1)
        self.assertEqual(v63["obs_annotations"]["OBS-17_startio_ok"], 1)
        self.assertTrue(v63["obs_annotations"]["OBS-17_bindfs_ok"])

        # Legacy v61 (26-slot + 64 MiB WidgetRenderer) stays backward-compatible GO with advisory warning
        v61_lines = [
            "PONG ADRENO: client WidgetRenderer_Default closed slot 11 peak 63 of 64 MiB",
            "PONG ADRENO: client Photos closed slot 21 peak 63 of 64 MiB",
        ]
        v61 = mod.evaluate_v63_window_obs_klog("\n".join(v61_lines))
        self.assertEqual(v61["layout_profile"], "legacy_26slot", v61)
        self.assertFalse(v61["widget_renderer_128m_ok"])
        self.assertTrue(any("WidgetRenderer" in w for w in v61["warnings"]), v61)

        with tempfile.TemporaryDirectory(prefix="zizhan-smoke-v63-") as td:
            tdp = Path(td)
            kp_v61 = tdp / "v61.klog"
            kp_v61.write_bytes(BUILD_KLOG(extra_lines=v61_lines))
            j_v61 = tdp / "v61.json"
            r_v61 = self._run_smoke(["--klog-only", str(kp_v61), "--json", str(j_v61), "--quiet"])
            self.assertEqual(r_v61.returncode, 0, r_v61.stderr)
            d_v61 = json.loads(j_v61.read_text(encoding="utf-8"))
            self.assertEqual(d_v61["verdict"], "GO")
            self.assertEqual(d_v61["v63_window_obs_summary"]["layout_profile"], "legacy_26slot")

            kp_v63 = tdp / "v63.klog"
            kp_v63.write_bytes(BUILD_KLOG(extra_lines=v63_lines))
            m_v63 = tdp / "v63.md"
            r_v63 = self._run_smoke(["--klog-only", str(kp_v63), "--md", str(m_v63), "--quiet"])
            self.assertEqual(r_v63.returncode, 0, r_v63.stderr)
            self.assertIn("v63_36slot", m_v63.read_text(encoding="utf-8"))

        # GPU slot exhaustion warning surfaced cleanly
        nospace = mod.evaluate_v63_window_obs_klog(
            "PONG ADRENO: client bili-universal open failed kIOReturnNoSpace (0xe00002d5)\n"
        )
        self.assertEqual(nospace["gpu_nospace_hits"], 1)
        self.assertTrue(any("0xe00002d5" in w for w in nospace["warnings"]))


    # ---- Host Task #23: compositor_stall strict gate + DU-176 gpu_window_slots + Phase 99A safari_sync_guard ----
    @staticmethod
    def _load_smoke_mod(name: str = "zizhan_smoke_task23") -> object:
        spec = importlib.util.spec_from_file_location(name, SMOKE)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    @staticmethod
    def _zc_mode2(frames: int, saved: int, tag: str = "64") -> str:
        return (
            f"PONG ZC {tag}: frames {frames} in-place 85, fence wait avg 600 max 9000 us "
            f"(timeouts 0, mode 2 saved {saved}), latch wait avg 1000 max 8000 us (timeouts 0)"
        )

    _STALL_SEQ = [
        (5696, 971), (6272, 1217), (6848, 1432),
        (7424, 1633), (7616, 1825), (7744, 1953), (8064, 2273), (14272, 8481),
    ]
    _HEALTHY_SEQ = [(64, 33), (128, 69), (192, 115), (512, 263), (1152, 354), (4032, 633), (9024, 988)]
    _SAFARI_INST_TAB = (
        "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[WBTabGroupSyncAgentProxy _remoteObjectProxy] "
        "(lock=+8 conn=+16 proto=none)"
    )
    _SAFARI_INST_WBS = (
        "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[WBSSafariBookmarksSyncAgentConnection remoteObjectProxy] "
        "(lock=+16 conn=+8 proto=WBSSafariBookmarksSyncAgentProtocol)"
    )
    _SAFARI_ERR3 = (
        "com.apple.xpc.launchd|2026-12-19 03:57:0{n}.612293 (user/501) <Warning>: failed lookup: "
        "name = com.apple.SafariBookmarksSyncAgent, requestor = MobileSafari[334], error = 3: No such process"
    )

    def test_task23_compositor_stall_strict_gate_go_vs_block(self) -> None:
        mod = self._load_smoke_mod()
        stall_lines = [self._zc_mode2(f, sv) for f, sv in self._STALL_SEQ]
        stall_klog = BUILD_KLOG(extra_lines=stall_lines)

        # Default (non-strict): stays GO, warning + full telemetry passthrough, backward compatible.
        loose = mod.evaluate_klog_gate(stall_klog, label="stall")
        self.assertEqual(loose["gate_verdict"], "GO", loose["blockers"])
        self.assertEqual(loose["blockers"], [])
        self.assertFalse(loose["strict_compositor_stall"])
        cs = loose["compositor_stall"]
        self.assertTrue(cs["detected"])
        self.assertEqual(cs["max_streak_frames"], 6848)
        self.assertEqual((cs["start_frame"], cs["end_frame"]), (7424, 14272))
        self.assertTrue(any("compositor_stall" in w for w in loose["warnings"]), loose["warnings"])

        # Strict: BLOCK with a precise Chinese blocker (streak frames + start..end), no misleading generic FAIL line.
        strict = mod.evaluate_klog_gate(stall_klog, label="stall", strict_compositor_stall=True)
        self.assertEqual(strict["gate_verdict"], "BLOCK")
        self.assertTrue(strict["strict_compositor_stall"])
        self.assertEqual(len(strict["blockers"]), 1, strict["blockers"])
        self.assertIn("合成器停摆", strict["blockers"][0])
        self.assertIn("6848", strict["blockers"][0])
        self.assertIn("7424..14272", strict["blockers"][0])
        self.assertTrue(strict["compositor_stall"]["detected"])
        self.assertTrue(strict["doctor"]["compositor_stall"]["gate_failed"])

        # Clean klog stays GO even in strict mode.
        healthy_klog = BUILD_KLOG(extra_lines=[self._zc_mode2(f, sv) for f, sv in self._HEALTHY_SEQ])
        clean = mod.evaluate_klog_gate(healthy_klog, label="clean", strict_compositor_stall=True)
        self.assertEqual(clean["gate_verdict"], "GO", clean["blockers"])
        self.assertFalse(clean["compositor_stall"]["detected"])
        self.assertEqual(clean["compositor_stall"]["max_streak_frames"], 0)

        # Report + Markdown passthrough (non-strict GO keeps stall details; strict BLOCK shows blocker).
        rep_loose = mod._assemble_report("stall", "klog-only", [], list(loose["blockers"]), loose, None)
        self.assertEqual(rep_loose["verdict"], "GO")
        self.assertTrue(rep_loose["compositor_stall"]["detected"])
        md_loose = mod.render_gate_markdown(rep_loose)
        self.assertIn("合成器停摆", md_loose)
        self.assertIn("DETECTED", md_loose)
        self.assertIn("7424..14272", md_loose)
        self.assertIn("默认仅告警", md_loose)
        rep_strict = mod._assemble_report("stall", "klog-only", [], list(strict["blockers"]), strict, None)
        self.assertEqual(rep_strict["verdict"], "BLOCK")
        md_strict = mod.render_gate_markdown(rep_strict)
        self.assertIn("严格门禁", md_strict)
        self.assertIn("BLOCK ATTENDED", md_strict)
        self.assertIn("合成器停摆严格门禁拦截", md_strict)
        md_clean = mod.render_gate_markdown(mod._assemble_report("clean", "klog-only", [], [], clean, None))
        self.assertIn("`CLEAN`", md_clean)

    def test_task23_gpu_window_slots_du176_maps_states(self) -> None:
        mod = self._load_smoke_mod()
        cases = [
            ("OK_384", ["PONG ADRENO: client Maps slot 3 window 384 MiB", "PONG ADRENO: client backboardd slot 0 window 640 MiB"], 384),
            ("LEGACY_256", ["PONG ADRENO: client Maps slot 4 window 256 MiB"], 256),
            ("ABSENT", ["PONG ADRENO: client backboardd slot 0 window 640 MiB"], None),
        ]
        for status, lines, mib in cases:
            with self.subTest(status=status):
                gate = mod.evaluate_klog_gate(BUILD_KLOG(extra_lines=lines), label=status)
                self.assertEqual(gate["gate_verdict"], "GO", gate["blockers"])
                gws = gate["gpu_window_slots"]
                self.assertEqual(gws["maps_status"], status)
                self.assertEqual(gws["maps_window_mib"], mib)
                self.assertIn("clients", gws)
                # Backward-compatible v63 summary keeps every pre-existing key and adds the DU-176 observation fields.
                v63 = gate["v63_window_obs"]
                for key in ("target_slot_count", "layout_profile", "slot_events", "max_slot_seen", "gpu_nospace_hits", "obs_annotations", "warnings"):
                    self.assertIn(key, v63)
                self.assertEqual(v63["maps_status"], status)
                self.assertEqual(v63["maps_window_mib"], mib)
                md = mod.render_gate_markdown(mod._assemble_report(status, "klog-only", [], [], gate, None))
                self.assertIn("DU-176 gpu_window_slots", md)
                self.assertIn(f"`{status}`", md)
                if mib is not None:
                    self.assertIn(f"Maps={mib}MiB", md)
        ok = mod.evaluate_klog_gate(BUILD_KLOG(extra_lines=cases[0][1]), label="ok")
        self.assertEqual(ok["gpu_window_slots"]["clients"]["Maps"]["slot"], 3)
        self.assertEqual(ok["gpu_window_slots"]["clients"]["backboardd"]["max_window_mib"], 640)
        legacy = mod.evaluate_klog_gate(BUILD_KLOG(extra_lines=cases[1][1]), label="legacy")
        self.assertTrue(any("DU-176" in w for w in legacy["warnings"]), legacy["warnings"])

    def test_task32_live_window_probe_rendered_in_gate_markdown(self) -> None:
        mod = self._load_smoke_mod("zizhan_smoke_task32")
        cases = (
            (360, "TRUE_LIVE_DEMAND"),
            (140, "FRAGMENTATION_OR_DEFERRED_REAP"),
        )
        for lp, diag in cases:
            with self.subTest(diag=diag):
                gate = mod.evaluate_klog_gate(BUILD_KLOG(extra_lines=_v65_maps_lines(lp)), label=diag)
                lwp = gate["gpu_window_slots"]["live_window_probe"]
                self.assertEqual(lwp["maps_diagnosis"], diag)
                md = mod.render_gate_markdown(mod._assemble_report(diag, "klog-only", [], [], gate, None))
                self.assertIn("DU-176 gpu_window_slots", md)
                self.assertIn(f"live_probe={diag} (Maps live_peak={lp} MiB)", md)
        # Legacy v63/v64 log: observed=False -> markdown has no live_probe text.
        legacy = mod.evaluate_klog_gate(
            BUILD_KLOG(extra_lines=["PONG ADRENO: client Maps slot 3 window 384 MiB",
                                    "PONG ADRENO: client Maps closed slot 3 peak 383 of 384 MiB"]),
            label="legacy",
        )
        self.assertFalse(legacy["gpu_window_slots"]["live_window_probe"]["observed"])
        md_l = mod.render_gate_markdown(mod._assemble_report("legacy", "klog-only", [], [], legacy, None))
        self.assertIn("DU-176 gpu_window_slots", md_l)
        self.assertNotIn("live_probe", md_l)

    def test_task23_safari_sync_guard_armed_disabled_absent(self) -> None:
        mod = self._load_smoke_mod()
        armed_lines = [self._SAFARI_INST_TAB, self._SAFARI_INST_WBS] + [self._SAFARI_ERR3.format(n=n) for n in range(1, 4)]
        armed = mod.evaluate_klog_gate(BUILD_KLOG(extra_lines=armed_lines), label="armed")
        self.assertEqual(armed["gate_verdict"], "GO", armed["blockers"])
        ssg = armed["safari_sync_guard"]
        self.assertEqual(ssg["status"], "ARMED")
        self.assertEqual(ssg["error3_count"], 3)
        self.assertTrue(ssg["all_slots_installed"])
        self.assertEqual(ssg["error3_pids"], [334])
        md = mod.render_gate_markdown(mod._assemble_report("armed", "klog-only", [], [], armed, None))
        self.assertIn("Phase 99A", md)
        self.assertIn("`ARMED`", md)
        self.assertIn("`error=3` 存活=`3` 次", md)

        disabled = mod.evaluate_klog_gate(
            BUILD_KLOG(extra_lines=[self._SAFARI_INST_WBS, "Pong UI18: MobileSafari SyncAgent UAF guard disabled (zizhan_safari_sync_lock=0)", self._SAFARI_ERR3.format(n=1)]),
            label="disabled",
        )
        self.assertEqual(disabled["gate_verdict"], "GO", disabled["blockers"])
        self.assertEqual(disabled["safari_sync_guard"]["status"], "DISABLED")
        self.assertEqual(disabled["safari_sync_guard"]["error3_count"], 1)
        md_dis = mod.render_gate_markdown(mod._assemble_report("disabled", "klog-only", [], [], disabled, None))
        self.assertIn("`DISABLED`", md_dis)

        absent = mod.evaluate_klog_gate(BUILD_KLOG(), label="absent")
        self.assertEqual(absent["gate_verdict"], "GO", absent["blockers"])
        self.assertEqual(absent["safari_sync_guard"]["status"], "ABSENT")
        self.assertEqual(absent["safari_sync_guard"]["error3_count"], 0)
        md_abs = mod.render_gate_markdown(mod._assemble_report("absent", "klog-only", [], [], absent, None))
        self.assertIn("`ABSENT`", md_abs)
        self.assertIn("`error=3` 存活=`0` 次", md_abs)

        # Single source of truth: the very same extractor as telemetry-snap (Task #22).
        snap_spec = importlib.util.spec_from_file_location("zizhan_snap_t23", REPO / "tools/zizhan/mac/zizhan-telemetry-snap.py")
        assert snap_spec is not None and snap_spec.loader is not None
        snap = importlib.util.module_from_spec(snap_spec)
        snap_spec.loader.exec_module(snap)
        text = "\n".join(armed_lines) + "\n"
        self.assertEqual(snap._derive_safari_sync_guard_summary(text), mod.TELEMETRY_SNAP._derive_safari_sync_guard_summary(text))

    def test_task23_cli_strict_compositor_stall_flag_and_klog_only_e2e(self) -> None:
        mod = self._load_smoke_mod()
        parser = mod.build_parser()
        self.assertFalse(parser.parse_args([]).strict_compositor_stall)
        self.assertTrue(parser.parse_args(["--strict-compositor-stall"]).strict_compositor_stall)
        self.assertFalse(parser.parse_args(["--klog-only", "x.txt"]).strict_compositor_stall)

        stall_lines = [self._zc_mode2(f, sv) for f, sv in self._STALL_SEQ]
        with tempfile.TemporaryDirectory(prefix="zizhan-smoke-t23-") as td:
            tdp = Path(td)
            kp = tdp / "stall.klog"
            kp.write_bytes(BUILD_KLOG(extra_lines=stall_lines + [self._SAFARI_INST_TAB, self._SAFARI_INST_WBS, self._SAFARI_ERR3.format(n=1)]))
            j1 = tdp / "loose.json"
            r1 = self._run_smoke(["--klog-only", str(kp), "--json", str(j1), "--quiet"])
            self.assertEqual(r1.returncode, 0, r1.stderr)
            d1 = json.loads(j1.read_text(encoding="utf-8"))
            self.assertEqual(d1["verdict"], "GO")
            self.assertFalse(d1["strict_compositor_stall"])
            self.assertTrue(d1["compositor_stall"]["detected"])
            self.assertEqual(d1["safari_sync_guard"]["status"], "ARMED")
            self.assertIn("maps_status", d1["gpu_window_slots"])

            j2 = tdp / "strict.json"
            m2 = tdp / "strict.md"
            r2 = self._run_smoke(["--klog-only", str(kp), "--strict-compositor-stall", "--json", str(j2), "--md", str(m2), "--quiet"])
            self.assertEqual(r2.returncode, 1, r2.stderr)
            d2 = json.loads(j2.read_text(encoding="utf-8"))
            self.assertEqual(d2["verdict"], "BLOCK")
            self.assertFalse(d2["attended_ready"])
            self.assertTrue(d2["strict_compositor_stall"])
            self.assertTrue(any("7424..14272" in b for b in d2["blockers"]), d2["blockers"])
            md2 = m2.read_text(encoding="utf-8")
            self.assertIn("BLOCK ATTENDED", md2)
            self.assertIn("合成器停摆", md2)

            kc = tdp / "clean.klog"
            kc.write_bytes(BUILD_KLOG(extra_lines=[self._zc_mode2(f, sv) for f, sv in self._HEALTHY_SEQ]))
            r3 = self._run_smoke(["--klog-only", str(kc), "--strict-compositor-stall", "--quiet"])
            self.assertEqual(r3.returncode, 0, r3.stderr)


if __name__ == "__main__":
    unittest.main()
