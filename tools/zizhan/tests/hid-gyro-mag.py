#!/usr/bin/env python3
"""Host ASan/UBSan & touch.c invariants test for opt-in gyro/mag virtual HID bridge (DU-150)."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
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
        self.assertIn("zizhan_hid_compass_typed_enabled(args)", src)
        self.assertIn("IOHIDEventCreateGyroEvent", src)
        self.assertIn("IOHIDEventCreateCompassEvent", src)
        self.assertIn("IOHIDEventCreateCompassEventWithType", src)
        self.assertIn("ZIZHAN_HID_USAGE_GYRO", src)
        self.assertIn("ZIZHAN_HID_USAGE_COMPASS", src)

    @unittest.skipUnless(sys.platform == "darwin", "macOS IOKit.framework live probe")
    def test_darwin_iokit_compass_with_type_layout(self) -> None:
        iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        iokit.IOHIDEventCreateCompassEventWithType.argtypes = [
            ctypes.c_void_p, ctypes.c_uint64, ctypes.c_double, ctypes.c_double, ctypes.c_double,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ]
        iokit.IOHIDEventCreateCompassEventWithType.restype = ctypes.c_void_p
        iokit.IOHIDEventGetType.argtypes = [ctypes.c_void_p]
        iokit.IOHIDEventGetType.restype = ctypes.c_uint32
        iokit.IOHIDEventGetFloatValue.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        iokit.IOHIDEventGetFloatValue.restype = ctypes.c_double
        iokit.IOHIDEventGetIntegerValue.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        iokit.IOHIDEventGetIntegerValue.restype = ctypes.c_long

        ev = iokit.IOHIDEventCreateCompassEventWithType(None, 123456, 77.73, 29.89, -208.39, 2, 1, 0)
        self.assertTrue(ev)
        try:
            ev_type = iokit.IOHIDEventGetType(ev)
            self.assertEqual(ev_type, 21)
            base = ev_type << 16
            self.assertAlmostEqual(iokit.IOHIDEventGetFloatValue(ev, base + 0), 77.73, places=2)
            self.assertAlmostEqual(iokit.IOHIDEventGetFloatValue(ev, base + 1), 29.89, places=2)
            self.assertAlmostEqual(iokit.IOHIDEventGetFloatValue(ev, base + 2), -208.39, places=2)
            self.assertEqual(iokit.IOHIDEventGetIntegerValue(ev, base + 3), 2)
            self.assertEqual(iokit.IOHIDEventGetIntegerValue(ev, base + 4), 1)
        finally:
            cf.CFRelease(ev)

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
