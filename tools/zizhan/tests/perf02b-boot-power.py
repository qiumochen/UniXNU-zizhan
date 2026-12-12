#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Standalone host ASan/UBSan + pthread + iOS18-SDK regression suite for PERF-02B."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]

CS4K_SHARED_HEADER = r"""/* Generated test shim for reconstructed ubc_subr.c (C11) & miniamfi (C++17) */
#ifndef CS4K_MOCK_SHARED_H
#define CS4K_MOCK_SHARED_H

#include <arpa/inet.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/types.h>

#ifndef EBADEXEC
#define EBADEXEC 85
#endif
#define KERN_SUCCESS 0
#define KERN_FAILURE 5
#define KERN_NOT_FOUND 56
#define TRUE 1
#define FALSE 0
#define PAGE_SHIFT 12U
#define PAGE_SIZE (1UL << PAGE_SHIFT)
#define PAGE_MASK (PAGE_SIZE - 1UL)
#define CS_HASH_MAX_SIZE 48U
#define CS_CDHASH_LEN 20U
#define CS_VALID 0x00000001U
#define CS_SUPPORTSSCATTER 0x20100U
#define CS_SUPPORTSCODELIMIT64 0x20400U
#define IO_NOCACHE 0x0002
#define UIO_READ 0
#define UIO_SYSSPACE 2
#define Z_WAITOK 0x0001
#define Z_ZERO 0x0002
#define KMA_KOBJECT 1
#define KMA_DATA 2
#define KMA_ZERO 4
#define VM_KERN_MEMORY_SECURITY 1
#define VM_PROT_READ 1
#define LCK_SLEEP_DEFAULT 0
#define THREAD_UNINT 0
#define THREAD_NULL ((void *)0)

#ifndef MIN
#define MIN(a, b) (((a) < (b)) ? (a) : (b))
#endif
#ifndef __improbable
#define __improbable(x) (x)
#endif
#ifndef __unused
#define __unused __attribute__((unused))
#endif

static inline uint64_t zizhan_host_ntohll(uint64_t v)
{
    const uint32_t hi = ntohl((uint32_t)(v >> 32));
    const uint32_t lo = ntohl((uint32_t)(v & 0xffffffffU));
    return ((uint64_t)lo << 32) | hi;
}
#ifndef ntohll
#define ntohll(x) zizhan_host_ntohll(x)
#endif

typedef int kern_return_t;
typedef int wait_result_t;
typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef uint64_t vm_map_size_t;
typedef void *vm_map_t;
typedef void *event_t;
typedef char *caddr_t;
typedef void *thread_t;
typedef void (*thread_continue_t)(void *, wait_result_t);

typedef struct FakeVnode {
    const uint8_t *data;
    size_t size;
    uint32_t nocache_reads;
    uint32_t normal_reads;
} FakeVnode;
typedef FakeVnode *vnode_t;

typedef struct lck_grp_t {
    const char *name;
} lck_grp_t;

typedef struct lck_mtx_t {
    const lck_grp_t *grp;
    pthread_mutex_t m;
} lck_mtx_t;

#define LCK_GRP_DECLARE(var, name_str) lck_grp_t var = { name_str }
#define LCK_MTX_DECLARE(var, grp_ptr)  lck_mtx_t var = { (grp_ptr), PTHREAD_MUTEX_INITIALIZER }

typedef struct Sha256State {
    uint32_t state[8];
    uint64_t bitlen;
    uint8_t buf[64];
    size_t buflen;
} Sha256State;

union cs_hash_union {
    Sha256State sha256;
};

struct cs_hash {
    size_t cs_size;
    size_t cs_digest_size;
    void (*cs_init)(union cs_hash_union *);
    void (*cs_update)(union cs_hash_union *, const void *, size_t);
    void (*cs_final)(uint8_t *, union cs_hash_union *);
};

typedef struct CS_CodeDirectory {
    uint32_t magic;
    uint32_t length;
    uint32_t version;
    uint32_t flags;
    uint32_t hashOffset;
    uint32_t identOffset;
    uint32_t nSpecialSlots;
    uint32_t nCodeSlots;
    uint32_t codeLimit;
    uint8_t hashSize;
    uint8_t hashType;
    uint8_t platform;
    uint8_t pageSize;
    uint32_t spare2;
    uint32_t scatterOffset;
    uint32_t teamOffset;
    uint32_t spare3;
    uint64_t codeLimit64;
} CS_CodeDirectory;

typedef struct CS_GenericBlob {
    uint32_t magic;
    uint32_t length;
    char data[];
} CS_GenericBlob;

struct cs_blob {
    const CS_CodeDirectory *csb_cd;
    const struct cs_hash *csb_hashtype;
    const char *csb_mem_kaddr;
    size_t csb_mem_size;
    off_t csb_base_offset;
    uint32_t csb_hash_pageshift;
    uint32_t csb_hash_firstlevel_pageshift;
    const uint8_t *csb_native4k_hashes;
    vm_size_t csb_native4k_hashes_size;
    vm_size_t csb_native4k_hash_count;
    unsigned int mock_flags;
    uint8_t mock_cdhash[CS_CDHASH_LEN];
    const void *mock_ent_blob;
    size_t mock_ent_len;
};

#define os_atomic_load(p, ord) __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define os_atomic_store(p, v, ord) __atomic_store_n((p), (v), __ATOMIC_RELEASE)
#define os_atomic_inc(p, ord) ((void)__atomic_add_fetch((p), 1, __ATOMIC_RELAXED))
#define os_atomic_inc_orig(p, ord) __atomic_fetch_add((p), 1, __ATOMIC_RELAXED)
#define os_mul_overflow(a, b, out) __builtin_mul_overflow((a), (b), (out))
#define os_add_overflow(a, b, out) __builtin_add_overflow((a), (b), (out))

static inline bool round_page_overflow(vm_size_t in, vm_size_t *out)
{
    if (in > SIZE_MAX - PAGE_MASK) {
        return true;
    }
    *out = (in + PAGE_MASK) & ~(vm_size_t)PAGE_MASK;
    return false;
}

#ifndef __cplusplus
static inline bool zizhan_cmpxchg_u32(uint32_t *p, uint32_t exp, uint32_t des)
{
    return __atomic_compare_exchange_n(p, &exp, des, false, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
}
static inline bool zizhan_cmpxchg_i32(int *p, int exp, int des)
{
    return __atomic_compare_exchange_n(p, &exp, des, false, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
}
#define os_atomic_cmpxchg(p, e, d, ord) \
    _Generic(*(p), uint32_t: zizhan_cmpxchg_u32, int: zizhan_cmpxchg_i32)((p), (e), (d))
#endif

#ifdef __cplusplus
extern "C" {
#endif

extern vm_map_t kernel_map;
extern uint32_t processor_avail_count;
extern unsigned long cs_validate_page_bad_hash;
extern const struct cs_hash gSha256HashType;

void lck_mtx_lock(lck_mtx_t *l);
void lck_mtx_unlock(lck_mtx_t *l);
wait_result_t lck_mtx_sleep(lck_mtx_t *l, int action, event_t ev, int intr);
void thread_wakeup(event_t ev);
kern_return_t kernel_thread_start(thread_continue_t fn, void *arg, thread_t *out_thr);
void thread_deallocate(thread_t thr);
thread_t current_thread(void);
void thread_terminate(thread_t thr);
int PE_parse_boot_argn(const char *name, void *val, int sz);
void vm_map_sizes(vm_map_t map, vm_map_size_t *s, vm_map_size_t *f, vm_map_size_t *l);
kern_return_t kmem_alloc(vm_map_t map, vm_offset_t *addr, vm_size_t sz, int flags, int tag);
void kmem_free(vm_map_t map, vm_offset_t addr, vm_size_t sz);
kern_return_t mach_vm_protect(vm_map_t map, vm_offset_t addr, vm_size_t sz, int set_max, int prot);
void *kalloc_data(size_t sz, int flags);
void kfree_data(void *p, size_t sz);
int vfs_context_current(void);
int vfs_context_ucred(int ctx);
int current_proc(void);
int vn_rdwr(int rw, vnode_t vp, caddr_t base, int len, off_t offset, int seg, int ioflg, int cred, int *aresid, int p);
const uint8_t *hashes(const CS_CodeDirectory *cd, uint32_t page, size_t hash_len, const char *lower, const char *upper);

int test_invoke_cs_native4k_prepare(vnode_t vp, struct cs_blob *blob, int reset_cfg);

#ifdef __cplusplus
}
#endif

#endif
"""


def find_cc() -> str:
    env_cc = os.environ.get("CC")
    if env_cc:
        return env_cc
    for cand in ("cc", "clang", "gcc"):
        if shutil.which(cand):
            return cand
    raise RuntimeError("No C compiler found")


def find_cxx() -> str:
    env_cxx = os.environ.get("CXX")
    if env_cxx:
        return env_cxx
    for cand in ("c++", "clang++", "g++"):
        if shutil.which(cand):
            return cand
    raise RuntimeError("No C++ compiler found")


def extract_file_patch(patch_text: str, rel_path: str) -> str:
    chunks = []
    lines = patch_text.splitlines(keepends=True)
    i = 0
    target_b = f"+++ b/{rel_path}\n"
    while i < len(lines):
        if lines[i].startswith("--- ") and i + 1 < len(lines) and lines[i + 1] == target_b:
            start = i
            if start > 0 and lines[start - 1].startswith("index "):
                start -= 1
            if start > 0 and lines[start - 1].startswith("new file mode "):
                start -= 1
            if start > 0 and lines[start - 1].startswith("diff --git "):
                start -= 1
            i += 2
            while i < len(lines) and not lines[i].startswith("diff --git ") and not (
                lines[i].startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")
            ):
                i += 1
            chunks.append("".join(lines[start:i]))
        else:
            i += 1
    assert chunks, f"{rel_path} not found in patch"
    return "".join(chunks)


def split_hunks(file_patch: str) -> tuple[str, list[str]]:
    lines = file_patch.splitlines(keepends=True)
    header_end = 0
    hunk_starts = []
    for idx, line in enumerate(lines):
        if line.startswith("@@ "):
            if not hunk_starts:
                header_end = idx
            hunk_starts.append(idx)
    header = "".join(lines[:header_end])
    hunks = []
    for pos, h_idx in enumerate(hunk_starts):
        next_idx = hunk_starts[pos + 1] if pos + 1 < len(hunk_starts) else len(lines)
        hunks.append("".join(lines[h_idx:next_idx]))
    return header, hunks


def check_source_invariants() -> None:
    series = (ROOT / "patches/xnu-ipados18/series").read_text(encoding="utf-8").splitlines()
    assert "0052-zizhan-cs4k-parallel-and-amfi-cache.patch" in series

    kernel_files = [
        ROOT / "drivers/NativeUfs/RootTransportLayout.h",
        ROOT / "drivers/NativeUfs/RootCommands.h",
        ROOT / "drivers/ArmDTPlatform/ZizhanBtProbe.h",
        ROOT / "drivers/ArmCpu/PongCpuPolicy.h",
        ROOT / "drivers/PongPower/PongAdsp.cpp",
        ROOT / "drivers/PongPower/ZizhanSlpi.cpp",
        ROOT / "drivers/PongPower/ZizhanSlpiStd.h",
        ROOT / "drivers/PongPower/ZizhanSlpiSensors.h",
        ROOT / "drivers/PongAdreno/ZizhanPanelVrr.h",
        ROOT / "drivers/PongAdreno/PongAdrenoScanout.cpp",
        ROOT / "drivers/PongWifi/PongWifiNet.cpp",
    ]
    detach_zero_arg = re.compile(r"\.detach\(\s*\)")
    for kf in kernel_files:
        txt = kf.read_text(encoding="utf-8")
        assert not detach_zero_arg.search(txt), f"OSPtr .detach() forbidden in {kf}"
        assert "strstr(" not in txt, f"strstr() forbidden in -mkernel file {kf}"

    p0052 = (ROOT / "patches/xnu-ipados18/0052-zizhan-cs4k-parallel-and-amfi-cache.patch").read_text(encoding="utf-8")
    assert "strstr(" not in p0052, "strstr() forbidden in XNU patch 0052"
    assert "zizhan_cs4k_parallel" in p0052
    assert "zizhan_amfi_cache" in p0052
    assert "pong_touch_activity_hook" in p0052

    vrr = (ROOT / "drivers/PongAdreno/ZizhanPanelVrr.h").read_text(encoding="utf-8")
    assert "ZIZHAN_VRR_DEFAULT_ENABLED = 0U" in vrr
    scanout = (ROOT / "drivers/PongAdreno/PongAdrenoScanout.cpp").read_text(encoding="utf-8")
    assert '"pong_vrr"' in scanout

    ufs = (ROOT / "drivers/NativeUfs/RootCommands.h").read_text(encoding="utf-8")
    assert '"zizhan_ufs_max_kib"' in ufs

    bt = (ROOT / "drivers/ArmDTPlatform/ZizhanBtProbe.h").read_text(encoding="utf-8")
    assert '"zizhan_bt_ibs_legacy"' in bt

    cpu = (ROOT / "drivers/ArmCpu/PongCpuPolicy.h").read_text(encoding="utf-8")
    assert '"zizhan_l3_fixed"' in cpu

    adsp = (ROOT / "drivers/PongPower/PongAdsp.cpp").read_text(encoding="utf-8")
    assert '"zizhan_adsp_events"' in adsp

    slpi = (ROOT / "drivers/PongPower/ZizhanSlpi.cpp").read_text(encoding="utf-8")
    assert '"zizhan_slpi_frpc_uc"' in slpi and '"zizhan_slpi_diag"' in slpi

    ui = (ROOT / "userland/ui_compat18.c").read_text(encoding="utf-8")
    assert '"zizhan_cover_fast_poll=1"' in ui and "zizhan_cam_ctl_query_fast" in ui


def reconstruct_xnu_units(td_p: Path) -> None:
    (td_p / "cs4k_mock_shared.h").write_text(CS4K_SHARED_HEADER, encoding="utf-8")
    p0001 = (ROOT / "patches/xnu-ipados18/0001-pong-darwin24.patch").read_text(encoding="utf-8")
    p0017 = (ROOT / "patches/xnu-ipados18/0017-zizhan-cs-cache-failure-stage.patch").read_text(encoding="utf-8")
    p0019 = (ROOT / "patches/xnu-ipados18/0019-zizhan-cs-cache-map-diagnostics.patch").read_text(encoding="utf-8")
    p0052 = (ROOT / "patches/xnu-ipados18/0052-zizhan-cs4k-parallel-and-amfi-cache.patch").read_text(encoding="utf-8")

    ubc_0001 = extract_file_patch(p0001, "bsd/kern/ubc_subr.c")
    ubc_lines = ["/* pad */\n"] * 5867
    capturing = False
    for line in ubc_0001.splitlines(keepends=True):
        if line.startswith("+__attribute__((used)) const uint32_t cs_native4k_hash_cache_version"):
            capturing = True
        if capturing:
            assert line.startswith("+"), f"Unexpected non-added line in cs_native4k slice: {line!r}"
            if line == "+#endif\n":
                break
            ubc_lines.append(line[1:])
    assert len(ubc_lines) > 5870, "Failed to extract cs_native4k_prepare from 0001"
    ubc_file = td_p / "bsd/kern/ubc_subr.c"
    ubc_file.parent.mkdir(parents=True, exist_ok=True)
    ubc_file.write_text("".join(ubc_lines), encoding="utf-8")

    hdr19, hunks19 = split_hunks(extract_file_patch(p0019, "bsd/kern/ubc_subr.c"))
    hdr52, hunks52 = split_hunks(extract_file_patch(p0052, "bsd/kern/ubc_subr.c"))
    for idx, step_patch in enumerate((
        extract_file_patch(p0017, "bsd/kern/ubc_subr.c"),
        hdr19 + hunks19[1],
        hdr52 + "".join(hunks52[2:]),
    )):
        pf = td_p / f"ubc_step_{idx}.patch"
        pf.write_text(step_patch, encoding="utf-8")
        subprocess.run(["patch", "-s", "--forward", "--fuzz=0", "-p1", "-d", str(td_p), "-i", str(pf)],
                       check=True, timeout=15)

    patched_ubc = "\n".join(ubc_file.read_text(encoding="utf-8").splitlines()[5867:]) + "\n"
    (td_p / "cs4k_unit.c").write_text(
        '#include "cs4k_mock_shared.h"\n'
        + patched_ubc
        + "\nint test_invoke_cs_native4k_prepare(vnode_t vp, struct cs_blob *blob, int reset_cfg) {\n"
        + "    if (reset_cfg) {\n"
        + "        cs_native4k_parallel_cfg = -1;\n"
        + "    }\n"
        + "    return cs_native4k_prepare(vp, blob);\n"
        + "}\n",
        encoding="utf-8",
    )

    for idx, step_patch in enumerate((
        extract_file_patch(p0001, "libkern/amfi/miniamfi_entitlements.cpp"),
        extract_file_patch(p0052, "libkern/amfi/miniamfi_entitlements.cpp"),
    )):
        pf = td_p / f"amfi_step_{idx}.patch"
        pf.write_text(step_patch, encoding="utf-8")
        subprocess.run(["patch", "-s", "--forward", "--fuzz=0", "-p1", "-d", str(td_p), "-i", str(pf)],
                       check=True, timeout=15)

    amfi_raw = (td_p / "libkern/amfi/miniamfi_entitlements.cpp").read_text(encoding="utf-8").splitlines(keepends=True)
    amfi_clean = [ln for ln in amfi_raw if not ln.lstrip().startswith("#include ")]
    (td_p / "reconstructed_miniamfi.inc").write_text("".join(amfi_clean), encoding="utf-8")


def main() -> None:
    check_source_invariants()
    cc = find_cc()
    cxx = find_cxx()

    with tempfile.TemporaryDirectory(prefix="zizhan-perf02b-") as td:
        td_p = Path(td)
        reconstruct_xnu_units(td_p)

        # 1. Pure C11 strict compile test of shared C/C++ driver headers
        c11_tu = td_p / "headers_c11.c"
        c11_tu.write_text(
            "#define ZIZHAN_BT_PROBE_HOST_TEST 1\n"
            "#define ZIZHAN_CPU_POLICY_HOST_TEST 1\n"
            "#include \"ZizhanBtProbe.h\"\n"
            "#include \"PongCpuPolicy.h\"\n"
            "#include \"PongDsiLease.h\"\n"
            "#include \"ZizhanPanelVrr.h\"\n"
            "int main(void) {\n"
            "    ZizhanVrrState st;\n"
            "    zizhan_vrr_init(&st, ZIZHAN_VRR_DEFAULT_ENABLED, 120U, 0ULL, 0U);\n"
            "    return (int)(st.enabled != 0U) + (int)zizhan_bt_ibs_backoff_ms(1, 1, 0, 0, 0, 1)\n"
            "           + (int)(zizhan_cpu_policy_wait_ms(0, 1) != 32U);\n"
            "}\n",
            encoding="utf-8",
        )
        c11_bin = td_p / "headers_c11"
        subprocess.run([
            cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            "-Werror=misleading-indentation",
            f"-I{ROOT / 'drivers/ArmDTPlatform'}",
            f"-I{ROOT / 'drivers/ArmCpu'}",
            f"-I{ROOT / 'drivers/PongPower'}",
            f"-I{ROOT / 'drivers/PongAdreno'}",
            str(c11_tu), "-o", str(c11_bin),
        ], check=True, timeout=30)
        subprocess.run([str(c11_bin)], check=True, timeout=10)

        # 2. Compile reconstructed ubc_subr.c slice with C11/GNU11 compiler, then link with C++17 suite
        cs4k_obj = td_p / "cs4k_unit.o"
        subprocess.run([
            cc, "-std=gnu11", "-O2", "-g", "-pthread", "-fexceptions",
            "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            f"-I{td_p}",
            "-c", str(td_p / "cs4k_unit.c"), "-o", str(cs4k_obj),
        ], check=True, timeout=30)

        cpp_bin = td_p / "perf02b-boot-power"
        subprocess.run([
            cxx, "-std=c++17", "-O2", "-g", "-pthread",
            "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            f"-I{td_p}",
            f"-I{ROOT / 'drivers/NativeUfs'}",
            f"-I{ROOT / 'drivers/ArmDTPlatform'}",
            f"-I{ROOT / 'drivers/ArmCpu'}",
            f"-I{ROOT / 'drivers/PongPower'}",
            f"-I{ROOT / 'drivers/PongAdreno'}",
            str(ROOT / "tools/zizhan/tests/perf02b-boot-power.cpp"),
            str(cs4k_obj),
            "-o", str(cpp_bin),
        ], check=True, timeout=45)
        out = subprocess.check_output(
            [str(cpp_bin)],
            env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"),
            text=True,
            timeout=45,
        ).strip()
        assert "PASS perf02b-boot-power" in out, out
        print(out)

        # 3. On macOS with iPhoneOS SDK: ARM64 -mkernel headers + libpong-ui18.dylib (-Werror)
        if os.uname().sysname == "Darwin" and shutil.which("xcrun"):
            sdk_r = subprocess.run(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
                                   capture_output=True, text=True, timeout=15)
            if sdk_r.returncode == 0:
                ios_sdk = sdk_r.stdout.strip()
                mk_tu = td_p / "mkernel_perf02b_tu.cpp"
                mk_tu.write_text(
                    "#define ZIZHAN_BT_PROBE_HOST_TEST 1\n"
                    "#define ZIZHAN_CPU_POLICY_HOST_TEST 1\n"
                    "#include \"ZizhanBtProbe.h\"\n"
                    "#include \"PongCpuPolicy.h\"\n"
                    "#include \"PongDsiLease.h\"\n"
                    "#include \"ZizhanPanelVrr.h\"\n"
                    "#include \"ZizhanSlpiStd.h\"\n"
                    "#include \"ZizhanSlpiSensors.h\"\n",
                    encoding="utf-8",
                )
                subprocess.run([
                    "xcrun", "--sdk", "iphoneos", "clang++",
                    "-target", "arm64-apple-ios18.0", "-isysroot", ios_sdk,
                    "-mkernel", "-ffreestanding", "-fno-builtin", "-fno-exceptions", "-fno-rtti",
                    "-mgeneral-regs-only", "-std=gnu++17", "-O2", "-Wall", "-Wextra", "-Werror",
                    f"-I{ROOT / 'drivers/ArmDTPlatform'}",
                    f"-I{ROOT / 'drivers/ArmCpu'}",
                    f"-I{ROOT / 'drivers/PongPower'}",
                    f"-I{ROOT / 'drivers/PongAdreno'}",
                    "-c", str(mk_tu), "-o", str(td_p / "mkernel_perf02b_tu.o"),
                ], check=True, timeout=30)

                ui_dylib = td_p / "libpong-ui18.dylib"
                subprocess.run([
                    "xcrun", "--sdk", "iphoneos", "clang",
                    "-target", "arm64-apple-ios18.0", "-isysroot", ios_sdk,
                    "-Os", "-fblocks", "-dynamiclib",
                    "-Wall", "-Wextra", "-Werror",
                    "-Wl,-no_fixup_chains",
                    "-install_name", "/pong/libpong-ui18.dylib",
                    "-framework", "CoreFoundation",
                    "-framework", "CoreGraphics",
                    "-lobjc",
                    str(ROOT / "userland/ui_compat18.c"),
                    str(ROOT / "userland/settings_compat18.c"),
                    str(ROOT / "userland/boot_snapshot18.c"),
                    str(ROOT / "userland/touch.c"),
                    "-o", str(ui_dylib),
                ], check=True, timeout=90)
                print("PASS arm64-ios18 -mkernel & libpong-ui18.dylib -Werror")


if __name__ == "__main__":
    main()
