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
    // The whole client aperture [512 MiB, 4 GiB) stays in use (exact 3584 MiB, 16 MiB aligned).
    assert(total == kApertureEnd - kApertureStart);
    for (unsigned i = 0; i < kSlots; ++i) {
        assert((kWindows[i].start & ((16ull << 20) - 1ull)) == 0);
        assert((kWindows[i].bytes & ((16ull << 20) - 1ull)) == 0);
    }
    // backboardd recorded peak 367 MiB keeps >= 1.74x (+273 MiB) headroom at 640 MiB (UAT-19 restore).
    assert(kSlots == 32);
    assert(kWindows[0].bytes == (640ull << 20) && kWindows[0].bytes > (367ull << 20) + (256ull << 20));
    // 12-02 klog peaks must fit with headroom in the windows the clients now search first.
    assert(kWindows[1].bytes == (512ull << 20) && kWindows[1].bytes > (254ull << 20) + (128ull << 20));   // WebKit GPU (512 MiB)
    assert(kWindows[2].bytes == (256ull << 20) && kWindows[2].bytes > 2ull * (126ull << 20));             // SBRendererService (256 MiB > 1.40x peak 182 MiB)
    // DU-176 v71: dedicated 512 MiB slot 3 for Maps (Wave 1 live_peak=344/384 MiB + 64 MiB RT) + 256 MiB slot 4 for Photos.
    assert(kWindows[3].bytes == (512ull << 20) && kWindows[3].bytes > (344ull << 20) + (128ull << 20));
    assert(kWindows[4].bytes == (256ull << 20));
    // Phase 89 + DU-176 v71 tier invariants: 0..7 >= 128 MiB, 8..13 == 64 MiB, 14..17 == 48 MiB, 18..31 == 32 MiB.
    for (unsigned i = 0; i < kSlots; ++i) {
        if (i < 8) {
            assert(kWindows[i].bytes >= (128ull << 20));
        } else if (i < 14) {
            assert(kWindows[i].bytes == (64ull << 20));
        } else if (i < 18) {
            assert(kWindows[i].bytes == (48ull << 20));
        } else {
            assert(kWindows[i].bytes == (32ull << 20));
        }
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
    const unsigned char *orders[7] = {
        kOrderOther, kOrderLight, kOrderDaemon, kOrderWeb, kOrderRenderer, kOrderHeavy, kOrderMaps};
    for (const unsigned char *order : orders) {
        bool seen[kSlots] = {};
        for (unsigned i = 0; i < kSlots - 1; ++i) {
            assert(order[i] >= 1 && order[i] < kSlots && !seen[order[i]]);
            seen[order[i]] = true;
        }
        assert(!seen[0]);
    }
    assert(orderFor(KindOther) == kOrderOther);
    assert(orderFor(KindWeb) == kOrderWeb);
    assert(orderFor(KindRenderer) == kOrderRenderer);
    assert(orderFor(KindLight) == kOrderLight);
    assert(orderFor(KindHeavy) == kOrderHeavy);
    assert(orderFor(KindDaemon) == kOrderDaemon);
    assert(orderFor(KindMaps) == kOrderMaps);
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
    assert(kindOf("Maps") == KindMaps);                       // DU-176 Plan A: dedicated 384 MiB slot 3
    assert(kindOf("MapsWidget") == KindOther);                // non-exact name must not claim slot 3
    assert(kindOf("Camera") == KindOther);
    assert(kindOf("WidgetRenderer_Defa") == KindOther);       // Phase 89: promoted to 128 MiB tier (fixes 63/64M SIGSEGV)
    assert(kindOf("AegirPoster") == KindOther);               // measured peak 53 MiB -> needs >= 64 MiB
    assert(kindOf("PhotosPoster") == KindDaemon);
    assert(kindOf("PhotosReliveWidget") == KindDaemon);
    assert(kindOf("FitnessWidget") == KindDaemon);
    assert(kindOf("PosterBoard") == KindDaemon);
    assert(kindOf("InputUI") == KindDaemon);
    assert(kindOf("Spotlight") == KindDaemon);
    assert(kindOf("iconservicesagent") == KindDaemon);
    assert(kindOf("com.apple.MapKit.Sn") == KindDaemon);
    assert(kindOf("MTLAssetUpgraderD") == KindDaemon);
    assert(kindOf("cameracaptured") == KindDaemon);
    assert(kindOf("mediaserverd") == KindDaemon);
    assert(kindOf("mediaplaybackd") == KindDaemon);
    assert(kindOf("MediaRemoteUI") == KindDaemon);
    assert(kindOf("photoanalysisd") == KindDaemon);
    assert(kindOf("videocodecd") == KindDaemon);
    assert(kindOf("mediaanalysisd-serv") == KindLight);
    assert(kindOf("MobileNotes") == KindLight);
    assert(kindOf("Files") == KindLight);
    assert(kindOf("Preferences") == KindLight);
    assert(kindOf("MobileCal") == KindLight);
    assert(kindOf("Reminders") == KindLight);
    assert(kindOf("Contacts") == KindLight);                  // Phase 89: reclaimed from 128 MiB -> 48 MiB
    assert(kindOf("MobileTimer") == KindLight);
    assert(kindOf("Calculator") == KindLight);
    assert(kindOf("Weather") == KindLight);
    assert(kindOf("Shortcuts") == KindLight);
    assert(kindOf("ZizhanInstaller") == KindLight);           // Phase 89: reclaimed from 128 MiB -> 48 MiB
    assert(kindOf("ZizhanCompatSuite") == KindLight);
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
    // WebKit GPU -> 512 MiB, SBRendererService -> 256 MiB.
    assert(take("com.apple.WebKit.GP", taken) == 1);
    assert(take("SBRendererService", taken) == 2);
    // Extra WebKit GPU processes spill to 256 MiB slot 4 first (preserving Maps's 384 MiB slot 3), then slot 3.
    assert(take("com.apple.WebKit.GP", taken) == 4);
    assert(take("com.apple.WebKit.GP", taken) == 3);
    // Foreground apps take all 3x 128 MiB slots (5, 6, 7), then 6x 64 MiB (8..13).
    assert(take("SpringBoard", taken) == 5);
    assert(take("WidgetRenderer_Defa", taken) == 6);
    assert(take("bili-universal", taken) == 7);
    for (unsigned s = 8; s < 14; ++s) {
        assert(take("WeChat", taken) == s);
    }
    // KindLight takes 4x 48 MiB slots (14..17), KindDaemon takes 14x 32 MiB slots (18..31).
    for (unsigned s = 14; s < 18; ++s) {
        assert(take("Contacts", taken) == s);
    }
    for (unsigned s = 18; s < kSlots; ++s) {
        assert(take("FitnessWidget", taken) == s);
    }
    assert(pick("Maps", taken) == kNone);
    assert(pick("backboardd", taken) == kNone);

    // SBRendererService prefers 256 MiB slot 2 even when WebKit is absent; then 512 MiB slot 1, then slot 4, then slot 3.
    bool t2[kSlots] = {};
    t2[0] = true;
    assert(take("SBRendererServic", t2) == 2);
    assert(take("SBRendererService", t2) == 1);
    assert(take("SBRendererService", t2) == 4);
    assert(take("SBRendererService", t2) == 3);
}

// Replay DU-06 multitasking stress: resident system daemons + foreground apps + WebKit +
// SBRendererService must all be admitted without hitting kIOReturnNoSpace, while KindDaemon/KindLight
// stay in 32/48 MiB tiers and WidgetRenderer_Defa receives a 128 MiB window.
static void check_attended_1202_and_du06(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    const char *daemons[] = {"PhotosPosterProvide", "FitnessWidget",
                             "PosterBoard", "InputUI", "Spotlight", "iconservicesagent",
                             "com.apple.MapKit.Sn", "MTLAssetUpgraderD", "MediaRemoteUI"};
    for (const char *name : daemons) {
        const unsigned slot = take(name, taken);
        assert(slot >= 18 && slot < kSlots && kWindows[slot].bytes == (32ull << 20));
    }
    const unsigned s_ma = take("mediaanalysisd-serv", taken);
    assert(s_ma >= 14 && s_ma < 18 && kWindows[s_ma].bytes == (48ull << 20));
    // All 3 foreground 128 MiB + 6x 64 MiB + 512/256/512/256 MiB large windows remain free!
    for (unsigned s = 1; s <= 13; ++s) {
        assert(!taken[s]);
    }
    const unsigned web = take("com.apple.WebKit.GP", taken);
    const unsigned renderer = take("SBRendererService", taken);
    assert(web == 1 && renderer == 2);
    assert(kWindows[web].bytes == (512ull << 20) && kWindows[renderer].bytes == (256ull << 20));

    const unsigned s_sb = take("SpringBoard", taken);
    const unsigned s_wr = take("WidgetRenderer_Defa", taken);
    const unsigned s_bili = take("bili-universal", taken);
    assert(s_sb == 5 && s_wr == 6 && s_bili == 7);
    assert(kWindows[s_wr].bytes == (128ull << 20));

    const char *apps[] = {"WeChat", "discover", "SenPlayer", "KumoneIOS", "Camera", "MobileSafari",
                          "Preferences", "MobileNotes", "Contacts", "ZizhanInstaller",
                          "MobileSlideShow", "Files"};
    for (unsigned i = 0; i < sizeof(apps) / sizeof(apps[0]); ++i) {
        const unsigned slot = take(apps[i], taken);
        assert(slot != kNone);
        if (strcmp(apps[i], "MobileSlideShow") == 0) {
            assert(slot == 4 && kWindows[slot].bytes == (256ull << 20));
        }
    }
    // Maps concurrently lands on dedicated 512 MiB slot 3 with free daemon slots remaining.
    const unsigned s_maps = take("Maps", taken);
    assert(s_maps == 3 && kWindows[s_maps].bytes == (512ull << 20));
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
    /* DU-260: Under 32-client full-slot saturation + sudden large-texture pressure,
     * critical UI/compositor clients (backboardd, WebKit.GPU, SBRendererService, SpringBoard)
     * MUST retain their high-capacity slots while KindLight/KindDaemon stay confined
     * to 48/32 MiB light slots and cleanly yield slots on eviction. */
    bool taken[kSlots] = {};
    const unsigned s_bb = take("backboardd", taken);
    const unsigned s_wk = take("com.apple.WebKit.GP", taken);
    const unsigned s_sb = take("SBRendererService", taken);
    const unsigned s_wk2 = take("com.apple.WebKit.GP", taken);
    const unsigned s_photos = take("Photos", taken);
    const unsigned s_sp = take("SpringBoard", taken);
    assert(s_bb == 0 && s_wk == 1 && s_sb == 2 && s_wk2 == 4 && s_photos == 3 && s_sp == 5);
    assert(kWindows[s_bb].bytes == (640ull << 20) && kWindows[s_wk].bytes == (512ull << 20) &&
           kWindows[s_sb].bytes == (256ull << 20) && kWindows[s_wk2].bytes == (256ull << 20) &&
           kWindows[s_photos].bytes == (512ull << 20) && kWindows[s_sp].bytes == (128ull << 20));

    /* Fill remaining 2x 128 MiB + 6x 64 MiB foreground + 4x 48 MiB KindLight + 14x 32 MiB KindDaemon */
    unsigned light_slots[kSlots];
    unsigned n_light = 0;
    for (unsigned i = 0; i < 2; ++i) {
        const unsigned sf = take("MobileSafari", taken);
        assert(sf != kNone && kWindows[sf].bytes == (128ull << 20));
    }
    for (unsigned i = 0; i < 6; ++i) {
        const unsigned sf = take("WeChat", taken);
        assert(sf != kNone && kWindows[sf].bytes == (64ull << 20));
    }
    for (unsigned i = 0; i < 4; ++i) {
        const unsigned sl = take("Contacts", taken);
        assert(sl != kNone && kWindows[sl].bytes == (48ull << 20));
        light_slots[n_light++] = sl;
    }
    for (unsigned i = 0; i < 14; ++i) {
        const unsigned sd = take("FitnessWidget", taken);
        assert(sd != kNone && kWindows[sd].bytes == (32ull << 20));
        light_slots[n_light++] = sd;
    }
    /* All 32 slots saturated: extra low-priority daemon must be denied (kNone), never displacing UI */
    assert(take("Spotlight", taken) == kNone);
    assert(taken[s_bb] && taken[s_wk] && taken[s_sb] && taken[s_wk2] && taken[s_photos] && taken[s_sp]);

    /* Evict 2 KindLight/KindDaemon clients -> new foreground bursts reuse those slots without touching 0..5 */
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

// Replay 2026-12-11 Wave B2 + Phase 77 + DU-176 v71: even with 24 third-party apps saturating all
// 128/64/48 MiB slots plus 32 MiB slots, launching BOTH Photos and Maps concurrently MUST land Photos
// on 256 MiB slot 4 and Maps on 512 MiB slot 3 while PhotosPoster/PhotosReliveWidget stay in 32 MiB.
static void check_photos_256m_multitask_isolation(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    assert(take("com.apple.WebKit.GP", taken) == 1);
    assert(take("SBRendererService", taken) == 2);
    for (unsigned i = 0; i < 24; ++i) {
        const unsigned s = take("ThirdPartyApp", taken);
        assert(s != kNone && s != 3 && s != 4);
    }
    const unsigned sp = take("Photos", taken);
    assert(sp == 4 && kWindows[sp].bytes == (256ull << 20));
    const unsigned sm = take("Maps", taken);
    assert(sm == 3 && kWindows[sm].bytes == (512ull << 20));
    const unsigned sw = take("PhotosReliveWidget", taken);
    assert(sw >= 18 && kWindows[sw].bytes == (32ull << 20));
}

static void check_du441_100_cycle_heavy_app_never_downgrades(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    assert(take("com.apple.WebKit.GP", taken) == 1);
    assert(take("SBRendererService", taken) == 2);
    constexpr unsigned kOrdinaryCap = kSlots - 5u; /* slots 5..31 = 27 ordinary/light/daemon slots */
    for (unsigned cycle = 0u; cycle < 100u; ++cycle) {
        /* Saturate all 27 ordinary + light + daemon slots */
        unsigned tmp[kOrdinaryCap];
        unsigned cnt = 0u;
        for (unsigned i = 0u; i < kOrdinaryCap; ++i) {
            const unsigned s = take((i & 1u) ? "Bilibili" : "ThirdPartyApp", taken);
            if (s != kNone) {
                assert(s != 3u && s != 4u); /* slots 3..4 reserved for KindMaps / KindHeavy */
                tmp[cnt++] = s;
            }
        }
        /* Regardless of launch order, Maps ALWAYS lands on 512 MiB slot 3 and Photos on 256 MiB slot 4 */
        unsigned s_maps = kNone;
        unsigned s_photos = kNone;
        if (cycle & 1u) {
            s_maps = take("Maps", taken);
            s_photos = take("Photos", taken);
        } else {
            s_photos = take("Photos", taken);
            s_maps = take("Maps", taken);
        }
        assert(s_maps == 3u && kWindows[s_maps].bytes == (512ull << 20));
        assert(s_photos == 4u && kWindows[s_photos].bytes == (256ull << 20));
        taken[s_maps] = false;
        taken[s_photos] = false;
        /* Crash-reclaim all ordinary slots */
        for (unsigned i = 0u; i < cnt; ++i) {
            taken[tmp[i]] = false;
        }
    }
    /* High-priority UI/WebKit slots 0..2 stayed intact across all 100 cycles */
    assert(taken[0] && taken[1] && taken[2] && !taken[3] && !taken[4]);
}

// Replay Phase 77 Wave 2 DU-176 live 15-app launch order + Phase 89 WidgetRenderer promotion +
// DU-176 v71 Maps 512 MiB promotion: Photos lands on 256 MiB slot 4, Maps lands on 512 MiB slot 3
// concurrently, WidgetRenderer_Defa receives 128 MiB (never 64 MiB), lightweight stock utilities land
// in 48 MiB primary (14..17) / 32 MiB overflow (18..31), and background daemons land in 32 MiB with zero rejections.
static void check_phase78_du176_apps15_photos_and_maps_both_256m(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    assert(take("cameracaptured", taken) >= 18);
    assert(take("SpringBoard", taken) == 5);
    const unsigned s_wr = take("WidgetRenderer_Defa", taken);
    assert(s_wr == 6 && kWindows[s_wr].bytes == (128ull << 20));
    assert(take("FitnessWidget", taken) >= 18);
    assert(take("PhotosPosterProvide", taken) >= 18);
    assert(take("PhotosReliveWidget", taken) >= 18);
    assert(take("SBRendererService", taken) == 2);
    assert(take("MobileSafari", taken) == 7);
    assert(take("com.apple.WebKit.GP", taken) == 1);

    const unsigned s_notes = take("MobileNotes", taken);
    const unsigned s_files = take("Files", taken);
    assert(s_notes >= 14 && s_notes < 18 && kWindows[s_notes].bytes == (48ull << 20));
    assert(s_files >= 14 && s_files < 18 && kWindows[s_files].bytes == (48ull << 20));

    const unsigned s_photos = take("Photos", taken);
    assert(s_photos == 4 && kWindows[s_photos].bytes == (256ull << 20));

    const unsigned s_prefs = take("Preferences", taken);
    assert(s_prefs >= 14 && s_prefs < 18 && kWindows[s_prefs].bytes == (48ull << 20));

    const unsigned s_mapkit = take("com.apple.MapKit.Sn", taken);
    assert(s_mapkit >= 18 && kWindows[s_mapkit].bytes == (32ull << 20));

    const unsigned s_maps = take("Maps", taken);
    assert(s_maps == 3 && kWindows[s_maps].bytes == (512ull << 20));

    assert(take("mediaplaybackd", taken) >= 18);
    const char *rest_light[] = {"MobileCal", "Reminders", "MobileTimer"};
    for (unsigned i = 0; i < 3; ++i) {
        const unsigned sl = take(rest_light[i], taken);
        if (i == 0) {
            assert(sl >= 14 && sl < 18 && kWindows[sl].bytes == (48ull << 20));
        } else {
            assert(sl >= 18 && sl < kSlots && kWindows[sl].bytes == (32ull << 20));
        }
    }

    const unsigned s_bili = take("bili-universal", taken);
    assert(s_bili == 8 && kWindows[s_bili].bytes == (64ull << 20));

    const char *rest_apps[] = {"discover", "SenPlayer", "WeChat", "ZizhanCompatSuite", "ZizhanInstaller"};
    for (const char *nm : rest_apps) {
        const unsigned sa = take(nm, taken);
        assert(sa != kNone);
    }
}

// Replay Carbon Delivery Gate #3 exact 30-client + Maps workload (31 concurrent <= 32 slots).
static void check_phase89_gate3_30_clients_zero_refusal(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    assert(take("cameracaptured", taken) == 18);
    assert(take("SpringBoard", taken) == 5);
    const unsigned s_wr = take("WidgetRenderer_Defa", taken);
    assert(s_wr == 6 && kWindows[s_wr].bytes == (128ull << 20));
    assert(take("PhotosPosterProvide", taken) == 19);
    assert(take("SBRendererService", taken) == 2);
    assert(take("PhotosReliveWidget", taken) == 20);
    assert(take("FitnessWidget", taken) == 21);

    const char *stock10[] = {"Preferences", "MobileNotes", "MobileCal", "Reminders", "Contacts",
                             "MobileTimer", "Files", "Calculator", "ZizhanInstaller", "ZizhanCompatSuite"};
    assert(take("com.apple.MapKit.Sn", taken) == 22);
    for (unsigned i = 0; i < 10; ++i) {
        const unsigned sl = take(stock10[i], taken);
        assert(sl >= 14 && sl < kSlots);
        if (i < 4) {
            assert(kWindows[sl].bytes == (48ull << 20));
        } else {
            assert(kWindows[sl].bytes == (32ull << 20));
        }
    }
    // Contacts and ZizhanInstaller did NOT consume slot 7 (128 MiB)!
    assert(!taken[7]);

    const unsigned s_xhs = take("discover", taken);
    assert(s_xhs == 7 && kWindows[s_xhs].bytes == (128ull << 20));
    const unsigned s_kumone = take("KumoneIOS", taken);
    const unsigned s_sen = take("SenPlayer", taken);
    const unsigned s_wx = take("WeChat", taken);
    const unsigned s_saf = take("MobileSafari", taken);
    assert(s_kumone == 8 && s_sen == 9 && s_wx == 10 && s_saf == 11);
    assert(take("com.apple.WebKit.GP", taken) == 1);

    const unsigned s_mpd = take("mediaplaybackd", taken);
    const unsigned s_mr = take("MediaRemoteUI", taken);
    assert(s_mpd >= 18 && kWindows[s_mpd].bytes == (32ull << 20));
    assert(s_mr >= 18 && kWindows[s_mr].bytes == (32ull << 20));

    const unsigned s_bili = take("bili-universal", taken);
    const unsigned s_cam = take("Camera", taken);
    const unsigned s_photos = take("Photos", taken);
    assert(s_bili == 12 && kWindows[s_bili].bytes == (64ull << 20));
    assert(s_cam == 13 && kWindows[s_cam].bytes == (64ull << 20));
    assert(s_photos == 4 && kWindows[s_photos].bytes == (256ull << 20));

    // Maps lands in dedicated 512 MiB slot 3 with 1 free daemon slot remaining (30/32 -> 31/32)!
    const unsigned s_maps = take("Maps", taken);
    assert(s_maps == 3 && kWindows[s_maps].bytes == (512ull << 20));
    unsigned free_cnt = 0;
    for (unsigned i = 0; i < kSlots; ++i) {
        if (!taken[i]) {
            ++free_cnt;
        }
    }
    assert(free_cnt == 1);
}

// DU-176 v71 + UAT-19 dedicated regression: 15-App concurrent residency + 50-round revisit churn.
// Verifies backboardd ALWAYS receives restored 640 MiB (slot 0), Maps ALWAYS receives 512 MiB (slot 3),
// Photos ALWAYS receives 256 MiB (slot 4), secondary WebKit GPU spills to slot 4 before touching Maps's
// slot 3, and Camera/WidgetRenderer/SpringBoard/SBRendererService/KindDaemon stay non-regressed.
static void check_du176_maps_512m_apps15_revisit_zero_degradation(void)
{
    bool taken[kSlots] = {};
    const unsigned s_bb = take("backboardd", taken);
    const unsigned s_sb = take("SpringBoard", taken);
    const unsigned s_wr = take("WidgetRenderer_Defa", taken);
    const unsigned s_rend = take("SBRendererService", taken);
    const unsigned s_wk = take("com.apple.WebKit.GP", taken);
    assert(s_bb == 0 && kWindows[s_bb].bytes == (640ull << 20));
    assert(s_sb == 5 && kWindows[s_sb].bytes == (128ull << 20));
    assert(s_wr == 6 && kWindows[s_wr].bytes == (128ull << 20));
    assert(s_rend == 2 && kWindows[s_rend].bytes == (256ull << 20));
    assert(s_wk == 1 && kWindows[s_wk].bytes == (512ull << 20));

    // Camera launched before other foreground apps gets 128 MiB slot 7.
    const unsigned s_cam = take("Camera", taken);
    assert(s_cam == 7 && kWindows[s_cam].bytes == (128ull << 20));

    // Resident daemons stay confined to 32 MiB KindDaemon slots 18..31.
    const char *daemons[] = {"cameracaptured", "PhotosPosterProvide", "PhotosReliveWidget",
                             "FitnessWidget", "com.apple.MapKit.Sn", "mediaplaybackd", "MediaRemoteUI"};
    for (const char *nm : daemons) {
        const unsigned sd = take(nm, taken);
        assert(sd >= 18 && sd < kSlots && kWindows[sd].bytes == (32ull << 20));
    }

    // Secondary WebKit GPU while Photos is absent takes slot 4 (256 MiB), leaving slot 3 (512 MiB) free for Maps.
    const unsigned s_wk2 = take("com.apple.WebKit.GP", taken);
    assert(s_wk2 == 4 && kWindows[s_wk2].bytes == (256ull << 20));
    unsigned s_maps = take("Maps", taken);
    assert(s_maps == 3 && kWindows[s_maps].bytes == (512ull << 20));
    taken[s_wk2] = false;

    // Now populate the remaining 15-App workload: Photos + 6 foreground apps + 8 stock utilities.
    unsigned s_photos = take("Photos", taken);
    assert(s_photos == 4 && kWindows[s_photos].bytes == (256ull << 20));

    const char *fg6[] = {"MobileSafari", "bili-universal", "WeChat", "discover", "SenPlayer", "KumoneIOS"};
    unsigned fg_slots[6] = {};
    for (unsigned i = 0; i < 6; ++i) {
        fg_slots[i] = take(fg6[i], taken);
        assert(fg_slots[i] >= 8 && fg_slots[i] < 14 && kWindows[fg_slots[i]].bytes == (64ull << 20));
    }
    const char *light8[] = {"Preferences", "MobileNotes", "MobileCal", "Reminders",
                            "Contacts", "MobileTimer", "Files", "Calculator"};
    for (unsigned i = 0; i < 8; ++i) {
        const unsigned sl = take(light8[i], taken);
        if (i < 4) {
            assert(sl >= 14 && sl < 18 && kWindows[sl].bytes == (48ull << 20));
        } else {
            assert(sl >= 18 && sl < kSlots && kWindows[sl].bytes == (32ull << 20));
        }
    }

    // 50 rounds of concurrent revisit churn: Maps & Photos close/reopen in alternating order while
    // foreground apps also churn; Maps MUST ALWAYS re-acquire 512 MiB slot 3 and Photos 256 MiB slot 4.
    for (unsigned round = 0; round < 50; ++round) {
        // Revisit Maps alone while all 28 other clients stay resident.
        taken[s_maps] = false;
        s_maps = take("Maps", taken);
        assert(s_maps == 3 && kWindows[s_maps].bytes == (512ull << 20));

        // Revisit Photos alone while Maps stays resident in slot 3.
        taken[s_photos] = false;
        s_photos = take("Photos", taken);
        assert(s_photos == 4 && kWindows[s_photos].bytes == (256ull << 20));

        // Close both + one foreground app, reopen in alternating order.
        const unsigned fg_idx = round % 6u;
        taken[s_maps] = false;
        taken[s_photos] = false;
        taken[fg_slots[fg_idx]] = false;

        fg_slots[fg_idx] = take(fg6[fg_idx], taken);
        assert(fg_slots[fg_idx] >= 8 && fg_slots[fg_idx] < 14 && kWindows[fg_slots[fg_idx]].bytes == (64ull << 20));
        if (round & 1u) {
            s_photos = take("Photos", taken);
            s_maps = take("Maps", taken);
        } else {
            s_maps = take("Maps", taken);
            s_photos = take("Photos", taken);
        }
        assert(s_maps == 3 && kWindows[s_maps].bytes == (512ull << 20));
        assert(s_photos == 4 && kWindows[s_photos].bytes == (256ull << 20));
    }

    // Still 3 free daemon slots (29/32 occupied): extra stock utilities succeed with zero refusal (31/32 used).
    const unsigned s_inst = take("ZizhanInstaller", taken);
    const unsigned s_compat = take("ZizhanCompatSuite", taken);
    assert(s_inst >= 18 && kWindows[s_inst].bytes == (32ull << 20));
    assert(s_compat >= 18 && kWindows[s_compat].bytes == (32ull << 20));
    unsigned used = 0;
    for (unsigned i = 0; i < kSlots; ++i) {
        if (taken[i]) {
            ++used;
        }
    }
    assert(used == 31);
}

// Host-task #30 probe (LiveWindow): live bytes vs the monotonic address peak, one-shot 50/75/90/100 % watermarks,
// and underflow / zero-window safety. Pure counters, run under ASan/UBSan: no wrap, no divide by zero.
static const unsigned long long MiB = 1ull << 20;

static void check_live_window_alloc_free_realloc(void)
{
    // Maps-like 384 MiB window. Phase 100C: peak ~= window while live is far lower (fragmentation) vs. really full.
    LiveWindow w;
    w.reset(384 * MiB);
    // Map six 64 MiB objects back to back: extent == live == 384 MiB (window truly full).
    for (unsigned i = 0; i < 6; ++i) {
        w.onMap(64 * MiB, (i + 1) * 64 * MiB);
    }
    assert(w.peak_bytes == 384 * MiB && w.live_bytes == 384 * MiB && w.live_peak_bytes == 384 * MiB);
    assert(w.live_objs == 6 && w.live_peak_objs == 6);

    // Free four of them: live drops, both peaks stay (monotonic high-water marks).
    for (unsigned i = 0; i < 4; ++i) {
        w.onFree(64 * MiB);
    }
    assert(w.live_bytes == 128 * MiB && w.live_objs == 2);
    assert(w.peak_bytes == 384 * MiB && w.live_peak_bytes == 384 * MiB && w.live_peak_objs == 6);

    // Fragmented reuse: a fresh window where only 2 x 64 MiB are ever live but the address extent walks up to 384 MiB
    // (map at the top, free, map higher): peak says "full", live_peak says "never more than 128 MiB".
    LiveWindow f;
    f.reset(384 * MiB);
    f.onMap(64 * MiB, 64 * MiB);
    f.onMap(64 * MiB, 128 * MiB);
    f.onFree(64 * MiB);
    f.onMap(64 * MiB, 256 * MiB);     // lands above the hole
    f.onFree(64 * MiB);
    f.onMap(64 * MiB, 384 * MiB);     // peak reaches 100 % of the window
    assert(f.peak_bytes == 384 * MiB);
    assert(f.live_bytes == 128 * MiB && f.live_peak_bytes == 128 * MiB);
    assert(f.live_objs == 2 && f.live_peak_objs == 2);
    assert(f.peak_bytes > f.live_peak_bytes);      // the fragmentation signature
    assert(f.fired == 0xF);                        // all four levels reported

    // alloc -> free -> realloc of the same size at the same address: peak unchanged, live_peak unchanged.
    LiveWindow r;
    r.reset(256 * MiB);
    r.onMap(100 * MiB, 100 * MiB);
    r.onFree(100 * MiB);
    assert(r.live_bytes == 0 && r.live_objs == 0 && r.peak_bytes == 100 * MiB && r.live_peak_bytes == 100 * MiB);
    r.onMap(100 * MiB, 100 * MiB);
    assert(r.live_bytes == 100 * MiB && r.live_peak_bytes == 100 * MiB && r.peak_bytes == 100 * MiB);
    // A smaller extent never lowers the peak.
    r.onMap(4 * MiB, 8 * MiB);
    assert(r.peak_bytes == 100 * MiB && r.live_bytes == 104 * MiB && r.live_peak_objs == 2);
    // Refusals and overflows are counted separately and remember the last request.
    r.onRefused(48 * MiB);
    r.onRefused(12 * MiB);
    r.onOverflow(7 * MiB);
    assert(r.refused == 2 && r.overflow == 1 && r.last_req_bytes == 7 * MiB && r.underflow == 0);
}

static void check_live_window_watermarks_once(void)
{
    // Exact thresholds of a 128 MiB window: 64 / 96 / 115.2 -> 116 (ceil) / 128 MiB.
    assert(LiveWindow::threshold(128 * MiB, 50) == 64 * MiB);
    assert(LiveWindow::threshold(128 * MiB, 75) == 96 * MiB);
    assert(LiveWindow::threshold(128 * MiB, 90) == (128 * MiB * 90 + 99) / 100);
    assert(LiveWindow::threshold(128 * MiB, 100) == 128 * MiB);
    assert(LiveWindow::threshold(0, 100) == 0 && LiveWindow::threshold(1, 50) == 1);

    LiveWindow w;
    w.reset(128 * MiB);
    assert(w.logEligible());
    assert(w.onMap(10 * MiB, 10 * MiB) == 0);
    assert(w.onMap(10 * MiB, 63 * MiB) == 0);                      // 63 < 64: below 50 %
    assert(w.onMap(1 * MiB, 64 * MiB) == 0x1);                     // exactly 50 %
    assert(w.onMap(1 * MiB, 80 * MiB) == 0);                       // 50 % never again
    assert(w.onMap(1 * MiB, 96 * MiB) == 0x2);                     // 75 %
    assert(w.onMap(1 * MiB, 96 * MiB) == 0 && w.onMap(1 * MiB, 100 * MiB) == 0);
    assert(w.onMap(1 * MiB, 116 * MiB) == 0x4);                    // 90 % (115.2 MiB)
    assert(w.onMap(1 * MiB, 127 * MiB) == 0);
    assert(w.onMap(1 * MiB, 128 * MiB) == 0x8);                    // 100 %
    assert(w.onMap(1 * MiB, 128 * MiB) == 0 && w.fired == 0xF);
    // Freeing and remapping never re-arms a level: at most four log lines per client.
    for (unsigned i = 0; i < 100; ++i) {
        w.onFree(1 * MiB);
        assert(w.onMap(1 * MiB, 128 * MiB) == 0);
    }
    unsigned lines = 0;
    LiveWindow c;
    c.reset(256 * MiB);
    for (unsigned mib = 1; mib <= 256; ++mib) {
        if (c.onMap(1 * MiB, mib * MiB)) {
            ++lines;
        }
        c.onFree(1 * MiB);
    }
    assert(lines == 4);

    // One mapping that jumps the whole way crosses all four levels at once: reported together, nothing lost, highest wins.
    LiveWindow j;
    j.reset(512 * MiB);
    const unsigned mask = j.onMap(512 * MiB, 512 * MiB);
    assert(mask == 0xF && j.fired == 0xF && LiveWindow::highestPct(mask) == 100);
    assert(j.crossed() == 0);
    // A jump to 80 % reports 50 + 75 together; 90 and 100 stay armed.
    LiveWindow k;
    k.reset(100 * MiB);
    const unsigned m80 = k.onMap(80 * MiB, 80 * MiB);
    assert(m80 == 0x3 && LiveWindow::highestPct(m80) == 75 && k.fired == 0x3);
    assert(k.onMap(15 * MiB, 95 * MiB) == 0x4);
    assert(LiveWindow::highestPct(0) == 0 && LiveWindow::highestPct(0x1) == 50 && LiveWindow::highestPct(0x4) == 90);

    // Small tiers stay quiet in the log (logEligible false) but their counters still work.
    LiveWindow small;
    small.reset(64 * MiB);
    assert(!small.logEligible());
    small.onMap(60 * MiB, 60 * MiB);
    assert(small.fired != 0 && small.live_peak_bytes == 60 * MiB);
    LiveWindow edge;
    edge.reset(128 * MiB - 1);
    assert(!edge.logEligible());
    edge.reset(128 * MiB);
    assert(edge.logEligible());
}

static void check_live_window_underflow_and_zero_window(void)
{
    // free larger than live: clamps to zero, counts one underflow, no wraparound.
    LiveWindow w;
    w.reset(128 * MiB);
    w.onMap(10 * MiB, 10 * MiB);
    w.onFree(11 * MiB);
    assert(w.live_bytes == 0 && w.live_objs == 0 && w.underflow == 1 && w.live_peak_bytes == 10 * MiB);
    // free with nothing live at all.
    w.onFree(1);
    assert(w.live_bytes == 0 && w.live_objs == 0 && w.underflow == 2);
    // free equal to live is the normal case: no underflow.
    w.onMap(5 * MiB, 20 * MiB);
    w.onFree(5 * MiB);
    assert(w.live_bytes == 0 && w.underflow == 2);
    // free of zero bytes with a live object is not an underflow, with none it is (object count).
    w.onMap(0, 20 * MiB);
    w.onFree(0);
    assert(w.live_objs == 0 && w.underflow == 2);
    w.onFree(0);
    assert(w.underflow == 3);
    // saturating counters at the extremes: huge map and free never wrap.
    LiveWindow big;
    big.reset(128 * MiB);
    big.onMap(~0ull, 128 * MiB);
    big.onMap(5, 128 * MiB);
    assert(big.live_bytes == ~0ull && big.live_peak_bytes == ~0ull && big.live_objs == 2);
    big.onFree(~0ull);
    assert(big.live_bytes == 0 && big.live_objs == 1 && big.underflow == 0);   // the saturated total is released at once
    big.onFree(~0ull);
    assert(big.live_bytes == 0 && big.live_objs == 0 && big.underflow == 1);
    assert(LiveWindow::threshold(~0ull, 100) == ~0ull);

    // window_bytes == 0 (the kernel's own unrestricted client): no watermark, no divide by zero, counters still live.
    LiveWindow z;
    z.reset(0);
    assert(!z.logEligible());
    assert(z.onMap(4 * MiB, 4 * MiB) == 0 && z.onMap(~0ull, ~0ull) == 0 && z.crossed() == 0 && z.fired == 0);
    assert(z.live_peak_objs == 2 && z.peak_bytes == ~0ull);
    z.onFree(~0ull);
    z.onFree(~0ull);
    assert(z.live_bytes == 0 && z.live_objs == 0);
    // reset clears everything (a reused slot starts clean).
    z.reset(256 * MiB);
    assert(z.live_peak_bytes == 0 && z.peak_bytes == 0 && z.fired == 0 && z.underflow == 0 && z.window_bytes == 256 * MiB);
    // counter saturation of the 32-bit fields.
    LiveWindow s;
    s.reset(128 * MiB);
    s.refused = ~0u;
    s.overflow = ~0u;
    s.underflow = ~0u;
    s.onRefused(1);
    s.onOverflow(2);
    s.onFree(1);
    assert(s.refused == ~0u && s.overflow == ~0u && s.underflow == ~0u);
}

// DU-176 Wave 1 regression: Maps[387] measured 344 MiB live (347 MiB peak) then requested a 64 MiB
// render-target texture -> 408 MiB live (411 MiB extent) <= 512 MiB slot 3 with >= 100 MiB headroom and 0 OOM.
static void check_du176_wave1_maps_344m_plus_64m_rt_fits_512m(void)
{
    LiveWindow w;
    w.reset(kWindows[3].bytes);
    assert(w.window_bytes == 512 * MiB && w.logEligible());
    // 86 x 4 MiB slabs = 344 MiB live with 3 MiB hole -> extent 347 MiB (Wave 1 measured live_peak=344, peak=347).
    for (unsigned i = 0; i < 86; ++i) {
        const unsigned long long extent = (i == 85) ? (347 * MiB) : ((i + 1) * 4 * MiB);
        w.onMap(4 * MiB, extent);
    }
    assert(w.live_bytes == 344 * MiB && w.live_peak_bytes == 344 * MiB && w.peak_bytes == 347 * MiB);
    assert(w.fired == 0x1); // crossed 50% (256 MiB) only; still below 75% (384 MiB)
    // Add 64 MiB render-target texture: total 408 MiB live, 411 MiB extent <= 512 MiB window.
    const unsigned newly = w.onMap(64 * MiB, 411 * MiB);
    assert(newly == 0x2); // crosses 75% (384 MiB), stays below 90% (461 MiB) and 100% (512 MiB)
    assert(w.live_bytes == 408 * MiB && w.live_peak_bytes == 408 * MiB);
    assert(w.peak_bytes == 411 * MiB && w.peak_bytes <= w.window_bytes);
    assert(w.window_bytes - w.peak_bytes >= 100 * MiB);
    assert(w.refused == 0 && w.overflow == 0 && w.underflow == 0);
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
    check_phase89_gate3_30_clients_zero_refusal();
    check_du176_maps_512m_apps15_revisit_zero_degradation();
    check_live_window_alloc_free_realloc();
    check_live_window_watermarks_once();
    check_live_window_underflow_and_zero_window();
    check_du176_wave1_maps_344m_plus_64m_rt_fits_512m();
    puts("PASS zizhan-gpu-windows: 32 disjoint 32-bit windows (640/512/256/512/256/3x128/6x64/4x48/14x32 MiB), "
         "UAT-19 backboardd -> 640 MiB + DU-176 v71 Maps -> 512 MiB (344+64=408 MiB <= 512 MiB) + Photos -> 256 MiB + "
         "50-round 15-App revisit churn + 1000-step churn + DU-260 OOM priority + Gate #3 30+1 client zero-refusal, "
         "WidgetRenderer -> 128 MiB, WebKit GPU -> 512 MiB, SBRendererService -> 256 MiB, "
         "LiveWindow live/peak split + one-shot 50/75/90/100 watermarks + underflow/zero-window safety");
    return 0;
}
