#!/usr/bin/env python3
"""F-07 / OUTER-04 host regression: 1:1-full cover layout table, 5-pill hit-test, viewport clipping
of both cover blits and the 1:1 crop vs 2:1 overview Dock visibility. No phone or MMIO."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
CXX = os.environ.get("CXX") or shutil.which("c++") or shutil.which("clang++") or shutil.which("g++")

with tempfile.TemporaryDirectory(prefix="zizhan-outer-geometry-") as temp:
    binary = Path(temp) / "outer-geometry"
    subprocess.run([
        CXX, "-std=c++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
        "-I" + str(ROOT / "drivers/ArmDTPlatform"),
        str(ROOT / "tools/zizhan/tests/outer-geometry.cpp"), "-o", str(binary),
    ], check=True, timeout=60)
    out = subprocess.run([str(binary)], check=True, timeout=30, capture_output=True, text=True).stdout
    assert "PASS outer-geometry" in out, out

probe = (ROOT / "drivers/ArmDTPlatform/ZizhanOuterProbe.h").read_text()
start = probe.index("static void draw_full_5pill_bar()")
bar = probe[start:probe.index("static void draw_after_power(", start)]
# The bar must be drawn from the shared table, not from hand-placed literals.
assert "for (const PillSpan &p : kFullPills)" in bar, "5-pill bar must iterate kFullPills"
assert "kFullPillY" in bar and "pill_center_x(p)" in bar
for literal in ("2212", "draw_pill_box(36", "draw_pill_box(856"):
    assert literal not in bar, f"hard-coded bar geometry {literal!r} is back"
assert "zizhan_outer_touch::kFullBottomRuleY" in probe and "zizhan_outer_touch::kFullStatusY" in probe
# Keep the attended interaction: clock first, swipe-up into the 1:1-full desktop, 5 pills.
assert "ZIZHAN_OUTER_DESKTOP: ACTIVE viewport=%s mode=%s pill=%u" in probe
assert "static inline uint32_t desktop_target_view() { return prefer_full_1to1 ? 3u : 2u; }" in probe
print("outer-geometry.py: PASS")
