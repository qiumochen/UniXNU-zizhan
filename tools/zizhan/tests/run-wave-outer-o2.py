#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-outer-o2.py (DU-812 O-2 dispext0)."""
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
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-outer-o2.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_outer_o2_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRunWaveOuterO2(unittest.TestCase):
    def test_dry_run_and_silence_invariants(self) -> None:
        mod = _load_mod()
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in ("zizhancompat://audio", "zizhancompat://haptics", "zizhan_audio_attended"):
            self.assertNotIn(forbidden, src)
        self.assertIn("ProxyHandler({})", src)
        self.assertEqual(mod.main(["--dry-run"]), 0)

    def test_mock_e2e_o2_fold_hold_unfold_and_o3_failure_detection(self) -> None:
        mod = _load_mod()
        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
        state = {
            "lid_closed": 0,
            "inner_pwr": 1,
            "sb_execs": 0,
            "zc_tag": 100,
            "fold_calls": [],
            "sysctl_calls": [],
            "klog": (
                "Darwin Kernel Version 24.6.0\n"
                "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 120 Hz, id=2)\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 UserClient opened by backboardd[72] (external-0)\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 SetDisplayDevice idx=2\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 SetDigitalOutMode ack (1,2 -> 1080x2520)\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 swap #1 1080x2520 stride=4352 src=0,0 1080x958 dst=0,781 1080x958 outerFn=1\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 swap #42 1080x2520 stride=4352 src=0,0 1080x2520 dst=0,0 1080x2520 outerFn=1\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 hotplug connected=0 sec=1 hp=1 (no backboardd kill)\n"
                "MiniIOMobileFramebuffer: O-2 dispext0 hotplug connected=1 sec=1 hp=1 (no backboardd kill)\n"
                "ZIZHAN_OUTER_NATIVE: frame #1 1080x2520 stride=4352 rows=2520 scale_q8=256\n"
            ),
        }

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                p = urllib.parse.urlparse(self.path)
                if p.path == "/api/status":
                    state["zc_tag"] += 5
                    body = (
                        f'{{"ok":true,"inner_display_pwr":{state["inner_pwr"]},'
                        f'"lid_closed":{state["lid_closed"]},"hot_ui_sb_execs":{state["sb_execs"]},'
                        f'"zc_flipped_tag":{state["zc_tag"]}}}'
                    )
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body.encode("utf-8"))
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
                if p.path == "/api/input" and (qs.get("op") or [""])[0] == "fold":
                    st = (qs.get("state") or [""])[0]
                    state["fold_calls"].append(st)
                    if st == "closed":
                        state["lid_closed"] = 1
                    elif st == "open":
                        state["lid_closed"] = 0
                elif p.path == "/api/sysctl":
                    state["sysctl_calls"].append(((qs.get("name") or [""])[0], (qs.get("value") or [""])[0]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = mod.OuterO2Client("127.0.0.1", port, "tok")
                # 1. Clean O-2 pass: zero backboardd kill, zero bounce, inner display alive after unfold
                r1 = mod.run_wave_outer_o2(cli, Path(td) / "pass", fold_hold_s=0.0, settle_s=0.0)
                self.assertTrue(r1["ok"])
                self.assertTrue(r1["verdict"]["dispext0_discovered_by_userland"])
                self.assertTrue(r1["verdict"]["dispext0_presenting_frames"])
                r7 = r1["verdict"]["carbon_r7_telemetry"]
                self.assertTrue(r7["set_display_device_idx2_seen"])
                self.assertTrue(r7["external0_seen"])
                self.assertEqual(r7["digital_out_mode_acks"], 1)
                self.assertTrue(r7["centered_clone_dest_seen"])
                self.assertTrue(r7["full_panel_dest_seen"])
                self.assertEqual(state["fold_calls"], ["closed", "open", "auto"])
                self.assertEqual(
                    state["sysctl_calls"],
                    [("kern.zizhan_outer_mode", "1"), ("kern.zizhan_outer_mode", "2")],
                )

                # 2. O3-FAIL-01 regression: backboardd kill or SpringBoard restart must FAIL
                state["klog"] += "MiniIOMobileFramebuffer: O-3 soft-reload backboardd pid=72\n"
                r2 = mod.run_wave_outer_o2(cli, Path(td) / "fail_o3_01", fold_hold_s=0.0, settle_s=0.0)
                self.assertFalse(r2["ok"])
                self.assertFalse(r2["verdict"]["checks"]["o3_fail_01_no_backboardd_kill"])

                # 3. O3-FAIL-02 & O3-FAIL-03 regression: legacy clock flash or unlock bounce must FAIL
                state["klog"] = (
                    "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 120 Hz, id=2)\n"
                    "MiniIOMobileFramebuffer: O-2 dispext0 swap #1 1080x2520 stride=4352 outerFn=1\n"
                    "ZIZHAN_OUTER_FOLD: blank->clock reason=power-key-on hold_s=15\n"
                    "ZIZHAN_OUTER_FOLD: cover->blank reason=desktop-display-off\n"
                )
                r3 = mod.run_wave_outer_o2(cli, Path(td) / "fail_o3_0203", fold_hold_s=0.0, settle_s=0.0)
                self.assertFalse(r3["ok"])
                self.assertFalse(r3["verdict"]["checks"]["o3_fail_02_no_clock_flash_when_presenting"])
                self.assertFalse(r3["verdict"]["checks"]["o3_fail_03_no_unlock_bounce"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_host48_failure_paths_fail_closed_and_write_atomic_report(self) -> None:
        mod = _load_mod()

        class _BadKlogCli:
            def status(self):
                raise RuntimeError("status exploded")

            def fold(self, *args, **kwargs):
                return {}

            def fetch_klog(self, *args, **kwargs):
                raise TimeoutError("klog timeout")

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "wave-o2-error"
            rep = mod.run_wave_outer_o2(_BadKlogCli(), out_dir, fold_hold_s=0.0, settle_s=0.0)
            self.assertFalse(rep["ok"])
            self.assertIn("status exploded", rep["error"])
            self.assertIn("klog timeout", rep["klog_fetch_error"])
            path = out_dir / "o2-report.json"
            self.assertTrue(path.is_file())
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["ok"])
            self.assertEqual(list(out_dir.glob("o2-report.json.tmp*")), [])

    def test_host48_screenshot_validity_uses_png_magic_and_minimum_size(self) -> None:
        mod = _load_mod()

        class _Resp:
            def __init__(self):
                self.status = 200
                self.body = b"\x89PNG\r\n\x1a\n" + b"\x00" * 80
                self.headers = {"X-Zizhan-Width": "1080", "X-Zizhan-Height": "2520"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self.body

        with tempfile.TemporaryDirectory() as td:
            cli = mod.OuterO2Client("127.0.0.1", 1, "tok")
            resp = _Resp()
            cli.opener.open = lambda *args, **kwargs: resp
            valid = cli.screenshot(Path(td) / "ok.png")
            self.assertTrue(valid["valid_png"])
            self.assertEqual(valid["bytes"], len(resp.body))
            cli = mod.OuterO2Client("127.0.0.1", 1, "tok")
            cli.opener.open = lambda *args, **kwargs: resp
            resp.body = b"not png"
            invalid = cli.screenshot(Path(td) / "bad.png")
            self.assertFalse(invalid["valid_png"])


if __name__ == "__main__":
    unittest.main()
