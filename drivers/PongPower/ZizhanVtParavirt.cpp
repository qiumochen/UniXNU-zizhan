/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-2): AppleVideoToolboxParavirtualizationDriver +
 * AppleVideoToolboxParavirtualizationUserClient (22H374 selectors 0..4, 'vtpv' FigAtom ,ver=4)
 * with MiniIOSurface 128x32=4096 zero-copy NV12 DMA & bounded bounce-copy fallback on top of
 * ZizhanVpuService.
 *
 * Strict opt-in & safety invariants:
 *   - Disabled unless boot-arg zizhan_vpu_vt=1 (default OFF: 0 RAM, 0 registration, 0 mW);
 *   - Selector 3 copies guest 'vtpv' messages out of shared memory into kernel heap immediately
 *     (eliminating shared-memory TOCTOU races) and NEVER blocks on Dbuf/Demt guest replies;
 *   - Per-session dedicated kernel worker thread runs Dbuf/Demt outside gVpuLock (acyclic lock
 *     hierarchy) and aborts immediately on dinv / -dec / Teardown / clientClose / WillSleep;
 *   - Delegates all hardware boot, HFI Gen2 AVC/HEVC multi-frame decode, dual-SID 0x2180+0x2187
 *     ArmSmmu4KLive surface cache, 1500 ms Step 10 two-phase autosuspend, and SMMU quarantine to
 *     ZizhanVpuService. */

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

constexpr uint32_t kMaxClientSessions     = 4u;
constexpr uint32_t kMaxPrefetchSurfaces   = 8u;
constexpr uint32_t kTargetZcPrefetch      = 4u;
constexpr uint32_t kMaxWorkQueueDepth     = 64u;
constexpr size_t   kReplyScratchBytes     = ZIZHAN_VTPV_MAX_HOST_MSG_BYTES;
constexpr size_t   kPlistScratchBytes     = 2048u;
constexpr uint32_t kGuestReplyTimeoutMs   = 1500u;

static AppleVideoToolboxParavirtualizationDriver *gVtDriverInstance = nullptr;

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
    switch (st) {
    case ZIZHAN_VPU_STATUS_OK:
    case ZIZHAN_VPU_STATUS_NEED_MORE:
        return ZIZHAN_VTPV_ERR_OK;
    case ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED:
        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
    case ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT:
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    case ZIZHAN_VPU_STATUS_ERR_NO_MEMORY:
        return ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
    case ZIZHAN_VPU_STATUS_ERR_BAD_ARG:
    case ZIZHAN_VPU_STATUS_ERR_ABI:
        return ZIZHAN_VTPV_ERR_PARAMETER;
    default:
        return ZIZHAN_VTPV_ERR_MALFUNCTION;
    }
}

struct VtWorkItem {
    VtWorkItem *next = nullptr;
    uint32_t kind = 0u;
    uint64_t requestId = 0ULL;
    uint8_t *rawMsg = nullptr;
    size_t rawLen = 0u;
    bool syncReplyPending = false;
};

struct VtHeldSurface {
    bool inUse = false;
    uint32_t iosurfaceId = 0u;
    uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES] = {};
};

struct VtFrameMeta {
    bool valid = false;
    uint64_t tag = 0ULL;
    int64_t guestFrameRef = 0LL;
    uint32_t guestFlags = 0u;
    uint64_t syncReqId = 0ULL;
    bool needSyncReply = false;
};

struct VtKernelSession {
    AppleVideoToolboxParavirtualizationUserClient *client = nullptr;
    IOLock *lock = nullptr;

    uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES] = {};
    uint32_t negotiatedVer = ZIZHAN_VTPV_PROTO_VER_DEFAULT;
    uint32_t codecFourcc = 0u;
    uint32_t vpuSessionId = 0u;
    uint32_t width = 0u;
    uint32_t height = 0u;
    uint32_t pixelFormat = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;

    bool started = false;
    bool bounceMode = false;
    bool stopping = false;
    bool workerRunning = false;
    bool workerExited = false;
    thread_t workerThread = THREAD_NULL;

    /* FIFO work queue for dsta / dfrm / dfin */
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

    /* Active zero-copy or pre-fetched CVPixelBufferPool surfaces owned by host */
    VtHeldSurface heldSurfaces[kMaxPrefetchSurfaces] = {};

    /* Frame correlation table (maps internal tag -> guest ',frm' + sync reply info) */
    uint64_t nextFrameTag = 1ULL;
    VtFrameMeta frameMeta[64] = {};

    /* Heap-only worker scratch buffers (never on 16 KiB kernel stack) */
    uint8_t workerMsgScratch[kReplyScratchBytes] = {};
    uint8_t workerPlistScratch[kPlistScratchBytes] = {};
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

    IOLock *fClientLock = nullptr;
    IOLock *fQueueLock = nullptr;
    IOSharedDataQueue *fQueue = nullptr;
    IOBufferMemoryDescriptor *fSendDesc = nullptr;
    bool fSendPrepared = false;
    uint8_t *fSendVa = nullptr;
    size_t fSendCap = 0u;
    bool fClosing = false;

    VtKernelSession *fSessions[kMaxClientSessions] = {};
    uint8_t *fCmdMsgScratch = nullptr;
    uint8_t *fCmdPlistScratch = nullptr;
    ZizhanVpuNalState *fCmdNalScratch = nullptr;

public:
    bool initWithTask(task_t owningTask, void *securityToken, UInt32 type, OSDictionary *properties) override {
        if (!IOUserClient::initWithTask(owningTask, securityToken, type, properties)) {
            return false;
        }
        fClientLock = IOLockAlloc();
        fQueueLock = IOLockAlloc();
        fCmdMsgScratch = static_cast<uint8_t *>(IOMallocData(kReplyScratchBytes));
        fCmdPlistScratch = static_cast<uint8_t *>(IOMallocData(kPlistScratchBytes));
        fCmdNalScratch = static_cast<ZizhanVpuNalState *>(IOMallocData(sizeof(ZizhanVpuNalState)));
        if (!fClientLock || !fQueueLock || !fCmdMsgScratch || !fCmdPlistScratch || !fCmdNalScratch) {
            releaseClientResources();
            return false;
        }
        return true;
    }

    bool start(IOService *provider) override {
        if (!OSDynamicCast(AppleVideoToolboxParavirtualizationDriver, provider) ||
            !IOUserClient::start(provider)) {
            return false;
        }
        return ensureTransportBuffersLocked();
    }

    void enqueueToGuest(const void *data, size_t len) {
        if (!data || len == 0u || len > ZIZHAN_VTPV_MAX_HOST_MSG_BYTES || !fQueueLock) {
            return;
        }
        IOLockLock(fQueueLock);
        if (fQueue && !fClosing) {
            (void)fQueue->enqueue(const_cast<void *>(data), static_cast<UInt32>(len));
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

    static void recordHeldSurface(VtKernelSession *s,
                                  uint32_t sid,
                                  const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES]) {
        for (uint32_t i = 0u; i < kMaxPrefetchSurfaces; ++i) {
            if (!s->heldSurfaces[i].inUse) {
                s->heldSurfaces[i].inUse = true;
                s->heldSurfaces[i].iosurfaceId = sid;
                zizhan_vpu_mem_copy_local(s->heldSurfaces[i].uuid, uuid, ZIZHAN_VTPV_UUID_BYTES);
                return;
            }
        }
    }

    static bool popHeldSurfaceBySid(VtKernelSession *s,
                                    uint32_t sid,
                                    uint8_t outUuid[ZIZHAN_VTPV_UUID_BYTES]) {
        for (uint32_t i = 0u; i < kMaxPrefetchSurfaces; ++i) {
            if (s->heldSurfaces[i].inUse && s->heldSurfaces[i].iosurfaceId == sid) {
                zizhan_vpu_mem_copy_local(outUuid, s->heldSurfaces[i].uuid, ZIZHAN_VTPV_UUID_BYTES);
                s->heldSurfaces[i].inUse = false;
                s->heldSurfaces[i].iosurfaceId = 0u;
                return true;
            }
        }
        return false;
    }

    static uint32_t countHeldSurfaces(const VtKernelSession *s) {
        uint32_t cnt = 0u;
        for (uint32_t i = 0u; i < kMaxPrefetchSurfaces; ++i) {
            if (s->heldSurfaces[i].inUse) {
                ++cnt;
            }
        }
        return cnt;
    }

    static void returnAllHeldSurfacesToGuest(VtKernelSession *s) {
        if (!s || !s->client) {
            return;
        }
        uint8_t packedUuids[kMaxPrefetchSurfaces * ZIZHAN_VTPV_UUID_BYTES];
        uint32_t count = 0u;
        for (uint32_t i = 0u; i < kMaxPrefetchSurfaces; ++i) {
            if (s->heldSurfaces[i].inUse) {
                zizhan_vpu_mem_copy_local(
                    packedUuids + count * ZIZHAN_VTPV_UUID_BYTES,
                    s->heldSurfaces[i].uuid,
                    ZIZHAN_VTPV_UUID_BYTES);
                s->heldSurfaces[i].inUse = false;
                s->heldSurfaces[i].iosurfaceId = 0u;
                ++count;
            }
        }
        if (count > 0u) {
            const size_t sz = zizhan_vtpv_build_dfub(
                s->workerMsgScratch, sizeof(s->workerMsgScratch),
                s->uuid, packedUuids, count);
            if (sz > 0u) {
                s->client->enqueueToGuest(s->workerMsgScratch, sz);
            }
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
                                      uint8_t outUuid[ZIZHAN_VTPV_UUID_BYTES]) {
        if (!s || !s->client || !pkt || pktLen == 0u) {
            return -1;
        }
        IOLockLock(s->lock);
        if (s->stopping || zizhan_sleep_in_progress() != 0) {
            IOLockUnlock(s->lock);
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
            if (s->pendingHostDone || s->stopping || zizhan_sleep_in_progress() != 0) {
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

    static bool requestGuestSurface(VtKernelSession *s,
                                    int64_t frameRef,
                                    uint32_t *outSurfId,
                                    uint8_t outUuid[ZIZHAN_VTPV_UUID_BYTES]) {
        IOLockLock(s->lock);
        const uint64_t reqId = s->nextHostReqId++;
        IOLockUnlock(s->lock);

        const size_t len = zizhan_vtpv_build_dbuf(
            s->workerMsgScratch, sizeof(s->workerMsgScratch), s->uuid, reqId, frameRef);
        if (len == 0u) {
            return false;
        }
        int32_t gErr = -1;
        uint32_t sid = 0u;
        if (sendHostRequestAndWait(s, reqId, s->workerMsgScratch, len, &gErr, &sid, outUuid) != 0) {
            return false;
        }
        if (gErr != 0 || sid == 0u) {
            return false;
        }
        *outSurfId = sid;
        return true;
    }

    static void recordFrameMeta(VtKernelSession *s,
                                uint64_t tag,
                                int64_t guestFrm,
                                uint32_t dfl,
                                uint64_t syncReqId,
                                bool needSyncReply) {
        VtFrameMeta &fm = s->frameMeta[tag % 64u];
        fm.valid = true;
        fm.tag = tag;
        fm.guestFrameRef = guestFrm;
        fm.guestFlags = dfl;
        fm.syncReqId = syncReqId;
        fm.needSyncReply = needSyncReply;
    }

    static bool lookupFrameMeta(VtKernelSession *s, uint64_t tag, VtFrameMeta *out) {
        VtFrameMeta &fm = s->frameMeta[tag % 64u];
        if (fm.valid && fm.tag == tag) {
            *out = fm;
            fm.valid = false;
            return true;
        }
        for (uint32_t i = 0u; i < 64u; ++i) {
            if (s->frameMeta[i].valid && s->frameMeta[i].tag == tag) {
                *out = s->frameMeta[i];
                s->frameMeta[i].valid = false;
                return true;
            }
        }
        return false;
    }

    static int emitDecodedOutput(VtKernelSession *s, const ZizhanVpuDecodeOut *dec) {
        IOLockLock(s->lock);
        const bool abortNow = s->stopping;
        IOLockUnlock(s->lock);
        if (abortNow) {
            return -1;
        }

        VtFrameMeta fm{};
        if (!lookupFrameMeta(s, dec->out_frame_id, &fm)) {
            fm.guestFrameRef = static_cast<int64_t>(dec->out_frame_id);
        }

        uint8_t surfUuid[ZIZHAN_VTPV_UUID_BYTES] = {};
        uint32_t infoFlags = ((fm.guestFlags & ZIZHAN_VTPV_DEC_FLAG_ASYNC) != 0u)
                                 ? ZIZHAN_VTPV_INFO_ASYNCHRONOUS
                                 : 0u;
        const bool dontEmit = ((fm.guestFlags & ZIZHAN_VTPV_DEC_FLAG_DONT_EMIT) != 0u);

        if ((dec->out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u) {
            const uint32_t boundSid = static_cast<uint32_t>(dec->reserved[0]);
            if (!popHeldSurfaceBySid(s, boundSid, surfUuid)) {
                return ZIZHAN_VTPV_ERR_MALFUNCTION;
            }
            if (dontEmit) {
                /* Return un-emitted surface to CVPixelBufferPool via Dfub */
                const size_t fsz = zizhan_vtpv_build_dfub(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch), s->uuid, surfUuid, 1u);
                if (fsz > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, fsz);
                }
                infoFlags |= ZIZHAN_VTPV_INFO_FRAME_DROPPED;
            }
        } else {
            if (dontEmit) {
                infoFlags |= ZIZHAN_VTPV_INFO_FRAME_DROPPED;
            } else {
                uint32_t dstSid = 0u;
                /* Reuse an already-prefetched surface if switching to bounceMode, else request Dbuf */
                for (uint32_t i = 0u; i < kMaxPrefetchSurfaces; ++i) {
                    if (s->heldSurfaces[i].inUse) {
                        dstSid = s->heldSurfaces[i].iosurfaceId;
                        zizhan_vpu_mem_copy_local(
                            surfUuid, s->heldSurfaces[i].uuid, ZIZHAN_VTPV_UUID_BYTES);
                        s->heldSurfaces[i].inUse = false;
                        s->heldSurfaces[i].iosurfaceId = 0u;
                        break;
                    }
                }
                if (dstSid == 0u && !requestGuestSurface(s, fm.guestFrameRef, &dstSid, surfUuid)) {
                    return ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
                }
                const int brc = zizhan_vpu_kern_bounce_to_iosurface(
                    s, s->vpuSessionId, dstSid, dec);
                if (brc != ZIZHAN_VPU_STATUS_OK) {
                    const size_t fsz = zizhan_vtpv_build_dfub(
                        s->workerMsgScratch, sizeof(s->workerMsgScratch), s->uuid, surfUuid, 1u);
                    if (fsz > 0u) {
                        s->client->enqueueToGuest(s->workerMsgScratch, fsz);
                    }
                    return vpuStatusToVtErr(brc);
                }
            }
        }

        IOLockLock(s->lock);
        if (s->stopping) {
            IOLockUnlock(s->lock);
            return -1;
        }
        const uint64_t demtReqId = s->nextHostReqId++;
        IOLockUnlock(s->lock);

        const size_t dlen = zizhan_vtpv_build_demt(
            s->workerMsgScratch, sizeof(s->workerMsgScratch),
            s->uuid, demtReqId, fm.guestFrameRef, 0, infoFlags, surfUuid);
        if (dlen > 0u) {
            (void)sendHostRequestAndWait(
                s, demtReqId, s->workerMsgScratch, dlen, nullptr, nullptr, nullptr);
        }

        if (fm.needSyncReply) {
            const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                s->workerMsgScratch, sizeof(s->workerMsgScratch),
                s->uuid, fm.syncReqId, 0, infoFlags);
            if (rlen > 0u) {
                s->client->enqueueToGuest(s->workerMsgScratch, rlen);
            }
        }
        return 0;
    }

    /* Pre-fetches up to kTargetZcPrefetch surfaces from CVPixelBufferPool for hardware zero-copy.
     * Falls back cleanly to bounceMode if the guest surface layout is not 128x32=4096 aligned. */
    static void replenishZeroCopySurfaces(VtKernelSession *s) {
        if (s->bounceMode || s->vpuSessionId == 0u) {
            return;
        }
        while (countHeldSurfaces(s) < kTargetZcPrefetch) {
            IOLockLock(s->lock);
            const bool stopNow = s->stopping;
            IOLockUnlock(s->lock);
            if (stopNow || zizhan_sleep_in_progress() != 0) {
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
                recordHeldSurface(s, sid, suuid);
            } else {
                /* Surface does not meet 128x32=4096 zero-copy invariants: switch cleanly to bounce-copy! */
                s->bounceMode = true;
                recordHeldSurface(s, sid, suuid);
                break;
            }
        }
    }

    static void handleWorkerDsta(VtKernelSession *s, const ZizhanVtPvMessage *msg) {
        int32_t vtErr = ZIZHAN_VTPV_ERR_OK;
        const uint8_t *fdsPtr = nullptr;
        size_t fdsLen = 0u;
        ZizhanVtPvFormatDesc fd{};

        if (zizhan_vtpv_get_bytes(msg, ZIZHAN_VTPV_KEY_FDS, ZIZHAN_VTPV_CC_T_FDS, &fdsPtr, &fdsLen) != 0) {
            vtErr = ZIZHAN_VTPV_ERR_PARAMETER;
        } else {
            vtErr = zizhan_vtpv_parse_fds(fdsPtr, fdsLen, &fd, &s->workerNalScratch);
        }

        if (vtErr == ZIZHAN_VTPV_ERR_OK) {
            if (s->vpuSessionId != 0u) {
                returnAllHeldSurfacesToGuest(s);
                zizhan_vpu_kern_close_session(s, s->vpuSessionId);
                s->vpuSessionId = 0u;
                s->started = false;
            }

            ZizhanVpuOpenArgs openIn{};
            ZizhanVpuOpenOut openOut{};
            openIn.abi_version = ZIZHAN_VPU_ABI_VERSION;
            openIn.codec = fd.abi_codec;
            openIn.width = fd.width;
            openIn.height = fd.height;
            openIn.fps_num = 30u;
            openIn.fps_den = 1u;
            openIn.flags = ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER;

            int vrc = zizhan_vpu_kern_open_session(&openIn, s, &openOut);
            if (vrc == ZIZHAN_VPU_STATUS_OK) {
                zizhan_vpu_mem_zero_local(&s->workerCfgScratch, sizeof(s->workerCfgScratch));
                s->workerCfgScratch.abi_version = ZIZHAN_VPU_ABI_VERSION;
                s->workerCfgScratch.session_id = openOut.session_id;
                s->workerCfgScratch.nal_format = fd.nal_format;
                s->workerCfgScratch.pixel_format = fd.pixel_format;
                s->workerCfgScratch.output_order = ZIZHAN_VPU_ORDER_DECODE;
                s->workerCfgScratch.width = fd.width;
                s->workerCfgScratch.height = fd.height;
                s->workerCfgScratch.extradata_bytes = fd.extradata_bytes;
                zizhan_vpu_mem_copy_local(
                    s->workerCfgScratch.extradata, fd.extradata_ptr, fd.extradata_bytes);

                uint32_t minBufs = 0u;
                vrc = zizhan_vpu_kern_configure(s, &s->workerCfgScratch, &minBufs);
                if (vrc != ZIZHAN_VPU_STATUS_OK) {
                    zizhan_vpu_kern_close_session(s, openOut.session_id);
                } else {
                    s->vpuSessionId = openOut.session_id;
                    s->width = fd.width;
                    s->height = fd.height;
                    s->pixelFormat = fd.pixel_format;
                    s->bounceMode = false;
                    s->started = true;

                    /* Advertise 128B stride / 32-line padding / 4096B plane alignment via Dpba */
                    const size_t dpbaLen = zizhan_vtpv_build_dpba(
                        s->workerMsgScratch, sizeof(s->workerMsgScratch),
                        s->workerPlistScratch, sizeof(s->workerPlistScratch),
                        s->uuid, fd.width, fd.height, fd.pixel_format);
                    if (dpbaLen > 0u) {
                        s->client->enqueueToGuest(s->workerMsgScratch, dpbaLen);
                    }
                }
            }
            if (vrc != ZIZHAN_VPU_STATUS_OK) {
                vtErr = vpuStatusToVtErr(vrc);
            }
        }

        const size_t rlen = zizhan_vtpv_build_status_reply(
            s->workerMsgScratch, sizeof(s->workerMsgScratch),
            ZIZHAN_VTPV_MSG_DSTA, s->uuid, msg->request_id, vtErr);
        if (rlen > 0u) {
            s->client->enqueueToGuest(s->workerMsgScratch, rlen);
        }
    }

    static void handleWorkerDfrm(VtKernelSession *s, VtWorkItem *it, const ZizhanVtPvMessage *msg) {
        int64_t guestFrm = 0LL;
        uint32_t dfl = 0u;
        const uint8_t *sbfPtr = nullptr;
        size_t sbfLen = 0u;
        ZizhanVtPvSampleBuf sbuf{};

        (void)zizhan_vtpv_get_s64(msg, ZIZHAN_VTPV_KEY_FRM, &guestFrm);
        (void)zizhan_vtpv_get_u32(msg, ZIZHAN_VTPV_KEY_DFL, &dfl);
        const bool isAsync = ((dfl & ZIZHAN_VTPV_DEC_FLAG_ASYNC) != 0u);

        int32_t vtErr = ZIZHAN_VTPV_ERR_OK;
        if (!s->started || s->vpuSessionId == 0u) {
            vtErr = ZIZHAN_VTPV_ERR_INVALID_SESSION;
        } else if (zizhan_vtpv_get_bytes(
                       msg, ZIZHAN_VTPV_KEY_SBF, ZIZHAN_VTPV_CC_T_SBF, &sbfPtr, &sbfLen) != 0 ||
                   zizhan_vtpv_parse_sbuf(sbfPtr, sbfLen, &sbuf) != ZIZHAN_VTPV_ERR_OK) {
            vtErr = ZIZHAN_VTPV_ERR_BAD_DATA;
        }

        if (vtErr != ZIZHAN_VTPV_ERR_OK) {
            if (it->syncReplyPending) {
                const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->uuid, msg->request_id, vtErr, 0u);
                if (rlen > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, rlen);
                }
                it->syncReplyPending = false;
            }
            return;
        }

        /* Pre-fetch CVPixelBufferPool surfaces for zero-copy before submitting frame */
        replenishZeroCopySurfaces(s);

        const uint64_t tag = s->nextFrameTag++;
        recordFrameMeta(s, tag, guestFrm, dfl, msg->request_id, it->syncReplyPending);

        ZizhanVpuDecodeOut decOut{};
        const uint32_t vpuFlags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT;
        const int vrc = zizhan_vpu_kern_decode_bitstream(
            s, s->vpuSessionId, vpuFlags, tag,
            sbuf.has_pts ? sbuf.pts_us : guestFrm,
            sbuf.sample_ptr, static_cast<uint32_t>(sbuf.sample_bytes),
            ZIZHAN_VPU_FRAME_TIMEOUT_MS, &decOut);

        if (vrc < 0) {
            VtFrameMeta discarded{};
            (void)lookupFrameMeta(s, tag, &discarded);
            const int32_t ferr = vpuStatusToVtErr(vrc);
            if (it->syncReplyPending) {
                const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->uuid, msg->request_id, ferr, 0u);
                if (rlen > 0u) {
                    s->client->enqueueToGuest(s->workerMsgScratch, rlen);
                }
                it->syncReplyPending = false;
            } else if (isAsync && !s->stopping) {
                IOLockLock(s->lock);
                const uint64_t demtReq = s->nextHostReqId++;
                IOLockUnlock(s->lock);
                const size_t dlen = zizhan_vtpv_build_demt(
                    s->workerMsgScratch, sizeof(s->workerMsgScratch),
                    s->uuid, demtReq, guestFrm, ferr,
                    ZIZHAN_VTPV_INFO_ASYNCHRONOUS | ZIZHAN_VTPV_INFO_FRAME_DROPPED, nullptr);
                if (dlen > 0u) {
                    (void)sendHostRequestAndWait(
                        s, demtReq, s->workerMsgScratch, dlen, nullptr, nullptr, nullptr);
                }
            }
            return;
        }

        if ((decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
            if (decOut.out_frame_id == tag) {
                it->syncReplyPending = false; /* emitDecodedOutput sends sync dfrm reply */
            }
            (void)emitDecodedOutput(s, &decOut);
            replenishZeroCopySurfaces(s);
        }

        if (it->syncReplyPending) {
            /* Frame is buffered in reorder window; acknowledge dfrm so guest can feed next frame */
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
        if (s->started && s->vpuSessionId != 0u) {
            for (uint32_t step = 0u; step < 32u; ++step) {
                IOLockLock(s->lock);
                const bool stopNow = s->stopping;
                IOLockUnlock(s->lock);
                if (stopNow || zizhan_sleep_in_progress() != 0) {
                    break;
                }
                replenishZeroCopySurfaces(s);
                ZizhanVpuDecodeOut decOut{};
                int done = 0;
                const int drc = zizhan_vpu_kern_drain_step(
                    s, s->vpuSessionId, ZIZHAN_VPU_FRAME_TIMEOUT_MS, &decOut, &done);
                if (drc == ZIZHAN_VPU_STATUS_OK &&
                    (decOut.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                    (void)emitDecodedOutput(s, &decOut);
                }
                if (drc != ZIZHAN_VPU_STATUS_OK || done != 0) {
                    break;
                }
            }
        }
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
            IOLockUnlock(s->lock);

            ZizhanVtPvMessage parsed{};
            if (zizhan_vtpv_parse_message(it->rawMsg, it->rawLen, &parsed) == 0) {
                if (it->kind == ZIZHAN_VTPV_MSG_DSTA) {
                    handleWorkerDsta(s, &parsed);
                } else if (it->kind == ZIZHAN_VTPV_MSG_DFRM) {
                    handleWorkerDfrm(s, it, &parsed);
                } else if (it->kind == ZIZHAN_VTPV_MSG_DFIN) {
                    handleWorkerDfin(s, &parsed);
                }
            }
            freeWorkItem(it);
        }

        IOLockLock(s->lock);
        s->workerExited = true;
        thread_wakeup(reinterpret_cast<event_t>(&s->workerExited));
        IOLockUnlock(s->lock);
        thread_terminate(current_thread());
    }

    void stopAndDestroySession(VtKernelSession *s, bool notifyGuestDfub) {
        if (!s) {
            return;
        }
        IOLockLock(s->lock);
        s->stopping = true;
        thread_wakeup(reinterpret_cast<event_t>(&s->pendingHostDone));
        thread_wakeup(reinterpret_cast<event_t>(&s->workHead));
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
        IOLockUnlock(s->lock);

        if (s->workerThread != THREAD_NULL) {
            thread_deallocate(s->workerThread);
            s->workerThread = THREAD_NULL;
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

        if (s->vpuSessionId != 0u) {
            zizhan_vpu_kern_close_session(s, s->vpuSessionId);
            s->vpuSessionId = 0u;
        }
        if (notifyGuestDfub) {
            returnAllHeldSurfacesToGuest(s);
        }
        if (s->lock) {
            IOLockFree(s->lock);
            s->lock = nullptr;
        }
        IOFreeData(s, sizeof(VtKernelSession));
    }

    bool ensureTransportBuffersLocked() {
        if (!fQueue) {
            OSPtr<IOSharedDataQueue> q = IOSharedDataQueue::withCapacity(ZIZHAN_VTPV_DATA_QUEUE_BYTES);
            fQueue = q.detach();
            if (!fQueue) {
                return false;
            }
        }
        if (!fSendDesc) {
            if (!reallocSendBufferLocked(ZIZHAN_VTPV_INIT_SEND_BYTES)) {
                return false;
            }
        }
        return true;
    }

    bool reallocSendBufferLocked(size_t newCap) {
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
        if (fSendDesc) {
            if (fSendPrepared) {
                (void)fSendDesc->complete();
                fSendPrepared = false;
            }
            fSendDesc->release();
        }
        fSendDesc = nd;
        fSendPrepared = true;
        fSendVa = static_cast<uint8_t *>(va);
        fSendCap = newCap;
        return true;
    }

    VtKernelSession *findSessionLocked(const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES], uint32_t *outIdx = nullptr) {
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

    int32_t handleGuestMessage(const uint8_t *heapCopy,
                               size_t msgBytes,
                               const uint32_t *surfIds,
                               uint32_t surfCount,
                               bool *outConsumedHeapCopy) {
        *outConsumedHeapCopy = false;
        ZizhanVtPvMessage msg{};
        if (zizhan_vtpv_parse_message(heapCopy, msgBytes, &msg) != 0) {
            return ZIZHAN_VTPV_ERR_PARAMETER;
        }

        /* 1. Guest reply to a HostRequest ('Dbuf' or 'Demt') */
        if ((msg.flags & ZIZHAN_VTPV_FLAG_GUEST_REPLY) != 0u) {
            IOLockLock(fClientLock);
            VtKernelSession *s = findSessionLocked(msg.uuid);
            if (s) {
                IOLockLock(s->lock);
                if (s->pendingHostReqId == msg.request_id) {
                    int32_t gErr = 0;
                    (void)zizhan_vtpv_get_s32(&msg, ZIZHAN_VTPV_KEY_ERR, &gErr);
                    s->replyErr = gErr;
                    s->replySurfId = (surfCount > 0u) ? surfIds[0] : 0u;
                    (void)zizhan_vtpv_get_uuid(&msg, ZIZHAN_VTPV_KEY_UUI, s->replySurfUuid);
                    s->pendingHostDone = true;
                    thread_wakeup(reinterpret_cast<event_t>(&s->pendingHostDone));
                }
                IOLockUnlock(s->lock);
            }
            IOLockUnlock(fClientLock);
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 2. Global 'decs' capability discovery */
        if (msg.kind == ZIZHAN_VTPV_MSG_DECS) {
            uint32_t guestVer = ZIZHAN_VTPV_PROTO_VER_DEFAULT;
            (void)zizhan_vtpv_get_u32(&msg, ZIZHAN_VTPV_KEY_VER, &guestVer);
            const uint32_t negVer = zizhan_vtpv_negotiate_version(guestVer);

            IOLockLock(fClientLock);
            const size_t rlen = zizhan_vtpv_build_decs_reply(
                fCmdMsgScratch, kReplyScratchBytes,
                fCmdPlistScratch, kPlistScratchBytes,
                msg.uuid, msg.request_id, negVer);
            if (rlen > 0u) {
                enqueueToGuest(fCmdMsgScratch, rlen);
            }
            IOLockUnlock(fClientLock);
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
            } else {
                IOLockLock(fClientLock);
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
                const size_t rlen = zizhan_vtpv_build_add_dec_reply(
                    fCmdMsgScratch, kReplyScratchBytes,
                    fCmdPlistScratch, kPlistScratchBytes,
                    msg.uuid, msg.request_id, createErr, negVer);
                if (rlen > 0u) {
                    enqueueToGuest(fCmdMsgScratch, rlen);
                }
                IOLockUnlock(fClientLock);
                return ZIZHAN_VTPV_ERR_OK;
            }

            IOLockLock(fClientLock);
            const size_t rlen = zizhan_vtpv_build_add_dec_reply(
                fCmdMsgScratch, kReplyScratchBytes,
                fCmdPlistScratch, kPlistScratchBytes,
                msg.uuid, msg.request_id, createErr, negVer);
            if (rlen > 0u) {
                enqueueToGuest(fCmdMsgScratch, rlen);
            }
            IOLockUnlock(fClientLock);
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 4. Session teardown ('dinv' / '-dec') */
        if (msg.kind == ZIZHAN_VTPV_MSG_DINV || msg.kind == ZIZHAN_VTPV_MSG_DEL_DEC) {
            VtKernelSession *victim = nullptr;
            IOLockLock(fClientLock);
            uint32_t idx = 0u;
            VtKernelSession *found = findSessionLocked(msg.uuid, &idx);
            if (found) {
                if (msg.kind == ZIZHAN_VTPV_MSG_DEL_DEC) {
                    victim = found;
                    fSessions[idx] = nullptr;
                } else {
                    /* 'dinv' stops decode worker & releases VPU session while keeping UUID until '-dec' */
                    victim = found;
                    fSessions[idx] = nullptr;
                }
            }
            IOLockUnlock(fClientLock);

            if (victim) {
                stopAndDestroySession(victim, true);
            }
            if (msg.kind == ZIZHAN_VTPV_MSG_DINV || (msg.flags & ZIZHAN_VTPV_FLAG_HOST_REQUEST) != 0u ||
                msg.request_id != 0ULL) {
                IOLockLock(fClientLock);
                const size_t rlen = zizhan_vtpv_build_status_reply(
                    fCmdMsgScratch, kReplyScratchBytes,
                    msg.kind, msg.uuid, msg.request_id, 0);
                if (rlen > 0u && (msg.kind == ZIZHAN_VTPV_MSG_DINV || msg.request_id != 0ULL)) {
                    enqueueToGuest(fCmdMsgScratch, rlen);
                }
                IOLockUnlock(fClientLock);
            }
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 5. Synchronous lightweight property & format-check queries */
        IOLockLock(fClientLock);
        VtKernelSession *sess = findSessionLocked(msg.uuid);
        if (!sess) {
            const size_t rlen = zizhan_vtpv_build_status_reply(
                fCmdMsgScratch, kReplyScratchBytes,
                msg.kind, msg.uuid, msg.request_id, ZIZHAN_VTPV_ERR_INVALID_SESSION);
            if (rlen > 0u) {
                enqueueToGuest(fCmdMsgScratch, rlen);
            }
            IOLockUnlock(fClientLock);
            return ZIZHAN_VTPV_ERR_OK;
        }

        if (msg.kind == ZIZHAN_VTPV_MSG_DSUP) {
            const size_t rlen = zizhan_vtpv_build_dsup_reply(
                fCmdMsgScratch, kReplyScratchBytes,
                fCmdPlistScratch, kPlistScratchBytes,
                msg.uuid, msg.request_id);
            if (rlen > 0u) {
                enqueueToGuest(fCmdMsgScratch, rlen);
            }
            IOLockUnlock(fClientLock);
            return ZIZHAN_VTPV_ERR_OK;
        }
        if (msg.kind == ZIZHAN_VTPV_MSG_DCOP) {
            const size_t rlen = zizhan_vtpv_build_dcop_reply(
                &msg, fCmdMsgScratch, kReplyScratchBytes,
                fCmdPlistScratch, kPlistScratchBytes);
            if (rlen > 0u) {
                enqueueToGuest(fCmdMsgScratch, rlen);
            }
            IOLockUnlock(fClientLock);
            return ZIZHAN_VTPV_ERR_OK;
        }
        if (msg.kind == ZIZHAN_VTPV_MSG_DSET || msg.kind == ZIZHAN_VTPV_MSG_DMUL) {
            const size_t rlen = zizhan_vtpv_build_status_reply(
                fCmdMsgScratch, kReplyScratchBytes, msg.kind, msg.uuid, msg.request_id, 0);
            if (rlen > 0u) {
                enqueueToGuest(fCmdMsgScratch, rlen);
            }
            IOLockUnlock(fClientLock);
            return ZIZHAN_VTPV_ERR_OK;
        }
        if (msg.kind == ZIZHAN_VTPV_MSG_DSAV) {
            const size_t rlen = zizhan_vtpv_build_dsav_reply(
                fCmdMsgScratch, kReplyScratchBytes,
                fCmdPlistScratch, kPlistScratchBytes,
                msg.uuid, msg.request_id);
            if (rlen > 0u) {
                enqueueToGuest(fCmdMsgScratch, rlen);
            }
            IOLockUnlock(fClientLock);
            return ZIZHAN_VTPV_ERR_OK;
        }
        if (msg.kind == ZIZHAN_VTPV_MSG_DCAN) {
            const uint8_t *fdsPtr = nullptr;
            size_t fdsLen = 0u;
            ZizhanVtPvFormatDesc fd{};
            int32_t canAccept = 0;
            if (zizhan_vtpv_get_bytes(&msg, ZIZHAN_VTPV_KEY_FDS, ZIZHAN_VTPV_CC_T_FDS, &fdsPtr, &fdsLen) == 0 &&
                zizhan_vtpv_parse_fds(fdsPtr, fdsLen, &fd, fCmdNalScratch) == ZIZHAN_VTPV_ERR_OK &&
                fd.codec_fourcc == sess->codecFourcc) {
                canAccept = 1;
            }
            const size_t rlen = zizhan_vtpv_build_dcan_reply(
                fCmdMsgScratch, kReplyScratchBytes, msg.uuid, msg.request_id, canAccept);
            if (rlen > 0u) {
                enqueueToGuest(fCmdMsgScratch, rlen);
            }
            IOLockUnlock(fClientLock);
            return ZIZHAN_VTPV_ERR_OK;
        }

        /* 6. Asynchronous worker commands ('dsta', 'dfrm', 'dfin') */
        if (msg.kind == ZIZHAN_VTPV_MSG_DSTA ||
            msg.kind == ZIZHAN_VTPV_MSG_DFRM ||
            msg.kind == ZIZHAN_VTPV_MSG_DFIN) {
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
                const size_t rlen = zizhan_vtpv_build_status_reply(
                    fCmdMsgScratch, kReplyScratchBytes,
                    msg.kind, msg.uuid, msg.request_id, ZIZHAN_VTPV_ERR_ALLOCATION_FAILED);
                if (rlen > 0u) {
                    enqueueToGuest(fCmdMsgScratch, rlen);
                }
                IOLockUnlock(fClientLock);
                return ZIZHAN_VTPV_ERR_OK;
            }

            auto *item = static_cast<VtWorkItem *>(IOMallocData(sizeof(VtWorkItem)));
            if (!item) {
                IOLockUnlock(sess->lock);
                IOLockUnlock(fClientLock);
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
                        fCmdMsgScratch, kReplyScratchBytes,
                        msg.uuid, msg.request_id, 0, ZIZHAN_VTPV_INFO_ASYNCHRONOUS);
                    if (rlen > 0u) {
                        enqueueToGuest(fCmdMsgScratch, rlen);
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
            return ZIZHAN_VTPV_ERR_OK;
        }

        const size_t rlen = zizhan_vtpv_build_status_reply(
            fCmdMsgScratch, kReplyScratchBytes,
            msg.kind, msg.uuid, msg.request_id, ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT);
        if (rlen > 0u) {
            enqueueToGuest(fCmdMsgScratch, rlen);
        }
        IOLockUnlock(fClientLock);
        return ZIZHAN_VTPV_ERR_OK;
    }

    void teardownAllSessions(bool notifyGuest) {
        if (!fClientLock) {
            return;
        }
        VtKernelSession *local[kMaxClientSessions] = {};
        IOLockLock(fClientLock);
        for (uint32_t i = 0u; i < kMaxClientSessions; ++i) {
            local[i] = fSessions[i];
            fSessions[i] = nullptr;
        }
        IOLockUnlock(fClientLock);

        for (uint32_t i = 0u; i < kMaxClientSessions; ++i) {
            if (local[i]) {
                stopAndDestroySession(local[i], notifyGuest);
            }
        }
    }

    void releaseClientResources() {
        fClosing = true;
        teardownAllSessions(false);

        if (fQueueLock) {
            IOLockLock(fQueueLock);
        }
        if (fQueue) {
            fQueue->setNotificationPort(MACH_PORT_NULL);
            fQueue->release();
            fQueue = nullptr;
        }
        if (fQueueLock) {
            IOLockUnlock(fQueueLock);
        }

        if (fClientLock) {
            IOLockLock(fClientLock);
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
        if (fClientLock) {
            IOLockUnlock(fClientLock);
        }

        if (fCmdMsgScratch) {
            IOFreeData(fCmdMsgScratch, kReplyScratchBytes);
            fCmdMsgScratch = nullptr;
        }
        if (fCmdPlistScratch) {
            IOFreeData(fCmdPlistScratch, kPlistScratchBytes);
            fCmdPlistScratch = nullptr;
        }
        if (fCmdNalScratch) {
            IOFreeData(fCmdNalScratch, sizeof(ZizhanVpuNalState));
            fCmdNalScratch = nullptr;
        }
        if (fQueueLock) {
            IOLockFree(fQueueLock);
            fQueueLock = nullptr;
        }
        if (fClientLock) {
            IOLockFree(fClientLock);
            fClientLock = nullptr;
        }
    }

    IOReturn clientClose() override {
        releaseClientResources();
        terminate();
        return kIOReturnSuccess;
    }

    void stop(IOService *provider) override {
        releaseClientResources();
        IOUserClient::stop(provider);
    }

    IOReturn registerNotificationPort(mach_port_t port, UInt32, UInt32) override {
        if (!fQueueLock) {
            return kIOReturnNotReady;
        }
        IOLockLock(fQueueLock);
        if (!fQueue) {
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
            IOMemoryDescriptor *qd = fQueue ? fQueue->getMemoryDescriptor() : nullptr;
            IOLockUnlock(fQueueLock);
            if (!qd) {
                return kIOReturnNoMemory;
            }
            *memory = qd; /* getMemoryDescriptor() returns a retained IOMemoryDescriptor */
            return kIOReturnSuccess;
        }
        if (type == kZizhanVtPvMemSendBuffer) {
            IOLockLock(fClientLock);
            if (!fSendDesc) {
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
        if (!args || !fClientLock) {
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
        case ZizhanVtPvSelSetup:
            if (!args->scalarOutput) {
                return kIOReturnBadArgument;
            }
            IOLockLock(fClientLock);
            fClosing = false;
            if (!ensureTransportBuffersLocked()) {
                IOLockUnlock(fClientLock);
                args->scalarOutput[0] = static_cast<uint64_t>(kIOReturnNoMemory);
                args->scalarOutput[1] = 0ULL;
                args->scalarOutput[2] = 0ULL;
                return kIOReturnSuccess;
            }
            args->scalarOutput[0] = 0ULL;
            args->scalarOutput[1] = 0ULL;
            args->scalarOutput[2] = static_cast<uint64_t>(fSendCap);
            IOLockUnlock(fClientLock);
            return kIOReturnSuccess;

        case ZizhanVtPvSelTeardown:
            teardownAllSessions(true);
            return kIOReturnSuccess;

        case ZizhanVtPvSelGrowSendBuf: {
            if (!args->scalarInput || !args->scalarOutput) {
                return kIOReturnBadArgument;
            }
            IOLockLock(fClientLock);
            const size_t wantCap = zizhan_vtpv_round_send_capacity(args->scalarInput[0], fSendCap);
            if (wantCap == 0u) {
                args->scalarOutput[0] = static_cast<uint64_t>(kIOReturnBadArgument);
                args->scalarOutput[1] = static_cast<uint64_t>(fSendCap);
                IOLockUnlock(fClientLock);
                return kIOReturnSuccess;
            }
            if (wantCap > fSendCap && !reallocSendBufferLocked(wantCap)) {
                args->scalarOutput[0] = static_cast<uint64_t>(kIOReturnNoMemory);
                args->scalarOutput[1] = static_cast<uint64_t>(fSendCap);
                IOLockUnlock(fClientLock);
                return kIOReturnSuccess;
            }
            args->scalarOutput[0] = 0ULL;
            args->scalarOutput[1] = static_cast<uint64_t>(fSendCap);
            IOLockUnlock(fClientLock);
            return kIOReturnSuccess;
        }

        case ZizhanVtPvSelSendMessage: {
            if (!args->scalarInput || !args->scalarOutput) {
                return kIOReturnBadArgument;
            }
            const uint64_t msgBytes64 = args->scalarInput[0];
            const uint64_t surfCount64 = args->scalarInput[1];
            if (msgBytes64 < ZIZHAN_VTPV_HEADER_BYTES ||
                msgBytes64 > ZIZHAN_VTPV_MAX_SEND_BYTES ||
                surfCount64 > ZIZHAN_VTPV_MAX_SURFACES_PER_MSG ||
                2ULL + surfCount64 > static_cast<uint64_t>(args->scalarInputCount)) {
                args->scalarOutput[0] = static_cast<uint64_t>(static_cast<int64_t>(ZIZHAN_VTPV_ERR_PARAMETER));
                return kIOReturnSuccess;
            }
            const size_t msgBytes = static_cast<size_t>(msgBytes64);
            const uint32_t surfCount = static_cast<uint32_t>(surfCount64);
            uint32_t surfIds[ZIZHAN_VTPV_MAX_SURFACES_PER_MSG] = {};
            for (uint32_t i = 0u; i < surfCount; ++i) {
                surfIds[i] = static_cast<uint32_t>(args->scalarInput[2u + i]);
            }

            /* Copy message out of shared memory once under fClientLock to eliminate TOCTOU */
            uint8_t *heapCopy = static_cast<uint8_t *>(IOMallocData(msgBytes));
            if (!heapCopy) {
                args->scalarOutput[0] = static_cast<uint64_t>(
                    static_cast<int64_t>(ZIZHAN_VTPV_ERR_ALLOCATION_FAILED));
                return kIOReturnSuccess;
            }
            IOLockLock(fClientLock);
            if (!fSendVa || msgBytes > fSendCap) {
                IOLockUnlock(fClientLock);
                IOFreeData(heapCopy, msgBytes);
                args->scalarOutput[0] = static_cast<uint64_t>(static_cast<int64_t>(ZIZHAN_VTPV_ERR_PARAMETER));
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

        default:
            return kIOReturnUnsupported;
        }
    }
};
OSDefineMetaClassAndStructors(AppleVideoToolboxParavirtualizationUserClient, IOUserClient)

extern "C" void zizhan_vpu_vt_start(void) {
    uint32_t enabled = 0u;
    if (!PE_parse_boot_argn("zizhan_vpu_vt", &enabled, sizeof(enabled)) || enabled != 1u) {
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
