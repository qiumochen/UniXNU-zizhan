#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-vpu-mic-bt-thermal.py (UAT-30/41/50/52)."""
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
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-vpu-mic-bt-thermal.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_vpu_mic_bt_thermal_test", MOD_PATH)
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
    name: str = "vpu-mic-bt-therm-test",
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


class _MockSubsystemDevice:
    def __init__(
        self,
        *,
        vpu_quarantine: int = 0,
        audio_breach: bool = False,
        bt_fail: int = 0,
        thermal_invalid: int = 0,
        thermal_cpu_mc: int = 58000,
    ) -> None:
        self.lock = threading.Lock()
        self.open_targets: list[str] = []
        self.keepalive_secs: list[int] = []
        self.taps: list[tuple[int, int]] = []
        self.klog_lines: list[str] = [
            "Darwin Kernel Version 24.6.0: arm64",
            "Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages",
            "PongWifi: runtime link=up ip=10.0.0.42",
            "PONG GPU BO: m2 120 x 140 us (max 1800); pool 1536 MiB, in use 480 peak 640, pooled +120 fell back +0, scattered +0",
            "PONG ZC: frames=1400 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
            "ZIZHAN_VT_BENCH18: DYNRES_DONE hw_accel=1 h264_switches=2 hevc_switches=2",
            f"ZIZHAN_VT_BENCH18: PASS hw_accel=1 h264_frames=16 hevc_frames=16 quarantine={vpu_quarantine}",
            f"ZIZHAN_VPU_SERVICE: PM_OFF ons=2 offs=2 auto=2 fsr=0x400 quarantine={vpu_quarantine}",
            "ZIZHAN_AUDIO_CAP_SELFTEST: PASS periods=96 copied_frames=46080 cap_written=48000 requests=96 overflows=0 underruns=0 waited_ms=100",
            "ZIZHAN_BT_PROBE: RUNNING mode=4 readonly=0 ibs_legacy=0",
            f"ZIZHAN_BT_PROBE: bridge rx=120 tx=118 hci forwarded=40 shimmed=2 cmdmask=0 ibs wake_ind=5 wake_ack=5 sleep_ind=4 wakes=5 fail={bt_fail}",
            "ZIZHAN_COMPAT_BLEPROBE: ok=1 fw_loaded=1 cls=1 auth=3",
            f"ZIZHAN_THERMAL: sample t_us=1000000 mode=2 cpu=0 gpu=0 max_cpu={thermal_cpu_mc} max_gpu=51000 valid=ffff/0fff stale=0 reason=NONE",
            f"ZIZHAN_THERMAL: sample t_us=2000000 mode=2 cpu=0 gpu=0 max_cpu={max(35000, thermal_cpu_mc - 4000)} max_gpu=47000 valid=ffff/0fff stale=0 reason=NONE",
            f"ZIZHAN_THERMAL: summary max_cpu={thermal_cpu_mc} max_gpu=51000 cap=0/0 mode=2 samples=12 stale=0 invalid={thermal_invalid} apply=1",
        ]
        if audio_breach:
            self.klog_lines.append("ZIZHAN_AUDIO_PRM: speaker_amp=1 audio_output=1")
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
                    klen = len(dev._klog_bytes())
                    body = json.dumps(
                        {
                            "ok": True,
                            "uptime_ms": 95000,
                            "klog_total_bytes": klen,
                            "autoreset_rem_s": 320,
                            "inner_display_pwr": 1,
                            "cpu_thermal_lvl": 0,
                            "gpu_thermal_lvl": 0,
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
                    png = _make_png_bytes(108, 96, (90, 140, 190))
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
                        dev.open_targets.append((qs.get("target") or [""])[0])
                    elif parsed.path == "/api/keepalive":
                        dev.keepalive_secs.append(int((qs.get("seconds") or ["0"])[0]))
                    elif parsed.path == "/api/input" and (qs.get("op") or [""])[0] == "tap":
                        dev.taps.append((int((qs.get("x") or ["0"])[0]) // 2, int((qs.get("y") or ["0"])[0]) // 2))
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.srv.server_address[1])
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.srv is not None:
            self.srv.shutdown()
            self.srv.server_close()


class TestWaveVpuMicBtThermal(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_dry_run_and_silent_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root, name="good-subsys")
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

    def test_end_to_end_pass_and_subsystem_fault_gates(self) -> None:
        dev = _MockSubsystemDevice()
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "pass"
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=out_dir,
                    vpu_cycles=1,
                    bt_cycles=2,
                    thermal_load_s=6.0,
                    thermal_cooldown_s=4.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                self.assertTrue(rep["stages"]["uat30_vpu_boundary"]["ok"])
                self.assertTrue(rep["stages"]["uat41_silent_mic"]["ok"])
                self.assertTrue(rep["stages"]["uat50_bt_h4_ibs"]["ok"])
                self.assertTrue(rep["stages"]["uat52_thermal_dual_cluster"]["ok"])
        finally:
            dev.stop()

        dev_bad = _MockSubsystemDevice(
            vpu_quarantine=1,
            audio_breach=True,
            bt_fail=2,
            thermal_invalid=3,
            thermal_cpu_mc=96000,
        )
        dev_bad.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "fail"
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev_bad.port, timeout=5.0)
                rep = self.mod.run_wave_session(
                    client=cli,
                    out_dir=out_dir,
                    vpu_cycles=1,
                    bt_cycles=1,
                    thermal_load_s=5.0,
                    thermal_cooldown_s=3.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep["wave_verdict"]["ok"])
                self.assertFalse(rep["stages"]["uat30_vpu_boundary"]["ok"])
                self.assertFalse(rep["stages"]["uat41_silent_mic"]["ok"])
                self.assertFalse(rep["stages"]["uat50_bt_h4_ibs"]["ok"])
                self.assertFalse(rep["stages"]["uat52_thermal_dual_cluster"]["ok"])
        finally:
            dev_bad.stop()

    def test_autolock_wake_guard_budget_clamp_and_smmu_bootargs_filter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            soak60_img = _make_fake_boot_image(
                root,
                name="soak60-subsys",
                toml_args="-v keepsyms=1 cpus=8 pong_gpu_pool_mib=1536 pong_autoreset=3600",
            )
            ok60, why60, meta60 = self.mod.verify_silent_wave_image(soak60_img)
            self.assertTrue(ok60, why60)
            self.assertEqual(meta60["autoreset_s"], 3600)

            def fake_cmd(cmd, *, env, timeout=60.0):
                return SimpleNamespace(returncode=0, stdout="DRY_RUN OK", stderr="")

            self.assertEqual(
                self.mod.run_wave_main(
                    ["--image", str(soak60_img), "--out", str(root / "out60"), "--dry-run"],
                    run_cmd_fn=fake_cmd,
                ),
                0,
            )

        # Full 20-min thermal run on 3600s budget: open wake must fire every <=30s
        dev = _MockSubsystemDevice()
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = self.mod.WaveDeviceClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                t_now = [0.0]
                wake_times: list[float] = []
                orig_open = cli.open_target

                def _tracked_open(target: str, *, timeout: float = 15.0) -> int:
                    if target == "wake":
                        wake_times.append(t_now[0])
                    return orig_open(target, timeout=timeout)

                def _vsleep(sec: float) -> None:
                    t_now[0] += float(sec)

                cli.open_target = _tracked_open  # type: ignore[method-assign]
                rep_full = self.mod.run_wave_session(
                    client=cli,
                    out_dir=Path(td) / "soak20m",
                    vpu_cycles=1,
                    bt_cycles=2,
                    thermal_load_s=1200.0,
                    thermal_cooldown_s=120.0,
                    settle_scale=1.0,
                    budget_deadline=3515.0,
                    sleep_fn=_vsleep,
                    clock_fn=lambda: t_now[0],
                )
                self.assertTrue(rep_full["wave_verdict"]["ok"], rep_full["wave_verdict"])
                st52 = rep_full["stages"]["uat52_thermal_dual_cluster"]
                self.assertEqual(st52["effective_load_s"], 1200.0)
                self.assertEqual(st52["effective_cooldown_s"], 120.0)
                self.assertGreaterEqual(st52["wake_pulses"], 45)
                self.assertGreaterEqual(st52["hid_keepalive_taps"], 45)
                self.assertIn(self.mod.HID_KEEPALIVE_TAP_XY, dev.taps)
                self.assertGreaterEqual(len(wake_times), 45)
                max_gap = max(b - a for a, b in zip(wake_times, wake_times[1:]))
                self.assertLessEqual(max_gap, 30.0, f"max gap between open wake calls={max_gap}s > 30s")

                # Direct single-slot `/api/open` pacing check
                t_pace = [0.0]
                cli_p = self.mod.WaveDeviceClient(
                    "127.0.0.1",
                    debugd_port=dev.port,
                    timeout=5.0,
                    settle_scale=1.0,
                    sleep_fn=lambda s: t_pace.__setitem__(0, t_pace[0] + float(s)),
                    clock_fn=lambda: t_pace[0],
                )
                cli_p.open_target("wake")
                t_a = t_pace[0]
                cli_p.open_target("unlock")
                self.assertGreaterEqual(t_pace[0] - t_a, self.mod.OPEN_TARGET_MIN_GAP_S - 1e-6)
                cli_p.open_target("bundle:com.apple.mobilesafari")
                t_b = t_pace[0]
                cli_p.open_target("wake")
                self.assertGreaterEqual(t_pace[0] - t_b, self.mod.OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S - 1e-6)

                # Tight 420s image budget: clamps cleanly below budget_deadline (leaving >=85s for return)
                t_now[0] = 0.0
                tight_deadline = 140.0
                rep_tight = self.mod.run_wave_session(
                    client=cli,
                    out_dir=Path(td) / "tight420",
                    vpu_cycles=1,
                    bt_cycles=1,
                    thermal_load_s=1200.0,
                    thermal_cooldown_s=120.0,
                    settle_scale=1.0,
                    budget_deadline=tight_deadline,
                    sleep_fn=_vsleep,
                    clock_fn=lambda: t_now[0],
                )
                self.assertTrue(rep_tight["wave_verdict"]["ok"], rep_tight["wave_verdict"])
                st52_t = rep_tight["stages"]["uat52_thermal_dual_cluster"]
                self.assertLess(st52_t["effective_load_s"] + st52_t["effective_cooldown_s"], tight_deadline)
                self.assertLessEqual(t_now[0], tight_deadline + 1.0)
        finally:
            dev.stop()

        # Benign zero-fault SMMU telemetry & boot-args echo must NOT trigger SMMU/slot false positives
        benign_klog = (
            "boot-args = -v cpus=8 smmu_fault=0 GPU_SLOT_REJECT=0\n"
            "NativeAdreno: SMMU id0=0x1 scr0=0x2 fault=00000000 window=0\n"
            "PONG GPU BO: m2 10 x 100 us (max 500); pool 1536 MiB, in use 100 peak 120, pooled +10 fell back +0, scattered +0\n"
        )
        m_ok = self.mod.analyze_wave_klog_metrics(benign_klog)
        self.assertEqual(m_ok["smmu_fault_count"], 0)
        self.assertEqual(m_ok["slot_reject_count"], 0)

        real_fault_klog = benign_klog + "NativeAdreno: SMMU id0=0x1 scr0=0x2 fault=0x00000002 window=0\n"
        m_bad = self.mod.analyze_wave_klog_metrics(real_fault_klog)
        self.assertEqual(m_bad["smmu_fault_count"], 1)


if __name__ == "__main__":
    unittest.main()
