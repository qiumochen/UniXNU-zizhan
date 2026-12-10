#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/zizhan/mac/daily-use-regression.py (DU-105)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools/zizhan/mac/daily-use-regression.py"

spec = importlib.util.spec_from_file_location("daily_use_regression", str(SCRIPT))
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


class DailyUseRegressionTests(unittest.TestCase):
    def test_refuses_attended_paths_and_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            att = root / "next-fix-1210-attended"
            att.mkdir()
            img = att / "pong-xnu-initial.img"
            img.write_bytes(b"img")
            ok, msg = mod.check_unattended_image_safe(img)
            self.assertFalse(ok)
            self.assertIn("attended", msg)

            # Silent path with forbidden token inside chosen-bootargs must still be refused
            sil = root / "silent-trial"
            sil.mkdir()
            simg = sil / "pong-xnu-initial.img"
            simg.write_bytes(b"img")
            (root / "silent-trial.chosen-bootargs.txt").write_text("zizhan_audio_attended=1\n", encoding="utf-8")
            ok2, msg2 = mod.check_unattended_image_safe(simg)
            self.assertFalse(ok2)
            self.assertIn("zizhan_audio_attended=1", msg2)

            # Clean silent image passes
            (root / "silent-trial.chosen-bootargs.txt").write_text("zizhan_pulse_dry=1 zizhan_haptics_dry=1\n", encoding="utf-8")
            ok3, msg3 = mod.check_unattended_image_safe(simg)
            self.assertTrue(ok3, msg3)

            # Truncated ADT (<600 KB) must be rejected
            stage_dir = sil / "stage/EFI/UniXNU"
            stage_dir.mkdir(parents=True)
            adt = stage_dir / "kernel.macho.adt"
            adt.write_bytes(b"\x00" * 62616)
            ok4, msg4 = mod.check_unattended_image_safe(simg)
            self.assertFalse(ok4)
            self.assertIn("truncated ADT", msg4)

            # Full-size ADT carrying embedded attended token must be rejected
            adt.write_bytes(b"\x00" * 640000 + b"zizhan_audio_attended=1\x00")
            ok5, msg5 = mod.check_unattended_image_safe(simg)
            self.assertFalse(ok5)
            self.assertIn("zizhan_audio_attended=1", msg5)

            # Full-size clean silent ADT passes
            adt.write_bytes(b"\x00" * 640000 + b"zizhan_pulse_dry=1 zizhan_haptics_dry=1\x00")
            ok6, msg6 = mod.check_unattended_image_safe(simg)
            self.assertTrue(ok6, msg6)

    def test_latency_summary(self) -> None:
        s = mod.summarize_latencies([10.0, 20.0, 30.0, 40.0, 50.0])
        self.assertEqual(s["count"], 5)
        self.assertEqual(s["min"], 10.0)
        self.assertEqual(s["p50"], 30.0)
        self.assertEqual(s["max"], 50.0)
        self.assertEqual(mod.summarize_latencies([])["count"], 0)

    def test_cli_dry_run_and_attended_reject(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sil = root / "phase4-silent"
            sil.mkdir()
            simg = sil / "pong-xnu-initial.img"
            simg.write_bytes(b"x")
            res = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "coldboot-repeat", "--runs", "5", "--image", str(simg), "--dry-run", "--json"],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(res.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["plan"]["mode"], "coldboot-repeat")
            self.assertEqual(data["plan"]["rounds"], 5)

            att = root / "bad-attended"
            att.mkdir()
            aimg = att / "pong-xnu-initial.img"
            aimg.write_bytes(b"x")
            res2 = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "smoke", "--image", str(aimg), "--dry-run"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res2.returncode, 2)

    def test_summarize_soak_rounds_and_markdown(self) -> None:
        good_rounds = [
            {"ok": True, "cpu_c": 54.2, "gpu_c": 51.0, "batt_pct": 100 - (i // 4), "asleep_ms": 60000, "crashes": 0, "redlines": 0}
            for i in range(12)
        ]
        s = mod.summarize_soak_rounds(good_rounds, target_rounds=12)
        self.assertEqual(s["verdict"], "PASS")
        self.assertEqual(s["passed_rounds"], 12)
        self.assertEqual(s["total_sleep_ms"], 720000)
        md = mod.format_soak_markdown(s)
        self.assertIn("PASS", md)
        self.assertIn("12/12", md)

        # Thermal redline or crash must fail verdict
        hot_rounds = list(good_rounds)
        hot_rounds[5] = dict(hot_rounds[5], cpu_c=85.5)
        s2 = mod.summarize_soak_rounds(hot_rounds, target_rounds=12, max_temp_c=82.0)
        self.assertEqual(s2["verdict"], "FAIL")
        self.assertFalse(s2["thermal_ok"])


if __name__ == "__main__":
    unittest.main()
