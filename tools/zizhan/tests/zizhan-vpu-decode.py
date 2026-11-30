#!/usr/bin/env python3
"""Host ASan/UBSan + ffmpeg/ffprobe + iOS 18 -mkernel test runner for VPU-02 (ZizhanVpuDecodePlan.h & probe=3)."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SRC = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-decode.c")
DECODE_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuDecodePlan.h")
PLAN_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuPlan.h")
BRINGUP_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuBringup.h")
PROBE_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuProbe.h")
PLAN_PY = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-plan.py")
PONG_POWER_DIR = os.path.join(ROOT, "drivers/PongPower")
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")


def extract_embedded_h264_bytes() -> bytes:
    with open(DECODE_HDR, "r", encoding="utf-8") as fh:
        txt = fh.read()
    m = re.search(
        r"kZizhanVpuH264Idr128x128\[\]\s*=\s*\{(.*?)\};",
        txt,
        flags=re.DOTALL,
    )
    assert m is not None, "kZizhanVpuH264Idr128x128[] not found in ZizhanVpuDecodePlan.h"
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.DOTALL)
    vals = [int(tok, 16) for tok in re.findall(r"0x([0-9a-fA-F]+)u?", body)]
    assert len(vals) == 106, f"Expected 106-byte canonical Annex-B IDR stream, got {len(vals)}"
    return bytes(vals)


def check_ffmpeg_compliance(td: str) -> None:
    raw_bs = extract_embedded_h264_bytes()
    h264_path = os.path.join(td, "test_idr_128x128.h264")
    nv12_path = os.path.join(td, "decoded_128x128.nv12")
    with open(h264_path, "wb") as fh:
        fh.write(raw_bs)

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        pr = subprocess.run(
            [
                ffprobe,
                "-v",
                "warning",
                "-show_entries",
                "stream=codec_name,width,height,pix_fmt:frame=key_frame,pict_type",
                "-of",
                "default=noprint_wrappers=1",
                h264_path,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert pr.returncode == 0 and pr.stderr.strip() == "", f"ffprobe failed: {pr.stderr}"
        out = pr.stdout
        assert "codec_name=h264" in out, out
        assert "width=128" in out and "height=128" in out, out
        assert "key_frame=1" in out and "pict_type=I" in out, out

    if ffmpeg:
        fr = subprocess.run(
            [
                ffmpeg,
                "-v",
                "warning",
                "-xerror",
                "-y",
                "-f",
                "h264",
                "-i",
                h264_path,
                "-f",
                "rawvideo",
                "-pix_fmt",
                "nv12",
                nv12_path,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert fr.returncode == 0 and fr.stderr.strip() == "", f"ffmpeg -xerror failed: {fr.stderr}"
        with open(nv12_path, "rb") as fh:
            nv12 = fh.read()
        assert len(nv12) == 128 * 128 * 3 // 2, f"Unexpected NV12 byte count: {len(nv12)}"
        y_plane = nv12[: 128 * 128]
        uv_plane = nv12[128 * 128 :]
        u_vals = uv_plane[0::2]
        v_vals = uv_plane[1::2]
        y_avg = round(sum(y_plane) / len(y_plane))
        u_avg = round(sum(u_vals) / len(u_vals))
        v_avg = round(sum(v_vals) / len(v_vals))
        assert abs(y_avg - 0x52) <= 2, f"Unexpected Y avg: {y_avg}"
        assert abs(u_avg - 0x68) <= 2, f"Unexpected U avg: {u_avg}"
        assert abs(v_avg - 0x98) <= 2, f"Unexpected V avg: {v_avg}"


def check_iolog_lengths_and_opt_in_gates() -> None:
    with open(PROBE_HDR, "r", encoding="utf-8") as fh:
        probe_txt = fh.read()
    assert 'if (!PE_parse_boot_argn("zizhan_vpu_probe", &mode, sizeof(mode))) {\n    return;\n  }' in probe_txt
    assert "if (mode == 2u) {\n    zizhan_vpu_bringup::start();\n    return;\n  }" in probe_txt
    assert "if (mode == 3u) {\n    zizhan_vpu_bringup::startProbe3();\n    return;\n  }" in probe_txt
    assert "if (mode != 1u) {\n    return;\n  }" in probe_txt

    with open(BRINGUP_HDR, "r", encoding="utf-8") as fh:
        bringup_txt = fh.read()
    probe3_logs = re.findall(r'IOLog\("(ZIZHAN_VPU_PROBE3:[^"]*)"', bringup_txt)
    assert len(probe3_logs) >= 10, f"Expected PROBE3 IOLog lines, found {len(probe3_logs)}"
    for fmt in probe3_logs:
        expanded = fmt.replace("\\n", "\n").replace('\\"', '"')
        expanded = re.sub(r"%\.(\d+)s", lambda m: "X" * int(m.group(1)), expanded)
        expanded = expanded.replace("%s", "/pong/firmware/vpu20_4v.mbn")
        expanded = re.sub(r"%ll[xdu]", "18446744073709551615", expanded)
        expanded = re.sub(r"%l[xdu]", "4294967295", expanded)
        expanded = re.sub(r"%[xdu]", "4294967295", expanded)
        assert len(expanded) < 220, f"PROBE3 IOLog exceeds 220B safety limit ({len(expanded)}B): {fmt}"


def check_ios18_mkernel_decode(td: str) -> None:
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
        "-DKERNEL=1",
        "-DKERNEL_PRIVATE=1",
        "-DXNU_KERNEL_PRIVATE=1",
        "-DARM64_BOARD_CONFIG_PONG=1",
        f"-I{PONG_POWER_DIR}",
    ]
    subprocess.check_call(
        ["xcrun", "clang", "-std=c11", *common_flags, "-x", "c", "-fsyntax-only", DECODE_HDR]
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
            DECODE_HDR,
        ]
    )

    probe_tu = os.path.join(td, "mkernel_probe3_check.cpp")
    with open(probe_tu, "w", encoding="utf-8") as fh:
        fh.write(
            '#include "ZizhanVpuBringup.h"\n'
            '#include "ZizhanVpuProbe.h"\n'
            "void zizhan_vpu_probe3_mkernel_anchor(void);\n"
            "void zizhan_vpu_probe3_mkernel_anchor(void) {\n"
            "    zizhan_vpu_probe::start();\n"
            "    zizhan_vpu_bringup::startProbe3();\n"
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
                os.path.join(td, f"probe3_gpu{gpu_flag}.o"),
            ]
        )


def main() -> None:
    if not CC:
        raise RuntimeError("No C compiler found")
    check_iolog_lengths_and_opt_in_gates()
    with tempfile.TemporaryDirectory(prefix="zizhan-vpu-decode-") as td:
        check_ffmpeg_compliance(td)
        exe = os.path.join(td, "zizhan-vpu-decode")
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
        assert "PASS zizhan-vpu-decode" in out, out
        check_ios18_mkernel_decode(td)
        print(out)


if __name__ == "__main__":
    main()
