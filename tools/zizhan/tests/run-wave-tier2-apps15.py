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


_SPLIT_TELEMETRY_ONLY = (
    "=== Zizhan Health Report (verdict=PASS) ===\nCrashes:       3\n"
    "Daemon split:  ui_core=0 telemetry_bg=3 (non-blocking)\n"
)


def _stall_klog_lines() -> str:
    """Phase 98G shape: three consecutive samples where every frame is `mode 2 saved` (2,000 stalled frames)."""
    return "\n".join(
        f"PONG ZC main: frames {fr} in-place 0, fence wait avg 10 max 20 us (timeouts 0, mode 2 saved {sv})"
        for fr, sv in ((1000, 100), (2000, 1100), (3000, 2100))
    ) + "\n"


def _clean_zc_klog_lines() -> str:
    return "\n".join(
        f"PONG ZC main: frames {fr} in-place 0, fence wait avg 10 max 20 us (timeouts 0, mode 2 saved {sv})"
        for fr, sv in ((1000, 100), (2000, 180), (3000, 260))
    ) + "\n"


def _maps_klog(slot: int | None, mib: int | None) -> str:
    base = _healthy_tier2_klog()
    if slot is None:
        return base
    return base + f"PONG ADRENO: client Maps slot {slot} window {mib} MiB\n"


def _verdict_kwargs(mod, klog_text: str, *, health_text: str = "Crashes: 0\n", doctor_report=None) -> dict:
    doc = _load_sibling("zizhan-klog-doctor.py")
    rep = doctor_report if doctor_report is not None else doc.analyze_klog(klog_text.encode("latin-1"), label="t24")
    return dict(
        klog_stats=mod.analyze_tier2_klog(klog_text),
        apps_launched=[{"rc": 0}] * 15,
        revisit_results=[{"rc": 0}] * 5,
        shots=[{"ok": True}] * 7,
        health_rc=0,
        health_text=health_text,
        doctor_report=rep,
    )


def _load_sibling(name: str):
    path = ROOT / "tools/zizhan/mac" / name
    spec = importlib.util.spec_from_file_location("t24_" + name.replace("-", "_").replace(".py", ""), path)
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _run_session(
    mod,
    klog_text: str,
    *,
    health_text: str = "Crashes: 0\n",
    early_klog: str = "",
    status_fn=None,
    **kw,
):
    last_open: list[str] = []

    def _zctl(host: str, *args: str, timeout: float = 30.0):
        cmd = args[0]
        if cmd == "open":
            last_open.append(args[1])
        if cmd == "status" and status_fn is not None:
            doc = {"batt_mv": 4320, "cpu_thermal_lvl": 0}
            doc.update(status_fn(last_open[-1] if last_open else ""))
            return SimpleNamespace(returncode=0, stdout=json.dumps(doc), stderr="")
        if cmd == "shot":
            _make_png(Path(args[args.index("-o") + 1]), 64, 64, (48, 84, 130))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd == "status":
            return SimpleNamespace(returncode=0, stdout=json.dumps({"batt_mv": 4320, "cpu_thermal_lvl": 0}), stderr="")
        if cmd == "health":
            return SimpleNamespace(returncode=0, stdout=health_text, stderr="")
        if cmd == "log":
            first = not getattr(_zctl, "seen", False)
            _zctl.seen = True
            return SimpleNamespace(returncode=0, stdout=(early_klog or klog_text) if first else klog_text, stderr="")
        return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

    with tempfile.TemporaryDirectory() as td:
        _, rep = mod.run_tier2_apps15_session(
            host="127.0.0.1",
            out_dir=Path(td),
            zctl_fn=_zctl,
            dwell_s=0.0,
            revisit_dwell_s=0.0,
            sleep_fn=lambda _s: None,
            **kw,
        )
    return rep


class TestTask24Du176Guards(unittest.TestCase):
    def test_compositor_stall_blocks_clean_and_legacy_pass(self) -> None:
        mod = _load_mod()
        stalled = _healthy_tier2_klog() + _stall_klog_lines()
        v = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, stalled))
        self.assertFalse(v["ok"])
        self.assertFalse(v["checks"]["zero_compositor_stall_ok"])
        self.assertTrue(v["compositor_stall_detected"])
        self.assertIn("compositor_stall_detected:2000", v["failure_reasons"])
        # Only the stall gate trips: every other check stays green.
        self.assertEqual([k for k, ok in v["checks"].items() if not ok], ["zero_compositor_stall_ok"])

        clean = _healthy_tier2_klog() + _clean_zc_klog_lines()
        v = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, clean))
        self.assertTrue(v["ok"], v)
        self.assertTrue(v["checks"]["zero_compositor_stall_ok"])
        self.assertEqual(v["failure_reasons"], [])

        # Legacy doctor report without a `compositor_stall` key must not be penalised.
        legacy = {"overall_verdict": "PASS", "redlines": {"categories": {}}}
        v = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, _healthy_tier2_klog(), doctor_report=legacy))
        self.assertTrue(v["ok"], v)
        self.assertTrue(v["checks"]["zero_compositor_stall_ok"])

        # Observe-only mode (--no-strict-compositor-stall) keeps the detection but does not block.
        v = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, stalled), strict_compositor_stall=False)
        self.assertTrue(v["ok"], v)
        self.assertTrue(v["compositor_stall_detected"])

        # End-to-end through the session: strict by default, telemetry surfaced in the report.
        rep = _run_session(mod, stalled)
        self.assertFalse(rep["tier2_verdict"]["ok"])
        self.assertTrue(rep["compositor_stall"]["detected"])
        self.assertEqual(rep["compositor_stall"]["max_streak_frames"], 2000)
        rep_obs = _run_session(mod, stalled, strict_compositor_stall=False)
        self.assertTrue(rep_obs["tier2_verdict"]["ok"], rep_obs["tier2_verdict"])
        self.assertTrue(rep_obs["compositor_stall"]["detected"])
        self.assertFalse(rep_obs["strict_compositor_stall"])

    def test_require_maps_384_gate_and_observation(self) -> None:
        mod = _load_mod()
        cases = (
            (3, 384, "OK_384", True),
            (3, 512, "OK_384", True),
            (3, 256, "LEGACY_256", False),
            (4, 384, "OK_384", False),  # right size, wrong slot
            (6, 128, "UNDERSIZED", False),
            (None, None, "ABSENT", False),
        )
        for slot, mib, status, passes in cases:
            klog = _maps_klog(slot, mib)
            kw = _verdict_kwargs(mod, klog)
            strict = mod.evaluate_tier2_verdict(**kw, require_maps_384=True)
            relaxed = mod.evaluate_tier2_verdict(**kw)
            self.assertEqual(strict["maps_window_status"], status, (slot, mib))
            self.assertEqual(relaxed["maps_window_status"], status, (slot, mib))
            self.assertEqual(strict["checks"]["maps_slot3_384m_ok"], passes, (slot, mib, strict))
            self.assertEqual(strict["ok"], passes, (slot, mib, strict))
            # Default (flag off) keeps the legacy behaviour: no extra check, still PASS.
            self.assertNotIn("maps_slot3_384m_ok", relaxed["checks"])
            self.assertTrue(relaxed["ok"], (slot, mib, relaxed))
            self.assertFalse(relaxed["require_maps_384"])
            if not passes:
                reason = next(r for r in strict["failure_reasons"] if r.startswith("maps_window_not_384m:"))
                if slot is None:
                    self.assertEqual(reason, "maps_window_not_384m:ABSENT")
                else:
                    self.assertEqual(reason, f"maps_window_not_384m:{status}@slot{slot}/{mib}MiB")
            else:
                self.assertEqual(strict["failure_reasons"], [])
                self.assertEqual(strict["maps_slot"], 3)

        # Doctor `gpu_window_slots` alone (heavy_client_windows empty) is also honoured.
        kw = _verdict_kwargs(mod, _maps_klog(None, None))
        gws = {"maps_status": "OK_384", "maps_window_mib": 384, "clients": {"Maps": {"max_window_mib": 384, "slot": 3}}}
        self.assertTrue(mod.evaluate_tier2_verdict(**kw, require_maps_384=True, gpu_window_slots=gws)["ok"])
        # Disagreeing sources: the worst one wins.
        kw = _verdict_kwargs(mod, _maps_klog(3, 256))
        self.assertFalse(mod.evaluate_tier2_verdict(**kw, require_maps_384=True, gpu_window_slots=gws)["ok"])

    def test_metal_oom_regex_legacy_and_native_metal(self) -> None:
        mod = _load_mod()
        for line in (
            "Metal2Vulkan Out of memory",
            "Maps[372:4579] native-metal: buffer refused: buffer: OutOfMemory(Device)",
            "Pong Metal: c1/0 native-metal: surface import refused: no-copy buffer: OutOfMemory(Device) status=0x0",
        ):
            self.assertTrue(mod.RE_METAL_OOM.search(line), line)
        self.assertFalse(mod.RE_METAL_OOM.search("PONG ADRENO: client Maps slot 3 window 384 MiB"))
        # A line with two OutOfMemory(Device) matches still counts once (per-line rule, same as telemetry-snap).
        two = (
            "Pong Metal: native-metal: surface import refused: no-copy buffer: OutOfMemory(Device) | "
            "native-metal: texture refused: texture: OutOfMemory(Device) status=0x0\n"
        )
        st = mod.analyze_tier2_klog(_healthy_tier2_klog() + "Metal2Vulkan Out of memory\n" + two)
        self.assertEqual(st["metal_oom_count"], 2)
        self.assertEqual(st["maps_metal_oom_count"], 0)
        self.assertEqual(st["maps_sigabrt_count"], 0)
        self.assertEqual(len(st["metal_oom_samples"]), 2)

    def test_maps_384m_then_oom_sigabrt_fails_gate(self) -> None:
        mod = _load_mod()
        crash = (
            "2026-12-19 19:50:10.301 Maps[372:4579] native-metal: buffer refused: buffer: OutOfMemory(Device)\n"
            "com.apple.xpc.launchd|2026-12-19 19:50:10.397990 (user/501/UIKitApplication:com.apple.Maps[05d7]"
            "[rb-legacy] [372]) <Notice>: exited due to SIGABRT | VectorKit received null buffer from Metal | "
            "(signal info malformed), ran for 5483ms\n"
        )
        klog = _maps_klog(3, 384) + crash
        st = mod.analyze_tier2_klog(klog)
        self.assertEqual(st["metal_oom_count"], 2)  # Maps' own OOM line + the launchd null-buffer abort line
        self.assertEqual(st["maps_metal_oom_count"], 1)
        self.assertEqual(st["maps_sigabrt_count"], 1)
        kw = _verdict_kwargs(mod, klog)
        strict = mod.evaluate_tier2_verdict(**kw, require_maps_384=True)
        self.assertEqual(strict["maps_window_status"], "OK_384")
        self.assertFalse(strict["checks"]["maps_slot3_384m_ok"])
        self.assertFalse(strict["ok"])
        self.assertIn("maps_crashed_after_384m:sigabrt=1,oom=1", strict["failure_reasons"])
        self.assertEqual((strict["maps_sigabrt_count"], strict["maps_metal_oom_count"]), (1, 1))
        # Flag off: observation only, no extra check, no extra failure reason.
        relaxed = mod.evaluate_tier2_verdict(**kw)
        self.assertNotIn("maps_slot3_384m_ok", relaxed["checks"])
        self.assertNotIn("maps_crashed_after_384m:sigabrt=1,oom=1", relaxed["failure_reasons"])
        self.assertEqual(relaxed["maps_sigabrt_count"], 1)
        # Crash-free 384 MiB window stays green.
        clean = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, _maps_klog(3, 384)), require_maps_384=True)
        self.assertTrue(clean["checks"]["maps_slot3_384m_ok"])
        self.assertEqual(clean["failure_reasons"], [])
        self.assertEqual((clean["maps_sigabrt_count"], clean["maps_metal_oom_count"]), (0, 0))

    def test_maps_live_diagnosis_surfaced_in_verdict_and_summary(self) -> None:
        mod = _load_mod()
        wm = (
            "PONG ADRENO: client Maps slot 3 watermark 100% peak 383/384 MiB live {live} MiB "
            "live_peak {lp} MiB objs 20/30 refused 1 last_req 4096\n"
        )
        closed = (
            "PONG ADRENO: client Maps closed slot 3 peak 383 of 384 MiB "
            "(live_peak {lp} MiB objs_peak 30 refused 1 overflow 0)\n"
        )
        cases = (
            (360, "TRUE_LIVE_DEMAND"),
            (140, "FRAGMENTATION_OR_DEFERRED_REAP"),
        )
        for lp, diag in cases:
            klog = _maps_klog(3, 384) + wm.format(live=lp - 10, lp=lp) + closed.format(lp=lp)
            for kw_extra in ({}, {"require_maps_384": True}):
                v = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, klog), **kw_extra)
                self.assertEqual(v["maps_live_diagnosis"], diag, (lp, v))
                self.assertEqual(v["maps_live_peak_mib"], lp)
            rep = _run_session(mod, klog)
            self.assertEqual(rep["maps_live_diagnosis"], diag)
            self.assertEqual(rep["maps_live_peak_mib"], lp)
            self.assertEqual(
                rep["gpu_window_slots"]["live_window_probe"]["clients"]["Maps"]["diagnosis"], diag
            )
        # Legacy v63/v64 log: no live data -> UNOBSERVED / None, existing checks untouched.
        legacy = _maps_klog(3, 384) + "PONG ADRENO: client Maps closed slot 3 peak 383 of 384 MiB\n"
        v = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, legacy), require_maps_384=True)
        self.assertEqual(v["maps_live_diagnosis"], "UNOBSERVED")
        self.assertIsNone(v["maps_live_peak_mib"])
        self.assertTrue(v["checks"]["maps_slot3_384m_ok"])
        # Doctor report without any gpu_window_slots at all.
        legacy_doc = {"overall_verdict": "PASS", "redlines": {"categories": {}}}
        v = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, _healthy_tier2_klog(), doctor_report=legacy_doc))
        self.assertEqual((v["maps_live_diagnosis"], v["maps_live_peak_mib"]), ("UNOBSERVED", None))
        self.assertTrue(v["ok"], v)

    def test_session_exposes_telemetry_and_maps_gate(self) -> None:
        mod = _load_mod()
        guard = (
            "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[SyncAgentClient fetchSyncState]\n"
            "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[SyncAgentClient beginSync]\n"
        )
        # The guard line only exists in the early-boot klog (wrapped out of the final ring).
        early = _healthy_tier2_klog() + guard + "PONG ADRENO: client Maps slot 3 window 384 MiB\n"
        late = _healthy_tier2_klog() + _clean_zc_klog_lines() + "PONG ADRENO: client Maps slot 3 window 384 MiB\n"
        rep = _run_session(mod, late, early_klog=early, require_maps_384=True)
        self.assertTrue(rep["tier2_verdict"]["ok"], rep["tier2_verdict"])
        self.assertTrue(rep["require_maps_384"])
        self.assertEqual(rep["maps_window_status"], "OK_384")
        self.assertEqual(rep["gpu_window_slots"]["maps_status"], "OK_384")
        self.assertEqual(rep["gpu_window_slots"]["slots"]["Maps"]["slot"], 3)
        self.assertFalse(rep["compositor_stall"]["detected"])
        self.assertEqual(rep["safari_sync_guard"]["status"], "ARMED")
        self.assertTrue(rep["safari_sync_guard"]["all_slots_installed"])
        shot_names = [s["name"] for s in rep["shots"]]
        self.assertIn("01-apps15-06-maps.png", shot_names)
        self.assertIn("02-revisit-04-maps.png", shot_names)
        # Everything is JSON-serialisable for summary.json.
        json.dumps(rep)

        rep_legacy = _run_session(mod, _maps_klog(3, 256), require_maps_384=True)
        self.assertFalse(rep_legacy["tier2_verdict"]["ok"])
        self.assertEqual(rep_legacy["maps_window_status"], "LEGACY_256")
        self.assertEqual(rep_legacy["safari_sync_guard"]["status"], "ABSENT")
        rep_obs = _run_session(mod, _maps_klog(3, 256))
        self.assertTrue(rep_obs["tier2_verdict"]["ok"], rep_obs["tier2_verdict"])
        self.assertEqual(rep_obs["maps_window_status"], "LEGACY_256")

    def test_task32_expected_bundle_and_foreground_match_branches(self) -> None:
        mod = _load_mod()
        # expected_bundle extraction
        self.assertEqual(mod.extract_expected_bundle("bundle:com.apple.Maps"), "com.apple.Maps")
        self.assertEqual(mod.extract_expected_bundle("https://example.com/x"), "com.apple.mobilesafari")
        self.assertIsNone(mod.extract_expected_bundle("unlock"))
        self.assertIsNone(mod.extract_expected_bundle("bundle:"))
        self.assertIsNone(mod.extract_expected_bundle(None))
        # observation from status docs (string / dict / absent)
        self.assertEqual(mod.observe_foreground_bundle({"foreground_bundle": "com.apple.Maps"}), ("com.apple.Maps", "foreground_bundle"))
        self.assertEqual(
            mod.observe_foreground_bundle({"frontmost_bundle": {"bundle_id": "com.xingin.discover"}}),
            ("com.xingin.discover", "frontmost_bundle"),
        )
        self.assertEqual(mod.observe_foreground_bundle({"batt_mv": 4300}), (None, None))
        self.assertEqual(mod.observe_foreground_bundle(None), (None, None))
        # foreground_match: match / mismatch / unknown
        self.assertIs(mod.foreground_match("com.apple.Maps", "com.apple.Maps"), True)
        self.assertIs(mod.foreground_match("com.apple.Maps", "com.xingin.discover"), False)
        self.assertIsNone(mod.foreground_match("com.apple.Maps", None))
        self.assertIsNone(mod.foreground_match(None, "com.apple.Maps"))

        klog = _healthy_tier2_klog() + _clean_zc_klog_lines() + "PONG ADRENO: client Maps slot 3 window 384 MiB\n"
        # (a) no foreground field in status (today's debugd): everything None, existing shot gating untouched.
        rep_none = _run_session(mod, klog, require_maps_384=True)
        guard = rep_none["foreground_bundle_guard"]
        self.assertEqual((guard["interface"], guard["matched"], guard["mismatched"]), ("unavailable", 0, 0))
        self.assertGreater(guard["shots_with_expected_bundle"], 0)
        self.assertEqual(guard["unknown"], guard["shots_with_expected_bundle"])
        maps_shot = next(s for s in rep_none["shots"] if s["name"] == "01-apps15-06-maps.png")
        self.assertEqual(maps_shot["expected_bundle"], "com.apple.Maps")
        self.assertIsNone(maps_shot["observed_bundle"])
        self.assertIsNone(maps_shot["foreground_match"])
        home = next(s for s in rep_none["shots"] if s["name"] == "00-tier2-boot-home.png")
        self.assertEqual((home["expected_bundle"], home["foreground_match"]), (None, None))
        self.assertTrue(rep_none["tier2_verdict"]["checks"]["shots_valid_nonblack_ok"])
        self.assertTrue(rep_none["tier2_verdict"]["ok"], rep_none["tier2_verdict"])

        # (b) foreground field present, always follows the last open target -> all expected shots match.
        rep_match = _run_session(
            mod, klog, require_maps_384=True,
            status_fn=lambda t: {"foreground_bundle": mod.extract_expected_bundle(t) or ""},
        )
        g_m = rep_match["foreground_bundle_guard"]
        self.assertEqual((g_m["interface"], g_m["mismatched"], g_m["unknown"]), ("status_field", 0, 0))
        self.assertEqual(g_m["matched"], g_m["shots_with_expected_bundle"])
        self.assertIs(next(s for s in rep_match["shots"] if s["name"] == "01-apps15-06-maps.png")["foreground_match"], True)

        # (c) Maps never reaches the foreground: location prompt of xhs stays in front -> flagged mismatch, verdict unchanged.
        rep_bad = _run_session(
            mod, klog, require_maps_384=True,
            status_fn=lambda t: {
                "foreground_bundle": "com.xingin.discover" if t == "bundle:com.apple.Maps" else mod.extract_expected_bundle(t)
            },
        )
        g_b = rep_bad["foreground_bundle_guard"]
        self.assertEqual(g_b["mismatched_shots"], ["01-apps15-06-maps.png", "02-revisit-04-maps.png"])
        bad_shot = next(s for s in rep_bad["shots"] if s["name"] == "01-apps15-06-maps.png")
        self.assertEqual(
            (bad_shot["expected_bundle"], bad_shot["observed_bundle"], bad_shot["foreground_match"]),
            ("com.apple.Maps", "com.xingin.discover", False),
        )
        self.assertEqual(rep_bad["tier2_verdict"]["ok"], rep_match["tier2_verdict"]["ok"])
        json.dumps(rep_bad)

    def test_telemetry_failure_never_aborts_wave(self) -> None:
        mod = _load_mod()

        def _boom(_name: str):
            raise RuntimeError("telemetry-snap unavailable")

        mod._load_sibling_module = _boom
        tel = mod._derive_wave_telemetry(_healthy_tier2_klog())
        for key in ("compositor_stall", "gpu_window_slots", "safari_sync_guard"):
            self.assertEqual(tel[key]["status"], "ERROR")
            self.assertIn("telemetry-snap unavailable", tel[key]["error"])

    def test_daemon_split_telemetry_bg_non_blocking_but_ui_core_blocks(self) -> None:
        mod = _load_mod()
        klog = _healthy_tier2_klog()

        def _v(health_text: str, health_rc: int = 0):
            kw = _verdict_kwargs(mod, klog, health_text=health_text)
            kw["health_rc"] = health_rc
            return mod.evaluate_tier2_verdict(**kw)

        ok = _v(_SPLIT_TELEMETRY_ONLY)
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["crashes"], 3)
        self.assertEqual(ok["blocking_crashes"], 0)
        self.assertEqual(ok["daemon_split"], {"ui_core": 0, "telemetry_bg": 3})
        self.assertTrue(ok["checks"]["zero_redline_and_zero_crash_ok"])

        # `zctl health` always prints `(non-blocking)`; the numbers decide.
        ui = _v("Crashes:       4\nDaemon split:  ui_core=1 telemetry_bg=3 (non-blocking)\n")
        self.assertFalse(ui["ok"])
        self.assertFalse(ui["checks"]["zero_redline_and_zero_crash_ok"])
        self.assertEqual(ui["blocking_crashes"], 1)
        self.assertIn("ui_core_crash:1", ui["failure_reasons"])

        # ui_core>0 blocks even when nothing is telemetry.
        ui_only = _v("Crashes:       1\nDaemon split:  ui_core=1 telemetry_bg=0 (non-blocking)\n")
        self.assertFalse(ui_only["ok"])

        # Phase 80 shape: app crashes (Maps SIGABRT, WidgetRenderer) land outside both buckets and still block.
        app = _v("Crashes:       5\nDaemon split:  ui_core=0 telemetry_bg=3 (non-blocking)\n")
        self.assertFalse(app["ok"])
        self.assertIn("non_telemetry_crash:2", app["failure_reasons"])

        # Without a Daemon split line any crash blocks (legacy behaviour); zero crashes still pass.
        legacy_bad = _v("Crashes: 1\n")
        self.assertFalse(legacy_bad["ok"])
        self.assertIn("crashes_without_daemon_split:1", legacy_bad["failure_reasons"])
        self.assertTrue(_v("Crashes: 0\n")["ok"])
        # A failing `zctl health` rc always blocks regardless of the split.
        self.assertFalse(_v(_SPLIT_TELEMETRY_ONLY, health_rc=1)["ok"])

        # End-to-end: the real Phase 100A / Gate #6 health text shape passes through a full session.
        rep = _run_session(mod, klog, health_text=_SPLIT_TELEMETRY_ONLY)
        self.assertTrue(rep["tier2_verdict"]["ok"], rep["tier2_verdict"])

    def test_cli_flags(self) -> None:
        mod = _load_mod()
        parser = mod.build_parser(Path("/nonexistent-src"))
        args = parser.parse_args([])
        self.assertFalse(args.require_maps_384)
        self.assertFalse(args.require_maps_512)
        self.assertTrue(args.strict_compositor_stall)
        args = parser.parse_args(["--require-maps-384", "--require-maps-512", "--no-strict-compositor-stall"])
        self.assertTrue(args.require_maps_384)
        self.assertTrue(args.require_maps_512)
        self.assertFalse(args.strict_compositor_stall)
        args = parser.parse_args(["--strict-compositor-stall"])
        self.assertTrue(args.strict_compositor_stall)
        src = MOD_PATH.read_text(encoding="utf-8")
        self.assertIn("--require-maps-384", src)
        self.assertIn("--require-maps-512", src)
        self.assertIn("require_maps_384=args.require_maps_384", src)
        self.assertIn("require_maps_512=args.require_maps_512", src)

    def test_v71_require_maps_512_gate_and_384_compat(self) -> None:
        mod = _load_mod()
        # 512 MiB on slot 3 passes BOTH --require-maps-384 and --require-maps-512.
        klog_512 = _maps_klog(3, 512)
        kw_512 = _verdict_kwargs(mod, klog_512)
        v384 = mod.evaluate_tier2_verdict(**kw_512, require_maps_384=True)
        v512 = mod.evaluate_tier2_verdict(**kw_512, require_maps_512=True)
        self.assertTrue(v384["ok"], v384)
        self.assertTrue(v512["ok"], v512)
        self.assertTrue(v512["checks"]["maps_slot3_512m_ok"])
        self.assertEqual(v512["maps_window_mib"], 512)
        self.assertEqual(v512["maps_window_status"], "OK_384")

        # 384 MiB fails --require-maps-512 while still passing --require-maps-384.
        kw_384 = _verdict_kwargs(mod, _maps_klog(3, 384))
        self.assertTrue(mod.evaluate_tier2_verdict(**kw_384, require_maps_384=True)["ok"])
        v384_strict512 = mod.evaluate_tier2_verdict(**kw_384, require_maps_512=True)
        self.assertFalse(v384_strict512["ok"])
        self.assertFalse(v384_strict512["checks"]["maps_slot3_512m_ok"])
        self.assertIn("maps_window_not_512m:OK_384@slot3/384MiB", v384_strict512["failure_reasons"])

        # 512 MiB with Maps Metal OOM must fail --require-maps-512.
        klog_512_oom = (
            _maps_klog(3, 512)
            + "2026-12-21 08:10:00.123 Maps[387:5100] native-metal: texture refused: OutOfMemory(Device)\n"
        )
        v_oom = mod.evaluate_tier2_verdict(**_verdict_kwargs(mod, klog_512_oom), require_maps_512=True)
        self.assertFalse(v_oom["ok"])
        self.assertFalse(v_oom["checks"]["maps_slot3_512m_ok"])
        self.assertIn("maps_crashed_after_512m:sigabrt=0,oom=1", v_oom["failure_reasons"])

        # Session with require_maps_512=True captures Maps shots and records flag.
        rep_512 = _run_session(mod, _maps_klog(3, 512) + _clean_zc_klog_lines(), require_maps_512=True)
        self.assertTrue(rep_512["tier2_verdict"]["ok"], rep_512["tier2_verdict"])
        self.assertTrue(rep_512["require_maps_512"])
        shot_names = [s["name"] for s in rep_512["shots"]]
        self.assertIn("01-apps15-06-maps.png", shot_names)
        self.assertIn("02-revisit-04-maps.png", shot_names)

    def test_system_alert_detect_dismiss_and_zero_false_tap_on_normal_ui(self) -> None:
        mod = _load_mod()

        def _write_rgb_png(path: Path, width: int, height: int, pixels: bytearray) -> None:
            def _chunk(ctype: bytes, payload: bytes) -> bytes:
                crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
                return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

            ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
            rows = bytearray()
            stride = width * 3
            for y in range(height):
                rows.append(0)
                rows.extend(pixels[y * stride : (y + 1) * stride])
            png = (
                b"\x89PNG\r\n\x1a\n"
                + _chunk(b"IHDR", ihdr)
                + _chunk(b"IDAT", zlib.compress(bytes(rows)))
                + _chunk(b"IEND", b"")
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(png)

        def _make_alert_png(path: Path, w: int = 216, h: int = 192) -> None:
            px = bytearray([235, 235, 235] * (w * h))
            sep_y = int(round(0.52 * h))
            x_l = int(round(0.37 * w))
            x_r = int(round(0.63 * w))
            # Horizontal card separator above two-button bar
            for x in range(x_l, x_r):
                o = (sep_y * w + x) * 3
                px[o : o + 3] = bytes((170, 170, 170))
            # Centered vertical divider between left/right buttons
            mid_x = w // 2
            for y in range(sep_y + 1, min(h, sep_y + int(round(0.055 * h)))):
                o = (y * w + mid_x) * 3
                px[o : o + 3] = bytes((170, 170, 170))
            # iOS system-blue button labels in both left and right halves
            by0 = sep_y + 3
            by1 = min(h, sep_y + int(round(0.042 * h)))
            for y in range(by0, by1):
                for x in range(int(round(0.42 * w)), int(round(0.47 * w))):
                    o = (y * w + x) * 3
                    px[o : o + 3] = bytes((10, 122, 255))
                for x in range(int(round(0.53 * w)), int(round(0.58 * w))):
                    o = (y * w + x) * 3
                    px[o : o + 3] = bytes((10, 122, 255))
            _write_rgb_png(path, w, h, px)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # 1) Landscape (wori=1) and portrait (wori=4) centered two-button alerts are both detected
            for fname, dims in (("alert-land.png", (216, 192)), ("alert-port.png", (192, 216))):
                p_al = td_p / fname
                _make_alert_png(p_al, dims[0], dims[1])
                det = mod.detect_system_alert(p_al)
                self.assertTrue(det["detected"], (fname, det))
                self.assertIsNotNone(det["tap_xy"])
                tx, ty = det["tap_xy"]
                self.assertGreater(tx, dims[0] // 2)
                self.assertGreater(ty, det["sep_y"])

            # 2) Normal map/app screen (no centered alert) and narrow outer cover frame must NOT trigger
            p_norm = td_p / "normal-map.png"
            _make_png(p_norm, 216, 192, (215, 228, 200))
            self.assertFalse(mod.detect_system_alert(p_norm)["detected"])

            p_outer = td_p / "outer-narrow.png"
            _make_alert_png(p_outer, 108, 252)
            self.assertFalse(mod.detect_system_alert(p_outer)["detected"])

            # 3) Session with residual XHS location prompt on 02-revisit-04-maps.png dismisses it & reopens Maps;
            #    normal non-alert screens receive ZERO `tap` commands.
            taps: list[tuple[str, ...]] = []
            reopens: list[str] = []
            dismissed_flag = {"done": False}

            def _zctl(host: str, *args: str, timeout: float = 30.0):
                cmd = args[0]
                if cmd == "tap":
                    taps.append(args)
                    dismissed_flag["done"] = True
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "open":
                    reopens.append(args[1])
                    return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
                if cmd == "shot":
                    out_p = Path(args[args.index("-o") + 1])
                    if out_p.name == "02-revisit-04-maps.png" and not dismissed_flag["done"]:
                        _make_alert_png(out_p, 216, 192)
                    else:
                        _make_png(out_p, 216, 192, (60, 120, 180))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if cmd == "status":
                    return SimpleNamespace(returncode=0, stdout='{"batt_mv":4300}', stderr="")
                if cmd == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\n", stderr="")
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=_maps_klog(3, 512) + _clean_zc_klog_lines(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            _, rep = mod.run_tier2_apps15_session(
                host="127.0.0.1",
                out_dir=td_p / "sess",
                zctl_fn=_zctl,
                dwell_s=0.0,
                revisit_dwell_s=0.0,
                sleep_fn=lambda _s: None,
                require_maps_512=True,
            )
            self.assertTrue(rep["tier2_verdict"]["ok"], rep["tier2_verdict"])
            self.assertEqual(len(taps), 1)
            self.assertIn("--from-shot-scale", taps[0])
            self.assertEqual(len(rep["alert_dismissals"]), 1)
            self.assertEqual(rep["alert_dismissals"][0]["shot"], "02-revisit-04-maps.png")
            self.assertTrue(rep["alert_dismissals"][0]["dismissed"])
            # Clean session without any alert triggers ZERO taps
            taps.clear()
            dismissed_flag["done"] = True
            _, rep_clean = mod.run_tier2_apps15_session(
                host="127.0.0.1",
                out_dir=td_p / "sess-clean",
                zctl_fn=_zctl,
                dwell_s=0.0,
                revisit_dwell_s=0.0,
                sleep_fn=lambda _s: None,
                require_maps_512=True,
            )
            self.assertTrue(rep_clean["tier2_verdict"]["ok"])
            self.assertEqual(len(taps), 0)
            self.assertEqual(rep_clean["alert_dismissals"], [])

    def test_esp_boot_and_reboot_android_zero_abl_transport(self) -> None:
        import os

        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_fake_tier2_image(root)
            out_dir = root / "out-esp"
            calls: list[list[str]] = []

            def fake_run(cmd, *, env=None, timeout=60.0):
                self.assertGreater(timeout, 0)
                calls.append(list(cmd))
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    self.assertIn("--boot-via", cmd)
                    self.assertEqual(cmd[cmd.index("--boot-via") + 1], "esp-boot")
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined and "status" in joined:
                    # Short uptime (90s << 2460s cooldown) MUST be allowed under esp-boot; battery temp 31.0C OK
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "status": {"uptime_s": 90, "batt_temp_dc": 310}}),
                        stderr="",
                    )
                if "esp-boot.py" in joined and " boot " in joined:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"status": "PASS", "debugd_host": "10.0.0.2"}),
                        stderr="",
                    )
                if "esp-boot.py" in joined and "return-android" in joined:
                    # klog MUST already be saved before return-android is invoked!
                    self.assertTrue((out_dir / "klog-tier2-apps15.txt").is_file())
                    self.assertGreater((out_dir / "klog-tier2-apps15.txt").stat().st_size, 0)
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"status": "PASS"}), stderr="")
                raise AssertionError(f"unexpected ABL or unknown command under esp-boot: {cmd}")

            def fake_zctl(host: str, *zargs: str, timeout: float = 30.0):
                c = zargs[0]
                if c == "shot":
                    out_p = Path(zargs[zargs.index("-o") + 1])
                    _make_png(out_p, 64, 64, (48, 96, 140))
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                if c == "status":
                    return SimpleNamespace(returncode=0, stdout='{"batt_mv":4200,"cpu_thermal_lvl":0}', stderr="")
                if c == "health":
                    return SimpleNamespace(returncode=0, stdout="Crashes: 0\nDaemon split: ui_core=0 telemetry_bg=0\n", stderr="")
                if c == "log":
                    return SimpleNamespace(returncode=0, stdout=_healthy_tier2_klog(), stderr="")
                return SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

            rc = mod.main(
                [
                    "--image", str(img),
                    "--out", str(out_dir),
                    "--boot-via", "esp-boot",
                    "--dwell-s", "0",
                    "--heavy-dwell-s", "0",
                    "--revisit-dwell-s", "0",
                ],
                run_cmd_fn=fake_run,
                zctl_fn=fake_zctl,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(rc, 0)
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["boot_via"], "esp-boot")
            self.assertTrue(summary["cooldown_skipped_for_esp_boot"])
            self.assertTrue(summary["return_android_ok"])
            self.assertEqual(summary["return_via"], "esp-boot:return-android")
            self.assertFalse(any("usb-attach.py" in " ".join(c) or c[0] == "fastboot" for c in calls))

            # Thermal gate MUST STILL block under esp-boot when batt_temp_c > max_batt_temp_c
            out_hot = root / "out-hot"

            def fake_run_hot(cmd, *, env=None, timeout=60.0):
                joined = " ".join(cmd)
                if "daily-use-regression.py" in joined:
                    return SimpleNamespace(returncode=0, stdout="DRY_RUN OK\n", stderr="")
                if "lan-rescue.py" in joined and "status" in joined:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "status": {"uptime_s": 90, "batt_temp_dc": 395}}),
                        stderr="",
                    )
                raise AssertionError(f"must stop on thermal violation before booting: {cmd}")

            rc_hot = mod.main(
                ["--image", str(img), "--out", str(out_hot), "--boot-via", "esp-boot", "--dwell-s", "0"],
                run_cmd_fn=fake_run_hot,
                zctl_fn=fake_zctl,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(rc_hot, 1)
            hot_sum = json.loads((out_hot / "summary.json").read_text(encoding="utf-8"))
            self.assertIn("Battery temp violation", hot_sum.get("error", ""))


if __name__ == "__main__":
    unittest.main()
