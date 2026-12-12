#!/usr/bin/env python3
"""Host unit tests for tools/zizhan/mac/run-wave-defaulton-smoke.py."""
from __future__ import annotations

import importlib.util
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
