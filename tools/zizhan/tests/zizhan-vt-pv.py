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
        'const int hasVt = PE_parse_boot_argn("zizhan_vpu_vt", &vtArg, sizeof(vtArg)) ? 1 : 0;\n'
        '    const int hasSvc = PE_parse_boot_argn("zizhan_vpu_service", &svcArg, sizeof(svcArg)) ? 1 : 0;\n'
        '    const int hasProbe = PE_parse_boot_argn("zizhan_vpu_probe", &probeArg, sizeof(probeArg)) ? 1 : 0;\n'
        "    if (zizhan_vtpv_driver_gate(hasVt, vtArg, hasSvc, svcArg, hasProbe, probeArg) == 0) {\n"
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
    assert "unwrapOsPtr(IOSharedDataQueue::withCapacity(ZIZHAN_VTPV_DATA_QUEUE_BYTES))" in vt_txt
    assert "zizhan_vtpv_request_guest_surface(" in vt_txt
    assert "zizhan_vtpv_emit_decoded_output(" in vt_txt
    assert "zizhan_vtpv_emit_dropped_frame(" in vt_txt
    assert "zizhan_vtpv_frame_meta_clear_sync(" in vt_txt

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
    assert "raise_jetsam_limit_mb(256u, 1);" in vt_bench_txt
    for stage_tag in (
        "ZIZHAN_VT_BENCH18: H264_DONE",
        "ZIZHAN_VT_BENCH18: HEVC_DONE",
        "ZIZHAN_VT_BENCH18: BOUNCE_DONE",
        "ZIZHAN_VT_BENCH18: AUTOSUSPEND_DONE",
        "ZIZHAN_VT_BENCH18: 4K_GATE_DONE",
        "ZIZHAN_VT_BENCH18: H264_1080P_DONE",
        "ZIZHAN_VT_BENCH18: HEVC_1080P_DONE",
        "ZIZHAN_VT_BENCH18: CONCURRENT_DONE",
        "ZIZHAN_VT_BENCH18: BFRAME_DONE",
        "ZIZHAN_VT_BENCH18: DYNRES_DONE",
        "ZIZHAN_VT_BENCH18: SIGKILL_RECOVERY_DONE",
    ):
        assert stage_tag in vt_bench_txt, f"Missing stage marker in vt_bench18.c: {stage_tag}"
    assert vt_bench_txt.index("ZIZHAN_VT_BENCH18: AUTOSUSPEND_DONE") < vt_bench_txt.index(
        "check_4k_sw_fallback_control(vpu_conn, &st_end)"
    ), "4K gate must run after positive decode + Step 10 autosuspend checks"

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
    assert job["JetsamProperties"] == {"JetsamMemoryLimit": 262144, "JetsamPriority": 18}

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
            "ActiveSoftMemoryLimit": 256,
            "InactiveHardMemoryLimit": 256,
            "JetsamPriority": 140,
        }, ovr


def check_macos_coremedia_param_sets(td: str) -> None:
    """Validate vt_bench18.c 4K & 128x128 H.264/HEVC parameter sets against native CoreMedia.framework on macOS."""
    if sys.platform != "darwin" or not shutil.which("xcrun"):
        return
    res = subprocess.run(
        ["xcrun", "--sdk", "macosx", "--show-sdk-path"],
        capture_output=True, text=True, check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return
    mac_sdk = res.stdout.strip()

    with open(VT_BENCH_SRC, "r", encoding="utf-8") as fh:
        vt_src = fh.read()
    sps_m = re.search(r"(static\s+const\s+uint8_t\s+sps_4k\[\]\s*=\s*\{.*?\};)", vt_src, flags=re.DOTALL)
    pps_m = re.search(r"(static\s+const\s+uint8_t\s+pps_4k\[\]\s*=\s*\{.*?\};)", vt_src, flags=re.DOTALL)
    assert sps_m and pps_m, "Failed to extract sps_4k / pps_4k from userland/vt_bench18.c"
    assert "kZizhanVpuSampleAvcC + 8u" in vt_src and "const size_t sps_len = 22u;" in vt_src
    assert "kZizhanVpuSampleAvcC + 33u" in vt_src and "const size_t pps_len = 5u;" in vt_src
    assert "kZizhanVpuSampleHvcC + 28u" in vt_src and "const size_t vps_len = 24u;" in vt_src
    assert "kZizhanVpuSampleHvcC + 57u" in vt_src and "const size_t sps_len = 39u;" in vt_src
    assert "kZizhanVpuSampleHvcC + 101u" in vt_src and "const size_t pps_len = 7u;" in vt_src

    cm_src = os.path.join(td, "check_cm_params.c")
    cm_bin = os.path.join(td, "check_cm_params")
    with open(cm_src, "w", encoding="utf-8") as fh:
        fh.write(
            '#include <CoreFoundation/CoreFoundation.h>\n'
            '#include <CoreMedia/CoreMedia.h>\n'
            '#include <CoreVideo/CoreVideo.h>\n'
            '#include <VideoToolbox/VideoToolbox.h>\n'
            '#include <stdint.h>\n'
            '#include <stdio.h>\n'
            '#include <string.h>\n'
            '#include "ZizhanVpuServiceProto.h"\n\n'
            "typedef struct {\n"
            "    int is_hevc;\n"
            "    uint32_t count;\n"
            "    uint32_t fail;\n"
            "} CmVtSwCtx;\n\n"
            "static void cm_sw_cb(void *refcon, void *frame_ref, OSStatus status, VTDecodeInfoFlags flags,\n"
            "                     CVImageBufferRef img, CMTime pts, CMTime dur) {\n"
            "    (void)flags; (void)pts; (void)dur;\n"
            "    CmVtSwCtx *ctx = (CmVtSwCtx *)refcon;\n"
            "    const uintptr_t idx = (uintptr_t)frame_ref;\n"
            "    if (status != noErr || !img) { ctx->fail++; return; }\n"
            "    CVPixelBufferRef pb = (CVPixelBufferRef)img;\n"
            "    if (CVPixelBufferGetWidthOfPlane(pb, 0u) != 1920u ||\n"
            "        CVPixelBufferGetHeightOfPlane(pb, 0u) != 1080u) { ctx->fail++; return; }\n"
            "    if (CVPixelBufferLockBaseAddress(pb, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {\n"
            "        ctx->fail++; return;\n"
            "    }\n"
            "    const uint8_t *yb = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 0u);\n"
            "    const size_t ys = CVPixelBufferGetBytesPerRowOfPlane(pb, 0u);\n"
            "    const uint8_t *uvb = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 1u);\n"
            "    const size_t uvs = CVPixelBufferGetBytesPerRowOfPlane(pb, 1u);\n"
            "    const ZizhanVpu1080pFrameVec *e = ctx->is_hevc\n"
            "        ? &kZizhanVpuHevc_1080pVecs[idx % 4u]\n"
            "        : &kZizhanVpuH264_1080pVecs[idx % 4u];\n"
            "    const int ok =\n"
            "        (yb[64u * ys + 64u] == e->tl_y) &&\n"
            "        (uvb[32u * uvs + 64u] == e->tl_u) &&\n"
            "        (uvb[32u * uvs + 65u] == e->tl_v) &&\n"
            "        (yb[540u * ys + 960u] == e->mid_y) &&\n"
            "        (uvb[270u * uvs + 960u] == e->mid_u) &&\n"
            "        (uvb[270u * uvs + 961u] == e->mid_v) &&\n"
            "        (yb[1016u * ys + 1856u] == e->br_y) &&\n"
            "        (uvb[508u * uvs + 1856u] == e->br_u) &&\n"
            "        (uvb[508u * uvs + 1857u] == e->br_v);\n"
            "    CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);\n"
            "    if (!ok) { ctx->fail++; return; }\n"
            "    ctx->count++;\n"
            "}\n\n"
            "static void cm_sw_dyn_cb(void *refcon, void *frame_ref, OSStatus status, VTDecodeInfoFlags flags,\n"
            "                         CVImageBufferRef img, CMTime pts, CMTime dur) {\n"
            "    (void)dur;\n"
            "    CmVtSwCtx *ctx = (CmVtSwCtx *)refcon;\n"
            "    const uintptr_t ref = (uintptr_t)frame_ref;\n"
            "    if ((ref & 0x40000000u) != 0u) {\n"
            "        (void)flags;\n"
            "        if (status != noErr || img != NULL) {\n"
            "            ctx->fail++;\n"
            "        }\n"
            "        return;\n"
            "    }\n"
            "    if (status != noErr || !img || !CMTIME_IS_NUMERIC(pts)) { ctx->fail++; return; }\n"
            "    CVPixelBufferRef pb = (CVPixelBufferRef)img;\n"
            "    const size_t w = CVPixelBufferGetWidthOfPlane(pb, 0u);\n"
            "    const size_t h = CVPixelBufferGetHeightOfPlane(pb, 0u);\n"
            "    if (CVPixelBufferLockBaseAddress(pb, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {\n"
            "        ctx->fail++; return;\n"
            "    }\n"
            "    const uint8_t *yb = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 0u);\n"
            "    const size_t ys = CVPixelBufferGetBytesPerRowOfPlane(pb, 0u);\n"
            "    const uint8_t *uvb = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 1u);\n"
            "    const size_t uvs = CVPixelBufferGetBytesPerRowOfPlane(pb, 1u);\n"
            "    int ok = 0;\n"
            "    if (w == 1280u && h == 720u) {\n"
            "        const uint32_t didx = ((ref & 0x20000000u) != 0u)\n"
            "            ? (uint32_t)(ref & 0xffffu)\n"
            "            : ((uint32_t)(((pts.value * 30000LL) / pts.timescale) / 1000LL) - 1u);\n"
            "        const ZizhanVpu1080pFrameVec *e = &kZizhanVpu720pBframeDisplayExp[didx % 6u];\n"
            "        ok = (yb[64u * ys + 64u] == e->tl_y) &&\n"
            "             (uvb[32u * uvs + 64u] == e->tl_u) &&\n"
            "             (uvb[32u * uvs + 65u] == e->tl_v) &&\n"
            "             (yb[360u * ys + 640u] == e->mid_y) &&\n"
            "             (uvb[180u * uvs + 640u] == e->mid_u) &&\n"
            "             (uvb[180u * uvs + 641u] == e->mid_v) &&\n"
            "             (yb[656u * ys + 1216u] == e->br_y) &&\n"
            "             (uvb[328u * uvs + 1216u] == e->br_u) &&\n"
            "             (uvb[328u * uvs + 1217u] == e->br_v);\n"
            "    } else if (w == 1920u && h == 1080u) {\n"
            "        const uint32_t idx = (uint32_t)(ref & 0xffffu);\n"
            "        const ZizhanVpu1080pFrameVec *e = ctx->is_hevc\n"
            "            ? &kZizhanVpuHevc_1080pVecs[idx % 4u]\n"
            "            : &kZizhanVpuH264_1080pVecs[idx % 4u];\n"
            "        ok = (yb[64u * ys + 64u] == e->tl_y) &&\n"
            "             (uvb[32u * uvs + 64u] == e->tl_u) &&\n"
            "             (uvb[32u * uvs + 65u] == e->tl_v) &&\n"
            "             (yb[540u * ys + 960u] == e->mid_y) &&\n"
            "             (uvb[270u * uvs + 960u] == e->mid_u) &&\n"
            "             (uvb[270u * uvs + 961u] == e->mid_v) &&\n"
            "             (yb[1016u * ys + 1856u] == e->br_y) &&\n"
            "             (uvb[508u * uvs + 1856u] == e->br_u) &&\n"
            "             (uvb[508u * uvs + 1857u] == e->br_v);\n"
            "    }\n"
            "    CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);\n"
            "    if (!ok) { ctx->fail++; return; }\n"
            "    ctx->count++;\n"
            "}\n\n"
            "int main(void) {\n"
            f"    {sps_m.group(1)}\n"
            f"    {pps_m.group(1)}\n"
            "    /* 1. 4K Baseline L5.1 H.264 parameter sets from vt_bench18.c */\n"
            "    {\n"
            "        const uint8_t *ptrs[2] = {sps_4k, pps_4k};\n"
            "        const size_t sizes[2] = {sizeof(sps_4k), sizeof(pps_4k)};\n"
            "        CMVideoFormatDescriptionRef fmt = NULL;\n"
            "        const OSStatus st = CMVideoFormatDescriptionCreateFromH264ParameterSets(\n"
            "            kCFAllocatorDefault, 2u, ptrs, sizes, 4, &fmt);\n"
            "        if (st != noErr || !fmt) {\n"
            '            fprintf(stderr, "FAIL sps_4k OSStatus=%d\\n", (int)st);\n'
            "            return 1;\n"
            "        }\n"
            "        const CMVideoDimensions dim = CMVideoFormatDescriptionGetDimensions(fmt);\n"
            "        CFRelease(fmt);\n"
            "        if (dim.width != 3840 || dim.height != 2160) {\n"
            '            fprintf(stderr, "FAIL sps_4k dim=%dx%d\\n", (int)dim.width, (int)dim.height);\n'
            "            return 1;\n"
            "        }\n"
            "    }\n"
            "    /* 2. Negative control: corrupting Exp-Golomb SPS must be rejected by CoreMedia */\n"
            "    {\n"
            "        uint8_t bad_sps[8] = {0x67u, 0x42u, 0xc0u, 0x33u, 0xffu, 0xffu, 0xffu, 0xffu};\n"
            "        const uint8_t *ptrs[2] = {bad_sps, pps_4k};\n"
            "        const size_t sizes[2] = {sizeof(bad_sps), sizeof(pps_4k)};\n"
            "        CMVideoFormatDescriptionRef fmt = NULL;\n"
            "        const OSStatus st = CMVideoFormatDescriptionCreateFromH264ParameterSets(\n"
            "            kCFAllocatorDefault, 2u, ptrs, sizes, 4, &fmt);\n"
            "        if (fmt) {\n"
            "            CFRelease(fmt);\n"
            "        }\n"
            "        if (st == noErr) {\n"
            '            fprintf(stderr, "FAIL bad_sps unexpectedly accepted\\n");\n'
            "            return 1;\n"
            "        }\n"
            "    }\n"
            "    /* 3. 128x128 H.264 parameter sets from kZizhanVpuSampleAvcC */\n"
            "    {\n"
            "        const uint8_t *ptrs[2] = {kZizhanVpuSampleAvcC + 8u, kZizhanVpuSampleAvcC + 33u};\n"
            "        const size_t sizes[2] = {22u, 5u};\n"
            "        CMVideoFormatDescriptionRef fmt = NULL;\n"
            "        const OSStatus st = CMVideoFormatDescriptionCreateFromH264ParameterSets(\n"
            "            kCFAllocatorDefault, 2u, ptrs, sizes, 4, &fmt);\n"
            "        if (st != noErr || !fmt) {\n"
            '            fprintf(stderr, "FAIL h264_128 OSStatus=%d\\n", (int)st);\n'
            "            return 1;\n"
            "        }\n"
            "        const CMVideoDimensions dim = CMVideoFormatDescriptionGetDimensions(fmt);\n"
            "        CFRelease(fmt);\n"
            "        if (dim.width != 128 || dim.height != 128) {\n"
            '            fprintf(stderr, "FAIL h264_128 dim=%dx%d\\n", (int)dim.width, (int)dim.height);\n'
            "            return 1;\n"
            "        }\n"
            "    }\n"
            "    /* 4. 128x128 HEVC parameter sets from kZizhanVpuSampleHvcC */\n"
            "    {\n"
            "        const uint8_t *ptrs[3] = {\n"
            "            kZizhanVpuSampleHvcC + 28u,\n"
            "            kZizhanVpuSampleHvcC + 57u,\n"
            "            kZizhanVpuSampleHvcC + 101u,\n"
            "        };\n"
            "        const size_t sizes[3] = {24u, 39u, 7u};\n"
            "        CMVideoFormatDescriptionRef fmt = NULL;\n"
            "        const OSStatus st = CMVideoFormatDescriptionCreateFromHEVCParameterSets(\n"
            "            kCFAllocatorDefault, 3u, ptrs, sizes, 4, NULL, &fmt);\n"
            "        if (st != noErr || !fmt) {\n"
            '            fprintf(stderr, "FAIL hevc_128 OSStatus=%d\\n", (int)st);\n'
            "            return 1;\n"
            "        }\n"
            "        const CMVideoDimensions dim = CMVideoFormatDescriptionGetDimensions(fmt);\n"
            "        CFRelease(fmt);\n"
            "        if (dim.width != 128 || dim.height != 128) {\n"
            '            fprintf(stderr, "FAIL hevc_128 dim=%dx%d\\n", (int)dim.width, (int)dim.height);\n'
            "            return 1;\n"
            "        }\n"
            "    }\n"
            "    /* 5. VPU-04: 1920x1080 H.264 & HEVC CoreMedia + VideoToolbox SW reference pixel check */\n"
            "    {\n"
            "        const uint8_t *h_ptrs[2] = {kZizhanVpu1080pAvcC + 8u, kZizhanVpu1080pAvcC + 35u};\n"
            "        const size_t h_sizes[2] = {24u, 5u};\n"
            "        CMVideoFormatDescriptionRef h_fmt = NULL;\n"
            "        OSStatus st = CMVideoFormatDescriptionCreateFromH264ParameterSets(\n"
            "            kCFAllocatorDefault, 2u, h_ptrs, h_sizes, 4, &h_fmt);\n"
            "        if (st != noErr || !h_fmt) { return 1; }\n"
            "        CMVideoDimensions hd = CMVideoFormatDescriptionGetDimensions(h_fmt);\n"
            "        if (hd.width != 1920 || hd.height != 1080) { return 1; }\n"
            "        const uint8_t *e_ptrs[3] = {\n"
            "            kZizhanVpu1080pHvcC + 28u, kZizhanVpu1080pHvcC + 57u, kZizhanVpu1080pHvcC + 103u\n"
            "        };\n"
            "        const size_t e_sizes[3] = {24u, 41u, 6u};\n"
            "        CMVideoFormatDescriptionRef e_fmt = NULL;\n"
            "        st = CMVideoFormatDescriptionCreateFromHEVCParameterSets(\n"
            "            kCFAllocatorDefault, 3u, e_ptrs, e_sizes, 4, NULL, &e_fmt);\n"
            "        if (st != noErr || !e_fmt) { return 1; }\n"
            "        CMVideoDimensions ed = CMVideoFormatDescriptionGetDimensions(e_fmt);\n"
            "        if (ed.width != 1920 || ed.height != 1080) { return 1; }\n"
            "        const void *sk[1] = {kVTVideoDecoderSpecification_EnableHardwareAcceleratedVideoDecoder};\n"
            "        const void *sv[1] = {kCFBooleanFalse};\n"
            "        CFDictionaryRef sw_spec = CFDictionaryCreate(\n"
            "            kCFAllocatorDefault, sk, sv, 1,\n"
            "            &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);\n"
            "        const int32_t pf = (int32_t)kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;\n"
            "        CFNumberRef n_pf = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &pf);\n"
            "        const void *ak[1] = {kCVPixelBufferPixelFormatTypeKey};\n"
            "        const void *av[1] = {n_pf};\n"
            "        CFDictionaryRef dest = CFDictionaryCreate(\n"
            "            kCFAllocatorDefault, ak, av, 1,\n"
            "            &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);\n"
            "        for (int is_hevc = 0; is_hevc <= 1; ++is_hevc) {\n"
            "            CMVideoFormatDescriptionRef cur_fmt = is_hevc ? e_fmt : h_fmt;\n"
            "            CmVtSwCtx cb_ctx = {is_hevc, 0u, 0u};\n"
            "            VTDecompressionOutputCallbackRecord rec = {cm_sw_cb, &cb_ctx};\n"
            "            VTDecompressionSessionRef sess = NULL;\n"
            "            if (VTDecompressionSessionCreate(\n"
            "                    kCFAllocatorDefault, cur_fmt, sw_spec, dest, &rec, &sess) != noErr) {\n"
            "                return 1;\n"
            "            }\n"
            "            for (uint32_t f = 0u; f < 8u; ++f) {\n"
            "                const ZizhanVpu1080pFrameVec *v = is_hevc\n"
            "                    ? &kZizhanVpuHevc_1080pVecs[f % 4u]\n"
            "                    : &kZizhanVpuH264_1080pVecs[f % 4u];\n"
            "                CMBlockBufferRef bb = NULL;\n"
            "                CMSampleBufferRef sb = NULL;\n"
            "                size_t sz = v->sample_bytes;\n"
            "                if (CMBlockBufferCreateWithMemoryBlock(\n"
            "                        kCFAllocatorDefault, (void *)(uintptr_t)v->sample, sz,\n"
            "                        kCFAllocatorNull, NULL, 0u, sz, 0u, &bb) != noErr) { return 1; }\n"
            "                CMSampleTimingInfo ti = {\n"
            "                    CMTimeMake(1, 30), CMTimeMake((int64_t)f * 1000LL, 30000), kCMTimeInvalid\n"
            "                };\n"
            "                if (CMSampleBufferCreateReady(\n"
            "                        kCFAllocatorDefault, bb, cur_fmt, 1, 1, &ti, 1, &sz, &sb) != noErr) {\n"
            "                    return 1;\n"
            "                }\n"
            "                if (VTDecompressionSessionDecodeFrame(\n"
            "                        sess, sb, 0u, (void *)(uintptr_t)f, NULL) != noErr) { return 1; }\n"
            "                CFRelease(sb);\n"
            "                CFRelease(bb);\n"
            "            }\n"
            "            VTDecompressionSessionWaitForAsynchronousFrames(sess);\n"
            "            VTDecompressionSessionInvalidate(sess);\n"
            "            CFRelease(sess);\n"
            "            if (cb_ctx.fail != 0u || cb_ctx.count != 8u) { return 1; }\n"
            "        }\n"
            "        /* 6. VPU-05: 1280x720 B-frame (bf=2, PTS != DTS, DoNotOutputFrame) + same-session 720p->1080p->720p SW check */\n"
            "        const uint8_t *hb_ptrs[2] = {kZizhanVpu720pBframeAvcC + 8u, kZizhanVpu720pBframeAvcC + 36u};\n"
            "        const size_t hb_sizes[2] = {25u, 6u};\n"
            "        CMVideoFormatDescriptionRef hb_fmt = NULL;\n"
            "        if (CMVideoFormatDescriptionCreateFromH264ParameterSets(\n"
            "                kCFAllocatorDefault, 2u, hb_ptrs, hb_sizes, 4, &hb_fmt) != noErr || !hb_fmt) {\n"
            "            return 1;\n"
            "        }\n"
            "        const uint8_t *eb_ptrs[3] = {\n"
            "            kZizhanVpu720pBframeHvcC + 28u, kZizhanVpu720pBframeHvcC + 57u, kZizhanVpu720pBframeHvcC + 104u\n"
            "        };\n"
            "        const size_t eb_sizes[3] = {24u, 42u, 6u};\n"
            "        CMVideoFormatDescriptionRef eb_fmt = NULL;\n"
            "        if (CMVideoFormatDescriptionCreateFromHEVCParameterSets(\n"
            "                kCFAllocatorDefault, 3u, eb_ptrs, eb_sizes, 4, NULL, &eb_fmt) != noErr || !eb_fmt) {\n"
            "            return 1;\n"
            "        }\n"
            "        for (int is_hevc = 0; is_hevc <= 1; ++is_hevc) {\n"
            "            CMVideoFormatDescriptionRef f720 = is_hevc ? eb_fmt : hb_fmt;\n"
            "            CMVideoFormatDescriptionRef f1080 = is_hevc ? e_fmt : h_fmt;\n"
            "            CmVtSwCtx bctx = {is_hevc, 0u, 0u};\n"
            "            VTDecompressionOutputCallbackRecord brec = {cm_sw_dyn_cb, &bctx};\n"
            "            VTDecompressionSessionRef bsess = NULL;\n"
            "            if (VTDecompressionSessionCreate(\n"
            "                    kCFAllocatorDefault, f720, sw_spec, dest, &brec, &bsess) != noErr) { return 1; }\n"
            "            uint32_t neq_pts_dts = 0u;\n"
            "            for (uint32_t g = 0u; g < 2u; ++g) {\n"
            "                for (uint32_t i = 0u; i < 6u; ++i) {\n"
            "                    const ZizhanVpuBframeVec *bv = is_hevc\n"
            "                        ? &kZizhanVpuHevc_720pBframeVecs[i]\n"
            "                        : &kZizhanVpuH264_720pBframeVecs[i];\n"
            "                    const int64_t pt = ((int64_t)(g * 6u + bv->pts_idx) + 1LL) * 1000LL;\n"
            "                    const int64_t dt = (int64_t)(g * 6u + bv->dts_idx) * 1000LL;\n"
            "                    if (pt != dt) { neq_pts_dts++; }\n"
            "                    CMBlockBufferRef bb = NULL;\n"
            "                    CMSampleBufferRef sb = NULL;\n"
            "                    size_t sz = bv->sample_bytes;\n"
            "                    if (CMBlockBufferCreateWithMemoryBlock(\n"
            "                            kCFAllocatorDefault, (void *)(uintptr_t)bv->sample, sz,\n"
            "                            kCFAllocatorNull, NULL, 0u, sz, 0u, &bb) != noErr) { return 1; }\n"
            "                    CMSampleTimingInfo ti = {\n"
            "                        CMTimeMake(1000, 30000), CMTimeMake(pt, 30000), CMTimeMake(dt, 30000)\n"
            "                    };\n"
            "                    if (CMSampleBufferCreateReady(\n"
            "                            kCFAllocatorDefault, bb, f720, 1, 1, &ti, 1, &sz, &sb) != noErr) { return 1; }\n"
            "                    const VTDecodeFrameFlags fl = (g == 1u && i == 2u) ? kVTDecodeFrame_DoNotOutputFrame : 0u;\n"
            "                    const uintptr_t ref = (g == 1u && i == 2u) ? 0x40000000u : 0u;\n"
            "                    if (VTDecompressionSessionDecodeFrame(bsess, sb, fl, (void *)ref, NULL) != noErr) { return 1; }\n"
            "                    CFRelease(sb);\n"
            "                    CFRelease(bb);\n"
            "                }\n"
            "            }\n"
            "            /* macOS SW codec returns -12916 on resolution change -> recreate on -12916 & verify 720p->1080p->720p */\n"
            "            for (uint32_t f = 0u; f < 4u; ++f) {\n"
            "                const ZizhanVpu1080pFrameVec *v10 = is_hevc\n"
            "                    ? &kZizhanVpuHevc_1080pVecs[f]\n"
            "                    : &kZizhanVpuH264_1080pVecs[f];\n"
            "                CMBlockBufferRef bb = NULL;\n"
            "                CMSampleBufferRef sb = NULL;\n"
            "                size_t sz = v10->sample_bytes;\n"
            "                if (CMBlockBufferCreateWithMemoryBlock(\n"
            "                        kCFAllocatorDefault, (void *)(uintptr_t)v10->sample, sz,\n"
            "                        kCFAllocatorNull, NULL, 0u, sz, 0u, &bb) != noErr) { return 1; }\n"
            "                CMSampleTimingInfo ti = {\n"
            "                    CMTimeMake(1000, 30000), CMTimeMake((20LL + (int64_t)f) * 1000LL, 30000), kCMTimeInvalid\n"
            "                };\n"
            "                if (CMSampleBufferCreateReady(\n"
            "                        kCFAllocatorDefault, bb, f1080, 1, 1, &ti, 1, &sz, &sb) != noErr) { return 1; }\n"
            "                OSStatus dst = VTDecompressionSessionDecodeFrame(\n"
            "                    bsess, sb, 0u, (void *)(uintptr_t)f, NULL);\n"
            "                if (dst == kVTFormatDescriptionChangeNotSupportedErr) {\n"
            "                    VTDecompressionSessionWaitForAsynchronousFrames(bsess);\n"
            "                    VTDecompressionSessionInvalidate(bsess);\n"
            "                    CFRelease(bsess);\n"
            "                    bsess = NULL;\n"
            "                    if (VTDecompressionSessionCreate(\n"
            "                            kCFAllocatorDefault, f1080, sw_spec, dest, &brec, &bsess) != noErr) { return 1; }\n"
            "                    dst = VTDecompressionSessionDecodeFrame(\n"
            "                        bsess, sb, 0u, (void *)(uintptr_t)f, NULL);\n"
            "                }\n"
            "                CFRelease(sb);\n"
            "                CFRelease(bb);\n"
            "                if (dst != noErr) { return 1; }\n"
            "            }\n"
            "            for (uint32_t i = 0u; i < 6u; ++i) {\n"
            "                const ZizhanVpuBframeVec *bv = is_hevc\n"
            "                    ? &kZizhanVpuHevc_720pBframeVecs[i]\n"
            "                    : &kZizhanVpuH264_720pBframeVecs[i];\n"
            "                CMBlockBufferRef bb = NULL;\n"
            "                CMSampleBufferRef sb = NULL;\n"
            "                size_t sz = bv->sample_bytes;\n"
            "                if (CMBlockBufferCreateWithMemoryBlock(\n"
            "                        kCFAllocatorDefault, (void *)(uintptr_t)bv->sample, sz,\n"
            "                        kCFAllocatorNull, NULL, 0u, sz, 0u, &bb) != noErr) { return 1; }\n"
            "                CMSampleTimingInfo ti = {\n"
            "                    CMTimeMake(1000, 30000), CMTimeMake((30LL + (int64_t)bv->pts_idx) * 1000LL, 30000), kCMTimeInvalid\n"
            "                };\n"
            "                if (CMSampleBufferCreateReady(\n"
            "                        kCFAllocatorDefault, bb, f720, 1, 1, &ti, 1, &sz, &sb) != noErr) { return 1; }\n"
            "                OSStatus dst = VTDecompressionSessionDecodeFrame(\n"
            "                    bsess, sb, 0u, (void *)(uintptr_t)(0x20000000u | bv->pts_idx), NULL);\n"
            "                if (dst == kVTFormatDescriptionChangeNotSupportedErr) {\n"
            "                    VTDecompressionSessionWaitForAsynchronousFrames(bsess);\n"
            "                    VTDecompressionSessionInvalidate(bsess);\n"
            "                    CFRelease(bsess);\n"
            "                    bsess = NULL;\n"
            "                    if (VTDecompressionSessionCreate(\n"
            "                            kCFAllocatorDefault, f720, sw_spec, dest, &brec, &bsess) != noErr) { return 1; }\n"
            "                    dst = VTDecompressionSessionDecodeFrame(\n"
            "                        bsess, sb, 0u, (void *)(uintptr_t)(0x20000000u | bv->pts_idx), NULL);\n"
            "                }\n"
            "                CFRelease(sb);\n"
            "                CFRelease(bb);\n"
            "                if (dst != noErr) { return 1; }\n"
            "            }\n"
            "            VTDecompressionSessionWaitForAsynchronousFrames(bsess);\n"
            "            VTDecompressionSessionInvalidate(bsess);\n"
            "            CFRelease(bsess);\n"
            "            if (neq_pts_dts == 0u || bctx.fail != 0u || bctx.count != 21u) { return 1; }\n"
            "        }\n"
            "        CFRelease(eb_fmt);\n"
            "        CFRelease(hb_fmt);\n"
            "        CFRelease(dest);\n"
            "        CFRelease(n_pf);\n"
            "        CFRelease(sw_spec);\n"
            "        CFRelease(e_fmt);\n"
            "        CFRelease(h_fmt);\n"
            "    }\n"
            '    puts("PASS CoreMedia parameter-set verification (3840x2160 + 128x128 + 1920x1080 VT SW)");\n'
            "    return 0;\n"
            "}\n"
        )
    subprocess.check_call(
        [
            "xcrun", "--sdk", "macosx", "clang",
            "-isysroot", mac_sdk,
            "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            f"-I{PONG_POWER_DIR}",
            "-framework", "CoreFoundation",
            "-framework", "CoreMedia",
            "-framework", "CoreVideo",
            "-framework", "VideoToolbox",
            cm_src, "-o", cm_bin,
        ]
    )
    cm_out = subprocess.check_output([cm_bin], text=True).strip()
    assert "PASS CoreMedia parameter-set verification" in cm_out, cm_out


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


def check_dpba_bplist_plistlib_and_plutil(td: str) -> None:
    """Decode zizhan_vtpv_build_dpba() output with Python plistlib (and macOS plutil) to verify IOSurfaceProperties={}."""
    dump_c = os.path.join(td, "dump_dpba_bplist.c")
    dump_bin = os.path.join(td, "dump_dpba_bplist")
    p1080 = os.path.join(td, "dpba_1080p.bplist")
    p128 = os.path.join(td, "dpba_128p.bplist")
    with open(dump_c, "w", encoding="utf-8") as fh:
        fh.write(
            '#include <assert.h>\n'
            '#include <stdio.h>\n'
            '#include "ZizhanVtPvProto.h"\n\n'
            "static void write_one(const char *path, uint32_t w, uint32_t h, uint32_t pf) {\n"
            "    uint8_t msg[4096];\n"
            "    uint8_t pls[2048];\n"
            "    const uint8_t uuid[16] = {1u, 2u, 3u, 4u};\n"
            "    const size_t n = zizhan_vtpv_build_dpba(msg, sizeof(msg), pls, sizeof(pls), uuid, w, h, pf);\n"
            "    assert(n > 0u);\n"
            "    ZizhanVtPvMessage pm;\n"
            "    assert(zizhan_vtpv_parse_message(msg, n, &pm) == 0);\n"
            "    const uint8_t *pba = NULL;\n"
            "    size_t pba_len = 0u;\n"
            "    assert(zizhan_vtpv_get_bytes(&pm, ZIZHAN_VTPV_KEY_PBA, ZIZHAN_VTPV_CC_T_PLS, &pba, &pba_len) == 0);\n"
            '    FILE *fp = fopen(path, "wb");\n'
            "    assert(fp != NULL);\n"
            "    assert(fwrite(pba, 1u, pba_len, fp) == pba_len);\n"
            "    fclose(fp);\n"
            "}\n\n"
            "int main(int argc, char **argv) {\n"
            "    assert(argc == 3);\n"
            "    write_one(argv[1], 1920u, 1080u, ZIZHAN_VPU_PIXFMT_NV12_VIDEO);\n"
            "    write_one(argv[2], 128u, 128u, ZIZHAN_VPU_PIXFMT_NV12_FULL);\n"
            "    return 0;\n"
            "}\n"
        )
    subprocess.check_call(
        [CC, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", f"-I{PONG_POWER_DIR}", dump_c, "-o", dump_bin]
    )
    subprocess.check_call([dump_bin, p1080, p128])

    plutil = shutil.which("plutil") if sys.platform == "darwin" else None
    for path, exp_w, exp_h, exp_pf, exp_ext in (
        (p1080, 1920, 1080, 0x34323076, 8),
        (p128, 128, 128, 0x34323066, None),
    ):
        with open(path, "rb") as fh:
            raw = fh.read()
        assert raw.startswith(b"bplist00"), f"Invalid bplist00 magic in {path}"
        loaded = plistlib.loads(raw)
        assert isinstance(loaded, dict), loaded
        assert loaded.get("Width") == exp_w
        assert loaded.get("Height") == exp_h
        assert loaded.get("PixelFormatType") == [exp_pf]
        assert loaded.get("BytesPerRowAlignment") == 128
        assert loaded.get("PlaneAlignment") == 4096
        assert "IOSurfaceProperties" in loaded and loaded["IOSurfaceProperties"] == {}, loaded
        assert type(loaded["IOSurfaceProperties"]) is dict
        if exp_ext is not None:
            assert loaded.get("ExtendedPixelsBottom") == exp_ext
        else:
            assert "ExtendedPixelsBottom" not in loaded
        if plutil:
            subprocess.check_call([plutil, "-lint", path], stdout=subprocess.DEVNULL)


def main() -> None:
    if not CC:
        raise RuntimeError("No C compiler found")
    with tempfile.TemporaryDirectory(prefix="zizhan-vt-pv-") as td:
        check_static_gates_parity_and_iolog_limits(td)
        check_dpba_bplist_plistlib_and_plutil(td)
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
        check_macos_coremedia_param_sets(td)
        check_macos_ios18_builds(td)
        print(out)


if __name__ == "__main__":
    main()
