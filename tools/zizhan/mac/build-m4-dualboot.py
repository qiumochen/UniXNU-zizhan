#!/usr/bin/env python3
"""DU-803 / DU-806: Zizhan M4 Dualboot Route 1 (recovery_b 100 MiB v4) & Route 2 validator/packer.

Strictly host-only: NEVER calls adb/fastboot and NEVER touches any physical partition.
Validates Android Boot Image v4 invariants required by stock MIX Fold 2 abl_b:
  - magic == b'ANDROID!'
  - header_version == 4
  - kernel_size > 0 (mandatory so abl_b enters 'Booting Into Recovery Mode' on recovery_b)
  - total_size <= 100 MiB (104,857,600 B) for Route 1 recovery_b, or <= 192 MiB for Route 2 boot_b
  - optional companion PE32+ AArch64 EFI check for ZizhanMenu.efi (MZ + PE machine 0xAA64)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import struct
import sys
import tempfile
import zlib

SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _atomic_write_bytes(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_write_text(path: pathlib.Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))

BOOT_MAGIC = b"ANDROID!"
BOOT_V4_HEADER_SIZE = 1584
PAGE_SIZE = 4096
RECOVERY_B_MAX_BYTES = 100 * 1024 * 1024
BOOT_B_MAX_BYTES = 192 * 1024 * 1024
PE_MACHINE_ARM64 = 0xAA64
UEFI_FD_SIZE = 0x300000
ANDROID_ALIGN = 2 * 1024 * 1024
SHIM_SENTINEL = struct.pack("<4Q",
                            0x1111111111111111,
                            0x2222222222222222,
                            0x3333333333333333,
                            0x4444444444444444)


def align_up(value: int, unit: int) -> int:
    return (value + unit - 1) // unit * unit


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def inspect_boot_v4(path: pathlib.Path, max_bytes: int, require_kernel: bool = True) -> dict:
    data = path.read_bytes()
    size = len(data)
    if size < PAGE_SIZE:
        raise ValueError(f"boot image too small: {size} bytes")
    magic = data[:8]
    if magic != BOOT_MAGIC:
        raise ValueError(f"bad boot magic: {magic!r}")
    kernel_size, ramdisk_size, os_version, header_size = struct.unpack_from("<4I", data, 8)
    header_version = struct.unpack_from("<I", data, 40)[0]
    if header_version != 4:
        raise ValueError(f"expected boot header_version=4, got {header_version}")
    if header_size != BOOT_V4_HEADER_SIZE:
        raise ValueError(f"unexpected v4 header_size={header_size} (expected {BOOT_V4_HEADER_SIZE})")
    if require_kernel and kernel_size == 0:
        raise ValueError("kernel_size == 0 (abl_b requires kernel_size > 0 for recovery_b direct boot)")
    signature_size = struct.unpack_from("<I", data, 1580)[0]
    min_bytes = (
        PAGE_SIZE
        + align_up(kernel_size, PAGE_SIZE)
        + align_up(ramdisk_size, PAGE_SIZE)
        + align_up(signature_size, PAGE_SIZE)
    )
    if size < min_bytes:
        raise ValueError(f"truncated boot v4 image: size={size} < required={min_bytes}")
    if size > max_bytes:
        raise ValueError(f"image size {size} exceeds partition limit {max_bytes}")
    return {
        "path": path.name,
        "size_bytes": size,
        "max_partition_bytes": max_bytes,
        "headroom_bytes": max_bytes - size,
        "header_version": header_version,
        "header_size": header_size,
        "kernel_size": kernel_size,
        "ramdisk_size": ramdisk_size,
        "signature_size": signature_size,
        "os_version": os_version,
        "sha256": hashlib.sha256(data).hexdigest(),
        "abl_recovery_mode_eligible": (header_version == 4 and kernel_size > 0 and size <= RECOVERY_B_MAX_BYTES),
    }


def inspect_pe_arm64(path: pathlib.Path) -> dict:
    data = path.read_bytes()
    if len(data) < 0x100 or data[:2] != b"MZ":
        raise ValueError(f"not a PE/COFF EFI binary: {path.name}")
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off:pe_off + 4] != b"PE\x00\x00":
        raise ValueError(f"invalid PE signature at 0x{pe_off:x}")
    machine = struct.unpack_from("<H", data, pe_off + 4)[0]
    if machine != PE_MACHINE_ARM64:
        raise ValueError(f"expected ARM64 PE machine 0x{PE_MACHINE_ARM64:04x}, got 0x{machine:04x}")
    return {
        "path": path.name,
        "size_bytes": len(data),
        "machine": f"0x{machine:04x}",
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def stage_route1_recovery(uefi_shell: pathlib.Path, out_dir: pathlib.Path,
                          menu_efi: pathlib.Path | None = None) -> dict:
    info = inspect_boot_v4(uefi_shell, RECOVERY_B_MAX_BYTES, require_kernel=True)
    menu_info = inspect_pe_arm64(menu_efi) if menu_efi is not None else None
    out_dir.mkdir(parents=True, exist_ok=True)
    rehearsal_img = out_dir / "m4-route1-recovery-rehearsal.img"
    _atomic_write_bytes(rehearsal_img, uefi_shell.read_bytes())
    manifest = {
        "route": "route1_recovery_b_isolated",
        "zero_partition_write_enforced": True,
        "uefi_shell": info,
        "rehearsal_image": rehearsal_img.name,
        "ram_rehearsal_cmd": f"fastboot boot {rehearsal_img.name}",
        "user_present_flash_cmd": "fastboot flash recovery_b m4-route1-recovery-rehearsal.img",
        "user_present_rollback_cmd": "fastboot boot boot_b.stock.img",
    }
    if menu_info is not None:
        manifest["menu_efi"] = menu_info
    _atomic_write_text(out_dir / "m4-route1-manifest.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


def stage_route2_inverted(shim_path: pathlib.Path, uefi_fd_path: pathlib.Path,
                          dtb_path: pathlib.Path, stock_boot_path: pathlib.Path,
                          out_dir: pathlib.Path, menu_efi: pathlib.Path | None = None) -> dict:
    """Assemble a compact pure-RAM Route 2 inverted BootShim image (0 ms default Android).

    Layout (kernel field, uncompressed, PongFatSize=0 for dynamic UFS ESP loading):
      BootShimInverted | UEFI FD (3 MiB) | DTB | 2 MiB align pad | stock Android Image
    Ramdisk preserves stock boot_b ramdisk untouched.
    """
    stock_info = inspect_boot_v4(stock_boot_path, BOOT_B_MAX_BYTES, require_kernel=True)
    menu_info = inspect_pe_arm64(menu_efi) if menu_efi is not None else None
    stock_raw = stock_boot_path.read_bytes()
    k_size = stock_info["kernel_size"]
    r_size = stock_info["ramdisk_size"]
    stock_kernel = stock_raw[PAGE_SIZE:PAGE_SIZE + k_size]
    ramdisk_at = PAGE_SIZE + align_up(k_size, PAGE_SIZE)
    stock_ramdisk = stock_raw[ramdisk_at:ramdisk_at + r_size]
    if stock_kernel[:2] != b"MZ" or stock_kernel[56:60] != b"ARMd":
        raise ValueError("stock Android kernel missing ARM64 Linux Image header (MZ + ARMd)")

    shim_raw = bytearray(shim_path.read_bytes())
    sentinel_at = shim_raw.find(SHIM_SENTINEL)
    if sentinel_at < 64 or sentinel_at + 48 > len(shim_raw):
        raise ValueError("BootShimInverted.bin missing valid 64-bit patch sentinel table (offset >= 64)")
    if shim_raw.find(SHIM_SENTINEL, sentinel_at + 1) >= 0:
        raise ValueError("BootShimInverted.bin has duplicate patch sentinel table")
    if shim_raw[56:60] != b"ARMd":
        raise ValueError("BootShimInverted.bin missing ARM64 kernel header (REQUIRES_KERNEL_HEADER=1)")

    fd_raw = uefi_fd_path.read_bytes()
    if len(fd_raw) != UEFI_FD_SIZE:
        raise ValueError(f"UEFI FD size {len(fd_raw)} != expected {UEFI_FD_SIZE}")
    dtb_raw = dtb_path.read_bytes()
    if len(dtb_raw) < 64 or dtb_raw[:4] != b"\xd0\x0d\xfe\xed":
        raise ValueError("DTB missing FDT magic 0xd00dfeed")
    fdt_totalsize = struct.unpack_from(">I", dtb_raw, 4)[0]
    if fdt_totalsize < 64 or fdt_totalsize > len(dtb_raw):
        raise ValueError(f"truncated/invalid DTB: fdt_totalsize={fdt_totalsize}, file={len(dtb_raw)}")

    prefix = bytes(shim_raw) + fd_raw + dtb_raw
    android_offset = align_up(len(prefix), ANDROID_ALIGN)
    pad = bytes(android_offset - len(prefix))
    field = bytearray(prefix + pad + stock_kernel)
    total_aligned = PAGE_SIZE + align_up(len(field), PAGE_SIZE) + align_up(r_size, PAGE_SIZE)
    if total_aligned > BOOT_B_MAX_BYTES:
        raise ValueError(
            f"Route 2 assembled image {total_aligned} bytes exceeds boot_b budget {BOOT_B_MAX_BYTES}"
        )

    android_crc = zlib.crc32(stock_kernel) & 0xFFFFFFFF
    struct.pack_into("<Q", field, 16, len(field))  # _StackSize
    struct.pack_into("<6Q", field, sentinel_at,
                     android_offset, 0, 0, 0, len(stock_kernel), android_crc)

    if field[android_offset:android_offset + 2] != b"MZ" or field[android_offset + 56:android_offset + 60] != b"ARMd":
        raise ValueError("patched Route 2 field Android Image check failed")

    header = bytearray(stock_raw[:PAGE_SIZE])
    struct.pack_into("<I", header, 8, len(field))
    struct.pack_into("<I", header, 12, len(stock_ramdisk))
    struct.pack_into("<I", header, 1580, 0)  # no v4 signature section in compact RAM test image

    out_dir.mkdir(parents=True, exist_ok=True)
    out_img = out_dir / "m4-route2-inverted-ram-test.img"
    img_bytes = (
        bytes(header)
        + bytes(field)
        + bytes(align_up(len(field), PAGE_SIZE) - len(field))
        + stock_ramdisk
        + bytes(align_up(len(stock_ramdisk), PAGE_SIZE) - len(stock_ramdisk))
    )
    _atomic_write_bytes(out_img, img_bytes)
    img_info = inspect_boot_v4(out_img, BOOT_B_MAX_BYTES, require_kernel=True)
    manifest = {
        "route": "route2_inverted_bootshim_0ms_android_default",
        "zero_partition_write_enforced": True,
        "pongfat_embedded_bytes": 0,
        "android_offset": android_offset,
        "android_size": len(stock_kernel),
        "android_crc32": f"0x{android_crc:08x}",
        "rehearsal_image": img_info,
        "ram_rehearsal_cmd": f"fastboot boot {out_img.name}",
        "expected_default_behavior": "0 ms straight jump to stock Android (no magic trigger)",
    }
    if menu_info is not None:
        manifest["menu_efi"] = menu_info
    _atomic_write_text(out_dir / "m4-route2-manifest.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


def verify_staged_bundle(bundle_dir: pathlib.Path,
                         stock_boot: pathlib.Path | None = None,
                         menu_efi: pathlib.Path | None = None) -> dict:
    """Host-only integrity & rollback readiness self-check for staged M4 bundles."""
    r1_manifest = bundle_dir / "m4-route1-manifest.json"
    r2_manifest = bundle_dir / "m4-route2-manifest.json"
    if r1_manifest.is_file() and r2_manifest.is_file():
        raise ValueError(f"ambiguous bundle: both Route 1 and Route 2 manifests exist in {bundle_dir}")
    if r1_manifest.is_file():
        manifest_path = r1_manifest
        route_kind = "route1"
        max_bytes = RECOVERY_B_MAX_BYTES
    elif r2_manifest.is_file():
        manifest_path = r2_manifest
        route_kind = "route2"
        max_bytes = BOOT_B_MAX_BYTES
    else:
        raise ValueError(f"no m4-route1/route2 manifest found in {bundle_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("manifest JSON must be an object")
    if manifest.get("zero_partition_write_enforced") is not True:
        raise ValueError("manifest missing zero_partition_write_enforced=true guard")

    if route_kind == "route1":
        img_name = manifest.get("rehearsal_image")
        expected_sha = (manifest.get("uefi_shell") or {}).get("sha256")
    else:
        img_info_m = manifest.get("rehearsal_image") or {}
        if not isinstance(img_info_m, dict):
            raise ValueError("manifest rehearsal_image must be an object")
        img_name = img_info_m.get("path")
        expected_sha = img_info_m.get("sha256")

    if not isinstance(img_name, str) or not img_name or pathlib.Path(img_name).name != img_name or img_name in (".", ".."):
        raise ValueError(f"unsafe or missing rehearsal_image name: {img_name!r}")
    if not isinstance(expected_sha, str) or not SHA256_HEX_RE.fullmatch(expected_sha):
        raise ValueError("manifest missing valid 64-hex rehearsal image sha256")
    img_path = bundle_dir / img_name
    if not img_path.is_file():
        raise ValueError(f"rehearsal image missing: {img_name}")
    live_info = inspect_boot_v4(img_path, max_bytes, require_kernel=True)
    if live_info["sha256"].lower() != expected_sha.lower():
        raise ValueError(
            f"rehearsal image sha256 mismatch: expected={expected_sha[:12]} live={live_info['sha256'][:12]}"
        )

    result: dict = {
        "ok": True,
        "route": route_kind,
        "manifest": manifest_path.name,
        "rehearsal_image": live_info,
    }

    if menu_efi is not None:
        efi_info = inspect_pe_arm64(menu_efi)
        exp_efi = (manifest.get("menu_efi") or {}).get("sha256") if isinstance(manifest.get("menu_efi"), dict) else None
        if not isinstance(exp_efi, str) or not SHA256_HEX_RE.fullmatch(exp_efi):
            raise ValueError("manifest missing valid menu_efi.sha256 while --menu-efi was requested")
        if efi_info["sha256"].lower() != exp_efi.lower():
            raise ValueError(
                f"menu_efi sha256 mismatch: expected={exp_efi[:12]} live={efi_info['sha256'][:12]}"
            )
        result["menu_efi"] = efi_info

    if stock_boot is not None:
        stock_info = inspect_boot_v4(stock_boot, BOOT_B_MAX_BYTES, require_kernel=True)
        stock_raw = stock_boot.read_bytes()
        k_size = stock_info["kernel_size"]
        stock_kernel = stock_raw[PAGE_SIZE:PAGE_SIZE + k_size]
        if stock_kernel[:2] != b"MZ" or stock_kernel[56:60] != b"ARMd":
            raise ValueError("rollback stock boot image missing ARM64 Linux Image header (MZ + ARMd)")
        if route_kind == "route2":
            exp_sz = manifest.get("android_size")
            exp_crc = manifest.get("android_crc32")
            actual_crc = f"0x{zlib.crc32(stock_kernel) & 0xFFFFFFFF:08x}"
            if exp_sz != len(stock_kernel) or not isinstance(exp_crc, str) or exp_crc.lower() != actual_crc:
                raise ValueError(
                    f"Route 2 stock_boot mismatch: expected size={exp_sz} crc={exp_crc}, "
                    f"got size={len(stock_kernel)} crc={actual_crc}"
                )
        result["rollback_stock_boot"] = stock_info

    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_r1 = sub.add_parser("stage-route1", help="Validate and stage Route 1 recovery_b v4 rehearsal bundle")
    p_r1.add_argument("--uefi-shell", required=True, type=pathlib.Path)
    p_r1.add_argument("--out-dir", required=True, type=pathlib.Path)
    p_r1.add_argument("--menu-efi", type=pathlib.Path)

    p_r2 = sub.add_parser("stage-route2", help="Assemble Route 2 inverted BootShim pure-RAM test image")
    p_r2.add_argument("--shim", required=True, type=pathlib.Path)
    p_r2.add_argument("--uefi-fd", required=True, type=pathlib.Path)
    p_r2.add_argument("--dtb", required=True, type=pathlib.Path)
    p_r2.add_argument("--stock-boot", required=True, type=pathlib.Path)
    p_r2.add_argument("--out-dir", required=True, type=pathlib.Path)
    p_r2.add_argument("--menu-efi", type=pathlib.Path)

    p_v = sub.add_parser("verify-v4", help="Verify an Android v4 image against partition limits")
    p_v.add_argument("image", type=pathlib.Path)
    p_v.add_argument("--partition", choices=("recovery_b", "boot_b"), default="recovery_b")

    p_vb = sub.add_parser("verify-bundle", help="Verify staged M4 manifest, image SHA-256, EFI & stock rollback")
    p_vb.add_argument("bundle_dir", type=pathlib.Path)
    p_vb.add_argument("--stock-boot", type=pathlib.Path)
    p_vb.add_argument("--menu-efi", type=pathlib.Path)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "stage-route1":
            res = stage_route1_recovery(args.uefi_shell, args.out_dir, args.menu_efi)
            print(json.dumps(res, indent=2))
            return 0
        if args.cmd == "stage-route2":
            res = stage_route2_inverted(args.shim, args.uefi_fd, args.dtb,
                                        args.stock_boot, args.out_dir, args.menu_efi)
            print(json.dumps(res, indent=2))
            return 0
        if args.cmd == "verify-v4":
            limit = RECOVERY_B_MAX_BYTES if args.partition == "recovery_b" else BOOT_B_MAX_BYTES
            res = inspect_boot_v4(args.image, limit, require_kernel=True)
            print(json.dumps(res, indent=2))
            return 0
        if args.cmd == "verify-bundle":
            res = verify_staged_bundle(args.bundle_dir, args.stock_boot, args.menu_efi)
            print(json.dumps(res, indent=2))
            return 0
        return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
