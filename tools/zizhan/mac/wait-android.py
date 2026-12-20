#!/usr/bin/env python3
"""Bounded read-only zizhan Android completion witness after a device cycle."""
import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import time

# UAT-14: boot_b carries a 10 s dual-boot countdown menu before booting stock Android.
# Default CLI grace adds +15 s (10 s menu + 5 s margin) on top of --timeout.
DEFAULT_BOOT_MENU_GRACE_S = 15.0
MAX_BOOT_MENU_GRACE_S = 60.0


def _parse_proc_uptime(raw):
    if not raw:
        return None
    tok = raw.strip().split()
    if not tok:
        return None
    try:
        val = float(tok[0])
    except ValueError:
        return None
    return val if math.isfinite(val) and val >= 0.0 else None


def resolve_default_menu_grace_s(env=None):
    source = os.environ if env is None else env
    raw = source.get("ZIZHAN_BOOT_MENU_GRACE_S")
    if raw is None or not str(raw).strip():
        return DEFAULT_BOOT_MENU_GRACE_S
    try:
        val = float(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"invalid ZIZHAN_BOOT_MENU_GRACE_S={raw!r}: {exc}") from None
    if not math.isfinite(val) or not 0.0 <= val <= MAX_BOOT_MENU_GRACE_S:
        raise ValueError(f"ZIZHAN_BOOT_MENU_GRACE_S must be finite and within [0, {int(MAX_BOOT_MENU_GRACE_S)}]")
    return val


def wait_android(adb="adb", timeout=120, interval=3, *, max_uptime=None, menu_grace=0.0,
                 run=subprocess.run, clock=time.monotonic, sleep=time.sleep, report=lambda _: None):
    if not math.isfinite(timeout) or not 0 < timeout <= 300:
        raise ValueError("timeout must be finite and within (0, 300]")
    if not math.isfinite(menu_grace) or not 0 <= menu_grace <= MAX_BOOT_MENU_GRACE_S:
        raise ValueError(f"menu_grace must be finite and within [0, {int(MAX_BOOT_MENU_GRACE_S)}]")
    if not math.isfinite(interval) or not 0 < interval <= timeout:
        raise ValueError("interval must be finite, positive and <= timeout")
    if max_uptime is not None and (not math.isfinite(max_uptime) or max_uptime <= 0):
        raise ValueError("max_uptime must be finite and positive")
    effective_timeout = timeout + menu_grace
    started = clock()
    deadline = started + effective_timeout
    result = dict(status="RUNNING", timeout_seconds=timeout, menu_grace_seconds=menu_grace,
                  effective_timeout_seconds=effective_timeout, attempts=0,
                  started_at=datetime.now(timezone.utc).isoformat(), observations=[])

    def command(*args):
        remaining = deadline - clock()
        if remaining <= 0:
            return None
        try:
            p = run([adb, *args], capture_output=True, text=True,
                    timeout=min(6, remaining))
            if p.returncode == 0 and clock() < deadline:
                return p.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None

    while clock() < deadline:
        result["attempts"] += 1
        observation = dict(state=command("get-state"))
        if observation["state"] == "device":
            product = command("shell", "getprop", "ro.product.device")
            observation["product"] = product
            if product and product != "zizhan":
                result.update(status="FAIL", reason="unexpected-product")
            elif product == "zizhan":
                complete = command("shell", "getprop", "sys.boot_completed")
                observation["boot_completed"] = complete
                if complete == "1":
                    if max_uptime is not None:
                        up_s = _parse_proc_uptime(command("shell", "cat", "/proc/uptime"))
                        observation["uptime_s"] = up_s
                        if up_s is not None and up_s < max_uptime:
                            result["status"] = "PASS"
                    else:
                        result["status"] = "PASS"
        result["observations"].append(observation)
        result["elapsed_seconds"] = round(clock() - started, 3)
        report(result)
        if result["status"] != "RUNNING":
            break
        remaining = deadline - clock()
        if remaining > 0:
            sleep(min(interval, remaining))
    if result["status"] == "RUNNING":
        result.update(status="FAIL", reason="android-completion-timeout")
    result["elapsed_seconds"] = round(clock() - started, 3)
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    report(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--interval", type=float, default=3)
    parser.add_argument("--menu-grace-s", "--menu-grace", dest="menu_grace_s", type=float, default=None,
                        help="UAT-14: extra seconds for boot_b 10 s dual-boot countdown menu "
                             "(default: ZIZHAN_BOOT_MENU_GRACE_S or 15)")
    parser.add_argument("--max-uptime", type=float, default=None,
                        help="DU-526: require /proc/uptime < N seconds to avoid matching a pre-reboot session")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error("existing return witness retained; choose a new output")

    def report(result):
        if args.output:
            temporary = args.output.with_suffix(args.output.suffix + ".tmp")
            temporary.write_text(json.dumps(result, indent=2) + "\n")
            temporary.replace(args.output)

    try:
        menu_grace = resolve_default_menu_grace_s() if args.menu_grace_s is None else args.menu_grace_s
        result = wait_android(args.adb, args.timeout, args.interval,
                              max_uptime=args.max_uptime, menu_grace=menu_grace, report=report)
    except ValueError as error:
        parser.error(str(error))
    print("WAIT_ANDROID: {} attempts={} elapsed={} reason={}".format(
        result["status"], result["attempts"], result["elapsed_seconds"],
        result.get("reason", "boot_completed=1 product=zizhan")))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
