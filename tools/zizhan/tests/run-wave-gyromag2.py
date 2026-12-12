#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-gyromag2.py (DU-543/DU-599/DU-734)."""
from __future__ import annotations

import http.server
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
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


if __name__ == "__main__":
    unittest.main()
