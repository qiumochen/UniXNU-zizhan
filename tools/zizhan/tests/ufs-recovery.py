#!/usr/bin/env python3
"""Host ASan/UBSan unit test runner for UFS-01 recovery/panic-drain and pinalloc validation."""
import os
import shutil
import subprocess
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SRC = os.path.join(ROOT, "tools/zizhan/tests/ufs-recovery.cpp")
INC = os.path.join(ROOT, "drivers/NativeUfs")

CXX = os.environ.get("CXX") or shutil.which("c++") or shutil.which("clang++") or shutil.which("g++")
with tempfile.TemporaryDirectory() as td:
    exe = os.path.join(td, "ufs-recovery")
    subprocess.check_call([
        CXX, "-std=c++17", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
        "-I", INC, SRC, "-o", exe,
    ])
    out = subprocess.check_output([exe], text=True).strip()
    assert "PASS ufs-recovery" in out, out
    print(out)
