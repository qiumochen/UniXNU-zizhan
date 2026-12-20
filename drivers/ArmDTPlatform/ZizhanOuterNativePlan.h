/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DU-809 / Experiment O-1 (Route 2A): pure-C/C++ freestanding policy & blit helpers
 * for opt-in native outer display mode switching (zizhan_outer_native=1, default 0).
 *
 * When zizhan_outer_native=0 (default on main), every helper keeps existing inner-only
 * single-mode behavior untouched. When enabled, MiniIOMobileFramebuffer exposes two
 * TimingElements on disp0:
 *   ID=1: inner native (2160x1916 @120Hz)
 *   ID=2: outer native (1080x2520 @120Hz, 360x840 pt @3x)
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
  ZIZHAN_MFB_COLOR_DEFAULT = 1u,
  ZIZHAN_MFB_TIMING_INNER  = 1u,
  ZIZHAN_MFB_TIMING_OUTER  = 2u,
  ZIZHAN_OUTER_NATIVE_W    = 1080u,
  ZIZHAN_OUTER_NATIVE_H    = 2520u,
  ZIZHAN_OUTER_NATIVE_STRIDE = 4320u
};

static inline int zizhan_outer_native_validate_digital_mode(uint32_t enabled,
                                                            uint32_t color_id,
                                                            uint32_t timing_id)
{
  if (!enabled) {
    return 0;
  }
  if (color_id != ZIZHAN_MFB_COLOR_DEFAULT) {
    return 0;
  }
  if (timing_id != ZIZHAN_MFB_TIMING_INNER && timing_id != ZIZHAN_MFB_TIMING_OUTER) {
    return 0;
  }
  return 1;
}

static inline int zizhan_outer_native_mode_dims(uint32_t enabled,
                                                uint32_t timing_id,
                                                uint32_t inner_w,
                                                uint32_t inner_h,
                                                uint32_t *out_w,
                                                uint32_t *out_h)
{
  if (!out_w || !out_h || inner_w == 0u || inner_h == 0u) {
    return 0;
  }
  if (!enabled || timing_id == ZIZHAN_MFB_TIMING_INNER) {
    *out_w = inner_w;
    *out_h = inner_h;
    return 1;
  }
  if (timing_id == ZIZHAN_MFB_TIMING_OUTER) {
    *out_w = ZIZHAN_OUTER_NATIVE_W;
    *out_h = ZIZHAN_OUTER_NATIVE_H;
    return 1;
  }
  return 0;
}

static inline uint32_t zizhan_outer_native_scale_pixel(uint32_t px, uint32_t scale_q8)
{
  if (scale_q8 >= 256u) {
    return px;
  }
  const uint32_t b = ((px & 0xffu) * scale_q8) >> 8;
  const uint32_t g = (((px >> 8) & 0xffu) * scale_q8) >> 8;
  const uint32_t r = (((px >> 16) & 0xffu) * scale_q8) >> 8;
  return (px & 0xff000000u) | (r << 16) | (g << 8) | b;
}

static inline uint32_t zizhan_outer_native_avg2x2_bgra(uint32_t p00,
                                                       uint32_t p10,
                                                       uint32_t p01,
                                                       uint32_t p11,
                                                       uint32_t scale_q8)
{
  const uint32_t b = ((p00 & 0xffu) + (p10 & 0xffu) + (p01 & 0xffu) + (p11 & 0xffu) + 2u) >> 2;
  const uint32_t g = ((((p00 >> 8) & 0xffu) + ((p10 >> 8) & 0xffu) +
                       ((p01 >> 8) & 0xffu) + ((p11 >> 8) & 0xffu) + 2u) >> 2);
  const uint32_t r = ((((p00 >> 16) & 0xffu) + ((p10 >> 16) & 0xffu) +
                       ((p01 >> 16) & 0xffu) + ((p11 >> 16) & 0xffu) + 2u) >> 2);
  const uint32_t px = 0xff000000u | (r << 16) | (g << 8) | b;
  return zizhan_outer_native_scale_pixel(px, scale_q8);
}

/* Swap-rectangle aware BGRA presentation into the DSI1 VIG2 outer framebuffer
 * (0xb8fc9900, 1080x2520, stride 4320). Honours SWAP_SOURCE(0) and SWAP_DEST(0)
 * submitted by CAWindowServer on dispext0 ("external-0"):
 *   - dedicated external UIWindowScene: 1080x2520 -> dst {0, 0, 1080, 2520} (1:1 full panel)
 *   - default BKDisplayCloneMirroringManager GPU clone: 1080x958 -> dst {0, 781, 1080, 958}
 *   - unscaled 2160x1916 clone fallback: 2x2 Retina box-filter -> dst {0, 781, 1080, 958}
 * Returns presented destination row count (0 on invalid input). */
static inline uint32_t zizhan_outer_native_blit_swap_bgra(const uint8_t *src,
                                                          uint32_t src_stride,
                                                          uint32_t surf_w,
                                                          uint32_t surf_h,
                                                          const int32_t src_rect[4],
                                                          volatile uint8_t *dst,
                                                          uint32_t dst_stride,
                                                          uint32_t panel_w,
                                                          uint32_t panel_h,
                                                          const int32_t dst_rect[4],
                                                          uint32_t scale_q8,
                                                          int clear_margins,
                                                          uint32_t *out_vx,
                                                          uint32_t *out_vy,
                                                          uint32_t *out_vw,
                                                          uint32_t *out_vh)
{
  if (!src || !dst || surf_w == 0u || surf_h == 0u || panel_w == 0u || panel_h == 0u) {
    return 0u;
  }
  if ((uint64_t)src_stride < (uint64_t)surf_w * 4ull || (uint64_t)dst_stride < (uint64_t)panel_w * 4ull) {
    return 0u;
  }
  int64_t sx0 = 0, sy0 = 0, sw0 = (int64_t)surf_w, sh0 = (int64_t)surf_h;
  if (src_rect != NULL && src_rect[2] > 0 && src_rect[3] > 0) {
    sx0 = (int64_t)src_rect[0];
    sy0 = (int64_t)src_rect[1];
    sw0 = (int64_t)src_rect[2];
    sh0 = (int64_t)src_rect[3];
  }
  if (sx0 < 0) {
    sw0 += sx0;
    sx0 = 0;
  }
  if (sy0 < 0) {
    sh0 += sy0;
    sy0 = 0;
  }
  if (sx0 >= (int64_t)surf_w || sy0 >= (int64_t)surf_h || sw0 <= 0 || sh0 <= 0) {
    return 0u;
  }
  if (sx0 + sw0 > (int64_t)surf_w) {
    sw0 = (int64_t)surf_w - sx0;
  }
  if (sy0 + sh0 > (int64_t)surf_h) {
    sh0 = (int64_t)surf_h - sy0;
  }

  int64_t dx0 = 0, dy0 = 0;
  int64_t dw0 = (sw0 < (int64_t)panel_w) ? sw0 : (int64_t)panel_w;
  int64_t dh0 = (sh0 < (int64_t)panel_h) ? sh0 : (int64_t)panel_h;
  if (dst_rect != NULL && dst_rect[2] > 0 && dst_rect[3] > 0) {
    dx0 = (int64_t)dst_rect[0];
    dy0 = (int64_t)dst_rect[1];
    dw0 = (int64_t)dst_rect[2];
    dh0 = (int64_t)dst_rect[3];
  }
  const int64_t orig_dw = dw0;
  const int64_t orig_dh = dh0;
  int64_t clip_left = 0, clip_top = 0;
  if (dx0 < 0) {
    clip_left = -dx0;
    dw0 += dx0;
    dx0 = 0;
  }
  if (dy0 < 0) {
    clip_top = -dy0;
    dh0 += dy0;
    dy0 = 0;
  }
  if (dx0 >= (int64_t)panel_w || dy0 >= (int64_t)panel_h || dw0 <= 0 || dh0 <= 0) {
    return 0u;
  }
  if (dx0 + dw0 > (int64_t)panel_w) {
    dw0 = (int64_t)panel_w - dx0;
  }
  if (dy0 + dh0 > (int64_t)panel_h) {
    dh0 = (int64_t)panel_h - dy0;
  }
  if (clip_left > 0 && orig_dw > 0) {
    const int64_t dsx = (clip_left * sw0) / orig_dw;
    sx0 += dsx;
    sw0 -= dsx;
  }
  if (clip_top > 0 && orig_dh > 0) {
    const int64_t dsy = (clip_top * sh0) / orig_dh;
    sy0 += dsy;
    sh0 -= dsy;
  }
  if (orig_dw > clip_left && dw0 < (orig_dw - clip_left)) {
    sw0 = (dw0 * sw0) / (orig_dw - clip_left);
  }
  if (orig_dh > clip_top && dh0 < (orig_dh - clip_top)) {
    sh0 = (dh0 * sh0) / (orig_dh - clip_top);
  }
  if (sw0 <= 0 || sh0 <= 0 || sx0 >= (int64_t)surf_w || sy0 >= (int64_t)surf_h) {
    return 0u;
  }
  if (sx0 + sw0 > (int64_t)surf_w) {
    sw0 = (int64_t)surf_w - sx0;
  }
  if (sy0 + sh0 > (int64_t)surf_h) {
    sh0 = (int64_t)surf_h - sy0;
  }

  const uint32_t sx = (uint32_t)sx0, sy = (uint32_t)sy0;
  const uint32_t sw = (uint32_t)sw0, sh = (uint32_t)sh0;
  const uint32_t vx = (uint32_t)dx0, vy = (uint32_t)dy0;
  const uint32_t vw = (uint32_t)dw0, vh = (uint32_t)dh0;
  if (out_vx != NULL) {
    *out_vx = vx;
  }
  if (out_vy != NULL) {
    *out_vy = vy;
  }
  if (out_vw != NULL) {
    *out_vw = vw;
  }
  if (out_vh != NULL) {
    *out_vh = vh;
  }

  if (clear_margins != 0) {
    for (uint32_t py = 0u; py < vy; ++py) {
      volatile uint32_t *drow = (volatile uint32_t *)(dst + (size_t)py * dst_stride);
      for (uint32_t px = 0u; px < panel_w; ++px) {
        drow[px] = 0xff000000u;
      }
    }
  }

  const int exact_1to1 = (sw == vw && sh == vh) ? 1 : 0;
  const int exact_2to1 = (sw == 2u * vw && sh == 2u * vh &&
                          (sy + 2u * vh) <= surf_h && (sx + 2u * vw) <= surf_w)
                             ? 1
                             : 0;
  for (uint32_t y = 0u; y < vh; ++y) {
    volatile uint32_t *drow = (volatile uint32_t *)(dst + (size_t)(vy + y) * dst_stride);
    if (clear_margins != 0) {
      for (uint32_t px = 0u; px < vx; ++px) {
        drow[px] = 0xff000000u;
      }
    }
    if (exact_1to1) {
      const uint32_t *srow = (const uint32_t *)(src + (size_t)(sy + y) * src_stride) + sx;
      if (scale_q8 >= 256u) {
        for (uint32_t x = 0u; x < vw; ++x) {
          drow[vx + x] = srow[x];
        }
      } else {
        for (uint32_t x = 0u; x < vw; ++x) {
          drow[vx + x] = zizhan_outer_native_scale_pixel(srow[x], scale_q8);
        }
      }
    } else if (exact_2to1) {
      const uint32_t *sr0 = (const uint32_t *)(src + (size_t)(sy + 2u * y) * src_stride) + sx;
      const uint32_t *sr1 = (const uint32_t *)(src + (size_t)(sy + 2u * y + 1u) * src_stride) + sx;
      for (uint32_t x = 0u; x < vw; ++x) {
        const uint32_t sx2 = 2u * x;
        drow[vx + x] = zizhan_outer_native_avg2x2_bgra(
            sr0[sx2], sr0[sx2 + 1u], sr1[sx2], sr1[sx2 + 1u], scale_q8);
      }
    } else {
      const uint32_t src_y = sy + (uint32_t)(((uint64_t)y * (uint64_t)sh) / (uint64_t)vh);
      const uint32_t *srow = (const uint32_t *)(src + (size_t)src_y * src_stride);
      for (uint32_t x = 0u; x < vw; ++x) {
        const uint32_t src_x = sx + (uint32_t)(((uint64_t)x * (uint64_t)sw) / (uint64_t)vw);
        drow[vx + x] = zizhan_outer_native_scale_pixel(srow[src_x], scale_q8);
      }
    }
    if (clear_margins != 0) {
      for (uint32_t px = vx + vw; px < panel_w; ++px) {
        drow[px] = 0xff000000u;
      }
    }
  }

  if (clear_margins != 0) {
    for (uint32_t py = vy + vh; py < panel_h; ++py) {
      volatile uint32_t *drow = (volatile uint32_t *)(dst + (size_t)py * dst_stride);
      for (uint32_t px = 0u; px < panel_w; ++px) {
        drow[px] = 0xff000000u;
      }
    }
  }
  return vh;
}

/* Full-screen 1:1 BGRA copy from a native 1080x2520 GPU IOSurface into the DSI1 VIG2
 * outer framebuffer (0xb8fc9900, 1080x2520, stride 4320). Returns copied row count. */
static inline uint32_t zizhan_outer_native_blit_1to1_bgra(const uint8_t *src,
                                                          uint32_t src_stride,
                                                          uint32_t src_w,
                                                          uint32_t src_h,
                                                          volatile uint8_t *dst,
                                                          uint32_t dst_stride,
                                                          uint32_t dst_w,
                                                          uint32_t dst_h,
                                                          uint32_t scale_q8)
{
  if (!src || !dst || src_w == 0u || src_h == 0u || dst_w == 0u || dst_h == 0u) {
    return 0u;
  }
  if ((uint64_t)src_stride < (uint64_t)src_w * 4ull || (uint64_t)dst_stride < (uint64_t)dst_w * 4ull) {
    return 0u;
  }
  const uint32_t cols = (src_w < dst_w) ? src_w : dst_w;
  const uint32_t rows = (src_h < dst_h) ? src_h : dst_h;
  for (uint32_t y = 0u; y < rows; ++y) {
    const uint32_t *srow = (const uint32_t *)(src + (size_t)y * src_stride);
    volatile uint32_t *drow = (volatile uint32_t *)(dst + (size_t)y * dst_stride);
    if (scale_q8 >= 256u) {
      for (uint32_t x = 0u; x < cols; ++x) {
        drow[x] = srow[x];
      }
    } else {
      for (uint32_t x = 0u; x < cols; ++x) {
        drow[x] = zizhan_outer_native_scale_pixel(srow[x], scale_q8);
      }
    }
    for (uint32_t x = cols; x < dst_w; ++x) {
      drow[x] = 0xff000000u;
    }
  }
  for (uint32_t y = rows; y < dst_h; ++y) {
    volatile uint32_t *drow = (volatile uint32_t *)(dst + (size_t)y * dst_stride);
    for (uint32_t x = 0u; x < dst_w; ++x) {
      drow[x] = 0xff000000u;
    }
  }
  return rows;
}

/* 1:1 physical outer FTS touch coordinate normalization (0..65535) when disp0 is in
 * native 1080x2520 outer mode (no 2:1 or center-strip mapping). */
static inline int zizhan_outer_native_touch_norm(uint32_t raw_x,
                                                 uint32_t raw_y,
                                                 uint32_t max_x,
                                                 uint32_t max_y,
                                                 uint32_t *norm_x,
                                                 uint32_t *norm_y)
{
  if (!norm_x || !norm_y || max_x == 0u || max_y == 0u) {
    return 0;
  }
  const uint32_t cx = (raw_x > max_x) ? max_x : raw_x;
  const uint32_t cy = (raw_y > max_y) ? max_y : raw_y;
  *norm_x = (uint32_t)(((uint64_t)cx * 65535ull + (uint64_t)(max_x / 2u)) / (uint64_t)max_x);
  *norm_y = (uint32_t)(((uint64_t)cy * 65535ull + (uint64_t)(max_y / 2u)) / (uint64_t)max_y);
  return 1;
}

/* Viewport-aware outer FTS touch normalization (0..65535) for O-2 dispext0:
 * - When dispext0 presents a full-panel 1080x2520 external scene ({0, 0, 1080, 2520}),
 *   reduces identically to zizhan_outer_native_touch_norm.
 * - When dispext0 presents CAWindowServer's centered GPU-cloned viewport ({0, 781, 1080, 958}),
 *   maps touches inside [vx..vx+vw, vy..vy+vh] linearly onto [0..65535, 0..65535] (clamping
 *   margin edge swipes cleanly so top pull-down / bottom Home-bar swipe-up work seamlessly). */
static inline int zizhan_outer_native_touch_norm_viewport(uint32_t raw_x,
                                                          uint32_t raw_y,
                                                          uint32_t max_x,
                                                          uint32_t max_y,
                                                          uint32_t panel_w,
                                                          uint32_t panel_h,
                                                          uint32_t vx,
                                                          uint32_t vy,
                                                          uint32_t vw,
                                                          uint32_t vh,
                                                          uint32_t *norm_x,
                                                          uint32_t *norm_y)
{
  if (!norm_x || !norm_y || max_x == 0u || max_y == 0u || panel_w == 0u || panel_h == 0u) {
    return 0;
  }
  if (vw == 0u || vh == 0u ||
      (vx == 0u && vy == 0u && vw >= panel_w && vh >= panel_h)) {
    return zizhan_outer_native_touch_norm(raw_x, raw_y, max_x, max_y, norm_x, norm_y);
  }
  if (vx >= panel_w || vy >= panel_h) {
    return 0;
  }
  const uint32_t eff_vw = (vw > panel_w - vx) ? (panel_w - vx) : vw;
  const uint32_t eff_vh = (vh > panel_h - vy) ? (panel_h - vy) : vh;
  const uint32_t cx = (raw_x > max_x) ? max_x : raw_x;
  const uint32_t cy = (raw_y > max_y) ? max_y : raw_y;

  const uint64_t px_num = (uint64_t)cx * (uint64_t)panel_w;
  const uint64_t vx_num = (uint64_t)vx * (uint64_t)max_x;
  const uint64_t vw_num = (uint64_t)eff_vw * (uint64_t)max_x;
  const uint64_t dx_num = (px_num <= vx_num) ? 0ull
                          : ((px_num - vx_num >= vw_num) ? vw_num : (px_num - vx_num));

  const uint64_t py_num = (uint64_t)cy * (uint64_t)panel_h;
  const uint64_t vy_num = (uint64_t)vy * (uint64_t)max_y;
  const uint64_t vh_num = (uint64_t)eff_vh * (uint64_t)max_y;
  const uint64_t dy_num = (py_num <= vy_num) ? 0ull
                          : ((py_num - vy_num >= vh_num) ? vh_num : (py_num - vy_num));

#if defined(__SIZEOF_INT128__)
  *norm_x = (uint32_t)((((__uint128_t)dx_num * 65535u) + ((__uint128_t)vw_num / 2u)) / (__uint128_t)vw_num);
  *norm_y = (uint32_t)((((__uint128_t)dy_num * 65535u) + ((__uint128_t)vh_num / 2u)) / (__uint128_t)vh_num);
#else
  *norm_x = (uint32_t)((dx_num * 65535ull + (vw_num / 2ull)) / vw_num);
  *norm_y = (uint32_t)((dy_num * 65535ull + (vh_num / 2ull)) / vh_num);
#endif
  return 1;
}

/* DU-813 / Experiment O-3 policy: return 1 iff lightweight backboardd soft-reload
 * should fire (only when zizhan_outer_native==3 and timing actually transitions
 * between inner (1) and outer (2)). Always 0 when disabled (0), O-1 (1), or O-2 (2). */
static inline int zizhan_outer_native_o3_should_reload(uint32_t outer_native_cfg,
                                                       uint32_t cur_timing_id,
                                                       uint32_t req_timing_id)
{
  if (outer_native_cfg != 3u) {
    return 0;
  }
  if (req_timing_id != ZIZHAN_MFB_TIMING_INNER && req_timing_id != ZIZHAN_MFB_TIMING_OUTER) {
    return 0;
  }
  return (cur_timing_id != req_timing_id) ? 1 : 0;
}

/* DU-812 / Experiment O-2 hardening helpers (guards against O3-FAIL-01..04):
 * - O3-FAIL-01: O-2 (cfg==2) MUST NEVER kill/signal backboardd.
 * - O3-FAIL-02: When O-2 dispext0 is presenting native 1080x2520 frames (or in O-3),
 *   skip drawing the legacy cover clock on wake to avoid old-clock flash.
 * - O3-FAIL-03: In O-2/O-3 native modes, disable stray_inner_on_ticks periodic power-key
 *   injection while folded (disp0 logically stays active alongside dispext0 in O-2).
 * - O3-FAIL-04: Suppress legacy 2:1/1:1 inner-to-outer blit & route 1:1 outer touch
 *   directly whenever O-2 dispext0 has presented native frames, without mutating disp0. */
static inline int zizhan_outer_native_is_o2_active(uint32_t outer_native_cfg,
                                                   uint32_t native_frames)
{
  return (outer_native_cfg == 2u && native_frames > 0u) ? 1 : 0;
}

static inline int zizhan_outer_native_allow_stray_inner_sleep(uint32_t outer_native_cfg)
{
  if (outer_native_cfg == 2u || outer_native_cfg == 3u) {
    return 0;
  }
  return 1;
}

static inline int zizhan_outer_native_skip_legacy_clock_on_wake(uint32_t outer_native_cfg,
                                                                uint32_t native_frames)
{
  if (outer_native_cfg == 3u) {
    return 1;
  }
  if (outer_native_cfg == 2u && native_frames > 0u) {
    return 1;
  }
  return 0;
}

/* Phase 71: In O-2 (cfg==2), suppress legacy 1:1-full/2:1 cover_desktop_worker HUD & blits
 * unconditionally—even while native_frames==0 right after fold-close—so dispext0 swap #1
 * never races an in-flight legacy 1:1-full blit into the top/bottom letterbox margins
 * (eliminates multi-fold cycle-5 residue and fold-close 1:1-full flash). Default cfg==0
 * always returns 0 (untouched). */
static inline int zizhan_outer_native_suppress_legacy_blit(uint32_t outer_native_cfg,
                                                           uint32_t active_timing_id,
                                                           uint32_t native_frames)
{
  if (outer_native_cfg == 3u) {
    return 1;
  }
  if (outer_native_cfg == 2u) {
    return 1;
  }
  if (outer_native_cfg == 1u) {
    return (active_timing_id == ZIZHAN_MFB_TIMING_OUTER && native_frames > 0u) ? 1 : 0;
  }
  return 0;
}

/* Phase 71: Under fb_draw_lock, cover_desktop_worker may clear VIG2 to black on entering
 * O-2/O-3 native mode ONLY when native_frames==0 (before dispext0 presents its first frame).
 * Once native_frames>0, clearing would wipe an already-presented dispext0 frame. */
static inline int zizhan_outer_native_o2_should_clear_black(uint32_t outer_native_cfg,
                                                            uint32_t native_frames)
{
  if ((outer_native_cfg == 2u || outer_native_cfg == 3u) && native_frames == 0u) {
    return 1;
  }
  return 0;
}

static inline int zizhan_outer_native_use_direct_touch(uint32_t outer_native_cfg,
                                                       uint32_t active_timing_id,
                                                       uint32_t native_frames)
{
  if (native_frames == 0u) {
    return 0;
  }
  if (outer_native_cfg == 2u) {
    return 1;
  }
  if (outer_native_cfg != 0u && active_timing_id == ZIZHAN_MFB_TIMING_OUTER) {
    return 1;
  }
  return 0;
}

/* Fold-close initial view selection:
 * - Default (cfg==0) and O-1 (cfg==1): keep legacy lock-clock unless direct_desktop=1.
 * - O-2 (cfg==2) and O-3 (cfg==3): enter desktop view directly on fold-close so dispext0
 *   receives its hotplug connect event immediately and legacy cover clock never flashes. */
static inline uint32_t zizhan_outer_native_fold_close_target_view(uint32_t outer_native_cfg,
                                                                  uint32_t direct_desktop,
                                                                  uint32_t desktop_view)
{
  if (outer_native_cfg == 2u || outer_native_cfg == 3u) {
    return desktop_view;
  }
  return direct_desktop ? desktop_view : 1u;
}

/* ZizhanHallProbe fold-close policy: when O-2 (cfg==2) or O-3 (cfg==3) is enabled,
 * folding closed MUST take the cover-desktop mute/redirect branch (keeping disp0
 * logically awake for CAWindowServer / dispext0 rendering while physically muting
 * inner DSI0) instead of injecting a Power-Sleep button press (O3-FAIL-03 guard). */
static inline int zizhan_outer_native_use_direct_desktop(uint32_t outer_native_cfg,
                                                         uint32_t direct_desktop)
{
  if (outer_native_cfg == 2u || outer_native_cfg == 3u) {
    return 1;
  }
  return (direct_desktop != 0u) ? 1 : 0;
}

/* Idempotent O-2 dispext0 hotplug transition: emits notifyHotPlug only when connected
 * state actually changes (prevents redundant hotplug bursts on rapid fold/unfold). */
static inline int zizhan_outer_native_hotplug_transition(uint32_t prev_connected,
                                                         uint32_t timing_id,
                                                         uint32_t *next_connected_out)
{
  const uint32_t next_conn = (timing_id == ZIZHAN_MFB_TIMING_OUTER) ? 1u : 0u;
  if (next_connected_out) {
    *next_connected_out = next_conn;
  }
  return (prev_connected != next_conn) ? 1 : 0;
}

/* Guard O-2 dispext0 pixel writes so an unfolded or disconnected panel never receives
 * stale outer VIG2 writes during rapid lid-open transitions. */
static inline int zizhan_outer_native_o2_should_present(uint32_t secondary_connected,
                                                        uint32_t lid_closed)
{
  return (secondary_connected != 0u && lid_closed != 0u) ? 1 : 0;
}

/* Phase 58: Full sleep/blank-aware O-2 dispext0 present gate. Prevents in-flight
 * CAWindowServer fade-out/pre-sleep swaps from overwriting a blanked cover (active_view==0)
 * or sleeping system (system_asleep!=0) in VIG2 DRAM and clobbering native_vp_cleared. */
static inline int zizhan_outer_native_o2_can_present(uint32_t secondary_connected,
                                                     uint32_t lid_closed,
                                                     uint32_t active_view,
                                                     uint32_t system_asleep)
{
  if (!zizhan_outer_native_o2_should_present(secondary_connected, lid_closed)) {
    return 0;
  }
  return (active_view != 0u && system_asleep == 0u) ? 1 : 0;
}

/* Phase 58: Lock-free 64-bit packed viewport rectangle (4 x uint16_t) so outer_touch_worker
 * never reads a torn {vx, vy, vw, vh} tuple while dispext0 switches between centered clone
 * ({0, 781, 1080, 958}) and full-panel ({0, 0, 1080, 2520}). */
static inline uint64_t zizhan_outer_native_pack_viewport(uint32_t vx,
                                                         uint32_t vy,
                                                         uint32_t vw,
                                                         uint32_t vh)
{
  const uint64_t x = (vx > 0xffffu) ? 0xffffull : (uint64_t)vx;
  const uint64_t y = (vy > 0xffffu) ? 0xffffull : (uint64_t)vy;
  const uint64_t w = (vw > 0xffffu) ? 0xffffull : (uint64_t)vw;
  const uint64_t h = (vh > 0xffffu) ? 0xffffull : (uint64_t)vh;
  return x | (y << 16) | (w << 32) | (h << 48);
}

static inline void zizhan_outer_native_unpack_viewport(uint64_t packed,
                                                       uint32_t *out_vx,
                                                       uint32_t *out_vy,
                                                       uint32_t *out_vw,
                                                       uint32_t *out_vh)
{
  if (out_vx != NULL) {
    *out_vx = (uint32_t)(packed & 0xffffull);
  }
  if (out_vy != NULL) {
    *out_vy = (uint32_t)((packed >> 16) & 0xffffull);
  }
  if (out_vw != NULL) {
    *out_vw = (uint32_t)((packed >> 32) & 0xffffull);
  }
  if (out_vh != NULL) {
    *out_vh = (uint32_t)((packed >> 48) & 0xffffull);
  }
}

enum {
  ZIZHAN_OUTER_PK_WAKE_CLOCK        = 1u,
  ZIZHAN_OUTER_PK_WAKE_DESKTOP      = 2u,
  ZIZHAN_OUTER_PK_WAKE_DISPLAY_ONLY = 3u,
  ZIZHAN_OUTER_PK_BLANK             = 4u
};

/* Deterministic folded power-key state machine across legacy, O-2, and O-3 modes
 * (covers blank wake, lock-screen notification wake, active desktop sleep, and O-2 pre/post frame). */
static inline uint32_t zizhan_outer_native_power_key_plan(uint32_t outer_native_cfg,
                                                          uint32_t cur_view,
                                                          uint32_t native_frames,
                                                          int disp_state)
{
  if (cur_view == 0u) {
    if (zizhan_outer_native_skip_legacy_clock_on_wake(outer_native_cfg, native_frames) != 0) {
      return ZIZHAN_OUTER_PK_WAKE_DESKTOP;
    }
    return ZIZHAN_OUTER_PK_WAKE_CLOCK;
  }
  if ((outer_native_cfg == 3u || zizhan_outer_native_is_o2_active(outer_native_cfg, native_frames) != 0) &&
      disp_state == 0) {
    return ZIZHAN_OUTER_PK_WAKE_DISPLAY_ONLY;
  }
  return ZIZHAN_OUTER_PK_BLANK;
}

#ifdef __cplusplus
}
#endif
