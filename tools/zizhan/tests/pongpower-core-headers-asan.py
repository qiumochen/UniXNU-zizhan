#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host Task #54: ASan/UBSan boundary regression for the five PongPower QCOM headers and implementations."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
TEST_C = ROOT / "tools/zizhan/tests/pongpower-core-headers-asan.c"
SOURCES = (
    "drivers/PongPower/QcomGlink.c",
    "drivers/PongPower/QcomSmem.c",
    "drivers/PongPower/QcomMdt.c",
    "drivers/PongPower/QcomQmp.c",
    "drivers/PongPower/ShengGpr.c",
)
HEADERS = tuple(path[:-2] + ".h" for path in SOURCES)


def _cc() -> str | None:
    return os.environ.get("CC") or shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


class PongPowerCoreHeadersAsanTest(unittest.TestCase):
    def test_sources_include_all_five_headers(self) -> None:
        src = TEST_C.read_text(encoding="utf-8")
        for rel in HEADERS:
            self.assertTrue((ROOT / rel).is_file(), rel)
            self.assertIn(f'#include "../../../{rel}"', src, rel)

    def test_asan_ubsan_boundaries(self) -> None:
        cc = _cc()
        if cc is None:
            self.skipTest("no C compiler")
        with tempfile.TemporaryDirectory(prefix="zizhan-pongpower-core-") as td:
            exe = Path(td) / "t"
            cmd = [
                cc, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                "-Werror=misleading-indentation", "-fsanitize=address,undefined",
                "-fno-sanitize-recover=undefined", "-fno-omit-frame-pointer",
                "-I", str(ROOT / "drivers/PongPower"),
                str(TEST_C), *(str(ROOT / rel) for rel in SOURCES), "-o", str(exe),
            ]
            subprocess.run(cmd, check=True, timeout=120)
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            res = subprocess.run([str(exe)], check=True, timeout=120, env=env, capture_output=True, text=True)
            self.assertIn("pongpower-core-headers-asan: PASS", res.stdout)


if __name__ == "__main__":
    unittest.main()
