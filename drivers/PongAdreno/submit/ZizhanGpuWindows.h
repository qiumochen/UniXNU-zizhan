/* SPDX-License-Identifier: MIT */
/* zizhan (F-01 / F-03a, 2026-12-02 attended next-defaulton-attended-1202): per-client GPU IOVA windows.
 *
 * Every Metal process gets one window of the single 32-bit GPU address space (the SMMU context covers
 * [0, 4 GiB); [0, 512 MiB) stays for the CP/firmware buffers). Turnip sizes the connection's device heap
 * from that window (patches/mesa/0001-pong-scoped-gpu-heap.patch: heap.size = MIN(RAM, va_size)), so the
 * window, not the physical BO pool, is the hard limit behind native-metal "OutOfMemory(Device)".
 *
 * Measured on the phone (klog of the 12-02 attended run, and the closing "peak" lines of 467 earlier logs):
 *   - backboardd     peak 367 MiB of its 1024 MiB window (582 closes): ~650 MiB never used;
 *   - WebKit GPU     peak 254 of 256 MiB, then texture/surface imports refused and the process died with
 *                    OS_REASON_COREANIMATION "Metal failed to build render pipeline" (Safari black flash);
 *   - SBRendererService (Control Center material/blur) landed in a 128 MiB slot, peak 126 of 128 MiB and
 *                    "surface import refused: no-copy buffer: OutOfMemory(Device)" 0.3 s after connecting.
 * The address space is unchanged (the wider IOVA context stays rejected, see PongAdrenoCp.cpp); this only
 * moves unused backboardd space to the two clients that actually ran out:
 *
 *   slot 0      768 MiB  backboardd (render server; 2.09x its largest recorded peak)
 *   slot 1      512 MiB  WebKit GPU process first
 *   slot 2      384 MiB  SBRendererService first
 *   slot 3      256 MiB  heavy fallback (Maps peaked at 207 MiB)
 *   slots 4-6  ~170 MiB  ordinary clients first (as the old slots 1-3)
 *   slots 7-15  128 MiB  ordinary clients next
 *
 * Ordinary clients take the large windows last, so slot count and admission are unchanged (16). Pure
 * constants and a pure picker: host-tested by tools/zizhan/tests/zizhan-gpu-windows.cpp. */
#ifndef ZIZHAN_GPU_WINDOWS_H
#define ZIZHAN_GPU_WINDOWS_H

namespace zizhan_gpu_windows {

enum : unsigned { kSlots = 16, kNone = 16 };
struct Window { unsigned long long start, bytes; };

constexpr unsigned long long kApertureStart = 0x20000000ull;   /* below: CP/firmware buffers */
constexpr unsigned long long kApertureEnd = 0x100000000ull;    /* 32-bit IOVA context */

constexpr Window kWindows[kSlots] = {
    {0x20000000ull, 0x30000000ull},   /* 0: backboardd, 768 MiB */
    {0x50000000ull, 0x20000000ull},   /* 1: WebKit GPU, 512 MiB */
    {0x70000000ull, 0x18000000ull},   /* 2: SBRendererService, 384 MiB */
    {0x88000000ull, 0x10000000ull},   /* 3: heavy fallback, 256 MiB */
    {0x98000000ull, 0x0AAA0000ull},   /* 4: ~170 MiB */
    {0xA2AA0000ull, 0x0AAA0000ull},   /* 5: ~170 MiB */
    {0xAD540000ull, 0x0AAA0000ull},   /* 6: ~170 MiB (ends 0xB7FE0000) */
    {0xB8000000ull, 0x08000000ull},   /* 7..15: 128 MiB each */
    {0xC0000000ull, 0x08000000ull},
    {0xC8000000ull, 0x08000000ull},
    {0xD0000000ull, 0x08000000ull},
    {0xD8000000ull, 0x08000000ull},
    {0xE0000000ull, 0x08000000ull},
    {0xE8000000ull, 0x08000000ull},
    {0xF0000000ull, 0x08000000ull},
    {0xF8000000ull, 0x08000000ull}};

enum Kind : unsigned { KindOther = 0, KindWeb = 1, KindRenderer = 2 };

/* Search orders (slot 0 is the render server's and is decided by the caller). */
constexpr unsigned char kOrderOther[kSlots - 1] = {4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 3, 2, 1};
constexpr unsigned char kOrderWeb[kSlots - 1] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15};
constexpr unsigned char kOrderRenderer[kSlots - 1] = {2, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15};

/* name is proc_selfname (NUL terminated, possibly truncated); prefix match on at most max bytes. */
static inline bool hasPrefix(const char *name, const char *prefix, unsigned max)
{
    if (!name || !prefix) {
        return false;
    }
    for (unsigned i = 0; i < max && prefix[i]; ++i) {
        if (name[i] != prefix[i]) {
            return false;
        }
    }
    return true;
}

static inline Kind kindOf(const char *name)
{
    /* WebKit's GPU process ("com.apple.WebKit.GPU", GPUExtension.appex) and any other WebKit process. */
    if (hasPrefix(name, "com.apple.WebKit", 16)) {
        return KindWeb;
    }
    /* p_comm keeps 16 characters: "SBRendererService" may arrive as "SBRendererServic". */
    if (hasPrefix(name, "SBRendererServic", 16)) {
        return KindRenderer;
    }
    return KindOther;
}

static inline const unsigned char *orderFor(Kind kind)
{
    if (kind == KindWeb) {
        return kOrderWeb;
    }
    if (kind == KindRenderer) {
        return kOrderRenderer;
    }
    return kOrderOther;
}

/* The slot a new user connection takes, or kNone. taken[] has kSlots entries. */
static inline unsigned pick(const char *name, const bool *taken)
{
    if (!taken) {
        return kNone;
    }
    /* The render server takes slot 0 when free (exact name, as before); a second render-server
     * connection searches like any other client. */
    if (name && hasPrefix(name, "backboardd", 10) && name[10] == 0 && !taken[0]) {
        return 0;
    }
    const unsigned char *order = orderFor(kindOf(name));
    for (unsigned i = 0; i < kSlots - 1; ++i) {
        if (!taken[order[i]]) {
            return order[i];
        }
    }
    return kNone;
}

static_assert(kWindows[0].start == kApertureStart, "first window starts above the CP/firmware buffers");
static_assert(kWindows[15].start + kWindows[15].bytes == kApertureEnd, "last window ends at 4 GiB");
static_assert(kWindows[0].bytes == 768ull << 20 && kWindows[1].bytes == 512ull << 20 &&
              kWindows[2].bytes == 384ull << 20 && kWindows[3].bytes == 256ull << 20,
              "large windows as documented");

}  // namespace zizhan_gpu_windows

/* zizhan F-03a: the next size to try after a physically contiguous BO pool request of mib failed
 * (PongAdrenoCp.cpp). Above 512 MiB step down 128 MiB (1024 -> 896 -> 768 -> 640 -> 512), so a
 * 1024 MiB miss keeps the previous 768 MiB default when that is still available; at and below
 * 512 MiB the original halving (256, 128, ..., 16, then 8 ends the loop). */
static inline unsigned zizhan_gpu_pool_next(unsigned mib)
{
    if (mib > 512u) {
        const unsigned next = mib - 128u;
        return next < 512u ? 512u : next;
    }
    return mib >> 1;
}

#endif
