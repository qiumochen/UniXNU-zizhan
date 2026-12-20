// SPDX-License-Identifier: BSD-2-Clause-Patent
// I3/I4 (2026-11-18): the zizhan CoreAudio HAL bundle, derived from PongAudioPlugIn.c (UniXNU-sheng).
// One device with a stereo output stream; no capture. Samples move through the ring shared with the
// kernel service ZizhanAudio (drivers/PongPower/ZizhanAudioService.cpp, control page v2 in
// ZizhanAudioAbi.h). Differences from the Pong bundle, all because zizhan's kernel only declares
// Ready once real HAL data is flowing (docs/plan/2026-11-17-zizhan-audio-service.md):
//  - the device is present when the service exists and its control page is valid, not when Ready;
//  - StartIO waits for OutputRunning (graph started, anchor published), not for Ready;
//  - DoIOOperation publishes the producer watermark out_written after the samples are in the ring,
//    so the kernel never sends a period the HAL has not written.
// Objects: the plug-in (1), the device (2), the output stream (3), the input stream (4), the volume (5),
// plus builtin Codec controls (6..10) when zizhan_audio_legacy_thun=1 is not set.
#include <CoreAudio/AudioServerPlugIn.h>
#include <CoreFoundation/CoreFoundation.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <IOKit/IOKitLib.h>
#include <mach/mach_time.h>
#include <math.h>
#include <notify.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <pthread.h>
#include <stdatomic.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>
#include <syslog.h>
#include "ZizhanAudioServiceGate.h"
#include "ZizhanAudioCapture.h"
#include "ZizhanAudioWakeSync.h"
#include "ZizhanAudioVdefGuard.h"

enum {
    kPlugIn = kAudioObjectPlugInObject,
    kDevice = 2,
    kOutStream = 3,
    kInStream = 4,
    kVolume = 5,
    kSpeakerVolume = 6,
    kSpeakerMute = 7,
    kInMute = 8,
    kInDataSource = 9,
    kOutDataSource = 10,
    kMaxObject = kOutDataSource
};
#define kPlugInBundleID "org.unixnu.zizhan.audio"
#define kBuiltinDeviceUID "Codec"
#define kLegacyDeviceUID "ZizhanAudioDevice"
#define kModelUID "ZizhanAudioModel"
enum {
    kCodecSpeakerElement = 4,
    kDataSourceInternalMic = 'imic',
    kDataSourceInternalSpeaker = 'ispk'
};
static const Float64 kRate = ZIZHAN_AUDIO_RATE;

static AudioServerPlugInHostRef gHost;
static pthread_mutex_t gLock = PTHREAD_MUTEX_INITIALIZER;
static atomic_uint gRefs = 1;
static io_connect_t gConnect;
static _Atomic(ZizhanAudioControl *) gControl;
static _Atomic(ZizhanAudioCaptureControl *) gCapture;
static int16_t *gOut;
static int16_t *gIn;
static atomic_uint gIoUsers;
static atomic_uint gStartIOInFlight;
static atomic_uint gOutActive = 1;
static atomic_uint gInActive = 1;
static atomic_uint gOutMuted = 0;
static atomic_uint gInMuted = 0;
static atomic_uint gWriteMixCalls;
static atomic_uint gReadInCalls;
static _Atomic(Float32) gVolume = 0.55f;
static Float64 gHostTicksPerFrame;
static ZizhanAudioHalSyncState gHalSync;
static uint64_t gInReadPos;
static uint32_t gInAnchored;
static int gLegacyThunMode;
static int gVdefGuardDisabled;
static int gFsizFixDisabled;
static atomic_uint gBufferFrameSize = ZIZHAN_AUDIO_FSIZ_DEFAULT;
static pthread_once_t gBootArgsOnce = PTHREAD_ONCE_INIT;
static void setHostClock(void);

static void initBootArgsMode(void) {
    char buf[2048] = {0};
    size_t size = sizeof(buf) - 1;
    if (sysctlbyname("kern.zizhan_bootargs", buf, &size, NULL, 0) != 0) {
        size = sizeof(buf) - 1;
        if (sysctlbyname("kern.bootargs", buf, &size, NULL, 0) != 0) {
            buf[0] = '\0';
            size = 0;
        }
    }
    buf[size < sizeof(buf) ? size : sizeof(buf) - 1] = '\0';
    if (zizhan_bootarg_has_token(buf, "zizhan_audio_legacy_thun=1")) {
        gLegacyThunMode = 1;
    }
    if (zizhan_bootarg_has_token(buf, "zizhan_vdef_guard=0")) {
        gVdefGuardDisabled = 1;
    }
    if (zizhan_bootarg_has_token(buf, "zizhan_fsiz_fix=0")) {
        gFsizFixDisabled = 1;
    }
    syslog(LOG_NOTICE, "ZizhanAudio HAL: routing mode=%s fsiz_fix=%d",
           gLegacyThunMode ? "legacy-thun" : "builtin-codec",
           gFsizFixDisabled ? 0 : 1);
}
static int legacyThun(void) {
    pthread_once(&gBootArgsOnce, initBootArgsMode);
    return gLegacyThunMode;
}
static int vdefGuardEnabled(void) {
    pthread_once(&gBootArgsOnce, initBootArgsMode);
    return !gVdefGuardDisabled;
}
static int fsizFixEnabled(void) {
    pthread_once(&gBootArgsOnce, initBootArgsMode);
    return !gFsizFixDisabled;
}

/* Phase 98A (Carbon R13 C2 / OBS-17): audiomxd-internal guard for leaked
 * VirtualAudioDevice_Default ('vdef') NULL-IOProc prewarm refs.
 * Stripping top 17 PAC bits on non-ptrauth_calls (arm64) matches setHostClock()
 * so calling arm64e CoreAudio DSC exports via blr never faults on high VA bits. */
#if defined(__has_feature)
#if __has_feature(ptrauth_calls)
#define ZIZHAN_STRIP_PAC_FN(p) (p)
#endif
#endif
#ifndef ZIZHAN_STRIP_PAC_FN
#define ZIZHAN_STRIP_PAC_FN(p) ((void *)((uintptr_t)(p) & ((((uintptr_t)1) << 47) - 1u)))
#endif

enum {
    kZizhanAudioObjectSystemObject = 1,
    kZizhanAudioPropDevices = 'dev#',
    kZizhanAudioPropOwnedObjects = 'ownd',
    kZizhanAudioPropObjectClass = 'clas',
    kZizhanAudioPropDeviceIsHidden = 'hidn',
    kZizhanAudioPropDefaultOutputDevice = 'dOut',
    kZizhanAudioPropDefaultSystemOutputDevice = 'sOut',
    kZizhanAudioPropTranslateUIDToDevice = 'uidd',
    kZizhanAudioPropDeviceIsRunningSomewhere = 'gone',
    kZizhanAudioPropNominalSampleRate = 'nsrt',
    kZizhanAudioPropBufferFrameSize = 'fsiz',
    kZizhanAudioPropBufferFrameSizeRange = 'fsz#',
    kZizhanAudioPropCalculateBufferFrameSize = 'cfsz',
    kZizhanAudioPropAggregateActiveSubDevices = 'agrp',
    kZizhanAudioPropAggregateFullSubDevices = 'grup',
    kZizhanAudioClassAudioDevice = 'adev',
    kZizhanAudioClassAggregateDevice = 'aagg',
    kZizhanAudioClassEndPointDevice = 'edev',
    kZizhanAudioMaxEnumDevices = 32,
    kZizhanAudioMaxOwnedObjects = 128,
    kZizhanAudioScanMaxID = 128,
    kZizhanAudioMaxTotalDevices = 160,
    kZizhanAudioMaxSubDevices = 16
};

typedef OSStatus (*zizhan_ao_get_prop_size_fn)(
    AudioObjectID inObjectID,
    const AudioObjectPropertyAddress *inAddress,
    UInt32 inQualifierDataSize,
    const void *inQualifierData,
    UInt32 *outDataSize);
typedef OSStatus (*zizhan_ao_get_prop_fn)(
    AudioObjectID inObjectID,
    const AudioObjectPropertyAddress *inAddress,
    UInt32 inQualifierDataSize,
    const void *inQualifierData,
    UInt32 *ioDataSize,
    void *outData);
typedef OSStatus (*zizhan_ao_set_prop_fn)(
    AudioObjectID inObjectID,
    const AudioObjectPropertyAddress *inAddress,
    UInt32 inQualifierDataSize,
    const void *inQualifierData,
    UInt32 inDataSize,
    const void *inData);
typedef OSStatus (*zizhan_ad_stop_fn)(AudioObjectID inDevice, const void *inProcID);

static dispatch_queue_t gVdefGuardQueue;
static zizhan_ao_get_prop_size_fn gAudioObjectGetPropertyDataSize;
static zizhan_ao_get_prop_fn gAudioObjectGetPropertyData;
static zizhan_ao_set_prop_fn gAudioObjectSetPropertyData;
static zizhan_ad_stop_fn gAudioDeviceStop;
static int gVdefNotifyToken = -1;
static atomic_bool gVdefGuardReady = false;
static atomic_bool gVdefGuardInitStarted = false;

typedef struct {
    AudioObjectID vdef_id;
} ZizhanVdefHalCtx;

static int zizhan_vdef_hal_is_busy(void *ctx) {
    (void)ctx;
    return (atomic_load(&gIoUsers) != 0u || atomic_load(&gStartIOInFlight) != 0u) ? 1 : 0;
}

static uint32_t zizhan_vdef_hal_read_io_users(void *ctx) {
    (void)ctx;
    return (uint32_t)atomic_load(&gIoUsers);
}

static int zizhan_vdef_hal_read_running(void *ctx, uint32_t *out_running) {
    ZizhanVdefHalCtx *c = (ZizhanVdefHalCtx *)ctx;
    if (!c || !out_running || !gAudioObjectGetPropertyData) {
        return -50;
    }
    const AudioObjectPropertyAddress addr = {
        kAudioDevicePropertyDeviceIsRunning,
        kAudioObjectPropertyScopeGlobal,
        kAudioObjectPropertyElementMain
    };
    UInt32 val = 0;
    UInt32 sz = (UInt32)sizeof(val);
    OSStatus st = gAudioObjectGetPropertyData(c->vdef_id, &addr, 0u, NULL, &sz, &val);
    if (st != 0) {
        return (int)st;
    }
    *out_running = (uint32_t)val;
    return 0;
}

static int zizhan_vdef_hal_stop_null(void *ctx) {
    ZizhanVdefHalCtx *c = (ZizhanVdefHalCtx *)ctx;
    if (!c || !gAudioDeviceStop) {
        return -50;
    }
    return (int)gAudioDeviceStop(c->vdef_id, NULL);
}

static UInt32 zizhan_hal_read_u32_prop(AudioObjectID obj, AudioObjectPropertySelector sel, UInt32 fallback) {
    if (!gAudioObjectGetPropertyData) {
        return fallback;
    }
    const AudioObjectPropertyAddress addr = {
        sel,
        kAudioObjectPropertyScopeGlobal,
        kAudioObjectPropertyElementMain
    };
    UInt32 val = fallback;
    UInt32 sz = (UInt32)sizeof(val);
    OSStatus st = gAudioObjectGetPropertyData(obj, &addr, 0u, NULL, &sz, &val);
    return (st == 0 && sz >= sizeof(val)) ? val : fallback;
}

static Float64 zizhan_hal_read_f64_prop(AudioObjectID obj, AudioObjectPropertySelector sel, Float64 fallback) {
    if (!gAudioObjectGetPropertyData) {
        return fallback;
    }
    const AudioObjectPropertyAddress addr = {
        sel,
        kAudioObjectPropertyScopeGlobal,
        kAudioObjectPropertyElementMain
    };
    Float64 val = fallback;
    UInt32 sz = (UInt32)sizeof(val);
    OSStatus st = gAudioObjectGetPropertyData(obj, &addr, 0u, NULL, &sz, &val);
    return (st == 0 && sz >= sizeof(val) && isfinite(val)) ? val : fallback;
}

static bool zizhan_hal_try_read_uid(AudioObjectID dev, char *out, size_t out_len) {
    if (!out || out_len == 0u) {
        return false;
    }
    snprintf(out, out_len, "?");
    if (!gAudioObjectGetPropertyData) {
        return false;
    }
    const AudioObjectPropertyAddress addr = {
        kAudioDevicePropertyDeviceUID,
        kAudioObjectPropertyScopeGlobal,
        kAudioObjectPropertyElementMain
    };
    CFStringRef uid_ref = NULL;
    UInt32 sz = (UInt32)sizeof(uid_ref);
    OSStatus st = gAudioObjectGetPropertyData(dev, &addr, 0u, NULL, &sz, &uid_ref);
    bool ok = false;
    if (st == 0 && uid_ref != NULL) {
        if (CFGetTypeID(uid_ref) == CFStringGetTypeID()) {
            if (CFStringGetCString(uid_ref, out, (CFIndex)out_len, kCFStringEncodingUTF8)) {
                ok = true;
            } else {
                snprintf(out, out_len, "?");
            }
        }
        CFRelease(uid_ref);
    }
    return ok;
}

static UInt32 zizhan_hal_read_object_id_list(
    AudioObjectID obj, AudioObjectPropertySelector sel, AudioObjectID *out, UInt32 cap) {
    if (!out || cap == 0u || !gAudioObjectGetPropertyDataSize || !gAudioObjectGetPropertyData) {
        return 0u;
    }
    const AudioObjectPropertyAddress addr = {
        sel,
        kAudioObjectPropertyScopeGlobal,
        kAudioObjectPropertyElementMain
    };
    UInt32 sz = 0u;
    OSStatus st = gAudioObjectGetPropertyDataSize(obj, &addr, 0u, NULL, &sz);
    if (st != 0 || sz < sizeof(AudioObjectID)) {
        return 0u;
    }
    UInt32 req = sz;
    const UInt32 max_bytes = cap * (UInt32)sizeof(AudioObjectID);
    if (req > max_bytes) {
        req = max_bytes;
    }
    st = gAudioObjectGetPropertyData(obj, &addr, 0u, NULL, &req, out);
    if (st != 0) {
        return 0u;
    }
    return req / (UInt32)sizeof(AudioObjectID);
}

static void zizhan_hal_format_agrp(AudioObjectID dev, char *out, size_t out_len) {
    if (!out || out_len == 0u) {
        return;
    }
    out[0] = '\0';
    if (!gAudioObjectGetPropertyDataSize || !gAudioObjectGetPropertyData) {
        snprintf(out, out_len, "-");
        return;
    }
    const AudioObjectPropertyAddress addr = {
        kZizhanAudioPropAggregateActiveSubDevices,
        kAudioObjectPropertyScopeGlobal,
        kAudioObjectPropertyElementMain
    };
    UInt32 sz = 0u;
    OSStatus st = gAudioObjectGetPropertyDataSize(dev, &addr, 0u, NULL, &sz);
    if (st != 0) {
        snprintf(out, out_len, "-");
        return;
    }
    if (sz < sizeof(AudioObjectID)) {
        return;
    }
    AudioObjectID subs[kZizhanAudioMaxSubDevices];
    UInt32 req = sz;
    if (req > (UInt32)sizeof(subs)) {
        req = (UInt32)sizeof(subs);
    }
    st = gAudioObjectGetPropertyData(dev, &addr, 0u, NULL, &req, subs);
    if (st != 0) {
        snprintf(out, out_len, "err:%d", (int)st);
        return;
    }
    UInt32 n = req / (UInt32)sizeof(AudioObjectID);
    size_t pos = 0u;
    for (UInt32 i = 0u; i < n && pos + 1u < out_len; ++i) {
        int w = snprintf(out + pos, out_len - pos, "%s%u", i ? "," : "", (unsigned)subs[i]);
        if (w <= 0) {
            break;
        }
        pos += ((size_t)w < out_len - pos) ? (size_t)w : (out_len - pos - 1u);
    }
}

static void zizhan_hal_format_grup(AudioObjectID dev, char *out, size_t out_len) {
    if (!out || out_len == 0u) {
        return;
    }
    out[0] = '\0';
    if (!gAudioObjectGetPropertyData) {
        snprintf(out, out_len, "-");
        return;
    }
    const AudioObjectPropertyAddress addr = {
        kZizhanAudioPropAggregateFullSubDevices,
        kAudioObjectPropertyScopeGlobal,
        kAudioObjectPropertyElementMain
    };
    CFArrayRef arr = NULL;
    UInt32 sz = (UInt32)sizeof(arr);
    OSStatus st = gAudioObjectGetPropertyData(dev, &addr, 0u, NULL, &sz, &arr);
    if (st != 0) {
        snprintf(out, out_len, "-");
        return;
    }
    if (!arr) {
        return;
    }
    if (CFGetTypeID(arr) == CFArrayGetTypeID()) {
        CFIndex cnt = CFArrayGetCount(arr);
        if (cnt > 8) {
            cnt = 8;
        }
        size_t pos = 0u;
        for (CFIndex i = 0; i < cnt && pos + 1u < out_len; ++i) {
            const void *item = CFArrayGetValueAtIndex(arr, i);
            char item_buf[64] = "?";
            if (item && CFGetTypeID(item) == CFStringGetTypeID()) {
                if (!CFStringGetCString((CFStringRef)item, item_buf, (CFIndex)sizeof(item_buf), kCFStringEncodingUTF8)) {
                    snprintf(item_buf, sizeof(item_buf), "?");
                }
            }
            int w = snprintf(out + pos, out_len - pos, "%s%s", i ? "," : "", item_buf);
            if (w <= 0) {
                break;
            }
            pos += ((size_t)w < out_len - pos) ? (size_t)w : (out_len - pos - 1u);
        }
    }
    CFRelease(arr);
}

typedef struct {
    AudioObjectID id;
    UInt32 cls;
    UInt32 hidn;
    UInt32 livn;
    UInt32 goin;
    UInt32 gone;
    UInt32 tran;
    UInt32 fsiz;
    Float64 sr;
    char uid[96];
    char agrp[128];
    char grup[256];
} ZizhanHalDevSnap;

/* Strictly owned by serial gVdefGuardQueue to avoid stack pressure on dispatch worker threads. */
static ZizhanHalDevSnap gHalDevSnaps[kZizhanAudioMaxTotalDevices];

/* Phase 98C: Runs strictly on serial gVdefGuardQueue.
 * 1. Enumerates ALL CoreAudio devices (visible 'dev#', system 'ownd' up to 128, forced dOut/sOut,
 *    plus id=1..128 scan for any object exposing 'uid '), dumps read-only hdev state FIRST.
 * 2. When physical HAL is completely idle (gIoUsers == 0 && gStartIOInFlight == 0), drains any
 *    non-Codec AudioDevice (including hidden dOut=47 / VirtualAudioDevice_* / VAD *) stuck at
 *    goin != 0 via bounded AudioDeviceStop(dev, NULL) (max 4 stops). */
static void zizhan_hal_dump_and_guard(const char *reason) {
    if (!vdefGuardEnabled() || !gAudioObjectGetPropertyData ||
        !gAudioObjectGetPropertyDataSize || !gAudioDeviceStop) {
        return;
    }
    const char *why = reason ? reason : "?";
    const uint32_t io_users = (uint32_t)atomic_load(&gIoUsers);
    const uint32_t in_flight = (uint32_t)atomic_load(&gStartIOInFlight);
    if (in_flight != 0u) {
        syslog(LOG_NOTICE, "ZizhanAudio HAL: dev_table reason=%s skipped_startio_inflight=1 io_users=%u",
               why, (unsigned)io_users);
        return;
    }

    static uint32_t s_dump_init = 0u;
    static uint32_t s_dump_stopio = 0u;
    static uint32_t s_dump_notify = 0u;
    static uint32_t s_dump_delta = 0u;
    static bool s_has_init_hash = false;
    static uint64_t s_init_hash = 0ull;
    static uint64_t s_last_hash = 0ull;

    const UInt32 d_out = zizhan_hal_read_u32_prop(
        (AudioObjectID)kZizhanAudioObjectSystemObject, kZizhanAudioPropDefaultOutputDevice, 0u);
    const UInt32 s_out = zizhan_hal_read_u32_prop(
        (AudioObjectID)kZizhanAudioObjectSystemObject, kZizhanAudioPropDefaultSystemOutputDevice, 0u);

    AudioObjectID vis_devs[kZizhanAudioMaxEnumDevices];
    const UInt32 vis_count = zizhan_hal_read_object_id_list(
        (AudioObjectID)kZizhanAudioObjectSystemObject, kZizhanAudioPropDevices,
        vis_devs, kZizhanAudioMaxEnumDevices);

    AudioObjectID ownd_objs[kZizhanAudioMaxOwnedObjects];
    const UInt32 ownd_count = zizhan_hal_read_object_id_list(
        (AudioObjectID)kZizhanAudioObjectSystemObject, kZizhanAudioPropOwnedObjects,
        ownd_objs, kZizhanAudioMaxOwnedObjects);

    uint32_t dev_ids[kZizhanAudioMaxTotalDevices];
    uint32_t dev_count = 0u;

    /* Force-include dOut, sOut, and all visible 'dev#' devices. */
    (void)zizhan_hal_id_list_add(dev_ids, &dev_count, kZizhanAudioMaxTotalDevices, (uint32_t)d_out);
    (void)zizhan_hal_id_list_add(dev_ids, &dev_count, kZizhanAudioMaxTotalDevices, (uint32_t)s_out);
    for (UInt32 i = 0u; i < vis_count; ++i) {
        (void)zizhan_hal_id_list_add(dev_ids, &dev_count, kZizhanAudioMaxTotalDevices, (uint32_t)vis_devs[i]);
    }

    /* Include every 'ownd' system child that is an AudioDevice (exposes 'uid ' or device class). */
    for (UInt32 i = 0u; i < ownd_count; ++i) {
        const AudioObjectID obj = ownd_objs[i];
        if (obj == 0u || obj == (AudioObjectID)kZizhanAudioObjectSystemObject) {
            continue;
        }
        if (zizhan_hal_id_list_contains(dev_ids, dev_count, (uint32_t)obj)) {
            continue;
        }
        char probe_uid[96];
        const bool has_uid = zizhan_hal_try_read_uid(obj, probe_uid, sizeof(probe_uid));
        const UInt32 cls = has_uid ? 0u : zizhan_hal_read_u32_prop(obj, kZizhanAudioPropObjectClass, 0u);
        if (has_uid ||
            cls == kZizhanAudioClassAudioDevice ||
            cls == kZizhanAudioClassAggregateDevice ||
            cls == kZizhanAudioClassEndPointDevice) {
            (void)zizhan_hal_id_list_add(dev_ids, &dev_count, kZizhanAudioMaxTotalDevices, (uint32_t)obj);
        }
    }

    /* Supplementary scan of id=1..128 for any remaining hidden device exposing 'uid '. */
    for (uint32_t id = 2u; id <= kZizhanAudioScanMaxID; ++id) {
        if (zizhan_hal_id_list_contains(dev_ids, dev_count, id)) {
            continue;
        }
        char probe_uid[96];
        if (zizhan_hal_try_read_uid((AudioObjectID)id, probe_uid, sizeof(probe_uid))) {
            (void)zizhan_hal_id_list_add(dev_ids, &dev_count, kZizhanAudioMaxTotalDevices, id);
        }
    }

    zizhan_hal_id_list_sort(dev_ids, dev_count);

    /* Pass 1: Pure read-only capture of every deduplicated AudioDevice BEFORE any drain action. */
    uint64_t snap_hash = ZIZHAN_HAL_FNV1A_OFFSET;
    snap_hash = zizhan_hal_hash_mix_u32(snap_hash, (uint32_t)d_out);
    snap_hash = zizhan_hal_hash_mix_u32(snap_hash, (uint32_t)s_out);
    snap_hash = zizhan_hal_hash_mix_u32(snap_hash, dev_count);

    for (uint32_t i = 0u; i < dev_count; ++i) {
        ZizhanHalDevSnap *s = &gHalDevSnaps[i];
        memset(s, 0, sizeof(*s));
        s->id = (AudioObjectID)dev_ids[i];
        (void)zizhan_hal_try_read_uid(s->id, s->uid, sizeof(s->uid));
        s->cls = zizhan_hal_read_u32_prop(s->id, kZizhanAudioPropObjectClass, 0u);
        s->hidn = zizhan_hal_read_u32_prop(s->id, kZizhanAudioPropDeviceIsHidden, 0u);
        s->livn = zizhan_hal_read_u32_prop(s->id, kAudioDevicePropertyDeviceIsAlive, 0u);
        s->goin = zizhan_hal_read_u32_prop(s->id, kAudioDevicePropertyDeviceIsRunning, 0u);
        s->gone = zizhan_hal_read_u32_prop(s->id, kZizhanAudioPropDeviceIsRunningSomewhere, 0u);
        s->tran = zizhan_hal_read_u32_prop(s->id, kAudioDevicePropertyTransportType, 0u);
        s->sr = zizhan_hal_read_f64_prop(s->id, kZizhanAudioPropNominalSampleRate, 0.0);
        s->fsiz = zizhan_hal_read_u32_prop(s->id, kZizhanAudioPropBufferFrameSize, 0u);
        zizhan_hal_format_agrp(s->id, s->agrp, sizeof(s->agrp));
        zizhan_hal_format_grup(s->id, s->grup, sizeof(s->grup));

        snap_hash = zizhan_hal_hash_mix_u32(snap_hash, (uint32_t)s->id);
        snap_hash = zizhan_hal_hash_mix_u32(snap_hash, (uint32_t)s->hidn);
        snap_hash = zizhan_hal_hash_mix_u32(snap_hash, (uint32_t)s->goin);
        snap_hash = zizhan_hal_hash_mix_u32(snap_hash, (uint32_t)s->gone);
        snap_hash = zizhan_hal_hash_mix_u32(snap_hash, (uint32_t)s->fsiz);
        snap_hash = zizhan_hal_hash_mix_str(snap_hash, s->uid);
        snap_hash = zizhan_hal_hash_mix_str(snap_hash, s->agrp);
    }

    if (!s_has_init_hash) {
        s_init_hash = snap_hash;
        s_last_hash = snap_hash;
        s_has_init_hash = true;
    }
    const uint32_t diff_init = (snap_hash != s_init_hash) ? 1u : 0u;
    const uint32_t diff_prev = (snap_hash != s_last_hash) ? 1u : 0u;
    s_last_hash = snap_hash;

    bool should_dump = false;
    if (strcmp(why, "init_ready") == 0) {
        should_dump = zizhan_hal_dump_budget_allow(&s_dump_init, 1u);
    } else if (strcmp(why, "post_stopio") == 0) {
        should_dump = zizhan_hal_dump_budget_allow(&s_dump_stopio, 4u);
    } else if (strcmp(why, "notify") == 0) {
        should_dump = zizhan_hal_dump_budget_allow(&s_dump_notify, 6u);
    }
    if (!should_dump && diff_prev != 0u) {
        should_dump = zizhan_hal_dump_budget_allow(&s_dump_delta, 4u);
    }

    if (should_dump) {
        syslog(LOG_NOTICE,
               "ZizhanAudio HAL: dev_table reason=%s count=%u vis=%u ownd=%u dOut=%u sOut=%u changed=%u io_users=%u",
               why, (unsigned)dev_count, (unsigned)vis_count, (unsigned)ownd_count,
               (unsigned)d_out, (unsigned)s_out, (unsigned)diff_init, (unsigned)io_users);
        for (uint32_t i = 0u; i < dev_count; ++i) {
            const ZizhanHalDevSnap *s = &gHalDevSnaps[i];
            syslog(LOG_NOTICE,
                   "ZizhanAudio HAL: hdev id=%u cls=0x%08x hidn=%u uid=%s livn=%u goin=%u gone=%u tran=0x%08x sr=%.0f fsiz=%u agrp=[%s] grup=[%s]",
                   (unsigned)s->id, (unsigned)s->cls, (unsigned)s->hidn, s->uid,
                   (unsigned)s->livn, (unsigned)s->goin, (unsigned)s->gone,
                   (unsigned)s->tran, (double)s->sr, (unsigned)s->fsiz,
                   s->agrp, s->grup);
        }
    }

    /* Pass 2: Generalized hidden/visible non-Codec idle drain ONLY AFTER read-only dump. */
    const ZizhanVdefGuardOps ops = {
        .is_busy = zizhan_vdef_hal_is_busy,
        .read_running = zizhan_vdef_hal_read_running,
        .stop_null = zizhan_vdef_hal_stop_null,
        .read_io_users = zizhan_vdef_hal_read_io_users
    };

    uint32_t drained = 0u;
    uint32_t fsiz_resets = 0u;
    if (!zizhan_vdef_hal_is_busy(NULL)) {
        for (uint32_t i = 0u; i < dev_count; ++i) {
            const ZizhanHalDevSnap *s = &gHalDevSnaps[i];
            if (!zizhan_hdev_should_drain(s->uid, (uint32_t)s->goin)) {
                continue;
            }
            if (zizhan_vdef_hal_is_busy(NULL)) {
                break;
            }
            ZizhanVdefHalCtx ctx = { s->id };
            ZizhanVdefDrainResult res = zizhan_vdef_guard_drain(&ops, &ctx, ZIZHAN_VDEF_GUARD_MAX_STOPS);
            if (res.status == ZIZHAN_VDEF_DRAIN_EXECUTED) {
                drained++;
                syslog(LOG_NOTICE,
                       "ZizhanAudio HAL: hdev_guard_drain reason=%s dev=%u uid=%s hidn=%u pre_running=%u stops=%u post_running=%u io_users=%d",
                       why, (unsigned)s->id, s->uid, (unsigned)s->hidn,
                       (unsigned)res.pre_running, (unsigned)res.stops,
                       (unsigned)res.post_running, (int)res.io_users);
            }
        }
        /* Phase 98D (OBS-17 / C2): Reset any idle virtual/aggregate device stuck at fsiz > 1024
         * (e.g. id=61 VirtualAudioDevice_Default or id=71 VAD [vdef] AggDev 2 jumping to 4096
         * after Safari/mediaplaybackd) back to 1024 frames. Opt-out: zizhan_fsiz_fix=0. */
        if (fsizFixEnabled() && gAudioObjectSetPropertyData) {
            const AudioObjectPropertyAddress fsiz_addr = {
                kZizhanAudioPropBufferFrameSize,
                kAudioObjectPropertyScopeGlobal,
                kAudioObjectPropertyElementMain
            };
            for (uint32_t i = 0u; i < dev_count; ++i) {
                const ZizhanHalDevSnap *s = &gHalDevSnaps[i];
                if (!zizhan_hal_fsiz_should_reset(s->uid, (uint32_t)s->fsiz, true)) {
                    continue;
                }
                if (zizhan_vdef_hal_is_busy(NULL)) {
                    break;
                }
                UInt32 target = (UInt32)ZIZHAN_AUDIO_FSIZ_DEFAULT;
                OSStatus st = gAudioObjectSetPropertyData(
                    s->id, &fsiz_addr, 0u, NULL, (UInt32)sizeof(target), &target);
                UInt32 post = zizhan_hal_read_u32_prop(
                    s->id, kZizhanAudioPropBufferFrameSize, (UInt32)s->fsiz);
                fsiz_resets++;
                syslog(LOG_NOTICE,
                       "ZizhanAudio HAL: fsiz_reset dev=%u uid=%s pre=%u st=%d post=%u reason=%s io_users=%u",
                       (unsigned)s->id, s->uid, (unsigned)s->fsiz, (int)st, (unsigned)post,
                       why, (unsigned)atomic_load(&gIoUsers));
            }
        }
    }
    if (!should_dump && drained == 0u && fsiz_resets == 0u && strcmp(why, "notify") == 0) {
        syslog(LOG_NOTICE,
               "ZizhanAudio HAL: hdev_guard reason=notify devs=%u drained=0 changed=%u dOut=%u sOut=%u io_users=%u",
               (unsigned)dev_count, (unsigned)diff_init, (unsigned)d_out, (unsigned)s_out,
               (unsigned)atomic_load(&gIoUsers));
    }
}

static void initVdefGuard(void) {
    if (atomic_exchange(&gVdefGuardInitStarted, true)) {
        return;
    }
    if (!vdefGuardEnabled()) {
        syslog(LOG_NOTICE, "ZizhanAudio HAL: vdef_guard disabled by bootarg");
        return;
    }
    void *raw_size = dlsym(RTLD_DEFAULT, "AudioObjectGetPropertyDataSize");
    void *raw_get = dlsym(RTLD_DEFAULT, "AudioObjectGetPropertyData");
    void *raw_set = dlsym(RTLD_DEFAULT, "AudioObjectSetPropertyData");
    void *raw_stop = dlsym(RTLD_DEFAULT, "AudioDeviceStop");
    if (!raw_size || !raw_get || !raw_stop) {
        syslog(LOG_ERR, "ZizhanAudio HAL: vdef_guard dlsym failed size=%d get=%d set=%d stop=%d",
               raw_size ? 1 : 0, raw_get ? 1 : 0, raw_set ? 1 : 0, raw_stop ? 1 : 0);
        return;
    }
    gAudioObjectGetPropertyDataSize = (zizhan_ao_get_prop_size_fn)ZIZHAN_STRIP_PAC_FN(raw_size);
    gAudioObjectGetPropertyData = (zizhan_ao_get_prop_fn)ZIZHAN_STRIP_PAC_FN(raw_get);
    if (raw_set) {
        gAudioObjectSetPropertyData = (zizhan_ao_set_prop_fn)ZIZHAN_STRIP_PAC_FN(raw_set);
    }
    gAudioDeviceStop = (zizhan_ad_stop_fn)ZIZHAN_STRIP_PAC_FN(raw_stop);
    gVdefGuardQueue = dispatch_queue_create("org.unixnu.zizhan.audio.vdef_guard", DISPATCH_QUEUE_SERIAL);
    if (!gVdefGuardQueue) {
        syslog(LOG_ERR, "ZizhanAudio HAL: vdef_guard queue creation failed");
        return;
    }
    uint32_t ns = notify_register_dispatch(
        ZIZHAN_VDEF_NOTIFY_NAME,
        &gVdefNotifyToken,
        gVdefGuardQueue,
        ^(int token) {
            (void)token;
            zizhan_hal_dump_and_guard("notify");
        });
    atomic_store(&gVdefGuardReady, true);
    syslog(LOG_NOTICE, "ZizhanAudio HAL: vdef_guard initialized notify_status=%u set_prop=%d fsiz_fix=%d",
           (unsigned)ns, gAudioObjectSetPropertyData ? 1 : 0, fsizFixEnabled());
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3 * NSEC_PER_SEC)),
                   gVdefGuardQueue, ^{
                       zizhan_hal_dump_and_guard("init_ready");
                   });
}
static CFStringRef activeDeviceUID(void) {
    return legacyThun() ? CFSTR(kLegacyDeviceUID) : CFSTR(kBuiltinDeviceUID);
}
static int isStreamObject(AudioObjectID o) {
    return o == kOutStream || o == kInStream;
}

// ---- Kernel service ------------------------------------------------------------------------------------------------------------
static mach_vm_address_t gMapped[3];
// Present: the service exists and its v2 control page is valid. Ready (data flowing) is the kernel's
// own gate and comes only after StartIO, so it cannot decide whether the device is listed.
static int ready(void) {
    return gControl && zizhan_audio_control_valid(gControl);
}
static int captureReady(void) {
    return ready() && gCapture && gIn && zizhan_audio_capture_valid(gCapture);
}
static int running(void) {
    return ready() && (__atomic_load_n(&gControl->state, __ATOMIC_ACQUIRE) & ZizhanAudioOutputRunning);
}
static void disconnectService(void) {
    gControl = NULL; gCapture = NULL; gOut = NULL; gIn = NULL;
    for (unsigned i=0; i<3; ++i) if(gMapped[i]) {
        IOConnectUnmapMemory64(gConnect, i, mach_task_self(), gMapped[i]); gMapped[i]=0;
    }
    if(gConnect) IOServiceClose(gConnect);
    gConnect=0;
}
static int mapType(uint32_t type, void **out, mach_vm_size_t minimum) {
    mach_vm_address_t address=0; mach_vm_size_t size=0;
    if(IOConnectMapMemory64(gConnect,type,mach_task_self(),&address,&size,kIOMapAnywhere)!=kIOReturnSuccess)return -1;
    if(size<minimum) {
        IOConnectUnmapMemory64(gConnect, type, mach_task_self(), address);
        return -1;
    }
    gMapped[type]=address;
    *out=(void *)(uintptr_t)address; return 0;
}
static int connectService(void) {
    if(gControl)return ready()?0:-1;
    io_service_t service=IOServiceGetMatchingService(kIOMainPortDefault,IOServiceMatching(ZIZHAN_AUDIO_SERVICE_CLASS));
    if(!service)return -1;
    kern_return_t kr=IOServiceOpen(service,mach_task_self(),0,&gConnect);
    IOObjectRelease(service);
    if(kr!=KERN_SUCCESS){gConnect=0;return -1;}
    void *control=NULL,*out=NULL,*in_ring=NULL;
    if(mapType(0,&control,sizeof(ZizhanAudioControl)) || mapType(1,&out,ZIZHAN_AUDIO_RING_FRAMES*4)) {
        disconnectService();return -1;
    }
    ZizhanAudioControl *c=control;
    if(!zizhan_audio_control_valid(c)) {
        disconnectService();return -1;
    }
    ZizhanAudioCaptureControl *cap=(ZizhanAudioCaptureControl *)zizhan_audio_capture_slot(c);
    if(zizhan_audio_capture_valid(cap) && mapType(ZizhanAudioMemoryCapture,&in_ring,ZIZHAN_AUDIO_CAPTURE_RING_BYTES)==0) {
        gCapture=cap;gIn=in_ring;
    }
    gOut=out;gControl=c;
    gHostTicksPerFrame=(Float64)c->ticks_per_frame_q32/4294967296.0;
    setHostClock();
    syslog(LOG_NOTICE,"ZizhanAudio HAL: zizhan stereo service connected (present, capture=%d)",gCapture?1:0);
    return 0;
}
static void *awaitService(void *unused) {
    (void)unused;
    // The DSP and real amplifier graph can become ready after audiomxd loads.
    // Advertise no audio device until the physical endpoint actually exists.
    for(unsigned i=0;i<900;i++) {
        pthread_mutex_lock(&gLock);int connected=connectService()==0;pthread_mutex_unlock(&gLock);
        if(connected) {
            AudioObjectPropertyAddress p[2]={
                {kAudioPlugInPropertyDeviceList,kAudioObjectPropertyScopeGlobal,kAudioObjectPropertyElementMain},
                {kAudioObjectPropertyOwnedObjects,kAudioObjectPropertyScopeGlobal,kAudioObjectPropertyElementMain}};
            if(gHost)gHost->PropertiesChanged(gHost,kPlugIn,2,p);
            return NULL;
        }
        usleep(100000);
    }
    syslog(LOG_ERR,"ZizhanAudio HAL: no zizhan audio service within 90 seconds");
    return NULL;
}
static kern_return_t call(uint32_t selector) {return gConnect ? IOConnectCallScalarMethod(gConnect, selector, NULL, 0, NULL, NULL) : KERN_FAILURE;}

// Match the actual 19.2 MHz Pong timer in CoreAudio's shared host clock.
// Resolve the selected runtime's constant from its instruction pair; the
// kernel accepts only an aligned shared-cache double with the expected value.
static void setHostClock(void) {
    uintptr_t symbol=(uintptr_t)dlsym(RTLD_DEFAULT,"AudioGetHostClockFrequency")&((((uintptr_t)1)<<47)-1);
    if(!symbol || !gConnect)return;
    const uint32_t *code=(const uint32_t *)symbol;
    uint32_t adrp=code[0],ldr=code[1];
    if((adrp&0x9f000000u)!=0x90000000u || (ldr&0xffc00000u)!=0xfd400000u ||
       ((ldr>>5)&31)!=(adrp&31))return;
    int64_t pages=(int64_t)(((adrp>>5)&0x7ffffu)<<2|((adrp>>29)&3));
    if(pages&(1<<20))pages-=1<<21;
    uint64_t address=(symbol&~(uintptr_t)0xfff)+(uint64_t)(pages*4096)+((ldr>>10)&0xfff)*8;
    kern_return_t r=IOConnectCallScalarMethod(gConnect,ZizhanAudioSetHostClock,&address,1,NULL,NULL);
    syslog(r?LOG_ERR:LOG_NOTICE,"ZizhanAudio HAL: host clock adjustment result=%x",r);
}

// ---- Helpers ---------------------------------------------------------------------------------------------------------------------
static AudioStreamBasicDescription format(UInt32 channels) {
    AudioStreamBasicDescription f = {0};
    f.mSampleRate = kRate;
    f.mFormatID = kAudioFormatLinearPCM;
    f.mFormatFlags = kAudioFormatFlagIsFloat | kAudioFormatFlagsNativeEndian | kAudioFormatFlagIsPacked;
    f.mBytesPerPacket = 4 * channels; f.mFramesPerPacket = 1; f.mBytesPerFrame = 4 * channels;
    f.mChannelsPerFrame = channels; f.mBitsPerChannel = 32;
    return f;
}
#define REPLY(type, value) do { if (!outData || !outDataSize) { return kAudioHardwareIllegalOperationError; } if (inDataSize < sizeof(type)) { return kAudioHardwareBadPropertySizeError; } *(type *)outData = (value); *outDataSize = sizeof(type); return 0; } while (0)
#define REPLY_STR(text) REPLY(CFStringRef, CFSTR(text))
static UInt32 latencyFrames(void) {return gControl ? gControl->lead_frames : 2 * ZIZHAN_AUDIO_PERIOD_FRAMES;}

// ---- IUnknown --------------------------------------------------------------------------------------------------------------------
static HRESULT QueryInterface(void *self, REFIID uuid, LPVOID *out);
static ULONG AddRef(void *self) {(void)self; return atomic_fetch_add(&gRefs, 1) + 1;}
static ULONG Release(void *self) {
    (void)self;
    unsigned r = atomic_load(&gRefs);
    while (r && !atomic_compare_exchange_weak(&gRefs, &r, r - 1u)) {
    }
    return r ? r - 1u : 0u;
}

// The nonwaiting registry lookup makes an already-ready output visible during
// HAL's initial enumeration. Retry in a worker only when hardware is absent.
static OSStatus Initialize(AudioServerPlugInDriverRef d, AudioServerPlugInHostRef host) {
    (void)d;
    gHost = host;
    (void)legacyThun();
    initVdefGuard();
    pthread_mutex_lock(&gLock);
    int connected = connectService() == 0;
    pthread_mutex_unlock(&gLock);
    syslog(LOG_NOTICE, "ZizhanAudio HAL: AudioServerPlugIn initialized connected=%d", connected);
    if (!connected) {
        pthread_t worker;
        if (pthread_create(&worker, NULL, awaitService, NULL) == 0) {
            pthread_detach(worker);
        }
    }
    return 0;
}
static OSStatus CreateDevice(AudioServerPlugInDriverRef d, CFDictionaryRef desc, const AudioServerPlugInClientInfo *c, AudioObjectID *o) {(void)d; (void)desc; (void)c; (void)o; return kAudioHardwareUnsupportedOperationError;}
static OSStatus DestroyDevice(AudioServerPlugInDriverRef d, AudioObjectID o) {(void)d; (void)o; return kAudioHardwareUnsupportedOperationError;}
// F-03b (12-02 attended): Safari's playback reached the device's volume but never StartIO, and nothing
// recorded which processes the audio server attached to this device. Each attach/detach is logged with
// the client's pid and bundle, so a session that is routed here but never starts IO is visible.
static atomic_uint gDeviceClients;
static void logDeviceClient(const char *what, const AudioServerPlugInClientInfo *c, unsigned clients) {
    char bundle[96] = "?";
    if (c && c->mBundleID) {
        if (!CFStringGetCString(c->mBundleID, bundle, sizeof bundle, kCFStringEncodingUTF8)) {
            bundle[0] = '?';
            bundle[1] = 0;
        }
    }
    syslog(LOG_NOTICE, "ZizhanAudio HAL: client %s id=%u pid=%d bundle=%s clients=%u io_users=%u", what,
           c ? (unsigned)c->mClientID : 0u, c ? (int)c->mProcessID : -1, bundle, clients, atomic_load(&gIoUsers));
}
static OSStatus AddDeviceClient(AudioServerPlugInDriverRef d, AudioObjectID o, const AudioServerPlugInClientInfo *c) {
    (void)d;
    if (o == kDevice) {
        logDeviceClient("add", c, atomic_fetch_add(&gDeviceClients, 1u) + 1u);
    }
    return 0;
}
static OSStatus RemoveDeviceClient(AudioServerPlugInDriverRef d, AudioObjectID o, const AudioServerPlugInClientInfo *c) {
    (void)d;
    if (o == kDevice) {
        unsigned clients = atomic_load(&gDeviceClients);
        while (clients && !atomic_compare_exchange_weak(&gDeviceClients, &clients, clients - 1u)) {
        }
        logDeviceClient("remove", c, clients ? clients - 1u : 0u);
    }
    return 0;
}
static OSStatus PerformDeviceConfigurationChange(AudioServerPlugInDriverRef d, AudioObjectID o, UInt64 a, void *i) {(void)d; (void)o; (void)a; (void)i; return 0;}
static OSStatus AbortDeviceConfigurationChange(AudioServerPlugInDriverRef d, AudioObjectID o, UInt64 a, void *i) {(void)d; (void)o; (void)a; (void)i; return 0;}

// ---- Properties ------------------------------------------------------------------------------------------------------------------
static Boolean HasProperty(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a);
static OSStatus GetPropertyDataSize(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a,
                                    UInt32 qs, const void *q, UInt32 *size);
static OSStatus GetPropertyData(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a, UInt32 qs,
                                const void *q, UInt32 inDataSize, UInt32 *outDataSize, void *outData);

static OSStatus IsPropertySettable(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a, Boolean *out) {
    (void)d; (void)pid;
    const int builtin = !legacyThun();
    *out = ((o == kVolume || (builtin && o == kSpeakerVolume)) &&
            (a->mSelector == kAudioLevelControlPropertyScalarValue || a->mSelector == kAudioLevelControlPropertyDecibelValue)) ||
           (builtin && (o == kSpeakerMute || (o == kInMute && captureReady())) &&
            a->mSelector == kAudioBooleanControlPropertyValue) ||
           (builtin && (o == kOutDataSource || (o == kInDataSource && captureReady())) &&
            a->mSelector == kAudioSelectorControlPropertyCurrentItem) ||
           ((o == kOutStream || (o == kInStream && captureReady())) &&
            (a->mSelector == kAudioStreamPropertyVirtualFormat || a->mSelector == kAudioStreamPropertyPhysicalFormat || a->mSelector == kAudioStreamPropertyIsActive)) ||
           (o == kDevice && (a->mSelector == kAudioDevicePropertyNominalSampleRate ||
                             (fsizFixEnabled() && a->mSelector == kZizhanAudioPropBufferFrameSize)));
    return HasProperty(d, o, pid, a) ? 0 : kAudioHardwareUnknownPropertyError;
}

/* Mobile speaker dB span: audiomxd divides DecibelRange into 16 steps; -26 dB gives 1.625 dB/step
 * (80% slider = -5.2 dB = 0.55 linear instead of -12 dB = 0.251 under the old -48 dB studio span),
 * while 0% (-26 dB) remains exact digital silence (0.0f). */
static const Float32 kMinVolumeDb = -26.0f;
static Float32 toDb(Float32 scalar) {
    if (scalar <= 0.0f) { return kMinVolumeDb; }
    Float32 db = 20.0f * log10f(scalar);
    return db < kMinVolumeDb ? kMinVolumeDb : (db > 0.0f ? 0.0f : db);
}
static Float32 fromDb(Float32 db) {
    if (db <= kMinVolumeDb) { return 0.0f; }
    if (db >= 0.0f) { return 1.0f; }
    return powf(10.0f, db / 20.0f);
}

static OSStatus setPropertyData(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a, UInt32 qs,
                                const void *q, UInt32 size, const void *data) {
    (void)d; (void)qs; (void)q;
    if (!data) {
        return kAudioHardwareIllegalOperationError;
    }
    if (legacyThun() && o >= kSpeakerVolume) {
        return kAudioHardwareBadObjectError;
    }
    if (!captureReady() && (o == kInStream || o == kInMute || o == kInDataSource)) {
        return kAudioHardwareBadObjectError;
    }
    if ((o == kVolume || (!legacyThun() && o == kSpeakerVolume)) && size >= sizeof(Float32)) {
        Float32 v = *(const Float32 *)data;
        if (!isfinite(v)) {
            return kAudioHardwareIllegalOperationError;
        }
        if (a->mSelector == kAudioLevelControlPropertyDecibelValue) {
            v = fromDb(v);
        } else if (a->mSelector != kAudioLevelControlPropertyScalarValue) {
            return kAudioHardwareUnknownPropertyError;
        }
        Float32 clamped = v < 0 ? 0 : v > 1 ? 1 : v;
        Float32 prev = atomic_exchange(&gVolume, clamped);
        if (fabsf(clamped - prev) >= 1e-5f) {
            syslog(LOG_NOTICE, "ZizhanAudio HAL: volume set scalar=%.4f db=%.2f", (double)clamped, (double)toDb(clamped));
            AudioObjectPropertyAddress changed[2] = {{kAudioLevelControlPropertyScalarValue, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain},
                                                     {kAudioLevelControlPropertyDecibelValue, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain}};
            if (gHost) {
                gHost->PropertiesChanged(gHost, kVolume, 2, changed);
                if (!legacyThun()) {
                    gHost->PropertiesChanged(gHost, kSpeakerVolume, 2, changed);
                }
            }
        }
        return 0;
    }
    if (!legacyThun() && (o == kSpeakerMute || (o == kInMute && captureReady())) &&
        a->mSelector == kAudioBooleanControlPropertyValue) {
        if (size < sizeof(UInt32)) {
            return kAudioHardwareBadPropertySizeError;
        }
        const UInt32 muted = (*(const UInt32 *)data) ? 1u : 0u;
        atomic_uint *slot = (o == kSpeakerMute) ? &gOutMuted : &gInMuted;
        if (atomic_exchange(slot, muted) != muted) {
            syslog(LOG_NOTICE, "ZizhanAudio HAL: mute set object=%u muted=%u pid=%d",
                   (unsigned)o, (unsigned)muted, (int)pid);
            AudioObjectPropertyAddress changed = {
                kAudioBooleanControlPropertyValue,
                kAudioObjectPropertyScopeGlobal,
                kAudioObjectPropertyElementMain
            };
            if (gHost) {
                gHost->PropertiesChanged(gHost, o, 1, &changed);
            }
        }
        return 0;
    }
    if (!legacyThun() && (o == kOutDataSource || (o == kInDataSource && captureReady())) &&
        a->mSelector == kAudioSelectorControlPropertyCurrentItem) {
        if (size < sizeof(UInt32)) {
            return kAudioHardwareBadPropertySizeError;
        }
        const UInt32 expected = (o == kInDataSource) ? (UInt32)kDataSourceInternalMic : (UInt32)kDataSourceInternalSpeaker;
        if (*(const UInt32 *)data != expected) {
            return kAudioHardwareIllegalOperationError;
        }
        return 0;
    }
    if((o==kOutStream || (o==kInStream && captureReady())) && a->mSelector==kAudioStreamPropertyIsActive) {
        if(size!=sizeof(UInt32))return kAudioHardwareBadPropertySizeError;
        const UInt32 active=*(const UInt32 *)data;
        if(active>1)return kAudioHardwareIllegalOperationError;
        atomic_uint *slot = (o==kOutStream) ? &gOutActive : &gInActive;
        if(atomic_exchange(slot,active)!=active) {
            syslog(LOG_NOTICE,"ZizhanAudio HAL: stream=%u active=%u pid=%d",(unsigned)o,(unsigned)active,(int)pid);
            if(gHost) gHost->PropertiesChanged(gHost,o,1,a);
        }
        return 0;
    }
    if ((o == kOutStream || (o == kInStream && captureReady())) &&
        (a->mSelector == kAudioStreamPropertyVirtualFormat || a->mSelector == kAudioStreamPropertyPhysicalFormat)) {
        if(size!=sizeof(AudioStreamBasicDescription))return kAudioHardwareBadPropertySizeError;
        const UInt32 want_ch = (o == kOutStream) ? 2 : 1;
        const AudioStreamBasicDescription *f = data, expected = format(want_ch);
        return f->mSampleRate==expected.mSampleRate && f->mFormatID==expected.mFormatID &&
            f->mFormatFlags==expected.mFormatFlags && f->mBytesPerPacket==expected.mBytesPerPacket &&
            f->mFramesPerPacket==1 && f->mBytesPerFrame==expected.mBytesPerFrame &&
            f->mChannelsPerFrame==want_ch && f->mBitsPerChannel==32 ? 0 : kAudioDeviceUnsupportedFormatError;
    }
    if (o == kDevice && a->mSelector == kAudioDevicePropertyNominalSampleRate) {
        return size >= sizeof(Float64) && *(const Float64 *)data == kRate ? 0 : kAudioDeviceUnsupportedFormatError;
    }
    if (o == kDevice && fsizFixEnabled() && a->mSelector == kZizhanAudioPropBufferFrameSize) {
        if (size < sizeof(UInt32)) {
            return kAudioHardwareBadPropertySizeError;
        }
        const UInt32 req = *(const UInt32 *)data;
        if (!zizhan_hal_valid_buffer_frame_size((uint32_t)req)) {
            return kAudioHardwareIllegalOperationError;
        }
        const UInt32 clamped = (UInt32)zizhan_hal_calc_buffer_frame_size(
            (uint32_t)req, (uint32_t)atomic_load(&gBufferFrameSize), true);
        const UInt32 prev = (UInt32)atomic_exchange(&gBufferFrameSize, (unsigned)clamped);
        syslog(LOG_NOTICE, "ZizhanAudio HAL: fsiz set req=%u prev=%u cur=%u pid=%d",
               (unsigned)req, (unsigned)prev, (unsigned)clamped, (int)pid);
        if (clamped != prev && gHost) {
            AudioObjectPropertyAddress changed = {
                kZizhanAudioPropBufferFrameSize,
                kAudioObjectPropertyScopeGlobal,
                kAudioObjectPropertyElementMain
            };
            gHost->PropertiesChanged(gHost, kDevice, 1, &changed);
        }
        return 0;
    }
    return kAudioHardwareUnknownPropertyError;
}

// F-03b / F-06: a refused set (an unsupported rate or format asked while a session is configured) used to
// be silent. Log each distinct refusal once, with the requested value and the requesting pid.
static OSStatus SetPropertyData(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a, UInt32 qs,
                                const void *q, UInt32 size, const void *data) {
    if (!a) {
        return kAudioHardwareIllegalOperationError;
    }
    OSStatus r = setPropertyData(d, o, pid, a, qs, q, size, data);
    if (r) {
        static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
        static struct {AudioObjectID object; UInt32 selector; OSStatus error; Float64 rate; UInt32 channels, flags;} seen[32];
        static unsigned count;
        Float64 rate = 0;
        UInt32 channels = 0, flags = 0;
        if (data && a->mSelector == kAudioDevicePropertyNominalSampleRate && size >= sizeof(Float64)) {
            rate = *(const Float64 *)data;
        } else if (data && size >= sizeof(AudioStreamBasicDescription) &&
                   (a->mSelector == kAudioStreamPropertyVirtualFormat || a->mSelector == kAudioStreamPropertyPhysicalFormat)) {
            const AudioStreamBasicDescription *f = data;
            rate = f->mSampleRate;
            channels = f->mChannelsPerFrame;
            flags = f->mFormatFlags;
        }
        pthread_mutex_lock(&lock);
        unsigned i = 0;
        for (; i < count; i++) {
            if (seen[i].object == o && seen[i].selector == a->mSelector && seen[i].error == r &&
                seen[i].rate == rate && seen[i].channels == channels && seen[i].flags == flags) {
                break;
            }
        }
        if (i == count && count < 32) {
            seen[count].object = o; seen[count].selector = a->mSelector; seen[count].error = r;
            seen[count].rate = rate; seen[count].channels = channels; seen[count++].flags = flags;
            UInt32 s = a->mSelector;
            syslog(LOG_NOTICE, "ZizhanAudio HAL: set refused object=%u selector=%c%c%c%c pid=%d rate=%.0f channels=%u flags=0x%x error=%d",
                   o, (char)(s >> 24), (char)(s >> 16), (char)(s >> 8), (char)s, (int)pid, rate, channels, flags, (int)r);
        }
        pthread_mutex_unlock(&lock);
    }
    return r;
}

static Boolean HasProperty(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a) {
    UInt32 size = 0;
    return GetPropertyDataSize(d, o, pid, a, 0, NULL, &size) == 0;
}

static OSStatus GetPropertyDataSize(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a,
                                    UInt32 qs, const void *q, UInt32 *size) {
    if (!a || !size) {
        return kAudioHardwareIllegalOperationError;
    }
    // Conversion selectors read their input value even for a size query.
    // Give that path defined input rather than uninitialized stack bytes.
    UInt8 scratch[1024] = {0};
    UInt32 written = 0;
    OSStatus r = GetPropertyData(d, o, pid, a, qs, q, sizeof scratch, &written, scratch);
    if (r == 0) {
        *size = written;
    }
    return r;
}

static UInt32 objects(AudioObjectID o, AudioObjectPropertyScope scope, AudioObjectID *list) {
    UInt32 n = 0;
    if (o == kPlugIn && ready()) {
        list[n++] = kDevice;
    } else if (o == kDevice) {
        const int builtin = !legacyThun();
        if (scope != kAudioObjectPropertyScopeInput) {
            list[n++] = kOutStream;
            list[n++] = kVolume;
            if (builtin) {
                list[n++] = kSpeakerVolume;
                list[n++] = kSpeakerMute;
                list[n++] = kOutDataSource;
            }
        }
        if (captureReady() && scope != kAudioObjectPropertyScopeOutput) {
            list[n++] = kInStream;
            if (builtin) {
                list[n++] = kInMute;
                list[n++] = kInDataSource;
            }
        }
    }
    return n;
}

static OSStatus propertyData(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a, UInt32 qs,
                             const void *q, UInt32 inDataSize, UInt32 *outDataSize, void *outData) {
    (void)d; (void)pid;
    if (!a || !outDataSize || (inDataSize > 0u && !outData)) {
        return kAudioHardwareIllegalOperationError;
    }
    if (legacyThun() && o >= kSpeakerVolume) {
        return kAudioHardwareBadObjectError;
    }
    if (!captureReady() && (o == kInStream || o == kInMute || o == kInDataSource)) {
        return kAudioHardwareBadObjectError;
    }
    const AudioObjectPropertySelector s = a->mSelector;
    // iOS18 enumerates these lists before accepting a newly discovered
    // device. An empty supported list differs from an unknown property.
    if (o >= kPlugIn && o <= kMaxObject &&
        (s == kAudioObjectPropertyCustomPropertyInfoList ||
         (o == kPlugIn && (s == kAudioPlugInPropertyBoxList || s == kAudioPlugInPropertyClockDeviceList)) ||
         ((o == kOutStream || o == kInStream) && s == 'taps'))) {
        *outDataSize = 0;
        return 0;
    }
    switch (o) {
    case kPlugIn:
        switch (s) {
        case kAudioObjectPropertyBaseClass: REPLY(AudioClassID, kAudioObjectClassID);
        case kAudioObjectPropertyClass: REPLY(AudioClassID, kAudioPlugInClassID);
        case kAudioObjectPropertyOwner: REPLY(AudioObjectID, kAudioObjectUnknown);
        case kAudioObjectPropertyManufacturer: REPLY_STR("UniXNU");
        case kAudioObjectPropertyOwnedObjects:
        case kAudioPlugInPropertyDeviceList: {
            if (!ready() || inDataSize < sizeof(AudioObjectID)) {*outDataSize = 0; return 0;}
            ((AudioObjectID *)outData)[0] = kDevice; *outDataSize = sizeof(AudioObjectID); return 0;
        }
        case kAudioPlugInPropertyTranslateUIDToDevice: {
            CFStringRef uid = q && qs >= sizeof(CFStringRef) ? *(const CFStringRef *)q : NULL;
            REPLY(AudioObjectID, ready() && uid && CFStringCompare(uid, activeDeviceUID(), 0) == kCFCompareEqualTo ? kDevice : kAudioObjectUnknown);
        }
        case kAudioPlugInPropertyResourceBundle: REPLY_STR("");
        default: return kAudioHardwareUnknownPropertyError;
        }
    case kDevice:
        switch (s) {
        case kAudioObjectPropertyBaseClass: REPLY(AudioClassID, kAudioObjectClassID);
        case kAudioObjectPropertyClass: REPLY(AudioClassID, kAudioDeviceClassID);
        case kAudioObjectPropertyOwner: REPLY(AudioObjectID, kPlugIn);
        case kAudioObjectPropertyName: REPLY_STR("Speaker");
        case kAudioObjectPropertyManufacturer: REPLY_STR("UniXNU");
        case kAudioDevicePropertyDeviceUID: REPLY(CFStringRef, activeDeviceUID());
        case kAudioDevicePropertyModelUID: REPLY_STR(kModelUID);
        case kAudioObjectPropertyModelName: REPLY_STR("Zizhan Stereo Speaker");
        case kAudioObjectPropertySerialNumber: REPLY_STR("Zizhan-SM8475");
        case kAudioObjectPropertyFirmwareVersion: REPLY_STR("1.0");
        case kAudioObjectPropertyIdentify: REPLY(UInt32, 0);
        case kAudioObjectPropertyElementName: REPLY_STR("");
        case kAudioDevicePropertyConfigurationApplication: REPLY_STR("com.apple.Preferences");
        case 'accs': REPLY(UInt32, 0);
        case 'auto': REPLY(UInt32, 0);
        // BuiltIn Codec contract (iPad7,12 Device_Codec_Aspen): exposes 'pspk'/'pmbi' so
        // VirtualAudioDevice_Default ('vdef') never unpicks a wired 'ptbo' port onto NullIOProc.
        // Runtime rollback: zizhan_audio_legacy_thun=1 restores legacy UID + Thunderbolt transport.
        case kAudioDevicePropertyTransportType:
            REPLY(UInt32, legacyThun() ? kAudioDeviceTransportTypeThunderbolt : kAudioDeviceTransportTypeBuiltIn);
        case kAudioDevicePropertyRelatedDevices: REPLY(AudioObjectID, kDevice);
        case kAudioDevicePropertyClockDomain: REPLY(UInt32, 0);
        case kAudioDevicePropertyDeviceIsAlive: REPLY(UInt32, ready());
        case kAudioDevicePropertyDeviceIsRunning: REPLY(UInt32, gIoUsers > 0);
        // Darwin24's kAudioDevicePropertySupportsIsolatedIO is a UInt32.
        // This ASPL implements shared output IO, without isolated callbacks.
        case 'siso': REPLY(UInt32, 0);
        // 22H374 kAudioDevicePropertyWantsDisplayRouting, also UInt32.
        // TFA9873 speakers are not an HDMI/DisplayPort audio endpoint.
        case 'drte': REPLY(UInt32, 0);
        case kAudioDevicePropertyDeviceCanBeDefaultDevice:
            REPLY(UInt32, a->mScope == kAudioObjectPropertyScopeInput ? captureReady() : ready());
        case kAudioDevicePropertyDeviceCanBeDefaultSystemDevice:
            REPLY(UInt32, a->mScope == kAudioObjectPropertyScopeInput ? captureReady() : ready());
        case kAudioDevicePropertyLatency: REPLY(UInt32, latencyFrames());
        case kAudioDevicePropertySafetyOffset: REPLY(UInt32, latencyFrames()+2*ZIZHAN_AUDIO_PERIOD_FRAMES);
        case kAudioDevicePropertyNominalSampleRate: REPLY(Float64, kRate);
        case kAudioDevicePropertyAvailableNominalSampleRates: REPLY(AudioValueRange, ((AudioValueRange){kRate, kRate}));
        case kZizhanAudioPropBufferFrameSize: {
            if (!fsizFixEnabled()) {
                return kAudioHardwareUnknownPropertyError;
            }
            REPLY(UInt32, (UInt32)atomic_load(&gBufferFrameSize));
        }
        case kZizhanAudioPropBufferFrameSizeRange: {
            if (!fsizFixEnabled()) {
                return kAudioHardwareUnknownPropertyError;
            }
            REPLY(AudioValueRange, ((AudioValueRange){(Float64)ZIZHAN_AUDIO_FSIZ_MIN, (Float64)ZIZHAN_AUDIO_FSIZ_RANGE_MAX}));
        }
        case kZizhanAudioPropCalculateBufferFrameSize: {
            if (!fsizFixEnabled()) {
                return kAudioHardwareUnknownPropertyError;
            }
            if (inDataSize < sizeof(UInt32)) {
                return kAudioHardwareBadPropertySizeError;
            }
            const UInt32 req = (q && qs >= sizeof(UInt32)) ? *(const UInt32 *)q : 0u;
            const UInt32 reply = (UInt32)zizhan_hal_calc_buffer_frame_size(
                (uint32_t)req, (uint32_t)atomic_load(&gBufferFrameSize), true);
            if (q && qs >= sizeof(UInt32)) {
                static pthread_mutex_t cfsz_lock = PTHREAD_MUTEX_INITIALIZER;
                static struct { UInt32 req; UInt32 reply; } cfsz_seen[16];
                static unsigned cfsz_count;
                pthread_mutex_lock(&cfsz_lock);
                unsigned ci = 0u;
                for (; ci < cfsz_count; ++ci) {
                    if (cfsz_seen[ci].req == req && cfsz_seen[ci].reply == reply) {
                        break;
                    }
                }
                if (ci == cfsz_count && cfsz_count < 16u) {
                    cfsz_seen[cfsz_count].req = req;
                    cfsz_seen[cfsz_count++].reply = reply;
                    syslog(LOG_NOTICE, "ZizhanAudio HAL: cfsz query req=%u reply=%u pid=%d",
                           (unsigned)req, (unsigned)reply, (int)pid);
                }
                pthread_mutex_unlock(&cfsz_lock);
            }
            *(UInt32 *)outData = reply;
            *outDataSize = (UInt32)sizeof(UInt32);
            return 0;
        }
        case kAudioDevicePropertyIsHidden: REPLY(UInt32, 0);
        case kAudioDevicePropertyZeroTimeStampPeriod: REPLY(UInt32, ZIZHAN_AUDIO_RING_FRAMES);
        case kAudioDevicePropertyClockIsStable: REPLY(UInt32, 1);
        case kAudioDevicePropertyClockAlgorithm: REPLY(UInt32, kAudioDeviceClockAlgorithmRaw);
        case kAudioDevicePropertyPreferredChannelsForStereo: {
            if (inDataSize < 2 * sizeof(UInt32)) return kAudioHardwareBadPropertySizeError;
            ((UInt32 *)outData)[0] = 1; ((UInt32 *)outData)[1] = a->mScope == kAudioObjectPropertyScopeInput ? 1 : 2;
            *outDataSize = 2 * sizeof(UInt32); return 0;
        }
        case kAudioDevicePropertyPreferredChannelLayout: {
            const UInt32 channels = a->mScope == kAudioObjectPropertyScopeInput ? (captureReady() ? 1 : 0) : 2;
            const UInt32 bytes = (UInt32)(offsetof(AudioChannelLayout, mChannelDescriptions) + channels * sizeof(AudioChannelDescription));
            if (inDataSize < bytes) return kAudioHardwareBadPropertySizeError;
            AudioChannelLayout *l = outData;
            memset(l, 0, bytes);
            l->mChannelLayoutTag = kAudioChannelLayoutTag_UseChannelDescriptions;
            l->mNumberChannelDescriptions = channels;
            if (channels == 1) l->mChannelDescriptions[0].mChannelLabel = kAudioChannelLabel_Mono;
            else if (channels == 2) {
                l->mChannelDescriptions[0].mChannelLabel = kAudioChannelLabel_Left;
                l->mChannelDescriptions[1].mChannelLabel = kAudioChannelLabel_Right;
            }
            *outDataSize = bytes; return 0;
        }
        case kAudioObjectPropertyOwnedObjects:
        case kAudioDevicePropertyStreams:
        case kAudioObjectPropertyControlList: {
            AudioObjectID list[10];
            UInt32 n = objects(kDevice, a->mScope, list), out = 0;
            for (UInt32 i = 0; i < n; ++i) {
                if (s == kAudioDevicePropertyStreams && !isStreamObject(list[i])) {
                    continue;
                }
                if (s == kAudioObjectPropertyControlList && isStreamObject(list[i])) {
                    continue;
                }
                if ((out + 1) * sizeof(AudioObjectID) > inDataSize) {
                    break;
                }
                ((AudioObjectID *)outData)[out++] = list[i];
            }
            *outDataSize = out * (UInt32)sizeof(AudioObjectID);
            return 0;
        }
        default: return kAudioHardwareUnknownPropertyError;
        }
    case kOutStream:
    case kInStream: {
        const UInt32 channels = o == kOutStream ? 2 : 1;
        switch (s) {
        case kAudioObjectPropertyBaseClass: REPLY(AudioClassID, kAudioObjectClassID);
        case kAudioObjectPropertyClass: REPLY(AudioClassID, kAudioStreamClassID);
        case kAudioObjectPropertyOwner: REPLY(AudioObjectID, kDevice);
        case kAudioObjectPropertyName: if (o == kOutStream) REPLY_STR("Speaker"); REPLY_STR("Microphone");
        case kAudioObjectPropertyOwnedObjects: *outDataSize = 0; return 0;
        case kAudioStreamPropertyIsActive: REPLY(UInt32, atomic_load(o == kOutStream ? &gOutActive : &gInActive));
        case kAudioStreamPropertyDirection: REPLY(UInt32, o == kInStream);
        case kAudioStreamPropertyTerminalType: REPLY(UInt32, o == kOutStream ? kAudioStreamTerminalTypeSpeaker : kAudioStreamTerminalTypeMicrophone);
        case kAudioStreamPropertyStartingChannel: REPLY(UInt32, 1);
        case kAudioStreamPropertyLatency: REPLY(UInt32, 0);
        case kAudioStreamPropertyVirtualFormat:
        case kAudioStreamPropertyPhysicalFormat: REPLY(AudioStreamBasicDescription, format(channels));
        case kAudioStreamPropertyAvailableVirtualFormats:
        case kAudioStreamPropertyAvailablePhysicalFormats: {
            AudioStreamRangedDescription r = {format(channels), {kRate, kRate}};
            REPLY(AudioStreamRangedDescription, r);
        }
        default: return kAudioHardwareUnknownPropertyError;
        }
    }
    case kVolume:
    case kSpeakerVolume:
        switch (s) {
        case kAudioObjectPropertyBaseClass: REPLY(AudioClassID, kAudioLevelControlClassID);
        case kAudioObjectPropertyClass: REPLY(AudioClassID, kAudioVolumeControlClassID);
        case kAudioObjectPropertyOwner: REPLY(AudioObjectID, kDevice);
        case kAudioObjectPropertyOwnedObjects: *outDataSize = 0; return 0;
        case kAudioControlPropertyScope: REPLY(AudioObjectPropertyScope, kAudioObjectPropertyScopeOutput);
        case kAudioControlPropertyElement:
            REPLY(AudioObjectPropertyElement,
                  (o == kSpeakerVolume) ? (AudioObjectPropertyElement)kCodecSpeakerElement : kAudioObjectPropertyElementMain);
        case kAudioLevelControlPropertyScalarValue: REPLY(Float32, gVolume);
        case kAudioLevelControlPropertyDecibelValue: REPLY(Float32, toDb(gVolume));
        case kAudioLevelControlPropertyDecibelRange: REPLY(AudioValueRange, ((AudioValueRange){kMinVolumeDb, 0.0}));
        case kAudioLevelControlPropertyConvertScalarToDecibels:
            if (inDataSize < sizeof(Float32)) return kAudioHardwareBadPropertySizeError;
            *(Float32 *)outData = toDb(*(Float32 *)outData); *outDataSize = sizeof(Float32); return 0;
        case kAudioLevelControlPropertyConvertDecibelsToScalar:
            if (inDataSize < sizeof(Float32)) return kAudioHardwareBadPropertySizeError;
            *(Float32 *)outData = fromDb(*(Float32 *)outData); *outDataSize = sizeof(Float32); return 0;
        default: return kAudioHardwareUnknownPropertyError;
        }
    case kSpeakerMute:
    case kInMute:
        switch (s) {
        case kAudioObjectPropertyBaseClass: REPLY(AudioClassID, kAudioBooleanControlClassID);
        case kAudioObjectPropertyClass: REPLY(AudioClassID, kAudioMuteControlClassID);
        case kAudioObjectPropertyOwner: REPLY(AudioObjectID, kDevice);
        case kAudioObjectPropertyOwnedObjects: *outDataSize = 0; return 0;
        case kAudioControlPropertyScope:
            REPLY(AudioObjectPropertyScope,
                  (o == kSpeakerMute) ? kAudioObjectPropertyScopeOutput : kAudioObjectPropertyScopeInput);
        case kAudioControlPropertyElement:
            REPLY(AudioObjectPropertyElement,
                  (o == kSpeakerMute) ? (AudioObjectPropertyElement)kCodecSpeakerElement : kAudioObjectPropertyElementMain);
        case kAudioBooleanControlPropertyValue:
            REPLY(UInt32, atomic_load(o == kSpeakerMute ? &gOutMuted : &gInMuted) ? 1u : 0u);
        default: return kAudioHardwareUnknownPropertyError;
        }
    case kInDataSource:
    case kOutDataSource: {
        const UInt32 item = (o == kInDataSource) ? (UInt32)kDataSourceInternalMic : (UInt32)kDataSourceInternalSpeaker;
        switch (s) {
        case kAudioObjectPropertyBaseClass: REPLY(AudioClassID, kAudioSelectorControlClassID);
        case kAudioObjectPropertyClass: REPLY(AudioClassID, kAudioDataSourceControlClassID);
        case kAudioObjectPropertyOwner: REPLY(AudioObjectID, kDevice);
        case kAudioObjectPropertyOwnedObjects: *outDataSize = 0; return 0;
        case kAudioControlPropertyScope:
            REPLY(AudioObjectPropertyScope,
                  (o == kInDataSource) ? kAudioObjectPropertyScopeInput : kAudioObjectPropertyScopeOutput);
        case kAudioControlPropertyElement:
            REPLY(AudioObjectPropertyElement, kAudioObjectPropertyElementMain);
        case kAudioSelectorControlPropertyCurrentItem:
        case kAudioSelectorControlPropertyAvailableItems:
            REPLY(UInt32, item);
        case kAudioSelectorControlPropertyItemName: {
            if (q != NULL) {
                if (qs < sizeof(UInt32) || *(const UInt32 *)q != item) {
                    return kAudioHardwareIllegalOperationError;
                }
            }
            CFStringRef name = (o == kInDataSource) ? CFSTR("Built-In Microphone") : CFSTR("Built-In Speaker");
            REPLY(CFStringRef, name);
        }
        default: return kAudioHardwareUnknownPropertyError;
        }
    }
    default:
        return kAudioHardwareBadObjectError;
    }
}

// Keep missing Darwin24 properties distinguishable from a dead DSP, without
// flooding the console or returning invented values to retain a route.
static OSStatus GetPropertyData(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid,
    const AudioObjectPropertyAddress *a, UInt32 qs, const void *q, UInt32 size,
    UInt32 *written, void *data) {
    OSStatus r=propertyData(d,o,pid,a,qs,q,size,written,data);
    if(r && a) {
        static pthread_mutex_t lock=PTHREAD_MUTEX_INITIALIZER;
        static struct {AudioObjectID object;UInt32 selector,scope;OSStatus error;} seen[48];
        static unsigned count;
        pthread_mutex_lock(&lock);
        unsigned i=0;
        for(;i<count;i++)if(seen[i].object==o && seen[i].selector==a->mSelector &&
            seen[i].scope==a->mScope && seen[i].error==r)break;
        if(i==count && count<48) {
            seen[count].object=o;seen[count].selector=a->mSelector;
            seen[count].scope=a->mScope;seen[count++].error=r;
            UInt32 s=a->mSelector;
            syslog(LOG_NOTICE,"ZizhanAudio HAL: property object=%u selector=%c%c%c%c scope=%x error=%d",
                o,(char)(s>>24),(char)(s>>16),(char)(s>>8),(char)s,a->mScope,(int)r);
        }
        pthread_mutex_unlock(&lock);
    }
    return r;
}

// ---- IO ----------------------------------------------------------------------------------------------------------------------------
static OSStatus StartIO(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client) {
    (void)d;
    if (o != kDevice) {
        return kAudioHardwareBadObjectError;
    }
    atomic_fetch_add(&gStartIOInFlight, 1u);
    pthread_mutex_lock(&gLock);
    OSStatus r = 0;
    if (gIoUsers == 0) {
        if (connectService()) {
            r = kAudioHardwareNotRunningError;
        } else {
            kern_return_t kr = KERN_FAILURE;
            for (unsigned attempt = 0; attempt < 25; ++attempt) {
                kr = call(ZizhanAudioStartOutput);
                if (kr == KERN_SUCCESS || kr != kIOReturnNotReady) {
                    break;
                }
                usleep(5000);
            }
            if (kr != KERN_SUCCESS) {
                r = kAudioHardwareNotRunningError;
            } else {
                setHostClock();
                unsigned i;
                // The kernel builds and starts the graph after accepting Start; Running means the anchor is published.
                for (i = 0; i < 300 && ready() && !running(); i++) {
                    usleep(10000);
                }
                if (!running()) {
                    call(ZizhanAudioStopOutput);
                    r = kAudioHardwareNotRunningError;
                } else {
                    zizhan_audio_hal_sync_start(gControl, &gHalSync, mach_absolute_time(), gHostTicksPerFrame);
                    atomic_store(&gWriteMixCalls, 0u);
                    atomic_store(&gReadInCalls, 0u);
                    gInReadPos = 0;
                    gInAnchored = 0;
                    if (captureReady()) {
                        zizhan_audio_capture_notify_client(gCapture);
                    }
                }
            }
        }
    }
    if (!r) {
        gIoUsers++;
    }
    atomic_fetch_sub(&gStartIOInFlight, 1u);
    pthread_mutex_unlock(&gLock);
    syslog(r ? LOG_ERR : LOG_NOTICE, "ZizhanAudio HAL: StartIO result=%d client=%u users=%u", r, (unsigned)client, atomic_load(&gIoUsers));
    return r;
}
static OSStatus StopIO(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client) {
    (void)d; (void)client;
    if (o != kDevice) {
        return kAudioHardwareBadObjectError;
    }
    int became_idle = 0;
    pthread_mutex_lock(&gLock);
    if (gIoUsers && --gIoUsers == 0) {
        call(ZizhanAudioStopOutput);
        for (unsigned i = 0; i < 25 && running(); ++i) {
            usleep(5000);
        }
        became_idle = 1;
    }
    pthread_mutex_unlock(&gLock);
    syslog(LOG_NOTICE, "ZizhanAudio HAL: StopIO users=%u out_active=%u in_active=%u write_mix=%u read_in=%u",
           atomic_load(&gIoUsers), atomic_load(&gOutActive), atomic_load(&gInActive),
           atomic_load(&gWriteMixCalls), atomic_load(&gReadInCalls));
    if (became_idle && atomic_load(&gVdefGuardReady) && gVdefGuardQueue) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(150 * NSEC_PER_MSEC)),
                       gVdefGuardQueue, ^{
                           zizhan_hal_dump_and_guard("post_stopio");
                       });
    }
    return 0;
}
static OSStatus GetZeroTimeStamp(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client, Float64 *sampleTime, UInt64 *hostTime, UInt64 *seed) {
    (void)d; (void)o; (void)client;
    if (!ready()) {
        return kAudioHardwareNotRunningError;
    }
    // HAL queries this clock while discovering an idle device too. The
    // shared anchor is established when the physical service is published.
    uint64_t st_sample = 0ull, st_host = 0ull, st_seed = 0ull;
    zizhan_audio_hal_get_zero_timestamp(
        gControl, &gHalSync, mach_absolute_time(), gHostTicksPerFrame,
        &st_sample, &st_host, &st_seed);
    *sampleTime = (Float64)st_sample;
    *hostTime = st_host;
    *seed = st_seed;
    return 0;
}
static OSStatus WillDoIOOperation(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client, UInt32 op, Boolean *will, Boolean *inPlace) {
    (void)d; (void)o; (void)client;
    *will = (op == kAudioServerPlugInIOOperationWriteMix) ||
            (op == kAudioServerPlugInIOOperationReadInput && captureReady());
    *inPlace = true;
    return 0;
}
static OSStatus BeginIOOperation(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client, UInt32 op, UInt32 frames, const AudioServerPlugInIOCycleInfo *info) {
    (void)d; (void)o; (void)client; (void)op; (void)frames; (void)info; return 0;
}
/* Soft-knee +3.0 dB (1.4125x) presence boost with smooth Hermite saturation above |x| = 0.5:
 * quiet voice memos and dialogue get full +3 dB lift (combined with kMinVolumeDb=-26 dB -> +9.8 dB at 80%),
 * while 0 dBFS normalized music peaks compress smoothly into [-32767, +32767] without hard clipping. */
static inline int16_t toS16(Float32 v) {
    if (!isfinite(v) || v == 0.0f) return 0;
    const Float32 sign = v < 0.0f ? -1.0f : 1.0f;
    Float32 a = fabsf(v) * 1.4125375f;
    if (a > 0.65f) {
        const Float32 excess = a - 0.65f;
        a = 0.65f + 0.35f * (excess / (0.35f + excess));
    }
    if (a > 1.0f) a = 1.0f;
    const Float32 scaled = sign * a * 32767.0f;
    return (int16_t)(scaled > 32767.0f ? 32767 : scaled < -32768.0f ? -32768 : scaled);
}
static OSStatus DoIOOperation(AudioServerPlugInDriverRef d, AudioObjectID o, AudioObjectID stream, UInt32 client, UInt32 op, UInt32 frames,
                              const AudioServerPlugInIOCycleInfo *info, void *main, void *secondary) {
    (void)d; (void)o; (void)client; (void)secondary;
    if (!ready() || !main || !info) {
        return kAudioHardwareNotRunningError;
    }
    if (op == kAudioServerPlugInIOOperationWriteMix && stream == kOutStream) {
        if (!gOut) {
            return kAudioHardwareNotRunningError;
        }
        atomic_fetch_add(&gWriteMixCalls, 1u);
        const Float32 *src = main;
        const Float64 raw_sample_time = info->mOutputTime.mSampleTime;
        const uint64_t req_sample_time =
            (isfinite(raw_sample_time) && raw_sample_time > 0.0) ? (uint64_t)raw_sample_time : 0ull;
        uint64_t t = zizhan_audio_hal_reconcile_write_cursor(
            gControl, &gHalSync, req_sample_time, frames,
            mach_absolute_time(), gHostTicksPerFrame);
        const Float32 gain = gVolume;
        const Boolean active = atomic_load(&gOutActive) && (legacyThun() || !atomic_load(&gOutMuted));
        for (UInt32 i = 0; i < frames; ++i, ++t) {
            int16_t *dst = gOut + 2 * (t % ZIZHAN_AUDIO_RING_FRAMES);
            dst[0] = active ? toS16(src[2 * i] * gain) : 0;
            dst[1] = active ? toS16(src[2 * i + 1] * gain) : 0;
        }
        // Producer watermark: only after the samples are in the ring, and never backwards.
        uint64_t written = 0;
        if (zizhan_audio_written_stable(gControl, &written) && t > written) zizhan_audio_publish_written(gControl, t);
    } else if (op == kAudioServerPlugInIOOperationReadInput && stream == kInStream && captureReady()) {
        atomic_fetch_add(&gReadInCalls, 1u);
        const int active_in = (atomic_load(&gInActive) && (legacyThun() || !atomic_load(&gInMuted))) ? 1 : 0;
        if (!active_in) {
            memset(main, 0, (size_t)frames * sizeof(float));
        } else {
            uint64_t cap_w = 0;
            const uint64_t min_back = ((uint64_t)frames > 2u * ZIZHAN_AUDIO_PERIOD_FRAMES)
                                          ? (uint64_t)frames
                                          : (uint64_t)(2u * ZIZHAN_AUDIO_PERIOD_FRAMES);
            if (!gInAnchored && zizhan_audio_capture_written_stable(gCapture, &cap_w) && cap_w >= frames) {
                gInReadPos = (cap_w > min_back + frames) ? (cap_w - min_back) : (cap_w - frames);
                gInAnchored = 1;
            }
            if (!gInAnchored) {
                (void)zizhan_audio_capture_read_f32(gCapture, gIn, UINT64_MAX - frames, frames, 1, (float *)main);
            } else {
                if (zizhan_audio_capture_written_stable(gCapture, &cap_w)) {
                    if (gInReadPos + frames > cap_w) {
                        gInReadPos = (cap_w >= frames) ? (cap_w - frames) : 0;
                    } else if (cap_w > gInReadPos + ZIZHAN_AUDIO_RING_FRAMES / 2u) {
                        gInReadPos = (cap_w >= min_back) ? (cap_w - min_back) : 0;
                    }
                }
                (void)zizhan_audio_capture_read_f32(gCapture, gIn, gInReadPos, frames, 1, (float *)main);
                gInReadPos += frames;
            }
        }
    }

    return 0;
}
static OSStatus EndIOOperation(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client, UInt32 op, UInt32 frames, const AudioServerPlugInIOCycleInfo *info) {
    (void)d; (void)o; (void)client; (void)op; (void)frames; (void)info; return 0;
}

static AudioServerPlugInDriverInterface gInterface = {
    NULL, QueryInterface, AddRef, Release, Initialize, CreateDevice, DestroyDevice, AddDeviceClient, RemoveDeviceClient,
    PerformDeviceConfigurationChange, AbortDeviceConfigurationChange, HasProperty, IsPropertySettable, GetPropertyDataSize,
    GetPropertyData, SetPropertyData, StartIO, StopIO, GetZeroTimeStamp, WillDoIOOperation, BeginIOOperation, DoIOOperation, EndIOOperation};
static AudioServerPlugInDriverInterface *gInterfacePtr = &gInterface;

static HRESULT QueryInterface(void *self, REFIID uuid, LPVOID *out) {
    if (!out) return E_POINTER;
    *out = NULL;
    CFUUIDRef requested = CFUUIDCreateFromUUIDBytes(NULL, uuid);
    if (!requested) return E_NOINTERFACE;
    HRESULT r = E_NOINTERFACE;
    if (CFEqual(requested, IUnknownUUID) || CFEqual(requested, kAudioServerPlugInDriverInterfaceUUID)) {
        AddRef(self);
        *out = &gInterfacePtr;
        r = S_OK;
    }
    CFRelease(requested);
    return r;
}

__attribute__((visibility("default"))) void *ZizhanAudio_Create(CFAllocatorRef allocator, CFUUIDRef type) {
    (void)allocator;
    if (!type || !CFEqual(type, kAudioServerPlugInTypeUUID)) return NULL;
    syslog(LOG_NOTICE,"ZizhanAudio HAL: AudioServerPlugIn factory accepted");
    /* A supported AudioServerPlugIn type has a stable IUnknown interface.
     * Hardware readiness governs DeviceList, independently of factory load.
     * This bundle must be installed as .driver, never as a legacy AHP plugin. */
    if (!gHostTicksPerFrame) {
        mach_timebase_info_data_t tb;
        mach_timebase_info(&tb);
        gHostTicksPerFrame = 1e9 / kRate * tb.denom / tb.numer;
    }
    return &gInterfacePtr;
}
