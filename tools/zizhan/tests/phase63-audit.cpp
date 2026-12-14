// SPDX-License-Identifier: BSD-2-Clause-Patent
// Phase 63 host ASan/UBSan tests for Wi-Fi lease, boot reclaim hazard overflow,
// and BootShim SDAM clear-status accounting.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>

#include "PongWifiLease.h"
#include "ZizhanMemoryReclaim.h"
#include "zizhan-bootshim-policy.h"

static void test_pong_wifi_lease_nak_and_null() {
    struct pong_wifi_lease_tracker track;
    std::memset(&track, 0, sizeof(track));
    pong_wifi_lease_link(&track, true);

    uint8_t req[240];
    std::memset(req, 0, sizeof(req));
    req[0] = 1; // BOOTREQUEST
    req[4] = 0x12; req[5] = 0x34; req[6] = 0x56; req[7] = 0x78;

    uint8_t rep[240];
    std::memset(rep, 0, sizeof(rep));
    rep[0] = 2; // BOOTREPLY
    rep[4] = 0x12; rep[5] = 0x34; rep[6] = 0x56; rep[7] = 0x78;

    struct pong_wifi_lease ack;
    std::memset(&ack, 0, sizeof(ack));
    ack.version = PONG_WIFI_LEASE_VERSION;
    ack.lease_seconds = 3600u;
    ack.address[0] = 10; ack.address[1] = 0; ack.address[2] = 0; ack.address[3] = 42;
    ack.mask[0] = 255; ack.mask[1] = 255; ack.mask[2] = 255; ack.mask[3] = 0;
    ack.router[0] = 10; ack.router[1] = 0; ack.router[2] = 0; ack.router[3] = 1;
    ack.dns_count = 1;
    ack.dns[0][0] = 1; ack.dns[0][1] = 1; ack.dns[0][2] = 1; ack.dns[0][3] = 1;

    // NULL safety
    pong_wifi_lease_packet(nullptr, true, 3u, req, nullptr, 100u);
    pong_wifi_lease_packet(&track, true, 3u, nullptr, nullptr, 100u);

    // Request -> ACK installs active lease
    pong_wifi_lease_packet(&track, true, 3u, req, nullptr, 1000u);
    pong_wifi_lease_packet(&track, false, 5u, rep, &ack, 1005u);
    assert(track.current.version == PONG_WIFI_LEASE_VERSION);
    assert(track.current.address[3] == 42u);
    assert(track.expires == 4605u);

    // Renewal request -> DHCP NAK must clear track.current and track.expires even when
    // caller passes a non-zero stale `ack` struct (or NULL).
    pong_wifi_lease_packet(&track, true, 3u, req, nullptr, 1200u);
    struct pong_wifi_lease stale_ack = ack;
    pong_wifi_lease_packet(&track, false, 6u, rep, &stale_ack, 1205u);
    assert(track.current.version == 0u);
    assert(track.current.address[3] == 0u);
    assert(track.expires == 0u);

    // Re-acquire then test NAK with ack == nullptr as well
    pong_wifi_lease_packet(&track, true, 3u, req, nullptr, 1300u);
    pong_wifi_lease_packet(&track, false, 5u, rep, &ack, 1302u);
    assert(track.current.version == PONG_WIFI_LEASE_VERSION);
    pong_wifi_lease_packet(&track, true, 3u, req, nullptr, 1400u);
    pong_wifi_lease_packet(&track, false, 6u, rep, nullptr, 1401u);
    assert(track.current.version == 0u);
    assert(track.expires == 0u);
}

static void test_memory_reclaim_guard_overflow() {
    // Overflowing guard_base + guard_bytes must fail closed by saturating guard_end to UINT64_MAX.
    const uint64_t gbase = 0xFFFFFFFFFFFF0000ULL;
    const uint64_t gbytes = 0x40000ULL; // wraps past UINT64_MAX
    assert(zizhan_overlaps_any_hazard(
        0xFFFFFFFFFFFF4000ULL, 0xFFFFFFFFFFFF8000ULL,
        gbase, gbytes, 0, 0, 0, 0, 0, 0) == 1);

    uint64_t cur = 0xFFFFFFFFFFFF4000ULL;
    uint64_t next_cut = 0xFFFFFFFFFFFFC000ULL;
    int stepped = zizhan_step_static_hazards(
        gbase, gbytes, 0, 0, 0, 0, 0, 0, &cur, &next_cut);
    assert(stepped == 1);
    assert(cur == ZIZHAN_MAX_U64);

    // Zero guard_bytes remains empty and does not cause false overlap on high clean span.
    assert(zizhan_overlaps_any_hazard(
        0x900000000ULL, 0x900100000ULL,
        gbase, 0ULL, 0, 0, 0, 0, 0, 0) == 0);
}

struct MockSdam {
    uint8_t val;
    int write_fail;
};

static int mock_sdam_read(void *ctx, uint8_t cell, uint8_t *out) {
    (void)cell;
    auto *m = static_cast<MockSdam *>(ctx);
    *out = m->val;
    return 0;
}

static int mock_sdam_write(void *ctx, uint8_t cell, uint8_t v) {
    (void)cell;
    auto *m = static_cast<MockSdam *>(ctx);
    if (m->write_fail) {
        return -1;
    }
    m->val = v;
    return 0;
}

static int mock_vol_idle(void *ctx, uint32_t idx) {
    (void)ctx;
    (void)idx;
    return 0;
}

static void test_bootshim_invalid_uefi_sets_sdam_cleared() {
    zbs_image_layout_t lay{};
    lay.total_kernel_field_bytes = 64ULL * 1024ULL * 1024ULL;
    lay.android_offset = 0x100000ULL;
    lay.android_size = 32ULL * 1024ULL * 1024ULL;
    lay.uefi_fd_offset = 0ULL;
    lay.uefi_fd_size = 0ULL; // Invalid UEFI FD layout

    zbs_io_ops_t ops{};
    ops.sdam_read8 = mock_sdam_read;
    ops.sdam_write8 = mock_sdam_write;
    ops.sample_vol_up = mock_vol_idle;
    ops.sample_vol_down = mock_vol_idle;

    // Clear succeeds: sdam_cleared MUST be reported as 1
    MockSdam m{ZBS_SDAM_MAGIC_UNIXNU, 0};
    zbs_decision_t d{};
    zbs_evaluate(&lay, &ops, &m, 3u, 120000u, &d);
    assert(d.action == ZBS_ACT_BOOT_ANDROID);
    assert(d.reason == ZBS_REASON_DEFAULT_ANDROID);
    assert(d.sdam_before == ZBS_SDAM_MAGIC_UNIXNU);
    assert(d.sdam_after == ZBS_SDAM_MAGIC_NONE);
    assert(d.sdam_cleared == 1u);

    // Clear fails: sdam_cleared MUST remain 0
    MockSdam m_fail{ZBS_SDAM_MAGIC_MENU, 1};
    zbs_decision_t d_fail{};
    zbs_evaluate(&lay, &ops, &m_fail, 3u, 120000u, &d_fail);
    assert(d_fail.action == ZBS_ACT_BOOT_ANDROID);
    assert(d_fail.sdam_cleared == 0u);
}

int main() {
    test_pong_wifi_lease_nak_and_null();
    test_memory_reclaim_guard_overflow();
    test_bootshim_invalid_uefi_sets_sdam_cleared();
    std::printf("phase63-audit C++ ASan/UBSan: PASS (lease+reclaim+bootshim)\n");
    return 0;
}
