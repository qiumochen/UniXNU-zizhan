#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host offline unit tests for BootShimInvertedC.c (SPMI SDAM[0x54] clear-before-jump)
and tools/zizhan/mac/build-m4-esp-aprime.py (192 MiB M4 ESP aprime dualboot packer)."""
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


def _make_synthetic_uefi_fd(include_m3_handoff: bool = True) -> bytes:
    fd = bytearray(0x300000)
    fd[0x28:0x2C] = b"_FVH"
    struct.pack_into("<Q", fd, 0x20, 0x300000)
    if include_m3_handoff:
        desc = b"M3 Handoff".ljust(32, b"\x00") + struct.pack("<QQ", 0x880000000, 4096)
        fd[0x1000 : 0x1000 + len(desc)] = desc
    return bytes(fd)


def _make_synthetic_dtb() -> bytes:
    dtb = bytearray(4096)
    dtb[0:4] = b"\xd0\x0d\xfe\xed"
    struct.pack_into(">I", dtb, 4, len(dtb))
    return bytes(dtb)


def _make_synthetic_stock_boot_v4() -> bytes:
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

    out = bytearray(hdr)
    out.extend(kernel)
    out.extend(bytes(page(len(kernel)) - len(kernel)))
    out.extend(ramdisk)
    out.extend(bytes(page(len(ramdisk)) - len(ramdisk)))
    out.extend(sig)
    out.extend(vbmeta)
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


HOST_SPMI_ASAN_C = r'''
#define ZIZHAN_BOOTSHIM_HOST_TEST 1
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "BootShimInvertedC.c"

/* Software model of SM8475 SPMI v7 arbiter backing Core/Cnfg/Obsrvr/Chnls registers. */
typedef struct mock_spmi {
  uint32_t core[0x3000 / 4];
  uint32_t cnfg[0x4000 / 4];
  uint32_t obsrvr[0x10000 / 4];
  uint32_t chnls[0x20000 / 4];
} mock_spmi_t;

static void init_mock_spmi(mock_spmi_t *m, uint32_t apid, uint32_t owner, uint8_t sdam_val, int write_err, int read_err) {
  memset(m, 0, sizeof(*m));
  m->core[0] = 0x70000000u;           /* v7 arbiter */
  m->core[BR_FEATURES / 4] = 16u;     /* 16 APIDs */
  m->core[(BR_APID_MAP + 4u * apid) / 4] = (BR_SDAM_PPID << 8);
  m->cnfg[(BR_CNFG_OWNER + 4u * apid) / 4] = owner;

  uint32_t *obs_ch = m->obsrvr + (BR_OBS_EE_STRIDE * 0u + BR_OBS_APID_STRIDE * apid) / 4u;
  obs_ch[BR_STATUS / 4] = BR_STATUS_DONE | (read_err ? 2u : 0u);
  obs_ch[BR_RDATA0 / 4] = sdam_val;

  uint32_t *wr_ch = m->chnls + (BR_CHNL_APID_STRIDE * apid) / 4u;
  wr_ch[BR_STATUS / 4] = BR_STATUS_DONE | (write_err ? 2u : 0u);
  wr_ch[BR_WDATA0 / 4] = 0xEEu;
}

static void spmi_latch_write(volatile uint32_t *obsrvr, uint32_t apid, uint8_t cell, uint8_t val) {
  assert(cell == 0x54u);
  volatile uint32_t *obs_ch = obsrvr + (BR_OBS_EE_STRIDE * 0u + BR_OBS_APID_STRIDE * apid) / 4u;
  obs_ch[BR_RDATA0 / 4] = val;
}

int main(void) {
  mock_spmi_t *m = (mock_spmi_t *)calloc(1, sizeof(mock_spmi_t));
  assert(m != NULL);
  const uint32_t apid = 5u;

  /* 1. Normal boot (SDAM[0x54] == 0x00) -> returns 0 (0 ms Android), zero writes. */
  zizhan_host_spmi_on_write = spmi_latch_write;
  init_mock_spmi(m, apid, 0u, 0x00u, 0, 0);
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);
  assert(m->chnls[(BR_CHNL_APID_STRIDE * apid + BR_WDATA0) / 4u] == 0xEEu);

  /* 2. Valid one-shot 0xA5 (reboot-to-ipados.sh --mode sdam) -> clears to 0x00, reads back 0x00, returns 1! */
  init_mock_spmi(m, apid, 0u, 0xA5u, 0, 0);
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 1);
  assert(m->chnls[(BR_CHNL_APID_STRIDE * apid + BR_WDATA0) / 4u] == 0x00u);
  assert(m->obsrvr[(BR_OBS_APID_STRIDE * apid + BR_RDATA0) / 4u] == 0x00u);
  /* Simulated next boot after reset -> MUST return 0 (0 ms Android)! */
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);

  /* 3. Valid one-shot 0x5A (ZBS_SDAM_MAGIC_UNIXNU) -> clears to 0x00, reads back 0x00, returns 1! */
  init_mock_spmi(m, apid, 0u, 0x5Au, 0, 0);
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 1);
  assert(m->obsrvr[(BR_OBS_APID_STRIDE * apid + BR_RDATA0) / 4u] == 0x00u);

  /* 4. Unexpected SDAM[0x54] == 0x33 -> returns 0 (0 ms Android), zero writes. */
  init_mock_spmi(m, apid, 0u, 0x33u, 0, 0);
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);
  assert(m->chnls[(BR_CHNL_APID_STRIDE * apid + BR_WDATA0) / 4u] == 0xEEu);

  /* 5. Stuck non-zero readback after write (obsrvr stays 0xA5) -> MUST refuse UEFI and return 0! */
  zizhan_host_spmi_on_write = 0;
  init_mock_spmi(m, apid, 0u, 0xA5u, 0, 0);
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);
  assert(m->chnls[(BR_CHNL_APID_STRIDE * apid + BR_WDATA0) / 4u] == 0x00u);
  assert(m->chnls[(BR_CHNL_APID_STRIDE * apid + BR_CMD) / 4u] == br_cmd(BR_OP_EXT_WRITEL, 0x54u, 0u));

  /* 6. SPMI write error on 0x5A -> MUST refuse UEFI and return 0. */
  init_mock_spmi(m, apid, 0u, 0x5Au, 1, 0);
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);

  /* 7. Wrong EE owner -> MUST refuse UEFI and return 0. */
  init_mock_spmi(m, apid, 2u, 0xA5u, 0, 0);
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);

  /* 8. Bad SPMI arbiter version -> MUST refuse UEFI and return 0. */
  init_mock_spmi(m, apid, 0u, 0xA5u, 0, 0);
  m->core[0] = 0x50000000u;
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);

  /* 9. SPMI read error -> MUST refuse UEFI and return 0. */
  init_mock_spmi(m, apid, 0u, 0xA5u, 0, 1);
  assert(zizhan_sdam_check_and_clear_arb(m->core, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);

  /* 10. NULL pointers rejected cleanly. */
  assert(zizhan_sdam_check_and_clear_arb(NULL, m->cnfg, m->obsrvr, m->chnls, 0u) == 0);

  /* 9. Hardened FDT /chosen initrd patch + direct handoff record round-trip. */
  {
    /* Minimal valid FDT with /chosen/linux,initrd-start and linux,initrd-end (8-byte properties) */
    uint8_t fdt[256];
    memset(fdt, 0, sizeof(fdt));
    const char strs[] = "linux,initrd-start\0linux,initrd-end\0";
    uint32_t off_struct = 64u;
    uint32_t off_strings = 192u;
    uint8_t *p = fdt + off_struct;
    /* FDT_BEGIN_NODE "" */
    put_be32(p, FDT_BEGIN_NODE); p += 4;
    put_be32(p, 0u); p += 4;
    /* FDT_BEGIN_NODE "chosen" */
    put_be32(p, FDT_BEGIN_NODE); p += 4;
    memcpy(p, "chosen\0", 8); p += 8;
    /* PROP linux,initrd-start = 0x83000000 */
    put_be32(p, FDT_PROP); p += 4;
    put_be32(p, 8u); p += 4;
    put_be32(p, 0u); p += 4;
    uint8_t *start_val_ptr = p;
    put_be64(p, 0x83000000ULL); p += 8;
    /* PROP linux,initrd-end = 0x83200000 */
    put_be32(p, FDT_PROP); p += 4;
    put_be32(p, 8u); p += 4;
    put_be32(p, 19u); p += 4;
    uint8_t *end_val_ptr = p;
    put_be64(p, 0x83200000ULL); p += 8;
    /* END_NODE chosen, END_NODE root, FDT_END */
    put_be32(p, FDT_END_NODE); p += 4;
    put_be32(p, FDT_END_NODE); p += 4;
    put_be32(p, FDT_END); p += 4;
    uint32_t size_struct = (uint32_t)(p - (fdt + off_struct));
    memcpy(fdt + off_strings, strs, sizeof(strs));
    put_be32(fdt + 0, FDT_MAGIC);
    put_be32(fdt + 4, (uint32_t)sizeof(fdt));
    put_be32(fdt + 8, off_struct);
    put_be32(fdt + 12, off_strings);
    put_be32(fdt + 32, (uint32_t)sizeof(strs));
    put_be32(fdt + 36, size_struct);

    pong_record_direct(fdt, 0x80000000ULL, 0x00A00000ULL, 0x02000000ULL, 0x12345678ULL);
    assert(pong_direct_record_host[0] == PONG_DIRECT_MAGIC);
    assert(pong_direct_record_host[2] == 0x83000000ULL);
    assert(pong_direct_record_host[3] == 0x83200000ULL);
    assert(pong_direct_record_host[4] == 0x80A00000ULL);

    pong_fdt_set_initrd(fdt, 0x90001000ULL, 0x90402000ULL);
    assert(be64(start_val_ptr) == 0x90001000ULL);
    assert(be64(end_val_ptr) == 0x90402000ULL);
  }

  free(m);
  printf("BOOTSHIM_SPMI_ASAN_OK\n");
  return 0;
}
'''


class BuildM4EspAprimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_mod("build_m4_esp_aprime_test_mod", "tools/zizhan/mac/build-m4-esp-aprime.py")
        cls.shell = _load_mod("build_m4_slice_shell_test_ref", "tools/zizhan/mac/build-m4-slice-shell.py")

    def test_01_bootshim_c_spmi_sdam_and_fdt_asan_ubsan(self) -> None:
        cc = "/usr/bin/cc" if Path("/usr/bin/cc").is_file() else (shutil.which("cc") or "cc")
        with tempfile.TemporaryDirectory(prefix="m4-aprime-asan-") as td:
            base = Path(td)
            harness = base / "test_shim.c"
            exe = base / "test_shim"
            harness.write_text(HOST_SPMI_ASAN_C, encoding="utf-8")
            res_c = subprocess.run(
                [
                    cc,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-fsanitize=address,undefined",
                    "-fno-omit-frame-pointer",
                    "-I", str(ROOT / "tools/zizhan/uefi"),
                    "-I", str(ROOT / "drivers/ArmDTPlatform"),
                    str(harness),
                    "-o", str(exe),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(res_c.returncode, 0, res_c.stderr)
            res_r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15, check=False)
            self.assertEqual(res_r.returncode, 0, res_r.stderr)
            self.assertIn("BOOTSHIM_SPMI_ASAN_OK", res_r.stdout)

    def test_02_compile_bootshim_candidate_and_rehearsal_aarch64(self) -> None:
        if not self.mod.has_bootshim_toolchain():
            self.skipTest("AArch64 BootShim clang+ld.lld+llvm-objcopy toolchain unavailable")
        with tempfile.TemporaryDirectory(prefix="m4-aprime-shim-") as td:
            out = Path(td)
            cand_bin, cand_syms, cand_meta = self.mod.compile_inverted_bootshim(
                out, force_uefi_rehearsal=False, enable_sdam_trigger=True
            )
            reh_bin, reh_syms, reh_meta = self.mod.compile_inverted_bootshim(
                out, force_uefi_rehearsal=True, enable_sdam_trigger=False
            )
            self.assertEqual(cand_bin[56:60], b"ARMd")
            self.assertEqual(reh_bin[56:60], b"ARMd")
            self.assertEqual(len(cand_bin) % 16, 0)
            self.assertEqual(len(reh_bin) % 16, 0)
            self.assertIn("zizhan_sdam_check_and_clear", cand_syms)
            self.assertNotEqual(cand_meta["sha256"], reh_meta["sha256"])
            self.assertTrue(cand_meta["sdam_trigger_enabled"])
            self.assertTrue(reh_meta["force_uefi_rehearsal"])

    def test_03_build_candidate_and_rehearsal_192mib_aprime_images(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m4-aprime-build-") as td:
            base = Path(td)
            fd_p = base / "SILICIUM_UEFI.fd"
            dtb_p = base / "zizhan.dtb"
            stock_p = base / "boot_b.img"
            efi_p = base / "UniXNU.efi"
            fd_p.write_bytes(_make_synthetic_uefi_fd(include_m3_handoff=True))
            dtb_p.write_bytes(_make_synthetic_dtb())
            stock_p.write_bytes(_make_synthetic_stock_boot_v4())
            efi_p.write_bytes(_make_pe_arm64(10, marker=b"block_slice"))

            extra_shim: list[str] = []
            if not self.mod.has_bootshim_toolchain():
                pre_shim = base / "prebuilt-shim.bin"
                pre_shim.write_bytes(_make_fake_prebuilt_shim())
                extra_shim = ["--prebuilt-bootshim-bin", str(pre_shim)]

            extra_chain: list[str] = []
            if not self.shell.has_efi_pe_toolchain():
                pre_chain = base / "prebuilt-chain.efi"
                pre_chain.write_bytes(_make_pe_arm64(10))
                extra_chain = ["--prebuilt-chainloader-efi", str(pre_chain)]

            out_dir = base / "out-aprime"
            phys_off = 99033808896
            slice_len = 268435456

            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = self.mod.main([
                    "--boot-architecture", "inverted-sdam",
                    "--uefi-fd", str(fd_p),
                    "--dtb", str(dtb_p),
                    "--stock-boot", str(stock_p),
                    "--stage1-boot-efi", str(efi_p),
                    "--slice-offset", str(phys_off),
                    "--slice-length", str(slice_len),
                    "--out", str(out_dir),
                    "--manifest-name", "candidate.manifest.json",
                    *extra_shim,
                    *extra_chain,
                ])
            self.assertEqual(rc1, 0)
            res1 = json.loads(buf1.getvalue())
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["boot_architecture"], "inverted-sdam")
            self.assertFalse(res1["contains_xnu"])
            self.assertFalse(res1["force_uefi_rehearsal"])
            self.assertLess(res1["stage1_pongfat_bytes"], 8 * 1024 * 1024)

            cand_img = out_dir / "m4-esp-aprime-candidate.img"
            self.assertTrue(cand_img.is_file())
            self.assertEqual(cand_img.stat().st_size, 201_326_592)
            cand_m = json.loads((out_dir / "candidate.manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(cand_m["schema"], "zizhan-m4-esp-aprime-v1")
            self.assertEqual(cand_m["boot_architecture"], "inverted-sdam")
            self.assertTrue(cand_m["zero_partition_write_enforced"])
            self.assertFalse(cand_m["contains_xnu"])
            self.assertFalse(cand_m["slice"]["writable"])
            self.assertEqual(cand_m["trigger"]["sdam_cell"], "0x54")
            self.assertEqual(cand_m["trigger"]["sdam_magics"], ["0xa5", "0x5a"])
            self.assertEqual(cand_m["trigger"]["spmi_core_base"], "0x0c400000")

            # Also build --force-uefi-rehearsal variant
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = self.mod.main([
                    "--boot-architecture", "inverted-sdam",
                    "--uefi-fd", str(fd_p),
                    "--dtb", str(dtb_p),
                    "--stock-boot", str(stock_p),
                    "--stage1-boot-efi", str(efi_p),
                    "--slice-offset", str(phys_off),
                    "--slice-length", str(slice_len),
                    "--force-uefi-rehearsal",
                    "--out", str(out_dir),
                    "--manifest-name", "rehearsal.manifest.json",
                    *extra_shim,
                    *extra_chain,
                ])
            self.assertEqual(rc2, 0)
            res2 = json.loads(buf2.getvalue())
            self.assertTrue(res2["ok"])
            self.assertTrue(res2["force_uefi_rehearsal"])
            reh_img = out_dir / "m4-esp-aprime-rehearsal-force-uefi.img"
            self.assertEqual(reh_img.stat().st_size, 201_326_592)
            if self.mod.has_bootshim_toolchain():
                self.assertNotEqual(res1["output"]["sha256"], res2["output"]["sha256"])

    def test_04_reject_invalid_fat_size_legacy_fd_and_bad_slice(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m4-aprime-neg-") as td:
            base = Path(td)
            fd_good = base / "fd_good.fd"
            fd_legacy = base / "fd_legacy.fd"
            dtb_p = base / "zizhan.dtb"
            stock_p = base / "boot_b.img"
            efi_p = base / "UniXNU.efi"
            fd_good.write_bytes(_make_synthetic_uefi_fd(include_m3_handoff=True))
            fd_legacy.write_bytes(_make_synthetic_uefi_fd(include_m3_handoff=False))
            dtb_p.write_bytes(_make_synthetic_dtb())
            stock_p.write_bytes(_make_synthetic_stock_boot_v4())
            efi_p.write_bytes(_make_pe_arm64(10))

            # Oversized FAT (>= 8 MiB) refused BEFORE creating out dir
            out1 = base / "out-bigfat"
            with self.assertRaises(ValueError):
                self.mod.build_m4_esp_aprime(
                    uefi_fd=fd_good, dtb=dtb_p, stock_boot=stock_p, stage1_boot_efi=efi_p,
                    slice_offset=4096, slice_length=268435456, out_dir=out1, fat_size_mib=8,
                )
            self.assertFalse(out1.exists())

            # Legacy FD without M3 Handoff refused by default
            out2 = base / "out-legacy"
            with self.assertRaises(ValueError):
                self.mod.build_m4_esp_aprime(
                    uefi_fd=fd_legacy, dtb=dtb_p, stock_boot=stock_p, stage1_boot_efi=efi_p,
                    slice_offset=4096, slice_length=268435456, out_dir=out2,
                )
            self.assertFalse(out2.exists())

            # Unaligned slice offset refused
            out3 = base / "out-badslice"
            with self.assertRaises(ValueError):
                self.mod.build_m4_esp_aprime(
                    uefi_fd=fd_good, dtb=dtb_p, stock_boot=stock_p, stage1_boot_efi=efi_p,
                    slice_offset=4095, slice_length=268435456, out_dir=out3,
                )
            self.assertFalse(out3.exists())

    def test_05_static_zero_device_write_safety_audit(self) -> None:
        src = (ROOT / "tools/zizhan/mac/build-m4-esp-aprime.py").read_text(encoding="utf-8")
        for forbidden in ("fastboot flash", "fastboot boot", "adb ", "dd if=", "lan-rescue"):
            self.assertNotIn(forbidden, src, f"forbidden device command token {forbidden!r} found in packer")

    def test_06_build_m3_handoff_menu_192mib_aprime_image(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m4-aprime-m3-") as td:
            base = Path(td)
            fd_p = base / "SILICIUM_UEFI.fd"
            dtb_p = base / "zizhan.dtb"
            stock_p = base / "boot_b.img"
            efi_p = base / "UniXNU.efi"
            handoff_p = base / "AndroidHandoff.efi"
            m3_shim_p = base / "bootshim.bin"
            fd_p.write_bytes(_make_synthetic_uefi_fd(include_m3_handoff=True))
            dtb_p.write_bytes(_make_synthetic_dtb())
            stock_p.write_bytes(_make_synthetic_stock_boot_v4())
            efi_p.write_bytes(_make_pe_arm64(10, marker=b"block_slice"))
            handoff_p.write_bytes(_make_pe_arm64(10, marker=b"ANDROID_HANDOFF"))
            m3_shim_p.write_bytes(_make_fake_prebuilt_shim())

            extra_chain: list[str] = []
            if not self.shell.has_efi_pe_toolchain():
                pre_chain = base / "prebuilt-chain.efi"
                pre_chain.write_bytes(_make_pe_arm64(10))
                extra_chain = ["--prebuilt-chainloader-efi", str(pre_chain)]

            # Missing --android-handoff-efi or --m3-bootshim-bin or mixing --force-uefi-rehearsal rejected before mkdir
            out_miss1 = base / "out-miss-handoff"
            with self.assertRaises(ValueError):
                self.mod.build_m4_esp_aprime(
                    uefi_fd=fd_p, dtb=dtb_p, stock_boot=stock_p, stage1_boot_efi=efi_p,
                    slice_offset=99033808896, slice_length=268435456, out_dir=out_miss1,
                    boot_architecture="m3-handoff-menu", prebuilt_bootshim_bin=m3_shim_p,
                )
            self.assertFalse(out_miss1.exists())

            out_miss2 = base / "out-miss-shim"
            with self.assertRaises(ValueError):
                self.mod.build_m4_esp_aprime(
                    uefi_fd=fd_p, dtb=dtb_p, stock_boot=stock_p, stage1_boot_efi=efi_p,
                    slice_offset=99033808896, slice_length=268435456, out_dir=out_miss2,
                    boot_architecture="m3-handoff-menu", android_handoff_efi=handoff_p,
                )
            self.assertFalse(out_miss2.exists())

            out_mix = base / "out-mix-rehearsal"
            with self.assertRaises(ValueError):
                self.mod.build_m4_esp_aprime(
                    uefi_fd=fd_p, dtb=dtb_p, stock_boot=stock_p, stage1_boot_efi=efi_p,
                    slice_offset=99033808896, slice_length=268435456, out_dir=out_mix,
                    boot_architecture="m3-handoff-menu", android_handoff_efi=handoff_p,
                    prebuilt_bootshim_bin=m3_shim_p, force_uefi_rehearsal=True,
                )
            self.assertFalse(out_mix.exists())

            # Default --boot-architecture is m3-handoff-menu!
            out_dir = base / "out-m3-handoff"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = self.mod.main([
                    "--uefi-fd", str(fd_p),
                    "--dtb", str(dtb_p),
                    "--stock-boot", str(stock_p),
                    "--stage1-boot-efi", str(efi_p),
                    "--android-handoff-efi", str(handoff_p),
                    "--m3-bootshim-bin", str(m3_shim_p),
                    "--slice-offset", "99033808896",
                    "--slice-length", "268435456",
                    "--out", str(out_dir),
                    "--manifest-name", "handoff.manifest.json",
                    *extra_chain,
                ])
            self.assertEqual(rc, 0)
            res = json.loads(buf.getvalue())
            self.assertTrue(res["ok"])
            self.assertEqual(res["boot_architecture"], "m3-handoff-menu")
            self.assertFalse(res["contains_xnu"])
            self.assertTrue(res["slice"]["writable"])
            self.assertLess(res["stage1_pongfat_bytes"], 8 * 1024 * 1024)

            out_img = out_dir / "m4-esp-aprime-handoff-candidate.img"
            self.assertTrue(out_img.is_file())
            self.assertEqual(out_img.stat().st_size, 201_326_592)

            manifest = json.loads((out_dir / "handoff.manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["boot_architecture"], "m3-handoff-menu")
            self.assertTrue(manifest["slice"]["writable"])
            self.assertTrue(manifest["audit"]["writable_slice"])
            self.assertTrue(manifest["audit"]["has_android_handoff"])
            self.assertEqual(manifest["trigger"]["mode"], "esp-oneshot")
            self.assertEqual(manifest["trigger"]["oneshot_offset_bytes"], 4096)
            self.assertEqual(manifest["trigger"]["magic"], "ZIZ1SHOT")
            self.assertEqual(manifest["trigger"]["menu_timeout_s"], 10)
            self.assertEqual(manifest["trigger"]["fallback_efi"], "EFI/UniXNU/AndroidHandoff.efi")
            self.assertIn("EFI/UniXNU/AndroidHandoff.efi", manifest["audit"]["stage1_files"])

            toml_doc = tomllib.loads(manifest["stage1_pongfat"]["unixnu_toml"])
            self.assertTrue(toml_doc["block_slice"][0]["writable"])
            self.assertEqual(toml_doc["block_slice"][0]["offset"], 99033808896)
            self.assertEqual(toml_doc["block_slice"][0]["length"], 268435456)


if __name__ == "__main__":
    unittest.main()
