#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-vrr60-standby120.py (UAT-36 / UAT-51)."""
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
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-vrr60-standby120.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_vrr60_standby120_test", MOD_PATH)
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
    name: str,
    toml_args: str,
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


class _MockLongSoakDevice:
    def __init__(
        self,
        *,
        mode: str = "vrr60",
        vrr_skips: int = 0,
        vrr_res: int = 0,
        standby_mw: int = 420,
        sleep_trans_ticks: int = 2_880_000,  # 0.15 s at 19.2 MHz
        thermal_lvl_on_call: int | None = None,
        batt_temp_dc: int = 310,
        support_api_power: bool = True,
        support_api_backlight: bool = False,
    ) -> None:
        self.mode = mode
        self.vrr_skips = vrr_skips
        self.vrr_res = vrr_res
        self.standby_mw = standby_mw
        self.sleep_trans_ticks = sleep_trans_ticks
        self.thermal_lvl_on_call = thermal_lvl_on_call
        self.batt_temp_dc = batt_temp_dc
        self.support_api_power = support_api_power
        self.support_api_backlight = support_api_backlight
        self.lock = threading.Lock()
        self.status_calls = 0
        self.sleep_calls = 0
        self.vrr_to60 = 0
        self.vrr_to120 = 0
        self.open_targets: list[str] = []
        self.input_calls: list[dict[str, str]] = []
        self.power_calls: list[dict[str, str]] = []
        self.klog_lines: list[str] = [
            "Darwin Kernel Version 24.6.0: arm64",
            "Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages",
            "PongWifi: runtime link=up ip=10.0.0.42",
            "PONG GPU BO: m2 120 x 140 us (max 1800); pool 1536 MiB, in use 480 peak 640, pooled +120 fell back +0, scattered +0",
            "PONG ZC: frames=1400 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
        ]
        if mode == "vrr60":
            self.klog_lines.append("PONG VRR: opt-in enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)")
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

            def _send(self, code: int, body: bytes, ctype: str = "application/json", extra_headers: dict[str, str] | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path in ("/api/status", "/health"):
                    with dev.lock:
                        dev.status_calls += 1
                        call_n = dev.status_calls
                        cpu_lvl = 3 if (dev.thermal_lvl_on_call is not None and call_n >= dev.thermal_lvl_on_call) else 0
                        batt_mv = max(3650, 4120 - call_n * 3)
                        batt_pct = max(60, 88 - call_n // 2)
                        klen = len("\n".join(dev.klog_lines).encode("utf-8")) + 1
                    body = json.dumps(
                        {
                            "ok": True,
                            "uptime_ms": 95000 + call_n * 1000,
                            "klog_total_bytes": klen,
                            "autoreset_rem_s": 3200,
                            "inner_display_pwr": 1,
                            "batt_mv": batt_mv,
                            "batt_ma": -105,
                            "batt_soc_pct": batt_pct,
                            "batt_temp_dc": dev.batt_temp_dc,
                            "cpu_thermal_lvl": cpu_lvl,
                            "gpu_thermal_lvl": 0,
                        }
                    ).encode("utf-8")
                    self._send(200, body)
                    return
                if parsed.path == "/api/klog":
                    since = int((qs.get("since") or ["0"])[0])
                    raw = dev._klog_bytes()
                    chunk = raw[since:] if since < len(raw) else b""
                    self._send(
                        200,
                        chunk,
                        ctype="text/plain",
                        extra_headers={
                            "X-Zizhan-Next-Seq": str(len(raw)),
                            "X-Zizhan-Total-Seq": str(len(raw)),
                        },
                    )
                    return
                if parsed.path == "/api/screenshot":
                    png = _make_png_bytes(108, 96, (90, 145, 195))
                    self._send(200, png, ctype="image/png")
                    return
                if parsed.path == "/api/sysctl":
                    self._send(200, b'{"ok":true,"value":"128"}')
                    return
                self._send(404, b'{"ok":false}')

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if parsed.path in ("/api/backlight", "/api/brightness"):
                    if dev.support_api_backlight:
                        self._send(200, b'{"ok":true}')
                    else:
                        self._send(404, b'{"ok":false,"error":"not_found"}')
                    return
                if parsed.path == "/api/sysctl":
                    self._send(404, b'{"ok":false,"error":"readonly"}')
                    return
                if parsed.path == "/api/power":
                    with dev.lock:
                        dev.power_calls.append({k: v[0] for k, v in qs.items() if v})
                    if not dev.support_api_power:
                        self._send(404, b'{"ok":false}')
                        return
                    dev._append_standby_window_klog()
                    self._send(200, b'{"ok":true,"scheduled_wake":true}')
                    return
                if parsed.path == "/api/open":
                    with dev.lock:
                        dev.open_targets.append((qs.get("target") or [""])[0])
                    self._send(200, b'{"ok":true}')
                    return
                if parsed.path == "/api/input":
                    op = (qs.get("op") or [""])[0]
                    name = (qs.get("name") or [""])[0]
                    with dev.lock:
                        dev.input_calls.append({k: v[0] for k, v in qs.items() if v})
                    if dev.mode == "vrr60" and op == "swipe":
                        with dev.lock:
                            dev.vrr_to120 += 1
                            dev.vrr_to60 += 1
                            dev.klog_lines.append(
                                f"PONG VRR: target=60 res={dev.vrr_res} cur=60 "
                                f"to60={dev.vrr_to60} to120={dev.vrr_to120} skips={dev.vrr_skips} q=0"
                            )
                    elif dev.mode == "standby120" and op == "key" and name == "power":
                        dev._append_standby_window_klog()
                    self._send(200, b'{"ok":true}')
                    return
                self._send(200, b'{"ok":true}')

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.srv.server_address[1])
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _append_standby_window_klog(self) -> None:
        with self.lock:
            self.sleep_calls += 1
            n = self.sleep_calls
            base_tick = 100_000_000 * n
            end_tick = base_tick + self.sleep_trans_ticks
            sources = [
                ("spmi_pon_pwrkey", 160),
                ("gic_spi_timer", 30),
                ("glink_adsp", 220),
                ("ath11k_wifi_mhi", 310),
            ]
            src, intid = sources[(n - 1) % len(sources)]
            self.klog_lines.extend(
                [
                    f"[System Event] [{base_tick}] [INFO] [Subsystem: iopmrd] [Event: Start Power State Trans.] (ON_STATE->SLEEP_STATE, gen {n}, flags 0)",
                    f"[System Event] [{end_tick}] [INFO] [Subsystem: iopmrd] [Event: Finish Power State Trans.] (ON_STATE->SLEEP_STATE, gen {n}, flags 0)",
                    f"ZIZHAN_SLEEP: WOKE source={src} intid={intid} asleep_ms=899500 entries=1 ticks=10 wdt_pings=2 spurious=0 masked=0 cpu_off_fail=0",
                    f"ZIZHAN_SLEEP_BATT: deep_sleep_ma={max(1, self.standby_mw // 4)} deep_sleep_mw={self.standby_mw}",
                    f"PongBattery: {max(50, 88 - n)}% {max(3650, 4100 - n * 8)}mV -110mA temp 3050 flags 0x0 usb 0",
                ]
            )

    def stop(self) -> None:
        if self.srv is not None:
            self.srv.shutdown()
            self.srv.server_close()


class TestWaveVrr60Standby120(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_dry_run_positive_and_negative_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vrr_ok = _make_fake_boot_image(
                root,
                name="unattended-v71-vrr60-silent",
                toml_args="-v keepsyms=1 cpus=8 pong_vrr=1 pong_autoreset=3600",
            )
            vrr_no_flag = _make_fake_boot_image(
                root,
                name="unattended-v71-vrr0-silent",
                toml_args="-v keepsyms=1 cpus=8 pong_vrr=0 pong_autoreset=3600",
            )
            vrr_short_ar = _make_fake_boot_image(
                root,
                name="unattended-v71-vrr-short-silent",
                toml_args="-v keepsyms=1 cpus=8 pong_vrr=1 pong_autoreset=420",
            )
            vrr_audible = _make_fake_boot_image(
                root,
                name="unattended-v71-vrr-loud",
                toml_args="-v keepsyms=1 cpus=8 pong_vrr=1 pong_autoreset=3600",
                chosen_args="zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=1",
            )
            sb_ok = _make_fake_boot_image(
                root,
                name="unattended-v71-standby120-silent",
                toml_args="-v keepsyms=1 cpus=8 pong_autoreset=7800",
            )
            sb_short_ar = _make_fake_boot_image(
                root,
                name="unattended-v71-sb-short-silent",
                toml_args="-v keepsyms=1 cpus=8 pong_autoreset=1800",
            )
            out_dir = root / "out"

            def fake_cmd(cmd, *, env, timeout=60.0):
                if "daily-use-regression.py" in " ".join(cmd):
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            # Positive dry-runs
            self.assertEqual(
                self.mod.run_wave_main(
                    ["--mode", "vrr60", "--image", str(vrr_ok), "--out", str(out_dir), "--dry-run"],
                    run_cmd_fn=fake_cmd,
                ),
                0,
            )
            self.assertEqual(
                self.mod.run_wave_main(
                    ["--mode", "standby120", "--image", str(sb_ok), "--out", str(out_dir), "--dry-run"],
                    run_cmd_fn=fake_cmd,
                ),
                0,
            )
            # --min-autoreset allows short smoke override on standby120
            self.assertEqual(
                self.mod.run_wave_main(
                    [
                        "--mode",
                        "standby120",
                        "--image",
                        str(sb_short_ar),
                        "--min-autoreset",
                        "1800",
                        "--out",
                        str(out_dir),
                        "--dry-run",
                    ],
                    run_cmd_fn=fake_cmd,
                ),
                0,
            )

            # Negative dry-runs: pong_vrr=0, short autoreset, non-silent attended flag
            for mode, bad_img in (
                ("vrr60", vrr_no_flag),
                ("vrr60", vrr_short_ar),
                ("vrr60", vrr_audible),
                ("standby120", sb_short_ar),
                ("standby120", vrr_audible),
            ):
                with self.subTest(mode=mode, bad_img=bad_img.name):
                    rc = self.mod.run_wave_main(
                        ["--mode", mode, "--image", str(bad_img), "--out", str(out_dir), "--dry-run"],
                        run_cmd_fn=fake_cmd,
                    )
                    self.assertEqual(rc, 2)

    def test_vrr60_klog_parsing_and_feasibility_report(self) -> None:
        dev = _MockLongSoakDevice(mode="vrr60", vrr_skips=0, vrr_res=0)
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "vrr60-pass"
                cli = self.mod.LongSoakClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                rep = self.mod.run_vrr60_session(
                    client=cli,
                    out_dir=out_dir,
                    brightness_bands=[0.15, 0.35, 0.65, 0.90],
                    rounds_per_band=1,
                    round_s=0.0,
                    active_swipes=2,
                    idle_dwell_s=0.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                self.assertTrue(rep["vrr_metrics"]["hard_gate_ok"])
                self.assertGreater(rep["vrr_metrics"]["to60"], 0)
                self.assertGreater(rep["vrr_metrics"]["to120"], 0)
                self.assertEqual(rep["vrr_metrics"]["skips"], 0)
                self.assertEqual(rep["vrr_metrics"]["errors"], 0)
                feas = rep["vrr_feasibility"]
                self.assertEqual(feas["policy_recommendation"], "lock_120hz_below_35pct_dynamic_vrr_at_or_above_35pct")
                self.assertEqual(len(feas["bands"]), 4)
                md = (out_dir / "vrr-feasibility.md").read_text(encoding="utf-8")
                self.assertIn("L18", md)
                self.assertIn("120 Hz", md)
                self.assertIn("0.15", md)
                self.assertIn("0.90", md)
        finally:
            dev.stop()

        # Negative: skips > 0 must fail VRR hard gate
        dev_bad = _MockLongSoakDevice(mode="vrr60", vrr_skips=2, vrr_res=0)
        dev_bad.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "vrr60-fail"
                cli = self.mod.LongSoakClient("127.0.0.1", debugd_port=dev_bad.port, timeout=5.0)
                rep = self.mod.run_vrr60_session(
                    client=cli,
                    out_dir=out_dir,
                    brightness_bands=[0.15, 0.65],
                    rounds_per_band=1,
                    round_s=0.0,
                    active_swipes=1,
                    idle_dwell_s=0.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep["wave_verdict"]["ok"])
                self.assertFalse(rep["vrr_metrics"]["hard_gate_ok"])
                self.assertEqual(rep["vrr_feasibility"]["policy_recommendation"], "hold_vrr_disabled_pending_fix")
        finally:
            dev_bad.stop()

    def test_standby120_power_sleep_trans_wakeup_histogram_and_fallback(self) -> None:
        dev = _MockLongSoakDevice(mode="standby120", standby_mw=380, sleep_trans_ticks=2_304_000)  # 0.12 s
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "standby-pass"
                cli = self.mod.LongSoakClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                rep = self.mod.run_standby120_session(
                    client=cli,
                    out_dir=out_dir,
                    windows=4,
                    window_sleep_s=300.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                self.assertEqual(rep["avg_standby_mw"], 380.0)
                self.assertEqual(rep["power_data_source"], "klog_zizhan_sleep_batt_mw")
                self.assertLess(rep["sleep_trans_max_s"], 0.3)
                wh = rep["wakeup_histogram"]
                self.assertEqual(wh["zizhan_sleep_woke_count"], 4)
                self.assertIn("SPMI_PMIC", wh["by_category"])
                self.assertIn("GLINK_IPC", wh["by_category"])
                self.assertIn("WIFI", wh["by_category"])
                self.assertIn("TIMER_RTC", wh["by_category"])
                ts = json.loads((out_dir / "standby-power-timeseries.json").read_text(encoding="utf-8"))
                self.assertEqual(len(ts["timeseries"]), 20)  # 4 windows * 5 min
                md = (out_dir / "standby-power-report.md").read_text(encoding="utf-8")
                self.assertIn("380.0 mW", md)
                self.assertIn("wakeup_histogram", md)
        finally:
            dev.stop()

        # Negative: high standby power (> 1000 mW) and slow sleep transition (> 0.3 s)
        dev_bad = _MockLongSoakDevice(mode="standby120", standby_mw=1450, sleep_trans_ticks=11_520_000)  # 0.60 s
        dev_bad.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "standby-fail"
                cli = self.mod.LongSoakClient("127.0.0.1", debugd_port=dev_bad.port, timeout=5.0)
                rep = self.mod.run_standby120_session(
                    client=cli,
                    out_dir=out_dir,
                    windows=2,
                    window_sleep_s=120.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep["wave_verdict"]["ok"])
                self.assertTrue(any("standby_power_gate_failed" in r for r in rep["failure_reasons"]))
                self.assertTrue(any("sleep_trans_gate_failed" in r for r in rep["failure_reasons"]))
        finally:
            dev_bad.stop()

        # Pure fallback power derivation from SOC slope when no current sensor reading exists
        fallback_klog = (
            "ZIZHAN_SLEEP: WOKE source=gic_irq intid=45 asleep_ms=3600000 entries=1 ticks=5 wdt_pings=1 spurious=0 masked=0 cpu_off_fail=0\n"
            "sleep_trans_ms=110\n"
        )
        fb = self.mod.analyze_standby_experiment(
            windows=[
                {
                    "window": 1,
                    "planned_sleep_s": 3600.0,
                    "actual_sleep_s": 3600.0,
                    "pre": {"batt_mv": 4000, "batt_ma": 0, "batt_pct": 90, "temp_c": 30.0},
                    "post": {"batt_mv": 3980, "batt_ma": 0, "batt_pct": 88, "temp_c": 29.5},
                    "wakeups_count": 1,
                }
            ],
            klog_text=fallback_klog,
            total_sleep_s=3600.0,
            battery_capacity_mah=4500.0,
        )
        self.assertEqual(fb["power_data_source"], "derived_soc_capacity_slope")
        self.assertTrue(fb["ok"], fb)
        self.assertLess(fb["avg_standby_mw"], 1000.0)
        self.assertEqual(fb["wakeup_histogram"]["by_category"].get("GIC_IRQ"), 1)

    def test_no_fastboot_zero_retry_and_runtime_thermal_abort(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(
                root,
                name="unattended-v71-vrr60-silent",
                toml_args="-v keepsyms=1 cpus=8 pong_vrr=1 pong_autoreset=3600",
            )
            out_nf = root / "no-fastboot"
            usb_attach_calls = 0
            seen_no_retry: list[str | None] = []

            def fake_cmd_nf(cmd, *, env, timeout=60.0):
                nonlocal usb_attach_calls
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"status": {"uptime_s": 3000, "batt_temp_dc": 300}}), stderr="")
                if "usb-attach.py" in joined:
                    usb_attach_calls += 1
                    seen_no_retry.append(env.get("ZIZHAN_BOOT_NO_RETRY"))
                    return SimpleNamespace(returncode=1, stdout="NO_FASTBOOT", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            rc = self.mod.run_wave_main(
                ["--mode", "vrr60", "--image", str(img), "--out", str(out_nf)],
                run_cmd_fn=fake_cmd_nf,
            )
            self.assertEqual(rc, 1)
            self.assertEqual(usb_attach_calls, 1, "NO_FASTBOOT must hard-stop with zero retries")
            self.assertEqual(seen_no_retry, ["1"])
            summ = json.loads((out_nf / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summ["status"], "NO_FASTBOOT")
            self.assertTrue(summ["no_retry_aborted"])

            # Runtime thermal abort stops early and writes summary cleanly
            dev_hot = _MockLongSoakDevice(mode="vrr60", thermal_lvl_on_call=1, batt_temp_dc=440)
            dev_hot.start()
            try:
                out_hot = root / "thermal-abort"
                cli_hot = self.mod.LongSoakClient("127.0.0.1", debugd_port=dev_hot.port, timeout=5.0)
                rep_hot = self.mod.run_vrr60_session(
                    client=cli_hot,
                    out_dir=out_hot,
                    brightness_bands=[0.15, 0.35, 0.65, 0.90],
                    rounds_per_band=3,
                    round_s=0.0,
                    active_swipes=1,
                    idle_dwell_s=0.0,
                    settle_scale=0.0,
                    sleep_fn=lambda _s: None,
                )
                self.assertFalse(rep_hot["wave_verdict"]["ok"])
                self.assertTrue(rep_hot["abort_reason"].startswith("thermal_abort:"))
                self.assertEqual(rep_hot["rounds_completed"], 0)
            finally:
                dev_hot.stop()

            # Pre-boot thermal block refuses before touching usb-attach
            out_pre_hot = root / "pre-thermal-blocked"
            usb_attach_calls_hot = 0

            def fake_cmd_hot(cmd, *, env, timeout=60.0):
                nonlocal usb_attach_calls_hot
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"status": {"uptime_s": 3000, "batt_temp_dc": 395}}), stderr="")
                if "usb-attach.py" in joined:
                    usb_attach_calls_hot += 1
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            rc_hot = self.mod.run_wave_main(
                ["--mode", "vrr60", "--image", str(img), "--out", str(out_pre_hot)],
                run_cmd_fn=fake_cmd_hot,
            )
            self.assertEqual(rc_hot, 1)
            self.assertEqual(usb_attach_calls_hot, 0)
            summ_hot = json.loads((out_pre_hot / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summ_hot["status"], "THERMAL_BLOCKED")

    def test_esp_boot_skips_cooldown_and_extra_post_reboot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(
                root,
                name="unattended-v71-vrr60-silent",
                toml_args="-v cpus=8 pong_vrr=1 pong_autoreset=3600",
            )
            out_dir = root / "vrr60-esp"
            dev = _MockLongSoakDevice(mode="vrr60")
            dev.start()
            calls: list[list[str]] = []
            try:
                def fake_cmd(cmd, *, env, timeout=60.0):
                    self.assertGreater(timeout, 0)
                    calls.append(list(cmd))
                    joined = " ".join(cmd)
                    if "daily-use-regression.py" in joined:
                        self.assertIn("--boot-via", cmd)
                        self.assertEqual(cmd[cmd.index("--boot-via") + 1], "esp-boot")
                        return SimpleNamespace(returncode=0, stdout="DRY_RUN OK", stderr="")
                    if "lan-rescue.py" in joined and "status" in joined:
                        return SimpleNamespace(
                            returncode=0,
                            stdout=json.dumps({"status": {"uptime_s": 45, "batt_temp_dc": 300}}),
                            stderr="",
                        )
                    if "esp-boot.py" in joined and " boot " in joined:
                        return SimpleNamespace(
                            returncode=0,
                            stdout=json.dumps({"status": "PASS", "debugd_host": "127.0.0.1"}),
                            stderr="",
                        )
                    if "esp-boot.py" in joined and "return-android" in joined:
                        return SimpleNamespace(returncode=0, stdout=json.dumps({"status": "PASS"}), stderr="")
                    raise AssertionError(f"unexpected ABL or extra reboot command under esp-boot: {cmd}")

                rc = self.mod.run_wave_main(
                    [
                        "--mode", "vrr60",
                        "--image", str(img),
                        "--out", str(out_dir),
                        "--boot-via", "esp-boot",
                        "--debugd-port", str(dev.port),
                        "--rounds-per-band", "1",
                        "--round-s", "0",
                        "--active-swipes", "1",
                        "--idle-dwell-s", "0",
                        "--settle-scale", "0",
                    ],
                    run_cmd_fn=fake_cmd,
                    sleep_fn=lambda _s: None,
                )
            finally:
                dev.stop()

            self.assertEqual(rc, 0)
            summ = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summ["boot_via"], "esp-boot")
            self.assertTrue(summ["cooldown_skipped_for_esp_boot"])
            self.assertTrue(summ["return_android_ok"])
            self.assertEqual(summ["return_via"], "esp-boot:return-android")
            self.assertNotIn("post_clean_reboot", summ)
            self.assertFalse(any("lan-rescue.py" in " ".join(c) and "reboot" in c for c in calls))
            self.assertFalse(any("usb-attach.py" in " ".join(c) or "usbkick.sh" in " ".join(c) for c in calls))

    def test_vrr60_idle_dwell_slices_with_open_wake_antiloc(self) -> None:
        dev = _MockLongSoakDevice(mode="vrr60", vrr_skips=0, vrr_res=0)
        dev.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cli = self.mod.LongSoakClient("127.0.0.1", debugd_port=dev.port, timeout=5.0)
                t_now = [0.0]
                sleep_chunks: list[float] = []
                wake_times: list[float] = []
                orig_open = cli.open_target

                def _tracked_open(target: str, *, timeout: float = 15.0) -> int:
                    if target == "wake":
                        wake_times.append(t_now[0])
                    return orig_open(target, timeout=timeout)

                def _vsleep(sec: float) -> None:
                    sleep_chunks.append(float(sec))
                    t_now[0] += float(sec)

                cli.open_target = _tracked_open  # type: ignore[method-assign]
                rep = self.mod.run_vrr60_session(
                    client=cli,
                    out_dir=Path(td) / "vrr-slices",
                    brightness_bands=[0.65],
                    rounds_per_band=1,
                    round_s=300.0,
                    active_swipes=2,
                    idle_dwell_s=8.0,
                    settle_scale=1.0,
                    budget_deadline=3450.0,
                    sleep_fn=_vsleep,
                    clock_fn=lambda: t_now[0],
                )
                self.assertTrue(rep["wave_verdict"]["ok"], rep["wave_verdict"])
                self.assertTrue(sleep_chunks)
                self.assertLessEqual(max(sleep_chunks), self.mod.VRR_MAX_IDLE_SLICE_S)
                self.assertTrue(any(c >= 8.0 for c in sleep_chunks), "must preserve >=8s idle dwell for 120->60Hz VRR")
                self.assertGreaterEqual(rep["wake_pulses"], 10)
                self.assertGreaterEqual(rep["hid_keepalive_taps"], 10)
                edge_taps = [
                    c for c in dev.input_calls
                    if c.get("op") == "tap"
                    and int(c.get("x", "0")) == self.mod.HID_KEEPALIVE_TAP_XY[0] * 2
                    and int(c.get("y", "0")) == self.mod.HID_KEEPALIVE_TAP_XY[1] * 2
                ]
                self.assertGreaterEqual(len(edge_taps), 10)
                max_wake_gap = max(b - a for a, b in zip(wake_times, wake_times[1:]))
                self.assertLessEqual(max_wake_gap, 35.0)

                # Verify single-slot `/api/open` pacing on LongSoakClient
                t_p = [0.0]
                cli_p = self.mod.LongSoakClient(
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
                cli_p.open_target("bundle:com.apple.Preferences")
                t_b = t_p[0]
                cli_p.open_target("wake")
                self.assertGreaterEqual(t_p[0] - t_b, self.mod.OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S - 1e-6)
        finally:
            dev.stop()

    def test_standby120_kernel_wake_alignment_and_live_safety_gates(self) -> None:
        # 1. resolve_standby_sleep_plan truth table
        plan_blocked = self.mod.resolve_standby_sleep_plan(
            autoreset_s=7800,
            return_margin_s=150.0,
            windows=8,
            requested_window_sleep_s=900.0,
            kernel_sleep_wake_s=0,
        )
        self.assertEqual(plan_blocked["wake_mechanism"], "blocked_no_kernel_wake_timer")
        self.assertFalse(plan_blocked["safe_for_unattended_live"])
        self.assertGreaterEqual(plan_blocked["effective_return_margin_s"], 180.0)

        plan_pre_ws = self.mod.resolve_standby_sleep_plan(
            autoreset_s=3600,
            return_margin_s=150.0,
            windows=4,
            requested_window_sleep_s=2.0,
            kernel_sleep_wake_s=0,
        )
        self.assertEqual(plan_pre_ws["wake_mechanism"], "userspace_repeat_pre_willsleep")
        self.assertTrue(plan_pre_ws["safe_for_unattended_live"])
        self.assertEqual(plan_pre_ws["repeat_after_ms"], 2000)

        plan_cntv = self.mod.resolve_standby_sleep_plan(
            autoreset_s=7800,
            return_margin_s=150.0,
            windows=10,
            requested_window_sleep_s=600.0,
            kernel_sleep_wake_s=900,
            autosleep_s=4,
            boot_grace_s=90,
        )
        self.assertEqual(plan_cntv["wake_mechanism"], "kernel_cntv_timer")
        self.assertTrue(plan_cntv["safe_for_unattended_live"])
        self.assertEqual(plan_cntv["effective_window_sleep_s"], 900.0)
        self.assertEqual(plan_cntv["effective_windows"], 8)
        self.assertGreaterEqual(plan_cntv["effective_return_margin_s"], 180.0)

        # 2. trigger_deep_sleep on real debugd (no /api/power endpoint -> 404)
        dev_real_dbg = _MockLongSoakDevice(mode="standby120", support_api_power=False)
        dev_real_dbg.start()
        try:
            cli = self.mod.LongSoakClient("127.0.0.1", debugd_port=dev_real_dbg.port, timeout=5.0)
            refused = cli.trigger_deep_sleep(900.0, kernel_sleep_wake_s=0)
            self.assertFalse(refused["ok"])
            self.assertIn("refused_unbounded_deep_sleep", refused.get("error", ""))
            self.assertEqual(dev_real_dbg.input_calls, [], "must never send un-wakable power key when sleep_wake_s=0")

            short_ok = cli.trigger_deep_sleep(2.0, kernel_sleep_wake_s=0)
            self.assertTrue(short_ok["ok"])
            self.assertEqual(short_ok["method"], "api_input_power_repeat_pre_willsleep")
            self.assertEqual(short_ok["repeat_after_ms"], 2000)

            cntv_ok = cli.trigger_deep_sleep(900.0, kernel_sleep_wake_s=900)
            self.assertTrue(cntv_ok["ok"])
            self.assertEqual(cntv_ok["method"], "kernel_cntv_timer_power_key")
            self.assertEqual(cntv_ok["repeat_after_ms"], 0)
        finally:
            dev_real_dbg.stop()

        # 3. Live run_wave_main refuses image with zizhan_sleep_wake_s=0 before touching device
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sb_no_wake = _make_fake_boot_image(
                root,
                name="unattended-v71-standby120-silent",
                toml_args="-v keepsyms=1 cpus=8 pong_autoreset=7800",
            )
            called_cmds: list[list[str]] = []

            def _fake_cmd(cmd, *, env, timeout=60.0):
                called_cmds.append(list(cmd))
                return SimpleNamespace(returncode=0, stdout="DRY_RUN OK", stderr="")

            rc_live = self.mod.run_wave_main(
                ["--mode", "standby120", "--image", str(sb_no_wake), "--out", str(root / "live-blocked")],
                run_cmd_fn=_fake_cmd,
            )
            self.assertEqual(rc_live, 2)
            self.assertEqual(called_cmds, [], "live standby120 without zizhan_sleep_wake_s must refuse pre-boot")

            # 4. CNTV timer session stops cleanly before intruding on >=180s return margin
            dev_cntv = _MockLongSoakDevice(mode="standby120", support_api_power=False, standby_mw=350)
            dev_cntv.start()
            try:
                t_now = [100.0]

                def _vsleep(sec: float) -> None:
                    t_now[0] += float(sec)

                cli_c = self.mod.LongSoakClient("127.0.0.1", debugd_port=dev_cntv.port, timeout=5.0)
                rep_c = self.mod.run_standby120_session(
                    client=cli_c,
                    out_dir=root / "cntv-margin",
                    windows=8,
                    window_sleep_s=900.0,
                    kernel_sleep_wake_s=900,
                    autosleep_s=4,
                    boot_grace_s=90,
                    settle_scale=1.0,
                    budget_deadline=100.0 + 2100.0,
                    sleep_fn=_vsleep,
                    clock_fn=lambda: t_now[0],
                )
                self.assertTrue(rep_c["wave_verdict"]["ok"], rep_c["wave_verdict"])
                self.assertEqual(rep_c["windows_completed"], 2)
                self.assertTrue(rep_c["stopped_for_return_margin"])
                self.assertTrue(all(w["planned_sleep_s"] == 900.0 for w in rep_c["windows"]))
                self.assertLessEqual(t_now[0], 100.0 + 2100.0)
                # standby120 tests genuine <1W deep sleep and MUST NOT send HID keepalive edge taps
                self.assertFalse(
                    any(c.get("op") == "tap" for c in dev_cntv.input_calls),
                    f"standby120 must never send HID keepalive taps: {dev_cntv.input_calls}",
                )
            finally:
                dev_cntv.stop()


if __name__ == "__main__":
    unittest.main()
