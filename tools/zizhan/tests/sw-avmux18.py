#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host ASan/UBSan + strict warning test for userland/zizhan-sw-avmux18.h."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]


class SwAvMux18Tests(unittest.TestCase):
    def test_c_asan_ubsan(self) -> None:
        cc = os.environ.get("CC", "cc")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sw-avmux18"
            cmd = [
                cc,
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-I",
                str(REPO / "userland"),
                str(REPO / "tools/zizhan/tests/sw-avmux18.c"),
                "-o",
                str(out),
            ]
            subprocess.run(cmd, check=True)
            res = subprocess.run([str(out)], capture_output=True, text=True, check=True)
            self.assertIn("PASS sw-avmux18", res.stdout)


if __name__ == "__main__":
    unittest.main()
