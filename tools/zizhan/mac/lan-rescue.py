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


HOST_PROTECTED_ANCHORS: tuple[tuple[str, str], ...] = (
    ("UniXNU-zizhan", "dir"),
    ("uefi-zizhan", "dir"),
    ("out/video-8", "dir"),
    ("work/m3-standalone-1129", "dir"),
    ("work/m3-hardened-build-1201", "dir"),
    ("backup", "dir"),
    ("work/CURRENT_HANDOFF.md", "file"),
    ("work/userland-22H374/prepared", "dir"),
)


def audit_rollback(
    src_root: Path,
    *,
    check_device: bool = False,
    port: int = DEFAULT_PORT,
    token: str = "",
    explicit_host: str = "",
) -> dict:
    """Verify host sealed/rollback anchors and optional Android dual-root + LAN rescue health."""
    host_checks: list[dict] = []
    ok = True
    for rel, kind in HOST_PROTECTED_ANCHORS:
        p = src_root / rel
        if kind == "dir":
            present = p.is_dir() and any(p.iterdir())
        else:
            present = p.is_file() and p.stat().st_size > 0
        host_checks.append({"path": rel, "kind": kind, "ok": present})
        if not present:
            ok = False

    report: dict = {"ok": ok, "host_anchors": host_checks}
    if not check_device:
        return report

    device_report: dict = {"adb_ok": False, "lan_rescue_ok": False, "roots": {}, "scripts": {}}
    try:
        out = subprocess.check_output(
            [
                "adb",
                "shell",
                "su -c 'stat -c \"%n %s\" /data/hackios/root.img /data/hackios/root-64g.img "
                "/data/adb/service.d/99-zizhan-lan-rescue.sh /data/adb/zizhan-lan-rescue-handler.sh 2>/dev/null || true'",
            ],
            text=True,
            timeout=10,
        )
        device_report["adb_ok"] = True
        sizes: dict[str, int] = {}
        for line in out.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[1].isdigit():
                sizes[parts[0]] = int(parts[1])
        root_19 = sizes.get("/data/hackios/root.img", 0)
        root_64 = sizes.get("/data/hackios/root-64g.img", 0)
        device_report["roots"] = {
            "root.img": {"bytes": root_19, "ok": root_19 >= 18 * 1024**3},
            "root-64g.img": {"bytes": root_64, "ok": root_64 >= 59 * 1024**3},
        }
        s1 = sizes.get("/data/adb/service.d/99-zizhan-lan-rescue.sh", 0)
        s2 = sizes.get("/data/adb/zizhan-lan-rescue-handler.sh", 0)
        device_report["scripts"] = {
            "99-zizhan-lan-rescue.sh": {"bytes": s1, "ok": s1 > 0},
            "zizhan-lan-rescue-handler.sh": {"bytes": s2, "ok": s2 > 0},
        }
        if not (
            device_report["roots"]["root.img"]["ok"]
            and device_report["roots"]["root-64g.img"]["ok"]
            and device_report["scripts"]["99-zizhan-lan-rescue.sh"]["ok"]
            and device_report["scripts"]["zizhan-lan-rescue-handler.sh"]["ok"]
        ):
            ok = False
    except (OSError, subprocess.SubprocessError) as exc:
        device_report["adb_error"] = str(exc)
        ok = False

    if token:
        found = discover_host(port, token, explicit_host)
        if found is not None:
            device_report["lan_rescue_ok"] = True
            device_report["lan_status"] = found[1]
        else:
            ok = False

    report["device"] = device_report
    report["ok"] = ok
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "action",
        choices=("status", "usb-reset", "adb-tcp", "reboot", "reboot-bootloader", "recover-usb", "audit-rollback"),
    )
    ap.add_argument("--host", default="", help="Explicit phone LAN IP (default: auto-discover via ARP)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--token-file", type=Path, default=default_token_file())
    ap.add_argument("--check-device", action="store_true", help="Also verify Android dual roots + LAN rescue daemon")
    args = ap.parse_args()

    if args.action == "audit-rollback":
        src_root = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan"))
        tok = load_token(args.token_file) if args.check_device else ""
        rep = audit_rollback(
            src_root,
            check_device=args.check_device,
            port=args.port,
            token=tok,
            explicit_host=args.host,
        )
        print(json.dumps(rep, ensure_ascii=False))
        return 0 if rep["ok"] else 1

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
