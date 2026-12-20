/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DU-08 Host ASan/UBSan unit test for userland/zizhan-photos-mtl-limits18.h.
 *
 * Reproduces the exact 22H374 Photos.app / PongMetal runtime class topology:
 *   1. Abstract base class ("Mock_MTLDevice") implements ONLY -limits (self + 0x8) and does NOT
 *      implement -newTextureWithDescriptor:, leaving +0x80..+0x9c zeroed when -initLimits is a no-op.
 *   2. Wrapper class ("MockMTLToolsDevice") implements BOTH -limits and -newTextureWithDescriptor:
 *      and is already loaded when Tungsten initializes.
 *   3. Concrete class ("MockNativeBridgeMetalDevice") is dynamically registered LATER via
 *      objc_allocateClassPair(Mock_MTLDevice, ...) without overriding -limits.
 *   4. Subclass ("MockOverrideMetalDevice") overrides -limits with its own distinct Method/IMP.
 *   5. 8 concurrent pthreads hammer -[device limits] 8,000 times each to verify zero data races
 *      and strictly non-zero 2D/3D/Cube/Layers limits on every single read.
 */
#include "../../../userland/zizhan-photos-mtl-limits18.h"
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static void test_pure_c_limits_patch_and_preserve(void)
{
    uint8_t raw_zero[ZIZHAN_MTL_LIMITS_COPY_BYTES];
    memset(raw_zero, 0, sizeof(raw_zero));
    /* Sentinel non-zero fields outside +0x80..+0x9c must be preserved verbatim. */
    zizhan_mtl_lim_write_u32(raw_zero, 0x10u, 0x12345678u);
    zizhan_mtl_lim_write_u32(raw_zero, 0x118u, 8u);

    const void *patched = zizhan_photos_mtl_limits_resolve(raw_zero, false);
    assert(patched != NULL && patched != (const void *)raw_zero);
    assert(zizhan_mtl_lim_read_u32(patched, 0x10u) == 0x12345678u);
    assert(zizhan_mtl_lim_read_u32(patched, 0x118u) == 8u);
    assert(zizhan_mtl_lim_read_u32(patched, ZIZHAN_MTL_LIM_OFF_TEX_W1D) == 16384u);
    assert(zizhan_mtl_lim_read_u32(patched, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 16384u);
    assert(zizhan_mtl_lim_read_u32(patched, ZIZHAN_MTL_LIM_OFF_TEX_H2D) == 16384u);
    assert(zizhan_mtl_lim_read_u32(patched, ZIZHAN_MTL_LIM_OFF_TEX_W3D) == 2048u);
    assert(zizhan_mtl_lim_read_u32(patched, ZIZHAN_MTL_LIM_OFF_TEX_H3D) == 2048u);
    assert(zizhan_mtl_lim_read_u32(patched, ZIZHAN_MTL_LIM_OFF_TEX_D3D) == 2048u);
    assert(zizhan_mtl_lim_read_u32(patched, ZIZHAN_MTL_LIM_OFF_TEX_CUBE) == 16384u);
    assert(zizhan_mtl_lim_read_u32(patched, ZIZHAN_MTL_LIM_OFF_TEX_LAYERS) == 2048u);

    /* Second resolve on the same source pointer must hit write-once cache slot identically. */
    assert(zizhan_photos_mtl_limits_resolve(raw_zero, false) == patched);

    /* Already-populated hardware limits struct must pass through untouched without copying. */
    uint8_t raw_populated[ZIZHAN_MTL_LIMITS_COPY_BYTES];
    memset(raw_populated, 0, sizeof(raw_populated));
    for (size_t i = 0u; i < 8u; ++i) {
        zizhan_mtl_lim_write_u32(raw_populated, kZizhanMtlTextureLimitFields[i].offset, 8192u);
    }
    assert(zizhan_photos_mtl_limits_resolve(raw_populated, false) == (const void *)raw_populated);
    assert(zizhan_mtl_lim_read_u32(raw_populated, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 8192u);
}

static void test_readonly_page_partial_and_pool_fuzz(void)
{
    /* NULL input must return NULL safely. */
    assert(zizhan_photos_mtl_limits_resolve(NULL, false) == NULL);

    /* Read-only mmap page: any accidental in-place mutation would SIGSEGV immediately. */
    size_t pg = (size_t)sysconf(_SC_PAGESIZE);
    if (pg < ZIZHAN_MTL_LIMITS_COPY_BYTES) {
        pg = 4096u;
    }
    void *ro_page = mmap(NULL, pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(ro_page != MAP_FAILED);
    memset(ro_page, 0, ZIZHAN_MTL_LIMITS_COPY_BYTES);
    /* Non-power-of-two partial limits: W2D=3000 preserved, missing H2D/3D/Cube patched to defaults. */
    zizhan_mtl_lim_write_u32((uint8_t *)ro_page, ZIZHAN_MTL_LIM_OFF_TEX_W2D, 3000u);
    zizhan_mtl_lim_write_u32((uint8_t *)ro_page, 0x0cu, 0xdeadbeefu);
    assert(mprotect(ro_page, pg, PROT_READ) == 0);

    const void *ro_patched = zizhan_photos_mtl_limits_resolve(ro_page, false);
    assert(ro_patched != NULL && ro_patched != ro_page);
    assert(zizhan_mtl_lim_read_u32(ro_patched, 0x0cu) == 0xdeadbeefu);
    assert(zizhan_mtl_lim_read_u32(ro_patched, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 3000u);
    assert(zizhan_mtl_lim_read_u32(ro_patched, ZIZHAN_MTL_LIM_OFF_TEX_H2D) == 16384u);
    assert(zizhan_mtl_lim_read_u32(ro_patched, ZIZHAN_MTL_LIM_OFF_TEX_W3D) == 2048u);
    assert(zizhan_mtl_lim_read_u32(ro_patched, ZIZHAN_MTL_LIM_OFF_TEX_CUBE) == 16384u);
    assert(munmap(ro_page, pg) == 0);

    /* Overflowing the internal limits cache (>16 distinct device structs) must stay safe & valid. */
    uint8_t many[24][ZIZHAN_MTL_LIMITS_COPY_BYTES];
    for (unsigned i = 0u; i < 24u; ++i) {
        memset(many[i], 0, ZIZHAN_MTL_LIMITS_COPY_BYTES);
        zizhan_mtl_lim_write_u32(many[i], 0x10u, 0x1000u + i);
        const void *res = zizhan_photos_mtl_limits_resolve(many[i], false);
        assert(res != NULL);
        assert(zizhan_mtl_lim_read_u32(res, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 16384u);
        assert(zizhan_mtl_lim_read_u32(res, ZIZHAN_MTL_LIM_OFF_TEX_H2D) == 16384u);
    }
}

#if defined(__APPLE__)
static uint8_t g_mock_base_limits[ZIZHAN_MTL_LIMITS_COPY_BYTES];
static uint8_t g_mock_tools_limits[ZIZHAN_MTL_LIMITS_COPY_BYTES];
static uint8_t g_mock_override_limits[ZIZHAN_MTL_LIMITS_COPY_BYTES];

static const void *mock_base_limits_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return g_mock_base_limits;
}

static const void *mock_tools_limits_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return g_mock_tools_limits;
}

static const void *mock_override_limits_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return g_mock_override_limits;
}

static id mock_new_tex_imp(id self, SEL _cmd, id desc)
{
    (void)self;
    (void)_cmd;
    return desc;
}

typedef struct {
    id dev_a;
    id dev_b;
} ThreadArg;

static void *concurrent_limits_worker(void *arg)
{
    const ThreadArg *ta = (const ThreadArg *)arg;
    SEL sLim = sel_registerName("limits");
    const void *(*msg_limits)(id, SEL) = (const void *(*)(id, SEL))objc_msgSend;
    for (unsigned iter = 0u; iter < 8000u; ++iter) {
        id target = ((iter & 1u) == 0u) ? ta->dev_a : ta->dev_b;
        const void *lim = msg_limits(target, sLim);
        assert(lim != NULL);
        assert(zizhan_mtl_lim_read_u32(lim, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 16384u);
        assert(zizhan_mtl_lim_read_u32(lim, ZIZHAN_MTL_LIM_OFF_TEX_H2D) == 16384u);
        assert(zizhan_mtl_lim_read_u32(lim, ZIZHAN_MTL_LIM_OFF_TEX_W3D) == 2048u);
        assert(zizhan_mtl_lim_read_u32(lim, ZIZHAN_MTL_LIM_OFF_TEX_CUBE) == 16384u);
    }
    return NULL;
}

static void test_objc_runtime_hierarchy_and_concurrency(void)
{
    memset(g_mock_base_limits, 0, sizeof(g_mock_base_limits));
    memset(g_mock_tools_limits, 0, sizeof(g_mock_tools_limits));
    memset(g_mock_override_limits, 0, sizeof(g_mock_override_limits));
    zizhan_mtl_lim_write_u32(g_mock_base_limits, 0x04u, 0xaabbccddu);
    zizhan_mtl_lim_write_u32(g_mock_override_limits, 0x04u, 0x55667788u);

    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);
    SEL sLim = sel_registerName("limits");
    SEL sTex = sel_registerName("newTextureWithDescriptor:");
    SEL sNew = sel_registerName("new");

    /* 1. T=0 (Tungsten load): MockMTLToolsDevice (has both -limits and -newTextureWithDescriptor:)
     *    and Mock_MTLDevice (has ONLY -limits, NO -newTextureWithDescriptor:) exist, while
     *    MockNativeBridgeMetalDevice has NOT been registered yet! */
    Class toolsCls = objc_allocateClassPair(nsObj, "MockMTLToolsDevice", 0);
    assert(toolsCls != Nil);
    assert(class_addMethod(toolsCls, sLim, (IMP)mock_tools_limits_imp, "r^v16@0:8"));
    assert(class_addMethod(toolsCls, sTex, (IMP)mock_new_tex_imp, "@24@0:8@16"));
    objc_registerClassPair(toolsCls);

    Class baseCls = objc_allocateClassPair(nsObj, "Mock_MTLDevice", 0);
    assert(baseCls != Nil);
    assert(class_addMethod(baseCls, sLim, (IMP)mock_base_limits_imp, "r^v16@0:8"));
    objc_registerClassPair(baseCls);

    const char *const phase1_names[] = {
        "MockMTLToolsDevice",
        "MockNativeBridgeMetalDevice",
        "Mock_MTLDevice",
    };
    const uint32_t h1 = zizhan_photos_patch_mtl_limits_names(phase1_names, 3u, false);
    assert(h1 == 2u); /* Both MockMTLToolsDevice AND Mock_MTLDevice hooked independently! */

    /* 2. T=9s (MTLCreateSystemDefaultDevice): MockNativeBridgeMetalDevice is dynamically allocated
     *    inheriting -limits from Mock_MTLDevice, plus a second class overriding -limits. */
    Class nbCls = objc_allocateClassPair(baseCls, "MockNativeBridgeMetalDevice", 0);
    assert(nbCls != Nil);
    assert(class_addMethod(nbCls, sTex, (IMP)mock_new_tex_imp, "@24@0:8@16"));
    objc_registerClassPair(nbCls);

    Class ovrCls = objc_allocateClassPair(baseCls, "MockOverrideMetalDevice", 0);
    assert(ovrCls != Nil);
    assert(class_addMethod(ovrCls, sLim, (IMP)mock_override_limits_imp, "r^v16@0:8"));
    objc_registerClassPair(ovrCls);

    /* Re-running patch must NOT double-swizzle inherited MockNativeBridgeMetalDevice Method,
     * and MUST cleanly hook MockOverrideMetalDevice's distinct Method in its own slot. */
    const char *const phase2_names[] = {
        "MockMTLToolsDevice",
        "MockNativeBridgeMetalDevice",
        "Mock_MTLDevice",
        "MockOverrideMetalDevice",
    };
    const uint32_t h2 = zizhan_photos_patch_mtl_limits_names(phase2_names, 4u, false);
    assert(h2 == 4u);

    id (*msg_new)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    const void *(*msg_limits)(id, SEL) = (const void *(*)(id, SEL))objc_msgSend;
    void (*msg_release)(id, SEL) = (void (*)(id, SEL))objc_msgSend;

    id nbDev = msg_new((id)nbCls, sNew);
    id ovrDev = msg_new((id)ovrCls, sNew);
    assert(nbDev != nil && ovrDev != nil);

    const void *nbLim = msg_limits(nbDev, sLim);
    assert(nbLim != NULL);
    assert(zizhan_mtl_lim_read_u32(nbLim, 0x04u) == 0xaabbccddu);
    assert(zizhan_mtl_lim_read_u32(nbLim, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 16384u);
    assert(zizhan_mtl_lim_read_u32(nbLim, ZIZHAN_MTL_LIM_OFF_TEX_H2D) == 16384u);
    assert(zizhan_mtl_lim_read_u32(nbLim, ZIZHAN_MTL_LIM_OFF_TEX_W3D) == 2048u);

    const void *ovrLim = msg_limits(ovrDev, sLim);
    assert(ovrLim != NULL);
    assert(zizhan_mtl_lim_read_u32(ovrLim, 0x04u) == 0x55667788u);
    assert(zizhan_mtl_lim_read_u32(ovrLim, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 16384u);

    /* 3. 8-thread concurrent stress test across inherited and overridden device instances. */
    pthread_t tids[8];
    ThreadArg ta = { nbDev, ovrDev };
    for (unsigned i = 0u; i < 8u; ++i) {
        assert(pthread_create(&tids[i], NULL, concurrent_limits_worker, &ta) == 0);
    }
    for (unsigned i = 0u; i < 8u; ++i) {
        assert(pthread_join(tids[i], NULL) == 0);
    }

    SEL sRel = sel_registerName("release");
    msg_release(nbDev, sRel);
    msg_release(ovrDev, sRel);
}

static signed char mock_vk_yes(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 1;
}

static uint64_t mock_vk_types_all(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 0x3fu;
}

static signed char mock_pu_can_perform_yes(id self, SEL _cmd, signed char en, id a, id b)
{
    (void)self;
    (void)_cmd;
    (void)a;
    (void)b;
    return en;
}

static void test_objc_runtime_vk_mps_guard(void)
{
    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);

    Class vkCls = objc_allocateClassPair(nsObj, "MockVKCImageAnalyzer", 0);
    assert(vkCls != Nil);
    Class vkMeta = object_getClass((id)vkCls);
    SEL sDevSup = sel_registerName("deviceSupportsImageAnalysis");
    SEL sTypes = sel_registerName("supportedAnalysisTypes");
    assert(class_addMethod(vkMeta, sDevSup, (IMP)mock_vk_yes, "c16@0:8"));
    assert(class_addMethod(vkMeta, sTypes, (IMP)mock_vk_types_all, "Q16@0:8"));
    objc_registerClassPair(vkCls);

    Class puCls = objc_allocateClassPair(nsObj, "MockPUOneUpVisualImageAnalyzingController", 0);
    assert(puCls != Nil);
    Class puMeta = object_getClass((id)puCls);
    SEL sCan = sel_registerName("canPerformAnalysisWithEnabled:browsingViewModel:assetViewModel:");
    assert(class_addMethod(puMeta, sCan, (IMP)mock_pu_can_perform_yes, "c40@0:8c16@24@32"));
    objc_registerClassPair(puCls);

    signed char (*msg_bool0)(id, SEL) = (signed char (*)(id, SEL))objc_msgSend;
    uint64_t (*msg_u64_0)(id, SEL) = (uint64_t (*)(id, SEL))objc_msgSend;
    signed char (*msg_can)(id, SEL, signed char, id, id) =
        (signed char (*)(id, SEL, signed char, id, id))objc_msgSend;

    /* Pre-guard baseline returns YES / 0x3f. */
    assert(msg_bool0((id)vkCls, sDevSup) == 1);
    assert(msg_u64_0((id)vkCls, sTypes) == 0x3fu);
    assert(msg_can((id)puCls, sCan, 1, nil, nil) == 1);

    const ZizhanPhotosVkGuardSpec specs[] = {
        { "MockVKCImageAnalyzer", "deviceSupportsImageAnalysis", false },
        { "MockVKCImageAnalyzer", "supportedAnalysisTypes", true },
        { "MockMissingRemoveBgHandler", "isSupported", false },
        { "MockPUOneUpVisualImageAnalyzingController",
          "canPerformAnalysisWithEnabled:browsingViewModel:assetViewModel:", false },
    };
    assert(zizhan_photos_patch_vk_mps_guard_specs(specs, 4u, false) == 3u);
    /* Second pass must be idempotent. */
    assert(zizhan_photos_patch_vk_mps_guard_specs(specs, 4u, false) == 3u);

    /* Post-guard: all VisionKit/MediaAnalysis entrypoints gracefully report unsupported. */
    assert(msg_bool0((id)vkCls, sDevSup) == 0);
    assert(msg_u64_0((id)vkCls, sTypes) == 0u);
    assert(msg_can((id)puCls, sCan, 1, nil, nil) == 0);
    /* Empty/NULL spec safety (DU-184) */
    assert(zizhan_photos_patch_vk_mps_guard_specs(NULL, 0u, false) == 0u);
    assert(zizhan_photos_patch_mtl_limits_names(NULL, 0u, false) == 0u);
}

/* DU-259: Concurrent hook installation + limits/VisionKit dispatch stress test. */
typedef struct {
    Class race_cls;
    id race_dev;
    Class vk_cls;
} Du259RaceArg;

static uint8_t g_mock_du259_limits[ZIZHAN_MTL_LIMITS_COPY_BYTES];

static const void *mock_du259_limits_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return g_mock_du259_limits;
}

static void *du259_race_installer_worker(void *arg)
{
    const Du259RaceArg *ra = (const Du259RaceArg *)arg;
    const char *const names[] = { "MockDu259RaceDevice" };
    const ZizhanPhotosVkGuardSpec specs[] = {
        { "MockVKCImageAnalyzer", "deviceSupportsImageAnalysis", false },
        { "MockVKCImageAnalyzer", "supportedAnalysisTypes", true },
    };
    SEL sLim = sel_registerName("limits");
    SEL sDevSup = sel_registerName("deviceSupportsImageAnalysis");
    const void *(*msg_limits)(id, SEL) = (const void *(*)(id, SEL))objc_msgSend;
    signed char (*msg_bool0)(id, SEL) = (signed char (*)(id, SEL))objc_msgSend;

    for (unsigned i = 0u; i < 4000u; ++i) {
        if ((i & 7u) == 0u) {
            assert(zizhan_photos_patch_mtl_limits_names(names, 1u, false) == 1u);
            assert(zizhan_photos_patch_vk_mps_guard_specs(specs, 2u, false) == 2u);
        }
        const void *lim = msg_limits(ra->race_dev, sLim);
        assert(lim != NULL);
        assert(zizhan_mtl_lim_read_u32(lim, 0x08u) == 0xcafebabeu);
        assert(zizhan_mtl_lim_read_u32(lim, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 16384u);
        assert(msg_bool0((id)ra->vk_cls, sDevSup) == 0);
    }
    return NULL;
}

static void test_du259_concurrent_hook_install_and_calls(void)
{
    memset(g_mock_du259_limits, 0, sizeof(g_mock_du259_limits));
    zizhan_mtl_lim_write_u32(g_mock_du259_limits, 0x08u, 0xcafebabeu);

    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);
    Class raceCls = objc_allocateClassPair(nsObj, "MockDu259RaceDevice", 0);
    assert(raceCls != Nil);
    SEL sLim = sel_registerName("limits");
    assert(class_addMethod(raceCls, sLim, (IMP)mock_du259_limits_imp, "r^v16@0:8"));
    objc_registerClassPair(raceCls);

    id (*msg_new)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    void (*msg_release)(id, SEL) = (void (*)(id, SEL))objc_msgSend;
    id raceDev = msg_new((id)raceCls, sel_registerName("new"));
    assert(raceDev != nil);

    Class vkCls = objc_lookUpClass("MockVKCImageAnalyzer");
    assert(vkCls != Nil);
    Du259RaceArg ra = { raceCls, raceDev, vkCls };
    pthread_t tids[8];
    for (unsigned i = 0u; i < 8u; ++i) {
        assert(pthread_create(&tids[i], NULL, du259_race_installer_worker, &ra) == 0);
    }
    for (unsigned i = 0u; i < 8u; ++i) {
        assert(pthread_join(tids[i], NULL) == 0);
    }
    msg_release(raceDev, sel_registerName("release"));
}

static id mock_arch_nil_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return nil;
}

static const char *mock_unknown_utf8(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return "Unknown";
}

static id mock_unknown_name(id self, SEL _cmd)
{
    (void)_cmd;
    return self;
}

static id mock_arch_unknown_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    static id s_unk = nil;
    if (!s_unk) {
        Class nsObj = objc_getClass("NSObject");
        Class uCls = objc_allocateClassPair(nsObj, "MockUnknownArchObj", 0);
        if (uCls) {
            class_addMethod(uCls, sel_registerName("name"), (IMP)mock_unknown_name, "@16@0:8");
            class_addMethod(uCls, sel_registerName("UTF8String"), (IMP)mock_unknown_utf8, "*16@0:8");
            objc_registerClassPair(uCls);
            s_unk = ((id (*)(id, SEL))objc_msgSend)((id)uCls, sel_registerName("new"));
        }
    }
    return s_unk;
}

static id mock_arch_passthrough_imp(id self, SEL _cmd)
{
    (void)_cmd;
    return self; /* non-nil sentinel */
}

static void test_du413_mtl_architecture_fallback_guard(void)
{
    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);
    SEL sArch = sel_registerName("architecture");
    SEL sNew = sel_registerName("new");
    SEL sRel = sel_registerName("release");

    /* Mock device returning nil architecture -> guard must supply fallback (when MTLArchitecture exists)
     * and never crash when MTLArchitecture is absent. */
    Class nilCls = objc_allocateClassPair(nsObj, "MockNilArchDevice", 0);
    assert(nilCls != Nil);
    assert(class_addMethod(nilCls, sArch, (IMP)mock_arch_nil_imp, "@16@0:8"));
    objc_registerClassPair(nilCls);

    /* Mock device returning non-nil architecture -> guard must preserve original object verbatim. */
    Class okCls = objc_allocateClassPair(nsObj, "MockOkArchDevice", 0);
    assert(okCls != Nil);
    assert(class_addMethod(okCls, sArch, (IMP)mock_arch_passthrough_imp, "@16@0:8"));
    objc_registerClassPair(okCls);

    /* Mock device returning "Unknown" architecture name -> must also upgrade to applegpu_g9p fallback. */
    Class unkCls = objc_allocateClassPair(nsObj, "MockUnknownArchDevice", 0);
    assert(unkCls != Nil);
    assert(class_addMethod(unkCls, sArch, (IMP)mock_arch_unknown_imp, "@16@0:8"));
    objc_registerClassPair(unkCls);

    const char *names[3] = { "MockNilArchDevice", "MockOkArchDevice", "MockUnknownArchDevice" };
    assert(zizhan_mtl_patch_architecture_names(names, 3u, false) == 3u);
    /* Idempotent second install */
    assert(zizhan_mtl_patch_architecture_names(names, 3u, false) == 3u);

    id (*msg0)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    void (*msg_rel)(id, SEL) = (void (*)(id, SEL))objc_msgSend;
    id nilDev = msg0((id)nilCls, sNew);
    id okDev = msg0((id)okCls, sNew);
    id unkDev = msg0((id)unkCls, sNew);
    assert(nilDev != nil && okDev != nil && unkDev != nil);

    /* Non-nil original is always preserved untouched */
    assert(msg0(okDev, sArch) == okDev);
    /* If Metal.framework is loaded (MTLArchitecture class present), both nil & Unknown return non-Unknown fallback */
    id got = msg0(nilDev, sArch);
    id gotUnk = msg0(unkDev, sArch);
    if (objc_lookUpClass("MTLArchitecture") != Nil) {
        assert(got != nil && gotUnk != nil);
        assert(zizhan_mtl_arch_is_valid(got));
        assert(zizhan_mtl_arch_is_valid(gotUnk));
    }
    msg_rel(unkDev, sRel);
    msg_rel(nilDev, sRel);
    msg_rel(okDev, sRel);
}

static uint64_t mock_ws_zero_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 0ull;
}

static uint64_t mock_ws_512m_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 512ull << 20;
}

static void test_du433_mtl_workset_fallback_guard(void)
{
    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);
    SEL sWs = sel_registerName("recommendedMaxWorkingSetSize");
    SEL sNew = sel_registerName("new");
    SEL sRel = sel_registerName("release");

    Class zCls = objc_allocateClassPair(nsObj, "MockZeroWsDevice", 0);
    assert(zCls != Nil);
    assert(class_addMethod(zCls, sWs, (IMP)mock_ws_zero_imp, "Q16@0:8"));
    objc_registerClassPair(zCls);

    Class okCls = objc_allocateClassPair(nsObj, "MockOkWsDevice", 0);
    assert(okCls != Nil);
    assert(class_addMethod(okCls, sWs, (IMP)mock_ws_512m_imp, "Q16@0:8"));
    objc_registerClassPair(okCls);

    assert(zizhan_mtl_hook_workset_class(zCls, false));
    assert(zizhan_mtl_hook_workset_class(okCls, false));
    assert(zizhan_mtl_hook_workset_class(zCls, false)); /* idempotent */

    id (*msg_new)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    uint64_t (*msg_u64)(id, SEL) = (uint64_t (*)(id, SEL))objc_msgSend;
    void (*msg_rel)(id, SEL) = (void (*)(id, SEL))objc_msgSend;

    id zDev = msg_new((id)zCls, sNew);
    id okDev = msg_new((id)okCls, sNew);
    assert(zDev != nil && okDev != nil);
    assert(msg_u64(zDev, sWs) == (256ull << 20));
    assert(msg_u64(okDev, sWs) == (512ull << 20));
    msg_rel(zDev, sRel);
    msg_rel(okDev, sRel);
}
static signed char mock_uma_no_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 0;
}

static void test_du480_mtl_max_buffer_and_uma_guard(void)
{
    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);
    SEL sMb = sel_registerName("maxBufferLength");
    SEL sUma = sel_registerName("hasUnifiedMemory");
    SEL sNew = sel_registerName("new");
    SEL sRel = sel_registerName("release");

    Class zCls = objc_allocateClassPair(nsObj, "MockZeroBufDevice", 0);
    assert(zCls != Nil);
    assert(class_addMethod(zCls, sMb, (IMP)mock_ws_zero_imp, "Q16@0:8"));
    assert(class_addMethod(zCls, sUma, (IMP)mock_uma_no_imp, "c16@0:8"));
    SEL sTg = sel_registerName("maxThreadgroupMemoryLength");
    assert(class_addMethod(zCls, sTg, (IMP)mock_ws_zero_imp, "Q16@0:8"));
    objc_registerClassPair(zCls);

    Class okCls = objc_allocateClassPair(nsObj, "MockOkBufDevice", 0);
    assert(okCls != Nil);
    assert(class_addMethod(okCls, sMb, (IMP)mock_ws_512m_imp, "Q16@0:8"));
    assert(class_addMethod(okCls, sTg, (IMP)mock_ws_512m_imp, "Q16@0:8"));
    objc_registerClassPair(okCls);

    assert(zizhan_mtl_hook_max_buffer_and_uma_class(zCls, false));
    assert(zizhan_mtl_hook_max_buffer_and_uma_class(okCls, false));
    assert(zizhan_mtl_hook_max_buffer_and_uma_class(zCls, false)); /* idempotent */

    id (*msg_new)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    uint64_t (*msg_u64)(id, SEL) = (uint64_t (*)(id, SEL))objc_msgSend;
    signed char (*msg_bool)(id, SEL) = (signed char (*)(id, SEL))objc_msgSend;
    void (*msg_rel)(id, SEL) = (void (*)(id, SEL))objc_msgSend;

    id zDev = msg_new((id)zCls, sNew);
    id okDev = msg_new((id)okCls, sNew);
    assert(zDev != nil && okDev != nil);
    assert(msg_u64(zDev, sMb) == (256ull << 20));
    assert(msg_bool(zDev, sUma) == 1);
    assert(msg_u64(zDev, sTg) == 32768ull);
    assert(msg_u64(okDev, sMb) == (512ull << 20));
    assert(msg_u64(okDev, sTg) == (512ull << 20));
    msg_rel(zDev, sRel);
    msg_rel(okDev, sRel);
}

static void test_du565_du566_workset_add_and_mps_kernel_guard(void)
{
    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);
    SEL sWs = sel_registerName("recommendedMaxWorkingSetSize");
    SEL sNew = sel_registerName("new");
    SEL sRel = sel_registerName("release");
    id (*msg_new)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    uint64_t (*msg_u64)(id, SEL) = (uint64_t (*)(id, SEL))objc_msgSend;
    void (*msg_rel)(id, SEL) = (void (*)(id, SEL))objc_msgSend;

    /* DU-566: Base class lacking -recommendedMaxWorkingSetSize (like iOS _MTLDevice)
     * receives it via class_addMethod and subclass inherits 256 MiB cleanly. */
    Class noWsBase = objc_allocateClassPair(nsObj, "MockNoWsBaseDevice", 0);
    assert(noWsBase != Nil);
    objc_registerClassPair(noWsBase);
    Class noWsSub = objc_allocateClassPair(noWsBase, "MockNoWsSubDevice", 0);
    assert(noWsSub != Nil);
    objc_registerClassPair(noWsSub);

    assert(class_getInstanceMethod(noWsBase, sWs) == NULL);
    assert(zizhan_mtl_hook_workset_class(noWsBase, false));
    assert(zizhan_mtl_hook_workset_class(noWsBase, false)); /* idempotent */
    id subDev = msg_new((id)noWsSub, sNew);
    assert(subDev != nil);
    assert(msg_u64(subDev, sWs) == (256ull << 20));
    msg_rel(subDev, sRel);

    /* DU-565: Real macOS MetalPerformanceShaders MPSKernel / MPSCNNPoolingMax initWithDevice:
     * must return nil (NOT MPSKernel.mm:60 SIGABRT) for unsupported Turnip/mock Metal devices. */
    void *mpsHandle = dlopen(
        "/System/Library/Frameworks/MetalPerformanceShaders.framework/MetalPerformanceShaders",
        RTLD_NOW | RTLD_GLOBAL);
    if (mpsHandle && objc_lookUpClass("MPSKernel") != Nil) {
        assert(zizhan_mps_patch_kernel_init_guard(false));
        assert(zizhan_mps_patch_kernel_init_guard(false)); /* idempotent */

        Class badDevCls = objc_allocateClassPair(nsObj, "MockUnsupportedMpsDevice", 0);
        assert(badDevCls != Nil);
        objc_registerClassPair(badDevCls);
        id badDev = msg_new((id)badDevCls, sNew);
        assert(badDev != nil);
        assert(zizhan_mps_device_is_unsupported(badDev));

        Class kernelCls = objc_lookUpClass("MPSKernel");
        id allocObj = msg_new((id)kernelCls, sel_registerName("alloc"));
        assert(allocObj != nil);
        id (*msg_init_dev)(id, SEL, id) = (id (*)(id, SEL, id))objc_msgSend;
        id initRes = msg_init_dev(allocObj, sel_registerName("initWithDevice:"), badDev);
        assert(initRes == nil);

        /* Also verify real MPSCNNPoolingMax designated initializer chains through MPSKernel
         * and returns nil cleanly instead of MPSKernel.mm:60 SIGABRT! */
        Class poolCls = objc_lookUpClass("MPSCNNPoolingMax");
        if (poolCls) {
            id allocPool = msg_new((id)poolCls, sel_registerName("alloc"));
            assert(allocPool != nil);
            id (*msg_init_pool)(id, SEL, id, uint64_t, uint64_t, uint64_t, uint64_t) =
                (id (*)(id, SEL, id, uint64_t, uint64_t, uint64_t, uint64_t))objc_msgSend;
            id poolRes = msg_init_pool(
                allocPool,
                sel_registerName("initWithDevice:kernelWidth:kernelHeight:strideInPixelsX:strideInPixelsY:"),
                badDev, 2u, 2u, 2u, 2u);
            assert(poolRes == nil);
        }
        msg_rel(badDev, sRel);

        /* Passing nil device also returns nil without aborting */
        id allocObj2 = msg_new((id)kernelCls, sel_registerName("alloc"));
        assert(allocObj2 != nil);
        id initRes2 = msg_init_dev(allocObj2, sel_registerName("initWithDevice:"), nil);
        assert(initRes2 == nil);

        /* DU-571: Verify copyWithZone:device: guard returns nil for unsupported device */
        SEL sCopyZone = sel_registerName("copyWithZone:device:");
        Method mCopyZone = class_getInstanceMethod(kernelCls, sCopyZone);
        if (mCopyZone) {
            assert(method_getImplementation(mCopyZone) == (IMP)zizhan_mps_kernel_copy_zone_device_imp);
        }

        /* DU-594: Verify MPSImage & MPSNDArray unsupported-device guards return nil cleanly */
        id badDev2 = msg_new((id)badDevCls, sNew);
        assert(badDev2 != nil);
        id (*msg_init_dd)(id, SEL, id, id) = (id (*)(id, SEL, id, id))objc_msgSend;
        Class imgCls = objc_lookUpClass("MPSImage");
        if (imgCls) {
            id allocImg = msg_new((id)imgCls, sel_registerName("alloc"));
            assert(allocImg != nil);
            id imgRes = msg_init_dd(allocImg, sel_registerName("initWithDevice:imageDescriptor:"), badDev2, nil);
            assert(imgRes == nil);
        }
        Class ndCls = objc_lookUpClass("MPSNDArray");
        if (ndCls) {
            id allocNd = msg_new((id)ndCls, sel_registerName("alloc"));
            assert(allocNd != nil);
            id ndRes = msg_init_dd(allocNd, sel_registerName("initWithDevice:descriptor:"), badDev2, nil);
            assert(ndRes == nil);
        }
        msg_rel(badDev2, sRel);
    }
}
static uint8_t g_p81_super_limits[ZIZHAN_MTL_LIMITS_COPY_BYTES];
static unsigned g_p81_super_lim_calls;
static unsigned g_p81_super_arch_calls;
static Class g_p81_super_base_cls;

static const void *p81_base_limits_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    g_p81_super_lim_calls++;
    return g_p81_super_limits;
}

static const void *p81_sub_limits_super_imp(id self, SEL _cmd)
{
    struct objc_super sup = { self, g_p81_super_base_cls };
    return ((const void *(*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, _cmd);
}

static id p81_base_arch_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    g_p81_super_arch_calls++;
    return nil;
}

static id p81_sub_arch_super_imp(id self, SEL _cmd)
{
    struct objc_super sup = { self, g_p81_super_base_cls };
    return ((id (*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, _cmd);
}

static uint64_t p81_base_u64_zero_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return 0ull;
}

static uint64_t p81_sub_u64_super_imp(id self, SEL _cmd)
{
    struct objc_super sup = { self, g_p81_super_base_cls };
    return ((uint64_t (*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, _cmd);
}

static void test_phase81_super_call_no_recursion(void)
{
    /* Phase 81 regression: hooking both base and overriding subclass whose IMP calls [super ...]
     * must dispatch via per-slot trampolines without infinite stack-overflow recursion! */
    memset(g_p81_super_limits, 0, sizeof(g_p81_super_limits));
    zizhan_mtl_lim_write_u32(g_p81_super_limits, 0x08u, 0xcafebabeu);
    g_p81_super_lim_calls = 0u;
    g_p81_super_arch_calls = 0u;

    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);
    SEL sLim = sel_registerName("limits");
    SEL sArch = sel_registerName("architecture");
    SEL sWs = sel_registerName("recommendedMaxWorkingSetSize");
    SEL sMb = sel_registerName("maxBufferLength");
    SEL sTg = sel_registerName("maxThreadgroupMemoryLength");

    Class baseCls = objc_allocateClassPair(nsObj, "P81SuperBaseMTLDevice", 0);
    assert(baseCls != Nil);
    assert(class_addMethod(baseCls, sLim, (IMP)p81_base_limits_imp, "r^v16@0:8"));
    assert(class_addMethod(baseCls, sArch, (IMP)p81_base_arch_imp, "@16@0:8"));
    assert(class_addMethod(baseCls, sWs, (IMP)p81_base_u64_zero_imp, "Q16@0:8"));
    assert(class_addMethod(baseCls, sMb, (IMP)p81_base_u64_zero_imp, "Q16@0:8"));
    assert(class_addMethod(baseCls, sTg, (IMP)p81_base_u64_zero_imp, "Q16@0:8"));
    objc_registerClassPair(baseCls);
    g_p81_super_base_cls = baseCls;

    Class subCls = objc_allocateClassPair(baseCls, "P81SuperSubMTLDevice", 0);
    assert(subCls != Nil);
    assert(class_addMethod(subCls, sLim, (IMP)p81_sub_limits_super_imp, "r^v16@0:8"));
    assert(class_addMethod(subCls, sArch, (IMP)p81_sub_arch_super_imp, "@16@0:8"));
    assert(class_addMethod(subCls, sWs, (IMP)p81_sub_u64_super_imp, "Q16@0:8"));
    assert(class_addMethod(subCls, sMb, (IMP)p81_sub_u64_super_imp, "Q16@0:8"));
    assert(class_addMethod(subCls, sTg, (IMP)p81_sub_u64_super_imp, "Q16@0:8"));
    objc_registerClassPair(subCls);

    assert(zizhan_photos_hook_mtl_limits_class(baseCls, false));
    assert(zizhan_photos_hook_mtl_limits_class(subCls, false));
    assert(zizhan_mtl_hook_architecture_class(baseCls, false));
    assert(zizhan_mtl_hook_architecture_class(subCls, false));
    assert(zizhan_mtl_hook_workset_class(baseCls, false));
    assert(zizhan_mtl_hook_workset_class(subCls, false));
    assert(zizhan_mtl_hook_max_buffer_and_uma_class(baseCls, false));
    assert(zizhan_mtl_hook_max_buffer_and_uma_class(subCls, false));

    id (*msg_new)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    void (*msg_rel)(id, SEL) = (void (*)(id, SEL))objc_msgSend;
    id subObj = msg_new((id)subCls, sel_registerName("new"));
    assert(subObj != nil);

    const void *lim = ((const void *(*)(id, SEL))objc_msgSend)(subObj, sLim);
    assert(lim != NULL);
    assert(g_p81_super_lim_calls == 1u);
    assert(zizhan_mtl_lim_read_u32(lim, 0x08u) == 0xcafebabeu);
    assert(zizhan_mtl_lim_read_u32(lim, ZIZHAN_MTL_LIM_OFF_TEX_W2D) == 16384u);

    id arch = ((id (*)(id, SEL))objc_msgSend)(subObj, sArch);
    assert(g_p81_super_arch_calls == 1u);
    (void)arch;

    assert(((uint64_t (*)(id, SEL))objc_msgSend)(subObj, sWs) == (256ull << 20));
    assert(((uint64_t (*)(id, SEL))objc_msgSend)(subObj, sMb) == (256ull << 20));
    assert(((uint64_t (*)(id, SEL))objc_msgSend)(subObj, sTg) == 32768ull);

    msg_rel(subObj, sel_registerName("release"));
}

static id g_uat44_owner_dev = nil;

static id mock_uat44_owner_device_imp(id self, SEL _cmd)
{
    (void)self;
    (void)_cmd;
    return g_uat44_owner_dev;
}

static void test_uat44_extended_mps_bypass_guards(void)
{
    Class nsObj = objc_getClass("NSObject");
    assert(nsObj != Nil);
    SEL sNew = sel_registerName("new");
    SEL sAlloc = sel_registerName("alloc");
    SEL sRel = sel_registerName("release");
    id (*msg0)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    id (*msg1)(id, SEL, id) = (id (*)(id, SEL, id))objc_msgSend;
    id (*msg2)(id, SEL, id, id) = (id (*)(id, SEL, id, id))objc_msgSend;
    id (*msg_id_u64)(id, SEL, id, uint64_t) = (id (*)(id, SEL, id, uint64_t))objc_msgSend;
    id (*msg_id_u64_u64)(id, SEL, id, uint64_t, uint64_t) = (id (*)(id, SEL, id, uint64_t, uint64_t))objc_msgSend;
    id (*msg_id_id_u64)(id, SEL, id, id, uint64_t) = (id (*)(id, SEL, id, id, uint64_t))objc_msgSend;
    id (*msg_id_u64_id)(id, SEL, id, uint64_t, id) = (id (*)(id, SEL, id, uint64_t, id))objc_msgSend;
    id (*msg_id_id_sc)(id, SEL, id, id, signed char) = (id (*)(id, SEL, id, id, signed char))objc_msgSend;
    id (*msg_id_dbl)(id, SEL, id, double) = (id (*)(id, SEL, id, double))objc_msgSend;
    id (*msg_u32_id)(id, SEL, uint32_t, id) = (id (*)(id, SEL, uint32_t, id))objc_msgSend;
    void (*msg_void2)(id, SEL, id, id) = (void (*)(id, SEL, id, id))objc_msgSend;
    void (*msg_rel)(id, SEL) = (void (*)(id, SEL))objc_msgSend;

    Class badDevCls = objc_lookUpClass("MockUnsupportedMpsDevice");
    assert(badDevCls != Nil);
    id badDev = msg0((id)badDevCls, sNew);
    assert(badDev != nil);
    g_uat44_owner_dev = badDev;

    Class ownerCls = objc_allocateClassPair(nsObj, "MockUnsupportedMpsOwner", 0);
    assert(ownerCls != Nil);
    assert(class_addMethod(ownerCls, sel_registerName("device"), (IMP)mock_uat44_owner_device_imp, "@16@0:8"));
    objc_registerClassPair(ownerCls);
    id badOwner = msg0((id)ownerCls, sNew);
    assert(badOwner != nil);

    assert(zizhan_mps_owner_device_is_unsupported(nil));
    assert(zizhan_mps_owner_device_is_unsupported(badOwner));

    if (objc_lookUpClass("MPSKernel") != Nil) {
        /* 1. MPSImage texture initializers (CoreImage / MediaAnalysis bypass path) */
        Class imgCls = objc_lookUpClass("MPSImage");
        if (imgCls) {
            assert(msg_id_u64(msg0((id)imgCls, sAlloc), sel_registerName("initWithTexture:featureChannels:"), badOwner, 4u) == nil);
            assert(msg_id_u64_u64(msg0((id)imgCls, sAlloc),
                                  sel_registerName("initWithTexture:featureChannels:featureChannelsLayout:"),
                                  badOwner, 4u, 0u) == nil);
        }

        /* 2. MPSTemporaryImage class factories & prefetch (directly imported by 22H374 CoreImage/MediaAnalysis) */
        Class tmpImgCls = objc_lookUpClass("MPSTemporaryImage");
        if (tmpImgCls) {
            assert(msg2((id)tmpImgCls, sel_registerName("temporaryImageWithCommandBuffer:imageDescriptor:"), badOwner, nil) == nil);
            assert(msg2((id)tmpImgCls, sel_registerName("temporaryImageWithCommandBuffer:textureDescriptor:"), badOwner, nil) == nil);
            assert(msg_id_id_u64((id)tmpImgCls,
                                 sel_registerName("temporaryImageWithCommandBuffer:textureDescriptor:featureChannels:"),
                                 badOwner, nil, 4u) == nil);
            msg_void2((id)tmpImgCls, sel_registerName("prefetchStorageWithCommandBuffer:imageDescriptorList:"), badOwner, nil);
        }

        /* 3. MPSMatrix / MPSTemporaryMatrix / MPSVector / MPSTemporaryVector */
        Class matCls = objc_lookUpClass("MPSMatrix");
        if (matCls) {
            assert(msg2(msg0((id)matCls, sAlloc), sel_registerName("initWithDevice:descriptor:"), badDev, nil) == nil);
            assert(msg2(msg0((id)matCls, sAlloc), sel_registerName("initWithBuffer:descriptor:"), badOwner, nil) == nil);
            assert(msg_id_u64_id(msg0((id)matCls, sAlloc), sel_registerName("initWithBuffer:offset:descriptor:"), badOwner, 0u, nil) == nil);
        }
        Class tmpMatCls = objc_lookUpClass("MPSTemporaryMatrix");
        if (tmpMatCls) {
            assert(msg2((id)tmpMatCls, sel_registerName("temporaryMatrixWithCommandBuffer:matrixDescriptor:"), badOwner, nil) == nil);
            assert(msg2(msg0((id)tmpMatCls, sAlloc), sel_registerName("initWithCommandBuffer:matrixDescriptor:"), badOwner, nil) == nil);
        }
        Class vecCls = objc_lookUpClass("MPSVector");
        if (vecCls) {
            assert(msg2(msg0((id)vecCls, sAlloc), sel_registerName("initWithDevice:descriptor:"), badDev, nil) == nil);
            assert(msg2(msg0((id)vecCls, sAlloc), sel_registerName("initWithBuffer:descriptor:"), badOwner, nil) == nil);
            assert(msg_id_u64_id(msg0((id)vecCls, sAlloc), sel_registerName("initWithBuffer:offset:descriptor:"), badOwner, 0u, nil) == nil);
        }
        Class tmpVecCls = objc_lookUpClass("MPSTemporaryVector");
        if (tmpVecCls) {
            assert(msg2((id)tmpVecCls, sel_registerName("temporaryVectorWithCommandBuffer:descriptor:"), badOwner, nil) == nil);
            assert(msg2(msg0((id)tmpVecCls, sAlloc), sel_registerName("initWithCommandBuffer:descriptor:"), badOwner, nil) == nil);
        }

        /* 4. MPSNDArray / MPSTemporaryNDArray additional bypass initializers */
        Class ndCls = objc_lookUpClass("MPSNDArray");
        if (ndCls) {
            assert(msg_id_id_sc(msg0((id)ndCls, sAlloc), sel_registerName("initWithDevice:descriptor:isTextureBacked:"), badDev, nil, 0) == nil);
            assert(msg_id_dbl(msg0((id)ndCls, sAlloc), sel_registerName("initWithDevice:scalar:"), badDev, 1.0) == nil);
            assert(msg2(msg0((id)ndCls, sAlloc), sel_registerName("initWithDevice:matrix:"), badDev, nil) == nil);
            assert(msg2(msg0((id)ndCls, sAlloc), sel_registerName("initWithBuffer:descriptor:"), badOwner, nil) == nil);
            assert(msg_id_u64_id(msg0((id)ndCls, sAlloc), sel_registerName("initWithBuffer:offset:descriptor:"), badOwner, 0u, nil) == nil);
        }
        Class tmpNdCls = objc_lookUpClass("MPSTemporaryNDArray");
        if (tmpNdCls) {
            assert(msg2((id)tmpNdCls, sel_registerName("temporaryNDArrayWithCommandBuffer:descriptor:"), badOwner, nil) == nil);
            assert(msg2(msg0((id)tmpNdCls, sAlloc), sel_registerName("initWithCommandBuffer:descriptor:"), badOwner, nil) == nil);
        }

        /* 5. MPSCommandBuffer / MPSAccelerationStructureGroup / MPSSVGFDenoiser */
        Class cbCls = objc_lookUpClass("MPSCommandBuffer");
        if (cbCls) {
            assert(msg1((id)cbCls, sel_registerName("commandBufferWithCommandBuffer:"), badOwner) == nil);
            assert(msg1(msg0((id)cbCls, sAlloc), sel_registerName("initWithCommandBuffer:"), badOwner) == nil);
        }
        Class grpCls = objc_lookUpClass("MPSAccelerationStructureGroup");
        if (grpCls) {
            assert(msg1(msg0((id)grpCls, sAlloc), sel_registerName("initWithDevice:"), badDev) == nil);
            assert(msg_id_u64(msg0((id)grpCls, sAlloc), sel_registerName("initWithDevice:storageMode:"), badDev, 0u) == nil);
        }
        Class svgfCls = objc_lookUpClass("MPSSVGFDenoiser");
        if (svgfCls) {
            assert(msg1(msg0((id)svgfCls, sAlloc), sel_registerName("initWithDevice:"), badDev) == nil);
        }

        /* 6. Late-loaded MetalPerformanceShadersGraph: bitmask must pick up MPSGraphDevice after MPSKernel was already hooked! */
        void *mpsgHandle = dlopen(
            "/System/Library/Frameworks/MetalPerformanceShadersGraph.framework/MetalPerformanceShadersGraph",
            RTLD_NOW | RTLD_GLOBAL);
        if (mpsgHandle && objc_lookUpClass("MPSGraphDevice") != Nil) {
            assert(zizhan_mps_patch_kernel_init_guard(false));
            assert((zizhan_mps_guard_installed_mask() & ZIZHAN_MPS_BIT_GRAPH_DEV) != 0u);
            Class gdCls = objc_lookUpClass("MPSGraphDevice");
            assert(msg1((id)gdCls, sel_registerName("deviceWithMTLDevice:"), badDev) == nil);
            assert(msg_u32_id(msg0((id)gdCls, sAlloc), sel_registerName("initWithDeviceType:metalDevice:"), 0u, badDev) == nil);
            /* CPUDevice fallback must remain completely functional */
            SEL sCpu = sel_registerName("CPUDevice");
            if (class_getClassMethod(gdCls, sCpu) != NULL) {
                id cpuDev = msg0((id)gdCls, sCpu);
                assert(cpuDev != nil);
            }
        }
    }

    g_uat44_owner_dev = nil;
    msg_rel(badOwner, sRel);
    msg_rel(badDev, sRel);
}
#endif

int main(void)
{
    test_pure_c_limits_patch_and_preserve();
#if defined(__APPLE__)
    test_objc_runtime_hierarchy_and_concurrency();
    test_objc_runtime_vk_mps_guard();
    test_du259_concurrent_hook_install_and_calls();
    test_du413_mtl_architecture_fallback_guard();
    test_du433_mtl_workset_fallback_guard();
    test_du480_mtl_max_buffer_and_uma_guard();
    test_du565_du566_workset_add_and_mps_kernel_guard();
    test_phase81_super_call_no_recursion();
    test_uat44_extended_mps_bypass_guards();
#endif
    test_readonly_page_partial_and_pool_fuzz();
    /* DU-217 / DU-571: Non-zero Metal working-set / max-buffer / threadgroup capacity floors */
    assert(zizhan_mtl_safe_working_set_bytes(0ull) == (1024ull << 20));
    assert(zizhan_mtl_safe_working_set_bytes(32ull << 20) == (1024ull << 20));
    assert(zizhan_mtl_safe_working_set_bytes(4096ull << 20) == (4096ull << 20));
    assert(zizhan_mtl_safe_max_buffer_bytes(0ull) == (256ull << 20));
    assert(zizhan_mtl_safe_max_buffer_bytes(4ull << 20) == (256ull << 20));
    assert(zizhan_mtl_safe_max_buffer_bytes(512ull << 20) == (512ull << 20));
    assert(zizhan_mtl_safe_threadgroup_mem_bytes(0ull) == 32768ull);
    assert(zizhan_mtl_safe_threadgroup_mem_bytes(4096ull) == 32768ull);
    assert(zizhan_mtl_safe_threadgroup_mem_bytes(65536ull) == 65536ull);
    ZizhanMtlSize3 tgZero = { 0ull, 0ull, 0ull };
    ZizhanMtlSize3 tgSafe = zizhan_mtl_safe_max_threads_per_tg(tgZero);
    assert(tgSafe.width == 1024ull && tgSafe.height == 1024ull && tgSafe.depth == 64ull);
    ZizhanMtlSize3 tgOk = { 512ull, 512ull, 32ull };
    ZizhanMtlSize3 tgKeep = zizhan_mtl_safe_max_threads_per_tg(tgOk);
    assert(tgKeep.width == 512ull && tgKeep.height == 512ull && tgKeep.depth == 32ull);
    puts("PASS photos-mtl-limits: _MTLDevice & NativeBridgeMetalDevice limits + RO-page/pool fuzz + VisionKit/MPS & CoreML/Metal capacity guard");
    return 0;
}
