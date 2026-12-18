#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic host unit tests for tools/zizhan/mac/zizhan-telemetry-snap.py."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

REPO = Path(__file__).resolve().parents[3]
SNAP = REPO / "tools/zizhan/mac/zizhan-telemetry-snap.py"


class _MockDebugdState:
    def __init__(self, token: str, console_klog: bytes, pmsg_klog: bytes):
        self.token = token
        self.console_klog = console_klog
        self.pmsg_klog = pmsg_klog
        self.keepalive_calls = 0


def _make_handler(state: _MockDebugdState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _check_auth(self) -> bool:
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {state.token}":
                body = b'{"error":"unauthorized"}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return False
            return True

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/keepalive":
                state.keepalive_calls += 1
                payload = json.dumps({"autoreset_rem_s": 360, "autoreset_pings": state.keepalive_calls}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

        def do_GET(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/api/status":
                st = {
                    "uptime_ms": 48200,
                    "autoreset_rem_s": 220,
                    "autoreset_pings": 1,
                    "klog_total_bytes": len(state.console_klog),
                    "pmsg_bytes": len(state.pmsg_klog),
                    "batt_soc_pct": 81,
                    "batt_mv": 4120,
                    "batt_ma": -185,
                    "batt_charging": 0,
                    "lid_closed": 0,
                    "outer_active_view": 0,
                    "inner_display_pwr": 1,
                    "cpu_thermal_lvl": 0,
                    "gpu_thermal_lvl": 0,
                    "hot_ui_state": 0,
                }
                raw = json.dumps(st).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/sysctl":
                oid = (qs.get("name") or [""])[0]
                fake_ip = ".".join(("192", "168", "10", "55"))
                table = {
                    "hw.memsize": 10200547328,
                    "hw.ncpu": 8,
                    "hw.product": "iPad14,5",
                    "hw.pagesize": 4096,
                    "kern.osversion": "22H374",
                    "kern.bootargs": f"serial=3 ip={fake_ip} token={state.token}",
                    "vm.pages": 2490368,
                    "vm.page_free_count": 640000,
                    "vm.page_speculative_count": 12000,
                    "vm.compressor_bytes_used": 134217728,
                }
                if oid not in table:
                    err = b'{"error":"enoent"}'
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                raw = json.dumps({"name": oid, "value": table[oid]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/klog":
                zone = int((qs.get("zone") or ["0"])[0])
                since = max(0, int((qs.get("since") or ["0"])[0]))
                max_b = max(1, int((qs.get("max") or ["65536"])[0]))
                src_buf = state.pmsg_klog if zone == 1 else state.console_klog
                chunk = src_buf[since : since + max_b]
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("X-Zizhan-Total-Seq", str(len(src_buf)))
                self.send_header("X-Zizhan-Start-Seq", str(since))
                self.send_header("X-Zizhan-Next-Seq", str(since + len(chunk)))
                self.send_header("X-Zizhan-Dropped", "0")
                self.end_headers()
                self.wfile.write(chunk)
                return

            self.send_response(404)
            self.end_headers()

    return Handler


class TelemetrySnapHostTests(unittest.TestCase):
    def _run_snap(self, args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("ZIZHAN_HOST", None)
        env.pop("ZIZHAN_DBG_TOKEN", None)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(SNAP), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )

    def test_dry_run_and_mock_dir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-snap-dry-") as td:
            td_p = Path(td)
            dry_out = td_p / "dry"
            res = self._run_snap(["--dry-run", "--out-dir", str(dry_out), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads((dry_out / "snapshot.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["overall_status"], "SKIP")
            self.assertTrue(all(s["status"] == "SKIP" for s in doc["steps"]))

            mock_in = td_p / "mock-in"
            mock_in.mkdir()
            (mock_in / "status.json").write_text(json.dumps({"uptime_ms": 12000, "batt_soc_pct": 85}), encoding="utf-8")
            (mock_in / "sysctls.json").write_text(
                json.dumps({"hw.memsize": 10200547328, "hw.pagesize": 4096, "vm.page_free_count": 512000}),
                encoding="utf-8",
            )
            (mock_in / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0: root:xnu\n"
                "Pong RAM: 4 owned banks, 9728 MiB managed\n"
                "ZIZHAN_SLEEP: WOKE source=RTC intid=212 asleep_ms=50000 entries=2 ticks=4 wdt_pings=2 spurious=0 masked=0 cpu_off_fail=0\n",
                encoding="utf-8",
            )
            mock_out = td_p / "mock-out"
            res_m = self._run_snap(["--mock-dir", str(mock_in), "--out-dir", str(mock_out), "--quiet"])
            self.assertEqual(res_m.returncode, 0, res_m.stderr)
            doc_m = json.loads((mock_out / "snapshot.json").read_text(encoding="utf-8"))
            self.assertEqual(doc_m["overall_status"], "PASS")
            self.assertAlmostEqual(doc_m["vm_summary"]["free_plus_spec_mib"], 2000.0)
            self.assertEqual(doc_m["doctor_summary"]["sleep"]["asleep_ms_total"], 50000)

    def test_live_loopback_happy_and_empty_klog_failure_and_repo_guard(self) -> None:
        secret_tok = "zdbg_super_secret_token_256bit_test"
        fake_ip = ".".join(("192", "168", "10", "55"))
        fake_home = chr(47) + "Users" + chr(47) + "tester"
        console_log = (
            f"Darwin Kernel Version 24.6.0: builder={fake_home}/xnu\n"
            f"PongWifi: runtime state=4 scans=1 BSS=4 frames=99 ip={fake_ip}\n"
            "ZIZHAN_VT_BENCH18: PASS zc_frames=40 bounce_frames=0 ons=1 offs=1 auto_offs=1 pas_x0=0 quarantine=0\n"
        ).encode("utf-8")
        pmsg_log = b"PONG FENCE live at the deadline: observed=1 submitted=120 retired=120\n"

        state = _MockDebugdState(secret_tok, console_log, pmsg_log)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-snap-live-") as td:
                td_p = Path(td)
                tok_file = td_p / "tok"
                tok_file.write_text(secret_tok, encoding="utf-8")

                out_ok = td_p / "live-ok"
                res_ok = self._run_snap(
                    [
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--token-file",
                        str(tok_file),
                        "--out-dir",
                        str(out_ok),
                        "--quiet",
                    ]
                )
                self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
                self.assertEqual(state.keepalive_calls, 0)  # Default is zero-intrusion (no keepalive)

                snap_txt = (out_ok / "snapshot.json").read_text(encoding="utf-8")
                snap_md = (out_ok / "snapshot.md").read_text(encoding="utf-8")
                self.assertNotIn(secret_tok, snap_txt)
                self.assertNotIn(secret_tok, snap_md)
                self.assertNotIn(fake_ip, snap_txt)
                self.assertNotIn(fake_home, snap_txt)

                snap_obj = json.loads(snap_txt)
                self.assertEqual(snap_obj["overall_status"], "PASS")
                self.assertIn("vm.memory_pressure", snap_obj["absent_sysctl_oids"])
                self.assertEqual(snap_obj["doctor_summary"]["vpu"]["vt_verdict"], "PASS")
                self.assertTrue(snap_obj["doctor_summary"]["gpu_fence"]["live_cp"]["all_retired"])

                # Simulate 0-byte console klog -> step FAIL & overall rc=1
                state.console_klog = b""
                out_empty = td_p / "live-empty"
                res_empty = self._run_snap(
                    [
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--token-file",
                        str(tok_file),
                        "--out-dir",
                        str(out_empty),
                        "--quiet",
                    ]
                )
                self.assertEqual(res_empty.returncode, 1)
                empty_obj = json.loads((out_empty / "snapshot.json").read_text(encoding="utf-8"))
                self.assertEqual(empty_obj["overall_status"], "FAIL")
                self.assertIn("klog_console", empty_obj["step_failures"])

                # Repo-write guard check
                bad_in_repo = REPO / "out-forbidden-telemetry"
                res_guard = self._run_snap(["--dry-run", "--out-dir", str(bad_in_repo), "--quiet"])
                self.assertNotEqual(res_guard.returncode, 0)
                self.assertIn("SECURITY_ERROR", res_guard.stderr)
                self.assertFalse(bad_in_repo.exists())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_du304_unauthorized_401_and_missing_mock_dir(self) -> None:
        secret_tok = "zdbg_du304_secret_token_xyz"
        wrong_tok = "zdbg_du304_wrong_token_abc"
        state = _MockDebugdState(secret_tok, b"Darwin Kernel Version 24.6.0\n", b"")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-snap-du304-") as td:
                td_p = Path(td)
                tok_f = td_p / "bad_tok"
                tok_f.write_text(wrong_tok, encoding="utf-8")
                out_401 = td_p / "out401"
                res = self._run_snap([
                    "--host", "127.0.0.1",
                    "--port", str(port),
                    "--token-file", str(tok_f),
                    "--out-dir", str(out_401),
                    "--quiet",
                ])
                self.assertNotEqual(res.returncode, 0)
                if (out_401 / "snapshot.json").is_file():
                    txt = (out_401 / "snapshot.json").read_text(encoding="utf-8")
                    self.assertNotIn(wrong_tok, txt)
                # Missing mock-dir must fail cleanly with non-zero rc
                res_missing = self._run_snap([
                    "--mock-dir", str(td_p / "does-not-exist"),
                    "--out-dir", str(td_p / "out-miss"),
                    "--quiet",
                ])
                self.assertNotEqual(res_missing.returncode, 0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_v63_v93_audio_hal_start_probe_and_gpu_36slot_telemetry(self) -> None:
        """Extract v63/v64 36-slot GPU + v92/v93 Darwin24 board HAL view, routing mode, and ZIZHAN_AUDIO_START_PROBE."""
        with tempfile.TemporaryDirectory(prefix="zizhan-snap-v63-v93-") as td:
            td_p = Path(td)

            # 1. Healthy v63/v64 + v92/v93 boot log
            ok_in = td_p / "ok-in"
            ok_in.mkdir()
            (ok_in / "status.json").write_text(json.dumps({"uptime_ms": 65000, "batt_soc_pct": 88}), encoding="utf-8")
            (ok_in / "sysctls.json").write_text(
                json.dumps({"hw.memsize": 10468982784, "hw.pagesize": 4096, "vm.page_free_count": 700000}),
                encoding="utf-8",
            )
            (ok_in / "klog.txt").write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0: root:xnu",
                        "Pong init: Darwin24 board HAL view result=0 errno=0",
                        "ZizhanAudio HAL: AudioServerPlugIn factory accepted",
                        "ZizhanAudio HAL: routing mode=builtin-codec",
                        "ZizhanAudio HAL: StartIO result=0 client=1 users=1",
                        "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=0 (0x0) dt_ms=14 avas_active=1",
                        "PONG ADRENO: client MediaRemoteUI slot 29 window 32 MiB",
                        "PONG ADRENO: client WidgetRenderer-Default slot 6 window 128 MiB",
                        "PONG ADRENO: client Maps slot 3 window 384 MiB",
                        "PONG ADRENO: client Maps closed slot 3 peak 270 of 384 MiB",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            ok_out = td_p / "ok-out"
            res_ok = self._run_snap(["--mock-dir", str(ok_in), "--out-dir", str(ok_out), "--quiet"])
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            doc_ok = json.loads((ok_out / "snapshot.json").read_text(encoding="utf-8"))
            md_ok = (ok_out / "snapshot.md").read_text(encoding="utf-8")

            self.assertEqual(doc_ok["overall_status"], "PASS")
            aud = doc_ok["audio_summary"]
            self.assertEqual(aud["hal_status"], "OK")
            self.assertTrue(aud["bindfs_observed"])
            self.assertTrue(aud["bindfs_ok"])
            self.assertEqual(aud["bindfs_result"], 0)
            self.assertEqual(aud["bindfs_errno"], 0)
            self.assertTrue(aud["factory_accepted"])
            self.assertEqual(aud["routing_mode"], "builtin-codec")
            self.assertEqual(aud["hal_startio_ok_count"], 1)
            self.assertEqual(aud["start_probe_total"], 1)
            self.assertEqual(aud["start_probe_ok_count"], 1)
            self.assertEqual(aud["start_probe_cannot_start_count"], 0)

            gpu = doc_ok["gpu_summary"]
            self.assertEqual(gpu["slot_capacity"], 36)
            self.assertEqual(gpu["opens_observed"], 3)
            self.assertEqual(gpu["closes_observed"], 1)
            self.assertEqual(gpu["max_slot_seen"], 29)
            self.assertTrue(gpu["uses_36_slot_layout"])
            self.assertTrue(gpu["maps_384m_observed"])
            self.assertEqual(gpu["no_space_refusals"], 0)
            self.assertIn("builtin-codec", md_ok)
            self.assertIn("max_slot=`29/36`", md_ok)

            # 2. Degraded rc=-66681 AudioQueueStart probe + GPU no-space refusal + near-OOM close
            deg_in = td_p / "deg-in"
            deg_in.mkdir()
            (deg_in / "status.json").write_text(json.dumps({"uptime_ms": 92000}), encoding="utf-8")
            (deg_in / "klog.txt").write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0: root:xnu",
                        "Pong init: Darwin24 board HAL view result=0 errno=0",
                        "ZizhanAudio HAL: AudioServerPlugIn factory accepted",
                        "ZizhanAudio HAL: routing mode=builtin-codec",
                        "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffffb87) dt_ms=3002 avas_active=1",
                        "ZIZHAN_AUDIO_START_PROBE: mediaplaybackd fn=AudioOutputUnitStart rc=-66681 (0xfffffb87) dt_ms=3001 avas_active=0",
                        "PONG ADRENO: client WidgetRenderer-Default closed slot 9 peak 64 of 64 MiB",
                        "ZizhanGpuWindows: no free gpu slot (kIOReturnNoSpace 0xe00002d5)",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            deg_out = td_p / "deg-out"
            res_deg = self._run_snap(["--mock-dir", str(deg_in), "--out-dir", str(deg_out), "--quiet"])
            self.assertEqual(res_deg.returncode, 0, res_deg.stderr)
            doc_deg = json.loads((deg_out / "snapshot.json").read_text(encoding="utf-8"))
            self.assertEqual(doc_deg["audio_summary"]["hal_status"], "START_PROBE_CANNOT_START")
            self.assertEqual(doc_deg["audio_summary"]["start_probe_cannot_start_count"], 2)
            self.assertEqual(doc_deg["audio_summary"]["start_probe_failed_procs"], ["bili-universal", "mediaplaybackd"])
            self.assertTrue(doc_deg["audio_summary"]["start_probe_recent"][-1]["is_cannot_start"])
            self.assertEqual(doc_deg["gpu_summary"]["no_space_refusals"], 1)
            self.assertEqual(len(doc_deg["gpu_summary"]["near_oom_closes"]), 1)
            self.assertEqual(doc_deg["gpu_summary"]["near_oom_closes"][0]["client"], "WidgetRenderer-Default")

            # 3. Failed Darwin24 board HAL bindfs mount triggers BINDFS_FAILED & overall FAIL (redline)
            fail_in = td_p / "fail-in"
            fail_in.mkdir()
            (fail_in / "status.json").write_text(json.dumps({"uptime_ms": 40000}), encoding="utf-8")
            (fail_in / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0: root:xnu\n"
                "Pong init: Darwin24 board HAL view result=-1 errno=1\n",
                encoding="utf-8",
            )
            fail_out = td_p / "fail-out"
            res_fail = self._run_snap(["--mock-dir", str(fail_in), "--out-dir", str(fail_out), "--quiet"])
            self.assertEqual(res_fail.returncode, 1)
            doc_fail = json.loads((fail_out / "snapshot.json").read_text(encoding="utf-8"))
            self.assertEqual(doc_fail["overall_status"], "FAIL")
            self.assertEqual(doc_fail["audio_summary"]["hal_status"], "BINDFS_FAILED")
            self.assertIs(doc_fail["audio_summary"]["bindfs_ok"], False)
            self.assertEqual(doc_fail["audio_summary"]["bindfs_result"], -1)
            self.assertEqual(doc_fail["audio_summary"]["bindfs_errno"], 1)

    def test_malformed_json_utf8_nan_and_nul_klog_resilience(self) -> None:
        """Non-dict/NaN/invalid-UTF-8 JSON and NUL-padded binary klog never crash snapshot generation."""
        def _reject_nan(val: str) -> None:
            raise AssertionError(f"Non-standard JSON constant emitted: {val}")

        with tempfile.TemporaryDirectory(prefix="zizhan-snap-malformed-") as td:
            td_p = Path(td)

            # 1. status.json is a JSON array (not object) -> must NOT raise AttributeError in markdown renderer
            arr_in = td_p / "arr-in"
            arr_in.mkdir()
            (arr_in / "status.json").write_text("[1, 2, 3]\n", encoding="utf-8")
            (arr_in / "klog.txt").write_text("Darwin Kernel Version 24.6.0: root:xnu\n", encoding="utf-8")
            arr_out = td_p / "arr-out"
            r_arr = self._run_snap(["--mock-dir", str(arr_in), "--out-dir", str(arr_out), "--quiet"])
            self.assertEqual(r_arr.returncode, 1)
            self.assertNotIn("Traceback (most recent call last)", r_arr.stderr)
            doc_arr = json.loads((arr_out / "snapshot.json").read_text(encoding="utf-8"), parse_constant=_reject_nan)
            self.assertEqual(doc_arr["overall_status"], "FAIL")
            self.assertIn("status", doc_arr["step_failures"])
            self.assertIsNone(doc_arr["device_status"])

            # 2. NaN + string uptime_ms in status.json, invalid UTF-8 sysctls.json, NUL-padded binary klog
            nan_in = td_p / "nan-in"
            nan_in.mkdir()
            (nan_in / "status.json").write_text(
                '{"uptime_ms": "bad-uptime", "batt_soc_pct": NaN, "batt_mv": Infinity}\n',
                encoding="utf-8",
            )
            (nan_in / "sysctls.json").write_bytes(b"\xff\xfe{broken")
            (nan_in / "klog.txt").write_bytes(
                b"\x00Darwin Kernel Version 24.6.0: root:xnu\x00\n"
                b"Pong init: Darwin24 board HAL view result=0 errno=0\x00\n"
                b"ZizhanAudio HAL: routing mode=builtin-codec\x00\n"
                b"PONG ADRENO: client MediaRemoteUI slot 28 window 32 MiB\x00\n"
            )
            nan_out = td_p / "nan-out"
            r_nan = self._run_snap(["--mock-dir", str(nan_in), "--out-dir", str(nan_out), "--quiet"])
            self.assertEqual(r_nan.returncode, 1)
            self.assertNotIn("Traceback (most recent call last)", r_nan.stderr)
            doc_nan = json.loads((nan_out / "snapshot.json").read_text(encoding="utf-8"), parse_constant=_reject_nan)
            self.assertIn("sysctl", doc_nan["step_failures"])
            self.assertIsNone(doc_nan["device_status"]["batt_soc_pct"])
            self.assertIsNone(doc_nan["device_status"]["batt_mv"])
            self.assertEqual(doc_nan["audio_summary"]["routing_mode"], "builtin-codec")
            self.assertEqual(doc_nan["gpu_summary"]["max_slot_seen"], 28)
            self.assertTrue(doc_nan["gpu_summary"]["uses_36_slot_layout"])


if __name__ == "__main__":
    unittest.main()
