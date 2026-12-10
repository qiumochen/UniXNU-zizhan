#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DAILY-02 (D2-05): Host & ARM64 iOS 18 SDK verification for Photos/MobileSlideShow dispatch matrix."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def main() -> None:
    build_py = (ROOT / "userland/build-ipados18.py").read_text()
    m = re.search(r'-DPONG_UI_EXTRA_PROCESSES=" ([^"]*)"', build_py)
    assert m is not None, "missing PONG_UI_EXTRA_PROCESSES in build-ipados18.py"
    extra_procs = set(m.group(1).split())
    assert "Photos" in extra_procs and "MobileSlideShow" in extra_procs, extra_procs

    ui_src = (ROOT / "userland/ui_compat18.c").read_text()
    for needle in (
        "PXGMetalTextureConverter",
        "photos_metal_has_extended_color_target",
        "photos_metal_create_texture_from_cgimage",
        "photos_make_srgb_bgra8_cgimage",
        "photos_mtl_device_limits",
        "transparentTexture",
        "nb_render_encoder_set_depth_clip_mode_noop",
    ):
        assert needle in ui_src, f"missing Photos/Metal guard {needle!r} in ui_compat18.c"

    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    if not cc:
        raise SystemExit("no C compiler available")
    src = Path(__file__).resolve().with_name("photos-proc-match.c")

    with tempfile.TemporaryDirectory(prefix="zizhan-photos-proc-") as td:
        exe = Path(td) / "photos-proc-match"
        subprocess.run(
            [
                cc,
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                str(src),
                "-o",
                str(exe),
            ],
            check=True,
            timeout=30,
        )
        out = subprocess.check_output([str(exe)], text=True, timeout=10)
        assert "PASS photos-proc-match" in out, out

        if sys.platform == "darwin" and shutil.which("xcrun"):
            sdk = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
            subprocess.run(
                [
                    "xcrun",
                    "--sdk",
                    "iphoneos",
                    "clang",
                    "-target",
                    "arm64-apple-ios18.0",
                    "-isysroot",
                    sdk,
                    "-std=c11",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-c",
                    str(src),
                    "-o",
                    str(Path(td) / "photos-proc-ios18.o"),
                ],
                check=True,
                timeout=30,
            )
    print(out.strip())


if __name__ == "__main__":
    main()
