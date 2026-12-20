#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host Task #47: ASan/UBSan boundary regression for the five pure-C userland headers (see userland-headers-asan.c)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
TEST_C = ROOT / "tools/zizhan/tests/userland-headers-asan.c"
HEADERS = (
    "userland/zizhan-cc-fix18.h",
    "userland/zizhan-scene-orient18.h",
    "userland/zizhan-hid-gyro-mag.h",
    "userland/zizhan-cb-cm-guard18.h",
    "userland/zizhan-cllocation18.h",
)


def _cc() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


class UserlandHeadersAsanTest(unittest.TestCase):
    def test_sources_reference_all_five_headers(self) -> None:
        src = TEST_C.read_text(encoding="utf-8")
        for rel in HEADERS:
            self.assertTrue((ROOT / rel).is_file(), rel)
            self.assertIn(f'#include "../../../{rel}"', src, rel)

    def test_asan_ubsan_boundaries(self) -> None:
        cc = _cc()
        if cc is None:
            self.skipTest("no C compiler")
        with tempfile.TemporaryDirectory(prefix="zizhan-userland-headers-") as td:
            exe = Path(td) / "t"
            cmd = [cc, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                   "-fno-sanitize-recover=undefined", "-fno-omit-frame-pointer", str(TEST_C), "-lm", "-o", str(exe)]
            subprocess.run(cmd, check=True, timeout=120)
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            res = subprocess.run([str(exe)], check=True, timeout=120, env=env, capture_output=True, text=True)
            self.assertIn("userland-headers-asan: PASS", res.stdout)


if __name__ == "__main__":
    unittest.main()
