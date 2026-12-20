#!/usr/bin/env python3
"""zizhan DBG-01 (`zctl.py`): Mac LAN Live Debug CLI for Xiaomi MIX Fold 2 (iPadOS 18).

Talks to `zizhand` (`backboardd` :8089 when booted with `zizhan_debugd=1`) using the
local 256-bit bearer token in `$ZIZHAN_SRC/work/.zizhan-dbg-token` (never committed).
"""
from __future__ import annotations

import argparse
import concurrent.futures
from datetime import datetime
import hashlib
import http.client
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zlib

REPO = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))


def _safe_int(val: object, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _safe_float(val: object, default: float | None = None) -> float | None:
    if val is None or isinstance(val, bool):
        return default
    try:
        return float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _discover_arp_oui_rfc1918() -> list[str]:
    try:
        out = subprocess.check_output(["arp", "-an"], text=True, timeout=3)
    except Exception:
        return []
    cands: list[str] = []
    for line in out.splitlines():
        low = line.lower()
        if not any(p in low for p in ("0:3:7f:", "00:03:7f:", "2:3:7f:", "02:03:7f:")):
            continue
        m = re.search(r"\((\d+\.\d+\.\d+\.\d+)\)", line)
        if not m:
            continue
        ip = m.group(1)
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if addr.is_private and not addr.is_link_local and not addr.is_loopback:
            if ip not in cands:
                cands.append(ip)
    cands.sort(key=lambda s: [int(x) for x in s.split(".")], reverse=True)
    return cands


def _parse_physical_en_prefixes(ifconfig_text: str) -> list[str]:
    """Extract /24 prefixes from physical en* IPv4 interfaces, excluding loopback/link-local/Surge 198.18."""
    prefixes: list[str] = []
    cur = None
    for line in ifconfig_text.splitlines():
        m = re.match(r"^([a-z0-9]+):", line)
        if m:
            cur = m.group(1)
            continue
        if cur and cur.startswith("en"):
            im = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)\b", line)
            if not im:
                continue
            ip = im.group(1)
            if ip.startswith(("127.", "169.254.", "198.18.", "198.19.")):
                continue
            try:
                addr = ipaddress.IPv4Address(ip)
            except ValueError:
                continue
            if addr.is_private:
                pfx = ".".join(ip.split(".")[:3]) + "."
                if pfx not in prefixes:
                    prefixes.append(pfx)
    return prefixes


def _probe_debugd_live(
    ip: str,
    port: int = 8089,
    token: str = "",
    connect_timeout: float = 0.25,
) -> bool:
    s = socket.socket()
    s.settimeout(connect_timeout)
    try:
        if s.connect_ex((ip, port)) != 0:
            return False
    except OSError:
        return False
    finally:
        s.close()
    if not token:
        return True
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            f"http://{ip}:{port}/api/status",
            headers={"Authorization": f"Bearer {token}", "Connection": "close"},
            method="GET",
        )
        with op.open(req, timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _save_host_caches(src: Path, ip: str) -> None:
    for rel in ("work/.zizhan-dbg-host", "work/.zizhan-debugd-host"):
        p = src / rel
        try:
            _atomic_write_text(p, ip + "\n")
        except OSError:
            pass


def discover_host(src: Path, port: int = 8089, require_live: bool = False) -> str:
    env_host = os.environ.get("ZIZHAN_HOST", "").strip()
    if env_host:
        return env_host
    tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    if not tok:
        tok_file = src / "work/.zizhan-dbg-token"
        if tok_file.is_file():
            tok = tok_file.read_text(errors="ignore").strip()

    fast_cands: list[str] = []
    # DU-593: Prefer canonical .zizhan-dbg-host first, then legacy .zizhan-debugd-host
    # and ARP OUI candidates; probe concurrently with a 1.5 s connect timeout so Wi-Fi
    # power-save wake jitter never drops a valid cached host into a slow /24 scan.
    for rel in ("work/.zizhan-dbg-host", "work/.zizhan-debugd-host"):
        cf = src / rel
        if cf.is_file():
            cached = cf.read_text(errors="ignore").strip()
            if ":" in cached and not cached.startswith("["):
                h_part, p_part = cached.rsplit(":", 1)
                if p_part.isdigit():
                    cached = h_part.strip()
            if cached and not cached.startswith(("127.", "localhost", "::1", "198.18.", "198.19.")):
                if cached not in fast_cands:
                    fast_cands.append(cached)
    for ip in _discover_arp_oui_rfc1918():
        if not ip.startswith(("198.18.", "198.19.")) and ip not in fast_cands:
            fast_cands.append(ip)

    if fast_cands:
        def _probe_fast(h: str) -> bool:
            try:
                return _probe_debugd_live(h, port=port, token=tok, connect_timeout=1.5)
            except TypeError:
                return _probe_debugd_live(h, port=port, token=tok)

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(fast_cands))) as ex:
            results = list(ex.map(_probe_fast, fast_cands))
        for ip, ok in zip(fast_cands, results):
            if ok:
                _save_host_caches(src, ip)
                return ip

    # Fallback: bounded parallel /24 scan on physical en* interfaces (skips Surge TUN 198.18.x.x)
    try:
        ifcfg = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=3)
    except Exception:
        ifcfg = ""
    for pfx in _parse_physical_en_prefixes(ifcfg):
        ips = [f"{pfx}{i}" for i in range(1, 255) if f"{pfx}{i}" not in fast_cands]
        # DU-608: 0.8 s connect timeout with 64 workers catches sleeping iOS on a newly assigned
        # DHCP IP (~3.2 s worst-case for a /24) where 0.25 s missed power-save wake jitter.
        def _probe_scan(h: str) -> bool:
            try:
                return _probe_debugd_live(h, port=port, token=tok, connect_timeout=0.8)
            except TypeError:
                return _probe_debugd_live(h, port=port, token=tok)

        with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
            for ip, ok in zip(ips, ex.map(_probe_scan, ips)):
                if ok:
                    _save_host_caches(src, ip)
                    return ip

    if require_live:
        return ""
    if fast_cands:
        return fast_cands[0]
    logs_dir = src / "logs"
    if logs_dir.is_dir():
        ip_re = re.compile(r"PongWifi: runtime\b.*?\bip=(\d+\.\d+\.\d+\.\d+)")
        def _log_mtime(p: Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0
        candidates = sorted(logs_dir.glob("*.txt"), key=_log_mtime, reverse=True)[:12]
        for log_path in candidates:
            try:
                text = log_path.read_text(errors="ignore")
            except OSError:
                continue
            matches = ip_re.findall(text)
            if matches and matches[-1] != "0.0.0.0":
                return matches[-1]
    raise SystemExit(
        "Cannot determine phone LAN IP; pass --host <ip> or set ZIZHAN_HOST=<ip> "
        f"(or write {src / 'work/.zizhan-dbg-host'})"
    )


def load_token(args: argparse.Namespace, src: Path) -> str:
    env_tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    if env_tok:
        return env_tok
    tok_path = Path(args.token_file) if args.token_file else (src / "work/.zizhan-dbg-token")
    if tok_path.is_file():
        return tok_path.read_text(errors="ignore").strip()
    return ""


class ZizhanClient:
    def __init__(self, host: str, port: int, token: str, timeout: float, save_host_file: Path | None = None):
        if ":" in host and not host.startswith("["):
            h_part, p_part = host.rsplit(":", 1)
            if p_part.isdigit():
                host = h_part
                port = int(p_part)
        self.host = host
        self.port = port
        self.base = f"http://{host}:{port}"
        self.token = token
        self.timeout = timeout
        self.save_host_file = save_host_file

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, object] | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = self.base + path
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if content_type:
            headers["Content-Type"] = content_type
        if body is not None:
            headers["Content-Length"] = str(len(body))
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                if (
                    self.save_host_file is not None
                    and self.host not in ("127.0.0.1", "localhost", "::1")
                    and self.port == 8089
                ):
                    try:
                        _atomic_write_text(self.save_host_file, f"{self.host}\n")
                    except OSError:
                        pass
                return resp.status, hdrs, raw
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read()
            finally:
                exc.close()
            msg = err_body.decode("utf-8", errors="replace").strip()
            raise SystemExit(f"HTTP {exc.code} {exc.reason} on {method} {path}: {msg}") from None
        except urllib.error.URLError as exc:
            raise SystemExit(f"Connection to {self.base}{path} failed: {exc.reason}") from None
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            raise SystemExit(f"Request to {self.base}{path} failed: {exc}") from None

    def json_req(
        self,
        method: str,
        path: str,
        params: dict[str, object] | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> dict[str, object]:
        _, _, raw = self.request(method, path, params=params, body=body, content_type=content_type)
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"Malformed JSON response from {self.base}{path}: {exc}") from None
        if not isinstance(parsed, dict):
            raise SystemExit(f"Unexpected non-object JSON response from {self.base}{path}")
        return parsed

    def maybe_keepalive(self, enabled: bool, seconds: int = 360) -> None:
        if not enabled:
            return
        try:
            self.request("POST", "/api/keepalive", {"seconds": seconds})
        except SystemExit:
            pass


def start_keepalive_daemon(cli: ZizhanClient, stop_ev: threading.Event, lease_s: int = 360) -> threading.Thread:
    def worker() -> None:
        cli.maybe_keepalive(True, lease_s)
        while not stop_ev.wait(60.0):
            cli.maybe_keepalive(True, lease_s)

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    return th


def format_status_human(st: dict[str, object]) -> str:
    up_s = _safe_int(st.get("uptime_ms"), 0) // 1000
    lid_v = _safe_int(st.get("lid_closed"), -1)
    lid_s = {0: "open", 1: "closed"}.get(lid_v, "unknown")
    ovr_v = _safe_int(st.get("hall_override"), -1)
    ovr_s = {-1: "auto", 0: "forced-open", 1: "forced-closed"}.get(ovr_v, str(ovr_v))
    view_v = _safe_int(st.get("outer_active_view"), 0)
    view_s = {0: "off", 1: "clock", 2: "desktop-2:1", 3: "desktop-1:1"}.get(view_v, str(view_v))
    hot_v = _safe_int(st.get("hot_ui_state"), 0)
    hot_s = {0: "stock(/pong/libpong-ui18.dylib)", 1: "confirmed(hot-ui)", 2: "trial(5s-pending)"}.get(
        hot_v, str(hot_v)
    )
    soc_raw = st.get("batt_soc_pct")
    chg_raw = st.get("batt_charging")
    if isinstance(soc_raw, int) and soc_raw > 100:
        batt_str = f"{soc_raw} mAh  {st.get('batt_mv')} mV  {st.get('batt_ma')} mA  samples={chg_raw}"
    else:
        batt_str = f"{soc_raw}%  {st.get('batt_mv')} mV  {st.get('batt_ma')} mA  charging={chg_raw}"
    return "\n".join(
        [
            f"Uptime:        {up_s}s  (klog={st.get('klog_total_bytes')} B, pmsg={st.get('pmsg_bytes')} B)",
            f"Watchdog:      rem={st.get('autoreset_rem_s')}s  pings={st.get('autoreset_pings')}",
            f"Battery:       {batt_str}",
            f"Panels:        lid={lid_s} (hall={ovr_s})  outer={view_s} ({st.get('outer_w')}x{st.get('outer_h')})  "
            f"inner_pwr={st.get('inner_display_pwr')} zc_tag={st.get('zc_flipped_tag')} ({st.get('inner_w')}x{st.get('inner_h')})",
            f"Thermal:       cpu={st.get('cpu_thermal_lvl')}  gpu={st.get('gpu_thermal_lvl')}  user_present={st.get('user_present')}",
            f"Hot-UI:        {hot_s}  sb_execs={st.get('hot_ui_sb_execs')}  rollbacks={st.get('hot_ui_rollbacks')}",
        ]
    )


def compile_local_ui_dylib(src: Path) -> Path:
    out_dir = src / "work/hot-ui-build"
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / "libpong-ui.dylib"
    sdk = subprocess.check_output(
        ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True, timeout=15
    ).strip()
    cmd = [
        "xcrun",
        "--sdk",
        "iphoneos",
        "clang",
        "-target",
        "arm64-apple-ios18.0",
        "-isysroot",
        sdk,
        "-Os",
        "-fblocks",
        "-dynamiclib",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-Wl,-no_fixup_chains",
        "-install_name",
        "/pong/libpong-ui18.dylib",
        "-framework",
        "CoreFoundation",
        "-framework",
        "CoreGraphics",
        "-lobjc",
        str(REPO / "userland/ui_compat18.c"),
        str(REPO / "userland/settings_compat18.c"),
        str(REPO / "userland/boot_snapshot18.c"),
        str(REPO / "userland/touch.c"),
        "-o",
        str(dst),
    ]
    subprocess.run(cmd, check=True, timeout=120)
    subprocess.run(["codesign", "--force", "--sign", "-", "--pagesize", "4096", str(dst)], check=True, timeout=30)
    return dst


def _load_sibling_module(script_name: str):
    path = Path(__file__).resolve().parent / script_name
    spec = importlib.util.spec_from_file_location(script_name.replace("-", "_").replace(".py", ""), path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def fetch_klog_bytes(cli: ZizhanClient, tail_bytes: int = 2 * 1024 * 1024) -> bytes:
    st = cli.json_req("GET", "/api/status")
    total = int(st.get("klog_total_bytes", 0))
    since = max(0, total - tail_bytes) if tail_bytes > 0 and total > tail_bytes else 0
    chunks: list[bytes] = []
    got = 0
    for _ in range(256):
        _, hdrs, raw = cli.request("GET", "/api/klog", {"since": since, "zone": 0, "max": 65536})
        if raw:
            chunks.append(raw)
            got += len(raw)
        next_seq = _safe_int(hdrs.get("x-zizhan-next-seq"), since + len(raw))
        total_seq = _safe_int(hdrs.get("x-zizhan-total-seq"), next_seq)
        if next_seq <= since or next_seq >= total_seq or (tail_bytes > 0 and got >= tail_bytes):
            break
        since = next_seq
    return b"".join(chunks)


def _derive_safari_sync_guard(klog_text: str) -> dict[str, object]:
    """Phase 99A Safari sync guard telemetry, reusing `zizhan-telemetry-snap.py` (single definition).

    A telemetry failure never aborts health/triage: it degrades to `{"status": "ERROR", "error": ...}`.
    """
    try:
        snap = _load_sibling_module("zizhan-telemetry-snap.py")
        return snap._derive_safari_sync_guard_summary(klog_text)
    except Exception as exc:  # noqa: BLE001 - telemetry must not abort a health report
        return {"status": "ERROR", "error": repr(exc)}


def _guard_telemetry_from_doctor(doc: dict[str, object], klog_text: str) -> dict[str, object]:
    """`compositor_stall` / `gpu_window_slots` (doctor verbatim) + `safari_sync_guard` for one klog."""
    stall = doc.get("compositor_stall")
    slots = doc.get("gpu_window_slots")
    return {
        "compositor_stall": stall if isinstance(stall, dict) else {"status": "UNAVAILABLE", "detected": False, "gate_failed": False},
        "gpu_window_slots": slots if isinstance(slots, dict) else {"status": "UNAVAILABLE", "maps_status": "ABSENT"},
        "safari_sync_guard": _derive_safari_sync_guard(klog_text),
    }


def _live_probe_note(gws: Any) -> str:
    """Host Task #32: `live_probe=<maps_diagnosis> (Maps live_peak=<N> MiB)` for observed v65 LiveWindow logs, else `""`."""
    lwp = gws.get("live_window_probe") if isinstance(gws, dict) else None
    if not isinstance(lwp, dict) or not lwp.get("observed"):
        return ""
    note = f"live_probe={lwp.get('maps_diagnosis') or 'UNOBSERVED'}"
    maps = (lwp.get("clients") or {}).get("Maps")
    live_peak = maps.get("live_peak_mib") if isinstance(maps, dict) else None
    if live_peak is not None:
        note += f" (Maps live_peak={live_peak} MiB)"
    return note


def format_guard_telemetry_lines(rep: dict[str, object]) -> list[str]:
    """Concise `compositor_stall` / `DU-176 Maps window` / `safari_sync_guard` summary lines (aligned label width)."""
    lines: list[str] = []
    cs = rep.get("compositor_stall")
    if isinstance(cs, dict):
        if cs.get("detected"):
            lines.append(
                f"Compositor:    stall={cs.get('max_streak_frames')} frames "
                f"({cs.get('start_frame')}->{cs.get('end_frame')}) gate_failed={bool(cs.get('gate_failed'))}"
            )
        else:
            lines.append(f"Compositor:    stall=none samples={cs.get('samples', 0)} gate_failed={bool(cs.get('gate_failed'))}")
    gw = rep.get("gpu_window_slots")
    if isinstance(gw, dict):
        lines.append(
            f"DU-176 Maps:   {gw.get('maps_status', 'ABSENT')} window={gw.get('maps_window_mib')} MiB"
            + (f" {_note}" if (_note := _live_probe_note(gw)) else "")
        )
    sg = rep.get("safari_sync_guard")
    if isinstance(sg, dict):
        if sg.get("status") == "ERROR":
            lines.append(f"Safari guard:  ERROR ({sg.get('error')})")
        else:
            lines.append(
                f"Safari guard:  {sg.get('status', 'ABSENT')} slots={len(sg.get('installed_slots') or [])} "
                f"error3={sg.get('error3_count', 0)}"
            )
    return lines


def build_health_report(
    status: dict[str, object],
    klog_bytes: bytes,
    label: str = "live-health",
    *,
    strict_compositor_stall: bool = False,
) -> dict[str, object]:
    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    triage_mod = _load_sibling_module("zizhan-crash-triage.py")
    doc = doctor_mod.analyze_klog(klog_bytes, label=label, strict_compositor_stall=strict_compositor_stall)
    klog_text = klog_bytes.decode("latin-1", errors="replace")
    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name=label)
    sym = triage_mod.AdaptiveSymbolizer(None)
    triage = triage_mod.triage_records(raw_crashes, sym)
    cards = triage.get("crashes") or triage.get("cards") or []
    redlines = doc.get("redlines", {})
    wifi_info = doc.get("wifi", {}) if isinstance(doc.get("wifi"), dict) else {}
    breakdown = (
        redlines.get("daemon_crash_breakdown", {})
        if isinstance(redlines, dict) and isinstance(redlines.get("daemon_crash_breakdown"), dict)
        else {}
    )
    verdict = str(doc.get("overall_verdict") or doc.get("verdict") or "UNKNOWN")
    telemetry_bg_crash_count = sum(1 for c in cards if c.get("category") == "TELEMETRY_BG_CRASH")
    blocking_crash_count = len(cards) - telemetry_bg_crash_count
    return {
        "schema": "zizhan-health-v1",
        "verdict": verdict,
        "status": status,
        "klog_bytes": len(klog_bytes),
        "doctor_verdict": verdict,
        "redlines": redlines,
        "daemon_crash_breakdown": breakdown,
        "wifi": wifi_info,
        "dhcp_tier": wifi_info.get("dhcp_tier"),
        "crash_count": len(cards),
        "blocking_crash_count": blocking_crash_count,
        "telemetry_bg_crash_count": telemetry_bg_crash_count,
        "strict_compositor_stall": bool(strict_compositor_stall),
        **_guard_telemetry_from_doctor(doc, klog_text),
        "crashes": [
            {
                "process": c.get("process"),
                "signal": c.get("signal"),
                "category": c.get("category"),
                "triage_family": c.get("triage_family"),
                "summary": c.get("summary"),
                "top_frame": (c.get("frames") or [{}])[0].get("symbol") if c.get("frames") else None,
            }
            for c in cards[:16]
        ],
    }


def format_triage_markdown(rep: dict[str, object], source_name: str = "") -> str:
    """DU-266: Format an offline triage/health summary as clean Markdown."""
    rl = rep.get("redlines") if isinstance(rep.get("redlines"), dict) else {}
    bd = rep.get("daemon_crash_breakdown") if isinstance(rep.get("daemon_crash_breakdown"), dict) else {}
    dhcp_tier = rep.get("dhcp_tier") or "unknown"
    lines = [
        f"# Zizhan Offline Triage Report ({source_name or 'klog'})",
        "",
        "| 指标 | 结果 |",
        "| --- | --- |",
        f"| Verdict | `{rep.get('verdict')}` |",
        f"| Klog bytes | `{rep.get('klog_bytes')} B` |",
        f"| Redline hits | `{rl.get('total_redline_hits', 0)}` |",
        f"| Daemon breakdown | `ui_core={bd.get('ui_core_hits', 0)} telemetry_bg={bd.get('telemetry_bg_hits', 0)}` |",
        f"| Wi-Fi DHCP tier | `{dhcp_tier}` |",
        f"| Crashes parsed | `{rep.get('crash_count', 0)}` |",
    ]
    cs = rep.get("compositor_stall") if isinstance(rep.get("compositor_stall"), dict) else None
    if cs is not None:
        lines.append(
            f"| Compositor stall | `detected={bool(cs.get('detected'))} frames={cs.get('max_streak_frames', 0)} "
            f"gate_failed={bool(cs.get('gate_failed'))}` |"
        )
    gw = rep.get("gpu_window_slots") if isinstance(rep.get("gpu_window_slots"), dict) else None
    if gw is not None:
        lines.append(f"| DU-176 Maps window | `{gw.get('maps_status', 'ABSENT')} ({gw.get('maps_window_mib')} MiB)` |")
        if _note := _live_probe_note(gw):
            lines.append(f"| DU-176 Maps live probe | `{_note}` |")
    sg = rep.get("safari_sync_guard") if isinstance(rep.get("safari_sync_guard"), dict) else None
    if sg is not None:
        lines.append(
            f"| Safari sync guard | `{sg.get('status', 'ABSENT')} error3={sg.get('error3_count', 0)}` |"
        )
    lines.append("")
    crashes = rep.get("crashes") if isinstance(rep.get("crashes"), list) else []
    if crashes:
        lines.append("## Crashes")
        for c in crashes:
            lines.append(
                f"- `[{c.get('category')}]` **{c.get('process')}** (`{c.get('signal')}`): "
                f"{c.get('top_frame') or c.get('summary') or '?'}"
            )
    return "\n".join(lines) + "\n"


def daemon_split_line(ui_hits: int, tb_hits: int, blocking_crash_count: object = 0) -> str:
    """`Daemon split:` line. The prefix is a stable contract (wave scripts regex it); only the suffix is semantic.

    `(non-blocking)` is printed only when nothing blocks (no ui_core hit, no blocking crash card); otherwise
    `(blocking=N)` so a foreground crash can never be mislabelled as harmless.
    """
    blocking = _safe_int(blocking_crash_count, 0)
    suffix = " (non-blocking)" if ui_hits == 0 and blocking == 0 else f" (blocking={blocking})"
    return f"Daemon split:  ui_core={ui_hits} telemetry_bg={tb_hits}{suffix}"


def format_health_human(rep: dict[str, object]) -> str:
    st = rep.get("status") if isinstance(rep.get("status"), dict) else {}
    bd = rep.get("daemon_crash_breakdown") if isinstance(rep.get("daemon_crash_breakdown"), dict) else {}
    tb_hits = int(bd.get("telemetry_bg_hits") or 0)
    ui_hits = int(bd.get("ui_core_hits") or 0)
    lines = [
        f"=== Zizhan Health Report (verdict={rep.get('verdict')}) ===",
        format_status_human(st),
        f"Klog bytes:    {rep.get('klog_bytes')} B",
        f"Crashes:       {rep.get('crash_count')}",
    ]
    if tb_hits > 0 or ui_hits > 0:
        lines.append(daemon_split_line(ui_hits, tb_hits, rep.get("blocking_crash_count")))
    lines.extend(format_guard_telemetry_lines(rep))
    crashes = rep.get("crashes") if isinstance(rep.get("crashes"), list) else []
    for c in crashes:
        lines.append(
            f"  - [{c.get('category')}] {c.get('process')} ({c.get('signal')}): "
            f"{c.get('top_frame') or c.get('summary') or '?'}"
        )
    return "\n".join(lines)


def _installer_http(
    host: str,
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> tuple[int, str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    hdrs = {"Connection": "close"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(f"http://{host}:{port}{path}", data=body, headers=hdrs, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            err_raw = exc.read()
        finally:
            exc.close()
        return int(exc.code), err_raw.decode("utf-8", errors="replace")
    except (OSError, http.client.HTTPException) as exc:
        return 0, str(exc)


def cmd_installer_status(cli: ZizhanClient, args: argparse.Namespace) -> int:
    code, raw = _installer_http(cli.host, args.installer_port, "GET", "/status", timeout=8.0)
    if code != 200:
        print(f"ERROR: ZizhanInstaller :{args.installer_port} /status returned http={code}: {raw[:160]}", file=sys.stderr)
        return 2
    try:
        data = json.loads(raw)
    except ValueError:
        data = {"ok": False, "raw": raw}
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        q_raw = data.get("queued_ipas") if isinstance(data, dict) else []
        inst_raw = data.get("installed") if isinstance(data, dict) else []
        q = q_raw if isinstance(q_raw, list) else []
        inst = inst_raw if isinstance(inst_raw, list) else []
        busy = data.get("busy", False) if isinstance(data, dict) else False
        print(f"ZizhanInstaller :{args.installer_port}  busy={busy}  queued_ipas={len(q)}  installed={len(inst)}")
    return 0


def aggregate_wave_summaries(root_dir: Path) -> dict[str, object]:
    """DU-322: Aggregate offline Wave A/B/C/soak summary.json & triage.json into one report."""
    waves: list[dict[str, object]] = []
    if root_dir.is_dir():
        for sp in sorted(root_dir.rglob("summary.json")):
            rel = sp.parent.name
            try:
                doc = json.loads(sp.read_text(encoding="utf-8", errors="replace"))
            except (ValueError, OSError):
                waves.append({
                    "wave": rel,
                    "verdict": "CORRUPT",
                    "steps": 0,
                    "klog_bytes": 0,
                    "redlines": 0,
                    "crashes": 0,
                    "gfxprobe_all_ok": None,
                    "fullsmoke": "-",
                    "non_fatal_boot_dhcp_only": False,
                    "mps_assert_abort_count": 0,
                })
                continue
            if not isinstance(doc, dict):
                waves.append({
                    "wave": rel,
                    "verdict": "CORRUPT",
                    "steps": 0,
                    "klog_bytes": 0,
                    "redlines": 0,
                    "crashes": 0,
                    "gfxprobe_all_ok": None,
                    "fullsmoke": "-",
                    "non_fatal_boot_dhcp_only": False,
                    "mps_assert_abort_count": 0,
                })
                continue
            verdict = str(doc.get("triage_verdict") or doc.get("verdict") or "UNKNOWN")
            tp = sp.parent / "triage.json"
            dp = sp.parent / "doctor.json"
            vp = sp.parent / "verify-wave.json"
            redlines = 0
            crashes = 0
            gfxprobe_all_ok: bool | None = None
            fullsmoke_str = "-"
            non_fatal_dhcp_only = False
            mps_aborts = 0
            if vp.is_file():
                try:
                    vdoc = json.loads(vp.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(vdoc, dict):
                        verdict = str(vdoc.get("verdict") or verdict)
                        redlines = int(vdoc.get("redline_hits") or 0)
                        non_fatal_dhcp_only = bool(vdoc.get("non_fatal_boot_dhcp_only"))
                        ga = vdoc.get("gpu_surface_anomalies")
                        if isinstance(ga, dict):
                            mps_aborts = int(ga.get("mps_assert_abort_count") or 0)
                        pr = vdoc.get("probes")
                        if isinstance(pr, dict):
                            gc = pr.get("gfxprobe_checks")
                            if isinstance(gc, dict) and "all_ok" in gc:
                                gfxprobe_all_ok = bool(gc.get("all_ok"))
                            fs = pr.get("fullsmoke_summary")
                            if isinstance(fs, dict) and fs.get("total"):
                                fullsmoke_str = f"{fs.get('passed', 0)}/{fs.get('total', 0)}"
                    else:
                        verdict = "CORRUPT"
                except (ValueError, OSError):
                    verdict = "CORRUPT"
            elif tp.is_file():
                try:
                    tdoc = json.loads(tp.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(tdoc, dict):
                        verdict = str(tdoc.get("verdict") or verdict)
                        rl = tdoc.get("redlines")
                        if isinstance(rl, dict):
                            redlines = int(rl.get("total_redline_hits") or 0)
                        crashes = int(tdoc.get("crash_count") or 0)
                    else:
                        verdict = "CORRUPT"
                except (ValueError, OSError):
                    verdict = "CORRUPT"
            elif dp.is_file():
                try:
                    ddoc = json.loads(dp.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(ddoc, dict):
                        verdict = str(ddoc.get("overall_verdict") or ddoc.get("verdict") or verdict)
                        rl = ddoc.get("redlines")
                        if isinstance(rl, dict):
                            redlines = int(rl.get("total_redline_hits") or 0)
                    else:
                        verdict = "CORRUPT"
                except (ValueError, OSError):
                    verdict = "CORRUPT"
            steps = doc.get("steps")
            step_count = len(steps) if isinstance(steps, dict) else 0
            waves.append(
                {
                    "wave": rel,
                    "verdict": verdict,
                    "steps": step_count,
                    "klog_bytes": int(doc.get("klog_bytes") or 0),
                    "redlines": redlines,
                    "crashes": crashes,
                    "gfxprobe_all_ok": gfxprobe_all_ok,
                    "fullsmoke": fullsmoke_str,
                    "non_fatal_boot_dhcp_only": non_fatal_dhcp_only,
                    "mps_assert_abort_count": mps_aborts,
                }
            )
    pass_count = sum(1 for w in waves if w["verdict"] == "PASS")
    return {
        "schema": "zizhan-waves-report-v1",
        "wave_count": len(waves),
        "pass_count": pass_count,
        "overall_verdict": "PASS" if waves and pass_count == len(waves) else ("EMPTY" if not waves else "MIXED"),
        "waves": waves,
    }


def format_waves_markdown_zh(rep: dict[str, object]) -> str:
    lines = [
        "# Zizhan 实机分波验收汇总报告",
        "",
        f"- 总波次：`{rep.get('wave_count', 0)}`（通过 `{rep.get('pass_count', 0)}` / 总体 `{rep.get('overall_verdict')}`）",
        "",
        "| 波次目录 | 结论 | 步骤数 | Klog 字节 | 红线命中 | 崩溃数 | gfxprobe | fullsmoke | 备注 |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- | --- | --- |",
    ]
    for w in rep.get("waves", []):
        if isinstance(w, dict):
            gp = w.get("gfxprobe_all_ok")
            gp_s = "PASS" if gp is True else ("FAIL" if gp is False else "-")
            notes: list[str] = []
            if w.get("non_fatal_boot_dhcp_only"):
                notes.append("仅启动DHCP慢恢复")
            if int(w.get("mps_assert_abort_count") or 0) > 0:
                notes.append(f"MPS断言={w.get('mps_assert_abort_count')}")
            note_s = "; ".join(notes) if notes else "-"
            lines.append(
                f"| `{w.get('wave')}` | `{w.get('verdict')}` | {w.get('steps')} "
                f"| {w.get('klog_bytes')} | {w.get('redlines')} | {w.get('crashes')} "
                f"| {gp_s} | {w.get('fullsmoke', '-')} | {note_s} |"
            )
    lines.append("")
    return "\n".join(lines)


def _extract_wave_probes(klog_text: str) -> dict[str, object]:
    """DU-445/DU-481: Extract ZIZHAN_COMPAT_GFXPROBE JSON, Photos GPU slot size, Camera video,
    MIInstallerClient install counts, and short voluntary exit(0) processes (e.g. anti-tamper)."""
    gfxprobe: dict[str, object] | None = None
    fullsmoke: dict[str, object] | None = None
    photos_slots: list[dict[str, object]] = []
    cam_video_saved = 0
    mi_ok: list[str] = []
    mi_fail: list[str] = []
    voluntary_exit0: list[dict[str, object]] = []
    e3_notify_ok_ids: list[str] = []
    e3_notify_presented_ids: list[str] = []
    outer_fold_power_pass_count = 0
    outer_fold_close_pass_count = 0
    cam_sweep_pass_count = 0
    cam_lens_switch_count = 0
    unlock_accepted_count = 0
    open_url_dispatched_count = 0
    re_mi = re.compile(r"MIInstallerClient\s+bundle=(\S+)\s+ok=(\d)")
    re_exit0 = re.compile(
        r"UIKitApplication:([^\[\s]+)\[[^\]]+\][^\n]*exited due to exit\(0\),\s*ran for\s*(\d+)ms"
    )
    re_e3_notify = re.compile(
        r"(?:ZIZHAN_COMPAT_NOTIFY:\s+OK|ZIZHAN_COMPAT_AUTO:\s+notify_added)\b[^\n]*?\bid=([^\s]+)"
    )
    re_e3_presented = re.compile(r"ZIZHAN_COMPAT_AUTO:\s+notify_will_present\b[^\n]*?\bid=([^\s]+)")
    for line in klog_text.splitlines():
        if "ZIZHAN_COMPAT_GFXPROBE:" in line:
            raw = line.split("ZIZHAN_COMPAT_GFXPROBE:", 1)[1].strip()
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    gfxprobe = parsed
            except json.JSONDecodeError:
                pass
        if "ZIZHAN_COMPAT_FULLSMOKE:" in line:
            raw_fs = line.split("ZIZHAN_COMPAT_FULLSMOKE:", 1)[1].strip()
            try:
                parsed_fs = json.loads(raw_fs)
                if isinstance(parsed_fs, dict):
                    fullsmoke = parsed_fs
            except json.JSONDecodeError:
                pass
        if ("Photos" in line or "MobileSlideShow" in line) and "slot " in line and "MiB" in line:
            m_slot = re.search(r"slot\s+(\d+)", line)
            m_mib = re.search(r"(\d+)\s*MiB", line)
            if m_slot and m_mib:
                photos_slots.append({"slot": int(m_slot.group(1)), "mib": int(m_mib.group(1))})
        if "ZIZHAN_STOCK_CAMERA: VIDEO saved" in line:
            cam_video_saved += 1
        m_mi = re_mi.search(line)
        if m_mi:
            bid, ok_flag = m_mi.group(1), m_mi.group(2)
            if ok_flag == "1":
                mi_ok.append(bid)
            else:
                mi_fail.append(bid)
        m_ex = re_exit0.search(line)
        if m_ex:
            ran_ms = int(m_ex.group(2))
            if ran_ms < 2000:
                voluntary_exit0.append({"bundle_id": m_ex.group(1), "ran_ms": ran_ms})
        m_en = re_e3_notify.search(line)
        if m_en:
            e3_notify_ok_ids.append(m_en.group(1))
        m_ep = re_e3_presented.search(line)
        if m_ep:
            e3_notify_presented_ids.append(m_ep.group(1))
        if "ZIZHAN_OUTER_POWER: PASS" in line:
            outer_fold_power_pass_count += 1
            if "reason=fold-close" in line:
                outer_fold_close_pass_count += 1
        if "ZIZHAN_COMPAT_AUTO: camera_sweep" in line and "pass=1" in line:
            cam_sweep_pass_count += 1
        if "ZIZHAN_COMPAT_AUTO: camera_lens" in line:
            cam_lens_switch_count += 1
        if "Pong UI18: native home request accepted=1" in line or "Pong UI18: main queue wake completed" in line:
            unlock_accepted_count += 1
        if "Pong UI18: open url" in line or "ZIZHAN_COMPAT_AUTO:" in line:
            open_url_dispatched_count += 1
    gfxprobe_checks: dict[str, object] | None = None
    if isinstance(gfxprobe, dict):
        arch_name = str(gfxprobe.get("mtl_arch_name") or "").strip()
        arch_valid = bool(arch_name) and arch_name.lower() != "unknown"
        workset_b = int(gfxprobe.get("mtl_workset_bytes") or 0)
        workset_ok = workset_b >= (256 * 1024 * 1024)
        iosurf_ok = bool(gfxprobe.get("iosurface_21504x1_l008") is True)
        failed: list[str] = []
        if not arch_valid:
            failed.append(f"mtl_arch_name={arch_name or 'empty'}")
        if not workset_ok:
            failed.append(f"mtl_workset_bytes={workset_b}")
        if not iosurf_ok:
            failed.append("iosurface_21504x1_l008=false")
        max_buf_ok: bool | None = None
        if "mtl_max_buf_bytes" in gfxprobe:
            mb = int(gfxprobe.get("mtl_max_buf_bytes") or 0)
            max_buf_ok = mb >= (256 * 1024 * 1024)
            if not max_buf_ok:
                failed.append(f"mtl_max_buf_bytes={mb}")
        has_uma_ok: bool | None = None
        if "mtl_has_uma" in gfxprobe:
            has_uma_ok = bool(gfxprobe.get("mtl_has_uma") is True)
            if not has_uma_ok:
                failed.append("mtl_has_uma=false")
        tg_mem_ok: bool | None = None
        if "mtl_tg_mem_bytes" in gfxprobe:
            tg = int(gfxprobe.get("mtl_tg_mem_bytes") or 0)
            tg_mem_ok = tg >= 16384
            if not tg_mem_ok:
                failed.append(f"mtl_tg_mem_bytes={tg}")
        gfxprobe_checks = {
            "mtl_arch_valid": arch_valid,
            "mtl_workset_ok": workset_ok,
            "iosurface_1d_ok": iosurf_ok,
            "mtl_max_buf_ok": max_buf_ok,
            "mtl_has_uma_ok": has_uma_ok,
            "mtl_tg_mem_ok": tg_mem_ok,
            "all_ok": len(failed) == 0,
            "failed_checks": failed,
        }
    fullsmoke_summary: dict[str, object] | None = None
    if isinstance(fullsmoke, dict):
        src_checks = fullsmoke.get("checks") if isinstance(fullsmoke.get("checks"), dict) else fullsmoke
        bool_items = {k: v for k, v in src_checks.items() if isinstance(v, bool)}
        fullsmoke_summary = {
            "passed": sum(1 for v in bool_items.values() if v),
            "total": len(bool_items),
            "failed_keys": sorted(k for k, v in bool_items.items() if not v),
        }
    return {
        "gfxprobe": gfxprobe,
        "gfxprobe_checks": gfxprobe_checks,
        "fullsmoke": fullsmoke,
        "fullsmoke_summary": fullsmoke_summary,
        "photos_gpu_slots": photos_slots,
        "camera_videos_saved": cam_video_saved,
        "mi_install_ok_count": len(mi_ok),
        "mi_install_ok_bundles": mi_ok,
        "mi_install_fail_count": len(mi_fail),
        "mi_install_fail_bundles": mi_fail,
        "voluntary_exit0_procs": voluntary_exit0,
        "e3_notify_ok_ids": e3_notify_ok_ids,
        "e3_notify_presented_ids": e3_notify_presented_ids,
        "outer_fold_power_pass_count": outer_fold_power_pass_count,
        "outer_fold_close_pass_count": outer_fold_close_pass_count,
        "cam_sweep_pass_count": cam_sweep_pass_count,
        "cam_lens_switch_count": cam_lens_switch_count,
        "unlock_accepted_count": unlock_accepted_count,
        "open_url_dispatched_count": open_url_dispatched_count,
    }


def scale_touch_coords(x: int, y: int, from_shot_scale: int = 1) -> tuple[int, int]:
    """DU-713: Convert screenshot pixel coords (taken with `shot --scale N`) into physical panel touch coords."""
    if from_shot_scale < 1 or from_shot_scale > 8:
        raise ValueError(f"from_shot_scale must be 1..8, got {from_shot_scale}")
    return int(x) * int(from_shot_scale), int(y) * int(from_shot_scale)


def verify_wave_dir(
    wave_dir: Path, *, allow_boot_dhcp_warn: bool = False, strict_compositor_stall: bool = False
) -> dict[str, object]:
    """DU-418/DU-445: One-shot offline verification of one wave output dir (klog + triage + probes + screenshots)."""
    klog_p = wave_dir / "klog.txt"
    shots_dir = wave_dir / "shots"
    shots: list[dict[str, object]] = []
    valid_shots = 0
    hash_groups: dict[str, list[str]] = {}
    tiny_shots: list[str] = []
    if shots_dir.is_dir():
        shot_files = sorted(
            p for p in shots_dir.iterdir()
            if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg")
        )
        for sp in shot_files:
            raw_sp = sp.read_bytes()
            sz = len(raw_sp)
            hdr = raw_sp[:16] if sz >= 16 else b""
            is_img = hdr.startswith(b"\x89PNG\r\n\x1a\n") or hdr.startswith(b"\xff\xd8\xff")
            sha16 = hashlib.sha256(raw_sp).hexdigest()[:16] if sz > 0 else ""
            if is_img and sz >= 1024:
                valid_shots += 1
                hash_groups.setdefault(sha16, []).append(sp.name)
                if sz < 8192:
                    tiny_shots.append(sp.name)
            shots.append({"name": sp.name, "bytes": sz, "valid_image": is_img, "sha16": sha16})
    duplicate_shot_groups = [names for names in hash_groups.values() if len(names) > 1]
    klog_doc: dict[str, object] = {}
    guard_telemetry: dict[str, object] = {}
    probes: dict[str, object] = {"gfxprobe": None, "photos_gpu_slots": [], "camera_videos_saved": 0}
    if klog_p.is_file() and klog_p.stat().st_size > 0:
        raw_bytes = klog_p.read_bytes()
        doc_mod = _load_sibling_module("zizhan-klog-doctor.py")
        klog_doc = doc_mod.analyze_klog(
            raw_bytes, label=wave_dir.name, strict_compositor_stall=strict_compositor_stall
        )
        guard_telemetry = _guard_telemetry_from_doctor(klog_doc, raw_bytes.decode("latin-1", errors="replace"))
        probes = _extract_wave_probes(raw_bytes.decode("utf-8", errors="replace"))
    redline_obj = (klog_doc.get("redlines") or {}) if isinstance(klog_doc, dict) else {}
    redlines = int(redline_obj.get("total_redline_hits") or 0)
    raw_cats = redline_obj.get("categories") if isinstance(redline_obj, dict) else {}
    redline_categories: dict[str, int] = {}
    if isinstance(raw_cats, dict):
        for cname, cinfo in raw_cats.items():
            cnt = int(cinfo.get("count") or 0) if isinstance(cinfo, dict) else 0
            if cnt > 0:
                redline_categories[str(cname)] = cnt
    wifi_obj = (klog_doc.get("wifi") or {}) if isinstance(klog_doc, dict) else {}
    dhcp_recovered = int(wifi_obj.get("dhcp_ack_after_ms") or 0) > 0
    non_fatal_boot_dhcp_only = (
        redlines > 0
        and list(redline_categories.keys()) == ["wifi_dhcp_stall"]
        and dhcp_recovered
        and int(wifi_obj.get("dhcp_runtime_lost_discover_links") or 0) == 0
    )
    wifi_dhcp_health = {
        "boot_only_lost_discover": bool(wifi_obj.get("dhcp_boot_only_lost_discover")),
        "runtime_lost_discover_links": int(wifi_obj.get("dhcp_runtime_lost_discover_links") or 0),
        "summary_repeat_lines": int(wifi_obj.get("dhcp_summary_repeat_lines") or 0),
        "ack_after_ms": wifi_obj.get("dhcp_ack_after_ms"),
    }
    gpu_bo_pool = klog_doc.get("gpu_bo_pool") if isinstance(klog_doc, dict) else None
    slpi_vrr_obj = klog_doc.get("slpi_vrr") if isinstance(klog_doc, dict) else {}
    vrr_health = {
        "enabled": bool(slpi_vrr_obj.get("vrr_enabled")) if isinstance(slpi_vrr_obj, dict) else False,
        "target_events": int(slpi_vrr_obj.get("vrr_target_events") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
        "to60_max": int(slpi_vrr_obj.get("vrr_to60_max") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
        "to120_max": int(slpi_vrr_obj.get("vrr_to120_max") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
        "skips_max": int(slpi_vrr_obj.get("vrr_skips_max") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
        "errors": int(slpi_vrr_obj.get("vrr_errors") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
    }
    sensors40_health = {
        "hid_gyro_opened": bool(slpi_vrr_obj.get("hid_gyro_opened")) if isinstance(slpi_vrr_obj, dict) else False,
        "hid_compass_opened": bool(slpi_vrr_obj.get("hid_compass_opened")) if isinstance(slpi_vrr_obj, dict) else False,
        "hid_compass_typed_mode": bool(slpi_vrr_obj.get("hid_compass_typed_mode")) if isinstance(slpi_vrr_obj, dict) else False,
        "acc_max": int(slpi_vrr_obj.get("coremotion_acc_max") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
        "gyr_max": int(slpi_vrr_obj.get("coremotion_gyr_max") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
        "mag_max": int(slpi_vrr_obj.get("coremotion_mag_max") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
        "dm_max": int(slpi_vrr_obj.get("coremotion_dm_max") or 0) if isinstance(slpi_vrr_obj, dict) else 0,
        "post_resumed": bool(slpi_vrr_obj.get("coremotion_post_resumed")) if isinstance(slpi_vrr_obj, dict) else False,
    }
    anomalies = klog_doc.get("gpu_surface_anomalies") if isinstance(klog_doc, dict) else {}
    camera_imx766 = klog_doc.get("camera_imx766") if isinstance(klog_doc, dict) else {}
    outer_native = klog_doc.get("outer_native") if isinstance(klog_doc, dict) else {}
    defaulton_profile_audit = klog_doc.get("defaulton_profile_audit") if isinstance(klog_doc, dict) else {}
    sleep_obj = klog_doc.get("sleep") if isinstance(klog_doc, dict) else {}
    sleep_health = {
        "wake_count": int(sleep_obj.get("wake_count") or 0) if isinstance(sleep_obj, dict) else 0,
        "sleep_sync_boost_count": int(sleep_obj.get("sleep_sync_boost_count") or 0) if isinstance(sleep_obj, dict) else 0,
        "sleep_trans_count": int(sleep_obj.get("sleep_trans_count") or 0) if isinstance(sleep_obj, dict) else 0,
        "sleep_trans_max_s": float(sleep_obj.get("sleep_trans_max_s") or 0.0) if isinstance(sleep_obj, dict) else 0.0,
        "sleep_trans_over_5s": int(sleep_obj.get("sleep_trans_over_5s") or 0) if isinstance(sleep_obj, dict) else 0,
        "sleep_trans_unfinished": int(sleep_obj.get("sleep_trans_unfinished") or 0) if isinstance(sleep_obj, dict) else 0,
        "sleep_aborted_count": int(sleep_obj.get("sleep_aborted_count") or 0) if isinstance(sleep_obj, dict) else 0,
        "pmrd_hang": sleep_obj.get("pmrd_hang") if isinstance(sleep_obj, dict) else None,
        "pmrd_slow_events": list(sleep_obj.get("pmrd_slow_events") or []) if isinstance(sleep_obj, dict) else [],
    }
    soak60_summary: dict[str, object] | None = None
    soak_p = wave_dir / "soak60-checkpoint.json"
    if soak_p.is_file():
        try:
            sdoc = json.loads(soak_p.read_text(encoding="utf-8", errors="replace"))
            if isinstance(sdoc, dict) and isinstance(sdoc.get("series"), list):
                ser = sdoc["series"]
                mvs = [int(x["batt_mv"]) for x in ser if isinstance(x, dict) and isinstance(x.get("batt_mv"), (int, float))]
                clvls = [int(x["cpu_thermal_lvl"]) for x in ser if isinstance(x, dict) and isinstance(x.get("cpu_thermal_lvl"), (int, float))]
                glvls = [int(x["gpu_thermal_lvl"]) for x in ser if isinstance(x, dict) and isinstance(x.get("gpu_thermal_lvl"), (int, float))]
                soak60_summary = {
                    "rounds_completed": int(sdoc.get("rounds_completed") or len(ser)),
                    "rounds_target": int(sdoc.get("rounds_target") or 12),
                    "batt_mv_delta": (mvs[-1] - mvs[0]) if len(mvs) >= 2 else 0,
                    "max_cpu_thermal_lvl": max(clvls) if clvls else 0,
                    "max_gpu_thermal_lvl": max(glvls) if glvls else 0,
                }
        except (ValueError, OSError):
            pass
    if not klog_p.is_file():
        verdict = "NO_KLOG"
    elif klog_doc.get("overall_verdict") == "PASS" and redlines == 0:
        verdict = "PASS"
    elif allow_boot_dhcp_warn and non_fatal_boot_dhcp_only:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "FAIL"
    warnings = list(klog_doc.get("warnings") or []) if isinstance(klog_doc, dict) else []
    gchk = probes.get("gfxprobe_checks") if isinstance(probes, dict) else None
    if isinstance(gchk, dict) and not gchk.get("all_ok"):
        warnings.append("gfxprobe_failed:" + ",".join(str(x) for x in (gchk.get("failed_checks") or [])))
    if (
        valid_shots >= 2
        and isinstance(probes, dict)
        and int(probes.get("unlock_accepted_count") or 0) == 0
        and int(probes.get("cam_sweep_pass_count") or 0) == 0
        and len(probes.get("e3_notify_presented_ids") or []) == 0
    ):
        warnings.append("no_unlock_observed_in_klog")
    out_rep: dict[str, object] = {
        "schema": "zizhan-verify-wave-v1",
        "wave": wave_dir.name,
        "verdict": verdict,
        "klog_bytes": klog_p.stat().st_size if klog_p.is_file() else 0,
        "redline_hits": redlines,
        "redline_categories": redline_categories,
        "non_fatal_boot_dhcp_only": non_fatal_boot_dhcp_only,
        "wifi_dhcp_health": wifi_dhcp_health,
        "gpu_surface_anomalies": anomalies or {},
        "gpu_bo_pool": gpu_bo_pool,
        "vrr_health": vrr_health,
        "sensors40_health": sensors40_health,
        "defaulton_profile_audit": defaulton_profile_audit or {},
        "camera_imx766": camera_imx766 or {},
        "outer_native": outer_native or {},
        "sleep_health": sleep_health,
        "strict_compositor_stall": bool(strict_compositor_stall),
        **guard_telemetry,
        "probes": probes,
        "warnings": warnings,
        "shot_count": len(shots),
        "valid_shot_count": valid_shots,
        "duplicate_shot_groups": duplicate_shot_groups,
        "tiny_shots": tiny_shots,
        "shots": shots,
    }
    if soak60_summary is not None:
        out_rep["soak60_summary"] = soak60_summary
    return out_rep


def cmd_verify_wave(args: argparse.Namespace) -> int:
    rep = verify_wave_dir(
        Path(args.dir),
        allow_boot_dhcp_warn=bool(getattr(args, "allow_boot_dhcp_warn", False)),
        strict_compositor_stall=bool(getattr(args, "strict_compositor_stall", False)),
    )
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(
            f"verify-wave {rep['wave']}: verdict={rep['verdict']} klog={rep['klog_bytes']}B "
            f"redlines={rep['redline_hits']} shots={rep['valid_shot_count']}/{rep['shot_count']}"
        )
        for gl in format_guard_telemetry_lines(rep):
            print(gl)
    return 0 if rep["verdict"] in ("PASS", "PASS_WITH_WARNINGS") else 1


def cmd_report_waves(args: argparse.Namespace) -> int:
    root = Path(args.dir)
    rep = aggregate_wave_summaries(root)
    md = format_waves_markdown_zh(rep)
    if getattr(args, "md", ""):
        mp = Path(args.md)
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(md, encoding="utf-8")
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(md)
    return 0 if rep.get("overall_verdict") == "PASS" else 1


def cmd_triage(args: argparse.Namespace) -> int:
    kp = Path(args.klog)
    if not kp.is_file():
        print(f"ERROR: klog not found: {kp}", file=sys.stderr)
        return 2
    raw = kp.read_bytes()
    rep = build_health_report(
        {"offline": True, "source": kp.name},
        raw,
        label=args.label or kp.stem,
        strict_compositor_stall=bool(getattr(args, "strict_compositor_stall", False)),
    )
    if getattr(args, "md", ""):
        md_path = Path(args.md)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(format_triage_markdown(rep, source_name=kp.name), encoding="utf-8")
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(f"=== Zizhan Offline Triage ({kp.name}, verdict={rep.get('verdict')}) ===")
        print(f"Klog bytes:    {rep.get('klog_bytes')} B")
        rl = rep.get("redlines") if isinstance(rep.get("redlines"), dict) else {}
        bd = rep.get("daemon_crash_breakdown") if isinstance(rep.get("daemon_crash_breakdown"), dict) else {}
        print(f"Redline hits:  {rl.get('total_redline_hits', 0)}")
        print(
            f"Daemon split:  ui_core={bd.get('ui_core_hits', 0)} "
            f"telemetry_bg={bd.get('telemetry_bg_hits', 0)}"
        )
        for gl in format_guard_telemetry_lines(rep):
            print(gl)
        print(f"Wi-Fi DHCP:    {rep.get('dhcp_tier') or 'unknown'}")
        cats = rl.get("categories") if isinstance(rl.get("categories"), dict) else {}
        for cname, cinfo in cats.items():
            if isinstance(cinfo, dict) and int(cinfo.get("count", 0)) > 0:
                print(f"  * {cname}: {cinfo.get('count')}")
        print(f"Crashes:       {rep.get('crash_count')}")
        for c in rep.get("crashes", []):
            print(f"  - [{c.get('category')}] {c.get('process')} ({c.get('signal')}): {c.get('top_frame') or c.get('summary') or '?'}")
    return 0 if rep.get("verdict") == "PASS" else 1


_FIRST_PARTY_ALWAYS_REFRESH_PREFIXES = (
    "ZizhanInstaller",
    "ZizhanCompatSuite",
    "ZizhanDemoApp",
)


def should_upload_ipa(
    rname: str,
    local_size: int,
    queued: set[str],
    queued_sizes: dict[str, object] | None,
    force_upload: bool,
) -> tuple[bool, str]:
    """DU-397: Decide whether to PUT an IPA so updated local builds never silently reuse stale copies."""
    if force_upload:
        return True, "force_upload"
    if rname not in queued:
        return True, "not_queued"
    if isinstance(queued_sizes, dict) and rname in queued_sizes:
        try:
            remote_size = int(queued_sizes[rname])  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return True, "invalid_remote_size"
        if remote_size != int(local_size):
            return True, f"size_changed:{remote_size}->{local_size}"
        return False, "size_match"
    # Legacy installer /status without queued_sizes: always refresh our own infra IPAs
    if any(rname.startswith(pref) for pref in _FIRST_PARTY_ALWAYS_REFRESH_PREFIXES):
        return True, "legacy_status_infra_refresh"
    return False, "queued_legacy"


def cmd_install(cli: ZizhanClient, args: argparse.Namespace) -> int:
    cli.maybe_keepalive(not args.no_keepalive)
    if not args.no_launch:
        cli.json_req("POST", "/api/open", {"target": "bundle:com.zizhan.installer"})
        if args.launch_wait > 0:
            time.sleep(args.launch_wait)

    code, st_raw = 0, ""
    for attempt in range(5):
        code, st_raw = _installer_http(cli.host, args.installer_port, "GET", "/status", timeout=8.0)
        if code == 200:
            break
        if attempt < 4:
            time.sleep(2.0)
    if code != 200:
        print(f"ERROR: ZizhanInstaller :{args.installer_port} /status returned http={code}: {st_raw[:160]}", file=sys.stderr)
        return 2
    try:
        st_doc = json.loads(st_raw)
    except ValueError:
        print(f"ERROR: ZizhanInstaller :{args.installer_port} /status is not JSON (upgrade installer first)", file=sys.stderr)
        return 2
    if not isinstance(st_doc, dict):
        print(f"ERROR: ZizhanInstaller :{args.installer_port} /status returned non-object JSON", file=sys.stderr)
        return 2
    q_raw = st_doc.get("queued_ipas")
    queued = set(q_raw) if isinstance(q_raw, list) else set()
    queued_sizes = st_doc.get("queued_sizes") if isinstance(st_doc.get("queued_sizes"), dict) else None

    results: list[dict[str, object]] = []
    all_ok = True
    for raw_path in args.ipas:
        p = Path(raw_path)
        if not p.is_file():
            results.append({"name": p.name, "ok": False, "error": "file_not_found"})
            all_ok = False
            continue
        rname = p.name
        local_size = p.stat().st_size
        need_up, up_reason = should_upload_ipa(rname, local_size, queued, queued_sizes, bool(args.force_upload))
        uploaded = False
        if need_up:
            uq = urllib.parse.urlencode({"name": rname})
            uc, ur = _installer_http(
                cli.host,
                args.installer_port,
                "PUT",
                f"/upload?{uq}",
                body=p.read_bytes(),
                headers={"Content-Type": "application/octet-stream"},
                timeout=max(60.0, args.install_timeout),
            )
            if uc != 200:
                results.append({"name": rname, "ok": False, "step": "upload", "http": uc, "detail": ur[:160], "upload_reason": up_reason})
                all_ok = False
                continue
            uploaded = True
        q = urllib.parse.urlencode({"name": rname})
        max_busy = max(0, int(getattr(args, "busy_retries", 4)))
        busy_delay = max(0.0, float(getattr(args, "busy_delay", 2.0)))
        ic, ir = 0, ""
        attempts = 0
        for attempt in range(max_busy + 1):
            attempts = attempt + 1
            ic, ir = _installer_http(
                cli.host,
                args.installer_port,
                "POST",
                f"/install?{q}",
                timeout=max(60.0, args.install_timeout),
            )
            if ic == 409 and attempt < max_busy:
                if busy_delay > 0:
                    time.sleep(busy_delay)
                continue
            break
        err_code = ""
        try:
            ir_doc = json.loads(ir)
            if isinstance(ir_doc, dict) and ir_doc.get("error"):
                err_code = str(ir_doc.get("error"))
        except (ValueError, OSError):
            pass
        ok = (ic == 200) and (ir.startswith("INSTALLED:") or '"ok":true' in ir.replace(" ", ""))
        bundle_id = ir.split("INSTALLED:", 1)[1].strip() if "INSTALLED:" in ir else ""
        if not ok:
            all_ok = False
        results.append(
            {
                "name": rname,
                "uploaded": uploaded,
                "ok": ok,
                "http": ic,
                "attempts": attempts,
                "error_code": err_code,
                "bundle_id": bundle_id,
                "detail": ir[:200],
            }
        )

    out = {"schema": "zizhan-install-batch-v1", "ok": all_ok, "count": len(results), "results": results}
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        for item in results:
            print(f"[{'PASS' if item['ok'] else 'FAIL'}] {item['name']} (uploaded={item.get('uploaded', False)})")
    return 0 if all_ok else 1


def cmd_health(cli: ZizhanClient, args: argparse.Namespace) -> int:
    cli.maybe_keepalive(not args.no_keepalive)
    st = cli.json_req("GET", "/api/status")
    klog_bytes = fetch_klog_bytes(cli, tail_bytes=args.tail_bytes)
    rep = build_health_report(
        st,
        klog_bytes,
        label=args.label,
        strict_compositor_stall=bool(getattr(args, "strict_compositor_stall", False)),
    )
    if args.save_dir:
        out_dir = Path(args.save_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(out_dir / "status.json", json.dumps(st, indent=2) + "\n")
        _atomic_write_bytes(out_dir / "klog.txt", klog_bytes)
        _atomic_write_text(out_dir / "health.json", json.dumps(rep, indent=2, ensure_ascii=False) + "\n")
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(format_health_human(rep))
    return 0 if rep.get("verdict") == "PASS" else 1


def cmd_status(cli: ZizhanClient, args: argparse.Namespace) -> int:
    cli.maybe_keepalive(not args.no_keepalive)
    st = cli.json_req("GET", "/api/status")
    if args.json:
        print(json.dumps(st, indent=2))
    else:
        print(format_status_human(st))
    return 0


def cmd_log(cli: ZizhanClient, args: argparse.Namespace) -> int:
    zone = 1 if args.pmsg else 0
    since = args.since
    if since < 0:
        st = cli.json_req("GET", "/api/status")
        tot = _safe_int(st.get("pmsg_bytes" if zone == 1 else "klog_total_bytes"), 0)
        since = max(0, tot - max(0, args.tail))
    stop_ev = threading.Event()
    if args.follow and not args.no_keepalive:
        start_keepalive_daemon(cli, stop_ev)
    else:
        cli.maybe_keepalive(not args.no_keepalive)
    snapshot_end: int | None = None
    max_oneshot_iters = 512
    iters = 0
    try:
        while True:
            _, hdrs, raw = cli.request("GET", "/api/klog", {"since": since, "zone": zone, "max": 65536})
            if hdrs.get("x-zizhan-dropped") == "1":
                sys.stderr.write(f"\n[zctl: ring wrapped ahead to byte {hdrs.get('x-zizhan-start-seq')}]\n")
            if raw:
                sys.stdout.buffer.write(raw)
                sys.stdout.buffer.flush()
            next_seq = _safe_int(hdrs.get("x-zizhan-next-seq"), since)
            total_seq = _safe_int(hdrs.get("x-zizhan-total-seq"), next_seq)
            progressed = next_seq > since
            since = next_seq
            if not args.follow:
                if snapshot_end is None:
                    snapshot_end = total_seq
                iters += 1
                if not progressed or since >= snapshot_end or iters >= max_oneshot_iters:
                    break
                continue
            if progressed and since < total_seq:
                continue
            time.sleep(args.poll)
    except KeyboardInterrupt:
        pass
    finally:
        stop_ev.set()
    return 0


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_bgra_to_png(
    bgra: bytes | bytearray | memoryview,
    width: int,
    height: int,
    stride: int | None = None,
    *,
    compress_level: int = 1,
) -> bytes:
    """UAT-39: Fast pure-Python BGRA8 -> RGBA8 PNG encoder using memoryview + step-4 slice copy + zlib(level=1)."""
    w = int(width)
    h = int(height)
    if w <= 0 or h <= 0 or w > 4096 or h > 4096:
        raise ValueError(f"invalid PNG dimensions: {w}x{h}")
    row_bytes = w * 4
    src_stride = row_bytes if stride is None else int(stride)
    if src_stride < row_bytes:
        raise ValueError(f"stride {src_stride} < width*4 ({row_bytes})")
    mv = memoryview(bgra)
    if mv.ndim != 1 or mv.itemsize != 1:
        mv = mv.cast("B")
    need_src = (h - 1) * src_stride + row_bytes
    if len(mv) < need_src:
        raise ValueError(f"bgra buffer too small: {len(mv)} < {need_src}")
    level = max(0, min(9, int(compress_level)))

    dst_row_stride = 1 + row_bytes
    # Zero-initialized bytearray sets every row's PNG filter byte (FilterType=0 None) in one allocation.
    raw = bytearray(h * dst_row_stride)
    alpha_row = b"\xff" * w
    for y in range(h):
        src_off = y * src_stride
        src_row = mv[src_off : src_off + row_bytes]
        dst_off = y * dst_row_stride + 1
        dst_end = dst_off + row_bytes
        raw[dst_off:dst_end:4] = src_row[2:row_bytes:4]
        raw[dst_off + 1 : dst_end : 4] = src_row[1:row_bytes:4]
        raw[dst_off + 2 : dst_end : 4] = src_row[0:row_bytes:4]
        raw[dst_off + 3 : dst_end : 4] = alpha_row

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(raw, level=level)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def take_one_shot_telemetry(
    cli: ZizhanClient,
    panel: str,
    scale: int,
    fmt: str,
    quality: int,
    out_path: Path,
    *,
    host_encode: bool = False,
) -> tuple[dict[str, str], dict[str, object]]:
    t0 = time.monotonic()
    req_fmt = "raw" if (host_encode and fmt == "png") else fmt
    _, hdrs, raw = cli.request(
        "GET",
        "/api/screenshot",
        {"panel": panel, "scale": scale, "format": req_fmt, "quality": quality},
    )
    t_fetch = time.monotonic()
    fetch_ms = (t_fetch - t0) * 1000.0
    dev_read_ms = _safe_float(hdrs.get("x-zizhan-read-ms"))
    dev_encode_ms = _safe_float(hdrs.get("x-zizhan-encode-ms"))
    dev_capture_ms = _safe_float(hdrs.get("x-zizhan-capture-ms"))

    w = _safe_int(hdrs.get("x-zizhan-width"), 0)
    h = _safe_int(hdrs.get("x-zizhan-height"), 0)
    stride = _safe_int(hdrs.get("x-zizhan-stride"), w * 4)
    out_bytes = raw
    host_encode_ms = 0.0
    used_host_encode = False
    ctype = hdrs.get("content-type", "")
    if host_encode and fmt == "png" and w > 0 and h > 0:
        t_enc0 = time.monotonic()
        out_bytes = encode_bgra_to_png(raw, w, h, stride if stride >= w * 4 else w * 4, compress_level=1)
        host_encode_ms = (time.monotonic() - t_enc0) * 1000.0
        used_host_encode = True
        ctype = "image/png"
        hdrs = dict(hdrs)
        hdrs["content-type"] = "image/png"

    _atomic_write_bytes(out_path, out_bytes)
    total_ms = (time.monotonic() - t0) * 1000.0
    is_png = ctype.startswith("image/png") or used_host_encode
    read_ms = dev_read_ms if dev_read_ms is not None else fetch_ms
    encode_ms = host_encode_ms if used_host_encode else (dev_encode_ms if dev_encode_ms is not None else 0.0)
    throughput_mb_s = round((len(out_bytes) / (1024.0 * 1024.0)) / (total_ms / 1000.0), 3) if total_ms > 0.0 else 0.0
    p_id = hdrs.get("x-zizhan-panel", "?")
    p_name = {"1": "inner", "2": "outer"}.get(p_id, p_id)
    telemetry: dict[str, object] = {
        "ok": True,
        "path": str(out_path),
        "panel": p_name,
        "width": w,
        "height": h,
        "src_width": _safe_int(hdrs.get("x-zizhan-src-width"), 0),
        "src_height": _safe_int(hdrs.get("x-zizhan-src-height"), 0),
        "seq": _safe_int(hdrs.get("x-zizhan-seq"), 0),
        "format": "png" if is_png else fmt,
        "host_encoded": used_host_encode,
        "content_type": ctype,
        "bytes": len(out_bytes),
        "png_bytes": len(out_bytes) if is_png else 0,
        "capture_ms": round(total_ms, 3),
        "fetch_ms": round(fetch_ms, 3),
        "read_ms": round(read_ms, 3),
        "encode_ms": round(encode_ms, 3),
        "device_capture_ms": round(dev_capture_ms, 3) if dev_capture_ms is not None else None,
        "throughput_mb_s": throughput_mb_s,
    }
    return hdrs, telemetry


def take_one_shot(cli: ZizhanClient, panel: str, scale: int, fmt: str, quality: int, out_path: Path) -> dict[str, str]:
    hdrs, _ = take_one_shot_telemetry(cli, panel, scale, fmt, quality, out_path)
    return hdrs


def cmd_shot(cli: ZizhanClient, args: argparse.Namespace, src: Path) -> int:
    cli.maybe_keepalive(not args.no_keepalive)
    ext = "png" if args.format == "png" else ("bgra" if args.format == "raw" else "jpg")
    if args.output:
        out_path = Path(args.output)
    else:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = src / "logs/shots" / f"shot-{ts}-{args.panel}.{ext}"
    hdrs, telemetry = take_one_shot_telemetry(
        cli,
        args.panel,
        args.scale,
        args.format,
        args.quality,
        out_path,
        host_encode=bool(getattr(args, "host_encode", False)),
    )
    actual_ext = ".png" if hdrs.get("content-type", "").startswith("image/png") and out_path.suffix == ".jpg" else None
    if actual_ext and not args.output:
        new_path = out_path.with_suffix(actual_ext)
        out_path.replace(new_path)
        out_path = new_path
        telemetry["path"] = str(out_path)
    if getattr(args, "json", False):
        print(json.dumps(telemetry, indent=2))
    else:
        p_id = hdrs.get("x-zizhan-panel", "?")
        p_name = {"1": "inner", "2": "outer"}.get(p_id, p_id)
        dt_ms = float(telemetry["capture_ms"])  # type: ignore[arg-type]
        print(
            f"Saved {out_path} ({out_path.stat().st_size} B, panel={p_name}, "
            f"{hdrs.get('x-zizhan-width')}x{hdrs.get('x-zizhan-height')} from "
            f"{hdrs.get('x-zizhan-src-width')}x{hdrs.get('x-zizhan-src-height')}, "
            f"seq={hdrs.get('x-zizhan-seq')}, {dt_ms:.1f} ms)"
        )
    if args.open and sys.platform == "darwin":
        subprocess.run(["open", str(out_path)], check=False)
    return 0


def cmd_watch(cli: ZizhanClient, args: argparse.Namespace, src: Path) -> int:
    out_dir = Path(args.dir) if args.dir else (src / "logs/shots/watch")
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = "png" if args.format == "png" else "jpg"
    stop_ev = threading.Event()
    if not args.no_keepalive:
        start_keepalive_daemon(cli, stop_ev)
    n = 0
    try:
        while args.count <= 0 or n < args.count:
            t0 = time.monotonic()
            latest = out_dir / f"latest.{ext}"
            tmp = out_dir / f".latest.tmp.{ext}"
            hdrs = take_one_shot(cli, args.panel, args.scale, args.format, args.quality, tmp)
            tmp.replace(latest)
            n += 1
            dt_ms = (time.monotonic() - t0) * 1000.0
            print(
                f"[{n}] {latest} ({latest.stat().st_size} B, "
                f"{hdrs.get('x-zizhan-width')}x{hdrs.get('x-zizhan-height')}, "
                f"seq={hdrs.get('x-zizhan-seq')}, {dt_ms:.1f} ms)"
            )
            rem = args.interval - (time.monotonic() - t0)
            if rem > 0 and (args.count <= 0 or n < args.count):
                time.sleep(rem)
    except KeyboardInterrupt:
        pass
    finally:
        stop_ev.set()
    return 0


def cmd_reload_ui(cli: ZizhanClient, args: argparse.Namespace, src: Path) -> int:
    cli.maybe_keepalive(not args.no_keepalive)
    if args.build:
        print("Compiling and 4K ad-hoc signing userland/ui_compat18.c ...")
        dylib_path = compile_local_ui_dylib(src)
    elif args.dylib:
        dylib_path = Path(args.dylib)
    else:
        cand = src / "work/m1-firstsound/build-play206-ui/libpong-ui.dylib"
        if not cand.is_file():
            raise SystemExit("Pass a dylib path or --build")
        dylib_path = cand

    if not dylib_path.is_file():
        raise SystemExit(f"Hot-UI dylib not found: {dylib_path}")
    payload = dylib_path.read_bytes()
    rb0 = 0
    if not args.no_wait:
        st0 = cli.json_req("GET", "/api/status")
        rb0 = _safe_int(st0.get("hot_ui_rollbacks"), 0)
    res = cli.json_req("POST", "/api/reload-ui", body=payload, content_type="application/octet-stream")
    print(f"Staged {dylib_path} ({res.get('bytes')} B, sha256={res.get('sha256')}) -> state={res.get('state')}")
    if args.no_wait:
        return 0

    deadline = time.monotonic() + 14.0
    while time.monotonic() < deadline:
        time.sleep(0.6)
        try:
            st = cli.json_req("GET", "/api/status")
        except SystemExit:
            if time.monotonic() >= deadline:
                raise
            continue
        cur_state = _safe_int(st.get("hot_ui_state"), 0)
        cur_rb = _safe_int(st.get("hot_ui_rollbacks"), 0)
        if cur_rb > rb0 or cur_state == 0:
            raise SystemExit(
                f"HOT-UI ROLLED BACK AUTOMATICALLY (state={cur_state}, rollbacks={cur_rb}) — stock /pong/libpong-ui18.dylib restored!"
            )
        if cur_state == 1:
            print(f"HOT-UI CONFIRMED HEALTHY (sb_execs={st.get('hot_ui_sb_execs')}, rollbacks={cur_rb})")
            return 0
    raise SystemExit("Timed out waiting for SpringBoard 5s hot-UI confirmation (12s watchdog will auto-revert)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Zizhan LAN Live Debug CLI")
    p.add_argument("--host", help="Phone LAN IP or IP:PORT (default: ZIZHAN_HOST or auto-discover)")
    p.add_argument("--port", type=int, default=8089, help="HTTP port (default: 8089)")
    p.add_argument("--token-file", default=None, help="Bearer token file path (or set ZIZHAN_DBG_TOKEN env)")
    p.add_argument("--timeout", type=float, default=8.0, help="Socket timeout seconds")
    p.add_argument("--no-keepalive", action="store_true", help="Do not extend autoreset watchdog lease")

    sub = p.add_subparsers(dest="cmd", required=True)

    sp_st = sub.add_parser("status", help="Show live kernel/UI/battery/watchdog status")
    sp_st.add_argument("--json", action="store_true", help="Print raw JSON")

    sp_wb = sub.add_parser("wait-boot", help="Poll cached IP + deterministic-MAC ARP + /24 subnet until :8089 is online")
    sp_wb.add_argument("seconds", nargs="?", type=float, default=None, help="Max wait seconds (default: 90)")
    sp_wb.add_argument("--wait-timeout", type=float, default=90.0, help="Max wait seconds (default: 90)")
    sp_wb.add_argument("--poll", type=float, default=1.0, help="Poll interval seconds (default: 1.0)")
    sp_wb.add_argument("--json", action="store_true", help="Print machine-readable JSON")

    sp_log = sub.add_parser("log", help="Read or follow live ramoops console / pmsg")
    sp_log.add_argument("-f", "--follow", action="store_true", help="Follow new log bytes continuously")
    sp_log.add_argument("--pmsg", action="store_true", help="Read diagnostic pmsg zone instead of console")
    sp_log.add_argument("--since", type=int, default=0, help="Start byte sequence (-1 for --tail)")
    sp_log.add_argument("--tail", type=int, default=32768, help="Bytes from end when --since=-1")
    sp_log.add_argument("--poll", type=float, default=0.25, help="Follow poll interval seconds")

    sp_shot = sub.add_parser("shot", help="Capture inner (2160x1916) or outer (1080x2520) screenshot")
    sp_shot.add_argument("-o", "--output", help="Output file path")
    sp_shot.add_argument("--panel", choices=("auto", "inner", "outer"), default="auto")
    sp_shot.add_argument("--scale", type=int, choices=(1, 2, 4), default=2)
    sp_shot.add_argument("--format", choices=("jpeg", "png", "raw"), default="jpeg")
    sp_shot.add_argument("--quality", type=int, default=82)
    sp_shot.add_argument("--host-encode", action="store_true", help="Fetch raw BGRA and encode compressed PNG on host")
    sp_shot.add_argument("--json", action="store_true", help="Print machine-readable screenshot telemetry JSON")
    sp_shot.add_argument("--open", action="store_true", help="Open saved image on macOS")

    sp_w = sub.add_parser("watch", help="Continuously update latest screenshot on disk")
    sp_w.add_argument("--dir", help="Output directory")
    sp_w.add_argument("--panel", choices=("auto", "inner", "outer"), default="auto")
    sp_w.add_argument("--scale", type=int, choices=(1, 2, 4), default=2)
    sp_w.add_argument("--format", choices=("jpeg", "png"), default="jpeg")
    sp_w.add_argument("--quality", type=int, default=80)
    sp_w.add_argument("--interval", type=float, default=1.0)
    sp_w.add_argument("--count", type=int, default=0, help="Stop after N frames (0 = until Ctrl-C)")

    sp_tap = sub.add_parser("tap", help="Inject touch tap on inner or outer panel")
    sp_tap.add_argument("x", type=int)
    sp_tap.add_argument("y", type=int)
    sp_tap.add_argument("--panel", choices=("auto", "inner", "outer", "norm"), default="auto")
    sp_tap.add_argument("--from-shot-scale", type=int, choices=(1, 2, 4), default=1,
                        help="Multiply input coords by shot --scale factor (e.g. 2 for scale=2 PNGs)")
    sp_tap.add_argument("--ms", type=int, default=55)

    sp_sw = sub.add_parser("swipe", help="Inject touch swipe on inner or outer panel")
    sp_sw.add_argument("x0", type=int)
    sp_sw.add_argument("y0", type=int)
    sp_sw.add_argument("x1", type=int)
    sp_sw.add_argument("y1", type=int)
    sp_sw.add_argument("--panel", choices=("auto", "inner", "outer", "norm"), default="auto")
    sp_sw.add_argument("--from-shot-scale", type=int, choices=(1, 2, 4), default=1,
                       help="Multiply input coords by shot --scale factor (e.g. 2 for scale=2 PNGs)")
    sp_sw.add_argument("--ms", type=int, default=200)
    sp_sw.add_argument("--steps", type=int, default=12)

    sp_key = sub.add_parser("key", help="Press power, home, vol_up, or vol_down")
    sp_key.add_argument("name", choices=("power", "home", "vol_up", "vol_down"))
    sp_key.add_argument("--ms", type=int, default=80)
    sp_key.add_argument(
        "--repeat-after-ms",
        type=int,
        default=0,
        help="Optional device-local follow-up key press delay in ms (0 or 500..15000) for deep-sleep wake",
    )

    sp_fold = sub.add_parser("fold", help="Override Hall lid state (closed, open, or auto)")
    sp_fold.add_argument("state", choices=("closed", "open", "auto"))

    sp_open = sub.add_parser("open", help="Open URL, bundle:<id>, pane:<name>, or wake/unlock via SpringBoard")
    sp_open.add_argument("target")

    sp_sc = sub.add_parser("sysctl", help="Read or write whitelisted diagnostic sysctl")
    sp_sc.add_argument("name")
    sp_sc.add_argument("value", nargs="?")

    sp_smp = sub.add_parser("sample", help="Trigger kernel thread stack sampler")
    sp_smp.add_argument("proc", nargs="?", default="SpringBoard")
    sp_smp.add_argument("seconds", nargs="?", type=int, default=3)

    sp_rl = sub.add_parser("reload-ui", help="Hot-reload libpong-ui18.dylib into SpringBoard with 5s auto-rollback")
    sp_rl.add_argument("dylib", nargs="?", help="Path to 4K-signed thin arm64 libpong-ui.dylib")
    sp_rl.add_argument("--build", action="store_true", help="Compile userland/ui_compat18.c locally first")
    sp_rl.add_argument("--no-wait", action="store_true", help="Return immediately without polling 5s confirmation")

    sp_rv = sub.add_parser("revert-ui", help="Revert SpringBoard to stock /pong/libpong-ui18.dylib")
    sp_rv.add_argument("--no-restart", action="store_true", help="Do not immediately SIGTERM SpringBoard")

    sp_ka = sub.add_parser("keepalive", help="Extend hardware autoreset watchdog lease (30..3600s)")
    sp_ka.add_argument("seconds", nargs="?", type=int, default=360)
    sp_ka.add_argument("--exact", action="store_true", help="Set exact lease even if shorter than current")

    sp_rb = sub.add_parser("reboot", help="Flush klog and warm-reset into fastboot or Android")
    sp_rb.add_argument("target", nargs="?", choices=("fastboot", "android"), default="fastboot")

    sp_web = sub.add_parser("web", help="Print or open the single-page Web Remote Console")
    sp_web.add_argument("--no-open", action="store_true", help="Only print URL without opening browser")

    sp_hl = sub.add_parser("health", help="Grab live status+klog and run klog-doctor + crash-triage report")
    sp_hl.add_argument("--json", action="store_true", help="Print machine-readable JSON report")
    sp_hl.add_argument("--save-dir", default=None, help="Directory to save status.json, klog.txt, health.json")
    sp_hl.add_argument("--tail-bytes", type=int, default=2 * 1024 * 1024, help="Max tail klog bytes (0 = full)")
    sp_hl.add_argument("--label", default="live-health", help="Report label")
    sp_hl.add_argument(
        "--strict-compositor-stall",
        action="store_true",
        default=False,
        help="Upgrade a detected Phase 98G backboardd compositor stall from warning to FAIL",
    )

    sp_in = sub.add_parser("install", help="Upload and batch-install one or more IPAs via ZizhanInstaller :8088")
    sp_in.add_argument("ipas", nargs="+", help="Local .ipa file paths")
    sp_in.add_argument("--installer-port", type=int, default=8088, help="ZizhanInstaller HTTP port (default: 8088)")
    sp_in.add_argument("--no-launch", action="store_true", help="Do not launch com.zizhan.installer before calling :8088")
    sp_in.add_argument("--launch-wait", type=float, default=3.0, help="Seconds to wait after launching installer")
    sp_in.add_argument("--force-upload", action="store_true", help="Upload even if filename is already in queued_ipas")
    sp_in.add_argument("--install-timeout", type=float, default=35.0, help="Max seconds to wait per IPA install")
    sp_in.add_argument("--poll-interval", type=float, default=1.5, help="Status poll interval in seconds")
    sp_in.add_argument("--busy-retries", type=int, default=4, help="Bounded retries on HTTP 409 ERR_BUSY_INSTALL_IN_PROGRESS")
    sp_in.add_argument("--busy-delay", type=float, default=2.0, help="Backoff seconds between HTTP 409 retries")
    sp_in.add_argument("--json", action="store_true", help="Print machine-readable JSON batch summary")

    sp_is = sub.add_parser("installer-status", help="Query ZizhanInstaller :8088 /status")
    sp_is.add_argument("--installer-port", type=int, default=8088, help="ZizhanInstaller HTTP port (default: 8088)")
    sp_is.add_argument("--json", action="store_true", help="Print machine-readable JSON")

    sp_tr = sub.add_parser("triage", help="Offline combined klog-doctor + crash-triage report on a saved klog")
    sp_tr.add_argument("klog", help="Path to saved klog text file")
    sp_tr.add_argument("--label", default="", help="Optional report label")
    sp_tr.add_argument("--md", default="", help="Optional path to export Markdown triage summary")
    sp_tr.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    sp_tr.add_argument(
        "--strict-compositor-stall",
        action="store_true",
        default=False,
        help="Upgrade a detected Phase 98G backboardd compositor stall from warning to FAIL",
    )

    sp_rw = sub.add_parser("report-waves", help="Offline aggregate Wave A/B/C/soak summary JSONs (DU-322)")
    sp_rw.add_argument("dir", help="Root directory containing wave subdirs with summary.json")
    sp_rw.add_argument("--md", default="", help="Optional Markdown summary output path")
    sp_rw.add_argument("--json", action="store_true", help="Print machine-readable JSON")

    sp_vw = sub.add_parser("verify-wave", help="One-shot offline verification of a single wave directory (DU-418)")
    sp_vw.add_argument("dir", help="Wave output directory containing klog.txt and shots/")
    sp_vw.add_argument("--allow-boot-dhcp-warn", action="store_true",
                       help="Return PASS_WITH_WARNINGS (rc=0) when only recovered boot-only link#1 DHCP warn occurred")
    sp_vw.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    sp_vw.add_argument(
        "--strict-compositor-stall",
        action="store_true",
        default=False,
        help="Upgrade a detected Phase 98G backboardd compositor stall from warning to FAIL",
    )

    return p


def cmd_wait_boot(args: argparse.Namespace, src: Path) -> int:
    token = load_token(args, src)
    max_wait = float(args.seconds if args.seconds is not None else args.wait_timeout)
    if max_wait < 2.0:
        max_wait = 2.0
    poll_s = max(0.25, float(args.poll))
    explicit_host = (args.host or os.environ.get("ZIZHAN_HOST", "")).strip()
    port = int(args.port)
    if ":" in explicit_host and not explicit_host.startswith("["):
        hp, pp = explicit_host.rsplit(":", 1)
        if pp.isdigit():
            explicit_host = hp.strip()
            port = int(pp)
    t0 = time.monotonic()
    deadline = t0 + max_wait
    attempt = 0
    while True:
        found_ip = ""
        if explicit_host:
            if _probe_debugd_live(explicit_host, port=port, token=token, connect_timeout=1.2):
                found_ip = explicit_host
        else:
            fast_cands: list[str] = []
            for rel in ("work/.zizhan-dbg-host", "work/.zizhan-debugd-host"):
                cf = src / rel
                if cf.is_file():
                    cached = cf.read_text(errors="ignore").strip()
                    if ":" in cached and not cached.startswith("["):
                        hp, pp = cached.rsplit(":", 1)
                        if pp.isdigit():
                            cached = hp.strip()
                    if cached and not cached.startswith(("127.", "localhost", "::1", "198.18.", "198.19.")):
                        if cached not in fast_cands:
                            fast_cands.append(cached)
            for ip in _discover_arp_oui_rfc1918():
                if not ip.startswith(("198.18.", "198.19.")) and ip not in fast_cands:
                    fast_cands.append(ip)
            if fast_cands:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(fast_cands))) as ex:
                    res = list(
                        ex.map(
                            lambda h: _probe_debugd_live(h, port=port, token=token, connect_timeout=1.0),
                            fast_cands,
                        )
                    )
                for ip, ok in zip(fast_cands, res):
                    if ok:
                        found_ip = ip
                        break
            if not found_ip and (not fast_cands or (attempt % 4) == 3):
                found_ip = discover_host(src, port=port, require_live=True)
        if found_ip:
            _save_host_caches(src, found_ip)
            cli = ZizhanClient(found_ip, port, token, args.timeout, save_host_file=src / "work/.zizhan-dbg-host")
            cli.maybe_keepalive(not args.no_keepalive)
            st = cli.json_req("GET", "/api/status")
            elapsed = round(time.monotonic() - t0, 3)
            if args.json:
                print(json.dumps({"ok": True, "host": found_ip, "port": port, "elapsed_s": elapsed, "status": st}, indent=2))
            else:
                print(f"BOOT_READY host={found_ip}:{port} elapsed={elapsed:.2f}s")
                print(format_status_human(st))
            return 0
        if time.monotonic() >= deadline:
            break
        attempt += 1
        rem = deadline - time.monotonic()
        if rem > 0:
            time.sleep(min(poll_s, rem))
    elapsed = round(time.monotonic() - t0, 3)
    if args.json:
        print(json.dumps({"ok": False, "error": "wait_boot_timeout", "elapsed_s": elapsed}, indent=2))
    else:
        print(f"WAIT_BOOT_TIMEOUT after {elapsed:.1f}s (port={port})", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "triage":
        return cmd_triage(args)
    if args.cmd == "report-waves":
        return cmd_report_waves(args)
    if args.cmd == "verify-wave":
        return cmd_verify_wave(args)
    src = DEFAULT_SRC
    if args.cmd == "wait-boot":
        return cmd_wait_boot(args, src)
    host = args.host or discover_host(src)
    token = load_token(args, src)
    save_file = None if args.host is None else (src / "work/.zizhan-dbg-host")
    cli = ZizhanClient(host, args.port, token, args.timeout, save_host_file=save_file)

    if args.cmd == "status":
        return cmd_status(cli, args)
    if args.cmd == "health":
        return cmd_health(cli, args)
    if args.cmd == "installer-status":
        return cmd_installer_status(cli, args)
    if args.cmd == "install":
        return cmd_install(cli, args)
    if args.cmd == "log":
        return cmd_log(cli, args)
    if args.cmd == "shot":
        return cmd_shot(cli, args, src)
    if args.cmd == "watch":
        return cmd_watch(cli, args, src)
    if args.cmd == "tap":
        cli.maybe_keepalive(not args.no_keepalive)
        tx, ty = scale_touch_coords(args.x, args.y, args.from_shot_scale)
        st = cli.json_req("POST", "/api/input", {"op": "tap", "panel": args.panel, "x": tx, "y": ty, "ms": args.ms})
        print(f"tap ({tx}, {ty}) panel={args.panel} -> ok (outer_view={st.get('outer_active_view')})")
        return 0
    if args.cmd == "swipe":
        cli.maybe_keepalive(not args.no_keepalive)
        tx0, ty0 = scale_touch_coords(args.x0, args.y0, args.from_shot_scale)
        tx1, ty1 = scale_touch_coords(args.x1, args.y1, args.from_shot_scale)
        st = cli.json_req(
            "POST",
            "/api/input",
            {
                "op": "swipe",
                "panel": args.panel,
                "x0": tx0,
                "y0": ty0,
                "x1": tx1,
                "y1": ty1,
                "ms": args.ms,
                "steps": args.steps,
            },
        )
        print(f"swipe ({tx0},{ty0})->({tx1},{ty1}) panel={args.panel} -> ok")
        return 0
    if args.cmd == "key":
        if args.repeat_after_ms != 0 and not (500 <= args.repeat_after_ms <= 15000):
            raise SystemExit(f"ERROR: --repeat-after-ms must be 0 or 500..15000 (got {args.repeat_after_ms})")
        cli.maybe_keepalive(not args.no_keepalive)
        params: dict[str, object] = {"op": "key", "name": args.name, "ms": args.ms}
        if args.repeat_after_ms > 0:
            params["repeat_after_ms"] = args.repeat_after_ms
        cli.json_req("POST", "/api/input", params)
        suffix = f" repeat_after_ms={args.repeat_after_ms}" if args.repeat_after_ms > 0 else ""
        print(f"key {args.name}{suffix} -> ok")
        return 0
    if args.cmd == "fold":
        cli.maybe_keepalive(not args.no_keepalive)
        st = cli.json_req("POST", "/api/input", {"op": "fold", "state": args.state})
        print(f"fold override -> {st.get('hall_override')} (lid_closed={st.get('lid_closed')})")
        return 0
    if args.cmd == "open":
        cli.maybe_keepalive(not args.no_keepalive)
        res = cli.json_req("POST", "/api/open", {"target": args.target})
        print(f"dispatched -> {res.get('dispatched')}")
        return 0
    if args.cmd == "sysctl":
        cli.maybe_keepalive(not args.no_keepalive)
        if args.value is None:
            res = cli.json_req("GET", "/api/sysctl", {"name": args.name})
        else:
            res = cli.json_req("POST", "/api/sysctl", {"name": args.name, "value": args.value})
        print(f"{res.get('name')}: {res.get('value')}")
        return 0
    if args.cmd == "sample":
        cli.maybe_keepalive(not args.no_keepalive)
        st = cli.json_req("POST", "/api/sample", {"proc": args.proc, "seconds": args.seconds})
        print(f"sampling {args.proc} for {st.get('op_result')}s (run `zctl.py log -f` to read stacks)")
        return 0
    if args.cmd == "reload-ui":
        return cmd_reload_ui(cli, args, src)
    if args.cmd == "revert-ui":
        cli.maybe_keepalive(not args.no_keepalive)
        st = cli.json_req("POST", "/api/revert-ui", {"restart": 0 if args.no_restart else 1})
        print(f"reverted -> hot_ui_state={st.get('hot_ui_state')}")
        return 0
    if args.cmd == "keepalive":
        st = cli.json_req("POST", "/api/keepalive", {"seconds": args.seconds, "exact": 1 if args.exact else 0})
        print(f"watchdog lease -> {st.get('autoreset_rem_s')}s remaining (pings={st.get('autoreset_pings')})")
        return 0
    if args.cmd == "reboot":
        res = cli.json_req("POST", "/api/reboot", {"target": args.target})
        print(f"rebooting -> {res.get('rebooting')}")
        return 0
    if args.cmd == "web":
        frag = f"#token={urllib.parse.quote(token)}" if token else ""
        url = f"{cli.base}/{frag}"
        print(f"{cli.base}/ (token passed locally via URL fragment -> sessionStorage)")
        if not args.no_open:
            webbrowser.open(url)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
