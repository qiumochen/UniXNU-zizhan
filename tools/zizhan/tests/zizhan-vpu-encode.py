#!/usr/bin/env python3
"""Host ASan/UBSan + iOS 18 -mkernel + stack-frame runner for VPU-ENC-A (ZizhanVpuEncodePlan.h & probe=5)."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SRC = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-encode.c")
ENCODE_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuEncodePlan.h")
BRINGUP_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuBringup.h")
PROBE_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuProbe.h")
PLAN_PY = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-plan.py")
PONG_POWER_DIR = os.path.join(ROOT, "drivers/PongPower")
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")


def check_iolog_lengths_and_opt_in_gates() -> None:
    with open(PROBE_HDR, "r", encoding="utf-8") as fh:
        probe_txt = fh.read()
    assert 'if (!PE_parse_boot_argn("zizhan_vpu_probe", &mode, sizeof(mode))) {\n    return;\n  }' in probe_txt
    assert "if (mode == 2u) {\n    zizhan_vpu_bringup::start();\n    return;\n  }" in probe_txt
    assert "if (mode == 3u) {\n    zizhan_vpu_bringup::startProbe3();\n    return;\n  }" in probe_txt
    assert "if (mode == 4u) {\n    zizhan_vpu_bringup::startProbe4();\n    return;\n  }" in probe_txt
    assert "if (mode == 5u) {\n    zizhan_vpu_bringup::startProbe5();\n    return;\n  }" in probe_txt
    assert "if (mode != 1u) {\n    return;\n  }" in probe_txt

    with open(BRINGUP_HDR, "r", encoding="utf-8") as fh:
        bringup_txt = fh.read()

    for tag in ("ZIZHAN_VPU_PROBE2", "ZIZHAN_VPU_PROBE3", "ZIZHAN_VPU_PROBE4", "ZIZHAN_VPU_PROBE5"):
        logs = re.findall(rf'IOLog\("({tag}:[^"]*)"', bringup_txt)
        assert len(logs) >= 10, f"Expected {tag} IOLog lines, found {len(logs)}"
        for fmt in logs:
            expanded = fmt.replace("\\n", "\n").replace('\\"', '"')
            expanded = re.sub(r"%\.(\d+)s", lambda m: "X" * int(m.group(1)), expanded)
            expanded = expanded.replace("%s", "/pong/firmware/vpu20_4v.mbn")
            expanded = re.sub(r"%ll[xdu]", "18446744073709551615", expanded)
            expanded = re.sub(r"%l[xdu]", "4294967295", expanded)
            expanded = re.sub(r"%[xdu]", "4294967295", expanded)
            assert len(expanded) < 220, (
                f"{tag} IOLog exceeds 220B safety limit ({len(expanded)}B): {fmt}"
            )
            if tag == "ZIZHAN_VPU_PROBE5" and fmt.startswith("ZIZHAN_VPU_PROBE5: FAIL"):
                assert fmt.startswith("ZIZHAN_VPU_PROBE5: FAIL reason="), (
                    f"PROBE5 FAIL log must start with 'reason=': {fmt}"
                )

    assert (
        "ZIZHAN_VPU_PROBE5: PASS codec=avc_enc_dec w=%u h=%u bs_bytes=%u "
        "pic_type=%u y_avg=%u u_avg=%u v_avg=%u pas_x0=%lld q=%u\\n"
    ) in bringup_txt
    assert (
        "ZIZHAN_VPU_PROBE5: TEARDOWN enc_cl=%d dec_cl=%d pas_x0=%lld td_rc=%d "
        "fsr=0x%x rpmh=%d clk=%d smmu=%d quarantine=%u\\n"
    ) in bringup_txt


def check_ios18_mkernel_encode(td: str) -> None:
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

    spec = importlib.util.spec_from_file_location("zizhan_vpu_plan_mod", PLAN_PY)
    assert spec and spec.loader
    plan_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan_mod)
    stub_dir = os.path.join(td, "kern_stubs")
    plan_mod.write_kernel_stub_headers(stub_dir)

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
        "-Wframe-larger-than=768",
        "-DKERNEL=1",
        "-DKERNEL_PRIVATE=1",
        "-DXNU_KERNEL_PRIVATE=1",
        "-DARM64_BOARD_CONFIG_PONG=1",
        f"-I{PONG_POWER_DIR}",
    ]
    subprocess.check_call(
        ["xcrun", "clang", "-std=c11", *common_flags, "-x", "c", "-fsyntax-only", ENCODE_HDR]
    )
    subprocess.check_call(
        [
            "xcrun",
            "clang++",
            "-std=gnu++17",
            "-fno-exceptions",
            "-fno-rtti",
            *common_flags,
            "-x",
            "c++",
            "-fsyntax-only",
            ENCODE_HDR,
        ]
    )

    probe_tu = os.path.join(td, "mkernel_probe5_check.cpp")
    with open(probe_tu, "w", encoding="utf-8") as fh:
        fh.write(
            '#include "ZizhanVpuBringup.h"\n'
            '#include "ZizhanVpuProbe.h"\n'
            "void zizhan_vpu_probe5_mkernel_anchor(void);\n"
            "void zizhan_vpu_probe5_mkernel_anchor(void) {\n"
            "    zizhan_vpu_probe::start();\n"
            "    zizhan_vpu_bringup::startProbe3();\n"
            "    zizhan_vpu_bringup::startProbe4();\n"
            "    zizhan_vpu_bringup::startProbe5();\n"
            "}\n"
        )
    for gpu_flag in (0, 1):
        subprocess.check_call(
            [
                "xcrun",
                "clang++",
                "-std=gnu++17",
                "-fno-exceptions",
                "-fno-rtti",
                *common_flags,
                f"-DXNU_PONG_ADRENO_PLATFORM={gpu_flag}",
                "-isystem",
                stub_dir,
                "-c",
                probe_tu,
                "-o",
                os.path.join(td, f"probe5_gpu{gpu_flag}.o"),
            ]
        )


def main() -> None:
    if not CC:
        raise RuntimeError("No C compiler found")
    check_iolog_lengths_and_opt_in_gates()
    with tempfile.TemporaryDirectory(prefix="zizhan-vpu-encode-") as td:
        exe = os.path.join(td, "zizhan-vpu-encode")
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
                f"-I{PONG_POWER_DIR}",
                SRC,
                "-o",
                exe,
            ]
        )
        env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
        out = subprocess.check_output([exe], text=True, env=env).strip()
        assert "PASS zizhan-vpu-encode" in out, out
        check_ios18_mkernel_encode(td)
        print(out)


if __name__ == "__main__":
    main()
