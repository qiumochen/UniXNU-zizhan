#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline zero-dependency unit tests for tools/zizhan/mac/run-wave-obs15-16.py."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import unittest
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = REPO_ROOT / "tools/zizhan/mac/run-wave-obs15-16.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("run_wave_obs15_16_test_mod", str(MOD_PATH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_rgb_png(path: Path, w: int, h: int, rgb: bytearray) -> None:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw_rows = bytearray()
    stride = w * 3
    for y in range(h):
        raw_rows.append(0)
        raw_rows.extend(rgb[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw_rows))) + _chunk(b"IEND", b"")
    path.write_bytes(png)


def _fill_rect(rgb: bytearray, w: int, x0: int, y0: int, x1: int, y1: int, color: tuple[int, int, int]) -> None:
    r, g, b = color
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1):
            off = row + x * 3
            rgb[off] = r
            rgb[off + 1] = g
            rgb[off + 2] = b


class RunWaveObs1516Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mod()

    def test_verify_silent_image_gates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            img = d / "pong-xnu-initial.img"
            img.write_bytes(b"img")
            (d / "unixnu.toml").write_text(
                'args = "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1"\n',
                encoding="utf-8",
            )
            ok, why = self.mod.verify_silent_image(img)
            self.assertTrue(ok, why)

            (d / "unixnu.toml").write_text(
                'args = "pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_audio_attended=1"\n',
                encoding="utf-8",
            )
            ok, _ = self.mod.verify_silent_image(img)
            self.assertFalse(ok)

            (d / "unixnu.toml").write_text(
                'args = "pong_autoreset=0 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1"\n',
                encoding="utf-8",
            )
            ok, _ = self.mod.verify_silent_image(img)
            self.assertFalse(ok)

    def test_cc_page1_pixel_metrics_blank_vs_populated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 200, 180
            blank_buf = bytearray([18, 18, 22] * (w * h))
            blank = d / "blank.png"
            _write_rgb_png(blank, w, h, blank_buf)
            r_blank = self.mod.analyze_cc_page1_pixels(blank)
            self.assertFalse(r_blank["page1_visible"])

            pop_buf = bytearray(blank_buf)
            # Inside ROI [0..100, 0..90] (9000 px): 40x20 = 800 white px (8.89% > 3.5%), 25x20 = 500 blue px (> 400)
            _fill_rect(pop_buf, w, 10, 10, 50, 30, (245, 245, 245))
            _fill_rect(pop_buf, w, 55, 10, 80, 30, (10, 110, 250))
            pop = d / "pop.png"
            _write_rgb_png(pop, w, h, pop_buf)
            r_pop = self.mod.analyze_cc_page1_pixels(pop)
            self.assertTrue(r_pop["page1_visible"], r_pop)
            self.assertGreater(r_pop["white_pct"], 3.5)
            self.assertGreater(r_pop["blue_pixels"], 400)

            diff = self.mod.compute_image_diff(blank, pop)
            self.assertGreater(diff["mean_abs_diff"], 2.0)

    def test_parse_klog_and_verdict_pass_and_fail(self) -> None:
        klog = "\n".join(
            [
                "ZIZHAN_SLPI: accel #1 x=-1061 y=9358 z=3439 rot(1)=(-9358,-1061,3439) mm/s2 accuracy=3",
                "Zizhan sensors HID: accelerometer opened, orientation opened, ambient light opened, gyro opened, compass opened (legacy, gyro_invert=0, low_tilt=1)",
                "Zizhan cc18: installed CCUIMainViewController first-pull hooks=4/4",
                "Zizhan cc18: cold-boot prewarm complete (vc=CCUIMainViewController pvc=CCUIPagingViewController state=0 attempt=1 calls=1,1,1,1)",
                "Zizhan scene18: boot orient heal unlocked stale lock_ori=1 (fold_flag=0 cleaned=0)",
                "Zizhan scene18: orient-status locked=0 lock_ori=0 active_ori=4 cc_state=2 fold_flag=0 home_ori=4 sb_ori=4 cc_ori=4",
            ]
        )
        st = self.mod.parse_last_orient_status(klog)
        self.assertEqual(
            st,
            {
                "locked": 0,
                "lock_ori": 0,
                "active_ori": 4,
                "cc_state": 2,
                "healed": 0,
                "fold_flag": 0,
                "home_ori": 4,
                "sb_ori": 4,
                "cc_ori": 4,
            },
        )
        ks = self.mod.analyze_obs15_16_klog(klog)
        self.assertEqual(ks["unbalanced_calls_count"], 0)
        self.assertEqual(ks["cc_hooks_installed"], 4)
        self.assertTrue(ks["cc_prewarm_complete"])
        self.assertEqual(ks["hid_gyro_invert"], 0)
        self.assertEqual(ks["hid_low_tilt"], 1)
        self.assertTrue(ks["slpi_live_accel"]["ok"])

        rot_ok = [{"expected_ori": o, "actual_ori": o, "home_ori": o, "sb_ori": o} for o in (4, 1, 3, 2, 4)]
        cc_4way_ok = [
            {
                "ori": o,
                "pixels": {"page1_visible": True, "white_pct": 5.2, "blue_pixels": 1200},
                "pull_status": {"active_ori": o, "cc_state": 2, "home_ori": o, "sb_ori": o, "cc_ori": o},
                "dismiss_status": {"active_ori": o, "cc_state": 0},
            }
            for o in (4, 1, 3, 2)
        ]
        v_pass = self.mod.evaluate_obs15_16_verdict(
            boot_status={"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 0, "fold_flag": 0, "home_ori": 4, "sb_ori": 4},
            upright_status={"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 0, "fold_flag": 0},
            cc_p1_pixels={"page1_visible": True, "white_pct": 5.6, "blue_pixels": 2100},
            cc_p1_status={"locked": 0, "active_ori": 4, "cc_state": 2, "home_ori": 4, "sb_ori": 4, "cc_ori": 4},
            cc_after_dismiss_status={"locked": 0, "active_ori": 4, "cc_state": 0},
            orient_lock_on_status={"locked": 1, "active_ori": 4, "cc_state": 2},
            orient_lock_off_status={"locked": 0, "active_ori": 4, "cc_state": 2},
            cc_p2_diff={"mean_abs_diff": 12.5, "b_nonblack_pct": 35.0},
            rotation_steps=rot_ok,
            cc_4way_checks=cc_4way_ok,
            fold_closed_status={"locked": 1, "lock_ori": 1, "fold_flag": 1},
            fold_open_status={"locked": 0, "lock_ori": 0, "fold_flag": 0},
            klog_stats=ks,
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_report={"overall_verdict": "PASS", "redlines": {"panic": {"failed": False}}},
            crash_blocking_count=0,
        )
        self.assertEqual(v_pass["verdict"], "PASS", v_pass)

        ks_bad = dict(ks, unbalanced_calls_count=3)
        v_fail = self.mod.evaluate_obs15_16_verdict(
            boot_status={"locked": 1, "lock_ori": 1, "active_ori": 1, "cc_state": 0, "fold_flag": 0},
            upright_status={"locked": 1, "lock_ori": 1, "active_ori": 1, "cc_state": 0, "fold_flag": 0},
            cc_p1_pixels={"page1_visible": False, "white_pct": 0.2, "blue_pixels": 0},
            cc_p1_status={"locked": 1, "active_ori": 1, "cc_state": -1},
            cc_after_dismiss_status={"locked": 1, "active_ori": 1, "cc_state": -1},
            orient_lock_on_status={"locked": 0, "active_ori": 1, "cc_state": 2},
            orient_lock_off_status={"locked": 1, "active_ori": 1, "cc_state": 2},
            cc_p2_diff={"mean_abs_diff": 0.1, "b_nonblack_pct": 1.0},
            rotation_steps=[{"expected_ori": 4, "actual_ori": 1}],
            cc_4way_checks=[],
            fold_closed_status={"locked": 0, "fold_flag": 0},
            fold_open_status={"locked": 1, "fold_flag": 1},
            klog_stats=ks_bad,
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_report={"overall_verdict": "PASS", "redlines": {}},
            crash_blocking_count=0,
        )
        self.assertEqual(v_fail["verdict"], "FAIL")
        self.assertGreaterEqual(len(v_fail["reasons"]), 12)

    def _green_verdict_kwargs(self) -> dict:
        klog = "\n".join(
            [
                "ZIZHAN_SLPI: accel #1 x=-1061 y=9358 z=3439 rot(1)=(-9358,-1061,3439) mm/s2 accuracy=3",
                "Zizhan sensors HID: accelerometer opened, orientation opened, ambient light opened, gyro opened, compass opened (legacy, gyro_invert=0, low_tilt=1)",
                "Zizhan cc18: installed CCUIMainViewController first-pull hooks=4/4",
                "Zizhan cc18: cold-boot prewarm complete (vc=CCUIMainViewController pvc=CCUIPagingViewController state=0 attempt=1 calls=1,1,1,1)",
                "Zizhan scene18: orient-status locked=0 lock_ori=0 active_ori=4 cc_state=2 fold_flag=0 home_ori=4 sb_ori=4 cc_ori=4",
            ]
        )
        return dict(
            boot_status={"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 0, "fold_flag": 0, "home_ori": 4, "sb_ori": 4},
            upright_status={"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 0, "fold_flag": 0},
            cc_p1_pixels={"page1_visible": True, "white_pct": 5.6, "blue_pixels": 2100},
            cc_p1_status={"locked": 0, "active_ori": 4, "cc_state": 2, "home_ori": 4, "sb_ori": 4, "cc_ori": 4},
            cc_after_dismiss_status={"locked": 0, "active_ori": 4, "cc_state": 0},
            orient_lock_on_status={"locked": 1, "active_ori": 4, "cc_state": 2},
            orient_lock_off_status={"locked": 0, "active_ori": 4, "cc_state": 2},
            cc_p2_diff={"mean_abs_diff": 12.5, "b_nonblack_pct": 35.0},
            rotation_steps=[{"expected_ori": o, "actual_ori": o, "home_ori": o, "sb_ori": o} for o in (4, 1, 3, 2, 4)],
            cc_4way_checks=[
                {
                    "ori": o,
                    "pixels": {"page1_visible": True, "white_pct": 5.0, "blue_pixels": 1000},
                    "pull_status": {"active_ori": o, "cc_state": 2, "home_ori": o, "sb_ori": o, "cc_ori": o},
                    "dismiss_status": {"active_ori": o, "cc_state": 0},
                }
                for o in (4, 1, 3, 2)
            ],
            fold_closed_status={"locked": 1, "lock_ori": 1, "fold_flag": 1},
            fold_open_status={"locked": 0, "lock_ori": 0, "fold_flag": 0},
            klog_stats=self.mod.analyze_obs15_16_klog(klog),
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_report={"overall_verdict": "PASS", "redlines": {"panic": {"failed": False}}},
            crash_blocking_count=0,
        )

    def test_phase101a_gate7_anti_false_green_negatives_and_4way_rois(self) -> None:
        # 1) Raw 2160x1916 20-pt (40 px) status-bar hotzone pull coordinates across all 4 orientations
        #    (18.88 pt legacy EDGE_TOP < 20 pt < 24 pt iPadOS status bar; 80-90 pt from visual right edge)
        self.assertEqual(self.mod.WORI4_CC_PULL_SWIPE, (40, 180, 640, 180))
        self.assertEqual(self.mod.CC_4WAY_PULL_SPEC[4]["pull"], (40, 180, 640, 180))
        self.assertEqual(self.mod.CC_4WAY_PULL_SPEC[1]["pull"], (2000, 40, 2000, 640))
        self.assertEqual(self.mod.CC_4WAY_PULL_SPEC[3]["pull"], (2119, 1736, 1519, 1736))
        self.assertEqual(self.mod.CC_4WAY_PULL_SPEC[2]["pull"], (160, 1875, 160, 1275))

        # 2) Rotated ROI quadrant check for all 4 orientations
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            w, h = 200, 180
            quad_boxes = {
                4: (10, 10, 50, 30, 55, 10, 80, 30),       # tl
                1: (110, 10, 150, 30, 155, 10, 180, 30),   # tr
                3: (110, 100, 150, 120, 155, 100, 180, 120),  # br
                2: (10, 100, 50, 120, 55, 100, 80, 120),   # bl
            }
            for ori, (wx0, wy0, wx1, wy1, bx0, by0, bx1, by1) in quad_boxes.items():
                buf = bytearray([18, 18, 22] * (w * h))
                _fill_rect(buf, w, wx0, wy0, wx1, wy1, (245, 245, 245))
                _fill_rect(buf, w, bx0, by0, bx1, by1, (10, 110, 250))
                p = d / f"cc-ori{ori}.png"
                _write_rgb_png(p, w, h, buf)
                self.assertTrue(self.mod.analyze_cc_page1_pixels(p, ori=ori)["page1_visible"])
                # Opposite quadrant must NOT falsely pass
                other_ori = {4: 3, 1: 2, 3: 4, 2: 1}[ori]
                self.assertFalse(self.mod.analyze_cc_page1_pixels(p, ori=other_ori)["page1_visible"])

        # 3) Negative tests matching Gate #6 false-green failure modes — EVERY ONE MUST FAIL!
        # 3a) Cold boot active_ori=1 (sideways) must FAIL even if upright_status=4
        kw = self._green_verdict_kwargs()
        kw["boot_status"] = {"locked": 0, "lock_ori": 0, "active_ori": 1, "cc_state": 0, "fold_flag": 0}
        v = self.mod.evaluate_obs15_16_verdict(**kw)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertTrue(any("boot_native_wori_not_4" in r for r in v["reasons"]), v["reasons"])

        # 3b) cc_state=-1 must FAIL (no more -1 bypass)
        kw = self._green_verdict_kwargs()
        kw["cc_p1_status"]["cc_state"] = -1
        v = self.mod.evaluate_obs15_16_verdict(**kw)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertTrue(any("cc_state_not_presented:-1" in r for r in v["reasons"]), v["reasons"])

        # 3c) hooks=3/4 must FAIL
        kw = self._green_verdict_kwargs()
        kw["klog_stats"]["cc_hooks_installed"] = 3
        v = self.mod.evaluate_obs15_16_verdict(**kw)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertTrue(any("cc_hooks_incomplete=3" in r for r in v["reasons"]), v["reasons"])

        # 3d) cc_prewarm_complete=False must FAIL
        kw = self._green_verdict_kwargs()
        kw["klog_stats"]["cc_prewarm_complete"] = False
        v = self.mod.evaluate_obs15_16_verdict(**kw)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertIn("cc_prewarm_not_complete", v["reasons"])

        # 3e) Window tree split-brain (home_ori=4 vs active_ori=4, sb_ori=1) must FAIL
        kw = self._green_verdict_kwargs()
        kw["boot_status"]["sb_ori"] = 1
        v = self.mod.evaluate_obs15_16_verdict(**kw)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertTrue(any("boot_window_tree_mismatch" in r for r in v["reasons"]), v["reasons"])

        # 3f) Missing or broken 4-way CC orientation (e.g. wori=1 blank) must FAIL
        kw = self._green_verdict_kwargs()
        kw["cc_4way_checks"][1]["pixels"]["page1_visible"] = False
        v = self.mod.evaluate_obs15_16_verdict(**kw)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertTrue(any("cc_4way_wori1_page1_blank" in r for r in v["reasons"]), v["reasons"])

        # 3g) SLPI override-only (zero live samples) or bad norm must FAIL
        override_only_klog = "\n".join(
            [
                "ZIZHAN_SLPI: accel override ON raw=(0,4145,8888) mm/s2",
                "ZIZHAN_SLPI: accel #1 x=0 y=4145 z=8888 rot(1)=(-4145,0,8888) mm/s2 accuracy=3",
                "ZIZHAN_SLPI: accel override OFF (live sensor)",
            ]
        )
        self.assertFalse(self.mod.parse_slpi_live_accel_health(override_only_klog)["ok"])
        bad_norm_klog = "ZIZHAN_SLPI: accel #1 x=0 y=0 z=2000 rot(1)=(0,0,2000) mm/s2 accuracy=3\n"
        self.assertFalse(self.mod.parse_slpi_live_accel_health(bad_norm_klog)["ok"])
        kw = self._green_verdict_kwargs()
        kw["klog_stats"]["slpi_live_accel"] = self.mod.parse_slpi_live_accel_health(override_only_klog)
        v = self.mod.evaluate_obs15_16_verdict(**kw)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertTrue(any("slpi_live_accel_unhealthy" in r for r in v["reasons"]), v["reasons"])

    def test_compositor_stall_hard_gate_and_backward_compat(self) -> None:
        # 1) Legacy doctor report without the new keys: still PASS, telemetry degrades to None/False.
        v_legacy = self.mod.evaluate_obs15_16_verdict(**self._green_verdict_kwargs())
        self.assertEqual(v_legacy["verdict"], "PASS", v_legacy)
        self.assertFalse(v_legacy["compositor_stall_detected"])
        self.assertIsNone(v_legacy["compositor_stall"])
        self.assertIsNone(v_legacy["gpu_window_slots"])
        self.assertFalse(any("compositor_stall" in r for r in v_legacy["reasons"]))

        # 2) Healthy telemetry passes through and does not block.
        gw = {"maps_status": "OK", "maps_window_mib": 384}
        kw_ok = self._green_verdict_kwargs()
        kw_ok["doctor_report"] = {
            "overall_verdict": "PASS",
            "redlines": {},
            "compositor_stall": {"detected": False, "max_streak_frames": 0, "threshold_frames": 1000},
            "gpu_window_slots": gw,
        }
        v_ok = self.mod.evaluate_obs15_16_verdict(**kw_ok)
        self.assertEqual(v_ok["verdict"], "PASS", v_ok)
        self.assertEqual(v_ok["gpu_window_slots"], gw)
        self.assertFalse(v_ok["compositor_stall_detected"])

        # 3) detected=True blocks PASS even if the doctor verdict itself is stubbed PASS.
        kw_bad = self._green_verdict_kwargs()
        kw_bad["doctor_report"] = {
            "overall_verdict": "PASS",
            "redlines": {},
            "compositor_stall": {"detected": True, "max_streak_frames": 6848},
            "gpu_window_slots": gw,
        }
        v_bad = self.mod.evaluate_obs15_16_verdict(**kw_bad)
        self.assertEqual(v_bad["verdict"], "FAIL")
        self.assertIn("compositor_stall_detected:6848", v_bad["reasons"])
        self.assertTrue(v_bad["compositor_stall_detected"])
        self.assertEqual(v_bad["gpu_window_slots"], gw)

        # 4) Malformed values never trigger the gate.
        for junk in (None, "yes", 1, [], {"detected": "true"}, {"detected": 1}):
            kw = self._green_verdict_kwargs()
            kw["doctor_report"] = {"overall_verdict": "PASS", "redlines": {}, "compositor_stall": junk}
            v = self.mod.evaluate_obs15_16_verdict(**kw)
            self.assertEqual(v["verdict"], "PASS", (junk, v))
            self.assertFalse(v["compositor_stall_detected"])

    def test_doctor_called_strict_and_real_stalled_klog_blocks_pass(self) -> None:
        # Source-level: the in-process doctor call opts into --strict-compositor-stall semantics.
        src = MOD_PATH.read_text(encoding="utf-8")
        i = src.index("doctor_mod.analyze_klog(")
        self.assertIn("strict_compositor_stall=True", src[i:i + 300])
        j = src.index('summary["klog_doctor"] = {')
        self.assertIn('"compositor_stall": doctor_rep.get("compositor_stall")', src[j:j + 600])
        self.assertIn('"gpu_window_slots": doctor_rep.get("gpu_window_slots")', src[j:j + 600])
        # Real doctor on a Phase 98G stalled klog (mode 2 saved == frames, >= 1000 frames).
        doctor_mod = self.mod._load_sibling_module("zizhan-klog-doctor.py")
        zc = "".join(
            f"PONG ZC backboardd: frames {f} in-place 0, fence wait avg 1 max 2 us "
            f"(timeouts 0, mode 2 saved {f})\n"
            for f in (0, 600, 1200, 1800)
        )
        doc = doctor_mod.analyze_klog(zc.encode("latin-1"), label="t", strict_compositor_stall=True)
        self.assertTrue(doc["compositor_stall"]["detected"])
        kw = self._green_verdict_kwargs()
        kw["doctor_report"] = doc
        v = self.mod.evaluate_obs15_16_verdict(**kw)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertIn("compositor_stall_detected:1800", v["reasons"])

    def test_phase98f_expected_sha256_prefix_and_post_android_reboot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "pong-xnu-initial.img"
            img.write_bytes(b"obs15-16-silent-image")
            sha = hashlib.sha256(b"obs15-16-silent-image").hexdigest()

            ok_empty, _, got_empty = self.mod.verify_image_sha256_prefix(img, "")
            self.assertTrue(ok_empty)
            self.assertEqual(got_empty, sha)

            ok_match, _, got_match = self.mod.verify_image_sha256_prefix(img, sha[:8].upper())
            self.assertTrue(ok_match)
            self.assertEqual(got_match, sha)

            ok_bad, why_bad, _ = self.mod.verify_image_sha256_prefix(img, "deadbeef")
            self.assertFalse(ok_bad)
            self.assertIn("sha256 prefix mismatch", why_bad)

        seen_cmds: list[list[str]] = []

        def _fake_runner(cmd, *, env=None, timeout=30.0):
            seen_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="reboot dispatched\n", stderr="")

        rb_ok = self.mod.run_post_android_reboot(
            ret={"return_android_ok": True},
            skip_post_reboot=False,
            env={},
            run_cmd_fn=_fake_runner,
        )
        self.assertIsNotNone(rb_ok)
        self.assertEqual(rb_ok["rc"], 0)
        self.assertEqual(len(seen_cmds), 1)
        self.assertTrue(seen_cmds[0][-2].endswith("lan-rescue.py"))
        self.assertEqual(seen_cmds[0][-1], "reboot")

        rb_skip = self.mod.run_post_android_reboot(
            ret={"return_android_ok": True},
            skip_post_reboot=True,
            env={},
            run_cmd_fn=_fake_runner,
        )
        self.assertIsNone(rb_skip)
        self.assertEqual(len(seen_cmds), 1)

        rb_fail_ret = self.mod.run_post_android_reboot(
            ret={"return_android_ok": False},
            skip_post_reboot=False,
            env={},
            run_cmd_fn=_fake_runner,
        )
        self.assertIsNone(rb_fail_ret)
        self.assertEqual(len(seen_cmds), 1)

    def test_phase101d_incremental_klog_collector_cursor_retry_and_stitching(self) -> None:
        # Source guard: no legacy repeated full `log --since 0` re-transfers remain in run-wave-obs15-16.py
        src = MOD_PATH.read_text(encoding="utf-8")
        self.assertNotIn('"log", "--since", "0"', src)

        stream = bytearray(
            b"Zizhan cc18: installed CCUIMainViewController first-pull hooks=4/4\n"
            b"Zizhan scene18: orient-status locked=0 lock_ori=0 active_ori=4 cc_state=0 fold_flag=0 home_ori=4 sb_ori=4 cc_ori=4\n"
        )
        calls: list[int] = []
        transient_failures = {"left": 2}

        def _fake_fetch(since: int, max_b: int) -> tuple[bytes, int, int, int]:
            calls.append(since)
            if transient_failures["left"] > 0 and since > 0:
                transient_failures["left"] -= 1
                raise TimeoutError("simulated transient wifi stall")
            tot = len(stream)
            if since >= tot:
                return b"", tot, tot, 0
            end = min(tot, since + max_b)
            return bytes(stream[since:end]), end, tot, 0

        col = self.mod.IncrementalKlogCollector(
            _fake_fetch,
            max_chunk_bytes=64,
            max_retries=3,
            retry_sleep_s=0.0,
        )
        added1 = col.pull()
        self.assertEqual(added1, len(stream))
        self.assertEqual(col.next_seq, len(stream))
        self.assertEqual(self.mod.parse_last_orient_status(col.full_text())["cc_state"], 0)

        # Append new orient-status line; next pull must start strictly at previous next_seq & recover from 2 timeouts
        delta = b"Zizhan scene18: orient-status locked=0 lock_ori=0 active_ori=4 cc_state=2 fold_flag=0 home_ori=4 sb_ori=4 cc_ori=4\n"
        prev_seq = col.next_seq
        stream.extend(delta)
        added2 = col.pull()
        self.assertEqual(added2, len(delta))
        self.assertEqual(col.full_bytes(), bytes(stream))
        self.assertEqual(col.stats()["retries_total"], 2)
        self.assertEqual(self.mod.parse_last_orient_status(col.full_text())["cc_state"], 2)
        # Never re-requested since=0 after the initial cursor advance
        self.assertEqual(calls.count(0), 1)
        self.assertIn(prev_seq, calls)

        # Exhausting max_retries must propagate the error instead of silently losing bytes
        def _always_fail(since: int, max_b: int) -> tuple[bytes, int, int, int]:
            raise TimeoutError("persistent timeout")

        col_fail = self.mod.IncrementalKlogCollector(_always_fail, max_retries=2, retry_sleep_s=0.0)
        with self.assertRaises(TimeoutError):
            col_fail.pull()
        self.assertEqual(col_fail.stats()["retries_total"], 2)

    def test_phase101e_cc_4way_steady_recapture_guard(self) -> None:
        # 1) cc_state==2 & first frame mid-scan (not visible) -> sleeps 0.4s and recaptures once
        frames = [
            {"page1_visible": False, "white_pct": 2.83, "blue_pixels": 2424},
            {"page1_visible": True, "white_pct": 6.12, "blue_pixels": 2420},
        ]
        sleeps: list[float] = []
        idx = {"n": 0}

        def _cap() -> Path:
            idx["n"] += 1
            return Path(f"/tmp/frame-{idx['n']}.png")

        def _ana(_p: Path) -> dict:
            return frames[idx["n"] - 1]

        _, px, recap = self.mod.capture_cc_4way_steady(
            capture_fn=_cap,
            analyze_fn=_ana,
            cc_state=2,
            sleep_fn=sleeps.append,
            settle_s=0.4,
        )
        self.assertTrue(recap)
        self.assertTrue(px["page1_visible"])
        self.assertEqual(idx["n"], 2)
        self.assertEqual(sleeps, [0.4])

        # 2) cc_state==0 (CC did not open) -> MUST NOT recapture or sleep
        idx["n"] = 0
        sleeps.clear()
        _, px0, recap0 = self.mod.capture_cc_4way_steady(
            capture_fn=_cap,
            analyze_fn=lambda _p: {"page1_visible": False, "white_pct": 0.1, "blue_pixels": 0},
            cc_state=0,
            sleep_fn=sleeps.append,
            settle_s=0.4,
        )
        self.assertFalse(recap0)
        self.assertFalse(px0["page1_visible"])
        self.assertEqual(idx["n"], 1)
        self.assertEqual(sleeps, [])

        # 3) Already visible on first shot -> MUST NOT recapture or sleep
        idx["n"] = 0
        sleeps.clear()
        _, px1, recap1 = self.mod.capture_cc_4way_steady(
            capture_fn=_cap,
            analyze_fn=lambda _p: {"page1_visible": True, "white_pct": 6.4, "blue_pixels": 2410},
            cc_state=2,
            sleep_fn=sleeps.append,
            settle_s=0.4,
        )
        self.assertFalse(recap1)
        self.assertTrue(px1["page1_visible"])
        self.assertEqual(idx["n"], 1)
        self.assertEqual(sleeps, [])

    def test_phase101h_poll_cc_state_settled_and_strict_verdict(self) -> None:
        # 1) 1 -> 1 -> 2 converges cleanly with 2 extra polls (1.2s)
        seq_112 = [
            {"active_ori": 1, "cc_state": 1},
            {"active_ori": 1, "cc_state": 1},
            {"active_ori": 1, "cc_state": 2},
        ]
        it = iter(seq_112)
        sleeps: list[float] = []
        st, polls = self.mod.poll_cc_state_settled(
            lambda: next(it), max_attempts=6, poll_wait_s=0.6, sleep_fn=sleeps.append
        )
        self.assertEqual(st, {"active_ori": 1, "cc_state": 2})
        self.assertEqual(polls, 2)
        self.assertEqual(sleeps, [0.6, 0.6])

        # 2) Persistent cc_state==1 exhausts 6 attempts (5 sleeps) and verdict MUST STILL FAIL
        sleeps.clear()
        calls = {"n": 0}

        def _always_1() -> dict:
            calls["n"] += 1
            return {"active_ori": 1, "cc_state": 1}

        st1, polls1 = self.mod.poll_cc_state_settled(
            _always_1, max_attempts=6, poll_wait_s=0.6, sleep_fn=sleeps.append
        )
        self.assertEqual(st1, {"active_ori": 1, "cc_state": 1})
        self.assertEqual(calls["n"], 6)
        self.assertEqual(polls1, 5)
        self.assertEqual(sleeps, [0.6] * 5)

        # Verify evaluate_obs15_16_verdict STILL strictly rejects cc_state==1
        base_verdict_kw = dict(
            boot_status={"locked": 0, "active_ori": 4, "home_ori": 4, "sb_ori": 4},
            upright_status={"locked": 0, "active_ori": 4, "home_ori": 4, "sb_ori": 4},
            cc_p1_pixels={"page1_visible": True},
            cc_p1_status={"locked": 0, "active_ori": 4, "cc_state": 2},
            orient_lock_on_status={"locked": 1},
            orient_lock_off_status={"locked": 0},
            cc_p2_diff={"ok": True, "mean_abs_diff": 6.5, "dst_nonblack_ratio": 0.9},
            cc_after_dismiss_status={"cc_state": 0},
            rotation_steps=[
                {"expected_ori": o, "actual_ori": o, "home_ori": o, "sb_ori": o}
                for o in (4, 1, 3, 2, 4)
            ],
            cc_4way_checks=[
                {
                    "ori": o,
                    "pixels": {"page1_visible": True},
                    "pull_status": {"active_ori": o, "cc_state": 1 if o == 1 else 2},
                    "dismiss_status": {"cc_state": 0},
                }
                for o in (4, 1, 3, 2)
            ],
            fold_closed_status={"locked": 1, "lock_ori": 1, "fold_flag": 1},
            fold_open_status={"locked": 0, "lock_ori": 0, "fold_flag": 0},
            klog_stats={
                "unbalanced_calls_count": 0,
                "nil_layer_state_count": 0,
                "cc_hooks_installed": 4,
                "cc_prewarm_complete": True,
                "hid_gyro_invert": 0,
                "hid_low_tilt": 1,
                "slpi_live_accel": {"ok": True, "valid_samples": 10},
            },
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_report={"overall_verdict": "PASS", "redlines": {}},
            crash_blocking_count=0,
        )
        v_fail1 = self.mod.evaluate_obs15_16_verdict(**base_verdict_kw)
        self.assertEqual(v_fail1["verdict"], "FAIL")
        self.assertTrue(
            any("cc_4way_wori1_pull_state_failed:active=1,cc=1" in r for r in v_fail1["reasons"]),
            v_fail1["reasons"],
        )

        # 3) cc_state==0 stops immediately on attempt 1 with 0 sleeps (and verdict rejects)
        sleeps.clear()
        calls["n"] = 0

        def _state_0() -> dict:
            calls["n"] += 1
            return {"active_ori": 3, "cc_state": 0}

        st0, polls0 = self.mod.poll_cc_state_settled(
            _state_0, max_attempts=6, poll_wait_s=0.6, sleep_fn=sleeps.append
        )
        self.assertEqual(st0, {"active_ori": 3, "cc_state": 0})
        self.assertEqual(calls["n"], 1)
        self.assertEqual(polls0, 0)
        self.assertEqual(sleeps, [])

        # 4) cc_state==2 stops immediately with 0 extra polls and 0 sleeps
        sleeps.clear()
        calls["n"] = 0

        def _state_2() -> dict:
            calls["n"] += 1
            return {"active_ori": 4, "cc_state": 2}

        st2, polls2 = self.mod.poll_cc_state_settled(
            _state_2, max_attempts=6, poll_wait_s=0.6, sleep_fn=sleeps.append
        )
        self.assertEqual(st2, {"active_ori": 4, "cc_state": 2})
        self.assertEqual(calls["n"], 1)
        self.assertEqual(polls2, 0)
        self.assertEqual(sleeps, [])


    # ---- Host Task #43: cross-layer geometry + incremental collector boundaries ---------------------------

    @staticmethod
    def _hid_edge_constants() -> dict[str, float]:
        """Read the geometry out of the C header so a header change breaks this test, not the device."""
        hdr = (REPO_ROOT / "userland/zizhan-hid-gyro-mag.h").read_text(encoding="utf-8")

        def _num(name: str) -> float:
            m = re.search(rf"#define\s+{name}\s+([0-9.]+)\b", hdr)
            assert m is not None, name
            return float(m.group(1))

        legacy_top = re.search(r"const double edge_top = ([0-9.]+) / ([0-9.]+);", hdr)
        legacy_side = re.search(r"const double edge_side = ([0-9.]+) / ([0-9.]+);", hdr)
        legacy_bottom = re.search(r"const double edge_bottom = ([0-9.]+) / ([0-9.]+);", hdr)
        assert legacy_top and legacy_side and legacy_bottom
        return {
            "edge_pt": _num("ZIZHAN_INNER_EDGE_PT"),
            "w_pt": _num("ZIZHAN_INNER_W_PT"),
            "h_pt": _num("ZIZHAN_INNER_H_PT"),
            "legacy_top": float(legacy_top.group(1)) / float(legacy_top.group(2)),
            "legacy_side": float(legacy_side.group(1)) / float(legacy_side.group(2)),
            "legacy_bottom": float(legacy_bottom.group(1)) / float(legacy_bottom.group(2)),
        }

    def test_phase43_cc_pull_starts_match_hid_edge_header_geometry(self) -> None:
        c = self._hid_edge_constants()
        self.assertEqual((c["edge_pt"], c["w_pt"], c["h_pt"]), (42.0, 1080.0, 958.0))
        raw_w, raw_h = 2160, 1916          # 1 pt == 2 px on the unfolded inner panel
        px_per_pt = raw_w / c["w_pt"]
        self.assertEqual(px_per_pt, 2.0)
        self.assertEqual(raw_h / c["h_pt"], px_per_pt)
        edge_x, edge_y = c["edge_pt"] / c["w_pt"], c["edge_pt"] / c["h_pt"]
        legacy_top_pt = c["legacy_top"] * c["h_pt"]
        self.assertAlmostEqual(legacy_top_pt, 18.88, places=2)       # the old EDGE_TOP the 20 pt starts must clear
        status_bar_pt = 24.0                                           # iPadOS 18 status-bar hotzone (48 px)

        def _is_edge_new(nx: float, ny: float) -> bool:
            return nx < edge_x or nx > 1.0 - edge_x or ny < edge_y or ny > 1.0 - edge_y

        def _is_edge_legacy(nx: float, ny: float) -> bool:
            return (nx < c["legacy_side"] or nx > 1.0 - c["legacy_side"] or
                    ny < c["legacy_top"] or ny > 1.0 - c["legacy_bottom"])

        # Visual-top distance of a raw point, per window orientation (SpringBoard wori -> which raw edge is "up").
        def _dist_to_visual_top_px(ori: int, x: int, y: int) -> int:
            return {4: x, 1: y, 3: (raw_w - 1) - x, 2: (raw_h - 1) - y}[ori]

        self.assertEqual(set(self.mod.CC_4WAY_PULL_SPEC), {4, 1, 3, 2})
        self.assertEqual(tuple(self.mod.REQUIRED_CC_4WAY_ORIS), (4, 1, 3, 2))
        for ori in self.mod.REQUIRED_CC_4WAY_ORIS:
            x0, y0, x1, y1 = self.mod.CC_4WAY_PULL_SPEC[ori]["pull"]
            for v, hi in ((x0, raw_w), (x1, raw_w), (y0, raw_h), (y1, raw_h)):
                self.assertTrue(0 <= v < hi, (ori, v))
            d0_pt = _dist_to_visual_top_px(ori, x0, y0) / px_per_pt
            # strictly above the legacy 18.88 pt EDGE_TOP, inside the 24 pt status bar, far inside the 42 pt hotzone
            self.assertGreater(d0_pt, legacy_top_pt, (ori, d0_pt))
            self.assertLessEqual(d0_pt, status_bar_pt, (ori, d0_pt))
            self.assertLess(d0_pt, c["edge_pt"], (ori, d0_pt))
            self.assertEqual(d0_pt, 20.0, ori)
            # the swipe moves away from the visual top edge (a real pull-down, not along the edge or upward)
            d1_pt = _dist_to_visual_top_px(ori, x1, y1) / px_per_pt
            self.assertGreaterEqual(d1_pt - d0_pt, 150.0, (ori, d0_pt, d1_pt))
            # the digitizer must flag the start as an edge touch with the NEW 42 pt thresholds in every orientation
            nx, ny = x0 / raw_w, y0 / raw_h
            self.assertTrue(_is_edge_new(nx, ny), (ori, nx, ny))
            # the start also lies on the visual right-hand side where the status icons live, 80-90 pt from that edge
            right_dist_px = {4: y0, 1: (raw_w - 1) - x0, 3: (raw_h - 1) - y0, 2: x0}[ori]
            self.assertTrue(70.0 <= right_dist_px / px_per_pt <= 100.0, (ori, right_dist_px / px_per_pt))
        # The y-axis orientations are exactly the ones the legacy thresholds missed (Spotlight/NC regression):
        for ori in (1, 2):
            x0, y0, _, _ = self.mod.CC_4WAY_PULL_SPEC[ori]["pull"]
            nx, ny = x0 / raw_w, y0 / raw_h
            self.assertTrue(_is_edge_new(nx, ny))
        x0, y0, _, _ = self.mod.CC_4WAY_PULL_SPEC[1]["pull"]
        self.assertFalse(_is_edge_legacy(x0 / raw_w, y0 / raw_h))   # wori=1: 40/1916 > 16/812, legacy would NOT flag it
        # Guard the guard: the acceptance window is (legacy EDGE_TOP, status bar]; neighbours outside it must fail.
        for bad_pt in (0.0, 18.0, legacy_top_pt, 24.5, 32.0, 42.0):
            self.assertFalse(legacy_top_pt < bad_pt <= status_bar_pt, bad_pt)
        for good_pt in (19.0, 20.0, 24.0):
            self.assertTrue(legacy_top_pt < good_pt <= status_bar_pt, good_pt)
        # The dismiss taps stay clear of every edge hotzone (never start a second edge gesture).
        for ori, spec in self.mod.CC_4WAY_PULL_SPEC.items():
            dx, dy = spec["dismiss"]
            self.assertFalse(_is_edge_new(dx / raw_w, dy / raw_h), (ori, spec["dismiss"]))

    def test_phase43_incremental_collector_transient_timeout_dropped_and_resume(self) -> None:
        stream = bytearray(b"".join(b"line-%03d\n" % i for i in range(40)))
        self.assertEqual(len(stream), 360)
        state = {"fail_first": 1}
        calls: list[int] = []

        def _fetch(since: int, max_b: int):
            calls.append(since)
            if state["fail_first"] > 0:
                state["fail_first"] -= 1
                raise TimeoutError("first fetch stalls")
            tot = len(stream)
            if since >= tot:
                return b"", tot, tot, 0
            end = min(tot, since + max_b)
            return bytes(stream[since:end]), end, tot, 0

        sleeps: list[float] = []
        col = self.mod.IncrementalKlogCollector(_fetch, max_chunk_bytes=100, max_retries=2, retry_sleep_s=0.25, sleep_fn=sleeps.append)
        # a transient timeout on the very first (since=0) fetch is retried after one sleep and loses nothing
        self.assertEqual(col.pull(), 360)
        self.assertEqual(col.full_bytes(), bytes(stream))
        self.assertEqual((col.stats()["retries_total"], sleeps), (1, [0.25]))
        self.assertEqual(calls[:2], [0, 0])

        # persistent failure mid-pull: bytes already stitched are kept, the cursor sits at the last good chunk,
        # and a later pull resumes there without duplicating or skipping a byte
        stream.extend(b"".join(b"more-%03d\n" % i for i in range(30)))      # +300 bytes (10 each)
        total = len(stream)
        state2 = {"served": 0}

        def _flaky(since: int, max_b: int):
            if state2["served"] >= 2:
                raise TimeoutError("link dropped")
            state2["served"] += 1
            end = min(total, since + max_b)
            return bytes(stream[since:end]), end, total, 0

        col._fetch_chunk = _flaky
        before = col.stats()["total_bytes"]
        with self.assertRaises(TimeoutError):
            col.pull()
        self.assertEqual(col.stats()["total_bytes"], before + 200)
        self.assertEqual(col.next_seq, before + 200)
        self.assertEqual(col.full_bytes(), bytes(stream[: before + 200]))
        retries_before = col.stats()["retries_total"]
        self.assertEqual(retries_before, 1 + 2)                  # max_retries=2 attempts burned on the failure

        def _healthy(since: int, max_b: int):
            end = min(total, since + max_b)
            return (bytes(stream[since:end]) if since < total else b""), min(end, total), total, 0

        col._fetch_chunk = _healthy
        col.pull()
        self.assertEqual(col.full_bytes(), bytes(stream))
        self.assertEqual(col.next_seq, total)

    def test_phase43_incremental_collector_dropped_counter_and_cursor_guards(self) -> None:
        # dropped > 0 accumulates across chunks AND across pulls, even for chunks that carry no bytes
        script = [
            (b"AAAA", 4, 12, 3),     # ring wrapped: 3 bytes lost before this chunk
            (b"", 8, 12, 5),         # empty chunk still reports 5 more dropped
            (b"BBBB", 12, 12, 0),
            (b"", 12, 20, 2),        # next pull: nothing new at the cursor, 2 more dropped, total_seq grows
        ]
        it = iter(script)

        def _fetch(since: int, max_b: int):
            return next(it)

        col = self.mod.IncrementalKlogCollector(_fetch, max_chunk_bytes=4, max_retries=0)
        self.assertEqual(col.pull(), 8)
        self.assertEqual(col.dropped_total, 8)
        self.assertEqual(col.full_bytes(), b"AAAABBBB")
        self.assertEqual((col.next_seq, col.total_seq), (12, 12))
        self.assertEqual(col.pull(), 0)
        self.assertEqual(col.dropped_total, 10)
        self.assertEqual(col.total_seq, 20)                   # never decreases
        self.assertEqual(col.next_seq, 12)                    # a non-advancing reply does not move the cursor
        st = col.stats()
        self.assertEqual((st["dropped_total"], st["pulls"], st["retries_total"]), (10, 2, 0))

        # a server that keeps answering "same cursor" must end the loop, not spin to max_chunks forever
        n = {"calls": 0}

        def _stuck(since: int, max_b: int):
            n["calls"] += 1
            return b"x", since, 100, 0

        col2 = self.mod.IncrementalKlogCollector(_stuck, max_retries=0)
        self.assertEqual(col2.pull(max_chunks=1000), 1)
        self.assertEqual(n["calls"], 1)

        # a cursor that moves backwards (device reboot reset the ring) is never adopted
        seq = {"i": 0}

        def _backwards(since: int, max_b: int):
            seq["i"] += 1
            return (b"one", 3, 3, 0) if seq["i"] == 1 else (b"", 1, 1, 0)

        col3 = self.mod.IncrementalKlogCollector(_backwards, max_retries=0)
        col3.pull()
        col3.pull()
        self.assertEqual(col3.next_seq, 3)

        # max_chunks bounds a single pull even when data keeps arriving
        pos = {"n": 0}

        def _endless(since: int, max_b: int):
            pos["n"] += 1
            return b"y", since + 1, since + 10, 0

        col4 = self.mod.IncrementalKlogCollector(_endless, max_retries=0)
        self.assertEqual(col4.pull(max_chunks=7), 7)
        self.assertEqual(pos["n"], 7)
        # negative max_retries is clamped to 0: exactly one attempt, then the error propagates
        tries = {"n": 0}

        def _boom(since: int, max_b: int):
            tries["n"] += 1
            raise OSError("boom")

        col5 = self.mod.IncrementalKlogCollector(_boom, max_retries=-5, retry_sleep_s=-1.0)
        with self.assertRaises(OSError):
            col5.pull()
        self.assertEqual((tries["n"], col5.stats()["retries_total"]), (1, 0))


    def test_phase46_sips_fallback_has_a_timeout_and_cleans_up(self) -> None:
        import sys
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "shot.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0 not a png")
            seen: dict = {}

            def fake_run(cmd, **kw):
                seen["cmd"] = cmd
                seen["timeout"] = kw.get("timeout")
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 0)

            before = {p.name for p in Path(tempfile.gettempdir()).glob("tmp*.png")}
            real_run = self.mod.subprocess.run
            self.mod.subprocess.run = fake_run
            try:
                with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None}):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        self.mod.load_rgb_image(img)
            finally:
                self.mod.subprocess.run = real_run
            self.assertEqual(seen["cmd"][0], "sips")
            self.assertIsNotNone(seen["timeout"], "sips must run with a timeout")
            self.assertLessEqual(seen["timeout"], 120)
            after = {p.name for p in Path(tempfile.gettempdir()).glob("tmp*.png")}
            self.assertEqual(after - before, set(), "the temporary converted PNG must be removed")

    def test_esp_boot_zero_cooldown_thermal_guard_and_zero_abl_return(self) -> None:
        import json
        import os
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img_dir = root / "v71-tier1-silent"
            img_dir.mkdir(parents=True, exist_ok=True)
            img = img_dir / "pong-xnu-initial.img"
            img.write_bytes(b"fake-tier1-img")
            (img_dir / "unixnu.toml").write_text(
                'args = "cpus=8 pong_autoreset=420 zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1"\n',
                encoding="utf-8",
            )

            with mock.patch.dict(os.environ, {"ZIZHAN_BOOT_VIA": "esp-boot"}, clear=False):
                self.assertEqual(self.mod._resolve_boot_via_default(), "esp-boot")
                ns = self.mod.build_parser(root).parse_args([])
                self.assertEqual(ns.boot_via, "esp-boot")

            dry_cmds: list[list[str]] = []

            def fake_dry(cmd, *, env=None, timeout=120.0):
                dry_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout='{"status":"PASS"}\n', stderr="")

            rc_dry = self.mod.main(
                ["--boot-via", "esp-boot", "--image", str(img), "--out", str(root / "obs-dry"), "--dry-run"],
                run_cmd_fn=fake_dry,
            )
            self.assertEqual(rc_dry, 0)
            self.assertTrue(any("daily-use-regression.py" in str(c) and "--boot-via" in c and "esp-boot" in c for c in dry_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "preflight" in c for c in dry_cmds))

            # Thermal guard still blocks under esp-boot
            hot_cmds: list[list[str]] = []

            def fake_hot(cmd, *, env=None, timeout=120.0):
                hot_cmds.append(list(cmd))
                if any("lan-rescue.py" in str(x) for x in cmd):
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": {"uptime_s": 60, "batt_temp_dc": 385}}), stderr=""
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout="DRY_RUN OK\n", stderr="")

            rc_hot = self.mod.main(
                [
                    "--boot-via", "esp-boot",
                    "--image", str(img),
                    "--out", str(root / "obs-hot"),
                    "--stock-boot", str(root / "missing-stock.img"),
                ],
                run_cmd_fn=fake_hot,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(rc_hot, 1)
            self.assertFalse(any("esp-boot.py" in str(x) for c in hot_cmds for x in c))
            hot_sum = json.loads((root / "obs-hot/summary.json").read_text(encoding="utf-8"))
            self.assertIn("thermal gate failed", hot_sum["error"])

            # Cool phone with uptime_s=60 < 2460: skips cooldown, boots via esp-boot, saves klog/health before zero-ABL return
            live_cmds: list[list[str]] = []
            out_live = root / "obs-live"

            def fake_live(cmd, *, env=None, timeout=120.0):
                live_cmds.append(list(cmd))
                joined = " ".join(str(x) for x in cmd)
                if "lan-rescue.py" in joined and "status" in joined:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": {"uptime_s": 60, "batt_temp_dc": 315}}), stderr=""
                    )
                if "esp-boot.py" in joined and " boot " in f" {joined} ":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"status": "PASS", "debugd_host": "192.0.2.77"}), stderr=""
                    )
                if "zctl.py" in joined and "log" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="Darwin Kernel Version 24.6.0\n", stderr="")
                if "zctl.py" in joined and "health" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout="Verdict: PASS  Crashes: 0\n", stderr="")
                if "esp-boot.py" in joined and "return-android" in joined:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "PASS"}), stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="DRY_RUN OK\n", stderr="")

            # Simulate debugd session raising after boot to verify finally saves klog/health and executes esp-boot return-android
            with mock.patch.object(
                self.mod._load_sibling_module("zctl.py"),
                "load_token",
                side_effect=RuntimeError("simulated post-boot stop"),
            ):
                rc_live = self.mod.main(
                    [
                        "--boot-via", "esp-boot",
                        "--image", str(img),
                        "--out", str(out_live),
                        "--stock-boot", str(root / "missing-stock.img"),
                    ],
                    run_cmd_fn=fake_live,
                    sleep_fn=lambda _s: None,
                )
            self.assertEqual(rc_live, 1)
            self.assertFalse(any("usbkick" in " ".join(map(str, c)) or "usb-attach" in " ".join(map(str, c)) or "fastboot" in " ".join(map(str, c)) for c in live_cmds))
            self.assertFalse(any("lan-rescue.py" in " ".join(map(str, c)) and "reboot" in c for c in live_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "boot" in c and str(out_live / "esp-boot") in c for c in live_cmds))
            self.assertTrue(any("zctl.py" in str(c) and "log" in c for c in live_cmds))
            self.assertTrue(any("zctl.py" in str(c) and "health" in c for c in live_cmds))
            self.assertTrue(any("esp-boot.py" in str(c) and "return-android" in c and str(out_live / "esp-return") in c for c in live_cmds))
            self.assertTrue((out_live / "klog-obs15-16.txt").is_file())
            self.assertTrue((out_live / "health-pre-return.txt").is_file())
            live_sum = json.loads((out_live / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(live_sum["cooldown_skipped_for_esp_boot"])
            self.assertEqual(live_sum["boot_via"], "esp-boot")
            self.assertEqual(live_sum["return_via"], "reboot-android")
            self.assertTrue(live_sum["android_return"]["zero_abl_return"])


if __name__ == "__main__":
    unittest.main()
