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
import pathlib
import shutil
import struct
import sys

BOOT_MAGIC = b"ANDROID!"
BOOT_V4_HEADER_SIZE = 1584
PAGE_SIZE = 4096
RECOVERY_B_MAX_BYTES = 100 * 1024 * 1024
BOOT_B_MAX_BYTES = 192 * 1024 * 1024
PE_MACHINE_ARM64 = 0xAA64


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
    out_dir.mkdir(parents=True, exist_ok=True)
    rehearsal_img = out_dir / "m4-route1-recovery-rehearsal.img"
    shutil.copy2(uefi_shell, rehearsal_img)
    manifest = {
        "route": "route1_recovery_b_isolated",
        "zero_partition_write_enforced": True,
        "uefi_shell": info,
        "rehearsal_image": rehearsal_img.name,
        "ram_rehearsal_cmd": f"fastboot boot {rehearsal_img.name}",
        "user_present_flash_cmd": "fastboot flash recovery_b m4-route1-recovery-rehearsal.img",
        "user_present_rollback_cmd": "fastboot boot boot_b.stock.img",
    }
    if menu_efi is not None:
        manifest["menu_efi"] = inspect_pe_arm64(menu_efi)
    (out_dir / "m4-route1-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_r1 = sub.add_parser("stage-route1", help="Validate and stage Route 1 recovery_b v4 rehearsal bundle")
    p_r1.add_argument("--uefi-shell", required=True, type=pathlib.Path)
    p_r1.add_argument("--out-dir", required=True, type=pathlib.Path)
    p_r1.add_argument("--menu-efi", type=pathlib.Path)

    p_v = sub.add_parser("verify-v4", help="Verify an Android v4 image against partition limits")
    p_v.add_argument("image", type=pathlib.Path)
    p_v.add_argument("--partition", choices=("recovery_b", "boot_b"), default="recovery_b")

    args = ap.parse_args(argv)
    if args.cmd == "stage-route1":
        res = stage_route1_recovery(args.uefi_shell, args.out_dir, args.menu_efi)
        print(json.dumps(res, indent=2))
        return 0
    if args.cmd == "verify-v4":
        limit = RECOVERY_B_MAX_BYTES if args.partition == "recovery_b" else BOOT_B_MAX_BYTES
        res = inspect_boot_v4(args.image, limit, require_kernel=True)
        print(json.dumps(res, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
