#!/usr/bin/env python3
"""Host regressions for Phase 3 P0 upstream GPU patches (U-01 Mesa sysctl + U-02 PongMetal/m2v)."""
import argparse
import importlib.util
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[3]


def find_cc() -> list[str]:
    for cand in ("clang", "gcc", "cc"):
        if shutil.which(cand):
            return [cand]
    raise RuntimeError("No C compiler found")


def verify_unified_diff_structure(patch_path: Path) -> str:
    text = patch_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    i = 0
    saw_hunk = False
    while i < len(lines):
        m = hunk_re.match(lines[i])
        if not m:
            i += 1
            continue
        saw_hunk = True
        exp_old = int(m.group(2) or "1")
        exp_new = int(m.group(4) or "1")
        got_old = 0
        got_new = 0
        i += 1
        while i < len(lines) and not lines[i].startswith(("diff --git ", "@@ ")):
            ln = lines[i]
            if ln.startswith("\\ No newline"):
                i += 1
                continue
            assert ln and ln[0] in (" ", "+", "-"), f"{patch_path.name}:{i + 1}: invalid diff line {ln!r}"
            if ln[0] in (" ", "-"):
                got_old += 1
            if ln[0] in (" ", "+"):
                got_new += 1
            i += 1
        assert (got_old, got_new) == (exp_old, exp_new), (
            f"{patch_path.name}: hunk count mismatch got=({got_old},{got_new}) exp=({exp_old},{exp_new})"
        )
    assert saw_hunk, f"{patch_path.name}: no unified diff hunks found"
    return text


def check_u01_mesa_sysctl() -> None:
    p01 = REPO / "patches/mesa/0001-pong-scoped-gpu-heap.patch"
    p05 = REPO / "patches/mesa/0005-zizhan-darwin-os-misc-sysctl.patch"
    turnip_py = (REPO / "scripts/build-pong-turnip.py").read_text(encoding="utf-8")

    t01 = verify_unified_diff_structure(p01)
    t05 = verify_unified_diff_structure(p05)

    assert "MIN2(tu_get_system_heap_size(device), info->va_size)" in t01
    assert " device->heap.size = MIN2(tu_get_system_heap_size(device), info->va_size);" in t05
    assert t05.count("+#if HAVE_SYSCONF && !DETECT_OS_APPLE") == 2
    assert "+#include <sys/sysctl.h>" in t05
    assert "MIN2(fallback, info->va_size)" in t05
    assert "0005-zizhan-darwin-os-misc-sysctl.patch" in turnip_py
    assert "0006-zizhan-darwin-bo-pressure-drain.patch" in turnip_py
    assert "0007-zizhan-darwin-submit-busy-retire-pop.patch" in turnip_py
    assert "HAVE_SYSCONF && !DETECT_OS_APPLE" in turnip_py

    # build-pong-turnip.py: ninja parallelism is bounded by PONG_NINJA_JOBS (<= 4) and
    # Homebrew bison / the running interpreter win over /usr/bin (system bison is 2.3).
    assert "-j6" not in turnip_py
    assert "'-j'+ninja_jobs()" in turnip_py
    spec = importlib.util.spec_from_file_location("zizhan_build_pong_turnip", REPO / "scripts/build-pong-turnip.py")
    turnip = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(turnip)
    assert turnip.ninja_jobs({}) == "4"
    assert turnip.ninja_jobs({"PONG_NINJA_JOBS": "1"}) == "1"
    assert turnip.ninja_jobs({"PONG_NINJA_JOBS": " 3 "}) == "3"
    for bad in ("", "0", "-2", "5", "6", "64", "abc", "2.5", "4x"):
        assert turnip.ninja_jobs({"PONG_NINJA_JOBS": bad}) == "4", bad
    entries = turnip.build_path_entries("/tmp/zz-tools", "/tmp/zz-venv", "/usr/bin/python3")
    assert entries[:2] == ["/tmp/zz-venv/bin", "/tmp/zz-tools"]
    assert "/usr/bin" not in entries
    for d in turnip.HOMEBREW_BISON_DIRS:
        if Path(d).is_dir():
            assert d in entries and entries.index(d) > 1
    assert "/tmp/zz-brew/bin" in turnip.build_path_entries("/tmp/zz-tools", "/tmp/zz-venv", "/tmp/zz-brew/bin/python3")
    assert len(entries) == len(set(entries))


def check_u02_m2v_and_frontend_portable() -> None:
    p11 = REPO / "patches/metal2vulkan/0011-pong-scoped-memory-pressure.patch"
    p21 = REPO / "patches/metal2vulkan/0021-zizhan-keep-two-empty-blocks.patch"
    p22 = REPO / "patches/metal2vulkan/0022-zizhan-compact-descriptor-pool.patch"
    p23 = REPO / "patches/metal2vulkan/0023-zizhan-oom-trim-retry.patch"
    bridge_py = (REPO / "scripts/build-pong-metal-bridge.py").read_text(encoding="utf-8")
    frontend_mm = (REPO / "drivers/PongMetal/NativeBridgeMetalFrontend.mm").read_text(encoding="utf-8")

    verify_unified_diff_structure(p11)
    verify_unified_diff_structure(p21)
    t22 = verify_unified_diff_structure(p22)
    t23 = verify_unified_diff_structure(p23)

    # A context line that does not exist in the upstream tree breaks `git apply` on the real
    # checkout while the synthetic reconstruction below still passes: no "// pad N" lines.
    pad_re = re.compile(r"^[ +-]\s*// pad \d+$", re.M)
    for pp in sorted((REPO / "patches/metal2vulkan").glob("*.patch")) + sorted((REPO / "patches/mesa").glob("*.patch")):
        assert not pad_re.search(pp.read_text(encoding="utf-8")), f"{pp.name}: synthetic '// pad N' line in patch"

    assert "+pub const SEMANTICS_VERSION: u32 = 1699;" in t22
    assert "+pub const SEARCH_STEPS: u32 = 14;" in t22
    assert "+pub(super) const MOST: u32 = 256;" in t22
    assert "+pub(super) const MOST_DESCRIPTORS: u64 = 1 << 14;" in t22
    assert "+pub(super) const DESCRIPTOR_POOLS: usize = 16;" in t22
    assert "+pub(super) const DESCRIPTORS: u64 = 1 << 16;" in t22
    assert "let cap_bytes = if heap_bytes <= (512 << 20) { 4 << 20 } else { BLOCK_BYTES };" in t22
    assert "0022-zizhan-compact-descriptor-pool.patch" in bridge_py
    assert "+    fn trim_empty_blocks(&mut self, device: &ash::Device) -> usize {" in t23
    assert "trimmed_retry = true;" in t23
    assert "0023-zizhan-oom-trim-retry.patch" in bridge_py

    # Verify 0023 roundtrips cleanly with --whitespace=error on reconstructed post-0022 memory.rs
    files_23: dict[str, list[str]] = {}
    cur_f = None
    for ln in t23.splitlines():
        if ln.startswith("--- a/"):
            cur_f = ln[6:]
            files_23[cur_f] = []
        elif ln.startswith("+++ b/"):
            continue
        elif ln.startswith("@@ ") and cur_f:
            start = int(re.match(r"@@ -(\d+)", ln)[1])
            while len(files_23[cur_f]) < start - 1:
                files_23[cur_f].append(f"// pad {len(files_23[cur_f])}")
        elif cur_f and ln.startswith((" ", "-")):
            files_23[cur_f].append(ln[1:])
    with tempfile.TemporaryDirectory(prefix="zizhan-m2v-0023-rt-") as td23:
        for rel, src_lines in files_23.items():
            fp = Path(td23) / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("\n".join(src_lines) + "\n", encoding="utf-8")
        for flags in (["--check", "--whitespace=error"], [], ["--reverse", "--check"], ["--reverse"]):
            subprocess.run(["git", "apply", *flags, str(p23)], cwd=td23, check=True, capture_output=True, timeout=10)

    assert "BOOL schedulingDelivered,completionDelivered;" in frontend_mm
    assert "kRenderTargetsScope=static_cast<MTLBarrierScope>(1u<<2)" in frontend_mm
    assert "leaveScheduling" in frontend_mm
    assert "- (id)architecture {" in frontend_mm
    assert "0x1000013, 0x51" in frontend_mm
    assert "- (uint64_t)recommendedMaxWorkingSetSize {" in frontend_mm
    assert "static bool deviceAnswerFallback(" in frontend_mm
    assert 'if(!deviceAnswerFallback(name,kind,&value)) {' in frontend_mm

    c_src = r"""
#include <assert.h>
#include <stdint.h>

#define MIN2(a, b) ((a) < (b) ? (a) : (b))
#define MAX2(a, b) ((a) > (b) ? (a) : (b))

static uint64_t compute_darwin_heap_size(uint64_t sys_heap, uint64_t va_size,
                                         int sysctl_ok, uint64_t hw_memsize) {
    uint64_t heap_size = MIN2(sys_heap, va_size);
    if (heap_size == 0 && va_size > 0) {
        uint64_t fallback = 4ULL * 1024ULL * 1024ULL * 1024ULL;
        if (sysctl_ok && hw_memsize > 0) {
            fallback = (hw_memsize * 3ULL) / 4ULL;
        }
        heap_size = MIN2(fallback, va_size);
    }
    return heap_size;
}

static uint64_t compute_m2v_pooled_bytes(uint64_t heap_bytes) {
    const uint64_t block_bytes = 64ULL << 20;
    const uint64_t cap_bytes = (heap_bytes <= (512ULL << 20)) ? (4ULL << 20) : block_bytes;
    const uint64_t scaled = MAX2(heap_bytes / 16ULL, 4096ULL);
    return MIN2(cap_bytes, scaled);
}

/* Phase 65 (0023-zizhan-oom-trim-retry): model Memory::allocate OOM trim-and-retry loop */
typedef struct {
    uint64_t free_iova;
    uint64_t empty_block_bytes;
    int empty_blocks;
    int make_calls;
    int force_other_err;
} MockAlloc;

static int mock_make(MockAlloc *a, uint64_t bytes) {
    a->make_calls++;
    if (a->force_other_err) { return -2; }
    if (a->free_iova >= bytes) {
        a->free_iova -= bytes;
        return 0;
    }
    return -1; /* OutOfMemory */
}

static int mock_trim(MockAlloc *a) {
    int n = a->empty_blocks;
    a->free_iova += (uint64_t)n * a->empty_block_bytes;
    a->empty_blocks = 0;
    return n;
}

static int mock_allocate_0023(MockAlloc *a, int dedicated, uint64_t block_size, uint64_t size) {
    int attempts = (dedicated || block_size == size) ? 1 : 2;
    int last_err = -1;
    for (int attempt = 0; attempt < attempts; attempt++) {
        uint64_t bytes = (attempt == 0) ? block_size : size;
        int trimmed_retry = 0;
        for (;;) {
            int rc = mock_make(a, bytes);
            if (rc == 0) { return 0; }
            if (rc == -1) {
                last_err = rc;
                int trimmed = mock_trim(a);
                if (!trimmed_retry && trimmed > 0 && (dedicated || block_size == size || attempt + 1 == attempts)) {
                    trimmed_retry = 1;
                    continue;
                }
                break;
            }
            return rc;
        }
    }
    return last_err;
}

int main(void) {
    const uint64_t ram_12g = 12ULL << 30;
    const uint64_t va_app  = 170ULL << 20;
    const uint64_t va_web  = 256ULL << 20;
    const uint64_t va_maps = 384ULL << 20;
    const uint64_t va_wgpu = 512ULL << 20;
    const uint64_t va_bb640 = 640ULL << 20;
    const uint64_t va_bb   = 2ULL << 30;

    /* U-01 heap sizing invariants */
    assert(compute_darwin_heap_size(9ULL << 30, va_app, 1, ram_12g) == va_app);
    assert(compute_darwin_heap_size(0, va_web, 1, ram_12g) == va_web);
    assert(compute_darwin_heap_size(0, va_app, 1, ram_12g) == va_app);
    assert(compute_darwin_heap_size(0, va_bb,  1, ram_12g) == va_bb);
    assert(compute_darwin_heap_size(0, va_web, 0, 0) == va_web);
    assert(compute_darwin_heap_size(0, 8ULL << 30, 0, 0) == (4ULL << 30));
    assert(compute_darwin_heap_size(0, 0, 1, ram_12g) == 0);

    /* U-02 / UAT-16 m2v slab & Set 1 handle-table capacity invariants */
    assert((1u << 14) == 16384u && 16384u > 16381u); /* > resource_ids::ID_LIMIT */
    assert(compute_m2v_pooled_bytes(va_app)   == (4ULL << 20));  /* 170 MiB app -> 4 MiB slab */
    assert(compute_m2v_pooled_bytes(va_web)   == (4ULL << 20));  /* 256 MiB client -> 4 MiB slab */
    assert(compute_m2v_pooled_bytes(va_maps)  == (4ULL << 20));  /* 384 MiB Maps -> 4 MiB slab */
    assert(compute_m2v_pooled_bytes(va_wgpu)  == (4ULL << 20));  /* 512 MiB WebKit.GPU -> 4 MiB slab */
    assert(compute_m2v_pooled_bytes(va_bb640) == (40ULL << 20)); /* 640 MiB backboardd (>512 MiB) -> BLOCK_BYTES cap (640/16 = 40 MiB) */
    assert(compute_m2v_pooled_bytes(va_bb)    == (64ULL << 20)); /* 2 GiB heap -> keeps 64 MiB BLOCK_BYTES! */
    assert(compute_m2v_pooled_bytes(32ULL << 20) == (2ULL << 20)); /* tiny heap scales down cleanly */

    /* Phase 65 (0023): dedicated 6 MiB alloc on 4 MiB slab succeeds after trimming 2x4 MiB warm blocks */
    MockAlloc a1 = { .free_iova = 2ULL << 20, .empty_block_bytes = 4ULL << 20, .empty_blocks = 2, .make_calls = 0, .force_other_err = 0 };
    assert(mock_allocate_0023(&a1, 1, 6ULL << 20, 6ULL << 20) == 0);
    assert(a1.make_calls == 2 && a1.empty_blocks == 0 && a1.free_iova == (4ULL << 20));

    /* When 0 warm blocks exist, dedicated OOM returns immediately without redundant retry */
    MockAlloc a2 = { .free_iova = 2ULL << 20, .empty_block_bytes = 4ULL << 20, .empty_blocks = 0, .make_calls = 0, .force_other_err = 0 };
    assert(mock_allocate_0023(&a2, 1, 6ULL << 20, 6ULL << 20) == -1);
    assert(a2.make_calls == 1);

    /* When warm blocks exist but total space is still insufficient, retries exactly once and returns OOM */
    MockAlloc a3 = { .free_iova = 1ULL << 20, .empty_block_bytes = 4ULL << 20, .empty_blocks = 1, .make_calls = 0, .force_other_err = 0 };
    assert(mock_allocate_0023(&a3, 1, 8ULL << 20, 8ULL << 20) == -1);
    assert(a3.make_calls == 2 && a3.empty_blocks == 0);

    /* Non-OOM Vulkan errors propagate immediately without trimming */
    MockAlloc a4 = { .free_iova = 0, .empty_block_bytes = 4ULL << 20, .empty_blocks = 2, .make_calls = 0, .force_other_err = 1 };
    assert(mock_allocate_0023(&a4, 1, 6ULL << 20, 6ULL << 20) == -2);
    assert(a4.make_calls == 1 && a4.empty_blocks == 2);
    return 0;
}
"""
    cc = find_cc()
    with tempfile.TemporaryDirectory(prefix="zizhan-p0-gpu-c-") as td:
        td_p = Path(td)
        src_p = td_p / "p0_gpu.c"
        bin_p = td_p / "p0_gpu"
        src_p.write_text(c_src, encoding="utf-8")
        subprocess.run(
            [*cc, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
             str(src_p), "-o", str(bin_p)],
            check=True,
            timeout=30,
        )
        subprocess.run(
            [str(bin_p)],
            check=True,
            env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"),
            timeout=10,
        )


def check_u02_macos_live_frontend() -> None:
    if sys.platform != "darwin" or not shutil.which("clang++"):
        return

    objcxx_harness = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <atomic>
#include <cassert>
#include <cstring>
#include <vector>
#include "bridge/NativeMetalObjects.h"

extern "C" id native_bridge_metal_open(const char *loader, const char *cache, uint64_t registryID,
                                       void (*missing)(const char *, const char *));
extern "C" size_t native_bridge_metal_telemetry(char *out, size_t size);

/* Host Task #38: the "A live=..." allocation-accounting telemetry row, absent unless accounting is on. */
struct AllocRow { bool present; unsigned long long live_k, peak_k, objs, peak_objs, refused, underflow; };
static AllocRow alloc_row(void) {
    static char tel[16384];
    native_bridge_metal_telemetry(tel, sizeof tel);
    AllocRow r = {false, 0, 0, 0, 0, 0, 0};
    const char *a = strstr(tel, "\nA live=");
    if (a != nullptr) {
        r.present = sscanf(a + 1, "A live=%lluk peak=%lluk objs=%llu/%llu ref=%llu und=%llu", &r.live_k, &r.peak_k, &r.objs,
                           &r.peak_objs, &r.refused, &r.underflow) == 6;
    }
    return r;
}

@interface NSObject (NBTestRenderBarrier)
- (void)memoryBarrierWithScope:(MTLBarrierScope)scope;
- (NSUInteger)gpuCoreCount;
- (NSUInteger)maxVertexAmplificationCount;
- (NSUInteger)maxComputeThreadgroupMemory;
- (BOOL)isLargeMRTSupported;
- (BOOL)supportsComputeCompressedTextureWrite;
- (BOOL)supportsConditionalLoadStore;
- (BOOL)supportsExtendedXR10Formats;
@end

struct NmbDevice { int dummy; };
struct NmbBuffer { std::vector<uint8_t> data; uint64_t gpu_addr; };
struct NmbHeap { uint64_t size; };
struct NmbTexture { NmbTextureDescriptor desc; uint64_t rel_level; uint64_t rel_slice; };
struct NmbLibrary { int dummy; };
struct NmbFunction { uint64_t type; };
struct NmbComputePipeline { int dummy; };
struct NmbRenderPipeline { int dummy; };
struct NmbSampler { int dummy; };
struct NmbDepthStencil { int dummy; };
struct NmbQueue { int dummy; };
struct NmbEncoder { int dummy; };
struct NmbEvent { uint64_t val; };
struct NmbFence { int dummy; };
struct NmbBinaryArchive { int dummy; };

struct NmbCommandBuffer {
    void (*on_sched)(void *) = nullptr;
    void *sched_ctx = nullptr;
    void (*on_comp)(void *) = nullptr;
    void *comp_ctx = nullptr;
    uint64_t status = 0;
};

static bool g_fail_next_commit = false;
static bool g_runtime_answers = false;
static bool g_include_unhandled = false;

struct MockAnswerSpec { const char *name; uint32_t kind; };
static const MockAnswerSpec kMockAnswers[] = {
    {"gpuCoreCount", NMB_ANSWER_COUNT},
    {"maxVertexAmplificationCount", NMB_ANSWER_COUNT},
    {"maxComputeThreadgroupMemory", NMB_ANSWER_COUNT},
    {"isLargeMRTSupported", NMB_ANSWER_FLAG},
    {"supportsComputeCompressedTextureWrite", NMB_ANSWER_FLAG},
    {"supportsConditionalLoadStore", NMB_ANSWER_FLAG},
    {"maxThreadgroupMemoryLength", NMB_ANSWER_COUNT},
    {"supportsExtendedXR10Formats", NMB_ANSWER_FLAG},
    {"zizhanUnansweredProbe", NMB_ANSWER_COUNT},
};

extern "C" {
const char *nmb_last_error(void) { return "mock error"; }
NmbDevice *nmb_device_open(const char *, const char *) { return new NmbDevice{1}; }
void nmb_device_release(NmbDevice *d) { delete d; }
size_t nmb_device_name(const NmbDevice *, char *out, size_t sz) { return (size_t)snprintf(out, sz, "MockAdreno730"); }
uint64_t nmb_device_max_buffer_length(const NmbDevice *) { return 256ULL << 20; }
bool nmb_device_work_stats(const NmbDevice *, uint64_t out[10]) { memset(out, 0, 80); return true; }
bool nmb_device_shader_cache_stats(const NmbDevice *, NmbShaderCacheStats *s) { memset(s, 0, sizeof(*s)); return true; }
size_t nmb_last_warning(char *out, size_t sz) { if (sz) { out[0] = 0; } return 0; }
bool nmb_device_max_threads_per_threadgroup(const NmbDevice *, uint64_t out[3]) { out[0] = 1024; out[1] = 1024; out[2] = 64; return true; }
const char *nmb_device_answer_selector(size_t idx, uint32_t *kind) {
    const size_t n = sizeof(kMockAnswers) / sizeof(kMockAnswers[0]) - (g_include_unhandled ? 0u : 1u);
    if (idx >= n) {
        return nullptr;
    }
    if (kind) {
        *kind = kMockAnswers[idx].kind;
    }
    return kMockAnswers[idx].name;
}
bool nmb_device_answer(const NmbDevice *, const char *sel, uint64_t, uint64_t *out) {
    if (!sel || !out) {
        return false;
    }
    if (!strcmp(sel, "maxThreadgroupMemoryLength")) {
        *out = 32768;
        return true;
    }
    if (!strcmp(sel, "supportsExtendedXR10Formats")) {
        *out = 1;
        return true;
    }
    if (g_runtime_answers) {
        if (!strcmp(sel, "gpuCoreCount")) { *out = 4; return true; }
        if (!strcmp(sel, "maxVertexAmplificationCount")) { *out = 2; return true; }
        if (!strcmp(sel, "maxComputeThreadgroupMemory")) { *out = 65536; return true; }
        if (!strcmp(sel, "isLargeMRTSupported")) { *out = 1; return true; }
        if (!strcmp(sel, "supportsComputeCompressedTextureWrite")) { *out = 1; return true; }
        if (!strcmp(sel, "supportsConditionalLoadStore")) { *out = 1; return true; }
    }
    return false;
}
size_t nmb_device_vendor_name(const NmbDevice *, char *out, size_t sz) { return (size_t)snprintf(out, sz, "Qualcomm"); }
size_t nmb_device_family_waivers(const NmbDevice *, char *out, size_t sz) { if (sz) { out[0] = 0; } return 0; }
uint64_t nmb_device_linear_bytes_per_row(const NmbDevice *, uint64_t, uint64_t w) { return w * 4; }

NmbBinaryArchive *nmb_binary_archive_new(NmbDevice *, const char *) { return new NmbBinaryArchive{1}; }
void nmb_binary_archive_release(NmbBinaryArchive *a) { delete a; }
bool nmb_binary_archive_serialize(NmbBinaryArchive *, const char *) { return true; }
bool nmb_binary_archive_add_render(NmbBinaryArchive *, const NmbRenderPipelineDescriptor *) { return true; }
bool nmb_binary_archive_add_compute(NmbBinaryArchive *, NmbFunction *) { return true; }
bool nmb_binary_archive_add_compute_descriptor(NmbBinaryArchive *, const NmbComputePipelineDescriptor *) { return true; }

NmbBuffer *nmb_buffer_new(NmbDevice *, uint64_t len, uint64_t, const void *bytes) {
    auto *b = new NmbBuffer();
    b->data.resize((size_t)(len ? len : 1), 0);
    if (bytes && len) { memcpy(b->data.data(), bytes, (size_t)len); }
    b->gpu_addr = 0x100000ULL;
    return b;
}
NmbBuffer *nmb_buffer_new_no_copy(NmbDevice *d, void *p, uint64_t l, uint64_t o) { return nmb_buffer_new(d, l, o, p); }
NmbBuffer *nmb_buffer_new_no_copy_releasing(NmbDevice *d, void *p, uint64_t l, uint64_t o, void (*)(void *, void *, uint64_t), void *) {
    return nmb_buffer_new(d, l, o, p);
}
void nmb_buffer_release(NmbBuffer *b) { delete b; }
void *nmb_buffer_contents(const NmbBuffer *b) { return const_cast<uint8_t *>(b->data.data()); }
uint64_t nmb_buffer_length(const NmbBuffer *b) { return b->data.size(); }
uint64_t nmb_buffer_gpu_address(const NmbBuffer *b) { return b->gpu_addr; }
bool nmb_buffer_make_aliasable(const NmbBuffer *) { return true; }
bool nmb_buffer_is_aliasable(const NmbBuffer *) { return false; }
uint64_t nmb_buffer_hazard_tracking_mode(const NmbBuffer *) { return 0; }
uint64_t nmb_buffer_set_purgeable_state(const NmbBuffer *, uint64_t s) { return s; }

NmbHeap *nmb_heap_new(NmbDevice *, uint64_t, uint64_t sz, uint64_t) { return new NmbHeap{sz}; }
void nmb_heap_release(NmbHeap *h) { delete h; }
uint64_t nmb_heap_size(const NmbHeap *h) { return h->size; }
uint64_t nmb_heap_used_size(const NmbHeap *) { return 0; }
uint64_t nmb_heap_allocated_size(const NmbHeap *h) { return h->size; }
uint64_t nmb_heap_max_available_size(const NmbHeap *h, uint64_t) { return h->size; }
uint64_t nmb_heap_set_purgeable_state(const NmbHeap *, uint64_t s) { return s; }
NmbBuffer *nmb_heap_new_buffer(const NmbHeap *, uint64_t l, uint64_t o, uint64_t) { return nmb_buffer_new(nullptr, l, o, nullptr); }
NmbTexture *nmb_heap_new_texture(const NmbHeap *, const NmbTextureDescriptor *d, uint64_t) { return new NmbTexture{*d, 0, 0}; }

NmbTexture *nmb_texture_new(NmbDevice *, const NmbTextureDescriptor *d) { return new NmbTexture{*d, 0, 0}; }
NmbTexture *nmb_texture_new_on_buffer(NmbBuffer *, const NmbTextureDescriptor *d, uint64_t, uint64_t, bool) { return new NmbTexture{*d, 0, 0}; }
NmbTexture *nmb_texture_new_on_surface(NmbBuffer *, const NmbTextureDescriptor *d, uint64_t, uint64_t, uint32_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, const char *) {
    return new NmbTexture{*d, 0, 0};
}
NmbTexture *nmb_texture_new_linear(NmbBuffer *, const NmbTextureDescriptor *d, uint64_t, uint64_t, uint64_t) { return new NmbTexture{*d, 0, 0}; }
NmbTexture *nmb_texture_new_view(NmbTexture *base, uint64_t fmt, uint64_t kind, const uint64_t levels[2], const uint64_t slices[2], bool whole) {
    NmbTextureDescriptor vd = base->desc;
    vd.format = fmt;
    if (!whole) {
        vd.type = kind;
        vd.levels = levels[1];
        vd.array_length = slices[1];
    }
    return new NmbTexture{vd, whole ? 0 : levels[0], whole ? 0 : slices[0]};
}
uint64_t nmb_texture_set_purgeable_state(const NmbTexture *, uint64_t s) { return s; }
bool nmb_texture_make_aliasable(const NmbTexture *) { return true; }
bool nmb_texture_is_aliasable(const NmbTexture *) { return false; }
uint64_t nmb_texture_hazard_tracking_mode(const NmbTexture *) { return 0; }
uint64_t nmb_texture_parent_relative_level(const NmbTexture *t) { return t->rel_level; }
uint64_t nmb_texture_parent_relative_slice(const NmbTexture *t) { return t->rel_slice; }
void nmb_texture_release(NmbTexture *t) { delete t; }
void nmb_texture_describe(const NmbTexture *t, NmbTextureDescriptor *out) { *out = t->desc; }
bool nmb_texture_replace(NmbTexture *, const uint64_t[6], uint64_t, uint64_t, const void *, uint64_t, uint64_t, uint64_t) { return true; }
bool nmb_texture_get_bytes(const NmbTexture *, void *, uint64_t, uint64_t, uint64_t, const uint64_t[6], uint64_t, uint64_t) { return true; }

NmbLibrary *nmb_library_new(NmbDevice *, const void *, size_t, bool) { return new NmbLibrary{1}; }
void nmb_library_release(NmbLibrary *l) { delete l; }
uint32_t nmb_library_function_count(const NmbLibrary *) { return 0; }
size_t nmb_library_function_name(const NmbLibrary *, uint32_t, char *out, size_t sz) { if (sz) { out[0] = 0; } return 0; }
NmbFunction *nmb_function_new(NmbLibrary *, const char *) { return new NmbFunction{1}; }
NmbFunction *nmb_function_new_specialized(NmbLibrary *, const char *, const NmbConstant *, uint32_t) { return new NmbFunction{1}; }
void nmb_function_release(NmbFunction *f) { delete f; }
uint64_t nmb_function_type(const NmbFunction *f) { return f->type; }

NmbComputePipeline *nmb_compute_pipeline_new(NmbDevice *, NmbFunction *) { return new NmbComputePipeline{1}; }
NmbComputePipeline *nmb_compute_pipeline_new_with_options(NmbDevice *, NmbFunction *, const NmbPipelineOptions *) { return new NmbComputePipeline{1}; }
NmbComputePipeline *nmb_compute_pipeline_new_with_descriptor(NmbDevice *, const NmbComputePipelineDescriptor *, const NmbPipelineOptions *) { return new NmbComputePipeline{1}; }
void nmb_compute_pipeline_release(NmbComputePipeline *p) { delete p; }
uint64_t nmb_compute_pipeline_max_threads(const NmbComputePipeline *) { return 256; }
uint64_t nmb_compute_pipeline_execution_width(const NmbComputePipeline *) { return 64; }

NmbRenderPipeline *nmb_render_pipeline_new(NmbDevice *, const NmbRenderPipelineDescriptor *) { return new NmbRenderPipeline{1}; }
NmbRenderPipeline *nmb_render_pipeline_new_with_options(NmbDevice *, const NmbRenderPipelineDescriptor *, const NmbPipelineOptions *) { return new NmbRenderPipeline{1}; }
void nmb_render_pipeline_release(NmbRenderPipeline *p) { delete p; }

NmbSampler *nmb_sampler_new(NmbDevice *, const NmbSamplerDescriptor *) { return new NmbSampler{1}; }
void nmb_sampler_release(NmbSampler *s) { delete s; }
NmbDepthStencil *nmb_depth_stencil_new(NmbDevice *, const NmbDepthStencilDescriptor *) { return new NmbDepthStencil{1}; }
void nmb_depth_stencil_release(NmbDepthStencil *d) { delete d; }

NmbQueue *nmb_queue_new(NmbDevice *) { return new NmbQueue{1}; }
void nmb_queue_release(NmbQueue *q) { delete q; }
NmbCommandBuffer *nmb_command_buffer_new(NmbQueue *) { return new NmbCommandBuffer(); }
void nmb_command_buffer_release(NmbCommandBuffer *cb) { delete cb; }
int nmb_command_buffer_uses_buffer(const NmbCommandBuffer *, const NmbBuffer *) { return 0; }
int nmb_command_buffer_uses_texture(const NmbCommandBuffer *, const NmbTexture *) { return 0; }
bool nmb_command_buffer_on_completed(NmbCommandBuffer *cb, void (*h)(void *), void *ctx) { cb->on_comp = h; cb->comp_ctx = ctx; return true; }
bool nmb_command_buffer_on_scheduled(NmbCommandBuffer *cb, void (*h)(void *), void *ctx) { cb->on_sched = h; cb->sched_ctx = ctx; return true; }
bool nmb_command_buffer_commit(NmbCommandBuffer *cb) {
    if (g_fail_next_commit) {
        g_fail_next_commit = false;
        cb->status = 5;
        return false;
    }
    cb->status = 4;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{
        if (cb->on_sched) { cb->on_sched(cb->sched_ctx); }
        if (cb->on_comp) { cb->on_comp(cb->comp_ctx); }
    });
    return true;
}
bool nmb_command_buffer_wait_scheduled(NmbCommandBuffer *) { return true; }
int nmb_command_buffer_wait(NmbCommandBuffer *, uint64_t) { return 0; }
uint64_t nmb_command_buffer_status(const NmbCommandBuffer *cb) { return cb->status; }
size_t nmb_command_buffer_error(const NmbCommandBuffer *, char *out, size_t sz) { return (size_t)snprintf(out, sz, "mock fail"); }
double nmb_command_buffer_gpu_time(const NmbCommandBuffer *, bool) { return 0.0; }

NmbEvent *nmb_event_new(NmbDevice *, bool) { return new NmbEvent{0}; }
void nmb_event_release(NmbEvent *e) { delete e; }
uint64_t nmb_shared_event_value(const NmbEvent *e) { return e->val; }
bool nmb_shared_event_set_value(NmbEvent *e, uint64_t v) { e->val = v; return true; }
bool nmb_shared_event_wait(NmbEvent *, uint64_t, uint64_t) { return true; }
bool nmb_shared_event_notify(NmbEvent *, uint64_t v, void (*h)(void *, uint64_t), void *c) { h(c, v); return true; }
bool nmb_command_buffer_signal_event(NmbCommandBuffer *, NmbEvent *, uint64_t) { return true; }
bool nmb_command_buffer_wait_event(NmbCommandBuffer *, NmbEvent *, uint64_t) { return true; }
NmbFence *nmb_fence_new(NmbDevice *) { return new NmbFence{1}; }
void nmb_fence_release(NmbFence *f) { delete f; }
bool nmb_encoder_update_fence(NmbEncoder *, NmbFence *, uint64_t) { return true; }
bool nmb_encoder_wait_fence(NmbEncoder *, NmbFence *, uint64_t) { return true; }

NmbEncoder *nmb_compute_encoder_new(NmbCommandBuffer *) { return new NmbEncoder{1}; }
NmbEncoder *nmb_blit_encoder_new(NmbCommandBuffer *) { return new NmbEncoder{2}; }
NmbEncoder *nmb_render_encoder_new(NmbCommandBuffer *, const NmbRenderPassDescriptor *) { return new NmbEncoder{3}; }
bool nmb_encoder_end(NmbEncoder *e) { delete e; return true; }
void nmb_encoder_discard(NmbEncoder *e) { delete e; }

bool nmb_encoder_set_buffer(NmbEncoder *, uint32_t, NmbBuffer *, uint64_t, uint32_t) { return true; }
bool nmb_encoder_set_buffer_offset(NmbEncoder *, uint32_t, uint64_t, uint32_t) { return true; }
bool nmb_encoder_set_bytes(NmbEncoder *, uint32_t, const void *, size_t, uint32_t) { return true; }
bool nmb_encoder_set_texture(NmbEncoder *, uint32_t, NmbTexture *, uint32_t) { return true; }
bool nmb_encoder_set_sampler(NmbEncoder *, uint32_t, NmbSampler *, uint32_t) { return true; }
bool nmb_compute_set_pipeline(NmbEncoder *, NmbComputePipeline *) { return true; }
bool nmb_compute_set_threadgroup_memory(NmbEncoder *, uint32_t, uint32_t) { return true; }
bool nmb_compute_dispatch(NmbEncoder *, const uint64_t[3], const uint64_t[3], bool) { return true; }
bool nmb_render_set_pipeline(NmbEncoder *, NmbRenderPipeline *) { return true; }
bool nmb_render_set_depth_stencil(NmbEncoder *, NmbDepthStencil *) { return true; }
bool nmb_render_set_viewport(NmbEncoder *, const double[6]) { return true; }
bool nmb_render_set_scissor(NmbEncoder *, const uint64_t[4]) { return true; }
bool nmb_render_set_raster(NmbEncoder *, uint64_t, uint64_t, uint64_t) { return true; }
bool nmb_render_set_stencil_reference(NmbEncoder *, uint32_t, uint32_t) { return true; }
bool nmb_render_set_blend_color(NmbEncoder *, const float[4]) { return true; }
bool nmb_render_set_depth_bias(NmbEncoder *, float, float, float) { return true; }
bool nmb_render_set_line_width(NmbEncoder *, float) { return true; }
bool nmb_render_set_visibility_mode(NmbEncoder *, uint64_t, uint64_t) { return true; }
bool nmb_render_draw(NmbEncoder *, uint64_t, uint32_t, uint32_t, uint32_t, uint32_t) { return true; }
bool nmb_render_draw_indexed(NmbEncoder *, uint64_t, uint32_t, uint64_t, NmbBuffer *, uint64_t, uint32_t, int32_t, uint32_t) { return true; }
bool nmb_blit_copy_buffer(NmbEncoder *, NmbBuffer *, uint64_t, NmbBuffer *, uint64_t, uint64_t) { return true; }
bool nmb_blit_fill_buffer(NmbEncoder *, NmbBuffer *, uint64_t, uint64_t, uint8_t) { return true; }
bool nmb_blit_copy_texture(NmbEncoder *, NmbTexture *, uint64_t, uint64_t, const uint64_t[3], const uint64_t[3], NmbTexture *, uint64_t, uint64_t, const uint64_t[3]) { return true; }
bool nmb_blit_buffer_to_texture(NmbEncoder *, NmbBuffer *, uint64_t, uint64_t, uint64_t, const uint64_t[3], NmbTexture *, uint64_t, uint64_t, const uint64_t[3]) { return true; }
bool nmb_blit_texture_to_buffer(NmbEncoder *, NmbTexture *, uint64_t, uint64_t, const uint64_t[3], const uint64_t[3], NmbBuffer *, uint64_t, uint64_t, uint64_t) { return true; }
bool nmb_blit_generate_mipmaps(NmbEncoder *, NmbTexture *) { return true; }
}

int main(void) {
    setenv("NMB_DEVICE_BASE_NSOBJECT", "1", 1);
    g_runtime_answers = getenv("TEST_RUNTIME_ANSWERS") != nullptr;
    g_include_unhandled = g_runtime_answers;
    @autoreleasepool {
        id<MTLDevice> dev = (id<MTLDevice>)native_bridge_metal_open("mock", nullptr, 1, nullptr);
        assert(dev != nil);

        /* 0. UAT-17: honest fallbacks for the 6 unanswered Apple SPI device selectors, and runtime precedence. */
        assert([dev respondsToSelector:@selector(gpuCoreCount)]);
        assert([dev respondsToSelector:@selector(maxVertexAmplificationCount)]);
        assert([dev respondsToSelector:@selector(maxComputeThreadgroupMemory)]);
        assert([dev respondsToSelector:@selector(isLargeMRTSupported)]);
        assert([dev respondsToSelector:@selector(supportsComputeCompressedTextureWrite)]);
        assert([dev respondsToSelector:@selector(supportsConditionalLoadStore)]);
        assert([dev maxThreadgroupMemoryLength] == 32768);
        assert([(id)dev supportsExtendedXR10Formats] == NO);
        if (g_runtime_answers) {
            assert([(id)dev gpuCoreCount] == 4);
            assert([(id)dev maxVertexAmplificationCount] == 2);
            assert([(id)dev maxComputeThreadgroupMemory] == 65536);
            assert([(id)dev isLargeMRTSupported] == YES);
            assert([(id)dev supportsComputeCompressedTextureWrite] == YES);
            assert([(id)dev supportsConditionalLoadStore] == YES);
            assert(![dev respondsToSelector:sel_registerName("zizhanUnansweredProbe")]);
        } else {
            assert([(id)dev gpuCoreCount] == 1);
            assert([(id)dev maxVertexAmplificationCount] == 1);
            assert([(id)dev maxComputeThreadgroupMemory] == 32768);
            assert([(id)dev isLargeMRTSupported] == NO);
            assert([(id)dev supportsComputeCompressedTextureWrite] == NO);
            assert([(id)dev supportsConditionalLoadStore] == NO);
        }

        id<MTLCommandQueue> q = [dev newCommandQueue];
        assert(q != nil);

        /* 1. Normal succeeding CB: scheduled fires once before completed */
        id<MTLCommandBuffer> cbOk = [q commandBuffer];
        std::atomic<int> okSched{0}, okComp{0}, okSeq{0}, okSchedCnt{0};
        auto *pOkSched = &okSched;
        auto *pOkComp = &okComp;
        auto *pOkSeq = &okSeq;
        auto *pOkCnt = &okSchedCnt;
        [cbOk addScheduledHandler:^(id<MTLCommandBuffer>) {
            pOkCnt->fetch_add(1);
            pOkSched->store(pOkSeq->fetch_add(1) + 1);
        }];
        [cbOk addCompletedHandler:^(id<MTLCommandBuffer>) {
            pOkComp->store(pOkSeq->fetch_add(1) + 1);
        }];
        [cbOk commit];
        [cbOk waitUntilScheduled];
        [cbOk waitUntilCompleted];
        assert(cbOk.status == MTLCommandBufferStatusCompleted);
        assert(okSchedCnt.load() == 1 && okSched.load() == 1 && okComp.load() == 2);

        /* 2. Locally refused CB (invalid blit option) MUST still run scheduled before completed! */
        id<MTLBuffer> buf = [dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                      width:4 height:4 mipmapped:NO];
        id<MTLTexture> tex = [dev newTextureWithDescriptor:td];
        id<MTLCommandBuffer> cbBad = [q commandBuffer];
        std::atomic<int> badSched{0}, badComp{0}, badSeq{0};
        auto *pBadSched = &badSched;
        auto *pBadComp = &badComp;
        auto *pBadSeq = &badSeq;
        [cbBad addScheduledHandler:^(id<MTLCommandBuffer>) {
            pBadSched->store(pBadSeq->fetch_add(1) + 1);
        }];
        [cbBad addCompletedHandler:^(id<MTLCommandBuffer>) {
            pBadComp->store(pBadSeq->fetch_add(1) + 1);
        }];
        id<MTLBlitCommandEncoder> bBad = [cbBad blitCommandEncoder];
        [bBad copyFromBuffer:buf sourceOffset:0 sourceBytesPerRow:64 sourceBytesPerImage:64
                  sourceSize:MTLSizeMake(4, 4, 1) toTexture:tex destinationSlice:0 destinationLevel:0
           destinationOrigin:MTLOriginMake(0, 0, 0) options:(MTLBlitOption)3];
        [bBad endEncoding];
        [cbBad commit];
        [cbBad waitUntilScheduled];
        [cbBad waitUntilCompleted];
        assert(cbBad.status == MTLCommandBufferStatusError);
        assert(badSched.load() == 1 && badComp.load() == 2);

        /* 3. Late handlers registered AFTER error completion MUST fire asynchronously without hanging */
        dispatch_semaphore_t lateSchedSem = dispatch_semaphore_create(0);
        dispatch_semaphore_t lateCompSem = dispatch_semaphore_create(0);
        [cbBad addScheduledHandler:^(id<MTLCommandBuffer>) { dispatch_semaphore_signal(lateSchedSem); }];
        [cbBad addCompletedHandler:^(id<MTLCommandBuffer>) { dispatch_semaphore_signal(lateCompSem); }];
        assert(dispatch_semaphore_wait(lateSchedSem, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        assert(dispatch_semaphore_wait(lateCompSem, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);

        /* 4. Runtime commit failure (nmb_command_buffer_commit == false) also delivers scheduled before completed */
        g_fail_next_commit = true;
        id<MTLCommandBuffer> cbCommitFail = [q commandBuffer];
        std::atomic<int> cfSched{0}, cfComp{0}, cfSeq{0};
        auto *pCfSched = &cfSched;
        auto *pCfComp = &cfComp;
        auto *pCfSeq = &cfSeq;
        [cbCommitFail addScheduledHandler:^(id<MTLCommandBuffer>) { pCfSched->store(pCfSeq->fetch_add(1) + 1); }];
        [cbCommitFail addCompletedHandler:^(id<MTLCommandBuffer>) { pCfComp->store(pCfSeq->fetch_add(1) + 1); }];
        [cbCommitFail commit];
        [cbCommitFail waitUntilScheduled];
        [cbCommitFail waitUntilCompleted];
        assert(cbCommitFail.status == MTLCommandBufferStatusError);
        assert(cfSched.load() == 1 && cfComp.load() == 2);

        /* 5. NBRenderEncoder memoryBarrierWithScope: accepts Buffers|Textures|RenderTargets(1<<2), refuses (1<<7) */
        MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];
        rpd.colorAttachments[0].texture = tex;
        id<MTLCommandBuffer> cbBarOk = [q commandBuffer];
        id<MTLRenderCommandEncoder> reOk = [cbBarOk renderCommandEncoderWithDescriptor:rpd];
        [(id)reOk memoryBarrierWithScope:(MTLBarrierScope)(MTLBarrierScopeBuffers | MTLBarrierScopeTextures | (1u << 2))];
        [reOk memoryBarrierWithScope:(MTLBarrierScope)(MTLBarrierScopeBuffers | MTLBarrierScopeTextures | (1u << 2))
                         afterStages:MTLRenderStageVertex
                        beforeStages:MTLRenderStageFragment];
        [reOk endEncoding];
        [cbBarOk commit];
        [cbBarOk waitUntilCompleted];
        assert(cbBarOk.status == MTLCommandBufferStatusCompleted);

        id<MTLCommandBuffer> cbBarBad = [q commandBuffer];
        id<MTLRenderCommandEncoder> reBad = [cbBarBad renderCommandEncoderWithDescriptor:rpd];
        [(id)reBad memoryBarrierWithScope:(MTLBarrierScope)(1u << 7)];
        [reBad endEncoding];
        [cbBarBad commit];
        [cbBarBad waitUntilCompleted];
        assert(cbBarBad.status == MTLCommandBufferStatusError);

        /* 6. NBTexture parentRelativeLevel & parentRelativeSlice on texture view */
        MTLTextureDescriptor *tdMip = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                         width:64 height:64 mipmapped:YES];
        tdMip.textureType = MTLTextureType2DArray;
        tdMip.arrayLength = 4;
        id<MTLTexture> texArr = [dev newTextureWithDescriptor:tdMip];
        assert(texArr != nil);
        id<MTLTexture> texView = [texArr newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                           textureType:MTLTextureType2D
                                                                levels:NSMakeRange(2, 1)
                                                                slices:NSMakeRange(3, 1)];
        assert(texView != nil);
        assert(texView.parentRelativeLevel == 2 && texView.parentRelativeSlice == 3);

        /* 7. DU-395: NBDevice -architecture returns a non-nil MTLArchitecture so MTLLoader
         * / MTLAssetUpgraderD never asserts `Target device architecture is nil`. */
        MTLArchitecture *arch = [dev architecture];
        assert(arch != nil);
        assert(arch.name != nil && [arch.name isEqualToString:@"applegpu_g9p"]);

        /* 8. Host Task #38: allocation accounting is default-off (no telemetry row, no state) and, when the
         * ZIZHAN_METAL_ALLOC_ACCOUNT=1 run switches it on, charges and gives back exactly what it counted. */
        const bool acct_on = getenv("ZIZHAN_METAL_ALLOC_ACCOUNT") != nullptr;
        const AllocRow base = alloc_row();
        assert(base.present == acct_on);
        if (acct_on) {
            assert(base.underflow == 0 && base.refused == 0);
            @autoreleasepool {
                @autoreleasepool {
                    id<MTLBuffer> b1 = [dev newBufferWithLength:(1u << 20) options:MTLResourceStorageModeShared];
                    AllocRow r = alloc_row();
                    assert(r.live_k == base.live_k + 1024 && r.objs == base.objs + 1);
                    uint8_t seed[64] = {};
                    id<MTLBuffer> b2 = [dev newBufferWithBytes:seed length:sizeof seed options:MTLResourceStorageModeShared];
                    (void)b2;
                    r = alloc_row();
                    assert(r.objs == base.objs + 2);
                    MTLTextureDescriptor *t256 = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                                    width:256 height:256 mipmapped:NO];
                    id<MTLTexture> t1 = [dev newTextureWithDescriptor:t256];
                    const AllocRow afterTex = alloc_row();
                    assert(afterTex.objs == r.objs + 1 && afterTex.live_k == r.live_k + 256); /* 256*256*4 bytes */
                    /* Views and textures over a buffer share their owner's memory: never charged again. */
                    id<MTLTexture> view = [t1 newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB];
                    id<MTLTexture> onBuf = [b1 newTextureWithDescriptor:t256 offset:0 bytesPerRow:1024];
                    assert(view != nil && onBuf != nil);
                    const AllocRow afterViews = alloc_row();
                    assert(afterViews.live_k == afterTex.live_k && afterViews.objs == afterTex.objs);
                    MTLHeapDescriptor *hd = [MTLHeapDescriptor new];
                    hd.size = 4u << 20;
                    hd.storageMode = MTLStorageModeShared;
                    id<MTLHeap> heap = [dev newHeapWithDescriptor:hd];
                    assert(heap != nil);
                    const AllocRow afterHeap = alloc_row();
                    assert(afterHeap.live_k == afterViews.live_k + 4096 && afterHeap.objs == afterViews.objs + 1);
                    /* A resource the heap places lives inside the heap's bytes. */
                    id<MTLBuffer> hb = [heap newBufferWithLength:4096 options:MTLResourceStorageModeShared];
                    assert(hb != nil && alloc_row().live_k == afterHeap.live_k);
                    hb = nil;
                    heap = nil;
                    view = nil;
                    onBuf = nil;
                    t1 = nil;
                    b2 = nil;
                    b1 = nil;
                }
                AllocRow r = alloc_row();
                assert(r.live_k == base.live_k && r.objs == base.objs && r.underflow == 0);
                assert(r.peak_k >= base.live_k + 1024 + 256 + 4096);
                /* The 32 MiB staircase: a 40 MiB buffer crosses step 1 and logs once (checked on stderr by the host). */
                @autoreleasepool {
                    id<MTLBuffer> big = [dev newBufferWithLength:(40u << 20) options:MTLResourceStorageModeShared];
                    assert(big != nil && alloc_row().live_k == base.live_k + 40960);
                }
                assert(alloc_row().live_k == base.live_k && alloc_row().underflow == 0);
            }
        }
    }
    return 0;
}
"""
    with tempfile.TemporaryDirectory(prefix="zizhan-u02-frontend-") as td:
        td_p = Path(td)
        harness_p = td_p / "u02_frontend_test.mm"
        bin_p = td_p / "u02_frontend_test"
        harness_p.write_text(objcxx_harness, encoding="utf-8")
        cmd = [
            "clang++",
            "-std=c++17",
            "-fobjc-arc",
            "-fblocks",
            "-O1",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wmisleading-indentation",
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-Wno-unknown-warning-option",
            "-Wno-c99-designator",
            "-Wno-reorder-init-list",
            "-Wno-unnecessary-virtual-specifier",
            "-Wno-deprecated-declarations",
            "-Wno-unused-function",
            f"-I{REPO / 'drivers/PongMetal'}",
            str(REPO / "drivers/PongMetal/NativeBridgeMetalFrontend.mm"),
            str(harness_p),
            "-framework", "Foundation",
            "-framework", "Metal",
            "-framework", "IOSurface",
            "-framework", "QuartzCore",
            "-framework", "CoreGraphics",
            "-o", str(bin_p),
        ]
        subprocess.run(cmd, check=True, timeout=45)
        # Default (accounting off, the shipped behaviour), then Host Task #38 accounting on,
        # then UAT-17 runtime-precedence + unhandled-selector diagnostic check.
        env_off = {k: v for k, v in os.environ.items() if k not in ("ZIZHAN_METAL_ALLOC_ACCOUNT", "TEST_RUNTIME_ANSWERS")}
        env_off["ASAN_OPTIONS"] = "detect_leaks=0"
        off = subprocess.run([str(bin_p)], check=True, timeout=15, env=env_off, capture_output=True, text=True)
        assert "ZizhanMetal alloc-account" not in off.stderr, "alloc accounting must log nothing by default"
        assert "no device answer" not in off.stderr, f"UAT-17 fallbacks must suppress startup no-device-answer noise: {off.stderr}"
        env_on = dict(env_off, ZIZHAN_METAL_ALLOC_ACCOUNT="1")
        on = subprocess.run([str(bin_p)], check=True, timeout=15, env=env_on, capture_output=True, text=True)
        assert "ZizhanMetal alloc-account: enabled (env)" in on.stderr, on.stderr[-400:]
        assert "ZizhanMetal alloc-account: step=1 " in on.stderr, "40 MiB buffer must log the first 32 MiB step"
        assert "underflow=0" in on.stderr and "underflow=1" not in on.stderr
        assert "no device answer" not in on.stderr, on.stderr[-400:]
        env_rt = dict(env_off, TEST_RUNTIME_ANSWERS="1")
        rt = subprocess.run([str(bin_p)], check=True, timeout=15, env=env_rt, capture_output=True, text=True)
        assert "native-metal: no device answer:" in rt.stderr, "unknown unanswered selector must still log diagnostic"


# ---------------------------------------------------------------- 0006 pressure drain

P0006 = "patches/mesa/0006-zizhan-darwin-bo-pressure-drain.patch"

PRESSURE_DRAIN_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>

typedef int kern_return_t;
typedef int VkResult;
enum { KERN_SUCCESS = 0, kIOReturnNoMemory = 0x2bd, kIOReturnNoResources = 0x2be, kIOReturnNoSpace = 0x2bc,
       kIOReturnBusy = 0x2d5, kIOReturnBadArgument = 0x2c2 };
enum { VK_SUCCESS = 0, VK_TIMEOUT = 2, VK_ERROR_DEVICE_LOST = -4 };
#define MESA_TRACE_FUNC() do { } while (0)

struct darwin_retire_state {
   pthread_mutex_t lock;
   unsigned head, count;
   VkResult failure;
   uint64_t enqueued, reaped, pressure_waits, pressure_drains;
};
struct tu_device { void *darwin_retire; };

static struct darwin_retire_state *g_retire;
static int g_reap_calls, g_wait_calls;
static uint64_t g_last_timeout_ns;
static VkResult g_wait_result;
static unsigned g_wait_internal_reap, g_sweep_reap;

static void do_reap(unsigned n) {
   if (n > g_retire->count) { n = g_retire->count; }
   g_retire->count -= n;
   g_retire->reaped += n;
}

static VkResult darwin_reap_locked(struct tu_device *, struct darwin_retire_state *retire) {
   /* the real sweep runs under retire->lock */
   assert(pthread_mutex_trylock(&retire->lock) == EBUSY);
   ++g_reap_calls;
   do_reap(g_sweep_reap);
   return VK_SUCCESS;
}

/* mock of the real darwin_wait_idle_for(): a successful wait re-enters darwin_collect_retired(),
 * which takes retire->lock itself - so the drain must have released it before waiting. */
static VkResult darwin_wait_idle_for(struct tu_device *, uint64_t timeout_ns) {
   assert(pthread_mutex_trylock(&g_retire->lock) == 0);
   pthread_mutex_unlock(&g_retire->lock);
   ++g_wait_calls;
   g_last_timeout_ns = timeout_ns;
   if (g_wait_result == VK_SUCCESS) {
      pthread_mutex_lock(&g_retire->lock);
      do_reap(g_wait_internal_reap);
      pthread_mutex_unlock(&g_retire->lock);
   }
   return g_wait_result;
}

//@@BLOCK@@

static void reset(unsigned count, VkResult failure, VkResult wait_result, unsigned internal, unsigned sweep) {
   g_retire->count = count; g_retire->failure = failure; g_retire->reaped = 0; g_retire->pressure_drains = 0;
   g_reap_calls = g_wait_calls = 0; g_last_timeout_ns = 0;
   g_wait_result = wait_result; g_wait_internal_reap = internal; g_sweep_reap = sweep;
}

int main(void) {
   struct darwin_retire_state st = {};
   pthread_mutex_init(&st.lock, NULL);
   g_retire = &st;
   struct tu_device dev = { &st };

   /* nothing retired: no wait, no sweep, no counter, nothing to retry for */
   reset(0, VK_SUCCESS, VK_SUCCESS, 0, 0);
   assert(!darwin_drain_for_pressure(&dev));
   assert(g_wait_calls == 0 && g_reap_calls == 0 && st.pressure_drains == 0);

   /* a failed (device-lost) queue is never waited on */
   reset(4, VK_ERROR_DEVICE_LOST, VK_SUCCESS, 4, 4);
   assert(!darwin_drain_for_pressure(&dev));
   assert(g_wait_calls == 0 && g_reap_calls == 0 && st.pressure_drains == 0 && st.count == 4);

   /* retired BOs complete during the bounded wait and the sweep reclaims them */
   reset(3, VK_SUCCESS, VK_SUCCESS, 0, 3);
   assert(darwin_drain_for_pressure(&dev));
   assert(g_wait_calls == 1 && g_reap_calls == 1 && st.pressure_drains == 1 && st.count == 0 && st.reaped == 3);
   assert(g_last_timeout_ns == DARWIN_PRESSURE_DRAIN_NS && g_last_timeout_ns <= 200000000ull);

   /* the wait itself reaped (dw_wait_fence_locked_free -> darwin_collect_retired): still progress */
   reset(2, VK_SUCCESS, VK_SUCCESS, 2, 0);
   assert(darwin_drain_for_pressure(&dev));
   assert(g_wait_calls == 1 && st.count == 0 && st.pressure_drains == 1);

   /* GPU still busy after the bounded wait: counted, swept once, nothing reclaimed -> no retry */
   reset(2, VK_SUCCESS, VK_TIMEOUT, 0, 0);
   assert(!darwin_drain_for_pressure(&dev));
   assert(g_wait_calls == 1 && g_reap_calls == 1 && st.pressure_drains == 1 && st.count == 2);

   /* fence wait error (device lost inside the wait): no sweep, no retry */
   reset(2, VK_SUCCESS, VK_ERROR_DEVICE_LOST, 0, 2);
   assert(!darwin_drain_for_pressure(&dev));
   assert(g_wait_calls == 1 && g_reap_calls == 0 && st.count == 2);

   /* only genuine resource pressure codes qualify for a retry */
   assert(darwin_kr_is_pressure(kIOReturnNoMemory) && darwin_kr_is_pressure(kIOReturnNoResources) &&
          darwin_kr_is_pressure(kIOReturnNoSpace));
   assert(!darwin_kr_is_pressure(KERN_SUCCESS) && !darwin_kr_is_pressure(kIOReturnBusy) &&
          !darwin_kr_is_pressure(kIOReturnBadArgument));

   /* the lock is released after every path */
   assert(pthread_mutex_trylock(&st.lock) == 0);
   pthread_mutex_unlock(&st.lock);
   return 0;
}
"""


def check_u03_mesa_pressure_drain() -> None:
    patch = REPO / P0006
    text = verify_unified_diff_structure(patch)
    turnip_py = (REPO / "scripts/build-pong-turnip.py").read_text(encoding="utf-8")
    assert "0006-zizhan-darwin-bo-pressure-drain.patch" in turnip_py
    assert "'darwin_drain_for_pressure' not in backend.read_text()" in turnip_py
    assert turnip_py.index("0005-zizhan-darwin-os-misc-sysctl.patch") < turnip_py.index(
        "0006-zizhan-darwin-bo-pressure-drain.patch"), "0006 must be applied after 0005"

    added = [ln[1:] for ln in text.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    removed = [ln[1:] for ln in text.splitlines() if ln.startswith("-") and not ln.startswith("---")]
    assert [ln for ln in text.splitlines() if ln.startswith("diff --git")] == [
        "diff --git a/src/freedreno/vulkan/tu_knl_darwin.cc b/src/freedreno/vulkan/tu_knl_darwin.cc"]

    # Success path untouched: the only lines 0006 removes are the stats field, the 5 s wait_idle
    # becoming a wrapper over the new bounded variant, and the teardown trace format.
    assert removed == [
        "   uint64_t enqueued, reaped, pressure_waits;",
        "darwin_wait_idle(struct tu_device *dev)",
        "      return dw_wait_fence_locked_free(dev, last, os_time_get_nano() + 5000000000ull);",
        "         mesa_logi(\"darwin BO retirement: enqueued=%llu reaped=%llu pending-at-close=%u pressure=%llu\",",
        "                   retire->count, (unsigned long long)retire->pressure_waits);",
    ], removed
    assert "   uint64_t enqueued, reaped, pressure_waits, pressure_drains;" in added
    assert "   return darwin_wait_idle_for(dev, 5000000000ull);" in added, "darwin_wait_idle keeps its 5 s bound"
    assert "enum { DARWIN_PRESSURE_DRAIN_NS = 200000000 };" in "\n".join(added)

    # A single-line if must be braced (-Werror=misleading-indentation under GCC 14).
    for ln in added:
        stripped = ln.strip()
        if re.match(r"(?:\} else )?if \(.*\)$", stripped) and not stripped.endswith("{"):
            raise AssertionError(f"0006: unbraced single-line if: {ln!r}")

    # Exactly one retry per failing step, never a loop: 2 IOVA + 2 BoAlloc/BoImport + 2 BoMap sites.
    code = [ln for ln in added if not ln.lstrip().startswith(("/*", "*", "//"))]
    assert not [ln for ln in code if re.search(r"\b(?:while|goto)\b|^\s*for\s*\(|^\s*do\s*\{", ln)], \
        "0006 must not loop or jump"
    calls = [ln for ln in code if "darwin_drain_for_pressure(dev)" in ln]
    assert len(calls) == 6, calls
    iova_sites = [ln for ln in calls if "VK_ERROR_OUT_OF_DEVICE_MEMORY" in ln]
    kr_sites = [ln for ln in calls if "darwin_kr_is_pressure(kr)" in ln]
    assert len(iova_sites) == 2 and len(kr_sites) == 4, calls
    for ln in kr_sites:
        assert ln.strip().startswith("if (kr != KERN_SUCCESS && darwin_kr_is_pressure(kr) && darwin_drain_for_pressure(dev)) {")
    body = "\n".join(added)
    for what in ("BoAlloc", "BoImport", "BoMap"):
        n = body.count(f"kr = dw_call(NativeAdrenoMethod{what}, ")
        assert n == (2 if what == "BoMap" else 1), (what, n)
    # Every retry block is `if (cond) { reset reply; redo the call; }` and nothing else.
    retry_blocks = re.findall(
        r"if \(kr != KERN_SUCCESS && darwin_kr_is_pressure\(kr\) && darwin_drain_for_pressure\(dev\)\) \{\n(.*?)\n   \}\n",
        body, re.S)
    assert len(retry_blocks) == 4, len(retry_blocks)
    for blk in retry_blocks:
        inner = [x for x in blk.splitlines() if x.strip()]
        assert len(inner) == 2 and inner[0].strip().endswith("= {};") and "kr = dw_call(" in inner[1], inner
    assert "darwin_bo_init_dmabuf" not in body, "dmabuf allocates nothing on Darwin; left untouched"

    helper = "\n".join(added)
    start = helper.index("enum { DARWIN_PRESSURE_DRAIN_NS")
    fn = helper.index("darwin_drain_for_pressure(struct tu_device *dev)\n{")
    end = helper.index("\n}\n", fn) + 3
    block = helper[start:end]
    assert "darwin_wait_idle_for(dev, DARWIN_PRESSURE_DRAIN_NS)" in block
    drain_body = block[block.index("darwin_drain_for_pressure(struct tu_device *dev)\n{"):]
    # empty queue (or failed queue) returns before any wait; the wait runs with retire->lock dropped.
    assert drain_body.index("retire->count == 0") < drain_body.index("darwin_wait_idle_for")
    assert drain_body.index("pthread_mutex_unlock(&retire->lock);\n\n   VkResult waited") < drain_body.index(
        "darwin_wait_idle_for")
    assert drain_body.count("++retire->pressure_drains;") == 1
    assert "pthread_mutex_lock(&dw.lock)" not in drain_body, "no new lock order: dw.lock stays inside darwin_wait_idle_for"

    cc = shutil.which("clang++") or shutil.which("g++")
    if cc is None:
        print("p0-upstream-gpu 0006: no C++ compiler, skipping the extracted-helper harness")
        return
    src = PRESSURE_DRAIN_HARNESS.replace("//@@BLOCK@@", block)
    with tempfile.TemporaryDirectory(prefix="zizhan-mesa-0006-") as td:
        td_p = Path(td)
        (td_p / "drain.cc").write_text(src, encoding="utf-8")
        san = ["-fsanitize=address,undefined"]
        subprocess.run([cc, "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", *san, str(td_p / "drain.cc"),
                        "-o", str(td_p / "drain"), "-lpthread"], check=True, timeout=60)
        subprocess.run([str(td_p / "drain")], check=True, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"), timeout=20)

    # Retry shape model: each failing step is re-issued at most once, and only after a real reclaim.
    c_src = r"""
#include <assert.h>
static int calls, drains, drain_result, step_rc;
static int step(void) { ++calls; return step_rc; }
static int pressure(int rc) { return rc == -1; }
static int drain(void) { ++drains; return drain_result; }
static int guarded(void) {
    int rc = step();
    if (rc != 0 && pressure(rc) && drain()) {
        rc = step();
    }
    return rc;
}
static void run(int rc, int dr, int exp_calls, int exp_drains) {
    calls = drains = 0; step_rc = rc; drain_result = dr;
    (void)guarded();
    assert(calls == exp_calls && drains == exp_drains);
}
int main(void) {
    run(0, 1, 1, 0);   /* success path: no drain, one call */
    run(-1, 1, 2, 1);  /* pressure + reclaimed: exactly one retry, even though it fails again */
    run(-1, 0, 1, 1);  /* pressure but nothing reclaimed: no retry */
    run(-2, 1, 1, 0);  /* non-pressure error: no drain, no retry */
    return 0;
}
"""
    with tempfile.TemporaryDirectory(prefix="zizhan-mesa-0006-retry-") as td:
        td_p = Path(td)
        (td_p / "retry.c").write_text(c_src, encoding="utf-8")
        subprocess.run([*find_cc(), "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", str(td_p / "retry.c"),
                        "-o", str(td_p / "retry")], check=True, timeout=30)
        subprocess.run([str(td_p / "retry")], check=True, timeout=10)


# ---------------------------------------------------------------- 0007 submit busy retire pop

P0007 = "patches/mesa/0007-zizhan-darwin-submit-busy-retire-pop.patch"

SUBMIT_BUSY_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef int kern_return_t;
typedef int VkResult;
enum {
   KERN_SUCCESS = 0,
   kIOReturnBusy = 0x2d5,
   kIOReturnBadArgument = 0x2c2,
};
enum {
   VK_SUCCESS = 0,
   VK_TIMEOUT = 2,
   VK_ERROR_DEVICE_LOST = -4,
};
enum {
   NativeAdrenoParamsSubmitBatch = 1u << 0,
   NativeAdrenoAbiMaxBuffers = 16,
   NativeAdrenoAbiMaxBatchBuffers = 128,
   NativeAdrenoMethodSubmit = 10,
   NativeAdrenoMethodSubmitBatch = 11,
};

struct NativeAdrenoAbiSubmitBuffer { uint64_t handle, iova, bytes; };
struct NativeAdrenoAbiSubmit {
   uint32_t buffer_count, queue;
   NativeAdrenoAbiSubmitBuffer buffers[NativeAdrenoAbiMaxBuffers];
};
struct NativeAdrenoAbiSubmitBatch {
   uint32_t buffer_count, queue;
   NativeAdrenoAbiSubmitBuffer buffers[NativeAdrenoAbiMaxBatchBuffers];
};
struct NativeAdrenoAbiSubmitReply { uint64_t fence; };
struct NativeAdrenoAbiParams { uint32_t flags; };

struct vk_device { int dummy; };
struct tu_device { struct vk_device vk; };
struct tu_queue { struct tu_device *device; };

static struct {
   pthread_mutex_t lock;
   uint32_t inflight[8];
   unsigned inflight_count;
   uint32_t last_fence;
   NativeAdrenoAbiParams params;
} dw = { PTHREAD_MUTEX_INITIALIZER, {}, 0u, 0u, { 0u } };

static uint64_t g_now_us;
static uint64_t g_busy_until_us;
static kern_return_t g_force_kr;
static VkResult g_wait_result;
static uint32_t g_next_fence;
static unsigned g_submit_calls;
static unsigned g_wait_calls;
static unsigned g_sleep_calls;
static uint64_t g_total_sleep_us;
static char g_last_lost[256];

static uint64_t os_time_get_nano(void) {
   return g_now_us * 1000ull;
}

static int mock_usleep(unsigned usec) {
   assert(pthread_mutex_trylock(&dw.lock) == 0);
   pthread_mutex_unlock(&dw.lock);
   ++g_sleep_calls;
   g_total_sleep_us += usec;
   g_now_us += usec;
   return 0;
}
#define usleep mock_usleep

static VkResult vk_device_set_lost(struct vk_device *, const char *fmt, ...) {
   va_list ap;
   va_start(ap, fmt);
   vsnprintf(g_last_lost, sizeof(g_last_lost), fmt, ap);
   va_end(ap);
   return VK_ERROR_DEVICE_LOST;
}

static kern_return_t dw_call(uint32_t, const void *, size_t, void *out, size_t) {
   assert(pthread_mutex_trylock(&dw.lock) == 0);
   pthread_mutex_unlock(&dw.lock);
   ++g_submit_calls;
   if (g_force_kr != KERN_SUCCESS) {
      return g_force_kr;
   }
   if (g_now_us < g_busy_until_us) {
      return kIOReturnBusy;
   }
   if (out) {
      ((NativeAdrenoAbiSubmitReply *)out)->fence = ++g_next_fence;
   }
   return KERN_SUCCESS;
}

static VkResult dw_wait_fence_locked_free(struct tu_device *, uint32_t, uint64_t) {
   /* dw.lock must never be held across a blocking fence wait. */
   assert(pthread_mutex_trylock(&dw.lock) == 0);
   pthread_mutex_unlock(&dw.lock);
   ++g_wait_calls;
   /* Already-retired local fence returns in ~3 us without blocking. */
   g_now_us += 3;
   return g_wait_result;
}

//@@BLOCK@@

/* Pre-0007 buggy submit loop: never pops completed dw.inflight[0], spins 64 times with 0 sleep. */
static VkResult
submit_chunk_pre_0007(struct tu_queue *queue, const NativeAdrenoAbiSubmitBuffer *entries,
                      unsigned count, uint32_t *fence)
{
   struct tu_device *dev = queue->device;
   NativeAdrenoAbiSubmitBatch req = {};
   const bool batch = dw.params.flags & NativeAdrenoParamsSubmitBatch;
   req.buffer_count = count;
   for (unsigned i = 0; i < count; i++) {
      req.buffers[i] = entries[i];
   }
   for (unsigned attempt = 0; attempt < 64; attempt++) {
      NativeAdrenoAbiSubmitReply reply = {};
      kern_return_t kr = dw_call(batch ? NativeAdrenoMethodSubmitBatch : NativeAdrenoMethodSubmit, &req,
                                 batch ? sizeof(req) : sizeof(NativeAdrenoAbiSubmit), &reply, sizeof(reply));
      if (kr == KERN_SUCCESS) {
         *fence = (uint32_t)reply.fence;
         return VK_SUCCESS;
      }
      if (kr != kIOReturnBusy) {
         return vk_device_set_lost(&dev->vk, "submit failed: 0x%x", kr);
      }
      pthread_mutex_lock(&dw.lock);
      uint32_t oldest = dw.inflight_count ? dw.inflight[0] : 0;
      pthread_mutex_unlock(&dw.lock);
      if (!oldest) {
         usleep(100);
      } else if (dw_wait_fence_locked_free(dev, oldest, os_time_get_nano() + 5000000000ull) != VK_SUCCESS) {
         return vk_device_set_lost(&dev->vk, "submit: GPU did not retire a job");
      }
   }
   return vk_device_set_lost(&dev->vk, "submit: no free job slot");
}

static void reset_state(const uint32_t *fences, unsigned count, uint64_t busy_until_us) {
   memset(dw.inflight, 0, sizeof(dw.inflight));
   for (unsigned i = 0; i < count; i++) {
      dw.inflight[i] = fences[i];
   }
   dw.inflight_count = count;
   dw.last_fence = count ? fences[count - 1] : 0;
   dw.params.flags = NativeAdrenoParamsSubmitBatch;
   g_now_us = 0;
   g_busy_until_us = busy_until_us;
   g_force_kr = KERN_SUCCESS;
   g_wait_result = VK_SUCCESS;
   g_next_fence = 100;
   g_submit_calls = 0;
   g_wait_calls = 0;
   g_sleep_calls = 0;
   g_total_sleep_us = 0;
   g_last_lost[0] = '\0';
}

int main(void) {
   struct tu_device dev = {};
   struct tu_queue queue = { &dev };
   NativeAdrenoAbiSubmitBuffer ib = { 1, 0x1000, 64 };
   uint32_t out_fence = 0;

   /* 1. Pre-0007 failure reproduction: local dw.inflight[0] = 10 already finished while
    * external processes occupy all 8 kernel job slots for 3 ms -> spins 64x (~192 us, 0 sleep)
    * and falsely trips DeviceLost! */
   const uint32_t f_maps[] = { 10u };
   reset_state(f_maps, 1, 3000ull);
   assert(submit_chunk_pre_0007(&queue, &ib, 1, &out_fence) == VK_ERROR_DEVICE_LOST);
   assert(g_submit_calls == 64 && g_wait_calls == 64 && g_sleep_calls == 0 && g_total_sleep_us == 0);
   assert(g_now_us < 300ull && dw.inflight_count == 1 && dw.inflight[0] == 10u);
   assert(strstr(g_last_lost, "no free job slot") != NULL);

   /* 2. Post-0007 fix on the exact same Maps[363] 3 ms cross-process contention:
    * pops completed fence 10 on attempt 0, enters bounded usleep(200) backoff, succeeds at 3 ms! */
   reset_state(f_maps, 1, 3000ull);
   out_fence = 0;
   assert(darwin_submit_chunk(&queue, &ib, 1, &out_fence) == VK_SUCCESS);
   assert(out_fence == 101u);
   assert(dw.inflight_count == 0);
   assert(g_wait_calls == 1);
   assert(g_sleep_calls == 15 && g_total_sleep_us == 3000ull);
   assert(g_submit_calls == 17); /* 1st busy + pop, 15 busy + sleep, 17th succeeds */

   /* 3. Multiple stale local fences + 8 ms contention crossing fast (200 us) -> slow (500 us) backoff. */
   const uint32_t f_multi[] = { 10u, 11u, 12u };
   reset_state(f_multi, 3, 8000ull);
   out_fence = 0;
   assert(darwin_submit_chunk(&queue, &ib, 1, &out_fence) == VK_SUCCESS);
   assert(out_fence == 101u && dw.inflight_count == 0 && g_wait_calls == 3);
   /* 32 * 200 us = 6400 us, + 4 * 500 us = 8400 us >= 8000 us */
   assert(g_sleep_calls == 36 && g_total_sleep_us == 32ull * 200ull + 4ull * 500ull);

   /* 4. 32-bit unsigned fence wrap-around (0xfffffffe -> 0x00000002) and zero guard. */
   const uint32_t f_wrap[] = { 0xfffffffeu, 0xffffffffu, 0x00000001u, 0x00000002u, 0x00000003u };
   reset_state(f_wrap, 5, 0);
   pthread_mutex_lock(&dw.lock);
   darwin_pop_inflight_locked(0u);
   assert(dw.inflight_count == 5);
   darwin_pop_inflight_locked(0xfffffffdu);
   assert(dw.inflight_count == 5);
   darwin_pop_inflight_locked(0xffffffffu);
   assert(dw.inflight_count == 3 && dw.inflight[0] == 1u && dw.inflight[1] == 2u && dw.inflight[2] == 3u);
   darwin_pop_inflight_locked(0x00000002u);
   assert(dw.inflight_count == 1 && dw.inflight[0] == 3u);
   darwin_pop_inflight_locked(0x00000003u);
   assert(dw.inflight_count == 0);
   pthread_mutex_unlock(&dw.lock);

   /* Direct single-call pop across wrap boundary 0xfffffffe..0x00000002 leaves 0x00000003. */
   reset_state(f_wrap, 5, 0);
   pthread_mutex_lock(&dw.lock);
   darwin_pop_inflight_locked(0x00000002u);
   assert(dw.inflight_count == 1 && dw.inflight[0] == 3u);
   pthread_mutex_unlock(&dw.lock);

   /* Zero-entry guard: dw.inflight[0] == 0 is never popped as a real fence. */
   const uint32_t f_zero[] = { 0u, 5u };
   reset_state(f_zero, 2, 0);
   pthread_mutex_lock(&dw.lock);
   darwin_pop_inflight_locked(10u);
   assert(dw.inflight_count == 2 && dw.inflight[0] == 0u && dw.inflight[1] == 5u);
   pthread_mutex_unlock(&dw.lock);

   /* 5. Real GPU timeout (VK_TIMEOUT -> DeviceLost) aborts immediately and does not pop. */
   const uint32_t f_hang[] = { 42u };
   reset_state(f_hang, 1, 1000000ull);
   g_wait_result = VK_TIMEOUT;
   assert(darwin_submit_chunk(&queue, &ib, 1, &out_fence) == VK_ERROR_DEVICE_LOST);
   assert(g_submit_calls == 1 && g_wait_calls == 1 && g_sleep_calls == 0);
   assert(dw.inflight_count == 1 && dw.inflight[0] == 42u);
   assert(strstr(g_last_lost, "GPU did not retire a job") != NULL);

   /* 6. Bounded 512-attempt exhaustion protection when external process never releases slots. */
   reset_state(f_maps, 1, UINT64_MAX);
   assert(darwin_submit_chunk(&queue, &ib, 1, &out_fence) == VK_ERROR_DEVICE_LOST);
   assert(dw.inflight_count == 0);
   assert(g_submit_calls == DARWIN_SUBMIT_BUSY_ATTEMPTS);
   assert(g_wait_calls == 1);
   assert(g_sleep_calls == DARWIN_SUBMIT_BUSY_ATTEMPTS - 2);
   assert(g_total_sleep_us == 32ull * 200ull + (uint64_t)(DARWIN_SUBMIT_BUSY_ATTEMPTS - 2 - 32) * 500ull);
   assert(strstr(g_last_lost, "no free job slot") != NULL);

   /* 7. Non-busy kernel error propagates immediately without waiting or sleeping. */
   reset_state(f_maps, 1, 0);
   g_force_kr = kIOReturnBadArgument;
   assert(darwin_submit_chunk(&queue, &ib, 1, &out_fence) == VK_ERROR_DEVICE_LOST);
   assert(g_submit_calls == 1 && g_wait_calls == 0 && g_sleep_calls == 0);
   assert(strstr(g_last_lost, "submit failed") != NULL);

   /* Backoff helper boundary check. */
   assert(darwin_submit_busy_backoff_us(0) == 200u);
   assert(darwin_submit_busy_backoff_us(31) == 200u);
   assert(darwin_submit_busy_backoff_us(32) == 500u);
   assert(darwin_submit_busy_backoff_us(511) == 500u);

   /* Lock is unlocked after every path. */
   assert(pthread_mutex_trylock(&dw.lock) == 0);
   pthread_mutex_unlock(&dw.lock);
   return 0;
}
"""


def run_0007_asan_harness(block: str, label: str) -> None:
    cc = shutil.which("clang++") or shutil.which("g++")
    if cc is None:
        print(f"p0-upstream-gpu 0007 ({label}): no C++ compiler, skipping ASan/UBSan harness")
        return
    src = SUBMIT_BUSY_HARNESS.replace("//@@BLOCK@@", block)
    with tempfile.TemporaryDirectory(prefix=f"zizhan-mesa-0007-{label}-") as td:
        td_p = Path(td)
        (td_p / "submit_busy.cc").write_text(src, encoding="utf-8")
        san = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
        subprocess.run(
            [cc, "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", "-Wmisleading-indentation",
             *san, str(td_p / "submit_busy.cc"), "-o", str(td_p / "submit_busy"), "-lpthread"],
            check=True,
            timeout=60,
        )
        subprocess.run(
            [str(td_p / "submit_busy")],
            check=True,
            env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"),
            timeout=20,
        )


def check_u04_mesa_submit_busy_retire_pop() -> None:
    patch = REPO / P0007
    text = verify_unified_diff_structure(patch)
    turnip_py = (REPO / "scripts/build-pong-turnip.py").read_text(encoding="utf-8")
    assert "0007-zizhan-darwin-submit-busy-retire-pop.patch" in turnip_py
    assert "'darwin_pop_inflight_locked' not in backend.read_text()" in turnip_py
    assert turnip_py.index("0006-zizhan-darwin-bo-pressure-drain.patch") < turnip_py.index(
        "0007-zizhan-darwin-submit-busy-retire-pop.patch"), "0007 must be applied after 0006"

    assert [ln for ln in text.splitlines() if ln.startswith("diff --git")] == [
        "diff --git a/src/freedreno/vulkan/tu_knl_darwin.cc b/src/freedreno/vulkan/tu_knl_darwin.cc"]

    added = [ln[1:] for ln in text.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    # Every newly added single-line if must be braced (-Werror=misleading-indentation under GCC 14).
    for ln in added:
        stripped = ln.strip()
        if re.match(r"(?:\} else )?if \(.*\)$", stripped) and not stripped.endswith("{"):
            raise AssertionError(f"0007: unbraced single-line if: {ln!r}")

    body = "\n".join(added)
    assert "DARWIN_SUBMIT_BUSY_ATTEMPTS = 512," in body
    assert "darwin_pop_inflight_locked(fence);" in body
    assert (
        "pthread_mutex_lock(&dw.lock);\n"
        "         darwin_pop_inflight_locked(fence);\n"
        "         pthread_mutex_unlock(&dw.lock);"
    ) in body
    assert "darwin_pop_inflight_locked(oldest);" in body
    assert "darwin_submit_busy_backoff_us(idle_waits++)" in body
    assert "(int32_t)(completed_fence - dw.inflight[pop]) >= 0" in body
    assert "submit: no free job slot after %u busy retries" in body

    # Extract the exact helpers + reconstruct darwin_submit_chunk from 0007's hunks and run ASan+UBSan.
    start = body.index("enum {")
    fn_b = body.index("darwin_submit_busy_backoff_us(unsigned idle_waits)\n{")
    end = body.index("\n}\n", fn_b) + 3
    helpers_block = body[start:end]

    # Reconstruct darwin_submit_chunk from the two 0007 hunks touching it (separated by the
    # single unchanged `if (kr == KERN_SUCCESS) {` line).
    hunks: list[list[str]] = []
    cur: list[str] | None = None
    for ln in text.splitlines():
        if ln.startswith("@@ "):
            if "darwin_submit_chunk" in ln:
                cur = []
                hunks.append(cur)
            else:
                cur = None
            continue
        if cur is not None:
            if ln.startswith("diff --git "):
                cur = None
                continue
            if ln.startswith("-"):
                continue
            cur.append(ln[1:] if ln.startswith((" ", "+")) else ln)
    assert len(hunks) == 2, f"expected 2 darwin_submit_chunk hunks in 0007, got {len(hunks)}"
    loop_idx = next(i for i, l in enumerate(hunks[0]) if "for (unsigned i = 0; i < count; i++)" in l)
    end_idx = next(i for i, l in enumerate(hunks[1]) if l == "}")
    submit_fn = (
        "static VkResult\n"
        "darwin_submit_chunk(struct tu_queue *queue, const NativeAdrenoAbiSubmitBuffer *entries,\n"
        "                    unsigned count, uint32_t *fence)\n"
        "{\n"
        "   struct tu_device *dev = queue->device;\n"
        "   NativeAdrenoAbiSubmitBatch req = {};\n"
        "   const bool batch = dw.params.flags & NativeAdrenoParamsSubmitBatch;\n"
        "   if (count > (batch ? NativeAdrenoAbiMaxBatchBuffers : NativeAdrenoAbiMaxBuffers)) {\n"
        "      return vk_device_set_lost(&dev->vk, \"submit: unsupported batch length\");\n"
        "   }\n"
        "   req.buffer_count = count;\n"
        "   req.queue = 0;\n"
        + "\n".join(hunks[0][loop_idx:])
        + "\n      if (kr == KERN_SUCCESS) {\n"
        + "\n".join(hunks[1][: end_idx + 1])
        + "\n"
    )
    run_0007_asan_harness(helpers_block + "\n" + submit_fn, "patch")


# ---------------------------------------------------------------- real-tree apply gate

M2V_BASELINE = "migration/ipados18/baseline/metal2vulkan-local.patch"
MESA_BASELINE = "migration/ipados18/baseline/mesa-local.patch"
DIFF_GIT_RE = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.M)


def patch_stack(baseline: str, subdir: str) -> list[Path]:
    """Baseline first, then every numbered patch in order (0008..0023 / 0001..0006)."""
    stack = [REPO / baseline] + sorted((REPO / subdir).glob("[0-9][0-9][0-9][0-9]-*.patch"))
    for p in stack:
        assert p.is_file(), f"missing patch {p}"
    return stack


def read_tree_blob(tree: Path, rel: str) -> bytes | None:
    """Pristine content of `rel` in `tree` (HEAD blob for a git tree, the file otherwise).

    Reading HEAD means a tree that an earlier build already patched in its work copy is
    still judged against the pinned upstream state. The source tree is never written.
    """
    if (tree / ".git").exists():
        res = subprocess.run(["git", "-C", str(tree), "cat-file", "blob", f"HEAD:{rel}"],
                             capture_output=True, timeout=30)
        return res.stdout if res.returncode == 0 else None
    fp = tree / rel
    return fp.read_bytes() if fp.is_file() else None


def apply_stack_on_tree(label: str, tree: Path, stack: list[Path]) -> Path:
    """`git apply` the whole stack, in order, onto a scratch copy of only the touched files.

    A patch that applies forward is applied; one whose result is already present (reverse
    check passes, e.g. 0008/0009 inside the baseline) is recorded as included; anything
    else fails the gate. Returns the scratch dir (caller removes it).
    """
    tree = tree.resolve()
    assert tree.is_dir(), f"{label}: tree {tree} is not a directory"
    scratch = Path(tempfile.mkdtemp(prefix=f"zizhan-{label}-realtree-"))
    try:
        touched: set[str] = set()
        for patch in stack:
            for a_path, b_path in DIFF_GIT_RE.findall(patch.read_text(encoding="utf-8")):
                touched.update((a_path, b_path))
        for rel in sorted(touched):
            blob = read_tree_blob(tree, rel)
            if blob is not None:
                dest = scratch / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(blob)
        for patch in stack:
            base = ["git", "apply", "--whitespace=nowarn"]
            fwd = subprocess.run([*base, "--check", str(patch)], cwd=scratch, capture_output=True, text=True, timeout=60)
            if fwd.returncode == 0:
                subprocess.run([*base, str(patch)], cwd=scratch, check=True, capture_output=True, timeout=60)
                status = "applied"
            else:
                rev = subprocess.run([*base, "--reverse", "--check", str(patch)], cwd=scratch,
                                     capture_output=True, text=True, timeout=60)
                assert rev.returncode == 0, (
                    f"{label} real-tree gate: {patch.name} neither applies nor is already included\n{fwd.stderr.strip()}"
                )
                status = "already-included"
            print(f"  [{label}] {patch.name}: {status}")
        return scratch
    except BaseException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise


def check_real_m2v_tree(tree: Path) -> None:
    scratch = apply_stack_on_tree("m2v", tree, patch_stack(M2V_BASELINE, "patches/metal2vulkan"))
    try:
        memory = (scratch / "crates/metal2vulkan-runtime/src/memory.rs").read_text(encoding="utf-8")
        assert "let cap_bytes = if heap_bytes <= (512 << 20) { 4 << 20 } else { BLOCK_BYTES };" in memory
        assert "fn trim_empty_blocks(&mut self, device: &ash::Device) -> usize" in memory
        assert "trimmed_retry = true;" in memory, "0023 trim-and-retry missing from the patched memory.rs"
        descriptor = (scratch / "crates/metal2vulkan-runtime/src/descriptor_arena.rs").read_text(encoding="utf-8")
        assert "MOST_DESCRIPTORS: u64 = 1 << 14" in descriptor
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print("p0-upstream-gpu real m2v tree gate: PASS")


def check_real_mesa_tree(tree: Path) -> None:
    scratch = apply_stack_on_tree("mesa", tree, patch_stack(MESA_BASELINE, "patches/mesa"))
    try:
        backend = (scratch / "src/freedreno/vulkan/tu_knl_darwin.cc").read_text(encoding="utf-8")
        assert "MIN2(tu_get_system_heap_size(device), info->va_size)" in backend
        assert "NativeAdrenoMethodSubmitBatch" in backend
        os_misc = (scratch / "src/util/os_misc.c").read_text(encoding="utf-8")
        assert "HAVE_SYSCONF && !DETECT_OS_APPLE" in os_misc
        # 0006 landed on top of 0003..0005: the helper, six single-retry sites and the bounded wait.
        assert backend.count("darwin_drain_for_pressure(dev)") == 6
        assert "static bool\ndarwin_drain_for_pressure(struct tu_device *dev)" in backend
        assert "darwin_wait_idle_for(dev, DARWIN_PRESSURE_DRAIN_NS)" in backend
        assert "return darwin_wait_idle_for(dev, 5000000000ull);" in backend
        assert "pressure_waits, pressure_drains;" in backend
        # 0007 landed on top of 0006: inflight pop on fence completion + bounded cross-process busy backoff.
        assert "darwin_pop_inflight_locked(fence);" in backend
        assert "darwin_pop_inflight_locked(oldest);" in backend
        assert "DARWIN_SUBMIT_BUSY_ATTEMPTS = 512," in backend
        assert "darwin_submit_busy_backoff_us(idle_waits++)" in backend
        # Extract the literal patched helpers + darwin_submit_chunk from tu_knl_darwin.cc and run ASan+UBSan.
        b_start = backend.index("/* ---- submit busy retire pop & cross-process backoff (0007) ----")
        b_fn = backend.index("darwin_submit_chunk(struct tu_queue *queue,", b_start)
        b_end = backend.index("\n}\n", b_fn) + 3
        run_0007_asan_harness(backend[b_start:b_end], "realtree")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print("p0-upstream-gpu real mesa tree gate: PASS")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--m2v-tree", type=Path, default=None,
                    help="metal2vulkan checkout: also apply the whole patches/metal2vulkan stack to it "
                         "(read-only; works on a scratch copy of the touched files)")
    ap.add_argument("--mesa-tree", type=Path, default=None,
                    help="Mesa checkout: also apply the baseline and patches/mesa stack to it (read-only)")
    args = ap.parse_args(argv)
    check_u01_mesa_sysctl()
    check_u02_m2v_and_frontend_portable()
    check_u03_mesa_pressure_drain()
    check_u04_mesa_submit_busy_retire_pop()
    if args.m2v_tree is not None:
        check_real_m2v_tree(args.m2v_tree)
    if args.mesa_tree is not None:
        check_real_mesa_tree(args.mesa_tree)
    check_u02_macos_live_frontend()
    print("p0-upstream-gpu host suite: PASS")


if __name__ == "__main__":
    main()
