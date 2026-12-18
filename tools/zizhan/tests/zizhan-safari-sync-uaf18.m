/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Offline multithreaded ASan/UBSan stress test for userland/zizhan-safari-sync-uaf18.h
 *
 * Verifies:
 *   1. MobileSafari-only process gating and zizhan_safari_sync_lock=0 rollback policy.
 *   2. Safe fallback on missing ivar, mismatched lock ivar type, missing selector, or missing protocol.
 *   3. Dynamic ivar discovery and idempotent swizzle installation for both
 *      WBTabGroupSyncAgentProxy (_remoteObjectProxy) and
 *      WBSSafariBookmarksSyncAgentConnection (remoteObjectProxy).
 *   4. Exact SafariCore conformsToProtocol: filtering, including NSProxy subclasses
 *      matching real _NSXPCDistantObject inheritance.
 *   5. High-contention dual-thread stress (>= 60,000 iterations per class = 120,000+ total)
 *      racing reader threads against concurrent XPC invalidation (lock -> _connection = nil -> release)
 *      with 0 UAF, 0 UB, and 0 object leaks (verified via live atomic refcount tracking + ASan/UBSan).
 *   6. Runtime zizhan_safari_sync_lock=0 bypass routing cleanly back to original IMPs.
 *
 * Build & run on macOS host:
 *   clang -Wall -Wextra -Werror -O1 -g -fno-objc-arc \
 *     -fsanitize=address,undefined -fno-sanitize-recover=all \
 *     -Iuserland -framework Foundation -lobjc \
 *     tools/zizhan/tests/zizhan-safari-sync-uaf18.m -o /tmp/test-safari-sync-uaf18
 *   /tmp/test-safari-sync-uaf18
 */
#import <Foundation/Foundation.h>
#include <assert.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#include "zizhan-safari-sync-uaf18.h"

#define ZIZHAN_MOCK_CONN_MAGIC 0x5A495A4858504331ULL
#define ZIZHAN_MOCK_DEAD_MAGIC 0xDEADDEADDEADDEADULL
#define ZIZHAN_MOCK_PROXY_TAG  0x5A495A48U
#define ZIZHAN_STRESS_ITERS    60000U

static int64_t g_live_connections = 0;
static int64_t g_live_proxies = 0;
static uint64_t g_wb_orig_calls = 0;
static uint64_t g_wbs_orig_calls = 0;
static uint64_t g_degraded_orig_calls = 0;

@protocol WBSSafariBookmarksSyncAgentProtocol <NSObject>
- (uint32_t)zizhanPing;
@end

/* NSProxy subclass mirroring Apple's _NSXPCDistantObject root class. */
@interface ZizhanMockDistantProxy : NSProxy <WBSSafariBookmarksSyncAgentProtocol> {
    uint64_t _magic;
    BOOL _conformsToSyncProto;
}
+ (instancetype)proxyWithConforms:(BOOL)conforms;
- (uint32_t)zizhanPing;
@end

@implementation ZizhanMockDistantProxy
+ (instancetype)proxyWithConforms:(BOOL)conforms
{
    ZizhanMockDistantProxy *obj = [self alloc];
    obj->_magic = ZIZHAN_MOCK_CONN_MAGIC;
    obj->_conformsToSyncProto = conforms;
    __atomic_fetch_add(&g_live_proxies, 1, __ATOMIC_RELAXED);
    return [obj autorelease];
}

- (BOOL)conformsToProtocol:(Protocol *)aProtocol
{
    if (!_conformsToSyncProto) {
        return NO;
    }
    return aProtocol == @protocol(WBSSafariBookmarksSyncAgentProtocol);
}

- (uint32_t)zizhanPing
{
    assert(_magic == ZIZHAN_MOCK_CONN_MAGIC);
    return ZIZHAN_MOCK_PROXY_TAG;
}

- (void)dealloc
{
    assert(_magic == ZIZHAN_MOCK_CONN_MAGIC);
    _magic = ZIZHAN_MOCK_DEAD_MAGIC;
    __atomic_fetch_sub(&g_live_proxies, 1, __ATOMIC_RELAXED);
    [super dealloc];
}
@end

@interface ZizhanMockXpcConnection : NSObject {
    uint64_t _magic;
    BOOL _returnsConformingProxy;
    ZizhanMockDistantProxy *_cachedProxy;
}
- (instancetype)initWithConformingProxy:(BOOL)conforms;
- (id)remoteObjectProxy;
@end

@implementation ZizhanMockXpcConnection
- (instancetype)initWithConformingProxy:(BOOL)conforms
{
    self = [super init];
    if (self != nil) {
        _magic = ZIZHAN_MOCK_CONN_MAGIC;
        _returnsConformingProxy = conforms;
        /* Deliberately own a proxy inside the connection to also verify our hook
         * retains proxy before releasing conn (even if conn was proxy's sole owner). */
        _cachedProxy = [[ZizhanMockDistantProxy proxyWithConforms:conforms] retain];
        __atomic_fetch_add(&g_live_connections, 1, __ATOMIC_RELAXED);
    }
    return self;
}

- (id)remoteObjectProxy
{
    assert(_magic == ZIZHAN_MOCK_CONN_MAGIC);
    if ((__atomic_load_n(&g_live_connections, __ATOMIC_RELAXED) & 1) == 0) {
        /* Fresh autoreleased NSProxy path */
        return [ZizhanMockDistantProxy proxyWithConforms:_returnsConformingProxy];
    }
    /* Non-autoreleased interior-owned proxy path (tests retain-before-release-conn ordering) */
    return _cachedProxy;
}

- (void)dealloc
{
    assert(_magic == ZIZHAN_MOCK_CONN_MAGIC);
    _magic = ZIZHAN_MOCK_DEAD_MAGIC;
    [_cachedProxy release];
    _cachedProxy = nil;
    __atomic_fetch_sub(&g_live_connections, 1, __ATOMIC_RELAXED);
    [super dealloc];
}
@end

/* Mock 1: Matches 22H374 WebBookmarks WBTabGroupSyncAgentProxy layout & stock bug */
@interface WBTabGroupSyncAgentProxy : NSObject {
    os_unfair_lock _lock;
    id _connection;
}
- (void)_setUpConnectionIfNeeded;
- (void)simulateInvalidation;
- (id)_remoteObjectProxy;
@end

@implementation WBTabGroupSyncAgentProxy
- (instancetype)init
{
    self = [super init];
    if (self != nil) {
        _lock = OS_UNFAIR_LOCK_INIT;
        _connection = nil;
    }
    return self;
}

- (void)_setUpConnectionIfNeeded
{
    os_unfair_lock_lock(&_lock);
    if (_connection == nil) {
        _connection = [[ZizhanMockXpcConnection alloc] initWithConformingProxy:YES];
    }
    os_unfair_lock_unlock(&_lock);
}

- (void)simulateInvalidation
{
    os_unfair_lock_lock(&_lock);
    id oldConn = _connection;
    _connection = nil;
    [oldConn release];
    os_unfair_lock_unlock(&_lock);
}

- (id)_remoteObjectProxy
{
    /* Stock 22H374 buggy behavior: lockless, unretained read of _connection */
    __atomic_fetch_add(&g_wb_orig_calls, 1ULL, __ATOMIC_RELAXED);
    [self _setUpConnectionIfNeeded];
    return [_connection remoteObjectProxy];
}

- (void)dealloc
{
    [self simulateInvalidation];
    [super dealloc];
}
@end

/* Mock 2: Matches 22H374 SafariCore WBSSafariBookmarksSyncAgentConnection layout & stock bug */
@interface WBSSafariBookmarksSyncAgentConnection : NSObject {
    id _connection;
    os_unfair_lock _connectionLock;
    BOOL _emitConformingProxy;
}
- (void)setEmitConformingProxy:(BOOL)conforms;
- (void)_setUpConnectionIfNeeded;
- (void)_connectionDidInvalidate;
- (id)remoteObjectProxy;
@end

@implementation WBSSafariBookmarksSyncAgentConnection
- (instancetype)init
{
    self = [super init];
    if (self != nil) {
        _connection = nil;
        _connectionLock = OS_UNFAIR_LOCK_INIT;
        _emitConformingProxy = YES;
    }
    return self;
}

- (void)setEmitConformingProxy:(BOOL)conforms
{
    os_unfair_lock_lock(&_connectionLock);
    _emitConformingProxy = conforms;
    id oldConn = _connection;
    _connection = nil;
    [oldConn release];
    os_unfair_lock_unlock(&_connectionLock);
}

- (void)_setUpConnectionIfNeeded
{
    os_unfair_lock_lock(&_connectionLock);
    if (_connection == nil) {
        _connection = [[ZizhanMockXpcConnection alloc] initWithConformingProxy:_emitConformingProxy];
    }
    os_unfair_lock_unlock(&_connectionLock);
}

- (void)_connectionDidInvalidate
{
    os_unfair_lock_lock(&_connectionLock);
    id oldConn = _connection;
    _connection = nil;
    [oldConn release];
    os_unfair_lock_unlock(&_connectionLock);
}

- (id)remoteObjectProxy
{
    /* Stock 22H374 buggy behavior: lockless, unretained read of _connection */
    __atomic_fetch_add(&g_wbs_orig_calls, 1ULL, __ATOMIC_RELAXED);
    [self _setUpConnectionIfNeeded];
    id proxy = [_connection remoteObjectProxy];
    if ([proxy conformsToProtocol:@protocol(WBSSafariBookmarksSyncAgentProtocol)]) {
        return proxy;
    }
    return nil;
}

- (void)dealloc
{
    [self _connectionDidInvalidate];
    [super dealloc];
}
@end

/* Degraded mock classes to verify safe fallback without swizzling */
@interface ZizhanMissingLockIvarProxy : NSObject {
    id _connection;
}
- (void)_setUpConnectionIfNeeded;
- (id)_remoteObjectProxy;
@end

@implementation ZizhanMissingLockIvarProxy
- (void)_setUpConnectionIfNeeded {}
- (id)_remoteObjectProxy
{
    __atomic_fetch_add(&g_degraded_orig_calls, 1ULL, __ATOMIC_RELAXED);
    return (id)self;
}
@end

@interface ZizhanWrongLockTypeProxy : NSObject {
    id _lock;
    id _connection;
}
- (void)_setUpConnectionIfNeeded;
- (id)_remoteObjectProxy;
@end

@implementation ZizhanWrongLockTypeProxy
- (void)_setUpConnectionIfNeeded {}
- (id)_remoteObjectProxy
{
    __atomic_fetch_add(&g_degraded_orig_calls, 1ULL, __ATOMIC_RELAXED);
    return (id)self;
}
@end

@interface ZizhanMissingSetupSelProxy : NSObject {
    os_unfair_lock _lock;
    id _connection;
}
- (id)_remoteObjectProxy;
@end

@implementation ZizhanMissingSetupSelProxy
- (id)_remoteObjectProxy
{
    __atomic_fetch_add(&g_degraded_orig_calls, 1ULL, __ATOMIC_RELAXED);
    return (id)self;
}
@end

typedef struct {
    id target;
    SEL read_sel;
    SEL invalidate_sel;
    unsigned int iterations;
    int stop_flag;
    uint64_t valid_proxies;
    uint64_t nil_proxies;
    uint64_t invalidations;
} StressContext;

static void *stress_reader_thread(void *arg)
{
    StressContext *ctx = (StressContext *)arg;
    for (unsigned int i = 0; i < ctx->iterations; ++i) {
        @autoreleasepool {
            id proxy = ((id (*)(id, SEL))objc_msgSend)(ctx->target, ctx->read_sel);
            if (proxy != nil) {
                uint32_t tag = [(id<WBSSafariBookmarksSyncAgentProtocol>)proxy zizhanPing];
                assert(tag == ZIZHAN_MOCK_PROXY_TAG);
                __atomic_fetch_add(&ctx->valid_proxies, 1ULL, __ATOMIC_RELAXED);
            } else {
                __atomic_fetch_add(&ctx->nil_proxies, 1ULL, __ATOMIC_RELAXED);
            }
        }
    }
    __atomic_store_n(&ctx->stop_flag, 1, __ATOMIC_RELEASE);
    return NULL;
}

static void *stress_invalidator_thread(void *arg)
{
    StressContext *ctx = (StressContext *)arg;
    while (__atomic_load_n(&ctx->stop_flag, __ATOMIC_ACQUIRE) == 0) {
        @autoreleasepool {
            ((void (*)(id, SEL))objc_msgSend)(ctx->target, ctx->invalidate_sel);
            __atomic_fetch_add(&ctx->invalidations, 1ULL, __ATOMIC_RELAXED);
        }
    }
    return NULL;
}

static void run_stress_pair(const char *label, id target, SEL read_sel, SEL invalidate_sel)
{
    StressContext ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.target = target;
    ctx.read_sel = read_sel;
    ctx.invalidate_sel = invalidate_sel;
    ctx.iterations = ZIZHAN_STRESS_ITERS;

    pthread_t reader = 0;
    pthread_t invalidator = 0;
    assert(pthread_create(&invalidator, NULL, stress_invalidator_thread, &ctx) == 0);
    assert(pthread_create(&reader, NULL, stress_reader_thread, &ctx) == 0);
    assert(pthread_join(reader, NULL) == 0);
    assert(pthread_join(invalidator, NULL) == 0);

    @autoreleasepool {
        ((void (*)(id, SEL))objc_msgSend)(target, invalidate_sel);
    }

    uint64_t valid = __atomic_load_n(&ctx.valid_proxies, __ATOMIC_RELAXED);
    uint64_t nils = __atomic_load_n(&ctx.nil_proxies, __ATOMIC_RELAXED);
    uint64_t invs = __atomic_load_n(&ctx.invalidations, __ATOMIC_RELAXED);
    assert(valid + nils == ZIZHAN_STRESS_ITERS);
    assert(invs > 0ULL);
    assert(__atomic_load_n(&g_live_connections, __ATOMIC_SEQ_CST) == 0);
    assert(__atomic_load_n(&g_live_proxies, __ATOMIC_SEQ_CST) == 0);

    fprintf(stdout,
        "[PASS] stress %-38s iters=%u valid=%llu nil_race=%llu invalidations=%llu live_conn=0 live_proxy=0\n",
        label,
        ZIZHAN_STRESS_ITERS,
        (unsigned long long)valid,
        (unsigned long long)nils,
        (unsigned long long)invs);
}

static void test_process_and_boot_arg_policy(void)
{
    assert(zizhan_safari_sync_uaf18_is_target_process("MobileSafari") == true);
    assert(zizhan_safari_sync_uaf18_is_target_process("SpringBoard") == false);
    assert(zizhan_safari_sync_uaf18_is_target_process("Photos") == false);
    assert(zizhan_safari_sync_uaf18_is_target_process("backboardd") == false);
    assert(zizhan_safari_sync_uaf18_is_target_process("") == false);
    assert(zizhan_safari_sync_uaf18_is_target_process(NULL) == false);

    assert(zizhan_safari_sync_uaf18_should_enable("MobileSafari", false) == true);
    assert(zizhan_safari_sync_uaf18_should_enable("MobileSafari", true) == false);
    assert(zizhan_safari_sync_uaf18_should_enable("SpringBoard", false) == false);
    fprintf(stdout, "[PASS] process gate (MobileSafari-only) & zizhan_safari_sync_lock=0 policy\n");
}

static void test_missing_ivar_and_metadata_safe_fallback(void)
{
    ZizhanSafariSyncHookSlot missing_lock = {
        .class_name = "ZizhanMissingLockIvarProxy",
        .lock_ivar_name = "_lock",
        .conn_ivar_name = "_connection",
        .target_sel_name = "_remoteObjectProxy",
        .setup_sel_name = "_setUpConnectionIfNeeded",
        .protocol_name = NULL,
    };
    assert(zizhan_safari_sync_uaf18_try_install_slot(&missing_lock, (IMP)zizhan_wb_tabgroup_remote_proxy_imp) == false);
    assert(__atomic_load_n(&missing_lock.installed, __ATOMIC_ACQUIRE) == 0);
    assert(__atomic_load_n(&missing_lock.active, __ATOMIC_ACQUIRE) == 0);

    ZizhanSafariSyncHookSlot wrong_lock_type = {
        .class_name = "ZizhanWrongLockTypeProxy",
        .lock_ivar_name = "_lock",
        .conn_ivar_name = "_connection",
        .target_sel_name = "_remoteObjectProxy",
        .setup_sel_name = "_setUpConnectionIfNeeded",
        .protocol_name = NULL,
    };
    assert(zizhan_safari_sync_uaf18_try_install_slot(&wrong_lock_type, (IMP)zizhan_wb_tabgroup_remote_proxy_imp) == false);

    ZizhanSafariSyncHookSlot missing_setup = {
        .class_name = "ZizhanMissingSetupSelProxy",
        .lock_ivar_name = "_lock",
        .conn_ivar_name = "_connection",
        .target_sel_name = "_remoteObjectProxy",
        .setup_sel_name = "_setUpConnectionIfNeeded",
        .protocol_name = NULL,
    };
    assert(zizhan_safari_sync_uaf18_try_install_slot(&missing_setup, (IMP)zizhan_wb_tabgroup_remote_proxy_imp) == false);

    ZizhanSafariSyncHookSlot missing_proto = {
        .class_name = "WBSSafariBookmarksSyncAgentConnection",
        .lock_ivar_name = "_connectionLock",
        .conn_ivar_name = "_connection",
        .target_sel_name = "remoteObjectProxy",
        .setup_sel_name = "_setUpConnectionIfNeeded",
        .protocol_name = "ZizhanNonExistentProtocol",
    };
    assert(zizhan_safari_sync_uaf18_try_install_slot(&missing_proto, (IMP)zizhan_wbs_bookmarks_remote_proxy_imp) == false);

    @autoreleasepool {
        ZizhanMissingLockIvarProxy *a = [[[ZizhanMissingLockIvarProxy alloc] init] autorelease];
        ZizhanWrongLockTypeProxy *b = [[[ZizhanWrongLockTypeProxy alloc] init] autorelease];
        ZizhanMissingSetupSelProxy *c = [[[ZizhanMissingSetupSelProxy alloc] init] autorelease];
        assert([a _remoteObjectProxy] == a);
        assert([b _remoteObjectProxy] == b);
        assert([c _remoteObjectProxy] == c);
    }
    assert(__atomic_load_n(&g_degraded_orig_calls, __ATOMIC_RELAXED) == 3ULL);
    fprintf(stdout, "[PASS] missing ivar / wrong lock type / missing selector / missing protocol safe fallback\n");
}

int main(void)
{
    test_process_and_boot_arg_policy();
    test_missing_ivar_and_metadata_safe_fallback();

    /* Dynamic install & idempotency check */
    zizhan_safari_sync_uaf18_try_install_all();
    assert(__atomic_load_n(&g_zizhan_safari_sync_all_installed, __ATOMIC_ACQUIRE) == 1);
    assert(__atomic_load_n(&g_zizhan_wb_tabgroup_slot.installed, __ATOMIC_ACQUIRE) == 1);
    assert(__atomic_load_n(&g_zizhan_wbs_bookmarks_slot.installed, __ATOMIC_ACQUIRE) == 1);
    /* Second call must be a clean idempotent no-op */
    zizhan_safari_sync_uaf18_try_install_all();
    fprintf(stdout, "[PASS] dynamic ivar discovery & idempotent swizzle installation\n");

    WBTabGroupSyncAgentProxy *wbProxy = [[WBTabGroupSyncAgentProxy alloc] init];
    WBSSafariBookmarksSyncAgentConnection *wbsConn = [[WBSSafariBookmarksSyncAgentConnection alloc] init];

    /* Verify SafariCore conformsToProtocol: semantics (conforming vs non-conforming) */
    @autoreleasepool {
        [wbsConn setEmitConformingProxy:YES];
        id okProxy = [wbsConn remoteObjectProxy];
        assert(okProxy != nil);
        assert([(id<WBSSafariBookmarksSyncAgentProtocol>)okProxy zizhanPing] == ZIZHAN_MOCK_PROXY_TAG);

        [wbsConn setEmitConformingProxy:NO];
        id rejectedProxy = [wbsConn remoteObjectProxy];
        assert(rejectedProxy == nil);
        assert(__atomic_load_n(&g_zizhan_wbs_bookmarks_slot.protocol_reject_count, __ATOMIC_RELAXED) == 1ULL);

        [wbsConn setEmitConformingProxy:YES];
        [wbsConn _connectionDidInvalidate];
    }
    assert(__atomic_load_n(&g_live_connections, __ATOMIC_SEQ_CST) == 0);
    assert(__atomic_load_n(&g_live_proxies, __ATOMIC_SEQ_CST) == 0);
    fprintf(stdout, "[PASS] SafariCore conformsToProtocol: preservation (NSProxy accept + non-conforming reject)\n");

    /* High-contention multithreaded ASan/UBSan stress tests */
    run_stress_pair("WBTabGroupSyncAgentProxy", wbProxy, @selector(_remoteObjectProxy), @selector(simulateInvalidation));
    run_stress_pair("WBSSafariBookmarksSyncAgentConnection", wbsConn, @selector(remoteObjectProxy), @selector(_connectionDidInvalidate));

    /* Original buggy IMPs must not have been invoked while guard was enabled */
    assert(__atomic_load_n(&g_wb_orig_calls, __ATOMIC_RELAXED) == 0ULL);
    assert(__atomic_load_n(&g_wbs_orig_calls, __ATOMIC_RELAXED) == 0ULL);

    /* Verify zizhan_safari_sync_lock=0 runtime rollback bypasses cleanly to original IMPs */
    zizhan_safari_sync_uaf18_install(true);
    @autoreleasepool {
        id p1 = [wbProxy _remoteObjectProxy];
        assert(p1 != nil);
        id p2 = [wbsConn remoteObjectProxy];
        assert(p2 != nil);
        [wbProxy simulateInvalidation];
        [wbsConn _connectionDidInvalidate];
    }
    assert(__atomic_load_n(&g_wb_orig_calls, __ATOMIC_RELAXED) == 1ULL);
    assert(__atomic_load_n(&g_wbs_orig_calls, __ATOMIC_RELAXED) == 1ULL);
    assert(__atomic_load_n(&g_zizhan_wb_tabgroup_slot.fallback_count, __ATOMIC_RELAXED) == 1ULL);
    assert(__atomic_load_n(&g_zizhan_wbs_bookmarks_slot.fallback_count, __ATOMIC_RELAXED) == 1ULL);
    fprintf(stdout, "[PASS] zizhan_safari_sync_lock=0 rollback falls back cleanly to original IMPs\n");

    [wbProxy release];
    [wbsConn release];
    assert(__atomic_load_n(&g_live_connections, __ATOMIC_SEQ_CST) == 0);
    assert(__atomic_load_n(&g_live_proxies, __ATOMIC_SEQ_CST) == 0);

    fprintf(stdout, "ALL ZIZHAN SAFARI SYNC UAF18 TESTS PASSED (0 UAF, 0 UB, 0 leaks)\n");
    return 0;
}
