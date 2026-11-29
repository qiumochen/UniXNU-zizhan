/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#pragma once
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <pexpert/pexpert.h>
#include "ZizhanDailyProfile.h"
#include <libkern/c++/OSData.h>
#include "ZizhanHallState.h"
#include "ZizhanLidPolicy.h"

extern "C" struct vnode *rootvnode;
/* zizhan_hall_observe=2 (FOLD-01): the inner display follows the lid through one power-key press. */
extern "C" int zizhan_display_power_state(void) __attribute__((weak));
extern "C" int zizhan_inner_panel_cover_mute(int muted) __attribute__((weak));
extern "C" void pong_scanout_set_cover_redirect(int active) __attribute__((weak));
extern "C" volatile uint32_t pong_zc_flipped_tag __attribute__((weak));
extern "C" void pong_touch_post(uint32_t type, uint32_t finger, uint32_t x, uint32_t y);
extern "C" void zizhan_outer_fold_show(int closed) __attribute__((weak));
extern "C" uint32_t zizhan_outer_fold_mode(void) __attribute__((weak));
extern "C" int zizhan_outer_direct_desktop(void) __attribute__((weak));
extern "C" int zizhan_slpi_hinge_closed(void);

namespace zizhan_hall {
static volatile int32_t gHallOverride = -1;     /* -1 = hardware auto, 0 = forced open, 1 = forced closed */
static volatile int32_t gLastStableClosed = -1; /* -1 = unknown, 0 = open, 1 = closed */
static volatile uint32_t gFollowActive = 0;     /* 1 while follow-mode worker actively polls & unmutes on unfold */

struct Inputs {
  uint64_t tlmm_base;
  uint32_t tlmm_bytes;
  uint32_t gpio_offset;
  uint32_t gpio;
  uint32_t active_low;
  uint32_t debounce_ms;
  uint32_t follow;
  uint32_t simulate_s;
  uint32_t simulate_dur_s;
  uint32_t simulate_cycles;
};

static bool read32(IORegistryEntry *entry, const char *key, uint32_t &value) {
  auto data = OSDynamicCast(OSData, entry->getProperty(key));
  if (!data || data->getLength() != sizeof(value)) return false;
  memcpy(&value, data->getBytesNoCopy(), sizeof(value));
  return true;
}

static bool read64(IORegistryEntry *entry, const char *key, uint64_t &value) {
  auto data = OSDynamicCast(OSData, entry->getProperty(key));
  if (!data || data->getLength() != sizeof(value)) return false;
  memcpy(&value, data->getBytesNoCopy(), sizeof(value));
  return true;
}

static bool inputs(IOService *platform, Inputs &out) {
  auto node = platform->childFromPath("arm-io/pong-touch", gIODTPlane);
  if (!node) return false;
  auto identity = OSDynamicCast(OSData, node->getProperty("compatible"));
  const char expected[] = "st,fts-zizhan-pri";
  const bool valid = identity && identity->getLength() == sizeof(expected) &&
      memcmp(identity->getBytesNoCopy(), expected, sizeof(expected)) == 0 &&
      read64(node, "tlmm-base", out.tlmm_base) &&
      read32(node, "tlmm-size", out.tlmm_bytes) &&
      read32(node, "gpio-offset", out.gpio_offset) &&
      read32(node, "hall-gpio", out.gpio) &&
      read32(node, "hall-active-low", out.active_low) &&
      read32(node, "hall-debounce-ms", out.debounce_ms) &&
      out.tlmm_base == 0x0f000000ULL && out.tlmm_bytes == 0x200000 &&
      out.gpio_offset == 0x100000 && out.gpio == 62 &&
      out.active_low == 1 && out.debounce_ms == 15 &&
      out.gpio_offset + out.gpio * 0x1000ULL + sizeof(uint32_t) < out.tlmm_bytes;
  node->release();
  return valid;
}

static uint64_t nowNs() {
  uint64_t ns = 0;
  absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
  return ns;
}

static const char *rawName(bool high) { return high ? "high" : "low"; }

static void worker(void *arg, wait_result_t) {
  auto *copy = static_cast<Inputs *>(arg);
  const Inputs config = *copy;
  IODelete(copy, Inputs, 1);
  IOLog("ZIZHAN_HALL: RUNNING gpio=%u active_low=%u debounce_ms=%u readonly=1 display_switch=%u\n",
        config.gpio, config.active_low, config.debounce_ms, config.follow);

  for (unsigned i = 0; i < 1200 && !__atomic_load_n(&rootvnode, __ATOMIC_ACQUIRE); ++i)
    IOSleep(100);
  if (!__atomic_load_n(&rootvnode, __ATOMIC_ACQUIRE)) {
    IOLog("ZIZHAN_HALL: SKIP root-timeout finished=1\n");
    thread_terminate(current_thread());
    thread_block(THREAD_CONTINUE_NULL);
    return;
  }

  // Share read access to this pin's page only. Never change mux, direction,
  // pull, interrupt enable/status or the existing touch driver's pins.
  const uint64_t page = config.tlmm_base + config.gpio_offset + uint64_t(config.gpio) * 0x1000;
  auto memory = IODeviceMemory::withRange(page, 0x1000);
  auto map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache | kIOMapReadOnly) : nullptr;
  if (memory) memory->release();
  if (!map || !map->getVirtualAddress()) {
    if (map) map->release();
    IOLog("ZIZHAN_HALL: FAIL tlmm-map finished=1\n");
    thread_terminate(current_thread());
    thread_block(THREAD_CONTINUE_NULL);
    return;
  }

  auto control = reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress());
  auto input = reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress() + 4);
  const uint64_t begin = nowNs();
  const uint64_t debounce_ns = uint64_t(config.debounce_ms) * 1000000ULL;
  State state{};
  unsigned reads = 0, changes = 0, reports = 0;
  bool baseline = false;
  bool prerequisite_failed = false;
  bool pressed = false;
  uint64_t last_press_ms = 0;
  unsigned presses = 0, skips = 0;
  uint64_t outer_refresh_ns = 0;

  while (config.follow || (nowNs() - begin < 120ULL * 1000000000ULL && reads < 24000)) {
    const uint32_t cfg = *control;
    __asm__ volatile("dmb oshld" ::: "memory");
    // Function bits 5:2 must be GPIO and bit 9 must not drive an output.
    if ((cfg & 0x3cu) || (cfg & (1u << 9))) {
      IOLog("ZIZHAN_HALL: SKIP pin-not-gpio-input cfg=0x%x\n", cfg);
      prerequisite_failed = true;
      break;
    }
    const uint32_t raw = *input;
    __asm__ volatile("dmb oshld" ::: "memory");
    const bool high = (raw & 1u) != 0;
    const bool gpio_asserted = config.active_low ? !high : high;
    const int slpi_closed = zizhan_slpi_hinge_closed();
    bool asserted = gpio_asserted || (slpi_closed == 1);
    const uint64_t when = nowNs();
    // zizhan_hall_simulate=<s> (follow mode self-test): closed from s for dur seconds, repeated cycles times.
    if (config.simulate_s) {
      const uint64_t dur = config.simulate_dur_s ? config.simulate_dur_s : 15u;
      const uint64_t cyc = config.simulate_cycles ? config.simulate_cycles : 1u;
      const uint64_t period = dur + 15u;
      const uint64_t t = (when - begin) / 1000000000ULL;
      bool sim = false;
      if (t >= config.simulate_s) {
        const uint64_t rel = t - config.simulate_s;
        sim = (rel / period) < cyc && (rel % period) < dur;
      }
      asserted = sim;
    }
    const int32_t ovr = __atomic_load_n(&gHallOverride, __ATOMIC_ACQUIRE);
    if (ovr == 0 || ovr == 1) {
      asserted = (ovr == 1);
    }
    const auto update = sample(state, asserted, when, debounce_ns);
    ++reads;
    if (update.event == Event::Baseline || update.event == Event::Transition) {
      baseline = true;
      __atomic_store_n(&gLastStableClosed, update.stable ? 1 : 0, __ATOMIC_RELEASE);
      if (config.follow) {
        __atomic_store_n(&gFollowActive, 1u, __ATOMIC_RELEASE);
      }
      if (update.event == Event::Transition) { ++changes; }
      if (reports++ < 64) {
        IOLog("ZIZHAN_HALL: %s raw=0x%x level=%s asserted=%u at_ns=%llu\n",
              update.event == Event::Baseline ? "BASELINE" : "TRANSITION",
              raw, rawName(high), update.stable ? 1u : 0u,
              static_cast<unsigned long long>(when));
      }
      if (config.follow && update.event == Event::Baseline && update.stable && zizhan_outer_fold_show) {
        /* Cold boot with lid already closed: enter Cover Clock immediately instead of waiting 30s. */
        zizhan_outer_fold_show(1);
        outer_refresh_ns = when;
      }
      if (config.follow && update.event == Event::Transition) {
        const int display = zizhan_display_power_state ? zizhan_display_power_state() : -1;
        const bool desktop = &pong_zc_flipped_tag && __atomic_load_n(&pong_zc_flipped_tag, __ATOMIC_ACQUIRE);
        const uint32_t outer_mode = zizhan_outer_fold_mode ? zizhan_outer_fold_mode() : 1u;
        const uint64_t now_ms = when / 1000000ULL;
        const bool direct_desk = zizhan_outer_direct_desktop ? (zizhan_outer_direct_desktop() != 0) : false;
        (void)outer_mode;
        if (desktop && direct_desk) {
          if (update.stable) {
            if (pong_scanout_set_cover_redirect) {
              pong_scanout_set_cover_redirect(1);
            }
            if (zizhan_inner_panel_cover_mute) {
              (void)zizhan_inner_panel_cover_mute(1);
            }
            if (zizhan_outer_fold_show) {
              zizhan_outer_fold_show(1);
              outer_refresh_ns = when;
            }
            IOLog("ZIZHAN_LID: cover-desktop lid=closed display=%d desktop=1 presses=%u skips=%u\n",
                  display, presses, skips);
          } else {
            if (zizhan_outer_fold_show) {
              zizhan_outer_fold_show(0);
              outer_refresh_ns = when;
            }
            if (zizhan_inner_panel_cover_mute) {
              (void)zizhan_inner_panel_cover_mute(0);
            }
            if (pong_scanout_set_cover_redirect) {
              pong_scanout_set_cover_redirect(0);
            }
            const int disp_after = zizhan_display_power_state ? zizhan_display_power_state() : -1;
            const auto action = zizhan_lid::decide(true, false, disp_after, now_ms, pressed, last_press_ms);
            IOLog("ZIZHAN_LID: cover-desktop lid=open action=%s display=%d presses=%u skips=%u\n",
                  zizhan_lid::name(action), disp_after, presses, skips);
            if (action == zizhan_lid::Action::PressWake) {
              pong_touch_post(4u, 0u, 0, 0);
              IOSleep(120);
              pong_touch_post(5u, 0u, 0, 0);
              pressed = true;
              last_press_ms = now_ms;
              ++presses;
            }
          }
        } else {
          if (!update.stable) {
            /* Always unmute the inner OLED and clear cover scanout redirect on unfold, even if
             * unfolded from folded cold-boot Baseline before the first zero-copy desktop frame. */
            if (zizhan_outer_fold_show) {
              zizhan_outer_fold_show(0);
              outer_refresh_ns = when;
            }
            if (zizhan_inner_panel_cover_mute) {
              (void)zizhan_inner_panel_cover_mute(0);
            }
            if (pong_scanout_set_cover_redirect) {
              pong_scanout_set_cover_redirect(0);
            }
          }
          const int eff_display = (!update.stable && zizhan_display_power_state) ? zizhan_display_power_state() : display;
          const auto action = desktop ? zizhan_lid::decide(true, update.stable, eff_display, now_ms, pressed, last_press_ms)
                                      : zizhan_lid::Action::None;
          IOLog("ZIZHAN_LID: %s lid=%s display=%d desktop=%u presses=%u skips=%u\n", zizhan_lid::name(action),
                update.stable ? "closed" : "open", eff_display, desktop ? 1u : 0u, presses, skips);
          if (update.stable && zizhan_outer_fold_show) {
            zizhan_outer_fold_show(1);
            outer_refresh_ns = when;
          }
          if (action == zizhan_lid::Action::PressSleep || action == zizhan_lid::Action::PressWake) {
            pong_touch_post(4u, 0u, 0, 0);   // PongButtonDown, power
            IOSleep(120);
            pong_touch_post(5u, 0u, 0, 0);   // PongButtonUp
            pressed = true;
            last_press_ms = now_ms;
            ++presses;
          } else if (action != zizhan_lid::Action::None) {
            ++skips;
          }
        }
      }
    }
    if (config.follow && zizhan_outer_fold_show && state.has_stable && state.stable && when - outer_refresh_ns >= 30000000000ULL) {
      zizhan_outer_fold_show(1);   // keep the outer clock current while closed
      outer_refresh_ns = when;
    }
    IOSleep(config.follow ? 20 : 5);
  }
  __atomic_store_n(&gFollowActive, 0u, __ATOMIC_RELEASE);

  IOLog("ZIZHAN_HALL: %s baseline=%u transitions=%u reads=%u readonly=1 fold_qualified=0 finished=1\n",
        prerequisite_failed ? "SKIP" : baseline ? "PASS observer" : "FAIL observer", baseline ? 1u : 0u,
        changes, reads);
  map->release();
  thread_terminate(current_thread());
  thread_block(THREAD_CONTINUE_NULL);
}

static void start(IOService *platform) {
  uint32_t mode = 0;
  if (!zizhan_daily::arg("zizhan_hall_observe", &mode, zizhan_daily::kHallObserve) || !mode) return;
  if (mode != 1 && mode != 2) {
    IOLog("ZIZHAN_HALL: SKIP unsupported-mode finished=1\n");
    return;
  }

  Inputs config{};
  if (!inputs(platform, config)) {
    IOLog("ZIZHAN_HALL: SKIP invalid-or-missing-board-inputs finished=1\n");
    return;
  }
  thread_t thread = THREAD_NULL;
  auto *copy = IONew(Inputs, 1);
  if (!copy) {
    IOLog("ZIZHAN_HALL: FAIL input-allocation finished=1\n");
    return;
  }
  config.follow = mode == 2 ? 1u : 0u;
  uint32_t simulate = 0;
  if (config.follow && PE_parse_boot_argn("zizhan_hall_simulate", &simulate, sizeof(simulate)) && simulate >= 30 && simulate <= 600) {
    config.simulate_s = simulate;
    uint32_t dur = 15;
    if (!PE_parse_boot_argn("zizhan_hall_simulate_dur", &dur, sizeof(dur)) || dur < 10 || dur > 120) {
      dur = 15;
    }
    config.simulate_dur_s = dur;
    uint32_t cyc = 1;
    if (!PE_parse_boot_argn("zizhan_hall_simulate_cycles", &cyc, sizeof(cyc)) || cyc < 1 || cyc > 6) {
      cyc = 1;
    }
    config.simulate_cycles = cyc;
    IOLog("ZIZHAN_HALL: SIMULATE closed at %u s for %u s x %u cycle(s) (sensor ignored)\n", simulate, dur, cyc);
  }
  *copy = config;
  if (kernel_thread_start(worker, copy, &thread) != KERN_SUCCESS) {
    IODelete(copy, Inputs, 1);
    IOLog("ZIZHAN_HALL: FAIL worker-start finished=1\n");
    return;
  }
  thread_deallocate(thread);
}
} // namespace zizhan_hall

extern "C" void zizhan_hall_set_override(int32_t mode) {
  if (mode < -1 || mode > 1) { mode = -1; }
  __atomic_store_n(&zizhan_hall::gHallOverride, mode, __ATOMIC_RELEASE);
}

extern "C" void zizhan_hall_get_state(int32_t *closed_out, int32_t *override_out) {
  if (closed_out) { *closed_out = __atomic_load_n(&zizhan_hall::gLastStableClosed, __ATOMIC_ACQUIRE); }
  if (override_out) { *override_out = __atomic_load_n(&zizhan_hall::gHallOverride, __ATOMIC_ACQUIRE); }
}

extern "C" int zizhan_hall_follow_active(void) {
  return __atomic_load_n(&zizhan_hall::gFollowActive, __ATOMIC_ACQUIRE) ? 1 : 0;
}
