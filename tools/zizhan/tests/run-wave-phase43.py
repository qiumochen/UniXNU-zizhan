#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-phase43.py (DU-711)."""
from __future__ import annotations

import http.server
import http.client
import importlib.util
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-phase43.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_phase43_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRunWavePhase43(unittest.TestCase):
    def test_dry_run_and_15_apps_strictly_silent(self) -> None:
        mod = _load_mod()
        self.assertEqual(len(mod.DEFAULT_APPS_15), 15)
        self.assertEqual(len(set(mod.DEFAULT_APPS_15)), 15)
        # Ensure zero attended audio/haptics routes or boot-args exist in script
        src_text = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in ("zizhancompat://audio", "zizhancompat://haptics", "zizhan_audio_attended", "zizhan_haptics_dry=0"):
            self.assertNotIn(forbidden, src_text)
        self.assertEqual(mod.main(["--dry-run"]), 0)

    def test_mock_e2e_cam_burst_15apps_and_sleep_stress(self) -> None:
        mod = _load_mod()
        state: dict[str, object] = {"opened": [], "inputs": [], "rebooted": False}
        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/api/status":
                    body = json.dumps({"ok": True, "uptime_ms": 12345, "display_power": 1, "batt_mv": 4380, "cpu_thermal_lvl": 0}).encode()
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body)
                elif parsed.path == "/api/screenshot":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(fake_png)
                elif parsed.path == "/api/klog":
                    qs = urllib.parse.parse_qs(parsed.query)
                    since = int((qs.get("since") or ["0"])[0])
                    payload = b"Darwin Kernel Version 24.6.0\nZIZHAN_COMPAT_GFXPROBE: {\"ok\":true}\n" if since == 0 else b""
                    self.send_response(200)
                    self.send_header("X-Zizhan-Next-Seq", str(since + len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path == "/api/open":
                    state["opened"].append((qs.get("target") or [""])[0])  # type: ignore[union-attr]
                elif parsed.path == "/api/input":
                    state["inputs"].append(parsed.query)  # type: ignore[union-attr]
                elif parsed.path == "/api/reboot":
                    state["rebooted"] = True
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "wave-p43"
                cli = mod.Phase43Client("127.0.0.1", port, "tok")
                rep = mod.run_wave_phase43(
                    cli,
                    out_dir,
                    cam_rounds=5,
                    sleep_rounds=3,
                    sleep_s=0.0,
                    dwell_s=0.0,
                    reboot_android=True,
                )
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["cam_burst_ops"], 10)
                self.assertEqual(len(rep["apps_launched"]), 15)
                self.assertEqual(len(rep["sleep_cycles"]), 3)
                self.assertTrue(all(c["ok"] for c in rep["sleep_cycles"]))
                self.assertGreater(rep["klog_bytes"], 20)
                self.assertTrue(state["rebooted"])
                self.assertTrue((out_dir / "summary.json").is_file())
                self.assertTrue((out_dir / "klog.txt").is_file())
                self.assertEqual(len(list((out_dir / "shots").glob("*.png"))), 8)
                # Ensure unconditional unlock + upward swipe ran even when display_power==1
                self.assertIn("unlock", state["opened"])
                self.assertTrue(any("op=swipe" in q for q in state["inputs"]))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_circuit_breaker_trips_after_3_connection_failures(self) -> None:
        mod = _load_mod()
        # Connect to a closed local port -> should trip after 3 failures
        cli = mod.Phase43Client("127.0.0.1", 1, "tok", timeout=0.5, max_consec_fail=3)
        c1, _ = cli.req("GET", "/api/status")
        self.assertEqual(c1, 0)
        c2, _ = cli.req("GET", "/api/status")
        self.assertEqual(c2, 0)
        with self.assertRaises(RuntimeError) as ctx:
            cli.req("GET", "/api/status")
        self.assertIn("circuit_breaker:3_consecutive_connection_failures", str(ctx.exception))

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

    def test_host48_http_exceptions_count_toward_circuit_breaker(self) -> None:
        mod = _load_mod()
        payloads = {
            "incomplete_read": b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nConnection: close\r\n\r\nshort",
            "bad_status_line": b"this is not http\r\n\r\n",
        }
        for label, payload in payloads.items():
            port, shutdown = self._serve_payload(payload)
            try:
                cli = mod.Phase43Client("127.0.0.1", port, "tok", timeout=2.0, max_consec_fail=3)
                self.assertEqual(cli.req("GET", "/api/status")[0], 0, label)
                self.assertEqual(cli.consec_fail, 1, label)
                self.assertEqual(cli.req("GET", "/api/status")[0], 0, label)
                with self.assertRaises(RuntimeError, msg=label) as ctx:
                    cli.req("GET", "/api/status")
                self.assertIn("circuit_breaker:3", str(ctx.exception), label)
                if label == "incomplete_read":
                    self.assertIn("IncompleteRead", str(ctx.exception), label)
            finally:
                shutdown()

    def test_host48_runner_error_writes_atomic_fail_summary(self) -> None:
        mod = _load_mod()

        class _Cli:
            def req(self, *args, **kwargs):
                raise RuntimeError("runner exploded")

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "wave-p43-error"
            rep = mod.run_wave_phase43(_Cli(), out_dir, cam_rounds=1, sleep_rounds=1, sleep_s=0.0, dwell_s=0.0)
            self.assertFalse(rep["ok"])
            self.assertEqual(rep["abort_reason"], "runner_error:RuntimeError")
            self.assertIn("RuntimeError", rep["error"])
            path = out_dir / "summary.json"
            self.assertTrue(path.is_file())
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["ok"])
            self.assertEqual(list(out_dir.glob("summary.json.tmp*")), [])

    def test_host48_rejects_non_png_and_tiny_screenshots(self) -> None:
        mod = _load_mod()

        class _ReqCli:
            def __init__(self, body):
                self.body = body

            def req(self, *args, **kwargs):
                return 200, self.body

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "shots"
            out_dir.mkdir()
            png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 80
            client = mod.Phase43Client("127.0.0.1", 1, "tok")
            client.req = _ReqCli(png).req
            self.assertGreater(client.shot(out_dir / "ok.png"), 0)
            client.req = _ReqCli(b"not png").req
            self.assertEqual(client.shot(out_dir / "bad.png"), 0)
            client.req = _ReqCli(png[:63]).req
            self.assertEqual(client.shot(out_dir / "tiny.png"), 0)
            self.assertFalse((out_dir / "bad.png").exists())
            self.assertFalse((out_dir / "tiny.png").exists())


if __name__ == "__main__":
    unittest.main()
