#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Zero-ABL, zero-cooldown M4 UFS ESP boot & safe Android return orchestrator.

Replaces the 42-minute ABL `fastboot boot` D+ cooldown loop with a pure UFS ESP
update + one-shot PMIC SDAM[0x54] (or recovery_b) warm-reboot chain:
  1. Hard unattended silence & boot-arg preflight (via `scripts/zizhan_boot_guards.py`):
     cpus=8, explicit zizhan_pulse_dry=1, explicit zizhan_haptics_dry=1,
     zizhan_debugd=1, strict base-10 pong_autoreset in [180, resolve_max_unattended_autoreset()],
     refuses any `*-attended` path and `zizhan_audio_attended=1` unless BOTH
     `--allow-attended` AND `ZIZHAN_USER_PRESENT=yes`. Violations exit rc=2.
  2. Stages & packs a 256 MiB 4K-aligned Stage-2 self-booting FAT32 `esp.img`
     via `zizhan-esp-stage.py` (`BOOTAA64.EFI`, `DarwinBoot24.efi`, candidate
     slot `pong-xnu`, optional `--known-good-image` fallback, `default = "pong-xnu"`,
     `timeout = 1`) and runs `verify-fat`.
  3. Incrementally syncs `esp.img` to `/data/hackios/esp.img` via
     `esp-sync.py --storage-backend pinned-raw`, strictly enforcing `pinned == True`,
     single contiguous extent, `local_sha256 == remote_sha256`, and physical offset
     match against `--expected-phys-offset` (drift immediately refuses reboot with rc=3).
  4. Pushes & runs `/data/local/tmp/reboot-to-ipados.sh --mode {sdam,recovery}`
     and waits for iPadOS `:8089` via `zctl.py wait-boot`, atomically writing
     `$ZIZHAN_SRC/logs/esp-boot-<8hex>.json` (`schema: "zizhan-esp-boot-v1"`).
  5. `return-android` performs zero-ABL warm return via `zctl.py reboot android`
     + `wait-android.py` (plus optional `:8090` LAN rescue reachability check).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Sequence
import urllib.error
import urllib.request
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

SCHEMA_VERSION = "zizhan-esp-boot-v1"
RC_OK = 0
RC_ERR = 1
RC_GUARD_REFUSED = 2
RC_OFFSET_DRIFT = 3

MIN_UNATTENDED_AUTORESET_S = 180
DEFAULT_FAT_SIZE_MIB = 256
MAX_DUAL_SLOT_ESP_BYTES = 240 * 1024 * 1024
DEFAULT_STAGE2_TIMEOUT_S = 1
DEFAULT_RETURN_ANDROID_TIMEOUT_S = 260.0
DEFAULT_CANDIDATE_SLOT_ID = "pong-xnu"
DEFAULT_REMOTE_ESP_PATH = "/data/hackios/esp.img"
DEFAULT_REMOTE_REBOOT_SCRIPT = "/data/local/tmp/reboot-to-ipados.sh"
DEFAULT_PINALLOC_BIN = "/data/local/tmp/pinalloc"
DEFAULT_USERDATA_DEV = "/dev/block/by-name/userdata"
LOCAL_REBOOT_SCRIPT = REPO_ROOT / "tools/zizhan/phone/reboot-to-ipados.sh"
ESP_SYNC_SCRIPT = Path(__file__).resolve().parent / "esp-sync.py"
LAN_RESCUE_SCRIPT = Path(__file__).resolve().parent / "lan-rescue.py"
ZCTL_SCRIPT = Path(__file__).resolve().parent / "zctl.py"
WAIT_ANDROID_SCRIPT = Path(__file__).resolve().parent / "wait-android.py"
MIB = 1 << 20

ESP_ONESHOT_OFFSET_BYTES = 4096
ESP_ONESHOT_SIZE_BYTES = 4096
ESP_ONESHOT_MAGIC = b"ZIZ1SHOT"
ESP_ONESHOT_VERSION = 1
ESP_ONESHOT_FLAG_AUTO_BOOT_STAGE2 = 1
ZERO_4K_SHA256 = hashlib.sha256(bytes(ESP_ONESHOT_SIZE_BYTES)).hexdigest()
TRIGGER_MODES = ("esp-oneshot", "sdam", "recovery")
DEFAULT_TRIGGER_MODE = "esp-oneshot"

ATTENDED_PATH_RE = re.compile(r"(?:^|[-_/.])attended(?:$|[-_/.])", re.IGNORECASE)
ADT_CHOSEN_KEY = b"zizhan-boot-args" + (b"\x00" * 16)
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_ESP_STAGE_MOD = None
_SLICE_SHELL_MOD = None
_ESP_SYNC_MOD = None


class GuardRefusedError(ValueError):
    """Raised when unattended silence or boot-arg hard gate rejects an input (exit rc=2)."""


class OffsetDriftError(RuntimeError):
    """Raised when userdata_phys_offset_bytes drifts from --expected-phys-offset (exit rc=3)."""


def _load_sibling_module(script_name: str, mod_key: str):
    path = Path(__file__).resolve().parent / script_name
    if mod_key in sys.modules:
        return sys.modules[mod_key]
    spec = importlib.util.spec_from_file_location(mod_key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sibling module: {path.name}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_key] = mod
    spec.loader.exec_module(mod)
    return mod


def _esp_stage():
    global _ESP_STAGE_MOD
    if _ESP_STAGE_MOD is None:
        _ESP_STAGE_MOD = _load_sibling_module("zizhan-esp-stage.py", "zizhan_esp_boot_stage")
    return _ESP_STAGE_MOD


def _slice_shell():
    global _SLICE_SHELL_MOD
    if _SLICE_SHELL_MOD is None:
        _SLICE_SHELL_MOD = _load_sibling_module("build-m4-slice-shell.py", "zizhan_esp_boot_slice_shell")
    return _SLICE_SHELL_MOD


def _esp_sync():
    global _ESP_SYNC_MOD
    if _ESP_SYNC_MOD is None:
        _ESP_SYNC_MOD = _load_sibling_module("esp-sync.py", "zizhan_esp_boot_sync")
    return _ESP_SYNC_MOD


def build_esp_oneshot_block(
    *,
    sequence: int = 1,
    flags: int = ESP_ONESHOT_FLAG_AUTO_BOOT_STAGE2,
) -> bytes:
    """Build a 4096-byte ZizhanEspOneshotBlock matching ZizhanSliceChain.c."""
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0 or sequence > 0xFFFFFFFFFFFFFFFF:
        raise ValueError(f"invalid oneshot sequence: {sequence!r}")
    if isinstance(flags, bool) or not isinstance(flags, int) or flags < 0 or flags > 0xFFFFFFFF:
        raise ValueError(f"invalid oneshot flags: {flags!r}")
    hdr24 = struct.pack("<8sIIQ", ESP_ONESHOT_MAGIC, ESP_ONESHOT_VERSION, flags, sequence)
    crc = zlib.crc32(hdr24) & 0xFFFFFFFF
    block = bytearray(ESP_ONESHOT_SIZE_BYTES)
    block[0:24] = hdr24
    struct.pack_into("<I", block, 24, crc)
    return bytes(block)


def parse_esp_oneshot_block(raw: bytes) -> dict[str, Any]:
    """Parse and validate a 4096-byte ZizhanEspOneshotBlock."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < ESP_ONESHOT_SIZE_BYTES:
        return {"valid": False, "all_zero": False, "reason": "short_buffer"}
    blk = bytes(raw[:ESP_ONESHOT_SIZE_BYTES])
    if blk == bytes(ESP_ONESHOT_SIZE_BYTES):
        return {"valid": False, "all_zero": True, "reason": "all_zero"}
    magic, version, flags, sequence, stored_crc = struct.unpack_from("<8sIIQI", blk, 0)
    if magic != ESP_ONESHOT_MAGIC:
        return {"valid": False, "all_zero": False, "reason": "bad_magic"}
    if version != ESP_ONESHOT_VERSION:
        return {"valid": False, "all_zero": False, "reason": f"bad_version:{version}"}
    computed_crc = zlib.crc32(blk[0:24]) & 0xFFFFFFFF
    if stored_crc != computed_crc:
        return {"valid": False, "all_zero": False, "reason": "bad_crc32"}
    auto_boot = bool(flags & ESP_ONESHOT_FLAG_AUTO_BOOT_STAGE2)
    return {
        "valid": auto_boot,
        "all_zero": False,
        "magic": magic.decode("ascii"),
        "version": version,
        "flags": flags,
        "auto_boot_stage2": auto_boot,
        "sequence": sequence,
        "crc32": f"0x{stored_crc:08x}",
        "reason": "ok" if auto_boot else "auto_boot_flag_unset",
    }


def inject_esp_oneshot_block(
    esp_img: Path,
    *,
    sequence: int | None = None,
    flags: int = ESP_ONESHOT_FLAG_AUTO_BOOT_STAGE2,
) -> dict[str, Any]:
    """Write a 4 KiB ZIZ1SHOT block into FAT32 esp.img reserved offset [4096, 8192) and read-back verify."""
    if esp_img.is_symlink() or not esp_img.is_file():
        raise ValueError(f"ESP image not found or symlink: {esp_img}")
    size = esp_img.stat().st_size
    if size < 16384 or (size % 4096) != 0:
        raise ValueError(f"ESP image size {size} too small or not 4096-aligned for oneshot injection")

    eff_seq = int(time.time()) if sequence is None else sequence
    block = build_esp_oneshot_block(sequence=eff_seq, flags=flags)

    with esp_img.open("r+b") as fh:
        fh.seek(0)
        bpb = fh.read(512)
        if len(bpb) != 512 or bpb[510:512] != b"\x55\xaa":
            raise ValueError("ESP image missing FAT32 0x55AA boot signature")
        bps = struct.unpack_from("<H", bpb, 11)[0]
        rsvd = struct.unpack_from("<H", bpb, 14)[0]
        fsinfo_sec = struct.unpack_from("<H", bpb, 48)[0]
        bk_boot_sec = struct.unpack_from("<H", bpb, 50)[0]
        if bps != 512:
            raise ValueError(f"ESP FAT32 bytes_per_sector={bps} != 512")
        if rsvd * bps < ESP_ONESHOT_OFFSET_BYTES + ESP_ONESHOT_SIZE_BYTES:
            raise ValueError(
                f"ESP FAT32 reserved region ({rsvd * bps} B) overlaps oneshot block [4096, 8192)"
            )
        oneshot_secs = range(ESP_ONESHOT_OFFSET_BYTES // bps, (ESP_ONESHOT_OFFSET_BYTES + ESP_ONESHOT_SIZE_BYTES) // bps)
        protected_secs = {0, fsinfo_sec, bk_boot_sec, bk_boot_sec + 1 if bk_boot_sec else 0}
        if any(sec in oneshot_secs for sec in protected_secs):
            raise ValueError(
                f"ESP FAT32 metadata sectors {sorted(protected_secs)} overlap oneshot sectors {list(oneshot_secs)}"
            )

        fh.seek(ESP_ONESHOT_OFFSET_BYTES)
        fh.write(block)
        fh.flush()
        os.fsync(fh.fileno())

        fh.seek(ESP_ONESHOT_OFFSET_BYTES)
        readback = fh.read(ESP_ONESHOT_SIZE_BYTES)

    if readback != block:
        raise RuntimeError("ESP oneshot local write read-back mismatch")
    parsed = parse_esp_oneshot_block(readback)
    if not parsed.get("valid"):
        raise RuntimeError(f"ESP oneshot read-back failed validation: {parsed!r}")
    return {
        "ok": True,
        "offset_bytes": ESP_ONESHOT_OFFSET_BYTES,
        "size_bytes": ESP_ONESHOT_SIZE_BYTES,
        "sequence": parsed["sequence"],
        "flags": parsed["flags"],
        "crc32": parsed["crc32"],
        "esp_sha256": sha256_file(esp_img),
    }


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_int_arg(raw: str) -> int:
    try:
        return int(raw, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {raw!r}") from exc


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            blk = fh.read(1 << 20)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def is_attended_authorized(allow_attended: bool, env: dict[str, str] | None = None) -> bool:
    environ = env if env is not None else os.environ
    return bool(allow_attended) and environ.get("ZIZHAN_USER_PRESENT") == "yes"


def _default_run_cmd(
    cmd: Sequence[str],
    *,
    timeout: float = 120.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )


def _iter_embedded_adt_chosen_bootargs(raw: bytes) -> list[str]:
    """Extract ASCII/UTF-8 `/chosen/zizhan-boot-args` property strings from an ADT binary."""
    found: list[str] = []
    pos = 0
    while True:
        idx = raw.find(ADT_CHOSEN_KEY, pos)
        if idx < 0:
            break
        pos = idx + 1
        len_off = idx + 32
        if len_off + 4 > len(raw):
            continue
        val_len = struct.unpack_from("<I", raw, len_off)[0] & 0x7FFFFFFF
        if val_len == 0 or val_len > guards.MAX_CHOSEN_BOOT_ARGS_BYTES + 1:
            continue
        if len_off + 4 + val_len > len(raw):
            continue
        blob = raw[len_off + 4 : len_off + 4 + val_len]
        body = blob[:-1] if blob.endswith(b"\x00") else blob
        if b"\x00" in body:
            continue
        text = body.decode("utf-8", errors="replace").strip()
        if text and text not in found:
            found.append(text)
    return found


def _discover_stage2_boot_efi(
    explicit: Path | None,
    *,
    stage_dir: Path | None = None,
    extracted_boot_efi: Path | None = None,
    src_root: Path | None = None,
) -> Path:
    if explicit is not None:
        if explicit.is_symlink() or not explicit.is_file():
            raise GuardRefusedError(f"stage2 BOOTAA64.EFI not found or symlink: {explicit}")
        return explicit
    if stage_dir is not None:
        cand = stage_dir / "EFI" / "BOOT" / "BOOTAA64.EFI"
        if cand.is_file() and not cand.is_symlink():
            return cand
    if extracted_boot_efi is not None and extracted_boot_efi.is_file() and not extracted_boot_efi.is_symlink():
        return extracted_boot_efi
    zsrc = src_root or Path(os.environ.get("ZIZHAN_SRC", str(DEFAULT_SRC)))
    for rel in (
        "uefi-zizhan/Build/zizhanPkg/RELEASE_CLANGPDB/AARCH64/UniXNU.efi",
        "work/m3-hardened-build-1201/uefi-zizhan/Build/zizhanPkg/RELEASE_CLANGPDB/AARCH64/UniXNU.efi",
    ):
        cand = zsrc / rel
        if cand.is_file() and not cand.is_symlink():
            return cand
    raise GuardRefusedError(
        "cannot locate Stage-2 BOOTAA64.EFI (UniXNU.efi); pass --stage2-boot-efi explicitly"
    )


def _extract_from_boot_image(image_path: Path, extract_dir: Path) -> dict[str, Path]:
    """Extract EFI/UniXNU payload files (+ optional BOOTAA64.EFI) from a PONGFAT1 Android boot image."""
    shell = _slice_shell()
    raw = image_path.read_bytes()
    parsed = shell._parse_android_boot_template(raw)
    fat_raw = shell._extract_pongfat_from_ramdisk(parsed["old_ramdisk"])
    if fat_raw is None:
        raise GuardRefusedError(f"input image lacks valid PONGFAT1 ramdisk: {image_path.name}")
    fat_files = shell.inspect_fat_image_bytes(fat_raw)
    out: dict[str, Path] = {}
    extract_dir.mkdir(parents=True, exist_ok=True)
    for rel, blob in fat_files.items():
        up = rel.upper()
        if up == "EFI/UNIXNU/KERNEL.MACHO":
            dst = extract_dir / "kernel.macho"
            dst.write_bytes(blob)
            out["kernel"] = dst
        elif up == "EFI/UNIXNU/KERNEL.MACHO.ADT":
            dst = extract_dir / "kernel.macho.adt"
            dst.write_bytes(blob)
            out["adt"] = dst
        elif up == "EFI/UNIXNU/DARWINBOOT24.EFI":
            dst = extract_dir / "DarwinBoot24.efi"
            dst.write_bytes(blob)
            out["darwinboot"] = dst
        elif up == "EFI/UNIXNU/UNIXNU.TOML":
            dst = extract_dir / "unixnu.toml"
            dst.write_bytes(blob)
            out["unixnu_toml"] = dst
        elif up == "EFI/BOOT/BOOTAA64.EFI":
            dst = extract_dir / "BOOTAA64.EFI"
            dst.write_bytes(blob)
            out["boot_efi"] = dst
    return out


def extract_candidate_payload(
    image_or_dir: Path,
    work_dir: Path,
    *,
    stage2_boot_efi: Path | None = None,
    src_root: Path | None = None,
    label: str = "candidate",
) -> dict[str, Any]:
    """Resolve kernel.macho, kernel.macho.adt, DarwinBoot24.efi, BOOTAA64.EFI, and boot-args."""
    if image_or_dir.is_symlink() or not image_or_dir.exists():
        raise GuardRefusedError(f"{label} input not found or symlink: {image_or_dir}")

    image_file: Path | None = None
    out_dir: Path | None = None
    stage_dir: Path | None = None

    if image_or_dir.is_file():
        image_file = image_or_dir
        out_dir = image_or_dir.parent
        if (out_dir / "stage" / "EFI" / "UniXNU").is_dir():
            stage_dir = out_dir / "stage"
    elif image_or_dir.is_dir():
        if (image_or_dir / "EFI" / "UniXNU").is_dir():
            stage_dir = image_or_dir
            out_dir = image_or_dir.parent
        elif (image_or_dir / "stage" / "EFI" / "UniXNU").is_dir():
            stage_dir = image_or_dir / "stage"
            out_dir = image_or_dir
        else:
            raise GuardRefusedError(
                f"{label} directory missing EFI/UniXNU or stage/EFI/UniXNU: {image_or_dir}"
            )
        cand_img = out_dir / "pong-xnu-initial.img"
        if cand_img.is_file() and not cand_img.is_symlink():
            image_file = cand_img
    else:
        raise GuardRefusedError(f"{label} input is neither regular file nor directory: {image_or_dir}")

    kernel_path: Path | None = None
    adt_path: Path | None = None
    darwinboot_path: Path | None = None
    toml_path: Path | None = None
    extracted_boot_efi: Path | None = None

    if stage_dir is not None:
        ux = stage_dir / "EFI" / "UniXNU"
        for key, fname in (
            ("kernel", "kernel.macho"),
            ("adt", "kernel.macho.adt"),
            ("darwinboot", "DarwinBoot24.efi"),
            ("unixnu_toml", "unixnu.toml"),
        ):
            p = ux / fname
            if p.is_file() and not p.is_symlink():
                if key == "kernel":
                    kernel_path = p
                elif key == "adt":
                    adt_path = p
                elif key == "darwinboot":
                    darwinboot_path = p
                elif key == "unixnu_toml":
                    toml_path = p

    if image_file is not None and (
        kernel_path is None or adt_path is None or darwinboot_path is None or toml_path is None
    ):
        extracted = _extract_from_boot_image(image_file, work_dir / f"extract-{label}")
        kernel_path = kernel_path or extracted.get("kernel")
        adt_path = adt_path or extracted.get("adt")
        darwinboot_path = darwinboot_path or extracted.get("darwinboot")
        toml_path = toml_path or extracted.get("unixnu_toml")
        extracted_boot_efi = extracted.get("boot_efi")

    if kernel_path is None:
        raise GuardRefusedError(f"{label} missing kernel.macho")
    if adt_path is None:
        raise GuardRefusedError(f"{label} missing kernel.macho.adt")
    if darwinboot_path is None:
        raise GuardRefusedError(f"{label} missing DarwinBoot24.efi")

    boot_efi_path = _discover_stage2_boot_efi(
        stage2_boot_efi,
        stage_dir=stage_dir,
        extracted_boot_efi=extracted_boot_efi,
        src_root=src_root,
    )

    # Extract cmdline boot-args from unixnu.toml (or fallback to image scan)
    stage = _esp_stage()
    cmdline_args = ""
    sources: list[str] = []
    if toml_path is not None and toml_path.is_file():
        toml_text = toml_path.read_text(encoding="utf-8", errors="replace")
        doc = stage.parse_unixnu_toml_entries(toml_text)
        xnu_entries = [
            e for e in (doc.get("entry") or [])
            if isinstance(e, dict) and e.get("type") == "xnu" and isinstance(e.get("args"), str)
        ]
        if not xnu_entries:
            raise GuardRefusedError(f"{label} unixnu.toml contains no xnu entry args")
        cmdline_args = xnu_entries[0]["args"].strip()
        sources.append("unixnu.toml")
    elif image_file is not None:
        found_args = guards.extract_boot_image_args(image_file)
        if found_args:
            cmdline_args = found_args[0].strip()
            sources.append("image-scan")

    if not cmdline_args:
        raise GuardRefusedError(f"{label} missing recognizable unixnu.toml boot args")

    # Collect /chosen/zizhan-boot-args from sibling .chosen-bootargs.txt and embedded ADT
    chosen_strings: list[str] = []
    if out_dir is not None:
        for cand_chosen in (
            out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt",
            out_dir / ".chosen-bootargs.txt",
            out_dir / "chosen-bootargs.txt",
        ):
            if cand_chosen.is_file() and not cand_chosen.is_symlink():
                raw_c = cand_chosen.read_bytes()
                try:
                    guards.validate_chosen_boot_args_bytes(raw_c)
                except ValueError as exc:
                    raise GuardRefusedError(f"{label} invalid {cand_chosen.name}: {exc}") from None
                text_c = raw_c.rstrip(b"\x00").decode("utf-8", errors="replace").strip()
                if text_c and text_c not in chosen_strings:
                    chosen_strings.append(text_c)
                    sources.append(cand_chosen.name)

    adt_raw = adt_path.read_bytes()
    for embedded_c in _iter_embedded_adt_chosen_bootargs(adt_raw):
        if embedded_c not in chosen_strings:
            chosen_strings.append(embedded_c)
            sources.append("adt:/chosen/zizhan-boot-args")

    chosen_tokens: list[str] = []
    for cs in chosen_strings:
        chosen_tokens.extend(tok for tok in cs.split() if tok)

    cmdline_tokens = [tok for tok in cmdline_args.split() if tok]
    combined_tokens = cmdline_tokens + chosen_tokens

    cand_sha = sha256_file(image_file) if image_file is not None else sha256_file(kernel_path)
    return {
        "label": label,
        "input_path": image_or_dir,
        "image_file": image_file,
        "candidate_image_sha256": cand_sha,
        "kernel_path": kernel_path,
        "adt_path": adt_path,
        "darwinboot_path": darwinboot_path,
        "boot_efi_path": boot_efi_path,
        "cmdline_args": cmdline_args,
        "cmdline_tokens": cmdline_tokens,
        "chosen_tokens": chosen_tokens,
        "combined_tokens": combined_tokens,
        "arg_sources": sources,
    }


def validate_candidate_gate(
    payload: dict[str, Any],
    *,
    allow_attended: bool = False,
    allow_outer_o2: bool = False,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Enforce unattended silence & boot-arg hard gate via `scripts/zizhan_boot_guards.py`."""
    attended_ok = is_attended_authorized(allow_attended, env=env)
    label = str(payload["label"])
    in_path = Path(payload["input_path"])

    # 1. Reject any *-attended path when unattended.
    if not attended_ok:
        path_str = str(in_path)
        if ATTENDED_PATH_RE.search(path_str) or "-attended" in path_str.lower():
            raise GuardRefusedError(
                f"refusing attended path {in_path.name!r} without --allow-attended AND ZIZHAN_USER_PRESENT=yes"
            )

    # 2. Validate DarwinBoot24 cmdline bounds & ASCII/TOML safety.
    cmdline_args = str(payload["cmdline_args"])
    try:
        bounds = guards.validate_boot_args_bounds(cmdline_args, [], max_cmdline=1020)
    except ValueError as exc:
        raise GuardRefusedError(f"{label} cmdline bounds violation: {exc}") from None

    # 3. Resolve max autoreset and validate unattended invariants via zizhan_boot_guards.
    try:
        max_autoreset = guards.resolve_max_unattended_autoreset(env=env)
    except ValueError as exc:
        raise GuardRefusedError(f"invalid ZIZHAN_MAX_UNATTENDED_AUTORESET: {exc}") from None

    combined_tokens: list[str] = list(payload["combined_tokens"])
    cmdline_tokens: list[str] = list(payload["cmdline_tokens"])
    if not combined_tokens:
        raise GuardRefusedError(f"{label} has empty boot-arg token list")

    # 4. Require cpus=8 (SM8475 4+3+1) on every candidate.
    try:
        cpus_vals = guards.lookup_all_uint_bootargs(combined_tokens, "cpus")
    except ValueError as exc:
        raise GuardRefusedError(f"{label} malformed cpus boot-arg: {exc}") from None
    if not cpus_vals:
        raise GuardRefusedError(f"{label} missing required cpus=8 boot-arg")
    for _tok, cval in cpus_vals:
        try:
            guards.validate_adt_cpu_count(cval, allow_non8=False)
        except ValueError as exc:
            raise GuardRefusedError(f"{label} {exc}") from None

    autoreset_val: int | None = None
    if not attended_ok:
        try:
            autoreset_val = guards.validate_unattended_args(
                combined_tokens,
                attended=False,
                min_autoreset=MIN_UNATTENDED_AUTORESET_S,
                max_autoreset=max_autoreset,
            )
        except ValueError as exc:
            raise GuardRefusedError(f"{label} unattended guard refused: {exc}") from None

        # Explicit silent + debugd flags must ALL be present and equal to 1.
        for req_key in ("zizhan_pulse_dry", "zizhan_haptics_dry", "zizhan_debugd"):
            try:
                vals = guards.lookup_all_uint_bootargs(combined_tokens, req_key)
            except ValueError as exc:
                raise GuardRefusedError(f"{label} malformed {req_key} boot-arg: {exc}") from None
            if not vals or any(v != 1 for _tok, v in vals):
                raise GuardRefusedError(
                    f"{label} unattended mode requires explicit {req_key}=1 (got {vals!r})"
                )

        # Also validate pong_autoreset explicitly in [180, max_autoreset] via strict decimal parser.
        try:
            ar_strict = guards.parse_strict_darwinboot_autoreset(combined_tokens)
        except ValueError as exc:
            raise GuardRefusedError(f"{label} invalid pong_autoreset: {exc}") from None
        if ar_strict is None or not (MIN_UNATTENDED_AUTORESET_S <= ar_strict <= max_autoreset):
            raise GuardRefusedError(
                f"{label} requires strict decimal pong_autoreset in "
                f"[{MIN_UNATTENDED_AUTORESET_S}, {max_autoreset}], got {ar_strict!r}"
            )
        autoreset_val = ar_strict

        # Reject any stray token containing "attended"
        for tok in combined_tokens:
            if "attended" in tok.lower():
                raise GuardRefusedError(f"{label} contains forbidden attended boot-arg token: {tok!r}")

    # Build staged unixnu.toml args: if unattended and explicit dry flags were verified in /chosen,
    # mirror them onto unixnu.toml cmdline (when within 1020 B) so Stage-2 verify-fat passes strictly.
    staged_args = cmdline_args
    if not attended_ok:
        additions: list[str] = []
        for dry_key in ("zizhan_pulse_dry", "zizhan_haptics_dry"):
            if not guards.lookup_all_uint_bootargs(cmdline_tokens, dry_key):
                additions.append(f"{dry_key}=1")
        if additions:
            cand_staged = staged_args + " " + " ".join(additions)
            if len(cand_staged.encode("utf-8")) <= 1020:
                staged_args = cand_staged
            else:
                raise GuardRefusedError(
                    f"{label} cmdline too long ({len(cand_staged.encode('utf-8'))} B > 1020 B) "
                    "to carry explicit zizhan_pulse_dry=1 zizhan_haptics_dry=1 in Stage-2 unixnu.toml"
                )

    # Detect optional zizhan_outer_native mode (O-2 = 2 is always allowed for silent O-2 waves).
    outer_native_mode = 0
    for tok in combined_tokens:
        if tok.startswith("zizhan_outer_native="):
            try:
                outer_native_mode = int(tok.split("=", 1)[1], 0)
            except ValueError:
                raise GuardRefusedError(f"{label} malformed zizhan_outer_native boot-arg: {tok!r}") from None

    return {
        "ok": True,
        "label": label,
        "attended_authorized": attended_ok,
        "allow_outer_o2": bool(allow_outer_o2),
        "outer_native_mode": outer_native_mode,
        "cpus": 8,
        "pong_autoreset_s": autoreset_val,
        "max_unattended_autoreset_s": max_autoreset,
        "cmdline_bytes": bounds["cmdline_bytes"],
        "staged_args": staged_args,
        "staged_cmdline_bytes": len(staged_args.encode("utf-8")),
        "arg_sources": payload["arg_sources"],
    }


def stage_and_pack_esp(
    candidate: dict[str, Any],
    cand_gate: dict[str, Any],
    out_esp_img: Path,
    stage_dir: Path,
    *,
    known_good: dict[str, Any] | None = None,
    kg_gate: dict[str, Any] | None = None,
    fat_size_mib: int = DEFAULT_FAT_SIZE_MIB,
    timeout_s: int = DEFAULT_STAGE2_TIMEOUT_S,
    allow_small_adt: bool = False,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Stage Stage-2 self-booting ESP via zizhan-esp-stage.py, pack 256 MiB FAT32, and verify-fat."""
    stage = _esp_stage()
    attended_ok = bool(cand_gate["attended_authorized"])

    kwargs: dict[str, Any] = {
        "output_dir": stage_dir,
        "kernel_path": candidate["kernel_path"],
        "adt_path": candidate["adt_path"],
        "boot_args": cand_gate["staged_args"],
        "title": "iPadOS 18 (zizhan ESP candidate)",
        "attended": attended_ok,
        "allow_small_adt": allow_small_adt,
        "stage2_boot_efi": candidate["boot_efi_path"],
        "stage2_driver_efi": candidate["darwinboot_path"],
        "max_esp_bytes": MAX_DUAL_SLOT_ESP_BYTES,
        "strict_macho": True,
        "timeout_s": timeout_s,
        "entry_id": DEFAULT_CANDIDATE_SLOT_ID,
        "default_entry": DEFAULT_CANDIDATE_SLOT_ID,
        "require_explicit_dry_flags": not attended_ok,
        "env": env,
    }
    if known_good is not None and kg_gate is not None:
        kwargs["known_good_kernel"] = known_good["kernel_path"]
        kwargs["known_good_adt"] = known_good["adt_path"]
        kwargs["known_good_args"] = kg_gate["staged_args"]
        kwargs["known_good_title"] = "iPadOS 18 (zizhan ESP known-good)"

    manifest = stage.stage_esp_tree(**kwargs)
    pack_res = stage.pack_fat32_esp_image(
        stage_dir,
        out_esp_img,
        fat_size_mib=fat_size_mib,
        strict_macho=True,
        verify_after_pack=True,
    )
    vfat = stage.verify_fat32_esp_image(
        out_esp_img,
        strict_macho=True,
        check_unattended=not attended_ok,
        require_explicit_dry_flags=not attended_ok,
        allow_attended=attended_ok,
        env=env,
    )
    return {
        "ok": True,
        "esp_img": out_esp_img,
        "esp_size_bytes": vfat["size_bytes"],
        "esp_sha256": vfat["sha256"],
        "dual_slot": vfat["dual_slot"],
        "verified_files": vfat["verified_files"],
        "default_entry": manifest["default_entry"],
        "timeout_s": manifest["timeout_s"],
        "pack": pack_res,
    }


def validate_sync_result(
    sync_doc: dict[str, Any],
    *,
    expected_esp_sha256: str,
    expected_esp_size_bytes: int,
    expected_phys_offset: int | None = None,
) -> tuple[int, int]:
    """Verify pinned-raw sync invariants and detect physical offset drift (rc=3)."""
    if not isinstance(sync_doc, dict) or sync_doc.get("ok") is not True:
        raise RuntimeError(f"esp-sync reported failure: {sync_doc!r}")
    if sync_doc.get("storage_backend") != "pinned-raw":
        raise RuntimeError(f"unexpected storage_backend: {sync_doc.get('storage_backend')!r}")
    if sync_doc.get("pinned") is not True:
        raise RuntimeError(f"esp-sync did not confirm pinned=True: {sync_doc!r}")

    local_sha = str(sync_doc.get("local_sha256") or "").lower()
    remote_sha = str(sync_doc.get("remote_sha256") or "").lower()
    if not SHA256_HEX_RE.fullmatch(local_sha) or local_sha != expected_esp_sha256.lower():
        raise RuntimeError(f"local_sha256 mismatch: sync={local_sha} != staged={expected_esp_sha256}")
    if remote_sha != local_sha:
        raise RuntimeError(f"remote_sha256 mismatch: remote={remote_sha} != local={local_sha}")

    phys_off = sync_doc.get("userdata_phys_offset_bytes")
    phys_len = sync_doc.get("userdata_length_bytes")
    if isinstance(phys_off, bool) or not isinstance(phys_off, int) or phys_off < MIB or (phys_off % 4096) != 0:
        raise RuntimeError(f"invalid userdata_phys_offset_bytes: {phys_off!r}")
    if isinstance(phys_len, bool) or not isinstance(phys_len, int) or phys_len != expected_esp_size_bytes:
        raise RuntimeError(
            f"userdata_length_bytes {phys_len!r} != expected ESP size {expected_esp_size_bytes}"
        )

    pin_after = sync_doc.get("pinalloc_after")
    if isinstance(pin_after, dict):
        extents = pin_after.get("extents")
        if not isinstance(extents, list) or len(extents) != 1:
            raise RuntimeError(
                f"expected single contiguous extent in pinalloc_after, got {extents!r}"
            )
        ext0 = extents[0]
        if ext0.get("physical") != phys_off or ext0.get("length") != phys_len:
            raise RuntimeError(f"pinalloc_after extent mismatch: {ext0!r} vs ({phys_off}, {phys_len})")

    if expected_phys_offset is not None and phys_off != expected_phys_offset:
        raise OffsetDriftError(
            f"PHYSICAL OFFSET DRIFT DETECTED: remote userdata_phys_offset_bytes={phys_off} "
            f"(0x{phys_off:x}) != --expected-phys-offset={expected_phys_offset} "
            f"(0x{expected_phys_offset:x}). Refusing reboot! Repack Stage-1 [[block_slice]] "
            f"with --slice-offset {phys_off} --slice-length {phys_len} before booting."
        )
    return phys_off, phys_len


def _parse_json_stdout(raw: str, label: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        raise RuntimeError(f"{label} produced empty stdout")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        # Try last JSON object block if log lines preceded JSON
        idx = text.find("{")
        if idx < 0:
            raise RuntimeError(f"{label} stdout is not valid JSON: {text[:240]!r}") from None
        doc = json.loads(text[idx:])
    if not isinstance(doc, dict):
        raise RuntimeError(f"{label} JSON root must be object, got {type(doc).__name__}")
    return doc


def _adb_base_cmd(adb_bin: str, serial: str | None) -> list[str]:
    cmd = [adb_bin]
    if serial:
        cmd.extend(["-s", serial])
    return cmd


def trigger_phone_reboot(
    *,
    trigger_mode: str,
    adb_bin: str = "adb",
    serial: str | None = None,
    use_su: bool = True,
    force_sdam: bool = False,
    local_script: Path = LOCAL_REBOOT_SCRIPT,
    remote_script: str = DEFAULT_REMOTE_REBOOT_SCRIPT,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Push and execute `/data/local/tmp/reboot-to-ipados.sh --mode {sdam,recovery}`."""
    if trigger_mode not in ("sdam", "recovery"):
        raise ValueError(f"unsupported trigger_mode {trigger_mode!r}")
    if local_script.is_symlink() or not local_script.is_file():
        raise RuntimeError(f"missing phone trigger script: {local_script}")

    base = _adb_base_cmd(adb_bin, serial)
    push_res = run_cmd([*base, "push", str(local_script), remote_script], timeout=timeout_s)
    if push_res.returncode != 0:
        raise RuntimeError(
            f"adb push reboot-to-ipados.sh failed (rc={push_res.returncode}): "
            f"{(push_res.stderr or push_res.stdout or '').strip()}"
        )

    chmod_res = run_cmd([*base, "shell", f"chmod 0755 {remote_script}"], timeout=min(15.0, timeout_s))
    if chmod_res.returncode != 0:
        raise RuntimeError(
            f"chmod {remote_script} failed (rc={chmod_res.returncode}): "
            f"{(chmod_res.stderr or chmod_res.stdout or '').strip()}"
        )

    flags = f"--mode {trigger_mode}"
    if trigger_mode == "sdam" and force_sdam:
        flags += " --force-sdam"
    inner = f"sh {remote_script} {flags}"
    shell_arg = f'su -c "{inner}"' if use_su else inner
    trig_res = run_cmd([*base, "shell", shell_arg], timeout=timeout_s)
    combined = ((trig_res.stdout or "") + "\n" + (trig_res.stderr or "")).strip()

    # Known non-zero script validation error codes (2..7) must always fail hard.
    if trig_res.returncode in (2, 3, 4, 5, 6, 7):
        raise RuntimeError(
            f"reboot-to-ipados.sh refused trigger (rc={trig_res.returncode}): {combined}"
        )

    verified_marker = (
        ("SDAM_TRIGGER: VERIFIED" in combined)
        if trigger_mode == "sdam"
        else ("RECOVERY_TRIGGER:" in combined)
    )
    # Note: `exec reboot` frequently severs the ADB transport (rc=255/137/1) right after printing the marker.
    if trig_res.returncode != 0 and not verified_marker:
        raise RuntimeError(
            f"reboot-to-ipados.sh failed without verified trigger marker (rc={trig_res.returncode}): {combined}"
        )
    return {
        "ok": True,
        "trigger_mode": trigger_mode,
        "rc": trig_res.returncode,
        "verified_marker": verified_marker,
        "output": combined[:512],
    }


def trigger_plain_warm_reboot(
    *,
    reboot_via: str = "lan-rescue",
    lan_host: str | None = None,
    lan_port: int = 8090,
    adb_bin: str = "adb",
    serial: str | None = None,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    timeout_s: float = 30.0,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Trigger a plain Android warm reboot (zero spmi_sdam1/nvmem dependency)."""
    if reboot_via not in ("lan-rescue", "adb", "auto"):
        raise ValueError(f"unsupported reboot_via {reboot_via!r}")

    lan_err: str | None = None
    if reboot_via in ("lan-rescue", "auto"):
        lan_cmd = [sys.executable, str(LAN_RESCUE_SCRIPT)]
        if lan_host:
            lan_cmd.extend(["--host", lan_host])
        if lan_port != 8090:
            lan_cmd.extend(["--port", str(lan_port)])
        lan_cmd.append("reboot")
        res = run_cmd(lan_cmd, timeout=timeout_s, env=env)
        combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        if res.returncode == 0:
            return {
                "ok": True,
                "trigger_mode": "esp-oneshot",
                "method": "lan-rescue",
                "nvmem_touched": False,
                "rc": res.returncode,
                "output": combined[:512],
            }
        lan_err = f"lan-rescue.py reboot failed (rc={res.returncode}): {combined}"
        if reboot_via == "lan-rescue":
            raise RuntimeError(lan_err)

    # Explicit adb or auto fallback: plain `adb shell svc power reboot`
    base = _adb_base_cmd(adb_bin, serial)
    adb_cmd = [*base, "shell", "svc power reboot"]
    adb_res = run_cmd(adb_cmd, timeout=timeout_s, env=env)
    combined = ((adb_res.stdout or "") + "\n" + (adb_res.stderr or "")).strip()
    low = combined.lower()
    # Rebooting severs ADB transport (rc=255/137/1) after svc power reboot starts.
    if adb_res.returncode not in (0, 1, 137, 255) or any(
        err_tok in low for err_tok in ("no devices", "device offline", "not found", "permission denied", "error:")
    ):
        prefix = f"{lan_err}; fallback " if lan_err else ""
        raise RuntimeError(
            f"{prefix}adb shell svc power reboot failed (rc={adb_res.returncode}): {combined}"
        )
    return {
        "ok": True,
        "trigger_mode": "esp-oneshot",
        "method": "adb-svc-power-reboot",
        "nvmem_touched": False,
        "rc": adb_res.returncode,
        "output": combined[:512],
    }


def probe_android_lan_8090(host: str, port: int = 8090, timeout: float = 3.0) -> dict[str, Any]:
    """Bounded read-only HTTP GET probe of Android LAN rescue `:8090/status`."""
    url = f"http://{host}:{port}/status"
    req = urllib.request.Request(url, headers={"Connection": "close"}, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw) if raw.strip().startswith("{") else {"raw": raw[:200]}
            return {"reachable": True, "status": int(resp.status), "body": body}
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except OSError:
            pass
        return {"reachable": True, "status": int(exc.code), "error": f"http_{exc.code}"}
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return {"reachable": False, "status": 0, "error": str(exc)}


def _default_evidence_path(src_root: Path, run_id: str) -> Path:
    return src_root / "logs" / f"esp-boot-{run_id}.json"


def run_preflight(
    args: argparse.Namespace,
    *,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    src_root = Path(args.zizhan_src) if getattr(args, "zizhan_src", None) else DEFAULT_SRC
    with tempfile.TemporaryDirectory(prefix="zizhan-esp-preflight-") as td:
        tmp_dir = Path(td)
        cand = extract_candidate_payload(
            args.image,
            tmp_dir,
            stage2_boot_efi=args.stage2_boot_efi,
            src_root=src_root,
            label="candidate",
        )
        cand_gate = validate_candidate_gate(
            cand,
            allow_attended=args.allow_attended,
            allow_outer_o2=bool(getattr(args, "allow_outer_o2", False)),
            env=env,
        )
        kg_gate = None
        if args.known_good_image is not None:
            kg = extract_candidate_payload(
                args.known_good_image,
                tmp_dir,
                stage2_boot_efi=args.stage2_boot_efi,
                src_root=src_root,
                label="known-good",
            )
            kg_gate = validate_candidate_gate(
                kg,
                allow_attended=args.allow_attended,
                allow_outer_o2=bool(getattr(args, "allow_outer_o2", False)),
                env=env,
            )
    summary: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "action": "preflight",
        "status": "PASS",
        "zero_abl_fastboot": True,
        "candidate_image_sha256": cand["candidate_image_sha256"],
        "candidate_gate": cand_gate,
    }
    if kg_gate is not None:
        summary["known_good_gate"] = kg_gate
    return RC_OK, summary


def _resolve_evidence_path(args: argparse.Namespace, src_root: Path, run_id: str, default_name: str) -> Path:
    explicit = getattr(args, "evidence_out", None)
    if explicit is not None:
        return Path(explicit)
    out_dir = getattr(args, "out", None)
    if out_dir is not None:
        return Path(out_dir) / default_name
    return _default_evidence_path(src_root, run_id)


def run_boot(
    args: argparse.Namespace,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    clock: Callable[[], float] = time.monotonic,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], Path]:
    src_root = Path(args.zizhan_src) if getattr(args, "zizhan_src", None) else DEFAULT_SRC
    run_id = secrets.token_hex(4)
    evidence_path = _resolve_evidence_path(args, src_root, run_id, "esp-boot.json")
    started_at = _now_utc_iso()
    attended_ok = is_attended_authorized(args.allow_attended, env=env)

    evidence: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "action": "boot",
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": None,
        "status": "RUNNING",
        "dry_run": bool(args.dry_run),
        "attended_authorized": attended_ok,
        "zero_abl_fastboot": True,
        "candidate_image_sha256": None,
        "esp_sha256": None,
        "userdata_phys_offset_bytes": None,
        "userdata_length_bytes": None,
        "expected_phys_offset_bytes": args.expected_phys_offset,
        "trigger_mode": args.trigger_mode,
        "dt_sync_s": None,
        "dt_to_debugd_s": None,
    }

    try:
        with tempfile.TemporaryDirectory(prefix="zizhan-esp-boot-") as td:
            tmp_dir = Path(td)
            cand = extract_candidate_payload(
                args.image,
                tmp_dir,
                stage2_boot_efi=args.stage2_boot_efi,
                src_root=src_root,
                label="candidate",
            )
            evidence["candidate_image_sha256"] = cand["candidate_image_sha256"]
            cand_gate = validate_candidate_gate(
                cand,
                allow_attended=args.allow_attended,
                allow_outer_o2=bool(getattr(args, "allow_outer_o2", False)),
                env=env,
            )
            evidence["candidate_gate"] = {
                "cpus": cand_gate["cpus"],
                "pong_autoreset_s": cand_gate["pong_autoreset_s"],
                "staged_cmdline_bytes": cand_gate["staged_cmdline_bytes"],
                "arg_sources": cand_gate["arg_sources"],
                "allow_outer_o2": cand_gate["allow_outer_o2"],
                "outer_native_mode": cand_gate["outer_native_mode"],
            }

            kg = None
            kg_gate = None
            if args.known_good_image is not None:
                kg = extract_candidate_payload(
                    args.known_good_image,
                    tmp_dir,
                    stage2_boot_efi=args.stage2_boot_efi,
                    src_root=src_root,
                    label="known-good",
                )
                kg_gate = validate_candidate_gate(
                    kg,
                    allow_attended=args.allow_attended,
                    allow_outer_o2=bool(getattr(args, "allow_outer_o2", False)),
                    env=env,
                )

            esp_img_path = args.save_esp_img or (tmp_dir / "esp.img")
            stage_out_dir = tmp_dir / "stage-esp"
            esp_info = stage_and_pack_esp(
                cand,
                cand_gate,
                esp_img_path,
                stage_out_dir,
                known_good=kg,
                kg_gate=kg_gate,
                fat_size_mib=args.fat_size_mib,
                timeout_s=args.timeout_s,
                allow_small_adt=bool(getattr(args, "allow_small_adt", False)),
                env=env,
            )
            if args.trigger_mode == "esp-oneshot":
                oneshot_info = inject_esp_oneshot_block(
                    esp_img_path,
                    sequence=getattr(args, "oneshot_sequence", None),
                )
                # Re-run full FAT32 verify-fat AFTER injecting offset +4096 ZIZ1SHOT block!
                vfat_after = _esp_stage().verify_fat32_esp_image(
                    esp_img_path,
                    strict_macho=True,
                    check_unattended=not attended_ok,
                    require_explicit_dry_flags=not attended_ok,
                    allow_attended=attended_ok,
                    env=env,
                )
                if vfat_after["sha256"] != oneshot_info["esp_sha256"]:
                    raise RuntimeError("ESP SHA-256 changed unexpectedly during post-oneshot verify-fat")
                esp_info["esp_sha256"] = vfat_after["sha256"]
                evidence["esp_oneshot"] = {
                    "offset_bytes": oneshot_info["offset_bytes"],
                    "size_bytes": oneshot_info["size_bytes"],
                    "sequence": oneshot_info["sequence"],
                    "flags": oneshot_info["flags"],
                    "crc32": oneshot_info["crc32"],
                    "verify_fat_after_inject": True,
                }
            evidence["esp_sha256"] = esp_info["esp_sha256"]
            evidence["esp_size_bytes"] = esp_info["esp_size_bytes"]
            evidence["dual_slot"] = esp_info["dual_slot"]
            evidence["default_entry"] = esp_info["default_entry"]

            if args.dry_run:
                # Zero device contact: run esp-sync.py strictly in offline dry-run mode.
                sync_cmd = [
                    sys.executable,
                    str(ESP_SYNC_SCRIPT),
                    "--img", str(esp_img_path),
                    "--mode", "dry-run",
                    "--storage-backend", "pinned-raw",
                    "--remote-path", args.remote_esp_path,
                ]
                if attended_ok:
                    sync_cmd.append("--allow-attended")
                t_sync0 = clock()
                sync_res = run_cmd(sync_cmd, timeout=args.sync_timeout_s, env=env)
                evidence["dt_sync_s"] = round(clock() - t_sync0, 3)
                if sync_res.returncode != 0:
                    raise RuntimeError(
                        f"esp-sync dry-run failed (rc={sync_res.returncode}): "
                        f"{(sync_res.stderr or sync_res.stdout or '').strip()}"
                    )
                sync_doc = _parse_json_stdout(sync_res.stdout, "esp-sync dry-run")
                if sync_doc.get("ok") is not True or sync_doc.get("writes_performed") is not False:
                    raise RuntimeError(f"unexpected esp-sync dry-run response: {sync_doc!r}")
                evidence["userdata_length_bytes"] = esp_info["esp_size_bytes"]
                evidence["status"] = "DRY_RUN_OK"
                evidence["finished_at"] = _now_utc_iso()
                atomic_write_json(evidence_path, evidence)
                return RC_OK, evidence, evidence_path

            # Live pinned-raw incremental sync
            sync_cmd = [
                sys.executable,
                str(ESP_SYNC_SCRIPT),
                "--img", str(esp_img_path),
                "--mode", "sync",
                "--storage-backend", "pinned-raw",
                "--remote-path", args.remote_esp_path,
                "--adb-bin", args.adb_bin,
            ]
            if args.serial:
                sync_cmd.extend(["-s", args.serial])
            if args.no_su:
                sync_cmd.append("--no-su")
            if args.recreate_unpinned:
                sync_cmd.append("--recreate-unpinned")
            if attended_ok:
                sync_cmd.append("--allow-attended")

            t_sync0 = clock()
            sync_res = run_cmd(sync_cmd, timeout=args.sync_timeout_s, env=env)
            evidence["dt_sync_s"] = round(clock() - t_sync0, 3)
            if sync_res.returncode != 0:
                raise RuntimeError(
                    f"esp-sync pinned-raw failed (rc={sync_res.returncode}): "
                    f"{(sync_res.stderr or sync_res.stdout or '').strip()}"
                )
            sync_doc = _parse_json_stdout(sync_res.stdout, "esp-sync pinned-raw")
            phys_off, phys_len = validate_sync_result(
                sync_doc,
                expected_esp_sha256=esp_info["esp_sha256"],
                expected_esp_size_bytes=esp_info["esp_size_bytes"],
                expected_phys_offset=args.expected_phys_offset,
            )
            evidence["userdata_phys_offset_bytes"] = phys_off
            evidence["userdata_length_bytes"] = phys_len
            evidence["changed_chunk_count"] = sync_doc.get("changed_chunk_count")
            evidence["transferred_bytes"] = sync_doc.get("transferred_bytes")

            # Trigger warm reboot
            t_boot0 = clock()
            if args.trigger_mode == "esp-oneshot":
                trig = trigger_plain_warm_reboot(
                    reboot_via=getattr(args, "reboot_via", "lan-rescue"),
                    lan_host=getattr(args, "lan_host", None),
                    lan_port=getattr(args, "lan_rescue_port", 8090),
                    adb_bin=args.adb_bin,
                    serial=args.serial,
                    run_cmd=run_cmd,
                    timeout_s=args.trigger_timeout_s,
                    env=env,
                )
            else:
                trig = trigger_phone_reboot(
                    trigger_mode=args.trigger_mode,
                    adb_bin=args.adb_bin,
                    serial=args.serial,
                    use_su=not args.no_su,
                    force_sdam=args.force_sdam,
                    run_cmd=run_cmd,
                    timeout_s=args.trigger_timeout_s,
                )
            evidence["trigger"] = trig

            # Wait for iPadOS :8089 via zctl.py wait-boot
            wb_cmd = [
                sys.executable,
                str(ZCTL_SCRIPT),
            ]
            if args.debugd_host:
                wb_cmd.extend(["--host", args.debugd_host])
            wb_cmd.extend([
                "wait-boot",
                "--wait-timeout", str(args.wait_boot_timeout_s),
                "--json",
            ])
            wb_res = run_cmd(wb_cmd, timeout=args.wait_boot_timeout_s + 30.0, env=env)
            evidence["dt_to_debugd_s"] = round(clock() - t_boot0, 3)
            if wb_res.returncode != 0:
                raise RuntimeError(
                    f"zctl.py wait-boot failed (rc={wb_res.returncode}): "
                    f"{(wb_res.stderr or wb_res.stdout or '').strip()}"
                )
            wb_doc = _parse_json_stdout(wb_res.stdout, "zctl wait-boot")
            if wb_doc.get("ok") is not True:
                raise RuntimeError(f"zctl.py wait-boot returned ok=False: {wb_doc!r}")
            evidence["debugd_host"] = wb_doc.get("host")
            evidence["debugd_port"] = wb_doc.get("port", 8089)
            evidence["status"] = "PASS"
            evidence["finished_at"] = _now_utc_iso()
            atomic_write_json(evidence_path, evidence)
            return RC_OK, evidence, evidence_path

    except GuardRefusedError as exc:
        evidence["status"] = "REFUSED_GUARD"
        evidence["reason"] = str(exc)
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_GUARD_REFUSED, evidence, evidence_path
    except OffsetDriftError as exc:
        evidence["status"] = "REFUSED_OFFSET_DRIFT"
        evidence["reason"] = str(exc)
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_OFFSET_DRIFT, evidence, evidence_path
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        evidence["status"] = "FAIL"
        evidence["reason"] = str(exc)
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_ERR, evidence, evidence_path


def run_return_android(
    args: argparse.Namespace,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    probe_lan: Callable[..., dict[str, Any]] = probe_android_lan_8090,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], Path]:
    src_root = Path(args.zizhan_src) if getattr(args, "zizhan_src", None) else DEFAULT_SRC
    run_id = secrets.token_hex(4)
    evidence_path = _resolve_evidence_path(args, src_root, run_id, "esp-return.json")
    started_at = _now_utc_iso()

    evidence: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "action": "return-android",
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": None,
        "status": "RUNNING",
        "dry_run": bool(args.dry_run),
        "zero_abl_fastboot": True,
        "zero_abl_return": True,
        "dt_return_android_s": None,
        "android_lan_8090": None,
    }

    if args.dry_run:
        evidence["status"] = "DRY_RUN_OK"
        evidence["dt_return_android_s"] = 0.0
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_OK, evidence, evidence_path

    t0 = clock()
    try:
        rb_cmd = [sys.executable, str(ZCTL_SCRIPT)]
        if args.debugd_host:
            rb_cmd.extend(["--host", args.debugd_host])
        rb_cmd.extend(["reboot", "android"])
        rb_res = run_cmd(rb_cmd, timeout=args.reboot_timeout_s, env=env)
        if rb_res.returncode != 0:
            raise RuntimeError(
                f"zctl.py reboot android failed (rc={rb_res.returncode}): "
                f"{(rb_res.stderr or rb_res.stdout or '').strip()}"
            )
        evidence["reboot_out"] = (rb_res.stdout or "").strip()[:240]

        wa_cmd = [
            sys.executable,
            str(WAIT_ANDROID_SCRIPT),
            "--adb", args.adb_bin,
            "--timeout", str(args.wait_android_timeout_s),
            "--menu-grace-s", str(args.menu_grace_s),
        ]
        if args.max_uptime is not None:
            wa_cmd.extend(["--max-uptime", str(args.max_uptime)])
        wa_res = run_cmd(
            wa_cmd,
            timeout=args.wait_android_timeout_s + args.menu_grace_s + 45.0,
            env=env,
        )
        if wa_res.returncode != 0:
            raise RuntimeError(
                f"wait-android.py failed (rc={wa_res.returncode}): "
                f"{(wa_res.stderr or wa_res.stdout or '').strip()}"
            )
        evidence["wait_android_out"] = (wa_res.stdout or "").strip()[:240]

        if args.probe_host:
            lan_deadline = clock() + args.lan_wait_timeout_s
            last_probe: dict[str, Any] = {"reachable": False, "status": 0}
            while True:
                last_probe = probe_lan(args.probe_host, port=args.lan_rescue_port, timeout=3.0)
                if last_probe.get("reachable") and last_probe.get("status") in (200, 401):
                    break
                if clock() >= lan_deadline:
                    break
                sleep(min(2.0, max(0.0, lan_deadline - clock())))
            evidence["android_lan_8090"] = last_probe
            if not (last_probe.get("reachable") and last_probe.get("status") in (200, 401)):
                raise RuntimeError(
                    f"Android LAN rescue :{args.lan_rescue_port} not reachable on {args.probe_host}: {last_probe!r}"
                )

        evidence["dt_return_android_s"] = round(clock() - t0, 3)
        evidence["status"] = "PASS"
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_OK, evidence, evidence_path
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        evidence["dt_return_android_s"] = round(clock() - t0, 3)
        evidence["status"] = "FAIL"
        evidence["reason"] = str(exc)
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_ERR, evidence, evidence_path


def run_clear_oneshot(
    args: argparse.Namespace,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], Path]:
    """Zero out [4096, 8192) inside pinned /data/hackios/esp.img via pinned-raw and verify read-back."""
    src_root = Path(args.zizhan_src) if getattr(args, "zizhan_src", None) else DEFAULT_SRC
    run_id = secrets.token_hex(4)
    evidence_path = _resolve_evidence_path(args, src_root, run_id, "esp-clear-oneshot.json")
    started_at = _now_utc_iso()
    sync_mod = _esp_sync()

    evidence: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "action": "clear-oneshot",
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": None,
        "status": "RUNNING",
        "dry_run": bool(args.dry_run),
        "storage_backend": "pinned-raw",
        "remote_esp_path": args.remote_esp_path,
        "userdata_dev": args.userdata_dev,
        "oneshot_offset_bytes": ESP_ONESHOT_OFFSET_BYTES,
        "oneshot_size_bytes": ESP_ONESHOT_SIZE_BYTES,
        "expected_phys_offset_bytes": args.expected_phys_offset,
        "userdata_phys_offset_bytes": None,
        "cleared_phys_offset_bytes": None,
        "zero_4k_sha256": ZERO_4K_SHA256,
        "readback_sha256": None,
        "verified_zero": False,
    }

    try:
        sync_mod.validate_pinned_raw_target(args.remote_esp_path)
        sync_mod.validate_userdata_block_device(args.userdata_dev)
        sync_mod.validate_pinalloc_binary_path(args.pinalloc_bin)

        if args.dry_run:
            evidence["status"] = "DRY_RUN_OK"
            evidence["finished_at"] = _now_utc_iso()
            atomic_write_json(evidence_path, evidence)
            return RC_OK, evidence, evidence_path

        base = _adb_base_cmd(args.adb_bin, args.serial)
        use_su = not args.no_su

        def _shell_run(script: str) -> subprocess.CompletedProcess[str]:
            cmd_str = f"su -c {shlex.quote(script)}" if use_su else script
            return run_cmd([*base, "shell", cmd_str], timeout=args.timeout_s, env=env)

        q_pin = shlex.quote(args.pinalloc_bin)
        q_esp = shlex.quote(args.remote_esp_path)
        map_res = _shell_run(f"{q_pin} map {q_esp}")
        if map_res.returncode != 0:
            raise RuntimeError(
                f"pinalloc map failed (rc={map_res.returncode}): "
                f"{(map_res.stderr or map_res.stdout or '').strip()}"
            )
        parsed_map = sync_mod.parse_pinalloc_output(map_res.stdout)
        if parsed_map.get("pin", 0) < 1:
            raise RuntimeError(f"remote esp.img is not pinned (pin={parsed_map.get('pin')!r})")
        extents = parsed_map.get("extents") or []
        if len(extents) != 1:
            raise RuntimeError(f"remote esp.img must have 1 contiguous extent, got {len(extents)}")
        ext0 = extents[0]
        if int(ext0.get("flags", 0)) & sync_mod.PINALLOC_BAD_EXTENT_FLAGS:
            raise RuntimeError(f"remote esp.img extent has forbidden flags: 0x{int(ext0['flags']):x}")
        phys0 = int(ext0["physical"])
        length = int(ext0["length"])
        if phys0 < MIB or (phys0 % 4096) != 0:
            raise RuntimeError(f"invalid pinned physical offset {phys0}")
        if length < ESP_ONESHOT_OFFSET_BYTES + ESP_ONESHOT_SIZE_BYTES or (length % 4096) != 0:
            raise RuntimeError(f"invalid pinned extent length {length}")
        if args.expected_phys_offset is not None and phys0 != args.expected_phys_offset:
            raise OffsetDriftError(
                f"PHYSICAL OFFSET DRIFT DETECTED: remote userdata_phys_offset_bytes={phys0} "
                f"!= --expected-phys-offset={args.expected_phys_offset}; refusing clear-oneshot write"
            )

        target_phys = phys0 + ESP_ONESHOT_OFFSET_BYTES
        if not (phys0 <= target_phys and target_phys + ESP_ONESHOT_SIZE_BYTES <= phys0 + length):
            raise RuntimeError("oneshot clear target out of pinned extent bounds")
        seek_4k = target_phys // 4096
        evidence["userdata_phys_offset_bytes"] = phys0
        evidence["userdata_length_bytes"] = length
        evidence["cleared_phys_offset_bytes"] = target_phys

        q_dev = shlex.quote(args.userdata_dev)
        zero_script = (
            f"dd if=/dev/zero of={q_dev} bs=4096 seek={seek_4k} count=1 conv=notrunc,fsync 2>/dev/null"
        )
        wr_res = _shell_run(zero_script)
        if wr_res.returncode != 0:
            raise RuntimeError(
                f"pinned-raw clear-oneshot dd failed (rc={wr_res.returncode}): "
                f"{(wr_res.stderr or wr_res.stdout or '').strip()}"
            )

        rb_script = f"dd if={q_dev} bs=4096 skip={seek_4k} count=1 2>/dev/null | sha256sum"
        rb_res = _shell_run(rb_script)
        if rb_res.returncode != 0:
            raise RuntimeError(
                f"pinned-raw clear-oneshot readback failed (rc={rb_res.returncode}): "
                f"{(rb_res.stderr or rb_res.stdout or '').strip()}"
            )
        got_sha = ""
        for line in (rb_res.stdout or "").splitlines():
            parts = line.strip().split()
            if parts and SHA256_HEX_RE.fullmatch(parts[0].lower()):
                got_sha = parts[0].lower()
                break
        evidence["readback_sha256"] = got_sha or None
        if got_sha != ZERO_4K_SHA256:
            raise RuntimeError(
                f"clear-oneshot read-back SHA-256 mismatch: got {got_sha!r} != expected all-zero {ZERO_4K_SHA256}"
            )

        evidence["verified_zero"] = True
        evidence["status"] = "PASS"
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_OK, evidence, evidence_path
    except OffsetDriftError as exc:
        evidence["status"] = "REFUSED_OFFSET_DRIFT"
        evidence["reason"] = str(exc)
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_OFFSET_DRIFT, evidence, evidence_path
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        evidence["status"] = "FAIL"
        evidence["reason"] = str(exc)
        evidence["finished_at"] = _now_utc_iso()
        atomic_write_json(evidence_path, evidence)
        return RC_ERR, evidence, evidence_path


def _add_common_image_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--image", required=True, type=Path, help="Candidate pong-xnu-initial.img or out/stage dir")
    p.add_argument("--known-good-image", type=Path, default=None, help="Optional known-good fallback image/dir")
    p.add_argument("--stage2-boot-efi", type=Path, default=None, help="Optional explicit Stage-2 BOOTAA64.EFI")
    p.add_argument("--allow-attended", action="store_true", help="Requires ZIZHAN_USER_PRESENT=yes")
    p.add_argument("--allow-outer-o2", action="store_true", help="Explicitly permit zizhan_outer_native=2 silent O-2 images")
    p.add_argument("--zizhan-src", type=Path, default=None, help="Override $ZIZHAN_SRC root")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="Zero device contact; offline validation only")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_pre = sub.add_parser("preflight", help="Pure-host offline silence & boot-arg preflight")
    _add_common_image_args(p_pre)
    p_pre.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)

    p_boot = sub.add_parser("boot", help="Stage 256 MiB ESP, pinned-raw sync, one-shot trigger reboot, wait :8089")
    _add_common_image_args(p_boot)
    p_boot.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    p_boot.add_argument("--expected-phys-offset", type=_parse_int_arg, default=None,
                        help="Expected userdata physical byte offset for Stage-1 [[block_slice]] (drift -> rc=3)")
    p_boot.add_argument("--trigger-mode", choices=TRIGGER_MODES, default=DEFAULT_TRIGGER_MODE,
                        help="One-shot trigger channel (default: esp-oneshot at esp.img +4096)")
    p_boot.add_argument("--oneshot-sequence", type=_parse_int_arg, default=None,
                        help="Optional explicit sequence number for ZIZ1SHOT control block")
    p_boot.add_argument("--reboot-via", choices=("lan-rescue", "adb", "auto"), default="lan-rescue",
                        help="Warm-reboot transport for esp-oneshot mode (default: lan-rescue)")
    p_boot.add_argument("--lan-host", default=None, help="Optional Android LAN IP for lan-rescue.py reboot")
    p_boot.add_argument("--lan-rescue-port", type=int, default=8090)
    p_boot.add_argument("--force-sdam", action="store_true", help="Pass --force-sdam to reboot-to-ipados.sh")
    p_boot.add_argument("--fat-size-mib", type=int, default=DEFAULT_FAT_SIZE_MIB)
    p_boot.add_argument("--timeout-s", type=int, default=DEFAULT_STAGE2_TIMEOUT_S)
    p_boot.add_argument("--remote-esp-path", default=DEFAULT_REMOTE_ESP_PATH)
    p_boot.add_argument("--recreate-unpinned", action="store_true")
    p_boot.add_argument("--adb-bin", default="adb")
    p_boot.add_argument("-s", "--serial", default=None)
    p_boot.add_argument("--no-su", action="store_true")
    p_boot.add_argument("--debugd-host", default=None, help="Optional iPadOS :8089 host override")
    p_boot.add_argument("--sync-timeout-s", type=float, default=300.0)
    p_boot.add_argument("--trigger-timeout-s", type=float, default=30.0)
    p_boot.add_argument("--wait-boot-timeout-s", type=float, default=90.0)
    p_boot.add_argument("--save-esp-img", type=Path, default=None, help="Optional path to keep packed esp.img")
    p_boot.add_argument("--out", type=Path, default=None, help="Output directory for esp-boot.json evidence")
    p_boot.add_argument("--evidence-out", type=Path, default=None, help="Override esp-boot-*.json output path")
    p_boot.add_argument("--allow-small-adt", action="store_true", help="Test-only: allow synthetic small ADT")

    p_ret = sub.add_parser("return-android", help="Zero-ABL warm reboot back to stock Android + witness")
    p_ret.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    p_ret.add_argument("--zizhan-src", type=Path, default=None)
    p_ret.add_argument("--debugd-host", default=None)
    p_ret.add_argument("--adb-bin", default="adb")
    p_ret.add_argument("--wait-android-timeout-s", type=float, default=DEFAULT_RETURN_ANDROID_TIMEOUT_S)
    p_ret.add_argument("--menu-grace-s", type=float, default=0.0)
    p_ret.add_argument("--max-uptime", type=float, default=None)
    p_ret.add_argument("--reboot-timeout-s", type=float, default=20.0)
    p_ret.add_argument("--probe-host", default=None, help="Optional Android LAN IP to verify :8090 recovery")
    p_ret.add_argument("--lan-rescue-port", type=int, default=8090)
    p_ret.add_argument("--lan-wait-timeout-s", type=float, default=30.0)
    p_ret.add_argument("--out", type=Path, default=None, help="Output directory for esp-return.json evidence")
    p_ret.add_argument("--evidence-out", type=Path, default=None)

    p_clr = sub.add_parser("clear-oneshot", help="Zero out esp.img offset [4096, 8192) via pinned-raw and read-back verify")
    p_clr.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    p_clr.add_argument("--remote-esp-path", default=DEFAULT_REMOTE_ESP_PATH)
    p_clr.add_argument("--userdata-dev", default=DEFAULT_USERDATA_DEV)
    p_clr.add_argument("--pinalloc-bin", default=DEFAULT_PINALLOC_BIN)
    p_clr.add_argument("--expected-phys-offset", type=_parse_int_arg, default=None)
    p_clr.add_argument("--adb-bin", default="adb")
    p_clr.add_argument("-s", "--serial", default=None)
    p_clr.add_argument("--no-su", action="store_true")
    p_clr.add_argument("--timeout-s", type=float, default=30.0)
    p_clr.add_argument("--zizhan-src", type=Path, default=None)
    p_clr.add_argument("--out", type=Path, default=None, help="Output directory for esp-clear-oneshot.json evidence")
    p_clr.add_argument("--evidence-out", type=Path, default=None)

    return ap


def main(
    argv: Sequence[str] | None = None,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    probe_lan: Callable[..., dict[str, Any]] = probe_android_lan_8090,
    env: dict[str, str] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "preflight":
        try:
            rc, summary = run_preflight(args, env=env)
            print(json.dumps(summary, indent=2, sort_keys=True))
            return rc
        except GuardRefusedError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return RC_GUARD_REFUSED
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return RC_ERR

    if args.cmd == "boot":
        rc, ev, ev_path = run_boot(args, run_cmd=run_cmd, env=env)
        if rc == RC_OK and args.dry_run:
            print(f"DRY_RUN OK evidence={ev_path}")
        print(json.dumps(ev, indent=2, sort_keys=True))
        if rc != RC_OK and ev.get("reason"):
            print(f"ERROR (rc={rc}): {ev['reason']}", file=sys.stderr)
        return rc

    if args.cmd == "return-android":
        rc, ev, ev_path = run_return_android(args, run_cmd=run_cmd, probe_lan=probe_lan, env=env)
        if rc == RC_OK and args.dry_run:
            print(f"DRY_RUN OK evidence={ev_path}")
        print(json.dumps(ev, indent=2, sort_keys=True))
        if rc != RC_OK and ev.get("reason"):
            print(f"ERROR (rc={rc}): {ev['reason']}", file=sys.stderr)
        return rc

    if args.cmd == "clear-oneshot":
        rc, ev, ev_path = run_clear_oneshot(args, run_cmd=run_cmd, env=env)
        if rc == RC_OK and args.dry_run:
            print(f"DRY_RUN OK evidence={ev_path}")
        print(json.dumps(ev, indent=2, sort_keys=True))
        if rc != RC_OK and ev.get("reason"):
            print(f"ERROR (rc={rc}): {ev['reason']}", file=sys.stderr)
        return rc

    return RC_ERR


if __name__ == "__main__":
    raise SystemExit(main())
