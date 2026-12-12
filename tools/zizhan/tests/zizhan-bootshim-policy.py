#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""DU-775 & DU-776: Compile & run inverted BootShim policy + GOP card menu layout host tests."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SRC_C = ROOT / "tools/zizhan/tests/zizhan-bootshim-policy.c"
INC_DIR = ROOT / "userland"


def main() -> int:
    cc = os.environ.get("CC", "cc")
    with tempfile.TemporaryDirectory(prefix="zizhan-bootshim-test-") as td:
        exe = Path(td) / "zizhan-bootshim-policy"
        cmd = [
            cc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            "-fsanitize=address,undefined",
            "-fno-omit-frame-pointer",
            f"-I{INC_DIR}",
            str(SRC_C),
            "-o",
            str(exe),
        ]
        subprocess.run(cmd, check=True)
        res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
        sys.stdout.write(res.stdout)
        assert "PASS" in res.stdout
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
