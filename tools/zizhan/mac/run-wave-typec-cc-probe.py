#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-12: Controlled host runner for Android Type-C CC soft-toggle probe and IOAccessoryManager delta check.

By default (`--soft-cc-only`, ON unless `--enter-abl-if-cc-refreshed` is explicitly passed),
this script NEVER enters ABL Fastboot:
  1. Verifies Android is up on LAN rescue (`os == "android"`, `batt_temp <= 36.0 C`).
  2. Captures pre-toggle Mac Studio front USB-C `IOAccessoryManager` snapshot (`Port-USB-C@5/@6`
     `ConnectionCount`) via `usb-attach.py:collect_front_usbc_snapshot()` and wired ADB status.
  3. Pushes `tools/zizhan/phone/typec-cc-refresh.sh` to `/data/local/tmp/typec-cc-refresh.sh`,
     runs `--check-only`, launches detached `nohup ... --soft-cc-toggle`, waits for UDC rebind
     + wired ADB recovery, and pulls `/data/local/tmp/typec-cc-refresh.log`.
  4. Captures post-toggle `IOAccessoryManager` snapshot and computes `cc_connection_delta`:
     `cc_edge_triggered = (cc_connection_delta >= 2 and wired_adb_recovered)`.

Only when `--enter-abl-if-cc-refreshed` is explicitly passed:
  - If `not cc_edge_triggered` and `android_uptime_s < 2520` and `not force_abl`, safely
    skips ABL entry (`SKIPPED_NO_CC_EDGE_SHORT_UPTIME`) and returns 0.
  - Otherwise runs a single-shot `ZIZHAN_BOOT_NO_RETRY=1` `usb-attach.py --enter --pre-reset-dwc3
    --require-usb-adb` probe; on enumeration immediately verifies `verify_android_return_image`
    and returns to stock Android via pure-RAM `fastboot boot <return-image>` + `wait-android.py`
    (zero partition writes). On `NO_FASTBOOT`, hard-stops with zero retries and returns non-zero.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
PHONE_SCRIPT_REL = Path("tools/zizhan/phone/typec-cc-refresh.sh")
USB_ATTACH_REL = Path("tools/zizhan/mac/usb-attach.py")
LAN_RESCUE_REL = Path("tools/zizhan/mac/lan-rescue.py")
WAIT_ANDROID_REL = Path("tools/zizhan/mac/wait-android.py")
BOOT_GUARDS_REL = Path("scripts/zizhan_boot_guards.py")

REMOTE_SCRIPT_PATH = "/data/local/tmp/typec-cc-refresh.sh"
REMOTE_LOG_PATH = "/data/local/tmp/typec-cc-refresh.log"

MAX_BATT_TEMP_C = 36.0
MIN_ABL_UPTIME_S = 2520
MIN_CC_EDGE_DELTA = 2
DEFAULT_POST_TOGGLE_WAIT_S = 6.0
DEFAULT_ADB_POLL_TIMEOUT_S = 20.0
DEFAULT_ADB_POLL_INTERVAL_S = 1.0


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


def _default_front_usbc_snapshot() -> dict[str, Any] | None:
    usb_mod = _load_module(REPO_ROOT / USB_ATTACH_REL, "zizhan_uat12_usb_attach")
    return usb_mod.collect_front_usbc_snapshot()


def _default_verify_return_image(image_path: Path) -> str:
    guards_mod = _load_module(REPO_ROOT / BOOT_GUARDS_REL, "zizhan_uat12_boot_guards")
    return str(guards_mod.verify_android_return_image(image_path))


def _parse_android_lan_status(stdout_text: str) -> dict[str, Any]:
    doc = json.loads(stdout_text)
    if not isinstance(doc, dict):
        raise ValueError("malformed lan-rescue status JSON (expected object)")
    st_obj = doc.get("status") if isinstance(doc.get("status"), dict) else doc
    os_name = str(doc.get("os") or st_obj.get("os") or "").strip().lower()
    if not os_name and st_obj.get("uptime_s") is not None:
        os_name = "android"
    raw_up = st_obj.get("uptime_s")
    uptime_s = int(float(raw_up)) if isinstance(raw_up, (int, float, str)) and str(raw_up).strip() != "" else 0

    batt_temp_c: float | None = None
    if st_obj.get("batt_temp_dc") is not None:
        batt_temp_c = float(st_obj["batt_temp_dc"]) / 10.0
    elif st_obj.get("batt_temp_tenths") is not None:
        batt_temp_c = float(st_obj["batt_temp_tenths"]) / 10.0
    elif st_obj.get("batt_temp_c") is not None:
        batt_temp_c = float(st_obj["batt_temp_c"])
    elif st_obj.get("batt_temp") is not None:
        val = float(st_obj["batt_temp"])
        batt_temp_c = val / 10.0 if val > 100.0 else val

    host = str(doc.get("host") or st_obj.get("host") or "").strip()
    return {
        "host": host,
        "os": os_name,
        "uptime_s": uptime_s,
        "batt_temp_c": round(batt_temp_c, 2) if batt_temp_c is not None else None,
        "raw": doc,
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


def _parse_kv_output(text: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for line in (text or "").splitlines():
        ln = line.strip()
        if not ln or "=" not in ln:
            continue
        key, val = ln.split("=", 1)
        key = key.strip()
        if key:
            parsed[key] = val.strip()
    return parsed


def compute_cc_connection_delta(
    before_snap: dict[str, Any] | None,
    after_snap: dict[str, Any] | None,
) -> dict[str, Any]:
    """Compute per-port and active-port maximum IOAccessoryManager ConnectionCount delta."""
    before_counts = (
        before_snap.get("front_usbc_connection_counts")
        if isinstance(before_snap, dict) and isinstance(before_snap.get("front_usbc_connection_counts"), dict)
        else {}
    )
    after_counts = (
        after_snap.get("front_usbc_connection_counts")
        if isinstance(after_snap, dict) and isinstance(after_snap.get("front_usbc_connection_counts"), dict)
        else {}
    )
    port_deltas: dict[str, int] = {}
    for port in sorted(set(before_counts.keys()) & set(after_counts.keys())):
        b_val = before_counts.get(port)
        a_val = after_counts.get(port)
        if (
            isinstance(b_val, int)
            and not isinstance(b_val, bool)
            and isinstance(a_val, int)
            and not isinstance(a_val, bool)
        ):
            port_deltas[port] = a_val - b_val

    active_ports: list[str] = []
    for snap in (before_snap, after_snap):
        if isinstance(snap, dict) and isinstance(snap.get("front_usbc_active_ports"), list):
            for p in snap["front_usbc_active_ports"]:
                if isinstance(p, str) and p and p not in active_ports:
                    active_ports.append(p)
    active_ports.sort()

    candidate_ports = [p for p in active_ports if p in port_deltas]
    if not candidate_ports:
        candidate_ports = list(port_deltas.keys())

    if candidate_ports:
        best_port = max(candidate_ports, key=lambda p: port_deltas[p])
        max_delta = port_deltas[best_port]
    else:
        best_port = None
        max_delta = 0

    return {
        "port_deltas": port_deltas,
        "active_ports": active_ports,
        "candidate_ports": candidate_ports,
        "max_delta_port": best_port,
        "cc_connection_delta": max_delta,
    }


def _check_wired_adb(
    *,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any],
    serial_filter: str | None = None,
) -> list[str]:
    adb_bin = env.get("ADB_BIN") or "adb"
    res = run_cmd_fn([adb_bin, "devices"], env=env, timeout=10.0)
    if getattr(res, "returncode", 1) != 0:
        return []
    return _parse_wired_adb_devices(getattr(res, "stdout", "") or "", serial_filter=serial_filter)


def _run_dry_run_checks(
    *,
    out_dir: Path | None,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any],
) -> tuple[int, dict[str, Any]]:
    phone_script = REPO_ROOT / PHONE_SCRIPT_REL
    usb_attach = REPO_ROOT / USB_ATTACH_REL
    lan_rescue = REPO_ROOT / LAN_RESCUE_REL
    wait_android = REPO_ROOT / WAIT_ANDROID_REL

    missing: list[str] = []
    for rel, path in (
        (str(PHONE_SCRIPT_REL), phone_script),
        (str(USB_ATTACH_REL), usb_attach),
        (str(LAN_RESCUE_REL), lan_rescue),
        (str(WAIT_ANDROID_REL), wait_android),
    ):
        if not path.is_file():
            missing.append(rel)

    sh_syntax_ok = False
    sh_syntax_err = ""
    if phone_script.is_file():
        res = run_cmd_fn(["sh", "-n", str(phone_script)], env=env, timeout=10.0)
        sh_syntax_ok = int(getattr(res, "returncode", 1)) == 0
        if not sh_syntax_ok:
            sh_syntax_err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()

    ok = (len(missing) == 0) and sh_syntax_ok
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-typec-cc-probe-v1",
        "mode": "dry-run",
        "recorded_at": now_cst(),
        "ok": ok,
        "status": "DRY_RUN_OK" if ok else "DRY_RUN_FAIL",
        "checks": {
            "phone_script_exists": phone_script.is_file(),
            "phone_script_sh_n_ok": sh_syntax_ok,
            "usb_attach_exists": usb_attach.is_file(),
            "lan_rescue_exists": lan_rescue.is_file(),
            "wait_android_exists": wait_android.is_file(),
        },
        "missing": missing,
    }
    if sh_syntax_err:
        summary["sh_syntax_error"] = sh_syntax_err
    if out_dir is not None:
        _write_json_atomic(out_dir / "summary.json", summary)

    if ok:
        print(
            f"DRY_RUN OK: uat12-typec-cc-probe phone_script={PHONE_SCRIPT_REL} "
            f"usb_attach={USB_ATTACH_REL} lan_rescue={LAN_RESCUE_REL}"
        )
        return 0, summary
    print(f"DRY_RUN FAIL: missing={missing} sh_syntax_ok={sh_syntax_ok} err={sh_syntax_err}", file=sys.stderr)
    return 1, summary


def run_probe(
    *,
    out_dir: Path,
    dry_run: bool = False,
    enter_abl_if_cc_refreshed: bool = False,
    force_abl: bool = False,
    try_power_role: bool = False,
    return_image: Path | None = None,
    max_batt_temp_c: float = MAX_BATT_TEMP_C,
    min_abl_uptime_s: int = MIN_ABL_UPTIME_S,
    post_toggle_wait_s: float = DEFAULT_POST_TOGGLE_WAIT_S,
    adb_poll_timeout_s: float = DEFAULT_ADB_POLL_TIMEOUT_S,
    adb_poll_interval_s: float = DEFAULT_ADB_POLL_INTERVAL_S,
    serial: str | None = None,
    src: Path | None = None,
    env: dict[str, str] | None = None,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    front_usbc_snapshot_fn: Callable[[], dict[str, Any] | None] = _default_front_usbc_snapshot,
    verify_return_image_fn: Callable[[Path], str] = _default_verify_return_image,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> tuple[int, dict[str, Any]]:
    """Run UAT-12 Type-C CC soft-toggle probe and optional single-shot ABL verification."""
    src_root = Path(src) if src is not None else DEFAULT_SRC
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

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    eff_return_image = (
        Path(return_image)
        if return_image is not None
        else (src_root.parent / "backup/2026-11-21-m3/boot_b.stock.img")
    )
    adb_bin = eff_env.get("ADB_BIN") or "adb"
    fastboot_bin = eff_env.get("FASTBOOT_BIN") or "fastboot"

    summary: dict[str, Any] = {
        "schema": "zizhan-wave-typec-cc-probe-v1",
        "started_at": now_cst(),
        "mode": "enter-abl-if-cc-refreshed" if enter_abl_if_cc_refreshed else "soft-cc-only",
        "soft_cc_only": not enter_abl_if_cc_refreshed,
        "enter_abl_if_cc_refreshed": bool(enter_abl_if_cc_refreshed),
        "force_abl": bool(force_abl),
        "try_power_role": bool(try_power_role),
        "return_image": str(eff_return_image),
        "boot_no_retry": eff_env.get("ZIZHAN_BOOT_NO_RETRY"),
        "out": str(out_dir),
        "cc_connection_delta": 0,
        "cc_edge_triggered": False,
        "wired_adb_recovered": False,
        "abl_probe_status": "NOT_RUN",
        "uat12_hypothesis_verdict": "UNFINISHED",
    }

    exit_code = 1
    try:
        # Step 1: Verify Android online & battery temperature via lan-rescue.py status
        st_res = run_cmd_fn(
            [sys.executable, str(REPO_ROOT / LAN_RESCUE_REL), "status"],
            env=eff_env,
            timeout=15.0,
        )
        if getattr(st_res, "returncode", 1) != 0 or not (getattr(st_res, "stdout", "") or "").strip():
            raise RuntimeError(
                f"lan-rescue status failed rc={getattr(st_res, 'returncode', 1)}: "
                f"{(getattr(st_res, 'stderr', '') or '').strip()}"
            )
        android_status = _parse_android_lan_status(st_res.stdout)
        summary["android_status"] = {
            "host": android_status["host"],
            "os": android_status["os"],
            "uptime_s": android_status["uptime_s"],
            "batt_temp_c": android_status["batt_temp_c"],
        }
        if android_status["os"] != "android":
            raise RuntimeError(f"Expected Android on LAN rescue, got os={android_status['os']!r}")
        if android_status["batt_temp_c"] is not None and android_status["batt_temp_c"] > max_batt_temp_c:
            raise RuntimeError(
                f"Battery temp {android_status['batt_temp_c']:.1f} C exceeds {max_batt_temp_c:.1f} C safety gate"
            )

        # Step 2: Pre-toggle host IOAccessoryManager snapshot + wired ADB status
        before_usbc = front_usbc_snapshot_fn()
        summary["before_front_usbc"] = before_usbc
        wired_before = _check_wired_adb(env=eff_env, run_cmd_fn=run_cmd_fn, serial_filter=serial)
        summary["wired_adb_before"] = wired_before

        adb_transport = ""
        adb_transport_kind = ""
        if wired_before:
            adb_transport = wired_before[0]
            adb_transport_kind = "wired"
        else:
            # Fallback to LAN ADB via lan-rescue.py adb-tcp
            tcp_res = run_cmd_fn(
                [sys.executable, str(REPO_ROOT / LAN_RESCUE_REL), "adb-tcp"],
                env=eff_env,
                timeout=15.0,
            )
            if getattr(tcp_res, "returncode", 1) != 0:
                raise RuntimeError(
                    f"No wired ADB and lan-rescue adb-tcp failed rc={getattr(tcp_res, 'returncode', 1)}"
                )
            lan_host = android_status["host"]
            if not lan_host:
                try:
                    tcp_doc = json.loads((getattr(tcp_res, "stdout", "") or "").strip() or "{}")
                    lan_host = str(tcp_doc.get("host") or "").strip()
                except ValueError:
                    lan_host = ""
            if not lan_host:
                raise RuntimeError("No wired ADB and unable to resolve phone LAN host for adb-tcp")
            tcp_target = f"{lan_host}:5555"
            conn_res = run_cmd_fn([adb_bin, "connect", tcp_target], env=eff_env, timeout=12.0)
            if getattr(conn_res, "returncode", 1) != 0:
                raise RuntimeError(
                    f"adb connect {tcp_target} failed rc={getattr(conn_res, 'returncode', 1)}: "
                    f"{(getattr(conn_res, 'stderr', '') or getattr(conn_res, 'stdout', '') or '').strip()}"
                )
            adb_transport = tcp_target
            adb_transport_kind = "lan_tcp"

        summary["adb_transport"] = {"target": adb_transport, "kind": adb_transport_kind}

        # Step 3: Push typec-cc-refresh.sh, run --check-only, then trigger detached --soft-cc-toggle
        phone_script = REPO_ROOT / PHONE_SCRIPT_REL
        if not phone_script.is_file():
            raise RuntimeError(f"Phone helper script missing: {phone_script}")

        push_res = run_cmd_fn(
            [adb_bin, "-s", adb_transport, "push", str(phone_script), REMOTE_SCRIPT_PATH],
            env=eff_env,
            timeout=20.0,
        )
        if getattr(push_res, "returncode", 1) != 0:
            raise RuntimeError(
                f"adb push {PHONE_SCRIPT_REL} failed rc={getattr(push_res, 'returncode', 1)}: "
                f"{(getattr(push_res, 'stderr', '') or getattr(push_res, 'stdout', '') or '').strip()}"
            )

        chmod_res = run_cmd_fn(
            [adb_bin, "-s", adb_transport, "shell", "chmod", "755", REMOTE_SCRIPT_PATH],
            env=eff_env,
            timeout=10.0,
        )
        if getattr(chmod_res, "returncode", 1) != 0:
            raise RuntimeError(f"chmod remote script failed rc={getattr(chmod_res, 'returncode', 1)}")

        chk_res = run_cmd_fn(
            [adb_bin, "-s", adb_transport, "shell", f'su -c "sh {REMOTE_SCRIPT_PATH} --check-only"'],
            env=eff_env,
            timeout=15.0,
        )
        chk_out = getattr(chk_res, "stdout", "") or ""
        summary["phone_check_only_rc"] = int(getattr(chk_res, "returncode", 1))
        summary["phone_check_only"] = _parse_kv_output(chk_out)
        if summary["phone_check_only_rc"] != 0:
            raise RuntimeError(
                f"typec-cc-refresh.sh --check-only failed rc={summary['phone_check_only_rc']}: "
                f"{(getattr(chk_res, 'stderr', '') or chk_out).strip()}"
            )

        toggle_flags = "--soft-cc-toggle" + (" --try-power-role" if try_power_role else "")
        detached_cmd = (
            f'su -c "rm -f {REMOTE_LOG_PATH}; '
            f'nohup sh {REMOTE_SCRIPT_PATH} {toggle_flags} >{REMOTE_LOG_PATH} 2>&1 </dev/null &"'
        )
        trig_res = run_cmd_fn(
            [adb_bin, "-s", adb_transport, "shell", detached_cmd],
            env=eff_env,
            timeout=15.0,
        )
        summary["toggle_dispatch_rc"] = int(getattr(trig_res, "returncode", 1))

        # Wait post_toggle_wait_s, then poll up to adb_poll_timeout_s for wired ADB recovery.
        if post_toggle_wait_s > 0:
            sleep_fn(post_toggle_wait_s)

        poll_started = clock_fn()
        poll_deadline = poll_started + max(0.0, float(adb_poll_timeout_s))
        wired_after: list[str] = []
        poll_attempts = 0
        while True:
            poll_attempts += 1
            wired_after = _check_wired_adb(env=eff_env, run_cmd_fn=run_cmd_fn, serial_filter=serial)
            if wired_after:
                break
            remaining = poll_deadline - clock_fn()
            if remaining <= 0:
                break
            sleep_fn(min(max(0.05, adb_poll_interval_s), remaining))

        wired_recovered = len(wired_after) > 0
        summary["wired_adb_after"] = wired_after
        summary["wired_adb_recovered"] = wired_recovered
        summary["wired_adb_poll_attempts"] = poll_attempts
        summary["wired_adb_recovery_elapsed_s"] = round(max(0.0, clock_fn() - poll_started), 3)

        # Pull back /data/local/tmp/typec-cc-refresh.log via recovered wired ADB (or fallback LAN transport).
        log_target = wired_after[0] if wired_recovered else (adb_transport if adb_transport_kind == "lan_tcp" else "")
        phone_log_text = ""
        if log_target:
            log_res = run_cmd_fn(
                [adb_bin, "-s", log_target, "shell", f"cat {REMOTE_LOG_PATH}"],
                env=eff_env,
                timeout=15.0,
            )
            if getattr(log_res, "returncode", 1) == 0:
                phone_log_text = getattr(log_res, "stdout", "") or ""
                (out_dir / "typec-cc-refresh.log").write_text(phone_log_text, encoding="utf-8")
        summary["phone_toggle_log_parsed"] = _parse_kv_output(phone_log_text)
        summary["phone_toggle_log_bytes"] = len(phone_log_text.encode("utf-8"))

        # Step 4: Post-toggle IOAccessoryManager snapshot & cc_connection_delta
        after_usbc = front_usbc_snapshot_fn()
        summary["after_front_usbc"] = after_usbc
        delta_info = compute_cc_connection_delta(before_usbc, after_usbc)
        cc_delta = int(delta_info["cc_connection_delta"])
        cc_edge_triggered = bool(cc_delta >= MIN_CC_EDGE_DELTA and wired_recovered)
        summary["cc_delta_detail"] = delta_info
        summary["cc_connection_delta"] = cc_delta
        summary["cc_edge_triggered"] = cc_edge_triggered

        # Step 5: Soft-CC-only exit vs guarded ABL Fastboot probe
        if not enter_abl_if_cc_refreshed:
            summary["abl_probe_status"] = "SKIPPED_SOFT_CC_ONLY"
            if cc_edge_triggered:
                summary["uat12_hypothesis_verdict"] = "CC_EDGE_TRIGGERED_SOFT_ONLY"
                summary["status"] = "PASS"
                exit_code = 0
            elif not wired_recovered:
                summary["uat12_hypothesis_verdict"] = "INCONCLUSIVE_WIRED_ADB_NOT_RECOVERED"
                summary["status"] = "WIRED_ADB_NOT_RECOVERED"
                exit_code = 1
            else:
                summary["uat12_hypothesis_verdict"] = "NO_CC_EDGE_OBSERVED_SOFT_ONLY"
                summary["status"] = "PASS"
                exit_code = 0
            return exit_code, summary

        # --enter-abl-if-cc-refreshed path: protect against short-uptime ABL blackout!
        uptime_s = int(android_status["uptime_s"])
        if (not cc_edge_triggered) and (uptime_s < min_abl_uptime_s) and (not force_abl):
            summary["abl_probe_status"] = "SKIPPED_NO_CC_EDGE_SHORT_UPTIME"
            summary["uat12_hypothesis_verdict"] = "NO_CC_EDGE_SHORT_UPTIME_ABL_SKIPPED"
            summary["status"] = "SKIPPED_ABL_SAFE"
            exit_code = 0
            return exit_code, summary

        if not wired_recovered and not force_abl:
            summary["abl_probe_status"] = "SKIPPED_WIRED_ADB_NOT_RECOVERED"
            summary["uat12_hypothesis_verdict"] = "INCONCLUSIVE_WIRED_ADB_NOT_RECOVERED"
            summary["status"] = "WIRED_ADB_NOT_RECOVERED"
            exit_code = 1
            return exit_code, summary

        # Pre-validate stock Android return image before entering ABL when using the real verifier.
        if verify_return_image_fn is _default_verify_return_image:
            verify_return_image_fn(eff_return_image)

        # Single-shot ABL Fastboot entry (ZIZHAN_BOOT_NO_RETRY=1, zero blind retries).
        eff_env["ZIZHAN_BOOT_NO_RETRY"] = "1"
        ua_cmd = [
            sys.executable,
            str(REPO_ROOT / USB_ATTACH_REL),
            "--enter",
            "--pre-reset-dwc3",
            "--require-usb-adb",
        ]
        ua_res = run_cmd_fn(ua_cmd, env=eff_env, timeout=240.0)
        ua_rc = int(getattr(ua_res, "returncode", 1))
        ua_out = ((getattr(ua_res, "stdout", "") or "") + "\n" + (getattr(ua_res, "stderr", "") or "")).strip()
        summary["usb_attach"] = {
            "rc": ua_rc,
            "boot_no_retry": eff_env["ZIZHAN_BOOT_NO_RETRY"],
            "output": ua_out[-4096:],
        }
        if ua_rc != 0:
            summary["abl_probe_status"] = "NO_FASTBOOT"
            summary["no_fastboot"] = True
            summary["status"] = "NO_FASTBOOT"
            summary["uat12_hypothesis_verdict"] = (
                "CC_EDGE_INSUFFICIENT_NO_FASTBOOT" if cc_edge_triggered else "NO_FASTBOOT"
            )
            exit_code = 2
            return exit_code, summary

        # Fastboot enumerated: immediately verify Android return image and pure-RAM boot back to Android!
        ret_sha256 = verify_return_image_fn(eff_return_image)
        summary["return_image_sha256"] = ret_sha256

        fb_cmd = [fastboot_bin]
        if serial:
            fb_cmd += ["-s", serial]
        fb_cmd += ["boot", str(eff_return_image)]
        fb_res = run_cmd_fn(fb_cmd, env=eff_env, timeout=60.0)
        fb_rc = int(getattr(fb_res, "returncode", 1))
        fb_out = ((getattr(fb_res, "stdout", "") or "") + "\n" + (getattr(fb_res, "stderr", "") or "")).strip()
        summary["fastboot_return_boot"] = {"rc": fb_rc, "output": fb_out[-2048:]}
        if fb_rc != 0:
            summary["abl_probe_status"] = "FAIL_FASTBOOT_RETURN_BOOT"
            summary["status"] = "FAIL"
            summary["uat12_hypothesis_verdict"] = "ABL_ENUMERATED_RETURN_BOOT_FAILED"
            exit_code = 1
            return exit_code, summary

        wa_cmd = [
            sys.executable,
            str(REPO_ROOT / WAIT_ANDROID_REL),
            "--timeout",
            "120",
            "--max-uptime",
            "240",
        ]
        wa_res = run_cmd_fn(wa_cmd, env=eff_env, timeout=180.0)
        wa_rc = int(getattr(wa_res, "returncode", 1))
        wa_out = ((getattr(wa_res, "stdout", "") or "") + "\n" + (getattr(wa_res, "stderr", "") or "")).strip()
        summary["wait_android"] = {"rc": wa_rc, "output": wa_out[-2048:]}
        if wa_rc != 0:
            summary["abl_probe_status"] = "FAIL_WAIT_ANDROID"
            summary["status"] = "FAIL"
            summary["uat12_hypothesis_verdict"] = "ABL_ENUMERATED_WAIT_ANDROID_FAILED"
            exit_code = 1
            return exit_code, summary

        summary["abl_probe_status"] = "PASS_ABL_ENUMERATED_AND_RETURNED"
        summary["status"] = "PASS"
        summary["uat12_hypothesis_verdict"] = (
            "HYPOTHESIS_CONFIRMED_CC_EDGE_ENABLED_ABL"
            if cc_edge_triggered
            else "ABL_ENUMERATED_WITHOUT_CC_EDGE"
        )
        exit_code = 0
        return exit_code, summary
    except Exception as exc:
        summary["status"] = "ERROR"
        summary["error"] = repr(exc)
        summary["uat12_hypothesis_verdict"] = "ERROR"
        exit_code = 1
        return exit_code, summary
    finally:
        summary["finished_at"] = now_cst()
        summary["exit_code"] = exit_code
        _write_json_atomic(out_dir / "summary.json", summary)


def main(argv: list[str] | None = None) -> int:
    default_out = DEFAULT_SRC / "logs" / f"uat12-typec-cc-probe-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    default_return = DEFAULT_SRC.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=default_out, help="Output directory for summary.json and logs")
    ap.add_argument("--dry-run", action="store_true", help="Zero-device-touch check of required tools and sh -n syntax")
    ap.add_argument(
        "--soft-cc-only",
        action="store_true",
        help="Default mode: run Type-C CC soft-toggle + IOAccessoryManager delta check only (never enter ABL)",
    )
    ap.add_argument(
        "--enter-abl-if-cc-refreshed",
        action="store_true",
        default=False,
        help="Opt-in: enter single-shot ABL Fastboot if cc_edge_triggered (or long uptime / --force-abl) and return to Android",
    )
    ap.add_argument(
        "--force-abl",
        action="store_true",
        default=False,
        help="With --enter-abl-if-cc-refreshed, allow single-shot ABL entry even without cc_edge_triggered",
    )
    ap.add_argument(
        "--try-power-role",
        action="store_true",
        default=False,
        help="Forward --try-power-role to typec-cc-refresh.sh --soft-cc-toggle",
    )
    ap.add_argument(
        "--return-image",
        type=Path,
        default=default_return,
        help="Stock Android boot_b.stock.img verified via verify_android_return_image before pure-RAM fastboot boot",
    )
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--min-abl-uptime-s", type=int, default=MIN_ABL_UPTIME_S)
    ap.add_argument("--post-toggle-wait-s", type=float, default=DEFAULT_POST_TOGGLE_WAIT_S)
    ap.add_argument("--adb-poll-timeout-s", type=float, default=DEFAULT_ADB_POLL_TIMEOUT_S)
    ap.add_argument("--serial", default=None, help="Optional wired ADB/fastboot serial filter")
    args = ap.parse_args(argv)

    if args.soft_cc_only and args.enter_abl_if_cc_refreshed:
        ap.error("--soft-cc-only and --enter-abl-if-cc-refreshed are mutually exclusive")

    rc, summary = run_probe(
        out_dir=args.out,
        dry_run=args.dry_run,
        enter_abl_if_cc_refreshed=bool(args.enter_abl_if_cc_refreshed),
        force_abl=bool(args.force_abl),
        try_power_role=bool(args.try_power_role),
        return_image=args.return_image,
        max_batt_temp_c=args.max_batt_temp_c,
        min_abl_uptime_s=args.min_abl_uptime_s,
        post_toggle_wait_s=args.post_toggle_wait_s,
        adb_poll_timeout_s=args.adb_poll_timeout_s,
        serial=args.serial,
    )
    if not args.dry_run:
        print(
            f"UAT12_TYPEC_PROBE: status={summary.get('status')} "
            f"delta={summary.get('cc_connection_delta')} "
            f"cc_edge={summary.get('cc_edge_triggered')} "
            f"abl={summary.get('abl_probe_status')} "
            f"verdict={summary.get('uat12_hypothesis_verdict')}"
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
