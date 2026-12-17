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
    for proc in ("mediaanalysisd-service", "mediaanalysisd", "photoanalysisd", "Spotlight", "searchd", "corespotlightd", "MediaRemoteUI"):
        assert proc in extra_procs, f"missing DU-685/OBS-06 daemon {proc!r} in {extra_procs}"
    assert len(m.group(1)) < 360, f"PONG_UI_EXTRA_PROCESSES too long for 512 B exec_inject: {len(m.group(1))}"

    ui_src = (ROOT / "userland/ui_compat18.c").read_text()
    mtl_hdr = (ROOT / "userland/zizhan-photos-mtl-limits18.h").read_text()
    for needle in (
        "PXGMetalTextureConverter",
        "photos_metal_has_extended_color_target",
        "photos_metal_create_texture_from_cgimage",
        "photos_make_srgb_bgra8_cgimage",
        "photos_mtl_device_limits",
        "photos_metal_transparent_texture",
        "_createTransparentTexture",
        "transparentTexture",
        "nb_render_encoder_set_depth_clip_mode_noop",
        "zizhan-photos-mtl-limits18.h",
        "zizhan-gestalt-cam18.h",
        "zizhan_gestalt_is_camera_cap_key",
        "phone_gestalt_copy",
        "0x12ac",
        "MobileGestalt Copy Camera",
        "zizhan_photos_patch_vk_mps_guard_default",
        "zizhan_photos_vk_guard=0",
        "zizhan_ui18_is_media_analysis_process",
    ):
        assert needle in ui_src, f"missing Photos/Metal guard {needle!r} in ui_compat18.c"
    for needle in (
        "_MTLDevice",
        "NativeBridgeMetalDevice",
        "ZIZHAN_MTL_LIM_OFF_TEX_W2D",
        "ZIZHAN_MTL_LIM_OFF_TEX_W3D",
        "VKCImageAnalyzer",
        "PUOneUpVisualImageAnalyzingController",
    ):
        assert needle in mtl_hdr, f"missing {needle!r} in zizhan-photos-mtl-limits18.h"

    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    if not cc:
        raise SystemExit("no C compiler available")
    src = Path(__file__).resolve().with_name("photos-proc-match.c")
    mtl_src = Path(__file__).resolve().with_name("photos-mtl-limits.c")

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

        mtl_exe = Path(td) / "photos-mtl-limits"
        mtl_cmd = [
            cc,
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Werror=misleading-indentation",
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-pthread",
            str(mtl_src),
            "-o",
            str(mtl_exe),
        ]
        if sys.platform == "darwin":
            mtl_cmd.extend(["-lobjc", "-framework", "Foundation", "-framework", "Metal"])
        subprocess.run(mtl_cmd, check=True, timeout=30)
        mtl_out = subprocess.check_output([str(mtl_exe)], text=True, timeout=15)
        assert "PASS photos-mtl-limits" in mtl_out, mtl_out

        if sys.platform == "darwin" and shutil.which("xcrun"):
            sdk = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
            for idx, c_src in enumerate((src, mtl_src)):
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
                        "-Werror=misleading-indentation",
                        "-c",
                        str(c_src),
                        "-o",
                        str(Path(td) / f"photos-proc-ios18-{idx}.o"),
                    ],
                    check=True,
                    timeout=30,
                )
    print(out.strip())
    print(mtl_out.strip())


if __name__ == "__main__":
    main()
