#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-vrr10.py (DU-175 / DU-723)."""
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
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-vrr10.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_vrr10_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRunWaveVrr10(unittest.TestCase):
    def test_dry_run_and_silence_invariants(self) -> None:
        mod = _load_mod()
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in ("zizhancompat://audio", "zizhancompat://haptics", "zizhan_audio_attended"):
            self.assertNotIn(forbidden, src)
        self.assertEqual(mod.main(["--dry-run"]), 0)

    def test_mock_e2e_vrr_pass_and_skip_fail(self) -> None:
        mod = _load_mod()
        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
        klog_holder = {"text": (
            "Darwin Kernel Version 24.6.0\n"
            "PONG VRR: opt-in enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)\n"
            "PONG VRR: target=60 res=0 cur=60 to60=5 to120=4 skips=0 q=0\n"
        )}

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                p = urllib.parse.urlparse(self.path)
                if p.path == "/api/status":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"ok":true,"uptime_ms":999,"display_power":1,"batt_mv":4380,"cpu_thermal_lvl":0}')
                elif p.path == "/api/screenshot":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(fake_png)
                elif p.path == "/api/klog":
                    qs = urllib.parse.parse_qs(p.query)
                    since = int((qs.get("since") or ["0"])[0])
                    payload = klog_holder["text"].encode("utf-8") if since == 0 else b""
                    self.send_response(200)
                    self.send_header("X-Zizhan-Next-Seq", str(since + len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = mod.VrrClient("127.0.0.1", port, "tok")
                out1 = Path(td) / "pass"
                r1 = mod.run_wave_vrr10(cli, out1, rounds=2, idle_dwell_s=0.0, active_swipes=2, sleep_every=2, sleep_s=0.0)
                self.assertTrue(r1["ok"])
                self.assertEqual(r1["vrr_health"]["to60_max"], 5)
                self.assertEqual(r1["vrr_health"]["to120_max"], 4)
                self.assertEqual(r1["vrr_health"]["errors"], 0)

                # Simulate skips=2 -> must fail ok verdict
                klog_holder["text"] = (
                    "Darwin Kernel Version 24.6.0\n"
                    "PONG VRR: opt-in enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)\n"
                    "PONG VRR: target=60 res=0 cur=60 to60=5 to120=4 skips=2 q=0\n"
                )
                out2 = Path(td) / "fail_skips"
                r2 = mod.run_wave_vrr10(cli, out2, rounds=2, idle_dwell_s=0.0, active_swipes=2, sleep_every=0, sleep_s=0.0)
                self.assertFalse(r2["ok"])
                self.assertEqual(r2["vrr_health"]["skips_max"], 2)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cli_strict_compositor_stall_default_and_toggle(self) -> None:
        mod = _load_mod()
        seen: list[bool] = []
        orig = mod.run_wave_vrr10
        mod.run_wave_vrr10 = lambda cli, out_dir, **kw: (seen.append(kw["strict_compositor_stall"]) or {"ok": True})
        mod.wait_debugd_ready = lambda *a, **k: {}
        try:
            import contextlib
            import io

            with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
                base = ["--host", "127.0.0.1", "--out-dir", td, "--initial-wait-s", "0"]
                self.assertEqual(mod.main(base), 0)
                self.assertEqual(mod.main(base + ["--no-strict-compositor-stall"]), 0)
                self.assertEqual(mod.main(base + ["--strict-compositor-stall"]), 0)
        finally:
            mod.run_wave_vrr10 = orig
        self.assertEqual(seen, [True, False, True])

    def test_dry_run_reports_strict_flag(self) -> None:
        mod = _load_mod()
        import contextlib
        import io

        for argv, want in ((["--dry-run"], True), (["--dry-run", "--no-strict-compositor-stall"], False)):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(mod.main(argv), 0)
            self.assertIs(json.loads(buf.getvalue())["strict_compositor_stall"], want)

    def _run_with_stub_verify(self, verify_fn, *, klog_bytes: int = 4, **kw):
        mod = _load_mod()
        mod.time.sleep = lambda _s: None

        class _Cli:
            consec_fail = 0

            def req(self, *a, **k):
                return 200, b"{}"

            def get_status(self, *a, **k):
                return {"uptime_ms": 1, "display_power": 1}

            def open_target(self, *a, **k):
                return 200

            def swipe(self, *a, **k):
                return 200

            def shot(self, *a, **k):
                return 200

            def pull_klog(self, dest, *a, **k):
                Path(dest).write_bytes(b"k" * klog_bytes)
                return klog_bytes

        class _Z:
            pass

        z = _Z()
        z.verify_wave_dir = verify_fn
        mod.load_zctl = lambda: z
        mod.ensure_unlocked = lambda *a, **k: {}
        with tempfile.TemporaryDirectory() as td:
            return mod.run_wave_vrr10(
                _Cli(), Path(td) / "w", rounds=1, idle_dwell_s=0.0, active_swipes=1, sleep_every=0, sleep_s=0.0, **kw
            )

    def test_compositor_stall_fails_wave_and_passes_telemetry(self) -> None:
        calls: list[dict] = []
        vrr = {"enabled": True, "to60_max": 5, "to120_max": 4, "skips_max": 0, "errors": 0}
        stall = {"status": "OK", "detected": True, "gate_failed": True, "max_streak_frames": 31}
        slots = {"status": "OK", "maps_status": "PASS"}
        guard = {"status": "OK", "sync_ok": True}

        def _verify(out_dir, *, allow_boot_dhcp_warn=False, strict_compositor_stall=False):
            calls.append({"strict": strict_compositor_stall})
            return {
                "verdict": "FAIL", "vrr_health": vrr,
                "compositor_stall": stall, "gpu_window_slots": slots, "safari_sync_guard": guard,
            }

        rep = self._run_with_stub_verify(_verify)
        self.assertEqual(calls, [{"strict": True}])
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["failure_reasons"], ["compositor_stall_detected:31"])
        self.assertEqual(rep["compositor_stall"], stall)
        self.assertEqual(rep["gpu_window_slots"], slots)
        self.assertEqual(rep["safari_sync_guard"], guard)
        self.assertTrue(rep["strict_compositor_stall"])

        # Same stall but observe-only: forwarded as False and does not fail the wave.
        calls.clear()
        rep2 = self._run_with_stub_verify(_verify, strict_compositor_stall=False)
        self.assertEqual(calls, [{"strict": False}])
        self.assertTrue(rep2["ok"])
        self.assertEqual(rep2["failure_reasons"], [])
        self.assertEqual(rep2["compositor_stall"], stall)

    def test_clean_and_legacy_verify_stay_pass(self) -> None:
        vrr = {"enabled": True, "to60_max": 5, "to120_max": 4, "skips_max": 0, "errors": 0}
        clean = {"detected": False, "gate_failed": False, "status": "OK"}

        def _clean(out_dir, *, allow_boot_dhcp_warn=False, strict_compositor_stall=False):
            return {"verdict": "PASS", "vrr_health": vrr, "compositor_stall": clean}

        rep = self._run_with_stub_verify(_clean)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["compositor_stall"], clean)
        self.assertIsNone(rep["gpu_window_slots"])
        self.assertIsNone(rep["safari_sync_guard"])

        # Legacy stub: no strict kwarg, no guard keys -> still called and still PASS.
        def _legacy(out_dir, allow_boot_dhcp_warn=False):
            return {"verdict": "PASS", "vrr_health": vrr}

        rep2 = self._run_with_stub_verify(_legacy)
        self.assertTrue(rep2["ok"])
        self.assertIsNone(rep2["compositor_stall"])

    def test_no_klog_leaves_telemetry_none(self) -> None:
        def _verify(*a, **k):
            raise AssertionError("verify must not run without klog")

        rep = self._run_with_stub_verify(_verify, klog_bytes=0)
        self.assertFalse(rep["ok"])
        self.assertIsNone(rep["compositor_stall"])
        self.assertIsNone(rep["gpu_window_slots"])
        self.assertIsNone(rep["safari_sync_guard"])
        self.assertEqual(rep["failure_reasons"], [])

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
                cli = mod.VrrClient("127.0.0.1", port, "tok", timeout=2.0, max_consec_fail=3)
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
            out_dir = Path(td) / "wave-vrr-error"
            rep = mod.run_wave_vrr10(_Cli(), out_dir, rounds=1, idle_dwell_s=0.0, active_swipes=1, sleep_every=0, sleep_s=0.0)
            self.assertFalse(rep["ok"])
            self.assertEqual(rep["abort_reason"], "runner_error:RuntimeError")
            self.assertIn("RuntimeError", rep["error"])
            path = out_dir / "summary.json"
            self.assertTrue(path.is_file())
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["ok"])
            self.assertEqual(list(out_dir.glob("summary.json.tmp*")), [])

    def test_host48_rejects_non_png_and_tiny_screenshots(self) -> None:
        mod = _load_mod()
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 80

        class _Cli:
            def __init__(self):
                self.body = png

            def req(self, *args, **kwargs):
                return 200, self.body

        with tempfile.TemporaryDirectory() as td:
            client = mod.VrrClient("127.0.0.1", 1, "tok")
            client.req = _Cli().req
            self.assertGreater(client.shot(Path(td) / "ok.png"), 0)
            bad = _Cli()
            bad.body = b"not png"
            client.req = bad.req
            self.assertEqual(client.shot(Path(td) / "bad.png"), 0)
            tiny = _Cli()
            tiny.body = png[:63]
            client.req = tiny.req
            self.assertEqual(client.shot(Path(td) / "tiny.png"), 0)
            self.assertFalse((Path(td) / "bad.png").exists())
            self.assertFalse((Path(td) / "tiny.png").exists())


if __name__ == "__main__":
    unittest.main()
