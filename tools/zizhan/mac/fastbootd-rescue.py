#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-13: Read-only fastbootd slot diagnostic & strictly gated active-slot rescue tool.

Hardware background (2026-12-20 NO_FASTBOOT root-cause record):
  When stock ABL Fastboot fails to pull up USB 2.0 D+ after short-residence warm reboots,
  Linux userspace `fastbootd` (entered via Android `adb reboot fastboot` or stock Recovery ->
  Mi Assistant -> `adb reboot fastboot`) executes a full `dwc3-msm` reset and enumerates in <1 s
  with zero 41-minute cooldown.

Hard safety invariants:
  1. Default mode (`inspect`) is 100% read-only: NEVER sends reboot or slot-mutation commands.
  2. Permanently forbids ALL partition write/destructive fastboot commands (`flash`, `flashall`,
     `update`, `erase`, `format`, `oem`, `flashing`, etc.) in code.
  3. `--enter-from-adb` requires explicit `--confirm-enter-fastbootd`.
  4. `--repair-active-slot {a,b}` requires ALL THREE gates simultaneously:
       - live `fastboot getvar is-userspace` == `yes` (Linux userspace fastbootd only)
       - environment variable `ZIZHAN_USER_PRESENT=yes`
       - explicit CLI flag `--authorize-slot-repair`
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

INSPECT_GETVARS: tuple[str, ...] = (
    "is-userspace",
    "current-slot",
    "slot-successful:a",
    "slot-successful:b",
    "slot-unbootable:a",
    "slot-unbootable:b",
    "slot-retry-count:a",
    "slot-retry-count:b",
    "product",
)

ALLOWED_FASTBOOT_VERBS: frozenset[str] = frozenset({"devices", "getvar", "set_active"})
FORBIDDEN_FASTBOOT_VERBS: frozenset[str] = frozenset({
    "flash",
    "flashall",
    "update",
    "erase",
    "format",
    "oem",
    "flashing",
    "boot",
    "wipe-super",
    "create-logical-partition",
    "delete-logical-partition",
    "resize-logical-partition",
    "snapshot-update",
})
ALLOWED_SLOTS: frozenset[str] = frozenset({"a", "b"})
ALLOWED_ADB_STATES: frozenset[str] = frozenset({"device", "recovery", "sideload"})
EXPECTED_PRODUCT = "zizhan"


def _extract_fastboot_verb(args: Sequence[str]) -> str:
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in ("-s", "--serial"):
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok.lower()
    return ""


def validate_fastboot_command(args: Sequence[str]) -> str:
    """Permanently block flash/erase/format and any non-allowlisted fastboot verb."""
    if not args:
        raise ValueError("empty fastboot command")
    verb = _extract_fastboot_verb(args)
    if not verb:
        raise ValueError(f"cannot determine fastboot subcommand from {list(args)!r}")
    if verb in FORBIDDEN_FASTBOOT_VERBS:
        raise PermissionError(
            f"FORBIDDEN_FASTBOOT_WRITE_ACTION: fastboot {verb!r} is permanently disabled by safety policy"
        )
    if verb not in ALLOWED_FASTBOOT_VERBS:
        raise PermissionError(
            f"FORBIDDEN_FASTBOOT_WRITE_ACTION: fastboot verb {verb!r} is not in allowlist "
            f"{sorted(ALLOWED_FASTBOOT_VERBS)}"
        )
    # Also scan every token after flags so no chained/hidden flash/erase/format slips through.
    for tok in args:
        if tok.lower() in ("flash", "erase", "format", "flashall", "update"):
            raise PermissionError(
                f"FORBIDDEN_FASTBOOT_WRITE_ACTION: forbidden token {tok!r} in fastboot arguments"
            )
    return verb


def run_fastboot(
    args: Sequence[str],
    *,
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    timeout_s: float = 15.0,
) -> subprocess.CompletedProcess[str]:
    """Single audited entrypoint for invoking fastboot (hard-blocks flash/erase/format)."""
    validate_fastboot_command(args)
    cmd = [fastboot_bin]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )


def parse_fastboot_getvar(var_name: str, combined_output: str) -> str | None:
    """Parse `fastboot getvar <var>` output (fastboot writes results to stderr or stdout)."""
    prefix_re = re.compile(
        r"^(?:\(bootloader\)\s*)?" + re.escape(var_name) + r"\s*:\s*(.*)$",
        re.IGNORECASE,
    )
    for raw_line in combined_output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = prefix_re.match(line)
        if m:
            return m.group(1).strip()
    return None


def query_fastboot_getvar(
    var_name: str,
    *,
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    res = run_fastboot(["getvar", var_name], fastboot_bin=fastboot_bin, serial=serial, timeout_s=timeout_s)
    combined = "\n".join(part for part in (res.stdout, res.stderr) if part)
    val = parse_fastboot_getvar(var_name, combined)
    return {
        "ok": res.returncode == 0 and val is not None,
        "rc": res.returncode,
        "value": val,
        "raw": combined.strip(),
    }


def analyze_slot_diagnostics(vars_map: Mapping[str, str | None]) -> dict[str, Any]:
    """Analyze fastboot getvar values and produce structured slot diagnostics + recovery advice."""
    raw_userspace = (vars_map.get("is-userspace") or "").strip().lower()
    if raw_userspace == "yes":
        fb_mode = "fastbootd_userspace"
        is_userspace = True
    elif raw_userspace == "no":
        fb_mode = "abl_bootloader"
        is_userspace = False
    else:
        fb_mode = "unknown"
        is_userspace = False

    cur_slot = (vars_map.get("current-slot") or "").strip().lower() or None
    product = (vars_map.get("product") or "").strip() or None

    slots: dict[str, dict[str, Any]] = {}
    anomalies: list[str] = []
    recommendations: list[str] = []

    if not is_userspace:
        anomalies.append("not_in_userspace_fastbootd")
        recommendations.append(
            "当前未处于 Linux 用户态 fastbootd（is-userspace != yes）。"
            "若 ABL Fastboot 握手异常，请在 Android 或原厂 Recovery（连接小米助手）下执行 "
            "`fastbootd-rescue.py --enter-from-adb --confirm-enter-fastbootd` 进入 0 秒冷静窗 fastbootd。"
        )

    if product is not None and product.lower() != EXPECTED_PRODUCT:
        anomalies.append(f"unexpected_product:{product}")
        recommendations.append(
            f"检测到设备 product={product!r}（预期 {EXPECTED_PRODUCT!r}），请核对连接的物理设备后再执行任何槽位操作。"
        )

    for slot in ("a", "b"):
        succ = (vars_map.get(f"slot-successful:{slot}") or "").strip().lower() or None
        unboot = (vars_map.get(f"slot-unbootable:{slot}") or "").strip().lower() or None
        retry_raw = (vars_map.get(f"slot-retry-count:{slot}") or "").strip()
        retry_int = int(retry_raw) if retry_raw.isdigit() else None
        slots[slot] = {
            "active": cur_slot == slot,
            "successful": succ,
            "unbootable": unboot,
            "retry_count": retry_int,
        }
        if unboot == "yes":
            anomalies.append(f"slot_unbootable:{slot}")
            if cur_slot == slot:
                anomalies.append(f"current_slot_unbootable:{slot}")
        if retry_int == 0 and succ != "yes":
            anomalies.append(f"slot_retry_exhausted:{slot}")

    if any(a.startswith("slot_unbootable:") or a.startswith("slot_retry_exhausted:") for a in anomalies):
        target_slot = "b" if (cur_slot == "b" or slots["b"]["unbootable"] == "yes") else "a"
        recommendations.append(
            f"检测到槽位异常（{', '.join(a for a in anomalies if 'slot_' in a)}）。"
            f"确认进入 fastbootd 且用户在场后，可执行："
            f"`ZIZHAN_USER_PRESENT=yes python3 tools/zizhan/mac/fastbootd-rescue.py "
            f"--repair-active-slot {target_slot} --authorize-slot-repair` 仅重设活动槽位（零刷写）。"
        )

    if not anomalies:
        recommendations.append("fastbootd 用户态与 A/B 槽位状态均健康，无需修复。")

    return {
        "fastboot_mode": fb_mode,
        "is_userspace": is_userspace,
        "current_slot": cur_slot,
        "product": product,
        "slots": slots,
        "anomalies": anomalies,
        "healthy": len(anomalies) == 0,
        "recommendations": recommendations,
    }


def inspect_fastboot(
    *,
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """100% read-only inspection of fastboot/fastbootd slot health."""
    dev_res = run_fastboot(["devices"], fastboot_bin=fastboot_bin, serial=None, timeout_s=timeout_s)
    devices: list[str] = []
    for line in dev_res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] in ("fastboot", "fastbootd"):
            devices.append(parts[0])

    vars_map: dict[str, str | None] = {}
    errors: dict[str, str] = {}
    for var in INSPECT_GETVARS:
        q = query_fastboot_getvar(var, fastboot_bin=fastboot_bin, serial=serial, timeout_s=timeout_s)
        vars_map[var] = q["value"]
        if not q["ok"]:
            errors[var] = q["raw"] or f"rc={q['rc']}"

    diag = analyze_slot_diagnostics(vars_map)
    return {
        "schema": "zizhan-fastbootd-rescue-v1",
        "ok": diag["is_userspace"] or any(v is not None for v in vars_map.values()),
        "mode": "inspect",
        "readonly": True,
        "serial": serial,
        "visible_fastboot_devices": devices,
        "vars": vars_map,
        "getvar_errors": errors,
        **diag,
    }


def _list_adb_devices(adb_bin: str = "adb", timeout_s: float = 10.0) -> list[tuple[str, str]]:
    res = subprocess.run(
        [adb_bin, "devices"],
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"adb devices failed (rc={res.returncode}): {(res.stderr or res.stdout).strip()}")
    found: list[tuple[str, str]] = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            found.append((parts[0], parts[1]))
    return found


def enter_fastbootd_from_adb(
    *,
    confirm_enter: bool = False,
    adb_bin: str = "adb",
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    wait_timeout_s: float = 45.0,
    poll_interval_s: float = 1.0,
) -> dict[str, Any]:
    """Explicitly gated `adb reboot fastboot` followed by wait for `is-userspace == yes`."""
    if not confirm_enter:
        raise PermissionError(
            "ENTER_FASTBOOTD_REQUIRES_CONFIRMATION: --enter-from-adb requires explicit --confirm-enter-fastbootd"
        )
    devices = _list_adb_devices(adb_bin=adb_bin)
    eligible = [(s, st) for s, st in devices if st in ALLOWED_ADB_STATES]
    if serial:
        eligible = [(s, st) for s, st in eligible if s == serial]
    if not eligible:
        raise RuntimeError(
            f"no eligible ADB device found in {sorted(ALLOWED_ADB_STATES)} (serial={serial!r}, seen={devices!r})"
        )

    target_serial = serial or eligible[0][0]
    adb_cmd = [adb_bin, "-s", target_serial, "reboot", "fastboot"]
    res = subprocess.run(adb_cmd, capture_output=True, text=True, timeout=20.0, check=False)
    if res.returncode != 0:
        raise RuntimeError(
            f"adb reboot fastboot failed (rc={res.returncode}): {(res.stderr or res.stdout).strip()}"
        )

    deadline = time.monotonic() + max(0.05, float(wait_timeout_s))
    last_val: str | None = None
    attempts = 0
    while True:
        attempts += 1
        q = query_fastboot_getvar("is-userspace", fastboot_bin=fastboot_bin, serial=serial, timeout_s=5.0)
        last_val = q["value"]
        if q["ok"] and (q["value"] or "").strip().lower() == "yes":
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"timed out waiting for fastbootd (is-userspace == yes) after {attempts} attempts; "
                f"last value={last_val!r}"
            )
        time.sleep(max(0.01, float(poll_interval_s)))

    post = inspect_fastboot(fastboot_bin=fastboot_bin, serial=serial)
    return {
        "schema": "zizhan-fastbootd-rescue-v1",
        "ok": True,
        "mode": "enter_from_adb",
        "readonly": False,
        "adb_serial": target_serial,
        "poll_attempts": attempts,
        "inspect": post,
    }


def repair_active_slot(
    slot: str,
    *,
    authorize_slot_repair: bool = False,
    fastboot_bin: str = "fastboot",
    serial: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Strictly gated `fastboot set_active <slot>` (userspace fastbootd + user present + explicit flag)."""
    norm_slot = (slot or "").strip().lower()
    if norm_slot not in ALLOWED_SLOTS:
        raise ValueError(f"invalid slot {slot!r}; expected 'a' or 'b'")

    environ = env if env is not None else os.environ
    if environ.get("ZIZHAN_USER_PRESENT") != "yes":
        raise PermissionError(
            "REPAIR_SLOT_REQUIRES_USER_PRESENT: set ZIZHAN_USER_PRESENT=yes when user is physically present"
        )
    if not authorize_slot_repair:
        raise PermissionError(
            "REPAIR_SLOT_REQUIRES_AUTHORIZATION: --repair-active-slot requires explicit --authorize-slot-repair"
        )

    before = inspect_fastboot(fastboot_bin=fastboot_bin, serial=serial)
    if not before["is_userspace"]:
        raise ValueError(
            f"REPAIR_SLOT_REQUIRES_USERSPACE_FASTBOOTD: refusing set_active outside Linux fastbootd "
            f"(is-userspace={before['vars'].get('is-userspace')!r}, mode={before['fastboot_mode']!r})"
        )
    if before["product"] is not None and before["product"].lower() != EXPECTED_PRODUCT:
        raise ValueError(
            f"REPAIR_SLOT_UNEXPECTED_PRODUCT: refusing set_active on product={before['product']!r} "
            f"(expected {EXPECTED_PRODUCT!r})"
        )

    res = run_fastboot(["set_active", norm_slot], fastboot_bin=fastboot_bin, serial=serial, timeout_s=15.0)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"fastboot set_active {norm_slot} failed (rc={res.returncode}): {detail}")

    after = inspect_fastboot(fastboot_bin=fastboot_bin, serial=serial)
    if after["current_slot"] != norm_slot:
        raise RuntimeError(
            f"fastboot set_active {norm_slot} verification failed: current-slot={after['current_slot']!r}"
        )

    return {
        "schema": "zizhan-fastbootd-rescue-v1",
        "ok": True,
        "mode": "repair_active_slot",
        "readonly": False,
        "target_slot": norm_slot,
        "before": before,
        "after": after,
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-s", "--serial", default=None, help="Target device serial")
    ap.add_argument("--fastboot-bin", default="fastboot")
    ap.add_argument("--adb-bin", default="adb")
    ap.add_argument("--inspect", action="store_true", help="Default 100% read-only diagnostic mode")
    ap.add_argument("--enter-from-adb", action="store_true", help="Reboot Android/Recovery into userspace fastbootd")
    ap.add_argument(
        "--confirm-enter-fastbootd",
        action="store_true",
        help="Required explicit confirmation for --enter-from-adb",
    )
    ap.add_argument("--wait-timeout", type=float, default=45.0)
    ap.add_argument("--poll-interval", type=float, default=1.0)
    ap.add_argument(
        "--repair-active-slot",
        choices=("a", "b"),
        default=None,
        help="Set active A/B slot inside userspace fastbootd (requires ZIZHAN_USER_PRESENT=yes + --authorize-slot-repair)",
    )
    ap.add_argument(
        "--authorize-slot-repair",
        action="store_true",
        help="Required explicit authorization for --repair-active-slot",
    )

    args = ap.parse_args(argv)
    try:
        if args.enter_from_adb and args.repair_active_slot is not None:
            raise ValueError("cannot combine --enter-from-adb and --repair-active-slot in a single command")

        if args.enter_from_adb:
            out = enter_fastbootd_from_adb(
                confirm_enter=args.confirm_enter_fastbootd,
                adb_bin=args.adb_bin,
                fastboot_bin=args.fastboot_bin,
                serial=args.serial,
                wait_timeout_s=args.wait_timeout,
                poll_interval_s=args.poll_interval,
            )
        elif args.repair_active_slot is not None:
            out = repair_active_slot(
                args.repair_active_slot,
                authorize_slot_repair=args.authorize_slot_repair,
                fastboot_bin=args.fastboot_bin,
                serial=args.serial,
            )
        else:
            out = inspect_fastboot(
                fastboot_bin=args.fastboot_bin,
                serial=args.serial,
            )

        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    except (ValueError, PermissionError, TimeoutError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
