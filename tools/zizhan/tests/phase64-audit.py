#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 64 pure-host ASan/UBSan regressions (kernel camera + unaudited userland headers + source invariants)."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SRC = Path(__file__).resolve().with_suffix(".cpp")


def run_cpp_asan() -> None:
    with tempfile.TemporaryDirectory(prefix="phase64-cpp-") as td:
        exe = Path(td) / "phase64-audit"
        subprocess.run(
            [
                "c++", "-std=c++17", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-pthread",
                "-I", str(ROOT / "drivers/PongPower"),
                "-I", str(ROOT / "userland"),
                str(SRC), "-o", str(exe),
            ],
            check=True,
        )
        out = subprocess.check_output([str(exe)], text=True)
        assert "PASS phase64-audit C++17 ASan/UBSan" in out, out
        print(out.strip())


def run_oslog_print_asan() -> None:
    """Extract and ASan/UBSan-test zizhan_oslog_print() from userland/zizhan-oslog18.h."""
    hdr = (ROOT / "userland/zizhan-oslog18.h").read_text(encoding="utf-8")
    m = re.search(
        r"static void\s+zizhan_oslog_print\([^\)]*\)\s*\{.*?\n\}",
        hdr,
        re.DOTALL,
    )
    assert m, "zizhan_oslog_print() not found in zizhan-oslog18.h"
    c_src = f"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef const void *CFTypeRef;
typedef const void *CFStringRef;
enum {{ kCFStringEncodingUTF8 = 0x08000100 }};
static CFStringRef CFCopyDescription(CFTypeRef r) {{ (void)r; return NULL; }}
static bool CFStringGetCString(CFStringRef s, char *b, long n, unsigned e) {{ (void)s; (void)b; (void)n; (void)e; return false; }}
static void CFRelease(CFTypeRef r) {{ (void)r; }}

static char g_last_line[1024];
#define fprintf(fp, ...) snprintf(g_last_line, sizeof(g_last_line), __VA_ARGS__)
{m.group(0)}
#undef fprintf

static uint32_t append_i32(uint8_t *buf, uint32_t at, int32_t v) {{
    buf[at] = 0x00u;
    buf[at + 1u] = 4u;
    memcpy(buf + at + 2u, &v, 4u);
    return at + 6u;
}}

static uint32_t append_str_ptr(uint8_t *buf, uint32_t at, const char *p) {{
    uintptr_t u = (uintptr_t)p;
    buf[at] = (2u << 4);
    buf[at + 1u] = (uint8_t)sizeof(u);
    memcpy(buf + at + 2u, &u, sizeof(u));
    return at + 2u + (uint32_t)sizeof(u);
}}

int main(void) {{
    /* Exact-size non-NUL-terminated heap buffer: old %s / strlen(s) would heap-buffer-overflow under ASan! */
    char *exact4 = (char *)malloc(4u);
    assert(exact4 != NULL);
    memcpy(exact4, "ABCD", 4u);

    uint8_t wire[64];
    wire[0] = 0u;
    wire[1] = 2u;
    uint32_t at = append_i32(wire, 2u, 4);
    at = append_str_ptr(wire, at, exact4);
    zizhan_oslog_print("v=%.*s!", wire, at);
    assert(strstr(g_last_line, "v=ABCD!") != NULL);

    /* Multi-digit precision %.12s with non-NUL-terminated 12-byte heap buffer */
    char *exact12 = (char *)malloc(12u);
    assert(exact12 != NULL);
    memcpy(exact12, "0123456789ab", 12u);
    wire[0] = 0u;
    wire[1] = 1u;
    at = append_str_ptr(wire, 2u, exact12);
    zizhan_oslog_print("m=%.12s!", wire, at);
    assert(strstr(g_last_line, "m=0123456789ab!") != NULL);

    /* Zero precision %.*s must not read past buffer */
    wire[0] = 0u;
    wire[1] = 2u;
    at = append_i32(wire, 2u, 0);
    at = append_str_ptr(wire, at, exact4);
    zizhan_oslog_print("z=%.*s!", wire, at);
    assert(strstr(g_last_line, "z=!") != NULL);

    /* Dynamic width + dynamic precision %*.*s */
    wire[0] = 0u;
    wire[1] = 3u;
    at = append_i32(wire, 2u, 6);
    at = append_i32(wire, at, 4);
    at = append_str_ptr(wire, at, exact4);
    zizhan_oslog_print("w=%*.*s!", wire, at);
    assert(strstr(g_last_line, "w=ABCD!") != NULL);

    free(exact4);
    free(exact12);
    printf("PASS phase64-audit zizhan_oslog_print ASan/UBSan\\n");
    return 0;
}}
"""
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    assert cc, "no C compiler found"
    with tempfile.TemporaryDirectory(prefix="phase64-oslog-") as td:
        src = Path(td) / "oslog_test.c"
        exe = Path(td) / "oslog_test"
        src.write_text(c_src, encoding="utf-8")
        subprocess.run(
            [
                cc, "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                str(src), "-o", str(exe),
            ],
            check=True,
        )
        out = subprocess.check_output([str(exe)], text=True)
        assert "PASS phase64-audit zizhan_oslog_print ASan/UBSan" in out, out
        print(out.strip())


def run_darwin_objc_cf_asan() -> None:
    """macOS-only ASan/UBSan runtime tests for zizhan-photos-mtl-limits18.h & zizhan-keychain18.h."""
    if sys.platform != "darwin":
        print("PASS phase64-audit darwin ObjC/CF checks (skipped on non-darwin)")
        return
    cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc")
    assert cc, "no C compiler found"
    c_src = r"""
#include <assert.h>
#include <CoreFoundation/CoreFoundation.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "zizhan-photos-mtl-limits18.h"
#include "zizhan-keychain18.h"

/* 1. Photos VNRequest +supportedRevisions inheritance safety */
static id fake_vn_supported_revisions(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    Class cls = objc_lookUpClass("NSIndexSet");
    assert(cls != Nil);
    return ((id(*)(Class, SEL, unsigned long))objc_msgSend)(
        cls, sel_registerName("indexSetWithIndex:"), 7ul);
}

static unsigned long fake_mtl_max_tg_mem_64k(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    return 65536ul;
}

static void test_photos_vk_and_mtl_swizzle(void) {
    Class ns_obj = objc_lookUpClass("NSObject");
    assert(ns_obj != Nil);

    Class base_vn = objc_allocateClassPair(ns_obj, "P64TestVNRequest", 0);
    assert(base_vn != Nil);
    Class base_meta = object_getClass((id)base_vn);
    assert(class_addMethod(base_meta, sel_registerName("supportedRevisions"),
                           (IMP)fake_vn_supported_revisions, "@@:"));
    objc_registerClassPair(base_vn);

    Class sub_vn = objc_allocateClassPair(base_vn, "P64TestVNGenerateForegroundInstanceMaskRequest", 0);
    assert(sub_vn != Nil);
    objc_registerClassPair(sub_vn);

    /* Patch ONLY the subclass (exact production scenario for VNGenerateForegroundInstanceMaskRequest). */
    const ZizhanPhotosVkGuardSpec spec = {
        "P64TestVNGenerateForegroundInstanceMaskRequest", "supportedRevisions", false
    };
    assert(zizhan_photos_patch_vk_mps_guard_specs(&spec, 1u, false) == 1u);

    /* Subclass must return a valid, non-nil empty NSIndexSet (NOT signed char 0 / nil). */
    id sub_revs = ((id(*)(Class, SEL))objc_msgSend)(sub_vn, sel_registerName("supportedRevisions"));
    assert(sub_revs != nil);
    assert(((unsigned long(*)(id, SEL))objc_msgSend)(sub_revs, sel_registerName("count")) == 0ul);

    /* Base VNRequest MUST NOT be clobbered! */
    id base_revs = ((id(*)(Class, SEL))objc_msgSend)(base_vn, sel_registerName("supportedRevisions"));
    assert(base_revs != nil);
    assert(((unsigned long(*)(id, SEL))objc_msgSend)(base_revs, sel_registerName("count")) == 1ul);
    assert(((BOOL(*)(id, SEL, unsigned long))objc_msgSend)(
               base_revs, sel_registerName("containsIndex:"), 7ul) == YES);

    /* MTL maxThreadgroupMemoryLength hooked on subclass first (inherited Method from base):
     * calling on a BASE instance must still resolve orig_imp via method==cur_m and return 65536 (not 32768 fallback!). */
    Class mtl_base = objc_allocateClassPair(ns_obj, "P64TestMTLBase", 0);
    assert(mtl_base != Nil);
    assert(class_addMethod(mtl_base, sel_registerName("maxThreadgroupMemoryLength"),
                           (IMP)fake_mtl_max_tg_mem_64k, "Q@:"));
    objc_registerClassPair(mtl_base);

    Class mtl_sub = objc_allocateClassPair(mtl_base, "P64TestMTLSub", 0);
    assert(mtl_sub != Nil);
    objc_registerClassPair(mtl_sub);

    assert(zizhan_mtl_hook_max_buffer_and_uma_class(mtl_sub, false));
    id base_inst = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(mtl_base, sel_registerName("alloc")),
        sel_registerName("init"));
    assert(base_inst != nil);
    unsigned long tg = ((unsigned long(*)(id, SEL))objc_msgSend)(
        base_inst, sel_registerName("maxThreadgroupMemoryLength"));
    assert(tg == 65536ul);
    ((void(*)(id, SEL))objc_msgSend)(base_inst, sel_registerName("release"));
}

/* 2. Keychain v_PersistentRef isolation & wildcard update/delete */
static CFMutableDictionaryRef make_kc_dict(const char *cls, const char *acct, const char *svce, const char *labl, const char *val) {
    CFMutableDictionaryRef d = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    assert(d != NULL);
    if (cls) {
        CFStringRef s = CFStringCreateWithCString(kCFAllocatorDefault, cls, kCFStringEncodingUTF8);
        CFDictionarySetValue(d, CFSTR("class"), s);
        CFRelease(s);
    }
    if (acct) {
        CFStringRef s = CFStringCreateWithCString(kCFAllocatorDefault, acct, kCFStringEncodingUTF8);
        CFDictionarySetValue(d, CFSTR("acct"), s);
        CFRelease(s);
    }
    if (svce) {
        CFStringRef s = CFStringCreateWithCString(kCFAllocatorDefault, svce, kCFStringEncodingUTF8);
        CFDictionarySetValue(d, CFSTR("svce"), s);
        CFRelease(s);
    }
    if (labl) {
        CFStringRef s = CFStringCreateWithCString(kCFAllocatorDefault, labl, kCFStringEncodingUTF8);
        CFDictionarySetValue(d, CFSTR("labl"), s);
        CFRelease(s);
    }
    if (val) {
        CFDataRef v = CFDataCreate(kCFAllocatorDefault, (const UInt8 *)val, (CFIndex)strlen(val));
        CFDictionarySetValue(d, CFSTR("v_Data"), v);
        CFRelease(v);
    }
    return d;
}

static void store_put(CFMutableDictionaryRef store, CFMutableDictionaryRef entry) {
    CFStringRef k = zizhan_kc_item_key(entry);
    assert(k != NULL);
    CFDictionarySetValue(store, k, entry);
    CFRelease(k);
}

static void test_keychain_isolation_and_wildcards(void) {
    CFMutableDictionaryRef store = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    assert(store != NULL);

    /* Add wildcard key "genp|||" + two specific items. */
    CFMutableDictionaryRef e0 = make_kc_dict("genp", NULL, NULL, "L0", "secret0");
    CFMutableDictionaryRef e1 = make_kc_dict("genp", "alice", "svcA", "L1", "secret1");
    CFMutableDictionaryRef e2 = make_kc_dict("genp", "bob", "svcB", "L2", "secret2");
    store_put(store, e0);
    store_put(store, e1);
    store_put(store, e2);
    CFRelease(e0);
    CFRelease(e1);
    CFRelease(e2);

    /* v_PersistentRef + m_LimitAll MUST return ONLY the referenced item (never leak all 3!). */
    CFMutableDictionaryRef q_ref = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const char *pref_str = ZIZHAN_KC_PREF_PREFIX "genp|svcA|alice|";
    CFDataRef pref = CFDataCreate(kCFAllocatorDefault, (const UInt8 *)pref_str, (CFIndex)strlen(pref_str));
    CFDictionarySetValue(q_ref, CFSTR("v_PersistentRef"), pref);
    CFDictionarySetValue(q_ref, CFSTR("m_Limit"), CFSTR("m_LimitAll"));
    CFDictionarySetValue(q_ref, CFSTR("r_Data"), kCFBooleanTrue);
    CFTypeRef res = NULL;
    assert(zizhan_kc_copy_matching_store(store, q_ref, &res));
    assert(res != NULL && CFGetTypeID(res) == CFArrayGetTypeID());
    assert(CFArrayGetCount((CFArrayRef)res) == 1);
    CFRelease(res);
    CFRelease(pref);
    CFRelease(q_ref);

    /* Unknown v_PersistentRef + m_LimitAll MUST return false (never leak store!). */
    CFMutableDictionaryRef q_miss = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const char *bad_str = ZIZHAN_KC_PREF_PREFIX "genp|svcX|nobody|";
    CFDataRef bad_pref = CFDataCreate(kCFAllocatorDefault, (const UInt8 *)bad_str, (CFIndex)strlen(bad_str));
    CFDictionarySetValue(q_miss, CFSTR("v_PersistentRef"), bad_pref);
    CFDictionarySetValue(q_miss, CFSTR("m_Limit"), CFSTR("m_LimitAll"));
    CFDictionarySetValue(q_miss, CFSTR("r_Data"), kCFBooleanTrue);
    res = NULL;
    assert(!zizhan_kc_copy_matching_store(store, q_miss, &res));
    assert(res == NULL);
    CFRelease(bad_pref);
    CFRelease(q_miss);

    /* Exact-key query with mismatched labl MUST NOT return the item. */
    CFMutableDictionaryRef q_labl = make_kc_dict("genp", "alice", "svcA", "WRONG_LABEL", NULL);
    CFDictionarySetValue(q_labl, CFSTR("r_Data"), kCFBooleanTrue);
    res = NULL;
    assert(!zizhan_kc_copy_matching_store(store, q_labl, &res));
    CFRelease(q_labl);

    /* Wildcard update {class:"genp"} MUST update ALL 3 items even though "genp|||" exists. */
    CFMutableDictionaryRef q_all = make_kc_dict("genp", NULL, NULL, NULL, NULL);
    CFMutableDictionaryRef upd = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(upd, CFSTR("labl"), CFSTR("UPDATED"));
    assert(zizhan_kc_update_matching_store(store, q_all, upd) == 3);
    CFRelease(upd);

    CFMutableDictionaryRef q_check = make_kc_dict("genp", "bob", "svcB", "UPDATED", NULL);
    CFDictionarySetValue(q_check, CFSTR("r_Data"), kCFBooleanTrue);
    res = NULL;
    assert(zizhan_kc_copy_matching_store(store, q_check, &res));
    assert(res != NULL);
    CFRelease(res);
    CFRelease(q_check);

    /* Wildcard delete {class:"genp"} MUST delete ALL 3 items even though "genp|||" exists. */
    assert(zizhan_kc_delete_matching_store(store, q_all) == 3);
    assert(CFDictionaryGetCount(store) == 0);
    CFRelease(q_all);
    CFRelease(store);
}

int main(void) {
    test_photos_vk_and_mtl_swizzle();
    test_keychain_isolation_and_wildcards();
    printf("PASS phase64-audit darwin ObjC/CF ASan/UBSan\n");
    return 0;
}
"""
    with tempfile.TemporaryDirectory(prefix="phase64-darwin-") as td:
        src = Path(td) / "darwin_test.c"
        exe = Path(td) / "darwin_test"
        src.write_text(c_src, encoding="utf-8")
        subprocess.run(
            [
                cc, "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-I", str(ROOT / "userland"),
                str(src),
                "-framework", "CoreFoundation",
                "-framework", "Foundation",
                "-lobjc",
                "-o", str(exe),
            ],
            check=True,
        )
        out = subprocess.check_output([str(exe)], text=True)
        assert "PASS phase64-audit darwin ObjC/CF ASan/UBSan" in out, out
        print(out.strip())


def check_source_invariants() -> None:
    cap = (ROOT / "drivers/PongPower/ZizhanCamCapture.h").read_text(encoding="utf-8")
    assert "if (smmu.va && pong_smmu_lease_lock())" in cap, "SmmuCamCtx::teardown missing smmu.va NULL guard"
    assert "actlr_dirty = false;" in cap, "SmmuCamCtx::teardown must clear actlr_dirty"
    assert "(smmu.r(owned_cb) & 1u) == 0u" in cap, "SmmuCamCtx::teardown must verify CB disabled before ACTLR restore"

    probe = (ROOT / "drivers/PongPower/ZizhanCamProbe.h").read_text(encoding="utf-8")
    assert "ProbeBusyGuard" in probe, "ZizhanCamProbe::attended missing ProbeBusyGuard"
    assert "if (map) {" in probe and "map->release();" in probe, "ZizhanCamProbe::Win::open missing map leak guard"

    stream = (ROOT / "drivers/PongPower/ZizhanCamStream.h").read_text(encoding="utf-8")
    assert "zizhan_camnoc_wait_ife_rdi_idle" in stream, "ZizhanCamStream missing CAMNOC idle wait before IFE0 GDSC reset"
    assert "zizhan_cpas_camnoc_init_ife_rdi" in stream, "ZizhanCamStream missing CPAS/CAMNOC re-init after IFE0 GDSC reset"
    assert "zizhan_sleep_in_progress()" in stream, "ZizhanCamStream missing sleep check in wait loops"
    assert "afDac = 0u;" in stream, "ZizhanCamStream::teardown missing afDac reset"
    assert "zizhan_cam_pool_release_reader_idx(&gFramePool, ri);" in stream, "ZizhanCamStream::camFrame missing reader release on abort"

    net = (ROOT / "userland/zizhan-network-observer18.h").read_text(encoding="utf-8")
    assert "__atomic_store_n(&app_xpc_service_original," in net and "__ATOMIC_RELEASE)" in net
    assert "__atomic_store_n(&app_network_request_original," in net

    wx = (ROOT / "userland/zizhan-weather-observer18.h").read_text(encoding="utf-8")
    assert "__atomic_store_n(&app_weather_original[i]," in wx and "__ATOMIC_RELEASE)" in wx

    oslog = (ROOT / "userland/zizhan-oslog18.h").read_text(encoding="utf-8")
    assert "pthread_once(&zizhan_oslog_once,zizhan_oslog_init_once)" in oslog

    scam = (ROOT / "userland/zizhan-stock-camera18.h").read_text(encoding="utf-8")
    assert "ZizhanStockCamPhotoDelegate" in scam
    assert "zscam_photo_gate_finish_capture_gen" in scam
    assert "g_zscam.eng_installed" in scam

    ui = (ROOT / "userland/ui_compat18.c").read_text(encoding="utf-8")
    assert "__atomic_store_n(original,(void *)trampoline,__ATOMIC_RELEASE)" in ui
    assert "zizhan_swizzle_release_imp" in ui
    assert "__atomic_store_n(&scene_orient_original,(void(*)(id,SEL,id,id,id))p_own,__ATOMIC_RELEASE)" in ui

    print("PASS phase64-audit source invariants")


def main() -> None:
    run_cpp_asan()
    run_oslog_print_asan()
    run_darwin_objc_cf_asan()
    check_source_invariants()
    print("PASS phase64-audit (all checks)")


if __name__ == "__main__":
    main()
