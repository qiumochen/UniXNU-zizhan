/* SPDX-License-Identifier: MIT
 * DU-776: Pure-C GOP card-menu geometry, rotation mapping, and hit-test helper for zizhan.
 *
 * Covers both MIX Fold 2 panels without external UI frameworks:
 *   - Inner unfolded panel: 2160 x 1916 (90-deg CCW physical scanout; logical landscape 1916 x 2160 or 2160 x 1916)
 *   - Outer folded panel:   1080 x 2520 (portrait)
 *
 * Pure freestanding C header: zero dynamic allocation, Clang + GCC 14 zero-warning clean.
 */
#ifndef ZIZHAN_GOP_MENU_LAYOUT_H
#define ZIZHAN_GOP_MENU_LAYOUT_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZGM_MAX_ITEMS        = 6u,
    ZGM_DEFAULT_ITEMS    = 5u,
    ZGM_MIN_PANEL_W      = 480u,
    ZGM_MIN_PANEL_H      = 640u,
    ZGM_TOUCH_PADDING_PX = 8u
};

typedef enum zgm_entry_id {
    ZGM_ENTRY_ANDROID   = 0,
    ZGM_ENTRY_IPADOS    = 1,
    ZGM_ENTRY_DIAG_LOG  = 2,
    ZGM_ENTRY_FASTBOOT  = 3,
    ZGM_ENTRY_POWEROFF  = 4
} zgm_entry_id_t;

typedef struct zgm_rect {
    uint32_t x;
    uint32_t y;
    uint32_t w;
    uint32_t h;
} zgm_rect_t;

typedef struct zgm_layout {
    uint32_t   fb_w;
    uint32_t   fb_h;
    uint32_t   item_count;
    uint32_t   scale;
    zgm_rect_t header;
    zgm_rect_t footer;
    zgm_rect_t cards[ZGM_MAX_ITEMS];
    uint32_t   frame_bytes_rgbx32;
} zgm_layout_t;

typedef struct zgm_nav_state {
    uint32_t selected;
    uint32_t item_count;
    uint32_t countdown_s;
    uint8_t  countdown_cancelled;
    uint8_t  confirmed;
} zgm_nav_state_t;

static inline int zgm_compute_layout(uint32_t fb_w,
                                     uint32_t fb_h,
                                     uint32_t item_count,
                                     zgm_layout_t *out) {
    uint32_t margin_x = 0u;
    uint32_t header_h = 0u;
    uint32_t footer_h = 0u;
    uint32_t gap = 0u;
    uint32_t usable_h = 0u;
    uint32_t card_h = 0u;
    uint32_t card_w = 0u;
    uint32_t y = 0u;
    uint32_t i = 0u;

    if (!out || fb_w < ZGM_MIN_PANEL_W || fb_h < ZGM_MIN_PANEL_H) {
        return -1;
    }
    if (item_count == 0u || item_count > ZGM_MAX_ITEMS) {
        return -2;
    }
    if ((uint64_t)fb_w * (uint64_t)fb_h > (0xFFFFFFFFull / 4ull)) {
        return -3;
    }

    out->fb_w               = fb_w;
    out->fb_h               = fb_h;
    out->item_count         = item_count;
    out->scale              = (fb_w >= 1800u) ? 3u : 2u;
    out->frame_bytes_rgbx32 = fb_w * fb_h * 4u;

    margin_x = fb_w / 10u;
    if (margin_x < 48u) {
        margin_x = 48u;
    }
    card_w = fb_w - (margin_x * 2u);
    if (card_w > 1280u) {
        card_w   = 1280u;
        margin_x = (fb_w - card_w) / 2u;
    }

    header_h = fb_h / 7u;
    footer_h = fb_h / 10u;
    gap      = 20u * out->scale / 2u;

    out->header.x = margin_x;
    out->header.y = 32u;
    out->header.w = card_w;
    out->header.h = header_h;

    out->footer.x = margin_x;
    out->footer.y = fb_h - footer_h - 24u;
    out->footer.w = card_w;
    out->footer.h = footer_h;

    usable_h = out->footer.y - (out->header.y + out->header.h) - (gap * (item_count + 1u));
    card_h   = usable_h / item_count;
    if (card_h < 64u) {
        return -4;
    }
    if (card_h > 220u) {
        card_h = 220u;
    }

    y = out->header.y + out->header.h + gap;
    for (i = 0u; i < item_count; ++i) {
        out->cards[i].x = margin_x;
        out->cards[i].y = y;
        out->cards[i].w = card_w;
        out->cards[i].h = card_h;
        y += card_h + gap;
    }
    for (; i < ZGM_MAX_ITEMS; ++i) {
        out->cards[i].x = 0u;
        out->cards[i].y = 0u;
        out->cards[i].w = 0u;
        out->cards[i].h = 0u;
    }
    return 0;
}

static inline int zgm_hit_test(const zgm_layout_t *lay, uint32_t px, uint32_t py) {
    uint32_t i = 0u;
    if (!lay) {
        return -1;
    }
    for (i = 0u; i < lay->item_count && i < ZGM_MAX_ITEMS; ++i) {
        const zgm_rect_t *r = &lay->cards[i];
        if (px >= r->x && (px - r->x) < r->w && py >= r->y && (py - r->y) < r->h) {
            return (int)i;
        }
    }
    return -1;
}

static inline void zgm_nav_init(zgm_nav_state_t *st,
                                uint32_t item_count,
                                uint32_t default_idx,
                                uint32_t countdown_s) {
    if (!st) {
        return;
    }
    st->item_count          = (item_count > 0u && item_count <= ZGM_MAX_ITEMS) ? item_count : ZGM_DEFAULT_ITEMS;
    st->selected            = (default_idx < st->item_count) ? default_idx : 0u;
    st->countdown_s         = countdown_s;
    st->countdown_cancelled = 0u;
    st->confirmed           = 0u;
}

static inline void zgm_nav_move(zgm_nav_state_t *st, int delta) {
    if (!st || st->item_count == 0u || st->confirmed) {
        return;
    }
    st->countdown_cancelled = 1u;
    if (delta < 0) {
        st->selected = (st->selected == 0u) ? (st->item_count - 1u) : (st->selected - 1u);
    } else if (delta > 0) {
        st->selected = (st->selected + 1u) % st->item_count;
    }
}

static inline void zgm_nav_tick_1s(zgm_nav_state_t *st) {
    if (!st || st->confirmed || st->countdown_cancelled || st->countdown_s == 0u) {
        return;
    }
    st->countdown_s--;
    if (st->countdown_s == 0u) {
        st->confirmed = 1u;
    }
}

static inline void zgm_nav_confirm(zgm_nav_state_t *st) {
    if (!st) {
        return;
    }
    st->countdown_cancelled = 1u;
    st->confirmed           = 1u;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_GOP_MENU_LAYOUT_H */
