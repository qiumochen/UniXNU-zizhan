#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-apps-deep-net10.py (UAT-46/48/54/55/57)."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import stat
import struct
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import urllib.parse
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-apps-deep-net10.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_apps_deep_net10_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_png_bytes(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for _y in range(height):
        rows.append(0)
        rows.extend(bytes(rgb) * width)
    idat = zlib.compress(bytes(rows))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_dark_mode_ui_png_bytes(width: int = 180, height: int = 160) -> bytes:
    """Build a synthetic dark-mode Files.app PNG: ~98.5% black + crisp interior floating tab pill."""
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            # Interior floating dark-mode pill (outside 2.5% edge margin) with bright label pixels
            if 6 <= x <= 12 and 52 <= y <= 108:
                if 8 <= x <= 10 and (y % 4 != 0):
                    rows.extend((150, 155, 160))
                else:
                    rows.extend((42, 44, 48))
            elif x == width - 2 and 48 <= y <= 112:
                rows.extend((220, 220, 220))
            else:
                rows.extend((0, 0, 0))
    idat = zlib.compress(bytes(rows))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_edge_only_blank_png_bytes(width: int = 180, height: int = 160) -> bytes:
    """Build a blank sleep/splash PNG with ONLY top status bar & bottom home indicator."""
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            if (y < 3 and (x < 25 or x > width - 20)) or (y >= height - 2 and 60 <= x <= 120):
                rows.extend((200, 200, 200))
            else:
                rows.extend((0, 0, 0))
    idat = zlib.compress(bytes(rows))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_minimal_arm64_macho(*, rpaths: tuple[str, ...] = ("/usr/lib/swift",)) -> bytes:
    """Build a minimal valid thin arm64 iOS Mach-O with 4K header padding for offline preflight tests."""
    # LC_SEGMENT_64 (__TEXT) with 1 section at offset 4096 (leaves ample header padding for 4K signing)
    segname = b"__TEXT".ljust(16, b"\x00")
    sectname = b"__text".ljust(16, b"\x00")
    sect = struct.pack(
        "<16s16sQQIIIIIIII",
        sectname,
        segname,
        0x100001000,
        64,
        4096,
        2,
        0,
        0,
        0x80000400,
        0,
        0,
        0,
    )
    lc_seg_size = 72 + len(sect)
    lc_seg = (
        struct.pack(
            "<II16sQQQQIIII",
            0x19,  # LC_SEGMENT_64
            lc_seg_size,
            segname,
            0x100000000,
            8192,
            0,
            4160,
            5,
            5,
            1,
            0,
        )
        + sect
    )

    # LC_BUILD_VERSION: platform=2 (iOS), minos=15.0.0, sdk=18.0.0, ntools=0
    lc_build = struct.pack("<IIIIII", 0x32, 24, 2, (15 << 16), (18 << 16), 0)

    cmds = [lc_seg, lc_build]
    for rp in rpaths:
        raw = rp.encode("utf-8") + b"\x00"
        pad_len = ((12 + len(raw) + 7) // 8) * 8
        lc_rpath = struct.pack("<III", 0x8000001C, pad_len, 12) + raw + (b"\x00" * (pad_len - 12 - len(raw)))
        cmds.append(lc_rpath)

    cmd_blob = b"".join(cmds)
    hdr = struct.pack(
        "<IIIIIIII",
        0xFEEDFACF,  # MH_MAGIC_64
        0x0100000C,  # CPU_TYPE_ARM64
        0,
        2,  # MH_EXECUTE
        len(cmds),
        len(cmd_blob),
        0,
        0,
    )
    body = bytearray(4160)
    body[: len(hdr)] = hdr
    body[len(hdr) : len(hdr) + len(cmd_blob)] = cmd_blob
    return bytes(body)


def _make_fake_ipa(
    path: Path,
    *,
    app_name: str,
    bundle_id: str,
    executable: str,
    rpaths: tuple[str, ...] = ("/usr/lib/swift",),
    flt_enable_impeller: bool | None = None,
) -> Path:
    plist_obj: dict[str, object] = {
        "CFBundleIdentifier": bundle_id,
        "CFBundleExecutable": executable,
        "CFBundleShortVersionString": "1.0.0",
        "MinimumOSVersion": "15.0",
        "UIDeviceFamily": [1, 2],
    }
    if flt_enable_impeller is not None:
        plist_obj["FLTEnableImpeller"] = flt_enable_impeller
    plist_bytes = plistlib.dumps(plist_obj)
    macho = _make_minimal_arm64_macho(rpaths=rpaths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"Payload/{app_name}.app/Info.plist", plist_bytes)
        zf.writestr(f"Payload/{app_name}.app/{executable}", macho)
    return path


def _make_fake_boot_image(
    root: Path,
    *,
    name: str = "wave-apps-deep-silent-test",
    toml_args: str = "-v keepsyms=1 cpus=8 pong_gpu_pool_mib=1536 pong_autoreset=420",
    chosen_args: str = "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
) -> Path:
    img_dir = root / name
    stage_dir = img_dir / "stage/EFI/UniXNU"
    stage_dir.mkdir(parents=True, exist_ok=True)
    img = img_dir / "pong-xnu-initial.img"
    img.write_bytes(b"ANDROID!FAKEBOOTIMAGE")
    (stage_dir / "unixnu.toml").write_text(f'args = "{toml_args}"\n', encoding="utf-8")
    (root / f"{name}.chosen-bootargs.txt").write_text(chosen_args + "\0", encoding="utf-8")
    return img


def _make_fake_boot_sh(path: Path, *, rc: int = 0, out_text: str = "BOOT OK") -> Path:
    script = (
        "#!/bin/bash\n"
        'echo "NO_RETRY=${ZIZHAN_BOOT_NO_RETRY:-}" >> "' + str(path.with_suffix(".calls")) + '"\n'
        f'echo "{out_text}"\n'
        f"exit {rc}\n"
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class _MockDeviceCluster:
    """Real loopback HTTP `:8088` (ZizhanInstaller) + `:8089` (zizhand) mock servers."""

    def __init__(
        self,
        *,
        kobi_impeller_boundary: bool = False,
        kobi_runtime_sigabrt: bool = False,
        delta_no_jit_sigtrap: bool = False,
        delta_sigsegv: bool = False,
        ppsspp_black_canvas: bool = False,
        files_dark_mode_ui: bool = False,
        boot_args_ufs_echo: bool = False,
        wake_display_lag_polls: int = 0,
        wake_fail_round: int | None = None,
        inject_redline: str | None = None,
        bo_fell_back: int = 0,
        inject_ufs_timeout: bool = False,
        inject_ui_core_crash: bool = False,
        power_key_409_plan: dict[int, int] | None = None,
    ) -> None:
        self.kobi_impeller_boundary = kobi_impeller_boundary
        self.kobi_runtime_sigabrt = kobi_runtime_sigabrt
        self.delta_no_jit_sigtrap = delta_no_jit_sigtrap
        self.delta_sigsegv = delta_sigsegv
        self.ppsspp_black_canvas = ppsspp_black_canvas
        self.files_dark_mode_ui = files_dark_mode_ui
        self.boot_args_ufs_echo = boot_args_ufs_echo
        self.wake_display_lag_polls = wake_display_lag_polls
        self.wake_fail_round = wake_fail_round
        self.inject_redline = inject_redline
        self.bo_fell_back = bo_fell_back
        self.inject_ufs_timeout = inject_ufs_timeout
        self.inject_ui_core_crash = inject_ui_core_crash
        self.power_key_409_remaining: dict[int, int] = dict(power_key_409_plan or {})

        self.lock = threading.Lock()
        self.uploaded: dict[str, bytes] = {}
        self.installed: list[str] = []
        self.opened: list[str] = []
        self.inputs: list[dict[str, str]] = []
        self.wake_count = 0
        self.sleep_wake_round = 0
        self.round_status_polls = 0
        self.current_app = ""
        self.shot_seq = 0
        self.klog_lines: list[str] = [
            "Darwin Kernel Version 24.6.0: arm64",
            "Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages",
            "PongWifi: runtime link=up ip=10.0.0.42",
            f"PONG GPU BO: m2 120 x 140 us (max 1800); pool 1536 MiB, in use 480 peak 640, pooled +120 fell back +{bo_fell_back}, scattered +0",
            "PONG ZC: frames=1400 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
        ]
        if boot_args_ufs_echo:
            self.klog_lines.append(
                "com.apple.xpc.launchd|2026-12-21 11:30:52.335087 <Notice>: boot-args = -v cpus=8 "
                "pong_ufs_readwrite=1 ml-timeout-lock-panic-scale=40 pong_autoreset=420"
            )
        if inject_redline:
            self.klog_lines.append(inject_redline)
        if inject_ufs_timeout:
            self.klog_lines.append("PongUFS: cmd timeout slot=3 req=0x12")
        if inject_ui_core_crash:
            self.klog_lines.append(
                "com.apple.xpc.launchd|2026-12-22 15:56:40.100000 (system/com.apple.SpringBoard [7]) "
                "<Notice>: exited due to SIGSEGV | sent by exc handler[7], ran for 95000ms"
            )

        self.installer_srv: ThreadingHTTPServer | None = None
        self.debugd_srv: ThreadingHTTPServer | None = None
        self.installer_port = 0
        self.debugd_port = 0

    def _klog_bytes(self) -> bytes:
        with self.lock:
            return ("\n".join(self.klog_lines) + "\n").encode("utf-8")

    def _append_klog(self, *lines: str) -> None:
        with self.lock:
            self.klog_lines.extend(lines)

    def start(self) -> None:
        cluster = self

        class InstallerHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/status":
                    with cluster.lock:
                        q_ipas = sorted(cluster.uploaded.keys())
                        q_sizes = {k: len(v) for k, v in cluster.uploaded.items()}
                    body = json.dumps(
                        {
                            "ok": True,
                            "queued_ipas": q_ipas,
                            "queued_sizes": q_sizes,
                            "count": len(q_ipas),
                            "busy": False,
                            "free_bytes": 10 * 1024 * 1024 * 1024,
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_PUT(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                name = (qs.get("name") or [""])[0]
                clen = int(self.headers.get("Content-Length", "0") or "0")
                data = self.rfile.read(clen) if clen > 0 else b""
                if parsed.path == "/upload" and name:
                    with cluster.lock:
                        cluster.uploaded[name] = data
                    body = b"UPLOADED:" + name.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(400)
                self.end_headers()

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                name = (qs.get("name") or [""])[0]
                if parsed.path == "/install" and name:
                    with cluster.lock:
                        data = cluster.uploaded.get(name)
                    if not data:
                        self.send_response(404)
                        self.end_headers()
                        return
                    bid = "com.example.app"
                    try:
                        import io

                        with zipfile.ZipFile(io.BytesIO(data)) as zf:
                            infos = [n for n in zf.namelist() if n.endswith(".app/Info.plist") and n.count("/") == 2]
                            if infos:
                                pl = plistlib.loads(zf.read(infos[0]))
                                bid = str(pl.get("CFBundleIdentifier") or bid)
                    except Exception:
                        pass
                    with cluster.lock:
                        cluster.installed.append(bid)
                    cluster._append_klog(f"ZIZHAN_IPA_INSTALLER: INSTALL bundle={bid} ok=1 page_bytes=4096")
                    body = f"INSTALLED:{bid}".encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        class DebugdHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path in ("/api/status", "/health"):
                    with cluster.lock:
                        cur_round = cluster.sleep_wake_round
                        cluster.round_status_polls += 1
                        disp_pwr = (
                            0
                            if (
                                cluster.wake_display_lag_polls > 0
                                and cur_round > 0
                                and cluster.round_status_polls <= cluster.wake_display_lag_polls
                            )
                            else 1
                        )
                    if cluster.wake_fail_round is not None and cur_round == cluster.wake_fail_round:
                        self.send_response(503)
                        self.end_headers()
                        return
                    klen = len(cluster._klog_bytes())
                    body = json.dumps(
                        {
                            "ok": True,
                            "uptime_ms": 95000,
                            "klog_total_bytes": klen,
                            "autoreset_rem_s": 320,
                            "inner_display_pwr": disp_pwr,
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/api/klog":
                    since = int((qs.get("since") or ["0"])[0])
                    raw = cluster._klog_bytes()
                    chunk = raw[since:] if since < len(raw) else b""
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("X-Zizhan-Next-Seq", str(len(raw)))
                    self.send_header("X-Zizhan-Total-Seq", str(len(raw)))
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                if parsed.path == "/api/screenshot":
                    with cluster.lock:
                        cluster.shot_seq += 1
                        seq = cluster.shot_seq
                        cur_app = cluster.current_app
                    if cluster.ppsspp_black_canvas and cur_app == "bundle:org.ppsspp.ppsspp":
                        png = _make_png_bytes(48, 48, (0, 0, 0))
                    elif cluster.files_dark_mode_ui and cur_app == "bundle:com.apple.DocumentsApp":
                        png = _make_dark_mode_ui_png_bytes(180, 160)
                    else:
                        rgb = (40 + (seq * 13) % 140, 90, 150)
                        png = _make_png_bytes(48, 48, rgb)
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                clen = int(self.headers.get("Content-Length", "0") or "0")
                if clen > 0:
                    _ = self.rfile.read(clen)
                if parsed.path == "/api/open":
                    target = (qs.get("target") or [""])[0]
                    with cluster.lock:
                        cluster.opened.append(target)
                        if target == "wake":
                            cluster.wake_count += 1
                        elif target.startswith("bundle:"):
                            cluster.current_app = target
                    if target == "bundle:opensource.kobi" and cluster.kobi_impeller_boundary:
                        cluster._append_klog(
                            "Runner[512]: Impeller opt-out unavailable.",
                            "Runner[512]: Could not create Metal Impeller Context.",
                            "Pong UI crash: Runner[512] abort ns=10 code=0xdeadbeef "
                            "pc=0x104002222 lr=0x104002200 sp=0x16f000000 cache_slide=0x10000000 "
                            "why=FlutterDarwinContextMetalImpeller",
                        )
                    elif target == "bundle:opensource.kobi" and cluster.kobi_runtime_sigabrt:
                        cluster._append_klog(
                            "Pong Metal: real Vulkan-backed device created status=0x0",
                            "com.apple.xpc.launchd|2026-12-22 15:56:15.163276 "
                            "(user/501/UIKitApplication:opensource.kobi[c469][rb-legacy] [396]) "
                            "<Notice>: exited due to SIGABRT | sent by Runner[396], ran for 3584ms",
                        )
                    elif target == "bundle:com.rileytestut.Delta" and cluster.delta_no_jit_sigtrap:
                        cluster._append_klog(
                            "com.apple.xpc.launchd|2026-12-22 15:56:30.331416 "
                            "(user/501/UIKitApplication:com.rileytestut.Delta[0d30][rb-legacy] [407]) "
                            "<Notice>: exited due to SIGTRAP | sent by exc handler[407], ran for 550ms",
                        )
                    elif target == "bundle:com.rileytestut.Delta" and cluster.delta_sigsegv:
                        cluster._append_klog(
                            "com.apple.xpc.launchd|2026-12-22 15:56:30.331416 "
                            "(user/501/UIKitApplication:com.rileytestut.Delta[0d30][rb-legacy] [407]) "
                            "<Notice>: exited due to SIGSEGV | sent by exc handler[407], ran for 550ms",
                        )
                    elif target == "zizhancompat://fileops":
                        cluster._append_klog(
                            "ZIZHAN_COMPAT_FILEOPS: ok=1 mkdir=1 rename=1 zip_bytes=4120 unzip_ok=1 del=1"
                        )
                    elif target.startswith("zizhancompat://dirtywrite"):
                        cluster._append_klog("ZIZHAN_COMPAT_DIRTYWRITE: ok=1 bytes=16777216 elapsed_ms=145")
                    elif target == "zizhancompat://fullsmoke":
                        fs_json = json.dumps({"ok": True, "passed": 9, "total": 9, "checks": {"fileops": True}})
                        cluster._append_klog(f"ZIZHAN_COMPAT_FULLSMOKE: {fs_json}")
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path in ("/api/keepalive", "/api/input", "/api/reboot"):
                    if parsed.path == "/api/input":
                        with cluster.lock:
                            inp = {k: v[0] for k, v in qs.items()}
                            cluster.inputs.append(inp)
                            if inp.get("op") == "key" and inp.get("name") == "power":
                                next_round = cluster.sleep_wake_round + 1
                                rem_409 = cluster.power_key_409_remaining.get(next_round, 0)
                                if rem_409 > 0:
                                    cluster.power_key_409_remaining[next_round] = rem_409 - 1
                                    body = b'{"ok":false,"error":"busy"}'
                                    self.send_response(409)
                                    self.send_header("Content-Length", str(len(body)))
                                    self.end_headers()
                                    self.wfile.write(body)
                                    return
                                cluster.sleep_wake_round += 1
                                cluster.round_status_polls = 0
                                cluster.current_app = ""
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        self.installer_srv = ThreadingHTTPServer(("127.0.0.1", 0), InstallerHandler)
        self.debugd_srv = ThreadingHTTPServer(("127.0.0.1", 0), DebugdHandler)
        self.installer_port = int(self.installer_srv.server_address[1])
        self.debugd_port = int(self.debugd_srv.server_address[1])
        threading.Thread(target=self.installer_srv.serve_forever, daemon=True).start()
        threading.Thread(target=self.debugd_srv.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.installer_srv is not None:
            self.installer_srv.shutdown()
            self.installer_srv.server_close()
        if self.debugd_srv is not None:
            self.debugd_srv.shutdown()
            self.debugd_srv.server_close()


class TestRunWaveAppsDeepNet10(unittest.TestCase):
    def test_1_hygiene_and_safety_invariants(self) -> None:
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in (
            chr(47) + "Users" + chr(47),
            "192" + ".168.",
            "zizhancompat://audio",
            "zizhancompat://haptics",
        ):
            self.assertNotIn(forbidden, src)
        for required in (
            "zizhan_boot_guards.py",
            "--require-silent-bootargs",
            "ZIZHAN_BOOT_NO_RETRY",
            "--pre-reset-dwc3",
            "wait-android.py",
            "HONEST_BOUNDARY_IMPELLER_ONLY",
        ):
            self.assertIn(required, src)

    def test_2_dry_run_passes_synthetic_and_real_silent_image_if_present(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            sb_ipa = _make_fake_ipa(
                root / "sameboy_repacked.ipa",
                app_name="SameBoy",
                bundle_id="com.github.liji32.sameboy.ios",
                executable="SameBoy",
                rpaths=("/usr/lib/swift",),
            )
            kobi_ipa = _make_fake_ipa(
                root / "kobi_noimpeller.ipa",
                app_name="Runner",
                bundle_id="opensource.kobi",
                executable="Runner",
                rpaths=("/usr/lib/swift",),
                flt_enable_impeller=False,
            )
            out_dir = root / "out"
            rc = mod.run_wave_main(
                [
                    "--image",
                    str(img),
                    "--sameboy-ipa",
                    str(sb_ipa),
                    "--kobi-ipa",
                    str(kobi_ipa),
                    "--out",
                    str(out_dir),
                    "--dry-run",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertFalse((out_dir / "summary.json").exists())

            # Real prepackaged silent image check if present on this host
            zsrc = Path(os.environ.get("ZIZHAN_SRC", str(ROOT.parent)))
            real_img = zsrc / "out/unattended-v70-tier1-silent/pong-xnu-initial.img"
            if real_img.is_file():
                rc_real = mod.run_wave_main(
                    [
                        "--image",
                        str(real_img),
                        "--sameboy-ipa",
                        str(sb_ipa),
                        "--kobi-ipa",
                        str(kobi_ipa),
                        "--out",
                        str(root / "out-real"),
                        "--dry-run",
                    ]
                )
                self.assertEqual(rc_real, 0)

    def test_3_dry_run_hard_refuses_5_classes_of_unsafe_images_and_bad_ipas(self) -> None:
        mod = _load_mod()
        unsafe_cases = [
            (
                "audible_attended",
                "-v cpus=8 pong_autoreset=420",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=1",
            ),
            (
                "bare_attended_flag",
                "-v cpus=8 pong_autoreset=420 attended=1",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            ),
            (
                "non8_cpus_4",
                "-v cpus=4 pong_autoreset=420",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            ),
            (
                "missing_autoreset",
                "-v cpus=8",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            ),
            (
                "autoreset_out_of_range_low",
                "-v cpus=8 pong_autoreset=90",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            ),
            (
                "autoreset_out_of_range_high",
                "-v cpus=8 pong_autoreset=1200",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1",
            ),
            (
                "missing_pulse_dry",
                "-v cpus=8 pong_autoreset=420",
                "zizhan_debugd=1 zizhan_haptics_dry=1",
            ),
            (
                "haptics_dry_zero",
                "-v cpus=8 pong_autoreset=420",
                "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=0",
            ),
        ]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for label, toml_args, chosen_args in unsafe_cases:
                img = _make_fake_boot_image(root, name=label, toml_args=toml_args, chosen_args=chosen_args)
                ok, reason, _ = mod.verify_silent_wave_image(img)
                self.assertFalse(ok, f"{label} must be refused by verify_silent_wave_image")
                rc = mod.run_wave_main(
                    [
                        "--image",
                        str(img),
                        "--skip-uat54",
                        "--skip-uat55",
                        "--out",
                        str(root / f"out-{label}"),
                        "--dry-run",
                    ]
                )
                self.assertEqual(rc, 2, f"{label} must exit rc=2 on --dry-run (reason={reason})")

            # Bad IPA prechecks: SameBoy missing /usr/lib/swift rpath & kobi missing FLTEnableImpeller=False
            good_img = _make_fake_boot_image(root, name="good-for-ipa-test")
            bad_sb = _make_fake_ipa(
                root / "bad_sameboy.ipa",
                app_name="SameBoy",
                bundle_id="com.github.liji32.sameboy.ios",
                executable="SameBoy",
                rpaths=(),
            )
            bad_kobi = _make_fake_ipa(
                root / "bad_kobi.ipa",
                app_name="Runner",
                bundle_id="opensource.kobi",
                executable="Runner",
                rpaths=("/usr/lib/swift",),
                flt_enable_impeller=True,
            )
            self.assertEqual(
                mod.run_wave_main(
                    [
                        "--image",
                        str(good_img),
                        "--sameboy-ipa",
                        str(bad_sb),
                        "--skip-uat55",
                        "--dry-run",
                    ]
                ),
                2,
            )
            self.assertEqual(
                mod.run_wave_main(
                    [
                        "--image",
                        str(good_img),
                        "--skip-uat54",
                        "--kobi-ipa",
                        str(bad_kobi),
                        "--dry-run",
                    ]
                ),
                2,
            )

    def test_4_no_fastboot_zero_retry_circuit_breaker_with_fake_boot_sh(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            fake_boot = _make_fake_boot_sh(
                root / "fake-boot.sh",
                rc=1,
                out_text="NO_FASTBOOT (ZIZHAN_BOOT_NO_RETRY=1; aborting)",
            )
            out_dir = root / "wave-no-fb"

            def _cmd_proxy(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                self.assertGreater(timeout, 0)
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 295}}),
                        stderr="",
                    )
                if "usbkick.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if str(fake_boot) in joined:
                    return mod._default_run_cmd(cmd, env=env, timeout=timeout)
                raise AssertionError(f"unexpected command after NO_FASTBOOT: {cmd}")

            rc = mod.run_wave_main(
                [
                    "--image",
                    str(img),
                    "--out",
                    str(out_dir),
                    "--boot-via",
                    "boot-sh",
                    "--boot-sh",
                    str(fake_boot),
                    "--skip-uat54",
                    "--skip-uat55",
                ],
                run_cmd_fn=_cmd_proxy,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 1)
            call_log = fake_boot.with_suffix(".calls").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(call_log, ["NO_RETRY=1"], "boot.sh must run exactly once with ZIZHAN_BOOT_NO_RETRY=1")

            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "NO_FASTBOOT")
            self.assertTrue(summary["no_retry_aborted"])
            self.assertEqual(summary["boot_sh_rc"], 1)

            # Also verify --boot-via usb-attach zero-retry circuit breaker
            out_dir2 = root / "wave-no-fb-usb-attach"
            ua_calls = 0

            def _usb_attach_proxy(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                nonlocal ua_calls
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 290}}),
                        stderr="",
                    )
                if "usbkick.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if "usb-attach.py" in joined:
                    ua_calls += 1
                    self.assertEqual(env.get("ZIZHAN_BOOT_NO_RETRY"), "1")
                    return SimpleNamespace(returncode=1, stdout="", stderr="NO_FASTBOOT")
                raise AssertionError(f"unexpected command after usb-attach NO_FASTBOOT: {cmd}")

            rc2 = mod.run_wave_main(
                [
                    "--image",
                    str(img),
                    "--out",
                    str(out_dir2),
                    "--boot-via",
                    "usb-attach",
                    "--skip-uat54",
                    "--skip-uat55",
                ],
                run_cmd_fn=_usb_attach_proxy,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc2, 1)
            self.assertEqual(ua_calls, 1)
            s2 = json.loads((out_dir2 / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s2["status"], "NO_FASTBOOT")
            self.assertTrue(s2["no_retry_aborted"])

    def test_5_mock_8088_8089_full_five_stages_pass(self) -> None:
        mod = _load_mod()
        cluster = _MockDeviceCluster()
        cluster.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                img = _make_fake_boot_image(root)
                fake_boot = _make_fake_boot_sh(root / "fake-boot-ok.sh", rc=0, out_text="BOOTED_IOS")
                sb_ipa = _make_fake_ipa(
                    root / "sameboy_ios_v1.0.5-repacked.ipa",
                    app_name="SameBoy",
                    bundle_id="com.github.liji32.sameboy.ios",
                    executable="SameBoy",
                    rpaths=("/usr/lib/swift",),
                )
                kobi_ipa = _make_fake_ipa(
                    root / "kobi-v0.0.22-nosign-noimpeller-repacked.ipa",
                    app_name="Runner",
                    bundle_id="opensource.kobi",
                    executable="Runner",
                    rpaths=("/usr/lib/swift",),
                    flt_enable_impeller=False,
                )
                out_dir = root / "wave-full-pass"
                cmd_history: list[str] = []

                def _cmd_proxy(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                    joined = " ".join(cmd)
                    cmd_history.append(joined)
                    if "daily-use-regression.py" in joined:
                        return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                    if "lan-rescue.py" in joined:
                        return SimpleNamespace(
                            returncode=0,
                            stdout=json.dumps({"ok": True, "status": {"uptime_s": 3100, "batt_temp_dc": 285}}),
                            stderr="",
                        )
                    if "usbkick.sh" in joined:
                        return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                    if str(fake_boot) in joined:
                        return mod._default_run_cmd(cmd, env=env, timeout=timeout)
                    if "zctl.py" in joined and "health" in joined:
                        return SimpleNamespace(
                            returncode=0,
                            stdout="=== Zizhan Health Report (verdict=PASS) ===\nCrashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n",
                            stderr="",
                        )
                    if "zctl.py" in joined and "reboot android" in joined:
                        return SimpleNamespace(returncode=0, stdout="REBOOT_ANDROID_OK\n", stderr="")
                    if "wait-android.py" in joined:
                        return SimpleNamespace(returncode=0, stdout='{"status":"PASS"}\n', stderr="")
                    raise AssertionError(f"unexpected command: {cmd}")

                rc = mod.run_wave_main(
                    [
                        "--image",
                        str(img),
                        "--out",
                        str(out_dir),
                        "--boot-via",
                        "boot-sh",
                        "--boot-sh",
                        str(fake_boot),
                        "--host",
                        "127.0.0.1",
                        "--debugd-port",
                        str(cluster.debugd_port),
                        "--installer-port",
                        str(cluster.installer_port),
                        "--sameboy-ipa",
                        str(sb_ipa),
                        "--kobi-ipa",
                        str(kobi_ipa),
                        "--wake-rounds",
                        "10",
                        "--settle-scale",
                        "0",
                    ],
                    run_cmd_fn=_cmd_proxy,
                    sleep_fn=lambda _s: None,
                )
                self.assertEqual(rc, 0)
                summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["status"], "PASS")
                self.assertTrue(summary["return_android_ok"])
                self.assertEqual(summary["return_via"], "zctl-reboot-android+wait-android")

                st = summary["stages"]
                self.assertEqual(st["uat54_sameboy"]["status"], "PASS")
                self.assertEqual(st["uat55_kobi"]["status"], "PASS")
                self.assertEqual(st["uat55_kobi"]["verdict_detail"], "skia_fallback_unlocked")
                self.assertEqual(st["uat57_heavy_apps"]["status"], "PASS")
                self.assertEqual(st["uat57_heavy_apps"]["apps_passed"], 3)
                self.assertEqual(st["uat46_files_storage"]["status"], "PASS")
                self.assertTrue(st["uat46_files_storage"]["sandbox_sha256_ok"])
                self.assertTrue(st["uat46_files_storage"]["fileops_zip_roundtrip_ok"])
                self.assertEqual(st["uat48_wifi_wake10"]["status"], "PASS")
                self.assertEqual(st["uat48_wifi_wake10"]["rounds_passed"], 10)
                self.assertLess(st["uat48_wifi_wake10"]["latency_ms"]["max"], 3000.0)

                v = summary["wave_verdict"]
                self.assertTrue(v["ok"], v)
                self.assertGreaterEqual(v["redline_categories"], 13)
                self.assertEqual(v["redline_hits"], 0)
                self.assertEqual(v["bo_fell_back_max"], 0)
                self.assertEqual(v["triage_blocking_count"], 0)
                self.assertIn("com.github.liji32.sameboy.ios", cluster.installed)
                self.assertIn("opensource.kobi", cluster.installed)
        finally:
            cluster.stop()

    def test_6_kobi_honest_boundary_impeller_only_does_not_falsify_pass_or_fail_siblings(self) -> None:
        mod = _load_mod()
        cluster = _MockDeviceCluster(kobi_impeller_boundary=True)
        cluster.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                sb_ipa = _make_fake_ipa(
                    root / "sameboy.ipa",
                    app_name="SameBoy",
                    bundle_id="com.github.liji32.sameboy.ios",
                    executable="SameBoy",
                )
                kobi_ipa = _make_fake_ipa(
                    root / "kobi.ipa",
                    app_name="Runner",
                    bundle_id="opensource.kobi",
                    executable="Runner",
                    flt_enable_impeller=False,
                )
                client = mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=cluster.debugd_port,
                    installer_port=cluster.installer_port,
                    timeout=10.0,
                )
                rep = mod.run_wave_session(
                    client=client,
                    out_dir=root / "out-kobi-boundary",
                    sameboy_ipa=sb_ipa,
                    kobi_ipa=kobi_ipa,
                    wake_rounds=3,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                st = rep["stages"]
                # UAT-55 must honestly report HONEST_BOUNDARY_IMPELLER_ONLY (never PASS!)
                self.assertEqual(st["uat55_kobi"]["status"], "HONEST_BOUNDARY_IMPELLER_ONLY")
                self.assertTrue(st["uat55_kobi"]["honest_boundary"])
                self.assertGreaterEqual(len(st["uat55_kobi"]["impeller_evidence"]), 1)
                self.assertGreaterEqual(len(st["uat55_kobi"]["crash_signatures"]), 1)
                # Innocent sibling stages remain independently PASS
                self.assertEqual(st["uat54_sameboy"]["status"], "PASS")
                self.assertEqual(st["uat57_heavy_apps"]["status"], "PASS")
                self.assertEqual(st["uat46_files_storage"]["status"], "PASS")
                self.assertEqual(st["uat48_wifi_wake10"]["status"], "PASS")
                # Wave verdict stays green while recording honest_boundaries transparently
                v = rep["wave_verdict"]
                self.assertTrue(v["ok"], v)
                self.assertEqual(v["honest_boundaries"], ["UAT-55:HONEST_BOUNDARY_IMPELLER_ONLY"])
                self.assertGreaterEqual(v["triage_boundary_exempt_count"], 1)
                self.assertEqual(v["triage_blocking_count"], 0)
        finally:
            cluster.stop()

    def test_7_wifi_wake_recovery_timeout_detected(self) -> None:
        mod = _load_mod()
        cluster = _MockDeviceCluster(wake_fail_round=2)
        cluster.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                fake_now = {"t": 100.0}

                def _fake_clock() -> float:
                    return fake_now["t"]

                def _fake_sleep(sec: float) -> None:
                    fake_now["t"] += max(0.25, sec)

                client = mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=cluster.debugd_port,
                    installer_port=cluster.installer_port,
                    timeout=5.0,
                )
                rep = mod.run_wave_session(
                    client=client,
                    out_dir=root / "out-wake-timeout",
                    sameboy_ipa=None,
                    kobi_ipa=None,
                    skip_uat54=True,
                    skip_uat55=True,
                    skip_uat57=True,
                    skip_uat46=True,
                    wake_rounds=3,
                    wake_max_ms=3000.0,
                    wake_poll_timeout_s=1.0,
                    settle_scale=0.0,
                    sleep_fn=_fake_sleep,
                    clock_fn=_fake_clock,
                )
                st48 = rep["stages"]["uat48_wifi_wake10"]
                self.assertEqual(st48["status"], "FAIL")
                self.assertFalse(st48["ok"])
                self.assertIn(2, st48["failed_rounds"])
                self.assertFalse(rep["wave_verdict"]["ok"])
                self.assertIn("stage_failed:uat48_wifi_wake10:FAIL", rep["wave_verdict"]["failure_reasons"])
        finally:
            cluster.stop()

    def test_8_kernel_redline_bo_fallback_and_ufs_timeout_detected(self) -> None:
        mod = _load_mod()
        cases = [
            ("redline_smmu", {"inject_redline": "SMMU FAULT CB0 FSR=0x80000002"}, "klog_doctor_0_of_13_ok"),
            ("bo_fallback", {"bo_fell_back": 2}, "gpu_bo_pool_zero_fallback_ok"),
            ("ufs_timeout", {"inject_ufs_timeout": True}, "zero_ufs_timeout_ok"),
        ]
        for label, kwargs, check_key in cases:
            cluster = _MockDeviceCluster(**kwargs)
            cluster.start()
            try:
                with tempfile.TemporaryDirectory() as td:
                    client = mod.WaveDeviceClient(
                        "127.0.0.1",
                        debugd_port=cluster.debugd_port,
                        installer_port=cluster.installer_port,
                        timeout=5.0,
                    )
                    rep = mod.run_wave_session(
                        client=client,
                        out_dir=Path(td) / label,
                        sameboy_ipa=None,
                        kobi_ipa=None,
                        skip_uat54=True,
                        skip_uat55=True,
                        skip_uat57=True,
                        skip_uat46=False,
                        skip_uat48=True,
                        settle_scale=0.0,
                        sleep_fn=lambda _s: None,
                    )
                    v = rep["wave_verdict"]
                    self.assertFalse(v["ok"], f"{label} must fail wave_verdict")
                    self.assertFalse(v["checks"][check_key], f"{label} must fail check {check_key}")
            finally:
                cluster.stop()

    def test_9_atomic_json_write_and_cleanup(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "nested" / "summary.json"
            mod._write_json_atomic(dest, {"status": "INIT", "n": 1})
            self.assertEqual(json.loads(dest.read_text(encoding="utf-8")), {"status": "INIT", "n": 1})

            mod._write_json_atomic(dest, {"status": "PASS", "n": 2, "zh": "应用与网络波次"})
            self.assertEqual(json.loads(dest.read_text(encoding="utf-8"))["zh"], "应用与网络波次")
            self.assertEqual([p.name for p in dest.parent.iterdir() if p.name.endswith(".tmp")], [])

            with self.assertRaises(TypeError):
                mod._write_json_atomic(dest, {"bad": object()})
            self.assertEqual(json.loads(dest.read_text(encoding="utf-8"))["status"], "PASS")
            self.assertEqual([p.name for p in dest.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_10_ufs_bootargs_echo_ignored_while_real_ufs_timeout_caught(self) -> None:
        mod = _load_mod()
        boot_args_klog = (
            "com.apple.xpc.launchd|2026-12-21 11:30:52.335087 <Notice>: boot-args = -v keepsyms=1 cpus=8 "
            "pong_ufs_readwrite=1 ml-timeout-lock-panic-scale=40 pong_autoreset=420\n"
            "PONG GPU BO: m2 10 x 100 us (max 500); pool 1536 MiB, in use 400 peak 500, pooled +10 fell back +0\n"
        )
        m_clean = mod.analyze_wave_klog_metrics(boot_args_klog)
        self.assertEqual(m_clean["ufs_timeout_count"], 0)
        self.assertEqual(m_clean["ufs_timeout_samples"], [])

        m_real = mod.analyze_wave_klog_metrics(boot_args_klog + "PongUFS: cmd timeout slot=3 req=0x12\n")
        self.assertEqual(m_real["ufs_timeout_count"], 1)

    def test_11_dark_mode_files_ui_vs_blank_sleep_screen(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p_dark = root / "files-dark.png"
            p_dark.write_bytes(_make_dark_mode_ui_png_bytes(180, 160))
            res_strict = mod.analyze_png(p_dark, allow_dark_mode_ui=False)
            self.assertFalse(res_strict["ok"], res_strict)
            res_dark = mod.analyze_png(p_dark, allow_dark_mode_ui=True)
            self.assertTrue(res_dark["ok"], res_dark)
            self.assertTrue(res_dark["dark_mode_ui_detected"])

            p_edge = root / "sleep-edge-only.png"
            p_edge.write_bytes(_make_edge_only_blank_png_bytes(180, 160))
            self.assertFalse(mod.analyze_png(p_edge, allow_dark_mode_ui=True)["ok"])

            p_black = root / "dead-black.png"
            p_black.write_bytes(_make_png_bytes(180, 160, (0, 0, 0)))
            self.assertFalse(mod.analyze_png(p_black, allow_dark_mode_ui=True)["ok"])

    def test_12_uat48_display_pwr_wait_does_not_inflate_recover_ms(self) -> None:
        mod = _load_mod()
        cluster = _MockDeviceCluster(wake_display_lag_polls=3)
        cluster.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                fake_now = {"t": 50.0}

                def _clock() -> float:
                    return fake_now["t"]

                def _sleep(sec: float) -> None:
                    fake_now["t"] += sec

                client = mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=cluster.debugd_port,
                    installer_port=cluster.installer_port,
                    timeout=5.0,
                )
                st48, shots48 = mod._run_uat48_wifi_wake_rounds(
                    client=client,
                    shots_dir=Path(td) / "shots",
                    rounds=2,
                    sleep_s=2.5,
                    max_recover_ms=3000.0,
                    poll_timeout_s=5.0,
                    settle_scale=1.0,
                    sleep_fn=_sleep,
                    clock_fn=_clock,
                )
                self.assertTrue(st48["ok"], st48)
                self.assertEqual(len(shots48), 2)
                self.assertTrue(all(s["ok"] for s in shots48))
                for r in st48["rounds"]:
                    # Display-power polling waited ~0.75s + 0.8s settle, yet recover_ms stays pure network latency (~0ms).
                    self.assertLess(r["recover_ms"], 100.0)
                    self.assertEqual(r["inner_display_pwr"], 1)
        finally:
            cluster.stop()

    def test_13_real_wave3_honest_boundaries_and_strict_ui_core_never_exempt(self) -> None:
        mod = _load_mod()
        cluster = _MockDeviceCluster(
            kobi_runtime_sigabrt=True,
            delta_no_jit_sigtrap=True,
            ppsspp_black_canvas=True,
            files_dark_mode_ui=True,
            boot_args_ufs_echo=True,
        )
        cluster.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                sb_ipa = _make_fake_ipa(
                    root / "sameboy.ipa",
                    app_name="SameBoy",
                    bundle_id="com.github.liji32.sameboy.ios",
                    executable="SameBoy",
                )
                kobi_ipa = _make_fake_ipa(
                    root / "kobi.ipa",
                    app_name="Runner",
                    bundle_id="opensource.kobi",
                    executable="Runner",
                    flt_enable_impeller=False,
                )
                client = mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=cluster.debugd_port,
                    installer_port=cluster.installer_port,
                    timeout=10.0,
                )
                rep = mod.run_wave_session(
                    client=client,
                    out_dir=root / "out-wave3-boundaries",
                    sameboy_ipa=sb_ipa,
                    kobi_ipa=kobi_ipa,
                    wake_rounds=2,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                    zctl_health_fn=lambda _h: SimpleNamespace(
                        returncode=0,
                        stdout="Crashes: 5\nDaemon split: ui_core=0 telemetry_bg=3 (blocking=2)\n",
                    ),
                )
                st = rep["stages"]
                self.assertEqual(st["uat54_sameboy"]["status"], "PASS")
                self.assertEqual(st["uat55_kobi"]["status"], "HONEST_BOUNDARY_FLUTTER_RUNTIME_SIGABRT")
                self.assertTrue(st["uat55_kobi"]["honest_boundary"])
                self.assertEqual(st["uat57_heavy_apps"]["status"], "PASS_WITH_HONEST_BOUNDARIES")
                by_slug = {a["slug"]: a for a in st["uat57_heavy_apps"]["apps"]}
                self.assertEqual(by_slug["ppsspp"]["status"], "HONEST_BOUNDARY_BLACK_CANVAS_ZERO_CRASH")
                self.assertEqual(by_slug["delta"]["status"], "HONEST_BOUNDARY_NO_JIT_SIGTRAP")
                self.assertEqual(by_slug["ish"]["status"], "PASS")
                self.assertEqual(st["uat46_files_storage"]["status"], "PASS")
                self.assertEqual(st["uat48_wifi_wake10"]["status"], "PASS")

                v = rep["wave_verdict"]
                self.assertTrue(v["ok"], v)
                self.assertEqual(v["ufs_timeout_count"], 0)
                self.assertEqual(v["triage_blocking_raw_count"], 2)
                self.assertEqual(v["triage_boundary_exempt_count"], 2)
                self.assertEqual(v["triage_blocking_count"], 0)
                self.assertEqual(v["health_blocking_crashes"], 0)
                self.assertEqual(
                    v["honest_boundaries"],
                    [
                        "UAT-55:HONEST_BOUNDARY_FLUTTER_RUNTIME_SIGABRT",
                        "UAT-57:ppsspp:HONEST_BOUNDARY_BLACK_CANVAS_ZERO_CRASH",
                        "UAT-57:delta:HONEST_BOUNDARY_NO_JIT_SIGTRAP",
                    ],
                )
                self.assertGreaterEqual(cluster.opened.count("wake"), 8)
        finally:
            cluster.stop()

        # ui_core daemon crash (SpringBoard) MUST NEVER be exempted even when kobi/Delta boundaries exist
        cluster_uicore = _MockDeviceCluster(
            kobi_runtime_sigabrt=True,
            delta_no_jit_sigtrap=True,
            inject_ui_core_crash=True,
        )
        cluster_uicore.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                kobi_ipa = _make_fake_ipa(
                    root / "kobi.ipa",
                    app_name="Runner",
                    bundle_id="opensource.kobi",
                    executable="Runner",
                    flt_enable_impeller=False,
                )
                client = mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=cluster_uicore.debugd_port,
                    installer_port=cluster_uicore.installer_port,
                    timeout=10.0,
                )
                rep_ui = mod.run_wave_session(
                    client=client,
                    out_dir=root / "out-ui-core-fail",
                    sameboy_ipa=None,
                    kobi_ipa=kobi_ipa,
                    skip_uat54=True,
                    skip_uat46=True,
                    skip_uat48=True,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                    zctl_health_fn=lambda _h: SimpleNamespace(
                        returncode=1,
                        stdout="Crashes: 3\nDaemon split: ui_core=1 telemetry_bg=0\n",
                    ),
                )
                v_ui = rep_ui["wave_verdict"]
                self.assertFalse(v_ui["ok"])
                self.assertGreaterEqual(v_ui["triage_blocking_count"], 1)
                self.assertGreaterEqual(v_ui["health_blocking_crashes"], 1)
        finally:
            cluster_uicore.stop()

        # Delta SIGSEGV (not no-JIT SIGTRAP) MUST strictly fail
        cluster_segv = _MockDeviceCluster(delta_sigsegv=True)
        cluster_segv.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                client = mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=cluster_segv.debugd_port,
                    installer_port=cluster_segv.installer_port,
                    timeout=10.0,
                )
                rep_segv = mod.run_wave_session(
                    client=client,
                    out_dir=Path(td) / "out-delta-segv",
                    sameboy_ipa=None,
                    kobi_ipa=None,
                    skip_uat54=True,
                    skip_uat55=True,
                    skip_uat46=True,
                    skip_uat48=True,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep_segv["wave_verdict"]["ok"])
                self.assertEqual(rep_segv["stages"]["uat57_heavy_apps"]["status"], "FAIL")
        finally:
            cluster_segv.stop()

    def test_14_uat48_power_key_409_bounded_retry_and_open_pacing(self) -> None:
        mod = _load_mod()
        # 14a. Transient HTTP 409 (1x on round 2, 2x on round 3) recovers cleanly within bounded retries
        cluster_ok = _MockDeviceCluster(power_key_409_plan={2: 1, 3: 2})
        cluster_ok.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                t_now = [0.0]

                def _vsleep(sec: float) -> None:
                    t_now[0] += float(sec)

                client = mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=cluster_ok.debugd_port,
                    installer_port=cluster_ok.installer_port,
                    timeout=10.0,
                )
                # Direct single-slot pacing verification
                client.configure_open_pacing(settle_scale=1.0, sleep_fn=_vsleep, clock_fn=lambda: t_now[0])
                client.open_target("wake")
                t1 = t_now[0]
                client.open_target("unlock")
                self.assertGreaterEqual(t_now[0] - t1, mod.OPEN_TARGET_MIN_GAP_S - 1e-6)
                client.open_target("bundle:com.apple.DocumentsApp")
                t2 = t_now[0]
                client.open_target("wake")
                self.assertGreaterEqual(t_now[0] - t2, mod.OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S - 1e-6)

                t_now[0] = 0.0
                rep = mod.run_wave_session(
                    client=client,
                    out_dir=Path(td) / "out-409-retry-ok",
                    sameboy_ipa=None,
                    kobi_ipa=None,
                    skip_uat54=True,
                    skip_uat55=True,
                    skip_uat57=True,
                    skip_uat46=True,
                    wake_rounds=3,
                    wake_sleep_s=2.0,
                    settle_scale=1.0,
                    sleep_fn=_vsleep,
                    clock_fn=lambda: t_now[0],
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                st48 = rep["stages"]["uat48_wifi_wake10"]
                self.assertEqual(st48["status"], "PASS")
                self.assertEqual([r["sleep_key_http"] for r in st48["rounds"]], [200, 200, 200])
                self.assertEqual([r["sleep_key_retries"] for r in st48["rounds"]], [0, 1, 2])
        finally:
            cluster_ok.stop()

        # 14b. Persistent 409 (> 2 retries) still honestly fails UAT-48
        cluster_fail = _MockDeviceCluster(power_key_409_plan={2: 3})
        cluster_fail.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                client = mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=cluster_fail.debugd_port,
                    installer_port=cluster_fail.installer_port,
                    timeout=10.0,
                )
                rep_bad = mod.run_wave_session(
                    client=client,
                    out_dir=Path(td) / "out-409-retry-fail",
                    sameboy_ipa=None,
                    kobi_ipa=None,
                    skip_uat54=True,
                    skip_uat55=True,
                    skip_uat57=True,
                    skip_uat46=True,
                    wake_rounds=2,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep_bad["wave_verdict"]["ok"])
                st48_bad = rep_bad["stages"]["uat48_wifi_wake10"]
                self.assertEqual(st48_bad["status"], "FAIL")
                self.assertEqual(st48_bad["rounds"][1]["sleep_key_http"], 409)
                self.assertEqual(st48_bad["rounds"][1]["sleep_key_retries"], 2)
        finally:
            cluster_fail.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
