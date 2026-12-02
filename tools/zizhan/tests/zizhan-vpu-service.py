#!/usr/bin/env python3
"""Host ASan/UBSan + ffmpeg/ffprobe + iOS 18 -mkernel (GPU=0/1) + vpu-bench18 build test runner for VPU-03b-1."""
import importlib.util
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SRC = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-service.c")
PONG_POWER_DIR = os.path.join(ROOT, "drivers/PongPower")
SMMU_DIR = os.path.join(ROOT, "drivers/PongAdreno/ArmSmmu4K")
USERLAND_DIR = os.path.join(ROOT, "userland")
BENCH_SRC = os.path.join(USERLAND_DIR, "vpu_bench18.c")
PROBE_HDR = os.path.join(PONG_POWER_DIR, "ZizhanVpuProbe.h")
SVC_CPP = os.path.join(PONG_POWER_DIR, "ZizhanVpuService.cpp")
PONG_POWER_CPP = os.path.join(PONG_POWER_DIR, "PongPower.cpp")
PLAN_PY = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-plan.py")
MULTI_HDR = os.path.join(PONG_POWER_DIR, "ZizhanVpuMultiPlan.h")
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")


def check_static_gates_and_iolog_limits() -> None:
    with open(PROBE_HDR, "r", encoding="utf-8") as fh:
        probe_txt = fh.read()
    assert 'if (!PE_parse_boot_argn("zizhan_vpu_probe", &mode, sizeof(mode))) {\n    return;\n  }' in probe_txt
    assert "mode == 2u" in probe_txt and "mode == 3u" in probe_txt and "mode != 1u" in probe_txt

    with open(SVC_CPP, "r", encoding="utf-8") as fh:
        svc_txt = fh.read()
    assert (
        'const int hasSvc = PE_parse_boot_argn("zizhan_vpu_service", &svcArg, sizeof(svcArg)) ? 1 : 0;\n'
        '    const int hasProbe = PE_parse_boot_argn("zizhan_vpu_probe", &probeArg, sizeof(probeArg)) ? 1 : 0;\n'
        "    if (zizhan_vpu_service_gate(hasSvc, svcArg, hasProbe, probeArg) == 0) {"
    ) in svc_txt
    assert 'setProperty("NativeSandboxGrantProcess", ZIZHAN_VPU_SANDBOX_GRANT_LIST);' in svc_txt

    with open(PONG_POWER_CPP, "r", encoding="utf-8") as fh:
        pp_txt = fh.read()
    assert '#include "ZizhanVpuService.h"' in pp_txt
    assert "zizhan_vpu_service_start();" in pp_txt

    with open(os.path.join(ROOT, "scripts/build-pong-power-native.py"), "r", encoding="utf-8") as fh:
        bp_txt = fh.read()
    assert "'ZizhanVpuService.cpp'" in bp_txt
    assert "if name=='ZizhanVpuService.cpp':obj=late_init(obj,name,'ZizhanVpuServiceStaticInit')" in bp_txt
    assert "'ArmSmmu4KLive'" in bp_txt

    logs = re.findall(r'IOLog\("(ZIZHAN_VPU_SERVICE:[^"]*)"', svc_txt)
    assert len(logs) >= 6, f"Expected ZIZHAN_VPU_SERVICE IOLog lines, found {len(logs)}"
    with open(os.path.join(PONG_POWER_DIR, "ZizhanVpuBringup.h"), "r", encoding="utf-8") as fh:
        bringup_txt = fh.read()
    bringup_logs = re.findall(r'IOLog\("(ZIZHAN_VPU_PROBE[234]:[^"]*)"', bringup_txt)
    assert len(bringup_logs) >= 15, f"Expected ZIZHAN_VPU_PROBE2/3/4 IOLog lines, found {len(bringup_logs)}"
    for fmt in [*logs, *bringup_logs]:
        expanded = fmt.replace("\\n", "\n").replace('\\"', '"')
        expanded = re.sub(r"%\.(\d+)s", lambda m: "X" * int(m.group(1)), expanded)
        expanded = expanded.replace("%s", "/pong/firmware/vpu20_4v.mbn")
        expanded = re.sub(r"%ll[xdu]", "18446744073709551615", expanded)
        expanded = re.sub(r"%l[xdu]", "4294967295", expanded)
        expanded = re.sub(r"%[xdu]", "4294967295", expanded)
        assert len(expanded) < 220, f"IOLog exceeds 220B safety limit ({len(expanded)}B): {fmt}"

    with open(BENCH_SRC, "r", encoding="utf-8") as fh:
        bench_txt = fh.read()
    assert "extern int memorystatus_control(uint32_t command, int32_t pid, uint32_t flags, void *buffer, size_t buffersize);" in bench_txt
    assert "6u /* MEMORYSTATUS_CMD_SET_JETSAM_TASK_LIMIT */" in bench_txt
    assert "raise_jetsam_limit_mb(64u, 1);" in bench_txt

    stage_sh = os.path.join(ROOT, "tools/zizhan/mac/os-snippets/vpu-bench-stage.sh")
    with open(stage_sh, "r", encoding="utf-8") as fh:
        stage_txt = fh.read()
    assert '"POSIXSpawnType": "Interactive"' in stage_txt
    assert '"JetsamProperties"' in stage_txt and '"JetsamMemoryLimit"' in stage_txt
    assert "com.apple.private.memorystatus" in stage_txt
    assert "com.apple.jetsamproperties.*.plist" in stage_txt
    py_heredoc = re.search(r"python3 - \"\$M\" <<'PY'\n(.*?)\nPY", stage_txt, flags=re.DOTALL)
    assert py_heredoc is not None, "Missing embedded LaunchDaemon plist generator in vpu-bench-stage.sh"
    with tempfile.TemporaryDirectory(prefix="zizhan-vpu-plist-") as mnt:
        ld_dir = os.path.join(mnt, "System/Library/LaunchDaemons")
        os.makedirs(ld_dir, exist_ok=True)
        os.makedirs(os.path.join(mnt, "System/Library/xpc"), exist_ok=True)
        cache_path = os.path.join(mnt, "System/Library/xpc/launchd.plist")
        with open(cache_path, "wb") as cf:
            cf.write(plistlib.dumps({"VersionNumber": 7, "LaunchDaemons": {}}, fmt=plistlib.FMT_BINARY))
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
        subprocess.check_call([sys.executable, "-c", py_heredoc.group(1), mnt])
        daemon_rel = "/System/Library/LaunchDaemons/org.unixnu.zizhan.vpu-bench18.plist"
        with open(os.path.join(mnt, daemon_rel.lstrip("/")), "rb") as pf:
            plist_job = plistlib.load(pf)
        with open(cache_path, "rb") as cf:
            cached_job = plistlib.load(cf)["LaunchDaemons"][daemon_rel]
        for entry in (plist_job, cached_job):
            assert entry.get("POSIXSpawnType") == "Interactive", entry
            jetsam = entry.get("JetsamProperties")
            assert isinstance(jetsam, dict), entry
            assert isinstance(jetsam.get("JetsamMemoryLimit"), int) and jetsam["JetsamMemoryLimit"] >= 32768, jetsam
            assert isinstance(jetsam.get("JetsamPriority"), int) and jetsam["JetsamPriority"] >= 18, jetsam
        for jp_path in jp_paths:
            assert (os.stat(jp_path).st_mode & 0o777) == 0o644
            raw_jp = open(jp_path, "rb").read()
            assert raw_jp.startswith(b"bplist"), "Expected binary plist format preserved"
            jp_loaded = plistlib.loads(raw_jp)
            ovr = jp_loaded["Version4"]["Daemon"]["Override"]
            assert ovr["Global"] == {"ActiveSoftMemoryLimit": 6, "InactiveHardMemoryLimit": 6}
            assert ovr["org.unixnu.zizhan.vpu-bench18"] == {
                "ActiveSoftMemoryLimit": 64,
                "InactiveHardMemoryLimit": 64,
                "JetsamPriority": 140,
            }, ovr


def extract_c_byte_array(txt: str, name: str) -> bytes:
    m = re.search(rf"{re.escape(name)}\[\]\s*=\s*\{{(.*?)\}};", txt, flags=re.DOTALL)
    assert m is not None, f"Array {name} not found"
    vals = [int(tok, 16) for tok in re.findall(r"0x([0-9a-fA-F]+)u?", m.group(1))]
    assert len(vals) > 0
    return bytes(vals)


def check_ffmpeg_multiframe_vectors(td: str) -> None:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        return
    with open(MULTI_HDR, "r", encoding="utf-8") as fh:
        txt = fh.read()

    aus = [extract_c_byte_array(txt, f"kZizhanVpuH264Au{i}AnnexB") for i in range(8)]
    h264_path = os.path.join(td, "multi8.h264")
    nv12_path = os.path.join(td, "multi8.nv12")
    with open(h264_path, "wb") as fh:
        fh.write(b"".join(aus))

    pr = subprocess.run(
        [ffprobe, "-v", "warning", "-show_entries", "frame=pict_type", "-of", "compact", h264_path],
        capture_output=True, text=True, check=False,
    )
    assert pr.returncode == 0 and pr.stderr.strip() == "", f"ffprobe failed: {pr.stderr}"
    lines = [ln for ln in pr.stdout.strip().splitlines() if ln.startswith("frame|")]
    assert len(lines) == 8, f"Expected 8 H.264 frames, got {len(lines)}"

    fr = subprocess.run(
        [ffmpeg, "-v", "warning", "-xerror", "-y", "-f", "h264", "-i", h264_path, "-f", "rawvideo", "-pix_fmt", "nv12", nv12_path],
        capture_output=True, text=True, check=False,
    )
    assert fr.returncode == 0 and fr.stderr.strip() == "", f"ffmpeg -xerror failed: {fr.stderr}"
    assert os.path.getsize(nv12_path) == 8 * (128 * 128 * 3 // 2)

    hevc_aus = [extract_c_byte_array(txt, f"kZizhanVpuHevcAu{i}AnnexB") for i in range(2)]
    hevc_path = os.path.join(td, "multi2.hevc")
    hevc_nv12 = os.path.join(td, "multi2_hevc.nv12")
    with open(hevc_path, "wb") as fh:
        fh.write(b"".join(hevc_aus))
    hfr = subprocess.run(
        [ffmpeg, "-v", "warning", "-xerror", "-y", "-f", "hevc", "-i", hevc_path, "-f", "rawvideo", "-pix_fmt", "nv12", hevc_nv12],
        capture_output=True, text=True, check=False,
    )
    assert hfr.returncode == 0 and hfr.stderr.strip() == "", f"HEVC ffmpeg -xerror failed: {hfr.stderr}"

    # VPU-04: Validate 1920x1080 H.264 & HEVC multi-frame vectors with ffprobe + ffmpeg -xerror
    avcc_1080 = extract_c_byte_array(txt, "kZizhanVpu1080pAvcC")
    sps_len = int.from_bytes(avcc_1080[6:8], "big")
    sps_1080 = avcc_1080[8 : 8 + sps_len]
    pps_off = 8 + sps_len + 1
    pps_len = int.from_bytes(avcc_1080[pps_off : pps_off + 2], "big")
    pps_1080 = avcc_1080[pps_off + 2 : pps_off + 2 + pps_len]
    h264_1080_stream = bytearray()
    for i in range(4):
        pkt = extract_c_byte_array(txt, f"kZizhanVpuH264_1080pAu{i}Avcc")
        if i == 0:
            h264_1080_stream += b"\x00\x00\x00\x01" + sps_1080 + b"\x00\x00\x00\x01" + pps_1080
        pos = 0
        while pos < len(pkt):
            nlen = int.from_bytes(pkt[pos : pos + 4], "big")
            h264_1080_stream += b"\x00\x00\x00\x01" + pkt[pos + 4 : pos + 4 + nlen]
            pos += 4 + nlen
    h264_1080_path = os.path.join(td, "vpu04_1080p.h264")
    h264_1080_nv12 = os.path.join(td, "vpu04_1080p_h264.nv12")
    with open(h264_1080_path, "wb") as fh:
        fh.write(h264_1080_stream)
    fr1080 = subprocess.run(
        [ffmpeg, "-v", "warning", "-xerror", "-y", "-f", "h264", "-i", h264_1080_path, "-f", "rawvideo", "-pix_fmt", "nv12", h264_1080_nv12],
        capture_output=True, text=True, check=False,
    )
    assert fr1080.returncode == 0 and fr1080.stderr.strip() == "", f"1080p H264 ffmpeg failed: {fr1080.stderr}"
    assert os.path.getsize(h264_1080_nv12) == 4 * (1920 * 1080 * 3 // 2)

    hvcc_1080 = extract_c_byte_array(txt, "kZizhanVpu1080pHvcC")
    num_arr = hvcc_1080[22]
    hpos = 23
    hevc_1080_params = bytearray()
    for _ in range(num_arr):
        cnt = int.from_bytes(hvcc_1080[hpos + 1 : hpos + 3], "big")
        hpos += 3
        for _ in range(cnt):
            nlen = int.from_bytes(hvcc_1080[hpos : hpos + 2], "big")
            hevc_1080_params += b"\x00\x00\x00\x01" + hvcc_1080[hpos + 2 : hpos + 2 + nlen]
            hpos += 2 + nlen
    hevc_1080_stream = bytearray(hevc_1080_params)
    for i in range(4):
        pkt = extract_c_byte_array(txt, f"kZizhanVpuHevc_1080pAu{i}Hvcc")
        pos = 0
        while pos < len(pkt):
            nlen = int.from_bytes(pkt[pos : pos + 4], "big")
            hevc_1080_stream += b"\x00\x00\x00\x01" + pkt[pos + 4 : pos + 4 + nlen]
            pos += 4 + nlen
    hevc_1080_path = os.path.join(td, "vpu04_1080p.hevc")
    hevc_1080_nv12 = os.path.join(td, "vpu04_1080p_hevc.nv12")
    with open(hevc_1080_path, "wb") as fh:
        fh.write(hevc_1080_stream)
    efr1080 = subprocess.run(
        [ffmpeg, "-v", "warning", "-xerror", "-y", "-f", "hevc", "-i", hevc_1080_path, "-f", "rawvideo", "-pix_fmt", "nv12", hevc_1080_nv12],
        capture_output=True, text=True, check=False,
    )
    assert efr1080.returncode == 0 and efr1080.stderr.strip() == "", f"1080p HEVC ffmpeg failed: {efr1080.stderr}"
    assert os.path.getsize(hevc_1080_nv12) == 4 * (1920 * 1080 * 3 // 2)

    # VPU-05: Validate 1280x720 B-frame (bf=2) H.264 & HEVC vectors with ffprobe (B-frames present) + ffmpeg -xerror
    with open(os.path.join(PONG_POWER_DIR, "ZizhanVpuStreamVecs.h"), "r", encoding="utf-8") as sfh:
        stxt = sfh.read()
    avcc_720b = extract_c_byte_array(stxt, "kZizhanVpu720pBframeAvcC")
    bsps_len = int.from_bytes(avcc_720b[6:8], "big")
    bsps = avcc_720b[8 : 8 + bsps_len]
    bpps_off = 8 + bsps_len + 1
    bpps_len = int.from_bytes(avcc_720b[bpps_off : bpps_off + 2], "big")
    bpps = avcc_720b[bpps_off + 2 : bpps_off + 2 + bpps_len]
    h264_720b_stream = bytearray(b"\x00\x00\x00\x01" + bsps + b"\x00\x00\x00\x01" + bpps)
    for i in range(6):
        pkt = extract_c_byte_array(stxt, f"kZizhanVpu720pBframeH264Au{i}")
        pos = 0
        while pos < len(pkt):
            nlen = int.from_bytes(pkt[pos : pos + 4], "big")
            h264_720b_stream += b"\x00\x00\x00\x01" + pkt[pos + 4 : pos + 4 + nlen]
            pos += 4 + nlen
    h264_720b_path = os.path.join(td, "vpu05_720p_bf.h264")
    h264_720b_nv12 = os.path.join(td, "vpu05_720p_bf_h264.nv12")
    with open(h264_720b_path, "wb") as fh:
        fh.write(h264_720b_stream)
    bpr = subprocess.run(
        [ffprobe, "-v", "warning", "-show_entries", "frame=pict_type", "-of", "compact", h264_720b_path],
        capture_output=True, text=True, check=False,
    )
    assert bpr.returncode == 0 and bpr.stderr.strip() == "" and "pict_type=B" in bpr.stdout, bpr.stdout
    bfr = subprocess.run(
        [ffmpeg, "-v", "warning", "-xerror", "-y", "-f", "h264", "-i", h264_720b_path, "-f", "rawvideo", "-pix_fmt", "nv12", h264_720b_nv12],
        capture_output=True, text=True, check=False,
    )
    assert bfr.returncode == 0 and bfr.stderr.strip() == "", f"720p B-frame H264 ffmpeg failed: {bfr.stderr}"
    assert os.path.getsize(h264_720b_nv12) == 6 * (1280 * 720 * 3 // 2)

    hvcc_720b = extract_c_byte_array(stxt, "kZizhanVpu720pBframeHvcC")
    bnum_arr = hvcc_720b[22]
    bhpos = 23
    hevc_720b_stream = bytearray()
    for _ in range(bnum_arr):
        cnt = int.from_bytes(hvcc_720b[bhpos + 1 : bhpos + 3], "big")
        bhpos += 3
        for _ in range(cnt):
            nlen = int.from_bytes(hvcc_720b[bhpos : bhpos + 2], "big")
            hevc_720b_stream += b"\x00\x00\x00\x01" + hvcc_720b[bhpos + 2 : bhpos + 2 + nlen]
            bhpos += 2 + nlen
    for i in range(6):
        pkt = extract_c_byte_array(stxt, f"kZizhanVpu720pBframeHevcAu{i}")
        pos = 0
        while pos < len(pkt):
            nlen = int.from_bytes(pkt[pos : pos + 4], "big")
            hevc_720b_stream += b"\x00\x00\x00\x01" + pkt[pos + 4 : pos + 4 + nlen]
            pos += 4 + nlen
    hevc_720b_path = os.path.join(td, "vpu05_720p_bf.hevc")
    hevc_720b_nv12 = os.path.join(td, "vpu05_720p_bf_hevc.nv12")
    with open(hevc_720b_path, "wb") as fh:
        fh.write(hevc_720b_stream)
    ebpr = subprocess.run(
        [ffprobe, "-v", "warning", "-show_entries", "frame=pict_type", "-of", "compact", hevc_720b_path],
        capture_output=True, text=True, check=False,
    )
    assert ebpr.returncode == 0 and ebpr.stderr.strip() == "" and "pict_type=B" in ebpr.stdout, ebpr.stdout
    ebfr = subprocess.run(
        [ffmpeg, "-v", "warning", "-xerror", "-y", "-f", "hevc", "-i", hevc_720b_path, "-f", "rawvideo", "-pix_fmt", "nv12", hevc_720b_nv12],
        capture_output=True, text=True, check=False,
    )
    assert ebfr.returncode == 0 and ebfr.stderr.strip() == "", f"720p B-frame HEVC ffmpeg failed: {ebfr.stderr}"
    assert os.path.getsize(hevc_720b_nv12) == 6 * (1280 * 720 * 3 // 2)


def write_service_kernel_stubs(stub_dir: str) -> None:
    spec = importlib.util.spec_from_file_location("zizhan_vpu_plan_mod", PLAN_PY)
    assert spec and spec.loader
    plan_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan_mod)
    plan_mod.write_kernel_stub_headers(stub_dir)

    for sub in ("libkern", "mach"):
        os.makedirs(os.path.join(stub_dir, sub), exist_ok=True)

    with open(os.path.join(stub_dir, "IOKit/IOLib.h"), "a", encoding="utf-8") as fh:
        fh.write(
            "typedef uint32_t UInt32;\n"
            "typedef bool Boolean;\n"
            "typedef uint32_t mach_port_t;\n"
            "typedef uint32_t mach_port_name_t;\n"
            "typedef uint64_t mach_vm_address_t;\n"
            "typedef uint64_t mach_vm_size_t;\n"
            "#define MACH_PORT_NULL ((mach_port_t)0u)\n"
            "#define APPLE_KEXT_OVERRIDE override\n"
            "#define kIOReturnError (-536870911)\n"
            "#define kIOReturnNoMemory (-536870910)\n"
            "#define kIOReturnBadArgument (-536870906)\n"
            "#define kIOReturnUnsupported (-536870201)\n"
            "#define kIOReturnBusy (-536870187)\n"
            "#define kIOReturnTimeout (-536870186)\n"
            "#define kIOReturnNotReady (-536870184)\n"
            "#define kIOReturnNotFound (-536870160)\n"
        )
    with open(os.path.join(stub_dir, "IOKit/IODeviceMemory.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IOLib.h>\n#include <libkern/c++/OSData.h>\n"
            "enum {\n"
            "    kIOMapAnywhere = 1u << 0,\n"
            "    kIOMapInhibitCache = 1u << 1,\n"
            "    kIOMapReadOnly = 1u << 2,\n"
            "    kIOMapWriteCombineCache = 1u << 3\n"
            "};\n"
            "class IOMemoryMap : public OSObject {\n"
            "public:\n"
            "    uintptr_t getVirtualAddress() const;\n"
            "    mach_vm_address_t getAddress() const;\n"
            "};\n"
            "class IODeviceMemory : public OSObject {\n"
            "public:\n"
            "    static IODeviceMemory *withRange(uint64_t pa, size_t len);\n"
            "    IOMemoryMap *map(IOOptionBits options) const;\n"
            "};\n"
        )
    with open(os.path.join(stub_dir, "IOKit/IOBufferMemoryDescriptor.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <libkern/c++/OSData.h>\n#include <IOKit/IODeviceMemory.h>\n"
            "enum {\n"
            "    kIODirectionInOut = 3u,\n"
            "    kIOMemoryPhysicallyContiguous = 1u << 4,\n"
            "    kIOMemoryMapperNone = 1u << 5,\n"
            "    kIOMemoryKernelUserShared = 1u << 6\n"
            "};\n"
            "struct __zizhan_task;\n"
            "typedef struct __zizhan_task *task_t;\n"
            'extern "C" task_t kernel_task;\n'
            "class IOMemoryDescriptor : public OSObject {\n"
            "public:\n"
            "    size_t getLength() const;\n"
            "    uint64_t getPhysicalSegment(size_t offset, IOByteCount *length, IOOptionBits options) const;\n"
            "    IOMemoryMap *createMappingInTask(task_t intoTask, mach_vm_address_t atAddress,\n"
            "                                     IOOptionBits options, mach_vm_size_t offset = 0,\n"
            "                                     mach_vm_size_t length = 0);\n"
            "};\n"
            "class IOBufferMemoryDescriptor : public IOMemoryDescriptor {\n"
            "public:\n"
            "    static IOBufferMemoryDescriptor *inTaskWithPhysicalMask(\n"
            "        task_t task, IOOptionBits options, size_t capacity, uint64_t mask);\n"
            "    static IOBufferMemoryDescriptor *inTaskWithOptions(\n"
            "        task_t task, IOOptionBits options, size_t capacity, size_t alignment);\n"
            "    IOReturn prepare();\n"
            "    IOReturn complete();\n"
            "    void *getBytesNoCopy() const;\n"
            "};\n"
        )

    with open(os.path.join(stub_dir, "libkern/c++/OSData.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <stddef.h>\n#include <stdint.h>\n"
            "class OSMetaClass {\n"
            "public:\n"
            "    static void *preModLoad(const char *kmod);\n"
            "    static int postModLoad(void *handle);\n"
            "};\n"
            "class OSObject {\n"
            "public:\n"
            "    static const OSMetaClass *const metaClass;\n"
            "    virtual ~OSObject();\n"
            "    virtual bool init();\n"
            "    virtual void free();\n"
            "    void retain() const;\n"
            "    void release() const;\n"
            "};\n"
            "template <typename T>\n"
            "class OSPtr {\n"
            "    T *p_;\n"
            "public:\n"
            "    OSPtr(T *p = nullptr) : p_(p) {}\n"
            "    T *detach() { T *r = p_; p_ = nullptr; return r; }\n"
            "};\n"
            "class OSDictionary : public OSObject {};\n"
            "class OSData : public OSObject {\n"
            "public:\n"
            "    unsigned getLength() const;\n"
            "    const void *getBytesNoCopy() const;\n"
            "};\n"
            "#define OSDynamicCast(type, inst) static_cast<type *>(inst)\n"
            "#define OSTypeAlloc(type) (new type())\n"
            "#define OSDeclareDefaultStructors(type) \\\n"
            "public: \\\n"
            "    type(); \\\n"
            "    ~type() override;\n"
            "#define OSDefineMetaClassAndStructors(type, super) \\\n"
            "    type::type() {} \\\n"
            "    type::~type() {}\n"
        )
    with open(os.path.join(stub_dir, "IOKit/IOLocks.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n"
            "struct __zizhan_iolock;\n"
            "typedef struct __zizhan_iolock IOLock;\n"
            "struct _IOSimpleLock;\n"
            "typedef struct _IOSimpleLock IOSimpleLock;\n"
            "typedef int IOInterruptState;\n"
            'extern "C" IOLock *IOLockAlloc(void);\n'
            'extern "C" void IOLockFree(IOLock *lock);\n'
            'extern "C" void IOLockLock(IOLock *lock);\n'
            'extern "C" void IOLockUnlock(IOLock *lock);\n'
            'extern "C" IOSimpleLock *IOSimpleLockAlloc(void);\n'
            'extern "C" IOInterruptState IOSimpleLockLockDisableInterrupt(IOSimpleLock *lock);\n'
            'extern "C" void IOSimpleLockUnlockEnableInterrupt(IOSimpleLock *lock, IOInterruptState state);\n'
        )
    with open(os.path.join(stub_dir, "IOKit/IOService.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IOLib.h>\n#include <IOKit/IORegistryEntry.h>\n"
            "class IOService : public IORegistryEntry {\n"
            "public:\n"
            "    virtual bool init() override;\n"
            "    virtual bool attach(IOService *provider);\n"
            "    virtual void detach(IOService *provider);\n"
            "    virtual bool start(IOService *provider);\n"
            "    virtual void stop(IOService *provider);\n"
            "    IOService *getProvider() const;\n"
            "    bool setProperty(const char *key, const char *val);\n"
            "    void registerService();\n"
            "    void terminate();\n"
            "    static IOService *getPlatform();\n"
            "    static IOService *getResourceService();\n"
            "};\n"
        )
    with open(os.path.join(stub_dir, "IOKit/IOPlatformExpert.h"), "w", encoding="utf-8") as fh:
        fh.write("#pragma once\n#include <IOKit/IOService.h>\n")
    with open(os.path.join(stub_dir, "IOKit/IOWorkLoop.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IOLib.h>\n#include <libkern/c++/OSData.h>\n"
            "class IOEventSource : public OSObject {};\n"
            "class IOWorkLoop : public OSObject {\n"
            "public:\n"
            "    static IOWorkLoop *workLoop();\n"
            "    IOReturn addEventSource(IOEventSource *src);\n"
            "};\n"
        )
    with open(os.path.join(stub_dir, "IOKit/IOTimerEventSource.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IOWorkLoop.h>\n"
            "class IOTimerEventSource : public IOEventSource {\n"
            "public:\n"
            "    typedef void (*Action)(OSObject *owner, IOTimerEventSource *sender);\n"
            "    static IOTimerEventSource *timerEventSource(OSObject *owner, Action action);\n"
            "    IOReturn setTimeoutMS(UInt32 ms);\n"
            "    void cancelTimeout();\n"
            "};\n"
        )
    with open(os.path.join(stub_dir, "IOKit/IOUserClient.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IOService.h>\n#include <IOKit/IOBufferMemoryDescriptor.h>\n"
            "struct IOExternalMethodArguments {\n"
            "    const uint64_t *scalarInput;\n"
            "    uint32_t scalarInputCount;\n"
            "    const void *structureInput;\n"
            "    uint32_t structureInputSize;\n"
            "    uint64_t *scalarOutput;\n"
            "    uint32_t scalarOutputCount;\n"
            "    void *structureOutput;\n"
            "    uint32_t structureOutputSize;\n"
            "};\n"
            "struct IOExternalMethodDispatch;\n"
            "class IOUserClient : public IOService {\n"
            "public:\n"
            "    virtual bool initWithTask(task_t owningTask, void *securityToken, UInt32 type, OSDictionary *properties);\n"
            "    virtual IOReturn clientClose();\n"
            "    virtual IOReturn registerNotificationPort(mach_port_t port, UInt32 type, UInt32 refCon);\n"
            "    virtual IOReturn clientMemoryForType(UInt32 type, IOOptionBits *options, IOMemoryDescriptor **memory);\n"
            "    virtual IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *args,\n"
            "                                    IOExternalMethodDispatch *dispatch, OSObject *target, void *reference);\n"
            "};\n"
        )
    with open(os.path.join(stub_dir, "IOKit/IOSharedDataQueue.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IOLib.h>\n#include <IOKit/IOBufferMemoryDescriptor.h>\n"
            "class IOSharedDataQueue : public OSObject {\n"
            "public:\n"
            "    static OSPtr<IOSharedDataQueue> withCapacity(UInt32 size);\n"
            "    virtual Boolean enqueue(void *data, UInt32 dataSize);\n"
            "    virtual void setNotificationPort(mach_port_t port);\n"
            "    virtual IOMemoryDescriptor *getMemoryDescriptor();\n"
            "};\n"
        )
    with open(os.path.join(stub_dir, "MiniIOSurface.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n"
            "#include <IOKit/IOService.h>\n"
            "#include <IOKit/IOUserClient.h>\n"
            "#include <IOKit/IOBufferMemoryDescriptor.h>\n"
            "#define MINISURF_MAX_PLANES 20\n"
            "#define MINISURF_RESULT_MAX 0xc68\n"
            "#define MINISURF_AUX_OFFSET 0x400\n"
            "struct minisurf_plane {\n"
            "    uint32_t width;\n"
            "    uint32_t height;\n"
            "    uint32_t reserved08;\n"
            "    uint32_t offset;\n"
            "    uint32_t bytesPerRow;\n"
            "    uint32_t size;\n"
            "    uint16_t bytesPerElement;\n"
            "    uint8_t  elementWidth;\n"
            "    uint8_t  elementHeight;\n"
            "    uint8_t  componentCount;\n"
            "    uint8_t  addressFormat;\n"
            "    uint8_t  reserved1e[2];\n"
            "    uint8_t  componentBitDepth[4];\n"
            "    uint8_t  componentBitOffset[4];\n"
            "    uint8_t  componentName[4];\n"
            "    uint8_t  componentType[4];\n"
            "    uint8_t  componentRange[4];\n"
            "    uint8_t  reserved34[0x20];\n"
            "    uint8_t  compression;\n"
            "    uint8_t  reserved55[0x1b];\n"
            "    uint32_t extendedPixels[4];\n"
            "};\n"
            "struct minisurf_result {\n"
            "    uint64_t base;\n"
            "    uint64_t shared;\n"
            "    uint64_t aux;\n"
            "    uint32_t sid;\n"
            "    uint32_t allocSize;\n"
            "    uint32_t width;\n"
            "    uint32_t height;\n"
            "    uint32_t bytesPerRow;\n"
            "    uint32_t offset;\n"
            "    uint32_t pixelFormat;\n"
            "    uint32_t reserved34;\n"
            "    uint32_t planeCount;\n"
            "    uint32_t reserved3c;\n"
            "    uint16_t bytesPerElement;\n"
            "    uint8_t  elementWidth;\n"
            "    uint8_t  elementHeight;\n"
            "    uint32_t cacheMode;\n"
            "    uint32_t lockSeed;\n"
            "    uint8_t  subsampling;\n"
            "    uint8_t  prohibitUseCount;\n"
            "    uint16_t reserved4e;\n"
            "    uint32_t parentID;\n"
            "    uint32_t sliceCount;\n"
            "    uint64_t traceID;\n"
            "    uint64_t protectionOptions;\n"
            "};\n"
            "struct minisurf_shared {\n"
            "    uint64_t registryID;\n"
            "    uint16_t accelID;\n"
            "    uint16_t accelSubID;\n"
            "    uint32_t seed;\n"
            "    uint32_t reserved10;\n"
            "    uint8_t  tiled;\n"
            "    uint8_t  reserved15[3];\n"
            "    uint64_t useCount;\n"
            "    uint32_t valuesSeed;\n"
            "    uint32_t wiringAssertionCount;\n"
            "    uint32_t valuesSize;\n"
            "    uint8_t  pixelSizeCasting;\n"
            "    uint8_t  displayable;\n"
            "    uint8_t  sysMemOnly;\n"
            "    uint8_t  reserved2f;\n"
            "    uint8_t  attachments[0x74];\n"
            "};\n"
            "struct minisurf_aux {\n"
            "    uint64_t timestamps[5];\n"
            "    uint64_t detachModeCode;\n"
            "};\n"
            "class MiniIOSurface : public OSObject {\n"
            "    OSDeclareDefaultStructors(MiniIOSurface);\n"
            "public:\n"
            "    uint32_t sid;\n"
            "    uint32_t holders;\n"
            "    IOBufferMemoryDescriptor *memory;\n"
            "    uint8_t *kbase;\n"
            "    IOMemoryDescriptor *client;\n"
            "    IOMemoryMap *clientMap;\n"
            "    task_t clientTask;\n"
            "    mach_vm_address_t clientAddress;\n"
            "    uint64_t slotPhys;\n"
            "    uint8_t *kpixels;\n"
            "    uint32_t drawn;\n"
            "    struct minisurf_result info;\n"
            "    struct minisurf_plane planes[MINISURF_MAX_PLANES];\n"
            "    OSDictionary *values;\n"
            "    uint32_t useCount[2];\n"
            "    uint32_t purgeable;\n"
            "    bool traced;\n"
            "    virtual bool init(void) APPLE_KEXT_OVERRIDE { return OSObject::init(); }\n"
            "    virtual void free(void) APPLE_KEXT_OVERRIDE;\n"
            "    struct minisurf_shared *shared(void) const { return (struct minisurf_shared *)kbase; }\n"
            "    struct minisurf_aux *aux(void) const { return (struct minisurf_aux *)(kbase + MINISURF_AUX_OFFSET); }\n"
            "    uint8_t *pixels(void) const { return kpixels + info.offset; }\n"
            "    IOReturn replaceValues(OSDictionary *replacement);\n"
            "};\n"
            "MiniIOSurface *MiniIOSurfaceCopy(uint32_t sid);\n"
            "void MiniIOSurfaceDrop(MiniIOSurface *surface);\n"
        )
    with open(os.path.join(stub_dir, "kern/clock.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <stdint.h>\n"
            "#define kMillisecondScale 1000000u\n"
            'extern "C" uint64_t mach_absolute_time(void);\n'
            'extern "C" void absolutetime_to_nanoseconds(uint64_t abstime, uint64_t *result);\n'
        )
    with open(os.path.join(stub_dir, "kern/sched_prim.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <kern/thread.h>\n"
            "typedef void *event_t;\n"
            "#define THREAD_UNINT 2\n"
            'extern "C" wait_result_t assert_wait(event_t event, int interruptible);\n'
            'extern "C" wait_result_t assert_wait_timeout(event_t event, int interruptible, uint32_t interval, uint32_t scale_factor);\n'
            'extern "C" kern_return_t thread_wakeup(event_t x);\n'
        )
    with open(os.path.join(stub_dir, "libkern/OSKextLib.h"), "w", encoding="utf-8") as fh:
        fh.write("#pragma once\n")
    with open(os.path.join(stub_dir, "mach/kmod.h"), "w", encoding="utf-8") as fh:
        fh.write("#pragma once\ntypedef struct { const char *name; } kmod_info_t;\n")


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

    stub_dir = os.path.join(td, "kern_stubs")
    write_service_kernel_stubs(stub_dir)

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

    for hdr in ("ZizhanVpuAbi.h", "ZizhanVpuNalConvert.h", "ZizhanVpuMultiPlan.h", "ZizhanVpuServiceProto.h"):
        hdr_path = os.path.join(PONG_POWER_DIR, hdr)
        subprocess.check_call(["xcrun", "clang", "-std=c11", *kern_flags, "-x", "c", "-fsyntax-only", hdr_path])
        subprocess.check_call(
            ["xcrun", "clang++", "-std=gnu++17", "-fno-exceptions", "-fno-rtti", *kern_flags, "-x", "c++", "-fsyntax-only", hdr_path]
        )

    sleep_tu = os.path.join(td, "sleep_plan_check.c")
    with open(sleep_tu, "w", encoding="utf-8") as fh:
        fh.write(
            f'#include "{os.path.join(ROOT, "drivers/ArmDTPlatform/ZizhanSleepPlan.h")}"\n'
            "int zizhan_sleep_vpu_tu(void);\n"
            "int zizhan_sleep_vpu_tu(void) { return zizhan_autosleep_due_vpu(1, 0, 0, 0, 0, 1, 0, 5u, 4u); }\n"
        )
    subprocess.check_call(["xcrun", "clang", "-std=c11", *kern_flags, "-fsyntax-only", sleep_tu])
    subprocess.check_call(
        ["xcrun", "clang++", "-std=gnu++17", "-fno-exceptions", "-fno-rtti", *kern_flags, "-x", "c++", "-fsyntax-only", sleep_tu]
    )

    probe_bridge_tu = os.path.join(td, "probe_and_svc_hdr.cpp")
    with open(probe_bridge_tu, "w", encoding="utf-8") as fh:
        fh.write(
            '#include "ZizhanVpuProbe.h"\n'
            '#include "ZizhanVpuService.h"\n'
            "void zizhan_vpu_tu_anchor() {\n"
            "    zizhan_vpu_probe::start();\n"
            "    zizhan_vpu_service_start();\n"
            "}\n"
        )

    for gpu_flag in (0, 1):
        subprocess.check_call(
            [
                "xcrun", "clang++", "-std=gnu++17", "-fno-exceptions", "-fno-rtti",
                *kern_flags,
                f"-DXNU_PONG_ADRENO_PLATFORM={gpu_flag}",
                "-isystem", stub_dir,
                "-c", SVC_CPP,
                "-o", os.path.join(td, f"ZizhanVpuService_gpu{gpu_flag}.o"),
            ]
        )
        subprocess.check_call(
            [
                "xcrun", "clang++", "-std=gnu++17", "-fno-exceptions", "-fno-rtti",
                *kern_flags,
                f"-DXNU_PONG_ADRENO_PLATFORM={gpu_flag}",
                "-isystem", stub_dir,
                "-c", probe_bridge_tu,
                "-o", os.path.join(td, f"ZizhanVpuProbeBridge_gpu{gpu_flag}.o"),
            ]
        )

    bench_bin = os.path.join(td, "vpu-bench18")
    subprocess.check_call(
        [
            "xcrun", "--sdk", "iphoneos", "clang",
            "-target", "arm64-apple-ios18.0",
            "-isysroot", sdk,
            "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            "-Wl,-no_fixup_chains",
            f"-I{USERLAND_DIR}", f"-I{PONG_POWER_DIR}",
            "-framework", "CoreFoundation", "-framework", "IOKit",
            BENCH_SRC, "-o", bench_bin,
        ]
    )
    if shutil.which("codesign"):
        ent_plist = os.path.join(td, "vpu-bench18-ent.plist")
        with open(ent_plist, "w", encoding="utf-8") as ef:
            ef.write(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                "<plist version=\"1.0\"><dict>\n"
                "  <key>com.apple.private.memorystatus</key><true/>\n"
                "</dict></plist>\n"
            )
        subprocess.check_call(
            ["codesign", "--force", "--sign", "-", "--pagesize", "4096", "--entitlements", ent_plist, bench_bin]
        )
        subprocess.check_call(["codesign", "--verify", "--strict", bench_bin])


def main() -> None:
    if not CC:
        raise RuntimeError("No C compiler found")
    check_static_gates_and_iolog_limits()
    with tempfile.TemporaryDirectory(prefix="zizhan-vpu-service-") as td:
        check_ffmpeg_multiframe_vectors(td)
        exe = os.path.join(td, "zizhan-vpu-service")
        common_c = [
            CC, "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            f"-I{PONG_POWER_DIR}", f"-I{SMMU_DIR}",
        ]
        test_obj = os.path.join(td, "zizhan-vpu-service.o")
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
        assert "PASS zizhan-vpu-service" in out, out
        check_macos_ios18_builds(td)
        print(out)


if __name__ == "__main__":
    main()
