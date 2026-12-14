/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* POWER-05 (docs/progress/2026-11-20-round3.md), both default off.
 *
 * zizhan_rpmh_dump=1: read-only dump of the APSS RSC DRV2 TCS command slots (SLEEP 0..2, ACTIVE 3..4, WAKE 5..6 on SM8475, see
 * PongRpmh.cpp) with each address named from the command database, once at start and at every standby transition. The SLEEP/WAKE
 * slots keep what the boot firmware programmed; the ACTIVE slots show only the latest request.
 *
 * zizhan_standby_cx=<RPMh level> (for example 256 = NOM): the Wi-Fi bring-up (PongWifiPlatform.cpp supplies()) keeps this DRV's
 * cx.lvl and mx.lvl votes at their highest level so that no inherited consumer is starved. While the display has been off for 3 s,
 * lower CX and then MX to the first level >= the request; when it comes back on, raise MX and then CX to the highest level again.
 * The GPU votes through its own GMU DRV, the ADSP votes lcx/lmx and the display mmcx, so none of them is changed here. Every
 * transition is logged with its result.
 *
 * zizhan_standby_bw=<bits> (daily default kStandbyBw = 3; zizhan_standby_bw=0 or zizhan_daily=0 disables): while the display is
 * off, bit0 lowers the boot firmware's MM0, SN2 and SN7 bus votes on this DRV (read back from TCS0 at start) to the smallest
 * non-zero vote and restores wake values when the display comes back; bit1 lowers MC0 and SH0 (DDR) the same way and restores
 * nominal cmd-db wake votes when it comes back. A non-zero vote keeps every NoC clocked; nothing is ever voted to zero. bit2
 * alternates within one display-off period, 120 s each: unchanged (control), lowered, unchanged, ... so one boot carries its own
 * control phases (zlog.py prints system power per phase). */
#include <IOKit/IOLib.h>
#include <IOKit/IODeviceMemory.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <pexpert/pexpert.h>
#include <string.h>
#include "QcomRpmh.h"
#include "../ArmDTPlatform/ZizhanDailyProfile.h"
#include "../ArmDTPlatform/ZizhanSleepPlan.h"

extern "C" bool pong_rpmh_vote(uint32_t address, uint32_t value);
extern "C" int zizhan_display_power_state(void);

namespace {
constexpr uint64_t kCmdDb = 0x80860000, kCmdDbSize = 0x20000, kRsc = 0x17a20000, kRscSize = 0x10000;
constexpr unsigned kTcsBase = 0xd00, kTcsStride = 0x2a0, kCmdStride = 20, kTcsCount = 7;
IOLock *gStandbyLock;
bool gReady, gCxLow, gCxRailLow, gMxRailLow;
ZizhanRpmhSleepState gSleepState;
uint32_t gWakeGen;
uint8_t *gDb;
QcomRpmhResource gCx, gMx;
uint32_t gTarget, gDump, gBw, gBwSec = 120, gSleepCx = 32;
struct Bus { const char *name; uint32_t addr, boot, wake, unit; uint16_t width; bool have, is_low; };
Bus gBus[5] = {
    {"MM0", 0, 0, 0, 0, 32, false, false},
    {"SN2", 0, 0, 0, 0, 16, false, false},
    {"SN7", 0, 0, 0, 0, 16, false, false},
    {"MC0", 0, 0, 0, 0, 4, false, false},
    {"SH0", 0, 0, 0, 0, 16, false, false},
};
constexpr uint32_t kBcmCommit = 1u << 30, kBcmValid = 1u << 29;
constexpr uint32_t kBcmMin = kBcmCommit | kBcmValid | (1u << 14) | 1u, kBcmMax = kBcmCommit | kBcmValid | (0x3fffu << 14) | 0x3fffu;

uint16_t u16(const uint8_t *v) { return uint16_t(v[0] | (v[1] << 8)); }
uint32_t u32(const uint8_t *v) { return uint32_t(v[0]) | (uint32_t(v[1]) << 8) | (uint32_t(v[2]) << 16) | (uint32_t(v[3]) << 24); }

bool readDb() {
  if (!gDb) {
    gDb = static_cast<uint8_t *>(IOMallocData(kCmdDbSize));
  }
  auto memory = gDb ? IODeviceMemory::withRange(kCmdDb, kCmdDbSize) : nullptr;
  auto map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache | kIOMapReadOnly) : nullptr;
  if (memory) { memory->release(); }
  if (!map) {
    if (gDb) {
      IOFreeData(gDb, kCmdDbSize);
      gDb = nullptr;
    }
    return false;
  }
  auto words = reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress());
  for (size_t i = 0; i < kCmdDbSize / 4; ++i) {
    const uint32_t w = words[i];
    memcpy(gDb + 4 * i, &w, 4);
  }
  map->release();
  return true;   // qcom_cmd_db_find checks the header (magic at offset 4, after the version)
}

// The command database entry whose address is addr (the same header/entry layout PongWifiPlatform.cpp bcmVote parses).
void nameOf(uint32_t addr, char out[9]) {
  memcpy(out, "?", 2);
  for (unsigned slave = 0; slave < 8; ++slave) {
    const uint8_t *h = gDb + 8 + slave * 16;
    if (!u16(h)) { break; }
    const size_t heads = 144 + u16(h + 2), count = u16(h + 6);
    if (heads > kCmdDbSize || count > (kCmdDbSize - heads) / 24) { return; }
    for (size_t i = 0; i < count; ++i) {
      const uint8_t *e = gDb + heads + 24 * i;
      if (u32(e + 16) == addr) { memcpy(out, e, 8); out[8] = 0; return; }
    }
  }
}

void dump(const char *when) {
  auto memory = IODeviceMemory::withRange(kRsc, kRscSize);
  auto map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache | kIOMapReadOnly) : nullptr;
  if (memory) { memory->release(); }
  if (!map) { IOLog("ZIZHAN_RPMH_DUMP: %s FAIL map\n", when); return; }
  auto v = reinterpret_cast<volatile uint8_t *>(map->getVirtualAddress());
  auto r = [&](unsigned o) { const uint32_t x = *reinterpret_cast<volatile uint32_t *>(v + o); __asm__ volatile("dmb oshld" ::: "memory"); return x; };
  const unsigned caps = r(0xc), ncpt = (caps >> 27) & 31;
  for (unsigned t = 0; t < kTcsCount; ++t) {
    const unsigned b = kTcsBase + t * kTcsStride, enable = r(b + 0x1c);
    for (unsigned i = 0; i < ncpt && i < 16; ++i) {
      const uint32_t addr = r(b + 0x34 + kCmdStride * i), data = r(b + 0x38 + kCmdStride * i);
      if (!addr && !data) { continue; }
      char name[9];
      nameOf(addr, name);
      IOLog("ZIZHAN_RPMH_DUMP: %s tcs %u cmd %u en %u addr %05x %s data %08x\n", when, t, i, (enable >> i) & 1, addr, name, data);
    }
  }
  map->release();
}

uint32_t addrOf(const char *want, uint32_t *unit_out, uint16_t *width_out) {
  for (unsigned slave = 0; slave < 8; ++slave) {
    const uint8_t *h = gDb + 8 + slave * 16;
    if (!u16(h)) { break; }
    const size_t heads = 144 + u16(h + 2), data = 144 + u16(h + 4), count = u16(h + 6);
    if (heads > kCmdDbSize || count > (kCmdDbSize - heads) / 24) { return 0; }
    for (size_t i = 0; i < count; ++i) {
      const uint8_t *e = gDb + heads + 24 * i;
      if (!strncmp(reinterpret_cast<const char *>(e), want, 8)) {
        const size_t aux = data + u16(e + 22), len = u16(e + 20);
        if (len >= 8 && aux <= kCmdDbSize && len <= kCmdDbSize - aux) {
          if (unit_out) { *unit_out = u32(gDb + aux); }
          if (width_out && u16(gDb + aux + 4)) { *width_out = u16(gDb + aux + 4); }
        }
        return u32(e + 16);
      }
    }
  }
  return 0;
}

uint32_t nominalBcmVote(uint32_t unit, uint16_t width) {
  if (!unit || !width) { return kBcmMax; }
  /* ~3.2 GB/s peak, ~0.8 GB/s avg floor on wake when TCS0 had no explicit boot slot (MC0/SH0). */
  const uint64_t peak_bps = 3200ull * 1000000ull;
  uint64_t ib = (peak_bps / width) / unit;
  if (ib < 1ull) { ib = 1ull; }
  if (ib > 0x3fffull) { ib = 0x3fffull; }
  uint64_t ab = ib / 4ull;
  if (ab < 1ull) { ab = 1ull; }
  return kBcmCommit | kBcmValid | (uint32_t(ab) << 14) | uint32_t(ib);
}

uint32_t pcieBcmVote(uint32_t unit, uint16_t width) {
  if (!unit || !width) { return kBcmMax; }
  const uint64_t scaled = (2000000ull * width + 15ull) / 16ull;
  uint64_t x = (scaled * 1000ull + unit - 1ull) / unit;
  if (x < 1ull) { x = 1ull; }
  if (x > 0x3fffull) { x = 0x3fffull; }
  return kBcmCommit | kBcmValid | (uint32_t(x) << 14) | uint32_t(x);
}

// The last value each bus resource got in TCS0's retained batch (commands run in order, so a later one wins).
void learnBus() {
  auto memory = IODeviceMemory::withRange(kRsc, kRscSize);
  auto map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache | kIOMapReadOnly) : nullptr;
  if (memory) { memory->release(); }
  if (!map) { return; }
  auto v = reinterpret_cast<volatile uint8_t *>(map->getVirtualAddress());
  auto r = [&](unsigned o) { const uint32_t x = *reinterpret_cast<volatile uint32_t *>(v + o); __asm__ volatile("dmb oshld" ::: "memory"); return x; };
  for (auto &b : gBus) { b.addr = addrOf(b.name, &b.unit, &b.width); }
  for (unsigned i = 0; i < 16; ++i) {
    const uint32_t addr = r(kTcsBase + 0x34 + kCmdStride * i), data = r(kTcsBase + 0x38 + kCmdStride * i);
    for (auto &b : gBus) {
      if (b.addr && addr == b.addr) { b.boot = data; b.have = true; }
    }
  }
  map->release();
  for (auto &b : gBus) {
    const bool isSn7 = !strncmp(b.name, "SN7", 3);
    b.wake = (b.have && b.boot) ? (b.boot | kBcmCommit)
                                : (isSn7 ? pcieBcmVote(b.unit, b.width) : nominalBcmVote(b.unit, b.width));
    IOLog("ZIZHAN_STANDBY_BW: %s addr %05x unit %u width %u boot %s %08x wake %08x\n",
          b.name, b.addr, b.unit, b.width, b.have ? "value" : "unknown", b.boot, b.wake);
  }
}

void applyBusMask(unsigned low_bits, const char *reason) {
  char res[224] = "";
  unsigned k = 0;
  for (unsigned i = 0; i < 5; ++i) {
    Bus &b = gBus[i];
    const bool dyn = i >= 2;
    const unsigned bit = (i >= 3) ? 2u : 1u;
    if (!b.addr) { continue; }
    if (!dyn && !b.have) { continue; }
    const bool want_low = (low_bits & bit) != 0;
    if (want_low == b.is_low) { continue; }
    const uint32_t value = want_low ? kBcmMin : b.wake;
    const bool ok = pong_rpmh_vote(b.addr, value);
    if (ok) { b.is_low = want_low; }
    if (k + 1u < sizeof(res)) {
      k = zizhan_snprintf_advance(k, unsigned(sizeof(res)),
                                  snprintf(res + k, sizeof(res) - k, " %s=%08x:%d", b.name, value, ok ? 1 : 0));
    }
  }
  IOLog("ZIZHAN_STANDBY_BW: %s ->%s\n", reason, k ? res : " nothing");
}

uint64_t us() { uint64_t ns = 0; absolutetime_to_nanoseconds(mach_absolute_time(), &ns); return ns / 1000; }

bool anyBusLow() {
  return gBus[0].is_low || gBus[1].is_low || gBus[2].is_low || gBus[3].is_low || gBus[4].is_low;
}

void applyTarget(bool low, uint32_t targetLevel) {
  uint32_t cx = 0, mx = 0;
  const uint32_t level = low ? targetLevel : 0xffffffffu;
  const bool found = !qcom_rpmh_level_index(&gCx, level, &cx) && !qcom_rpmh_level_index(&gMx, level, &mx);
  const uint64_t t0 = us();
  bool ok = found;
  if (ok && low) {
    const bool cxOk = pong_rpmh_vote(gCx.address, cx);
    if (cxOk) { gCxRailLow = true; }
    const bool mxOk = cxOk ? pong_rpmh_vote(gMx.address, mx) : false;
    if (mxOk) { gMxRailLow = true; }
    ok = cxOk && mxOk;
  }
  if (ok && !low) {
    const bool mxOk = pong_rpmh_vote(gMx.address, mx);
    if (mxOk) { gMxRailLow = false; }
    const bool cxOk = mxOk ? pong_rpmh_vote(gCx.address, cx) : false;
    if (cxOk) { gCxRailLow = false; }
    ok = mxOk && cxOk;
  }
  gCxLow = gCxRailLow || gMxRailLow;
  IOLog("ZIZHAN_STANDBY_RPMH: display %s -> cx idx %u level %u, mx idx %u level %u, ok=%d in %llu us\n", low ? "off" : "on",
        cx, unsigned(gCx.levels[cx]), mx, unsigned(gMx.levels[mx]), ok ? 1 : 0, (unsigned long long)(us() - t0));
  if (gDump) { dump(low ? "standby" : "resume"); }
}

void apply(bool low) {
  applyTarget(low, gTarget);
}

bool ensureReady() {
  if (gReady) { return true; }
  if (!readDb() || qcom_cmd_db_find(gDb, kCmdDbSize, "cx.lvl", &gCx) || qcom_cmd_db_find(gDb, kCmdDbSize, "mx.lvl", &gMx) ||
      !gCx.level_count || !gMx.level_count) {
    if (gDb) {
      IOFreeData(gDb, kCmdDbSize);
      gDb = nullptr;
    }
    return false;
  }
  learnBus();
  gReady = true;
  return true;
}

void worker(void *, wait_result_t) {
  thread_set_thread_name(current_thread(), "zizhan_standby");
  IOSleep(30000);   // the device log (a 2 MiB console ring) loses early boot; start and report once boot is over
  if (gStandbyLock) { IOLockLock(gStandbyLock); }
  const bool ok = ensureReady();
  if (gStandbyLock) { IOLockUnlock(gStandbyLock); }
  if (!ok) {
    IOLog("ZIZHAN_STANDBY_RPMH: FAIL command database\n");
    return;
  }
  char cx[128] = "", mx[128] = "";
  for (unsigned i = 0, k = 0; i < gCx.level_count && k + 1u < sizeof(cx); ++i) {
    k = zizhan_snprintf_advance(k, unsigned(sizeof(cx)),
                                snprintf(cx + k, sizeof(cx) - k, " %u", unsigned(gCx.levels[i])));
  }
  for (unsigned i = 0, k = 0; i < gMx.level_count && k + 1u < sizeof(mx); ++i) {
    k = zizhan_snprintf_advance(k, unsigned(sizeof(mx)),
                                snprintf(mx + k, sizeof(mx) - k, " %u", unsigned(gMx.levels[i])));
  }
  IOLog("ZIZHAN_STANDBY_RPMH: RUNNING target=%u bw=%u bw_s=%u cx %05x levels%s; mx %05x levels%s\n",
        gTarget, gBw, gBwSec, gCx.address, cx, gMx.address, mx);
  if (gDump) { dump("boot"); }   // nothing in this kernel writes the SLEEP/WAKE slots, so they still hold the firmware's sets
  const unsigned phaseTicks = gBwSec * 2u;   // 500 ms loop period
  unsigned offFor = 0;
  bool low = false;
  unsigned curMask = 0, phase = 0, window = 0;
  uint32_t seenWakeGen = 0;
  for (;;) {
    IOSleep(500);
    if (gStandbyLock) { IOLockLock(gStandbyLock); }
    if (gSleepState.sleep_active) {
      if (gStandbyLock) { IOLockUnlock(gStandbyLock); }
      continue;
    }
    if (seenWakeGen != gWakeGen) {
      seenWakeGen = gWakeGen;
      offFor = 0;
      curMask = 0;
      low = false;
    }
    if (zizhan_display_power_state() == 0) {
      if (++offFor == 6 && !low && (gTarget || gBw)) {   // off for 3 s (CPU offline acts at 2 s)
        phase = 0;
        if (gBw & 4u) {
          curMask = 0;
          IOLog("ZIZHAN_STANDBY_BW: window %u bus unchanged\n", ++window);
        } else {
          curMask = gBw & 3u;
          if (curMask) { applyBusMask(curMask, "display off"); }
        }
        if (gTarget) { apply(true); }
        low = true;
      } else if (low && (gBw & 4u) && ++phase >= phaseTicks) {
        phase = 0;
        if (gBw & 8u) {
          /* 3-way A/B/C cycle: unchanged (0) -> mm0_sn2 (1) -> mm0_sn2_ddr (3) -> unchanged (0) */
          curMask = (curMask == 0u) ? 1u : (curMask == 1u ? 3u : 0u);
          const char *label = (curMask == 0u) ? "unchanged" : (curMask == 1u ? "mm0_sn2" : "mm0_sn2_ddr");
          IOLog("ZIZHAN_STANDBY_BW: window %u bus %s\n", ++window, label);
          applyBusMask(curMask, label);
        } else {
          curMask = curMask ? 0u : (gBw & 3u);
          const char *label = curMask ? "lowered" : "unchanged";
          IOLog("ZIZHAN_STANDBY_BW: window %u bus %s\n", ++window, label);
          applyBusMask(curMask, label);
        }
      }
    } else {
      offFor = 0;
      if (low) {
        if (gTarget) { apply(false); }
        if (curMask || gBus[0].is_low || gBus[1].is_low || gBus[2].is_low || gBus[3].is_low || gBus[4].is_low) {
          applyBusMask(0u, "display on");
        }
        curMask = 0;
        low = false;
      }
    }
    if (gStandbyLock) { IOLockUnlock(gStandbyLock); }
  }
}
}  // namespace

extern "C" void zizhan_standby_rpmh_prepare_sleep(void) {
  if (!gStandbyLock) { gStandbyLock = IOLockAlloc(); }
  if (!gStandbyLock) { return; }
  IOLockLock(gStandbyLock);
  if (ensureReady()) {
    const ZizhanRpmhSleepActions act =
        zizhan_rpmh_sleep_prepare(&gSleepState, anyBusLow() ? 1 : 0, gCxLow ? 1 : 0);
    if (act.raise_cx) { applyTarget(false, gSleepCx); }
    if (act.raise_bus) { applyBusMask(0u, "sleep-sync-boost"); }
  }
  IOLockUnlock(gStandbyLock);
}

extern "C" void zizhan_standby_rpmh_commit_sleep(void) {
  if (!gStandbyLock) { return; }
  uint32_t sleepBw = 0;
  (void)zizhan_daily::arg("zizhan_standby_bw", &sleepBw, zizhan_daily::kStandbyBw);
  IOLockLock(gStandbyLock);
  if (ensureReady()) {
    const ZizhanRpmhSleepActions act =
        zizhan_rpmh_sleep_commit(&gSleepState, sleepBw & 3u, gSleepCx);
    if (act.lower_bus) { applyBusMask(sleepBw & 3u, "system-sleep"); }
    if (act.lower_cx) { applyTarget(true, gSleepCx); }
  }
  IOLockUnlock(gStandbyLock);
}

extern "C" void zizhan_standby_rpmh_sleep(int low) {
  if (!gStandbyLock) { gStandbyLock = IOLockAlloc(); }
  if (!gStandbyLock) { return; }
  uint32_t sleepBw = 0;
  (void)zizhan_daily::arg("zizhan_standby_bw", &sleepBw, zizhan_daily::kStandbyBw);
  IOLockLock(gStandbyLock);
  if (ensureReady()) {
    if (low) {
      const ZizhanRpmhSleepActions act =
          zizhan_rpmh_sleep_early(&gSleepState, sleepBw & 3u, gSleepCx);
      if (act.lower_bus) { applyBusMask(sleepBw & 3u, "system-sleep"); }
      if (act.lower_cx) { applyTarget(true, gSleepCx); }
    } else {
      const ZizhanRpmhSleepActions act =
          zizhan_rpmh_sleep_wake(&gSleepState, anyBusLow() ? 1 : 0, gCxLow ? 1 : 0);
      if (act.raise_cx) { applyTarget(false, gSleepCx); }
      if (act.raise_bus) { applyBusMask(0u, "system-wake"); }
      if (act.bump_wake_gen) { ++gWakeGen; }
    }
  }
  IOLockUnlock(gStandbyLock);
}

extern "C" void zizhan_standby_rpmh_start(void) {
  if (!gStandbyLock) { gStandbyLock = IOLockAlloc(); }
  PE_parse_boot_argn("zizhan_standby_cx", &gTarget, sizeof gTarget);
  PE_parse_boot_argn("zizhan_rpmh_dump", &gDump, sizeof gDump);
  (void)zizhan_daily::arg("zizhan_standby_bw", &gBw, zizhan_daily::kStandbyBw);
  PE_parse_boot_argn("zizhan_sleep_cx", &gSleepCx, sizeof gSleepCx);
  uint32_t sec = 0;
  if (PE_parse_boot_argn("zizhan_standby_bw_s", &sec, sizeof sec) && sec >= 30 && sec <= 300) {
    gBwSec = sec;
  }
  if (!gTarget && !gDump && !gBw) { return; }
  thread_t th = THREAD_NULL;
  if (kernel_thread_start(worker, nullptr, &th) == KERN_SUCCESS) { thread_deallocate(th); }
}
