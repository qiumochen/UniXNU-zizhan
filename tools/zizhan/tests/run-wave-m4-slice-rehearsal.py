#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host unit tests for tools/zizhan/mac/run-wave-m4-slice-rehearsal.py (UAT-11)."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-m4-slice-rehearsal.py"
ESP_STAGE_PATH = ROOT / "tools/zizhan/mac/zizhan-esp-stage.py"
SHELL_MOD_PATH = ROOT / "tools/zizhan/mac/build-m4-slice-shell.py"


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_fake_macho64(size: int = 8192) -> bytes:
    return b"\xcf\xfa\xed\xfe" + bytes(size - 4)


def _make_fake_pe32plus_arm64(subsystem: int = 10, size: int = 4096) -> bytes:
    buf = bytearray(size)
    buf[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", buf, 0x3C, pe_off)
    buf[pe_off : pe_off + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_off + 4, 0xAA64)  # ARM64
    struct.pack_into("<H", buf, pe_off + 20, 0xF0)  # OptionalHeader size
    struct.pack_into("<H", buf, pe_off + 24, 0x20B)  # PE32+
    struct.pack_into("<H", buf, pe_off + 24 + 68, subsystem)
    return bytes(buf)


def _make_fake_boot_v4_template(path: Path) -> Path:
    page = 4096
    kernel = b"UEFI" + bytes(page - 4)
    old_rd = b"OLDRD" + bytes(page - 5)
    hdr = bytearray(page)
    hdr[0:8] = b"ANDROID!"
    struct.pack_into("<4I", hdr, 8, len(kernel), len(old_rd), 0, 1584)
    struct.pack_into("<I", hdr, 40, 4)  # header_version=4
    struct.pack_into("<I", hdr, 1580, 0)  # signature_size=0
    path.write_bytes(bytes(hdr) + kernel + old_rd)
    return path


def _make_png(path: Path, width: int, height: int, rgb: tuple[int, int, int]) -> None:
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for _y in range(height):
        rows.append(0)
        rows.extend(bytes(rgb) * width)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(rows))) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def _build_test_esp_img(
    td: Path,
    *,
    name: str = "esp.img",
    include_boot_efi: bool = True,
    include_driver_efi: bool = True,
    cand_args: str = "-v cpus=8 pong_autoreset=420 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1",
    kg_args: str = "-v cpus=8 pong_autoreset=420 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1",
    attended: bool = False,
) -> tuple[Path, Path, Path]:
    esp_stage = _load_mod(ESP_STAGE_PATH, "test_m4_esp_stage")
    in_dir = td / f"in-{name}"
    in_dir.mkdir(parents=True, exist_ok=True)
    k1 = in_dir / "k1.macho"
    k2 = in_dir / "k2.macho"
    a1 = in_dir / "k1.adt"
    a2 = in_dir / "k2.adt"
    k1.write_bytes(_make_fake_macho64(8192))
    k2.write_bytes(_make_fake_macho64(8192))
    a1.write_bytes(b"ADT1" * 1024)
    a2.write_bytes(b"ADT2" * 1024)

    boot_efi = in_dir / "UniXNU.efi"
    boot_efi.write_bytes(_make_fake_pe32plus_arm64(subsystem=10))
    drv_efi = in_dir / "DarwinBoot24.efi"
    drv_efi.write_bytes(_make_fake_pe32plus_arm64(subsystem=11))
    chain_efi = in_dir / "ZizhanSliceChain.efi"
    chain_efi.write_bytes(_make_fake_pe32plus_arm64(subsystem=10))

    stage_dir = td / f"stage-{name}"
    esp_img = td / name
    esp_stage.stage_esp_tree(
        output_dir=stage_dir,
        kernel_path=k1,
        adt_path=a1,
        boot_args=cand_args,
        known_good_kernel=k2,
        known_good_adt=a2,
        known_good_args=kg_args,
        attended=attended,
        allow_small_adt=True,
        strict_macho=True,
        stage2_boot_efi=boot_efi if include_boot_efi else None,
        stage2_driver_efi=drv_efi if include_driver_efi else None,
    )
    esp_stage.pack_fat32_esp_image(
        stage_dir,
        esp_img,
        fat_size_mib=36,
        strict_macho=True,
        verify_after_pack=True,
    )
    return esp_img, boot_efi, chain_efi


class TestRunWaveM4SliceRehearsal(unittest.TestCase):
    def test_hygiene_and_cli_defaults(self) -> None:
        src = MOD_PATH.read_text(encoding="utf-8")
        self.assertNotIn("/" + "Users/", src)
        self.assertIn("ZIZHAN_BOOT_NO_RETRY", src)
        self.assertIn("--pre-reset-dwc3", src)
        self.assertIn("return_to_android_from_ios", src)

        mod = _load_mod(MOD_PATH, "m4_rehearsal_cli")
        ap = mod.build_parser(Path("/nonexistent-src"))
        args = ap.parse_args(["--phase", "sync-and-build-shell", "--dry-run"])
        self.assertEqual(args.phase, "sync-and-build-shell")
        self.assertTrue(args.dry_run)
        self.assertEqual(args.min_cooldown_s, 2460)
        self.assertEqual(args.max_batt_temp_c, 36.0)

    def test_dry_run_passes_valid_stage2_esp_and_blocks_invalid_esps(self) -> None:
        mod = _load_mod(MOD_PATH, "m4_rehearsal_dry")
        with tempfile.TemporaryDirectory(prefix="zizhan-m4-test-") as td:
            td_p = Path(td)
            tpl = _make_fake_boot_v4_template(td_p / "zizhan-uefi.img")
            stock = td_p / "boot_b.stock.img"
            stock.write_bytes(b"STOCK")

            # 1) Valid self-contained Stage-2 dual-slot silent 8-core ESP passes --dry-run
            esp_ok, boot_efi, chain_efi = _build_test_esp_img(td_p, name="esp-ok.img")
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc, doc = mod.run_rehearsal(
                    esp_img=esp_ok,
                    boot_template=tpl,
                    out_dir=td_p / "out-dry",
                    stock_boot=stock,
                    dry_run=True,
                    stage1_boot_efi=boot_efi,
                    prebuilt_chainloader_efi=chain_efi,
                    src=td_p,
                )
            self.assertEqual(rc, 0)
            self.assertTrue(doc["ok"])
            self.assertFalse(doc["shell_dry_run"]["contains_xnu"])
            self.assertIn("DRY_RUN OK", buf.getvalue())

            # 2) Missing BOOTAA64.EFI -> rejected
            esp_no_boot, _, _ = _build_test_esp_img(td_p, name="esp-noboot.img", include_boot_efi=False)
            with self.assertRaisesRegex(ValueError, "BOOTAA64.EFI"):
                mod.verify_m4_stage2_esp_image(esp_no_boot)

            # 3) Missing DarwinBoot24.efi -> rejected
            esp_no_drv, _, _ = _build_test_esp_img(td_p, name="esp-nodrv.img", include_driver_efi=False)
            with self.assertRaisesRegex(ValueError, "DarwinBoot24.efi"):
                mod.verify_m4_stage2_esp_image(esp_no_drv)

            # 4) Attended / audible ESP -> rejected
            esp_att, _, _ = _build_test_esp_img(
                td_p,
                name="esp-att.img",
                cand_args="-v cpus=8 pong_autoreset=420 zizhan_audio_attended=1 zizhan_user_present=1",
                kg_args="-v cpus=8 pong_autoreset=420 zizhan_audio_attended=1 zizhan_user_present=1",
                attended=True,
            )
            with self.assertRaisesRegex(ValueError, "attended"):
                mod.verify_m4_stage2_esp_image(esp_att)

            # 5) Non-8-core ESP (cpus=4) -> rejected
            esp_4cpu, _, _ = _build_test_esp_img(
                td_p,
                name="esp-4cpu.img",
                cand_args="-v cpus=4 pong_autoreset=420 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            )
            with self.assertRaisesRegex(ValueError, "cpus=8"):
                mod.verify_m4_stage2_esp_image(esp_4cpu)

            # 6) Out-of-bounds pong_autoreset (120 < 180) -> rejected
            esp_ar, _, _ = _build_test_esp_img(
                td_p,
                name="esp-ar.img",
                cand_args="-v cpus=8 pong_autoreset=120 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            )
            with self.assertRaisesRegex(ValueError, "pong_autoreset"):
                mod.verify_m4_stage2_esp_image(esp_ar)

    def test_two_phase_sync_then_boot_prebuilt_shell_end_to_end(self) -> None:
        mod = _load_mod(MOD_PATH, "m4_rehearsal_2phase")
        with tempfile.TemporaryDirectory(prefix="zizhan-m4-2p-") as td:
            td_p = Path(td)
            tpl = _make_fake_boot_v4_template(td_p / "zizhan-uefi.img")
            stock = td_p / "boot_b.stock.img"
            stock.write_bytes(b"STOCK")
            out_dir = td_p / "wave-out"
            esp_ok, boot_efi, chain_efi = _build_test_esp_img(td_p, name="esp-2p.img")

            cmds_seen: list[list[str]] = []
            healthy_klog = (
                "Darwin Kernel Version 24.6.0: arm64\n"
                "Pong RAM: 11 owned banks, 10207 MiB managed\n"
                "ArmCpu: start boot CPU\n"
                "ArmCpu: CPU 7 first boot completed\n"
                "Pong init: Darwin24 board HAL view result=0 errno=0\n"
                "ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
            )

            def _run_cmd(cmd: list[str], *, env=None, timeout: float = 120.0):
                cmds_seen.append(list(cmd))
                joined = " ".join(cmd)
                if "lan-rescue.py" in joined and cmd[-1] == "status":
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"os": "android", "status": {"uptime_s": 2600, "batt_temp_dc": 312}}),
                        stderr="",
                    )
                if "lan-rescue.py" in joined and cmd[-1] == "reboot":
                    return SimpleNamespace(returncode=0, stdout='{"ok": true}\n', stderr="")
                if "esp-sync.py" in joined:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps(
                            {
                                "ok": True,
                                "storage_backend": "pinned-raw",
                                "writes_performed": True,
                                "created": False,
                                "userdata_phys_offset_bytes": 0x20000000,
                                "userdata_length_bytes": esp_ok.stat().st_size,
                                "changed_chunk_count": 3,
                                "local_sha256": "a" * 64,
                                "remote_sha256": "a" * 64,
                            }
                        ),
                        stderr="",
                    )
                if "usbkick.sh" in joined or "usb-attach.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="FASTBOOT_READY\n", stderr="")
                if cmd[0] == "fastboot" and cmd[1] == "boot":
                    return SimpleNamespace(returncode=0, stdout="Booting OKAY\n", stderr="")
                if "zizhan-crash-triage.py" in joined:
                    j_out = Path(cmd[cmd.index("--json") + 1])
                    j_out.write_text(
                        json.dumps({"crash_count": 0, "blocking_crash_count": 0, "telemetry_bg_crash_count": 0}),
                        encoding="utf-8",
                    )
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            # Phase 1: sync-and-build-shell -> syncs pinned-raw, builds kernel-less shell, issues 1 clean reboot
            rc1, sum1 = mod.run_rehearsal(
                esp_img=esp_ok,
                boot_template=tpl,
                out_dir=out_dir,
                stock_boot=stock,
                phase="sync-and-build-shell",
                stage1_boot_efi=boot_efi,
                prebuilt_chainloader_efi=chain_efi,
                src=td_p,
                run_cmd_fn=_run_cmd,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc1, 0, sum1)
            self.assertEqual(sum1["status"], "SYNC_AND_SHELL_READY")
            self.assertTrue(sum1["needs_cooldown"])
            self.assertEqual(sum1["post_sync_reboot_rc"], 0)
            self.assertFalse(sum1["shell"]["contains_xnu"])
            self.assertTrue((out_dir / "prebuilt-shell.json").is_file())
            self.assertTrue((out_dir / "summary.json").is_file())
            self.assertTrue(any("esp-sync.py" in " ".join(c) and "--storage-backend pinned-raw" in " ".join(c) for c in cmds_seen))

            # Phase 2: boot-prebuilt-shell -> zero esp-sync writes, boots shell, captures lock+home, doctor 0/13, triage 0, returns Android
            cmds_seen.clear()

            def _zctl(host: str, *zargs: str, timeout: float = 30.0):
                if zargs[0] == "shot":
                    _make_png(Path(zargs[zargs.index("-o") + 1]), 120, 108, (60, 110, 160))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if zargs[0] == "status":
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"uptime_ms": 42000, "batt_mv": 4250}), stderr="")
                if zargs[0] == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\n", stderr="")
                if zargs[0] == "log":
                    return SimpleNamespace(returncode=0, stdout=healthy_klog, stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            return_called = {"ok": False}

            def _ret_android(**kw):
                return_called["ok"] = True
                return {"return_android_ok": True, "return_via": "pure_ram_boot_b", "return_android_s": 25.0}

            rc2, sum2 = mod.run_rehearsal(
                esp_img=esp_ok,
                boot_template=tpl,
                out_dir=out_dir,
                stock_boot=stock,
                phase="boot-prebuilt-shell",
                dwell_s=0.0,
                src=td_p,
                run_cmd_fn=_run_cmd,
                discover_host_fn=lambda _d: "127.0.0.1",
                zctl_fn=_zctl,
                return_to_android_fn=_ret_android,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc2, 0, sum2)
            self.assertEqual(sum2["status"], "PASS")
            self.assertTrue(sum2["m4_verdict"]["ok"])
            self.assertEqual(sum2["m4_verdict"]["shots_ok"], 2)
            self.assertEqual(sum2["m4_verdict"]["redline_hits"], 0)
            self.assertEqual(sum2["m4_verdict"]["blocking_crash_count"], 0)
            self.assertTrue(return_called["ok"])
            self.assertFalse(any("esp-sync.py" in " ".join(c) for c in cmds_seen))
            self.assertTrue(any(c[0] == "fastboot" and c[1] == "boot" for c in cmds_seen))
            persisted = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["status"], "PASS")

    def test_no_fastboot_zero_retry_and_atomic_summary(self) -> None:
        mod = _load_mod(MOD_PATH, "m4_rehearsal_nofb")
        with tempfile.TemporaryDirectory(prefix="zizhan-m4-nofb-") as td:
            td_p = Path(td)
            tpl = _make_fake_boot_v4_template(td_p / "zizhan-uefi.img")
            stock = td_p / "boot_b.stock.img"
            stock.write_bytes(b"STOCK")
            out_dir = td_p / "wave-nofb"
            esp_ok, boot_efi, chain_efi = _build_test_esp_img(td_p, name="esp-nofb.img")

            # Prepare prebuilt shell first
            shell_info = mod.build_and_verify_slice_shell(
                boot_template=tpl,
                slice_offset=0x20000000,
                slice_length=esp_ok.stat().st_size,
                out_dir=out_dir / "shell",
                stage1_boot_efi=boot_efi,
                prebuilt_chainloader_efi=chain_efi,
            )
            mod._write_json_atomic(
                out_dir / "prebuilt-shell.json",
                {
                    "shell_img": shell_info["shell_img"],
                    "image_bytes": shell_info["image_bytes"],
                    "image_sha256": shell_info["image_sha256"],
                    "contains_xnu": False,
                },
            )

            usb_attach_calls = {"count": 0, "env_no_retry": None}
            fastboot_calls = {"count": 0}

            def _run_cmd(cmd: list[str], *, env=None, timeout: float = 120.0):
                joined = " ".join(cmd)
                if "lan-rescue.py" in joined and cmd[-1] == "status":
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"os": "android", "status": {"uptime_s": 3000, "batt_temp_dc": 295}}),
                        stderr="",
                    )
                if "usbkick.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if "usb-attach.py" in joined:
                    usb_attach_calls["count"] += 1
                    usb_attach_calls["env_no_retry"] = (env or {}).get("ZIZHAN_BOOT_NO_RETRY")
                    return SimpleNamespace(returncode=2, stdout="", stderr="NO_FASTBOOT: device did not enumerate")
                if cmd[0] == "fastboot":
                    fastboot_calls["count"] += 1
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            rc, summary = mod.run_rehearsal(
                esp_img=esp_ok,
                boot_template=tpl,
                out_dir=out_dir,
                stock_boot=stock,
                phase="boot-prebuilt-shell",
                src=td_p,
                run_cmd_fn=_run_cmd,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 1)
            self.assertEqual(usb_attach_calls["count"], 1)  # strictly zero retries
            self.assertEqual(usb_attach_calls["env_no_retry"], "1")
            self.assertEqual(fastboot_calls["count"], 0)
            self.assertEqual(summary["status"], "NO_FASTBOOT")
            self.assertTrue(summary["no_fastboot"])
            # Atomic summary.json persisted on disk
            saved = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "NO_FASTBOOT")
            self.assertEqual(saved["usb_attach_rc"], 2)


if __name__ == "__main__":
    unittest.main()
