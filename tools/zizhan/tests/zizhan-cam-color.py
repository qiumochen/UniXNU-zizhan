#!/usr/bin/env python3
"""F-05 / CAM-04 host regression: soft-ISP Bayer phase, white balance, coring and sharpness.

Builds tools/zizhan/tests/zizhan-cam-color.c under ASan/UBSan against
userland/zizhan-cam-proto.h. No phone, sensor or firmware access."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "tools/zizhan/tests/zizhan-cam-color.c"
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")

with tempfile.TemporaryDirectory(prefix="zizhan-cam-color-") as td:
    exe = Path(td) / "zizhan-cam-color"
    subprocess.run([CC, "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", str(SRC), "-o", str(exe)],
                   check=True, timeout=60)
    out = subprocess.run([str(exe)], check=True, timeout=120, capture_output=True, text=True).stdout
    assert "PASS zizhan-cam-color" in out, out
    print(out.strip())

stream = (ROOT / "drivers/PongPower/ZizhanCamStream.h").read_text()
assert "zizhan_cam_awb_gains_prior(" in stream, "kernel AWB must use the per-sensor prior"
assert "zizhan_cam_awb_prior(wantHwPos" in stream, "sessions must start from the sensor prior"
print("zizhan-cam-color.py: PASS")
