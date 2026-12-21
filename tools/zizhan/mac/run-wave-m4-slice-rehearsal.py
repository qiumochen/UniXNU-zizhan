#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-11: Automated 100%-silent M4 [[block_slice]] kernel-less RAM shell rehearsal runner.

Chains PR #84's three M4 primitives into one bounded, zero-partition-write wave:
  1. `zizhan-esp-stage.py` strong Stage-2 FAT32 `esp.img` verification:
     - `verify_fat32_esp_image(..., strict_macho=True, check_unattended=True, allow_attended=False)`
     - Self-contained Stage-2 `EFI/BOOT/BOOTAA64.EFI` and `EFI/UniXNU/DarwinBoot24.efi` (`[[driver]]`)
     - Dual-slot `xnu` entries with `cpus=8`, explicit `zizhan_pulse_dry=1 zizhan_haptics_dry=1`,
       bounded `pong_autoreset` in `[180, 900]`, and zero `attended` flags.
  2. `esp-sync.py --mode sync --storage-backend pinned-raw --recreate-unpinned --img <esp.img>`
     to obtain pinned contiguous `userdata_phys_offset_bytes` and `userdata_length_bytes`.
  3. `build-m4-slice-shell.py` to pack the compact ~5.8 MiB RAM-only `pong-m4-slice-shell.img`
     (`contains_xnu == False`) and boot it via `fastboot boot` (pure RAM, zero partition writes).

Supports `--dry-run` (zero device touch, offline shell pack + zero-XNU audit -> `DRY_RUN OK`)
and three device phases (`--phase {all,sync-and-build-shell,boot-prebuilt-shell}`):
  - `sync-and-build-shell`: sync pinned raw ESP, build shell image, write `prebuilt-shell.json`,
    and run 1x clean `lan-rescue.py reboot` when raw blocks were modified so the phone cools down.
  - `boot-prebuilt-shell`: zero-write direct `fastboot boot` of the prebuilt shell after cooldown
    (`uptime_s >= 2460`, `batt_temp <= 36.0C`), prove iPadOS `:8089` came up via external UFS ESP,
    capture lock/home screenshots + klog + `zizhan-klog-doctor.py` (0/13 redlines) +
    `zizhan-crash-triage.py` (`blocking=0`), and return cleanly to stock Android.
  - `all`: runs both stages (stopping cleanly after reboot when raw blocks were just written unless
    `--allow-immediate-boot-after-sync` is explicitly passed).

Default `ZIZHAN_BOOT_NO_RETRY=1`: zero blind retries on `NO_FASTBOOT`, always atomically writes
`summary.json`.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
MIN_COOLDOWN_S = 2460
MAX_BATT_TEMP_C = 36.0
AUTORESET_MIN_S = 180
AUTORESET_MAX_S = 900
MAX_SHELL_IMAGE_BYTES = 16 * 1024 * 1024
STAGE2_BOOT_EFI_REL = "EFI/BOOT/BOOTAA64.EFI"
STAGE2_DRIVER_EFI_REL = "EFI/UniXNU/DarwinBoot24.efi"
STAGE2_DRIVER_NAME = "DarwinBoot24.efi"
DEFAULT_DRY_RUN_SLICE_OFFSET = 0x10000000

# Verified raw 2160x1916 inner-panel coordinates in wori=4 (matching run-wave-obs15-16.py):
WORI4_CC_PULL_SWIPE = (40, 180, 640, 180)
WORI4_ORIENT_LOCK_TAP = (584, 642)
WORI4_CC_DISMISS_TAP = (1750, 1500)

RE_ORIENT_STATUS = re.compile(
    r"Zizhan scene18:\s+(?:orient-status|boot orient state)\s+"
    r"locked=(-?\d+)\s+lock_ori=(-?\d+)\s+active_ori=(-?\d+)"
    r"(?:\s+cc_state=(-?\d+))?(?:\s+healed=(\d+))?(?:\s+fold_flag=(\d+))?"
    r"(?:\s+home_ori=(-?\d+))?(?:\s+sb_ori=(-?\d+))?(?:\s+cc_ori=(-?\d+))?"
)


def parse_last_orient_status(klog_text: str) -> dict[str, int] | None:
    """Return the latest parsed `Zizhan scene18: orient-status|boot orient state` record."""
    matches = list(RE_ORIENT_STATUS.finditer(klog_text or ""))
    if not matches:
        return None
    m = matches[-1]
    rec: dict[str, int] = {
        "locked": int(m.group(1)),
        "lock_ori": int(m.group(2)),
        "active_ori": int(m.group(3)),
        "cc_state": int(m.group(4)) if m.group(4) is not None else -1,
        "healed": int(m.group(5)) if m.group(5) is not None else 0,
        "fold_flag": int(m.group(6)) if m.group(6) is not None else -1,
    }
    if m.group(7) is not None:
        rec["home_ori"] = int(m.group(7))
    if m.group(8) is not None:
        rec["sb_ori"] = int(m.group(8))
    if m.group(9) is not None:
        rec["cc_ori"] = int(m.group(9))
    return rec


def now_cst() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S CST")


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_sibling_module(script_name: str):
    path = Path(__file__).resolve().parent / script_name
    mod_name = "zizhan_m4_rehearsal_" + script_name.replace("-", "_").replace(".py", "")
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load sibling module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _default_run_cmd(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


def _parse_int_val(raw: str) -> int | None:
    try:
        return int(raw.strip(), 0)
    except (ValueError, AttributeError):
        return None


def verify_m4_stage2_esp_image(
    esp_img: Path,
    *,
    strict_macho: bool = True,
    require_dual_slot: bool = True,
) -> dict[str, Any]:
    """Strictly verify a self-contained Stage-2 FAT32 `esp.img` for UAT-11 unattended M4 rehearsal."""
    esp_img = Path(esp_img)
    if esp_img.is_symlink() or not esp_img.is_file():
        raise ValueError(f"ESP image not found or symlink: {esp_img}")

    stage = _load_sibling_module("zizhan-esp-stage.py")
    vfat = stage.verify_fat32_esp_image(
        esp_img,
        strict_macho=strict_macho,
        check_unattended=True,
        require_explicit_dry_flags=True,
        allow_attended=False,
    )
    if vfat.get("attended") is True:
        raise ValueError("refusing attended ESP image in UAT-11 unattended rehearsal")

    files_map = vfat.get("files") or {}
    if STAGE2_BOOT_EFI_REL not in files_map:
        raise ValueError(f"ESP image missing Stage-2 bootloader {STAGE2_BOOT_EFI_REL}")
    if STAGE2_DRIVER_EFI_REL not in files_map:
        raise ValueError(f"ESP image missing Stage-2 driver {STAGE2_DRIVER_EFI_REL}")

    _, _, small_blobs = stage.inspect_fat32_esp_image(esp_img)
    toml_raw = small_blobs.get("EFI/UniXNU/unixnu.toml")
    if toml_raw is None:
        raise ValueError("ESP image missing EFI/UniXNU/unixnu.toml")
    toml_text = toml_raw.decode("utf-8")
    doc = stage.parse_unixnu_toml_entries(toml_text)

    # Verify [[driver]] explicitly registers DarwinBoot24.efi
    drivers = doc.get("driver")
    has_driver_entry = False
    if isinstance(drivers, list):
        for drv in drivers:
            if not isinstance(drv, dict):
                continue
            for key in ("file", "path"):
                val = str(drv.get(key) or "").strip()
                if val == STAGE2_DRIVER_NAME or val.endswith("/" + STAGE2_DRIVER_NAME):
                    has_driver_entry = True
                    break
    if not has_driver_entry:
        raise ValueError(f"unixnu.toml missing [[driver]] entry for {STAGE2_DRIVER_NAME}")

    entries = doc.get("entry") or []
    xnu_entries = [e for e in entries if isinstance(e, dict) and e.get("type") == "xnu"]
    if not xnu_entries:
        raise ValueError("unixnu.toml contains no type='xnu' entries")
    if require_dual_slot and len(xnu_entries) < 2:
        raise ValueError(f"expected dual-slot ESP (>=2 xnu entries), got {len(xnu_entries)}")

    checked_slots: list[dict[str, Any]] = []
    for idx, ent in enumerate(xnu_entries):
        slot_id = str(ent.get("id") or f"entry[{idx}]")
        args_str = str(ent.get("args") or "")
        tokens = [t for t in args_str.split() if t]
        if not tokens:
            raise ValueError(f"slot {slot_id!r} has empty boot args")

        cpus_vals: list[int] = []
        autoreset_vals: list[int] = []
        pulse_vals: list[int] = []
        haptics_vals: list[int] = []

        for tok in tokens:
            low = tok.lower()
            if "attended" in low:
                raise ValueError(f"slot {slot_id!r} contains forbidden attended token: {tok!r}")
            if low.startswith("zizhan_user_present=") and tok != "zizhan_user_present=0":
                raise ValueError(f"slot {slot_id!r} contains forbidden user_present token: {tok!r}")
            if tok.startswith("cpus="):
                v = _parse_int_val(tok.split("=", 1)[1])
                if v is None:
                    raise ValueError(f"slot {slot_id!r} has malformed cpus token: {tok!r}")
                cpus_vals.append(v)
            elif tok.startswith("pong_autoreset="):
                v = _parse_int_val(tok.split("=", 1)[1])
                if v is None:
                    raise ValueError(f"slot {slot_id!r} has malformed pong_autoreset token: {tok!r}")
                autoreset_vals.append(v)
            elif tok.startswith("zizhan_pulse_dry="):
                v = _parse_int_val(tok.split("=", 1)[1])
                if v is None:
                    raise ValueError(f"slot {slot_id!r} has malformed zizhan_pulse_dry token: {tok!r}")
                pulse_vals.append(v)
            elif tok.startswith("zizhan_haptics_dry="):
                v = _parse_int_val(tok.split("=", 1)[1])
                if v is None:
                    raise ValueError(f"slot {slot_id!r} has malformed zizhan_haptics_dry token: {tok!r}")
                haptics_vals.append(v)

        if not cpus_vals or any(v != 8 for v in cpus_vals):
            raise ValueError(f"slot {slot_id!r} requires cpus=8, got {cpus_vals!r}")
        if not pulse_vals or any(v != 1 for v in pulse_vals):
            raise ValueError(f"slot {slot_id!r} requires explicit zizhan_pulse_dry=1, got {pulse_vals!r}")
        if not haptics_vals or any(v != 1 for v in haptics_vals):
            raise ValueError(f"slot {slot_id!r} requires explicit zizhan_haptics_dry=1, got {haptics_vals!r}")
        if not autoreset_vals or any(v < AUTORESET_MIN_S or v > AUTORESET_MAX_S for v in autoreset_vals):
            raise ValueError(
                f"slot {slot_id!r} requires pong_autoreset in [{AUTORESET_MIN_S}, {AUTORESET_MAX_S}], "
                f"got {autoreset_vals!r}"
            )

        checked_slots.append(
            {
                "id": slot_id,
                "path": str(ent.get("path") or ""),
                "cpus": cpus_vals[-1],
                "pong_autoreset_s": autoreset_vals[-1],
                "zizhan_pulse_dry": pulse_vals[-1],
                "zizhan_haptics_dry": haptics_vals[-1],
                "cmdline_bytes": len(args_str.encode("utf-8")),
            }
        )

    return {
        "ok": True,
        "esp_img": str(esp_img),
        "size_bytes": vfat["size_bytes"],
        "sha256": vfat["sha256"],
        "dual_slot": vfat["dual_slot"],
        "verified_files": vfat["verified_files"],
        "stage2_boot_efi": files_map[STAGE2_BOOT_EFI_REL],
        "stage2_driver_efi": files_map[STAGE2_DRIVER_EFI_REL],
        "slots": checked_slots,
    }


def build_and_verify_slice_shell(
    *,
    boot_template: Path,
    slice_offset: int,
    slice_length: int,
    out_dir: Path,
    slice_partition: str = "userdata",
    slice_name: str = "zizhan-esp",
    timeout_s: int = 1,
    stage1_boot_efi: Path | None = None,
    prebuilt_chainloader_efi: Path | None = None,
    clang_bin: str | None = None,
) -> dict[str, Any]:
    """Build the kernel-less M4 Stage-1 shell via `build-m4-slice-shell.py` and verify invariants."""
    shell_mod = _load_sibling_module("build-m4-slice-shell.py")
    manifest = shell_mod.build_m4_slice_shell(
        boot_template=Path(boot_template),
        slice_offset=slice_offset,
        slice_length=slice_length,
        out_dir=Path(out_dir),
        slice_partition=slice_partition,
        slice_name=slice_name,
        timeout_s=timeout_s,
        stage1_boot_efi=stage1_boot_efi,
        prebuilt_chainloader_efi=prebuilt_chainloader_efi,
        clang_bin=clang_bin,
    )
    if manifest.get("contains_xnu") is not False:
        raise ValueError(f"M4 slice shell unexpectedly contains XNU: contains_xnu={manifest.get('contains_xnu')!r}")
    if manifest.get("zero_partition_write_enforced") is not True:
        raise ValueError("M4 slice shell manifest missing zero_partition_write_enforced=True")
    shell_img = Path(out_dir) / str(manifest["output_image"])
    if not shell_img.is_file():
        raise ValueError(f"Missing generated M4 slice shell image: {shell_img}")
    img_bytes = shell_img.stat().st_size
    if img_bytes <= 0 or img_bytes > MAX_SHELL_IMAGE_BYTES:
        raise ValueError(f"Unexpected M4 slice shell size {img_bytes} bytes (limit {MAX_SHELL_IMAGE_BYTES})")
    fat_files = (manifest.get("stage1_fat") or {}).get("files") or {}
    for rel in fat_files:
        if rel.lower().endswith((".macho", ".adt")):
            raise ValueError(f"Forbidden XNU/ADT payload found in Stage-1 FAT: {rel}")
    return {
        "ok": True,
        "shell_img": str(shell_img),
        "image_bytes": img_bytes,
        "image_sha256": manifest["image_sha256"],
        "contains_xnu": False,
        "stage1_boot_efi_included": bool(manifest.get("stage1_boot_efi_included")),
        "slice": manifest["slice"],
        "manifest": manifest,
    }


def _parse_android_lan_status(stdout_text: str) -> dict[str, Any]:
    doc = json.loads(stdout_text)
    if not isinstance(doc, dict):
        raise ValueError("malformed lan-rescue status JSON (expected object)")
    os_name = str(doc.get("os") or (doc.get("status") or {}).get("os") or "").strip().lower()
    st_obj = doc.get("status") if isinstance(doc.get("status"), dict) else doc
    if not os_name and st_obj.get("uptime_s") is not None:
        os_name = "android"
    uptime_s = int(st_obj.get("uptime_s", 0))
    batt_temp_c: float | None = None
    if st_obj.get("batt_temp_dc") is not None:
        batt_temp_c = float(st_obj["batt_temp_dc"]) / 10.0
    elif st_obj.get("batt_temp_c") is not None:
        batt_temp_c = float(st_obj["batt_temp_c"])
    return {
        "os": os_name,
        "uptime_s": uptime_s,
        "batt_temp_c": batt_temp_c,
        "raw": doc,
    }


def _check_android_preflight(
    *,
    env: dict[str, str],
    max_batt_temp_c: float,
    min_cooldown_s: int | None,
    run_cmd_fn: Callable[..., Any],
) -> dict[str, Any]:
    st = run_cmd_fn(
        [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
        env=env,
        timeout=15,
    )
    if getattr(st, "returncode", 1) != 0 or not (getattr(st, "stdout", "") or "").strip():
        raise RuntimeError(
            f"lan-rescue status failed rc={getattr(st, 'returncode', 1)}: {(getattr(st, 'stderr', '') or '').strip()}"
        )
    parsed = _parse_android_lan_status(st.stdout)
    if parsed["os"] != "android":
        raise RuntimeError(f"Expected Android on :8090 before M4 rehearsal, got os={parsed['os']!r}")
    if parsed["batt_temp_c"] is not None and parsed["batt_temp_c"] > max_batt_temp_c:
        raise RuntimeError(f"Battery temp violation: {parsed['batt_temp_c']:.1f}C > {max_batt_temp_c:.1f}C")
    if min_cooldown_s is not None and parsed["uptime_s"] < min_cooldown_s:
        raise RuntimeError(f"Cooldown violation: uptime_s={parsed['uptime_s']} < {min_cooldown_s}s")
    return parsed


def _run_esp_sync_pinned_raw(
    *,
    esp_img: Path,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any],
    serial: str | None = None,
) -> dict[str, Any]:
    cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/zizhan/mac/esp-sync.py"),
        "--mode",
        "sync",
        "--storage-backend",
        "pinned-raw",
        "--recreate-unpinned",
        "--img",
        str(esp_img),
    ]
    if serial:
        cmd.extend(["-s", serial])
    res = run_cmd_fn(cmd, env=env, timeout=300)
    if getattr(res, "returncode", 1) != 0:
        detail = ((getattr(res, "stderr", "") or "") + "\n" + (getattr(res, "stdout", "") or "")).strip()
        raise RuntimeError(f"esp-sync pinned-raw failed rc={getattr(res, 'returncode', 1)}: {detail[-500:]}")
    raw_out = (getattr(res, "stdout", "") or "").strip()
    doc = json.loads(raw_out)
    if not isinstance(doc, dict) or doc.get("ok") is not True:
        raise RuntimeError(f"esp-sync pinned-raw did not report ok=True: {raw_out[:300]}")
    off = doc.get("userdata_phys_offset_bytes")
    length = doc.get("userdata_length_bytes")
    if not isinstance(off, int) or off <= 0 or (off % 4096) != 0:
        raise RuntimeError(f"Invalid userdata_phys_offset_bytes from esp-sync: {off!r}")
    if not isinstance(length, int) or length <= 0 or (length % 4096) != 0:
        raise RuntimeError(f"Invalid userdata_length_bytes from esp-sync: {length!r}")
    return doc


def evaluate_m4_rehearsal_verdict(
    *,
    shell_contains_xnu: bool,
    debugd_online: bool,
    shots: list[dict[str, Any]],
    doctor_report: dict[str, Any],
    triage_report: dict[str, Any],
    klog_bytes: int,
    health_rc: int = 0,
    orient_lock_clear: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute strict UAT-11 M4 slice rehearsal verdict."""
    failure_reasons: list[str] = []
    if shell_contains_xnu:
        failure_reasons.append("shell_contains_xnu")
    if not debugd_online:
        failure_reasons.append("debugd_8089_not_online")

    shots_total = len(shots)
    shots_ok = sum(1 for s in shots if s.get("ok") is True)
    if shots_total < 2 or shots_ok != shots_total:
        failure_reasons.append(f"shots_invalid:{shots_ok}/{shots_total}")

    doc_verdict = str(doctor_report.get("overall_verdict") or doctor_report.get("verdict") or "")
    redlines = doctor_report.get("redlines") or {}
    if isinstance(redlines, dict):
        total_redlines = redlines.get("total_redline_hits")
        if total_redlines is None:
            cats = redlines.get("categories") if isinstance(redlines.get("categories"), dict) else redlines
            total_redlines = sum(
                int(v.get("count", 0)) for v in cats.values() if isinstance(v, dict)
            )
        total_redlines = int(total_redlines)
        redline_cats = len(redlines.get("categories") or {}) if isinstance(redlines.get("categories"), dict) else 13
    else:
        total_redlines = 0 if doc_verdict == "PASS" else 1
        redline_cats = 13

    if doc_verdict != "PASS" or total_redlines != 0:
        failure_reasons.append(f"klog_doctor_failed:verdict={doc_verdict},redlines={total_redlines}")

    blocking_crashes = int(triage_report.get("blocking_crash_count", -1))
    if blocking_crashes != 0:
        failure_reasons.append(f"blocking_crashes:{blocking_crashes}")

    if klog_bytes <= 0:
        failure_reasons.append("empty_klog")
    if health_rc != 0:
        failure_reasons.append(f"zctl_health_rc:{health_rc}")

    checks = {
        "shell_zero_xnu_ok": not shell_contains_xnu,
        "ipados_8089_online_ok": bool(debugd_online),
        "shots_lock_home_nonblack_ok": shots_total >= 2 and shots_ok == shots_total,
        "klog_nonempty_ok": klog_bytes > 0,
        "klog_doctor_zero_redlines_ok": doc_verdict == "PASS" and total_redlines == 0,
        "crash_triage_zero_blocking_ok": blocking_crashes == 0,
        "zctl_health_ok": health_rc == 0,
    }
    if orient_lock_clear is not None and orient_lock_clear.get("requested") is True:
        clear_ok = orient_lock_clear.get("ok") is True
        checks["orient_lock_clear_ok"] = clear_ok
        if not clear_ok:
            failure_reasons.append("orient_lock_clear_failed")
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "failure_reasons": failure_reasons,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "doctor_verdict": doc_verdict,
        "redline_hits": total_redlines,
        "redline_categories": redline_cats,
        "blocking_crash_count": blocking_crashes,
        "crash_count": int(triage_report.get("crash_count", 0) or 0),
    }


def run_m4_ios_verification(
    *,
    host: str,
    out_dir: Path,
    zctl_fn: Callable[..., Any],
    env: dict[str, str],
    dwell_s: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    shell_contains_xnu: bool = False,
    clear_user_orient_lock: bool = False,
) -> dict[str, Any]:
    """Capture lock/home screenshots, klog, klog-doctor (0/13), and crash-triage (blocking=0) on booted iPadOS."""
    tier2_mod = _load_sibling_module("run-wave-tier2-apps15.py")
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shots: list[dict[str, Any]] = []

    def _cap(name: str) -> dict[str, Any]:
        dest = shots_dir / name
        r = zctl_fn(host, "shot", "--scale", "2", "-o", str(dest), timeout=25)
        info = (
            tier2_mod.analyze_png(dest)
            if getattr(r, "returncode", 1) == 0
            else {"ok": False, "error": f"shot_rc={getattr(r, 'returncode', 1)}"}
        )
        if not info.get("ok") and dwell_s > 0:
            sleep_fn(min(2.5, dwell_s))
            r2 = zctl_fn(host, "shot", "--scale", "2", "-o", str(dest), timeout=25)
            info = (
                tier2_mod.analyze_png(dest)
                if getattr(r2, "returncode", 1) == 0
                else {"ok": False, "error": f"shot_rc={getattr(r2, 'returncode', 1)}"}
            )
            info["retried_after_black"] = True
        info["name"] = name
        shots.append(info)
        return info

    zctl_fn(host, "keepalive", "600", timeout=15)
    st_p = zctl_fn(host, "status", timeout=15)
    status_doc: dict[str, Any] = {}
    try:
        raw_st = (getattr(st_p, "stdout", "") or "").strip()
        if raw_st:
            parsed = json.loads(raw_st)
            if isinstance(parsed, dict):
                status_doc = parsed
    except Exception:
        pass

    # 1) Wake & Lock screen capture
    zctl_fn(host, "open", "wake", timeout=15)
    if dwell_s > 0:
        sleep_fn(min(1.5, dwell_s))
    _cap("00-m4-lock.png")

    # 2) Unlock & Home screen capture (in wori=4 `open unlock` lands directly on Home;
    #    avoid extra swipe which pulls Today View in raw 2160x1916 coordinates)
    zctl_fn(host, "open", "unlock", timeout=15)
    if dwell_s > 0:
        sleep_fn(min(2.5, dwell_s))
    _cap("01-m4-home.png")

    orient_lock_clear: dict[str, Any] | None = None
    if clear_user_orient_lock:
        zctl_fn(host, "open", "orient-status", timeout=15)
        if dwell_s > 0:
            sleep_fn(min(1.0, max(0.0, dwell_s)))
        pre_log_p = zctl_fn(host, "log", "--since", "0", timeout=45)
        before = parse_last_orient_status(getattr(pre_log_p, "stdout", "") or "")

        if before is None:
            orient_lock_clear = {
                "requested": True,
                "before": None,
                "toggled": False,
                "after": None,
                "ok": False,
                "reason": "orient_status_unavailable",
            }
        elif before.get("locked") == 0:
            orient_lock_clear = {
                "requested": True,
                "before": before,
                "toggled": False,
                "after": before,
                "ok": True,
            }
        elif before.get("locked") == 1:
            active_ori = before.get("active_ori")
            if active_ori in (4, -1, None):
                x0, y0, x1, y1 = WORI4_CC_PULL_SWIPE
                r_sw = zctl_fn(
                    host,
                    "swipe",
                    str(x0),
                    str(y0),
                    str(x1),
                    str(y1),
                    "--ms",
                    "260",
                    timeout=15,
                )
                if dwell_s > 0:
                    sleep_fn(1.8)
                tx, ty = WORI4_ORIENT_LOCK_TAP
                r_tap = zctl_fn(host, "tap", str(tx), str(ty), timeout=15)
                if dwell_s > 0:
                    sleep_fn(1.5)
                dx, dy = WORI4_CC_DISMISS_TAP
                r_dis = zctl_fn(host, "tap", str(dx), str(dy), timeout=15)
                if dwell_s > 0:
                    sleep_fn(4.0)
                r_open_after = zctl_fn(host, "open", "orient-status", timeout=15)
                if dwell_s > 0:
                    sleep_fn(1.0)
                post_log_p = zctl_fn(host, "log", "--since", "0", timeout=45)
                after = parse_last_orient_status(getattr(post_log_p, "stdout", "") or "")
                _cap("02-m4-after-orient-unlock.png")
                input_rcs = {
                    "swipe": int(getattr(r_sw, "returncode", 1)),
                    "tap_lock": int(getattr(r_tap, "returncode", 1)),
                    "tap_dismiss": int(getattr(r_dis, "returncode", 1)),
                    "open_after": int(getattr(r_open_after, "returncode", 1)),
                }
                cmds_ok = all(rc == 0 for rc in input_rcs.values())
                orient_lock_clear = {
                    "requested": True,
                    "before": before,
                    "toggled": True,
                    "after": after,
                    "input_rc": input_rcs,
                    "ok": bool(cmds_ok and after is not None and after.get("locked") == 0),
                }
            else:
                orient_lock_clear = {
                    "requested": True,
                    "before": before,
                    "toggled": False,
                    "after": before,
                    "ok": False,
                    "reason": f"unsupported_active_ori:{active_ori}",
                }
        else:
            orient_lock_clear = {
                "requested": True,
                "before": before,
                "toggled": False,
                "after": before,
                "ok": False,
                "reason": f"unexpected_locked_state:{before.get('locked')}",
            }

    hl = zctl_fn(host, "health", timeout=25)
    health_rc = int(getattr(hl, "returncode", 1))
    health_text = (getattr(hl, "stdout", "") or "").strip()

    klog_p = zctl_fn(host, "log", "--since", "0", timeout=45)
    klog_text = getattr(klog_p, "stdout", "") or ""
    klog_path = out_dir / "klog-m4-rehearsal.txt"
    klog_path.write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="uat11-m4-slice-rehearsal",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    triage_json = out_dir / "crash-triage.json"
    tri_p = run_cmd_fn(
        [
            sys.executable,
            str(REPO_ROOT / "tools/zizhan/mac/zizhan-crash-triage.py"),
            str(klog_path),
            "--json",
            str(triage_json),
            "--quiet",
        ],
        env=env,
        timeout=60,
    )
    triage_rep: dict[str, Any]
    if triage_json.is_file():
        try:
            triage_rep = json.loads(triage_json.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            triage_rep = {"blocking_crash_count": -1, "error": "parse_error"}
    else:
        triage_mod = _load_sibling_module("zizhan-crash-triage.py")
        sym = triage_mod.AdaptiveSymbolizer(dsc_dir=None)
        raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name=klog_path.name)
        triage_rep = triage_mod.triage_records(raw_crashes, sym)
        _write_json_atomic(triage_json, triage_rep)

    verdict = evaluate_m4_rehearsal_verdict(
        shell_contains_xnu=shell_contains_xnu,
        debugd_online=True,
        shots=shots,
        doctor_report=doctor_rep,
        triage_report=triage_rep,
        klog_bytes=len(klog_text),
        health_rc=health_rc,
        orient_lock_clear=orient_lock_clear,
    )
    rep: dict[str, Any] = {
        "ios_status": status_doc,
        "shots": shots,
        "health_rc": health_rc,
        "health": health_text,
        "klog_bytes": len(klog_text),
        "klog_doctor": {
            "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
            "redlines": doctor_rep.get("redlines"),
        },
        "crash_triage": {
            "rc": int(getattr(tri_p, "returncode", 0)),
            "crash_count": triage_rep.get("crash_count", 0),
            "blocking_crash_count": triage_rep.get("blocking_crash_count", -1),
            "telemetry_bg_crash_count": triage_rep.get("telemetry_bg_crash_count", 0),
            "categories_summary": triage_rep.get("categories_summary") or {},
        },
        "m4_verdict": verdict,
    }
    if orient_lock_clear is not None:
        rep["orient_lock_clear"] = orient_lock_clear
    return rep


def _load_prebuilt_shell_meta(out_dir: Path, explicit_shell_img: Path | None) -> dict[str, Any]:
    meta_path = out_dir / "prebuilt-shell.json"
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise ValueError(f"Malformed {meta_path}")
        if meta.get("contains_xnu") is not False:
            raise ValueError(f"Prebuilt shell metadata reports contains_xnu={meta.get('contains_xnu')!r}")
        shell_img = explicit_shell_img if explicit_shell_img is not None else Path(str(meta["shell_img"]))
        if not shell_img.is_file():
            raise ValueError(f"Prebuilt shell image missing: {shell_img}")
        actual_sha = _sha256_file(shell_img)
        want_sha = meta.get("image_sha256")
        if want_sha and actual_sha != want_sha:
            raise ValueError(f"Prebuilt shell SHA-256 mismatch: got {actual_sha} != expected {want_sha}")
        meta["shell_img"] = str(shell_img)
        meta["image_sha256"] = actual_sha
        return meta

    if explicit_shell_img is None:
        raise ValueError(f"Missing {meta_path}; run --phase sync-and-build-shell first or pass --prebuilt-shell-img")
    if not explicit_shell_img.is_file():
        raise ValueError(f"Prebuilt shell image missing: {explicit_shell_img}")
    manifest_p = explicit_shell_img.parent / "m4-slice-shell-manifest.json"
    if not manifest_p.is_file():
        raise ValueError(f"Missing sibling m4-slice-shell-manifest.json next to {explicit_shell_img}")
    man = json.loads(manifest_p.read_text(encoding="utf-8"))
    if man.get("contains_xnu") is not False:
        raise ValueError(f"Prebuilt shell manifest reports contains_xnu={man.get('contains_xnu')!r}")
    actual_sha = _sha256_file(explicit_shell_img)
    if man.get("image_sha256") and actual_sha != man["image_sha256"]:
        raise ValueError("Prebuilt shell image SHA-256 does not match m4-slice-shell-manifest.json")
    return {
        "shell_img": str(explicit_shell_img),
        "image_bytes": explicit_shell_img.stat().st_size,
        "image_sha256": actual_sha,
        "contains_xnu": False,
        "slice": man.get("slice"),
    }


def run_rehearsal(
    *,
    esp_img: Path,
    boot_template: Path,
    out_dir: Path,
    stock_boot: Path,
    phase: str = "all",
    dry_run: bool = False,
    min_cooldown_s: int = MIN_COOLDOWN_S,
    max_batt_temp_c: float = MAX_BATT_TEMP_C,
    dwell_s: float = 2.0,
    serial: str | None = None,
    stage1_boot_efi: Path | None = None,
    prebuilt_chainloader_efi: Path | None = None,
    prebuilt_shell_img: Path | None = None,
    reboot_after_sync: bool = True,
    allow_immediate_boot_after_sync: bool = False,
    clear_user_orient_lock: bool = False,
    skip_post_reboot: bool = False,
    src: Path | None = None,
    env: dict[str, str] | None = None,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    discover_host_fn: Callable[[float], str] | None = None,
    zctl_fn: Callable[..., Any] | None = None,
    return_to_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[int, dict[str, Any]]:
    """Execute UAT-11 M4 slice rehearsal in `--dry-run` or one of the 3 phased live modes."""
    if phase not in ("all", "sync-and-build-shell", "boot-prebuilt-shell"):
        raise ValueError(f"Unsupported phase: {phase!r}")

    src_root = Path(src) if src is not None else DEFAULT_SRC
    eff_env = dict(os.environ if env is None else env)
    eff_env["ZIZHAN_SRC"] = str(src_root)
    eff_env.setdefault("ZIZHAN_BOOT_NO_RETRY", "1")
    eff_env["PATH"] = (
        f"{src_root}/venv/bin:{os.path.expanduser('~/.local/bin')}:"
        "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    )

    esp_check = verify_m4_stage2_esp_image(esp_img)

    if dry_run:
        if not Path(boot_template).is_file():
            raise ValueError(f"Boot template not found: {boot_template}")
        with tempfile.TemporaryDirectory(prefix="zizhan-m4-dryrun-") as td:
            shell_info = build_and_verify_slice_shell(
                boot_template=boot_template,
                slice_offset=DEFAULT_DRY_RUN_SLICE_OFFSET,
                slice_length=esp_check["size_bytes"],
                out_dir=Path(td),
                stage1_boot_efi=stage1_boot_efi,
                prebuilt_chainloader_efi=prebuilt_chainloader_efi,
            )
        doc = {
            "schema": "zizhan-wave-m4-slice-rehearsal-v1",
            "mode": "dry-run",
            "phase": phase,
            "ok": True,
            "esp_check": esp_check,
            "shell_dry_run": {
                "image_bytes": shell_info["image_bytes"],
                "image_sha256": shell_info["image_sha256"],
                "contains_xnu": shell_info["contains_xnu"],
                "stage1_boot_efi_included": shell_info["stage1_boot_efi_included"],
            },
        }
        print(
            f"DRY_RUN OK: uat11-m4-slice-rehearsal phase={phase} esp={Path(esp_img).name} "
            f"slots={len(esp_check['slots'])} shell_bytes={shell_info['image_bytes']} "
            f"contains_xnu={shell_info['contains_xnu']}"
        )
        return 0, doc

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-m4-slice-rehearsal-v1",
        "started_at": now_cst(),
        "phase": phase,
        "esp_img": str(esp_img),
        "boot_template": str(boot_template),
        "out": str(out_dir),
        "boot_no_retry": eff_env.get("ZIZHAN_BOOT_NO_RETRY"),
        "esp_check": esp_check,
    }

    host: str | None = None
    booted_ios = False

    def _default_zctl(h: str, *zargs: str, timeout: float = 30.0):
        cmd = [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/zctl.py")]
        if h:
            cmd += ["--host", h]
        cmd += list(zargs)
        return run_cmd_fn(cmd, env=eff_env, timeout=timeout)

    eff_zctl = zctl_fn if zctl_fn is not None else _default_zctl

    def _default_discover(deadline_s: float = 130.0) -> str:
        zctl_mod = _load_sibling_module("zctl.py")
        t0 = time.monotonic()
        while time.monotonic() - t0 < deadline_s:
            try:
                found = zctl_mod.discover_host(src_root, 8089, require_live=True)
                if found:
                    return found
            except Exception:
                pass
            sleep_fn(2.0)
        raise RuntimeError("Timed out waiting for iPadOS debugd :8089 after M4 slice shell boot")

    eff_discover = discover_host_fn if discover_host_fn is not None else _default_discover

    exit_code = 1
    try:
        # Phase A: sync pinned-raw ESP + build kernel-less RAM shell
        if phase in ("all", "sync-and-build-shell"):
            pre_st = _check_android_preflight(
                env=eff_env,
                max_batt_temp_c=max_batt_temp_c,
                min_cooldown_s=None,
                run_cmd_fn=run_cmd_fn,
            )
            summary["pre_android_status"] = pre_st

            sync_res = _run_esp_sync_pinned_raw(
                esp_img=esp_img,
                env=eff_env,
                run_cmd_fn=run_cmd_fn,
                serial=serial,
            )
            summary["esp_sync"] = {
                "ok": sync_res.get("ok"),
                "storage_backend": sync_res.get("storage_backend"),
                "writes_performed": bool(sync_res.get("writes_performed")),
                "created": bool(sync_res.get("created")),
                "userdata_phys_offset_bytes": sync_res["userdata_phys_offset_bytes"],
                "userdata_length_bytes": sync_res["userdata_length_bytes"],
                "changed_chunk_count": sync_res.get("changed_chunk_count"),
                "local_sha256": sync_res.get("local_sha256"),
                "remote_sha256": sync_res.get("remote_sha256"),
            }

            shell_out = out_dir / "shell"
            shell_info = build_and_verify_slice_shell(
                boot_template=boot_template,
                slice_offset=int(sync_res["userdata_phys_offset_bytes"]),
                slice_length=int(sync_res["userdata_length_bytes"]),
                out_dir=shell_out,
                stage1_boot_efi=stage1_boot_efi,
                prebuilt_chainloader_efi=prebuilt_chainloader_efi,
            )
            prebuilt_meta = {
                "schema": "zizhan-m4-prebuilt-shell-v1",
                "built_at": now_cst(),
                "esp_img": str(esp_img),
                "esp_sha256": esp_check["sha256"],
                "userdata_phys_offset_bytes": int(sync_res["userdata_phys_offset_bytes"]),
                "userdata_length_bytes": int(sync_res["userdata_length_bytes"]),
                "writes_performed": bool(sync_res.get("writes_performed")),
                "shell_img": shell_info["shell_img"],
                "image_bytes": shell_info["image_bytes"],
                "image_sha256": shell_info["image_sha256"],
                "contains_xnu": False,
                "slice": shell_info["slice"],
            }
            _write_json_atomic(out_dir / "prebuilt-shell.json", prebuilt_meta)
            summary["shell"] = prebuilt_meta

            raw_written = bool(sync_res.get("writes_performed"))
            if raw_written and reboot_after_sync:
                rb = run_cmd_fn(
                    [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"],
                    env=eff_env,
                    timeout=30,
                )
                summary["post_sync_reboot_rc"] = int(getattr(rb, "returncode", 1))
                summary["post_sync_reboot_out"] = (
                    (getattr(rb, "stdout", "") or "") + "\n" + (getattr(rb, "stderr", "") or "")
                ).strip()
                if summary["post_sync_reboot_rc"] != 0:
                    raise RuntimeError(
                        f"Clean post-sync lan-rescue reboot failed rc={summary['post_sync_reboot_rc']}"
                    )

            if phase == "sync-and-build-shell":
                summary["status"] = "SYNC_AND_SHELL_READY"
                summary["needs_cooldown"] = raw_written
                exit_code = 0
                return exit_code, summary

            if raw_written and not allow_immediate_boot_after_sync:
                summary["status"] = "COOLDOWN_REQUIRED_AFTER_RAW_SYNC"
                summary["needs_cooldown"] = True
                summary["error"] = (
                    "Raw userdata blocks were modified during pinned-raw sync and clean Android reboot was "
                    "issued; wait for >=41 min cooldown then run --phase boot-prebuilt-shell"
                )
                exit_code = 2
                return exit_code, summary

        # Phase B: boot prebuilt kernel-less shell via fastboot boot (zero writes)
        if phase in ("all", "boot-prebuilt-shell"):
            if not Path(stock_boot).is_file():
                raise RuntimeError(f"Missing stock boot image for Android return: {stock_boot}")
            prebuilt_meta = _load_prebuilt_shell_meta(out_dir, prebuilt_shell_img)
            summary["shell"] = prebuilt_meta
            shell_img_path = Path(prebuilt_meta["shell_img"])

            eff_min_cd = None if (phase == "all" and allow_immediate_boot_after_sync) else min_cooldown_s
            pre_boot_st = _check_android_preflight(
                env=eff_env,
                max_batt_temp_c=max_batt_temp_c,
                min_cooldown_s=eff_min_cd,
                run_cmd_fn=run_cmd_fn,
            )
            summary["pre_boot_android_status"] = pre_boot_st

            run_cmd_fn(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=eff_env, timeout=15)

            ua = run_cmd_fn(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools/zizhan/mac/usb-attach.py"),
                    "--enter",
                    "--pre-reset-dwc3",
                    "--require-usb-adb",
                ],
                env=eff_env,
                timeout=240,
            )
            summary["usb_attach_rc"] = int(getattr(ua, "returncode", 1))
            summary["usb_attach_out"] = (
                (getattr(ua, "stdout", "") or "") + "\n" + (getattr(ua, "stderr", "") or "")
            ).strip()
            if summary["usb_attach_rc"] != 0:
                # Hard-stop with zero blind retries on NO_FASTBOOT; summary.json written atomically in finally.
                summary["status"] = "NO_FASTBOOT"
                summary["no_fastboot"] = True
                summary["m4_verdict"] = {
                    "ok": False,
                    "reason": "NO_FASTBOOT",
                    "usb_attach_rc": summary["usb_attach_rc"],
                }
                exit_code = 1
                return exit_code, summary

            fb = run_cmd_fn(["fastboot", "boot", str(shell_img_path)], env=eff_env, timeout=45)
            summary["fastboot_boot_rc"] = int(getattr(fb, "returncode", 1))
            summary["fastboot_boot"] = (
                (getattr(fb, "stdout", "") or "") + "\n" + (getattr(fb, "stderr", "") or "")
            ).strip()
            if summary["fastboot_boot_rc"] != 0:
                raise RuntimeError(
                    f"fastboot boot M4 shell failed rc={summary['fastboot_boot_rc']}: {summary['fastboot_boot']}"
                )
            booted_ios = True

            host = eff_discover(130.0)
            summary["debugd_host"] = host
            if dwell_s > 0:
                sleep_fn(min(4.0, dwell_s))

            ios_rep = run_m4_ios_verification(
                host=host,
                out_dir=out_dir,
                zctl_fn=eff_zctl,
                env=eff_env,
                dwell_s=dwell_s,
                sleep_fn=sleep_fn,
                run_cmd_fn=run_cmd_fn,
                shell_contains_xnu=bool(prebuilt_meta.get("contains_xnu", False)),
                clear_user_orient_lock=clear_user_orient_lock,
            )
            summary.update(ios_rep)
            summary["status"] = "PASS" if (ios_rep["m4_verdict"].get("ok") is True) else "FAIL"
            exit_code = 0 if (ios_rep["m4_verdict"].get("ok") is True) else 1
    except Exception as exc:
        summary["status"] = "ERROR"
        summary["error"] = repr(exc)
        exit_code = 1
    finally:
        if booted_ios:
            try:
                if return_to_android_fn is not None:
                    ret = return_to_android_fn(
                        src_root=src_root,
                        stock_boot=Path(stock_boot),
                        host=host,
                        env=eff_env,
                    )
                else:
                    orch_mod = _load_sibling_module("post-replug-orchestrator.py")
                    ret = orch_mod.return_to_android_from_ios(
                        src_root=src_root,
                        stock_boot=Path(stock_boot),
                        host=host,
                        env=eff_env,
                    )
                summary.update(ret)
            except Exception as exc:
                summary["return_android_ok"] = False
                summary["return_error"] = repr(exc)
            if summary.get("return_android_ok") is True and not skip_post_reboot:
                try:
                    rb = run_cmd_fn(
                        [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"],
                        env=eff_env,
                        timeout=30,
                    )
                    summary["post_clean_reboot_rc"] = int(getattr(rb, "returncode", 1))
                    summary["post_clean_reboot_out"] = (
                        (getattr(rb, "stdout", "") or "") + "\n" + (getattr(rb, "stderr", "") or "")
                    ).strip()[:240]
                except Exception as exc:
                    summary["post_clean_reboot_rc"] = 1
                    summary["post_clean_reboot_error"] = repr(exc)
        summary["finished_at"] = now_cst()
        _write_json_atomic(out_dir / "summary.json", summary)

    if booted_ios and summary.get("return_android_ok") is not True:
        exit_code = 1
    return exit_code, summary


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src_root = src or DEFAULT_SRC
    default_esp = src_root / "out/unattended-v71-m4-esp/esp.img"
    default_tpl = src_root / "out/zizhan-uefi.img"
    default_out = src_root / "work/uat11-m4-slice-rehearsal"
    default_stock = src_root.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--esp-img", default=str(default_esp), help="Self-contained Stage-2 FAT32 esp.img")
    ap.add_argument("--boot-template", default=str(default_tpl), help="Android Boot v2/v4 UEFI template image")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shell, klog, shots, summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b.stock.img for RAM return")
    ap.add_argument(
        "--phase",
        choices=("all", "sync-and-build-shell", "boot-prebuilt-shell"),
        default="all",
        help="Execution phase: all | sync-and-build-shell | boot-prebuilt-shell",
    )
    ap.add_argument("--dry-run", action="store_true", help="Zero-device-touch validation + offline shell pack rehearsal")
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--dwell-s", type=float, default=2.0)
    ap.add_argument("-s", "--serial", default=None, help="Optional ADB serial for esp-sync.py")
    ap.add_argument("--stage1-boot-efi", default=None, help="Optional explicit Stage-1 UniXNU.efi override")
    ap.add_argument("--prebuilt-chainloader-efi", default=None, help="Optional prebuilt ZizhanSliceChain.efi")
    ap.add_argument("--prebuilt-shell-img", default=None, help="Optional explicit prebuilt pong-m4-slice-shell.img")
    ap.add_argument("--no-reboot-after-sync", action="store_true", help="Skip clean Android reboot after raw sync")
    ap.add_argument(
        "--allow-immediate-boot-after-sync",
        action="store_true",
        help="In --phase all, allow immediate boot after raw sync without stopping for cooldown",
    )
    ap.add_argument(
        "--clear-user-orient-lock",
        action="store_true",
        help=(
            "After unlocking to Home, query orient-status and if leftover user orientation lock "
            "(locked==1) is active, pull Control Center in wori=4, tap Orientation Lock to unlock, "
            "dismiss CC, and wait 4.0s for cfprefsd persistence"
        ),
    )
    ap.add_argument(
        "--skip-post-reboot",
        action="store_true",
        help="Skip automatic 1x clean `lan-rescue.py reboot` after returning cleanly to Stock Android",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    src = DEFAULT_SRC
    args = build_parser(src).parse_args(argv)
    try:
        rc, _ = run_rehearsal(
            esp_img=Path(args.esp_img),
            boot_template=Path(args.boot_template),
            out_dir=Path(args.out),
            stock_boot=Path(args.stock_boot),
            phase=args.phase,
            dry_run=args.dry_run,
            min_cooldown_s=args.min_cooldown_s,
            max_batt_temp_c=args.max_batt_temp_c,
            dwell_s=args.dwell_s,
            serial=args.serial,
            stage1_boot_efi=Path(args.stage1_boot_efi) if args.stage1_boot_efi else None,
            prebuilt_chainloader_efi=Path(args.prebuilt_chainloader_efi) if args.prebuilt_chainloader_efi else None,
            prebuilt_shell_img=Path(args.prebuilt_shell_img) if args.prebuilt_shell_img else None,
            reboot_after_sync=not args.no_reboot_after_sync,
            allow_immediate_boot_after_sync=args.allow_immediate_boot_after_sync,
            clear_user_orient_lock=args.clear_user_orient_lock,
            skip_post_reboot=args.skip_post_reboot,
            src=src,
        )
        return rc
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
