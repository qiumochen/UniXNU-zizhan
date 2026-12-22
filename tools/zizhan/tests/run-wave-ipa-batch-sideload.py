#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-ipa-batch-sideload.py (UAT-56)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import plistlib
import struct
import tempfile
import threading
from types import SimpleNamespace
import unittest
import urllib.parse
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-ipa-batch-sideload.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_ipa_batch_sideload_test", MOD_PATH)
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


def _make_minimal_arm64_macho() -> bytes:
    segname = b"__TEXT".ljust(16, b"\x00")
    sectname = b"__text".ljust(16, b"\x00")
    sect = struct.pack("<16s16sQQIIIIIIII", sectname, segname, 0x100001000, 64, 4096, 2, 0, 0, 0x80000400, 0, 0, 0)
    lc_seg = struct.pack("<II16sQQQQIIII", 0x19, 72 + len(sect), segname, 0x100000000, 8192, 0, 4160, 5, 5, 1, 0) + sect
    lc_build = struct.pack("<IIIIII", 0x32, 24, 2, (15 << 16), (18 << 16), 0)
    cmd_blob = lc_seg + lc_build
    hdr = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 2, len(cmd_blob), 0, 0)
    body = bytearray(4160)
    body[: len(hdr)] = hdr
    body[len(hdr) : len(hdr) + len(cmd_blob)] = cmd_blob
    return bytes(body)


def _make_fake_ipa(path: Path, *, name: str, bundle_id: str, version: str = "1.0.0") -> Path:
    pl = plistlib.dumps(
        {
            "CFBundleIdentifier": bundle_id,
            "CFBundleDisplayName": name,
            "CFBundleExecutable": name,
            "CFBundleShortVersionString": version,
            "MinimumOSVersion": "15.0",
            "UIDeviceFamily": [1, 2],
        }
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"Payload/{name}.app/Info.plist", pl)
        zf.writestr(f"Payload/{name}.app/{name}", _make_minimal_arm64_macho())
    return path


def _make_fake_boot_image(
    root: Path,
    *,
    name: str = "ipa-batch-test",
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


class _MockBatchDevice:
    def __init__(self, *, black_screen: bool = False, install_fail: bool = False) -> None:
        self.black_screen = black_screen
        self.install_fail = install_fail
        self.lock = threading.Lock()
        self.uploaded: dict[str, bytes] = {}
        self.events: list[str] = []
        self.klog_lines: list[str] = [
            "Darwin Kernel Version 24.6.0: arm64",
            "Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages",
            "PongWifi: runtime link=up ip=10.0.0.42",
            "PONG GPU BO: m2 120 x 140 us (max 1800); pool 1536 MiB, in use 480 peak 640, pooled +120 fell back +0, scattered +0",
            "PONG ZC: frames=1400 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
        ]
        self.inst_srv: ThreadingHTTPServer | None = None
        self.dbg_srv: ThreadingHTTPServer | None = None
        self.inst_port = 0
        self.dbg_port = 0

    def _klog_bytes(self) -> bytes:
        with self.lock:
            return ("\n".join(self.klog_lines) + "\n").encode("utf-8")

    def start(self) -> None:
        dev = self

        class InstHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_PUT(self) -> None:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                name = (qs.get("name") or [""])[0]
                clen = int(self.headers.get("Content-Length", "0") or "0")
                data = self.rfile.read(clen) if clen > 0 else b""
                with dev.lock:
                    dev.uploaded[name] = data
                    dev.events.append(f"upload:{name}")
                body = f"UPLOADED:{name}".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                name = (qs.get("name") or [""])[0]
                if dev.install_fail:
                    self.send_response(500)
                    self.end_headers()
                    return
                with dev.lock:
                    data = dev.uploaded.get(name, b"")
                bid = "com.example.app"
                try:
                    with zipfile.ZipFile(io.BytesIO(data)) as zf:
                        infos = [n for n in zf.namelist() if n.endswith(".app/Info.plist") and n.count("/") == 2]
                        if infos:
                            bid = str(plistlib.loads(zf.read(infos[0])).get("CFBundleIdentifier") or bid)
                except Exception:
                    pass
                with dev.lock:
                    dev.events.append(f"install:{name}")
                    dev.klog_lines.append(f"ZIZHAN_IPA_INSTALLER: INSTALL bundle={bid} ok=1 page_bytes=4096")
                body = f"INSTALLED:{bid}".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class DbgHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path in ("/api/status", "/health"):
                    body = json.dumps(
                        {
                            "ok": True,
                            "uptime_ms": 95000,
                            "klog_total_bytes": len(dev._klog_bytes()),
                            "autoreset_rem_s": 320,
                            "inner_display_pwr": 1,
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
                    raw = dev._klog_bytes()
                    chunk = raw[since:] if since < len(raw) else b""
                    self.send_response(200)
                    self.send_header("X-Zizhan-Next-Seq", str(len(raw)))
                    self.send_header("X-Zizhan-Total-Seq", str(len(raw)))
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                if parsed.path == "/api/screenshot":
                    rgb = (0, 0, 0) if dev.black_screen else (80, 150, 210)
                    png = _make_png_bytes(108, 96, rgb)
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
                with dev.lock:
                    if parsed.path == "/api/open":
                        dev.events.append(f"open:{(qs.get('target') or [''])[0]}")
                    elif parsed.path == "/api/keepalive":
                        dev.events.append(f"keepalive:{(qs.get('seconds') or ['0'])[0]}")
                    elif parsed.path == "/api/input" and (qs.get("op") or [""])[0] == "tap":
                        tx = int((qs.get("x") or ["0"])[0]) // 2
                        ty = int((qs.get("y") or ["0"])[0]) // 2
                        dev.events.append(f"tap:{tx},{ty}")
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.inst_srv = ThreadingHTTPServer(("127.0.0.1", 0), InstHandler)
        self.inst_port = int(self.inst_srv.server_address[1])
        threading.Thread(target=self.inst_srv.serve_forever, daemon=True).start()

        self.dbg_srv = ThreadingHTTPServer(("127.0.0.1", 0), DbgHandler)
        self.dbg_port = int(self.dbg_srv.server_address[1])
        threading.Thread(target=self.dbg_srv.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.inst_srv is not None:
            self.inst_srv.shutdown()
            self.inst_srv.server_close()
        if self.dbg_srv is not None:
            self.dbg_srv.shutdown()
            self.dbg_srv.server_close()


class TestWaveIpaBatchSideload(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_dry_run_and_no_fastboot_with_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            ipa1 = _make_fake_ipa(root / "cands/AppOne.ipa", name="AppOne", bundle_id="org.example.appone")
            manifest = root / "cands/manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        "candidates": [
                            {
                                "name": "AppOne",
                                "bundle_id": "org.example.appone",
                                "version": "1.0.0",
                                "repacked_ipa": str(ipa1),
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            out_dir = root / "out"

            def fake_cmd(cmd, *, env, timeout=60.0):
                if "daily-use-regression.py" in " ".join(cmd):
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK", stderr="")
                if "lan-rescue.py" in " ".join(cmd):
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"status": {"uptime_s": 3000, "batt_temp_dc": 300}}), stderr="")
                if "usb-attach.py" in " ".join(cmd):
                    return SimpleNamespace(returncode=1, stdout="NO_FASTBOOT", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            self.assertEqual(
                self.mod.run_wave_main(
                    ["--image", str(img), "--manifest", str(manifest), "--out", str(out_dir), "--dry-run"],
                    run_cmd_fn=fake_cmd,
                ),
                0,
            )
            self.assertEqual(
                self.mod.run_wave_main(
                    ["--image", str(img), "--manifest", str(manifest), "--out", str(out_dir)],
                    run_cmd_fn=fake_cmd,
                ),
                1,
            )
            summ = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summ["status"], "NO_FASTBOOT")

    def test_end_to_end_batch_sideload_and_matrix_export(self) -> None:
        dev = _MockBatchDevice(black_screen=False)
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                ipa1 = _make_fake_ipa(root / "ipas/AlphaApp.ipa", name="AlphaApp", bundle_id="org.example.alpha", version="2.1")
                ipa2 = _make_fake_ipa(root / "ipas/BetaApp.ipa", name="BetaApp", bundle_id="org.example.beta", version="3.0")
                entries = self.mod.load_batch_candidates(ipa_dir=root / "ipas")
                checked = self.mod.precheck_batch_candidates(entries)
                self.assertEqual(len(checked), 2)
                self.assertTrue(all(c["ok"] for c in checked))

                out_dir = root / "wave-out"
                cli = self.mod.WaveDeviceClient(
                    "127.0.0.1", debugd_port=dev.dbg_port, installer_port=dev.inst_port, timeout=5.0
                )
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=out_dir,
                    candidates=checked,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                self.assertEqual(rep["wave_verdict"]["apps_ok"], 2)
                self.assertEqual(rep["wave_verdict"]["nonblack_render_rate"], 1.0)
                mx = json.loads((out_dir / "matrix_export.json").read_text(encoding="utf-8"))
                self.assertEqual(mx["total_apps"], 2)
                self.assertEqual(mx["render_pass"], 2)
                self.assertIn("DEVICE_RENDER_PASS", mx["matrix_rows"][0]["markdown_row"])
        finally:
            dev.stop()

        # Verify black-screen app fails strictly
        dev_blk = _MockBatchDevice(black_screen=True)
        dev_blk.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _make_fake_ipa(root / "ipas/DarkApp.ipa", name="DarkApp", bundle_id="org.example.dark")
                checked = self.mod.precheck_batch_candidates(self.mod.load_batch_candidates(ipa_dir=root / "ipas"))
                cli = self.mod.WaveDeviceClient(
                    "127.0.0.1", debugd_port=dev_blk.dbg_port, installer_port=dev_blk.inst_port, timeout=5.0
                )
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=root / "dark-out",
                    candidates=checked,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep["wave_verdict"]["ok"])
                self.assertEqual(rep["apps"][0]["recommended_status"], "WARN_BLACK_OR_FROZEN")
        finally:
            dev_blk.stop()

    def test_autolock_wake_brackets_every_ipa_install_and_smmu_filter(self) -> None:
        dev = _MockBatchDevice(black_screen=False)
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                for idx in range(1, 4):
                    _make_fake_ipa(
                        root / f"ipas/Pkg{idx}.ipa",
                        name=f"Pkg{idx}",
                        bundle_id=f"org.example.pkg{idx}",
                    )
                checked = self.mod.precheck_batch_candidates(self.mod.load_batch_candidates(ipa_dir=root / "ipas"))
                cli = self.mod.WaveDeviceClient(
                    "127.0.0.1", debugd_port=dev.dbg_port, installer_port=dev.inst_port, timeout=5.0
                )
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=root / "wake-bracket",
                    candidates=checked,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                events = dev.events
                upload_idxs = [i for i, e in enumerate(events) if e.startswith("upload:")]
                install_idxs = [i for i, e in enumerate(events) if e.startswith("install:")]
                self.assertEqual(len(upload_idxs), 3)
                self.assertEqual(len(install_idxs), 3)
                for u_i, ins_i in zip(upload_idxs, install_idxs):
                    self.assertIn("open:wake", events[max(0, u_i - 4) : u_i], f"missing pre-upload wake: {events}")
                    self.assertTrue(
                        any(e.startswith("keepalive:") for e in events[max(0, u_i - 4) : u_i]),
                        f"missing pre-upload keepalive: {events}",
                    )
                    self.assertIn("open:wake", events[u_i + 1 : ins_i], f"missing pre-install wake: {events}")
                    self.assertIn("open:wake", events[ins_i + 1 : ins_i + 5], f"missing post-install wake: {events}")
                edge_ev = f"tap:{self.mod.HID_KEEPALIVE_TAP_XY[0]},{self.mod.HID_KEEPALIVE_TAP_XY[1]}"
                self.assertGreaterEqual(events.count(edge_ev), 6, f"missing HID keepalive edge taps: {events}")

                # Verify single-slot `/api/open` pacing
                t_p = [0.0]
                cli_p = self.mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=dev.dbg_port,
                    installer_port=dev.inst_port,
                    timeout=5.0,
                    settle_scale=1.0,
                    sleep_fn=lambda s: t_p.__setitem__(0, t_p[0] + float(s)),
                    clock_fn=lambda: t_p[0],
                )
                cli_p.open_target("wake")
                t_a = t_p[0]
                cli_p.open_target("unlock")
                self.assertGreaterEqual(t_p[0] - t_a, self.mod.OPEN_TARGET_MIN_GAP_S - 1e-6)
                cli_p.open_target("bundle:org.example.pkg1")
                t_b = t_p[0]
                cli_p.open_target("wake")
                self.assertGreaterEqual(t_p[0] - t_b, self.mod.OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S - 1e-6)
        finally:
            dev.stop()

        benign = (
            "boot-args = -v smmu_fault=0\n"
            "NativeAdreno: SMMU id0=0x1 scr0=0x2 fault=00000000 window=0\n"
            "PONG GPU BO: m2 10 x 100 us (max 500); pool 1536 MiB, in use 100 peak 120, pooled +10 fell back +0, scattered +0\n"
        )
        self.assertEqual(self.mod.analyze_wave_klog_metrics(benign)["smmu_fault_count"], 0)
        self.assertEqual(
            self.mod.analyze_wave_klog_metrics(benign + "NativeAdreno: SMMU id0=0x1 fault=0x00000010\n")[
                "smmu_fault_count"
            ],
            1,
        )


if __name__ == "__main__":
    unittest.main()
