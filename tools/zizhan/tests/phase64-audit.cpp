/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 64 pure-host ASan/UBSan regression suite:
 *   1. ZizhanCamCc.h preemption-safe final poll reads (GDSC / RCG / branch).
 *   2. ZizhanCamIsp.h partial-failure rollback, 0x131f0 off-clear, IFE0 GDSC timeout rollback,
 *      CAMNOC/CSID final poll reads, and RAW10 downsample bounds checks.
 *   3. ZizhanCamSafety.h active multi-chunk RAW10_XL reader pin refresh vs stalled-reader reap.
 *   4. zizhan-outer-native18.h preferred_scale rank overflow protection.
 *   5. zizhan-stock-camera18.h per-request lens_gen photo gate & UTF-8 QR truncation.
 *   6. zizhan-ipa-install18.h nested symlink path normalization, EOCD underflow guard,
 *      Mach-O adhoc sign old_off/overflow guards, and atomic ZizhanInstallLock stress. */
#include <assert.h>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>
#include <vector>

#include "ZizhanCamCc.h"
#include "ZizhanCamIsp.h"
#include "ZizhanCamSafety.h"

#define ZIZHAN_OUTER_NATIVE18_HOST_TEST 1
#include "zizhan-outer-native18.h"

#define ZIZHAN_STOCK_CAMERA_HOST_TEST 1
#include "zizhan-stock-camera18.h"

#define ZIZHAN_IPA_INSTALL_HOST_TEST 1
#include "zizhan-ipa-install18.h"

namespace {

bool is_gdsc_reg(uint32_t off) {
    return off == ZizhanCamCcTitanGdscr || off == 0x11004u;
}

bool is_rcg_cmd_reg(uint32_t off) {
    switch (off) {
    case 0x10034u:
    case 0x10018u:
    case 0x13194u:
    case 0x1104cu:
    case 0x15104u:
    case 0x13000u:
    case 0x13024u:
    case 0x13174u:
    case 0x11018u:
    case 0x15054u:
        return true;
    default:
        return false;
    }
}

bool is_branch_cbcr_reg(uint32_t off) {
    switch (off) {
    case 0x13164u:
    case 0x1316cu:
    case 0x131acu:
    case 0x13048u:
    case 0x13018u:
    case 0x13020u:
    case 0x1303cu:
    case 0x13044u:
    case 0x15100u:
    case 0x1511cu:
    case 0x15120u:
    case 0x1506cu:
    case 0x131b4u:
    case 0x1318cu:
    case 0x11048u:
    case 0x11038u:
    case 0x11030u:
        return true;
    default:
        return false;
    }
}

struct MockCamCc {
    uint32_t regs[0x20000u / 4u];
    uint32_t fail_offset = 0xffffffffu;
    uint32_t ready_after_delays = 0u;
    uint32_t delay_count = 0u;
    uint32_t armed_offset = 0xffffffffu;

    void reset() {
        std::memset(regs, 0, sizeof(regs));
        fail_offset = 0xffffffffu;
        ready_after_delays = 0u;
        delay_count = 0u;
        armed_offset = 0xffffffffu;
    }

    uint32_t rd(uint32_t off) {
        if (off >= sizeof(regs)) {
            return 0u;
        }
        if (off == fail_offset) {
            if (off == 0x00u || is_gdsc_reg(off)) {
                return regs[off / 4u] & ~0x80000000u;
            }
            if (is_rcg_cmd_reg(off)) {
                return regs[off / 4u] | 1u;
            }
            if (is_branch_cbcr_reg(off)) {
                return regs[off / 4u] | 0x80000000u;
            }
        }
        return regs[off / 4u];
    }

    void wr(uint32_t off, uint32_t val) {
        if (off >= sizeof(regs)) {
            return;
        }
        regs[off / 4u] = val;
        if (off == fail_offset) {
            return;
        }
        if (ready_after_delays > 0u) {
            armed_offset = off;
            if (is_gdsc_reg(off)) {
                /* Hold opposite PWR_ON state until delay_count reaches ready_after_delays. */
                if ((val & 1u) == 0u) {
                    regs[off / 4u] &= ~0x80000000u;
                } else {
                    regs[off / 4u] |= 0x80000000u;
                }
            } else if (is_rcg_cmd_reg(off)) {
                regs[off / 4u] = val | 1u;
            } else if (is_branch_cbcr_reg(off)) {
                regs[off / 4u] = (val & 1u) ? (val | 0x80000000u) : (val & ~0x80000000u);
            } else if (off == 0x04u) {
                regs[0x00u / 4u] &= ~0x80000000u;
            }
            return;
        }
        if (is_gdsc_reg(off)) {
            regs[off / 4u] = ((val & 1u) == 0u) ? (val | 0x80000000u) : (val & ~0x80000000u);
        } else if (is_rcg_cmd_reg(off)) {
            regs[off / 4u] = val & ~1u;
        } else if (off == 0x04u) {
            if (val == 1u) {
                regs[0x00u / 4u] |= 0x80000000u;
            } else {
                regs[0x00u / 4u] &= ~0x80000000u;
            }
        } else if (is_branch_cbcr_reg(off)) {
            regs[off / 4u] = (val & 1u) ? (val & ~0x80000000u) : (val | 0x80000000u);
        }
    }

    void tick_delay() {
        delay_count++;
        if (ready_after_delays > 0u && delay_count >= ready_after_delays && armed_offset < sizeof(regs)) {
            const uint32_t off = armed_offset;
            if (is_gdsc_reg(off)) {
                if ((regs[off / 4u] & 1u) == 0u) {
                    regs[off / 4u] |= 0x80000000u;
                } else {
                    regs[off / 4u] &= ~0x80000000u;
                }
            } else if (is_rcg_cmd_reg(off)) {
                regs[off / 4u] &= ~1u;
            } else if (is_branch_cbcr_reg(off)) {
                if (regs[off / 4u] & 1u) {
                    regs[off / 4u] &= ~0x80000000u;
                } else {
                    regs[off / 4u] |= 0x80000000u;
                }
            } else if (off == 0x04u) {
                regs[0x00u / 4u] |= 0x80000000u;
            }
        }
    }
};

uint32_t mock_cc_rd(void *ctx, uint32_t off) { return static_cast<MockCamCc *>(ctx)->rd(off); }
void mock_cc_wr(void *ctx, uint32_t off, uint32_t val) { static_cast<MockCamCc *>(ctx)->wr(off, val); }
void mock_cc_pause(void *ctx, unsigned us) {
    (void)us;
    static_cast<MockCamCc *>(ctx)->tick_delay();
}

void test_camcc_preemption_final_read() {
    MockCamCc cc;
    ZizhanCamCcOps ops = {&cc, mock_cc_rd, mock_cc_wr, mock_cc_pause, 10u};

    /* GDSC on transitions ready strictly after the 10th pause_us call. */
    cc.reset();
    cc.ready_after_delays = 10u;
    assert(zizhan_camcc_gdsc(&ops, ZizhanCamCcTitanGdscr, 1) == ZizhanCamCcOk);

    /* GDSC off transitions ready strictly after the 10th pause_us call. */
    cc.reset();
    cc.regs[ZizhanCamCcTitanGdscr / 4u] = 0x80000000u;
    cc.ready_after_delays = 10u;
    assert(zizhan_camcc_gdsc(&ops, ZizhanCamCcTitanGdscr, 0) == ZizhanCamCcOk);

    /* RCG XO transitions ready strictly after the 10th pause_us call. */
    cc.reset();
    cc.ready_after_delays = 10u;
    assert(zizhan_camcc_rcg_xo(&ops, ZizhanCamCcMclk3Rcg) == ZizhanCamCcOk);

    /* Branch enable transitions ready strictly after the 10th pause_us call. */
    cc.reset();
    cc.ready_after_delays = 10u;
    assert(zizhan_camcc_branch(&ops, ZizhanCamCcMclk3Cbcr, 1) == ZizhanCamCcOk);

    /* PLL0 lock transitions ready strictly after the 10th pause_us call. */
    cc.reset();
    cc.ready_after_delays = 10u;
    assert(zizhan_camcc_pll0_enable(&ops) == ZizhanCamCcOk);
}

void test_cam_isp_rollback_and_bounds() {
    MockCamCc cc;
    ZizhanCamCcOps ops = {&cc, mock_cc_rd, mock_cc_wr, mock_cc_pause, 10u};
    unsigned stage = 0u;

    /* Happy path on -> off clears 0x131f0 bit 0 and disables PLL0 (titan_top_gdsc owned by caller). */
    cc.reset();
    assert(zizhan_camcc_isp_clocks_on(&ops, &stage) == ZizhanCamCcOk);
    assert(stage == 4u);
    assert((cc.regs[0x131f0u / 4u] & 1u) == 1u);
    zizhan_camcc_isp_clocks_off(&ops);
    assert((cc.regs[0x131f0u / 4u] & 1u) == 0u);
    assert((cc.regs[0x00u / 4u] & 1u) == 0u);
    assert(cc.regs[0x04u / 4u] == 0u);

    /* Partial failure at PLL0 must power down PLL0 and collapse titan_top_gdsc. */
    cc.reset();
    cc.fail_offset = 0x00u;
    assert(zizhan_camcc_isp_clocks_on(&ops, &stage) == ZizhanCamCcTimeout);
    assert(stage == 1u);
    assert((cc.regs[0x00u / 4u] & 1u) == 0u);
    assert(cc.regs[0x04u / 4u] == 0u);
    assert((cc.regs[ZizhanCamCcTitanGdscr / 4u] & 1u) == 1u);

    /* Partial failure at RCG 0x13194 must unwind PLL0 and collapse titan_top_gdsc. */
    cc.reset();
    cc.fail_offset = 0x13194u;
    assert(zizhan_camcc_isp_clocks_on(&ops, &stage) == ZizhanCamCcTimeout);
    assert(stage == 2u);
    assert((cc.regs[0x00u / 4u] & 1u) == 0u);
    assert(cc.regs[0x04u / 4u] == 0u);
    assert((cc.regs[ZizhanCamCcTitanGdscr / 4u] & 1u) == 1u);

    /* Partial failure at 4th branch (0x13048) must disable earlier branches, clear 0x131f0,
     * power down PLL0, and collapse titan_top_gdsc. */
    cc.reset();
    cc.fail_offset = 0x13048u;
    assert(zizhan_camcc_isp_clocks_on(&ops, &stage) == ZizhanCamCcTimeout);
    assert(stage == 3u);
    assert((cc.regs[0x13164u / 4u] & 1u) == 0u);
    assert((cc.regs[0x1316cu / 4u] & 1u) == 0u);
    assert((cc.regs[0x131acu / 4u] & 1u) == 0u);
    assert((cc.regs[0x131f0u / 4u] & 1u) == 0u);
    assert((cc.regs[0x00u / 4u] & 1u) == 0u);
    assert((cc.regs[ZizhanCamCcTitanGdscr / 4u] & 1u) == 1u);

    /* IFE0 clocks_on GDSC timeout must collapse 0x11004 bit 0. */
    cc.reset();
    cc.fail_offset = 0x11004u;
    assert(zizhan_camcc_ife0_clocks_on(&ops, &stage) == ZizhanCamCcTimeout);
    assert(stage == 0u);
    assert((cc.regs[0x11004u / 4u] & 1u) == 1u);

    /* zizhan_raw10_downsample_rgb bounds checks under ASan (exact-sized heap buffer). */
    auto *raw_exact = static_cast<uint8_t *>(std::malloc(10u));
    assert(raw_exact != nullptr);
    std::memset(raw_exact, 0x80, 10u);
    uint8_t rgb_out[12];
    std::memset(rgb_out, 0xCC, sizeof(rgb_out));
    zizhan_raw10_downsample_rgb(raw_exact, 2u, 2u, 5u, rgb_out, 1u, 1u, 0u);
    assert(rgb_out[0] == 0xCC);
    zizhan_raw10_downsample_rgb(raw_exact, 4u, 1u, 5u, rgb_out, 1u, 1u, 0u);
    assert(rgb_out[0] == 0xCC);
    zizhan_raw10_downsample_rgb(raw_exact, 4u, 2u, 4u, rgb_out, 1u, 1u, 0u);
    assert(rgb_out[0] == 0xCC);
    zizhan_raw10_downsample_rgb(raw_exact, 4u, 2u, 5u, rgb_out, 0u, 1u, 0u);
    assert(rgb_out[0] == 0xCC);
    zizhan_raw10_downsample_rgb(raw_exact, 4u, 2u, 5u, rgb_out, 1u, 1u, 0u);
    assert(rgb_out[0] != 0xCC);
    std::free(raw_exact);
}

void test_camnoc_and_csid_final_read() {
    struct MockCamnoc {
        unsigned delays = 0u;
        unsigned ready_after = 12u;
    } camnoc;
    ZizhanCamCcOps cn_ops = {
        &camnoc,
        [](void *c, uint32_t off) -> uint32_t {
            auto *m = static_cast<MockCamnoc *>(c);
            if (off == 0x2300u) {
                return (m->delays >= m->ready_after) ? 0u : 0x00020000u;
            }
            return 0u;
        },
        [](void *, uint32_t, uint32_t) {},
        [](void *c, unsigned) { static_cast<MockCamnoc *>(c)->delays++; },
        12u,
    };
    assert(zizhan_camnoc_wait_ife_rdi_idle(&cn_ops) == 0);

    struct MockCsid {
        unsigned delays = 0u;
        unsigned ready_after = 12u;
    } csid;
    ZizhanCamCcOps cs_ops = {
        &csid,
        [](void *c, uint32_t off) -> uint32_t {
            auto *s = static_cast<MockCsid *>(c);
            if (off == 0x7cu) {
                return (s->delays >= s->ready_after) ? 1u : 0u;
            }
            return 0u;
        },
        [](void *, uint32_t, uint32_t) {},
        [](void *c, unsigned) { static_cast<MockCsid *>(c)->delays++; },
        12u,
    };
    assert(zizhan_csid_lite_reset(&cs_ops) == 0);
}

void test_cam_safety_raw10xl_pin_refresh() {
    ZizhanCamFramePool pool;
    zizhan_cam_pool_init(&pool);

    uint32_t epoch = 0u;
    const int slot = zizhan_cam_pool_acquire_write(&pool, 100u, 500u, &epoch);
    assert(slot >= 0);
    uint32_t seq = 0u;
    assert(zizhan_cam_pool_publish_write(&pool, slot, epoch, &seq) == 1);
    assert(seq == 1u);

    /* Simulate 240 active 16 KiB chunk reads advancing 5 ticks each (total 1200 > max_pin_ticks=500). */
    constexpr size_t kChunk = 16384u;
    constexpr size_t kTotalLen = 240u * kChunk;
    uint64_t now = 100u;
    for (size_t chunk = 0u; chunk < 240u; ++chunk) {
        const size_t off = chunk * kChunk;
        int out_slot = -1;
        const size_t n = zizhan_cam_pool_begin_read(
            &pool, 42u, off, kChunk, kTotalLen, kChunk, now, 500u, &out_slot);
        assert(n == kChunk);
        assert(out_slot == slot);
        zizhan_cam_pool_end_read(&pool, out_slot);
        if (chunk == 120u) {
            /* 600 ticks past initial pin, but active progress must NOT be reaped! */
            zizhan_cam_pool_reap_expired(&pool, now, 500u);
            assert(pool.pin_count[slot] == 1u);
        }
        now += 5u;
    }
    assert(pool.pin_count[slot] == 0u);

    /* Meanwhile, a genuinely stalled reader IS still reaped after max_pin_ticks. */
    int out_slot = -1;
    assert(zizhan_cam_pool_begin_read(&pool, 99u, 0u, kChunk, kTotalLen, kChunk, 2000u, 500u, &out_slot) == kChunk);
    assert(out_slot == slot);
    zizhan_cam_pool_end_read(&pool, out_slot);
    assert(pool.pin_count[slot] == 1u);
    zizhan_cam_pool_reap_expired(&pool, 2499u, 500u);
    assert(pool.pin_count[slot] == 1u);
    zizhan_cam_pool_reap_expired(&pool, 2500u, 500u);
    assert(pool.pin_count[slot] == 0u);
}

void test_outer_native_rank_overflow() {
    const ZizhanCaModeDesc modes[2] = {
        {1080u, 2520u, 2u},
        {1080u, 2520u, 0xffffffa0u}, /* 100 + 0xffffffa0 would wrap uint32_t to 4! */
    };
    const int idx = zizhan_outer_native18_pick_mode_index(modes, 2u, 2, 2160u, 1916u);
    assert(idx == 1);
}

void test_stock_camera_photo_gate_and_utf8() {
    ZscamPhotoGate g;
    zscam_photo_gate_init(&g);

    uint32_t gen1 = 0u;
    assert(zscam_photo_gate_try_begin_gen(&g, 1000000ull, &gen1) == 1);
    assert(gen1 == 1u);

    /* User switches lens while shot 1 is still in flight, then immediately shoots on lens 2. */
    zscam_photo_gate_on_lens_switch(&g);
    uint32_t gen2 = 0u;
    assert(zscam_photo_gate_try_begin_gen(&g, 1100000ull, &gen2) == 1);
    assert(gen2 == 2u);
    assert(g.capture_in_flight == 1u);

    /* Delayed 450 ms retry from lens 1 arrives: MUST be dropped AND MUST NOT clear lens 2's flight flag. */
    assert(zscam_photo_gate_finish_capture_gen(&g, gen1, 1) == 0);
    assert(g.dropped_stale_lens == 1u);
    assert(g.capture_in_flight == 1u);

    /* Lens 2 photo arrives: MUST succeed and clear flight flag. */
    assert(zscam_photo_gate_finish_capture_gen(&g, gen2, 1) == 1);
    assert(g.capture_in_flight == 0u);

    /* UTF-8 QR truncation must never split multi-byte characters. */
    const char *cn = "\xE4\xBD\xA0\xE5\xA5\xBD\xE4\xB8\x96\xE7\x95\x8C"; /* 你好世界 (12 bytes) */
    assert(zscam_utf8_truncate_len(cn, 0u) == 0u);
    assert(zscam_utf8_truncate_len(cn, 1u) == 0u);
    assert(zscam_utf8_truncate_len(cn, 2u) == 0u);
    assert(zscam_utf8_truncate_len(cn, 3u) == 3u);
    assert(zscam_utf8_truncate_len(cn, 4u) == 3u);
    assert(zscam_utf8_truncate_len(cn, 5u) == 3u);
    assert(zscam_utf8_truncate_len(cn, 6u) == 6u);
    assert(zscam_utf8_truncate_len(cn, 12u) == 12u);
    assert(zscam_utf8_truncate_len(cn, 120u) == 12u);

    const char *emoji = "A\xF0\x9F\x98\x80Z"; /* A😀Z (6 bytes) */
    assert(zscam_utf8_truncate_len(emoji, 1u) == 1u);
    assert(zscam_utf8_truncate_len(emoji, 2u) == 1u);
    assert(zscam_utf8_truncate_len(emoji, 3u) == 1u);
    assert(zscam_utf8_truncate_len(emoji, 4u) == 1u);
    assert(zscam_utf8_truncate_len(emoji, 5u) == 5u);
    assert(zscam_utf8_truncate_len(emoji, 6u) == 6u);
}

void test_ipa_install_security_and_lock() {
    /* Nested symlink path normalization prevents // and ./ depth inflation bypasses. */
    assert(zizhan_ipa_nested_symlink_safe("a//b", "../../etc/passwd") == 0);
    assert(zizhan_ipa_nested_symlink_safe("./Foo", "../outside") == 0);
    assert(zizhan_ipa_nested_symlink_safe("Frameworks/a/./b", "../../../outside") == 0);
    assert(zizhan_ipa_nested_symlink_safe("dir/", "../outside") == 0);
    assert(zizhan_ipa_nested_symlink_safe("Frameworks/Foo.framework/Foo", "Versions/A/Foo") == 1);
    assert(zizhan_ipa_nested_symlink_safe("Frameworks/Foo.framework/Versions/Current", "A") == 1);

    /* EOCD tail_len > file_size must fail cleanly without uint64 underflow. */
    uint8_t tiny[32] = {0};
    assert(zizhan_ipa_validate_zip_eocd(tiny, sizeof(tiny), 16u) == 0);

    /* Mach-O inspect rejects uint32 fileoff+filesize wrap. */
    std::vector<uint8_t> bad_macho(4096u, 0u);
    zizhan_ipa_put_le32(bad_macho.data() + 0u, 0xfeedfacfu);  /* MH_MAGIC_64 */
    zizhan_ipa_put_le32(bad_macho.data() + 4u, 0x0100000cu);  /* CPU_TYPE_ARM64 */
    zizhan_ipa_put_le32(bad_macho.data() + 16u, 1u);          /* ncmds */
    zizhan_ipa_put_le32(bad_macho.data() + 20u, 72u);         /* sizeofcmds */
    uint8_t *seg = bad_macho.data() + 32u;
    zizhan_ipa_put_le32(seg + 0u, 0x19u);                     /* LC_SEGMENT_64 */
    zizhan_ipa_put_le32(seg + 4u, 72u);
    std::memcpy(seg + 8u, "__LINKEDIT", 10u);
    zizhan_ipa_put_le64(seg + 40u, 0xfffff000ull);            /* fileoff */
    zizhan_ipa_put_le64(seg + 48u, 0x2000ull);                /* filesize (wraps uint32) */
    ZizhanMachoReport minfo{};
    assert(zizhan_macho_inspect(bad_macho.data(), bad_macho.size(), &minfo) == 0);

    /* Forged LC_CODE_SIGNATURE with dataoff pointing inside header must be rejected
     * WITHOUT mutating input buffer. */
    std::vector<uint8_t> forged(8192u, 0u);
    zizhan_ipa_put_le32(forged.data() + 0u, 0xfeedfacfu);     /* MH_MAGIC_64 */
    zizhan_ipa_put_le32(forged.data() + 4u, 0x0100000cu);     /* CPU_TYPE_ARM64 */
    zizhan_ipa_put_le32(forged.data() + 16u, 3u);             /* ncmds */
    zizhan_ipa_put_le32(forged.data() + 20u, 72u * 2u + 16u); /* sizeofcmds */
    uint8_t *ftext = forged.data() + 32u;
    zizhan_ipa_put_le32(ftext + 0u, 0x19u);
    zizhan_ipa_put_le32(ftext + 4u, 72u);
    std::memcpy(ftext + 8u, "__TEXT", 6u);
    zizhan_ipa_put_le64(ftext + 24u, 0x100000000ull);
    zizhan_ipa_put_le64(ftext + 32u, 4096u);
    zizhan_ipa_put_le64(ftext + 40u, 0u);
    zizhan_ipa_put_le64(ftext + 48u, 4096u);
    uint8_t *fle = ftext + 72u;
    zizhan_ipa_put_le32(fle + 0u, 0x19u);
    zizhan_ipa_put_le32(fle + 4u, 72u);
    std::memcpy(fle + 8u, "__LINKEDIT", 10u);
    zizhan_ipa_put_le64(fle + 24u, 0x100001000ull);
    zizhan_ipa_put_le64(fle + 32u, 4096u);
    zizhan_ipa_put_le64(fle + 40u, 4096u);
    zizhan_ipa_put_le64(fle + 48u, 4096u);
    uint8_t *fcs = fle + 72u;
    zizhan_ipa_put_le32(fcs + 0u, 0x1du);                     /* LC_CODE_SIGNATURE */
    zizhan_ipa_put_le32(fcs + 4u, 16u);
    zizhan_ipa_put_le32(fcs + 8u, 64u);                       /* forged: overlaps header/__TEXT */
    zizhan_ipa_put_le32(fcs + 12u, 256u);

    const std::vector<uint8_t> snapshot = forged;
    size_t out_len = 0u;
    assert(zizhan_macho_sign_adhoc_4k_with_entitlements_der(
               forged.data(), forged.size(), forged.size(), "com.test.forged",
               nullptr, 0u, nullptr, 0u, &out_len) != 0);
    assert(forged == snapshot);

    /* ZizhanInstallLock multi-threaded mutual exclusion & concurrent double-release safety. */
    ZizhanInstallLock lock{};
    std::atomic<int> inside{0};
    std::atomic<int> max_inside{0};
    std::atomic<int> acquired_total{0};
    std::vector<std::thread> threads;
    for (uint32_t tid = 1u; tid <= 4u; ++tid) {
        threads.emplace_back([&, tid]() {
            for (int iter = 0; iter < 500; ++iter) {
                const uint32_t job = tid * 1000u + static_cast<uint32_t>(iter);
                while (!zizhan_ipa_install_lock_try_acquire(&lock, job)) {
                    std::this_thread::yield();
                }
                const int cur = inside.fetch_add(1, std::memory_order_acq_rel) + 1;
                int prev_max = max_inside.load(std::memory_order_relaxed);
                while (cur > prev_max && !max_inside.compare_exchange_weak(prev_max, cur)) {
                }
                acquired_total.fetch_add(1, std::memory_order_relaxed);
                inside.fetch_sub(1, std::memory_order_acq_rel);
                assert(zizhan_ipa_install_lock_release(&lock, job) == 1);
                /* Second release of same job must fail cleanly without clearing another owner's lock. */
                assert(zizhan_ipa_install_lock_release(&lock, job) == 0);
            }
        });
    }
    for (auto &t : threads) {
        t.join();
    }
    assert(max_inside.load() == 1);
    assert(acquired_total.load() == 2000);
    assert(zizhan_ipa_install_lock_try_acquire(&lock, 99999u) == 1);
    assert(zizhan_ipa_install_lock_release(&lock, 99999u) == 1);
}

}  // namespace

int main() {
    test_camcc_preemption_final_read();
    test_cam_isp_rollback_and_bounds();
    test_camnoc_and_csid_final_read();
    test_cam_safety_raw10xl_pin_refresh();
    test_outer_native_rank_overflow();
    test_stock_camera_photo_gate_and_utf8();
    test_ipa_install_security_and_lock();
    std::printf("PASS phase64-audit C++17 ASan/UBSan (7 suites)\n");
    return 0;
}
