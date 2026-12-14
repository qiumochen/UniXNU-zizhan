/* SPDX-License-Identifier: MIT
 * DU-775: Pure-C freestanding inverted BootShim decision state machine for zizhan (SM8475).
 *
 * Design invariants (zero edits to sealed uefi-zizhan until user-present authorization):
 *   1. Android-default 0 ms straight handoff when no explicit trigger is asserted:
 *      eliminates the legacy M3 DRAM-magic reboot loop completely.
 *   2. Explicit one-shot PMIC SDAM scratch trigger (same SPMI v7 ARB as BootResetCore.h):
 *      - ZBS_SDAM_MAGIC_UNIXNU (0x5Au): enter UEFI and auto-boot UniXNU (iPadOS).
 *      - ZBS_SDAM_MAGIC_MENU   (0x5Bu): enter UEFI and display the GOP card menu.
 *      - Atomically cleared to ZBS_SDAM_MAGIC_NONE (0x00u) and read-back verified BEFORE
 *        jumping to UEFI; any subsequent crash, WDT bite, or power loss falls back 0 ms
 *        to stock Android automatically.
 *      - If SPMI discovery/owner check fails or clear-verify fails, fail SAFE to Android.
 *   3. Debounced hardware Vol+ GPIO key (strictly rejecting Vol- Fastboot chord):
 *      requires >= ZBS_VOL_UP_DEBOUNCE_SAMPLES consecutive active samples with Vol- idle.
 *   4. Mandatory Gunyah WDT (120000 ms default) + initrd FDT patch ONLY on UEFI path;
 *      Android path leaves ABL FDT untouched and zeroes x1..x3.
 *   5. Corrupt/zero Android image offset guard: never blind-branch to offset 0; surface
 *      explicit ZBS_ACT_ERROR_FALLBACK_UEFI_MENU so the device stays recoverable.
 */
#ifndef ZIZHAN_BOOTSHIM_POLICY_H
#define ZIZHAN_BOOTSHIM_POLICY_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    /* Dedicated PMIC SDAM scratch byte (separate from reboot-reason cell 0x48). */
    ZBS_SDAM_TRIGGER_CELL = 0x54u,
    ZBS_SDAM_MAGIC_NONE   = 0x00u,
    ZBS_SDAM_MAGIC_UNIXNU = 0x5Au,
    ZBS_SDAM_MAGIC_MENU   = 0x5Bu,

    /* Debounce and watchdog defaults. */
    ZBS_VOL_UP_DEBOUNCE_SAMPLES = 3u,
    ZBS_MAX_VOL_SAMPLES         = 8u,
    ZBS_DEFAULT_UEFI_WDT_MS     = 120000u,
    ZBS_MIN_ANDROID_OFFSET      = 0x1000u
};

typedef enum zbs_action {
    ZBS_ACT_BOOT_ANDROID          = 0,
    ZBS_ACT_BOOT_UEFI_UNIXNU      = 1,
    ZBS_ACT_BOOT_UEFI_MENU        = 2,
    ZBS_ACT_ERROR_FALLBACK_MENU   = 3
} zbs_action_t;

typedef enum zbs_reason {
    ZBS_REASON_DEFAULT_ANDROID        = 0,
    ZBS_REASON_SDAM_UNIXNU            = 1,
    ZBS_REASON_SDAM_MENU              = 2,
    ZBS_REASON_VOL_UP_HELD            = 3,
    ZBS_REASON_SPMI_UNAVAILABLE       = 4,
    ZBS_REASON_SDAM_CLEAR_FAILED      = 5,
    ZBS_REASON_FASTBOOT_CHORD_YIELD   = 6,
    ZBS_REASON_INVALID_ANDROID_IMAGE  = 7,
    ZBS_REASON_UNKNOWN_SDAM_VALUE     = 8
} zbs_reason_t;

typedef struct zbs_io_ops {
    /* Read/write a single byte in the PMIC SDAM scratch peripheral; 0 on success. */
    int (*sdam_read8)(void *ctx, uint8_t cell, uint8_t *out_val);
    int (*sdam_write8)(void *ctx, uint8_t cell, uint8_t val);
    /* Sample physical volume keys (1 = pressed, 0 = released). */
    int (*sample_vol_up)(void *ctx, uint32_t sample_idx);
    int (*sample_vol_down)(void *ctx, uint32_t sample_idx);
} zbs_io_ops_t;

typedef struct zbs_image_layout {
    uint64_t total_kernel_field_bytes;
    uint64_t android_offset;
    uint64_t android_size;
    uint64_t uefi_fd_offset;
    uint64_t uefi_fd_size;
} zbs_image_layout_t;

typedef struct zbs_decision {
    zbs_action_t action;
    zbs_reason_t reason;
    uint8_t      sdam_before;
    uint8_t      sdam_after;
    uint8_t      sdam_cleared;
    uint8_t      arm_gunyah_wdt;
    uint32_t     wdt_timeout_ms;
    uint8_t      patch_fdt_initrd;
    uint8_t      preserve_abl_fdt;
    uint8_t      zero_x1_x3;
    uint32_t     vol_up_hits;
    uint32_t     vol_down_hits;
} zbs_decision_t;

static inline int zbs_layout_android_valid(const zbs_image_layout_t *lay) {
    if (!lay) {
        return 0;
    }
    if (lay->android_offset < ZBS_MIN_ANDROID_OFFSET) {
        return 0;
    }
    if (lay->android_size == 0u) {
        return 0;
    }
    if (lay->android_offset > lay->total_kernel_field_bytes) {
        return 0;
    }
    if (lay->android_size > lay->total_kernel_field_bytes - lay->android_offset) {
        return 0;
    }
    return 1;
}

static inline int zbs_layout_uefi_valid(const zbs_image_layout_t *lay) {
    if (!lay) {
        return 0;
    }
    if (lay->uefi_fd_size == 0u) {
        return 0;
    }
    if (lay->uefi_fd_offset > lay->total_kernel_field_bytes) {
        return 0;
    }
    if (lay->uefi_fd_size > lay->total_kernel_field_bytes - lay->uefi_fd_offset) {
        return 0;
    }
    return 1;
}

static inline void zbs_fill_android_handoff(zbs_decision_t *out, zbs_reason_t reason) {
    out->action           = ZBS_ACT_BOOT_ANDROID;
    out->reason           = reason;
    out->arm_gunyah_wdt   = 0u;
    out->wdt_timeout_ms   = 0u;
    out->patch_fdt_initrd = 0u;
    out->preserve_abl_fdt = 1u;
    out->zero_x1_x3       = 1u;
}

static inline void zbs_fill_uefi_handoff(zbs_decision_t *out,
                                         zbs_action_t action,
                                         zbs_reason_t reason,
                                         uint32_t wdt_ms) {
    out->action           = action;
    out->reason           = reason;
    out->arm_gunyah_wdt   = 1u;
    out->wdt_timeout_ms   = (wdt_ms > 0u) ? wdt_ms : (uint32_t)ZBS_DEFAULT_UEFI_WDT_MS;
    out->patch_fdt_initrd = 1u;
    out->preserve_abl_fdt = 1u;
    out->zero_x1_x3       = 0u;
}

/* Clear the one-shot SDAM trigger cell and read-back verify it became 0x00.
 * Returns 0 iff write + read-back both succeeded and returned ZBS_SDAM_MAGIC_NONE. */
static inline int zbs_clear_and_verify_sdam(const zbs_io_ops_t *ops,
                                            void *ctx,
                                            uint8_t *after_out) {
    uint8_t rb = 0xFFu;
    if (!ops || !ops->sdam_write8 || !ops->sdam_read8) {
        if (after_out) {
            *after_out = 0xFFu;
        }
        return -1;
    }
    if (ops->sdam_write8(ctx, ZBS_SDAM_TRIGGER_CELL, ZBS_SDAM_MAGIC_NONE) != 0) {
        if (after_out) {
            *after_out = 0xFFu;
        }
        return -2;
    }
    if (ops->sdam_read8(ctx, ZBS_SDAM_TRIGGER_CELL, &rb) != 0) {
        if (after_out) {
            *after_out = 0xFFu;
        }
        return -3;
    }
    if (after_out) {
        *after_out = rb;
    }
    if (rb != ZBS_SDAM_MAGIC_NONE) {
        return -4;
    }
    return 0;
}

/* Main inverted BootShim policy evaluation.
 * Guaranteed deterministic, zero dynamic allocation, safe under ASan/UBSan. */
static inline void zbs_evaluate(const zbs_image_layout_t *layout,
                                const zbs_io_ops_t *ops,
                                void *ctx,
                                uint32_t sample_count,
                                uint32_t wdt_timeout_ms,
                                zbs_decision_t *out) {
    uint32_t n = sample_count;
    uint32_t i = 0u;
    uint8_t sdam_val = ZBS_SDAM_MAGIC_NONE;
    int sdam_ok = 0;

    if (!out) {
        return;
    }
    out->action           = ZBS_ACT_BOOT_ANDROID;
    out->reason           = ZBS_REASON_DEFAULT_ANDROID;
    out->sdam_before      = 0u;
    out->sdam_after       = 0u;
    out->sdam_cleared     = 0u;
    out->arm_gunyah_wdt   = 0u;
    out->wdt_timeout_ms   = 0u;
    out->patch_fdt_initrd = 0u;
    out->preserve_abl_fdt = 1u;
    out->zero_x1_x3       = 1u;
    out->vol_up_hits      = 0u;
    out->vol_down_hits    = 0u;

    /* 0. Validate Android fallback payload first; never branch to offset 0. */
    if (!zbs_layout_android_valid(layout)) {
        zbs_fill_uefi_handoff(out, ZBS_ACT_ERROR_FALLBACK_MENU,
                              ZBS_REASON_INVALID_ANDROID_IMAGE, wdt_timeout_ms);
        return;
    }

    /* 1. Sample volume keys with debounce; yield immediately if Vol- (Fastboot chord) is pressed. */
    if (n == 0u) {
        n = ZBS_VOL_UP_DEBOUNCE_SAMPLES;
    }
    if (n > ZBS_MAX_VOL_SAMPLES) {
        n = ZBS_MAX_VOL_SAMPLES;
    }
    if (ops && (ops->sample_vol_up || ops->sample_vol_down)) {
        for (i = 0u; i < n; ++i) {
            if (ops->sample_vol_up && ops->sample_vol_up(ctx, i) != 0) {
                out->vol_up_hits++;
            }
            if (ops->sample_vol_down && ops->sample_vol_down(ctx, i) != 0) {
                out->vol_down_hits++;
            }
        }
    }

    /* 2. Check PMIC SDAM one-shot trigger cell first so software trigger survives warm reset. */
    if (ops && ops->sdam_read8 && ops->sdam_read8(ctx, ZBS_SDAM_TRIGGER_CELL, &sdam_val) == 0) {
        sdam_ok = 1;
        out->sdam_before = sdam_val;
        out->sdam_after  = sdam_val;
    } else {
        out->sdam_before = 0xFFu;
        out->sdam_after  = 0xFFu;
    }

    /* 3. Fastboot chord protection: if Vol- is asserted, never hijack into UEFI menu. */
    if (out->vol_down_hits > 0u) {
        if (sdam_ok && (sdam_val == ZBS_SDAM_MAGIC_UNIXNU || sdam_val == ZBS_SDAM_MAGIC_MENU)) {
            if (zbs_clear_and_verify_sdam(ops, ctx, &out->sdam_after) == 0) {
                out->sdam_cleared = 1u;
            }
        }
        zbs_fill_android_handoff(out, ZBS_REASON_FASTBOOT_CHORD_YIELD);
        return;
    }

    /* 4. Handle one-shot SDAM trigger with mandatory atomic clear-before-jump. */
    if (sdam_ok && (sdam_val == ZBS_SDAM_MAGIC_UNIXNU || sdam_val == ZBS_SDAM_MAGIC_MENU)) {
        if (!zbs_layout_uefi_valid(layout)) {
            if (zbs_clear_and_verify_sdam(ops, ctx, &out->sdam_after) == 0) {
                out->sdam_cleared = 1u;
            }
            zbs_fill_android_handoff(out, ZBS_REASON_DEFAULT_ANDROID);
            return;
        }
        if (zbs_clear_and_verify_sdam(ops, ctx, &out->sdam_after) != 0) {
            /* Refusing to jump to UEFI without clearing the one-shot cell prevents boot loops. */
            zbs_fill_android_handoff(out, ZBS_REASON_SDAM_CLEAR_FAILED);
            return;
        }
        out->sdam_cleared = 1u;
        if (sdam_val == ZBS_SDAM_MAGIC_UNIXNU) {
            zbs_fill_uefi_handoff(out, ZBS_ACT_BOOT_UEFI_UNIXNU,
                                  ZBS_REASON_SDAM_UNIXNU, wdt_timeout_ms);
        } else {
            zbs_fill_uefi_handoff(out, ZBS_ACT_BOOT_UEFI_MENU,
                                  ZBS_REASON_SDAM_MENU, wdt_timeout_ms);
        }
        return;
    }

    /* 5. Pure hardware Vol+ held across all debounce samples -> enter interactive GOP menu. */
    if (out->vol_up_hits >= n && zbs_layout_uefi_valid(layout)) {
        zbs_fill_uefi_handoff(out, ZBS_ACT_BOOT_UEFI_MENU,
                              ZBS_REASON_VOL_UP_HELD, wdt_timeout_ms);
        return;
    }

    /* 6. Unrecognized non-zero SDAM byte or SPMI unavailable -> fail SAFE straight to Android. */
    if (!sdam_ok) {
        zbs_fill_android_handoff(out, ZBS_REASON_SPMI_UNAVAILABLE);
        return;
    }
    if (sdam_val != ZBS_SDAM_MAGIC_NONE) {
        zbs_fill_android_handoff(out, ZBS_REASON_UNKNOWN_SDAM_VALUE);
        return;
    }
    zbs_fill_android_handoff(out, ZBS_REASON_DEFAULT_ANDROID);
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_BOOTSHIM_POLICY_H */
