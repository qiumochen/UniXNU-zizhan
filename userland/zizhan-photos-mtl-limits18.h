/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef ZIZHAN_PHOTOS_MTL_LIMITS18_H
#define ZIZHAN_PHOTOS_MTL_LIMITS18_H

/* 22H374 (iPadOS 18.7.10) Photos.app / Tungsten PXGMetalTextureConverter MTLDevice limits guard.
 *
 * Root cause of DU-08 (Photos.app SIGABRT at 0x1b640891c / unslid 0x1a833491c in PhotosUICore
 * __190-[PXGTextureManager _lookupLock_requestTexturesForSpritesInRange:...]_block_invoke_2 + 0x58):
 *   1. PongMetal dynamically registers class "NativeBridgeMetalDevice" as a subclass of "_MTLDevice"
 *      on first MTLCreateSystemDefaultDevice() (NativeBridgeMetalFrontend.mm:1931), overrides
 *      -initLimits as an empty no-op, and inherits -[_MTLDevice limits] (0x182472fb0: self + 0x8),
 *      leaving all texture limit fields zero.
 *   2. Earlier class scanning required BOTH -limits and -newTextureWithDescriptor: on the same class.
 *      Abstract base "_MTLDevice" implements -limits without -newTextureWithDescriptor:, while
 *      "NativeBridgeMetalDevice" does not exist yet when Tungsten loads at process start. The scanner
 *      therefore matched unused "MTLToolsDevice" and latched photos_mtl_limits_guard_installed=true,
 *      so -[_MTLDevice limits] was never hooked, _PXGMaxTextureSize stayed 0x0, _transparentTexture
 *      stayed nil, and PXGTextureManager passed nil to -[__NSSetM addObject:].
 *
 * Verified 22H374 Metal.framework -[_MTLDevice initLimits] (0x18242f638..0x18242f658) offsets
 * relative to the pointer returned by -[_MTLDevice limits] (self + 0x8):
 *   +0x80: maxTextureWidth1D       = 16384
 *   +0x84: maxTextureWidth2D       = 16384
 *   +0x88: maxTextureHeight2D      = 16384
 *   +0x8c: maxTextureWidth3D       = 2048
 *   +0x90: maxTextureHeight3D      = 2048
 *   +0x94: maxTextureDepth3D       = 2048
 *   +0x98: maxTextureDimensionCube = 16384
 *   +0x9c: maxTextureLayers        = 2048
 */

#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define ZIZHAN_MTL_LIMITS_COPY_BYTES      512u
#define ZIZHAN_MTL_LIMITS_CACHE_SLOTS     16u
#define ZIZHAN_MTL_LIMITS_MAX_HOOKS       8u

#define ZIZHAN_MTL_LIM_OFF_TEX_W1D        0x80u
#define ZIZHAN_MTL_LIM_OFF_TEX_W2D        0x84u
#define ZIZHAN_MTL_LIM_OFF_TEX_H2D        0x88u
#define ZIZHAN_MTL_LIM_OFF_TEX_W3D        0x8cu
#define ZIZHAN_MTL_LIM_OFF_TEX_H3D        0x90u
#define ZIZHAN_MTL_LIM_OFF_TEX_D3D        0x94u
#define ZIZHAN_MTL_LIM_OFF_TEX_CUBE       0x98u
#define ZIZHAN_MTL_LIM_OFF_TEX_LAYERS     0x9cu

#define ZIZHAN_MTL_LIM_DEFAULT_2D         16384u
#define ZIZHAN_MTL_LIM_DEFAULT_3D         2048u

typedef struct {
    uint32_t offset;
    uint32_t fallback_value;
} ZizhanMtlLimitField;

static const ZizhanMtlLimitField kZizhanMtlTextureLimitFields[8] = {
    { ZIZHAN_MTL_LIM_OFF_TEX_W1D,    ZIZHAN_MTL_LIM_DEFAULT_2D },
    { ZIZHAN_MTL_LIM_OFF_TEX_W2D,    ZIZHAN_MTL_LIM_DEFAULT_2D },
    { ZIZHAN_MTL_LIM_OFF_TEX_H2D,    ZIZHAN_MTL_LIM_DEFAULT_2D },
    { ZIZHAN_MTL_LIM_OFF_TEX_W3D,    ZIZHAN_MTL_LIM_DEFAULT_3D },
    { ZIZHAN_MTL_LIM_OFF_TEX_H3D,    ZIZHAN_MTL_LIM_DEFAULT_3D },
    { ZIZHAN_MTL_LIM_OFF_TEX_D3D,    ZIZHAN_MTL_LIM_DEFAULT_3D },
    { ZIZHAN_MTL_LIM_OFF_TEX_CUBE,   ZIZHAN_MTL_LIM_DEFAULT_2D },
    { ZIZHAN_MTL_LIM_OFF_TEX_LAYERS, ZIZHAN_MTL_LIM_DEFAULT_3D },
};

static inline uint32_t zizhan_mtl_lim_read_u32(const void *base, uint32_t off)
{
    uint32_t v = 0u;
    memcpy(&v, (const uint8_t *)base + off, sizeof(v));
    return v;
}

static inline void zizhan_mtl_lim_write_u32(void *base, uint32_t off, uint32_t v)
{
    memcpy((uint8_t *)base + off, &v, sizeof(v));
}

static inline bool zizhan_mtl_limits_needs_patch(const void *lim)
{
    if (!lim) {
        return false;
    }
    for (size_t i = 0u; i < sizeof(kZizhanMtlTextureLimitFields) / sizeof(kZizhanMtlTextureLimitFields[0]); ++i) {
        if (zizhan_mtl_lim_read_u32(lim, kZizhanMtlTextureLimitFields[i].offset) == 0u) {
            return true;
        }
    }
    return false;
}

static inline void zizhan_mtl_limits_apply_defaults(uint8_t dst[ZIZHAN_MTL_LIMITS_COPY_BYTES], const void *src)
{
    memcpy(dst, src, ZIZHAN_MTL_LIMITS_COPY_BYTES);
    for (size_t i = 0u; i < sizeof(kZizhanMtlTextureLimitFields) / sizeof(kZizhanMtlTextureLimitFields[0]); ++i) {
        const uint32_t off = kZizhanMtlTextureLimitFields[i].offset;
        if (zizhan_mtl_lim_read_u32(dst, off) == 0u) {
            zizhan_mtl_lim_write_u32(dst, off, kZizhanMtlTextureLimitFields[i].fallback_value);
        }
    }
}

typedef struct {
    const void *src;
    uint8_t buf[ZIZHAN_MTL_LIMITS_COPY_BYTES] __attribute__((aligned(16)));
} ZizhanMtlLimitsCacheEntry;

static ZizhanMtlLimitsCacheEntry g_zizhan_mtl_lim_cache[ZIZHAN_MTL_LIMITS_CACHE_SLOTS];
static uint32_t g_zizhan_mtl_lim_cache_count;
static bool g_zizhan_mtl_lim_logged;
static pthread_mutex_t g_zizhan_mtl_lim_lock = PTHREAD_MUTEX_INITIALIZER;

/* Thread-safe, write-once cached resolver: published cache slots are never mutated again,
 * eliminating data races across concurrent PXGTextureManager worker queues while never writing
 * into potentially read-only __DATA_CONST backing structs. */
static inline const void *zizhan_photos_mtl_limits_resolve(const void *lim, bool log_stderr)
{
    if (!lim) {
        return NULL;
    }
    const uint32_t ready = __atomic_load_n(&g_zizhan_mtl_lim_cache_count, __ATOMIC_ACQUIRE);
    for (uint32_t i = 0u; i < ready; ++i) {
        if (g_zizhan_mtl_lim_cache[i].src == lim) {
            return g_zizhan_mtl_lim_cache[i].buf;
        }
    }
    if (!zizhan_mtl_limits_needs_patch(lim)) {
        return lim;
    }

    const void *result = lim;
    pthread_mutex_lock(&g_zizhan_mtl_lim_lock);
    const uint32_t count = __atomic_load_n(&g_zizhan_mtl_lim_cache_count, __ATOMIC_RELAXED);
    bool found = false;
    for (uint32_t i = 0u; i < count; ++i) {
        if (g_zizhan_mtl_lim_cache[i].src == lim) {
            result = g_zizhan_mtl_lim_cache[i].buf;
            found = true;
            break;
        }
    }
    if (!found && count < ZIZHAN_MTL_LIMITS_CACHE_SLOTS) {
        ZizhanMtlLimitsCacheEntry *slot = &g_zizhan_mtl_lim_cache[count];
        zizhan_mtl_limits_apply_defaults(slot->buf, lim);
        slot->src = lim;
        __atomic_store_n(&g_zizhan_mtl_lim_cache_count, count + 1u, __ATOMIC_RELEASE);
        result = slot->buf;
        if (log_stderr && !g_zizhan_mtl_lim_logged) {
            g_zizhan_mtl_lim_logged = true;
            fprintf(stderr,
                "Pong UI18: MTLDevice limits patched maxTex2D=%ux%u maxTex3D=%u cube=%u\n",
                (unsigned)zizhan_mtl_lim_read_u32(slot->buf, ZIZHAN_MTL_LIM_OFF_TEX_W2D),
                (unsigned)zizhan_mtl_lim_read_u32(slot->buf, ZIZHAN_MTL_LIM_OFF_TEX_H2D),
                (unsigned)zizhan_mtl_lim_read_u32(slot->buf, ZIZHAN_MTL_LIM_OFF_TEX_W3D),
                (unsigned)zizhan_mtl_lim_read_u32(slot->buf, ZIZHAN_MTL_LIM_OFF_TEX_CUBE));
        }
    } else if (!found && count > 0u) {
        result = g_zizhan_mtl_lim_cache[0].buf;
    }
    pthread_mutex_unlock(&g_zizhan_mtl_lim_lock);
    return result;
}

#if defined(__APPLE__)
#include <dlfcn.h>
#include <objc/message.h>
#include <objc/runtime.h>

typedef const void *(*ZizhanMtlLimitsFn)(id, SEL);

typedef struct {
    Method method;
    Class cls;
    ZizhanMtlLimitsFn orig_imp;
} ZizhanMtlLimitsHookSlot;

static inline bool zizhan_mtl_imp_in_table(IMP imp, const IMP *table, size_t count)
{
    for (size_t i = 0u; i < count; ++i) {
        if (table[i] == imp) {
            return true;
        }
    }
    return false;
}

#define ZIZHAN_MTL_DEFINE_SLOT_TRAMPOLINES(ret_t, prefix, dispatch_fn) \
    static ret_t prefix##_slot0(id self, SEL _cmd) { return dispatch_fn(0u, self, _cmd); } \
    static ret_t prefix##_slot1(id self, SEL _cmd) { return dispatch_fn(1u, self, _cmd); } \
    static ret_t prefix##_slot2(id self, SEL _cmd) { return dispatch_fn(2u, self, _cmd); } \
    static ret_t prefix##_slot3(id self, SEL _cmd) { return dispatch_fn(3u, self, _cmd); } \
    static ret_t prefix##_slot4(id self, SEL _cmd) { return dispatch_fn(4u, self, _cmd); } \
    static ret_t prefix##_slot5(id self, SEL _cmd) { return dispatch_fn(5u, self, _cmd); } \
    static ret_t prefix##_slot6(id self, SEL _cmd) { return dispatch_fn(6u, self, _cmd); } \
    static ret_t prefix##_slot7(id self, SEL _cmd) { return dispatch_fn(7u, self, _cmd); } \
    static const IMP prefix##_table[8] = { \
        (IMP)prefix##_slot0, (IMP)prefix##_slot1, (IMP)prefix##_slot2, (IMP)prefix##_slot3, \
        (IMP)prefix##_slot4, (IMP)prefix##_slot5, (IMP)prefix##_slot6, (IMP)prefix##_slot7, \
    }

static ZizhanMtlLimitsHookSlot g_zizhan_mtl_lim_hooks[ZIZHAN_MTL_LIMITS_MAX_HOOKS];
static uint32_t g_zizhan_mtl_lim_hook_count;
static pthread_mutex_t g_zizhan_mtl_hook_lock = PTHREAD_MUTEX_INITIALIZER;

static const void *zizhan_photos_mtl_device_limits_dispatch(uint32_t slot, id self, SEL _cmd)
{
    ZizhanMtlLimitsFn orig = NULL;
    if (slot < __atomic_load_n(&g_zizhan_mtl_lim_hook_count, __ATOMIC_ACQUIRE)) {
        orig = g_zizhan_mtl_lim_hooks[slot].orig_imp;
    }
    const void *lim = orig ? orig(self, _cmd) : NULL;
    return zizhan_photos_mtl_limits_resolve(lim, true);
}
ZIZHAN_MTL_DEFINE_SLOT_TRAMPOLINES(const void *, zizhan_photos_mtl_device_limits_imp, zizhan_photos_mtl_device_limits_dispatch);

static inline const void *zizhan_photos_mtl_device_limits_imp(id self, SEL _cmd)
{
    ZizhanMtlLimitsFn orig = NULL;
    if (self) {
        Method cur_m = class_getInstanceMethod(object_getClass(self), _cmd);
        const uint32_t n = __atomic_load_n(&g_zizhan_mtl_lim_hook_count, __ATOMIC_ACQUIRE);
        for (uint32_t i = 0u; i < n; ++i) {
            if (g_zizhan_mtl_lim_hooks[i].method == cur_m) {
                orig = g_zizhan_mtl_lim_hooks[i].orig_imp;
                break;
            }
        }
        if (!orig) {
            Class c = object_getClass(self);
            while (c && !orig) {
                for (uint32_t i = 0u; i < n; ++i) {
                    if (g_zizhan_mtl_lim_hooks[i].cls == c) {
                        orig = g_zizhan_mtl_lim_hooks[i].orig_imp;
                        break;
                    }
                }
                c = class_getSuperclass(c);
            }
        }
    }
    const void *lim = orig ? orig(self, _cmd) : NULL;
    return zizhan_photos_mtl_limits_resolve(lim, true);
}

/* Hooks -limits on a specific class without requiring -newTextureWithDescriptor: (critical for
 * abstract base _MTLDevice, which NativeBridgeMetalDevice inherits -limits from). Uses per-slot
 * trampolines so a hooked subclass invoking [super limits] dispatches directly to the superclass
 * slot's orig_imp instead of re-entering the subclass hook in infinite recursion. */
static inline bool zizhan_photos_hook_mtl_limits_class(Class cls, bool log_stderr)
{
    if (!cls) {
        return false;
    }
    SEL sLim = sel_registerName("limits");
    Method mLim = class_getInstanceMethod(cls, sLim);
    if (!mLim) {
        return false;
    }

    bool installed = false;
    pthread_mutex_lock(&g_zizhan_mtl_hook_lock);
    const uint32_t n = __atomic_load_n(&g_zizhan_mtl_lim_hook_count, __ATOMIC_RELAXED);
    IMP cur = method_getImplementation(mLim);
    bool already = zizhan_mtl_imp_in_table(cur, zizhan_photos_mtl_device_limits_imp_table, ZIZHAN_MTL_LIMITS_MAX_HOOKS);
    for (uint32_t i = 0u; i < n; ++i) {
        if (g_zizhan_mtl_lim_hooks[i].method == mLim) {
            already = true;
            break;
        }
    }
    if (already) {
        installed = true;
    } else if (n < ZIZHAN_MTL_LIMITS_MAX_HOOKS) {
        /* DU-259: Publish orig_imp and increment hook count BEFORE swapping the ObjC Method IMP so
         * concurrent callers entering the slot trampoline can never observe a NULL orig_imp window. */
        ZizhanMtlLimitsFn prev = (ZizhanMtlLimitsFn)cur;
        g_zizhan_mtl_lim_hooks[n].method = mLim;
        g_zizhan_mtl_lim_hooks[n].cls = cls;
        g_zizhan_mtl_lim_hooks[n].orig_imp = prev;
        __atomic_store_n(&g_zizhan_mtl_lim_hook_count, n + 1u, __ATOMIC_RELEASE);
        (void)method_setImplementation(mLim, zizhan_photos_mtl_device_limits_imp_table[n]);
        installed = true;
        if (log_stderr) {
            fprintf(stderr,
                "Pong UI18: Photos MTLDevice limits guard installed on %s (slot=%u)\n",
                class_getName(cls), (unsigned)n);
        }
    }
    pthread_mutex_unlock(&g_zizhan_mtl_hook_lock);
    return installed;
}

static inline uint32_t zizhan_photos_patch_mtl_limits_names(
    const char *const *names, size_t name_count, bool log_stderr)
{
    uint32_t hits = 0u;
    for (size_t i = 0u; i < name_count; ++i) {
        if (!names[i]) {
            continue;
        }
        Class c = objc_lookUpClass(names[i]);
        if (c && zizhan_photos_hook_mtl_limits_class(c, log_stderr)) {
            ++hits;
        }
    }
    return hits;
}

static inline void zizhan_photos_patch_mtl_limits_default(bool log_stderr)
{
    static const char *const kMtlDeviceClasses[] = {
        "_MTLDevice",
        "NativeBridgeMetalDevice",
        "NBDevice",
        "NBMTLDevice",
        "AGXDevice",
        "MTLToolsDevice",
    };
    (void)zizhan_photos_patch_mtl_limits_names(
        kMtlDeviceClasses,
        sizeof(kMtlDeviceClasses) / sizeof(kMtlDeviceClasses[0]),
        log_stderr);
}

/* DU-121: Photos.app OneUp full-screen viewer triggers VisionKitCore / MediaAnalysis background
 * image analysis ~3-5 s after opening a full-screen photo, which invokes
 * -[MPSCNNPoolingMax initWithDevice:] -> MPSDevice::GetMPSDevice(NativeBridgeMetalDevice) == NULL
 * -> MPSKernel.mm:60 SIGABRT on non-Apple Turnip/Vulkan Metal devices.
 *
 * Gracefully disable background Visual Look Up / Live Text / Subject Lifting inside Photos.app via
 * Apple's own capability class methods (returning NO / 0) so full-screen browsing, zoom, favorites,
 * editing and deletion stay 100% crash-free. Opt-out: zizhan_photos_vk_guard=0. */
typedef struct {
    const char *class_name;
    const char *selector_name;
    bool returns_u64;
} ZizhanPhotosVkGuardSpec;

static pthread_mutex_t g_zizhan_vk_guard_lock = PTHREAD_MUTEX_INITIALIZER;

static signed char zizhan_photos_vk_return_no(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 0;
}

static signed char zizhan_photos_vk_can_perform_no(id self, SEL _cmd, signed char enabled, id a, id b)
{
    (void)self;
    (void)_cmd;
    (void)enabled;
    (void)a;
    (void)b;
    return 0;
}

static uint64_t zizhan_photos_vk_return_zero_u64(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 0u;
}

static id zizhan_photos_vk_return_empty_index_set(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    Class cls = objc_lookUpClass("NSIndexSet");
    if (!cls) {
        return nil;
    }
    return ((id (*)(id, SEL))objc_msgSend)((id)cls, sel_registerName("indexSet"));
}

static inline uint32_t zizhan_photos_patch_vk_mps_guard_specs(
    const ZizhanPhotosVkGuardSpec *specs, size_t spec_count, bool log_stderr)
{
    if (!specs || spec_count == 0u) {
        return 0u;
    }
    uint32_t installed = 0u;
    pthread_mutex_lock(&g_zizhan_vk_guard_lock);
    for (size_t i = 0u; i < spec_count; ++i) {
        if (!specs[i].class_name || !specs[i].selector_name) {
            continue;
        }
        Class cls = objc_lookUpClass(specs[i].class_name);
        if (!cls) {
            continue;
        }
        Class meta = object_getClass((id)cls);
        if (!meta) {
            continue;
        }
        SEL sel = sel_registerName(specs[i].selector_name);
        Method m = class_getClassMethod(cls, sel);
        if (!m) {
            continue;
        }
        const char *enc = method_getTypeEncoding(m);
        IMP target = NULL;
        if (enc && enc[0] == '@') {
            target = (IMP)zizhan_photos_vk_return_empty_index_set;
        } else if (specs[i].returns_u64) {
            target = (IMP)zizhan_photos_vk_return_zero_u64;
        } else if (strchr(specs[i].selector_name, ':') != NULL) {
            target = (IMP)zizhan_photos_vk_can_perform_no;
        } else {
            target = (IMP)zizhan_photos_vk_return_no;
        }
        if (method_getImplementation(m) == target) {
            ++installed;
            continue;
        }
        /* Use class_replaceMethod on the target class's metaclass so inherited superclass
         * class methods (such as +[VNRequest supportedRevisions]) are never overwritten globally. */
        (void)class_replaceMethod(meta, sel, target, enc ? enc : "@16@0:8");
        ++installed;
        if (log_stderr) {
            fprintf(stderr,
                "Pong UI18: Photos VisionKit/MPS guard installed on +[%s %s]\n",
                specs[i].class_name, specs[i].selector_name);
        }
    }
    pthread_mutex_unlock(&g_zizhan_vk_guard_lock);
    return installed;
}

static inline uint32_t zizhan_photos_patch_vk_mps_guard_default(bool log_stderr)
{
    static const ZizhanPhotosVkGuardSpec kVkSpecs[] = {
        { "VKCImageAnalyzer", "deviceSupportsImageAnalysis", false },
        { "VKCImageAnalyzer", "supportedAnalysisTypes", true },
        { "VKCRemoveBackgroundRequestHandler", "isSupported", false },
        { "PUOneUpVisualImageAnalyzingController",
          "canPerformAnalysisWithEnabled:browsingViewModel:assetViewModel:", false },
        { "VNGenerateForegroundInstanceMaskRequest", "supportedRevisions", false },
    };
    return zizhan_photos_patch_vk_mps_guard_specs(
        kVkSpecs, sizeof(kVkSpecs) / sizeof(kVkSpecs[0]), log_stderr);
}

/* DU-413: Runtime fallback for -[_MTLDevice architecture] so any process injected with
 * libpong-ui18.dylib never receives nil from device.architecture even on older Metal plugin builds. */
typedef id (*ZizhanMtlArchFn)(id, SEL);

typedef struct {
    Method method;
    Class cls;
    ZizhanMtlArchFn orig_imp;
} ZizhanMtlArchHookSlot;

#define ZIZHAN_MTL_ARCH_MAX_HOOKS 8u

static pthread_mutex_t g_zizhan_mtl_arch_lock = PTHREAD_MUTEX_INITIALIZER;
static ZizhanMtlArchHookSlot g_zizhan_mtl_arch_hooks[ZIZHAN_MTL_ARCH_MAX_HOOKS];
static uint32_t g_zizhan_mtl_arch_hook_count = 0u;
static id g_zizhan_mtl_fallback_arch = nil;
static bool g_zizhan_mtl_fallback_arch_init = false;

static inline id zizhan_mtl_create_fallback_architecture(void)
{
    pthread_mutex_lock(&g_zizhan_mtl_arch_lock);
    if (!g_zizhan_mtl_fallback_arch_init) {
        g_zizhan_mtl_fallback_arch_init = true;
        Class archCls = objc_lookUpClass("MTLArchitecture");
        if (archCls) {
            id obj = ((id (*)(id, SEL))objc_msgSend)((id)archCls, sel_registerName("alloc"));
            SEL sRev = sel_registerName("initWithCPUType:cpuSubtype:revision:");
            SEL sBase = sel_registerName("initWithCPUType:cpuSubtype:");
            SEL sResp = sel_registerName("respondsToSelector:");
            if (obj && ((signed char (*)(id, SEL, SEL))objc_msgSend)(obj, sResp, sRev)) {
                Class nsStr = objc_lookUpClass("NSString");
                id rev = nsStr
                    ? ((id (*)(id, SEL, const char *))objc_msgSend)(
                        (id)nsStr, sel_registerName("stringWithUTF8String:"), "A0")
                    : nil;
                g_zizhan_mtl_fallback_arch = ((id (*)(id, SEL, int32_t, int32_t, id))objc_msgSend)(
                    obj, sRev, (int32_t)0x1000013, (int32_t)0x51, rev);
            } else if (obj && ((signed char (*)(id, SEL, SEL))objc_msgSend)(obj, sResp, sBase)) {
                g_zizhan_mtl_fallback_arch = ((id (*)(id, SEL, int32_t, int32_t))objc_msgSend)(
                    obj, sBase, (int32_t)0x1000013, (int32_t)0x51);
            } else if (obj) {
                ((void (*)(id, SEL))objc_msgSend)(obj, sel_registerName("release"));
            }
        }
    }
    id res = g_zizhan_mtl_fallback_arch;
    pthread_mutex_unlock(&g_zizhan_mtl_arch_lock);
    return res;
}

static inline bool zizhan_mtl_arch_is_valid(id arch)
{
    if (!arch) {
        return false;
    }
    SEL sResp = sel_registerName("respondsToSelector:");
    SEL sName = sel_registerName("name");
    if (!((signed char (*)(id, SEL, SEL))objc_msgSend)(arch, sResp, sName)) {
        /* Preserve synthetic/mock objects that do not implement -name */
        return true;
    }
    id nm = ((id (*)(id, SEL))objc_msgSend)(arch, sName);
    if (!nm) {
        return false;
    }
    SEL sUtf8 = sel_registerName("UTF8String");
    if (((signed char (*)(id, SEL, SEL))objc_msgSend)(nm, sResp, sUtf8)) {
        const char *cs = ((const char *(*)(id, SEL))objc_msgSend)(nm, sUtf8);
        if (!cs || cs[0] == '\0' || strcmp(cs, "Unknown") == 0) {
            return false;
        }
    }
    return true;
}

static id zizhan_mtl_device_architecture_dispatch(uint32_t slot, id self, SEL _cmd)
{
    ZizhanMtlArchFn orig = NULL;
    if (slot < __atomic_load_n(&g_zizhan_mtl_arch_hook_count, __ATOMIC_ACQUIRE)) {
        orig = g_zizhan_mtl_arch_hooks[slot].orig_imp;
    }
    id cur = orig ? orig(self, _cmd) : nil;
    if (zizhan_mtl_arch_is_valid(cur)) {
        return cur;
    }
    id fb = zizhan_mtl_create_fallback_architecture();
    return fb ? fb : cur;
}
ZIZHAN_MTL_DEFINE_SLOT_TRAMPOLINES(id, zizhan_mtl_device_architecture_imp, zizhan_mtl_device_architecture_dispatch);

static inline bool zizhan_mtl_hook_architecture_class(Class cls, bool log_stderr)
{
    if (!cls) {
        return false;
    }
    SEL sArch = sel_registerName("architecture");
    Method mArch = class_getInstanceMethod(cls, sArch);
    if (!mArch) {
        return false;
    }
    bool installed = false;
    pthread_mutex_lock(&g_zizhan_mtl_arch_lock);
    const uint32_t n = __atomic_load_n(&g_zizhan_mtl_arch_hook_count, __ATOMIC_RELAXED);
    IMP cur = method_getImplementation(mArch);
    bool already = zizhan_mtl_imp_in_table(cur, zizhan_mtl_device_architecture_imp_table, ZIZHAN_MTL_ARCH_MAX_HOOKS);
    for (uint32_t i = 0u; i < n; ++i) {
        if (g_zizhan_mtl_arch_hooks[i].method == mArch) {
            already = true;
            break;
        }
    }
    if (already) {
        installed = true;
    } else if (n < ZIZHAN_MTL_ARCH_MAX_HOOKS) {
        ZizhanMtlArchFn prev = (ZizhanMtlArchFn)cur;
        g_zizhan_mtl_arch_hooks[n].method = mArch;
        g_zizhan_mtl_arch_hooks[n].cls = cls;
        g_zizhan_mtl_arch_hooks[n].orig_imp = prev;
        __atomic_store_n(&g_zizhan_mtl_arch_hook_count, n + 1u, __ATOMIC_RELEASE);
        (void)method_setImplementation(mArch, zizhan_mtl_device_architecture_imp_table[n]);
        installed = true;
        if (log_stderr) {
            fprintf(stderr, "Pong UI18: MTLDevice architecture guard installed on %s (slot=%u)\n",
                class_getName(cls), (unsigned)n);
        }
    }
    pthread_mutex_unlock(&g_zizhan_mtl_arch_lock);
    return installed;
}

static inline uint32_t zizhan_mtl_patch_architecture_names(
    const char *const *names, size_t name_count, bool log_stderr)
{
    uint32_t hits = 0u;
    for (size_t i = 0u; i < name_count; ++i) {
        if (!names[i]) {
            continue;
        }
        Class c = objc_lookUpClass(names[i]);
        if (c && zizhan_mtl_hook_architecture_class(c, log_stderr)) {
            ++hits;
        }
    }
    return hits;
}

static inline void zizhan_mtl_patch_architecture_default(bool log_stderr)
{
    static const char *const kMtlArchClasses[] = {
        "_MTLDevice",
        "NativeBridgeMetalDevice",
        "NBDevice",
        "NBMTLDevice",
    };
    (void)zizhan_mtl_patch_architecture_names(
        kMtlArchClasses,
        sizeof(kMtlArchClasses) / sizeof(kMtlArchClasses[0]),
        log_stderr);
}

/* DU-433: Runtime fallback for -[_MTLDevice recommendedMaxWorkingSetSize] when
 * PongMetal's empty -initLimits leaves it 0 (prevents Metal/CoreML/emulator
 * cache-budget divide-by-zero or unbounded allocations hitting GPU window OOM). */
typedef uint64_t (*ZizhanMtlWorkSetFn)(id, SEL);

typedef struct {
    Method method;
    Class cls;
    ZizhanMtlWorkSetFn orig_imp;
} ZizhanMtlWorkSetHookSlot;

static ZizhanMtlWorkSetHookSlot g_zizhan_mtl_ws_hooks[ZIZHAN_MTL_ARCH_MAX_HOOKS];
static uint32_t g_zizhan_mtl_ws_hook_count;
static pthread_mutex_t g_zizhan_mtl_ws_lock = PTHREAD_MUTEX_INITIALIZER;

static uint64_t zizhan_mtl_device_workset_added_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 256ull << 20;
}

static uint64_t zizhan_mtl_device_workset_dispatch(uint32_t slot, id self, SEL _cmd)
{
    ZizhanMtlWorkSetFn orig = NULL;
    if (slot < __atomic_load_n(&g_zizhan_mtl_ws_hook_count, __ATOMIC_ACQUIRE)) {
        orig = g_zizhan_mtl_ws_hooks[slot].orig_imp;
    }
    uint64_t raw = orig ? orig(self, _cmd) : 0ull;
    if (raw >= (64ull << 20)) {
        return raw;
    }
    return 256ull << 20;
}
ZIZHAN_MTL_DEFINE_SLOT_TRAMPOLINES(uint64_t, zizhan_mtl_device_workset_imp, zizhan_mtl_device_workset_dispatch);

static inline bool zizhan_mtl_hook_workset_class(Class cls, bool log_stderr)
{
    if (!cls) {
        return false;
    }
    SEL sWs = sel_registerName("recommendedMaxWorkingSetSize");
    bool installed = false;
    pthread_mutex_lock(&g_zizhan_mtl_ws_lock);
    Method mWs = class_getInstanceMethod(cls, sWs);
    if (!mWs) {
        /* DU-566: On iPadOS 18, _MTLDevice does not implement -recommendedMaxWorkingSetSize
         * (unlike macOS); install it directly via class_addMethod so NativeBridgeMetalDevice
         * inherits the 256 MiB working-set budget globally (6/6 gfxprobe PASS). */
        if (class_addMethod(cls, sWs, (IMP)zizhan_mtl_device_workset_added_imp, "Q@:")) {
            installed = true;
            if (log_stderr) {
                fprintf(stderr, "Pong UI18: MTLDevice workingSet method added on %s\n", class_getName(cls));
            }
        }
        pthread_mutex_unlock(&g_zizhan_mtl_ws_lock);
        return installed;
    }
    const uint32_t n = __atomic_load_n(&g_zizhan_mtl_ws_hook_count, __ATOMIC_RELAXED);
    IMP cur = method_getImplementation(mWs);
    bool already = (cur == (IMP)zizhan_mtl_device_workset_added_imp) ||
        zizhan_mtl_imp_in_table(cur, zizhan_mtl_device_workset_imp_table, ZIZHAN_MTL_ARCH_MAX_HOOKS);
    for (uint32_t i = 0u; i < n; ++i) {
        if (g_zizhan_mtl_ws_hooks[i].method == mWs) {
            already = true;
            break;
        }
    }
    if (already) {
        installed = true;
    } else if (n < ZIZHAN_MTL_ARCH_MAX_HOOKS) {
        ZizhanMtlWorkSetFn prev = (ZizhanMtlWorkSetFn)cur;
        g_zizhan_mtl_ws_hooks[n].method = mWs;
        g_zizhan_mtl_ws_hooks[n].cls = cls;
        g_zizhan_mtl_ws_hooks[n].orig_imp = prev;
        __atomic_store_n(&g_zizhan_mtl_ws_hook_count, n + 1u, __ATOMIC_RELEASE);
        (void)method_setImplementation(mWs, zizhan_mtl_device_workset_imp_table[n]);
        installed = true;
        if (log_stderr) {
            fprintf(stderr, "Pong UI18: MTLDevice workingSet guard installed on %s (slot=%u)\n",
                class_getName(cls), (unsigned)n);
        }
    }
    pthread_mutex_unlock(&g_zizhan_mtl_ws_lock);
    return installed;
}

static inline void zizhan_mtl_patch_workset_default(bool log_stderr)
{
    static const char *const kMtlWsClasses[] = {
        "_MTLDevice",
        "NativeBridgeMetalDevice",
        "NBDevice",
        "NBMTLDevice",
    };
    for (size_t i = 0u; i < sizeof(kMtlWsClasses) / sizeof(kMtlWsClasses[0]); ++i) {
        Class c = objc_lookUpClass(kMtlWsClasses[i]);
        if (c) {
            (void)zizhan_mtl_hook_workset_class(c, log_stderr);
        }
    }
}

/* DU-480: Runtime fallback for -[_MTLDevice maxBufferLength] (>=16 MiB floor -> 256 MiB)
 * and -[_MTLDevice hasUnifiedMemory] (YES on Adreno 730 UMA) so Metal/CoreML/emulators
 * never allocate 0-byte staging slabs or assume discrete VRAM transfers. */
typedef uint64_t (*ZizhanMtlMaxBufFn)(id, SEL);
typedef signed char (*ZizhanMtlUmaFn)(id, SEL);

typedef struct {
    Method method;
    Class cls;
    ZizhanMtlMaxBufFn orig_imp;
} ZizhanMtlMaxBufHookSlot;

static ZizhanMtlMaxBufHookSlot g_zizhan_mtl_mb_hooks[ZIZHAN_MTL_ARCH_MAX_HOOKS];
static uint32_t g_zizhan_mtl_mb_hook_count;
static pthread_mutex_t g_zizhan_mtl_mb_lock = PTHREAD_MUTEX_INITIALIZER;

static uint64_t zizhan_mtl_device_max_buffer_dispatch(uint32_t slot, id self, SEL _cmd)
{
    ZizhanMtlMaxBufFn orig = NULL;
    if (slot < __atomic_load_n(&g_zizhan_mtl_mb_hook_count, __ATOMIC_ACQUIRE)) {
        orig = g_zizhan_mtl_mb_hooks[slot].orig_imp;
    }
    uint64_t raw = orig ? orig(self, _cmd) : 0ull;
    return (raw >= (16ull << 20)) ? raw : (256ull << 20);
}
ZIZHAN_MTL_DEFINE_SLOT_TRAMPOLINES(uint64_t, zizhan_mtl_device_max_buffer_imp, zizhan_mtl_device_max_buffer_dispatch);

static signed char zizhan_mtl_device_has_uma_yes(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 1;
}

/* DU-511: Runtime floor for -[_MTLDevice maxThreadgroupMemoryLength] (Adreno 730 Vulkan
 * maxComputeSharedMemorySize = 32 KiB; prevents divide-by-zero / compute-kernel rejection). */
static pthread_mutex_t g_zizhan_mtl_tg_lock = PTHREAD_MUTEX_INITIALIZER;
static ZizhanMtlMaxBufHookSlot g_zizhan_mtl_tg_hooks[ZIZHAN_MTL_ARCH_MAX_HOOKS];
static uint32_t g_zizhan_mtl_tg_hook_count = 0u;

static uint64_t zizhan_mtl_device_max_tg_mem_dispatch(uint32_t slot, id self, SEL _cmd)
{
    ZizhanMtlMaxBufFn orig = NULL;
    if (slot < __atomic_load_n(&g_zizhan_mtl_tg_hook_count, __ATOMIC_ACQUIRE)) {
        orig = g_zizhan_mtl_tg_hooks[slot].orig_imp;
    }
    uint64_t raw = orig ? orig(self, _cmd) : 0ull;
    return (raw >= 16384ull) ? raw : 32768ull;
}
ZIZHAN_MTL_DEFINE_SLOT_TRAMPOLINES(uint64_t, zizhan_mtl_device_max_tg_mem_imp, zizhan_mtl_device_max_tg_mem_dispatch);

static inline bool zizhan_mtl_hook_max_buffer_and_uma_class(Class cls, bool log_stderr)
{
    if (!cls) {
        return false;
    }
    bool any = false;
    SEL sMb = sel_registerName("maxBufferLength");
    Method mMb = class_getInstanceMethod(cls, sMb);
    if (mMb) {
        pthread_mutex_lock(&g_zizhan_mtl_mb_lock);
        const uint32_t n = __atomic_load_n(&g_zizhan_mtl_mb_hook_count, __ATOMIC_RELAXED);
        IMP cur = method_getImplementation(mMb);
        bool already = zizhan_mtl_imp_in_table(cur, zizhan_mtl_device_max_buffer_imp_table, ZIZHAN_MTL_ARCH_MAX_HOOKS);
        for (uint32_t i = 0u; i < n; ++i) {
            if (g_zizhan_mtl_mb_hooks[i].method == mMb) {
                already = true;
                break;
            }
        }
        if (already) {
            any = true;
        } else if (n < ZIZHAN_MTL_ARCH_MAX_HOOKS) {
            ZizhanMtlMaxBufFn prev = (ZizhanMtlMaxBufFn)cur;
            g_zizhan_mtl_mb_hooks[n].method = mMb;
            g_zizhan_mtl_mb_hooks[n].cls = cls;
            g_zizhan_mtl_mb_hooks[n].orig_imp = prev;
            __atomic_store_n(&g_zizhan_mtl_mb_hook_count, n + 1u, __ATOMIC_RELEASE);
            (void)method_setImplementation(mMb, zizhan_mtl_device_max_buffer_imp_table[n]);
            any = true;
            if (log_stderr) {
                fprintf(stderr, "Pong UI18: MTLDevice maxBufferLength guard installed on %s (slot=%u)\n",
                    class_getName(cls), (unsigned)n);
            }
        }
        pthread_mutex_unlock(&g_zizhan_mtl_mb_lock);
    }
    SEL sUma = sel_registerName("hasUnifiedMemory");
    Method mUma = class_getInstanceMethod(cls, sUma);
    if (mUma) {
        pthread_mutex_lock(&g_zizhan_mtl_mb_lock);
        if (method_getImplementation(mUma) != (IMP)zizhan_mtl_device_has_uma_yes) {
            (void)method_setImplementation(mUma, (IMP)zizhan_mtl_device_has_uma_yes);
        }
        pthread_mutex_unlock(&g_zizhan_mtl_mb_lock);
        any = true;
    }
    SEL sTg = sel_registerName("maxThreadgroupMemoryLength");
    Method mTg = class_getInstanceMethod(cls, sTg);
    if (mTg) {
        pthread_mutex_lock(&g_zizhan_mtl_tg_lock);
        const uint32_t nt = __atomic_load_n(&g_zizhan_mtl_tg_hook_count, __ATOMIC_RELAXED);
        IMP curTg = method_getImplementation(mTg);
        bool alreadyTg = zizhan_mtl_imp_in_table(curTg, zizhan_mtl_device_max_tg_mem_imp_table, ZIZHAN_MTL_ARCH_MAX_HOOKS);
        for (uint32_t i = 0u; i < nt; ++i) {
            if (g_zizhan_mtl_tg_hooks[i].method == mTg) {
                alreadyTg = true;
                break;
            }
        }
        if (alreadyTg) {
            any = true;
        } else if (nt < ZIZHAN_MTL_ARCH_MAX_HOOKS) {
            ZizhanMtlMaxBufFn prevTg = (ZizhanMtlMaxBufFn)curTg;
            g_zizhan_mtl_tg_hooks[nt].method = mTg;
            g_zizhan_mtl_tg_hooks[nt].cls = cls;
            g_zizhan_mtl_tg_hooks[nt].orig_imp = prevTg;
            __atomic_store_n(&g_zizhan_mtl_tg_hook_count, nt + 1u, __ATOMIC_RELEASE);
            (void)method_setImplementation(mTg, zizhan_mtl_device_max_tg_mem_imp_table[nt]);
            any = true;
        }
        pthread_mutex_unlock(&g_zizhan_mtl_tg_lock);
    }
    return any;
}

static inline void zizhan_mtl_patch_max_buffer_and_uma_default(bool log_stderr)
{
    static const char *const kMtlBufClasses[] = {
        "_MTLDevice",
        "NativeBridgeMetalDevice",
        "NBDevice",
        "NBMTLDevice",
    };
    for (size_t i = 0u; i < sizeof(kMtlBufClasses) / sizeof(kMtlBufClasses[0]); ++i) {
        Class c = objc_lookUpClass(kMtlBufClasses[i]);
        if (c) {
            (void)zizhan_mtl_hook_max_buffer_and_uma_class(c, log_stderr);
        }
    }
}

/* DU-565 / DU-594 / UAT-44: Guard MPSKernel AND all non-MPSKernel MPS factory/resource
 * initializers (MPSImage, MPSTemporaryImage, MPSNDArray, MPSTemporaryNDArray, MPSMatrix,
 * MPSTemporaryMatrix, MPSVector, MPSTemporaryVector, MPSCommandBuffer, MPSGraphDevice,
 * MPSAccelerationStructureGroup, MPSSVGFDenoiser) against MPSKernel.mm:60 SIGABRT
 * ("Failed to get MPSDevice") on non-Apple Turnip/Vulkan Metal devices where
 * MPSSupportsMTLDevice(device) == NO. Returning nil lets Photos/Vision/Notes/Safari/
 * CoreImage/MediaAnalysis fall back cleanly to CoreImage/CPU without crashing.
 * Opt-out: zizhan_mps_guard=0 (or zizhan_photos_vk_guard=0). */
typedef id (*ZizhanMpsInitDevFn)(id, SEL, id);
typedef id (*ZizhanMpsInitCoderDevFn)(id, SEL, id, id);
typedef id (*ZizhanMpsCopyZoneDevFn)(id, SEL, void *, id);
typedef id (*ZizhanMpsInitDevDescFn)(id, SEL, id, id);
typedef id (*ZizhanMpsInitTexChFn)(id, SEL, id, uint64_t);
typedef id (*ZizhanMpsInitTexChLayoutFn)(id, SEL, id, uint64_t, uint64_t);
typedef id (*ZizhanMpsTempImgTexChFn)(id, SEL, id, id, uint64_t);
typedef void (*ZizhanMpsPrefetchFn)(id, SEL, id, id);
typedef id (*ZizhanMpsInitBufOffDescFn)(id, SEL, id, uint64_t, id);
typedef id (*ZizhanMpsInitDevDescFlagFn)(id, SEL, id, id, signed char);
typedef id (*ZizhanMpsInitDevScalarFn)(id, SEL, id, double);
typedef id (*ZizhanMpsGraphInitTypeDevFn)(id, SEL, uint32_t, id);
typedef signed char (*ZizhanMpsSupportsFn)(id);

enum {
    ZIZHAN_MPS_BIT_KERNEL      = 1u << 0,
    ZIZHAN_MPS_BIT_IMAGE       = 1u << 1,
    ZIZHAN_MPS_BIT_TEMP_IMAGE  = 1u << 2,
    ZIZHAN_MPS_BIT_NDARRAY     = 1u << 3,
    ZIZHAN_MPS_BIT_TEMP_ND     = 1u << 4,
    ZIZHAN_MPS_BIT_MATRIX      = 1u << 5,
    ZIZHAN_MPS_BIT_TEMP_MATRIX = 1u << 6,
    ZIZHAN_MPS_BIT_VECTOR      = 1u << 7,
    ZIZHAN_MPS_BIT_TEMP_VECTOR = 1u << 8,
    ZIZHAN_MPS_BIT_CMDBUF      = 1u << 9,
    ZIZHAN_MPS_BIT_GRAPH_DEV   = 1u << 10,
    ZIZHAN_MPS_BIT_RAY_AUX     = 1u << 11,
    ZIZHAN_MPS_MASK_ALL        = (1u << 12) - 1u,
};

static pthread_mutex_t g_zizhan_mps_guard_lock = PTHREAD_MUTEX_INITIALIZER;
static ZizhanMpsInitDevFn g_zizhan_mps_orig_init_dev;
static ZizhanMpsInitCoderDevFn g_zizhan_mps_orig_init_coder_dev;
static ZizhanMpsCopyZoneDevFn g_zizhan_mps_orig_copy_zone_dev;
static ZizhanMpsInitDevDescFn g_zizhan_mps_image_orig_init_dev_desc;
static ZizhanMpsInitTexChFn g_zizhan_mps_image_orig_init_tex_ch;
static ZizhanMpsInitTexChLayoutFn g_zizhan_mps_image_orig_init_tex_ch_layout;
static ZizhanMpsInitDevDescFn g_zizhan_mps_tmpimg_orig_img_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_tmpimg_orig_tex_desc;
static ZizhanMpsTempImgTexChFn g_zizhan_mps_tmpimg_orig_tex_desc_ch;
static ZizhanMpsPrefetchFn g_zizhan_mps_tmpimg_orig_prefetch;
static ZizhanMpsInitDevDescFn g_zizhan_mps_ndarray_orig_init_dev_desc;
static ZizhanMpsInitDevDescFlagFn g_zizhan_mps_ndarray_orig_init_dev_desc_tex;
static ZizhanMpsInitDevScalarFn g_zizhan_mps_ndarray_orig_init_dev_scalar;
static ZizhanMpsInitDevDescFn g_zizhan_mps_ndarray_orig_init_dev_matrix;
static ZizhanMpsInitDevDescFn g_zizhan_mps_ndarray_orig_init_buf_desc;
static ZizhanMpsInitBufOffDescFn g_zizhan_mps_ndarray_orig_init_buf_off_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_tmpnd_orig_cls_cmd_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_tmpnd_orig_init_cmd_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_matrix_orig_init_dev_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_matrix_orig_init_buf_desc;
static ZizhanMpsInitBufOffDescFn g_zizhan_mps_matrix_orig_init_buf_off_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_tmpmat_orig_cls_cmd_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_tmpmat_orig_init_cmd_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_vector_orig_init_dev_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_vector_orig_init_buf_desc;
static ZizhanMpsInitBufOffDescFn g_zizhan_mps_vector_orig_init_buf_off_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_tmpvec_orig_cls_cmd_desc;
static ZizhanMpsInitDevDescFn g_zizhan_mps_tmpvec_orig_init_cmd_desc;
static ZizhanMpsInitDevFn g_zizhan_mps_cmdbuf_orig_cls;
static ZizhanMpsInitDevFn g_zizhan_mps_cmdbuf_orig_init;
static ZizhanMpsInitDevFn g_zizhan_mps_graphdev_orig_cls;
static ZizhanMpsGraphInitTypeDevFn g_zizhan_mps_graphdev_orig_init_type_dev;
static ZizhanMpsInitDevFn g_zizhan_mps_accelgrp_orig_init_dev;
static ZizhanMpsInitTexChFn g_zizhan_mps_accelgrp_orig_init_dev_mode;
static ZizhanMpsInitDevFn g_zizhan_mps_svgf_orig_init_dev;
static uint32_t g_zizhan_mps_guard_mask;
static uint32_t g_zizhan_mps_block_logged;

static inline bool zizhan_mps_device_is_unsupported(id device)
{
    if (!device) {
        return true;
    }
    const char *cname = object_getClassName(device);
    if (cname && (strncmp(cname, "NativeBridge", 12u) == 0 ||
                  strncmp(cname, "NBDevice", 8u) == 0 ||
                  strncmp(cname, "NBMTLDevice", 11u) == 0 ||
                  strncmp(cname, "MockUnsupportedMps", 18u) == 0)) {
        return true;
    }
    ZizhanMpsSupportsFn supports_fn =
        (ZizhanMpsSupportsFn)dlsym(RTLD_DEFAULT, "MPSSupportsMTLDevice");
    if (supports_fn && !supports_fn(device)) {
        return true;
    }
    return false;
}

static inline bool zizhan_mps_owner_device_is_unsupported(id owner)
{
    if (!owner) {
        return true;
    }
    SEL sResp = sel_registerName("respondsToSelector:");
    SEL sDev = sel_registerName("device");
    if (!((signed char (*)(id, SEL, SEL))objc_msgSend)(owner, sResp, sDev)) {
        return true;
    }
    id dev = ((id (*)(id, SEL))objc_msgSend)(owner, sDev);
    return zizhan_mps_device_is_unsupported(dev);
}

static inline void zizhan_mps_log_block_once(const char *tag, id obj, id self)
{
    if (__atomic_exchange_n(&g_zizhan_mps_block_logged, 1u, __ATOMIC_RELAXED) == 0u) {
        fprintf(stderr,
            "Pong UI18: %s blocked unsupported Metal device (%s) on %s -> nil\n",
            tag,
            obj ? object_getClassName(obj) : "nil",
            self ? object_getClassName(self) : "nil");
    }
}

static inline void zizhan_mps_release_self(id self)
{
    if (self) {
        ((void (*)(id, SEL))objc_msgSend)(self, sel_registerName("release"));
    }
}

static id zizhan_mps_kernel_init_with_device_imp(id self, SEL _cmd, id device)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSKernel initWithDevice:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevFn orig = __atomic_load_n(&g_zizhan_mps_orig_init_dev, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device) : nil;
}

static id zizhan_mps_kernel_init_with_coder_device_imp(id self, SEL _cmd, id coder, id device)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSKernel initWithCoder:device:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitCoderDevFn orig = __atomic_load_n(&g_zizhan_mps_orig_init_coder_dev, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, coder, device) : nil;
}

static id zizhan_mps_kernel_copy_zone_device_imp(id self, SEL _cmd, void *zone, id device)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSKernel copyWithZone:device:", device, self);
        return nil;
    }
    ZizhanMpsCopyZoneDevFn orig = __atomic_load_n(&g_zizhan_mps_orig_copy_zone_dev, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, zone, device) : nil;
}

static id zizhan_mps_image_init_dev_desc_imp(id self, SEL _cmd, id device, id desc)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSImage initWithDevice:imageDescriptor:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_image_orig_init_dev_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device, desc) : nil;
}

static id zizhan_mps_image_init_tex_ch_imp(id self, SEL _cmd, id tex, uint64_t ch)
{
    if (zizhan_mps_owner_device_is_unsupported(tex)) {
        zizhan_mps_log_block_once("MPSImage initWithTexture:featureChannels:", tex, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitTexChFn orig = __atomic_load_n(&g_zizhan_mps_image_orig_init_tex_ch, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, tex, ch) : nil;
}

static id zizhan_mps_image_init_tex_ch_layout_imp(id self, SEL _cmd, id tex, uint64_t ch, uint64_t layout)
{
    if (zizhan_mps_owner_device_is_unsupported(tex)) {
        zizhan_mps_log_block_once("MPSImage initWithTexture:featureChannels:featureChannelsLayout:", tex, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitTexChLayoutFn orig = __atomic_load_n(&g_zizhan_mps_image_orig_init_tex_ch_layout, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, tex, ch, layout) : nil;
}

static id zizhan_mps_tmpimg_img_desc_imp(id cls, SEL _cmd, id cmdBuf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryImage +temporaryImageWithCommandBuffer:imageDescriptor:", cmdBuf, cls);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_tmpimg_orig_img_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(cls, _cmd, cmdBuf, desc) : nil;
}

static id zizhan_mps_tmpimg_tex_desc_imp(id cls, SEL _cmd, id cmdBuf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryImage +temporaryImageWithCommandBuffer:textureDescriptor:", cmdBuf, cls);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_tmpimg_orig_tex_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(cls, _cmd, cmdBuf, desc) : nil;
}

static id zizhan_mps_tmpimg_tex_desc_ch_imp(id cls, SEL _cmd, id cmdBuf, id desc, uint64_t ch)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryImage +temporaryImageWithCommandBuffer:textureDescriptor:featureChannels:", cmdBuf, cls);
        return nil;
    }
    ZizhanMpsTempImgTexChFn orig = __atomic_load_n(&g_zizhan_mps_tmpimg_orig_tex_desc_ch, __ATOMIC_ACQUIRE);
    return orig ? orig(cls, _cmd, cmdBuf, desc, ch) : nil;
}

static void zizhan_mps_tmpimg_prefetch_imp(id cls, SEL _cmd, id cmdBuf, id list)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryImage +prefetchStorageWithCommandBuffer:imageDescriptorList:", cmdBuf, cls);
        return;
    }
    ZizhanMpsPrefetchFn orig = __atomic_load_n(&g_zizhan_mps_tmpimg_orig_prefetch, __ATOMIC_ACQUIRE);
    if (orig) {
        orig(cls, _cmd, cmdBuf, list);
    }
}

static id zizhan_mps_ndarray_init_dev_desc_imp(id self, SEL _cmd, id device, id desc)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSNDArray initWithDevice:descriptor:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_ndarray_orig_init_dev_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device, desc) : nil;
}

static id zizhan_mps_ndarray_init_dev_desc_tex_imp(id self, SEL _cmd, id device, id desc, signed char texBacked)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSNDArray initWithDevice:descriptor:isTextureBacked:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFlagFn orig = __atomic_load_n(&g_zizhan_mps_ndarray_orig_init_dev_desc_tex, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device, desc, texBacked) : nil;
}

static id zizhan_mps_ndarray_init_dev_scalar_imp(id self, SEL _cmd, id device, double scalar)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSNDArray initWithDevice:scalar:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevScalarFn orig = __atomic_load_n(&g_zizhan_mps_ndarray_orig_init_dev_scalar, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device, scalar) : nil;
}

static id zizhan_mps_ndarray_init_dev_matrix_imp(id self, SEL _cmd, id device, id matrix)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSNDArray initWithDevice:matrix:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_ndarray_orig_init_dev_matrix, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device, matrix) : nil;
}

static id zizhan_mps_ndarray_init_buf_desc_imp(id self, SEL _cmd, id buf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(buf)) {
        zizhan_mps_log_block_once("MPSNDArray initWithBuffer:descriptor:", buf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_ndarray_orig_init_buf_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, buf, desc) : nil;
}

static id zizhan_mps_ndarray_init_buf_off_desc_imp(id self, SEL _cmd, id buf, uint64_t off, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(buf)) {
        zizhan_mps_log_block_once("MPSNDArray initWithBuffer:offset:descriptor:", buf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitBufOffDescFn orig = __atomic_load_n(&g_zizhan_mps_ndarray_orig_init_buf_off_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, buf, off, desc) : nil;
}

static id zizhan_mps_tmpnd_cls_cmd_desc_imp(id cls, SEL _cmd, id cmdBuf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryNDArray +temporaryNDArrayWithCommandBuffer:descriptor:", cmdBuf, cls);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_tmpnd_orig_cls_cmd_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(cls, _cmd, cmdBuf, desc) : nil;
}

static id zizhan_mps_tmpnd_init_cmd_desc_imp(id self, SEL _cmd, id cmdBuf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryNDArray initWithCommandBuffer:descriptor:", cmdBuf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_tmpnd_orig_init_cmd_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, cmdBuf, desc) : nil;
}

static id zizhan_mps_matrix_init_dev_desc_imp(id self, SEL _cmd, id device, id desc)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSMatrix initWithDevice:descriptor:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_matrix_orig_init_dev_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device, desc) : nil;
}

static id zizhan_mps_matrix_init_buf_desc_imp(id self, SEL _cmd, id buf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(buf)) {
        zizhan_mps_log_block_once("MPSMatrix initWithBuffer:descriptor:", buf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_matrix_orig_init_buf_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, buf, desc) : nil;
}

static id zizhan_mps_matrix_init_buf_off_desc_imp(id self, SEL _cmd, id buf, uint64_t off, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(buf)) {
        zizhan_mps_log_block_once("MPSMatrix initWithBuffer:offset:descriptor:", buf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitBufOffDescFn orig = __atomic_load_n(&g_zizhan_mps_matrix_orig_init_buf_off_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, buf, off, desc) : nil;
}

static id zizhan_mps_tmpmat_cls_cmd_desc_imp(id cls, SEL _cmd, id cmdBuf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryMatrix +temporaryMatrixWithCommandBuffer:matrixDescriptor:", cmdBuf, cls);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_tmpmat_orig_cls_cmd_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(cls, _cmd, cmdBuf, desc) : nil;
}

static id zizhan_mps_tmpmat_init_cmd_desc_imp(id self, SEL _cmd, id cmdBuf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryMatrix initWithCommandBuffer:matrixDescriptor:", cmdBuf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_tmpmat_orig_init_cmd_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, cmdBuf, desc) : nil;
}

static id zizhan_mps_vector_init_dev_desc_imp(id self, SEL _cmd, id device, id desc)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSVector initWithDevice:descriptor:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_vector_orig_init_dev_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device, desc) : nil;
}

static id zizhan_mps_vector_init_buf_desc_imp(id self, SEL _cmd, id buf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(buf)) {
        zizhan_mps_log_block_once("MPSVector initWithBuffer:descriptor:", buf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_vector_orig_init_buf_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, buf, desc) : nil;
}

static id zizhan_mps_vector_init_buf_off_desc_imp(id self, SEL _cmd, id buf, uint64_t off, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(buf)) {
        zizhan_mps_log_block_once("MPSVector initWithBuffer:offset:descriptor:", buf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitBufOffDescFn orig = __atomic_load_n(&g_zizhan_mps_vector_orig_init_buf_off_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, buf, off, desc) : nil;
}

static id zizhan_mps_tmpvec_cls_cmd_desc_imp(id cls, SEL _cmd, id cmdBuf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryVector +temporaryVectorWithCommandBuffer:descriptor:", cmdBuf, cls);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_tmpvec_orig_cls_cmd_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(cls, _cmd, cmdBuf, desc) : nil;
}

static id zizhan_mps_tmpvec_init_cmd_desc_imp(id self, SEL _cmd, id cmdBuf, id desc)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSTemporaryVector initWithCommandBuffer:descriptor:", cmdBuf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevDescFn orig = __atomic_load_n(&g_zizhan_mps_tmpvec_orig_init_cmd_desc, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, cmdBuf, desc) : nil;
}

static id zizhan_mps_cmdbuf_cls_imp(id cls, SEL _cmd, id cmdBuf)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSCommandBuffer +commandBufferWithCommandBuffer:", cmdBuf, cls);
        return nil;
    }
    ZizhanMpsInitDevFn orig = __atomic_load_n(&g_zizhan_mps_cmdbuf_orig_cls, __ATOMIC_ACQUIRE);
    return orig ? orig(cls, _cmd, cmdBuf) : nil;
}

static id zizhan_mps_cmdbuf_init_imp(id self, SEL _cmd, id cmdBuf)
{
    if (zizhan_mps_owner_device_is_unsupported(cmdBuf)) {
        zizhan_mps_log_block_once("MPSCommandBuffer initWithCommandBuffer:", cmdBuf, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevFn orig = __atomic_load_n(&g_zizhan_mps_cmdbuf_orig_init, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, cmdBuf) : nil;
}

static id zizhan_mps_graphdev_cls_imp(id cls, SEL _cmd, id device)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSGraphDevice +deviceWithMTLDevice:", device, cls);
        return nil;
    }
    ZizhanMpsInitDevFn orig = __atomic_load_n(&g_zizhan_mps_graphdev_orig_cls, __ATOMIC_ACQUIRE);
    return orig ? orig(cls, _cmd, device) : nil;
}

static id zizhan_mps_graphdev_init_type_dev_imp(id self, SEL _cmd, uint32_t devType, id metalDevice)
{
    /* Preserve CPUDevice/ANEDevice (metalDevice == nil); only reject unsupported Metal devices. */
    if (metalDevice != nil && zizhan_mps_device_is_unsupported(metalDevice)) {
        zizhan_mps_log_block_once("MPSGraphDevice initWithDeviceType:metalDevice:", metalDevice, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsGraphInitTypeDevFn orig = __atomic_load_n(&g_zizhan_mps_graphdev_orig_init_type_dev, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, devType, metalDevice) : nil;
}

static id zizhan_mps_accelgrp_init_dev_imp(id self, SEL _cmd, id device)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSAccelerationStructureGroup initWithDevice:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevFn orig = __atomic_load_n(&g_zizhan_mps_accelgrp_orig_init_dev, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device) : nil;
}

static id zizhan_mps_accelgrp_init_dev_mode_imp(id self, SEL _cmd, id device, uint64_t mode)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSAccelerationStructureGroup initWithDevice:storageMode:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitTexChFn orig = __atomic_load_n(&g_zizhan_mps_accelgrp_orig_init_dev_mode, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device, mode) : nil;
}

static id zizhan_mps_svgf_init_dev_imp(id self, SEL _cmd, id device)
{
    if (zizhan_mps_device_is_unsupported(device)) {
        zizhan_mps_log_block_once("MPSSVGFDenoiser initWithDevice:", device, self);
        zizhan_mps_release_self(self);
        return nil;
    }
    ZizhanMpsInitDevFn orig = __atomic_load_n(&g_zizhan_mps_svgf_orig_init_dev, __ATOMIC_ACQUIRE);
    return orig ? orig(self, _cmd, device) : nil;
}

#define ZIZHAN_MPS_HOOK_INST(cls_var, sel_str, fn_type, orig_var, new_imp) \
    do { \
        Method z_m = class_getInstanceMethod((cls_var), sel_registerName(sel_str)); \
        if (z_m) { \
            IMP z_cur = method_getImplementation(z_m); \
            if (z_cur != (IMP)(new_imp)) { \
                __atomic_store_n(&(orig_var), (fn_type)z_cur, __ATOMIC_RELEASE); \
                (void)method_setImplementation(z_m, (IMP)(new_imp)); \
            } \
        } \
    } while (0)

#define ZIZHAN_MPS_HOOK_CLS(cls_var, sel_str, fn_type, orig_var, new_imp) \
    do { \
        Method z_m = class_getClassMethod((cls_var), sel_registerName(sel_str)); \
        if (z_m) { \
            IMP z_cur = method_getImplementation(z_m); \
            if (z_cur != (IMP)(new_imp)) { \
                __atomic_store_n(&(orig_var), (fn_type)z_cur, __ATOMIC_RELEASE); \
                (void)method_setImplementation(z_m, (IMP)(new_imp)); \
            } \
        } \
    } while (0)

static inline uint32_t zizhan_mps_guard_installed_mask(void)
{
    return __atomic_load_n(&g_zizhan_mps_guard_mask, __ATOMIC_ACQUIRE);
}

static inline bool zizhan_mps_patch_kernel_init_guard(bool log_stderr)
{
    uint32_t cur_mask = __atomic_load_n(&g_zizhan_mps_guard_mask, __ATOMIC_ACQUIRE);
    if (cur_mask == ZIZHAN_MPS_MASK_ALL) {
        return true;
    }
    pthread_mutex_lock(&g_zizhan_mps_guard_lock);
    uint32_t mask = __atomic_load_n(&g_zizhan_mps_guard_mask, __ATOMIC_RELAXED);
    const uint32_t before = mask;

    if ((mask & ZIZHAN_MPS_BIT_KERNEL) == 0u) {
        Class mpsCls = objc_lookUpClass("MPSKernel");
        if (mpsCls) {
            ZIZHAN_MPS_HOOK_INST(mpsCls, "initWithDevice:", ZizhanMpsInitDevFn,
                                 g_zizhan_mps_orig_init_dev, zizhan_mps_kernel_init_with_device_imp);
            ZIZHAN_MPS_HOOK_INST(mpsCls, "initWithCoder:device:", ZizhanMpsInitCoderDevFn,
                                 g_zizhan_mps_orig_init_coder_dev, zizhan_mps_kernel_init_with_coder_device_imp);
            ZIZHAN_MPS_HOOK_INST(mpsCls, "copyWithZone:device:", ZizhanMpsCopyZoneDevFn,
                                 g_zizhan_mps_orig_copy_zone_dev, zizhan_mps_kernel_copy_zone_device_imp);
            mask |= ZIZHAN_MPS_BIT_KERNEL;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_IMAGE) == 0u) {
        Class c = objc_lookUpClass("MPSImage");
        if (c) {
            ZIZHAN_MPS_HOOK_INST(c, "initWithDevice:imageDescriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_image_orig_init_dev_desc, zizhan_mps_image_init_dev_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithTexture:featureChannels:", ZizhanMpsInitTexChFn,
                                 g_zizhan_mps_image_orig_init_tex_ch, zizhan_mps_image_init_tex_ch_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithTexture:featureChannels:featureChannelsLayout:", ZizhanMpsInitTexChLayoutFn,
                                 g_zizhan_mps_image_orig_init_tex_ch_layout, zizhan_mps_image_init_tex_ch_layout_imp);
            mask |= ZIZHAN_MPS_BIT_IMAGE;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_TEMP_IMAGE) == 0u) {
        Class c = objc_lookUpClass("MPSTemporaryImage");
        if (c) {
            ZIZHAN_MPS_HOOK_CLS(c, "temporaryImageWithCommandBuffer:imageDescriptor:", ZizhanMpsInitDevDescFn,
                                g_zizhan_mps_tmpimg_orig_img_desc, zizhan_mps_tmpimg_img_desc_imp);
            ZIZHAN_MPS_HOOK_CLS(c, "temporaryImageWithCommandBuffer:textureDescriptor:", ZizhanMpsInitDevDescFn,
                                g_zizhan_mps_tmpimg_orig_tex_desc, zizhan_mps_tmpimg_tex_desc_imp);
            ZIZHAN_MPS_HOOK_CLS(c, "temporaryImageWithCommandBuffer:textureDescriptor:featureChannels:", ZizhanMpsTempImgTexChFn,
                                g_zizhan_mps_tmpimg_orig_tex_desc_ch, zizhan_mps_tmpimg_tex_desc_ch_imp);
            ZIZHAN_MPS_HOOK_CLS(c, "prefetchStorageWithCommandBuffer:imageDescriptorList:", ZizhanMpsPrefetchFn,
                                g_zizhan_mps_tmpimg_orig_prefetch, zizhan_mps_tmpimg_prefetch_imp);
            mask |= ZIZHAN_MPS_BIT_TEMP_IMAGE;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_NDARRAY) == 0u) {
        Class c = objc_lookUpClass("MPSNDArray");
        if (c) {
            ZIZHAN_MPS_HOOK_INST(c, "initWithDevice:descriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_ndarray_orig_init_dev_desc, zizhan_mps_ndarray_init_dev_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithDevice:descriptor:isTextureBacked:", ZizhanMpsInitDevDescFlagFn,
                                 g_zizhan_mps_ndarray_orig_init_dev_desc_tex, zizhan_mps_ndarray_init_dev_desc_tex_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithDevice:scalar:", ZizhanMpsInitDevScalarFn,
                                 g_zizhan_mps_ndarray_orig_init_dev_scalar, zizhan_mps_ndarray_init_dev_scalar_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithDevice:matrix:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_ndarray_orig_init_dev_matrix, zizhan_mps_ndarray_init_dev_matrix_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithBuffer:descriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_ndarray_orig_init_buf_desc, zizhan_mps_ndarray_init_buf_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithBuffer:offset:descriptor:", ZizhanMpsInitBufOffDescFn,
                                 g_zizhan_mps_ndarray_orig_init_buf_off_desc, zizhan_mps_ndarray_init_buf_off_desc_imp);
            mask |= ZIZHAN_MPS_BIT_NDARRAY;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_TEMP_ND) == 0u) {
        Class c = objc_lookUpClass("MPSTemporaryNDArray");
        if (c) {
            ZIZHAN_MPS_HOOK_CLS(c, "temporaryNDArrayWithCommandBuffer:descriptor:", ZizhanMpsInitDevDescFn,
                                g_zizhan_mps_tmpnd_orig_cls_cmd_desc, zizhan_mps_tmpnd_cls_cmd_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithCommandBuffer:descriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_tmpnd_orig_init_cmd_desc, zizhan_mps_tmpnd_init_cmd_desc_imp);
            mask |= ZIZHAN_MPS_BIT_TEMP_ND;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_MATRIX) == 0u) {
        Class c = objc_lookUpClass("MPSMatrix");
        if (c) {
            ZIZHAN_MPS_HOOK_INST(c, "initWithDevice:descriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_matrix_orig_init_dev_desc, zizhan_mps_matrix_init_dev_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithBuffer:descriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_matrix_orig_init_buf_desc, zizhan_mps_matrix_init_buf_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithBuffer:offset:descriptor:", ZizhanMpsInitBufOffDescFn,
                                 g_zizhan_mps_matrix_orig_init_buf_off_desc, zizhan_mps_matrix_init_buf_off_desc_imp);
            mask |= ZIZHAN_MPS_BIT_MATRIX;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_TEMP_MATRIX) == 0u) {
        Class c = objc_lookUpClass("MPSTemporaryMatrix");
        if (c) {
            ZIZHAN_MPS_HOOK_CLS(c, "temporaryMatrixWithCommandBuffer:matrixDescriptor:", ZizhanMpsInitDevDescFn,
                                g_zizhan_mps_tmpmat_orig_cls_cmd_desc, zizhan_mps_tmpmat_cls_cmd_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithCommandBuffer:matrixDescriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_tmpmat_orig_init_cmd_desc, zizhan_mps_tmpmat_init_cmd_desc_imp);
            mask |= ZIZHAN_MPS_BIT_TEMP_MATRIX;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_VECTOR) == 0u) {
        Class c = objc_lookUpClass("MPSVector");
        if (c) {
            ZIZHAN_MPS_HOOK_INST(c, "initWithDevice:descriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_vector_orig_init_dev_desc, zizhan_mps_vector_init_dev_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithBuffer:descriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_vector_orig_init_buf_desc, zizhan_mps_vector_init_buf_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithBuffer:offset:descriptor:", ZizhanMpsInitBufOffDescFn,
                                 g_zizhan_mps_vector_orig_init_buf_off_desc, zizhan_mps_vector_init_buf_off_desc_imp);
            mask |= ZIZHAN_MPS_BIT_VECTOR;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_TEMP_VECTOR) == 0u) {
        Class c = objc_lookUpClass("MPSTemporaryVector");
        if (c) {
            ZIZHAN_MPS_HOOK_CLS(c, "temporaryVectorWithCommandBuffer:descriptor:", ZizhanMpsInitDevDescFn,
                                g_zizhan_mps_tmpvec_orig_cls_cmd_desc, zizhan_mps_tmpvec_cls_cmd_desc_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithCommandBuffer:descriptor:", ZizhanMpsInitDevDescFn,
                                 g_zizhan_mps_tmpvec_orig_init_cmd_desc, zizhan_mps_tmpvec_init_cmd_desc_imp);
            mask |= ZIZHAN_MPS_BIT_TEMP_VECTOR;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_CMDBUF) == 0u) {
        Class c = objc_lookUpClass("MPSCommandBuffer");
        if (c) {
            ZIZHAN_MPS_HOOK_CLS(c, "commandBufferWithCommandBuffer:", ZizhanMpsInitDevFn,
                                g_zizhan_mps_cmdbuf_orig_cls, zizhan_mps_cmdbuf_cls_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithCommandBuffer:", ZizhanMpsInitDevFn,
                                 g_zizhan_mps_cmdbuf_orig_init, zizhan_mps_cmdbuf_init_imp);
            mask |= ZIZHAN_MPS_BIT_CMDBUF;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_GRAPH_DEV) == 0u) {
        Class c = objc_lookUpClass("MPSGraphDevice");
        if (c) {
            ZIZHAN_MPS_HOOK_CLS(c, "deviceWithMTLDevice:", ZizhanMpsInitDevFn,
                                g_zizhan_mps_graphdev_orig_cls, zizhan_mps_graphdev_cls_imp);
            ZIZHAN_MPS_HOOK_INST(c, "initWithDeviceType:metalDevice:", ZizhanMpsGraphInitTypeDevFn,
                                 g_zizhan_mps_graphdev_orig_init_type_dev, zizhan_mps_graphdev_init_type_dev_imp);
            mask |= ZIZHAN_MPS_BIT_GRAPH_DEV;
        }
    }
    if ((mask & ZIZHAN_MPS_BIT_RAY_AUX) == 0u) {
        Class grp = objc_lookUpClass("MPSAccelerationStructureGroup");
        Class svgf = objc_lookUpClass("MPSSVGFDenoiser");
        if (grp || svgf) {
            if (grp) {
                ZIZHAN_MPS_HOOK_INST(grp, "initWithDevice:", ZizhanMpsInitDevFn,
                                     g_zizhan_mps_accelgrp_orig_init_dev, zizhan_mps_accelgrp_init_dev_imp);
                ZIZHAN_MPS_HOOK_INST(grp, "initWithDevice:storageMode:", ZizhanMpsInitTexChFn,
                                     g_zizhan_mps_accelgrp_orig_init_dev_mode, zizhan_mps_accelgrp_init_dev_mode_imp);
            }
            if (svgf) {
                ZIZHAN_MPS_HOOK_INST(svgf, "initWithDevice:", ZizhanMpsInitDevFn,
                                     g_zizhan_mps_svgf_orig_init_dev, zizhan_mps_svgf_init_dev_imp);
            }
            if (grp && svgf) {
                mask |= ZIZHAN_MPS_BIT_RAY_AUX;
            }
        }
    }

    if (mask != before) {
        __atomic_store_n(&g_zizhan_mps_guard_mask, mask, __ATOMIC_RELEASE);
        if (log_stderr && ((before & ZIZHAN_MPS_BIT_KERNEL) == 0u) && ((mask & ZIZHAN_MPS_BIT_KERNEL) != 0u)) {
            fprintf(stderr, "Pong UI18: MPSKernel initWithDevice: guard installed (mask=0x%x)\n", (unsigned)mask);
        }
    }
    pthread_mutex_unlock(&g_zizhan_mps_guard_lock);
    return (mask & ZIZHAN_MPS_BIT_KERNEL) != 0u;
}

#undef ZIZHAN_MPS_HOOK_INST
#undef ZIZHAN_MPS_HOOK_CLS
#endif /* defined(__APPLE__) */

/* DU-217: Conservative non-zero Metal device capacity floors for 3P Metal/CoreML
 * apps when Turnip NBDevice reports 0 (prevents divide-by-zero / empty-slab crash). */
static inline uint64_t zizhan_mtl_safe_working_set_bytes(uint64_t reported_bytes)
{
    if (reported_bytes >= (64ull << 20)) {
        return reported_bytes;
    }
    return 1024ull << 20; /* 1024 MiB matching Adreno BO pool ceiling */
}

static inline uint64_t zizhan_mtl_safe_max_buffer_bytes(uint64_t reported_bytes)
{
    if (reported_bytes >= (16ull << 20)) {
        return reported_bytes;
    }
    return 256ull << 20; /* 256 MiB safe single-allocation floor */
}

static inline uint64_t zizhan_mtl_safe_threadgroup_mem_bytes(uint64_t reported_bytes)
{
    if (reported_bytes >= 16384ull) {
        return reported_bytes;
    }
    return 32768ull; /* 32 KiB matching Adreno 730 Vulkan maxComputeSharedMemorySize */
}

typedef struct {
    uint64_t width;
    uint64_t height;
    uint64_t depth;
} ZizhanMtlSize3;

static inline ZizhanMtlSize3 zizhan_mtl_safe_max_threads_per_tg(ZizhanMtlSize3 reported)
{
    ZizhanMtlSize3 out = reported;
    if (out.width < 64ull) {
        out.width = 1024ull;
    }
    if (out.height < 64ull) {
        out.height = 1024ull;
    }
    if (out.depth < 16ull) {
        out.depth = 64ull;
    }
    return out;
}

#endif /* ZIZHAN_PHOTOS_MTL_LIMITS18_H */
