#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-206..DU-210: Cross-platform ASan/UBSan runner for display/VRR/ALS/outer-fit guards."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def main() -> int:
    cxx = os.environ.get("CXX") or "c++"
    is_clang = "clang" in Path(cxx).name
    flags = ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    if is_clang:
        flags.append("-Wshorten-64-to-32")
    with tempfile.TemporaryDirectory(prefix="zizhan-disp-vrr-audit-") as td:
        exe = Path(td) / "display-vrr-outer-audit"
        cmd = [
            cxx, *flags,
            "-I", str(ROOT / "drivers/ArmDTPlatform"),
            "-I", str(ROOT / "drivers/PongAdreno"),
            "-I", str(ROOT / "drivers/PongPower"),
            "-I", str(ROOT / "userland"),
            str(ROOT / "tools/zizhan/tests/display-vrr-outer-audit.cpp"),
            "-o", str(exe),
        ]
        subprocess.run(cmd, check=True)
        subprocess.run([str(exe)], check=True, timeout=15)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
