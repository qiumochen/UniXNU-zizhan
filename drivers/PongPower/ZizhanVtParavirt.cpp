/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3..4 (VPU-03b-2..VPU-05): Default-ON AppleVideoToolboxParavirtualizationDriver +
 * AppleVideoToolboxParavirtualizationUserClient (22H374 selectors 0..4, 'vtpv' FigAtom ,ver=4)
 * with MiniIOSurface 128x32=4096 zero-copy NV12 DMA & bounded bounce-copy fallback on top of
 * ZizhanVpuService.
 *
 * Default-ON & safety invariants:
 *   - Enabled by default (zizhan_vpu_vt=1); cleanly disabled (0 RAM, 0 registration, 0 mW) if
 *     explicit zizhan_vpu_vt=0 or zizhan_vpu_service=0 is passed, or when zizhan_vpu_probe != 0
 *     is active without explicit zizhan_vpu_service=1;
 *   - Selector 0 maps guest send buffer and IOSharedDataQueue directly into guest task_t via
 *     IOMemoryDescriptor::createMappingInTask (supporting page-aligned growth up to 16 MiB);
 *   - Selector 3 (fixed 6 scalars: {msgBytes, surfID[0..4]}) copies guest 'vtpv' messages out of
 *     shared memory into kernel heap immediately (eliminating shared-memory TOCTOU races) and
 *     NEVER blocks on Dbuf/Demt guest replies;
 *   - clientClose() / stop() mark fClosing = true and release transport mappings while preserving
 *     IOLocks and scratch buffers until OSObject::free() (0 concurrent UAF on SIGKILL / Jetsam);
 *   - Per-session dedicated kernel worker thread runs Dbuf/Demt outside gVpuLock (acyclic lock
 *     hierarchy: gVtClientsLock -> fClientLock -> s->lock / fQueueLock), cleanly returns held
 *     surfaces via Dfub on WillSleep preemption, drops post-wake non-sync frames, and transparently
 *     reopens ZizhanVpuService on the first IDR/IRAP sync frame. */

#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOSharedDataQueue.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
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
#include <sys/systm.h>

#include "ZizhanVpuService.h"
#include "ZizhanVtPvProto.h"

extern kmod_info_t g_kernel_kmod_info;

extern "C" {
void ZizhanVtParavirtStaticInit(void);
int zizhan_sleep_in_progress(void);
}

class AppleVideoToolboxParavirtualizationDriver;
class AppleVideoToolboxParavirtualizationUserClient;

namespace {

constexpr uint32_t kMaxClientSessions     = 8u;
constexpr uint32_t kMaxRegisteredUuids    = 32u;
constexpr uint32_t kMaxActiveClients      = 16u;
constexpr uint32_t kTargetZcPrefetch      = 4u;
constexpr uint32_t kMaxWorkQueueDepth     = 64u;
constexpr uint32_t kMaxPendingOutMsgs     = 128u;
constexpr size_t   kReplyScratchBytes     = ZIZHAN_VTPV_MAX_HOST_MSG_BYTES;
constexpr size_t   kPlistScratchBytes     = 4096u;
constexpr uint32_t kGuestReplyTimeoutMs   = 1500u;
constexpr uint32_t kVtDfrmTotalBudgetMs   = 1800u; /* Strictly < 2147.5 ms SendAndWaitForReply cap */
constexpr uint32_t kVtDfrmPassMaxMs       = 1000u;
constexpr uint32_t kVtDfrmPassMinMs       = 100u;
constexpr uint32_t kVtWorkKindSleepPreempt = 0x534c5050u; /* 'SLPP' internal worker wakeup */

static uint64_t vtNowMs() {
    uint64_t ns = 0ULL;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000000ULL;
}

static AppleVideoToolboxParavirtualizationDriver *gVtDriverInstance = nullptr;
static IOLock *gVtClientsLock = nullptr;
static AppleVideoToolboxParavirtualizationUserClient *gVtClients[kMaxActiveClients] = {};
static volatile uint64_t gNextGlobalHostReqId = 1ULL;

static bool boardIsZizhanVt() {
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

static int32_t vpuStatusToVtErr(int st) {
    return zizhan_vtpv_status_to_vt_err(st);
}

struct VtWorkItem {
    VtWorkItem *next = nullptr;
    uint32_t kind = 0u;
    uint64_t requestId = 0ULL;
    uint8_t *rawMsg = nullptr;
    size_t rawLen = 0u;
    bool syncReplyPending = false;
};

struct VtPendingOutMsg {
    VtPendingOutMsg *next = nullptr;
    uint8_t *bytes = nullptr;
    size_t len = 0u;
};

struct VtRegisteredUuid {
    bool inUse = false;
    uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES] = {};
};

/* Bridges raw T* (22H374 XNU without IOKIT_ENABLE_SHARED_PTR) and OSPtr<T> smart-pointer wrappers */
template <typename T>
static inline T *unwrapOsPtr(T *p) { return p; }
template <typename Ptr, typename T = decltype(static_cast<Ptr *>(nullptr)->detach())>
static inline T unwrapOsPtr(Ptr &&p) { return p.detach(); }

/* Heap-only per-client command scratch bundle (freed strictly in IOUserClient::free()) */
struct VtCmdScratch {
    uint8_t msg[kReplyScratchBytes];
    uint8_t plist[kPlistScratchBytes];
    ZizhanVpuNalState nal;
    ZizhanVtPvFormatDesc fd;
};

struct VtKernelSession {
    AppleVideoToolboxParavirtualizationUserClient *client = nullptr;
    IOLock *lock = nullptr;
    uint32_t refCount = 1u; /* Guarded by client->fClientLock */

    uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES] = {};
    uint32_t negotiatedVer = ZIZHAN_VTPV_PROTO_VER_DEFAULT;
    uint32_t codecFourcc = 0u;
    uint32_t vpuSessionId = 0u;
    uint32_t width = 0u;
    uint32_t height = 0u;
    uint32_t dpbaWidth = 0u;
    uint32_t dpbaHeight = 0u;
    uint32_t pixelFormat = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;

    bool started = false;
    bool invalidated = false;
    bool bounceMode = false;
    bool hasSavedFormat = false;
    bool needReopenAfterSleep = false;
    bool loggedFrameErr = false;
    uint32_t dfrmCount = 0u;
    uint32_t emittedFrames = 0u;
    uint32_t droppedFrames = 0u;
    uint32_t sleepPreempted = 0u;
    uint32_t stoppingFlag = 0u;

    bool stopping = false;
    bool tearingDown = false;
    bool workerRunning = false;
    bool workerExited = false;
    bool preemptItemQueued = false;
    thread_t workerThread = THREAD_NULL;

    /* FIFO work queue for dsta / dfrm / dfin / WillSleep preempt */
    VtWorkItem *workHead = nullptr;
    VtWorkItem *workTail = nullptr;
    uint32_t workCount = 0u;

    /* Host -> Guest request/reply slot (Dbuf / Demt) */
    uint64_t nextHostReqId = 1ULL;
    uint64_t pendingHostReqId = 0ULL;
    bool pendingHostDone = false;
    int32_t replyErr = 0;
    uint32_t replySurfId = 0u;
    uint8_t replySurfUuid[ZIZHAN_VTPV_UUID_BYTES] = {};

    /* [P0-4] Held CVPixelBufferPool surfaces (strictly separates bound_to_hw DMA vs unbound prefetch) */
    ZizhanVtHeldPool heldPool = {};

    /* Frame correlation table (maps internal tag -> guest ',frm' + sync reply info) */
    uint64_t nextFrameTag = 1ULL;
    ZizhanVtPvFrameMeta frameMeta[ZIZHAN_VTPV_FRAME_META_SLOTS] = {};

    /* [P1-3] Cached dsta format & parameter sets for transparent post-WillSleep IDR reopen */
    ZizhanVtPvFormatDesc savedFormat = {};
    uint8_t savedExtradata[ZIZHAN_VPU_EXTRADATA_MAX_BYTES] = {};
    ZizhanVpuNalState savedNalProbe = {};

    /* Heap-only worker scratch buffers (keeps every kernel stack frame < 256 B) */
    uint8_t workerMsgScratch[kReplyScratchBytes] = {};
    uint8_t workerPlistScratch[kPlistScratchBytes] = {};
    uint8_t workerUuidPack[ZIZHAN_VTPV_MAX_HELD_SURFACES * ZIZHAN_VTPV_UUID_BYTES] = {};
    uint32_t workerAbortedSids[ZIZHAN_VTPV_MAX_HELD_SURFACES] = {};
    ZizhanVtPvMessage workerParsedScratch = {};
    ZizhanVtPvFormatDesc workerFdScratch = {};
    ZizhanVtPvSampleBuf workerSbufScratch = {};
    ZizhanVpuDecodeOut workerDecOutScratch = {};
    ZizhanVpuOpenArgs workerOpenInScratch = {};
    ZizhanVpuOpenOut workerOpenOutScratch = {};
    ZizhanVpuNalState workerNalScratch = {};
    ZizhanVpuConfigArgs workerCfgScratch = {};
};

} // namespace

class AppleVideoToolboxParavirtualizationDriver : public IOService {
    OSDeclareDefaultStructors(AppleVideoToolboxParavirtualizationDriver)
public:
    bool startDriver() {
        setProperty("IOUserClientClass", ZIZHAN_VTPV_USERCLIENT_CLASS);
        setProperty("NativeSandboxGrantProcess", ZIZHAN_VTPV_SANDBOX_GRANT_LIST);
        registerService();
        return true;
    }
};
OSDefineMetaClassAndStructors(AppleVideoToolboxParavirtualizationDriver, IOService)

class AppleVideoToolboxParavirtualizationUserClient : public IOUserClient {
    OSDeclareDefaultStructors(AppleVideoToolboxParavirtualizationUserClient)

    task_t fTask = nullptr;
    IOLock *fClientLock = nullptr;
    IOLock *fQueueLock = nullptr;
    IOSharedDataQueue *fQueue = nullptr;
    IOMemoryMap *fQueueMap = nullptr;
    IOBufferMemoryDescriptor *fSendDesc = nullptr;
    IOMemoryMap *fSendMap = nullptr;
    bool fSendPrepared = false;
    uint8_t *fSendVa = nullptr;
    size_t fSendCap = 0u;
    bool fClosing = false;

    VtPendingOutMsg *fOutHead = nullptr;
    VtPendingOutMsg *fOutTail = nullptr;
    uint32_t fOutCount = 0u;

    VtRegisteredUuid fRegisteredUuids[kMaxRegisteredUuids] = {};
    VtKernelSession *fSessions[kMaxClientSessions] = {};
    VtCmdScratch *fCmdScratch = nullptr;

    static void freeOutMsg(VtPendingOutMsg *m) {
        if (!m) {
            return;
        }
        if (m->bytes && m->len > 0u) {
            IOFreeData(m->bytes, m->len);
            m->bytes = nullptr;
        }
        IOFreeData(m, sizeof(VtPendingOutMsg));
    }

    void flushPendingOutboundLocked() {
        if (!fQueue || fClosing) {
            return;
        }
        while (fOutHead != nullptr) {
            VtPendingOutMsg *cur = fOutHead;
            if (!fQueue->enqueue(cur->bytes, static_cast<UInt32>(cur->len))) {
                break;
            }
            fOutHead = cur->next;
            if (!fOutHead) {
                fOutTail = nullptr;
            }
            if (fOutCount > 0u) {
                fOutCount--;
            }
            freeOutMsg(cur);
        }
    }

    void clearPendingOutboundLocked() {
        VtPendingOutMsg *cur = fOutHead;
        fOutHead = nullptr;
        fOutTail = nullptr;
        fOutCount = 0u;
        while (cur) {
            VtPendingOutMsg *next = cur->next;
            freeOutMsg(cur);
            cur = next;
        }
    }

    void registerActiveClient() {
        if (!gVtClientsLock) {
            return;
        }
        IOLockLock(gVtClientsLock);
        for (uint32_t i = 0u; i < kMaxActiveClients; ++i) {
            if (gVtClients[i] == this) {
                IOLockUnlock(gVtClientsLock);
                return;
            }
        }
        for (uint32_t i = 0u; i < kMaxActiveClients; ++i) {
            if (gVtClients[i] == nullptr) {
                gVtClients[i] = this;
                break;
            }
        }
        IOLockUnlock(gVtClientsLock);
    }

    void unregisterActiveClient() {
        if (!gVtClientsLock) {
            return;
        }
        IOLockLock(gVtClientsLock);
        for (uint32_t i = 0u; i < kMaxActiveClients; ++i) {
            if (gVtClients[i] == this) {
                gVtClients[i] = nullptr;
            }
        }
        IOLockUnlock(gVtClientsLock);
    }

public:
    bool initWithTask(task_t owningTask, void *securityToken, UInt32 type, OSDictionary *properties) override {
        if (type != 0u || !owningTask ||
            !IOUserClient::initWithTask(owningTask, securityToken, type, properties)) {
            return false;
        }
        fTask = owningTask;
        fClientLock = IOLockAlloc();
        fQueueLock = IOLockAlloc();
        fCmdScratch = static_cast<VtCmdScratch *>(IOMallocData(sizeof(VtCmdScratch)));
        if (!fClientLock || !fQueueLock || !fCmdScratch) {
            return false; /* OSObject::release() invokes free() to clean partial allocations */
        }
        bzero(fCmdScratch, sizeof(*fCmdScratch));
        return true;
    }

    bool start(IOService *provider) override {
        if (!OSDynamicCast(AppleVideoToolboxParavirtualizationDriver, provider) ||
            !IOUserClient::start(provider)) {
            return false;
        }
        IOLockLock(fQueueLock);
        if (!fQueue) {
            fQueue = unwrapOsPtr(IOSharedDataQueue::withCapacity(ZIZHAN_VTPV_DATA_QUEUE_BYTES));
        }
        const bool qOk = (fQueue != nullptr);
        IOLockUnlock(fQueueLock);
        if (!qOk) {
            return false;
        }
        registerActiveClient();
        return true;
    }

    void enqueueToGuest(const void *data, size_t len) {
        if (!data || len == 0u || len > ZIZHAN_VTPV_MAX_HOST_MSG_BYTES || !fQueueLock) {
            return;
        }
        IOLockLock(fQueueLock);
        if (fQueue && !fClosing) {
            flushPendingOutboundLocked();
            bool sent = false;
            if (fOutHead == nullptr) {
                sent = fQueue->enqueue(const_cast<void *>(data), static_cast<UInt32>(len));
            }
            if (!sent && fOutCount < kMaxPendingOutMsgs) {
                auto *node = static_cast<VtPendingOutMsg *>(IOMallocData(sizeof(VtPendingOutMsg)));
                uint8_t *copy = node ? static_cast<uint8_t *>(IOMallocData(len)) : nullptr;
                if (node && copy) {
                    bzero(node, sizeof(*node));
                    zizhan_vpu_mem_copy_local(copy, data, len);
                    node->bytes = copy;
                    node->len = len;
                    if (fOutTail) {
                        fOutTail->next = node;
                        fOutTail = node;
                    } else {
                        fOutHead = node;
                        fOutTail = node;
                    }
                    fOutCount++;
                } else {
                    if (copy) {
                        IOFreeData(copy, len);
                    }
                    if (node) {
                        IOFreeData(node, sizeof(VtPendingOutMsg));
                    }
                }
            }
        }
        IOLockUnlock(fQueueLock);
    }

    static void freeWorkItem(VtWorkItem *it) {
        if (!it) {
            return;
        }
        if (it->rawMsg && it->rawLen > 0u) {
            IOFreeData(it->rawMsg, it->rawLen);
            it->rawMsg = nullptr;
        }
        IOFreeData(it, sizeof(VtWorkItem));
    }

    static void returnAllHeldSurfacesToGuest(VtKernelSession *s) {
        if (!s || !s->client) {
            return;
        }
        const uint32_t count = zizhan_vtpv_held_drain_all(&s->heldPool, s->workerUuidPack);
        if (count > 0u) {
            const size_t sz = zizhan_vtpv_build_dfub(
                s->workerMsgScratch, sizeof(s->workerMsgScratch),
                s->uuid, s->workerUuidPack, count);
            if (sz > 0u) {
                s->client->enqueueToGuest(s->workerMsgScratch, sz);
            }
        }
    }

    static void returnAbortedZeroCopySurfaces(VtKernelSession *s) {
        if (!s || !s->client || s->vpuSessionId == 0u) {
            return;
        }
        uint32_t packCount = 0u;
        for (uint32_t iter = 0u; iter < 8u; ++iter) {
            const uint32_t n = zizhan_vpu_kern_pop_aborted_zc_sids(
                s, s->vpuSessionId, s->workerAbortedSids, ZIZHAN_VTPV_MAX_HELD_SURFACES);
            if (n == 0u) {
                break;
            }
            for (uint32_t i = 0u; i < n && packCount < ZIZHAN_VTPV_MAX_HELD_SURFACES; ++i) {
                if (zizhan_vtpv_held_pop_hw_sid(
                        &s->heldPool,
                        s->workerAbortedSids[i],
                        s->workerUuidPack + packCount * ZIZHAN_VTPV_UUID_BYTES)) {
                    ++packCount;
                }
            }
        }
        if (packCount > 0u) {
            s->bounceMode = true;
            const size_t sz = zizhan_vtpv_build_dfub(
                s->workerMsgScratch, sizeof(s->workerMsgScratch),
                s->uuid, s->workerUuidPack, packCount);
            if (sz > 0u) {
                s->client->enqueueToGuest(s->workerMsgScratch, sz);
            }
        }
    }

    /* [P1-3] Handles WillSleep session preemption on the worker thread: returns all held surfaces
     * via Dfub, drops any in-flight buffered frame metadata cleanly, and arms automatic IDR/IRAP
     * reopen once system wakes. */
    static void handleSleepPreemptOnWorker(VtKernelSession *s) {
        __atomic_store_n(&s->sleepPreempted, 0u, __ATOMIC_RELEASE);
        returnAllHeldSurfacesToGuest(s);
        drainPendingFrameMetaOnWorker(s, ZIZHAN_VTPV_ERR_OK);
        s->vpuSessionId = 0u;
        if (s->started && !s->invalidated && s->hasSavedFormat) {
            s->needReopenAfterSleep = true;
        }
    }

    /* Sends a HostRequest ('Dbuf' or 'Demt') and waits boundedly for GuestReply (flags=8).
     * NEVER called with gVpuLock or fClientLock held! */
    static int sendHostRequestAndWait(VtKernelSession *s,
                                      uint64_t reqId,
                                      const uint8_t *pkt,
                                      size_t pktLen,
                                      int32_t *outErr,
                                      uint32_t *outSurfId,
                                      uint8_t outUuid[ZIZHAN_VTPV_UUID_BYTES],
                                      bool allowSleepEnqueue = false) {
        if (!s || !s->client || !pkt || pktLen == 0u) {
            return -1;
        }
        IOLockLock(s->lock);
        if (s->stopping) {
            IOLockUnlock(s->lock);
            return -1;
        }
        if (zizhan_sleep_in_progress() != 0 ||
            __atomic_load_n(&s->sleepPreempted, __ATOMIC_ACQUIRE) != 0u) {
            IOLockUnlock(s->lock);
            if (allowSleepEnqueue) {
                s->client->enqueueToGuest(pkt, pktLen);
                return 0;
            }
            return -1;
        }
        s->pendingHostReqId = reqId;
        s->pendingHostDone = false;
        s->replyErr = ZIZHAN_VTPV_ERR_MALFUNCTION;
        s->replySurfId = 0u;
        zizhan_vpu_mem_zero_local(s->replySurfUuid, ZIZHAN_VTPV_UUID_BYTES);
        IOLockUnlock(s->lock);

        s->client->enqueueToGuest(pkt, pktLen);

        int rc = -1;
        IOLockLock(s->lock);
        for (uint32_t waitedMs = 0u; waitedMs < kGuestReplyTimeoutMs; waitedMs += 20u) {
            if (s->pendingHostDone || s->stopping || zizhan_sleep_in_progress() != 0 ||
                __atomic_load_n(&s->sleepPreempted, __ATOMIC_ACQUIRE) != 0u) {
                break;
            }
            assert_wait_timeout(
                reinterpret_cast<event_t>(&s->pendingHostDone),
                THREAD_UNINT, 20u, kMillisecondScale);
            IOLockUnlock(s->lock);
            thread_block(THREAD_CONTINUE_NULL);
            IOLockLock(s->lock);
        }
        if (s->pendingHostDone && !s->stopping) {
            if (outErr) {
                *outErr = s->replyErr;
            }
            if (outSurfId) {
                *outSurfId = s->replySurfId;
            }
            if (outUuid) {
                zizhan_vpu_mem_copy_local(outUuid, s->replySurfUuid, ZIZHAN_VTPV_UUID_BYTES);
            }
            rc = 0;
        }
        s->pendingHostReqId = 0ULL;
        s->pendingHostDone = false;
        IOLockUnlock(s->lock);
        return rc;
    }

    static uint64_t hostAllocReqIdCb(void *ctx, int *outStopping) {
        auto *s = static_cast<VtKernelSession *>(ctx);
        if (outStopping) {
            *outStopping = (__atomic_load_n(&s->stoppingFlag, __ATOMIC_ACQUIRE) != 0u) ? 1 : 0;
        }
        uint64_t reqId = __atomic_fetch_add(&gNextGlobalHostReqId, 1ULL, __ATOMIC_RELAXED);
        if (reqId == 0ULL) {
            reqId = __atomic_fetch_add(&gNextGlobalHostReqId, 1ULL, __ATOMIC_RELAXED);
        }
        return reqId;
    }

    static int hostIsStoppingCb(void *ctx) {
        auto *s = static_cast<VtKernelSession *>(ctx);
        return (__atomic_load_n(&s->stoppingFlag, __ATOMIC_ACQUIRE) != 0u) ? 1 : 0;
    }

    static void hostEnqueueToGuestCb(void *ctx, const uint8_t *pkt, size_t pktLen) {
        auto *s = static_cast<VtKernelSession *>(ctx);
        if (s && s->client) {
            s->client->enqueueToGuest(pkt, pktLen);
        }
    }

    static int hostSendReqAndWaitCb(void *ctx,
                                    uint64_t reqId,
                                    const uint8_t *pkt,
                                    size_t pktLen,
                                    int32_t *outErr,
                                    uint32_t *outSid,
                                    uint8_t outUuid[ZIZHAN_VTPV_UUID_BYTES]) {
        auto *s = static_cast<VtKernelSession *>(ctx);
        return sendHostRequestAndWait(
            s, reqId, pkt, pktLen, outErr, outSid, outUuid, outSid == nullptr);
    }

    static int hostBounceToSurfaceCb(void *ctx, uint32_t dstSid, const ZizhanVpuDecodeOut *dec) {
        auto *s = static_cast<VtKernelSession *>(ctx);
        const int brc = zizhan_vpu_kern_bounce_to_iosurface(s, s->vpuSessionId, dstSid, dec);
        if (brc == ZIZHAN_VPU_STATUS_ERR_NOT_FOUND) {
            handleSleepPreemptOnWorker(s);
        }
        return brc;
    }

    static void initSessionHostIo(VtKernelSession *s, ZizhanVtPvHostIo *outIo) {
        outIo->ctx = s;
        outIo->alloc_host_req_id = hostAllocReqIdCb;
        outIo->is_stopping = hostIsStoppingCb;
        outIo->enqueue_to_guest = hostEnqueueToGuestCb;
        outIo->send_host_req_and_wait = hostSendReqAndWaitCb;
        outIo->bounce_to_surface = hostBounceToSurfaceCb;
    }

    static void drainPendingFrameMetaOnWorker(VtKernelSession *s, int32_t vtErr) {
        if (!s) {
            return;
        }
        ZizhanVtPvHostIo io{};
        initSessionHostIo(s, &io);
        for (uint32_t i = 0u; i < ZIZHAN_VTPV_FRAME_META_SLOTS; ++i) {
            if (s->frameMeta[i].valid != 0u) {
                const ZizhanVtPvFrameMeta fm = s->frameMeta[i];
                zizhan_vpu_mem_zero_local(&s->frameMeta[i], sizeof(s->frameMeta[i]));
                int syncPend = (fm.need_sync_reply != 0u) ? 1 : 0;
                zizhan_vtpv_emit_dropped_frame(
                    &io, s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->uuid, fm.guest_frame_ref, fm.guest_flags, vtErr,
                    fm.sync_req_id, &syncPend);
            }
        }
    }

    static bool requestGuestSurface(VtKernelSession *s,
                                    int64_t frameRef,
                                    uint32_t *outSurfId,
                                    uint8_t outUuid[ZIZHAN_VTPV_UUID_BYTES]) {
        ZizhanVtPvHostIo io{};
        initSessionHostIo(s, &io);
        return zizhan_vtpv_request_guest_surface(
                   &io, s->workerMsgScratch, sizeof(s->workerMsgScratch),
                   s->uuid, frameRef, outSurfId, outUuid) != 0;
    }

    static void emitDroppedFrameToGuest(VtKernelSession *s,
                                        int64_t guestFrm,
                                        uint32_t dfl,
                                        uint64_t reqId,
                                        int32_t vtErr,
                                        VtWorkItem *it) {
        ZizhanVtPvHostIo io{};
        initSessionHostIo(s, &io);
        int syncPend = (it && it->syncReplyPending) ? 1 : 0;
        zizhan_vtpv_emit_dropped_frame(
            &io, s->workerMsgScratch, sizeof(s->workerMsgScratch),
            s->uuid, guestFrm, dfl, vtErr, reqId, &syncPend);
        if (it && syncPend == 0) {
            it->syncReplyPending = false;
        }
    }

    static int emitDecodedOutput(VtKernelSession *s, const ZizhanVpuDecodeOut *dec) {
        ZizhanVtPvHostIo io{};
        initSessionHostIo(s, &io);
        const int rc = zizhan_vtpv_emit_decoded_output(
            &io, &s->heldPool, s->frameMeta,
            s->workerMsgScratch, sizeof(s->workerMsgScratch),
            s->uuid, dec);
        if (s) {
            if (rc == 0) {
                s->emittedFrames++;
                if (s->emittedFrames == 1u || s->emittedFrames == 30u) {
                    IOLog("ZIZHAN_VPU_VT: emit sess=%u frames=%u dfrm=%u drop=%u bounce=%u zc=%u %ux%u\n",
                          s->vpuSessionId, s->emittedFrames, s->dfrmCount, s->droppedFrames,
                          s->bounceMode ? 1u : 0u,
                          (dec && (dec->out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u) ? 1u : 0u,
                          s->width, s->height);
                }
            } else {
                s->droppedFrames++;
            }
        }
        return rc;
    }

    static void recordFrameMetaOnWorker(VtKernelSession *s,
                                        uint64_t tag,
                                        int64_t guestFrm,
                                        uint32_t dfl,
                                        uint64_t syncReqId,
                                        int needSyncReply) {
        ZizhanVtPvHostIo io{};
        initSessionHostIo(s, &io);
        zizhan_vtpv_frame_meta_record_with_io(
            &io, s->frameMeta,
            s->workerMsgScratch, sizeof(s->workerMsgScratch),
            s->uuid, tag, guestFrm, dfl, syncReqId, needSyncReply);
    }

    /* Pre-fetches up to kTargetZcPrefetch surfaces from CVPixelBufferPool for hardware zero-copy.
     * [P0-4] If a surface cannot be bound for zero-copy (>16 surfaces, DynamicIpsc growth, non-128x32),
     * records it as bound_to_hw=0 and switches the VPU session back to internal PORT_RAW buffers! */
    static void replenishZeroCopySurfaces(VtKernelSession *s) {
        if (s->bounceMode || s->vpuSessionId == 0u) {
            return;
        }
        while (zizhan_vtpv_held_count_hw(&s->heldPool) < kTargetZcPrefetch &&
               zizhan_vtpv_held_count(&s->heldPool) < ZIZHAN_VTPV_MAX_HELD_SURFACES) {
            IOLockLock(s->lock);
            const bool stopNow = s->stopping;
            IOLockUnlock(s->lock);
            if (stopNow || zizhan_sleep_in_progress() != 0 ||
                __atomic_load_n(&s->sleepPreempted, __ATOMIC_ACQUIRE) != 0u) {
                break;
            }
            uint32_t sid = 0u;
            uint8_t suuid[ZIZHAN_VTPV_UUID_BYTES] = {};
            if (!requestGuestSurface(s, 0LL, &sid, suuid)) {
                break;
            }
            int zcOk = 0;
            const int src = zizhan_vpu_kern_stage_iosurface(s, s->vpuSessionId, sid, &zcOk);
            if (src == ZIZHAN_VPU_STATUS_OK && zcOk != 0) {
                (void)zizhan_vtpv_held_record(&s->heldPool, sid, suuid, 1);
            } else if (src == ZIZHAN_VPU_STATUS_ERR_NOT_FOUND) {
                /* Underlying VPU session was preempted by WillSleep; return surface & arm reopen */
                const size_t fsz = zizhan_vtpv_build_dfub(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch), s->uuid, suuid, 1u);
                if (fsz > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, fsz);
                }
                handleSleepPreemptOnWorker(s);
                break;
            } else {
                /* Surface cannot use zero-copy: keep as unbound prefetch & replenish internal RAW! */
                s->bounceMode = true;
                (void)zizhan_vtpv_held_record(&s->heldPool, sid, suuid, 0);
                (void)zizhan_vpu_kern_disable_zero_copy(s, s->vpuSessionId);
                break;
            }
        }
        if (!s->bounceMode && !s->needReopenAfterSleep && s->vpuSessionId != 0u &&
            zizhan_vtpv_held_count_hw(&s->heldPool) == 0u) {
            IOLockLock(s->lock);
            const bool stopNow = s->stopping;
            IOLockUnlock(s->lock);
            if (!stopNow && zizhan_sleep_in_progress() == 0 &&
                __atomic_load_n(&s->sleepPreempted, __ATOMIC_ACQUIRE) == 0u) {
                /* [Gate B 6.0] If guest pool Dbuf failed or timed out before providing any
                 * zero-copy surface (e.g. under cold-boot widget storm across DynamicIpsc),
                 * fall back cleanly to internal PORT_RAW DMA buffers so VPU never starves! */
                s->bounceMode = true;
                (void)zizhan_vpu_kern_disable_zero_copy(s, s->vpuSessionId);
            }
        }
    }

    /* [P1-R2-1] Ensures at least one PORT_RAW surface is bound in VPU before draining in-flight
     * frames: binds an unbound held surface first, or requests/stages from guest pool if needed. */
    static bool bindOneHeldSurfaceToVpu(VtKernelSession *s) {
        if (!s || s->bounceMode || s->vpuSessionId == 0u) {
            return false;
        }
        uint32_t sid = 0u;
        uint8_t suuid[ZIZHAN_VTPV_UUID_BYTES] = {};
        if (zizhan_vtpv_held_pop_unbound(&s->heldPool, &sid, suuid)) {
            int zcOk = 0;
            const int src = zizhan_vpu_kern_stage_iosurface(s, s->vpuSessionId, sid, &zcOk);
            if (src == ZIZHAN_VPU_STATUS_OK && zcOk != 0) {
                (void)zizhan_vtpv_held_record(&s->heldPool, sid, suuid, 1);
                return true;
            }
            if (src == ZIZHAN_VPU_STATUS_ERR_BUSY) {
                (void)zizhan_vtpv_held_record(&s->heldPool, sid, suuid, 0);
                return true;
            }
            if (src == ZIZHAN_VPU_STATUS_ERR_NOT_FOUND) {
                const size_t fsz = zizhan_vtpv_build_dfub(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch), s->uuid, suuid, 1u);
                if (fsz > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, fsz);
                }
                handleSleepPreemptOnWorker(s);
                return false;
            }
            (void)zizhan_vtpv_held_record(&s->heldPool, sid, suuid, 0);
            s->bounceMode = true;
            (void)zizhan_vpu_kern_disable_zero_copy(s, s->vpuSessionId);
            return false;
        }
        if (zizhan_vtpv_held_count_hw(&s->heldPool) == 0u) {
            replenishZeroCopySurfaces(s);
        }
        return zizhan_vtpv_held_count_hw(&s->heldPool) > 0u;
    }

    static int openAndConfigureVpuSession(VtKernelSession *s, const ZizhanVtPvFormatDesc *fd) {
        zizhan_vpu_mem_zero_local(&s->workerOpenInScratch, sizeof(s->workerOpenInScratch));
        zizhan_vpu_mem_zero_local(&s->workerOpenOutScratch, sizeof(s->workerOpenOutScratch));
        s->workerOpenInScratch.abi_version = ZIZHAN_VPU_ABI_VERSION;
        s->workerOpenInScratch.codec = fd->abi_codec;
        /* [VPU-05] Size session arena to full <= 1920x1088 budget so mid-stream 720p <-> 1080p
         * DynamicIpsc transitions succeed in-place without recreating the HFI session! */
        s->workerOpenInScratch.width = ZIZHAN_VPU_MAX_WIDTH;
        s->workerOpenInScratch.height = ZIZHAN_VPU_MAX_HEIGHT;
        s->workerOpenInScratch.fps_num = 30u;
        s->workerOpenInScratch.fps_den = 1u;
        s->workerOpenInScratch.flags = ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER;

        int vrc = zizhan_vpu_kern_open_session(
            &s->workerOpenInScratch, s, &s->workerOpenOutScratch);
        if (vrc != ZIZHAN_VPU_STATUS_OK) {
            return vrc;
        }
        zizhan_vpu_kern_set_owner_abort(
            s, s->workerOpenOutScratch.session_id, hostIsStoppingCb, s);

        zizhan_vpu_mem_zero_local(&s->workerCfgScratch, sizeof(s->workerCfgScratch));
        s->workerCfgScratch.abi_version = ZIZHAN_VPU_ABI_VERSION;
        s->workerCfgScratch.session_id = s->workerOpenOutScratch.session_id;
        s->workerCfgScratch.nal_format = fd->nal_format;
        s->workerCfgScratch.pixel_format = fd->pixel_format;
        s->workerCfgScratch.output_order = ZIZHAN_VPU_ORDER_DECODE;
        s->workerCfgScratch.width = fd->width;
        s->workerCfgScratch.height = fd->height;
        s->workerCfgScratch.extradata_bytes = fd->extradata_bytes;
        zizhan_vpu_mem_copy_local(
            s->workerCfgScratch.extradata, fd->extradata_ptr, fd->extradata_bytes);

        uint32_t minBufs = 0u;
        vrc = zizhan_vpu_kern_configure(s, &s->workerCfgScratch, &minBufs);
        if (vrc != ZIZHAN_VPU_STATUS_OK) {
            zizhan_vpu_kern_close_session(s, s->workerOpenOutScratch.session_id);
            return vrc;
        }

        s->vpuSessionId = s->workerOpenOutScratch.session_id;
        s->width = fd->width;
        s->height = fd->height;
        s->pixelFormat = fd->pixel_format;
        s->bounceMode = false;
        s->started = true;
        s->invalidated = false;
        s->needReopenAfterSleep = false;
        return ZIZHAN_VPU_STATUS_OK;
    }

    static void handleWorkerDsta(VtKernelSession *s, const ZizhanVtPvMessage *msg) {
        int32_t vtErr = ZIZHAN_VTPV_ERR_OK;
        const uint8_t *fdsPtr = nullptr;
        size_t fdsLen = 0u;
        ZizhanVtPvFormatDesc &fd = s->workerFdScratch;

        if (zizhan_vtpv_get_bytes(msg, ZIZHAN_VTPV_KEY_FDS, ZIZHAN_VTPV_CC_T_FDS, &fdsPtr, &fdsLen) != 0) {
            vtErr = ZIZHAN_VTPV_ERR_PARAMETER;
        } else {
            vtErr = zizhan_vtpv_parse_fds(fdsPtr, fdsLen, &fd, &s->workerNalScratch);
        }

        if (vtErr == ZIZHAN_VTPV_ERR_OK) {
            if (s->vpuSessionId != 0u || zizhan_vtpv_held_count(&s->heldPool) > 0u) {
                returnAllHeldSurfacesToGuest(s);
                drainPendingFrameMetaOnWorker(s, ZIZHAN_VTPV_ERR_OK);
                if (s->vpuSessionId != 0u) {
                    zizhan_vpu_kern_close_session(s, s->vpuSessionId);
                    s->vpuSessionId = 0u;
                }
                s->started = false;
            }
            zizhan_vpu_mem_zero_local(s->frameMeta, sizeof(s->frameMeta));
            s->loggedFrameErr = false;
            s->dfrmCount = 0u;
            s->emittedFrames = 0u;
            s->droppedFrames = 0u;

            /* [P1-3] Cache format + extradata before open so WillSleep preemption can hot-reopen */
            s->savedFormat = fd;
            zizhan_vpu_mem_zero_local(s->savedExtradata, sizeof(s->savedExtradata));
            if (fd.extradata_bytes > 0u && fd.extradata_bytes <= sizeof(s->savedExtradata)) {
                zizhan_vpu_mem_copy_local(s->savedExtradata, fd.extradata_ptr, fd.extradata_bytes);
            }
            s->savedFormat.extradata_ptr = s->savedExtradata;
            (void)zizhan_vpu_nal_configure(
                &s->savedNalProbe, fd.abi_codec, fd.nal_format,
                s->savedExtradata, fd.extradata_bytes);
            s->hasSavedFormat = true;
            __atomic_store_n(&s->sleepPreempted, 0u, __ATOMIC_RELEASE);

            const int vrc = openAndConfigureVpuSession(s, &s->savedFormat);
            IOLog("ZIZHAN_VPU_VT: dsta sess=%u codec=0x%x %ux%u pix=0x%x vrc=%d\n",
                  s->vpuSessionId, fd.abi_codec, fd.width, fd.height, fd.pixel_format, vrc);
            if (vrc != ZIZHAN_VPU_STATUS_OK) {
                vtErr = vpuStatusToVtErr(vrc);
            } else {
                /* Advertise 128B stride / 32-line padding / 4096B plane alignment via Dpba */
                s->dpbaWidth = fd.width;
                s->dpbaHeight = fd.height;
                const size_t dpbaLen = zizhan_vtpv_build_dpba(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->workerPlistScratch, sizeof(s->workerPlistScratch),
                    s->uuid, fd.width, fd.height, fd.pixel_format);
                if (dpbaLen > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, dpbaLen);
                }
            }
        }

        const size_t rlen = zizhan_vtpv_build_status_reply(
            s->workerMsgScratch, sizeof(s->workerMsgScratch),
            ZIZHAN_VTPV_MSG_DSTA, s->uuid, msg->request_id, vtErr);
        if (rlen > 0u) {
            s->client->enqueueToGuest(s->workerMsgScratch, rlen);
        }
    }

    static void logDfrmFailOnce(VtKernelSession *s,
                                uint32_t step,
                                uint64_t tag,
                                int64_t guestFrm,
                                int32_t vtErr,
                                int vrc) {
        if (!s || s->loggedFrameErr || vtErr == ZIZHAN_VTPV_ERR_OK) {
            return;
        }
        s->loggedFrameErr = true;
        IOLog("ZIZHAN_VPU_VT: dfrm FAIL sess=%u step=%u tag=%llu frm=%lld vt_err=%d vrc=%d\n",
              s->vpuSessionId, step, static_cast<unsigned long long>(tag),
              static_cast<long long>(guestFrm), static_cast<int>(vtErr), vrc);
    }

    static void handleWorkerDfrm(VtKernelSession *s, VtWorkItem *it, const ZizhanVtPvMessage *msg) {
        int64_t guestFrm = 0LL;
        uint32_t dfl = 0u;
        const uint8_t *sbfPtr = nullptr;
        size_t sbfLen = 0u;
        ZizhanVtPvSampleBuf &sbuf = s->workerSbufScratch;

        (void)zizhan_vtpv_get_s64(msg, ZIZHAN_VTPV_KEY_FRM, &guestFrm);
        (void)zizhan_vtpv_get_u32(msg, ZIZHAN_VTPV_KEY_DFL, &dfl);
        s->dfrmCount++;

        if (__atomic_load_n(&s->sleepPreempted, __ATOMIC_ACQUIRE) != 0u) {
            handleSleepPreemptOnWorker(s);
        }

        int32_t vtErr = ZIZHAN_VTPV_ERR_OK;
        uint32_t errStep = 1u;
        int errVrc = 0;
        if (!s->started || s->invalidated ||
            (s->vpuSessionId == 0u && !s->needReopenAfterSleep)) {
            vtErr = ZIZHAN_VTPV_ERR_INVALID_SESSION;
        } else if (zizhan_vtpv_get_bytes(
                       msg, ZIZHAN_VTPV_KEY_SBF, ZIZHAN_VTPV_CC_T_SBF, &sbfPtr, &sbfLen) != 0) {
            vtErr = ZIZHAN_VTPV_ERR_BAD_DATA;
        } else {
            vtErr = zizhan_vtpv_parse_sbuf_ex(sbfPtr, sbfLen, &sbuf, &s->workerNalScratch);
        }

        /* [VPU-05] Handle embedded 'fdsc' mid-session CMFormatDescription switches (22H374 sends
         * 'dcan' -> 'dfin' -> 'dfrm(fdsc)' without calling 'dsta' again). */
        bool fdscResChanged = false;
        if (vtErr == ZIZHAN_VTPV_ERR_OK && sbuf.has_fdsc != 0) {
            if (s->hasSavedFormat && sbuf.fdsc.abi_codec != s->savedFormat.abi_codec) {
                vtErr = ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
                errStep = 2u;
            } else {
                fdscResChanged =
                    s->hasSavedFormat &&
                    (sbuf.fdsc.width != s->width || sbuf.fdsc.height != s->height);
                const bool fmtChanged =
                    !s->hasSavedFormat ||
                    fdscResChanged ||
                    sbuf.fdsc.width != s->savedFormat.width ||
                    sbuf.fdsc.height != s->savedFormat.height ||
                    sbuf.fdsc.pixel_format != s->savedFormat.pixel_format ||
                    sbuf.fdsc.extradata_bytes != s->savedFormat.extradata_bytes ||
                    (sbuf.fdsc.extradata_bytes > 0u &&
                     memcmp(sbuf.fdsc.extradata_ptr,
                            s->savedExtradata,
                            sbuf.fdsc.extradata_bytes) != 0);
                if (fmtChanged) {
                    s->savedFormat = sbuf.fdsc;
                    zizhan_vpu_mem_zero_local(s->savedExtradata, sizeof(s->savedExtradata));
                    if (sbuf.fdsc.extradata_bytes > 0u &&
                        sbuf.fdsc.extradata_bytes <= sizeof(s->savedExtradata)) {
                        zizhan_vpu_mem_copy_local(
                            s->savedExtradata, sbuf.fdsc.extradata_ptr, sbuf.fdsc.extradata_bytes);
                    }
                    s->savedFormat.extradata_ptr = s->savedExtradata;
                    (void)zizhan_vpu_nal_configure(
                        &s->savedNalProbe, sbuf.fdsc.abi_codec, sbuf.fdsc.nal_format,
                        s->savedExtradata, sbuf.fdsc.extradata_bytes);
                    s->pixelFormat = sbuf.fdsc.pixel_format;
                    s->hasSavedFormat = true;
                    if (!s->needReopenAfterSleep && s->vpuSessionId != 0u) {
                        const bool hadStartedOutput =
                            fdscResChanged &&
                            (zizhan_vpu_kern_is_output_started(s, s->vpuSessionId) != 0);
                        if (hadStartedOutput) {
                            drainPendingFrameMetaOnWorker(s, ZIZHAN_VTPV_ERR_OK);
                        }
                        const int urc = zizhan_vpu_kern_update_nal_params(
                            s, s->vpuSessionId, s->savedFormat.width, s->savedFormat.height,
                            s->savedFormat.nal_format,
                            s->savedExtradata, s->savedFormat.extradata_bytes);
                        if (urc == ZIZHAN_VPU_STATUS_ERR_NOT_FOUND ||
                            urc == ZIZHAN_VPU_STATUS_ERR_SLEEPING) {
                            handleSleepPreemptOnWorker(s);
                            emitDroppedFrameToGuest(
                                s, guestFrm, dfl, msg->request_id, ZIZHAN_VTPV_ERR_OK, it);
                            return;
                        }
                        if (urc != ZIZHAN_VPU_STATUS_OK) {
                            if (hadStartedOutput || urc == ZIZHAN_VPU_STATUS_ERR_QUARANTINED) {
                                returnAllHeldSurfacesToGuest(s);
                                s->vpuSessionId = 0u;
                                s->started = false;
                                if (urc == ZIZHAN_VPU_STATUS_ERR_QUARANTINED) {
                                    s->invalidated = true;
                                }
                            }
                            vtErr = vpuStatusToVtErr(urc);
                            errStep = 2u;
                            errVrc = urc;
                        }
                    }
                }
            }
        }

        /* [P1-3] Transparent post-WillSleep recovery: drop non-sync frames cleanly until IDR/IRAP */
        if (vtErr == ZIZHAN_VTPV_ERR_OK && s->needReopenAfterSleep) {
            if (zizhan_sleep_in_progress() != 0) {
                emitDroppedFrameToGuest(s, guestFrm, dfl, msg->request_id, ZIZHAN_VTPV_ERR_OK, it);
                return;
            }
            const int syncRc = zizhan_vpu_nal_is_sync_au(
                &s->savedNalProbe, sbuf.sample_ptr, sbuf.sample_bytes);
            if (syncRc < 0) {
                vtErr = ZIZHAN_VTPV_ERR_BAD_DATA;
                errStep = 3u;
                errVrc = syncRc;
            } else if (syncRc == 0) {
                emitDroppedFrameToGuest(s, guestFrm, dfl, msg->request_id, ZIZHAN_VTPV_ERR_OK, it);
                return;
            } else {
                const int rrc = openAndConfigureVpuSession(s, &s->savedFormat);
                if (rrc == ZIZHAN_VPU_STATUS_ERR_SLEEPING) {
                    emitDroppedFrameToGuest(
                        s, guestFrm, dfl, msg->request_id, ZIZHAN_VTPV_ERR_OK, it);
                    return;
                }
                if (rrc != ZIZHAN_VPU_STATUS_OK) {
                    vtErr = vpuStatusToVtErr(rrc);
                    errStep = 3u;
                    errVrc = rrc;
                }
            }
        }

        if (vtErr != ZIZHAN_VTPV_ERR_OK) {
            logDfrmFailOnce(s, errStep, 0ULL, guestFrm, vtErr, errVrc);
            emitDroppedFrameToGuest(s, guestFrm, dfl, msg->request_id, vtErr, it);
            return;
        }

        /* [P0-2] When resolution changed before PORT_RAW started (either a post-WillSleep reopen on
         * a new-resolution IDR or an ABR 'fdsc' switch on the very first frame while output_started==0),
         * firmware will emit FirstIpsc rather than DynamicIpsc: evict stale held surfaces, advertise
         * the new 'Dpba' immediately, and clear fdscResChanged so replenishZeroCopySurfaces() binds
         * new-resolution zero-copy surfaces ahead of FirstIpsc! */
        if (s->hasSavedFormat &&
            (fdscResChanged ||
             s->savedFormat.width != s->dpbaWidth ||
             s->savedFormat.height != s->dpbaHeight) &&
            zizhan_vpu_kern_is_output_started(s, s->vpuSessionId) == 0) {
            returnAllHeldSurfacesToGuest(s);
            s->width = s->savedFormat.width;
            s->height = s->savedFormat.height;
            s->dpbaWidth = s->width;
            s->dpbaHeight = s->height;
            s->bounceMode = false;
            const size_t dpbaLen = zizhan_vtpv_build_dpba(
                s->workerMsgScratch, sizeof(s->workerMsgScratch),
                s->workerPlistScratch, sizeof(s->workerPlistScratch),
                s->uuid, s->width, s->height, s->pixelFormat);
            if (dpbaLen > 0u) {
                s->client->enqueueToGuest(s->workerMsgScratch, dpbaLen);
            }
            fdscResChanged = false;
        }

        /* Pre-fetch CVPixelBufferPool surfaces for zero-copy before submitting frame
         * (skip stale-dimension prefetch when embedded 'fdsc' is switching an active PORT_RAW). */
        if (!fdscResChanged) {
            replenishZeroCopySurfaces(s);
        }
        if (s->needReopenAfterSleep) {
            emitDroppedFrameToGuest(s, guestFrm, dfl, msg->request_id, ZIZHAN_VTPV_ERR_OK, it);
            return;
        }

        const uint64_t tag = s->nextFrameTag++;
        recordFrameMetaOnWorker(
            s, tag, guestFrm, dfl, msg->request_id, it->syncReplyPending ? 1 : 0);

        ZizhanVpuDecodeOut &decOut = s->workerDecOutScratch;
        zizhan_vpu_mem_zero_local(&decOut, sizeof(decOut));
        const uint32_t vpuFlags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        const uint8_t *curBs = sbuf.sample_ptr;
        uint32_t curBsBytes = static_cast<uint32_t>(sbuf.sample_bytes);
        int vrc = ZIZHAN_VPU_STATUS_OK;

        const uint64_t dfrmStartMs = vtNowMs();
        for (uint32_t pass = 0u; pass < 16u; ++pass) {
            const uint64_t nowMs = vtNowMs();
            const uint64_t elapsedMs = (nowMs >= dfrmStartMs) ? (nowMs - dfrmStartMs) : 0ULL;
            if (pass > 0u && it->syncReplyPending && elapsedMs >= kVtDfrmTotalBudgetMs) {
                break;
            }
            uint32_t passTimeoutMs = kVtDfrmPassMaxMs;
            if (it->syncReplyPending) {
                const uint64_t remMs = (elapsedMs < kVtDfrmTotalBudgetMs)
                                           ? (kVtDfrmTotalBudgetMs - elapsedMs)
                                           : static_cast<uint64_t>(kVtDfrmPassMinMs);
                passTimeoutMs = (remMs > kVtDfrmPassMaxMs)
                                    ? kVtDfrmPassMaxMs
                                    : static_cast<uint32_t>(remMs);
                if (passTimeoutMs < kVtDfrmPassMinMs) {
                    passTimeoutMs = kVtDfrmPassMinMs;
                }
            }
            zizhan_vpu_mem_zero_local(&decOut, sizeof(decOut));
            vrc = zizhan_vpu_kern_decode_bitstream(
                s, s->vpuSessionId, vpuFlags, tag,
                sbuf.has_pts ? sbuf.pts_us : guestFrm,
                curBs, curBsBytes,
                passTimeoutMs, &decOut);
            curBs = nullptr;
            curBsBytes = 0u;

            if (vrc == ZIZHAN_VPU_STATUS_OK &&
                (decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u &&
                (decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_DRC_PENDING) != 0u) {
                if (decOut.out_frame_id == tag) {
                    it->syncReplyPending = false;
                }
                const int erc = emitDecodedOutput(s, &decOut);
                if (erc != ZIZHAN_VTPV_ERR_OK && erc != -1) {
                    logDfrmFailOnce(s, 5u, decOut.out_frame_id, guestFrm, erc, 0);
                }
                continue;
            }

            if (vrc == ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE) {
                /* [VPU-05] Zero-copy DynamicIpsc: PORT_RAW is stopped and old SMMU SurfaceCacheEntries
                 * are evicted; return old pool surfaces via Dfub, rebuild guest CVPixelBufferPool via
                 * Dpba, prefetch new-resolution MiniIOSurfaces, and resume decoding in zero-copy! */
                while (zizhan_vpu_kern_pop_aborted_zc_sids(
                           s, s->vpuSessionId, s->workerAbortedSids,
                           ZIZHAN_VTPV_MAX_HELD_SURFACES) > 0u) {
                }
                returnAllHeldSurfacesToGuest(s);

                if (decOut.crop_width >= ZIZHAN_VPU_MIN_DIM &&
                    decOut.crop_height >= ZIZHAN_VPU_MIN_DIM) {
                    s->width = decOut.crop_width;
                    s->height = decOut.crop_height;
                    s->savedFormat.width = s->width;
                    s->savedFormat.height = s->height;
                }
                s->dpbaWidth = s->width;
                s->dpbaHeight = s->height;
                s->bounceMode = false;

                const size_t dpbaLen = zizhan_vtpv_build_dpba(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->workerPlistScratch, sizeof(s->workerPlistScratch),
                    s->uuid, s->width, s->height, s->pixelFormat);
                if (dpbaLen > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, dpbaLen);
                }

                replenishZeroCopySurfaces(s);
                if (s->needReopenAfterSleep) {
                    ZizhanVtPvFrameMeta discarded{};
                    (void)zizhan_vtpv_frame_meta_pop(s->frameMeta, tag, &discarded);
                    emitDroppedFrameToGuest(
                        s, guestFrm, dfl, msg->request_id, ZIZHAN_VTPV_ERR_OK, it);
                    return;
                }
                continue;
            }
            break;
        }

        returnAbortedZeroCopySurfaces(s);

        if (vrc < 0) {
            ZizhanVtPvFrameMeta discarded{};
            (void)zizhan_vtpv_frame_meta_pop(s->frameMeta, tag, &discarded);
            if (vrc == ZIZHAN_VPU_STATUS_ERR_NOT_FOUND ||
                vrc == ZIZHAN_VPU_STATUS_ERR_SLEEPING) {
                handleSleepPreemptOnWorker(s);
                emitDroppedFrameToGuest(s, guestFrm, dfl, msg->request_id, ZIZHAN_VTPV_ERR_OK, it);
                return;
            }
            const int32_t ferr = vpuStatusToVtErr(vrc);
            logDfrmFailOnce(s, 4u, tag, guestFrm, ferr, vrc);
            emitDroppedFrameToGuest(s, guestFrm, dfl, msg->request_id, ferr, it);
            return;
        }

        if ((decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
            if ((decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) == 0u &&
                decOut.crop_width >= ZIZHAN_VPU_MIN_DIM &&
                decOut.crop_height >= ZIZHAN_VPU_MIN_DIM &&
                (decOut.crop_width != s->width || decOut.crop_height != s->height ||
                 decOut.crop_width != s->dpbaWidth || decOut.crop_height != s->dpbaHeight)) {
                /* Bounce-mode DynamicIpsc: evict unbound stale-size pool surfaces & update Dpba */
                returnAllHeldSurfacesToGuest(s);
                s->width = decOut.crop_width;
                s->height = decOut.crop_height;
                s->dpbaWidth = s->width;
                s->dpbaHeight = s->height;
                s->savedFormat.width = s->width;
                s->savedFormat.height = s->height;
                const size_t dpbaLen = zizhan_vtpv_build_dpba(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->workerPlistScratch, sizeof(s->workerPlistScratch),
                    s->uuid, s->width, s->height, s->pixelFormat);
                if (dpbaLen > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, dpbaLen);
                }
            }
            if (decOut.out_frame_id == tag) {
                it->syncReplyPending = false; /* emitDecodedOutput guarantees sync dfrm reply */
            }
            const int erc = emitDecodedOutput(s, &decOut);
            if (erc != ZIZHAN_VTPV_ERR_OK && erc != -1) {
                logDfrmFailOnce(s, 5u, decOut.out_frame_id, guestFrm, erc, 0);
            }
            replenishZeroCopySurfaces(s);
        } else if ((decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_DROPPED) != 0u) {
            /* [P1-1] Firmware dropped this AU under DECODE_ORDER (NO_OUTPUT / corrupt): retire tag
             * immediately and emit 'Demt(FRAME_DROPPED, 0)' so guest never hangs in WaitForAsync! */
            ZizhanVtPvFrameMeta discarded{};
            (void)zizhan_vtpv_frame_meta_pop(s->frameMeta, tag, &discarded);
            emitDroppedFrameToGuest(s, guestFrm, dfl, msg->request_id, ZIZHAN_VTPV_ERR_OK, it);
            return;
        }

        if (it->syncReplyPending) {
            /* Frame is buffered in reorder window; clear fm.need_sync_reply first so
             * emitDecodedOutput never sends a duplicate sync dfrm reply when it emerges later! */
            zizhan_vtpv_frame_meta_clear_sync(s->frameMeta, tag);
            const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                s->workerMsgScratch, sizeof(s->workerMsgScratch),
                s->uuid, msg->request_id, 0, 0u);
            if (rlen > 0u) {
                s->client->enqueueToGuest(s->workerMsgScratch, rlen);
            }
            it->syncReplyPending = false;
        }
    }

    static void handleWorkerDfin(VtKernelSession *s, const ZizhanVtPvMessage *msg) {
        if (__atomic_load_n(&s->sleepPreempted, __ATOMIC_ACQUIRE) != 0u) {
            handleSleepPreemptOnWorker(s);
        }
        if (s->started && !s->invalidated && s->vpuSessionId != 0u) {
            for (uint32_t step = 0u; step < 32u; ++step) {
                IOLockLock(s->lock);
                const bool stopNow = s->stopping;
                IOLockUnlock(s->lock);
                if (stopNow || zizhan_sleep_in_progress() != 0) {
                    break;
                }
                if (!s->bounceMode && s->vpuSessionId != 0u &&
                    zizhan_vpu_kern_needs_hw_drain(s, s->vpuSessionId) != 0) {
                    if (!bindOneHeldSurfaceToVpu(s) && s->vpuSessionId != 0u && !s->bounceMode) {
                        s->bounceMode = true;
                        (void)zizhan_vpu_kern_disable_zero_copy(s, s->vpuSessionId);
                    }
                }
                if (s->vpuSessionId == 0u) {
                    break;
                }
                ZizhanVpuDecodeOut &decOut = s->workerDecOutScratch;
                zizhan_vpu_mem_zero_local(&decOut, sizeof(decOut));
                int done = 0;
                const int drc = zizhan_vpu_kern_drain_step(
                    s, s->vpuSessionId, ZIZHAN_VPU_FRAME_TIMEOUT_MS, &decOut, &done);
                if (drc == ZIZHAN_VPU_STATUS_ERR_NOT_FOUND ||
                    drc == ZIZHAN_VPU_STATUS_ERR_SLEEPING) {
                    handleSleepPreemptOnWorker(s);
                    break;
                }
                if (drc == ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE) {
                    while (zizhan_vpu_kern_pop_aborted_zc_sids(
                               s, s->vpuSessionId, s->workerAbortedSids,
                               ZIZHAN_VTPV_MAX_HELD_SURFACES) > 0u) {
                    }
                    returnAllHeldSurfacesToGuest(s);
                    if (decOut.crop_width >= ZIZHAN_VPU_MIN_DIM &&
                        decOut.crop_height >= ZIZHAN_VPU_MIN_DIM) {
                        s->width = decOut.crop_width;
                        s->height = decOut.crop_height;
                        s->savedFormat.width = s->width;
                        s->savedFormat.height = s->height;
                    }
                    s->dpbaWidth = s->width;
                    s->dpbaHeight = s->height;
                    s->bounceMode = false;
                    const size_t dpbaLen = zizhan_vtpv_build_dpba(
                        s->workerMsgScratch, sizeof(s->workerMsgScratch),
                        s->workerPlistScratch, sizeof(s->workerPlistScratch),
                        s->uuid, s->width, s->height, s->pixelFormat);
                    if (dpbaLen > 0u) {
                        s->client->enqueueToGuest(s->workerMsgScratch, dpbaLen);
                    }
                    replenishZeroCopySurfaces(s);
                    continue;
                }
                if (drc == ZIZHAN_VPU_STATUS_OK &&
                    (decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                    if ((decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) == 0u &&
                        decOut.crop_width >= ZIZHAN_VPU_MIN_DIM &&
                        decOut.crop_height >= ZIZHAN_VPU_MIN_DIM &&
                        (decOut.crop_width != s->width || decOut.crop_height != s->height ||
                         decOut.crop_width != s->dpbaWidth || decOut.crop_height != s->dpbaHeight)) {
                        returnAllHeldSurfacesToGuest(s);
                        s->width = decOut.crop_width;
                        s->height = decOut.crop_height;
                        s->dpbaWidth = s->width;
                        s->dpbaHeight = s->height;
                        s->savedFormat.width = s->width;
                        s->savedFormat.height = s->height;
                        const size_t dpbaLen = zizhan_vtpv_build_dpba(
                            s->workerMsgScratch, sizeof(s->workerMsgScratch),
                            s->workerPlistScratch, sizeof(s->workerPlistScratch),
                            s->uuid, s->width, s->height, s->pixelFormat);
                        if (dpbaLen > 0u) {
                            s->client->enqueueToGuest(s->workerMsgScratch, dpbaLen);
                        }
                    }
                    (void)emitDecodedOutput(s, &decOut);
                }
                if (drc != ZIZHAN_VPU_STATUS_OK || done != 0) {
                    break;
                }
            }
        }
        drainPendingFrameMetaOnWorker(s, ZIZHAN_VTPV_ERR_OK);
        const size_t rlen = zizhan_vtpv_build_status_reply(
            s->workerMsgScratch, sizeof(s->workerMsgScratch),
            ZIZHAN_VTPV_MSG_DFIN, s->uuid, msg->request_id, 0);
        if (rlen > 0u) {
            s->client->enqueueToGuest(s->workerMsgScratch, rlen);
        }
    }

    static void sessionWorkerMain(void *arg, wait_result_t) {
        auto *s = static_cast<VtKernelSession *>(arg);
        for (;;) {
            IOLockLock(s->lock);
            while (!s->stopping && s->workHead == nullptr) {
                assert_wait(reinterpret_cast<event_t>(&s->workHead), THREAD_UNINT);
                IOLockUnlock(s->lock);
                thread_block(THREAD_CONTINUE_NULL);
                IOLockLock(s->lock);
            }
            if (s->stopping) {
                IOLockUnlock(s->lock);
                break;
            }
            VtWorkItem *it = s->workHead;
            s->workHead = it->next;
            if (!s->workHead) {
                s->workTail = nullptr;
            }
            if (s->workCount > 0u) {
                s->workCount--;
            }
            if (it->kind == kVtWorkKindSleepPreempt) {
                s->preemptItemQueued = false;
            }
            IOLockUnlock(s->lock);

            if (it->kind == kVtWorkKindSleepPreempt) {
                handleSleepPreemptOnWorker(s);
            } else if (zizhan_vtpv_parse_message(
                           it->rawMsg, it->rawLen, &s->workerParsedScratch) == 0) {
                if (it->kind == ZIZHAN_VTPV_MSG_DSTA) {
                    handleWorkerDsta(s, &s->workerParsedScratch);
                } else if (it->kind == ZIZHAN_VTPV_MSG_DFRM) {
                    handleWorkerDfrm(s, it, &s->workerParsedScratch);
                } else if (it->kind == ZIZHAN_VTPV_MSG_DFIN) {
                    handleWorkerDfin(s, &s->workerParsedScratch);
                }
            }
            if (it->syncReplyPending) {
                const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->uuid, it->requestId, ZIZHAN_VTPV_ERR_PARAMETER,
                    ZIZHAN_VTPV_INFO_FRAME_DROPPED);
                if (rlen > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, rlen);
                }
                it->syncReplyPending = false;
            }
            freeWorkItem(it);
        }

        IOLockLock(s->lock);
        s->workerExited = true;
        thread_wakeup(reinterpret_cast<event_t>(&s->workerExited));
        IOLockUnlock(s->lock);
        thread_terminate(current_thread());
    }

    /* [P2-2] Stops worker thread, returns held surfaces via Dfub, and closes underlying VPU session
     * while leaving the VtKernelSession shell alive until '-dec' / DeregisterUUID / clientClose. */
    void invalidateSessionResources(VtKernelSession *s, bool notifyGuestDfub) {
        if (!s || !s->lock) {
            return;
        }
        IOLockLock(s->lock);
        __atomic_store_n(&s->stoppingFlag, 1u, __ATOMIC_RELEASE);
        s->stopping = true;
        s->invalidated = true;
        zizhan_vpu_kern_wake_waiters();
        thread_wakeup(reinterpret_cast<event_t>(&s->pendingHostDone));
        thread_wakeup(reinterpret_cast<event_t>(&s->workHead));
        while (s->tearingDown) {
            assert_wait(reinterpret_cast<event_t>(&s->tearingDown), THREAD_UNINT);
            IOLockUnlock(s->lock);
            thread_block(THREAD_CONTINUE_NULL);
            IOLockLock(s->lock);
        }
        s->tearingDown = true;
        while (s->workerRunning && !s->workerExited) {
            assert_wait(reinterpret_cast<event_t>(&s->workerExited), THREAD_UNINT);
            IOLockUnlock(s->lock);
            thread_block(THREAD_CONTINUE_NULL);
            IOLockLock(s->lock);
        }
        VtWorkItem *rem = s->workHead;
        s->workHead = nullptr;
        s->workTail = nullptr;
        s->workCount = 0u;
        s->preemptItemQueued = false;
        s->workerRunning = false;
        s->workerExited = false;
        thread_t workerToRelease = s->workerThread;
        s->workerThread = THREAD_NULL;
        const uint32_t vpuSidToClose = s->vpuSessionId;
        s->vpuSessionId = 0u;
        IOLockUnlock(s->lock);

        if (workerToRelease != THREAD_NULL) {
            thread_deallocate(workerToRelease);
        }

        /* Drain any queued sync requests cleanly so waiting guest threads never hang */
        while (rem) {
            VtWorkItem *next = rem->next;
            if (notifyGuestDfub && rem->syncReplyPending) {
                const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->uuid, rem->requestId, ZIZHAN_VTPV_ERR_INVALID_SESSION, 0u);
                if (rlen > 0u) {
                    enqueueToGuest(s->workerMsgScratch, rlen);
                }
            }
            freeWorkItem(rem);
            rem = next;
        }

        if (vpuSidToClose != 0u) {
            IOLog("ZIZHAN_VPU_VT: close sess=%u dfrm=%u emitted=%u drop=%u bounce=%u %ux%u\n",
                  vpuSidToClose, s->dfrmCount, s->emittedFrames, s->droppedFrames,
                  s->bounceMode ? 1u : 0u, s->width, s->height);
            zizhan_vpu_kern_close_session(s, vpuSidToClose);
        }
        if (notifyGuestDfub) {
            returnAllHeldSurfacesToGuest(s);
        } else {
            (void)zizhan_vtpv_held_drain_all(&s->heldPool, s->workerUuidPack);
        }
        zizhan_vpu_mem_zero_local(s->frameMeta, sizeof(s->frameMeta));
        s->started = false;
        s->needReopenAfterSleep = false;
        __atomic_store_n(&s->sleepPreempted, 0u, __ATOMIC_RELEASE);

        IOLockLock(s->lock);
        s->tearingDown = false;
        thread_wakeup(reinterpret_cast<event_t>(&s->tearingDown));
        IOLockUnlock(s->lock);
    }

    void releaseSessionRef(VtKernelSession *s) {
        if (!s || !fClientLock) {
            return;
        }
        bool destroyNow = false;
        IOLockLock(fClientLock);
        if (s->refCount > 0u) {
            s->refCount--;
            if (s->refCount == 0u) {
                destroyNow = true;
            }
        }
        IOLockUnlock(fClientLock);

        if (destroyNow) {
            if (s->lock) {
                IOLockFree(s->lock);
                s->lock = nullptr;
            }
            IOFreeData(s, sizeof(VtKernelSession));
        }
    }

    void stopAndDestroyRemovedSession(VtKernelSession *s, bool notifyGuestDfub) {
        if (!s) {
            return;
        }
        invalidateSessionResources(s, notifyGuestDfub);
        releaseSessionRef(s);
    }

    /* Called with fClientLock held: ensures IOSharedDataQueue + fQueueMap exist in fTask */
    bool ensureQueueMappedLocked(mach_vm_address_t *outQueueUserVa) {
        if (!fQueueLock || !fTask || !outQueueUserVa) {
            return false;
        }
        *outQueueUserVa = 0ULL;
        IOLockLock(fQueueLock);
        if (fClosing) {
            IOLockUnlock(fQueueLock);
            return false;
        }
        if (!fQueue) {
            fQueue = unwrapOsPtr(IOSharedDataQueue::withCapacity(ZIZHAN_VTPV_DATA_QUEUE_BYTES));
            if (!fQueue) {
                IOLockUnlock(fQueueLock);
                return false;
            }
        }
        if (!fQueueMap) {
            IOMemoryDescriptor *qd = fQueue->getMemoryDescriptor();
            if (!qd) {
                IOLockUnlock(fQueueLock);
                return false;
            }
            fQueueMap = qd->createMappingInTask(fTask, 0u, kIOMapAnywhere);
            qd->release();
            if (!fQueueMap || fQueueMap->getAddress() == 0ULL) {
                if (fQueueMap) {
                    fQueueMap->release();
                    fQueueMap = nullptr;
                }
                IOLockUnlock(fQueueLock);
                return false;
            }
        }
        *outQueueUserVa = fQueueMap->getAddress();
        IOLockUnlock(fQueueLock);
        return true;
    }

    /* Called with fClientLock held: allocates/grows fSendDesc and maps into fTask via fSendMap */
    bool reallocAndMapSendBufferLocked(size_t newCap) {
        if (!fTask || fClosing) {
            return false;
        }
        IOBufferMemoryDescriptor *nd = IOBufferMemoryDescriptor::inTaskWithOptions(
            kernel_task,
            IOOptionBits(kIODirectionInOut) | IOOptionBits(kIOMemoryKernelUserShared),
            newCap, 4096u);
        if (!nd) {
            return false;
        }
        if (nd->prepare() != kIOReturnSuccess) {
            nd->release();
            return false;
        }
        void *va = nd->getBytesNoCopy();
        if (!va || nd->getLength() < newCap) {
            (void)nd->complete();
            nd->release();
            return false;
        }
        bzero(va, newCap);

        IOMemoryMap *nm = nd->createMappingInTask(fTask, 0u, kIOMapAnywhere);
        if (!nm || nm->getAddress() == 0ULL) {
            if (nm) {
                nm->release();
            }
            (void)nd->complete();
            nd->release();
            return false;
        }

        if (fSendMap) {
            fSendMap->release();
            fSendMap = nullptr;
        }
        if (fSendDesc) {
            if (fSendPrepared) {
                (void)fSendDesc->complete();
                fSendPrepared = false;
            }
            fSendDesc->release();
            fSendDesc = nullptr;
        }
        fSendDesc = nd;
        fSendMap = nm;
        fSendPrepared = true;
        fSendVa = static_cast<uint8_t *>(va);
        fSendCap = newCap;
        return true;
    }

    VtKernelSession *findSessionLocked(const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                       uint32_t *outIdx = nullptr) {
        for (uint32_t i = 0u; i < kMaxClientSessions; ++i) {
            if (fSessions[i] && zizhan_vtpv_uuid_eq(fSessions[i]->uuid, uuid)) {
                if (outIdx) {
                    *outIdx = i;
                }
                return fSessions[i];
            }
        }
        return nullptr;
    }

    void recordRegisteredUuidLocked(const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES]) {
        for (uint32_t i = 0u; i < kMaxRegisteredUuids; ++i) {
            if (fRegisteredUuids[i].inUse &&
                zizhan_vtpv_uuid_eq(fRegisteredUuids[i].uuid, uuid)) {
                return;
            }
        }
        for (uint32_t i = 0u; i < kMaxRegisteredUuids; ++i) {
            if (!fRegisteredUuids[i].inUse) {
                fRegisteredUuids[i].inUse = true;
                zizhan_vpu_mem_copy_local(fRegisteredUuids[i].uuid, uuid, ZIZHAN_VTPV_UUID_BYTES);
                return;
            }
        }
    }

    void clearRegisteredUuidLocked(const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES]) {
        for (uint32_t i = 0u; i < kMaxRegisteredUuids; ++i) {
            if (fRegisteredUuids[i].inUse &&
                zizhan_vtpv_uuid_eq(fRegisteredUuids[i].uuid, uuid)) {
                fRegisteredUuids[i].inUse = false;
                zizhan_vpu_mem_zero_local(fRegisteredUuids[i].uuid, ZIZHAN_VTPV_UUID_BYTES);
            }
        }
    }

    void notifySleepPreempt() {
        if (!fClientLock) {
            return;
        }
        IOLockLock(fClientLock);
        if (!fClosing) {
            for (uint32_t i = 0u; i < kMaxClientSessions; ++i) {
                VtKernelSession *s = fSessions[i];
                if (!s || !s->lock) {
                    continue;
                }
                __atomic_store_n(&s->sleepPreempted, 1u, __ATOMIC_RELEASE);
                IOLockLock(s->lock);
                if (s->workerRunning && !s->stopping && !s->preemptItemQueued) {
                    auto *item = static_cast<VtWorkItem *>(IOMallocData(sizeof(VtWorkItem)));
                    if (item) {
                        bzero(item, sizeof(*item));
                        item->kind = kVtWorkKindSleepPreempt;
                        if (s->workTail) {
                            s->workTail->next = item;
                            s->workTail = item;
                        } else {
                            s->workHead = item;
                            s->workTail = item;
                        }
                        s->workCount++;
                        s->preemptItemQueued = true;
                    }
                }
                thread_wakeup(reinterpret_cast<event_t>(&s->pendingHostDone));
                thread_wakeup(reinterpret_cast<event_t>(&s->workHead));
                IOLockUnlock(s->lock);
            }
        }
        IOLockUnlock(fClientLock);
    }

    int32_t handleGuestMessage(const uint8_t *heapCopy,
                               size_t msgBytes,
                               const uint32_t *surfIds,
                               uint32_t surfCount,
                               bool *outConsumedHeapCopy) {
        *outConsumedHeapCopy = false;
        auto *msgBox = static_cast<ZizhanVtPvMessage *>(IOMallocData(sizeof(ZizhanVtPvMessage)));
        if (!msgBox) {
            return ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
        }
        if (zizhan_vtpv_parse_message(heapCopy, msgBytes, msgBox) != 0) {
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_PARAMETER;
        }
        ZizhanVtPvMessage &msg = *msgBox;

        /* 1. Guest reply to a HostRequest ('Dbuf' or 'Demt') */
        if ((msg.flags & ZIZHAN_VTPV_FLAG_GUEST_REPLY) != 0u) {
            IOLockLock(fClientLock);
            if (!fClosing) {
                VtKernelSession *s = findSessionLocked(msg.uuid);
                if (s) {
                    bool returnLateSurf = false;
                    uint8_t lateUuid[ZIZHAN_VTPV_UUID_BYTES] = {};
                    IOLockLock(s->lock);
                    if (s->pendingHostReqId == msg.request_id) {
                        int32_t gErr = 0;
                        (void)zizhan_vtpv_get_s32(&msg, ZIZHAN_VTPV_KEY_ERR, &gErr);
                        s->replyErr = gErr;
                        s->replySurfId = (surfCount > 0u) ? surfIds[0] : 0u;
                        (void)zizhan_vtpv_get_uuid(&msg, ZIZHAN_VTPV_KEY_UUI, s->replySurfUuid);
                        s->pendingHostDone = true;
                        thread_wakeup(reinterpret_cast<event_t>(&s->pendingHostDone));
                    } else {
                        int32_t gErr = 0;
                        (void)zizhan_vtpv_get_s32(&msg, ZIZHAN_VTPV_KEY_ERR, &gErr);
                        if (gErr == 0 &&
                            zizhan_vtpv_get_uuid(&msg, ZIZHAN_VTPV_KEY_UUI, lateUuid) == 0 &&
                            !zizhan_vtpv_uuid_is_zero(lateUuid)) {
                            returnLateSurf = true;
                        }
                    }
                    IOLockUnlock(s->lock);
                    if (returnLateSurf && fCmdScratch) {
                        const size_t fsz = zizhan_vtpv_build_dfub(
                            fCmdScratch->msg, kReplyScratchBytes, msg.uuid, lateUuid, 1u);
                        if (fsz > 0u) {
                            enqueueToGuest(fCmdScratch->msg, fsz);
                        }
                    }
                }
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 2. Global 'decs' capability discovery */
        if (msg.kind == ZIZHAN_VTPV_MSG_DECS) {
            uint32_t guestVer = ZIZHAN_VTPV_PROTO_VER_DEFAULT;
            (void)zizhan_vtpv_get_u32(&msg, ZIZHAN_VTPV_KEY_VER, &guestVer);
            const uint32_t negVer = zizhan_vtpv_negotiate_version(guestVer);

            IOLockLock(fClientLock);
            if (!fClosing && fCmdScratch) {
                const size_t rlen = zizhan_vtpv_build_decs_reply(
                    fCmdScratch->msg, kReplyScratchBytes,
                    fCmdScratch->plist, kPlistScratchBytes,
                    msg.uuid, msg.request_id, negVer);
                if (rlen > 0u) {
                    enqueueToGuest(fCmdScratch->msg, rlen);
                }
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 3. '+dec' session creation */
        if (msg.kind == ZIZHAN_VTPV_MSG_ADD_DEC) {
            int32_t cod = 0;
            uint32_t guestVer = ZIZHAN_VTPV_PROTO_VER_DEFAULT;
            (void)zizhan_vtpv_get_s32(&msg, ZIZHAN_VTPV_KEY_COD, &cod);
            (void)zizhan_vtpv_get_u32(&msg, ZIZHAN_VTPV_KEY_VER, &guestVer);
            const uint32_t negVer = zizhan_vtpv_negotiate_version(guestVer);
            const uint32_t ucod = static_cast<uint32_t>(cod);

            int32_t createErr = ZIZHAN_VTPV_ERR_OK;
            if (zizhan_vtpv_uuid_is_zero(msg.uuid)) {
                createErr = ZIZHAN_VTPV_ERR_PARAMETER;
            } else if (ucod != ZIZHAN_VTPV_CODEC_AVC1 &&
                       ucod != ZIZHAN_VTPV_CODEC_HVC1 &&
                       ucod != ZIZHAN_VTPV_CODEC_HEV1) {
                createErr = ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
            }

            IOLockLock(fClientLock);
            if (fClosing || !fCmdScratch) {
                IOLockUnlock(fClientLock);
                IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
                return ZIZHAN_VTPV_ERR_INVALID_SESSION;
            }
            if (createErr == ZIZHAN_VTPV_ERR_OK) {
                uint32_t slotIdx = kMaxClientSessions;
                for (uint32_t i = 0u; i < kMaxClientSessions; ++i) {
                    if (!fSessions[i]) {
                        slotIdx = i;
                        break;
                    }
                }
                if (findSessionLocked(msg.uuid) != nullptr) {
                    createErr = ZIZHAN_VTPV_ERR_PARAMETER;
                } else if (slotIdx >= kMaxClientSessions) {
                    createErr = ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
                } else {
                    auto *ns = static_cast<VtKernelSession *>(IOMallocData(sizeof(VtKernelSession)));
                    if (!ns) {
                        createErr = ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
                    } else {
                        bzero(ns, sizeof(*ns));
                        ns->lock = IOLockAlloc();
                        if (!ns->lock) {
                            IOFreeData(ns, sizeof(VtKernelSession));
                            createErr = ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
                        } else {
                            ns->client = this;
                            ns->refCount = 1u;
                            zizhan_vpu_mem_copy_local(ns->uuid, msg.uuid, ZIZHAN_VTPV_UUID_BYTES);
                            ns->negotiatedVer = negVer;
                            ns->codecFourcc = ucod;
                            ns->pixelFormat = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
                            ns->nextHostReqId = 1ULL;
                            ns->nextFrameTag = 1ULL;
                            fSessions[slotIdx] = ns;
                        }
                    }
                }
            }
            const size_t rlen = zizhan_vtpv_build_add_dec_reply(
                fCmdScratch->msg, kReplyScratchBytes,
                fCmdScratch->plist, kPlistScratchBytes,
                msg.uuid, msg.request_id, createErr, negVer);
            if (rlen > 0u) {
                enqueueToGuest(fCmdScratch->msg, rlen);
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 4. Session invalidation ('dinv') & finalization ('-dec') */
        if (msg.kind == ZIZHAN_VTPV_MSG_DINV || msg.kind == ZIZHAN_VTPV_MSG_DEL_DEC) {
            const uint32_t kind = msg.kind;
            const uint64_t reqId = msg.request_id;
            uint8_t localUuid[ZIZHAN_VTPV_UUID_BYTES] = {};
            zizhan_vpu_mem_copy_local(localUuid, msg.uuid, ZIZHAN_VTPV_UUID_BYTES);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));

            VtKernelSession *target = nullptr;
            bool destroyShell = (kind == ZIZHAN_VTPV_MSG_DEL_DEC);

            IOLockLock(fClientLock);
            if (fClosing) {
                IOLockUnlock(fClientLock);
                return ZIZHAN_VTPV_ERR_INVALID_SESSION;
            }
            uint32_t idx = 0u;
            VtKernelSession *found = findSessionLocked(localUuid, &idx);
            if (found) {
                if (destroyShell) {
                    /* '-dec' removes session slot and releases table ref */
                    target = found;
                    fSessions[idx] = nullptr;
                } else {
                    /* [P2-2] 'dinv' keeps VtKernelSession shell in fSessions[idx] until '-dec'! */
                    found->refCount++;
                    target = found;
                }
            }
            IOLockUnlock(fClientLock);

            if (target) {
                if (destroyShell) {
                    stopAndDestroyRemovedSession(target, true);
                } else {
                    invalidateSessionResources(target, true);
                    releaseSessionRef(target);
                }
            }

            if (kind == ZIZHAN_VTPV_MSG_DINV || reqId != 0ULL) {
                IOLockLock(fClientLock);
                if (!fClosing && fCmdScratch) {
                    const size_t rlen = zizhan_vtpv_build_status_reply(
                        fCmdScratch->msg, kReplyScratchBytes, kind, localUuid, reqId, 0);
                    if (rlen > 0u) {
                        enqueueToGuest(fCmdScratch->msg, rlen);
                    }
                }
                IOLockUnlock(fClientLock);
            }
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 5. Synchronous lightweight property & format-check queries */
        IOLockLock(fClientLock);
        if (fClosing || !fCmdScratch) {
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_INVALID_SESSION;
        }
        VtKernelSession *sess = findSessionLocked(msg.uuid);
        if (!sess) {
            const size_t rlen = zizhan_vtpv_build_status_reply(
                fCmdScratch->msg, kReplyScratchBytes,
                msg.kind, msg.uuid, msg.request_id, ZIZHAN_VTPV_ERR_INVALID_SESSION);
            if (rlen > 0u) {
                enqueueToGuest(fCmdScratch->msg, rlen);
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }

        if (msg.kind == ZIZHAN_VTPV_MSG_DSUP) {
            const size_t rlen = zizhan_vtpv_build_dsup_reply(
                fCmdScratch->msg, kReplyScratchBytes,
                fCmdScratch->plist, kPlistScratchBytes,
                msg.uuid, msg.request_id);
            if (rlen > 0u) {
                enqueueToGuest(fCmdScratch->msg, rlen);
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }
        if (msg.kind == ZIZHAN_VTPV_MSG_DCOP) {
            const size_t rlen = zizhan_vtpv_build_dcop_reply(
                &msg, fCmdScratch->msg, kReplyScratchBytes,
                fCmdScratch->plist, kPlistScratchBytes);
            if (rlen > 0u) {
                enqueueToGuest(fCmdScratch->msg, rlen);
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }
        if (msg.kind == ZIZHAN_VTPV_MSG_DSET || msg.kind == ZIZHAN_VTPV_MSG_DMUL) {
            const size_t rlen = zizhan_vtpv_build_status_reply(
                fCmdScratch->msg, kReplyScratchBytes, msg.kind, msg.uuid, msg.request_id, 0);
            if (rlen > 0u) {
                enqueueToGuest(fCmdScratch->msg, rlen);
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }
        if (msg.kind == ZIZHAN_VTPV_MSG_DSAV) {
            const size_t rlen = zizhan_vtpv_build_dsav_reply(
                fCmdScratch->msg, kReplyScratchBytes,
                fCmdScratch->plist, kPlistScratchBytes,
                msg.uuid, msg.request_id);
            if (rlen > 0u) {
                enqueueToGuest(fCmdScratch->msg, rlen);
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }
        if (msg.kind == ZIZHAN_VTPV_MSG_DCAN) {
            const uint8_t *fdsPtr = nullptr;
            size_t fdsLen = 0u;
            int32_t canAccept = 0;
            const uint32_t sessAbiCodec =
                (sess->codecFourcc == ZIZHAN_VTPV_CODEC_AVC1)
                    ? ZIZHAN_VPU_CODEC_H264
                    : ((sess->codecFourcc == ZIZHAN_VTPV_CODEC_HVC1 ||
                        sess->codecFourcc == ZIZHAN_VTPV_CODEC_HEV1)
                           ? ZIZHAN_VPU_CODEC_HEVC
                           : 0u);
            if (!sess->invalidated &&
                sessAbiCodec != 0u &&
                zizhan_vtpv_get_bytes(&msg, ZIZHAN_VTPV_KEY_FDS, ZIZHAN_VTPV_CC_T_FDS, &fdsPtr, &fdsLen) == 0 &&
                zizhan_vtpv_parse_fds(fdsPtr, fdsLen, &fCmdScratch->fd, &fCmdScratch->nal) == ZIZHAN_VTPV_ERR_OK &&
                fCmdScratch->fd.abi_codec == sessAbiCodec &&
                (!sess->hasSavedFormat || fCmdScratch->fd.abi_codec == sess->savedFormat.abi_codec)) {
                canAccept = 1;
            }
            const size_t rlen = zizhan_vtpv_build_dcan_reply(
                fCmdScratch->msg, kReplyScratchBytes, msg.uuid, msg.request_id, canAccept);
            if (rlen > 0u) {
                enqueueToGuest(fCmdScratch->msg, rlen);
            }
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 6. Asynchronous worker commands ('dsta', 'dfrm', 'dfin') */
        if (msg.kind == ZIZHAN_VTPV_MSG_DSTA ||
            msg.kind == ZIZHAN_VTPV_MSG_DFRM ||
            msg.kind == ZIZHAN_VTPV_MSG_DFIN) {
            if (sess->invalidated) {
                const int32_t invErr = (msg.kind == ZIZHAN_VTPV_MSG_DFIN)
                                           ? 0
                                           : ZIZHAN_VTPV_ERR_INVALID_SESSION;
                const size_t rlen = (msg.kind == ZIZHAN_VTPV_MSG_DFRM)
                                        ? zizhan_vtpv_build_dfrm_reply(
                                              fCmdScratch->msg, kReplyScratchBytes,
                                              msg.uuid, msg.request_id, invErr, 0u)
                                        : zizhan_vtpv_build_status_reply(
                                              fCmdScratch->msg, kReplyScratchBytes,
                                              msg.kind, msg.uuid, msg.request_id, invErr);
                if (rlen > 0u) {
                    enqueueToGuest(fCmdScratch->msg, rlen);
                }
                IOLockUnlock(fClientLock);
                IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
                return ZIZHAN_VTPV_ERR_OK;
            }

            IOLockLock(sess->lock);
            if (!sess->workerRunning && !sess->stopping) {
                thread_t th = THREAD_NULL;
                if (kernel_thread_start(sessionWorkerMain, sess, &th) == KERN_SUCCESS) {
                    sess->workerThread = th;
                    sess->workerRunning = true;
                }
            }
            if (!sess->workerRunning || sess->stopping || sess->workCount >= kMaxWorkQueueDepth) {
                IOLockUnlock(sess->lock);
                const size_t rlen =
                    (msg.kind == ZIZHAN_VTPV_MSG_DFRM)
                        ? zizhan_vtpv_build_dfrm_reply(
                              fCmdScratch->msg, kReplyScratchBytes,
                              msg.uuid, msg.request_id, ZIZHAN_VTPV_ERR_ALLOCATION_FAILED,
                              ZIZHAN_VTPV_INFO_FRAME_DROPPED)
                        : zizhan_vtpv_build_status_reply(
                              fCmdScratch->msg, kReplyScratchBytes,
                              msg.kind, msg.uuid, msg.request_id, ZIZHAN_VTPV_ERR_ALLOCATION_FAILED);
                if (rlen > 0u) {
                    enqueueToGuest(fCmdScratch->msg, rlen);
                }
                IOLockUnlock(fClientLock);
                IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
                return ZIZHAN_VTPV_ERR_OK;
            }

            auto *item = static_cast<VtWorkItem *>(IOMallocData(sizeof(VtWorkItem)));
            if (!item) {
                IOLockUnlock(sess->lock);
                IOLockUnlock(fClientLock);
                IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
                return ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
            }
            bzero(item, sizeof(*item));
            item->kind = msg.kind;
            item->requestId = msg.request_id;
            item->rawMsg = const_cast<uint8_t *>(heapCopy);
            item->rawLen = msgBytes;
            *outConsumedHeapCopy = true;

            if (msg.kind == ZIZHAN_VTPV_MSG_DFRM) {
                uint32_t dfl = 0u;
                (void)zizhan_vtpv_get_u32(&msg, ZIZHAN_VTPV_KEY_DFL, &dfl);
                if ((dfl & ZIZHAN_VTPV_DEC_FLAG_ASYNC) != 0u) {
                    /* Async decode: send dfrm FlagReply immediately, Demt arrives later */
                    const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                        fCmdScratch->msg, kReplyScratchBytes,
                        msg.uuid, msg.request_id, 0, ZIZHAN_VTPV_INFO_ASYNCHRONOUS);
                    if (rlen > 0u) {
                        enqueueToGuest(fCmdScratch->msg, rlen);
                    }
                    item->syncReplyPending = false;
                } else {
                    item->syncReplyPending = true;
                }
            }

            if (sess->workTail) {
                sess->workTail->next = item;
                sess->workTail = item;
            } else {
                sess->workHead = item;
                sess->workTail = item;
            }
            sess->workCount++;
            thread_wakeup(reinterpret_cast<event_t>(&sess->workHead));
            IOLockUnlock(sess->lock);
            IOLockUnlock(fClientLock);
            IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
            return ZIZHAN_VTPV_ERR_OK;
        }

        const size_t rlen = zizhan_vtpv_build_status_reply(
            fCmdScratch->msg, kReplyScratchBytes,
            msg.kind, msg.uuid, msg.request_id, ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);
        if (rlen > 0u) {
            enqueueToGuest(fCmdScratch->msg, rlen);
        }
        IOLockUnlock(fClientLock);
        IOFreeData(msgBox, sizeof(ZizhanVtPvMessage));
        return ZIZHAN_VTPV_ERR_OK;
    }

    /* [P0-3] Shuts down sessions, queue, and task memory mappings on clientClose()/stop() while
     * keeping fClientLock, fQueueLock, and fCmdScratch valid until OSObject::free()! */
    void shutdownClientConnection() {
        unregisterActiveClient();

        VtKernelSession *local[kMaxClientSessions] = {};
        if (fClientLock) {
            IOLockLock(fClientLock);
            fClosing = true;
            for (uint32_t i = 0u; i < kMaxClientSessions; ++i) {
                local[i] = fSessions[i];
                fSessions[i] = nullptr;
            }
            for (uint32_t i = 0u; i < kMaxRegisteredUuids; ++i) {
                fRegisteredUuids[i].inUse = false;
                zizhan_vpu_mem_zero_local(fRegisteredUuids[i].uuid, ZIZHAN_VTPV_UUID_BYTES);
            }
            if (fSendMap) {
                fSendMap->release();
                fSendMap = nullptr;
            }
            if (fSendDesc) {
                if (fSendPrepared) {
                    (void)fSendDesc->complete();
                    fSendPrepared = false;
                }
                fSendDesc->release();
                fSendDesc = nullptr;
            }
            fSendVa = nullptr;
            fSendCap = 0u;
            IOLockUnlock(fClientLock);
        }

        for (uint32_t i = 0u; i < kMaxClientSessions; ++i) {
            if (local[i]) {
                stopAndDestroyRemovedSession(local[i], false);
            }
        }

        if (fQueueLock) {
            IOLockLock(fQueueLock);
            clearPendingOutboundLocked();
            if (fQueueMap) {
                fQueueMap->release();
                fQueueMap = nullptr;
            }
            if (fQueue) {
                fQueue->setNotificationPort(MACH_PORT_NULL);
                fQueue->release();
                fQueue = nullptr;
            }
            IOLockUnlock(fQueueLock);
        }
    }

    IOReturn clientClose() override {
        shutdownClientConnection();
        terminate();
        return kIOReturnSuccess;
    }

    void stop(IOService *provider) override {
        shutdownClientConnection();
        IOUserClient::stop(provider);
    }

    /* [P0-3] Free locks and heap scratch ONLY when OSObject refcount reaches 0! */
    void free() override {
        shutdownClientConnection();
        if (fCmdScratch) {
            IOFreeData(fCmdScratch, sizeof(VtCmdScratch));
            fCmdScratch = nullptr;
        }
        if (fQueueLock) {
            IOLockFree(fQueueLock);
            fQueueLock = nullptr;
        }
        if (fClientLock) {
            IOLockFree(fClientLock);
            fClientLock = nullptr;
        }
        fTask = nullptr;
        IOUserClient::free();
    }

    IOReturn registerNotificationPort(mach_port_t port, UInt32 type, UInt32) override {
        if (type != 0u) {
            return kIOReturnBadArgument;
        }
        if (!fQueueLock) {
            return kIOReturnNotReady;
        }
        IOLockLock(fQueueLock);
        if (fClosing || !fQueue) {
            IOLockUnlock(fQueueLock);
            return kIOReturnNotReady;
        }
        fQueue->setNotificationPort(port);
        IOLockUnlock(fQueueLock);
        return kIOReturnSuccess;
    }

    IOReturn clientMemoryForType(UInt32 type, IOOptionBits *options, IOMemoryDescriptor **memory) override {
        if (!options || !memory || !fClientLock || !fQueueLock) {
            return kIOReturnBadArgument;
        }
        *options = 0u;
        *memory = nullptr;

        if (type == kZizhanVtPvMemRecvQueue) {
            IOLockLock(fQueueLock);
            IOMemoryDescriptor *qd = (!fClosing && fQueue) ? fQueue->getMemoryDescriptor() : nullptr;
            IOLockUnlock(fQueueLock);
            if (!qd) {
                return kIOReturnNoMemory;
            }
            *memory = qd;
            return kIOReturnSuccess;
        }
        if (type == kZizhanVtPvMemSendBuffer) {
            IOLockLock(fClientLock);
            if (fClosing || !fSendDesc) {
                IOLockUnlock(fClientLock);
                return kIOReturnNoMemory;
            }
            fSendDesc->retain();
            *memory = fSendDesc;
            IOLockUnlock(fClientLock);
            return kIOReturnSuccess;
        }
        return kIOReturnBadArgument;
    }

    IOReturn externalMethod(uint32_t selector,
                            IOExternalMethodArguments *args,
                            IOExternalMethodDispatch *,
                            OSObject *,
                            void *) override {
        if (!args || !fClientLock || !fQueueLock) {
            return kIOReturnBadArgument;
        }
        const int shapeRc = zizhan_vtpv_validate_selector_io(
            selector,
            args->scalarInputCount,
            args->structureInputSize,
            args->scalarOutputCount,
            args->structureOutputSize);
        if (shapeRc != ZIZHAN_VPU_STATUS_OK) {
            return (shapeRc == ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED)
                       ? kIOReturnUnsupported
                       : kIOReturnBadArgument;
        }

        switch (selector) {
        case ZizhanVtPvSelUpdateBuffers: {
            if (!args->scalarInput || !args->scalarOutput) {
                return kIOReturnBadArgument;
            }
            IOLockLock(fClientLock);
            if (fClosing || !fTask) {
                IOLockUnlock(fClientLock);
                return kIOReturnNotReady;
            }
            const size_t wantCap = zizhan_vtpv_round_send_capacity(args->scalarInput[0], fSendCap);
            if (wantCap == 0u) {
                IOLockUnlock(fClientLock);
                return kIOReturnNoMemory;
            }
            mach_vm_address_t queueUserVa = 0ULL;
            if (!ensureQueueMappedLocked(&queueUserVa)) {
                IOLockUnlock(fClientLock);
                return kIOReturnNoMemory;
            }
            if ((!fSendDesc || !fSendMap || wantCap > fSendCap) &&
                !reallocAndMapSendBufferLocked(wantCap)) {
                IOLockUnlock(fClientLock);
                return kIOReturnNoMemory;
            }
            args->scalarOutput[0] = static_cast<uint64_t>(fSendCap);
            args->scalarOutput[1] = static_cast<uint64_t>(fSendMap->getAddress());
            args->scalarOutput[2] = static_cast<uint64_t>(queueUserVa);
            IOLockUnlock(fClientLock);
            return kIOReturnSuccess;
        }

        case ZizhanVtPvSelRegisterUUID: {
            if (!args->structureInput) {
                return kIOReturnBadArgument;
            }
            const auto *uuid = static_cast<const uint8_t *>(args->structureInput);
            if (zizhan_vtpv_uuid_is_zero(uuid)) {
                return kIOReturnBadArgument;
            }
            IOLockLock(fClientLock);
            if (fClosing) {
                IOLockUnlock(fClientLock);
                return kIOReturnNotReady;
            }
            recordRegisteredUuidLocked(uuid);
            IOLockUnlock(fClientLock);
            return kIOReturnSuccess;
        }

        case ZizhanVtPvSelDeregisterUUID: {
            if (!args->structureInput) {
                return kIOReturnBadArgument;
            }
            uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES] = {};
            zizhan_vpu_mem_copy_local(
                uuid, static_cast<const uint8_t *>(args->structureInput), ZIZHAN_VTPV_UUID_BYTES);

            VtKernelSession *victim = nullptr;
            IOLockLock(fClientLock);
            if (fClosing) {
                IOLockUnlock(fClientLock);
                return kIOReturnNotReady;
            }
            clearRegisteredUuidLocked(uuid);
            uint32_t idx = 0u;
            VtKernelSession *found = findSessionLocked(uuid, &idx);
            if (found) {
                victim = found;
                fSessions[idx] = nullptr;
            }
            IOLockUnlock(fClientLock);

            if (victim) {
                stopAndDestroyRemovedSession(victim, false);
            }
            return kIOReturnSuccess;
        }

        case ZizhanVtPvSelSendMessage: {
            if (!args->scalarInput || !args->scalarOutput) {
                return kIOReturnBadArgument;
            }
            const uint64_t msgBytes64 = args->scalarInput[0];
            if (msgBytes64 < ZIZHAN_VTPV_HEADER_BYTES ||
                msgBytes64 > ZIZHAN_VTPV_MAX_SEND_BYTES) {
                args->scalarOutput[0] = static_cast<uint64_t>(
                    static_cast<int64_t>(ZIZHAN_VTPV_ERR_PARAMETER));
                return kIOReturnSuccess;
            }
            uint32_t surfIds[ZIZHAN_VTPV_MAX_SURFACES_PER_MSG] = {};
            uint32_t surfCount = 0u;
            for (uint32_t i = 0u; i < ZIZHAN_VTPV_MAX_SURFACES_PER_MSG; ++i) {
                const uint64_t rawSid = args->scalarInput[1u + i];
                if (rawSid != 0ULL) {
                    if (rawSid > 0xffffffffULL) {
                        args->scalarOutput[0] = static_cast<uint64_t>(
                            static_cast<int64_t>(ZIZHAN_VTPV_ERR_PARAMETER));
                        return kIOReturnSuccess;
                    }
                    surfIds[surfCount++] = static_cast<uint32_t>(rawSid);
                }
            }
            const size_t msgBytes = static_cast<size_t>(msgBytes64);

            /* Copy message out of shared memory once under fClientLock to eliminate TOCTOU */
            uint8_t *heapCopy = static_cast<uint8_t *>(IOMallocData(msgBytes));
            if (!heapCopy) {
                args->scalarOutput[0] = static_cast<uint64_t>(
                    static_cast<int64_t>(ZIZHAN_VTPV_ERR_ALLOCATION_FAILED));
                return kIOReturnSuccess;
            }
            IOLockLock(fClientLock);
            if (fClosing) {
                IOLockUnlock(fClientLock);
                IOFreeData(heapCopy, msgBytes);
                return kIOReturnNotReady;
            }
            if (!fSendVa || msgBytes > fSendCap) {
                IOLockUnlock(fClientLock);
                IOFreeData(heapCopy, msgBytes);
                args->scalarOutput[0] = static_cast<uint64_t>(
                    static_cast<int64_t>(ZIZHAN_VTPV_ERR_PARAMETER));
                return kIOReturnSuccess;
            }
            zizhan_vpu_mem_copy_local(heapCopy, fSendVa, msgBytes);
            IOLockUnlock(fClientLock);

            bool consumed = false;
            const int32_t st = handleGuestMessage(heapCopy, msgBytes, surfIds, surfCount, &consumed);
            if (!consumed) {
                IOFreeData(heapCopy, msgBytes);
            }
            args->scalarOutput[0] = static_cast<uint64_t>(static_cast<int64_t>(st));
            return kIOReturnSuccess;
        }

        case ZizhanVtPvSelQueueDrained: {
            IOLockLock(fQueueLock);
            if (!fClosing && fQueue) {
                flushPendingOutboundLocked();
            }
            IOLockUnlock(fQueueLock);
            return kIOReturnSuccess;
        }

        default:
            return kIOReturnUnsupported;
        }
    }
};
OSDefineMetaClassAndStructors(AppleVideoToolboxParavirtualizationUserClient, IOUserClient)

extern "C" void zizhan_vpu_vt_on_sleep_preempt(void) {
    if (!gVtClientsLock) {
        return;
    }
    IOLockLock(gVtClientsLock);
    for (uint32_t i = 0u; i < kMaxActiveClients; ++i) {
        if (gVtClients[i]) {
            gVtClients[i]->notifySleepPreempt();
        }
    }
    IOLockUnlock(gVtClientsLock);
}

extern "C" void zizhan_vpu_vt_start(void) {
    uint32_t vtArg = 1u;
    uint32_t svcArg = 1u;
    uint32_t probeArg = 0u;
    const int hasVt = PE_parse_boot_argn("zizhan_vpu_vt", &vtArg, sizeof(vtArg)) ? 1 : 0;
    const int hasSvc = PE_parse_boot_argn("zizhan_vpu_service", &svcArg, sizeof(svcArg)) ? 1 : 0;
    const int hasProbe = PE_parse_boot_argn("zizhan_vpu_probe", &probeArg, sizeof(probeArg)) ? 1 : 0;
    if (zizhan_vtpv_driver_gate(hasVt, vtArg, hasSvc, svcArg, hasProbe, probeArg) == 0) {
        return;
    }
    if (gVtDriverInstance != nullptr) {
        return;
    }
    if (!boardIsZizhanVt()) {
        IOLog("ZIZHAN_VPU_VT: SKIP foreign-board\n");
        return;
    }
    if (zizhan_vpu_service_ensure_ready() != 0) {
        IOLog("ZIZHAN_VPU_VT: FAIL vpu-service-prereq\n");
        return;
    }
    if (!gVtClientsLock) {
        gVtClientsLock = IOLockAlloc();
        if (!gVtClientsLock) {
            IOLog("ZIZHAN_VPU_VT: FAIL alloc-clients-lock\n");
            return;
        }
    }

    void *h = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!h) {
        IOLog("ZIZHAN_VPU_VT: FAIL preModLoad\n");
        return;
    }
    ZizhanVtParavirtStaticInit();
    if (OSMetaClass::postModLoad(h) != 0) {
        IOLog("ZIZHAN_VPU_VT: FAIL postModLoad\n");
        return;
    }

    IOService *parent = IOService::getResourceService();
    if (!parent) {
        parent = IOService::getPlatform();
    }
    AppleVideoToolboxParavirtualizationDriver *drv =
        OSTypeAlloc(AppleVideoToolboxParavirtualizationDriver);
    if (!drv || !parent || !drv->init() || !drv->attach(parent) || !drv->start(parent)) {
        if (drv) {
            if (drv->getProvider() && parent) {
                drv->detach(parent);
            }
            drv->release();
        }
        IOLog("ZIZHAN_VPU_VT: FAIL attach-start\n");
        return;
    }

    (void)drv->startDriver();
    gVtDriverInstance = drv;
    drv->release(); /* Retained by provider attachment */
    IOLog("ZIZHAN_VPU_VT: published class=%s ver=%u zc_align=128x32 pm_state=OFF\n",
          ZIZHAN_VTPV_DRIVER_CLASS, ZIZHAN_VTPV_PROTO_VER_DEFAULT);
}
