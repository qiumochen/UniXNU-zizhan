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
 * moves unused headroom to the clients that actually ran out (F-01/F-03a, Phase 89 expansion, DU-176
 * Maps 512 MiB promotion, and 32-slot rebalance keeping backboardd at 640 MiB):
 *
 *   slot 0      640 MiB  backboardd (render server; 1.74x its largest recorded peak 367 MiB, +273 MiB headroom;
 *                        restored from 576 MiB after Phase 100C transient backboardd surface/texture OOM)
 *   slot 1      512 MiB  WebKit GPU process first (recorded peak 459 MiB)
 *   slot 2      256 MiB  SBRendererService first (1.41x its largest recorded peak 182 MiB across 1,029 closes, >2x 12-02 peak 126 MiB)
 *   slot 3      512 MiB  KindMaps first (Maps VectorKit; DU-176 upgraded 384 -> 512 MiB after Wave 1 live_peak=344/384 MiB texture OOM)
 *   slot 4      256 MiB  KindHeavy first (Photos / MobileSlideShow; concurrent residency with Maps)
 *   slots 5-7   128 MiB  3x foreground ordinary / widget-renderer apps first (SpringBoard, WidgetRenderer-Default,
 *                        third-party heavy; Phase 89 fixes Gate #3 WidgetRenderer 63/64 MiB SIGSEGV)
 *   slots 8-13   64 MiB  6x ordinary foreground apps (Camera, WeChat, KumoneIOS, SenPlayer, MobileSafari, Bilibili)
 *   slots 14-17  48 MiB  4x lightweight stock utilities (KindLight primary tier: Preferences, Notes, Cal, Reminders,
 *                        Contacts, Timer, Files, Calculator, ZizhanInstaller, ZizhanCompatSuite, Weather, Shortcuts)
 *   slots 18-31  32 MiB  14x background widgets/daemons & KindLight overflow (KindDaemon: cameracaptured,
 *                        PhotosPoster/Relive, FitnessWidget, PosterBoard, InputUI, Spotlight, MapKit,
 *                        mediaplaybackd, MediaRemoteUI)
 *
 * Total = 640 + 512 + 256 + 512 + 256 + 3*128 + 6*64 + 4*48 + 14*32 = 3584 MiB ([0x20000000, 0x100000000),
 * exact 16 MiB aligned, disjoint). Keeps 32-slot concurrency (> Gate #3 30 clients + Maps = 31 concurrent
 * and 15-App full residency = 31 concurrent) inside the exact same 32-bit IOVA aperture so the workload
 * never hits kIOReturnBusy (0xe00002d5; IOKit iokit_common_err(0x2d5) "Device Busy", not NoSpace).
 * Pure constants and picker: host-tested by zizhan-gpu-windows.cpp. */
#ifndef ZIZHAN_GPU_WINDOWS_H
#define ZIZHAN_GPU_WINDOWS_H

namespace zizhan_gpu_windows {

enum : unsigned { kSlots = 32, kNone = 32 };
struct Window { unsigned long long start, bytes; };

constexpr unsigned long long kApertureStart = 0x20000000ull;   /* below: CP/firmware buffers */
constexpr unsigned long long kApertureEnd = 0x100000000ull;    /* 32-bit IOVA context */

constexpr Window kWindows[kSlots] = {
    {0x20000000ull, 0x28000000ull},   /* 0: backboardd, 640 MiB (restored in UAT-19) */
    {0x48000000ull, 0x20000000ull},   /* 1: WebKit GPU, 512 MiB */
    {0x68000000ull, 0x10000000ull},   /* 2: SBRendererService, 256 MiB */
    {0x78000000ull, 0x20000000ull},   /* 3: KindMaps (Maps VectorKit), 512 MiB (DU-176) */
    {0x98000000ull, 0x10000000ull},   /* 4: KindHeavy (Photos / MobileSlideShow), 256 MiB */
    {0xA8000000ull, 0x08000000ull},   /* 5..7: 3x 128 MiB (SpringBoard, WidgetRenderer, foreground) */
    {0xB0000000ull, 0x08000000ull},
    {0xB8000000ull, 0x08000000ull},
    {0xC0000000ull, 0x04000000ull},   /* 8..13: 6x 64 MiB (ordinary foreground apps) */
    {0xC4000000ull, 0x04000000ull},
    {0xC8000000ull, 0x04000000ull},
    {0xCC000000ull, 0x04000000ull},
    {0xD0000000ull, 0x04000000ull},
    {0xD4000000ull, 0x04000000ull},
    {0xD8000000ull, 0x03000000ull},   /* 14..17: 4x 48 MiB (KindLight primary tier: stock utilities) */
    {0xDB000000ull, 0x03000000ull},
    {0xDE000000ull, 0x03000000ull},
    {0xE1000000ull, 0x03000000ull},
    {0xE4000000ull, 0x02000000ull},   /* 18..31: 14x 32 MiB (KindDaemon + KindLight overflow) */
    {0xE6000000ull, 0x02000000ull},
    {0xE8000000ull, 0x02000000ull},
    {0xEA000000ull, 0x02000000ull},
    {0xEC000000ull, 0x02000000ull},
    {0xEE000000ull, 0x02000000ull},
    {0xF0000000ull, 0x02000000ull},
    {0xF2000000ull, 0x02000000ull},
    {0xF4000000ull, 0x02000000ull},
    {0xF6000000ull, 0x02000000ull},
    {0xF8000000ull, 0x02000000ull},
    {0xFA000000ull, 0x02000000ull},
    {0xFC000000ull, 0x02000000ull},
    {0xFE000000ull, 0x02000000ull}};

enum Kind : unsigned {
    KindOther = 0,
    KindWeb = 1,
    KindRenderer = 2,
    KindLight = 3,
    KindHeavy = 4,
    KindDaemon = 5,
    KindMaps = 6
};

/* Search orders (slot 0 is the render server's and is decided by the caller). */
constexpr unsigned char kOrderOther[kSlots - 1] = {
    5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21,
    22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 4, 3, 2, 1};
constexpr unsigned char kOrderLight[kSlots - 1] = {
    14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31,
    8, 9, 10, 11, 12, 13, 5, 6, 7, 4, 3, 2, 1};
constexpr unsigned char kOrderDaemon[kSlots - 1] = {
    18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 14, 15, 16, 17,
    8, 9, 10, 11, 12, 13, 5, 6, 7, 4, 3, 2, 1};
constexpr unsigned char kOrderWeb[kSlots - 1] = {
    1, 2, 4, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21,
    22, 23, 24, 25, 26, 27, 28, 29, 30, 31};
constexpr unsigned char kOrderRenderer[kSlots - 1] = {
    2, 1, 4, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21,
    22, 23, 24, 25, 26, 27, 28, 29, 30, 31};
/* Heavy native graphics apps:
 * - Maps (KindMaps, DU-176): searches dedicated 512 MiB slot 3 first (Wave 1 v70 klog: Maps[387] lived
 *   108.4+s with 0 SIGABRT and live_peak=344/384 MiB, hitting 1x texture OutOfMemory(Device) with 40 MiB
 *   left; 512 MiB gives +168 MiB headroom), then 256 MiB slot 4.
 * - Photos / MobileSlideShow (KindHeavy): searches 256 MiB slot 4 first so launching Photos before Maps
 *   never steals slot 3 (512 MiB), then falls back to slot 3 (512 MiB). */
constexpr unsigned char kOrderMaps[kSlots - 1] = {
    3, 4, 5, 6, 7, 2, 1, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21,
    22, 23, 24, 25, 26, 27, 28, 29, 30, 31};
constexpr unsigned char kOrderHeavy[kSlots - 1] = {
    4, 3, 5, 6, 7, 2, 1, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21,
    22, 23, 24, 25, 26, 27, 28, 29, 30, 31};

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
    /* Maps (exact name so com.apple.MapKit.* stays KindDaemon): dedicated 512 MiB slot 3 (DU-176). */
    if (equalsExact(name, "Maps")) {
        return KindMaps;
    }
    /* Heavy foreground native Metal apps (exact names so PhotosPoster / PhotosReliveWidget stay KindDaemon).
     * Camera stays KindOther (verified smooth in 64 MiB) so Maps/Photos keep priority on slots 3..4. */
    if (equalsExact(name, "Photos") ||
        hasPrefix(name, "MobileSlideShow", 15)) {
        return KindHeavy;
    }
    /* Resident background/widget/poster/helper daemons (measured peaks <= 16 MiB: cameracaptured,
     * PhotosPoster/Relive, FitnessWidget, PosterBoard, InputUI, Spotlight, iconservices, MapKit,
     * MTLAssetUpgrader, mediaserverd, mediaplaybackd, MediaRemoteUI, photoanalysisd, videocodecd)
     * route to the 32 MiB KindDaemon tier first (slots 22..33) so heavy/foreground apps keep
     * 64/128/256/512 MiB windows and MediaRemoteUI never hits kIOReturnBusy (0xe00002d5; kIOReturnNoSpace, 0xe00002db, is only the no-free-slot mount path).
     * WidgetRenderer (Gate #3 peak 63 of 64 MiB -> SIGSEGV) and AegirPoster (peak 53 MiB) stay
     * KindOther (128/64 MiB). */
    if (hasPrefix(name, "PhotosPoster", 12) ||
        hasPrefix(name, "PhotosRelive", 12) ||
        hasPrefix(name, "FitnessWidget", 13) ||
        hasPrefix(name, "PosterBoard", 11) ||
        hasPrefix(name, "InputUI", 7) ||
        hasPrefix(name, "Spotlight", 9) ||
        hasPrefix(name, "iconservices", 12) ||
        hasPrefix(name, "com.apple.MapKit", 16) ||
        hasPrefix(name, "MTLAssetUpgrader", 16) ||
        hasPrefix(name, "cameracaptured", 14) ||
        hasPrefix(name, "mediaserverd", 12) ||
        hasPrefix(name, "mediaplaybackd", 14) ||
        hasPrefix(name, "MediaRemoteUI", 13) ||
        hasPrefix(name, "photoanalysisd", 14) ||
        hasPrefix(name, "videocodecd", 11)) {
        return KindDaemon;
    }
    /* Lightweight stock/utility apps (measured peaks <= 32 MiB: MobileNotes <= 32 MiB,
     * mediaanalysisd <= 27 MiB, ZizhanCompatSuite <= 25 MiB, plus Contacts/ZizhanInstaller/
     * Files/Preferences/MobileCal/Reminders/MobileTimer/Calculator/Weather/Shortcuts) route to
     * the 48 MiB KindLight tier first (slots 14..21) so Contacts/ZizhanInstaller never consume
     * 128 MiB foreground slots. */
    if (hasPrefix(name, "mediaanalysisd", 14) ||
        hasPrefix(name, "MobileNotes", 11) ||
        equalsExact(name, "Files") ||
        hasPrefix(name, "Preferences", 11) ||
        hasPrefix(name, "MobileCal", 9) ||
        hasPrefix(name, "Reminders", 9) ||
        equalsExact(name, "Contacts") ||
        hasPrefix(name, "MobileTimer", 11) ||
        equalsExact(name, "Calculator") ||
        equalsExact(name, "Weather") ||
        hasPrefix(name, "Shortcuts", 9) ||
        hasPrefix(name, "ZizhanInstaller", 15) ||
        hasPrefix(name, "ZizhanCompatSuit", 16)) {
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
    if (kind == KindMaps) {
        return kOrderMaps;
    }
    if (kind == KindHeavy) {
        return kOrderHeavy;
    }
    if (kind == KindLight) {
        return kOrderLight;
    }
    if (kind == KindDaemon) {
        return kOrderDaemon;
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

/* Host-task #30 probe: pure counters (no policy, no I/O) that tell "the window is really full of live mappings" from "the address peak
 * only ever climbed" (fragmentation / delayed reclaim). Phase 100C saw Maps (384 MiB) refuse with peak ~= window while nothing said how
 * much was live at the time. The user client calls onMap/onFree under the GPU lock (g.lock) next to the existing mapBo/freeBo code and
 * only reads the result; nothing here changes a window size, an allocation, a free or a refusal.
 *   peak_bytes       highest mapped end above the window start (monotonic; the old "peak ... of ... MiB")
 *   live_bytes       bytes of mappings alive right now, live_peak_bytes its high-water mark
 *   live_objs        mapped objects alive now, live_peak_objs its high-water mark
 * peak >> live_peak: the address range was consumed but is mostly free (fragmentation or late free); live_peak ~= window: truly full. */
constexpr unsigned kWatermarkLevels = 4;
constexpr unsigned kWatermarkPct[kWatermarkLevels] = {50u, 75u, 90u, 100u};
/* Windows below this never print a watermark line (the 32/48/64 MiB daemon and light tiers would only add log noise). */
constexpr unsigned long long kWatermarkMinWindow = 128ull << 20;

struct LiveWindow {
    unsigned long long window_bytes = 0;      /* 0: unrestricted (kernel client): no watermark ever */
    unsigned long long peak_bytes = 0;
    unsigned long long live_bytes = 0;
    unsigned long long live_peak_bytes = 0;
    unsigned long long last_req_bytes = 0;    /* bytes of the latest refused BoAlloc or out-of-window map */
    unsigned live_objs = 0;
    unsigned live_peak_objs = 0;
    unsigned refused = 0;                     /* refused BoAllocs */
    unsigned overflow = 0;                    /* mappings that fell outside the window */
    unsigned underflow = 0;                   /* frees of more bytes/objects than were live: an accounting bug, never wrapped */
    unsigned fired = 0;                       /* bit i: watermark level i was already reported */

    void reset(unsigned long long window)
    {
        *this = LiveWindow();
        window_bytes = window;
    }

    /* Smallest peak (bytes) that counts as pct percent of the window: ceil(window * pct / 100) without overflowing 64 bits. */
    static unsigned long long threshold(unsigned long long window, unsigned pct)
    {
        return window / 100ull * pct + (window % 100ull * pct + 99ull) / 100ull;
    }

    /* Bits of the levels peak_bytes has reached that were not reported yet; marks them reported, so each level fires once. */
    unsigned crossed()
    {
        if (window_bytes == 0) {
            return 0;
        }
        unsigned mask = 0;
        for (unsigned i = 0; i < kWatermarkLevels; ++i) {
            if (!(fired & (1u << i)) && peak_bytes >= threshold(window_bytes, kWatermarkPct[i])) {
                mask |= 1u << i;
            }
        }
        fired |= mask;
        return mask;
    }

    /* A mapping of bytes now lives; extent is its end above the window start. Returns the newly crossed watermark bits. */
    unsigned onMap(unsigned long long bytes, unsigned long long extent)
    {
        const unsigned long long room = ~0ull - live_bytes;
        live_bytes = bytes > room ? ~0ull : live_bytes + bytes;
        if (live_objs != ~0u) {
            ++live_objs;
        }
        if (live_bytes > live_peak_bytes) {
            live_peak_bytes = live_bytes;
        }
        if (live_objs > live_peak_objs) {
            live_peak_objs = live_objs;
        }
        if (extent > peak_bytes) {
            peak_bytes = extent;
        }
        return crossed();
    }

    /* A mapping of bytes was unmapped and released. Never wraps below zero. */
    void onFree(unsigned long long bytes)
    {
        if (bytes > live_bytes || live_objs == 0) {
            if (underflow != ~0u) {
                ++underflow;
            }
        }
        live_bytes = bytes >= live_bytes ? 0 : live_bytes - bytes;
        if (live_objs != 0) {
            --live_objs;
        }
    }

    void onRefused(unsigned long long bytes)
    {
        if (refused != ~0u) {
            ++refused;
        }
        last_req_bytes = bytes;
    }

    void onOverflow(unsigned long long bytes)
    {
        if (overflow != ~0u) {
            ++overflow;
        }
        last_req_bytes = bytes;
    }

    /* Whether this window is big enough for the one-line watermark log. */
    bool logEligible() const { return window_bytes >= kWatermarkMinWindow; }

    /* The highest level (percent) in a crossed() mask, 0 for none. */
    static unsigned highestPct(unsigned mask)
    {
        unsigned pct = 0;
        for (unsigned i = 0; i < kWatermarkLevels; ++i) {
            if (mask & (1u << i)) {
                pct = kWatermarkPct[i];
            }
        }
        return pct;
    }
};

static_assert(kWindows[0].start == kApertureStart, "first window starts above the CP/firmware buffers");
static_assert(kWindows[kSlots - 1].start + kWindows[kSlots - 1].bytes == kApertureEnd, "last window ends at 4 GiB");
static_assert(kWindows[0].bytes == 640ull << 20 && kWindows[1].bytes == 512ull << 20 &&
              kWindows[2].bytes == 256ull << 20 && kWindows[3].bytes == 512ull << 20 &&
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
