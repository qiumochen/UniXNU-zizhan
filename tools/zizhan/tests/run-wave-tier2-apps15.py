#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-tier2-apps15.py (Phase 74 DU-176)."""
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
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-tier2-apps15.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_tier2_apps15_test", MOD_PATH)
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


def _make_fake_tier2_image(
    root: Path,
    *,
    tier_arg: str = "zizhan_mem_tier=2",
    mem_profile: str = "zizhan-tier2",
    extra_chosen: str = "zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1",
    autoreset: str = "pong_autoreset=420",
) -> Path:
    img_dir = root / "phase74-v59-tier2-silent"
    stage_dir = img_dir / "stage/EFI/UniXNU"
    stage_dir.mkdir(parents=True, exist_ok=True)
    img = img_dir / "pong-xnu-initial.img"
    img.write_bytes(b"FAKEBOOT")
    (stage_dir / "unixnu.toml").write_text(
        f'args = "-v cpus=8 pong_gpu_pool_mib=1536 {tier_arg} {autoreset}"\n',
        encoding="utf-8",
    )
    (root / "phase74-v59-tier2-silent.chosen-bootargs.txt").write_text(
        extra_chosen + "\0",
        encoding="utf-8",
    )
    (img_dir / "build.json").write_text(
        json.dumps({"memory_profile": mem_profile}),
        encoding="utf-8",
    )
    return img


def _healthy_tier2_klog(
    *,
    managed_mib: int = 10207,
    fell_back: int = 0,
    slot_reject: bool = False,
    smmu_fault: bool = False,
) -> str:
    lines = [
        "Darwin Kernel Version 24.6.0: arm64",
        f"Pong RAM: 11 owned banks, {managed_mib} MiB managed before kernel reservations, 4 KiB pages",
        "PONG ADRENO: slot=0 client=SpringBoard",
        "PONG ADRENO: slot=15 client=tv.danmaku.bilianime",
        f"PONG GPU BO: pool 1536 MiB, in use 820, peak 1140, fell back +{fell_back} scattered=0",
        "PONG ZC: frames=2410 fence_timeouts=0 latch_timeouts=0 slot_none_free=0",
    ]
    if slot_reject:
        lines.append("ZizhanGpuWindows: no free gpu slot (rejected client)")
    if smmu_fault:
        lines.append("PONG ADRENO: SMMU CB0 FAULT FSR=0x80000002")
    return "\n".join(lines) + "\n"


class TestRunWaveTier2Apps15(unittest.TestCase):
    def test_silence_and_hygiene_invariants(self) -> None:
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in (
            "zizhancompat://audio",
            "zizhancompat://haptics",
            "/Users/",
        ):
            self.assertNotIn(forbidden, src)
        self.assertIn("--require-silent-bootargs", src)
        self.assertIn("return_to_android_from_ios", src)
        self.assertIn("--pre-reset-dwc3", src)
        self.assertEqual(len(_load_mod().DEFAULT_APPS_15), 15)

    def test_verify_tier2_silent_image_gates(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ok, msg = mod.verify_tier2_silent_image(_make_fake_tier2_image(root))
            self.assertTrue(ok, msg)

            bad_tier = _make_fake_tier2_image(root, tier_arg="zizhan_mem_tier=1")
            ok, _ = mod.verify_tier2_silent_image(bad_tier)
            self.assertFalse(ok)

            bad_prof = _make_fake_tier2_image(root, mem_profile="zizhan-tier1")
            ok, _ = mod.verify_tier2_silent_image(bad_prof)
            self.assertFalse(ok)

            bad_att = _make_fake_tier2_image(
                root,
                extra_chosen="zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1 zizhan_audio_attended=1",
            )
            ok, _ = mod.verify_tier2_silent_image(bad_att)
            self.assertFalse(ok)

            bad_reset = _make_fake_tier2_image(root, autoreset="pong_autoreset=0")
            ok, _ = mod.verify_tier2_silent_image(bad_reset)
            self.assertFalse(ok)

    def test_klog_parser_detects_tier2_and_faults(self) -> None:
        mod = _load_mod()
        st = mod.analyze_tier2_klog(_healthy_tier2_klog())
        self.assertEqual(st["ram_banks"], 11)
        self.assertEqual(st["managed_mib"], 10207)
        self.assertTrue(st["tier2_ram_verified"])
        self.assertEqual(st["bo_pool_mib"], 1536)
        self.assertEqual(st["bo_peak_mib"], 1140)
        self.assertEqual(st["bo_fell_back_max"], 0)
        self.assertEqual(st["slot_reject_count"], 0)
        self.assertEqual(st["smmu_fault_count"], 0)

        st_bad = mod.analyze_tier2_klog(_healthy_tier2_klog(managed_mib=9983, fell_back=2, slot_reject=True, smmu_fault=True))
        self.assertFalse(st_bad["tier2_ram_verified"])
        self.assertEqual(st_bad["bo_fell_back_max"], 2)
        self.assertEqual(st_bad["slot_reject_count"], 1)
        self.assertEqual(st_bad["smmu_fault_count"], 1)

    def test_mock_session_pass_and_failure_gates(self) -> None:
        mod = _load_mod()

        def _run(klog_text: str, *, health_rc: int = 0, black_shot: bool = False):
            def _zctl(host: str, *args: str, timeout: float = 30.0):
                cmd = args[0]
                if cmd == "shot":
                    out_p = Path(args[args.index("-o") + 1])
                    rgb = (0, 0, 0) if (black_shot and "apps15-15" in out_p.name) else (48, 84, 130)
                    _make_png(out_p, 64, 64, rgb)
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "status":
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"batt_mv": 4320, "cpu_thermal_lvl": 0, "uptime_ms": 90000}),
                        stderr="",
                    )
                if cmd == "health":
                    crashes = 0 if health_rc == 0 else 1
                    return SimpleNamespace(returncode=health_rc, stdout=f"Crashes: {crashes}\n", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=klog_text, stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            with tempfile.TemporaryDirectory() as td:
                _, rep = mod.run_tier2_apps15_session(
                    host="127.0.0.1",
                    out_dir=Path(td),
                    zctl_fn=_zctl,
                    dwell_s=0.0,
                    revisit_dwell_s=0.0,
                    sleep_fn=lambda _s: None,
                )
            return rep

        rep_ok = _run(_healthy_tier2_klog())
        self.assertTrue(rep_ok["tier2_verdict"]["ok"], rep_ok["tier2_verdict"])
        self.assertEqual(rep_ok["tier2_verdict"]["launched_ok"], 15)
        self.assertEqual(rep_ok["tier2_verdict"]["revisit_ok"], 5)
        self.assertEqual(rep_ok["tier2_verdict"]["shots_ok"], 7)

        rep_tier1 = _run(_healthy_tier2_klog(managed_mib=9983))
        self.assertFalse(rep_tier1["tier2_verdict"]["ok"])
        self.assertFalse(rep_tier1["tier2_verdict"]["checks"]["tier2_ram_10207_mib_ok"])

        rep_slot = _run(_healthy_tier2_klog(slot_reject=True))
        self.assertFalse(rep_slot["tier2_verdict"]["ok"])
        self.assertFalse(rep_slot["tier2_verdict"]["checks"]["zero_gpu_slot_reject_ok"])

        rep_black = _run(_healthy_tier2_klog(), black_shot=True)
        self.assertFalse(rep_black["tier2_verdict"]["ok"])
        self.assertFalse(rep_black["tier2_verdict"]["checks"]["shots_valid_nonblack_ok"])

        rep_crash = _run(_healthy_tier2_klog(), health_rc=1)
        self.assertFalse(rep_crash["tier2_verdict"]["ok"])
        self.assertFalse(rep_crash["tier2_verdict"]["checks"]["zero_redline_and_zero_crash_ok"])

    def test_phase76_real_klog_bo_smmu_early_ram_and_jpeg_shots(self) -> None:
        mod = _load_mod()
        # Real Phase 76 Wave 1 klog patterns:
        # 1) Pong RAM wrapped out of end klog, preserved in early_klog_text;
        # 2) Real BO line format `m2 ...; pool 1536 MiB, in use 929 peak 1077, pooled +214 fell back +0, scattered +0`;
        # 3) Benign SLPI `error=none` & VPU `PM_OFF ... fsr=0x400 q=0` must NOT false-trigger smmu_fault.
        early_klog = (
            "Darwin Kernel Version 24.6.0: arm64\n"
            "Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages\n"
        )
        wrapped_klog = "\n".join(
            [
                "ZIZHAN_SLPI: fastrpc smmu plan sid=541 slot=110 bank=71 reuse=0 migrate=0 smr=0 s2cr=0 error=none",
                "ZIZHAN_VPU_SERVICE: PM_OFF ons=1 offs=1 auto=1 sleep=0 pas_x0=0 fsr=0x400 q=0",
                "ZIZHAN_VT_BENCH18: CONCURRENT_DONE h264_1080p=12 hevc_1080p=12 zc_delta=24 mid_active=1 mid_pm=2 pm_state=0 pas_x0=0 fsr=0x400 q=0",
                "ZIZHAN_VT_BENCH18: PASS hw_accel=1 zc_frames=171 power_state=OFF pm_state=0 pas_x0=0 fsr=0x400 quarantine=0 sw_4k_fallback=1",
                "PONG GPU BO: m2 80 x 173 us (max 2427); pool 1536 MiB, in use 153 peak 153, pooled +80 fell back +0, scattered +7 (7 spans)",
                "PONG GPU BO: m2 214 x 126 us (max 2609); pool 1536 MiB, in use 929 peak 1077, pooled +214 fell back +0, scattered +0 (0 spans)",
                "PONG ADRENO: client WeChat slot 23 window 64 MiB",
            ]
        ) + "\n"
        st = mod.analyze_tier2_klog(wrapped_klog, early_klog_text=early_klog)
        self.assertEqual(st["ram_banks"], 11)
        self.assertEqual(st["managed_mib"], 10207)
        self.assertTrue(st["tier2_ram_verified"])
        self.assertEqual(st["bo_samples"], 2)
        self.assertEqual(st["bo_pool_mib"], 1536)
        self.assertEqual(st["bo_peak_mib"], 1077)
        self.assertEqual(st["bo_last_in_use_mib"], 929)
        self.assertEqual(st["bo_fell_back_max"], 0)
        self.assertEqual(st["bo_scattered_total"], 7)
        self.assertEqual(st["smmu_fault_count"], 0, st["smmu_fault_samples"])
        self.assertEqual(st["gpu_slots_max_index"], 23)

        # Real Maps[381] SIGABRT with health_rc=0 must still strictly fail zero_redline_and_zero_crash_ok
        verdict_maps_crash = mod.evaluate_tier2_verdict(
            klog_stats=st,
            apps_launched=[{"rc": 0} for _ in range(15)],
            revisit_results=[{"rc": 0} for _ in range(5)],
            shots=[{"ok": True} for _ in range(7)],
            health_rc=0,
            health_text="=== Zizhan Health Report (verdict=PASS) ===\nCrashes:       1\n  - [ABORT_OR_WATCHDOG] Maps (SIGABRT)\n",
            doctor_report={"verdict": "PASS", "redlines": {"categories": {"smmu_fault": {"count": 0}}}},
        )
        self.assertFalse(verdict_maps_crash["ok"])
        self.assertTrue(verdict_maps_crash["checks"]["tier2_ram_10207_mib_ok"])
        self.assertTrue(verdict_maps_crash["checks"]["zero_bo_fallback_ok"])
        self.assertTrue(verdict_maps_crash["checks"]["zero_smmu_fault_ok"])
        self.assertFalse(verdict_maps_crash["checks"]["zero_redline_and_zero_crash_ok"])
        self.assertEqual(verdict_maps_crash["crashes"], 1)

        # Minimal valid JPEG SOF0 header dimension check (for zctl shot JPEG outputs)
        sof0 = struct.pack(">BHHB", 8, 958, 1080, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
        fake_jpeg = b"\xff\xd8\xff\xc0" + struct.pack(">H", len(sof0) + 2) + sof0 + (b"\x00" * 1200) + b"\xff\xd9"
        w, h = mod._parse_jpeg_dimensions(fake_jpeg)
        self.assertEqual((w, h), (1080, 958))

    def test_phase78_heavy_cold_launch_dwell_black_retry_and_dual_256m_parse(self) -> None:
        mod = _load_mod()
        # 1) Verify dual 256 MiB Photos + Maps slot extraction from klog
        klog_v61 = _healthy_tier2_klog() + "\n".join(
            [
                "PONG ADRENO: client backboardd slot 0 window 640 MiB",
                "PONG ADRENO: client Photos slot 3 window 256 MiB",
                "PONG ADRENO: client Maps slot 4 window 256 MiB",
                "PONG ADRENO: client bili-universal slot 7 window 128 MiB",
            ]
        ) + "\n"
        st = mod.analyze_tier2_klog(klog_v61)
        hw = st["heavy_client_windows"]
        self.assertEqual(hw["Photos"], {"slot": 3, "window_mib": 256})
        self.assertEqual(hw["Maps"], {"slot": 4, "window_mib": 256})
        self.assertEqual(hw["bili-universal"], {"slot": 7, "window_mib": 128})

        # 2) Verify heavy apps receive heavy_dwell_s and a transient black splash on 01-apps15-10.png
        # recovers cleanly on the single bounded retry while persistent black still fails.
        sleeps: list[float] = []
        shot_calls: dict[str, int] = {}

        def _make_zctl(transient_only: bool):
            def _zctl(host: str, *args: str, timeout: float = 30.0):
                cmd = args[0]
                if cmd == "shot":
                    out_p = Path(args[args.index("-o") + 1])
                    n = shot_calls.get(out_p.name, 0) + 1
                    shot_calls[out_p.name] = n
                    is_black = ("apps15-10" in out_p.name) and (n == 1 or not transient_only)
                    _make_png(out_p, 64, 64, (0, 0, 0) if is_black else (60, 120, 180))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "status":
                    return SimpleNamespace(returncode=0, stdout='{"batt_mv":4300}', stderr="")
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\n", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=klog_v61, stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
            return _zctl

        with tempfile.TemporaryDirectory() as td:
            _, rep = mod.run_tier2_apps15_session(
                host="127.0.0.1",
                out_dir=Path(td),
                zctl_fn=_make_zctl(transient_only=True),
                dwell_s=2.5,
                heavy_dwell_s=5.5,
                revisit_dwell_s=2.0,
                sleep_fn=lambda s: sleeps.append(s),
            )
        self.assertTrue(rep["tier2_verdict"]["ok"], rep["tier2_verdict"])
        bili_row = next(r for r in rep["apps_launched"] if r["target"] == "bundle:tv.danmaku.bilianime")
        notes_row = next(r for r in rep["apps_launched"] if r["target"] == "bundle:com.apple.mobilenotes")
        self.assertEqual(bili_row["dwell_s"], 5.5)
        self.assertEqual(notes_row["dwell_s"], 2.5)
        shot10 = next(s for s in rep["shots"] if s["name"] == "01-apps15-10.png")
        self.assertTrue(shot10["ok"])
        self.assertTrue(shot10.get("retried_after_black"))
        self.assertEqual(shot_calls["01-apps15-10.png"], 2)

        shot_calls.clear()
        with tempfile.TemporaryDirectory() as td:
            _, rep_fail = mod.run_tier2_apps15_session(
                host="127.0.0.1",
                out_dir=Path(td),
                zctl_fn=_make_zctl(transient_only=False),
                dwell_s=2.5,
                heavy_dwell_s=5.5,
                revisit_dwell_s=2.0,
                sleep_fn=lambda _s: None,
            )
        self.assertFalse(rep_fail["tier2_verdict"]["ok"])
        self.assertFalse(rep_fail["tier2_verdict"]["checks"]["shots_valid_nonblack_ok"])
        self.assertEqual(shot_calls["01-apps15-10.png"], 2)


if __name__ == "__main__":
    unittest.main()
