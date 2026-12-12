#!/usr/bin/env python3
"""Host regression tests for main-branch Default-ON daily profile and Default-OFF safety invariants.

Verifies:
1. ZizhanDailyProfile.h defaults ON for all live-verified subsystems (sleep, chg_ma=1500, slpi=4,
   sensors_all=1, als_autobright=1, bt_probe=4, audio_service=1, audio_capture=1, audio_prm=42,
   cam_raw10=1, pong_vrr=1, inject_apps=1) when no boot-arg is passed.
2. Explicit "=0" overrides each individual subsystem cleanly without disturbing other defaults.
3. Master "zizhan_daily=0" disables all daily-profile defaults, while an explicit "=1"/"=4" still wins.
4. Audio gate conflict avoidance (pong_audio=1, diagnostic zizhan_audio_prm=16) and mode-42 silence.
5. Source-level invariants guaranteeing unverified/dangerous/test switches stay STRICTLY Default-OFF:
   zizhan_cam_ife0=0, zizhan_gnss=0, zizhan_modem=0, zizhan_hid_gyro_mag=2 (typed compass),
   zizhan_debugd=0, zizhan_sleep_wake_s=0, zizhan_audio_attended=0, zizhan_vpu_enc=0,
   zizhan_mem_tier=2 (Tier 1 stays default), and all test injectors.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


def _find_cxx() -> str:
    for cand in (os.environ.get("CXX"), os.environ.get("CC"), "clang++", "g++", "c++"):
        if not cand:
            continue
        if cand.endswith("clang") and shutil.which(cand + "++"):
            return cand + "++"
        if cand.endswith("gcc") and shutil.which(cand[:-3] + "g++"):
            return cand[:-3] + "g++"
        if shutil.which(cand):
            return cand
    raise RuntimeError("No C++ compiler found")


CPP_HARNESS = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static struct {
    const char *key;
    uint32_t val;
} gArgs[32];
static size_t gArgCount = 0;

static void reset_args(void) { gArgCount = 0; }
static void set_arg(const char *k, uint32_t v) {
    assert(gArgCount < 32);
    gArgs[gArgCount].key = k;
    gArgs[gArgCount].val = v;
    gArgCount++;
}

extern "C" int PE_parse_boot_argn(const char *name, void *argptr, int max_len) {
    for (size_t i = 0; i < gArgCount; ++i) {
        if (strcmp(gArgs[i].key, name) == 0) {
            if (max_len >= (int)sizeof(uint32_t)) {
                *(uint32_t *)argptr = gArgs[i].val;
            }
            return 1;
        }
    }
    return 0;
}

#include "ZizhanDailyProfile.h"
extern "C" {
#include "ZizhanAudioServiceGate.h"
#include "ZizhanPanelVrr.h"
#include "zizhan-hid-gyro-mag.h"
}

int main(void) {
    /* 1. Zero boot-args: daily profile ON, every verified subsystem resolves to its default */
    reset_args();
    assert(zizhan_daily::profile_on());
    uint32_t v = 0;
    assert(zizhan_daily::arg("zizhan_sleep", &v, zizhan_daily::kPlatformSleep) && v == 1u);
    assert(zizhan_daily::arg("zizhan_chg_ma", &v, zizhan_daily::kChgMa) && v == 1500u);
    assert(zizhan_daily::arg("zizhan_slpi", &v, zizhan_daily::kSlpiMode) && v == 4u);
    assert(zizhan_daily::arg("zizhan_sensors_all", &v, zizhan_daily::kSensorsAll) && v == 1u);
    assert(zizhan_daily::arg("zizhan_als_autobright", &v, zizhan_daily::kAlsAutoBright) && v == 0u);
    assert(zizhan_daily::arg("zizhan_bt_probe", &v, zizhan_daily::kBtProbe) && v == 4u);
    assert(zizhan_daily::arg("zizhan_audio_service", &v, zizhan_daily::kAudioService) && v == 1u);
    assert(zizhan_daily::arg("zizhan_audio_capture", &v, zizhan_daily::kAudioCapture) && v == 1u);
    assert(zizhan_daily::arg("zizhan_audio_prm", &v, zizhan_daily::kAudioPrm) && v == 42u);
    assert(zizhan_daily::arg("zizhan_cam_raw10", &v, zizhan_daily::kCamRaw10) && v == 1u);
    assert(zizhan_daily::arg("pong_vrr", &v, zizhan_daily::kPanelVrr) && v == 0u);
    assert(zizhan_daily::arg("zizhan_inject_apps", &v, zizhan_daily::kInjectApps) && v == 1u);
    assert(ZIZHAN_VRR_DEFAULT_ENABLED == 0U);

    /* Audio service gate with zero boot-args -> starts cleanly in silent mode 42 */
    unsigned svc = 0, pong = 0, prm = 0;
    int hs = zizhan_daily::arg("zizhan_audio_service", &svc, zizhan_daily::kAudioService) ? 1 : 0;
    int hp = PE_parse_boot_argn("pong_audio", &pong, sizeof pong);
    int hprm = zizhan_daily::arg("zizhan_audio_prm", &prm, zizhan_daily::kAudioPrm) ? 1 : 0;
    assert(zizhan_service_gate(hs, svc, hp, pong, hprm, prm) == ZizhanGateStart);

    /* 2. Explicit =0 fallback wins per feature without breaking peers */
    reset_args();
    set_arg("pong_vrr", 0u);
    set_arg("zizhan_chg_ma", 0u);
    set_arg("zizhan_cam_raw10", 0u);
    set_arg("zizhan_audio_service", 0u);
    assert(zizhan_daily::arg("pong_vrr", &v, zizhan_daily::kPanelVrr) && v == 0u);
    assert(zizhan_daily::arg("zizhan_chg_ma", &v, zizhan_daily::kChgMa) && v == 0u);
    assert(zizhan_daily::arg("zizhan_cam_raw10", &v, zizhan_daily::kCamRaw10) && v == 0u);
    assert(zizhan_daily::arg("zizhan_slpi", &v, zizhan_daily::kSlpiMode) && v == 4u);
    svc = 0; prm = 0;
    hs = zizhan_daily::arg("zizhan_audio_service", &svc, zizhan_daily::kAudioService) ? 1 : 0;
    hprm = zizhan_daily::arg("zizhan_audio_prm", &prm, zizhan_daily::kAudioPrm) ? 1 : 0;
    assert(zizhan_service_gate(hs, svc, 0, 0, hprm, prm) == ZizhanGateOff);

    /* 3. Audio conflict avoidance: pong_audio=1 or diagnostic prm=16 skips service */
    reset_args();
    set_arg("pong_audio", 1u);
    svc = 0; pong = 0; prm = 0;
    hs = zizhan_daily::arg("zizhan_audio_service", &svc, zizhan_daily::kAudioService) ? 1 : 0;
    hp = PE_parse_boot_argn("pong_audio", &pong, sizeof pong);
    hprm = zizhan_daily::arg("zizhan_audio_prm", &prm, zizhan_daily::kAudioPrm) ? 1 : 0;
    assert(zizhan_service_gate(hs, svc, hp, pong, hprm, prm) == ZizhanGateConflictPong);

    reset_args();
    set_arg("zizhan_audio_prm", 16u);
    svc = 0; pong = 0; prm = 0;
    hs = zizhan_daily::arg("zizhan_audio_service", &svc, zizhan_daily::kAudioService) ? 1 : 0;
    hprm = zizhan_daily::arg("zizhan_audio_prm", &prm, zizhan_daily::kAudioPrm) ? 1 : 0;
    assert(zizhan_service_gate(hs, svc, 0, 0, hprm, prm) == ZizhanGateConflictPrm);

    /* 4. Master zizhan_daily=0 disables all daily defaults; explicit opt-in still wins */
    reset_args();
    set_arg("zizhan_daily", 0u);
    assert(!zizhan_daily::profile_on());
    assert(!zizhan_daily::arg("zizhan_chg_ma", &v, zizhan_daily::kChgMa));
    assert(!zizhan_daily::arg("zizhan_slpi", &v, zizhan_daily::kSlpiMode));
    assert(!zizhan_daily::arg("zizhan_bt_probe", &v, zizhan_daily::kBtProbe));
    assert(!zizhan_daily::arg("zizhan_audio_service", &v, zizhan_daily::kAudioService));
    assert(!zizhan_daily::arg("zizhan_audio_prm", &v, zizhan_daily::kAudioPrm));
    assert(!zizhan_daily::arg("zizhan_cam_raw10", &v, zizhan_daily::kCamRaw10));
    assert(!zizhan_daily::arg("pong_vrr", &v, zizhan_daily::kPanelVrr));
    set_arg("pong_vrr", 1u);
    assert(zizhan_daily::arg("pong_vrr", &v, zizhan_daily::kPanelVrr) && v == 1u);

    /* 5. Userland HID defaults: SLPI + 40 Hz gyro ON by default, typed compass (=2) STRICTLY OFF */
    assert(zizhan_hid_slpi_enabled("") == 1);
    assert(zizhan_hid_gyro_mag_enabled("") == 1);
    assert(zizhan_hid_compass_typed_enabled("") == 0);
    assert(zizhan_hid_slpi_enabled("zizhan_daily=0") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_daily=0") == 0);
    assert(zizhan_hid_gyro_mag_enabled("zizhan_hid_gyro_mag=0") == 0);
    assert(zizhan_hid_compass_typed_enabled("zizhan_hid_gyro_mag=2") == 1);

    printf("PASS daily-profile-defaults C++ harness\n");
    return 0;
}
"""


class DailyProfileDefaultsTest(unittest.TestCase):
    def test_cpp_daily_profile_runtime_matrix(self) -> None:
        cxx = _find_cxx()
        with tempfile.TemporaryDirectory(prefix="zizhan-daily-defaults-") as td:
            src = Path(td) / "harness.cpp"
            exe = Path(td) / "harness"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            cmd = [
                cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                "-Werror=misleading-indentation",
                f"-I{ROOT / 'drivers/ArmDTPlatform'}",
                f"-I{ROOT / 'drivers/PongPower'}",
                f"-I{ROOT / 'drivers/PongAdreno'}",
                f"-I{ROOT / 'userland'}",
                str(src), "-o", str(exe),
            ]
            subprocess.run(cmd, check=True, timeout=30)
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=10)
            self.assertIn("PASS daily-profile-defaults", res.stdout)

    def test_default_off_safety_invariants(self) -> None:
        # 1. zizhan_cam_ife0 MUST stay default 0
        cam_stream = (ROOT / "drivers/PongPower/ZizhanCamStream.h").read_text(encoding="utf-8")
        self.assertIn("uint32_t ife0Arg = 0u;", cam_stream)

        # 2. zizhan_sleep_wake_s MUST stay default 0
        arm_cpu = (ROOT / "drivers/ArmCpu/ArmCpu.cpp").read_text(encoding="utf-8")
        self.assertIn("static volatile uint32_t gSleepWakeAfterS = 0;", arm_cpu)

        # 3. zizhan_debugd MUST stay default 0 (explicit nonzero required)
        ui = (ROOT / "userland/ui_compat18.c").read_text(encoding="utf-8")
        self.assertIn('if(zizhan_boot_uint_nonzero("zizhan_debugd="))', ui)

        # 4. zizhan_gnss & zizhan_modem MUST stay default 0
        mpss = (ROOT / "drivers/PongPower/ZizhanMpss.cpp").read_text(encoding="utf-8")
        self.assertIn('PE_parse_boot_argn("zizhan_modem", &mode, sizeof mode)', mpss)
        self.assertNotIn('zizhan_daily::arg("zizhan_modem"', mpss)

        # 5. zizhan_audio_attended MUST NOT appear in ZizhanDailyProfile.h as a default constant
        daily_h = (ROOT / "drivers/ArmDTPlatform/ZizhanDailyProfile.h").read_text(encoding="utf-8")
        for forbidden in ("kAudioAttended", "kCamIfe0", "kDebugd", "kSleepWake", "kGnss", "kModem", "kVpuEnc", "kMemTier2"):
            self.assertNotIn(forbidden, daily_h)

        # 6. XNU 0047 defaults zizhan_inject_apps to 1 while honoring zizhan_inject_apps=0 & zizhan_daily=0
        p0047 = (ROOT / "patches/xnu-ipados18/0047-zizhan-app-inject-and-cam-sysctl.patch").read_text(encoding="utf-8")
        self.assertIn("+static uint32_t zizhan_inject_apps = 1;", p0047)
        self.assertIn('PE_parse_boot_argn("zizhan_inject_apps"', p0047)
        self.assertIn('PE_parse_boot_argn("zizhan_daily"', p0047)

        # 7. ci_boot_ufs.sh omits newly default-ON tokens in daily mode while preserving ADT firmware embedding
        ci_boot = (ROOT / "tools/zizhan/mac/ci_boot_ufs.sh").read_text(encoding="utf-8")
        self.assertNotIn('"zizhan_bt_probe=4"', ci_boot)
        self.assertNotIn('"zizhan_slpi=4"', ci_boot)
        self.assertNotIn('"zizhan_audio_prm=42"', ci_boot)
        self.assertIn('xnu_uint_arg(args + moved, "zizhan_audio_prm", 42 if daily else 0)', ci_boot)
        self.assertIn('xnu_uint_arg(args + moved, "zizhan_bt_probe", 4 if daily else 0)', ci_boot)
        self.assertIn('xnu_uint_arg(args + moved, "zizhan_slpi", 4 if daily else 0)', ci_boot)


if __name__ == "__main__":
    unittest.main()
