#!/usr/bin/env python3
"""Host ASan/UBSan test runner for DU-809 Experiment O-1 (ZizhanOuterNativePlan.h)."""
import os
import pathlib
import subprocess
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SRC = HERE / "outer-native-o1.cpp"


def main() -> int:
    cxx = os.environ.get("CXX", "clang++")
    is_clang = "clang" in pathlib.Path(cxx).name.lower()
    with tempfile.TemporaryDirectory() as td:
        exe = pathlib.Path(td) / "outer-native-o1"
        cmd = [
            cxx, "-std=c++17", "-O1", "-g",
            "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            str(SRC), "-o", str(exe),
        ]
        if is_clang:
            cmd.insert(5, "-Wshorten-64-to-32")
        subprocess.run(cmd, check=True)
        subprocess.run([str(exe)], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
