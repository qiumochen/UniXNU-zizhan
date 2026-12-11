#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-vrr10.py (DU-175 / DU-723)."""
from __future__ import annotations

import http.server
import importlib.util
import json
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
