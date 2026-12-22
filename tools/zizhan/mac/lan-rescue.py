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
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import plistlib
import re
import select
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any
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


def _decode_json_body(raw: str) -> dict:
    if raw.strip().startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    return {"raw": raw}


def _record_clean_reboot_marker() -> None:
    try:
        src_root = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan"))
        m = src_root / "work" / ".zizhan-last-android-reboot"
        m.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".zizhan-last-android-reboot-", dir=m.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(f"{int(time.time())}\n")
                fh.flush()
            os.replace(tmp, m)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except OSError:
        pass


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
            return int(resp.status), _decode_json_body(raw)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except (OSError, http.client.HTTPException) as read_exc:
            return int(exc.code), {"ok": False, "error": str(read_exc)}
        finally:
            try:
                exc.close()
            except OSError:
                pass
        return int(exc.code), _decode_json_body(raw)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return 0, {"ok": False, "error": str(exc)}


def local_rfc1918_prefixes() -> list[str]:
    """Return local physical-interface /24 RFC1918 prefixes (skipping TUN/loopback/link-local)."""
    prefixes: list[str] = []
    seen: set[str] = set()
    override = os.environ.get("ZIZHAN_LAN_SUBNET_PREFIXES", "").strip()
    if override:
        for tok in override.split(","):
            tok = tok.strip().rstrip(".")
            if re.fullmatch(r"\d+\.\d+\.\d+", tok) and tok not in seen:
                seen.add(tok)
                prefixes.append(tok)
        return prefixes
    out = ""
    for cmd in (["/sbin/ifconfig"], ["ifconfig"], ["ip", "-4", "addr"]):
        try:
            out = subprocess.check_output(cmd, text=True, timeout=4, stderr=subprocess.DEVNULL)
            break
        except (OSError, subprocess.SubprocessError):
            continue
    cur_iface = ""
    for line in out.splitlines():
        if line and not line[0].isspace():
            cur_iface = line.split(":", 1)[0].strip()
        if cur_iface.startswith(("lo", "utun", "awdl", "llw", "bridge", "anpi", "gif", "stf", "docker")):
            continue
        m = re.search(r"\binet\s+(\d+\.\d+\.\d+)\.(\d+)\b", line)
        if not m:
            continue
        pref = m.group(1)
        first = int(pref.split(".")[0])
        second = int(pref.split(".")[1])
        is_rfc1918 = (
            first == 10
            or (first == 172 and 16 <= second <= 31)
            or (first == 192 and second == 168)
        )
        if is_rfc1918 and pref not in seen:
            seen.add(pref)
            prefixes.append(pref)
    return prefixes


def tcp_port_open_batch(ips: list[str], port: int, timeout: float = 0.45) -> list[str]:
    """Lightweight non-blocking TCP pre-filter on :port to keep subnet fallback <1s."""
    open_ips: list[str] = []
    batch_size = 64
    for start in range(0, len(ips), batch_size):
        chunk = ips[start : start + batch_size]
        socks: dict[socket.socket, str] = {}
        try:
            for ip in chunk:
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.setblocking(False)
                    err = s.connect_ex((ip, port))
                    if err == 0:
                        open_ips.append(ip)
                        s.close()
                    elif err in (36, 115, 10035):  # EINPROGRESS / WSAEWOULDBLOCK
                        socks[s] = ip
                    else:
                        s.close()
                except OSError:
                    continue
            deadline = time.monotonic() + timeout
            while socks and time.monotonic() < deadline:
                rem = max(0.01, deadline - time.monotonic())
                _, writable, _ = select.select([], list(socks.keys()), [], rem)
                if not writable:
                    break
                for s in writable:
                    ip = socks.pop(s)
                    try:
                        so_err = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                        if so_err == 0:
                            open_ips.append(ip)
                    except OSError:
                        pass
                    finally:
                        try:
                            s.close()
                        except OSError:
                            pass
        finally:
            for s in list(socks.keys()):
                try:
                    s.close()
                except OSError:
                    pass
    return open_ips


def discover_host(port: int, token: str, explicit_host: str = "") -> tuple[str, dict] | None:
    if explicit_host:
        code, body = http_call(explicit_host, port, token, "GET", "/status", timeout=2.5)
        if code == 200 and body.get("ok") and body.get("device") == "zizhan":
            return explicit_host, body
        return None

    def probe(ip: str) -> tuple[str, dict] | None:
        code, body = http_call(ip, port, token, "GET", "/status", timeout=1.5)
        if code == 200 and body.get("ok") and body.get("device") == "zizhan":
            return ip, body
        return None

    def save_and_return(res: tuple[str, dict]) -> tuple[str, dict]:
        try:
            cf = cache_ip_file()
            cf.parent.mkdir(parents=True, exist_ok=True)
            cf.write_text(res[0] + "\n", encoding="utf-8")
        except OSError:
            pass
        return res

    candidates = arp_lan_candidates()
    if candidates:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for res in pool.map(probe, candidates):
                if res is not None:
                    return save_and_return(res)

    # Fallback: lightweight local-subnet :port pre-filter + HTTP verify when ARP table is cold.
    if os.environ.get("ZIZHAN_LAN_SUBNET_SCAN", "1") == "0":
        return None
    exclude = set(candidates)
    subnet_ips: list[str] = []
    override_hosts = os.environ.get("ZIZHAN_LAN_FALLBACK_HOSTS", "").strip()
    if override_hosts:
        for ip in override_hosts.split(","):
            ip = ip.strip()
            if ip and ip not in exclude:
                subnet_ips.append(ip)
    else:
        for pref in local_rfc1918_prefixes()[:2]:
            for host_oct in range(1, 255):
                ip = f"{pref}.{host_oct}"
                if ip not in exclude:
                    subnet_ips.append(ip)
    if not subnet_ips:
        return None
    live_port_ips = tcp_port_open_batch(subnet_ips, port, timeout=0.45)
    if not live_port_ips:
        return None
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for res in pool.map(probe, live_port_ips):
            if res is not None:
                return save_and_return(res)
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


HANDOFF_PATH_RE = re.compile(r"`(?:\$ZIZHAN_SRC/)?((?:out|work)/[A-Za-z0-9._/-]+\.(?:img|cdr|dylib|ipa|macho|pong))`")
HANDOFF_SHA_RE = re.compile(r"\b([0-9a-f]{12,64})\b")


def verify_handoff_hashes(src_root: Path) -> dict:
    """DU-202: Cross-check declared local artifact SHA-256 prefixes in work/CURRENT_HANDOFF.md."""
    handoff = src_root / "work/CURRENT_HANDOFF.md"
    if not handoff.is_file():
        return {"ok": False, "checked": 0, "mismatches": [{"path": "work/CURRENT_HANDOFF.md", "error": "missing"}]}
    checked = 0
    mismatches: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    for line in handoff.read_text(encoding="utf-8", errors="ignore").splitlines():
        if "sha" not in line.lower() and "hash" not in line.lower() and "…" not in line and "..." not in line:
            # Still inspect lines carrying explicit `path` + 64-hex SHA-256
            if not re.search(r"\b[0-9a-f]{64}\b", line):
                continue
        paths = HANDOFF_PATH_RE.findall(line)
        line_no_paths = HANDOFF_PATH_RE.sub(" ", line)
        shas = [h for h in HANDOFF_SHA_RE.findall(line_no_paths) if not h.isdigit()]
        if len(paths) != 1 or not shas:
            continue
        rel_p = paths[0]
        if ".." in Path(rel_p).parts:
            continue
        fp = src_root / rel_p
        if not fp.is_file():
            continue
        expected_prefix = shas[0]
        pair = (rel_p, expected_prefix)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        h = hashlib.sha256()
        try:
            with fp.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
        except OSError as exc:
            mismatches.append({"path": rel_p, "error": str(exc)})
            continue
        actual = h.hexdigest()
        checked += 1
        if not actual.startswith(expected_prefix):
            mismatches.append({"path": rel_p, "expected_prefix": expected_prefix, "actual": actual[:16]})
    return {"ok": len(mismatches) == 0, "checked": checked, "mismatches": mismatches}


FRONT_USBC_PORT_NAMES: tuple[str, ...] = ("Port-USB-C@5", "Port-USB-C@6")
PHYSICAL_REPLUG_MARKER_REL: Path = Path("work/.zizhan-physical-replug")
SELF_HEAL_ONCE_MARKER_REL: Path = Path("work/.zizhan-self-heal-once.json")
SELF_HEAL_ONCE_SCHEMA: str = "zizhan-self-heal-once-v1"
DEVICE_WAVE_LOCK_REL: Path = Path("work/.device-wave.lock")
CONSECUTIVE_NO_FASTBOOT_REPLUG_LIMIT: int = 2
MIN_POST_RUN_REPLUG_CONNECTION_DELTA: int = 2
PRE_ENTRY_NO_FASTBOOT_SOFT_OVERHEAD: int = 2
POST_NO_FASTBOOT_SOFT_REBOOT_OVERHEAD: int = 3


def _extract_front_usbc_counts(ioacc: dict[str, Any] | None) -> tuple[dict[str, int], list[str]]:
    """Extract front USB-C {port: connection_count} and active port list from an IOAccessoryManager probe."""
    if not isinstance(ioacc, dict) or ioacc.get("available") is not True:
        return {}, []
    counts: dict[str, int] = {}
    for p in ioacc.get("front_usbc_ports") or []:
        if not isinstance(p, dict):
            continue
        name = str(p.get("port") or "")
        cnt = p.get("connection_count")
        if name and isinstance(cnt, int) and not isinstance(cnt, bool):
            counts[name] = cnt
    active = [str(x) for x in (ioacc.get("front_usbc_active_ports") or []) if isinstance(x, str) and x]
    return counts, active


def _extract_usb_attach_connection_baseline(ud: dict[str, Any] | None) -> tuple[dict[str, int], list[str], str]:
    """Extract front USB-C connection_count baseline from a usb-attach-*.json record.

    Distinguishes post-run snapshots (`post_front_usbc_connection_counts` / top-level
    `front_usbc_connection_counts`) from pre-entry snapshots (`cooldown_advisory.front_usbc_connection_counts`),
    because pre-entry snapshots precede `lan_pre_reset_dwc3` + `reboot_bootloader` + ABL auto-return
    (which increment `Port-USB-C@6` `ConnectionCount` by +2 without any physical replug).
    """
    if not isinstance(ud, dict):
        return {}, [], "none"

    def _clean_counts(raw: Any) -> dict[str, int]:
        out: dict[str, int] = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(k, str) and k and isinstance(v, int) and not isinstance(v, bool):
                    out[k] = v
        return out

    for key in ("post_front_usbc_connection_counts", "front_usbc_connection_counts"):
        counts = _clean_counts(ud.get(key))
        if counts:
            raw_act = ud.get("post_front_usbc_active_ports") or ud.get("front_usbc_active_ports") or []
            active = [str(x) for x in raw_act if isinstance(x, str) and x] if isinstance(raw_act, list) else []
            if not active:
                cd_fb = ud.get("cooldown_advisory")
                if isinstance(cd_fb, dict):
                    fb_act = cd_fb.get("front_usbc_active_ports") or []
                    if isinstance(fb_act, list):
                        active = [str(x) for x in fb_act if isinstance(x, str) and x]
            return counts, active, "post_run"

    cd = ud.get("cooldown_advisory")
    if isinstance(cd, dict):
        counts = _clean_counts(cd.get("front_usbc_connection_counts"))
        if counts:
            raw_act = cd.get("front_usbc_active_ports") or []
            active = [str(x) for x in raw_act if isinstance(x, str) and x] if isinstance(raw_act, list) else []
            return counts, active, "pre_entry"

    return {}, [], "none"


def _extract_pre_entry_front_usbc_active_ports(ud: dict[str, Any] | None) -> list[str]:
    """Return explicit pre-entry active front USB-C ports from `cooldown_advisory.front_usbc_active_ports`."""
    if not isinstance(ud, dict):
        return []
    cd = ud.get("cooldown_advisory")
    if not isinstance(cd, dict):
        return []
    raw_act = cd.get("front_usbc_active_ports")
    if not isinstance(raw_act, list):
        return []
    return [str(x) for x in raw_act if isinstance(x, str) and x]


def _extract_post_run_front_usbc_active_ports(ud: dict[str, Any] | None) -> list[str] | None:
    """Return explicit post-run active front USB-C ports (preserving an empty list when disconnected)."""
    if not isinstance(ud, dict):
        return None
    for key in ("post_front_usbc_active_ports", "front_usbc_active_ports"):
        if key in ud and isinstance(ud.get(key), list):
            return [str(x) for x in ud[key] if isinstance(x, str) and x]
    return None


def _read_device_wave_lock_needs_replug(src_root: Path) -> tuple[bool, float | None]:
    """Check `$ZIZHAN_SRC/work/.device-wave.lock` for an active `NEEDS_PHYSICAL_REPLUG` park tag."""
    lock_path = src_root / DEVICE_WAVE_LOCK_REL
    if not lock_path.is_file():
        return False, None
    try:
        mtime_ts = lock_path.stat().st_mtime
        raw = lock_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False, None
    return ("NEEDS_PHYSICAL_REPLUG" in raw.upper()), mtime_ts


def _read_physical_replug_marker_ts(src_root: Path) -> float | None:
    """Read optional explicit physical replug marker `$ZIZHAN_SRC/work/.zizhan-physical-replug`."""
    marker = src_root / PHYSICAL_REPLUG_MARKER_REL
    if not marker.is_file():
        return None
    mtime_ts: float | None = None
    try:
        mtime_ts = marker.stat().st_mtime
    except OSError:
        return None
    parsed_ts: float | None = None
    try:
        raw = marker.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.startswith("{"):
            obj = json.loads(raw)
            if isinstance(obj, dict):
                val = obj.get("replugged_at_epoch", obj.get("timestamp"))
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                    parsed_ts = float(val)
        elif raw:
            first = raw.splitlines()[0].strip()
            val_f = float(first)
            if val_f > 0:
                parsed_ts = val_f
    except (OSError, ValueError, json.JSONDecodeError):
        parsed_ts = None
    if parsed_ts is not None and mtime_ts is not None:
        return max(mtime_ts, parsed_ts)
    return parsed_ts if parsed_ts is not None else mtime_ts


def _read_valid_self_heal_once_marker(
    src_root: Path,
    *,
    last_no_fastboot_mtime: float | None,
    consecutive_no_fastboot_count: int,
    device_wave_lock_replug_trigger: bool,
) -> dict[str, Any] | None:
    """Validate bounded single-shot autonomous self-heal marker `$ZIZHAN_SRC/work/.zizhan-self-heal-once.json`.

    Strict safety invariants (zero blind retry loops):
      1) Only valid for the FIRST NO_FASTBOOT in a streak (`consecutive_no_fastboot_count == 1`).
         Any streak with `>= 2` consecutive NO_FASTBOOT failures unconditionally returns None.
      2) Never bypasses an active `NEEDS_PHYSICAL_REPLUG` park tag in `.device-wave.lock`.
      3) Requires verified schema, `post_reboot_verified=True`, `forced_usb_reset_and_reboot=True`,
         and numeric `healed_at_epoch > last_no_fastboot_mtime + 1.0`.
    """
    if consecutive_no_fastboot_count != 1:
        return None
    if device_wave_lock_replug_trigger:
        return None
    if last_no_fastboot_mtime is None:
        return None
    marker = src_root / SELF_HEAL_ONCE_MARKER_REL
    if not marker.is_file():
        return None
    try:
        raw = marker.read_text(encoding="utf-8", errors="ignore")
        obj = json.loads(raw)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    if obj.get("schema") != SELF_HEAL_ONCE_SCHEMA:
        return None
    if obj.get("post_reboot_verified") is not True:
        return None
    if obj.get("forced_usb_reset_and_reboot") is not True:
        return None
    healed_at = obj.get("healed_at_epoch")
    if not isinstance(healed_at, (int, float)) or isinstance(healed_at, bool):
        return None
    healed_at_f = float(healed_at)
    if not math.isfinite(healed_at_f):
        return None
    if healed_at_f <= float(last_no_fastboot_mtime) + 1.0:
        return None
    return obj


def _iter_ioport_nodes(obj: Any):
    """Yield dict nodes from an `ioreg -a` XML plist tree."""
    if isinstance(obj, list):
        for item in obj:
            yield from _iter_ioport_nodes(item)
    elif isinstance(obj, dict):
        yield obj
        children = obj.get("IORegistryEntryChildren")
        if isinstance(children, list):
            for ch in children:
                yield from _iter_ioport_nodes(ch)


def parse_ioaccessory_usbc_ports(plist_bytes: bytes) -> dict[str, Any]:
    """Parse `ioreg -r -c IOPort -a` XML plist for IOAccessoryManager USB-C ports (incl. Port-USB-C@5/@6).

    On Mac Studio, front USB-C ports appear as IOPort entries owned by `com.apple.iokit.IOAccessoryManager`
    (`Port-USB-C@5` and `Port-USB-C@6`). Checking `ConnectionActive` / `TransportsActive` directly via
    IOAccessoryManager catches physical cable presence even when Android `dwc3` reports false `DISCONNECTED`
    and `com.apple.usb` has not enumerated the gadget.
    """
    if not plist_bytes or not plist_bytes.strip():
        return {"available": False, "error": "empty_ioreg_plist", "ports": [], "front_usbc_ports": [], "front_usbc_connected": None, "front_usbc_active_ports": [], "any_usbc_connected": None}
    try:
        parsed = plistlib.loads(plist_bytes)
    except Exception as exc:
        return {"available": False, "error": f"invalid_ioreg_plist: {exc}", "ports": [], "front_usbc_ports": [], "front_usbc_connected": None, "front_usbc_active_ports": [], "any_usbc_connected": None}
    if not isinstance(parsed, (list, dict)):
        return {"available": False, "error": "unexpected_plist_root", "ports": [], "front_usbc_ports": [], "front_usbc_connected": None, "front_usbc_active_ports": [], "any_usbc_connected": None}

    ports: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for node in _iter_ioport_nodes(parsed):
        desc = str(node.get("PortDescription") or node.get("Description") or node.get("IORegistryEntryName") or "")
        ptype_desc = str(node.get("PortTypeDescription") or "")
        bundle_id = str(node.get("CFBundleIdentifier") or node.get("CFBundleIdentifierKernel") or "")
        is_usbc = desc.startswith("Port-USB-C@") or ptype_desc == "USB-C"
        if not is_usbc:
            continue
        if desc in seen_names:
            continue
        seen_names.add(desc)
        pnum = node.get("PortNumber")
        port_num = int(pnum) if isinstance(pnum, int) and not isinstance(pnum, bool) else None
        conn_active = bool(node.get("ConnectionActive")) if "ConnectionActive" in node else False
        conn_cnt_raw = node.get("ConnectionCount")
        conn_count = int(conn_cnt_raw) if isinstance(conn_cnt_raw, int) and not isinstance(conn_cnt_raw, bool) else None
        transports_active = [str(x) for x in node.get("TransportsActive", [])] if isinstance(node.get("TransportsActive"), list) else []
        transports_supported = [str(x) for x in node.get("TransportsSupported", [])] if isinstance(node.get("TransportsSupported"), list) else []
        plug_ev_raw = node.get("Plug Event Count")
        plug_ev = int(plug_ev_raw) if isinstance(plug_ev_raw, int) and not isinstance(plug_ev_raw, bool) else None
        oc_raw = node.get("Overcurrent Count")
        oc_cnt = int(oc_raw) if isinstance(oc_raw, int) and not isinstance(oc_raw, bool) else None
        ports.append(
            {
                "port": desc,
                "port_number": port_num,
                "io_class": str(node.get("IOClass") or ""),
                "bundle_id": bundle_id,
                "built_in": bool(node.get("BuiltIn")) if "BuiltIn" in node else None,
                "connection_active": conn_active,
                "connection_count": conn_count,
                "transports_active": transports_active,
                "transports_supported": transports_supported,
                "plug_event_count": plug_ev,
                "overcurrent_count": oc_cnt,
                "is_front_usbc": desc in FRONT_USBC_PORT_NAMES,
            }
        )

    ports.sort(key=lambda p: (p["port_number"] if p["port_number"] is not None else 999, p["port"]))
    front_ports = [p for p in ports if p["is_front_usbc"]]
    front_active = [p["port"] for p in front_ports if p["connection_active"]]
    return {
        "available": True,
        "ports": ports,
        "front_usbc_ports": front_ports,
        "front_usbc_connected": any(p["connection_active"] for p in front_ports) if front_ports else None,
        "front_usbc_active_ports": front_active,
        "any_usbc_connected": any(p["connection_active"] for p in ports) if ports else None,
    }


def probe_ioaccessory_usbc_ports(timeout: float = 4.0) -> dict[str, Any]:
    """Read-only macOS IOKit probe for IOAccessoryManager / IOPort USB-C ports (zero USB/ADB/fastboot I/O)."""
    if sys.platform != "darwin":
        return {
            "available": False,
            "reason": f"non_darwin_platform:{sys.platform}",
            "ports": [],
            "front_usbc_ports": [],
            "front_usbc_connected": None,
            "front_usbc_active_ports": [],
            "any_usbc_connected": None,
        }
    ioreg_bin = "/usr/sbin/ioreg" if Path("/usr/sbin/ioreg").is_file() else "ioreg"
    try:
        res = subprocess.run(
            [ioreg_bin, "-r", "-c", "IOPort", "-a"],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": False,
            "reason": f"ioreg_error:{exc}",
            "ports": [],
            "front_usbc_ports": [],
            "front_usbc_connected": None,
            "front_usbc_active_ports": [],
            "any_usbc_connected": None,
        }
    if res.returncode != 0:
        return {
            "available": False,
            "reason": f"ioreg_rc_{res.returncode}",
            "ports": [],
            "front_usbc_ports": [],
            "front_usbc_connected": None,
            "front_usbc_active_ports": [],
            "any_usbc_connected": None,
        }
    return parse_ioaccessory_usbc_ports(res.stdout)


def offline_diagnose(src_root: Path, *, ioaccessory_probe: dict[str, Any] | None = None) -> dict:
    """DU-198: Pure-offline host + rollback + front USB-C IOAccessoryManager diagnostic summary (zero fastboot/USB calls)."""
    audit = audit_rollback(src_root, check_device=False)
    ioacc = ioaccessory_probe if ioaccessory_probe is not None else probe_ioaccessory_usbc_ports()
    return {
        "schema": "zizhan-lan-rescue-diagnose-v1",
        "ok": audit["ok"],
        "host_anchors": audit["host_anchors"],
        "handoff_consistency": audit["handoff_consistency"],
        "ioaccessory_usbc": ioacc,
        "usb_fastboot_recovery_steps": [
            "若 usb-attach.py 报 NO_FASTBOOT 且 kPortStatConnectCount=0，立即停止重试 fastboot/uhubctl。",
            "先通过 lan-rescue.py status 确认手机在干净 Android 下电量与温度正常。",
            "核对本机 IOAccessoryManager (IOPort Port-USB-C@5/@6) ConnectionActive：若物理已连但 Android dwc3 报假 DISCONNECTED / 无有线 ADB，先执行 lan-rescue.py recover-usb 软复位恢复，避免仅靠 com.apple.usb 漏判物理重插。",
            "若 IOAccessoryManager 显示前面板双口均未连接或 recover-usb 后仍无有线 ADB，物理拔下前面板 USB-C 线缆静置 3-5 秒后再插回前面板 USB-C 端口，并执行 usbkick.sh remember。",
        ],
    }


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
        try:
            if kind == "dir":
                present = p.is_dir() and any(p.iterdir())
            else:
                present = p.is_file() and p.stat().st_size > 0
        except OSError:
            present = False
        host_checks.append({"path": rel, "kind": kind, "ok": present})
        if not present:
            ok = False

    handoff_check = verify_handoff_hashes(src_root)
    if not handoff_check["ok"]:
        ok = False

    report: dict = {"ok": ok, "host_anchors": host_checks, "handoff_consistency": handoff_check}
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


def probe_wired_adb_devices(adb_bin: str | None = None, timeout: float = 4.0) -> list[str] | None:
    """DU-538: Return connected wired USB ADB serials (excluding TCP host:port and emulators),
    or None if adb is unavailable/timed out."""
    import shutil

    exe = adb_bin or os.environ.get("ADB_BIN") or shutil.which("adb")
    if not exe:
        return None
    try:
        res = subprocess.run([exe, "devices"], capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    serials: list[str] = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            ser = parts[0]
            if ":" in ser or ser.startswith("emulator-"):
                continue
            serials.append(ser)
    return serials


def assess_usb_cooldown(
    src_root: Path,
    now_ts: float | None = None,
    min_cooldown_s: float = 1800.0,
    android_uptime_s: float | None = None,
    wired_adb_present: bool | None = None,
    min_android_uptime_s: float = 2400.0,
    ioaccessory_probe: dict[str, Any] | None = None,
    consecutive_no_fastboot_limit: int = CONSECUTIVE_NO_FASTBOOT_REPLUG_LIMIT,
    min_replug_connection_delta: int = MIN_POST_RUN_REPLUG_CONNECTION_DELTA,
) -> dict[str, Any]:
    """DU-364/DU-365/DU-431/DU-538/DU-551/Phase80: Read-only 4-factor USB fastboot cooldown advisor.
    Controlled 8-run forensics (5/5 PASS vs 0/3 FAIL) established 3 necessary conditions for
    zero-replug fastboot: (1) same_boot_heavy_adb=False, (2) wired_adb_present=True, and
    (3) >=40m (2400s) quiet residence in the current clean Android boot (n8epji3i failed at
    uptime_s=474s despite wired ADB + clean boot).
    Phase 80 adds factor (4): >=2 consecutive trailing NO_FASTBOOT failures NEVER auto-clear
    on elapsed time alone; they remain gated (`physical_replug_required`) until a newer PASS,
    an explicit physical-replug marker, or verified IOAccessoryManager front USB-C replug evidence."""
    now = time.time() if now_ts is None else float(now_ts)
    last_adb_path = None
    last_adb_age_s: float | None = None
    last_adb_mtime: float | None = None
    u_dir = src_root / "work" / "userland-22H374"
    if u_dir.is_dir():
        cands: list[tuple[float, Path]] = []
        for p in u_dir.glob("*.preflight.json"):
            try:
                cands.append((p.stat().st_mtime, p))
            except OSError:
                continue
        if cands:
            last_adb_mtime, newest = max(cands, key=lambda item: item[0])
            last_adb_path = newest.name
            last_adb_age_s = max(0.0, round(now - last_adb_mtime, 1))

    last_usb_status = None
    last_usb_reason = None
    last_usb_age_s: float | None = None
    last_usb_mtime: float | None = None
    last_usb_doc: dict[str, Any] | None = None
    last_no_fastboot_mtime: float | None = None
    last_no_fastboot_doc: dict[str, Any] | None = None
    consecutive_no_fastboot_count = 0
    logs_dir = src_root / "logs"
    if logs_dir.is_dir():
        u_logs: list[tuple[float, Path]] = []
        for p in logs_dir.glob("usb-attach-*.json"):
            try:
                st = p.stat()
                if st.st_size > 0:
                    u_logs.append((st.st_mtime, p))
            except OSError:
                continue
        u_logs.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        for mtime_u, cand_u in u_logs:
            try:
                ud = json.loads(cand_u.read_text(encoding="utf-8", errors="replace"))
                if not isinstance(ud, dict) or not ud.get("status"):
                    continue
                if ud.get("status") == "SKIP" or ud.get("entered") is False:
                    continue
                if last_usb_mtime is None:
                    last_usb_mtime = mtime_u
                    last_usb_age_s = max(0.0, round(now - last_usb_mtime, 1))
                    last_usb_status = ud.get("status")
                    last_usb_reason = ud.get("reason")
                    last_usb_doc = ud
                status_u = ud.get("status")
                reason_u = ud.get("reason")
                if status_u == "FAIL" and reason_u == "NO_FASTBOOT":
                    consecutive_no_fastboot_count += 1
                    if last_no_fastboot_doc is None:
                        last_no_fastboot_doc = ud
                        last_no_fastboot_mtime = mtime_u
                elif status_u == "PASS":
                    break
                # Other non-PASS failures (e.g. NO_RECORDED_RECOVERY_PORT, USB_HOST_LINK_DOWN)
                # do not break an unrecovered trailing NO_FASTBOOT streak.
            except (OSError, json.JSONDecodeError):
                continue

    last_clean_reboot_mtime: float | None = None
    reboot_marker = src_root / "work" / ".zizhan-last-android-reboot"
    if reboot_marker.is_file():
        try:
            last_clean_reboot_mtime = reboot_marker.stat().st_mtime
        except OSError:
            pass

    same_boot_heavy_adb = False
    if last_adb_mtime is not None:
        if android_uptime_s is not None and android_uptime_s > 0:
            android_boot_epoch = now - float(android_uptime_s)
            if last_adb_mtime >= android_boot_epoch:
                same_boot_heavy_adb = True
        else:
            latest_cycle_boundary = max(
                t for t in (last_usb_mtime, last_clean_reboot_mtime) if t is not None
            ) if (last_usb_mtime is not None or last_clean_reboot_mtime is not None) else None
            if latest_cycle_boundary is not None and (last_adb_mtime - latest_cycle_boundary) > 1.0:
                same_boot_heavy_adb = True

    physical_replug_required = False
    physical_replug_evidenced = False
    physical_replug_evidence_source = "none"
    physical_replug_trigger = "none"
    front_usbc_baseline_source = "none"
    front_usbc_connection_delta: int | None = None
    required_replug_delta: int | None = None

    streak_replug_trigger = consecutive_no_fastboot_count >= max(1, int(consecutive_no_fastboot_limit))

    single_high_uptime_replug_trigger = False
    if (
        last_usb_status == "FAIL"
        and last_usb_reason == "NO_FASTBOOT"
        and isinstance(last_usb_doc, dict)
    ):
        rec_sum = last_usb_doc.get("recovery_summary")
        cd_adv = last_usb_doc.get("cooldown_advisory")
        pre_up = cd_adv.get("android_uptime_s") if isinstance(cd_adv, dict) else None
        if (
            isinstance(rec_sum, dict)
            and rec_sum.get("needs_physical_replug") is True
            and isinstance(pre_up, (int, float))
            and not isinstance(pre_up, bool)
            and float(pre_up) >= float(min_android_uptime_s)
        ):
            single_high_uptime_replug_trigger = True

    lock_needs_replug, lock_mtime = _read_device_wave_lock_needs_replug(src_root)
    device_wave_lock_replug_trigger = bool(
        lock_needs_replug
        and not (
            last_usb_status == "PASS"
            and last_usb_mtime is not None
            and lock_mtime is not None
            and last_usb_mtime > lock_mtime
        )
    )

    if streak_replug_trigger:
        physical_replug_trigger = "consecutive_no_fastboot"
    elif single_high_uptime_replug_trigger:
        physical_replug_trigger = "high_uptime_no_fastboot"
    elif device_wave_lock_replug_trigger:
        physical_replug_trigger = "device_wave_lock"

    if streak_replug_trigger or single_high_uptime_replug_trigger or device_wave_lock_replug_trigger:
        replug_ref_doc = last_no_fastboot_doc if last_no_fastboot_doc is not None else last_usb_doc
        replug_ref_mtime = last_no_fastboot_mtime if last_no_fastboot_mtime is not None else last_usb_mtime
        marker_ref_candidates = [t for t in (replug_ref_mtime, lock_mtime if device_wave_lock_replug_trigger else None) if t is not None]
        marker_ref_mtime = max(marker_ref_candidates) if marker_ref_candidates else None

        replug_marker_ts = _read_physical_replug_marker_ts(src_root)
        if replug_marker_ts is not None and marker_ref_mtime is not None and replug_marker_ts > marker_ref_mtime:
            physical_replug_evidenced = True
            physical_replug_evidence_source = "explicit_replug_marker"
        else:
            base_counts, base_active, front_usbc_baseline_source = _extract_usb_attach_connection_baseline(replug_ref_doc)
            cur_counts, cur_active = _extract_front_usbc_counts(ioaccessory_probe)
            if base_counts and cur_counts:
                pre_entry_active = _extract_pre_entry_front_usbc_active_ports(replug_ref_doc)
                if not pre_entry_active and front_usbc_baseline_source == "pre_entry":
                    pre_entry_active = list(base_active)
                explicit_post_active = (
                    _extract_post_run_front_usbc_active_ports(replug_ref_doc)
                    if front_usbc_baseline_source == "post_run"
                    else None
                )
                post_active_ports = explicit_post_active if explicit_post_active is not None else list(base_active)

                # Only treat a newly active front port as a true physical port swap when the
                # pre-entry snapshot (`cooldown_advisory.front_usbc_active_ports`) explicitly
                # recorded it as INACTIVE before ABL entry. Otherwise a port that dropped offline
                # during ABL (e.g. Port-USB-C@6 while Port-USB-C@5 stayed busy) returning on
                # Android fallback would falsely trigger `ioaccessory_front_port_swap`.
                port_swapped = bool(
                    pre_entry_active
                    and any(
                        (p in cur_active)
                        and (p not in pre_entry_active)
                        and (p in base_counts)
                        and (cur_counts[p] > base_counts[p])
                        for p in cur_counts
                    )
                )

                base_required_delta = max(1, int(min_replug_connection_delta))
                if (
                    last_clean_reboot_mtime is not None
                    and replug_ref_mtime is not None
                    and (last_clean_reboot_mtime - replug_ref_mtime) > 1.0
                ):
                    base_required_delta += POST_NO_FASTBOOT_SOFT_REBOOT_OVERHEAD

                post_disconnected_at_exit = (
                    front_usbc_baseline_source == "post_run"
                    and isinstance(replug_ref_doc, dict)
                    and replug_ref_doc.get("post_front_usbc_connected") is False
                )

                port_evals: list[tuple[str, int, int]] = []
                for p in cur_counts:
                    if p not in base_counts:
                        continue
                    delta_p = cur_counts[p] - base_counts[p]
                    req_p = base_required_delta
                    port_disconnected_at_exit = (
                        front_usbc_baseline_source == "post_run"
                        and (post_disconnected_at_exit or (p not in post_active_ports))
                    )
                    if front_usbc_baseline_source == "pre_entry" or port_disconnected_at_exit:
                        # When baseline precedes ABL's ~15-20 min auto-return to Android (either
                        # pre_entry, global post_front_usbc_connected=False, or a specific port p
                        # that was disconnected at ABL exit while another front port stayed busy),
                        # subsequent Android re-enumeration adds +2 ConnectionCount with zero replug.
                        req_p += PRE_ENTRY_NO_FASTBOOT_SOFT_OVERHEAD
                    port_evals.append((p, delta_p, req_p))

                qualifying = [item for item in port_evals if item[1] >= item[2]]
                if qualifying:
                    _best_p, best_delta, best_req = max(qualifying, key=lambda item: (item[1], -item[2]))
                    front_usbc_connection_delta = best_delta
                    required_replug_delta = best_req
                elif port_evals:
                    _best_p, best_delta, best_req = max(port_evals, key=lambda item: (item[1], item[2]))
                    front_usbc_connection_delta = best_delta
                    required_replug_delta = best_req
                else:
                    required_replug_delta = base_required_delta

                if port_swapped:
                    physical_replug_evidenced = True
                    physical_replug_evidence_source = "ioaccessory_front_port_swap"
                elif qualifying and front_usbc_connection_delta is not None and required_replug_delta is not None:
                    physical_replug_evidenced = True
                    physical_replug_evidence_source = (
                        f"ioaccessory_connection_count_jump(+{front_usbc_connection_delta}>=+{required_replug_delta})"
                    )
            if not physical_replug_evidenced:
                self_heal_doc = _read_valid_self_heal_once_marker(
                    src_root,
                    last_no_fastboot_mtime=last_no_fastboot_mtime,
                    consecutive_no_fastboot_count=consecutive_no_fastboot_count,
                    device_wave_lock_replug_trigger=device_wave_lock_replug_trigger,
                )
                if self_heal_doc is not None:
                    physical_replug_evidenced = True
                    physical_replug_evidence_source = "autonomous_self_heal_once"
        if not physical_replug_evidenced:
            physical_replug_required = True

    wait_s = 0.0
    reasons: list[str] = []
    if last_adb_age_s is not None and last_adb_age_s < min_cooldown_s:
        rem = round(min_cooldown_s - last_adb_age_s, 1)
        wait_s = max(wait_s, rem)
        reasons.append(f"recent_heavy_adb_os_trial({last_adb_age_s}s<{int(min_cooldown_s)}s)")
    if last_usb_status == "FAIL" and last_usb_reason == "NO_FASTBOOT" and last_usb_age_s is not None:
        # DU-551: ~20m ABL auto-return + 40m quiet Android residence = 3600s total window.
        abl_window_s = 3600.0
        if last_usb_age_s < abl_window_s:
            rem = round(abl_window_s - last_usb_age_s, 1)
            wait_s = max(wait_s, rem)
            reasons.append(f"recent_no_fastboot_abl_return({last_usb_age_s}s<{int(abl_window_s)}s)")
    if android_uptime_s is not None and android_uptime_s >= 0 and android_uptime_s < min_android_uptime_s:
        rem = round(min_android_uptime_s - float(android_uptime_s), 1)
        wait_s = max(wait_s, rem)
        reasons.append(f"short_android_uptime({int(android_uptime_s)}s<{int(min_android_uptime_s)}s)")
    if same_boot_heavy_adb:
        reasons.append("heavy_adb_in_same_android_boot(reboot_android_then_cooldown)")
    if wired_adb_present is False:
        reasons.append("wired_usb_adb_absent(do_not_blindly_reboot_bootloader)")
    if physical_replug_required:
        reason_prefix = (
            "consecutive_no_fastboot_needs_physical_replug"
            if physical_replug_trigger == "consecutive_no_fastboot"
            else (
                "high_uptime_no_fastboot_needs_physical_replug"
                if physical_replug_trigger == "high_uptime_no_fastboot"
                else "device_wave_lock_needs_physical_replug"
            )
        )
        if front_usbc_connection_delta is not None and required_replug_delta is not None:
            reasons.append(
                f"{reason_prefix}(count={consecutive_no_fastboot_count},"
                f"delta={front_usbc_connection_delta:+d}<+{required_replug_delta},baseline={front_usbc_baseline_source})"
            )
        else:
            reasons.append(
                f"{reason_prefix}(count={consecutive_no_fastboot_count},"
                f"baseline={front_usbc_baseline_source})"
            )

    safe = (
        (wait_s <= 0.0)
        and (not same_boot_heavy_adb)
        and (wired_adb_present is not False)
        and (not physical_replug_required)
    )
    if physical_replug_required:
        action = "physical_replug_required"
    elif wired_adb_present is False:
        action = "check_wired_usb_or_replug"
    elif same_boot_heavy_adb:
        action = "reboot_android_and_cooldown"
    elif wait_s > 0.0:
        action = "wait"
    else:
        action = "ready"
    return {
        "safe_for_fastboot_without_replug": safe,
        "recommended_wait_s": wait_s,
        "recommended_action": action,
        "same_boot_heavy_adb": same_boot_heavy_adb,
        "wired_adb_present": wired_adb_present,
        "min_heavy_adb_cooldown_s": min_cooldown_s,
        "last_heavy_adb_file": last_adb_path,
        "last_heavy_adb_age_s": last_adb_age_s,
        "last_usb_attach_status": last_usb_status,
        "last_usb_attach_reason": last_usb_reason,
        "last_usb_attach_age_s": last_usb_age_s,
        "last_no_fastboot_mtime": last_no_fastboot_mtime,
        "consecutive_no_fastboot_count": consecutive_no_fastboot_count,
        "physical_replug_required": physical_replug_required,
        "physical_replug_evidenced": physical_replug_evidenced,
        "physical_replug_evidence_source": physical_replug_evidence_source,
        "physical_replug_trigger": physical_replug_trigger,
        "front_usbc_baseline_source": front_usbc_baseline_source,
        "front_usbc_connection_delta": front_usbc_connection_delta,
        "required_replug_delta": required_replug_delta,
        "reasons": reasons,
    }


def preflight_host(
    src_root: Path,
    min_free_gib: float = 10.0,
    android_uptime_s: float | None = None,
    check_wired_adb: bool = False,
    auto_uptime: dict[str, Any] | None = None,
    ioaccessory_probe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """DU-287/DU-364/DU-431/DU-538/DU-641: Read-only host environment preflight (free disk, toolchain, sealed anchors, handoff hashes, IOAccessoryManager USB-C, USB cooldown)."""
    import shutil

    diag = offline_diagnose(src_root, ioaccessory_probe=ioaccessory_probe)
    ioacc = diag["ioaccessory_usbc"]
    disk_target = src_root if src_root.exists() else Path.home()
    du = shutil.disk_usage(disk_target)
    free_gib = round(du.free / (1024**3), 2)
    disk_ok = free_gib >= min_free_gib
    tools_found = {
        "python3": bool(shutil.which("python3")),
        "adb": bool(shutil.which("adb")),
        "fastboot": bool(shutil.which("fastboot")),
    }
    wired_serials: list[str] | None = None
    wired_present: bool | None = None
    if check_wired_adb:
        wired_serials = probe_wired_adb_devices()
        if wired_serials is not None:
            wired_present = len(wired_serials) > 0
    suspected_dwc3_false_disconnect = bool(
        check_wired_adb
        and wired_present is False
        and ioacc.get("available") is True
        and ioacc.get("front_usbc_connected") is True
    )
    ioacc_out = dict(ioacc)
    ioacc_out["suspected_dwc3_false_disconnect"] = suspected_dwc3_false_disconnect
    if suspected_dwc3_false_disconnect:
        active_ports = ",".join(ioacc.get("front_usbc_active_ports") or [])
        ioacc_out["recovery_hint"] = (
            f"ioaccessory_front_usbc_connected({active_ports})_but_wired_adb_absent:try_lan_rescue_recover_usb"
        )
    else:
        ioacc_out["recovery_hint"] = ""
    cooldown = assess_usb_cooldown(
        src_root,
        android_uptime_s=android_uptime_s,
        wired_adb_present=wired_present,
        ioaccessory_probe=ioacc,
    )
    out: dict[str, Any] = {
        "schema": "zizhan-host-preflight-v1",
        "ok": bool(diag["ok"] and disk_ok and tools_found["python3"]),
        "free_disk_gib": free_gib,
        "min_free_gib": min_free_gib,
        "disk_ok": disk_ok,
        "tools": tools_found,
        "wired_adb": {
            "checked": check_wired_adb,
            "present": wired_present,
            "count": len(wired_serials) if wired_serials is not None else None,
        },
        "ioaccessory_usbc": ioacc_out,
        "host_anchors": diag["host_anchors"],
        "handoff_consistency": diag["handoff_consistency"],
        "usb_cooldown": cooldown,
    }
    if auto_uptime is not None:
        out["auto_uptime"] = auto_uptime
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "action",
        choices=("status", "usb-reset", "adb-tcp", "reboot", "reboot-bootloader", "recover-usb", "audit-rollback", "diagnose", "preflight-host"),
    )
    ap.add_argument("--host", default="", help="Explicit phone LAN IP (default: auto-discover via ARP)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--token-file", type=Path, default=default_token_file())
    ap.add_argument("--check-device", action="store_true", help="Also verify Android dual roots + LAN rescue daemon")
    ap.add_argument("--android-uptime", type=float, default=None, help="Optional Android uptime_s for same-boot heavy-ADB detection")
    ap.add_argument("--auto-uptime", action="store_true", help="With preflight-host, query LAN rescue /status when --android-uptime is omitted (DU-641)")
    ap.add_argument("--check-wired-adb", action="store_true", help="With preflight-host, probe local wired USB ADB devices (DU-538)")
    ap.add_argument("--force", action="store_true", help="With recover-usb, bypass already_visible short-circuit and force /usb-reset + /reboot (clears ABL auto-return state)")
    args = ap.parse_args()

    if args.action == "preflight-host":
        src_root = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan"))
        uptime_s = args.android_uptime
        auto_meta: dict[str, Any] | None = None
        if args.auto_uptime:
            auto_meta = {"requested": True, "resolved": False, "uptime_s": uptime_s}
            if uptime_s is None:
                tok = load_token(args.token_file)
                if tok:
                    try:
                        found = discover_host(args.port, tok, args.host)
                    except Exception:
                        found = None
                    if found:
                        st = found[1]
                        raw_up = st.get("uptime_s")
                        if raw_up is None and isinstance(st.get("status"), dict):
                            raw_up = st["status"].get("uptime_s")
                        if isinstance(raw_up, (int, float)) and not isinstance(raw_up, bool):
                            uptime_s = float(raw_up)
                            auto_meta["resolved"] = True
                            auto_meta["uptime_s"] = uptime_s
            else:
                auto_meta["resolved"] = True
        rep = preflight_host(
            src_root,
            android_uptime_s=uptime_s,
            check_wired_adb=args.check_wired_adb,
            auto_uptime=auto_meta,
        )
        print(json.dumps(rep, ensure_ascii=False))
        return 0 if rep["ok"] else 1

    if args.action == "diagnose":
        src_root = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan"))
        rep = offline_diagnose(src_root)
        print(json.dumps(rep, ensure_ascii=False))
        return 0 if rep["ok"] else 1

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
        if args.action == "reboot" and code == 200 and body.get("ok"):
            _record_clean_reboot_marker()
        print(json.dumps({"host": host, "http": code, "response": body}, ensure_ascii=False))
        return 0 if code == 200 and body.get("ok") else 1

    # recover-usb: 1) soft-reset Android dwc3 USB gadget; 2) if still absent (or --force), reboot Android cleanly
    if not args.force and usb_device_visible():
        print(json.dumps({"ok": True, "step": "already_visible"}))
        return 0
    code, body = http_call(host, args.port, token, "POST", "/usb-reset", timeout=5.0)
    print(f"LAN_RESCUE: /usb-reset http={code} resp={body}", flush=True)
    if args.force:
        time.sleep(3.0)
    else:
        for _ in range(12):
            time.sleep(1.0)
            if usb_device_visible():
                print("LAN_RESCUE: USB recovered via soft dwc3 gadget reset", flush=True)
                return 0
    code, body = http_call(host, args.port, token, "POST", "/reboot", timeout=5.0)
    if not (code == 200 and body.get("ok")):
        print(f"LAN_RESCUE: /reboot failed http={code} resp={body}", file=sys.stderr)
        return 1
    _record_clean_reboot_marker()
    if args.force:
        print(json.dumps({"ok": True, "step": "forced_usb_reset_and_reboot", "host": host}, ensure_ascii=False))
        return 0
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
