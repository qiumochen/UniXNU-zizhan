#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host offline unit tests for UAT-12 Type-C CC refresh script and host runner."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[3]
PHONE_SCRIPT = ROOT / "tools/zizhan/phone/typec-cc-refresh.sh"
HOST_SCRIPT = ROOT / "tools/zizhan/mac/run-wave-typec-cc-probe.py"


def _load_host_mod():
    spec = importlib.util.spec_from_file_location("zizhan_test_wave_typec_cc_probe", HOST_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _make_fake_sysfs(base: Path, *, port_type: str = "[dual] source sink", udc: str = "a600000.dwc3") -> dict[str, Path]:
    port_dir = base / "sys_class_typec_port0"
    psy_dir = base / "sys_class_power_supply_usb"
    gadget_dir = base / "config_usb_gadget_g1"
    udc_dir = base / "sys_class_udc_dwc3"
    for d in (port_dir, psy_dir, gadget_dir, udc_dir):
        d.mkdir(parents=True, exist_ok=True)

    (port_dir / "port_type").write_text(port_type + "\n", encoding="utf-8")
    (port_dir / "data_role").write_text("[device] host\n", encoding="utf-8")
    (port_dir / "power_role").write_text("[sink] source\n", encoding="utf-8")
    (port_dir / "vconn_source").write_text("no\n", encoding="utf-8")

    (psy_dir / "typec_mode").write_text("Sink attached\n", encoding="utf-8")
    (psy_dir / "typec_cc_orientation").write_text("1\n", encoding="utf-8")
    (psy_dir / "online").write_text("1\n", encoding="utf-8")

    udc_file = gadget_dir / "UDC"
    udc_file.write_text(udc + "\n", encoding="utf-8")
    udc_state = udc_dir / "state"
    udc_state.write_text("configured\n", encoding="utf-8")

    return {
        "port_dir": port_dir,
        "psy_dir": psy_dir,
        "udc_file": udc_file,
        "udc_state": udc_state,
    }


def _env_for_sysfs(paths: dict[str, Path], *, uid: str = "0", sleep_s: str = "0", extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "ZIZHAN_TYPEC_PORT_DIR": str(paths["port_dir"]),
            "ZIZHAN_USB_PSY_DIR": str(paths["psy_dir"]),
            "ZIZHAN_GADGET_UDC_FILE": str(paths["udc_file"]),
            "ZIZHAN_UDC_STATE_FILE": str(paths["udc_state"]),
            "ZIZHAN_UDC_NAME": "a600000.dwc3",
            "ZIZHAN_EFFECTIVE_UID": uid,
            "ZIZHAN_SLEEP_S": sleep_s,
        }
    )
    if extra:
        env.update(extra)
    return env


class TestPhoneTypecCcRefreshScript(unittest.TestCase):
    def test_sh_syntax_and_executable(self) -> None:
        self.assertTrue(PHONE_SCRIPT.is_file())
        self.assertTrue(bool(PHONE_SCRIPT.stat().st_mode & stat.S_IXUSR), "typec-cc-refresh.sh must be chmod +x")
        res = subprocess.run(["sh", "-n", str(PHONE_SCRIPT)], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_check_only_outputs_structured_snapshot_and_handles_missing_nodes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_fake_sysfs(Path(td))
            env = _env_for_sysfs(paths, uid="2000")
            res = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--check-only"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            kv = _parse_kv(res.stdout)
            self.assertEqual(kv["port_type"], "[dual] source sink")
            self.assertEqual(kv["data_role"], "[device] host")
            self.assertEqual(kv["power_role"], "[sink] source")
            self.assertEqual(kv["vconn_source"], "no")
            self.assertEqual(kv["udc_binding"], "a600000.dwc3")
            self.assertEqual(kv["udc_state"], "configured")
            self.assertEqual(kv["typec_mode"], "Sink attached")
            self.assertEqual(kv["typec_cc_orientation"], "1")
            self.assertEqual(kv["usb_online"], "1")

            # Missing optional nodes must report unavailable without failing.
            (paths["port_dir"] / "vconn_source").unlink()
            (paths["psy_dir"] / "typec_mode").unlink()
            res2 = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--check-only"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            kv2 = _parse_kv(res2.stdout)
            self.assertEqual(kv2["vconn_source"], "unavailable")
            self.assertEqual(kv2["typec_mode"], "unavailable")

            # Missing port_dir must exit 3.
            env_missing = dict(env, ZIZHAN_TYPEC_PORT_DIR=str(Path(td) / "nonexistent_port0"))
            res3 = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--check-only"],
                env=env_missing,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res3.returncode, 3)

    def test_dry_run_non_root_and_no_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_fake_sysfs(Path(td))
            env = _env_for_sysfs(paths, uid="2000")
            res = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--dry-run"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("DRY_RUN:", res.stdout)
            self.assertEqual((paths["port_dir"] / "port_type").read_text(encoding="utf-8").strip(), "[dual] source sink")
            self.assertEqual(paths["udc_file"].read_text(encoding="utf-8").strip(), "a600000.dwc3")

    def test_non_root_soft_cc_toggle_rejected_exit_4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_fake_sysfs(Path(td))
            env = _env_for_sysfs(paths, uid="2000")
            res = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--soft-cc-toggle"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 4, res.stderr)
            self.assertEqual((paths["port_dir"] / "port_type").read_text(encoding="utf-8").strip(), "[dual] source sink")
            self.assertEqual(paths["udc_file"].read_text(encoding="utf-8").strip(), "a600000.dwc3")

    def test_unsafe_paths_and_dev_symlinks_rejected_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            paths = _make_fake_sysfs(base)
            bad_cases = [
                {"ZIZHAN_GADGET_UDC_FILE": "/dev/block/boot_b"},
                {"ZIZHAN_TYPEC_PORT_DIR": "/dev/null"},
                {"ZIZHAN_GADGET_UDC_FILE": str(base / "foo/by-name/boot_a")},
                {"ZIZHAN_USB_PSY_DIR": str(base / "../escape")},
            ]
            for extra in bad_cases:
                env = _env_for_sysfs(paths, uid="0", extra=extra)
                res = subprocess.run(
                    ["sh", str(PHONE_SCRIPT), "--soft-cc-toggle"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(res.returncode, 2, f"expected exit 2 for {extra}, got {res.returncode}: {res.stderr}")

            # Benign sysfs-style relative symlink (not pointing to /dev or block) must be allowed.
            real_port_dir = base / "devices_platform" / "port0"
            real_port_dir.mkdir(parents=True, exist_ok=True)
            (real_port_dir / "port_type").write_text("[dual] source sink\n", encoding="utf-8")
            sysfs_link_dir = base / "sys_class_links"
            sysfs_link_dir.mkdir(parents=True, exist_ok=True)
            benign_link = sysfs_link_dir / "port0"
            os.symlink("../devices_platform/port0", benign_link)
            env_benign = _env_for_sysfs(paths, uid="2000", extra={"ZIZHAN_TYPEC_PORT_DIR": str(benign_link)})
            res_benign = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--check-only"],
                env=env_benign,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_benign.returncode, 0, res_benign.stderr)
            self.assertEqual(_parse_kv(res_benign.stdout)["port_type"], "[dual] source sink")

            # Symlink pointing to /dev/null must also be rejected with exit 2.
            evil_link = base / "evil_udc_link"
            os.symlink("/dev/null", evil_link)
            env_link = _env_for_sysfs(paths, uid="0", extra={"ZIZHAN_GADGET_UDC_FILE": str(evil_link)})
            res_link = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--soft-cc-toggle"],
                env=env_link,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_link.returncode, 2, res_link.stderr)

    def test_soft_cc_toggle_normal_dual_and_sink_and_power_role(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            paths = _make_fake_sysfs(base, port_type="[dual] source sink", udc="a600000.dwc3")
            # Record intermediate writes by using a small sleep wrapper that snapshots port_type & UDC.
            bin_dir = base / "bin"
            bin_dir.mkdir()
            trace_log = base / "sleep_trace.log"
            fake_sleep = bin_dir / "sleep"
            fake_sleep.write_text(
                "#!/usr/bin/env sh\n"
                f'pt="$(cat "{paths["port_dir"] / "port_type"}")"\n'
                f'udc="$(cat "{paths["udc_file"]}")"\n'
                f'printf "pt=%s udc=%s\\n" "$pt" "$udc" >> "{trace_log}"\n'
                "exit 0\n",
                encoding="utf-8",
            )
            fake_sleep.chmod(0o755)

            env = _env_for_sysfs(
                paths,
                uid="0",
                sleep_s="0",
                extra={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"},
            )
            res = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--soft-cc-toggle", "--try-power-role"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            kv = _parse_kv(res.stdout)
            self.assertEqual(kv["BEFORE_port_type"], "[dual] source sink")
            self.assertEqual(kv["BEFORE_udc_binding"], "a600000.dwc3")
            self.assertEqual(kv["port_type_toggle_rc"], "0")
            self.assertEqual(kv["power_role_toggle_rc"], "0")
            self.assertEqual(kv["AFTER_port_type"], "dual")
            self.assertEqual(kv["AFTER_udc_binding"], "a600000.dwc3")
            self.assertEqual(kv["TYPEC_REFRESH_RESULT"], "OK")
            traces = trace_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(traces, ["pt=sink udc=", "pt=dual udc="])

            # Test starting from [sink] + empty UDC -> restores to ZIZHAN_UDC_NAME and ends in dual.
            paths2 = _make_fake_sysfs(base / "case2", port_type="dual [sink] source", udc="")
            env2 = _env_for_sysfs(paths2, uid="0", sleep_s="0")
            res2 = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--soft-cc-toggle"],
                env=env2,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            kv2 = _parse_kv(res2.stdout)
            self.assertEqual(kv2["RESTORE_UDC"], "a600000.dwc3")
            self.assertEqual(kv2["AFTER_port_type"], "dual")
            self.assertEqual(kv2["AFTER_udc_binding"], "a600000.dwc3")
            self.assertEqual(kv2["TYPEC_REFRESH_RESULT"], "OK")

    def test_soft_cc_toggle_readonly_port_type_records_rc_and_still_restores_udc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_fake_sysfs(Path(td))
            pt_file = paths["port_dir"] / "port_type"
            pt_file.chmod(0o444)
            try:
                env = _env_for_sysfs(paths, uid="0", sleep_s="0")
                res = subprocess.run(
                    ["sh", str(PHONE_SCRIPT), "--soft-cc-toggle"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                kv = _parse_kv(res.stdout)
                self.assertNotEqual(kv["port_type_toggle_rc"], "0")
                self.assertEqual(kv["AFTER_udc_binding"], "a600000.dwc3")
                self.assertEqual(kv["TYPEC_REFRESH_RESULT"], "OK")
            finally:
                pt_file.chmod(0o644)

    def test_midway_failure_and_sigterm_trap_100pct_restores_udc_and_port_type(self) -> None:
        # Case A: mid-toggle command error after UDC unbind + port_type=sink
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            paths = _make_fake_sysfs(base, port_type="[dual] source sink", udc="a600000.dwc3")
            bin_dir = base / "bin"
            bin_dir.mkdir()
            observed = base / "observed.txt"
            fake_sleep = bin_dir / "sleep"
            fake_sleep.write_text(
                "#!/usr/bin/env sh\n"
                f'printf "pt=%s udc=%s\\n" "$(cat "{paths["port_dir"] / "port_type"}")" "$(cat "{paths["udc_file"]}")" > "{observed}"\n'
                "exit 9\n",
                encoding="utf-8",
            )
            fake_sleep.chmod(0o755)
            env = _env_for_sysfs(
                paths,
                uid="0",
                sleep_s="0",
                extra={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"},
            )
            res = subprocess.run(
                ["sh", str(PHONE_SCRIPT), "--soft-cc-toggle"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertEqual(observed.read_text(encoding="utf-8").strip(), "pt=sink udc=")
            self.assertIn("TYPEC_REFRESH_CLEANUP_RESTORED=1", res.stdout)
            self.assertEqual((paths["port_dir"] / "port_type").read_text(encoding="utf-8").strip(), "dual")
            self.assertEqual(paths["udc_file"].read_text(encoding="utf-8").strip(), "a600000.dwc3")

        # Case B: SIGTERM received mid-sleep -> trap restores port_type and UDC
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            paths = _make_fake_sysfs(base, port_type="[dual] source sink", udc="a600000.dwc3")
            ready_flag = base / "in_sleep.flag"
            bin_dir = base / "bin"
            bin_dir.mkdir()
            fake_sleep = bin_dir / "sleep"
            fake_sleep.write_text(
                "#!/usr/bin/env sh\n"
                f'touch "{ready_flag}"\n'
                "exec /bin/sleep 5\n",
                encoding="utf-8",
            )
            fake_sleep.chmod(0o755)
            env = _env_for_sysfs(
                paths,
                uid="0",
                sleep_s="5",
                extra={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"},
            )
            with subprocess.Popen(
                ["sh", str(PHONE_SCRIPT), "--soft-cc-toggle"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as proc:
                try:
                    deadline = time.monotonic() + 5.0
                    while not ready_flag.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(ready_flag.exists(), "script did not enter sleep window")
                    proc.send_signal(signal.SIGTERM)
                    out, err = proc.communicate(timeout=5)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate(timeout=3)
                self.assertNotEqual(proc.returncode, 0)
            self.assertIn("TYPEC_REFRESH_CLEANUP_RESTORED=1", out)
            self.assertEqual((paths["port_dir"] / "port_type").read_text(encoding="utf-8").strip(), "dual", err)
            self.assertEqual(paths["udc_file"].read_text(encoding="utf-8").strip(), "a600000.dwc3", out)


class TestHostWaveTypecCcProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_host_mod()

    def test_cli_dry_run_returns_zero_and_prints_ok(self) -> None:
        self.assertTrue(HOST_SCRIPT.is_file())
        self.assertTrue(bool(HOST_SCRIPT.stat().st_mode & stat.S_IXUSR), "run-wave-typec-cc-probe.py must be chmod +x")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "dry"
            res = subprocess.run(
                [sys.executable, str(HOST_SCRIPT), "--dry-run", "--out", str(out_dir)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("DRY_RUN OK", res.stdout)
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["mode"], "dry-run")

    def _make_fake_runner(
        self,
        *,
        uptime_s: int = 300,
        batt_temp_dc: int = 315,
        wired_before: bool = True,
        wired_after_attempt: int = 1,
        usb_attach_rc: int = 0,
        fastboot_rc: int = 0,
        wait_android_rc: int = 0,
        calls: list[dict] | None = None,
    ):
        state = {"adb_devices_calls": 0, "usb_attach_calls": 0, "fastboot_calls": 0, "wait_android_calls": 0}
        rec = calls if calls is not None else []

        def fake_run(cmd, *, env=None, timeout=30.0):
            cmd_list = [str(c) for c in cmd]
            rec.append({"cmd": cmd_list, "env": dict(env or {}), "timeout": timeout})
            joined = " ".join(cmd_list)

            if "lan-rescue.py" in joined and cmd_list[-1] == "status":
                payload = {
                    "host": "10.0.0.42",
                    "status": {
                        "ok": True,
                        "device": "zizhan",
                        "os": "android",
                        "uptime_s": uptime_s,
                        "batt_temp_dc": batt_temp_dc,
                    },
                }
                return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

            if "lan-rescue.py" in joined and cmd_list[-1] == "adb-tcp":
                return SimpleNamespace(returncode=0, stdout=json.dumps({"host": "10.0.0.42", "http": 200, "response": {"ok": True}}), stderr="")

            if cmd_list[0].endswith("adb") and cmd_list[1:] == ["devices"]:
                state["adb_devices_calls"] += 1
                n = state["adb_devices_calls"]
                if n == 1:
                    out = "List of devices attached\nMOCKSERIAL01\tdevice\n" if wired_before else "List of devices attached\n"
                else:
                    poll_idx = n - 1
                    if wired_after_attempt > 0 and poll_idx >= wired_after_attempt:
                        out = "List of devices attached\nMOCKSERIAL01\tdevice\n"
                    else:
                        out = "List of devices attached\n"
                return SimpleNamespace(returncode=0, stdout=out, stderr="")

            if cmd_list[0].endswith("adb") and "connect" in cmd_list:
                return SimpleNamespace(returncode=0, stdout="connected to 10.0.0.42:5555\n", stderr="")

            if cmd_list[0].endswith("adb") and "push" in cmd_list:
                return SimpleNamespace(returncode=0, stdout="1 file pushed\n", stderr="")

            if cmd_list[0].endswith("adb") and "chmod" in cmd_list:
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            if cmd_list[0].endswith("adb") and "--check-only" in joined:
                out = (
                    "port_type=[dual] source sink\n"
                    "data_role=[device] host\n"
                    "power_role=[sink] source\n"
                    "vconn_source=no\n"
                    "udc_binding=a600000.dwc3\n"
                    "udc_state=configured\n"
                    "typec_mode=Sink attached\n"
                    "typec_cc_orientation=1\n"
                    "usb_online=1\n"
                )
                return SimpleNamespace(returncode=0, stdout=out, stderr="")

            if cmd_list[0].endswith("adb") and "--soft-cc-toggle" in joined:
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            if cmd_list[0].endswith("adb") and "cat /data/local/tmp/typec-cc-refresh.log" in joined:
                out = (
                    "BEFORE_port_type=[dual] source sink\n"
                    "BEFORE_udc_binding=a600000.dwc3\n"
                    "port_type_toggle_rc=0\n"
                    "AFTER_port_type=dual\n"
                    "AFTER_udc_binding=a600000.dwc3\n"
                    "TYPEC_REFRESH_RESULT=OK\n"
                )
                return SimpleNamespace(returncode=0, stdout=out, stderr="")

            if "usb-attach.py" in joined:
                state["usb_attach_calls"] += 1
                msg = "USB attach PASS" if usb_attach_rc == 0 else "USB attach NO_FASTBOOT"
                return SimpleNamespace(returncode=usb_attach_rc, stdout=msg + "\n", stderr="")

            if cmd_list[0].endswith("fastboot") and "boot" in cmd_list:
                state["fastboot_calls"] += 1
                return SimpleNamespace(returncode=fastboot_rc, stdout="Finished.\n", stderr="")

            if "wait-android.py" in joined:
                state["wait_android_calls"] += 1
                return SimpleNamespace(returncode=wait_android_rc, stdout="WAIT_ANDROID: PASS\n", stderr="")

            raise AssertionError(f"Unexpected command in test: {cmd_list}")

        return fake_run, state

    def test_soft_cc_only_delta_2_triggers_cc_edge(self) -> None:
        snaps = iter(
            [
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@5": 100, "Port-USB-C@6": 1273},
                },
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@5": 100, "Port-USB-C@6": 1275},
                },
            ]
        )
        calls: list[dict] = []
        fake_run, state = self._make_fake_runner(uptime_s=300, calls=calls)
        clock_val = [0.0]

        def fake_sleep(s: float) -> None:
            clock_val[0] += s

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            rc, summary = self.mod.run_probe(
                out_dir=out_dir,
                enter_abl_if_cc_refreshed=False,
                run_cmd_fn=fake_run,
                front_usbc_snapshot_fn=lambda: next(snaps),
                sleep_fn=fake_sleep,
                clock_fn=lambda: clock_val[0],
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["cc_connection_delta"], 2)
            self.assertTrue(summary["cc_edge_triggered"])
            self.assertTrue(summary["wired_adb_recovered"])
            self.assertEqual(summary["abl_probe_status"], "SKIPPED_SOFT_CC_ONLY")
            self.assertEqual(state["usb_attach_calls"], 0)
            self.assertEqual(state["fastboot_calls"], 0)
            self.assertTrue((out_dir / "summary.json").is_file())
            self.assertTrue((out_dir / "typec-cc-refresh.log").is_file())

    def test_soft_cc_only_delta_0_not_triggered(self) -> None:
        snaps = iter(
            [
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@5": 100, "Port-USB-C@6": 1273},
                },
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@5": 100, "Port-USB-C@6": 1273},
                },
            ]
        )
        fake_run, state = self._make_fake_runner(uptime_s=300)
        with tempfile.TemporaryDirectory() as td:
            rc, summary = self.mod.run_probe(
                out_dir=Path(td) / "out",
                enter_abl_if_cc_refreshed=False,
                run_cmd_fn=fake_run,
                front_usbc_snapshot_fn=lambda: next(snaps),
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["cc_connection_delta"], 0)
            self.assertFalse(summary["cc_edge_triggered"])
            self.assertEqual(summary["abl_probe_status"], "SKIPPED_SOFT_CC_ONLY")
            self.assertEqual(state["usb_attach_calls"], 0)

    def test_enter_abl_short_uptime_delta_0_safely_skips_abl(self) -> None:
        snaps = iter(
            [
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@6": 1273},
                },
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@6": 1273},
                },
            ]
        )
        fake_run, state = self._make_fake_runner(uptime_s=300)
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            rc, summary = self.mod.run_probe(
                out_dir=out_dir,
                enter_abl_if_cc_refreshed=True,
                force_abl=False,
                run_cmd_fn=fake_run,
                front_usbc_snapshot_fn=lambda: next(snaps),
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 0)
            self.assertFalse(summary["cc_edge_triggered"])
            self.assertEqual(summary["abl_probe_status"], "SKIPPED_NO_CC_EDGE_SHORT_UPTIME")
            self.assertEqual(state["usb_attach_calls"], 0)
            self.assertEqual(state["fastboot_calls"], 0)
            disk_summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(disk_summary["abl_probe_status"], "SKIPPED_NO_CC_EDGE_SHORT_UPTIME")

    def test_enter_abl_delta_2_enters_once_verifies_return_image_and_returns_android(self) -> None:
        snaps = iter(
            [
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@6": 1273},
                },
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@6": 1275},
                },
            ]
        )
        calls: list[dict] = []
        fake_run, state = self._make_fake_runner(uptime_s=300, usb_attach_rc=0, fastboot_rc=0, wait_android_rc=0, calls=calls)
        verified_paths: list[Path] = []

        def fake_verify(p: Path) -> str:
            verified_paths.append(p)
            return "a" * 64

        with tempfile.TemporaryDirectory() as td:
            ret_img = Path(td) / "boot_b.stock.img"
            ret_img.write_bytes(b"ANDROID!" + b"\x00" * 4096)
            out_dir = Path(td) / "out"
            rc, summary = self.mod.run_probe(
                out_dir=out_dir,
                enter_abl_if_cc_refreshed=True,
                return_image=ret_img,
                run_cmd_fn=fake_run,
                front_usbc_snapshot_fn=lambda: next(snaps),
                verify_return_image_fn=fake_verify,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(summary["cc_edge_triggered"])
            self.assertEqual(summary["abl_probe_status"], "PASS_ABL_ENUMERATED_AND_RETURNED")
            self.assertEqual(state["usb_attach_calls"], 1)
            self.assertEqual(state["fastboot_calls"], 1)
            self.assertEqual(state["wait_android_calls"], 1)
            self.assertEqual(verified_paths, [ret_img])

            ua_call = next(c for c in calls if any("usb-attach.py" in a for a in c["cmd"]))
            self.assertEqual(ua_call["env"].get("ZIZHAN_BOOT_NO_RETRY"), "1")
            self.assertIn("--enter", ua_call["cmd"])
            self.assertIn("--pre-reset-dwc3", ua_call["cmd"])
            self.assertIn("--require-usb-adb", ua_call["cmd"])

            fb_calls = [c["cmd"] for c in calls if c["cmd"][0].endswith("fastboot")]
            self.assertEqual(len(fb_calls), 1)
            self.assertEqual(fb_calls[0], ["fastboot", "boot", str(ret_img)])
            self.assertNotIn("flash", fb_calls[0])

    def test_enter_abl_no_fastboot_zero_retry_hard_stop(self) -> None:
        snaps = iter(
            [
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@6": 1273},
                },
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@6": 1275},
                },
            ]
        )
        calls: list[dict] = []
        fake_run, state = self._make_fake_runner(uptime_s=300, usb_attach_rc=2, calls=calls)
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            rc, summary = self.mod.run_probe(
                out_dir=out_dir,
                enter_abl_if_cc_refreshed=True,
                run_cmd_fn=fake_run,
                front_usbc_snapshot_fn=lambda: next(snaps),
                verify_return_image_fn=lambda _p: "b" * 64,
                sleep_fn=lambda _s: None,
            )
            self.assertNotEqual(rc, 0)
            self.assertEqual(summary["abl_probe_status"], "NO_FASTBOOT")
            self.assertTrue(summary.get("no_fastboot"))
            self.assertEqual(state["usb_attach_calls"], 1)
            self.assertEqual(state["fastboot_calls"], 0)
            self.assertEqual(state["wait_android_calls"], 0)
            ua_call = next(c for c in calls if any("usb-attach.py" in a for a in c["cmd"]))
            self.assertEqual(ua_call["env"].get("ZIZHAN_BOOT_NO_RETRY"), "1")
            disk_summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(disk_summary["abl_probe_status"], "NO_FASTBOOT")

    def test_soft_cc_only_lan_adb_tcp_fallback_when_wired_absent(self) -> None:
        snaps = iter(
            [
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@6": 1273},
                },
                {
                    "front_usbc_connected": True,
                    "front_usbc_active_ports": ["Port-USB-C@6"],
                    "front_usbc_connection_counts": {"Port-USB-C@6": 1275},
                },
            ]
        )
        calls: list[dict] = []
        fake_run, _state = self._make_fake_runner(wired_before=False, wired_after_attempt=2, calls=calls)
        with tempfile.TemporaryDirectory() as td:
            rc, summary = self.mod.run_probe(
                out_dir=Path(td) / "out",
                enter_abl_if_cc_refreshed=False,
                run_cmd_fn=fake_run,
                front_usbc_snapshot_fn=lambda: next(snaps),
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(summary["adb_transport"]["kind"], "lan_tcp")
            self.assertEqual(summary["adb_transport"]["target"], "10.0.0.42:5555")
            self.assertTrue(summary["wired_adb_recovered"])
            self.assertTrue(summary["cc_edge_triggered"])
            self.assertTrue(any("adb-tcp" in c["cmd"] for c in calls))

    def test_over_temperature_guard_blocks_before_touching_adb(self) -> None:
        calls: list[dict] = []
        fake_run, _state = self._make_fake_runner(batt_temp_dc=375, calls=calls)
        with tempfile.TemporaryDirectory() as td:
            rc, summary = self.mod.run_probe(
                out_dir=Path(td) / "out",
                run_cmd_fn=fake_run,
                front_usbc_snapshot_fn=lambda: None,
                sleep_fn=lambda _s: None,
            )
            self.assertNotEqual(rc, 0)
            self.assertEqual(summary["status"], "ERROR")
            self.assertIn("Battery temp", summary.get("error", ""))
            self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
