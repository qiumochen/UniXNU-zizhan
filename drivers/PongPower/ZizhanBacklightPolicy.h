/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* OBS-01 / OBS-02 / OBS-07: Pure C++ backlight wake/save/clamp policy for PongBacklight.
 *
 * Root cause fixed (2026-12-12 attended log klog-wake-gray-stripes.txt L9321/L9334/L11563):
 * 1. CoreBrightness fades DBV 1442 -> ... -> 4 -> 0 milliseconds before display power-off.
 *    Recording every returned > 0 unconditionally overwrote lastNonZeroLevel with 4 (0.2%,
 *    pitch-black OLED), so readLevelForPower() saved 4, wake restored DBV=4, and a 2.5 s
 *    wakeClamp blocked CoreBrightness's real restore ("suppressed post-wake burst 1442 -> 4").
 * 2. Calling setLevelForPower() from opt-in kernel als-autobright also re-armed wakeClamp
 *    for 2.5 s on every lux update, fighting CoreBrightness and causing brightness flicker.
 *
 * Host-tested in tools/zizhan/tests/display-vrr-outer-audit.cpp.
 */
#ifndef ZIZHAN_BACKLIGHT_POLICY_H
#define ZIZHAN_BACKLIGHT_POLICY_H

#include <stdint.h>

namespace zizhan_backlight {

constexpr uint32_t kMinSavedLevel = 48u;       /* ~2.3%: above sleep fade-out tails (4..32) */
constexpr uint32_t kFallbackSavedLevel = 307u; /* ~15%: matches boot handoff brightness */
constexpr uint64_t kWakeClampWindowNs = 1200000000ULL; /* 1.2 s post-wake anti-burst guard */

/* Record lastNonZeroLevel only when the panel settled at (or is targeting) a genuine visible
 * brightness level, never during CoreBrightness's sleep fade-to-zero tail. */
static inline bool should_record_saved_level(uint32_t returned, uint32_t goal)
{
    return returned >= kMinSavedLevel && goal >= kMinSavedLevel;
}

/* Resolve the DBV to save before display power-off so wake always lights visibly. */
static inline uint32_t resolve_power_saved_level(uint32_t current, uint32_t last_non_zero)
{
    if (current >= kMinSavedLevel) {
        return current;
    }
    if (last_non_zero >= kMinSavedLevel) {
        return last_non_zero;
    }
    return kFallbackSavedLevel;
}

/* Arm post-wake anti-burst clamp ONLY on genuine display power-on restores at visible DBV,
 * never for sub-threshold levels (like 4) and never for non-wake callers (e.g. ALS). */
static inline bool should_arm_wake_clamp(uint32_t target, bool from_power_wake)
{
    return from_power_wake && target >= kMinSavedLevel;
}

}  // namespace zizhan_backlight

#endif /* ZIZHAN_BACKLIGHT_POLICY_H */
