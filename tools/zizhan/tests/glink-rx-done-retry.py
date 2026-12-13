#!/usr/bin/env python3
"""Host ASan/UBSan test for QcomGlink RX_DONE retry under TX FIFO backpressure and align8 boundary."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile

R = Path(__file__).resolve().parents[3]
cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
assert cc, "No C compiler found"

with tempfile.TemporaryDirectory(prefix="zizhan-glink-retry-") as td:
    exe = Path(td) / "glink-rx-done-retry"
    subprocess.run([
        cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
        str(R / "tools/zizhan/tests/glink-rx-done-retry.c"),
        str(R / "drivers/PongPower/QcomGlink.c"),
        "-o", str(exe),
    ], check=True, timeout=30)
    subprocess.run([str(exe)], check=True, timeout=10)
