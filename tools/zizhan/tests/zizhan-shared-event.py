#!/usr/bin/env python3
"""Host ASan/UBSan test runner for ZizhanSharedEventPlan.h."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = Path(__file__).resolve().with_suffix(".c")
INC = ROOT / "drivers" / "PongAdreno"


def main() -> int:
    cc = os.environ.get("CC", "clang")
    with tempfile.TemporaryDirectory(prefix="zizhan-se-") as td:
        exe = Path(td) / "zizhan-shared-event"
        cmd = [
            cc, "-std=c11", "-O1", "-g", "-pthread", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            f"-I{INC}", str(SRC), "-o", str(exe),
        ]
        subprocess.run(cmd, check=True)
        out = subprocess.check_output([str(exe)], text=True).strip()
        if out != "PASS zizhan-shared-event":
            raise SystemExit(f"unexpected output: {out!r}")
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
