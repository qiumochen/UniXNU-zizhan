// SPDX-License-Identifier: BSD-2-Clause-Patent
// F-07 / OUTER-04 deterministic cover geometry regression (no phone, no MMIO).
// Covers the 1:1-full layout table shared by drawing and hit-testing, viewport clipping of both
// cover blits, the touch band split between viewport and 5-pill bar, and the documented reason
// the iOS Dock / widgets are cut in 1:1 mode (the 1080x958 pt layout is wider than the crop).
#include "ZizhanOuterTouchPlan.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <initializer_list>
#include <vector>

using namespace zizhan_outer_touch;

#define CHECK(cond)                                                              \
  do {                                                                           \
    if (!(cond)) {                                                               \
      std::fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);       \
      std::abort();                                                              \
    }                                                                            \
  } while (0)

static constexpr uint32_t kSentinel = 0x12345678u;

static Tracker full_tracker() {
  Tracker t{};
  t.max_x = 10800u;
  t.max_y = 25200u;
  t.super_res = true;
  return t;
}

static void test_layout_table() {
  CHECK(full_layout_valid());
  // The bar sits below the bottom rule, the drawn pills inside the touch band, all above the
  // rounded-corner safe area of the 1080x2520 panel.
  CHECK(kFullY0 + kFullH <= kFullBottomRuleY);
  CHECK(kFullBottomRuleY + kFullRuleH <= kFullBarY0);
  CHECK(kFullBarY0 <= kFullPillY && kFullPillY + kFullPillH <= kFullBarY1);
  CHECK(kFullBarY1 + kCornerSafeBottom <= kPanelH);
  uint32_t covered = 0;
  for (uint32_t i = 0; i < kFullPillCount; ++i) {
    const PillSpan &p = kFullPills[i];
    CHECK(uint32_t(p.x0) >= kCornerSafeX && uint32_t(p.x1) + kCornerSafeX <= uint32_t(kPanelW));
    CHECK(uint32_t(p.x1) - uint32_t(p.x0) >= 180u);  // >= ~11 mm finger target on the 418 ppi cover panel
    covered += uint32_t(p.x1) - uint32_t(p.x0);
    if (i > 0u) {
      CHECK(kFullPills[i - 1u].x1 < p.x0);
    }
  }
  CHECK(covered >= (kPanelW * 80u) / 100u);
  // Symmetric margins: the bar is horizontally centred on the panel.
  CHECK(uint32_t(kFullPills[0].x0) + uint32_t(kFullPills[kFullPillCount - 1u].x1) == uint32_t(kPanelW));
  // Order of actions is part of the user-visible contract.
  CHECK(kFullPills[0].action == BarAction::VolDown);
  CHECK(kFullPills[1].action == BarAction::Home);
  CHECK(kFullPills[2].action == BarAction::ZoomToggle);
  CHECK(kFullPills[3].action == BarAction::ClockLock);
  CHECK(kFullPills[4].action == BarAction::VolUp);
  CHECK(pill_center_x(kFullPills[2]) == uint32_t(kPanelW) / 2u);
}

static void test_hit_test_matches_table() {
  const Tracker t = full_tracker();
  for (const PillSpan &p : kFullPills) {
    for (uint32_t px : {uint32_t(p.x0), pill_center_x(p), uint32_t(p.x1)}) {
      for (uint32_t py : {uint32_t(kFullPillY), uint32_t(kFullPillY + kFullPillH / 2u), uint32_t(kFullBarY1)}) {
        CHECK(bar_hit_test_mode(t, MapMode::DesktopFull1to1, px * 10u, py * 10u) == p.action);
      }
    }
  }
  // Gaps between pills and the margins do nothing.
  for (uint32_t i = 1; i < kFullPillCount; ++i) {
    const uint32_t gap = (uint32_t(kFullPills[i - 1u].x1) + kFullPills[i].x0) / 2u;
    CHECK(bar_hit_test_mode(t, MapMode::DesktopFull1to1, gap * 10u, kFullPillY * 10u) == BarAction::None);
  }
  CHECK(bar_hit_test_mode(t, MapMode::DesktopFull1to1, 10u * 10u, kFullPillY * 10u) == BarAction::None);
  CHECK(bar_hit_test_mode(t, MapMode::DesktopFull1to1, 1070u * 10u, kFullPillY * 10u) == BarAction::None);
  // Above the band (inside the viewport) never triggers a pill.
  CHECK(bar_hit_test_mode(t, MapMode::DesktopFull1to1, 540u * 10u, (kFullBarY0 - 1u) * 10u) == BarAction::None);
  // The viewport touch band (with its 36 px bezel) ends before the bar band starts.
  uint32_t xn = 0, yn = 0;
  CHECK(!map_mode_point(t, MapMode::DesktopFull1to1, 5400u, kFullBarY0 * 10u + 5u, true, &xn, &yn));
  CHECK(map_mode_point(t, MapMode::DesktopFull1to1, 5400u, (kFullY0 + kFullH) * 10u, true, &xn, &yn));
  CHECK(yn == kNormMax);
  // Outer centre column is inner column 1080 of 2160 (the middle of the 1:1 crop).
  CHECK(map_mode_point(t, MapMode::DesktopFull1to1, 5400u, (kFullY0 + kFullH / 2u) * 10u, true, &xn, &yn));
  CHECK(xn >= 32760u && xn <= 32776u);
}

static void test_blits_stay_inside_viewport() {
  // A 2160 x 2160 source (taller than the 1916-row inner frame) must not overdraw anything
  // below either viewport: the rules, the lock pills or the 5-pill bar.
  const uint32_t sw = 2160u, sh = 2160u;
  std::vector<uint32_t> src(size_t(sw) * sh, 0xff406080u);
  std::vector<uint32_t> fb(size_t(kPanelW) * kPanelH, kSentinel);
  auto *dst = reinterpret_cast<volatile uint8_t *>(fb.data());

  unsigned rows = blit_1to1_crop_bgra(reinterpret_cast<const uint8_t *>(src.data()), sw * 4u, sw, sh,
                                      kFullDefaultCropX, dst, kPanelW * 4u, kFullY0);
  CHECK(rows == kFullH);
  for (uint32_t y = 0; y < kPanelH; ++y) {
    const bool inside = y >= kFullY0 && y < kFullY0 + kFullH;
    for (uint32_t x = 0; x < kPanelW; x += 97u) {
      CHECK((fb[size_t(y) * kPanelW + x] == kSentinel) == !inside);
    }
  }

  std::fill(fb.begin(), fb.end(), kSentinel);
  rows = blit_2to1_bgra(reinterpret_cast<const uint8_t *>(src.data()), sw * 4u, sw, sh, dst,
                        kPanelW * 4u, kDesktopY0);
  CHECK(rows == kDesktopH);
  for (uint32_t y = 0; y < kPanelH; ++y) {
    const bool inside = y >= kDesktopY0 && y < kDesktopY0 + kDesktopH;
    for (uint32_t x = 0; x < kPanelW; x += 97u) {
      CHECK((fb[size_t(y) * kPanelW + x] == kSentinel) == !inside);
    }
  }
  CHECK(kDesktopY0 + kDesktopH <= kLockPillY0);

  // Real-size inner frame: exactly the viewport, nothing more.
  std::fill(fb.begin(), fb.end(), kSentinel);
  rows = blit_1to1_crop_bgra(reinterpret_cast<const uint8_t *>(src.data()), sw * 4u, sw, kInnerH,
                             kFullDefaultCropX, dst, kPanelW * 4u, kFullY0);
  CHECK(rows == kInnerH);
  CHECK(fb[size_t(kFullBottomRuleY) * kPanelW] == kSentinel);
  CHECK(fb[size_t(kFullPillY) * kPanelW + 100u] == kSentinel);

  // Gate A: the clip follows the viewport bottom edge, not a fixed row count. A start row inside the
  // viewport writes only down to that edge; a start row outside either viewport writes nothing.
  CHECK(viewport_rows_from(kFullY0, kFullY0, kFullH) == kFullH);
  CHECK(viewport_rows_from(kDesktopY0, kDesktopY0, kDesktopH) == kDesktopH);
  CHECK(viewport_rows_from(kFullY0 - 1u, kFullY0, kFullH) == 0u);
  CHECK(viewport_rows_from(kFullY0 + kFullH, kFullY0, kFullH) == 0u);
  CHECK(viewport_rows_from(kFullY0 + kFullH - 1u, kFullY0, kFullH) == 1u);
  CHECK(viewport_rows_from(0xffffffffu, kFullY0, kFullH) == 0u);
  struct Shift { bool full; uint32_t y0; uint32_t vp_y0; uint32_t vp_h; };
  const Shift shifts[] = {
      {true, kFullY0 + 100u, kFullY0, kFullH},
      {false, kDesktopY0 + 50u, kDesktopY0, kDesktopH},
      {true, kFullBottomRuleY, kFullY0, kFullH},
      {false, kLockPillY0, kDesktopY0, kDesktopH},
      {true, kPanelH, kFullY0, kFullH},
  };
  for (const Shift &c : shifts) {
    std::fill(fb.begin(), fb.end(), kSentinel);
    rows = c.full ? blit_1to1_crop_bgra(reinterpret_cast<const uint8_t *>(src.data()), sw * 4u, sw, sh,
                                        kFullDefaultCropX, dst, kPanelW * 4u, c.y0)
                  : blit_2to1_bgra(reinterpret_cast<const uint8_t *>(src.data()), sw * 4u, sw, sh, dst,
                                   kPanelW * 4u, c.y0);
    const uint32_t end = c.vp_y0 + c.vp_h;
    CHECK(rows == (c.y0 >= c.vp_y0 && c.y0 < end ? end - c.y0 : 0u));
    for (uint32_t y = 0; y < kPanelH; ++y) {
      const bool written = rows != 0u && y >= c.y0 && y < end;
      CHECK((fb[size_t(y) * kPanelW + 7u] == kSentinel) == !written);
    }
  }
}

// F-07 root cause, as a measurable property: iOS lays SpringBoard out on a 1080x958 pt (2160x1916
// px) screen. A Dock spanning most of that width loses its outer icons in the 1:1 crop (columns
// 540..1619) and only the 2:1 overview shows all of it. Apps are refit into 540 pt by the app-fit
// layout, so they are complete in 1:1; the home screen is not.
static void test_home_dock_visibility() {
  const uint32_t sw = kInnerW, sh = kInnerH;
  std::vector<uint32_t> src(size_t(sw) * sh, 0xff000000u);
  const uint32_t dock_x0 = 160u, dock_x1 = 2000u, dock_y0 = 1720u, dock_y1 = 1880u;
  for (uint32_t y = dock_y0; y < dock_y1; ++y) {
    for (uint32_t x = dock_x0; x < dock_x1; ++x) {
      src[size_t(y) * sw + x] = 0xffffffffu;
    }
  }
  std::vector<uint32_t> fb(size_t(kPanelW) * kPanelH, 0u);
  auto *dst = reinterpret_cast<volatile uint8_t *>(fb.data());
  auto visible_dock_cols = [&](uint32_t y) {
    uint32_t n = 0;
    for (uint32_t x = 0; x < kPanelW; ++x) {
      if ((fb[size_t(y) * kPanelW + x] & 0x00ffffffu) == 0x00ffffffu) {
        ++n;
      }
    }
    return n;
  };
  (void)blit_1to1_crop_bgra(reinterpret_cast<const uint8_t *>(src.data()), sw * 4u, sw, sh,
                            kFullDefaultCropX, dst, kPanelW * 4u, kFullY0);
  const uint32_t one_to_one = visible_dock_cols(kFullY0 + 1800u);
  CHECK(one_to_one == kPanelW);  // the crop is entirely dock ...
  CHECK(one_to_one < dock_x1 - dock_x0);  // ... but only 1080 of its 1840 columns
  std::fill(fb.begin(), fb.end(), 0u);
  (void)blit_2to1_bgra(reinterpret_cast<const uint8_t *>(src.data()), sw * 4u, sw, sh, dst,
                       kPanelW * 4u, kDesktopY0);
  const uint32_t overview = visible_dock_cols(kDesktopY0 + 900u);
  CHECK(overview == (dock_x1 - dock_x0) / 2u);  // the whole dock, at half scale
}

int main() {
  test_layout_table();
  test_hit_test_matches_table();
  test_blits_stay_inside_viewport();
  test_home_dock_visibility();
  std::puts("PASS outer-geometry");
  return 0;
}
