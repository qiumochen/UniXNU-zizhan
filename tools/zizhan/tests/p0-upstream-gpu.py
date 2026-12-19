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
    assert "let cap_bytes = if heap_bytes <= (256 << 20) { 4 << 20 } else { BLOCK_BYTES };" in t22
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
    const uint64_t cap_bytes = (heap_bytes <= (256ULL << 20)) ? (4ULL << 20) : block_bytes;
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
    const uint64_t va_bb   = 2ULL << 30;

    /* U-01 heap sizing invariants */
    assert(compute_darwin_heap_size(9ULL << 30, va_app, 1, ram_12g) == va_app);
    assert(compute_darwin_heap_size(0, va_web, 1, ram_12g) == va_web);
    assert(compute_darwin_heap_size(0, va_app, 1, ram_12g) == va_app);
    assert(compute_darwin_heap_size(0, va_bb,  1, ram_12g) == va_bb);
    assert(compute_darwin_heap_size(0, va_web, 0, 0) == va_web);
    assert(compute_darwin_heap_size(0, 8ULL << 30, 0, 0) == (4ULL << 30));
    assert(compute_darwin_heap_size(0, 0, 1, ram_12g) == 0);

    /* U-02 m2v slab & Set 1 handle-table capacity invariants */
    assert((1u << 14) == 16384u && 16384u > 16381u); /* > resource_ids::ID_LIMIT */
    assert(compute_m2v_pooled_bytes(va_app) == (4ULL << 20)); /* 170 MiB app -> 4 MiB slab */
    assert(compute_m2v_pooled_bytes(va_web) == (4ULL << 20)); /* 256 MiB WebKit -> 4 MiB slab */
    assert(compute_m2v_pooled_bytes(va_bb)  == (64ULL << 20)); /* 2 GiB backboardd -> keeps 64 MiB! */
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

@interface NSObject (NBTestRenderBarrier)
- (void)memoryBarrierWithScope:(MTLBarrierScope)scope;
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
const char *nmb_device_answer_selector(size_t, uint32_t *) { return nullptr; }
bool nmb_device_answer(const NmbDevice *, const char *, uint64_t, uint64_t *) { return false; }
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
    @autoreleasepool {
        id<MTLDevice> dev = (id<MTLDevice>)native_bridge_metal_open("mock", nullptr, 1, nullptr);
        assert(dev != nil);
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
        subprocess.run([str(bin_p)], check=True, timeout=15)


# ---------------------------------------------------------------- real-tree apply gate

M2V_BASELINE = "migration/ipados18/baseline/metal2vulkan-local.patch"
MESA_BASELINE = "migration/ipados18/baseline/mesa-local.patch"
DIFF_GIT_RE = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.M)


def patch_stack(baseline: str, subdir: str) -> list[Path]:
    """Baseline first, then every numbered patch in order (0008..0023 / 0001..0005)."""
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
    if args.m2v_tree is not None:
        check_real_m2v_tree(args.m2v_tree)
    if args.mesa_tree is not None:
        check_real_mesa_tree(args.mesa_tree)
    check_u02_macos_live_frontend()
    print("p0-upstream-gpu host suite: PASS")


if __name__ == "__main__":
    main()
