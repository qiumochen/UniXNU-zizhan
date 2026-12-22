#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host offline unit tests for tools/zizhan/mac/no-fastboot-self-heal.py."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[3]
SELF_HEAL_SCRIPT = ROOT / "tools/zizhan/mac/no-fastboot-self-heal.py"
LAN_RESCUE_SCRIPT = ROOT / "tools/zizhan/mac/lan-rescue.py"


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _high_uptime_nf_doc() -> dict:
    return {
        "status": "FAIL",
        "reason": "NO_FASTBOOT",
        "entered": True,
        "recovery_summary": {
            "kicks": 2,
            "seen_fastboot_objects": False,
            "needs_physical_replug": True,
            "recommended_cooldown_s": 1080,
        },
        "post_front_usbc_connected": True,
        "post_front_usbc_active_ports": ["Port-USB-C@5"],
        "post_front_usbc_connection_counts": {"Port-USB-C@5": 808, "Port-USB-C@6": 1224},
        "cooldown_advisory": {
            "android_uptime_s": 4487.0,
            "front_usbc_connected": True,
            "front_usbc_active_ports": ["Port-USB-C@5", "Port-USB-C@6"],
            "front_usbc_connection_counts": {"Port-USB-C@5": 808, "Port-USB-C@6": 1224},
        },
    }


def _make_dual_ioacc(c5: int, c6: int, active_ports: list[str]) -> dict:
    return {
        "available": True,
        "front_usbc_connected": bool(active_ports),
        "front_usbc_active_ports": list(active_ports),
        "front_usbc_ports": [
            {
                "port": "Port-USB-C@5",
                "connection_active": "Port-USB-C@5" in active_ports,
                "connection_count": c5,
            },
            {
                "port": "Port-USB-C@6",
                "connection_active": "Port-USB-C@6" in active_ports,
                "connection_count": c6,
            },
        ],
    }


class TestNoFastbootSelfHeal(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sh_mod = _load_mod(SELF_HEAL_SCRIPT, "zizhan_test_no_fastboot_self_heal")
        cls.lr_mod = _load_mod(LAN_RESCUE_SCRIPT, "zizhan_test_no_fastboot_lan_rescue")

    def test_executable_and_cli_dry_run(self) -> None:
        self.assertTrue(SELF_HEAL_SCRIPT.is_file())
        self.assertTrue(bool(SELF_HEAL_SCRIPT.stat().st_mode & stat.S_IXUSR), "script must be chmod +x")
        with tempfile.TemporaryDirectory(prefix="zizhan-sh-dry-") as td:
            out_dir = Path(td) / "dry-out"
            res = subprocess.run(
                [sys.executable, str(SELF_HEAL_SCRIPT), "--dry-run", "--out", str(out_dir)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("DRY_RUN OK", res.stdout)
            sdoc = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(sdoc["ok"])
            self.assertEqual(sdoc["verdict"], "DRY_RUN_OK")
            self.assertTrue(sdoc["checks"]["lan_rescue_exists"])
            self.assertTrue(sdoc["checks"]["wait_android_exists"])
            self.assertTrue(sdoc["checks"]["usbkick_exists"])
            self.assertTrue(sdoc["checks"]["typec_cc_probe_exists"])
            self.assertTrue(sdoc["checks"]["usbkick_bash_n_ok"])

    def test_count_zero_is_noop(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-sh-zero-") as td:
            src_root = Path(td)
            (src_root / "logs").mkdir(parents=True, exist_ok=True)
            (src_root / "work").mkdir(parents=True, exist_ok=True)
            t0 = 1800300000.0
            p_pass = src_root / "logs/usb-attach-01-pass.json"
            p_pass.write_text(json.dumps({"status": "PASS", "reason": "READY", "entered": True}), encoding="utf-8")
            os.utime(p_pass, (t0 - 5000.0, t0 - 5000.0))

            calls: list[list[str]] = []

            def fake_run(cmd: list[str], *, env=None, timeout=30.0):
                calls.append(list(cmd))
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            out_dir = src_root / "out-zero"
            rc, summary = self.sh_mod.run_self_heal(
                out_dir=out_dir,
                src=src_root,
                run_cmd_fn=fake_run,
                now_fn=lambda: t0,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["verdict"], "NO_SELF_HEAL_NEEDED")
            self.assertEqual(calls, [], "count==0 must not invoke any external tool")
            self.assertFalse((src_root / "work/.zizhan-self-heal-once.json").exists())
            self.assertTrue((out_dir / "summary.json").is_file())

    def test_count_one_full_flow_and_lan_rescue_42m_handoff(self) -> None:
        """count==1: ABL return poll -> soft CC probe -> recover-usb --force -> wait-android ->
        wired ADB + usbkick remember -> marker & lock -> lan-rescue.py wait@300s -> ready@42m."""
        with tempfile.TemporaryDirectory(prefix="zizhan-sh-one-") as td:
            src_root = Path(td)
            (src_root / "logs").mkdir(parents=True, exist_ok=True)
            (src_root / "work").mkdir(parents=True, exist_ok=True)

            nf1_ts = 1800400000.0
            p_pass = src_root / "logs/usb-attach-01-pass.json"
            p_pass.write_text(json.dumps({"status": "PASS", "reason": "READY", "entered": True}), encoding="utf-8")
            os.utime(p_pass, (nf1_ts - 12000.0, nf1_ts - 12000.0))

            p_nf1 = src_root / "logs/usb-attach-02-nf1.json"
            p_nf1.write_text(json.dumps(_high_uptime_nf_doc()), encoding="utf-8")
            os.utime(p_nf1, (nf1_ts, nf1_ts))

            clock_val = [0.0]
            wall_val = [nf1_ts + 900.0]
            status_calls = [0]
            cmds: list[list[str]] = []

            def fake_sleep(sec: float) -> None:
                clock_val[0] += float(sec)
                wall_val[0] += float(sec)

            def fake_run(cmd: list[str], *, env=None, timeout=30.0):
                cmds.append(list(cmd))
                joined = " ".join(cmd)
                # Ensure zero USB/fastboot touches while waiting for ABL auto-return
                if "lan-rescue.py" in joined and cmd[-1] == "status":
                    status_calls[0] += 1
                    if status_calls[0] < 3:
                        return SimpleNamespace(returncode=1, stdout="", stderr="not reachable yet")
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps(
                            {
                                "host": "127.0.0.1",
                                "status": {
                                    "ok": True,
                                    "device": "zizhan",
                                    "usb_state": "CONFIGURED",
                                    "batt_pct": 95,
                                    "batt_temp_dc": 295,
                                    "uptime_s": 42,
                                },
                            }
                        ),
                        stderr="",
                    )
                if "run-wave-typec-cc-probe.py" in joined:
                    self.assertIn("--soft-cc-only", cmd)
                    self.assertNotIn("--enter-abl-if-cc-refreshed", cmd)
                    out_idx = cmd.index("--out") + 1
                    cc_dir = Path(cmd[out_idx])
                    cc_dir.mkdir(parents=True, exist_ok=True)
                    (cc_dir / "summary.json").write_text(
                        json.dumps(
                            {
                                "status": "PASS",
                                "cc_edge_triggered": False,
                                "cc_connection_delta": 0,
                                "uat12_hypothesis_verdict": "NO_CC_EDGE_OBSERVED_SOFT_ONLY",
                            }
                        ),
                        encoding="utf-8",
                    )
                    # Simulate non-zero (e.g. unsupported port_type) still not blocking recover-usb
                    return SimpleNamespace(
                        returncode=1,
                        stdout="UAT12_TYPEC_PROBE: status=PASS delta=0 cc_edge=False verdict=NO_CC_EDGE_OBSERVED_SOFT_ONLY\n",
                        stderr="",
                    )
                if "lan-rescue.py" in joined and "recover-usb" in cmd and "--force" in cmd:
                    wall_val[0] += 5.0
                    rb_marker = src_root / "work/.zizhan-last-android-reboot"
                    rb_marker.write_text(f"{int(wall_val[0])}\n", encoding="utf-8")
                    os.utime(rb_marker, (wall_val[0], wall_val[0]))
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "step": "forced_usb_reset_and_reboot"}),
                        stderr="",
                    )
                if "wait-android.py" in joined:
                    self.assertIn("--max-uptime", cmd)
                    self.assertIn("180", cmd)
                    self.assertIn("--timeout", cmd)
                    self.assertIn("150", cmd)
                    wall_val[0] += 45.0
                    return SimpleNamespace(
                        returncode=0,
                        stdout="WAIT_ANDROID: PASS attempts=4 elapsed=45.0 reason=boot_completed=1 product=zizhan\n",
                        stderr="",
                    )
                if cmd == ["adb", "devices"]:
                    return SimpleNamespace(
                        returncode=0,
                        stdout="List of devices attached\nzizhan01\tdevice\n192.0.2.9:5555\tdevice\n",
                        stderr="",
                    )
                if "usbkick.sh" in joined and cmd[-1] == "remember":
                    return SimpleNamespace(returncode=0, stdout="10:00:00 phone on hub 8-3 port 1\n", stderr="")
                raise AssertionError(f"Unexpected command invoked: {cmd}")

            out_dir = src_root / "out-one"
            rc, summary = self.sh_mod.run_self_heal(
                out_dir=out_dir,
                src=src_root,
                wait_abl_return_timeout_s=1500.0,
                abl_poll_interval_s=20.0,
                run_cmd_fn=fake_run,
                sleep_fn=fake_sleep,
                clock_fn=lambda: clock_val[0],
                now_fn=lambda: wall_val[0],
            )
            self.assertEqual(rc, 0, summary)
            self.assertEqual(summary["verdict"], "SELF_HEAL_ONCE_COOLDOWN_42M")
            self.assertEqual(summary["abl_return_wait"]["attempts"], 3)
            self.assertTrue(summary["forced_usb_reset_and_reboot"])
            self.assertTrue(summary["post_reboot_verified"])
            self.assertTrue(summary["wired_adb_verified"])
            self.assertTrue(summary["usbkick_remember_ok"])

            # Verify zero usb-attach / fastboot / uhubctl calls ever occurred
            for c in cmds:
                joined = " ".join(c)
                self.assertNotIn("usb-attach.py", joined)
                self.assertNotIn("fastboot", joined)
                self.assertNotIn("uhubctl", joined)

            # Verify marker file written atomically with exact required schema
            marker_path = src_root / "work/.zizhan-self-heal-once.json"
            self.assertTrue(marker_path.is_file())
            mdoc = json.loads(marker_path.read_text(encoding="utf-8"))
            self.assertEqual(mdoc["schema"], "zizhan-self-heal-once-v1")
            self.assertTrue(mdoc["forced_usb_reset_and_reboot"])
            self.assertTrue(mdoc["post_reboot_verified"])
            self.assertEqual(mdoc["recommended_cooldown_s"], 2520)
            self.assertGreater(mdoc["healed_at_epoch"], nf1_ts + 1.0)
            self.assertAlmostEqual(mdoc["target_no_fastboot_mtime"], nf1_ts, delta=0.5)

            # Verify .device-wave.lock updated to 42m cooldown (no NEEDS_PHYSICAL_REPLUG)
            lock_txt = (src_root / "work/.device-wave.lock").read_text(encoding="utf-8")
            self.assertIn("COOLDOWN_42M_AFTER_AUTONOMOUS_SELF_HEAL_ONCE", lock_txt)
            self.assertIn(f"ready_epoch={mdoc['ready_epoch']}", lock_txt)
            self.assertNotIn("NEEDS_PHYSICAL_REPLUG", lock_txt)

            # End-to-end linkage with lan-rescue.py:assess_usb_cooldown():
            #   a) At +300s short uptime -> wait (no blind retry!)
            cd_wait = self.lr_mod.assess_usb_cooldown(
                src_root,
                now_ts=mdoc["healed_at_epoch"] + 300.0,
                android_uptime_s=300.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            self.assertFalse(cd_wait["safe_for_fastboot_without_replug"])
            self.assertEqual(cd_wait["recommended_action"], "wait")
            self.assertEqual(cd_wait["physical_replug_evidence_source"], "autonomous_self_heal_once")

            #   b) After 42m quiet residence (uptime=2600s, now - nf1 >= 3600s, wired ADB) -> ready!
            cd_ready = self.lr_mod.assess_usb_cooldown(
                src_root,
                now_ts=max(nf1_ts + 3700.0, mdoc["healed_at_epoch"] + 2600.0),
                android_uptime_s=2600.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            self.assertTrue(cd_ready["safe_for_fastboot_without_replug"], cd_ready)
            self.assertEqual(cd_ready["recommended_action"], "ready")
            self.assertEqual(cd_ready["physical_replug_evidence_source"], "autonomous_self_heal_once")

            # Re-invoking self-heal on the SAME NO_FASTBOOT MUST be rejected immediately (rc=3)!
            dup_calls: list[list[str]] = []

            def fail_if_called(cmd: list[str], *, env=None, timeout=30.0):
                dup_calls.append(list(cmd))
                raise AssertionError(f"Duplicate self-heal must not execute commands: {cmd}")

            out_dup = src_root / "out-dup"
            rc_dup, sum_dup = self.sh_mod.run_self_heal(
                out_dir=out_dup,
                src=src_root,
                run_cmd_fn=fail_if_called,
                now_fn=lambda: wall_val[0] + 60.0,
            )
            self.assertEqual(rc_dup, 3, sum_dup)
            self.assertEqual(sum_dup["verdict"], "NEEDS_PHYSICAL_REPLUG")
            self.assertEqual(sum_dup["reject_reason"], "target_no_fastboot_already_self_healed")
            self.assertEqual(dup_calls, [])
            lock_after_dup = (src_root / "work/.device-wave.lock").read_text(encoding="utf-8")
            self.assertIn("PARKED_STOCK_ANDROID_NEEDS_PHYSICAL_REPLUG_AFTER_SELF_HEAL_EXHAUSTED", lock_after_dup)

    def test_count_ge_2_hard_locks_needs_physical_replug_rc3(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-sh-two-") as td:
            src_root = Path(td)
            (src_root / "logs").mkdir(parents=True, exist_ok=True)
            (src_root / "work").mkdir(parents=True, exist_ok=True)
            t0 = 1800500000.0

            for idx, offset in ((1, 7200.0), (2, 1800.0)):
                p = src_root / f"logs/usb-attach-0{idx}-nf.json"
                p.write_text(json.dumps(_high_uptime_nf_doc()), encoding="utf-8")
                os.utime(p, (t0 - offset, t0 - offset))

            calls: list[list[str]] = []

            def fail_if_called(cmd: list[str], *, env=None, timeout=30.0):
                calls.append(list(cmd))
                raise AssertionError(f"count>=2 must never invoke commands: {cmd}")

            out_dir = src_root / "out-two"
            rc, summary = self.sh_mod.run_self_heal(
                out_dir=out_dir,
                src=src_root,
                run_cmd_fn=fail_if_called,
                now_fn=lambda: t0,
            )
            self.assertEqual(rc, 3, summary)
            self.assertEqual(summary["verdict"], "NEEDS_PHYSICAL_REPLUG")
            self.assertEqual(summary["consecutive_no_fastboot_count"], 2)
            self.assertEqual(calls, [])

            sdoc = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(sdoc["verdict"], "NEEDS_PHYSICAL_REPLUG")
            self.assertEqual(sdoc["exit_code"], 3)

            lock_txt = (src_root / "work/.device-wave.lock").read_text(encoding="utf-8")
            self.assertIn("PARKED_STOCK_ANDROID_NEEDS_PHYSICAL_REPLUG_AFTER_SELF_HEAL_EXHAUSTED", lock_txt)
            self.assertFalse((src_root / "work/.zizhan-self-heal-once.json").exists())

            # Confirm lan-rescue.py also hard-blocks even if an attacker/bug drops a fake marker
            (src_root / "work/.zizhan-self-heal-once.json").write_text(
                json.dumps(
                    {
                        "schema": "zizhan-self-heal-once-v1",
                        "healed_at_epoch": t0 + 100.0,
                        "target_no_fastboot_mtime": t0 - 1800.0,
                        "forced_usb_reset_and_reboot": True,
                        "post_reboot_verified": True,
                    }
                ),
                encoding="utf-8",
            )
            cd = self.lr_mod.assess_usb_cooldown(
                src_root,
                now_ts=t0 + 5000.0,
                android_uptime_s=3000.0,
                wired_adb_present=True,
                ioaccessory_probe=_make_dual_ioacc(808, 1226, ["Port-USB-C@5", "Port-USB-C@6"]),
            )
            self.assertFalse(cd["safe_for_fastboot_without_replug"])
            self.assertTrue(cd["physical_replug_required"])
            self.assertEqual(cd["recommended_action"], "physical_replug_required")

    def test_abl_return_timeout_fails_cleanly_without_writing_marker(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-sh-to-") as td:
            src_root = Path(td)
            (src_root / "logs").mkdir(parents=True, exist_ok=True)
            (src_root / "work").mkdir(parents=True, exist_ok=True)
            t0 = 1800600000.0
            p_nf = src_root / "logs/usb-attach-01-nf.json"
            p_nf.write_text(json.dumps(_high_uptime_nf_doc()), encoding="utf-8")
            os.utime(p_nf, (t0 - 100.0, t0 - 100.0))

            clock_val = [0.0]

            def fake_sleep(sec: float) -> None:
                clock_val[0] += float(sec)

            def fake_run(cmd: list[str], *, env=None, timeout=30.0):
                self.assertIn("lan-rescue.py", " ".join(cmd))
                self.assertEqual(cmd[-1], "status")
                return SimpleNamespace(returncode=1, stdout="", stderr="offline")

            out_dir = src_root / "out-to"
            rc, summary = self.sh_mod.run_self_heal(
                out_dir=out_dir,
                src=src_root,
                wait_abl_return_timeout_s=60.0,
                abl_poll_interval_s=20.0,
                run_cmd_fn=fake_run,
                sleep_fn=fake_sleep,
                clock_fn=lambda: clock_val[0],
                now_fn=lambda: t0 + clock_val[0],
            )
            self.assertEqual(rc, 1)
            self.assertEqual(summary["verdict"], "FAIL_ABL_RETURN_TIMEOUT")
            self.assertEqual(summary["abl_return_wait"]["attempts"], 4)
            self.assertFalse((src_root / "work/.zizhan-self-heal-once.json").exists())

    def test_skip_typec_cc_and_wired_adb_absent_blocks_marker(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-sh-skip-") as td:
            src_root = Path(td)
            (src_root / "logs").mkdir(parents=True, exist_ok=True)
            (src_root / "work").mkdir(parents=True, exist_ok=True)
            nf_ts = 1800700000.0
            p_nf = src_root / "logs/usb-attach-01-nf.json"
            p_nf.write_text(json.dumps(_high_uptime_nf_doc()), encoding="utf-8")
            os.utime(p_nf, (nf_ts, nf_ts))

            seen_cmds: list[list[str]] = []

            def fake_run(cmd: list[str], *, env=None, timeout=30.0):
                seen_cmds.append(list(cmd))
                joined = " ".join(cmd)
                if "lan-rescue.py" in joined and cmd[-1] == "status":
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "device": "zizhan", "uptime_s": 50}),
                        stderr="",
                    )
                if "lan-rescue.py" in joined and "recover-usb" in cmd:
                    return SimpleNamespace(returncode=0, stdout='{"ok":true}\n', stderr="")
                if "wait-android.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="WAIT_ANDROID: PASS\n", stderr="")
                if cmd == ["adb", "devices"]:
                    # Only wireless ADB, NO wired USB ADB!
                    return SimpleNamespace(
                        returncode=0,
                        stdout="List of devices attached\n192.0.2.55:5555\tdevice\n",
                        stderr="",
                    )
                raise AssertionError(f"Unexpected cmd: {cmd}")

            out_dir = src_root / "out-skip"
            rc, summary = self.sh_mod.run_self_heal(
                out_dir=out_dir,
                skip_typec_cc=True,
                src=src_root,
                run_cmd_fn=fake_run,
                now_fn=lambda: nf_ts + 1200.0,
            )
            self.assertEqual(rc, 1)
            self.assertEqual(summary["verdict"], "FAIL_WIRED_ADB_ABSENT_POST_REBOOT")
            self.assertTrue(summary["typec_cc_probe"]["skipped"])
            self.assertFalse(any("run-wave-typec-cc-probe.py" in " ".join(c) for c in seen_cmds))
            self.assertFalse((src_root / "work/.zizhan-self-heal-once.json").exists())


if __name__ == "__main__":
    unittest.main()
