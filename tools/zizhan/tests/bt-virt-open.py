#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DAILY-02 (D2-03): Host & ARM64 iOS 18 SDK verification for userland/zizhan-bt-virt-open18.h."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def main() -> None:
    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    if not cc:
        raise SystemExit("no C compiler available")
    src = Path(__file__).resolve().with_name("bt-virt-open.c")
    with tempfile.TemporaryDirectory(prefix="zizhan-bt-virt-") as td:
        exe = Path(td) / "bt-virt-open"
        subprocess.run(
            [
                cc,
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                str(src),
                "-o",
                str(exe),
            ],
            check=True,
            timeout=30,
        )
        out = subprocess.check_output([str(exe)], text=True, timeout=10)
        assert "PASS bt-virt-open" in out, out

        if sys.platform == "darwin" and shutil.which("xcrun"):
            sdk = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
            obj = Path(td) / "bt-virt-ios18.o"
            subprocess.run(
                [
                    "xcrun",
                    "--sdk",
                    "iphoneos",
                    "clang",
                    "-target",
                    "arm64-apple-ios18.0",
                    "-isysroot",
                    sdk,
                    "-std=c11",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-c",
                    str(src),
                    "-o",
                    str(obj),
                ],
                check=True,
                timeout=30,
            )
    print(out.strip())


if __name__ == "__main__":
    main()
