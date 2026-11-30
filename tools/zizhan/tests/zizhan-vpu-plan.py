#!/usr/bin/env python3
"""Host ASan/UBSan + iOS 18 -mkernel test runner for ZizhanVpuPlan.h, ZizhanVpuFw.h, ZizhanVpuBringup.h & ZizhanVpuProbe.h."""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SRC = os.path.join(ROOT, "tools/zizhan/tests/zizhan-vpu-plan.c")
MDT_SRC = os.path.join(ROOT, "drivers/PongPower/QcomMdt.c")
HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuPlan.h")
FW_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuFw.h")
BRINGUP_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuBringup.h")
PROBE_HDR = os.path.join(ROOT, "drivers/PongPower/ZizhanVpuProbe.h")
PONG_POWER_DIR = os.path.join(ROOT, "drivers/PongPower")
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")


def check_probe_header_unchanged_default() -> None:
    with open(PROBE_HDR, "r", encoding="utf-8") as fh:
        txt = fh.read()
    assert "0x00142000" in txt and "0x138000" not in txt, "GCC_VIDEO_BCR comment fix missing"
    assert 'PE_parse_boot_argn("zizhan_vpu_probe", &mode, sizeof(mode))' in txt
    assert "mode != 1u" in txt, "ZizhanVpuProbe.h default read-only gate must remain untouched"
    assert "mode == 2u" in txt and "zizhan_vpu_bringup::start()" in txt
    assert "mode == 3u" in txt and "zizhan_vpu_bringup::startProbe3()" in txt


def write_kernel_stub_headers(stub_root: str) -> None:
    for sub in ("IOKit", "kern", "pexpert", "libkern/c++", "sys"):
        os.makedirs(os.path.join(stub_root, sub), exist_ok=True)

    with open(os.path.join(stub_root, "IOKit/IOLib.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <stddef.h>\n#include <stdint.h>\n"
            "typedef uint32_t IOOptionBits;\n"
            "typedef size_t IOByteCount;\n"
            "typedef int IOReturn;\n"
            "#define kIOReturnSuccess 0\n"
            'extern "C" void IOSleep(unsigned ms);\n'
            'extern "C" void IODelay(unsigned us);\n'
            'extern "C" void *IOMallocData(size_t bytes);\n'
            'extern "C" void IOFreeData(void *ptr, size_t bytes);\n'
            'extern "C" void bzero(void *ptr, size_t bytes);\n'
            'extern "C" void IOLog(const char *fmt, ...) __attribute__((format(printf, 1, 2)));\n'
        )
    with open(os.path.join(stub_root, "IOKit/IODeviceMemory.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IOLib.h>\n"
            "enum {\n"
            "    kIOMapAnywhere = 1u << 0,\n"
            "    kIOMapInhibitCache = 1u << 1,\n"
            "    kIOMapReadOnly = 1u << 2,\n"
            "    kIOMapWriteCombineCache = 1u << 3\n"
            "};\n"
            "class IOMemoryMap {\n"
            "public:\n"
            "    uintptr_t getVirtualAddress() const;\n"
            "    void release() const;\n"
            "};\n"
            "class IODeviceMemory {\n"
            "public:\n"
            "    static IODeviceMemory *withRange(uint64_t pa, size_t len);\n"
            "    IOMemoryMap *map(IOOptionBits options) const;\n"
            "    void release() const;\n"
            "};\n"
        )
    with open(os.path.join(stub_root, "IOKit/IOBufferMemoryDescriptor.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IODeviceMemory.h>\n"
            "enum {\n"
            "    kIODirectionInOut = 3u,\n"
            "    kIOMemoryPhysicallyContiguous = 1u << 4,\n"
            "    kIOMemoryMapperNone = 1u << 5\n"
            "};\n"
            "struct __zizhan_task;\n"
            "typedef struct __zizhan_task *task_t;\n"
            'extern "C" task_t kernel_task;\n'
            "class IOBufferMemoryDescriptor {\n"
            "public:\n"
            "    static IOBufferMemoryDescriptor *inTaskWithPhysicalMask(\n"
            "        task_t task, IOOptionBits options, size_t capacity, uint64_t mask);\n"
            "    static IOBufferMemoryDescriptor *inTaskWithOptions(\n"
            "        task_t task, IOOptionBits options, size_t capacity, size_t alignment);\n"
            "    IOReturn prepare();\n"
            "    IOReturn complete();\n"
            "    void *getBytesNoCopy() const;\n"
            "    size_t getLength() const;\n"
            "    uint64_t getPhysicalSegment(size_t offset, IOByteCount *length, IOOptionBits options) const;\n"
            "    void release() const;\n"
            "};\n"
        )
    with open(os.path.join(stub_root, "libkern/c++/OSData.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <stddef.h>\n#include <stdint.h>\n"
            "class OSObject {\n"
            "public:\n"
            "    virtual ~OSObject();\n"
            "    void release() const;\n"
            "};\n"
            "class OSData : public OSObject {\n"
            "public:\n"
            "    unsigned getLength() const;\n"
            "    const void *getBytesNoCopy() const;\n"
            "};\n"
            "#define OSDynamicCast(type, inst) static_cast<type *>(inst)\n"
        )
    with open(os.path.join(stub_root, "IOKit/IORegistryEntry.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <libkern/c++/OSData.h>\n"
            "struct IORegistryPlane;\n"
            "class IORegistryEntry : public OSObject {\n"
            "public:\n"
            "    static IORegistryEntry *fromPath(const char *path, const IORegistryPlane *plane);\n"
            "    OSObject *getProperty(const char *key) const;\n"
            "};\n"
        )
    with open(os.path.join(stub_root, "IOKit/IODeviceTreeSupport.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <IOKit/IORegistryEntry.h>\n"
            'extern "C" const IORegistryPlane *gIODTPlane;\n'
        )
    with open(os.path.join(stub_root, "kern/thread.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <stdint.h>\n"
            "typedef int wait_result_t;\n"
            "typedef int kern_return_t;\n"
            "struct __zizhan_thread;\n"
            "typedef struct __zizhan_thread *thread_t;\n"
            "typedef void (*thread_continue_t)(void *, wait_result_t);\n"
            "#define THREAD_NULL ((thread_t)nullptr)\n"
            "#define THREAD_CONTINUE_NULL ((thread_continue_t)nullptr)\n"
            "#define KERN_SUCCESS 0\n"
            'extern "C" thread_t current_thread(void);\n'
            'extern "C" void thread_set_thread_name(thread_t th, const char *name);\n'
            'extern "C" kern_return_t thread_terminate(thread_t th);\n'
            'extern "C" wait_result_t thread_block(thread_continue_t cont);\n'
            'extern "C" kern_return_t kernel_thread_start(thread_continue_t cont, void *arg, thread_t *new_th);\n'
            'extern "C" void thread_deallocate(thread_t th);\n'
        )
    with open(os.path.join(stub_root, "pexpert/pexpert.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <stddef.h>\n"
            'extern "C" int PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_arg);\n'
        )
    with open(os.path.join(stub_root, "sys/errno.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n"
            "#define ENOENT 2\n#define EIO 5\n#define EBADF 9\n#define EINVAL 22\n#define EFTYPE 79\n"
        )
    with open(os.path.join(stub_root, "sys/fcntl.h"), "w", encoding="utf-8") as fh:
        fh.write("#pragma once\n#define FREAD 0x0001\n")
    with open(os.path.join(stub_root, "sys/kauth.h"), "w", encoding="utf-8") as fh:
        fh.write("#pragma once\nstruct __zizhan_kauth_cred;\ntypedef struct __zizhan_kauth_cred *kauth_cred_t;\n")
    with open(os.path.join(stub_root, "sys/param.h"), "w", encoding="utf-8") as fh:
        fh.write("#pragma once\n#include <stddef.h>\n#include <stdint.h>\ntypedef char *caddr_t;\ntypedef int64_t off_t;\n")
    with open(os.path.join(stub_root, "sys/proc.h"), "w", encoding="utf-8") as fh:
        fh.write("#pragma once\nstruct __zizhan_proc;\ntypedef struct __zizhan_proc *proc_t;\n")
    with open(os.path.join(stub_root, "sys/systm.h"), "w", encoding="utf-8") as fh:
        fh.write('#pragma once\n#include <string.h>\n')
    with open(os.path.join(stub_root, "sys/uio.h"), "w", encoding="utf-8") as fh:
        fh.write("#pragma once\nenum uio_rw { UIO_READ = 0, UIO_WRITE = 1 };\nenum uio_seg { UIO_SYSSPACE = 2 };\n")
    with open(os.path.join(stub_root, "sys/vnode.h"), "w", encoding="utf-8") as fh:
        fh.write(
            "#pragma once\n#include <sys/param.h>\n#include <sys/kauth.h>\n#include <sys/proc.h>\n#include <sys/uio.h>\n"
            "struct __zizhan_vnode;\n"
            "typedef struct __zizhan_vnode *vnode_t;\n"
            "struct __zizhan_vfs_ctx;\n"
            "typedef struct __zizhan_vfs_ctx *vfs_context_t;\n"
            "#define NULLVP ((vnode_t)nullptr)\n"
            "#define IO_NOAUTH 0x0080\n"
            "enum vtype { VNON = 0, VREG = 1, VDIR = 2 };\n"
            "struct vnode_attr {\n"
            "    uint64_t va_supported;\n"
            "    uint64_t va_data_size;\n"
            "    enum vtype va_type;\n"
            "};\n"
            "#define VATTR_INIT(v) do { *(v) = {}; } while (0)\n"
            "#define VATTR_WANTED(v, f) do { (void)(v); } while (0)\n"
            "#define VATTR_IS_SUPPORTED(v, f) ((v)->va_supported != 0ULL)\n"
            'extern "C" vfs_context_t vfs_context_kernel(void);\n'
            'extern "C" kauth_cred_t vfs_context_ucred(vfs_context_t ctx);\n'
            'extern "C" proc_t vfs_context_proc(vfs_context_t ctx);\n'
            'extern "C" int vnode_open(const char *path, int fmode, int cmode, int flags, vnode_t *vpp, vfs_context_t ctx);\n'
            'extern "C" int vnode_getattr(vnode_t vp, struct vnode_attr *vap, vfs_context_t ctx);\n'
            'extern "C" int vnode_close(vnode_t vp, int flags, vfs_context_t ctx);\n'
            'extern "C" int vn_rdwr(enum uio_rw rw, vnode_t vp, caddr_t base, int len, off_t offset,\n'
            "                       enum uio_seg segflg, int ioflg, kauth_cred_t cred, int *aresid, proc_t p);\n"
        )
    with open(os.path.join(stub_root, "QcomRpmh.h"), "w", encoding="utf-8") as fh:
        fh.write(
            '#pragma once\n#include <stddef.h>\n#include <stdint.h>\nextern "C" {\n'
            "#define QCOM_RPMH_MAX_LEVELS 16u\n"
            "typedef struct {\n"
            "    uint32_t address;\n"
            "    uint16_t levels[QCOM_RPMH_MAX_LEVELS];\n"
            "    unsigned level_count;\n"
            "} QcomRpmhResource;\n"
            "int qcom_cmd_db_find(const uint8_t *db, size_t bytes, const char *name, QcomRpmhResource *out);\n"
            "int qcom_rpmh_level_index(const QcomRpmhResource *r, uint32_t level, uint32_t *index);\n"
            "}\n"
        )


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
        f"-I{PONG_POWER_DIR}",
    ]
    c_tu = os.path.join(td, "mkernel_check.c")
    cpp_tu = os.path.join(td, "mkernel_check.cpp")
    snippet = (
        '#include "ZizhanVpuPlan.h"\n'
        '#include "ZizhanVpuFw.h"\n'
        "int zizhan_vpu_mkernel_tu_anchor(void);\n"
        "int zizhan_vpu_mkernel_tu_anchor(void) {\n"
        "    ZizhanVpuPll0Config c = zizhan_vpu_sm8475_pll0_default();\n"
        "    return zizhan_vpu_pll0_config_valid(&c) + zizhan_vpu_fw_allow_path(\"/pong/vpu20_4v.mbn\");\n"
        "}\n"
    )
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
    for hdr in (HDR, FW_HDR):
        subprocess.check_call(["xcrun", "clang", "-std=c11", *common_flags, "-x", "c", "-fsyntax-only", hdr])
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
                hdr,
            ]
        )

    stub_dir = os.path.join(td, "kern_stubs")
    write_kernel_stub_headers(stub_dir)
    probe_tu = os.path.join(td, "mkernel_probe_check.cpp")
    with open(probe_tu, "w", encoding="utf-8") as fh:
        fh.write(
            '#include "ZizhanVpuBringup.h"\n'
            '#include "ZizhanVpuProbe.h"\n'
            "void zizhan_vpu_probe_mkernel_anchor(void);\n"
            "void zizhan_vpu_probe_mkernel_anchor(void) {\n"
            "    zizhan_vpu_probe::start();\n"
            "}\n"
        )
    # Compile under BOTH reduced CI (XNU_PONG_ADRENO_PLATFORM=0) and GPU (XNU_PONG_ADRENO_PLATFORM=1)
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
                os.path.join(td, f"probe_cpp_gpu{gpu_flag}.o"),
            ]
        )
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
                "-x",
                "c++",
                "-fsyntax-only",
                BRINGUP_HDR,
            ]
        )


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
                f"-I{PONG_POWER_DIR}",
                SRC,
                MDT_SRC,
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
