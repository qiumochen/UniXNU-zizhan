#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic host unit tests for tools/zizhan/mac/zizhan-telemetry-snap.py."""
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
import urllib.parse

REPO = Path(__file__).resolve().parents[3]
SNAP = REPO / "tools/zizhan/mac/zizhan-telemetry-snap.py"


def _load_snap_module():
    spec = importlib.util.spec_from_file_location("zizhan_telemetry_snap_under_test", SNAP)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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

    @staticmethod
    def _zc_line(tag: str, frames: int, saved: int, mode: int = 2) -> str:
        return f"PONG ZC {tag}: frames {frames} in-place 0, fence wait avg 10 max 90 us (timeouts 0, mode {mode} saved {saved})"

    def test_phase98g_compositor_stall_and_du176_window_slots_summary(self) -> None:
        """`gpu_summary` reuses klog-doctor `compositor_stall` + `gpu_window_slots` (detected vs clean; OK_384 / LEGACY_256 / ABSENT)."""
        snap = _load_snap_module()

        stalled = "\n".join(
            [self._zc_line("64", 1000, 0), self._zc_line("64", 4000, 3000), self._zc_line("64", 8000, 7000), self._zc_line("64", 9000, 8000)]
        )
        g_stall = snap._derive_gpu_summary(stalled)
        cst = g_stall["compositor_stall"]
        self.assertTrue(cst["detected"], cst)
        self.assertEqual(cst["max_streak_frames"], 9000 - 1000, cst)
        self.assertEqual((cst["start_frame"], cst["end_frame"]), (1000, 9000))
        self.assertEqual((cst["streak_start_tag"], cst["streak_end_tag"]), ("64", "64"))

        # Healthy: saved counter does not track frames -> no streak; mode 1 deadline summaries never trip it.
        clean = "\n".join(
            [self._zc_line("64", 1000, 10), self._zc_line("64", 9000, 20), self._zc_line("64", 20000, 5000, mode=1), self._zc_line("64", 30000, 30000, mode=1)]
        )
        g_clean = snap._derive_gpu_summary(clean)
        self.assertFalse(g_clean["compositor_stall"]["detected"])
        self.assertEqual(g_clean["compositor_stall"]["max_streak_frames"], 0)
        self.assertIsNone(g_clean["compositor_stall"]["streak_start_tag"])
        self.assertEqual(snap._derive_gpu_summary("")["compositor_stall"]["samples"], 0)

        w_ok = snap._derive_gpu_summary(
            "PONG ADRENO: client Maps slot 3 window 384 MiB\nPONG ADRENO: client Photos slot 4 window 256 MiB\n"
        )["gpu_window_slots"]
        self.assertEqual(w_ok["maps_status"], "OK_384")
        self.assertEqual(w_ok["maps_window_mib"], 384)
        self.assertFalse(w_ok["maps_512m_ok"])
        self.assertEqual(sorted(w_ok["slots"]), ["Maps", "Photos"])
        self.assertEqual(w_ok["slots"]["Maps"]["slot"], 3)
        g_512 = snap._derive_gpu_summary(
            "PONG ADRENO: client Maps slot 3 window 512 MiB\nPONG ADRENO: client Maps closed slot 3 peak 408 of 512 MiB\n"
        )
        self.assertTrue(g_512["maps_384m_observed"])
        self.assertTrue(g_512["maps_512m_observed"])
        self.assertEqual(g_512["gpu_window_slots"]["maps_status"], "OK_384")
        self.assertEqual(g_512["gpu_window_slots"]["maps_window_mib"], 512)
        self.assertTrue(g_512["gpu_window_slots"]["maps_512m_ok"])
        w_legacy = snap._derive_gpu_summary("PONG ADRENO: client Maps slot 3 window 256 MiB\n")["gpu_window_slots"]
        self.assertEqual((w_legacy["maps_status"], w_legacy["maps_window_mib"]), ("LEGACY_256", 256))
        w_absent = snap._derive_gpu_summary("PONG ADRENO: client Photos slot 4 window 256 MiB\n")["gpu_window_slots"]
        self.assertEqual((w_absent["maps_status"], w_absent["maps_window_mib"]), ("ABSENT", None))
        self.assertEqual(snap._derive_gpu_summary("")["gpu_window_slots"]["slots"], {})
        # backward compat: pre-existing gpu_summary keys are untouched
        for key in ("slot_capacity", "opens_observed", "closes_observed", "max_slot_seen", "maps_384m_observed", "no_space_refusals", "near_oom_closes"):
            self.assertIn(key, g_stall)

    def test_phase99a_safari_sync_guard_summary_armed_disabled_absent(self) -> None:
        snap = _load_snap_module()
        inst_tab = "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[WBTabGroupSyncAgentProxy _remoteObjectProxy] (lock=+8 conn=+16 proto=none)"
        inst_wbs = "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[WBSSafariBookmarksSyncAgentConnection remoteObjectProxy] (lock=+16 conn=+8 proto=WBSSafariBookmarksSyncAgentProtocol)"
        err3 = "com.apple.xpc.launchd|2026-12-19 03:57:0{n}.612293 (user/501) <Warning>: failed lookup: name = com.apple.SafariBookmarksSyncAgent, requestor = MobileSafari[334], error = 3: No such process"

        armed = snap._derive_safari_sync_guard_summary(
            "\r\r\n".join([inst_tab, inst_wbs] + [err3.format(n=i) for i in range(5)] + [
                # must NOT count: other requestor / other error code / other agent
                "failed lookup: name = com.apple.SafariBookmarksSyncAgent, requestor = Maps[12], error = 3: No such process",
                "failed lookup: name = com.apple.SafariBookmarksSyncAgent, requestor = MobileSafari[334], error = 2: other",
                "failed lookup: name = com.apple.somethingelse, requestor = MobileSafari[334], error = 3: x",
            ])
        )
        self.assertEqual(armed["status"], "ARMED")
        self.assertTrue(armed["guard_installed"])
        self.assertFalse(armed["guard_disabled"])
        self.assertTrue(armed["all_slots_installed"])
        self.assertEqual(armed["installed_slots"], ["WBTabGroupSyncAgentProxy _remoteObjectProxy", "WBSSafariBookmarksSyncAgentConnection remoteObjectProxy"])
        self.assertEqual(armed["error3_count"], 5)
        self.assertEqual(armed["error3_pids"], [334])
        self.assertLessEqual(len(armed["sample_lines"]), 4)
        self.assertTrue(all("\r" not in ln and len(ln) <= 240 for ln in armed["sample_lines"]))

        disabled = snap._derive_safari_sync_guard_summary(
            "Pong UI18: MobileSafari SyncAgent UAF guard disabled (zizhan_safari_sync_lock=0)\n" + err3.format(n=1) + "\n"
        )
        self.assertEqual(disabled["status"], "DISABLED")
        self.assertTrue(disabled["guard_disabled"])
        self.assertFalse(disabled["guard_installed"])
        self.assertEqual(disabled["error3_count"], 1)

        # Latest guard event wins: installed after an earlier disabled line (new boot) => ARMED; reverse => DISABLED
        self.assertEqual(
            snap._derive_safari_sync_guard_summary("UAF guard disabled (zizhan_safari_sync_lock=0)\nPong UI18: MobileSafari SyncAgent UAF guard disabled (x)\n" + inst_wbs + "\n")["status"],
            "ARMED",
        )
        self.assertEqual(
            snap._derive_safari_sync_guard_summary(inst_wbs + "\nPong UI18: MobileSafari SyncAgent UAF guard disabled (x)\n")["status"],
            "DISABLED",
        )

        absent = snap._derive_safari_sync_guard_summary("Darwin Kernel Version 24.6.0\nPONG ADRENO: client Maps slot 3 window 384 MiB\n")
        self.assertEqual(absent["status"], "ABSENT")
        self.assertFalse(absent["guard_installed"])
        self.assertFalse(absent["guard_disabled"])
        self.assertEqual(absent["error3_count"], 0)
        self.assertEqual(absent["sample_lines"], [])
        # pre-Phase-99A log: guard absent but error=3 events still counted (exposed)
        exposed = snap._derive_safari_sync_guard_summary(err3.format(n=1) + "\n" + err3.format(n=2) + "\n")
        self.assertEqual((exposed["status"], exposed["error3_count"]), ("ABSENT", 2))

    def test_phase99a_phase98g_snapshot_json_markdown_and_scrub(self) -> None:
        """End-to-end `--mock-dir`: new JSON keys, Markdown lines, and privacy scrub of embedded sample lines."""
        with tempfile.TemporaryDirectory(prefix="zizhan-snap-p99a-") as td:
            td_p = Path(td)
            mock_in = td_p / "in"
            mock_in.mkdir()
            (mock_in / "status.json").write_text(json.dumps({"uptime_ms": 65000}), encoding="utf-8")
            lan_ip = ".".join(["192", "168", "7", "23"])
            home_path = "/" + "Users" + "/alice/Library/Caches/x"
            (mock_in / "klog.txt").write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0: root:xnu",
                        "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[WBTabGroupSyncAgentProxy _remoteObjectProxy] (lock=+8 conn=+16 proto=none)",
                        "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[WBSSafariBookmarksSyncAgentConnection remoteObjectProxy] (lock=+16 conn=+8 proto=WBSSafariBookmarksSyncAgentProtocol)",
                        *[
                            f"com.apple.xpc.launchd|2026-12-19 03:57:0{i} (user/501) <Warning>: failed lookup: name = com.apple.SafariBookmarksSyncAgent, requestor = MobileSafari[334], error = 3: No such process {lan_ip} {home_path}"
                            for i in range(3)
                        ],
                        "PONG ADRENO: client Maps slot 3 window 384 MiB",
                        self._zc_line("64", 1000, 0),
                        self._zc_line("64", 9000, 8000),
                        self._zc_line("64", 12000, 11000),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_d = td_p / "out"
            res = self._run_snap(["--mock-dir", str(mock_in), "--out-dir", str(out_d), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            raw_json = (out_d / "snapshot.json").read_text(encoding="utf-8")
            doc = json.loads(raw_json)
            md = (out_d / "snapshot.md").read_text(encoding="utf-8")

            ssg = doc["safari_sync_guard"]
            self.assertEqual((ssg["status"], ssg["error3_count"], ssg["guard_installed"], ssg["guard_disabled"]), ("ARMED", 3, True, False))
            self.assertEqual(doc["gpu_summary"]["gpu_window_slots"]["maps_status"], "OK_384")
            self.assertTrue(doc["gpu_summary"]["compositor_stall"]["detected"], doc["gpu_summary"]["compositor_stall"])
            self.assertEqual(doc["gpu_summary"]["compositor_stall"]["max_streak_frames"], 11000)
            # backward compatible keys remain
            for key in ("vm_summary", "audio_summary", "gpu_summary", "doctor_summary", "crash_triage", "overall_status", "steps"):
                self.assertIn(key, doc)

            self.assertIn("compositor_stall", md)
            self.assertIn("detected=`True`", md)
            self.assertIn("DU-176 Maps 窗口", md)
            self.assertIn("OK_384", md)
            self.assertIn("MobileSafari SyncAgent UAF 守卫", md)
            self.assertIn("status=**`ARMED`**", md)
            self.assertIn("`error=3` 触发=`3` 次", md)
            for blob in (raw_json, md):
                self.assertNotIn(lan_ip, blob)
                self.assertNotIn(home_path, blob)
                self.assertNotIn("/" + "Users" + "/alice", blob)
            self.assertIn("<LAN_IP>", raw_json)
            self.assertIn("$HOME", raw_json)

            # Clean snapshot: no Safari signal => no Safari line; clean compositor => detected=False
            clean_in = td_p / "clean-in"
            clean_in.mkdir()
            (clean_in / "status.json").write_text(json.dumps({"uptime_ms": 1000}), encoding="utf-8")
            (clean_in / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0: root:xnu\n" + self._zc_line("64", 1000, 10) + "\n" + self._zc_line("64", 9000, 20) + "\n",
                encoding="utf-8",
            )
            clean_out = td_p / "clean-out"
            res_c = self._run_snap(["--mock-dir", str(clean_in), "--out-dir", str(clean_out), "--quiet"])
            self.assertEqual(res_c.returncode, 0, res_c.stderr)
            doc_c = json.loads((clean_out / "snapshot.json").read_text(encoding="utf-8"))
            md_c = (clean_out / "snapshot.md").read_text(encoding="utf-8")
            self.assertEqual(doc_c["safari_sync_guard"]["status"], "ABSENT")
            self.assertFalse(doc_c["gpu_summary"]["compositor_stall"]["detected"])
            self.assertIn("detected=`False`", md_c)
            self.assertNotIn("MobileSafari SyncAgent UAF 守卫", md_c)

    def test_task32_live_window_probe_rendered_only_when_observed(self) -> None:
        """v65 `live_window_probe` -> `live_probe=<diagnosis> (Maps live_peak=N MiB)` in snapshot.md; legacy logs unchanged."""
        snap = _load_snap_module()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            for name, lp, diag in (("live", 360, "TRUE_LIVE_DEMAND"), ("frag", 140, "FRAGMENTATION_OR_DEFERRED_REAP")):
                mock_in = td_p / f"{name}-in"
                mock_in.mkdir()
                (mock_in / "status.json").write_text(json.dumps({"uptime_ms": 1000}), encoding="utf-8")
                (mock_in / "klog.txt").write_text(
                    "Darwin Kernel Version 24.6.0: root:xnu\n" + "\n".join(_v65_maps_lines(lp)) + "\n", encoding="utf-8"
                )
                out_d = td_p / f"{name}-out"
                res = self._run_snap(["--mock-dir", str(mock_in), "--out-dir", str(out_d), "--quiet"])
                self.assertEqual(res.returncode, 0, res.stderr)
                doc = json.loads((out_d / "snapshot.json").read_text(encoding="utf-8"))
                md = (out_d / "snapshot.md").read_text(encoding="utf-8")
                self.assertEqual(doc["gpu_summary"]["gpu_window_slots"]["live_window_probe"]["maps_diagnosis"], diag)
                self.assertIn(f"live_probe={diag} (Maps live_peak={lp} MiB)", md)
            # Legacy v63/v64 log: observed=False -> no live_probe text at all.
            legacy_in = td_p / "legacy-in"
            legacy_in.mkdir()
            (legacy_in / "status.json").write_text(json.dumps({"uptime_ms": 1000}), encoding="utf-8")
            (legacy_in / "klog.txt").write_text(
                "Darwin Kernel Version 24.6.0: root:xnu\nPONG ADRENO: client Maps slot 3 window 384 MiB\n"
                "PONG ADRENO: client Maps closed slot 3 peak 383 of 384 MiB\n",
                encoding="utf-8",
            )
            legacy_out = td_p / "legacy-out"
            res = self._run_snap(["--mock-dir", str(legacy_in), "--out-dir", str(legacy_out), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            md_l = (legacy_out / "snapshot.md").read_text(encoding="utf-8")
            self.assertIn("DU-176 Maps 窗口", md_l)
            self.assertNotIn("live_probe", md_l)
        self.assertEqual(snap._live_probe_note({}), "")
        self.assertEqual(snap._live_probe_note({"live_window_probe": {"observed": False}}), "")
        self.assertEqual(snap._live_probe_note(None), "")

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
