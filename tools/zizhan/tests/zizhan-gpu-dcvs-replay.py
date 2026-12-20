#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-22 offline GPU DCVS audit, millisecond-resolution 4-stage replay, and klog evaluator."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
INC = ROOT / "drivers" / "PongAdreno"

KLOG_DCVS_RE = re.compile(
    r"PONG GPU DCVS:\s*busy\s+(\d+)%,\s*level\s+(\d+)\s*\((\d+)\s*MHz\),\s*"
    r"%\s*of\s*10\s*s\s*at\s*levels\s*3/6/9/11/13:\s*(\d+)/(\d+)/(\d+)/(\d+)/(\d+),\s*"
    r"(\d+)\s*changes,\s*(\d+)\s*failed,\s*boosts\s*touch\s*(\d+)\s*wake\s*(\d+)"
)

HARNESS_C = r"""
#include <assert.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "ZizhanGpuDcvs.h"

/* Exact SM8475 Adreno OPP table from PongAdrenoPowerProfile.h (level 1..13). */
static const unsigned kOppMhz[14] = {
    0u, 220u, 285u, 324u, 364u, 439u, 515u, 580u, 645u, 710u, 765u, 815u, 862u, 900u
};
static const unsigned kOppBus[14] = {
    0u, 2u, 2u, 2u, 3u, 6u, 6u, 8u, 8u, 10u, 10u, 11u, 11u, 11u
};

static unsigned level_for_mhz(uint64_t mhz, unsigned top)
{
    unsigned l = 1u;
    while (l < top && (uint64_t)kOppMhz[l] < mhz) {
        ++l;
    }
    return l;
}

/* ============================================================================
 * 1. Boundary audit: clock regression, 64-bit/32-bit wraparound, extreme wins
 * ============================================================================ */
static void test_dcvs_boundaries(void)
{
    /* Clock regression protection */
    assert(zizhan_gpu_dcvs_delta_ns(1000ull, 2000ull) == 0ull);
    assert(zizhan_gpu_dcvs_delta_ns(1000ull, 1000ull) == 0ull);
    assert(zizhan_gpu_dcvs_delta_ns(5000ull, 1000ull) == 4000ull);
    assert(zizhan_gpu_dcvs_idle_drop_ready(1000ull, 2000ull, ZIZHAN_GPU_DCVS_IDLE_FLOOR_DEBOUNCE_NS) == 0);
    assert(zizhan_gpu_dcvs_idle_drop_ready(80000000ull, 0ull, ZIZHAN_GPU_DCVS_IDLE_FLOOR_DEBOUNCE_NS) == 1);
    assert(zizhan_gpu_dcvs_idle_drop_ready(79999999ull, 0ull, ZIZHAN_GPU_DCVS_IDLE_FLOOR_DEBOUNCE_NS) == 0);

    /* 64-bit timestamp wraparound saturation on wake/touch boost deadlines */
    const uint64_t near_max = UINT64_MAX - 10000000ull; /* 10 ms below UINT64_MAX */
    const uint64_t wake_end = zizhan_gpu_dcvs_deadline_add(near_max, ZIZHAN_GPU_DCVS_WAKE_HOLD_NS);
    assert(wake_end == UINT64_MAX);
    assert(near_max < wake_end);

    /* 64-bit busy_ns * 20 overflow guard in zizhan_gpu_dcvs_want_bus */
    const uint64_t huge_busy = UINT64_MAX / 10ull; /* huge_busy * 20 would wrap around 64-bit! */
    assert(zizhan_gpu_dcvs_want_bus(1, 1u, 0, huge_busy, 16000000ull, 1u, 1u, 2u) == 2u);
    /* Zero win_ns (degenerate / regressed window) must NOT vote zero bus */
    assert(zizhan_gpu_dcvs_want_bus(1, 1u, 0, 0ull, 0ull, 1u, 1u, 2u) == 2u);
    /* Normal screen-off idle votes 0 bus */
    assert(zizhan_gpu_dcvs_want_bus(1, 1u, 0, 0ull, 16000000ull, 1u, 1u, 2u) == 0u);
    assert(zizhan_gpu_dcvs_want_bus(1, 1u, 0, 800000ull, 16000000ull, 1u, 1u, 2u) == 0u);
    assert(zizhan_gpu_dcvs_want_bus(1, 1u, 0, 800001ull, 16000000ull, 1u, 1u, 2u) == 2u);

    /* 32-bit cur_mhz * 2 overflow guard in zizhan_gpu_dcvs_wake_target_mhz */
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 1, 100000ull, 0x90000000u, 220u) == ~0u);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, ZIZHAN_GPU_DCVS_HEAVY_BUSY_NS, 220u, 220u) ==
           ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, 200000ull, 220u, 220u) == 0u);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, 800000ull, 220u, 220u) == ZIZHAN_GPU_DCVS_LIGHT_WAKE_MHZ);

    /* Extreme frame intervals (near UINT64_MAX) in util_ge_pct and need_mhz */
    const uint64_t huge_win = UINT64_C(1) << 62;
    const uint64_t huge_86pct = (huge_win / 100ull) * 86ull;
    const uint64_t huge_84pct = (huge_win / 100ull) * 84ull;
    assert(zizhan_gpu_dcvs_util_ge_pct(huge_86pct, huge_win, 85u) == 1);
    assert(zizhan_gpu_dcvs_util_ge_pct(huge_84pct, huge_win, 85u) == 0);
    assert(zizhan_gpu_dcvs_util_ge_pct(0ull, 0ull, 85u) == 0);
    assert(zizhan_gpu_dcvs_need_mhz(huge_win, huge_win, 900u) == 1800ull);
    assert(zizhan_gpu_dcvs_need_mhz(huge_win / 2ull, huge_win, 600u) == 600ull);
    const uint64_t near_half = zizhan_gpu_dcvs_need_mhz((UINT64_MAX / 2ull) / 2ull, UINT64_MAX / 2ull, 600u);
    assert(near_half >= 599ull && near_half <= 600ull);
    assert(zizhan_gpu_dcvs_need_mhz(1000000ull, 0ull, 600u) == 0ull);
}

/* ============================================================================
 * 2. Millisecond-resolution governor model matching PongAdrenoPlatform.cpp
 * ============================================================================ */
typedef struct {
    unsigned cur;
    unsigned cur_bus;
    unsigned boot_floor;
    unsigned boot_top;
    unsigned off_level;
    unsigned sleep_zero_bus;
    unsigned down;
    unsigned hold;
    unsigned wake_boost_mhz;
    unsigned wake_boosts;
    unsigned touch_boosts;
    unsigned changes;
    int idle;
    int wake_pending;
    uint64_t last_ns;
    uint64_t idle_since_ns;
    uint64_t run_ns;
    uint64_t touch_end_ns;
    uint64_t wake_end_ns;
} DcvsSim;

static void dcvs_sim_init(DcvsSim *s, unsigned floor_lvl, unsigned top_lvl, unsigned start_lvl)
{
    memset(s, 0, sizeof(*s));
    s->boot_floor = floor_lvl;
    s->boot_top = top_lvl;
    s->off_level = 1u;
    s->sleep_zero_bus = 1u;
    s->cur = start_lvl;
    s->cur_bus = kOppBus[start_lvl];
    s->wake_boost_mhz = ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ;
}

typedef struct {
    uint64_t now_ns;
    uint64_t busy_ns;
    int in_off_state;
    int touch_event;
    uint32_t rptr;
    uint32_t wptr;
    int fences_valid;
    uint32_t fence_sub;
    uint32_t fence_ret;
} DcvsSample;

static unsigned dcvs_sim_step(DcvsSim *s, const DcvsSample *in)
{
    const uint64_t ns = zizhan_gpu_dcvs_delta_ns(in->now_ns, s->last_ns);
    if (ns == 0ull) {
        return zizhan_gpu_dcvs_sleep_ms(in->in_off_state, s->idle, s->cur,
                                        in->in_off_state ? s->off_level : s->boot_floor,
                                        s->sleep_zero_bus, s->cur_bus);
    }
    uint64_t busy_ns = in->busy_ns > ns ? ns : in->busy_ns;
    s->last_ns = in->now_ns;

    unsigned top = s->boot_top;
    unsigned floor = s->boot_floor < top ? s->boot_floor : top;
    if (in->in_off_state && s->off_level != 0u) {
        top = s->off_level < top ? s->off_level : top;
        floor = top;
    }

    const int active = zizhan_gpu_dcvs_is_active(busy_ns, in->rptr, in->wptr,
                                                 in->fences_valid, in->fence_sub, in->fence_ret);
    const uint64_t need = zizhan_gpu_dcvs_need_mhz(busy_ns, ns, kOppMhz[s->cur]);
    s->run_ns = zizhan_gpu_dcvs_util_ge_pct(busy_ns, ns, 95u) ? (s->run_ns + ns) : 0ull;

    unsigned want = s->cur;
    if (zizhan_gpu_dcvs_util_ge_pct(busy_ns, ns, 86u) || s->run_ns >= 50000000ull) {
        want = top;
    } else if (level_for_mhz(need * 11ull / 10ull, top) > s->cur) {
        want = level_for_mhz(need * 11ull / 10ull, top);
    } else if (active) {
        if (s->cur > floor && need * 10ull <= (uint64_t)kOppMhz[s->cur - 1u] * 8ull) {
            if (++s->down >= 4u + s->hold) {
                want = s->cur - 1u;
            }
        } else {
            s->down = 0u;
        }
    } else {
        if (zizhan_gpu_dcvs_idle_drop_ready(in->now_ns, s->idle_since_ns, ZIZHAN_GPU_DCVS_IDLE_FLOOR_DEBOUNCE_NS)) {
            want = floor;
        }
    }

    if (active) {
        s->idle_since_ns = in->now_ns;
    } else {
        s->wake_pending = 0;
    }
    if (!active && want == floor) {
        s->idle = 1;
    }

    if (in->touch_event) {
        if (in->now_ns >= s->touch_end_ns) {
            ++s->touch_boosts;
        }
        s->touch_end_ns = zizhan_gpu_dcvs_deadline_add(in->now_ns, 1000000000ull); /* 1000 ms */
    }

    if (active && (s->idle || s->wake_pending)) {
        const int was_idle = s->idle;
        s->idle = 0;
        const unsigned target_mhz = zizhan_gpu_dcvs_wake_target_mhz(
            0u, 0, (in->now_ns < s->touch_end_ns) ? 1 : 0, busy_ns, kOppMhz[s->cur], kOppMhz[floor]);
        if (target_mhz != 0u) {
            s->wake_boost_mhz = target_mhz;
            s->wake_end_ns = zizhan_gpu_dcvs_deadline_add(in->now_ns, ZIZHAN_GPU_DCVS_WAKE_HOLD_NS);
            ++s->wake_boosts;
            s->wake_pending = 0;
        } else {
            s->wake_pending = was_idle;
        }
    }

    if (in->now_ns < s->touch_end_ns) {
        want = top;
    } else if (in->now_ns < s->wake_end_ns) {
        const unsigned wake = level_for_mhz(s->wake_boost_mhz, top);
        if (want < wake) {
            want = wake;
        }
    }

    if (want < floor) {
        want = floor;
    }
    if (want > top) {
        want = top;
    }

    const unsigned want_bus = zizhan_gpu_dcvs_want_bus(
        in->in_off_state, s->sleep_zero_bus, active, busy_ns, ns, want, floor, kOppBus[want]);
    if (want != s->cur || want_bus != s->cur_bus) {
        s->hold = want > s->cur ? 1u : 0u;
        s->cur = want;
        s->cur_bus = want_bus;
        ++s->changes;
        s->down = 0u;
    }
    return zizhan_gpu_dcvs_sleep_ms(in->in_off_state, s->idle, s->cur, floor, s->sleep_zero_bus, s->cur_bus);
}

/* ============================================================================
 * 3. Daily-use 4-stage trace replay (boot -> 60s idle -> 120Hz scroll -> sleep)
 * ============================================================================ */
static void test_daily_use_replay(void)
{
    DcvsSim sim;
    /* Floor=1 (220 MHz), top=13 (900 MHz), start=2 (285 MHz) */
    dcvs_sim_init(&sim, 1u, 13u, 2u);

    uint64_t t_ms = 0ull;
    const uint64_t MS = 1000000ull;

    /* Stage 1: Boot cold-start burst (0 .. 6,000 ms) */
    unsigned boot_peak_mhz = 0u;
    uint64_t boot_ms = 0ull;
    while (t_ms < 6000ull) {
        const unsigned dt_ms = 16u;
        t_ms += dt_ms;
        boot_ms += dt_ms;
        /* Heavy boot frames: 12..15 ms GPU busy per 16 ms window */
        const uint64_t busy_ns = (t_ms < 3000ull) ? 14500000ull : 10000000ull;
        DcvsSample smp = { t_ms * MS, busy_ns, 0, 0, 0x40u, 0x40u, 1, 100u, 100u };
        (void)dcvs_sim_step(&sim, &smp);
        if (kOppMhz[sim.cur] > boot_peak_mhz) {
            boot_peak_mhz = kOppMhz[sim.cur];
        }
    }
    assert(boot_peak_mhz == 900u && boot_ms >= 6000ull);

    /* Stage 2: 60s Desktop Idle (6,000 .. 66,000 ms) with periodic <300 us micro-submits */
    uint64_t idle_total_ms = 0ull;
    uint64_t idle_at_220_ms = 0ull;
    uint64_t idle_slow_poll_steps = 0ull;
    const unsigned wake_boosts_before_idle = sim.wake_boosts;
    uint64_t next_micro_ms = 7500ull;

    while (t_ms < 66000ull) {
        const unsigned poll_ms = zizhan_gpu_dcvs_sleep_ms(0, sim.idle, sim.cur, 1u, sim.sleep_zero_bus, sim.cur_bus);
        if (poll_ms == ZIZHAN_GPU_DCVS_POLL_ON_FLOOR_MS) {
            ++idle_slow_poll_steps;
        }
        uint64_t step_ms = poll_ms;
        if (t_ms + step_ms > 66000ull) {
            step_ms = 66000ull - t_ms;
        }
        t_ms += step_ms;
        idle_total_ms += step_ms;

        /* Every 1.5 s (up to 65.5 s), inject a 240 us background widget micro-submit (must NOT trigger wake boost) */
        uint64_t busy_ns = 0ull;
        if (t_ms >= next_micro_ms && next_micro_ms <= 65500ull) {
            busy_ns = 240000ull;
            next_micro_ms += 1500ull;
        }
        DcvsSample smp = { t_ms * MS, busy_ns, 0, 0, 0x40u, 0x40u, 1, 200u, 200u };
        (void)dcvs_sim_step(&sim, &smp);
        if (kOppMhz[sim.cur] == 220u) {
            idle_at_220_ms += step_ms;
        }
    }
    const double idle_220_pct = (double)idle_at_220_ms * 100.0 / (double)idle_total_ms;
    assert(idle_220_pct > 85.0);
    assert(sim.wake_boosts == wake_boosts_before_idle); /* 0 spurious wake boosts from <500 us micro-submits */
    assert(idle_slow_poll_steps > 500ull); /* 80 ms slow-poll actively engaged */
    assert(kOppMhz[sim.cur] == 220u && sim.idle == 1);

    /* First verify non-touch heavy wake frame (>=1.5 ms) from 220 MHz idle (and after a micro-submit
     * leaving wake_pending=1) boosts immediately to >= 578 MHz! */
    {
        DcvsSim probe = sim;
        DcvsSample first_heavy = { (t_ms + 8ull) * MS, 2000000ull, 0, 0, 0x40u, 0x40u, 1, 201u, 201u };
        (void)dcvs_sim_step(&probe, &first_heavy);
        assert(kOppMhz[probe.cur] >= ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ); /* >= 578 MHz (level 7 = 580 MHz) */

        DcvsSim probe_micro = sim;
        DcvsSample micro_first = { (t_ms + 8ull) * MS, 200000ull, 0, 0, 0x40u, 0x40u, 1, 201u, 201u };
        (void)dcvs_sim_step(&probe_micro, &micro_first);
        assert(kOppMhz[probe_micro.cur] == 220u && probe_micro.wake_pending == 1);
        DcvsSample next_heavy = { (t_ms + 16ull) * MS, 2000000ull, 0, 0, 0x40u, 0x40u, 1, 202u, 202u };
        (void)dcvs_sim_step(&probe_micro, &next_heavy);
        assert(kOppMhz[probe_micro.cur] >= ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ);
    }

    /* Stage 3: 120 Hz Interactive Scroll (66,000 .. 76,000 ms) */
    /* First 4 s with periodic touch flicks + 120 Hz render; next 6 s pure sustained 120 Hz scroll momentum (no touch) */
    uint64_t scroll_total_ms = 0ull;
    uint64_t scroll_at_220_ms = 0ull;
    uint64_t scroll_zero_bus_ms = 0ull;
    unsigned scroll_first_frame_mhz = 0u;
    unsigned scroll_min_mhz = 9999u;
    uint64_t scroll_frame = 0ull;

    while (t_ms < 76000ull) {
        /* 120 Hz frame cadence: 8 ms / 8 ms / 9 ms (avg 8.33 ms); governor wakes on submit / 16 ms tick */
        const uint64_t dt_ms = (scroll_frame % 3ull == 2ull) ? 9ull : 8ull;
        t_ms += dt_ms;
        scroll_total_ms += dt_ms;
        const int touch = (t_ms <= 70000ull) && ((scroll_frame % 30ull) == 0ull);
        /* Realistic 120 Hz frame GPU workload in cycles (expressed as busy_ns at 900 MHz reference):
         * 3.4 ms@900MHz during active touch flicks, easing to 2.2 ms@900MHz during momentum scroll.
         * Actual GPU busy time scales inversely with current OPP frequency (real hardware feedback). */
        const uint64_t ref_busy_at_900_ns = (t_ms <= 71000ull) ? 3400000ull : 2200000ull;
        const uint64_t busy_ns = (ref_busy_at_900_ns * 900ull) / (uint64_t)kOppMhz[sim.cur];
        DcvsSample smp = { t_ms * MS, busy_ns, 0, touch, 0x40u, 0x40u, 1, 300u, 300u };
        (void)dcvs_sim_step(&sim, &smp);

        if (scroll_frame == 0ull) {
            scroll_first_frame_mhz = kOppMhz[sim.cur];
        }
        if (kOppMhz[sim.cur] < scroll_min_mhz) {
            scroll_min_mhz = kOppMhz[sim.cur];
        }
        if (kOppMhz[sim.cur] == 220u) {
            scroll_at_220_ms += dt_ms;
        }
        if (sim.cur_bus == 0u) {
            scroll_zero_bus_ms += dt_ms;
        }
        ++scroll_frame;
    }
    assert(scroll_total_ms >= 10000ull);
    assert(scroll_first_frame_mhz >= ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ);
    assert(scroll_at_220_ms == 0ull);
    assert(scroll_zero_bus_ms == 0ull);
    assert(scroll_min_mhz > 220u);

    /* Stage 4: Screen-Off Deep Sleep (76,000 .. 136,000 ms) */
    /* First inject 1 active-ring / in-flight-fence tick while screen-off (GPU-03 must keep bus > 0) */
    t_ms += 16ull;
    {
        DcvsSample inflight = { t_ms * MS, 0ull, 1, 0, 0x40u, 0x48u, 1, 401u, 400u };
        (void)dcvs_sim_step(&sim, &inflight);
        assert(sim.cur_bus > 0u);
    }

    uint64_t sleep_total_ms = 0ull;
    uint64_t sleep_220_zero_bus_ms = 0ull;
    uint64_t sleep_off_poll_steps = 0ull;
    while (t_ms < 136000ull) {
        const unsigned poll_ms = zizhan_gpu_dcvs_sleep_ms(1, sim.idle, sim.cur, 1u, sim.sleep_zero_bus, sim.cur_bus);
        if (poll_ms == ZIZHAN_GPU_DCVS_POLL_OFF_IDLE_MS) {
            ++sleep_off_poll_steps;
        }
        uint64_t step_ms = poll_ms;
        if (t_ms + step_ms > 136000ull) {
            step_ms = 136000ull - t_ms;
        }
        t_ms += step_ms;
        sleep_total_ms += step_ms;

        DcvsSample smp = { t_ms * MS, 0ull, 1, 0, 0x48u, 0x48u, 1, 401u, 401u };
        (void)dcvs_sim_step(&sim, &smp);
        if (kOppMhz[sim.cur] == 220u && sim.cur_bus == 0u) {
            sleep_220_zero_bus_ms += step_ms;
        }
    }
    const double sleep_220_zb_pct = (double)sleep_220_zero_bus_ms * 100.0 / (double)sleep_total_ms;
    assert(sleep_220_zb_pct > 95.0);
    assert(sleep_off_poll_steps > 800ull);

    /* Also verify clock regression mid-sleep does not corrupt state */
    {
        DcvsSample regressed = { (t_ms - 500ull) * MS, 0ull, 1, 0, 0x48u, 0x48u, 1, 401u, 401u };
        const unsigned poll_after = dcvs_sim_step(&sim, &regressed);
        assert(poll_after == ZIZHAN_GPU_DCVS_POLL_OFF_IDLE_MS);
        assert(sim.cur == 1u && sim.cur_bus == 0u);
    }

    printf("PASS zizhan-gpu-dcvs-replay: boot_peak=%uMHz idle_220=%.2f%% (slow_polls=%" PRIu64
           ") scroll_first=%uMHz scroll_min=%uMHz scroll_220_ms=%" PRIu64
           " sleep_220_zerobus=%.2f%% changes=%u touch_boosts=%u wake_boosts=%u\n",
           boot_peak_mhz, idle_220_pct, idle_slow_poll_steps, scroll_first_frame_mhz,
           scroll_min_mhz, scroll_at_220_ms, sleep_220_zb_pct, sim.changes,
           sim.touch_boosts, sim.wake_boosts);
}

int main(void)
{
    test_dcvs_boundaries();
    test_daily_use_replay();
    return 0;
}
"""


def parse_klog_dcvs_lines(text: str) -> list[dict[str, int]]:
    rows: list[dict[str, int]] = []
    for m in KLOG_DCVS_RE.finditer(text):
        rows.append(
            {
                "busy_pct": int(m.group(1)),
                "level": int(m.group(2)),
                "mhz": int(m.group(3)),
                "pct_l3": int(m.group(4)),
                "pct_l6": int(m.group(5)),
                "pct_l9": int(m.group(6)),
                "pct_l11": int(m.group(7)),
                "pct_l13": int(m.group(8)),
                "changes": int(m.group(9)),
                "failed": int(m.group(10)),
                "touch_boosts": int(m.group(11)),
                "wake_boosts": int(m.group(12)),
            }
        )
    return rows


def self_test_klog_parser() -> None:
    sample_klog = "\n".join(
        [
            "PONG GPU DCVS: busy 78%, level 13 (900 MHz), % of 10 s at levels 3/6/9/11/13: 5/10/15/20/50, 12 changes, 0 failed, boosts touch 1 wake 2",
            "PONG GPU DCVS: busy 1%, level 1 (220 MHz), % of 10 s at levels 3/6/9/11/13: 2/0/0/0/0, 2 changes, 0 failed, boosts touch 1 wake 2",
            "PONG GPU DCVS: busy 42%, level 8 (645 MHz), % of 10 s at levels 3/6/9/11/13: 0/30/40/10/20, 8 changes, 0 failed, boosts touch 3 wake 4",
        ]
    )
    rows = parse_klog_dcvs_lines(sample_klog)
    assert len(rows) == 3, f"expected 3 parsed DCVS rows, got {len(rows)}"
    assert rows[0]["mhz"] == 900 and rows[0]["failed"] == 0
    assert rows[1]["mhz"] == 220 and rows[1]["busy_pct"] == 1
    assert rows[2]["mhz"] == 645 and rows[2]["touch_boosts"] == 3 and rows[2]["wake_boosts"] == 4


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default=os.environ.get("CC", "clang"))
    parser.add_argument("--klog", default="", help="Optional offline klog file to summarize PONG GPU DCVS lines")
    args = parser.parse_args()

    self_test_klog_parser()

    with tempfile.TemporaryDirectory(prefix="zizhan-dcvs-replay-") as td:
        tmp = Path(td)
        src = tmp / "replay.c"
        exe = tmp / "zizhan-gpu-dcvs-replay"
        src.write_text(HARNESS_C, encoding="utf-8")
        subprocess.run(
            [
                args.cc,
                "-std=c11",
                "-O2",
                "-g",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                "-fno-omit-frame-pointer",
                f"-I{INC}",
                str(src),
                "-o",
                str(exe),
            ],
            check=True,
            timeout=30,
        )
        out = subprocess.check_output([str(exe)], text=True, timeout=30).strip()
        if not out.startswith("PASS zizhan-gpu-dcvs-replay:"):
            raise SystemExit(f"unexpected output: {out!r}")
        print(out)

    if args.klog:
        klog_text = Path(args.klog).read_text(encoding="utf-8", errors="ignore")
        rows = parse_klog_dcvs_lines(klog_text)
        if not rows:
            raise SystemExit(f"no PONG GPU DCVS lines found in {args.klog}")
        failed_total = max(r["failed"] for r in rows)
        idle_rows = [r for r in rows if r["busy_pct"] <= 3]
        idle_220 = sum(1 for r in idle_rows if r["mhz"] <= 220)
        print(
            f"KLOG SUMMARY: windows={len(rows)} idle_windows={len(idle_rows)} "
            f"idle_at_220={idle_220} max_failed_votes={failed_total}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
