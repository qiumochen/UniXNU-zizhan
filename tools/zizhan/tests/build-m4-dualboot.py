#!/usr/bin/env python3
"""Host unit tests for DU-803 / DU-806 tools/zizhan/mac/build-m4-dualboot.py."""
import gzip
import hashlib
import importlib.util
import json
import os
import pathlib
import stat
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
    k_pad = (kernel_size + 4095) // 4096 * 4096
    r_pad = (ramdisk_size + 4095) // 4096 * 4096
    return bytes(hdr) + b"\x00" * (k_pad + r_pad)


def make_stock_boot_v4(kernel_size: int = 8192, ramdisk_size: int = 4096, tag: bytes = b"BOOT") -> bytes:
    hdr = bytearray(4096)
    hdr[0:8] = b"ANDROID!"
    struct.pack_into("<4I", hdr, 8, kernel_size, ramdisk_size, 0, 1584)
    struct.pack_into("<I", hdr, 40, 4)
    kern = bytearray((kernel_size + 4095) // 4096 * 4096)
    kern[0:2] = b"MZ"
    kern[56:60] = b"ARMd"
    kern[64:64 + len(tag)] = tag
    rd = (b"RD_" + tag).ljust((ramdisk_size + 4095) // 4096 * 4096, b"\x00") if ramdisk_size else b""
    return bytes(hdr) + bytes(kern) + rd


def make_fake_pe_arm64() -> bytes:
    buf = bytearray(0x200)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0xAA64)
    return bytes(buf)


def make_pe32plus_efi_arm64(opt_magic: int = 0x20B, subsystem: int = 10) -> bytes:
    buf = bytearray(0x400)
    buf[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", buf, 0x3C, pe_off)
    buf[pe_off:pe_off + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_off + 4, 0xAA64)
    struct.pack_into("<H", buf, pe_off + 20, 240)
    struct.pack_into("<H", buf, pe_off + 24, opt_magic)
    struct.pack_into("<H", buf, pe_off + 24 + 68, subsystem)
    return bytes(buf)


def make_delivery_audit(
    path: pathlib.Path,
    *,
    machine_verdict: str = "MACHINE_PASS",
    blocking_failures: list | None = None,
    carbon_required: bool = True,
    wave1_ok: bool = True,
    wave2_ok: bool = True,
    png_count: int = 3,
) -> pathlib.Path:
    bfs = [] if blocking_failures is None else blocking_failures
    obj = {
        "schema": "zizhan-delivery-gate-audit-v1",
        "machine_verdict": machine_verdict,
        "blocking_failure_count": len(bfs),
        "blocking_failures": bfs,
        "carbon_visual_signoff_required": carbon_required,
        "final_delivery_gate_ready": False,
        "visual_review_png_count": png_count,
        "visual_review_pngs": [{"path": f"p{i}.png"} for i in range(png_count)],
        "waves": {
            "wave1_obs15_16": {"ok": wave1_ok},
            "wave2_delivery": {"ok": wave2_ok},
        },
        "out_dir_audit": {"ok": True},
    }
    path.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    return path


def make_backup_trio(bdir: pathlib.Path, *, gzip_files: bool = True, include_recovery: bool = True) -> dict[str, str]:
    bdir.mkdir(parents=True, exist_ok=True)
    raws = {
        "boot_a": make_stock_boot_v4(8192, 4096, b"BOOTA"),
        "boot_b": make_stock_boot_v4(8192, 4096, b"BOOTB"),
    }
    if include_recovery:
        # Match real stock Xiaomi GKI recovery_b: header v4, kernel_size=0, ramdisk_size > 0
        raws["recovery_b"] = make_boot_v4(0, 8192)
    raw_shas: dict[str, str] = {}
    sha_lines: list[str] = []
    tsv_lines = ["name\tlive_sha256\tdump_sha256\t1028_sha256\tsame_as_1028"]
    for part, data in raws.items():
        rsha = hashlib.sha256(data).hexdigest()
        raw_shas[part] = rsha
        if gzip_files:
            fp = bdir / f"{part}.img.gz"
            fp.write_bytes(gzip.compress(data, mtime=0))
        else:
            fp = bdir / f"{part}.stock.img"
            fp.write_bytes(data)
        dsha = hashlib.sha256(fp.read_bytes()).hexdigest()
        sha_lines.append(f"{dsha}  {fp.name}")
        tsv_lines.append(f"{part}\t{rsha}\t{rsha}\t{rsha}\tyes")
    (bdir / "files.sha256").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")
    (bdir / "verify.tsv").write_text("\n".join(tsv_lines) + "\n", encoding="utf-8")
    return raw_shas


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

    def test_rollback_backup_trio_complete_missing_corrupt_and_tampered(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            bdir = tdp / "backups"
            shas = make_backup_trio(bdir, gzip_files=True, include_recovery=True)

            # Complete gzipped trio with files.sha256 + verify.tsv passes
            res = m4.verify_rollback_backups(
                backup_dir=bdir,
                require_all=True,
                expected_stock_boot_b_sha=shas["boot_b"],
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["complete_trio"])
            self.assertTrue(res["files_sha256_checked"])
            self.assertTrue(res["verify_tsv_checked"])
            self.assertEqual(set(res["partitions"].keys()), {"boot_a", "boot_b", "recovery_b"})

            # Missing recovery_b must be blocked
            bdir_incomplete = tdp / "backups-missing-rec"
            make_backup_trio(bdir_incomplete, gzip_files=False, include_recovery=False)
            with self.assertRaisesRegex(ValueError, "missing recovery_b"):
                m4.verify_rollback_backups(backup_dir=bdir_incomplete, require_all=True)

            # Tampered files.sha256 digest must fail
            fsha = bdir / "files.sha256"
            orig_fsha = fsha.read_text(encoding="utf-8")
            fsha.write_text(orig_fsha.replace(orig_fsha[:8], "00000000", 1), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "disk SHA-256 mismatch"):
                m4.verify_rollback_backups(backup_dir=bdir, require_all=True)
            fsha.write_text(orig_fsha, encoding="utf-8")

            # Truncated gzip backup must fail
            trunc_gz = tdp / "trunc_boot_b.img.gz"
            raw_gz = (bdir / "boot_b.img.gz").read_bytes()
            trunc_gz.write_bytes(raw_gz[: len(raw_gz) // 2])
            with self.assertRaisesRegex(ValueError, "corrupt or truncated"):
                m4.inspect_stock_backup_partition(trunc_gz, "boot_b")

            # Non-ANDROID! magic rejected
            bad_magic = tdp / "bad_magic.img"
            bad_magic.write_bytes(b"NOTANDR!" + b"\x00" * 8192)
            with self.assertRaisesRegex(ValueError, "ANDROID!"):
                m4.inspect_stock_backup_partition(bad_magic, "boot_a")

            # Empty recovery_b (kernel=0, ramdisk=0) rejected
            empty_rec = tdp / "empty_rec.img"
            empty_rec.write_bytes(make_boot_v4(0, 0))
            with self.assertRaisesRegex(ValueError, "empty kernel_size and ramdisk_size"):
                m4.inspect_stock_backup_partition(empty_rec, "recovery_b")

    def test_partition_limit_pe32plus_and_shim_bounds(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            # Image exceeding recovery_b 100 MiB partition budget rejected (using sparse file)
            oversize = tdp / "oversize.img"
            with oversize.open("wb") as fh:
                fh.write(make_boot_v4(4096, 0))
                fh.truncate(m4.RECOVERY_B_MAX_BYTES + 4096)
            with self.assertRaisesRegex(ValueError, "exceeds partition limit"):
                m4.inspect_boot_v4(oversize, m4.RECOVERY_B_MAX_BYTES, require_kernel=True)

            # Valid PE32+ EFI_APPLICATION passes
            efi_ok = tdp / "ok.efi"
            efi_ok.write_bytes(make_pe32plus_efi_arm64(0x20B, 10))
            self.assertEqual(m4.inspect_pe_arm64(efi_ok)["machine"], "0xaa64")

            # PE32 (32-bit 0x10B) rejected
            efi_32 = tdp / "pe32.efi"
            efi_32.write_bytes(make_pe32plus_efi_arm64(0x10B, 10))
            with self.assertRaisesRegex(ValueError, "PE32\\+"):
                m4.inspect_pe_arm64(efi_32)

            # Non-EFI subsystem (Windows CUI=3) rejected
            efi_cui = tdp / "cui.efi"
            efi_cui.write_bytes(make_pe32plus_efi_arm64(0x20B, 3))
            with self.assertRaisesRegex(ValueError, "EFI_APPLICATION"):
                m4.inspect_pe_arm64(efi_cui)

            # Oversize EFI binary (> 4 MiB) rejected
            efi_big = tdp / "big.efi"
            with efi_big.open("wb") as fh:
                fh.write(make_pe32plus_efi_arm64(0x20B, 10))
                fh.truncate(m4.MENU_EFI_MAX_BYTES + 4096)
            with self.assertRaisesRegex(ValueError, "exceeds limit"):
                m4.inspect_pe_arm64(efi_big)

            # Oversize BootShim (> 64 KiB) rejected before staging Route 2
            big_shim = tdp / "BigShim.bin"
            shim = bytearray(m4.SHIM_MAX_BYTES + 4096)
            shim[56:60] = b"ARMd"
            shim[256:256 + 32] = m4.SHIM_SENTINEL
            big_shim.write_bytes(bytes(shim))
            fd_p = tdp / "UEFI.fd"
            fd_p.write_bytes(b"\x55" * m4.UEFI_FD_SIZE)
            dtb_p = tdp / "zizhan.dtb"
            dtb_p.write_bytes(b"\xd0\x0d\xfe\xed" + struct.pack(">I", 128) + b"\x00" * 120)
            stock_p = tdp / "boot_b.stock.img"
            stock_p.write_bytes(make_stock_boot_v4())
            with self.assertRaisesRegex(ValueError, "BootShimInverted.bin size"):
                m4.stage_route2_inverted(big_shim, fd_p, dtb_p, stock_p, tdp / "r2-over")
            self.assertFalse((tdp / "r2-over").exists())

    def test_carbon_delivery_gate_hard_block_and_unlock(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            shell = tdp / "shell.img"
            shell.write_bytes(make_boot_v4(8192, 0))
            bdir = tdp / "bk"
            make_backup_trio(bdir, gzip_files=True, include_recovery=True)

            # 1. Missing audit -> hard blocked, output dir not created
            out_blk1 = tdp / "r1-blk1"
            with self.assertRaisesRegex(ValueError, "BLOCKED_BY_CARBON_DELIVERY_GATE"):
                m4.stage_route1_recovery(shell, out_blk1, require_delivery_unlock=True)
            self.assertFalse(out_blk1.exists())

            # 2. MACHINE_PASS but missing Carbon visual signoff note -> hard blocked
            audit_ok = make_delivery_audit(tdp / "audit-ok.json")
            out_blk2 = tdp / "r1-blk2"
            with self.assertRaisesRegex(ValueError, "missing_carbon_signoff_note"):
                m4.stage_route1_recovery(
                    shell, out_blk2, delivery_gate_audit=audit_ok, require_delivery_unlock=True
                )
            self.assertFalse(out_blk2.exists())

            # 3. Placeholder / negative signoff token rejected
            for bad_note in ("pending", "bypass", "CARBON-2026-FAILED", "machine_only"):
                gate = m4.evaluate_delivery_gate_unlock(audit_ok, bad_note)
                self.assertFalse(gate["unlocked"], bad_note)

            # 4. Tampered carbon_visual_signoff_required=False rejected
            audit_tampered = make_delivery_audit(tdp / "audit-tamper.json", carbon_required=False)
            gate_t = m4.evaluate_delivery_gate_unlock(audit_tampered, "CARBON-GATE4-2026-12-18-PASS")
            self.assertFalse(gate_t["unlocked"])
            self.assertTrue(any("tampered" in r for r in gate_t["reasons"]))

            # 5. Valid audit + valid Carbon signoff file + full rollback trio -> unlocks cleanly
            signoff_md = tdp / "carbon-signoff.md"
            signoff_md.write_text("# Carbon Frame-by-Frame Review\nVerdict: DELIVERY_GATE_PASS\n", encoding="utf-8")
            out_ok = tdp / "r1-unlocked"
            res = m4.stage_route1_recovery(
                shell,
                out_ok,
                backup_dir=bdir,
                require_rollback_backups=True,
                delivery_gate_audit=audit_ok,
                carbon_signoff_note=str(signoff_md),
                require_delivery_unlock=True,
            )
            self.assertTrue(res["delivery_gate"]["unlocked"])
            self.assertTrue(res["rollback_backups"]["complete_trio"])

    def test_sealed_anchor_traversal_route_mixing_idempotency_and_deep_r2_tamper(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            shell = tdp / "shell.img"
            shell.write_bytes(make_boot_v4(8192, 0))
            menu = tdp / "ZizhanMenu.efi"
            menu.write_bytes(make_pe32plus_efi_arm64())

            # Sealed anchor output rejected
            with self.assertRaisesRegex(ValueError, "sealed anchor"):
                m4.stage_route1_recovery(shell, tdp / "m3-standalone-1129", menu)

            # Relative parent traversal rejected
            with self.assertRaisesRegex(ValueError, "traversal"):
                m4.stage_route1_recovery(shell, tdp / "sub" / ".." / "escape", menu)

            # Idempotent repeated Route 1 staging + 0644 perms + zero .tmp
            out_r1 = tdp / "r1-idem"
            m4.stage_route1_recovery(shell, out_r1, menu)
            img1 = (out_r1 / "m4-route1-recovery-rehearsal.img").read_bytes()
            man1 = (out_r1 / "m4-route1-manifest.json").read_bytes()
            m4.stage_route1_recovery(shell, out_r1, menu)
            self.assertEqual((out_r1 / "m4-route1-recovery-rehearsal.img").read_bytes(), img1)
            self.assertEqual((out_r1 / "m4-route1-manifest.json").read_bytes(), man1)
            self.assertEqual((out_r1 / "m4-route1-recovery-rehearsal.img").stat().st_mode & 0o777, 0o644)
            self.assertEqual(list(out_r1.glob("*.tmp")), [])

            # Mixing Route 2 into existing Route 1 directory refused
            shim = bytearray(512)
            shim[56:60] = b"ARMd"
            shim[256:256 + 32] = m4.SHIM_SENTINEL
            shim_p = tdp / "BootShimInverted.bin"
            shim_p.write_bytes(bytes(shim))
            fd_p = tdp / "UEFI.fd"
            fd_p.write_bytes(b"\x55" * m4.UEFI_FD_SIZE)
            dtb_p = tdp / "zizhan.dtb"
            dtb_p.write_bytes(b"\xd0\x0d\xfe\xed" + struct.pack(">I", 128) + b"\x00" * 120)
            stock_p = tdp / "boot_b.stock.img"
            stock_p.write_bytes(make_stock_boot_v4())
            with self.assertRaisesRegex(ValueError, "refusing to mix Route 2"):
                m4.stage_route2_inverted(shim_p, fd_p, dtb_p, stock_p, out_r1, menu)

            # Symlinked rehearsal image rejected by verify_staged_bundle
            sym_bundle = tdp / "sym-bundle"
            sym_bundle.mkdir()
            (sym_bundle / "m4-route1-manifest.json").write_bytes(man1)
            (sym_bundle / "m4-route1-recovery-rehearsal.img").symlink_to(out_r1 / "m4-route1-recovery-rehearsal.img")
            with self.assertRaisesRegex(ValueError, "symlink"):
                m4.verify_staged_bundle(sym_bundle)

            # Deep Route 2 forgery (corrupt embedded Android MZ/ARMd AND recompute outer image sha256) caught
            out_r2 = tdp / "r2-deep"
            r2_res = m4.stage_route2_inverted(shim_p, fd_p, dtb_p, stock_p, out_r2, menu)
            img_p = out_r2 / "m4-route2-inverted-ram-test.img"
            raw = bytearray(img_p.read_bytes())
            and_off = r2_res["android_offset"]
            raw[4096 + and_off + 56:4096 + and_off + 60] = b"BAD!"
            img_p.write_bytes(bytes(raw))
            man_p = out_r2 / "m4-route2-manifest.json"
            m_obj = json.loads(man_p.read_text(encoding="utf-8"))
            m_obj["rehearsal_image"]["sha256"] = hashlib.sha256(bytes(raw)).hexdigest()
            man_p.write_text(json.dumps(m_obj, indent=2), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "embedded Android kernel"):
                m4.verify_staged_bundle(out_r2)

    def test_cli_verify_backups_and_blocked_stage(self):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            bdir = tdp / "bk"
            shas = make_backup_trio(bdir, gzip_files=True, include_recovery=True)
            out_buf, err_buf = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                rc = m4.main([
                    "verify-backups",
                    "--backup-dir", str(bdir),
                    "--expected-boot-b-sha256", shas["boot_b"],
                ])
            self.assertEqual(rc, 0, err_buf.getvalue())
            parsed = json.loads(out_buf.getvalue())
            self.assertTrue(parsed["ok"] and parsed["complete_trio"])

            shell = tdp / "shell.img"
            shell.write_bytes(make_boot_v4(8192, 0))
            out_buf2, err_buf2 = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_buf2), contextlib.redirect_stderr(err_buf2):
                rc_blk = m4.main([
                    "stage-route1",
                    "--uefi-shell", str(shell),
                    "--out-dir", str(tdp / "cli-blk"),
                    "--require-delivery-unlock",
                ])
            self.assertEqual(rc_blk, 1)
            self.assertIn("BLOCKED_BY_CARBON_DELIVERY_GATE", err_buf2.getvalue())
            self.assertFalse((tdp / "cli-blk").exists())


if __name__ == "__main__":
    unittest.main()
