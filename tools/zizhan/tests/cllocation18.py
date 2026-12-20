#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host ASan/UBSan test for pure-C zizhan-cllocation18.h (UAT-53)."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def main():
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
    with tempfile.TemporaryDirectory(prefix="zizhan-cllocation18-") as tmp:
        exe = Path(tmp) / "cllocation18"
        subprocess.run(
            [
                cc, "-std=c11", "-O2", "-g",
                "-Wall", "-Wextra", "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=undefined",
                "-I" + str(ROOT / "userland"),
                str(ROOT / "tools/zizhan/tests/cllocation18.c"),
                "-o", str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True, env=env)


if __name__ == "__main__":
    main()
