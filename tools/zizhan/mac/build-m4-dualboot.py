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
import gzip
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

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
DELIVERY_AUDIT_SCHEMA = "zizhan-delivery-gate-audit-v1"
REQUIRED_ROLLBACK_PARTITIONS = ("boot_a", "boot_b", "recovery_b")

_INVALID_SIGNOFF_TOKENS = frozenset({
    "", "none", "null", "n/a", "na", "todo", "tbd", "pending", "skip",
    "skipped", "bypass", "waive", "waived", "false", "0", "no",
    "unverified", "machine_only", "machine-only", "auto", "fail",
    "failed", "blocked", "rejected",
})
_NEGATIVE_SIGNOFF_ID_RE = re.compile(
    r"(?:^|[\s:._/-])(?:fail|failed|block|blocked|pending|todo|tbd|skip|skipped|"
    r"bypass|waive|waived|reject|rejected|unverified|machine[_-]?only)(?:$|[\s:._/-])",
    re.I,
)
_POSITIVE_SIGNOFF_FILE_RE = re.compile(
    r"(?:DELIVERY_GATE_PASS|CARBON_VISUAL_PASS|CARBON_SIGNOFF(?:_PASS)?|"
    r"visual_signoff|逐帧|目视签收|Carbon[^\r\n]{0,40}PASS)",
    re.I,
)
_NEGATIVE_SIGNOFF_FILE_RE = re.compile(
    r"(?:DELIVERY_GATE_FAIL|MACHINE_FAIL|BLOCKED_BY_CARBON_DELIVERY_GATE|"
    r"\bPENDING\b|\bTODO\b|\bREJECTED\b)",
    re.I,
)
_STRONG_PASS_SIGNOFF_FILE_RE = re.compile(
    r"(?:DELIVERY_GATE_PASS|CARBON_VISUAL_PASS|CARBON_SIGNOFF_PASS)",
    re.I,
)


def _atomic_write_bytes(path: pathlib.Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_write_text(path: pathlib.Path, text: str, mode: int = 0o644) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


BOOT_MAGIC = b"ANDROID!"
BOOT_V4_HEADER_SIZE = 1584
PAGE_SIZE = 4096
RECOVERY_B_MAX_BYTES = 100 * 1024 * 1024
BOOT_B_MAX_BYTES = 192 * 1024 * 1024
MENU_EFI_MAX_BYTES = 4 * 1024 * 1024
SHIM_MAX_BYTES = 64 * 1024
DTB_MAX_BYTES = 4 * 1024 * 1024
PE_MACHINE_ARM64 = 0xAA64
PE32PLUS_MAGIC = 0x20B
PE_SUBSYS_EFI_APP = 10
UEFI_FD_SIZE = 0x300000
ANDROID_ALIGN = 2 * 1024 * 1024
SHIM_SENTINEL = struct.pack("<4Q",
                            0x1111111111111111,
                            0x2222222222222222,
                            0x3333333333333333,
                            0x4444444444444444)


def _require_regular_file(path: pathlib.Path, label: str) -> int:
    if path.is_symlink():
        raise ValueError(f"refusing symlink for {label}: {path.name}")
    if not path.is_file():
        raise ValueError(f"missing {label}: {path.name}")
    return path.stat().st_size


def _looks_like_signoff_path(raw_note: str) -> bool:
    s = raw_note.strip()
    if not s:
        return False
    if s.startswith(("/", "./", "../", "~")) or "/" in s or "\\" in s:
        return True
    return pathlib.Path(s).suffix.lower() in (".md", ".txt", ".json", ".log")


def _validate_carbon_signoff_note(raw_note: str | None) -> tuple[dict, list[str]]:
    """Validate explicit Carbon independent frame-by-frame visual signoff evidence."""
    note = (raw_note or "").strip()
    if not note:
        return {"kind": "missing", "ref": "", "valid": False}, ["missing_carbon_signoff_note"]
    if "\n" in note or "\r" in note or "\x00" in note:
        return {"kind": "id", "ref": note.splitlines()[0][:64], "valid": False}, ["carbon_signoff_note_multiline"]
    if note.lower() in _INVALID_SIGNOFF_TOKENS:
        return {"kind": "id", "ref": note, "valid": False}, [f"carbon_signoff_note_placeholder:{note}"]

    if _looks_like_signoff_path(note):
        p = pathlib.Path(note).expanduser()
        ref = p.name or note
        if p.is_symlink() or not p.is_file():
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_file_not_found:{ref}"]
        try:
            size = p.stat().st_size
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError as exc:
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_unreadable:{ref}:{exc}"]
        if size <= 0 or not text:
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_empty:{ref}"]
        if not _POSITIVE_SIGNOFF_FILE_RE.search(text):
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_missing_pass_marker:{ref}"]
        if _NEGATIVE_SIGNOFF_FILE_RE.search(text) and not _STRONG_PASS_SIGNOFF_FILE_RE.search(text):
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_contains_failure_marker:{ref}"]
        return {"kind": "file", "ref": ref, "valid": True, "bytes": size}, []

    if len(note) < 6 or not any(ch.isalnum() for ch in note):
        return {"kind": "id", "ref": note, "valid": False}, [f"carbon_signoff_id_too_short:{note}"]
    if _NEGATIVE_SIGNOFF_ID_RE.search(note):
        return {"kind": "id", "ref": note, "valid": False}, [f"carbon_signoff_id_rejected_keyword:{note}"]
    return {"kind": "id", "ref": note, "valid": True}, []


def evaluate_delivery_gate_unlock(
    audit_path: pathlib.Path | None,
    carbon_signoff_note: str | None = None,
) -> dict:
    """Validate permanent Carbon Delivery Gate audit JSON + visual signoff note."""
    reasons: list[str] = []
    audit_summary: dict = {
        "present": False,
        "schema": None,
        "machine_verdict": None,
        "blocking_failure_count": None,
        "carbon_visual_signoff_required": None,
        "visual_review_png_count": None,
        "waves_checked": [],
        "out_dir_ok": None,
    }
    if audit_path is None:
        reasons.append("missing_delivery_gate_audit")
    else:
        ap = pathlib.Path(audit_path).expanduser()
        if ap.is_symlink() or not ap.is_file():
            reasons.append(f"delivery_gate_audit_not_found:{ap.name}")
        else:
            audit_summary["present"] = True
            try:
                raw_obj = json.loads(ap.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError) as exc:
                raw_obj = None
                reasons.append(f"delivery_gate_audit_invalid_json:{exc}")
            if raw_obj is not None and not isinstance(raw_obj, dict):
                reasons.append("delivery_gate_audit_not_object")
                raw_obj = None
            if isinstance(raw_obj, dict):
                schema = raw_obj.get("schema")
                mv = raw_obj.get("machine_verdict")
                bfs = raw_obj.get("blocking_failures")
                bf_cnt = raw_obj.get("blocking_failure_count")
                cv_req = raw_obj.get("carbon_visual_signoff_required")
                png_cnt = raw_obj.get("visual_review_png_count")
                png_list = raw_obj.get("visual_review_pngs")

                audit_summary["schema"] = schema
                audit_summary["machine_verdict"] = mv
                audit_summary["carbon_visual_signoff_required"] = cv_req

                if schema != DELIVERY_AUDIT_SCHEMA:
                    reasons.append(f"delivery_gate_audit_bad_schema:{schema}")
                if mv != "MACHINE_PASS":
                    reasons.append(f"delivery_gate_machine_verdict_not_pass:{mv}")
                if not isinstance(bfs, list):
                    reasons.append("delivery_gate_blocking_failures_missing_or_invalid")
                else:
                    audit_summary["blocking_failure_count"] = len(bfs)
                    if len(bfs) > 0:
                        reasons.append(f"delivery_gate_blocking_failures_nonempty:{len(bfs)}")
                if bf_cnt is not None:
                    if isinstance(bf_cnt, bool) or not isinstance(bf_cnt, int) or bf_cnt != 0:
                        reasons.append(f"delivery_gate_blocking_failure_count_nonzero:{bf_cnt}")
                if cv_req is not True:
                    reasons.append(f"delivery_gate_tampered_carbon_signoff_policy:{cv_req}")

                eff_png_cnt: int | None = None
                if isinstance(png_cnt, int) and not isinstance(png_cnt, bool):
                    eff_png_cnt = png_cnt
                elif isinstance(png_list, list):
                    eff_png_cnt = len(png_list)
                audit_summary["visual_review_png_count"] = eff_png_cnt
                if eff_png_cnt is None or eff_png_cnt <= 0:
                    reasons.append(f"delivery_gate_visual_review_pngs_empty:{eff_png_cnt}")
                if isinstance(png_list, list) and eff_png_cnt is not None and len(png_list) != eff_png_cnt:
                    reasons.append(f"delivery_gate_visual_review_png_count_mismatch:{len(png_list)}!={eff_png_cnt}")

                waves = raw_obj.get("waves")
                if not isinstance(waves, dict):
                    reasons.append("delivery_gate_waves_missing")
                else:
                    for req_wave in ("wave1_obs15_16", "wave2_delivery"):
                        wobj = waves.get(req_wave)
                        if not isinstance(wobj, dict):
                            reasons.append(f"delivery_gate_missing_wave:{req_wave}")
                        else:
                            audit_summary["waves_checked"].append(req_wave)
                            if wobj.get("ok") is not True:
                                reasons.append(f"delivery_gate_wave_failed:{req_wave}")
                    w3 = waves.get("wave3_cam")
                    if w3 is not None:
                        if not isinstance(w3, dict) or w3.get("ok") is not True:
                            reasons.append("delivery_gate_wave_failed:wave3_cam")
                        else:
                            audit_summary["waves_checked"].append("wave3_cam")

                out_rep = raw_obj.get("out_dir_audit")
                if out_rep is not None:
                    if not isinstance(out_rep, dict) or out_rep.get("ok") is not True:
                        audit_summary["out_dir_ok"] = False
                        reasons.append("delivery_gate_out_dir_audit_failed")
                    else:
                        audit_summary["out_dir_ok"] = True

    signoff_info, signoff_reasons = _validate_carbon_signoff_note(carbon_signoff_note)
    reasons.extend(signoff_reasons)
    unlocked = len(reasons) == 0
    return {
        "unlocked": unlocked,
        "verdict": "DELIVERY_GATE_UNLOCKED" if unlocked else "BLOCKED_BY_CARBON_DELIVERY_GATE",
        "reasons": reasons,
        "audit": audit_summary,
        "carbon_signoff": signoff_info,
    }


def enforce_delivery_gate(
    audit_path: pathlib.Path | None,
    carbon_signoff_note: str | None = None,
    *,
    require_unlock: bool = False,
) -> dict | None:
    """Evaluate delivery gate when requested; raise ValueError when locked under require_unlock."""
    if not require_unlock and audit_path is None and not carbon_signoff_note:
        return None
    gate = evaluate_delivery_gate_unlock(audit_path, carbon_signoff_note)
    if require_unlock and not gate["unlocked"]:
        raise ValueError(f"BLOCKED_BY_CARBON_DELIVERY_GATE: {', '.join(gate['reasons'])}")
    return gate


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


def inspect_boot_v4(
    path: pathlib.Path,
    max_bytes: int,
    require_kernel: bool = True,
    *,
    require_payload: bool = False,
) -> dict:
    size_on_disk = _require_regular_file(path, "boot image")
    if size_on_disk < PAGE_SIZE:
        raise ValueError(f"boot image too small: {size_on_disk} bytes")
    if size_on_disk > max_bytes:
        raise ValueError(f"image size {size_on_disk} exceeds partition limit {max_bytes}")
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
    if require_payload and kernel_size == 0 and ramdisk_size == 0:
        raise ValueError("boot v4 image has empty kernel_size and ramdisk_size")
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


def inspect_pe_arm64(path: pathlib.Path, *, max_bytes: int = MENU_EFI_MAX_BYTES) -> dict:
    size_on_disk = _require_regular_file(path, "EFI binary")
    if size_on_disk < 0x100:
        raise ValueError(f"not a PE/COFF EFI binary (too small: {size_on_disk} bytes): {path.name}")
    if size_on_disk > max_bytes:
        raise ValueError(f"EFI binary {path.name} size {size_on_disk} exceeds limit {max_bytes}")
    data = path.read_bytes()
    if len(data) < 0x100 or data[:2] != b"MZ":
        raise ValueError(f"not a PE/COFF EFI binary: {path.name}")
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off < 0x40 or pe_off + 24 > len(data) or data[pe_off:pe_off + 4] != b"PE\x00\x00":
        raise ValueError(f"invalid PE signature at 0x{pe_off:x}")
    machine = struct.unpack_from("<H", data, pe_off + 4)[0]
    if machine != PE_MACHINE_ARM64:
        raise ValueError(f"expected ARM64 PE machine 0x{PE_MACHINE_ARM64:04x}, got 0x{machine:04x}")
    opt_sz = struct.unpack_from("<H", data, pe_off + 20)[0]
    if pe_off + 24 + opt_sz > len(data):
        raise ValueError(f"truncated PE optional header in {path.name}: opt_sz={opt_sz}")
    if opt_sz > 0:
        if opt_sz < 2:
            raise ValueError(f"invalid PE optional header size {opt_sz} in {path.name}")
        opt_magic = struct.unpack_from("<H", data, pe_off + 24)[0]
        if opt_magic != PE32PLUS_MAGIC:
            raise ValueError(f"expected PE32+ optional header 0x{PE32PLUS_MAGIC:04x}, got 0x{opt_magic:04x}")
        if opt_sz >= 70:
            subsystem = struct.unpack_from("<H", data, pe_off + 24 + 68)[0]
            if subsystem != PE_SUBSYS_EFI_APP:
                raise ValueError(f"expected EFI_APPLICATION subsystem ({PE_SUBSYS_EFI_APP}), got {subsystem}")
    return {
        "path": path.name,
        "size_bytes": len(data),
        "machine": f"0x{machine:04x}",
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _parse_files_sha256(path: pathlib.Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        if len(parts) != 2:
            continue
        digest, fname = parts[0].strip().lower(), parts[1].strip().lstrip("*")
        if SHA256_HEX_RE.fullmatch(digest) and fname:
            entries[pathlib.Path(fname).name] = digest
    return entries


def _parse_verify_tsv(path: pathlib.Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) >= 3:
            name = cols[0].strip()
            dump_sha = cols[2].strip().lower()
            if name and SHA256_HEX_RE.fullmatch(dump_sha):
                entries[name] = dump_sha
    return entries


def inspect_stock_backup_partition(
    path: pathlib.Path,
    partition: str,
    *,
    expected_raw_sha256: str | None = None,
    expected_disk_sha256: str | None = None,
) -> dict:
    """Read-only validator for stock boot_a / boot_b / recovery_b backup (.img or .img.gz)."""
    if partition not in ("boot_a", "boot_b", "recovery_b"):
        raise ValueError(f"unsupported rollback partition: {partition!r}")
    disk_bytes = _require_regular_file(path, f"{partition} backup")
    if disk_bytes <= 0:
        raise ValueError(f"empty {partition} backup: {path.name}")
    max_bytes = RECOVERY_B_MAX_BYTES if partition == "recovery_b" else BOOT_B_MAX_BYTES

    disk_sha = sha256_file(path)
    if expected_disk_sha256 is not None:
        if not SHA256_HEX_RE.fullmatch(expected_disk_sha256):
            raise ValueError(f"invalid expected disk sha256 for {partition}: {expected_disk_sha256!r}")
        if disk_sha != expected_disk_sha256.lower():
            raise ValueError(
                f"{partition} backup disk SHA-256 mismatch: got {disk_sha[:12]} != {expected_disk_sha256[:12]}"
            )

    with path.open("rb") as fh:
        sniff = fh.read(2)
    is_gz = path.suffix.lower() == ".gz" or sniff == b"\x1f\x8b"

    raw_hash = hashlib.sha256()
    raw_size = 0
    hdr = bytearray()
    k_head = bytearray()

    try:
        opener = (lambda p: gzip.open(p, "rb")) if is_gz else (lambda p: p.open("rb"))
        with opener(path) as stream:
            while True:
                chunk = stream.read(1 << 20)
                if not chunk:
                    break
                if len(hdr) < PAGE_SIZE:
                    need = PAGE_SIZE - len(hdr)
                    hdr.extend(chunk[:need])
                    rem = chunk[need:]
                else:
                    rem = chunk
                if rem and len(k_head) < 64:
                    k_head.extend(rem[: 64 - len(k_head)])
                raw_size += len(chunk)
                if raw_size > max_bytes:
                    raise ValueError(
                        f"{partition} backup uncompressed size > partition limit {max_bytes}"
                    )
                raw_hash.update(chunk)
    except (EOFError, OSError, zlib.error) as exc:
        raise ValueError(f"corrupt or truncated {partition} backup {path.name}: {exc}") from None

    if raw_size < PAGE_SIZE:
        raise ValueError(f"truncated {partition} backup ({raw_size} < {PAGE_SIZE} bytes): {path.name}")
    if bytes(hdr[:8]) != BOOT_MAGIC:
        raise ValueError(f"{partition} backup lacks ANDROID! boot header magic: {path.name}")
    kernel_size, ramdisk_size, os_version, header_size = struct.unpack_from("<4I", hdr, 8)
    header_version = struct.unpack_from("<I", hdr, 40)[0]
    if header_version != 4 or header_size != BOOT_V4_HEADER_SIZE:
        raise ValueError(
            f"{partition} backup expected Android boot v4 (hdr_size={BOOT_V4_HEADER_SIZE}), "
            f"got v{header_version} (hdr_size={header_size})"
        )
    signature_size = struct.unpack_from("<I", hdr, 1580)[0]
    min_bytes = (
        PAGE_SIZE
        + align_up(kernel_size, PAGE_SIZE)
        + align_up(ramdisk_size, PAGE_SIZE)
        + align_up(signature_size, PAGE_SIZE)
    )
    if raw_size < min_bytes:
        raise ValueError(f"truncated {partition} backup: size={raw_size} < required={min_bytes}")

    if partition in ("boot_a", "boot_b"):
        if kernel_size <= 0:
            raise ValueError(f"{partition} backup has kernel_size=0")
        if len(k_head) < 64 or bytes(k_head[:2]) != b"MZ" or bytes(k_head[56:60]) != b"ARMd":
            raise ValueError(f"{partition} backup missing ARM64 Linux Image header (MZ + ARMd)")
    else:
        if kernel_size == 0 and ramdisk_size == 0:
            raise ValueError(f"{partition} backup has empty kernel_size and ramdisk_size")

    raw_sha = raw_hash.hexdigest()
    if expected_raw_sha256 is not None:
        if not SHA256_HEX_RE.fullmatch(expected_raw_sha256):
            raise ValueError(f"invalid expected raw sha256 for {partition}: {expected_raw_sha256!r}")
        if raw_sha != expected_raw_sha256.lower():
            raise ValueError(
                f"{partition} backup raw SHA-256 mismatch: got {raw_sha[:12]} != {expected_raw_sha256[:12]}"
            )

    return {
        "partition": partition,
        "path": path.name,
        "compressed_gzip": is_gz,
        "disk_bytes": disk_bytes,
        "disk_sha256": disk_sha,
        "raw_bytes": raw_size,
        "raw_sha256": raw_sha,
        "max_partition_bytes": max_bytes,
        "header_version": header_version,
        "kernel_size": kernel_size,
        "ramdisk_size": ramdisk_size,
        "signature_size": signature_size,
        "os_version": os_version,
    }


def _find_partition_backup(backup_dir: pathlib.Path, partition: str) -> pathlib.Path | None:
    for candidate_name in (f"{partition}.stock.img", f"{partition}.img", f"{partition}.img.gz"):
        cand = backup_dir / candidate_name
        if cand.exists() or cand.is_symlink():
            return cand
    return None


def verify_rollback_backups(
    *,
    backup_dir: pathlib.Path | None = None,
    boot_a: pathlib.Path | None = None,
    boot_b: pathlib.Path | None = None,
    recovery_b: pathlib.Path | None = None,
    require_all: bool = True,
    expected_stock_boot_b_sha: str | None = None,
) -> dict:
    """Verify stock boot_a / boot_b / recovery_b rollback backups (non-empty, non-truncated, SHA-256)."""
    disk_sha_map: dict[str, str] = {}
    raw_sha_map: dict[str, str] = {}
    if backup_dir is not None:
        if backup_dir.is_symlink() or not backup_dir.is_dir():
            raise ValueError(f"rollback backup directory not found: {backup_dir}")
        fsha = backup_dir / "files.sha256"
        if fsha.is_file() and not fsha.is_symlink():
            disk_sha_map = _parse_files_sha256(fsha)
        vtsv = backup_dir / "verify.tsv"
        if vtsv.is_file() and not vtsv.is_symlink():
            raw_sha_map = _parse_verify_tsv(vtsv)

    resolved: dict[str, pathlib.Path | None] = {
        "boot_a": boot_a or (_find_partition_backup(backup_dir, "boot_a") if backup_dir is not None else None),
        "boot_b": boot_b or (_find_partition_backup(backup_dir, "boot_b") if backup_dir is not None else None),
        "recovery_b": recovery_b or (_find_partition_backup(backup_dir, "recovery_b") if backup_dir is not None else None),
    }

    missing = [part for part in REQUIRED_ROLLBACK_PARTITIONS if resolved[part] is None]
    if require_all and missing:
        raise ValueError(f"incomplete stock rollback backups: missing {', '.join(missing)}")

    verified: dict[str, dict] = {}
    for part in REQUIRED_ROLLBACK_PARTITIONS:
        p = resolved[part]
        if p is None:
            continue
        exp_disk = disk_sha_map.get(p.name) if (backup_dir is not None and p.parent.resolve() == backup_dir.resolve()) else None
        exp_raw = raw_sha_map.get(part) if (backup_dir is not None and p.parent.resolve() == backup_dir.resolve()) else None
        if part == "boot_b" and expected_stock_boot_b_sha is not None:
            if exp_raw is not None and exp_raw.lower() != expected_stock_boot_b_sha.lower():
                raise ValueError(
                    f"boot_b verify.tsv SHA-256 {exp_raw[:12]} conflicts with expected {expected_stock_boot_b_sha[:12]}"
                )
            exp_raw = expected_stock_boot_b_sha
        verified[part] = inspect_stock_backup_partition(
            p,
            part,
            expected_raw_sha256=exp_raw,
            expected_disk_sha256=exp_disk,
        )

    complete = all(part in verified for part in REQUIRED_ROLLBACK_PARTITIONS)
    return {
        "ok": complete if require_all else bool(verified),
        "complete_trio": complete,
        "missing": missing,
        "files_sha256_checked": bool(disk_sha_map),
        "verify_tsv_checked": bool(raw_sha_map),
        "partitions": verified,
    }


def stage_route1_recovery(
    uefi_shell: pathlib.Path,
    out_dir: pathlib.Path,
    menu_efi: pathlib.Path | None = None,
    *,
    backup_dir: pathlib.Path | None = None,
    rollback_boot_a: pathlib.Path | None = None,
    rollback_boot_b: pathlib.Path | None = None,
    rollback_recovery_b: pathlib.Path | None = None,
    require_rollback_backups: bool = False,
    delivery_gate_audit: pathlib.Path | None = None,
    carbon_signoff_note: str | None = None,
    require_delivery_unlock: bool = False,
) -> dict:
    guards.validate_output_dir(out_dir)
    if (out_dir / "m4-route2-manifest.json").exists():
        raise ValueError(f"refusing to mix Route 1 into existing Route 2 bundle dir: {out_dir}")
    gate_info = enforce_delivery_gate(
        delivery_gate_audit,
        carbon_signoff_note,
        require_unlock=require_delivery_unlock,
    )
    backup_info = None
    if require_rollback_backups or any(x is not None for x in (backup_dir, rollback_boot_a, rollback_boot_b, rollback_recovery_b)):
        backup_info = verify_rollback_backups(
            backup_dir=backup_dir,
            boot_a=rollback_boot_a,
            boot_b=rollback_boot_b,
            recovery_b=rollback_recovery_b,
            require_all=require_rollback_backups,
        )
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
    if backup_info is not None:
        manifest["rollback_backups"] = backup_info
    if gate_info is not None:
        manifest["delivery_gate"] = gate_info
    _atomic_write_text(out_dir / "m4-route1-manifest.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


def stage_route2_inverted(
    shim_path: pathlib.Path,
    uefi_fd_path: pathlib.Path,
    dtb_path: pathlib.Path,
    stock_boot_path: pathlib.Path,
    out_dir: pathlib.Path,
    menu_efi: pathlib.Path | None = None,
    *,
    backup_dir: pathlib.Path | None = None,
    rollback_boot_a: pathlib.Path | None = None,
    rollback_boot_b: pathlib.Path | None = None,
    rollback_recovery_b: pathlib.Path | None = None,
    require_rollback_backups: bool = False,
    delivery_gate_audit: pathlib.Path | None = None,
    carbon_signoff_note: str | None = None,
    require_delivery_unlock: bool = False,
) -> dict:
    """Assemble a compact pure-RAM Route 2 inverted BootShim image (0 ms default Android).

    Layout (kernel field, uncompressed, PongFatSize=0 for dynamic UFS ESP loading):
      BootShimInverted | UEFI FD (3 MiB) | DTB | 2 MiB align pad | stock Android Image
    Ramdisk preserves stock boot_b ramdisk untouched.
    """
    guards.validate_output_dir(out_dir)
    if (out_dir / "m4-route1-manifest.json").exists():
        raise ValueError(f"refusing to mix Route 2 into existing Route 1 bundle dir: {out_dir}")
    gate_info = enforce_delivery_gate(
        delivery_gate_audit,
        carbon_signoff_note,
        require_unlock=require_delivery_unlock,
    )
    stock_info = inspect_boot_v4(stock_boot_path, BOOT_B_MAX_BYTES, require_kernel=True)
    backup_info = None
    if require_rollback_backups or any(x is not None for x in (backup_dir, rollback_boot_a, rollback_boot_b, rollback_recovery_b)):
        backup_info = verify_rollback_backups(
            backup_dir=backup_dir,
            boot_a=rollback_boot_a,
            boot_b=rollback_boot_b,
            recovery_b=rollback_recovery_b,
            require_all=require_rollback_backups,
            expected_stock_boot_b_sha=stock_info["sha256"] if (rollback_boot_b is not None or backup_dir is not None) else None,
        )
    menu_info = inspect_pe_arm64(menu_efi) if menu_efi is not None else None
    stock_raw = stock_boot_path.read_bytes()
    k_size = stock_info["kernel_size"]
    r_size = stock_info["ramdisk_size"]
    stock_kernel = stock_raw[PAGE_SIZE:PAGE_SIZE + k_size]
    ramdisk_at = PAGE_SIZE + align_up(k_size, PAGE_SIZE)
    stock_ramdisk = stock_raw[ramdisk_at:ramdisk_at + r_size]
    if stock_kernel[:2] != b"MZ" or stock_kernel[56:60] != b"ARMd":
        raise ValueError("stock Android kernel missing ARM64 Linux Image header (MZ + ARMd)")

    shim_sz = _require_regular_file(shim_path, "BootShimInverted.bin")
    if shim_sz < 64 or shim_sz > SHIM_MAX_BYTES:
        raise ValueError(f"BootShimInverted.bin size {shim_sz} out of allowed range [64, {SHIM_MAX_BYTES}]")
    shim_raw = bytearray(shim_path.read_bytes())
    sentinel_at = shim_raw.find(SHIM_SENTINEL)
    if sentinel_at < 64 or sentinel_at + 48 > len(shim_raw):
        raise ValueError("BootShimInverted.bin missing valid 64-bit patch sentinel table (offset >= 64)")
    if shim_raw.find(SHIM_SENTINEL, sentinel_at + 1) >= 0:
        raise ValueError("BootShimInverted.bin has duplicate patch sentinel table")
    if shim_raw[56:60] != b"ARMd":
        raise ValueError("BootShimInverted.bin missing ARM64 kernel header (REQUIRES_KERNEL_HEADER=1)")

    fd_sz = _require_regular_file(uefi_fd_path, "UEFI FD")
    if fd_sz != UEFI_FD_SIZE:
        raise ValueError(f"UEFI FD size {fd_sz} != expected {UEFI_FD_SIZE}")
    fd_raw = uefi_fd_path.read_bytes()
    dtb_sz = _require_regular_file(dtb_path, "DTB")
    if dtb_sz < 64 or dtb_sz > DTB_MAX_BYTES:
        raise ValueError(f"DTB size {dtb_sz} out of allowed range [64, {DTB_MAX_BYTES}]")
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
    if backup_info is not None:
        manifest["rollback_backups"] = backup_info
    if gate_info is not None:
        manifest["delivery_gate"] = gate_info
    _atomic_write_text(out_dir / "m4-route2-manifest.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


def verify_staged_bundle(
    bundle_dir: pathlib.Path,
    stock_boot: pathlib.Path | None = None,
    menu_efi: pathlib.Path | None = None,
    *,
    backup_dir: pathlib.Path | None = None,
    rollback_boot_a: pathlib.Path | None = None,
    rollback_boot_b: pathlib.Path | None = None,
    rollback_recovery_b: pathlib.Path | None = None,
    require_rollback_backups: bool = False,
    delivery_gate_audit: pathlib.Path | None = None,
    carbon_signoff_note: str | None = None,
    require_delivery_unlock: bool = False,
) -> dict:
    """Host-only integrity & rollback readiness self-check for staged M4 bundles."""
    if bundle_dir.is_symlink() or not bundle_dir.is_dir():
        raise ValueError(f"bundle directory not found: {bundle_dir}")
    bundle_resolved = bundle_dir.resolve()
    r1_manifest = bundle_dir / "m4-route1-manifest.json"
    r2_manifest = bundle_dir / "m4-route2-manifest.json"
    if (r1_manifest.exists() or r1_manifest.is_symlink()) and (r2_manifest.exists() or r2_manifest.is_symlink()):
        raise ValueError(f"ambiguous bundle: both Route 1 and Route 2 manifests exist in {bundle_dir}")
    if r1_manifest.exists() or r1_manifest.is_symlink():
        manifest_path = r1_manifest
        route_kind = "route1"
        max_bytes = RECOVERY_B_MAX_BYTES
    elif r2_manifest.exists() or r2_manifest.is_symlink():
        manifest_path = r2_manifest
        route_kind = "route2"
        max_bytes = BOOT_B_MAX_BYTES
    else:
        raise ValueError(f"no m4-route1/route2 manifest found in {bundle_dir}")

    _require_regular_file(manifest_path, "M4 manifest")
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
    _require_regular_file(img_path, f"rehearsal image {img_name}")
    if not img_path.resolve().is_relative_to(bundle_resolved):
        raise ValueError(f"rehearsal image escapes bundle directory: {img_name!r}")
    live_info = inspect_boot_v4(img_path, max_bytes, require_kernel=True)
    if live_info["sha256"].lower() != expected_sha.lower():
        raise ValueError(
            f"rehearsal image sha256 mismatch: expected={expected_sha[:12]} live={live_info['sha256'][:12]}"
        )

    if route_kind == "route2":
        # Deeply inspect embedded BootShim + aligned stock Android kernel inside Route 2 image
        and_off = manifest.get("android_offset")
        and_sz = manifest.get("android_size")
        and_crc = manifest.get("android_crc32")
        if (
            isinstance(and_off, bool) or not isinstance(and_off, int)
            or and_off <= 0 or (and_off % ANDROID_ALIGN) != 0
        ):
            raise ValueError(f"invalid Route 2 android_offset: {and_off!r}")
        if isinstance(and_sz, bool) or not isinstance(and_sz, int) or and_sz < 64:
            raise ValueError(f"invalid Route 2 android_size: {and_sz!r}")
        if not isinstance(and_crc, str) or not re.fullmatch(r"0x[0-9a-fA-F]{8}", and_crc):
            raise ValueError(f"invalid Route 2 android_crc32: {and_crc!r}")
        img_raw = img_path.read_bytes()
        field = img_raw[PAGE_SIZE:PAGE_SIZE + live_info["kernel_size"]]
        if len(field) < 64 or field[56:60] != b"ARMd":
            raise ValueError("Route 2 rehearsal image missing BootShim ARMd header")
        if and_off + and_sz > len(field):
            raise ValueError(f"Route 2 android payload [{and_off:#x}+{and_sz}] exceeds kernel field {len(field)}")
        embedded_kern = field[and_off:and_off + and_sz]
        if embedded_kern[:2] != b"MZ" or embedded_kern[56:60] != b"ARMd":
            raise ValueError("Route 2 embedded Android kernel missing MZ/ARMd header")
        embedded_crc = f"0x{zlib.crc32(embedded_kern) & 0xFFFFFFFF:08x}"
        if embedded_crc != and_crc.lower():
            raise ValueError(f"Route 2 embedded Android CRC32 mismatch: got {embedded_crc} != {and_crc}")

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

    stock_boot_sha: str | None = None
    if stock_boot is not None:
        stock_info = inspect_boot_v4(stock_boot, BOOT_B_MAX_BYTES, require_kernel=True)
        stock_boot_sha = stock_info["sha256"]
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

    if require_rollback_backups or any(x is not None for x in (backup_dir, rollback_boot_a, rollback_boot_b, rollback_recovery_b)):
        result["rollback_backups"] = verify_rollback_backups(
            backup_dir=backup_dir,
            boot_a=rollback_boot_a,
            boot_b=rollback_boot_b,
            recovery_b=rollback_recovery_b,
            require_all=require_rollback_backups,
            expected_stock_boot_b_sha=stock_boot_sha,
        )

    gate_info = enforce_delivery_gate(
        delivery_gate_audit,
        carbon_signoff_note,
        require_unlock=require_delivery_unlock,
    )
    if gate_info is not None:
        result["delivery_gate"] = gate_info

    return result


def _add_guard_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--backup-dir", type=pathlib.Path, default=None,
                        help="Directory containing stock boot_a/boot_b/recovery_b backups (.img or .img.gz)")
    parser.add_argument("--rollback-boot-a", type=pathlib.Path, default=None)
    parser.add_argument("--rollback-boot-b", type=pathlib.Path, default=None)
    parser.add_argument("--rollback-recovery-b", type=pathlib.Path, default=None)
    parser.add_argument("--require-rollback-backups", action="store_true",
                        help="Refuse unless stock boot_a, boot_b, and recovery_b backups all pass verification")
    parser.add_argument("--delivery-gate-audit", type=pathlib.Path, default=None,
                        help="Optional zizhan-delivery-gate-audit-v1 JSON report for Carbon delivery gate check")
    parser.add_argument("--carbon-signoff-note", default=None,
                        help="Explicit Carbon frame-by-frame visual signoff file path or structured ID")
    parser.add_argument("--require-delivery-unlock", action="store_true",
                        help="Hard-block unless Carbon delivery gate audit + visual signoff are unlocked")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_r1 = sub.add_parser("stage-route1", help="Validate and stage Route 1 recovery_b v4 rehearsal bundle")
    p_r1.add_argument("--uefi-shell", required=True, type=pathlib.Path)
    p_r1.add_argument("--out-dir", required=True, type=pathlib.Path)
    p_r1.add_argument("--menu-efi", type=pathlib.Path)
    _add_guard_flags(p_r1)

    p_r2 = sub.add_parser("stage-route2", help="Assemble Route 2 inverted BootShim pure-RAM test image")
    p_r2.add_argument("--shim", required=True, type=pathlib.Path)
    p_r2.add_argument("--uefi-fd", required=True, type=pathlib.Path)
    p_r2.add_argument("--dtb", required=True, type=pathlib.Path)
    p_r2.add_argument("--stock-boot", required=True, type=pathlib.Path)
    p_r2.add_argument("--out-dir", required=True, type=pathlib.Path)
    p_r2.add_argument("--menu-efi", type=pathlib.Path)
    _add_guard_flags(p_r2)

    p_v = sub.add_parser("verify-v4", help="Verify an Android v4 image against partition limits")
    p_v.add_argument("image", type=pathlib.Path)
    p_v.add_argument("--partition", choices=("recovery_b", "boot_b"), default="recovery_b")

    p_vb = sub.add_parser("verify-bundle", help="Verify staged M4 manifest, image SHA-256, EFI & stock rollback")
    p_vb.add_argument("bundle_dir", type=pathlib.Path)
    p_vb.add_argument("--stock-boot", type=pathlib.Path)
    p_vb.add_argument("--menu-efi", type=pathlib.Path)
    _add_guard_flags(p_vb)

    p_bk = sub.add_parser("verify-backups", help="Verify stock boot_a / boot_b / recovery_b rollback backup set")
    p_bk.add_argument("--backup-dir", type=pathlib.Path, default=None)
    p_bk.add_argument("--rollback-boot-a", type=pathlib.Path, default=None)
    p_bk.add_argument("--rollback-boot-b", type=pathlib.Path, default=None)
    p_bk.add_argument("--rollback-recovery-b", type=pathlib.Path, default=None)
    p_bk.add_argument("--expected-boot-b-sha256", default=None)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "stage-route1":
            res = stage_route1_recovery(
                args.uefi_shell,
                args.out_dir,
                args.menu_efi,
                backup_dir=args.backup_dir,
                rollback_boot_a=args.rollback_boot_a,
                rollback_boot_b=args.rollback_boot_b,
                rollback_recovery_b=args.rollback_recovery_b,
                require_rollback_backups=args.require_rollback_backups,
                delivery_gate_audit=args.delivery_gate_audit,
                carbon_signoff_note=args.carbon_signoff_note,
                require_delivery_unlock=args.require_delivery_unlock,
            )
            print(json.dumps(res, indent=2))
            return 0
        if args.cmd == "stage-route2":
            res = stage_route2_inverted(
                args.shim,
                args.uefi_fd,
                args.dtb,
                args.stock_boot,
                args.out_dir,
                args.menu_efi,
                backup_dir=args.backup_dir,
                rollback_boot_a=args.rollback_boot_a,
                rollback_boot_b=args.rollback_boot_b,
                rollback_recovery_b=args.rollback_recovery_b,
                require_rollback_backups=args.require_rollback_backups,
                delivery_gate_audit=args.delivery_gate_audit,
                carbon_signoff_note=args.carbon_signoff_note,
                require_delivery_unlock=args.require_delivery_unlock,
            )
            print(json.dumps(res, indent=2))
            return 0
        if args.cmd == "verify-v4":
            limit = RECOVERY_B_MAX_BYTES if args.partition == "recovery_b" else BOOT_B_MAX_BYTES
            res = inspect_boot_v4(args.image, limit, require_kernel=True)
            print(json.dumps(res, indent=2))
            return 0
        if args.cmd == "verify-bundle":
            res = verify_staged_bundle(
                args.bundle_dir,
                args.stock_boot,
                args.menu_efi,
                backup_dir=args.backup_dir,
                rollback_boot_a=args.rollback_boot_a,
                rollback_boot_b=args.rollback_boot_b,
                rollback_recovery_b=args.rollback_recovery_b,
                require_rollback_backups=args.require_rollback_backups,
                delivery_gate_audit=args.delivery_gate_audit,
                carbon_signoff_note=args.carbon_signoff_note,
                require_delivery_unlock=args.require_delivery_unlock,
            )
            print(json.dumps(res, indent=2))
            return 0
        if args.cmd == "verify-backups":
            res = verify_rollback_backups(
                backup_dir=args.backup_dir,
                boot_a=args.rollback_boot_a,
                boot_b=args.rollback_boot_b,
                recovery_b=args.rollback_recovery_b,
                require_all=True,
                expected_stock_boot_b_sha=args.expected_boot_b_sha256,
            )
            print(json.dumps(res, indent=2))
            return 0
        return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
