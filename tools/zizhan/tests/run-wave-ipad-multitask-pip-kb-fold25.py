#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-ipad-multitask-pip-kb-fold25.py (UAT-33/34/35/38)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import threading
from types import SimpleNamespace
import unittest
import urllib.parse
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-ipad-multitask-pip-kb-fold25.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_multitask_pip_kb_fold25_test", MOD_PATH)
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


def _make_fake_boot_image(
    root: Path,
    *,
    name: str = "multitask-fold25-test",
    toml_args: str = "-v keepsyms=1 cpus=8 pong_gpu_pool_mib=1536 pong_autoreset=420",
    chosen_args: str = "zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_outer_native=0",
) -> Path:
    img_dir = root / name
    stage_dir = img_dir / "stage/EFI/UniXNU"
    stage_dir.mkdir(parents=True, exist_ok=True)
    img = img_dir / "pong-xnu-initial.img"
    img.write_bytes(b"ANDROID!FAKEBOOTIMAGE")
    (stage_dir / "unixnu.toml").write_text(f'args = "{toml_args}"\n', encoding="utf-8")
    (root / f"{name}.chosen-bootargs.txt").write_text(chosen_args + "\0", encoding="utf-8")
    return img


class _MockIpadMultitaskDevice:
    def __init__(
        self,
        *,
        static_pip: bool = False,
        inject_zero_size: bool = False,
        drop_obs01: bool = False,
        fail_wake_round: int | None = None,
    ) -> None:
        self.static_pip = static_pip
        self.inject_zero_size = inject_zero_size
        self.drop_obs01 = drop_obs01
        self.fail_wake_round = fail_wake_round
        self.lock = threading.Lock()
        self.shot_seq = 0
        self.fold_open_count = 0
        self.lid_closed = 0
        self.input_calls: list[dict[str, str]] = []
        self.open_targets: list[str] = []
        self.keepalive_secs: list[int] = []
        self.klog_lines: list[str] = [
            "Darwin Kernel Version 24.6.0: arm64",
            "Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages",
            "PongWifi: runtime link=up ip=10.0.0.42",
            "PONG GPU BO: m2 120 x 140 us (max 1800); pool 1536 MiB, in use 480 peak 640, pooled +120 fell back +0, scattered +0",
            "PONG ZC: frames=1400 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
        ]
        self.srv: ThreadingHTTPServer | None = None
        self.port = 0

    def _klog_bytes(self) -> bytes:
        with self.lock:
            return ("\n".join(self.klog_lines) + "\n").encode("utf-8")

    def start(self) -> None:
        dev = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path in ("/api/status", "/health"):
                    with dev.lock:
                        pwr = 0 if (dev.fail_wake_round is not None and dev.fold_open_count == dev.fail_wake_round) else 1
                        lid = dev.lid_closed
                    klen = len(dev._klog_bytes())
                    body = json.dumps(
                        {
                            "ok": True,
                            "uptime_ms": 95000,
                            "klog_total_bytes": klen,
                            "autoreset_rem_s": 320,
                            "inner_display_pwr": pwr,
                            "lid_closed": lid,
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
                    with dev.lock:
                        dev.shot_seq += 1
                        seq = dev.shot_seq
                    rgb = (70, 120, 170) if dev.static_pip else (40 + (seq * 19) % 180, 90 + (seq * 13) % 140, 150)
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
                if parsed.path == "/api/input":
                    op = (qs.get("op") or [""])[0]
                    with dev.lock:
                        dev.input_calls.append({k: v[0] for k, v in qs.items() if v})
                        if op == "fold":
                            st = (qs.get("state") or ["auto"])[0]
                            if st == "closed":
                                dev.lid_closed = 1
                            elif st == "open":
                                dev.lid_closed = 0
                                dev.fold_open_count += 1
                                if not dev.drop_obs01:
                                    dev.klog_lines.append("ZIZHAN_DISPLAY_POWER: wake-120hz sent=5 rc=0")
                                    dev.klog_lines.append("ZIZHAN_DISPLAY_POWER: dsi PASS commands=6 rc=0 quarantine=0 status=0 irq=0")
                    body = json.dumps({"ok": True, "lid_closed": dev.lid_closed}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path in ("/api/keepalive", "/api/open"):
                    with dev.lock:
                        if parsed.path == "/api/open":
                            dev.open_targets.append((qs.get("target") or [""])[0])
                        elif parsed.path == "/api/keepalive":
                            dev.keepalive_secs.append(int((qs.get("seconds") or ["0"])[0]))
                    if parsed.path == "/api/open" and dev.inject_zero_size:
                        target = (qs.get("target") or [""])[0]
                        if "mobilenotes" in target:
                            with dev.lock:
                                dev.klog_lines.append("SpringBoard: zero-size window frame={{0, 0}, {0, 0}}")
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.srv.server_address[1])
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.srv is not None:
            self.srv.shutdown()
            self.srv.server_close()


class TestWaveIpadMultitaskPipKbFold25(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_silent_and_default_cover_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            good = _make_fake_boot_image(root, name="good-cover0")
            ok, msg, meta = self.mod.verify_silent_wave_image(good, require_default_cover=True)
            self.assertTrue(ok, msg)
            self.assertEqual(meta["outer_native"], 0)

            bad_outer = _make_fake_boot_image(
                root,
                name="bad-outer1",
                chosen_args="zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_outer_native=1",
            )
            ok2, _, _ = self.mod.verify_silent_wave_image(bad_outer, require_default_cover=True)
            self.assertFalse(ok2)
            # Allowed when UAT-38 is skipped
            ok3, _, _ = self.mod.verify_silent_wave_image(bad_outer, require_default_cover=False)
            self.assertTrue(ok3)

    def test_dry_run_and_no_fastboot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root, name="dry-mt")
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
                self.mod.run_wave_main(["--image", str(img), "--out", str(out_dir), "--dry-run"], run_cmd_fn=fake_cmd),
                0,
            )
            self.assertEqual(
                self.mod.run_wave_main(["--image", str(img), "--out", str(out_dir)], run_cmd_fn=fake_cmd),
                1,
            )
            summ = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summ["status"], "NO_FASTBOOT")

    def test_end_to_end_pass_and_fault_rejection(self) -> None:
        dev = _MockIpadMultitaskDevice()
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "pass"
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=out_dir,
                    fold_rounds=25,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                self.assertEqual(rep["stages"]["uat38_fold_wake25"]["woke_ok"], 25)
                self.assertGreaterEqual(rep["stages"]["uat38_fold_wake25"]["obs01_recovery_markers"], 25)
                self.assertTrue(rep["stages"]["uat34_pip_motion"]["pip_moving"])
                self.assertEqual(rep["stages"]["uat35_soft_keyboard4"]["orientations_passed"], 4)
        finally:
            dev.stop()

        dev_bad = _MockIpadMultitaskDevice(static_pip=True, inject_zero_size=True, drop_obs01=True)
        dev_bad.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "fail"
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev_bad.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=out_dir,
                    fold_rounds=5,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep["wave_verdict"]["ok"])
                self.assertFalse(rep["stages"]["uat33_multitask_split"]["ok"])
                self.assertFalse(rep["stages"]["uat34_pip_motion"]["ok"])
                self.assertFalse(rep["stages"]["uat38_fold_wake25"]["ok"])
        finally:
            dev_bad.stop()

    def test_fold25_wake_guard_coords_and_smmu_filter(self) -> None:
        # Verify 4-way 1080x958 soft-keyboard tap coordinates all fall inside each orientation's kb_roi_frac
        w, h = 1080, 958
        for cfg in self.mod.KB_INPUT_TARGETS:
            ori = cfg["ori"]
            x0f, y0f, x1f, y1f = cfg["kb_roi_frac"]
            for tx, ty in cfg["key_taps"]:
                self.assertGreaterEqual(tx, int(w * x0f), f"ori={ori} tx={tx} outside kb_roi_frac")
                self.assertLessEqual(tx, int(w * x1f), f"ori={ori} tx={tx} outside kb_roi_frac")
                self.assertGreaterEqual(ty, int(h * y0f), f"ori={ori} ty={ty} outside kb_roi_frac")
                self.assertLessEqual(ty, int(h * y1f), f"ori={ori} ty={ty} outside kb_roi_frac")

        dev = _MockIpadMultitaskDevice()
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=Path(td) / "fold-guard",
                    fold_rounds=5,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                power_calls = [c for c in dev.input_calls if c.get("op") == "key" and c.get("name") == "power"]
                self.assertEqual(len(power_calls), 5)
                self.assertTrue(
                    all(int(c.get("repeat_after_ms", "0")) == self.mod.FOLD_POWER_REPEAT_MS for c in power_calls),
                    f"expected device-local repeat_after_ms={self.mod.FOLD_POWER_REPEAT_MS}, got {power_calls}",
                )
                fold_states = [c.get("state") for c in dev.input_calls if c.get("op") == "fold"]
                self.assertEqual(fold_states[-2:], ["open", "auto"])
                self.assertGreaterEqual(dev.open_targets.count("wake"), 8)
                self.assertGreaterEqual(dev.open_targets.count("unlock"), 6)
                self.assertTrue(any(c.get("op") == "accel" and c.get("state") == "auto" for c in dev.input_calls))

                t_p = [0.0]
                cli_p = self.mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=dev.port,
                    timeout=5.0,
                    settle_scale=1.0,
                    sleep_fn=lambda s: t_p.__setitem__(0, t_p[0] + float(s)),
                    clock_fn=lambda: t_p[0],
                )
                cli_p.open_target("wake")
                t_a = t_p[0]
                cli_p.open_target("unlock")
                self.assertGreaterEqual(t_p[0] - t_a, self.mod.OPEN_TARGET_MIN_GAP_S - 1e-6)
                cli_p.open_target("bundle:com.apple.mobilesafari")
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
            self.mod.analyze_wave_klog_metrics(benign + "NativeAdreno: SMMU id0=0x1 fault=0x00000004\n")[
                "smmu_fault_count"
            ],
            1,
        )


if __name__ == "__main__":
    unittest.main()
