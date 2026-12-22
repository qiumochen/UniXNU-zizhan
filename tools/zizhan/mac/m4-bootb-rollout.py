#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Gated M4 Dynamic-ESP `boot_b` preflight, RAM rehearsal, userspace fastbootd flash, and 3-step rollout verifier.

Enforces the authorized strict 4-stage rollout sequence for replacing `boot_b` with
the 192 MiB M4 Dynamic-ESP (`m3-handoff-menu`) dual-boot image:
  1. `preflight` (100% read-only offline):
     - Audits candidate aprime image (exact 201,326,592 B, `verify_m4_esp_aprime_image()`,
       `contains_xnu == False`, `boot_architecture == "m3-handoff-menu"`,
       `writable_slice == True`, `has_android_handoff == True`).
     - Verifies stock `boot_b` rollback backup SHA-256 and active M3 `boot_b` rollback backup SHA-256.
     - Verifies the silent 8-core test image via `esp-boot.py` hard silence/boot-arg gate.
  2. `rehearse-ram` (pure-RAM `fastboot boot`, zero partition writes):
     - Stages & pinned-raw syncs 8-core silent Stage-2 `esp.img` with valid `ZIZ1SHOT` at `[4096, 8192)`,
       reads back `[4096, 8192)` from raw `userdata`, and strictly enforces
       `userdata_phys_offset_bytes == candidate_slice_offset` (refuses with rc=3 and clears `ZIZ1SHOT` on drift).
     - Runs single-shot (`ZIZHAN_BOOT_NO_RETRY=1`) `usb-attach.py --enter --pre-reset-dwc3` +
       `fastboot boot <candidate>` (never `flash`; on `NO_FASTBOOT` stops immediately with zero retries,
       best-effort clears `ZIZ1SHOT`, and NEVER writes a PASS receipt).
     - Waits for iPadOS `:8089`, checks `zctl health` + `zizhan-klog-doctor` (`0` redlines),
       and returns via `zctl reboot android` (no ABL Fastboot).
     - Reads back raw `userdata` `[4096, 8192)` and requires all 4096 bytes == `0x00`
       (`Clear-Before-Jump PASS`). Writes `rehearsal-receipt.json` atomically only on full pass.
  3. `flash-fastbootd` (double hard-gated):
     - Refuses with rc=2 unless BOTH `--authorize-boot-b-flash` AND a matching `rehearsal-receipt.json`
       (`rehearsal_verdict == "PASS"`, `oneshot_cleared_verified == True`, matching candidate SHA-256 & slice_offset).
     - Records live Android-side SHA-256 baselines for `boot_b`, `boot_a`, `recovery_b`
       (verifying `recovery_b` matches known stock hash; exporting `boot_b` if unrecognized).
     - Enters 0 s cooldown Linux userspace `fastbootd` via `adb reboot fastboot`, strictly verifies
       `is-userspace == yes`, `product == zizhan`, `current-slot == b`.
     - Hard-allowlists ONLY `fastboot flash boot_b <img_path>`, `fastboot set_active b`, and `fastboot reboot`
       (any write command targeting `boot_a`/`recovery_a`/`recovery_b`/`userdata`/`super`/GPT is forbidden in code).
     - Reboots to stock Android and verifies full 201,326,592 B `boot_b` SHA-256 == candidate SHA-256,
       and `boot_a` / `recovery_b` SHA-256 unchanged. Supports automatic fastbootd rollback on `boot_b` mismatch.
  4. `verify-post-flash` (3-step live rollout acceptance):
     - Step 1: Verify `esp.img` `[4096, 8192)` all-zero -> `lan-rescue.py reboot` -> verify hands-free
       10s-menu auto-boot into stock Android within timing window (`uptime_s < 120` + wired ADB online).
     - Step 2: `esp-boot.py boot --image <silent_img>` -> verify 0s-cooldown entry into 8-core silent iPadOS
       `:8089` and `zizhan-klog-doctor` `0` redlines.
     - Step 3: `esp-boot.py return-android` -> verify clean return to stock Android (no re-entry into iPadOS)
       and `[4096, 8192)` all-zero readback. Atomically writes `rollout-summary.json` (`verdict: "PASS"`).
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))

SCHEMA_VERSION = "zizhan-m4-bootb-rollout-v1"
REHEARSAL_RECEIPT_SCHEMA = "zizhan-m4-bootb-rehearsal-receipt-v1"
ROLLOUT_SUMMARY_SCHEMA = "zizhan-m4-bootb-rollout-summary-v1"

RC_OK = 0
RC_ERR = 1
RC_GATE_REFUSED = 2
RC_OFFSET_DRIFT = 3

PARTITION_BYTES = 201_326_592  # 192 MiB exact boot_b partition size
PARTITION_BLOCKS_4K = PARTITION_BYTES // 4096  # 49152
EXPECTED_BOOT_ARCH = "m3-handoff-menu"
EXPECTED_PRODUCT = "zizhan"
EXPECTED_SLOT = "b"

EXPECTED_CANDIDATE_SHA256 = "aafb90d700edc62bd50d5b33b2fff88d9bba09f9da298ca586282ea05215ffea"
EXPECTED_STOCK_BOOT_B_SHA256 = "754e6bd04ab9f7a24cd26b4b9aa5c974ff6333156c98aa30317d61a2c1f1a7c3"
EXPECTED_M3_BOOT_B_SHA256 = "6dc0ecbcf65e22aa9bcfd647c7a3f28982b30c3c831f6edfd97e9d8a2f16e4f5"
EXPECTED_RECOVERY_B_SHA256 = "31eafc7baa51438e95280a01c18b584212e054d8af73365deb8abb96c6e5a944"

DEFAULT_CANDIDATE_REL = "work/m4-esp-aprime-1222/m4-esp-aprime-handoff-candidate.img"
DEFAULT_STOCK_BACKUP_REL = "../backup/2026-11-21-m3/boot_b.stock.img"
DEFAULT_M3_BACKUP_REL = "work/m3-v68-interactive-1220/pong-xnu-aprime.img"
DEFAULT_SILENT_IMG_REL = "out/unattended-v71-tier1-silent/pong-xnu-initial.img"

DEFAULT_REMOTE_ESP_PATH = "/data/hackios/esp.img"
DEFAULT_USERDATA_DEV = "/dev/block/by-name/userdata"
DEFAULT_PINALLOC_BIN = "/data/local/tmp/pinalloc"
BOOT_B_BLOCK_DEV = "/dev/block/by-name/boot_b"
BOOT_A_BLOCK_DEV = "/dev/block/by-name/boot_a"
RECOVERY_B_BLOCK_DEV = "/dev/block/by-name/recovery_b"

M3_DEFAULT_SHIM_SYMBOLS: dict[str, int] = {
    "_Head": 0,
    "_StackSize": 16,
    "_AndroidOffset": 464,
    "_PongFatOffset": 472,
    "_PongFatSize": 480,
    "_FdOffset": 488,
    "_AndroidSize": 496,
    "_AndroidCrc": 504,
    "_Payload": 4512,
}

ESP_BOOT_SCRIPT = Path(__file__).resolve().parent / "esp-boot.py"
ESP_SYNC_SCRIPT = Path(__file__).resolve().parent / "esp-sync.py"
USB_ATTACH_SCRIPT = Path(__file__).resolve().parent / "usb-attach.py"
USBKICK_SCRIPT = Path(__file__).resolve().parent / "usbkick.sh"
ZCTL_SCRIPT = Path(__file__).resolve().parent / "zctl.py"
WAIT_ANDROID_SCRIPT = Path(__file__).resolve().parent / "wait-android.py"
LAN_RESCUE_SCRIPT = Path(__file__).resolve().parent / "lan-rescue.py"

SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

ALLOWED_FLASH_PARTITION = "boot_b"
FORBIDDEN_FLASH_PARTITIONS: frozenset[str] = frozenset({
    "boot_a",
    "boot",
    "recovery_a",
    "recovery_b",
    "recovery",
    "userdata",
    "super",
    "gpt",
    "xbl",
    "xbl_a",
    "xbl_b",
    "abl",
    "abl_a",
    "abl_b",
    "vbmeta",
    "vbmeta_a",
    "vbmeta_b",
    "dtbo",
    "dtbo_a",
    "dtbo_b",
    "vendor_boot",
    "vendor_boot_a",
    "vendor_boot_b",
    "metadata",
    "misc",
})
FORBIDDEN_FASTBOOT_VERBS: frozenset[str] = frozenset({
    "erase",
    "format",
    "flashall",
    "update",
    "oem",
    "flashing",
    "wipe-super",
    "create-logical-partition",
    "delete-logical-partition",
    "resize-logical-partition",
    "snapshot-update",
})

_MOD_CACHE: dict[str, Any] = {}


class GateRefusedError(PermissionError):
    """Raised when a mandatory pre-flash or preflight hard gate fails (exit rc=2)."""


class OffsetDriftError(RuntimeError):
    """Raised when live pinned userdata physical offset mismatches candidate slice_offset (exit rc=3)."""


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_sibling(script_name: str, mod_key: str):
    if mod_key in _MOD_CACHE:
        return _MOD_CACHE[mod_key]
    if mod_key in sys.modules:
        _MOD_CACHE[mod_key] = sys.modules[mod_key]
        return sys.modules[mod_key]
    path = Path(__file__).resolve().parent / script_name
    spec = importlib.util.spec_from_file_location(mod_key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sibling module: {path.name}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_key] = mod
    spec.loader.exec_module(mod)
    _MOD_CACHE[mod_key] = mod
    return mod


def _aprime_mod():
    return _load_sibling("build-m4-esp-aprime.py", "zizhan_rollout_build_m4_esp_aprime")


def _esp_boot_mod():
    return _load_sibling("esp-boot.py", "zizhan_rollout_esp_boot")


def _esp_sync_mod():
    return _load_sibling("esp-sync.py", "zizhan_rollout_esp_sync")


def _fastbootd_mod():
    return _load_sibling("fastbootd-rescue.py", "zizhan_rollout_fastbootd_rescue")


def _doctor_mod():
    return _load_sibling("zizhan-klog-doctor.py", "zizhan_rollout_klog_doctor")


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


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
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


def _default_run_cmd(
    cmd: Sequence[str],
    *,
    timeout: float = 120.0,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=dict(env) if env is not None else None,
        check=False,
    )


def _strip_fastboot_flags(args: Sequence[str]) -> list[str]:
    positional: list[str] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in ("-s", "--serial"):
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        positional.append(tok)
        idx += 1
    return positional


def validate_ram_boot_fastboot_command(args: Sequence[str]) -> str:
    """Strictly allow ONLY read-only `devices` or pure-RAM `boot <img_path>` (ZERO writes)."""
    if not args:
        raise ValueError("empty fastboot command")
    pos = _strip_fastboot_flags(args)
    if not pos:
        raise ValueError(f"cannot determine fastboot subcommand from {list(args)!r}")
    verb = pos[0].lower()
    if verb in ("flash", "flashall", "update", "erase", "format", "set_active") or verb in FORBIDDEN_FASTBOOT_VERBS:
        raise PermissionError(f"FORBIDDEN_RAM_REHEARSAL_FASTBOOT_ACTION: fastboot {verb!r} is forbidden in rehearse-ram")
    for tok in args:
        if tok.lower() in ("flash", "erase", "format", "flashall", "update"):
            raise PermissionError(f"FORBIDDEN_RAM_REHEARSAL_FASTBOOT_ACTION: forbidden token {tok!r}")
    if verb == "devices" and len(pos) == 1:
        return verb
    if verb == "boot" and len(pos) == 2:
        return verb
    raise PermissionError(f"FORBIDDEN_RAM_REHEARSAL_FASTBOOT_ACTION: unsupported command {pos!r}")


def validate_flash_fastboot_command(args: Sequence[str]) -> str:
    """Hard-enforce boot_b-only fastbootd command allowlist.

    Permitted commands ONLY:
      - `devices`
      - `getvar <var>`
      - `flash boot_b <image_path>`
      - `set_active b`
      - `reboot`
    Any attempt to write/erase/format `boot_a`, `recovery_a`, `recovery_b`, `userdata`, `super`,
    GPT, or any non-`boot_b` partition raises PermissionError unconditionally.
    """
    if not args:
        raise ValueError("empty fastboot command")
    pos = _strip_fastboot_flags(args)
    if not pos:
        raise ValueError(f"cannot determine fastboot subcommand from {list(args)!r}")
    verb = pos[0].lower()
    if verb in FORBIDDEN_FASTBOOT_VERBS:
        raise PermissionError(
            f"FORBIDDEN_FASTBOOT_ACTION: fastboot {verb!r} is permanently forbidden by boot_b rollout policy"
        )
    if verb == "devices":
        if len(pos) != 1:
            raise PermissionError(f"FORBIDDEN_FASTBOOT_ACTION: unexpected args for devices: {pos!r}")
        return verb
    if verb == "getvar":
        if len(pos) != 2 or not pos[1].strip():
            raise PermissionError(f"FORBIDDEN_FASTBOOT_ACTION: invalid getvar args: {pos!r}")
        return verb
    if verb == "reboot":
        if len(pos) != 1:
            raise PermissionError(f"FORBIDDEN_FASTBOOT_ACTION: only plain `fastboot reboot` is permitted, got {pos!r}")
        return verb
    if verb == "set_active":
        if len(pos) != 2 or pos[1].strip().lower() != EXPECTED_SLOT:
            raise PermissionError(
                f"FORBIDDEN_SLOT_MUTATION: only `fastboot set_active {EXPECTED_SLOT}` is permitted, got {pos!r}"
            )
        return verb
    if verb == "flash":
        if len(pos) != 3:
            raise PermissionError(f"FORBIDDEN_PARTITION_WRITE: invalid flash syntax {pos!r}")
        part = pos[1].strip().lower()
        if part != ALLOWED_FLASH_PARTITION or part in FORBIDDEN_FLASH_PARTITIONS:
            raise PermissionError(
                f"FORBIDDEN_PARTITION_WRITE: target partition {part!r} is blocked; "
                f"ONLY {ALLOWED_FLASH_PARTITION!r} may be flashed"
            )
        return verb
    raise PermissionError(f"FORBIDDEN_FASTBOOT_ACTION: verb {verb!r} is not in boot_b rollout allowlist")


def run_ram_boot_fastboot(
    args: Sequence[str],
    *,
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    timeout: float = 45.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    validate_ram_boot_fastboot_command(args)
    cmd = [fastboot_bin]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    return run_cmd(cmd, timeout=timeout, env=env)


def run_guarded_flash_fastboot(
    args: Sequence[str],
    *,
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    timeout: float = 60.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    validate_flash_fastboot_command(args)
    cmd = [fastboot_bin]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    return run_cmd(cmd, timeout=timeout, env=env)


def _extract_sha256_from_output(text: str) -> str | None:
    for line in (text or "").splitlines():
        parts = line.strip().split()
        if parts and SHA256_HEX_RE.fullmatch(parts[0].lower()):
            return parts[0].lower()
    return None


def _parse_json_stdout(raw: str, label: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        raise RuntimeError(f"{label} produced empty stdout")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        idx = text.find("{")
        if idx < 0:
            raise RuntimeError(f"{label} stdout is not valid JSON: {text[:240]!r}") from None
        doc = json.loads(text[idx:])
    if not isinstance(doc, dict):
        raise RuntimeError(f"{label} JSON root must be dict, got {type(doc).__name__}")
    return doc


def _adb_base(adb_bin: str, serial: str | None) -> list[str]:
    cmd = [adb_bin]
    if serial:
        cmd.extend(["-s", serial])
    return cmd


def _adb_shell_su(
    script: str,
    *,
    adb_bin: str = "adb",
    serial: str | None = None,
    use_su: bool = True,
    timeout: float = 60.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    shell_arg = f"su -c {shlex.quote(script)}" if use_su else script
    return run_cmd([*_adb_base(adb_bin, serial), "shell", shell_arg], timeout=timeout, env=env)


def _check_adb_device_online(
    *,
    adb_bin: str = "adb",
    serial: str | None = None,
    timeout: float = 15.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, list[tuple[str, str]]]:
    res = run_cmd([adb_bin, "devices"], timeout=timeout, env=env)
    if res.returncode != 0:
        return False, []
    seen: list[tuple[str, str]] = []
    for line in (res.stdout or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            seen.append((parts[0], parts[1]))
    eligible = [(s, st) for s, st in seen if st == "device" and (serial is None or s == serial)]
    return bool(eligible), seen


def _discover_manifest_path(candidate: Path, explicit: Path | None) -> Path | None:
    if explicit is not None:
        if explicit.is_symlink() or not explicit.is_file():
            raise GateRefusedError(f"candidate manifest not found or symlink: {explicit}")
        return explicit
    sibling = candidate.with_suffix(".manifest.json")
    if sibling.is_file() and not sibling.is_symlink():
        return sibling
    return None


def audit_candidate_aprime(
    candidate: Path,
    *,
    stock_boot: Path | None = None,
    manifest_path: Path | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Read-only deep audit of the 192 MiB M4 Dynamic-ESP `boot_b` candidate image."""
    if candidate.is_symlink() or not candidate.is_file():
        raise GateRefusedError(f"candidate image not found or symlink: {candidate}")
    size = candidate.stat().st_size
    if size != PARTITION_BYTES:
        raise GateRefusedError(f"candidate size {size} != exact {PARTITION_BYTES} B (192 MiB)")

    raw = candidate.read_bytes()
    cand_sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 and cand_sha.lower() != expected_sha256.lower():
        raise GateRefusedError(
            f"candidate SHA-256 mismatch: actual={cand_sha} != expected={expected_sha256}"
        )

    mpath = _discover_manifest_path(candidate, manifest_path)
    manifest: dict[str, Any] = {}
    if mpath is not None:
        try:
            manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GateRefusedError(f"unreadable candidate manifest {mpath.name}: {exc}") from None

    aprime = _aprime_mod()
    shim_syms = dict((manifest.get("bootshim") or {}).get("symbols") or M3_DEFAULT_SHIM_SYMBOLS)
    slice_info = manifest.get("slice") or {}
    expected_slice_off = slice_info.get("offset")
    expected_slice_len = slice_info.get("length")
    boot_arch = str(manifest.get("boot_architecture") or EXPECTED_BOOT_ARCH)
    handoff_sha = ((manifest.get("inputs") or {}).get("android_handoff_efi") or {}).get("sha256")

    stock_meta = (manifest.get("inputs") or {}).get("stock_boot") or {}
    stock_kernel_sha = stock_meta.get("kernel_sha256")
    stock_ramdisk_sha = stock_meta.get("ramdisk_sha256")
    stock_sig_sha = stock_meta.get("signature_sha256")
    stock_vbmeta_sha = stock_meta.get("vbmeta_sha256")

    if stock_boot is not None:
        parsed_stock = aprime.parse_stock_boot_v4(stock_boot)
        if stock_kernel_sha and stock_kernel_sha != parsed_stock["kernel_sha256"]:
            raise GateRefusedError("manifest stock kernel_sha256 disagrees with stock_boot backup")
        if stock_ramdisk_sha and stock_ramdisk_sha != parsed_stock["ramdisk_sha256"]:
            raise GateRefusedError("manifest stock ramdisk_sha256 disagrees with stock_boot backup")
        if stock_sig_sha and stock_sig_sha != parsed_stock["signature_sha256"]:
            raise GateRefusedError("manifest stock signature_sha256 disagrees with stock_boot backup")
        if stock_vbmeta_sha and stock_vbmeta_sha != parsed_stock["vbmeta_sha256"]:
            raise GateRefusedError("manifest stock vbmeta_sha256 disagrees with stock_boot backup")
        stock_kernel_sha = parsed_stock["kernel_sha256"]
        stock_ramdisk_sha = parsed_stock["ramdisk_sha256"]
        stock_sig_sha = parsed_stock["signature_sha256"]
        stock_vbmeta_sha = parsed_stock["vbmeta_sha256"]

    if not all((stock_kernel_sha, stock_ramdisk_sha, stock_sig_sha, stock_vbmeta_sha)):
        raise GateRefusedError(
            "cannot verify embedded stock Android payload: provide --stock-boot or a complete candidate manifest"
        )

    # If manifest lacked slice metadata, parse [[block_slice]] directly from Stage-1 unixnu.toml.
    if expected_slice_off is None or expected_slice_len is None:
        import struct
        import tomllib
        shell = aprime._slice_shell()
        k_sz = struct.unpack_from("<I", raw, 8)[0]
        field = raw[aprime.PAGE_SIZE : aprime.PAGE_SIZE + k_sz]
        pf_off = struct.unpack_from("<Q", field, shim_syms["_PongFatOffset"])[0]
        pf_sz = struct.unpack_from("<Q", field, shim_syms["_PongFatSize"])[0]
        pf_start = shim_syms["_Payload"] + pf_off
        fat_raw = field[pf_start + aprime.PONGFAT_HEADER_BYTES : pf_start + pf_sz]
        fat_files = shell.inspect_fat_image_bytes(fat_raw)
        toml_doc = tomllib.loads(fat_files["EFI/UniXNU/unixnu.toml"].decode("utf-8"))
        slices = toml_doc.get("block_slice") or []
        if len(slices) != 1:
            raise GateRefusedError(f"Stage-1 unixnu.toml must define 1 [[block_slice]], got {len(slices)}")
        expected_slice_off = int(slices[0]["offset"])
        expected_slice_len = int(slices[0]["length"])

    try:
        audit = aprime.verify_m4_esp_aprime_image(
            raw,
            expected_stock_kernel_sha256=str(stock_kernel_sha),
            expected_stock_ramdisk_sha256=str(stock_ramdisk_sha),
            expected_signature_sha256=str(stock_sig_sha),
            expected_vbmeta_sha256=str(stock_vbmeta_sha),
            expected_slice_offset=int(expected_slice_off),
            expected_slice_length=int(expected_slice_len),
            shim_symbols=shim_syms,
            boot_architecture=boot_arch,
            expected_writable_slice=True,
            expected_android_handoff_sha256=handoff_sha,
        )
    except (ValueError, KeyError, RuntimeError) as exc:
        raise GateRefusedError(f"verify_m4_esp_aprime_image failed: {exc}") from None

    if audit.get("ok") is not True:
        raise GateRefusedError(f"candidate audit returned ok!=True: {audit!r}")
    if audit.get("contains_xnu") is not False:
        raise GateRefusedError(f"candidate must have contains_xnu==False, got {audit.get('contains_xnu')!r}")
    if audit.get("boot_architecture") != EXPECTED_BOOT_ARCH:
        raise GateRefusedError(
            f"candidate boot_architecture={audit.get('boot_architecture')!r} != {EXPECTED_BOOT_ARCH!r}"
        )
    if audit.get("writable_slice") is not True:
        raise GateRefusedError("candidate must have writable_slice==True for Clear-Before-Jump")
    if audit.get("has_android_handoff") is not True:
        raise GateRefusedError("candidate must include EFI/UniXNU/AndroidHandoff.efi (has_android_handoff==True)")

    return {
        "ok": True,
        "path": str(candidate),
        "bytes": size,
        "sha256": cand_sha,
        "boot_architecture": audit["boot_architecture"],
        "contains_xnu": audit["contains_xnu"],
        "writable_slice": audit["writable_slice"],
        "has_android_handoff": audit["has_android_handoff"],
        "slice_offset": int(expected_slice_off),
        "slice_length": int(expected_slice_len),
        "manifest_used": mpath.name if mpath is not None else None,
        "audit": audit,
    }


def _verify_backup_image(path: Path, *, expected_sha256: str, label: str) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise GateRefusedError(f"{label} backup not found or symlink: {path}")
    sz = path.stat().st_size
    if sz != PARTITION_BYTES:
        raise GateRefusedError(f"{label} backup size {sz} != exact {PARTITION_BYTES} B")
    actual = sha256_file(path)
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        raise GateRefusedError(
            f"{label} backup SHA-256 mismatch: actual={actual} != expected={expected_sha256}"
        )
    return {
        "ok": True,
        "label": label,
        "path": str(path),
        "bytes": sz,
        "sha256": actual,
    }


def _inspect_pinned_esp_extent(
    *,
    remote_esp_path: str = DEFAULT_REMOTE_ESP_PATH,
    userdata_dev: str = DEFAULT_USERDATA_DEV,
    pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
    adb_bin: str = "adb",
    serial: str | None = None,
    use_su: bool = True,
    timeout: float = 30.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> tuple[int, int]:
    sync_mod = _esp_sync_mod()
    sync_mod.validate_pinned_raw_target(remote_esp_path)
    sync_mod.validate_userdata_block_device(userdata_dev)
    sync_mod.validate_pinalloc_binary_path(pinalloc_bin)

    map_res = _adb_shell_su(
        f"{shlex.quote(pinalloc_bin)} map {shlex.quote(remote_esp_path)}",
        adb_bin=adb_bin,
        serial=serial,
        use_su=use_su,
        timeout=timeout,
        run_cmd=run_cmd,
        env=env,
    )
    if map_res.returncode != 0:
        raise RuntimeError(
            f"pinalloc map failed (rc={map_res.returncode}): {(map_res.stderr or map_res.stdout or '').strip()}"
        )
    parsed = sync_mod.parse_pinalloc_output(map_res.stdout)
    if parsed.get("pin", 0) < 1:
        raise RuntimeError(f"remote esp.img is not pinned: {parsed!r}")
    extents = parsed.get("extents") or []
    if len(extents) != 1:
        raise RuntimeError(f"remote esp.img expected 1 contiguous extent, got {len(extents)}")
    ext0 = extents[0]
    if int(ext0.get("flags", 0)) & sync_mod.PINALLOC_BAD_EXTENT_FLAGS:
        raise RuntimeError(f"remote esp.img extent has forbidden flags: 0x{int(ext0['flags']):x}")
    phys0 = int(ext0["physical"])
    length = int(ext0["length"])
    if phys0 < (1 << 20) or (phys0 % 4096) != 0:
        raise RuntimeError(f"invalid pinned physical offset: {phys0}")
    if length < 8192 or (length % 4096) != 0:
        raise RuntimeError(f"invalid pinned extent length: {length}")
    return phys0, length


def read_raw_oneshot_block_sha256(
    *,
    expected_phys_offset: int | None = None,
    remote_esp_path: str = DEFAULT_REMOTE_ESP_PATH,
    userdata_dev: str = DEFAULT_USERDATA_DEV,
    pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
    adb_bin: str = "adb",
    serial: str | None = None,
    use_su: bool = True,
    timeout: float = 30.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read raw 4096 B at `userdata` offset `phys_off + 4096` via `dd` and return its SHA-256."""
    esp_mod = _esp_boot_mod()
    phys0, length = _inspect_pinned_esp_extent(
        remote_esp_path=remote_esp_path,
        userdata_dev=userdata_dev,
        pinalloc_bin=pinalloc_bin,
        adb_bin=adb_bin,
        serial=serial,
        use_su=use_su,
        timeout=timeout,
        run_cmd=run_cmd,
        env=env,
    )
    if expected_phys_offset is not None and phys0 != expected_phys_offset:
        raise OffsetDriftError(
            f"PHYSICAL OFFSET DRIFT: remote userdata_phys_offset_bytes={phys0} != expected {expected_phys_offset}"
        )
    target_phys = phys0 + esp_mod.ESP_ONESHOT_OFFSET_BYTES
    seek_4k = target_phys // 4096
    rb_res = _adb_shell_su(
        f"dd if={shlex.quote(userdata_dev)} bs=4096 skip={seek_4k} count=1 2>/dev/null | sha256sum",
        adb_bin=adb_bin,
        serial=serial,
        use_su=use_su,
        timeout=timeout,
        run_cmd=run_cmd,
        env=env,
    )
    if rb_res.returncode != 0:
        raise RuntimeError(
            f"raw oneshot dd readback failed (rc={rb_res.returncode}): {(rb_res.stderr or rb_res.stdout or '').strip()}"
        )
    got_sha = _extract_sha256_from_output(rb_res.stdout)
    if not got_sha:
        raise RuntimeError(f"unable to parse sha256sum from raw oneshot readback: {rb_res.stdout!r}")
    return {
        "userdata_phys_offset_bytes": phys0,
        "userdata_length_bytes": length,
        "oneshot_phys_offset_bytes": target_phys,
        "readback_sha256": got_sha,
        "all_zero": got_sha == esp_mod.ZERO_4K_SHA256,
        "zero_4k_sha256": esp_mod.ZERO_4K_SHA256,
    }


def clear_remote_oneshot(
    *,
    expected_phys_offset: int | None = None,
    remote_esp_path: str = DEFAULT_REMOTE_ESP_PATH,
    userdata_dev: str = DEFAULT_USERDATA_DEV,
    pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
    adb_bin: str = "adb",
    serial: str | None = None,
    use_su: bool = True,
    out_dir: Path | None = None,
    timeout: float = 30.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    cmd = [
        sys.executable,
        str(ESP_BOOT_SCRIPT),
        "clear-oneshot",
        "--remote-esp-path", remote_esp_path,
        "--userdata-dev", userdata_dev,
        "--pinalloc-bin", pinalloc_bin,
        "--adb-bin", adb_bin,
        "--timeout-s", str(timeout),
    ]
    if serial:
        cmd.extend(["-s", serial])
    if not use_su:
        cmd.append("--no-su")
    if expected_phys_offset is not None:
        cmd.extend(["--expected-phys-offset", str(expected_phys_offset)])
    if out_dir is not None:
        cmd.extend(["--out", str(out_dir)])
    res = run_cmd(cmd, timeout=timeout + 15.0, env=env)
    return {
        "ok": res.returncode == 0,
        "rc": res.returncode,
        "stdout": (res.stdout or "")[-500:],
        "stderr": (res.stderr or "")[-500:],
    }


def _count_klog_doctor_redlines(doctor_rep: dict[str, Any]) -> tuple[str, int]:
    verdict = str(doctor_rep.get("overall_verdict") or doctor_rep.get("verdict") or "UNKNOWN")
    rl = doctor_rep.get("redlines")
    hits = 0
    if isinstance(rl, dict):
        if isinstance(rl.get("total_redline_hits"), int):
            hits = int(rl["total_redline_hits"])
        else:
            cats = rl.get("categories") if isinstance(rl.get("categories"), dict) else rl
            hits = sum(
                int(v.get("count", 0))
                for v in cats.values()
                if isinstance(v, dict) and isinstance(v.get("count"), int)
            )
    elif isinstance(rl, list):
        hits = sum(int(item.get("count", 0)) for item in rl if isinstance(item, dict))
    return verdict, hits


def _hash_android_partition(
    block_dev: str,
    *,
    exact_bytes: int | None = None,
    adb_bin: str = "adb",
    serial: str | None = None,
    use_su: bool = True,
    timeout: float = 90.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> str:
    if exact_bytes is not None:
        if exact_bytes <= 0 or (exact_bytes % 4096) != 0:
            raise ValueError(f"exact_bytes must be positive 4K-aligned, got {exact_bytes}")
        blocks = exact_bytes // 4096
        script = f"dd if={shlex.quote(block_dev)} bs=4096 count={blocks} 2>/dev/null | sha256sum"
    else:
        script = f"dd if={shlex.quote(block_dev)} bs=1048576 2>/dev/null | sha256sum"
    res = _adb_shell_su(
        script,
        adb_bin=adb_bin,
        serial=serial,
        use_su=use_su,
        timeout=timeout,
        run_cmd=run_cmd,
        env=env,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"partition sha256sum failed on {block_dev} (rc={res.returncode}): "
            f"{(res.stderr or res.stdout or '').strip()}"
        )
    digest = _extract_sha256_from_output(res.stdout)
    if not digest:
        raise RuntimeError(f"unable to parse sha256sum for {block_dev}: {res.stdout!r}")
    return digest


def _export_android_boot_b(
    dest_path: Path,
    expected_sha256: str,
    *,
    adb_bin: str = "adb",
    serial: str | None = None,
    use_su: bool = True,
    timeout: float = 180.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    remote_tmp = "/data/local/tmp/zizhan-pre-flash-boot_b.img"
    dd_res = _adb_shell_su(
        f"dd if={shlex.quote(BOOT_B_BLOCK_DEV)} of={shlex.quote(remote_tmp)} bs=4096 count={PARTITION_BLOCKS_4K} 2>/dev/null && chmod 0644 {shlex.quote(remote_tmp)}",
        adb_bin=adb_bin,
        serial=serial,
        use_su=use_su,
        timeout=timeout,
        run_cmd=run_cmd,
        env=env,
    )
    if dd_res.returncode != 0:
        raise RuntimeError(f"failed to dump live boot_b to {remote_tmp}: {(dd_res.stderr or dd_res.stdout).strip()}")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    pull_res = run_cmd([*_adb_base(adb_bin, serial), "pull", remote_tmp, str(dest_path)], timeout=timeout, env=env)
    # Best-effort cleanup of temp dump on phone
    _adb_shell_su(
        f"rm -f {shlex.quote(remote_tmp)}",
        adb_bin=adb_bin,
        serial=serial,
        use_su=use_su,
        timeout=15.0,
        run_cmd=run_cmd,
        env=env,
    )
    if pull_res.returncode != 0 or not dest_path.is_file():
        raise RuntimeError(f"failed to adb pull live boot_b backup: {(pull_res.stderr or pull_res.stdout).strip()}")
    exported_sha = sha256_file(dest_path)
    if exported_sha != expected_sha256:
        raise RuntimeError(
            f"exported boot_b backup SHA-256 mismatch: local={exported_sha} != phone={expected_sha256}"
        )
    return {"path": str(dest_path), "bytes": dest_path.stat().st_size, "sha256": exported_sha}


def _query_fastboot_var(
    var_name: str,
    *,
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    timeout: float = 10.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    env: Mapping[str, str] | None = None,
) -> str | None:
    fb_mod = _fastbootd_mod()
    try:
        res = run_guarded_flash_fastboot(
            ["getvar", var_name],
            fastboot_bin=fastboot_bin,
            serial=serial,
            timeout=timeout,
            run_cmd=run_cmd,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return None
    combined = "\n".join(p for p in (res.stdout, res.stderr) if p)
    if res.returncode != 0:
        return None
    return fb_mod.parse_fastboot_getvar(var_name, combined)


def _enter_and_verify_fastbootd(
    *,
    adb_bin: str = "adb",
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    wait_timeout_s: float = 90.0,
    poll_interval_s: float = 1.0,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Enter 0s-cooldown Linux userspace fastbootd via `adb reboot fastboot` and verify invariants."""
    adb_ok, seen = _check_adb_device_online(adb_bin=adb_bin, serial=serial, run_cmd=run_cmd, env=env)
    if not adb_ok:
        raise RuntimeError(f"no online ADB device before entering fastbootd (seen={seen!r})")
    target_serial = serial or next(s for s, st in seen if st == "device")
    rb = run_cmd([adb_bin, "-s", target_serial, "reboot", "fastboot"], timeout=20.0, env=env)
    if rb.returncode != 0:
        raise RuntimeError(f"adb reboot fastboot failed (rc={rb.returncode}): {(rb.stderr or rb.stdout).strip()}")

    deadline = clock() + max(0.05, float(wait_timeout_s))
    is_userspace: str | None = None
    attempts = 0
    while True:
        attempts += 1
        probe_timeout = min(4.0, max(1.0, deadline - clock()))
        val = _query_fastboot_var(
            "is-userspace",
            fastboot_bin=fastboot_bin,
            serial=serial,
            timeout=probe_timeout,
            run_cmd=run_cmd,
            env=env,
        )
        if val is not None:
            is_userspace = val.strip().lower()
            break
        if clock() >= deadline:
            raise TimeoutError(f"timed out waiting for fastbootd after {attempts} attempts")
        sleep(max(0.01, float(poll_interval_s)))

    if is_userspace != "yes":
        raise GateRefusedError(
            f"FASTBOOTD_USERSPACE_REQUIRED: refusing flash because fastboot getvar is-userspace={is_userspace!r} != 'yes'"
        )
    product = (_query_fastboot_var("product", fastboot_bin=fastboot_bin, serial=serial, timeout=8.0, run_cmd=run_cmd, env=env) or "").strip()
    if product.lower() != EXPECTED_PRODUCT:
        raise GateRefusedError(
            f"FASTBOOTD_PRODUCT_MISMATCH: refusing flash on product={product!r} != {EXPECTED_PRODUCT!r}"
        )
    slot = (_query_fastboot_var("current-slot", fastboot_bin=fastboot_bin, serial=serial, timeout=8.0, run_cmd=run_cmd, env=env) or "").strip().lower()
    if slot != EXPECTED_SLOT:
        raise GateRefusedError(
            f"FASTBOOTD_SLOT_MISMATCH: refusing flash because current-slot={slot!r} != {EXPECTED_SLOT!r}"
        )
    return {
        "is_userspace": is_userspace,
        "product": product,
        "current_slot": slot,
        "poll_attempts": attempts,
    }


def validate_rehearsal_receipt(
    receipt_path: Path,
    *,
    expected_candidate_sha256: str,
    expected_slice_offset: int,
) -> dict[str, Any]:
    """Validate rehearsal-receipt.json before authorizing any boot_b flash (rc=2 on any mismatch)."""
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise GateRefusedError(
            f"MISSING_REHEARSAL_RECEIPT: {receipt_path} does not exist; run `rehearse-ram` PASS first"
        )
    try:
        doc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateRefusedError(f"INVALID_REHEARSAL_RECEIPT: cannot parse {receipt_path.name}: {exc}") from None
    if not isinstance(doc, dict):
        raise GateRefusedError("INVALID_REHEARSAL_RECEIPT: root must be JSON object")
    if doc.get("rehearsal_verdict") != "PASS":
        raise GateRefusedError(
            f"REHEARSAL_NOT_PASSED: rehearsal_verdict={doc.get('rehearsal_verdict')!r} != 'PASS'"
        )
    if doc.get("oneshot_cleared_verified") is not True:
        raise GateRefusedError("REHEARSAL_ONESHOT_NOT_CLEARED: oneshot_cleared_verified is not True")
    rec_sha = str(doc.get("candidate_sha256") or "").lower()
    if rec_sha != expected_candidate_sha256.lower():
        raise GateRefusedError(
            f"REHEARSAL_SHA256_MISMATCH: receipt={rec_sha!r} != candidate={expected_candidate_sha256!r}"
        )
    rec_off = doc.get("slice_offset")
    if isinstance(rec_off, bool) or not isinstance(rec_off, int) or rec_off != expected_slice_offset:
        raise GateRefusedError(
            f"REHEARSAL_SLICE_OFFSET_MISMATCH: receipt={rec_off!r} != candidate={expected_slice_offset!r}"
        )
    return doc


def run_preflight(
    args: argparse.Namespace,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    src_root = Path(args.zizhan_src) if getattr(args, "zizhan_src", None) else DEFAULT_SRC
    esp_mod = _esp_boot_mod()
    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "action": "preflight",
        "started_at": _now_utc_iso(),
        "finished_at": None,
        "status": "RUNNING",
        "readonly_offline": True,
    }
    try:
        stock_info = _verify_backup_image(
            args.stock_backup,
            expected_sha256=args.expected_stock_sha256,
            label="stock_boot_b",
        )
        m3_info = _verify_backup_image(
            args.m3_backup,
            expected_sha256=args.expected_m3_sha256,
            label="active_m3_boot_b",
        )
        cand_info = audit_candidate_aprime(
            args.candidate,
            stock_boot=args.stock_backup,
            manifest_path=args.manifest,
            expected_sha256=args.expected_candidate_sha256,
        )
        with tempfile.TemporaryDirectory(prefix="zizhan-rollout-preflight-") as td:
            silent_payload = esp_mod.extract_candidate_payload(
                args.silent_image,
                Path(td),
                stage2_boot_efi=args.stage2_boot_efi,
                src_root=src_root,
                label="silent-test",
            )
            silent_gate = esp_mod.validate_candidate_gate(
                silent_payload,
                allow_attended=False,
                env=dict(env) if env is not None else {},
            )

        report.update({
            "status": "PASS",
            "candidate": cand_info,
            "stock_boot_b_backup": stock_info,
            "active_m3_boot_b_backup": m3_info,
            "silent_image": {
                "ok": True,
                "path": str(args.silent_image),
                "sha256": silent_payload["candidate_image_sha256"],
                "cpus": silent_gate["cpus"],
                "pong_autoreset_s": silent_gate["pong_autoreset_s"],
                "attended_authorized": silent_gate["attended_authorized"],
                "arg_sources": silent_gate["arg_sources"],
            },
            "finished_at": _now_utc_iso(),
        })
        if args.out is not None:
            atomic_write_json(args.out / "preflight-report.json", report)
        return RC_OK, report
    except (GateRefusedError, esp_mod.GuardRefusedError, ValueError) as exc:
        report["status"] = "REFUSED"
        report["reason"] = str(exc)
        report["finished_at"] = _now_utc_iso()
        if args.out is not None:
            atomic_write_json(args.out / "preflight-report.json", report)
        return RC_GATE_REFUSED, report
    except (OSError, RuntimeError) as exc:
        report["status"] = "FAIL"
        report["reason"] = str(exc)
        report["finished_at"] = _now_utc_iso()
        if args.out is not None:
            atomic_write_json(args.out / "preflight-report.json", report)
        return RC_ERR, report


def run_rehearse_ram(
    args: argparse.Namespace,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    src_root = Path(args.zizhan_src) if getattr(args, "zizhan_src", None) else DEFAULT_SRC
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    esp_mod = _esp_boot_mod()
    work_env = dict(os.environ if env is None else env)
    work_env["ZIZHAN_SRC"] = str(src_root)
    work_env["ZIZHAN_BOOT_NO_RETRY"] = "1"
    use_su = not args.no_su

    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "action": "rehearse-ram",
        "started_at": _now_utc_iso(),
        "finished_at": None,
        "status": "RUNNING",
        "zero_partition_write": True,
        "boot_no_retry": True,
        "receipt_written": False,
    }
    oneshot_armed = False
    cand_slice_off: int | None = None

    def _best_effort_clear_oneshot(tag: str) -> None:
        nonlocal oneshot_armed
        if not oneshot_armed:
            return
        try:
            clr = clear_remote_oneshot(
                expected_phys_offset=None,
                remote_esp_path=args.remote_esp_path,
                userdata_dev=args.userdata_dev,
                pinalloc_bin=args.pinalloc_bin,
                adb_bin=args.adb_bin,
                serial=args.serial,
                use_su=use_su,
                out_dir=out_dir / f"cleanup-{tag}",
                timeout=30.0,
                run_cmd=run_cmd,
                env=work_env,
            )
            report[f"cleanup_oneshot_{tag}"] = clr
            if clr.get("ok"):
                oneshot_armed = False
        except Exception as exc:  # noqa: BLE001
            report[f"cleanup_oneshot_{tag}"] = {"ok": False, "error": str(exc)}

    try:
        cand_info = audit_candidate_aprime(
            args.candidate,
            stock_boot=args.stock_backup if args.stock_backup and args.stock_backup.is_file() else None,
            manifest_path=args.manifest,
            expected_sha256=args.expected_candidate_sha256,
        )
        cand_slice_off = int(cand_info["slice_offset"])
        cand_slice_len = int(cand_info["slice_length"])
        report["candidate_sha256"] = cand_info["sha256"]
        report["candidate_bytes"] = cand_info["bytes"]
        report["candidate_slice_offset"] = cand_slice_off
        report["candidate_slice_length"] = cand_slice_len

        # 1. Stage Stage-2 8-core silent esp.img + inject ZIZ1SHOT + pinned-raw sync
        #    (or arm ONLY the 4 KiB ZIZ1SHOT block in-place on an already verified pre-synced esp.img
        #    so zero bulk USB ADB traffic warms dwc3 right before ABL Fastboot entry).
        pre_synced_esp: Path | None = getattr(args, "pre_synced_esp", None)
        if pre_synced_esp is not None:
            sync_mod = _esp_sync_mod()
            pre_vfat = sync_mod.preflight_local_esp_image(
                pre_synced_esp,
                strict_macho=True,
                allow_attended=False,
                env={},
            )
            esp_size = int(pre_vfat["size_bytes"])
            base_esp_sha = str(pre_vfat["sha256"]).lower()
            if esp_size != cand_slice_len:
                raise GateRefusedError(
                    f"pre-synced esp.img size {esp_size} != candidate [[block_slice]] length {cand_slice_len}"
                )
            with tempfile.TemporaryDirectory(prefix="zizhan-rehearse-bpb-") as td_bpb:
                probe_copy = Path(td_bpb) / "probe-head.bin"
                with pre_synced_esp.open("rb") as fh_src:
                    probe_copy.write_bytes(fh_src.read(16384))
                oneshot_info = esp_mod.inject_esp_oneshot_block(
                    probe_copy,
                    sequence=args.oneshot_sequence,
                )
                with probe_copy.open("rb") as fh_arm:
                    fh_arm.seek(esp_mod.ESP_ONESHOT_OFFSET_BYTES)
                    armed_block_bytes = fh_arm.read(esp_mod.ESP_ONESHOT_SIZE_BYTES)
            armed_block_sha = hashlib.sha256(armed_block_bytes).hexdigest()

            phys_off, phys_len = _inspect_pinned_esp_extent(
                remote_esp_path=args.remote_esp_path,
                userdata_dev=args.userdata_dev,
                pinalloc_bin=args.pinalloc_bin,
                adb_bin=args.adb_bin,
                serial=args.serial,
                use_su=use_su,
                timeout=30.0,
                run_cmd=run_cmd,
                env=work_env,
            )
            report["userdata_phys_offset_bytes"] = phys_off
            report["userdata_length_bytes"] = phys_len
            if phys_off != cand_slice_off or phys_len != cand_slice_len:
                raise OffsetDriftError(
                    f"SLICE_OFFSET_MISMATCH: remote pinned esp.img ({phys_off}, {phys_len}) != "
                    f"candidate [[block_slice]] ({cand_slice_off}, {cand_slice_len}); "
                    f"refused fastboot boot before arming ZIZ1SHOT"
                )
            if (phys_off % (1 << 20)) != 0 or (phys_len % (1 << 20)) != 0:
                raise RuntimeError(f"pre-synced esp.img extent ({phys_off}, {phys_len}) must be 1 MiB aligned")
            skip_mib = phys_off // (1 << 20)
            count_mib = phys_len // (1 << 20)
            whole_rb = _adb_shell_su(
                f"dd if={shlex.quote(args.userdata_dev)} bs=1048576 skip={skip_mib} count={count_mib} 2>/dev/null | sha256sum",
                adb_bin=args.adb_bin,
                serial=args.serial,
                use_su=use_su,
                timeout=90.0,
                run_cmd=run_cmd,
                env=work_env,
            )
            if whole_rb.returncode != 0:
                raise RuntimeError(
                    f"pre-synced esp.img on-device sha256sum failed (rc={whole_rb.returncode}): "
                    f"{(whole_rb.stderr or whole_rb.stdout or '').strip()}"
                )
            remote_base_sha = _extract_sha256_from_output(whole_rb.stdout)
            if remote_base_sha != base_esp_sha:
                raise RuntimeError(
                    f"PRE_SYNCED_ESP_HASH_MISMATCH: remote={remote_base_sha!r} != local={base_esp_sha!r}"
                )

            gz_b64 = base64.b64encode(gzip.compress(armed_block_bytes, compresslevel=9)).decode("ascii")
            seek_4k = (cand_slice_off + esp_mod.ESP_ONESHOT_OFFSET_BYTES) // 4096
            arm_cmd = (
                f"printf '%s' {shlex.quote(gz_b64)} | base64 -d | gzip -dc | "
                f"dd of={shlex.quote(args.userdata_dev)} bs=4096 seek={seek_4k} count=1 conv=notrunc,fsync 2>/dev/null"
            )
            arm_res = _adb_shell_su(
                arm_cmd,
                adb_bin=args.adb_bin,
                serial=args.serial,
                use_su=use_su,
                timeout=30.0,
                run_cmd=run_cmd,
                env=work_env,
            )
            if arm_res.returncode != 0:
                raise RuntimeError(
                    f"in-place 4 KiB ZIZ1SHOT arm failed (rc={arm_res.returncode}): "
                    f"{(arm_res.stderr or arm_res.stdout or '').strip()}"
                )
            oneshot_armed = True
            report["esp_stage"] = {
                "mode": "pre-synced-esp-4k-arm",
                "base_esp_sha256": base_esp_sha,
                "esp_size_bytes": esp_size,
                "oneshot_sequence": oneshot_info["sequence"],
                "oneshot_crc32": oneshot_info["crc32"],
                "armed_oneshot_sha256": armed_block_sha,
                "usb_payload_b64_bytes": len(gz_b64),
            }
            rb_armed = read_raw_oneshot_block_sha256(
                expected_phys_offset=cand_slice_off,
                remote_esp_path=args.remote_esp_path,
                userdata_dev=args.userdata_dev,
                pinalloc_bin=args.pinalloc_bin,
                adb_bin=args.adb_bin,
                serial=args.serial,
                use_su=use_su,
                timeout=30.0,
                run_cmd=run_cmd,
                env=work_env,
            )
            report["pre_boot_oneshot_readback"] = rb_armed
            if rb_armed["readback_sha256"] != armed_block_sha or rb_armed["all_zero"]:
                _best_effort_clear_oneshot("armed-readback-mismatch")
                raise RuntimeError(
                    f"pre-boot ZIZ1SHOT raw readback mismatch: got {rb_armed['readback_sha256']} != {armed_block_sha}"
                )
        else:
            with tempfile.TemporaryDirectory(prefix="zizhan-rehearse-esp-") as td:
                tmp_dir = Path(td)
                silent_payload = esp_mod.extract_candidate_payload(
                    args.silent_image,
                    tmp_dir,
                    stage2_boot_efi=args.stage2_boot_efi,
                    src_root=src_root,
                    label="silent-rehearsal",
                )
                silent_gate = esp_mod.validate_candidate_gate(
                    silent_payload,
                    allow_attended=False,
                    env={},
                )
                esp_img_path = tmp_dir / "esp.img"
                esp_info = esp_mod.stage_and_pack_esp(
                    silent_payload,
                    silent_gate,
                    esp_img_path,
                    tmp_dir / "stage-esp",
                    fat_size_mib=args.fat_size_mib,
                    timeout_s=args.stage2_timeout_s,
                    allow_small_adt=bool(args.allow_small_adt),
                )
                oneshot_info = esp_mod.inject_esp_oneshot_block(
                    esp_img_path,
                    sequence=args.oneshot_sequence,
                )
                with esp_img_path.open("rb") as fh:
                    fh.seek(esp_mod.ESP_ONESHOT_OFFSET_BYTES)
                    armed_block_bytes = fh.read(esp_mod.ESP_ONESHOT_SIZE_BYTES)
                armed_block_sha = hashlib.sha256(armed_block_bytes).hexdigest()

                vfat_after = esp_mod._esp_stage().verify_fat32_esp_image(
                    esp_img_path,
                    strict_macho=True,
                    check_unattended=True,
                    require_explicit_dry_flags=True,
                    allow_attended=False,
                )
                esp_sha = vfat_after["sha256"]
                esp_size = vfat_after["size_bytes"]
                report["esp_stage"] = {
                    "esp_sha256": esp_sha,
                    "esp_size_bytes": esp_size,
                    "oneshot_sequence": oneshot_info["sequence"],
                    "oneshot_crc32": oneshot_info["crc32"],
                    "armed_oneshot_sha256": armed_block_sha,
                }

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
                sync_res = run_cmd(sync_cmd, timeout=args.sync_timeout_s, env=work_env)
                if sync_res.returncode != 0:
                    raise RuntimeError(
                        f"esp-sync pinned-raw failed (rc={sync_res.returncode}): "
                        f"{(sync_res.stderr or sync_res.stdout or '').strip()}"
                    )
                sync_doc = _parse_json_stdout(sync_res.stdout, "esp-sync pinned-raw")
                # Validate sync integrity first (without expected_phys_offset so we can mark oneshot_armed and clear on drift)
                phys_off, phys_len = esp_mod.validate_sync_result(
                    sync_doc,
                    expected_esp_sha256=esp_sha,
                    expected_esp_size_bytes=esp_size,
                    expected_phys_offset=None,
                )
                oneshot_armed = True
                report["userdata_phys_offset_bytes"] = phys_off
                report["userdata_length_bytes"] = phys_len

                # Strictly verify slice offset & length match candidate image BEFORE touching Fastboot!
                if phys_off != cand_slice_off or phys_len != cand_slice_len:
                    _best_effort_clear_oneshot("offset-drift")
                    raise OffsetDriftError(
                        f"SLICE_OFFSET_MISMATCH: remote pinned esp.img ({phys_off}, {phys_len}) != "
                        f"candidate [[block_slice]] ({cand_slice_off}, {cand_slice_len}); "
                        f"cleared ZIZ1SHOT and refused fastboot boot"
                    )

                # Read back raw userdata [4096, 8192) to confirm ZIZ1SHOT landed on flash
                rb_armed = read_raw_oneshot_block_sha256(
                    expected_phys_offset=cand_slice_off,
                    remote_esp_path=args.remote_esp_path,
                    userdata_dev=args.userdata_dev,
                    pinalloc_bin=args.pinalloc_bin,
                    adb_bin=args.adb_bin,
                    serial=args.serial,
                    use_su=use_su,
                    timeout=30.0,
                    run_cmd=run_cmd,
                    env=work_env,
                )
                report["pre_boot_oneshot_readback"] = rb_armed
                if rb_armed["readback_sha256"] != armed_block_sha or rb_armed["all_zero"]:
                    _best_effort_clear_oneshot("armed-readback-mismatch")
                    raise RuntimeError(
                        f"pre-boot ZIZ1SHOT raw readback mismatch: got {rb_armed['readback_sha256']} != {armed_block_sha}"
                    )

        # 2. Single-shot controlled usb-attach + pure-RAM `fastboot boot` (ZERO retries, ZERO flash)
        run_cmd(["bash", str(USBKICK_SCRIPT), "remember"], timeout=15.0, env=work_env)
        ua_cmd = [
            sys.executable,
            str(USB_ATTACH_SCRIPT),
            "--enter",
            "--pre-reset-dwc3",
            "--require-usb-adb",
        ]
        ua_res = run_cmd(ua_cmd, timeout=240.0, env=work_env)
        ua_out = ((ua_res.stdout or "") + "\n" + (ua_res.stderr or "")).strip()
        report["usb_attach_rc"] = ua_res.returncode
        report["usb_attach_out"] = ua_out[-800:]
        if ua_res.returncode != 0:
            report["status"] = "NO_FASTBOOT"
            report["no_retry_aborted"] = True
            # Best-effort wait briefly for Android fallback and clear ZIZ1SHOT so next reboot doesn't enter iPadOS
            if args.clear_on_no_fastboot_wait_s > 0:
                wa_res = run_cmd(
                    [
                        sys.executable,
                        str(WAIT_ANDROID_SCRIPT),
                        "--adb", args.adb_bin,
                        "--timeout", str(args.clear_on_no_fastboot_wait_s),
                    ],
                    timeout=args.clear_on_no_fastboot_wait_s + 20.0,
                    env=work_env,
                )
                report["no_fastboot_wait_android_rc"] = wa_res.returncode
                if wa_res.returncode == 0:
                    _best_effort_clear_oneshot("no-fastboot")
            report["reason"] = f"usb-attach failed (rc={ua_res.returncode}); zero-retry abort, no receipt written"
            report["finished_at"] = _now_utc_iso()
            atomic_write_json(out_dir / "rehearsal-report.json", report)
            return RC_ERR, report

        fb_res = run_ram_boot_fastboot(
            ["boot", str(args.candidate)],
            fastboot_bin=args.fastboot_bin,
            serial=args.serial,
            timeout=60.0,
            run_cmd=run_cmd,
            env=work_env,
        )
        fb_out = ((fb_res.stdout or "") + "\n" + (fb_res.stderr or "")).strip()
        report["fastboot_boot_rc"] = fb_res.returncode
        report["fastboot_boot_out"] = fb_out[-400:]
        if fb_res.returncode != 0:
            report["status"] = "FASTBOOT_BOOT_FAILED"
            report["no_retry_aborted"] = True
            report["reason"] = f"fastboot boot failed (rc={fb_res.returncode}): {fb_out}"
            report["finished_at"] = _now_utc_iso()
            atomic_write_json(out_dir / "rehearsal-report.json", report)
            return RC_ERR, report

        # 3. Wait for iPadOS :8089, run health + klog-doctor (0 redlines), then `zctl reboot android` (no ABL)
        wb_cmd = [sys.executable, str(ZCTL_SCRIPT)]
        if args.debugd_host:
            wb_cmd.extend(["--host", args.debugd_host])
        wb_cmd.extend(["wait-boot", "--wait-timeout", str(args.wait_boot_timeout_s), "--json"])
        t_boot0 = clock()
        wb_res = run_cmd(wb_cmd, timeout=args.wait_boot_timeout_s + 30.0, env=work_env)
        report["dt_to_debugd_s"] = round(clock() - t_boot0, 3)
        if wb_res.returncode != 0:
            raise RuntimeError(
                f"zctl.py wait-boot failed (rc={wb_res.returncode}): {(wb_res.stderr or wb_res.stdout).strip()}"
            )
        wb_doc = _parse_json_stdout(wb_res.stdout, "zctl wait-boot")
        if wb_doc.get("ok") is not True:
            raise RuntimeError(f"zctl.py wait-boot returned ok!=True: {wb_doc!r}")
        live_host = str(wb_doc.get("host") or args.debugd_host or "")
        report["debugd_host_ready"] = bool(live_host)

        zctl_base = [sys.executable, str(ZCTL_SCRIPT)]
        if live_host:
            zctl_base.extend(["--host", live_host])
        hl_res = run_cmd([*zctl_base, "health"], timeout=30.0, env=work_env)
        report["health_rc"] = hl_res.returncode
        report["health_out"] = (hl_res.stdout or "")[-600:]

        kl_res = run_cmd([*zctl_base, "log", "--since", "0"], timeout=45.0, env=work_env)
        klog_text = kl_res.stdout or ""
        _atomic_write_text(out_dir / "rehearsal-klog.txt", klog_text)
        report["klog_bytes"] = len(klog_text)

        doctor_rep = _doctor_mod().analyze_klog(
            klog_text.encode("latin-1", errors="replace"),
            label="m4-bootb-rehearse-ram",
        )
        atomic_write_json(out_dir / "rehearsal-doctor.json", doctor_rep)
        doc_verdict, redline_hits = _count_klog_doctor_redlines(doctor_rep)
        report["klog_doctor_verdict"] = doc_verdict
        report["redline_hits"] = redline_hits

        # Return to stock Android via `zctl reboot android` (10s active boot_b menu, ZERO ABL Fastboot)
        rb_res = run_cmd([*zctl_base, "reboot", "android"], timeout=25.0, env=work_env)
        report["return_reboot_rc"] = rb_res.returncode
        if rb_res.returncode != 0:
            raise RuntimeError(
                f"zctl.py reboot android failed (rc={rb_res.returncode}): {(rb_res.stderr or rb_res.stdout).strip()}"
            )
        wa_res = run_cmd(
            [
                sys.executable,
                str(WAIT_ANDROID_SCRIPT),
                "--adb", args.adb_bin,
                "--timeout", str(args.wait_android_timeout_s),
                "--menu-grace-s", str(args.menu_grace_s),
            ],
            timeout=args.wait_android_timeout_s + args.menu_grace_s + 30.0,
            env=work_env,
        )
        report["return_wait_android_rc"] = wa_res.returncode
        if wa_res.returncode != 0:
            raise RuntimeError(
                f"wait-android.py failed after zctl reboot android (rc={wa_res.returncode}): "
                f"{(wa_res.stderr or wa_res.stdout).strip()}"
            )

        # 4. Verify Stage-1 ZizhanSliceChain.efi cleared all 4096 B of [4096, 8192) to 0x00 BEFORE jump
        rb_post = read_raw_oneshot_block_sha256(
            expected_phys_offset=cand_slice_off,
            remote_esp_path=args.remote_esp_path,
            userdata_dev=args.userdata_dev,
            pinalloc_bin=args.pinalloc_bin,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            timeout=30.0,
            run_cmd=run_cmd,
            env=work_env,
        )
        report["post_return_oneshot_readback"] = rb_post
        if not rb_post["all_zero"]:
            # Protect phone immediately by clearing leftover ZIZ1SHOT, but FAIL rehearsal!
            _best_effort_clear_oneshot("post-return-not-cleared")
            raise RuntimeError(
                f"CLEAR_BEFORE_JUMP_FAILED: [4096, 8192) was NOT zeroed by Stage-1 "
                f"(readback_sha256={rb_post['readback_sha256']} != {rb_post['zero_4k_sha256']})"
            )
        oneshot_armed = False

        if hl_res.returncode != 0:
            raise RuntimeError(f"zctl health failed during RAM rehearsal (rc={hl_res.returncode})")
        if doc_verdict != "PASS" or redline_hits != 0:
            raise RuntimeError(
                f"klog-doctor failed during RAM rehearsal: verdict={doc_verdict!r}, redline_hits={redline_hits}"
            )

        finished_at = _now_utc_iso()
        receipt = {
            "schema": REHEARSAL_RECEIPT_SCHEMA,
            "rehearsal_verdict": "PASS",
            "candidate_sha256": cand_info["sha256"],
            "candidate_bytes": cand_info["bytes"],
            "slice_offset": cand_slice_off,
            "slice_length": cand_slice_len,
            "oneshot_cleared_verified": True,
            "oneshot_readback_sha256": rb_post["readback_sha256"],
            "health_rc": hl_res.returncode,
            "klog_doctor_verdict": doc_verdict,
            "redline_hits": redline_hits,
            "zero_partition_write": True,
            "finished_at": finished_at,
        }
        receipt_path = out_dir / "rehearsal-receipt.json"
        atomic_write_json(receipt_path, receipt)

        report["status"] = "PASS"
        report["rehearsal_verdict"] = "PASS"
        report["oneshot_cleared_verified"] = True
        report["receipt_written"] = True
        report["receipt_path"] = str(receipt_path)
        report["finished_at"] = finished_at
        atomic_write_json(out_dir / "rehearsal-report.json", report)
        return RC_OK, report

    except OffsetDriftError as exc:
        report["status"] = "REFUSED_OFFSET_DRIFT"
        report["reason"] = str(exc)
        report["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "rehearsal-report.json", report)
        return RC_OFFSET_DRIFT, report
    except (GateRefusedError, esp_mod.GuardRefusedError) as exc:
        report["status"] = "REFUSED_GATE"
        report["reason"] = str(exc)
        report["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "rehearsal-report.json", report)
        return RC_GATE_REFUSED, report
    except (ValueError, PermissionError, OSError, RuntimeError, TimeoutError, subprocess.SubprocessError) as exc:
        report["status"] = "FAIL"
        report["reason"] = str(exc)
        report["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "rehearsal-report.json", report)
        return RC_ERR, report


def run_flash_fastbootd(
    args: argparse.Namespace,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    src_root = Path(args.zizhan_src) if getattr(args, "zizhan_src", None) else DEFAULT_SRC
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    work_env = dict(os.environ if env is None else env)
    work_env["ZIZHAN_SRC"] = str(src_root)
    use_su = not args.no_su

    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "action": "flash-fastbootd",
        "started_at": _now_utc_iso(),
        "finished_at": None,
        "status": "RUNNING",
        "flashed_partition": None,
        "rollback_performed": False,
    }

    try:
        # Hard Gate 1: explicit --authorize-boot-b-flash flag
        if not args.authorize_boot_b_flash:
            raise GateRefusedError(
                "AUTHORIZATION_REQUIRED: flash-fastbootd requires explicit --authorize-boot-b-flash"
            )

        # Hard Gate 2: offline audit of candidate image
        cand_info = audit_candidate_aprime(
            args.candidate,
            stock_boot=args.stock_backup if args.stock_backup and args.stock_backup.is_file() else None,
            manifest_path=args.manifest,
            expected_sha256=args.expected_candidate_sha256,
        )
        cand_sha = cand_info["sha256"]
        cand_slice_off = int(cand_info["slice_offset"])
        report["candidate_sha256"] = cand_sha
        report["candidate_slice_offset"] = cand_slice_off

        # Hard Gate 3: matching PASS rehearsal-receipt.json
        receipt_path = args.rehearsal_receipt or (out_dir / "rehearsal-receipt.json")
        receipt = validate_rehearsal_receipt(
            receipt_path,
            expected_candidate_sha256=cand_sha,
            expected_slice_offset=cand_slice_off,
        )
        report["rehearsal_receipt_verified"] = True
        report["rehearsal_receipt_path"] = str(receipt_path)
        report["rehearsal_finished_at"] = receipt.get("finished_at")

        # Step 1: Under stock Android, hash live boot_b, boot_a, recovery_b
        pre_boot_b_sha = _hash_android_partition(
            BOOT_B_BLOCK_DEV,
            exact_bytes=PARTITION_BYTES,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            run_cmd=run_cmd,
            env=work_env,
        )
        pre_boot_a_sha = _hash_android_partition(
            BOOT_A_BLOCK_DEV,
            exact_bytes=PARTITION_BYTES,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            run_cmd=run_cmd,
            env=work_env,
        )
        pre_recovery_b_sha = _hash_android_partition(
            RECOVERY_B_BLOCK_DEV,
            exact_bytes=None,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            run_cmd=run_cmd,
            env=work_env,
        )
        report["pre_flash_hashes"] = {
            "boot_b": pre_boot_b_sha,
            "boot_a": pre_boot_a_sha,
            "recovery_b": pre_recovery_b_sha,
        }

        if args.expected_recovery_b_sha256 and pre_recovery_b_sha != args.expected_recovery_b_sha256.lower():
            raise GateRefusedError(
                f"RECOVERY_B_HASH_MISMATCH: live recovery_b={pre_recovery_b_sha} != "
                f"expected={args.expected_recovery_b_sha256}; refusing flash"
            )

        known_backups: dict[str, Path] = {}
        if args.m3_backup and args.m3_backup.is_file():
            known_backups[args.expected_m3_sha256.lower()] = args.m3_backup
        if args.stock_backup and args.stock_backup.is_file():
            known_backups[args.expected_stock_sha256.lower()] = args.stock_backup

        rollback_img: Path | None = known_backups.get(pre_boot_b_sha)
        if rollback_img is not None:
            # Verify local rollback backup matches live phone hash
            if sha256_file(rollback_img).lower() != pre_boot_b_sha:
                rollback_img = None

        if rollback_img is None or args.always_export_boot_b:
            export_path = out_dir / "pre-flash-boot_b.backup.img"
            exp_info = _export_android_boot_b(
                export_path,
                pre_boot_b_sha,
                adb_bin=args.adb_bin,
                serial=args.serial,
                use_su=use_su,
                run_cmd=run_cmd,
                env=work_env,
            )
            report["exported_boot_b_backup"] = exp_info
            rollback_img = export_path
        else:
            report["matched_local_backup"] = {"path": str(rollback_img), "sha256": pre_boot_b_sha}

        # Step 2: Enter 0s-cooldown Linux userspace fastbootd and verify is-userspace == yes, product == zizhan, current-slot == b
        fbd_info = _enter_and_verify_fastbootd(
            adb_bin=args.adb_bin,
            fastboot_bin=args.fastboot_bin,
            serial=args.serial,
            wait_timeout_s=args.fastbootd_timeout_s,
            poll_interval_s=args.poll_interval_s,
            run_cmd=run_cmd,
            clock=clock,
            sleep=sleep,
            env=work_env,
        )
        report["fastbootd"] = fbd_info

        # Step 3: ONLY `flash boot_b`, `set_active b`, and `reboot`
        fl_res = run_guarded_flash_fastboot(
            ["flash", ALLOWED_FLASH_PARTITION, str(args.candidate)],
            fastboot_bin=args.fastboot_bin,
            serial=args.serial,
            timeout=120.0,
            run_cmd=run_cmd,
            env=work_env,
        )
        report["flash_boot_b_rc"] = fl_res.returncode
        report["flash_boot_b_out"] = ((fl_res.stdout or "") + "\n" + (fl_res.stderr or "")).strip()[-600:]
        if fl_res.returncode != 0:
            raise RuntimeError(f"fastboot flash boot_b failed (rc={fl_res.returncode}): {report['flash_boot_b_out']}")
        report["flashed_partition"] = ALLOWED_FLASH_PARTITION

        sa_res = run_guarded_flash_fastboot(
            ["set_active", EXPECTED_SLOT],
            fastboot_bin=args.fastboot_bin,
            serial=args.serial,
            timeout=20.0,
            run_cmd=run_cmd,
            env=work_env,
        )
        report["set_active_rc"] = sa_res.returncode
        if sa_res.returncode != 0:
            raise RuntimeError(f"fastboot set_active b failed (rc={sa_res.returncode}): {(sa_res.stderr or sa_res.stdout).strip()}")

        rb_res = run_guarded_flash_fastboot(
            ["reboot"],
            fastboot_bin=args.fastboot_bin,
            serial=args.serial,
            timeout=20.0,
            run_cmd=run_cmd,
            env=work_env,
        )
        report["fastboot_reboot_rc"] = rb_res.returncode
        if rb_res.returncode != 0:
            raise RuntimeError(f"fastboot reboot failed (rc={rb_res.returncode}): {(rb_res.stderr or rb_res.stdout).strip()}")

        # Wait for stock Android return
        wa_res = run_cmd(
            [
                sys.executable,
                str(WAIT_ANDROID_SCRIPT),
                "--adb", args.adb_bin,
                "--timeout", str(args.wait_android_timeout_s),
                "--menu-grace-s", str(args.menu_grace_s),
            ],
            timeout=args.wait_android_timeout_s + args.menu_grace_s + 30.0,
            env=work_env,
        )
        report["post_flash_wait_android_rc"] = wa_res.returncode
        if wa_res.returncode != 0:
            raise RuntimeError(
                f"wait-android.py failed after fastbootd flash (rc={wa_res.returncode}): "
                f"{(wa_res.stderr or wa_res.stdout).strip()}"
            )

        # Step 4: Full 201,326,592 B readback SHA-256 verification of boot_b + unchanged boot_a & recovery_b
        post_boot_b_sha = _hash_android_partition(
            BOOT_B_BLOCK_DEV,
            exact_bytes=PARTITION_BYTES,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            run_cmd=run_cmd,
            env=work_env,
        )
        post_boot_a_sha = _hash_android_partition(
            BOOT_A_BLOCK_DEV,
            exact_bytes=PARTITION_BYTES,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            run_cmd=run_cmd,
            env=work_env,
        )
        post_recovery_b_sha = _hash_android_partition(
            RECOVERY_B_BLOCK_DEV,
            exact_bytes=None,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            run_cmd=run_cmd,
            env=work_env,
        )
        report["post_flash_hashes"] = {
            "boot_b": post_boot_b_sha,
            "boot_a": post_boot_a_sha,
            "recovery_b": post_recovery_b_sha,
        }

        if post_boot_a_sha != pre_boot_a_sha:
            raise RuntimeError(f"BOOT_A_MODIFIED_UNEXPECTEDLY: {post_boot_a_sha} != {pre_boot_a_sha}")
        if post_recovery_b_sha != pre_recovery_b_sha:
            raise RuntimeError(f"RECOVERY_B_MODIFIED_UNEXPECTEDLY: {post_recovery_b_sha} != {pre_recovery_b_sha}")

        if post_boot_b_sha != cand_sha:
            mismatch_msg = f"POST_FLASH_BOOT_B_SHA256_MISMATCH: actual={post_boot_b_sha} != candidate={cand_sha}"
            if (not args.no_auto_rollback) and rollback_img is not None and rollback_img.is_file():
                rb_fbd = _enter_and_verify_fastbootd(
                    adb_bin=args.adb_bin,
                    fastboot_bin=args.fastboot_bin,
                    serial=args.serial,
                    wait_timeout_s=args.fastbootd_timeout_s,
                    poll_interval_s=args.poll_interval_s,
                    run_cmd=run_cmd,
                    clock=clock,
                    sleep=sleep,
                    env=work_env,
                )
                rb_fl = run_guarded_flash_fastboot(
                    ["flash", ALLOWED_FLASH_PARTITION, str(rollback_img)],
                    fastboot_bin=args.fastboot_bin,
                    serial=args.serial,
                    timeout=120.0,
                    run_cmd=run_cmd,
                    env=work_env,
                )
                rb_sa = run_guarded_flash_fastboot(
                    ["set_active", EXPECTED_SLOT],
                    fastboot_bin=args.fastboot_bin,
                    serial=args.serial,
                    timeout=20.0,
                    run_cmd=run_cmd,
                    env=work_env,
                )
                rb_boot = run_guarded_flash_fastboot(
                    ["reboot"],
                    fastboot_bin=args.fastboot_bin,
                    serial=args.serial,
                    timeout=20.0,
                    run_cmd=run_cmd,
                    env=work_env,
                )
                rb_wa = run_cmd(
                    [
                        sys.executable,
                        str(WAIT_ANDROID_SCRIPT),
                        "--adb", args.adb_bin,
                        "--timeout", str(args.wait_android_timeout_s),
                        "--menu-grace-s", str(args.menu_grace_s),
                    ],
                    timeout=args.wait_android_timeout_s + args.menu_grace_s + 30.0,
                    env=work_env,
                )
                rb_verify_sha = _hash_android_partition(
                    BOOT_B_BLOCK_DEV,
                    exact_bytes=PARTITION_BYTES,
                    adb_bin=args.adb_bin,
                    serial=args.serial,
                    use_su=use_su,
                    run_cmd=run_cmd,
                    env=work_env,
                ) if rb_wa.returncode == 0 else None
                report["rollback_performed"] = True
                report["rollback"] = {
                    "rollback_image": str(rollback_img),
                    "fastbootd": rb_fbd,
                    "flash_rc": rb_fl.returncode,
                    "set_active_rc": rb_sa.returncode,
                    "reboot_rc": rb_boot.returncode,
                    "wait_android_rc": rb_wa.returncode,
                    "verified_boot_b_sha256": rb_verify_sha,
                    "restored_ok": rb_verify_sha == pre_boot_b_sha,
                }
            raise RuntimeError(mismatch_msg)

        report["status"] = "PASS"
        report["boot_b_readback_verified"] = True
        report["boot_a_unchanged_verified"] = True
        report["recovery_b_unchanged_verified"] = True
        report["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "flash-report.json", report)
        return RC_OK, report

    except GateRefusedError as exc:
        report["status"] = "REFUSED_GATE"
        report["reason"] = str(exc)
        report["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "flash-report.json", report)
        return RC_GATE_REFUSED, report
    except (ValueError, PermissionError, OSError, RuntimeError, TimeoutError, subprocess.SubprocessError) as exc:
        report["status"] = "FAIL"
        report["reason"] = str(exc)
        report["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "flash-report.json", report)
        return RC_ERR, report


def run_verify_post_flash(
    args: argparse.Namespace,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    clock: Callable[[], float] = time.monotonic,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    src_root = Path(args.zizhan_src) if getattr(args, "zizhan_src", None) else DEFAULT_SRC
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    work_env = dict(os.environ if env is None else env)
    work_env["ZIZHAN_SRC"] = str(src_root)
    use_su = not args.no_su

    summary: dict[str, Any] = {
        "schema": ROLLOUT_SUMMARY_SCHEMA,
        "action": "verify-post-flash",
        "started_at": _now_utc_iso(),
        "finished_at": None,
        "verdict": "FAIL",
        "zero_abl_fastboot": True,
        "steps": {},
    }

    try:
        expected_slice_off = args.expected_phys_offset
        if expected_slice_off is None and args.candidate and args.candidate.is_file():
            cand_info = audit_candidate_aprime(
                args.candidate,
                stock_boot=args.stock_backup if args.stock_backup and args.stock_backup.is_file() else None,
                manifest_path=args.manifest,
                expected_sha256=args.expected_candidate_sha256,
            )
            expected_slice_off = int(cand_info["slice_offset"])
            summary["candidate_sha256"] = cand_info["sha256"]
            summary["expected_phys_offset_bytes"] = expected_slice_off

        # Step 1: Verify [4096, 8192) all-zero -> lan-rescue.py reboot -> 10s menu auto-boots stock Android
        rb_pre = read_raw_oneshot_block_sha256(
            expected_phys_offset=expected_slice_off,
            remote_esp_path=args.remote_esp_path,
            userdata_dev=args.userdata_dev,
            pinalloc_bin=args.pinalloc_bin,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            timeout=30.0,
            run_cmd=run_cmd,
            env=work_env,
        )
        if not rb_pre["all_zero"]:
            raise RuntimeError(
                f"Step 1 refused: esp.img [4096, 8192) is NOT all-zero before default-Android reboot "
                f"(sha256={rb_pre['readback_sha256']})"
            )

        t1_start = clock()
        lan_rb_cmd = [sys.executable, str(LAN_RESCUE_SCRIPT)]
        if args.lan_host:
            lan_rb_cmd.extend(["--host", args.lan_host])
        lan_rb_cmd.append("reboot")
        lan_rb_res = run_cmd(lan_rb_cmd, timeout=30.0, env=work_env)
        if lan_rb_res.returncode != 0:
            raise RuntimeError(
                f"Step 1 lan-rescue.py reboot failed (rc={lan_rb_res.returncode}): "
                f"{(lan_rb_res.stderr or lan_rb_res.stdout).strip()}"
            )

        wa1_res = run_cmd(
            [
                sys.executable,
                str(WAIT_ANDROID_SCRIPT),
                "--adb", args.adb_bin,
                "--timeout", str(args.wait_android_timeout_s),
                "--menu-grace-s", str(args.menu_grace_s),
                "--max-uptime", str(args.step1_max_uptime_s),
            ],
            timeout=args.wait_android_timeout_s + args.menu_grace_s + 30.0,
            env=work_env,
        )
        step1_elapsed = round(clock() - t1_start, 3)
        if wa1_res.returncode != 0:
            raise RuntimeError(
                f"Step 1 wait-android.py failed (rc={wa1_res.returncode}): {(wa1_res.stderr or wa1_res.stdout).strip()}"
            )

        lan_st_cmd = [sys.executable, str(LAN_RESCUE_SCRIPT)]
        if args.lan_host:
            lan_st_cmd.extend(["--host", args.lan_host])
        lan_st_cmd.append("status")
        lan_st_res = run_cmd(lan_st_cmd, timeout=20.0, env=work_env)
        if lan_st_res.returncode != 0:
            raise RuntimeError(
                f"Step 1 lan-rescue.py status failed (rc={lan_st_res.returncode}): "
                f"{(lan_st_res.stderr or lan_st_res.stdout).strip()}"
            )
        st_doc = _parse_json_stdout(lan_st_res.stdout, "lan-rescue status")
        st_obj = st_doc.get("status") if isinstance(st_doc.get("status"), dict) else st_doc
        uptime_s = int(st_obj.get("uptime_s", 999999))
        adb_ok1, adb_seen1 = _check_adb_device_online(
            adb_bin=args.adb_bin, serial=args.serial, run_cmd=run_cmd, env=work_env
        )
        step1_ok = (
            uptime_s < args.step1_max_uptime_s
            and adb_ok1
            and args.step1_min_s <= step1_elapsed <= args.step1_max_s
        )
        summary["steps"]["step1_default_android_10s_menu"] = {
            "ok": step1_ok,
            "pre_oneshot_all_zero": True,
            "elapsed_s": step1_elapsed,
            "window_s": [args.step1_min_s, args.step1_max_s],
            "android_uptime_s": uptime_s,
            "adb_online": adb_ok1,
            "adb_seen": adb_seen1,
        }
        if not step1_ok:
            raise RuntimeError(
                f"Step 1 failed: elapsed={step1_elapsed}s (expected [{args.step1_min_s}, {args.step1_max_s}]), "
                f"uptime_s={uptime_s} (< {args.step1_max_uptime_s}), adb_online={adb_ok1}"
            )

        # Step 2: `esp-oneshot` auto-boot into silent 8-core iPadOS :8089 + klog-doctor 0 redlines
        step2_dir = out_dir / "step2-esp-boot"
        eb_cmd = [
            sys.executable,
            str(ESP_BOOT_SCRIPT),
            "boot",
            "--image", str(args.silent_image),
            "--trigger-mode", "esp-oneshot",
            "--out", str(step2_dir),
            "--adb-bin", args.adb_bin,
            "--wait-boot-timeout-s", str(args.wait_boot_timeout_s),
        ]
        if expected_slice_off is not None:
            eb_cmd.extend(["--expected-phys-offset", str(expected_slice_off)])
        if args.serial:
            eb_cmd.extend(["-s", args.serial])
        if args.no_su:
            eb_cmd.append("--no-su")
        if args.lan_host:
            eb_cmd.extend(["--lan-host", args.lan_host])
        if args.debugd_host:
            eb_cmd.extend(["--debugd-host", args.debugd_host])
        if args.stage2_boot_efi:
            eb_cmd.extend(["--stage2-boot-efi", str(args.stage2_boot_efi)])

        t2_start = clock()
        eb_res = run_cmd(eb_cmd, timeout=args.wait_boot_timeout_s + 360.0, env=work_env)
        step2_boot_s = round(clock() - t2_start, 3)
        if eb_res.returncode != 0:
            raise RuntimeError(
                f"Step 2 esp-boot.py boot failed (rc={eb_res.returncode}): "
                f"{(eb_res.stderr or eb_res.stdout).strip()[-400:]}"
            )
        eb_doc = _parse_json_stdout(eb_res.stdout, "esp-boot boot")
        live_host = str(eb_doc.get("debugd_host") or args.debugd_host or "")

        zctl_base = [sys.executable, str(ZCTL_SCRIPT)]
        if live_host:
            zctl_base.extend(["--host", live_host])
        hl_res = run_cmd([*zctl_base, "health"], timeout=30.0, env=work_env)
        kl_res = run_cmd([*zctl_base, "log", "--since", "0"], timeout=45.0, env=work_env)
        klog_text = kl_res.stdout or ""
        _atomic_write_text(out_dir / "step2-klog.txt", klog_text)

        doctor_rep = _doctor_mod().analyze_klog(
            klog_text.encode("latin-1", errors="replace"),
            label="m4-bootb-verify-post-flash-step2",
        )
        atomic_write_json(out_dir / "step2-doctor.json", doctor_rep)
        doc_verdict, redline_hits = _count_klog_doctor_redlines(doctor_rep)
        step2_ok = (hl_res.returncode == 0) and (doc_verdict == "PASS") and (redline_hits == 0)
        summary["steps"]["step2_esp_oneshot_ipados"] = {
            "ok": step2_ok,
            "boot_elapsed_s": step2_boot_s,
            "esp_boot_status": eb_doc.get("status"),
            "zero_abl_fastboot": eb_doc.get("zero_abl_fastboot"),
            "health_rc": hl_res.returncode,
            "klog_bytes": len(klog_text),
            "klog_doctor_verdict": doc_verdict,
            "redline_hits": redline_hits,
        }
        if not step2_ok:
            raise RuntimeError(
                f"Step 2 failed: health_rc={hl_res.returncode}, doctor_verdict={doc_verdict!r}, redline_hits={redline_hits}"
            )

        # Step 3: `esp-boot.py return-android` (zctl reboot android) -> stock Android + [4096, 8192) all-zero
        step3_dir = out_dir / "step3-esp-return"
        ret_cmd = [
            sys.executable,
            str(ESP_BOOT_SCRIPT),
            "return-android",
            "--out", str(step3_dir),
            "--adb-bin", args.adb_bin,
            "--wait-android-timeout-s", str(args.wait_android_timeout_s),
            "--menu-grace-s", str(args.menu_grace_s),
        ]
        if live_host:
            ret_cmd.extend(["--debugd-host", live_host])
        if args.lan_host:
            ret_cmd.extend(["--probe-host", args.lan_host])
        t3_start = clock()
        ret_res = run_cmd(ret_cmd, timeout=args.wait_android_timeout_s + args.menu_grace_s + 60.0, env=work_env)
        step3_elapsed = round(clock() - t3_start, 3)
        if ret_res.returncode != 0:
            raise RuntimeError(
                f"Step 3 esp-boot.py return-android failed (rc={ret_res.returncode}): "
                f"{(ret_res.stderr or ret_res.stdout).strip()[-400:]}"
            )
        ret_doc = _parse_json_stdout(ret_res.stdout, "esp-boot return-android")
        rb_post = read_raw_oneshot_block_sha256(
            expected_phys_offset=expected_slice_off,
            remote_esp_path=args.remote_esp_path,
            userdata_dev=args.userdata_dev,
            pinalloc_bin=args.pinalloc_bin,
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=use_su,
            timeout=30.0,
            run_cmd=run_cmd,
            env=work_env,
        )
        adb_ok3, _ = _check_adb_device_online(
            adb_bin=args.adb_bin, serial=args.serial, run_cmd=run_cmd, env=work_env
        )
        step3_ok = bool(ret_doc.get("status") == "PASS" and rb_post["all_zero"] and adb_ok3)
        summary["steps"]["step3_zctl_return_android"] = {
            "ok": step3_ok,
            "return_elapsed_s": step3_elapsed,
            "esp_return_status": ret_doc.get("status"),
            "zero_abl_return": ret_doc.get("zero_abl_return"),
            "post_oneshot_all_zero": rb_post["all_zero"],
            "post_oneshot_readback_sha256": rb_post["readback_sha256"],
            "adb_online": adb_ok3,
        }
        if not step3_ok:
            raise RuntimeError(
                f"Step 3 failed: esp_return_status={ret_doc.get('status')!r}, "
                f"post_oneshot_all_zero={rb_post['all_zero']}, adb_online={adb_ok3}"
            )

        summary["verdict"] = "PASS"
        summary["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "rollout-summary.json", summary)
        return RC_OK, summary

    except OffsetDriftError as exc:
        summary["verdict"] = "FAIL"
        summary["reason"] = str(exc)
        summary["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "rollout-summary.json", summary)
        return RC_OFFSET_DRIFT, summary
    except (GateRefusedError, ValueError, OSError, RuntimeError, TimeoutError, subprocess.SubprocessError) as exc:
        summary["verdict"] = "FAIL"
        summary["reason"] = str(exc)
        summary["finished_at"] = _now_utc_iso()
        atomic_write_json(out_dir / "rollout-summary.json", summary)
        return RC_ERR, summary


def _parse_int_arg(raw: str) -> int:
    try:
        return int(raw, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {raw!r}") from exc


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    zsrc = src or DEFAULT_SRC
    default_cand = zsrc / DEFAULT_CANDIDATE_REL
    default_stock = zsrc / DEFAULT_STOCK_BACKUP_REL
    default_m3 = zsrc / DEFAULT_M3_BACKUP_REL
    default_silent = zsrc / DEFAULT_SILENT_IMG_REL

    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def _add_common_paths(p: argparse.ArgumentParser, *, out_required: bool = False) -> None:
        p.add_argument("--candidate", type=Path, default=default_cand, help="192 MiB M4 aprime candidate image")
        p.add_argument("--manifest", type=Path, default=None, help="Optional explicit candidate manifest JSON")
        p.add_argument("--stock-backup", type=Path, default=default_stock, help="Stock Android boot_b rollback backup")
        p.add_argument("--m3-backup", type=Path, default=default_m3, help="Active M3 boot_b rollback backup")
        p.add_argument("--silent-image", type=Path, default=default_silent, help="8-core silent pong-xnu-initial.img")
        p.add_argument("--stage2-boot-efi", type=Path, default=None, help="Optional Stage-2 BOOTAA64.EFI")
        p.add_argument("--expected-candidate-sha256", default=None, help="Optional expected candidate SHA-256")
        p.add_argument("--expected-stock-sha256", default=EXPECTED_STOCK_BOOT_B_SHA256)
        p.add_argument("--expected-m3-sha256", default=EXPECTED_M3_BOOT_B_SHA256)
        p.add_argument("--zizhan-src", type=Path, default=None, help="Override $ZIZHAN_SRC root")
        if out_required:
            p.add_argument("--out", type=Path, required=True, help="Output directory for reports/receipts")
        else:
            p.add_argument("--out", type=Path, default=None, help="Optional output directory for reports")

    def _add_device_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--adb-bin", default="adb")
        p.add_argument("--fastboot-bin", default="fastboot")
        p.add_argument("-s", "--serial", default=None)
        p.add_argument("--no-su", action="store_true")
        p.add_argument("--remote-esp-path", default=DEFAULT_REMOTE_ESP_PATH)
        p.add_argument("--userdata-dev", default=DEFAULT_USERDATA_DEV)
        p.add_argument("--pinalloc-bin", default=DEFAULT_PINALLOC_BIN)

    p_pre = sub.add_parser("preflight", help="100% read-only offline verification of candidate, backups, and silent image")
    _add_common_paths(p_pre, out_required=False)

    p_reh = sub.add_parser("rehearse-ram", help="Pure-RAM fastboot boot rehearsal + Clear-Before-Jump receipt")
    _add_common_paths(p_reh, out_required=True)
    _add_device_args(p_reh)
    p_reh.add_argument("--fat-size-mib", type=int, default=256)
    p_reh.add_argument("--stage2-timeout-s", type=int, default=1)
    p_reh.add_argument("--oneshot-sequence", type=_parse_int_arg, default=None)
    p_reh.add_argument("--sync-timeout-s", type=float, default=300.0)
    p_reh.add_argument("--wait-boot-timeout-s", type=float, default=120.0)
    p_reh.add_argument("--wait-android-timeout-s", type=float, default=150.0)
    p_reh.add_argument("--menu-grace-s", type=float, default=15.0)
    p_reh.add_argument("--clear-on-no-fastboot-wait-s", type=float, default=90.0)
    p_reh.add_argument("--debugd-host", default=None)
    p_reh.add_argument(
        "--pre-synced-esp",
        type=Path,
        default=None,
        help="Optional pre-synced Stage-2 esp.img: verifies remote hash and arms ONLY 4 KiB ZIZ1SHOT (zero bulk USB transfer)",
    )
    p_reh.add_argument("--allow-small-adt", action="store_true", help="Test-only: allow synthetic small ADT")

    p_fl = sub.add_parser("flash-fastbootd", help="Gated userspace fastbootd flash of boot_b ONLY + full readback")
    _add_common_paths(p_fl, out_required=True)
    _add_device_args(p_fl)
    p_fl.add_argument("--rehearsal-receipt", type=Path, default=None, help="Path to rehearsal-receipt.json (PASS)")
    p_fl.add_argument("--authorize-boot-b-flash", action="store_true", help="Mandatory explicit authorization flag")
    p_fl.add_argument("--expected-recovery-b-sha256", default=EXPECTED_RECOVERY_B_SHA256)
    p_fl.add_argument("--always-export-boot-b", action="store_true", help="Always export live boot_b before flashing")
    p_fl.add_argument("--no-auto-rollback", action="store_true", help="Disable automatic fastbootd rollback on mismatch")
    p_fl.add_argument("--fastbootd-timeout-s", type=float, default=90.0)
    p_fl.add_argument("--poll-interval-s", type=float, default=1.0)
    p_fl.add_argument("--wait-android-timeout-s", type=float, default=150.0)
    p_fl.add_argument("--menu-grace-s", type=float, default=15.0)

    p_ver = sub.add_parser("verify-post-flash", help="3-step post-flash acceptance: 10s Android, esp-oneshot iPadOS, return-android")
    _add_common_paths(p_ver, out_required=True)
    _add_device_args(p_ver)
    p_ver.add_argument("--expected-phys-offset", type=_parse_int_arg, default=None)
    p_ver.add_argument("--lan-host", default=None)
    p_ver.add_argument("--debugd-host", default=None)
    p_ver.add_argument("--wait-boot-timeout-s", type=float, default=120.0)
    p_ver.add_argument("--wait-android-timeout-s", type=float, default=150.0)
    p_ver.add_argument("--menu-grace-s", type=float, default=15.0)
    p_ver.add_argument("--step1-min-s", type=float, default=45.0)
    p_ver.add_argument("--step1-max-s", type=float, default=110.0)
    p_ver.add_argument("--step1-max-uptime-s", type=int, default=120)

    return ap


def main(
    argv: Sequence[str] | None = None,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = _default_run_cmd,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    env: Mapping[str, str] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "preflight":
        rc, doc = run_preflight(args, env=env)
    elif args.cmd == "rehearse-ram":
        rc, doc = run_rehearse_ram(args, run_cmd=run_cmd, clock=clock, sleep=sleep, env=env)
    elif args.cmd == "flash-fastbootd":
        rc, doc = run_flash_fastbootd(args, run_cmd=run_cmd, clock=clock, sleep=sleep, env=env)
    elif args.cmd == "verify-post-flash":
        rc, doc = run_verify_post_flash(args, run_cmd=run_cmd, clock=clock, env=env)
    else:
        return RC_ERR

    print(json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True))
    if rc != RC_OK and doc.get("reason"):
        print(f"ERROR (rc={rc}): {doc['reason']}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
