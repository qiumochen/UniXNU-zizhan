/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3..4 (VPU-03b-1..VPU-05): Default-ON SM8475 Iris2 kernel service (ZizhanVpuService +
 * ZizhanVpuUserClient) with 1500 ms idle two-phase Step 10 autosuspend, dual-SID (0x2180 + 0x2187)
 * ArmSmmu4KLive stage-1 mapping, abnormal clientClose session cleanup, ZizhanSleep WillSleep
 * preemption, and DMA quarantine.
 *
 * Default-ON & zero-regression safety invariants:
 *   - Enabled by default (zizhan_vpu_service=1); explicit boot-arg zizhan_vpu_service=0 cleanly
 *     disables it (0 RAM, 0 IOKit registration, 0 mW), and zizhan_vpu_probe != 0 automatically
 *     keeps it off unless zizhan_vpu_service=1 is also passed explicitly;
 *   - Cold boot stays 100% in ZIZHAN_VPU_PM_OFF (0 RPMh votes, 0 SMMU CBs, 0 clocks, 0 ZizhanSleep
 *     busy count) until an admitted OpenSession request arrives, and missing vpu20_4v.mbn logs a
 *     single SKIP line and returns cleanly to cold PM_OFF for seamless software decode fallback;
 *   - After the last active session closes (or client crashes via kill -9), arms a one-shot 1500 ms
 *     IOTimerEventSource and executes the device-verified Step 10 two-phase power-off sequence;
 *   - All large session/SMMU/firmware buffers live exclusively on the kernel heap (never on the 16 KiB
 *     XNU thread stack), and every C/C++ control statement uses explicit braces. */

#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IORegistryEntry.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <kern/clock.h>
#include <kern/sched_prim.h>
#include <kern/thread.h>
#include <libkern/OSKextLib.h>
#include <libkern/c++/OSData.h>
#include <mach/kmod.h>
#include <pexpert/pexpert.h>
#include <sys/errno.h>
#include <sys/fcntl.h>
#include <sys/kauth.h>
#include <sys/param.h>
#include <sys/proc.h>
#include <sys/systm.h>
#include <sys/uio.h>
#include <sys/vnode.h>

#include "QcomMdt.h"
#include "QcomRpmh.h"
#include "QcomScm.h"
#include "ZizhanCamSafety.h"
#include "ZizhanRpmhReceipt.h"
#include "ZizhanVpuFw.h"
#include "ZizhanVpuService.h"
#include "ZizhanVtPvProto.h"
#include "ZizhanMiniSurfaceBridge.h"
#include "../PongAdreno/ArmSmmu4K/ArmSmmu4KLive.h"

extern kmod_info_t g_kernel_kmod_info;

extern "C" {
void ZizhanVpuServiceStaticInit(void);
bool pong_rpmh_vote(uint32_t address, uint32_t value);
bool pong_smmu_lease_lock(void);
void pong_smmu_lease_unlock(void);
bool pong_ufs_ready(void);
int zizhan_display_power_state(void);
int zizhan_sleep_in_progress(void);
int zizhan_vpu_probe_hw_busy(void);
int zizhan_vpu_probe_smmu_quarantined(void);
void zizhan_vpu_mark_smmu_quarantined(void);
int armcpu_spi_attach(uint32_t intid, bool edge, void (*handler)(void *), void *context,
                      uint32_t *readback, uint64_t *router) __attribute__((weak_import));
void armcpu_spi_set_awake_enable(uint32_t intid, bool enable) __attribute__((weak_import));
}

class ZizhanVpuService;
class ZizhanVpuUserClient;

namespace {

constexpr uint64_t kCmdDbPa             = 0x80860000ULL;
constexpr size_t   kCmdDbBytes          = 0x20000u;
constexpr uint64_t kRscDrv2Pa           = 0x17a20000ULL;
constexpr size_t   kRscDrv2Bytes        = 0x10000u;
constexpr unsigned kTcs0Base            = 0x0d00u;
constexpr unsigned kTcsCmdStride        = 20u;

constexpr uint32_t kQueueIova           = ZIZHAN_VPU_IOVA_BASE; /* 0x25800000 */
constexpr size_t   kQueuePagesMax       = ZIZHAN_IRIS_UC_REGION_SIZE / 4096u; /* 1024 */
constexpr size_t   kSmmuTablePages      = ZIZHAN_VPU_SMMU_TABLE_PAGES; /* Covers 1160 MiB [0x25800000, 0x6e000000) L1+2*L2+580*L3 */
constexpr size_t   kSmmuTableBytes      = kSmmuTablePages * 4096u; /* 2400 KiB */
constexpr size_t   kMaxGlobalSmmuRanges = 196608u; /* [VPU-04] Covers 1024 queue + 2x ~53k 1080p HEVC + 2x ~25k ZC 4K spans */
constexpr size_t   kFwBounceBytes       = 65536u;
constexpr size_t   kAnnexbScratchBytes  = ZIZHAN_VPU_INPUT_SLOT_BYTES + 16384u;

constexpr uint32_t kMmioPollLimit       = 5000u;
constexpr uint32_t kHfiBootPollLimit    = 250u;
constexpr uint32_t kCmdPollLimit        = 250u;
constexpr uint32_t kSleepCmdPollLimit   = 50u;  /* [P2-1] Tightened poll budget during WillSleep */
constexpr uint32_t kIpscPollLimit       = 200u;
constexpr uint32_t kFramePollLimit      = 2000u;

static uint64_t nowUs() {
    uint64_t ns = 0ULL;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000ULL;
}

static uint64_t nowMs() {
    return nowUs() / 1000ULL;
}

static void delayUsHelper(uint32_t us) {
    if (us >= 2000u) {
        IOSleep(us / 1000u);
    } else if (us > 0u) {
        IODelay(us);
    }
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

static void mmioDelayCb(void *, uint32_t us) {
    delayUsHelper(us);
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

struct DmaBuf {
    IOBufferMemoryDescriptor *desc = nullptr;
    bool prepared = false;
    uint8_t *va = nullptr;
    size_t len = 0u;

    bool allocate(size_t bytes, bool contiguous, bool writeCombine, bool preferLow32, bool userShared) {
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
        if (userShared) {
            opts |= IOOptionBits(kIOMemoryKernelUserShared);
        }
        if (preferLow32) {
            desc = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
                kernel_task, opts, bytes, 0x00000000fffff000ULL);
        }
        /* [VPU-04] For large scattered non-contiguous buffers (e.g. 160-200 MiB 1080p decodeBuf),
         * prefer inTaskWithOptions first to avoid XNU's restricted compaction path under
         * inTaskWithPhysicalMask; extractPages() strictly enforces < 64 GiB 36-bit PA on every page. */
        if (!desc && !contiguous && !preferLow32) {
            desc = IOBufferMemoryDescriptor::inTaskWithOptions(
                kernel_task, opts, bytes, 4096u);
        }
        if (!desc) {
            desc = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
                kernel_task, opts, bytes, 0x000000fffffff000ULL);
        }
        if (!desc && userShared && !contiguous) {
            desc = IOBufferMemoryDescriptor::inTaskWithOptions(
                kernel_task,
                IOOptionBits(kIODirectionInOut) | IOOptionBits(kIOMemoryKernelUserShared),
                bytes, 4096u);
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
        if (!desc || !prepared || !outRanges || !countOut || maxRanges == 0u ||
            len == 0u || (len & 4095u) != 0u) {
            return false;
        }
        uint32_t count = 0u;
        for (size_t off = 0u; off < len;) {
            IOByteCount segLen = 0u;
            const uint64_t pa = desc->getPhysicalSegment(off, &segLen, kIOMemoryMapperNone);
            const size_t rem = len - off;
            const size_t raw = (segLen < rem) ? static_cast<size_t>(segLen) : rem;
            const size_t step = raw & ~static_cast<size_t>(4095u);
            if (pa == 0ULL || (pa & 4095ULL) != 0ULL || step < 4096u) {
                return false;
            }
            if (!zizhan_vpu_pa_range_valid(pa, step)) {
                return false;
            }
            if (count > 0u && outRanges[count - 1u].pa + outRanges[count - 1u].bytes == pa) {
                outRanges[count - 1u].bytes += step;
            } else {
                if (count >= maxRanges) {
                    return false;
                }
                outRanges[count].pa = pa;
                outRanges[count].bytes = step;
                ++count;
            }
            off += step;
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

    void quarantineLeak() {
        /* Intentionally retain prepared backing pages in kernel_task forever on SMMU unmap failure */
        desc = nullptr;
        prepared = false;
        va = nullptr;
        len = 0u;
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

    int openAny() {
        if (openChosen() == 0) {
            return 0;
        }
        for (unsigned wait = 0u; wait < 40u && !rootVolumeMounted(); ++wait) {
            IOSleep(250u);
        }
        int rc = openVnode("/pong/firmware/vpu20_4v.mbn");
        if (rc == 0) {
            return 0;
        }
        return openVnode("/pong/vpu20_4v.mbn");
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

/* Heap-allocated per-session cached MiniIOSurface zero-copy SMMU mapping */
static constexpr size_t kMaxSurfaceCacheSlots = 32u;

struct SurfaceCacheEntry {
    bool valid = false;
    bool smmuMapped = false;
    uint32_t sid = 0u;
    MiniIOSurface *surface = nullptr; /* Held via MiniIOSurfaceCopy until STOP+unmap! */
    uint32_t iovaBase = 0u;
    uint32_t mappedBytes = 0u;
    uint32_t pixelOffset = 0u;
    ArmSmmu4KRange *ranges = nullptr;
    size_t rangeCount = 0u;
};

/* Heap-allocated per-session resources */
struct VpuSessionSlot {
    bool inUse = false;
    bool smmuMapped = false;
    bool forceQuarantineDma = false;
    bool deferUnmapUntilShutdown = false;
    bool loggedDecodeFail = false;
    uint32_t slotIndex = 0u;
    uint32_t sessionId = 0u;
    uint64_t estBudgetBytes = 0ULL;
    void *owner = nullptr;
    int (*ownerAbortFn)(void *) = nullptr;
    void *ownerAbortCtx = nullptr;

    ZizhanVpuMultiLayout layout;
    ZizhanVpuMultiSession multi;

    DmaBuf inputRingBuf;  /* 4 MiB shared user/kernel + SMMU SID 0x2180 */
    DmaBuf sharedRawBuf;  /* 4 MiB shared user/kernel NV12 output */
    DmaBuf decodeBuf;     /* Internal + QC08C DPB + Linear NV12 RAW slots */

    uint8_t *annexbScratch = nullptr;
    ZizhanVpuPhysRange *inPages = nullptr;
    size_t inPagesCap = 0u;
    uint32_t inPageCount = 0u;

    ZizhanVpuPhysRange *decPages = nullptr;
    size_t decPagesCap = 0u;
    uint32_t decPageCount = 0u;

    ZizhanVpuIovaPhysSpan *iovaSpans = nullptr;
    ArmSmmu4KRange *smmuRanges = nullptr;
    size_t spanCap = 0u;
    uint32_t spanCount = 0u;

    uint32_t nextSurfIova = 0u;
    SurfaceCacheEntry surfCache[kMaxSurfaceCacheSlots];
};

/* Heap-allocated hardware runtime (allocated when booting VPU, freed or quarantined on power-off) */
struct VpuHwRuntime {
    ZizhanVpuFwPlan fwPlan;
    FwSource fw;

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
    ArmSmmu4KRange queueRanges[kQueuePagesMax];
    size_t queueRangeCount = 0u;
    uint64_t metaPa = 0ULL;

    /* Shared APSS DRV2 RPMh state */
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

    /* APPS SMMU ArmSmmu4KLive dual-SID (0x2180 + 0x2187) state */
    bool clocksEnabled = false;
    bool pasInitialized = false;
    bool pasRunning = false;
    bool hwBooted = false;
    bool hfiInitialized = false;
    bool smmuCbEnabled = false;
    bool smmuQueueMapped = false;
    bool smrNsDirty = false;
    bool smrPixelDirty = false;
    unsigned smmuBank = 0u;
    unsigned smmuPages = 0u;
    unsigned smmuSlotNs = 0u;
    unsigned smmuSlotPixel = 0u;
    uint32_t oldSmrNs = 0u;
    uint32_t oldS2crNs = 0u;
    uint32_t oldSmrPixel = 0u;
    uint32_t oldS2crPixel = 0u;
    uint64_t tablePa = 0ULL;

    ArmSmmu4KLiveArena liveArena{};
    ArmSmmu4KLiveState liveState{};
    ArmSmmu4KLiveVisibility liveVis{};
    ArmSmmu4KContextConfig smmuCc{};
    ZizhanCamSmmuState smmuSafety{};

    ArmSmmu4KRange *mappedRanges = nullptr;
    size_t mappedCount = 0u;

    uint32_t hfiHeaderId = 1u;
    uint32_t hfiPacketId = 1u;
    uint32_t ctrlStatus = 0u;
    char fwVersion[128];
    uint8_t cmdScratch[384];
    uint8_t msgScratch[ZIZHAN_IRIS_CORE_PKT_SIZE];
    uint8_t dispatchScratch[ZIZHAN_IRIS_CORE_PKT_SIZE];
    uint8_t bounce[kFwBounceBytes];
};

/* Global service singleton state */
static IOLock *gVpuLock = nullptr;
static IOSimpleLock *gIrqLock = nullptr; /* [P0-2] Leaf IRQ spinlock guarding gIrqHw & WRAPPER_INTR_MASK */
static IOWorkLoop *gWorkLoop = nullptr;
static IOTimerEventSource *gIdleTimer = nullptr;
static ZizhanVpuService *gServiceInstance = nullptr;
static VpuHwRuntime *gHw = nullptr;
static VpuHwRuntime *gIrqHw = nullptr;   /* [P0-2] Exclusively accessed under gIrqLock */
static VpuSessionSlot *gSessions[ZIZHAN_VPU_MAX_HW_SESSIONS] = {nullptr, nullptr};

static ZizhanVpuPmState gPmTracker{};
static volatile uint32_t gPmPhase = ZIZHAN_VPU_PM_OFF;
static volatile uint32_t gSleepBusy = 0u;
static volatile uint32_t gIrqAttached = 0u;
static volatile uint32_t gIrqCount = 0u;
static volatile uint32_t gIrqWatchdogFired = 0u;
static volatile uint32_t gLoggedFwMissingOnce = 0u;
static volatile uint64_t gSleepPreemptDeadlineMs = 0ULL;
static uint32_t gNextSessionId = 1u;
static uint64_t gActiveBudgetBytes = 0ULL;

/* Persistent telemetry across power cycles */
static uint32_t gHwPowerOns = 0u;
static uint32_t gHwPowerOffs = 0u;
static uint32_t gAutosuspendOffs = 0u;
static uint32_t gSleepPreemptOffs = 0u;
static uint64_t gTotalFramesIn = 0ULL;
static uint64_t gTotalFramesOut = 0ULL;
static uint64_t gTotalFramesDropped = 0ULL;
static uint64_t gZeroCopyFrames = 0ULL;
static uint64_t gBounceCopyFrames = 0ULL;
static int64_t  gLastPasShutdownX0 = 0LL;
static uint32_t gLastSmmuBank = 0u;
static uint32_t gLastSmmuSlotNs = 0u;
static uint32_t gLastSmmuSlotPixel = 0u;
static uint32_t gLastSmmuFsr = 0u;
static uint32_t gLastHfiErr = 0u;
static uint32_t gLastDecodeLatUs = 0u;
static char     gLastSfrTail[160] = {};

static bool isSmmuQuarantined() {
    return zizhan_vpu_probe_smmu_quarantined() != 0;
}

static void markSmmuQuarantined() {
    zizhan_vpu_mark_smmu_quarantined();
}

static void cleanPocCb(void *, const volatile void *va, size_t len) {
    cleanToPoc(const_cast<const void *>(va), len);
}

static int watchdogFiredCb(void *) {
    return __atomic_load_n(&gIrqWatchdogFired, __ATOMIC_ACQUIRE) != 0u ? 1 : 0;
}

static int sleepInProgressUserCb(void *) {
    return zizhan_sleep_in_progress() != 0 ? 1 : 0;
}

static int sleepPreemptExpiredCb(void *) {
    const uint64_t dl = __atomic_load_n(&gSleepPreemptDeadlineMs, __ATOMIC_ACQUIRE);
    if (dl != 0ULL && nowMs() >= dl) {
        return 1;
    }
    return 0;
}

/* [P0-2] Race-free INTID 206 ISR under leaf IOSimpleLockLockDisableInterrupt:
 *   - Never touches unclocked/unmapped MMIO or freed VpuHwRuntime (gIrqHw cleared before PAS_SHUTDOWN);
 *   - Clears A2H (BIT(2)) softint on normal messages; latches gIrqWatchdogFired=1 and masks A2HWD
 *     ONLY on BIT(3) (A2HWD), ignoring benign non-A2H/A2HWD sub-block status bits (~0xCu). */
static void vpuSpiIrq(void *) {
    if (gIrqLock) {
        const IOInterruptState irqSt = IOSimpleLockLockDisableInterrupt(gIrqLock);
        VpuHwRuntime *hw = gIrqHw;
        if (hw && hw->hwBooted && hw->clocksEnabled && hw->vidcWin.va) {
            const ZizhanVpuMmioOps vidcIo = {&hw->vidcWin, mmioReadCb, mmioWriteCb, nullptr};
            if (zizhan_vpu_handle_wrapper_intr(&vidcIo) != 0) {
                __atomic_store_n(&gIrqWatchdogFired, 1u, __ATOMIC_RELEASE);
            }
        }
        IOSimpleLockUnlockEnableInterrupt(gIrqLock, irqSt);
    }
    __atomic_fetch_add(&gIrqCount, 1u, __ATOMIC_RELEASE);
    thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gIrqCount)));
}

static void irqDrivenPauseUs(void *, uint32_t us) {
    if (__atomic_load_n(&gIrqWatchdogFired, __ATOMIC_ACQUIRE) != 0u) {
        return;
    }
    if (gHw && gHw->queueBuf.va &&
        zizhan_vpu_queue_has_pending(
            reinterpret_cast<const volatile uint8_t *>(gHw->queueBuf.va),
            ZIZHAN_IRIS_MSG_Q) != 0) {
        return;
    }
    if (__atomic_load_n(&gIrqAttached, __ATOMIC_ACQUIRE) != 0u) {
        const uint32_t waitMs = (us > 2000u) ? (us / 1000u) : 1u;
        assert_wait_timeout(
            reinterpret_cast<event_t>(const_cast<uint32_t *>(&gIrqCount)),
            THREAD_UNINT, waitMs, kMillisecondScale);
        thread_block(THREAD_CONTINUE_NULL);
    } else {
        delayUsHelper(us);
    }
}

static int smmuIoRd32(void *cookie, size_t off, uint32_t *out) {
    auto *hw = static_cast<VpuHwRuntime *>(cookie);
    if (!hw || !out || (off & 3u) != 0u || off + 4u > hw->smmuWin.len) {
        return 1;
    }
    *out = hw->smmuWin.r32(off);
    return 0;
}

static int smmuIoRd64(void *cookie, size_t off, uint64_t *out) {
    auto *hw = static_cast<VpuHwRuntime *>(cookie);
    if (!hw || !out || (off & 7u) != 0u || off + 8u > hw->smmuWin.len) {
        return 1;
    }
    *out = *reinterpret_cast<const volatile uint64_t *>(hw->smmuWin.va + off);
    __asm__ volatile("dmb oshld" ::: "memory");
    return 0;
}

static int smmuIoWr32(void *cookie, size_t off, uint32_t val) {
    auto *hw = static_cast<VpuHwRuntime *>(cookie);
    if (!hw || (off & 3u) != 0u || off + 4u > hw->smmuWin.len) {
        return 1;
    }
    hw->smmuWin.w32(off, val);
    return 0;
}

static int smmuIoWr64(void *cookie, size_t off, uint64_t val) {
    auto *hw = static_cast<VpuHwRuntime *>(cookie);
    if (!hw || (off & 7u) != 0u || off + 8u > hw->smmuWin.len) {
        return 1;
    }
    *reinterpret_cast<volatile uint64_t *>(hw->smmuWin.va + off) = val;
    __asm__ volatile("dsb sy" ::: "memory");
    return 0;
}

static int smmuIoBarrier(void *) {
    __asm__ volatile("dsb sy" ::: "memory");
    return 0;
}

static int publishSmmuTablePage(void *cookie, volatile uint64_t *page, size_t bytes) {
    auto *hw = static_cast<VpuHwRuntime *>(cookie);
    if (!hw || !hw->smmuTables.va || !page || bytes != 4096u) {
        return 1;
    }
    const uintptr_t base = reinterpret_cast<uintptr_t>(hw->smmuTables.va);
    const uintptr_t addr = reinterpret_cast<uintptr_t>(page);
    if ((addr & 4095u) != 0u || addr < base || addr - base > hw->smmuTables.len ||
        bytes > hw->smmuTables.len - (addr - base)) {
        return 1;
    }
    cleanToPoc(reinterpret_cast<const void *>(addr), bytes);
    return 0;
}

static bool insertSortedRanges(VpuHwRuntime *hw, const ArmSmmu4KRange *add, size_t addCount) {
    if (addCount == 0u) {
        return true;
    }
    if (!hw || !hw->mappedRanges || !add || addCount > kMaxGlobalSmmuRanges - hw->mappedCount) {
        return false;
    }
    size_t pos = 0u;
    while (pos < hw->mappedCount && hw->mappedRanges[pos].iova < add[0].iova) {
        ++pos;
    }
    for (size_t i = hw->mappedCount; i > pos; --i) {
        hw->mappedRanges[i + addCount - 1u] = hw->mappedRanges[i - 1u];
    }
    for (size_t i = 0u; i < addCount; ++i) {
        hw->mappedRanges[pos + i] = add[i];
    }
    hw->mappedCount += addCount;
    return true;
}

static void removeSortedRanges(VpuHwRuntime *hw, const ArmSmmu4KRange *rem, size_t remCount) {
    if (!hw || !hw->mappedRanges || !rem || remCount == 0u || hw->mappedCount == 0u) {
        return;
    }
    size_t writeIdx = 0u;
    size_t rIdx = 0u;
    for (size_t i = 0u; i < hw->mappedCount; ++i) {
        while (rIdx < remCount && rem[rIdx].iova < hw->mappedRanges[i].iova) {
            ++rIdx;
        }
        if (rIdx < remCount &&
            rem[rIdx].iova == hw->mappedRanges[i].iova &&
            rem[rIdx].bytes == hw->mappedRanges[i].bytes) {
            ++rIdx;
            continue;
        }
        hw->mappedRanges[writeIdx++] = hw->mappedRanges[i];
    }
    hw->mappedCount = writeIdx;
}

static uint16_t dbLe16(const uint8_t *p) {
    return static_cast<uint16_t>(uint16_t(p[0]) | (uint16_t(p[1]) << 8));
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
                return zizhan_vpu_le32_get(e + 16u);
            }
        }
    }
    return 0u;
}

static bool ensureCmdDbLoaded(VpuHwRuntime *hw) {
    if (hw->cmdDbLoaded) {
        return true;
    }
    MmioWin dbWin;
    if (!dbWin.open(kCmdDbPa, kCmdDbBytes, kIOMapInhibitCache | kIOMapReadOnly)) {
        return false;
    }
    for (size_t off = 0u; off < kCmdDbBytes; off += 4u) {
        zizhan_vpu_le32_put(hw->cmdDb + off, dbWin.r32(off));
    }
    dbWin.close();

    if (qcom_cmd_db_find(hw->cmdDb, kCmdDbBytes, "mmcx.lvl", &hw->mmcxRes) != 0 ||
        qcom_cmd_db_find(hw->cmdDb, kCmdDbBytes, "mxc.lvl", &hw->mxcRes) != 0 ||
        qcom_cmd_db_find(hw->cmdDb, kCmdDbBytes, "cx.lvl", &hw->cxRes) != 0 ||
        hw->mmcxRes.level_count == 0u ||
        hw->mxcRes.level_count == 0u ||
        hw->cxRes.level_count == 0u) {
        return false;
    }
    hw->mm0Addr = findCmdDbEntryAddr(hw->cmdDb, kCmdDbBytes, "MM0");
    if (hw->mm0Addr != 0u) {
        MmioWin rscWin;
        if (rscWin.open(kRscDrv2Pa, kRscDrv2Bytes, kIOMapInhibitCache | kIOMapReadOnly)) {
            for (unsigned i = 0u; i < 16u; ++i) {
                const uint32_t a = rscWin.r32(kTcs0Base + 0x34u + kTcsCmdStride * i);
                const uint32_t d = rscWin.r32(kTcs0Base + 0x38u + kTcsCmdStride * i);
                if (a == hw->mm0Addr && d != 0u) {
                    hw->bootMm0 = d;
                }
            }
            rscWin.close();
        }
    }
    hw->cmdDbLoaded = true;
    return true;
}

static int rpmhReleaseHeld(VpuHwRuntime *hw) {
    int rc = 0;
    if (hw->votedMm0) {
        if (hw->restoreMm0Val == 0u || !pong_rpmh_vote(hw->mm0Addr, hw->restoreMm0Val)) {
            rc = -1;
        } else {
            hw->votedMm0 = false;
        }
    }
    if (hw->votedCx) {
        if (hw->restoreCxVal == 0u || !pong_rpmh_vote(hw->cxRes.address, hw->restoreCxVal)) {
            rc = -1;
        } else {
            hw->votedCx = false;
        }
    }
    if (hw->votedMxc) {
        if (hw->restoreMxcVal == 0u || !pong_rpmh_vote(hw->mxcRes.address, hw->restoreMxcVal)) {
            rc = -1;
        } else {
            hw->votedMxc = false;
        }
    }
    if (hw->votedMmcx) {
        if (hw->restoreMmcxVal == 0u || !pong_rpmh_vote(hw->mmcxRes.address, hw->restoreMmcxVal)) {
            rc = -1;
        } else {
            hw->votedMmcx = false;
        }
    }
    return rc;
}

static int rpmhAcquireActive(VpuHwRuntime *hw) {
    if (!ensureCmdDbLoaded(hw)) {
        return -1;
    }
    uint32_t mmcxIdx = 0u;
    uint32_t mxcIdx = 0u;
    uint32_t cxIdx = 0u;
    uint32_t mmcxFloorIdx = 0u;
    uint32_t mxcFloorIdx = 0u;
    uint32_t cxFloorIdx = 0u;
    if (qcom_rpmh_level_index(&hw->mmcxRes, ZIZHAN_VPU_RPMH_LVL_NOMINAL, &mmcxIdx) != 0 ||
        qcom_rpmh_level_index(&hw->mxcRes, ZIZHAN_VPU_RPMH_LVL_NOMINAL, &mxcIdx) != 0 ||
        qcom_rpmh_level_index(&hw->cxRes, ZIZHAN_VPU_RPMH_LVL_NOMINAL, &cxIdx) != 0 ||
        qcom_rpmh_level_index(&hw->mmcxRes, ZIZHAN_VPU_RPMH_LVL_SVS_L1, &mmcxFloorIdx) != 0 ||
        qcom_rpmh_level_index(&hw->mxcRes, ZIZHAN_VPU_RPMH_LVL_SVS_L1, &mxcFloorIdx) != 0 ||
        qcom_rpmh_level_index(&hw->cxRes, ZIZHAN_VPU_RPMH_LVL_LOW_SVS, &cxFloorIdx) != 0 ||
        mmcxIdx == 0u || mxcIdx == 0u || cxIdx == 0u ||
        mmcxFloorIdx == 0u || mxcFloorIdx == 0u || cxFloorIdx == 0u) {
        return -1;
    }

    zizhan_rpmh::CompletedRequest prevMmcx{};
    const bool haveMmcx = pong_rpmh_completed_request(hw->mmcxRes.address, &prevMmcx);
    if (!haveMmcx || prevMmcx.value < mmcxIdx) {
        if (zizhan_vpu_rpmh_select_restore(haveMmcx ? 1 : 0, prevMmcx.value,
                                           mmcxFloorIdx, &hw->restoreMmcxVal) != 0 ||
            !pong_rpmh_vote(hw->mmcxRes.address, mmcxIdx)) {
            return -1;
        }
        hw->votedMmcx = true;
    }

    zizhan_rpmh::CompletedRequest prevMxc{};
    const bool haveMxc = pong_rpmh_completed_request(hw->mxcRes.address, &prevMxc);
    if (!haveMxc || prevMxc.value < mxcIdx) {
        if (zizhan_vpu_rpmh_select_restore(haveMxc ? 1 : 0, prevMxc.value,
                                           mxcFloorIdx, &hw->restoreMxcVal) != 0 ||
            !pong_rpmh_vote(hw->mxcRes.address, mxcIdx)) {
            (void)rpmhReleaseHeld(hw);
            return -1;
        }
        hw->votedMxc = true;
    }

    zizhan_rpmh::CompletedRequest prevCx{};
    const bool haveCx = pong_rpmh_completed_request(hw->cxRes.address, &prevCx);
    if (!haveCx || prevCx.value < cxIdx) {
        if (zizhan_vpu_rpmh_select_restore(haveCx ? 1 : 0, prevCx.value,
                                           cxFloorIdx, &hw->restoreCxVal) != 0 ||
            !pong_rpmh_vote(hw->cxRes.address, cxIdx)) {
            (void)rpmhReleaseHeld(hw);
            return -1;
        }
        hw->votedCx = true;
    }

    if (hw->mm0Addr != 0u) {
        zizhan_rpmh::CompletedRequest prevMm0{};
        const bool haveMm0 = pong_rpmh_completed_request(hw->mm0Addr, &prevMm0);
        const bool alreadyActive = (haveMm0 && (prevMm0.value & 0x3fffffffu) != 0u) ||
                                   (!haveMm0 && hw->bootMm0 != 0u && zizhan_display_power_state() != 0);
        if (!alreadyActive) {
            if (haveMm0 && (prevMm0.value & 0x3fffffffu) != 0u) {
                hw->restoreMm0Val = prevMm0.value;
            } else if (hw->bootMm0 != 0u && zizhan_display_power_state() != 0) {
                hw->restoreMm0Val = hw->bootMm0 | ZIZHAN_VPU_RPMH_BCM_COMMIT_VALID;
            } else {
                hw->restoreMm0Val = ZIZHAN_VPU_RPMH_MM0_MIN_ACTIVE;
            }
            if (!pong_rpmh_vote(hw->mm0Addr, ZIZHAN_VPU_RPMH_MM0_MIN_ACTIVE)) {
                (void)rpmhReleaseHeld(hw);
                return -1;
            }
            hw->votedMm0 = true;
        }
    }
    return 0;
}

static bool setupDualSidSmmuLocked(VpuHwRuntime *hw) {
    if (isSmmuQuarantined() || !pong_ufs_ready()) {
        return false;
    }
    if (!hw->smmuWin.open(ZIZHAN_VPU_APPS_SMMU_BASE, ZIZHAN_VPU_APPS_SMMU_SIZE)) {
        return false;
    }
    if (!hw->smmuTables.allocate(kSmmuTableBytes, true, false, false, false)) {
        hw->smmuWin.close();
        return false;
    }
    hw->tablePa = hw->smmuTables.contiguousPa();
    if (hw->tablePa == 0ULL) {
        hw->smmuTables.release();
        hw->smmuWin.close();
        return false;
    }
    zizhan_vpu_mem_zero_local(hw->smmuTables.va, kSmmuTableBytes);
    zizhan_cam_smmu_init(&hw->smmuSafety);

    if (!pong_smmu_lease_lock()) {
        hw->smmuTables.release();
        hw->smmuWin.close();
        return false;
    }

    bool ok = false;
    do {
        const uint32_t id0 = hw->smmuWin.r32(0x20u);
        const uint32_t id1 = hw->smmuWin.r32(0x24u);
        const uint32_t id2 = hw->smmuWin.r32(0x28u);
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
        hw->smmuPages = 1u << (((id1 >> 28) & 7u) + 1u);
        if (groups == 0u || banks < 4u || s2Banks >= banks ||
            (hw->smmuPages + banks) * 4096u > ZIZHAN_VPU_APPS_SMMU_SIZE) {
            break;
        }

        unsigned slot0 = 0xffffffffu;
        unsigned slot1 = 0xffffffffu;
        bool conflict = false;
        bool usedBanks[128] = {};
        for (unsigned i = 0u; i < groups; ++i) {
            const uint32_t smr = hw->smmuWin.r32(0x800u + 4u * i);
            const uint32_t s2cr = hw->smmuWin.r32(0xc00u + 4u * i);
            const bool active = exids ? ((s2cr & validS2cr) != 0u) : ((smr & validSmr) != 0u);
            if (!active) {
                slot1 = slot0;
                slot0 = i;
                continue;
            }
            if (((s2cr >> 16) & 3u) == 0u && (s2cr & 255u) < 128u) {
                usedBanks[s2cr & 255u] = true;
            }
            const uint32_t entryMask = (smr >> 16) & (exids ? 0xffffu : 0x7fffu);
            const uint32_t combined = entryMask | ZIZHAN_VPU_SID_MASK;
            if (((smr ^ ZIZHAN_VPU_SID_VENUS_NS) & sidMask & ~combined) == 0u ||
                ((smr ^ ZIZHAN_VPU_SID_VENUS_PIXEL) & sidMask & ~combined) == 0u) {
                conflict = true;
            }
        }
        if (conflict || slot0 == 0xffffffffu || slot1 == 0xffffffffu || slot0 == slot1) {
            IOLog("ZIZHAN_VPU_SERVICE: SMMU SMR conflict=%u slots=0x%x,0x%x\n",
                  conflict ? 1u : 0u, slot0, slot1);
            break;
        }

        unsigned chosenBank = 0xffffffffu;
        const unsigned maxScan = banks - s2Banks;
        for (unsigned offTop = 0u; offTop < maxScan && offTop < 32u; ++offTop) {
            const unsigned b = banks - 1u - offTop;
            if (b < s2Banks || b >= 128u || usedBanks[b]) {
                continue;
            }
            const size_t cb = static_cast<size_t>(hw->smmuPages + b) * 4096u;
            const uint32_t sctlr = hw->smmuWin.r32(cb);
            if (sctlr == 0xffffffffu || (sctlr & 1u) != 0u) {
                continue;
            }
            chosenBank = b;
            break;
        }
        if (chosenBank == 0xffffffffu) {
            break;
        }

        bool asidBusy = false;
        for (unsigned b = 0u; b < banks; ++b) {
            if (b == chosenBank) {
                continue;
            }
            const size_t cb = static_cast<size_t>(hw->smmuPages + b) * 4096u;
            if ((hw->smmuWin.r32(cb) & 1u) == 0u) {
                continue;
            }
            uint64_t t0 = 0ULL;
            uint64_t t1 = 0ULL;
            (void)smmuIoRd64(hw, cb + 0x20u, &t0);
            (void)smmuIoRd64(hw, cb + 0x28u, &t1);
            if ((t0 >> 48) == ZIZHAN_VPU_ASID || (t1 >> 48) == ZIZHAN_VPU_ASID) {
                asidBusy = true;
                break;
            }
        }
        if (asidBusy) {
            break;
        }

        /* Prepare ArmSmmu4KLive dynamic 4K page-table arena across [0x25800000, 0x56000000) */
        const size_t leafBudget = static_cast<size_t>(ZIZHAN_VPU_SMMU_APERTURE_BYTES / 4096ULL);
        hw->liveArena = {
            {32u, 36u, hw->tablePa, leafBudget},
            ZIZHAN_VPU_SMMU_APERTURE_BASE,
            ZIZHAN_VPU_SMMU_APERTURE_BYTES,
            0u,
            reinterpret_cast<volatile uint64_t *>(hw->smmuTables.va),
            kSmmuTablePages,
            nullptr,
            0u
        };
        hw->liveState = {};
        hw->liveVis = {hw, publishSmmuTablePage};
        if (ArmSmmu4KLivePrepare(&hw->liveArena, &hw->liveState) != ArmSmmu4KSuccess) {
            break;
        }
        ArmSmmu4KLiveResult auditRes{};
        if (ArmSmmu4KLiveAudit(&hw->liveArena, &hw->liveState, nullptr, 0u, &auditRes) != ArmSmmu4KSuccess) {
            break;
        }
        cleanToPoc(hw->smmuTables.va, hw->liveState.tables.table_pages * 4096u);

        hw->smmuBank = chosenBank;
        hw->smmuSlotNs = slot0;
        hw->smmuSlotPixel = slot1;
        hw->oldSmrNs = hw->smmuWin.r32(0x800u + 4u * slot0);
        hw->oldS2crNs = hw->smmuWin.r32(0xc00u + 4u * slot0);
        hw->oldSmrPixel = hw->smmuWin.r32(0x800u + 4u * slot1);
        hw->oldS2crPixel = hw->smmuWin.r32(0xc00u + 4u * slot1);

        hw->smmuCc = {};
        hw->smmuCc.lower = &hw->liveArena.config;
        hw->smmuCc.lower_tables = &hw->liveState.tables;
        hw->smmuCc.id0 = id0;
        hw->smmuCc.id2 = id2;
        hw->smmuCc.asid = ZIZHAN_VPU_ASID;
        hw->smmuCc.coherent_walk = 1u;
        hw->smmuCc.polled_faults = 1u;
        hw->smmuCc.ignore_top_byte = 1u;
        hw->smmuCc.shared_asid = 1u;

        ArmSmmu4KIo io = {hw, hw->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
        ArmSmmu4KProgramResult prog{};
        const ArmSmmu4KStatus pst = ArmSmmu4KProgramDisabledContext(&io, chosenBank, &hw->smmuCc, 8192u, &prog);
        zizhan_cam_smmu_after_program(&hw->smmuSafety, pst, &prog);
        if (pst != ArmSmmu4KSuccess) {
            break;
        }
        hw->smmuCbEnabled = true;

        const uint32_t wantSmrNs = validSmr | (uint32_t(ZIZHAN_VPU_SID_MASK) << 16) | ZIZHAN_VPU_SID_VENUS_NS;
        const uint32_t wantSmrPix = validSmr | (uint32_t(ZIZHAN_VPU_SID_MASK) << 16) | ZIZHAN_VPU_SID_VENUS_PIXEL;
        const uint32_t wantS2cr = chosenBank | validS2cr;

        zizhan_cam_smmu_note_smr_written(&hw->smmuSafety);
        hw->smrNsDirty = true;
        hw->smmuWin.w32(0xc00u + 4u * slot0, chosenBank);
        hw->smmuWin.w32(0x800u + 4u * slot0, wantSmrNs);
        if (exids) {
            hw->smmuWin.w32(0xc00u + 4u * slot0, wantS2cr);
        }

        hw->smrPixelDirty = true;
        hw->smmuWin.w32(0xc00u + 4u * slot1, chosenBank);
        hw->smmuWin.w32(0x800u + 4u * slot1, wantSmrPix);
        if (exids) {
            hw->smmuWin.w32(0xc00u + 4u * slot1, wantS2cr);
        }

        if (hw->smmuWin.r32(0x800u + 4u * slot0) != wantSmrNs ||
            hw->smmuWin.r32(0xc00u + 4u * slot0) != wantS2cr ||
            hw->smmuWin.r32(0x800u + 4u * slot1) != wantSmrPix ||
            hw->smmuWin.r32(0xc00u + 4u * slot1) != wantS2cr) {
            break;
        }

        /* Incrementally map 4 MiB global UC_REGION (HFI Command/Message/Debug queues + 8 KiB SFR) */
        hw->queueRangeCount = 0u;
        uint64_t curIova = kQueueIova;
        for (uint32_t i = 0u; i < hw->queuePageCount; ++i) {
            hw->queueRanges[hw->queueRangeCount] = {
                curIova, hw->queuePages[i].pa, hw->queuePages[i].bytes,
                ArmSmmu4KRead | ArmSmmu4KWrite, 0u, 2u
            };
            curIova += hw->queuePages[i].bytes;
            hw->queueRangeCount++;
        }

        ArmSmmu4KLiveRegion lowerReg = {&hw->liveArena, &hw->liveState, hw->mappedRanges, hw->mappedCount};
        ArmSmmu4KLiveResult mapRes{};
        const ArmSmmu4KStatus mst = ArmSmmu4KLiveMapContextBatchExclusive(
            &io, chosenBank, &hw->smmuCc, &lowerReg, nullptr, 0u,
            &hw->liveVis, hw->queueRanges, hw->queueRangeCount, 8192u, &mapRes);
        if (mst != ArmSmmu4KSuccess || !mapRes.complete || mapRes.must_retain_resources != 0u) {
            hw->liveState.poisoned = 1u;
            break;
        }
        (void)insertSortedRanges(hw, hw->queueRanges, hw->queueRangeCount);
        hw->smmuQueueMapped = true;
        gLastSmmuBank = chosenBank;
        gLastSmmuSlotNs = slot0;
        gLastSmmuSlotPixel = slot1;
        ok = true;
    } while (false);

    pong_smmu_lease_unlock();
    return ok;
}

static bool mapSessionSmmuLocked(VpuHwRuntime *hw, VpuSessionSlot *slot) {
    if (!hw || !hw->smmuCbEnabled || !slot || slot->smmuMapped || isSmmuQuarantined()) {
        return false;
    }
    /* [P0-3a] Verify capacity up front BEFORE writing any live SMMU leaf descriptors */
    if (slot->spanCount == 0u || slot->spanCount > kMaxGlobalSmmuRanges - hw->mappedCount) {
        return false;
    }
    if (!pong_smmu_lease_lock()) {
        return false;
    }
    ArmSmmu4KIo io = {hw, hw->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
    ArmSmmu4KLiveRegion lowerReg = {&hw->liveArena, &hw->liveState, hw->mappedRanges, hw->mappedCount};
    ArmSmmu4KLiveResult mapRes{};
    const ArmSmmu4KStatus st = ArmSmmu4KLiveMapContextBatchExclusive(
        &io, hw->smmuBank, &hw->smmuCc, &lowerReg, nullptr, 0u,
        &hw->liveVis, slot->smmuRanges, slot->spanCount, 8192u, &mapRes);
    bool ok = false;
    if (st == ArmSmmu4KSuccess && mapRes.complete && mapRes.must_retain_resources == 0u) {
        slot->smmuMapped = true;
        ok = insertSortedRanges(hw, slot->smmuRanges, slot->spanCount);
        if (!ok) {
            slot->forceQuarantineDma = true;
            markSmmuQuarantined();
        }
    } else if (zizhan_vpu_smmu_map_failure_requires_quarantine(
                   static_cast<int>(hw->liveState.poisoned),
                   mapRes.must_retain_resources,
                   mapRes.descriptor_writes) != 0) {
        slot->forceQuarantineDma = true;
        markSmmuQuarantined();
    }
    pong_smmu_lease_unlock();
    return ok;
}

/* Evicts all cached zero-copy MiniIOSurface SMMU mappings for a session.
 * CALLER INVARIANT: PORT_RAW MUST already be stopped (or PAS_SHUTDOWN completed) before calling! */
static bool evictSessionSurfaceCacheLocked(VpuSessionSlot *slot, bool resetNextIova) {
    if (!slot) {
        return false;
    }
    bool retainDma = isSmmuQuarantined() || slot->forceQuarantineDma;
    for (size_t k = 0u; k < kMaxSurfaceCacheSlots; ++k) {
        SurfaceCacheEntry &ce = slot->surfCache[k];
        if (!ce.valid) {
            continue;
        }
        bool retainSurf = retainDma;
        if (ce.smmuMapped) {
            if (!slot->smmuMapped && !retainDma) {
                /* Full CB was already disabled cleanly via PAS_SHUTDOWN + ArmSmmu4KDisableOwnedContext */
                ce.smmuMapped = false;
            } else if (slot->deferUnmapUntilShutdown || isSmmuQuarantined()) {
                /* [P0-1] Firmware has not confirmed stopping DMA before PAS_SHUTDOWN (or SMMU is
                 * already poisoned): keep SMMU PTEs mapped until PAS_SHUTDOWN + CB disable! */
                markSmmuQuarantined();
                retainSurf = true;
                retainDma = true;
                ce.smmuMapped = false;
            } else if (!gHw || !gHw->smmuWin.va || !pong_smmu_lease_lock()) {
                markSmmuQuarantined();
                retainSurf = true;
                retainDma = true;
            } else {
                ArmSmmu4KIo io = {gHw, gHw->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
                ArmSmmu4KLiveRegion lowerReg = {&gHw->liveArena, &gHw->liveState, gHw->mappedRanges, gHw->mappedCount};
                ArmSmmu4KLiveResult unmapRes{};
                const ArmSmmu4KStatus st = ArmSmmu4KLiveUpdateContextBatch(
                    &io, gHw->smmuBank, &gHw->smmuCc, &lowerReg, nullptr, 0u,
                    &gHw->liveVis, ce.ranges, ce.rangeCount, 0u /* unmap */, 8192u, &unmapRes);
                if (st == ArmSmmu4KSuccess && unmapRes.complete &&
                    unmapRes.translation_removed && unmapRes.must_retain_resources == 0u) {
                    removeSortedRanges(gHw, ce.ranges, ce.rangeCount);
                    ce.smmuMapped = false;
                } else {
                    markSmmuQuarantined();
                    retainSurf = true;
                    retainDma = true;
                }
                pong_smmu_lease_unlock();
            }
        }
        if (ce.surface) {
            if (retainSurf) {
                IOLog("ZIZHAN_VPU_SERVICE: SMMU quarantine MiniIOSurface sid=%u iova=0x%x\n",
                      ce.sid, ce.iovaBase);
                /* Intentionally retain ce.surface forever so physical pages never re-enter vm_page free list */
                ce.surface = nullptr;
            } else {
                MiniIOSurfaceDrop(ce.surface);
                ce.surface = nullptr;
            }
        }
        if (ce.ranges) {
            IOFreeData(ce.ranges, ce.rangeCount * sizeof(ArmSmmu4KRange));
            ce.ranges = nullptr;
        }
        ce.sid = 0u;
        ce.iovaBase = 0u;
        ce.mappedBytes = 0u;
        ce.pixelOffset = 0u;
        ce.rangeCount = 0u;
        ce.valid = false;
    }
    if (retainDma) {
        slot->forceQuarantineDma = true;
    } else if (resetNextIova) {
        slot->nextSurfIova = zizhan_vpu_align_u32(
            slot->layout.iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
    }
    return retainDma;
}

static void unmapAndFreeSessionBuffersLocked(VpuSessionSlot *slot) {
    if (!slot) {
        return;
    }
    bool retainDma = evictSessionSurfaceCacheLocked(slot, false);

    if (slot->smmuMapped) {
        if (slot->deferUnmapUntilShutdown || isSmmuQuarantined()) {
            /* [P0-1] Never unmap an unconfirmed slot's SMMU IOVA while PAS 9 is still running! */
            markSmmuQuarantined();
            retainDma = true;
            slot->smmuMapped = false;
        } else if (!gHw || !gHw->smmuWin.va || !pong_smmu_lease_lock()) {
            markSmmuQuarantined();
            retainDma = true;
        } else {
            ArmSmmu4KIo io = {gHw, gHw->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
            ArmSmmu4KLiveRegion lowerReg = {&gHw->liveArena, &gHw->liveState, gHw->mappedRanges, gHw->mappedCount};
            ArmSmmu4KLiveResult unmapRes{};
            const ArmSmmu4KStatus st = ArmSmmu4KLiveUpdateContextBatch(
                &io, gHw->smmuBank, &gHw->smmuCc, &lowerReg, nullptr, 0u,
                &gHw->liveVis, slot->smmuRanges, slot->spanCount, 0u /* unmap */, 8192u, &unmapRes);
            if (st == ArmSmmu4KSuccess && unmapRes.complete &&
                unmapRes.translation_removed && unmapRes.must_retain_resources == 0u) {
                removeSortedRanges(gHw, slot->smmuRanges, slot->spanCount);
                slot->smmuMapped = false;
            } else {
                markSmmuQuarantined();
                retainDma = true;
            }
            pong_smmu_lease_unlock();
        }
    }

    if (retainDma && (slot->inputRingBuf.desc || slot->decodeBuf.desc)) {
        IOLog("ZIZHAN_VPU_SERVICE: SMMU quarantine session=%u iova=0x%x\n",
              slot->sessionId, slot->layout.iova_base);
        slot->inputRingBuf.quarantineLeak();
        slot->decodeBuf.quarantineLeak();
    } else {
        slot->inputRingBuf.release();
        slot->decodeBuf.release();
    }
    slot->sharedRawBuf.release();

    if (slot->annexbScratch) {
        IOFreeData(slot->annexbScratch, kAnnexbScratchBytes);
        slot->annexbScratch = nullptr;
    }
    if (slot->inPages) {
        IOFreeData(slot->inPages, slot->inPagesCap * sizeof(ZizhanVpuPhysRange));
        slot->inPages = nullptr;
    }
    if (slot->decPages) {
        IOFreeData(slot->decPages, slot->decPagesCap * sizeof(ZizhanVpuPhysRange));
        slot->decPages = nullptr;
    }
    if (slot->iovaSpans) {
        IOFreeData(slot->iovaSpans, slot->spanCap * sizeof(ZizhanVpuIovaPhysSpan));
        slot->iovaSpans = nullptr;
    }
    if (slot->smmuRanges) {
        IOFreeData(slot->smmuRanges, slot->spanCap * sizeof(ArmSmmu4KRange));
        slot->smmuRanges = nullptr;
    }
}

/* Executes complete Step 10 two-phase power-off:
 *   Mask IRQ + clear gIrqHw under gIrqLock -> PAS_SHUTDOWN(9) -> Phase 1 MVS0 ->
 *   Phase 2 MVS0C + Debug Bridge LPI -> Dual-SID SMMU teardown (quarantine on failure) ->
 *   APSS DRV2 floor restore -> gHw=nullptr before IOFreeData -> clear sleep busy */
static void powerOffHardwareLocked(bool forSystemSleep, bool isAutosuspend) {
    if (!gHw) {
        __atomic_store_n(&gPmPhase,
                         forSystemSleep ? ZIZHAN_VPU_PM_SLEEP_SUSPENDED : ZIZHAN_VPU_PM_OFF,
                         __ATOMIC_RELEASE);
        __atomic_store_n(&gSleepBusy, 0u, __ATOMIC_RELEASE);
        return;
    }

    __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_POWERING_OFF, __ATOMIC_RELEASE);
    VpuHwRuntime *hw = gHw;
    const bool wasHfiActive = hw->hfiInitialized;

    /* [P0-2] Quiesce INTID 206 at source & detach gIrqHw BEFORE PAS_SHUTDOWN(9) and clock-off */
    if (gIrqLock) {
        const IOInterruptState irqSt = IOSimpleLockLockDisableInterrupt(gIrqLock);
        if (hw->clocksEnabled && hw->vidcWin.va) {
            hw->vidcWin.w32(ZIZHAN_VPU_REG_WRAPPER_INTR_MASK, 0xffffffffu);
            (void)hw->vidcWin.r32(ZIZHAN_VPU_REG_WRAPPER_INTR_MASK);
        }
        gIrqHw = nullptr;
        if (__atomic_load_n(&gIrqAttached, __ATOMIC_ACQUIRE) != 0u && armcpu_spi_set_awake_enable) {
            armcpu_spi_set_awake_enable(ZIZHAN_VPU_GIC_INTID, false);
        }
        IOSimpleLockUnlockEnableInterrupt(gIrqLock, irqSt);
    }

    if (hw->carveoutWin.va) {
        __asm__ volatile("dsb sy" ::: "memory");
        hw->carveoutWin.close();
        __asm__ volatile("dsb sy\n\tisb" ::: "memory");
    }

    bool quarantineHw = isSmmuQuarantined();
    const bool wasPasRunning = hw->pasRunning;

    /* 10b. PAS_SHUTDOWN(9) FIRST while controller clocks & NOCs are active */
    if (hw->pasInitialized) {
        ScmReply rep = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_SHUTDOWN,
                                qcom_scm_args(1u, 0u, 0u, 0u),
                                ZIZHAN_VPU_PAS_ID, 0ULL, 0ULL, 0ULL, false);
        int64_t x0 = (rep.x0 != 0LL) ? rep.x0 : static_cast<int64_t>(rep.x1);
        if ((rep.x0 != 0LL || rep.x1 != 0ULL) &&
            (x0 == ZIZHAN_VPU_PAS_SHUTDOWN_BUSY_X0 || x0 == ZIZHAN_VPU_PAS_SHUTDOWN_RETRY_X0)) {
            IOSleep(50u);
            rep = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_SHUTDOWN,
                           qcom_scm_args(1u, 0u, 0u, 0u),
                           ZIZHAN_VPU_PAS_ID, 0ULL, 0ULL, 0ULL, false);
            x0 = (rep.x0 != 0LL) ? rep.x0 : static_cast<int64_t>(rep.x1);
        }
        gLastPasShutdownX0 = x0;
        if (rep.x0 != 0LL || rep.x1 != 0ULL) {
            quarantineHw = true;
            markSmmuQuarantined();
        }
        hw->pasRunning = false;
        hw->pasInitialized = false;
    }

    /* 10c. Two-phase MVS0 core -> MVS0C controller wrapper power-off */
    if (hw->clocksEnabled) {
        ZizhanVpuMmioOps gccIo = {&hw->gccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
        ZizhanVpuMmioOps vccIo = {&hw->videoccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
        ZizhanVpuMmioOps vidcIo = {&hw->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
        const bool needQuiesce = hw->hwBooted || wasPasRunning;
        if (needQuiesce) {
            (void)zizhan_vpu_vidc_core_power_off_phase1(&vidcIo, ZIZHAN_VPU_VPP_PIPES, kMmioPollLimit);
        }
        (void)zizhan_vpu_mvs0_core_clocks_off(&vccIo, kMmioPollLimit);
        if (needQuiesce) {
            (void)zizhan_vpu_vidc_ctrl_power_off_phase2(&vidcIo, kMmioPollLimit);
        }
        (void)zizhan_vpu_mvs0c_ctrl_clocks_off(&gccIo, &vccIo, kMmioPollLimit);
        hw->hwBooted = false;
        hw->hfiInitialized = false;
        hw->clocksEnabled = false;
    }

    /* 10d. [P0-3c] Dual-SID SMMU context bank disable & SMR restoration (including mid-program failures!) */
    if (zizhan_vpu_hw_smmu_needs_teardown(
            hw->smmuCbEnabled ? 1 : 0,
            hw->smrNsDirty ? 1 : 0,
            hw->smrPixelDirty ? 1 : 0,
            hw->liveState.poisoned,
            hw->smmuSafety.cb_active,
            hw->smmuSafety.retain_tables) != 0) {
        if (hw->liveState.poisoned != 0u) {
            quarantineHw = true;
        }
        if (!hw->smmuWin.va || !pong_smmu_lease_lock()) {
            zizhan_cam_smmu_force_retain(&hw->smmuSafety);
            markSmmuQuarantined();
            quarantineHw = true;
        } else {
            if (hw->smmuCbEnabled || hw->smmuSafety.cb_active != 0u) {
                const size_t cb = static_cast<size_t>(hw->smmuPages + hw->smmuBank) * 4096u;
                if (cb + 0x68u <= hw->smmuWin.len) {
                    gLastSmmuFsr = hw->smmuWin.r32(cb + 0x58u);
                    if ((gLastSmmuFsr & 0xc00001feu) != 0u) {
                        hw->smmuWin.w32(cb + 0x58u, gLastSmmuFsr & 0xc00001feu);
                    }
                }
            }
            if (hw->smrNsDirty) {
                hw->smmuWin.w32(0xc00u + 4u * hw->smmuSlotNs, 0x20000u);
            }
            if (hw->smrPixelDirty) {
                hw->smmuWin.w32(0xc00u + 4u * hw->smmuSlotPixel, 0x20000u);
            }
            if (hw->smmuSafety.cb_active != 0u) {
                ArmSmmu4KIo io = {hw, hw->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
                ArmSmmu4KProgramResult dis{};
                const ArmSmmu4KStatus dst = ArmSmmu4KDisableOwnedContext(&io, hw->smmuBank, &hw->smmuCc, 4096u, &dis);
                zizhan_cam_smmu_after_disable(&hw->smmuSafety, dst, &dis);
                if (dst != ArmSmmu4KSuccess) {
                    quarantineHw = true;
                }
            }
            if (hw->smrPixelDirty) {
                hw->smmuWin.w32(0x800u + 4u * hw->smmuSlotPixel, hw->oldSmrPixel);
                hw->smmuWin.w32(0xc00u + 4u * hw->smmuSlotPixel, hw->oldS2crPixel);
                hw->smrPixelDirty = false;
            }
            if (hw->smrNsDirty) {
                hw->smmuWin.w32(0x800u + 4u * hw->smmuSlotNs, hw->oldSmrNs);
                hw->smmuWin.w32(0xc00u + 4u * hw->smmuSlotNs, hw->oldS2crNs);
                hw->smrNsDirty = false;
                zizhan_cam_smmu_note_smr_restored(&hw->smmuSafety);
            }
            hw->smmuCbEnabled = false;
            hw->smmuQueueMapped = false;
            if (!zizhan_cam_smmu_free_or_quarantine(&hw->smmuSafety, nullptr)) {
                markSmmuQuarantined();
                quarantineHw = true;
            }
            pong_smmu_lease_unlock();
        }
    }

    /* 10e. Restore APSS DRV2 shared rails to non-zero init floors */
    (void)rpmhReleaseHeld(hw);

    hw->vidcWin.close();
    hw->videoccWin.close();
    hw->gccWin.close();
    hw->smmuWin.close();

    if (quarantineHw) {
        markSmmuQuarantined();
        IOLog("ZIZHAN_VPU_SERVICE: SMMU quarantine hw tables/queue bank=%u\n", hw->smmuBank);
        hw->smmuTables.quarantineLeak();
        hw->queueBuf.quarantineLeak();
    } else {
        hw->smmuTables.release();
        hw->queueBuf.release();
    }
    hw->metaBuf.release();
    hw->fw.close();
    if (hw->mappedRanges) {
        IOFreeData(hw->mappedRanges, kMaxGlobalSmmuRanges * sizeof(ArmSmmu4KRange));
        hw->mappedRanges = nullptr;
        hw->mappedCount = 0u;
    }

    /* [P0-2] Clear gHw strictly BEFORE freeing VpuHwRuntime */
    __atomic_store_n(&gHw, static_cast<VpuHwRuntime *>(nullptr), __ATOMIC_RELEASE);
    IOFreeData(hw, sizeof(VpuHwRuntime));

    __atomic_store_n(&gPmPhase,
                     forSystemSleep ? ZIZHAN_VPU_PM_SLEEP_SUSPENDED : ZIZHAN_VPU_PM_OFF,
                     __ATOMIC_RELEASE);
    __atomic_store_n(&gSleepBusy, 0u, __ATOMIC_RELEASE);
    if (wasHfiActive) {
        gHwPowerOffs++;
        if (isAutosuspend) {
            gAutosuspendOffs++;
        }
        if (forSystemSleep) {
            gSleepPreemptOffs++;
        }
        IOLog("ZIZHAN_VPU_SERVICE: PM_OFF ons=%u offs=%u auto=%u sleep=%u pas_x0=%lld fsr=0x%x q=%d\n",
              gHwPowerOns, gHwPowerOffs, gAutosuspendOffs, gSleepPreemptOffs,
              static_cast<long long>(gLastPasShutdownX0), gLastSmmuFsr, isSmmuQuarantined() ? 1 : 0);
    }
}

/* Cold-boots Iris2 hardware (Steps 0..8) into PM_ACTIVE */
static int powerOnHardwareLocked() {
    if (gHw && gHw->hfiInitialized) {
        __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_ACTIVE, __ATOMIC_RELEASE);
        return ZIZHAN_VPU_STATUS_OK;
    }
    if (isSmmuQuarantined()) {
        return ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
    }
    if (zizhan_sleep_in_progress() != 0) {
        return ZIZHAN_VPU_STATUS_ERR_SLEEPING;
    }
    __atomic_store_n(&gSleepBusy, 1u, __ATOMIC_RELEASE);
    if (zizhan_sleep_in_progress() != 0) {
        __atomic_store_n(&gSleepBusy, 0u, __ATOMIC_RELEASE);
        return ZIZHAN_VPU_STATUS_ERR_SLEEPING;
    }

    __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_BOOTING, __ATOMIC_RELEASE);
    auto *hw = static_cast<VpuHwRuntime *>(IOMallocData(sizeof(VpuHwRuntime)));
    if (!hw) {
        __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_OFF, __ATOMIC_RELEASE);
        __atomic_store_n(&gSleepBusy, 0u, __ATOMIC_RELEASE);
        return ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
    }
    bzero(hw, sizeof(*hw));
    hw->fw.label = "none";
    hw->hfiHeaderId = 1u;
    hw->hfiPacketId = 1u;
    gHw = hw;

    int err = ZIZHAN_VPU_STATUS_ERR_HW_BOOT;
    do {
        const ScmReply sup = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_IS_SUPPORTED,
                                      qcom_scm_args(1u, 0u, 0u, 0u),
                                      ZIZHAN_VPU_PAS_ID, 0ULL, 0ULL, 0ULL, true);
        if (sup.x0 != 0LL || !pong_ufs_ready()) {
            err = ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
            break;
        }
        if (hw->fw.openAny() != 0) {
            err = ZIZHAN_VPU_STATUS_ERR_FW_MISSING;
            break;
        }
        if (zizhan_vpu_fw_parse_and_place(&hw->fwPlan, hw->fw.size, FwSource::mdtReadCb, &hw->fw) !=
            ZIZHAN_VPU_FW_OK) {
            err = ZIZHAN_VPU_STATUS_ERR_FW_MISSING;
            break;
        }
        /* [P2-3] Allocate & zero the 6 MiB global SMMU range table strictly AFTER firmware
         * presence and ELF/MDT layout checks pass so fw-missing fallback does zero 6 MiB churn! */
        hw->mappedRanges = static_cast<ArmSmmu4KRange *>(
            IOMallocData(kMaxGlobalSmmuRanges * sizeof(ArmSmmu4KRange)));
        if (!hw->mappedRanges) {
            err = ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
            break;
        }
        bzero(hw->mappedRanges, kMaxGlobalSmmuRanges * sizeof(ArmSmmu4KRange));

        const size_t metaBytes = static_cast<size_t>((hw->fwPlan.meta_bytes + 4095ULL) & ~4095ULL);
        if (!hw->metaBuf.allocate(metaBytes, true, false, true, false)) {
            err = ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
            break;
        }
        hw->metaPa = hw->metaBuf.contiguousPa();
        if (hw->metaPa == 0ULL ||
            !zizhan_vpu_fw_segments_valid(hw->fwPlan.segments, hw->fwPlan.segment_count,
                                          hw->fwPlan.span_bytes, hw->metaPa, hw->fwPlan.meta_bytes)) {
            break;
        }
        zizhan_vpu_mem_zero_local(hw->metaBuf.va, metaBytes);
        if (zizhan_vpu_fw_extract_metadata(&hw->fwPlan, FwSource::mdtReadCb, &hw->fw,
                                           hw->metaBuf.va, metaBytes) != ZIZHAN_VPU_FW_OK) {
            break;
        }
        cleanToPoc(hw->metaBuf.va, metaBytes);

        if (!hw->queueBuf.allocate(ZIZHAN_IRIS_UC_REGION_SIZE, false, true, false, false) ||
            !hw->queueBuf.extractPages(hw->queuePages, kQueuePagesMax, &hw->queuePageCount)) {
            err = ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
            break;
        }
        if (!hw->gccWin.open(ZIZHAN_VPU_GCC_VIDEO_BCR, 0x1000u) ||
            !hw->videoccWin.open(ZIZHAN_VPU_VIDEO_CC_BASE, ZIZHAN_VPU_VIDEO_CC_SIZE) ||
            !hw->vidcWin.open(ZIZHAN_VPU_VIDC_BASE, ZIZHAN_VPU_VIDC_SIZE)) {
            break;
        }

        /* Step 2: Dynamic RPMh votes */
        if (rpmhAcquireActive(hw) != 0) {
            break;
        }

        /* Step 3: GCC + LUCID_OLE VIDEO_CC clocks & GDSCs */
        ZizhanVpuMmioOps gccIo = {&hw->gccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
        ZizhanVpuMmioOps vccIo = {&hw->videoccWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
        ZizhanVpuMmioOps vidcIo = {&hw->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
        const ZizhanVpuPll0Config pllCfg = zizhan_vpu_sm8475_pll0_default();
        if (zizhan_vpu_gcc_videocc_on(&gccIo, &vccIo, &pllCfg, kMmioPollLimit) != 0) {
            break;
        }
        hw->clocksEnabled = true;

        /* Step 4: Dual-SID ArmSmmu4KLive context + 4 MiB HFI queue/SFR mapping */
        if (!setupDualSidSmmuLocked(hw)) {
            break;
        }
        volatile uint8_t *ucVa = reinterpret_cast<volatile uint8_t *>(hw->queueBuf.va);
        volatile uint32_t *sfrVa = reinterpret_cast<volatile uint32_t *>(
            hw->queueBuf.va + ZIZHAN_IRIS_SFR_OFFSET);
        zizhan_vpu_queues_init(ucVa, kQueueIova, sfrVa);

        /* Step 5: PAS_INIT_IMAGE(9) + PAS_MEM_SETUP(9) */
        cleanToPoc(hw->metaBuf.va, hw->metaBuf.len);
        ScmReply rInit = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_INIT_IMAGE,
                                  qcom_scm_args(2u, QCOM_SCM_VAL, QCOM_SCM_RW, 0u),
                                  ZIZHAN_VPU_PAS_ID, hw->metaPa, 0ULL, 0ULL, true);
        if (rInit.x0 != 0LL || rInit.x1 != 0ULL) {
            break;
        }
        hw->pasInitialized = true;
        if (hw->fwPlan.relocatable) {
            ScmReply rMem = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_MEM_SETUP,
                                     qcom_scm_args(3u, 0u, 0u, 0u),
                                     ZIZHAN_VPU_PAS_ID, ZIZHAN_VPU_REGION_BASE,
                                     hw->fwPlan.span_bytes, 0ULL, true);
            if (rMem.x0 != 0LL || rMem.x1 != 0ULL) {
                break;
            }
        }

        /* Step 6: WC carveout load -> mandatory unmap -> PAS_AUTH_AND_RESET(9) */
        if (!hw->carveoutWin.open(ZIZHAN_VPU_REGION_BASE, ZIZHAN_VPU_REGION_SIZE, kIOMapWriteCombineCache)) {
            break;
        }
        bool copyOk = true;
        for (uint32_t i = 0u; i < hw->fwPlan.segment_count; ++i) {
            const ZizhanVpuFwSegment &seg = hw->fwPlan.segments[i];
            if (!seg.loadable) {
                continue;
            }
            uint64_t done = 0ULL;
            while (done < seg.file_size) {
                const size_t chunk = (seg.file_size - done > kFwBounceBytes)
                                         ? kFwBounceBytes
                                         : static_cast<size_t>(seg.file_size - done);
                if (hw->fw.readAt(seg.file_offset + done, hw->bounce, chunk) != 0) {
                    copyOk = false;
                    break;
                }
                zizhan_vpu_wc_copy(hw->carveoutWin.va + seg.region_offset + done, hw->bounce, chunk);
                done += chunk;
            }
            if (!copyOk) {
                break;
            }
            if (seg.mem_size > seg.file_size) {
                zizhan_vpu_wc_zero(hw->carveoutWin.va + seg.region_offset + seg.file_size,
                                   static_cast<size_t>(seg.mem_size - seg.file_size));
            }
        }
        zizhan_vpu_fence_seq_cst();
        hw->carveoutWin.close();
        __asm__ volatile("dsb sy\n\tisb" ::: "memory");
        if (!copyOk || hw->carveoutWin.map != nullptr || hw->carveoutWin.va != nullptr) {
            break;
        }

        ScmReply rAuth = scmCall4(QCOM_SCM_SVC_PIL, QCOM_SCM_PAS_AUTH_AND_RESET,
                                  qcom_scm_args(1u, 0u, 0u, 0u),
                                  ZIZHAN_VPU_PAS_ID, 0ULL, 0ULL, 0ULL, true);
        if (rAuth.x0 != 0LL || rAuth.x1 != 0ULL) {
            break;
        }
        hw->pasRunning = true;

        /* Step 7: MP_VIDEO_VAR + controller preset & boot */
        ScmReply rMp = scmCall4(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_VIDEO_VAR,
                                4u, ZIZHAN_VPU_CP_START, ZIZHAN_VPU_CP_SIZE,
                                ZIZHAN_VPU_CP_NONPIXEL_START, ZIZHAN_VPU_CP_NONPIXEL_SIZE, true);
        if (rMp.x0 != 0LL || rMp.x1 != 0ULL) {
            break;
        }
        if (zizhan_vpu_vidc_preset_and_boot(
                &vidcIo, kQueueIova, ZIZHAN_IRIS_UC_REGION_SIZE,
                kQueueIova + ZIZHAN_IRIS_SFR_OFFSET, kMmioPollLimit, &hw->ctrlStatus) != 0) {
            zizhan_vpu_extract_sfr_tail(
                reinterpret_cast<const volatile uint8_t *>(sfrVa), nullptr, gLastSfrTail);
            break;
        }
        hw->hwBooted = true;

        /* [P0-2] Publish gIrqHw & reset gIrqWatchdogFired=0 under gIrqLock when arming INTID 206 */
        if (gIrqLock) {
            const IOInterruptState irqSt = IOSimpleLockLockDisableInterrupt(gIrqLock);
            __atomic_store_n(&gIrqWatchdogFired, 0u, __ATOMIC_RELEASE);
            gIrqHw = hw;
            if (__atomic_load_n(&gIrqAttached, __ATOMIC_ACQUIRE) != 0u && armcpu_spi_set_awake_enable) {
                armcpu_spi_set_awake_enable(ZIZHAN_VPU_GIC_INTID, true);
            }
            IOSimpleLockUnlockEnableInterrupt(gIrqLock, irqSt);
        }
        if (__atomic_load_n(&gIrqAttached, __ATOMIC_ACQUIRE) == 0u && armcpu_spi_attach) {
            if (armcpu_spi_attach(ZIZHAN_VPU_GIC_INTID, false, vpuSpiIrq, nullptr, nullptr, nullptr) ==
                kIOReturnSuccess) {
                __atomic_store_n(&gIrqAttached, 1u, __ATOMIC_RELEASE);
            }
        }

        /* Step 8: HFI_CMD_INIT + IMAGE_VERSION */
        const uint32_t initLen = zizhan_vpu_hfi_build_sys_init(
            hw->cmdScratch, sizeof(hw->cmdScratch), &hw->hfiHeaderId, &hw->hfiPacketId);
        const uint32_t verLen = zizhan_vpu_hfi_build_image_version(
            hw->msgScratch, 128u, &hw->hfiHeaderId, &hw->hfiPacketId);
        if (initLen == 0u || verLen == 0u ||
            zizhan_vpu_queue_write(ucVa, hw->cmdScratch, initLen) != 0 ||
            zizhan_vpu_queue_write(ucVa, hw->msgScratch, verLen) != 0) {
            break;
        }
        hw->vidcWin.w32(ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);

        ZizhanVpuHfiSysEvent ev{};
        for (uint32_t poll = 0u; poll < kHfiBootPollLimit; ++poll) {
            if (__atomic_load_n(&gIrqWatchdogFired, __ATOMIC_ACQUIRE) != 0u) {
                ev.sys_error = 1;
                ev.error_type = ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT;
                break;
            }
            if (zizhan_vpu_handle_wrapper_intr(&vidcIo) != 0) {
                ev.sys_error = 1;
                ev.error_type = ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT;
                break;
            }
            for (uint32_t d = 0u; d < 8u; ++d) {
                const int mlen = zizhan_vpu_queue_read(
                    ucVa, ZIZHAN_IRIS_MSG_Q, hw->msgScratch, sizeof(hw->msgScratch));
                if (mlen <= 0) {
                    if (mlen < 0) {
                        ev.sys_error = 1;
                    }
                    break;
                }
                if (zizhan_vpu_hfi_parse_sys_response(hw->msgScratch, (uint32_t)mlen, &ev) != 0) {
                    ev.sys_error = 1;
                    break;
                }
            }
            if (ev.sys_error || ev.sys_init_failed || (ev.sys_init_done && ev.got_version)) {
                break;
            }
            if (zizhan_sleep_in_progress() != 0) {
                err = ZIZHAN_VPU_STATUS_ERR_SLEEPING;
                break;
            }
            irqDrivenPauseUs(nullptr, 4000u);
        }
        if (ev.sys_error || ev.sys_init_failed || !ev.sys_init_done || !ev.got_version) {
            gLastHfiErr = ev.error_type;
            zizhan_vpu_extract_sfr_tail(
                reinterpret_cast<const volatile uint8_t *>(sfrVa), nullptr, gLastSfrTail);
            break;
        }

        zizhan_vpu_mem_copy_local(hw->fwVersion, ev.fw_version, sizeof(hw->fwVersion));
        hw->hfiInitialized = true;
        gHwPowerOns++;
        __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_ACTIVE, __ATOMIC_RELEASE);
        IOLog("ZIZHAN_VPU_SERVICE: PM_ACTIVE bank=%u slots=%u,%u irq206=%u ons=%u fw=\"%.44s\"\n",
              hw->smmuBank, hw->smmuSlotNs, hw->smmuSlotPixel,
              __atomic_load_n(&gIrqAttached, __ATOMIC_ACQUIRE), gHwPowerOns, hw->fwVersion);
        return ZIZHAN_VPU_STATUS_OK;
    } while (false);

    if (err == ZIZHAN_VPU_STATUS_ERR_FW_MISSING) {
        if (__atomic_exchange_n(&gLoggedFwMissingOnce, 1u, __ATOMIC_ACQ_REL) == 0u) {
            IOLog("ZIZHAN_VPU_SERVICE: SKIP fw-missing (software fallback)\n");
        }
    } else {
        IOLog("ZIZHAN_VPU_SERVICE: boot FAIL err=%d hfi_err=0x%x sfr=\"%.80s\"\n",
              err, gLastHfiErr, gLastSfrTail);
    }
    powerOffHardwareLocked(false, false);
    return err;
}

static int serviceDispatchMsgQueueLocked(void *ctx) {
    auto *hw = static_cast<VpuHwRuntime *>(ctx);
    if (!hw || !hw->queueBuf.va) {
        return ZIZHAN_VPU_DEC_ERR_ARG;
    }
    ZizhanVpuMultiSession *sessions[ZIZHAN_VPU_MAX_HW_SESSIONS] = {};
    const ZizhanVpuMultiLayout *layouts[ZIZHAN_VPU_MAX_HW_SESSIONS] = {};
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MAX_HW_SESSIONS; ++i) {
        if (gSessions[i] && gSessions[i]->inUse) {
            sessions[i] = &gSessions[i]->multi;
            layouts[i] = &gSessions[i]->layout;
        }
    }
    return zizhan_vpu_multi_dispatch_msg_queue(
        reinterpret_cast<volatile uint8_t *>(hw->queueBuf.va),
        hw->dispatchScratch,
        static_cast<uint32_t>(sizeof(hw->dispatchScratch)),
        sessions,
        layouts,
        ZIZHAN_VPU_MAX_HW_SESSIONS);
}

static void fillMultiIoLocked(VpuHwRuntime *hw, ZizhanVpuMultiIo *io, bool forSleepPreempt = false) {
    io->uc_va = reinterpret_cast<volatile uint8_t *>(hw->queueBuf.va);
    io->io_header_id = &hw->hfiHeaderId;
    io->io_packet_id = &hw->hfiPacketId;
    io->vidc_io = {&hw->vidcWin, mmioReadCb, mmioWriteCb, mmioDelayCb};
    io->poll_pause_us = irqDrivenPauseUs;
    io->pause_ctx = hw;
    io->clean_poc = cleanPocCb;
    io->clean_ctx = hw;
    io->watchdog_fired = watchdogFiredCb;
    io->sleep_in_progress = forSleepPreempt ? sleepPreemptExpiredCb : sleepInProgressUserCb;
    io->status_ctx = hw;
    io->poll_dispatch = serviceDispatchMsgQueueLocked;
    io->dispatch_ctx = hw;
    io->cmd_poll_limit = (forSleepPreempt || zizhan_sleep_in_progress() != 0)
                             ? kSleepCmdPollLimit
                             : kCmdPollLimit;
    io->ipsc_poll_limit = kIpscPollLimit;
    io->frame_poll_limit = kFramePollLimit;
}

static void closeSlotLocked(uint32_t idx, bool armIdleTimer,
                            int priorCloseRc = ZIZHAN_VPU_STATUS_OK) {
    if (idx >= ZIZHAN_VPU_MAX_HW_SESSIONS) {
        return;
    }
    VpuSessionSlot *slot = gSessions[idx];
    if (!slot || !slot->inUse) {
        return;
    }

    int closeRc = priorCloseRc;
    if (closeRc == ZIZHAN_VPU_STATUS_OK && gHw && gHw->hfiInitialized) {
        ZizhanVpuMultiIo io{};
        fillMultiIoLocked(gHw, &io, false);
        int usePreemptCb = 0;
        uint32_t closePolls = kCmdPollLimit;
        zizhan_vpu_close_select_io_policy(
            __atomic_load_n(&gSleepPreemptDeadlineMs, __ATOMIC_ACQUIRE),
            zizhan_sleep_in_progress(),
            kCmdPollLimit,
            kSleepCmdPollLimit,
            &usePreemptCb,
            &closePolls);
        io.sleep_in_progress = (usePreemptCb != 0) ? sleepPreemptExpiredCb : nullptr;
        io.owner_aborted = nullptr;
        io.owner_abort_ctx = nullptr;
        io.cmd_poll_limit = closePolls;
        closeRc = zizhan_vpu_multi_close(&slot->multi, &io, &slot->layout);
        if (slot->multi.hfi.hfi_error_code != 0u) {
            gLastHfiErr = slot->multi.hfi.hfi_error_code;
            const volatile uint8_t *sfrBase =
                reinterpret_cast<const volatile uint8_t *>(gHw->queueBuf.va) + ZIZHAN_IRIS_SFR_OFFSET;
            zizhan_vpu_extract_sfr_tail(sfrBase, gHw->fwVersion, gLastSfrTail);
        }
    }

    /* [P0-3b] Contain firmware/timeout close faults BEFORE unmapping or freeing session DMA pages */
    bool otherActive = false;
    for (uint32_t j = 0u; j < ZIZHAN_VPU_MAX_HW_SESSIONS; ++j) {
        if (j != idx && gSessions[j] && gSessions[j]->inUse) {
            otherActive = true;
            break;
        }
    }
    const int faultAct = zizhan_vpu_close_fault_action(
        closeRc,
        slot->multi.hfi.sys_error,
        watchdogFiredCb(nullptr),
        otherActive ? 1 : 0);
    if (faultAct != ZIZHAN_VPU_CLOSE_FAULT_NONE) {
        IOLog("ZIZHAN_VPU_SERVICE: close FAULT sess=%u rc=%d act=%d hfi=0x%x sys=%d\n",
              slot->sessionId, closeRc, faultAct,
              slot->multi.hfi.hfi_error_code, slot->multi.hfi.sys_error);
    }
    if (faultAct == ZIZHAN_VPU_CLOSE_FAULT_POWER_OFF_NOW) {
        if (gIdleTimer) {
            gIdleTimer->cancelTimeout();
        }
        powerOffHardwareLocked(gPmTracker.system_sleeping != 0, false);
        if (!isSmmuQuarantined()) {
            slot->smmuMapped = false; /* Full CB disabled & SMRs restored cleanly by Step 10 */
        } else {
            slot->forceQuarantineDma = true;
            slot->deferUnmapUntilShutdown = true;
        }
    } else if (faultAct == ZIZHAN_VPU_CLOSE_FAULT_QUARANTINE_SESSION) {
        markSmmuQuarantined();
        slot->forceQuarantineDma = true;
        slot->deferUnmapUntilShutdown = true;
    } else if (zizhan_vpu_close_may_unmap_slot_smmu(faultAct, isSmmuQuarantined() ? 1 : 0) == 0) {
        slot->forceQuarantineDma = true;
        slot->deferUnmapUntilShutdown = true;
    }

    /* Strictly unmap SMMU IOVAs AFTER HFI_CMD_STOP/CLOSE (or PAS_SHUTDOWN) and BEFORE releasing pages */
    unmapAndFreeSessionBuffersLocked(slot);

    if (gActiveBudgetBytes >= slot->estBudgetBytes) {
        gActiveBudgetBytes -= slot->estBudgetBytes;
    } else {
        gActiveBudgetBytes = 0ULL;
    }
    gSessions[idx] = nullptr;
    IOFreeData(slot, sizeof(VpuSessionSlot));

    const uint64_t now = nowMs();
    const int pmAct = zizhan_vpu_pm_release(&gPmTracker, now);
    if (gHw == nullptr) {
        gPmTracker.powered = 0;
        gPmTracker.idle_timer_armed = 0;
    } else if (pmAct == ZIZHAN_VPU_PM_ACT_POWER_OFF) {
        if (gIdleTimer) {
            gIdleTimer->cancelTimeout();
        }
        powerOffHardwareLocked(gPmTracker.system_sleeping != 0, false);
    } else if (gPmTracker.active_sessions == 0u && armIdleTimer) {
        __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_IDLE_TIMER, __ATOMIC_RELEASE);
        if (gIdleTimer) {
            gIdleTimer->cancelTimeout();
            gIdleTimer->setTimeoutMS(ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS);
        }
    }
}

static void idleTimerFired(OSObject *, IOTimerEventSource *) {
    if (!gVpuLock) {
        return;
    }
    IOLockLock(gVpuLock);
    if (gPmTracker.active_sessions == 0u && gPmTracker.powered != 0) {
        const uint64_t now = nowMs();
        if (now < gPmTracker.idle_deadline_ms) {
            const uint32_t rem = static_cast<uint32_t>(gPmTracker.idle_deadline_ms - now);
            if (gIdleTimer) {
                gIdleTimer->setTimeoutMS(rem > 0u ? rem : 1u);
            }
        } else {
            (void)zizhan_vpu_pm_poll_idle(&gPmTracker, gPmTracker.idle_deadline_ms);
            powerOffHardwareLocked(false, true);
        }
    }
    IOLockUnlock(gVpuLock);
}

static IOReturn statusToIoReturn(int st) {
    switch (st) {
    case ZIZHAN_VPU_STATUS_OK:
    case ZIZHAN_VPU_STATUS_NEED_MORE:
    case ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE:
        return kIOReturnSuccess;
    case ZIZHAN_VPU_STATUS_ERR_ABI:
    case ZIZHAN_VPU_STATUS_ERR_BAD_ARG:
        return kIOReturnBadArgument;
    case ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED:
        return kIOReturnUnsupported;
    case ZIZHAN_VPU_STATUS_ERR_BUSY:
        return kIOReturnBusy;
    case ZIZHAN_VPU_STATUS_ERR_SLEEPING:
    case ZIZHAN_VPU_STATUS_ERR_BAD_STATE:
    case ZIZHAN_VPU_STATUS_ERR_FW_MISSING:
    case ZIZHAN_VPU_STATUS_ERR_ABORTED:
        return kIOReturnNotReady;
    case ZIZHAN_VPU_STATUS_ERR_NO_MEMORY:
        return kIOReturnNoMemory;
    case ZIZHAN_VPU_STATUS_ERR_NOT_FOUND:
        return kIOReturnNotFound;
    case ZIZHAN_VPU_STATUS_ERR_TIMEOUT:
        return kIOReturnTimeout;
    default:
        return kIOReturnError;
    }
}

static void populateSurfaceDesc(const MiniIOSurface *s, ZizhanVtPvSurfaceDesc *sd) {
    zizhan_vpu_mem_zero_local(sd, sizeof(*sd));
    if (!s) {
        return;
    }
    sd->has_memory = (s->memory != nullptr) ? 1 : 0;
    sd->has_wrapped_client = (s->client != nullptr) ? 1 : 0;
    sd->slot_phys = s->slotPhys;
    if (s->kbase && s->kpixels && s->kpixels >= s->kbase) {
        sd->kpixels_off_from_kbase = static_cast<size_t>(s->kpixels - s->kbase);
    }
    sd->info_offset = s->info.offset;
    sd->pixel_format = s->info.pixelFormat;
    sd->plane_count = s->info.planeCount;
    sd->alloc_size = s->info.allocSize;
    if (s->client) {
        sd->backing_pixel_bytes = static_cast<size_t>(s->client->getLength());
    } else if (s->memory && s->memory->getLength() > 4096u) {
        sd->backing_pixel_bytes = static_cast<size_t>(s->memory->getLength() - 4096u);
    }
    sd->y_width = s->planes[0].width;
    sd->y_height = s->planes[0].height;
    sd->y_offset = s->planes[0].offset;
    sd->y_bpr = s->planes[0].bytesPerRow;
    sd->uv_width = s->planes[1].width;
    sd->uv_height = s->planes[1].height;
    sd->uv_offset = s->planes[1].offset;
    sd->uv_bpr = s->planes[1].bytesPerRow;
}

static void bumpMiniSurfaceSeed(MiniIOSurface *s) {
    if (s && s->kbase) {
        struct minisurf_shared *sh = s->shared();
        if (sh) {
            (void)__atomic_add_fetch(&sh->seed, 1u, __ATOMIC_RELEASE);
        }
    }
}

static SurfaceCacheEntry *findCachedSurfaceLocked(VpuSessionSlot *slot, uint32_t sid) {
    for (size_t k = 0u; k < kMaxSurfaceCacheSlots; ++k) {
        if (slot->surfCache[k].valid && slot->surfCache[k].sid == sid &&
            slot->surfCache[k].surface && slot->surfCache[k].surface->sid == sid) {
            return &slot->surfCache[k];
        }
    }
    return nullptr;
}

/* Stages a MiniIOSurface for zero-copy hardware DMA into SID 0x2187 (128x32=4096 NV12).
 * If the surface does not meet zero-copy alignment/PA invariants, sets *outZcOk = 0 and returns
 * ZIZHAN_VPU_STATUS_OK so the caller cleanly falls back to bounded bounce-copy! */
static int stageIosurfaceLocked(VpuSessionSlot *slot, uint32_t sid, int *outZcOk) {
    if (!slot || !outZcOk || sid == 0u || !gHw || !gHw->hfiInitialized) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    *outZcOk = 0;
    if (isSmmuQuarantined()) {
        return ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
    }

    const uint32_t dstW = slot->multi.hfi.dst_width;
    const uint32_t dstH = slot->multi.hfi.dst_height;
    const uint32_t rawSz = zizhan_vpu_h264d_raw_nv12_size(dstW, dstH);
    if (rawSz == 0u) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }

    ZizhanVpuMultiIo io{};
    fillMultiIoLocked(gHw, &io);
    ZizhanVtPvSurfaceDesc sd{};

    /* Fast path: surface is already mapped in this session's SurfaceSlotCache */
    SurfaceCacheEntry *cached = findCachedSurfaceLocked(slot, sid);
    if (cached) {
        populateSurfaceDesc(cached->surface, &sd);
        if (cached->mappedBytes < rawSz ||
            !cached->surface->kpixels ||
            cached->pixelOffset != sd.y_offset ||
            !zizhan_vtpv_surface_zero_copy_ok(&sd, dstW, dstH)) {
            return ZIZHAN_VPU_STATUS_OK; /* Dynamic resolution or layout changed; fall back to bounce-copy */
        }
        cleanToPoc(static_cast<uint8_t *>(cached->surface->kpixels) + cached->pixelOffset, rawSz);
        const int brc = zizhan_vpu_multi_bind_zc_slot(
            &slot->multi, &io, &slot->layout,
            reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va),
            cached->iovaBase, cached->mappedBytes, sid, nullptr);
        if (brc != ZIZHAN_VPU_STATUS_OK) {
            return brc;
        }
        *outZcOk = 1;
        return ZIZHAN_VPU_STATUS_OK;
    }

    /* Slow path: first time seeing this CVPixelBufferPool IOSurfaceID in the session */
    size_t freeCacheIdx = kMaxSurfaceCacheSlots;
    for (size_t k = 0u; k < kMaxSurfaceCacheSlots; ++k) {
        if (!slot->surfCache[k].valid) {
            freeCacheIdx = k;
            break;
        }
    }
    if (freeCacheIdx >= kMaxSurfaceCacheSlots) {
        return ZIZHAN_VPU_STATUS_OK; /* Cache full -> safe bounce-copy fallback */
    }

    const uint32_t arenaEnd = slot->layout.iova_base + ZIZHAN_VPU_SESSION_ARENA_STRIDE;
    if (slot->nextSurfIova == 0u) {
        slot->nextSurfIova = zizhan_vpu_align_u32(
            slot->layout.iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
    }
    if (slot->nextSurfIova > arenaEnd - rawSz ||
        slot->nextSurfIova + rawSz > arenaEnd - ZIZHAN_VPU_DEC_GUARD_BYTES) {
        return ZIZHAN_VPU_STATUS_OK;
    }

    MiniIOSurface *s = MiniIOSurfaceCopy(sid);
    if (!s) {
        return ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }

    populateSurfaceDesc(s, &sd);
    if (!s->kpixels || !zizhan_vtpv_surface_zero_copy_ok(&sd, dstW, dstH)) {
        MiniIOSurfaceDrop(s);
        return ZIZHAN_VPU_STATUS_OK; /* Non-128x32 layout -> safe bounce-copy fallback */
    }

    const size_t maxPages = rawSz / 4096u;
    auto *tmpRanges = static_cast<ArmSmmu4KRange *>(IOMallocData(maxPages * sizeof(ArmSmmu4KRange)));
    if (!tmpRanges) {
        MiniIOSurfaceDrop(s);
        return ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
    }

    size_t rCount = 0u;
    bool paOk = ((rawSz & 4095u) == 0u);
    uint64_t curIova = slot->nextSurfIova;
    for (size_t off = 0u; paOk && off < rawSz;) {
        IOByteCount segLen = 0u;
        const uint64_t pa = s->memory->getPhysicalSegment(
            4096ULL + static_cast<uint64_t>(sd.y_offset) + off, &segLen, kIOMemoryMapperNone);
        const size_t rem = rawSz - off;
        const size_t raw = (segLen < rem) ? static_cast<size_t>(segLen) : rem;
        const size_t step = raw & ~static_cast<size_t>(4095u);
        if (pa == 0ULL || (pa & 4095ULL) != 0ULL || step < 4096u ||
            !zizhan_vpu_pa_range_valid(pa, step) ||
            !zizhan_vpu_iova_range_valid(curIova, step)) {
            paOk = false;
            break;
        }
        if (rCount > 0u &&
            tmpRanges[rCount - 1u].iova + tmpRanges[rCount - 1u].bytes == curIova &&
            tmpRanges[rCount - 1u].physical + tmpRanges[rCount - 1u].bytes == pa) {
            tmpRanges[rCount - 1u].bytes += step;
        } else if (rCount >= maxPages) {
            paOk = false;
            break;
        } else {
            tmpRanges[rCount] = {
                curIova, pa, step, ArmSmmu4KRead | ArmSmmu4KWrite, 0u, 2u
            };
            ++rCount;
        }
        off += step;
        curIova += step;
    }

    if (!paOk || rCount == 0u || rCount > kMaxGlobalSmmuRanges - gHw->mappedCount) {
        IOFreeData(tmpRanges, maxPages * sizeof(ArmSmmu4KRange));
        MiniIOSurfaceDrop(s);
        return ZIZHAN_VPU_STATUS_OK; /* Unsafe PA (>64 GiB) or range cap -> bounce-copy fallback */
    }

    /* Shrink range array to exact coalesced count */
    auto *exactRanges = static_cast<ArmSmmu4KRange *>(IOMallocData(rCount * sizeof(ArmSmmu4KRange)));
    if (!exactRanges) {
        IOFreeData(tmpRanges, maxPages * sizeof(ArmSmmu4KRange));
        MiniIOSurfaceDrop(s);
        return ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
    }
    zizhan_vpu_mem_copy_local(exactRanges, tmpRanges, rCount * sizeof(ArmSmmu4KRange));
    IOFreeData(tmpRanges, maxPages * sizeof(ArmSmmu4KRange));

    if (!pong_smmu_lease_lock()) {
        IOFreeData(exactRanges, rCount * sizeof(ArmSmmu4KRange));
        MiniIOSurfaceDrop(s);
        return ZIZHAN_VPU_STATUS_OK;
    }

    ArmSmmu4KIo smmuIo = {gHw, gHw->smmuWin.len, smmuIoRd32, smmuIoRd64, smmuIoWr32, smmuIoWr64, smmuIoBarrier, 1u};
    ArmSmmu4KLiveRegion lowerReg = {&gHw->liveArena, &gHw->liveState, gHw->mappedRanges, gHw->mappedCount};
    ArmSmmu4KLiveResult mapRes{};
    const ArmSmmu4KStatus mst = ArmSmmu4KLiveMapContextBatchExclusive(
        &smmuIo, gHw->smmuBank, &gHw->smmuCc, &lowerReg, nullptr, 0u,
        &gHw->liveVis, exactRanges, rCount, 8192u, &mapRes);

    bool mappedOk = false;
    bool quarantineSurf = false;
    if (mst == ArmSmmu4KSuccess && mapRes.complete && mapRes.must_retain_resources == 0u) {
        mappedOk = insertSortedRanges(gHw, exactRanges, rCount);
        if (!mappedOk) {
            quarantineSurf = true;
            slot->forceQuarantineDma = true;
            markSmmuQuarantined();
        }
    } else if (zizhan_vpu_smmu_map_failure_requires_quarantine(
                   static_cast<int>(gHw->liveState.poisoned),
                   mapRes.must_retain_resources,
                   mapRes.descriptor_writes) != 0) {
        quarantineSurf = true;
        slot->forceQuarantineDma = true;
        markSmmuQuarantined();
    }
    pong_smmu_lease_unlock();

    if (!mappedOk) {
        IOFreeData(exactRanges, rCount * sizeof(ArmSmmu4KRange));
        if (!quarantineSurf) {
            MiniIOSurfaceDrop(s);
            return ZIZHAN_VPU_STATUS_OK;
        }
        /* Quarantine: intentionally retain MiniIOSurface* forever so pages cannot be reused */
        return ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
    }

    const uint32_t surfIova = slot->nextSurfIova;
    slot->nextSurfIova += rawSz + ZIZHAN_VPU_DEC_GUARD_BYTES;

    SurfaceCacheEntry &ce = slot->surfCache[freeCacheIdx];
    ce.valid = true;
    ce.smmuMapped = true;
    ce.sid = sid;
    ce.surface = s; /* Reference retained until session close + SMMU unmap! */
    ce.iovaBase = surfIova;
    ce.mappedBytes = rawSz;
    ce.pixelOffset = sd.y_offset;
    ce.ranges = exactRanges;
    ce.rangeCount = rCount;

    /* Clean & invalidate CPU WB cache lines BEFORE Iris2 SID 0x2187 DMA writes into kpixels + pixelOffset */
    cleanToPoc(static_cast<uint8_t *>(s->kpixels) + ce.pixelOffset, rawSz);
    const int brc = zizhan_vpu_multi_bind_zc_slot(
        &slot->multi, &io, &slot->layout,
        reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va),
        surfIova, rawSz, sid, nullptr);
    if (brc != ZIZHAN_VPU_STATUS_OK) {
        return brc;
    }
    *outZcOk = 1;
    return ZIZHAN_VPU_STATUS_OK;
}

static void finalizeZeroCopyOutputLocked(VpuSessionSlot *slot, const ZizhanVpuDecodeOut *out) {
    if (!slot || !out || (out->out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) == 0u) {
        return;
    }
    const uint32_t boundSid = static_cast<uint32_t>(out->reserved[0]);
    SurfaceCacheEntry *ce = findCachedSurfaceLocked(slot, boundSid);
    if (ce && ce->surface && ce->surface->kpixels) {
        const size_t cleanBytes =
            (out->filled_bytes <= ce->mappedBytes) ? out->filled_bytes : ce->mappedBytes;
        /* Invalidate/clean CPU cache lines so userland CPU read sees fresh Iris2 DMA output */
        cleanToPoc(static_cast<uint8_t *>(ce->surface->kpixels) + ce->pixelOffset, cleanBytes);
        bumpMiniSurfaceSeed(ce->surface);
    }
    gZeroCopyFrames++;
}

static int bounceCopyToIosurfaceLocked(VpuSessionSlot *slot,
                                       uint32_t dstSid,
                                       const ZizhanVpuDecodeOut *dec) {
    if (!slot || !slot->sharedRawBuf.va || !dec || dstSid == 0u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    MiniIOSurface *s = MiniIOSurfaceCopy(dstSid);
    if (!s) {
        return ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }
    if (!s->kpixels) {
        MiniIOSurfaceDrop(s);
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    ZizhanVtPvSurfaceDesc sd{};
    populateSurfaceDesc(s, &sd);
    uint8_t *dstPix = s->pixels();
    const int crc = zizhan_vtpv_nv12_bounce_copy(
        slot->sharedRawBuf.va,
        slot->sharedRawBuf.len,
        dec->coded_width,
        dec->coded_height,
        dec->crop_left,
        dec->crop_top,
        dec->crop_width,
        dec->crop_height,
        dstPix,
        &sd);
    if (crc != 0) {
        MiniIOSurfaceDrop(s);
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    const size_t ySpan =
        static_cast<size_t>(dec->crop_height - 1u) * sd.y_bpr + dec->crop_width;
    const size_t uvSpan =
        static_cast<size_t>((dec->crop_height / 2u) - 1u) * sd.uv_bpr + dec->crop_width;
    cleanToPoc(dstPix + sd.y_offset, ySpan);
    cleanToPoc(dstPix + sd.uv_offset, uvSpan);
    bumpMiniSurfaceSeed(s);
    MiniIOSurfaceDrop(s);
    gBounceCopyFrames++;
    return ZIZHAN_VPU_STATUS_OK;
}

static int openSessionCore(const ZizhanVpuOpenArgs *in, void *ownerTag, ZizhanVpuOpenOut *out) {
    if (!in || !out || !gVpuLock) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    if (in->abi_version != ZIZHAN_VPU_ABI_VERSION ||
        (in->flags & ~ZIZHAN_VPU_OPEN_FLAGS_VALID_MASK) != 0u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    for (unsigned w = 0u; w < 60u && zizhan_vpu_probe_hw_busy() != 0; ++w) {
        IOSleep(250u);
    }
    if (zizhan_vpu_probe_hw_busy() != 0) {
        return ZIZHAN_VPU_STATUS_ERR_BUSY;
    }

    IOLockLock(gVpuLock);
    uint64_t estBytes = 0ULL;
    const int brc = zizhan_vpu_decode_budget_allow(
        in->codec, in->width, in->height, in->fps_num, in->fps_den,
        gPmTracker.active_sessions, gActiveBudgetBytes, &estBytes);
    if (brc != ZIZHAN_VPU_STATUS_OK) {
        IOLockUnlock(gVpuLock);
        return brc;
    }
    if (in->codec != ZIZHAN_VPU_CODEC_H264 && in->codec != ZIZHAN_VPU_CODEC_HEVC) {
        IOLockUnlock(gVpuLock);
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
    if (isSmmuQuarantined()) {
        IOLockUnlock(gVpuLock);
        return ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
    }

    uint32_t freeIdx = 0xffffffffu;
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MAX_HW_SESSIONS; ++i) {
        if (!gSessions[i]) {
            freeIdx = i;
            break;
        }
    }
    if (freeIdx == 0xffffffffu) {
        IOLockUnlock(gVpuLock);
        return ZIZHAN_VPU_STATUS_ERR_BUSY;
    }

    const int pmAct = zizhan_vpu_pm_acquire(&gPmTracker, nowMs());
    if (pmAct < 0) {
        IOLockUnlock(gVpuLock);
        return (pmAct == ZIZHAN_VPU_PM_ACT_REJECT_SLEEPING)
                   ? ZIZHAN_VPU_STATUS_ERR_SLEEPING
                   : ZIZHAN_VPU_STATUS_ERR_BUSY;
    }
    if (gIdleTimer) {
        gIdleTimer->cancelTimeout();
    }

    if (pmAct == ZIZHAN_VPU_PM_ACT_POWER_ON || !gHw) {
        const int bootRc = powerOnHardwareLocked();
        if (bootRc != ZIZHAN_VPU_STATUS_OK) {
            (void)zizhan_vpu_pm_release(&gPmTracker, nowMs());
            gPmTracker.powered = 0;
            gPmTracker.idle_timer_armed = 0;
            IOLockUnlock(gVpuLock);
            return bootRc;
        }
    } else {
        __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_ACTIVE, __ATOMIC_RELEASE);
    }

    auto *slot = static_cast<VpuSessionSlot *>(IOMallocData(sizeof(VpuSessionSlot)));
    if (!slot) {
        (void)zizhan_vpu_pm_release(&gPmTracker, nowMs());
        if (gPmTracker.active_sessions == 0u && gIdleTimer) {
            __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_IDLE_TIMER, __ATOMIC_RELEASE);
            gIdleTimer->setTimeoutMS(ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS);
        }
        IOLockUnlock(gVpuLock);
        return ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
    }
    bzero(slot, sizeof(*slot));
    slot->inUse = true;
    slot->slotIndex = freeIdx;
    slot->sessionId = gNextSessionId++;
    if (slot->sessionId == 0u) {
        slot->sessionId = gNextSessionId++;
    }
    slot->estBudgetBytes = estBytes;
    slot->owner = ownerTag;
    gSessions[freeIdx] = slot;
    gActiveBudgetBytes += estBytes;

    int rc = ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
    do {
        if (zizhan_vpu_multi_layout_init_codec(
                &slot->layout, freeIdx, in->codec, in->width, in->height, 8u) != 0 ||
            !zizhan_vpu_multi_layout_valid(&slot->layout)) {
            rc = ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
            break;
        }
        slot->nextSurfIova = zizhan_vpu_align_u32(
            slot->layout.iova_end + ZIZHAN_VPU_DEC_GUARD_BYTES, 4096u);
        slot->inPagesCap = ZIZHAN_VPU_INPUT_RING_BYTES / 4096u;
        slot->decPagesCap = slot->layout.decode_backing_bytes / 4096u;
        slot->spanCap = slot->inPagesCap + slot->decPagesCap + slot->layout.slice_count;

        slot->annexbScratch = static_cast<uint8_t *>(IOMallocData(kAnnexbScratchBytes));
        slot->inPages = static_cast<ZizhanVpuPhysRange *>(
            IOMallocData(slot->inPagesCap * sizeof(ZizhanVpuPhysRange)));
        slot->decPages = static_cast<ZizhanVpuPhysRange *>(
            IOMallocData(slot->decPagesCap * sizeof(ZizhanVpuPhysRange)));
        slot->iovaSpans = static_cast<ZizhanVpuIovaPhysSpan *>(
            IOMallocData(slot->spanCap * sizeof(ZizhanVpuIovaPhysSpan)));
        slot->smmuRanges = static_cast<ArmSmmu4KRange *>(
            IOMallocData(slot->spanCap * sizeof(ArmSmmu4KRange)));
        if (!slot->annexbScratch || !slot->inPages || !slot->decPages ||
            !slot->iovaSpans || !slot->smmuRanges) {
            break;
        }

        if (!slot->inputRingBuf.allocate(ZIZHAN_VPU_INPUT_RING_BYTES, false, false, false, true) ||
            !slot->sharedRawBuf.allocate(ZIZHAN_VPU_SHARED_RAW_BYTES, false, false, false, true) ||
            !slot->decodeBuf.allocate(slot->layout.decode_backing_bytes, false, true, false, false)) {
            break;
        }
        bzero(slot->inputRingBuf.va, ZIZHAN_VPU_INPUT_RING_BYTES);
        bzero(slot->sharedRawBuf.va, ZIZHAN_VPU_SHARED_RAW_BYTES);
        cleanToPoc(slot->inputRingBuf.va, ZIZHAN_VPU_INPUT_RING_BYTES);

        if (!slot->inputRingBuf.extractPages(slot->inPages, slot->inPagesCap, &slot->inPageCount) ||
            !slot->decodeBuf.extractPages(slot->decPages, slot->decPagesCap, &slot->decPageCount) ||
            zizhan_vpu_multi_build_iova_spans(
                &slot->layout,
                slot->inPages, slot->inPageCount,
                slot->decPages, slot->decPageCount,
                slot->iovaSpans, static_cast<uint32_t>(slot->spanCap),
                &slot->spanCount) != 0) {
            break;
        }

        for (uint32_t i = 0u; i < slot->spanCount; ++i) {
            slot->smmuRanges[i] = {
                slot->iovaSpans[i].iova,
                slot->iovaSpans[i].pa,
                slot->iovaSpans[i].bytes,
                ArmSmmu4KRead | ArmSmmu4KWrite,
                0u,
                2u
            };
        }

        if (!mapSessionSmmuLocked(gHw, slot)) {
            rc = ZIZHAN_VPU_STATUS_ERR_HW_BOOT;
            break;
        }

        ZizhanVpuMultiIo io{};
        fillMultiIoLocked(gHw, &io);
        rc = zizhan_vpu_multi_open(
            &slot->multi, slot->sessionId, in->codec, in->width, in->height,
            in->flags, &io, &slot->layout);
    } while (false);

    if (rc != ZIZHAN_VPU_STATUS_OK) {
        closeSlotLocked(freeIdx, true);
        IOLockUnlock(gVpuLock);
        return rc;
    }

    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    out->session_id = slot->sessionId;
    out->ring_bytes = ZIZHAN_VPU_INPUT_RING_BYTES;
    out->max_frame_bytes = ZIZHAN_VPU_INPUT_SLOT_BYTES;
    out->hw_pm_state = __atomic_load_n(&gPmPhase, __ATOMIC_ACQUIRE);
    out->session_iova_base = slot->layout.iova_base;
    IOLockUnlock(gVpuLock);
    return ZIZHAN_VPU_STATUS_OK;
}

static VpuSessionSlot *findOwnedSlotLocked(void *ownerTag, uint32_t sessionId) {
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MAX_HW_SESSIONS; ++i) {
        if (gSessions[i] && gSessions[i]->inUse &&
            gSessions[i]->owner == ownerTag && gSessions[i]->sessionId == sessionId) {
            return gSessions[i];
        }
    }
    return nullptr;
}

} // namespace

class ZizhanVpuService : public IOService {
    OSDeclareDefaultStructors(ZizhanVpuService)
public:
    bool startService() {
        setProperty("NativeSandboxGrantProcess", ZIZHAN_VPU_SANDBOX_GRANT_LIST);
        setProperty("IOUserClientClass", ZIZHAN_VPU_USERCLIENT_CLASS);
        registerService();
        return true;
    }
};
OSDefineMetaClassAndStructors(ZizhanVpuService, IOService)

class ZizhanVpuUserClient : public IOUserClient {
    OSDeclareDefaultStructors(ZizhanVpuUserClient)
    uint32_t lastOpenedSessionId = 0u;

public:
    bool initWithTask(task_t owningTask, void *securityToken, UInt32 type, OSDictionary *properties) override {
        if (!IOUserClient::initWithTask(owningTask, securityToken, type, properties)) {
            return false;
        }
        lastOpenedSessionId = 0u;
        return true;
    }

    bool start(IOService *provider) override {
        if (!OSDynamicCast(ZizhanVpuService, provider) || !IOUserClient::start(provider)) {
            return false;
        }
        return true;
    }

    void closeOwnedSessions() {
        zizhan_vpu_kern_close_owner(this);
        lastOpenedSessionId = 0u;
    }

    IOReturn clientClose() override {
        closeOwnedSessions();
        terminate();
        return kIOReturnSuccess;
    }

    void stop(IOService *provider) override {
        closeOwnedSessions();
        IOUserClient::stop(provider);
    }

    IOReturn clientMemoryForType(UInt32 type, IOOptionBits *options, IOMemoryDescriptor **memory) override {
        if (!options || !memory || !gVpuLock) {
            return kIOReturnBadArgument;
        }
        const uint32_t memKind = type & 0xffu;
        const uint32_t wantSid = (type >> 8);
        if (memKind != kZizhanVpuMemInputRing && memKind != kZizhanVpuMemSharedRawOut) {
            return kIOReturnBadArgument;
        }

        IOReturn ret = kIOReturnNotFound;
        IOLockLock(gVpuLock);
        const uint32_t targetSid = (wantSid != 0u) ? wantSid : lastOpenedSessionId;
        VpuSessionSlot *s = findOwnedSlotLocked(this, targetSid);
        if (s) {
            IOBufferMemoryDescriptor *d =
                (memKind == kZizhanVpuMemInputRing) ? s->inputRingBuf.desc : s->sharedRawBuf.desc;
            if (d) {
                d->retain();
                *options = 0u;
                *memory = d;
                ret = kIOReturnSuccess;
            }
        }
        IOLockUnlock(gVpuLock);
        return ret;
    }

    IOReturn handleOpenSession(const ZizhanVpuOpenArgs *in, ZizhanVpuOpenOut *out) {
        const int rc = openSessionCore(in, this, out);
        if (rc == ZIZHAN_VPU_STATUS_OK) {
            lastOpenedSessionId = out->session_id;
        }
        return statusToIoReturn(rc);
    }

    IOReturn handleConfigure(const ZizhanVpuConfigArgs *in, uint64_t *outMinBufs) {
        uint32_t minB = 0u;
        const int rc = zizhan_vpu_kern_configure(this, in, &minB);
        *outMinBufs = minB;
        return statusToIoReturn(rc);
    }

    IOReturn handleDecodeFrame(const ZizhanVpuDecodeArgs *in, ZizhanVpuDecodeOut *out) {
        const int sliceRc = zizhan_vpu_validate_ring_slice(
            in->ring_offset, in->bitstream_bytes, ZIZHAN_VPU_INPUT_RING_BYTES, in->flags);
        if (sliceRc != ZIZHAN_VPU_STATUS_OK) {
            return statusToIoReturn(sliceRc);
        }

        IOLockLock(gVpuLock);
        VpuSessionSlot *slot = findOwnedSlotLocked(this, in->session_id);
        if (!slot || !gHw || !gHw->hfiInitialized) {
            IOLockUnlock(gVpuLock);
            return slot ? kIOReturnNotReady : kIOReturnNotFound;
        }

        int zcStaged = 0;
        if (in->dst_iosurface_id != 0u) {
            const int src = stageIosurfaceLocked(slot, in->dst_iosurface_id, &zcStaged);
            if (src != ZIZHAN_VPU_STATUS_OK) {
                IOLockUnlock(gVpuLock);
                return statusToIoReturn(src);
            }
            if (zcStaged == 0 && slot->multi.zero_copy_mode != 0) {
                ZizhanVpuMultiIo fbIo{};
                fillMultiIoLocked(gHw, &fbIo);
                (void)zizhan_vpu_multi_disable_zero_copy(
                    &slot->multi, &fbIo, &slot->layout,
                    reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va));
            }
        }

        const uint64_t t0 = nowUs();
        const uint8_t *userBs = slot->inputRingBuf.va + in->ring_offset;
        ZizhanVpuMultiIo io{};
        fillMultiIoLocked(gHw, &io);
        if (in->timeout_ms > 0u) {
            const uint32_t capped = (in->timeout_ms <= 5000u) ? in->timeout_ms : 5000u;
            io.frame_poll_limit = capped + 8u;
        }

        const uint64_t prevIn = slot->multi.frames_in;
        const uint64_t prevOut = slot->multi.frames_out;
        const uint64_t prevDrop = slot->multi.frames_dropped;

        /* [P0-1] Input slot is flushed to PoC via io.clean_poc strictly BEFORE HFI_CMD_BUFFER */
        int rc = zizhan_vpu_multi_decode_frame(
            &slot->multi, in, userBs,
            slot->annexbScratch, kAnnexbScratchBytes,
            &io, &slot->layout,
            reinterpret_cast<volatile uint8_t *>(slot->inputRingBuf.va),
            reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va),
            slot->sharedRawBuf.va, slot->sharedRawBuf.len,
            out);

        if (rc == ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE) {
            if (evictSessionSurfaceCacheLocked(slot, true)) {
                rc = ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
                out->status = rc;
            }
        } else if (rc == ZIZHAN_VPU_STATUS_OK && (out->out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
            if ((out->out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u) {
                finalizeZeroCopyOutputLocked(slot, out);
            } else if (in->dst_iosurface_id != 0u) {
                const int brc = bounceCopyToIosurfaceLocked(slot, in->dst_iosurface_id, out);
                if (brc != ZIZHAN_VPU_STATUS_OK) {
                    rc = brc;
                    out->status = brc;
                } else {
                    out->out_flags = (out->out_flags & ~ZIZHAN_VPU_OUT_FLAG_SHARED_RAW) |
                                     ZIZHAN_VPU_OUT_FLAG_BOUNCE_COPY;
                }
            }
        }

        const uint64_t dt = nowUs() - t0;
        out->decode_lat_us = (dt > 0xffffffffULL) ? 0xffffffffu : static_cast<uint32_t>(dt);
        gLastDecodeLatUs = out->decode_lat_us;
        gTotalFramesIn += (slot->multi.frames_in - prevIn);
        gTotalFramesOut += (slot->multi.frames_out - prevOut);
        gTotalFramesDropped += (slot->multi.frames_dropped - prevDrop);

        if (slot->multi.hfi.hfi_error_code != 0u) {
            gLastHfiErr = slot->multi.hfi.hfi_error_code;
            const volatile uint8_t *sfrBase =
                reinterpret_cast<const volatile uint8_t *>(gHw->queueBuf.va) + ZIZHAN_IRIS_SFR_OFFSET;
            zizhan_vpu_extract_sfr_tail(sfrBase, gHw->fwVersion, gLastSfrTail);
        }
        IOLockUnlock(gVpuLock);
        return statusToIoReturn(rc);
    }

    IOReturn handleFlush(const ZizhanVpuFlushArgs *in, ZizhanVpuFlushOut *out) {
        IOLockLock(gVpuLock);
        VpuSessionSlot *slot = findOwnedSlotLocked(this, in->session_id);
        if (!slot || !gHw || !gHw->hfiInitialized) {
            IOLockUnlock(gVpuLock);
            return slot ? kIOReturnNotReady : kIOReturnNotFound;
        }

        const uint64_t prevOut = slot->multi.frames_out;
        ZizhanVpuMultiIo io{};
        fillMultiIoLocked(gHw, &io);
        int rc = zizhan_vpu_multi_flush(
            &slot->multi, in, &io, &slot->layout,
            reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va),
            slot->sharedRawBuf.va, slot->sharedRawBuf.len,
            out);
        if (rc == ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE) {
            if (evictSessionSurfaceCacheLocked(slot, true)) {
                rc = ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
                out->status = rc;
            }
        }
        gTotalFramesOut += (slot->multi.frames_out - prevOut);
        IOLockUnlock(gVpuLock);
        return statusToIoReturn(rc);
    }

    IOReturn handleCloseSession(uint32_t sessionId) {
        IOLockLock(gVpuLock);
        for (uint32_t i = 0u; i < ZIZHAN_VPU_MAX_HW_SESSIONS; ++i) {
            if (gSessions[i] && gSessions[i]->inUse &&
                gSessions[i]->owner == this && gSessions[i]->sessionId == sessionId) {
                closeSlotLocked(i, true);
                if (lastOpenedSessionId == sessionId) {
                    lastOpenedSessionId = 0u;
                }
                IOLockUnlock(gVpuLock);
                return kIOReturnSuccess;
            }
        }
        IOLockUnlock(gVpuLock);
        return kIOReturnNotFound;
    }

    IOReturn handleQueryStats(uint32_t sessionId, ZizhanVpuStatsOut *out) {
        zizhan_vpu_mem_zero_local(out, sizeof(*out));
        IOLockLock(gVpuLock);
        out->abi_version = ZIZHAN_VPU_ABI_VERSION;
        out->pm_state = __atomic_load_n(&gPmPhase, __ATOMIC_ACQUIRE);
        out->active_sessions = gPmTracker.active_sessions;
        out->sleep_busy = __atomic_load_n(&gSleepBusy, __ATOMIC_ACQUIRE);
        out->hw_power_ons = gHwPowerOns;
        out->hw_power_offs = gHwPowerOffs;
        out->autosuspend_offs = gAutosuspendOffs;
        out->sleep_preempt_offs = gSleepPreemptOffs;
        out->frames_in = gTotalFramesIn;
        out->frames_out = gTotalFramesOut;
        out->frames_dropped = gTotalFramesDropped;
        out->zero_copy_frames = gZeroCopyFrames;
        out->bounce_copy_frames = gBounceCopyFrames;
        out->pas_shutdown_x0 = gLastPasShutdownX0;
        out->smmu_bank = gLastSmmuBank;
        out->smmu_slot_ns = gLastSmmuSlotNs;
        out->smmu_slot_pixel = gLastSmmuSlotPixel;
        out->smmu_quarantined = isSmmuQuarantined() ? 1u : 0u;
        out->last_smmu_fsr = gLastSmmuFsr;
        out->last_hfi_err = gLastHfiErr;
        out->irq_count = __atomic_load_n(&gIrqCount, __ATOMIC_ACQUIRE);
        out->last_decode_lat_us = gLastDecodeLatUs;
        out->idle_timer_armed = static_cast<uint32_t>(gPmTracker.idle_timer_armed);

        if (sessionId != 0u) {
            for (uint32_t i = 0u; i < ZIZHAN_VPU_MAX_HW_SESSIONS; ++i) {
                if (gSessions[i] && gSessions[i]->inUse && gSessions[i]->sessionId == sessionId) {
                    out->frames_in = gSessions[i]->multi.frames_in;
                    out->frames_out = gSessions[i]->multi.frames_out;
                    out->frames_dropped = gSessions[i]->multi.frames_dropped;
                    break;
                }
            }
        }
        for (size_t i = 0u; i + 1u < sizeof(out->sfr_tail) && gLastSfrTail[i] != '\0'; ++i) {
            out->sfr_tail[i] = gLastSfrTail[i];
        }
        IOLockUnlock(gVpuLock);
        return kIOReturnSuccess;
    }

    IOReturn externalMethod(uint32_t selector,
                            IOExternalMethodArguments *args,
                            IOExternalMethodDispatch *,
                            OSObject *,
                            void *) override {
        if (!args || !gVpuLock) {
            return kIOReturnBadArgument;
        }
        const int shapeRc = zizhan_vpu_validate_selector_io(
            selector,
            args->scalarInputCount,
            args->structureInputSize,
            args->scalarOutputCount,
            args->structureOutputSize);
        if (shapeRc != ZIZHAN_VPU_STATUS_OK) {
            return statusToIoReturn(shapeRc);
        }

        switch (selector) {
        case ZizhanVpuSelOpenSession:
            if (!args->structureInput || !args->structureOutput) {
                return kIOReturnBadArgument;
            }
            return handleOpenSession(
                static_cast<const ZizhanVpuOpenArgs *>(args->structureInput),
                static_cast<ZizhanVpuOpenOut *>(args->structureOutput));

        case ZizhanVpuSelConfigure: {
            if (!args->structureInput || !args->scalarOutput) {
                return kIOReturnBadArgument;
            }
            uint64_t minBufs = 0ULL;
            const IOReturn kr = handleConfigure(
                static_cast<const ZizhanVpuConfigArgs *>(args->structureInput), &minBufs);
            args->scalarOutput[0] = minBufs;
            return kr;
        }

        case ZizhanVpuSelDecodeFrame:
            if (!args->structureInput || !args->structureOutput) {
                return kIOReturnBadArgument;
            }
            return handleDecodeFrame(
                static_cast<const ZizhanVpuDecodeArgs *>(args->structureInput),
                static_cast<ZizhanVpuDecodeOut *>(args->structureOutput));

        case ZizhanVpuSelFlush:
            if (!args->structureInput || !args->structureOutput) {
                return kIOReturnBadArgument;
            }
            return handleFlush(
                static_cast<const ZizhanVpuFlushArgs *>(args->structureInput),
                static_cast<ZizhanVpuFlushOut *>(args->structureOutput));

        case ZizhanVpuSelCloseSession:
            if (!args->scalarInput) {
                return kIOReturnBadArgument;
            }
            return handleCloseSession(static_cast<uint32_t>(args->scalarInput[0]));

        case ZizhanVpuSelQueryStats:
            if (!args->scalarInput || !args->structureOutput) {
                return kIOReturnBadArgument;
            }
            return handleQueryStats(
                static_cast<uint32_t>(args->scalarInput[0]),
                static_cast<ZizhanVpuStatsOut *>(args->structureOutput));

        default:
            return kIOReturnUnsupported;
        }
    }
};
OSDefineMetaClassAndStructors(ZizhanVpuUserClient, IOUserClient)

extern "C" int zizhan_vpu_service_ensure_ready(void) {
    if (gServiceInstance != nullptr) {
        return 0;
    }
    uint32_t svcArg = 1u;
    uint32_t probeArg = 0u;
    const int hasSvc = PE_parse_boot_argn("zizhan_vpu_service", &svcArg, sizeof(svcArg)) ? 1 : 0;
    const int hasProbe = PE_parse_boot_argn("zizhan_vpu_probe", &probeArg, sizeof(probeArg)) ? 1 : 0;
    if (zizhan_vpu_service_gate(hasSvc, svcArg, hasProbe, probeArg) == 0) {
        return -1;
    }
    if (!boardIsZizhan()) {
        IOLog("ZIZHAN_VPU_SERVICE: SKIP foreign-board\n");
        return -1;
    }

    gVpuLock = IOLockAlloc();
    gIrqLock = IOSimpleLockAlloc();
    gWorkLoop = IOWorkLoop::workLoop();
    if (!gVpuLock || !gIrqLock || !gWorkLoop) {
        IOLog("ZIZHAN_VPU_SERVICE: FAIL alloc-lock-or-workloop\n");
        return -1;
    }
    zizhan_vpu_pm_init(&gPmTracker, ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS);

    void *h = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!h) {
        IOLog("ZIZHAN_VPU_SERVICE: FAIL preModLoad\n");
        return -1;
    }
    ZizhanVpuServiceStaticInit();
    if (OSMetaClass::postModLoad(h) != 0) {
        IOLog("ZIZHAN_VPU_SERVICE: FAIL postModLoad\n");
        return -1;
    }

    ZizhanVpuService *svc = OSTypeAlloc(ZizhanVpuService);
    if (!svc || !svc->init() || !svc->attach(IOService::getPlatform()) ||
        !svc->start(IOService::getPlatform())) {
        if (svc) {
            if (svc->getProvider()) {
                svc->detach(IOService::getPlatform());
            }
            svc->release();
        }
        IOLog("ZIZHAN_VPU_SERVICE: FAIL attach-start\n");
        return -1;
    }

    gIdleTimer = IOTimerEventSource::timerEventSource(svc, idleTimerFired);
    if (!gIdleTimer || gWorkLoop->addEventSource(gIdleTimer) != kIOReturnSuccess) {
        svc->detach(IOService::getPlatform());
        svc->release();
        IOLog("ZIZHAN_VPU_SERVICE: FAIL timer-source\n");
        return -1;
    }

    (void)svc->startService();
    gServiceInstance = svc;
    svc->release(); /* Retained by IOPlatformExpert attachment */
    IOLog("ZIZHAN_VPU_SERVICE: published class=%s pm_state=OFF idle_ms=%u max_sess=%u\n",
          ZIZHAN_VPU_SERVICE_CLASS, ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS, ZIZHAN_VPU_MAX_HW_SESSIONS);
    return 0;
}

extern "C" void zizhan_vpu_service_start(void) {
    uint32_t svcArg = 1u;
    uint32_t probeArg = 0u;
    const int hasSvc = PE_parse_boot_argn("zizhan_vpu_service", &svcArg, sizeof(svcArg)) ? 1 : 0;
    const int hasProbe = PE_parse_boot_argn("zizhan_vpu_probe", &probeArg, sizeof(probeArg)) ? 1 : 0;
    if (zizhan_vpu_service_gate(hasSvc, svcArg, hasProbe, probeArg) == 0) {
        return;
    }
    (void)zizhan_vpu_service_ensure_ready();
}

extern "C" int zizhan_vpu_kern_open_session(const ZizhanVpuOpenArgs *in,
                                            void *owner_tag,
                                            ZizhanVpuOpenOut *out) {
    return openSessionCore(in, owner_tag, out);
}

extern "C" int zizhan_vpu_kern_configure(void *owner_tag,
                                         const ZizhanVpuConfigArgs *in,
                                         uint32_t *out_min_bufs) {
    if (!in || !out_min_bufs || !gVpuLock) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, in->session_id);
    if (!slot || !gHw || !gHw->hfiInitialized) {
        IOLockUnlock(gVpuLock);
        return slot ? ZIZHAN_VPU_STATUS_ERR_BAD_STATE : ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }
    ZizhanVpuMultiIo io{};
    fillMultiIoLocked(gHw, &io);
    io.owner_aborted = slot->ownerAbortFn;
    io.owner_abort_ctx = slot->ownerAbortCtx;
    const int rc = zizhan_vpu_multi_configure(
        &slot->multi, in, &io, &slot->layout,
        reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va), out_min_bufs);
    IOLockUnlock(gVpuLock);
    return rc;
}

extern "C" int zizhan_vpu_kern_update_nal_params(void *owner_tag,
                                                 uint32_t session_id,
                                                 uint32_t width,
                                                 uint32_t height,
                                                 uint32_t nal_format,
                                                 const uint8_t *extradata,
                                                 uint32_t extradata_bytes) {
    if (!gVpuLock || (extradata_bytes > 0u && !extradata) ||
        extradata_bytes > ZIZHAN_VPU_EXTRADATA_MAX_BYTES) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    if (!slot || !gHw || !gHw->hfiInitialized) {
        IOLockUnlock(gVpuLock);
        return slot ? ZIZHAN_VPU_STATUS_ERR_BAD_STATE : ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }

    /* [Gate B 6.0] When 22H374 switches CMFormatDescription dimensions in-place on an already
     * streaming session ('dcan' -> 'dfin' -> 'dfrm(fdsc)'), perform a zero-allocation in-slot
     * HFI session reset (STOP+CLOSE -> evict old MiniIOSurface SMMU entries & reset nextSurfIova ->
     * OPEN+CONFIGURE on a fresh HFI session_id while keeping slot->sessionId, 180 MiB DMA buffers,
     * base SMMU mappings, and PM active_sessions untouched) so the new resolution enters cleanly
     * via the deterministic FirstIpsc zero-copy path without mid-stream OPSC/Backward stalls! */
    if (slot->multi.hfi.output_started != 0 &&
        width >= ZIZHAN_VPU_MIN_DIM && width <= slot->layout.max_coded_width &&
        height >= ZIZHAN_VPU_MIN_DIM && height <= slot->layout.max_coded_height &&
        (width != slot->multi.hfi.crop_width || height != slot->multi.hfi.crop_height)) {
        auto *reinitCfg = static_cast<ZizhanVpuConfigArgs *>(
            IOMallocData(sizeof(ZizhanVpuConfigArgs)));
        if (!reinitCfg) {
            IOLockUnlock(gVpuLock);
            return ZIZHAN_VPU_STATUS_ERR_NO_MEMORY;
        }
        const uint32_t slotIdx = slot->slotIndex;
        const uint32_t savedCodec = slot->multi.abi_codec;
        const uint32_t savedPixFmt = slot->multi.pixel_format;
        const uint32_t savedOrder = slot->multi.output_order;
        const uint32_t openFlags =
            (savedOrder == ZIZHAN_VPU_ORDER_DECODE) ? ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER : 0u;

        ZizhanVpuMultiIo closeIo{};
        fillMultiIoLocked(gHw, &closeIo, false);
        int usePreemptCb = 0;
        uint32_t closePolls = kCmdPollLimit;
        zizhan_vpu_close_select_io_policy(
            __atomic_load_n(&gSleepPreemptDeadlineMs, __ATOMIC_ACQUIRE),
            zizhan_sleep_in_progress(),
            kCmdPollLimit,
            kSleepCmdPollLimit,
            &usePreemptCb,
            &closePolls);
        closeIo.sleep_in_progress = (usePreemptCb != 0) ? sleepPreemptExpiredCb : nullptr;
        closeIo.owner_aborted = nullptr;
        closeIo.owner_abort_ctx = nullptr;
        closeIo.cmd_poll_limit = closePolls;

        const int closeRc = zizhan_vpu_multi_close(&slot->multi, &closeIo, &slot->layout);
        if (slot->multi.hfi.hfi_error_code != 0u) {
            gLastHfiErr = slot->multi.hfi.hfi_error_code;
            const volatile uint8_t *sfrBase =
                reinterpret_cast<const volatile uint8_t *>(gHw->queueBuf.va) + ZIZHAN_IRIS_SFR_OFFSET;
            zizhan_vpu_extract_sfr_tail(sfrBase, gHw->fwVersion, gLastSfrTail);
        }
        bool otherActive = false;
        for (uint32_t j = 0u; j < ZIZHAN_VPU_MAX_HW_SESSIONS; ++j) {
            if (j != slotIdx && gSessions[j] && gSessions[j]->inUse) {
                otherActive = true;
                break;
            }
        }
        const int faultAct = zizhan_vpu_close_fault_action(
            closeRc,
            slot->multi.hfi.sys_error,
            watchdogFiredCb(nullptr),
            otherActive ? 1 : 0);
        if (faultAct != ZIZHAN_VPU_CLOSE_FAULT_NONE) {
            IOFreeData(reinitCfg, sizeof(ZizhanVpuConfigArgs));
            closeSlotLocked(slotIdx, true, (closeRc < 0) ? closeRc : ZIZHAN_VPU_STATUS_ERR_HFI_SESSION);
            IOLockUnlock(gVpuLock);
            return (closeRc < 0) ? closeRc : ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        if (evictSessionSurfaceCacheLocked(slot, true)) {
            IOFreeData(reinitCfg, sizeof(ZizhanVpuConfigArgs));
            closeSlotLocked(slotIdx, true);
            IOLockUnlock(gVpuLock);
            return ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
        }

        bzero(slot->inputRingBuf.va, ZIZHAN_VPU_INPUT_RING_BYTES);
        cleanToPoc(slot->inputRingBuf.va, ZIZHAN_VPU_INPUT_RING_BYTES);

        uint32_t newHfiSid = gNextSessionId++;
        if (newHfiSid == 0u) {
            newHfiSid = gNextSessionId++;
        }
        ZizhanVpuMultiIo io{};
        fillMultiIoLocked(gHw, &io);
        io.owner_aborted = slot->ownerAbortFn;
        io.owner_abort_ctx = slot->ownerAbortCtx;

        int rrc = zizhan_vpu_multi_open(
            &slot->multi, newHfiSid, savedCodec,
            ZIZHAN_VPU_MAX_WIDTH, ZIZHAN_VPU_MAX_HEIGHT,
            openFlags, &io, &slot->layout);
        if (rrc == ZIZHAN_VPU_STATUS_OK) {
            bzero(reinitCfg, sizeof(*reinitCfg));
            reinitCfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
            reinitCfg->session_id = newHfiSid;
            reinitCfg->nal_format = nal_format;
            reinitCfg->pixel_format = savedPixFmt;
            reinitCfg->output_order = savedOrder;
            reinitCfg->width = width;
            reinitCfg->height = height;
            reinitCfg->extradata_bytes = extradata_bytes;
            if (extradata_bytes > 0u) {
                zizhan_vpu_mem_copy_local(reinitCfg->extradata, extradata, extradata_bytes);
            }
            uint32_t minBufs = 0u;
            rrc = zizhan_vpu_multi_configure(
                &slot->multi, reinitCfg, &io, &slot->layout,
                reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va), &minBufs);
        }
        IOFreeData(reinitCfg, sizeof(ZizhanVpuConfigArgs));
        if (rrc != ZIZHAN_VPU_STATUS_OK) {
            closeSlotLocked(slotIdx, true);
        }
        IOLockUnlock(gVpuLock);
        return rrc;
    }

    const int rc = zizhan_vpu_nal_configure(
        &slot->multi.nal, slot->multi.abi_codec, nal_format, extradata, extradata_bytes);
    if (rc == ZIZHAN_VPU_STATUS_OK &&
        slot->multi.hfi.output_started == 0 &&
        slot->multi.hfi.ipsc_received == 0 &&
        width >= ZIZHAN_VPU_MIN_DIM && width <= slot->layout.max_coded_width &&
        height >= ZIZHAN_VPU_MIN_DIM && height <= slot->layout.max_coded_height) {
        const uint32_t srcAlign = (slot->multi.abi_codec == ZIZHAN_VPU_CODEC_HEVC) ? 32u : 16u;
        slot->multi.hfi.src_width = zizhan_vpu_align_u32(width, srcAlign);
        slot->multi.hfi.src_height = zizhan_vpu_align_u32(height, srcAlign);
        slot->multi.hfi.dst_width = zizhan_vpu_align_u32(slot->multi.hfi.src_width, 128u);
        slot->multi.hfi.dst_height = zizhan_vpu_align_u32(slot->multi.hfi.src_height, 32u);
        slot->multi.hfi.crop_left = 0u;
        slot->multi.hfi.crop_top = 0u;
        slot->multi.hfi.crop_width = width;
        slot->multi.hfi.crop_height = height;
    }
    IOLockUnlock(gVpuLock);
    return rc;
}

extern "C" void zizhan_vpu_kern_set_owner_abort(void *owner_tag,
                                                uint32_t session_id,
                                                int (*abort_fn)(void *),
                                                void *abort_ctx) {
    if (!gVpuLock || session_id == 0u) {
        return;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    if (slot) {
        slot->ownerAbortFn = abort_fn;
        slot->ownerAbortCtx = abort_ctx;
    }
    IOLockUnlock(gVpuLock);
}

extern "C" void zizhan_vpu_kern_wake_waiters(void) {
    __atomic_fetch_add(&gIrqCount, 1u, __ATOMIC_RELEASE);
    thread_wakeup(reinterpret_cast<event_t>(const_cast<uint32_t *>(&gIrqCount)));
}

extern "C" int zizhan_vpu_kern_stage_iosurface(void *owner_tag,
                                               uint32_t session_id,
                                               uint32_t iosurface_id,
                                               int *out_zero_copy_ok) {
    if (!out_zero_copy_ok || !gVpuLock) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    if (!slot || !gHw || !gHw->hfiInitialized) {
        IOLockUnlock(gVpuLock);
        return slot ? ZIZHAN_VPU_STATUS_ERR_BAD_STATE : ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }
    const int rc = stageIosurfaceLocked(slot, iosurface_id, out_zero_copy_ok);
    IOLockUnlock(gVpuLock);
    return rc;
}

extern "C" int zizhan_vpu_kern_disable_zero_copy(void *owner_tag, uint32_t session_id) {
    if (!gVpuLock) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    if (!slot || !gHw || !gHw->hfiInitialized) {
        IOLockUnlock(gVpuLock);
        return slot ? ZIZHAN_VPU_STATUS_ERR_BAD_STATE : ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }
    ZizhanVpuMultiIo io{};
    fillMultiIoLocked(gHw, &io);
    const int rc = zizhan_vpu_multi_disable_zero_copy(
        &slot->multi, &io, &slot->layout,
        reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va));
    IOLockUnlock(gVpuLock);
    return rc;
}

extern "C" uint32_t zizhan_vpu_kern_pop_aborted_zc_sids(void *owner_tag,
                                                        uint32_t session_id,
                                                        uint32_t *out_sids,
                                                        uint32_t max_sids) {
    if (!gVpuLock || !out_sids || max_sids == 0u) {
        return 0u;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    uint32_t popped = 0u;
    if (slot) {
        while (popped < max_sids && slot->multi.aborted_zc_count > 0u) {
            out_sids[popped++] = slot->multi.aborted_zc_sids[0];
            for (uint32_t k = 1u; k < slot->multi.aborted_zc_count; ++k) {
                slot->multi.aborted_zc_sids[k - 1u] = slot->multi.aborted_zc_sids[k];
            }
            slot->multi.aborted_zc_count--;
        }
    }
    IOLockUnlock(gVpuLock);
    return popped;
}

extern "C" int zizhan_vpu_kern_decode_bitstream(void *owner_tag,
                                                uint32_t session_id,
                                                uint32_t flags,
                                                uint64_t frame_id,
                                                int64_t pts_us,
                                                const uint8_t *bitstream,
                                                uint32_t bitstream_bytes,
                                                uint32_t timeout_ms,
                                                ZizhanVpuDecodeOut *out) {
    if (!out || !gVpuLock || bitstream_bytes > ZIZHAN_VPU_INPUT_SLOT_BYTES ||
        (bitstream_bytes > 0u && !bitstream)) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    if (!slot || !gHw || !gHw->hfiInitialized) {
        IOLockUnlock(gVpuLock);
        return slot ? ZIZHAN_VPU_STATUS_ERR_BAD_STATE : ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }

    const uint64_t t0 = nowUs();
    ZizhanVpuDecodeArgs dArgs{};
    dArgs.session_id = session_id;
    dArgs.flags = flags;
    dArgs.frame_id = frame_id;
    dArgs.pts_us = pts_us;
    dArgs.bitstream_bytes = bitstream_bytes;
    dArgs.timeout_ms = timeout_ms;

    ZizhanVpuMultiIo io{};
    fillMultiIoLocked(gHw, &io);
    io.owner_aborted = slot->ownerAbortFn;
    io.owner_abort_ctx = slot->ownerAbortCtx;
    if (timeout_ms > 0u) {
        const uint32_t capped = (timeout_ms <= 5000u) ? timeout_ms : 5000u;
        io.frame_poll_limit = capped + 8u;
    }

    const uint64_t prevIn = slot->multi.frames_in;
    const uint64_t prevOut = slot->multi.frames_out;
    const uint64_t prevDrop = slot->multi.frames_dropped;

    int rc = zizhan_vpu_multi_decode_frame(
        &slot->multi, &dArgs, bitstream,
        slot->annexbScratch, kAnnexbScratchBytes,
        &io, &slot->layout,
        reinterpret_cast<volatile uint8_t *>(slot->inputRingBuf.va),
        reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va),
        slot->sharedRawBuf.va, slot->sharedRawBuf.len,
        out);

    if (rc == ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE) {
        if (evictSessionSurfaceCacheLocked(slot, true)) {
            rc = ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
            out->status = rc;
        }
    } else if (rc == ZIZHAN_VPU_STATUS_OK && (out->out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u) {
        finalizeZeroCopyOutputLocked(slot, out);
    }

    const uint64_t dt = nowUs() - t0;
    out->decode_lat_us = (dt > 0xffffffffULL) ? 0xffffffffu : static_cast<uint32_t>(dt);
    gLastDecodeLatUs = out->decode_lat_us;
    gTotalFramesIn += (slot->multi.frames_in - prevIn);
    gTotalFramesOut += (slot->multi.frames_out - prevOut);
    gTotalFramesDropped += (slot->multi.frames_dropped - prevDrop);

    if (slot->multi.hfi.hfi_error_code != 0u) {
        gLastHfiErr = slot->multi.hfi.hfi_error_code;
        const volatile uint8_t *sfrBase =
            reinterpret_cast<const volatile uint8_t *>(gHw->queueBuf.va) + ZIZHAN_IRIS_SFR_OFFSET;
        zizhan_vpu_extract_sfr_tail(sfrBase, gHw->fwVersion, gLastSfrTail);
    }
    if (rc < 0 &&
        rc != ZIZHAN_VPU_STATUS_ERR_NOT_FOUND &&
        rc != ZIZHAN_VPU_STATUS_ERR_SLEEPING &&
        rc != ZIZHAN_VPU_STATUS_ERR_ABORTED &&
        !slot->loggedDecodeFail) {
        slot->loggedDecodeFail = true;
        IOLog("ZIZHAN_VPU_SERVICE: decode FAIL sess=%u fid=%llu rc=%d hfi=0x%x pkt=0x%x out=%d qraw=%u zc=%d sfr=\"%.36s\"\n",
              session_id, static_cast<unsigned long long>(frame_id), rc,
              slot->multi.hfi.hfi_error_code, slot->multi.hfi.last_rx_pkt_type,
              slot->multi.hfi.output_started, slot->multi.hfi.queued_raw_count,
              slot->multi.zero_copy_mode, gLastSfrTail);
    }
    IOLockUnlock(gVpuLock);
    return rc;
}

extern "C" int zizhan_vpu_kern_drain_step(void *owner_tag,
                                          uint32_t session_id,
                                          uint32_t timeout_ms,
                                          ZizhanVpuDecodeOut *out,
                                          int *out_done) {
    if (!out || !out_done || !gVpuLock) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    if (!slot || !gHw || !gHw->hfiInitialized) {
        IOLockUnlock(gVpuLock);
        return slot ? ZIZHAN_VPU_STATUS_ERR_BAD_STATE : ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }
    const uint64_t prevOut = slot->multi.frames_out;
    ZizhanVpuMultiIo io{};
    fillMultiIoLocked(gHw, &io);
    io.owner_aborted = slot->ownerAbortFn;
    io.owner_abort_ctx = slot->ownerAbortCtx;
    int rc = zizhan_vpu_multi_drain_step(
        &slot->multi, &io, &slot->layout,
        reinterpret_cast<volatile uint8_t *>(slot->decodeBuf.va),
        slot->sharedRawBuf.va, slot->sharedRawBuf.len,
        timeout_ms, out, out_done);
    if (rc == ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE) {
        if (evictSessionSurfaceCacheLocked(slot, true)) {
            rc = ZIZHAN_VPU_STATUS_ERR_QUARANTINED;
            out->status = rc;
        }
    } else if (rc == ZIZHAN_VPU_STATUS_OK && (out->out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u) {
        finalizeZeroCopyOutputLocked(slot, out);
    }
    gTotalFramesOut += (slot->multi.frames_out - prevOut);
    IOLockUnlock(gVpuLock);
    return rc;
}

extern "C" int zizhan_vpu_kern_is_output_started(void *owner_tag, uint32_t session_id) {
    if (!gVpuLock || session_id == 0u) {
        return 0;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    const int started = (slot && slot->multi.hfi.output_started != 0) ? 1 : 0;
    IOLockUnlock(gVpuLock);
    return started;
}

extern "C" int zizhan_vpu_kern_needs_hw_drain(void *owner_tag, uint32_t session_id) {
    if (!gVpuLock || session_id == 0u) {
        return 0;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    const int needs = (slot &&
                       slot->multi.ready_count == 0u &&
                       slot->multi.drain_completed == 0 &&
                       zizhan_vpu_multi_drain_already_idle(&slot->multi) == 0)
                          ? 1
                          : 0;
    IOLockUnlock(gVpuLock);
    return needs;
}

extern "C" int zizhan_vpu_kern_bounce_to_iosurface(void *owner_tag,
                                                   uint32_t session_id,
                                                   uint32_t iosurface_id,
                                                   const ZizhanVpuDecodeOut *dec) {
    if (!dec || !gVpuLock) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    IOLockLock(gVpuLock);
    VpuSessionSlot *slot = findOwnedSlotLocked(owner_tag, session_id);
    if (!slot) {
        IOLockUnlock(gVpuLock);
        return ZIZHAN_VPU_STATUS_ERR_NOT_FOUND;
    }
    const int rc = bounceCopyToIosurfaceLocked(slot, iosurface_id, dec);
    IOLockUnlock(gVpuLock);
    return rc;
}

extern "C" void zizhan_vpu_kern_close_session(void *owner_tag, uint32_t session_id) {
    if (!gVpuLock || session_id == 0u) {
        return;
    }
    IOLockLock(gVpuLock);
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MAX_HW_SESSIONS; ++i) {
        if (gSessions[i] && gSessions[i]->inUse &&
            gSessions[i]->owner == owner_tag && gSessions[i]->sessionId == session_id) {
            closeSlotLocked(i, true);
            break;
        }
    }
    IOLockUnlock(gVpuLock);
}

extern "C" void zizhan_vpu_kern_close_owner(void *owner_tag) {
    if (!gVpuLock || !owner_tag) {
        return;
    }
    IOLockLock(gVpuLock);
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MAX_HW_SESSIONS; ++i) {
        if (gSessions[i] && gSessions[i]->inUse && gSessions[i]->owner == owner_tag) {
            closeSlotLocked(i, true);
        }
    }
    IOLockUnlock(gVpuLock);
}

extern "C" int zizhan_vpu_sleep_busy(void) {
    if (zizhan_vpu_probe_hw_busy() != 0) {
        return 1;
    }
    return __atomic_load_n(&gSleepBusy, __ATOMIC_ACQUIRE) != 0u ? 1 : 0;
}

extern "C" void zizhan_vpu_sleep_preempt(void) {
    if (!gVpuLock) {
        return;
    }
    zizhan_vpu_kern_wake_waiters();
    IOLockLock(gVpuLock);
    if (gIdleTimer) {
        gIdleTimer->cancelTimeout();
    }
    /* [P2-1] Enforce <= ZIZHAN_VPU_SLEEP_PREEMPT_MS (300 ms) session drain cap across WillSleep */
    __atomic_store_n(&gSleepPreemptDeadlineMs,
                     nowMs() + ZIZHAN_VPU_SLEEP_PREEMPT_MS,
                     __ATOMIC_RELEASE);
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MAX_HW_SESSIONS; ++i) {
        if (gSessions[i] && gSessions[i]->inUse) {
            closeSlotLocked(i, false);
        }
    }
    __atomic_store_n(&gSleepPreemptDeadlineMs, 0ULL, __ATOMIC_RELEASE);
    const int act = zizhan_vpu_pm_on_system_sleep(&gPmTracker);
    if (act == ZIZHAN_VPU_PM_ACT_POWER_OFF || gHw != nullptr) {
        powerOffHardwareLocked(true, false);
    } else {
        __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_SLEEP_SUSPENDED, __ATOMIC_RELEASE);
        __atomic_store_n(&gSleepBusy, 0u, __ATOMIC_RELEASE);
    }
    IOLockUnlock(gVpuLock);

    /* [P1-3] Notify active VideoToolbox paravirt sessions strictly outside gVpuLock so they
     * immediately return prefetched CVPixelBufferPool surfaces via Dfub and arm IDR hot reopen. */
    zizhan_vpu_vt_on_sleep_preempt();
}

extern "C" void zizhan_vpu_sleep_wake(void) {
    if (!gVpuLock) {
        return;
    }
    IOLockLock(gVpuLock);
    (void)zizhan_vpu_pm_on_system_wake(&gPmTracker);
    if (!gHw && gPmTracker.active_sessions == 0u) {
        __atomic_store_n(&gPmPhase, ZIZHAN_VPU_PM_OFF, __ATOMIC_RELEASE);
    }
    IOLockUnlock(gVpuLock);
}
