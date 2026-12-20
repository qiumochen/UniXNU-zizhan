#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-49: Host C11/C++17 ASan+UBSan stress regression for PongWifiBatchPlan.h.

Exercises:
1. Burst RX/TX loopback ring simulation (0 drops, 0 ring starvation, doorbell write reduction).
2. Immediate coalescing shutdown on idle, display-off, and system sleep (ASPM L1 / <1W safe).
3. 64-bit timestamp rollback & UINT64_MAX wraparound guards.
4. zizhan_wifi_batch=0 one-click rollback to per-packet legacy behavior.
5. Null-pointer safety, config sanitization, and PongWifiPlatform.cpp integration check.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
HEADER = ROOT / "drivers/PongWifi/PongWifiBatchPlan.h"
PLATFORM_CPP = ROOT / "drivers/PongWifi/PongWifiPlatform.cpp"

CPP_HARNESS = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <vector>

#include "PongWifiBatchPlan.h"

static void test_null_and_config_sanitization() {
    pong_wifi_batch_default_config(nullptr, 1);
    pong_wifi_batch_sanitize_config(nullptr);
    pong_wifi_batch_init(nullptr, 1);
    pong_wifi_batch_init_with_config(nullptr, nullptr);
    pong_wifi_batch_on_sleep(nullptr);

    assert(pong_wifi_batch_rx_record_consumed(nullptr, 5u, 10u, 256u, 0) == 5u);
    assert(pong_wifi_batch_rx_reap_budget(nullptr, 64u, 0, 0) == PONG_WIFI_BATCH_RX_REAP_MIN_DEF);
    assert(pong_wifi_batch_tx_submit(nullptr, 3u, 1000ull, 0, 0, 0) == 3u);
    assert(pong_wifi_batch_msi_window_us(nullptr, 32u, 1000ull, 0, 0, 0) == 0u);
    assert(pong_wifi_batch_msi_should_defer(nullptr, 1000ull, 4u, 0, 0, 0, 0) == 0);

    uint32_t steps = 0u;
    uint32_t budget_us = 0u;
    pong_wifi_batch_busy_budget(nullptr, 0, 0, &steps, &budget_us);
    assert(steps == PONG_WIFI_BATCH_BUSY_STEPS_BASE);
    assert(budget_us == PONG_WIFI_BATCH_BUSY_US_BASE);

    PongWifiBatchConfig bad = {};
    bad.enabled = 99u;
    bad.rx_replenish_watermark = 0u;
    bad.rx_low_water_floor = 0u;
    bad.rx_reap_min = 0u;
    bad.rx_reap_max = 1u;
    bad.tx_doorbell_thresh = 0u;
    bad.tx_coalesce_us = 999999u;
    bad.msi_frame_low = 0u;
    bad.msi_frame_high = 0u;
    bad.msi_window_max_us = 999999u;

    PongWifiBatchState st = {};
    pong_wifi_batch_init_with_config(&st, &bad);
    assert(st.cfg.enabled == 1u);
    assert(st.cfg.rx_replenish_watermark == PONG_WIFI_BATCH_RX_REPLENISH_WM_MIN);
    assert(st.cfg.rx_low_water_floor == 1u);
    assert(st.cfg.rx_reap_min == 4u);
    assert(st.cfg.rx_reap_max >= st.cfg.rx_reap_min);
    assert(st.cfg.tx_doorbell_thresh == 1u);
    assert(st.cfg.tx_coalesce_us == PONG_WIFI_BATCH_TX_COALESCE_US_MAX);
    assert(st.cfg.msi_frame_low == 1u);
    assert(st.cfg.msi_frame_high >= st.cfg.msi_frame_low);
    assert(st.cfg.msi_window_max_us == PONG_WIFI_BATCH_MSI_WINDOW_MAX_HARD);
}

static void test_burst_loopback_zero_drop_zero_starvation() {
    const uint32_t ring_size = 256u;
    const uint32_t total_packets = 12000u;

    // Run both batched (zizhan_wifi_batch=1) and unbatched rollback (zizhan_wifi_batch=0)
    uint64_t rx_db_batched = 0ull;
    uint64_t tx_db_batched = 0ull;
    uint64_t rx_db_legacy = 0ull;
    uint64_t tx_db_legacy = 0ull;

    for (int mode = 0; mode <= 1; ++mode) {
        PongWifiBatchState st = {};
        pong_wifi_batch_init(&st, mode);

        uint32_t rx_avail = ring_size;
        uint32_t rx_min_avail = ring_size;
        uint32_t rx_backlog = 0u;
        uint32_t rx_delivered = 0u;
        uint32_t tx_sent = 0u;
        uint32_t tx_flushed = 0u;
        uint64_t now_us = 100000ull;

        uint32_t produced = 0u;
        while (produced < total_packets || rx_backlog > 0u) {
            // Burst producer injects 1..12 packets per tick
            uint32_t burst = 0u;
            if (produced < total_packets) {
                burst = ((produced / 64u) % 3u == 0u) ? 12u : 4u;
                if (produced + burst > total_packets) {
                    burst = total_packets - produced;
                }
                // Hardware consumes available RX buffers; must never starve (0 drops)
                assert(rx_avail >= burst);
                rx_avail -= burst;
                if (rx_avail < rx_min_avail) {
                    rx_min_avail = rx_avail;
                }
                rx_backlog += burst;
                produced += burst;
            }

            const uint32_t win = pong_wifi_batch_msi_window_us(&st, burst, now_us, 0, 0, 0);
            if (mode == 0) {
                assert(win == 0u);
            } else {
                assert(win <= st.cfg.msi_window_max_us);
            }

            const uint32_t budget = pong_wifi_batch_rx_reap_budget(&st, rx_backlog, 0, 0);
            const uint32_t reaped = (rx_backlog < budget) ? rx_backlog : budget;
            rx_backlog -= reaped;
            rx_delivered += reaped;

            const int force_end = (produced == total_packets && rx_backlog == 0u) ? 1 : 0;
            const uint32_t repl = pong_wifi_batch_rx_record_consumed(
                &st, reaped, rx_avail, ring_size, force_end);
            rx_avail += repl;
            assert(rx_avail <= ring_size);
            assert(rx_avail > 0u);

            // Loopback TX of reaped frames in small sub-batches
            if (reaped > 0u) {
                tx_sent += reaped;
                const uint32_t tx_out = pong_wifi_batch_tx_submit(
                    &st, reaped, now_us, force_end, 0, 0);
                tx_flushed += tx_out;
            }
            now_us += 25ull;
        }

        // Final flush guarantees 0 remaining pending descriptors or TX frames
        const uint32_t tail_rx = pong_wifi_batch_rx_record_consumed(&st, 0u, rx_avail, ring_size, 1);
        rx_avail += tail_rx;
        const uint32_t tail_tx = pong_wifi_batch_tx_submit(&st, 0u, now_us, 1, 0, 0);
        tx_flushed += tail_tx;

        assert(rx_delivered == total_packets);
        assert(tx_sent == total_packets);
        assert(tx_flushed == total_packets);
        assert(rx_avail == ring_size);
        assert(rx_min_avail >= PONG_WIFI_BATCH_RX_LOW_WATER_MIN);
        assert(st.rx_pending_replenish == 0u);
        assert(st.tx_pending_submit == 0u);

        if (mode == 0) {
            rx_db_legacy = st.rx_doorbell_writes;
            tx_db_legacy = st.tx_doorbell_writes;
        } else {
            rx_db_batched = st.rx_doorbell_writes;
            tx_db_batched = st.tx_doorbell_writes;
        }
    }

    // Batching must meaningfully reduce CE/SRNG doorbell MMIO writes vs legacy
    assert(rx_db_batched > 0ull && rx_db_batched < rx_db_legacy);
    assert(tx_db_batched > 0ull && tx_db_batched <= tx_db_legacy);
}

static void test_idle_display_off_and_sleep_zero_delay() {
    PongWifiBatchState st = {};
    pong_wifi_batch_init(&st, 1);

    // Ramp up into sustained active burst
    uint64_t t = 50000ull;
    for (int i = 0; i < 6; ++i) {
        (void)pong_wifi_batch_msi_window_us(&st, 32u, t, 0, 0, 0);
        t += 100ull;
    }
    assert(st.burst_level == PONG_WIFI_BATCH_BURST_LEVEL_MAX);
    assert(st.active_window_us == PONG_WIFI_BATCH_MSI_WINDOW_MAX_DEF);

    // Coalescing defers small frame arrival inside window
    assert(pong_wifi_batch_msi_should_defer(&st, t, 2u, 0, 0, 0, 0) == 1);
    assert(pong_wifi_batch_msi_should_defer(&st, t + 50ull, 2u, 0, 0, 0, 0) == 1);
    // Window expiry flushes immediately
    assert(pong_wifi_batch_msi_should_defer(&st, t + 200ull, 2u, 0, 0, 0, 0) == 0);

    // Stage pending TX frame before sleep
    assert(pong_wifi_batch_tx_submit(&st, 2u, t + 210ull, 0, 0, 0) == 0u);
    assert(st.tx_pending_submit == 2u);

    // Entering deep sleep immediately disables coalescing & flushes TX with 0 us delay
    assert(pong_wifi_batch_msi_window_us(&st, 32u, t + 220ull, 0, 1, 0) == 0u);
    assert(st.active_window_us == 0u);
    assert(st.burst_level == 0u);
    assert(pong_wifi_batch_msi_should_defer(&st, t + 220ull, 1u, 0, 1, 0, 0) == 0);
    assert(pong_wifi_batch_tx_submit(&st, 0u, t + 220ull, 0, 0, 1) == 2u);
    assert(st.tx_pending_submit == 0u);

    // Re-ramp burst, then display turns off -> immediately stops coalescing for ASPM L1
    for (int i = 0; i < 4; ++i) {
        (void)pong_wifi_batch_msi_window_us(&st, 16u, t + 1000ull + static_cast<uint64_t>(i) * 50ull, 0, 0, 0);
    }
    assert(st.active_window_us > 0u);
    assert(pong_wifi_batch_msi_window_us(&st, 16u, t + 1300ull, 1, 0, 0) == 0u);
    assert(st.active_window_us == 0u);
    assert(pong_wifi_batch_msi_should_defer(&st, t + 1300ull, 1u, 1, 0, 0, 0) == 0);

    // Re-ramp burst, then link goes idle -> immediately drops to 0 us
    for (int i = 0; i < 4; ++i) {
        (void)pong_wifi_batch_msi_window_us(&st, 16u, t + 2000ull + static_cast<uint64_t>(i) * 50ull, 0, 0, 0);
    }
    assert(st.active_window_us > 0u);
    assert(pong_wifi_batch_msi_window_us(&st, 0u, t + 2300ull, 0, 0, 1) == 0u);
    assert(st.active_window_us == 0u);
}

static void test_clock_rollback_and_u64_wraparound() {
    PongWifiBatchState st = {};
    pong_wifi_batch_init(&st, 1);

    // Near UINT64_MAX wraparound for TX coalescing
    const uint64_t near_max = std::numeric_limits<uint64_t>::max() - 10ull;
    assert(pong_wifi_batch_tx_submit(&st, 2u, near_max, 0, 0, 0) == 0u);
    // Wrapped timestamp < tx_first_pending_us must flush immediately and count rollback
    assert(pong_wifi_batch_tx_submit(&st, 1u, 5ull, 0, 0, 0) == 3u);
    assert(st.clock_rollback_resets == 1ull);

    // MSI cadence rollback
    assert(pong_wifi_batch_msi_window_us(&st, 32u, near_max, 0, 0, 0) > 0u);
    assert(pong_wifi_batch_msi_window_us(&st, 32u, 100ull, 0, 0, 0) == 0u);
    assert(st.clock_rollback_resets == 2ull);

    // MSI defer rollback
    assert(pong_wifi_batch_msi_window_us(&st, 32u, 5000ull, 0, 0, 0) > 0u);
    assert(pong_wifi_batch_msi_should_defer(&st, 5000ull, 2u, 0, 0, 0, 0) == 1);
    assert(pong_wifi_batch_msi_should_defer(&st, 4000ull, 2u, 0, 0, 0, 0) == 0);
    assert(st.clock_rollback_resets == 3ull);
}

static void test_batch_disabled_one_click_rollback() {
    PongWifiBatchState st = {};
    pong_wifi_batch_init(&st, 0);

    // Every single RX descriptor flushes immediately (no deferral)
    for (uint32_t i = 0u; i < 32u; ++i) {
        assert(pong_wifi_batch_rx_record_consumed(&st, 1u, 250u, 256u, 0) == 1u);
    }
    assert(st.rx_doorbell_writes == 32ull);

    // Every single TX frame rings doorbell immediately
    for (uint32_t i = 0u; i < 16u; ++i) {
        assert(pong_wifi_batch_tx_submit(&st, 1u, 1000ull + i, 0, 0, 0) == 1u);
    }
    assert(st.tx_doorbell_writes == 16ull);

    // MSI coalescing strictly off and busy budget strictly legacy
    assert(pong_wifi_batch_msi_window_us(&st, 64u, 2000ull, 0, 0, 0) == 0u);
    assert(pong_wifi_batch_msi_should_defer(&st, 2000ull, 1u, 0, 0, 0, 0) == 0);

    uint32_t steps = 0u;
    uint32_t us = 0u;
    pong_wifi_batch_busy_budget(&st, 0, 0, &steps, &us);
    assert(steps == PONG_WIFI_BATCH_BUSY_STEPS_BASE);
    assert(us == PONG_WIFI_BATCH_BUSY_US_BASE);
}

int main() {
    test_null_and_config_sanitization();
    test_burst_loopback_zero_drop_zero_starvation();
    test_idle_display_off_and_sleep_zero_delay();
    test_clock_rollback_and_u64_wraparound();
    test_batch_disabled_one_click_rollback();
    std::printf("pongwifi-batch-plan: PASS\n");
    return 0;
}
"""

C11_SMOKE = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include "PongWifiBatchPlan.h"

int main(void) {
    PongWifiBatchState st;
    pong_wifi_batch_init(&st, 1);
    assert(pong_wifi_batch_rx_record_consumed(&st, 16u, 240u, 256u, 0) == 16u);
    assert(pong_wifi_batch_msi_window_us(&st, 32u, 1000ull, 0, 0, 0) > 0u);
    pong_wifi_batch_on_sleep(&st);
    assert(st.active_window_us == 0u);
    printf("pongwifi-batch-plan-c11: PASS\n");
    return 0;
}
"""


def _cxx() -> str | None:
    return (
        os.environ.get("CXX")
        or shutil.which("clang++")
        or shutil.which("c++")
        or shutil.which("g++")
    )


def _cc() -> str | None:
    return os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")


class PongWifiBatchPlanTest(unittest.TestCase):
    def test_platform_wiring(self) -> None:
        self.assertTrue(HEADER.is_file(), str(HEADER))
        src = PLATFORM_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "PongWifiBatchPlan.h"', src)
        self.assertIn('"zizhan_wifi_batch"', src)
        self.assertIn("pong_wifi_batch_init(", src)
        self.assertIn("pong_wifi_batch_on_sleep(", src)
        self.assertIn("pong_wifi_batch_msi_window_us(", src)

    def test_cpp17_asan_ubsan_stress(self) -> None:
        cxx = _cxx()
        if cxx is None:
            self.skipTest("no C++ compiler")
        with tempfile.TemporaryDirectory(prefix="zizhan-wifi-batch-cpp-") as td:
            src_path = Path(td) / "harness.cpp"
            exe_path = Path(td) / "harness"
            src_path.write_text(CPP_HARNESS, encoding="utf-8")
            cmd = [
                cxx,
                "-std=c++17",
                "-O1",
                "-g",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=undefined",
                "-fno-omit-frame-pointer",
                "-I",
                str(ROOT / "drivers/PongWifi"),
                str(src_path),
                "-o",
                str(exe_path),
            ]
            subprocess.run(cmd, check=True, timeout=120)
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            res = subprocess.run(
                [str(exe_path)],
                check=True,
                timeout=120,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertIn("pongwifi-batch-plan: PASS", res.stdout)

    def test_c11_asan_ubsan_compat(self) -> None:
        cc = _cc()
        if cc is None:
            self.skipTest("no C compiler")
        with tempfile.TemporaryDirectory(prefix="zizhan-wifi-batch-c11-") as td:
            src_path = Path(td) / "smoke.c"
            exe_path = Path(td) / "smoke"
            src_path.write_text(C11_SMOKE, encoding="utf-8")
            cmd = [
                cc,
                "-std=c11",
                "-O1",
                "-g",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Werror=misleading-indentation",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=undefined",
                "-fno-omit-frame-pointer",
                "-I",
                str(ROOT / "drivers/PongWifi"),
                str(src_path),
                "-o",
                str(exe_path),
            ]
            subprocess.run(cmd, check=True, timeout=120)
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            res = subprocess.run(
                [str(exe_path)],
                check=True,
                timeout=120,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertIn("pongwifi-batch-plan-c11: PASS", res.stdout)


if __name__ == "__main__":
    unittest.main()
