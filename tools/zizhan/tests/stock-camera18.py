#!/usr/bin/env python3
"""Host unit & iOS 18 arm64 compile tests for stock Camera.app zero-VPU recording (DU-141)."""
from __future__ import annotations

import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
HDR = ROOT / "userland/zizhan-stock-camera18.h"
TEST_C = ROOT / "tools/zizhan/tests/stock-camera18.c"


class StockCamera18Test(unittest.TestCase):
    def test_header_invariants_zero_vpu_passthrough(self) -> None:
        src = HDR.read_text(encoding="utf-8")
        self.assertIn("AVCaptureVideoDataOutput", src)
        self.assertIn("assetWriterInputWithMediaType:outputSettings:sourceFormatHint:", src)
        self.assertIn("0x6a706567u", src)  # kCMVideoCodecType_JPEG
        self.assertIn("UISaveVideoAtPathToSavedPhotosAlbum", src)
        self.assertIn("sw-mjpeg-passthrough", src)
        self.assertIn("zscamOnMode", src)
        self.assertIn("captureOutput:didOutputSampleBuffer:fromConnection:", src)
        # Ensure we NEVER call hardware VTCompressionSession
        self.assertNotIn("VTCompressionSessionCreate", src)

    def test_host_c_asan_ubsan(self) -> None:
        cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or "cc"
        with tempfile.TemporaryDirectory(prefix="stock-cam18-") as td:
            out = Path(td) / "stock-camera18"
            cmd = [
                cc, "-std=c11", "-O1", "-g",
                "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined",
                str(TEST_C), "-o", str(out),
            ]
            subprocess.run(cmd, check=True, timeout=60)
            res = subprocess.run([str(out)], check=True, capture_output=True, text=True, timeout=30)
            self.assertIn("PASS stock-camera18 host tests", res.stdout)

    def test_ios18_arm64_dylib_werror_when_xcode_present(self) -> None:
        if platform.system() != "Darwin" or not shutil.which("xcrun"):
            return
        sdk_proc = subprocess.run(
            ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
            capture_output=True, text=True,
        )
        if sdk_proc.returncode != 0 or not sdk_proc.stdout.strip():
            return
        ios_sdk = sdk_proc.stdout.strip()
        with tempfile.TemporaryDirectory(prefix="stock-cam18-ios-") as td:
            dylib = Path(td) / "libpong-ui18.dylib"
            subprocess.run([
                "xcrun", "--sdk", "iphoneos", "clang",
                "-target", "arm64-apple-ios18.0", "-isysroot", ios_sdk,
                "-Os", "-fblocks", "-dynamiclib",
                "-Wall", "-Wextra", "-Werror",
                "-Wl,-no_fixup_chains",
                "-install_name", "/pong/libpong-ui18.dylib",
                "-framework", "CoreFoundation",
                "-framework", "CoreGraphics",
                "-lobjc",
                str(ROOT / "userland/ui_compat18.c"),
                str(ROOT / "userland/settings_compat18.c"),
                str(ROOT / "userland/boot_snapshot18.c"),
                str(ROOT / "userland/touch.c"),
                "-o", str(dylib),
            ], check=True, timeout=90)
            self.assertGreater(dylib.stat().st_size, 50_000)


if __name__ == "__main__":
    unittest.main()
