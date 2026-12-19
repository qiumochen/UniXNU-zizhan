#!/usr/bin/env python3
"""Host unit tests for tools/zizhan/mac/run-wave-defaulton-smoke.py."""
from __future__ import annotations

import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("run_wave_defaulton_smoke", ROOT / "tools/zizhan/mac/run-wave-defaulton-smoke.py")
assert SPEC and SPEC.loader
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


class RunWaveDefaultOnSmokeTest(unittest.TestCase):
    def test_defaulton_klog_proof_pass(self) -> None:
        sample_klog = "\n".join([
            "ZIZHAN_DAILY: profile=1 (thermal=2 cpu90 gpu85, sleep=1, chg_ma=1500, slpi=4, als_autobright=0, bt_probe=4, audio_svc=1, audio_prm=42, cam_raw10=1, vrr=0, inject_apps=1)",
            "ArmCpu: platform sleep hook installed",
            "ShengBattmgr: fcc=1500000",
            "ZIZHAN_SLPI: RUNNING pas=12 region=88000000+1900000",
            "Zizhan sensors HID: accelerometer opened, gyro opened, compass opened (legacy)",
            "ZIZHAN_BT_PROBE: RUNNING mode=4 readonly=0 ibs_legacy=0",
            "ZIZHAN_AUDIO_SERVICE: published class=ZizhanAudio control=4096 ring=65536 capture=32768",
            "ZIZHAN_AUDIO_PRM: RUNNING bounded90s no-codec-output=1",
            "ZIZHAN_AUDIO_DAEMON: READY inflight=4 bound_s=0 amp=1 capture=1 audio_output=0",
            "ZIZHAN_CAM_STREAM: registered 960x720 3-camera + AF + haptics + receiver sysctl service (idle=0mW raw10=1)",
            "PONG PANEL: timing switch to 120 Hz: 9 packets sent, rc 0, 5000 us",
            "ZIZHAN_COMPAT_GFXPROBE: 6/6 PASS",
            "ZIZHAN_COMPAT_FULLSMOKE: 9/9 PASS",
        ])
        verify_stub = {
            "klog_doctor": {
                "slpi_vrr": {"vrr_enabled": False, "vrr_to60_max": 0, "vrr_to120_max": 0, "vrr_skips_max": 0, "vrr_errors": 0},
                "sensors40_health": {"gyr_total": 450, "hid_compass_typed_mode": False},
                "sleep_pmrd_0058": {"sleep_trans_count": 1, "sleep_trans_unfinished": 0, "pmrd_hang": None},
                "compat_suite": {"cam_sweep_pass_count": 1},
            }
        }
        res = MOD.check_defaulton_klog_proof(sample_klog, verify_stub)
        self.assertTrue(res["all_pass"], res)
        self.assertEqual(res["failed"], [])

    def test_defaulton_klog_proof_catches_violation(self) -> None:
        bad_klog = "ZIZHAN_DAILY: profile=1\nZIZHAN_AUDIO_DAEMON: READY audio_output=1\nZIZHAN_GNSS: RUNNING\n"
        res = MOD.check_defaulton_klog_proof(bad_klog, {"klog_doctor": {}})
        self.assertFalse(res["all_pass"])
        self.assertIn("default_off_invariants_ok", res["failed"])
        self.assertIn("audio_service_capture_prm42_silent", res["failed"])

    def test_wait_until_online_rediscovers_changed_dhcp_host(self) -> None:
        class FakeClient:
            def __init__(self) -> None:
                self.host = "198.51.100.109"
                self.calls = 0

            def get_status(self, *, timeout: float = 2.0, check_breaker: bool = False) -> dict:
                self.calls += 1
                if self.host == "198.51.100.126":
                    return {"ok": True}
                return {"ok": False, "http": 0}

        fc = FakeClient()
        st = MOD.wait_until_online(fc, max_wait_s=5.0, poll_s=0.01, rediscover=lambda: "198.51.100.126")
        self.assertTrue(st.get("ok"))
        self.assertEqual(fc.host, "198.51.100.126")

    def test_smoke_uses_paginated_klog_and_verify_wave_dir(self) -> None:
        src = (ROOT / "tools/zizhan/mac/run-wave-defaulton-smoke.py").read_text(encoding="utf-8")
        self.assertIn("fetch_klog_bytes", src)
        self.assertIn("verify_wave_dir", src)
        self.assertNotIn("verify_wave_artifacts", src)

    def test_cli_strict_compositor_stall_default_and_toggle(self) -> None:
        seen: list[bool] = []
        orig_run, orig_zctl, orig_token, orig_client = MOD.run_smoke, MOD.load_zctl, MOD.load_token, MOD.SmokeClient

        class _Z:
            @staticmethod
            def discover_host(*a, **k):
                return "127.0.0.1"

        MOD.run_smoke = lambda client, out_dir, **kw: (
            seen.append(kw["strict_compositor_stall"]) or {"verify_verdict": "PASS", "defaulton_proof": {"all_pass": True}}
        )
        MOD.load_zctl = lambda: _Z()
        MOD.load_token = lambda *a, **k: "tok"
        MOD.SmokeClient = lambda *a, **k: object()
        try:
            with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
                base = ["--out-dir", td]
                self.assertEqual(MOD.main(base), 0)
                self.assertEqual(MOD.main(base + ["--no-strict-compositor-stall"]), 0)
                self.assertEqual(MOD.main(base + ["--strict-compositor-stall"]), 0)
        finally:
            MOD.run_smoke, MOD.load_zctl, MOD.load_token, MOD.SmokeClient = orig_run, orig_zctl, orig_token, orig_client
        self.assertEqual(seen, [True, False, True])

    def test_proof_gate_blocks_compositor_stall_and_keeps_legacy_pass(self) -> None:
        klog = "ZIZHAN_DAILY: profile=1\n"
        stall = {"status": "OK", "detected": True, "gate_failed": True, "max_streak_frames": 42}
        res = MOD.check_defaulton_klog_proof(klog, {"klog_doctor": {}, "compositor_stall": stall})
        self.assertFalse(res["checks"]["zero_compositor_stall_ok"])
        self.assertIn("zero_compositor_stall_ok", res["failed"])
        self.assertFalse(res["all_pass"])
        self.assertEqual(res["failure_reasons"], ["compositor_stall_detected:42"])
        # observe-only: stall tolerated
        res2 = MOD.check_defaulton_klog_proof(
            klog, {"klog_doctor": {}, "compositor_stall": stall}, strict_compositor_stall=False
        )
        self.assertTrue(res2["checks"]["zero_compositor_stall_ok"])
        self.assertNotIn("failure_reasons", res2)
        # legacy / clean verify dicts never trip the gate
        for legacy in ({"klog_doctor": {}}, {"klog_doctor": {}, "compositor_stall": {"detected": False, "gate_failed": False}}):
            self.assertTrue(MOD.check_defaulton_klog_proof(klog, legacy)["checks"]["zero_compositor_stall_ok"])

    def test_finalize_verification_forwards_strict_and_exposes_telemetry(self) -> None:
        calls: list[bool] = []
        stall = {"status": "OK", "detected": True, "gate_failed": True, "max_streak_frames": 9}
        slots = {"status": "OK", "maps_status": "PASS"}
        guard = {"status": "OK"}

        class _Z:
            @staticmethod
            def verify_wave_dir(out_dir, *, allow_boot_dhcp_warn=False, strict_compositor_stall=False):
                calls.append(strict_compositor_stall)
                return {
                    "verdict": "FAIL", "klog_doctor": {},
                    "compositor_stall": stall, "gpu_window_slots": slots, "safari_sync_guard": guard,
                }

        with tempfile.TemporaryDirectory() as td:
            fin = MOD.finalize_verification(_Z, Path(td), "ZIZHAN_DAILY: profile=1\n")
            self.assertEqual(calls, [True])
            self.assertFalse(fin["proof"]["all_pass"])
            self.assertEqual(fin["failure_reasons"], ["compositor_stall_detected:9"])
            self.assertEqual((fin["compositor_stall"], fin["gpu_window_slots"], fin["safari_sync_guard"]), (stall, slots, guard))
            self.assertTrue(fin["strict_compositor_stall"])
            fin2 = MOD.finalize_verification(_Z, Path(td), "", strict_compositor_stall=False)
            self.assertEqual(calls, [True, False])
            self.assertEqual(fin2["failure_reasons"], [])
            self.assertEqual(fin2["compositor_stall"], stall)

    def test_finalize_verification_legacy_stub_without_kwarg(self) -> None:
        class _Z:
            @staticmethod
            def verify_wave_dir(out_dir, allow_boot_dhcp_warn=False):
                return {"verdict": "PASS", "klog_doctor": {}}

        with tempfile.TemporaryDirectory() as td:
            fin = MOD.finalize_verification(_Z, Path(td), "")
        self.assertEqual(fin["verify_verdict"], "PASS")
        self.assertIsNone(fin["compositor_stall"])
        self.assertIsNone(fin["gpu_window_slots"])
        self.assertIsNone(fin["safari_sync_guard"])
        self.assertEqual(fin["failure_reasons"], [])
        self.assertTrue(fin["proof"]["checks"]["zero_compositor_stall_ok"])

    def test_run_smoke_source_wires_strict_flag(self) -> None:
        src = (ROOT / "tools/zizhan/mac/run-wave-defaulton-smoke.py").read_text(encoding="utf-8")
        self.assertIn("strict_compositor_stall=strict_compositor_stall", src)
        self.assertIn("strict_compositor_stall=args.strict_compositor_stall", src)


if __name__ == "__main__":
    unittest.main()
