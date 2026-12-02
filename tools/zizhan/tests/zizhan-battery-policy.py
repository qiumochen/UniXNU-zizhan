#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DAILY-02: Verify ZizhanBatteryPolicy.h, ZizhanThermalExtended.h against live-DT JSON and C/C++ ASan/UBSan."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def verify_live_dt_sensor_alignment() -> None:
    profile = json.loads((ROOT / "configs/zizhan-thermal-sm8475.json").read_text())
    zone_map = {}
    for z in profile["zones"]:
        name = z["path"].rsplit("/", 1)[-1]
        s0 = z["sensors"][0]
        bank = 0 if s0["provider"].endswith("c263000") else 1
        zone_map[name] = (bank, s0["sensor_ids"][0])

    # Verify cpuss-0..3 live-DT truth == tsens0[1..4]
    for i in range(4):
        assert zone_map[f"cpuss-{i}"] == (0, 1 + i), zone_map[f"cpuss-{i}"]
    # Verify auxiliary SoC hotspot truth == tsens1[8, 9, 10, 14]
    assert zone_map["video"] == (1, 8)
    assert zone_map["ddr"] == (1, 9)
    assert zone_map["mdmss-0"] == (1, 10)
    assert zone_map["camera-0"] == (1, 14)

    # Verify PongBattery.cpp contains no SPMI MMIO writes, ship-mode, or 0x51 board-set writes
    batt_cpp = (ROOT / "drivers/PongPower/PongBattery.cpp").read_text()
    for forbidden in ("0xc42d000", "0xc432000", "0x36", "0x51", "OEM_PROP_NIGHT_CHARGING", "OEM_PROP_INPUT_SUSPEND"):
        assert forbidden not in batt_cpp, f"Forbidden token {forbidden} found in PongBattery.cpp"


def main() -> None:
    verify_live_dt_sensor_alignment()
    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    cxx = os.environ.get("CXX") or shutil.which("clang++") or shutil.which("c++") or shutil.which("g++")
    if not cc:
        raise SystemExit("no C compiler available")
    src = Path(__file__).resolve().with_name("zizhan-battery-policy.c")

    with tempfile.TemporaryDirectory(prefix="zizhan-batt-pol-") as td:
        c_exe = Path(td) / "zizhan-battery-policy-c"
        subprocess.run(
            [
                cc,
                "-std=c11",
                "-O2",
                "-pthread",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                str(src),
                "-o",
                str(c_exe),
            ],
            check=True,
            timeout=30,
        )
        out = subprocess.check_output([str(c_exe)], text=True, timeout=10)
        assert "PASS zizhan-battery-policy" in out, out

        if cxx:
            cxx_exe = Path(td) / "zizhan-battery-policy-cxx"
            subprocess.run(
                [
                    cxx,
                    "-x",
                    "c++",
                    "-std=c++17",
                    "-O2",
                    "-pthread",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-Werror=misleading-indentation",
                    "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all",
                    str(src),
                    "-o",
                    str(cxx_exe),
                ],
                check=True,
                timeout=30,
            )
            subprocess.run([str(cxx_exe)], check=True, timeout=10)

    print(out.strip())


if __name__ == "__main__":
    main()
