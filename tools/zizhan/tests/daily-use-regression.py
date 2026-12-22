#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/daily-use-regression.py (DU-105)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools/zizhan/mac/daily-use-regression.py"

spec = importlib.util.spec_from_file_location("daily_use_regression", str(SCRIPT))
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


class DailyUseRegressionTests(unittest.TestCase):
    def test_refuses_attended_paths_and_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            att = root / "next-fix-1210-attended"
            att.mkdir()
            img = att / "pong-xnu-initial.img"
            img.write_bytes(b"img")
            ok, msg = mod.check_unattended_image_safe(img)
            self.assertFalse(ok)
            self.assertIn("attended", msg)

            # Silent path with forbidden token inside chosen-bootargs must still be refused
            sil = root / "silent-trial"
            sil.mkdir()
            simg = sil / "pong-xnu-initial.img"
            simg.write_bytes(b"img")
            (root / "silent-trial.chosen-bootargs.txt").write_text("zizhan_audio_attended=1\n", encoding="utf-8")
            ok2, msg2 = mod.check_unattended_image_safe(simg)
            self.assertFalse(ok2)
            self.assertIn("zizhan_audio_attended=1", msg2)

            # Clean silent image passes
            (root / "silent-trial.chosen-bootargs.txt").write_text("zizhan_pulse_dry=1 zizhan_haptics_dry=1\n", encoding="utf-8")
            ok3, msg3 = mod.check_unattended_image_safe(simg)
            self.assertTrue(ok3, msg3)

            # Unattended-prefixed silent directory must not false-positive on "attended" substring
            unatt = root / "unattended-v70-tier1-silent"
            unatt.mkdir()
            uimg = unatt / "pong-xnu-initial.img"
            uimg.write_bytes(b"img")
            (root / "unattended-v70-tier1-silent.chosen-bootargs.txt").write_text(
                "zizhan_pulse_dry=1 zizhan_haptics_dry=1\n", encoding="utf-8"
            )
            ok_unatt, msg_unatt = mod.check_unattended_image_safe(uimg)
            self.assertTrue(ok_unatt, msg_unatt)

            # Unattended prefix combined with attended suffix must still be rejected
            unatt_att = root / "unattended-v70-attended"
            unatt_att.mkdir()
            uaimg = unatt_att / "pong-xnu-initial.img"
            uaimg.write_bytes(b"img")
            ok_ua, msg_ua = mod.check_unattended_image_safe(uaimg)
            self.assertFalse(ok_ua)
            self.assertIn("attended", msg_ua)

            # Truncated ADT (<600 KB) must be rejected
            stage_dir = sil / "stage/EFI/UniXNU"
            stage_dir.mkdir(parents=True)
            adt = stage_dir / "kernel.macho.adt"
            adt.write_bytes(b"\x00" * 62616)
            ok4, msg4 = mod.check_unattended_image_safe(simg)
            self.assertFalse(ok4)
            self.assertIn("truncated ADT", msg4)

            # Full-size ADT carrying embedded attended token must be rejected
            adt.write_bytes(b"\x00" * 640000 + b"zizhan_audio_attended=1\x00")
            ok5, msg5 = mod.check_unattended_image_safe(simg)
            self.assertFalse(ok5)
            self.assertIn("zizhan_audio_attended=1", msg5)

            # Full-size clean silent ADT passes
            adt.write_bytes(b"\x00" * 640000 + b"zizhan_pulse_dry=1 zizhan_haptics_dry=1\x00")
            ok6, msg6 = mod.check_unattended_image_safe(simg)
            self.assertTrue(ok6, msg6)

    def test_latency_summary(self) -> None:
        s = mod.summarize_latencies([10.0, 20.0, 30.0, 40.0, 50.0])
        self.assertEqual(s["count"], 5)
        self.assertEqual(s["min"], 10.0)
        self.assertEqual(s["p50"], 30.0)
        self.assertEqual(s["max"], 50.0)
        self.assertEqual(mod.summarize_latencies([])["count"], 0)

    def test_cli_dry_run_and_attended_reject(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sil = root / "phase4-silent"
            sil.mkdir()
            simg = sil / "pong-xnu-initial.img"
            simg.write_bytes(b"x")
            res = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "coldboot-repeat", "--runs", "5", "--image", str(simg), "--dry-run", "--json"],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(res.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["plan"]["mode"], "coldboot-repeat")
            self.assertEqual(data["plan"]["rounds"], 5)

            att = root / "bad-attended"
            att.mkdir()
            aimg = att / "pong-xnu-initial.img"
            aimg.write_bytes(b"x")
            res2 = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "smoke", "--image", str(aimg), "--dry-run"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res2.returncode, 2)

    def test_summarize_soak_rounds_and_markdown(self) -> None:
        good_rounds = [
            {"ok": True, "cpu_c": 54.2, "gpu_c": 51.0, "batt_pct": 100 - (i // 4), "asleep_ms": 60000, "crashes": 0, "redlines": 0}
            for i in range(12)
        ]
        s = mod.summarize_soak_rounds(good_rounds, target_rounds=12)
        self.assertEqual(s["verdict"], "PASS")
        self.assertEqual(s["passed_rounds"], 12)
        self.assertEqual(s["total_sleep_ms"], 720000)
        md = mod.format_soak_markdown(s)
        self.assertIn("PASS", md)
        self.assertIn("12/12", md)

        # Thermal redline or crash must fail verdict
        hot_rounds = list(good_rounds)
        hot_rounds[5] = dict(hot_rounds[5], cpu_c=85.5)
        s2 = mod.summarize_soak_rounds(hot_rounds, target_rounds=12, max_temp_c=82.0)
        self.assertEqual(s2["verdict"], "FAIL")
        self.assertFalse(s2["thermal_ok"])

    def test_du200_offline_klog_trend_aggregator(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            kdir = Path(td)
            for idx, (dhcp_ms, cpu_c, gpu_c, asleep_ms) in enumerate([(2450, 52.0, 48.0, 60000), (2810, 58.5, 51.2, 120000)], start=1):
                (kdir / f"run{idx}.txt").write_text(
                    "\n".join(
                        [
                            "Darwin Kernel Version 24.6.0: boot",
                            f"wifi-net: dhcp link#1 direct first-out 1 out 2 (discover 1 request 1) in offer 1 nak 0 ack-after {dhcp_ms} ms",
                            f"ZIZHAN_THERMAL: summary samples=10 max_cpu={cpu_c} max_gpu={gpu_c} cap=0/0",
                            f"ZIZHAN_SLEEP: woke reason=2 asleep_ms={asleep_ms} ticks=240 wdt_pings=6 cpu_off_fail=0",
                        ]
                    )
                    + "\n",
                    encoding="utf-8",
                )
            res = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "trend", "--klog-dir", str(kdir), "--json"],
                capture_output=True, text=True, check=True,
            )
            doc = json.loads(res.stdout)
            self.assertEqual(doc["schema"], "zizhan-klog-trend-v1")
            self.assertEqual(doc["klog_count"], 2)
            self.assertEqual(doc["pass_count"], 2)
            self.assertEqual(doc["dhcp_ack_ms"]["count"], 2)
            md = mod.format_trend_markdown(doc)
            self.assertIn("历史 klog 多轮趋势汇总报告", md)
            self.assertIn("run1.txt", md)

    def test_du226_modular_wave_planner_breaker_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sil = root / "phase10-v16-silent"
            sil.mkdir()
            simg = sil / "pong-xnu-initial.img"
            simg.write_bytes(b"img")

            res = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "waves", "--wave", "wave-a,wave-b,wave-c", "--image", str(simg), "--dry-run", "--json"],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(res.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["wave_plan"]["schema"], "zizhan-wave-plan-v1")
            self.assertEqual(data["wave_plan"]["wave_count"], 3)
            self.assertTrue(data["wave_plan"]["guards"]["unattended_silent_only"])
            self.assertEqual(data["wave_plan"]["guards"]["max_consec_timeouts"], 3)

            # Unknown wave rejected
            bad = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "waves", "--wave", "wave-nope", "--dry-run"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(bad.returncode, 2)

            # Breaker & Markdown report check
            agg_ok = mod.evaluate_wave_breaker([
                {"id": "wave-a", "ok": True, "items": ["DU-141"], "elapsed_s": 120, "redlines": 0},
                {"id": "wave-b", "ok": True, "items": ["DU-146"], "elapsed_s": 310, "redlines": 0},
            ])
            self.assertEqual(agg_ok["verdict"], "PASS")
            self.assertFalse(agg_ok["breaker_tripped"])

            agg_trip = mod.evaluate_wave_breaker([
                {"id": "w1", "ok": False}, {"id": "w2", "ok": False}, {"id": "w3", "ok": False},
            ], max_consec_failures=3)
            self.assertEqual(agg_trip["verdict"], "FAIL")
            self.assertTrue(agg_trip["breaker_tripped"])

            md = mod.format_wave_report_markdown(
                data["wave_plan"],
                [{"id": "wave-a", "ok": True, "items": ["DU-141", "DU-35"], "elapsed_s": 180, "redlines": 0, "note": "ok"}],
            )
            self.assertIn("Zizhan 分波实机验收报告 (PASS)", md)
            self.assertIn("wave-a", md)

            # DU-254: combo-bc merged wave reduces ABL transitions in a single silent boot
            res_combo = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "waves", "--wave", "combo-bc", "--image", str(simg), "--dry-run", "--json"],
                capture_output=True, text=True, check=True,
            )
            dc = json.loads(res_combo.stdout)
            self.assertEqual(dc["wave_plan"]["wave_count"], 1)
            self.assertEqual(dc["wave_plan"]["waves"][0]["id"], "combo-bc")
            self.assertIn("DU-172", dc["wave_plan"]["waves"][0]["items"])
            self.assertIn("DU-121", dc["wave_plan"]["waves"][0]["items"])

    def test_du286_usb_attach_trend_aggregator(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            udir = Path(td)
            samples = [
                ("usb-attach-01.json", {"ok": True, "kicks": 0, "recovery_summary": {"dt_to_fastboot_s": 7.4}}),
                ("usb-attach-02.json", {"ok": True, "kicks": 0, "recovery_summary": {"dt_to_fastboot_s": 11.8}}),
                ("usb-attach-03.json", {"ok": False, "kicks": 2, "recovery_summary": {"dt_to_fastboot_s": None}}),
                ("usb-attach-04.json", {"ok": False, "kicks": 2, "recovery_summary": {"dt_to_fastboot_s": None}}),
            ]
            for name, obj in samples:
                (udir / name).write_text(json.dumps(obj), encoding="utf-8")
            res = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "usb-trend", "--usb-log-dir", str(udir), "--json"],
                capture_output=True, text=True, check=True,
            )
            doc = json.loads(res.stdout)
            self.assertEqual(doc["schema"], "zizhan-usb-trend-v1")
            self.assertEqual(doc["total_runs"], 4)
            self.assertEqual(doc["pass_count"], 2)
            self.assertEqual(doc["kicks0_pass_count"], 2)
            self.assertEqual(doc["total_kicks"], 4)
            self.assertEqual(doc["kick_recoveries"], 0)
            self.assertEqual(doc["max_fail_streak"], 2)
            self.assertTrue(doc["streak_alert"])
            md = mod.format_usb_trend_markdown(doc)
            self.assertIn("USB Fastboot 历史附着趋势报告", md)

    def test_du323_soak60_checkpoint_resume_and_thermal_trend(self) -> None:
        empty = mod.summarize_soak_checkpoints([])
        self.assertEqual(empty["resume_round"], 1)
        self.assertEqual(empty["verdict"], "EMPTY")

        ckpts = [
            {"round": 1, "ok": True, "temp_c": 31.2, "batt_pct": 100},
            {"round": 2, "ok": True, "temp_c": 34.8, "batt_pct": 99},
            {"round": 3, "ok": True, "temp_c": 37.5, "batt_pct": 98},
        ]
        s_ok = mod.summarize_soak_checkpoints(ckpts, max_temp_c=42.0)
        self.assertEqual(s_ok["schema"], "zizhan-soak-ckpt-v1")
        self.assertEqual(s_ok["completed_rounds"], 3)
        self.assertEqual(s_ok["resume_round"], 4)
        self.assertEqual(s_ok["peak_temp_c"], 37.5)
        self.assertEqual(s_ok["batt_delta_pct"], -2)
        self.assertFalse(s_ok["thermal_alert"])
        self.assertEqual(s_ok["verdict"], "PASS")

        hot = ckpts + [{"round": 4, "ok": True, "temp_c": 43.1, "batt_pct": 97}]
        s_hot = mod.summarize_soak_checkpoints(hot, max_temp_c=42.0)
        self.assertTrue(s_hot["thermal_alert"])
        self.assertEqual(s_hot["verdict"], "WARN")

    def test_du402_usb_trend_pre_reset_stats(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "usb-attach-a.json"
            p2 = Path(td) / "usb-attach-b.json"
            p1.write_text(
                json.dumps({"status": "PASS", "events": [{"phase": "lan_pre_reset_dwc3"}], "recovery_summary": {"pre_reset_dwc3": True, "kicks": 1, "dt_to_fastboot_s": 3.1}}),
                encoding="utf-8",
            )
            p2.write_text(
                json.dumps({"status": "NO_FASTBOOT", "events": [{"phase": "lan_pre_reset_dwc3"}], "recovery_summary": {"pre_reset_dwc3": True, "kicks": 2}}),
                encoding="utf-8",
            )
            doc = mod.aggregate_usb_attach_trends([p1, p2])
            self.assertEqual(doc["pre_reset_runs"], 2)
            self.assertEqual(doc["pre_reset_pass_count"], 1)
            self.assertEqual(doc["pre_reset_pass_rate_pct"], 50.0)
            md = mod.format_usb_trend_markdown(doc)
            self.assertIn("pre_reset_dwc3", md)

    def test_du483_wave_100apps_catalog_plan(self) -> None:
        ids = [w["id"] for w in mod.WAVE_CATALOG]
        self.assertIn("wave-100apps", ids)
        self.assertIn("wave-du495-v66", ids)
        plan = mod.plan_verification_waves("wave-100apps", None, Path("/tmp/du483-out"))
        self.assertEqual(len(plan["waves"]), 1)
        self.assertEqual(plan["waves"][0]["id"], "wave-100apps")
        self.assertIn("DU-473", plan["waves"][0]["items"])
        plan2 = mod.plan_verification_waves("wave-du495-v66", None, Path("/tmp/du514-out"))
        self.assertEqual(len(plan2["waves"]), 1)
        self.assertIn("DU-495", plan2["waves"][0]["items"])
        self.assertIn("wave-du567-v67", ids)
        plan3 = mod.plan_verification_waves("wave-du567-v67", None, Path("/tmp/du570-out"))
        self.assertEqual(len(plan3["waves"]), 1)
        self.assertIn("DU-567", plan3["waves"][0]["items"])
        self.assertIn("wave-soak60-v21", ids)
        self.assertIn("wave-phase40-v68", ids)
        self.assertIn("wave-phase42-e3-photos-fold", ids)
        plan4 = mod.plan_verification_waves("wave-soak60-v21", None, Path("/tmp/du595-out"))
        self.assertEqual(len(plan4["waves"]), 1)
        self.assertIn("DU-596", plan4["waves"][0]["items"])
        plan5 = mod.plan_verification_waves("wave-phase40-v68", None, Path("/tmp/du692-out"))
        self.assertEqual(len(plan5["waves"]), 1)
        self.assertIn("DU-660", plan5["waves"][0]["items"])
        self.assertIn("DU-685", plan5["waves"][0]["items"])
        self.assertIn("DU-686", plan5["waves"][0]["items"])
        plan6 = mod.plan_verification_waves("wave-phase42-e3-photos-fold", None, Path("/tmp/du706-out"))
        self.assertEqual(len(plan6["waves"]), 1)
        self.assertIn("DU-177", plan6["waves"][0]["items"])
        self.assertIn("DU-703", plan6["waves"][0]["items"])

    def test_host_task49_smoke_zctl_health_bounded_timeout(self) -> None:
        """Host Task #49: smoke-mode zctl health must never hang unbounded (mutation-verified)."""
        # Mutation proof: the pre-fix source called subprocess.run without timeout.
        src = SCRIPT.read_text(encoding="utf-8")
        smoke_call = (
            '[sys.executable, str(mac_dir / "zctl.py"), "health", '
            '"--save-dir", str(out_dir / "health")],'
        )
        self.assertIn(smoke_call, src)
        call_idx = src.index(smoke_call) + len(smoke_call)
        self.assertIn(
            'timeout=MODE_SPECS["smoke"]["default_timeout_s"]',
            src[call_idx : call_idx + 260],
        )

        # Runtime proof: a hung child is terminated by the 0.5 s bound.
        with tempfile.TemporaryDirectory(prefix="zizhan-h49-smoke-") as td:
            root = Path(td)
            hung = root / "hung-zctl.py"
            hung.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n", encoding="utf-8")
            start = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                subprocess.run([sys.executable, str(hung)], timeout=0.5)
            self.assertLess(time.monotonic() - start, 5.0)

            # main() fail-closed path: subprocess.run raising TimeoutExpired returns 124.
            real_run = mod.subprocess.run
            try:
                def _hung_run(args, **kwargs):
                    raise subprocess.TimeoutExpired(cmd=args, timeout=kwargs.get("timeout", 0.5))

                mod.subprocess.run = _hung_run
                import contextlib
                import io
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    rc = mod.main(["--mode", "smoke", "--out-dir", str(root / "out")])
                self.assertEqual(rc, 124)
                self.assertIn("smoke timeout", stderr.getvalue())
            finally:
                mod.subprocess.run = real_run

    def test_du554_usb_trend_advisory_and_link_down(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "usb-attach-1.json"
            p2 = Path(td) / "usb-attach-2.json"
            p1.write_text(
                json.dumps({"status": "PASS", "reason": "READY", "cooldown_advisory": {"recommended_action": "ready"}}),
                encoding="utf-8",
            )
            p2.write_text(
                json.dumps({"status": "FAIL", "reason": "USB_HOST_LINK_DOWN", "cooldown_advisory": {"recommended_action": "check_wired_usb_or_replug"}}),
                encoding="utf-8",
            )
            doc = mod.aggregate_usb_attach_trends([p1, p2])
            self.assertEqual(doc["usb_host_link_down_prevented"], 1)
            self.assertEqual(doc["advisory_ready_runs"], 1)
            self.assertEqual(doc["advisory_ready_pass_count"], 1)
            md = mod.format_usb_trend_markdown(doc)
            self.assertIn("USB_HOST_LINK_DOWN", md)

    def test_du606_soak60_live_series_schema(self) -> None:
        ckpt_doc = {
            "rounds_completed": 3,
            "rounds_target": 12,
            "series": [
                {"round": 1, "batt_soc_pct": 100, "batt_mv": 4410, "cpu_thermal_lvl": 0, "gpu_thermal_lvl": 0, "reconnect_s": 0.4, "hb_fail": 0},
                {"round": 2, "batt_soc_pct": 99, "batt_mv": 4395, "cpu_thermal_lvl": 1, "gpu_thermal_lvl": 0, "reconnect_s": 1.2, "hb_fail": 0},
                {"round": 3, "batt_soc_pct": 98, "batt_mv": 4380, "cpu_thermal_lvl": 1, "gpu_thermal_lvl": 1, "reconnect_s": 0.9, "hb_fail": 0},
            ],
        }
        s = mod.summarize_soak_checkpoints(ckpt_doc)
        self.assertEqual(s["completed_rounds"], 3)
        self.assertEqual(s["resume_round"], 4)
        self.assertEqual(s["batt_delta_pct"], -2)
        self.assertEqual(s["batt_mv_delta"], -30)
        self.assertEqual(s["max_cpu_thermal_lvl"], 1)
        self.assertEqual(s["max_gpu_thermal_lvl"], 1)
        self.assertAlmostEqual(s["max_reconnect_s"], 1.2)
        self.assertFalse(s["thermal_alert"])
        self.assertEqual(s["verdict"], "PASS")

        hot_doc = {"series": ckpt_doc["series"] + [{"round": 4, "batt_soc_pct": 97, "batt_mv": 4360, "cpu_thermal_lvl": 3, "gpu_thermal_lvl": 2}]}
        s2 = mod.summarize_soak_checkpoints(hot_doc)
        self.assertTrue(s2["thermal_alert"])
        self.assertEqual(s2["verdict"], "WARN")

    def test_du635_soak_image_bootargs_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sil = root / "phase33-v23-silent"
            stage = sil / "stage/EFI/UniXNU"
            stage.mkdir(parents=True)
            simg = sil / "pong-xnu-initial.img"
            simg.write_bytes(b"img")
            (stage / "kernel.macho.adt").write_bytes(b"\x00" * 640000)

            # Missing zizhan_debugd=1 must be rejected in soak60/waves modes
            (stage / "unixnu.toml").write_text('args = "serial=3"\n', encoding="utf-8")
            (root / "phase33-v23-silent.chosen-bootargs.txt").write_text(
                "zizhan_pulse_dry=1 zizhan_haptics_dry=1\n", encoding="utf-8"
            )
            ok_bad, msg_bad = mod.check_soak_image_bootargs(simg)
            self.assertFalse(ok_bad)
            self.assertIn("zizhan_debugd=1", msg_bad)

            cli_bad = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "soak60", "--image", str(simg), "--dry-run"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(cli_bad.returncode, 2)
            self.assertIn("zizhan_debugd=1", cli_bad.stderr)

            # Disabling default-ON sleep via zizhan_sleep=0 or zizhan_daily=0 must also be rejected (DU-755)
            (root / "phase33-v23-silent.chosen-bootargs.txt").write_text(
                "zizhan_debugd=1 zizhan_sleep=0 zizhan_pulse_dry=1 zizhan_haptics_dry=1\n",
                encoding="utf-8",
            )
            ok_nosleep, msg_nosleep = mod.check_soak_image_bootargs(simg)
            self.assertFalse(ok_nosleep)
            self.assertIn("zizhan_sleep=0", msg_nosleep)

            # Default-ON canonical silent flags (zero redundant zizhan_sleep=1, NUL-terminated) without dbg-token must fail (DU-646/DU-755)
            (root / "phase33-v23-silent.chosen-bootargs.txt").write_bytes(
                b"zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1\x00"
            )
            ok_notok, msg_notok = mod.check_soak_image_bootargs(simg, require_metadata=True)
            self.assertFalse(ok_notok)
            self.assertIn("zizhan-dbg-token", msg_notok)

            # With embedded zizhan-dbg-token in full ADT, passes soak60 and waves (and catalog includes wave-defaulton-main-v25)
            (stage / "kernel.macho.adt").write_bytes(b"\x00" * 640000 + b"zizhan-dbg-token\x00")
            ok_good, msg_good = mod.check_soak_image_bootargs(simg, require_metadata=True)
            self.assertTrue(ok_good, msg_good)
            self.assertTrue(any(w["id"] == "wave-defaulton-main-v25" for w in mod.WAVE_CATALOG))
            cli_ok = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "soak60", "--image", str(simg), "--dry-run", "--json"],
                capture_output=True, text=True, check=True,
            )
            self.assertTrue(json.loads(cli_ok.stdout)["ok"])

    def test_du675_render_soak60_milestone_report(self) -> None:
        soak = {
            "rounds_completed": 12,
            "rounds_target": 12,
            "elapsed_s": 3612.4,
            "abort_reason": "",
            "hb_ok": 180,
            "hb_fail": 0,
            "thermal_pauses": 0,
            "series": [
                {
                    "round": i,
                    "elapsed_s": round(i * 301.0, 1),
                    "batt_soc_pct": 100,
                    "batt_mv": 4386 - i,
                    "cpu_thermal_lvl": 0,
                    "gpu_thermal_lvl": 0,
                    "zc_pre": i * 100,
                    "zc_post": i * 100 + 850,
                    "reconnect_s": 6.5 + (i % 3) * 0.5,
                    "hb_fail": 0,
                }
                for i in range(1, 13)
            ],
        }
        vw = {
            "redlines": {"nonzero_count": 0},
            "sleep_health": {"sleep_trans_max_s": 0.31, "sleep_trans_unfinished": 0},
        }
        kd = {
            "cloud_daemons": {"running_count": 8},
            "gpu_bo_pool": {
                "samples": 24,
                "pool_mib": 1024,
                "in_use_last_mib": 320,
                "peak_mib": 687,
                "fell_back_total": 0,
                "scattered_total": 0,
            },
            "gpu_fence": {"zc": {"fence_timeouts": 0, "latch_timeouts": 0}},
            "dcvs": {"gpu": {"failed_changes": 0}},
        }
        md = mod.render_soak60_milestone_report(soak, verify_wave=vw, klog_doctor=kd, kernel_tag="gpu-v24")
        self.assertIn("`PASS`", md)
        self.assertIn("`12/12`", md)
        self.assertIn("`8/8`", md)
        self.assertIn("峰值 `687/1024 MiB`", md)
        self.assertIn("`fell_back=0`", md)
        self.assertIn("非零红线 `0`", md)
        self.assertIn("| 12 |", md)

    def test_du675_render_soak60_real_v24_schema(self) -> None:
        soak = {
            "rounds_completed": 12,
            "rounds_target": 12,
            "total_duration_s": 3606.6,
            "abort_reason": "",
            "hb_ok": 244,
            "hb_fail": 2,
            "thermal_pauses": 0,
            "series": [
                {
                    "round": i,
                    "elapsed_s": round(i * 300.2, 1),
                    "batt_soc_pct": 100,
                    "batt_mv": 4386 if i < 8 else 4385,
                    "cpu_thermal_lvl": 0,
                    "gpu_thermal_lvl": 0,
                    "zc_pre": i * 1000,
                    "zc_post": i * 1000 + 1300,
                    "reconnect_s": 7.03 if i == 1 else 0.13,
                    "hb_fail": 2,
                }
                for i in range(1, 13)
            ],
        }
        vw = {
            "redline_hits": 1,
            "non_fatal_boot_dhcp_only": True,
            "sleep_health": {"sleep_trans_max_s": 0.139, "sleep_trans_unfinished": 0},
        }
        kd = {
            "cloud_daemons": {"running_count": 0, "daemons": {"apsd": {"spawns": 0}}},
            "gpu_bo_pool": {
                "samples": 66,
                "pool_mib": 1024,
                "in_use_last_mib": 862,
                "peak_mib": 1006,
                "fell_back_total": 41,
                "scattered_total": 41,
            },
            "gpu_fence": {"zc": {"fence_timeouts": 0, "latch_timeouts": 0}},
            "dcvs": {"gpu": {"failed_transitions": 0}},
        }
        md = mod.render_soak60_milestone_report(soak, verify_wave=vw, klog_doctor=kd, kernel_tag="gpu-v24")
        self.assertIn("`PASS_WITH_WARNINGS`", md)
        self.assertIn("`3606.6 s`", md)
        self.assertIn("仅开机单次慢 DHCP", md)
        self.assertIn("`dcvs_failed=0`", md)
        self.assertIn("滚动覆盖开机启动段", md)

    def test_phase82_standalone_chosen_adt_and_nan_bool_guards(self) -> None:
        import struct

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Standalone copied .img with attended token ONLY inside embedded ADT /chosen zizhan-boot-args
            standalone = root / "copied-silent-candidate.img"
            val = b"zizhan_pulse_dry=1 zizhan_audio_attended=1\x00"
            blob = b"\x00" * 64 + b"zizhan-boot-args" + (b"\x00" * 16) + struct.pack("<I", len(val)) + val
            standalone.write_bytes(blob)
            ok, msg = mod.check_unattended_image_safe(standalone)
            self.assertFalse(ok)
            self.assertIn("zizhan_audio_attended=1", msg)
            self.assertIn("chosen zizhan-boot-args", msg)

            # Clean standalone .img with silent zizhan-boot-args passes
            val_ok = b"zizhan_pulse_dry=1 zizhan_haptics_dry=1\x00"
            standalone.write_bytes(b"\x00" * 64 + b"zizhan-boot-args" + (b"\x00" * 16) + struct.pack("<I", len(val_ok)) + val_ok)
            ok2, msg2 = mod.check_unattended_image_safe(standalone)
            self.assertTrue(ok2, msg2)

            # 2. --require-silent-bootargs without --image MUST fail closed (rc=2)
            res = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "smoke", "--require-silent-bootargs", "--dry-run"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 2)
            self.assertIn("--require-silent-bootargs requires --image", res.stderr)

            # 3. NaN/bool temperatures MUST fail-closed (never silently pass thermal_ok / thermal_alert)
            nan_rounds = [{"ok": True, "cpu_c": float("nan"), "gpu_c": 45.0, "batt_pct": 90}]
            s_nan = mod.summarize_soak_rounds(nan_rounds, target_rounds=1)
            self.assertFalse(s_nan["thermal_ok"])
            self.assertEqual(s_nan["verdict"], "FAIL")

            ckpt_nan = mod.summarize_soak_checkpoints([{"round": 1, "ok": True, "temp_c": float("nan")}])
            self.assertTrue(ckpt_nan["thermal_alert"])
            self.assertEqual(ckpt_nan["verdict"], "WARN")

            ckpt_bool = mod.summarize_soak_checkpoints([{"round": 1, "ok": True, "temp_c": True}])
            self.assertTrue(ckpt_bool["thermal_alert"])

            # 4. Malformed usb-attach kicks/elapsed_s must not crash trend aggregation
            bad_usb = root / "usb-attach-bad.json"
            bad_usb.write_text(
                json.dumps({"status": "PASS", "kicks": "not-an-int", "events": [{"phase": "ready", "elapsed_s": "oops"}]}),
                encoding="utf-8",
            )
            ut = mod.aggregate_usb_attach_trends([bad_usb])
            self.assertEqual(ut["total_runs"], 1)
            self.assertEqual(ut["pass_count"], 1)
            self.assertEqual(ut["total_kicks"], 0)

    def test_rq10_darwinboot_cmdline_and_chosen_bounds(self) -> None:
        import struct

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sil = root / "v63-bounds-silent"
            stage = sil / "stage/EFI/UniXNU"
            stage.mkdir(parents=True)
            img = sil / "pong-xnu-initial.img"
            img.write_bytes(b"img")
            (stage / "kernel.macho.adt").write_bytes(b"\x00" * 640000 + b"zizhan-dbg-token\x00")

            def _make_padded_args(target_len: int, prefix: str) -> str:
                # Build unique valid tokens of exact byte length `target_len`.
                toks = [prefix]
                idx = 0
                while True:
                    cur = " ".join(toks)
                    rem = target_len - len(cur)
                    if rem == 0:
                        return cur
                    if rem <= 16:
                        toks.append("x=" + ("1" * (rem - 3)))
                        return " ".join(toks)
                    toks.append(f"k{idx:03d}=1")
                    idx += 1

            # 1023 B cmdline passes; 1024 B fails (DarwinBoot24 < 1024 B hard limit)
            args_1023 = _make_padded_args(1023, "serial=0")
            self.assertEqual(len(args_1023.encode("utf-8")), 1023)
            (stage / "unixnu.toml").write_text(f'[[entry]]\nargs = "{args_1023}"\n', encoding="utf-8")
            ok_1023, msg_1023 = mod.check_unattended_image_safe(img)
            self.assertTrue(ok_1023, msg_1023)

            args_1024 = _make_padded_args(1024, "serial=0")
            self.assertEqual(len(args_1024.encode("utf-8")), 1024)
            (stage / "unixnu.toml").write_text(f'[[entry]]\nargs = "{args_1024}"\n', encoding="utf-8")
            ok_1024, msg_1024 = mod.check_unattended_image_safe(img)
            self.assertFalse(ok_1024)
            self.assertIn("1023 B", msg_1024)

            # Reset unixnu.toml to short valid cmdline; test /chosen zizhan-boot-args 1020 vs 1021 B & embedded NUL
            (stage / "unixnu.toml").write_text('[[entry]]\nargs = "serial=0 pong_autoreset=420"\n', encoding="utf-8")
            chosen_file = root / "v63-bounds-silent.chosen-bootargs.txt"
            chosen_1020 = _make_padded_args(1020, "zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1")
            self.assertEqual(len(chosen_1020.encode("utf-8")), 1020)
            chosen_file.write_bytes(chosen_1020.encode("utf-8") + b"\x00")
            ok_c1020, msg_c1020 = mod.check_unattended_image_safe(img)
            self.assertTrue(ok_c1020, msg_c1020)

            chosen_1021 = _make_padded_args(1021, "zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1")
            self.assertEqual(len(chosen_1021.encode("utf-8")), 1021)
            chosen_file.write_bytes(chosen_1021.encode("utf-8") + b"\x00")
            ok_c1021, msg_c1021 = mod.check_unattended_image_safe(img)
            self.assertFalse(ok_c1021)
            self.assertIn("1020 B", msg_c1021)

            chosen_file.write_bytes(b"zizhan_pulse_dry=1\x00zizhan_haptics_dry=1\x00")
            ok_nul, msg_nul = mod.check_unattended_image_safe(img)
            self.assertFalse(ok_nul)
            self.assertIn("embedded NUL", msg_nul)

            # Standalone copied .img with 1024 B embedded args or 1021 B embedded ADT zizhan-boot-args must fail
            standalone = root / "standalone-silent.img"
            standalone.write_bytes(f'args = "{args_1024}"\n'.encode("utf-8"))
            ok_sa_cmd, msg_sa_cmd = mod.check_unattended_image_safe(standalone)
            self.assertFalse(ok_sa_cmd)
            self.assertIn("1023 B", msg_sa_cmd)

            bad_val = chosen_1021.encode("utf-8") + b"\x00"
            standalone.write_bytes(
                b"\x00" * 32 + b"zizhan-boot-args" + (b"\x00" * 16) + struct.pack("<I", len(bad_val)) + bad_val
            )
            ok_sa_zba, msg_sa_zba = mod.check_unattended_image_safe(standalone)
            self.assertFalse(ok_sa_zba)
            self.assertIn("1020 B", msg_sa_zba)

    def test_rq10_unattended_silence_variants_and_duplicates(self) -> None:
        import struct

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sil = root / "v63-variants-silent"
            stage = sil / "stage/EFI/UniXNU"
            stage.mkdir(parents=True)
            img = sil / "pong-xnu-initial.img"
            img.write_bytes(b"img")
            (stage / "kernel.macho.adt").write_bytes(b"\x00" * 640000 + b"zizhan-dbg-token\x00")
            (stage / "unixnu.toml").write_text('[[entry]]\nargs = "serial=0 pong_autoreset=420"\n', encoding="utf-8")
            chosen = root / "v63-variants-silent.chosen-bootargs.txt"

            forbidden_variants = [
                "zizhan_audio_attended=2",
                "zizhan_audio_attended=0x1",
                "zizhan_audio_attended",
                "-zizhan_audio_attended",
                "-zizhan_audio_attended=1",
                "zizhan_user_present",
                "-zizhan_user_present=1",
                "zizhan_tone_x=2",
                "zizhan_pulse_hold=1",
                "zizhan_tone_repeat=1",
                "zizhan_pulse_dry=0x0",
                "zizhan_haptics_dry=00",
                "zizhan_pulse_dry=+0",
            ]
            for bad_tok in forbidden_variants:
                chosen.write_text(f"zizhan_debugd=1 {bad_tok}\n", encoding="utf-8")
                ok, msg = mod.check_unattended_image_safe(img)
                self.assertFalse(ok, f"expected refusal for {bad_tok!r}, got ok")
                self.assertIn(bad_tok, msg)

            # Explicit zizhan_audio_attended=0 is silent and allowed
            chosen.write_text(
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=0\n",
                encoding="utf-8",
            )
            ok_zero, msg_zero = mod.check_unattended_image_safe(img)
            self.assertTrue(ok_zero, msg_zero)

            # Duplicate/conflicting keys (single-file and cross-file) must fail-closed
            chosen.write_text(
                "zizhan_debugd=0 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1\n",
                encoding="utf-8",
            )
            ok_dup1, msg_dup1 = mod.check_unattended_image_safe(img)
            self.assertFalse(ok_dup1)
            self.assertIn("conflicting duplicate", msg_dup1)
            ok_soak_dup, msg_soak_dup = mod.check_soak_image_bootargs(img, require_metadata=True)
            self.assertFalse(ok_soak_dup)
            self.assertIn("conflicting duplicate", msg_soak_dup)

            # Cross-file duplicate key between unixnu.toml and .chosen-bootargs.txt
            (stage / "unixnu.toml").write_text(
                '[[entry]]\nargs = "serial=0 zizhan_audio_prewarm=1 pong_autoreset=420"\n', encoding="utf-8"
            )
            chosen.write_text(
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_prewarm=2\n",
                encoding="utf-8",
            )
            ok_cross, msg_cross = mod.check_unattended_image_safe(img)
            self.assertFalse(ok_cross)
            self.assertIn("conflicting duplicate", msg_cross)

            # Hex/octal zero disabling default-ON sleep must fail soak guard
            (stage / "unixnu.toml").write_text('[[entry]]\nargs = "serial=0 pong_autoreset=420"\n', encoding="utf-8")
            chosen.write_text(
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_sleep=0x0\n",
                encoding="utf-8",
            )
            ok_slp, msg_slp = mod.check_soak_image_bootargs(img, require_metadata=True)
            self.assertFalse(ok_slp)
            self.assertIn("zizhan_sleep=0", msg_slp)

            # Standalone .img cross-region duplicate between embedded args and ADT zizhan-boot-args
            standalone = root / "standalone-dup-silent.img"
            val = b"zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1\x00"
            standalone.write_bytes(
                b'args = "serial=0 zizhan_debugd=0"\n'
                + b"\x00" * 32
                + b"zizhan-boot-args"
                + (b"\x00" * 16)
                + struct.pack("<I", len(val))
                + val
            )
            ok_sa_dup, msg_sa_dup = mod.check_unattended_image_safe(standalone)
            self.assertFalse(ok_sa_dup)
            self.assertIn("conflicting duplicate", msg_sa_dup)

    def test_rq10_audio_prewarm_values_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sil = root / "phase97c-v63-prewarm-silent"
            stage = sil / "stage/EFI/UniXNU"
            stage.mkdir(parents=True)
            img = sil / "pong-xnu-initial.img"
            img.write_bytes(b"img")
            (stage / "kernel.macho.adt").write_bytes(b"\x00" * 640000 + b"zizhan-dbg-token\x00")
            (stage / "unixnu.toml").write_text('[[entry]]\nargs = "serial=0 pong_autoreset=420"\n', encoding="utf-8")
            chosen = root / "phase97c-v63-prewarm-silent.chosen-bootargs.txt"

            for prewarm in ("0", "1", "2"):
                chosen.write_bytes(
                    f"zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_prewarm={prewarm}\x00".encode(
                        "utf-8"
                    )
                )
                for mode in ("smoke", "soak60", "waves"):
                    res = subprocess.run(
                        [
                            sys.executable,
                            str(SCRIPT),
                            "--mode",
                            mode,
                            "--image",
                            str(img),
                            "--require-silent-bootargs",
                            "--dry-run",
                            "--json",
                        ],
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    self.assertTrue(json.loads(res.stdout)["ok"], f"prewarm={prewarm} mode={mode}")

            for bad_prewarm in ("zizhan_audio_prewarm=3", "zizhan_audio_prewarm=abc", "zizhan_audio_prewarm"):
                chosen.write_bytes(
                    f"zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 {bad_prewarm}\x00".encode("utf-8")
                )
                res_bad = subprocess.run(
                    [
                        sys.executable,
                        str(SCRIPT),
                        "--mode",
                        "soak60",
                        "--image",
                        str(img),
                        "--require-silent-bootargs",
                        "--dry-run",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res_bad.returncode, 2, f"expected rc=2 for {bad_prewarm}")
                self.assertIn("zizhan_audio_prewarm", res_bad.stderr)

    def test_esp_boot_transport_gates_coldboot_and_wave_defaults(self) -> None:
        import os

        # 1. Default & env resolution
        self.assertEqual(mod.resolve_default_boot_via(env={}), "usb-attach")
        self.assertEqual(mod.resolve_default_boot_via(env={"ZIZHAN_BOOT_VIA": "esp-boot"}), "esp-boot")
        self.assertEqual(mod.resolve_default_boot_via(env={"ZIZHAN_BOOT_VIA": "bogus"}), "usb-attach")
        self.assertEqual(mod.resolve_default_return_via("usb-attach", env={}), "fastboot")
        self.assertEqual(mod.resolve_default_return_via("esp-boot", env={}), "reboot-android")
        self.assertEqual(
            mod.resolve_default_return_via("usb-attach", env={"ZIZHAN_RETURN_VIA": "reboot-android"}),
            "reboot-android",
        )
        self.assertEqual(mod.resolve_default_return_via("esp-boot", explicit="fastboot", env={}), "fastboot")

        # 2. --boot-via esp-boot MUST enforce cpus=8, dry=1, debugd=1, strict pong_autoreset, no *-attended
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sil = root / "unattended-v71-esp-silent"
            stage = sil / "stage/EFI/UniXNU"
            stage.mkdir(parents=True)
            img = sil / "pong-xnu-initial.img"
            img.write_bytes(b"img")
            (stage / "kernel.macho.adt").write_bytes(b"\x00" * 640000 + b"zizhan-dbg-token\x00")
            (stage / "unixnu.toml").write_text(
                '[[entry]]\nargs = "-v keepsyms=1 cpus=8 serial=0 pong_autoreset=420"\n',
                encoding="utf-8",
            )
            chosen = root / "unattended-v71-esp-silent.chosen-bootargs.txt"
            chosen.write_bytes(b"zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1\x00")

            res_ok = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--mode", "daily", "--boot-via", "esp-boot",
                    "--require-silent-bootargs", "--image", str(img), "--dry-run", "--json",
                ],
                capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            plan_doc = json.loads(res_ok.stdout)["plan"]
            self.assertEqual(plan_doc["boot_via"], "esp-boot")
            self.assertEqual(plan_doc["return_via"], "reboot-android")
            self.assertTrue(plan_doc["guards"]["zero_abl_fastboot"])

            # Missing cpus=8 -> MUST refuse with rc=2
            (stage / "unixnu.toml").write_text(
                '[[entry]]\nargs = "-v keepsyms=1 cpus=4 serial=0 pong_autoreset=420"\n',
                encoding="utf-8",
            )
            res_cpu4 = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--mode", "daily", "--boot-via", "esp-boot",
                    "--require-silent-bootargs", "--image", str(img), "--dry-run",
                ],
                capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual(res_cpu4.returncode, 2)

            # Invalid pong_autoreset=0 -> MUST refuse with rc=2
            (stage / "unixnu.toml").write_text(
                '[[entry]]\nargs = "-v keepsyms=1 cpus=8 serial=0 pong_autoreset=0"\n',
                encoding="utf-8",
            )
            res_ar0 = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--mode", "daily", "--boot-via", "esp-boot",
                    "--require-silent-bootargs", "--image", str(img), "--dry-run",
                ],
                capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual(res_ar0.returncode, 2)

            # 3. run_coldboot_repeat with boot_via="esp-boot" saves :8089 klog before esp-boot return-android (zero ABL)
            calls: list[list[str]] = []

            def fake_cmd(cmd, *, env=None, timeout=60.0):
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                joined = " ".join(cmd)
                if "esp-boot.py" in joined and " boot " in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": "PASS", "debugd_host": "10.0.0.2"}), stderr=""
                    )
                if "zctl.py" in joined and "status" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="Uptime: 25s\n", stderr="")
                if "zctl.py" in joined and "log" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="0001.000 SpringBoard ready\n", stderr="")
                if "esp-boot.py" in joined and "return-android" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "PASS"}), stderr="")
                if "zizhan-klog-doctor.py" in joined:
                    j_idx = cmd.index("--json") + 1
                    Path(cmd[j_idx]).write_text(json.dumps({"redlines": {"total_redline_hits": 0}}), encoding="utf-8")
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected cmd in esp-boot coldboot: {cmd}")

            cb_out = root / "cb-esp"
            rep = mod.run_coldboot_repeat(
                REPO, img, cb_out, runs=1, boot_via="esp-boot", run_cmd_fn=fake_cmd, sleep_fn=lambda _: None
            )
            self.assertEqual(rep["runs_passed"], 1)
            self.assertEqual(rep["boot_via"], "esp-boot")
            self.assertEqual(rep["return_via"], "reboot-android")
            self.assertTrue((cb_out / "run-1-klog.txt").is_file())
            self.assertFalse(any("boot.sh" in " ".join(c) or "klog.py" in " ".join(c) for c in calls))
            log_idx = next(i for i, c in enumerate(calls) if "zctl.py" in " ".join(c) and "log" in c)
            ret_idx = next(i for i, c in enumerate(calls) if "esp-boot.py" in " ".join(c) and "return-android" in c)
            self.assertLess(log_idx, ret_idx, "klog must be saved from :8089 BEFORE return-android")

        # 4. Verify all 11 wave runners expose --boot-via esp-boot and respect ZIZHAN_BOOT_VIA
        wave_scripts = [
            "run-wave-tier2-apps15.py",
            "run-wave-photos-edit.py",
            "run-wave-cc30-stress.py",
            "run-wave-audio30-safari12.py",
            "run-wave-apps-deep-net10.py",
            "run-wave-cam-orient4-avmux3m.py",
            "run-wave-ipad-multitask-pip-kb-fold25.py",
            "run-wave-vpu-mic-bt-thermal.py",
            "run-wave-core5-perf-bench.py",
            "run-wave-ipa-batch-sideload.py",
            "run-wave-vrr60-standby120.py",
        ]
        prev_env = os.environ.get("ZIZHAN_BOOT_VIA")
        try:
            for wname in wave_scripts:
                wspec = importlib.util.spec_from_file_location(f"wave_chk_{wname.replace('-', '_')}", REPO / "tools/zizhan/mac" / wname)
                assert wspec and wspec.loader
                wmod = importlib.util.module_from_spec(wspec)
                wspec.loader.exec_module(wmod)
                base_argv = ["--mode", "vrr60"] if "vrr60" in wname else []

                os.environ.pop("ZIZHAN_BOOT_VIA", None)
                ns_def = wmod.build_parser().parse_args(base_argv)
                self.assertEqual(ns_def.boot_via, "usb-attach", wname)

                os.environ["ZIZHAN_BOOT_VIA"] = "esp-boot"
                ns_env = wmod.build_parser().parse_args(base_argv)
                self.assertEqual(ns_env.boot_via, "esp-boot", wname)

                ns_cli = wmod.build_parser().parse_args([*base_argv, "--boot-via", "esp-boot", "--return-via", "reboot-android"])
                self.assertEqual(ns_cli.boot_via, "esp-boot", wname)
                self.assertEqual(ns_cli.return_via, "reboot-android", wname)
        finally:
            if prev_env is None:
                os.environ.pop("ZIZHAN_BOOT_VIA", None)
            else:
                os.environ["ZIZHAN_BOOT_VIA"] = prev_env


if __name__ == "__main__":
    unittest.main()
