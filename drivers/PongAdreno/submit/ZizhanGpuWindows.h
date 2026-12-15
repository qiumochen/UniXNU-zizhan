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
 *   slot 0      640 MiB  backboardd (render server; 1.74x its largest recorded peak 367 MiB, +273 MiB headroom)
 *   slot 1      512 MiB  WebKit GPU process first
 *   slot 2      384 MiB  SBRendererService first
 *   slots 3-4   256 MiB  2x heavy foreground apps (Photos + Maps concurrent revisit: Phase 77 klog proved Maps
 *                        peaked at 127 of 128 MiB -> SIGABRT while Photos held the sole 256 MiB slot)
 *   slots 5-7   128 MiB  3x foreground ordinary apps first (SpringBoard, MobileSafari, third-party heavy)
 *   slots 8-25   64 MiB  18x lightweight system daemons/utilities (KindLight) first & multitasking expansion
 *
 * Total = 640 + 512 + 384 + 2*256 + 3*128 + 18*64 = 3584 MiB ([0x20000000, 0x100000000), exact 64 MiB
 * aligned, disjoint). Raising concurrency from 16 -> 26 (+62.5%) prevents DU-06 multitasking
 * kIOReturnNoSpace (0xe00002d5) black screens when 10+ background system services coexist with
 * multiple third-party apps. Pure constants and picker: host-tested by zizhan-gpu-windows.cpp. */
#ifndef ZIZHAN_GPU_WINDOWS_H
#define ZIZHAN_GPU_WINDOWS_H

namespace zizhan_gpu_windows {

enum : unsigned { kSlots = 26, kNone = 26 };
struct Window { unsigned long long start, bytes; };

constexpr unsigned long long kApertureStart = 0x20000000ull;   /* below: CP/firmware buffers */
constexpr unsigned long long kApertureEnd = 0x100000000ull;    /* 32-bit IOVA context */

constexpr Window kWindows[kSlots] = {
    {0x20000000ull, 0x28000000ull},   /* 0: backboardd, 640 MiB */
    {0x48000000ull, 0x20000000ull},   /* 1: WebKit GPU, 512 MiB */
    {0x68000000ull, 0x18000000ull},   /* 2: SBRendererService, 384 MiB */
    {0x80000000ull, 0x10000000ull},   /* 3..4: 2x 256 MiB (KindHeavy: Photos + Maps) */
    {0x90000000ull, 0x10000000ull},
    {0xA0000000ull, 0x08000000ull},   /* 5..7: 3x 128 MiB */
    {0xA8000000ull, 0x08000000ull},
    {0xB0000000ull, 0x08000000ull},
    {0xB8000000ull, 0x04000000ull},   /* 8..25: 18x 64 MiB */
    {0xBC000000ull, 0x04000000ull},
    {0xC0000000ull, 0x04000000ull},
    {0xC4000000ull, 0x04000000ull},
    {0xC8000000ull, 0x04000000ull},
    {0xCC000000ull, 0x04000000ull},
    {0xD0000000ull, 0x04000000ull},
    {0xD4000000ull, 0x04000000ull},
    {0xD8000000ull, 0x04000000ull},
    {0xDC000000ull, 0x04000000ull},
    {0xE0000000ull, 0x04000000ull},
    {0xE4000000ull, 0x04000000ull},
    {0xE8000000ull, 0x04000000ull},
    {0xEC000000ull, 0x04000000ull},
    {0xF0000000ull, 0x04000000ull},
    {0xF4000000ull, 0x04000000ull},
    {0xF8000000ull, 0x04000000ull},
    {0xFC000000ull, 0x04000000ull}};

enum Kind : unsigned { KindOther = 0, KindWeb = 1, KindRenderer = 2, KindLight = 3, KindHeavy = 4 };

/* Search orders (slot 0 is the render server's and is decided by the caller). */
constexpr unsigned char kOrderOther[kSlots - 1] = {
    5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 4, 3, 2, 1};
constexpr unsigned char kOrderLight[kSlots - 1] = {
    8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 5, 6, 7, 4, 3, 2, 1};
constexpr unsigned char kOrderWeb[kSlots - 1] = {
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25};
constexpr unsigned char kOrderRenderer[kSlots - 1] = {
    2, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25};
/* Heavy native graphics apps (Photos/MobileSlideShow, Maps) search both 256 MiB slots 3..4
 * first so Photos and Maps can stay resident concurrently without forcing either into a 128/64 MiB
 * slot (Phase 77 DU-176 klog: Maps peaked at 127 of 128 MiB -> VectorKit null buffer SIGABRT). */
constexpr unsigned char kOrderHeavy[kSlots - 1] = {
    3, 4, 5, 6, 7, 2, 1, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25};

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

static inline bool equalsExact(const char *name, const char *target)
{
    if (!name || !target) {
        return false;
    }
    unsigned i = 0;
    while (target[i]) {
        if (name[i] != target[i]) {
            return false;
        }
        ++i;
    }
    return name[i] == 0;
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
    /* Heavy foreground native Metal apps (exact names so PhotosPoster / PhotosReliveWidget stay KindLight).
     * Camera stays KindOther (verified smooth in 64 MiB) so Photos/Maps keep priority on 256 MiB slot 3. */
    if (equalsExact(name, "Photos") ||
        hasPrefix(name, "MobileSlideShow", 15) ||
        equalsExact(name, "Maps")) {
        return KindHeavy;
    }
    /* Resident background/widget/poster/helper daemons and measured low-peak lightweight stock
     * utility apps (Phase 76 Wave 1 DU-176 klog + historical peaks: MobileNotes <= 32 MiB,
     * Files/Preferences/MobileCal/Reminders/MobileTimer/Calculator/Weather/Shortcuts/mediaplaybackd
     * well below 64 MiB) route to the 64 MiB tier first so foreground heavy/ordinary apps (Maps,
     * Photos, Camera, Safari, Bilibili, etc.) preserve the 128/256 MiB windows under 15-app concurrency. */
    if (hasPrefix(name, "WidgetRenderer", 14) ||
        hasPrefix(name, "PhotosPoster", 12) ||
        hasPrefix(name, "PhotosRelive", 12) ||
        hasPrefix(name, "FitnessWidget", 13) ||
        hasPrefix(name, "PosterBoard", 11) ||
        hasPrefix(name, "AegirPoster", 11) ||
        hasPrefix(name, "InputUI", 7) ||
        hasPrefix(name, "Spotlight", 9) ||
        hasPrefix(name, "iconservices", 12) ||
        hasPrefix(name, "mediaanalysisd", 14) ||
        hasPrefix(name, "com.apple.MapKit", 16) ||
        hasPrefix(name, "MTLAssetUpgrader", 16) ||
        hasPrefix(name, "cameracaptured", 14) ||
        hasPrefix(name, "mediaserverd", 12) ||
        hasPrefix(name, "mediaplaybackd", 14) ||
        hasPrefix(name, "MobileNotes", 11) ||
        equalsExact(name, "Files") ||
        hasPrefix(name, "Preferences", 11) ||
        hasPrefix(name, "MobileCal", 9) ||
        hasPrefix(name, "Reminders", 9) ||
        hasPrefix(name, "MobileTimer", 11) ||
        equalsExact(name, "Calculator") ||
        equalsExact(name, "Weather") ||
        hasPrefix(name, "Shortcuts", 9)) {
        return KindLight;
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
    if (kind == KindHeavy) {
        return kOrderHeavy;
    }
    if (kind == KindLight) {
        return kOrderLight;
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
static_assert(kWindows[kSlots - 1].start + kWindows[kSlots - 1].bytes == kApertureEnd, "last window ends at 4 GiB");
static_assert(kWindows[0].bytes == 640ull << 20 && kWindows[1].bytes == 512ull << 20 &&
              kWindows[2].bytes == 384ull << 20 && kWindows[3].bytes == 256ull << 20 &&
              kWindows[4].bytes == 256ull << 20,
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
