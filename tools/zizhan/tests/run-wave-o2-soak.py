#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/run-wave-o2-soak.py (Phase 70 O-2 soak)."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "tools/zizhan/mac/run-wave-o2-soak.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_o2_soak_test", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_png(path: Path, width: int, height: int, rgb: tuple[int, int, int]) -> None:
    """Create a valid 8-bit RGB PNG filled with `rgb` (stdlib only)."""
    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + bytes(rgb) * width
    idat = zlib.compress(row * height)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def _healthy_klog(
    *,
    folds: int = 6,
    sleep_cycles: int = 2,
    touch_posted: int = 38,
    backboardd_kill: bool = False,
    clock_flash: bool = False,
    wifi_drop: bool = False,
) -> str:
    lines = [
        "Darwin Kernel Version 24.6.0: arm64",
        "MiniIOMobileFramebuffer: O-2 dispext0 TimingElement published (1080x2520 @ 60 Hz ID=1 EOTF=0)",
        "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 60 Hz, id=2)",
        "MiniIOMobileFramebuffer: O-2 dispext0 UserClient opened by backboardd[43]",
        "ZIZHAN_OUTER_NATIVE: REGISTERED swap-aware 1080x2520 present hook (opt-in zizhan_outer_native=2)",
    ]
    for i in range(1, folds + 1):
        lines.extend([
            "MiniIOMobileFramebuffer: O-2 dispext0 hotplug connected=1 sec=1 hp=1 (no backboardd kill)",
            "MiniIOMobileFramebuffer: O-2 dispext0 RequestPowerChange (sc=1 in0=0x1)",
            "MiniIOMobileFramebuffer: O-2 dispext0 SetDisplayDevice idx=2",
            "MiniIOMobileFramebuffer: O-2 dispext0 SetDigitalOutMode ack (external-0: 1,1 -> 1080x2520)",
            f"MiniIOMobileFramebuffer: O-2 dispext0 swap #{i} 1080x958 stride=4352 src=0,0 1080x958 dst=0,781 1080x958 outerFn=1",
            f"ZIZHAN_OUTER_NATIVE: frame #{i} 1080x958 stride=4352 dst=0,781 1080x958 rows=958 scale_q8=144",
            "ZIZHAN_OUTER_POWER: PASS target=on reason=fold-close rc=0 dbv=0x133",
            "ZIZHAN_OUTER_DESKTOP: ACTIVE viewport=1080x2520@native mode=O-2 pill=0",
        ])
        if i == folds:
            for _ in range(sleep_cycles):
                lines.extend([
                    "ZIZHAN_OUTER_FOLD: cover->blank reason=power-key-off prev_view=3 prev_display=1 slept=1 end_display=0",
                    "MiniIOMobileFramebuffer: O-2 dispext0 RequestPowerChange (sc=1 in0=0x0)",
                    "ZIZHAN_OUTER_FOLD: toggle clock->desktop view=3 prev_display=0 woke=1",
                    "ZIZHAN_OUTER_DESKTOP: ACTIVE viewport=1080x2520@native mode=O-2 pill=0",
                    "MiniIOMobileFramebuffer: O-2 dispext0 RequestPowerChange (sc=1 in0=0x1)",
                ])
        posted = touch_posted if i == folds else 0
        events = (touch_posted + 4) if i == folds else 0
        lines.extend([
            "MiniIOMobileFramebuffer: O-2 dispext0 hotplug connected=0 sec=1 hp=1 (no backboardd kill)",
            f"ZIZHAN_OUTER_TOUCH_LIVE: DOWN events={events} posted={posted} hud_taps=0 toggles=0 restored=1 irq_end=1",
            "MiniIOMobileFramebuffer: O-2 dispext0 SetDisplayDevice idx=1",
            "MiniIOMobileFramebuffer: O-2 dispext0 RequestPowerChange (sc=1 in0=0x0)",
            "ZIZHAN_OUTER_POWER: PASS target=off reason=fold-open rc=0 dbv=0x0",
        ])
    if backboardd_kill:
        lines.append("MiniIOMobileFramebuffer: O-3 soft-reload backboardd pid=43")
    if clock_flash:
        lines.append("ZIZHAN_OUTER_FOLD: blank->clock reason=power-key-on hold_s=15")
    if wifi_drop:
        lines.append("PONG WIFI: link down")
    return "\n".join(lines) + "\n"


class TestRunWaveO2Soak(unittest.TestCase):
    def test_silence_and_hygiene_invariants(self) -> None:
        src = MOD_PATH.read_text(encoding="utf-8")
        for forbidden in (
            "zizhancompat://audio",
            "zizhancompat://haptics",
            "zizhan_audio_attended",
            "/Users/",
        ):
            self.assertNotIn(forbidden, src)
        self.assertIn("--require-silent-bootargs", src)
        self.assertIn("return_to_android_from_ios", src)

    def test_png_decode_and_roi_compare(self) -> None:
        mod = _load_mod()
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "a.png"
            p2 = Path(td) / "b.png"
            p_blk = Path(td) / "blk.png"
            _make_png(p1, 54, 126, (40, 80, 120))
            _make_png(p2, 54, 126, (180, 90, 40))
            _make_png(p_blk, 54, 126, (0, 0, 0))

            a1 = mod.analyze_png(p1, roi_norm=mod.VIEWPORT_NORM)
            self.assertTrue(a1["ok"])
            self.assertEqual(a1["width"], 54)
            self.assertEqual(a1["height"], 126)

            ab = mod.analyze_png(p_blk, roi_norm=mod.VIEWPORT_NORM)
            self.assertFalse(ab["ok"])
            self.assertFalse(ab["nonblack"])

            cmp_same = mod.compare_png_roi(p1, p1, roi_norm=mod.VIEWPORT_NORM)
            self.assertTrue(cmp_same["ok"])
            self.assertEqual(cmp_same["mean_abs_diff"], 0.0)

            cmp_diff = mod.compare_png_roi(p1, p2, roi_norm=mod.VIEWPORT_NORM)
            self.assertTrue(cmp_diff["ok"])
            self.assertGreater(cmp_diff["mean_abs_diff"], 20.0)

    def test_session_mock_e2e_pass_and_regressions(self) -> None:
        mod = _load_mod()
        calls: list[tuple[str, ...]] = []

        def _run_mock(klog_text: str, *, same_swipe_shot: bool = False, same_app_shot: bool = False):
            state = {"lid": 0, "view": 0, "zc": 100, "sb": 0}
            calls.clear()

            def _zctl(host: str, *args: str, timeout: float = 30.0):
                calls.append(tuple(args))
                cmd = args[0]
                if cmd == "status":
                    state["zc"] += 15
                    lid_s = "closed" if state["lid"] else "open"
                    view_s = "desktop-1:1" if state["view"] == 3 else "off"
                    out = (
                        f"Uptime:        80s  (klog=500000 B, pmsg=1000 B)\n"
                        f"Panels:        lid={lid_s} (hall=auto)  outer={view_s} (1080x2520)  "
                        f"inner_pwr=1 zc_tag={state['zc']} (2160x1916)\n"
                        f"Hot-UI:        stock  sb_execs={state['sb']}  rollbacks=0\n"
                    )
                    return SimpleNamespace(returncode=0, stdout=out, stderr="")
                if cmd == "fold":
                    st = args[1]
                    if st == "closed":
                        state["lid"] = 1
                        state["view"] = 3
                    elif st == "open":
                        state["lid"] = 0
                        state["view"] = 0
                    return SimpleNamespace(returncode=0, stdout="ok", stderr="")
                if cmd == "shot":
                    out_idx = args.index("-o") + 1
                    out_p = Path(args[out_idx])
                    name = out_p.name
                    color = (40, 80, 120)
                    if "swipe-left" in name and not same_swipe_shot:
                        color = (160, 70, 50)
                    elif "notes" in name and "home-after" not in name and not same_app_shot:
                        color = (220, 210, 140)
                    elif "settings" in name and "home-after" not in name and not same_app_shot:
                        color = (200, 200, 210)
                    _make_png(out_p, 54, 126, color)
                    return SimpleNamespace(returncode=0, stdout="Saved", stderr="")
                if cmd == "health":
                    return SimpleNamespace(
                        returncode=0,
                        stdout="=== Zizhan Health Report (verdict=PASS) ===\nCrashes:       0\n",
                        stderr="",
                    )
                if cmd == "log":
                    return SimpleNamespace(returncode=0, stdout=klog_text, stderr="")
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with tempfile.TemporaryDirectory() as td:
                _h, rep = mod.run_o2_soak_session(
                    host="127.0.0.1",
                    out_dir=Path(td),
                    zctl_fn=_zctl,
                    discover_fn=lambda _d: "127.0.0.1",
                    sleep_fn=lambda _s: None,
                    fold_cycles=5,
                    sleep_cycles=2,
                    sleep_ms=6000,
                    settle_fold_s=0.0,
                    settle_unfold_s=0.0,
                    touch_hold_s=0.0,
                    app_wait_s=0.0,
                )
                return rep

        # 1. Clean 5/5 PASS
        rep_ok = _run_mock(_healthy_klog())
        self.assertTrue(rep_ok["o2_soak_verdict"]["ok"], rep_ok["o2_soak_verdict"])
        self.assertEqual(len(rep_ok["fold_cycles"]), 5)
        self.assertEqual(len(rep_ok["sleep_cycles"]), 2)
        self.assertEqual(rep_ok["o2_soak_verdict"]["details"]["touch_posted_total"], 38)
        self.assertEqual(rep_ok["o2_soak_verdict"]["details"]["klog_doctor_redline_hits"], 0)
        # Phase 98G / DU-176 telemetry is passed through the session report and verdict details.
        self.assertIn("compositor_stall", rep_ok["klog_doctor"])
        self.assertIn("gpu_window_slots", rep_ok["klog_doctor"])
        self.assertIs(rep_ok["klog_doctor"]["compositor_stall"]["detected"], False)
        self.assertEqual(rep_ok["o2_soak_verdict"]["reasons"], [])
        # Verify letterbox negative control and viewport swipe coordinates were dispatched
        self.assertIn(("tap", "540", "300", "--panel", "outer", "--ms", "60"), calls)
        self.assertIn(
            ("swipe", "960", "1520", "120", "1520", "--panel", "outer", "--ms", "260", "--steps", "16"),
            calls,
        )

        # 2. Touch not posted -> FAIL
        rep_no_touch = _run_mock(_healthy_klog(touch_posted=0))
        self.assertFalse(rep_no_touch["o2_soak_verdict"]["ok"])
        self.assertFalse(rep_no_touch["o2_soak_verdict"]["checks"]["folded_touch_viewport_ok"])

        # 3. Swipe did not change UI -> FAIL
        rep_no_swipe = _run_mock(_healthy_klog(), same_swipe_shot=True)
        self.assertFalse(rep_no_swipe["o2_soak_verdict"]["ok"])
        self.assertFalse(rep_no_swipe["o2_soak_verdict"]["checks"]["folded_touch_viewport_ok"])

        # 4. App did not visibly change from home -> FAIL
        rep_no_app = _run_mock(_healthy_klog(), same_app_shot=True)
        self.assertFalse(rep_no_app["o2_soak_verdict"]["ok"])
        self.assertFalse(rep_no_app["o2_soak_verdict"]["checks"]["folded_apps_roundtrip_ok"])

        # 5. Legacy clock flash during folded sleep/wake -> FAIL
        rep_clock = _run_mock(_healthy_klog(clock_flash=True))
        self.assertFalse(rep_clock["o2_soak_verdict"]["ok"])
        self.assertFalse(rep_clock["o2_soak_verdict"]["checks"]["folded_deep_sleep_wake_ok"])

        # 6. backboardd kill -> FAIL
        rep_kill = _run_mock(_healthy_klog(backboardd_kill=True))
        self.assertFalse(rep_kill["o2_soak_verdict"]["ok"])
        self.assertFalse(rep_kill["o2_soak_verdict"]["checks"]["zero_regression_and_klog_doctor_ok"])

        # 7. audio_hal_bindfs_failed (result=-1 errno=1) -> HARD FAIL + audio_timeline reports hal_not_mounted
        bindfs_fail_klog = (
            "Pong init: Darwin24 board HAL view result=-1 errno=1\n" + _healthy_klog()
        )
        rep_bindfs_fail = _run_mock(bindfs_fail_klog)
        self.assertFalse(rep_bindfs_fail["o2_soak_verdict"]["ok"])
        self.assertFalse(rep_bindfs_fail["o2_soak_verdict"]["checks"]["zero_regression_and_klog_doctor_ok"])
        self.assertTrue(rep_bindfs_fail["o2_soak_verdict"]["details"]["audio_hal_bindfs_failed"])
        self.assertEqual(rep_bindfs_fail["o2_soak_verdict"]["details"]["audio_hal_bindfs_failed_count"], 1)
        self.assertIn("audio_hal_bindfs_failed", rep_bindfs_fail["o2_soak_verdict"]["details"]["failed_redlines"])
        self.assertTrue(rep_bindfs_fail["audio_timeline"]["ok"])
        self.assertFalse(rep_bindfs_fail["audio_timeline"]["bindfs_ok"])
        self.assertEqual(rep_bindfs_fail["audio_timeline"]["verdict"], "hal_not_mounted")

        # 8. Healthy bindfs (result=0 errno=0) + HAL loaded -> PASS and non-blocking read-only audio_timeline telemetry
        bindfs_ok_klog = (
            "Pong init: Darwin24 board HAL view result=0 errno=0\n"
            "ZizhanAudio HAL: AudioServerPlugIn factory accepted\n"
            "ZizhanAudio HAL: AudioServerPlugIn initialized connected=1\n"
            + _healthy_klog()
        )
        rep_bindfs_ok = _run_mock(bindfs_ok_klog)
        self.assertTrue(rep_bindfs_ok["o2_soak_verdict"]["ok"], rep_bindfs_ok["o2_soak_verdict"])
        self.assertFalse(rep_bindfs_ok["o2_soak_verdict"]["details"]["audio_hal_bindfs_failed"])
        self.assertEqual(rep_bindfs_ok["o2_soak_verdict"]["details"]["audio_hal_bindfs_failed_count"], 0)
        self.assertTrue(rep_bindfs_ok["audio_timeline"]["ok"])
        self.assertTrue(rep_bindfs_ok["audio_timeline"]["bindfs_ok"])
        self.assertTrue(rep_bindfs_ok["audio_timeline"]["hal_loaded"])
        self.assertEqual(rep_bindfs_ok["audio_timeline"]["verdict"], "no_playback_exercised")

    def test_audio_hal_bindfs_defense_in_depth_and_timeline_fault_isolation(self) -> None:
        mod = _load_mod()
        # Defense-in-depth: klog_stats audio_hal_bindfs_failed_count > 0 fails verdict even if doctor_report is stubbed PASS
        klog_stats = mod.analyze_o2_soak_klog(
            "Pong init: Darwin24 board HAL view result=-1 errno=1\n" + _healthy_klog()
        )
        self.assertTrue(klog_stats["audio_hal_bindfs_failed"])
        self.assertEqual(klog_stats["audio_hal_bindfs_result"], -1)
        self.assertEqual(klog_stats["audio_hal_bindfs_errno"], 1)
        verdict = mod.evaluate_o2_soak_verdict(
            klog_stats=klog_stats,
            fold_cycles=[{"ok": True}] * 5,
            expected_fold_cycles=5,
            touch_report={
                "commands_ok": True,
                "letterbox_no_bounce_ok": True,
                "post_touch_hold_ok": True,
                "shots_ok": True,
                "ui_changed_on_swipe": True,
            },
            apps_report={
                "notes_shot_ok": True,
                "home_after_notes_ok": True,
                "settings_shot_ok": True,
                "home_after_settings_ok": True,
                "notes_distinct_from_home": True,
                "settings_distinct_from_home": True,
            },
            sleep_cycles=[{"ok": True}] * 2,
            expected_sleep_cycles=2,
            sb_execs_before=0,
            sb_execs_after=0,
            final_unfold_ok=True,
            health_rc=0,
            health_text="verdict=PASS",
            doctor_report={"overall_verdict": "PASS", "redlines": {"total_redline_hits": 0}},
        )
        self.assertFalse(verdict["ok"])
        self.assertFalse(verdict["checks"]["zero_regression_and_klog_doctor_ok"])
        self.assertTrue(verdict["details"]["audio_hal_bindfs_failed"])
        self.assertIn("audio_hal_bindfs_failed", verdict["details"]["failed_redlines"])

        # Fault isolation: unexpected error in optional zizhan-audio-timeline never raises
        with tempfile.TemporaryDirectory() as td:
            def _boom(_name: str):
                raise RuntimeError("simulated timeline failure")

            tl = mod.run_audio_timeline_telemetry(out_dir=Path(td), load_module_fn=_boom)
            self.assertFalse(tl["ok"])
            self.assertEqual(tl["verdict"], "error")
            self.assertIn("simulated timeline failure", tl["warning"])

    def _green_verdict_kwargs(self) -> dict:
        mod = _load_mod()
        return dict(
            klog_stats=mod.analyze_o2_soak_klog(_healthy_klog()),
            fold_cycles=[{"ok": True}] * 5,
            expected_fold_cycles=5,
            touch_report={
                "commands_ok": True,
                "letterbox_no_bounce_ok": True,
                "post_touch_hold_ok": True,
                "shots_ok": True,
                "ui_changed_on_swipe": True,
            },
            apps_report={
                "notes_shot_ok": True,
                "home_after_notes_ok": True,
                "settings_shot_ok": True,
                "home_after_settings_ok": True,
                "notes_distinct_from_home": True,
                "settings_distinct_from_home": True,
            },
            sleep_cycles=[{"ok": True}] * 2,
            expected_sleep_cycles=2,
            sb_execs_before=0,
            sb_execs_after=0,
            final_unfold_ok=True,
            health_rc=0,
            health_text="verdict=PASS",
            doctor_report={"overall_verdict": "PASS", "redlines": {"total_redline_hits": 0}},
        )

    def test_compositor_stall_hard_gate_and_backward_compat(self) -> None:
        mod = _load_mod()
        # 1) Legacy doctor report (no new keys): green stays green, telemetry degrades to None.
        v_legacy = mod.evaluate_o2_soak_verdict(**self._green_verdict_kwargs())
        self.assertTrue(v_legacy["ok"], v_legacy)
        self.assertEqual(v_legacy["reasons"], [])
        self.assertFalse(v_legacy["details"]["compositor_stall_detected"])
        self.assertIsNone(v_legacy["details"]["compositor_stall"])
        self.assertIsNone(v_legacy["details"]["gpu_window_slots"])

        # 2) Healthy telemetry passes through, still PASS.
        gw = {"maps_status": "OK", "maps_window_mib": 384}
        kw_ok = self._green_verdict_kwargs()
        kw_ok["doctor_report"] = {
            "overall_verdict": "PASS",
            "redlines": {"total_redline_hits": 0},
            "compositor_stall": {"detected": False, "max_streak_frames": 0},
            "gpu_window_slots": gw,
        }
        v_ok = mod.evaluate_o2_soak_verdict(**kw_ok)
        self.assertTrue(v_ok["ok"], v_ok)
        self.assertEqual(v_ok["details"]["gpu_window_slots"], gw)
        self.assertFalse(v_ok["details"]["compositor_stall_detected"])

        # 3) detected=True -> hard block even when doctor verdict/redlines are stubbed PASS.
        kw_bad = self._green_verdict_kwargs()
        kw_bad["doctor_report"] = {
            "overall_verdict": "PASS",
            "redlines": {"total_redline_hits": 0},
            "compositor_stall": {"detected": True, "max_streak_frames": 6848},
            "gpu_window_slots": gw,
        }
        v_bad = mod.evaluate_o2_soak_verdict(**kw_bad)
        self.assertFalse(v_bad["ok"])
        self.assertFalse(v_bad["checks"]["zero_regression_and_klog_doctor_ok"])
        self.assertIn("compositor_stall_detected:6848", v_bad["reasons"])
        self.assertTrue(v_bad["details"]["compositor_stall_detected"])
        self.assertEqual(v_bad["details"]["gpu_window_slots"], gw)

        # 4) Malformed values never trigger the gate.
        for junk in (None, "yes", 1, [], {"detected": "true"}, {"detected": 1}):
            kw = self._green_verdict_kwargs()
            kw["doctor_report"] = {
                "overall_verdict": "PASS",
                "redlines": {"total_redline_hits": 0},
                "compositor_stall": junk,
            }
            v = mod.evaluate_o2_soak_verdict(**kw)
            self.assertTrue(v["ok"], (junk, v))
            self.assertEqual(v["reasons"], [])

    def test_session_passes_strict_compositor_stall_to_doctor_and_blocks_real_stall(self) -> None:
        mod = _load_mod()
        # Source-level: the in-process doctor call must opt into the strict gate.
        src = MOD_PATH.read_text(encoding="utf-8")
        i = src.index("doctor_mod.analyze_klog(")
        self.assertIn("strict_compositor_stall=True", src[i:i + 400])
        # Real doctor on a Phase 98G stalled klog (mode 2 saved == frames, >= 1000 frames).
        doctor_mod = mod._load_sibling_module("zizhan-klog-doctor.py")
        zc = "".join(
            f"PONG ZC backboardd: frames {f} in-place 0, fence wait avg 1 max 2 us "
            f"(timeouts 0, mode 2 saved {f})\n"
            for f in (0, 600, 1200, 1800)
        )
        klog = _healthy_klog() + zc
        doc = doctor_mod.analyze_klog(klog.encode("latin-1"), label="t", strict_compositor_stall=True)
        self.assertTrue(doc["compositor_stall"]["detected"])
        kw = self._green_verdict_kwargs()
        kw["klog_stats"] = mod.analyze_o2_soak_klog(klog)
        kw["doctor_report"] = doc
        v = mod.evaluate_o2_soak_verdict(**kw)
        self.assertFalse(v["ok"])
        self.assertIn("compositor_stall_detected:1800", v["reasons"])

    def test_dry_run_if_default_image_present(self) -> None:
        mod = _load_mod()
        src = Path(os.environ.get("ZIZHAN_SRC", str(ROOT.parent)))
        img = src / "out/phase69-v58-o2-silent/pong-xnu-initial.img"
        if img.is_file():
            self.assertEqual(mod.main(["--dry-run", "--image", str(img)]), 0)


if __name__ == "__main__":
    unittest.main()
