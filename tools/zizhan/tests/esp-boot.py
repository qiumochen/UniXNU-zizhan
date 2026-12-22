#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host offline unit tests for tools/zizhan/mac/esp-boot.py."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


def _load_mod(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_macho64(size: int = 8192, fill: bytes = b"\xAA") -> bytes:
    buf = bytearray(size)
    buf[0:4] = b"\xcf\xfa\xed\xfe"
    buf[4:] = fill * (size - 4)
    return bytes(buf)


def _make_pe_arm64(subsystem: int = 10, fill: bytes = b"\x55") -> bytes:
    buf = bytearray(0x600)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0xAA64)
    struct.pack_into("<H", buf, 0x80 + 20, 240)
    struct.pack_into("<H", buf, 0x80 + 24, 0x20B)
    struct.pack_into("<H", buf, 0x80 + 24 + 68, subsystem)
    buf[0x200:] = fill * (len(buf) - 0x200)
    return bytes(buf)


def _make_adt_with_chosen(chosen_args: str | None = None, pad_size: int = 4096) -> bytes:
    buf = bytearray(b"ADT0" + b"\x00" * 60)
    if chosen_args is not None:
        key = b"zizhan-boot-args" + (b"\x00" * 16)
        val = chosen_args.encode("utf-8") + b"\x00"
        buf.extend(key)
        buf.extend(struct.pack("<I", len(val)))
        buf.extend(val)
    if len(buf) < pad_size:
        buf.extend(b"\x00" * (pad_size - len(buf)))
    return bytes(buf)


def _make_synthetic_candidate(
    parent: Path,
    name: str,
    *,
    toml_args: str,
    chosen_file_args: str | None = None,
    adt_chosen_args: str | None = None,
    include_boot_efi: bool = True,
    kernel_fill: bytes = b"\xAA",
) -> Path:
    out_dir = parent / name
    ux = out_dir / "stage" / "EFI" / "UniXNU"
    ux.mkdir(parents=True, exist_ok=True)
    (ux / "kernel.macho").write_bytes(_make_macho64(8192, fill=kernel_fill))
    (ux / "kernel.macho.adt").write_bytes(_make_adt_with_chosen(adt_chosen_args))
    (ux / "DarwinBoot24.efi").write_bytes(_make_pe_arm64(11, fill=b"\x33"))
    (ux / "unixnu.toml").write_text(
        'version = 1\n[boot]\ntimeout = 3\ndefault = "pong-xnu"\n'
        '[[driver]]\npath = "DarwinBoot24.efi"\nconnect = false\n'
        '[[entry]]\nid = "pong-xnu"\ntitle = "iPadOS 18 (zizhan)"\n'
        f'type = "xnu"\npath = "kernel.macho"\nargs = "{toml_args}"\n',
        encoding="utf-8",
    )
    if include_boot_efi:
        boot_dir = out_dir / "stage" / "EFI" / "BOOT"
        boot_dir.mkdir(parents=True, exist_ok=True)
        (boot_dir / "BOOTAA64.EFI").write_bytes(_make_pe_arm64(10, fill=b"\x77"))
    if chosen_file_args is not None:
        (parent / f"{name}.chosen-bootargs.txt").write_bytes(chosen_file_args.encode("utf-8") + b"\x00")
    img = out_dir / "pong-xnu-initial.img"
    img.write_bytes(b"ANDROID!" + b"\x00" * 4088 + (kernel_fill * 4096))
    return img


GOOD_TOML_ARGS = "-v keepsyms=1 cpus=8 serial=0 pong_autoreset=420"
GOOD_CHOSEN_ARGS = "zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1"


class EspBootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_mod("zizhan_esp_boot_test_mod", "tools/zizhan/mac/esp-boot.py")
        cls.stage = _load_mod("zizhan_esp_stage_test_ref", "tools/zizhan/mac/zizhan-esp-stage.py")

    def _run_cli(self, argv: list[str], *, run_cmd=None, probe_lan=None, env=None) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        kwargs: dict = {}
        if run_cmd is not None:
            kwargs["run_cmd"] = run_cmd
        if probe_lan is not None:
            kwargs["probe_lan"] = probe_lan
        if env is not None:
            kwargs["env"] = env
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = self.mod.main(argv, **kwargs)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_01_refuse_attended_path_rc2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t01-") as td:
            base = Path(td)
            img = _make_synthetic_candidate(
                base,
                "v71-tier1-attended",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            calls: list[list[str]] = []

            def fail_if_called(cmd, **kw):
                calls.append(list(cmd))
                raise AssertionError("must not invoke any subprocess on guard refusal")

            ev = base / "ev.json"
            # Without ZIZHAN_USER_PRESENT=yes, even --allow-attended MUST refuse with rc=2
            rc, _out, err = self._run_cli(
                ["boot", "--image", str(img), "--allow-attended", "--allow-small-adt", "--evidence-out", str(ev)],
                run_cmd=fail_if_called,
                env={},
            )
            self.assertEqual(rc, 2, err)
            self.assertEqual(calls, [])
            doc = json.loads(ev.read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "REFUSED_GUARD")

    def test_02_refuse_audio_attended_flag_rc2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t02-") as td:
            base = Path(td)
            img = _make_synthetic_candidate(
                base,
                "v71-silent-poisoned",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=GOOD_CHOSEN_ARGS + " zizhan_audio_attended=1",
            )
            rc, _out, err = self._run_cli(["preflight", "--image", str(img)], env={})
            self.assertEqual(rc, 2, err)
            self.assertIn("REFUSED", err)

    def test_03_refuse_non8_cpus_rc2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t03-") as td:
            base = Path(td)
            img_4 = _make_synthetic_candidate(
                base,
                "v71-cpus4",
                toml_args="-v keepsyms=1 cpus=4 pong_autoreset=420",
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            rc, _out, err = self._run_cli(["preflight", "--image", str(img_4)], env={})
            self.assertEqual(rc, 2, err)
            self.assertIn("CPUS=4", err)

            img_missing = _make_synthetic_candidate(
                base,
                "v71-nocpus",
                toml_args="-v keepsyms=1 pong_autoreset=420",
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            rc2, _out2, err2 = self._run_cli(["preflight", "--image", str(img_missing)], env={})
            self.assertEqual(rc2, 2, err2)

    def test_04_refuse_missing_silent_or_debugd_flags_rc2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t04-") as td:
            base = Path(td)
            bad_cases = [
                ("no-pulse-dry", "zizhan_haptics_dry=1 zizhan_debugd=1"),
                ("no-haptics-dry", "zizhan_pulse_dry=1 zizhan_debugd=1"),
                ("no-debugd", "zizhan_pulse_dry=1 zizhan_haptics_dry=1"),
                ("pulse-dry-zero", "zizhan_pulse_dry=0 zizhan_haptics_dry=1 zizhan_debugd=1"),
            ]
            for name, chosen in bad_cases:
                img = _make_synthetic_candidate(base, name, toml_args=GOOD_TOML_ARGS, chosen_file_args=chosen)
                rc, _out, err = self._run_cli(["preflight", "--image", str(img)], env={})
                self.assertEqual(rc, 2, f"{name} should fail rc=2, got rc={rc}, err={err}")

    def test_05_refuse_invalid_autoreset_rc2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t05-") as td:
            base = Path(td)
            bad_ar = [
                ("ar-zero", "-v cpus=8 pong_autoreset=0"),
                ("ar-too-low", "-v cpus=8 pong_autoreset=120"),
                ("ar-hex", "-v cpus=8 pong_autoreset=0x1a4"),
                ("ar-too-high", "-v cpus=8 pong_autoreset=9000"),
                ("ar-missing", "-v cpus=8"),
            ]
            for name, targs in bad_ar:
                img = _make_synthetic_candidate(base, name, toml_args=targs, chosen_file_args=GOOD_CHOSEN_ARGS)
                rc, _out, err = self._run_cli(["preflight", "--image", str(img)], env={})
                self.assertEqual(rc, 2, f"{name} should fail rc=2, got rc={rc}, err={err}")

    def test_06_offset_drift_refuses_reboot_rc3(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t06-") as td:
            base = Path(td)
            img = _make_synthetic_candidate(
                base,
                "v71-drift",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            calls: list[list[str]] = []
            expected_off = 99033808896
            drifted_off = expected_off + (1 << 20)

            def fake_run(cmd, *, timeout=120.0, env=None):
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                if any("esp-sync.py" in c for c in cmd):
                    img_idx = cmd.index("--img") + 1
                    esp_p = Path(cmd[img_idx])
                    sha = hashlib.sha256(esp_p.read_bytes()).hexdigest()
                    sz = esp_p.stat().st_size
                    payload = {
                        "ok": True,
                        "mode": "sync",
                        "storage_backend": "pinned-raw",
                        "pinned": True,
                        "local_sha256": sha,
                        "remote_sha256": sha,
                        "userdata_phys_offset_bytes": drifted_off,
                        "userdata_length_bytes": sz,
                        "pinalloc_after": {
                            "exists": True,
                            "pin": 1,
                            "size": sz,
                            "extents": [{"logical": 0, "physical": drifted_off, "length": sz, "flags": 0}],
                        },
                    }
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
                raise AssertionError(f"unexpected command after offset drift: {cmd}")

            ev = base / "drift-ev.json"
            rc, _out, err = self._run_cli(
                [
                    "boot",
                    "--image", str(img),
                    "--expected-phys-offset", str(expected_off),
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--evidence-out", str(ev),
                ],
                run_cmd=fake_run,
                env={},
            )
            self.assertEqual(rc, 3, err)
            self.assertIn("OFFSET DRIFT", err)
            # Only esp-sync.py was called; adb/reboot-to-ipados.sh was NEVER invoked!
            self.assertEqual(len(calls), 1)
            self.assertTrue(any("esp-sync.py" in c for c in calls[0]))
            doc = json.loads(ev.read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "REFUSED_OFFSET_DRIFT")
            self.assertEqual(doc["schema"], "zizhan-esp-boot-v1")

    def test_07_dry_run_synthetic_dual_slot_and_embedded_adt_chosen(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t07-") as td:
            base = Path(td)
            cand_img = _make_synthetic_candidate(
                base,
                "v72-cand-silent",
                toml_args=GOOD_TOML_ARGS,
                adt_chosen_args=GOOD_CHOSEN_ARGS,
                kernel_fill=b"\xA1",
            )
            kg_img = _make_synthetic_candidate(
                base,
                "v71-kg-silent",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=GOOD_CHOSEN_ARGS,
                kernel_fill=b"\xB2",
            )
            ev = base / "dry-ev.json"
            saved_esp = base / "out-esp.img"
            rc, out, err = self._run_cli(
                [
                    "--dry-run",
                    "boot",
                    "--image", str(cand_img),
                    "--known-good-image", str(kg_img),
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--save-esp-img", str(saved_esp),
                    "--evidence-out", str(ev),
                ],
                env={},
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("DRY_RUN OK", out)
            self.assertTrue(saved_esp.is_file())
            self.assertEqual(saved_esp.stat().st_size, 36 * (1 << 20))
            vfat = self.stage.verify_fat32_esp_image(
                saved_esp,
                strict_macho=True,
                check_unattended=True,
                require_explicit_dry_flags=True,
                allow_attended=False,
            )
            self.assertTrue(vfat["dual_slot"])
            self.assertIn("EFI/BOOT/BOOTAA64.EFI", vfat["files"])
            self.assertIn("EFI/UniXNU/DarwinBoot24.efi", vfat["files"])
            self.assertEqual(vfat["manifest"]["default_entry"], "pong-xnu")
            self.assertEqual(vfat["manifest"]["timeout_s"], 1)
            doc = json.loads(ev.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], "zizhan-esp-boot-v1")
            self.assertEqual(doc["status"], "DRY_RUN_OK")
            self.assertTrue(doc["zero_abl_fastboot"])
            self.assertEqual(doc["esp_sha256"], vfat["sha256"])

    def test_08_dry_run_real_v71_silent_if_present(self) -> None:
        zsrc = Path(os.environ.get("ZIZHAN_SRC", str(ROOT.parent)))
        real_img = zsrc / "out" / "unattended-v71-tier1-silent" / "pong-xnu-initial.img"
        if not real_img.is_file():
            self.skipTest("real unattended-v71-tier1-silent image not present on this host")
        with tempfile.TemporaryDirectory(prefix="esp-boot-t08-") as td:
            base = Path(td)
            ev = base / "real-dry-ev.json"
            rc_pre, out_pre, err_pre = self._run_cli(
                ["preflight", "--image", str(real_img), "--zizhan-src", str(zsrc)],
                env={"ZIZHAN_SRC": str(zsrc)},
            )
            self.assertEqual(rc_pre, 0, err_pre)
            pre_doc = json.loads(out_pre)
            self.assertEqual(pre_doc["candidate_gate"]["cpus"], 8)
            self.assertEqual(pre_doc["candidate_gate"]["pong_autoreset_s"], 420)

            rc_dry, out_dry, err_dry = self._run_cli(
                [
                    "boot",
                    "--dry-run",
                    "--image", str(real_img),
                    "--zizhan-src", str(zsrc),
                    "--evidence-out", str(ev),
                ],
                env={"ZIZHAN_SRC": str(zsrc)},
            )
            self.assertEqual(rc_dry, 0, err_dry)
            self.assertIn("DRY_RUN OK", out_dry)
            doc = json.loads(ev.read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "DRY_RUN_OK")
            self.assertEqual(doc["esp_size_bytes"], 256 * (1 << 20))
            self.assertTrue(doc["zero_abl_fastboot"])

    def test_09_mock_full_boot_sdam_evidence_chain(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t09-") as td:
            base = Path(td)
            img = _make_synthetic_candidate(
                base,
                "v72-mock-boot",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            calls: list[list[str]] = []
            phys_off = 99033808896
            expected_esp_sha = ""

            def fake_run(cmd, *, timeout=120.0, env=None):
                nonlocal expected_esp_sha
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                if any("esp-sync.py" in c for c in cmd):
                    self.assertIn("pinned-raw", cmd)
                    self.assertIn("sync", cmd)
                    esp_p = Path(cmd[cmd.index("--img") + 1])
                    expected_esp_sha = hashlib.sha256(esp_p.read_bytes()).hexdigest()
                    sz = esp_p.stat().st_size
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({
                            "ok": True,
                            "mode": "sync",
                            "storage_backend": "pinned-raw",
                            "pinned": True,
                            "local_sha256": expected_esp_sha,
                            "remote_sha256": expected_esp_sha,
                            "userdata_phys_offset_bytes": phys_off,
                            "userdata_length_bytes": sz,
                            "changed_chunk_count": 3,
                            "transferred_bytes": 3 * (1 << 20),
                            "pinalloc_after": {
                                "exists": True,
                                "pin": 1,
                                "size": sz,
                                "extents": [{"logical": 0, "physical": phys_off, "length": sz, "flags": 0}],
                            },
                        }),
                        stderr="",
                    )
                if cmd[0] == "adb" and cmd[1] == "push":
                    return subprocess.CompletedProcess(cmd, 0, stdout="1 file pushed\n", stderr="")
                if cmd[0] == "adb" and cmd[1] == "shell" and "chmod" in cmd[2]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "adb" and cmd[1] == "shell" and "reboot-to-ipados.sh" in cmd[2]:
                    self.assertIn("--mode sdam", cmd[2])
                    # Simulate `exec reboot` disconnecting ADB right after printing VERIFIED
                    return subprocess.CompletedProcess(
                        cmd,
                        255,
                        stdout="SDAM_TRIGGER: VERIFIED offset=0x54 value=0xa5; rebooting into BootShim -> iPadOS\n",
                        stderr="",
                    )
                if any("zctl.py" in c for c in cmd):
                    self.assertIn("wait-boot", cmd)
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({"ok": True, "host": "203.0.113.42", "port": 8089, "elapsed_s": 14.2}),
                        stderr="",
                    )
                raise AssertionError(f"unexpected cmd: {cmd}")

            ev = base / "boot-ev.json"
            rc, _out, err = self._run_cli(
                [
                    "boot",
                    "--image", str(img),
                    "--expected-phys-offset", str(phys_off),
                    "--trigger-mode", "sdam",
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--evidence-out", str(ev),
                ],
                run_cmd=fake_run,
                env={},
            )
            self.assertEqual(rc, 0, err)
            # Zero fastboot invocations anywhere!
            for c in calls:
                self.assertFalse(any("fastboot" in tok for tok in c), f"fastboot forbidden: {c}")
            self.assertEqual(len(calls), 5)

            doc = json.loads(ev.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], "zizhan-esp-boot-v1")
            self.assertEqual(doc["status"], "PASS")
            self.assertTrue(doc["zero_abl_fastboot"])
            self.assertEqual(doc["candidate_image_sha256"], hashlib.sha256(img.read_bytes()).hexdigest())
            self.assertEqual(doc["esp_sha256"], expected_esp_sha)
            self.assertEqual(doc["userdata_phys_offset_bytes"], phys_off)
            self.assertEqual(doc["userdata_length_bytes"], 36 * (1 << 20))
            self.assertEqual(doc["trigger_mode"], "sdam")
            self.assertIsInstance(doc["dt_sync_s"], float)
            self.assertIsInstance(doc["dt_to_debugd_s"], float)
            self.assertEqual(doc["debugd_host"], "203.0.113.42")

    def test_10_mock_return_android_zero_abl(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t10-") as td:
            base = Path(td)
            calls: list[list[str]] = []

            def fake_run(cmd, *, timeout=120.0, env=None):
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                if any("zctl.py" in c for c in cmd):
                    self.assertIn("reboot", cmd)
                    self.assertIn("android", cmd)
                    self.assertNotIn("fastboot", cmd)
                    return subprocess.CompletedProcess(cmd, 0, stdout="rebooting -> android\n", stderr="")
                if any("wait-android.py" in c for c in cmd):
                    self.assertIn("--timeout", cmd)
                    self.assertEqual(cmd[cmd.index("--timeout") + 1], "260.0")
                    self.assertGreaterEqual(timeout, 305.0)
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout="WAIT_ANDROID: PASS attempts=3 elapsed=12.4 reason=boot_completed=1 product=zizhan\n",
                        stderr="",
                    )
                raise AssertionError(f"unexpected cmd: {cmd}")

            probed_hosts: list[tuple[str, int]] = []

            def fake_probe(host, port=8090, timeout=3.0):
                self.assertGreater(timeout, 0)
                probed_hosts.append((host, port))
                return {"reachable": True, "status": 200, "body": {"ok": True, "os": "android"}}

            ev = base / "return-ev.json"
            rc, _out, err = self._run_cli(
                [
                    "return-android",
                    "--probe-host", "203.0.113.10",
                    "--evidence-out", str(ev),
                ],
                run_cmd=fake_run,
                probe_lan=fake_probe,
                env={},
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(len(calls), 2)
            self.assertEqual(probed_hosts, [("203.0.113.10", 8090)])
            doc = json.loads(ev.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], "zizhan-esp-boot-v1")
            self.assertEqual(doc["action"], "return-android")
            self.assertEqual(doc["status"], "PASS")
            self.assertTrue(doc["zero_abl_return"])
            self.assertIsInstance(doc["dt_return_android_s"], float)
            self.assertTrue(doc["android_lan_8090"]["reachable"])

    def test_11_reboot_script_guard_error_aborts_before_wait_boot(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t11-") as td:
            base = Path(td)
            img = _make_synthetic_candidate(
                base,
                "v72-sdam-err5",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            phys_off = 99033808896
            calls: list[list[str]] = []

            def fake_run(cmd, *, timeout=120.0, env=None):
                calls.append(list(cmd))
                if any("esp-sync.py" in c for c in cmd):
                    esp_p = Path(cmd[cmd.index("--img") + 1])
                    sha = hashlib.sha256(esp_p.read_bytes()).hexdigest()
                    sz = esp_p.stat().st_size
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({
                            "ok": True,
                            "mode": "sync",
                            "storage_backend": "pinned-raw",
                            "pinned": True,
                            "local_sha256": sha,
                            "remote_sha256": sha,
                            "userdata_phys_offset_bytes": phys_off,
                            "userdata_length_bytes": sz,
                        }),
                        stderr="",
                    )
                if cmd[0] == "adb" and cmd[1] == "push":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "adb" and cmd[1] == "shell" and "chmod" in cmd[2]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if cmd[0] == "adb" and cmd[1] == "shell" and "reboot-to-ipados.sh" in cmd[2]:
                    return subprocess.CompletedProcess(
                        cmd, 5, stdout="", stderr="ERR: refusing to overwrite non-zero SDAM[0x54]=0xa5\n"
                    )
                raise AssertionError(f"must not call wait-boot after trigger error: {cmd}")

            ev = base / "err5-ev.json"
            rc, _out, err = self._run_cli(
                [
                    "boot",
                    "--image", str(img),
                    "--expected-phys-offset", str(phys_off),
                    "--trigger-mode", "sdam",
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--evidence-out", str(ev),
                ],
                run_cmd=fake_run,
                env={},
            )
            self.assertEqual(rc, 1, err)
            self.assertIn("rc=5", err)
            self.assertFalse(any("zctl.py" in c for call in calls for c in call))

    def test_12_default_esp_oneshot_mode_verify_fat_and_lan_rescue_reboot(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t12-") as td:
            base = Path(td)
            img = _make_synthetic_candidate(
                base,
                "v72-oneshot-default",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            calls: list[list[str]] = []
            phys_off = 99033808896
            saved_esp = base / "esp-oneshot.img"
            observed_sha = ""

            def fake_run(cmd, *, timeout=120.0, env=None):
                nonlocal observed_sha
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                if any("esp-sync.py" in c for c in cmd):
                    self.assertIn("pinned-raw", cmd)
                    esp_p = Path(cmd[cmd.index("--img") + 1])
                    raw_oneshot = esp_p.read_bytes()[4096:8192]
                    parsed = self.mod.parse_esp_oneshot_block(raw_oneshot)
                    self.assertTrue(parsed["valid"], parsed)
                    self.assertEqual(parsed["magic"], "ZIZ1SHOT")
                    self.assertEqual(parsed["version"], 1)
                    self.assertEqual(parsed["sequence"], 77)
                    # Independent FAT32 verification must still PASS 100% with ZIZ1SHOT injected!
                    vfat = self.stage.verify_fat32_esp_image(
                        esp_p,
                        strict_macho=True,
                        check_unattended=True,
                        require_explicit_dry_flags=True,
                        allow_attended=False,
                    )
                    observed_sha = vfat["sha256"]
                    sz = esp_p.stat().st_size
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({
                            "ok": True,
                            "mode": "sync",
                            "storage_backend": "pinned-raw",
                            "pinned": True,
                            "local_sha256": observed_sha,
                            "remote_sha256": observed_sha,
                            "userdata_phys_offset_bytes": phys_off,
                            "userdata_length_bytes": sz,
                            "pinalloc_after": {
                                "exists": True,
                                "pin": 1,
                                "size": sz,
                                "extents": [{"logical": 0, "physical": phys_off, "length": sz, "flags": 0}],
                            },
                        }),
                        stderr="",
                    )
                if any("lan-rescue.py" in c for c in cmd):
                    self.assertEqual(cmd[-1], "reboot")
                    return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true, "action": "reboot"}\n', stderr="")
                if any("zctl.py" in c for c in cmd):
                    self.assertIn("wait-boot", cmd)
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({"ok": True, "host": "203.0.113.55", "port": 8089, "elapsed_s": 11.8}),
                        stderr="",
                    )
                raise AssertionError(f"unexpected cmd in esp-oneshot mode: {cmd}")

            ev = base / "oneshot-ev.json"
            # Note: --trigger-mode is omitted to verify default is `esp-oneshot`!
            rc, _out, err = self._run_cli(
                [
                    "boot",
                    "--image", str(img),
                    "--expected-phys-offset", str(phys_off),
                    "--oneshot-sequence", "77",
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--save-esp-img", str(saved_esp),
                    "--evidence-out", str(ev),
                ],
                run_cmd=fake_run,
                env={},
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(len(calls), 3)
            # Zero nvmem / reboot-to-ipados.sh / fastboot calls anywhere!
            for c in calls:
                joined = " ".join(c)
                self.assertNotIn("nvmem", joined)
                self.assertNotIn("reboot-to-ipados.sh", joined)
                self.assertNotIn("fastboot", joined)
            self.assertTrue(any("lan-rescue.py" in c for c in calls[1]))

            doc = json.loads(ev.read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "PASS")
            self.assertEqual(doc["trigger_mode"], "esp-oneshot")
            self.assertEqual(doc["trigger"]["method"], "lan-rescue")
            self.assertFalse(doc["trigger"]["nvmem_touched"])
            self.assertEqual(doc["esp_oneshot"]["offset_bytes"], 4096)
            self.assertEqual(doc["esp_oneshot"]["size_bytes"], 4096)
            self.assertEqual(doc["esp_oneshot"]["sequence"], 77)
            self.assertTrue(doc["esp_oneshot"]["verify_fat_after_inject"])
            self.assertEqual(doc["esp_sha256"], observed_sha)

            # Also verify --reboot-via adb uses `adb shell svc power reboot` with zero nvmem
            adb_calls: list[list[str]] = []

            def fake_run_adb(cmd, *, timeout=120.0, env=None):
                adb_calls.append(list(cmd))
                if any("esp-sync.py" in c for c in cmd):
                    esp_p = Path(cmd[cmd.index("--img") + 1])
                    sha = hashlib.sha256(esp_p.read_bytes()).hexdigest()
                    sz = esp_p.stat().st_size
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        stdout=json.dumps({
                            "ok": True, "mode": "sync", "storage_backend": "pinned-raw", "pinned": True,
                            "local_sha256": sha, "remote_sha256": sha,
                            "userdata_phys_offset_bytes": phys_off, "userdata_length_bytes": sz,
                        }),
                        stderr="",
                    )
                if cmd[0] == "adb" and cmd[1] == "shell" and cmd[2] == "svc power reboot":
                    return subprocess.CompletedProcess(cmd, 255, stdout="", stderr="")
                if any("zctl.py" in c for c in cmd):
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"ok": True, "host": "203.0.113.56", "port": 8089}), stderr=""
                    )
                raise AssertionError(f"unexpected adb fallback cmd: {cmd}")

            ev_adb = base / "oneshot-adb-ev.json"
            rc2, _out2, err2 = self._run_cli(
                [
                    "boot",
                    "--image", str(img),
                    "--expected-phys-offset", str(phys_off),
                    "--reboot-via", "adb",
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--evidence-out", str(ev_adb),
                ],
                run_cmd=fake_run_adb,
                env={},
            )
            self.assertEqual(rc2, 0, err2)
            self.assertEqual(adb_calls[1], ["adb", "shell", "svc power reboot"])
            doc_adb = json.loads(ev_adb.read_text(encoding="utf-8"))
            self.assertEqual(doc_adb["trigger"]["method"], "adb-svc-power-reboot")
            self.assertFalse(doc_adb["trigger"]["nvmem_touched"])

    def test_13_clear_oneshot_pinned_raw_zero_readback_and_drift_guard(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t13-") as td:
            base = Path(td)
            phys_off = 99033808896
            esp_len = 268435456
            expected_seek_4k = (phys_off + 4096) // 4096

            # 1. Dry-run makes zero subprocess calls
            ev_dry = base / "clr-dry.json"
            rc_dry, out_dry, err_dry = self._run_cli(
                ["--dry-run", "clear-oneshot", "--evidence-out", str(ev_dry)],
                run_cmd=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("dry-run must not call subprocess")),
                env={},
            )
            self.assertEqual(rc_dry, 0, err_dry)
            self.assertIn("DRY_RUN OK", out_dry)
            self.assertEqual(json.loads(ev_dry.read_text(encoding="utf-8"))["status"], "DRY_RUN_OK")

            # 2. Live clear-oneshot: pinalloc map -> dd zeros at phys0+4096 -> read-back verify ZERO_4K_SHA256
            calls: list[list[str]] = []

            def fake_clear_ok(cmd, *, timeout=30.0, env=None):
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                shell_cmd = cmd[-1]
                if "pinalloc map" in shell_cmd:
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=(
                            f"pin=1 size={esp_len}\n"
                            f"EXT 0 {phys_off} {esp_len} 0\n"
                        ),
                        stderr="",
                    )
                if "if=/dev/zero" in shell_cmd:
                    self.assertIn(f"seek={expected_seek_4k}", shell_cmd)
                    self.assertIn("bs=4096", shell_cmd)
                    self.assertIn("count=1", shell_cmd)
                    self.assertIn("conv=notrunc,fsync", shell_cmd)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "sha256sum" in shell_cmd:
                    self.assertIn(f"skip={expected_seek_4k}", shell_cmd)
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=f"{self.mod.ZERO_4K_SHA256}  -\n", stderr=""
                    )
                raise AssertionError(f"unexpected clear-oneshot cmd: {cmd}")

            ev_ok = base / "clr-ok.json"
            rc_ok, _out_ok, err_ok = self._run_cli(
                [
                    "clear-oneshot",
                    "--expected-phys-offset", str(phys_off),
                    "--evidence-out", str(ev_ok),
                ],
                run_cmd=fake_clear_ok,
                env={},
            )
            self.assertEqual(rc_ok, 0, err_ok)
            self.assertEqual(len(calls), 3)
            doc_ok = json.loads(ev_ok.read_text(encoding="utf-8"))
            self.assertEqual(doc_ok["status"], "PASS")
            self.assertEqual(doc_ok["action"], "clear-oneshot")
            self.assertEqual(doc_ok["cleared_phys_offset_bytes"], phys_off + 4096)
            self.assertTrue(doc_ok["verified_zero"])
            self.assertEqual(doc_ok["readback_sha256"], self.mod.ZERO_4K_SHA256)

            # 3. Physical offset drift refuses write with rc=3
            ev_drift = base / "clr-drift.json"
            drift_calls: list[list[str]] = []

            def fake_clear_drift(cmd, *, timeout=30.0, env=None):
                drift_calls.append(list(cmd))
                if "pinalloc map" in cmd[-1]:
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=(
                            f"pin=1 size={esp_len}\n"
                            f"EXT 0 {phys_off + 4096} {esp_len} 0\n"
                        ),
                        stderr="",
                    )
                raise AssertionError(f"must not write after offset drift: {cmd}")

            rc_d, _out_d, err_d = self._run_cli(
                [
                    "clear-oneshot",
                    "--expected-phys-offset", str(phys_off),
                    "--evidence-out", str(ev_drift),
                ],
                run_cmd=fake_clear_drift,
                env={},
            )
            self.assertEqual(rc_d, 3, err_d)
            self.assertEqual(len(drift_calls), 1)
            self.assertEqual(json.loads(ev_drift.read_text(encoding="utf-8"))["status"], "REFUSED_OFFSET_DRIFT")

            # 4. Non-zero read-back SHA-256 fails hard with rc=1
            ev_bad = base / "clr-bad.json"

            def fake_clear_bad_rb(cmd, *, timeout=30.0, env=None):
                if "pinalloc map" in cmd[-1]:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        stdout=f"pin=1 size={esp_len}\nEXT 0 {phys_off} {esp_len} 0\n",
                        stderr="",
                    )
                if "if=/dev/zero" in cmd[-1]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "sha256sum" in cmd[-1]:
                    return subprocess.CompletedProcess(cmd, 0, stdout=("f" * 64) + "  -\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc_b, _out_b, err_b = self._run_cli(
                ["clear-oneshot", "--evidence-out", str(ev_bad)],
                run_cmd=fake_clear_bad_rb,
                env={},
            )
            self.assertEqual(rc_b, 1, err_b)
            self.assertIn("SHA-256 mismatch", err_b)
            self.assertFalse(json.loads(ev_bad.read_text(encoding="utf-8"))["verified_zero"])

    def test_14_out_dir_option_writes_evidence_json(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t14-") as td:
            base = Path(td)
            img = _make_synthetic_candidate(
                base,
                "v71-outdir-silent",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            boot_out = base / "boot-ev"
            ret_out = base / "ret-ev"
            clr_out = base / "clr-ev"

            def fake_dry_sync(cmd, *, timeout=120.0, env=None):
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"ok": True, "writes_performed": False}), stderr=""
                )

            rc1, _, err1 = self._run_cli(
                ["boot", "--dry-run", "--image", str(img), "--allow-small-adt", "--out", str(boot_out)],
                run_cmd=fake_dry_sync,
                env={},
            )
            self.assertEqual(rc1, 0, err1)
            self.assertTrue((boot_out / "esp-boot.json").is_file())

            rc2, _, err2 = self._run_cli(["return-android", "--dry-run", "--out", str(ret_out)], env={})
            self.assertEqual(rc2, 0, err2)
            self.assertTrue((ret_out / "esp-return.json").is_file())

            rc3, _, err3 = self._run_cli(["clear-oneshot", "--dry-run", "--out", str(clr_out)], env={})
            self.assertEqual(rc3, 0, err3)
            self.assertTrue((clr_out / "esp-clear-oneshot.json").is_file())

    def test_15_allow_outer_o2_flag_and_silent_o2_image_passthrough(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t15-") as td:
            base = Path(td)
            o2_chosen = "zizhan_outer_native=2 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1"
            img = _make_synthetic_candidate(
                base,
                "v71-outer-o2-silent",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=o2_chosen,
            )
            boot_out = base / "boot-o2"

            def fake_dry_sync(cmd, *, timeout=120.0, env=None):
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"ok": True, "writes_performed": False}), stderr=""
                )

            rc_pre, out_pre, err_pre = self._run_cli(
                ["preflight", "--image", str(img), "--allow-outer-o2"],
                env={},
            )
            self.assertEqual(rc_pre, 0, err_pre)
            pre_doc = json.loads(out_pre)
            self.assertEqual(pre_doc["status"], "PASS")
            self.assertTrue(pre_doc["candidate_gate"]["allow_outer_o2"])
            self.assertEqual(pre_doc["candidate_gate"]["outer_native_mode"], 2)

            rc_boot, _, err_boot = self._run_cli(
                ["boot", "--dry-run", "--image", str(img), "--allow-outer-o2", "--allow-small-adt", "--out", str(boot_out)],
                run_cmd=fake_dry_sync,
                env={},
            )
            self.assertEqual(rc_boot, 0, err_boot)
            ev = json.loads((boot_out / "esp-boot.json").read_text(encoding="utf-8"))
            self.assertEqual(ev["status"], "DRY_RUN_OK")
            self.assertTrue(ev["candidate_gate"]["allow_outer_o2"])
            self.assertEqual(ev["candidate_gate"]["outer_native_mode"], 2)

            # Even with --allow-outer-o2, attended audio flags MUST still be refused (rc=2).
            bad_img = _make_synthetic_candidate(
                base,
                "v71-outer-o2-bad",
                toml_args=GOOD_TOML_ARGS,
                chosen_file_args=o2_chosen + " zizhan_audio_attended=1",
            )
            rc_bad, _, _ = self._run_cli(
                ["preflight", "--image", str(bad_img), "--allow-outer-o2"],
                env={},
            )
            self.assertEqual(rc_bad, self.mod.RC_GUARD_REFUSED)

    def test_16_return_android_default_timeout_260s_and_subprocess_margin(self) -> None:
        self.assertEqual(self.mod.DEFAULT_RETURN_ANDROID_TIMEOUT_S, 260.0)
        parsed_default = self.mod.build_parser().parse_args(["return-android"])
        self.assertEqual(parsed_default.wait_android_timeout_s, 260.0)

        with tempfile.TemporaryDirectory(prefix="esp-boot-t16-") as td:
            base = Path(td)
            seen_wait: list[tuple[list[str], float]] = []

            def fake_run(cmd, *, timeout=120.0, env=None):
                if any("zctl.py" in c for c in cmd):
                    return subprocess.CompletedProcess(cmd, 0, stdout="rebooting -> android\n", stderr="")
                if any("wait-android.py" in c for c in cmd):
                    seen_wait.append((list(cmd), float(timeout)))
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="WAIT_ANDROID: PASS attempts=60 elapsed=220.4 reason=boot_completed=1\n", stderr=""
                    )
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc1, _, err1 = self._run_cli(
                ["return-android", "--evidence-out", str(base / "ret-default.json")],
                run_cmd=fake_run,
                env={},
            )
            self.assertEqual(rc1, 0, err1)
            rc2, _, err2 = self._run_cli(
                ["return-android", "--menu-grace-s", "15", "--evidence-out", str(base / "ret-grace.json")],
                run_cmd=fake_run,
                env={},
            )
            self.assertEqual(rc2, 0, err2)
            self.assertEqual(len(seen_wait), 2)
            cmd_def, to_def = seen_wait[0]
            self.assertEqual(cmd_def[cmd_def.index("--timeout") + 1], "260.0")
            self.assertEqual(to_def, 305.0)
            cmd_gr, to_gr = seen_wait[1]
            self.assertEqual(cmd_gr[cmd_gr.index("--timeout") + 1], "260.0")
            self.assertEqual(cmd_gr[cmd_gr.index("--menu-grace-s") + 1], "15.0")
            self.assertEqual(to_gr, 320.0)

    def test_17_extended_max_autoreset_7800_end_to_end_dry_run_and_8100_hard_cap(self) -> None:
        with tempfile.TemporaryDirectory(prefix="esp-boot-t17-") as td:
            base = Path(td)
            img_7800 = _make_synthetic_candidate(
                base,
                "v71-standby120-silent",
                toml_args="-v keepsyms=1 cpus=8 serial=0 pong_autoreset=7800",
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )
            img_8200 = _make_synthetic_candidate(
                base,
                "v71-standby-overcap-silent",
                toml_args="-v keepsyms=1 cpus=8 serial=0 pong_autoreset=8200",
                chosen_file_args=GOOD_CHOSEN_ARGS,
            )

            # 1. Default env (unset ZIZHAN_MAX_UNATTENDED_AUTORESET): 7800 refused with rc=2
            ev_def = base / "ev-default-refuse.json"
            rc_def, _out_def, err_def = self._run_cli(
                [
                    "boot",
                    "--dry-run",
                    "--image", str(img_7800),
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--evidence-out", str(ev_def),
                ],
                env={},
            )
            self.assertEqual(rc_def, self.mod.RC_GUARD_REFUSED, err_def)
            self.assertIn("3600", err_def)
            self.assertEqual(json.loads(ev_def.read_text(encoding="utf-8"))["status"], "REFUSED_GUARD")

            # 2. ZIZHAN_MAX_UNATTENDED_AUTORESET=8100: full boot --dry-run (stage + pack + verify-fat + esp-sync dry-run) PASS
            ev_ok = base / "ev-8100-ok.json"
            rc_ok, out_ok, err_ok = self._run_cli(
                [
                    "boot",
                    "--dry-run",
                    "--image", str(img_7800),
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--evidence-out", str(ev_ok),
                ],
                env={"ZIZHAN_MAX_UNATTENDED_AUTORESET": "8100"},
            )
            self.assertEqual(rc_ok, 0, err_ok)
            self.assertIn("DRY_RUN OK", out_ok)
            doc_ok = json.loads(ev_ok.read_text(encoding="utf-8"))
            self.assertEqual(doc_ok["status"], "DRY_RUN_OK")
            self.assertEqual(doc_ok["candidate_gate"]["pong_autoreset_s"], 7800)

            # 3. pong_autoreset=8200 or ZIZHAN_MAX_UNATTENDED_AUTORESET=8200 refused by hard cap 8100 (rc=2)
            ev_arg_over = base / "ev-arg-8200.json"
            rc_arg_over, _out1, err1 = self._run_cli(
                [
                    "boot",
                    "--dry-run",
                    "--image", str(img_8200),
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--evidence-out", str(ev_arg_over),
                ],
                env={"ZIZHAN_MAX_UNATTENDED_AUTORESET": "8100"},
            )
            self.assertEqual(rc_arg_over, self.mod.RC_GUARD_REFUSED, err1)
            self.assertEqual(json.loads(ev_arg_over.read_text(encoding="utf-8"))["status"], "REFUSED_GUARD")

            ev_env_over = base / "ev-env-8200.json"
            rc_env_over, _out2, err2 = self._run_cli(
                [
                    "boot",
                    "--dry-run",
                    "--image", str(img_7800),
                    "--fat-size-mib", "36",
                    "--allow-small-adt",
                    "--evidence-out", str(ev_env_over),
                ],
                env={"ZIZHAN_MAX_UNATTENDED_AUTORESET": "8200"},
            )
            self.assertEqual(rc_env_over, self.mod.RC_GUARD_REFUSED, err2)
            self.assertIn("8100", err2)
            self.assertEqual(json.loads(ev_env_over.read_text(encoding="utf-8"))["status"], "REFUSED_GUARD")


if __name__ == "__main__":
    unittest.main()
