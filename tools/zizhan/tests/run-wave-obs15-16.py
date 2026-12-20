#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline zero-dependency unit tests for tools/zizhan/mac/run-wave-obs15-16.py."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
