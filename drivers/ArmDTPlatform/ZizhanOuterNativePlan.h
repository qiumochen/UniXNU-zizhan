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
  if (src_stride < src_w * 4u || dst_stride < dst_w * 4u) {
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

static inline int zizhan_outer_native_suppress_legacy_blit(uint32_t outer_native_cfg,
                                                           uint32_t active_timing_id,
                                                           uint32_t native_frames)
{
  if (outer_native_cfg == 3u) {
    return 1;
  }
  if (outer_native_cfg == 2u) {
    return (native_frames > 0u) ? 1 : 0;
  }
  if (outer_native_cfg == 1u) {
    return (active_timing_id == ZIZHAN_MFB_TIMING_OUTER && native_frames > 0u) ? 1 : 0;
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
