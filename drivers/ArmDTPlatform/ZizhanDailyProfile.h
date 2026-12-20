// Daily profile: features that passed unattended device rounds default ON when their boot arg is absent.
// An explicit boot arg always wins; zizhan_daily=0 restores the old all-off defaults.
// Test injectors (zizhan_power_inject, zizhan_hall_simulate, zizhan_cam_probe, zizhan_sleep_wake_s) and
// unattended-unsafe / unverified modes (zizhan_cam_ife0, zizhan_gnss, zizhan_modem, zizhan_debugd,
// zizhan_audio_attended, zizhan_vpu_enc, zizhan_hid_gyro_mag=2) are NEVER part of this profile.
// The includer must declare PE_parse_boot_argn (pexpert/pexpert.h in the kernel, a fake in host tests).
#pragma once
#include <stdint.h>

namespace zizhan_daily {
// Values used when the profile is on and the feature's own boot arg is absent.
constexpr uint32_t kThermalMode = 2, kThermalCpuC = 90, kThermalGpuC = 85;
constexpr uint32_t kDisplayPower = 1, kPowerObserve = 1, kHallObserve = 2, kOuterFold = 1, kOuterTouch = 1, kOuterPower = 1;
// POWER-04 (power-6/7): CPU 2..7 offline while the display is off; needs processor_exit (on by default with patch 0028).
// POWER-02/08 (sleep-ab-batt-2 / tier2-verify-4 / DU-80 60m soak): screen-off platform sleep + APSS DRV2 standby BW votes.
constexpr uint32_t kCpuOffline = 1, kPlatformSleep = 1, kStandbyBw = 3;
// Verified daily-use subsystem defaults (main promotion, 2026-12-12; OBS-02/07 adjusted):
// - Battery FCC charge limit 1500 mA (15+ waves + DU-80 60m soak 100%/4385mV)
// - SLPI PAS 12 40 Hz 7-sensor stream + CoreMotion gyro (DU-150); kernel als-autobright stays 0
//   so native iPadOS CoreBrightness smoothly consumes SLPI HID ALS without dual-engine flicker
// - Bluetooth QCA6490 3 Mbps IBS backoff (mode 4; skips cleanly if BT fw absent or pong_wifi=0)
// - Audio service + capture ring + PRM mode 42 (natively silent audio_output=0 unless zizhan_audio_attended=1)
// - Camera RAW10 stream (OV13B10 + IMX596 + Metal SoftISP v2; zizhan_cam_ife0 stays 0)
// - Steady 120 Hz panel (OBS-02/07: pong_vrr stays 0 by default until L18 OLED 60/120 Hz gamma
//   calibration tables eliminate white-point tint shifts; pong_vrr=1 remains opt-in)
// - App compatibility injection (100/100 installed, 90+ visual render PASS, fullsmoke 9/9, gfxprobe 6/6)
constexpr uint32_t kChgMa = 1500;
constexpr uint32_t kSlpiMode = 4, kSensorsAll = 1, kAlsAutoBright = 0;
constexpr uint32_t kBtProbe = 4;
constexpr uint32_t kAudioService = 1, kAudioCapture = 1, kAudioPrm = 42;
constexpr uint32_t kCamRaw10 = 1;
constexpr uint32_t kPanelVrr = 0;
constexpr uint32_t kInjectApps = 1;

static inline bool profile_on(void) {
  uint32_t value = 1;
  if (PE_parse_boot_argn("zizhan_daily", &value, sizeof value)) {
    return value != 0;
  }
  return true;
}

// Returns true when *out holds a value: either the explicit boot arg or the daily default.
static inline bool arg(const char *name, uint32_t *out, uint32_t daily_value) {
  if (!name || !out) {
    return false;
  }
  if (PE_parse_boot_argn(name, out, sizeof *out)) {
    return true;
  }
  if (profile_on()) {
    *out = daily_value;
    return true;
  }
  return false;
}
}  // namespace zizhan_daily
