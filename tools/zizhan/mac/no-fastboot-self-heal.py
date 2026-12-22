#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Bounded single-shot autonomous self-heal after the FIRST NO_FASTBOOT in a streak.

Safety invariants (zero blind retries, zero partition writes, zero USB touches during ABL return):
  1. Consults `lan-rescue.py:assess_usb_cooldown()` for `consecutive_no_fastboot_count`:
     - count == 0: nothing to heal (`NO_SELF_HEAL_NEEDED`, rc=0).
     - count >= 2, or target `last_no_fastboot` already consumed by `.zizhan-self-heal-once.json`:
       immediately refuses a second self-heal, writes `PARKED_STOCK_ANDROID_NEEDS_PHYSICAL_REPLUG_AFTER_SELF_HEAL_EXHAUSTED`
       to `$ZIZHAN_SRC/work/.device-wave.lock`, writes `summary.json` (`verdict="NEEDS_PHYSICAL_REPLUG"`),
       and exits with code 3.
  2. Waits read-only via `lan-rescue.py status` (default poll 20 s, timeout 1500 s) for stock Android
     `:8090` to return from ABL auto-timeout. Never touches USB / `uhubctl` / `fastboot` while waiting.
  3. Optionally runs a single `run-wave-typec-cc-probe.py --soft-cc-only` (enabled by default, disable
     with `--skip-typec-cc`). Non-fatal if sysfs does not support `port_type` writes; records
     `cc_edge_triggered` and `cc_connection_delta`.
  4. Executes `lan-rescue.py recover-usb --force` (`/usb-reset` + clean `/reboot`), verifies fresh
     Android boot via `wait-android.py --max-uptime 180 --timeout 150`, verifies wired USB ADB `device`
     is online, and runs `usbkick.sh remember`.
  5. Atomically writes `$ZIZHAN_SRC/work/.zizhan-self-heal-once.json` (`zizhan-self-heal-once-v1`) and
     updates `.device-wave.lock` to `COOLDOWN_42M_AFTER_AUTONOMOUS_SELF_HEAL_ONCE ready_epoch=...`.
     Never re-enters ABL immediately; leaves the 42-minute quiet cooldown to the caller's scheduler.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import importlib.util
import json
import math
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

LAN_RESCUE_REL = Path("tools/zizhan/mac/lan-rescue.py")
WAIT_ANDROID_REL = Path("tools/zizhan/mac/wait-android.py")
USBKICK_REL = Path("tools/zizhan/mac/usbkick.sh")
TYPEC_CC_PROBE_REL = Path("tools/zizhan/mac/run-wave-typec-cc-probe.py")

SELF_HEAL_MARKER_REL = Path("work/.zizhan-self-heal-once.json")
DEVICE_WAVE_LOCK_REL = Path("work/.device-wave.lock")
SELF_HEAL_ONCE_SCHEMA = "zizhan-self-heal-once-v1"
SUMMARY_SCHEMA = "zizhan-no-fastboot-self-heal-v1"

DEFAULT_WAIT_ABL_RETURN_TIMEOUT_S = 1500.0
DEFAULT_ABL_POLL_INTERVAL_S = 20.0
DEFAULT_WAIT_ANDROID_TIMEOUT_S = 150
DEFAULT_WAIT_ANDROID_MAX_UPTIME_S = 180
DEFAULT_RECOMMENDED_COOLDOWN_S = 2520
EXIT_NEEDS_PHYSICAL_REPLUG = 3


def now_cst() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S CST")


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    payload = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write_bytes_atomic(path, payload)


def _write_text_atomic(path: Path, text: str) -> None:
    _write_bytes_atomic(path, text.encode("utf-8"))


def _load_module(path: Path, mod_name: str):
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _default_run_cmd(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def _read_existing_self_heal_marker(src_root: Path) -> dict[str, Any] | None:
    marker_path = src_root / SELF_HEAL_MARKER_REL
    if not marker_path.is_file():
        return None
    try:
        obj = json.loads(marker_path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_target_no_fastboot_already_consumed(
    src_root: Path,
    last_nf_mtime: float | None,
) -> tuple[bool, dict[str, Any] | None]:
    """Return True if an existing completed self-heal marker already covers `last_nf_mtime`."""
    existing = _read_existing_self_heal_marker(src_root)
    if existing is None or last_nf_mtime is None:
        return False, existing
    if existing.get("schema") != SELF_HEAL_ONCE_SCHEMA:
        return False, existing
    if existing.get("post_reboot_verified") is not True or existing.get("forced_usb_reset_and_reboot") is not True:
        return False, existing

    target_nf = existing.get("target_no_fastboot_mtime")
    if _is_finite_number(target_nf) and abs(float(target_nf) - float(last_nf_mtime)) <= 1.0:
        return True, existing

    healed_at = existing.get("healed_at_epoch")
    if _is_finite_number(healed_at) and float(healed_at) > float(last_nf_mtime) + 1.0:
        return True, existing

    return False, existing


def _parse_lan_status_online(stdout_text: str) -> dict[str, Any] | None:
    """Parse `lan-rescue.py status` JSON and confirm stock Android `:8090` is online."""
    raw = (stdout_text or "").strip()
    if not raw:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    st_obj = doc.get("status") if isinstance(doc.get("status"), dict) else doc
    if not isinstance(st_obj, dict):
        return None

    ok_flag = st_obj.get("ok")
    device = str(st_obj.get("device") or doc.get("device") or "").strip().lower()
    if ok_flag is False:
        return None
    if ok_flag is not True and device != "zizhan":
        return None

    os_name = str(st_obj.get("os") or doc.get("os") or "").strip().lower()
    if os_name and os_name != "android":
        return None

    raw_up = st_obj.get("uptime_s")
    uptime_s = float(raw_up) if _is_finite_number(raw_up) else None
    raw_batt = st_obj.get("batt_pct")
    batt_pct = int(raw_batt) if isinstance(raw_batt, int) and not isinstance(raw_batt, bool) else None

    batt_temp_c: float | None = None
    if _is_finite_number(st_obj.get("batt_temp_dc")):
        batt_temp_c = round(float(st_obj["batt_temp_dc"]) / 10.0, 2)
    elif _is_finite_number(st_obj.get("batt_temp_tenths")):
        batt_temp_c = round(float(st_obj["batt_temp_tenths"]) / 10.0, 2)
    elif _is_finite_number(st_obj.get("batt_temp_c")):
        batt_temp_c = round(float(st_obj["batt_temp_c"]), 2)
    elif _is_finite_number(st_obj.get("batt_temp")):
        val = float(st_obj["batt_temp"])
        batt_temp_c = round(val / 10.0 if val > 100.0 else val, 2)

    return {
        "os": os_name or "android",
        "device": device or "zizhan",
        "uptime_s": uptime_s,
        "batt_pct": batt_pct,
        "batt_temp_c": batt_temp_c,
        "usb_state": str(st_obj.get("usb_state") or ""),
    }


def _parse_wired_adb_devices(stdout_text: str, serial_filter: str | None = None) -> list[str]:
    devices: list[str] = []
    for line in (stdout_text or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            ser = parts[0]
            if ":" in ser or ser.startswith("emulator-"):
                continue
            if serial_filter and ser != serial_filter:
                continue
            devices.append(ser)
    return devices


def _parse_typec_cc_probe_result(cc_out_dir: Path, stdout_text: str) -> dict[str, Any]:
    """Extract `cc_edge_triggered` and `cc_connection_delta` from probe summary.json or stdout fallback."""
    cc_edge = False
    cc_delta = 0
    probe_status = "UNKNOWN"
    probe_verdict = "UNKNOWN"
    source = "none"

    sum_path = cc_out_dir / "summary.json"
    if sum_path.is_file():
        try:
            doc = json.loads(sum_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(doc, dict):
                cc_edge = bool(doc.get("cc_edge_triggered", False))
                raw_d = doc.get("cc_connection_delta", 0)
                if isinstance(raw_d, int) and not isinstance(raw_d, bool):
                    cc_delta = raw_d
                probe_status = str(doc.get("status") or probe_status)
                probe_verdict = str(doc.get("uat12_hypothesis_verdict") or probe_verdict)
                source = "summary_json"
        except (OSError, ValueError, json.JSONDecodeError):
            pass

    if source == "none" and stdout_text:
        m_delta = re.search(r"\bdelta=(-?\d+)\b", stdout_text)
        m_edge = re.search(r"\bcc_edge=(True|False)\b", stdout_text)
        m_status = re.search(r"\bstatus=([^\s]+)", stdout_text)
        m_verdict = re.search(r"\bverdict=([^\s]+)", stdout_text)
        if m_delta:
            cc_delta = int(m_delta.group(1))
            source = "stdout"
        if m_edge:
            cc_edge = m_edge.group(1) == "True"
            source = "stdout"
        if m_status:
            probe_status = m_status.group(1)
        if m_verdict:
            probe_verdict = m_verdict.group(1)

    return {
        "cc_edge_triggered": cc_edge,
        "cc_connection_delta": cc_delta,
        "probe_status": probe_status,
        "probe_verdict": probe_verdict,
        "parsed_from": source,
    }


def _run_dry_run_checks(
    *,
    out_dir: Path | None,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any],
) -> tuple[int, dict[str, Any]]:
    required = (
        ("lan_rescue", LAN_RESCUE_REL),
        ("wait_android", WAIT_ANDROID_REL),
        ("usbkick", USBKICK_REL),
        ("typec_cc_probe", TYPEC_CC_PROBE_REL),
    )
    checks: dict[str, bool] = {}
    missing: list[str] = []
    for key, rel in required:
        path = REPO_ROOT / rel
        present = path.is_file()
        checks[f"{key}_exists"] = present
        if not present:
            missing.append(str(rel))

    usbkick_syntax_ok = False
    usbkick_syntax_err = ""
    usbkick_path = REPO_ROOT / USBKICK_REL
    if usbkick_path.is_file():
        res = run_cmd_fn(["bash", "-n", str(usbkick_path)], env=env, timeout=10.0)
        usbkick_syntax_ok = int(getattr(res, "returncode", 1)) == 0
        if not usbkick_syntax_ok:
            usbkick_syntax_err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
    checks["usbkick_bash_n_ok"] = usbkick_syntax_ok

    ok = (len(missing) == 0) and usbkick_syntax_ok
    summary: dict[str, Any] = {
        "schema": SUMMARY_SCHEMA,
        "mode": "dry-run",
        "recorded_at": now_cst(),
        "ok": ok,
        "status": "DRY_RUN_OK" if ok else "DRY_RUN_FAIL",
        "verdict": "DRY_RUN_OK" if ok else "DRY_RUN_FAIL",
        "checks": checks,
        "missing": missing,
        "exit_code": 0 if ok else 1,
    }
    if usbkick_syntax_err:
        summary["usbkick_syntax_error"] = usbkick_syntax_err
    if out_dir is not None:
        _write_json_atomic(out_dir / "summary.json", summary)

    if ok:
        print(
            f"DRY_RUN OK: no-fastboot-self-heal lan_rescue={LAN_RESCUE_REL} "
            f"wait_android={WAIT_ANDROID_REL} usbkick={USBKICK_REL} typec_cc_probe={TYPEC_CC_PROBE_REL}"
        )
        return 0, summary
    print(
        f"DRY_RUN FAIL: missing={missing} usbkick_bash_n_ok={usbkick_syntax_ok} err={usbkick_syntax_err}",
        file=sys.stderr,
    )
    return 1, summary


def run_self_heal(
    *,
    out_dir: Path | None = None,
    dry_run: bool = False,
    skip_typec_cc: bool = False,
    wait_abl_return_timeout_s: float = DEFAULT_WAIT_ABL_RETURN_TIMEOUT_S,
    abl_poll_interval_s: float = DEFAULT_ABL_POLL_INTERVAL_S,
    wait_android_timeout_s: int = DEFAULT_WAIT_ANDROID_TIMEOUT_S,
    wait_android_max_uptime_s: int = DEFAULT_WAIT_ANDROID_MAX_UPTIME_S,
    recommended_cooldown_s: int = DEFAULT_RECOMMENDED_COOLDOWN_S,
    serial: str | None = None,
    src: Path | None = None,
    env: dict[str, str] | None = None,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    now_fn: Callable[[], float] = time.time,
) -> tuple[int, dict[str, Any]]:
    """Run bounded single-shot NO_FASTBOOT recovery and park in a 42-minute Android cooldown."""
    src_root = Path(src) if src is not None else Path(os.environ.get("ZIZHAN_SRC", str(DEFAULT_SRC)))
    eff_env = dict(os.environ if env is None else env)
    eff_env["ZIZHAN_SRC"] = str(src_root)
    eff_env["ZIZHAN_BOOT_NO_RETRY"] = "1"
    eff_env.setdefault(
        "PATH",
        f"{src_root}/venv/bin:{os.path.expanduser('~/.local/bin')}:"
        "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
    )

    if dry_run:
        return _run_dry_run_checks(out_dir=out_dir, env=eff_env, run_cmd_fn=run_cmd_fn)

    eff_out_dir = (
        Path(out_dir)
        if out_dir is not None
        else (src_root / "logs" / f"no-fastboot-self-heal-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    )
    eff_out_dir.mkdir(parents=True, exist_ok=True)
    adb_bin = eff_env.get("ADB_BIN") or "adb"

    summary: dict[str, Any] = {
        "schema": SUMMARY_SCHEMA,
        "started_at": now_cst(),
        "mode": "self-heal-once",
        "out": str(eff_out_dir),
        "skip_typec_cc": bool(skip_typec_cc),
        "recommended_cooldown_s": int(recommended_cooldown_s),
        "status": "RUNNING",
        "verdict": "UNFINISHED",
        "consecutive_no_fastboot_count": 0,
        "target_no_fastboot_mtime": None,
        "cc_edge_triggered": False,
        "cc_connection_delta": 0,
        "forced_usb_reset_and_reboot": False,
        "post_reboot_verified": False,
        "wired_adb_verified": False,
        "usbkick_remember_ok": False,
    }

    exit_code = 1
    try:
        # Step 1: Read-only streak & marker check via lan-rescue.py:assess_usb_cooldown()
        lr_mod = _load_module(REPO_ROOT / LAN_RESCUE_REL, "zizhan_no_fastboot_self_heal_lan_rescue")
        now_start = float(now_fn())
        cooldown = lr_mod.assess_usb_cooldown(
            src_root,
            now_ts=now_start,
            ioaccessory_probe=None,
        )
        nf_count = int(cooldown.get("consecutive_no_fastboot_count", 0))
        last_nf_mtime = cooldown.get("last_no_fastboot_mtime")
        summary["consecutive_no_fastboot_count"] = nf_count
        summary["target_no_fastboot_mtime"] = last_nf_mtime
        summary["pre_cooldown_snapshot"] = {
            "consecutive_no_fastboot_count": nf_count,
            "last_usb_attach_status": cooldown.get("last_usb_attach_status"),
            "last_usb_attach_reason": cooldown.get("last_usb_attach_reason"),
            "physical_replug_trigger": cooldown.get("physical_replug_trigger"),
            "physical_replug_required": cooldown.get("physical_replug_required"),
            "recommended_action": cooldown.get("recommended_action"),
        }

        if nf_count == 0:
            summary["status"] = "NO_SELF_HEAL_NEEDED"
            summary["verdict"] = "NO_SELF_HEAL_NEEDED"
            exit_code = 0
            print("NO_SELF_HEAL_NEEDED: consecutive_no_fastboot_count=0")
            return exit_code, summary

        already_consumed, existing_marker = _is_target_no_fastboot_already_consumed(src_root, last_nf_mtime)
        if nf_count >= 2 or already_consumed:
            reject_reason = (
                f"consecutive_no_fastboot_count={nf_count}>=2"
                if nf_count >= 2
                else "target_no_fastboot_already_self_healed"
            )
            lock_path = src_root / DEVICE_WAVE_LOCK_REL
            lock_line = (
                "PARKED_STOCK_ANDROID_NEEDS_PHYSICAL_REPLUG_AFTER_SELF_HEAL_EXHAUSTED "
                f"reason={reject_reason} consecutive_no_fastboot_count={nf_count} "
                f"recorded_at_epoch={int(now_start)}\n"
            )
            _write_text_atomic(lock_path, lock_line)
            summary["status"] = "NEEDS_PHYSICAL_REPLUG"
            summary["verdict"] = "NEEDS_PHYSICAL_REPLUG"
            summary["reject_reason"] = reject_reason
            summary["already_consumed"] = bool(already_consumed)
            summary["existing_marker_healed_at_epoch"] = (
                existing_marker.get("healed_at_epoch") if isinstance(existing_marker, dict) else None
            )
            summary["lock_path"] = str(lock_path)
            exit_code = EXIT_NEEDS_PHYSICAL_REPLUG
            print(f"NEEDS_PHYSICAL_REPLUG: {reject_reason} (parked {DEVICE_WAVE_LOCK_REL})")
            return exit_code, summary

        # Step 2: Wait read-only for stock Android :8090 to return from ABL auto-timeout
        #         (strictly zero USB / uhubctl / fastboot / adb touches during this wait!)
        poll_started = clock_fn()
        poll_deadline = poll_started + max(0.0, float(wait_abl_return_timeout_s))
        poll_attempts = 0
        android_online: dict[str, Any] | None = None
        last_status_rc = -1
        while True:
            poll_attempts += 1
            st_res = run_cmd_fn(
                [sys.executable, str(REPO_ROOT / LAN_RESCUE_REL), "status"],
                env=eff_env,
                timeout=15.0,
            )
            last_status_rc = int(getattr(st_res, "returncode", 1))
            if last_status_rc == 0:
                parsed = _parse_lan_status_online(getattr(st_res, "stdout", "") or "")
                if parsed is not None:
                    android_online = parsed
                    break
            remaining = poll_deadline - clock_fn()
            if remaining <= 0:
                break
            sleep_fn(min(max(0.05, float(abl_poll_interval_s)), remaining))

        abl_elapsed = round(max(0.0, clock_fn() - poll_started), 3)
        summary["abl_return_wait"] = {
            "attempts": poll_attempts,
            "elapsed_s": abl_elapsed,
            "timeout_s": float(wait_abl_return_timeout_s),
            "poll_interval_s": float(abl_poll_interval_s),
            "last_rc": last_status_rc,
            "android_online": android_online is not None,
            "android_status": android_online,
        }
        if android_online is None:
            summary["status"] = "FAIL"
            summary["verdict"] = "FAIL_ABL_RETURN_TIMEOUT"
            exit_code = 1
            print(
                f"SELF_HEAL_FAIL: Android :8090 did not come online within {wait_abl_return_timeout_s:.0f}s "
                f"(attempts={poll_attempts})",
                file=sys.stderr,
            )
            return exit_code, summary

        # Step 3: Optional single Type-C CC soft-toggle probe (non-blocking)
        cc_edge_triggered = False
        cc_connection_delta = 0
        if skip_typec_cc:
            summary["typec_cc_probe"] = {"skipped": True, "cc_edge_triggered": False, "cc_connection_delta": 0}
        else:
            cc_out_dir = eff_out_dir / "typec-cc-probe"
            cc_cmd = [
                sys.executable,
                str(REPO_ROOT / TYPEC_CC_PROBE_REL),
                "--soft-cc-only",
                "--out",
                str(cc_out_dir),
            ]
            if serial:
                cc_cmd += ["--serial", serial]
            cc_res = run_cmd_fn(cc_cmd, env=eff_env, timeout=90.0)
            cc_rc = int(getattr(cc_res, "returncode", 1))
            cc_stdout = getattr(cc_res, "stdout", "") or ""
            cc_stderr = getattr(cc_res, "stderr", "") or ""
            cc_parsed = _parse_typec_cc_probe_result(cc_out_dir, cc_stdout)
            cc_edge_triggered = bool(cc_parsed["cc_edge_triggered"])
            cc_connection_delta = int(cc_parsed["cc_connection_delta"])
            summary["typec_cc_probe"] = {
                "skipped": False,
                "rc": cc_rc,
                "cc_edge_triggered": cc_edge_triggered,
                "cc_connection_delta": cc_connection_delta,
                "probe_status": cc_parsed["probe_status"],
                "probe_verdict": cc_parsed["probe_verdict"],
                "parsed_from": cc_parsed["parsed_from"],
                "non_blocking_note": "unsupported_or_failed_probe_does_not_block_recover_usb" if cc_rc != 0 else "",
                "output_tail": (cc_stdout + "\n" + cc_stderr).strip()[-1024:],
            }
        summary["cc_edge_triggered"] = cc_edge_triggered
        summary["cc_connection_delta"] = cc_connection_delta

        # Step 4a: Force Wi-Fi /usb-reset + clean /reboot via lan-rescue.py recover-usb --force
        rec_res = run_cmd_fn(
            [sys.executable, str(REPO_ROOT / LAN_RESCUE_REL), "recover-usb", "--force"],
            env=eff_env,
            timeout=45.0,
        )
        rec_rc = int(getattr(rec_res, "returncode", 1))
        rec_out = ((getattr(rec_res, "stdout", "") or "") + "\n" + (getattr(rec_res, "stderr", "") or "")).strip()
        summary["recover_usb_force"] = {"rc": rec_rc, "output_tail": rec_out[-1024:]}
        if rec_rc != 0:
            summary["status"] = "FAIL"
            summary["verdict"] = "FAIL_RECOVER_USB_FORCE"
            exit_code = 1
            print(f"SELF_HEAL_FAIL: lan-rescue recover-usb --force failed rc={rec_rc}", file=sys.stderr)
            return exit_code, summary
        summary["forced_usb_reset_and_reboot"] = True

        # Step 4b: Verify fresh clean Android boot via wait-android.py --max-uptime 180 --timeout 150
        wa_cmd = [
            sys.executable,
            str(REPO_ROOT / WAIT_ANDROID_REL),
            "--max-uptime",
            str(int(wait_android_max_uptime_s)),
            "--timeout",
            str(int(wait_android_timeout_s)),
        ]
        wa_res = run_cmd_fn(wa_cmd, env=eff_env, timeout=float(wait_android_timeout_s) + 90.0)
        wa_rc = int(getattr(wa_res, "returncode", 1))
        wa_out = ((getattr(wa_res, "stdout", "") or "") + "\n" + (getattr(wa_res, "stderr", "") or "")).strip()
        summary["wait_android"] = {
            "rc": wa_rc,
            "max_uptime_s": int(wait_android_max_uptime_s),
            "timeout_s": int(wait_android_timeout_s),
            "output_tail": wa_out[-1024:],
        }
        if wa_rc != 0:
            summary["status"] = "FAIL"
            summary["verdict"] = "FAIL_WAIT_ANDROID_POST_REBOOT"
            exit_code = 1
            print(f"SELF_HEAL_FAIL: wait-android post-reboot verification failed rc={wa_rc}", file=sys.stderr)
            return exit_code, summary
        summary["post_reboot_verified"] = True

        # Step 4c: Verify wired USB ADB `device` is online
        adb_res = run_cmd_fn([adb_bin, "devices"], env=eff_env, timeout=10.0)
        adb_rc = int(getattr(adb_res, "returncode", 1))
        wired_devices = (
            _parse_wired_adb_devices(getattr(adb_res, "stdout", "") or "", serial_filter=serial)
            if adb_rc == 0
            else []
        )
        wired_ok = len(wired_devices) > 0
        summary["wired_adb_check"] = {"rc": adb_rc, "wired_count": len(wired_devices), "ok": wired_ok}
        if not wired_ok:
            summary["status"] = "FAIL"
            summary["verdict"] = "FAIL_WIRED_ADB_ABSENT_POST_REBOOT"
            exit_code = 1
            print("SELF_HEAL_FAIL: wired USB ADB device absent after clean Android reboot", file=sys.stderr)
            return exit_code, summary
        summary["wired_adb_verified"] = True

        # Step 4d: Run `usbkick.sh remember` to refresh the recorded Mac USB hub/port
        uk_res = run_cmd_fn(["bash", str(REPO_ROOT / USBKICK_REL), "remember"], env=eff_env, timeout=15.0)
        uk_rc = int(getattr(uk_res, "returncode", 1))
        uk_out = ((getattr(uk_res, "stdout", "") or "") + "\n" + (getattr(uk_res, "stderr", "") or "")).strip()
        uk_ok = uk_rc == 0
        summary["usbkick_remember"] = {"rc": uk_rc, "ok": uk_ok, "output_tail": uk_out[-512:]}
        summary["usbkick_remember_ok"] = uk_ok

        # Step 5: Atomically write `.zizhan-self-heal-once.json` and park `.device-wave.lock` in 42m cooldown
        healed_at_epoch = float(now_fn())
        if last_nf_mtime is not None and healed_at_epoch <= float(last_nf_mtime) + 1.0:
            healed_at_epoch = float(last_nf_mtime) + 2.0
        ready_epoch = int(healed_at_epoch) + int(recommended_cooldown_s)

        marker_path = src_root / SELF_HEAL_MARKER_REL
        marker_doc: dict[str, Any] = {
            "schema": SELF_HEAL_ONCE_SCHEMA,
            "healed_at_epoch": round(healed_at_epoch, 3),
            "target_no_fastboot_mtime": last_nf_mtime,
            "forced_usb_reset_and_reboot": True,
            "post_reboot_verified": True,
            "cc_edge_triggered": cc_edge_triggered,
            "cc_connection_delta": cc_connection_delta,
            "recommended_cooldown_s": int(recommended_cooldown_s),
            "ready_epoch": ready_epoch,
            "wired_adb_verified": True,
            "usbkick_remember_ok": uk_ok,
            "recorded_at": now_cst(),
        }
        _write_json_atomic(marker_path, marker_doc)

        lock_path = src_root / DEVICE_WAVE_LOCK_REL
        lock_line = (
            f"COOLDOWN_42M_AFTER_AUTONOMOUS_SELF_HEAL_ONCE ready_epoch={ready_epoch} "
            f"healed_at_epoch={int(healed_at_epoch)} cooldown_s={int(recommended_cooldown_s)}\n"
        )
        _write_text_atomic(lock_path, lock_line)

        summary["status"] = "PASS"
        summary["verdict"] = "SELF_HEAL_ONCE_COOLDOWN_42M"
        summary["healed_at_epoch"] = marker_doc["healed_at_epoch"]
        summary["ready_epoch"] = ready_epoch
        summary["marker_path"] = str(marker_path)
        summary["lock_path"] = str(lock_path)
        exit_code = 0
        print(
            f"SELF_HEAL_ONCE_COOLDOWN_42M: ready_epoch={ready_epoch} "
            f"cooldown_s={int(recommended_cooldown_s)} cc_edge={cc_edge_triggered} "
            f"cc_delta={cc_connection_delta} usbkick_remember_ok={uk_ok}"
        )
        return exit_code, summary
    except Exception as exc:
        summary["status"] = "ERROR"
        summary["verdict"] = "ERROR"
        summary["error"] = repr(exc)
        exit_code = 1
        print(f"SELF_HEAL_ERROR: {exc!r}", file=sys.stderr)
        return exit_code, summary
    finally:
        summary["finished_at"] = now_cst()
        summary["exit_code"] = exit_code
        _write_json_atomic(eff_out_dir / "summary.json", summary)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=None, help="Output directory for summary.json and sub-logs")
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Zero-device-touch check of required tools (lan-rescue, wait-android, usbkick, typec-cc-probe)",
    )
    ap.add_argument(
        "--wait-abl-return-timeout",
        type=float,
        default=DEFAULT_WAIT_ABL_RETURN_TIMEOUT_S,
        help="Seconds to poll lan-rescue.py status read-only waiting for ABL auto-return to Android (default: 1500)",
    )
    ap.add_argument(
        "--abl-poll-interval",
        type=float,
        default=DEFAULT_ABL_POLL_INTERVAL_S,
        help="Seconds between read-only lan-rescue.py status polls (default: 20)",
    )
    ap.add_argument(
        "--skip-typec-cc",
        action="store_true",
        default=False,
        help="Skip optional run-wave-typec-cc-probe.py --soft-cc-only step",
    )
    ap.add_argument(
        "--wait-android-timeout",
        type=int,
        default=DEFAULT_WAIT_ANDROID_TIMEOUT_S,
        help="Timeout passed to wait-android.py after recover-usb --force (default: 150)",
    )
    ap.add_argument(
        "--wait-android-max-uptime",
        type=int,
        default=DEFAULT_WAIT_ANDROID_MAX_UPTIME_S,
        help="Max uptime passed to wait-android.py to verify fresh clean Android boot (default: 180)",
    )
    ap.add_argument(
        "--cooldown-s",
        type=int,
        default=DEFAULT_RECOMMENDED_COOLDOWN_S,
        help="Quiet Android cooldown seconds recorded in marker & lock (default: 2520 = 42m)",
    )
    ap.add_argument("--serial", default=None, help="Optional wired ADB serial filter")
    ap.add_argument("--src", type=Path, default=None, help="Override ZIZHAN_SRC root directory")
    args = ap.parse_args(argv)

    rc, _summary = run_self_heal(
        out_dir=args.out,
        dry_run=args.dry_run,
        skip_typec_cc=bool(args.skip_typec_cc),
        wait_abl_return_timeout_s=args.wait_abl_return_timeout,
        abl_poll_interval_s=args.abl_poll_interval,
        wait_android_timeout_s=args.wait_android_timeout,
        wait_android_max_uptime_s=args.wait_android_max_uptime,
        recommended_cooldown_s=args.cooldown_s,
        serial=args.serial,
        src=args.src,
    )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
