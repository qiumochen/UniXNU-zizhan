#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host regression guard: custom SYSCTL_PROC handlers & callbacks must never return EAGAIN.

In XNU bsd/kern/kern_newsysctl.c::userland_sysctl(), any SYSCTL_PROC handler returning
EAGAIN (or EWOULDBLOCK, aliased to EAGAIN == 35) triggers an unbounded kernel-mode
`do { error = sysctl_root(...); } while (error == EAGAIN);` loop with no AST_APC check
or thread_block(). A thread stuck in that loop burns 100% CPU in kernel mode and
prevents tasks_system_suspend() -> thread_wait() from ever suspending the task,
causing IOPMrootDomain Sleep/Wake hang panics after 35 s.
"""
from __future__ import annotations

from pathlib import Path
import re
import sys

REPO = Path(__file__).resolve().parents[3]


def check_patch_sysctl_eagain(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    issues: list[str] = []
    in_sysctl = False
    func_name = ""
    for lineno, raw in enumerate(text.splitlines(), 1):
        if raw.startswith("+++ ") or raw.startswith("--- "):
            in_sysctl = False
            continue
        if not raw.startswith("+"):
            continue
        line = raw[1:]
        m = re.match(r"^\s*(?:static\s+)?int\s+(sysctl_[A-Za-z0-9_]+|pong_diagnostic_sysctl)\b", line)
        if m:
            in_sysctl = True
            func_name = m.group(1)
        elif line.startswith("SYSCTL_PROC(") or line.startswith("SYSCTL_"):
            in_sysctl = False
            func_name = ""
        if in_sysctl and re.search(r"\breturn\s+(?:EAGAIN|EWOULDBLOCK)\s*;", line):
            issues.append(f"{path.name}:{lineno} ({func_name}): returns EAGAIN/EWOULDBLOCK")
    return issues


def check_driver_callback_eagain(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    issues: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        code = line.split("//", 1)[0].split("/*", 1)[0]
        if re.search(r"\breturn\s+(?:EAGAIN|EWOULDBLOCK)\s*;", code):
            issues.append(f"{path.relative_to(REPO)}:{lineno}: returns EAGAIN/EWOULDBLOCK")
    return issues


def main() -> int:
    failures: list[str] = []
    patch_dir = REPO / "patches/xnu-ipados18"
    for patch in sorted(patch_dir.glob("*.patch")):
        failures.extend(check_patch_sysctl_eagain(patch))

    for rel in (
        "drivers/ArmDTPlatform/ZizhanDebugBridge.h",
        "drivers/ArmDTPlatform/ZizhanOuterProbe.h",
        "drivers/PongPower/ZizhanCamStream.h",
    ):
        p = REPO / rel
        assert p.is_file(), f"missing {rel}"
        failures.extend(check_driver_callback_eagain(p))

    p0047 = (patch_dir / "0047-zizhan-app-inject-and-cam-sysctl.patch").read_text(encoding="utf-8")
    p0049 = (patch_dir / "0049-zizhan-live-debug-bridge.patch").read_text(encoding="utf-8")
    if "rc == EAGAIN ? EBUSY : rc" not in p0047:
        failures.append("0047: missing EAGAIN->EBUSY clamp in sysctl_zizhan_cam_ctrl")
    if "return EBUSY; /* Never return EAGAIN" not in p0047:
        failures.append("0047: missing EBUSY empty-frame guard in sysctl_zizhan_cam_frame")
    if p0049.count("err == EAGAIN ? EBUSY : err") < 3:
        failures.append("0049: expected >=3 EAGAIN->EBUSY clamps in sysctl_zizhan_dbg_{fb,ctl}")

    if failures:
        for item in failures:
            print(f"FAIL: {item}", file=sys.stderr)
        return 1
    print("sysctl-no-eagain: PASS (0 EAGAIN/EWOULDBLOCK returns in custom sysctl handlers & callbacks; 0047/0049 clamped)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
