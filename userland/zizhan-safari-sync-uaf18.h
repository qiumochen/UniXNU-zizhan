/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* RQ9: 22H374 MobileSafari SyncAgent XPC _connection UAF lock+retain guard.
 *
 * Root cause (22H374 DSC verified):
 * 1. WebBookmarks.framework (UUID 9A394B36-4B47-34D5-9FCF-0BE226CD956D):
 *    -[WBTabGroupSyncAgentProxy _remoteObjectProxy] (0x213eee7a4) calls
 *    [self _setUpConnectionIfNeeded] (which acquires/releases _lock at +0x8),
 *    then loads _connection (+0x10) WITHOUT holding _lock or retaining the
 *    NSXPCConnection (0x213eee7b8) and tail-calls -[NSXPCConnection remoteObjectProxy]
 *    (0x213eee7c4). When SafariBookmarksSyncAgent exits with error=3, the XPC
 *    invalidation block (___44-[WBTabGroupSyncAgentProxy _setUpConnection]_block_invoke)
 *    acquires _lock, clears _connection = nil, and releases the NSXPCConnection on
 *    another thread, causing UAF SIGSEGV or recycled-object SIGABRT (PARK-07).
 *
 * 2. SafariCore.framework (UUID 586BA864-492B-38D5-A7B9-6D96E1B92DCF):
 *    -[WBSSafariBookmarksSyncAgentConnection remoteObjectProxy] (0x1b3f4f67c)
 *    has the exact same lockless/unretained load of _connection (+0x8) at
 *    0x1b3f4f690 after _setUpConnectionIfNeeded unlocks _connectionLock (+0x10),
 *    racing against -[WBSSafariBookmarksSyncAgentConnection _connectionDidInvalidate].
 *
 * Fix:
 * Dynamically discover class, os_unfair_lock ivar, _connection ivar, selectors,
 * and protocol at runtime (zero hardcoded ivar offsets). Under the object's own
 * os_unfair_lock, copy and objc_retain _connection before unlocking, invoke
 * -[conn remoteObjectProxy] (preserving stock conformsToProtocol: on SafariCore),
 * keep proxy alive across objc_release(conn), and return +0 autoreleased proxy.
 *
 * Scope & rollback:
 * Strictly gated to MobileSafari. Roll back via boot-arg:
 *   zizhan_safari_sync_lock=0
 */
#ifndef ZIZHAN_SAFARI_SYNC_UAF18_H
#define ZIZHAN_SAFARI_SYNC_UAF18_H

#include <mach-o/dyld.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <os/lock.h>
#include <stdalign.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#if defined(__OBJC__) && __has_feature(objc_arc)
#error "zizhan-safari-sync-uaf18.h must be compiled as C or non-ARC ObjC"
#endif

OBJC_EXPORT id objc_retain(id obj);
OBJC_EXPORT void objc_release(id obj);
OBJC_EXPORT id objc_autorelease(id obj);

typedef struct {
    const char *class_name;
    const char *lock_ivar_name;
    const char *conn_ivar_name;
    const char *target_sel_name;
    const char *setup_sel_name;
    const char *protocol_name;

    int installed;
    int active;
    ptrdiff_t lock_offset;
    ptrdiff_t conn_offset;
    SEL setup_sel;
    SEL remote_proxy_sel;
    SEL conforms_sel;
    Protocol *protocol;
    IMP orig_imp;

    uint64_t call_count;
    uint64_t nil_conn_count;
    uint64_t fallback_count;
    uint64_t protocol_reject_count;
} ZizhanSafariSyncHookSlot;

static os_unfair_lock g_zizhan_safari_sync_install_lock = OS_UNFAIR_LOCK_INIT;
static int g_zizhan_safari_sync_disabled = 0;
static int g_zizhan_safari_sync_registered = 0;
static int g_zizhan_safari_sync_all_installed = 0;

static ZizhanSafariSyncHookSlot g_zizhan_wb_tabgroup_slot = {
    .class_name = "WBTabGroupSyncAgentProxy",
    .lock_ivar_name = "_lock",
    .conn_ivar_name = "_connection",
    .target_sel_name = "_remoteObjectProxy",
    .setup_sel_name = "_setUpConnectionIfNeeded",
    .protocol_name = NULL,
};

static ZizhanSafariSyncHookSlot g_zizhan_wbs_bookmarks_slot = {
    .class_name = "WBSSafariBookmarksSyncAgentConnection",
    .lock_ivar_name = "_connectionLock",
    .conn_ivar_name = "_connection",
    .target_sel_name = "remoteObjectProxy",
    .setup_sel_name = "_setUpConnectionIfNeeded",
    .protocol_name = "WBSSafariBookmarksSyncAgentProtocol",
};

static inline bool zizhan_safari_sync_uaf18_is_target_process(const char *progname)
{
    if (!progname || !progname[0]) {
        return false;
    }
    return strcmp(progname, "MobileSafari") == 0;
}

static inline bool zizhan_safari_sync_uaf18_should_enable(
    const char *progname,
    bool boot_arg_disabled)
{
    if (boot_arg_disabled) {
        return false;
    }
    return zizhan_safari_sync_uaf18_is_target_process(progname);
}

static inline id zizhan_safari_sync_exec_slot(
    ZizhanSafariSyncHookSlot *slot,
    id self,
    SEL _cmd)
{
    if (self == nil) {
        return nil;
    }
    if (__atomic_load_n(&g_zizhan_safari_sync_disabled, __ATOMIC_ACQUIRE) != 0 ||
        __atomic_load_n(&slot->active, __ATOMIC_ACQUIRE) == 0) {
        __atomic_fetch_add(&slot->fallback_count, 1ULL, __ATOMIC_RELAXED);
        if (slot->orig_imp != NULL) {
            return ((id (*)(id, SEL))slot->orig_imp)(self, _cmd);
        }
        return nil;
    }

    __atomic_fetch_add(&slot->call_count, 1ULL, __ATOMIC_RELAXED);

    /* Keep stock setup ordering: _setUpConnectionIfNeeded acquires the same
     * non-recursive os_unfair_lock internally, so it must run before locking. */
    ((void (*)(id, SEL))objc_msgSend)(self, slot->setup_sel);

    os_unfair_lock_t lock_ptr = (os_unfair_lock_t)((char *)self + slot->lock_offset);
    os_unfair_lock_lock(lock_ptr);
    id conn = nil;
    memcpy(&conn, (const char *)self + slot->conn_offset, sizeof(conn));
    if (conn != nil) {
        conn = objc_retain(conn);
    }
    os_unfair_lock_unlock(lock_ptr);

    if (conn == nil) {
        __atomic_fetch_add(&slot->nil_conn_count, 1ULL, __ATOMIC_RELAXED);
        return nil;
    }

    id proxy = ((id (*)(id, SEL))objc_msgSend)(conn, slot->remote_proxy_sel);
    if (proxy != nil && slot->protocol != NULL) {
        BOOL conforms = ((BOOL (*)(id, SEL, Protocol *))objc_msgSend)(
            proxy, slot->conforms_sel, slot->protocol);
        if (!conforms) {
            __atomic_fetch_add(&slot->protocol_reject_count, 1ULL, __ATOMIC_RELAXED);
            proxy = nil;
        }
    }
    if (proxy != nil) {
        /* Preserve +0 autoreleased return ABI and keep proxy alive across releasing conn. */
        proxy = objc_retain(proxy);
    }
    objc_release(conn);
    if (proxy != nil) {
        return objc_autorelease(proxy);
    }
    return nil;
}

static inline id zizhan_wb_tabgroup_remote_proxy_imp(id self, SEL _cmd)
{
    return zizhan_safari_sync_exec_slot(&g_zizhan_wb_tabgroup_slot, self, _cmd);
}

static inline id zizhan_wbs_bookmarks_remote_proxy_imp(id self, SEL _cmd)
{
    return zizhan_safari_sync_exec_slot(&g_zizhan_wbs_bookmarks_slot, self, _cmd);
}

static inline bool zizhan_safari_sync_uaf18_validate_method_abi(Method m)
{
    if (m == NULL) {
        return false;
    }
    if (method_getNumberOfArguments(m) != 2U) {
        return false;
    }
    char ret_type[16];
    memset(ret_type, 0, sizeof(ret_type));
    method_getReturnType(m, ret_type, sizeof(ret_type));
    if (ret_type[0] != '@') {
        return false;
    }
    return true;
}

static inline bool zizhan_safari_sync_uaf18_try_install_slot(
    ZizhanSafariSyncHookSlot *slot,
    IMP replacement_imp)
{
    if (slot == NULL || replacement_imp == NULL) {
        return false;
    }
    if (__atomic_load_n(&slot->installed, __ATOMIC_ACQUIRE) != 0) {
        return true;
    }

    Class cls = objc_lookUpClass(slot->class_name);
    if (cls == Nil) {
        return false;
    }

    Ivar lock_ivar = class_getInstanceVariable(cls, slot->lock_ivar_name);
    Ivar conn_ivar = class_getInstanceVariable(cls, slot->conn_ivar_name);
    if (lock_ivar == NULL || conn_ivar == NULL) {
        return false;
    }

    const char *lock_type = ivar_getTypeEncoding(lock_ivar);
    const char *conn_type = ivar_getTypeEncoding(conn_ivar);
    if (lock_type == NULL || strstr(lock_type, "os_unfair_lock") == NULL) {
        return false;
    }
    if (conn_type == NULL || conn_type[0] != '@') {
        return false;
    }

    ptrdiff_t lock_off = ivar_getOffset(lock_ivar);
    ptrdiff_t conn_off = ivar_getOffset(conn_ivar);
    if (lock_off <= 0 || conn_off <= 0 || lock_off == conn_off) {
        return false;
    }
    if (((size_t)lock_off % alignof(os_unfair_lock)) != 0U ||
        ((size_t)conn_off % alignof(id)) != 0U) {
        return false;
    }

    SEL target_sel = sel_registerName(slot->target_sel_name);
    SEL setup_sel = sel_registerName(slot->setup_sel_name);
    Method target_method = class_getInstanceMethod(cls, target_sel);
    Method setup_method = class_getInstanceMethod(cls, setup_sel);
    if (!zizhan_safari_sync_uaf18_validate_method_abi(target_method) ||
        setup_method == NULL ||
        method_getNumberOfArguments(setup_method) != 2U) {
        return false;
    }

    Protocol *proto = NULL;
    if (slot->protocol_name != NULL) {
        proto = objc_getProtocol(slot->protocol_name);
        if (proto == NULL) {
            return false;
        }
    }

    IMP orig = method_getImplementation(target_method);
    if (orig == NULL || orig == replacement_imp) {
        return false;
    }

    slot->lock_offset = lock_off;
    slot->conn_offset = conn_off;
    slot->setup_sel = setup_sel;
    slot->remote_proxy_sel = sel_registerName("remoteObjectProxy");
    slot->conforms_sel = sel_registerName("conformsToProtocol:");
    slot->protocol = proto;
    slot->orig_imp = orig;
    __atomic_store_n(&slot->active, 1, __ATOMIC_RELEASE);

    const char *type_enc = method_getTypeEncoding(target_method);
    if (!class_addMethod(cls, target_sel, replacement_imp, type_enc)) {
        (void)method_setImplementation(target_method, replacement_imp);
    }

    __atomic_store_n(&slot->installed, 1, __ATOMIC_RELEASE);
    fprintf(stderr,
        "Pong UI18: MobileSafari SyncAgent UAF guard installed on -[%s %s] (lock=+%td conn=+%td proto=%s)\n",
        slot->class_name,
        slot->target_sel_name,
        lock_off,
        conn_off,
        slot->protocol_name ? slot->protocol_name : "none");
    return true;
}

static inline void zizhan_safari_sync_uaf18_try_install_all(void)
{
    if (__atomic_load_n(&g_zizhan_safari_sync_disabled, __ATOMIC_ACQUIRE) != 0) {
        return;
    }
    if (__atomic_load_n(&g_zizhan_safari_sync_all_installed, __ATOMIC_ACQUIRE) != 0) {
        return;
    }

    os_unfair_lock_lock(&g_zizhan_safari_sync_install_lock);
    if (__atomic_load_n(&g_zizhan_safari_sync_disabled, __ATOMIC_ACQUIRE) == 0 &&
        __atomic_load_n(&g_zizhan_safari_sync_all_installed, __ATOMIC_ACQUIRE) == 0) {
        bool wb_ok = zizhan_safari_sync_uaf18_try_install_slot(
            &g_zizhan_wb_tabgroup_slot, (IMP)zizhan_wb_tabgroup_remote_proxy_imp);
        bool wbs_ok = zizhan_safari_sync_uaf18_try_install_slot(
            &g_zizhan_wbs_bookmarks_slot, (IMP)zizhan_wbs_bookmarks_remote_proxy_imp);
        if (wb_ok && wbs_ok) {
            __atomic_store_n(&g_zizhan_safari_sync_all_installed, 1, __ATOMIC_RELEASE);
        }
    }
    os_unfair_lock_unlock(&g_zizhan_safari_sync_install_lock);
}

static inline void zizhan_safari_sync_uaf18_image(
    const struct mach_header *mh,
    intptr_t slide)
{
    (void)mh;
    (void)slide;
    if (__atomic_load_n(&g_zizhan_safari_sync_all_installed, __ATOMIC_ACQUIRE) != 0) {
        return;
    }
    zizhan_safari_sync_uaf18_try_install_all();
}

static inline void zizhan_safari_sync_uaf18_install(bool boot_arg_disabled)
{
    if (boot_arg_disabled) {
        __atomic_store_n(&g_zizhan_safari_sync_disabled, 1, __ATOMIC_RELEASE);
        fprintf(stderr,
            "Pong UI18: MobileSafari SyncAgent UAF guard disabled (zizhan_safari_sync_lock=0)\n");
        return;
    }
    if (__atomic_exchange_n(&g_zizhan_safari_sync_registered, 1, __ATOMIC_ACQ_REL) != 0) {
        return;
    }
    _dyld_register_func_for_add_image(zizhan_safari_sync_uaf18_image);
}

#endif /* ZIZHAN_SAFARI_SYNC_UAF18_H */
