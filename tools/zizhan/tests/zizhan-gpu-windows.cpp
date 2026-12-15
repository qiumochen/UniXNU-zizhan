// SPDX-License-Identifier: BSD-2-Clause-Patent
// zizhan F-01 / F-03a host regression: GPU client IOVA windows and slot admission (ZizhanGpuWindows.h).
// Replays the 12-02 attended klog facts without a phone: WebKit's GPU process peaked at 254 of its 256 MiB
// window (then OutOfMemory(Device) and a CoreAnimation Metal pipeline abort), SBRendererService peaked at
// 126 of 128 MiB (Control Center blur imports refused), backboardd's recorded peak is 367 MiB.
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "ZizhanGpuWindows.h"

using namespace zizhan_gpu_windows;

static void check_layout(void)
{
    unsigned long long previous_end = kApertureStart, total = 0;
    for (unsigned i = 0; i < kSlots; ++i) {
        const Window &w = kWindows[i];
        assert(w.bytes != 0);
        assert((w.start & 0xFFFFull) == 0 && (w.bytes & 0xFFFFull) == 0);   // 64 KiB aligned
        assert(w.start >= previous_end);                                     // sorted and disjoint
        assert(w.start - previous_end < (1ull << 20));                       // gaps < 1 MiB
        assert(w.start + w.bytes <= kApertureEnd);
        previous_end = w.start + w.bytes;
        total += w.bytes;
    }
    assert(previous_end == kApertureEnd);
    // The whole client aperture [512 MiB, 4 GiB) stays in use (exact 3584 MiB, 64 MiB aligned).
    assert(total == kApertureEnd - kApertureStart);
    for (unsigned i = 0; i < kSlots; ++i) {
        assert((kWindows[i].start & ((64ull << 20) - 1ull)) == 0);
        assert((kWindows[i].bytes & ((64ull << 20) - 1ull)) == 0);
    }
    // backboardd recorded peak 367 MiB keeps >= 1.74x (+273 MiB) headroom at 640 MiB.
    assert(kWindows[0].bytes == (640ull << 20) && kWindows[0].bytes > (367ull << 20) + (256ull << 20));
    // 12-02 klog peaks must fit with headroom in the windows the clients now search first.
    assert(kWindows[1].bytes > (254ull << 20) + (128ull << 20));   // WebKit GPU (512 MiB)
    assert(kWindows[2].bytes > 2ull * (126ull << 20));             // SBRendererService (384 MiB)
    // Phase 78: dual 256 MiB heavy slots (3..4) for concurrent Photos + Maps residency.
    assert(kWindows[3].bytes == (256ull << 20) && kWindows[4].bytes == (256ull << 20));
    // Every client window keeps at least 64 MiB (slots 0..7 keep >= 128 MiB).
    for (unsigned i = 0; i < kSlots; ++i) {
        assert(kWindows[i].bytes >= (i < 8 ? (128ull << 20) : (64ull << 20)));
    }
}

static unsigned take(const char *name, bool *taken)
{
    const unsigned slot = pick(name, taken);
    if (slot != kNone) {
        assert(slot < kSlots && !taken[slot]);
        taken[slot] = true;
    }
    return slot;
}

static void check_orders(void)
{
    const unsigned char *orders[5] = {kOrderOther, kOrderLight, kOrderWeb, kOrderRenderer, kOrderHeavy};
    for (const unsigned char *order : orders) {
        bool seen[kSlots] = {};
        for (unsigned i = 0; i < kSlots - 1; ++i) {
            assert(order[i] >= 1 && order[i] < kSlots && !seen[order[i]]);
            seen[order[i]] = true;
        }
        assert(!seen[0]);
    }
}

static void check_kinds(void)
{
    assert(kindOf("com.apple.WebKit.GP") == KindWeb);          // proc_selfname into char[20]
    assert(kindOf("com.apple.WebKit.GPU") == KindWeb);
    assert(kindOf("com.apple.WebKit") == KindWeb);
    assert(kindOf("SBRendererService") == KindRenderer);
    assert(kindOf("SBRendererServic") == KindRenderer);       // 16-character p_comm
    assert(kindOf("Photos") == KindHeavy);
    assert(kindOf("MobileSlideShow") == KindHeavy);
    assert(kindOf("Maps") == KindHeavy);
    assert(kindOf("Camera") == KindOther);
    assert(kindOf("PhotosPoster") == KindLight);
    assert(kindOf("PhotosReliveWidget") == KindLight);
    assert(kindOf("WidgetRenderer_Defa") == KindLight);
    assert(kindOf("PosterBoard") == KindLight);
    assert(kindOf("InputUI") == KindLight);
    assert(kindOf("mediaanalysisd-serv") == KindLight);
    assert(kindOf("cameracaptured") == KindLight);
    assert(kindOf("mediaserverd") == KindLight);
    assert(kindOf("mediaplaybackd") == KindLight);
    assert(kindOf("MobileNotes") == KindLight);
    assert(kindOf("Files") == KindLight);
    assert(kindOf("Preferences") == KindLight);
    assert(kindOf("MobileCal") == KindLight);
    assert(kindOf("Reminders") == KindLight);
    assert(kindOf("MobileTimer") == KindLight);
    assert(kindOf("Calculator") == KindLight);
    assert(kindOf("Weather") == KindLight);
    assert(kindOf("Shortcuts") == KindLight);
    assert(kindOf("SpringBoard") == KindOther);
    assert(kindOf("MobileSafari") == KindOther);
    assert(kindOf("WeChat") == KindOther);
    assert(kindOf("com.apple.WebKi") == KindOther);
    assert(kindOf("SBRenderer") == KindOther);
    assert(kindOf("") == KindOther);
    assert(kindOf(nullptr) == KindOther);
}

static void check_pick(void)
{
    bool taken[kSlots] = {};
    // Render server first, exact name only.
    assert(pick("backboardd2", taken) != 0);
    assert(take("backboardd", taken) == 0);
    // A second render-server connection searches as an ordinary client (slot 5 = 128 MiB).
    assert(pick("backboardd", taken) == 5);
    // WebKit GPU -> 512 MiB, SBRendererService -> 384 MiB.
    assert(take("com.apple.WebKit.GP", taken) == 1);
    assert(take("SBRendererService", taken) == 2);
    // Extra WebKit GPU processes spill to dual 256 MiB slots 3 & 4, then 128 MiB slots.
    assert(take("com.apple.WebKit.GP", taken) == 3);
    assert(take("com.apple.WebKit.GP", taken) == 4);
    // Foreground apps take all 3x 128 MiB slots (5, 6, 7), while KindLight takes 64 MiB (8+).
    assert(take("SpringBoard", taken) == 5);
    assert(take("WeChat", taken) == 6);
    assert(take("bili-universal", taken) == 7);
    for (unsigned s = 8; s < kSlots; ++s) {
        assert(take("FitnessWidget", taken) == s);
    }
    assert(pick("Maps", taken) == kNone);
    assert(pick("backboardd", taken) == kNone);

    // SBRendererService prefers 384 MiB even when WebKit is absent; then 512 MiB when 384 is taken.
    bool t2[kSlots] = {};
    t2[0] = true;
    assert(take("SBRendererServic", t2) == 2);
    assert(take("SBRendererService", t2) == 1);
    assert(take("SBRendererService", t2) == 3);
}

// Replay DU-06 multitasking stress: 10 resident system daemons + 8 foreground apps + WebKit +
// SBRendererService (21 live clients total) must all be admitted without hitting kIOReturnNoSpace,
// while KindLight daemons stay in the 64 MiB tier so foreground apps keep 128/256/512 MiB windows.
static void check_attended_1202_and_du06(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    const char *light[] = {"WidgetRenderer_Defa", "PhotosPosterProvide", "FitnessWidget",
                           "PosterBoard", "InputUI", "Spotlight", "iconservicesagent",
                           "mediaanalysisd-serv", "com.apple.MapKit.Sn", "MTLAssetUpgraderD"};
    for (const char *name : light) {
        const unsigned slot = take(name, taken);
        assert(slot >= 8 && slot < kSlots);
    }
    // All 3 foreground 128 MiB windows plus 512/384/2x256 MiB large windows remain free!
    assert(!taken[1] && !taken[2] && !taken[3] && !taken[4] && !taken[5] && !taken[6] && !taken[7]);
    const unsigned web = take("com.apple.WebKit.GP", taken);
    const unsigned renderer = take("SBRendererService", taken);
    assert(web == 1 && renderer == 2);
    assert(kWindows[web].bytes == 512ull << 20 && kWindows[renderer].bytes == 384ull << 20);

    const char *apps[] = {"SpringBoard", "WeChat", "bili-universal", "discover",
                          "SenPlayer", "Kumone", "Camera", "MobileSafari",
                          "Preferences", "MobileNotes", "MobileSlideShow", "Files"};
    for (unsigned i = 0; i < sizeof(apps) / sizeof(apps[0]); ++i) {
        const unsigned slot = take(apps[i], taken);
        assert(slot != kNone);
        if (i < 3) {
            assert(slot >= 5 && slot <= 7 && kWindows[slot].bytes == (128ull << 20));
        }
        if (strcmp(apps[i], "MobileSlideShow") == 0) {
            assert(slot == 3 && kWindows[slot].bytes == (256ull << 20));
        }
    }
    // Maps concurrently lands on the second 256 MiB slot 4 before kSlots=26 is full.
    const unsigned s_maps = take("Maps", taken);
    assert(s_maps == 4 && kWindows[s_maps].bytes == (256ull << 20));
    assert(pick("Stocks", taken) == kNone);
}

// BO pool fallback (PongAdrenoCp.cpp, OBS-03): 1536 -> 1408 -> 1280 -> 1152 -> 1024 -> 896 -> 768 -> 640 -> 512 -> 256 ... 16, then stop.
static void check_pool_steps(void)
{
    const unsigned expected[] = {1536, 1408, 1280, 1152, 1024, 896, 768, 640, 512, 256, 128, 64, 32, 16};
    unsigned n = 0;
    for (unsigned mib = 1536; mib >= 16; mib = zizhan_gpu_pool_next(mib)) {
        assert(n < sizeof expected / sizeof expected[0] && mib == expected[n]);
        ++n;
    }
    assert(n == sizeof expected / sizeof expected[0]);
    // A 1536 MiB miss with 1024 MiB still available lands cleanly on 1024, never dropping straight to 512.
    unsigned mib = 1536, granted = 0;
    for (; mib >= 16; mib = zizhan_gpu_pool_next(mib)) {
        if (mib <= 1024) {
            granted = mib;
            break;
        }
    }
    assert(granted == 1024);
    // Odd sizes above 512 step down by 128 and clamp at 512; the old 768 request keeps its old path.
    assert(zizhan_gpu_pool_next(600) == 512 && zizhan_gpu_pool_next(768) == 640);
    assert(zizhan_gpu_pool_next(16) == 8 && zizhan_gpu_pool_next(0) == 0);
}

// DU-194: 26-slot concurrent client churn, KindLight eviction pressure & abnormal-exit zero-slot-leak stress
static void check_slot_churn_and_crash_reclaim(void)
{
    bool taken[kSlots] = {};
    unsigned slot_of[kSlots] = {};
    for (unsigned i = 0; i < kSlots; ++i) {
        slot_of[i] = kNone;
    }
    const char *pool_names[10] = {
        "backboardd", "com.apple.WebKit.GP", "SBRendererService",
        "SpringBoard", "WeChat", "bili-universal", "SenPlayer",
        "WidgetRenderer_Defa", "InputUI", "PosterBoard"
    };
    unsigned active = 0;
    unsigned rng = 0x9e3779b9u;
    /* Anchor backboardd in slot 0 (slots 1..25 serve all other 25 concurrent clients). */
    const unsigned bb_slot = take("backboardd", taken);
    assert(bb_slot == 0);
    slot_of[active++] = bb_slot;
    for (unsigned step = 0; step < 1000; ++step) {
        rng = rng * 1664525u + 1013904223u;
        const bool do_alloc = (active < 4) || ((active < kSlots) && ((rng & 3u) != 0u));
        if (do_alloc) {
            const char *nm = pool_names[1u + ((rng >> 8) % 9u)];
            const unsigned s = pick(nm, taken);
            assert(s != kNone && s >= 1 && s < kSlots && !taken[s]);
            taken[s] = true;
            slot_of[active++] = s;
        } else {
            /* Simulate abnormal process exit releasing an arbitrary non-backboardd live slot */
            const unsigned victim = 1u + ((rng >> 12) % (active - 1u));
            const unsigned s = slot_of[victim];
            assert(s >= 1 && s < kSlots && taken[s]);
            taken[s] = false;
            slot_of[victim] = slot_of[--active];
            slot_of[active] = kNone;
        }
        /* Invariant: number of true entries in taken[] always equals active */
        unsigned cnt = 0;
        for (unsigned i = 0; i < kSlots; ++i) {
            if (taken[i]) {
                ++cnt;
            }
        }
        assert(cnt == active);
    }
    /* Tear down all remaining clients -> zero slot leaks, WebKit still gets 512 MiB slot 1 */
    while (active > 0) {
        const unsigned s = slot_of[--active];
        taken[s] = false;
    }
    for (unsigned i = 0; i < kSlots; ++i) {
        assert(!taken[i]);
    }
    assert(take("backboardd", taken) == 0);
    assert(take("com.apple.WebKit.GP", taken) == 1);
    assert(take("SBRendererService", taken) == 2);
}

static void check_du260_oom_degradation_priority(void)
{
    /* DU-260: Under 26-client full-slot saturation + sudden large-texture pressure,
     * critical UI/compositor clients (backboardd, WebKit.GPU, SBRendererService, SpringBoard)
     * MUST retain their high-capacity slots while KindLight / background daemons stay confined
     * to 64 MiB light slots and cleanly yield slots on eviction. */
    bool taken[kSlots] = {};
    const unsigned s_bb = take("backboardd", taken);
    const unsigned s_wk = take("com.apple.WebKit.GP", taken);
    const unsigned s_sb = take("SBRendererService", taken);
    const unsigned s_wk2 = take("com.apple.WebKit.GP", taken);
    const unsigned s_photos = take("Photos", taken);
    const unsigned s_sp = take("SpringBoard", taken);
    assert(s_bb == 0 && s_wk == 1 && s_sb == 2 && s_wk2 == 3 && s_photos == 4 && s_sp == 5);
    assert(kWindows[s_bb].bytes == (640ull << 20) && kWindows[s_wk].bytes == (512ull << 20) &&
           kWindows[s_sb].bytes == (384ull << 20) && kWindows[s_wk2].bytes == (256ull << 20) &&
           kWindows[s_photos].bytes == (256ull << 20) && kWindows[s_sp].bytes == (128ull << 20));

    /* Fill remaining 2x 128 MiB foreground + 18x 64 MiB KindLight clients */
    unsigned light_slots[kSlots];
    unsigned n_light = 0;
    for (unsigned i = 0; i < 2; ++i) {
        const unsigned sf = take("MobileSafari", taken);
        assert(sf != kNone && kWindows[sf].bytes == (128ull << 20));
    }
    for (unsigned i = 0; i < 18; ++i) {
        const unsigned sl = take("FitnessWidget", taken);
        assert(sl != kNone && kWindows[sl].bytes == (64ull << 20));
        light_slots[n_light++] = sl;
    }
    /* All 26 slots saturated: extra low-priority daemon must be denied (kNone), never displacing UI */
    assert(take("Spotlight", taken) == kNone);
    assert(taken[s_bb] && taken[s_wk] && taken[s_sb] && taken[s_wk2] && taken[s_photos] && taken[s_sp]);

    /* Evict 2 KindLight clients -> new foreground bursts reuse light slots without touching 0..5 */
    taken[light_slots[0]] = false;
    taken[light_slots[1]] = false;
    const unsigned r1 = take("Camera", taken);
    const unsigned r2 = take("MobileSlideShow", taken);
    assert(r1 == light_slots[0] && r2 == light_slots[1]);
    assert(taken[s_bb] && taken[s_wk] && taken[s_sb] && taken[s_wk2] && taken[s_photos] && taken[s_sp]);

    /* Verify OOM pool step-down monotonically degrades from 1024 MiB down to 16 MiB without cycling */
    unsigned prev_mib = 1024u;
    unsigned steps = 0u;
    while (prev_mib > 16u) {
        const unsigned next_mib = zizhan_gpu_pool_next(prev_mib);
        assert(next_mib < prev_mib && next_mib >= 16u);
        prev_mib = next_mib;
        ++steps;
        assert(steps < 32u);
    }
    assert(prev_mib == 16u);
}

// Replay 2026-12-11 Wave B2 + Phase 77 klogs: even with 18 third-party apps saturating all 128 MiB
// slots (5..7) plus 15x 64 MiB slots, launching BOTH Photos and Maps concurrently MUST land on
// dual 256 MiB slots 3 and 4 while PhotosPoster/PhotosReliveWidget stay in 64 MiB slots.
static void check_photos_256m_multitask_isolation(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    assert(take("com.apple.WebKit.GP", taken) == 1);
    assert(take("SBRendererService", taken) == 2);
    for (unsigned i = 0; i < 18; ++i) {
        const unsigned s = take("ThirdPartyApp", taken);
        assert(s != kNone && s != 3 && s != 4);
    }
    const unsigned sp = take("Photos", taken);
    assert(sp == 3 && kWindows[sp].bytes == (256ull << 20));
    const unsigned sm = take("Maps", taken);
    assert(sm == 4 && kWindows[sm].bytes == (256ull << 20));
    const unsigned sw = take("PhotosReliveWidget", taken);
    assert(sw >= 8 && kWindows[sw].bytes == (64ull << 20));
}

static void check_du441_100_cycle_heavy_app_never_downgrades(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    assert(take("com.apple.WebKit.GP", taken) == 1);
    assert(take("SBRendererService", taken) == 2);
    for (unsigned cycle = 0u; cycle < 100u; ++cycle) {
        /* Saturate 20 ordinary apps + widgets */
        unsigned tmp[20];
        unsigned cnt = 0u;
        for (unsigned i = 0u; i < 20u; ++i) {
            const unsigned s = take((i & 1u) ? "Bilibili" : "ThirdPartyApp", taken);
            if (s != kNone) {
                assert(s != 3u && s != 4u); /* slots 3..4 reserved for KindHeavy */
                tmp[cnt++] = s;
            }
        }
        /* Photos and Maps concurrently must BOTH land on 256 MiB slots 3..4, never 128/64 MiB */
        const unsigned sh1 = take((cycle & 1u) ? "Maps" : "Photos", taken);
        const unsigned sh2 = take((cycle & 1u) ? "Photos" : "Maps", taken);
        assert(sh1 == 3u && kWindows[sh1].bytes == (256ull << 20));
        assert(sh2 == 4u && kWindows[sh2].bytes == (256ull << 20));
        taken[sh1] = false;
        taken[sh2] = false;
        /* Crash-reclaim half or all ordinary slots */
        for (unsigned i = 0u; i < cnt; ++i) {
            taken[tmp[i]] = false;
        }
    }
    /* High-priority UI/WebKit slots 0..2 stayed intact across all 100 cycles */
    assert(taken[0] && taken[1] && taken[2] && !taken[3] && !taken[4]);
}

// Replay Phase 77 Wave 2 DU-176 live 15-app launch order: in v60, Photos took the sole 256 MiB
// slot 3 and Maps got 128 MiB slot 6, peaking at 127 of 128 MiB -> SIGABRT on revisit. In v61,
// dual 256 MiB slots 3..4 guarantee Photos (slot 3) AND Maps (slot 4) BOTH receive 256 MiB
// concurrently while SpringBoard/MobileSafari/bili-universal keep 128 MiB (slots 5..7) and all
// lightweight stock utilities stay in 64 MiB (slots 8..25) with zero slot rejections.
static void check_phase78_du176_apps15_photos_and_maps_both_256m(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    assert(take("cameracaptured", taken) >= 8);
    assert(take("SpringBoard", taken) == 5);
    assert(take("WidgetRenderer_Defa", taken) >= 8);
    assert(take("FitnessWidget", taken) >= 8);
    assert(take("PhotosPosterProvide", taken) >= 8);
    assert(take("PhotosReliveWidget", taken) >= 8);
    assert(take("SBRendererService", taken) == 2);
    assert(take("MobileSafari", taken) == 6);
    assert(take("com.apple.WebKit.GP", taken) == 1);

    const unsigned s_notes = take("MobileNotes", taken);
    const unsigned s_files = take("Files", taken);
    assert(s_notes >= 8 && kWindows[s_notes].bytes == (64ull << 20));
    assert(s_files >= 8 && kWindows[s_files].bytes == (64ull << 20));

    const unsigned s_photos = take("Photos", taken);
    assert(s_photos == 3 && kWindows[s_photos].bytes == (256ull << 20));

    const unsigned s_prefs = take("Preferences", taken);
    assert(s_prefs >= 8 && kWindows[s_prefs].bytes == (64ull << 20));

    const unsigned s_mapkit = take("com.apple.MapKit.Sn", taken);
    assert(s_mapkit >= 8 && kWindows[s_mapkit].bytes == (64ull << 20));

    const unsigned s_maps = take("Maps", taken);
    assert(s_maps == 4 && kWindows[s_maps].bytes == (256ull << 20));

    const char *rest_light[] = {"mediaplaybackd", "MobileCal", "Reminders", "MobileTimer"};
    for (const char *nm : rest_light) {
        const unsigned sl = take(nm, taken);
        assert(sl >= 8 && kWindows[sl].bytes == (64ull << 20));
    }

    const unsigned s_bili = take("bili-universal", taken);
    assert(s_bili == 7 && kWindows[s_bili].bytes == (128ull << 20));

    const char *rest_apps[] = {"discover", "SenPlayer", "WeChat", "ZizhanCompatSuite", "ZizhanInstaller"};
    for (const char *nm : rest_apps) {
        const unsigned sa = take(nm, taken);
        assert(sa != kNone);
    }
}

int main(void)
{
    check_layout();
    check_orders();
    check_kinds();
    check_pick();
    check_attended_1202_and_du06();
    check_pool_steps();
    check_slot_churn_and_crash_reclaim();
    check_du260_oom_degradation_priority();
    check_photos_256m_multitask_isolation();
    check_du441_100_cycle_heavy_app_never_downgrades();
    check_phase78_du176_apps15_photos_and_maps_both_256m();
    puts("PASS zizhan-gpu-windows: 26 disjoint 32-bit windows (640/512/384/2x256/3x128/18x64 MiB), "
         "1000-step churn + DU-260 OOM priority + Photos+Maps dual 256 MiB KindHeavy zero-leak, "
         "WebKit GPU -> 512 MiB, SBRendererService -> 384 MiB");
    return 0;
}
