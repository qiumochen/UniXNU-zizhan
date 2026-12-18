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
import sys
import tempfile
from typing import Sequence

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

MIN_FULL_ADT_BYTES = 600_000
DEFAULT_MAX_ESP_BYTES = 128 * 1024 * 1024
MACHO64_MAGICS = (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf")
REQUIRED_ESP_FILES = (
    "EFI/UniXNU/kernel.macho",
    "EFI/UniXNU/kernel.macho.adt",
    "EFI/UniXNU/unixnu.toml",
)
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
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


def render_unixnu_toml(
    *,
    title: str,
    boot_args: str,
    timeout_s: int = 3,
    kernel_rel: str = "kernel.macho",
    block_slices: Sequence[dict] = (),
) -> str:
    _validate_toml_basic_string(title, "title")
    _validate_toml_basic_string(boot_args, "boot_args")
    _validate_toml_basic_string(kernel_rel, "kernel_rel")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s < 0 or timeout_s > 60:
        raise ValueError(f"timeout_s out of range [0, 60]: {timeout_s}")
    lines = [
        "version = 1",
        f"timeout = {timeout_s}",
        "",
        "[[entry]]",
        f'title = "{title}"',
        'type = "xnu"',
        f'path = "{kernel_rel}"',
        f'args = "{boot_args}"',
    ]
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


def stage_esp_tree(
    *,
    output_dir: Path,
    kernel_path: Path,
    adt_path: Path,
    boot_args: str,
    title: str = "iPadOS 18 (zizhan ESP)",
    attended: bool = False,
    allow_small_adt: bool = False,
    block_slices: Sequence[dict] = (),
    menu_efi: Path | None = None,
    max_esp_bytes: int = DEFAULT_MAX_ESP_BYTES,
    strict_macho: bool = False,
    backup_dir: Path | None = None,
    require_rollback_backups: bool = False,
    delivery_gate_audit: Path | None = None,
    carbon_signoff_note: str | None = None,
    require_delivery_unlock: bool = False,
) -> dict:
    """Validate inputs and stage an isolated EFI/UniXNU tree with a SHA-256 manifest."""
    guards.validate_output_dir(output_dir)
    if isinstance(max_esp_bytes, bool) or not isinstance(max_esp_bytes, int) or max_esp_bytes <= 0:
        raise ValueError(f"invalid max_esp_bytes: {max_esp_bytes!r}")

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
    if strict_macho:
        validate_macho64_kernel(kernel_path)

    adt_size = _require_regular_file(adt_path, "ADT")
    if not allow_small_adt and adt_size < MIN_FULL_ADT_BYTES:
        raise ValueError(
            f"refusing truncated ADT ({adt_size} bytes < {MIN_FULL_ADT_BYTES}); full 642 KB ADT required"
        )

    menu_info = None
    menu_size = 0
    if menu_efi is not None:
        menu_info = _load_m4_helpers().inspect_pe_arm64(menu_efi)
        menu_size = menu_info["size_bytes"]

    tokens = [tok for tok in boot_args.split() if tok]
    guards.validate_boot_args_bounds(boot_args, [], max_cmdline=1020)
    guards.validate_unattended_args(tokens, attended=attended)
    toml_text = render_unixnu_toml(
        title=title,
        boot_args=boot_args,
        block_slices=block_slices,
    )
    toml_size = len(toml_text.encode("utf-8"))
    total_staged_bytes = kernel_size + adt_size + toml_size + menu_size
    if total_staged_bytes > max_esp_bytes:
        raise ValueError(
            f"staged ESP payload {total_staged_bytes} bytes exceeds partition limit {max_esp_bytes}"
        )

    efi_dir = output_dir / "EFI" / "UniXNU"
    efi_dir.mkdir(parents=True, exist_ok=True)
    dst_kernel = efi_dir / "kernel.macho"
    dst_adt = efi_dir / "kernel.macho.adt"
    dst_toml = efi_dir / "unixnu.toml"
    dst_menu = efi_dir / "ZizhanMenu.efi"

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
    if menu_efi is not None:
        _atomic_copy_file(menu_efi, dst_menu)
        files_map["EFI/UniXNU/ZizhanMenu.efi"] = {
            "bytes": dst_menu.stat().st_size,
            "sha256": sha256_file(dst_menu),
        }
    elif dst_menu.exists() or dst_menu.is_symlink():
        # Ensure idempotent re-stage without --menu-efi does not leave stale untracked EFI binary
        dst_menu.unlink()

    manifest = {
        "schema_version": 1,
        "attended": attended,
        "cmdline_bytes": len(boot_args.encode("utf-8")),
        "total_bytes": sum(m["bytes"] for m in files_map.values()),
        "max_esp_bytes": max_esp_bytes,
        "files": files_map,
        "block_slices": list(block_slices),
    }
    if menu_info is not None:
        manifest["menu_efi"] = menu_info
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
        if strict_macho and rel == "EFI/UniXNU/kernel.macho":
            validate_macho64_kernel(fp)
        total_bytes += actual_bytes
        verified_rels.add(rel_path.as_posix())
    if total_bytes > max_esp_bytes:
        raise ValueError(f"staged ESP tree total {total_bytes} bytes exceeds partition limit {max_esp_bytes}")
    if strict_no_extra:
        efi_dir = esp_dir / "EFI" / "UniXNU"
        if efi_dir.is_dir():
            for child in efi_dir.rglob("*"):
                if child.is_dir():
                    continue
                rel_posix = child.relative_to(esp_dir).as_posix()
                if rel_posix not in verified_rels:
                    raise ValueError(f"unexpected untracked file inside ESP tree: {rel_posix}")
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_stage = sub.add_parser("stage", help="Stage EFI/UniXNU tree + esp-manifest.json")
    p_stage.add_argument("--out", required=True, type=Path)
    p_stage.add_argument("--kernel", required=True, type=Path)
    p_stage.add_argument("--adt", required=True, type=Path)
    p_stage.add_argument("--boot-args", required=True)
    p_stage.add_argument("--title", default="iPadOS 18 (zizhan ESP)")
    p_stage.add_argument("--attended", action="store_true")
    p_stage.add_argument("--allow-small-adt", action="store_true")
    p_stage.add_argument("--block-slice", action="append", default=[])
    p_stage.add_argument("--menu-efi", type=Path, default=None)
    p_stage.add_argument("--max-esp-bytes", type=int, default=DEFAULT_MAX_ESP_BYTES)
    p_stage.add_argument("--strict-macho", action="store_true")
    p_stage.add_argument("--backup-dir", type=Path, default=None)
    p_stage.add_argument("--require-rollback-backups", action="store_true")
    p_stage.add_argument("--delivery-gate-audit", type=Path, default=None)
    p_stage.add_argument("--carbon-signoff-note", default=None)
    p_stage.add_argument("--require-delivery-unlock", action="store_true")

    p_verify = sub.add_parser("verify", help="Verify staged ESP tree against esp-manifest.json")
    p_verify.add_argument("--dir", required=True, type=Path)
    p_verify.add_argument("--max-esp-bytes", type=int, default=DEFAULT_MAX_ESP_BYTES)
    p_verify.add_argument("--strict-macho", action="store_true")
    p_verify.add_argument("--strict-no-extra", action="store_true")
    p_verify.add_argument("--delivery-gate-audit", type=Path, default=None)
    p_verify.add_argument("--carbon-signoff-note", default=None)
    p_verify.add_argument("--require-delivery-unlock", action="store_true")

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
                max_esp_bytes=args.max_esp_bytes,
                strict_macho=args.strict_macho,
                backup_dir=args.backup_dir,
                require_rollback_backups=args.require_rollback_backups,
                delivery_gate_audit=args.delivery_gate_audit,
                carbon_signoff_note=args.carbon_signoff_note,
                require_delivery_unlock=args.require_delivery_unlock,
            )
            print(json.dumps({
                "ok": True,
                "cmdline_bytes": manifest["cmdline_bytes"],
                "total_bytes": manifest["total_bytes"],
                "files": len(manifest["files"]),
            }))
            return 0
        manifest = verify_esp_tree(
            args.dir,
            max_esp_bytes=args.max_esp_bytes,
            strict_macho=args.strict_macho,
            strict_no_extra=args.strict_no_extra,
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
