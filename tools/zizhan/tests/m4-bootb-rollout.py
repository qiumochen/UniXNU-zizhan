#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host offline unit tests for tools/zizhan/mac/m4-bootb-rollout.py."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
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


def _make_pe_arm64(subsystem: int = 10, marker: bytes = b"") -> bytes:
    buf = bytearray(0x800)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0xAA64)
    struct.pack_into("<H", buf, 0x80 + 20, 240)
    struct.pack_into("<H", buf, 0x80 + 24, 0x20B)
    struct.pack_into("<H", buf, 0x80 + 24 + 68, subsystem)
    if marker:
        buf[0x200 : 0x200 + len(marker)] = marker
    return bytes(buf)


def _make_synthetic_uefi_fd() -> bytes:
    fd = bytearray(0x300000)
    fd[0x28:0x2C] = b"_FVH"
    struct.pack_into("<Q", fd, 0x20, 0x300000)
    desc = b"M3 Handoff".ljust(32, b"\x00") + struct.pack("<QQ", 0x880000000, 4096)
    fd[0x1000 : 0x1000 + len(desc)] = desc
    return bytes(fd)


def _make_synthetic_dtb() -> bytes:
    dtb = bytearray(4096)
    dtb[0:4] = b"\xd0\x0d\xfe\xed"
    struct.pack_into(">I", dtb, 4, len(dtb))
    return bytes(dtb)


def _make_synthetic_stock_boot_v4_full_192m() -> bytes:
    page = lambda n: (n + 4095) & ~4095
    kernel = bytearray(64 * 1024)
    kernel[0:2] = b"MZ"
    kernel[56:60] = b"ARMd"
    kernel[64:] = b"\x5A" * (len(kernel) - 64)
    ramdisk = b"GZIP_STOCK_RAMDISK" * 256
    sig = b"SIG4" * 1024
    vbmeta = b"AVB0" + (b"\x11" * (0x380 - 4))

    hdr = bytearray(4096)
    hdr[0:8] = b"ANDROID!"
    struct.pack_into("<4I", hdr, 8, len(kernel), len(ramdisk), 0x1E000161, 1584)
    struct.pack_into("<I", hdr, 40, 4)
    struct.pack_into("<I", hdr, 1580, 4096)

    out = bytearray(201_326_592)
    pos = 0
    out[pos : pos + 4096] = hdr
    pos += 4096
    out[pos : pos + len(kernel)] = kernel
    pos += page(len(kernel))
    out[pos : pos + len(ramdisk)] = ramdisk
    pos += page(len(ramdisk))
    out[pos : pos + len(sig)] = sig
    pos += len(sig)
    out[pos : pos + len(vbmeta)] = vbmeta
    return bytes(out)


def _make_fake_prebuilt_shim() -> bytes:
    buf = bytearray(0x200)
    buf[56:60] = b"ARMd"
    sentinel = struct.pack(
        "<4Q",
        0x1111111111111111,
        0x2222222222222222,
        0x3333333333333333,
        0x4444444444444444,
    )
    buf[0x100 : 0x100 + 32] = sentinel
    return bytes(buf)


def _make_synthetic_silent_img(
    parent: Path,
    name: str,
    *,
    toml_args: str = "-v keepsyms=1 cpus=8 serial=0 pong_autoreset=420",
    chosen_args: str = "zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1",
) -> Path:
    out_dir = parent / name
    ux = out_dir / "stage" / "EFI" / "UniXNU"
    bd = out_dir / "stage" / "EFI" / "BOOT"
    ux.mkdir(parents=True, exist_ok=True)
    bd.mkdir(parents=True, exist_ok=True)
    (ux / "kernel.macho").write_bytes(_make_macho64(8192))
    adt = bytearray(b"ADT0" + b"\x00" * 4092)
    (ux / "kernel.macho.adt").write_bytes(bytes(adt))
    (ux / "DarwinBoot24.efi").write_bytes(_make_pe_arm64(11))
    (bd / "BOOTAA64.EFI").write_bytes(_make_pe_arm64(10))
    (ux / "unixnu.toml").write_text(
        'version = 1\n[boot]\ntimeout = 3\ndefault = "pong-xnu"\n'
        '[[driver]]\npath = "DarwinBoot24.efi"\nconnect = false\n'
        '[[entry]]\nid = "pong-xnu"\ntitle = "iPadOS 18 (zizhan)"\n'
        f'type = "xnu"\npath = "kernel.macho"\nargs = "{toml_args}"\n',
        encoding="utf-8",
    )
    (parent / f"{name}.chosen-bootargs.txt").write_bytes(chosen_args.encode("utf-8") + b"\x00")
    img = out_dir / "pong-xnu-initial.img"
    img.write_bytes(b"ANDROID!" + b"\x00" * 4088 + b"\xAB" * 4096)
    return img


CLEAN_KLOG = (
    "0000001.000 Pong RAM: 11 owned banks, 10207 MiB managed\n"
    "0000005.000 PONG WIFI: associated\n"
    "0000006.000 PONG WIFI: dhcp ack after 420 ms\n"
    "0000012.000 SpringBoard ready\n"
)


class M4BootBRolloutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_mod("zizhan_m4_rollout_test_mod", "tools/zizhan/mac/m4-bootb-rollout.py")
        cls.aprime = _load_mod("zizhan_m4_aprime_for_rollout_test", "tools/zizhan/mac/build-m4-esp-aprime.py")
        cls.esp_boot = _load_mod("zizhan_esp_boot_for_rollout_test", "tools/zizhan/mac/esp-boot.py")

        cls._td_obj = tempfile.TemporaryDirectory(prefix="zizhan-rollout-fixture-")
        cls.fix_dir = Path(cls._td_obj.name)
        cls.slice_offset = 99033808896
        cls.slice_length = 268435456

        # Create synthetic 192 MiB stock boot_b, M3 boot_b backup, and real built m4-esp-aprime candidate
        cls.stock_backup = cls.fix_dir / "boot_b.stock.img"
        cls.stock_backup.write_bytes(_make_synthetic_stock_boot_v4_full_192m())
        cls.stock_sha = hashlib.sha256(cls.stock_backup.read_bytes()).hexdigest()

        cls.m3_backup = cls.fix_dir / "pong-xnu-aprime.img"
        m3_raw = bytearray(201_326_592)
        m3_raw[0:8] = b"ANDROID!"
        m3_raw[4096:4104] = b"M3BACKUP"
        cls.m3_backup.write_bytes(bytes(m3_raw))
        cls.m3_sha = hashlib.sha256(cls.m3_backup.read_bytes()).hexdigest()

        uefi_fd = cls.fix_dir / "SILICIUM_UEFI.fd"
        uefi_fd.write_bytes(_make_synthetic_uefi_fd())
        dtb = cls.fix_dir / "zizhan.dtb"
        dtb.write_bytes(_make_synthetic_dtb())
        stage1_efi = cls.fix_dir / "UniXNU.efi"
        stage1_efi.write_bytes(_make_pe_arm64(10, marker=b"block_slice"))
        handoff_efi = cls.fix_dir / "AndroidHandoff.efi"
        handoff_efi.write_bytes(_make_pe_arm64(10, marker=b"HANDOFF"))
        chain_efi = cls.fix_dir / "ZizhanSliceChain.efi"
        chain_efi.write_bytes(_make_pe_arm64(10, marker=b"ZIZ1SHOT"))
        shim_bin = cls.fix_dir / "bootshim.bin"
        shim_bin.write_bytes(_make_fake_prebuilt_shim())

        build_out = cls.fix_dir / "built-candidate"
        manifest = cls.aprime.build_m4_esp_aprime(
            uefi_fd=uefi_fd,
            dtb=dtb,
            stock_boot=cls.stock_backup,
            stage1_boot_efi=stage1_efi,
            slice_offset=cls.slice_offset,
            slice_length=cls.slice_length,
            out_dir=build_out,
            boot_architecture="m3-handoff-menu",
            android_handoff_efi=handoff_efi,
            prebuilt_bootshim_bin=shim_bin,
            prebuilt_chainloader_efi=chain_efi,
            output_name="m4-esp-aprime-handoff-candidate.img",
            manifest_name="m4-esp-aprime-handoff-candidate.manifest.json",
        )
        cls.candidate = build_out / "m4-esp-aprime-handoff-candidate.img"
        cls.manifest = build_out / "m4-esp-aprime-handoff-candidate.manifest.json"
        cls.candidate_sha = manifest["output"]["sha256"]

        cls.silent_img = _make_synthetic_silent_img(cls.fix_dir, "unattended-v71-tier1-silent")
        cls.attended_img = _make_synthetic_silent_img(cls.fix_dir, "delivery-v71-attended")
        cls.boot_a_sha = "a" * 64
        cls.recovery_b_sha = cls.mod.EXPECTED_RECOVERY_B_SHA256

    @classmethod
    def tearDownClass(cls) -> None:
        cls._td_obj.cleanup()

    def _run_cli(self, argv: list[str], *, run_cmd=None, clock=None, sleep=None, env=None) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        kwargs: dict = {}
        if run_cmd is not None:
            kwargs["run_cmd"] = run_cmd
        if clock is not None:
            kwargs["clock"] = clock
        if sleep is not None:
            kwargs["sleep"] = sleep
        if env is not None:
            kwargs["env"] = env
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = self.mod.main(argv, **kwargs)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def _common_args(self) -> list[str]:
        return [
            "--candidate", str(self.candidate),
            "--manifest", str(self.manifest),
            "--stock-backup", str(self.stock_backup),
            "--m3-backup", str(self.m3_backup),
            "--silent-image", str(self.silent_img),
            "--expected-candidate-sha256", self.candidate_sha,
            "--expected-stock-sha256", self.stock_sha,
            "--expected-m3-sha256", self.m3_sha,
        ]

    def _write_valid_receipt(self, path: Path, *, sha: str | None = None, offset: int | None = None, verdict: str = "PASS", cleared: bool = True) -> None:
        self.mod.atomic_write_json(path, {
            "schema": self.mod.REHEARSAL_RECEIPT_SCHEMA,
            "rehearsal_verdict": verdict,
            "candidate_sha256": sha or self.candidate_sha,
            "candidate_bytes": self.mod.PARTITION_BYTES,
            "slice_offset": self.slice_offset if offset is None else offset,
            "slice_length": self.slice_length,
            "oneshot_cleared_verified": cleared,
            "oneshot_readback_sha256": self.esp_boot.ZERO_4K_SHA256,
            "zero_partition_write": True,
            "finished_at": "2026-12-22T06:00:00+00:00",
        })

    def test_01_preflight_pass_and_refuse_bad_inputs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rollout-t01-") as td:
            out = Path(td) / "pre"
            rc, stdout, err = self._run_cli(["preflight", *self._common_args(), "--out", str(out)], env={})
            self.assertEqual(rc, 0, err)
            doc = json.loads(stdout)
            self.assertEqual(doc["status"], "PASS")
            self.assertFalse(doc["candidate"]["contains_xnu"])
            self.assertEqual(doc["candidate"]["boot_architecture"], "m3-handoff-menu")
            self.assertTrue(doc["candidate"]["writable_slice"])
            self.assertTrue(doc["candidate"]["has_android_handoff"])
            self.assertTrue((out / "preflight-report.json").is_file())

            # Refuse wrong stock backup hash
            rc_bad_stock, _, _ = self._run_cli(
                ["preflight", *self._common_args(), "--expected-stock-sha256", "0" * 64],
                env={},
            )
            self.assertEqual(rc_bad_stock, 2)

            # Refuse attended silent test image
            rc_att, _, err_att = self._run_cli(
                [
                    "preflight",
                    "--candidate", str(self.candidate),
                    "--manifest", str(self.manifest),
                    "--stock-backup", str(self.stock_backup),
                    "--m3-backup", str(self.m3_backup),
                    "--silent-image", str(self.attended_img),
                    "--expected-candidate-sha256", self.candidate_sha,
                    "--expected-stock-sha256", self.stock_sha,
                    "--expected-m3-sha256", self.m3_sha,
                ],
                env={},
            )
            self.assertEqual(rc_att, 2, err_att)

    def test_02_flash_refused_without_receipt_or_authorize_rc2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rollout-t02-") as td:
            out = Path(td) / "fl"
            calls: list[list[str]] = []

            def forbid_cmd(cmd, **kw):
                calls.append(list(cmd))
                raise AssertionError(f"must not execute command when gate fails: {cmd}")

            # Case A: missing --authorize-boot-b-flash even with valid receipt
            rec_path = out / "rehearsal-receipt.json"
            self._write_valid_receipt(rec_path)
            rc_no_auth, _, err_no_auth = self._run_cli(
                ["flash-fastbootd", *self._common_args(), "--out", str(out), "--rehearsal-receipt", str(rec_path)],
                run_cmd=forbid_cmd,
                env={},
            )
            self.assertEqual(rc_no_auth, 2, err_no_auth)
            self.assertEqual(calls, [])

            # Case B: has --authorize-boot-b-flash but NO rehearsal-receipt.json
            out2 = Path(td) / "fl-noreceipt"
            rc_no_rec, _, err_no_rec = self._run_cli(
                ["flash-fastbootd", *self._common_args(), "--out", str(out2), "--authorize-boot-b-flash"],
                run_cmd=forbid_cmd,
                env={},
            )
            self.assertEqual(rc_no_rec, 2, err_no_rec)
            self.assertEqual(calls, [])

    def test_03_flash_refused_on_receipt_sha_or_offset_mismatch_rc2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rollout-t03-") as td:
            out = Path(td) / "fl"

            def forbid_cmd(cmd, **kw):
                raise AssertionError(f"must not execute command when receipt mismatches: {cmd}")

            # Wrong SHA in receipt
            bad_sha_rec = out / "bad-sha.json"
            self._write_valid_receipt(bad_sha_rec, sha="f" * 64)
            rc1, _, err1 = self._run_cli(
                [
                    "flash-fastbootd", *self._common_args(),
                    "--out", str(out),
                    "--rehearsal-receipt", str(bad_sha_rec),
                    "--authorize-boot-b-flash",
                ],
                run_cmd=forbid_cmd,
                env={},
            )
            self.assertEqual(rc1, 2, err1)
            self.assertIn("REHEARSAL_SHA256_MISMATCH", err1)

            # Wrong slice_offset in receipt
            bad_off_rec = out / "bad-off.json"
            self._write_valid_receipt(bad_off_rec, offset=self.slice_offset + 4096)
            rc2, _, err2 = self._run_cli(
                [
                    "flash-fastbootd", *self._common_args(),
                    "--out", str(out),
                    "--rehearsal-receipt", str(bad_off_rec),
                    "--authorize-boot-b-flash",
                ],
                run_cmd=forbid_cmd,
                env={},
            )
            self.assertEqual(rc2, 2, err2)
            self.assertIn("REHEARSAL_SLICE_OFFSET_MISMATCH", err2)

            # Receipt marked oneshot_cleared_verified=False
            bad_clr_rec = out / "bad-clr.json"
            self._write_valid_receipt(bad_clr_rec, cleared=False)
            rc3, _, err3 = self._run_cli(
                [
                    "flash-fastbootd", *self._common_args(),
                    "--out", str(out),
                    "--rehearsal-receipt", str(bad_clr_rec),
                    "--authorize-boot-b-flash",
                ],
                run_cmd=forbid_cmd,
                env={},
            )
            self.assertEqual(rc3, 2, err3)

    def test_04_flash_refused_when_not_userspace_fastbootd(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rollout-t04-") as td:
            out = Path(td) / "fl"
            rec_path = out / "rehearsal-receipt.json"
            self._write_valid_receipt(rec_path)
            calls: list[list[str]] = []

            def fake_run(cmd, *, timeout=120.0, env=None):
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                joined = " ".join(cmd)
                if "boot_b" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.m3_sha}  -\n", stderr="")
                if "boot_a" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.boot_a_sha}  -\n", stderr="")
                if "recovery_b" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.recovery_b_sha}  -\n", stderr="")
                if cmd[-2:] == ["adb", "devices"] or (cmd[0] == "adb" and cmd[1] == "devices"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="List of devices attached\nDEV0001\tdevice\n", stderr="")
                if "reboot" in cmd and "fastboot" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "getvar" in cmd and "is-userspace" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="is-userspace: no\nFinished.\n")
                raise AssertionError(f"must NEVER flash when is-userspace != yes: {cmd}")

            rc, _, err = self._run_cli(
                [
                    "flash-fastbootd", *self._common_args(),
                    "--out", str(out),
                    "--rehearsal-receipt", str(rec_path),
                    "--authorize-boot-b-flash",
                    "--poll-interval-s", "0.01",
                ],
                run_cmd=fake_run,
                sleep=lambda _: None,
                env={},
            )
            self.assertEqual(rc, 2, err)
            self.assertIn("FASTBOOTD_USERSPACE_REQUIRED", err)
            self.assertFalse(any("flash" in c for c in calls))

    def test_05_non_boot_b_partition_and_destructive_verbs_hard_blocked(self) -> None:
        # Allowed commands
        for ok_cmd in (
            ["devices"],
            ["getvar", "is-userspace"],
            ["flash", "boot_b", "/tmp/cand.img"],
            ["set_active", "b"],
            ["reboot"],
        ):
            self.mod.validate_flash_fastboot_command(ok_cmd)

        # Forbidden partitions & verbs must raise PermissionError
        for bad_cmd in (
            ["flash", "boot_a", "/tmp/cand.img"],
            ["flash", "recovery_a", "/tmp/cand.img"],
            ["flash", "recovery_b", "/tmp/cand.img"],
            ["flash", "userdata", "/tmp/cand.img"],
            ["flash", "super", "/tmp/cand.img"],
            ["flash", "gpt", "/tmp/cand.img"],
            ["flash", "vbmeta_b", "/tmp/cand.img"],
            ["set_active", "a"],
            ["erase", "boot_b"],
            ["format", "userdata"],
            ["flashall"],
            ["update", "/tmp/ota.zip"],
            ["oem", "edl"],
            ["flashing", "lock"],
            ["reboot", "bootloader"],
        ):
            with self.assertRaises(PermissionError, msg=f"failed to block {bad_cmd}"):
                self.mod.validate_flash_fastboot_command(bad_cmd)

        # RAM rehearsal validator must block flash completely
        self.mod.validate_ram_boot_fastboot_command(["boot", "/tmp/cand.img"])
        with self.assertRaises(PermissionError):
            self.mod.validate_ram_boot_fastboot_command(["flash", "boot_b", "/tmp/cand.img"])

    def test_06_rehearse_ram_pass_drift_no_fastboot_and_not_cleared(self) -> None:
        # Subcase A: full PASS writes rehearsal-receipt.json
        with tempfile.TemporaryDirectory(prefix="rollout-t06a-") as td:
            out = Path(td) / "reh-pass"
            armed_sha_box: list[str] = []
            dd_reads = 0

            def fake_run_pass(cmd, *, timeout=120.0, env=None):
                nonlocal dd_reads
                self.assertGreater(timeout, 0)
                joined = " ".join(cmd)
                if "esp-sync.py" in joined:
                    esp_p = Path(cmd[cmd.index("--img") + 1])
                    raw_esp = esp_p.read_bytes()
                    armed_sha_box.append(hashlib.sha256(raw_esp[4096:8192]).hexdigest())
                    sha = hashlib.sha256(raw_esp).hexdigest()
                    sz = len(raw_esp)
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
                        "ok": True,
                        "mode": "sync",
                        "storage_backend": "pinned-raw",
                        "pinned": True,
                        "local_sha256": sha,
                        "remote_sha256": sha,
                        "userdata_phys_offset_bytes": self.slice_offset,
                        "userdata_length_bytes": sz,
                        "pinalloc_after": {
                            "exists": True, "pin": 1, "size": sz,
                            "extents": [{"logical": 0, "physical": self.slice_offset, "length": sz, "flags": 0}],
                        },
                    }), stderr="")
                if "pinalloc" in joined and " map " in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        stdout=f"pin=1 size={self.slice_length}\nEXT 0 {self.slice_offset} {self.slice_length} 0\n",
                        stderr="",
                    )
                if "dd if=/dev/block/by-name/userdata" in joined and "sha256sum" in joined:
                    dd_reads += 1
                    # 1st read: pre-boot armed ZIZ1SHOT; 2nd read: post-return all-zero!
                    sha_out = armed_sha_box[0] if dd_reads == 1 else self.esp_boot.ZERO_4K_SHA256
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{sha_out}  -\n", stderr="")
                if "usbkick.sh" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="remembered\n", stderr="")
                if "usb-attach.py" in joined:
                    self.assertEqual((env or {}).get("ZIZHAN_BOOT_NO_RETRY"), "1")
                    return subprocess.CompletedProcess(cmd, 0, stdout="FASTBOOT_READY\n", stderr="")
                if cmd[0] == "fastboot" and cmd[1] == "boot":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="Booting OKAY\n")
                if "zctl.py" in joined and "wait-boot" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"ok": True, "host": "10.0.0.2", "port": 8089}), stderr="")
                if "zctl.py" in joined and "health" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="OK Crashes: 0\n", stderr="")
                if "zctl.py" in joined and "log" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=CLEAN_KLOG, stderr="")
                if "zctl.py" in joined and "reboot" in joined and "android" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="rebooting\n", stderr="")
                if "wait-android.py" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ANDROID_ONLINE\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc, stdout, err = self._run_cli(
                ["rehearse-ram", *self._common_args(), "--out", str(out), "--allow-small-adt", "--fat-size-mib", "256"],
                run_cmd=fake_run_pass,
                env={},
            )
            self.assertEqual(rc, 0, err)
            doc = json.loads(stdout)
            self.assertEqual(doc["status"], "PASS")
            self.assertTrue(doc["receipt_written"])
            rec = json.loads((out / "rehearsal-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(rec["rehearsal_verdict"], "PASS")
            self.assertEqual(rec["candidate_sha256"], self.candidate_sha)
            self.assertEqual(rec["slice_offset"], self.slice_offset)
            self.assertTrue(rec["oneshot_cleared_verified"])

        # Subcase B: Clear-Before-Jump FAILED (post-return still armed, NOT zero!) -> FAIL & NO receipt
        with tempfile.TemporaryDirectory(prefix="rollout-t06b-") as td:
            out = Path(td) / "reh-dirty"
            armed_sha_box2: list[str] = []
            cleared_called = False

            def fake_run_not_cleared(cmd, *, timeout=120.0, env=None):
                nonlocal cleared_called
                joined = " ".join(cmd)
                if "esp-sync.py" in joined:
                    esp_p = Path(cmd[cmd.index("--img") + 1])
                    raw_esp = esp_p.read_bytes()
                    armed_sha_box2.append(hashlib.sha256(raw_esp[4096:8192]).hexdigest())
                    sha = hashlib.sha256(raw_esp).hexdigest()
                    sz = len(raw_esp)
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
                        "ok": True, "mode": "sync", "storage_backend": "pinned-raw", "pinned": True,
                        "local_sha256": sha, "remote_sha256": sha,
                        "userdata_phys_offset_bytes": self.slice_offset, "userdata_length_bytes": sz,
                    }), stderr="")
                if "pinalloc" in joined and " map " in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        stdout=f"pin=1 size={self.slice_length}\nEXT 0 {self.slice_offset} {self.slice_length} 0\n",
                        stderr="",
                    )
                if "dd if=/dev/block/by-name/userdata" in joined and "sha256sum" in joined:
                    # Return non-zero armed SHA BOTH before AND after reboot -> Clear-Before-Jump FAILED!
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{armed_sha_box2[0]}  -\n", stderr="")
                if "esp-boot.py" in joined and "clear-oneshot" in joined:
                    cleared_called = True
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "PASS"}), stderr="")
                if "usbkick.sh" in joined or "usb-attach.py" in joined or (cmd[0] == "fastboot" and cmd[1] == "boot"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")
                if "zctl.py" in joined and "wait-boot" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"ok": True, "host": "10.0.0.2"}), stderr="")
                if "zctl.py" in joined and "health" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="OK Crashes: 0\n", stderr="")
                if "zctl.py" in joined and "log" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=CLEAN_KLOG, stderr="")
                if "zctl.py" in joined and "reboot" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")
                if "wait-android.py" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ANDROID_ONLINE\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc_d, _, err_d = self._run_cli(
                ["rehearse-ram", *self._common_args(), "--out", str(out), "--allow-small-adt"],
                run_cmd=fake_run_not_cleared,
                env={},
            )
            self.assertEqual(rc_d, 1)
            self.assertIn("CLEAR_BEFORE_JUMP_FAILED", err_d)
            self.assertTrue(cleared_called)
            self.assertFalse((out / "rehearsal-receipt.json").exists())

        # Subcase C: Offset drift -> rc=3, clears ZIZ1SHOT, never touches usb-attach/fastboot
        with tempfile.TemporaryDirectory(prefix="rollout-t06c-") as td:
            out = Path(td) / "reh-drift"
            cleared_on_drift = False

            def fake_run_drift(cmd, *, timeout=120.0, env=None):
                nonlocal cleared_on_drift
                joined = " ".join(cmd)
                if "esp-sync.py" in joined:
                    esp_p = Path(cmd[cmd.index("--img") + 1])
                    raw_esp = esp_p.read_bytes()
                    sha = hashlib.sha256(raw_esp).hexdigest()
                    sz = len(raw_esp)
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
                        "ok": True, "mode": "sync", "storage_backend": "pinned-raw", "pinned": True,
                        "local_sha256": sha, "remote_sha256": sha,
                        "userdata_phys_offset_bytes": self.slice_offset + 4096, "userdata_length_bytes": sz,
                    }), stderr="")
                if "esp-boot.py" in joined and "clear-oneshot" in joined:
                    cleared_on_drift = True
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "PASS"}), stderr="")
                raise AssertionError(f"must not proceed after offset drift: {cmd}")

            rc_dr, _, _ = self._run_cli(
                ["rehearse-ram", *self._common_args(), "--out", str(out), "--allow-small-adt"],
                run_cmd=fake_run_drift,
                env={},
            )
            self.assertEqual(rc_dr, 3)
            self.assertTrue(cleared_on_drift)
            self.assertFalse((out / "rehearsal-receipt.json").exists())

        # Subcase D: NO_FASTBOOT on usb-attach -> zero-retry abort, clears ZIZ1SHOT after Android returns, NO receipt
        with tempfile.TemporaryDirectory(prefix="rollout-t06d-") as td:
            out = Path(td) / "reh-nofb"
            armed_sha_box4: list[str] = []
            usb_attach_calls = 0
            cleared_nofb = False

            def fake_run_nofb(cmd, *, timeout=120.0, env=None):
                nonlocal usb_attach_calls, cleared_nofb
                joined = " ".join(cmd)
                if "esp-sync.py" in joined:
                    esp_p = Path(cmd[cmd.index("--img") + 1])
                    raw_esp = esp_p.read_bytes()
                    armed_sha_box4.append(hashlib.sha256(raw_esp[4096:8192]).hexdigest())
                    sha = hashlib.sha256(raw_esp).hexdigest()
                    sz = len(raw_esp)
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
                        "ok": True, "mode": "sync", "storage_backend": "pinned-raw", "pinned": True,
                        "local_sha256": sha, "remote_sha256": sha,
                        "userdata_phys_offset_bytes": self.slice_offset, "userdata_length_bytes": sz,
                    }), stderr="")
                if "pinalloc" in joined and " map " in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        stdout=f"pin=1 size={self.slice_length}\nEXT 0 {self.slice_offset} {self.slice_length} 0\n",
                        stderr="",
                    )
                if "dd if=/dev/block/by-name/userdata" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{armed_sha_box4[0]}  -\n", stderr="")
                if "usbkick.sh" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")
                if "usb-attach.py" in joined:
                    usb_attach_calls += 1
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="NO_FASTBOOT\n")
                if "wait-android.py" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ANDROID_ONLINE\n", stderr="")
                if "esp-boot.py" in joined and "clear-oneshot" in joined:
                    cleared_nofb = True
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "PASS"}), stderr="")
                raise AssertionError(f"must not call fastboot after NO_FASTBOOT: {cmd}")

            rc_nf, stdout_nf, _ = self._run_cli(
                ["rehearse-ram", *self._common_args(), "--out", str(out), "--allow-small-adt"],
                run_cmd=fake_run_nofb,
                env={},
            )
            self.assertEqual(rc_nf, 1)
            self.assertEqual(usb_attach_calls, 1)
            self.assertTrue(cleared_nofb)
            self.assertEqual(json.loads(stdout_nf)["status"], "NO_FASTBOOT")
            self.assertFalse((out / "rehearsal-receipt.json").exists())

    def test_07_flash_fastbootd_pass_and_auto_rollback_on_mismatch(self) -> None:
        # Subcase A: full PASS
        with tempfile.TemporaryDirectory(prefix="rollout-t07a-") as td:
            out = Path(td) / "fl-pass"
            rec_path = out / "rehearsal-receipt.json"
            self._write_valid_receipt(rec_path)
            flashed = False
            calls: list[list[str]] = []

            def fake_run_flash_pass(cmd, *, timeout=120.0, env=None):
                nonlocal flashed
                calls.append(list(cmd))
                joined = " ".join(cmd)
                if "boot_b" in joined and "sha256sum" in joined:
                    h = self.candidate_sha if flashed else self.m3_sha
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{h}  -\n", stderr="")
                if "boot_a" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.boot_a_sha}  -\n", stderr="")
                if "recovery_b" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.recovery_b_sha}  -\n", stderr="")
                if cmd[0] == "adb" and cmd[1] == "devices":
                    return subprocess.CompletedProcess(cmd, 0, stdout="List of devices attached\nDEV0001\tdevice\n", stderr="")
                if "reboot" in cmd and "fastboot" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "getvar" in cmd and "is-userspace" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="is-userspace: yes\n")
                if "getvar" in cmd and "product" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="product: zizhan\n")
                if "getvar" in cmd and "current-slot" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="current-slot: b\n")
                if cmd[0] == "fastboot" and cmd[1] == "flash":
                    self.assertEqual(cmd[2], "boot_b")
                    flashed = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="Finished.\n")
                if cmd[0] == "fastboot" and cmd[1] in ("set_active", "reboot"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="OKAY\n")
                if "wait-android.py" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ANDROID_ONLINE\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc, stdout, err = self._run_cli(
                [
                    "flash-fastbootd", *self._common_args(),
                    "--out", str(out),
                    "--rehearsal-receipt", str(rec_path),
                    "--authorize-boot-b-flash",
                    "--poll-interval-s", "0.01",
                ],
                run_cmd=fake_run_flash_pass,
                sleep=lambda _: None,
                env={},
            )
            self.assertEqual(rc, 0, err)
            doc = json.loads(stdout)
            self.assertEqual(doc["status"], "PASS")
            self.assertTrue(doc["boot_b_readback_verified"])
            self.assertTrue(doc["boot_a_unchanged_verified"])
            self.assertTrue(doc["recovery_b_unchanged_verified"])
            self.assertEqual(doc["flashed_partition"], "boot_b")

        # Subcase B: post-flash boot_b mismatch triggers automatic fastbootd rollback
        with tempfile.TemporaryDirectory(prefix="rollout-t07b-") as td:
            out = Path(td) / "fl-rb"
            rec_path = out / "rehearsal-receipt.json"
            self._write_valid_receipt(rec_path)
            flash_targets: list[str] = []
            boot_b_state = self.m3_sha

            def fake_run_mismatch(cmd, *, timeout=120.0, env=None):
                nonlocal boot_b_state
                joined = " ".join(cmd)
                if "boot_b" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{boot_b_state}  -\n", stderr="")
                if "boot_a" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.boot_a_sha}  -\n", stderr="")
                if "recovery_b" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.recovery_b_sha}  -\n", stderr="")
                if cmd[0] == "adb" and cmd[1] == "devices":
                    return subprocess.CompletedProcess(cmd, 0, stdout="List of devices attached\nDEV0001\tdevice\n", stderr="")
                if "reboot" in cmd and "fastboot" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "getvar" in cmd and "is-userspace" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="is-userspace: yes\n")
                if "getvar" in cmd and "product" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="product: zizhan\n")
                if "getvar" in cmd and "current-slot" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="current-slot: b\n")
                if cmd[0] == "fastboot" and cmd[1] == "flash":
                    self.assertEqual(cmd[2], "boot_b")
                    flash_targets.append(Path(cmd[3]).name)
                    boot_b_state = ("dead" * 16) if len(flash_targets) == 1 else self.m3_sha
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="OKAY\n")
                if cmd[0] == "fastboot" and cmd[1] in ("set_active", "reboot"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="OKAY\n")
                if "wait-android.py" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ANDROID_ONLINE\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc_rb, stdout_rb, _ = self._run_cli(
                [
                    "flash-fastbootd", *self._common_args(),
                    "--out", str(out),
                    "--rehearsal-receipt", str(rec_path),
                    "--authorize-boot-b-flash",
                    "--poll-interval-s", "0.01",
                ],
                run_cmd=fake_run_mismatch,
                sleep=lambda _: None,
                env={},
            )
            self.assertEqual(rc_rb, 1)
            doc_rb = json.loads(stdout_rb)
            self.assertTrue(doc_rb["rollback_performed"])
            self.assertTrue(doc_rb["rollback"]["restored_ok"])
            self.assertEqual(flash_targets, ["m4-esp-aprime-handoff-candidate.img", "pong-xnu-aprime.img"])

    def test_08_verify_post_flash_three_steps_pass(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rollout-t08-") as td:
            out = Path(td) / "verify"
            now = [1000.0]

            def fake_clock() -> float:
                return now[0]

            def fake_run_verify(cmd, *, timeout=120.0, env=None):
                self.assertGreater(timeout, 0)
                joined = " ".join(cmd)
                if "pinalloc" in joined and " map " in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        stdout=f"pin=1 size={self.slice_length}\nEXT 0 {self.slice_offset} {self.slice_length} 0\n",
                        stderr="",
                    )
                if "dd if=/dev/block/by-name/userdata" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.esp_boot.ZERO_4K_SHA256}  -\n", stderr="")
                if "lan-rescue.py" in joined and "reboot" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}\n', stderr="")
                if "wait-android.py" in joined:
                    now[0] += 62.0  # Simulate 62s hands-free 10s-menu auto-boot into stock Android
                    return subprocess.CompletedProcess(cmd, 0, stdout="ANDROID_ONLINE\n", stderr="")
                if "lan-rescue.py" in joined and "status" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"ok": True, "status": {"uptime_s": 48}}), stderr="")
                if cmd[0] == "adb" and cmd[1] == "devices":
                    return subprocess.CompletedProcess(cmd, 0, stdout="List of devices attached\nDEV0001\tdevice\n", stderr="")
                if "esp-boot.py" in joined and " boot " in joined:
                    now[0] += 35.0
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
                        "status": "PASS", "zero_abl_fastboot": True, "debugd_host": "10.0.0.2",
                    }), stderr="")
                if "zctl.py" in joined and "health" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="OK Crashes: 0\n", stderr="")
                if "zctl.py" in joined and "log" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=CLEAN_KLOG, stderr="")
                if "esp-boot.py" in joined and "return-android" in joined:
                    now[0] += 55.0
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
                        "status": "PASS", "zero_abl_return": True,
                    }), stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc, stdout, err = self._run_cli(
                ["verify-post-flash", *self._common_args(), "--out", str(out)],
                run_cmd=fake_run_verify,
                clock=fake_clock,
                env={},
            )
            self.assertEqual(rc, 0, err)
            doc = json.loads(stdout)
            self.assertEqual(doc["verdict"], "PASS")
            self.assertTrue(doc["steps"]["step1_default_android_10s_menu"]["ok"])
            self.assertTrue(doc["steps"]["step2_esp_oneshot_ipados"]["ok"])
            self.assertTrue(doc["steps"]["step3_zctl_return_android"]["ok"])
            self.assertTrue((out / "rollout-summary.json").is_file())

    def test_09_rehearse_ram_pre_synced_esp_zero_bulk_usb(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rollout-t09-") as td:
            tdp = Path(td)
            out = tdp / "reh-presynced"
            pre_esp = tdp / "pre-esp.img"
            payload = self.esp_boot.extract_candidate_payload(
                self.silent_img, tdp / "ext", stage2_boot_efi=None, label="t09"
            )
            gate = self.esp_boot.validate_candidate_gate(payload, allow_attended=False, env={})
            self.esp_boot.stage_and_pack_esp(
                payload, gate, pre_esp, tdp / "stage", fat_size_mib=256, timeout_s=1, allow_small_adt=True
            )
            pre_esp_sha = hashlib.sha256(pre_esp.read_bytes()).hexdigest()
            armed_4k_sha = hashlib.sha256(self.esp_boot.build_esp_oneshot_block(sequence=77)).hexdigest()
            reads_4k = 0

            def fake_run_presynced(cmd, *, timeout=120.0, env=None):
                nonlocal reads_4k
                joined = " ".join(cmd)
                if "esp-sync.py" in joined:
                    raise AssertionError("pre-synced-esp mode must NOT invoke bulk esp-sync.py")
                if "pinalloc" in joined and " map " in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0,
                        stdout=f"pin=1 size={self.slice_length}\nEXT 0 {self.slice_offset} {self.slice_length} 0\n",
                        stderr="",
                    )
                if "bs=1048576" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{pre_esp_sha}  -\n", stderr="")
                if "base64 -d" in joined and "conv=notrunc,fsync" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "bs=4096" in joined and "sha256sum" in joined:
                    reads_4k += 1
                    h = armed_4k_sha if reads_4k == 1 else self.esp_boot.ZERO_4K_SHA256
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{h}  -\n", stderr="")
                if "usbkick.sh" in joined or "usb-attach.py" in joined or (cmd[0] == "fastboot" and cmd[1] == "boot"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")
                if "zctl.py" in joined and "wait-boot" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"ok": True, "host": "10.0.0.2"}), stderr="")
                if "zctl.py" in joined and "health" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="OK Crashes: 0\n", stderr="")
                if "zctl.py" in joined and "log" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=CLEAN_KLOG, stderr="")
                if "zctl.py" in joined and "reboot" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")
                if "wait-android.py" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ANDROID_ONLINE\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc, stdout, err = self._run_cli(
                [
                    "rehearse-ram", *self._common_args(), "--out", str(out),
                    "--pre-synced-esp", str(pre_esp), "--oneshot-sequence", "77",
                ],
                run_cmd=fake_run_presynced,
                env={},
            )
            self.assertEqual(rc, 0, err)
            doc = json.loads(stdout)
            self.assertEqual(doc["status"], "PASS")
            self.assertEqual(doc["esp_stage"]["mode"], "pre-synced-esp-4k-arm")
            self.assertLess(doc["esp_stage"]["usb_payload_b64_bytes"], 200)
            self.assertTrue((out / "rehearsal-receipt.json").is_file())

    def test_10_enter_fastbootd_survives_menu_and_boot_getvar_timeouts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rollout-t10-") as td:
            out = Path(td) / "fl-timeout-retry"
            rec_path = out / "rehearsal-receipt.json"
            self._write_valid_receipt(rec_path)
            flashed = False
            is_userspace_calls = 0
            now = [100.0]

            def fake_clock() -> float:
                return now[0]

            def fake_sleep(dt: float) -> None:
                now[0] += dt

            def fake_run_slow_fastbootd(cmd, *, timeout=120.0, env=None):
                nonlocal flashed, is_userspace_calls
                joined = " ".join(cmd)
                if "boot_b" in joined and "sha256sum" in joined:
                    h = self.candidate_sha if flashed else self.m3_sha
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{h}  -\n", stderr="")
                if "boot_a" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.boot_a_sha}  -\n", stderr="")
                if "recovery_b" in joined and "sha256sum" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.recovery_b_sha}  -\n", stderr="")
                if cmd[0] == "adb" and cmd[1] == "devices":
                    return subprocess.CompletedProcess(cmd, 0, stdout="List of devices attached\nDEV0001\tdevice\n", stderr="")
                if "reboot" in cmd and "fastboot" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                if "getvar" in cmd and "is-userspace" in cmd:
                    is_userspace_calls += 1
                    # Simulate 7 x 4s `< waiting for any device >` timeouts (~28s boot_b menu + recovery_b init)
                    if is_userspace_calls <= 7:
                        now[0] += float(timeout)
                        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="is-userspace: yes\n")
                if "getvar" in cmd and "product" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="product: zizhan\n")
                if "getvar" in cmd and "current-slot" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="current-slot: b\n")
                if cmd[0] == "fastboot" and cmd[1] == "flash":
                    flashed = True
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="Finished.\n")
                if cmd[0] == "fastboot" and cmd[1] in ("set_active", "reboot"):
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="OKAY\n")
                if "wait-android.py" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ANDROID_ONLINE\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc, stdout, err = self._run_cli(
                [
                    "flash-fastbootd", *self._common_args(),
                    "--out", str(out),
                    "--rehearsal-receipt", str(rec_path),
                    "--authorize-boot-b-flash",
                ],
                run_cmd=fake_run_slow_fastbootd,
                clock=fake_clock,
                sleep=fake_sleep,
                env={},
            )
            self.assertEqual(rc, 0, err)
            doc = json.loads(stdout)
            self.assertEqual(doc["status"], "PASS")
            self.assertEqual(doc["fastbootd"]["poll_attempts"], 8)
            self.assertTrue(doc["boot_b_readback_verified"])


if __name__ == "__main__":
    unittest.main()
