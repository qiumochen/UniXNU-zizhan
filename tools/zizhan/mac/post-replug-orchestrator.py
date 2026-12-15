#!/usr/bin/env python3
"""Post-replug recovery precheck & 3-wave sequential orchestrator (strict 41m cooldown gate).

Designed to sit ready while device waves are hard-parked pending physical front USB-C replug:
  - Default / --dry-run: 100% offline precheck of all three silent boot images, prebuilt
    libpong-ui18.dylib, stock Android rollback image, and wave scripts (zero device access).
  - --check-device: read-only check of wired USB ADB + LAN :8090 status + 41m cooldown gate.
  - --run --confirm-replugged: executes Wave 1 (DU-812 O-2), Wave 2 (OS UI refresh + 41m
    cooldown + OBS-11 RAW10_XL camera), and Wave 3 (41m cooldown + DU-794..797 daily combo)
    sequentially, enforcing the 41-minute cooldown before every fastboot entry and stopping
    immediately with zero blind retries on NO_FASTBOOT.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
MIN_COOLDOWN_S = 2460  # 41 minutes
V61_INTER_WAVE_COOLDOWN_S = 2700  # 45 minutes clean read-only LAN cooldown between v61 waves
MAX_BATT_TEMP_C = 36.0
CLEAN_REBOOT_TOLERANCE_S = 180
CLEAN_REBOOT_EARLY_SLACK_S = 30
DEFAULT_PRESET = "legacy-3wave"
PRESET_CHOICES = ("legacy-3wave", "v61-du176-default")
V61_TIER2_SHA256_PREFIX = "d967ccfe"
V61_DEFAULT_SHA256_PREFIX = "ef9c7840"
DEFAULT_VERSION = "phase69-v58"
DEFAULT_O2_VERSION = "phase69-v58"
DEFAULT_OS_TAG = "fix-phase69-audit-v90-64g"
CLEAN_REBOOT_MARKER_REL = Path("work/.zizhan-last-android-reboot")
PHYSICAL_REPLUG_MARKER_REL = Path("work/.zizhan-physical-replug")
RETURN_FASTBOOT_TIMEOUT_S = 140.0
RETURN_FASTBOOT_KICK_AFTER_S = 65.0
RETURN_FASTBOOT_MAX_KICKS = 1
RETURN_ANDROID_WAIT_S = 110.0


def default_src_root() -> Path:
    env_src = os.environ.get("ZIZHAN_SRC")
    if env_src:
        return Path(env_src)
    return REPO_ROOT.parent


def read_last_clean_reboot_ts(src_root: Path) -> float | None:
    """Read Unix epoch recorded by `lan-rescue.py reboot`, if present and valid."""
    marker = src_root / CLEAN_REBOOT_MARKER_REL
    if not marker.is_file():
        return None
    try:
        val = float(marker.read_text(encoding="utf-8", errors="ignore").strip().splitlines()[0])
    except (OSError, ValueError, IndexError):
        return None
    return val if val > 0 else None


def evaluate_clean_reboot_gate(
    *,
    now_ts: float,
    uptime_s: int,
    last_clean_reboot_ts: float | None,
    tolerance_s: int = CLEAN_REBOOT_TOLERANCE_S,
    early_slack_s: int = CLEAN_REBOOT_EARLY_SLACK_S,
) -> dict[str, Any]:
    """Check whether the current Android boot originated from a clean `lan-rescue.py reboot`.

    When iOS/ABL times out and falls back to Android without an explicit clean
    `lan-rescue.py reboot`, the new Android boot epoch (`now_ts - uptime_s`) is
    much newer than `last_clean_reboot_ts` (`boot_delta_s > tolerance_s`),
    indicating the phone should do one clean LAN reboot before starting the
    41-minute cooldown window.
    """
    boot_epoch = now_ts - max(0, int(uptime_s))
    if last_clean_reboot_ts is None:
        return {
            "verified": False,
            "needs_clean_reboot": True,
            "reason": "missing_clean_reboot_marker",
            "boot_epoch": round(boot_epoch, 1),
            "last_clean_reboot_ts": None,
            "boot_delta_s": None,
        }
    boot_delta_s = boot_epoch - float(last_clean_reboot_ts)
    if boot_delta_s > tolerance_s:
        return {
            "verified": False,
            "needs_clean_reboot": True,
            "reason": f"android_boot_newer_than_last_clean_reboot:delta={boot_delta_s:.0f}s>{tolerance_s}s",
            "boot_epoch": round(boot_epoch, 1),
            "last_clean_reboot_ts": round(float(last_clean_reboot_ts), 1),
            "boot_delta_s": round(boot_delta_s, 1),
        }
    if boot_delta_s < -early_slack_s:
        return {
            "verified": False,
            "needs_clean_reboot": False,
            "reason": f"clean_reboot_pending_old_boot:delta={boot_delta_s:.0f}s<-{early_slack_s}s",
            "boot_epoch": round(boot_epoch, 1),
            "last_clean_reboot_ts": round(float(last_clean_reboot_ts), 1),
            "boot_delta_s": round(boot_delta_s, 1),
        }
    return {
        "verified": True,
        "needs_clean_reboot": False,
        "reason": "ok",
        "boot_epoch": round(boot_epoch, 1),
        "last_clean_reboot_ts": round(float(last_clean_reboot_ts), 1),
        "boot_delta_s": round(boot_delta_s, 1),
    }


def evaluate_cooldown_gate(
    *,
    uptime_s: int,
    wired_usb_adb: bool,
    lan_android_ok: bool,
    batt_temp_c: float | None = None,
    min_cooldown_s: int = MIN_COOLDOWN_S,
    max_batt_temp_c: float = MAX_BATT_TEMP_C,
    require_clean_reboot: bool = False,
    clean_reboot_verified: bool | None = None,
) -> dict[str, Any]:
    """Pure policy check for whether the device is eligible to enter fastboot."""
    reasons: list[str] = []
    if not wired_usb_adb:
        reasons.append("wired_usb_adb_missing")
    if not lan_android_ok:
        reasons.append("lan_rescue_android_offline")
    if require_clean_reboot and clean_reboot_verified is not True:
        reasons.append("clean_reboot_required_before_cooldown")
    if uptime_s < min_cooldown_s:
        reasons.append(f"cooldown_not_met:uptime_s={uptime_s}<{min_cooldown_s}")
    if batt_temp_c is not None and batt_temp_c > max_batt_temp_c:
        reasons.append(f"battery_too_warm:{batt_temp_c:.1f}C>{max_batt_temp_c:.1f}C")
    remaining_s = max(0, min_cooldown_s - uptime_s)
    return {
        "eligible": len(reasons) == 0,
        "remaining_cooldown_s": remaining_s,
        "reasons": reasons,
    }


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    import tempfile
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _parse_fastboot_serials(stdout: str) -> list[str]:
    serials: list[str] = []
    for line in (stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "fastboot":
            serials.append(parts[0])
    return serials


def _has_recorded_usb_port(src_root: Path) -> bool:
    for rel in (Path("logs/phone-port.txt"), Path("work/usb-port")):
        p = src_root / rel
        try:
            if p.is_file() and p.stat().st_size > 0:
                return True
        except OSError:
            pass
    return False


def wait_fastboot_or_android_on_return(
    *,
    timeout_s: float = RETURN_FASTBOOT_TIMEOUT_S,
    poll_s: float = 1.5,
    settle_s: float = 1.5,
    check_android_after_s: float = 20.0,
    android_check_interval_s: float = 10.0,
    kick_after_s: float = RETURN_FASTBOOT_KICK_AFTER_S,
    max_kicks: int = RETURN_FASTBOOT_MAX_KICKS,
    has_recorded_port: bool = False,
    fastboot_devices_fn: Any = None,
    lan_status_fn: Any = None,
    usbkick_fn: Any = None,
    clock_fn: Any = None,
    sleep_fn: Any = None,
) -> dict[str, Any]:
    """Wait for ABL fastboot (or direct Android return) after iOS warm-reboot.

    Fixes Wave 3 false `fastboot_not_seen_on_return` timeouts caused by:
      1) overly tight 85s poll window after iOS->ABL warm-reset + macOS USB hub re-enum;
      2) zero bounded USB hub recovery when a known recovery port is recorded;
      3) missing read-only LAN :8090 check if the phone already landed directly in Android.
    """
    _clock = clock_fn or time.monotonic
    _sleep = sleep_fn or time.sleep
    _fb_fn = fastboot_devices_fn
    if _fb_fn is None:
        def _fb_fn() -> list[str]:
            try:
                p = subprocess.run(["fastboot", "devices"], capture_output=True, text=True, timeout=8, check=False)
                return _parse_fastboot_serials(p.stdout) if p.returncode == 0 else []
            except (subprocess.TimeoutExpired, OSError):
                return []

    t0 = _clock()
    deadline = t0 + max(1.0, float(timeout_s))
    last_android_chk = t0 - float(android_check_interval_s)
    kicks_done = 0
    kick_results: list[dict[str, Any]] = []

    while True:
        now = _clock()
        elapsed = max(0.0, now - t0)
        serials = _fb_fn()
        if serials:
            if settle_s > 0:
                _sleep(min(float(settle_s), max(0.0, deadline - _clock())))
                serials2 = _fb_fn()
                if serials2:
                    return {
                        "state": "fastboot",
                        "serial": serials2[0],
                        "elapsed_s": round(max(0.0, _clock() - t0), 3),
                        "kicks": kicks_done,
                        "kick_results": kick_results,
                    }
            else:
                return {
                    "state": "fastboot",
                    "serial": serials[0],
                    "elapsed_s": round(elapsed, 3),
                    "kicks": kicks_done,
                    "kick_results": kick_results,
                }

        if lan_status_fn is not None and elapsed >= check_android_after_s and (now - last_android_chk) >= android_check_interval_s:
            last_android_chk = now
            try:
                st = lan_status_fn()
            except Exception:
                st = None
            if isinstance(st, dict) and st.get("os") == "android":
                up = int(st.get("uptime_s", 9999))
                if up < 240:
                    return {
                        "state": "android",
                        "uptime_s": up,
                        "elapsed_s": round(max(0.0, _clock() - t0), 3),
                        "kicks": kicks_done,
                        "kick_results": kick_results,
                    }

        if (
            usbkick_fn is not None
            and has_recorded_port
            and max_kicks > 0
            and kicks_done < max_kicks
            and elapsed >= kick_after_s
            and _clock() < deadline
        ):
            kicks_done += 1
            try:
                ok_kick, msg_kick = usbkick_fn()
            except Exception as exc:
                ok_kick, msg_kick = False, repr(exc)
            kick_results.append({"attempt": kicks_done, "at_s": round(elapsed, 3), "ok": bool(ok_kick), "msg": str(msg_kick)[:160]})

        rem = deadline - _clock()
        if rem <= 0:
            break
        _sleep(min(float(poll_s), rem))

    return {
        "state": "timeout",
        "elapsed_s": round(max(0.0, _clock() - t0), 3),
        "kicks": kicks_done,
        "kick_results": kick_results,
    }


def return_to_android_from_ios(
    *,
    src_root: Path,
    stock_boot: Path,
    host: str | None,
    env: dict[str, str] | None = None,
    timeout_fastboot_s: float = RETURN_FASTBOOT_TIMEOUT_S,
    timeout_android_s: float = RETURN_ANDROID_WAIT_S,
    max_reboot_attempts: int = 2,
    max_kicks: int = RETURN_FASTBOOT_MAX_KICKS,
    kick_after_s: float = RETURN_FASTBOOT_KICK_AFTER_S,
    settle_s: float = 1.5,
    poll_s: float = 1.5,
    run_fn: Any = None,
    fastboot_devices_fn: Any = None,
    lan_status_fn: Any = None,
    usbkick_fn: Any = None,
    clock_fn: Any = None,
    sleep_fn: Any = None,
) -> dict[str, Any]:
    """Return phone cleanly from iPadOS to stock Android via pure-RAM `fastboot boot`."""
    _env = dict(os.environ if env is None else env)
    _env.setdefault("ZIZHAN_SRC", str(src_root))
    _clock = clock_fn or time.monotonic
    _sleep = sleep_fn or time.sleep

    if run_fn is None:
        def _run_default(cmd: list[str], timeout: float = 30.0):
            return subprocess.run(cmd, env=_env, capture_output=True, text=True, timeout=timeout, check=False)
        _run = _run_default
    else:
        _run = run_fn

    if fastboot_devices_fn is None:
        def _fb_default() -> list[str]:
            try:
                p = _run(["fastboot", "devices"], timeout=8.0)
                return _parse_fastboot_serials(getattr(p, "stdout", "")) if getattr(p, "returncode", 1) == 0 else []
            except Exception:
                return []
        _fb_fn = _fb_default
    else:
        _fb_fn = fastboot_devices_fn

    if lan_status_fn is None:
        def _lan_default() -> dict[str, Any] | None:
            try:
                p = _run([sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"], timeout=10.0)
                if getattr(p, "returncode", 1) != 0:
                    return None
                obj = json.loads(getattr(p, "stdout", "") or "{}")
                st = obj.get("status")
                return st if isinstance(st, dict) else None
            except Exception:
                return None
        _lan_fn = _lan_default
    else:
        _lan_fn = lan_status_fn

    if usbkick_fn is None:
        def _kick_default() -> tuple[bool, str]:
            try:
                p = _run(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "kick"], timeout=15.0)
                return getattr(p, "returncode", 1) == 0, (getattr(p, "stdout", "") + getattr(p, "stderr", "")).strip()
            except Exception as exc:
                return False, repr(exc)
        _kick_fn = _kick_default
    else:
        _kick_fn = usbkick_fn

    out: dict[str, Any] = {
        "return_reboot_attempts": 0,
        "return_reboot_rc": None,
        "return_android_ok": False,
    }
    zctl_bin = str(REPO_ROOT / "tools/zizhan/mac/zctl.py")

    if host:
        try:
            _run([sys.executable, zctl_bin, "--host", host, "fold", "auto"], timeout=10.0)
        except Exception:
            pass

        reboot_outputs: list[str] = []
        for attempt in range(1, max(1, int(max_reboot_attempts)) + 1):
            out["return_reboot_attempts"] = attempt
            try:
                rp = _run([sys.executable, zctl_bin, "--host", host, "reboot", "fastboot"], timeout=20.0)
                rc = int(getattr(rp, "returncode", 1))
                txt = (getattr(rp, "stdout", "") + getattr(rp, "stderr", "")).strip()
                out["return_reboot_rc"] = rc
                if txt:
                    reboot_outputs.append(txt[:240])
                if rc == 0 or "rebooting" in txt.lower() or "reboot_busy" in txt.lower() or "409" in txt:
                    break
            except Exception as exc:
                out["return_reboot_error"] = str(exc)
                reboot_outputs.append(str(exc)[:240])
            # Before retrying, check whether device already dropped into fastboot (e.g. HTTP closed mid-reset)
            if _fb_fn():
                break
            if attempt < max_reboot_attempts:
                _sleep(2.0)
        if reboot_outputs:
            out["return_reboot_out"] = " | ".join(reboot_outputs)

    wait_res = wait_fastboot_or_android_on_return(
        timeout_s=timeout_fastboot_s,
        poll_s=poll_s,
        settle_s=settle_s,
        kick_after_s=kick_after_s,
        max_kicks=max_kicks,
        has_recorded_port=_has_recorded_usb_port(src_root),
        fastboot_devices_fn=_fb_fn,
        lan_status_fn=_lan_fn,
        usbkick_fn=_kick_fn,
        clock_fn=_clock,
        sleep_fn=_sleep,
    )
    out["return_wait"] = wait_res

    if wait_res["state"] == "android":
        out["return_android_ok"] = True
        out["return_via"] = "direct_android"
        out["return_android_s"] = wait_res["elapsed_s"]
        return out

    if wait_res["state"] != "fastboot":
        out["return_android_ok"] = False
        out["return_error"] = "fastboot_not_seen_on_return"
        return out

    try:
        serial = wait_res.get("serial")
        fb_cmd = ["fastboot"] + (["-s", str(serial)] if serial else []) + ["boot", str(stock_boot)]
        rb = _run(fb_cmd, timeout=45.0)
        rb_rc = int(getattr(rb, "returncode", 1))
        out["return_fastboot_boot"] = (getattr(rb, "stdout", "") + getattr(rb, "stderr", "")).strip()
        out["return_fastboot_rc"] = rb_rc
        if rb_rc != 0:
            out["return_android_ok"] = False
            out["return_error"] = f"fastboot_boot_failed_rc={rb_rc}"
            return out
    except Exception as exc:
        out["return_android_ok"] = False
        out["return_error"] = repr(exc)
        return out

    t_and = _clock()
    and_deadline = t_and + max(1.0, float(timeout_android_s))
    while _clock() < and_deadline:
        st = _lan_fn()
        if isinstance(st, dict) and st.get("os") == "android":
            out["return_android_ok"] = True
            out["return_via"] = "fastboot_stock_boot"
            out["return_android_s"] = round(max(0.0, _clock() - t_and), 3)
            return out
        _sleep(min(2.0, max(0.0, and_deadline - _clock())))

    out["return_android_ok"] = False
    out["return_android_s"] = round(max(0.0, _clock() - t_and), 3)
    out["return_error"] = "android_not_seen_after_fastboot_boot"
    return out


def should_abort_sequence(wave_rc: int, summary_obj: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Enforce zero-retry stop rule whenever fastboot enumeration or business verdict fails."""
    if summary_obj:
        ua_rc = summary_obj.get("usb_attach_rc")
        ua_out = str(summary_obj.get("usb_attach_out", ""))
        if (ua_rc is not None and int(ua_rc) != 0) or "NO_FASTBOOT" in ua_out or "needs_physical_replug" in ua_out:
            return True, "NO_FASTBOOT_OR_USB_ATTACH_FAIL: hard-stop with zero retries"
        if summary_obj.get("error"):
            return True, f"wave_summary_error:{str(summary_obj.get('error'))[:160]}"
        if summary_obj.get("return_android_ok") is False:
            return True, "return_android_failed: hard-stop pending inspection"
        o2_v = summary_obj.get("o2_verdict")
        if isinstance(o2_v, dict) and o2_v.get("ok") is False:
            return True, "o2_verdict_failed: hard-stop pending inspection"
        obs11_v = summary_obj.get("obs11_verdict")
        if isinstance(obs11_v, dict) and obs11_v.get("verdict") == "FAIL":
            return True, "obs11_verdict_failed: hard-stop pending inspection"
        daily_v = summary_obj.get("daily_combo_verdict")
        if isinstance(daily_v, dict) and daily_v.get("ok") is False:
            return True, "daily_combo_verdict_failed: hard-stop pending inspection"
        tier2_v = summary_obj.get("tier2_verdict")
        if isinstance(tier2_v, dict) and tier2_v.get("ok") is False:
            return True, "tier2_verdict_failed: hard-stop pending inspection"
    if wave_rc != 0:
        return True, f"wave_failed_rc={wave_rc}: hard-stop pending inspection"
    return False, "ok"


def _load_os_trial_edit_module() -> Any:
    mod_path = REPO_ROOT / "tools/zizhan/mac/os-trial-edit.py"
    spec = importlib.util.spec_from_file_location("zizhan_os_trial_edit_preflight", mod_path)
    if not spec or not spec.loader:
        raise RuntimeError(f"failed to load {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_lan_rescue_module() -> Any:
    mod_path = REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"
    spec = importlib.util.spec_from_file_location("zizhan_lan_rescue_preflight", mod_path)
    if not spec or not spec.loader:
        raise RuntimeError(f"failed to load {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _record_physical_replug_marker(src_root: Path) -> None:
    marker = src_root / PHYSICAL_REPLUG_MARKER_REL
    try:
        _write_json_atomic(
            marker,
            {
                "replugged_at_epoch": round(time.time(), 3),
                "source": "post-replug-orchestrator --confirm-replugged",
            },
        )
    except OSError:
        pass


def build_wave_plan(
    src_root: Path,
    *,
    preset: str = DEFAULT_PRESET,
    version: str = DEFAULT_VERSION,
    o2_version: str | None = None,
    o2_image: Path | None = None,
    cam_image: Path | None = None,
    tier2_image: Path | None = None,
    default_image: Path | None = None,
    ui_dylib: Path | None = None,
    audio_hal: Path | None = None,
    bt_dylib: Path | None = None,
    init_bin: Path | None = None,
    wifi_service: Path | None = None,
    stock_boot: Path | None = None,
    os_tag: str = DEFAULT_OS_TAG,
    wave_dir: Path | None = None,
    clean_reboot_after_abl: bool = False,
) -> dict[str, Any]:
    """Construct the canonical post-replug execution plan (`legacy-3wave` or `v61-du176-default`)."""
    if preset not in PRESET_CHOICES:
        raise ValueError(f"unsupported preset {preset!r}; expected one of {PRESET_CHOICES}")
    wdir = wave_dir or (src_root / "work/ipa-compat-1210")
    sboot = stock_boot or (src_root.parent / "backup/2026-11-21-m3/boot_b.stock.img")
    lan_reboot_cmd = [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"]

    if preset == "v61-du176-default":
        t2_img = tier2_image or (src_root / "out/phase78-v61-tier2-silent/pong-xnu-initial.img")
        def_img = default_image or (src_root / "out/phase79-v61-default-silent/pong-xnu-initial.img")
        t2_script = REPO_ROOT / "tools/zizhan/mac/run-wave-tier2-apps15.py"
        daily_script = wdir / "run-wave-phase54-daily-combo.py"
        t2_out_dir = wdir / "wave-phase80-v61-du176-tier2"
        daily_out_dir = wdir / "wave-phase80-v61-default-daily-combo"
        t2_sha_prefix = V61_TIER2_SHA256_PREFIX if tier2_image is None else None
        def_sha_prefix = V61_DEFAULT_SHA256_PREFIX if default_image is None else None
        waves = [
            {
                "id": "wave1-v61-du176-tier2",
                "goal": "DU-176 v61 dual-256 MiB Tier 2 (10,207 MiB + 15-app resident soak, zero Maps SIGABRT)",
                "requires_cooldown_s": MIN_COOLDOWN_S,
                "post_wave_clean_reboot": True,
                "image": str(t2_img),
                "expected_sha256_prefix": t2_sha_prefix,
                "script": str(t2_script),
                "cmd": [
                    sys.executable,
                    str(t2_script),
                    "--image",
                    str(t2_img),
                    "--out",
                    str(t2_out_dir),
                    "--stock-boot",
                    str(sboot),
                ],
                "dry_run_cmd": [
                    sys.executable,
                    str(t2_script),
                    "--image",
                    str(t2_img),
                    "--out",
                    str(t2_out_dir),
                    "--stock-boot",
                    str(sboot),
                    "--dry-run",
                ],
                "summary_path": str(t2_out_dir / "summary.json"),
            },
            {
                "id": "wave2-v61-default-daily-combo",
                "goal": "v61 default-ON Tier 1 (9,983.94 MiB) 18/18 daily-combo zero-regression after clean 45m LAN cooldown",
                "requires_cooldown_s": V61_INTER_WAVE_COOLDOWN_S,
                "post_wave_clean_reboot": True,
                "image": str(def_img),
                "expected_sha256_prefix": def_sha_prefix,
                "script": str(daily_script),
                "cmd": [
                    sys.executable,
                    str(daily_script),
                    "--image",
                    str(def_img),
                    "--out",
                    str(daily_out_dir),
                ],
                "dry_run_cmd": [
                    sys.executable,
                    str(daily_script),
                    "--image",
                    str(def_img),
                    "--out",
                    str(daily_out_dir),
                    "--dry-run",
                ],
                "summary_path": str(daily_out_dir / "summary.json"),
            },
        ]
        return {
            "preset": preset,
            "src_root": str(src_root),
            "version": "phase78-79-v61",
            "requires_os_quintet": False,
            "check_handoff_consistency": True,
            "min_cooldown_s": MIN_COOLDOWN_S,
            "inter_wave_cooldown_s": V61_INTER_WAVE_COOLDOWN_S,
            "max_batt_temp_c": MAX_BATT_TEMP_C,
            "clean_reboot_policy": {
                "enabled": bool(clean_reboot_after_abl),
                "inter_wave_clean_reboot": True,
                "tolerance_s": CLEAN_REBOOT_TOLERANCE_S,
                "marker_path": str(src_root / CLEAN_REBOOT_MARKER_REL),
                "lan_rescue_reboot_cmd": lan_reboot_cmd,
            },
            "stock_boot": str(sboot),
            "waves": waves,
        }

    eff_o2_ver = o2_version if o2_version is not None else (DEFAULT_O2_VERSION if version == DEFAULT_VERSION else version)
    o2_img = o2_image or (src_root / f"out/{eff_o2_ver}-o2-silent/pong-xnu-initial.img")
    cam_img = cam_image or (src_root / f"out/{version}-cam-silent/pong-xnu-initial.img")
    def_img = default_image or (src_root / f"out/{version}-default-silent/pong-xnu-initial.img")
    dylib = ui_dylib or (src_root / "work/raw10-xl-prebuild/libpong-ui18.dylib")
    audio_drv = audio_hal or (src_root / "work/raw10-xl-prebuild/ZizhanAudio.driver")
    bt_lib = bt_dylib or (src_root / "work/raw10-xl-prebuild/bt.dylib")
    init_exe = init_bin or (src_root / "work/raw10-xl-prebuild/init")
    wifi_exe = wifi_service or (src_root / "work/raw10-xl-prebuild/wifi-service18")
    o2_out_dir = wdir / f"wave-{eff_o2_ver}-o2"
    cam_out_dir = wdir / f"wave-{version}-cam"
    daily_out_dir = wdir / f"wave-{version}-daily-combo"
    pre_os_cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/zizhan/mac/os-trial-edit.py"),
        os_tag,
        "--ui-prebuilt",
        str(dylib),
        "--audio-hal",
        str(audio_drv),
        "--bt-dylib",
        str(bt_lib),
        "--init-prebuilt",
        str(init_exe),
        "--wifi-service",
        str(wifi_exe),
        "--activate",
        "--reboot-android-after",
        "--wait-fresh-android",
    ]

    waves = [
        {
            "id": "wave1-o2",
            "goal": "Carbon R8 DU-812 O-2 dispext0 EOTF=0@60Hz + fence wait native presentation without killing backboardd",
            "requires_cooldown_s": MIN_COOLDOWN_S,
            "image": str(o2_img),
            "script": str(wdir / "run-wave-phase53-v42-o2.py"),
            "cmd": [
                sys.executable,
                str(wdir / "run-wave-phase53-v42-o2.py"),
                "--image",
                str(o2_img),
                "--out",
                str(o2_out_dir),
            ],
            "dry_run_cmd": [
                sys.executable,
                str(wdir / "run-wave-phase53-v42-o2.py"),
                "--image",
                str(o2_img),
                "--out",
                str(o2_out_dir),
                "--dry-run",
            ],
            "summary_path": str(o2_out_dir / "summary.json"),
        },
        {
            "id": "wave2-os-and-cam",
            "goal": "Refresh OS Wave 2 quintet (libpong-ui18.dylib + ZizhanAudio.driver + bt.dylib + init + wifi-service18) -> 41m cooldown -> OBS-11 IMX766 <20ms",
            "requires_cooldown_s": MIN_COOLDOWN_S,
            "pre_os_refresh_cmd": pre_os_cmd,
            "pre_os_refresh_dry_run_cmd": [*pre_os_cmd, "--dry-run"],
            "ui_dylib": str(dylib),
            "audio_hal": str(audio_drv),
            "bt_dylib": str(bt_lib),
            "init_bin": str(init_exe),
            "wifi_service": str(wifi_exe),
            "image": str(cam_img),
            "script": str(wdir / "run-wave-phase53-v44-cam.py"),
            "cmd": [
                sys.executable,
                str(wdir / "run-wave-phase53-v44-cam.py"),
                "--image",
                str(cam_img),
                "--out",
                str(cam_out_dir),
            ],
            "dry_run_cmd": [
                sys.executable,
                str(wdir / "run-wave-phase53-v44-cam.py"),
                "--image",
                str(cam_img),
                "--out",
                str(cam_out_dir),
                "--dry-run",
            ],
            "summary_path": str(cam_out_dir / "summary.json"),
        },
        {
            "id": "wave3-daily-combo",
            "goal": "DU-794..797 Safari sleep/wake + 6 stock apps + 5 Chinese apps + 5x fold/unfold",
            "requires_cooldown_s": MIN_COOLDOWN_S,
            "image": str(def_img),
            "script": str(wdir / "run-wave-phase54-daily-combo.py"),
            "cmd": [
                sys.executable,
                str(wdir / "run-wave-phase54-daily-combo.py"),
                "--image",
                str(def_img),
                "--out",
                str(daily_out_dir),
            ],
            "dry_run_cmd": [
                sys.executable,
                str(wdir / "run-wave-phase54-daily-combo.py"),
                "--image",
                str(def_img),
                "--out",
                str(daily_out_dir),
                "--dry-run",
            ],
            "summary_path": str(daily_out_dir / "summary.json"),
        },
    ]
    return {
        "preset": preset,
        "src_root": str(src_root),
        "version": version,
        "o2_version": eff_o2_ver,
        "os_tag": os_tag,
        "requires_os_quintet": True,
        "check_handoff_consistency": False,
        "min_cooldown_s": MIN_COOLDOWN_S,
        "max_batt_temp_c": MAX_BATT_TEMP_C,
        "clean_reboot_policy": {
            "enabled": bool(clean_reboot_after_abl),
            "tolerance_s": CLEAN_REBOOT_TOLERANCE_S,
            "marker_path": str(src_root / CLEAN_REBOOT_MARKER_REL),
            "lan_rescue_reboot_cmd": lan_reboot_cmd,
        },
        "stock_boot": str(sboot),
        "ui_dylib": str(dylib),
        "audio_hal": str(audio_drv),
        "bt_dylib": str(bt_lib),
        "init_bin": str(init_exe),
        "wifi_service": str(wifi_exe),
        "waves": waves,
    }


def run_offline_preflight(plan: dict[str, Any], *, check_scripts: bool = True) -> dict[str, Any]:
    """Validate silent boot images, SHA-256 prefixes, handoff consistency, rollback image, optional OS quintet, and wave scripts without touching any device."""
    errors: list[str] = []
    checks: dict[str, Any] = {}

    # 1. Silent boot images via daily-use-regression.py --mode daily --dry-run (+ optional expected SHA-256 prefix)
    daily_reg = REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"
    for w in plan["waves"]:
        img = Path(w["image"])
        key = f"image:{w['id']}"
        if not img.is_file():
            errors.append(f"missing_image:{w['id']}:{img}")
            checks[key] = {"ok": False, "reason": "missing"}
            continue
        actual_sha = _sha256_file(img)
        exp_prefix = w.get("expected_sha256_prefix")
        sha_ok = (not exp_prefix) or actual_sha.startswith(str(exp_prefix))
        p = subprocess.run(
            [
                sys.executable,
                str(daily_reg),
                "--mode",
                "daily",
                "--require-silent-bootargs",
                "--image",
                str(img),
                "--dry-run",
            ],
            capture_output=True, text=True, timeout=30, check=False,
        )
        ok = (p.returncode == 0) and sha_ok
        checks[key] = {
            "ok": ok,
            "rc": p.returncode,
            "sha256": actual_sha[:16],
            "expected_sha256_prefix": exp_prefix,
            "sha256_ok": sha_ok,
            "output": (p.stdout + p.stderr).strip()[:200],
        }
        if p.returncode != 0:
            errors.append(f"silent_preflight_failed:{w['id']}")
        if not sha_ok:
            errors.append(f"image_sha256_mismatch:{w['id']}:expected={exp_prefix}:actual={actual_sha[:16]}")

        if check_scripts:
            sc = Path(w["script"])
            skey = f"script:{w['id']}"
            if not sc.is_file():
                errors.append(f"missing_wave_script:{w['id']}:{sc}")
                checks[skey] = {"ok": False, "reason": "missing"}
            else:
                try:
                    compile(sc.read_text(encoding="utf-8"), str(sc), "exec")
                    syntax_ok = True
                    syntax_err = ""
                except (SyntaxError, OSError) as exc:
                    syntax_ok = False
                    syntax_err = str(exc)[:120]
                if not syntax_ok:
                    checks[skey] = {"ok": False, "reason": syntax_err}
                    errors.append(f"syntax_check_failed:{w['id']}:{syntax_err}")
                elif ok and "dry_run_cmd" in w:
                    dry_env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
                    if plan.get("src_root"):
                        dry_env["ZIZHAN_SRC"] = str(plan["src_root"])
                    try:
                        dr_w = subprocess.run(
                            w["dry_run_cmd"],
                            env=dry_env,
                            capture_output=True,
                            text=True,
                            timeout=30,
                            check=False,
                        )
                        dr_w_ok = dr_w.returncode == 0
                        checks[skey] = {
                            "ok": dr_w_ok,
                            "dry_run_rc": dr_w.returncode,
                            "output": (dr_w.stdout + dr_w.stderr).strip()[:200],
                        }
                        if not dr_w_ok:
                            errors.append(f"wave_dry_run_failed:{w['id']}:rc={dr_w.returncode}")
                    except (subprocess.TimeoutExpired, OSError) as exc:
                        checks[skey] = {"ok": False, "reason": str(exc)[:120]}
                        errors.append(f"wave_dry_run_error:{w['id']}:{str(exc)[:120]}")
                else:
                    checks[skey] = {"ok": True}

    # 2. Prebuilt Wave 2 userland quintet (only when preset requires OS window refresh)
    if plan.get("requires_os_quintet", True):
        ote = _load_os_trial_edit_module()

        ui_chk = ote.validate_ui_dylib(Path(plan["ui_dylib"]))
        checks["ui_dylib"] = ui_chk
        if not ui_chk["ok"]:
            errors.append(f"ui_dylib_invalid:{','.join(ui_chk['errors'])}")

        audio_chk = ote.validate_audio_hal_bundle(Path(plan["audio_hal"]))
        checks["audio_hal"] = audio_chk
        if not audio_chk["ok"]:
            errors.append(f"audio_hal_invalid:{','.join(audio_chk['errors'])}")

        bt_chk = ote.validate_bt_dylib(Path(plan["bt_dylib"]))
        checks["bt_dylib"] = bt_chk
        if not bt_chk["ok"]:
            errors.append(f"bt_dylib_invalid:{','.join(bt_chk['errors'])}")

        init_chk = ote.validate_init_binary(Path(plan["init_bin"]))
        checks["init_bin"] = init_chk
        if not init_chk["ok"]:
            errors.append(f"init_bin_invalid:{','.join(init_chk['errors'])}")

        wifi_chk = ote.validate_wifi_service_binary(Path(plan["wifi_service"]))
        checks["wifi_service"] = wifi_chk
        if not wifi_chk["ok"]:
            errors.append(f"wifi_service_invalid:{','.join(wifi_chk['errors'])}")

        # 2b. End-to-end offline dry-run of Wave 2 os-trial-edit.py staging command
        w2 = next((w for w in plan["waves"] if w["id"] == "wave2-os-and-cam"), None)
        if check_scripts and w2 and "pre_os_refresh_dry_run_cmd" in w2:
            env = dict(os.environ)
            if plan.get("src_root"):
                env["ZIZHAN_SRC"] = str(plan["src_root"])
            dr = subprocess.run(
                w2["pre_os_refresh_dry_run_cmd"],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            dr_ok = dr.returncode == 0
            dr_summary: dict[str, Any] = {"ok": dr_ok, "rc": dr.returncode}
            try:
                dr_obj = json.loads(dr.stdout)
                dr_summary["injections"] = [i.get("component") for i in dr_obj.get("injections", [])]
                dr_summary["errors"] = dr_obj.get("errors", [])
                dr_ok = dr_ok and bool(dr_obj.get("ok"))
                dr_summary["ok"] = dr_ok
            except Exception:
                dr_summary["output"] = (dr.stdout + dr.stderr).strip()[:200]
                dr_ok = False
                dr_summary["ok"] = False
            checks["wave2_os_refresh_dry_run"] = dr_summary
            if not dr_ok:
                errors.append(f"wave2_os_refresh_dry_run_failed:{dr_summary.get('errors') or dr_summary.get('output', '')}")

    # 2c. Handoff SHA-256 consistency check (enabled for v61-du176-default preset)
    if plan.get("check_handoff_consistency", False):
        lr = _load_lan_rescue_module()
        hc = lr.verify_handoff_hashes(Path(plan["src_root"]))
        checks["handoff_consistency"] = hc
        if not hc.get("ok"):
            errors.append(f"handoff_consistency_failed:{hc.get('mismatches')}")

    # 3. Stock Android rollback boot image
    sboot = Path(plan["stock_boot"])
    if not sboot.is_file():
        errors.append(f"missing_stock_boot:{sboot}")
        checks["stock_boot"] = {"ok": False}
    else:
        checks["stock_boot"] = {"ok": True, "bytes": sboot.stat().st_size}

    return {"ok": len(errors) == 0, "errors": errors, "checks": checks}


def probe_device_readonly(
    src_root: Path,
    *,
    require_clean_reboot: bool = False,
    check_adb: bool = True,
    min_cooldown_s: int = MIN_COOLDOWN_S,
) -> dict[str, Any]:
    """Strictly read-only check of wired USB ADB and LAN :8090 Android status (never enters fastboot)."""
    env = dict(os.environ, ZIZHAN_SRC=str(src_root))
    wired_usb_adb = False
    if check_adb:
        try:
            adb_p = subprocess.run(["adb", "devices", "-l"], env=env, capture_output=True, text=True, timeout=10, check=False)
            wired_usb_adb = any(
                ("device " in ln or ln.endswith("\tdevice")) and "usb:" in ln and ":5555" not in ln
                for ln in adb_p.stdout.splitlines()
            )
        except (subprocess.TimeoutExpired, OSError):
            wired_usb_adb = False
    lan_ok = False
    uptime_s = 0
    batt_temp_c = None
    try:
        lan_p = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
            env=env, capture_output=True, text=True, timeout=15, check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        lan_p = None
    if lan_p is not None and lan_p.returncode == 0:
        try:
            obj = json.loads(lan_p.stdout)
            st = obj.get("status", {})
            lan_ok = st.get("os") == "android"
            uptime_s = int(st.get("uptime_s", 0))
            if "batt_temp_c" in st and st["batt_temp_c"] is not None:
                batt_temp_c = float(st["batt_temp_c"])
            elif "batt_temp_dc" in st and st["batt_temp_dc"] is not None:
                batt_temp_c = round(float(st["batt_temp_dc"]) / 10.0, 1)
        except Exception:
            lan_ok = False

    clean_gate = evaluate_clean_reboot_gate(
        now_ts=time.time(),
        uptime_s=uptime_s,
        last_clean_reboot_ts=read_last_clean_reboot_ts(src_root),
    )
    gate = evaluate_cooldown_gate(
        uptime_s=uptime_s,
        wired_usb_adb=wired_usb_adb,
        lan_android_ok=lan_ok,
        batt_temp_c=batt_temp_c,
        min_cooldown_s=min_cooldown_s,
        require_clean_reboot=require_clean_reboot,
        clean_reboot_verified=clean_gate["verified"],
    )
    return {
        "wired_usb_adb": wired_usb_adb,
        "lan_android_ok": lan_ok,
        "uptime_s": uptime_s,
        "batt_temp_c": batt_temp_c,
        "clean_reboot_gate": clean_gate,
        "cooldown_gate": gate,
    }


def ensure_clean_reboot_before_cooldown(
    src_root: Path,
    *,
    probe_fn: Any = None,
    run_cmd_fn: Any = None,
    sleep_fn: Any = None,
    wait_timeout_s: int = 180,
    poll_s: int = 5,
) -> dict[str, Any]:
    """Bounded (at most 1x) clean `lan-rescue.py reboot` when Android returned from ABL timeout.

    Uses LAN :8090 polling only while waiting for the freshly rebooted Android instance
    (zero ADB polling during reboot/cooldown).
    """
    _probe = probe_fn or probe_device_readonly
    _run = run_cmd_fn or (lambda cmd, env: subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, check=False))
    _sleep = sleep_fn or time.sleep

    dev0 = _probe(src_root, require_clean_reboot=True, check_adb=False)
    cg0 = dev0.get("clean_reboot_gate", {})
    if cg0.get("verified"):
        return {"ok": True, "action": "already_clean", "clean_reboot_gate": cg0}
    if not dev0.get("lan_android_ok"):
        return {"ok": False, "action": "lan_offline", "clean_reboot_gate": cg0}
    if not cg0.get("needs_clean_reboot"):
        return {"ok": True, "action": "reboot_already_pending", "clean_reboot_gate": cg0}

    env = dict(os.environ, ZIZHAN_SRC=str(src_root))
    cmd = [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"]
    try:
        res = _run(cmd, env)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {
            "ok": False,
            "action": "lan_reboot_exception",
            "error": str(exc)[:160],
            "clean_reboot_gate": cg0,
        }
    if getattr(res, "returncode", 1) != 0:
        return {
            "ok": False,
            "action": "lan_reboot_failed",
            "rc": getattr(res, "returncode", 1),
            "clean_reboot_gate": cg0,
        }

    # Wait quietly over LAN :8090 (zero ADB polling) for the fresh Android boot to appear.
    deadline = time.monotonic() + max(1, wait_timeout_s)
    last_dev = dev0
    while time.monotonic() < deadline:
        _sleep(poll_s)
        last_dev = _probe(src_root, require_clean_reboot=True, check_adb=False)
        cg = last_dev.get("clean_reboot_gate", {})
        if last_dev.get("lan_android_ok") and cg.get("verified") and int(last_dev.get("uptime_s", 9999)) < 300:
            return {
                "ok": True,
                "action": "clean_reboot_completed",
                "uptime_s": last_dev.get("uptime_s"),
                "clean_reboot_gate": cg,
            }
    return {
        "ok": False,
        "action": "clean_reboot_timeout",
        "clean_reboot_gate": last_dev.get("clean_reboot_gate", {}),
    }


def wait_for_cooldown_gate(
    src_root: Path,
    *,
    poll_s: int = 30,
    max_wait_s: int = 3600,
    min_cooldown_s: int = MIN_COOLDOWN_S,
    require_clean_reboot: bool = False,
) -> dict[str, Any]:
    """Poll read-only Android status until strict cooldown gate is satisfied.

    Avoids ADB polling while uptime_s < min_cooldown_s; verifies wired USB ADB once
    the LAN uptime window is met.
    """
    t0 = time.monotonic()
    while True:
        dev_lan = probe_device_readonly(
            src_root,
            require_clean_reboot=require_clean_reboot,
            check_adb=False,
            min_cooldown_s=min_cooldown_s,
        )
        if dev_lan["lan_android_ok"] and dev_lan["uptime_s"] >= min_cooldown_s:
            dev = probe_device_readonly(
                src_root,
                require_clean_reboot=require_clean_reboot,
                check_adb=True,
                min_cooldown_s=min_cooldown_s,
            )
        else:
            dev = dev_lan
        gate = dev["cooldown_gate"]
        if gate["eligible"]:
            return dev
        if time.monotonic() - t0 >= max_wait_s:
            raise RuntimeError(f"Timed out waiting for cooldown gate: {gate}")
        rem = gate["remaining_cooldown_s"]
        sleep_for = min(poll_s, max(5, rem))
        print(f"[cooldown] waiting {sleep_for}s (remaining={rem}s, min={min_cooldown_s}s, reasons={gate['reasons']})", flush=True)
        time.sleep(sleep_for)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src-root", type=Path, default=default_src_root())
    ap.add_argument(
        "--preset",
        choices=PRESET_CHOICES,
        default=DEFAULT_PRESET,
        help=f"Wave plan preset: legacy-3wave (default) or v61-du176-default (Wave 1 DU-176 Tier 2 -> 45m LAN cooldown -> Wave 2 v61 default 18/18)",
    )
    ap.add_argument("--version", default=DEFAULT_VERSION, help=f"Silent image prefix for legacy-3wave (default: {DEFAULT_VERSION})")
    ap.add_argument("--o2-version", default=None, help="Optional override prefix for Wave 1 O-2 (default: same as --version)")
    ap.add_argument("--o2-image", type=Path, default=None)
    ap.add_argument("--cam-image", type=Path, default=None)
    ap.add_argument("--tier2-image", type=Path, default=None, help="Optional override image for v61-du176-default Wave 1 Tier 2")
    ap.add_argument("--default-image", type=Path, default=None)
    ap.add_argument("--ui-dylib", type=Path, default=None)
    ap.add_argument("--audio-hal", type=Path, default=None)
    ap.add_argument("--bt-dylib", type=Path, default=None)
    ap.add_argument("--init-bin", type=Path, default=None)
    ap.add_argument("--wifi-service", type=Path, default=None)
    ap.add_argument("--stock-boot", type=Path, default=None)
    ap.add_argument("--os-tag", default=DEFAULT_OS_TAG)
    ap.add_argument("--wave-dir", type=Path, default=None)
    ap.add_argument(
        "--clean-reboot-after-abl",
        action="store_true",
        help="Optional safety gate: require/trigger 1x clean `lan-rescue.py reboot` after ABL-return Android boot before counting cooldown",
    )
    ap.add_argument("--dry-run", action="store_true", help="Offline preflight & plan print only (no device access)")
    ap.add_argument("--check-device", action="store_true", help="Read-only ADB + LAN status & cooldown gate check")
    ap.add_argument("--run", action="store_true", help="Execute planned wave sequence (requires --confirm-replugged)")
    ap.add_argument(
        "--confirm-replugged",
        action="store_true",
        help="Explicit acknowledgement that physical front USB-C replug has been completed",
    )
    ap.add_argument("--skip-os-refresh", action="store_true", help="Skip Wave 2 os-trial-edit.py if already refreshed")
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args(argv)

    plan = build_wave_plan(
        args.src_root,
        preset=args.preset,
        version=args.version,
        o2_version=args.o2_version,
        o2_image=args.o2_image,
        cam_image=args.cam_image,
        tier2_image=args.tier2_image,
        default_image=args.default_image,
        ui_dylib=args.ui_dylib,
        audio_hal=args.audio_hal,
        bt_dylib=args.bt_dylib,
        init_bin=args.init_bin,
        wifi_service=args.wifi_service,
        stock_boot=args.stock_boot,
        os_tag=args.os_tag,
        wave_dir=args.wave_dir,
        clean_reboot_after_abl=args.clean_reboot_after_abl,
    )
    preflight = run_offline_preflight(plan)
    report: dict[str, Any] = {"plan": plan, "offline_preflight": preflight}

    def _emit_report(rc: int) -> int:
        if args.json_out:
            _write_json_atomic(args.json_out, report)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return rc

    if args.run:
        if not args.confirm_replugged:
            report["error"] = "REFUSED: --run requires explicit --confirm-replugged after physical front USB-C replug"
            return _emit_report(2)
        if not preflight["ok"]:
            report["error"] = "REFUSED: offline_preflight failed"
            return _emit_report(1)

        _record_physical_replug_marker(args.src_root)
        run_env = dict(os.environ, ZIZHAN_SRC=str(args.src_root))
        results = []
        try:
            for idx, w in enumerate(plan["waves"]):
                wave_min_cd = int(w.get("requires_cooldown_s", MIN_COOLDOWN_S))
                if args.clean_reboot_after_abl:
                    cr = ensure_clean_reboot_before_cooldown(args.src_root)
                    if not cr.get("ok"):
                        report["aborted_at"] = w["id"]
                        report["abort_reason"] = f"clean_reboot_gate_failed:{cr.get('action')}"
                        report["clean_reboot"] = cr
                        report["results"] = results
                        return _emit_report(1)

                if w["id"] == "wave2-os-and-cam" and not args.skip_os_refresh:
                    dev0 = probe_device_readonly(args.src_root, min_cooldown_s=wave_min_cd)
                    if not dev0["wired_usb_adb"]:
                        report["error"] = "REFUSED: wired USB ADB missing before Wave 2 OS refresh"
                        report["results"] = results
                        return _emit_report(1)
                    try:
                        os_rc = subprocess.run(
                            w["pre_os_refresh_cmd"], env=run_env, timeout=1800, check=False
                        ).returncode
                    except (subprocess.TimeoutExpired, OSError) as exc:
                        report["error"] = f"Wave 2 OS refresh exception: {exc}"
                        report["results"] = results
                        return _emit_report(1)
                    if os_rc != 0:
                        report["error"] = f"Wave 2 OS refresh failed rc={os_rc}"
                        report["results"] = results
                        return _emit_report(1)
                    if args.clean_reboot_after_abl:
                        cr2 = ensure_clean_reboot_before_cooldown(args.src_root)
                        if not cr2.get("ok"):
                            report["aborted_at"] = w["id"]
                            report["abort_reason"] = f"post_os_clean_reboot_failed:{cr2.get('action')}"
                            report["clean_reboot"] = cr2
                            report["results"] = results
                            return _emit_report(1)

                wait_for_cooldown_gate(
                    args.src_root,
                    min_cooldown_s=wave_min_cd,
                    require_clean_reboot=args.clean_reboot_after_abl,
                )
                sp = Path(w["summary_path"])
                pre_mtime_ns = sp.stat().st_mtime_ns if sp.is_file() else 0
                wave_start_ts = time.time() - 1.0
                try:
                    rc = subprocess.run(w["cmd"], env=run_env, timeout=1800, check=False).returncode
                except (subprocess.TimeoutExpired, OSError) as exc:
                    rc = 124
                    summ = {"error": f"wave_subprocess_exception:{exc}"}
                else:
                    summ = None
                    if sp.is_file():
                        st_sp = sp.stat()
                        if st_sp.st_mtime_ns != pre_mtime_ns or st_sp.st_mtime >= wave_start_ts:
                            try:
                                summ = json.loads(sp.read_text(encoding="utf-8"))
                            except Exception:
                                summ = {"error": "corrupt_summary_json"}
                        else:
                            summ = {"error": "stale_summary_json_not_updated"}
                    else:
                        summ = {"error": "missing_summary_json"}
                abort, reason = should_abort_sequence(rc, summ)
                wave_res: dict[str, Any] = {"wave": w["id"], "rc": rc, "abort": abort, "reason": reason}
                results.append(wave_res)
                if abort:
                    report["aborted_at"] = w["id"]
                    report["abort_reason"] = reason
                    report["results"] = results
                    return _emit_report(1)
                if w.get("post_wave_clean_reboot"):
                    rb_cmd = plan["clean_reboot_policy"]["lan_rescue_reboot_cmd"]
                    try:
                        rb_p = subprocess.run(rb_cmd, env=run_env, capture_output=True, text=True, timeout=30, check=False)
                        wave_res["post_wave_clean_reboot_rc"] = rb_p.returncode
                        if rb_p.returncode != 0 and idx + 1 < len(plan["waves"]):
                            report["aborted_at"] = w["id"]
                            report["abort_reason"] = f"post_wave_clean_reboot_failed:rc={rb_p.returncode}"
                            report["results"] = results
                            return _emit_report(1)
                        if idx + 1 < len(plan["waves"]):
                            # Let reboot detach cleanly before starting read-only LAN 45m cooldown wait
                            time.sleep(20.0)
                    except (subprocess.TimeoutExpired, OSError) as exc:
                        wave_res["post_wave_clean_reboot_error"] = str(exc)[:160]
                        if idx + 1 < len(plan["waves"]):
                            report["aborted_at"] = w["id"]
                            report["abort_reason"] = f"post_wave_clean_reboot_exception:{str(exc)[:120]}"
                            report["results"] = results
                            return _emit_report(1)
            report["results"] = results
            return _emit_report(0)
        except Exception as exc:
            report["error"] = f"orchestrator_exception:{exc}"
            report["results"] = results
            return _emit_report(1)

    if args.check_device:
        first_cd = int(plan["waves"][0].get("requires_cooldown_s", MIN_COOLDOWN_S)) if plan["waves"] else MIN_COOLDOWN_S
        report["device_readonly"] = probe_device_readonly(
            args.src_root,
            require_clean_reboot=args.clean_reboot_after_abl,
            min_cooldown_s=first_cd,
        )

    if args.json_out:
        _write_json_atomic(args.json_out, report)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if not preflight["ok"]:
        return 1
    if args.check_device and not report["device_readonly"]["cooldown_gate"]["eligible"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
