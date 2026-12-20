/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* UAT-02 / Host Task #56: ASan/UBSan boundary & integer-overflow regression for the pure-host
 * drivers/PongWifi headers:
 *   - drivers/PongWifi/PongWifiLease.h
 *   - drivers/PongWifi/PongWifiNotify.h
 *   - drivers/PongWifi/PongWifiMsi.h
 *   - drivers/PongWifi/ath11k/compat/PongWait.h
 *
 * Uses exact-size heap allocations so ASan catches any 1-byte over-read or over-write,
 * plus UBSan (-fno-sanitize-recover=undefined) for shift/signed/alignment UB. */

#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "PongWifiLease.h"
#include "PongWifiMsi.h"
#include "PongWifiNotify.h"

/* Minimal host stubs for ath11k/compat/PongWait.h (no external shims required). */
static unsigned long g_wait_jiffies = 0ul;
static int g_wait_busy = 0;
static int g_wait_refill_at = -1;
static int g_wait_pumps = 0;
static int g_wait_idles = 0;
static int g_wait_credit = 0;

#define jiffies (g_wait_jiffies)
#define time_before(a, b) ((long)((unsigned long)(a) - (unsigned long)(b)) < 0L)

static int lx_pump(void)
{
    ++g_wait_pumps;
    if (g_wait_refill_at >= 0 && g_wait_pumps >= g_wait_refill_at) {
        g_wait_credit = 1;
    }
    if (g_wait_busy) {
        ++g_wait_jiffies;
        return 1;
    }
    return 0;
}

static void lx_idle(unsigned int ms)
{
    ++g_wait_idles;
    g_wait_jiffies += ms;
}

#include "ath11k/compat/PongWait.h"

static int g_checks = 0;

#define CHECK(cond)                                                                       \
    do {                                                                                  \
        ++g_checks;                                                                       \
        if (!(cond)) {                                                                    \
            std::fprintf(stderr, "CHECK FAILED %s:%d: %s\n", __FILE__, __LINE__, #cond);  \
            std::exit(1);                                                                 \
        }                                                                                 \
    } while (0)

static uint32_t g_rng = 0x56001337u;
static uint32_t rng_next(void)
{
    g_rng = g_rng * 1664525u + 1013904223u;
    return g_rng;
}

static uint8_t *alloc_exact(size_t n)
{
    uint8_t *p = static_cast<uint8_t *>(std::malloc(n == 0u ? 1u : n));
    CHECK(p != nullptr);
    if (n > 0u) {
        std::memset(p, 0, n);
    }
    return p;
}

static void fill_valid_dhcp_prefix(uint8_t *pkt, const uint8_t mac[6])
{
    pkt[0] = 2u; /* BOOTREPLY */
    pkt[1] = 1u; /* Ethernet */
    pkt[2] = 6u; /* HLEN = 6 */
    pkt[4] = 0x12u;
    pkt[5] = 0x34u;
    pkt[6] = 0x56u;
    pkt[7] = 0x78u;
    pkt[16] = 10u;
    pkt[17] = 0u;
    pkt[18] = 0u;
    pkt[19] = 42u;
    std::memcpy(pkt + 28, mac, 6);
    std::memcpy(pkt + 236, "\x63\x82\x53\x63", 4);
}

/* ------------------------------------------------------------------ PongWifiLease.h */
static void test_wifi_lease(void)
{
    const uint8_t mac[6] = {0x02u, 0x03u, 0x7fu, 0x11u, 0x22u, 0x33u};
    const uint8_t be_bytes[2] = {0xffu, 0x80u};
    CHECK(pong_wifi_be16(nullptr) == 0u);
    CHECK(pong_wifi_be16(be_bytes) == 0xff80u);

    /* NULL pointer safety across every lease & timeline entry point. */
    struct pong_wifi_lease lease = {};
    uint8_t valid_opts[] = {
        0u,
        53u, 1u, 5u,
        1u, 4u, 255u, 255u, 255u, 0u,
        3u, 4u, 10u, 0u, 0u, 1u,
        6u, 20u,
        1u, 1u, 1u, 1u,
        8u, 8u, 8u, 8u,
        9u, 9u, 9u, 9u,
        4u, 2u, 2u, 1u,
        4u, 2u, 2u, 2u, /* 5th DNS entry must be safely ignored (cap = 4) */
        51u, 4u, 0xffu, 0xffu, 0xffu, 0xffu, /* lease_seconds = UINT32_MAX (no signed shift UB) */
        255u
    };
    const size_t full_len = 240u + sizeof(valid_opts);
    uint8_t *pkt = alloc_exact(full_len);
    fill_valid_dhcp_prefix(pkt, mac);
    std::memcpy(pkt + 240, valid_opts, sizeof(valid_opts));

    CHECK(pong_wifi_dhcp_fields(nullptr, full_len, mac, &lease) == 0u);
    CHECK(pong_wifi_dhcp_fields(pkt, full_len, nullptr, &lease) == 0u);
    CHECK(pong_wifi_dhcp_fields(pkt, full_len, mac, nullptr) == 5u); /* NULL lease out still parses type safely */

    CHECK(pong_wifi_dhcp_fields(pkt, full_len, mac, &lease) == 5u);
    CHECK(lease.version == PONG_WIFI_LEASE_VERSION);
    CHECK(lease.dns_count == PONG_WIFI_LEASE_DNS_MAX);
    CHECK(lease.lease_seconds == UINT32_MAX);
    CHECK(lease.dns[3][0] == 4u && lease.dns[3][3] == 1u);

    /* Exact-size truncated packets for every prefix length 0..full_len-1: ASan guards every read. */
    for (size_t cut = 0u; cut < full_len; ++cut) {
        uint8_t *trunc = alloc_exact(cut);
        if (cut > 0u) {
            std::memcpy(trunc, pkt, cut);
        }
        struct pong_wifi_lease out = {};
        const unsigned mt = pong_wifi_dhcp_fields(trunc, cut, mac, &out);
        CHECK(mt == 0u && out.version == 0u);
        std::free(trunc);
    }

    /* Malformed TLV option lengths right at the exact heap end. */
    {
        /* Option code at exact final byte (no len byte). */
        uint8_t *p1 = alloc_exact(241u);
        fill_valid_dhcp_prefix(p1, mac);
        p1[240] = 53u;
        struct pong_wifi_lease out = {};
        CHECK(pong_wifi_dhcp_fields(p1, 241u, mac, &out) == 0u);
        std::free(p1);

        /* Option len = 255 exceeding remaining bytes. */
        uint8_t *p2 = alloc_exact(242u);
        fill_valid_dhcp_prefix(p2, mac);
        p2[240] = 6u;
        p2[241] = 255u;
        CHECK(pong_wifi_dhcp_fields(p2, 242u, mac, &out) == 0u);
        std::free(p2);

        /* Option 6 len=0 and unaligned len=6/len=3 must not OOB read or populate dns. */
        uint8_t odd_opts[] = {53u, 1u, 5u, 6u, 0u, 6u, 3u, 1u, 2u, 3u, 3u, 3u, 1u, 2u, 3u, 1u, 3u, 1u, 2u, 3u, 51u, 3u, 1u, 2u, 3u, 255u};
        uint8_t *p3 = alloc_exact(240u + sizeof(odd_opts));
        fill_valid_dhcp_prefix(p3, mac);
        std::memcpy(p3 + 240, odd_opts, sizeof(odd_opts));
        CHECK(pong_wifi_dhcp_fields(p3, 240u + sizeof(odd_opts), mac, &out) == 5u);
        CHECK(out.version == 0u && out.dns_count == 0u);
        std::free(p3);

        /* All pad (0) bytes without END (255) must return 0. */
        uint8_t *p4 = alloc_exact(260u);
        fill_valid_dhcp_prefix(p4, mac);
        CHECK(pong_wifi_dhcp_fields(p4, 260u, mac, &out) == 0u);
        std::free(p4);
    }

    /* Random malformed option streams in exact-size heap buffers under ASan/UBSan. */
    for (unsigned iter = 0u; iter < 5000u; ++iter) {
        const size_t opt_len = 1u + (rng_next() % 128u);
        const size_t total = 240u + opt_len;
        uint8_t *fuzz = alloc_exact(total);
        fill_valid_dhcp_prefix(fuzz, mac);
        for (size_t j = 0u; j < opt_len; ++j) {
            fuzz[240u + j] = static_cast<uint8_t>(rng_next() & 0xffu);
        }
        struct pong_wifi_lease out = {};
        const unsigned mt = pong_wifi_dhcp_fields(fuzz, total, mac, &out);
        CHECK(mt <= 255u);
        CHECK(out.dns_count <= PONG_WIFI_LEASE_DNS_MAX);
        std::free(fuzz);
    }

    /* Lease tracker NULL safety + uint64_t saturation near UINT64_MAX. */
    pong_wifi_lease_link(nullptr, true);
    pong_wifi_lease_packet(nullptr, true, 3u, pkt, &lease, 10ull);
    CHECK(pong_wifi_lease_snapshot(nullptr, 10ull).version == 0u);

    struct pong_wifi_lease_tracker tr = {};
    uint8_t req_hdr[8] = {1u, 1u, 6u, 0u, 0x12u, 0x34u, 0x56u, 0x78u};
    pong_wifi_lease_link(&tr, true);
    /* Near-UINT64_MAX REQUEST must saturate request_until to UINT64_MAX instead of wrapping to 109. */
    const uint64_t t_req = UINT64_MAX - 10ull;
    pong_wifi_lease_packet(&tr, true, 3u, req_hdr, nullptr, t_req);
    CHECK(tr.requested && tr.request_until == UINT64_MAX);
    /* Matching ACK near UINT64_MAX with lease_seconds = UINT32_MAX must saturate expires to UINT64_MAX. */
    const uint64_t t_ack = UINT64_MAX - 5ull;
    pong_wifi_lease_packet(&tr, false, 5u, pkt, &lease, t_ack);
    CHECK(!tr.requested && tr.expires == UINT64_MAX);
    const struct pong_wifi_lease snap = pong_wifi_lease_snapshot(&tr, UINT64_MAX - 1ull);
    CHECK(snap.version == PONG_WIFI_LEASE_VERSION && snap.sequence == 1ull);
    CHECK(pong_wifi_lease_snapshot(&tr, UINT64_MAX).version == 0u);

    /* DHCP timeline NULL safety, uint32 saturation, and type > 255 truncation guard. */
    pong_wifi_dhcp_timeline_link(nullptr, true, 100ull);
    pong_wifi_dhcp_timeline_packet(nullptr, true, 1u, 100ull);
    CHECK(pong_wifi_dhcp_timeline_class(nullptr) == PONG_WIFI_DHCP_PENDING);
    CHECK(pong_wifi_dhcp_ps_inhibit(nullptr, 100ull) == 0);
    CHECK(std::strcmp(pong_wifi_dhcp_delay_name(static_cast<enum pong_wifi_dhcp_delay>(7)), "unknown") == 0);

    struct pong_wifi_dhcp_timeline tl = {};
    tl.links = UINT32_MAX;
    pong_wifi_dhcp_timeline_link(&tl, true, 1000ull);
    CHECK(tl.links == UINT32_MAX); /* saturated, no wrap to 0 */
    /* type = 0x103 must NOT alias via (uint8_t) truncation to 3 (DHCPREQUEST). */
    pong_wifi_dhcp_timeline_packet(&tl, true, 0x103u, 1010ull);
    CHECK(tl.first_out_type == 0u && tl.out_total == 1u);
    /* Saturate counters at UINT32_MAX so wraparound never clobbers first_out_type or misclassifies as DIRECT. */
    tl.out_total = UINT32_MAX;
    tl.out_discover = UINT32_MAX;
    tl.out_request = UINT32_MAX;
    tl.in_offer = UINT32_MAX;
    tl.in_nak = UINT32_MAX;
    tl.first_out_type = 1u;
    pong_wifi_dhcp_timeline_packet(&tl, true, 1u, 1020ull);
    pong_wifi_dhcp_timeline_packet(&tl, true, 3u, 1030ull);
    pong_wifi_dhcp_timeline_packet(&tl, false, 2u, 1040ull);
    pong_wifi_dhcp_timeline_packet(&tl, false, 6u, 1050ull);
    CHECK(tl.out_total == UINT32_MAX && tl.out_discover == UINT32_MAX && tl.out_request == UINT32_MAX);
    CHECK(tl.in_offer == UINT32_MAX && tl.in_nak == UINT32_MAX && tl.first_out_type == 1u);
    /* Backward clock on ACK clamps ack_ms to 0 (no underflow). */
    pong_wifi_dhcp_timeline_packet(&tl, false, 5u, 500ull);
    CHECK(tl.acked && tl.ack_ms == 0ull);
    CHECK(pong_wifi_dhcp_timeline_class(&tl) == PONG_WIFI_DHCP_LOST_DISCOVER);
    /* Backward clock and UINT64_MAX boundary on PS inhibit. */
    pong_wifi_dhcp_timeline_link(&tl, false, 2000ull);
    pong_wifi_dhcp_timeline_link(&tl, true, UINT64_MAX - 10ull);
    CHECK(pong_wifi_dhcp_ps_inhibit(&tl, UINT64_MAX - 11ull) == 0);
    CHECK(pong_wifi_dhcp_ps_inhibit(&tl, UINT64_MAX - 10ull) == 1);
    CHECK(pong_wifi_dhcp_ps_inhibit(&tl, UINT64_MAX) == 1);

    std::free(pkt);
}

/* ------------------------------------------------------------------ PongWifiNotify.h */
static void test_wifi_notify(void)
{
    struct pong_wifi_notification ev = {3u, 0, -42, 1u, 1u};
    struct pong_wifi_notification out = {};

    /* NULL safety across every entry point. */
    CHECK(!pong_wifi_notification_push(nullptr, ev));
    CHECK(!pong_wifi_notification_pop(nullptr, &out));
    struct pong_wifi_notification_queue q = {};
    CHECK(!pong_wifi_notification_pop(&q, nullptr));
    pong_wifi_notification_reset(nullptr);
    CHECK(pong_wifi_assoc_sequence(true, true, false, nullptr) == 0u);

    /* Corrupted ring indices/counts must never OOB read/write or overflow unsigned addition. */
    q.first = PONG_WIFI_NOTIFY_CAPACITY;
    q.count = 1u;
    CHECK(!pong_wifi_notification_pop(&q, &out));
    CHECK(!pong_wifi_notification_push(&q, ev));

    q.first = UINT_MAX;
    q.count = 1u;
    CHECK(!pong_wifi_notification_pop(&q, &out));
    CHECK(!pong_wifi_notification_push(&q, ev));

    q.first = 0u;
    q.count = PONG_WIFI_NOTIFY_CAPACITY + 1u;
    CHECK(!pong_wifi_notification_push(&q, ev));
    CHECK(!pong_wifi_notification_pop(&q, &out));

    q.first = 0u;
    q.count = UINT_MAX;
    CHECK(!pong_wifi_notification_push(&q, ev));
    CHECK(!pong_wifi_notification_pop(&q, &out));

    /* Clean reset restores normal FIFO operation across wraparound stress. */
    pong_wifi_notification_reset(&q);
    uint32_t next_in = 1u, next_out = 1u;
    for (unsigned step = 0u; step < 2000u; ++step) {
        if ((rng_next() & 1u) != 0u) {
            struct pong_wifi_notification e = {1u, static_cast<int32_t>(next_in), -50, 1u, next_in};
            const bool pushed = pong_wifi_notification_push(&q, e);
            if (pushed) {
                ++next_in;
            } else {
                CHECK(q.count == PONG_WIFI_NOTIFY_CAPACITY);
            }
        } else {
            const bool popped = pong_wifi_notification_pop(&q, &out);
            if (popped) {
                CHECK(out.gen == next_out);
                ++next_out;
            } else {
                CHECK(q.count == 0u);
            }
        }
        CHECK(q.first < PONG_WIFI_NOTIFY_CAPACITY && q.count <= PONG_WIFI_NOTIFY_CAPACITY);
    }
    while (pong_wifi_notification_pop(&q, &out)) {
        CHECK(out.gen == next_out++);
    }
    CHECK(next_out == next_in);

    /* Exact-size heap output array for assoc_sequence across all 8 boolean combinations. */
    auto *steps = static_cast<enum pong_wifi_assoc_step *>(
        std::malloc(PONG_WIFI_ASSOC_STEPS_MAX * sizeof(enum pong_wifi_assoc_step)));
    CHECK(steps != nullptr);
    for (int ok = 0; ok < 2; ++ok) {
        for (int keyed = 0; keyed < 2; ++keyed) {
            for (int legacy = 0; legacy < 2; ++legacy) {
                const unsigned n = pong_wifi_assoc_sequence(ok != 0, keyed != 0, legacy != 0, steps);
                CHECK(n >= 1u && n <= PONG_WIFI_ASSOC_STEPS_MAX);
                if (!ok) {
                    CHECK(n == 1u && steps[0] == PONG_WIFI_STEP_ASSOC_DONE);
                }
            }
        }
    }
    std::free(steps);

    /* Link-on delay boundary extremes. */
    CHECK(pong_wifi_linkon_delay_ms(true, true, false, 0u) == 0u);
    CHECK(pong_wifi_linkon_delay_ms(true, true, false, PONG_WIFI_LINKON_DELAY_MAX_MS) == PONG_WIFI_LINKON_DELAY_MAX_MS);
    CHECK(pong_wifi_linkon_delay_ms(true, true, false, UINT32_MAX) == PONG_WIFI_LINKON_DELAY_MAX_MS);
    CHECK(pong_wifi_linkon_delay_ms(true, false, false, UINT32_MAX) == 0u);
    CHECK(pong_wifi_linkon_delay_ms(false, true, false, UINT32_MAX) == 0u);
    CHECK(pong_wifi_linkon_delay_ms(true, true, true, UINT32_MAX) == 0u);
}

/* ------------------------------------------------------------------ PongWifiMsi.h */
static void test_wifi_msi(void)
{
    /* NULL safety across every MSI / IRQ-gate / busy-budget entry point. */
    pong_wifi_msi_init(nullptr);
    CHECK(pong_wifi_msi_on_irq(nullptr, 0u) == 0);
    CHECK(pong_wifi_msi_on_irq(nullptr, 1u) == 0);
    CHECK(pong_wifi_msi_worker_step(nullptr, 0ull, 0u) == 0);
    pong_wifi_irq_gate_init(nullptr);
    uint32_t w1c = 0xdeadbeefu;
    CHECK(pong_wifi_irq_gate_due(nullptr, 0ull, 0u, 0xffu, 100u, 0, &w1c) == 1 && w1c == 0u);
    CHECK(pong_wifi_irq_gate_due(nullptr, 0ull, 0u, 0xffu, 100u, 0, nullptr) == 1);
    pong_wifi_busy_reset(nullptr);
    CHECK(pong_wifi_busy_should_yield(nullptr, 1, 0ull, 0) == 0);

    /* Corrupted empty_streak == UINT32_MAX must saturate and mask instead of wrapping to 0. */
    PongWifiMsiGuard g;
    pong_wifi_msi_init(&g);
    g.empty_streak = UINT32_MAX;
    CHECK(pong_wifi_msi_on_irq(&g, 0u) == 1 && g.masked == 1u && g.empty_streak == UINT32_MAX);

    /* Corrupted strikes == UINT32_MAX must saturate and trigger permanent_fallback (return 2). */
    g.strikes = UINT32_MAX;
    g.rearm_at_ms = 0ull;
    CHECK(pong_wifi_msi_worker_step(&g, 1000ull, 0u) == 2 && g.permanent_fallback == 1u && g.strikes == UINT32_MAX);

    /* Near-UINT64_MAX cooldown scheduling must saturate rearm_at_ms instead of wrapping to 0 or small values. */
    pong_wifi_msi_init(&g);
    g.masked = 1u;
    /* now_ms = UINT64_MAX - 99: adding 100 without saturation wraps to 0 (the "unscheduled" sentinel!). */
    const uint64_t t_wrap0 = UINT64_MAX - (PONG_WIFI_MSI_COOLDOWN_MS - 1ull);
    CHECK(pong_wifi_msi_worker_step(&g, t_wrap0, 5u) == 0);
    CHECK(g.strikes == 1u && g.rearm_at_ms == UINT64_MAX);
    /* Next tick before UINT64_MAX must stay in cooldown and NOT charge a second strike! */
    CHECK(pong_wifi_msi_worker_step(&g, UINT64_MAX - 1ull, 5u) == 0);
    CHECK(g.strikes == 1u && g.masked == 1u && g.permanent_fallback == 0u);
    /* At UINT64_MAX cooldown completes and re-arms cleanly. */
    CHECK(pong_wifi_msi_worker_step(&g, UINT64_MAX, 5u) == 1);
    CHECK(g.masked == 0u && g.rearm_at_ms == 0ull);

    /* Now test now_ms = UINT64_MAX - 50 (would wrap to 49 and immediately re-arm without saturation). */
    g.masked = 1u;
    CHECK(pong_wifi_msi_worker_step(&g, UINT64_MAX - 50ull, 5u) == 0);
    CHECK(g.rearm_at_ms == UINT64_MAX && g.masked == 1u);
    CHECK(pong_wifi_msi_worker_step(&g, UINT64_MAX - 49ull, 5u) == 0 && g.masked == 1u);

    /* IRQ gate backward clock step must NOT underflow (now_ms - last_raise_ms) and falsely fire. */
    PongWifiIrqGate gate;
    pong_wifi_irq_gate_init(&gate);
    CHECK(pong_wifi_irq_gate_due(&gate, 5000ull, 0u, 0u, 100u, 0, &w1c) == 1);
    CHECK(gate.fallback_raises == 1u && gate.last_raise_ms == 5000ull);
    /* Backward step: now_ms = 4990 < 5000 -> must return 0 (no spurious raise) and re-anchor to 4990. */
    CHECK(pong_wifi_irq_gate_due(&gate, 4990ull, 0u, 0u, 100u, 0, &w1c) == 0);
    CHECK(gate.fallback_raises == 1u && gate.last_raise_ms == 4990ull);
    /* 99 ms after re-anchor still quiet; 100 ms after re-anchor fires cleanly! */
    CHECK(pong_wifi_irq_gate_due(&gate, 5089ull, 0u, 0u, 100u, 0, &w1c) == 0);
    CHECK(pong_wifi_irq_gate_due(&gate, 5090ull, 0u, 0u, 100u, 0, &w1c) == 1);
    CHECK(gate.fallback_raises == 2u);
    /* DBI W1C wake with NULL w1c_out pointer must not crash. */
    CHECK(pong_wifi_irq_gate_due(&gate, 5095ull, 0u, 0x1234u, 100u, 0, nullptr) == 1);
    CHECK(gate.dbi_w1c_wakes == 1u);

    /* Busy yield budget: corrupted streak == UINT32_MAX must yield immediately instead of wrapping to 0. */
    PongWifiBusyBudget bb;
    pong_wifi_busy_reset(&bb);
    bb.streak = UINT32_MAX;
    bb.burst_start_us = 1000ull;
    CHECK(pong_wifi_busy_should_yield(&bb, 1, 1001ull, 0) == 1);
    CHECK(bb.streak == 0u && bb.burst_start_us == 0ull);
    /* Backward timestamp during busy burst still yields cleanly at step 16. */
    for (unsigned s = 1u; s < PONG_WIFI_BUSY_BURST_MAX; ++s) {
        CHECK(pong_wifi_busy_should_yield(&bb, 1, 5000ull - s, 0) == 0);
    }
    CHECK(pong_wifi_busy_should_yield(&bb, 1, 4000ull, 0) == 1 && bb.streak == 0u);

    /* Extreme timestamp / uint32 policy boundary sweep. */
    CHECK(pong_wifi_in_wake_boost(UINT64_MAX, UINT64_MAX) == 0);
    CHECK(pong_wifi_in_wake_boost(UINT64_MAX - 1ull, UINT64_MAX) == 1);
    CHECK(pong_wifi_in_active_burst(100ull, 200ull) == 0); /* backward clock */
    CHECK(pong_wifi_in_active_burst(UINT64_MAX, UINT64_MAX - 10ull) == 1);
    CHECK(pong_wifi_effective_idle_ms(UINT32_MAX, 1, 0, 1) == PONG_WIFI_FALLBACK_IDLE_MS);
    CHECK(pong_wifi_effective_raise_ms(UINT32_MAX, 1, 0, 1) == PONG_WIFI_FALLBACK_RAISE_MS);
    CHECK(pong_wifi_effective_idle_ms_active(UINT32_MAX, 0, 0, 0, 0, 1) == PONG_WIFI_ACTIVE_IDLE_MS);
    CHECK(pong_wifi_effective_raise_ms_active(UINT32_MAX, 0, 0, 0, 1) == PONG_WIFI_ACTIVE_RAISE_MS);
    CHECK(pong_wifi_want_ps(UINT32_MAX, 1, 1, 0) == 0);
}

/* ------------------------------------------------------------------ ath11k/compat/PongWait.h */
static void test_wifi_wait(void)
{
    /* Zero timeout when condition is false returns 0 immediately without pumping. */
    g_wait_jiffies = 100ul;
    g_wait_busy = 0;
    g_wait_refill_at = -1;
    g_wait_pumps = 0;
    g_wait_idles = 0;
    g_wait_credit = 0;
    long r = wait_event_timeout_once(0, g_wait_credit != 0, 0ul);
    CHECK(r == 0L && g_wait_pumps == 0 && g_wait_idles == 0);

    /* Zero timeout when condition is already true returns 1 and evaluates condition exactly once. */
    int evals = 0;
    g_wait_credit = 1;
    r = wait_event_timeout_once(0, (++evals, g_wait_credit != 0), 0ul);
    CHECK(r == 1L && evals == 1 && g_wait_pumps == 0);

    /* Refill on 2nd pump completes with positive remaining jiffies. */
    g_wait_jiffies = 500ul;
    g_wait_busy = 1;
    g_wait_refill_at = 2;
    g_wait_pumps = 0;
    g_wait_idles = 0;
    g_wait_credit = 0;
    evals = 0;
    r = wait_event_timeout(0, (++evals, g_wait_credit != 0), 10ul);
    CHECK(r == 8L && evals == 3 && g_wait_pumps == 2 && g_wait_idles == 0);

    /* jiffies wraparound across ULONG_MAX under busy pump expires cleanly at exact deadline. */
    g_wait_jiffies = ULONG_MAX - 2ul;
    g_wait_busy = 1;
    g_wait_refill_at = -1;
    g_wait_pumps = 0;
    g_wait_credit = 0;
    r = wait_event_timeout(0, g_wait_credit != 0, 5ul);
    CHECK(r == 0L && g_wait_jiffies == 2ul && g_wait_pumps == 5);
}

int main(void)
{
    test_wifi_lease();
    test_wifi_notify();
    test_wifi_msi();
    test_wifi_wait();
    std::printf("pongwifi-headers-asan: PASS (%d checks)\n", g_checks);
    return 0;
}
