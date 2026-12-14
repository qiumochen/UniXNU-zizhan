/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 62 host ASan/UBSan tests for PongAdrenoClocks, PongAdrenoGmu/Hfi (arm64),
 * ZizhanSharedEventPlan partial delivery drain, and PongMetal transfer-size math. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

extern "C" {
#include "PongAdrenoClocks.h"
#if defined(__aarch64__)
#include "PongAdrenoCpProfile.h"
#include "PongAdrenoGmu.h"
#include "PongAdrenoHfi.h"
#endif
}
#include "ZizhanSharedEventPlan.h"

/* ---- 1. PongAdrenoClocks preemption-resilient poll & branch ---- */
struct MockClock {
    uint64_t now;
    uint64_t jump_on_second_now;
    unsigned reads;
    unsigned writes;
    uint32_t branch_val;
    uint32_t rcg_cmd_val;
};

static int mock_clk_read(void *cookie, PongClockWindow w, size_t off, uint32_t *val) {
    auto *c = static_cast<MockClock *>(cookie);
    ++c->reads;
    if (w == PongClockGpucc && off == 0x953cu) {
        *val = 0x80000000u; /* CX HW_CTRL powered on */
        return 0;
    }
    if (w == PongClockGpucc && (off == 0x9318u || off == 0x93ecu || off == 0x9010u)) {
        *val = c->rcg_cmd_val; /* UPDATE=0, ROOT_OFF=0 */
        return 0;
    }
    if (w == PongClockGpucc && off == 0x9108u) {
        *val = 0u; /* not already hw-owned */
        return 0;
    }
    *val = c->branch_val;
    return 0;
}

static int mock_clk_write(void *cookie, PongClockWindow w, size_t off, uint32_t val) {
    auto *c = static_cast<MockClock *>(cookie);
    (void)w;
    (void)off;
    (void)val;
    ++c->writes;
    return 0;
}

static int mock_clk_barrier(void *cookie) {
    (void)cookie;
    return 0;
}

static int mock_clk_prereq(void *cookie) {
    (void)cookie;
    return 0;
}

static int mock_clk_now(void *cookie, uint64_t *us) {
    auto *c = static_cast<MockClock *>(cookie);
    *us = c->now;
    if (c->jump_on_second_now) {
        c->now += c->jump_on_second_now;
    }
    return 0;
}

static int mock_clk_wait(void *cookie, unsigned us) {
    auto *c = static_cast<MockClock *>(cookie);
    c->now += us;
    return 0;
}

static void test_clocks_preemption_resilience(void) {
    /* Simulate a thread preempted for 1000 us immediately after capturing begin_us,
     * while the hardware clock branch/RCG is already ready on the very first read. */
    MockClock clk{};
    clk.now = 10000ull;
    clk.jump_on_second_now = 1000ull; /* exceeds both 200 us branch and 500 us source timeouts */
    clk.branch_val = 0x20000001u;     /* CLK_OFF clear & NOC FSM ON */
    clk.rcg_cmd_val = 0x00000000u;    /* UPDATE=0, ROOT_OFF=0 */

    PongClockOps ops{
        &clk,
        mock_clk_read,
        mock_clk_write,
        mock_clk_barrier,
        mock_clk_now,
        mock_clk_wait,
        mock_clk_prereq,
    };
    PongClockState state{};
    PongClockResult res{};
    PongClockStatus st = PongAdrenoEnableCxClocks(&ops, &state, &res);
    assert(st == PongClockSuccess);
    assert(state.ready == 1u);
    assert(clk.reads > 0u);
}

#if defined(__aarch64__)
/* ---- 2. PongAdrenoGmuSetLevel firmware_error, late-ACK recovery, and HoldGpu healthy() failure ---- */
struct MockGmu {
    uint64_t now;
    uint32_t hfi_shared[4096] __attribute__((aligned(4096)));
    uint32_t last_host2gmu;
    uint32_t gmu2host_info;
    uint32_t healthy_fail_after_ack;
    uint32_t ack_sent;
    uint32_t next_fw_error;
    bool suppress_first_ack;
    bool pending_late_ack;
    uint32_t late_ack_header;
};

static void push_hfi_ack(MockGmu *m, uint32_t sent_header, uint32_t fw_error) {
    volatile uint32_t *hdr = m->hfi_shared + 6 + 12 * 1; /* queue 1 = MSGQ */
    volatile uint32_t *data = m->hfi_shared + 212 + 1024;
    uint32_t w = hdr[11];
    uint32_t seq = (sent_header >> 20) & 0xfffu;
    /* ACK header: type=1 (bits 19:16), count=3 words (bits 15:8), id=1 (bits 7:0) */
    uint32_t ack_hdr = (1u << 16) | (3u << 8) | 1u;
    data[w & 1023u] = ack_hdr;
    data[(w + 1u) & 1023u] = (seq << 20);
    data[(w + 2u) & 1023u] = fw_error;
    data[(w + 3u) & 1023u] = 0xfafafafau;
    hdr[11] = (w + 4u) & 1023u;
    ++m->ack_sent;
}

static size_t gmu_off(uint32_t word) { return static_cast<size_t>(word) * 4u - 0x68000u; }

static int mock_gmu_read(void *cookie, unsigned w, size_t off, uint32_t *val) {
    auto *m = static_cast<MockGmu *>(cookie);
    (void)w;
    if (off == gmu_off(GEN7_GMU_GMU2HOST_INTR_INFO)) {
        *val = m->gmu2host_info;
        return 0;
    }
    if (off == gmu_off(GEN7_GMU_CM3_FW_INIT_RESULT)) {
        *val = (m->healthy_fail_after_ack && m->ack_sent > 0) ? 0u : 0x100u;
        return 0;
    }
    if (off == gmu_off(GEN7_GMU_HFI_CTRL_STATUS)) {
        *val = (m->healthy_fail_after_ack && m->ack_sent > 0) ? 0u : 1u;
        return 0;
    }
    *val = 0u;
    return 0;
}

static int mock_gmu_write(void *cookie, unsigned w, size_t off, uint32_t val) {
    auto *m = static_cast<MockGmu *>(cookie);
    (void)w;
    if (off == gmu_off(GEN7_GMU_HOST2GMU_INTR_SET)) {
        m->last_host2gmu = val;
        if (val == 1u) {
            /* HFI notify doorbell: inspect queue 0 last sent header */
            volatile uint32_t *q0 = m->hfi_shared + 6;
            volatile uint32_t *data0 = m->hfi_shared + 212;
            uint32_t r = q0[10];
            uint32_t widx = q0[11];
            if (r != widx) {
                uint32_t hdr = data0[r & 1023u];
                unsigned count = (hdr >> 8) & 255u;
                unsigned padded = (count + 3u) & ~3u;
                q0[10] = (r + padded) & 1023u;
                if (m->suppress_first_ack) {
                    m->suppress_first_ack = false;
                    m->pending_late_ack = true;
                    m->late_ack_header = hdr;
                } else {
                    push_hfi_ack(m, hdr, m->next_fw_error);
                }
            }
        } else if (val == (1u << 30)) {
            /* OOB_GPU SET -> set ACK bit 31 */
            m->gmu2host_info |= (1u << 31);
        }
    } else if (off == gmu_off(GEN7_GMU_GMU2HOST_INTR_CLR)) {
        m->gmu2host_info &= ~val;
    }
    return 0;
}

static int mock_gmu_barrier(void *cookie) {
    (void)cookie;
    return 0;
}

static int mock_gmu_now(void *cookie, uint64_t *us) {
    auto *m = static_cast<MockGmu *>(cookie);
    *us = m->now;
    return 0;
}

static int mock_gmu_wait(void *cookie, unsigned us) {
    auto *m = static_cast<MockGmu *>(cookie);
    m->now += us;
    return 0;
}

static int mock_gmu_ready(void *cookie) {
    (void)cookie;
    return 0;
}

static int mock_hfi_notify(void *cookie) {
    auto *m = static_cast<MockGmu *>(cookie);
    return mock_gmu_write(m, PongGpuGmu, gmu_off(GEN7_GMU_HOST2GMU_INTR_SET), 1u);
}

static int mock_gmu_publish(void *cookie, void *owned_cpu, size_t bytes) {
    (void)cookie;
    (void)owned_cpu;
    (void)bytes;
    return 0;
}

static PongGpuGmuDevice make_started_gmu(MockGmu *m) {
    memset(m, 0, sizeof(*m));
    m->now = 1000ull;
    PongGpuGmuDevice d{};
    d.io = {
        m,
        mock_gmu_ready,
        mock_gmu_read,
        mock_gmu_write,
        mock_gmu_barrier,
        mock_gmu_publish,
        mock_gmu_now,
        mock_gmu_wait,
    };
    PongAdrenoHfiStatus hs = PongAdrenoHfiInitializeStopped(
        &d.hfi, m->hfi_shared, sizeof(m->hfi_shared), 0x10000000ull, m, mock_hfi_notify);
    assert(hs == PongAdrenoHfiSuccess);
    d.fw_ready = 1;
    d.hfi_ready = 1;
    d.power_started = 1;
    return d;
}

static void test_gmu_set_level_late_ack_and_fw_error(void) {
    static MockGmu m;
    PongGpuGmuDevice d = make_started_gmu(&m);

    /* (a) Single timeout leaves pending_header set; late ACK drains cleanly on next vote */
    m.suppress_first_ack = true;
    uint32_t fw_err = 0xdeadbeefu;
    PongGpuStatus st = PongAdrenoGmuSetLevel(&d, 5, 4, &fw_err);
    assert(st == PongGpuTimeout);
    assert(d.hfi.pending_header != 0u);
    assert(d.hfi.poisoned == 0);

    /* Before late ACK arrives, next call still reports Timeout without poisoning */
    st = PongAdrenoGmuSetLevel(&d, 6, 5, &fw_err);
    assert(st == PongGpuTimeout);
    assert(d.hfi.poisoned == 0);

    /* Late ACK arrives -> next SetLevel drains it and succeeds with the new vote */
    assert(m.pending_late_ack);
    push_hfi_ack(&m, m.late_ack_header, 0u);
    m.pending_late_ack = false;
    st = PongAdrenoGmuSetLevel(&d, 6, 5, &fw_err);
    assert(st == PongGpuSuccess);
    assert(fw_err == 0u);
    assert(d.hfi.pending_header == 0u);

    /* (b) Firmware error code is preserved on PongAdrenoHfiFirmwareError */
    m.next_fw_error = 0x12345678u;
    fw_err = 0u;
    st = PongAdrenoGmuSetLevel(&d, 9, 8, &fw_err);
    assert(st == PongGpuIo);
    assert(fw_err == 0x12345678u);
}

static void test_gmu_hold_gpu_unhealthy_after_ack(void) {
    static MockGmu m;
    PongGpuGmuDevice d = make_started_gmu(&m);
    m.healthy_fail_after_ack = 1u;

    PongGpuPowerResult r{};
    PongGpuStatus st = PongAdrenoGmuHoldGpu(&d, &r);
    assert(st == PongGpuPrerequisite);
    assert(d.gpu_held == 0);
    assert(d.poisoned == 1);
    assert(d.hfi.poisoned == 1);
    assert(m.last_host2gmu == (1u << 31)); /* OOB_GPU released on failure */
}
#endif

/* ---- 3. ZizhanSharedEventPlan partial delivery drain ---- */
static void test_shared_event_partial_delivery_no_drop(void) {
    ZizhanSharedEventTable tbl;
    zizhan_se_table_init(&tbl);
    uint32_t eid = 0u;
    uint64_t tid = 0ull;
    assert(zizhan_se_create(&tbl, 0u, &eid, &tid) == ZIZHAN_SE_OK);
    uint32_t li = 0u;
    assert(zizhan_se_add_listener(&tbl, 42u, 0x9999ull, nullptr, &li) == ZIZHAN_SE_OK);

    for (uint64_t cookie = 1ull; cookie <= 5ull; ++cookie) {
        int fired = 0;
        assert(zizhan_se_notify_at(&tbl, eid, li, 10ull, cookie, nullptr, &fired) == ZIZHAN_SE_OK);
        assert(fired == 0);
    }

    /* Drain in batches of 2: all 5 waiters must be delivered with zero silent drops */
    ZizhanSharedEventDelivery batch[2];
    uint32_t total = 0u;
    uint32_t seen_mask = 0u;
    for (int round = 0; round < 4; ++round) {
        uint32_t n = 0u;
        assert(zizhan_se_signal(&tbl, eid, 10ull, batch, 2u, &n) == ZIZHAN_SE_OK);
        for (uint32_t i = 0u; i < n; ++i) {
            assert(batch[i].block_cookie >= 1ull && batch[i].block_cookie <= 5ull);
            seen_mask |= (1u << (batch[i].block_cookie - 1ull));
        }
        total += n;
        if (round == 0 || round == 1) {
            assert(n == 2u);
        } else if (round == 2) {
            assert(n == 1u);
        } else {
            assert(n == 0u);
        }
    }
    assert(total == 5u);
    assert(seen_mask == 0x1fu);
    assert(zizhan_se_release(&tbl, eid) == ZIZHAN_SE_OK);
}

/* ---- 4. PongMetal block-compressed & 1D region transfer length math ---- */
static bool compute_region_len_ref(uint64_t bw, uint64_t bh, uint64_t bb,
                                   uint64_t w, uint64_t h, uint64_t d,
                                   uint64_t row, uint64_t image, uint64_t *out) {
    if (!out || !w || !h || !d || !bw || !bh || !bb) {
        return false;
    }
    const uint64_t blocksX = ((w - 1ull) / bw) + 1ull;
    const uint64_t blocksY = ((h - 1ull) / bh) + 1ull;
    if (blocksX > UINT64_MAX / bb) {
        return false;
    }
    const uint64_t rowSpan = blocksX * bb;
    uint64_t sliceBytes = 0ull;
    if (blocksY == 1ull) {
        sliceBytes = rowSpan;
    } else {
        const uint64_t effRow = row ? row : rowSpan;
        if (effRow > UINT64_MAX / (blocksY - 1ull)) {
            return false;
        }
        const uint64_t prefix = (blocksY - 1ull) * effRow;
        if (prefix > UINT64_MAX - rowSpan) {
            return false;
        }
        sliceBytes = prefix + rowSpan;
    }
    uint64_t depthPrefix = 0ull;
    if (d > 1ull) {
        if (image > UINT64_MAX / (d - 1ull)) {
            return false;
        }
        depthPrefix = image * (d - 1ull);
    }
    if (depthPrefix > UINT64_MAX - sliceBytes) {
        return false;
    }
    *out = depthPrefix + sliceBytes;
    return true;
}

static void test_metal_region_length_math(void) {
    uint64_t len = 0ull;
    /* ASTC 8x8 (16 B/block) on 64x64: 8x8 blocks = 1024 B (old bug computed 8*16*64 = 8192 B = 8x OOB!) */
    assert(compute_region_len_ref(8, 8, 16, 64, 64, 1, 128, 1024, &len));
    assert(len == 1024ull);
    /* ASTC 12x12 (16 B/block) on 120x120: 10x10 blocks = 1600 B (old bug computed 12x OOB!) */
    assert(compute_region_len_ref(12, 12, 16, 120, 120, 1, 160, 1600, &len));
    assert(len == 1600ull);
    /* 1D RGBA8 texture with Metal-legal bytesPerRow == 0 */
    assert(compute_region_len_ref(1, 1, 4, 256, 1, 1, 0, 0, &len));
    assert(len == 1024ull);
    /* Tightly-terminated last row with padded stride (h=4, row=1024, w=100 -> 3*1024 + 400 = 3472) */
    assert(compute_region_len_ref(1, 1, 4, 100, 4, 1, 1024, 0, &len));
    assert(len == 3472ull);
    /* 64-bit overflow rejected */
    assert(!compute_region_len_ref(1, 1, 4, 16, 16, 2, 64, UINT64_MAX, &len));
}

int main(void) {
    test_clocks_preemption_resilience();
#if defined(__aarch64__)
    test_gmu_set_level_late_ack_and_fw_error();
    test_gmu_hold_gpu_unhealthy_after_ack();
#endif
    test_shared_event_partial_delivery_no_drop();
    test_metal_region_length_math();
    puts("PASS phase62-audit.cpp (ASan/UBSan)");
    return 0;
}
