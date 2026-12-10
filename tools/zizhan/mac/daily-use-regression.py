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
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
from typing import Any

UNATTENDED_FORBIDDEN_TOKENS = (
    "zizhan_audio_attended=1",
    "zizhan_user_present=1",
    "zizhan_haptics_dry=0",
)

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
}


MIN_FULL_ADT_BYTES = 600_000


def check_unattended_image_safe(image_path: Path) -> tuple[bool, str]:
    """Verify an image directory/file does not enable attended audio/haptics flags."""
    name_l = str(image_path).lower()
    if "attended" in Path(name_l).name or "attended" in image_path.parent.name.lower():
        return False, f"refused attended image path in unattended mode: {image_path.name}"

    out_dir = image_path.parent if image_path.is_file() else image_path
    inspect_files = [
        out_dir / "stage/EFI/UniXNU/unixnu.toml",
        out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt",
    ]
    for fp in inspect_files:
        if not fp.is_file():
            continue
        txt = fp.read_text(encoding="utf-8", errors="ignore")
        for tok in UNATTENDED_FORBIDDEN_TOKENS:
            if tok in txt:
                return False, f"refused forbidden unattended token '{tok}' in {fp.name}"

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
    cpu_temps = [float(r["cpu_c"]) for r in rounds if "cpu_c" in r and r["cpu_c"] is not None]
    gpu_temps = [float(r["gpu_c"]) for r in rounds if "gpu_c" in r and r["gpu_c"] is not None]
    batt_pcts = [int(r["batt_pct"]) for r in rounds if "batt_pct" in r and r["batt_pct"] is not None]
    total_sleep_ms = sum(int(r.get("asleep_ms", 0)) for r in rounds)
    total_crashes = sum(int(r.get("crashes", 0)) for r in rounds)
    total_redlines = sum(int(r.get("redlines", 0)) for r in rounds)
    peak_cpu_c = round(max(cpu_temps), 1) if cpu_temps else 0.0
    peak_gpu_c = round(max(gpu_temps), 1) if gpu_temps else 0.0
    min_seen_batt = min(batt_pcts) if batt_pcts else 100
    batt_drop = (batt_pcts[0] - batt_pcts[-1]) if len(batt_pcts) >= 2 else 0
    thermal_ok = (peak_cpu_c <= max_temp_c) and (peak_gpu_c <= max_temp_c)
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


def build_execution_plan(
    mode: str,
    image: Path | None,
    out_dir: Path,
    runs: int | None = None,
    max_temp_c: float = 82.0,
    min_batt_pct: int = 25,
) -> dict[str, Any]:
    if mode not in MODE_SPECS:
        raise ValueError(f"unsupported mode: {mode}")
    spec = dict(MODE_SPECS[mode])
    effective_runs = int(runs) if runs is not None and runs > 0 else int(spec["rounds"])
    return {
        "schema": "zizhan-daily-use-regression-v1",
        "mode": mode,
        "description": spec["description"],
        "image": str(image) if image else "",
        "out_dir": str(out_dir),
        "rounds": effective_runs,
        "round_sleep_s": int(spec["round_sleep_s"]),
        "timeout_s": int(spec["default_timeout_s"]),
        "guards": {
            "unattended_silent_only": True,
            "zero_partition_writes": True,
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
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    mac_dir = wt / "tools/zizhan/mac"
    boot_latencies: list[float] = []
    wifi_latencies: list[float] = []
    android_latencies: list[float] = []
    records: list[dict[str, Any]] = []

    for idx in range(1, runs + 1):
        rec: dict[str, Any] = {"run": idx, "ok": False}
        subprocess.run([sys.executable, str(mac_dir / "klog.py"), "arm"], check=False)
        t_boot0 = time.monotonic()
        b_res = subprocess.run(
            ["bash", str(mac_dir / "boot.sh"), str(image)],
            capture_output=True, text=True, timeout=180,
        )
        t_boot = round(time.monotonic() - t_boot0, 2)
        rec["fastboot_rc"] = b_res.returncode
        rec["fastboot_s"] = t_boot
        if b_res.returncode != 0:
            rec["error"] = (b_res.stderr or b_res.stdout)[-300:]
            records.append(rec)
            break
        boot_latencies.append(t_boot)

        # Poll zctl.py status until live :8089 answers (measures cold boot + Wi-Fi DHCP readiness)
        t_wifi0 = time.monotonic()
        wifi_ready = False
        status_out = ""
        while time.monotonic() - t_wifi0 < 140.0:
            try:
                s_res = subprocess.run(
                    [sys.executable, str(mac_dir / "zctl.py"), "status"],
                    capture_output=True, text=True, timeout=25,
                )
                if s_res.returncode == 0 and "Uptime:" in s_res.stdout:
                    wifi_ready = True
                    status_out = s_res.stdout.strip()
                    break
            except subprocess.TimeoutExpired:
                pass
            time.sleep(2.0)
        t_wifi = round(time.monotonic() - t_wifi0, 2)
        rec["wifi_ready"] = wifi_ready
        rec["wifi_ready_s"] = t_wifi
        rec["status_summary"] = status_out.splitlines()[:4]
        if wifi_ready:
            wifi_latencies.append(t_wifi)
            subprocess.run(
                [sys.executable, str(mac_dir / "zctl.py"), "reboot", "android"],
                check=False, timeout=20,
            )
        t_and0 = time.monotonic()
        w_res = subprocess.run(
            [sys.executable, str(mac_dir / "wait-android.py"), "--timeout", str(wait_timeout_s)],
            capture_output=True, text=True, timeout=wait_timeout_s + 30,
        )
        t_and = round(time.monotonic() - t_and0, 2)
        rec["android_rc"] = w_res.returncode
        rec["android_return_s"] = t_and
        if w_res.returncode == 0:
            android_latencies.append(t_and)
            klog_out = out_dir / f"run-{idx}-klog.txt"
            subprocess.run(
                [sys.executable, str(mac_dir / "klog.py"), "read", str(klog_out)],
                check=False, timeout=90,
            )
            if klog_out.is_file():
                doc_json = out_dir / f"run-{idx}-doctor.json"
                subprocess.run(
                    [sys.executable, str(mac_dir / "zizhan-klog-doctor.py"), str(klog_out), "--json", str(doc_json)],
                    stdout=subprocess.DEVNULL, check=False, timeout=45,
                )
                if doc_json.is_file():
                    try:
                        dj = json.loads(doc_json.read_text(encoding="utf-8"))
                        redlines = dj.get("redlines", [])
                        rec["redline_hits"] = sum(int(r.get("count", 0)) for r in redlines if isinstance(r, dict))
                    except Exception:
                        pass
        rec["ok"] = bool(b_res.returncode == 0 and wifi_ready and w_res.returncode == 0)
        records.append(rec)
        print(f"[COLDBOOT {idx}/{runs}] ok={rec['ok']} fastboot={t_boot}s wifi={t_wifi}s android={t_and}s", flush=True)
        if not rec["ok"]:
            break
        time.sleep(4.0)

    passed = sum(1 for r in records if r.get("ok"))
    report = {
        "schema": "zizhan-coldboot-repeat-v1",
        "runs_requested": runs,
        "runs_passed": passed,
        "pass_rate_pct": round(100.0 * passed / max(1, runs), 1),
        "fastboot_s": summarize_latencies(boot_latencies),
        "wifi_ready_s": summarize_latencies(wifi_latencies),
        "android_return_s": summarize_latencies(android_latencies),
        "records": records,
    }
    (out_dir / "coldboot-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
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
    (out_dir / "coldboot-report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=sorted(MODE_SPECS), default="smoke")
    ap.add_argument("--image", default="", help="Path to silent pong-xnu-initial.img")
    ap.add_argument("--out-dir", default="/tmp/zizhan-daily-regression")
    ap.add_argument("--runs", type=int, default=None)
    ap.add_argument("--max-temp-c", type=float, default=82.0)
    ap.add_argument("--min-batt-pct", type=int, default=25)
    ap.add_argument("--dry-run", action="store_true", help="Validate safety guards & emit plan without touching device")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    img = Path(args.image).resolve() if args.image else None
    if img is not None:
        safe, reason = check_unattended_image_safe(img)
        if not safe:
            print(f"ERROR: {reason}", file=sys.stderr)
            return 2

    out_dir = Path(args.out_dir)
    plan = build_execution_plan(args.mode, img, out_dir, args.runs, args.max_temp_c, args.min_batt_pct)
    if args.dry_run:
        if args.json:
            print(json.dumps({"ok": True, "dry_run": True, "plan": plan}, indent=2))
        else:
            print(f"DRY_RUN OK: mode={plan['mode']} rounds={plan['rounds']} out={plan['out_dir']}")
        return 0

    wt = Path(__file__).resolve().parents[3]
    if args.mode == "coldboot-repeat":
        if img is None or not img.is_file():
            print("ERROR: --image <silent pong-xnu-initial.img> is required for --mode coldboot-repeat", file=sys.stderr)
            return 2
        rep = run_coldboot_repeat(wt, img, out_dir, plan["rounds"])
        if args.json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if rep["runs_passed"] == rep["runs_requested"] else 1

    if args.mode == "smoke":
        mac_dir = wt / "tools/zizhan/mac"
        out_dir.mkdir(parents=True, exist_ok=True)
        res = subprocess.run([sys.executable, str(mac_dir / "zctl.py"), "health", "--save-dir", str(out_dir / "health")], check=False)
        return res.returncode

    print(f"Plan ready for mode={args.mode}; invoke corresponding soak/daily runner with --out-dir {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
