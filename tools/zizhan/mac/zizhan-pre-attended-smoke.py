#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unattended Pre-Attended Interactive Smoke & Unified Gate for MIX Fold 2 (zizhan).

Runs BEFORE calling the user for attended verification so regressions like
post-wake CoreBrightness/CoreMotion crashes, launchd 8s respawn throttling,
compositor freezes, or Wi-Fi DHCP lost-discover stalls are caught unattended.

Two operating modes:
  1. Live interactive soak (`--host <ip>` or auto-discovered `zizhan_debugd=1` phone):
     boot-ready -> baseline screenshot -> deep-sleep/display-off -> wake ->
     unlock swipe -> Control Center brightness commit -> optional app open ->
     post-wake liveness & screenshot check -> full klog harvest ->
     unified `zizhan-klog-doctor.py` + `zizhan-crash-triage.py` gate.
  2. Offline unified gate (`--klog-only <klog>`):
     runs `zizhan-klog-doctor.py` + `zizhan-crash-triage.py` together and emits
     a single GO / BLOCK Markdown + JSON gate card (also invoked by `cycle.sh`).
"""
from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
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
from typing import Any
import zlib

MAC_DIR = Path(__file__).resolve().parent
REPO = MAC_DIR.parents[2]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))
SCHEMA = "zizhan-pre-attended-smoke-v1"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _load_sibling_module(module_name: str, filename: str) -> Any:
    path = MAC_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DOCTOR = _load_sibling_module("zizhan_klog_doctor", "zizhan-klog-doctor.py")
TRIAGE = _load_sibling_module("zizhan_crash_triage", "zizhan-crash-triage.py")
ZCTL = _load_sibling_module("zizhan_zctl", "zctl.py")


class SmokeHttpClient:
    """Thin HTTP client over `zizhan_debugd` (:8089) that returns errors instead of exiting."""

    def __init__(self, host: str, port: int, token: str, timeout: float = 10.0):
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

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, object] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = self.base + path
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, raw

    def get_status(self, timeout: float | None = None) -> dict[str, Any]:
        _, _, raw = self.request("GET", "/api/status", timeout=timeout)
        return json.loads(raw.decode("utf-8"))

    def keepalive(self, seconds: int = 360) -> None:
        self.request("POST", "/api/keepalive", {"seconds": seconds})

    def send_input(self, **params: object) -> dict[str, Any]:
        _, _, raw = self.request("POST", "/api/input", params)
        return json.loads(raw.decode("utf-8"))

    def open_url(self, url: str) -> dict[str, Any]:
        _, _, raw = self.request("POST", "/api/open", {"target": url})
        return json.loads(raw.decode("utf-8"))

    def fold(self, state: str) -> dict[str, Any]:
        return self.send_input(op="fold", state=state)

    def sysctl_get(self, name: str) -> dict[str, Any]:
        _, _, raw = self.request("GET", "/api/sysctl", {"name": name})
        return json.loads(raw.decode("utf-8"))

    def screenshot(self, panel: str = "inner", scale: int = 2) -> tuple[dict[str, str], bytes]:
        _, hdrs, raw = self.request(
            "GET",
            "/api/screenshot",
            {"panel": panel, "scale": scale, "format": "png"},
            timeout=max(self.timeout, 15.0),
        )
        return hdrs, raw

    def drain_klog(self, zone: int = 0, max_bytes: int = 4 * 1024 * 1024) -> bytes:
        chunks: list[bytes] = []
        since = 0
        total_read = 0
        for _ in range(128):
            _, hdrs, raw = self.request(
                "GET",
                "/api/klog",
                {"since": since, "zone": zone, "max": 65536},
                timeout=max(self.timeout, 12.0),
            )
            if raw:
                chunks.append(raw)
                total_read += len(raw)
            next_seq = int(hdrs.get("x-zizhan-next-seq", str(since + len(raw))))
            total_seq = int(hdrs.get("x-zizhan-total-seq", str(next_seq)))
            if next_seq <= since or next_seq >= total_seq or total_read >= max_bytes:
                break
            since = next_seq
        return b"".join(chunks)

    def reboot(self, target: str) -> None:
        self.request("POST", "/api/reboot", {"target": target})


def validate_png_screenshot(raw: bytes) -> dict[str, Any]:
    """Check that a captured PNG is non-empty, structurally valid, and not pure black."""
    valid_magic = raw.startswith(PNG_MAGIC)
    size = len(raw)
    digest = hashlib.sha256(raw).hexdigest() if raw else ""
    width = 0
    height = 0
    nonblack = False
    mean_luma = 0.0
    if valid_magic and size >= 33:
        pos = 8
        idat_parts: list[bytes] = []
        color_type = 2
        bit_depth = 8
        while pos + 12 <= size:
            clen, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
            cdata_start = pos + 8
            cdata_end = cdata_start + clen
            if cdata_end + 4 > size:
                break
            if ctype == b"IHDR" and clen >= 13:
                width, height, bit_depth, color_type = struct.unpack(">IIBB", raw[cdata_start : cdata_start + 10])
            elif ctype == b"IDAT":
                idat_parts.append(raw[cdata_start:cdata_end])
            elif ctype == b"IEND":
                break
            pos = cdata_end + 4
        if width > 0 and height > 0 and bit_depth == 8 and color_type in (2, 6) and idat_parts:
            bpp = 3 if color_type == 2 else 4
            stride = width * bpp
            try:
                decomp = zlib.decompress(b"".join(idat_parts))
                if len(decomp) >= height * (stride + 1):
                    # Sample up to 64 evenly-spaced rows (unfilter filter-type 0/1/2/3/4 lightweight or direct)
                    prev_row = bytearray(stride)
                    step_y = max(1, height // 64)
                    sample_sum = 0
                    sample_cnt = 0
                    non_zero = 0
                    for y in range(height):
                        r_off = y * (stride + 1)
                        ftype = decomp[r_off]
                        cur = bytearray(decomp[r_off + 1 : r_off + 1 + stride])
                        if ftype == 1:
                            for i in range(bpp, stride):
                                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
                        elif ftype == 2:
                            for i in range(stride):
                                cur[i] = (cur[i] + prev_row[i]) & 0xFF
                        elif ftype == 3:
                            for i in range(stride):
                                left = cur[i - bpp] if i >= bpp else 0
                                cur[i] = (cur[i] + ((left + prev_row[i]) >> 1)) & 0xFF
                        elif ftype == 4:
                            for i in range(stride):
                                a = cur[i - bpp] if i >= bpp else 0
                                b = prev_row[i]
                                c = prev_row[i - bpp] if i >= bpp else 0
                                p = a + b - c
                                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                                cur[i] = (cur[i] + pr) & 0xFF
                        prev_row = cur
                        if y % step_y == 0:
                            step_x = max(1, width // 64)
                            for x in range(0, width, step_x):
                                idx = x * bpp
                                luma = (cur[idx] * 3 + cur[idx + 1] * 6 + cur[idx + 2]) // 10
                                sample_sum += luma
                                sample_cnt += 1
                                if luma >= 8:
                                    non_zero += 1
                    if sample_cnt > 0:
                        mean_luma = round(sample_sum / sample_cnt, 1)
                        nonblack = (non_zero >= max(1, sample_cnt // 40)) and (mean_luma >= 2.0)
            except zlib.error:
                pass
    ok = valid_magic and size >= 64
    return {
        "ok": ok,
        "bytes": size,
        "valid_png_magic": valid_magic,
        "width": width,
        "height": height,
        "nonblack": nonblack,
        "mean_luma": mean_luma,
        "sha256": digest[:16],
    }


def _detect_local_ip_for(peer_host: str, peer_port: int) -> str:
    """Resolve the local IP used to reach peer_host without hardcoding LAN addresses."""
    if peer_host in ("127.0.0.1", "localhost", "::1"):
        return "127.0.0.1"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer_host, peer_port or 8089))
        return str(s.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class LocalVideoTestServer:
    """Ephemeral LAN HTTP server hosting a 1080p H.264+AAC HTML5 test page for Safari F-03a/F-03b."""

    def __init__(self, bind_host: str, advertise_host: str, duration_s: int = 20) -> None:
        self.bind_host = bind_host
        self.advertise_host = advertise_host
        self.duration_s = max(8, min(duration_s, 120))
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._srv: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0
        self.mp4_bytes = b""
        self.hits: dict[str, int] = {"html": 0, "mp4": 0}

    def start(self) -> str:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="zizhan-safari-vid-")
        mp4_path = Path(self._tmpdir.name) / "test1080p.mp4"
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=30:duration={self.duration_s}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={self.duration_s}",
                    "-c:v", "libx264", "-profile:v", "high", "-level", "4.0", "-pix_fmt", "yuv420p",
                    "-preset", "ultrafast", "-g", "30",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    str(mp4_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
            self.mp4_bytes = mp4_path.read_bytes()
        else:
            # Minimal placeholder when ffmpeg is absent (host unit tests only).
            self.mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"

        html_doc = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Zizhan Safari 1080p Audio Soak</title>"
            "<style>body{margin:0;background:#102030;color:#eef;font-family:-apple-system,sans-serif;padding:24px}"
            "video{width:100%;max-width:960px;border-radius:12px;background:#000}"
            ".card{margin:18px 0;padding:20px;border-radius:12px;background:linear-gradient(135deg,#1d4ed8,#0f766e);font-size:22px}</style>"
            "</head><body><h2>Zizhan Safari F-03a/F-03b 1080p+AAC Soak</h2>"
            "<video id='v' autoplay playsinline controls loop preload='auto'>"
            "<source src='/test1080p.mp4' type='video/mp4'></video>"
            "<script>const v=document.getElementById('v');"
            "document.addEventListener('touchstart',()=>{v.muted=false;v.play().catch(()=>{});});"
            "document.addEventListener('click',()=>{v.muted=false;v.play().catch(()=>{});});"
            "setTimeout(()=>{v.muted=false;v.play().catch(()=>{});},300);</script>"
            + "".join(f"<div class='card'>Scroll soak card #{i} — GPU / WebKit / Audio liveness</div>" for i in range(1, 25))
            + "</body></html>"
        ).encode("utf-8")

        mp4_data = self.mp4_bytes
        hits = self.hits

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                path = urllib.parse.urlsplit(self.path).path
                if path in ("/", "/video.html"):
                    hits["html"] += 1
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_doc)))
                    self.end_headers()
                    self.wfile.write(html_doc)
                    return
                if path == "/test1080p.mp4":
                    hits["mp4"] += 1
                    total = len(mp4_data)
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        spec = rng[6:].split(",", 1)[0]
                        a_s, _, b_s = spec.partition("-")
                        start = int(a_s) if a_s else 0
                        end = int(b_s) if b_s else total - 1
                        end = min(end, total - 1)
                        chunk = mp4_data[start : end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", "video/mp4")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            pass
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(total))
                    self.end_headers()
                    try:
                        self.wfile.write(mp4_data)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return
                self.send_response(404)
                self.end_headers()

        self._srv = ThreadingHTTPServer((self.bind_host, 0), Handler)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()
        return f"http://{self.advertise_host}:{self.port}/video.html"

    def stop(self) -> None:
        if self._srv is not None:
            try:
                self._srv.shutdown()
                self._srv.server_close()
            except Exception:
                pass
            self._srv = None
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None


def evaluate_klog_gate(
    klog_bytes: bytes,
    *,
    label: str = "klog",
    dsc_dir: Path | None = None,
    dsc_file: Path | None = None,
    kernel_path: Path | None = None,
    allow_jetsam_proc: str | None = None,
    allow_daemon_crash: str | None = None,
    fail_on_wifi_warn: bool = False,
) -> dict[str, Any]:
    """Run unified klog-doctor + crash-triage gate on a klog byte buffer."""
    doctor_doc = DOCTOR.analyze_klog(
        klog_bytes,
        label=label,
        allow_jetsam_proc=allow_jetsam_proc,
        allow_daemon_crash=allow_daemon_crash,
    )
    klog_text = klog_bytes.decode("utf-8", errors="replace")
    raw_crashes = TRIAGE.parse_log_crashes(klog_text, source_name=label)
    sym = TRIAGE.AdaptiveSymbolizer(
        dsc_dir=dsc_dir,
        dsc_file=dsc_file,
        kernel_path=kernel_path,
    )
    triage_doc = TRIAGE.triage_records(raw_crashes, sym)

    blockers: list[str] = []
    if doctor_doc.get("overall_verdict") != "PASS":
        cats = doctor_doc.get("redlines", {}).get("categories", {})
        hit_cats = [f"{k}={v['count']}" for k, v in cats.items() if v.get("count", 0) > 0]
        if hit_cats:
            blockers.append("klog-doctor 红线命中：" + ", ".join(hit_cats))
        else:
            blockers.append(f"klog-doctor 判定 FAIL（{doctor_doc.get('error', 'sleep/redline')}）")

    if triage_doc.get("crash_count", 0) > 0:
        procs = sorted({f"{c['process']}[{c['pid']}]" for c in triage_doc.get("crashes", [])})
        blockers.append(
            f"crash-triage 捕获 {triage_doc['crash_count']} 条崩溃：{', '.join(procs[:6])}"
        )

    wifi_warnings = [w for w in (doctor_doc.get("warnings") or []) if "Wi-Fi DHCP" in w]
    if fail_on_wifi_warn and wifi_warnings:
        blockers.append("严格 Wi-Fi 门禁拦截：" + "; ".join(wifi_warnings))

    return {
        "gate_verdict": "GO" if not blockers else "BLOCK",
        "blockers": blockers,
        "warnings": list(doctor_doc.get("warnings") or []),
        "doctor": doctor_doc,
        "triage": triage_doc,
    }


def _poll_until(
    fn: Any,
    timeout_s: float,
    interval_s: float,
) -> Any:
    deadline = time.monotonic() + max(0.0, timeout_s)
    last_exc: Exception | None = None
    while True:
        try:
            res = fn()
            if res is not None:
                return res
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_exc = exc
        if time.monotonic() >= deadline:
            if last_exc is not None:
                raise last_exc
            return None
        time.sleep(interval_s)


def _scan_lan_debugd(
    prefix: str,
    port: int,
    token: str,
    *,
    hint_octet: int | None = None,
    full_subnet: bool = True,
) -> str | None:
    """Scan LAN IPs for a live zizhan_debugd instance matching our bearer token."""
    import concurrent.futures

    def _probe(ip: str) -> str | None:
        try:
            with socket.create_connection((ip, port), timeout=1.2):
                pass
        except OSError:
            return None
        try:
            c = SmokeHttpClient(host=ip, port=port, token=token)
            st = c.get_status(timeout=2.0)
            if isinstance(st, dict) and "uptime_ms" in st:
                return ip
        except Exception:
            return None
        return None

    if hint_octet is not None and not full_subnet:
        lo = max(1, hint_octet - 8)
        hi = min(254, hint_octet + 24)
        ips = [f"{prefix}.{i}" for i in range(lo, hi + 1)]
    else:
        ips = [f"{prefix}.{i}" for i in range(1, 255)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        for res in ex.map(_probe, ips):
            if res:
                return res
    return None


def run_live_smoke(
    client: SmokeHttpClient,
    *,
    label: str = "pre-attended-smoke",
    out_dir: Path | None = None,
    boot_timeout_s: float = 90.0,
    sleep_mode: str = "auto-wake",
    sleep_seconds: float = 15.0,
    sleep_cycles: int = 1,
    wake_timeout_s: float = 45.0,
    poll_interval_s: float = 1.0,
    settle_s: float = 1.5,
    open_url: str = "",
    race_wake_cycles: int = 0,
    race_wait_s: float = 5.5,
    cc_stress_cycles: int = 1,
    safari_video_soak_s: float = 0.0,
    compat_audio_soak: bool = False,
    compat_camera_soak: bool = False,
    outer_fold_soak: bool = False,
    allow_attended: bool = False,
    reboot_target: str = "none",
    dsc_dir: Path | None = None,
    dsc_file: Path | None = None,
    kernel_path: Path | None = None,
    allow_jetsam_proc: str | None = None,
    allow_daemon_crash: str | None = None,
    fail_on_wifi_warn: bool = False,
) -> dict[str, Any]:
    """Execute the full unattended pre-attended interactive soak against `zizhan_debugd`."""
    steps: list[dict[str, Any]] = []
    blockers: list[str] = []

    def rec_step(name: str, ok: bool, detail: str, **extra: Any) -> None:
        item = {"step": name, "status": "PASS" if ok else "FAIL", "detail": detail}
        item.update(extra)
        steps.append(item)
        if not ok:
            blockers.append(f"{name}: {detail}")

    # 1. Boot readiness + silence invariant + baseline snapshot
    st0: dict[str, Any] | None = None
    last_boot_exc: Exception | None = None
    boot_deadline = time.monotonic() + max(0.0, boot_timeout_s)
    last_scan_t = 0.0
    scan_count = 0
    is_lan_v4 = bool(
        isinstance(getattr(client, "host", None), str)
        and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", client.host)
        and not client.host.startswith("127.")
    )
    lan_prefix = ".".join(client.host.split(".")[:3]) if is_lan_v4 else ""
    hint_octet = int(client.host.split(".")[3]) if is_lan_v4 else None
    while True:
        try:
            st0 = client.get_status(timeout=2.5 if is_lan_v4 else 3.5)
            if st0 is not None:
                break
        except Exception as exc:
            last_boot_exc = exc
        now = time.monotonic()
        if now >= boot_deadline:
            break
        if is_lan_v4 and (now - last_scan_t) >= 1.5:
            last_scan_t = now
            scan_count += 1
            found = _scan_lan_debugd(
                lan_prefix,
                client.port,
                client.token,
                hint_octet=hint_octet,
                full_subnet=(scan_count % 4 == 0),
            )
            if found:
                client.host = found
                hint_octet = int(found.split(".")[3])
                try:
                    cache_file = DEFAULT_SRC / "work/.zizhan-dbg-host"
                    if cache_file.parent.is_dir():
                        cache_file.write_text(found + "\n", encoding="utf-8")
                except OSError:
                    pass
                try:
                    st0 = client.get_status(timeout=3.5)
                    if st0 is not None:
                        break
                except Exception as exc:
                    last_boot_exc = exc
        if poll_interval_s > 0:
            time.sleep(min(poll_interval_s, max(0.0, boot_deadline - time.monotonic())))

    if st0 is None:
        detail = f"debugd 不可达：{last_boot_exc}" if last_boot_exc else f"{boot_timeout_s:.0f}s 内未获取到 /api/status"
        rec_step("boot_ready", False, detail)
        return _assemble_report(label, "live", steps, blockers, None, None)

    try:
        client.keepalive(360)
    except Exception:
        pass

    user_present = int(st0.get("user_present", 0) or 0)
    if user_present != 0 and not allow_attended:
        rec_step(
            "silence_invariant",
            False,
            f"检测到 user_present={user_present}，无人准入轮必须保持静音（或显式传 --allow-attended）",
        )
    else:
        rec_step("silence_invariant", True, f"user_present={user_present}")

    sb_execs_start = int(st0.get("hot_ui_sb_execs", 0) or 0)
    zc_start = int(st0.get("zc_flipped_tag", 0) or 0)
    rec_step(
        "boot_ready",
        True,
        f"uptime={int(st0.get('uptime_ms', 0)) // 1000}s inner_pwr={st0.get('inner_display_pwr')} zc={zc_start} sb_execs={sb_execs_start}",
        uptime_ms=st0.get("uptime_ms"),
        zc_flipped_tag=zc_start,
        hot_ui_sb_execs=sb_execs_start,
    )

    try:
        _, raw_shot0 = client.screenshot("inner", scale=2)
        sh0 = validate_png_screenshot(raw_shot0)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{label}-baseline.png").write_bytes(raw_shot0)
        rec_step(
            "baseline_screenshot",
            sh0["ok"],
            f"{sh0['bytes']} B png={sh0['valid_png_magic']}",
            bytes=sh0["bytes"],
            valid_png_magic=sh0["valid_png_magic"],
            sha256=sh0["sha256"],
        )
    except Exception as exc:
        rec_step("baseline_screenshot", False, f"基线截屏失败：{exc}")

    # 2. Deep-sleep / display-off -> wake cycle(s)
    for cyc in range(1, max(0, sleep_cycles) + 1):
        step_prefix = f"sleep_wake_{cyc}"
        try:
            client.send_input(op="key", name="power", ms=80)
        except Exception as exc:
            rec_step(step_prefix, False, f"发送电源键熄屏失败：{exc}")
            break

        # Wait briefly for inner_display_pwr == 0 (or connection drop if entering deep sleep)
        disp_off_seen = False
        off_deadline = time.monotonic() + 8.0
        while time.monotonic() < off_deadline:
            try:
                st_off = client.get_status(timeout=2.5)
                if int(st_off.get("inner_display_pwr", 1)) == 0:
                    disp_off_seen = True
                    break
            except Exception:
                disp_off_seen = True
                break
            time.sleep(min(poll_interval_s, 0.5))

        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

        if sleep_mode == "display-toggle":
            try:
                client.send_input(op="key", name="power", ms=80)
            except Exception as exc:
                rec_step(step_prefix, False, f"发送电源键亮屏失败：{exc}")
                break

        # Wait for debugd to come back online after wake
        try:
            st_woke = _poll_until(lambda: client.get_status(timeout=4.0), wake_timeout_s, poll_interval_s)
        except Exception as exc:
            rec_step(step_prefix, False, f"唤醒后 {wake_timeout_s:.0f}s 内 debugd 未恢复：{exc}")
            break

        if st_woke is None:
            rec_step(step_prefix, False, f"唤醒后 {wake_timeout_s:.0f}s 内未恢复连接")
            break

        # In auto-wake mode the SoC may wake with display still dark; send short power key to light panel
        if int(st_woke.get("inner_display_pwr", 0)) == 0:
            try:
                client.send_input(op="key", name="power", ms=80)
                time.sleep(min(settle_s, 1.0))
                st_woke = client.get_status(timeout=5.0)
            except Exception as exc:
                rec_step(step_prefix, False, f"唤醒后亮屏失败：{exc}")
                break

        woke_pwr = int(st_woke.get("inner_display_pwr", 0))
        rec_step(
            step_prefix,
            disp_off_seen and woke_pwr == 1,
            f"mode={sleep_mode} disp_off={disp_off_seen} woke_inner_pwr={woke_pwr} zc={st_woke.get('zc_flipped_tag')}",
            zc_flipped_tag=st_woke.get("zc_flipped_tag"),
        )

    # 2b. Lock/Wake PMRD race window soak (power off -> wait inside WILL_SLEEP -> power wake -> unlock)
    for rcyc in range(1, max(0, race_wake_cycles) + 1):
        rname = f"race_wake_{rcyc}"
        try:
            client.keepalive(600)
        except Exception:
            pass
        try:
            st_before = client.get_status(timeout=5.0)
            if int(st_before.get("inner_display_pwr", 0) or 0) == 0:
                client.send_input(op="key", name="power", ms=80)
                if settle_s > 0:
                    time.sleep(min(settle_s, 1.0))
                st_before = client.get_status(timeout=5.0)
            zc_before = int(st_before.get("zc_flipped_tag", 0) or 0)
            client.send_input(op="key", name="power", ms=80)
            # Wait for display off
            off_ok = False
            t0 = time.monotonic()
            while time.monotonic() - t0 < 5.0:
                try:
                    st_chk = client.get_status(timeout=2.0)
                    if int(st_chk.get("inner_display_pwr", 1)) == 0:
                        off_ok = True
                        break
                except Exception:
                    off_ok = True
                    break
                time.sleep(min(poll_interval_s, 0.35))
            wait_cur = race_wait_s
            if race_wait_s >= 1.0 and race_wake_cycles >= 2:
                wait_cur = max(0.5, race_wait_s + (rcyc - 2) * 0.25)
            if wait_cur > 0:
                time.sleep(wait_cur)
            fast_sleep = False
            try:
                client.send_input(op="key", name="power", ms=80)
            except Exception:
                # Fast deep-sleep entry may have paused Wi-Fi just before HTTP arrived;
                # let auto-wake resume the SoC cleanly.
                fast_sleep = True
            if settle_s > 0:
                time.sleep(min(settle_s, 1.0))
            st_after = _poll_until(lambda: client.get_status(timeout=4.0), wake_timeout_s, poll_interval_s)
            if st_after is None:
                rec_step(rname, False, f"竞态唤醒后 {wake_timeout_s:.0f}s 内未恢复")
                break
            if int(st_after.get("inner_display_pwr", 0)) == 0:
                client.send_input(op="key", name="power", ms=80)
                if settle_s > 0:
                    time.sleep(min(settle_s, 0.8))
                st_after = client.get_status(timeout=5.0)
            try:
                client.open_url("unlock")
            except Exception:
                pass
            client.send_input(op="swipe", panel="inner", x0=1080, y0=1900, x1=1080, y1=820, ms=240, steps=14)
            if settle_s > 0:
                time.sleep(max(settle_s, 1.8))
            st_live = client.get_status(timeout=5.0)
            zc_after = int(st_live.get("zc_flipped_tag", 0) or 0)
            pwr_after = int(st_live.get("inner_display_pwr", 0) or 0)
            sb_after = int(st_live.get("hot_ui_sb_execs", 0) or 0)
            _, rshot = client.screenshot("inner", scale=2)
            rsh = validate_png_screenshot(rshot)
            if settle_s > 0 and (not rsh["nonblack"]):
                time.sleep(1.5)
                st_live = client.get_status(timeout=5.0)
                zc_after = int(st_live.get("zc_flipped_tag", 0) or 0)
                pwr_after = int(st_live.get("inner_display_pwr", 0) or 0)
                sb_after = int(st_live.get("hot_ui_sb_execs", 0) or 0)
                _, rshot = client.screenshot("inner", scale=2)
                rsh = validate_png_screenshot(rshot)
            if out_dir is not None:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{label}-race-wake-{rcyc}.png").write_bytes(rshot)
            ok = off_ok and pwr_after == 1 and zc_after > zc_before and sb_after == sb_execs_start and rsh["ok"] and rsh["nonblack"]
            rec_step(
                rname,
                ok,
                f"wait={wait_cur:.2f}s fast_sleep={fast_sleep} off={off_ok} pwr={pwr_after} zc={zc_before}->{zc_after} sb={sb_after} nonblack={rsh['nonblack']} luma={rsh['mean_luma']}",
                zc_delta=zc_after - zc_before,
                nonblack=rsh["nonblack"],
            )
        except Exception as exc:
            rec_step(rname, False, f"锁屏唤醒竞态第 {rcyc} 轮异常：{exc}")
            break

    # 3. Post-wake interactive sequence: unlock -> Control Center -> brightness slider commit -> dismiss (x cc_stress_cycles)
    st_pre_interact: dict[str, Any] = {}
    try:
        st_pre_interact = client.get_status(timeout=5.0)
    except Exception:
        pass
    zc_pre_interact = int(st_pre_interact.get("zc_flipped_tag", zc_start) or 0)

    interact_ok = True
    interact_err = ""
    try:
        client.open_url("unlock")
        if settle_s > 0:
            time.sleep(min(settle_s, 0.5))
        client.send_input(op="swipe", panel="inner", x0=1080, y0=1900, x1=1080, y1=820, ms=240, steps=14)
        if settle_s > 0:
            time.sleep(min(settle_s, 0.8))
    except Exception as exc:
        interact_ok = False
        interact_err = f"unlock_swipe 失败：{exc}"

    cc_loops = max(1, cc_stress_cycles)
    for cidx in range(1, cc_loops + 1):
        if not interact_ok:
            break
        cc_ops: list[tuple[str, dict[str, object]]] = [
            ("cc_open", {"op": "swipe", "panel": "inner", "x0": 1980, "y0": 30, "x1": 1980, "y1": 620, "ms": 240, "steps": 12}),
            ("brightness_up", {"op": "swipe", "panel": "inner", "x0": 1760, "y0": 520, "x1": 1760, "y1": 380, "ms": 220, "steps": 10}),
            ("brightness_down", {"op": "swipe", "panel": "inner", "x0": 1760, "y0": 380, "x1": 1760, "y1": 500, "ms": 220, "steps": 10}),
            ("cc_dismiss", {"op": "tap", "panel": "inner", "x": 400, "y": 960, "ms": 60}),
        ]
        for op_name, op_params in cc_ops:
            try:
                client.send_input(**op_params)
                if settle_s > 0:
                    time.sleep(min(settle_s, 0.45 if cc_loops > 1 else 0.8))
            except Exception as exc:
                interact_ok = False
                interact_err = f"{op_name} (第 {cidx}/{cc_loops} 轮) 失败：{exc}"
                break

    if interact_ok and open_url:
        try:
            client.open_url(open_url)
            if settle_s > 0:
                time.sleep(settle_s)
        except Exception as exc:
            interact_ok = False
            interact_err = f"open_url({open_url}) 失败：{exc}"

    rec_step(
        "unlock_and_brightness",
        interact_ok,
        f"已执行上滑解锁 + 控制中心亮度滑块提交与恢复 ({cc_loops} 轮)" if interact_ok else interact_err,
        cc_cycles=cc_loops,
    )

    # 3b. Optional Safari F-03a/F-03b 1080p H.264+AAC video + scroll soak (silent dry=1 safe)
    safari_vid_server: LocalVideoTestServer | None = None
    if safari_video_soak_s > 0:
        try:
            client.keepalive(max(420, int(safari_video_soak_s) + 240))
            client.open_url("unlock")
            if settle_s > 0:
                time.sleep(min(settle_s, 0.5))
            adv_ip = _detect_local_ip_for(client.host, client.port)
            bind_ip = "127.0.0.1" if adv_ip == "127.0.0.1" else "0.0.0.0"
            safari_vid_server = LocalVideoTestServer(bind_ip, adv_ip, duration_s=max(12, int(safari_video_soak_s)))
            vid_url = safari_vid_server.start()
            client.open_url(vid_url)
            # Wait for Safari to actually request the HTML page before interacting
            # (prevents swiping downward on Home Screen and accidentally opening Spotlight).
            load_deadline = time.monotonic() + (12.0 if settle_s > 0 else 0.1)
            while time.monotonic() < load_deadline and safari_vid_server.hits["html"] < 1:
                time.sleep(0.25 if settle_s > 0 else 0.01)
            if safari_vid_server.hits["html"] >= 1:
                # Tap center of video to satisfy WebKit user-gesture audio policy
                client.send_input(op="tap", panel="inner", x=600, y=500, ms=60)
            soak_end = time.monotonic() + safari_video_soak_s
            scrolls = 0
            black_frames = 0
            shot_checks = 0
            while time.monotonic() < soak_end:
                rem = soak_end - time.monotonic()
                time.sleep(min(max(0.1, rem), 4.0 if settle_s > 0 else 0.05))
                if safari_vid_server.hits["html"] >= 1:
                    if scrolls % 2 == 0:
                        client.send_input(op="swipe", panel="inner", x0=1080, y0=1500, x1=1080, y1=850, ms=220, steps=10)
                    else:
                        client.send_input(op="swipe", panel="inner", x0=1080, y0=950, x1=1080, y1=1350, ms=220, steps=10)
                scrolls += 1
                if scrolls in (1, 3) or time.monotonic() >= soak_end:
                    _, sraw = client.screenshot("inner", scale=2)
                    ssh = validate_png_screenshot(sraw)
                    shot_checks += 1
                    if not ssh["ok"] or not ssh["nonblack"]:
                        black_frames += 1
                    if out_dir is not None:
                        out_dir.mkdir(parents=True, exist_ok=True)
                        (out_dir / f"{label}-safari-{shot_checks}.png").write_bytes(sraw)
            st_saf = client.get_status(timeout=5.0)
            sb_saf = int(st_saf.get("hot_ui_sb_execs", 0) or 0)
            saf_ok = (black_frames == 0) and (sb_saf == sb_execs_start) and (safari_vid_server.hits["html"] >= 1)
            rec_step(
                "safari_video_soak",
                saf_ok,
                f"dur={safari_video_soak_s:.0f}s html_hits={safari_vid_server.hits['html']} mp4_hits={safari_vid_server.hits['mp4']} scrolls={scrolls} black_shots={black_frames}/{shot_checks} sb={sb_saf}",
                html_hits=safari_vid_server.hits["html"],
                mp4_hits=safari_vid_server.hits["mp4"],
                black_frames=black_frames,
            )
        except Exception as exc:
            rec_step("safari_video_soak", False, f"Safari 1080p 视听压测异常：{exc}")
        finally:
            if safari_vid_server is not None:
                safari_vid_server.stop()

    # 3c. Optional F-06 CompatSuite earpiece -> speaker cold-start route soak (silent dry=1 safe)
    if compat_audio_soak:
        try:
            client.keepalive(420)
            client.open_url("unlock")
            if settle_s > 0:
                time.sleep(min(settle_s, 0.5))
            client.open_url("zizhancompat://audio/earpiece")
            time.sleep(max(settle_s, 6.0) if settle_s > 0 else 0.05)
            client.open_url("zizhancompat://audio/speaker")
            time.sleep(max(settle_s, 5.0) if settle_s > 0 else 0.05)
            _, ashot = client.screenshot("inner", scale=2)
            ash = validate_png_screenshot(ashot)
            if out_dir is not None:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{label}-compat-audio.png").write_bytes(ashot)
            rec_step(
                "compat_audio_soak",
                ash["ok"] and ash["nonblack"],
                f"已触发 zizhancompat://audio/earpiece -> speaker (nonblack={ash['nonblack']} luma={ash['mean_luma']})",
            )
        except Exception as exc:
            rec_step("compat_audio_soak", False, f"CompatSuite 听筒/双扬路由自动化失败：{exc}")

    # 3d. Optional F-05 / CAM-04 3-lens camera sweep soak
    if compat_camera_soak:
        try:
            client.keepalive(420)
            client.open_url("unlock")
            if settle_s > 0:
                time.sleep(min(settle_s, 0.5))
            client.open_url("zizhancompat://camera/sweep")
            # Wait for any cold-start checks + 1x (1.8s) + 0.6x (1.4s) + front (1.4s) + captures + stop
            time.sleep(16.0 if settle_s > 0 else 0.05)
            _, cshot = client.screenshot("inner", scale=2)
            csh = validate_png_screenshot(cshot)
            if out_dir is not None:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{label}-compat-camera.png").write_bytes(cshot)
            rec_step(
                "compat_camera_soak",
                csh["ok"] and csh["nonblack"],
                f"已触发 zizhancompat://camera/sweep (nonblack={csh['nonblack']} luma={csh['mean_luma']})",
            )
        except Exception as exc:
            rec_step("compat_camera_soak", False, f"CompatSuite 三摄自动化失败：{exc}")

    # 3e. Optional Outer-Screen virtual fold soak (OUTER-04 / OUTER-05 / F-02)
    if outer_fold_soak:
        folded = False
        try:
            client.keepalive(420)
            client.fold("closed")
            folded = True
            time.sleep(max(settle_s, 2.5) if settle_s > 0 else 0.05)
            _, oshot = client.screenshot("outer", scale=2)
            osh = validate_png_screenshot(oshot)
            if out_dir is not None:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{label}-outer-folded.png").write_bytes(oshot)
            # Tap outer screen & test outer power blank/wake
            client.send_input(op="tap", panel="outer", x=540, y=1260, ms=60)
            time.sleep(min(settle_s, 0.8) if settle_s > 0 else 0.02)
            client.send_input(op="key", name="power", ms=80)
            time.sleep(min(settle_s, 1.0) if settle_s > 0 else 0.02)
            client.send_input(op="key", name="power", ms=80)
            time.sleep(max(settle_s, 1.5) if settle_s > 0 else 0.02)
            _, oshot2 = client.screenshot("outer", scale=2)
            osh2 = validate_png_screenshot(oshot2)
            if out_dir is not None:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{label}-outer-post-wake.png").write_bytes(oshot2)
            client.fold("open")
            time.sleep(max(settle_s, 2.0) if settle_s > 0 else 0.05)
            client.fold("auto")
            folded = False
            st_unfold = client.get_status(timeout=5.0)
            unfold_pwr = int(st_unfold.get("inner_display_pwr", 0) or 0)
            if unfold_pwr == 0:
                client.send_input(op="key", name="power", ms=80)
                time.sleep(min(settle_s, 1.0) if settle_s > 0 else 0.02)
                st_unfold = client.get_status(timeout=5.0)
                unfold_pwr = int(st_unfold.get("inner_display_pwr", 0) or 0)
            outer_ok = osh["ok"] and osh["nonblack"] and osh2["ok"] and unfold_pwr == 1
            rec_step(
                "outer_fold_soak",
                outer_ok,
                f"outer={osh['width']}x{osh['height']} nonblack={osh['nonblack']} luma={osh['mean_luma']} post_wake={osh2['nonblack']} unfold_inner_pwr={unfold_pwr}",
                outer_nonblack=osh["nonblack"],
                unfold_inner_pwr=unfold_pwr,
            )
        except Exception as exc:
            rec_step("outer_fold_soak", False, f"外屏虚拟合盖自动化失败：{exc}")
            if folded:
                try:
                    client.fold("auto")
                except Exception:
                    pass

    # Allow delayed telemetry / CoreBrightness commit callbacks to fire before checking liveness
    if settle_s > 0:
        time.sleep(settle_s)

    # 4. Post-interaction liveness check: compositor advancing + SpringBoard not respawned + screenshot valid
    try:
        st_end = client.get_status(timeout=6.0)
        zc_end = int(st_end.get("zc_flipped_tag", 0) or 0)
        sb_execs_end = int(st_end.get("hot_ui_sb_execs", 0) or 0)
        pwr_end = int(st_end.get("inner_display_pwr", 0) or 0)

        comp_ok = (pwr_end == 1) and (zc_end > zc_pre_interact)
        rec_step(
            "compositor_alive",
            comp_ok,
            f"inner_pwr={pwr_end}, zc_flipped_tag {zc_pre_interact} -> {zc_end} (delta={zc_end - zc_pre_interact})",
            zc_delta=zc_end - zc_pre_interact,
        )

        sb_ok = sb_execs_end == sb_execs_start
        rec_step(
            "no_springboard_respawn",
            sb_ok,
            f"hot_ui_sb_execs {sb_execs_start} -> {sb_execs_end}",
            sb_execs_delta=sb_execs_end - sb_execs_start,
        )

        _, raw_shot1 = client.screenshot("inner", scale=2)
        sh1 = validate_png_screenshot(raw_shot1)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{label}-post-wake.png").write_bytes(raw_shot1)
        rec_step(
            "post_wake_screenshot",
            sh1["ok"],
            f"{sh1['bytes']} B png={sh1['valid_png_magic']}",
            bytes=sh1["bytes"],
            valid_png_magic=sh1["valid_png_magic"],
            sha256=sh1["sha256"],
        )
    except Exception as exc:
        rec_step("post_wake_liveness", False, f"交互后探活失败（疑似 backboardd 崩溃或 8s 节流冻屏）：{exc}")

    # 5. Drain klog and run unified klog-doctor + crash-triage gate
    klog_bytes = b""
    try:
        klog_bytes = client.drain_klog(zone=0)
        if out_dir is not None and klog_bytes:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{label}.klog.txt").write_bytes(klog_bytes)
        rec_step("klog_harvest", len(klog_bytes) > 0, f"拉取 {len(klog_bytes)} B 实时日志")
    except Exception as exc:
        rec_step("klog_harvest", False, f"拉取实时 klog 失败：{exc}")

    gate_res: dict[str, Any] | None = None
    if klog_bytes:
        klog_txt = klog_bytes.decode("utf-8", errors="replace")
        if safari_video_soak_s > 0:
            has_wk_audio = bool(re.search(r"ZIZHAN_AUDIO_SESSION:.*WebKit\.GPU", klog_txt))
            has_startio = bool(re.search(r"StartIO\s+result=0", klog_txt))
            has_pool_fallback = bool(re.search(r"fell back \+[1-9]", klog_txt))
            rec_step(
                "safari_klog_evidence",
                (has_wk_audio or has_startio) and not has_pool_fallback,
                f"webkit_audio_hook={has_wk_audio} startio_ok={has_startio} pool_fallback={has_pool_fallback}",
            )
        if compat_audio_soak:
            has_ear = bool(re.search(r"ZIZHAN_COMPAT_AUTO:\s+audio=earpiece\s+status=.*aq_start=0", klog_txt))
            has_spk = bool(re.search(r"ZIZHAN_COMPAT_AUTO:\s+audio=speaker\s+status=.*aq_start=0", klog_txt))
            rec_step(
                "compat_audio_klog_evidence",
                has_ear and has_spk,
                f"earpiece_aq0={has_ear} speaker_aq0={has_spk}",
            )
        if compat_camera_soak:
            m_cam = re.search(r"ZIZHAN_COMPAT_AUTO:\s+camera_sweep\s+([^\r\n]+)", klog_txt)
            cam_pass = bool(m_cam and "pass=1" in m_cam.group(1))
            has_imx = "IMX766 DIAG" in klog_txt
            rec_step(
                "compat_camera_klog_evidence",
                cam_pass,
                f"{m_cam.group(1) if m_cam else 'missing camera_sweep'} imx766_diag={has_imx}",
            )
        gate_res = evaluate_klog_gate(
            klog_bytes,
            label=label,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=allow_jetsam_proc,
            allow_daemon_crash=allow_daemon_crash,
            fail_on_wifi_warn=fail_on_wifi_warn,
        )
        blockers.extend(gate_res["blockers"])

    if reboot_target in ("android", "fastboot"):
        try:
            client.reboot(reboot_target)
            rec_step("clean_reboot", True, f"已下发 reboot target={reboot_target}")
        except Exception as exc:
            rec_step("clean_reboot", False, f"下发 reboot({reboot_target}) 失败：{exc}")

    return _assemble_report(label, "live", steps, blockers, gate_res, st_end if "st_end" in locals() else None)


def _pick_culprit_symbol(card: dict[str, Any]) -> str | None:
    """Prefer the first non-runtime frame symbol (skipping ObjC throw/forwarding wrappers)."""
    runtime_imgs = ("CoreFoundation", "libobjc.A.dylib", "libc++abi.dylib", "libsystem_c.dylib", "libsystem_kernel.dylib")
    for fr in card.get("frames") or []:
        img = str(fr.get("image") or "")
        if img and img not in runtime_imgs:
            return str(fr.get("symbol") or "")
    return card.get("top_symbol")


def _assemble_report(
    label: str,
    mode: str,
    steps: list[dict[str, Any]],
    blockers: list[str],
    gate_res: dict[str, Any] | None,
    final_status: dict[str, Any] | None,
) -> dict[str, Any]:
    verdict = "GO" if not blockers else "BLOCK"
    doctor_doc = (gate_res or {}).get("doctor")
    triage_doc = (gate_res or {}).get("triage")
    warnings = list((gate_res or {}).get("warnings") or [])
    return {
        "schema": SCHEMA,
        "label": label,
        "mode": mode,
        "verdict": verdict,
        "attended_ready": verdict == "GO",
        "blockers": blockers,
        "warnings": warnings,
        "steps": steps,
        "final_status": final_status,
        "doctor_summary": (
            {
                "overall_verdict": doctor_doc.get("overall_verdict"),
                "redline_hits": doctor_doc.get("redlines", {}).get("total_redline_hits"),
                "wifi_dhcp_ack_ms": doctor_doc.get("wifi", {}).get("dhcp_ack_after_ms"),
                "wifi_lost_discover_links": doctor_doc.get("wifi", {}).get("dhcp_lost_discover_links"),
                "clock_jump_max_s": doctor_doc.get("boot_milestones", {}).get("clock_jump_max_s"),
                "redlines": {
                    k: v.get("count", 0)
                    for k, v in doctor_doc.get("redlines", {}).get("categories", {}).items()
                    if v.get("count", 0) > 0
                },
            }
            if doctor_doc
            else None
        ),
        "triage_summary": (
            {
                "crash_count": triage_doc.get("crash_count"),
                "symbolication_tier": triage_doc.get("symbolication_tier"),
                "categories_summary": triage_doc.get("categories_summary"),
                "crashes": [
                    {
                        "process": c.get("process"),
                        "pid": c.get("pid"),
                        "source_kind": c.get("source_kind"),
                        "category": c.get("category"),
                        "summary": c.get("summary"),
                        "top_symbol": _pick_culprit_symbol(c),
                    }
                    for c in triage_doc.get("crashes", [])[:12]
                ],
            }
            if triage_doc
            else None
        ),
    }


def render_gate_markdown(doc: dict[str, Any]) -> str:
    badge = "GO FOR ATTENDED" if doc["verdict"] == "GO" else "BLOCK ATTENDED"
    lines = [
        f"# 人工验收前无人准入闸门报告（`{doc['label']}`）",
        "",
        f"- **准入结论**：**`{badge}`**（模式：`{doc['mode']}`）",
    ]
    ds = doc.get("doctor_summary")
    ts = doc.get("triage_summary")
    if ds:
        lines.append(
            f"- **klog-doctor**：`{ds['overall_verdict']}`（红线命中 `{ds['redline_hits']}`，"
            f"Wi-Fi DHCP ack=`{ds['wifi_dhcp_ack_ms']}` ms / lost-discover=`{ds['wifi_lost_discover_links']}`，"
            f"墙钟最大跳变=`{ds['clock_jump_max_s']}` s）"
        )
    if ts:
        lines.append(
            f"- **crash-triage**：捕获崩溃 **`{ts['crash_count']}`** 条（符号化：`{ts['symbolication_tier']}`）"
        )

    if doc["blockers"]:
        lines.extend(["", "> [!CAUTION]", "> **拦截原因（修复并重跑全绿前不要进入人工验收）：**"])
        for b in doc["blockers"]:
            lines.append(f"> - {b}")
    if doc["warnings"]:
        lines.extend(["", "> [!WARNING]"])
        for w in doc["warnings"]:
            lines.append(f"> - {w}")

    if doc["steps"]:
        lines.extend(["", "## 1. 无人交互剧本步骤", "", "| 步骤 | 结果 | 观测摘要 |", "| --- | --- | --- |"])
        for st in doc["steps"]:
            detail_clean = str(st["detail"]).replace("|", "\\|")
            lines.append(f"| `{st['step']}` | **`{st['status']}`** | {detail_clean} |")

    if ts and ts.get("crashes"):
        lines.extend(
            [
                "",
                "## 2. 捕获崩溃摘要",
                "",
                "| 进程 | 来源 | 分类 | 摘要 / 首帧符号 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for c in ts["crashes"]:
            sym_s = f" (`{c['top_symbol']}`)" if c.get("top_symbol") else ""
            desc = (str(c.get("summary") or "") + sym_s).replace("|", "\\|")
            lines.append(f"| `{c['process']}[{c['pid']}]` | `{c['source_kind']}` | `{c['category']}` | {desc} |")

    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Unattended pre-attended interactive soak and unified klog-doctor + crash-triage gate."
    )
    p.add_argument("--klog-only", help="Run offline unified gate on an existing klog file without touching a phone")
    p.add_argument("--host", default="", help="Phone LAN IP running zizhan_debugd=1 (or auto-discover)")
    p.add_argument("--port", type=int, default=8089, help="debugd HTTP port (default 8089)")
    p.add_argument("--token-file", default="", help="Bearer token file (default $ZIZHAN_SRC/work/.zizhan-dbg-token)")
    p.add_argument("--label", default="", help="Report label")
    p.add_argument("--out-dir", default="", help="Directory to save screenshots and harvested klog")
    p.add_argument("--boot-timeout", type=float, default=90.0, help="Seconds to wait for debugd ready")
    p.add_argument(
        "--sleep-mode",
        choices=("auto-wake", "display-toggle"),
        default="auto-wake",
        help="auto-wake: real deep sleep woken by zizhan_sleep_wake_s; display-toggle: power key off/on",
    )
    p.add_argument("--sleep-seconds", type=float, default=15.0, help="Seconds to stay asleep/dark per cycle")
    p.add_argument("--sleep-cycles", type=int, default=1, help="Number of sleep-wake cycles (default 1)")
    p.add_argument("--wake-timeout", type=float, default=45.0, help="Seconds to wait for debugd after wake")
    p.add_argument("--poll-interval", type=float, default=1.0, help="Polling interval in seconds")
    p.add_argument("--settle-seconds", type=float, default=1.5, help="Settle wait after wake/interactions")
    p.add_argument("--open-url", default="", help="Optional URL scheme to open via /api/open after unlock")
    p.add_argument("--race-wake-cycles", type=int, default=0, help="Lock->wait(race-wait-s)->wake->unlock cycles")
    p.add_argument("--race-wait-s", type=float, default=3.6, help="Seconds to wait after screen-off before wake (default 3.6)")
    p.add_argument("--cc-stress-cycles", type=int, default=1, help="Control Center + brightness slider stress cycles (default 1)")
    p.add_argument("--safari-video-soak-s", type=float, default=0.0, help="Run Safari 1080p+AAC video + scroll soak for N seconds")
    p.add_argument("--compat-audio-soak", action="store_true", help="Run ZizhanCompatSuite earpiece->speaker route soak (silent dry=1 safe)")
    p.add_argument("--compat-camera-soak", action="store_true", help="Run ZizhanCompatSuite 3-lens camera capture sweep")
    p.add_argument("--outer-fold-soak", action="store_true", help="Run outer-screen virtual fold + screenshot + power wake soak")
    p.add_argument("--full-soak", action="store_true", help="Enable full unattended soak (race=3, cc=10, safari=30s, audio, camera, outer)")
    p.add_argument("--allow-attended", action="store_true", help="Allow user_present=1 instead of enforcing silent unattended mode")
    p.add_argument("--reboot-target", choices=("none", "android", "fastboot"), default="none", help="Optional clean reboot after gate")
    p.add_argument("--dsc-dir", default=os.environ.get("ZIZHAN_DSC_DIR", ""), help="Optional extracted 22H374 DSC directory")
    p.add_argument("--dsc-file", default=os.environ.get("ZIZHAN_DSC", ""), help="Optional 22H374 dyld_shared_cache file")
    p.add_argument("--kernel", default="", help="Optional XNU kernel Mach-O for panic symbolication")
    p.add_argument("--allow-jetsam-proc", default=None, help="Regex exempted from Jetsam redline")
    p.add_argument("--allow-daemon-crash", default=None, help="Regex exempted from core_daemon_crash/launchd_throttle")
    p.add_argument("--fail-on-wifi-warn", action="store_true", help="Also BLOCK on mild Wi-Fi DHCP lost-discover warnings")
    p.add_argument("--json", dest="json_out", help="Write scrubbed JSON gate report")
    p.add_argument("--md", dest="md_out", help="Write scrubbed Markdown gate report")
    p.add_argument("--quiet", action="store_true", help="Suppress Markdown stdout")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    dsc_dir = Path(args.dsc_dir) if args.dsc_dir else None
    dsc_file = Path(args.dsc_file) if args.dsc_file else None
    kernel_path = Path(args.kernel) if args.kernel else None
    token = ""

    if args.klog_only:
        kp = Path(args.klog_only)
        if not kp.is_file():
            parser.error(f"klog file not found: {kp}")
        label = args.label or kp.stem
        gate_res = evaluate_klog_gate(
            kp.read_bytes(),
            label=label,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            fail_on_wifi_warn=args.fail_on_wifi_warn,
        )
        doc = _assemble_report(label, "klog-only", [], list(gate_res["blockers"]), gate_res, None)
    else:
        host = args.host.strip() if args.host else ZCTL.discover_host(DEFAULT_SRC)
        token = ZCTL.load_token(args, DEFAULT_SRC)
        client = SmokeHttpClient(host=host, port=args.port, token=token)
        label = args.label or "pre-attended-smoke"
        out_dir = Path(args.out_dir) if args.out_dir else None
        race_wake_cycles = args.race_wake_cycles
        cc_stress_cycles = args.cc_stress_cycles
        safari_video_soak_s = args.safari_video_soak_s
        compat_audio_soak = args.compat_audio_soak
        compat_camera_soak = args.compat_camera_soak
        outer_fold_soak = args.outer_fold_soak
        if args.full_soak:
            if race_wake_cycles == 0:
                race_wake_cycles = 3
            if cc_stress_cycles <= 1:
                cc_stress_cycles = 10
            if safari_video_soak_s <= 0:
                safari_video_soak_s = 30.0
            compat_audio_soak = True
            compat_camera_soak = True
            outer_fold_soak = True
        doc = run_live_smoke(
            client,
            label=label,
            out_dir=out_dir,
            boot_timeout_s=args.boot_timeout,
            sleep_mode=args.sleep_mode,
            sleep_seconds=args.sleep_seconds,
            sleep_cycles=args.sleep_cycles,
            wake_timeout_s=args.wake_timeout,
            poll_interval_s=args.poll_interval,
            settle_s=args.settle_seconds,
            open_url=args.open_url,
            race_wake_cycles=race_wake_cycles,
            race_wait_s=args.race_wait_s,
            cc_stress_cycles=cc_stress_cycles,
            safari_video_soak_s=safari_video_soak_s,
            compat_audio_soak=compat_audio_soak,
            compat_camera_soak=compat_camera_soak,
            outer_fold_soak=outer_fold_soak,
            allow_attended=args.allow_attended,
            reboot_target=args.reboot_target,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            fail_on_wifi_warn=args.fail_on_wifi_warn,
        )

    extra_secrets = (token,) if token else ()
    clean_json = DOCTOR.scrub_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", extra_secrets=extra_secrets)
    clean_md = DOCTOR.scrub_text(render_gate_markdown(doc), extra_secrets=extra_secrets)

    if args.json_out:
        pj = Path(args.json_out)
        pj.parent.mkdir(parents=True, exist_ok=True)
        pj.write_text(clean_json, encoding="utf-8")
    if args.md_out:
        pm = Path(args.md_out)
        pm.parent.mkdir(parents=True, exist_ok=True)
        pm.write_text(clean_md, encoding="utf-8")
    if not args.quiet:
        sys.stdout.write(clean_md)
    return 0 if doc["verdict"] == "GO" else 1


if __name__ == "__main__":
    raise SystemExit(main())
