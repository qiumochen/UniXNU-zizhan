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
                "Zizhan sensors HID: accelerometer opened, orientation opened, ambient light opened, gyro opened, compass opened (legacy, gyro_invert=0, low_tilt=1)",
                "Zizhan cc18: installed CCUIMainViewController first-pull hooks=4/4",
                "Zizhan cc18: cold-boot prewarm complete (vc=CCUIMainViewController pvc=CCUIPagingViewController state=0 attempt=1 calls=1,1,1,1)",
                "Zizhan scene18: boot orient heal unlocked stale lock_ori=1 (fold_flag=0 cleaned=0)",
                "Zizhan scene18: orient-status locked=0 lock_ori=0 active_ori=4 cc_state=2 fold_flag=0",
            ]
        )
        st = self.mod.parse_last_orient_status(klog)
        self.assertEqual(st, {"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 2, "healed": 0, "fold_flag": 0})
        ks = self.mod.analyze_obs15_16_klog(klog)
        self.assertEqual(ks["unbalanced_calls_count"], 0)
        self.assertEqual(ks["cc_hooks_installed"], 4)
        self.assertTrue(ks["cc_prewarm_complete"])
        self.assertEqual(ks["hid_gyro_invert"], 0)
        self.assertEqual(ks["hid_low_tilt"], 1)

        rot_ok = [{"expected_ori": o, "actual_ori": o} for o in (4, 1, 3, 2, 4)]
        v_pass = self.mod.evaluate_obs15_16_verdict(
            boot_status={"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 0, "fold_flag": 0},
            upright_status={"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 0, "fold_flag": 0},
            cc_p1_pixels={"page1_visible": True, "white_pct": 5.6, "blue_pixels": 2100},
            cc_p1_status={"locked": 0, "active_ori": 4, "cc_state": 2},
            orient_lock_on_status={"locked": 1, "active_ori": 4, "cc_state": 2},
            orient_lock_off_status={"locked": 0, "active_ori": 4, "cc_state": 2},
            cc_p2_diff={"mean_abs_diff": 12.5, "b_nonblack_pct": 35.0},
            rotation_steps=rot_ok,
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
            cc_p1_status={"locked": 1, "active_ori": 1, "cc_state": 2},
            orient_lock_on_status={"locked": 0, "active_ori": 1, "cc_state": 2},
            orient_lock_off_status={"locked": 1, "active_ori": 1, "cc_state": 2},
            cc_p2_diff={"mean_abs_diff": 0.1, "b_nonblack_pct": 1.0},
            rotation_steps=[{"expected_ori": 4, "actual_ori": 1}],
            fold_closed_status={"locked": 0, "fold_flag": 0},
            fold_open_status={"locked": 1, "fold_flag": 1},
            klog_stats=ks_bad,
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_report={"overall_verdict": "PASS", "redlines": {}},
            crash_blocking_count=0,
        )
        self.assertEqual(v_fail["verdict"], "FAIL")
        self.assertGreaterEqual(len(v_fail["reasons"]), 8)

    def _green_verdict_kwargs(self) -> dict:
        klog = "\n".join(
            [
                "Zizhan sensors HID: accelerometer opened, orientation opened, ambient light opened, gyro opened, compass opened (legacy, gyro_invert=0, low_tilt=1)",
                "Zizhan cc18: installed CCUIMainViewController first-pull hooks=4/4",
                "Zizhan scene18: orient-status locked=0 lock_ori=0 active_ori=4 cc_state=2 fold_flag=0",
            ]
        )
        return dict(
            boot_status={"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 0, "fold_flag": 0},
            upright_status={"locked": 0, "lock_ori": 0, "active_ori": 4, "cc_state": 0, "fold_flag": 0},
            cc_p1_pixels={"page1_visible": True, "white_pct": 5.6, "blue_pixels": 2100},
            cc_p1_status={"locked": 0, "active_ori": 4, "cc_state": 2},
            orient_lock_on_status={"locked": 1, "active_ori": 4, "cc_state": 2},
            orient_lock_off_status={"locked": 0, "active_ori": 4, "cc_state": 2},
            cc_p2_diff={"mean_abs_diff": 12.5, "b_nonblack_pct": 35.0},
            rotation_steps=[{"expected_ori": o, "actual_ori": o} for o in (4, 1, 3, 2, 4)],
            fold_closed_status={"locked": 1, "lock_ori": 1, "fold_flag": 1},
            fold_open_status={"locked": 0, "lock_ori": 0, "fold_flag": 0},
            klog_stats=self.mod.analyze_obs15_16_klog(klog),
            health_rc=0,
            health_text="Verdict: PASS  Crashes: 0",
            doctor_report={"overall_verdict": "PASS", "redlines": {"panic": {"failed": False}}},
            crash_blocking_count=0,
        )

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


if __name__ == "__main__":
    unittest.main()
