#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host-only M3 standalone dual-boot A' image preflight verifier & gated operator script generator.

Strictly offline: never invokes adb, fastboot, or device writes. Validates:
  1. zizhan-m3-aprime-boot-v1 manifest schema and output image SHA256 / 192 MiB partition geometry
  2. Android boot image v4 header (ANDROID!, version 4, header_size 1584, kernel_field <= 190.13 MiB)
  3. Embedded PONGFAT1 header + CRC32 + UEFI FD (3 MiB) + embedded stock Android ARM64 Image (MZ + ARMd)
  4. AVB footer (AVBf) + optional gzipped stock boot_b backup SHA256 match
  5. Optional --emit-scripts DIR generating ZIZHAN_USER_PRESENT=yes-gated RAM-test & rollback scripts
"""
import argparse
import gzip
import hashlib
import importlib.util
import json
import os
import re
import shlex
import struct
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

PARTITION_BYTES = 201326592
PAGE_BYTES = 4096
MAX_KERNEL_FIELD = 199364608
UEFI_FD_BYTES = 0x300000
PONGFAT_MAGIC = b"PONGFAT1"
PONGFAT_HEADER = 4096
SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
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


def _require_non_bool_int(val, label: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"manifest {label} must be an integer, got {val!r}")
    return val


def _require_regular_file(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing symlink for {label}: {path.name}")
    if not path.is_file():
        raise FileNotFoundError(f"missing {label}: {path}")


def _require_dict(obj, label: str) -> dict:
    if not isinstance(obj, dict):
        raise ValueError(f"manifest {label} must be a JSON object")
    return obj


def _require_sha256(val, label: str) -> str:
    if not isinstance(val, str) or not SHA256_HEX_RE.fullmatch(val):
        raise ValueError(f"invalid SHA-256 hex for {label}: {val!r}")
    return val.lower()


def _atomic_write_executable(path: Path, text: str, mode: int = 0o755) -> None:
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


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_gzip(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    total = 0
    with gzip.open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 << 20), b""):
            total += len(chunk)
            h.update(chunk)
    return total, h.hexdigest()


def verify_m3_package(
    manifest_path: Path,
    backup_boot_gz: Path | None = None,
    check_sha: bool = True,
    *,
    backup_boot_raw: Path | None = None,
    backup_dir: Path | None = None,
    require_backup: bool = False,
    delivery_gate_audit: Path | None = None,
    carbon_signoff_note: str | None = None,
    require_delivery_unlock: bool = False,
) -> dict:
    _require_regular_file(manifest_path, "manifest")
    gate_info = None
    if require_delivery_unlock or delivery_gate_audit is not None or carbon_signoff_note:
        gate_info = _load_m4_helpers().enforce_delivery_gate(
            delivery_gate_audit,
            carbon_signoff_note,
            require_unlock=require_delivery_unlock,
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid manifest JSON: {exc}") from None
    _require_dict(manifest, "root")
    if manifest.get("format") != "zizhan-m3-aprime-boot-v1":
        raise ValueError(f"unexpected manifest format: {manifest.get('format')!r}")

    layout = _require_dict(manifest.get("layout"), "layout")
    out_info = _require_dict(manifest.get("output"), "output")
    shim_info = _require_dict(manifest.get("bootshim"), "bootshim")
    symbols = _require_dict(shim_info.get("symbols"), "bootshim.symbols")
    pongfat_info = _require_dict(manifest.get("pongfat"), "pongfat")
    inputs_info = _require_dict(manifest.get("inputs"), "inputs")
    stock_info = _require_dict(inputs_info.get("stock_boot"), "inputs.stock_boot")
    uefi_fd_info = _require_dict(inputs_info.get("uefi_fd"), "inputs.uefi_fd")

    out_sha = _require_sha256(out_info.get("sha256"), "output.sha256")
    stock_sha = _require_sha256(stock_info.get("sha256"), "inputs.stock_boot.sha256")
    pf_expected_sha = (
        _require_sha256(pongfat_info["sha256"], "pongfat.sha256")
        if "sha256" in pongfat_info and pongfat_info["sha256"] is not None
        else None
    )

    if not isinstance(out_info.get("path"), str) or not out_info["path"]:
        raise ValueError("manifest output.path must be a non-empty string")
    if not isinstance(stock_info.get("path"), str) or not stock_info["path"]:
        raise ValueError("manifest inputs.stock_boot.path must be a non-empty string")
    if ".." in Path(out_info["path"]).parts:
        raise ValueError(f"unsafe path traversal in output.path: {out_info['path']!r}")

    img_path = Path(out_info["path"])
    if img_path.is_symlink():
        raise ValueError(f"refusing symlink for M3 image: {img_path.name}")
    if not img_path.is_file():
        candidate = manifest_path.parent / img_path.name
        if candidate.is_symlink():
            raise ValueError(f"refusing symlink for M3 image: {candidate.name}")
        if candidate.is_file():
            img_path = candidate
        else:
            raise FileNotFoundError(f"missing M3 image: {out_info['path']}")

    part_bytes = _require_non_bool_int(layout.get("partition_bytes"), "layout.partition_bytes")
    out_bytes = _require_non_bool_int(out_info.get("bytes"), "output.bytes")
    k_field_manifest = _require_non_bool_int(layout.get("kernel_field_bytes"), "layout.kernel_field_bytes")
    ramdisk_manifest = _require_non_bool_int(layout.get("ramdisk_bytes"), "layout.ramdisk_bytes")

    size = img_path.stat().st_size
    if size != PARTITION_BYTES or part_bytes != PARTITION_BYTES or out_bytes != PARTITION_BYTES:
        raise ValueError(f"partition size mismatch: file={size} layout={part_bytes} expected={PARTITION_BYTES}")

    if check_sha:
        actual_sha = sha256_file(img_path)
        if actual_sha != out_sha:
            raise ValueError(f"M3 image sha256 mismatch: actual={actual_sha} manifest={out_sha}")

    with open(img_path, "rb") as f:
        hdr = f.read(PAGE_BYTES)
        if len(hdr) != PAGE_BYTES or hdr[:8] != b"ANDROID!":
            raise ValueError("missing ANDROID! boot header magic")
        k_size, r_size = struct.unpack_from("<2I", hdr, 8)
        hdr_size = struct.unpack_from("<I", hdr, 20)[0]
        hdr_ver = struct.unpack_from("<I", hdr, 40)[0]
        if hdr_ver != 4 or hdr_size != 1584:
            raise ValueError(f"expected Android boot v4 (hdr_size=1584), got v{hdr_ver} (hdr_size={hdr_size})")
        if k_size != k_field_manifest or k_size <= 0 or k_size > MAX_KERNEL_FIELD:
            raise ValueError(f"invalid kernel_field_bytes: hdr={k_size} manifest={k_field_manifest}")
        if r_size != ramdisk_manifest:
            raise ValueError(f"ramdisk_bytes mismatch: hdr={r_size} manifest={ramdisk_manifest}")

        # Verify BootShim patched symbols inside field
        shim_len = shim_info.get("bytes")
        if not isinstance(shim_len, int) or isinstance(shim_len, bool) or shim_len <= 0 or shim_len > PARTITION_BYTES - PAGE_BYTES:
            raise ValueError(f"invalid bootshim.bytes: {shim_len!r}")
        f.seek(PAGE_BYTES)
        shim_bytes = f.read(shim_len)
        if len(shim_bytes) != shim_len:
            raise ValueError(f"truncated BootShim: got {len(shim_bytes)} != {shim_len}")
        for sym in ("_Head", "_StackSize", "_AndroidOffset", "_PongFatOffset", "_PongFatSize", "_FdOffset", "_Payload"):
            if sym not in symbols:
                raise ValueError(f"missing BootShim symbol {sym}")
            sym_off = symbols[sym]
            if not isinstance(sym_off, int) or isinstance(sym_off, bool) or sym_off < 0:
                raise ValueError(f"invalid BootShim symbol offset {sym}={sym_off!r}")
        for sym in ("_AndroidOffset", "_PongFatOffset", "_PongFatSize", "_FdOffset"):
            if symbols[sym] + 8 > len(shim_bytes):
                raise ValueError(f"BootShim symbol {sym} offset {symbols[sym]} out of range (len={len(shim_bytes)})")
        patched_android = struct.unpack_from("<Q", shim_bytes, symbols["_AndroidOffset"])[0]
        patched_pf_off = struct.unpack_from("<Q", shim_bytes, symbols["_PongFatOffset"])[0]
        patched_pf_sz = struct.unpack_from("<Q", shim_bytes, symbols["_PongFatSize"])[0]
        patched_fd_off = struct.unpack_from("<Q", shim_bytes, symbols["_FdOffset"])[0]
        if patched_android != layout.get("android_offset"):
            raise ValueError(f"_AndroidOffset mismatch: {patched_android} != {layout.get('android_offset')}")
        if patched_pf_off != layout.get("pongfat_offset"):
            raise ValueError(f"_PongFatOffset mismatch: {patched_pf_off} != {layout.get('pongfat_offset')}")
        if patched_fd_off != layout.get("fd_offset"):
            raise ValueError(f"_FdOffset mismatch: {patched_fd_off} != {layout.get('fd_offset')}")

        # Verify PONGFAT1 header, CRC32, and optional full PONGFAT SHA-256
        if layout.get("pongfat_in_field"):
            pf_file_off = PAGE_BYTES + symbols["_Payload"] + layout["pongfat_offset"]
            if patched_pf_sz != pongfat_info.get("bytes"):
                raise ValueError(f"_PongFatSize mismatch: {patched_pf_sz} != {pongfat_info.get('bytes')}")
        else:
            pf_file_off = layout.get("ramdisk_offset")
        if not isinstance(pf_file_off, int) or isinstance(pf_file_off, bool) or pf_file_off < 0 or pf_file_off + PONGFAT_HEADER > size:
            raise ValueError(f"PONGFAT offset out of range: {pf_file_off!r}")
        f.seek(pf_file_off)
        pf_hdr = f.read(PONGFAT_HEADER)
        if len(pf_hdr) != PONGFAT_HEADER or pf_hdr[:8] != PONGFAT_MAGIC:
            raise ValueError(f"missing PONGFAT1 magic at offset {pf_file_off:#x}")
        fat_bytes, fat_crc = struct.unpack_from("<QI", pf_hdr, 16)
        if fat_bytes <= 0 or PONGFAT_HEADER + fat_bytes != pongfat_info.get("bytes"):
            raise ValueError(f"PONGFAT size mismatch: {PONGFAT_HEADER + fat_bytes} != {pongfat_info.get('bytes')}")
        if pf_file_off + PONGFAT_HEADER + fat_bytes > size:
            raise ValueError("PONGFAT payload exceeds partition size")
        pf_sha_acc = hashlib.sha256(pf_hdr) if pf_expected_sha is not None else None
        crc_acc = 0
        rem = fat_bytes
        fat_sample = bytearray()
        while rem > 0:
            chunk = f.read(min(1 << 20, rem))
            if not chunk:
                raise ValueError("truncated PONGFAT payload")
            if pf_sha_acc is not None:
                pf_sha_acc.update(chunk)
            if len(fat_sample) < (2 << 20):
                fat_sample.extend(chunk[: (2 << 20) - len(fat_sample)])
            crc_acc = zlib.crc32(chunk, crc_acc)
            rem -= len(chunk)
        if (crc_acc & 0xFFFFFFFF) != fat_crc:
            raise ValueError(f"PONGFAT CRC32 mismatch: {(crc_acc & 0xFFFFFFFF):#x} != {fat_crc:#x}")
        if pf_sha_acc is not None and pf_sha_acc.hexdigest() != pf_expected_sha:
            raise ValueError(f"PONGFAT SHA-256 mismatch: {pf_sha_acc.hexdigest()} != {pf_expected_sha}")
        if b'default = "' not in fat_sample or b"DarwinBoot24.efi" not in fat_sample:
            raise ValueError("PONGFAT FAT root missing unixnu.toml default entry or DarwinBoot24.efi")

        # Verify embedded stock Android ARM64 Image header
        if layout.get("android"):
            and_off_rel = _require_non_bool_int(layout.get("android_offset"), "layout.android_offset")
            and_off = PAGE_BYTES + and_off_rel
            if and_off < 0 or and_off + 64 > size:
                raise ValueError(f"Android ARM64 Image offset out of range: {and_off:#x}")
            f.seek(and_off)
            and_hdr = f.read(64)
            if len(and_hdr) != 64 or and_hdr[:2] != b"MZ" or and_hdr[56:60] != b"ARMd":
                raise ValueError(f"invalid Android ARM64 Image header at {and_off:#x}")

        # Verify UEFI FD size in manifest
        if uefi_fd_info.get("bytes") != UEFI_FD_BYTES:
            raise ValueError(f"unexpected UEFI FD size: {uefi_fd_info.get('bytes')}")

        # Verify AVB footer at end of partition
        f.seek(PARTITION_BYTES - 64)
        footer = f.read(64)
        if len(footer) != 64 or footer[:4] != b"AVBf":
            raise ValueError("missing AVBf footer at end of 192 MiB image")
        _, _, _, orig_sz, vbmeta_off, vbmeta_sz, _ = struct.unpack(">4sIIQQQ28s", footer)
        if orig_sz != layout.get("original_image_size") or vbmeta_off != layout.get("vbmeta_offset") or vbmeta_sz != 0x380:
            raise ValueError("AVBf footer offsets do not match manifest layout")

    backup_verified = False
    rollback_backups_report = None
    if backup_boot_gz is not None:
        _require_regular_file(backup_boot_gz, "backup_boot_gz")
        try:
            raw_sz, raw_sha = sha256_gzip(backup_boot_gz)
        except (EOFError, OSError, zlib.error) as exc:
            raise ValueError(f"corrupt or truncated backup {backup_boot_gz.name}: {exc}") from None
        if raw_sz != PARTITION_BYTES or raw_sha != stock_sha:
            raise ValueError(
                f"backup {backup_boot_gz.name} mismatch: bytes={raw_sz} sha={raw_sha} vs stock_boot={stock_sha}"
            )
        backup_verified = True

    if backup_boot_raw is not None:
        raw_rep = _load_m4_helpers().inspect_stock_backup_partition(
            backup_boot_raw,
            "boot_b",
            expected_raw_sha256=stock_sha,
        )
        if raw_rep["raw_bytes"] != PARTITION_BYTES:
            raise ValueError(
                f"backup {backup_boot_raw.name} size mismatch: bytes={raw_rep['raw_bytes']} != {PARTITION_BYTES}"
            )
        backup_verified = True

    if backup_dir is not None:
        rollback_backups_report = _load_m4_helpers().verify_rollback_backups(
            backup_dir=backup_dir,
            require_all=True,
            expected_stock_boot_b_sha=stock_sha,
        )
        backup_verified = True

    if require_backup and not backup_verified:
        raise ValueError(
            "stock rollback backup verification required: pass --backup-dir, --backup-boot-gz, or --backup-boot-raw"
        )

    result = {
        "image": str(img_path),
        "image_sha256": out_sha,
        "stock_boot_sha256": stock_sha,
        "stock_boot_path": stock_info["path"],
        "default_entry": layout.get("default_entry"),
        "layout": layout.get("kind"),
        "direct": layout.get("direct"),
        "kernel_field_mib": round(k_field_manifest / (1024 * 1024), 2),
        "backup_verified": backup_verified,
    }
    if rollback_backups_report is not None:
        result["rollback_backups"] = rollback_backups_report
    if gate_info is not None:
        result["delivery_gate"] = gate_info
    return result


def emit_scripts(out_dir: Path, manifest_path: Path, summary: dict) -> None:
    guards.validate_output_dir(out_dir)
    stock_sha = _require_sha256(summary.get("stock_boot_sha256"), "summary.stock_boot_sha256")
    out_dir.mkdir(parents=True, exist_ok=True)
    checker = Path(__file__).resolve()
    m3_ramtest = checker.parent / "m3-ramtest.sh"
    img = str(summary["image"])
    stock_boot = str(summary["stock_boot_path"])
    for label, pstr in (("image", img), ("stock_boot_path", stock_boot)):
        if "\n" in pstr or "\r" in pstr or "\x00" in pstr:
            raise ValueError(f"unsafe control character in {label}")

    q_checker = shlex.quote(str(checker))
    q_manifest = shlex.quote(str(manifest_path.resolve()))
    q_out_dir = shlex.quote(str(out_dir.resolve()))
    q_m3_ramtest = shlex.quote(str(m3_ramtest))
    q_img = shlex.quote(img)
    q_stock_boot = shlex.quote(stock_boot)

    ram_sh = out_dir / "run-m3-ram-test.sh"
    _atomic_write_executable(
        ram_sh,
        f"""#!/bin/bash
# Attended-only M3 standalone dual-boot RAM test (zero partition writes: fastboot boot only).
set -euo pipefail
if [ "${{ZIZHAN_USER_PRESENT:-}}" != "yes" ]; then
  echo "REFUSED: set ZIZHAN_USER_PRESENT=yes only when physically next to the Mix Fold 2."
  exit 2
fi
python3 {q_checker} --manifest {q_manifest}
OUT_BASE={q_out_dir}
OUT_RUN="${{1:-$OUT_BASE/ramtest-$(date +%Y%m%d-%H%M%S)}}"
exec bash {q_m3_ramtest} {q_img} "$OUT_RUN"
""",
    )

    rb_sh = out_dir / "rollback-boot-b.sh"
    _atomic_write_executable(
        rb_sh,
        f"""#!/bin/bash
# Attended emergency rollback: verify stock boot_b size & SHA256 ({stock_sha[:12]}), flash boot_b, keep slot b active.
set -euo pipefail
export PATH=/opt/homebrew/bin:$PATH
if [ "${{ZIZHAN_USER_PRESENT:-}}" != "yes" ]; then
  echo "REFUSED: set ZIZHAN_USER_PRESENT=yes only when physically next to the Mix Fold 2."
  exit 2
fi
STOCK={q_stock_boot}
[ -f "$STOCK" ] && [ ! -L "$STOCK" ] || {{ echo "missing or symlink stock boot_b: $STOCK"; exit 2; }}
SIZE=$(wc -c < "$STOCK" | tr -d '[:space:]')
[ "$SIZE" = "{PARTITION_BYTES}" ] || {{ echo "size mismatch: $SIZE != {PARTITION_BYTES}"; exit 2; }}
ACTUAL=$(shasum -a 256 "$STOCK" | awk '{{print $1}}')
[ "$ACTUAL" = "{stock_sha}" ] || {{ echo "SHA256 mismatch: $ACTUAL != {stock_sha}"; exit 2; }}
SLOT=$(fastboot getvar current-slot 2>&1 | awk '/current-slot:/ {{print $2}}')
echo "Verified stock boot_b ($ACTUAL), current-slot=$SLOT -> flashing boot_b and setting active slot b"
fastboot flash boot_b "$STOCK"
fastboot set_active b
fastboot reboot
""",
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, required=True, help="Path to manifest.json from build_m3_aprime.py")
    ap.add_argument("--backup-boot-gz", type=Path, default=None, help="Optional backup boot_b.img.gz to cross-verify")
    ap.add_argument("--backup-boot-raw", type=Path, default=None, help="Optional raw 192 MiB stock boot_b.stock.img to cross-verify")
    ap.add_argument("--backup-dir", type=Path, default=None, help="Optional backup dir with stock boot_a/boot_b/recovery_b trio")
    ap.add_argument("--require-backup", action="store_true", help="Refuse unless stock rollback backup verification passes")
    ap.add_argument("--delivery-gate-audit", type=Path, default=None, help="Optional zizhan-delivery-gate-audit-v1 JSON report")
    ap.add_argument("--carbon-signoff-note", default=None, help="Explicit Carbon frame-by-frame visual signoff file or ID")
    ap.add_argument("--require-delivery-unlock", action="store_true", help="Hard-block unless Carbon delivery gate is unlocked")
    ap.add_argument("--no-sha", action="store_true", help="Skip full 192 MiB SHA256 pass (header/CRC checks still run)")
    ap.add_argument("--emit-scripts", type=Path, default=None, help="Directory to write gated attended scripts")
    a = ap.parse_args()
    summary = verify_m3_package(
        a.manifest,
        a.backup_boot_gz,
        check_sha=not a.no_sha,
        backup_boot_raw=a.backup_boot_raw,
        backup_dir=a.backup_dir,
        require_backup=a.require_backup,
        delivery_gate_audit=a.delivery_gate_audit,
        carbon_signoff_note=a.carbon_signoff_note,
        require_delivery_unlock=a.require_delivery_unlock,
    )
    if a.emit_scripts:
        emit_scripts(a.emit_scripts, a.manifest, summary)
        summary["emitted_scripts"] = [str(a.emit_scripts / "run-m3-ram-test.sh"), str(a.emit_scripts / "rollback-boot-b.sh")]
    print("M3_STANDALONE_PREFLIGHT: PASS " + json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
