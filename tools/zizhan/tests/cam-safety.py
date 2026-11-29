#!/usr/bin/env python3
"""Host ASan/UBSan unit test runner for ZizhanCamSafety.h (CAM-01/02/03/05)."""
import os
import shutil
import subprocess
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SRC = os.path.join(ROOT, "tools/zizhan/tests/cam-safety.c")
SMMU_DIR = os.path.join(ROOT, "drivers/PongAdreno/ArmSmmu4K")
SMMU_SRCS = [
    os.path.join(SMMU_DIR, "ArmSmmu4K.c"),
    os.path.join(SMMU_DIR, "ArmSmmu4KContext.c"),
    os.path.join(SMMU_DIR, "ArmSmmu4KProgram.c"),
]
INC = os.path.join(ROOT, "drivers/PongPower")

CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
with tempfile.TemporaryDirectory() as td:
    exe = os.path.join(td, "cam-safety")
    subprocess.check_call([
        CC, "-std=c11", "-pthread", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
        "-I", INC, "-I", SMMU_DIR, SRC, *SMMU_SRCS, "-o", exe,
    ])
    out = subprocess.check_output([exe], text=True).strip()
    assert "PASS cam-safety" in out, out
    print(out)
