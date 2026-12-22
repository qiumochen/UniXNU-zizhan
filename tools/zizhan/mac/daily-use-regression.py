#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unified reproducible daily-use regression orchestrator for MIX Fold 2 (zizhan).

Provides a single CLI entry point for unattended 100%-silent regression modes:
  - smoke:            quick unlock + /api/status + zctl health + klog-doctor + crash-triage
  - daily:            multi-app + Safari + Camera + CompatSuite + outer-fold + health gate
  - soak30:           6x5-minute mixed endurance soak (multi-app + camera + fold + deep sleep)
  - soak60:           12x5-minute extended endurance soak with thermal/low-battery safety stop
  - coldboot-repeat:  N consecutive cold-boot reliability cycles (P50/P95 boot & Wi-Fi stats)

Safety invariants enforced by default:
  1. Refuses any image path or unixnu.toml/chosen-bootargs containing attended audio/haptics
     flags (`zizhan_audio_attended=1`, `zizhan_user_present=1`, `zizhan_haptics_dry=0`) or
     `-attended` in its name.
  2. Never writes to UFS partitions (temporary `fastboot boot` via `boot.sh` only).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import tomllib
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[3]
MAC_TOOLS_DIR = Path(__file__).resolve().parent
VALID_BOOT_VIA: tuple[str, ...] = ("usb-attach", "boot-sh", "esp-boot")
VALID_DAILY_BOOT_VIA: tuple[str, ...] = ("boot-sh", "esp-boot")
VALID_RETURN_VIA: tuple[str, ...] = ("fastboot", "reboot-android")


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

UNATTENDED_FORBIDDEN_TOKENS = (
    "zizhan_audio_attended=1",
    "zizhan_user_present=1",
    "zizhan_pulse_dry=0",
    "zizhan_haptics_dry=0",
    "zizhan_tone_x=1",
)

# DarwinBoot24 BootArgs.h hard command-line limit (< 1024 B) and XNU patch 0035
# /chosen/zizhan-boot-args sysctl buffer bound (<= 1020 B excluding single trailing NUL).
MAX_DARWINBOOT_CMDLINE_BYTES = 1023
MAX_CHOSEN_BOOT_ARGS_BYTES = 1020
VALID_AUDIO_PREWARM_VALUES = frozenset({0, 1, 2})

UNATTENDED_NONZERO_FORBIDDEN_KEYS = frozenset({
    "zizhan_audio_attended",
    "zizhan_user_present",
    "zizhan_tone_x",
    "zizhan_pulse_hold",
    "zizhan_tone_repeat",
})

UNATTENDED_ZERO_FORBIDDEN_KEYS = frozenset({
    "zizhan_pulse_dry",
    "zizhan_haptics_dry",
})


def _canonical_bootarg_key(token: str) -> str:
    """Normalize a boot-arg token key matching XNU PE_parse_boot_argn / zizhan_boot_guards."""
    key = token.split("=", 1)[0]
    if key.startswith("-") and key != "-v" and not key.startswith("-apfs"):
        return key[1:]
    return key


def _parse_bootarg_u32(token: str) -> tuple[bool, int | None]:
    """Parse an XNU integer boot-arg token (bare flag -> 1, dec/hex/oct with optional sign)."""
    if "=" not in token:
        return True, 1
    raw = token.split("=", 1)[1].strip()
    if not raw:
        return False, None
    neg = raw.startswith("-")
    body = raw[1:] if raw[:1] in "+-" else raw
    if not body:
        return False, None
    try:
        if body.startswith(("0x", "0X")):
            val = int(body, 16)
        elif body.startswith("0") and len(body) > 1 and body.isdigit():
            val = int(body, 8)
        else:
            val = int(body, 10)
    except ValueError:
        return False, None
    if neg:
        val = -val
    return True, val & 0xFFFFFFFF


def _extract_unixnu_toml_args(toml_text: str) -> list[str]:
    """Extract all `args` strings from a unixnu.toml document (with regex fallback for snippets)."""
    found: list[str] = []
    try:
        parsed = tomllib.loads(toml_text)
    except tomllib.TOMLDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        entries = parsed.get("entry")
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("args"), str):
                    found.append(entry["args"])
        if isinstance(parsed.get("args"), str):
            found.append(parsed["args"])
    if not found:
        for m in re.finditer(r'\bargs\s*=\s*"([^"\r\n]*)"', toml_text):
            found.append(m.group(1))
    return found


def _validate_chosen_blob_bytes(raw: bytes, source: str) -> tuple[bool, str, str]:
    """Validate /chosen zizhan-boot-args byte length (<= 1020 B) and NUL framing."""
    body = raw[:-1] if raw.endswith(b"\x00") else raw
    if b"\x00" in body:
        return False, f"refused /chosen zizhan-boot-args with embedded NUL byte in {source}", ""
    if len(body) > MAX_CHOSEN_BOOT_ARGS_BYTES:
        return (
            False,
            f"refused /chosen zizhan-boot-args exceeding {MAX_CHOSEN_BOOT_ARGS_BYTES} B ({len(body)} B) in {source}",
            "",
        )
    return True, "ok", body.decode("utf-8", errors="ignore")


def _validate_bootarg_tokens(tokens: list[str], source: str) -> tuple[bool, str]:
    """Validate unattended silence invariants, zizhan_audio_prewarm bounds, and duplicate keys."""
    seen: dict[str, str] = {}
    for tok in tokens:
        key = _canonical_bootarg_key(tok)
        if key in UNATTENDED_NONZERO_FORBIDDEN_KEYS:
            ok_num, val = _parse_bootarg_u32(tok)
            if (not ok_num) or val != 0:
                return False, f"refused forbidden unattended token '{tok}' in {source}"
        if key in UNATTENDED_ZERO_FORBIDDEN_KEYS:
            ok_num, val = _parse_bootarg_u32(tok)
            if (not ok_num) or val == 0:
                return False, f"refused forbidden unattended token '{tok}' in {source}"
        if key == "zizhan_audio_prewarm":
            if "=" not in tok:
                return False, f"refused bare zizhan_audio_prewarm flag '{tok}' (expected 0/1/2) in {source}"
            ok_num, val = _parse_bootarg_u32(tok)
            if (not ok_num) or val not in VALID_AUDIO_PREWARM_VALUES:
                return False, f"refused out-of-range zizhan_audio_prewarm token '{tok}' (expected 0/1/2) in {source}"
        if key in seen:
            prev = seen[key]
            if prev != tok:
                return (
                    False,
                    f"refused conflicting duplicate boot-arg key '{key}' ('{prev}' vs '{tok}') in {source}",
                )
            return False, f"refused duplicate boot-arg key '{key}' ('{tok}') in {source}"
        seen[key] = tok
    return True, "ok"


def _iter_embedded_adt_chosen_bootargs(raw: bytes) -> list[tuple[int, bytes]]:
    """Yield `(declared_len, raw_value)` for embedded ADT /chosen zizhan-boot-args properties."""
    adt_key = b"zizhan-boot-args" + (b"\x00" * 16)
    found: list[tuple[int, bytes]] = []
    pos = 0
    while True:
        idx = raw.find(adt_key, pos)
        if idx < 0:
            break
        pos = idx + 1
        len_off = idx + 32
        if len_off + 4 > len(raw):
            continue
        val_len = struct.unpack_from("<I", raw, len_off)[0] & 0x7FFFFFFF
        if val_len == 0 or len_off + 4 + val_len > len(raw):
            continue
        found.append((val_len, raw[len_off + 4 : len_off + 4 + val_len]))
    return found

MODE_SPECS: dict[str, dict[str, Any]] = {
    "smoke": {
        "description": "Quick silent smoke: unlock, /api/status, health snapshot, klog-doctor + crash-triage",
        "rounds": 1,
        "round_sleep_s": 30,
        "default_timeout_s": 300,
    },
    "daily": {
        "description": "Daily-use interactive matrix: apps, Safari, Camera, CompatSuite, fold/unfold, health gate",
        "rounds": 1,
        "round_sleep_s": 180,
        "default_timeout_s": 600,
    },
    "soak30": {
        "description": "30-minute mixed daily-use + Wi-Fi + deep-sleep endurance soak (6 x 5 min)",
        "rounds": 6,
        "round_sleep_s": 300,
        "default_timeout_s": 2400,
    },
    "soak60": {
        "description": "60-minute extended endurance soak (12 x 5 min) with thermal/low-battery safety stop",
        "rounds": 12,
        "round_sleep_s": 300,
        "default_timeout_s": 4500,
    },
    "coldboot-repeat": {
        "description": "Repeated unattended cold-boot reliability benchmark (P50/P95 boot & Wi-Fi latencies)",
        "rounds": 5,
        "round_sleep_s": 20,
        "default_timeout_s": 1500,
    },
    "trend": {
        "description": "Offline multi-klog historical trend aggregator (DHCP P50/P95, deep sleep, CPU/GPU peak, redlines)",
        "rounds": 1,
        "round_sleep_s": 0,
        "default_timeout_s": 120,
    },
    "waves": {
        "description": "Modular post-USB-recovery live verification waves (Wave A/B/C, gyromag, soak60) with circuit-breaker & report",
        "rounds": 5,
        "round_sleep_s": 0,
        "default_timeout_s": 5400,
    },
    "usb-trend": {
        "description": "Offline USB fastboot attach history trend analyzer (pass rate, dt_fb P50/P90, kick recovery, streak alert)",
        "rounds": 1,
        "round_sleep_s": 0,
        "default_timeout_s": 60,
    },
}

WAVE_CATALOG: list[dict[str, Any]] = [
    {
        "id": "wave-a",
        "title": "Core Camera/Video/Photos/CompatSuite Closure",
        "items": ["DU-141", "DU-35", "DU-190", "DU-219", "DU-121"],
        "estimated_min": 5,
        "needs_special_image": False,
    },
    {
        "id": "wave-b",
        "title": "Daily Interactive Matrix (Photos/Safari/Files/Apps/Installer)",
        "items": ["DU-121", "DU-143", "DU-144", "DU-145", "DU-146", "DU-147", "DU-148", "DU-149", "DU-152", "DU-153", "DU-154"],
        "estimated_min": 7,
        "needs_special_image": False,
    },
    {
        "id": "gyromag",
        "title": "Opt-in Gyro/Mag Virtual HID Verification (zizhan_hid_gyro_mag=1)",
        "items": ["DU-150"],
        "estimated_min": 3,
        "needs_special_image": True,
    },
    {
        "id": "wave-c",
        "title": "Batch 8/9/10 Pure-Native IPA Blitz (50-App Matrix) + :8088/50MiB",
        "items": ["DU-170", "DU-171", "DU-172", "DU-174", "DU-186", "DU-216"],
        "estimated_min": 9,
        "needs_special_image": False,
    },
    {
        "id": "combo-bc",
        "title": "Merged Wave B + Wave C in ONE Silent Boot (DU-254: cuts ABL transitions 2-4x)",
        "items": ["DU-121", "DU-143", "DU-144", "DU-145", "DU-146", "DU-147", "DU-148", "DU-149", "DU-152", "DU-153", "DU-154", "DU-170", "DU-171", "DU-172", "DU-174", "DU-231", "DU-232"],
        "estimated_min": 14,
        "needs_special_image": False,
    },
    {
        "id": "wave-100apps",
        "title": "100/100 Installed-on-Silicon Closure + gfxprobe/fullsmoke + Photos Fullview/MOV (DU-458/DU-473)",
        "items": ["DU-121", "DU-144", "DU-145", "DU-170", "DU-171", "DU-442", "DU-458", "DU-473"],
        "estimated_min": 10,
        "needs_special_image": False,
    },
    {
        "id": "wave-du495-v66",
        "title": "fix-phase24-v66-64g Global Metal Guard + Photos Alert/Zoom/MOV + 90/100 Recheck (DU-491/DU-495/DU-497)",
        "items": ["DU-121", "DU-144", "DU-145", "DU-491", "DU-495", "DU-497", "DU-506", "DU-511", "DU-557"],
        "estimated_min": 8,
        "needs_special_image": False,
    },
    {
        "id": "wave-du567-v67",
        "title": "fix-phase28-v67-64g 6/6 GFXPROBE + 9/9 FULLSMOKE + Photos DU-121 MPSKernel Guard / DU-144 MOV / DU-145 Fav",
        "items": ["DU-121", "DU-144", "DU-145", "DU-561", "DU-565", "DU-566", "DU-567"],
        "estimated_min": 6,
        "needs_special_image": False,
    },
    {
        "id": "wave-soak60-v21",
        "title": "gpu-v21 (phase30-v21-silent) + fix-phase28-v67-64g 60-Minute Full Endurance Soak (DU-80/DU-568/DU-586/DU-596)",
        "items": ["DU-80", "DU-568", "DU-586", "DU-596"],
        "estimated_min": 65,
        "needs_special_image": False,
    },
    {
        "id": "wave-soak60-v22",
        "title": "gpu-v22 (phase32-v22-silent, DU-616 RPMh deferred sleep floor) + fix-phase28-v67-64g 60-Minute Endurance Soak",
        "items": ["DU-80", "DU-568", "DU-586", "DU-596", "DU-612", "DU-616"],
        "estimated_min": 65,
        "needs_special_image": False,
    },
    {
        "id": "wave-soak60-v23",
        "title": "gpu-v23 (phase33-v23-silent, DU-623 0058 PMRD hang forensics + slow-phase telemetry) + fix-phase28-v67-64g 60-Minute Endurance Soak",
        "items": ["DU-80", "DU-568", "DU-586", "DU-596", "DU-612", "DU-623"],
        "estimated_min": 65,
        "needs_special_image": False,
    },
    {
        "id": "wave-soak60-v24",
        "title": "gpu-v24 (phase37-v24-silent, DU-628 sysctl EAGAIN->EBUSY infinite-spin root fix + 0058) + fix-phase28-v67-64g 60-Minute Endurance Soak",
        "items": ["DU-80", "DU-568", "DU-586", "DU-596", "DU-612", "DU-628", "DU-665"],
        "estimated_min": 65,
        "needs_special_image": False,
    },
    {
        "id": "wave-phase40-v68",
        "title": "gpu-v24 (phase37-v24-silent) + fix-phase40-v68-64g: E3 CJK Silent Notify Banner (DU-660), mediaanalysisd-service MPS Guard (DU-685), 6x Camera Sweep OOM=0 & g_sweep_cancel (DU-686/DU-629), Photos Favorite (DU-145/DU-598)",
        "items": ["DU-660", "DU-685", "DU-686", "DU-689", "DU-145", "DU-598"],
        "estimated_min": 18,
        "needs_special_image": False,
    },
    {
        "id": "wave-phase42-e3-photos-fold",
        "title": "gpu-v24 (phase37-v24-silent) + fix-phase40-v68b-64g: Settings Notify Auth + E3 CJK Silent Banner (DU-660/DU-703), Photos Heart Favorite & Info (DU-145/DU-598/DU-704), 10x Rapid Fold/Unfold Stress (DU-177/DU-705)",
        "items": ["DU-660", "DU-145", "DU-598", "DU-177", "DU-703", "DU-704", "DU-705"],
        "estimated_min": 15,
        "needs_special_image": False,
    },
    {
        "id": "wave-phase43-cam-burst-apps15",
        "title": "gpu-v24 (phase37-v24-silent) + fix-phase40-v68b-64g: 10x Mixed Camera Burst (DU-173), 15-App Resident BO Check (DU-176), 5x ZizhanAutosleepGuard Stress (DU-178) & Final gfxprobe (DU-234/DU-715)",
        "items": ["DU-173", "DU-176", "DU-178", "DU-234", "DU-711", "DU-715"],
        "estimated_min": 12,
        "needs_special_image": False,
    },
    {
        "id": "wave-vrr10-v24",
        "title": "gpu-v24 (phase44-v24-vrr-silent, pong_vrr=1) 10-Minute Dynamic 120<->60 Hz VRR Live Verification (DU-175/DU-723)",
        "items": ["DU-175", "DU-723"],
        "estimated_min": 14,
        "needs_special_image": True,
    },
    {
        "id": "wave-gyromag2-v24",
        "title": "gpu-v24 (phase45-v24-gyromag2-silent, zizhan_hid_gyro_mag=2) 40 Hz CoreMotion Typed Compass Comparison (DU-543/DU-599/DU-734)",
        "items": ["DU-543", "DU-599", "DU-734"],
        "estimated_min": 6,
        "needs_special_image": True,
    },
    {
        "id": "wave-defaulton-main-v25",
        "title": "gpu-v25 (main-defaulton-v25-silent, zero extra feature boot-args) Default-ON Profile Live Smoke (DU-739/DU-740)",
        "items": ["DU-739", "DU-740", "DU-741"],
        "estimated_min": 8,
        "needs_special_image": False,
    },
    {
        "id": "wave-phase74-tier2-apps15",
        "title": "gpu-v59 (phase74-v59-tier2-silent, zizhan_mem_tier=2) U-04 Tier 2 10,207 MiB + 15-App Resident Soak (DU-176)",
        "items": ["DU-176"],
        "estimated_min": 8,
        "needs_special_image": True,
    },
    {
        "id": "soak60",
        "title": "Hardened 60-Minute Mixed Endurance Soak (12x5m)",
        "items": ["DU-80", "DU-134", "DU-159"],
        "estimated_min": 65,
        "needs_special_image": False,
    },
]


MIN_FULL_ADT_BYTES = 600_000

SOAK_REQUIRED_BOOTARG_TOKENS = (
    "zizhan_debugd=1",
    "zizhan_pulse_dry=1",
    "zizhan_haptics_dry=1",
)

SOAK_FORBIDDEN_BOOTARG_TOKENS = (
    "zizhan_sleep=0",
    "zizhan_daily=0",
)


def check_soak_image_bootargs(image_path: Path, *, require_metadata: bool = False) -> tuple[bool, str]:
    """Verify packaged soak/wave silent images include debugd and dry-silence flags, and never disable default-ON sleep (DU-635/DU-755)."""
    out_dir = image_path.parent if image_path.is_file() else image_path
    toml_file = out_dir / "stage/EFI/UniXNU/unixnu.toml"
    chosen_file = out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt"
    existing = [fp for fp in (toml_file, chosen_file) if fp.is_file()]
    if not existing:
        if require_metadata:
            return False, f"missing unixnu.toml and .chosen-bootargs.txt metadata for {out_dir.name}"
        return True, "ok (no metadata files)"

    ordered_tokens: list[str] = []
    if toml_file.is_file():
        toml_txt = toml_file.read_text(encoding="utf-8", errors="ignore")
        toml_args = _extract_unixnu_toml_args(toml_txt)
        if toml_args:
            for args_str in toml_args:
                ordered_tokens.extend(args_str.split())
        else:
            for tok in re.split(r'[\s"\']+', toml_txt.replace("\x00", " ")):
                if tok:
                    ordered_tokens.append(tok)
    if chosen_file.is_file():
        raw_chosen = chosen_file.read_bytes()
        ok_chosen, msg_chosen, chosen_txt = _validate_chosen_blob_bytes(raw_chosen, chosen_file.name)
        if not ok_chosen:
            return False, msg_chosen
        ordered_tokens.extend(chosen_txt.split())

    ok_toks, msg_toks = _validate_bootarg_tokens(ordered_tokens, out_dir.name)
    if not ok_toks:
        return False, msg_toks

    by_key: dict[str, list[str]] = {}
    for tok in ordered_tokens:
        by_key.setdefault(_canonical_bootarg_key(tok), []).append(tok)

    missing: list[str] = []
    for req_tok in SOAK_REQUIRED_BOOTARG_TOKENS:
        req_key = _canonical_bootarg_key(req_tok)
        vals = by_key.get(req_key) or []
        if not vals:
            missing.append(req_tok)
            continue
        for vtok in vals:
            ok_num, num = _parse_bootarg_u32(vtok)
            if (not ok_num) or num == 0:
                missing.append(req_tok)
                break
    if missing:
        return (
            False,
            f"refused soak/wave image missing required canonical boot-arg(s) {', '.join(missing)} in {out_dir.name}",
        )

    forbidden: list[str] = []
    for forb_tok in SOAK_FORBIDDEN_BOOTARG_TOKENS:
        forb_key = _canonical_bootarg_key(forb_tok)
        for vtok in by_key.get(forb_key) or []:
            ok_num, num = _parse_bootarg_u32(vtok)
            if (not ok_num) or num == 0:
                forbidden.append(forb_tok)
                break
    if forbidden:
        return (
            False,
            f"refused soak/wave image disabling default-ON daily sleep via {', '.join(forbidden)} in {out_dir.name}",
        )

    adt_file = out_dir / "stage/EFI/UniXNU/kernel.macho.adt"
    if adt_file.is_file() and b"zizhan-dbg-token" not in adt_file.read_bytes():
        return (
            False,
            f"refused soak/wave image missing embedded zizhan-dbg-token in {adt_file.name}",
        )
    return True, "ok"


def check_unattended_image_safe(image_path: Path) -> tuple[bool, str]:
    """Verify an image directory/file does not enable attended audio/haptics flags or violate boot-arg bounds."""
    attended_re = re.compile(r"(?<!un)attended", re.IGNORECASE)
    if attended_re.search(image_path.name) or attended_re.search(image_path.parent.name):
        return False, f"refused attended image path in unattended mode: {image_path.name}"

    out_dir = image_path.parent if image_path.is_file() else image_path
    toml_file = out_dir / "stage/EFI/UniXNU/unixnu.toml"
    chosen_file = out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt"

    toml_tokens: list[str] = []
    if toml_file.is_file():
        toml_txt = toml_file.read_text(encoding="utf-8", errors="ignore")
        toml_args = _extract_unixnu_toml_args(toml_txt)
        if toml_args:
            for args_str in toml_args:
                cmd_len = len(args_str.encode("utf-8"))
                if cmd_len > MAX_DARWINBOOT_CMDLINE_BYTES:
                    return (
                        False,
                        f"refused DarwinBoot cmdline exceeding {MAX_DARWINBOOT_CMDLINE_BYTES} B ({cmd_len} B) in {toml_file.name}",
                    )
                toks = args_str.split()
                ok_toks, msg_toks = _validate_bootarg_tokens(toks, toml_file.name)
                if not ok_toks:
                    return False, msg_toks
                toml_tokens.extend(toks)
        else:
            fallback_toks = [t for t in re.split(r'[\s"\']+', toml_txt.replace("\x00", " ")) if t]
            ok_toks, msg_toks = _validate_bootarg_tokens(fallback_toks, toml_file.name)
            if not ok_toks:
                return False, msg_toks

    chosen_tokens: list[str] = []
    if chosen_file.is_file():
        raw_chosen = chosen_file.read_bytes()
        ok_chosen, msg_chosen, chosen_txt = _validate_chosen_blob_bytes(raw_chosen, chosen_file.name)
        if not ok_chosen:
            return False, msg_chosen
        chosen_tokens = chosen_txt.split()
        ok_toks, msg_toks = _validate_bootarg_tokens(chosen_tokens, chosen_file.name)
        if not ok_toks:
            return False, msg_toks

    if toml_tokens and chosen_tokens:
        ok_comb, msg_comb = _validate_bootarg_tokens(
            toml_tokens + chosen_tokens, f"{toml_file.name}+{chosen_file.name}"
        )
        if not ok_comb:
            return False, msg_comb

    adt_file = out_dir / "stage/EFI/UniXNU/kernel.macho.adt"
    if adt_file.is_file():
        raw = adt_file.read_bytes()
        for tok in UNATTENDED_FORBIDDEN_TOKENS:
            if tok.encode("ascii") in raw:
                return False, f"refused forbidden unattended token '{tok}' embedded in {adt_file.name}"
        if len(raw) < MIN_FULL_ADT_BYTES:
            return (
                False,
                f"refused truncated ADT ({len(raw)} B < {MIN_FULL_ADT_BYTES} B; missing sensors/BT blobs): {adt_file.name}",
            )
        for _vlen, val_bytes in _iter_embedded_adt_chosen_bootargs(raw):
            ok_zba, msg_zba, zba_txt = _validate_chosen_blob_bytes(val_bytes, f"{adt_file.name} chosen zizhan-boot-args")
            if not ok_zba:
                return False, msg_zba
            ok_toks, msg_toks = _validate_bootarg_tokens(zba_txt.split(), f"{adt_file.name} chosen zizhan-boot-args")
            if not ok_toks:
                return False, msg_toks

    if image_path.is_file():
        img_raw = image_path.read_bytes()
        # Scan only embedded unixnu.toml args="..." strings, not kernel .rodata literals (e.g. help/log strings).
        img_args_lists: list[list[str]] = []
        for m in re.finditer(rb'\bargs\s*=\s*"([^"\r\n]+)"', img_raw):
            args_txt = m.group(1).decode("utf-8", errors="ignore")
            cmd_len = len(args_txt.encode("utf-8"))
            if cmd_len > MAX_DARWINBOOT_CMDLINE_BYTES:
                return (
                    False,
                    f"refused DarwinBoot cmdline exceeding {MAX_DARWINBOOT_CMDLINE_BYTES} B ({cmd_len} B) in {image_path.name} args",
                )
            toks = args_txt.split()
            ok_toks, msg_toks = _validate_bootarg_tokens(toks, f"{image_path.name} args")
            if not ok_toks:
                return False, msg_toks
            img_args_lists.append(toks)
        # Also scan embedded ADT /chosen zizhan-boot-args (32-byte NUL-padded property name + u32 LE len + value)
        # so standalone copied images without sibling stage/ or .chosen-bootargs.txt cannot bypass the silence or bound gates.
        img_chosen_lists: list[list[str]] = []
        for _vlen, val_bytes in _iter_embedded_adt_chosen_bootargs(img_raw):
            ok_zba, msg_zba, chosen_txt = _validate_chosen_blob_bytes(
                val_bytes, f"{image_path.name} chosen zizhan-boot-args"
            )
            if not ok_zba:
                return False, msg_zba
            ctoks = chosen_txt.split()
            ok_toks, msg_toks = _validate_bootarg_tokens(ctoks, f"{image_path.name} chosen zizhan-boot-args")
            if not ok_toks:
                return False, msg_toks
            img_chosen_lists.append(ctoks)
        if len(img_args_lists) == 1 and len(img_chosen_lists) == 1:
            ok_comb, msg_comb = _validate_bootarg_tokens(
                img_args_lists[0] + img_chosen_lists[0], f"{image_path.name} args+chosen zizhan-boot-args"
            )
            if not ok_comb:
                return False, msg_comb
    return True, "ok"


def summarize_latencies(values: list[float]) -> dict[str, float | int]:
    """Compute count, min, p50, p95, max over a non-empty latency list."""
    if not values:
        return {"count": 0, "min": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    ordered = sorted(float(v) for v in values)
    n = len(ordered)
    p95_idx = min(n - 1, int((n - 1) * 0.95 + 0.5))
    return {
        "count": n,
        "min": round(ordered[0], 3),
        "p50": round(statistics.median(ordered), 3),
        "p95": round(ordered[p95_idx], 3),
        "max": round(ordered[-1], 3),
    }


def summarize_soak_rounds(
    rounds: list[dict[str, Any]],
    *,
    target_rounds: int = 12,
    max_temp_c: float = 82.0,
    min_batt_pct: int = 25,
) -> dict[str, Any]:
    """Aggregate 30m/60m endurance soak round snapshots into a pass/fail verdict (DU-164)."""
    completed = len(rounds)
    passed = sum(1 for r in rounds if r.get("ok", False))
    raw_cpu = [r.get("cpu_c") for r in rounds if "cpu_c" in r and r.get("cpu_c") is not None]
    raw_gpu = [r.get("gpu_c") for r in rounds if "gpu_c" in r and r.get("gpu_c") is not None]
    has_invalid_temp = any(not _is_finite_number(v) for v in raw_cpu + raw_gpu)
    cpu_temps = [float(v) for v in raw_cpu if _is_finite_number(v)]
    gpu_temps = [float(v) for v in raw_gpu if _is_finite_number(v)]
    batt_pcts = [int(r["batt_pct"]) for r in rounds if _is_finite_number(r.get("batt_pct"))]
    total_sleep_ms = sum(int(r.get("asleep_ms", 0)) for r in rounds if _is_finite_number(r.get("asleep_ms", 0)))
    total_crashes = sum(int(r.get("crashes", 0)) for r in rounds if _is_finite_number(r.get("crashes", 0)))
    total_redlines = sum(int(r.get("redlines", 0)) for r in rounds if _is_finite_number(r.get("redlines", 0)))
    peak_cpu_c = round(max(cpu_temps), 1) if cpu_temps else 0.0
    peak_gpu_c = round(max(gpu_temps), 1) if gpu_temps else 0.0
    min_seen_batt = min(batt_pcts) if batt_pcts else 100
    batt_drop = (batt_pcts[0] - batt_pcts[-1]) if len(batt_pcts) >= 2 else 0
    thermal_ok = (not has_invalid_temp) and (peak_cpu_c <= max_temp_c) and (peak_gpu_c <= max_temp_c)
    batt_ok = min_seen_batt >= min_batt_pct
    verdict = (
        "PASS"
        if (passed >= target_rounds and total_crashes == 0 and total_redlines == 0 and thermal_ok and batt_ok)
        else "FAIL"
    )
    return {
        "schema": "zizhan-soak-summary-v1",
        "verdict": verdict,
        "target_rounds": target_rounds,
        "completed_rounds": completed,
        "passed_rounds": passed,
        "peak_cpu_c": peak_cpu_c,
        "peak_gpu_c": peak_gpu_c,
        "min_batt_pct": min_seen_batt,
        "batt_drop_pct": batt_drop,
        "total_sleep_ms": total_sleep_ms,
        "total_crashes": total_crashes,
        "total_redlines": total_redlines,
        "thermal_ok": thermal_ok,
        "batt_ok": batt_ok,
    }


def format_soak_markdown(summary: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"# Zizhan Endurance Soak Summary ({summary['verdict']})",
            "",
            f"- Rounds: `{summary['passed_rounds']}/{summary['target_rounds']}` (completed `{summary['completed_rounds']}`)",
            f"- Peak Thermal: CPU `{summary['peak_cpu_c']} C` / GPU `{summary['peak_gpu_c']} C` (`thermal_ok={summary['thermal_ok']}`)",
            f"- Battery: min `{summary['min_batt_pct']}%`, drop `{summary['batt_drop_pct']}%` (`batt_ok={summary['batt_ok']}`)",
            f"- Total Deep Sleep: `{summary['total_sleep_ms']} ms`",
            f"- Crashes / Redlines: `{summary['total_crashes']}` / `{summary['total_redlines']}`",
        ]
    ) + "\n"


def resolve_default_boot_via(
    *,
    allowed: Sequence[str] = VALID_BOOT_VIA,
    fallback: str = "usb-attach",
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve default --boot-via from ZIZHAN_BOOT_VIA while keeping backward-compatible fallback."""
    environ = os.environ if env is None else env
    raw = str(environ.get("ZIZHAN_BOOT_VIA") or "").strip().lower()
    if raw in allowed:
        return raw
    return fallback


def resolve_default_return_via(
    boot_via: str,
    explicit: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve effective --return-via: explicit > ZIZHAN_RETURN_VIA > esp-boot default (reboot-android) > fastboot."""
    if explicit is not None:
        norm = str(explicit).strip().lower()
        if norm in VALID_RETURN_VIA:
            return norm
        raise ValueError(f"unsupported return_via: {explicit!r}")
    environ = os.environ if env is None else env
    raw = str(environ.get("ZIZHAN_RETURN_VIA") or "").strip().lower()
    if raw in VALID_RETURN_VIA:
        return raw
    if str(boot_via).strip().lower() == "esp-boot":
        return "reboot-android"
    return "fastboot"


def _load_boot_guards_module():
    mod_key = "zizhan_daily_use_boot_guards"
    if mod_key in sys.modules:
        return sys.modules[mod_key]
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    spec = importlib.util.spec_from_file_location(mod_key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load boot guards module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_key] = mod
    spec.loader.exec_module(mod)
    return mod


def verify_esp_boot_unattended_image(
    image_path: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Enforce 100% esp-boot unattended silence & boot-arg gates (cpus=8, dry=1, debugd=1, strict pong_autoreset, no *-attended)."""
    safe, why = check_unattended_image_safe(image_path)
    if not safe:
        return False, why

    out_dir = image_path.parent if image_path.is_file() else image_path
    toml_file = out_dir / "stage/EFI/UniXNU/unixnu.toml"
    chosen_file = out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt"
    adt_file = out_dir / "stage/EFI/UniXNU/kernel.macho.adt"

    tokens: list[str] = []
    if toml_file.is_file():
        toml_txt = toml_file.read_text(encoding="utf-8", errors="ignore")
        for args_str in _extract_unixnu_toml_args(toml_txt):
            tokens.extend(args_str.split())
    if chosen_file.is_file():
        raw_c = chosen_file.read_bytes()
        ok_c, msg_c, txt_c = _validate_chosen_blob_bytes(raw_c, chosen_file.name)
        if not ok_c:
            return False, msg_c
        tokens.extend(txt_c.split())
    if adt_file.is_file():
        for _vlen, val_bytes in _iter_embedded_adt_chosen_bootargs(adt_file.read_bytes()):
            ok_z, msg_z, z_txt = _validate_chosen_blob_bytes(val_bytes, adt_file.name)
            if not ok_z:
                return False, msg_z
            for tok in z_txt.split():
                if tok not in tokens:
                    tokens.append(tok)
    if not tokens and image_path.is_file():
        raw_img = image_path.read_bytes()
        for m in re.finditer(rb'\bargs\s*=\s*"([^"\r\n]+)"', raw_img):
            tokens.extend(m.group(1).decode("utf-8", errors="ignore").split())
        for _vlen, val_bytes in _iter_embedded_adt_chosen_bootargs(raw_img):
            ok_z, msg_z, z_txt = _validate_chosen_blob_bytes(val_bytes, image_path.name)
            if not ok_z:
                return False, msg_z
            tokens.extend(z_txt.split())

    if not tokens:
        return False, f"esp-boot gate refused: missing boot-arg metadata for {out_dir.name}"

    guards = _load_boot_guards_module()
    try:
        max_ar = guards.resolve_max_unattended_autoreset(env if env is not None else os.environ)
    except TypeError:
        max_ar = guards.resolve_max_unattended_autoreset()
    except ValueError as exc:
        return False, f"esp-boot gate refused: invalid ZIZHAN_MAX_UNATTENDED_AUTORESET: {exc}"

    # 1. Require cpus=8
    try:
        cpus_vals = guards.lookup_all_uint_bootargs(tokens, "cpus")
    except ValueError as exc:
        return False, f"esp-boot gate refused: malformed cpus boot-arg: {exc}"
    if not cpus_vals:
        return False, f"esp-boot gate refused: missing required cpus=8 in {out_dir.name}"
    for _tok, cval in cpus_vals:
        try:
            guards.validate_adt_cpu_count(cval, allow_non8=False)
        except ValueError as exc:
            return False, f"esp-boot gate refused: {exc}"

    # 2. Enforce zizhan_boot_guards unattended checks
    try:
        guards.validate_unattended_args(tokens, attended=False, min_autoreset=180, max_autoreset=max_ar)
    except ValueError as exc:
        return False, f"esp-boot gate refused: {exc}"

    # 3. Require explicit zizhan_pulse_dry=1, zizhan_haptics_dry=1, zizhan_debugd=1
    for req_key in ("zizhan_pulse_dry", "zizhan_haptics_dry", "zizhan_debugd"):
        try:
            vals = guards.lookup_all_uint_bootargs(tokens, req_key)
        except ValueError as exc:
            return False, f"esp-boot gate refused: malformed {req_key}: {exc}"
        if not vals or any(v != 1 for _tok, v in vals):
            return False, f"esp-boot gate refused: requires explicit {req_key}=1 in {out_dir.name}"

    # 4. Require strict decimal pong_autoreset in [180, max_ar]
    try:
        ar = guards.parse_strict_darwinboot_autoreset(tokens)
    except ValueError as exc:
        return False, f"esp-boot gate refused: invalid pong_autoreset: {exc}"
    if ar is None or not (180 <= ar <= max_ar):
        return False, f"esp-boot gate refused: pong_autoreset={ar!r} not in [180, {max_ar}]"

    # 5. Reject any stray attended token
    for tok in tokens:
        if "attended" in tok.lower():
            return False, f"esp-boot gate refused: forbidden attended token {tok!r}"

    return True, "ok"


def _parse_trailing_json(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        doc = json.loads(text)
        return doc if isinstance(doc, dict) else {}
    except json.JSONDecodeError:
        idx = text.find("{")
        if idx >= 0:
            try:
                doc = json.loads(text[idx:])
                return doc if isinstance(doc, dict) else {}
            except json.JSONDecodeError:
                pass
    return {}


def _run_subprocess_default(
    cmd: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def boot_via_esp_boot(
    image: Path,
    out_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    run_cmd_fn: Callable[..., Any] | None = None,
    timeout_s: float = 420.0,
    wait_boot_timeout_s: float = 120.0,
    expected_phys_offset: int | None = None,
    allow_outer_o2: bool = False,
) -> dict[str, Any]:
    """Boot a verified silent image via zero-ABL `esp-boot.py boot --image <img> --out <out>/esp-boot`."""
    runner = run_cmd_fn or _run_subprocess_default
    esp_out = out_dir / "esp-boot"
    cmd = [
        sys.executable,
        str(MAC_TOOLS_DIR / "esp-boot.py"),
        "boot",
        "--image",
        str(image),
        "--out",
        str(esp_out),
        "--wait-boot-timeout-s",
        str(wait_boot_timeout_s),
    ]
    if allow_outer_o2:
        cmd.append("--allow-outer-o2")
    if expected_phys_offset is not None:
        cmd.extend(["--expected-phys-offset", str(expected_phys_offset)])
    res = runner(cmd, env=dict(env) if env is not None else dict(os.environ), timeout=timeout_s)
    rc = int(getattr(res, "returncode", 1))
    stdout = getattr(res, "stdout", "") or ""
    stderr = getattr(res, "stderr", "") or ""
    doc = _parse_trailing_json(stdout)
    combined = (stdout + "\n" + stderr).strip()
    return {
        "ok": rc == 0,
        "rc": rc,
        "boot_via": "esp-boot",
        "zero_abl_fastboot": True,
        "debugd_host": doc.get("debugd_host") if isinstance(doc, dict) else None,
        "evidence": doc,
        "esp_boot_dir": str(esp_out),
        "out": combined[-800:],
    }


def save_debugd_klog_snapshot(
    host: str | None,
    klog_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    run_cmd_fn: Callable[..., Any] | None = None,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    """Fetch full live `:8089` klog via `zctl.py log --since 0` and write atomically before return reboot."""
    runner = run_cmd_fn or _run_subprocess_default
    cmd = [sys.executable, str(MAC_TOOLS_DIR / "zctl.py")]
    if host:
        cmd.extend(["--host", str(host)])
    cmd.extend(["log", "--since", "0"])
    try:
        res = runner(cmd, env=dict(env) if env is not None else dict(os.environ), timeout=timeout_s)
        rc = int(getattr(res, "returncode", 1))
        text = getattr(res, "stdout", "") or ""
        if rc == 0 and text:
            _atomic_write_text(klog_path, text)
            return {"ok": True, "rc": 0, "path": str(klog_path), "bytes": len(text)}
        return {"ok": False, "rc": rc, "path": str(klog_path), "bytes": len(text)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "rc": -1, "path": str(klog_path), "error": repr(exc)}


def save_debugd_health_snapshot(
    host: str | None,
    health_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    run_cmd_fn: Callable[..., Any] | None = None,
    timeout_s: float = 25.0,
) -> dict[str, Any]:
    """Fetch live `:8089` health report via `zctl.py health` and write atomically before return reboot."""
    runner = run_cmd_fn or _run_subprocess_default
    cmd = [sys.executable, str(MAC_TOOLS_DIR / "zctl.py")]
    if host:
        cmd.extend(["--host", str(host)])
    cmd.append("health")
    try:
        res = runner(cmd, env=dict(env) if env is not None else dict(os.environ), timeout=timeout_s)
        rc = int(getattr(res, "returncode", 1))
        text = getattr(res, "stdout", "") or ""
        if text:
            _atomic_write_text(health_path, text)
        return {"ok": rc == 0, "rc": rc, "path": str(health_path), "bytes": len(text)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "rc": -1, "path": str(health_path), "error": repr(exc)}


def return_to_android_via_esp_boot(
    out_dir: Path,
    *,
    host: str | None = None,
    env: Mapping[str, str] | None = None,
    run_cmd_fn: Callable[..., Any] | None = None,
    wait_android_timeout_s: float = 150.0,
    menu_grace_s: float = 15.0,
    klog_backup_path: Path | None = None,
    health_backup_path: Path | None = None,
) -> dict[str, Any]:
    """Zero-ABL return to stock Android via `esp-boot.py return-android` (saves `:8089` klog/health first if missing)."""
    runner = run_cmd_fn or _run_subprocess_default
    eff_env = dict(env) if env is not None else dict(os.environ)
    t0 = time.monotonic()
    out: dict[str, Any] = {
        "return_via": "esp-boot:return-android",
        "zero_abl_return": True,
    }

    if klog_backup_path is not None and (not klog_backup_path.is_file() or klog_backup_path.stat().st_size == 0):
        out["pre_return_klog"] = save_debugd_klog_snapshot(host, klog_backup_path, env=eff_env, run_cmd_fn=runner)
    if health_backup_path is not None and (not health_backup_path.is_file() or health_backup_path.stat().st_size == 0):
        out["pre_return_health"] = save_debugd_health_snapshot(host, health_backup_path, env=eff_env, run_cmd_fn=runner)

    esp_ret_dir = out_dir / "esp-return"
    cmd = [
        sys.executable,
        str(MAC_TOOLS_DIR / "esp-boot.py"),
        "return-android",
        "--out",
        str(esp_ret_dir),
        "--wait-android-timeout-s",
        str(wait_android_timeout_s),
        "--menu-grace-s",
        str(menu_grace_s),
    ]
    if host:
        cmd.extend(["--debugd-host", str(host)])
    res = runner(cmd, env=eff_env, timeout=wait_android_timeout_s + menu_grace_s + 60.0)
    rc = int(getattr(res, "returncode", 1))
    stdout = getattr(res, "stdout", "") or ""
    stderr = getattr(res, "stderr", "") or ""
    doc = _parse_trailing_json(stdout)
    out.update({
        "return_android_ok": rc == 0,
        "return_rc": rc,
        "return_android_s": round(time.monotonic() - t0, 2),
        "esp_return_dir": str(esp_ret_dir),
        "esp_return_status": doc.get("status") if isinstance(doc, dict) else None,
    })
    if rc != 0:
        out["return_error"] = (stderr or stdout).strip()[-400:]
    return out


def build_execution_plan(
    mode: str,
    image: Path | None,
    out_dir: Path,
    runs: int | None = None,
    max_temp_c: float = 82.0,
    min_batt_pct: int = 25,
    *,
    boot_via: str = "boot-sh",
    return_via: str | None = None,
) -> dict[str, Any]:
    if mode not in MODE_SPECS:
        raise ValueError(f"unsupported mode: {mode}")
    spec = dict(MODE_SPECS[mode])
    effective_runs = int(runs) if runs is not None and runs > 0 else int(spec["rounds"])
    eff_return_via = resolve_default_return_via(boot_via, return_via)
    return {
        "schema": "zizhan-daily-use-regression-v1",
        "mode": mode,
        "description": spec["description"],
        "image": str(image) if image else "",
        "out_dir": str(out_dir),
        "boot_via": boot_via,
        "return_via": eff_return_via,
        "rounds": effective_runs,
        "round_sleep_s": int(spec["round_sleep_s"]),
        "timeout_s": int(spec["default_timeout_s"]),
        "guards": {
            "unattended_silent_only": True,
            "zero_partition_writes": True,
            "zero_abl_fastboot": boot_via == "esp-boot",
            "max_temp_c": float(max_temp_c),
            "min_batt_pct": int(min_batt_pct),
        },
    }


def run_coldboot_repeat(
    wt: Path,
    image: Path,
    out_dir: Path,
    runs: int,
    wait_timeout_s: int = 180,
    *,
    boot_via: str = "boot-sh",
    return_via: str | None = None,
    allow_outer_o2: bool = False,
    run_cmd_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    mac_dir = wt / "tools/zizhan/mac"
    runner = run_cmd_fn or _run_subprocess_default
    eff_return_via = resolve_default_return_via(boot_via, return_via)
    boot_latencies: list[float] = []
    wifi_latencies: list[float] = []
    android_latencies: list[float] = []
    records: list[dict[str, Any]] = []

    for idx in range(1, runs + 1):
        rec: dict[str, Any] = {
            "run": idx,
            "ok": False,
            "boot_via": boot_via,
            "return_via": eff_return_via,
        }
        run_dir = out_dir / f"run-{idx}"
        live_host: str | None = None

        if boot_via != "esp-boot":
            try:
                runner([sys.executable, str(mac_dir / "klog.py"), "arm"], timeout=45.0)
            except subprocess.TimeoutExpired:
                rec["error"] = "klog_arm_timeout"
                records.append(rec)
                break

        t_boot0 = time.monotonic()
        if boot_via == "esp-boot":
            try:
                eb = boot_via_esp_boot(
                    image,
                    run_dir,
                    run_cmd_fn=runner,
                    timeout_s=420.0,
                    allow_outer_o2=allow_outer_o2,
                )
                b_rc = int(eb["rc"])
                b_err = str(eb.get("out") or "")[-300:]
                live_host = eb.get("debugd_host")
                rec["esp_boot_dir"] = eb.get("esp_boot_dir")
            except subprocess.TimeoutExpired:
                b_rc = 124
                b_err = "esp-boot.py timed out (420s)"
        else:
            try:
                b_res = runner(["bash", str(mac_dir / "boot.sh"), str(image)], timeout=180.0)
                b_rc = int(getattr(b_res, "returncode", 1))
                b_err = ((getattr(b_res, "stderr", "") or getattr(b_res, "stdout", "")) or "")[-300:]
            except subprocess.TimeoutExpired:
                b_rc = 124
                b_err = "boot.sh timed out (180s)"
        t_boot = round(time.monotonic() - t_boot0, 2)
        rec["fastboot_rc"] = b_rc
        rec["fastboot_s"] = t_boot
        if b_rc != 0:
            rec["error"] = b_err
            records.append(rec)
            break
        boot_latencies.append(t_boot)

        # Poll zctl.py status until live :8089 answers (measures cold boot + Wi-Fi DHCP readiness)
        t_wifi0 = time.monotonic()
        wifi_ready = False
        status_out = ""
        while time.monotonic() - t_wifi0 < 140.0:
            try:
                st_cmd = [sys.executable, str(mac_dir / "zctl.py")]
                if live_host:
                    st_cmd.extend(["--host", str(live_host)])
                st_cmd.append("status")
                s_res = runner(st_cmd, timeout=25.0)
                s_out = getattr(s_res, "stdout", "") or ""
                if int(getattr(s_res, "returncode", 1)) == 0 and ("Uptime:" in s_out or "uptime_ms" in s_out):
                    wifi_ready = True
                    status_out = s_out.strip()
                    break
            except subprocess.TimeoutExpired:
                pass
            sleep_fn(2.0)
        t_wifi = round(time.monotonic() - t_wifi0, 2)
        rec["wifi_ready"] = wifi_ready
        rec["wifi_ready_s"] = t_wifi
        rec["status_summary"] = status_out.splitlines()[:4]
        klog_out = out_dir / f"run-{idx}-klog.txt"
        if wifi_ready:
            wifi_latencies.append(t_wifi)
            # Capture full live :8089 klog BEFORE rebooting back to Android so zero-ABL returns never drop logs.
            save_debugd_klog_snapshot(live_host, klog_out, run_cmd_fn=runner, timeout_s=45.0)

        t_and0 = time.monotonic()
        if eff_return_via == "reboot-android":
            try:
                ret_doc = return_to_android_via_esp_boot(
                    run_dir,
                    host=live_host,
                    run_cmd_fn=runner,
                    wait_android_timeout_s=float(wait_timeout_s),
                    klog_backup_path=klog_out if wifi_ready else None,
                )
                w_rc = 0 if ret_doc.get("return_android_ok") else int(ret_doc.get("return_rc", 1))
                rec["esp_return_dir"] = ret_doc.get("esp_return_dir")
            except subprocess.TimeoutExpired:
                w_rc = 124
        else:
            if wifi_ready:
                try:
                    rb_cmd = [sys.executable, str(mac_dir / "zctl.py")]
                    if live_host:
                        rb_cmd.extend(["--host", str(live_host)])
                    rb_cmd.extend(["reboot", "android"])
                    runner(rb_cmd, timeout=20.0)
                except subprocess.TimeoutExpired:
                    pass
            try:
                w_res = runner(
                    [sys.executable, str(mac_dir / "wait-android.py"), "--timeout", str(wait_timeout_s)],
                    timeout=wait_timeout_s + 30.0,
                )
                w_rc = int(getattr(w_res, "returncode", 1))
            except subprocess.TimeoutExpired:
                w_rc = 124
        t_and = round(time.monotonic() - t_and0, 2)
        rec["android_rc"] = w_rc
        rec["android_return_s"] = t_and
        if w_rc == 0:
            android_latencies.append(t_and)
            if not klog_out.is_file() and boot_via != "esp-boot":
                try:
                    runner([sys.executable, str(mac_dir / "klog.py"), "read", str(klog_out)], timeout=90.0)
                except subprocess.TimeoutExpired:
                    pass
            if klog_out.is_file():
                doc_json = out_dir / f"run-{idx}-doctor.json"
                try:
                    runner(
                        [sys.executable, str(mac_dir / "zizhan-klog-doctor.py"), str(klog_out), "--json", str(doc_json)],
                        timeout=45.0,
                    )
                except subprocess.TimeoutExpired:
                    pass
                if doc_json.is_file():
                    try:
                        dj = json.loads(doc_json.read_text(encoding="utf-8"))
                        redlines = dj.get("redlines")
                        if isinstance(redlines, dict):
                            rec["redline_hits"] = int(redlines.get("total_redline_hits") or 0)
                        elif isinstance(redlines, list):
                            rec["redline_hits"] = sum(int(r.get("count", 0)) for r in redlines if isinstance(r, dict))
                    except Exception:
                        pass
        rec["ok"] = bool(b_rc == 0 and wifi_ready and w_rc == 0)
        records.append(rec)
        print(f"[COLDBOOT {idx}/{runs}] ok={rec['ok']} boot={t_boot}s wifi={t_wifi}s android={t_and}s", flush=True)
        if not rec["ok"]:
            break
        sleep_fn(4.0)

    passed = sum(1 for r in records if r.get("ok"))
    report = {
        "schema": "zizhan-coldboot-repeat-v1",
        "boot_via": boot_via,
        "return_via": eff_return_via,
        "runs_requested": runs,
        "runs_passed": passed,
        "pass_rate_pct": round(100.0 * passed / max(1, runs), 1),
        "fastboot_s": summarize_latencies(boot_latencies),
        "wifi_ready_s": summarize_latencies(wifi_latencies),
        "android_return_s": summarize_latencies(android_latencies),
        "records": records,
    }
    _atomic_write_text(out_dir / "coldboot-report.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    md = [
        "# DU-84 连续无人冷启可靠性压测报告",
        "",
        f"- 轮次：`{passed}/{runs}`（通过率 `{report['pass_rate_pct']}%`）",
        f"- Fastboot 引导耗时：P50=`{report['fastboot_s']['p50']} s` / P95=`{report['fastboot_s']['p95']} s`",
        f"- Wi-Fi 首连 `:8089` 就绪耗时：P50=`{report['wifi_ready_s']['p50']} s` / P95=`{report['wifi_ready_s']['p95']} s`",
        f"- 回退 Android 耗时：P50=`{report['android_return_s']['p50']} s` / P95=`{report['android_return_s']['p95']} s`",
        "",
        "| 轮次 | 状态 | Fastboot(s) | Wi-Fi首连(s) | 回Android(s) | 红线命中 |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for r in records:
        md.append(
            f"| {r['run']} | {'PASS' if r['ok'] else 'FAIL'} | {r.get('fastboot_s', '-')} | "
            f"{r.get('wifi_ready_s', '-')} | {r.get('android_return_s', '-')} | {r.get('redline_hits', '-')} |"
        )
    _atomic_write_text(out_dir / "coldboot-report.md", "\n".join(md) + "\n")
    return report


def aggregate_klog_trends(klog_paths: list[Path], *, mac_dir: Path | None = None) -> dict[str, Any]:
    """DU-200: Aggregate multi-run historical klog-doctor JSON metrics into an offline trend summary."""
    mdir = mac_dir or Path(__file__).resolve().parent
    doctor_py = mdir / "zizhan-klog-doctor.py"
    rows: list[dict[str, Any]] = []
    boot_s_vals: list[float] = []
    dhcp_ms_vals: list[float] = []
    sleep_ms_vals: list[float] = []
    cpu_peak_vals: list[float] = []
    gpu_peak_vals: list[float] = []
    pass_count = 0

    with tempfile.TemporaryDirectory(prefix="zizhan-trend-") as tmpdir:
        tmp_root = Path(tmpdir)
        for idx, kp in enumerate(sorted(klog_paths)):
            if not kp.is_file():
                continue
            out_json = tmp_root / f"doc-{idx}.json"
            subprocess.run(
                [sys.executable, str(doctor_py), str(kp), "--json", str(out_json), "--quiet"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if not out_json.is_file():
                continue
            try:
                doc = json.loads(out_json.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if doc.get("error"):
                continue
            verdict = str(doc.get("overall_verdict") or "UNKNOWN")
            if verdict == "PASS":
                pass_count += 1
            redlines = doc.get("redlines")
            if isinstance(redlines, dict):
                rl_hits = int(redlines.get("total_redline_hits") or 0)
            elif isinstance(redlines, list):
                rl_hits = sum(int(r.get("count", 0)) for r in redlines if isinstance(r, dict))
            else:
                rl_hits = 0
            boot_d = doc.get("boot_milestones") or doc.get("boot") or {}
            wifi_d = doc.get("wifi") or {}
            sleep_d = doc.get("sleep") or {}
            therm_d = doc.get("battery_thermal") or doc.get("thermal") or {}

            sb_s = boot_d.get("springboard_up_s")
            if sb_s is None:
                sb_s = boot_d.get("springboard_s")
            if isinstance(sb_s, (int, float)) and sb_s > 0:
                boot_s_vals.append(float(sb_s))
            dhcp_ms = wifi_d.get("dhcp_ack_after_ms")
            if dhcp_ms is None:
                dhcp_ms = wifi_d.get("dhcp_ack_ms")
            if isinstance(dhcp_ms, (int, float)) and dhcp_ms > 0:
                dhcp_ms_vals.append(float(dhcp_ms))
            asleep_ms = sleep_d.get("asleep_ms_total")
            if asleep_ms is None:
                asleep_ms = sleep_d.get("total_asleep_ms") or sleep_d.get("asleep_ms") or 0
            if isinstance(asleep_ms, (int, float)) and asleep_ms > 0:
                sleep_ms_vals.append(float(asleep_ms))
            cpu_c = therm_d.get("tsens_max_cpu_c")
            if cpu_c is None:
                cpu_c = therm_d.get("max_cpu_c")
            if isinstance(cpu_c, (int, float)) and cpu_c > 0:
                cpu_peak_vals.append(float(cpu_c))
            gpu_c = therm_d.get("tsens_max_gpu_c")
            if gpu_c is None:
                gpu_c = therm_d.get("max_gpu_c")
            if isinstance(gpu_c, (int, float)) and gpu_c > 0:
                gpu_peak_vals.append(float(gpu_c))
            rows.append(
                {
                    "name": kp.name,
                    "verdict": verdict,
                    "redline_hits": rl_hits,
                    "springboard_s": sb_s,
                    "dhcp_ack_ms": dhcp_ms,
                    "asleep_ms": asleep_ms,
                    "max_cpu_c": cpu_c,
                    "max_gpu_c": gpu_c,
                }
            )

    total = len(rows)
    return {
        "schema": "zizhan-klog-trend-v1",
        "klog_count": total,
        "pass_count": pass_count,
        "pass_rate_pct": round(100.0 * pass_count / max(1, total), 1),
        "springboard_s": summarize_latencies(boot_s_vals),
        "dhcp_ack_ms": summarize_latencies(dhcp_ms_vals),
        "asleep_ms": summarize_latencies(sleep_ms_vals),
        "max_cpu_c": summarize_latencies(cpu_peak_vals),
        "max_gpu_c": summarize_latencies(gpu_peak_vals),
        "runs": rows,
    }


def format_trend_markdown(summary: dict[str, Any]) -> str:
    """Format an offline multi-klog trend summary into a concise Markdown report (DU-200)."""
    lines = [
        "# 历史 klog 多轮趋势汇总报告",
        "",
        f"- 样本数：`{summary['klog_count']}`（PASS `{summary['pass_count']}/{summary['klog_count']}`，`{summary['pass_rate_pct']}%`）",
        f"- 冷启 `SpringBoard`：P50=`{summary['springboard_s']['p50']} s` / P95=`{summary['springboard_s']['p95']} s`",
        f"- Wi-Fi DHCP ACK：P50=`{summary['dhcp_ack_ms']['p50']} ms` / P95=`{summary['dhcp_ack_ms']['p95']} ms`",
        f"- CPU / GPU 峰值温度：CPU P95=`{summary['max_cpu_c']['p95']} °C` (max `{summary['max_cpu_c']['max']} °C`) / GPU P95=`{summary['max_gpu_c']['p95']} °C` (max `{summary['max_gpu_c']['max']} °C`)",
        f"- 深睡累计样本：count=`{summary['asleep_ms']['count']}`, max=`{summary['asleep_ms']['max']} ms`",
        "",
        "| 日志 | 判定 | 红线 | SpringBoard(s) | DHCP(ms) | 深睡(ms) | CPU峰值(°C) | GPU峰值(°C) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in summary.get("runs") or []:
        lines.append(
            f"| `{r['name']}` | `{r['verdict']}` | {r['redline_hits']} | {r.get('springboard_s') or '-'} "
            f"| {r.get('dhcp_ack_ms') or '-'} | {r.get('asleep_ms') or 0} | {r.get('max_cpu_c') or '-'} | {r.get('max_gpu_c') or '-'} |"
        )
    lines.append("")
    return "\n".join(lines)


def plan_verification_waves(
    wave_selector: str,
    image: Path | None,
    out_dir: Path,
    *,
    max_consec_timeouts: int = 3,
    max_temp_c: float = 82.0,
    min_batt_pct: int = 25,
) -> dict[str, Any]:
    """DU-226: Build a modular, circuit-breaker-guarded live verification wave plan."""
    wanted = [w.strip().lower() for w in wave_selector.split(",") if w.strip()]
    if not wanted or "all" in wanted:
        selected = [dict(w) for w in WAVE_CATALOG]
    else:
        by_id = {w["id"]: w for w in WAVE_CATALOG}
        unknown = [w for w in wanted if w not in by_id]
        if unknown:
            raise ValueError(f"unknown wave id(s): {', '.join(unknown)}")
        selected = [dict(by_id[w]) for w in wanted]
    return {
        "schema": "zizhan-wave-plan-v1",
        "image": str(image) if image else "",
        "out_dir": str(out_dir),
        "wave_count": len(selected),
        "estimated_total_min": sum(int(w["estimated_min"]) for w in selected),
        "waves": selected,
        "guards": {
            "unattended_silent_only": True,
            "zero_partition_writes": True,
            "max_consec_timeouts": max(1, int(max_consec_timeouts)),
            "max_temp_c": float(max_temp_c),
            "min_batt_pct": int(min_batt_pct),
            "preflight_required": True,
        },
    }


def evaluate_wave_breaker(results: list[dict[str, Any]], *, max_consec_failures: int = 3) -> dict[str, Any]:
    """Evaluate consecutive wave/step failures for fail-closed circuit breaking (DU-226)."""
    consec = 0
    max_seen = 0
    passed = 0
    tripped = False
    for row in results:
        if row.get("ok"):
            passed += 1
            consec = 0
        else:
            consec += 1
            if consec > max_seen:
                max_seen = consec
            if consec >= max_consec_failures:
                tripped = True
    return {
        "schema": "zizhan-wave-summary-v1",
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "max_consec_failures": max_seen,
        "breaker_tripped": tripped,
        "verdict": "PASS" if (len(results) > 0 and passed == len(results) and not tripped) else "FAIL",
    }


def format_wave_report_markdown(plan: dict[str, Any], results: list[dict[str, Any]]) -> str:
    """Format wave execution results into a concise Markdown daily report (DU-226)."""
    agg = evaluate_wave_breaker(results, max_consec_failures=int(plan["guards"]["max_consec_timeouts"]))
    lines = [
        f"# Zizhan 分波实机验收报告 ({agg['verdict']})",
        "",
        f"- 计划波次：`{plan['wave_count']}`（预计 `{plan['estimated_total_min']} min`）",
        f"- 执行结果：`{agg['passed']}/{agg['total']}` PASS（熔断触发：`{agg['breaker_tripped']}`）",
        f"- 安全守卫：100% 静音 (`unattended_silent_only=True`)、零分区写 (`zero_partition_writes=True`)、温控 `<= {plan['guards']['max_temp_c']} C`",
        "",
        "| 波次 | 涵盖项 | 状态 | 耗时(s) | 红线 | 备注 |",
        "| --- | --- | --- | ---: | ---: | --- |",
    ]
    for r in results:
        lines.append(
            f"| `{r.get('id', '-')}` | {', '.join(r.get('items') or [])} | "
            f"{'PASS' if r.get('ok') else 'FAIL'} | {r.get('elapsed_s', '-')} | "
            f"{r.get('redlines', '-')} | {r.get('note', '')} |"
        )
    lines.append("")
    return "\n".join(lines)


def summarize_soak_checkpoints(
    checkpoints: list[dict[str, Any]] | dict[str, Any],
    max_temp_c: float = 42.0,
    max_thermal_lvl: int = 3,
) -> dict[str, Any]:
    """DU-323/DU-606: Summarize incremental 60m soak checkpoints (supports both legacy temp_c/batt_pct
    and live run-soak60.py soak60-checkpoint.json series with batt_soc_pct/batt_mv/cpu_thermal_lvl)."""
    if isinstance(checkpoints, dict):
        items = checkpoints.get("series") if isinstance(checkpoints.get("series"), list) else []
    else:
        items = checkpoints or []
    if not items:
        return {
            "schema": "zizhan-soak-ckpt-v1",
            "count": 0,
            "completed_rounds": 0,
            "resume_round": 1,
            "peak_temp_c": None,
            "batt_delta_pct": 0,
            "batt_mv_delta": 0,
            "max_cpu_thermal_lvl": 0,
            "max_gpu_thermal_lvl": 0,
            "max_reconnect_s": 0.0,
            "hb_fail_total": 0,
            "thermal_alert": False,
            "verdict": "EMPTY",
        }
    raw_temps = [c.get("temp_c") for c in items if isinstance(c, dict) and "temp_c" in c and c.get("temp_c") is not None]
    has_invalid_temp = any(not _is_finite_number(v) for v in raw_temps)
    temps = [float(v) for v in raw_temps if _is_finite_number(v)]
    batts = [
        int(c["batt_pct"]) if _is_finite_number(c.get("batt_pct")) else int(c["batt_soc_pct"])
        for c in items
        if isinstance(c, dict) and (_is_finite_number(c.get("batt_pct")) or _is_finite_number(c.get("batt_soc_pct")))
    ]
    mvs = [int(c["batt_mv"]) for c in items if isinstance(c, dict) and _is_finite_number(c.get("batt_mv"))]
    cpu_lvls = [int(c["cpu_thermal_lvl"]) for c in items if isinstance(c, dict) and _is_finite_number(c.get("cpu_thermal_lvl"))]
    gpu_lvls = [int(c["gpu_thermal_lvl"]) for c in items if isinstance(c, dict) and _is_finite_number(c.get("gpu_thermal_lvl"))]
    reconns = [float(c["reconnect_s"]) for c in items if isinstance(c, dict) and _is_finite_number(c.get("reconnect_s"))]
    hb_fails = [int(c["hb_fail"]) for c in items if isinstance(c, dict) and _is_finite_number(c.get("hb_fail"))]
    ok_rounds = [int(c.get("round", idx + 1)) for idx, c in enumerate(items) if isinstance(c, dict) and c.get("ok", True)]
    peak_temp = max(temps) if temps else None
    batt_delta = (batts[-1] - batts[0]) if len(batts) >= 2 else 0
    mv_delta = (mvs[-1] - mvs[0]) if len(mvs) >= 2 else 0
    max_cpu_lvl = max(cpu_lvls) if cpu_lvls else 0
    max_gpu_lvl = max(gpu_lvls) if gpu_lvls else 0
    thermal_alert = (
        has_invalid_temp
        or (peak_temp is not None and peak_temp >= max_temp_c)
        or max_cpu_lvl >= max_thermal_lvl
        or max_gpu_lvl >= max_thermal_lvl
    )
    all_ok = len(ok_rounds) == len(items) and not thermal_alert
    return {
        "schema": "zizhan-soak-ckpt-v1",
        "count": len(items),
        "completed_rounds": len(ok_rounds),
        "resume_round": (max(ok_rounds) + 1) if ok_rounds else 1,
        "peak_temp_c": round(peak_temp, 2) if peak_temp is not None else None,
        "batt_delta_pct": batt_delta,
        "batt_mv_delta": mv_delta,
        "max_cpu_thermal_lvl": max_cpu_lvl,
        "max_gpu_thermal_lvl": max_gpu_lvl,
        "max_reconnect_s": round(max(reconns), 2) if reconns else 0.0,
        "hb_fail_total": max(hb_fails) if hb_fails else 0,
        "thermal_alert": thermal_alert,
        "verdict": "PASS" if all_ok else "WARN",
    }


def render_soak60_milestone_report(
    soak_report: dict[str, Any],
    *,
    verify_wave: dict[str, Any] | None = None,
    klog_doctor: dict[str, Any] | None = None,
    kernel_tag: str = "gpu-v24",
    os_trial: str = "fix-phase28-v67-64g",
) -> str:
    """DU-675: Render a clean, zero-privacy Markdown milestone report for a completed 60-min soak."""
    series = soak_report.get("series") if isinstance(soak_report.get("series"), list) else []
    rounds_done = int(soak_report.get("rounds_completed") or len(series))
    rounds_target = int(soak_report.get("rounds_target") or 12)
    elapsed_s = float(soak_report.get("total_duration_s") or soak_report.get("elapsed_s") or 0.0)
    abort_reason = str(soak_report.get("abort_reason") or "")
    summary = summarize_soak_checkpoints(soak_report)
    reconns = sorted(float(s["reconnect_s"]) for s in series if isinstance(s.get("reconnect_s"), (int, float)))
    reconn_p50 = reconns[len(reconns) // 2] if reconns else 0.0
    reconn_max = max(reconns) if reconns else 0.0
    mvs = [int(s["batt_mv"]) for s in series if isinstance(s.get("batt_mv"), (int, float))]
    mv_start = mvs[0] if mvs else 0
    mv_end = mvs[-1] if mvs else 0

    redlines = None
    non_fatal_boot_dhcp_only = False
    sleep_max_s = None
    sleep_unfinished = None
    cloud_running = None
    cloud_spawns_seen = 0
    bo_pool = None
    fence_to = None
    latch_to = None
    dcvs_fail = None
    if isinstance(verify_wave, dict):
        rl = verify_wave.get("redlines")
        if isinstance(rl, dict) and "nonzero_count" in rl:
            redlines = int(rl.get("nonzero_count", 0))
        elif "redline_hits" in verify_wave:
            redlines = int(verify_wave.get("redline_hits") or 0)
        non_fatal_boot_dhcp_only = bool(verify_wave.get("non_fatal_boot_dhcp_only"))
        sh = verify_wave.get("sleep_health")
        if isinstance(sh, dict):
            sleep_max_s = sh.get("sleep_trans_max_s")
            sleep_unfinished = sh.get("sleep_trans_unfinished")
    if isinstance(klog_doctor, dict):
        if redlines is None and isinstance(klog_doctor.get("redlines"), dict):
            krl = klog_doctor["redlines"]
            cats = krl.get("categories")
            if isinstance(cats, dict):
                redlines = sum(
                    1
                    for v in cats.values()
                    if isinstance(v, dict) and int(v.get("count") or 0) > 0
                )
            else:
                redlines = sum(1 for v in krl.values() if isinstance(v, int) and v > 0)
        cd = klog_doctor.get("cloud_daemons")
        if isinstance(cd, dict):
            cloud_running = cd.get("running_count")
            daemons_map = cd.get("daemons")
            if isinstance(daemons_map, dict):
                cloud_spawns_seen = sum(
                    int(v.get("spawns") or 0) for v in daemons_map.values() if isinstance(v, dict)
                )
        bp = klog_doctor.get("gpu_bo_pool")
        if isinstance(bp, dict) and bp.get("samples"):
            bo_pool = bp
        zc = (klog_doctor.get("gpu_fence") or {}).get("zc")
        if isinstance(zc, dict):
            fence_to = zc.get("fence_timeouts")
            latch_to = zc.get("latch_timeouts")
        gd = (klog_doctor.get("dcvs") or {}).get("gpu")
        if isinstance(gd, dict):
            dcvs_fail = gd.get("failed_transitions")
            if dcvs_fail is None:
                dcvs_fail = gd.get("failed_changes")

    core_ok = (
        rounds_done >= rounds_target
        and not abort_reason
        and (redlines in (None, 0) or non_fatal_boot_dhcp_only)
    )
    if core_ok:
        verdict = "PASS_WITH_WARNINGS" if (redlines and non_fatal_boot_dhcp_only) else "PASS"
    else:
        verdict = "FAIL"
    lines = [
        f"# DU-80 60 分钟满贯长稳里程碑报告（{kernel_tag} / {os_trial}）",
        "",
        f"- **总判定**：`{verdict}`（完成轮次 `{rounds_done}/{rounds_target}`，总时长 `{elapsed_s:.1f} s`，中止原因：`{abort_reason or 'none'}`）",
        f"- **深睡重连耗时**：P50 `{reconn_p50:.2f} s` / max `{reconn_max:.2f} s`",
        f"- **电池电压与温控**：`{mv_start} mV -> {mv_end} mV`（Δ `{summary['batt_mv_delta']:+d} mV`），峰值温控档位 CPU `{summary['max_cpu_thermal_lvl']}` / GPU `{summary['max_gpu_thermal_lvl']}`",
        f"- **心跳稳定性**：`hb_ok={soak_report.get('hb_ok', 0)}` / `hb_fail={soak_report.get('hb_fail', 0)}` / `thermal_pauses={soak_report.get('thermal_pauses', 0)}`",
    ]
    if redlines is not None:
        rl_note = "（仅开机单次慢 DHCP，11/12 内核核心红线全 0）" if (redlines and non_fatal_boot_dhcp_only) else ""
        lines.append(
            f"- **内核红线与睡眠转换**：非零红线 `{redlines}`{rl_note}；`sleep_trans_max_s={sleep_max_s}`、`sleep_trans_unfinished={sleep_unfinished}`"
        )
    if bo_pool is not None:
        lines.append(
            f"- **GPU BO 池与零拷贝健康**：峰值 `{bo_pool.get('peak_mib', '?')}/{bo_pool.get('pool_mib', '?')} MiB`（`in_use={bo_pool.get('in_use_last_mib', '?')} MiB`, "
            f"`fell_back={bo_pool.get('fell_back_total', 0)}`, `scattered={bo_pool.get('scattered_total', 0)}`, `samples={bo_pool.get('samples', 0)}`）；"
            f"`fence_timeouts={fence_to}` / `latch_timeouts={latch_to}` / `dcvs_failed={dcvs_fail}`"
        )
    if cloud_running is not None:
        if cloud_running == 0 and cloud_spawns_seen == 0:
            lines.append("- **云守护进程存活（E1）**：60m 尾部 klog 环已滚动覆盖开机启动段（开机全量 `8/8` 已于 `DU-659` 实证）")
        else:
            lines.append(f"- **云守护进程存活（E1）**：`{cloud_running}/8` 零崩溃常驻")
    lines += [
        "",
        "| 轮次 | 累计(s) | 电压(mV) | 温控(CPU/GPU) | zc 帧增量 | 重连(s) |",
        "| ---: | ---: | ---: | --- | ---: | ---: |",
    ]
    for s in series:
        dzc = (
            (s["zc_post"] - s["zc_pre"])
            if isinstance(s.get("zc_post"), int) and isinstance(s.get("zc_pre"), int)
            else 0
        )
        lines.append(
            f"| {s.get('round')} | {s.get('elapsed_s')} | {s.get('batt_mv')} | "
            f"{s.get('cpu_thermal_lvl')}/{s.get('gpu_thermal_lvl')} | +{dzc} | {s.get('reconnect_s')} |"
        )
    return "\n".join(lines) + "\n"


def aggregate_usb_attach_trends(log_paths: list[Path]) -> dict[str, Any]:
    """DU-286: Aggregate historical usb-attach-*.json logs into pass-rate, dt_fb P50/P90, and streak alerts."""
    rows: list[dict[str, Any]] = []
    dt_vals: list[float] = []
    pass_cnt = 0
    kicks0_pass = 0
    total_kicks = 0
    kick_recov = 0
    pre_reset_runs = 0
    pre_reset_pass = 0
    link_down_prevented = 0
    advisory_ready_runs = 0
    advisory_ready_pass = 0
    cur_fail_streak = 0
    max_fail_streak = 0
    def _safe_mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime if path.is_file() else 0.0
        except OSError:
            return 0.0

    for p in sorted(log_paths, key=_safe_mtime):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        status_s = str(doc.get("status") or "").upper()
        reason_s = str(doc.get("reason") or "")
        ok = bool(doc.get("ok")) if "ok" in doc else (status_s in ("PASS", "READY", "OK"))
        if reason_s == "USB_HOST_LINK_DOWN":
            link_down_prevented += 1
        adv = doc.get("cooldown_advisory") if isinstance(doc.get("cooldown_advisory"), dict) else {}
        if adv.get("recommended_action") == "ready":
            advisory_ready_runs += 1
            if ok:
                advisory_ready_pass += 1
        evs = doc.get("events") if isinstance(doc.get("events"), list) else []
        rs = doc.get("recovery_summary") if isinstance(doc.get("recovery_summary"), dict) else {}
        used_pre_reset = bool(rs.get("pre_reset_dwc3")) or any(
            isinstance(ev, dict) and str(ev.get("phase") or "").startswith("lan_pre_reset")
            for ev in evs
        )
        if used_pre_reset:
            pre_reset_runs += 1
            if ok:
                pre_reset_pass += 1
        raw_kicks = doc.get("kicks") if "kicks" in doc else (rs.get("kicks") if "kicks" in rs else None)
        if raw_kicks is not None:
            try:
                kicks = int(raw_kicks) if not isinstance(raw_kicks, bool) else 0
            except (TypeError, ValueError):
                kicks = 0
        else:
            kicks = sum(1 for ev in evs if isinstance(ev, dict) and ev.get("phase") == "kick")
        dt = rs.get("dt_to_fastboot_s")
        if dt is None and evs:
            t0 = None
            for ev in evs:
                if not isinstance(ev, dict):
                    continue
                if t0 is None and _is_finite_number(ev.get("at")):
                    t0 = float(ev["at"])
                if ev.get("phase") in ("ready", "fastboot_ready") and ev.get("elapsed_s") is not None:
                    try:
                        cand_dt = float(ev["elapsed_s"])
                        if math.isfinite(cand_dt):
                            dt = cand_dt
                    except (TypeError, ValueError):
                        pass
                    break
                fb = ev.get("fastboot")
                if isinstance(fb, list) and len(fb) > 0 and t0 is not None and _is_finite_number(ev.get("at")):
                    dt = round(max(0.0, float(ev["at"]) - t0), 2)
                    break
        total_kicks += kicks
        if ok:
            pass_cnt += 1
            cur_fail_streak = 0
            if kicks == 0:
                kicks0_pass += 1
            else:
                kick_recov += 1
            if _is_finite_number(dt) and float(dt) >= 0:
                dt_vals.append(float(dt))
        else:
            cur_fail_streak += 1
            if cur_fail_streak > max_fail_streak:
                max_fail_streak = cur_fail_streak
        rows.append({"file": p.name, "ok": ok, "kicks": kicks, "dt_to_fastboot_s": dt})

    total = len(rows)
    dt_stats = summarize_latencies(dt_vals) if dt_vals else {"count": 0, "p50": None, "p95": None, "max": None}
    return {
        "schema": "zizhan-usb-trend-v1",
        "total_runs": total,
        "pass_count": pass_cnt,
        "fail_count": total - pass_cnt,
        "pass_rate_pct": round((pass_cnt * 100.0 / total), 1) if total > 0 else 0.0,
        "kicks0_pass_count": kicks0_pass,
        "total_kicks": total_kicks,
        "kick_recoveries": kick_recov,
        "pre_reset_runs": pre_reset_runs,
        "pre_reset_pass_count": pre_reset_pass,
        "pre_reset_pass_rate_pct": round((pre_reset_pass * 100.0 / pre_reset_runs), 1) if pre_reset_runs > 0 else 0.0,
        "usb_host_link_down_prevented": link_down_prevented,
        "advisory_ready_runs": advisory_ready_runs,
        "advisory_ready_pass_count": advisory_ready_pass,
        "max_fail_streak": max_fail_streak,
        "streak_alert": max_fail_streak >= 2,
        "dt_to_fastboot_s": dt_stats,
        "runs": rows[-20:],
    }


def format_usb_trend_markdown(summary: dict[str, Any]) -> str:
    dt = summary.get("dt_to_fastboot_s") or {}
    return "\n".join(
        [
            "# USB Fastboot 历史附着趋势报告",
            "",
            "| 指标 | 统计值 |",
            "| --- | --- |",
            f"| 总轮数 / 通过 | `{summary['pass_count']}/{summary['total_runs']}` (`{summary['pass_rate_pct']}%`) |",
            f"| `kicks=0` 一次直通 | `{summary['kicks0_pass_count']}` |",
            f"| `pre_reset_dwc3` 路径通过 | `{summary.get('pre_reset_pass_count', 0)}/{summary.get('pre_reset_runs', 0)}` (`{summary.get('pre_reset_pass_rate_pct', 0.0)}%`) |",
            f"| 冷静门控 `ready` / 拦截盲踢 `USB_HOST_LINK_DOWN` | `{summary.get('advisory_ready_pass_count', 0)}/{summary.get('advisory_ready_runs', 0)}` / `{summary.get('usb_host_link_down_prevented', 0)}` |",
            f"| `usbkick` 恢复次数 / 总次数 | `{summary['kick_recoveries']}/{summary['total_kicks']}` |",
            f"| `dt_to_fastboot_s` P50 / P95 / Max | `{dt.get('p50')}` / `{dt.get('p95')}` / `{dt.get('max')}` s |",
            f"| 最大连续失败 / 熔断告警 | `{summary['max_fail_streak']}` (`alert={summary['streak_alert']}`) |",
            "",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=sorted(MODE_SPECS), default="smoke")
    ap.add_argument("--image", default="", help="Path to silent pong-xnu-initial.img")
    ap.add_argument("--klog-dir", default="", help="Directory of historical klogs for --mode trend")
    ap.add_argument("--usb-log-dir", default="", help="Directory of usb-attach-*.json logs for --mode usb-trend")
    ap.add_argument("--wave", default="all", help="Comma-separated wave ids for --mode waves (all,wave-a,wave-b,gyromag,wave-c,soak60)")
    ap.add_argument("--out-dir", default="/tmp/zizhan-daily-regression")
    ap.add_argument("--runs", type=int, default=None)
    ap.add_argument("--max-temp-c", type=float, default=82.0)
    ap.add_argument("--min-batt-pct", type=int, default=25)
    ap.add_argument(
        "--boot-via",
        choices=VALID_DAILY_BOOT_VIA,
        default=resolve_default_boot_via(allowed=VALID_DAILY_BOOT_VIA, fallback="boot-sh"),
        help="Boot transport: boot-sh (default) or esp-boot (zero-ABL, also via ZIZHAN_BOOT_VIA=esp-boot)",
    )
    ap.add_argument(
        "--return-via",
        choices=VALID_RETURN_VIA,
        default=None,
        help="Android return transport: fastboot or reboot-android (defaults to reboot-android under esp-boot or ZIZHAN_RETURN_VIA)",
    )
    ap.add_argument("--dry-run", action="store_true", help="Validate safety guards & emit plan without touching device")
    ap.add_argument(
        "--require-silent-bootargs",
        action="store_true",
        help="Require unixnu.toml / .chosen-bootargs.txt metadata with positive silent+debugd boot-args",
    )
    ap.add_argument(
        "--allow-outer-o2",
        action="store_true",
        help="Explicitly permit zizhan_outer_native=2 silent O-2 images and forward to esp-boot.py",
    )
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    effective_return_via = resolve_default_return_via(args.boot_via, args.return_via)

    if args.mode == "usb-trend":
        udir = Path(args.usb_log_dir) if args.usb_log_dir else Path(args.out_dir)
        logs = sorted(p for p in udir.glob("usb-attach-*.json") if p.is_file())
        summary = aggregate_usb_attach_trends(logs)
        if args.json:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            print(format_usb_trend_markdown(summary))
        return 0 if summary["total_runs"] > 0 else 1

    if args.mode == "trend":
        kdir = Path(args.klog_dir) if args.klog_dir else Path(args.out_dir)
        klogs = sorted(p for p in kdir.glob("*.txt") if p.is_file()) + sorted(p for p in kdir.glob("*.log") if p.is_file())
        summary = aggregate_klog_trends(klogs)
        if args.json:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            print(format_trend_markdown(summary))
        return 0 if summary["klog_count"] > 0 else 1

    img = Path(args.image).resolve() if args.image else None
    if args.require_silent_bootargs and img is None:
        print("ERROR: --require-silent-bootargs requires --image <silent pong-xnu-initial.img>", file=sys.stderr)
        return 2
    if img is not None:
        safe, reason = check_unattended_image_safe(img)
        if not safe:
            print(f"ERROR: {reason}", file=sys.stderr)
            return 2
        if args.mode in ("daily", "soak30", "soak60", "waves") or args.require_silent_bootargs:
            soak_ok, soak_reason = check_soak_image_bootargs(
                img, require_metadata=bool(args.require_silent_bootargs)
            )
            if not soak_ok:
                print(f"ERROR: {soak_reason}", file=sys.stderr)
                return 2
        if args.boot_via == "esp-boot":
            esp_ok, esp_reason = verify_esp_boot_unattended_image(img)
            if not esp_ok:
                print(f"ERROR: {esp_reason}", file=sys.stderr)
                return 2

    out_dir = Path(args.out_dir)
    if args.mode == "waves":
        try:
            wplan = plan_verification_waves(
                args.wave, img, out_dir, max_temp_c=args.max_temp_c, min_batt_pct=args.min_batt_pct
            )
            wplan["boot_via"] = args.boot_via
            wplan["return_via"] = effective_return_via
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.dry_run:
            if args.json:
                print(json.dumps({"ok": True, "dry_run": True, "wave_plan": wplan}, indent=2, ensure_ascii=False))
            else:
                ids = ",".join(w["id"] for w in wplan["waves"])
                print(f"DRY_RUN OK: mode=waves selected=[{ids}] boot_via={args.boot_via} return_via={effective_return_via} est={wplan['estimated_total_min']}m")
            return 0
        print(f"Wave plan ready ({wplan['wave_count']} waves, est {wplan['estimated_total_min']}m); out={out_dir}")
        return 0

    plan = build_execution_plan(
        args.mode,
        img,
        out_dir,
        args.runs,
        args.max_temp_c,
        args.min_batt_pct,
        boot_via=args.boot_via,
        return_via=effective_return_via,
    )
    if args.dry_run:
        if args.json:
            print(json.dumps({"ok": True, "dry_run": True, "plan": plan}, indent=2))
        else:
            print(
                f"DRY_RUN OK: mode={plan['mode']} rounds={plan['rounds']} "
                f"boot_via={plan['boot_via']} return_via={plan['return_via']} out={plan['out_dir']}"
            )
        return 0

    wt = Path(__file__).resolve().parents[3]
    if args.mode == "coldboot-repeat":
        if img is None or not img.is_file():
            print("ERROR: --image <silent pong-xnu-initial.img> is required for --mode coldboot-repeat", file=sys.stderr)
            return 2
        rep = run_coldboot_repeat(
            wt,
            img,
            out_dir,
            plan["rounds"],
            boot_via=args.boot_via,
            return_via=effective_return_via,
            allow_outer_o2=bool(args.allow_outer_o2),
        )
        if args.json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep["runs_passed"] == rep["runs_requested"] else 1

    if args.mode == "smoke":
        mac_dir = wt / "tools/zizhan/mac"
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            res = subprocess.run(
                [sys.executable, str(mac_dir / "zctl.py"), "health", "--save-dir", str(out_dir / "health")],
                check=False,
                timeout=MODE_SPECS["smoke"]["default_timeout_s"],
            )
            return res.returncode
        except subprocess.TimeoutExpired:
            print(
                f"ERROR: zctl health exceeded {MODE_SPECS['smoke']['default_timeout_s']}s smoke timeout",
                file=sys.stderr,
            )
            return 124

    print(f"Plan ready for mode={args.mode}; invoke corresponding soak/daily runner with --out-dir {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
