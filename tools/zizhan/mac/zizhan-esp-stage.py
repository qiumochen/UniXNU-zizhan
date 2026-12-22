#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
r"""DU-790: Pure-host zero-flash UFS ESP staging & validation tool for UniXNU dynamic loading.

Stages an independent `\EFI\UniXNU\` payload tree (unixnu.toml + kernel.macho + kernel.macho.adt +
optional [[block_slice]] entries + manifest.json) that UniXNU's Config.c (UniXNUConfigLoad) can
load from an external UFS FAT/ESP volume without repacking or reflashing boot_b/recovery_b.

Strictly host-side & zero-flash: NEVER touches phone partitions or sealed anchors.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile
try:
    import tomllib
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    tomllib = None  # type: ignore[assignment]
from typing import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

MIN_FULL_ADT_BYTES = 600_000
DEFAULT_MAX_ESP_BYTES = 128 * 1024 * 1024
DEFAULT_FAT_SIZE_MIB = 256
MIN_FAT32_SIZE_MIB = 34
FAT32_SECTOR_SIZE = 512
FAT32_ALIGNMENT_BYTES = 4096
FAT32_RESERVED_SECTORS = 32
FAT32_NUM_FATS = 2
FAT32_MIN_CLUSTERS = 65525
FAT32_MAX_CLUSTER_VAL = 0x0FFFFFF5
FAT32_EOC = 0x0FFFFFFF
FAT32_ENTRY_MASK = 0x0FFFFFFF
FAT32_DOS_DATE_FIXED = ((2026 - 1980) << 9) | (1 << 5) | 1  # 2026-01-01
FAT32_DOS_TIME_FIXED = 0x0000
FAT32_VOLUME_ID_FIXED = 0x5A495A48  # 'ZIZH'
DEFAULT_FAT32_VOLUME_LABEL = "ZIZHANESP"
DEFAULT_CANDIDATE_TITLE = "iPadOS 18 (zizhan ESP)"
DEFAULT_KNOWN_GOOD_TITLE = "iPadOS 18 (zizhan known-good)"
CANDIDATE_SLOT_ID = "candidate"
KNOWN_GOOD_SLOT_ID = "known-good"
CANDIDATE_KERNEL_REL = "kernel.macho"
KNOWN_GOOD_KERNEL_REL = "kernel-good.macho"
STAGE2_BOOT_EFI_REL = "EFI/BOOT/BOOTAA64.EFI"
PE_MACHINE_ARM64 = 0xAA64
PE32PLUS_MAGIC = 0x20B
PE_SUBSYS_EFI_APP = 10
PE_SUBSYS_EFI_BOOT_DRIVER = 11
PE_SUBSYS_EFI_RUNTIME_DRIVER = 12
STAGE2_EFI_MAX_BYTES = 16 * 1024 * 1024
MACHO64_MAGICS = (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf")
REQUIRED_ESP_FILES = (
    "EFI/UniXNU/kernel.macho",
    "EFI/UniXNU/kernel.macho.adt",
    "EFI/UniXNU/unixnu.toml",
)
KNOWN_GOOD_ESP_FILES = (
    "EFI/UniXNU/kernel-good.macho",
    "EFI/UniXNU/kernel-good.macho.adt",
)
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SHORT_NAME_ALLOWED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789$%'-_@~`!(){}^#&")
_M4_HELPERS = None


def _load_m4_helpers():
    global _M4_HELPERS
    if _M4_HELPERS is None:
        m4_path = Path(__file__).resolve().parent / "build-m4-dualboot.py"
        spec = importlib.util.spec_from_file_location("zizhan_m4_helpers", m4_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load sibling helper: {m4_path.name}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _M4_HELPERS = mod
    return _M4_HELPERS


def _require_regular_file(path: Path, label: str) -> int:
    if path.is_symlink():
        raise ValueError(f"refusing symlink for {label}: {path.name}")
    if not path.is_file():
        raise ValueError(f"{label} not found: {path}")
    return path.stat().st_size


def _validate_toml_basic_string(value: str, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    for ch in value:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch in ('"', "\\"):
            raise ValueError(f"{label} contains forbidden TOML or control character: {ch!r}")
    return value


def _atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_copy_file(src: Path, dst: Path, mode: int = 0o644) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            blk = fh.read(1 << 20)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def parse_block_slice_spec(spec: str) -> dict:
    """Parse PARTITION:NAME:OFFSET:LENGTH[:rw|ro] into a validated [[block_slice]] dict."""
    parts = spec.split(":")
    if len(parts) not in (4, 5):
        raise ValueError(f"malformed --block-slice {spec!r}; expected PART:NAME:OFFSET:LENGTH[:rw|ro]")
    part, name, off_s, len_s = parts[:4]
    mode = parts[4].lower() if len(parts) == 5 else "ro"
    part_s = _validate_toml_basic_string(part.strip(), "block_slice.partition")
    name_s = _validate_toml_basic_string(name.strip(), "block_slice.name")
    if mode not in ("ro", "rw"):
        raise ValueError(f"invalid access mode {mode!r} in --block-slice {spec!r}; expected ro or rw")
    offset = int(off_s, 0)
    length = int(len_s, 0)
    if offset < 0 or length <= 0 or (offset % 4096) != 0 or (length % 4096) != 0:
        raise ValueError(f"offset/length must be 4096-aligned and positive in --block-slice {spec!r}")
    return {
        "partition": part_s,
        "name": name_s,
        "offset": offset,
        "length": length,
        "writable": mode == "rw",
        "enabled": True,
    }


def _validate_slot_boot_args(
    boot_args: str,
    *,
    slot_label: str,
    attended: bool = False,
    require_explicit_dry_flags: bool = False,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Validate cmdline <= 1020 B, TOML safety, and unattended silent invariants for one slot."""
    _validate_toml_basic_string(boot_args, f"{slot_label}.boot_args")
    tokens = [tok for tok in boot_args.split() if tok]
    if not tokens:
        raise ValueError(f"{slot_label} boot_args must not be empty")
    guards.validate_boot_args_bounds(boot_args, [], max_cmdline=1020)
    guards.validate_unattended_args(
        tokens,
        attended=attended,
        max_autoreset=guards.resolve_max_unattended_autoreset(env=env),
    )
    if not attended and require_explicit_dry_flags:
        pulse_vals = guards.lookup_all_uint_bootargs(tokens, "zizhan_pulse_dry")
        if not pulse_vals or any(val != 1 for _tok, val in pulse_vals):
            raise ValueError(
                f"{slot_label} unattended boot_args require explicit zizhan_pulse_dry=1"
            )
        haptics_vals = guards.lookup_all_uint_bootargs(tokens, "zizhan_haptics_dry")
        if not haptics_vals or any(val != 1 for _tok, val in haptics_vals):
            raise ValueError(
                f"{slot_label} unattended boot_args require explicit zizhan_haptics_dry=1"
            )
    return tokens


def parse_unixnu_toml_entries(toml_text: str) -> dict:
    """Parse unixnu.toml (via stdlib tomllib when available, else minimal line parser)."""
    if tomllib is not None:
        try:
            doc = tomllib.loads(toml_text)
        except Exception as exc:
            raise ValueError(f"invalid unixnu.toml syntax: {exc}") from None
        if not isinstance(doc, dict):
            raise ValueError("unixnu.toml root must be a table")
        entries = doc.get("entry")
        if not isinstance(entries, list) or not entries:
            raise ValueError("unixnu.toml missing [[entry]] definitions")
        return doc

    # Minimal fallback for Python < 3.11
    doc: dict = {"boot": {}, "entry": []}
    section = ""
    cur: dict | None = None
    for raw_line in toml_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line == "[boot]":
            section = "boot"
            cur = doc["boot"]
            continue
        if line == "[[entry]]":
            section = "entry"
            cur = {}
            doc["entry"].append(cur)
            continue
        if line.startswith("["):
            section = line
            cur = {}
            continue
        if "=" in line and cur is not None:
            k, v = [p.strip() for p in line.split("=", 1)]
            if v.startswith('"') and v.endswith('"') and len(v) >= 2:
                cur[k] = v[1:-1]
            elif v.isdigit():
                cur[k] = int(v)
            elif v in ("true", "false"):
                cur[k] = v == "true"
    if not doc["entry"]:
        raise ValueError("unixnu.toml missing [[entry]] definitions")
    return doc


def validate_unixnu_toml_unattended(
    toml_text: str,
    *,
    attended: bool = False,
    require_explicit_dry_flags: bool = False,
    env: Mapping[str, str] | None = None,
) -> list[dict]:
    """Validate every [[entry]] in unixnu.toml against cmdline bounds and unattended silent rules."""
    doc = parse_unixnu_toml_entries(toml_text)
    entries = doc.get("entry")
    if not isinstance(entries, list) or not entries:
        raise ValueError("unixnu.toml missing [[entry]] definitions")
    checked: list[dict] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"unixnu.toml entry[{idx}] must be a table")
        etype = entry.get("type")
        if etype != "xnu":
            continue
        slot_id = str(entry.get("id") or f"entry[{idx}]")
        args_str = entry.get("args")
        if not isinstance(args_str, str) or not args_str.strip():
            raise ValueError(f"unixnu.toml slot {slot_id!r} missing non-empty args")
        _validate_slot_boot_args(
            args_str,
            slot_label=slot_id,
            attended=attended,
            require_explicit_dry_flags=require_explicit_dry_flags,
            env=env,
        )
        checked.append({
            "id": slot_id,
            "path": str(entry.get("path") or ""),
            "title": str(entry.get("title") or ""),
            "cmdline_bytes": len(args_str.encode("utf-8")),
        })
    if not checked:
        raise ValueError("unixnu.toml contains no type='xnu' boot entries")
    return checked


def render_unixnu_toml(
    *,
    title: str,
    boot_args: str,
    timeout_s: int = 3,
    kernel_rel: str = CANDIDATE_KERNEL_REL,
    block_slices: Sequence[dict] = (),
    entry_id: str = CANDIDATE_SLOT_ID,
    default_entry: str | int | None = None,
    extra_entries: Sequence[dict] = (),
    driver_efis: Sequence[str] = (),
) -> str:
    _validate_toml_basic_string(title, "title")
    _validate_toml_basic_string(boot_args, "boot_args")
    _validate_toml_basic_string(kernel_rel, "kernel_rel")
    _validate_toml_basic_string(entry_id, "entry_id")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s < 0 or timeout_s > 60:
        raise ValueError(f"timeout_s out of range [0, 60]: {timeout_s}")

    validated_drivers: list[str] = []
    seen_drivers: set[str] = set()
    for drv in driver_efis:
        drv_s = _validate_toml_basic_string(drv, "driver_efi")
        if "/" in drv_s or "\\" in drv_s or ".." in drv_s or not drv_s.lower().endswith(".efi"):
            raise ValueError(f"invalid driver EFI filename: {drv_s!r}")
        if drv_s.lower() in seen_drivers:
            raise ValueError(f"duplicate driver EFI filename: {drv_s!r}")
        seen_drivers.add(drv_s.lower())
        validated_drivers.append(drv_s)

    all_entries: list[dict] = [
        {
            "id": entry_id,
            "title": title,
            "path": kernel_rel,
            "args": boot_args,
        }
    ]
    seen_ids: set[str] = {entry_id}
    for idx, extra in enumerate(extra_entries):
        if not isinstance(extra, dict):
            raise ValueError(f"extra_entries[{idx}] must be a dict")
        ex_id = _validate_toml_basic_string(extra.get("id"), f"extra_entries[{idx}].id")
        if ex_id in seen_ids:
            raise ValueError(f"duplicate entry id {ex_id!r}")
        seen_ids.add(ex_id)
        ex_title = _validate_toml_basic_string(extra.get("title"), f"extra_entries[{idx}].title")
        ex_path = _validate_toml_basic_string(extra.get("path"), f"extra_entries[{idx}].path")
        ex_args = _validate_toml_basic_string(extra.get("args"), f"extra_entries[{idx}].args")
        all_entries.append({
            "id": ex_id,
            "title": ex_title,
            "path": ex_path,
            "args": ex_args,
        })

    default_line: str | None = None
    if default_entry is not None:
        if isinstance(default_entry, bool):
            raise ValueError(f"invalid default_entry: {default_entry!r}")
        if isinstance(default_entry, int):
            if default_entry < 0 or default_entry >= len(all_entries):
                raise ValueError(
                    f"default_entry index {default_entry} out of range [0, {len(all_entries) - 1}]"
                )
            default_line = f"default = {default_entry}"
        elif isinstance(default_entry, str):
            def_id = _validate_toml_basic_string(default_entry, "default_entry")
            if def_id not in seen_ids:
                raise ValueError(
                    f"default_entry {def_id!r} not found among configured entries {sorted(seen_ids)}"
                )
            default_line = f'default = "{def_id}"'
        else:
            raise ValueError(f"invalid default_entry type: {type(default_entry).__name__}")

    lines = [
        "version = 1",
        "",
        "[boot]",
        f"timeout = {timeout_s}",
    ]
    if default_line is not None:
        lines.append(default_line)

    for drv_s in validated_drivers:
        lines.extend(
            [
                "",
                "[[driver]]",
                f'file = "{drv_s}"',
                f'path = "{drv_s}"',
                "connect = false",
            ]
        )

    for ent in all_entries:
        lines.extend(
            [
                "",
                "[[entry]]",
                f'id = "{ent["id"]}"',
                f'title = "{ent["title"]}"',
                'type = "xnu"',
                f'path = "{ent["path"]}"',
                f'args = "{ent["args"]}"',
            ]
        )
    seen_names: set[str] = set()
    for sl in block_slices:
        if not isinstance(sl, dict):
            raise ValueError("block_slice entry must be a dict")
        part_s = _validate_toml_basic_string(sl.get("partition"), "block_slice.partition")
        name_s = _validate_toml_basic_string(sl.get("name"), "block_slice.name")
        if name_s in seen_names:
            raise ValueError(f"duplicate block_slice name {name_s!r}")
        seen_names.add(name_s)
        off = sl.get("offset")
        length = sl.get("length")
        if (
            isinstance(off, bool) or not isinstance(off, int)
            or isinstance(length, bool) or not isinstance(length, int)
            or off < 0 or length <= 0 or (off % 4096) != 0 or (length % 4096) != 0
        ):
            raise ValueError(f"invalid block_slice geometry for {name_s!r}: offset={off!r} length={length!r}")
        lines.extend(
            [
                "",
                "[[block_slice]]",
                f'partition = "{part_s}"',
                f'name = "{name_s}"',
                f"offset = {off}",
                f"length = {length}",
                f'writable = {"true" if sl["writable"] else "false"}',
                f'enabled = {"true" if sl.get("enabled", True) else "false"}',
            ]
        )
    return "\n".join(lines) + "\n"


def validate_macho64_kernel(kernel_path: Path) -> None:
    """Validate 64-bit Mach-O magic and minimum non-truncated kernel size."""
    sz = _require_regular_file(kernel_path, "kernel")
    if sz < 4096:
        raise ValueError(f"truncated Mach-O kernel ({sz} < 4096 bytes): {kernel_path.name}")
    with kernel_path.open("rb") as fh:
        head = fh.read(4)
    if head not in MACHO64_MAGICS:
        raise ValueError(f"invalid 64-bit Mach-O magic {head!r} on {kernel_path.name}")


def validate_macho64_bytes(data: bytes, label: str) -> None:
    """Validate 64-bit Mach-O magic and minimum non-truncated kernel size from bytes."""
    if len(data) < 4096:
        raise ValueError(f"truncated Mach-O kernel ({len(data)} < 4096 bytes): {label}")
    if data[:4] not in MACHO64_MAGICS:
        raise ValueError(f"invalid 64-bit Mach-O magic {data[:4]!r} on {label}")


def validate_pe32plus_arm64_bytes(
    data: bytes,
    label: str,
    *,
    allowed_subsystems: tuple[int, ...] = (
        PE_SUBSYS_EFI_APP,
        PE_SUBSYS_EFI_BOOT_DRIVER,
        PE_SUBSYS_EFI_RUNTIME_DRIVER,
    ),
) -> dict:
    """Validate PE32+ AArch64 (MZ + PE\\0\\0 + machine 0xAA64 + 0x20B + UEFI subsystem) header."""
    if len(data) < 0x100 or data[:2] != b"MZ":
        raise ValueError(f"not a PE/COFF EFI binary (missing MZ): {label}")
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off < 0x40 or pe_off + 24 > len(data) or data[pe_off : pe_off + 4] != b"PE\x00\x00":
        raise ValueError(f"invalid PE signature at 0x{pe_off:x} on {label}")
    machine = struct.unpack_from("<H", data, pe_off + 4)[0]
    if machine != PE_MACHINE_ARM64:
        raise ValueError(
            f"expected ARM64 PE machine 0x{PE_MACHINE_ARM64:04x}, got 0x{machine:04x} on {label}"
        )
    opt_sz = struct.unpack_from("<H", data, pe_off + 20)[0]
    if opt_sz < 70 or pe_off + 24 + opt_sz > len(data):
        raise ValueError(f"truncated or invalid PE32+ optional header (opt_sz={opt_sz}) on {label}")
    opt_magic = struct.unpack_from("<H", data, pe_off + 24)[0]
    if opt_magic != PE32PLUS_MAGIC:
        raise ValueError(
            f"expected PE32+ optional header 0x{PE32PLUS_MAGIC:04x}, got 0x{opt_magic:04x} on {label}"
        )
    subsystem = struct.unpack_from("<H", data, pe_off + 24 + 68)[0]
    if subsystem not in allowed_subsystems:
        raise ValueError(
            f"unexpected UEFI PE subsystem {subsystem} on {label} (allowed {allowed_subsystems})"
        )
    return {
        "machine": f"0x{machine:04x}",
        "opt_magic": f"0x{opt_magic:04x}",
        "subsystem": subsystem,
    }


def inspect_pe32plus_arm64(
    path: Path,
    *,
    label: str = "EFI binary",
    max_bytes: int = STAGE2_EFI_MAX_BYTES,
    allowed_subsystems: tuple[int, ...] = (
        PE_SUBSYS_EFI_APP,
        PE_SUBSYS_EFI_BOOT_DRIVER,
        PE_SUBSYS_EFI_RUNTIME_DRIVER,
    ),
) -> dict:
    """Validate an AArch64 PE32+ EFI file on disk and return metadata + SHA-256."""
    size = _require_regular_file(path, label)
    if size < 0x100:
        raise ValueError(f"not a PE/COFF EFI binary (too small: {size} bytes): {path.name}")
    if size > max_bytes:
        raise ValueError(f"EFI binary {path.name} size {size} exceeds limit {max_bytes}")
    with path.open("rb") as fh:
        head = fh.read(min(size, 4096))
    pe_info = validate_pe32plus_arm64_bytes(
        head,
        path.name,
        allowed_subsystems=allowed_subsystems,
    )
    return {
        "path": path.name,
        "size_bytes": size,
        "sha256": sha256_file(path),
        **pe_info,
    }


def stage_esp_tree(
    *,
    output_dir: Path,
    kernel_path: Path,
    adt_path: Path,
    boot_args: str,
    title: str = DEFAULT_CANDIDATE_TITLE,
    attended: bool = False,
    allow_small_adt: bool = False,
    block_slices: Sequence[dict] = (),
    menu_efi: Path | None = None,
    stage2_boot_efi: Path | None = None,
    stage2_driver_efi: Path | None = None,
    max_esp_bytes: int = DEFAULT_MAX_ESP_BYTES,
    strict_macho: bool = False,
    backup_dir: Path | None = None,
    require_rollback_backups: bool = False,
    delivery_gate_audit: Path | None = None,
    carbon_signoff_note: str | None = None,
    require_delivery_unlock: bool = False,
    timeout_s: int = 3,
    entry_id: str = CANDIDATE_SLOT_ID,
    default_entry: str | int | None = None,
    known_good_kernel: Path | None = None,
    known_good_adt: Path | None = None,
    known_good_args: str | None = None,
    known_good_title: str = DEFAULT_KNOWN_GOOD_TITLE,
    require_explicit_dry_flags: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Validate inputs and stage an isolated EFI/UniXNU tree with a SHA-256 manifest.

    Supports both single-slot (candidate only) and dual-slot (candidate + known-good fallback)
    configurations. All validations run BEFORE touching output_dir.
    """
    guards.validate_output_dir(output_dir)
    if isinstance(max_esp_bytes, bool) or not isinstance(max_esp_bytes, int) or max_esp_bytes <= 0:
        raise ValueError(f"invalid max_esp_bytes: {max_esp_bytes!r}")

    kg_provided = [known_good_kernel is not None, known_good_adt is not None, known_good_args is not None]
    if any(kg_provided) and not all(kg_provided):
        raise ValueError(
            "incomplete known-good slot specification: --known-good-kernel, --known-good-adt, "
            "and --known-good-args must all be provided together"
        )
    dual_slot = all(kg_provided)
    eff_explicit_dry = dual_slot if require_explicit_dry_flags is None else bool(require_explicit_dry_flags)

    gate_info = None
    if require_delivery_unlock or delivery_gate_audit is not None or carbon_signoff_note:
        gate_info = _load_m4_helpers().enforce_delivery_gate(
            delivery_gate_audit,
            carbon_signoff_note,
            require_unlock=require_delivery_unlock,
        )

    backup_info = None
    if require_rollback_backups or backup_dir is not None:
        backup_info = _load_m4_helpers().verify_rollback_backups(
            backup_dir=backup_dir,
            require_all=require_rollback_backups,
        )

    kernel_size = _require_regular_file(kernel_path, "kernel")
    if kernel_size <= 0:
        raise ValueError(f"kernel file is empty: {kernel_path}")
    if strict_macho or dual_slot:
        validate_macho64_kernel(kernel_path)

    adt_size = _require_regular_file(adt_path, "ADT")
    if not allow_small_adt and adt_size < MIN_FULL_ADT_BYTES:
        raise ValueError(
            f"refusing truncated ADT ({adt_size} bytes < {MIN_FULL_ADT_BYTES}); full 642 KB ADT required"
        )

    kg_kernel_size = 0
    kg_adt_size = 0
    extra_entries: list[dict] = []
    if dual_slot:
        assert known_good_kernel is not None and known_good_adt is not None and known_good_args is not None
        kg_kernel_size = _require_regular_file(known_good_kernel, "known-good kernel")
        if kg_kernel_size <= 0:
            raise ValueError(f"known-good kernel file is empty: {known_good_kernel}")
        validate_macho64_kernel(known_good_kernel)
        kg_adt_size = _require_regular_file(known_good_adt, "known-good ADT")
        if not allow_small_adt and kg_adt_size < MIN_FULL_ADT_BYTES:
            raise ValueError(
                f"refusing truncated known-good ADT ({kg_adt_size} bytes < {MIN_FULL_ADT_BYTES}); "
                "full 642 KB ADT required"
            )
        _validate_slot_boot_args(
            known_good_args,
            slot_label=KNOWN_GOOD_SLOT_ID,
            attended=attended,
            require_explicit_dry_flags=eff_explicit_dry,
            env=env,
        )
        extra_entries.append({
            "id": KNOWN_GOOD_SLOT_ID,
            "title": known_good_title,
            "path": KNOWN_GOOD_KERNEL_REL,
            "args": known_good_args,
        })

    menu_info = None
    menu_size = 0
    if menu_efi is not None:
        menu_info = _load_m4_helpers().inspect_pe_arm64(menu_efi)
        menu_size = menu_info["size_bytes"]

    stage2_boot_info = None
    stage2_boot_size = 0
    if stage2_boot_efi is not None:
        stage2_boot_info = inspect_pe32plus_arm64(
            stage2_boot_efi,
            label="stage2-boot-efi",
            allowed_subsystems=(PE_SUBSYS_EFI_APP,),
        )
        stage2_boot_size = stage2_boot_info["size_bytes"]

    stage2_driver_info = None
    stage2_driver_size = 0
    stage2_driver_name: str | None = None
    driver_efis: list[str] = []
    if stage2_driver_efi is not None:
        stage2_driver_name = _validate_toml_basic_string(stage2_driver_efi.name, "stage2_driver_efi")
        if (
            "/" in stage2_driver_name
            or "\\" in stage2_driver_name
            or ".." in stage2_driver_name
            or not stage2_driver_name.lower().endswith(".efi")
        ):
            raise ValueError(f"invalid --stage2-driver-efi filename: {stage2_driver_name!r}")
        if stage2_driver_name.lower() in ("zizhanmenu.efi", "bootaa64.efi"):
            raise ValueError(f"--stage2-driver-efi collides with reserved EFI name: {stage2_driver_name!r}")
        stage2_driver_info = inspect_pe32plus_arm64(
            stage2_driver_efi,
            label="stage2-driver-efi",
            allowed_subsystems=(
                PE_SUBSYS_EFI_APP,
                PE_SUBSYS_EFI_BOOT_DRIVER,
                PE_SUBSYS_EFI_RUNTIME_DRIVER,
            ),
        )
        stage2_driver_size = stage2_driver_info["size_bytes"]
        driver_efis.append(stage2_driver_name)

    cand_slot_id = _validate_toml_basic_string(entry_id, "entry_id")
    if dual_slot and cand_slot_id == KNOWN_GOOD_SLOT_ID:
        raise ValueError(f"entry_id {cand_slot_id!r} collides with reserved known-good slot id")

    _validate_slot_boot_args(
        boot_args,
        slot_label=cand_slot_id,
        attended=attended,
        require_explicit_dry_flags=eff_explicit_dry,
        env=env,
    )

    eff_default = default_entry if default_entry is not None else (cand_slot_id if dual_slot else None)
    toml_text = render_unixnu_toml(
        title=title,
        boot_args=boot_args,
        timeout_s=timeout_s,
        kernel_rel=CANDIDATE_KERNEL_REL,
        block_slices=block_slices,
        entry_id=cand_slot_id,
        default_entry=eff_default,
        extra_entries=extra_entries,
        driver_efis=driver_efis,
    )
    toml_size = len(toml_text.encode("utf-8"))
    total_staged_bytes = (
        kernel_size
        + adt_size
        + kg_kernel_size
        + kg_adt_size
        + toml_size
        + menu_size
        + stage2_boot_size
        + stage2_driver_size
    )
    if total_staged_bytes > max_esp_bytes:
        raise ValueError(
            f"staged ESP payload {total_staged_bytes} bytes exceeds partition limit {max_esp_bytes}"
        )

    # Read any prior manifest before overwriting so re-staging removes stale driver EFI files cleanly.
    prev_driver_rel: str | None = None
    prev_manifest_path = output_dir / "esp-manifest.json"
    if prev_manifest_path.is_file() and not prev_manifest_path.is_symlink():
        try:
            prev_manifest = json.loads(prev_manifest_path.read_text(encoding="utf-8"))
            if isinstance(prev_manifest, dict):
                prev_drv = prev_manifest.get("stage2_driver_efi")
                if isinstance(prev_drv, dict) and isinstance(prev_drv.get("rel_path"), str):
                    prev_driver_rel = prev_drv["rel_path"]
        except (OSError, json.JSONDecodeError):
            prev_driver_rel = None

    efi_dir = output_dir / "EFI" / "UniXNU"
    efi_dir.mkdir(parents=True, exist_ok=True)
    dst_kernel = efi_dir / CANDIDATE_KERNEL_REL
    dst_adt = efi_dir / f"{CANDIDATE_KERNEL_REL}.adt"
    dst_kg_kernel = efi_dir / KNOWN_GOOD_KERNEL_REL
    dst_kg_adt = efi_dir / f"{KNOWN_GOOD_KERNEL_REL}.adt"
    dst_toml = efi_dir / "unixnu.toml"
    dst_menu = efi_dir / "ZizhanMenu.efi"
    dst_stage2_boot = output_dir / STAGE2_BOOT_EFI_REL

    _atomic_copy_file(kernel_path, dst_kernel)
    _atomic_copy_file(adt_path, dst_adt)
    _atomic_write_text(dst_toml, toml_text)

    files_map = {
        "EFI/UniXNU/kernel.macho": {
            "bytes": dst_kernel.stat().st_size,
            "sha256": sha256_file(dst_kernel),
        },
        "EFI/UniXNU/kernel.macho.adt": {
            "bytes": dst_adt.stat().st_size,
            "sha256": sha256_file(dst_adt),
        },
        "EFI/UniXNU/unixnu.toml": {
            "bytes": dst_toml.stat().st_size,
            "sha256": sha256_file(dst_toml),
        },
    }

    slots_meta: dict[str, dict] = {
        cand_slot_id: {
            "id": cand_slot_id,
            "title": title,
            "kernel": "EFI/UniXNU/kernel.macho",
            "adt": "EFI/UniXNU/kernel.macho.adt",
            "cmdline_bytes": len(boot_args.encode("utf-8")),
        }
    }

    if dual_slot:
        assert known_good_kernel is not None and known_good_adt is not None and known_good_args is not None
        _atomic_copy_file(known_good_kernel, dst_kg_kernel)
        _atomic_copy_file(known_good_adt, dst_kg_adt)
        files_map["EFI/UniXNU/kernel-good.macho"] = {
            "bytes": dst_kg_kernel.stat().st_size,
            "sha256": sha256_file(dst_kg_kernel),
        }
        files_map["EFI/UniXNU/kernel-good.macho.adt"] = {
            "bytes": dst_kg_adt.stat().st_size,
            "sha256": sha256_file(dst_kg_adt),
        }
        slots_meta[KNOWN_GOOD_SLOT_ID] = {
            "id": KNOWN_GOOD_SLOT_ID,
            "title": known_good_title,
            "kernel": "EFI/UniXNU/kernel-good.macho",
            "adt": "EFI/UniXNU/kernel-good.macho.adt",
            "cmdline_bytes": len(known_good_args.encode("utf-8")),
        }
    else:
        for stale in (dst_kg_kernel, dst_kg_adt):
            if stale.exists() or stale.is_symlink():
                stale.unlink()

    if menu_efi is not None:
        _atomic_copy_file(menu_efi, dst_menu)
        files_map["EFI/UniXNU/ZizhanMenu.efi"] = {
            "bytes": dst_menu.stat().st_size,
            "sha256": sha256_file(dst_menu),
        }
    elif dst_menu.exists() or dst_menu.is_symlink():
        # Ensure idempotent re-stage without --menu-efi does not leave stale untracked EFI binary
        dst_menu.unlink()

    if stage2_boot_efi is not None:
        _atomic_copy_file(stage2_boot_efi, dst_stage2_boot)
        files_map[STAGE2_BOOT_EFI_REL] = {
            "bytes": dst_stage2_boot.stat().st_size,
            "sha256": sha256_file(dst_stage2_boot),
        }
    elif dst_stage2_boot.exists() or dst_stage2_boot.is_symlink():
        dst_stage2_boot.unlink()

    cur_driver_rel = f"EFI/UniXNU/{stage2_driver_name}" if stage2_driver_name is not None else None
    if prev_driver_rel and prev_driver_rel != cur_driver_rel:
        prev_drv_p = output_dir / prev_driver_rel
        if prev_drv_p.exists() or prev_drv_p.is_symlink():
            prev_drv_p.unlink()

    if stage2_driver_efi is not None and stage2_driver_name is not None and cur_driver_rel is not None:
        dst_driver = efi_dir / stage2_driver_name
        _atomic_copy_file(stage2_driver_efi, dst_driver)
        files_map[cur_driver_rel] = {
            "bytes": dst_driver.stat().st_size,
            "sha256": sha256_file(dst_driver),
        }
        assert stage2_driver_info is not None
        stage2_driver_info["file"] = stage2_driver_name
        stage2_driver_info["rel_path"] = cur_driver_rel

    manifest: dict = {
        "schema_version": 2 if dual_slot else 1,
        "attended": attended,
        "timeout_s": timeout_s,
        "default_entry": eff_default if eff_default is not None else cand_slot_id,
        "dual_slot": dual_slot,
        "cmdline_bytes": len(boot_args.encode("utf-8")),
        "total_bytes": sum(m["bytes"] for m in files_map.values()),
        "max_esp_bytes": max_esp_bytes,
        "slots": slots_meta,
        "files": files_map,
        "block_slices": list(block_slices),
    }
    if menu_info is not None:
        manifest["menu_efi"] = menu_info
    if stage2_boot_info is not None:
        manifest["stage2_boot_efi"] = stage2_boot_info
    if stage2_driver_info is not None:
        manifest["stage2_driver_efi"] = stage2_driver_info
    if backup_info is not None:
        manifest["rollback_backups"] = backup_info
    if gate_info is not None:
        manifest["delivery_gate"] = gate_info
    _atomic_write_text(
        output_dir / "esp-manifest.json",
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    )
    return manifest


def verify_esp_tree(
    esp_dir: Path,
    *,
    max_esp_bytes: int = DEFAULT_MAX_ESP_BYTES,
    strict_macho: bool = False,
    strict_no_extra: bool = False,
    delivery_gate_audit: Path | None = None,
    carbon_signoff_note: str | None = None,
    require_delivery_unlock: bool = False,
    check_unattended: bool = False,
    require_explicit_dry_flags: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Verify staged EFI/UniXNU files match esp-manifest.json SHA-256 digests and size limits."""
    if esp_dir.is_symlink() or not esp_dir.is_dir():
        raise ValueError(f"ESP directory not found or symlink: {esp_dir}")
    mpath = esp_dir / "esp-manifest.json"
    if mpath.is_symlink() or not mpath.is_file():
        raise ValueError(f"missing esp-manifest.json in {esp_dir}")
    if require_delivery_unlock or delivery_gate_audit is not None or carbon_signoff_note:
        _load_m4_helpers().enforce_delivery_gate(
            delivery_gate_audit,
            carbon_signoff_note,
            require_unlock=require_delivery_unlock,
        )
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid esp-manifest.json: {exc}") from None
    if not isinstance(manifest, dict):
        raise ValueError("esp-manifest.json root must be a JSON object")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("esp-manifest.json missing non-empty 'files' mapping")
    for req in REQUIRED_ESP_FILES:
        if req not in files:
            raise ValueError(f"esp-manifest.json missing required staged file {req}")
    dual_slot = bool(manifest.get("dual_slot")) or (
        isinstance(manifest.get("slots"), dict) and KNOWN_GOOD_SLOT_ID in manifest["slots"]
    )
    if dual_slot:
        for req in KNOWN_GOOD_ESP_FILES:
            if req not in files:
                raise ValueError(f"esp-manifest.json missing dual-slot file {req}")

    root_resolved = esp_dir.resolve()
    total_bytes = 0
    verified_rels: set[str] = set()
    for rel, meta in files.items():
        if not isinstance(rel, str) or not rel:
            raise ValueError(f"invalid manifest file path: {rel!r}")
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise ValueError(f"unsafe manifest file path traversal: {rel!r}")
        if not isinstance(meta, dict):
            raise ValueError(f"invalid metadata for {rel!r}")
        want_sha = meta.get("sha256")
        want_bytes = meta.get("bytes")
        if not isinstance(want_sha, str) or not SHA256_HEX_RE.fullmatch(want_sha):
            raise ValueError(f"invalid sha256 metadata for {rel!r}: {want_sha!r}")
        if isinstance(want_bytes, bool) or not isinstance(want_bytes, int) or want_bytes < 0:
            raise ValueError(f"invalid bytes metadata for {rel!r}: {want_bytes!r}")
        fp = esp_dir / rel_path
        if fp.is_symlink() or not fp.is_file():
            raise ValueError(f"missing staged file {rel}")
        if not fp.resolve().is_relative_to(root_resolved):
            raise ValueError(f"staged file escapes ESP root: {rel!r}")
        actual_bytes = fp.stat().st_size
        if actual_bytes != want_bytes:
            raise ValueError(f"size mismatch on {rel}")
        got_sha = sha256_file(fp)
        if got_sha != want_sha:
            raise ValueError(f"SHA-256 mismatch on {rel}: got {got_sha} != {want_sha}")
        if rel == "EFI/UniXNU/ZizhanMenu.efi":
            _load_m4_helpers().inspect_pe_arm64(fp)
        elif rel == STAGE2_BOOT_EFI_REL:
            inspect_pe32plus_arm64(fp, label=rel, allowed_subsystems=(PE_SUBSYS_EFI_APP,))
        elif rel.lower().endswith(".efi"):
            inspect_pe32plus_arm64(
                fp,
                label=rel,
                allowed_subsystems=(
                    PE_SUBSYS_EFI_APP,
                    PE_SUBSYS_EFI_BOOT_DRIVER,
                    PE_SUBSYS_EFI_RUNTIME_DRIVER,
                ),
            )
        if strict_macho and rel in ("EFI/UniXNU/kernel.macho", "EFI/UniXNU/kernel-good.macho"):
            validate_macho64_kernel(fp)
        total_bytes += actual_bytes
        verified_rels.add(rel_path.as_posix())
    if total_bytes > max_esp_bytes:
        raise ValueError(f"staged ESP tree total {total_bytes} bytes exceeds partition limit {max_esp_bytes}")
    if check_unattended:
        if manifest.get("attended") is True:
            raise ValueError("refusing attended ESP manifest under unattended verification")
        toml_text = (esp_dir / "EFI/UniXNU/unixnu.toml").read_text(encoding="utf-8")
        validate_unixnu_toml_unattended(
            toml_text,
            attended=False,
            require_explicit_dry_flags=require_explicit_dry_flags or dual_slot,
            env=env,
        )
    if strict_no_extra:
        efi_root = esp_dir / "EFI"
        if efi_root.is_dir():
            for child in efi_root.rglob("*"):
                if child.is_dir():
                    continue
                rel_posix = child.relative_to(esp_dir).as_posix()
                if rel_posix not in verified_rels:
                    raise ValueError(f"unexpected untracked file inside ESP tree: {rel_posix}")
    return manifest


# ---------------------------------------------------------------------------
# Pure-Python deterministic 4K-aligned FAT32 packer & read-only verifier
# ---------------------------------------------------------------------------

def _validate_volume_label(label: str) -> bytes:
    clean = label.strip().upper()
    if not clean or len(clean) > 11 or any(ch not in _SHORT_NAME_ALLOWED and ch != " " for ch in clean):
        raise ValueError(f"invalid FAT32 volume label {label!r}: must be 1..11 uppercase ASCII chars")
    return clean.encode("ascii").ljust(11, b" ")


def _compute_fat32_geometry(total_bytes: int) -> dict:
    """Compute standards-compliant FAT32 geometry (cluster_count >= 65525, 4K-aligned image & data)."""
    if isinstance(total_bytes, bool) or not isinstance(total_bytes, int) or total_bytes <= 0:
        raise ValueError(f"invalid FAT32 image size: {total_bytes!r}")
    if total_bytes % FAT32_ALIGNMENT_BYTES != 0:
        raise ValueError(f"FAT32 image size {total_bytes} must be 4096-byte aligned")
    min_bytes = MIN_FAT32_SIZE_MIB * 1024 * 1024
    if total_bytes < min_bytes:
        raise ValueError(
            f"FAT32 image size {total_bytes} bytes < minimum {min_bytes} bytes ({MIN_FAT32_SIZE_MIB} MiB)"
        )
    total_sectors = total_bytes // FAT32_SECTOR_SIZE
    for spc in (8, 4, 2, 1):
        fat_sectors = 0
        for _ in range(16):
            data_sectors = total_sectors - FAT32_RESERVED_SECTORS - FAT32_NUM_FATS * fat_sectors
            if data_sectors <= 0:
                break
            clusters = data_sectors // spc
            needed = ((clusters + 2) * 4 + FAT32_SECTOR_SIZE - 1) // FAT32_SECTOR_SIZE
            # Round fat_sectors up to 8-sector (4 KiB) boundary so FAT1, FAT2, and data start are 4K-aligned.
            needed_4k = ((needed + 7) // 8) * 8
            if needed_4k == fat_sectors:
                break
            fat_sectors = needed_4k
        data_sectors = total_sectors - FAT32_RESERVED_SECTORS - FAT32_NUM_FATS * fat_sectors
        clusters = data_sectors // spc if data_sectors > 0 else 0
        if (
            FAT32_MIN_CLUSTERS <= clusters <= FAT32_MAX_CLUSTER_VAL
            and fat_sectors * FAT32_SECTOR_SIZE >= (clusters + 2) * 4
        ):
            data_start_sector = FAT32_RESERVED_SECTORS + FAT32_NUM_FATS * fat_sectors
            return {
                "total_bytes": total_bytes,
                "bytes_per_sector": FAT32_SECTOR_SIZE,
                "sectors_per_cluster": spc,
                "cluster_bytes": spc * FAT32_SECTOR_SIZE,
                "reserved_sectors": FAT32_RESERVED_SECTORS,
                "num_fats": FAT32_NUM_FATS,
                "total_sectors": total_sectors,
                "fat_sectors": fat_sectors,
                "data_start_sector": data_start_sector,
                "data_start_bytes": data_start_sector * FAT32_SECTOR_SIZE,
                "total_clusters": clusters,
            }
    raise ValueError(f"cannot compute valid FAT32 geometry for size {total_bytes} bytes")


def _lfn_checksum(short11: bytes) -> int:
    s = 0
    for b in short11:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def _make_short_name(name: str, used: set[bytes]) -> tuple[bytes, bool]:
    """Generate a unique 11-byte FAT 8.3 short name and indicate whether VFAT LFN entries are needed."""
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError(f"invalid FAT32 path component: {name!r}")
    if len(name) > 255:
        raise ValueError(f"FAT32 path component exceeds 255 chars: {name!r}")

    # Check if name is already an exact uppercase 8.3 name with no special characters.
    exact_short: bytes | None = None
    if name.count(".") <= 1 and not name.startswith(".") and not name.endswith("."):
        stem, dot, ext = name.partition(".")
        if (
            1 <= len(stem) <= 8
            and len(ext) <= 3
            and all(ch in _SHORT_NAME_ALLOWED for ch in stem)
            and all(ch in _SHORT_NAME_ALLOWED for ch in ext)
        ):
            cand = stem.encode("ascii").ljust(8, b" ") + ext.encode("ascii").ljust(3, b" ")
            if cand not in used:
                exact_short = cand
    if exact_short is not None:
        used.add(exact_short)
        return exact_short, False

    upper = name.upper()
    if "." in upper:
        raw_base, raw_ext = upper.rsplit(".", 1)
    else:
        raw_base, raw_ext = upper, ""
    base_clean = "".join(ch for ch in raw_base if ch in _SHORT_NAME_ALLOWED) or "FILE"
    ext_clean = "".join(ch for ch in raw_ext if ch in _SHORT_NAME_ALLOWED)[:3]
    ext_pad = ext_clean.encode("ascii").ljust(3, b" ")
    for n in range(1, 999999):
        suffix = f"~{n}"
        prefix = base_clean[: max(1, 8 - len(suffix))]
        cand = (prefix + suffix).encode("ascii").ljust(8, b" ") + ext_pad
        if cand not in used:
            used.add(cand)
            return cand, True
    raise ValueError(f"exhausted 8.3 short names for {name!r}")


def _encode_lfn_entries(name: str, short11: bytes) -> bytes:
    """Encode VFAT LFN directory entries (32 bytes each, in reverse sequence order)."""
    raw_u16 = name.encode("utf-16le")
    units = [struct.unpack_from("<H", raw_u16, i)[0] for i in range(0, len(raw_u16), 2)]
    count = (len(units) + 12) // 13
    padded = list(units)
    if len(padded) < count * 13:
        padded.append(0x0000)
        while len(padded) < count * 13:
            padded.append(0xFFFF)
    chk = _lfn_checksum(short11)
    out = bytearray()
    for seq in range(count, 0, -1):
        chunk = padded[(seq - 1) * 13 : seq * 13]
        ord_byte = seq | (0x40 if seq == count else 0)
        entry = bytearray(32)
        entry[0] = ord_byte
        struct.pack_into("<5H", entry, 1, *chunk[0:5])
        entry[11] = 0x0F
        entry[12] = 0x00
        entry[13] = chk
        struct.pack_into("<6H", entry, 14, *chunk[5:11])
        struct.pack_into("<H", entry, 26, 0)
        struct.pack_into("<2H", entry, 28, *chunk[11:13])
        out.extend(entry)
    return bytes(out)


def _encode_sfn_entry(short11: bytes, attr: int, first_cluster: int, file_size: int) -> bytes:
    entry = bytearray(32)
    entry[0:11] = short11
    entry[11] = attr
    entry[12] = 0
    entry[13] = 0
    struct.pack_into("<H", entry, 14, FAT32_DOS_TIME_FIXED)
    struct.pack_into("<H", entry, 16, FAT32_DOS_DATE_FIXED)
    struct.pack_into("<H", entry, 18, FAT32_DOS_DATE_FIXED)
    struct.pack_into("<H", entry, 20, (first_cluster >> 16) & 0xFFFF)
    struct.pack_into("<H", entry, 22, FAT32_DOS_TIME_FIXED)
    struct.pack_into("<H", entry, 24, FAT32_DOS_DATE_FIXED)
    struct.pack_into("<H", entry, 26, first_cluster & 0xFFFF)
    struct.pack_into("<I", entry, 28, file_size)
    return bytes(entry)


def _build_fat32_boot_and_fsinfo(geom: dict, vol_label11: bytes, free_clusters: int, next_free: int) -> tuple[bytes, bytes]:
    bpb = bytearray(FAT32_SECTOR_SIZE)
    bpb[0:3] = b"\xeb\x58\x90"
    bpb[3:11] = b"MSWIN4.1"
    struct.pack_into("<H", bpb, 11, geom["bytes_per_sector"])
    bpb[13] = geom["sectors_per_cluster"]
    struct.pack_into("<H", bpb, 14, geom["reserved_sectors"])
    bpb[16] = geom["num_fats"]
    struct.pack_into("<H", bpb, 17, 0)  # BPB_RootEntCnt
    struct.pack_into("<H", bpb, 19, 0)  # BPB_TotSec16
    bpb[21] = 0xF8  # BPB_Media
    struct.pack_into("<H", bpb, 22, 0)  # BPB_FATSz16
    struct.pack_into("<H", bpb, 24, 63)  # BPB_SecPerTrk
    struct.pack_into("<H", bpb, 26, 255)  # BPB_NumHeads
    struct.pack_into("<I", bpb, 28, 0)  # BPB_HiddSec
    struct.pack_into("<I", bpb, 32, geom["total_sectors"])
    struct.pack_into("<I", bpb, 36, geom["fat_sectors"])
    struct.pack_into("<H", bpb, 40, 0)  # BPB_ExtFlags
    struct.pack_into("<H", bpb, 42, 0)  # BPB_FSVer
    struct.pack_into("<I", bpb, 44, 2)  # BPB_RootClus
    struct.pack_into("<H", bpb, 48, 1)  # BPB_FSInfo
    struct.pack_into("<H", bpb, 50, 6)  # BPB_BkBootSec
    bpb[64] = 0x80  # BS_DrvNum
    bpb[66] = 0x29  # BS_BootSig
    struct.pack_into("<I", bpb, 67, FAT32_VOLUME_ID_FIXED)
    bpb[71:82] = vol_label11
    bpb[82:90] = b"FAT32   "
    bpb[510:512] = b"\x55\xaa"

    fsinfo = bytearray(FAT32_SECTOR_SIZE)
    struct.pack_into("<I", fsinfo, 0, 0x41615252)  # RRaA
    struct.pack_into("<I", fsinfo, 484, 0x61417272)  # rrAa
    struct.pack_into("<I", fsinfo, 488, free_clusters)
    struct.pack_into("<I", fsinfo, 492, next_free)
    struct.pack_into("<I", fsinfo, 508, 0xAA550000)
    return bytes(bpb), bytes(fsinfo)


def pack_fat32_esp_image(
    esp_dir: Path,
    out_img: Path,
    *,
    fat_size_mib: int = DEFAULT_FAT_SIZE_MIB,
    size_bytes: int | None = None,
    volume_label: str = DEFAULT_FAT32_VOLUME_LABEL,
    strict_macho: bool = False,
    verify_after_pack: bool = True,
    max_esp_bytes: int | None = None,
) -> dict:
    """Pack a verified staged ESP tree (+ esp-manifest.json) into a deterministic 4K-aligned FAT32 image."""
    guards.validate_output_dir(out_img.parent)
    if out_img.is_symlink():
        raise ValueError(f"refusing symlink output image: {out_img}")
    if size_bytes is None:
        if isinstance(fat_size_mib, bool) or not isinstance(fat_size_mib, int) or fat_size_mib <= 0:
            raise ValueError(f"invalid fat_size_mib: {fat_size_mib!r}")
        total_bytes = fat_size_mib * 1024 * 1024
    else:
        total_bytes = size_bytes

    vol_label11 = _validate_volume_label(volume_label)
    geom = _compute_fat32_geometry(total_bytes)
    eff_max_esp = max_esp_bytes if max_esp_bytes is not None else max(DEFAULT_MAX_ESP_BYTES, total_bytes)
    manifest = verify_esp_tree(
        esp_dir,
        max_esp_bytes=eff_max_esp,
        strict_macho=strict_macho,
        strict_no_extra=False,
    )

    # Collect deterministic sorted file list: manifest-tracked files + esp-manifest.json at root.
    rel_paths = sorted(set(manifest["files"].keys()) | {"esp-manifest.json"})
    tree: dict = {"dirs": {}, "files": {}}
    for rel in rel_paths:
        src_path = esp_dir / rel
        if src_path.is_symlink() or not src_path.is_file():
            raise ValueError(f"missing regular file for FAT32 packing: {rel}")
        parts = Path(rel).parts
        node = tree
        for d in parts[:-1]:
            node = node["dirs"].setdefault(d, {"dirs": {}, "files": {}})
        node["files"][parts[-1]] = src_path

    cluster_bytes = geom["cluster_bytes"]
    total_clusters = geom["total_clusters"]
    fat: list[int] = [0x0FFFFFF8, FAT32_EOC]  # clusters 0 & 1 reserved
    writes: list[tuple[int, bytes | Path]] = []

    def alloc_chain(n_clusters: int) -> list[int]:
        if n_clusters <= 0:
            return []
        start = len(fat)
        if start + n_clusters - 2 > total_clusters:
            raise ValueError(
                f"FAT32 image ({total_bytes} bytes) out of space: need > {total_clusters} clusters"
            )
        chain: list[int] = []
        for idx in range(n_clusters):
            c = start + idx
            nxt = (c + 1) if (idx + 1 < n_clusters) else FAT32_EOC
            fat.append(nxt)
            chain.append(c)
        return chain

    def _estimate_dir_bytes(node: dict, is_root: bool) -> int:
        used: set[bytes] = set()
        size = 32 if is_root else 64  # volume label for root, '.' + '..' for subdir
        for name in sorted(node["dirs"].keys()):
            sfn, need_lfn = _make_short_name(name, used)
            size += (len(_encode_lfn_entries(name, sfn)) if need_lfn else 0) + 32
        for name in sorted(node["files"].keys()):
            sfn, need_lfn = _make_short_name(name, used)
            size += (len(_encode_lfn_entries(name, sfn)) if need_lfn else 0) + 32
        return max(32, size + 32)  # room for NUL terminator

    def _populate_dir(node: dict, parent_cluster: int, is_root: bool) -> int:
        est = _estimate_dir_bytes(node, is_root=is_root)
        dir_n_clus = (est + cluster_bytes - 1) // cluster_bytes
        dir_chain = alloc_chain(dir_n_clus)
        my_cluster = dir_chain[0]

        used: set[bytes] = set()
        buf = bytearray()
        if is_root:
            buf.extend(_encode_sfn_entry(vol_label11, 0x08, 0, 0))
        else:
            buf.extend(_encode_sfn_entry(b".          ", 0x10, my_cluster, 0))
            dotdot_clus = 0 if parent_cluster == 2 else parent_cluster
            buf.extend(_encode_sfn_entry(b"..         ", 0x10, dotdot_clus, 0))

        for dname in sorted(node["dirs"].keys()):
            sfn, need_lfn = _make_short_name(dname, used)
            child_clus = _populate_dir(node["dirs"][dname], my_cluster, is_root=False)
            if need_lfn:
                buf.extend(_encode_lfn_entries(dname, sfn))
            buf.extend(_encode_sfn_entry(sfn, 0x10, child_clus, 0))

        for fname in sorted(node["files"].keys()):
            src = node["files"][fname]
            fsize = src.stat().st_size
            if fsize > 0xFFFFFFFF:
                raise ValueError(f"file exceeds FAT32 4 GiB limit: {fname}")
            sfn, need_lfn = _make_short_name(fname, used)
            if fsize > 0:
                n_clus = (fsize + cluster_bytes - 1) // cluster_bytes
                fchain = alloc_chain(n_clus)
                f_first = fchain[0]
                writes.append((f_first, src))
            else:
                f_first = 0
            if need_lfn:
                buf.extend(_encode_lfn_entries(fname, sfn))
            buf.extend(_encode_sfn_entry(sfn, 0x20, f_first, fsize))

        if len(buf) > dir_n_clus * cluster_bytes:
            raise RuntimeError(f"internal error: FAT32 dir buffer overflow ({len(buf)} > {dir_n_clus * cluster_bytes})")
        buf.extend(bytes(dir_n_clus * cluster_bytes - len(buf)))
        writes.append((my_cluster, bytes(buf)))
        return my_cluster

    root_cluster = _populate_dir(tree, parent_cluster=0, is_root=True)
    if root_cluster != 2:
        raise RuntimeError(f"internal error: expected FAT32 root cluster 2, got {root_cluster}")

    used_data_clusters = len(fat) - 2
    free_clusters = max(0, total_clusters - used_data_clusters)
    next_free = len(fat) if free_clusters > 0 else 0xFFFFFFFF
    bpb_bytes, fsinfo_bytes = _build_fat32_boot_and_fsinfo(geom, vol_label11, free_clusters, next_free)

    fat_bytes_len = geom["fat_sectors"] * FAT32_SECTOR_SIZE
    fat_buf = bytearray(fat_bytes_len)
    for idx, val in enumerate(fat):
        struct.pack_into("<I", fat_buf, idx * 4, val)

    out_img.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path_str = tempfile.mkstemp(prefix=f".{out_img.name}.", suffix=".tmp", dir=out_img.parent)
    tmp_path = Path(tmp_path_str)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.seek(0)
            fh.write(bpb_bytes)
            fh.seek(1 * FAT32_SECTOR_SIZE)
            fh.write(fsinfo_bytes)
            fh.seek(6 * FAT32_SECTOR_SIZE)
            fh.write(bpb_bytes)
            fh.seek(7 * FAT32_SECTOR_SIZE)
            fh.write(fsinfo_bytes)

            fat1_off = geom["reserved_sectors"] * FAT32_SECTOR_SIZE
            fh.seek(fat1_off)
            fh.write(fat_buf)
            fat2_off = fat1_off + fat_bytes_len
            fh.seek(fat2_off)
            fh.write(fat_buf)

            data_base = geom["data_start_bytes"]
            for start_cluster, payload in writes:
                fh.seek(data_base + (start_cluster - 2) * cluster_bytes)
                if isinstance(payload, bytes):
                    fh.write(payload)
                else:
                    with payload.open("rb") as src_fh:
                        shutil.copyfileobj(src_fh, fh, length=1 << 20)

            fh.truncate(total_bytes)
            fh.flush()
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_img)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise

    result = {
        "image": out_img.name,
        "size_bytes": out_img.stat().st_size,
        "aligned_4k": (out_img.stat().st_size % FAT32_ALIGNMENT_BYTES) == 0,
        "sha256": sha256_file(out_img),
        "geometry": geom,
        "volume_label": volume_label.strip().upper(),
        "files_packed": len(rel_paths),
        "used_clusters": used_data_clusters,
        "free_clusters": free_clusters,
    }
    if verify_after_pack:
        verify_info = verify_fat32_esp_image(out_img, strict_macho=strict_macho)
        result["verified"] = True
        result["verified_files"] = verify_info["verified_files"]
    return result


def _decode_sfn(raw11: bytes) -> str:
    stem = raw11[0:8].decode("ascii", errors="replace").rstrip(" ")
    ext = raw11[8:11].decode("ascii", errors="replace").rstrip(" ")
    return f"{stem}.{ext}" if ext else stem


def _decode_lfn_parts(lfn_entries: list[bytes], short11: bytes) -> str | None:
    if not lfn_entries:
        return None
    expected_chk = _lfn_checksum(short11)
    # Entries appear on disk in reverse order (last chunk first with 0x40).
    ordered = list(reversed(lfn_entries))
    if (lfn_entries[0][0] & 0x40) == 0:
        return None
    units: list[int] = []
    for expected_seq, ent in enumerate(ordered, start=1):
        seq = ent[0] & 0x1F
        if seq != expected_seq or ent[13] != expected_chk:
            return None
        chars = (
            list(struct.unpack_from("<5H", ent, 1))
            + list(struct.unpack_from("<6H", ent, 14))
            + list(struct.unpack_from("<2H", ent, 28))
        )
        units.extend(chars)
    # Trim at first NUL or 0xFFFF padding
    trimmed: list[int] = []
    for u in units:
        if u == 0x0000 or u == 0xFFFF:
            break
        trimmed.append(u)
    raw = b"".join(struct.pack("<H", u) for u in trimmed)
    return raw.decode("utf-16le")


def _parse_fat32_header(fh, file_size: int) -> dict:
    if file_size < FAT32_SECTOR_SIZE * 16 or (file_size % FAT32_ALIGNMENT_BYTES) != 0:
        raise ValueError(
            f"FAT32 image size {file_size} invalid or not {FAT32_ALIGNMENT_BYTES}-byte aligned"
        )
    fh.seek(0)
    bpb = fh.read(FAT32_SECTOR_SIZE)
    if len(bpb) != FAT32_SECTOR_SIZE or bpb[510:512] != b"\x55\xaa":
        raise ValueError("FAT32 boot sector missing 0x55AA signature")
    bps = struct.unpack_from("<H", bpb, 11)[0]
    spc = bpb[13]
    rsvd = struct.unpack_from("<H", bpb, 14)[0]
    num_fats = bpb[16]
    root_ent = struct.unpack_from("<H", bpb, 17)[0]
    fat16_sz = struct.unpack_from("<H", bpb, 22)[0]
    tot_sec32 = struct.unpack_from("<I", bpb, 32)[0]
    fat32_sz = struct.unpack_from("<I", bpb, 36)[0]
    root_clus = struct.unpack_from("<I", bpb, 44)[0]
    bk_boot = struct.unpack_from("<H", bpb, 50)[0]
    fs_type = bpb[82:90]
    if bps != FAT32_SECTOR_SIZE:
        raise ValueError(f"unsupported FAT32 bytes_per_sector={bps} (expected {FAT32_SECTOR_SIZE})")
    if spc == 0 or (spc & (spc - 1)) != 0:
        raise ValueError(f"invalid FAT32 sectors_per_cluster={spc}")
    if root_ent != 0 or fat16_sz != 0 or fat32_sz == 0 or num_fats < 1:
        raise ValueError("image is not a valid FAT32 volume (non-FAT32 BPB fields)")
    if fs_type != b"FAT32   ":
        raise ValueError(f"unexpected FAT32 FilSysType={fs_type!r}")
    if tot_sec32 * bps > file_size:
        raise ValueError(f"FAT32 image truncated: {file_size} < BPB total {tot_sec32 * bps}")
    data_start_sec = rsvd + num_fats * fat32_sz
    data_secs = tot_sec32 - data_start_sec
    total_clusters = data_secs // spc
    if total_clusters < FAT32_MIN_CLUSTERS:
        raise ValueError(
            f"volume has only {total_clusters} data clusters (< {FAT32_MIN_CLUSTERS} FAT32 minimum)"
        )
    if root_clus < 2 or root_clus >= total_clusters + 2:
        raise ValueError(f"invalid FAT32 root cluster {root_clus}")

    if bk_boot != 0:
        fh.seek(bk_boot * bps)
        bk_bpb = fh.read(bps)
        if bk_bpb != bpb:
            raise ValueError(f"FAT32 backup boot sector at {bk_boot} does not match primary BPB")

    fat_bytes = fat32_sz * bps
    fh.seek(rsvd * bps)
    fat1 = fh.read(fat_bytes)
    if len(fat1) != fat_bytes:
        raise ValueError("truncated FAT1 table")
    if num_fats >= 2:
        fat2 = fh.read(fat_bytes)
        if fat2 != fat1:
            raise ValueError("FAT32 FAT1 and FAT2 tables do not match")

    return {
        "bytes_per_sector": bps,
        "sectors_per_cluster": spc,
        "cluster_bytes": bps * spc,
        "reserved_sectors": rsvd,
        "num_fats": num_fats,
        "total_sectors": tot_sec32,
        "fat_sectors": fat32_sz,
        "data_start_bytes": data_start_sec * bps,
        "total_clusters": total_clusters,
        "root_cluster": root_clus,
        "fat1": fat1,
    }


def _follow_fat32_chain(fat1: bytes, start_cluster: int, total_clusters: int) -> list[int]:
    if start_cluster == 0:
        return []
    chain: list[int] = []
    seen: set[int] = set()
    cur = start_cluster
    max_clus = total_clusters + 1
    while True:
        if cur < 2 or cur > max_clus:
            raise ValueError(f"invalid FAT32 cluster number {cur} (valid 2..{max_clus})")
        if cur in seen:
            raise ValueError(f"FAT32 cluster chain cycle detected at cluster {cur}")
        seen.add(cur)
        chain.append(cur)
        nxt = struct.unpack_from("<I", fat1, cur * 4)[0] & FAT32_ENTRY_MASK
        if nxt >= 0x0FFFFFF8:
            break
        if nxt == 0 or nxt == 0x0FFFFFF7:
            raise ValueError(f"corrupt FAT32 cluster link {cur} -> 0x{nxt:08x}")
        cur = nxt
    return chain


def _read_fat32_chain_bytes(fh, hdr: dict, chain: list[int], limit_bytes: int | None = None) -> bytes:
    cbytes = hdr["cluster_bytes"]
    base = hdr["data_start_bytes"]
    out = bytearray()
    rem = limit_bytes
    for clus in chain:
        fh.seek(base + (clus - 2) * cbytes)
        to_read = cbytes if rem is None else min(cbytes, rem)
        if to_read <= 0:
            break
        chunk = fh.read(to_read)
        if len(chunk) != to_read:
            raise ValueError(f"truncated FAT32 data cluster {clus}")
        out.extend(chunk)
        if rem is not None:
            rem -= len(chunk)
            if rem <= 0:
                break
    return bytes(out)


def _hash_fat32_chain(fh, hdr: dict, chain: list[int], file_size: int) -> tuple[str, bytes]:
    """Stream-hash a FAT32 file chain and return (sha256_hex, first_4096_bytes)."""
    cbytes = hdr["cluster_bytes"]
    base = hdr["data_start_bytes"]
    h = hashlib.sha256()
    head = bytearray()
    rem = file_size
    for clus in chain:
        if rem <= 0:
            break
        fh.seek(base + (clus - 2) * cbytes)
        to_read = min(cbytes, rem)
        chunk = fh.read(to_read)
        if len(chunk) != to_read:
            raise ValueError(f"truncated FAT32 file data at cluster {clus}")
        h.update(chunk)
        if len(head) < 4096:
            head.extend(chunk[: 4096 - len(head)])
        rem -= len(chunk)
    if rem != 0:
        raise ValueError(f"FAT32 file cluster chain shorter than declared size ({file_size} bytes)")
    return h.hexdigest(), bytes(head)


def inspect_fat32_esp_image(img_path: Path) -> tuple[dict, dict[str, dict], dict[str, bytes]]:
    """Read-only FAT32 parser returning (header_info, files_meta, small_text_files)."""
    file_size = _require_regular_file(img_path, "FAT32 ESP image")
    files_meta: dict[str, dict] = {}
    small_blobs: dict[str, bytes] = {}
    with img_path.open("rb") as fh:
        hdr = _parse_fat32_header(fh, file_size)

        def walk_dir(start_clus: int, prefix: str, depth: int) -> None:
            if depth > 16:
                raise ValueError("FAT32 directory nesting depth limit exceeded")
            chain = _follow_fat32_chain(hdr["fat1"], start_clus, hdr["total_clusters"])
            raw_dir = _read_fat32_chain_bytes(fh, hdr, chain)
            lfn_buf: list[bytes] = []
            for off in range(0, len(raw_dir), 32):
                ent = raw_dir[off : off + 32]
                if len(ent) < 32:
                    break
                first = ent[0]
                if first == 0x00:
                    break
                if first == 0xE5:
                    lfn_buf.clear()
                    continue
                attr = ent[11]
                if attr == 0x0F:
                    lfn_buf.append(ent)
                    continue
                if attr & 0x08:  # volume label
                    lfn_buf.clear()
                    continue
                short11 = ent[0:11]
                name = _decode_lfn_parts(lfn_buf, short11) or _decode_sfn(short11)
                lfn_buf.clear()
                if name in (".", ".."):
                    continue
                hi = struct.unpack_from("<H", ent, 20)[0]
                lo = struct.unpack_from("<H", ent, 26)[0]
                fclus = (hi << 16) | lo
                fsize = struct.unpack_from("<I", ent, 28)[0]
                rel = f"{prefix}/{name}" if prefix else name
                if attr & 0x10:
                    walk_dir(fclus, rel, depth + 1)
                else:
                    fchain = _follow_fat32_chain(hdr["fat1"], fclus, hdr["total_clusters"])
                    digest, head4k = _hash_fat32_chain(fh, hdr, fchain, fsize)
                    files_meta[rel] = {
                        "bytes": fsize,
                        "sha256": digest,
                        "first_cluster": fclus,
                        "head4k": head4k,
                    }
                    if rel in ("esp-manifest.json", "EFI/UniXNU/unixnu.toml") or fsize <= 256 * 1024:
                        small_blobs[rel] = _read_fat32_chain_bytes(fh, hdr, fchain, limit_bytes=fsize)

        walk_dir(hdr["root_cluster"], "", 0)

    hdr_summary = {k: v for k, v in hdr.items() if k != "fat1"}
    hdr_summary["size_bytes"] = file_size
    return hdr_summary, files_meta, small_blobs


def verify_fat32_esp_image(
    img_path: Path,
    *,
    strict_macho: bool = False,
    check_unattended: bool = False,
    require_explicit_dry_flags: bool = False,
    allow_attended: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Read-only verification of a FAT32 esp.img against its embedded esp-manifest.json."""
    hdr, files_meta, small_blobs = inspect_fat32_esp_image(img_path)
    if "esp-manifest.json" not in small_blobs:
        raise ValueError(f"FAT32 image {img_path.name} missing esp-manifest.json")
    try:
        manifest = json.loads(small_blobs["esp-manifest.json"].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid embedded esp-manifest.json in {img_path.name}: {exc}") from None
    if not isinstance(manifest, dict):
        raise ValueError("embedded esp-manifest.json root must be a JSON object")
    declared = manifest.get("files")
    if not isinstance(declared, dict) or not declared:
        raise ValueError("embedded esp-manifest.json missing non-empty 'files' mapping")

    for req in REQUIRED_ESP_FILES:
        if req not in declared:
            raise ValueError(f"embedded esp-manifest.json missing required file {req}")
    dual_slot = bool(manifest.get("dual_slot")) or (
        isinstance(manifest.get("slots"), dict) and KNOWN_GOOD_SLOT_ID in manifest["slots"]
    )
    if dual_slot:
        for req in KNOWN_GOOD_ESP_FILES:
            if req not in declared:
                raise ValueError(f"embedded esp-manifest.json missing dual-slot file {req}")

    for rel, meta in declared.items():
        if not isinstance(rel, str) or not rel or rel.startswith("/") or ".." in Path(rel).parts:
            raise ValueError(f"unsafe file path in embedded esp-manifest.json: {rel!r}")
        if not isinstance(meta, dict):
            raise ValueError(f"invalid metadata for {rel!r} in embedded esp-manifest.json")
        want_sha = meta.get("sha256")
        want_bytes = meta.get("bytes")
        if not isinstance(want_sha, str) or not SHA256_HEX_RE.fullmatch(want_sha):
            raise ValueError(f"invalid sha256 metadata for {rel!r}")
        if isinstance(want_bytes, bool) or not isinstance(want_bytes, int) or want_bytes < 0:
            raise ValueError(f"invalid bytes metadata for {rel!r}")
        got = files_meta.get(rel)
        if got is None:
            raise ValueError(f"FAT32 image missing manifest-declared file {rel}")
        if got["bytes"] != want_bytes:
            raise ValueError(f"FAT32 size mismatch on {rel}: got {got['bytes']} != {want_bytes}")
        if got["sha256"] != want_sha:
            raise ValueError(f"FAT32 SHA-256 mismatch on {rel}: got {got['sha256']} != {want_sha}")
        if strict_macho and rel in ("EFI/UniXNU/kernel.macho", "EFI/UniXNU/kernel-good.macho"):
            validate_macho64_bytes(got["head4k"], rel)
        if rel in (STAGE2_BOOT_EFI_REL, "EFI/UniXNU/ZizhanMenu.efi"):
            validate_pe32plus_arm64_bytes(
                got["head4k"],
                rel,
                allowed_subsystems=(PE_SUBSYS_EFI_APP,),
            )
        elif rel.lower().endswith(".efi"):
            validate_pe32plus_arm64_bytes(
                got["head4k"],
                rel,
                allowed_subsystems=(
                    PE_SUBSYS_EFI_APP,
                    PE_SUBSYS_EFI_BOOT_DRIVER,
                    PE_SUBSYS_EFI_RUNTIME_DRIVER,
                ),
            )

    toml_bytes = small_blobs.get("EFI/UniXNU/unixnu.toml")
    if toml_bytes is None:
        raise ValueError("FAT32 image missing EFI/UniXNU/unixnu.toml")
    toml_text = toml_bytes.decode("utf-8")
    parse_unixnu_toml_entries(toml_text)
    checked_slots: list[dict] = []
    if check_unattended and not allow_attended:
        if manifest.get("attended") is True:
            raise ValueError(
                "refusing attended ESP image without --allow-attended and ZIZHAN_USER_PRESENT=yes"
            )
        checked_slots = validate_unixnu_toml_unattended(
            toml_text,
            attended=False,
            require_explicit_dry_flags=require_explicit_dry_flags or dual_slot,
            env=env,
        )

    clean_files = {
        rel: {"bytes": m["bytes"], "sha256": m["sha256"]}
        for rel, m in sorted(files_meta.items())
    }
    return {
        "ok": True,
        "image": img_path.name,
        "size_bytes": hdr["size_bytes"],
        "sha256": sha256_file(img_path),
        "dual_slot": dual_slot,
        "attended": bool(manifest.get("attended")),
        "verified_files": len(declared),
        "files": clean_files,
        "slots_checked": checked_slots,
        "manifest": manifest,
        "geometry": hdr,
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_stage = sub.add_parser("stage", help="Stage EFI/UniXNU tree + esp-manifest.json (single or dual-slot)")
    p_stage.add_argument("--out", required=True, type=Path)
    p_stage.add_argument("--kernel", required=True, type=Path)
    p_stage.add_argument("--adt", required=True, type=Path)
    p_stage.add_argument("--boot-args", required=True)
    p_stage.add_argument("--title", default=DEFAULT_CANDIDATE_TITLE)
    p_stage.add_argument("--timeout-s", type=int, default=3)
    p_stage.add_argument("--entry-id", default=CANDIDATE_SLOT_ID)
    p_stage.add_argument("--default-entry", default=None)
    p_stage.add_argument("--known-good-kernel", type=Path, default=None)
    p_stage.add_argument("--known-good-adt", type=Path, default=None)
    p_stage.add_argument("--known-good-args", default=None)
    p_stage.add_argument("--known-good-title", default=DEFAULT_KNOWN_GOOD_TITLE)
    p_stage.add_argument("--attended", action="store_true")
    p_stage.add_argument("--allow-small-adt", action="store_true")
    p_stage.add_argument("--block-slice", action="append", default=[])
    p_stage.add_argument("--menu-efi", type=Path, default=None)
    p_stage.add_argument("--stage2-boot-efi", type=Path, default=None)
    p_stage.add_argument("--stage2-driver-efi", type=Path, default=None)
    p_stage.add_argument("--max-esp-bytes", type=int, default=DEFAULT_MAX_ESP_BYTES)
    p_stage.add_argument("--strict-macho", action="store_true")
    p_stage.add_argument("--backup-dir", type=Path, default=None)
    p_stage.add_argument("--require-rollback-backups", action="store_true")
    p_stage.add_argument("--delivery-gate-audit", type=Path, default=None)
    p_stage.add_argument("--carbon-signoff-note", default=None)
    p_stage.add_argument("--require-delivery-unlock", action="store_true")
    p_stage.add_argument("--pack-fat-img", type=Path, default=None)
    p_stage.add_argument("--fat-size-mib", type=int, default=DEFAULT_FAT_SIZE_MIB)

    p_verify = sub.add_parser("verify", help="Verify staged ESP tree against esp-manifest.json")
    p_verify.add_argument("--dir", required=True, type=Path)
    p_verify.add_argument("--max-esp-bytes", type=int, default=DEFAULT_MAX_ESP_BYTES)
    p_verify.add_argument("--strict-macho", action="store_true")
    p_verify.add_argument("--strict-no-extra", action="store_true")
    p_verify.add_argument("--check-unattended", action="store_true")
    p_verify.add_argument("--delivery-gate-audit", type=Path, default=None)
    p_verify.add_argument("--carbon-signoff-note", default=None)
    p_verify.add_argument("--require-delivery-unlock", action="store_true")

    p_pack = sub.add_parser("pack-fat", help="Pack staged ESP tree into a deterministic 4K-aligned FAT32 image")
    p_pack.add_argument("--dir", required=True, type=Path)
    p_pack.add_argument("--out", required=True, type=Path)
    p_pack.add_argument("--fat-size-mib", type=int, default=DEFAULT_FAT_SIZE_MIB)
    p_pack.add_argument("--volume-label", default=DEFAULT_FAT32_VOLUME_LABEL)
    p_pack.add_argument("--strict-macho", action="store_true")

    p_vfat = sub.add_parser("verify-fat", help="Verify a FAT32 esp.img read-only against its embedded manifest")
    p_vfat.add_argument("--img", required=True, type=Path)
    p_vfat.add_argument("--strict-macho", action="store_true")
    p_vfat.add_argument("--check-unattended", action="store_true")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "stage":
            slices = [parse_block_slice_spec(s) for s in args.block_slice]
            manifest = stage_esp_tree(
                output_dir=args.out,
                kernel_path=args.kernel,
                adt_path=args.adt,
                boot_args=args.boot_args,
                title=args.title,
                attended=args.attended,
                allow_small_adt=args.allow_small_adt,
                block_slices=slices,
                menu_efi=args.menu_efi,
                stage2_boot_efi=args.stage2_boot_efi,
                stage2_driver_efi=args.stage2_driver_efi,
                max_esp_bytes=args.max_esp_bytes,
                strict_macho=args.strict_macho,
                backup_dir=args.backup_dir,
                require_rollback_backups=args.require_rollback_backups,
                delivery_gate_audit=args.delivery_gate_audit,
                carbon_signoff_note=args.carbon_signoff_note,
                require_delivery_unlock=args.require_delivery_unlock,
                timeout_s=args.timeout_s,
                entry_id=args.entry_id,
                default_entry=args.default_entry,
                known_good_kernel=args.known_good_kernel,
                known_good_adt=args.known_good_adt,
                known_good_args=args.known_good_args,
                known_good_title=args.known_good_title,
            )
            out_payload: dict = {
                "ok": True,
                "dual_slot": manifest["dual_slot"],
                "cmdline_bytes": manifest["cmdline_bytes"],
                "total_bytes": manifest["total_bytes"],
                "files": len(manifest["files"]),
            }
            if args.pack_fat_img is not None:
                pack_res = pack_fat32_esp_image(
                    args.out,
                    args.pack_fat_img,
                    fat_size_mib=args.fat_size_mib,
                    strict_macho=args.strict_macho or manifest["dual_slot"],
                    verify_after_pack=True,
                )
                out_payload["fat_image"] = pack_res["image"]
                out_payload["fat_size_bytes"] = pack_res["size_bytes"]
                out_payload["fat_sha256"] = pack_res["sha256"]
            print(json.dumps(out_payload))
            return 0
        if args.cmd == "pack-fat":
            pack_res = pack_fat32_esp_image(
                args.dir,
                args.out,
                fat_size_mib=args.fat_size_mib,
                volume_label=args.volume_label,
                strict_macho=args.strict_macho,
                verify_after_pack=True,
            )
            print(json.dumps({"ok": True, **pack_res}))
            return 0
        if args.cmd == "verify-fat":
            vfat = verify_fat32_esp_image(
                args.img,
                strict_macho=args.strict_macho,
                check_unattended=args.check_unattended,
            )
            print(json.dumps({
                "ok": True,
                "dual_slot": vfat["dual_slot"],
                "verified_files": vfat["verified_files"],
                "size_bytes": vfat["size_bytes"],
                "sha256": vfat["sha256"],
            }))
            return 0
        manifest = verify_esp_tree(
            args.dir,
            max_esp_bytes=args.max_esp_bytes,
            strict_macho=args.strict_macho,
            strict_no_extra=args.strict_no_extra,
            check_unattended=args.check_unattended,
            delivery_gate_audit=args.delivery_gate_audit,
            carbon_signoff_note=args.carbon_signoff_note,
            require_delivery_unlock=args.require_delivery_unlock,
        )
        print(json.dumps({"ok": True, "verified_files": len(manifest["files"])}))
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
