#!/usr/bin/env python3
"""Host unit tests for DU-803 / DU-806 tools/zizhan/mac/build-m4-dualboot.py."""
import importlib.util
import pathlib
import struct
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/build-m4-dualboot.py"

spec = importlib.util.spec_from_file_location("build_m4_dualboot", MOD_PATH)
assert spec and spec.loader
m4 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m4)


def make_boot_v4(kernel_size: int, ramdisk_size: int = 0, header_ver: int = 4) -> bytes:
    hdr = bytearray(4096)
    hdr[0:8] = b"ANDROID!"
    struct.pack_into("<4I", hdr, 8, kernel_size, ramdisk_size, 0, 1584)
    struct.pack_into("<I", hdr, 40, header_ver)
    return bytes(hdr) + b"\x00" * ((kernel_size + 4095) // 4096 * 4096)


def make_fake_pe_arm64() -> bytes:
    buf = bytearray(0x200)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0xAA64)
    return bytes(buf)


class BuildM4DualbootTest(unittest.TestCase):
    def test_valid_route1_stage_and_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            shell = tdp / "shell.img"
            shell.write_bytes(make_boot_v4(1893400, 0))
            menu = tdp / "ZizhanMenu.efi"
            menu.write_bytes(make_fake_pe_arm64())
            out = tdp / "out"
            res = m4.stage_route1_recovery(shell, out, menu)
            self.assertTrue(res["zero_partition_write_enforced"])
            self.assertTrue(res["uefi_shell"]["abl_recovery_mode_eligible"])
            self.assertEqual(res["uefi_shell"]["ramdisk_size"], 0)
            self.assertEqual(res["menu_efi"]["machine"], "0xaa64")
            self.assertTrue((out / "m4-route1-recovery-rehearsal.img").is_file())
            self.assertTrue((out / "m4-route1-manifest.json").is_file())

    def test_rejects_zero_kernel_size_and_bad_header(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            z = tdp / "zero.img"
            z.write_bytes(make_boot_v4(0, 0))
            with self.assertRaises(ValueError):
                m4.inspect_boot_v4(z, m4.RECOVERY_B_MAX_BYTES, require_kernel=True)

            v3 = tdp / "v3.img"
            v3.write_bytes(make_boot_v4(4096, 0, header_ver=3))
            with self.assertRaises(ValueError):
                m4.inspect_boot_v4(v3, m4.RECOVERY_B_MAX_BYTES, require_kernel=True)

    def test_stage_route2_inverted_patches_offsets_and_preserves_ramdisk(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # Synthetic BootShimInverted.bin with ARMd header + 64-bit sentinel table
            shim = bytearray(512)
            shim[56:60] = b"ARMd"
            shim[256:256 + 32] = m4.SHIM_SENTINEL
            shim_p = tdp / "BootShimInverted.bin"
            shim_p.write_bytes(bytes(shim))

            fd_p = tdp / "UEFI.fd"
            fd_p.write_bytes(b"\x55" * m4.UEFI_FD_SIZE)

            dtb_p = tdp / "zizhan.dtb"
            dtb_p.write_bytes(b"\xd0\x0d\xfe\xed" + struct.pack(">I", 128) + b"\x00" * 120)

            # Synthetic stock boot_b v4 with ARM64 Linux kernel + ramdisk
            kern = bytearray(8192)
            kern[0:2] = b"MZ"
            kern[56:60] = b"ARMd"
            ramdisk = b"RAMDISK_STOCK_PAYLOAD" + b"\x00" * (4096 - 21)
            hdr = bytearray(4096)
            hdr[0:8] = b"ANDROID!"
            struct.pack_into("<4I", hdr, 8, len(kern), len(ramdisk), 0, 1584)
            struct.pack_into("<I", hdr, 40, 4)
            stock_p = tdp / "boot_b.stock.img"
            stock_p.write_bytes(bytes(hdr) + bytes(kern) + ramdisk)

            menu_p = tdp / "ZizhanMenu.efi"
            menu_p.write_bytes(make_fake_pe_arm64())

            out = tdp / "r2"
            res = m4.stage_route2_inverted(shim_p, fd_p, dtb_p, stock_p, out, menu_p)
            self.assertTrue(res["zero_partition_write_enforced"])
            self.assertEqual(res["pongfat_embedded_bytes"], 0)
            self.assertEqual(res["android_offset"] % m4.ANDROID_ALIGN, 0)
            self.assertEqual(res["rehearsal_image"]["ramdisk_size"], len(ramdisk))
            out_raw = (out / "m4-route2-inverted-ram-test.img").read_bytes()
            field = out_raw[4096:4096 + res["rehearsal_image"]["kernel_size"]]
            patched = struct.unpack_from("<6Q", field, 256)
            self.assertEqual(patched[0], res["android_offset"])
            self.assertEqual(patched[1], 0)
            self.assertEqual(patched[2], 0)
            self.assertEqual(patched[3], 0)
            self.assertEqual(patched[4], len(kern))
            self.assertEqual(field[res["android_offset"]:res["android_offset"] + 2], b"MZ")

            # verify-bundle succeeds on staged Route 2 + ZizhanMenu.efi + rollback stock boot
            vb = m4.verify_staged_bundle(out, stock_boot=stock_p, menu_efi=menu_p)
            self.assertTrue(vb["ok"])
            self.assertEqual(vb["route"], "route2")
            self.assertEqual(vb["rollback_stock_boot"]["ramdisk_size"], len(ramdisk))

            # Tampering with staged rehearsal image must fail SHA-256 verification
            img_p = out / "m4-route2-inverted-ram-test.img"
            tampered = bytearray(img_p.read_bytes())
            tampered[-1] ^= 0xFF
            img_p.write_bytes(bytes(tampered))
            with self.assertRaises(ValueError):
                m4.verify_staged_bundle(out, stock_boot=stock_p, menu_efi=menu_p)

    def test_rejects_truncated_v4_and_invalid_rollback_kernel(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # Header claims kernel_size=8192 + ramdisk_size=4096, but file stops after 1 page + 4096 B
            hdr = bytearray(4096)
            hdr[0:8] = b"ANDROID!"
            struct.pack_into("<4I", hdr, 8, 8192, 4096, 0, 1584)
            struct.pack_into("<I", hdr, 40, 4)
            trunc = tdp / "trunc.img"
            trunc.write_bytes(bytes(hdr) + b"\x00" * 4096)
            with self.assertRaises(ValueError):
                m4.inspect_boot_v4(trunc, m4.BOOT_B_MAX_BYTES, require_kernel=True)

            # Route 1 bundle verified cleanly, then rejected if rollback boot lacks MZ/ARMd
            shell = tdp / "shell.img"
            shell.write_bytes(make_boot_v4(8192, 0))
            menu = tdp / "ZizhanMenu.efi"
            menu.write_bytes(make_fake_pe_arm64())
            out = tdp / "r1"
            m4.stage_route1_recovery(shell, out, menu)
            vb = m4.verify_staged_bundle(out, menu_efi=menu)
            self.assertTrue(vb["ok"])
            self.assertEqual(vb["route"], "route1")

            bad_stock = tdp / "bad_stock.img"
            bad_stock.write_bytes(make_boot_v4(8192, 0))
            with self.assertRaises(ValueError):
                m4.verify_staged_bundle(out, stock_boot=bad_stock, menu_efi=menu)


if __name__ == "__main__":
    unittest.main()
