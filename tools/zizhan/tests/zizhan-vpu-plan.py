#!/usr/bin/env python3
"""Host ASan/UBSan + iOS 18 -mkernel syntax test runner for ZizhanVpuPlan.h (Phase 3 VPU-01)."""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SRC = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-plan.c")
HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuPlan.h")
PROBE_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuProbe.h")
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")


def check_probe_header_unchanged_default() -> None:
    with open(PROBE_HDR, "r", encoding="utf-8") as fh:
        txt = fh.read()
    assert "0x00142000" in txt and "0x138000" not in txt, "GCC_VIDEO_BCR comment fix missing"
    assert 'PE_parse_boot_argn("zizhan_vpu_probe", &mode, sizeof(mode))' in txt
    assert "mode != 1u" in txt, "ZizhanVpuProbe.h default read-only gate must remain untouched"


def check_ios18_mkernel(td: str) -> None:
    if sys.platform != "darwin" or not shutil.which("xcrun"):
        return
    res = subprocess.run(
        ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return
    sdk = res.stdout.strip()
    common_flags = [
        "-target",
        "arm64-apple-ios18.0",
        "-isysroot",
        sdk,
        "-mkernel",
        "-ffreestanding",
        "-fno-builtin",
        "-fno-stack-protector",
        "-mgeneral-regs-only",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-DKERNEL=1",
        "-DKERNEL_PRIVATE=1",
        "-DXNU_KERNEL_PRIVATE=1",
        "-DARM64_BOARD_CONFIG_PONG=1",
        f"-I{os.path.join(ROOT, 'drivers/PongPower')}",
    ]
    c_tu = os.path.join(td, "mkernel_check.c")
    cpp_tu = os.path.join(td, "mkernel_check.cpp")
    snippet = '#include "ZizhanVpuPlan.h"\nint zizhan_vpu_mkernel_tu_anchor(void);\nint zizhan_vpu_mkernel_tu_anchor(void) {\n    ZizhanVpuPll0Config c = zizhan_vpu_sm8475_pll0_default();\n    return zizhan_vpu_pll0_config_valid(&c);\n}\n'
    with open(c_tu, "w", encoding="utf-8") as fh:
        fh.write(snippet)
    with open(cpp_tu, "w", encoding="utf-8") as fh:
        fh.write(snippet)
    subprocess.check_call(
        ["xcrun", "clang", "-std=c11", *common_flags, "-c", c_tu, "-o", os.path.join(td, "c.o")]
    )
    subprocess.check_call(
        [
            "xcrun",
            "clang++",
            "-std=gnu++17",
            "-fno-exceptions",
            "-fno-rtti",
            *common_flags,
            "-c",
            cpp_tu,
            "-o",
            os.path.join(td, "cpp.o"),
        ]
    )
    subprocess.check_call(["xcrun", "clang", "-std=c11", *common_flags, "-x", "c", "-fsyntax-only", HDR])


def main() -> None:
    if not CC:
        raise RuntimeError("No C compiler found")
    check_probe_header_unchanged_default()
    with tempfile.TemporaryDirectory(prefix="zizhan-vpu-plan-") as td:
        exe = os.path.join(td, "zizhan-vpu-plan")
        subprocess.check_call(
            [
                CC,
                "-std=c11",
                "-O2",
                "-g",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fsanitize=address,undefined",
                "-fno-omit-frame-pointer",
                SRC,
                "-o",
                exe,
            ]
        )
        env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
        out = subprocess.check_output([exe], text=True, env=env).strip()
        assert "PASS zizhan-vpu-plan" in out, out
        check_ios18_mkernel(td)
        print(out)


if __name__ == "__main__":
    main()
