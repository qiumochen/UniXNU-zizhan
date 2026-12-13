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
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
MIN_COOLDOWN_S = 2460  # 41 minutes
MAX_BATT_TEMP_C = 36.0
DEFAULT_VERSION = "phase54-v46"
DEFAULT_OS_TAG = "fix-phase54-v46-raw10xl-v78-64g"


def default_src_root() -> Path:
    env_src = os.environ.get("ZIZHAN_SRC")
    if env_src:
        return Path(env_src)
    return REPO_ROOT.parent


def evaluate_cooldown_gate(
    *,
    uptime_s: int,
    wired_usb_adb: bool,
    lan_android_ok: bool,
    batt_temp_c: float | None = None,
    min_cooldown_s: int = MIN_COOLDOWN_S,
    max_batt_temp_c: float = MAX_BATT_TEMP_C,
) -> dict[str, Any]:
    """Pure policy check for whether the device is eligible to enter fastboot."""
    reasons: list[str] = []
    if not wired_usb_adb:
        reasons.append("wired_usb_adb_missing")
    if not lan_android_ok:
        reasons.append("lan_rescue_android_offline")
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


def should_abort_sequence(wave_rc: int, summary_obj: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Enforce zero-retry stop rule whenever fastboot enumeration fails."""
    if summary_obj:
        ua_rc = summary_obj.get("usb_attach_rc")
        ua_out = str(summary_obj.get("usb_attach_out", ""))
        if (ua_rc is not None and int(ua_rc) != 0) or "NO_FASTBOOT" in ua_out or "needs_physical_replug" in ua_out:
            return True, "NO_FASTBOOT_OR_USB_ATTACH_FAIL: hard-stop with zero retries"
    if wave_rc != 0:
        return True, f"wave_failed_rc={wave_rc}: hard-stop pending inspection"
    return False, "ok"


def build_wave_plan(
    src_root: Path,
    *,
    version: str = DEFAULT_VERSION,
    o2_image: Path | None = None,
    cam_image: Path | None = None,
    default_image: Path | None = None,
    ui_dylib: Path | None = None,
    stock_boot: Path | None = None,
    os_tag: str = DEFAULT_OS_TAG,
    wave_dir: Path | None = None,
) -> dict[str, Any]:
    """Construct the canonical 3-wave post-replug execution plan."""
    o2_img = o2_image or (src_root / f"out/{version}-o2-silent/pong-xnu-initial.img")
    cam_img = cam_image or (src_root / f"out/{version}-cam-silent/pong-xnu-initial.img")
    def_img = default_image or (src_root / f"out/{version}-default-silent/pong-xnu-initial.img")
    dylib = ui_dylib or (src_root / "work/raw10-xl-prebuild/libpong-ui18.dylib")
    wdir = wave_dir or (src_root / "work/ipa-compat-1210")
    sboot = stock_boot or (src_root.parent / "backup/2026-11-21-m3/boot_b.stock.img")

    waves = [
        {
            "id": "wave1-o2",
            "goal": "DU-812 O-2 dispext0 fold/hold/unfold without killing backboardd",
            "requires_cooldown_s": MIN_COOLDOWN_S,
            "image": str(o2_img),
            "script": str(wdir / "run-wave-phase53-v42-o2.py"),
            "cmd": [sys.executable, str(wdir / "run-wave-phase53-v42-o2.py"), "--image", str(o2_img)],
            "dry_run_cmd": [sys.executable, str(wdir / "run-wave-phase53-v42-o2.py"), "--image", str(o2_img), "--dry-run"],
            "summary_path": str(wdir / "wave-phase53-v42-o2/summary.json"),
        },
        {
            "id": "wave2-os-and-cam",
            "goal": "Refresh OS libpong-ui18.dylib (v46 RAW10_XL) -> 41m cooldown -> OBS-11 IMX766 Metal SoftISP",
            "requires_cooldown_s": MIN_COOLDOWN_S,
            "pre_os_refresh_cmd": [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/os-trial-edit.py"),
                os_tag,
                "--ui",
                "--activate",
                "--reboot-android-after",
                "--wait-fresh-android",
            ],
            "ui_dylib": str(dylib),
            "image": str(cam_img),
            "script": str(wdir / "run-wave-phase53-v44-cam.py"),
            "cmd": [sys.executable, str(wdir / "run-wave-phase53-v44-cam.py"), "--image", str(cam_img)],
            "dry_run_cmd": [sys.executable, str(wdir / "run-wave-phase53-v44-cam.py"), "--image", str(cam_img), "--dry-run"],
            "summary_path": str(wdir / "wave-phase54-v46-cam/summary.json"),
        },
        {
            "id": "wave3-daily-combo",
            "goal": "DU-794..797 Safari sleep/wake + 6 stock apps + 5 Chinese apps + 5x fold/unfold",
            "requires_cooldown_s": MIN_COOLDOWN_S,
            "image": str(def_img),
            "script": str(wdir / "run-wave-phase54-daily-combo.py"),
            "cmd": [sys.executable, str(wdir / "run-wave-phase54-daily-combo.py"), "--image", str(def_img)],
            "dry_run_cmd": [sys.executable, str(wdir / "run-wave-phase54-daily-combo.py"), "--image", str(def_img), "--dry-run"],
            "summary_path": str(wdir / "wave-phase54-daily-combo/summary.json"),
        },
    ]
    return {
        "version": version,
        "min_cooldown_s": MIN_COOLDOWN_S,
        "max_batt_temp_c": MAX_BATT_TEMP_C,
        "stock_boot": str(sboot),
        "ui_dylib": str(dylib),
        "waves": waves,
    }


def run_offline_preflight(plan: dict[str, Any], *, check_scripts: bool = True) -> dict[str, Any]:
    """Validate silent boot images, rollback image, UI dylib, and wave scripts without touching any device."""
    errors: list[str] = []
    checks: dict[str, Any] = {}

    # 1. Silent boot images via daily-use-regression.py --mode daily --dry-run
    daily_reg = REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"
    for w in plan["waves"]:
        img = Path(w["image"])
        key = f"image:{w['id']}"
        if not img.is_file():
            errors.append(f"missing_image:{w['id']}:{img}")
            checks[key] = {"ok": False, "reason": "missing"}
            continue
        p = subprocess.run(
            [sys.executable, str(daily_reg), "--mode", "daily", "--image", str(img), "--dry-run"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        ok = p.returncode == 0
        checks[key] = {"ok": ok, "rc": p.returncode, "output": (p.stdout + p.stderr).strip()[:200]}
        if not ok:
            errors.append(f"silent_preflight_failed:{w['id']}")

        if check_scripts:
            sc = Path(w["script"])
            skey = f"script:{w['id']}"
            if not sc.is_file():
                errors.append(f"missing_wave_script:{w['id']}:{sc}")
                checks[skey] = {"ok": False, "reason": "missing"}
            else:
                cp = subprocess.run(
                    [sys.executable, "-m", "py_compile", str(sc)],
                    capture_output=True, text=True, timeout=15, check=False,
                )
                checks[skey] = {"ok": cp.returncode == 0}
                if cp.returncode != 0:
                    errors.append(f"py_compile_failed:{w['id']}:{cp.stderr.strip()[:120]}")

    # 2. Prebuilt libpong-ui18.dylib existence & optional codesign check on macOS
    dylib = Path(plan["ui_dylib"])
    if not dylib.is_file():
        errors.append(f"missing_ui_dylib:{dylib}")
        checks["ui_dylib"] = {"ok": False, "reason": "missing"}
    else:
        cs = subprocess.run(["codesign", "-vv", str(dylib)], capture_output=True, text=True, timeout=15, check=False)
        checks["ui_dylib"] = {"ok": cs.returncode == 0, "bytes": dylib.stat().st_size}
        if cs.returncode != 0:
            errors.append(f"ui_dylib_codesign_invalid:{cs.stderr.strip()[:120]}")

    # 3. Stock Android rollback boot image
    sboot = Path(plan["stock_boot"])
    if not sboot.is_file():
        errors.append(f"missing_stock_boot:{sboot}")
        checks["stock_boot"] = {"ok": False}
    else:
        checks["stock_boot"] = {"ok": True, "bytes": sboot.stat().st_size}

    return {"ok": len(errors) == 0, "errors": errors, "checks": checks}


def probe_device_readonly(src_root: Path) -> dict[str, Any]:
    """Strictly read-only check of wired USB ADB and LAN :8090 Android status (never enters fastboot)."""
    env = dict(os.environ, ZIZHAN_SRC=str(src_root))
    adb_p = subprocess.run(["adb", "devices", "-l"], env=env, capture_output=True, text=True, timeout=10, check=False)
    wired_usb_adb = any(
        ("device " in ln or ln.endswith("\tdevice")) and "usb:" in ln and ":5555" not in ln
        for ln in adb_p.stdout.splitlines()
    )
    lan_p = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
        env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    lan_ok = False
    uptime_s = 0
    batt_temp_c = None
    if lan_p.returncode == 0:
        try:
            obj = json.loads(lan_p.stdout)
            st = obj.get("status", {})
            lan_ok = st.get("os") == "android"
            uptime_s = int(st.get("uptime_s", 0))
            if "batt_temp_c" in st and st["batt_temp_c"] is not None:
                batt_temp_c = float(st["batt_temp_c"])
        except Exception:
            lan_ok = False

    gate = evaluate_cooldown_gate(
        uptime_s=uptime_s,
        wired_usb_adb=wired_usb_adb,
        lan_android_ok=lan_ok,
        batt_temp_c=batt_temp_c,
    )
    return {
        "wired_usb_adb": wired_usb_adb,
        "lan_android_ok": lan_ok,
        "uptime_s": uptime_s,
        "batt_temp_c": batt_temp_c,
        "cooldown_gate": gate,
    }


def wait_for_cooldown_gate(src_root: Path, *, poll_s: int = 30, max_wait_s: int = 3300) -> dict[str, Any]:
    """Poll read-only Android status until strict 41m cooldown gate is satisfied."""
    t0 = time.monotonic()
    while True:
        dev = probe_device_readonly(src_root)
        gate = dev["cooldown_gate"]
        if gate["eligible"]:
            return dev
        if time.monotonic() - t0 >= max_wait_s:
            raise RuntimeError(f"Timed out waiting for cooldown gate: {gate}")
        rem = gate["remaining_cooldown_s"]
        sleep_for = min(poll_s, max(5, rem))
        print(f"[cooldown] waiting {sleep_for}s (remaining={rem}s, reasons={gate['reasons']})", flush=True)
        time.sleep(sleep_for)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src-root", type=Path, default=default_src_root())
    ap.add_argument("--version", default=DEFAULT_VERSION, help="Silent image prefix (default: phase54-v46)")
    ap.add_argument("--o2-image", type=Path, default=None)
    ap.add_argument("--cam-image", type=Path, default=None)
    ap.add_argument("--default-image", type=Path, default=None)
    ap.add_argument("--ui-dylib", type=Path, default=None)
    ap.add_argument("--stock-boot", type=Path, default=None)
    ap.add_argument("--os-tag", default=DEFAULT_OS_TAG)
    ap.add_argument("--wave-dir", type=Path, default=None)
    ap.add_argument("--dry-run", action="store_true", help="Offline preflight & plan print only (no device access)")
    ap.add_argument("--check-device", action="store_true", help="Read-only ADB + LAN status & 41m cooldown gate check")
    ap.add_argument("--run", action="store_true", help="Execute 3-wave sequence (requires --confirm-replugged)")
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
        version=args.version,
        o2_image=args.o2_image,
        cam_image=args.cam_image,
        default_image=args.default_image,
        ui_dylib=args.ui_dylib,
        stock_boot=args.stock_boot,
        os_tag=args.os_tag,
        wave_dir=args.wave_dir,
    )
    preflight = run_offline_preflight(plan)
    report: dict[str, Any] = {"plan": plan, "offline_preflight": preflight}

    if args.run:
        if not args.confirm_replugged:
            report["error"] = "REFUSED: --run requires explicit --confirm-replugged after physical front USB-C replug"
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 2
        if not preflight["ok"]:
            report["error"] = "REFUSED: offline_preflight failed"
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 1

        results = []
        for w in plan["waves"]:
            if w["id"] == "wave2-os-and-cam" and not args.skip_os_refresh:
                dev0 = probe_device_readonly(args.src_root)
                if not dev0["wired_usb_adb"]:
                    report["error"] = "REFUSED: wired USB ADB missing before Wave 2 OS refresh"
                    report["results"] = results
                    print(json.dumps(report, indent=2, ensure_ascii=False))
                    return 1
                os_rc = subprocess.run(w["pre_os_refresh_cmd"], check=False).returncode
                if os_rc != 0:
                    report["error"] = f"Wave 2 OS refresh failed rc={os_rc}"
                    report["results"] = results
                    print(json.dumps(report, indent=2, ensure_ascii=False))
                    return 1

            wait_for_cooldown_gate(args.src_root)
            rc = subprocess.run(w["cmd"], check=False).returncode
            summ = None
            sp = Path(w["summary_path"])
            if sp.is_file():
                try:
                    summ = json.loads(sp.read_text())
                except Exception:
                    summ = None
            abort, reason = should_abort_sequence(rc, summ)
            results.append({"wave": w["id"], "rc": rc, "abort": abort, "reason": reason})
            if abort:
                report["aborted_at"] = w["id"]
                report["abort_reason"] = reason
                report["results"] = results
                if args.json_out:
                    args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
                print(json.dumps(report, indent=2, ensure_ascii=False))
                return 1
        report["results"] = results
        if args.json_out:
            args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if args.check_device:
        report["device_readonly"] = probe_device_readonly(args.src_root)

    out_txt = json.dumps(report, indent=2, ensure_ascii=False)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(out_txt + "\n")
    print(out_txt)
    if not preflight["ok"]:
        return 1
    if args.check_device and not report["device_readonly"]["cooldown_gate"]["eligible"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
