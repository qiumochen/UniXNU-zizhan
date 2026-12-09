#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host client for the Android-side zizhan LAN rescue daemon (:8090 HTTP + :5555 ADB).

Allows unattended runs to inspect Android status, soft-reset the dwc3 USB gadget without
rebooting, or reboot Android / enter fastboot over LAN when Mac Studio's USB hub drops
enumeration. Reads the Bearer token from $ZIZHAN_SRC/work/.zizhan-dbg-token and discovers
the phone's LAN IP dynamically via the local ARP table (no hardcoded LAN IPs or tokens).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request


DEFAULT_PORT = 8090


def default_token_file() -> Path:
    src = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan"))
    return src / "work" / ".zizhan-dbg-token"


def load_token(token_file: Path) -> str:
    if not token_file.is_file():
        return ""
    return token_file.read_text(encoding="utf-8", errors="ignore").strip()


def cache_ip_file() -> Path:
    src = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan"))
    return src / "work" / ".zizhan-lan-rescue-ip"


def arp_lan_candidates() -> list[str]:
    ips: list[str] = []
    seen: set[str] = set()
    cf = cache_ip_file()
    if cf.is_file():
        cached = cf.read_text(encoding="utf-8", errors="ignore").strip()
        if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", cached):
            seen.add(cached)
            ips.append(cached)
    out = ""
    for arp_bin in ("/usr/sbin/arp", "arp"):
        try:
            out = subprocess.check_output([arp_bin, "-an"], text=True, timeout=5)
            break
        except (OSError, subprocess.SubprocessError):
            continue
    for line in out.splitlines():
        if "(incomplete)" in line:
            continue
        m = re.search(r"\((\d+\.\d+\.\d+\.\d+)\)", line)
        if not m:
            continue
        ip = m.group(1)
        if ip.endswith(".255") or ip.endswith(".0") or ip.startswith(("224.", "239.", "169.254.")):
            continue
        if ip not in seen:
            seen.add(ip)
            ips.append(ip)
    return ips


def http_call(host: str, port: int, token: str, method: str, path: str, timeout: float = 2.5) -> tuple[int, dict]:
    url = f"http://{host}:{port}{path}"
    headers = {"Connection": "close"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(raw) if raw.strip().startswith("{") else {"raw": raw}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), json.loads(raw) if raw.strip().startswith("{") else {"raw": raw}
    except (OSError, ValueError) as exc:
        return 0, {"ok": False, "error": str(exc)}


def discover_host(port: int, token: str, explicit_host: str = "") -> tuple[str, dict] | None:
    if explicit_host:
        code, body = http_call(explicit_host, port, token, "GET", "/status", timeout=2.5)
        if code == 200 and body.get("ok") and body.get("device") == "zizhan":
            return explicit_host, body
        return None
    candidates = arp_lan_candidates()
    if not candidates:
        return None

    def probe(ip: str) -> tuple[str, dict] | None:
        code, body = http_call(ip, port, token, "GET", "/status", timeout=1.5)
        if code == 200 and body.get("ok") and body.get("device") == "zizhan":
            return ip, body
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for res in pool.map(probe, candidates):
            if res is not None:
                try:
                    cf = cache_ip_file()
                    cf.parent.mkdir(parents=True, exist_ok=True)
                    cf.write_text(res[0] + "\n", encoding="utf-8")
                except OSError:
                    pass
                return res
    return None


def usb_device_visible() -> bool:
    for cmd in (["adb", "devices"], ["fastboot", "devices"]):
        try:
            out = subprocess.check_output(cmd, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] in ("device", "fastboot") and ":" not in parts[0]:
                return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "action",
        choices=("status", "usb-reset", "adb-tcp", "reboot", "reboot-bootloader", "recover-usb"),
    )
    ap.add_argument("--host", default="", help="Explicit phone LAN IP (default: auto-discover via ARP)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--token-file", type=Path, default=default_token_file())
    args = ap.parse_args()

    token = load_token(args.token_file)
    if not token:
        print(f"ERROR: missing rescue token at {args.token_file}", file=sys.stderr)
        return 2

    found = discover_host(args.port, token, args.host)
    if not found:
        print("LAN_RESCUE: phone Android rescue daemon not reachable on LAN", file=sys.stderr)
        return 1
    host, status = found

    if args.action == "status":
        print(json.dumps({"host": host, "status": status}, ensure_ascii=False))
        return 0

    if args.action in ("usb-reset", "adb-tcp", "reboot", "reboot-bootloader"):
        code, body = http_call(host, args.port, token, "POST", f"/{args.action}", timeout=5.0)
        print(json.dumps({"host": host, "http": code, "response": body}, ensure_ascii=False))
        return 0 if code == 200 and body.get("ok") else 1

    # recover-usb: 1) soft-reset Android dwc3 USB gadget; 2) if still absent, reboot Android cleanly
    if usb_device_visible():
        print(json.dumps({"ok": True, "step": "already_visible"}))
        return 0
    code, body = http_call(host, args.port, token, "POST", "/usb-reset", timeout=5.0)
    print(f"LAN_RESCUE: /usb-reset http={code} resp={body}", flush=True)
    for _ in range(12):
        time.sleep(1.0)
        if usb_device_visible():
            print("LAN_RESCUE: USB recovered via soft dwc3 gadget reset", flush=True)
            return 0
    code, body = http_call(host, args.port, token, "POST", "/reboot", timeout=5.0)
    print(f"LAN_RESCUE: /reboot http={code} resp={body}; waiting up to 75s for USB", flush=True)
    for _ in range(75):
        time.sleep(1.0)
        if usb_device_visible():
            print("LAN_RESCUE: USB recovered via LAN Android reboot", flush=True)
            return 0
    print("LAN_RESCUE: USB still absent after soft reset + reboot", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
