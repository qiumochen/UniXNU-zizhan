#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host Task #55: ASan/UBSan boundary regression for NativeUfs and NativeRamBlock headers."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
TEST_CPP = ROOT / "tools/zizhan/tests/native-storage-headers-asan.cpp"
HEADERS = (
    "drivers/NativeUfs/RootLayout.h",
    "drivers/NativeUfs/RootTransportLayout.h",
    "drivers/NativeUfs/RootCommands.h",
    "drivers/NativeUfs/RootQueue.h",
    "drivers/NativeUfs/UfsRecoveryPolicy.h",
    "drivers/NativeRamBlock/PersistOverlay.h",
    "drivers/NativeRamBlock/SparseDisk.h",
)


def _cxx() -> str | None:
    return (
        os.environ.get("CXX")
        or shutil.which("clang++")
        or shutil.which("c++")
        or shutil.which("g++")
    )


class NativeStorageHeadersAsanTest(unittest.TestCase):
    def test_sources_include_all_seven_headers(self) -> None:
        src = TEST_CPP.read_text(encoding="utf-8")
        for rel in HEADERS:
            self.assertTrue((ROOT / rel).is_file(), rel)
            self.assertIn(f'#include "{Path(rel).name}"', src, rel)

    def test_asan_ubsan_boundaries(self) -> None:
        cxx = _cxx()
        if cxx is None:
            self.skipTest("no C++ compiler")
        with tempfile.TemporaryDirectory(prefix="zizhan-native-storage-") as td:
            exe = Path(td) / "native-storage-headers-asan"
            cmd = [
                cxx,
                "-std=c++17",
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
                str(ROOT / "drivers/NativeUfs"),
                "-I",
                str(ROOT / "drivers/NativeRamBlock"),
                str(TEST_CPP),
                "-o",
                str(exe),
            ]
            subprocess.run(cmd, check=True, timeout=120)
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            res = subprocess.run(
                [str(exe)],
                check=True,
                timeout=120,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertIn("native-storage-headers-asan: PASS", res.stdout)


if __name__ == "__main__":
    unittest.main()
