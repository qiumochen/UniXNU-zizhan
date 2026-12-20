#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host Task #57 / UAT-03: ASan/UBSan boundary regression for pure-host PongPower audio & amp headers."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
PONG_POWER = ROOT / "drivers/PongPower"
TEST_CPP = ROOT / "tools/zizhan/tests/pongpower-audio-amp-asan.cpp"
HEADERS = (
    "drivers/PongPower/ZizhanAudioRing.h",
    "drivers/PongPower/ZizhanAudioCapture.h",
    "drivers/PongPower/ZizhanAudioFlow.h",
    "drivers/PongPower/ZizhanAudioServiceGate.h",
    "drivers/PongPower/ZizhanAudioTone48.h",
    "drivers/PongPower/ZizhanAudioTone.h",
    "drivers/PongPower/ZizhanAmpPulse.h",
    "drivers/PongPower/ZizhanAmpSha256.h",
    "drivers/PongPower/ZizhanAmpOutputPlan.h",
    "drivers/PongPower/ZizhanAmpReset.h",
)


def _cc() -> str | None:
    return os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")


def _cxx() -> str | None:
    return (
        os.environ.get("CXX")
        or shutil.which("clang++")
        or shutil.which("c++")
        or shutil.which("g++")
    )


class PongPowerAudioAmpAsanTest(unittest.TestCase):
    def test_sources_include_all_audited_headers(self) -> None:
        src = TEST_CPP.read_text(encoding="utf-8")
        for rel in HEADERS:
            self.assertTrue((ROOT / rel).is_file(), rel)
            self.assertIn(f'#include "{Path(rel).name}"', src, rel)

    def test_asan_ubsan_boundaries(self) -> None:
        cc = _cc()
        cxx = _cxx()
        if cc is None or cxx is None:
            self.skipTest("no C/C++ compiler")
        with tempfile.TemporaryDirectory(prefix="zizhan-audio-amp-asan-") as td:
            gpr_obj = Path(td) / "ShengGpr.o"
            exe = Path(td) / "pongpower-audio-amp-asan"
            common_san = [
                "-O1",
                "-g",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=undefined",
                "-fno-omit-frame-pointer",
                "-I",
                str(PONG_POWER),
            ]
            subprocess.run(
                [cc, "-std=c11", *common_san, "-c", str(PONG_POWER / "ShengGpr.c"), "-o", str(gpr_obj)],
                check=True,
                timeout=120,
            )
            subprocess.run(
                [cxx, "-std=c++17", *common_san, str(TEST_CPP), str(gpr_obj), "-o", str(exe)],
                check=True,
                timeout=120,
            )
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            res = subprocess.run(
                [str(exe)],
                check=True,
                timeout=120,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertIn("pongpower-audio-amp-asan: PASS", res.stdout)


if __name__ == "__main__":
    unittest.main()
