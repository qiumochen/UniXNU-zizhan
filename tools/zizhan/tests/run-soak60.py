#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-soak60.py (DU-645 / DU-649)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools/zizhan/mac/run-soak60.py"
REGR = REPO / "tools/zizhan/mac/daily-use-regression.py"


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RunSoak60Tests(unittest.TestCase):
    def test_dry_run_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(
                [sys.executable, str(SCRIPT), "--dry-run", "--rounds", "12", "--out-dir", td, "--no-camera-sweep"],
                capture_output=True, text=True, check=True, timeout=15,
            )
            doc = json.loads(r.stdout)
            self.assertTrue(doc["ok"])
            self.assertEqual(doc["schema"], "zizhan-du80-soak60-v1")
            self.assertEqual(doc["rounds"], 12)
            self.assertTrue(doc["no_camera_sweep"])

    def test_mock_2round_pass_and_checkpoint_integration(self) -> None:
        state = {
            "token": "mock-soak60-token-0123456789abcdef",
            "batt_mv": 4400,
            "cpu_thermal_lvl": 0,
            "zc_tag": 100,
            "drop_after_power": False,
            "power_seen": 0,
            "power_repeat_seen": 0,
            "reboot_requested": False,
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _auth(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {state['token']}":
                    self.send_response(401)
                    self.end_headers()
                    return False
                return True

            def do_GET(self) -> None:
                if state["drop_after_power"] and state["power_seen"] > 0:
                    self.send_response(503)
                    self.end_headers()
                    return
                if not self._auth():
                    return
                if self.path.startswith("/api/status"):
                    state["zc_tag"] += 15
                    body = json.dumps({
                        "ok": True,
                        "uptime_ms": 60000,
                        "inner_display_pwr": 1,
                        "batt_soc_pct": 99,
                        "batt_mv": state["batt_mv"],
                        "batt_ma": -120,
                        "cpu_thermal_lvl": state["cpu_thermal_lvl"],
                        "gpu_thermal_lvl": 0,
                        "zc_flipped_tag": state["zc_tag"],
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.startswith("/api/klog"):
                    if "since=0" in self.path:
                        payload = (
                            b"Darwin Kernel Version 24.6.0\n"
                            b"ZIZHAN_STANDBY_BW: sleep-sync-boost -> MM0=6247d09f:1\n"
                            b"[System Event] [100000000] [INFO] [Subsystem: iopmrd] [Event: Start Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 1, msg 1, tag 1\n"
                            b"[System Event] [102400000] [INFO] [Subsystem: iopmrd] [Event: Finish Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 1, msg 1, tag 1\n"
                        )
                        self.send_response(200)
                        self.send_header("X-Zizhan-Next-Seq", str(len(payload)))
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload)
                    else:
                        self.send_response(200)
                        self.send_header("X-Zizhan-Next-Seq", "0")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return
                if self.path.startswith("/api/screenshot"):
                    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 600
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                if not self._auth():
                    return
                if "name=power" in self.path:
                    state["power_seen"] += 1
                    if "repeat_after_ms=14000" in self.path:
                        state["power_repeat_seen"] += 1
                    state["batt_mv"] -= 10
                if self.path.startswith("/api/reboot"):
                    state["reboot_requested"] = True
                body = b'{"ok":true}\n'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                tok_f = root / "work/.zizhan-dbg-token"
                tok_f.parent.mkdir(parents=True)
                tok_f.write_text(state["token"] + "\n", encoding="utf-8")
                env = dict(os.environ, ZIZHAN_SRC=str(root))

                # 1. Clean 2-round soak pass + checkpoint & verify-wave integration (DU-649)
                out1 = root / "pass-run"
                r1 = subprocess.run(
                    [
                        sys.executable, str(SCRIPT),
                        "--host", "127.0.0.1",
                        "--port", str(port),
                        "--token-file", str(tok_f),
                        "--rounds", "2",
                        "--round-s", "0.05",
                        "--app-dwell-s", "0",
                        "--post-stop-s", "0",
                        "--sleep-wait-s", "0",
                        "--reconnect-timeout-s", "1.0",
                        "--hb-interval-s", "0.02",
                        "--reboot-android",
                        "--out-dir", str(out1),
                    ],
                    env=env, capture_output=True, text=True, check=False, timeout=30,
                )
                self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
                self.assertTrue(state["reboot_requested"])
                self.assertGreaterEqual(state["power_repeat_seen"], 2)
                rep1 = json.loads((out1 / "soak60-report.json").read_text(encoding="utf-8"))
                self.assertEqual(rep1["rounds_completed"], 2)
                self.assertEqual(rep1["abort_reason"], "")
                self.assertIn("sleep_sent_ts", rep1["series"][0])
                self.assertIn("wake_ok_ts", rep1["series"][0])
                self.assertTrue((out1 / "soak60-report.md").is_file())
                self.assertTrue((out1 / "verify-wave.json").is_file())

                # Cross-check checkpoint compatibility with daily-use-regression.py summarize_soak_checkpoints
                regr = _load_mod("regr_soak_int", REGR)
                ckpt = json.loads((out1 / "soak60-checkpoint.json").read_text(encoding="utf-8"))
                summ = regr.summarize_soak_checkpoints(ckpt)
                self.assertEqual(summ["verdict"], "PASS")
                self.assertEqual(summ["completed_rounds"], 2)

                # 2. Low-battery clean guard abort
                state["batt_mv"] = 3400
                state["reboot_requested"] = False
                out2 = root / "lowbatt-run"
                r2 = subprocess.run(
                    [
                        sys.executable, str(SCRIPT),
                        "--host", "127.0.0.1",
                        "--port", str(port),
                        "--token-file", str(tok_f),
                        "--rounds", "2",
                        "--round-s", "0.05",
                        "--app-dwell-s", "0",
                        "--sleep-wait-s", "0",
                        "--min-mv", "3600",
                        "--out-dir", str(out2),
                    ],
                    env=env, capture_output=True, text=True, check=False, timeout=30,
                )
                self.assertEqual(r2.returncode, 1)
                rep2 = json.loads((out2 / "soak60-report.json").read_text(encoding="utf-8"))
                self.assertIn("low_battery_3400mV", rep2["abort_reason"])

                # 3. Post-sleep disconnect fast-fail (skips dead-host health/klog loops)
                state["batt_mv"] = 4300
                state["power_seen"] = 0
                state["drop_after_power"] = True
                out3 = root / "drop-run"
                r3 = subprocess.run(
                    [
                        sys.executable, str(SCRIPT),
                        "--host", "127.0.0.1",
                        "--port", str(port),
                        "--token-file", str(tok_f),
                        "--rounds", "2",
                        "--round-s", "10.0",
                        "--app-dwell-s", "0",
                        "--post-stop-s", "0",
                        "--sleep-wait-s", "0",
                        "--reconnect-timeout-s", "0.25",
                        "--out-dir", str(out3),
                    ],
                    env=env, capture_output=True, text=True, check=False, timeout=15,
                )
                self.assertEqual(r3.returncode, 1)
                rep3 = json.loads((out3 / "soak60-report.json").read_text(encoding="utf-8"))
                self.assertEqual(rep3["abort_reason"], "sleep_reconnect_lost_round_1")
                self.assertEqual(rep3["klog_bytes"], 0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_du759_dynamic_dhcp_rediscovery(self) -> None:
        mod = _load_mod("run_soak60_du759", SCRIPT)
        seen_discover = {"n": 0}

        class FakeZctl:
            def discover_host(self, _src, port=8089, require_live=True):
                seen_discover["n"] += 1
                return "198.51.100.126"

        orig_gs = mod.get_status
        try:
            mod.get_status = lambda h, p, t, timeout=10.0: (
                {"ok": True, "uptime_ms": 5000} if h == "198.51.100.126" else {"ok": False, "http": 0}
            )
            new_host, st = mod.wait_until_online_dynamic(
                "198.51.100.109",
                8089,
                "tok",
                src=Path("/tmp"),
                zctl=FakeZctl(),
                explicit_host=False,
                max_s=1.0,
                poll_s=0.01,
            )
            self.assertEqual(new_host, "198.51.100.126")
            self.assertEqual(st.get("uptime_ms"), 5000)
            self.assertGreaterEqual(seen_discover["n"], 1)
        finally:
            mod.get_status = orig_gs

    def test_phase72_hardened_return_and_nonblocking_telemetry_health(self) -> None:
        mod = _load_mod("run_soak60_p72", SCRIPT)
        state = {
            "token": "mock-soak60-p72-token-0123456789abcdef",
            "zc_tag": 200,
            "return_calls": [],
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _auth(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {state['token']}":
                    self.send_response(401)
                    self.end_headers()
                    return False
                return True

            def do_GET(self) -> None:
                if not self._auth():
                    return
                if self.path.startswith("/api/status"):
                    state["zc_tag"] += 10
                    body = json.dumps({
                        "ok": True,
                        "uptime_ms": 90000,
                        "inner_display_pwr": 1,
                        "lid_closed": 0,
                        "batt_soc_pct": 100,
                        "batt_mv": 4380,
                        "batt_ma": 0,
                        "cpu_thermal_lvl": 0,
                        "gpu_thermal_lvl": 0,
                        "zc_flipped_tag": state["zc_tag"],
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.startswith("/api/klog"):
                    if "since=0" in self.path:
                        payload = (
                            b"Darwin Kernel Version 24.6.0\n"
                            b"ZIZHAN_STANDBY_BW: sleep-sync-boost -> MM0=6247d09f:1\n"
                            b"com.apple.xpc.launchd|com.apple.analyticsd: service exited due to SIGSEGV | sent by exc handler[0]\n"
                            b"[System Event] [100000000] [INFO] [Subsystem: iopmrd] [Event: Start Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 1, msg 1, tag 1\n"
                            b"[System Event] [102400000] [INFO] [Subsystem: iopmrd] [Event: Finish Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 1, msg 1, tag 1\n"
                        )
                        self.send_response(200)
                        self.send_header("X-Zizhan-Next-Seq", str(len(payload)))
                        self.send_header("X-Zizhan-Total-Seq", str(len(payload)))
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload)
                    else:
                        self.send_response(200)
                        self.send_header("X-Zizhan-Next-Seq", "0")
                        self.send_header("X-Zizhan-Total-Seq", "0")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return
                if self.path.startswith("/api/screenshot"):
                    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 600
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                if not self._auth():
                    return
                body = b'{"ok":true}\n'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        orig_load_orch = mod.load_orchestrator
        orig_env = os.environ.get("ZIZHAN_SRC")
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                tok_f = root / "work/.zizhan-dbg-token"
                tok_f.parent.mkdir(parents=True)
                tok_f.write_text(state["token"] + "\n", encoding="utf-8")
                stock_f = root / "boot_b.stock.img"
                stock_f.write_bytes(b"ANDROID!" + b"\x00" * 64)
                out_dir = root / "p72-run"

                class FakeOrch:
                    def return_to_android_from_ios(self, *, src_root, stock_boot, host, env=None):
                        state["return_calls"].append((str(src_root), str(stock_boot), host))
                        return {
                            "return_android_ok": True,
                            "return_via": "fastboot_stock_boot",
                            "return_android_s": 21.5,
                            "return_reboot_attempts": 1,
                        }

                mod.load_orchestrator = lambda: FakeOrch()
                os.environ["ZIZHAN_SRC"] = str(root)
                rc = mod.main([
                    "--host", "127.0.0.1",
                    "--port", str(port),
                    "--token-file", str(tok_f),
                    "--rounds", "1",
                    "--round-s", "0.05",
                    "--app-dwell-s", "0",
                    "--post-stop-s", "0",
                    "--sleep-wait-s", "0",
                    "--reconnect-timeout-s", "1.0",
                    "--hb-interval-s", "0.02",
                    "--return-android-hardened",
                    "--stock-boot", str(stock_f),
                    "--out-dir", str(out_dir),
                ])
                self.assertEqual(rc, 0)
                self.assertEqual(len(state["return_calls"]), 1)
                self.assertEqual(state["return_calls"][0][1], str(stock_f))
                rep = json.loads((out_dir / "soak60-report.json").read_text(encoding="utf-8"))
                self.assertEqual(rep["klog_doctor_verdict"], "PASS")
                self.assertEqual(rep["klog_doctor_redline_hits"], 0)
                self.assertGreaterEqual(rep["telemetry_bg_hits"], 1)
                self.assertEqual(rep["health_rc"], 0)
                self.assertEqual(rep["health_verdict"], "PASS")
                self.assertTrue(rep["return_android"]["return_android_ok"])
                self.assertEqual(rep["return_android"]["return_via"], "fastboot_stock_boot")
        finally:
            mod.load_orchestrator = orig_load_orch
            if orig_env is None:
                os.environ.pop("ZIZHAN_SRC", None)
            else:
                os.environ["ZIZHAN_SRC"] = orig_env
            srv.shutdown()
            srv.server_close()

    def test_audio_hal_bindfs_failed_hard_gate_and_audio_timeline_telemetry(self) -> None:
        mod = _load_mod("run_soak60_audio_gate", SCRIPT)
        # 1. Direct fallback & fault-isolation unit checks
        fallback = mod.extract_klog_doctor_summary(
            None,
            "Darwin Kernel Version 24.6.0\nPong init: Darwin24 board HAL view result=-1 errno=1\n",
        )
        self.assertTrue(fallback["audio_hal_bindfs_failed"])
        self.assertEqual(fallback["audio_hal_bindfs_failed_count"], 1)
        self.assertIn("audio_hal_bindfs_failed", fallback["klog_doctor_failed_redlines"])

        with tempfile.TemporaryDirectory() as td:
            def _boom():
                raise RuntimeError("simulated soak60 timeline failure")

            tl_err = mod.run_audio_timeline_telemetry(out_dir=Path(td), load_module_fn=_boom)
            self.assertFalse(tl_err["ok"])
            self.assertEqual(tl_err["verdict"], "error")
            self.assertIn("simulated soak60 timeline failure", tl_err["warning"])

        # 2. End-to-end mock HTTP server: bindfs fail -> exit 1 + clean reboot-android; healthy bindfs -> exit 0
        state = {
            "token": "mock-soak60-audio-token-0123456789abcdef",
            "zc_tag": 300,
            "reboot_requested": False,
            "klog_payload": b"",
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _auth(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {state['token']}":
                    self.send_response(401)
                    self.end_headers()
                    return False
                return True

            def do_GET(self) -> None:
                if not self._auth():
                    return
                if self.path.startswith("/api/status"):
                    state["zc_tag"] += 10
                    body = json.dumps({
                        "ok": True,
                        "uptime_ms": 60000,
                        "inner_display_pwr": 1,
                        "lid_closed": 0,
                        "batt_soc_pct": 98,
                        "batt_mv": 4360,
                        "batt_ma": -90,
                        "cpu_thermal_lvl": 0,
                        "gpu_thermal_lvl": 0,
                        "zc_flipped_tag": state["zc_tag"],
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.startswith("/api/klog"):
                    if "since=0" in self.path:
                        payload = state["klog_payload"]
                        self.send_response(200)
                        self.send_header("X-Zizhan-Next-Seq", str(len(payload)))
                        self.send_header("X-Zizhan-Total-Seq", str(len(payload)))
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload)
                    else:
                        self.send_response(200)
                        self.send_header("X-Zizhan-Next-Seq", "0")
                        self.send_header("X-Zizhan-Total-Seq", "0")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return
                if self.path.startswith("/api/screenshot"):
                    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 600
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                if not self._auth():
                    return
                if self.path.startswith("/api/reboot"):
                    state["reboot_requested"] = True
                body = b'{"ok":true}\n'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                tok_f = root / "work/.zizhan-dbg-token"
                tok_f.parent.mkdir(parents=True)
                tok_f.write_text(state["token"] + "\n", encoding="utf-8")
                env = dict(os.environ, ZIZHAN_SRC=str(root))

                # 2a. Phase 91 Step 1 signature: bindfs result=-1 errno=1 -> HARD FAIL (rc=1) + clean Android reboot
                state["reboot_requested"] = False
                state["klog_payload"] = (
                    b"Darwin Kernel Version 24.6.0\n"
                    b"Pong init: Darwin24 board HAL view result=-1 errno=1\n"
                    b"ZIZHAN_STANDBY_BW: sleep-sync-boost -> MM0=6247d09f:1\n"
                )
                out_fail = root / "bindfs-fail"
                r_fail = subprocess.run(
                    [
                        sys.executable, str(SCRIPT),
                        "--host", "127.0.0.1",
                        "--port", str(port),
                        "--token-file", str(tok_f),
                        "--rounds", "1",
                        "--round-s", "0.05",
                        "--app-dwell-s", "0",
                        "--post-stop-s", "0",
                        "--sleep-wait-s", "0",
                        "--reconnect-timeout-s", "1.0",
                        "--hb-interval-s", "0.02",
                        "--reboot-android",
                        "--out-dir", str(out_fail),
                    ],
                    env=env, capture_output=True, text=True, check=False, timeout=30,
                )
                self.assertEqual(r_fail.returncode, 1, r_fail.stdout + r_fail.stderr)
                self.assertTrue(state["reboot_requested"], "must still return device to Android on redline failure")
                rep_fail = json.loads((out_fail / "soak60-report.json").read_text(encoding="utf-8"))
                self.assertEqual(rep_fail["klog_doctor_verdict"], "FAIL")
                self.assertGreaterEqual(rep_fail["klog_doctor_redline_hits"], 1)
                self.assertTrue(rep_fail["audio_hal_bindfs_failed"])
                self.assertEqual(rep_fail["audio_hal_bindfs_failed_count"], 1)
                self.assertIn("audio_hal_bindfs_failed", rep_fail["klog_doctor_failed_redlines"])
                self.assertTrue((out_fail / "audio-timeline.json").is_file())
                self.assertTrue(rep_fail["audio_timeline"]["ok"])
                self.assertFalse(rep_fail["audio_timeline"]["bindfs_ok"])
                self.assertEqual(rep_fail["audio_timeline"]["verdict"], "hal_not_mounted")
                md_fail = (out_fail / "soak60-report.md").read_text(encoding="utf-8")
                self.assertIn("audio_hal_bindfs_failed=True", md_fail)

                # 2b. Healthy bindfs (result=0 errno=0) + factory accepted -> PASS (rc=0) + non-blocking audio_timeline
                state["reboot_requested"] = False
                state["klog_payload"] = (
                    b"Darwin Kernel Version 24.6.0\n"
                    b"Pong init: Darwin24 board HAL view result=0 errno=0\n"
                    b"ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
                    b"ZizhanAudio HAL: AudioServerPlugIn initialized connected=1\n"
                    b"ZIZHAN_STANDBY_BW: sleep-sync-boost -> MM0=6247d09f:1\n"
                )
                out_ok = root / "bindfs-ok"
                r_ok = subprocess.run(
                    [
                        sys.executable, str(SCRIPT),
                        "--host", "127.0.0.1",
                        "--port", str(port),
                        "--token-file", str(tok_f),
                        "--rounds", "1",
                        "--round-s", "0.05",
                        "--app-dwell-s", "0",
                        "--post-stop-s", "0",
                        "--sleep-wait-s", "0",
                        "--reconnect-timeout-s", "1.0",
                        "--hb-interval-s", "0.02",
                        "--out-dir", str(out_ok),
                    ],
                    env=env, capture_output=True, text=True, check=False, timeout=30,
                )
                self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
                rep_ok = json.loads((out_ok / "soak60-report.json").read_text(encoding="utf-8"))
                self.assertEqual(rep_ok["klog_doctor_verdict"], "PASS")
                self.assertEqual(rep_ok["klog_doctor_redline_hits"], 0)
                self.assertFalse(rep_ok["audio_hal_bindfs_failed"])
                self.assertEqual(rep_ok["audio_hal_bindfs_failed_count"], 0)
                self.assertTrue((out_ok / "audio-timeline.json").is_file())
                self.assertTrue(rep_ok["audio_timeline"]["ok"])
                self.assertTrue(rep_ok["audio_timeline"]["bindfs_ok"])
                self.assertTrue(rep_ok["audio_timeline"]["hal_loaded"])
                self.assertEqual(rep_ok["audio_timeline"]["verdict"], "no_playback_exercised")
                # Healthy run: telemetry passes through, nothing blocks PASS.
                self.assertIs(rep_ok["compositor_stall"]["detected"], False)
                self.assertIn("gpu_window_slots", rep_ok)
                self.assertIsInstance(rep_ok["gpu_window_slots"], dict)
                self.assertEqual(rep_ok["failure_reasons"], [])

                # 2c. Phase 98G compositor stall (mode 2 saved == frames, >= 1000 frames) with otherwise
                #     healthy audio/redlines -> HARD FAIL (rc=1) with compositor_stall_detected:<frames>.
                state["reboot_requested"] = False
                zc = "".join(
                    f"PONG ZC backboardd: frames {f} in-place 0, fence wait avg 1 max 2 us "
                    f"(timeouts 0, mode 2 saved {f})\n"
                    for f in (0, 600, 1200, 1800)
                )
                state["klog_payload"] = (
                    b"Darwin Kernel Version 24.6.0\n"
                    b"Pong init: Darwin24 board HAL view result=0 errno=0\n"
                    b"ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
                    b"ZizhanAudio HAL: AudioServerPlugIn initialized connected=1\n"
                    b"ZIZHAN_STANDBY_BW: sleep-sync-boost -> MM0=6247d09f:1\n" + zc.encode()
                )
                out_stall = root / "compositor-stall"
                r_stall = subprocess.run(
                    [
                        sys.executable, str(SCRIPT),
                        "--host", "127.0.0.1",
                        "--port", str(port),
                        "--token-file", str(tok_f),
                        "--rounds", "1",
                        "--round-s", "0.05",
                        "--app-dwell-s", "0",
                        "--post-stop-s", "0",
                        "--sleep-wait-s", "0",
                        "--reconnect-timeout-s", "1.0",
                        "--hb-interval-s", "0.02",
                        "--out-dir", str(out_stall),
                    ],
                    env=env, capture_output=True, text=True, check=False, timeout=30,
                )
                self.assertEqual(r_stall.returncode, 1, r_stall.stdout + r_stall.stderr)
                rep_stall = json.loads((out_stall / "soak60-report.json").read_text(encoding="utf-8"))
                self.assertIs(rep_stall["compositor_stall"]["detected"], True)
                self.assertEqual(rep_stall["failure_reasons"], ["compositor_stall_detected:1800"])
                md_stall = (out_stall / "soak60-report.md").read_text(encoding="utf-8")
                self.assertIn("compositor_stall_detected:1800", md_stall)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_compositor_stall_summary_passthrough_and_backward_compat(self) -> None:
        mod = _load_mod("run_soak60_compositor_stall", SCRIPT)
        # Legacy doctor JSON without the new keys -> None telemetry, no false positive.
        legacy = mod.extract_klog_doctor_summary({"overall_verdict": "PASS", "redlines": {"total_redline_hits": 0}})
        self.assertIsNone(legacy["compositor_stall"])
        self.assertIsNone(legacy["gpu_window_slots"])
        self.assertFalse(legacy["compositor_stall_detected"])
        self.assertIsNone(mod.compositor_stall_reason(legacy["compositor_stall"]))
        # No doctor document at all -> safe degradation.
        none_doc = mod.extract_klog_doctor_summary(None, "")
        self.assertIsNone(none_doc["compositor_stall"])
        self.assertFalse(none_doc["compositor_stall_detected"])
        # Healthy telemetry passes through verbatim.
        gw = {"maps_status": "OK", "maps_window_mib": 384}
        ok = mod.extract_klog_doctor_summary({
            "overall_verdict": "PASS",
            "redlines": {"total_redline_hits": 0},
            "compositor_stall": {"detected": False, "max_streak_frames": 0},
            "gpu_window_slots": gw,
        })
        self.assertEqual(ok["gpu_window_slots"], gw)
        self.assertFalse(ok["compositor_stall_detected"])
        self.assertIsNone(mod.compositor_stall_reason(ok["compositor_stall"]))
        # detected=True -> hard reason with streak frames.
        bad = mod.extract_klog_doctor_summary({
            "overall_verdict": "FAIL",
            "redlines": {"total_redline_hits": 0},
            "compositor_stall": {"detected": True, "max_streak_frames": 6848},
        })
        self.assertTrue(bad["compositor_stall_detected"])
        self.assertEqual(mod.compositor_stall_reason(bad["compositor_stall"]), "compositor_stall_detected:6848")
        # Malformed / truthy-but-not-True values never trigger.
        for junk in ("yes", 1, [], {"detected": "true"}, {"detected": 1}):
            self.assertIsNone(mod.compositor_stall_reason(junk))

    def test_klog_doctor_invoked_with_strict_compositor_stall(self) -> None:
        src = SCRIPT.read_text(encoding="utf-8")
        i = src.index("zizhan-klog-doctor.py")
        self.assertIn("--strict-compositor-stall", src[i:i + 300])


if __name__ == "__main__":
    unittest.main()
