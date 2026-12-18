#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unit tests for tools/zizhan/mac/check-m3-standalone.py (offline, zero hardware)."""
import gzip
import hashlib
import importlib.util
import json
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/check-m3-standalone.py"
spec = importlib.util.spec_from_file_location("check_m3", MOD_PATH)
check_m3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_m3)

PART = check_m3.PARTITION_BYTES
PAGE = check_m3.PAGE_BYTES


def make_fixture(tmp: Path) -> tuple[Path, Path, Path]:
    # Build a valid synthetic 192 MiB M3 A' image + manifest + backup boot_b.img.gz using sparse/seek writes where possible
    img = tmp / "pong-xnu-aprime.img"
    stock_sha = "754e6bd04ab9f7a24cd26b4b9aa5c974ff6333156c98aa30317d61a2c1f1a7c3"

    fat_payload = (b'version = 1\n[boot]\ndefault = "android"\npath = "DarwinBoot24.efi"\n').ljust(8192, b"\x00")
    fat_crc = zlib.crc32(fat_payload) & 0xFFFFFFFF
    pf_hdr = bytearray(4096)
    pf_hdr[:8] = b"PONGFAT1"
    struct.pack_into("<QI", pf_hdr, 16, len(fat_payload), fat_crc)
    pongfat = bytes(pf_hdr) + fat_payload

    symbols = {
        "_Head": 0, "_StackSize": 8, "_AndroidOffset": 16,
        "_PongFatOffset": 24, "_PongFatSize": 32, "_FdOffset": 40, "_Payload": 64,
    }
    pongfat_off = 4032  # 64 + 4032 = 4096
    fd_off = pongfat_off + len(pongfat)
    android_off = 0x400000
    k_field_bytes = android_off + 4096
    ramdisk_bytes = 8192
    ramdisk_off = PAGE + k_field_bytes
    sig_off = ramdisk_off + ramdisk_bytes
    vbmeta_off = sig_off + PAGE
    orig_sz = sig_off + PAGE

    shim = bytearray(64)
    struct.pack_into("<Q", shim, symbols["_StackSize"], k_field_bytes)
    struct.pack_into("<Q", shim, symbols["_AndroidOffset"], android_off)
    struct.pack_into("<Q", shim, symbols["_PongFatOffset"], pongfat_off)
    struct.pack_into("<Q", shim, symbols["_PongFatSize"], len(pongfat))
    struct.pack_into("<Q", shim, symbols["_FdOffset"], fd_off)

    hdr = bytearray(PAGE)
    hdr[:8] = b"ANDROID!"
    struct.pack_into("<2I", hdr, 8, k_field_bytes, ramdisk_bytes)
    struct.pack_into("<I", hdr, 20, 1584)
    struct.pack_into("<I", hdr, 40, 4)

    and_hdr = bytearray(64)
    and_hdr[:2] = b"MZ"
    and_hdr[56:60] = b"ARMd"

    footer = struct.pack(">4sIIQQQ28s", b"AVBf", 1, 0, orig_sz, vbmeta_off, 0x380, b"")

    with open(img, "wb") as f:
        f.truncate(PART)
        f.seek(0)
        f.write(hdr)
        f.seek(PAGE)
        f.write(shim)
        f.seek(PAGE + symbols["_Payload"] + pongfat_off)
        f.write(pongfat)
        f.seek(PAGE + android_off)
        f.write(and_hdr)
        f.seek(PART - 64)
        f.write(footer)

    img_sha = check_m3.sha256_file(img)
    manifest = {
        "format": "zizhan-m3-aprime-boot-v1",
        "inputs": {
            "uefi_fd": {"path": "/synthetic/SILICIUM_UEFI.fd", "bytes": 0x300000, "sha256": "0" * 64},
            "dtb": {"path": "/synthetic/zizhan.dtb", "bytes": 4096, "sha256": "1" * 64},
            "ios_image": {"path": "/synthetic/ios.img", "bytes": 65536, "sha256": "2" * 64},
            "stock_boot": {"path": str(tmp / "stock_boot_b.img"), "bytes": PART, "sha256": stock_sha},
        },
        "bootshim": {"bytes": len(shim), "sha256": "3" * 64, "symbols": symbols},
        "android_handoff": {"bytes": 1536, "sha256": "4" * 64},
        "pongfat": {"bytes": len(pongfat), "sha256": hashlib.sha256(pongfat).hexdigest()},
        "layout": {
            "kind": "pongfat-first", "direct": 0, "fdt_patch": 1, "android": 1,
            "ramdisk_kind": "stock", "pongfat_in_field": 1,
            "fd_offset": fd_off, "default_entry": "android",
            "kernel_field_bytes": k_field_bytes, "android_offset": android_off,
            "pongfat_offset": pongfat_off, "ramdisk_offset": ramdisk_off,
            "ramdisk_bytes": ramdisk_bytes, "signature_offset": sig_off,
            "vbmeta_offset": vbmeta_off, "original_image_size": orig_sz,
            "partition_bytes": PART,
        },
        "output": {"path": str(img), "bytes": PART, "sha256": img_sha},
    }
    manifest_path = tmp / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2))
    return img, manifest_path, Path(manifest["inputs"]["stock_boot"]["path"])


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="zizhan-m3-test-") as td:
        tmp = Path(td)
        img, manifest_path, _ = make_fixture(tmp)

        # 1. Valid package passes full verification and emits gated scripts
        scripts_dir = tmp / "scripts"
        summary = check_m3.verify_m3_package(manifest_path, check_sha=True)
        assert summary["default_entry"] == "android" and summary["layout"] == "pongfat-first"
        check_m3.emit_scripts(scripts_dir, manifest_path, summary)

        # 2. Both emitted scripts MUST refuse execution without ZIZHAN_USER_PRESENT=yes
        for sname in ("run-m3-ram-test.sh", "rollback-boot-b.sh"):
            sp = scripts_dir / sname
            r = subprocess.run(["bash", str(sp)], capture_output=True, text=True)
            assert r.returncode == 2 and "ZIZHAN_USER_PRESENT=yes" in r.stdout, (sname, r.returncode, r.stdout)

        # 3. Corrupting PONGFAT payload fails CRC32 check
        with open(img, "r+b") as f:
            f.seek(PAGE + 64 + 4032 + 4096 + 10)
            f.write(b"X")
        try:
            check_m3.verify_m3_package(manifest_path, check_sha=False)
            raise AssertionError("expected PONGFAT CRC32 failure")
        except ValueError as e:
            assert "CRC32" in str(e), e

        # Restore byte and corrupt ARMd magic -> fails Android ARM64 header check
        img, manifest_path, _ = make_fixture(tmp)
        with open(img, "r+b") as f:
            f.seek(PAGE + 0x400000 + 56)
            f.write(b"BAD!")
        try:
            check_m3.verify_m3_package(manifest_path, check_sha=False)
            raise AssertionError("expected Android ARM64 Image failure")
        except ValueError as e:
            assert "Android ARM64 Image" in str(e), e

        # 4. Phase 83 hardening: PONGFAT1 header tampering must be caught under --no-sha via pongfat.sha256
        img, manifest_path, _ = make_fixture(tmp)
        with open(img, "r+b") as f:
            f.seek(PAGE + 64 + 4032 + 128)
            f.write(b"\xff")
        try:
            check_m3.verify_m3_package(manifest_path, check_sha=False)
            raise AssertionError("expected PONGFAT SHA-256 failure on header tamper")
        except ValueError as e:
            assert "PONGFAT SHA-256 mismatch" in str(e), e

        # 5. Phase 83 hardening: malformed stock_boot SHA-256 and non-dict manifest rejected cleanly
        img, manifest_path, _ = make_fixture(tmp)
        bad_m = json.loads(manifest_path.read_text())
        bad_m["inputs"]["stock_boot"]["sha256"] = "not-a-sha"
        bad_m_path = tmp / "bad-sha-manifest.json"
        bad_m_path.write_text(json.dumps(bad_m))
        try:
            check_m3.verify_m3_package(bad_m_path, check_sha=False)
            raise AssertionError("expected invalid SHA-256 failure")
        except ValueError as e:
            assert "invalid SHA-256" in str(e), e

        list_m_path = tmp / "list-manifest.json"
        list_m_path.write_text("[]")
        try:
            check_m3.verify_m3_package(list_m_path, check_sha=False)
            raise AssertionError("expected non-dict manifest failure")
        except ValueError as e:
            assert "JSON object" in str(e), e

        # 6. Phase 83 hardening: emit_scripts refuses sealed anchor output and shell-quotes special paths
        summary = check_m3.verify_m3_package(manifest_path, check_sha=True)
        sealed_dir = tmp / "m3-standalone-1129"
        try:
            check_m3.emit_scripts(sealed_dir, manifest_path, summary)
            raise AssertionError("expected sealed anchor refusal")
        except ValueError as e:
            assert "sealed anchor" in str(e), e

        spaced_dir = tmp / "scripts with $dollar"
        tricky_summary = dict(summary)
        tricky_summary["stock_boot_path"] = "/tmp/boot $(id).img"
        check_m3.emit_scripts(spaced_dir, manifest_path, tricky_summary)
        rb_text = (spaced_dir / "rollback-boot-b.sh").read_text(encoding="utf-8")
        assert "STOCK='/tmp/boot $(id).img'" in rb_text, rb_text
        assert f'"{PART}"' in rb_text and '[ ! -L "$STOCK" ]' in rb_text, rb_text
        r = subprocess.run(["bash", "-n", str(spaced_dir / "rollback-boot-b.sh")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        r2 = subprocess.run(["bash", "-n", str(spaced_dir / "run-m3-ram-test.sh")], capture_output=True, text=True)
        assert r2.returncode == 0, r2.stderr

        # 7. RQ4 hardening: idempotent emit_scripts + 0755 perms + zero leftover .tmp files
        rb_before = (spaced_dir / "rollback-boot-b.sh").read_bytes()
        ram_before = (spaced_dir / "run-m3-ram-test.sh").read_bytes()
        check_m3.emit_scripts(spaced_dir, manifest_path, tricky_summary)
        assert (spaced_dir / "rollback-boot-b.sh").read_bytes() == rb_before
        assert (spaced_dir / "run-m3-ram-test.sh").read_bytes() == ram_before
        assert not list(spaced_dir.glob("*.tmp"))
        assert ((spaced_dir / "rollback-boot-b.sh").stat().st_mode & 0o777) == 0o755

        # 8. RQ4 hardening: require_backup blocks without backup; complete stock trio passes; missing recovery_b fails
        img, manifest_path, _ = make_fixture(tmp)
        try:
            check_m3.verify_m3_package(manifest_path, check_sha=False, require_backup=True)
            raise AssertionError("expected require_backup refusal")
        except ValueError as e:
            assert "rollback backup verification required" in str(e), e

        # Build synthetic stock backup trio whose boot_b matches manifest stock_boot sha256
        stock_b_raw = bytearray(PART)
        stock_b_raw[0:8] = b"ANDROID!"
        struct.pack_into("<4I", stock_b_raw, 8, 8192, 4096, 0, 1584)
        struct.pack_into("<I", stock_b_raw, 40, 4)
        stock_b_raw[PAGE:PAGE + 2] = b"MZ"
        stock_b_raw[PAGE + 56:PAGE + 60] = b"ARMd"
        real_stock_b_sha = hashlib.sha256(stock_b_raw).hexdigest()

        m_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        m_data["inputs"]["stock_boot"]["sha256"] = real_stock_b_sha
        manifest_path.write_text(json.dumps(m_data, indent=2), encoding="utf-8")

        bdir = tmp / "stock-backups"
        bdir.mkdir()
        raw_boot_b = tmp / "boot_b.stock.img"
        raw_boot_b.write_bytes(stock_b_raw)
        # Raw boot_b backup passes
        s_raw = check_m3.verify_m3_package(
            manifest_path, check_sha=False, backup_boot_raw=raw_boot_b, require_backup=True
        )
        assert s_raw["backup_verified"] is True

        # Incomplete backup_dir (missing recovery_b) must fail hard
        for part in ("boot_a", "boot_b"):
            (bdir / f"{part}.img.gz").write_bytes(gzip.compress(bytes(stock_b_raw), mtime=0))
        try:
            check_m3.verify_m3_package(manifest_path, check_sha=False, backup_dir=bdir, require_backup=True)
            raise AssertionError("expected incomplete backup trio refusal")
        except ValueError as e:
            assert "missing recovery_b" in str(e), e

        # Add valid GKI recovery_b (k_sz=0, r_sz=8192) -> complete trio passes
        rec_raw = bytearray(4096 + 8192)
        rec_raw[0:8] = b"ANDROID!"
        struct.pack_into("<4I", rec_raw, 8, 0, 8192, 0, 1584)
        struct.pack_into("<I", rec_raw, 40, 4)
        (bdir / "recovery_b.img.gz").write_bytes(gzip.compress(bytes(rec_raw), mtime=0))
        s_trio = check_m3.verify_m3_package(manifest_path, check_sha=False, backup_dir=bdir, require_backup=True)
        assert s_trio["backup_verified"] is True
        assert s_trio["rollback_backups"]["complete_trio"] is True

        # 9. RQ4 hardening: Carbon delivery gate hard block & unlock (and zero writes on blocked CLI --emit-scripts)
        audit_fail = tmp / "audit-fail.json"
        audit_fail.write_text(json.dumps({
            "schema": "zizhan-delivery-gate-audit-v1",
            "machine_verdict": "MACHINE_FAIL",
            "blocking_failure_count": 1,
            "blocking_failures": ["wave2_delivery:audio_timeline"],
            "carbon_visual_signoff_required": True,
            "visual_review_png_count": 3,
            "waves": {"wave1_obs15_16": {"ok": True}, "wave2_delivery": {"ok": False}},
        }), encoding="utf-8")
        blocked_out = tmp / "blocked-scripts"
        r_blk = subprocess.run(
            [
                "python3", str(MOD_PATH),
                "--manifest", str(manifest_path),
                "--no-sha",
                "--delivery-gate-audit", str(audit_fail),
                "--carbon-signoff-note", "CARBON-GATE4-2026-12-18-PASS",
                "--require-delivery-unlock",
                "--emit-scripts", str(blocked_out),
            ],
            capture_output=True,
            text=True,
        )
        assert r_blk.returncode != 0 and "BLOCKED_BY_CARBON_DELIVERY_GATE" in r_blk.stderr, (r_blk.returncode, r_blk.stderr)
        assert not blocked_out.exists(), "blocked delivery gate must not create emit-scripts output dir"

        audit_pass = tmp / "audit-pass.json"
        audit_pass.write_text(json.dumps({
            "schema": "zizhan-delivery-gate-audit-v1",
            "machine_verdict": "MACHINE_PASS",
            "blocking_failure_count": 0,
            "blocking_failures": [],
            "carbon_visual_signoff_required": True,
            "visual_review_png_count": 3,
            "visual_review_pngs": [{"path": "a.png"}, {"path": "b.png"}, {"path": "c.png"}],
            "waves": {"wave1_obs15_16": {"ok": True}, "wave2_delivery": {"ok": True}},
            "out_dir_audit": {"ok": True},
        }), encoding="utf-8")
        s_unlock = check_m3.verify_m3_package(
            manifest_path,
            check_sha=False,
            delivery_gate_audit=audit_pass,
            carbon_signoff_note="CARBON-GATE4-2026-12-18-PASS",
            require_delivery_unlock=True,
        )
        assert s_unlock["delivery_gate"]["unlocked"] is True

        # 10. RQ4 hardening: path traversal in output.path and symlinked image rejected
        trav_m = json.loads(manifest_path.read_text(encoding="utf-8"))
        trav_m["output"]["path"] = "../escape.img"
        trav_p = tmp / "trav-manifest.json"
        trav_p.write_text(json.dumps(trav_m), encoding="utf-8")
        try:
            check_m3.verify_m3_package(trav_p, check_sha=False)
            raise AssertionError("expected output.path traversal refusal")
        except ValueError as e:
            assert "traversal" in str(e), e

        sym_img = tmp / "sym-aprime.img"
        sym_img.symlink_to(img)
        sym_m = json.loads(manifest_path.read_text(encoding="utf-8"))
        sym_m["output"]["path"] = str(sym_img)
        sym_p = tmp / "sym-manifest.json"
        sym_p.write_text(json.dumps(sym_m), encoding="utf-8")
        try:
            check_m3.verify_m3_package(sym_p, check_sha=False)
            raise AssertionError("expected symlink refusal")
        except ValueError as e:
            assert "symlink" in str(e), e

    print("PASS m3-standalone-preflight: header/PONGFAT-CRC+SHA/ARMd/AVBf/backup-trio/delivery-gate/traversal/idempotency checks and ZIZHAN_USER_PRESENT gate")


if __name__ == "__main__":
    main()
