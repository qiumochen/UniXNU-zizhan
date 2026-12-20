#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-gyromag2.py (DU-543/DU-599/DU-734)."""
from __future__ import annotations

import contextlib
import http.server
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace
import tempfile
import threading
import unittest

WT = Path(__file__).resolve().parents[3]
RUNNER = WT / "tools/zizhan/mac/run-wave-gyromag2.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("run_wave_gyromag2", RUNNER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RunWaveGyroMag2Tests(unittest.TestCase):
    def test_dry_run_cli(self) -> None:
        cp = subprocess.run(
            [sys.executable, str(RUNNER), "--dry-run", "--sample-sec", "15"],
            capture_output=True,
            text=True,
            check=True,
        )
        doc = json.loads(cp.stdout)
        self.assertTrue(doc["ok"])
        self.assertTrue(doc["dry_run"])
        self.assertEqual(doc["sample_sec"], 15)

    def test_mock_debugd_end_to_end(self) -> None:
        mod = _load_runner()
        opened: list[str] = []
        klog_payload = (
            "Darwin Kernel Version 24.6.0\n"
            "Pong UI18: native home request accepted=1\n"
            "Zizhan sensors HID: gyro opened compass opened compass_type=2\n"
            "ZIZHAN_COMPAT_SENSORS40_P1: acc=120 gyr=118 mag=112 dm=105 avail=1/1/1/1\n"
            "ZIZHAN_COMPAT_SENSORS40: ok=1 sec=10 p1=120/118/112/105 tot=460/455/440/410 post_resumed=1\n"
        ).encode("utf-8")
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x44" * 9000

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/api/status"):
                    body = json.dumps({"ok": True, "display_power": 1}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/api/screenshot"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(png_bytes)))
                    self.end_headers()
                    self.wfile.write(png_bytes)
                elif self.path.startswith("/api/klog"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(klog_payload)))
                    self.end_headers()
                    self.wfile.write(klog_payload)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self) -> None:
                opened.append(self.path)
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            orig_sleep = mod.time.sleep
            mod.time.sleep = lambda _s: None
            try:
                with tempfile.TemporaryDirectory() as td:
                    out_dir = Path(td) / "wave-gm2"
                    cli = mod.GyroMagClient("127.0.0.1", port, "tok1234567890abcdef")
                    res = mod.run_wave_gyromag2(
                        cli,
                        out_dir,
                        sample_sec=10,
                        sleep_s=5,
                        initial_wait_s=1.0,
                        reboot_android=True,
                    )
                    self.assertEqual(res["verify"]["verdict"], "PASS")
                    s40 = res["verify"]["sensors40_health"]
                    self.assertTrue(s40["hid_compass_typed_mode"])
                    self.assertEqual(s40["gyr_max"], 455)
                    self.assertEqual(s40["mag_max"], 440)
                    self.assertTrue(s40["post_resumed"])
                    self.assertTrue(any("target=unlock" in u for u in opened))
                    self.assertTrue(any("sensors40" in u for u in opened))
                    self.assertTrue(any("op=key" in u and "name=power" in u and "repeat_after_ms=" in u for u in opened))
                    self.assertTrue(any("/api/reboot?target=android" in u for u in opened))
            finally:
                mod.time.sleep = orig_sleep
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cli_strict_compositor_stall_default_and_toggle(self) -> None:
        mod = _load_runner()
        args = mod.build_parser().parse_args([])
        self.assertIs(args.strict_compositor_stall, True)
        self.assertIs(mod.build_parser().parse_args(["--no-strict-compositor-stall"]).strict_compositor_stall, False)
        self.assertIs(mod.build_parser().parse_args(["--strict-compositor-stall"]).strict_compositor_stall, True)
        for extra, want in (([], True), (["--no-strict-compositor-stall"], False)):
            cp = subprocess.run(
                [sys.executable, str(RUNNER), "--dry-run", *extra], capture_output=True, text=True, check=True
            )
            self.assertIs(json.loads(cp.stdout)["strict_compositor_stall"], want)

    def _run_with_stub_verify(self, verify_fn, **kw):
        mod = _load_runner()
        mod.time.sleep = lambda _s: None

        class _Cli:
            consec_fail = 0
            host = "127.0.0.1"

            def get_status(self, *a, **k):
                return {"ok": True, "display_power": 1}

            def open_target(self, *a, **k):
                return 200

            def swipe(self, *a, **k):
                return 200

            def shot(self, *a, **k):
                return 200

            def power_sleep_wake(self, *a, **k):
                return 200

            def pull_klog(self, dest, *a, **k):
                Path(dest).write_bytes(b"klog")
                return 4

            def reboot_android(self):
                return 200

        class _Z:
            pass

        z = _Z()
        z.verify_wave_dir = verify_fn
        mod.load_zctl = lambda: z
        with tempfile.TemporaryDirectory() as td:
            return mod.run_wave_gyromag2(_Cli(), Path(td) / "w", sample_sec=3, sleep_s=0, initial_wait_s=0.0, **kw)

    def test_compositor_stall_fails_wave_and_exposes_telemetry(self) -> None:
        calls: list[bool] = []
        stall = {"status": "OK", "detected": True, "gate_failed": True, "max_streak_frames": 17}
        slots = {"status": "OK", "maps_status": "PASS"}
        guard = {"status": "OK"}

        def _verify(out_dir, *, allow_boot_dhcp_warn=False, strict_compositor_stall=False):
            calls.append(strict_compositor_stall)
            return {
                "verdict": "PASS", "sensors40_health": {},
                "compositor_stall": stall, "gpu_window_slots": slots, "safari_sync_guard": guard,
            }

        res = self._run_with_stub_verify(_verify)
        self.assertEqual(calls, [True])
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["failure_reasons"], ["compositor_stall_detected:17"])
        self.assertEqual((res["compositor_stall"], res["gpu_window_slots"], res["safari_sync_guard"]), (stall, slots, guard))
        self.assertTrue(res["strict_compositor_stall"])

        calls.clear()
        res2 = self._run_with_stub_verify(_verify, strict_compositor_stall=False)
        self.assertEqual(calls, [False])
        self.assertEqual(res2["verdict"], "PASS")
        self.assertEqual(res2["failure_reasons"], [])
        self.assertEqual(res2["compositor_stall"], stall)

    def test_clean_and_legacy_verify_stay_pass(self) -> None:
        clean = {"detected": False, "gate_failed": False, "status": "OK"}

        def _clean(out_dir, *, allow_boot_dhcp_warn=False, strict_compositor_stall=False):
            return {"verdict": "PASS", "compositor_stall": clean}

        res = self._run_with_stub_verify(_clean)
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["compositor_stall"], clean)
        self.assertIsNone(res["gpu_window_slots"])

        def _legacy(out_dir, allow_boot_dhcp_warn=False):
            return {"verdict": "PASS_WITH_WARNINGS"}

        res2 = self._run_with_stub_verify(_legacy)
        self.assertEqual(res2["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(res2["failure_reasons"], [])
        self.assertIsNone(res2["compositor_stall"])
        self.assertIsNone(res2["safari_sync_guard"])

    def test_main_exit_code_follows_wave_verdict(self) -> None:
        mod = _load_runner()
        outcomes = iter([
            {"verdict": "FAIL", "klog_bytes": 1, "verify": {}},
            {"verdict": "PASS", "klog_bytes": 1, "verify": {}},
        ])
        mod.load_token = lambda *a, **k: "tok"

        class _Z:
            @staticmethod
            def discover_host(*a, **k):
                return "127.0.0.1"

        mod.load_zctl = lambda: _Z()
        mod.run_wave_gyromag2 = lambda *a, **k: next(outcomes)
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            argv = ["--host", "127.0.0.1", "--out-dir", td]
            self.assertEqual(mod.main(argv), 1)
            self.assertEqual(mod.main(argv), 0)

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
                    try:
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

    def test_host48_http_exceptions_count_toward_circuit_breaker_not_crash(self) -> None:
        payloads = {
            "incomplete_read": b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nConnection: close\r\n\r\nshort",
            "bad_status_line": b"this is not http\r\n\r\n",
        }
        mod = _load_runner()
        for label, payload in payloads.items():
            port, shutdown = self._serve_payload(payload)
            try:
                client = mod.GyroMagClient("127.0.0.1", port, "tok", timeout=2.0, max_consec_fail=3)
                self.assertEqual(client.req("GET", "/api/status")[0], 0, label)
                self.assertEqual(client.consec_fail, 1, label)
                self.assertEqual(client.req("GET", "/api/status")[0], 0, label)
                with self.assertRaises(RuntimeError, msg=label) as cm:
                    client.req("GET", "/api/status")
                self.assertIn("circuit_breaker:3", str(cm.exception), label)
                if label == "incomplete_read":
                    self.assertIn("IncompleteRead", str(cm.exception), label)
                status = client.get_status(timeout=2.0, check_breaker=False)
                self.assertIs(status["ok"], False, label)
            finally:
                shutdown()

    def test_host48_full_response_body_counts_as_success(self) -> None:
        payload = b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nbody"
        mod = _load_runner()
        port, shutdown = self._serve_payload(payload)
        try:
            client = mod.GyroMagClient("127.0.0.1", port, "tok", timeout=2.0, max_consec_fail=3)
            client.consec_fail = 2
            self.assertEqual(client.req("GET", "/api/status"), (200, b"body"))
            self.assertEqual(client.consec_fail, 0)
        finally:
            shutdown()

    def test_host48_summary_write_is_atomic(self) -> None:
        mod = _load_runner()
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "summary.json"
            mod._write_json_atomic(target, {"ok": 1})
            self.assertEqual(target.read_text(encoding="utf-8"), '{\n  "ok": 1\n}\n')
            real_replace = os.replace

            def boom(src, dst):
                raise OSError("simulated kill before rename")

            os.replace = boom
            try:
                with self.assertRaises(OSError):
                    mod._write_json_atomic(target, {"ok": 2})
            finally:
                os.replace = real_replace
            self.assertEqual(target.read_text(encoding="utf-8"), '{\n  "ok": 1\n}\n')
            self.assertEqual([p.name for p in Path(td).iterdir()], ["summary.json"])
        src = RUNNER.read_text(encoding="utf-8")
        self.assertNotIn('"summary.json").write_text(', src)

    def test_host48_runner_error_leaves_explicit_fail_summary_over_stale_pass(self) -> None:
        mod = _load_runner()

        class _Cli:
            consec_fail = 0
            host = "127.0.0.1"

            def __init__(self) -> None:
                self.shots: list[Path] = []

            def get_status(self, *a, **k):
                return {"ok": True, "display_power": 1}

            def open_target(self, target: str) -> int:
                if target.startswith("zizhancompat://"):
                    raise ConnectionResetError("device dropped mid-run")
                return 200

            def swipe(self, *a, **k):
                return 200

            def shot(self, dest: Path, *a, **k) -> int:
                self.shots.append(dest)
                dest.write_bytes(b"\x89PNG\r\n\x1a\n" + b"s" * 1100)
                return 200

            def power_sleep_wake(self, *a, **k):
                return 200

            def pull_klog(self, dest: Path, *a, **k) -> int:
                dest.write_bytes(b"k")
                return 1

            def reboot_android(self):
                return 200

        orig_sleep = mod.time.sleep
        mod.time.sleep = lambda _s: None
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "wave"
                out_dir.mkdir()
                (out_dir / "summary.json").write_text(json.dumps({"verdict": "PASS"}), encoding="utf-8")
                cli = _Cli()
                res = mod.run_wave_gyromag2(cli, out_dir, sample_sec=3, sleep_s=0, initial_wait_s=0.0)
                self.assertEqual(res["verdict"], "FAIL")
                self.assertIn("ConnectionResetError", res["error"])
                self.assertEqual(res["failure_reasons"], ["runner_error:ConnectionResetError"])
                disk = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(disk["verdict"], "FAIL")
                self.assertIn("01-unlocked.png", disk["shots"])
                self.assertEqual(cli.shots, [out_dir / "shots" / "01-unlocked.png"])
                self.assertEqual([p.name for p in out_dir.rglob("*.tmp")], [])
        finally:
            mod.time.sleep = orig_sleep

    def test_host48_shot_rejects_truncated_or_non_png_payload(self) -> None:
        cases = (b"not-a-png" * 700, b"\x89PNG\r\n\x1a\n" + b"s" * 200)
        mod = _load_runner()
        for payload in cases:
            body = b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(payload)).encode() + b"\r\nConnection: close\r\n\r\n" + payload
            port, shutdown = self._serve_payload(body)
            try:
                client = mod.GyroMagClient("127.0.0.1", port, "tok", timeout=2.0, max_consec_fail=99)
                with tempfile.TemporaryDirectory() as td:
                    dest = Path(td) / "shot.png"
                    self.assertEqual(client.shot(dest), 200)
                    self.assertFalse(dest.exists())
            finally:
                shutdown()

    def test_host48_pull_klog_keeps_prior_chunks_on_final_connection_drop(self) -> None:
        mod = _load_runner()
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "klog.txt"
            calls = 0

            def fake_open(req, timeout=None):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return contextlib.nullcontext(
                        SimpleNamespace(status=200, read=lambda: b"first", headers={"X-Zizhan-Next-Seq": "2"})
                    )
                raise http.client.IncompleteRead(b"partial")

            saved_open = mod.OPENER.open
            mod.OPENER.open = fake_open
            try:
                client = mod.GyroMagClient("127.0.0.1", 1, "tok")
                self.assertEqual(client.pull_klog(dest), 5)
                self.assertEqual(dest.read_bytes(), b"first")
            finally:
                mod.OPENER.open = saved_open


if __name__ == "__main__":
    unittest.main()
