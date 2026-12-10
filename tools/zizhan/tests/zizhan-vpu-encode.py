#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host ASan/UBSan test runner for Phase 5 VPU-ENC-A (ZizhanVpuEncodePlan.h)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile

TESTS_DIR = Path(__file__).resolve().parent
REPO = TESTS_DIR.parents[2]
DRIVERS_POWER = REPO / "drivers/PongPower"
SRC_C = TESTS_DIR / "zizhan-vpu-encode.c"


def main() -> int:
    cc = os.environ.get("CC", "clang")
    with tempfile.TemporaryDirectory(prefix="zizhan-vpu-enc-") as td:
        exe = Path(td) / "zizhan-vpu-encode"
        cmd = [
            cc,
            "-std=c11",
            "-O1",
            "-g",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Werror=misleading-indentation",
            "-fsanitize=address,undefined",
            "-fno-omit-frame-pointer",
            f"-I{DRIVERS_POWER}",
            str(SRC_C),
            "-o",
            str(exe),
        ]
        subprocess.run(cmd, check=True)
        subprocess.run([str(exe)], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
