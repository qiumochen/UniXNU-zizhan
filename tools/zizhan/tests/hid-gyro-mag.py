#!/usr/bin/env python3
"""Host ASan/UBSan & touch.c invariants test for opt-in gyro/mag virtual HID bridge (DU-150)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
TOUCH_C = ROOT / "userland/touch.c"
TEST_C = ROOT / "tools/zizhan/tests/hid-gyro-mag.c"


class HidGyroMagTest(unittest.TestCase):
    def test_touch_c_opt_in_invariants(self) -> None:
        src = TOUCH_C.read_text(encoding="utf-8")
        self.assertIn('#include "zizhan-hid-gyro-mag.h"', src)
        self.assertIn("zizhan_hid_gyro_mag_enabled(args)", src)
        self.assertIn("IOHIDEventCreateGyroEvent", src)
        self.assertIn("IOHIDEventCreateCompassEvent", src)
        self.assertIn("ZIZHAN_HID_USAGE_GYRO", src)
        self.assertIn("ZIZHAN_HID_USAGE_COMPASS", src)

    def test_host_c_asan_ubsan(self) -> None:
        cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or "cc"
        with tempfile.TemporaryDirectory(prefix="hid-gm-") as td:
            out = Path(td) / "hid-gyro-mag"
            subprocess.run([
                cc, "-std=c11", "-O1", "-g",
                "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined",
                str(TEST_C), "-lm", "-o", str(out),
            ], check=True, timeout=60)
            res = subprocess.run([str(out)], check=True, capture_output=True, text=True, timeout=30)
            self.assertIn("PASS hid-gyro-mag host tests", res.stdout)


if __name__ == "__main__":
    unittest.main()
