#!/usr/bin/env python3
"""Host ASan/UBSan + 2500x FigAtom fuzzer + LaunchDaemon Jetsam plist + iOS 18 -mkernel (GPU=0/1) + vt-bench18 build/entitlement runner for VPU-03b-2."""
import importlib.util
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SRC = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vt-pv.c")
PONG_POWER_DIR = os.path.join(ROOT, "drivers/PongPower")
SMMU_DIR = os.path.join(ROOT, "drivers/PongAdreno/ArmSmmu4K")
USERLAND_DIR = os.path.join(ROOT, "userland")
VT_BENCH_SRC = os.path.join(USERLAND_DIR, "vt_bench18.c")
VT_STAGE_SH = os.path.join(ROOT, "tools/zizhan/mac/os-snippets/vt-bench-stage.sh")
KERN_PROTO_HDR = os.path.join(PONG_POWER_DIR, "ZizhanVtPvProto.h")
USER_PROTO_HDR = os.path.join(USERLAND_DIR, "ZizhanVtPvProto.h")
MINI_BRIDGE_HDR = os.path.join(PONG_POWER_DIR, "ZizhanMiniSurfaceBridge.h")
VT_CPP = os.path.join(PONG_POWER_DIR, "ZizhanVtParavirt.cpp")
SVC_CPP = os.path.join(PONG_POWER_DIR, "ZizhanVpuService.cpp")
PONG_POWER_CPP = os.path.join(PONG_POWER_DIR, "PongPower.cpp")
SVC_PY = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-service.py")
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")


def check_static_gates_parity_and_iolog_limits(td: str) -> None:
    with open(KERN_PROTO_HDR, "r", encoding="utf-8") as fh:
        kern_proto = fh.read()
    with open(USER_PROTO_HDR, "r", encoding="utf-8") as fh:
        user_proto = fh.read()
    assert '#include "../drivers/PongPower/ZizhanVtPvProto.h"' in user_proto
    assert "ZIZHAN_VTPV_DRIVER_CLASS" in kern_proto

    with open(VT_CPP, "r", encoding="utf-8") as fh:
        vt_txt = fh.read()
    assert (
        'if (!PE_parse_boot_argn("zizhan_vpu_vt", &enabled, sizeof(enabled)) || enabled != 1u) {\n'
        "        return;\n"
        "    }"
    ) in vt_txt
    assert 'setProperty("IOUserClientClass", ZIZHAN_VTPV_USERCLIENT_CLASS);' in vt_txt
    assert 'setProperty("NativeSandboxGrantProcess", ZIZHAN_VTPV_SANDBOX_GRANT_LIST);' in vt_txt
    assert "mediaplaybackd" in kern_proto and "avconferenced" in kern_proto
    assert "void free() override" in vt_txt
    assert "createMappingInTask(fTask, 0u, kIOMapAnywhere)" in vt_txt
    # [P0-3] Ensure IOLockFree never appears inside clientClose() or stop()
    close_match = re.search(r"IOReturn clientClose\(\) override \{(.*?)\n    \}", vt_txt, flags=re.DOTALL)
    stop_match = re.search(r"void stop\(IOService \*provider\) override \{(.*?)\n    \}", vt_txt, flags=re.DOTALL)
    assert close_match and "IOLockFree" not in close_match.group(1)
    assert stop_match and "IOLockFree" not in stop_match.group(1)
    assert "bindOneHeldSurfaceToVpu" in vt_txt

    with open(os.path.join(PONG_POWER_DIR, "ZizhanVpuMultiPlan.h"), "r", encoding="utf-8") as fh:
        multi_txt = fh.read()
    assert "zizhan_vpu_multi_resume_from_drain" not in multi_txt
    assert "drain_needs_resume" not in multi_txt

    with open(os.path.join(USERLAND_DIR, "vpu_bench18.c"), "r", encoding="utf-8") as fh:
        vpu_bench_txt = fh.read()
    assert '"/tmp/zizhan-vpu-selftest.lock"' in vpu_bench_txt and "flock(" in vpu_bench_txt
    assert "SKIP vt-driver-active" in vpu_bench_txt

    with open(PONG_POWER_CPP, "r", encoding="utf-8") as fh:
        pp_txt = fh.read()
    assert "zizhan_vpu_probe::start();" in pp_txt
    assert "zizhan_vpu_service_start();" in pp_txt
    assert "zizhan_vpu_vt_start();" in pp_txt

    with open(os.path.join(ROOT, "scripts/build-pong-power-native.py"), "r", encoding="utf-8") as fh:
        bp_txt = fh.read()
    assert "'ZizhanVtParavirt.cpp'" in bp_txt
    assert "if name=='ZizhanVtParavirt.cpp':obj=late_init(obj,name,'ZizhanVtParavirtStaticInit')" in bp_txt
    assert "iokit','Kernel'" in bp_txt or "iokit/Kernel" in bp_txt

    with open(SVC_CPP, "r", encoding="utf-8") as fh:
        svc_txt = fh.read()
    vt_logs = re.findall(r'IOLog\("(ZIZHAN_VPU_VT:[^"]*)"', vt_txt)
    svc_logs = re.findall(r'IOLog\("(ZIZHAN_VPU_SERVICE:[^"]*)"', svc_txt)
    assert len(vt_logs) >= 5, f"Expected ZIZHAN_VPU_VT IOLog lines, found {len(vt_logs)}"
    for fmt in [*vt_logs, *svc_logs]:
        expanded = fmt.replace("\\n", "\n").replace('\\"', '"')
        expanded = re.sub(r"%\.(\d+)s", lambda m: "X" * int(m.group(1)), expanded)
        expanded = expanded.replace("%s", "AppleVideoToolboxParavirtualizationDriver")
        expanded = re.sub(r"%ll[xdu]", "18446744073709551615", expanded)
        expanded = re.sub(r"%l[xdu]", "4294967295", expanded)
        expanded = re.sub(r"%[xdu]", "4294967295", expanded)
        assert len(expanded) < 220, f"IOLog exceeds 220B safety limit ({len(expanded)}B): {fmt}"

    with open(VT_BENCH_SRC, "r", encoding="utf-8") as fh:
        vt_bench_txt = fh.read()
    assert "extern int memorystatus_control(uint32_t command, int32_t pid, uint32_t flags, void *buffer, size_t buffersize);" in vt_bench_txt
    assert "6u /* MEMORYSTATUS_CMD_SET_JETSAM_HIGH_WATER_MARK */" in vt_bench_txt
    assert "raise_jetsam_limit_mb(128u, 1);" in vt_bench_txt

    # Verify vt-bench-stage.sh LaunchDaemon binary plist, Version 7 launchd.plist & J171/J172 128 MB Jetsam override
    with open(VT_STAGE_SH, "r", encoding="utf-8") as fh:
        sh_txt = fh.read()
    assert "com.apple.private.memorystatus" in sh_txt
    assert "com.apple.videotoolbox.decode-in-process" in sh_txt
    assert "com.apple.jetsamproperties.*.plist" in sh_txt
    m = re.search(r'python3 - "\$M" <<\'PY\'\n(.*?)\nPY', sh_txt, flags=re.DOTALL)
    assert m is not None, "Embedded plist generator missing from vt-bench-stage.sh"

    mock_m = os.path.join(td, "mock_os_mount")
    ld_dir = os.path.join(mock_m, "System/Library/LaunchDaemons")
    cache_dir = os.path.join(mock_m, "System/Library/xpc")
    os.makedirs(ld_dir, exist_ok=True)
    os.makedirs(cache_dir, exist_ok=True)
    cache_path = os.path.join(cache_dir, "launchd.plist")
    with open(cache_path, "wb") as fh:
        fh.write(plistlib.dumps({"VersionNumber": 7, "LaunchDaemons": {}}, fmt=plistlib.FMT_BINARY))

    jp_paths = []
    for board_tag in ("J171", "J172"):
        jp_path = os.path.join(ld_dir, f"com.apple.jetsamproperties.{board_tag}.plist")
        seed = {
            "Version4": {
                "Daemon": {
                    "Override": {
                        "Global": {
                            "ActiveSoftMemoryLimit": 6,
                            "InactiveHardMemoryLimit": 6,
                        }
                    }
                }
            }
        }
        with open(jp_path, "wb") as jf:
            jf.write(plistlib.dumps(seed, fmt=plistlib.FMT_BINARY))
        os.chmod(jp_path, 0o644)
        jp_paths.append(jp_path)

    subprocess.check_call([sys.executable, "-c", m.group(1), mock_m])

    rel_key = "/System/Library/LaunchDaemons/org.unixnu.zizhan.vt-bench18.plist"
    daemon_plist_path = os.path.join(mock_m, rel_key.lstrip("/"))
    with open(daemon_plist_path, "rb") as fh:
        raw_plist = fh.read()
    assert raw_plist.startswith(b"bplist00"), "LaunchDaemon plist must be binary plist format"
    job = plistlib.loads(raw_plist)
    assert job["Label"] == "org.unixnu.zizhan.vt-bench18"
    assert job["ProgramArguments"] == ["/pong/vt-bench18", "--boot-selftest"]
    assert job["LaunchOnlyOnce"] is True
    assert job["POSIXSpawnType"] == "Interactive"
    assert job["JetsamProperties"] == {"JetsamMemoryLimit": 131072, "JetsamPriority": 18}

    with open(cache_path, "rb") as fh:
        updated_cache = plistlib.loads(fh.read())
    assert updated_cache["LaunchDaemons"][rel_key] == job

    for jp_path in jp_paths:
        assert (os.stat(jp_path).st_mode & 0o777) == 0o644
        with open(jp_path, "rb") as jf:
            raw_jp = jf.read()
        assert raw_jp.startswith(b"bplist00"), "Expected binary plist format preserved"
        jp_loaded = plistlib.loads(raw_jp)
        ovr = jp_loaded["Version4"]["Daemon"]["Override"]
        assert ovr["Global"] == {"ActiveSoftMemoryLimit": 6, "InactiveHardMemoryLimit": 6}
        assert ovr["org.unixnu.zizhan.vt-bench18"] == {
            "ActiveSoftMemoryLimit": 128,
            "InactiveHardMemoryLimit": 128,
            "JetsamPriority": 140,
        }, ovr


def check_macos_ios18_builds(td: str) -> None:
    if sys.platform != "darwin" or not shutil.which("xcrun"):
        return
    res = subprocess.run(
        ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
        capture_output=True, text=True, check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return
    sdk = res.stdout.strip()

    spec = importlib.util.spec_from_file_location("zizhan_vpu_svc_mod", SVC_PY)
    assert spec and spec.loader
    svc_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(svc_mod)

    stub_dir = os.path.join(td, "kern_stubs")
    svc_mod.write_service_kernel_stubs(stub_dir)

    kern_flags = [
        "-target", "arm64-apple-ios18.0",
        "-isysroot", sdk,
        "-mkernel", "-ffreestanding", "-fno-builtin",
        "-fno-stack-protector", "-mgeneral-regs-only",
        "-O2", "-Wall", "-Wextra", "-Werror",
        "-DKERNEL=1", "-DKERNEL_PRIVATE=1", "-DXNU_KERNEL_PRIVATE=1",
        "-DARM64_BOARD_CONFIG_PONG=1",
        f"-I{PONG_POWER_DIR}",
    ]

    subprocess.check_call(["xcrun", "clang", "-std=c11", *kern_flags, "-x", "c", "-fsyntax-only", KERN_PROTO_HDR])
    subprocess.check_call(
        ["xcrun", "clang++", "-std=gnu++17", "-fno-exceptions", "-fno-rtti", *kern_flags, "-x", "c++", "-fsyntax-only", KERN_PROTO_HDR]
    )
    subprocess.check_call(
        ["xcrun", "clang++", "-std=gnu++17", "-fno-exceptions", "-fno-rtti", *kern_flags, "-isystem", stub_dir, "-x", "c++", "-fsyntax-only", MINI_BRIDGE_HDR]
    )

    bridge_tu = os.path.join(td, "vt_and_svc_anchor.cpp")
    with open(bridge_tu, "w", encoding="utf-8") as fh:
        fh.write(
            '#include "ZizhanVpuProbe.h"\n'
            '#include "ZizhanVpuService.h"\n'
            "void zizhan_vt_tu_anchor() {\n"
            "    zizhan_vpu_probe::start();\n"
            "    zizhan_vpu_service_start();\n"
            "    zizhan_vpu_vt_start();\n"
            "}\n"
        )

    for gpu_flag in (0, 1):
        for src_cpp, stem in ((SVC_CPP, "ZizhanVpuService"), (VT_CPP, "ZizhanVtParavirt"), (bridge_tu, "ZizhanVtAnchor")):
            proc = subprocess.run(
                [
                    "xcrun", "clang++", "-std=gnu++17", "-fno-exceptions", "-fno-rtti",
                    *kern_flags,
                    "-Wframe-larger-than=256",
                    "-Wno-error=frame-larger-than",
                    f"-DXNU_PONG_ADRENO_PLATFORM={gpu_flag}",
                    "-isystem", stub_dir,
                    "-c", src_cpp,
                    "-o", os.path.join(td, f"{stem}_gpu{gpu_flag}.o"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"-mkernel build failed ({stem} gpu={gpu_flag}):\n{proc.stderr}"
            frames = [int(x) for x in re.findall(r"stack frame size \((\d+)\) exceeds limit", proc.stderr)]
            max_frame = max(frames) if frames else 0
            assert max_frame <= 2048, f"{stem} stack frame {max_frame}B exceeds 2 KiB cap (16 KiB XNU stack)!"

    vt_bin = os.path.join(td, "vt-bench18")
    ent_plist = os.path.join(td, "vt-bench18-ent.plist")
    with open(ent_plist, "wb") as fh:
        fh.write(
            plistlib.dumps(
                {
                    "platform-application": True,
                    "com.apple.private.memorystatus": True,
                    "com.apple.videotoolbox.decode-in-process": True,
                },
                fmt=plistlib.FMT_XML,
            )
        )

    subprocess.check_call(
        [
            "xcrun", "--sdk", "iphoneos", "clang",
            "-target", "arm64-apple-ios18.0",
            "-isysroot", sdk,
            "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            "-Wl,-no_fixup_chains",
            f"-I{USERLAND_DIR}", f"-I{PONG_POWER_DIR}",
            "-framework", "CoreFoundation",
            "-framework", "IOKit",
            "-framework", "CoreMedia",
            "-framework", "CoreVideo",
            "-framework", "IOSurface",
            "-framework", "VideoToolbox",
            VT_BENCH_SRC, "-o", vt_bin,
        ]
    )
    if shutil.which("codesign"):
        subprocess.check_call(
            ["codesign", "--force", "--sign", "-", "--pagesize", "4096", "--entitlements", ent_plist, vt_bin]
        )
        subprocess.check_call(["codesign", "--verify", "--strict", vt_bin])
        ent_dump = subprocess.check_output(
            ["codesign", "-d", "--entitlements", ":-", vt_bin], stderr=subprocess.DEVNULL
        )
        parsed_ent = plistlib.loads(ent_dump)
        assert parsed_ent.get("com.apple.private.memorystatus") is True
        assert parsed_ent.get("com.apple.videotoolbox.decode-in-process") is True


def main() -> None:
    if not CC:
        raise RuntimeError("No C compiler found")
    with tempfile.TemporaryDirectory(prefix="zizhan-vt-pv-") as td:
        check_static_gates_parity_and_iolog_limits(td)
        exe = os.path.join(td, "zizhan-vt-pv")
        common_c = [
            CC, "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            f"-I{PONG_POWER_DIR}", f"-I{SMMU_DIR}",
        ]
        test_obj = os.path.join(td, "zizhan-vt-pv.o")
        subprocess.check_call([*common_c, "-c", SRC, "-o", test_obj])
        smmu_objs = []
        for name in ("ArmSmmu4K", "ArmSmmu4KContext", "ArmSmmu4KProgram", "ArmSmmu4KLive"):
            sobj = os.path.join(td, f"{name}.o")
            subprocess.check_call(
                [*common_c, "-Wno-misleading-indentation", "-c", os.path.join(SMMU_DIR, f"{name}.c"), "-o", sobj]
            )
            smmu_objs.append(sobj)
        subprocess.check_call([*common_c, test_obj, *smmu_objs, "-o", exe])
        env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
        out = subprocess.check_output([exe], text=True, env=env).strip()
        assert "PASS zizhan-vt-pv" in out, out
        check_macos_ios18_builds(td)
        print(out)


if __name__ == "__main__":
    main()
