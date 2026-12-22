#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host offline unit tests for tools/zizhan/mac/run-zero-cooldown-queue.py.

100% offline and empty-ZIZHAN_SRC compatible (zero phone, USB, or LAN access).
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout

REPO_ROOT = Path(__file__).resolve().parents[3]
QUEUE_SCRIPT = REPO_ROOT / "tools/zizhan/mac/run-zero-cooldown-queue.py"


def _load_queue_module():
    spec = importlib.util.spec_from_file_location("zizhan_test_zero_cooldown_queue", QUEUE_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_synthetic_boot_image(
    path: Path,
    *,
    cmdline_args: str,
    chosen_args: str = "",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = (
        b"ANDROID!"
        + b"\x00" * 64
        + f'args = "{cmdline_args}"\n'.encode("utf-8")
        + b"\x00" * 64
    )
    path.write_bytes(blob)
    if chosen_args:
        (path.parent / "chosen-bootargs.txt").write_text(chosen_args + "\n", encoding="utf-8")
    return path


def _populate_all_silent_images(src_root: Path) -> None:
    specs = [
        ("out/unattended-v71-tier1-silent/pong-xnu-initial.img", 420, ""),
        ("out/unattended-v71-soak60-silent/pong-xnu-initial.img", 3600, ""),
        ("out/unattended-v71-outer-o2-silent/pong-xnu-initial.img", 420, "zizhan_outer_native=2"),
        ("out/unattended-v71-vrr60-silent/pong-xnu-initial.img", 3600, "pong_vrr=1"),
        ("out/unattended-v71-standby120-silent/pong-xnu-initial.img", 7800, "zizhan_sleep_wake_s=900"),
        ("out/unattended-v71-cam-silent/pong-xnu-initial.img", 420, "zizhan_cam_ife0=1"),
    ]
    for rel, autoreset_s, extra in specs:
        cmdline = f"cpus=8 keepsyms=1 pong_autoreset={autoreset_s} zizhan_debugd=1"
        chosen = "zizhan_pulse_dry=1 zizhan_haptics_dry=1" + (f" {extra}" if extra else "")
        _write_synthetic_boot_image(src_root / rel, cmdline_args=cmdline, chosen_args=chosen)


def _fake_completed(rc: int = 0, stdout: str = "", stderr: str = ""):
    return types.SimpleNamespace(returncode=rc, stdout=stdout, stderr=stderr)


class ZeroCooldownQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_queue_module()

    def test_profile_expansion_and_command_invariants(self) -> None:
        cal = self.mod.expand_steps("calibrated-reruns")
        batch_c = self.mod.expand_steps("batch-c-extended")
        gate12 = self.mod.expand_steps("gate12-v104")
        all_steps = self.mod.expand_steps("all")

        self.assertEqual(
            [s.step_id for s in cal],
            [
                "uat29-photos-edit",
                "uat32-cc30",
                "uat40-42-audio30-safari12",
                "uat46-48-54-55-57-deep-net10",
                "uat26-27-cam-orient4-avmux3m",
            ],
        )
        self.assertEqual(cal[-1].image_rel, "out/unattended-v71-soak60-silent/pong-xnu-initial.img")

        self.assertEqual(
            [s.step_id for s in batch_c],
            [
                "uat33-34-35-38-ipad-multitask-fold25",
                "uat30-41-50-52-vpu-mic-bt-thermal",
                "uat59-core5-perf-bench",
                "uat56-ipa-batch-sideload",
                "uat37-outer-o2",
                "uat36-vrr60",
                "uat51-standby120",
            ],
        )
        by_id = {s.step_id: s for s in all_steps}
        self.assertEqual(len(all_steps), 15)
        self.assertEqual([s.step_id for s in gate12], [
            "gate12-wave1-obs15-16",
            "gate12-wave2-delivery-tier1",
            "gate12-wave3-delivery-cam",
        ])
        self.assertEqual(by_id["uat30-41-50-52-vpu-mic-bt-thermal"].image_rel, "out/unattended-v71-soak60-silent/pong-xnu-initial.img")
        self.assertEqual(by_id["uat56-ipa-batch-sideload"].image_rel, "out/unattended-v71-soak60-silent/pong-xnu-initial.img")
        self.assertEqual(by_id["uat37-outer-o2"].image_rel, "out/unattended-v71-outer-o2-silent/pong-xnu-initial.img")
        self.assertIn("--allow-outer-o2", by_id["uat37-outer-o2"].extra_args)
        self.assertEqual(by_id["uat36-vrr60"].extra_args, ("--mode", "vrr60"))
        self.assertEqual(batch_c[-1].step_id, "uat51-standby120")
        self.assertEqual(by_id["uat51-standby120"].extra_args, ("--mode", "standby120"))
        self.assertEqual(dict(by_id["uat51-standby120"].extra_env)["ZIZHAN_MAX_UNATTENDED_AUTORESET"], "8100")
        self.assertEqual(by_id["uat51-standby120"].max_autoreset_s, 8100)
        self.assertIn("--require-cam-ife0-lock", by_id["gate12-wave3-delivery-cam"].extra_args)
        self.assertEqual(by_id["gate12-wave3-delivery-cam"].image_rel, "out/unattended-v71-cam-silent/pong-xnu-initial.img")

        # --only & --skip filtering and unknown step rejection
        filtered = self.mod.expand_steps("all", only=["uat29-photos-edit,uat51-standby120"], skip=["uat29-photos-edit"])
        self.assertEqual([s.step_id for s in filtered], ["uat51-standby120"])
        with self.assertRaises(ValueError):
            self.mod.expand_steps("all", only=["nonexistent-step"])

        # Every command injects --boot-via esp-boot --return-via reboot-android & ZIZHAN_BOOT_NO_RETRY=1
        with tempfile.TemporaryDirectory(prefix="zizhan-queue-cmd-") as td:
            src = Path(td)
            out_root = src / "work/q"
            for step in all_steps:
                cmd, env, _ = self.mod.build_step_command(
                    step,
                    src_root=src,
                    out_root=out_root,
                    image_path=src / step.image_rel,
                    ipa_dir=src / "work/ipa" if step.uses_ipa_dir else None,
                    dry_run=True,
                )
                self.assertIn("--boot-via", cmd)
                self.assertEqual(cmd[cmd.index("--boot-via") + 1], "esp-boot")
                self.assertIn("--return-via", cmd)
                self.assertEqual(cmd[cmd.index("--return-via") + 1], "reboot-android")
                self.assertEqual(env["ZIZHAN_BOOT_NO_RETRY"], "1")
                self.assertTrue((REPO_ROOT / "tools/zizhan/mac" / step.script).is_file())

    def test_uat56_ipa_dir_resolution_priority(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-queue-ipa-") as td:
            src = Path(td)
            fb = src / "work/v70-userland-prebuild/batch21-candidates"
            pri = src / "work/ipa-compat-1210/batch21-26-new30"
            # Empty/absent primary falls back to batch21-candidates
            self.assertEqual(self.mod.resolve_uat56_ipa_dir(src), fb)
            pri.mkdir(parents=True)
            self.assertEqual(self.mod.resolve_uat56_ipa_dir(src), fb)
            # Populated primary wins
            (pri / "sample.ipa").write_bytes(b"PK\x03\x04")
            self.assertEqual(self.mod.resolve_uat56_ipa_dir(src), pri)
            # Explicit override always wins
            explicit = src / "custom-ipas"
            self.assertEqual(self.mod.resolve_uat56_ipa_dir(src, explicit), explicit)

    def test_attended_image_and_audible_bootargs_hard_blocked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-queue-att-") as td:
            src = Path(td)
            att_img = _write_synthetic_boot_image(
                src / "out/delivery-20261222-v71-v104-attended/pong-xnu-initial.img",
                cmdline_args="cpus=8 keepsyms=1 pong_autoreset=420 zizhan_debugd=1",
                chosen_args="zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            )
            ok, why, _ = self.mod.verify_step_silent_image(att_img)
            self.assertFalse(ok)
            self.assertIn("REFUSED_ATTENDED_IMAGE", why)

            audible_img = _write_synthetic_boot_image(
                src / "out/unattended-bad/pong-xnu-initial.img",
                cmdline_args="cpus=8 keepsyms=1 pong_autoreset=420 zizhan_debugd=1",
                chosen_args="zizhan_audio_attended=1 zizhan_pulse_dry=0 zizhan_haptics_dry=1",
            )
            ok2, why2, _ = self.mod.verify_step_silent_image(audible_img)
            self.assertFalse(ok2)
            self.assertIn("REFUSED_ATTENDED_IMAGE", why2)

            # Dry-run CLI refuses attended image BEFORE invoking child script
            invoked: list[list[str]] = []
            old_src = os.environ.get("ZIZHAN_SRC")
            os.environ["ZIZHAN_SRC"] = str(src)
            try:
                buf_out, buf_err = io.StringIO(), io.StringIO()
                with redirect_stdout(buf_out), redirect_stderr(buf_err):
                    rc = self.mod.run_queue_main(
                        [
                            "--profile",
                            "calibrated-reruns",
                            "--only",
                            "uat29-photos-edit",
                            "--image-override",
                            f"uat29-photos-edit={att_img}",
                            "--dry-run",
                        ],
                        run_cmd_fn=lambda cmd, **kw: invoked.append(cmd) or _fake_completed(0),
                    )
                self.assertEqual(rc, 2)
                self.assertEqual(invoked, [])
                rep = json.loads(buf_out.getvalue())
                self.assertFalse(rep["ok"])
                self.assertEqual(rep["steps"][0]["status"], "DRY_RUN_REFUSED")
            finally:
                if old_src is None:
                    os.environ.pop("ZIZHAN_SRC", None)
                else:
                    os.environ["ZIZHAN_SRC"] = old_src

    def test_pre_gate_low_battery_and_overtemp_bounded_cooldown(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-queue-pre-") as td:
            src = Path(td)
            _populate_all_silent_images(src)
            out_root = src / "work/q-out"
            lock_file = src / "work/.device-wave.lock"

            old_src = os.environ.get("ZIZHAN_SRC")
            os.environ["ZIZHAN_SRC"] = str(src)
            try:
                # Case 1: batt_pct=28 < 35 -> immediate hard block before wave script runs
                child_calls: list[list[str]] = []

                def low_batt_runner(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                    if "lan-rescue.py" in cmd[1]:
                        return _fake_completed(
                            0,
                            json.dumps({
                                "host": "127.0.0.1",
                                "status": {"ok": True, "os": "android", "device": "zizhan", "batt_pct": 28, "batt_temp_dc": 290},
                            }),
                        )
                    child_calls.append(cmd)
                    return _fake_completed(0)

                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc = self.mod.run_queue_main(
                        ["--profile", "calibrated-reruns", "--only", "uat29-photos-edit", "--out-root", str(out_root)],
                        run_cmd_fn=low_batt_runner,
                        sleep_fn=lambda _s: None,
                    )
                self.assertEqual(rc, 1)
                self.assertEqual(child_calls, [])
                self.assertTrue(lock_file.is_file())
                self.assertIn("BLOCKED_ZERO_COOLDOWN_PRE_GATE", lock_file.read_text(encoding="utf-8"))
                qsum = json.loads((out_root / "queue-summary.json").read_text(encoding="utf-8"))
                self.assertTrue(qsum["halted"])
                self.assertIn("LOW_BATTERY", qsum["halt_reason"])

                # Clear lock for Case 2: persistent over-temperature > 36.0 C -> bounded cooldown -> THERMAL_TIMEOUT
                lock_file.unlink()
                fake_clock = [0.0]

                def advance_sleep(dt: float) -> None:
                    fake_clock[0] += dt

                def hot_runner(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                    if "lan-rescue.py" in cmd[1]:
                        return _fake_completed(
                            0,
                            json.dumps({
                                "host": "127.0.0.1",
                                "status": {"ok": True, "os": "android", "device": "zizhan", "batt_pct": 80, "batt_temp_dc": 385},
                            }),
                        )
                    child_calls.append(cmd)
                    return _fake_completed(0)

                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc2 = self.mod.run_queue_main(
                        [
                            "--profile", "calibrated-reruns",
                            "--only", "uat29-photos-edit",
                            "--out-root", str(out_root),
                            "--cooldown-wait-max-s", "60",
                            "--cooldown-poll-s", "20",
                        ],
                        run_cmd_fn=hot_runner,
                        sleep_fn=advance_sleep,
                        clock_fn=lambda: fake_clock[0],
                    )
                self.assertEqual(rc2, 1)
                self.assertEqual(child_calls, [])
                self.assertGreaterEqual(fake_clock[0], 60.0)
                qsum2 = json.loads((out_root / "queue-summary.json").read_text(encoding="utf-8"))
                self.assertIn("THERMAL_TIMEOUT", qsum2["halt_reason"])
            finally:
                if old_src is None:
                    os.environ.pop("ZIZHAN_SRC", None)
                else:
                    os.environ["ZIZHAN_SRC"] = old_src

    def test_circuit_breaker_on_return_android_false_and_redline_hits(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-queue-cb-") as td:
            src = Path(td)
            _populate_all_silent_images(src)
            out_root = src / "work/q-cb"
            lock_file = src / "work/.device-wave.lock"

            old_src = os.environ.get("ZIZHAN_SRC")
            os.environ["ZIZHAN_SRC"] = str(src)
            try:
                # Case A: step 1 writes return_android_ok=False -> step 2 MUST NOT execute!
                waves_run: list[str] = []

                def runner_ret_false(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                    if "lan-rescue.py" in cmd[1]:
                        return _fake_completed(
                            0,
                            json.dumps({
                                "host": "127.0.0.1",
                                "status": {"ok": True, "os": "android", "device": "zizhan", "batt_pct": 95, "batt_temp_dc": 280},
                            }),
                        )
                    script_name = Path(cmd[1]).name
                    waves_run.append(script_name)
                    out_dir = Path(cmd[cmd.index("--out") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "summary.json").write_text(
                        json.dumps({"status": "FAIL", "return_android_ok": False, "klog_doctor": {"redlines": {}}}),
                        encoding="utf-8",
                    )
                    return _fake_completed(1)

                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc = self.mod.run_queue_main(
                        [
                            "--profile", "calibrated-reruns",
                            "--only", "uat29-photos-edit,uat32-cc30",
                            "--out-root", str(out_root),
                            "--inter-step-settle-s", "0",
                        ],
                        run_cmd_fn=runner_ret_false,
                        sleep_fn=lambda _s: None,
                    )
                self.assertEqual(rc, 1)
                self.assertEqual(waves_run, ["run-wave-photos-edit.py"])  # zero blind retry, step 2 never ran!
                self.assertTrue(lock_file.is_file())
                self.assertIn("BLOCKED_ZERO_COOLDOWN_CIRCUIT_BREAK", lock_file.read_text(encoding="utf-8"))
                qsum = json.loads((out_root / "queue-summary.json").read_text(encoding="utf-8"))
                self.assertIn("return_android_ok_false", qsum["halt_reason"])

                # Case B: step 1 returns cleanly to Android, but doctor.json has redline_hits > 0 -> immediate halt!
                lock_file.unlink()
                waves_run.clear()

                def runner_redline(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                    if "lan-rescue.py" in cmd[1]:
                        return _fake_completed(
                            0,
                            json.dumps({
                                "host": "127.0.0.1",
                                "status": {"ok": True, "os": "android", "device": "zizhan", "batt_pct": 95, "batt_temp_dc": 280},
                            }),
                        )
                    script_name = Path(cmd[1]).name
                    waves_run.append(script_name)
                    out_dir = Path(cmd[cmd.index("--out") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "summary.json").write_text(
                        json.dumps({"status": "FAIL", "android_return": {"return_android_ok": True}}),
                        encoding="utf-8",
                    )
                    (out_dir / "doctor.json").write_text(
                        json.dumps({"redlines": {"categories": {"smmu_fault": {"count": 2}}}}),
                        encoding="utf-8",
                    )
                    return _fake_completed(1)

                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc2 = self.mod.run_queue_main(
                        [
                            "--profile", "calibrated-reruns",
                            "--only", "uat29-photos-edit,uat32-cc30",
                            "--out-root", str(out_root),
                            "--inter-step-settle-s", "0",
                        ],
                        run_cmd_fn=runner_redline,
                        sleep_fn=lambda _s: None,
                    )
                self.assertEqual(rc2, 1)
                self.assertEqual(waves_run, ["run-wave-photos-edit.py"])
                qsum2 = json.loads((out_root / "queue-summary.json").read_text(encoding="utf-8"))
                self.assertIn("kernel_redline_hits=2", qsum2["halt_reason"])

                # Case C: existing lock blocks launch; after clearing lock, clean green run releases lock!
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc_lock = self.mod.run_queue_main(
                        ["--profile", "calibrated-reruns", "--only", "uat29-photos-edit", "--out-root", str(out_root)],
                        run_cmd_fn=runner_redline,
                    )
                self.assertEqual(rc_lock, 2)

                lock_file.unlink()
                waves_run.clear()
                out_root_ok = src / "work/q-ok"

                def runner_pass(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                    if "lan-rescue.py" in cmd[1]:
                        return _fake_completed(
                            0,
                            json.dumps({
                                "host": "127.0.0.1",
                                "status": {"ok": True, "os": "android", "device": "zizhan", "batt_pct": 90, "batt_temp_dc": 285},
                            }),
                        )
                    waves_run.append(Path(cmd[1]).name)
                    out_dir = Path(cmd[cmd.index("--out") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "summary.json").write_text(
                        json.dumps({"status": "PASS", "return_android_ok": True, "klog_doctor": {"redlines": {}}}),
                        encoding="utf-8",
                    )
                    return _fake_completed(0)

                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc_ok = self.mod.run_queue_main(
                        [
                            "--profile", "calibrated-reruns",
                            "--only", "uat29-photos-edit,uat32-cc30",
                            "--out-root", str(out_root_ok),
                            "--inter-step-settle-s", "0",
                        ],
                        run_cmd_fn=runner_pass,
                        sleep_fn=lambda _s: None,
                    )
                self.assertEqual(rc_ok, 0)
                self.assertEqual(waves_run, ["run-wave-photos-edit.py", "run-wave-cc30-stress.py"])
                self.assertFalse(lock_file.exists())

                # Case D: USB ADB boot_completed=1 returns first (return_android_ok=True), while Android Wi-Fi :8090
                # comes online 2 polls later (~6-14s lag observed live) -> bounded post-return poll absorbs race!
                waves_run.clear()
                out_root_lag = src / "work/q-lan-lag"
                lan_calls = {"post_step1": 0}
                step1_done = {"flag": False}

                def runner_lan_lag(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                    if "lan-rescue.py" in cmd[1]:
                        if step1_done["flag"] and len(waves_run) == 1 and lan_calls["post_step1"] < 2:
                            lan_calls["post_step1"] += 1
                            return _fake_completed(1, "", "LAN_RESCUE: phone Android rescue daemon not reachable on LAN")
                        if step1_done["flag"] and len(waves_run) == 1:
                            lan_calls["post_step1"] += 1
                        return _fake_completed(
                            0,
                            json.dumps({
                                "host": "127.0.0.1",
                                "status": {"ok": True, "os": "android", "device": "zizhan", "batt_pct": 98, "batt_temp_dc": 310},
                            }),
                        )
                    waves_run.append(Path(cmd[1]).name)
                    step1_done["flag"] = True
                    out_dir = Path(cmd[cmd.index("--out") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "summary.json").write_text(
                        json.dumps({"status": "PASS", "return_android_ok": True, "klog_doctor": {"redlines": {}}}),
                        encoding="utf-8",
                    )
                    return _fake_completed(0)

                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc_lag = self.mod.run_queue_main(
                        [
                            "--profile", "calibrated-reruns",
                            "--only", "uat29-photos-edit,uat32-cc30",
                            "--out-root", str(out_root_lag),
                            "--inter-step-settle-s", "0",
                            "--post-return-lan-wait-s", "15",
                            "--post-return-lan-poll-s", "3",
                        ],
                        run_cmd_fn=runner_lan_lag,
                        sleep_fn=lambda _s: None,
                    )
                self.assertEqual(rc_lag, 0)
                self.assertEqual(waves_run, ["run-wave-photos-edit.py", "run-wave-cc30-stress.py"])
                # 3 post-step1 polls (2 transient fails + 1 ok) + 1 pre-step2 thermal/battery gate check = 4
                self.assertEqual(lan_calls["post_step1"], 4)
                qsum_lag = json.loads((out_root_lag / "queue-summary.json").read_text(encoding="utf-8"))
                self.assertEqual(qsum_lag["steps"][0]["post_android_status"]["poll_attempts"], 3)
                self.assertFalse(lock_file.exists())
            finally:
                if old_src is None:
                    os.environ.pop("ZIZHAN_SRC", None)
                else:
                    os.environ["ZIZHAN_SRC"] = old_src

    def test_empty_zizhan_src_and_all15_dry_run_offline(self) -> None:
        """Works under a completely empty ZIZHAN_SRC (simulated cloud Ubuntu CI)."""
        with tempfile.TemporaryDirectory(prefix="zizhan-queue-empty-") as td:
            empty_src = Path(td)
            # Subprocess --dry-run on empty ZIZHAN_SRC cleanly reports missing images with exit 2 (no crash)
            res = subprocess.run(
                [sys.executable, str(QUEUE_SCRIPT), "--profile", "all", "--dry-run"],
                env=dict(os.environ, ZIZHAN_SRC=str(empty_src)),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 2, res.stderr)
            doc = json.loads(res.stdout)
            self.assertEqual(doc["total"], 15)
            self.assertFalse(doc["ok"])
            self.assertFalse((empty_src / "work/.device-wave.lock").exists())

            # Now populate synthetic silent images in temp ZIZHAN_SRC -> 15/15 DRY_RUN_OK with mocked child calls
            _populate_all_silent_images(empty_src)
            seen_cmds: list[list[str]] = []
            old_src = os.environ.get("ZIZHAN_SRC")
            os.environ["ZIZHAN_SRC"] = str(empty_src)
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = self.mod.run_queue_main(
                        ["--profile", "all", "--dry-run"],
                        run_cmd_fn=lambda cmd, **kw: seen_cmds.append(cmd) or _fake_completed(0, "DRY_RUN OK"),
                    )
                self.assertEqual(rc, 0)
                rep = json.loads(buf.getvalue())
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["total"], 15)
                self.assertEqual(rep["passed"], 15)
                self.assertEqual(len(seen_cmds), 15)
                self.assertFalse((empty_src / "work/.device-wave.lock").exists())
            finally:
                if old_src is None:
                    os.environ.pop("ZIZHAN_SRC", None)
                else:
                    os.environ["ZIZHAN_SRC"] = old_src


if __name__ == "__main__":
    unittest.main()
