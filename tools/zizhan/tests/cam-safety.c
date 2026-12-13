/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host ASan/UBSan regression suite for camera safety fixes:
 *  - CAM-01: APPS SMMU CB rollback on SMR/S2CR readback mismatch & page-table quarantine on TLBSYNC/disable failure
 *  - CAM-02: Platform sleep busy reporting across openHardware, lens switch, and active userland lease
 *  - CAM-03 & CAM-05: 4-slot frame pool with chunked reader pinning, concurrency stress, and epoch invalidation */
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "ZizhanCamSafety.h"
#include "../ArmDTPlatform/ZizhanSleepPlan.h"

typedef struct {
    uint32_t regs[0x100000 / 4];
    int force_tlbstatus_busy;
    int force_sctlr_stuck;
    int corrupt_smr_readback;
} FakeAppsSmmu;

static int smmu_rd32(void *cookie, size_t off, uint32_t *out)
{
    FakeAppsSmmu *m = (FakeAppsSmmu *)cookie;
    if (!out || (off & 3u) || off + 4u > sizeof(m->regs)) {
        return 1;
    }
    uint32_t v = m->regs[off / 4u];
    if (m->force_tlbstatus_busy && (off & 0xfffu) == 0x7f4u) {
        v |= 1u;
    }
    if (m->corrupt_smr_readback && off >= 0x800u && off < 0xc00u) {
        v ^= 0x10u;
    }
    *out = v;
    return 0;
}

static int smmu_rd64(void *cookie, size_t off, uint64_t *out)
{
    uint32_t lo = 0u, hi = 0u;
    if (!out || (off & 7u)) {
        return 1;
    }
    if (smmu_rd32(cookie, off, &lo) || smmu_rd32(cookie, off + 4u, &hi)) {
        return 1;
    }
    *out = ((uint64_t)hi << 32) | (uint64_t)lo;
    return 0;
}

static int smmu_wr32(void *cookie, size_t off, uint32_t v)
{
    FakeAppsSmmu *m = (FakeAppsSmmu *)cookie;
    if ((off & 3u) || off + 4u > sizeof(m->regs)) {
        return 1;
    }
    if (m->force_sctlr_stuck && off >= 0x80000u && (off & 0xfffu) == 0u && v == 0u) {
        return 0; /* simulate hardware ignoring SCTLR=0 clear */
    }
    if (off >= 0x80000u && (off & 0xfffu) == 0x58u) {
        m->regs[off / 4u] &= ~v;
        return 0;
    }
    if (off >= 0x80000u && (off & 0xfffu) == 0x7f0u) {
        m->regs[(off + 4u) / 4u] = m->force_tlbstatus_busy ? 1u : 0u;
        return 0;
    }
    m->regs[off / 4u] = v;
    return 0;
}

static int smmu_wr64(void *cookie, size_t off, uint64_t v)
{
    if (off & 7u) {
        return 1;
    }
    return smmu_wr32(cookie, off, (uint32_t)v) ||
           smmu_wr32(cookie, off + 4u, (uint32_t)(v >> 32));
}

static int smmu_bar(void *cookie)
{
    (void)cookie;
    return 0;
}

static void init_fake_apps_smmu(FakeAppsSmmu *m)
{
    memset(m, 0, sizeof(*m));
    /* SM8475 APPS MMU-500: S1TS (bit 30), NUMSMRG=120, NUMPAGENDXB=6 (128 pages), NUMCB=78, OAS=36-bit (2), IAS=36-bit, PTFSv8 4K */
    m->regs[0x20u / 4u] = (1u << 30) | (15u << 9) | 120u;
    m->regs[0x24u / 4u] = (6u << 28) | 78u;
    m->regs[0x28u / 4u] = (1u << 12) | (2u << 4) | 2u;
}

static void test_cam01_smmu_lifecycle(void)
{
    static FakeAppsSmmu hw;
    static uint64_t tables[16 * 512];
    memset(tables, 0, sizeof(tables));

    const uint64_t table_pa = 0x88cc83000ull;
    ArmSmmu4KConfig lower = {32u, 36u, table_pa, (0x800000u / 4096u) + 16u};
    ArmSmmu4KRange range = {0x9f500000ull, 0x9f500000ull, 0x800000ull, ArmSmmu4KRead | ArmSmmu4KWrite, 0u, 2u};
    ArmSmmu4KResult built;
    assert(ArmSmmu4KBuild(&lower, &range, 1u, tables, 16u, &built) == ArmSmmu4KSuccess);

    init_fake_apps_smmu(&hw);
    ArmSmmu4KContextConfig cc;
    memset(&cc, 0, sizeof(cc));
    cc.lower = &lower;
    cc.lower_tables = &built;
    cc.id0 = hw.regs[0x20u / 4u];
    cc.id2 = hw.regs[0x28u / 4u];
    cc.asid = 0x0800u;
    cc.coherent_walk = 1u;
    cc.polled_faults = 1u;
    cc.ignore_top_byte = 1u;
    cc.shared_asid = 1u;

    ArmSmmu4KIo io = {&hw, sizeof(hw.regs), smmu_rd32, smmu_rd64, smmu_wr32, smmu_wr64, smmu_bar, 1u};
    const unsigned bank = 69u;
    const unsigned slot = 108u;
    const size_t cb = (128u + bank) * 4096u;

    /* Case A: Normal setup + clean teardown -> tables safely freed */
    ZizhanCamSmmuState st;
    zizhan_cam_smmu_init(&st);
    ArmSmmu4KProgramResult prog;
    ArmSmmu4KStatus pst = ArmSmmu4KProgramDisabledContext(&io, bank, &cc, 64u, &prog);
    assert(pst == ArmSmmu4KSuccess);
    zizhan_cam_smmu_after_program(&st, pst, &prog);
    assert(st.cb_active == 1u && st.retain_tables == 1u);
    assert(zizhan_cam_smmu_can_free_tables(&st) == 0);
    assert((hw.regs[cb / 4u] & 1u) == 1u);

    zizhan_cam_smmu_note_smr_written(&st);
    hw.regs[(0xc00u + 4u * slot) / 4u] = bank;
    hw.regs[(0x800u + 4u * slot) / 4u] = (1u << 31) | (0x0460u << 16) | 0x0800u;

    ArmSmmu4KProgramResult dis;
    hw.regs[(0xc00u + 4u * slot) / 4u] = 0x20000u;
    ArmSmmu4KStatus dst = ArmSmmu4KDisableOwnedContext(&io, bank, &cc, 64u, &dis);
    zizhan_cam_smmu_after_disable(&st, dst, &dis);
    hw.regs[(0x800u + 4u * slot) / 4u] = 0u;
    hw.regs[(0xc00u + 4u * slot) / 4u] = 0u;
    zizhan_cam_smmu_note_smr_restored(&st);
    assert(dst == ArmSmmu4KSuccess);
    assert((hw.regs[cb / 4u] & 1u) == 0u);
    assert(zizhan_cam_smmu_can_free_tables(&st) == 1);

    /* Case B: SMR/S2CR readback mismatch after CB enabled -> rollback disables CB inside lease */
    init_fake_apps_smmu(&hw);
    zizhan_cam_smmu_init(&st);
    pst = ArmSmmu4KProgramDisabledContext(&io, bank, &cc, 64u, &prog);
    assert(pst == ArmSmmu4KSuccess && (hw.regs[cb / 4u] & 1u) == 1u);
    zizhan_cam_smmu_after_program(&st, pst, &prog);
    zizhan_cam_smmu_note_smr_written(&st);
    hw.corrupt_smr_readback = 1;
    uint32_t rb_smr = 0u;
    (void)smmu_rd32(&hw, 0x800u + 4u * slot, &rb_smr);
    assert(rb_smr != ((1u << 31) | (0x0460u << 16) | 0x0800u));
    /* Rollback path executed by SmmuCamCtx::setup on readback mismatch: */
    dst = ArmSmmu4KDisableOwnedContext(&io, bank, &cc, 64u, &dis);
    zizhan_cam_smmu_after_disable(&st, dst, &dis);
    zizhan_cam_smmu_note_smr_restored(&st);
    assert((hw.regs[cb / 4u] & 1u) == 0u);
    assert(zizhan_cam_smmu_can_free_tables(&st) == 1);

    /* Case C: Teardown hits TLBSYNC timeout -> must_retain_tables=1 quarantines physical pages! */
    init_fake_apps_smmu(&hw);
    zizhan_cam_smmu_init(&st);
    pst = ArmSmmu4KProgramDisabledContext(&io, bank, &cc, 64u, &prog);
    assert(pst == ArmSmmu4KSuccess);
    zizhan_cam_smmu_after_program(&st, pst, &prog);
    hw.force_tlbstatus_busy = 1;
    dst = ArmSmmu4KDisableOwnedContext(&io, bank, &cc, 8u, &dis);
    assert(dst == ArmSmmu4KTimeout && dis.must_retain_tables == 1u);
    zizhan_cam_smmu_after_disable(&st, dst, &dis);
    assert(zizhan_cam_smmu_can_free_tables(&st) == 0);

    /* Case D: Teardown hits stuck SCTLR.M=1 -> quarantines physical pages! */
    init_fake_apps_smmu(&hw);
    zizhan_cam_smmu_init(&st);
    pst = ArmSmmu4KProgramDisabledContext(&io, bank, &cc, 64u, &prog);
    assert(pst == ArmSmmu4KSuccess);
    zizhan_cam_smmu_after_program(&st, pst, &prog);
    hw.force_sctlr_stuck = 1;
    dst = ArmSmmu4KDisableOwnedContext(&io, bank, &cc, 8u, &dis);
    assert(dst == ArmSmmu4KStateMismatch && dis.must_retain_tables == 1u);
    zizhan_cam_smmu_after_disable(&st, dst, &dis);
    assert(zizhan_cam_smmu_can_free_tables(&st) == 0);

    /* Case E: Pre-write refusal on already-enabled bank -> writes==0 allows safe table release */
    zizhan_cam_smmu_init(&st);
    pst = ArmSmmu4KProgramDisabledContext(&io, bank, &cc, 8u, &prog);
    assert(pst == ArmSmmu4KBusy && prog.writes == 0u);
    zizhan_cam_smmu_after_program(&st, pst, &prog);
    assert(zizhan_cam_smmu_can_free_tables(&st) == 1);

    /* Case F (P2-1): Boot-scoped quarantine circuit breaker caps table loss at a single 64 KiB */
    volatile uint32_t quarantined = 0u;
    assert(zizhan_cam_smmu_allow_setup(&quarantined) == 1);
    /* Clean teardown frees tables and leaves circuit breaker unlatched */
    zizhan_cam_smmu_init(&st);
    assert(zizhan_cam_smmu_free_or_quarantine(&st, &quarantined) == 1);
    assert(quarantined == 0u && zizhan_cam_smmu_allow_setup(&quarantined) == 1);

    /* Abnormal teardown (!can_free_tables) latches quarantined=1; 240 subsequent retry loops allocate 0 tables */
    init_fake_apps_smmu(&hw);
    zizhan_cam_smmu_init(&st);
    pst = ArmSmmu4KProgramDisabledContext(&io, bank, &cc, 64u, &prog);
    assert(pst == ArmSmmu4KSuccess);
    zizhan_cam_smmu_after_program(&st, pst, &prog);
    hw.force_tlbstatus_busy = 1;
    dst = ArmSmmu4KDisableOwnedContext(&io, bank, &cc, 8u, &dis);
    zizhan_cam_smmu_after_disable(&st, dst, &dis);
    unsigned quarantined_pages_kib = 0u;
    for (unsigned attempt = 0u; attempt < 240u; ++attempt) {
        if (attempt == 0u) {
            if (!zizhan_cam_smmu_free_or_quarantine(&st, &quarantined)) {
                quarantined_pages_kib += 64u;
            }
            zizhan_cam_smmu_init(&st);
        } else {
            assert(zizhan_cam_smmu_allow_setup(&quarantined) == 0);
        }
    }
    assert(quarantined == 1u && quarantined_pages_kib == 64u);
}

static void test_cam02_sleep_busy(void)
{
    /* Idle camera -> sleep permitted */
    assert(zizhan_cam_is_sleep_busy(0, 0, 0, 1000ull, 0ull) == 0);
    assert(zizhan_autosleep_due(1, 0, 0, 0, zizhan_cam_is_sleep_busy(0, 0, 0, 1000ull, 0ull), 0, 5u, 4u) == 1);

    /* openHardware 0.5-1.6s bring-up window (gActiveSensor still 0, gCamHwInFlight == 1) -> blocks sleep! */
    assert(zizhan_cam_is_sleep_busy(1, 0, 1, 1000ull, 5000ull) == 1);
    assert(zizhan_autosleep_due(1, 0, 0, 0, zizhan_cam_is_sleep_busy(1, 0, 1, 1000ull, 5000ull), 0, 10u, 4u) == 0);

    /* Lens switch gap while awake (sleep_in_progress == 0, userland lease active) -> blocks auto-sleep! */
    const int awake_desired = (0 != 0) ? 0 : 2;
    assert(zizhan_cam_is_sleep_busy(0, 0, awake_desired, 2000ull, 5000ull) == 1);

    /* P2-3: Once WillSleep sets sleep_in_progress != 0, streamWorker blocks new openHardware():
     *  - while hardware teardown is still running (inFlight > 0), sleep still waits for teardown;
     *  - the instant hardware teardown completes (inFlight == 0 && active == 0), desired=0 releases
     *    sleep immediately instead of burning the full 600 ms waiting on gLeaseUntilTicks! */
    const int sleeping_desired = (1 != 0) ? 0 : 2;
    assert(zizhan_cam_is_sleep_busy(1, 1, sleeping_desired, 2000ull, 5000ull) == 1);
    assert(zizhan_cam_is_sleep_busy(1, 0, sleeping_desired, 2000ull, 5000ull) == 1);
    assert(zizhan_cam_is_sleep_busy(0, 0, sleeping_desired, 2000ull, 5000ull) == 0);

    /* Lease expired and teardown completed -> sleep permitted again */
    assert(zizhan_cam_is_sleep_busy(0, 0, 2, 5000ull, 5000ull) == 0);
}

typedef struct {
    pthread_mutex_t lock;
    ZizhanCamFramePool pool;
    uint8_t bufs[ZIZHAN_CAM_FRAME_SLOTS][4096];
    volatile int stop;
} PoolStressCtx;

static void *writer_thread(void *arg)
{
    PoolStressCtx *ctx = (PoolStressCtx *)arg;
    for (uint32_t f = 1u; f <= 400u; ++f) {
        uint32_t epoch = 0u;
        pthread_mutex_lock(&ctx->lock);
        if ((f % 50u) == 0u) {
            zizhan_cam_pool_invalidate(&ctx->pool);
        }
        int slot = zizhan_cam_pool_acquire_write(&ctx->pool, (uint64_t)f * 10ull, 5000ull, &epoch);
        pthread_mutex_unlock(&ctx->lock);
        if (slot < 0) {
            continue;
        }
        const uint8_t tag = (uint8_t)((f & 0x7fu) | 0x80u);
        memset(ctx->bufs[slot], tag, sizeof(ctx->bufs[slot]));
        pthread_mutex_lock(&ctx->lock);
        uint32_t seq = 0u;
        (void)zizhan_cam_pool_publish_write(&ctx->pool, slot, epoch, &seq);
        pthread_mutex_unlock(&ctx->lock);
    }
    __atomic_store_n(&ctx->stop, 1, __ATOMIC_RELEASE);
    return NULL;
}

static void *reader_thread(void *arg)
{
    PoolStressCtx *ctx = (PoolStressCtx *)arg;
    uint8_t snap[4096];
    const uintptr_t rid = (uintptr_t)&snap;
    while (!__atomic_load_n(&ctx->stop, __ATOMIC_ACQUIRE)) {
        size_t off = 0u;
        int ok_full = 1;
        while (off < sizeof(snap)) {
            int slot = -1;
            pthread_mutex_lock(&ctx->lock);
            size_t got = zizhan_cam_pool_begin_read(&ctx->pool, rid, off, 256u, sizeof(snap),
                                                    256u, 100ull, 50000ull, &slot);
            pthread_mutex_unlock(&ctx->lock);
            if (got == 0u) {
                ok_full = 0;
                break;
            }
            memcpy(snap + off, ctx->bufs[slot] + off, got);
            pthread_mutex_lock(&ctx->lock);
            zizhan_cam_pool_end_read(&ctx->pool, slot);
            pthread_mutex_unlock(&ctx->lock);
            off += got;
        }
        if (ok_full && off == sizeof(snap)) {
            const uint8_t first = snap[0];
            assert(first != 0u);
            for (size_t i = 1u; i < sizeof(snap); ++i) {
                assert(snap[i] == first);
            }
        }
    }
    return NULL;
}

static void test_cam03_cam05_frame_pool(void)
{
    ZizhanCamFramePool p;
    zizhan_cam_pool_init(&p);
    uint8_t mem[ZIZHAN_CAM_FRAME_SLOTS][1024];
    memset(mem, 0, sizeof(mem));

    /* Publish frame 1 (fill=0x11) */
    uint32_t ep = 0u, seq = 0u;
    int ws = zizhan_cam_pool_acquire_write(&p, 10ull, 500ull, &ep);
    assert(ws == 0);
    memset(mem[ws], 0x11, sizeof(mem[ws]));
    assert(zizhan_cam_pool_publish_write(&p, ws, ep, &seq) == 1 && seq == 1u);

    /* Reader A starts chunked read at offset=0 (chunk=256 of 1024) -> pins slot 0 */
    int rs = -1;
    size_t got = zizhan_cam_pool_begin_read(&p, 0xaa01u, 0u, 256u, 1024u, 256u, 20ull, 500ull, &rs);
    assert(got == 256u && rs == 0 && p.pin_count[0] == 1u);
    zizhan_cam_pool_end_read(&p, rs);

    /* Writer publishes 3 new frames AND lens switch invalidates pool while Reader A is stalled! */
    for (unsigned k = 0u; k < 3u; ++k) {
        ws = zizhan_cam_pool_acquire_write(&p, 30ull + k, 500ull, &ep);
        assert(ws >= 0 && ws != 0); /* NEVER touches pinned slot 0! */
        memset(mem[ws], (int)(0x22u + k), sizeof(mem[ws]));
        assert(zizhan_cam_pool_publish_write(&p, ws, ep, &seq) == 1);
    }
    /* Stale epoch write discarded across CMD_OFF / lens switch */
    ws = zizhan_cam_pool_acquire_write(&p, 40ull, 500ull, &ep);
    assert(ws >= 0 && ws != 0);
    zizhan_cam_pool_invalidate(&p);
    assert(zizhan_cam_pool_publish_write(&p, ws, ep, &seq) == 0);
    assert(p.published_seq == 0u && p.published_slot == -1);

    /* Reader A finishes remaining 3 chunks cleanly from pinned slot 0 (still 0x11) and auto-unpins! */
    for (size_t off = 256u; off < 1024u; off += 256u) {
        got = zizhan_cam_pool_begin_read(&p, 0xaa01u, off, 256u, 1024u, 256u, 50ull, 500ull, &rs);
        assert(got == 256u && rs == 0);
        assert(mem[rs][off] == 0x11u && mem[rs][off + 255u] == 0x11u);
        zizhan_cam_pool_end_read(&p, rs);
    }
    assert(p.pin_count[0] == 0u);

    /* Stale pin expiry on crashed/aborted reader */
    ws = zizhan_cam_pool_acquire_write(&p, 60ull, 500ull, &ep);
    assert(ws >= 0);
    memset(mem[ws], 0x55, sizeof(mem[ws]));
    assert(zizhan_cam_pool_publish_write(&p, ws, ep, &seq) == 1);
    got = zizhan_cam_pool_begin_read(&p, 0xbb02u, 0u, 256u, 1024u, 256u, 100ull, 500ull, &rs);
    assert(got == 256u && p.pin_count[rs] == 1u);
    zizhan_cam_pool_end_read(&p, rs);
    /* After 500 ticks, pin expires cleanly and continuation at offset=256 returns 0 instead of tearing */
    int rs2 = -1;
    assert(zizhan_cam_pool_begin_read(&p, 0xbb02u, 256u, 256u, 1024u, 256u, 700ull, 500ull, &rs2) == 0u);
    assert(p.pin_count[rs] == 0u);

    /* Multi-threaded reader/writer stress */
    PoolStressCtx ctx;
    memset(&ctx, 0, sizeof(ctx));
    pthread_mutex_init(&ctx.lock, NULL);
    zizhan_cam_pool_init(&ctx.pool);
    pthread_t wt, rt1, rt2;
    assert(pthread_create(&wt, NULL, writer_thread, &ctx) == 0);
    assert(pthread_create(&rt1, NULL, reader_thread, &ctx) == 0);
    assert(pthread_create(&rt2, NULL, reader_thread, &ctx) == 0);
    assert(pthread_join(wt, NULL) == 0);
    assert(pthread_join(rt1, NULL) == 0);
    assert(pthread_join(rt2, NULL) == 0);
    pthread_mutex_destroy(&ctx.lock);
}

static void test_raw10_xl_cross_lens_size_switch(void)
{
    /* Regression: Reader A pins a 3.93 MiB IMX766 RAW10_XL frame (slot 0), then lens switches
     * mid-read to a smaller 1.31 MiB OV13B10 RAW10 frame (slot 1) and later back to 3.93 MiB.
     * Continuation reads MUST use the pinned slot's exact total bytes (no premature truncation
     * and zero pin_count leaks). */
    ZizhanCamFramePool p;
    zizhan_cam_pool_init(&p);
    const size_t xl_total = 64u + 3932160u;
    const size_t small_total = 64u + 1309440u;
    const size_t chunk = 16384u;

    uint32_t ep = 0u, seq = 0u;
    int ws0 = zizhan_cam_pool_acquire_write(&p, 10ull, 5000ull, &ep);
    assert(ws0 == 0);
    assert(zizhan_cam_pool_publish_write(&p, ws0, ep, &seq) == 1);

    /* Reader A begins reading XL frame on slot 0 */
    int rs = -1;
    size_t got = zizhan_cam_pool_begin_read(&p, 0xc001u, 0u, chunk, xl_total, chunk, 20ull, 5000ull, &rs);
    assert(got == chunk && rs == 0 && p.pin_count[0] == 1u);
    zizhan_cam_pool_end_read(&p, rs);

    /* Mid-read: lens switches to OV13B10 (smaller slot 1) while Reader A is past small_total! */
    int ws1 = zizhan_cam_pool_acquire_write(&p, 30ull, 5000ull, &ep);
    assert(ws1 >= 0 && ws1 != 0);
    assert(zizhan_cam_pool_publish_write(&p, ws1, ep, &seq) == 1);

    size_t off = got;
    while (off < xl_total) {
        /* Caller passes current published slot's SMALLER total_bytes (simulating camFrame()) */
        got = zizhan_cam_pool_begin_read(&p, 0xc001u, off, chunk, small_total, chunk, 40ull, 5000ull, &rs);
        assert(got > 0u && rs == 0);
        zizhan_cam_pool_end_read(&p, rs);
        off += got;
    }
    assert(off == xl_total);
    assert(p.pin_count[0] == 0u);
    assert(p.in_flight_copies[0] == 0u);

    /* Reverse direction: Reader B pins small_total (slot 1), then writer switches to xl_total (slot 0) */
    got = zizhan_cam_pool_begin_read(&p, 0xc002u, 0u, chunk, small_total, chunk, 50ull, 5000ull, &rs);
    assert(got == chunk && rs == ws1 && p.pin_count[ws1] == 1u);
    zizhan_cam_pool_end_read(&p, rs);

    int ws2 = zizhan_cam_pool_acquire_write(&p, 60ull, 5000ull, &ep);
    assert(ws2 >= 0 && ws2 != ws1);
    assert(zizhan_cam_pool_publish_write(&p, ws2, ep, &seq) == 1);

    off = got;
    while (off < small_total) {
        /* Caller passes current published slot's LARGER xl_total; Reader B MUST stop at small_total and unpin! */
        got = zizhan_cam_pool_begin_read(&p, 0xc002u, off, chunk, xl_total, chunk, 70ull, 5000ull, &rs);
        assert(got > 0u && rs == ws1);
        zizhan_cam_pool_end_read(&p, rs);
        off += got;
    }
    assert(off == small_total);
    assert(p.pin_count[ws1] == 0u);
    assert(p.in_flight_copies[ws1] == 0u);
    /* Extra read past EOF cleanly returns 0 without pinning */
    assert(zizhan_cam_pool_begin_read(&p, 0xc002u, small_total, chunk, xl_total, chunk, 80ull, 5000ull, &rs) == 0u);
    assert(p.pin_count[ws1] == 0u);
}

int main(void)
{
    test_cam01_smmu_lifecycle();
    test_cam02_sleep_busy();
    test_cam03_cam05_frame_pool();
    test_raw10_xl_cross_lens_size_switch();
    puts("PASS cam-safety");
    return 0;
}
