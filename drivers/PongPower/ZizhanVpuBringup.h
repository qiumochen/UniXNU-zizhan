/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 P1 (VPU-01): XNU kernel hardware bridge for opt-in zizhan_vpu_probe=2 on Xiaomi MIX Fold 2
 * (zizhan, SM8475 Iris2 vidc@0x0aa00000, PAS ID 9, video_region@0x85700000 + 0x700000).
 *
 * Implements ZizhanVpuProbeOps over verified UniXNU-zizhan primitives:
 *   - Dynamic RPMh votes on APSS DRV2 (mmcx.lvl / mxc.lvl / shared cx.lvl / MM0), restoring prior
 *     DRV2 requests or zizhan DT init floors (SVS_L1=192 on mmcx/mxc, LOW_SVS=64 on cx; never 0);
 *   - MMIO windows for GCC_VIDEO_BCR (0x00142000), VIDEO_CC (0x0aaf0000) and VIDC (0x0aa00000);
 *   - APPS SMMU (0x15000000) non-pixel SID 0x2180 (mask 0x0400, ASID 0x2180) 4K stage-1 mapping of
 *     4 MiB UC_REGION (0x25800000, including 8 KiB SFR at +0x3fe000 = 0x25bfe000) under
 *     pong_smmu_lease_lock + page-table & queueBuf physical-page quarantine guard;
 *   - QCOM SCM/PAS (PAS 9: INIT_IMAGE -> MEM_SETUP -> WC load + dsb sy -> MANDATORY unmap ->
 *     AUTH_AND_RESET -> MP_VIDEO_VAR -> HFI_CMD_INIT + IMAGE_VERSION -> Step 10 PAS_SHUTDOWN(9)
 *     before two-phase MVS0/MVS0C power-off + Debug Bridge LPI 0x7->0x0 -> SMMU unmap -> RPMh
 *     floor restore) under ZizhanSleep hardware-busy protection.
 *
 * Strictly bounded one-shot probe; never panics, never touches hardware unless zizhan_vpu_probe=2. */
#ifndef ZIZHAN_VPU_BRINGUP_H
#define ZIZHAN_VPU_BRINGUP_H

#include <IOKit/IOLib.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IORegistryEntry.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <libkern/c++/OSData.h>
#include <kern/thread.h>
#include <sys/errno.h>
#include <sys/fcntl.h>
#include <sys/kauth.h>
#include <sys/param.h>
#include <sys/proc.h>
#include <sys/systm.h>
#include <sys/uio.h>
#include <sys/vnode.h>
#include <pexpert/pexpert.h>

#include "QcomMdt.h"
#include "QcomRpmh.h"
#include "QcomScm.h"
#include "ZizhanCamSafety.h"
#include "ZizhanRpmhReceipt.h"
#include "ZizhanVpuPlan.h"
#include "ZizhanVpuDecodePlan.h"
#include "ZizhanVpuEncodePlan.h"
#include "ZizhanVpuFw.h"
#include "../PongAdreno/ArmSmmu4K/ArmSmmu4KProgram.h"

extern "C" bool pong_rpmh_vote(uint32_t address, uint32_t value);
extern "C" bool pong_smmu_lease_lock(void);
extern "C" void pong_smmu_lease_unlock(void);
extern "C" bool pong_ufs_ready(void);
extern "C" int zizhan_display_power_state(void);
extern "C" void zizhan_cam_note_hw_busy(int delta);
extern "C" int zizhan_sleep_in_progress(void);

namespace zizhan_vpu_bringup {

constexpr uint64_t kCmdDbPa             = 0x80860000ULL;
constexpr size_t   kCmdDbBytes          = 0x20000u;
constexpr uint64_t kRscDrv2Pa           = 0x17a20000ULL;
constexpr size_t   kRscDrv2Bytes        = 0x10000u;
constexpr unsigned kTcs0Base            = 0x0d00u;
constexpr unsigned kTcsCmdStride        = 20u;

constexpr uint32_t kQueueIova           = ZIZHAN_VPU_IOVA_BASE; /* 0x25800000 */
constexpr size_t   kQueuePagesMax       = ZIZHAN_IRIS_UC_REGION_SIZE / 4096u; /* 1024 */
constexpr size_t   kSmmuTableBytes      = 65536u; /* 16 x 4K pages (L1+L2+2xL3 uses 4 pages) */
constexpr size_t   kSmmuTablePages      = kSmmuTableBytes / 4096u;
constexpr size_t   kSmmuMaxRanges       = kQueuePagesMax;
constexpr size_t   kSmmuTableBytesP3    = 131072u; /* 32 x 4K pages for probe=3 queue + decode IOVAs */
constexpr size_t   kSmmuTablePagesP3    = kSmmuTableBytesP3 / 4096u;
constexpr size_t   kDecodePagesMax      = 6144u;
constexpr size_t   kSmmuMaxRangesP3     = 7168u;
constexpr size_t   kEncodePagesMax      = 1024u;
constexpr size_t   kEncodeSpansMax      = 1088u;
constexpr size_t   kSmmuMaxRangesP5     = 8256u;
constexpr size_t   kFwBounceBytes       = 65536u;

constexpr uint32_t kMmioPollLimit       = 5000u;
constexpr uint32_t kHfiPollLimit        = 200u;  /* 200 * 5 ms = 1000 ms bounded HFI init wait */

static volatile uint32_t gProbe2Started = 0u;
static volatile uint32_t gProbeHwBusy = 0u;
static volatile uint32_t gVpuSmmuQuarantined = 0u;
static volatile uint32_t gVpuSecArpQuarantined = 0u; /* Phase 5A: secure ARP pages pinned */

struct MmioWin {
  IOMemoryMap *map = nullptr;
  volatile uint8_t *va = nullptr;
  size_t len = 0u;

  bool open(uint64_t base, size_t bytes, IOOptionBits cache = kIOMapInhibitCache) {
    close();
    IODeviceMemory *m = IODeviceMemory::withRange(base, bytes);
    map = m ? m->map(kIOMapAnywhere | cache) : nullptr;
    if (m) {
      m->release();
    }
    va = map ? reinterpret_cast<volatile uint8_t *>(map->getVirtualAddress()) : nullptr;
    if (!va && map) {
      map->release();
      map = nullptr;
    }
    len = va ? bytes : 0u;
    return va != nullptr;
  }

  uint32_t r32(size_t at) const {
    const uint32_t v = *reinterpret_cast<const volatile uint32_t *>(va + at);
    __asm__ volatile("dmb oshld" ::: "memory");
    return v;
  }

  void w32(size_t at, uint32_t v) {
    __asm__ volatile("dmb oshst" ::: "memory");
    *reinterpret_cast<volatile uint32_t *>(va + at) = v;
    __asm__ volatile("dsb sy" ::: "memory");
  }

  void close() {
    if (map) {
      map->release();
      map = nullptr;
    }
    va = nullptr;
    len = 0u;
  }
};

static uint32_t mmioReadCb(void *ctx, uint32_t off) {
  auto *w = static_cast<MmioWin *>(ctx);
  if (!w || !w->va || (off & 3u) != 0u || static_cast<size_t>(off) + 4u > w->len) {
    return 0u;
  }
  return w->r32(off);
}

static void mmioWriteCb(void *ctx, uint32_t off, uint32_t val) {
  auto *w = static_cast<MmioWin *>(ctx);
  if (!w || !w->va || (off & 3u) != 0u || static_cast<size_t>(off) + 4u > w->len) {
    return;
  }
  w->w32(off, val);
}

static void delayUsHelper(uint32_t us) {
  if (us >= 2000u) {
    IOSleep(us / 1000u);
  } else if (us > 0u) {
    IODelay(us);
  }
}

static void mmioDelayCb(void *, uint32_t us) {
  delayUsHelper(us);
}

static void cleanToPoc(const void *start, size_t length) {
  if (!start || length == 0u) {
    return;
  }
  uint64_t ctr = 0ULL;
  __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
  uintptr_t line = static_cast<uintptr_t>(4u) << ((ctr >> 16) & 15u);
  if (line < 16u || line > 256u) {
    line = 64u;
  }
  const uintptr_t begin = reinterpret_cast<uintptr_t>(start) & ~(line - 1u);
  const uintptr_t end = reinterpret_cast<uintptr_t>(start) + length;
  for (uintptr_t a = begin; a < end; a += line) {
    __asm__ volatile("dc civac, %0" :: "r"(a) : "memory");
  }
  __asm__ volatile("dsb sy" ::: "memory");
}

static void cleanOnlyToPoc(const void *start, size_t length) {
  if (!start || length == 0u) {
    return;
  }
  uint64_t ctr = 0ULL;
  __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
  uintptr_t line = static_cast<uintptr_t>(4u) << ((ctr >> 16) & 15u);
  if (line < 16u || line > 256u) {
    line = 64u;
  }
  const uintptr_t begin = reinterpret_cast<uintptr_t>(start) & ~(line - 1u);
  const uintptr_t end = reinterpret_cast<uintptr_t>(start) + length;
  for (uintptr_t a = begin; a < end; a += line) {
    __asm__ volatile("dc cvac, %0" :: "r"(a) : "memory");
  }
  __asm__ volatile("dsb sy" ::: "memory");
}

static void cleanInputPocCb(void *, const volatile void *va, size_t bytes) {
  cleanOnlyToPoc(const_cast<const void *>(va), bytes);
}

static void invalidateOutputPocCb(void *, const volatile void *va, size_t bytes) {
  cleanToPoc(const_cast<const void *>(va), bytes);
}

struct ScmReply {
  uint32_t fn = 0u;
  int64_t x0 = -1LL;
  uint64_t x1 = 0ULL;
  uint64_t x2 = 0ULL;
  uint64_t x3 = 0ULL;
};

static ScmReply scmCall4(uint32_t svc, uint32_t cmd, uint32_t arginfo,
                         uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                         bool retryBusy) {
  const uint32_t fnId = qcom_scm_fn(svc, cmd);
  ScmReply rep = {fnId, -1LL, 0ULL, 0ULL, 0ULL};
  const unsigned maxBusy = retryBusy ? 20u : 1u;

  for (unsigned busy = 0u; busy < maxBusy; ++busy) {
    uint64_t fn = fnId;
    uint64_t session = 0ULL;
    for (unsigned resumes = 0u; resumes < 100000u; ++resumes) {
      register uint64_t x0 __asm__("x0") = fn;
      register uint64_t x1 __asm__("x1") = arginfo;
      register uint64_t x2 __asm__("x2") = a0;
      register uint64_t x3 __asm__("x3") = a1;
      register uint64_t x4 __asm__("x4") = a2;
      register uint64_t x5 __asm__("x5") = a3;
      register uint64_t x6 __asm__("x6") = session;
      register uint64_t x7 __asm__("x7") = 0ULL;
      __asm__ volatile("smc #0"
                       : "+r"(x0), "+r"(x1), "+r"(x2), "+r"(x3),
                         "+r"(x4), "+r"(x5), "+r"(x6), "+r"(x7)
                       :
                       : "x8", "x9", "x10", "x11", "x12", "x13",
                         "x14", "x15", "x16", "x17", "memory");
      rep.x0 = static_cast<int64_t>(x0);
      rep.x1 = x1;
      rep.x2 = x2;
      rep.x3 = x3;
      if (rep.x0 != QCOM_SCM_INTERRUPTED) {
        break;
      }
      fn = QCOM_SCM_INTERRUPTED;
      session = x6;
    }
    if (!retryBusy || rep.x0 != QCOM_SCM_V2_EBUSY) {
      break;
    }
    IOSleep(30u);
  }
  return rep;
}

static bool boardIsZizhan() {
  IORegistryEntry *node = IORegistryEntry::fromPath("/arm-io/pong-touch", gIODTPlane);
  OSData *compat = node ? OSDynamicCast(OSData, node->getProperty("compatible")) : nullptr;
  const char expected[] = "st,fts-zizhan-pri";
  bool ok = false;
  if (compat && compat->getLength() == sizeof(expected)) {
    const uint8_t *raw = static_cast<const uint8_t *>(compat->getBytesNoCopy());
    ok = true;
    for (size_t i = 0u; i < sizeof(expected); ++i) {
      if (raw[i] != static_cast<uint8_t>(expected[i])) {
        ok = false;
        break;
      }
    }
  }
  if (node) {
    node->release();
  }
  return ok;
}

static bool rootVolumeMounted() {
  vnode_t vp = NULLVP;
  vfs_context_t ctx = vfs_context_kernel();
  if (vnode_open("/sbin/launchd", FREAD, 0, 0, &vp, ctx) == 0) {
    (void)vnode_close(vp, FREAD, ctx);
    return true;
  }
  return false;
}

struct DmaBuf {
  IOBufferMemoryDescriptor *desc = nullptr;
  bool prepared = false;
  uint8_t *va = nullptr;
  size_t len = 0u;

  bool allocate(size_t bytes, bool contiguous, bool writeCombine, bool preferLow32) {
    release();
    if (bytes == 0u || (bytes & 4095u) != 0u) {
      return false;
    }
    IOOptionBits opts = IOOptionBits(kIODirectionInOut) | IOOptionBits(kIOMemoryMapperNone);
    if (contiguous) {
      opts |= IOOptionBits(kIOMemoryPhysicallyContiguous);
    }
    if (writeCombine) {
      opts |= IOOptionBits(kIOMapWriteCombineCache);
    }
    if (preferLow32) {
      desc = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
          kernel_task, opts, bytes, 0x00000000fffff000ULL);
    }
    if (!desc) {
      desc = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
          kernel_task, opts, bytes, 0x000000fffffff000ULL);
    }
    if (!desc) {
      return false;
    }
    if (desc->prepare() != kIOReturnSuccess) {
      desc->release();
      desc = nullptr;
      return false;
    }
    prepared = true;
    va = static_cast<uint8_t *>(desc->getBytesNoCopy());
    if (!va || (reinterpret_cast<uintptr_t>(va) & 4095u) != 0u || desc->getLength() < bytes) {
      release();
      return false;
    }
    len = bytes;
    return true;
  }

  bool extractPages(ZizhanVpuPhysRange *outRanges, size_t maxRanges, uint32_t *countOut) const {
    if (!desc || !prepared || !outRanges || !countOut || maxRanges == 0u || len == 0u) {
      return false;
    }
    uint32_t count = 0u;
    for (size_t off = 0u; off < len; off += 4096u) {
      IOByteCount segLen = 0u;
      const uint64_t pa = desc->getPhysicalSegment(off, &segLen, kIOMemoryMapperNone);
      if (pa == 0ULL || (pa & 4095ULL) != 0ULL || segLen < 4096u) {
        return false;
      }
      if (!zizhan_vpu_pa_range_valid(pa, 4096ULL)) {
        return false;
      }
      if (count > 0u &&
          outRanges[count - 1u].pa + outRanges[count - 1u].bytes == pa) {
        outRanges[count - 1u].bytes += 4096ULL;
      } else {
        if (count >= maxRanges) {
          return false;
        }
        outRanges[count].pa = pa;
        outRanges[count].bytes = 4096ULL;
        ++count;
      }
    }
    *countOut = count;
    return zizhan_vpu_dma_pages_valid(outRanges, count, len) != 0;
  }

  uint64_t contiguousPa() const {
    if (!desc || !prepared || len == 0u) {
      return 0ULL;
    }
    IOByteCount span = 0u;
    const uint64_t pa = desc->getPhysicalSegment(0u, &span, kIOMemoryMapperNone);
    if (pa == 0ULL || (pa & 4095ULL) != 0ULL || span < len) {
      return 0ULL;
    }
    if (!zizhan_vpu_pa_range_valid(pa, len)) {
      return 0ULL;
    }
    return pa;
  }

  void release() {
    if (desc) {
      if (prepared) {
        (void)desc->complete();
        prepared = false;
      }
      desc->release();
      desc = nullptr;
    }
    va = nullptr;
    len = 0u;
  }
};

struct FwSource {
  vnode_t vp = NULLVP;
  IORegistryEntry *chosenNode = nullptr;
  const uint8_t *blobBytes = nullptr;
  uint64_t size = 0ULL;
  const char *label = "none";

  int openChosen() {
    close();
    chosenNode = IORegistryEntry::fromPath("/chosen", gIODTPlane);
    OSData *blob = chosenNode ? OSDynamicCast(OSData, chosenNode->getProperty("zizhan-vpu-fw")) : nullptr;
    if (!blob || blob->getLength() < 52u || blob->getLength() > ZIZHAN_VPU_FW_MAX_FILE_BYTES) {
      close();
      return ENOENT;
    }
    blobBytes = static_cast<const uint8_t *>(blob->getBytesNoCopy());
    if (!blobBytes) {
      close();
      return ENOENT;
    }
    size = blob->getLength();
    label = "/chosen/zizhan-vpu-fw";
    return 0;
  }

  int openVnode(const char *path) {
    close();
    if (!zizhan_vpu_fw_allow_path(path)) {
      return EINVAL;
    }
    vfs_context_t ctx = vfs_context_kernel();
    vnode_t opened = NULLVP;
    int rc = vnode_open(path, FREAD, 0, 0, &opened, ctx);
    if (rc != 0) {
      return rc;
    }
    struct vnode_attr va;
    VATTR_INIT(&va);
    VATTR_WANTED(&va, va_data_size);
    VATTR_WANTED(&va, va_type);
    rc = vnode_getattr(opened, &va, ctx);
    if (rc != 0 ||
        !VATTR_IS_SUPPORTED(&va, va_data_size) ||
        (VATTR_IS_SUPPORTED(&va, va_type) && va.va_type != VREG) ||
        va.va_data_size < 52ULL ||
        va.va_data_size > ZIZHAN_VPU_FW_MAX_FILE_BYTES) {
      (void)vnode_close(opened, FREAD, ctx);
      return (rc != 0) ? rc : EFTYPE;
    }
    vp = opened;
    size = va.va_data_size;
    label = path;
    return 0;
  }

  int readAt(uint64_t offset, void *dst, size_t length) {
    if ((!dst && length > 0u) || offset > size || length > size - offset) {
      return EINVAL;
    }
    if (length == 0u) {
      return 0;
    }
    if (blobBytes) {
      zizhan_vpu_mem_copy_local(dst, blobBytes + offset, length);
      return 0;
    }
    if (!vp) {
      return EBADF;
    }
    vfs_context_t ctx = vfs_context_kernel();
    uint8_t *out = static_cast<uint8_t *>(dst);
    size_t done = 0u;
    while (done < length) {
      const size_t chunk = (length - done > (1024u * 1024u)) ? (1024u * 1024u) : (length - done);
      int resid = static_cast<int>(chunk);
      const int rc = vn_rdwr(UIO_READ, vp, reinterpret_cast<caddr_t>(out + done),
                             static_cast<int>(chunk), static_cast<off_t>(offset + done),
                             UIO_SYSSPACE, IO_NOAUTH, vfs_context_ucred(ctx),
                             &resid, vfs_context_proc(ctx));
      if (rc != 0 || resid != 0) {
        return (rc != 0) ? rc : EIO;
      }
      done += chunk;
    }
    return 0;
  }

  static int mdtReadCb(void *ctx, uint64_t offset, void *to, size_t length) {
    auto *src = static_cast<FwSource *>(ctx);
    return (src && src->readAt(offset, to, length) == 0) ? 0 : -1;
  }

  void close() {
    if (vp) {
      (void)vnode_close(vp, FREAD, vfs_context_kernel());
      vp = NULLVP;
    }
    if (chosenNode) {
      chosenNode->release();
      chosenNode = nullptr;
    }
    blobBytes = nullptr;
    size = 0ULL;
    label = "none";
  }
};

/* Optional heap-only VPU-02 / VPU-03a extension allocated solely when zizhan_vpu_probe=3 (AVC)
 * or zizhan_vpu_probe=4 (HEVC) is requested, keeping Probe2Runtime size & zizhan_vpu_probe=2
 * behavior 100% unchanged. */
struct Probe3SessionCtx {
  uint32_t probeMode = 3u;
  ZizhanVpuDecodeLayout layout;
  ZizhanVpuDecodeState decState;
  DmaBuf decodeBuf;
  ZizhanVpuPhysRange decodePages[kDecodePagesMax];
  uint32_t decodePageCount = 0u;
  ZizhanVpuIovaPhysSpan decodeSpans[kSmmuMaxRangesP3];
  uint32_t decodeSpanCount = 0u;
  ArmSmmu4KRange smmuRanges[kSmmuMaxRangesP3];
  unsigned smmuSlotPixel = 0u;
  uint32_t oldSmrPixel = 0u;
  uint32_t oldS2crPixel = 0u;
  bool smmuPixelDirty = false;
  char sfrTail[160];
};

/* Optional heap-only VPU-ENC-A extension allocated solely when zizhan_vpu_probe=5 is requested,
 * holding 128x128 H.264 hardware encode + same-boot hardware decode loopback state off the stack. */
struct Probe5SessionCtx {
  ZizhanVpuEncodeLayout encLayout;
  ZizhanVpuEncodeRequest encReq;
  ZizhanVpuEncodeState encState;
  ZizhanVpuDecodeLayout decLayout;
  ZizhanVpuDecodeState decState;
  DmaBuf encodeBuf;
  DmaBuf decodeBuf;
  ZizhanVpuPhysRange encodePages[kEncodePagesMax];
  uint32_t encodePageCount = 0u;
  ZizhanVpuPhysRange decodePages[kDecodePagesMax];
  uint32_t decodePageCount = 0u;
  ZizhanVpuIovaPhysSpan encodeSpans[kEncodeSpansMax];
  uint32_t encodeSpanCount = 0u;
  ZizhanVpuIovaPhysSpan decodeSpans[kSmmuMaxRangesP3];
  uint32_t decodeSpanCount = 0u;
  ArmSmmu4KRange smmuRanges[kSmmuMaxRangesP5];
  unsigned smmuSlotPixel = 0u;
  uint32_t oldSmrPixel = 0u;
  uint32_t oldS2crPixel = 0u;
  bool smmuPixelDirty = false;

  /* Phase 5A secure non-pixel ARP (SID 0x2184 / VMID 0xb, ZizhanVpuSecureArp.h). The three buffers
   * below are released to XNU ONLY when secArp reports HLOS ownership; otherwise they are pinned. */
  ZizhanVpuSecArp secArp;
  bool secArpAttempted = false;
  DmaBuf arpBuf;     /* 212,992 B contiguous: 204,800 B ARP + tail, whole 16 KiB XNU pages */
  DmaBuf secTables;  /* 16 KiB contiguous: L1/L2/L3 of the SID 0x2184 context bank */
  DmaBuf scmArgs;    /* 16 KiB contiguous, HLOS-only MP_ASSIGN argument lists */
  uint64_t arpPa = 0ULL;
  uint64_t secTablePa = 0ULL;
  uint64_t scmArgsPa = 0ULL;
  ArmSmmu4KRange secRange;
  ArmSmmu4KConfig secLower;
  ArmSmmu4KResult secBuilt;
  ArmSmmu4KContextConfig secCc;
  ZizhanCamSmmuState secSafety;
  unsigned secBank = 0u;
  unsigned secSlot = 0u;
  uint32_t secOldSmr = 0u;
  uint32_t secOldS2cr = 0u;
  uint32_t secFsr = 0u;
  bool fwBooted = false;
  bool fwShutdownOk = false;
  char sfrTail[160];
};

/* Heap-allocated runtime context so the kernel worker stack stays < 512 B. */
struct Probe2Runtime {
  ZizhanVpuProbeState state;
  ZizhanVpuFwPlan fwPlan;
  FwSource fw;
  Probe3SessionCtx *p3 = nullptr;
  Probe5SessionCtx *p5 = nullptr;

  MmioWin gccWin;
  MmioWin videoccWin;
  MmioWin vidcWin;
  MmioWin carveoutWin;
  MmioWin smmuWin;

  DmaBuf queueBuf;
  DmaBuf metaBuf;
  DmaBuf smmuTables;

  ZizhanVpuPhysRange queuePages[kQueuePagesMax];
  uint32_t queuePageCount = 0u;
  uint64_t metaPa = 0ULL;

  /* RPMh state on APSS DRV2 */
  bool cmdDbLoaded = false;
  uint8_t cmdDb[kCmdDbBytes];
  QcomRpmhResource mmcxRes{};
  QcomRpmhResource mxcRes{};
  QcomRpmhResource cxRes{};
  uint32_t mm0Addr = 0u;
  uint32_t bootMm0 = 0u;
  bool votedMmcx = false;
  bool votedMxc = false;
  bool votedCx = false;
  bool votedMm0 = false;
  uint32_t restoreMmcxVal = 0u;
  uint32_t restoreMxcVal = 0u;
  uint32_t restoreCxVal = 0u;
  uint32_t restoreMm0Val = 0u;

  /* APPS SMMU CB state */
  bool smmuLeaseHeld = false;
  bool smmuInstalled = false;
  unsigned smmuSlot = 0u;
  unsigned smmuBank = 0u;
  unsigned smmuPages = 0u;
  uint32_t oldSmr = 0u;
  uint32_t oldS2cr = 0u;
  uint64_t tablePa = 0ULL;
  ArmSmmu4KConfig smmuLower{};
  ArmSmmu4KResult smmuBuilt{};
  ArmSmmu4KContextConfig smmuCc{};
  ArmSmmu4KRange smmuRanges[kSmmuMaxRanges];
  ZizhanCamSmmuState smmuSafety{};
  uint32_t lastSmmuFsr = 0u;
  uint64_t lastSmmuFar = 0ULL;

  /* Last SCM & bounce buffer */
  ScmReply lastScm{};
  uint8_t bounce[kFwBounceBytes];
};

static uint16_t dbLe16(const uint8_t *p) {
  return static_cast<uint16_t>(uint16_t(p[0]) | (uint16_t(p[1]) << 8));
}

static uint32_t dbLe32(const uint8_t *p) {
  return zizhan_vpu_le32_get(p);
}

static uint32_t findCmdDbEntryAddr(const uint8_t *db, size_t dbBytes, const char *want8) {
  for (unsigned slave = 0u; slave < 8u; ++slave) {
    const uint8_t *h = db + 8u + slave * 16u;
    if (dbLe16(h) == 0u) {
      break;
    }
    const size_t heads = 144u + dbLe16(h + 2u);
    const size_t count = dbLe16(h + 6u);
    if (heads > dbBytes || count > (dbBytes - heads) / 24u) {
      return 0u;
    }
    for (size_t i = 0u; i < count; ++i) {
      const uint8_t *e = db + heads + 24u * i;
      bool match = true;
      for (unsigned k = 0u; k < 8u; ++k) {
        const char wantCh = want8[k];
        if (static_cast<char>(e[k]) != wantCh) {
          match = false;
          break;
        }
        if (wantCh == '\0') {
          break;
        }
      }
      if (match) {
        return dbLe32(e + 16u);
      }
    }
  }
  return 0u;
}

static bool ensureCmdDbLoaded(Probe2Runtime *rt) {
  if (rt->cmdDbLoaded) {
    return true;
  }
  MmioWin dbWin;
  if (!dbWin.open(kCmdDbPa, kCmdDbBytes, kIOMapInhibitCache | kIOMapReadOnly)) {
    return false;
  }
  for (size_t off = 0u; off < kCmdDbBytes; off += 4u) {
    const uint32_t w = dbWin.r32(off);
    zizhan_vpu_le32_put(rt->cmdDb + off, w);
  }
  dbWin.close();

  if (qcom_cmd_db_find(rt->cmdDb, kCmdDbBytes, "mmcx.lvl", &rt->mmcxRes) != 0 ||
      qcom_cmd_db_find(rt->cmdDb, kCmdDbBytes, "mxc.lvl", &rt->mxcRes) != 0 ||
      qcom_cmd_db_find(rt->cmdDb, kCmdDbBytes, "cx.lvl", &rt->cxRes) != 0 ||
      rt->mmcxRes.level_count == 0u ||
      rt->mxcRes.level_count == 0u ||
      rt->cxRes.level_count == 0u) {
    return false;
  }
  rt->mm0Addr = findCmdDbEntryAddr(rt->cmdDb, kCmdDbBytes, "MM0");
  if (rt->mm0Addr != 0u) {
    MmioWin rscWin;
    if (rscWin.open(kRscDrv2Pa, kRscDrv2Bytes, kIOMapInhibitCache | kIOMapReadOnly)) {
      for (unsigned i = 0u; i < 16u; ++i) {
        const uint32_t a = rscWin.r32(kTcs0Base + 0x34u + kTcsCmdStride * i);
        const uint32_t d = rscWin.r32(kTcs0Base + 0x38u + kTcsCmdStride * i);
        if (a == rt->mm0Addr && d != 0u) {
          rt->bootMm0 = d;
        }
      }
      rscWin.close();
    }
  }
  rt->cmdDbLoaded = true;
  return true;
}

static int rpmhReleaseHeld(Probe2Runtime *rt) {
  int rc = 0;
  /* Shared APSS DRV2 rails MUST NEVER be voted to 0u (OFF): UEFI DisplayDxe drives the 120 Hz
   * inner OLED via mmcx.lvl without a prior XNU pong_rpmh_vote receipt, and mxc/cx/MM0 are
   * shared across SoC subsystems. Guard against 0u unconditionally on every rail. */
  if (rt->votedMm0) {
    if (rt->restoreMm0Val == 0u || !pong_rpmh_vote(rt->mm0Addr, rt->restoreMm0Val)) {
      rc = -1;
    } else {
      rt->votedMm0 = false;
    }
  }
  if (rt->votedCx) {
    if (rt->restoreCxVal == 0u || !pong_rpmh_vote(rt->cxRes.address, rt->restoreCxVal)) {
      rc = -1;
    } else {
      rt->votedCx = false;
    }
  }
  if (rt->votedMxc) {
    if (rt->restoreMxcVal == 0u || !pong_rpmh_vote(rt->mxcRes.address, rt->restoreMxcVal)) {
      rc = -1;
    } else {
      rt->votedMxc = false;
    }
  }
  if (rt->votedMmcx) {
    if (rt->restoreMmcxVal == 0u || !pong_rpmh_vote(rt->mmcxRes.address, rt->restoreMmcxVal)) {
      rc = -1;
    } else {
      rt->votedMmcx = false;
    }
  }
  return rc;
}

static int opRpmhVote(void *ctx, int enable) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt) {
    return -1;
  }
  if (!enable) {
    return rpmhReleaseHeld(rt);
  }
  if (!ensureCmdDbLoaded(rt)) {
    return -1;
  }

  uint32_t mmcxIdx = 0u;
  uint32_t mxcIdx = 0u;
  uint32_t cxIdx = 0u;
  uint32_t mmcxFloorIdx = 0u;
  uint32_t mxcFloorIdx = 0u;
  uint32_t cxFloorIdx = 0u;
  if (qcom_rpmh_level_index(&rt->mmcxRes, ZIZHAN_VPU_RPMH_LVL_NOMINAL, &mmcxIdx) != 0 ||
      qcom_rpmh_level_index(&rt->mxcRes, ZIZHAN_VPU_RPMH_LVL_NOMINAL, &mxcIdx) != 0 ||
      qcom_rpmh_level_index(&rt->cxRes, ZIZHAN_VPU_RPMH_LVL_NOMINAL, &cxIdx) != 0 ||
      qcom_rpmh_level_index(&rt->mmcxRes, ZIZHAN_VPU_RPMH_LVL_SVS_L1, &mmcxFloorIdx) != 0 ||
      qcom_rpmh_level_index(&rt->mxcRes, ZIZHAN_VPU_RPMH_LVL_SVS_L1, &mxcFloorIdx) != 0 ||
      qcom_rpmh_level_index(&rt->cxRes, ZIZHAN_VPU_RPMH_LVL_LOW_SVS, &cxFloorIdx) != 0 ||
      mmcxIdx == 0u || mxcIdx == 0u || cxIdx == 0u ||
      mmcxFloorIdx == 0u || mxcFloorIdx == 0u || cxFloorIdx == 0u) {
    return -1;
  }

  /* Restore prior XNU DRV2 receipt when present; otherwise fall back to zizhan DT
   * qcom,init-voltage-level = 192 (SVS_L1) on mmcx/mxc and >= 64 (LOW_SVS) on cx — NEVER 0u! */
  zizhan_rpmh::CompletedRequest prevMmcx{};
  const bool haveMmcx = pong_rpmh_completed_request(rt->mmcxRes.address, &prevMmcx);
  if (!haveMmcx || prevMmcx.value < mmcxIdx) {
    if (zizhan_vpu_rpmh_select_restore(haveMmcx ? 1 : 0, prevMmcx.value,
                                       mmcxFloorIdx, &rt->restoreMmcxVal) != 0 ||
        !pong_rpmh_vote(rt->mmcxRes.address, mmcxIdx)) {
      return -1;
    }
    rt->votedMmcx = true;
  }

  zizhan_rpmh::CompletedRequest prevMxc{};
  const bool haveMxc = pong_rpmh_completed_request(rt->mxcRes.address, &prevMxc);
  if (!haveMxc || prevMxc.value < mxcIdx) {
    if (zizhan_vpu_rpmh_select_restore(haveMxc ? 1 : 0, prevMxc.value,
                                       mxcFloorIdx, &rt->restoreMxcVal) != 0 ||
        !pong_rpmh_vote(rt->mxcRes.address, mxcIdx)) {
      (void)rpmhReleaseHeld(rt);
      return -1;
    }
    rt->votedMxc = true;
  }

  /* APSS DRV2 shares cx.lvl with PongWifi / ZizhanStandbyRpmh: only raise cx.lvl if no active
   * DRV2 request >= Nominal (256) is currently recorded, so Wi-Fi's higher vote is undisturbed. */
  zizhan_rpmh::CompletedRequest prevCx{};
  const bool haveCx = pong_rpmh_completed_request(rt->cxRes.address, &prevCx);
  if (!haveCx || prevCx.value < cxIdx) {
    if (zizhan_vpu_rpmh_select_restore(haveCx ? 1 : 0, prevCx.value,
                                       cxFloorIdx, &rt->restoreCxVal) != 0 ||
        !pong_rpmh_vote(rt->cxRes.address, cxIdx)) {
      (void)rpmhReleaseHeld(rt);
      return -1;
    }
    rt->votedCx = true;
  }

  /* MM0 on DRV2 is shared with display / ZizhanStandbyRpmh (never vote MM0 to 0). */
  if (rt->mm0Addr != 0u) {
    zizhan_rpmh::CompletedRequest prevMm0{};
    const bool haveMm0 = pong_rpmh_completed_request(rt->mm0Addr, &prevMm0);
    const bool alreadyActive = (haveMm0 && (prevMm0.value & 0x3fffffffu) != 0u) ||
                               (!haveMm0 && rt->bootMm0 != 0u && zizhan_display_power_state() != 0);
    if (!alreadyActive) {
      if (haveMm0 && (prevMm0.value & 0x3fffffffu) != 0u) {
        rt->restoreMm0Val = prevMm0.value;
      } else if (rt->bootMm0 != 0u && zizhan_display_power_state() != 0) {
        rt->restoreMm0Val = rt->bootMm0 | ZIZHAN_VPU_RPMH_BCM_COMMIT_VALID;
      } else {
        rt->restoreMm0Val = ZIZHAN_VPU_RPMH_MM0_MIN_ACTIVE;
      }
      if (!pong_rpmh_vote(rt->mm0Addr, ZIZHAN_VPU_RPMH_MM0_MIN_ACTIVE)) {
        (void)rpmhReleaseHeld(rt);
        return -1;
      }
      rt->votedMm0 = true;
    }
  }
  return 0;
}

static int smmuIoRd32(void *cookie, size_t off, uint32_t *out) {
  auto *rt = static_cast<Probe2Runtime *>(cookie);
  if (!rt || !out || (off & 3u) != 0u || off + 4u > rt->smmuWin.len) {
    return 1;
  }
  *out = rt->smmuWin.r32(off);
  return 0;
}

static int smmuIoRd64(void *cookie, size_t off, uint64_t *out) {
  auto *rt = static_cast<Probe2Runtime *>(cookie);
  if (!rt || !out || (off & 7u) != 0u || off + 8u > rt->smmuWin.len) {
    return 1;
  }
  *out = *reinterpret_cast<const volatile uint64_t *>(rt->smmuWin.va + off);
  __asm__ volatile("dmb oshld" ::: "memory");
  return 0;
}

static int smmuIoWr32(void *cookie, size_t off, uint32_t val) {
  auto *rt = static_cast<Probe2Runtime *>(cookie);
  if (!rt || (off & 3u) != 0u || off + 4u > rt->smmuWin.len) {
    return 1;
  }
  rt->smmuWin.w32(off, val);
  return 0;
}

static int smmuIoWr64(void *cookie, size_t off, uint64_t val) {
  auto *rt = static_cast<Probe2Runtime *>(cookie);
  if (!rt || (off & 7u) != 0u || off + 8u > rt->smmuWin.len) {
    return 1;
  }
  *reinterpret_cast<volatile uint64_t *>(rt->smmuWin.va + off) = val;
  __asm__ volatile("dsb sy" ::: "memory");
  return 0;
}

static int smmuIoBarrier(void *) {
  __asm__ volatile("dsb sy" ::: "memory");
  return 0;
}

/* ---- Phase 5A: secure non-pixel ARP glue (SID 0x2184 / VMID 0xb) ----
 * Ownership decisions live in ZizhanVpuSecureArp.h; these callbacks only perform the MP_ASSIGN SMC and
 * the SMMU programming of ONE extra free context bank + ONE free SMR, both under the SMMU lease. */
static const char *secStepName(uint32_t step) {
  switch (step) {
  case ZIZHAN_VPU_SEC_STEP_TABLES_ASSIGN:
    return "tbl-assign";
  case ZIZHAN_VPU_SEC_STEP_DATA_ASSIGN:
    return "arp-assign";
  case ZIZHAN_VPU_SEC_STEP_SMMU_INSTALL:
    return "smmu-install";
  case ZIZHAN_VPU_SEC_STEP_SMMU_REMOVE:
    return "smmu-remove";
  case ZIZHAN_VPU_SEC_STEP_DATA_RECLAIM:
    return "arp-reclaim";
  case ZIZHAN_VPU_SEC_STEP_TABLES_RECLAIM:
    return "tbl-reclaim";
  case ZIZHAN_VPU_SEC_STEP_QUARANTINE:
    return "quarantine";
  case ZIZHAN_VPU_SEC_STEP_DONE:
    return "done";
  default:
    return "?";
  }
}

static void secTraceCb(void *, uint32_t step, int rc, int64_t x0) {
  IOLog("ZIZHAN_VPU_PROBE5: SEC step=%u(%.12s) rc=%d x0=%lld\n",
        step, secStepName(step), rc, static_cast<long long>(x0));
}

static int secAssignCb(void *ctx, uint32_t region, const uint32_t *src, uint32_t nsrc,
                       const ZizhanVpuVmPerm *dst, uint32_t ndst, int64_t *x0Out) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (x0Out) {
    *x0Out = -1LL;
  }
  if (!rt || !rt->p5 || !src || !dst || nsrc == 0u || ndst == 0u ||
      !rt->p5->scmArgs.va || rt->p5->scmArgsPa == 0ULL ||
      region > ZIZHAN_VPU_SEC_REGION_DATA) {
    return -1;
  }
  Probe5SessionCtx *p5 = rt->p5;
  const bool data = (region == ZIZHAN_VPU_SEC_REGION_DATA);
  const uint64_t memPa = data ? p5->arpPa : p5->secTablePa;
  const uint64_t memLen = data ? ZIZHAN_VPU_SEC_ARP_BACKING_BYTES : ZIZHAN_VPU_SEC_TABLE_BYTES;
  ZizhanVpuScmCall call;
  size_t used = 0u;
  if (memPa == 0ULL ||
      zizhan_vpu_scm_assign_pack(p5->scmArgs.va, p5->scmArgs.len, p5->scmArgsPa, memPa, memLen,
                                 src, nsrc, dst, ndst, &call, &used) != 0 ||
      call.fn != qcom_scm_fn(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_ASSIGN)) {
    return -1;
  }
  cleanToPoc(p5->scmArgs.va, used);
  rt->lastScm = scmCall4(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_ASSIGN, call.arginfo,
                         call.x2, call.x3, call.x4, call.x5, true);
  if (x0Out) {
    *x0Out = rt->lastScm.x0;
  }
  IOLog("ZIZHAN_VPU_PROBE5: SEC assign r=%u src=%u,%u dst=%u:%u,%u:%u pa=0x%llx x0=%lld x1=0x%llx\n",
        region, src[0], (nsrc > 1u) ? src[1] : 0u,
        dst[0].vmid, dst[0].perm,
        (ndst > 1u) ? dst[1].vmid : 0u, (ndst > 1u) ? dst[1].perm : 0u,
        static_cast<unsigned long long>(memPa),
        static_cast<long long>(rt->lastScm.x0), static_cast<unsigned long long>(rt->lastScm.x1));
  return (rt->lastScm.x0 == 0LL && rt->lastScm.x1 == 0ULL) ? 0 : -1;
}

/* Programs one extra free bank (never the venus_ns/pixel bank, never an enabled or S2CR-referenced
 * one) and one free SMR for SID 0x2184 mask 0x400; refuses if any live SMR already covers 0x2184. */
static int secSmmuInstallCb(void *ctx) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || !rt->p5 || !rt->smmuLeaseHeld || !rt->smmuWin.va || rt->p5->secTablePa == 0ULL ||
      rt->smmuPages == 0u) {
    return -1;
  }
  Probe5SessionCtx *p5 = rt->p5;
  const uint32_t id0 = rt->smmuWin.r32(0x20u);
  const uint32_t id1 = rt->smmuWin.r32(0x24u);
  const uint32_t id2 = rt->smmuWin.r32(0x28u);
  const bool exids = ((id0 >> 8) & 1u) != 0u;
  const uint32_t validSmr = exids ? 0u : (1u << 31);
  const uint32_t validS2cr = exids ? (1u << 10) : 0u;
  const uint32_t sidMask = exids ? 0xffffu : ((1u << ((id0 >> 9) & 15u)) - 1u);
  unsigned groups = id0 & 255u;
  unsigned banks = id1 & 255u;
  const unsigned s2Banks = (id1 >> 16) & 255u;
  if (groups > 120u) {
    groups = 120u;
  }
  if (banks > 78u) {
    banks = 78u;
  }
  if (groups == 0u || banks < 4u || s2Banks >= banks) {
    return -1;
  }
  unsigned freeSlot = 0xffffffffu;
  bool conflict = false;
  bool usedBanks[128] = {};
  for (unsigned i = 0u; i < groups; ++i) {
    const uint32_t smr = rt->smmuWin.r32(0x800u + 4u * i);
    const uint32_t s2cr = rt->smmuWin.r32(0xc00u + 4u * i);
    const bool active = exids ? ((s2cr & validS2cr) != 0u) : ((smr & validSmr) != 0u);
    if (!active) {
      freeSlot = i;
      continue;
    }
    if (((s2cr >> 16) & 3u) == 0u && (s2cr & 255u) < 128u) {
      usedBanks[s2cr & 255u] = true;
    }
    const uint32_t entryMask = (smr >> 16) & (exids ? 0xffffu : 0x7fffu);
    const uint32_t combinedMask = entryMask | ZIZHAN_VPU_SEC_SID_MASK;
    if (((smr ^ ZIZHAN_VPU_SID_VENUS_SEC_NON_PIXEL) & sidMask & ~combinedMask) == 0u) {
      conflict = true;
    }
  }
  if (conflict || freeSlot == 0xffffffffu || freeSlot == rt->smmuSlot ||
      freeSlot == p5->smmuSlotPixel) {
    IOLog("ZIZHAN_VPU_PROBE5: SEC SMR conflict=%u slot=0x%x\n", conflict ? 1u : 0u, freeSlot);
    return -1;
  }
  unsigned chosenBank = 0xffffffffu;
  const unsigned maxBankScan = banks - s2Banks;
  for (unsigned offTop = 0u; offTop < maxBankScan && offTop < 32u; ++offTop) {
    const unsigned b = banks - 1u - offTop;
    if (b < s2Banks || b >= 128u || usedBanks[b] || b == rt->smmuBank) {
      continue;
    }
    const size_t cb = static_cast<size_t>(rt->smmuPages + b) * 4096u;
    if (cb + 0x1000u > rt->smmuWin.len) {
      continue;
    }
    const uint32_t sctlr = rt->smmuWin.r32(cb);
    if (sctlr == 0xffffffffu || (sctlr & 1u) != 0u) {
      continue;
    }
    chosenBank = b;
    break;
  }
  if (chosenBank == 0xffffffffu) {
    IOLog("ZIZHAN_VPU_PROBE5: SEC no free context bank banks=%u s2=%u\n", banks, s2Banks);
    return -1;
  }
  for (unsigned b = s2Banks; b < banks; ++b) {
    const size_t cb = static_cast<size_t>(rt->smmuPages + b) * 4096u;
    if (cb + 0x30u > rt->smmuWin.len || (rt->smmuWin.r32(cb) & 1u) == 0u) {
      continue;
    }
    uint64_t t0 = 0ULL;
    uint64_t t1 = 0ULL;
    (void)smmuIoRd64(rt, cb + 0x20u, &t0);
    (void)smmuIoRd64(rt, cb + 0x28u, &t1);
    if ((t0 >> 48) == ZIZHAN_VPU_SEC_ASID || (t1 >> 48) == ZIZHAN_VPU_SEC_ASID) {
      IOLog("ZIZHAN_VPU_PROBE5: SEC ASID 0x%x busy on bank=%u\n", ZIZHAN_VPU_SEC_ASID, b);
      return -1;
    }
  }

  p5->secBank = chosenBank;
  p5->secSlot = freeSlot;
  p5->secOldSmr = rt->smmuWin.r32(0x800u + 4u * freeSlot);
  p5->secOldS2cr = rt->smmuWin.r32(0xc00u + 4u * freeSlot);
  p5->secCc = {};
  p5->secCc.lower = &p5->secLower;
  p5->secCc.lower_tables = &p5->secBuilt;
  p5->secCc.id0 = id0;
  p5->secCc.id2 = id2;
  p5->secCc.asid = ZIZHAN_VPU_SEC_ASID;
  p5->secCc.coherent_walk = 0u; /* DT secure_non_pixel_cb has no dma-coherent; tables cleaned to PoC */
  p5->secCc.polled_faults = 1u;
  p5->secCc.ignore_top_byte = 1u;
  p5->secCc.shared_asid = 1u;

  ArmSmmu4KIo io = {rt, rt->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
  ArmSmmu4KProgramResult prog{};
  const ArmSmmu4KStatus progSt =
      ArmSmmu4KProgramDisabledContext(&io, p5->secBank, &p5->secCc, 8192u, &prog);
  zizhan_cam_smmu_after_program(&p5->secSafety, progSt, &prog);
  if (progSt != ArmSmmu4KSuccess) {
    IOLog("ZIZHAN_VPU_PROBE5: SEC SMMU program failed status=%u bank=%u phase=%u\n",
          static_cast<unsigned>(progSt), p5->secBank, prog.phase);
    return -1;
  }
  const uint32_t wantSmr = validSmr | (uint32_t(ZIZHAN_VPU_SEC_SID_MASK) << 16) |
                           uint32_t(ZIZHAN_VPU_SID_VENUS_SEC_NON_PIXEL);
  const uint32_t wantS2cr = p5->secBank | validS2cr;
  zizhan_cam_smmu_note_smr_written(&p5->secSafety);
  rt->smmuWin.w32(0xc00u + 4u * p5->secSlot, p5->secBank);
  rt->smmuWin.w32(0x800u + 4u * p5->secSlot, wantSmr);
  if (exids) {
    rt->smmuWin.w32(0xc00u + 4u * p5->secSlot, wantS2cr);
  }
  const uint32_t gotSmr = rt->smmuWin.r32(0x800u + 4u * p5->secSlot);
  const uint32_t gotS2cr = rt->smmuWin.r32(0xc00u + 4u * p5->secSlot);
  if (gotSmr != wantSmr || gotS2cr != wantS2cr) {
    IOLog("ZIZHAN_VPU_PROBE5: SEC SMR/S2CR readback mismatch smr=0x%x s2cr=0x%x\n", gotSmr, gotS2cr);
    return -1;
  }
  IOLog("ZIZHAN_VPU_PROBE5: SEC SMMU bank=%u slot=%u sid=0x%x asid=0x%x walk=nc\n",
        p5->secBank, p5->secSlot, ZIZHAN_VPU_SID_VENUS_SEC_NON_PIXEL, ZIZHAN_VPU_SEC_ASID);
  return 0;
}

/* S2CR -> fault, disable + TLBI the owned bank, restore the SMR/S2CR; copes with a partial install.
 * Returns 0 only when the tables can no longer be walked. */
static int secSmmuRemoveCb(void *ctx) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || !rt->p5) {
    return -1;
  }
  Probe5SessionCtx *p5 = rt->p5;
  if (!rt->smmuWin.va || !rt->smmuLeaseHeld) {
    if (p5->secSafety.cb_active || p5->secSafety.smr_dirty) {
      zizhan_cam_smmu_force_retain(&p5->secSafety);
    }
    return zizhan_cam_smmu_can_free_tables(&p5->secSafety) ? 0 : -1;
  }
  if (p5->secSafety.smr_dirty) {
    rt->smmuWin.w32(0xc00u + 4u * p5->secSlot, 0x20000u);
  }
  if (p5->secSafety.cb_active) {
    const size_t cb = static_cast<size_t>(rt->smmuPages + p5->secBank) * 4096u;
    if (cb + 0x68u <= rt->smmuWin.len) {
      p5->secFsr = rt->smmuWin.r32(cb + 0x58u);
      if ((p5->secFsr & 0xc00001feu) != 0u) {
        rt->smmuWin.w32(cb + 0x58u, p5->secFsr & 0xc00001feu);
      }
    }
    ArmSmmu4KIo io = {rt, rt->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
    ArmSmmu4KProgramResult dis{};
    const ArmSmmu4KStatus dst = ArmSmmu4KDisableOwnedContext(&io, p5->secBank, &p5->secCc, 4096u, &dis);
    zizhan_cam_smmu_after_disable(&p5->secSafety, dst, &dis);
  }
  if (p5->secSafety.smr_dirty) {
    rt->smmuWin.w32(0x800u + 4u * p5->secSlot, p5->secOldSmr);
    rt->smmuWin.w32(0xc00u + 4u * p5->secSlot, p5->secOldS2cr);
    zizhan_cam_smmu_note_smr_restored(&p5->secSafety);
  }
  return zizhan_cam_smmu_can_free_tables(&p5->secSafety) ? 0 : -1;
}

static ZizhanVpuSecArpOps secOps(Probe2Runtime *rt) {
  ZizhanVpuSecArpOps ops;
  ops.ctx = rt;
  ops.assign = secAssignCb;
  ops.smmu_install = secSmmuInstallCb;
  ops.smmu_remove = secSmmuRemoveCb;
  ops.trace = secTraceCb;
  return ops;
}

/* Under the SMMU lease, after the venus_ns/pixel bank is live: zero + clean the ARP, build its private
 * L1/L2/L3 (IOVA 0x01000000 -> ARP PA, NC, outer-shareable), then hand both regions to TZ and
 * install SID 0x2184. Never touches the ARP from the CPU after this point. */
static int secArpSetupLocked(Probe2Runtime *rt) {
  Probe5SessionCtx *p5 = rt ? rt->p5 : nullptr;
  if (!p5 || p5->secArpAttempted || !p5->arpBuf.va || !p5->secTables.va || !p5->scmArgs.va ||
      p5->arpPa == 0ULL || p5->secTablePa == 0ULL || p5->scmArgsPa == 0ULL ||
      p5->arpBuf.len != ZIZHAN_VPU_SEC_ARP_BACKING_BYTES ||
      p5->secTables.len != ZIZHAN_VPU_SEC_TABLE_BYTES ||
      !zizhan_vpu_sec_arp_iova_valid(p5->encLayout.arp.iova, p5->encLayout.arp.raw_bytes)) {
    return -1;
  }
  zizhan_vpu_mem_zero_local(p5->arpBuf.va, p5->arpBuf.len);
  cleanToPoc(p5->arpBuf.va, p5->arpBuf.len);
  zizhan_vpu_mem_zero_local(p5->secTables.va, p5->secTables.len);
  p5->secLower = {32u, 36u, p5->secTablePa, 64u};
  p5->secRange = {p5->encLayout.arp.iova, p5->arpPa, ZIZHAN_VPU_SEC_ARP_BYTES,
                  ArmSmmu4KRead | ArmSmmu4KWrite, 0u /* NC */, 2u /* outer-shareable */};
  const ArmSmmu4KStatus st = ArmSmmu4KBuild(
      &p5->secLower, &p5->secRange, 1u, reinterpret_cast<uint64_t *>(p5->secTables.va),
      ZIZHAN_VPU_SEC_TABLE_PAGES, &p5->secBuilt);
  if (st != ArmSmmu4KSuccess) {
    IOLog("ZIZHAN_VPU_PROBE5: SEC ArmSmmu4KBuild failed status=%u\n", static_cast<unsigned>(st));
    return -1;
  }
  cleanToPoc(p5->secTables.va, p5->secTables.len);
  zizhan_cam_smmu_init(&p5->secSafety);
  zizhan_vpu_sec_arp_init(&p5->secArp);
  p5->secArpAttempted = true;
  const ZizhanVpuSecArpOps ops = secOps(rt);
  const int rc = zizhan_vpu_sec_arp_setup(&p5->secArp, &ops);
  IOLog("ZIZHAN_VPU_PROBE5: SEC ARP rc=%d iova=0x%x len=%u pa=0x%llx tbl=0x%llx bank=%u slot=%u\n",
        rc, p5->encLayout.arp.iova, p5->encLayout.arp.raw_bytes,
        static_cast<unsigned long long>(p5->arpPa), static_cast<unsigned long long>(p5->secTablePa),
        p5->secBank, p5->secSlot);
  return (rc == ZIZHAN_VPU_SEC_OK) ? 0 : -1;
}

/* Under the SMMU lease, after PAS_SHUTDOWN(9) in Step 10 (or on any map-failure unwind) and before the
 * RPMh PM_OFF votes: SID 0x2184 removed, ARP 0xb -> HLOS, tables {HLOS,0xb} -> HLOS. Idempotent. */
static void secArpTeardownLocked(Probe2Runtime *rt) {
  Probe5SessionCtx *p5 = rt ? rt->p5 : nullptr;
  if (!p5 || !p5->secArpAttempted || p5->secArp.torn_down) {
    return;
  }
  p5->secArp.fw_booted = p5->fwBooted ? 1 : 0;
  p5->secArp.fw_shutdown_ok = p5->fwShutdownOk ? 1 : 0;
  p5->secArp.hfi_queued = (p5->encState.arp_send_attempted || p5->encState.arp_queued) ? 1 : 0;
  p5->secArp.close_acked = p5->encState.session_closed ? 1 : 0;
  const ZizhanVpuSecArpOps ops = secOps(rt);
  const int rc = zizhan_vpu_sec_arp_teardown(&p5->secArp, &ops);
  IOLog("ZIZHAN_VPU_PROBE5: SEC TEARDOWN rc=%d fw=%d/%d hfi=%d cl=%d stuck=%d q=%d/%d fsr=0x%x\n",
        rc, p5->secArp.fw_booted, p5->secArp.fw_shutdown_ok, p5->secArp.hfi_queued,
        p5->secArp.close_acked, p5->secArp.smmu_stuck, p5->secArp.data_quarantined,
        p5->secArp.tables_quarantined, p5->secFsr);
}

static void pinDmaBuf(DmaBuf &b) {
  b.desc = nullptr;
  b.prepared = false;
  b.va = nullptr;
  b.len = 0u;
}

/* Final release: a region goes back to XNU only when the state machine proved HLOS ownership;
 * otherwise its IOBufferMemoryDescriptor is deliberately leaked (pinned) for the rest of the boot. */
static void secArpReleaseBuffers(Probe2Runtime *rt) {
  Probe5SessionCtx *p5 = rt ? rt->p5 : nullptr;
  if (!p5) {
    return;
  }
  const bool used = p5->secArpAttempted;
  const bool dataOk = !used || (p5->secArp.torn_down && p5->secArp.data_free_ok);
  const bool tablesOk = !used || (p5->secArp.torn_down && p5->secArp.tables_free_ok);
  if (dataOk) {
    p5->arpBuf.release();
  } else if (p5->arpBuf.desc) {
    IOLog("ZIZHAN_VPU_PROBE5: SEC quarantine arp pa=0x%llx len=0x%x\n",
          static_cast<unsigned long long>(p5->arpPa), ZIZHAN_VPU_SEC_ARP_BACKING_BYTES);
    __atomic_store_n(&gVpuSecArpQuarantined, 1u, __ATOMIC_RELEASE);
    pinDmaBuf(p5->arpBuf);
  }
  if (tablesOk) {
    p5->secTables.release();
  } else if (p5->secTables.desc) {
    IOLog("ZIZHAN_VPU_PROBE5: SEC quarantine tables pa=0x%llx len=0x%x\n",
          static_cast<unsigned long long>(p5->secTablePa), ZIZHAN_VPU_SEC_TABLE_BYTES);
    __atomic_store_n(&gVpuSecArpQuarantined, 1u, __ATOMIC_RELEASE);
    pinDmaBuf(p5->secTables);
  }
  p5->scmArgs.release(); /* never assigned: HLOS-only */
}

static int opSmmuLeaseLock(void *ctx) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || rt->smmuLeaseHeld || !pong_ufs_ready()) {
    return -1;
  }
  if (!pong_smmu_lease_lock()) {
    return -1;
  }
  rt->smmuLeaseHeld = true;
  return 0;
}

static void opSmmuLeaseUnlock(void *ctx) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (rt && rt->smmuLeaseHeld) {
    rt->smmuLeaseHeld = false;
    pong_smmu_lease_unlock();
  }
}

static int opSmmuUnmapQueues(void *ctx) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || !rt->smmuLeaseHeld) {
    return -1;
  }
  int rc = 0;
  if (rt->p5) {
    /* Phase 5A: SID 0x2184 off + VMID 0xb -> HLOS first (Step 10 runs this after PAS_SHUTDOWN(9)). */
    secArpTeardownLocked(rt);
  }
  if (rt->smmuInstalled || rt->smmuSafety.cb_active || rt->smmuSafety.smr_dirty) {
    if (!rt->smmuWin.va) {
      zizhan_cam_smmu_force_retain(&rt->smmuSafety);
      rc = -1;
    } else {
      if (rt->smmuInstalled) {
        const size_t cb = static_cast<size_t>(rt->smmuPages + rt->smmuBank) * 4096u;
        if (cb + 0x68u <= rt->smmuWin.len) {
          rt->lastSmmuFsr = rt->smmuWin.r32(cb + 0x58u);
          (void)smmuIoRd64(rt, cb + 0x60u, &rt->lastSmmuFar);
          if ((rt->lastSmmuFsr & 0xc00001feu) != 0u) {
            rt->smmuWin.w32(cb + 0x58u, rt->lastSmmuFsr & 0xc00001feu);
          }
        }
      }
      ArmSmmu4KIo io = {rt, rt->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
      ArmSmmu4KProgramResult dis{};
      if (rt->smmuSafety.smr_dirty) {
        rt->smmuWin.w32(0xc00u + 4u * rt->smmuSlot, 0x20000u);
      }
      if (rt->p3 && rt->p3->smmuPixelDirty) {
        rt->smmuWin.w32(0xc00u + 4u * rt->p3->smmuSlotPixel, 0x20000u);
      }
      if (rt->p5 && rt->p5->smmuPixelDirty) {
        rt->smmuWin.w32(0xc00u + 4u * rt->p5->smmuSlotPixel, 0x20000u);
      }
      if (rt->smmuSafety.cb_active) {
        const ArmSmmu4KStatus dst = ArmSmmu4KDisableOwnedContext(&io, rt->smmuBank, &rt->smmuCc, 4096u, &dis);
        zizhan_cam_smmu_after_disable(&rt->smmuSafety, dst, &dis);
        if (dst != ArmSmmu4KSuccess) {
          rc = -1;
        }
      }
      if (rt->p3 && rt->p3->smmuPixelDirty) {
        rt->smmuWin.w32(0x800u + 4u * rt->p3->smmuSlotPixel, rt->p3->oldSmrPixel);
        rt->smmuWin.w32(0xc00u + 4u * rt->p3->smmuSlotPixel, rt->p3->oldS2crPixel);
        rt->p3->smmuPixelDirty = false;
      }
      if (rt->p5 && rt->p5->smmuPixelDirty) {
        rt->smmuWin.w32(0x800u + 4u * rt->p5->smmuSlotPixel, rt->p5->oldSmrPixel);
        rt->smmuWin.w32(0xc00u + 4u * rt->p5->smmuSlotPixel, rt->p5->oldS2crPixel);
        rt->p5->smmuPixelDirty = false;
      }
      if (rt->smmuSafety.smr_dirty) {
        rt->smmuWin.w32(0x800u + 4u * rt->smmuSlot, rt->oldSmr);
        rt->smmuWin.w32(0xc00u + 4u * rt->smmuSlot, rt->oldS2cr);
        zizhan_cam_smmu_note_smr_restored(&rt->smmuSafety);
      }
      rt->smmuInstalled = false;
    }
  }

  if (rt->smmuTables.desc) {
    if (zizhan_cam_smmu_free_or_quarantine(&rt->smmuSafety, &gVpuSmmuQuarantined)) {
      rt->smmuTables.release();
    } else {
      if (rt->p5) {
        IOLog("ZIZHAN_VPU_PROBE5: SMMU quarantine %uKiB tables pa=0x%llx bank=%u\n",
              static_cast<unsigned>(rt->smmuTables.len / 1024u),
              static_cast<unsigned long long>(rt->tablePa),
              rt->smmuBank);
      } else if (rt->p3 && rt->p3->probeMode == 4u) {
        IOLog("ZIZHAN_VPU_PROBE4: SMMU quarantine %uKiB tables pa=0x%llx bank=%u\n",
              static_cast<unsigned>(rt->smmuTables.len / 1024u),
              static_cast<unsigned long long>(rt->tablePa),
              rt->smmuBank);
      } else if (rt->p3) {
        IOLog("ZIZHAN_VPU_PROBE3: SMMU quarantine %uKiB tables pa=0x%llx bank=%u\n",
              static_cast<unsigned>(rt->smmuTables.len / 1024u),
              static_cast<unsigned long long>(rt->tablePa),
              rt->smmuBank);
      } else {
        IOLog("ZIZHAN_VPU_PROBE2: SMMU quarantine 64KiB tables pa=0x%llx bank=%u\n",
              static_cast<unsigned long long>(rt->tablePa), rt->smmuBank);
      }
      /* Intentionally leak descriptor on hardware disable failure so active SMMU never walks freed RAM. */
      rt->smmuTables.desc = nullptr;
      rt->smmuTables.prepared = false;
      rt->smmuTables.va = nullptr;
      rt->smmuTables.len = 0u;
      rc = -1;
    }
  }
  rt->smmuWin.close();
  return rc;
}

static int opSmmuMapQueues(void *ctx, uint16_t sidNs, uint16_t sidPixel,
                           uint32_t queueIova, uint32_t ucRegionBytes,
                           const ZizhanVpuPhysRange *pages, uint32_t pageCount,
                           volatile uint8_t **ucVaOut, volatile uint32_t **sfrVaOut,
                           uint32_t *sfrIovaOut) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || !rt->smmuLeaseHeld || !pages || pageCount == 0u ||
      !ucVaOut || !sfrVaOut || !sfrIovaOut) {
    return -1;
  }
  const bool isProbe3 = (rt->p3 != nullptr);
  const bool isProbe4 = (isProbe3 && rt->p3->probeMode == 4u);
  const bool isProbe5 = (rt->p5 != nullptr);
  const bool needsDualSid = (isProbe3 || isProbe5);
  if (!needsDualSid) {
    (void)sidPixel; /* probe=2 maps non-pixel HFI + SFR stream SID 0x2180 (mask 0x0400) only */
  }
  *ucVaOut = nullptr;
  *sfrVaOut = nullptr;
  *sfrIovaOut = 0u;

  if (!zizhan_cam_smmu_allow_setup(&gVpuSmmuQuarantined)) {
    return -1;
  }
  if (ucRegionBytes != ZIZHAN_IRIS_UC_REGION_SIZE ||
      !zizhan_vpu_iova_range_valid(queueIova, ucRegionBytes) ||
      !zizhan_vpu_dma_pages_valid(pages, pageCount, ucRegionBytes) ||
      !rt->queueBuf.va || rt->queueBuf.len < ucRegionBytes) {
    return -1;
  }
  if (isProbe3) {
    if (!rt->p3->decodeBuf.va ||
        rt->p3->decodeBuf.len < rt->p3->layout.total_backing_bytes ||
        zizhan_vpu_decode_build_iova_spans(
            &rt->p3->layout, queueIova, ucRegionBytes,
            rt->p3->decodePages, rt->p3->decodePageCount,
            rt->p3->decodeSpans, kSmmuMaxRangesP3, &rt->p3->decodeSpanCount) != 0) {
      return -1;
    }
  }
  if (isProbe5) {
    if (!rt->p5->decodeBuf.va ||
        rt->p5->decodeBuf.len < rt->p5->decLayout.total_backing_bytes ||
        !rt->p5->encodeBuf.va ||
        rt->p5->encodeBuf.len < rt->p5->encLayout.total_backing_bytes ||
        !zizhan_vpu_encode_layout_disjoint_from_decode(&rt->p5->encLayout, &rt->p5->decLayout) ||
        zizhan_vpu_decode_build_iova_spans(
            &rt->p5->decLayout, queueIova, ucRegionBytes,
            rt->p5->decodePages, rt->p5->decodePageCount,
            rt->p5->decodeSpans, kSmmuMaxRangesP3, &rt->p5->decodeSpanCount) != 0 ||
        zizhan_vpu_encode_build_iova_spans(
            &rt->p5->encLayout, queueIova, ucRegionBytes,
            rt->p5->encodePages, rt->p5->encodePageCount,
            rt->p5->encodeSpans, kEncodeSpansMax, &rt->p5->encodeSpanCount) != 0) {
      return -1;
    }
  }
  /* Place 8 KiB SFR inside the 4 MiB queueBuf tail (+0x3fe000 -> 0x25bfe000), 100% within
   * UC_REGION [0x25800000, 0x25c00000) and above the 3x 1 MiB HFI queues. */
  const uint32_t sfrIova = queueIova + ZIZHAN_IRIS_SFR_OFFSET;
  if (sfrIova < queueIova + ZIZHAN_IRIS_QUEUE_BYTES ||
      sfrIova > queueIova + ucRegionBytes - ZIZHAN_IRIS_SFR_ALLOC_BYTES ||
      !zizhan_vpu_iova_range_valid(sfrIova, ZIZHAN_IRIS_SFR_ALLOC_BYTES)) {
    return -1;
  }

  zizhan_cam_smmu_init(&rt->smmuSafety);
  if (isProbe3) {
    rt->p3->smmuPixelDirty = false;
  }
  if (isProbe5) {
    rt->p5->smmuPixelDirty = false;
  }
  if (!rt->smmuWin.open(ZIZHAN_VPU_APPS_SMMU_BASE, ZIZHAN_VPU_APPS_SMMU_SIZE)) {
    return -1;
  }
  const size_t tableAllocBytes = needsDualSid ? kSmmuTableBytesP3 : kSmmuTableBytes;
  const size_t tableAllocPages = needsDualSid ? kSmmuTablePagesP3 : kSmmuTablePages;
  if (!rt->smmuTables.allocate(tableAllocBytes, true /* contiguous */, false /* WB for cleanToPoc */, false)) {
    rt->smmuWin.close();
    return -1;
  }
  rt->tablePa = rt->smmuTables.contiguousPa();
  if (rt->tablePa == 0ULL) {
    rt->smmuTables.release();
    rt->smmuWin.close();
    return -1;
  }
  zizhan_vpu_mem_zero_local(rt->smmuTables.va, tableAllocBytes);

  const uint32_t id0 = rt->smmuWin.r32(0x20u);
  const uint32_t id1 = rt->smmuWin.r32(0x24u);
  const uint32_t id2 = rt->smmuWin.r32(0x28u);
  const bool exids = ((id0 >> 8) & 1u) != 0u;
  const uint32_t validSmr = exids ? 0u : (1u << 31);
  const uint32_t validS2cr = exids ? (1u << 10) : 0u;
  const uint32_t sidMask = exids ? 0xffffu : ((1u << ((id0 >> 9) & 15u)) - 1u);
  unsigned groups = id0 & 255u;
  unsigned banks = id1 & 255u;
  const unsigned s2Banks = (id1 >> 16) & 255u;
  if (groups > 120u) {
    groups = 120u;
  }
  if (banks > 78u) {
    banks = 78u;
  }
  rt->smmuPages = 1u << (((id1 >> 28) & 7u) + 1u);
  if (groups == 0u || banks < 4u || s2Banks >= banks ||
      (rt->smmuPages + banks) * 4096u > ZIZHAN_VPU_APPS_SMMU_SIZE) {
    (void)opSmmuUnmapQueues(rt);
    return -1;
  }

  unsigned freeSlot = 0xffffffffu;
  unsigned freeSlotPrev = 0xffffffffu;
  bool conflict = false;
  bool usedBanks[128] = {};
  for (unsigned i = 0u; i < groups; ++i) {
    const uint32_t smr = rt->smmuWin.r32(0x800u + 4u * i);
    const uint32_t s2cr = rt->smmuWin.r32(0xc00u + 4u * i);
    const bool active = exids ? ((s2cr & validS2cr) != 0u) : ((smr & validSmr) != 0u);
    if (!active) {
      freeSlotPrev = freeSlot;
      freeSlot = i;
      continue;
    }
    if (((s2cr >> 16) & 3u) == 0u && (s2cr & 255u) < 128u) {
      usedBanks[s2cr & 255u] = true;
    }
    const uint32_t entryMask = (smr >> 16) & (exids ? 0xffffu : 0x7fffu);
    const uint32_t combinedMask = entryMask | ZIZHAN_VPU_SID_MASK;
    if (((smr ^ sidNs) & sidMask & ~combinedMask) == 0u) {
      conflict = true;
    }
    if (needsDualSid && (((smr ^ sidPixel) & sidMask & ~combinedMask) == 0u)) {
      conflict = true;
    }
  }
  if (conflict || freeSlot == 0xffffffffu ||
      (needsDualSid && (freeSlotPrev == 0xffffffffu || freeSlotPrev == freeSlot))) {
    if (isProbe5) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU SMR conflict=%u slot0=0x%x slot1=0x%x\n",
            conflict ? 1u : 0u, freeSlot, freeSlotPrev);
    } else if (isProbe4) {
      IOLog("ZIZHAN_VPU_PROBE4: SMMU SMR conflict=%u slot0=0x%x slot1=0x%x\n",
            conflict ? 1u : 0u, freeSlot, freeSlotPrev);
    } else if (isProbe3) {
      IOLog("ZIZHAN_VPU_PROBE3: SMMU SMR conflict=%u slot0=0x%x slot1=0x%x\n",
            conflict ? 1u : 0u, freeSlot, freeSlotPrev);
    } else {
      IOLog("ZIZHAN_VPU_PROBE2: SMMU SMR conflict=%u free_slot=0x%x\n", conflict ? 1u : 0u, freeSlot);
    }
    (void)opSmmuUnmapQueues(rt);
    return -1;
  }

  unsigned chosenBank = 0xffffffffu;
  uint32_t chosenInitSctlr = 0u;
  const unsigned maxBankScan = banks - s2Banks;
  for (unsigned offTop = 0u; offTop < maxBankScan && offTop < 32u; ++offTop) {
    const unsigned b = banks - 1u - offTop;
    if (b < s2Banks || b >= 128u || usedBanks[b]) {
      continue;
    }
    const size_t cb = static_cast<size_t>(rt->smmuPages + b) * 4096u;
    const uint32_t sctlr = rt->smmuWin.r32(cb);
    if (sctlr == 0xffffffffu || (sctlr & 1u) != 0u) {
      continue;
    }
    chosenBank = b;
    chosenInitSctlr = sctlr;
    break;
  }
  if (chosenBank == 0xffffffffu) {
    if (isProbe5) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU no free context bank banks=%u s2=%u\n", banks, s2Banks);
    } else if (isProbe4) {
      IOLog("ZIZHAN_VPU_PROBE4: SMMU no free context bank banks=%u s2=%u\n", banks, s2Banks);
    } else if (isProbe3) {
      IOLog("ZIZHAN_VPU_PROBE3: SMMU no free context bank banks=%u s2=%u\n", banks, s2Banks);
    } else {
      IOLog("ZIZHAN_VPU_PROBE2: SMMU no free context bank banks=%u s2=%u\n", banks, s2Banks);
    }
    (void)opSmmuUnmapQueues(rt);
    return -1;
  }
  if (isProbe5) {
    IOLog("ZIZHAN_VPU_PROBE5: SMMU bank=%u slots=%u,%u init_sctlr=0x%x\n",
          chosenBank, freeSlot, freeSlotPrev, chosenInitSctlr);
  } else if (isProbe4) {
    IOLog("ZIZHAN_VPU_PROBE4: SMMU bank=%u slots=%u,%u init_sctlr=0x%x\n",
          chosenBank, freeSlot, freeSlotPrev, chosenInitSctlr);
  } else if (isProbe3) {
    IOLog("ZIZHAN_VPU_PROBE3: SMMU bank=%u slots=%u,%u init_sctlr=0x%x\n",
          chosenBank, freeSlot, freeSlotPrev, chosenInitSctlr);
  } else {
    IOLog("ZIZHAN_VPU_PROBE2: SMMU picked bank=%u slot=%u init_sctlr=0x%x\n",
          chosenBank, freeSlot, chosenInitSctlr);
  }

  for (unsigned b = 0u; b < banks; ++b) {
    if (b == chosenBank) {
      continue;
    }
    const size_t cb = static_cast<size_t>(rt->smmuPages + b) * 4096u;
    if ((rt->smmuWin.r32(cb) & 1u) == 0u) {
      continue;
    }
    uint64_t t0 = 0ULL;
    uint64_t t1 = 0ULL;
    (void)smmuIoRd64(rt, cb + 0x20u, &t0);
    (void)smmuIoRd64(rt, cb + 0x28u, &t1);
    if ((t0 >> 48) == ZIZHAN_VPU_ASID || (t1 >> 48) == ZIZHAN_VPU_ASID) {
      if (isProbe5) {
        IOLog("ZIZHAN_VPU_PROBE5: SMMU ASID 0x%x busy on bank=%u\n", ZIZHAN_VPU_ASID, b);
      } else if (isProbe4) {
        IOLog("ZIZHAN_VPU_PROBE4: SMMU ASID 0x%x busy on bank=%u\n", ZIZHAN_VPU_ASID, b);
      } else if (isProbe3) {
        IOLog("ZIZHAN_VPU_PROBE3: SMMU ASID 0x%x busy on bank=%u\n", ZIZHAN_VPU_ASID, b);
      } else {
        IOLog("ZIZHAN_VPU_PROBE2: SMMU ASID 0x%x busy on bank=%u\n", ZIZHAN_VPU_ASID, b);
      }
      (void)opSmmuUnmapQueues(rt);
      return -1;
    }
  }

  ArmSmmu4KRange *activeRanges = isProbe5
                                     ? rt->p5->smmuRanges
                                     : (isProbe3 ? rt->p3->smmuRanges : rt->smmuRanges);
  const size_t maxRanges = isProbe5
                               ? kSmmuMaxRangesP5
                               : (isProbe3 ? kSmmuMaxRangesP3 : kSmmuMaxRanges);
  size_t rangeCount = 0u;
  uint64_t curIova = queueIova;
  for (uint32_t i = 0u; i < pageCount; ++i) {
    if (rangeCount >= maxRanges) {
      (void)opSmmuUnmapQueues(rt);
      return -1;
    }
    activeRanges[rangeCount] = {
        curIova, pages[i].pa, pages[i].bytes,
        ArmSmmu4KRead | ArmSmmu4KWrite, 0u /* NC matching WC CPU mapping */, 2u /* outer-shareable */
    };
    curIova += pages[i].bytes;
    ++rangeCount;
  }
  if (isProbe3) {
    for (uint32_t i = 0u; i < rt->p3->decodeSpanCount; ++i) {
      if (rangeCount >= maxRanges) {
        (void)opSmmuUnmapQueues(rt);
        return -1;
      }
      activeRanges[rangeCount] = {
          rt->p3->decodeSpans[i].iova,
          rt->p3->decodeSpans[i].pa,
          rt->p3->decodeSpans[i].bytes,
          ArmSmmu4KRead | ArmSmmu4KWrite,
          0u /* NC matching WC CPU mapping */,
          2u /* outer-shareable */
      };
      ++rangeCount;
    }
  }
  if (isProbe5) {
    for (uint32_t i = 0u; i < rt->p5->decodeSpanCount; ++i) {
      if (rangeCount >= maxRanges) {
        (void)opSmmuUnmapQueues(rt);
        return -1;
      }
      activeRanges[rangeCount] = {
          rt->p5->decodeSpans[i].iova,
          rt->p5->decodeSpans[i].pa,
          rt->p5->decodeSpans[i].bytes,
          ArmSmmu4KRead | ArmSmmu4KWrite,
          0u /* NC matching WC CPU mapping */,
          2u /* outer-shareable */
      };
      ++rangeCount;
    }
    for (uint32_t i = 0u; i < rt->p5->encodeSpanCount; ++i) {
      if (rangeCount >= maxRanges) {
        (void)opSmmuUnmapQueues(rt);
        return -1;
      }
      activeRanges[rangeCount] = {
          rt->p5->encodeSpans[i].iova,
          rt->p5->encodeSpans[i].pa,
          rt->p5->encodeSpans[i].bytes,
          ArmSmmu4KRead | ArmSmmu4KWrite,
          0u /* NC for non-coherent Iris2 DMA; CPU side uses dc cvac/civac */,
          2u /* outer-shareable */
      };
      ++rangeCount;
    }
  }

  rt->smmuSlot = freeSlot;
  rt->smmuBank = chosenBank;
  rt->oldSmr = rt->smmuWin.r32(0x800u + 4u * rt->smmuSlot);
  rt->oldS2cr = rt->smmuWin.r32(0xc00u + 4u * rt->smmuSlot);
  if (isProbe3) {
    rt->p3->smmuSlotPixel = freeSlotPrev;
    rt->p3->oldSmrPixel = rt->smmuWin.r32(0x800u + 4u * rt->p3->smmuSlotPixel);
    rt->p3->oldS2crPixel = rt->smmuWin.r32(0xc00u + 4u * rt->p3->smmuSlotPixel);
  }
  if (isProbe5) {
    rt->p5->smmuSlotPixel = freeSlotPrev;
    rt->p5->oldSmrPixel = rt->smmuWin.r32(0x800u + 4u * rt->p5->smmuSlotPixel);
    rt->p5->oldS2crPixel = rt->smmuWin.r32(0xc00u + 4u * rt->p5->smmuSlotPixel);
  }

  size_t mappedPagesCap = static_cast<size_t>((ucRegionBytes / 4096u) + 16u);
  if (isProbe3) {
    mappedPagesCap = static_cast<size_t>((ucRegionBytes / 4096u) +
                                         (rt->p3->layout.total_backing_bytes / 4096u) + 64u);
  } else if (isProbe5) {
    mappedPagesCap = static_cast<size_t>((ucRegionBytes / 4096u) +
                                         (rt->p5->decLayout.total_backing_bytes / 4096u) +
                                         (rt->p5->encLayout.total_backing_bytes / 4096u) + 128u);
  }
  rt->smmuLower = {
      32u, 36u, rt->tablePa,
      mappedPagesCap
  };
  const ArmSmmu4KStatus buildSt = ArmSmmu4KBuild(
      &rt->smmuLower, activeRanges, rangeCount,
      reinterpret_cast<uint64_t *>(rt->smmuTables.va),
      tableAllocPages, &rt->smmuBuilt);
  if (buildSt != ArmSmmu4KSuccess) {
    if (isProbe5) {
      IOLog("ZIZHAN_VPU_PROBE5: ArmSmmu4KBuild failed status=%u\n", static_cast<unsigned>(buildSt));
    } else if (isProbe4) {
      IOLog("ZIZHAN_VPU_PROBE4: ArmSmmu4KBuild failed status=%u\n", static_cast<unsigned>(buildSt));
    } else if (isProbe3) {
      IOLog("ZIZHAN_VPU_PROBE3: ArmSmmu4KBuild failed status=%u\n", static_cast<unsigned>(buildSt));
    } else {
      IOLog("ZIZHAN_VPU_PROBE2: ArmSmmu4KBuild failed status=%u\n", static_cast<unsigned>(buildSt));
    }
    (void)opSmmuUnmapQueues(rt);
    return -1;
  }
  cleanToPoc(rt->smmuTables.va, rt->smmuBuilt.table_pages * 4096u);

  rt->smmuCc = {};
  rt->smmuCc.lower = &rt->smmuLower;
  rt->smmuCc.lower_tables = &rt->smmuBuilt;
  rt->smmuCc.id0 = id0;
  rt->smmuCc.id2 = id2;
  rt->smmuCc.asid = ZIZHAN_VPU_ASID;
  rt->smmuCc.coherent_walk = 1u;
  rt->smmuCc.polled_faults = 1u;
  rt->smmuCc.ignore_top_byte = 1u;
  rt->smmuCc.shared_asid = 1u;

  ArmSmmu4KIo io = {rt, rt->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
  ArmSmmu4KProgramResult prog{};
  const ArmSmmu4KStatus progSt = ArmSmmu4KProgramDisabledContext(&io, rt->smmuBank, &rt->smmuCc, 8192u, &prog);
  zizhan_cam_smmu_after_program(&rt->smmuSafety, progSt, &prog);
  if (progSt != ArmSmmu4KSuccess) {
    if (isProbe5) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU program failed status=%u bank=%u phase=%u\n",
            static_cast<unsigned>(progSt), rt->smmuBank, prog.phase);
    } else if (isProbe4) {
      IOLog("ZIZHAN_VPU_PROBE4: SMMU program failed status=%u bank=%u phase=%u\n",
            static_cast<unsigned>(progSt), rt->smmuBank, prog.phase);
    } else if (isProbe3) {
      IOLog("ZIZHAN_VPU_PROBE3: SMMU program failed status=%u bank=%u phase=%u\n",
            static_cast<unsigned>(progSt), rt->smmuBank, prog.phase);
    } else {
      IOLog("ZIZHAN_VPU_PROBE2: SMMU program failed status=%u bank=%u phase=%u\n",
            static_cast<unsigned>(progSt), rt->smmuBank, prog.phase);
    }
    (void)opSmmuUnmapQueues(rt);
    return -1;
  }

  const uint32_t wantSmr = validSmr | (uint32_t(ZIZHAN_VPU_SID_MASK) << 16) | uint32_t(sidNs);
  const uint32_t wantS2cr = rt->smmuBank | validS2cr;
  zizhan_cam_smmu_note_smr_written(&rt->smmuSafety);
  rt->smmuWin.w32(0xc00u + 4u * rt->smmuSlot, rt->smmuBank);
  rt->smmuWin.w32(0x800u + 4u * rt->smmuSlot, wantSmr);
  if (exids) {
    rt->smmuWin.w32(0xc00u + 4u * rt->smmuSlot, wantS2cr);
  }
  if (rt->smmuWin.r32(0x800u + 4u * rt->smmuSlot) != wantSmr ||
      rt->smmuWin.r32(0xc00u + 4u * rt->smmuSlot) != wantS2cr) {
    if (isProbe5) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU SMR/S2CR ns readback mismatch\n");
    } else if (isProbe4) {
      IOLog("ZIZHAN_VPU_PROBE4: SMMU SMR/S2CR ns readback mismatch\n");
    } else if (isProbe3) {
      IOLog("ZIZHAN_VPU_PROBE3: SMMU SMR/S2CR ns readback mismatch\n");
    } else {
      IOLog("ZIZHAN_VPU_PROBE2: SMMU SMR/S2CR readback mismatch\n");
    }
    (void)opSmmuUnmapQueues(rt);
    return -1;
  }

  if (isProbe3) {
    const uint32_t wantSmrPix =
        validSmr | (uint32_t(ZIZHAN_VPU_SID_MASK) << 16) | uint32_t(sidPixel);
    rt->p3->smmuPixelDirty = true;
    rt->smmuWin.w32(0xc00u + 4u * rt->p3->smmuSlotPixel, rt->smmuBank);
    rt->smmuWin.w32(0x800u + 4u * rt->p3->smmuSlotPixel, wantSmrPix);
    if (exids) {
      rt->smmuWin.w32(0xc00u + 4u * rt->p3->smmuSlotPixel, wantS2cr);
    }
    if (rt->smmuWin.r32(0x800u + 4u * rt->p3->smmuSlotPixel) != wantSmrPix ||
        rt->smmuWin.r32(0xc00u + 4u * rt->p3->smmuSlotPixel) != wantS2cr) {
      if (isProbe4) {
        IOLog("ZIZHAN_VPU_PROBE4: SMMU SMR/S2CR pixel readback mismatch\n");
      } else {
        IOLog("ZIZHAN_VPU_PROBE3: SMMU SMR/S2CR pixel readback mismatch\n");
      }
      (void)opSmmuUnmapQueues(rt);
      return -1;
    }
  }
  if (isProbe5) {
    const uint32_t wantSmrPix =
        validSmr | (uint32_t(ZIZHAN_VPU_SID_MASK) << 16) | uint32_t(sidPixel);
    rt->p5->smmuPixelDirty = true;
    rt->smmuWin.w32(0xc00u + 4u * rt->p5->smmuSlotPixel, rt->smmuBank);
    rt->smmuWin.w32(0x800u + 4u * rt->p5->smmuSlotPixel, wantSmrPix);
    if (exids) {
      rt->smmuWin.w32(0xc00u + 4u * rt->p5->smmuSlotPixel, wantS2cr);
    }
    if (rt->smmuWin.r32(0x800u + 4u * rt->p5->smmuSlotPixel) != wantSmrPix ||
        rt->smmuWin.r32(0xc00u + 4u * rt->p5->smmuSlotPixel) != wantS2cr) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU SMR/S2CR pixel readback mismatch\n");
      (void)opSmmuUnmapQueues(rt);
      return -1;
    }
  }

  rt->smmuInstalled = true;
  if (isProbe5 && secArpSetupLocked(rt) != 0) {
    IOLog("ZIZHAN_VPU_PROBE5: SEC setup refused, unwinding before PAS (HFI writes=0)\n");
    (void)opSmmuUnmapQueues(rt);
    return -1;
  }
  zizhan_vpu_wc_zero(reinterpret_cast<volatile uint8_t *>(rt->queueBuf.va), ucRegionBytes);
  *ucVaOut = reinterpret_cast<volatile uint8_t *>(rt->queueBuf.va);
  *sfrVaOut = reinterpret_cast<volatile uint32_t *>(rt->queueBuf.va + ZIZHAN_IRIS_SFR_OFFSET);
  *sfrIovaOut = sfrIova;
  return 0;
}

static int opPasInitImage(void *ctx, uint32_t pasId, uint64_t metaPa, uint64_t metaBytes) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || pasId != ZIZHAN_VPU_PAS_ID || metaPa != rt->metaPa ||
      metaBytes == 0ULL || metaBytes > rt->metaBuf.len) {
    return -1;
  }
  cleanToPoc(rt->metaBuf.va, rt->metaBuf.len);
  rt->lastScm = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_INIT_IMAGE,
                         qcom_scm_args(2u, QCOM_SCM_VAL, QCOM_SCM_RW, 0u),
                         pasId, metaPa, 0ULL, 0ULL, true);
  return (rt->lastScm.x0 == 0LL && rt->lastScm.x1 == 0ULL) ? 0 : -1;
}

static int opPasMemSetup(void *ctx, uint32_t pasId, uint64_t regionPa, uint64_t spanBytes) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || pasId != ZIZHAN_VPU_PAS_ID || regionPa != ZIZHAN_VPU_REGION_BASE ||
      spanBytes == 0ULL || spanBytes > ZIZHAN_VPU_REGION_SIZE) {
    return -1;
  }
  rt->lastScm = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_MEM_SETUP,
                         qcom_scm_args(3u, 0u, 0u, 0u),
                         pasId, regionPa, spanBytes, 0ULL, true);
  return (rt->lastScm.x0 == 0LL && rt->lastScm.x1 == 0ULL) ? 0 : -1;
}

static int opMapCarveoutWc(void *ctx, uint64_t regionPa, uint64_t regionBytes,
                           volatile uint8_t **wcVaOut) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || !wcVaOut || regionPa != ZIZHAN_VPU_REGION_BASE || regionBytes != ZIZHAN_VPU_REGION_SIZE) {
    return -1;
  }
  *wcVaOut = nullptr;
  if (!rt->carveoutWin.open(regionPa, static_cast<size_t>(regionBytes), kIOMapWriteCombineCache)) {
    return -1;
  }
  *wcVaOut = rt->carveoutWin.va;
  return 0;
}

static int opReadFwSegment(void *ctx, uint32_t segIndex, uint64_t fileOffset,
                           volatile uint8_t *wcDst, uint64_t fileSize) {
  (void)segIndex;
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || !wcDst || !rt->carveoutWin.va) {
    return -1;
  }
  uint64_t done = 0ULL;
  while (done < fileSize) {
    const size_t chunk = (fileSize - done > kFwBounceBytes)
                             ? kFwBounceBytes
                             : static_cast<size_t>(fileSize - done);
    if (rt->fw.readAt(fileOffset + done, rt->bounce, chunk) != 0) {
      return -1;
    }
    zizhan_vpu_wc_copy(wcDst + done, rt->bounce, chunk);
    done += chunk;
  }
  return 0;
}

static int opUnmapCarveoutWc(void *ctx, volatile uint8_t *wcVa, uint64_t regionBytes) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || regionBytes != ZIZHAN_VPU_REGION_SIZE || !rt->carveoutWin.map || rt->carveoutWin.va != wcVa) {
    return -1;
  }
  __asm__ volatile("dsb sy" ::: "memory");
  rt->carveoutWin.close();
  __asm__ volatile("dsb sy\n\tisb" ::: "memory");
  return 0;
}

static int opPasAuthAndReset(void *ctx, uint32_t pasId) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || pasId != ZIZHAN_VPU_PAS_ID) {
    return -1;
  }
  /* Second kernel-level hard lock: refuse SMC if 0x85700000 IOMemoryMap is still alive. */
  if (rt->carveoutWin.map != nullptr || rt->carveoutWin.va != nullptr) {
    return -1;
  }
  if (rt->p5) {
    rt->p5->fwBooted = true; /* conservatively live from the attempt on */
  }
  rt->lastScm = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_AUTH_AND_RESET,
                         qcom_scm_args(1u, 0u, 0u, 0u),
                         pasId, 0ULL, 0ULL, 0ULL, true);
  return (rt->lastScm.x0 == 0LL && rt->lastScm.x1 == 0ULL) ? 0 : -1;
}

static int opPasShutdown(void *ctx, uint32_t pasId, int64_t *scmX0Out) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || pasId != ZIZHAN_VPU_PAS_ID) {
    if (scmX0Out) {
      *scmX0Out = -1LL;
    }
    return -1;
  }
  /* retryBusy=false: ZizhanVpuPlan Step 10d performs the bounded 50 ms retry on -12 / 0xffcfffb8. */
  rt->lastScm = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_SHUTDOWN,
                         qcom_scm_args(1u, 0u, 0u, 0u),
                         pasId, 0ULL, 0ULL, 0ULL, false);
  if (scmX0Out) {
    *scmX0Out = (rt->lastScm.x0 != 0LL) ? rt->lastScm.x0 : static_cast<int64_t>(rt->lastScm.x1);
  }
  const bool ok = (rt->lastScm.x0 == 0LL && rt->lastScm.x1 == 0ULL);
  if (ok && rt->p5) {
    rt->p5->fwShutdownOk = true;
  }
  return ok ? 0 : -1;
}

static int opMpVideoVar(void *ctx, uint32_t cpStart, uint32_t cpSize,
                        uint32_t nonpixelStart, uint32_t nonpixelSize) {
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt) {
    return -1;
  }
  if (rt->p5) {
    /* Phase 5A: the host-tested packer (fn 0x42000c08, arginfo 0x4) defines the register image. */
    ZizhanVpuScmCall call;
    if (zizhan_vpu_scm_mp_video_var_pack(cpStart, cpSize, nonpixelStart, nonpixelSize, &call) != 0 ||
        call.fn != qcom_scm_fn(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_VIDEO_VAR)) {
      return -1;
    }
    rt->lastScm = scmCall4(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_VIDEO_VAR, call.arginfo,
                           call.x2, call.x3, call.x4, call.x5, true);
    IOLog("ZIZHAN_VPU_PROBE5: MP_VIDEO_VAR fn=0x%x cp=0x%x+0x%x np=0x%x+0x%x x0=%lld x1=0x%llx\n",
          call.fn, cpStart, cpSize, nonpixelStart, nonpixelSize,
          static_cast<long long>(rt->lastScm.x0), static_cast<unsigned long long>(rt->lastScm.x1));
    return (rt->lastScm.x0 == 0LL && rt->lastScm.x1 == 0ULL) ? 0 : -1;
  }
  /* 4 scalar VAL args fit directly into x2..x5 (MAX_QCOM_SCM_REGS == 4 -> arginfo = 4u). */
  rt->lastScm = scmCall4(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_VIDEO_VAR,
                         4u, cpStart, cpSize, nonpixelStart, nonpixelSize, true);
  return (rt->lastScm.x0 == 0LL && rt->lastScm.x1 == 0ULL) ? 0 : -1;
}

static void opPollPauseUs(void *, uint32_t us) {
  delayUsHelper(us);
}

static int opRecordPass(void *, const ZizhanVpuProbeSummary *summary) {
  return (summary && summary->fw_version[0] != '\0') ? 0 : -1;
}

static int opRunDecodeSession(void *ctx, volatile uint8_t *ucVa,
                              const volatile uint8_t *sfrVa,
                              uint32_t *ioHeaderId, uint32_t *ioPacketId) {
  (void)sfrVa;
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || !rt->p3 || !ucVa || !ioHeaderId || !ioPacketId || !rt->p3->decodeBuf.va) {
    return -1;
  }
  ZizhanVpuDecodeRequest dreq{};
  dreq.layout = &rt->p3->layout;
  dreq.decode_backing_va = reinterpret_cast<volatile uint8_t *>(rt->p3->decodeBuf.va);
  dreq.decode_backing_bytes = static_cast<uint32_t>(rt->p3->decodeBuf.len);
  dreq.uc_iova = kQueueIova;
  dreq.uc_bytes = ZIZHAN_IRIS_UC_REGION_SIZE;
  dreq.expected_y = ZIZHAN_VPU_DEC_EXPECTED_Y;
  dreq.expected_u = ZIZHAN_VPU_DEC_EXPECTED_U;
  dreq.expected_v = ZIZHAN_VPU_DEC_EXPECTED_V;
  dreq.pixel_tolerance = ZIZHAN_VPU_DEC_PIXEL_TOLERANCE;
  dreq.ipsc_poll_limit = 40u;
  dreq.frame_poll_limit = kHfiPollLimit;
  dreq.close_poll_limit = 100u;
  dreq.vidc_io = {&rt->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
  dreq.poll_pause_us = opPollPauseUs;
  dreq.pause_context = rt;
  if (rt->p3->probeMode == 4u) {
    dreq.codec = ZIZHAN_HFI_CODEC_DECODE_HEVC;
    dreq.bitstream = kZizhanVpuHevcIdr128x128;
    dreq.bitstream_bytes = static_cast<uint32_t>(sizeof(kZizhanVpuHevcIdr128x128));
    return zizhan_vpu_decode_hevc_probe4_run(
        &dreq, ucVa, ioHeaderId, ioPacketId, &rt->p3->decState);
  }
  dreq.codec = ZIZHAN_HFI_CODEC_DECODE_AVC;
  dreq.bitstream = kZizhanVpuH264Idr128x128;
  dreq.bitstream_bytes = static_cast<uint32_t>(sizeof(kZizhanVpuH264Idr128x128));
  return zizhan_vpu_decode_h264_probe3_run(
      &dreq, ucVa, ioHeaderId, ioPacketId, &rt->p3->decState);
}

static int opRunProbe5Session(void *ctx, volatile uint8_t *ucVa,
                              const volatile uint8_t *sfrVa,
                              uint32_t *ioHeaderId, uint32_t *ioPacketId) {
  (void)sfrVa;
  auto *rt = static_cast<Probe2Runtime *>(ctx);
  if (!rt || !rt->p5 || !ucVa || !ioHeaderId || !ioPacketId ||
      !rt->p5->encodeBuf.va || !rt->p5->decodeBuf.va) {
    return -1;
  }
  ZizhanVpuEncodeRequest &ereq = rt->p5->encReq;
  zizhan_vpu_mem_zero_local(&ereq, sizeof(ereq));
  ereq.arp_secure_ready = zizhan_vpu_sec_arp_ready(&rt->p5->secArp);
  ereq.codec = ZIZHAN_HFI_CODEC_ENCODE_AVC;
  ereq.session_id = ZIZHAN_VPU_ENC_SESSION_ID;
  ereq.layout = &rt->p5->encLayout;
  ereq.encode_backing_va = reinterpret_cast<volatile uint8_t *>(rt->p5->encodeBuf.va);
  ereq.encode_backing_bytes = static_cast<uint32_t>(rt->p5->encodeBuf.len);
  ereq.uc_iova = kQueueIova;
  ereq.uc_bytes = ZIZHAN_IRIS_UC_REGION_SIZE;
  ereq.width = ZIZHAN_VPU_ENC_DEFAULT_WIDTH;
  ereq.height = ZIZHAN_VPU_ENC_DEFAULT_HEIGHT;
  ereq.fps = ZIZHAN_VPU_ENC_DEFAULT_FPS;
  ereq.gop_frames = ZIZHAN_VPU_ENC_DEFAULT_GOP;
  ereq.b_frames = ZIZHAN_VPU_ENC_DEFAULT_B_FRAMES;
  ereq.bitrate_bps = ZIZHAN_VPU_ENC_DEFAULT_BITRATE;
  ereq.rc_type = ZIZHAN_HFI_RC_VBR_CFR;
  ereq.work_mode = ZIZHAN_HFI_STAGE_2;
  ereq.profile = ZIZHAN_HFI_H264_PROFILE_CONSTRAINED_BASE;
  ereq.level = ZIZHAN_HFI_H264_LEVEL_2_0;
  ereq.color_info = ZIZHAN_HFI_DEFAULT_COLOR_INFO;
  ereq.src_y = ZIZHAN_VPU_DEC_EXPECTED_Y;
  ereq.src_u = ZIZHAN_VPU_DEC_EXPECTED_U;
  ereq.src_v = ZIZHAN_VPU_DEC_EXPECTED_V;
  ereq.cmd_poll_limit = kHfiPollLimit;
  ereq.frame_poll_limit = kHfiPollLimit;
  ereq.close_poll_limit = 100u;
  ereq.vidc_io = {&rt->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
  ereq.poll_pause_us = opPollPauseUs;
  ereq.pause_context = rt;
  ereq.clean_input_poc = cleanInputPocCb;
  ereq.invalidate_output_poc = invalidateOutputPocCb;
  ereq.cache_context = rt;

  return zizhan_vpu_encode_decode_loopback_run(
      &ereq,
      &rt->p5->decLayout,
      reinterpret_cast<volatile uint8_t *>(rt->p5->decodeBuf.va),
      static_cast<uint32_t>(rt->p5->decodeBuf.len),
      40u,
      ucVa,
      ioHeaderId,
      ioPacketId,
      &rt->p5->encState,
      &rt->p5->decState);
}

static int openProbeFirmware(FwSource &fw) {
  if (fw.openChosen() == 0) {
    return 0;
  }
  for (unsigned wait = 0u; wait < 90u && !rootVolumeMounted(); ++wait) {
    IOSleep(500u);
  }
  int rc = fw.openVnode("/pong/firmware/vpu20_4v.mbn");
  if (rc == 0) {
    return 0;
  }
  rc = fw.openVnode("/pong/vpu20_4v.mbn");
  return rc;
}

static void runProbe2Once() {
  IOSleep(12000u);
  if (!boardIsZizhan()) {
    IOLog("ZIZHAN_VPU_PROBE2: SKIP foreign-board writes=0\n");
    return;
  }
  if (!zizhan_cam_smmu_allow_setup(&gVpuSmmuQuarantined)) {
    IOLog("ZIZHAN_VPU_PROBE2: SKIP smmu-quarantined writes=0\n");
    return;
  }
  if (zizhan_sleep_in_progress() != 0) {
    IOLog("ZIZHAN_VPU_PROBE2: SKIP sleep-in-progress writes=0\n");
    return;
  }

  /* On SM8475 Gunyah/TZ, QCOM_SCM_PAS_IS_SUPPORTED returns x0=0, x1=0 (SMCCC result_type=0,
   * result[0] in x2) for all supported PAS IDs (ADSP=1, MPSS=4, VPU=9, SLPI=12, ZAP=13) and
   * x0 != 0 for unsupported PAS IDs (verified in vpu01-probe2-1130 & ZizhanSlpi.cpp:1280-1287). */
  const ScmReply sup = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_IS_SUPPORTED,
                                qcom_scm_args(1u, 0u, 0u, 0u),
                                ZIZHAN_VPU_PAS_ID, 0ULL, 0ULL, 0ULL, true);
  if (sup.x0 != 0LL) {
    IOLog("ZIZHAN_VPU_PROBE2: SKIP pas9-unsupported pas_x0=%lld pas_x1=0x%llx pas_x2=0x%llx pas_x3=0x%llx writes=0\n",
          static_cast<long long>(sup.x0),
          static_cast<unsigned long long>(sup.x1),
          static_cast<unsigned long long>(sup.x2),
          static_cast<unsigned long long>(sup.x3));
    return;
  }
  IOLog("ZIZHAN_VPU_PROBE2: pas9-check x0=0 x1=0x%llx x2=0x%llx x3=0x%llx\n",
        static_cast<unsigned long long>(sup.x1),
        static_cast<unsigned long long>(sup.x2),
        static_cast<unsigned long long>(sup.x3));

  for (unsigned wait = 0u; wait < 60u && !pong_ufs_ready(); ++wait) {
    IOSleep(500u);
  }
  if (!pong_ufs_ready()) {
    IOLog("ZIZHAN_VPU_PROBE2: SKIP ufs-smmu-not-ready writes=0\n");
    return;
  }

  auto *rt = static_cast<Probe2Runtime *>(IOMallocData(sizeof(Probe2Runtime)));
  if (!rt) {
    IOLog("ZIZHAN_VPU_PROBE2: FAIL alloc-runtime writes=0\n");
    return;
  }
  bzero(rt, sizeof(*rt));
  rt->fw.label = "none";
  rt->lastScm.x0 = -1LL;
  bool hwBusyHeld = false;

  do {
    const int openRc = openProbeFirmware(rt->fw);
    if (openRc != 0) {
      IOLog("ZIZHAN_VPU_PROBE2: SKIP firmware-missing tried=/pong/firmware/vpu20_4v.mbn,/pong/vpu20_4v.mbn open_rc=%d writes=0\n",
            openRc);
      break;
    }

    const int fwRc = zizhan_vpu_fw_parse_and_place(
        &rt->fwPlan, rt->fw.size, FwSource::mdtReadCb, &rt->fw);
    if (fwRc != ZIZHAN_VPU_FW_OK) {
      IOLog("ZIZHAN_VPU_PROBE2: FAIL step=1 fw_parse_rc=%d src=%s size=%llu writes=0\n",
            fwRc, rt->fw.label, static_cast<unsigned long long>(rt->fw.size));
      break;
    }

    /* Hold ZizhanSleep hardware-busy guard across all DMA/MMIO & Steps 2..10 hardware operations;
     * double-check zizhan_sleep_in_progress() after incrementing busy count to prevent TOCTOU. */
    if (zizhan_sleep_in_progress() != 0) {
      IOLog("ZIZHAN_VPU_PROBE2: SKIP sleep-in-progress writes=0\n");
      break;
    }
    zizhan_cam_note_hw_busy(1);
    hwBusyHeld = true;
    if (zizhan_sleep_in_progress() != 0) {
      zizhan_cam_note_hw_busy(-1);
      hwBusyHeld = false;
      IOLog("ZIZHAN_VPU_PROBE2: SKIP sleep-in-progress writes=0\n");
      break;
    }

    const size_t metaAllocBytes = static_cast<size_t>((rt->fwPlan.meta_bytes + 4095ULL) & ~4095ULL);
    if (!rt->metaBuf.allocate(metaAllocBytes, true /* contiguous */, false /* normal WB */, true /* prefer <4G */)) {
      IOLog("ZIZHAN_VPU_PROBE2: FAIL step=1 meta-alloc bytes=%lu writes=0\n",
            static_cast<unsigned long>(metaAllocBytes));
      break;
    }
    rt->metaPa = rt->metaBuf.contiguousPa();
    if (rt->metaPa == 0ULL) {
      IOLog("ZIZHAN_VPU_PROBE2: FAIL step=1 meta-pa-invalid writes=0\n");
      break;
    }
    zizhan_vpu_mem_zero_local(rt->metaBuf.va, metaAllocBytes);
    if (zizhan_vpu_fw_extract_metadata(&rt->fwPlan, FwSource::mdtReadCb, &rt->fw,
                                       rt->metaBuf.va, metaAllocBytes) != ZIZHAN_VPU_FW_OK) {
      IOLog("ZIZHAN_VPU_PROBE2: FAIL step=1 meta-read src=%s writes=0\n", rt->fw.label);
      break;
    }
    cleanToPoc(rt->metaBuf.va, metaAllocBytes);

    if (!rt->queueBuf.allocate(ZIZHAN_IRIS_UC_REGION_SIZE, false, true /* WC */, false) ||
        !rt->queueBuf.extractPages(rt->queuePages, kQueuePagesMax, &rt->queuePageCount)) {
      IOLog("ZIZHAN_VPU_PROBE2: FAIL step=1 queue-dma-alloc writes=0\n");
      break;
    }

    if (!rt->gccWin.open(ZIZHAN_VPU_GCC_VIDEO_BCR, 0x1000u) ||
        !rt->videoccWin.open(ZIZHAN_VPU_VIDEO_CC_BASE, ZIZHAN_VPU_VIDEO_CC_SIZE) ||
        !rt->vidcWin.open(ZIZHAN_VPU_VIDC_BASE, ZIZHAN_VPU_VIDC_SIZE)) {
      IOLog("ZIZHAN_VPU_PROBE2: FAIL step=1 mmio-map writes=0\n");
      break;
    }

    ZizhanVpuProbeRequest req{};
    req.fw_segments = rt->fwPlan.segments;
    req.fw_segment_count = rt->fwPlan.segment_count;
    req.fw_span_bytes = rt->fwPlan.span_bytes;
    req.meta_pa = rt->metaPa;
    req.meta_bytes = rt->fwPlan.meta_bytes;
    req.relocatable = rt->fwPlan.relocatable;
    req.queue_iova = kQueueIova;
    req.queue_pages = rt->queuePages;
    req.queue_page_count = rt->queuePageCount;
    req.pll0_cfg = zizhan_vpu_sm8475_pll0_default();
    req.mmio_poll_limit = kMmioPollLimit;
    req.hfi_poll_limit = kHfiPollLimit;

    ZizhanVpuProbeOps ops{};
    ops.context = rt;
    ops.gcc_io = {&rt->gccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.videocc_io = {&rt->videoccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.vidc_io = {&rt->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.rpmh_vote = opRpmhVote;
    ops.smmu_lease_lock = opSmmuLeaseLock;
    ops.smmu_lease_unlock = opSmmuLeaseUnlock;
    ops.smmu_map_queues = opSmmuMapQueues;
    ops.smmu_unmap_queues = opSmmuUnmapQueues;
    ops.pas_init_image = opPasInitImage;
    ops.pas_mem_setup = opPasMemSetup;
    ops.map_carveout_wc = opMapCarveoutWc;
    ops.read_fw_segment = opReadFwSegment;
    ops.unmap_carveout_wc = opUnmapCarveoutWc;
    ops.pas_auth_and_reset = opPasAuthAndReset;
    ops.pas_shutdown = opPasShutdown;
    ops.mp_video_var = opMpVideoVar;
    ops.poll_pause_us = opPollPauseUs;
    ops.record_pass = opRecordPass;

    IOLog("ZIZHAN_VPU_PROBE2: RUNNING fw=%.48s bytes=%llu meta_pa=0x%llx meta_bytes=%llu\n",
          rt->fw.label,
          static_cast<unsigned long long>(rt->fw.size),
          static_cast<unsigned long long>(rt->metaPa),
          static_cast<unsigned long long>(rt->fwPlan.meta_bytes));
    IOLog("ZIZHAN_VPU_PROBE2: RUNNING_MAP span=0x%llx pt_load=%u/%u q_iova=0x%x sfr_iova=0x%x spans=%u\n",
          static_cast<unsigned long long>(rt->fwPlan.span_bytes),
          rt->fwPlan.loadable_count,
          rt->fwPlan.pt_load_total,
          req.queue_iova,
          req.queue_iova + ZIZHAN_IRIS_SFR_OFFSET,
          rt->queuePageCount);

    const int rc = zizhan_vpu_probe2_run(&req, &ops, &rt->state);
    if (rc == ZIZHAN_VPU_OK && rt->state.probe_passed != 0) {
      const unsigned quarantined =
          (__atomic_load_n(&gVpuSmmuQuarantined, __ATOMIC_ACQUIRE) != 0u ||
           rt->state.smmu_quarantined != 0)
              ? 1u
              : 0u;
      IOLog("ZIZHAN_VPU_PROBE2: PASS fw_ver=\"%.96s\" pas_id=%u ctrl_status=0x%x\n",
            rt->state.summary.fw_version,
            rt->state.summary.pas_id,
            rt->state.ctrl_status);
      IOLog("ZIZHAN_VPU_PROBE2: PASS_TEARDOWN q_iova=0x%x slot=%u bank=%u fsr=0x%x pas_off_x0=%lld td_rc=%d\n",
            rt->state.summary.queue_iova,
            rt->smmuSlot,
            rt->smmuBank,
            rt->lastSmmuFsr,
            static_cast<long long>(rt->state.pas_shutdown_x0),
            rt->state.teardown_rc);
      IOLog("ZIZHAN_VPU_PROBE2: PASS_STATE quarantine=%u rpmh_held=%d clocks_on=%d smmu_mapped=%d wc_mapped=%d\n",
            quarantined,
            rt->state.rpmh_votes_held,
            rt->state.clocks_enabled,
            rt->state.smmu_mapped,
            rt->state.carveout_wc_mapped);
    } else {
      IOLog("ZIZHAN_VPU_PROBE2: FAIL step=%u last=%u rc=%d td_rc=%d ctrl=0x%x hfi_err=0x%x pas_x0=%lld\n",
            rt->state.failed_step,
            rt->state.last_step_reached,
            rc,
            rt->state.teardown_rc,
            rt->state.ctrl_status,
            rt->state.hfi_error_type,
            static_cast<long long>(rt->state.pas_shutdown_x0));
      IOLog("ZIZHAN_VPU_PROBE2: FAIL_SCM fn=0x%x x0=%lld x1=0x%llx x2=0x%llx x3=0x%llx fsr=0x%x far=0x%llx\n",
            rt->lastScm.fn,
            static_cast<long long>(rt->lastScm.x0),
            static_cast<unsigned long long>(rt->lastScm.x1),
            static_cast<unsigned long long>(rt->lastScm.x2),
            static_cast<unsigned long long>(rt->lastScm.x3),
            rt->lastSmmuFsr,
            static_cast<unsigned long long>(rt->lastSmmuFar));
      IOLog("ZIZHAN_VPU_PROBE2: FAIL_SFR r=%d c=%d m=%d w=%d sfr=\"%.120s\"\n",
            rt->state.rpmh_votes_held,
            rt->state.clocks_enabled,
            rt->state.smmu_mapped,
            rt->state.carveout_wc_mapped,
            rt->state.sfr_message);
    }
  } while (false);

  rt->carveoutWin.close();
  rt->vidcWin.close();
  rt->videoccWin.close();
  rt->gccWin.close();
  rt->smmuWin.close();
  if (rt->state.smmu_mapped != 0 ||
      rt->state.smmu_quarantined != 0 ||
      rt->smmuInstalled ||
      !zizhan_cam_smmu_can_free_tables(&rt->smmuSafety) ||
      __atomic_load_n(&gVpuSmmuQuarantined, __ATOMIC_ACQUIRE) != 0u) {
    __atomic_store_n(&gVpuSmmuQuarantined, 1u, __ATOMIC_RELEASE);
    if (rt->smmuTables.desc) {
      IOLog("ZIZHAN_VPU_PROBE2: SMMU quarantine 64KiB tables pa=0x%llx bank=%u\n",
            static_cast<unsigned long long>(rt->tablePa), rt->smmuBank);
      rt->smmuTables.desc = nullptr;
      rt->smmuTables.prepared = false;
      rt->smmuTables.va = nullptr;
      rt->smmuTables.len = 0u;
    }
    if (rt->queueBuf.desc) {
      IOLog("ZIZHAN_VPU_PROBE2: SMMU quarantine 4MiB queueBuf iova=0x%x bank=%u\n",
            kQueueIova, rt->smmuBank);
      rt->queueBuf.desc = nullptr;
      rt->queueBuf.prepared = false;
      rt->queueBuf.va = nullptr;
      rt->queueBuf.len = 0u;
    }
  } else {
    rt->smmuTables.release();
    rt->queueBuf.release();
  }
  rt->metaBuf.release();
  rt->fw.close();
  if (hwBusyHeld) {
    zizhan_cam_note_hw_busy(-1);
    hwBusyHeld = false;
  }
  IOFreeData(rt, sizeof(Probe2Runtime));
}

static void runProbe3Once() {
  IOSleep(12000u);
  if (!boardIsZizhan()) {
    IOLog("ZIZHAN_VPU_PROBE3: SKIP foreign-board writes=0\n");
    return;
  }
  if (!zizhan_cam_smmu_allow_setup(&gVpuSmmuQuarantined)) {
    IOLog("ZIZHAN_VPU_PROBE3: SKIP smmu-quarantined writes=0\n");
    return;
  }
  if (zizhan_sleep_in_progress() != 0) {
    IOLog("ZIZHAN_VPU_PROBE3: SKIP sleep-in-progress writes=0\n");
    return;
  }

  const ScmReply sup = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_IS_SUPPORTED,
                                qcom_scm_args(1u, 0u, 0u, 0u),
                                ZIZHAN_VPU_PAS_ID, 0ULL, 0ULL, 0ULL, true);
  if (sup.x0 != 0LL) {
    IOLog("ZIZHAN_VPU_PROBE3: SKIP pas9-unsupported x0=%lld x1=0x%llx x2=0x%llx writes=0\n",
          static_cast<long long>(sup.x0),
          static_cast<unsigned long long>(sup.x1),
          static_cast<unsigned long long>(sup.x2));
    return;
  }

  for (unsigned wait = 0u; wait < 60u && !pong_ufs_ready(); ++wait) {
    IOSleep(500u);
  }
  if (!pong_ufs_ready()) {
    IOLog("ZIZHAN_VPU_PROBE3: SKIP ufs-smmu-not-ready writes=0\n");
    return;
  }

  auto *rt = static_cast<Probe2Runtime *>(IOMallocData(sizeof(Probe2Runtime)));
  if (!rt) {
    IOLog("ZIZHAN_VPU_PROBE3: FAIL alloc-runtime writes=0\n");
    return;
  }
  bzero(rt, sizeof(*rt));
  rt->fw.label = "none";
  rt->lastScm.x0 = -1LL;

  rt->p3 = static_cast<Probe3SessionCtx *>(IOMallocData(sizeof(Probe3SessionCtx)));
  if (!rt->p3) {
    IOFreeData(rt, sizeof(Probe2Runtime));
    IOLog("ZIZHAN_VPU_PROBE3: FAIL alloc-p3-ctx writes=0\n");
    return;
  }
  bzero(rt->p3, sizeof(*rt->p3));
  bool hwBusyHeld = false;

  do {
    if (zizhan_vpu_decode_layout_init(&rt->p3->layout, ZIZHAN_VPU_DEC_IOVA_BASE) != 0 ||
        !zizhan_vpu_decode_layout_valid(&rt->p3->layout, kQueueIova, ZIZHAN_IRIS_UC_REGION_SIZE)) {
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=1 decode-layout-invalid writes=0\n");
      break;
    }

    const int openRc = openProbeFirmware(rt->fw);
    if (openRc != 0) {
      IOLog("ZIZHAN_VPU_PROBE3: SKIP firmware-missing open_rc=%d writes=0\n", openRc);
      break;
    }

    const int fwRc = zizhan_vpu_fw_parse_and_place(
        &rt->fwPlan, rt->fw.size, FwSource::mdtReadCb, &rt->fw);
    if (fwRc != ZIZHAN_VPU_FW_OK) {
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=1 fw_parse_rc=%d size=%llu writes=0\n",
            fwRc, static_cast<unsigned long long>(rt->fw.size));
      break;
    }

    if (zizhan_sleep_in_progress() != 0) {
      IOLog("ZIZHAN_VPU_PROBE3: SKIP sleep-in-progress writes=0\n");
      break;
    }
    zizhan_cam_note_hw_busy(1);
    hwBusyHeld = true;
    if (zizhan_sleep_in_progress() != 0) {
      zizhan_cam_note_hw_busy(-1);
      hwBusyHeld = false;
      IOLog("ZIZHAN_VPU_PROBE3: SKIP sleep-in-progress writes=0\n");
      break;
    }

    const size_t metaAllocBytes = static_cast<size_t>((rt->fwPlan.meta_bytes + 4095ULL) & ~4095ULL);
    if (!rt->metaBuf.allocate(metaAllocBytes, true, false, true)) {
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=1 meta-alloc bytes=%lu writes=0\n",
            static_cast<unsigned long>(metaAllocBytes));
      break;
    }
    rt->metaPa = rt->metaBuf.contiguousPa();
    if (rt->metaPa == 0ULL) {
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=1 meta-pa-invalid writes=0\n");
      break;
    }
    zizhan_vpu_mem_zero_local(rt->metaBuf.va, metaAllocBytes);
    if (zizhan_vpu_fw_extract_metadata(&rt->fwPlan, FwSource::mdtReadCb, &rt->fw,
                                       rt->metaBuf.va, metaAllocBytes) != ZIZHAN_VPU_FW_OK) {
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=1 meta-read writes=0\n");
      break;
    }
    cleanToPoc(rt->metaBuf.va, metaAllocBytes);

    if (!rt->queueBuf.allocate(ZIZHAN_IRIS_UC_REGION_SIZE, false, true, false) ||
        !rt->queueBuf.extractPages(rt->queuePages, kQueuePagesMax, &rt->queuePageCount)) {
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=1 queue-dma-alloc writes=0\n");
      break;
    }

    if (!rt->p3->decodeBuf.allocate(rt->p3->layout.total_backing_bytes, false, true, false) ||
        !rt->p3->decodeBuf.extractPages(
            rt->p3->decodePages, kDecodePagesMax, &rt->p3->decodePageCount)) {
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=1 decode-dma-alloc bytes=0x%x writes=0\n",
            rt->p3->layout.total_backing_bytes);
      break;
    }

    if (!rt->gccWin.open(ZIZHAN_VPU_GCC_VIDEO_BCR, 0x1000u) ||
        !rt->videoccWin.open(ZIZHAN_VPU_VIDEO_CC_BASE, ZIZHAN_VPU_VIDEO_CC_SIZE) ||
        !rt->vidcWin.open(ZIZHAN_VPU_VIDC_BASE, ZIZHAN_VPU_VIDC_SIZE)) {
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=1 mmio-map writes=0\n");
      break;
    }

    ZizhanVpuProbeRequest req{};
    req.fw_segments = rt->fwPlan.segments;
    req.fw_segment_count = rt->fwPlan.segment_count;
    req.fw_span_bytes = rt->fwPlan.span_bytes;
    req.meta_pa = rt->metaPa;
    req.meta_bytes = rt->fwPlan.meta_bytes;
    req.relocatable = rt->fwPlan.relocatable;
    req.queue_iova = kQueueIova;
    req.queue_pages = rt->queuePages;
    req.queue_page_count = rt->queuePageCount;
    req.pll0_cfg = zizhan_vpu_sm8475_pll0_default();
    req.mmio_poll_limit = kMmioPollLimit;
    req.hfi_poll_limit = kHfiPollLimit;

    ZizhanVpuProbeOps ops{};
    ops.context = rt;
    ops.gcc_io = {&rt->gccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.videocc_io = {&rt->videoccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.vidc_io = {&rt->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.rpmh_vote = opRpmhVote;
    ops.smmu_lease_lock = opSmmuLeaseLock;
    ops.smmu_lease_unlock = opSmmuLeaseUnlock;
    ops.smmu_map_queues = opSmmuMapQueues;
    ops.smmu_unmap_queues = opSmmuUnmapQueues;
    ops.pas_init_image = opPasInitImage;
    ops.pas_mem_setup = opPasMemSetup;
    ops.map_carveout_wc = opMapCarveoutWc;
    ops.read_fw_segment = opReadFwSegment;
    ops.unmap_carveout_wc = opUnmapCarveoutWc;
    ops.pas_auth_and_reset = opPasAuthAndReset;
    ops.pas_shutdown = opPasShutdown;
    ops.mp_video_var = opMpVideoVar;
    ops.poll_pause_us = opPollPauseUs;
    ops.record_pass = opRecordPass;
    ops.run_session = opRunDecodeSession;

    IOLog("ZIZHAN_VPU_PROBE3: RUNNING fw=%s bytes=%llu q_iova=0x%x dec_iova=0x%x..0x%x dec_bytes=0x%x\n",
          rt->fw.label,
          static_cast<unsigned long long>(rt->fw.size),
          req.queue_iova,
          rt->p3->layout.iova_base,
          rt->p3->layout.iova_end,
          rt->p3->layout.total_backing_bytes);

    const int rc = zizhan_vpu_probe2_run(&req, &ops, &rt->state);
    const ZizhanVpuDecodeState &ds = rt->p3->decState;
    if (rc == ZIZHAN_VPU_OK && rt->state.probe_passed != 0) {
      IOLog("ZIZHAN_VPU_PROBE3: PASS codec=h264 w=%u h=%u filled=%u y_avg=%u u_avg=%u v_avg=%u y_med=%u u_med=%u v_med=%u\n",
            ds.verify.width,
            ds.verify.height,
            ds.verify.filled_bytes,
            ds.verify.y_avg,
            ds.verify.u_avg,
            ds.verify.v_avg,
            ds.verify.y_med,
            ds.verify.u_med,
            ds.verify.v_med);
      IOLog("ZIZHAN_VPU_PROBE3: TEARDOWN ipsc=%d closed=%d pas_x0=%lld td_rc=%d fsr=0x%x rpmh=%d clk=%d smmu=%d fw=\"%.48s\"\n",
            ds.ipsc_received,
            ds.session_closed,
            static_cast<long long>(rt->state.pas_shutdown_x0),
            rt->state.teardown_rc,
            rt->lastSmmuFsr,
            rt->state.rpmh_votes_held,
            rt->state.clocks_enabled,
            rt->state.smmu_mapped,
            rt->state.summary.fw_version);
    } else {
      const volatile uint8_t *sfrBase =
          rt->queueBuf.va
              ? (reinterpret_cast<const volatile uint8_t *>(rt->queueBuf.va) +
                 ZIZHAN_IRIS_SFR_OFFSET)
              : nullptr;
      zizhan_vpu_extract_sfr_tail(
          sfrBase, rt->state.summary.fw_version, rt->p3->sfrTail);
      IOLog("ZIZHAN_VPU_PROBE3: FAIL step=%u rc=%d dec_rc=%d fail_st=%u first_err=0x%x pkt=0x%x rx=%u closed=%d td=%d pas=%lld\n",
            rt->state.failed_step,
            rc,
            ds.result_code,
            ds.fail_stage,
            ds.first_error_code,
            ds.first_error_pkt_type,
            ds.rx_pkt_count,
            ds.session_closed,
            rt->state.teardown_rc,
            static_cast<long long>(rt->state.pas_shutdown_x0));
      IOLog("ZIZHAN_VPU_PROBE3: DIAG btype=0x%x bflags=0x%x fw_min=%u ctrl=0x%x fsr=0x%x far=0x%llx r=%d c=%d m=%d sfr=\"%.26s\"\n",
            ds.first_err_buf_type,
            ds.first_err_buf_flags,
            ds.src_subcr.fw_min_count,
            rt->state.ctrl_status,
            rt->lastSmmuFsr,
            static_cast<unsigned long long>(rt->lastSmmuFar),
            rt->state.rpmh_votes_held,
            rt->state.clocks_enabled,
            rt->state.smmu_mapped,
            rt->state.sfr_message);
      IOLog("ZIZHAN_VPU_PROBE3: SFR dec_st=%u dec_err=0x%x tail=\"%.140s\"\n",
            ds.stage,
            ds.hfi_error_code,
            rt->p3->sfrTail);
    }
  } while (false);

  rt->carveoutWin.close();
  rt->vidcWin.close();
  rt->videoccWin.close();
  rt->gccWin.close();
  rt->smmuWin.close();
  if (rt->state.smmu_mapped != 0 ||
      rt->state.smmu_quarantined != 0 ||
      rt->smmuInstalled ||
      rt->p3->smmuPixelDirty ||
      !zizhan_cam_smmu_can_free_tables(&rt->smmuSafety) ||
      __atomic_load_n(&gVpuSmmuQuarantined, __ATOMIC_ACQUIRE) != 0u) {
    __atomic_store_n(&gVpuSmmuQuarantined, 1u, __ATOMIC_RELEASE);
    if (rt->smmuTables.desc) {
      IOLog("ZIZHAN_VPU_PROBE3: SMMU quarantine 128KiB tables pa=0x%llx bank=%u\n",
            static_cast<unsigned long long>(rt->tablePa), rt->smmuBank);
      rt->smmuTables.desc = nullptr;
      rt->smmuTables.prepared = false;
      rt->smmuTables.va = nullptr;
      rt->smmuTables.len = 0u;
    }
    if (rt->queueBuf.desc) {
      IOLog("ZIZHAN_VPU_PROBE3: SMMU quarantine 4MiB queueBuf iova=0x%x bank=%u\n",
            kQueueIova, rt->smmuBank);
      rt->queueBuf.desc = nullptr;
      rt->queueBuf.prepared = false;
      rt->queueBuf.va = nullptr;
      rt->queueBuf.len = 0u;
    }
    if (rt->p3->decodeBuf.desc) {
      IOLog("ZIZHAN_VPU_PROBE3: SMMU quarantine decodeBuf bytes=0x%lx iova=0x%x bank=%u\n",
            static_cast<unsigned long>(rt->p3->decodeBuf.len),
            rt->p3->layout.iova_base,
            rt->smmuBank);
      rt->p3->decodeBuf.desc = nullptr;
      rt->p3->decodeBuf.prepared = false;
      rt->p3->decodeBuf.va = nullptr;
      rt->p3->decodeBuf.len = 0u;
    }
  } else {
    rt->smmuTables.release();
    rt->queueBuf.release();
    rt->p3->decodeBuf.release();
  }
  rt->metaBuf.release();
  rt->fw.close();
  if (hwBusyHeld) {
    zizhan_cam_note_hw_busy(-1);
    hwBusyHeld = false;
  }
  IOFreeData(rt->p3, sizeof(Probe3SessionCtx));
  rt->p3 = nullptr;
  IOFreeData(rt, sizeof(Probe2Runtime));
}

static void runProbe4Once() {
  IOSleep(12000u);
  if (!boardIsZizhan()) {
    IOLog("ZIZHAN_VPU_PROBE4: SKIP foreign-board writes=0\n");
    return;
  }
  if (!zizhan_cam_smmu_allow_setup(&gVpuSmmuQuarantined)) {
    IOLog("ZIZHAN_VPU_PROBE4: SKIP smmu-quarantined writes=0\n");
    return;
  }
  if (zizhan_sleep_in_progress() != 0) {
    IOLog("ZIZHAN_VPU_PROBE4: SKIP sleep-in-progress writes=0\n");
    return;
  }

  const ScmReply sup = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_IS_SUPPORTED,
                                qcom_scm_args(1u, 0u, 0u, 0u),
                                ZIZHAN_VPU_PAS_ID, 0ULL, 0ULL, 0ULL, true);
  if (sup.x0 != 0LL) {
    IOLog("ZIZHAN_VPU_PROBE4: SKIP pas9-unsupported x0=%lld x1=0x%llx x2=0x%llx writes=0\n",
          static_cast<long long>(sup.x0),
          static_cast<unsigned long long>(sup.x1),
          static_cast<unsigned long long>(sup.x2));
    return;
  }

  for (unsigned wait = 0u; wait < 60u && !pong_ufs_ready(); ++wait) {
    IOSleep(500u);
  }
  if (!pong_ufs_ready()) {
    IOLog("ZIZHAN_VPU_PROBE4: SKIP ufs-smmu-not-ready writes=0\n");
    return;
  }

  auto *rt = static_cast<Probe2Runtime *>(IOMallocData(sizeof(Probe2Runtime)));
  if (!rt) {
    IOLog("ZIZHAN_VPU_PROBE4: FAIL alloc-runtime writes=0\n");
    return;
  }
  bzero(rt, sizeof(*rt));
  rt->fw.label = "none";
  rt->lastScm.x0 = -1LL;

  rt->p3 = static_cast<Probe3SessionCtx *>(IOMallocData(sizeof(Probe3SessionCtx)));
  if (!rt->p3) {
    IOFreeData(rt, sizeof(Probe2Runtime));
    IOLog("ZIZHAN_VPU_PROBE4: FAIL alloc-p4-ctx writes=0\n");
    return;
  }
  bzero(rt->p3, sizeof(*rt->p3));
  rt->p3->probeMode = 4u;
  bool hwBusyHeld = false;

  do {
    if (zizhan_vpu_decode_layout_init_for_codec(
            &rt->p3->layout, ZIZHAN_VPU_DEC_IOVA_BASE, ZIZHAN_HFI_CODEC_DECODE_HEVC) != 0 ||
        !zizhan_vpu_decode_layout_valid(&rt->p3->layout, kQueueIova, ZIZHAN_IRIS_UC_REGION_SIZE)) {
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=1 decode-layout-invalid writes=0\n");
      break;
    }

    const int openRc = openProbeFirmware(rt->fw);
    if (openRc != 0) {
      IOLog("ZIZHAN_VPU_PROBE4: SKIP firmware-missing open_rc=%d writes=0\n", openRc);
      break;
    }

    const int fwRc = zizhan_vpu_fw_parse_and_place(
        &rt->fwPlan, rt->fw.size, FwSource::mdtReadCb, &rt->fw);
    if (fwRc != ZIZHAN_VPU_FW_OK) {
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=1 fw_parse_rc=%d size=%llu writes=0\n",
            fwRc, static_cast<unsigned long long>(rt->fw.size));
      break;
    }

    if (zizhan_sleep_in_progress() != 0) {
      IOLog("ZIZHAN_VPU_PROBE4: SKIP sleep-in-progress writes=0\n");
      break;
    }
    zizhan_cam_note_hw_busy(1);
    hwBusyHeld = true;
    if (zizhan_sleep_in_progress() != 0) {
      zizhan_cam_note_hw_busy(-1);
      hwBusyHeld = false;
      IOLog("ZIZHAN_VPU_PROBE4: SKIP sleep-in-progress writes=0\n");
      break;
    }

    const size_t metaAllocBytes = static_cast<size_t>((rt->fwPlan.meta_bytes + 4095ULL) & ~4095ULL);
    if (!rt->metaBuf.allocate(metaAllocBytes, true, false, true)) {
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=1 meta-alloc bytes=%lu writes=0\n",
            static_cast<unsigned long>(metaAllocBytes));
      break;
    }
    rt->metaPa = rt->metaBuf.contiguousPa();
    if (rt->metaPa == 0ULL) {
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=1 meta-pa-invalid writes=0\n");
      break;
    }
    zizhan_vpu_mem_zero_local(rt->metaBuf.va, metaAllocBytes);
    if (zizhan_vpu_fw_extract_metadata(&rt->fwPlan, FwSource::mdtReadCb, &rt->fw,
                                       rt->metaBuf.va, metaAllocBytes) != ZIZHAN_VPU_FW_OK) {
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=1 meta-read writes=0\n");
      break;
    }
    cleanToPoc(rt->metaBuf.va, metaAllocBytes);

    if (!rt->queueBuf.allocate(ZIZHAN_IRIS_UC_REGION_SIZE, false, true, false) ||
        !rt->queueBuf.extractPages(rt->queuePages, kQueuePagesMax, &rt->queuePageCount)) {
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=1 queue-dma-alloc writes=0\n");
      break;
    }

    if (!rt->p3->decodeBuf.allocate(rt->p3->layout.total_backing_bytes, false, true, false) ||
        !rt->p3->decodeBuf.extractPages(
            rt->p3->decodePages, kDecodePagesMax, &rt->p3->decodePageCount)) {
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=1 decode-dma-alloc bytes=0x%x writes=0\n",
            rt->p3->layout.total_backing_bytes);
      break;
    }

    if (!rt->gccWin.open(ZIZHAN_VPU_GCC_VIDEO_BCR, 0x1000u) ||
        !rt->videoccWin.open(ZIZHAN_VPU_VIDEO_CC_BASE, ZIZHAN_VPU_VIDEO_CC_SIZE) ||
        !rt->vidcWin.open(ZIZHAN_VPU_VIDC_BASE, ZIZHAN_VPU_VIDC_SIZE)) {
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=1 mmio-map writes=0\n");
      break;
    }

    ZizhanVpuProbeRequest req{};
    req.fw_segments = rt->fwPlan.segments;
    req.fw_segment_count = rt->fwPlan.segment_count;
    req.fw_span_bytes = rt->fwPlan.span_bytes;
    req.meta_pa = rt->metaPa;
    req.meta_bytes = rt->fwPlan.meta_bytes;
    req.relocatable = rt->fwPlan.relocatable;
    req.queue_iova = kQueueIova;
    req.queue_pages = rt->queuePages;
    req.queue_page_count = rt->queuePageCount;
    req.pll0_cfg = zizhan_vpu_sm8475_pll0_default();
    req.mmio_poll_limit = kMmioPollLimit;
    req.hfi_poll_limit = kHfiPollLimit;

    ZizhanVpuProbeOps ops{};
    ops.context = rt;
    ops.gcc_io = {&rt->gccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.videocc_io = {&rt->videoccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.vidc_io = {&rt->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.rpmh_vote = opRpmhVote;
    ops.smmu_lease_lock = opSmmuLeaseLock;
    ops.smmu_lease_unlock = opSmmuLeaseUnlock;
    ops.smmu_map_queues = opSmmuMapQueues;
    ops.smmu_unmap_queues = opSmmuUnmapQueues;
    ops.pas_init_image = opPasInitImage;
    ops.pas_mem_setup = opPasMemSetup;
    ops.map_carveout_wc = opMapCarveoutWc;
    ops.read_fw_segment = opReadFwSegment;
    ops.unmap_carveout_wc = opUnmapCarveoutWc;
    ops.pas_auth_and_reset = opPasAuthAndReset;
    ops.pas_shutdown = opPasShutdown;
    ops.mp_video_var = opMpVideoVar;
    ops.poll_pause_us = opPollPauseUs;
    ops.record_pass = opRecordPass;
    ops.run_session = opRunDecodeSession;

    IOLog("ZIZHAN_VPU_PROBE4: RUNNING fw=%s bytes=%llu q_iova=0x%x dec_iova=0x%x..0x%x dec_bytes=0x%x\n",
          rt->fw.label,
          static_cast<unsigned long long>(rt->fw.size),
          req.queue_iova,
          rt->p3->layout.iova_base,
          rt->p3->layout.iova_end,
          rt->p3->layout.total_backing_bytes);

    const int rc = zizhan_vpu_probe2_run(&req, &ops, &rt->state);
    const ZizhanVpuDecodeState &ds = rt->p3->decState;
    if (rc == ZIZHAN_VPU_OK && rt->state.probe_passed != 0) {
      const unsigned quarantined =
          (__atomic_load_n(&gVpuSmmuQuarantined, __ATOMIC_ACQUIRE) != 0u ||
           rt->state.smmu_quarantined != 0)
              ? 1u
              : 0u;
      IOLog("ZIZHAN_VPU_PROBE4: PASS codec=hevc w=%u h=%u filled=%u y_avg=%u u_avg=%u v_avg=%u y_med=%u u_med=%u v_med=%u\n",
            ds.verify.width,
            ds.verify.height,
            ds.verify.filled_bytes,
            ds.verify.y_avg,
            ds.verify.u_avg,
            ds.verify.v_avg,
            ds.verify.y_med,
            ds.verify.u_med,
            ds.verify.v_med);
      IOLog("ZIZHAN_VPU_PROBE4: TEARDOWN ipsc=%d closed=%d pas_x0=%lld td_rc=%d fsr=0x%x rpmh=%d clk=%d smmu=%d quarantine=%u\n",
            ds.ipsc_received,
            ds.session_closed,
            static_cast<long long>(rt->state.pas_shutdown_x0),
            rt->state.teardown_rc,
            rt->lastSmmuFsr,
            rt->state.rpmh_votes_held,
            rt->state.clocks_enabled,
            rt->state.smmu_mapped,
            quarantined);
    } else {
      const volatile uint8_t *sfrBase =
          rt->queueBuf.va
              ? (reinterpret_cast<const volatile uint8_t *>(rt->queueBuf.va) +
                 ZIZHAN_IRIS_SFR_OFFSET)
              : nullptr;
      zizhan_vpu_extract_sfr_tail(
          sfrBase, rt->state.summary.fw_version, rt->p3->sfrTail);
      IOLog("ZIZHAN_VPU_PROBE4: FAIL step=%u rc=%d dec_rc=%d fail_st=%u first_err=0x%x pkt=0x%x rx=%u closed=%d td=%d pas=%lld\n",
            rt->state.failed_step,
            rc,
            ds.result_code,
            ds.fail_stage,
            ds.first_error_code,
            ds.first_error_pkt_type,
            ds.rx_pkt_count,
            ds.session_closed,
            rt->state.teardown_rc,
            static_cast<long long>(rt->state.pas_shutdown_x0));
      IOLog("ZIZHAN_VPU_PROBE4: DIAG btype=0x%x bflags=0x%x fw_min=%u ctrl=0x%x fsr=0x%x far=0x%llx r=%d c=%d m=%d sfr=\"%.26s\"\n",
            ds.first_err_buf_type,
            ds.first_err_buf_flags,
            ds.src_subcr.fw_min_count,
            rt->state.ctrl_status,
            rt->lastSmmuFsr,
            static_cast<unsigned long long>(rt->lastSmmuFar),
            rt->state.rpmh_votes_held,
            rt->state.clocks_enabled,
            rt->state.smmu_mapped,
            rt->state.sfr_message);
      IOLog("ZIZHAN_VPU_PROBE4: SFR dec_st=%u dec_err=0x%x tail=\"%.140s\"\n",
            ds.stage,
            ds.hfi_error_code,
            rt->p3->sfrTail);
    }
  } while (false);

  rt->carveoutWin.close();
  rt->vidcWin.close();
  rt->videoccWin.close();
  rt->gccWin.close();
  rt->smmuWin.close();
  if (rt->state.smmu_mapped != 0 ||
      rt->state.smmu_quarantined != 0 ||
      rt->smmuInstalled ||
      rt->p3->smmuPixelDirty ||
      !zizhan_cam_smmu_can_free_tables(&rt->smmuSafety) ||
      __atomic_load_n(&gVpuSmmuQuarantined, __ATOMIC_ACQUIRE) != 0u) {
    __atomic_store_n(&gVpuSmmuQuarantined, 1u, __ATOMIC_RELEASE);
    if (rt->smmuTables.desc) {
      IOLog("ZIZHAN_VPU_PROBE4: SMMU quarantine 128KiB tables pa=0x%llx bank=%u\n",
            static_cast<unsigned long long>(rt->tablePa), rt->smmuBank);
      rt->smmuTables.desc = nullptr;
      rt->smmuTables.prepared = false;
      rt->smmuTables.va = nullptr;
      rt->smmuTables.len = 0u;
    }
    if (rt->queueBuf.desc) {
      IOLog("ZIZHAN_VPU_PROBE4: SMMU quarantine 4MiB queueBuf iova=0x%x bank=%u\n",
            kQueueIova, rt->smmuBank);
      rt->queueBuf.desc = nullptr;
      rt->queueBuf.prepared = false;
      rt->queueBuf.va = nullptr;
      rt->queueBuf.len = 0u;
    }
    if (rt->p3->decodeBuf.desc) {
      IOLog("ZIZHAN_VPU_PROBE4: SMMU quarantine decodeBuf bytes=0x%lx iova=0x%x bank=%u\n",
            static_cast<unsigned long>(rt->p3->decodeBuf.len),
            rt->p3->layout.iova_base,
            rt->smmuBank);
      rt->p3->decodeBuf.desc = nullptr;
      rt->p3->decodeBuf.prepared = false;
      rt->p3->decodeBuf.va = nullptr;
      rt->p3->decodeBuf.len = 0u;
    }
  } else {
    rt->smmuTables.release();
    rt->queueBuf.release();
    rt->p3->decodeBuf.release();
  }
  rt->metaBuf.release();
  rt->fw.close();
  if (hwBusyHeld) {
    zizhan_cam_note_hw_busy(-1);
    hwBusyHeld = false;
  }
  IOFreeData(rt->p3, sizeof(Probe3SessionCtx));
  rt->p3 = nullptr;
  IOFreeData(rt, sizeof(Probe2Runtime));
}

static void runProbe5Once() {
  IOSleep(12000u);
  if (!boardIsZizhan()) {
    IOLog("ZIZHAN_VPU_PROBE5: SKIP foreign-board writes=0\n");
    return;
  }
  if (!zizhan_cam_smmu_allow_setup(&gVpuSmmuQuarantined)) {
    IOLog("ZIZHAN_VPU_PROBE5: SKIP smmu-quarantined writes=0\n");
    return;
  }
  if (!zizhan_cam_smmu_allow_setup(&gVpuSecArpQuarantined)) {
    IOLog("ZIZHAN_VPU_PROBE5: SKIP sec-arp-quarantined writes=0\n");
    return;
  }
  if (zizhan_sleep_in_progress() != 0) {
    IOLog("ZIZHAN_VPU_PROBE5: SKIP sleep-in-progress writes=0\n");
    return;
  }

  const ScmReply sup = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_IS_SUPPORTED,
                                qcom_scm_args(1u, 0u, 0u, 0u),
                                ZIZHAN_VPU_PAS_ID, 0ULL, 0ULL, 0ULL, true);
  if (sup.x0 != 0LL) {
    IOLog("ZIZHAN_VPU_PROBE5: SKIP pas9-unsupported x0=%lld x1=0x%llx x2=0x%llx writes=0\n",
          static_cast<long long>(sup.x0),
          static_cast<unsigned long long>(sup.x1),
          static_cast<unsigned long long>(sup.x2));
    return;
  }

  for (unsigned wait = 0u; wait < 60u && !pong_ufs_ready(); ++wait) {
    IOSleep(500u);
  }
  if (!pong_ufs_ready()) {
    IOLog("ZIZHAN_VPU_PROBE5: SKIP ufs-smmu-not-ready writes=0\n");
    return;
  }

  auto *rt = static_cast<Probe2Runtime *>(IOMallocData(sizeof(Probe2Runtime)));
  if (!rt) {
    IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=alloc-runtime writes=0\n");
    return;
  }
  bzero(rt, sizeof(*rt));
  rt->fw.label = "none";
  rt->lastScm.x0 = -1LL;

  rt->p5 = static_cast<Probe5SessionCtx *>(IOMallocData(sizeof(Probe5SessionCtx)));
  if (!rt->p5) {
    IOFreeData(rt, sizeof(Probe2Runtime));
    IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=alloc-p5-ctx writes=0\n");
    return;
  }
  bzero(rt->p5, sizeof(*rt->p5));
  bool hwBusyHeld = false;

  do {
    if (zizhan_vpu_encode_layout_init(
            &rt->p5->encLayout,
            ZIZHAN_VPU_ENC_IOVA_BASE,
            ZIZHAN_VPU_ENC_DEFAULT_WIDTH,
            ZIZHAN_VPU_ENC_DEFAULT_HEIGHT,
            ZIZHAN_HFI_CODEC_ENCODE_AVC,
            ZIZHAN_HFI_STAGE_2,
            ZIZHAN_HFI_RC_VBR_CFR) != 0 ||
        !zizhan_vpu_encode_layout_valid(
            &rt->p5->encLayout, kQueueIova, ZIZHAN_IRIS_UC_REGION_SIZE)) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=encode-layout-invalid writes=0\n");
      break;
    }

    if (zizhan_vpu_decode_layout_init(
            &rt->p5->decLayout, ZIZHAN_VPU_DEC_IOVA_BASE) != 0 ||
        !zizhan_vpu_decode_layout_valid(
            &rt->p5->decLayout, kQueueIova, ZIZHAN_IRIS_UC_REGION_SIZE) ||
        !zizhan_vpu_encode_layout_disjoint_from_decode(
            &rt->p5->encLayout, &rt->p5->decLayout)) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=decode-layout-invalid writes=0\n");
      break;
    }

    const int openRc = openProbeFirmware(rt->fw);
    if (openRc != 0) {
      IOLog("ZIZHAN_VPU_PROBE5: SKIP firmware-missing open_rc=%d writes=0\n", openRc);
      break;
    }

    const int fwRc = zizhan_vpu_fw_parse_and_place(
        &rt->fwPlan, rt->fw.size, FwSource::mdtReadCb, &rt->fw);
    if (fwRc != ZIZHAN_VPU_FW_OK) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=fw-parse rc=%d size=%llu writes=0\n",
            fwRc, static_cast<unsigned long long>(rt->fw.size));
      break;
    }

    if (zizhan_sleep_in_progress() != 0) {
      IOLog("ZIZHAN_VPU_PROBE5: SKIP sleep-in-progress writes=0\n");
      break;
    }
    zizhan_cam_note_hw_busy(1);
    hwBusyHeld = true;
    if (zizhan_sleep_in_progress() != 0) {
      zizhan_cam_note_hw_busy(-1);
      hwBusyHeld = false;
      IOLog("ZIZHAN_VPU_PROBE5: SKIP sleep-in-progress writes=0\n");
      break;
    }

    const size_t metaAllocBytes = static_cast<size_t>((rt->fwPlan.meta_bytes + 4095ULL) & ~4095ULL);
    if (!rt->metaBuf.allocate(metaAllocBytes, true, false, true)) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=meta-alloc bytes=%lu writes=0\n",
            static_cast<unsigned long>(metaAllocBytes));
      break;
    }
    rt->metaPa = rt->metaBuf.contiguousPa();
    if (rt->metaPa == 0ULL) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=meta-pa-invalid writes=0\n");
      break;
    }
    zizhan_vpu_mem_zero_local(rt->metaBuf.va, metaAllocBytes);
    if (zizhan_vpu_fw_extract_metadata(&rt->fwPlan, FwSource::mdtReadCb, &rt->fw,
                                       rt->metaBuf.va, metaAllocBytes) != ZIZHAN_VPU_FW_OK) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=meta-read writes=0\n");
      break;
    }
    cleanToPoc(rt->metaBuf.va, metaAllocBytes);

    if (!rt->queueBuf.allocate(ZIZHAN_IRIS_UC_REGION_SIZE, false, true, false) ||
        !rt->queueBuf.extractPages(rt->queuePages, kQueuePagesMax, &rt->queuePageCount)) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=queue-dma-alloc writes=0\n");
      break;
    }

    if (!rt->p5->decodeBuf.allocate(rt->p5->decLayout.total_backing_bytes, false, true, false) ||
        !rt->p5->decodeBuf.extractPages(
            rt->p5->decodePages, kDecodePagesMax, &rt->p5->decodePageCount)) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=decode-dma-alloc bytes=0x%x writes=0\n",
            rt->p5->decLayout.total_backing_bytes);
      break;
    }

    if (!rt->p5->encodeBuf.allocate(rt->p5->encLayout.total_backing_bytes, false, false, false) ||
        !rt->p5->encodeBuf.extractPages(
            rt->p5->encodePages, kEncodePagesMax, &rt->p5->encodePageCount)) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=encode-dma-alloc bytes=0x%x writes=0\n",
            rt->p5->encLayout.total_backing_bytes);
      break;
    }

    /* Phase 5A: whole-16 KiB-page contiguous backings for the secure ARP and its private tables
     * (both leave HLOS ownership), plus an HLOS-only MP_ASSIGN argument page. */
    if (!rt->p5->arpBuf.allocate(ZIZHAN_VPU_SEC_ARP_BACKING_BYTES, true, false, false) ||
        !rt->p5->secTables.allocate(ZIZHAN_VPU_SEC_TABLE_BYTES, true, false, false) ||
        !rt->p5->scmArgs.allocate(ZIZHAN_VPU_SEC_SCM_ARGS_BYTES, true, false, false)) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=sec-arp-alloc writes=0\n");
      break;
    }
    rt->p5->arpPa = rt->p5->arpBuf.contiguousPa();
    rt->p5->secTablePa = rt->p5->secTables.contiguousPa();
    rt->p5->scmArgsPa = rt->p5->scmArgs.contiguousPa();
    if (rt->p5->arpPa == 0ULL || rt->p5->secTablePa == 0ULL || rt->p5->scmArgsPa == 0ULL ||
        (rt->p5->arpPa & (ZIZHAN_VPU_SEC_XNU_PAGE - 1u)) != 0ULL ||
        (rt->p5->secTablePa & (ZIZHAN_VPU_SEC_XNU_PAGE - 1u)) != 0ULL) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=sec-arp-pa arp=0x%llx tbl=0x%llx args=0x%llx writes=0\n",
            static_cast<unsigned long long>(rt->p5->arpPa),
            static_cast<unsigned long long>(rt->p5->secTablePa),
            static_cast<unsigned long long>(rt->p5->scmArgsPa));
      break;
    }

    if (!rt->gccWin.open(ZIZHAN_VPU_GCC_VIDEO_BCR, 0x1000u) ||
        !rt->videoccWin.open(ZIZHAN_VPU_VIDEO_CC_BASE, ZIZHAN_VPU_VIDEO_CC_SIZE) ||
        !rt->vidcWin.open(ZIZHAN_VPU_VIDC_BASE, ZIZHAN_VPU_VIDC_SIZE)) {
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=mmio-map writes=0\n");
      break;
    }

    ZizhanVpuProbeRequest req{};
    req.fw_segments = rt->fwPlan.segments;
    req.fw_segment_count = rt->fwPlan.segment_count;
    req.fw_span_bytes = rt->fwPlan.span_bytes;
    req.meta_pa = rt->metaPa;
    req.meta_bytes = rt->fwPlan.meta_bytes;
    req.relocatable = rt->fwPlan.relocatable;
    req.queue_iova = kQueueIova;
    req.queue_pages = rt->queuePages;
    req.queue_page_count = rt->queuePageCount;
    req.pll0_cfg = zizhan_vpu_sm8475_pll0_default();
    req.mmio_poll_limit = kMmioPollLimit;
    req.hfi_poll_limit = kHfiPollLimit;

    ZizhanVpuProbeOps ops{};
    ops.context = rt;
    ops.gcc_io = {&rt->gccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.videocc_io = {&rt->videoccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.vidc_io = {&rt->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    ops.rpmh_vote = opRpmhVote;
    ops.smmu_lease_lock = opSmmuLeaseLock;
    ops.smmu_lease_unlock = opSmmuLeaseUnlock;
    ops.smmu_map_queues = opSmmuMapQueues;
    ops.smmu_unmap_queues = opSmmuUnmapQueues;
    ops.pas_init_image = opPasInitImage;
    ops.pas_mem_setup = opPasMemSetup;
    ops.map_carveout_wc = opMapCarveoutWc;
    ops.read_fw_segment = opReadFwSegment;
    ops.unmap_carveout_wc = opUnmapCarveoutWc;
    ops.pas_auth_and_reset = opPasAuthAndReset;
    ops.pas_shutdown = opPasShutdown;
    ops.mp_video_var = opMpVideoVar;
    ops.poll_pause_us = opPollPauseUs;
    ops.record_pass = opRecordPass;
    ops.run_session = opRunProbe5Session;

    IOLog("ZIZHAN_VPU_PROBE5: RUNNING fw=%s enc=0x%x..0x%x(0x%x) dec=0x%x..0x%x\n",
          rt->fw.label,
          rt->p5->encLayout.iova_base,
          rt->p5->encLayout.iova_end,
          rt->p5->encLayout.total_backing_bytes,
          rt->p5->decLayout.iova_base,
          rt->p5->decLayout.iova_end);

    const int rc = zizhan_vpu_probe2_run(&req, &ops, &rt->state);
    const ZizhanVpuEncodeState &es = rt->p5->encState;
    const ZizhanVpuDecodeState &ds = rt->p5->decState;
    if (rc == ZIZHAN_VPU_OK && rt->state.probe_passed != 0) {
      const unsigned quarantined =
          (__atomic_load_n(&gVpuSmmuQuarantined, __ATOMIC_ACQUIRE) != 0u ||
           rt->state.smmu_quarantined != 0)
              ? 1u
              : 0u;
      IOLog("ZIZHAN_VPU_PROBE5: PASS codec=avc_enc_dec w=%u h=%u bs_bytes=%u pic_type=%u y_avg=%u u_avg=%u v_avg=%u pas_x0=%lld q=%u\n",
            es.width,
            es.height,
            es.out_data_size,
            es.picture_type,
            ds.verify.y_avg,
            ds.verify.u_avg,
            ds.verify.v_avg,
            static_cast<long long>(rt->state.pas_shutdown_x0),
            quarantined);
      IOLog("ZIZHAN_VPU_PROBE5: TEARDOWN enc_cl=%d dec_cl=%d pas_x0=%lld td_rc=%d fsr=0x%x rpmh=%d clk=%d smmu=%d quarantine=%u\n",
            es.session_closed,
            ds.session_closed,
            static_cast<long long>(rt->state.pas_shutdown_x0),
            rt->state.teardown_rc,
            rt->lastSmmuFsr,
            rt->state.rpmh_votes_held,
            rt->state.clocks_enabled,
            rt->state.smmu_mapped,
            quarantined);
    } else {
      const char *failReason = "vpu-bringup";
      if (es.result_code != 0 || ds.result_code != 0) {
        failReason = zizhan_vpu_probe5_fail_reason(es.result_code, ds.result_code);
      } else if (rt->state.failed_step == 10u || rt->state.teardown_rc != 0) {
        failReason = "step10-teardown";
      }
      const volatile uint8_t *sfrBase =
          rt->queueBuf.va
              ? (reinterpret_cast<const volatile uint8_t *>(rt->queueBuf.va) +
                 ZIZHAN_IRIS_SFR_OFFSET)
              : nullptr;
      zizhan_vpu_extract_sfr_tail(
          sfrBase, rt->state.summary.fw_version, rt->p5->sfrTail);
      IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=%.28s step=%u rc=%d enc_rc=%d dec_rc=%d td=%d pas=%lld\n",
            failReason,
            rt->state.failed_step,
            rc,
            es.result_code,
            ds.result_code,
            rt->state.teardown_rc,
            static_cast<long long>(rt->state.pas_shutdown_x0));
      IOLog("ZIZHAN_VPU_PROBE5: DIAG est=%u eerr=0x%x epkt=0x%x dst=%u derr=0x%x fsr=0x%x far=0x%llx r=%d c=%d m=%d\n",
            es.fail_stage,
            es.first_error_code,
            es.first_error_pkt_type,
            ds.fail_stage,
            ds.first_error_code,
            rt->lastSmmuFsr,
            static_cast<unsigned long long>(rt->lastSmmuFar),
            rt->state.rpmh_votes_held,
            rt->state.clocks_enabled,
            rt->state.smmu_mapped);
      IOLog("ZIZHAN_VPU_PROBE5: SFR btype=0x%x bflags=0x%x tail=\"%.120s\"\n",
            es.first_err_buf_type ? es.first_err_buf_type : ds.first_err_buf_type,
            es.first_err_buf_flags ? es.first_err_buf_flags : ds.first_err_buf_flags,
            rt->p5->sfrTail);
    }
  } while (false);

  /* Phase 5A backstop: if Step 10 never reached the SMMU unmap (lease unavailable), tear the secure ARP
   * down here under our own lease; whatever is not provably HLOS-owned afterwards stays pinned. */
  if (rt->p5->secArpAttempted && !rt->p5->secArp.torn_down && opSmmuLeaseLock(rt) == 0) {
    secArpTeardownLocked(rt);
    opSmmuLeaseUnlock(rt);
  }
  secArpReleaseBuffers(rt);

  rt->carveoutWin.close();
  rt->vidcWin.close();
  rt->videoccWin.close();
  rt->gccWin.close();
  rt->smmuWin.close();
  if (rt->state.smmu_mapped != 0 ||
      rt->state.smmu_quarantined != 0 ||
      rt->smmuInstalled ||
      rt->p5->smmuPixelDirty ||
      !zizhan_cam_smmu_can_free_tables(&rt->smmuSafety) ||
      __atomic_load_n(&gVpuSmmuQuarantined, __ATOMIC_ACQUIRE) != 0u) {
    __atomic_store_n(&gVpuSmmuQuarantined, 1u, __ATOMIC_RELEASE);
    if (rt->smmuTables.desc) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU quarantine 128KiB tables pa=0x%llx bank=%u\n",
            static_cast<unsigned long long>(rt->tablePa), rt->smmuBank);
      rt->smmuTables.desc = nullptr;
      rt->smmuTables.prepared = false;
      rt->smmuTables.va = nullptr;
      rt->smmuTables.len = 0u;
    }
    if (rt->queueBuf.desc) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU quarantine 4MiB queueBuf iova=0x%x bank=%u\n",
            kQueueIova, rt->smmuBank);
      rt->queueBuf.desc = nullptr;
      rt->queueBuf.prepared = false;
      rt->queueBuf.va = nullptr;
      rt->queueBuf.len = 0u;
    }
    if (rt->p5->decodeBuf.desc) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU quarantine decodeBuf bytes=0x%lx iova=0x%x bank=%u\n",
            static_cast<unsigned long>(rt->p5->decodeBuf.len),
            rt->p5->decLayout.iova_base,
            rt->smmuBank);
      rt->p5->decodeBuf.desc = nullptr;
      rt->p5->decodeBuf.prepared = false;
      rt->p5->decodeBuf.va = nullptr;
      rt->p5->decodeBuf.len = 0u;
    }
    if (rt->p5->encodeBuf.desc) {
      IOLog("ZIZHAN_VPU_PROBE5: SMMU quarantine encodeBuf bytes=0x%lx iova=0x%x bank=%u\n",
            static_cast<unsigned long>(rt->p5->encodeBuf.len),
            rt->p5->encLayout.iova_base,
            rt->smmuBank);
      rt->p5->encodeBuf.desc = nullptr;
      rt->p5->encodeBuf.prepared = false;
      rt->p5->encodeBuf.va = nullptr;
      rt->p5->encodeBuf.len = 0u;
    }
  } else {
    rt->smmuTables.release();
    rt->queueBuf.release();
    rt->p5->decodeBuf.release();
    rt->p5->encodeBuf.release();
  }
  rt->metaBuf.release();
  rt->fw.close();
  if (hwBusyHeld) {
    zizhan_cam_note_hw_busy(-1);
    hwBusyHeld = false;
  }
  IOFreeData(rt->p5, sizeof(Probe5SessionCtx));
  rt->p5 = nullptr;
  IOFreeData(rt, sizeof(Probe2Runtime));
}

static void probe2Thread(void *, wait_result_t) {
  thread_set_thread_name(current_thread(), "zizhan_vpu_p2");
  __atomic_store_n(&gProbeHwBusy, 1u, __ATOMIC_RELEASE);
  runProbe2Once();
  __atomic_store_n(&gProbeHwBusy, 0u, __ATOMIC_RELEASE);
  thread_terminate(current_thread());
  thread_block(THREAD_CONTINUE_NULL);
}

static void probe3Thread(void *, wait_result_t) {
  thread_set_thread_name(current_thread(), "zizhan_vpu_p3");
  __atomic_store_n(&gProbeHwBusy, 1u, __ATOMIC_RELEASE);
  runProbe3Once();
  __atomic_store_n(&gProbeHwBusy, 0u, __ATOMIC_RELEASE);
  thread_terminate(current_thread());
  thread_block(THREAD_CONTINUE_NULL);
}

static void probe4Thread(void *, wait_result_t) {
  thread_set_thread_name(current_thread(), "zizhan_vpu_p4");
  __atomic_store_n(&gProbeHwBusy, 1u, __ATOMIC_RELEASE);
  runProbe4Once();
  __atomic_store_n(&gProbeHwBusy, 0u, __ATOMIC_RELEASE);
  thread_terminate(current_thread());
  thread_block(THREAD_CONTINUE_NULL);
}

static void probe5Thread(void *, wait_result_t) {
  thread_set_thread_name(current_thread(), "zizhan_vpu_p5");
  __atomic_store_n(&gProbeHwBusy, 1u, __ATOMIC_RELEASE);
  runProbe5Once();
  __atomic_store_n(&gProbeHwBusy, 0u, __ATOMIC_RELEASE);
  thread_terminate(current_thread());
  thread_block(THREAD_CONTINUE_NULL);
}

static inline __attribute__((unused)) void start() {
  if (__atomic_exchange_n(&gProbe2Started, 1u, __ATOMIC_ACQ_REL) != 0u) {
    return;
  }
  thread_t th = THREAD_NULL;
  if (kernel_thread_start(probe2Thread, nullptr, &th) == KERN_SUCCESS) {
    thread_deallocate(th);
  } else {
    __atomic_store_n(&gProbe2Started, 0u, __ATOMIC_RELEASE);
    IOLog("ZIZHAN_VPU_PROBE2: FAIL thread-create writes=0\n");
  }
}

static inline __attribute__((unused)) void startProbe3() {
  if (__atomic_exchange_n(&gProbe2Started, 1u, __ATOMIC_ACQ_REL) != 0u) {
    return;
  }
  thread_t th = THREAD_NULL;
  if (kernel_thread_start(probe3Thread, nullptr, &th) == KERN_SUCCESS) {
    thread_deallocate(th);
  } else {
    __atomic_store_n(&gProbe2Started, 0u, __ATOMIC_RELEASE);
    IOLog("ZIZHAN_VPU_PROBE3: FAIL thread-create writes=0\n");
  }
}

static inline __attribute__((unused)) void startProbe4() {
  if (__atomic_exchange_n(&gProbe2Started, 1u, __ATOMIC_ACQ_REL) != 0u) {
    return;
  }
  thread_t th = THREAD_NULL;
  if (kernel_thread_start(probe4Thread, nullptr, &th) == KERN_SUCCESS) {
    thread_deallocate(th);
  } else {
    __atomic_store_n(&gProbe2Started, 0u, __ATOMIC_RELEASE);
    IOLog("ZIZHAN_VPU_PROBE4: FAIL thread-create writes=0\n");
  }
}

static inline __attribute__((unused)) void startProbe5() {
  if (__atomic_exchange_n(&gProbe2Started, 1u, __ATOMIC_ACQ_REL) != 0u) {
    return;
  }
  thread_t th = THREAD_NULL;
  if (kernel_thread_start(probe5Thread, nullptr, &th) == KERN_SUCCESS) {
    thread_deallocate(th);
  } else {
    __atomic_store_n(&gProbe2Started, 0u, __ATOMIC_RELEASE);
    IOLog("ZIZHAN_VPU_PROBE5: FAIL reason=thread-create writes=0\n");
  }
}

} // namespace zizhan_vpu_bringup

extern "C" int zizhan_vpu_probe_hw_busy(void);
extern "C" int zizhan_vpu_probe_smmu_quarantined(void);
extern "C" void zizhan_vpu_mark_smmu_quarantined(void);

extern "C" int zizhan_vpu_probe_hw_busy(void) {
  return __atomic_load_n(&zizhan_vpu_bringup::gProbeHwBusy, __ATOMIC_ACQUIRE) != 0u ? 1 : 0;
}

extern "C" int zizhan_vpu_probe_smmu_quarantined(void) {
  return __atomic_load_n(&zizhan_vpu_bringup::gVpuSmmuQuarantined, __ATOMIC_ACQUIRE) != 0u ? 1 : 0;
}

extern "C" void zizhan_vpu_mark_smmu_quarantined(void) {
  __atomic_store_n(&zizhan_vpu_bringup::gVpuSmmuQuarantined, 1u, __ATOMIC_RELEASE);
}

#endif /* ZIZHAN_VPU_BRINGUP_H */
