#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run INFRA-APP host regressions without a phone (serial concurrency = 1 <= 4)."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[3]

SUITES: tuple[str, ...] = (
    "zizhan-klog-doctor.py",
    "zizhan-crash-triage.py",
    "zizhan-pre-attended-smoke.py",
    "zizhan-telemetry-snap.py",
    "zizhan-ipa-compat.py",
)


def main() -> int:
    t0 = time.monotonic()
    for name in SUITES:
        suite_path = ROOT / "tools/zizhan/tests" / name
        s0 = time.monotonic()
        subprocess.run([sys.executable, str(suite_path)], check=True, timeout=60)
        dt = (time.monotonic() - s0) * 1000.0
        print(f"PASS {name} ({dt:.1f} ms)")
    total_ms = (time.monotonic() - t0) * 1000.0
    print(f"ALL {len(SUITES)} INFRA-APP HOST SUITES PASSED ({total_ms:.1f} ms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
