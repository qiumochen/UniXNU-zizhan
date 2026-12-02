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
    // The whole client aperture [512 MiB, 4 GiB) stays in use (only the ~170 MiB rounding gap is left).
    assert(total <= kApertureEnd - kApertureStart && total > kApertureEnd - kApertureStart - (1ull << 20));
    // Old layout's backboardd window was 1 GiB; recorded peak 367 MiB must keep >= 2x headroom.
    assert(kWindows[0].bytes >= 2ull * (367ull << 20));
    // 12-02 klog peaks must fit with headroom in the windows the clients now search first.
    assert(kWindows[1].bytes > (254ull << 20) + (128ull << 20));   // WebKit GPU
    assert(kWindows[2].bytes > 2ull * (126ull << 20));             // SBRendererService
    // Every ordinary-client window keeps at least the old minimum (128 MiB).
    for (unsigned i = 0; i < kSlots; ++i) {
        assert(kWindows[i].bytes >= (128ull << 20));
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
    const unsigned char *orders[3] = {kOrderOther, kOrderWeb, kOrderRenderer};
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
    assert(kindOf("SpringBoard") == KindOther);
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
    // A second render-server connection searches as an ordinary client.
    assert(pick("backboardd", taken) == 4);
    // WebKit GPU -> 512 MiB, SBRendererService -> 384 MiB.
    assert(take("com.apple.WebKit.GP", taken) == 1);
    assert(take("SBRendererService", taken) == 2);
    // A second WebKit GPU process (another app's WKWebView) -> 256 MiB, then the ~170 MiB windows.
    assert(take("com.apple.WebKit.GP", taken) == 3);
    assert(take("com.apple.WebKit.GP", taken) == 4);
    // Ordinary clients continue with the ~170 MiB windows, then 128 MiB.
    assert(take("SpringBoard", taken) == 5);
    assert(take("WidgetRenderer_Defa", taken) == 6);
    for (unsigned s = 7; s < kSlots; ++s) {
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

// The 12-02 attended occupancy: 14 live clients before Control Center opened. Ordinary clients must not
// take the 512/384/256 MiB windows while a smaller one is free, so SBRendererService and WebKit still land
// in a window larger than the peaks that failed.
static void check_attended_1202(void)
{
    bool taken[kSlots] = {};
    assert(take("backboardd", taken) == 0);
    const char *ordinary[] = {"SpringBoard", "WidgetRenderer_Defa", "PhotosPosterProvide", "FitnessWidget",
                              "PosterBoard", "InputUI", "Spotlight", "iconservicesagent", "MobileSafari",
                              "mediaanalysisd-serv", "com.apple.MapKit.Sn", "Preferences"};
    for (const char *name : ordinary) {
        const unsigned slot = take(name, taken);
        assert(slot >= 4 && slot < kSlots);
    }
    assert(!taken[1] && !taken[2] && !taken[3]);
    const unsigned web = take("com.apple.WebKit.GP", taken);
    const unsigned renderer = take("SBRendererService", taken);
    assert(web == 1 && renderer == 2);
    assert(kWindows[web].bytes == 512ull << 20 && kWindows[renderer].bytes == 384ull << 20);
    // One more ordinary client still gets admitted (into the 256 MiB fallback).
    assert(take("MediaRemoteUI", taken) == 3);
    assert(pick("Stocks", taken) == kNone);
}

// BO pool fallback (PongAdrenoCp.cpp): 1024 -> 896 -> 768 -> 640 -> 512 -> 256 ... 16, then stop.
static void check_pool_steps(void)
{
    const unsigned expected[] = {1024, 896, 768, 640, 512, 256, 128, 64, 32, 16};
    unsigned n = 0;
    for (unsigned mib = 1024; mib >= 16; mib = zizhan_gpu_pool_next(mib)) {
        assert(n < sizeof expected / sizeof expected[0] && mib == expected[n]);
        ++n;
    }
    assert(n == sizeof expected / sizeof expected[0]);
    // A 1024 MiB miss with 768 MiB still available lands on 768 (old default), never on 512.
    unsigned mib = 1024, granted = 0;
    for (; mib >= 16; mib = zizhan_gpu_pool_next(mib)) {
        if (mib <= 768) {
            granted = mib;
            break;
        }
    }
    assert(granted == 768);
    // Odd sizes above 512 step down by 128 and clamp at 512; the old 768 request keeps its old path.
    assert(zizhan_gpu_pool_next(600) == 512 && zizhan_gpu_pool_next(768) == 640);
    assert(zizhan_gpu_pool_next(16) == 8 && zizhan_gpu_pool_next(0) == 0);
}

int main(void)
{
    check_layout();
    check_orders();
    check_kinds();
    check_pick();
    check_attended_1202();
    check_pool_steps();
    puts("PASS zizhan-gpu-windows: 16 disjoint 32-bit windows (768/512/384/256/3x170/9x128 MiB), "
         "WebKit GPU -> 512 MiB, SBRendererService -> 384 MiB, ordinary clients take large windows last");
    return 0;
}
