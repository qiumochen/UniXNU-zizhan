/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host ASan/UBSan regression suite for display/GPU fixes:
 *  - GPU-02: ZizhanCoverSeqlock store-release fence ordering, wraparound, and coverSeq==0 splash fallback guard
 *  - GPU-03: ZizhanGpuDcvs zero-bus vote active/fence guard + screen-off idle preservation
 *  - GPU-04: Zero-copy canvas slot deferred release while DPU scans dbShown / dbFlipped */
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "ZizhanCoverSeqlock.h"
#include "ZizhanGpuDcvs.h"

static uint8_t gBufA[64];
static uint8_t gBufB[64];

typedef struct {
    ZizhanCoverSeqlock lk;
    volatile int stop;
} CoverStress;

static void *seqlock_writer(void *arg)
{
    CoverStress *cs = (CoverStress *)arg;
    for (uint32_t i = 0u; i < 150000u; ++i) {
        if ((i & 1u) == 0u) {
            zizhan_cover_seqlock_write(&cs->lk, gBufA, 0x90000000ull, 2160u, 1916u, 8640u);
        } else {
            zizhan_cover_seqlock_write(&cs->lk, gBufB, 0x91100000ull, 2160u, 1916u, 8704u);
        }
    }
    __atomic_store_n(&cs->stop, 1, __ATOMIC_RELEASE);
    return NULL;
}

static void *seqlock_reader(void *arg)
{
    CoverStress *cs = (CoverStress *)arg;
    while (!__atomic_load_n(&cs->stop, __ATOMIC_ACQUIRE)) {
        const uint8_t *va = NULL;
        uint64_t phys = 0ull;
        uint32_t w = 0u, h = 0u, st = 0u;
        const uint32_t seq = zizhan_cover_seqlock_read(&cs->lk, &va, &phys, &w, &h, &st);
        if (seq != 0u) {
            assert(w == 2160u && h == 1916u);
            if (va == gBufA) {
                assert(phys == 0x90000000ull && st == 8640u);
            } else {
                assert(va == gBufB && phys == 0x91100000ull && st == 8704u);
            }
        }
    }
    return NULL;
}

static void test_gpu02_seqlock(void)
{
    ZizhanCoverSeqlock lk;
    memset(&lk, 0, sizeof(lk));
    const uint8_t *va = NULL;
    uint64_t phys = 0ull;
    uint32_t w = 0u, h = 0u, st = 0u;

    /* Uninitialized seq==0 returns 0; splash dbShown==0 fallback is rejected (never pairs db[1] VA with db[0] PA) */
    assert(zizhan_cover_seqlock_read(&lk, &va, &phys, &w, &h, &st) == 0u);
    assert(zizhan_cover_fallback_valid(0, 4u) == 0);
    assert(zizhan_cover_fallback_valid(-1, 4u) == 0);
    assert(zizhan_cover_fallback_valid(4, 4u) == 0);
    assert(zizhan_cover_fallback_valid(1, 4u) == 1);

    /* Sequence wraparound from 0xfffffffeu -> odd 0xffffffffu -> skips 0 to 2u */
    lk.seq = 0xfffffffeu;
    zizhan_cover_seqlock_write(&lk, gBufA, 0x90000000ull, 2160u, 1916u, 8640u);
    assert(lk.seq == 2u);
    assert(zizhan_cover_seqlock_read(&lk, &va, &phys, &w, &h, &st) == 1u);
    assert(va == gBufA && phys == 0x90000000ull && st == 8640u);

    CoverStress cs;
    memset(&cs, 0, sizeof(cs));
    pthread_t wt, r1, r2;
    assert(pthread_create(&wt, NULL, seqlock_writer, &cs) == 0);
    assert(pthread_create(&r1, NULL, seqlock_reader, &cs) == 0);
    assert(pthread_create(&r2, NULL, seqlock_reader, &cs) == 0);
    assert(pthread_join(wt, NULL) == 0);
    assert(pthread_join(r1, NULL) == 0);
    assert(pthread_join(r2, NULL) == 0);
}

static void test_gpu03_dcvs_bus_policy(void)
{
    /* Screen-off, ring empty, fences retired -> wantBus drops to 0u (<1 W deep sleep preserved) */
    const int idle_act = zizhan_gpu_dcvs_is_active(0ull, 0x40u, 0x40u, 1, 100u, 100u);
    assert(idle_act == 0);
    assert(zizhan_gpu_dcvs_want_bus(1, 1u, idle_act, 0ull, 16000000ull, 1u, 1u, 2u) == 0u);
    assert(zizhan_gpu_dcvs_sleep_ms(1, 1, 1u, 1u, 1u, 0u) == 64u);

    /* Screen-off, busyNs small (<5%) BUT CP ring RPTR != WPTR -> active=1, keeps non-zero bus vote! */
    const int ring_act = zizhan_gpu_dcvs_is_active(0ull, 0x40u, 0x48u, 1, 100u, 100u);
    assert(ring_act == 1);
    assert(zizhan_gpu_dcvs_want_bus(1, 1u, ring_act, 100000ull, 16000000ull, 1u, 1u, 2u) == 2u);

    /* Screen-off, ring caught up, unretired fence still in flight -> active=1, keeps non-zero bus vote! */
    const int fence_act = zizhan_gpu_dcvs_is_active(0ull, 0x48u, 0x48u, 1, 101u, 100u);
    assert(fence_act == 1);
    assert(zizhan_gpu_dcvs_want_bus(1, 1u, fence_act, 0ull, 16000000ull, 1u, 1u, 2u) == 2u);
    assert(zizhan_gpu_dcvs_sleep_ms(1, 0, 1u, 1u, 1u, 2u) == 16u);
}

static void test_gpu04_slot_deferred_free(void)
{
    uint8_t used[3] = {1u, 1u, 1u};
    uint8_t pending[3] = {0u, 0u, 0u};
    const int slot_db[3] = {2, 3, 4};

    /* Slot 0 (db=2) is currently dbShown=2 -> deferred, NOT freed yet! */
    assert(zizhan_slot_request_free(&used[0], &pending[0], slot_db[0], 2, 3) == 0);
    assert(used[0] == 1u && pending[0] == 1u);

    /* Slot 1 (db=3) is currently dbFlipped=3 -> deferred, NOT freed yet! */
    assert(zizhan_slot_request_free(&used[1], &pending[1], slot_db[1], 2, 3) == 0);
    assert(used[1] == 1u && pending[1] == 1u);

    /* Slot 2 (db=4) is neither shown nor flipped -> freed immediately! */
    assert(zizhan_slot_request_free(&used[2], &pending[2], slot_db[2], 2, 3) == 1);
    assert(used[2] == 0u && pending[2] == 0u);

    /* Flip settles: dbShown becomes 3, dbFlipped=-1 -> slot 0 (db=2) reaped, slot 1 (db=3) still held! */
    assert(zizhan_slot_reap_retired(3u, used, pending, slot_db, 3, -1) == 1u);
    assert(used[0] == 0u && pending[0] == 0u);
    assert(used[1] == 1u && pending[1] == 1u);

    /* Next flip settles to dbShown=1 -> slot 1 (db=3) now reaped cleanly! */
    assert(zizhan_slot_reap_retired(3u, used, pending, slot_db, 1, -1) == 1u);
    assert(used[1] == 0u && pending[1] == 0u);

    /* P2-4: Client disconnect restores DPU to db[0] (dbShown=0, dbFlipped=-1) and reaps all retired slots */
    used[0] = 1u;
    used[1] = 1u;
    assert(zizhan_slot_request_free(&used[0], &pending[0], slot_db[0], 2, 3) == 0);
    assert(zizhan_slot_request_free(&used[1], &pending[1], slot_db[1], 2, 3) == 0);
    assert(zizhan_slot_reap_retired(3u, used, pending, slot_db, 0, -1) == 2u);
    assert(used[0] == 0u && pending[0] == 0u && used[1] == 0u && pending[1] == 0u);
}

static void test_perf02a_p05_dcvs_wake_and_floor_sleep(void)
{
    /* 1. Display-on idle at floor relaxes DCVS poll to 80 ms (12.5 Hz); active or above-floor stays 16 ms */
    assert(zizhan_gpu_dcvs_sleep_ms(0, 1, 1u, 1u, 1u, 2u) == ZIZHAN_GPU_DCVS_POLL_ON_FLOOR_MS);
    assert(ZIZHAN_GPU_DCVS_POLL_ON_FLOOR_MS == 80u);
    assert(zizhan_gpu_dcvs_sleep_ms(0, 1, 0u, 1u, 1u, 2u) == 80u);
    assert(zizhan_gpu_dcvs_sleep_ms(0, 1, 5u, 1u, 1u, 2u) == ZIZHAN_GPU_DCVS_POLL_ACTIVE_MS);
    assert(zizhan_gpu_dcvs_sleep_ms(0, 0, 1u, 1u, 1u, 2u) == 16u);
    /* Screen-off zero-bus preserves 64 ms (x4 = 256 ms) deep-sleep safe cadence */
    assert(zizhan_gpu_dcvs_sleep_ms(1, 1, 1u, 1u, 1u, 0u) == ZIZHAN_GPU_DCVS_POLL_OFF_IDLE_MS);
    /* Screen-off while bus has not yet dropped to 0 stays 16 ms until zero-bus reached */
    assert(zizhan_gpu_dcvs_sleep_ms(1, 1, 1u, 1u, 1u, 2u) == 16u);

    /* 2. Wake-boost gate suppresses 3% background micro-submit escalation (< 500 us non-touch -> 0) */
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, 100000ull, 305u, 220u) == 0u);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, ZIZHAN_GPU_DCVS_MICRO_BUSY_NS - 1ull, 645u, 220u) == 0u);

    /* 0.5..1.5 ms non-touch wake caps at 439 MHz (level 5) instead of ratcheting to 645..900 MHz */
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, ZIZHAN_GPU_DCVS_MICRO_BUSY_NS, 305u, 220u) ==
           ZIZHAN_GPU_DCVS_LIGHT_WAKE_MHZ);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, ZIZHAN_GPU_DCVS_HEAVY_BUSY_NS - 1ull, 491u, 220u) ==
           ZIZHAN_GPU_DCVS_LIGHT_WAKE_MHZ);

    /* >= 1.5 ms heavy render or touch boost gets full >= 578 MHz doubling immediately */
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, ZIZHAN_GPU_DCVS_HEAVY_BUSY_NS, 305u, 220u) == 610u);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, 2000000ull, 220u, 220u) == ZIZHAN_GPU_DCVS_HEAVY_WAKE_MIN_MHZ);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 1, 80000ull, 305u, 220u) == 610u);

    /* Explicit pong_gpu_dcvs_wake_mhz and pong_gpu_dcvs_legacy_wake=1 overrides */
    assert(zizhan_gpu_dcvs_wake_target_mhz(525u, 0, 0, 100000ull, 305u, 220u) == 525u);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 1, 0, 100000ull, 305u, 220u) == 610u);
}

int main(void)
{
    test_gpu02_seqlock();
    test_gpu03_dcvs_bus_policy();
    test_gpu04_slot_deferred_free();
    test_perf02a_p05_dcvs_wake_and_floor_sleep();
    puts("PASS: cover seqlock, GPU DCVS zero-bus/wake-boost/80ms-floor policy, and deferred canvas slot release verified");
    return 0;
}
