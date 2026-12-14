/* SPDX-License-Identifier: MIT
 * DU-775 & DU-776: Host ASan/UBSan unit tests for zizhan-bootshim-policy.h and zizhan-gop-menu-layout.h.
 */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "zizhan-bootshim-policy.h"
#include "zizhan-gop-menu-layout.h"

typedef struct mock_hw {
    uint8_t sdam_byte;
    int     sdam_read_rc;
    int     sdam_write_rc;
    int     sdam_stuck_nonzero;
    uint32_t sdam_writes;
    uint8_t vol_up_seq[ZBS_MAX_VOL_SAMPLES];
    uint8_t vol_down_seq[ZBS_MAX_VOL_SAMPLES];
} mock_hw_t;

static int mock_sdam_read8(void *ctx, uint8_t cell, uint8_t *out_val) {
    mock_hw_t *hw = (mock_hw_t *)ctx;
    assert(cell == ZBS_SDAM_TRIGGER_CELL);
    if (hw->sdam_read_rc != 0) {
        return hw->sdam_read_rc;
    }
    *out_val = hw->sdam_byte;
    return 0;
}

static int mock_sdam_write8(void *ctx, uint8_t cell, uint8_t val) {
    mock_hw_t *hw = (mock_hw_t *)ctx;
    assert(cell == ZBS_SDAM_TRIGGER_CELL);
    hw->sdam_writes++;
    if (hw->sdam_write_rc != 0) {
        return hw->sdam_write_rc;
    }
    if (!hw->sdam_stuck_nonzero) {
        hw->sdam_byte = val;
    }
    return 0;
}

static int mock_vol_up(void *ctx, uint32_t idx) {
    mock_hw_t *hw = (mock_hw_t *)ctx;
    return (idx < ZBS_MAX_VOL_SAMPLES) ? (int)hw->vol_up_seq[idx] : 0;
}

static int mock_vol_down(void *ctx, uint32_t idx) {
    mock_hw_t *hw = (mock_hw_t *)ctx;
    return (idx < ZBS_MAX_VOL_SAMPLES) ? (int)hw->vol_down_seq[idx] : 0;
}

static const zbs_io_ops_t k_ops = {
    mock_sdam_read8,
    mock_sdam_write8,
    mock_vol_up,
    mock_vol_down,
};

static zbs_image_layout_t make_good_layout(void) {
    zbs_image_layout_t lay;
    lay.total_kernel_field_bytes = 64u * 1024u * 1024u;
    lay.uefi_fd_offset           = 0x2000u;
    lay.uefi_fd_size             = 2u * 1024u * 1024u;
    lay.android_offset           = 4u * 1024u * 1024u;
    lay.android_size             = 45u * 1024u * 1024u;
    return lay;
}

static void test_bootshim_policy(void) {
    zbs_image_layout_t lay = make_good_layout();
    mock_hw_t hw;
    zbs_decision_t dec;

    /* 1. Normal cold boot: 0 ms straight to Android, zero SDAM writes, no WDT, FDT untouched. */
    memset(&hw, 0, sizeof(hw));
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_ANDROID);
    assert(dec.reason == ZBS_REASON_DEFAULT_ANDROID);
    assert(dec.arm_gunyah_wdt == 0u);
    assert(dec.patch_fdt_initrd == 0u);
    assert(dec.preserve_abl_fdt == 1u);
    assert(dec.zero_x1_x3 == 1u);
    assert(hw.sdam_writes == 0u);

    /* 2. One-shot SDAM UniXNU trigger: atomically cleared BEFORE UEFI jump; next boot returns Android! */
    memset(&hw, 0, sizeof(hw));
    hw.sdam_byte = ZBS_SDAM_MAGIC_UNIXNU;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_UEFI_UNIXNU);
    assert(dec.reason == ZBS_REASON_SDAM_UNIXNU);
    assert(dec.sdam_before == ZBS_SDAM_MAGIC_UNIXNU);
    assert(dec.sdam_after == ZBS_SDAM_MAGIC_NONE);
    assert(dec.sdam_cleared == 1u);
    assert(dec.arm_gunyah_wdt == 1u);
    assert(dec.wdt_timeout_ms == 120000u);
    assert(dec.patch_fdt_initrd == 1u);
    assert(hw.sdam_byte == ZBS_SDAM_MAGIC_NONE);
    assert(hw.sdam_writes == 1u);

    /* Simulated reset after UEFI crash -> second boot MUST automatically boot Android 0 ms! */
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_ANDROID);
    assert(dec.reason == ZBS_REASON_DEFAULT_ANDROID);

    /* 3. One-shot SDAM Menu trigger. */
    memset(&hw, 0, sizeof(hw));
    hw.sdam_byte = ZBS_SDAM_MAGIC_MENU;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 0u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_UEFI_MENU);
    assert(dec.reason == ZBS_REASON_SDAM_MENU);
    assert(dec.sdam_cleared == 1u);
    assert(dec.wdt_timeout_ms == ZBS_DEFAULT_UEFI_WDT_MS);

    /* 4. SDAM clear failure (stuck bit / SPMI write error) MUST refuse UEFI and boot Android safely. */
    memset(&hw, 0, sizeof(hw));
    hw.sdam_byte = ZBS_SDAM_MAGIC_UNIXNU;
    hw.sdam_stuck_nonzero = 1;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_ANDROID);
    assert(dec.reason == ZBS_REASON_SDAM_CLEAR_FAILED);
    assert(dec.sdam_cleared == 0u);
    assert(dec.arm_gunyah_wdt == 0u);

    memset(&hw, 0, sizeof(hw));
    hw.sdam_byte = ZBS_SDAM_MAGIC_MENU;
    hw.sdam_write_rc = -5;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_ANDROID);
    assert(dec.reason == ZBS_REASON_SDAM_CLEAR_FAILED);

    /* 5. Pure hardware Vol+ held across all 3 debounce samples enters GOP menu. */
    memset(&hw, 0, sizeof(hw));
    hw.vol_up_seq[0] = 1u;
    hw.vol_up_seq[1] = 1u;
    hw.vol_up_seq[2] = 1u;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 90000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_UEFI_MENU);
    assert(dec.reason == ZBS_REASON_VOL_UP_HELD);
    assert(dec.vol_up_hits == 3u);
    assert(dec.arm_gunyah_wdt == 1u);
    assert(dec.wdt_timeout_ms == 90000u);

    /* 6. Vol+ single-sample glitch MUST NOT enter UEFI. */
    memset(&hw, 0, sizeof(hw));
    hw.vol_up_seq[0] = 1u;
    hw.vol_up_seq[1] = 0u;
    hw.vol_up_seq[2] = 1u;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_ANDROID);
    assert(dec.reason == ZBS_REASON_DEFAULT_ANDROID);

    /* 7. Vol+ + Vol- Fastboot chord MUST yield and clear any pending SDAM trigger. */
    memset(&hw, 0, sizeof(hw));
    hw.sdam_byte = ZBS_SDAM_MAGIC_UNIXNU;
    hw.vol_up_seq[0] = 1u;
    hw.vol_up_seq[1] = 1u;
    hw.vol_up_seq[2] = 1u;
    hw.vol_down_seq[1] = 1u;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_ANDROID);
    assert(dec.reason == ZBS_REASON_FASTBOOT_CHORD_YIELD);
    assert(dec.sdam_cleared == 1u);
    assert(hw.sdam_byte == ZBS_SDAM_MAGIC_NONE);

    /* 8. SPMI unavailable or corrupt unknown SDAM byte -> safe default Android. */
    memset(&hw, 0, sizeof(hw));
    hw.sdam_read_rc = -1;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_ANDROID);
    assert(dec.reason == ZBS_REASON_SPMI_UNAVAILABLE);

    memset(&hw, 0, sizeof(hw));
    hw.sdam_byte = 0x33u;
    zbs_evaluate(&lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_BOOT_ANDROID);
    assert(dec.reason == ZBS_REASON_UNKNOWN_SDAM_VALUE);

    /* 9. Corrupt Android offset (0 or OOB) MUST NOT blind-branch; falls back to recovery UEFI menu. */
    zbs_image_layout_t bad_lay = lay;
    bad_lay.android_offset = 0u;
    memset(&hw, 0, sizeof(hw));
    zbs_evaluate(&bad_lay, &k_ops, &hw, 3u, 120000u, &dec);
    assert(dec.action == ZBS_ACT_ERROR_FALLBACK_MENU);
    assert(dec.reason == ZBS_REASON_INVALID_ANDROID_IMAGE);
    assert(dec.arm_gunyah_wdt == 1u);
}

static void verify_panel_layout(uint32_t w, uint32_t h) {
    zgm_layout_t lay;
    uint32_t i = 0u;
    int rc = zgm_compute_layout(w, h, ZGM_DEFAULT_ITEMS, &lay);
    assert(rc == 0);
    assert(lay.item_count == ZGM_DEFAULT_ITEMS);
    assert(lay.frame_bytes_rgbx32 == w * h * 4u);
    assert(lay.header.x + lay.header.w <= w);
    assert(lay.footer.y + lay.footer.h <= h);
    for (i = 0u; i < lay.item_count; ++i) {
        const zgm_rect_t *c = &lay.cards[i];
        assert(c->w > 0u && c->h >= 64u);
        assert(c->x + c->w <= w);
        assert(c->y + c->h <= lay.footer.y);
        if (i > 0u) {
            const zgm_rect_t *prev = &lay.cards[i - 1u];
            assert(c->y > prev->y + prev->h); /* strictly non-overlapping */
        }
        /* Center hit-test resolves to exact card index. */
        assert(zgm_hit_test(&lay, c->x + c->w / 2u, c->y + c->h / 2u) == (int)i);
    }
    /* Outside hit-test returns -1. */
    assert(zgm_hit_test(&lay, 0u, 0u) == -1);
    assert(zgm_hit_test(&lay, w - 1u, h - 1u) == -1);
}

static void test_gop_menu_layout_and_nav(void) {
    zgm_layout_t bad;
    zgm_nav_state_t nav;

    /* Both real MIX Fold 2 panels (outer 1080x2520 and inner 2160x1916 / 1916x2160). */
    verify_panel_layout(1080u, 2520u);
    verify_panel_layout(2160u, 1916u);
    verify_panel_layout(1916u, 2160u);

    /* Reject invalid dimensions or item counts cleanly. */
    assert(zgm_compute_layout(320u, 480u, 5u, &bad) < 0);
    assert(zgm_compute_layout(1080u, 2520u, 0u, &bad) < 0);
    assert(zgm_compute_layout(1080u, 2520u, ZGM_MAX_ITEMS + 1u, &bad) < 0);
    /* Phase 61: 64-bit wraparound in fb_w * fb_h * 4ull MUST be rejected (-3). */
    assert(zgm_compute_layout(0x80000000u, 0x80000000u, ZGM_DEFAULT_ITEMS, &bad) == -3);
    assert(zgm_compute_layout(0x8000B505u, 0x7FFF4AFCu, ZGM_DEFAULT_ITEMS, &bad) == -3);
    assert(zgm_compute_layout(0xFFFFFFFFu, 0xFFFFFFFFu, ZGM_DEFAULT_ITEMS, &bad) == -3);
    /* Hit-test addition wraparound guard. */
    zgm_layout_t wrap_lay;
    memset(&wrap_lay, 0, sizeof(wrap_lay));
    wrap_lay.item_count = 1u;
    wrap_lay.cards[0].x = 0xFFFFFF00u;
    wrap_lay.cards[0].y = 100u;
    wrap_lay.cards[0].w = 0x200u;
    wrap_lay.cards[0].h = 50u;
    assert(zgm_hit_test(&wrap_lay, 0xFFFFFF10u, 110u) == 0);
    assert(zgm_hit_test(&wrap_lay, 0x10u, 110u) == -1);

    /* Countdown auto-confirms default Android if untouched. */
    zgm_nav_init(&nav, ZGM_DEFAULT_ITEMS, ZGM_ENTRY_ANDROID, 3u);
    zgm_nav_tick_1s(&nav);
    assert(!nav.confirmed && nav.countdown_s == 2u);
    zgm_nav_tick_1s(&nav);
    zgm_nav_tick_1s(&nav);
    assert(nav.confirmed && nav.selected == ZGM_ENTRY_ANDROID);

    /* User navigation cancels countdown and wraps cleanly around 0..4. */
    zgm_nav_init(&nav, ZGM_DEFAULT_ITEMS, ZGM_ENTRY_ANDROID, 5u);
    zgm_nav_move(&nav, -1);
    assert(nav.countdown_cancelled == 1u);
    assert(nav.selected == ZGM_ENTRY_POWEROFF);
    zgm_nav_move(&nav, +1);
    assert(nav.selected == ZGM_ENTRY_ANDROID);
    zgm_nav_move(&nav, +1);
    assert(nav.selected == ZGM_ENTRY_IPADOS);
    zgm_nav_tick_1s(&nav);
    assert(!nav.confirmed);
    zgm_nav_confirm(&nav);
    assert(nav.confirmed && nav.selected == ZGM_ENTRY_IPADOS);
}

int main(void) {
    test_bootshim_policy();
    test_gop_menu_layout_and_nav();
    printf("zizhan-bootshim-policy: PASS (bootshim 9/9 + gop-menu 3-panel & nav)\n");
    return 0;
}
