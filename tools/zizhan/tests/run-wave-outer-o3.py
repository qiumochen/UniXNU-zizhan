#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-outer-o3.py (DU-813 / DU-814)."""
from __future__ import annotations

import http.server
import http.client
import importlib.util
import json
import socket
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-outer-o3.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_outer_o3_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRunWaveOuterO3(unittest.TestCase):
    def test_dry_run_and_silence_invariants(self) -> None:
        mod = _load_mod()
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in ("zizhancompat://audio", "zizhancompat://haptics", "zizhan_audio_attended"):
            self.assertNotIn(forbidden, src)
        self.assertEqual(mod.main(["--dry-run"]), 0)

    def test_mock_e2e_o3_roundtrip_pass_and_wifi_drop_fail(self) -> None:
        mod = _load_mod()
        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
        state = {
            "klog": (
                "Darwin Kernel Version 24.6.0\n"
                "ZIZHAN_OUTER_NATIVE: REGISTERED 1:1 1080x2520 present hook (opt-in zizhan_outer_native=3)\n"
                "MiniIOMobileFramebuffer: O-3 single TimingElement published (1080x2520 ID=1)\n"
                "MiniIOMobileFramebuffer: O-3 soft-reload backboardd signaled (target=1080x2520)\n"
                "ZIZHAN_OUTER_NATIVE: frame #1 1080x2520 stride=4352 rows=2520 dst=0xb8fc9900\n"
                "ZIZHAN_OUTER_NATIVE: frame #326 1080x2520 stride=4352 rows=2520 dst=0xb8fc9900\n"
                "Zizhan lockdate: layout #1 landscapeFont=0 mode=0\n"
                "Zizhan lockdate: view L0 SBFLockScreenDateView frame=0.0/0.0/540.0/1260.0\n"
                "MiniIOMobileFramebuffer: O-3 single TimingElement published (2160x1916 ID=1)\n"
                "MiniIOMobileFramebuffer: O-3 soft-reload backboardd signaled (target=2160x1916)\n"
                "ZIZHAN_OUTER_TOUCH_LIVE: DOWN events=14 posted=14\n"
            ),
            "outer_taps": 0,
            "inner_dim_once": True,
        }

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                p = urllib.parse.urlparse(self.path)
                if p.path == "/api/status":
                    pwr = 0 if state["inner_dim_once"] else 1
                    state["inner_dim_once"] = False
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(
                        f'{{"ok":true,"inner_display_pwr":{pwr},"outer_active_view":3,"lid_closed":1}}'.encode("utf-8")
                    )
                elif p.path == "/api/screenshot":
                    self.send_response(200)
                    self.send_header("X-Zizhan-Width", "1080")
                    self.send_header("X-Zizhan-Height", "2520")
                    self.end_headers()
                    self.wfile.write(fake_png)
                elif p.path == "/api/klog":
                    qs = urllib.parse.parse_qs(p.query)
                    since = int((qs.get("since") or ["0"])[0])
                    payload = state["klog"].encode("utf-8") if since == 0 else b""
                    self.send_response(200)
                    self.send_header("X-Zizhan-Next-Seq", str(since + len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                p = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(p.query)
                if p.path == "/api/input" and (qs.get("panel") or [""])[0] == "outer":
                    state["outer_taps"] += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = mod.OuterO3Client("127.0.0.1", port, "tok")
                r1 = mod.run_wave_outer_o3(
                    cli,
                    Path(td) / "pass",
                    respring_tap_interval_s=0.0,
                    respring_timeout_s=2.0,
                    respring_poll_s=0.0,
                    settle_s=0.0,
                    reconnect_initial_delay_s=0.0,
                    reconnect_poll_s=0.0,
                )
                self.assertTrue(r1["ok"])
                self.assertTrue(r1["o3_enter"]["springboard_ready"])
                self.assertEqual(r1["o3_health"]["native_frame_max"], 326)
                self.assertEqual(r1["o3_health"]["outer_touch_posted"], 14)
                self.assertGreaterEqual(state["outer_taps"], 3)

                state["klog"] += "PONG WIFI: link down reason=4\n"
                r2 = mod.run_wave_outer_o3(
                    cli,
                    Path(td) / "fail_wifi",
                    respring_tap_interval_s=0.0,
                    respring_timeout_s=2.0,
                    respring_poll_s=0.0,
                    settle_s=0.0,
                    reconnect_initial_delay_s=0.0,
                    reconnect_poll_s=0.0,
                )
                self.assertFalse(r2["ok"])
                self.assertEqual(r2["o3_health"]["wifi_disconnect_count"], 1)

                # Partial klog fetch error must still persist o3-report.json without crashing.
                orig_fetch = cli.fetch_klog
                cli.fetch_klog = lambda max_chunks=96: (_ for _ in ()).throw(TimeoutError("simulated"))
                try:
                    r3 = mod.run_wave_outer_o3(
                        cli,
                        Path(td) / "klog_timeout",
                        respring_tap_interval_s=0.0,
                        respring_timeout_s=2.0,
                        respring_poll_s=0.0,
                        settle_s=0.0,
                        reconnect_initial_delay_s=0.0,
                        reconnect_poll_s=0.0,
                    )
                    self.assertFalse(r3["ok"])
                    self.assertIn("simulated", r3.get("klog_fetch_error", ""))
                    self.assertTrue((Path(td) / "klog_timeout/o3-report.json").exists())
                finally:
                    cli.fetch_klog = orig_fetch
        finally:
            srv.shutdown()
            srv.server_close()

    @staticmethod
    def _serve_payload(payload: bytes):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(5.0)
        stop = threading.Event()

        def loop() -> None:
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                try:
                    conn.settimeout(2.0)
                    conn.recv(65536)
                    conn.sendall(payload)
                except OSError:
                    pass
                finally:
                    conn.close()

        th = threading.Thread(target=loop, daemon=True)
        th.start()

        def shutdown() -> None:
            stop.set()
            srv.close()
            th.join(timeout=3.0)

        return srv.getsockname()[1], shutdown

    def test_host48_http_exceptions_are_reported_as_connection_failures(self) -> None:
        mod = _load_mod()
        payloads = {
            "incomplete_read": b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nConnection: close\r\n\r\nshort",
            "bad_status_line": b"this is not http\r\n\r\n",
        }
        for label, payload in payloads.items():
            port, shutdown = self._serve_payload(payload)
            try:
                cli = mod.OuterO3Client("127.0.0.1", port, "tok", timeout=2.0)
                for _ in range(3):
                    with self.assertRaises(http.client.HTTPException, msg=label):
                        cli.req("GET", "/api/status")
            finally:
                shutdown()

    def test_host48_runner_error_writes_atomic_fail_report(self) -> None:
        mod = _load_mod()

        class _FailCli:
            def json_req(self, *args, **kwargs):
                raise RuntimeError("runner exploded")

            def fetch_klog(self, *args, **kwargs):
                return b""

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "wave-o3-error"
            rep = mod.run_wave_outer_o3(_FailCli(), out_dir, settle_s=0.0)
            self.assertFalse(rep["ok"])
            self.assertIn("RuntimeError", rep["error"])
            path = out_dir / "o3-report.json"
            self.assertTrue(path.is_file())
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["ok"])
            self.assertEqual(list(out_dir.glob("o3-report.json.tmp*")), [])

    def test_host48_rejects_invalid_screenshot_payload(self) -> None:
        mod = _load_mod()
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 80
        garbage = b"HTTP body is not a screenshot"

        class _Cli:
            def __init__(self):
                self.flip = False

            def req(self, *args, **kwargs):
                return 200, {"x-zizhan-width": "1080"}, garbage if self.flip else png

        with tempfile.TemporaryDirectory() as td:
            cli = _Cli()
            path = Path(td) / "outer.png"
            valid = mod.save_shot(cli, "outer", path)
            self.assertTrue(valid["valid_png"])
            self.assertTrue(path.is_file())
            cli.flip = True
            invalid = mod.save_shot(cli, "outer", Path(td) / "bad.png")
            self.assertFalse(invalid["valid_png"])
            self.assertFalse((Path(td) / "bad.png").exists())


if __name__ == "__main__":
    unittest.main()
