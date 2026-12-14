/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Tier 2.3 & 2.4 (CAM-03 / PERIPH-01): On-demand continuous MIPI CSI-2 camera streaming &
 * peripheral control service for Xiaomi MIX Fold 2:
 *  - 1x Main 50MP IMX766 (CSIPHY0 0xace4000 3-trio C-PHY, CCI0 m0 0x1a, 2048x1536 RAW10 -> 960x720 BGRA)
 *    + RumbaS4H OIS center-lock (0x24) + DW9800V VCM closed-loop Tenengrad contrast autofocus (0x0c)
 *  - 0.6x Ultra-Wide OV13B10 (CSIPHY1 0xace6000 4-lane D-PHY, CCI0 m1 0x36, 1364x768 RAW10 -> 960x720 BGRA)
 *  - Front Selfie IMX596 (CSIPHY3 0xacea000 4-lane D-PHY, CCI0 m1 0x10/0x1a, 1920x1080 RAW10 -> 960x720 BGRA)
 *  - Closed-loop real-time Auto-Exposure (AE) + Gray-World Auto-White-Balance (AWB) + gamma 2.0 ISP
 *  - Peripheral commands: 0x101..0x107 -> PM8350B X-axis LRA haptics; 0x200/0x201 -> Speaker / Top Earpiece
 *  - Crash-proof 3.5-second userland heartbeat lease: 0 mW full reverse teardown when idle/closed. */
#pragma once
#include <IOKit/IOLib.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <pexpert/pexpert.h>
#include <sys/errno.h>
#include "../ArmDTPlatform/ZizhanDailyProfile.h"
#include "ZizhanCamCapture.h"
#include "ZizhanRpmhReceipt.h"
#include "ZizhanImx596Regs.h"
#include "ZizhanImx766Regs.h"
#include "ZizhanHaptics.h"
#include "ZizhanCs35l41.h"
#include "../../userland/zizhan-cam-proto.h"

extern "C" {
typedef int (*zizhan_cam_ctrl_fn)(int);
typedef size_t (*zizhan_cam_frame_fn)(void *, size_t, size_t);
void zizhan_cam_register(zizhan_cam_ctrl_fn, zizhan_cam_frame_fn);
int zizhan_cam_sleep_busy(void);
void zizhan_cam_note_hw_busy(int delta);
int zizhan_sleep_in_progress(void);
int zizhan_display_power_state(void) __attribute__((weak));
uint32_t zizhan_outer_active_view(void) __attribute__((weak));
int zizhan_outer_lid_closed(void) __attribute__((weak));
bool pong_rpmh_batch(const uint32_t *addresses, const uint32_t *values, unsigned count);
}

namespace zizhan_cam_stream {

using zizhan_cam_capture::MmioWin;
using zizhan_cam_capture::SmmuCamCtx;
using zizhan_cam_capture::PmI2cCtx;
using zizhan_cam_capture::kCamCarveoutPa;
using zizhan_cam_capture::kCamCarveoutSize;
using zizhan_cam_capture::kTpgSlotIova;
using zizhan_cam_capture::kOvSlot0Iova;
using zizhan_cam_capture::kOvSlot1Iova;

static IOLock *gLock = nullptr;
static bool gThreadRunning = false;
static volatile int gDesiredMode = 0;   /* 0=off, 1=back_1x, 2=front, 3=back_qr, 4=ultra_0.6x */
static volatile int gActiveSensor = 0;  /* 0=off, 1=imx766, 2=imx596, 4=ov13b10 */
static volatile int gCamHwInFlight = 0; /* >0 across openHardware, fallback, streaming, and teardown */
static volatile int gAfRequested = 0;
static volatile int gRaw10Mode = 0;
static volatile uint64_t gLeaseUntilTicks = 0;
static uint8_t *gFrameBuf[ZIZHAN_CAM_FRAME_SLOTS] = {};
static size_t gFrameSlotTotal[ZIZHAN_CAM_FRAME_SLOTS] = {};
static ZizhanCamFramePool gFramePool{};
static uint8_t *gTemporalBuf = nullptr;
static uint8_t *gPostScratchBuf = nullptr;
static int sCachedImx766Cand = -1;

static uint64_t readCntvct() {
  uint64_t v = 0;
  __asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(v));
  return v;
}
static uint64_t readCntfrq() {
  uint64_t f = 0;
  __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(f));
  return f ? f : 19200000ull;
}

/* Enable/disable CSIPHY0 clocks in CAM_CC (csi0phytimer RCG 0x150e0 / CBCR 0x150f8, csiphy0 CBCR 0x150fc). */
static int camccCsiphy0(const ZizhanCamCcOps *cc, bool on) {
  if (on) {
    if (zizhan_camcc_rcg_cfg(cc, 0x150e0u, 3u, 1u)) {
      (void)zizhan_camcc_rcg_cfg(cc, 0x150e0u, 0u, 1u);
      return -1;
    }
    if (zizhan_camcc_branch(cc, 0x150f8u, 1)) {
      (void)zizhan_camcc_branch(cc, 0x150f8u, 0);
      (void)zizhan_camcc_rcg_cfg(cc, 0x150e0u, 0u, 1u);
      return -2;
    }
    if (zizhan_camcc_branch(cc, 0x150fcu, 1)) {
      (void)zizhan_camcc_branch(cc, 0x150fcu, 0);
      (void)zizhan_camcc_branch(cc, 0x150f8u, 0);
      (void)zizhan_camcc_rcg_cfg(cc, 0x150e0u, 0u, 1u);
      return -3;
    }
    return 0;
  }
  (void)zizhan_camcc_branch(cc, 0x150fcu, 0);
  (void)zizhan_camcc_branch(cc, 0x150f8u, 0);
  (void)zizhan_camcc_rcg_cfg(cc, 0x150e0u, 0u, 1u);
  return 0;
}

/* Enable/disable CSIPHY3 clocks in CAM_CC (csi3phytimer RCG 0x1514c / CBCR 0x15164, csiphy3 CBCR 0x15168). */
static int camccCsiphy3(const ZizhanCamCcOps *cc, bool on) {
  if (on) {
    if (zizhan_camcc_rcg_cfg(cc, 0x1514cu, 3u, 1u)) {
      (void)zizhan_camcc_rcg_cfg(cc, 0x1514cu, 0u, 1u);
      return -1;
    }
    if (zizhan_camcc_branch(cc, 0x15164u, 1)) {
      (void)zizhan_camcc_branch(cc, 0x15164u, 0);
      (void)zizhan_camcc_rcg_cfg(cc, 0x1514cu, 0u, 1u);
      return -2;
    }
    if (zizhan_camcc_branch(cc, 0x15168u, 1)) {
      (void)zizhan_camcc_branch(cc, 0x15168u, 0);
      (void)zizhan_camcc_branch(cc, 0x15164u, 0);
      (void)zizhan_camcc_rcg_cfg(cc, 0x1514cu, 0u, 1u);
      return -3;
    }
    return 0;
  }
  (void)zizhan_camcc_branch(cc, 0x15168u, 0);
  (void)zizhan_camcc_branch(cc, 0x15164u, 0);
  (void)zizhan_camcc_rcg_cfg(cc, 0x1514cu, 0u, 1u);
  return 0;
}

struct StreamSession {
  int reqPos = 1;       /* 1 = back 1x, 2 = front, 4 = back 0.6x ultra */
  int hwPos = 1;        /* actual sensor opened: 1 = IMX766, 2 = IMX596, 4 = OV13B10 */
  unsigned cciMaster = 1u;
  uint8_t cciAddr = 0x36u;
  uint16_t rawW = ZIZHAN_CAM_OV13B10_W;
  uint16_t rawH = ZIZHAN_CAM_OV13B10_H;
  uint16_t rawStride = ZIZHAN_CAM_OV13B10_STRIDE;
  int bayerOrder = ZIZHAN_BAYER_GRBG;
  int addrShifted = 0;
  uint8_t csiphyId = 1u;
  bool isCphy = false;
  uint8_t cphyLanes = 4u;
  uint16_t csiLaneAssign = 0x3210u;
  uint8_t imageVc = 0u;

  MmioWin gccCam, vote, wrap, se, camcc, cci0, csiphy, tpg1, cpasTop, camnoc, csidTop, csid, vfe, carveout;
  MmioWin pm_en, vana, extra, vdig, mclk, rst, pad0, pad1, i2c0, i2c1;
  uint32_t s_gcc_ahb = 0, s_gcc_hf = 0, s_gcc_sf = 0, s_gcc_xo = 0;
  uint32_t s_pm = 0, s_pm_io = 0, s_vana = 0, s_extra = 0, s_vdig = 0, s_mclk = 0, s_rst = 0;
  uint32_t s_pad0 = 0, s_pad1 = 0, s_i2c0 = 0, s_i2c1 = 0;
  SmmuCamCtx smmuCtx;
  PmI2cCtx pmCtx{};
  bool gccSaved = false, pinsSaved = false;
  bool havePmI2c = false, ispClksOn = false, ife0ClksOn = false, phy0ClksOn = false, phy3ClksOn = false;
  bool useIfe0 = false, lastRupCleared = false;
  bool votedMmcx = false, votedMxc = false, votedCx = false, votedMm0 = false, votedMmVcd = false, votedShVcd = false, votedMc0 = false;
  uint32_t mmcxAddr = 0u, mxcAddr = 0u, cxAddr = 0u, mm0Addr = 0u, mm1Addr = 0u, sh0Addr = 0u, sh1Addr = 0u, mc0Addr = 0u;
  uint32_t restoreMmcxVal = 0u, restoreMxcVal = 0u, restoreCxVal = 0u, restoreMm0Val = 0u, restoreMm1Val = 0u;
  uint32_t restoreSh0Val = 0u, restoreSh1Val = 0u, restoreMc0Val = 0u;
  uint32_t activeMm0Vote = 0u, activeMm1Vote = 0u, activeSh0Vote = 0u, activeSh1Vote = 0u, activeMc0Vote = 0u;
  uint32_t bootMm1Vote = 0u, bootSh1Vote = 0u, preMaxWr = 0u;
  bool mclkOn = false, cciOn = false, streaming = false;
  bool afLdoOn = false, oisLdoOn = false, haveExtraPin = false;
  bool haveVcm = false, afLocked = false;
  uint16_t afDac = 0u;
  uint32_t mclkRcg = 0x1501cu, mclkCbcr = 0x15034u;
  unsigned vdigLdo = 0;

  ZizhanCamAeState ae{};
  uint16_t awbR = 256u, awbB = 256u;
  uint32_t smoothDgainQ8 = 0u;
  int temporalValid = 0;

  ~StreamSession() { teardown(); }

  static int rdiModeForIfe0(int wmMode) {
    if (wmMode == 5 || wmMode == 7) { return 1; } /* CamX official DECODE_RAW10 + PACKING_MIPI + ERR_RECOVERY=0x9 */
    if (wmMode == 6) { return 2; }                /* CamX clean DECODE_PAYLOAD + PACKING_MIPI=0 + ERR_RECOVERY=0x9 */
    return 0;                                     /* Legacy camss DECODE_PAYLOAD + PACKING_MIPI */
  }

  void clearSlot0DiagPages() {
    if (!carveout.va) { return; }
    volatile uint8_t *slot0 = carveout.va + (kOvSlot0Iova - kCamCarveoutPa);
    zizhan_cam_capture::zeroCarveout(slot0, ZIZHAN_CAM_IMX766_BYTES);
  }

  void releaseIfe0Rpmh() {
    constexpr uint32_t kBcmCommit = 1u << 30;
    constexpr uint32_t kBcmValid  = 1u << 29;
    if (votedMc0) {
      if (mc0Addr != 0u && restoreMc0Val != 0u && pong_rpmh_vote(mc0Addr, restoreMc0Val)) {
        votedMc0 = false;
      }
      activeMc0Vote = 0u;
    }
    if (votedShVcd) {
      if (sh0Addr != 0u && sh1Addr != 0u && restoreSh0Val != 0u && restoreSh1Val != 0u) {
        const uint32_t addrs[2] = {sh0Addr, sh1Addr};
        const uint32_t vals[2]  = {(restoreSh0Val & ~kBcmCommit) | kBcmValid, restoreSh1Val | kBcmCommit};
        if (pong_rpmh_batch(addrs, vals, 2u)) {
          votedShVcd = false;
        }
      }
      activeSh0Vote = 0u;
      activeSh1Vote = 0u;
    }
    if (votedMmVcd) {
      if (mm0Addr != 0u && mm1Addr != 0u && restoreMm0Val != 0u && restoreMm1Val != 0u) {
        const uint32_t addrs[2] = {mm0Addr, mm1Addr};
        const uint32_t vals[2]  = {(restoreMm0Val & ~kBcmCommit) | kBcmValid, restoreMm1Val | kBcmCommit};
        if (pong_rpmh_batch(addrs, vals, 2u)) {
          votedMmVcd = false;
        }
      }
      activeMm0Vote = 0u;
      activeMm1Vote = 0u;
    } else if (votedMm0) {
      if (mm0Addr != 0u && restoreMm0Val != 0u && pong_rpmh_vote(mm0Addr, restoreMm0Val)) {
        votedMm0 = false;
      }
      activeMm0Vote = 0u;
    }
    if (votedCx) {
      if (cxAddr != 0u && restoreCxVal != 0u && pong_rpmh_vote(cxAddr, restoreCxVal)) {
        votedCx = false;
      }
    }
    if (votedMxc) {
      if (mxcAddr != 0u && restoreMxcVal != 0u && pong_rpmh_vote(mxcAddr, restoreMxcVal)) {
        votedMxc = false;
      }
    }
    if (votedMmcx) {
      if (mmcxAddr != 0u && restoreMmcxVal != 0u && pong_rpmh_vote(mmcxAddr, restoreMmcxVal)) {
        votedMmcx = false;
      }
    }
  }

  bool voteIfe0Rpmh() {
    constexpr size_t kDbBytes = 0x20000u;
    MmioWin dbWin;
    if (!dbWin.open(0x80860000ull, kDbBytes)) { return false; }
    uint8_t *db = static_cast<uint8_t *>(IOMallocData(kDbBytes));
    if (!db) { dbWin.close(); return false; }
    for (size_t off = 0u; off < kDbBytes; off += 4u) {
      const uint32_t w = dbWin.r(off);
      memcpy(db + off, &w, 4u);
    }
    dbWin.close();

    auto le16 = [](const uint8_t *p) -> uint16_t {
      return uint16_t(uint16_t(p[0]) | (uint16_t(p[1]) << 8));
    };
    auto le32 = [](const uint8_t *p) -> uint32_t {
      return uint32_t(p[0]) | (uint32_t(p[1]) << 8) | (uint32_t(p[2]) << 16) | (uint32_t(p[3]) << 24);
    };

    QcomRpmhResource mmcxRes{}, mxcRes{}, cxRes{};
    uint32_t mmcxIdx = 0u, mxcIdx = 0u, cxIdx = 0u;
    uint32_t mmcxFloor = 0u, mxcFloor = 0u, cxFloor = 0u;
    const bool haveRails =
        qcom_cmd_db_find(db, kDbBytes, "mmcx.lvl", &mmcxRes) == 0 &&
        qcom_cmd_db_find(db, kDbBytes, "mxc.lvl", &mxcRes) == 0 &&
        qcom_cmd_db_find(db, kDbBytes, "cx.lvl", &cxRes) == 0 &&
        qcom_rpmh_level_index(&mmcxRes, 256u, &mmcxIdx) == 0 &&
        qcom_rpmh_level_index(&mxcRes, 256u, &mxcIdx) == 0 &&
        qcom_rpmh_level_index(&cxRes, 256u, &cxIdx) == 0 &&
        qcom_rpmh_level_index(&mmcxRes, 192u, &mmcxFloor) == 0 &&
        qcom_rpmh_level_index(&mxcRes, 192u, &mxcFloor) == 0 &&
        qcom_rpmh_level_index(&cxRes, 64u, &cxFloor) == 0 &&
        mmcxIdx != 0u && mxcIdx != 0u && cxIdx != 0u &&
        mmcxFloor != 0u && mxcFloor != 0u && cxFloor != 0u;

    uint32_t foundMm0Addr = 0u, foundMm1Addr = 0u, foundSh0Addr = 0u, foundSh1Addr = 0u, foundMc0Addr = 0u;
    uint8_t mm0Aux[8] = {}, mm1Aux[8] = {}, sh0Aux[8] = {}, sh1Aux[8] = {}, mc0Aux[8] = {};
    bool haveMm0Aux = false, haveMm1Aux = false, haveSh0Aux = false, haveSh1Aux = false, haveMc0Aux = false;
    for (unsigned s = 0u; s < 8u; ++s) {
      const uint8_t *h = db + 8u + s * 16u;
      if (le16(h) == 0u) { break; }
      const size_t heads = 144u + le16(h + 2u);
      const size_t auxBase = 144u + le16(h + 4u);
      const size_t cnt = le16(h + 6u);
      if (heads > kDbBytes || cnt > (kDbBytes - heads) / 24u) { break; }
      for (size_t i = 0u; i < cnt; ++i) {
        const uint8_t *e = db + heads + 24u * i;
        const uint32_t addr = le32(e + 16u);
        const size_t aLen = le16(e + 20u);
        const size_t aOff = auxBase + le16(e + 22u);
        if (addr == 0u || aLen != 8u || aOff > kDbBytes - 8u) { continue; }
        if (e[0] == 'M' && e[1] == 'M' && e[2] == '0' && e[3] == '\0') {
          foundMm0Addr = addr;
          memcpy(mm0Aux, db + aOff, 8u);
          haveMm0Aux = true;
        } else if (e[0] == 'M' && e[1] == 'M' && e[2] == '1' && e[3] == '\0') {
          foundMm1Addr = addr;
          memcpy(mm1Aux, db + aOff, 8u);
          haveMm1Aux = true;
        } else if (e[0] == 'S' && e[1] == 'H' && e[2] == '0' && e[3] == '\0') {
          foundSh0Addr = addr;
          memcpy(sh0Aux, db + aOff, 8u);
          haveSh0Aux = true;
        } else if (e[0] == 'S' && e[1] == 'H' && e[2] == '1' && e[3] == '\0') {
          foundSh1Addr = addr;
          memcpy(sh1Aux, db + aOff, 8u);
          haveSh1Aux = true;
        } else if (e[0] == 'M' && e[1] == 'C' && e[2] == '0' && e[3] == '\0') {
          foundMc0Addr = addr;
          memcpy(mc0Aux, db + aOff, 8u);
          haveMc0Aux = true;
        }
      }
    }
    IOFreeData(db, kDbBytes);
    if (!haveRails) { return false; }

    mmcxAddr = mmcxRes.address;
    mxcAddr = mxcRes.address;
    cxAddr = cxRes.address;
    mm0Addr = foundMm0Addr;
    mm1Addr = foundMm1Addr;
    sh0Addr = foundSh0Addr;
    sh1Addr = foundSh1Addr;
    mc0Addr = foundMc0Addr;

    zizhan_rpmh::CompletedRequest prevMmcx{};
    const bool haveMmcx = pong_rpmh_completed_request(mmcxAddr, &prevMmcx);
    if (!haveMmcx || prevMmcx.value < mmcxIdx) {
      restoreMmcxVal = (haveMmcx && prevMmcx.value != 0u) ? prevMmcx.value : mmcxFloor;
      if (!pong_rpmh_vote(mmcxAddr, mmcxIdx)) { return false; }
      votedMmcx = true;
    }

    zizhan_rpmh::CompletedRequest prevMxc{};
    const bool haveMxc = pong_rpmh_completed_request(mxcAddr, &prevMxc);
    if (!haveMxc || prevMxc.value < mxcIdx) {
      restoreMxcVal = (haveMxc && prevMxc.value != 0u) ? prevMxc.value : mxcFloor;
      if (!pong_rpmh_vote(mxcAddr, mxcIdx)) { releaseIfe0Rpmh(); return false; }
      votedMxc = true;
    }

    zizhan_rpmh::CompletedRequest prevCx{};
    const bool haveCx = pong_rpmh_completed_request(cxAddr, &prevCx);
    if (!haveCx || prevCx.value < cxIdx) {
      restoreCxVal = (haveCx && prevCx.value != 0u) ? prevCx.value : cxFloor;
      if (!pong_rpmh_vote(cxAddr, cxIdx)) { releaseIfe0Rpmh(); return false; }
      votedCx = true;
    }

    uint32_t bootMm0 = 0u, bootMm1 = 0u, bootSh0 = 0u, bootSh1 = 0u;
    MmioWin rscWin;
    /* SM8475 APPS RSC DRV2 is 0x17a20000: 7 TCS slots (stride 0x2a0), 20-byte command stride. */
    if (rscWin.open(0x17a20000ull, 0x10000u)) {
      const unsigned ncpt = (rscWin.r(0x0cu) >> 27) & 31u;
      for (unsigned t = 0u; t < 7u; ++t) {
        const unsigned b = 0x0d00u + t * 0x02a0u;
        for (unsigned i = 0u; i < ncpt && i < 16u; ++i) {
          const uint32_t a = rscWin.r(b + 0x34u + 20u * i);
          const uint32_t d = rscWin.r(b + 0x38u + 20u * i);
          if (d == 0u) { continue; }
          if (mm0Addr != 0u && a == mm0Addr && bootMm0 == 0u) { bootMm0 = d; }
          if (mm1Addr != 0u && a == mm1Addr && bootMm1 == 0u) { bootMm1 = d; }
          if (sh0Addr != 0u && a == sh0Addr && bootSh0 == 0u) { bootSh0 = d; }
          if (sh1Addr != 0u && a == sh1Addr && bootSh1 == 0u) { bootSh1 = d; }
        }
      }
      rscWin.close();
    }
    bootMm1Vote = bootMm1;
    bootSh1Vote = bootSh1;

    constexpr uint32_t kCommitValid = (1u << 30) | (1u << 29);
    constexpr uint32_t kMinActive   = kCommitValid | (1u << 14) | 1u;
    constexpr uint32_t kEnableGate  = kCommitValid | 1u;
    const bool dispOn = (!zizhan_display_power_state || zizhan_display_power_state() != 0);

    if (mm0Addr != 0u) {
      zizhan_rpmh::CompletedRequest prevMm0{}, prevMm1{};
      const bool haveMm0 = pong_rpmh_completed_request(mm0Addr, &prevMm0);
      const bool haveMm1 = mm1Addr != 0u && pong_rpmh_completed_request(mm1Addr, &prevMm1);
      uint32_t baseMm0 = kMinActive;
      if (haveMm0 && (prevMm0.value & 0x3fffffffu) != 0u) {
        baseMm0 = prevMm0.value | kCommitValid;
      } else if (bootMm0 != 0u && dispOn) {
        baseMm0 = bootMm0 | kCommitValid;
      }
      uint32_t mm0Cmd = 0u, mm1Cmd = 0u;
      if (haveMm0Aux && haveMm1Aux && mm1Addr != 0u &&
          zizhan_cam_vcd_enable_pair(mm0Aux, mm1Aux, 1200000u, 3000000u, 32u, baseMm0, &mm0Cmd, &mm1Cmd) == 0) {
        const uint32_t addrs[2] = {mm0Addr, mm1Addr};
        const uint32_t vals[2]  = {mm0Cmd, mm1Cmd};
        restoreMm0Val = baseMm0;
        restoreMm1Val = (haveMm1 && (prevMm1.value & 0x3fffffffu) != 0u) ? (prevMm1.value | kCommitValid) : kEnableGate;
        if (!pong_rpmh_batch(addrs, vals, 2u)) {
          releaseIfe0Rpmh();
          return false;
        }
        activeMm0Vote = mm0Cmd | (1u << 30);
        activeMm1Vote = mm1Cmd;
        votedMmVcd = true;
      } else {
        uint32_t wantMm0 = haveMm0Aux
            ? zizhan_cam_mm0_bcm_vote(mm0Aux, 1200000u, 3000000u, 32u, baseMm0)
            : 0u;
        if (wantMm0 == 0u) {
          wantMm0 = kCommitValid | (64u << 14) | 128u;
        }
        activeMm0Vote = wantMm0;
        if (!haveMm0 || (prevMm0.value & 0x3fffu) < (wantMm0 & 0x3fffu)) {
          restoreMm0Val = baseMm0;
          if (!pong_rpmh_vote(mm0Addr, wantMm0)) {
            releaseIfe0Rpmh();
            return false;
          }
          votedMm0 = true;
        }
      }
    }

    if (sh0Addr != 0u && sh1Addr != 0u && haveSh0Aux && haveSh1Aux) {
      zizhan_rpmh::CompletedRequest prevSh0{}, prevSh1{};
      const bool haveSh0 = pong_rpmh_completed_request(sh0Addr, &prevSh0);
      const bool haveSh1 = pong_rpmh_completed_request(sh1Addr, &prevSh1);
      uint32_t baseSh0 = kCommitValid | (2u << 14) | 11u;
      if (haveSh0 && (prevSh0.value & 0x3fffffffu) != 0u) {
        baseSh0 = prevSh0.value | kCommitValid;
      } else if (bootSh0 != 0u) {
        baseSh0 = bootSh0 | kCommitValid;
      }
      uint32_t sh0Cmd = 0u, sh1Cmd = 0u;
      if (zizhan_cam_vcd_enable_pair(sh0Aux, sh1Aux, 1200000u, 3000000u, 16u, baseSh0, &sh0Cmd, &sh1Cmd) == 0) {
        const uint32_t addrs[2] = {sh0Addr, sh1Addr};
        const uint32_t vals[2]  = {sh0Cmd, sh1Cmd};
        restoreSh0Val = baseSh0;
        restoreSh1Val = (haveSh1 && (prevSh1.value & 0x3fffffffu) != 0u) ? (prevSh1.value | kCommitValid) : kEnableGate;
        if (!pong_rpmh_batch(addrs, vals, 2u)) {
          releaseIfe0Rpmh();
          return false;
        }
        activeSh0Vote = sh0Cmd | (1u << 30);
        activeSh1Vote = sh1Cmd;
        votedShVcd = true;
      }
    }
    if (mc0Addr != 0u && haveMc0Aux) {
      zizhan_rpmh::CompletedRequest prevMc0{};
      const bool haveMc0 = pong_rpmh_completed_request(mc0Addr, &prevMc0);
      uint32_t baseMc0 = kCommitValid | (15u << 14) | 62u;
      if (haveMc0 && (prevMc0.value & 0x3fffffffu) != 0u) {
        baseMc0 = prevMc0.value | kCommitValid;
      }
      uint32_t wantMc0 = zizhan_cam_mm0_bcm_vote(mc0Aux, 2000000u, 6000000u, 16u, baseMc0);
      if (wantMc0 != 0u) {
        activeMc0Vote = wantMc0;
        if (!haveMc0 || (prevMc0.value & 0x3fffu) < (wantMc0 & 0x3fffu)) {
          restoreMc0Val = baseMc0;
          if (pong_rpmh_vote(mc0Addr, wantMc0)) {
            votedMc0 = true;
          }
        }
      }
    }
    return true;
  }

  bool setVcmDac(uint16_t dac) {
    if (!haveVcm || !cci0.va) return false;
    if (dac < 64u) dac = 64u;
    if (dac > 960u) dac = 960u;
    ZizhanCciOps cciOps = {&cci0, zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    if (zizhan_cci_write8_u8_m(&cciOps, 0u, ZIZHAN_CAM_DW9800V_ADDR7, 0x03u, uint8_t((dac >> 8) & 3u)) != 0 ||
        zizhan_cci_write8_u8_m(&cciOps, 0u, ZIZHAN_CAM_DW9800V_ADDR7, 0x04u, uint8_t(dac & 0xffu)) != 0) {
      (void)zizhan_cci_reset_init_m(&cciOps, 0u);
      return false;
    }
    afDac = dac;
    return true;
  }

  void initOisAndVcm(const ZizhanCciOps *cciOps) {
    /* 1. RumbaS4H OIS (0x24 on CCI0 m0): center-lock floating lens */
    unsigned oisDone = 0;
    const int oisRc = zizhan_cci_write16_table_m(
        cciOps, 0u, ZIZHAN_CAM_RUMBAS4H_ADDR7,
        kZizhanRumbaS4hCenterRegs,
        sizeof(kZizhanRumbaS4hCenterRegs) / sizeof(kZizhanRumbaS4hCenterRegs[0]), &oisDone);
    if (oisRc != 0) {
      (void)zizhan_cci_reset_init_m(cciOps, 0u);
    }
    /* 2. Dongwoon DW9800V VCM (0x0c on CCI0 m0): SAC4 smooth slew mode */
    int vrc = zizhan_cci_write8_u8_m(cciOps, 0u, ZIZHAN_CAM_DW9800V_ADDR7, 0x02u, 0x01u);
    if (vrc == 0) vrc = zizhan_cci_write8_u8_m(cciOps, 0u, ZIZHAN_CAM_DW9800V_ADDR7, 0x02u, 0x00u);
    IOSleep(2);
    if (vrc == 0) vrc = zizhan_cci_write8_u8_m(cciOps, 0u, ZIZHAN_CAM_DW9800V_ADDR7, 0x02u, 0x02u);
    if (vrc == 0) vrc = zizhan_cci_write8_u8_m(cciOps, 0u, ZIZHAN_CAM_DW9800V_ADDR7, 0x06u, 0x80u);
    if (vrc == 0) vrc = zizhan_cci_write8_u8_m(cciOps, 0u, ZIZHAN_CAM_DW9800V_ADDR7, 0x07u, 0x02u);
    if (vrc == 0) {
      haveVcm = true;
      (void)setVcmDac(420u);
    } else {
      (void)zizhan_cci_reset_init_m(cciOps, 0u);
      haveVcm = false;
    }
    IOLog("ZIZHAN_CAM_OIS_VCM: ois_rc=%d(done=%u) vcm_rc=%d have_vcm=%u init_dac=%u\n",
          oisRc, oisDone, vrc, haveVcm ? 1u : 0u, afDac);
  }

  bool bufDoneReady() const {
    if (useIfe0) {
      return ((csid.r(0x8cu) & (1u << 14)) != 0u) || ((vfe.r(0x0c28u) & (1u << 14)) != 0u);
    }
    return (csid.r(0x8cu) & 0x6u) != 0u;
  }

  uint32_t activeIfe0ConsumedIova(uint32_t fallbackIova) const {
    if (!useIfe0 || !vfe.va) {
      return fallbackIova;
    }
    const uint32_t consumed = vfe.r(0x2670u); /* ADDR_STATUS_0: last_consumed_addr (cam_vfe_bus_ver3.c:2677) */
    if (consumed == kOvSlot0Iova || consumed == kOvSlot1Iova) {
      return consumed;
    }
    return fallbackIova;
  }

  void startWm(const ZizhanCamCcOps *vfeOps, uint32_t dstIova) {
    if (useIfe0) {
      const uint32_t altIova = (dstIova == kOvSlot0Iova) ? kOvSlot1Iova : kOvSlot0Iova;
      zizhan_vfe0_wm24_start_dual(vfeOps, dstIova, altIova, rawH, rawStride, addrShifted);
    } else {
      zizhan_vfe_lite_wm0_start(vfeOps, dstIova, rawH, rawStride, addrShifted);
    }
  }

  void stopWm(const ZizhanCamCcOps *vfeOps) {
    if (useIfe0) {
      zizhan_vfe0_wm24_stop(vfeOps);
    } else {
      zizhan_vfe_lite_wm0_stop(vfeOps);
    }
  }

  bool waitNextRawFrame(uint32_t dstIova, unsigned timeoutMs) {
    ZizhanCamCcOps vfeOps = {&vfe, zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    if (useIfe0) {
      csid.w(0x018u, 0u); /* csid_rup_complete -> csid_reg_update_clear (camss-csid-680.c:364) */
      csid.w(0x94u, 0xffffffffu);
      csid.w(0x0f4u, 1u << 23);
      csid.w(0x14u, 1u);
      vfe.w(0x0c20u, 0xffffffffu);
      vfe.w(0x0c30u, 1u);
      const uint32_t fifoCnt = vfe.r(0x2678u) & 0xfu; /* ADDR_STATUS_2: fifo_cnt */
      const uint32_t push0 = (addrShifted == 3) ? (dstIova >> 8) : dstIova;
      if (fifoCnt < 2u) {
        vfe.w(0x2604u, push0);
        if (fifoCnt == 0u) {
          const uint32_t alt = (dstIova == kOvSlot0Iova) ? kOvSlot1Iova : kOvSlot0Iova;
          vfe.w(0x2604u, (addrShifted == 3) ? (alt >> 8) : alt);
        }
      }
      csid.w(0x018u, (1u << 4) | (1u << 20));
    } else {
      stopWm(&vfeOps);
      startWm(&vfeOps, dstIova);
      csid.w(0x94u, 0xffffffffu);
      csid.w(0x14u, 1u);
      csid.w(0x018u, (1u << 4) | (1u << 20));
      csid.w(0x504u, 1u);
    }
    bool rupCleared = false;
    for (unsigned ms = 0; ms < timeoutMs && !zizhan_sleep_in_progress(); ++ms) {
      IOSleep(1);
      if (useIfe0 && !rupCleared && (csid.r(0x0ecu) & (1u << 23)) != 0u) {
        csid.w(0x018u, 0u);
        rupCleared = true;
      }
      if (bufDoneReady()) {
        if (useIfe0 && !rupCleared) {
          csid.w(0x018u, 0u);
        }
        return true;
      }
    }
    return false;
  }

  bool sampleSharpnessAtDac(uint16_t dac, uint32_t *outSharp, uint32_t *outDiscarded) {
    if (!setVcmDac(dac)) {
      return false;
    }
    IOSleep(16);
    const unsigned waitMs = useIfe0 ? 450u : 90u;
    const uint32_t discardN = zizhan_cam_af_settle_discard_frames(useIfe0 ? 1 : 0);
    for (uint32_t d = 0u; d < discardN; ++d) {
      if (zizhan_sleep_in_progress()) {
        return false;
      }
      if (!waitNextRawFrame(kOvSlot1Iova, waitMs)) {
        return false;
      }
      if (outDiscarded) {
        ++(*outDiscarded);
      }
    }
    if (zizhan_sleep_in_progress() || !waitNextRawFrame(kOvSlot1Iova, waitMs)) {
      return false;
    }
    const uint32_t readyIova = activeIfe0ConsumedIova(kOvSlot1Iova);
    volatile uint8_t *rawVa = carveout.va + (readyIova - kCamCarveoutPa);
    *outSharp = zizhan_cam_raw10_sharpness(
        const_cast<const uint8_t *>(rawVa), rawW, rawH, rawStride);
    return true;
  }

  void runAutofocusSweep() {
    if (hwPos != 1 || !haveVcm || !streaming) {
      return;
    }
    uint16_t coarse[ZIZHAN_CAM_AF_COARSE_COUNT];
    zizhan_cam_af_coarse_points(coarse);
    uint16_t bestDac = afDac ? afDac : 440u;
    uint32_t bestSharp = 0u, minSharp = 0xffffffffu, discarded = 0u;

    for (unsigned i = 0; i < ZIZHAN_CAM_AF_COARSE_COUNT; ++i) {
      if (zizhan_sleep_in_progress()) {
        return;
      }
      uint32_t sh = 0u;
      if (!sampleSharpnessAtDac(coarse[i], &sh, &discarded)) {
        continue;
      }
      if (sh >= bestSharp) {
        bestSharp = sh;
        bestDac = coarse[i];
      }
      if (sh < minSharp) {
        minSharp = sh;
      }
    }
    /* Two-stage fine refinement (+-70 then +-28 DAC) for crisp near-text & mid-range focus */
    static const uint16_t kFineSteps[2] = {70u, 28u};
    for (unsigned s = 0; s < 2u; ++s) {
      uint16_t fine[2];
      zizhan_cam_af_fine_probes(bestDac, kFineSteps[s], fine);
      for (unsigned i = 0; i < 2u; ++i) {
        if (zizhan_sleep_in_progress()) {
          return;
        }
        if (fine[i] == bestDac) {
          continue;
        }
        uint32_t sh = 0u;
        if (!sampleSharpnessAtDac(fine[i], &sh, &discarded)) {
          continue;
        }
        if (sh > bestSharp) {
          bestSharp = sh;
          bestDac = fine[i];
        }
        if (sh < minSharp) {
          minSharp = sh;
        }
      }
    }
    (void)setVcmDac(bestDac);
    IOSleep(16);
    afLocked = true;
    IOLog("ZIZHAN_CAM_AF: LOCKED dac=%u sharpness=%u min_sharpness=%u discarded=%u\n",
          bestDac, bestSharp, minSharp == 0xffffffffu ? 0u : minSharp, discarded);
  }

  bool waitImx766Frame(unsigned budgetMs) {
    lastRupCleared = false;
    for (unsigned ms = 0; ms < budgetMs && !zizhan_sleep_in_progress(); ++ms) {
      IOSleep(1);
      if (useIfe0 && !lastRupCleared && (csid.r(0x0ecu) & (1u << 23)) != 0u) {
        /* Clear CSID_REG_UPDATE_CMD (+0x018) immediately when RUP_DONE latches at Frame 1 SOF
         * (camss-csid-680.c:398-399 csid_rup_complete -> csid_reg_update_clear) while keeping
         * +0x0ec status bits intact for zizhan_csid_lite_snapshot(). */
        csid.w(0x018u, 0u);
        lastRupCleared = true;
      }
      if (bufDoneReady()) {
        if (useIfe0 && !lastRupCleared) {
          csid.w(0x018u, 0u);
          lastRupCleared = true;
        }
        return true;
      }
    }
    return false;
  }

  static void logImx766Diag(unsigned ci, unsigned prof, unsigned settle, ZizhanCsidFail why,
                            const ZizhanCsidSnapshot &s) {
    ZizhanCsidRxDiag d;
    zizhan_csid_rx_decode(s.rx_irq, s.unmap_hdr0, &d);
    IOLog("ZIZHAN_CAM_STREAM: IMX766 DIAG try=%u prof=%u settle=0x%x class=%s rx_irq=0x%x sot=0x%x eot=0x%x "
          "unmap=vc%u/dt0x%x/wc%u hdr1=0x%x cap_long=0x%x cap_cphy=0x%x pkts=%u crc=%u top=0x%x "
          "buf_done=0x%x rdi0=0x%x bytes=%u/%u\n",
          ci, prof, settle, zizhan_csid_fail_name(why), s.rx_irq, d.sot_lanes, d.eot_lanes,
          d.unmapped_vc, d.unmapped_dt, d.unmapped_wc, s.unmap_hdr1, s.cap_long0, s.cap_cphy,
          s.total_pkts, s.crc_err, s.top_irq, s.buf_done, s.rdi_irq, s.bytes_ping, s.bytes_pong);
  }

  bool openHardware(int wantHwPos) {
    teardown();
    if (zizhan_sleep_in_progress()) {
      return false;
    }
    hwPos = wantHwPos;
    smoothDgainQ8 = 0u;
    temporalValid = 0;
    /* F-05: start from the sensor's neutral prior, not 1.0x/1.0x (raw Bayer data is green). */
    zizhan_cam_awb_prior(wantHwPos, &awbR, &awbB);
    const bool isMain766 = (wantHwPos == 1);
    const bool isFront596 = (wantHwPos == 2);
    uint32_t ife0Arg = 0u;
    (void)PE_parse_boot_argn("zizhan_cam_ife0", &ife0Arg, sizeof(ife0Arg));
    useIfe0 = isMain766 && (ife0Arg != 0u);

    const uint64_t phyBase = isMain766 ? 0xace4000ull : (isFront596 ? 0xacea000ull : 0xace6000ull);
    const uint64_t csidBase = useIfe0 ? 0xacb7000ull : 0xacc6000ull;
    const uint64_t vfeBase  = useIfe0 ? 0xac62000ull : 0xacc7000ull;
    const size_t   vfeSize  = useIfe0 ? 0xf000u      : 0x1800u;
    csiphyId      = isMain766 ? 0u : (isFront596 ? 3u : 1u);
    isCphy        = isMain766;
    cphyLanes     = isMain766 ? 3u : 4u;
    csiLaneAssign = isMain766 ? 0x0210u : 0x3210u;
    imageVc       = 0u;
    cciMaster     = isMain766 ? 0u : 1u;
    mclkRcg       = isMain766 ? 0x15038u : (isFront596 ? 0x1508cu : 0x1501cu);
    mclkCbcr      = isMain766 ? 0x15050u : (isFront596 ? 0x150a4u : 0x15034u);
    vdigLdo       = isFront596 ? 2u : 0u;

    const unsigned vanaPin  = isMain766 ? 42u  : (isFront596 ? 97u  : 6u);
    const unsigned extraPin = isMain766 ? 70u  : 0u;
    const unsigned vdigPin  = isMain766 ? 68u  : 92u;
    const unsigned mclkPin  = isMain766 ? 102u : (isFront596 ? 105u : 101u);
    const unsigned rstPin   = isMain766 ? 126u : (isFront596 ? 127u : 24u);
    const unsigned pad0Pin  = isMain766 ? 110u : 112u;
    const unsigned pad1Pin  = isMain766 ? 111u : 113u;
    haveExtraPin = (extraPin != 0u);

    if (!gccCam.open(0x136000ull, 0x1000u) || !vote.open(0x162000ull, 0x1000u) ||
        !wrap.open(0x127000ull, 0x1000u) || !se.open(0x994000ull, 0x4000u) ||
        !camcc.open(0xade0000ull, 0x20000u) || !cci0.open(0xac15000ull, 0x1000u) ||
        !csiphy.open(phyBase, 0x2000u) || !tpg1.open(0xacf7000ull, 0x1000u) ||
        (useIfe0 && (!cpasTop.open(0xac13000ull, 0x1000u) ||
                     !camnoc.open(0xac19000ull, 0x9000u) ||
                     !csidTop.open(0xacb6000ull, 0x1000u))) ||
        !csid.open(csidBase, 0x1000u) || !vfe.open(vfeBase, vfeSize) ||
        !carveout.open(kCamCarveoutPa, kCamCarveoutSize, kIOMapWriteCombineCache)) {
      IOLog("ZIZHAN_CAM_STREAM: FAIL mmio-map hw_pos=%d ife0=%u\n", wantHwPos, useIfe0 ? 1u : 0u);
      teardown();
      return false;
    }
    auto pin_open = [](MmioWin &w, unsigned n) { return w.open(0xf100000ull + uint64_t(n) * 0x1000ull, 0x1000u); };
    if (!pin_open(pm_en, 11) || !pin_open(vana, vanaPin) || !pin_open(vdig, vdigPin) ||
        (haveExtraPin && !pin_open(extra, extraPin)) ||
        !pin_open(mclk, mclkPin) || !pin_open(rst, rstPin) ||
        !pin_open(pad0, pad0Pin) || !pin_open(pad1, pad1Pin) ||
        !pin_open(i2c0, 206) || !pin_open(i2c1, 207)) {
      IOLog("ZIZHAN_CAM_STREAM: FAIL pin-map hw_pos=%d\n", wantHwPos);
      teardown();
      return false;
    }

    s_gcc_ahb = gccCam.r(0x004); s_gcc_hf = gccCam.r(0x010); s_gcc_sf = gccCam.r(0x018); s_gcc_xo = gccCam.r(0x020);
    gccSaved = true;
    s_pm = pm_en.r(0); s_pm_io = pm_en.r(4); s_vana = vana.r(0); s_vdig = vdig.r(0); s_mclk = mclk.r(0); s_rst = rst.r(0);
    s_extra = haveExtraPin ? extra.r(0) : 0u;
    s_pad0 = pad0.r(0); s_pad1 = pad1.r(0); s_i2c0 = i2c0.r(0); s_i2c1 = i2c1.r(0);
    pinsSaved = true;

    zizhan_cam_capture::zeroCarveout(carveout.va, kCamCarveoutSize);
    gccCam.w(0x004, s_gcc_ahb | 1u);
    gccCam.w(0x010, s_gcc_hf | 1u);
    gccCam.w(0x018, s_gcc_sf | 1u);
    gccCam.w(0x020, s_gcc_xo | 1u);
    IODelay(200);
    if (gccCam.r(0x004) & 0x80000000u) {
      teardown();
      return false;
    }

    (void)zizhan_cam_capture::voteCsiphyLdos(true);
    if (useIfe0) {
      /* Raise mmcx/mxc/cx >= Nominal and atomically vote VCD 4 (MM0 +3.0 GB/s + MM1 enable_mask=0x1
       * for qnm_camnoc_hf/icp/sf) & VCD 1 (SH0 +3.0 GB/s + SH1 enable_mask=0x1 for alm_sys_tcu). */
      (void)voteIfe0Rpmh();
    }
    if (!smmuCtx.setup(useIfe0)) {
      teardown();
      return false;
    }

    ZizhanCamCcOps ccOps     = {&camcc,   zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps phyOps    = {&csiphy,  zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps tpgOps    = {&tpg1,    zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps cpasOps   = {&cpasTop, zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps camnocOps = {&camnoc,  zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps csidOps   = {&csid,    zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps vfeOps    = {&vfe,     zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCciOps   cciOps    = {&cci0,    zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 3000};

    unsigned clkStage = 0;
    if (zizhan_camcc_isp_clocks_on(&ccOps, &clkStage) != ZizhanCamCcOk) {
      teardown();
      return false;
    }
    ispClksOn = true;
    if (useIfe0) {
      unsigned ifeStage = 0;
      if (zizhan_camcc_ife0_clocks_on(&ccOps, &ifeStage) != ZizhanCamCcOk) {
        IOLog("ZIZHAN_CAM_STREAM: FAIL ife0-clocks stage=%u\n", ifeStage);
        teardown();
        return false;
      }
      ife0ClksOn = true;
      zizhan_cpas_camnoc_init_ife_rdi(&cpasOps, &camnocOps);
      preMaxWr = camnoc.va ? camnoc.r(0x5220u) : 0u;
    }
    if (isMain766) {
      if (camccCsiphy0(&ccOps, true) != 0) { teardown(); return false; }
      phy0ClksOn = true;
    } else if (isFront596) {
      if (camccCsiphy3(&ccOps, true) != 0) { teardown(); return false; }
      phy3ClksOn = true;
    }

    /* Self-calibrate VFE-lite0 WM0 address shift (0 vs 1) with 20 ms TPG1 burst on Lite path;
     * on useIfe0, run a 20 ms TPG1 -> CSID_0 RDI0 -> VFE_0 WM24 64-line D-PHY self-test to prove
     * the entire CSID_0/VFE_0/CAMNOC/MM1/SH1/SMMU/DRAM path independently of IMX766 C-PHY, then
     * power-cycle ife_0_gdsc cleanly before starting IMX766. */
    addrShifted = 0;
    if (useIfe0) {
      constexpr uint32_t kTpgW = 2048u;
      constexpr uint32_t kTpgH = 64u;
      constexpr uint32_t kTpgStride = 2560u;
      constexpr uint32_t kTpgBytes = kTpgH * kTpgStride;
      volatile uint8_t *tpgDst = carveout.va + (kTpgSlotIova - kCamCarveoutPa);
      zizhan_cam_capture::zeroCarveout(tpgDst, kTpgBytes);
      if (csidTop.va) {
        csidTop.w(0x000u, 0x00000101u);
      }
      (void)zizhan_csid_lite_reset(&csidOps);
      if (csidTop.va) {
        csidTop.w(0x000u, 0x00000101u);
      }
      csid.w(0x018u, 0u);
      zizhan_vfe0_wm24_start_dual(&vfeOps, kTpgSlotIova, kOvSlot0Iova, kTpgH, kTpgStride, 5);
      zizhan_csid_lite_arm_diag(&csidOps, 0u, 0);
      zizhan_csid0_start_rdi0_tpg(&csidOps, 1u, 4u, 0x3210u);
      (void)zizhan_tpg_start(&tpgOps, kTpgW, kTpgH, 4u);
      bool tpgRupClr = false, tpgOk = false;
      for (unsigned ms = 0u; ms < 25u; ++ms) {
        IOSleep(1);
        if (!tpgRupClr && (csid.r(0x0ecu) & (1u << 23)) != 0u) {
          csid.w(0x018u, 0u);
          tpgRupClr = true;
        }
        if (bufDoneReady()) {
          tpgOk = true;
          break;
        }
      }
      const uint32_t tpgBd = csid.r(0x08cu), tpgRdi = csid.r(0x0ecu);
      const uint32_t tpgTop1 = vfe.r(0x0048u), tpgBus0 = vfe.r(0x0c28u);
      const uint32_t tpgViol = vfe.r(0x0c64u), tpgOvf = vfe.r(0x0c68u);
      const uint32_t tpgMw = camnoc.va ? camnoc.r(0x5220u) : 0u;
      const uint32_t tpgSn = camnoc.va ? camnoc.r(0x2300u) : 0u;
      zizhan_tpg_stop(&tpgOps);
      zizhan_csid_lite_stop_rdi0(&csidOps);
      zizhan_vfe0_wm24_stop(&vfeOps);
      __asm__ volatile("dsb sy" ::: "memory");
      ZizhanCamCutoffDiag tpgCut{};
      zizhan_cam_scan_cutoff(reinterpret_cast<const volatile uint32_t *>(tpgDst), kTpgBytes, &tpgCut);
      IOLog("ZIZHAN_CAM_STREAM: IFE0_TPG ok=%u bd=0x%x bus0=0x%x top1=0x%x rdi0=0x%x viol=0x%x ovf=0x%x fz=0x%x lnz=0x%x nzw=%u mw=0x%x->0x%x sn=0x%x\n",
            tpgOk ? 1u : 0u, tpgBd, tpgBus0, tpgTop1, tpgRdi, tpgViol, tpgOvf,
            tpgCut.first_z_off, tpgCut.last_nz_off, tpgCut.nz_words, preMaxWr, tpgMw, tpgSn);
      (void)zizhan_camnoc_wait_ife_rdi_idle(&camnocOps);
      if (csidTop.va) {
        csidTop.w(0x000u, 0x00000001u);
      }
      if (zizhan_camcc_ife0_gdsc_reset(&ccOps) != ZizhanCamCcOk) {
        ife0ClksOn = false;
        teardown();
        return false;
      }
      zizhan_cpas_camnoc_init_ife_rdi(&cpasOps, &camnocOps);
      preMaxWr = camnoc.va ? camnoc.r(0x5220u) : 0u;
    } else {
      for (int stry = 0; stry <= 1; ++stry) {
        volatile uint8_t *tpgDst = carveout.va + (kTpgSlotIova - kCamCarveoutPa);
        zizhan_cam_capture::zeroCarveout(tpgDst, 4096u);
        (void)zizhan_csid_lite_reset(&csidOps);
        zizhan_vfe_lite_wm0_start(&vfeOps, kTpgSlotIova, 128u, 1712u, stry);
        zizhan_csid_lite_start_rdi0(&csidOps, 1u, 4u, 0x3210u, 1);
        (void)zizhan_tpg_start(&tpgOps, 1364u, 128u, 4u);
        uint32_t bd = 0;
        for (unsigned ms = 0; ms < 30 && !zizhan_sleep_in_progress(); ++ms) {
          IOSleep(1);
          bd |= csid.r(0x8c);
          if (bd & 0x6u) { break; }
        }
        zizhan_tpg_stop(&tpgOps);
        zizhan_csid_lite_stop_rdi0(&csidOps);
        zizhan_vfe_lite_wm0_stop(&vfeOps);
        if (reinterpret_cast<const volatile uint32_t *>(tpgDst)[0] != 0u ||
            reinterpret_cast<const volatile uint32_t *>(tpgDst)[16] != 0u) {
          addrShifted = stry;
          break;
        }
      }
    }

    /* Power up PM8008J + sensor rails + MCLK + CCI0 master */
    vote.w(0x8, vote.r(0x8) | (1u << 6) | (1u << 7) | (1u << 8) | (1u << 9) | (1u << 15));
    if (!(wrap.r(0x62c) & 1u)) {
      wrap.w(0x61c, (wrap.r(0x61c) & ~0x1037ffu) | 1u);
      wrap.w(0x618, wrap.r(0x618) | 1u);
    }
    for (unsigned i = 0; i < 500; ++i) {
      if (!(wrap.r(0x610) & 0x80000000u)) { break; }
      IODelay(50);
    }
    if (wrap.r(0x610) & 0x80000000u) {
      teardown();
      return false;
    }
    i2c0.w(0, (i2c0.r(0) & ~0x3ffu) | (1u << 2) | 3u);
    i2c1.w(0, (i2c1.r(0) & ~0x3ffu) | (1u << 2) | 3u);
    if (!(se.r(0x48) & 1u) || !se.r(0x278)) {
      se.w(0x48, (7u << 4) | 1u);
      se.w(0x278, (10u << 20) | (11u << 10) | 26u);
    }
    pmCtx.se = &se;
    const GeniIo gio = {zizhan_cam_capture::se_rd, zizhan_cam_capture::se_wr, &se};
    uint32_t i2cCfg = 0;
    if (geni_i2c_prepare_poll(&pmCtx.g, &gio, 0x0d, &i2cCfg) != 0) {
      teardown();
      return false;
    }
    havePmI2c = true;
    zizhan_cam_capture::gpio_drive(pm_en, 1);
    zizhan_cam_capture::gpio_drive(rst, 0);
    IOSleep(4);

    const ZizhanPm8008Ops pmOps = {&pmCtx, zizhan_cam_capture::pm_rd, zizhan_cam_capture::pm_wr};
    const ZizhanPm8008Rail vioRail = {5u, 1800u};
    unsigned railsDone = 0;
    if (zizhan_pm8008_rails_on(&pmOps, &vioRail, 1, &railsDone) != 0) {
      teardown();
      return false;
    }
    zizhan_cam_capture::gpio_drive(vana, 1);
    if (haveExtraPin) zizhan_cam_capture::gpio_drive(extra, 1);
    IOSleep(1);
    if (vdigLdo) {
      const ZizhanPm8008Rail digRail = {vdigLdo, 1152u};
      if (zizhan_pm8008_rails_on(&pmOps, &digRail, 1, &railsDone) != 0) {
        teardown();
        return false;
      }
    } else {
      zizhan_cam_capture::gpio_drive(vdig, 1);
      IOSleep(1);
    }
    if (isMain766) {
      const ZizhanPm8008Rail afOisRails[2] = {{3u, 3104u}, {4u, 3104u}};
      if (zizhan_pm8008_rails_on(&pmOps, &afOisRails[0], 1, &railsDone) == 0) afLdoOn = true;
      if (zizhan_pm8008_rails_on(&pmOps, &afOisRails[1], 1, &railsDone) == 0) oisLdoOn = true;
      IOSleep(2);
    }

    if (zizhan_camcc_rcg_xo(&ccOps, mclkRcg) != 0) {
      teardown();
      return false;
    }
    if (zizhan_camcc_branch(&ccOps, mclkCbcr, 1) != 0) {
      (void)zizhan_camcc_branch(&ccOps, mclkCbcr, 0);
      teardown();
      return false;
    }
    mclkOn = true;
    mclk.w(0, (s_mclk & ~0x3ffu) | (1u << 2));
    IOSleep(2);
    zizhan_cam_capture::gpio_drive(rst, 1);
    IOSleep(10);

    if (zizhan_cci_clocks_on_for(&ccOps, 0x1312cu, 0x13144u) != 0) {
      teardown();
      return false;
    }
    cciOn = true;
    pad0.w(0, (s_pad0 & ~0x3ffu) | (1u << 2) | 3u);
    pad1.w(0, (s_pad1 & ~0x3ffu) | (1u << 2) | 3u);
    if (zizhan_cci_reset_init_m(&cciOps, cciMaster) != 0) {
      teardown();
      return false;
    }

    if (isMain766) {
      /* Probe Sony IMX766 50MP chip ID 0x0766 on CCI0 master 0 (0x1a / 0x10) */
      const uint8_t cands[] = {0x1au, 0x10u};
      bool found766 = false;
      for (uint8_t a : cands) {
        uint8_t id[2] = {0, 0};
        if (zizhan_cci_read16_m(&cciOps, 0u, a, 0x0016u, id, 2u) == 0 && id[0] == 0x07u && id[1] == 0x66u) {
          cciAddr = a;
          found766 = true;
          break;
        }
        (void)zizhan_cci_reset_init_m(&cciOps, 0u);
      }
      if (!found766) {
        IOLog("ZIZHAN_CAM_STREAM: IMX766 ID probe miss on CCI0 m0\n");
        teardown();
        return false;
      }
      initOisAndVcm(&cciOps);

      rawW = ZIZHAN_CAM_IMX766_W;
      rawH = ZIZHAN_CAM_IMX766_H;
      rawStride = ZIZHAN_CAM_IMX766_STRIDE;
      bayerOrder = ZIZHAN_BAYER_RGGB;
      zizhan_cam_ae_init(&ae, 1100u, 4600u, 512u, 3840u);

      if (zizhan_cci_write16_table_m(&cciOps, 0u, cciAddr, kZizhanImx766InitRegs,
                                     sizeof(kZizhanImx766InitRegs) / sizeof(kZizhanImx766InitRegs[0]), nullptr) != 0 ||
          zizhan_cci_write16_table_m(&cciOps, 0u, cciAddr, kZizhanImx766Mode2048x1536,
                                     sizeof(kZizhanImx766Mode2048x1536) / sizeof(kZizhanImx766Mode2048x1536[0]), nullptr) != 0) {
        IOLog("ZIZHAN_CAM_STREAM: IMX766 register table write failed\n");
        teardown();
        return false;
      }

      /* Sweep L18 C-PHY + VFE_0 WM24 canonical mode=5:
       *   v41 proved exact 0.09% ratio: 698.4 Msps drained 801 lines (801/698.4=1.147) and
       *   720.0 Msps drained 825 lines (825/720.0=1.146) with viol=0, ovf=0, crc=0 before the
       *   sensor's internal FIFO overran because IVT LLP stayed at 0x2270 (8816) for 1396.8 Msps.
       *   Doubling LLP to 0x44e0/0x5800 (<= mode[0] 0x5a40) while halving FLL keeps exact 30 fps
       *   and matches line time to 698-720 Msps so all 1536 lines drain cleanly into WM24:
       *   0: 720.0 Msps (0x030b=2, 0x030e/0f=150, prof=0), LLP=0x44e0 (2.0x), FLL=0x1230 (30 fps)
       *   1: 698.4 Msps (0x030b=4, 0x030e/0f=291, prof=0), LLP=0x44e0 (2.0x), FLL=0x1230 (30 fps)
       *   2: 698.4 Msps (0x030b=4, 0x030e/0f=291, prof=0), LLP=0x5800 (2.55x), FLL=0x0e00 (30 fps). */
      struct CphyCand {
        uint8_t prof; uint8_t settle; uint16_t lanes; int mode;
        uint16_t w; uint16_t h; uint16_t stride;
        uint8_t opSysDiv; uint8_t vtSysDiv; uint16_t opPllMult; uint16_t llp; uint16_t fll; uint16_t waitMs;
      };
      const CphyCand cphyCands[] = {
        {0u, 0x15u, 0x0210u, 5, 2048u, 1536u, 2560u, 0x02u, 0x02u, 150u, 0x44e0u, 0x1230u, 300u},
        {0u, 0x15u, 0x0210u, 5, 2048u, 1536u, 2560u, 0x04u, 0x02u, 291u, 0x5800u, 0x0e00u, 300u},
        {0u, 0x15u, 0x0210u, 5, 2048u, 1536u, 2560u, 0x04u, 0x04u, 291u, 0x2270u, 0x2460u, 350u}
      };
      const unsigned candCount = useIfe0 ? 3u : 2u;
      const unsigned startCand = (sCachedImx766Cand >= 0 && (unsigned)sCachedImx766Cand < candCount)
                                     ? (unsigned)sCachedImx766Cand
                                     : 0u;
      bool gotFirst = false;
      for (unsigned attempt = 0; attempt < candCount; ++attempt) {
        const unsigned ci = (startCand + attempt) % candCount;
        if (zizhan_sleep_in_progress()) {
          break;
        }
        (void)zizhan_cci_write16_u8_m(&cciOps, 0u, cciAddr, 0x0100u, 0x00u);
        if (attempt > 0u) {
          IOSleep(2); /* Drain any in-flight sensor packet before halting RDI0/WM24 & cycling GDSC */
        }
        zizhan_csid_lite_stop_rdi0(&csidOps);
        stopWm(&vfeOps);
        zizhan_csiphy_dphy_disable(&phyOps);
        if (attempt > 0u && useIfe0 && camcc.va) {
          (void)zizhan_camnoc_wait_ife_rdi_idle(&camnocOps);
          if (csidTop.va) {
            csidTop.w(0x000u, 0x00000001u);
          }
          if (zizhan_camcc_ife0_gdsc_reset(&ccOps) != ZizhanCamCcOk) {
            ife0ClksOn = false;
            break;
          }
          zizhan_cpas_camnoc_init_ife_rdi(&cpasOps, &camnocOps);
        }
        if (useIfe0) {
          rawW = cphyCands[ci].w;
          rawH = cphyCands[ci].h;
          rawStride = cphyCands[ci].stride;
          const uint16_t xOff = (uint16_t)((2048u - rawW) / 2u);
          const uint16_t yOff = (uint16_t)((1536u - rawH) / 2u);
          const uint16_t cit = (uint16_t)(cphyCands[ci].fll - 0x30u);
          const ZizhanCciReg8 candRegs[] = {
            {0x0303u, cphyCands[ci].vtSysDiv},  /* IVT_SYS_CLK_DIV: 2=30fps, 4=15fps */
            {0x030bu, cphyCands[ci].opSysDiv},  /* C-PHY OP_SYS_CLK_DIV: 2 or 4 */
            {0x030eu, (uint8_t)(cphyCands[ci].opPllMult >> 8)},
            {0x030fu, (uint8_t)(cphyCands[ci].opPllMult & 0xffu)},
            {0x0342u, (uint8_t)(cphyCands[ci].llp >> 8)}, /* LINE_LENGTH_PCK */
            {0x0343u, (uint8_t)(cphyCands[ci].llp & 0xffu)},
            {0x0340u, (uint8_t)(cphyCands[ci].fll >> 8)}, /* FRAME_LENGTH_LINES */
            {0x0341u, (uint8_t)(cphyCands[ci].fll & 0xffu)},
            {0x0202u, (uint8_t)(cit >> 8)},               /* COARSE_INTEGRATION_TIME */
            {0x0203u, (uint8_t)(cit & 0xffu)},
            {0x0408u, (uint8_t)(xOff >> 8)}, {0x0409u, (uint8_t)(xOff & 0xffu)},
            {0x040au, (uint8_t)(yOff >> 8)}, {0x040bu, (uint8_t)(yOff & 0xffu)},
            {0x040cu, (uint8_t)(rawW >> 8)}, {0x040du, (uint8_t)(rawW & 0xffu)},
            {0x040eu, (uint8_t)(rawH >> 8)}, {0x040fu, (uint8_t)(rawH & 0xffu)},
            {0x034cu, (uint8_t)(rawW >> 8)}, {0x034du, (uint8_t)(rawW & 0xffu)},
            {0x034eu, (uint8_t)(rawH >> 8)}, {0x034fu, (uint8_t)(rawH & 0xffu)}
          };
          (void)zizhan_cci_write16_table_m(&cciOps, 0u, cciAddr, candRegs,
                                           sizeof(candRegs) / sizeof(candRegs[0]), nullptr);
          clearSlot0DiagPages();
        }
        const uint32_t hwVer = zizhan_csiphy_cphy_enable(&phyOps, cphyCands[ci].settle, cphyCands[ci].prof);
        (void)hwVer;
        if (useIfe0 && csidTop.va) {
          /* Program CSID_TOP_IO_PATH_CFG0 = OUTPUT_IFE_EN (BIT8) | INTERNAL_CSID (BIT0) BEFORE CSID reset
           * (cam_ife_csid_hw_ver2.c:4337 cam_ife_csid_ver2_enable_core + camss-csid-680.c:303). */
          csidTop.w(0x000u, 0x00000101u);
        }
        (void)zizhan_csid_lite_reset(&csidOps);
        if (useIfe0 && csidTop.va) {
          csidTop.w(0x000u, 0x00000101u);
        }
        addrShifted = cphyCands[ci].mode;
        if (useIfe0) {
          csid.w(0x018u, 0u); /* Clear stale RUP/AUP before programming WM24 (camss-vfe.c:528) */
        }
        startWm(&vfeOps, kOvSlot0Iova);
        csiLaneAssign = cphyCands[ci].lanes;
        imageVc = 0u;
        zizhan_csid_lite_arm_diag(&csidOps, imageVc, 1);
        if (useIfe0) {
          zizhan_csid0_start_rdi0_vc_ex(&csidOps, csiphyId, 3u, csiLaneAssign, 1, imageVc,
                                        rdiModeForIfe0(addrShifted));
        } else {
          zizhan_csid_lite_start_rdi0_vc(&csidOps, csiphyId, 3u, csiLaneAssign, 0, 1, imageVc);
        }
        (void)zizhan_cci_write16_u8_m(&cciOps, 0u, cciAddr, 0x0100u, 0x01u);
        streaming = true;
        gotFirst = waitImx766Frame(useIfe0 ? cphyCands[ci].waitMs : 160u);
        if (!gotFirst && !zizhan_sleep_in_progress()) {
          ZizhanCsidSnapshot snap;
          zizhan_csid_lite_snapshot(&csidOps, &snap);
          uint8_t remapVc = 0u;
          const ZizhanCsidFail why = zizhan_csid_classify(&snap, 3u, imageVc, rawStride, &remapVc);
          logImx766Diag(ci, cphyCands[ci].prof, cphyCands[ci].settle, why, snap);
          if (useIfe0) {
            IOLog("ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG mode=%d ver=0x%x bus_ver=0x%x cgc=0x%x csid_top=0x%x top1=0x%x bus0=0x%x bus1=0x%x viol=0x%x ovf=0x%x szv=0x%x\n",
                  addrShifted, vfe.r(0x0000u), vfe.r(0x0c00u), vfe.r(0x0c08u),
                  csidTop.va ? csidTop.r(0x000u) : 0u, vfe.r(0x0048u), vfe.r(0x0c28u),
                  vfe.r(0x0c2cu), vfe.r(0x0c64u), vfe.r(0x0c68u), vfe.r(0x0c70u));
            IOLog("ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG2 mode=%d wm_cfg=0x%x wm_img=0x%x wm_cfg0=0x%x wm24_addr=0x%x st1=0x%x fifo=0x%x cur_addr=0x%x dbg1=0x%x halt_st=0x%x camif0=0x%x fmeas0=0x%x fmeas1=0x%x\n",
                  addrShifted, vfe.r(0x2600u), vfe.r(0x2604u), vfe.r(0x260cu),
                  vfe.r(0x2670u), vfe.r(0x2674u), vfe.r(0x2678u), vfe.r(0x267cu),
                  vfe.r(0x2688u), csid.r(0x568u), csid.r(0x53cu), csid.r(0x588u),
                  csid.r(0x58cu));
            uint32_t smmuFsr = 0u;
            uint64_t smmuFar = 0ull;
            smmuCtx.readFault(&smmuFsr, &smmuFar, false);
            const uint32_t smmuGfsr = smmuCtx.installed ? smmuCtx.smmu.r(0x48u) : 0u;
            __asm__ volatile("dsb sy" ::: "memory");
            const volatile uint32_t *slot0Words =
                reinterpret_cast<const volatile uint32_t *>(carveout.va + (kOvSlot0Iova - kCamCarveoutPa));
            IOLog("ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG3 mode=%d rup_clr=%u cfg1=0x%x fmc0=0x%x hc=0x%x vc=0x%x dbg0=0x%x iso=0x%x fsr=0x%x gfsr=0x%x far=0x%llx s0=0x%x/0x%x/0x%x\n",
                  addrShifted, lastRupCleared ? 1u : 0u, csid.r(0x510u), csid.r(0x580u),
                  csid.r(0x550u), csid.r(0x554u), vfe.r(0x2684u), vfe.r(0x0c5cu),
                  smmuFsr, smmuGfsr, (unsigned long long)smmuFar,
                  slot0Words[0], slot0Words[64], slot0Words[ZIZHAN_CAM_IMX766_BYTES / 8u]);
            IOLog("ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG4 mode=%d incr=0x%x cfg2=0x%x pkr=0x%x sub=0x%x/%x qch=0x%x maxwr=0x%x pri=0x%x urg=0x%x erl=0x%x/0x%x mm0=0x%x wb=0x%x/0x%x/0x%x/0x%x/0x%x\n",
                  addrShifted, vfe.r(0x2608u), vfe.r(0x2614u), vfe.r(0x2618u),
                  vfe.r(0x2630u), vfe.r(0x2634u),
                  cpasTop.va ? cpasTop.r(0x060u) : 0u,
                  camnoc.va ? camnoc.r(0x5220u) : 0u,
                  camnoc.va ? camnoc.r(0x5230u) : 0u,
                  camnoc.va ? camnoc.r(0x5238u) : 0u,
                  camnoc.va ? camnoc.r(0x2010u) : 0u,
                  camnoc.va ? camnoc.r(0x2020u) : 0u,
                  activeMm0Vote,
                  slot0Words[2560u / 4u],
                  slot0Words[4096u / 4u],
                  slot0Words[65536u / 4u],
                  slot0Words[262144u],
                  slot0Words[(ZIZHAN_CAM_IMX766_BYTES - 16u) / 4u]);
            ZizhanCamCutoffDiag cut{};
            const uint32_t curBytes = (uint32_t)rawStride * (uint32_t)rawH;
            zizhan_cam_scan_cutoff(slot0Words, curBytes, &cut);
            IOLog("ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG5 mode=%d w=%u fz=0x%x lnz=0x%x nzw=%u l0=0x%x/0x%x/0x%x/0x%x/0x%x mw0=0x%x sn=0x%x bdm=0x%x actlr=0x%x mm1=0x%x/0x%x sh1=0x%x/0x%x mc0=0x%x\n",
                  addrShifted, (unsigned)rawW, cut.first_z_off, cut.last_nz_off, cut.nz_words,
                  slot0Words[512u / 4u],
                  slot0Words[1024u / 4u],
                  slot0Words[1536u / 4u],
                  slot0Words[2048u / 4u],
                  slot0Words[(rawStride - 4u) / 4u],
                  preMaxWr,
                  camnoc.va ? camnoc.r(0x2300u) : 0u,
                  csid.r(0x090u),
                  smmuCtx.active_actlr,
                  bootMm1Vote, activeMm1Vote,
                  bootSh1Vote, activeSh1Vote,
                  activeMc0Vote);
          }
          if (why == ZIZHAN_CSID_FAIL_VC_REMAP) {
            zizhan_csid_lite_stop_rdi0(&csidOps);
            stopWm(&vfeOps);
            if (useIfe0 && camcc.va) {
              (void)zizhan_camnoc_wait_ife_rdi_idle(&camnocOps);
              if (csidTop.va) {
                csidTop.w(0x000u, 0x00000001u);
              }
              if (zizhan_camcc_ife0_gdsc_reset(&ccOps) != ZizhanCamCcOk) {
                ife0ClksOn = false;
                break;
              }
              zizhan_cpas_camnoc_init_ife_rdi(&cpasOps, &camnocOps);
            }
            if (useIfe0 && csidTop.va) {
              csidTop.w(0x000u, 0x00000101u);
            }
            (void)zizhan_csid_lite_reset(&csidOps);
            if (useIfe0 && csidTop.va) {
              csidTop.w(0x000u, 0x00000101u);
            }
            if (useIfe0) {
              csid.w(0x018u, 0u);
            }
            startWm(&vfeOps, kOvSlot0Iova);
            imageVc = remapVc;
            zizhan_csid_lite_arm_diag(&csidOps, imageVc, 1);
            if (useIfe0) {
              zizhan_csid0_start_rdi0_vc_ex(&csidOps, csiphyId, 3u, csiLaneAssign, 1, imageVc,
                                            rdiModeForIfe0(addrShifted));
            } else {
              zizhan_csid_lite_start_rdi0_vc(&csidOps, csiphyId, 3u, csiLaneAssign, 0, 1, imageVc);
            }
            gotFirst = waitImx766Frame(160u);
            if (!gotFirst) {
              zizhan_csid_lite_snapshot(&csidOps, &snap);
              logImx766Diag(ci, cphyCands[ci].prof, cphyCands[ci].settle,
                            zizhan_csid_classify(&snap, 3u, imageVc, rawStride, nullptr), snap);
              imageVc = 0u;
            }
          }
        }
        if (gotFirst) {
          sCachedImx766Cand = (int)ci;
          IOLog("ZIZHAN_CAM_STREAM: IMX766 C-PHY LOCKED ife0=%u ci=%u res=%ux%u mode=%d prof=%u settle=0x%x lanes=0x%x vc=%u rx_irq=0x%x bd=0x%x bus0=0x%x wm24=0x%x fifo=0x%x\n",
                useIfe0 ? 1u : 0u, ci, rawW, rawH, addrShifted, cphyCands[ci].prof, cphyCands[ci].settle,
                csiLaneAssign, imageVc, csid.r(0x9cu), csid.r(0x8cu), useIfe0 ? vfe.r(0x0c28u) : 0u,
                useIfe0 ? vfe.r(0x2670u) : 0u, useIfe0 ? vfe.r(0x2678u) : 0u);
          break;
        }
      }
      if (!gotFirst) {
        IOLog("ZIZHAN_CAM_STREAM: IMX766 CSIPHY0 ife0=%u rx_irq=0x%x buf_done=0x%x -> fallback to OV13B10\n",
              useIfe0 ? 1u : 0u, csid.r(0x9cu), csid.r(0x8cu));
        teardown();
        return false;
      }
      if (haveVcm) {
        runAutofocusSweep();
      }
    } else if (isFront596) {
      /* Probe IMX596 chip ID 0x0596 on CCI0 m1 (0x10 / 0x1a / 0x37) */
      const uint8_t cands[] = {0x10u, 0x1au, 0x37u};
      bool foundImx = false;
      for (uint8_t a : cands) {
        uint8_t id[2] = {0, 0};
        if (zizhan_cci_read16_m(&cciOps, 1u, a, 0x0016u, id, 2u) == 0 && id[0] == 0x05u && id[1] == 0x96u) {
          cciAddr = a;
          foundImx = true;
          break;
        }
        (void)zizhan_cci_reset_init_m(&cciOps, 1u);
      }
      if (!foundImx) {
        IOLog("ZIZHAN_CAM_STREAM: IMX596 ID probe miss, falling back cleanly\n");
        teardown();
        return false;
      }
      rawW = 1920u;
      rawH = 1080u;
      rawStride = 2400u;
      bayerOrder = ZIZHAN_BAYER_RGGB;
      /* Allow VTS extension up to ~3100 lines (~30 fps) for bright, low-noise indoor exposure. */
      zizhan_cam_ae_init(&ae, 1400u, 3100u, 512u, 3840u);

      if (zizhan_cci_write16_table_m(&cciOps, 1u, cciAddr, kZizhanImx596InitRegs,
                                     sizeof(kZizhanImx596InitRegs) / sizeof(kZizhanImx596InitRegs[0]), nullptr) != 0 ||
          zizhan_cci_write16_table_m(&cciOps, 1u, cciAddr, kZizhanImx596Mode1920x1080,
                                     sizeof(kZizhanImx596Mode1920x1080) / sizeof(kZizhanImx596Mode1920x1080[0]), nullptr) != 0) {
        IOLog("ZIZHAN_CAM_STREAM: IMX596 table write failed\n");
        teardown();
        return false;
      }
      (void)zizhan_csiphy_dphy_enable(&phyOps, 672000000ull, 400000000u, 4u);
      (void)zizhan_csid_lite_reset(&csidOps);
      zizhan_vfe_lite_wm0_start(&vfeOps, kOvSlot0Iova, rawH, rawStride, addrShifted);
      zizhan_csid_lite_start_rdi0(&csidOps, csiphyId, 4u, 0x3210u, 0);
      (void)zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x0100u, 0x01u);
      streaming = true;

      bool gotFirst = false;
      for (unsigned ms = 0; ms < 250 && !zizhan_sleep_in_progress(); ++ms) {
        IOSleep(1);
        if (csid.r(0x8cu) & 0x6u) {
          gotFirst = true;
          break;
        }
      }
      if (!gotFirst) {
        IOLog("ZIZHAN_CAM_STREAM: IMX596 CSIPHY3 rx_irq=0x%x buf_done=0x%x -> fallback to mirrored OV13B10\n",
              csid.r(0x9cu), csid.r(0x8cu));
        teardown();
        return false;
      }
    } else {
      /* Rear 0.6x Ultra-Wide OV13B10 (CSIPHY1, CCI0 m1 0x36) */
      cciAddr = ZIZHAN_CAM_OV13B10_ADDR7;
      uint8_t id[3] = {0, 0, 0};
      if (zizhan_cci_read16_m(&cciOps, 1u, cciAddr, 0x300au, id, 3u) != 0 || id[1] != 0x0du || id[2] != 0x42u) {
        IOLog("ZIZHAN_CAM_STREAM: OV13B10 ID mismatch %02x%02x%02x\n", id[0], id[1], id[2]);
        teardown();
        return false;
      }
      rawW = ZIZHAN_CAM_OV13B10_W;
      rawH = ZIZHAN_CAM_OV13B10_H;
      rawStride = ZIZHAN_CAM_OV13B10_STRIDE;
      bayerOrder = ZIZHAN_BAYER_GRBG;
      /* Allow VTS extension up to ~3160 lines (~30 fps) for bright, low-noise indoor exposure. */
      zizhan_cam_ae_init(&ae, 1400u, 3160u, 512u, 3840u);

      (void)zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x0103u, 0x01u);
      IOSleep(5);
      if (zizhan_cci_write16_table_m(&cciOps, 1u, cciAddr, kZizhanOv13b10Init1120 + 1,
                                     (sizeof(kZizhanOv13b10Init1120) / sizeof(kZizhanOv13b10Init1120[0])) - 1, nullptr) != 0 ||
          zizhan_cci_write16_table_m(&cciOps, 1u, cciAddr, kZizhanOv13b10Mode1364x768,
                                     sizeof(kZizhanOv13b10Mode1364x768) / sizeof(kZizhanOv13b10Mode1364x768[0]), nullptr) != 0) {
        teardown();
        return false;
      }
      (void)zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x5080u, 0x00u);
      (void)zizhan_csiphy_dphy_enable(&phyOps, 560000000ull, 400000000u, 4u);
      (void)zizhan_csid_lite_reset(&csidOps);
      zizhan_vfe_lite_wm0_start(&vfeOps, kOvSlot0Iova, rawH, rawStride, addrShifted);
      zizhan_csid_lite_start_rdi0(&csidOps, csiphyId, 4u, 0x3210u, 0);
      (void)zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x0100u, 0x01u);
      streaming = true;
    }

    if (zizhan_sleep_in_progress()) {
      teardown();
      return false;
    }
    IOLog("ZIZHAN_CAM_STREAM: OPEN PASS req_pos=%d hw_pos=%d res=%ux%u->%ux%u csiphy=%u cphy=%u addr=0x%x af_dac=%u\n",
          reqPos, hwPos, rawW, rawH, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H,
          csiphyId, isCphy ? 1u : 0u, cciAddr, afDac);
    return true;
  }

  void applySensorAe() {
    ZizhanCciOps cciOps = {&cci0, zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    if (hwPos == 1 || hwPos == 2) {
      /* Sony IMX766 (m0) & IMX596 (m1): 0x0340/0x0341 = FLL(VTS), 0x0202/0x0203 = lines,
       * 0x0204/0x0205 = 1024 - (262144 / gain_q8). Dynamically extend VTS for IMX596 indoor light. */
      const uint32_t ag = (ae.gain_q8 > 256u) ? (1024u - (262144u / ae.gain_q8)) : 0u;
      const uint16_t ag_clamped = (uint16_t)(ag > 960u ? 960u : ag);
      const uint16_t minVts = (hwPos == 1) ? 0x1230u : 0x0627u;
      const uint16_t vts = uint16_t((ae.exposure_lines + 24u > minVts) ? (ae.exposure_lines + 24u) : minVts);
      int rc = zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0104u, 1u);
      if (rc == 0 && hwPos == 2) {
        rc = zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0340u, uint8_t(vts >> 8));
        if (rc == 0) { rc = zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0341u, uint8_t(vts & 0xffu)); }
      }
      if (rc == 0) { rc = zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0202u, uint8_t(ae.exposure_lines >> 8)); }
      if (rc == 0) { rc = zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0203u, uint8_t(ae.exposure_lines & 0xffu)); }
      if (rc == 0) { rc = zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0204u, uint8_t(ag_clamped >> 8)); }
      if (rc == 0) { rc = zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0205u, uint8_t(ag_clamped & 0xffu)); }
      if (rc == 0) { rc = zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0104u, 0u); }
      if (rc != 0) {
        (void)zizhan_cci_reset_init_m(&cciOps, cciMaster);
      }
    } else {
      /* OV13B10: dynamically extend VTS (0x380e/0x380f) above 0x063e so indoor exposure reaches ~31 ms. */
      const uint16_t vts = uint16_t((ae.exposure_lines + 16u > 0x063eu) ? (ae.exposure_lines + 16u) : 0x063eu);
      if (zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x3208u, 0x00u) != 0 ||
          zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x380eu, uint8_t(vts >> 8)) != 0 ||
          zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x380fu, uint8_t(vts & 0xffu)) != 0 ||
          zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x3501u, uint8_t(ae.exposure_lines >> 8)) != 0 ||
          zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x3502u, uint8_t(ae.exposure_lines & 0xffu)) != 0 ||
          zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x3508u, uint8_t(ae.gain_q8 >> 8)) != 0 ||
          zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x3509u, uint8_t(ae.gain_q8 & 0xfeu)) != 0 ||
          zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x3208u, 0x10u) != 0 ||
          zizhan_cci_write16_u8_m(&cciOps, 1u, cciAddr, 0x3208u, 0xa0u) != 0) {
        (void)zizhan_cci_reset_init_m(&cciOps, 1u);
      }
    }
  }

  bool captureOneFrame(uint32_t slotIdx, bool stampQr) {
    if (__atomic_exchange_n(&gAfRequested, 0, __ATOMIC_ACQ_REL) != 0) {
      if (hwPos == 1 && haveVcm) {
        runAutofocusSweep();
        temporalValid = 0;
      }
    }

    ZizhanCamCcOps ccOps     = {&camcc,   zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps cpasOps   = {&cpasTop, zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps camnocOps = {&camnoc,  zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps csidOps   = {&csid,    zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps vfeOps    = {&vfe,     zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};

    const uint32_t dstIova = (slotIdx & 1u) ? kOvSlot1Iova : kOvSlot0Iova;

    bool done = (slotIdx == 0u) && bufDoneReady();
    if (!done) {
      if (slotIdx > 0u || useIfe0) {
        done = waitNextRawFrame(dstIova, useIfe0 ? 600u : 180u);
      } else {
        for (unsigned ms = 0; ms < 180u && !zizhan_sleep_in_progress(); ++ms) {
          IOSleep(1);
          if (bufDoneReady()) {
            done = true;
            break;
          }
        }
      }
    }
    if (!done) {
      if (zizhan_sleep_in_progress()) {
        return false;
      }
      zizhan_csid_lite_stop_rdi0(&csidOps);
      stopWm(&vfeOps);
      if (useIfe0 && camcc.va) {
        if (camnoc.va) {
          (void)zizhan_camnoc_wait_ife_rdi_idle(&camnocOps);
        }
        if (csidTop.va) {
          csidTop.w(0x000u, 0x00000001u);
        }
        if (zizhan_camcc_ife0_gdsc_reset(&ccOps) != ZizhanCamCcOk) {
          ife0ClksOn = false;
          return false;
        }
        zizhan_cpas_camnoc_init_ife_rdi(&cpasOps, &camnocOps);
      }
      if (useIfe0 && csidTop.va) {
        csidTop.w(0x000u, 0x00000101u);
      }
      (void)zizhan_csid_lite_reset(&csidOps);
      if (useIfe0 && csidTop.va) {
        csidTop.w(0x000u, 0x00000101u);
      }
      if (useIfe0) {
        csid.w(0x018u, 0u);
      }
      startWm(&vfeOps, dstIova);
      if (useIfe0) {
        zizhan_csid0_start_rdi0_vc_ex(&csidOps, csiphyId, cphyLanes, csiLaneAssign, isCphy ? 1 : 0, imageVc,
                                      rdiModeForIfe0(addrShifted));
      } else {
        zizhan_csid_lite_start_rdi0_vc(&csidOps, csiphyId, cphyLanes, csiLaneAssign, 0, isCphy ? 1 : 0, imageVc);
      }
      return false;
    }
    const uint32_t readyIova = activeIfe0ConsumedIova(dstIova);
    volatile uint8_t *rawVa = carveout.va + (readyIova - kCamCarveoutPa);

    uint32_t writeEpoch = 0u;
    IOLockLock(gLock);
    const int writeSlot = zizhan_cam_pool_acquire_write(&gFramePool, readCntvct(), readCntfrq() / 2ull, &writeEpoch);
    IOLockUnlock(gLock);
    if (writeSlot < 0 || !gFrameBuf[writeSlot]) {
      if (writeSlot >= 0) {
        IOLockLock(gLock);
        zizhan_cam_pool_cancel_write(&gFramePool, writeSlot);
        IOLockUnlock(gLock);
      }
      return false;
    }
    uint8_t *outBuf = gFrameBuf[writeSlot];

    uint8_t *bgra = outBuf + sizeof(ZizhanCamFrameHeader);
    uint16_t mean10 = 0, r10 = 0, g10 = 0, b10 = 0;
    const int mirrorX = (reqPos == 2) ? 1 : 0;
    /* CAM-04 physical sensor mount roll from live FDT (work/camera-dt/camera-dt.txt):
     *  - Rear IMX766 (hwPos=1) & OV13B10 (hwPos=4): roll = 90 deg CW (0x5a)
     *  - Front IMX596 (hwPos=2): roll = 270 deg CW (0x10e) + selfie horizontal mirror */
    int rotCwDeg = (hwPos == 2) ? 270 : 90;
    uint32_t rotOverride = 0xffffffffu;
    if (PE_parse_boot_argn("zizhan_cam_rot", &rotOverride, sizeof(rotOverride)) &&
        (rotOverride == 0u || rotOverride == 90u || rotOverride == 180u || rotOverride == 270u)) {
      rotCwDeg = int(rotOverride);
    }

    const uint64_t ispT0 = readCntvct();
    const size_t rawFrameBytes = size_t(rawStride) * size_t(rawH);
    const size_t maxRaw10 = zizhan_cam_raw10_max_payload(__atomic_load_n(&gRaw10Mode, __ATOMIC_ACQUIRE));
    const bool useRaw10 = (maxRaw10 > 0u) && !stampQr &&
                          (rawFrameBytes > 0u) && (rawFrameBytes <= maxRaw10);
    uint16_t meanLuma = 0u;
    if (useRaw10) {
      (void)zizhan_cam_raw10_stats(
          const_cast<const uint8_t *>(rawVa), rawW, rawH, rawStride,
          bayerOrder, ae.black_level, &smoothDgainQ8,
          &mean10, &r10, &g10, &b10);
      memcpy(bgra, const_cast<const uint8_t *>(rawVa), rawFrameBytes);
      meanLuma = uint16_t((mean10 > ae.black_level) ? ((mean10 - ae.black_level) >> 2) : 0u);
    } else {
      meanLuma = zizhan_cam_isp_raw10_to_bgra_calibrated(
          const_cast<const uint8_t *>(rawVa), rawW, rawH, rawStride,
          hwPos, bayerOrder, rotCwDeg, mirrorX, 0,
          ae.black_level, awbR, awbB, ae.gain_q8, 1, &smoothDgainQ8,
          bgra, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H,
          &mean10, &r10, &g10, &b10);

      if (gTemporalBuf) {
        zizhan_cam_temporal_denoise_bgra(
            bgra, gTemporalBuf, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H,
            ZIZHAN_CAM_OUT_STRIDE, ae.gain_q8, &temporalValid);
      }
      if (gPostScratchBuf) {
        zizhan_cam_postprocess_bgra(
            bgra, gPostScratchBuf, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H,
            ZIZHAN_CAM_OUT_STRIDE, ae.gain_q8);
      }
    }
    const uint64_t ispUs = ((readCntvct() - ispT0) * 1000000ull) / readCntfrq();

    uint16_t flags = ZIZHAN_CAM_FLAG_OPTICAL;
    if (hwPos != reqPos) { flags |= ZIZHAN_CAM_FLAG_FALLBACK; }
    if (hwPos == 1) { flags |= ZIZHAN_CAM_FLAG_MAIN_IMX766; }
    if (afLocked) { flags |= ZIZHAN_CAM_FLAG_AF_LOCKED; }
    if (useRaw10) { flags |= ZIZHAN_CAM_FLAG_RAW10; }
    if (stampQr) {
      zizhan_cam_stamp_test_qr(bgra, ZIZHAN_CAM_OUT_W, ZIZHAN_CAM_OUT_H);
      flags |= ZIZHAN_CAM_FLAG_QR_STAMP;
    }

    uint16_t tgtR = 256u, tgtB = 256u, priorR = 256u, priorB = 256u;
    zizhan_cam_awb_prior(hwPos, &priorR, &priorB);
    zizhan_cam_awb_gains_prior(r10, g10, b10, ae.black_level, priorR, priorB, &tgtR, &tgtB);
    zizhan_cam_awb_clamp_locus(hwPos, &tgtR, &tgtB);
    awbR = uint16_t((uint32_t(awbR) * 3u + tgtR) >> 2);
    awbB = uint16_t((uint32_t(awbB) * 3u + tgtB) >> 2);
    if ((slotIdx % 3u) == 2u && zizhan_cam_ae_step(&ae, mean10)) {
      applySensorAe();
    }
    if (slotIdx == 15u || (slotIdx > 0u && (slotIdx % 45u) == 0u)) {
      IOLog("ZIZHAN_CAM_ISP: req=%d hw=%d raw10=%u isp_us=%llu raw_rgb=%u/%u/%u mean10=%u luma8=%u exp=%u gain_q8=%u awb=%u/%u dgain_q8=%u\n",
            reqPos, hwPos, useRaw10 ? 1u : 0u, (unsigned long long)ispUs,
            r10, g10, b10, mean10, meanLuma, ae.exposure_lines, ae.gain_q8, awbR, awbB, smoothDgainQ8);
    }

    uint64_t tsNs = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &tsNs);

    ZizhanCamFrameHeader hdr{};
    hdr.magic          = ZIZHAN_CAM_MAGIC;
    hdr.version        = ZIZHAN_CAM_VERSION;
    hdr.sensor_pos     = uint16_t(reqPos);
    hdr.width          = useRaw10 ? rawW : ZIZHAN_CAM_OUT_W;
    hdr.height         = useRaw10 ? rawH : ZIZHAN_CAM_OUT_H;
    hdr.stride         = useRaw10 ? rawStride : ZIZHAN_CAM_OUT_STRIDE;
    hdr.exposure_lines = ae.exposure_lines;
    hdr.analog_gain_q8 = ae.gain_q8;
    hdr.awb_r_q8       = awbR;
    hdr.awb_b_q8       = awbB;
    hdr.mean_raw10     = mean10;
    hdr.mean_luma8     = meanLuma;
    hdr.flags          = flags;
    hdr.af_dac         = afDac;
    hdr.timestamp_ns   = tsNs;
    if (useRaw10) {
      zizhan_cam_hdr_pack_raw10_meta(&hdr, hwPos, bayerOrder, rotCwDeg, mirrorX, ae.black_level, smoothDgainQ8);
    }

    const size_t slotTotal = zizhan_cam_slot_total_bytes(useRaw10 ? 1 : 0, rawFrameBytes);
    uint32_t seq = 0u;
    IOLockLock(gLock);
    const int published = zizhan_cam_pool_publish_write(&gFramePool, writeSlot, writeEpoch, &seq);
    if (published) {
      hdr.seq = seq;
      memcpy(outBuf, &hdr, sizeof(hdr));
      gFrameSlotTotal[writeSlot] = slotTotal;
      __asm__ volatile("dmb ishst" ::: "memory");
    }
    IOLockUnlock(gLock);
    return published != 0;
  }

  void teardown() {
    ZizhanCamCcOps ccOps     = {&camcc,  zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps phyOps    = {&csiphy, zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps camnocOps = {&camnoc, zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps csidOps   = {&csid,   zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCamCcOps vfeOps    = {&vfe,    zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};
    ZizhanCciOps   cciOps    = {&cci0,   zizhan_cam_capture::mmio_rd, zizhan_cam_capture::mmio_wr, zizhan_cam_capture::mmio_pause, 2000};

    if (streaming && cci0.va) {
      (void)zizhan_cci_write16_u8_m(&cciOps, cciMaster, cciAddr, 0x0100u, 0x00u);
      IOSleep(2);
    }
    if (csid.va) { zizhan_csid_lite_stop_rdi0(&csidOps); }
    if (vfe.va) { stopWm(&vfeOps); }
    if (useIfe0 && camnoc.va) { (void)zizhan_camnoc_wait_ife_rdi_idle(&camnocOps); }
    if (useIfe0 && csidTop.va) { csidTop.w(0x000u, 0x00000001u); }
    if (csiphy.va) { zizhan_csiphy_dphy_disable(&phyOps); }
    streaming = false;

    if (rst.va) { zizhan_cam_capture::gpio_drive(rst, 0); }
    if (pinsSaved) {
      if (mclk.va) { mclk.w(0, s_mclk); }
      if (pad0.va) { pad0.w(0, s_pad0); }
      if (pad1.va) { pad1.w(0, s_pad1); }
    }

    if (cciOn && camcc.va) {
      (void)zizhan_camcc_branch(&ccOps, 0x13144u, 0);
      cciOn = false;
    }
    if (mclkOn && camcc.va) {
      (void)zizhan_camcc_branch(&ccOps, mclkCbcr, 0);
      mclkOn = false;
    }
    if (phy0ClksOn && camcc.va) {
      (void)camccCsiphy0(&ccOps, false);
      phy0ClksOn = false;
    }
    if (phy3ClksOn && camcc.va) {
      (void)camccCsiphy3(&ccOps, false);
      phy3ClksOn = false;
    }
    if (ife0ClksOn && camcc.va) {
      zizhan_camcc_ife0_clocks_off(&ccOps);
      ife0ClksOn = false;
    }
    if (ispClksOn && camcc.va) {
      zizhan_camcc_isp_clocks_off(&ccOps);
      (void)zizhan_camcc_gdsc(&ccOps, ZizhanCamCcTitanGdscr, 0);
      ispClksOn = false;
    }
    releaseIfe0Rpmh();
    if (havePmI2c) {
      const ZizhanPm8008Ops pmOps = {&pmCtx, zizhan_cam_capture::pm_rd, zizhan_cam_capture::pm_wr};
      if (oisLdoOn) { (void)zizhan_pm8008_enable(&pmOps, 4u, 0); oisLdoOn = false; }
      if (afLdoOn)  { (void)zizhan_pm8008_enable(&pmOps, 3u, 0); afLdoOn = false; }
      if (vdigLdo) {
        (void)zizhan_pm8008_enable(&pmOps, vdigLdo, 0);
      } else if (vdig.va) {
        zizhan_cam_capture::gpio_drive(vdig, 0);
      }
      if (haveExtraPin && extra.va) { zizhan_cam_capture::gpio_drive(extra, 0); }
      if (vana.va) { zizhan_cam_capture::gpio_drive(vana, 0); }
      (void)zizhan_pm8008_enable(&pmOps, 5u, 0);
      havePmI2c = false;
    }
    smmuCtx.teardown();

    if (pinsSaved) {
      if (pm_en.va) { pm_en.w(4, s_pm_io); pm_en.w(0, s_pm); }
      if (vana.va) { vana.w(0, s_vana); }
      if (haveExtraPin && extra.va) { extra.w(0, s_extra); }
      if (vdig.va) { vdig.w(0, s_vdig); }
      if (rst.va) { rst.w(0, s_rst); }
      if (i2c0.va) { i2c0.w(0, s_i2c0); }
      if (i2c1.va) { i2c1.w(0, s_i2c1); }
      pinsSaved = false;
    }
    if (gccSaved && gccCam.va) {
      gccCam.w(0x020, s_gcc_xo);
      gccCam.w(0x018, s_gcc_sf);
      gccCam.w(0x010, s_gcc_hf);
      gccCam.w(0x004, s_gcc_ahb);
      gccSaved = false;
    }

    pm_en.close(); vana.close(); extra.close(); vdig.close(); mclk.close(); rst.close();
    pad0.close(); pad1.close(); i2c0.close(); i2c1.close();
    carveout.close(); vfe.close(); csid.close(); csidTop.close(); camnoc.close(); cpasTop.close();
    tpg1.close(); csiphy.close();
    cci0.close(); camcc.close(); se.close(); wrap.close(); vote.close(); gccCam.close();
    haveVcm = false;
    afLocked = false;
    afDac = 0u;
    useIfe0 = false;
    lastRupCleared = false;
    bootMm1Vote = 0u;
    bootSh1Vote = 0u;
    preMaxWr = 0u;
  }
};

static int modeToWantPos(int mode) {
  if (mode == ZIZHAN_CAM_CMD_FRONT) { return 2; }
  if (mode == ZIZHAN_CAM_CMD_ULTRA) { return 4; }
  return 1; /* ZIZHAN_CAM_CMD_BACK or ZIZHAN_CAM_CMD_BACK_QR -> 1x Main IMX766 */
}

static void streamWorker(void *, wait_result_t) {
  thread_set_thread_name(current_thread(), "zizhan_cam");
  for (;;) {
    int mode = __atomic_load_n(&gDesiredMode, __ATOMIC_ACQUIRE);
    const uint64_t lease = __atomic_load_n(&gLeaseUntilTicks, __ATOMIC_ACQUIRE);
    if (mode <= 0 || readCntvct() >= lease || zizhan_sleep_in_progress()) {
      __atomic_store_n(&gActiveSensor, 0, __ATOMIC_RELEASE);
      IOSleep(40);
      continue;
    }

    bool allocOk = true;
    for (unsigned i = 0; i < ZIZHAN_CAM_FRAME_SLOTS; ++i) {
      if (!gFrameBuf[i]) {
        gFrameBuf[i] = static_cast<uint8_t *>(IOMallocData(ZIZHAN_CAM_TOTAL_XL_BYTES));
        gFrameSlotTotal[i] = ZIZHAN_CAM_TOTAL_BYTES;
      }
      if (!gFrameBuf[i]) {
        allocOk = false;
      }
    }
    if (!gTemporalBuf) {
      gTemporalBuf = static_cast<uint8_t *>(IOMallocData(ZIZHAN_CAM_OUT_BYTES));
    }
    if (!gPostScratchBuf) {
      gPostScratchBuf = static_cast<uint8_t *>(IOMallocData(ZIZHAN_CAM_OUT_BYTES));
    }
    if (!allocOk) {
      IOSleep(200);
      continue;
    }

    const int wantPos = modeToWantPos(mode);
    uint32_t forceUltra = 0u;
    (void)PE_parse_boot_argn("zizhan_cam_force_ultra", &forceUltra, sizeof(forceUltra));
    uint32_t ife0Boot = 0u;
    (void)PE_parse_boot_argn("zizhan_cam_ife0", &ife0Boot, sizeof(ife0Boot));

    uint32_t localLoops = 0, publishedFrames = 0;
    int openedHwPos = 0;
    bool openFailed = false;
    {
      struct CamBusyScope {
        CamBusyScope() { zizhan_cam_note_hw_busy(1); }
        ~CamBusyScope() { zizhan_cam_note_hw_busy(-1); }
      } busyScope;

      StreamSession sess;
      sess.reqPos = wantPos;
      const bool skipMain766 = (wantPos == 1) && ((forceUltra == 1u) || (ife0Boot == 0u));
      bool opened = sess.openHardware(skipMain766 ? 4 : wantPos);
      if (!opened && !zizhan_sleep_in_progress() && (wantPos == 1 || wantPos == 2)) {
        /* Resilient fallback to OV13B10 if IMX766 C-PHY or IMX596 didn't stream */
        sess.reqPos = wantPos;
        opened = sess.openHardware(4);
        sess.reqPos = wantPos;
      }
      if (!opened) {
        sess.teardown();
        openFailed = true;
      } else {
        openedHwPos = sess.hwPos;
        __atomic_store_n(&gActiveSensor, sess.hwPos, __ATOMIC_RELEASE);
        while (!zizhan_sleep_in_progress()) {
          const int curMode = __atomic_load_n(&gDesiredMode, __ATOMIC_ACQUIRE);
          const uint64_t curLease = __atomic_load_n(&gLeaseUntilTicks, __ATOMIC_ACQUIRE);
          if (curMode <= 0 || readCntvct() >= curLease || modeToWantPos(curMode) != wantPos) {
            break;
          }
          uint32_t qrBoot = 0;
          (void)PE_parse_boot_argn("zizhan_cam_qr_overlay", &qrBoot, sizeof(qrBoot));
          const bool stampQr = (curMode == ZIZHAN_CAM_CMD_BACK_QR) || (qrBoot == 1u && sess.reqPos != 2);
          if (sess.captureOneFrame(localLoops++, stampQr)) {
            ++publishedFrames;
            IOSleep(32);
          } else {
            IOSleep(10);
          }
        }
        sess.teardown();
        __atomic_store_n(&gActiveSensor, 0, __ATOMIC_RELEASE);
      }
    }

    if (openFailed) {
      if (!zizhan_sleep_in_progress()) {
        IOLog("ZIZHAN_CAM_STREAM: open failed want_pos=%d; cooling down 500ms\n", wantPos);
        IOSleep(500);
      }
      continue;
    }

    IOLockLock(gLock);
    const int postMode = __atomic_load_n(&gDesiredMode, __ATOMIC_RELAXED);
    const uint64_t postLease = __atomic_load_n(&gLeaseUntilTicks, __ATOMIC_RELAXED);
    if (postMode <= 0 || readCntvct() >= postLease || zizhan_sleep_in_progress()) {
      zizhan_cam_pool_invalidate(&gFramePool);
    }
    IOLockUnlock(gLock);
    IOLog("ZIZHAN_CAM_STREAM: CLOSED want_pos=%d hw_pos=%d frames=%u loops=%u rails_off=1\n",
          wantPos, openedHwPos, publishedFrames, localLoops);
  }
}

static int camCtrl(int cmd) {
  if (!gLock) {
    return ENXIO;
  }
  if (cmd == ZIZHAN_CAM_CMD_QUERY) {
    IOLockLock(gLock);
    const uint32_t seq = gFramePool.published_seq;
    IOLockUnlock(gLock);
    const uint32_t act = uint32_t(__atomic_load_n(&gActiveSensor, __ATOMIC_ACQUIRE)) & 0xfu;
    const uint32_t oview = zizhan_outer_active_view ? (zizhan_outer_active_view() & 3u) : 0u;
    const uint32_t closed = (zizhan_outer_lid_closed && zizhan_outer_lid_closed() != 0) ? 1u : 0u;
    return int(((seq & 0x00ffffffu) << 8) | (closed << 6) | (oview << 4) | act);
  }
  if (cmd == ZIZHAN_CAM_CMD_AF) {
    __atomic_store_n(&gAfRequested, 1, __ATOMIC_RELEASE);
    return 0;
  }
  if (cmd >= 0x101 && cmd <= 0x107) {
    return zizhan_haptics::trigger(cmd - 0x100) == 0 ? 0 : EIO;
  }
  if (cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER || cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER) {
    const int rcv = (cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER) ? 1 : 0;
    zizhan_audio_set_receiver_mode(rcv);
    IOLog("ZIZHAN_RECEIVER_MODE: mode=%s (%d)\n", rcv ? "earpiece-top-0x40" : "stereo-speaker", rcv);
    return 0;
  }
  if (cmd == ZIZHAN_CAM_CMD_RAW10_OFF || cmd == ZIZHAN_CAM_CMD_RAW10_ON || cmd == ZIZHAN_CAM_CMD_RAW10_XL) {
    int modeVal = 0;
    if (cmd == ZIZHAN_CAM_CMD_RAW10_XL) {
      modeVal = 2;
    } else if (cmd == ZIZHAN_CAM_CMD_RAW10_ON) {
      modeVal = 1;
    }
    __atomic_store_n(&gRaw10Mode, modeVal, __ATOMIC_RELEASE);
    IOLog("ZIZHAN_CAM_STREAM: raw10_mode=%d\n", modeVal);
    return 0;
  }
  if (cmd < 0 || cmd > 4) {
    return EINVAL;
  }
  uint32_t streamEn = 1u;
  (void)PE_parse_boot_argn("zizhan_cam_stream", &streamEn, sizeof(streamEn));
  if (streamEn == 0u) {
    return ENXIO;
  }

  IOLockLock(gLock);
  if (cmd == ZIZHAN_CAM_CMD_OFF) {
    __atomic_store_n(&gDesiredMode, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&gLeaseUntilTicks, 0ull, __ATOMIC_RELEASE);
    __atomic_store_n(&gAfRequested, 0, __ATOMIC_RELEASE);
    zizhan_cam_pool_invalidate(&gFramePool);
    IOLockUnlock(gLock);
    return 0;
  }
  const int prevMode = __atomic_load_n(&gDesiredMode, __ATOMIC_RELAXED);
  if (prevMode <= 0 || modeToWantPos(prevMode) != modeToWantPos(cmd)) {
    __atomic_store_n(&gAfRequested, 0, __ATOMIC_RELEASE);
    zizhan_cam_pool_invalidate(&gFramePool);
  }
  const uint64_t leaseTicks = (readCntfrq() * 7ull) / 2ull; /* 3.5 second crash-safe lease */
  __atomic_store_n(&gLeaseUntilTicks, readCntvct() + leaseTicks, __ATOMIC_RELEASE);
  __atomic_store_n(&gDesiredMode, cmd, __ATOMIC_RELEASE);
  if (!gThreadRunning) {
    thread_t th = THREAD_NULL;
    if (kernel_thread_start(streamWorker, nullptr, &th) == KERN_SUCCESS) {
      thread_deallocate(th);
      gThreadRunning = true;
    }
  }
  IOLockUnlock(gLock);
  return 0;
}

static size_t camFrame(void *dst, size_t max_bytes, size_t offset) {
  if (!gLock) {
    return 0u;
  }
  if (!dst) {
    IOLockLock(gLock);
    size_t total = 0u;
    if (gFramePool.published_slot >= 0 && gFramePool.published_slot < ZIZHAN_CAM_FRAME_SLOTS &&
        gFramePool.published_seq != 0u) {
      total = gFrameSlotTotal[gFramePool.published_slot];
      if (total == 0u || total > ZIZHAN_CAM_TOTAL_XL_BYTES) {
        total = ZIZHAN_CAM_TOTAL_BYTES;
      }
    }
    IOLockUnlock(gLock);
    return total;
  }
  if (offset >= ZIZHAN_CAM_TOTAL_XL_BYTES) {
    return 0u;
  }

  constexpr size_t kSysctlChunkBytes = 16384u;
  const uintptr_t readerId = reinterpret_cast<uintptr_t>(current_thread());
  const uint64_t nowTicks = readCntvct();
  const uint64_t maxPinTicks = readCntfrq() / 2ull;

  int slot = -1;
  IOLockLock(gLock);
  size_t pubTotal = ZIZHAN_CAM_TOTAL_BYTES;
  if (gFramePool.published_slot >= 0 && gFramePool.published_slot < ZIZHAN_CAM_FRAME_SLOTS) {
    const size_t st = gFrameSlotTotal[gFramePool.published_slot];
    if (st > 0u && st <= ZIZHAN_CAM_TOTAL_XL_BYTES) {
      pubTotal = st;
    }
  }
  size_t avail = zizhan_cam_pool_begin_read(&gFramePool, readerId, offset, max_bytes,
                                            pubTotal, kSysctlChunkBytes,
                                            nowTicks, maxPinTicks, &slot);
  if (avail > 0u && slot >= 0 && slot < ZIZHAN_CAM_FRAME_SLOTS) {
    const size_t slotLen = (gFrameSlotTotal[slot] > 0u && gFrameSlotTotal[slot] <= ZIZHAN_CAM_TOTAL_XL_BYTES)
                               ? gFrameSlotTotal[slot]
                               : ZIZHAN_CAM_TOTAL_BYTES;
    if (offset >= slotLen) {
      for (unsigned ri = 0u; ri < ZIZHAN_CAM_MAX_READERS; ++ri) {
        if (gFramePool.readers[ri].active && gFramePool.readers[ri].reader_id == readerId) {
          zizhan_cam_pool_release_reader_idx(&gFramePool, ri);
        }
      }
      zizhan_cam_pool_end_read(&gFramePool, slot);
      avail = 0u;
      slot = -1;
    } else if (offset + avail > slotLen) {
      avail = slotLen - offset;
    }
  }
  const uint8_t *src = (avail > 0u && slot >= 0 && slot < ZIZHAN_CAM_FRAME_SLOTS) ? gFrameBuf[slot] : nullptr;
  if (!src && avail > 0u) {
    for (unsigned ri = 0u; ri < ZIZHAN_CAM_MAX_READERS; ++ri) {
      if (gFramePool.readers[ri].active && gFramePool.readers[ri].reader_id == readerId) {
        zizhan_cam_pool_release_reader_idx(&gFramePool, ri);
      }
    }
    zizhan_cam_pool_end_read(&gFramePool, slot);
    avail = 0u;
    slot = -1;
  }
  IOLockUnlock(gLock);

  if (avail > 0u && src) {
    memcpy(dst, src + offset, avail);
    IOLockLock(gLock);
    zizhan_cam_pool_end_read(&gFramePool, slot);
    IOLockUnlock(gLock);
  }
  return avail;
}

static void start() {
  if (!gLock) {
    gLock = IOLockAlloc();
  }
  if (!gLock) {
    return;
  }
  uint32_t raw10Boot = 0u;
  (void)zizhan_daily::arg("zizhan_cam_raw10", &raw10Boot, zizhan_daily::kCamRaw10);
  __atomic_store_n(&gRaw10Mode, raw10Boot ? 1 : 0, __ATOMIC_RELEASE);
  zizhan_cam_pool_init(&gFramePool);
  zizhan_cam_register(camCtrl, camFrame);
  IOLog("ZIZHAN_CAM_STREAM: registered 960x720 3-camera + AF + haptics + receiver sysctl service (idle=0mW raw10=%u)\n",
        raw10Boot ? 1u : 0u);
}

} // namespace zizhan_cam_stream

extern "C" void zizhan_cam_note_hw_busy(int delta) {
  __atomic_fetch_add(&zizhan_cam_stream::gCamHwInFlight, delta, __ATOMIC_ACQ_REL);
}

extern "C" int zizhan_cam_sleep_busy(void) {
  using namespace zizhan_cam_stream;
  const int inFlight = __atomic_load_n(&gCamHwInFlight, __ATOMIC_ACQUIRE);
  const int active = __atomic_load_n(&gActiveSensor, __ATOMIC_ACQUIRE);
  const int desired = zizhan_sleep_in_progress() ? 0 : __atomic_load_n(&gDesiredMode, __ATOMIC_ACQUIRE);
  const uint64_t lease = __atomic_load_n(&gLeaseUntilTicks, __ATOMIC_ACQUIRE);
  return zizhan_cam_is_sleep_busy(inFlight, active, desired, readCntvct(), lease);
}
