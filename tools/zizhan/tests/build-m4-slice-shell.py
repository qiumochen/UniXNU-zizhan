#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host unit tests for ZizhanSliceChain.c and tools/zizhan/mac/build-m4-slice-shell.py."""
from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import tomllib
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[3]


def _load_mod(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


def _make_synthetic_boot_v4(kernel_bytes: bytes, ramdisk_bytes: bytes = b"", *, sig_size: int = 4096) -> bytes:
    page = lambda n: (n + 4095) & ~4095
    hdr = bytearray(4096)
    hdr[0:8] = b"ANDROID!"
    struct.pack_into("<4I", hdr, 8, len(kernel_bytes), len(ramdisk_bytes), 0, 1584)
    struct.pack_into("<I", hdr, 40, 4)
    struct.pack_into("<I", hdr, 1580, sig_size)
    out = bytearray(hdr)
    out.extend(kernel_bytes)
    out.extend(bytes(page(len(kernel_bytes)) - len(kernel_bytes)))
    out.extend(ramdisk_bytes)
    out.extend(bytes(page(len(ramdisk_bytes)) - len(ramdisk_bytes)))
    if sig_size:
        out.extend(bytes(sig_size))
    return bytes(out)


def _make_synthetic_boot_v2(
    kernel_bytes: bytes,
    ramdisk_bytes: bytes = b"",
    *,
    second_bytes: bytes = b"SEC2" * 16,
    dtbo_bytes: bytes = b"DTBO" * 16,
    dtb_bytes: bytes = b"\xd0\x0d\xfe\xed" + b"\x00" * 60,
) -> bytes:
    page_size = 4096
    page = lambda n: (n + page_size - 1) & ~(page_size - 1)
    ramdisk_at = page_size + page(len(kernel_bytes))
    second_at = ramdisk_at + page(len(ramdisk_bytes))
    dtbo_at = second_at + page(len(second_bytes))
    hdr = bytearray(page_size)
    hdr[0:8] = b"ANDROID!"
    struct.pack_into(
        "<8I",
        hdr,
        8,
        len(kernel_bytes),
        0x80008000,
        len(ramdisk_bytes),
        0x81000000,
        len(second_bytes),
        0x80F00000,
        0x80000100,
        page_size,
    )
    struct.pack_into("<I", hdr, 40, 2)
    struct.pack_into("<I", hdr, 1632, len(dtbo_bytes))
    struct.pack_into("<Q", hdr, 1636, dtbo_at)
    struct.pack_into("<I", hdr, 1644, 1660)
    struct.pack_into("<I", hdr, 1648, len(dtb_bytes))
    struct.pack_into("<Q", hdr, 1652, 0x81F00000)
    out = bytearray(hdr)
    for sec in (kernel_bytes, ramdisk_bytes, second_bytes, dtbo_bytes, dtb_bytes):
        out.extend(sec)
        out.extend(bytes(page(len(sec)) - len(sec)))
    return bytes(out)


HOST_ASAN_HARNESS_C = r'''
#define ZIZHAN_SLICE_CHAIN_HOST_TEST 1
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ZizhanSliceChain.c"

static void put_u16_le(uint8_t *p, uint16_t v) {
  p[0] = (uint8_t)(v & 0xFFu);
  p[1] = (uint8_t)((v >> 8u) & 0xFFu);
}

int main(void) {
  /* 1. NULL and empty/short buffers must cleanly return 0 without OOB reads */
  assert(zsc_dp_has_block_slice_guid(NULL, 64) == 0);
  {
    uint8_t tiny[3] = {0x04, 0x03, 0x14};
    assert(zsc_dp_has_block_slice_guid(tiny, sizeof(tiny)) == 0);
  }
  {
    uint8_t empty_dp[4] = {0x7F, 0xFF, 0x04, 0x00};
    assert(zsc_dp_has_block_slice_guid(empty_dp, sizeof(empty_dp)) == 0);
    size_t plen = 999;
    assert(zsc_dp_prefix_len(empty_dp, sizeof(empty_dp), &plen) == 0);
    assert(plen == 0);
  }

  /* 2. Exact hit on UNIXNU_BLOCK_SLICE_DEVICE_PATH (108 bytes) after a prefix node */
  {
    uint8_t dp[8 + 108 + 4];
    memset(dp, 0, sizeof(dp));
    /* Prefix: Hardware Vendor node (8 bytes) */
    dp[0] = 0x01;
    dp[1] = 0x04;
    put_u16_le(dp + 2, 8);
    /* Slice node: Media Vendor DP (108 bytes) */
    dp[8] = 0x04;
    dp[9] = 0x03;
    put_u16_le(dp + 10, 108);
    memcpy(dp + 12, kUniXNUBlockSliceGuidBytes, 16);
    /* End Entire */
    dp[116] = 0x7F;
    dp[117] = 0xFF;
    put_u16_le(dp + 118, 4);

    assert(zsc_dp_has_block_slice_guid(dp, sizeof(dp)) == 1);

    /* Non-matching GUID: flipping any single bit in the 16-byte GUID must miss */
    for (size_t i = 0; i < 16; ++i) {
      dp[12 + i] ^= 0x01u;
      assert(zsc_dp_has_block_slice_guid(dp, sizeof(dp)) == 0);
      dp[12 + i] ^= 0x01u;
    }

    /* Wrong Type / SubType must miss */
    dp[8] = 0x01;
    assert(zsc_dp_has_block_slice_guid(dp, sizeof(dp)) == 0);
    dp[8] = 0x04;
    dp[9] = 0x04;
    assert(zsc_dp_has_block_slice_guid(dp, sizeof(dp)) == 0);
    dp[9] = 0x03;

    /* Truncated slice node (length declared > buffer size) must fail safely under ASan */
    assert(zsc_dp_has_block_slice_guid(dp, 100) == 0);

    /* Append FILEPATH_DEVICE_PATH round-trip check */
    const uint16_t path_u16[] = {
      '\\', 'E', 'F', 'I', '\\', 'B', 'O', 'O', 'T', '\\',
      'B', 'O', 'O', 'T', 'A', 'A', '6', '4', '.', 'E', 'F', 'I', 0
    };
    const size_t nchars = sizeof(path_u16) / sizeof(path_u16[0]);
    size_t need = 0;
    assert(zsc_dp_append_filepath(dp, sizeof(dp), path_u16, nchars, NULL, 0, &need) == 0);
    assert(need == 116u + (4u + nchars * 2u) + 4u);

    uint8_t *out = (uint8_t *)malloc(need);
    assert(out != NULL);
    /* Insufficient capacity rejected */
    assert(zsc_dp_append_filepath(dp, sizeof(dp), path_u16, nchars, out, need - 1u, &need) == -1);
    /* Exact capacity succeeds and preserves slice GUID + appends FILEPATH + END */
    assert(zsc_dp_append_filepath(dp, sizeof(dp), path_u16, nchars, out, need, &need) == 0);
    assert(zsc_dp_has_block_slice_guid(out, need) == 1);
    assert(out[116] == 0x04 && out[117] == 0x04);
    assert(out[need - 4] == 0x7F && out[need - 3] == 0xFF && out[need - 2] == 0x04 && out[need - 1] == 0x00);
    free(out);
  }

  /* 3. Truncated / malformed node lengths: len < 4, len == 19 (< 20 for vendor), missing END */
  {
    uint8_t bad_zero_len[8] = {0x04, 0x03, 0x00, 0x00, 0x7F, 0xFF, 0x04, 0x00};
    assert(zsc_dp_has_block_slice_guid(bad_zero_len, sizeof(bad_zero_len)) == 0);

    uint8_t bad_short_vendor[24];
    memset(bad_short_vendor, 0, sizeof(bad_short_vendor));
    bad_short_vendor[0] = 0x04;
    bad_short_vendor[1] = 0x03;
    put_u16_le(bad_short_vendor + 2, 19);
    memcpy(bad_short_vendor + 4, kUniXNUBlockSliceGuidBytes, 15);
    bad_short_vendor[19] = 0x7F;
    bad_short_vendor[20] = 0xFF;
    put_u16_le(bad_short_vendor + 21, 4);
    assert(zsc_dp_has_block_slice_guid(bad_short_vendor, sizeof(bad_short_vendor)) == 0);

    uint8_t unterminated[20];
    unterminated[0] = 0x04;
    unterminated[1] = 0x03;
    put_u16_le(unterminated + 2, 20);
    memcpy(unterminated + 4, kUniXNUBlockSliceGuidBytes, 16);
    /* Valid 20-byte vendor node still matches GUID, but prefix_len fails due to missing END */
    assert(zsc_dp_has_block_slice_guid(unterminated, sizeof(unterminated)) == 1);
    size_t plen = 0;
    assert(zsc_dp_prefix_len(unterminated, sizeof(unterminated), &plen) == -1);
  }

  /* 4. ZizhanEspOneshotBlock: IEEE CRC32, pack/validate, corruption rejection, and LBA geometry */
  {
    const uint8_t check_vec[] = {'1','2','3','4','5','6','7','8','9'};
    assert(zsc_crc32_ieee(check_vec, sizeof(check_vec)) == 0xCBF43926u);
    assert(zsc_crc32_ieee(NULL, 0u) == 0u);

    uint8_t blk[4096];
    assert(zsc_oneshot_pack(NULL, sizeof(blk), ZSC_ONESHOT_FLAG_AUTO_BOOT, 1ULL) == -1);
    assert(zsc_oneshot_pack(blk, 4095u, ZSC_ONESHOT_FLAG_AUTO_BOOT, 1ULL) == -1);
    assert(zsc_oneshot_pack(blk, sizeof(blk), ZSC_ONESHOT_FLAG_AUTO_BOOT, 42ULL) == 0);

    uint32_t out_flags = 0u;
    uint64_t out_seq = 0ULL;
    assert(zsc_oneshot_validate(blk, sizeof(blk), &out_flags, &out_seq) == 1);
    assert(out_flags == ZSC_ONESHOT_FLAG_AUTO_BOOT);
    assert(out_seq == 42ULL);
    assert(zsc_buffer_is_all_zero(blk, sizeof(blk)) == 0);

    /* Short buffer / NULL rejected */
    assert(zsc_oneshot_validate(NULL, sizeof(blk), NULL, NULL) == 0);
    assert(zsc_oneshot_validate(blk, 4095u, NULL, NULL) == 0);

    /* Single-bit corruption in magic, version, flags, sequence, or crc32 MUST fail validation */
    for (size_t i = 0; i < 28u; ++i) {
      blk[i] ^= 0x01u;
      assert(zsc_oneshot_validate(blk, sizeof(blk), NULL, NULL) == 0);
      blk[i] ^= 0x01u;
    }

    /* flags bit 0 == 0 (valid CRC, auto_boot not set) MUST NOT trigger auto-boot */
    assert(zsc_oneshot_pack(blk, sizeof(blk), 0u, 99ULL) == 0);
    assert(zsc_oneshot_validate(blk, sizeof(blk), NULL, NULL) == 0);

    /* All-zero block MUST NOT trigger auto-boot and passes zsc_buffer_is_all_zero */
    memset(blk, 0, sizeof(blk));
    assert(zsc_buffer_is_all_zero(blk, sizeof(blk)) == 1);
    assert(zsc_oneshot_validate(blk, sizeof(blk), NULL, NULL) == 0);
    blk[4095] = 0x01u;
    assert(zsc_buffer_is_all_zero(blk, sizeof(blk)) == 0);

    /* Block geometry conversion for 4096-byte and 512-byte sectors + boundary checks */
    uint64_t lba = 0ULL, blocks = 0ULL;
    assert(zsc_oneshot_block_geometry(4096u, 65535ULL, &lba, &blocks) == 0);
    assert(lba == 1ULL && blocks == 1ULL);
    assert(zsc_oneshot_block_geometry(4096u, 1ULL, &lba, &blocks) == 0);
    assert(zsc_oneshot_block_geometry(4096u, 0ULL, &lba, &blocks) == -1);

    assert(zsc_oneshot_block_geometry(512u, 524287ULL, &lba, &blocks) == 0);
    assert(lba == 8ULL && blocks == 8ULL);
    assert(zsc_oneshot_block_geometry(512u, 15ULL, &lba, &blocks) == 0);
    assert(zsc_oneshot_block_geometry(512u, 14ULL, &lba, &blocks) == -1);

    /* Invalid / non-divisor / oversized block sizes rejected */
    assert(zsc_oneshot_block_geometry(0u, 100ULL, &lba, &blocks) == -1);
    assert(zsc_oneshot_block_geometry(300u, 100ULL, &lba, &blocks) == -1);
    assert(zsc_oneshot_block_geometry(8192u, 100ULL, &lba, &blocks) == -1);
    assert(zsc_oneshot_block_geometry(4096u, 100ULL, NULL, &blocks) == -1);
  }

  printf("ZSC_ASAN_OK\n");
  return 0;
}
'''


class BuildM4SliceShellTests(unittest.TestCase):
    def test_compile_slice_chainloader_pe32plus_arm64_headers(self):
        mod = _load_mod("build_m4_slice_shell_t1", "tools/zizhan/mac/build-m4-slice-shell.py")
        if not mod.has_efi_pe_toolchain():
            self.skipTest("AArch64 PE/COFF clang + lld-link toolchain not installed on this runner")
        with tempfile.TemporaryDirectory(prefix="zsc-efi-compile-") as td:
            out_efi = Path(td) / "ZizhanSliceChain.efi"
            info = mod.compile_slice_chainloader(out_efi)
            self.assertTrue(out_efi.is_file())
            raw = out_efi.read_bytes()
            self.assertGreaterEqual(len(raw), 512)
            self.assertEqual(raw[:2], b"MZ")
            pe_off = struct.unpack_from("<I", raw, 0x3C)[0]
            self.assertEqual(raw[pe_off : pe_off + 4], b"PE\x00\x00")
            machine = struct.unpack_from("<H", raw, pe_off + 4)[0]
            opt_magic = struct.unpack_from("<H", raw, pe_off + 24)[0]
            subsystem = struct.unpack_from("<H", raw, pe_off + 24 + 68)[0]
            self.assertEqual(machine, 0xAA64)
            self.assertEqual(opt_magic, 0x20B)
            self.assertEqual(subsystem, 10)  # EFI_APPLICATION
            self.assertEqual(info["machine"], "0xaa64")
            self.assertEqual(info["subsystem"], 10)
            self.assertEqual(info["sha256"], hashlib.sha256(raw).hexdigest())

    def test_slice_chainloader_device_path_logic_host_asan_ubsan(self):
        cc = "/usr/bin/clang" if Path("/usr/bin/clang").is_file() else (shutil.which("clang") or "/usr/bin/clang")
        with tempfile.TemporaryDirectory(prefix="zsc-asan-") as td:
            base = Path(td)
            harness = base / "test_zsc.c"
            binary = base / "test_zsc"
            harness.write_text(HOST_ASAN_HARNESS_C, encoding="utf-8")
            efi_dir = ROOT / "tools/zizhan/efi"
            compile_res = subprocess.run(
                [
                    cc,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-fsanitize=address,undefined",
                    "-fno-omit-frame-pointer",
                    "-I",
                    str(efi_dir),
                    str(harness),
                    "-o",
                    str(binary),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(compile_res.returncode, 0, compile_res.stderr)
            run_res = subprocess.run([str(binary)], capture_output=True, text=True, timeout=15, check=False)
            self.assertEqual(run_res.returncode, 0, run_res.stderr)
            self.assertIn("ZSC_ASAN_OK", run_res.stdout)

    def test_build_m4_slice_shell_v4_v2_fat16_fat32_and_guards(self):
        mod = _load_mod("build_m4_slice_shell_t2", "tools/zizhan/mac/build-m4-slice-shell.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-m4-shell-") as td:
            base = Path(td)
            fake_kernel = b"UEFI_FD_STUB" * 1024
            boot_v4 = base / "zizhan-uefi-v4.img"
            boot_v4.write_bytes(_make_synthetic_boot_v4(fake_kernel))
            stage1_boot_efi = base / "UniXNU.efi"
            stage1_boot_efi.write_bytes(_make_pe_arm64(10, fill=b"\x7A"))
            has_pe_cc = mod.has_efi_pe_toolchain()
            prebuilt_chain_efi: Path | None = None
            cli_extra_args: list[str] = []
            if not has_pe_cc:
                prebuilt_chain_efi = base / "PrebuiltZizhanSliceChain.efi"
                prebuilt_chain_efi.write_bytes(_make_pe_arm64(10, fill=b"\x3C"))
                cli_extra_args = ["--prebuilt-chainloader-efi", str(prebuilt_chain_efi)]

            # 1. Invalid offset/length alignment rejected BEFORE writing output dir
            for bad_off, bad_len in ((0, 4096), (4095, 4096), (4096, 0), (4096, 1000)):
                out_bad = base / f"out-bad-{bad_off}-{bad_len}"
                with self.assertRaises(ValueError):
                    mod.build_m4_slice_shell(
                        boot_template=boot_v4,
                        slice_offset=bad_off,
                        slice_length=bad_len,
                        out_dir=out_bad,
                        prebuilt_chainloader_efi=prebuilt_chain_efi,
                        auto_discover_boot_efi=False,
                    )
                self.assertFalse(out_bad.exists())

            # 2. Build compact 4 MiB FAT16 v4 shell via CLI with explicit --stage1-boot-efi
            out_v4 = base / "out-v4"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = mod.main([
                    "--boot-template", str(boot_v4),
                    "--slice-offset", "16777216",
                    "--slice-length", "268435456",
                    "--stage1-boot-efi", str(stage1_boot_efi),
                    "--no-auto-boot-efi",
                    "--out", str(out_v4),
                    *cli_extra_args,
                ])
            self.assertEqual(rc, 0)
            cli_out = json.loads(buf.getvalue())
            self.assertTrue(cli_out["ok"])
            self.assertFalse(cli_out["contains_xnu"])
            self.assertTrue(cli_out["stage1_boot_efi_included"])

            manifest = json.loads((out_v4 / "m4-slice-shell-manifest.json").read_text(encoding="utf-8"))
            self.assertFalse(manifest["contains_xnu"])
            self.assertTrue(manifest["zero_partition_write_enforced"])
            self.assertEqual(manifest["header_version"], 4)
            self.assertEqual(manifest["stage1_fat"]["fat_type"], 16)
            self.assertEqual(manifest["stage1_fat"]["size_bytes"], 4 * 1024 * 1024)

            # Parse Stage-1 unixnu.toml and verify [[block_slice]] + default chainloader entry
            toml_doc = tomllib.loads(manifest["stage1_unixnu_toml"])
            self.assertEqual(toml_doc["version"], 1)
            self.assertEqual(toml_doc["boot"]["timeout"], 1)
            self.assertEqual(toml_doc["boot"]["default"], "zizhan-slice-chain")
            self.assertEqual(len(toml_doc["block_slice"]), 1)
            sl = toml_doc["block_slice"][0]
            self.assertEqual(sl["partition"], "userdata")
            self.assertEqual(sl["name"], "zizhan-esp")
            self.assertEqual(sl["offset"], 16777216)
            self.assertEqual(sl["length"], 268435456)
            self.assertFalse(sl["writable"])
            self.assertEqual(toml_doc["entry"][0]["type"], "efi")
            self.assertEqual(toml_doc["entry"][0]["path"], "ZizhanSliceChain.efi")

            # Verify output Android boot v4 image container, untouched kernel, PONGFAT1 CRC32, and FAT contents
            out_img = (out_v4 / "pong-m4-slice-shell.img").read_bytes()
            self.assertEqual(out_img[:8], b"ANDROID!")
            k_sz, r_sz = struct.unpack_from("<2I", out_img, 8)
            self.assertEqual(k_sz, len(fake_kernel))
            self.assertEqual(out_img[4096 : 4096 + k_sz], fake_kernel)
            ramdisk_at = 4096 + ((k_sz + 4095) & ~4095)
            ramdisk = out_img[ramdisk_at : ramdisk_at + r_sz]
            self.assertEqual(ramdisk[:8], b"PONGFAT1")
            fat_sz = struct.unpack_from("<Q", ramdisk, 16)[0]
            crc_hdr = struct.unpack_from("<I", ramdisk, 24)[0]
            fat_raw = ramdisk[4096 : 4096 + fat_sz]
            self.assertEqual(zlib.crc32(fat_raw) & 0xFFFFFFFF, crc_hdr)
            fat_files = mod.inspect_fat_image_bytes(fat_raw)
            self.assertEqual(
                set(fat_files.keys()),
                {"EFI/BOOT/BOOTAA64.EFI", "EFI/UniXNU/ZizhanSliceChain.efi", "EFI/UniXNU/unixnu.toml"},
            )
            self.assertEqual(fat_files["EFI/BOOT/BOOTAA64.EFI"], stage1_boot_efi.read_bytes())
            self.assertEqual(fat_files["EFI/UniXNU/ZizhanSliceChain.efi"], (out_v4 / "ZizhanSliceChain.efi").read_bytes())

            # 3. Template with embedded PONGFAT1 auto-propagates BOOTAA64.EFI; also test Android Boot v2 + FAT32
            boot_v2 = base / "zizhan-uefi-v2.img"
            boot_v2.write_bytes(_make_synthetic_boot_v2(fake_kernel, ramdisk_bytes=ramdisk))
            out_v2 = base / "out-v2"
            m_v2 = mod.build_m4_slice_shell(
                boot_template=boot_v2,
                slice_offset=33554432,
                slice_length=134217728,
                out_dir=out_v2,
                fat_size_mib=36,
                prebuilt_chainloader_efi=prebuilt_chain_efi,
                auto_discover_boot_efi=False,
            )
            self.assertEqual(m_v2["header_version"], 2)
            self.assertEqual(m_v2["stage1_fat"]["fat_type"], 32)
            self.assertTrue(m_v2["stage1_boot_efi_included"])
            self.assertEqual(m_v2["stage1_boot_efi_source"], "template-ramdisk")
            v2_img = (out_v2 / "pong-m4-slice-shell.img").read_bytes()
            self.assertEqual(struct.unpack_from("<I", v2_img, 40)[0], 2)
            self.assertIn(b"\xd0\x0d\xfe\xed", v2_img)
            self.assertIn(b"DTBO" * 16, v2_img)

            # 4. Optional --writable-slice and --android-handoff-efi support
            handoff_efi = base / "AndroidHandoff.efi"
            handoff_efi.write_bytes(_make_pe_arm64(10, fill=b"\x99"))
            out_rw = base / "out-rw-handoff"
            buf_rw = io.StringIO()
            with redirect_stdout(buf_rw):
                rc_rw = mod.main([
                    "--boot-template", str(boot_v4),
                    "--slice-offset", "16777216",
                    "--slice-length", "268435456",
                    "--writable-slice",
                    "--stage1-boot-efi", str(stage1_boot_efi),
                    "--android-handoff-efi", str(handoff_efi),
                    "--no-auto-boot-efi",
                    "--out", str(out_rw),
                    *cli_extra_args,
                ])
            self.assertEqual(rc_rw, 0)
            rw_out = json.loads(buf_rw.getvalue())
            self.assertTrue(rw_out["slice"]["writable"])
            self.assertTrue(rw_out["android_handoff_included"])
            rw_manifest = json.loads((out_rw / "m4-slice-shell-manifest.json").read_text(encoding="utf-8"))
            rw_toml = tomllib.loads(rw_manifest["stage1_unixnu_toml"])
            self.assertTrue(rw_toml["block_slice"][0]["writable"])
            rw_fat_files = mod.inspect_fat_image_bytes((out_rw / "stage1-fat.img").read_bytes())
            self.assertIn("EFI/UniXNU/AndroidHandoff.efi", rw_fat_files)
            self.assertEqual(rw_fat_files["EFI/UniXNU/AndroidHandoff.efi"], handoff_efi.read_bytes())


if __name__ == "__main__":
    unittest.main()
