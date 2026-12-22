#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/run-wave-core5-perf-bench.py (UAT-59)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-core5-perf-bench.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_core5_perf_bench_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_png(path: Path, width: int, height: int, rgb: tuple[int, int, int]) -> None:
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    for _y in range(height):
        rows.append(0)
        rows.extend(bytes(rgb) * width)
    idat = zlib.compress(bytes(rows))
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def _make_fake_boot_image(
    root: Path,
    *,
    name: str = "uat59-silent-test",
    toml_args: str = "-v cpus=8 pong_gpu_pool_mib=1536 pong_autoreset=420",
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


def _healthy_perf_klog(*, fell_back: int = 0, refused: int = 0, extra_lines: tuple[str, ...] = ()) -> str:
    lines = [
        "Darwin Kernel Version 24.6.0: arm64",
        f"PONG GPU BO: m2 120 x 140 us (max 1900); pool 1536 MiB, in use 520 peak 740, pooled +120 fell back +{fell_back}, scattered +0",
        f"PONG ADRENO: client MobileSafari slot 5 watermark 45% peak 96/256 MiB live 72 MiB live_peak 84 MiB objs 120/140 refused {refused} last_req 4096",
        f"PONG ADRENO: client bili-universal slot 6 watermark 55% peak 128/256 MiB live 98 MiB live_peak 112 MiB objs 180/210 refused {refused} last_req 4096",
        f"PONG ADRENO: client discover slot 7 watermark 48% peak 110/256 MiB live 80 MiB live_peak 95 MiB objs 150/190 refused {refused} last_req 4096",
        f"PONG ADRENO: client KumoneIOS slot 8 watermark 35% peak 64/128 MiB live 44 MiB live_peak 52 MiB objs 80/110 refused {refused} last_req 4096",
        f"PONG ADRENO: client SenPlayer slot 9 watermark 40% peak 76/128 MiB live 56 MiB live_peak 66 MiB objs 90/120 refused {refused} last_req 4096",
        "PONG ZC: frames=3600 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
        *extra_lines,
    ]
    return "\n".join(lines) + "\n"


class TestRunWaveCore5PerfBench(unittest.TestCase):
    def test_1_silence_and_hygiene_invariants(self) -> None:
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in ("zizhancompat://audio", "zizhancompat://haptics", chr(47) + "Users" + chr(47), "192" + ".168."):
            self.assertNotIn(forbidden, src)
        self.assertIn("zizhan_boot_guards.py", src)
        self.assertIn("--require-silent-bootargs", src)
        self.assertIn("ZIZHAN_BOOT_NO_RETRY", src)
        self.assertIn("--pre-reset-dwc3", src)
        self.assertIn("return_to_android_from_ios", src)

    def test_2_dry_run_and_unsafe_image_refusal(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            out_dir = root / "out-ok"
            rc = mod.run_wave_main(["--image", str(img), "--out", str(out_dir), "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertFalse((out_dir / "summary.json").exists())

            bad = _make_fake_boot_image(
                root,
                name="bad-attended",
                toml_args="-v cpus=8 pong_autoreset=420",
                chosen_args="zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=1",
            )
            self.assertNotEqual(
                mod.run_wave_main(["--image", str(bad), "--out", str(root / "out-bad"), "--dry-run"]),
                0,
            )

    def test_3_no_fastboot_zero_retry_circuit_breaker(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            stock = root / "boot_b.stock.img"
            stock.write_bytes(b"ANDROID!STOCK")
            out_dir = root / "wave-nofb"
            ua_calls = 0

            def _fake_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                nonlocal ua_calls
                self.assertGreater(timeout, 0)
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 280}}), stderr="")
                if "usbkick.sh" in joined:
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if "usb-attach.py" in joined:
                    ua_calls += 1
                    self.assertEqual(env.get("ZIZHAN_BOOT_NO_RETRY"), "1")
                    return SimpleNamespace(returncode=1, stdout="", stderr="NO_FASTBOOT")
                raise AssertionError(f"unexpected cmd: {cmd}")

            rc = mod.run_wave_main(
                ["--image", str(img), "--out", str(out_dir), "--stock-boot", str(stock)],
                run_cmd_fn=_fake_cmd,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 1)
            self.assertEqual(ua_calls, 1)
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "NO_FASTBOOT")
            self.assertTrue(summary["no_retry_aborted"])

    def test_4_mock_core5_benchmark_pass_and_cross_kernel_compare(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_boot_image(root)
            stock = root / "boot_b.stock.img"
            stock.write_bytes(b"ANDROID!STOCK")
            out_dir = root / "wave-pass"

            clock_state = {"t": 100.0}
            zc_state = {"frames": 1000}
            returned = {"called": False}

            def _clock() -> float:
                clock_state["t"] += 0.25
                return clock_state["t"]

            def _fake_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "status": {"uptime_s": 3600, "batt_temp_dc": 295}}), stderr="")
                if "usbkick.sh" in joined or "usb-attach.py" in joined or (cmd and cmd[0] == "fastboot"):
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                raise AssertionError(f"unexpected cmd: {cmd}")

            def _fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                self.assertGreater(timeout, 0)
                cmd = zargs[0]
                if cmd == "shot":
                    _make_png(Path(zargs[zargs.index("-o") + 1]), 64, 64, (70, 130, 190))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "swipe":
                    zc_state["frames"] += 24
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "log":
                    if "--since" in zargs and zargs[zargs.index("--since") + 1] == "0":
                        return SimpleNamespace(returncode=0, stdout=_healthy_perf_klog(), stderr="")
                    return SimpleNamespace(
                        returncode=0,
                        stdout=f"PONG ZC: frames={zc_state['frames']} fence_timeouts=0 latch_timeouts=0\n",
                        stderr="",
                    )
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            def _fake_return(**_kwargs):
                returned["called"] = True
                return {"return_android_ok": True, "return_via": "mock-fastboot"}

            rc = mod.run_wave_main(
                [
                    "--image", str(img),
                    "--out", str(out_dir),
                    "--stock-boot", str(stock),
                    "--kernel-tag", "v65-baseline",
                    "--cold-runs", "3",
                    "--scroll-swipes", "4",
                    "--settle-scale", "0",
                ],
                run_cmd_fn=_fake_cmd,
                discover_fn=lambda _d: "127.0.0.1",
                zctl_fn=_fake_zctl,
                clock_fn=_clock,
                return_android_fn=_fake_return,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(returned["called"])
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "PASS")
            v = summary["core5_perf_verdict"]
            self.assertTrue(v["ok"], v)
            self.assertEqual(v["apps_ok"], 5)
            self.assertEqual(v["gpu_bo_peak_mib"], 740)
            self.assertEqual(v["gpu_bo_fell_back_max"], 0)
            self.assertEqual(v["live_window_total_refused"], 0)

            bench = json.loads((out_dir / "benchmark.json").read_text(encoding="utf-8"))
            self.assertEqual(bench["schema"], "zizhan-core5-perf-bench-v1")
            self.assertEqual(bench["kernel_tag"], "v65-baseline")
            for k in ("MobileSafari", "bili-universal", "discover", "Kumone", "SenPlayer"):
                app_b = bench["apps"][k]
                self.assertEqual(len(app_b["cold_launch_samples_ms"]), 3)
                self.assertGreater(app_b["cold_launch_p50_ms"], 0.0)
                self.assertGreater(app_b["cold_launch_p90_ms"], 0.0)
                self.assertGreater(app_b["scroll_fps"], 0.0)
                self.assertIsNotNone(app_b["live_window"])
            self.assertEqual(bench["live_window_summary"]["max_live_peak_mib"], 112)

            # Verify cross-kernel comparison helper + CLI --compare
            bench_b = json.loads(json.dumps(bench))
            bench_b["kernel_tag"] = "v66-opt"
            bench_b["apps"]["MobileSafari"]["cold_launch_p50_ms"] -= 50.0
            bench_b["gpu_bo_pool"]["peak_mib"] = 700
            pb = root / "bench-b.json"
            pb.write_text(json.dumps(bench_b), encoding="utf-8")
            diff = mod.compare_benchmarks(bench, bench_b)
            self.assertEqual(diff["apps"]["MobileSafari"]["cold_launch_p50_delta_ms"], -50.0)
            self.assertEqual(diff["gpu_bo_peak_delta_mib"], -40)
            self.assertEqual(mod.run_wave_main(["--compare", str(out_dir / "benchmark.json"), str(pb)]), 0)

    def test_5_intercepts_gpu_bo_fallback_and_live_window_refusal(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)

            def _zctl(host: str, *zargs: str, timeout: float = 30.0):
                cmd = zargs[0]
                if cmd == "shot":
                    _make_png(Path(zargs[zargs.index("-o") + 1]), 64, 64, (80, 120, 160))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "log":
                    if "--since" in zargs and zargs[zargs.index("--since") + 1] == "0":
                        return SimpleNamespace(returncode=0, stdout=_healthy_perf_klog(fell_back=2, refused=1), stderr="")
                    return SimpleNamespace(returncode=0, stdout="PONG ZC: frames=1200 fence_timeouts=0 latch_timeouts=0\n", stderr="")
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            _, rep = mod.run_core5_perf_bench_session(
                host="127.0.0.1",
                out_dir=out_dir,
                cold_runs=1,
                scroll_swipes=2,
                zctl_fn=_zctl,
                sleep_fn=lambda _s: None,
                settle_scale=0.0,
            )
            v = rep["core5_perf_verdict"]
            self.assertFalse(v["ok"])
            self.assertFalse(v["checks"]["gpu_bo_pool_zero_fallback_ok"])
            self.assertFalse(v["checks"]["live_window_zero_refused_ok"])

    def test_6_open_wake_antiloc_budget_clamp_and_bootargs_filter(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "wake-check"
            zctl_calls: list[tuple[str, ...]] = []
            t_now = [0.0]

            def _vsleep(sec: float) -> None:
                t_now[0] += float(sec)

            open_ts: list[tuple[str, float]] = []

            def _zctl(host: str, *zargs: str, timeout: float = 30.0):
                zctl_calls.append(tuple(zargs))
                cmd = zargs[0]
                if cmd == "open":
                    open_ts.append((zargs[1], t_now[0]))
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "shot":
                    _make_png(Path(zargs[zargs.index("-o") + 1]), 64, 64, (80, 140, 200))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "log":
                    if "--since" in zargs and zargs[zargs.index("--since") + 1] == "0":
                        return SimpleNamespace(returncode=0, stdout=_healthy_perf_klog(), stderr="")
                    return SimpleNamespace(
                        returncode=0,
                        stdout="PONG ZC: frames=1800 fence_timeouts=0 latch_timeouts=0\n",
                        stderr="",
                    )
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            _, rep = mod.run_core5_perf_bench_session(
                host="127.0.0.1",
                out_dir=out_dir,
                cold_runs=2,
                scroll_swipes=3,
                zctl_fn=_zctl,
                sleep_fn=_vsleep,
                clock_fn=lambda: t_now[0],
                settle_scale=1.0,
                budget_deadline=335.0,
            )
            self.assertTrue(rep["core5_perf_verdict"]["ok"], rep["core5_perf_verdict"])
            wake_calls = [c for c in zctl_calls if c == ("open", "wake")]
            self.assertGreaterEqual(len(wake_calls), 7)
            self.assertIn(("open", "unlock"), zctl_calls)
            self.assertFalse(
                any(c[:5] == ("swipe", "1080", "1800", "1080", "440") for c in zctl_calls),
                "must use open wake/unlock instead of blind unlock swipe",
            )
            for (prev_t, prev_ts), (_cur_t, cur_ts) in zip(open_ts, open_ts[1:]):
                req = mod.OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S if prev_t.startswith("bundle:") else mod.OPEN_TARGET_MIN_GAP_S
                self.assertGreaterEqual(cur_ts - prev_ts, req - 1e-6)

            # Tight budget_deadline stops before exhausting return margin
            t_now[0] = 0.0
            _, rep_tight = mod.run_core5_perf_bench_session(
                host="127.0.0.1",
                out_dir=Path(td) / "tight-budget",
                cold_runs=2,
                scroll_swipes=3,
                zctl_fn=_zctl,
                sleep_fn=_vsleep,
                clock_fn=lambda: t_now[0],
                settle_scale=1.0,
                budget_deadline=12.0,
            )
            skipped = [k for k, v in rep_tight["benchmark"]["apps"].items() if v.get("skipped_budget")]
            self.assertGreater(len(skipped), 0)
            self.assertLessEqual(t_now[0], 18.0)

        # boot-args echo line must not pollute ZC or GPU BO parsing
        boot_echo = (
            "boot-args = -v PONG ZC: frames=99999 fence_timeouts=9 latch_timeouts=9\n"
            "boot-args = -v PONG GPU BO: m2 1 x 1 us (max 1); pool 1536 MiB, in use 1 peak 9999, pooled +0 fell back +99, scattered +0\n"
        )
        self.assertIsNone(mod.parse_latest_zc_counters(boot_echo))
        self.assertEqual(mod.parse_gpu_bo_pool_metrics(boot_echo)["samples"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
