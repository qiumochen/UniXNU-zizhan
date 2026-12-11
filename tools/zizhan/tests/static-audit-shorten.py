#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-201: Static strict-warning (-Wall -Wextra -Werror [-Wshorten-64-to-32]) audit
for key userland/*.h and drivers/Pong*/*.h modules.

Automatically enables `-Wshorten-64-to-32` when clang is available and falls back
to `-Wall -Wextra -Werror` on GCC-only CI runners so both macOS and Linux CI stay green.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]

INC_FLAGS = [
    "-Iuserland",
    "-Idrivers/ArmDTPlatform",
    "-Idrivers/PongPower",
    "-Idrivers/PongWifi",
    "-Idrivers/PongDisplay",
    "-Idrivers/PongBridge",
    "-Idrivers/PongAdreno/submit",
    "-Idrivers/PongAdreno",
    "-Idrivers",
]

C_AUDIT_TARGETS = (
    "tools/zizhan/tests/stock-camera18.c",
    "tools/zizhan/tests/sw-avmux18.c",
    "tools/zizhan/tests/ipa-install18.c",
    "tools/zizhan/tests/zizhan-audio-session18.c",
    "tools/zizhan/tests/zizhan-sleep.c",
    "tools/zizhan/tests/zizhan-battery-policy.c",
    "tools/zizhan/tests/wifi-dhcp-ack.c",
    "tools/zizhan/tests/wifi-hold.c",
    "tools/zizhan/tests/wifi-msi-sleep.c",
    "tools/zizhan/tests/wifi-notifications.c",
    "tools/zizhan/tests/hid-gyro-mag.c",
    "tools/zizhan/tests/photos-proc-match.c",
    "tools/zizhan/tests/zizhan-cb-cm-guard18.c",
    "tools/zizhan/tests/zizhan-debugd.c",
    "tools/zizhan/tests/zizhan-inject18.c",
    "tools/zizhan/tests/zizhan-haptics.c",
    "tools/zizhan/tests/zizhan-cam-color.c",
    "tools/zizhan/tests/zizhan-mic-codec.c",
    "tools/zizhan/tests/thermal-policy.c",
    "tools/zizhan/tests/avcapture18.c",
    "tools/zizhan/tests/battery-ui18.c",
    "tools/zizhan/tests/cllocation18.c",
    "tools/zizhan/tests/scene-orient18.c",
    "tools/zizhan/tests/tz-wake-sync.c",
    "tools/zizhan/tests/bt-virt-open.c",
    "tools/zizhan/tests/qmi-loc.c",
    "tools/zizhan/tests/cam-safety.c",
    "tools/zizhan/tests/dsi-lease.c",
    "tools/zizhan/tests/zizhan-memory-isphysmem.c",
    "tools/zizhan/tests/zizhan-memory-reclaim.c",
    "tools/zizhan/tests/bt-hci-shim.c",
    "tools/zizhan/tests/cam-isp.c",
    "tools/zizhan/tests/cover-seqlock.c",
    "tools/zizhan/tests/cs35l41-service-gate.c",
    "tools/zizhan/tests/display-power.c",
    "tools/zizhan/tests/photos-mtl-limits.c",
    "tools/zizhan/tests/sheng-battmgr.c",
    "tools/zizhan/tests/slpi-power.c",
    "tools/zizhan/tests/zizhan-shared-event.c",
    "tools/zizhan/tests/zizhan-vpu-decode.c",
    "tools/zizhan/tests/zizhan-vpu-plan.c",
    "tools/zizhan/tests/zizhan-vpu-service.c",
    "tools/zizhan/tests/zizhan-vt-pv.c",
)

CPP_AUDIT_TARGETS = (
    "tools/zizhan/tests/zizhan-gpu-windows.cpp",
    "tools/zizhan/tests/display-owner.cpp",
    "tools/zizhan/tests/display-vrr-outer-audit.cpp",
    "tools/zizhan/tests/adsp-event-wait.cpp",
    "tools/zizhan/tests/dsi-command.cpp",
    "tools/zizhan/tests/dsi-domain.cpp",
    "tools/zizhan/tests/hall-state.cpp",
    "tools/zizhan/tests/ipcc-router.cpp",
    "tools/zizhan/tests/lid-policy.cpp",
    "tools/zizhan/tests/outer-geometry.cpp",
    "tools/zizhan/tests/outer-touch.cpp",
    "tools/zizhan/tests/panel-pool.cpp",
    "tools/zizhan/tests/panel-program.cpp",
    "tools/zizhan/tests/slpi-sensors.cpp",
    "tools/zizhan/tests/tsens-core.cpp",
    "tools/zizhan/tests/adreno-span-collect.cpp",
    "tools/zizhan/tests/zc-fence-target.cpp",
)


def main() -> int:
    cc = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    cxx = shutil.which("clang++") or shutil.which("c++") or shutil.which("g++")
    if not cc or not cxx:
        print("ERROR: no C/C++ compiler found", file=sys.stderr)
        return 1
    is_clang = "clang" in Path(cc).name
    warn_flags = ["-Wall", "-Wextra", "-Werror"]
    if is_clang:
        warn_flags.append("-Wshorten-64-to-32")

    checked = 0
    with tempfile.TemporaryDirectory(prefix="zizhan-static-audit-") as td:
        td_path = Path(td)
        for rel in C_AUDIT_TARGETS:
            out_obj = td_path / (Path(rel).stem + ".o")
            cmd = [cc, "-std=c11", *warn_flags, "-c", *INC_FLAGS, str(ROOT / rel), "-o", str(out_obj)]
            p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
            if p.returncode != 0:
                print(f"FAIL [C] {rel}:\n{p.stderr}", file=sys.stderr)
                return 1
            checked += 1
        for rel in CPP_AUDIT_TARGETS:
            out_obj = td_path / (Path(rel).stem + ".o")
            cmd = [cxx, "-std=c++17", *warn_flags, "-c", *INC_FLAGS, str(ROOT / rel), "-o", str(out_obj)]
            p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
            if p.returncode != 0:
                print(f"FAIL [C++] {rel}:\n{p.stderr}", file=sys.stderr)
                return 1
            checked += 1

    print(
        f"static-audit-shorten PASS: {checked} targets "
        f"(cc={Path(cc).name}, shorten_64_to_32={'on' if is_clang else 'gcc-fallback'})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
