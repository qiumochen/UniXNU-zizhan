#!/usr/bin/env python3
"""Replay display command ownership without MMIO, firmware or a phone."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="zizhan-shot-timing-") as temporary:
        executable = Path(temporary) / "shot-timing"
        subprocess.run([args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I", str(ROOT / "drivers/PongAdreno"),
                        str(ROOT / "tools/zizhan/tests/shot-timing.c"),
                        "-o", str(executable)], check=True)
        subprocess.run([str(executable)], check=True)
    print("PASS: screenshot delay survives fastboot counter offsets and saturates safely")
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/frame-latency.py")], check=True)
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/shot-integrity.py")], check=True)
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/brightness-curve.py"),
                    "--cc", args.cc], check=True)
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/zizhan-shared-event.py")], check=True)
    with tempfile.TemporaryDirectory(prefix="zizhan-display-host-") as td:
        binary = Path(td) / "dsi-lease"
        subprocess.run([args.cc, "-std=c11", "-pthread", "-Wall", "-Wextra", "-Werror",
                        str(ROOT / "tools/zizhan/tests/dsi-lease.c"), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True, timeout=10)
        seqlock = Path(td) / "cover-seqlock"
        subprocess.run([args.cc, "-std=c11", "-pthread", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I", str(ROOT / "drivers/PongAdreno"),
                        str(ROOT / "tools/zizhan/tests/cover-seqlock.c"), "-o", str(seqlock)], check=True)
        subprocess.run([str(seqlock)], check=True, timeout=15)
    # F-01 / F-03a: per-client GPU IOVA windows and BO-pool fallback (drivers/PongAdreno/submit/ZizhanGpuWindows.h).
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/zizhan-gpu-windows.py")], check=True, timeout=120)
    cxx = os.environ.get("CXX") or ("clang++" if Path(args.cc).name.startswith("clang") else "c++")
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/outer-geometry.py")],
                   check=True, timeout=120, env={**os.environ, "CXX": cxx})
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/display-vrr-outer-audit.py")],
                   check=True, timeout=120, env={**os.environ, "CXX": cxx})
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/outer-native-o1.py")],
                   check=True, timeout=120, env={**os.environ, "CXX": cxx})
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/run-wave-outer-o2.py")],
                   check=True, timeout=120)
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/zizhan-gpu-span-smmu-stress.py")],
                   check=True, timeout=120, env={**os.environ, "CC": args.cc, "CXX": cxx})
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/zizhan-shared-event-tsan.py")],
                   check=True, timeout=120, env={**os.environ, "CC": args.cc})
    subprocess.run([sys.executable, str(ROOT / "tools/zizhan/tests/zizhan-gpu-dcvs-replay.py"), "--cc", args.cc],
                   check=True, timeout=120)


if __name__ == "__main__":
    main()
