/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DU-373 / UAT-45: Host ASan/UBSan + TSan test for userland/zizhan-keychain18.h */
#ifndef _DEFAULT_SOURCE
#define _DEFAULT_SOURCE 1
#endif
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE 1
#endif
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../../../userland/zizhan-keychain18.h"

static void test_uat45_pure_c_pref_and_bplist_validators(void)
{
    /* 1. Persistent-ref byte bounds & embedded NUL checks */
    const char *ok_pref = "zizhan-kc-pref:genp|svc|acct|";
    assert(zizhan_kc_pref_bytes_valid((const uint8_t *)ok_pref, strlen(ok_pref)));
    assert(!zizhan_kc_pref_bytes_valid(NULL, 32u));
    assert(!zizhan_kc_pref_bytes_valid((const uint8_t *)"zizhan-kc-pref:", 15u));
    assert(!zizhan_kc_pref_bytes_valid((const uint8_t *)"wrong-kc-pref:abc", 17u));

    uint8_t nul_pref[32];
    memcpy(nul_pref, "zizhan-kc-pref:abc\0def", 22u);
    assert(!zizhan_kc_pref_bytes_valid(nul_pref, 22u));

    uint8_t max_pref[ZIZHAN_KC_PREF_PREFIX_LEN + ZIZHAN_KC_PREF_MAX_PAYLOAD + 2u];
    memcpy(max_pref, ZIZHAN_KC_PREF_PREFIX, ZIZHAN_KC_PREF_PREFIX_LEN);
    memset(max_pref + ZIZHAN_KC_PREF_PREFIX_LEN, 'a', ZIZHAN_KC_PREF_MAX_PAYLOAD + 2u);
    assert(zizhan_kc_pref_bytes_valid(max_pref, ZIZHAN_KC_PREF_PREFIX_LEN + ZIZHAN_KC_PREF_MAX_PAYLOAD));
    assert(!zizhan_kc_pref_bytes_valid(max_pref, ZIZHAN_KC_PREF_PREFIX_LEN + ZIZHAN_KC_PREF_MAX_PAYLOAD + 1u));

    /* 2. Binary & XML plist pre-validation against truncated / corrupt magic / OOB trailers */
    assert(!zizhan_kc_plist_bytes_sane(NULL, 10u));
    assert(!zizhan_kc_plist_bytes_sane((const uint8_t *)"", 0u));
    assert(!zizhan_kc_plist_bytes_sane((const uint8_t *)"NOTPLIST0000000000000000000000000000000000", 42u));
    assert(!zizhan_kc_plist_bytes_sane((const uint8_t *)"bplist00short", 13u));
    assert(zizhan_kc_plist_bytes_sane((const uint8_t *)"  \n<?xml version=\"1.0\"?>", 24u));
    assert(zizhan_kc_plist_bytes_sane((const uint8_t *)"<plist version=\"1.0\"></plist>", 30u));

    /* Minimal valid bplist00 layout: 8B header + 1B object + 1B offset table + 32B trailer = 42B */
    uint8_t bp[42];
    memset(bp, 0, sizeof(bp));
    memcpy(bp, "bplist00", 8u);
    bp[8] = 0xd0u; /* empty dict */
    bp[9] = 0x08u; /* object 0 offset = 8 */
    uint8_t *tr = bp + 10u;
    tr[6] = 1u;  /* offset_size = 1 */
    tr[7] = 1u;  /* ref_size = 1 */
    tr[15] = 1u; /* num_objs = 1 */
    tr[23] = 0u; /* top_obj = 0 */
    tr[31] = 9u; /* offset_table_offset = 9 */
    assert(zizhan_kc_plist_bytes_sane(bp, sizeof(bp)));

    /* Corrupt trailer cases: bad offset_size, top_obj >= num_objs, OOB offset table, huge num_objs */
    bp[10 + 6] = 3u;
    assert(!zizhan_kc_plist_bytes_sane(bp, sizeof(bp)));
    bp[10 + 6] = 1u;
    bp[10 + 23] = 1u; /* top_obj == num_objs */
    assert(!zizhan_kc_plist_bytes_sane(bp, sizeof(bp)));
    bp[10 + 23] = 0u;
    bp[10 + 31] = 5u; /* offset_table_offset < 8 */
    assert(!zizhan_kc_plist_bytes_sane(bp, sizeof(bp)));
    bp[10 + 31] = 10u; /* offset_table_offset == body_end */
    assert(!zizhan_kc_plist_bytes_sane(bp, sizeof(bp)));
    bp[10 + 31] = 9u;
    bp[10 + 15] = 2u; /* 2 objects > 1 byte remaining before trailer */
    assert(!zizhan_kc_plist_bytes_sane(bp, sizeof(bp)));
}

#if defined(__APPLE__)

static void test_item_key(void)
{
    CFStringRef k0 = zizhan_kc_item_key(NULL);
    assert(k0 != NULL);
    assert(CFStringCompare(k0, CFSTR("genp|||"), 0) == kCFCompareEqualTo);
    CFRelease(k0);

    CFMutableDictionaryRef d = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(d, CFSTR("class"), CFSTR("inet"));
    CFDictionarySetValue(d, CFSTR("svce"), CFSTR("com.example.app"));
    CFDictionarySetValue(d, CFSTR("acct"), CFSTR("alice"));
    /* Non-string value for sdmn must be ignored cleanly without crashing. */
    int num = 42;
    CFNumberRef nref = CFNumberCreate(NULL, kCFNumberIntType, &num);
    CFDictionarySetValue(d, CFSTR("sdmn"), nref);
    CFRelease(nref);

    CFStringRef k1 = zizhan_kc_item_key(d);
    assert(k1 != NULL);
    assert(CFStringCompare(k1, CFSTR("inet|com.example.app|alice|"), 0) == kCFCompareEqualTo);
    CFRelease(k1);
    CFRelease(d);
}

static void test_strip_non_plist_and_serialize(void)
{
    CFMutableDictionaryRef entry = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const uint8_t secret[] = { 0xde, 0xad, 0xbe, 0xef };
    CFDataRef vdata = CFDataCreate(NULL, secret, sizeof(secret));
    CFDictionarySetValue(entry, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(entry, CFSTR("svce"), CFSTR("biometric-svc"));
    CFDictionarySetValue(entry, CFSTR("v_Data"), vdata);
    CFDictionarySetValue(entry, CFSTR("sync"), kCFBooleanTrue);

    /* Non-plist objects: CFNull (like LAContext/SecAccessControlRef), CFSet, CFURL */
    CFDictionarySetValue(entry, CFSTR("accc"), kCFNull);
    CFSetRef sref = CFSetCreate(NULL, (const void **)&vdata, 1, &kCFTypeSetCallBacks);
    CFDictionarySetValue(entry, CFSTR("useAuthCtx"), sref);
    CFRelease(sref);

    /* Nested array containing a non-plist item must be stripped as unsafe. */
    const void *bad_arr_vals[2] = { CFSTR("ok"), kCFNull };
    CFArrayRef bad_arr = CFArrayCreate(NULL, bad_arr_vals, 2, &kCFTypeArrayCallBacks);
    CFDictionarySetValue(entry, CFSTR("bad_arr"), bad_arr);
    CFRelease(bad_arr);

    /* Nested safe array/dict must survive. */
    const void *good_arr_vals[2] = { CFSTR("ok"), vdata };
    CFArrayRef good_arr = CFArrayCreate(NULL, good_arr_vals, 2, &kCFTypeArrayCallBacks);
    CFDictionarySetValue(entry, CFSTR("good_arr"), good_arr);
    CFRelease(good_arr);

    /* Depth > 8 nesting must be rejected cleanly without stack overflow. */
    CFTypeRef deep = CFRetain(CFSTR("leaf"));
    for (int i = 0; i < 12; ++i) {
        const void *vals[1] = { deep };
        CFArrayRef next = CFArrayCreate(NULL, vals, 1, &kCFTypeArrayCallBacks);
        CFRelease(deep);
        deep = next;
    }
    CFDictionarySetValue(entry, CFSTR("too_deep"), deep);
    CFRelease(deep);

    /* >64 keys to exercise the heap-allocated malloc/free branch in zizhan_kc_strip_non_plist */
    for (int i = 0; i < 80; ++i) {
        char kname[32];
        snprintf(kname, sizeof(kname), "extra_%02d", i);
        CFStringRef ks = CFStringCreateWithCString(NULL, kname, kCFStringEncodingASCII);
        CFDictionarySetValue(entry, ks, (i % 10 == 0) ? (CFTypeRef)kCFNull : (CFTypeRef)CFSTR("v"));
        CFRelease(ks);
    }

    zizhan_kc_strip_non_plist(entry);

    assert(CFDictionaryContainsKey(entry, CFSTR("v_Data")));
    assert(CFDictionaryContainsKey(entry, CFSTR("good_arr")));
    assert(!CFDictionaryContainsKey(entry, CFSTR("accc")));
    assert(!CFDictionaryContainsKey(entry, CFSTR("useAuthCtx")));
    assert(!CFDictionaryContainsKey(entry, CFSTR("bad_arr")));
    assert(!CFDictionaryContainsKey(entry, CFSTR("too_deep")));
    assert(!CFDictionaryContainsKey(entry, CFSTR("extra_00")));
    assert(CFDictionaryContainsKey(entry, CFSTR("extra_01")));

    /* Must now serialize cleanly with CFPropertyListCreateData! */
    CFErrorRef err = NULL;
    CFDataRef plist = CFPropertyListCreateData(NULL, entry, kCFPropertyListBinaryFormat_v1_0, 0, &err);
    assert(plist != NULL && err == NULL);
    CFRelease(plist);
    CFRelease(vdata);
    CFRelease(entry);
}

static void test_match_limit_all(void)
{
    CFMutableDictionaryRef entry = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const uint8_t payload[] = { 'o', 'k' };
    CFDataRef vdata = CFDataCreate(NULL, payload, sizeof(payload));
    CFDictionarySetValue(entry, CFSTR("svce"), CFSTR("svc1"));
    CFDictionarySetValue(entry, CFSTR("v_Data"), vdata);

    CFMutableDictionaryRef q = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(q, CFSTR("r_Data"), kCFBooleanTrue);

    /* Default (no m_LimitAll): returns CFDataRef directly */
    CFTypeRef r1 = zizhan_kc_format_copy_result(q, entry);
    assert(r1 != NULL && CFGetTypeID(r1) == CFDataGetTypeID());
    CFRelease(r1);

    /* m_LimitAll + r_Data: returns CFArrayRef[1] containing CFDataRef */
    CFDictionarySetValue(q, CFSTR("m_Limit"), CFSTR("m_LimitAll"));
    CFTypeRef r2 = zizhan_kc_format_copy_result(q, entry);
    assert(r2 != NULL && CFGetTypeID(r2) == CFArrayGetTypeID());
    assert(CFArrayGetCount((CFArrayRef)r2) == 1);
    assert(CFGetTypeID(CFArrayGetValueAtIndex((CFArrayRef)r2, 0)) == CFDataGetTypeID());
    CFRelease(r2);

    /* m_LimitAll + r_Data + r_Attributes: returns CFArrayRef[1] containing CFDictionaryRef */
    CFDictionarySetValue(q, CFSTR("r_Attributes"), kCFBooleanTrue);
    CFTypeRef r3 = zizhan_kc_format_copy_result(q, entry);
    assert(r3 != NULL && CFGetTypeID(r3) == CFArrayGetTypeID());
    assert(CFArrayGetCount((CFArrayRef)r3) == 1);
    assert(CFGetTypeID(CFArrayGetValueAtIndex((CFArrayRef)r3, 0)) == CFDictionaryGetTypeID());
    CFRelease(r3);

    CFRelease(q);
    CFRelease(vdata);
    CFRelease(entry);
}

static void test_du453_persistent_ref_numeric_limit_and_key_tag(void)
{
    /* 1. kSecClassKey items with atag (CFDataRef) + labl must not collide on "keys|||" */
    CFMutableDictionaryRef kA = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const uint8_t tagA[] = { 0xaa, 0x01 };
    CFDataRef dTagA = CFDataCreate(NULL, tagA, sizeof(tagA));
    CFDictionarySetValue(kA, CFSTR("class"), CFSTR("keys"));
    CFDictionarySetValue(kA, CFSTR("atag"), dTagA);
    CFDictionarySetValue(kA, CFSTR("labl"), CFSTR("ec-sign"));
    CFStringRef sA = zizhan_kc_item_key(kA);
    assert(CFStringCompare(sA, CFSTR("keys|aa01|ec-sign|"), 0) == kCFCompareEqualTo);

    /* 2. r_PersistentRef returns CFDataRef that round-trips via v_PersistentRef */
    CFMutableDictionaryRef qPref = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qPref, CFSTR("r_PersistentRef"), kCFBooleanTrue);
    CFTypeRef pref = zizhan_kc_format_copy_result(qPref, kA);
    assert(pref != NULL && CFGetTypeID(pref) == CFDataGetTypeID());

    CFMutableDictionaryRef qLookup = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qLookup, CFSTR("v_PersistentRef"), pref);
    CFStringRef sDecoded = zizhan_kc_item_key(qLookup);
    assert(CFStringCompare(sDecoded, sA, 0) == kCFCompareEqualTo);

    /* 3. Numeric m_Limit > 1 wraps in CFArrayRef, m_Limit == 1 stays scalar */
    int lim5 = 5;
    CFNumberRef n5 = CFNumberCreate(NULL, kCFNumberIntType, &lim5);
    CFDictionarySetValue(qPref, CFSTR("m_Limit"), n5);
    CFTypeRef arrPref = zizhan_kc_format_copy_result(qPref, kA);
    assert(arrPref != NULL && CFGetTypeID(arrPref) == CFArrayGetTypeID());
    assert(CFArrayGetCount((CFArrayRef)arrPref) == 1);
    assert(CFGetTypeID(CFArrayGetValueAtIndex((CFArrayRef)arrPref, 0)) == CFDataGetTypeID());

    int lim1 = 1;
    CFNumberRef n1 = CFNumberCreate(NULL, kCFNumberIntType, &lim1);
    CFDictionarySetValue(qPref, CFSTR("m_Limit"), n1);
    CFTypeRef onePref = zizhan_kc_format_copy_result(qPref, kA);
    assert(onePref != NULL && CFGetTypeID(onePref) == CFDataGetTypeID());

    CFRelease(onePref);
    CFRelease(n1);
    CFRelease(arrPref);
    CFRelease(n5);
    CFRelease(sDecoded);
    CFRelease(qLookup);
    CFRelease(pref);
    CFRelease(qPref);
    CFRelease(sA);
    CFRelease(dTagA);
    CFRelease(kA);
}

static void test_du478_wildcard_store_scan_and_sync_flags(void)
{
    CFMutableDictionaryRef store = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);

    const uint8_t pw1[] = { 'p', '1' };
    const uint8_t pw2[] = { 'p', '2' };
    CFDataRef d1 = CFDataCreate(NULL, pw1, sizeof(pw1));
    CFDataRef d2 = CFDataCreate(NULL, pw2, sizeof(pw2));

    /* Two accounts under same service: alice (sync=false), bob (sync=true) */
    CFMutableDictionaryRef e1 = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(e1, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(e1, CFSTR("svce"), CFSTR("com.app.auth"));
    CFDictionarySetValue(e1, CFSTR("acct"), CFSTR("alice"));
    CFDictionarySetValue(e1, CFSTR("v_Data"), d1);
    CFDictionarySetValue(e1, CFSTR("r_PersistentRef"), kCFBooleanTrue);
    zizhan_kc_strip_return_flags(e1);
    assert(!CFDictionaryContainsKey(e1, CFSTR("r_PersistentRef")));
    CFStringRef k1 = zizhan_kc_item_key(e1);
    CFDictionarySetValue(store, k1, e1);

    CFMutableDictionaryRef e2 = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(e2, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(e2, CFSTR("svce"), CFSTR("com.app.auth"));
    CFDictionarySetValue(e2, CFSTR("acct"), CFSTR("bob"));
    CFDictionarySetValue(e2, CFSTR("sync"), kCFBooleanTrue);
    CFDictionarySetValue(e2, CFSTR("nleg"), kCFBooleanTrue);
    CFDictionarySetValue(e2, CFSTR("v_Data"), d2);
    assert(zizhan_kc_query_wants_sync_or_dp(e2));
    CFStringRef k2 = zizhan_kc_item_key(e2);
    CFDictionarySetValue(store, k2, e2);

    /* Query by svce-only with m_LimitAll + sync="syna" (kSecAttrSynchronizableAny) -> 2 results */
    CFMutableDictionaryRef qAll = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qAll, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(qAll, CFSTR("svce"), CFSTR("com.app.auth"));
    CFDictionarySetValue(qAll, CFSTR("sync"), CFSTR("syna"));
    CFDictionarySetValue(qAll, CFSTR("m_Limit"), CFSTR("m_LimitAll"));
    CFDictionarySetValue(qAll, CFSTR("r_Attributes"), kCFBooleanTrue);
    CFTypeRef resAll = NULL;
    assert(zizhan_kc_copy_matching_store(store, qAll, &resAll));
    assert(resAll != NULL && CFGetTypeID(resAll) == CFArrayGetTypeID());
    assert(CFArrayGetCount((CFArrayRef)resAll) == 2);
    CFRelease(resAll);

    /* Query with sync=true -> only bob (1 result) */
    CFDictionarySetValue(qAll, CFSTR("sync"), kCFBooleanTrue);
    CFTypeRef resSync = NULL;
    assert(zizhan_kc_copy_matching_store(store, qAll, &resSync));
    assert(resSync != NULL && CFGetTypeID(resSync) == CFArrayGetTypeID());
    assert(CFArrayGetCount((CFArrayRef)resSync) == 1);
    CFRelease(resSync);

    /* Query with sync=false -> only alice (1 result) */
    CFDictionarySetValue(qAll, CFSTR("sync"), kCFBooleanFalse);
    CFTypeRef resLocal = NULL;
    assert(zizhan_kc_copy_matching_store(store, qAll, &resLocal));
    assert(resLocal != NULL && CFGetTypeID(resLocal) == CFArrayGetTypeID());
    assert(CFArrayGetCount((CFArrayRef)resLocal) == 1);
    CFRelease(resLocal);

    /* Query non-existent service -> false */
    CFDictionarySetValue(qAll, CFSTR("svce"), CFSTR("com.none.svc"));
    CFTypeRef resNone = NULL;
    assert(!zizhan_kc_copy_matching_store(store, qAll, &resNone));
    assert(resNone == NULL);

    /* Wildcard SecItemDelete by svce + sync="syna" removes both alice and bob */
    CFDictionarySetValue(qAll, CFSTR("svce"), CFSTR("com.app.auth"));
    CFDictionarySetValue(qAll, CFSTR("sync"), CFSTR("syna"));
    assert(zizhan_kc_delete_matching_store(store, qAll) == 2);
    assert(CFDictionaryGetCount(store) == 0);
    assert(zizhan_kc_delete_matching_store(store, qAll) == 0);

    CFRelease(qAll);
    CFRelease(k2);
    CFRelease(e2);
    CFRelease(k1);
    CFRelease(e1);
    CFRelease(d2);
    CFRelease(d1);
    CFRelease(store);
}

static void test_du497_access_group_and_partial_update(void)
{
    CFMutableDictionaryRef store = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const uint8_t v1[] = { 'a', '1' };
    const uint8_t v2[] = { 'b', '2' };
    const uint8_t v3[] = { 'c', '3' };
    CFDataRef d1 = CFDataCreate(NULL, v1, sizeof(v1));
    CFDataRef d2 = CFDataCreate(NULL, v2, sizeof(v2));
    CFDataRef d3 = CFDataCreate(NULL, v3, sizeof(v3));

    /* Same svce+acct in two distinct kSecAttrAccessGroup ("agrp") values must not collide */
    CFMutableDictionaryRef eA = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(eA, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(eA, CFSTR("svce"), CFSTR("com.shared.svc"));
    CFDictionarySetValue(eA, CFSTR("acct"), CFSTR("tok"));
    CFDictionarySetValue(eA, CFSTR("agrp"), CFSTR("TEAM.group.a"));
    CFDictionarySetValue(eA, CFSTR("labl"), CFSTR("label-keep-a"));
    CFDictionarySetValue(eA, CFSTR("v_Data"), d1);
    CFStringRef kA = zizhan_kc_item_key(eA);
    assert(CFStringCompare(kA, CFSTR("genp|com.shared.svc|tok||TEAM.group.a"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, kA, eA);

    CFMutableDictionaryRef eB = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(eB, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(eB, CFSTR("svce"), CFSTR("com.shared.svc"));
    CFDictionarySetValue(eB, CFSTR("acct"), CFSTR("tok"));
    CFDictionarySetValue(eB, CFSTR("agrp"), CFSTR("TEAM.group.b"));
    CFDictionarySetValue(eB, CFSTR("v_Data"), d2);
    CFStringRef kB = zizhan_kc_item_key(eB);
    assert(CFStringCompare(kB, CFSTR("genp|com.shared.svc|tok||TEAM.group.b"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, kB, eB);
    assert(CFDictionaryGetCount(store) == 2);

    /* Partial SecItemUpdate on group.a only changes v_Data while preserving labl and leaving group.b untouched */
    CFMutableDictionaryRef qUpd = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qUpd, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(qUpd, CFSTR("svce"), CFSTR("com.shared.svc"));
    CFDictionarySetValue(qUpd, CFSTR("agrp"), CFSTR("TEAM.group.a"));
    CFMutableDictionaryRef attrs = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(attrs, CFSTR("v_Data"), d3);
    CFDictionarySetValue(attrs, CFSTR("badNull"), kCFNull);
    assert(zizhan_kc_update_matching_store(store, qUpd, attrs) == 1);

    CFDictionaryRef curA = (CFDictionaryRef)CFDictionaryGetValue(store, kA);
    assert(curA != NULL);
    assert(CFEqual(CFDictionaryGetValue(curA, CFSTR("v_Data")), d3));
    assert(CFEqual(CFDictionaryGetValue(curA, CFSTR("labl")), CFSTR("label-keep-a")));
    assert(!CFDictionaryContainsKey(curA, CFSTR("badNull")));

    CFDictionaryRef curB = (CFDictionaryRef)CFDictionaryGetValue(store, kB);
    assert(curB != NULL && CFEqual(CFDictionaryGetValue(curB, CFSTR("v_Data")), d2));

    /* Update that renames acct atomically re-keys store without leaving stale duplicate */
    CFMutableDictionaryRef renameAttrs = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(renameAttrs, CFSTR("acct"), CFSTR("tok-renamed"));
    assert(zizhan_kc_update_matching_store(store, qUpd, renameAttrs) == 1);
    assert(CFDictionaryGetCount(store) == 2);
    assert(!CFDictionaryContainsKey(store, kA));
    assert(CFDictionaryContainsKey(store, CFSTR("genp|com.shared.svc|tok-renamed||TEAM.group.a")));

    CFRelease(renameAttrs);
    CFRelease(attrs);
    CFRelease(qUpd);
    CFRelease(kB);
    CFRelease(eB);
    CFRelease(kA);
    CFRelease(eA);
    CFRelease(d3);
    CFRelease(d2);
    CFRelease(d1);
    CFRelease(store);
}

static void test_du561_internet_password_key_class_and_combined_pref(void)
{
    CFMutableDictionaryRef store = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const uint8_t p1[] = { 'n', 'a', 's' };
    const uint8_t p2[] = { 'c', 'l', 'd' };
    const uint8_t pubb[] = { 0x04, 0xaa };
    const uint8_t prvb[] = { 0x05, 0xbb };
    const uint8_t hashb[] = { 0xde, 0xad, 0xbe, 0xef };
    CFDataRef d1 = CFDataCreate(NULL, p1, sizeof(p1));
    CFDataRef d2 = CFDataCreate(NULL, p2, sizeof(p2));
    CFDataRef dPub = CFDataCreate(NULL, pubb, sizeof(pubb));
    CFDataRef dPrv = CFDataCreate(NULL, prvb, sizeof(prvb));
    CFDataRef dHash = CFDataCreate(NULL, hashb, sizeof(hashb));
    int port443 = 443;
    int port8443 = 8443;
    CFNumberRef n443 = CFNumberCreate(NULL, kCFNumberIntType, &port443);
    CFNumberRef n8443 = CFNumberCreate(NULL, kCFNumberIntType, &port8443);

    /* 1. Two kSecClassInternetPassword entries for the same acct on different servers/ports must not collide */
    CFMutableDictionaryRef i1 = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(i1, CFSTR("class"), CFSTR("inet"));
    CFDictionarySetValue(i1, CFSTR("srvr"), CFSTR("nas.example.test"));
    CFDictionarySetValue(i1, CFSTR("acct"), CFSTR("alice"));
    CFDictionarySetValue(i1, CFSTR("ptcl"), CFSTR("htps"));
    CFDictionarySetValue(i1, CFSTR("port"), n443);
    CFDictionarySetValue(i1, CFSTR("v_Data"), d1);
    CFStringRef ki1 = zizhan_kc_item_key(i1);
    assert(CFStringCompare(ki1, CFSTR("inet|nas.example.test|alice|htps:443"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, ki1, i1);

    CFMutableDictionaryRef i2 = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(i2, CFSTR("class"), CFSTR("inet"));
    CFDictionarySetValue(i2, CFSTR("srvr"), CFSTR("nas.example.test"));
    CFDictionarySetValue(i2, CFSTR("acct"), CFSTR("alice"));
    CFDictionarySetValue(i2, CFSTR("ptcl"), CFSTR("htps"));
    CFDictionarySetValue(i2, CFSTR("port"), n8443);
    CFDictionarySetValue(i2, CFSTR("v_Data"), d2);
    CFStringRef ki2 = zizhan_kc_item_key(i2);
    assert(CFStringCompare(ki2, CFSTR("inet|nas.example.test|alice|htps:8443"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, ki2, i2);
    assert(CFDictionaryGetCount(store) == 2);

    /* Query by srvr + port=8443 with combined r_Attributes + r_PersistentRef returns dict WITH v_PersistentRef */
    CFMutableDictionaryRef qInet = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qInet, CFSTR("class"), CFSTR("inet"));
    CFDictionarySetValue(qInet, CFSTR("srvr"), CFSTR("nas.example.test"));
    CFDictionarySetValue(qInet, CFSTR("port"), n8443);
    CFDictionarySetValue(qInet, CFSTR("r_Attributes"), kCFBooleanTrue);
    CFDictionarySetValue(qInet, CFSTR("r_PersistentRef"), kCFBooleanTrue);
    CFTypeRef resInet = NULL;
    assert(zizhan_kc_copy_matching_store(store, qInet, &resInet));
    assert(resInet != NULL && CFGetTypeID(resInet) == CFDictionaryGetTypeID());
    CFDataRef pref = (CFDataRef)CFDictionaryGetValue((CFDictionaryRef)resInet, CFSTR("v_PersistentRef"));
    assert(pref != NULL && CFGetTypeID(pref) == CFDataGetTypeID());
    assert(CFEqual(CFDictionaryGetValue((CFDictionaryRef)resInet, CFSTR("v_Data")), d2));
    /* PersistentRef round-trips back to exact key */
    CFMutableDictionaryRef qPref = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qPref, CFSTR("v_PersistentRef"), pref);
    CFStringRef kRound = zizhan_kc_item_key(qPref);
    assert(CFStringCompare(kRound, ki2, 0) == kCFCompareEqualTo);
    CFRelease(kRound);
    CFRelease(qPref);
    CFRelease(resInet);
    CFRelease(qInet);

    /* 2. kSecClassKey public/private pair sharing same klbl hash disambiguates via kcls */
    CFMutableDictionaryRef kPub = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(kPub, CFSTR("class"), CFSTR("keys"));
    CFDictionarySetValue(kPub, CFSTR("klbl"), dHash);
    CFDictionarySetValue(kPub, CFSTR("kcls"), CFSTR("0"));
    CFDictionarySetValue(kPub, CFSTR("v_Data"), dPub);
    CFStringRef kkPub = zizhan_kc_item_key(kPub);
    assert(CFStringCompare(kkPub, CFSTR("keys|deadbeef||0"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, kkPub, kPub);

    CFMutableDictionaryRef kPrv = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(kPrv, CFSTR("class"), CFSTR("keys"));
    CFDictionarySetValue(kPrv, CFSTR("klbl"), dHash);
    CFDictionarySetValue(kPrv, CFSTR("kcls"), CFSTR("1"));
    CFDictionarySetValue(kPrv, CFSTR("v_Data"), dPrv);
    CFStringRef kkPrv = zizhan_kc_item_key(kPrv);
    assert(CFStringCompare(kkPrv, CFSTR("keys|deadbeef||1"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, kkPrv, kPrv);
    assert(CFDictionaryGetCount(store) == 4);

    /* Query private key by klbl + kcls=1 */
    CFMutableDictionaryRef qKey = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qKey, CFSTR("class"), CFSTR("keys"));
    CFDictionarySetValue(qKey, CFSTR("klbl"), dHash);
    CFDictionarySetValue(qKey, CFSTR("kcls"), CFSTR("1"));
    CFDictionarySetValue(qKey, CFSTR("r_Data"), kCFBooleanTrue);
    CFTypeRef resKey = NULL;
    assert(zizhan_kc_copy_matching_store(store, qKey, &resKey));
    assert(resKey != NULL && CFEqual(resKey, dPrv));
    CFRelease(resKey);
    CFRelease(qKey);

    CFRelease(kkPrv);
    CFRelease(kPrv);
    CFRelease(kkPub);
    CFRelease(kPub);
    CFRelease(ki2);
    CFRelease(i2);
    CFRelease(ki1);
    CFRelease(i1);
    CFRelease(n8443);
    CFRelease(n443);
    CFRelease(dHash);
    CFRelease(dPrv);
    CFRelease(dPub);
    CFRelease(d2);
    CFRelease(d1);
    CFRelease(store);
}

static void test_du572_certificate_identity_and_malformed_query_guard(void)
{
    CFMutableDictionaryRef store = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const uint8_t issrBytes[] = { 0x30, 0x0a, 0xca, 0x01 };
    const uint8_t slnr1Bytes[] = { 0x00, 0x01 };
    const uint8_t slnr2Bytes[] = { 0x00, 0x02 };
    const uint8_t cert1Der[] = { 0x30, 0x82, 0x01, 0x01 };
    const uint8_t cert2Der[] = { 0x30, 0x82, 0x02, 0x02 };
    CFDataRef dIssr = CFDataCreate(NULL, issrBytes, sizeof(issrBytes));
    CFDataRef dSlnr1 = CFDataCreate(NULL, slnr1Bytes, sizeof(slnr1Bytes));
    CFDataRef dSlnr2 = CFDataCreate(NULL, slnr2Bytes, sizeof(slnr2Bytes));
    CFDataRef dC1 = CFDataCreate(NULL, cert1Der, sizeof(cert1Der));
    CFDataRef dC2 = CFDataCreate(NULL, cert2Der, sizeof(cert2Der));

    /* Two certificates from same issuer with distinct serial numbers must NOT collide */
    CFMutableDictionaryRef c1 = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(c1, CFSTR("class"), CFSTR("cert"));
    CFDictionarySetValue(c1, CFSTR("issr"), dIssr);
    CFDictionarySetValue(c1, CFSTR("slnr"), dSlnr1);
    CFDictionarySetValue(c1, CFSTR("v_Data"), dC1);
    CFStringRef k1 = zizhan_kc_item_key(c1);
    assert(CFStringCompare(k1, CFSTR("cert|300aca01||0001"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, k1, c1);

    CFMutableDictionaryRef c2 = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(c2, CFSTR("class"), CFSTR("cert"));
    CFDictionarySetValue(c2, CFSTR("issr"), dIssr);
    CFDictionarySetValue(c2, CFSTR("slnr"), dSlnr2);
    CFDictionarySetValue(c2, CFSTR("v_Data"), dC2);
    CFStringRef k2 = zizhan_kc_item_key(c2);
    assert(CFStringCompare(k2, CFSTR("cert|300aca01||0002"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, k2, c2);
    assert(CFDictionaryGetCount(store) == 2);

    /* Query by issuer with m_LimitAll -> returns both certs; delete by issr+slnr2 -> removes only c2 */
    CFMutableDictionaryRef qAll = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qAll, CFSTR("class"), CFSTR("cert"));
    CFDictionarySetValue(qAll, CFSTR("issr"), dIssr);
    CFDictionarySetValue(qAll, CFSTR("m_Limit"), CFSTR("m_LimitAll"));
    CFDictionarySetValue(qAll, CFSTR("r_Data"), kCFBooleanTrue);
    CFTypeRef res = NULL;
    assert(zizhan_kc_copy_matching_store(store, qAll, &res));
    assert(res != NULL && CFGetTypeID(res) == CFArrayGetTypeID());
    assert(CFArrayGetCount((CFArrayRef)res) == 2);
    CFRelease(res);

    CFDictionarySetValue(qAll, CFSTR("slnr"), dSlnr2);
    assert(zizhan_kc_delete_matching_store(store, qAll) == 1);
    assert(CFDictionaryGetCount(store) == 1);

    /* Malformed non-dictionary arguments safely return false without crashing */
    assert(!zizhan_kc_query_matches_entry((CFDictionaryRef)CFSTR("not-a-dict"), c1));
    assert(!zizhan_kc_query_matches_entry(qAll, (CFDictionaryRef)CFSTR("not-a-dict")));

    CFRelease(qAll);
    CFRelease(k2);
    CFRelease(c2);
    CFRelease(k1);
    CFRelease(c1);
    CFRelease(dC2);
    CFRelease(dC1);
    CFRelease(dSlnr2);
    CFRelease(dSlnr1);
    CFRelease(dIssr);
    CFRelease(store);
}

static void test_phase81_long_utf8_attr_and_max_persistent_ref(void)
{
    /* Long >= 128-byte svce/acct/agrp values (including multi-byte UTF-8 CJK) must truncate
     * safely on a UTF-8 boundary instead of collapsing to empty strings and colliding. */
    char svc_a[180];
    char svc_b[180];
    memset(svc_a, 'a', 170);
    svc_a[170] = '\0';
    memcpy(svc_a, "com.oauth.token.alpha.", 22);
    memset(svc_b, 'b', 170);
    svc_b[170] = '\0';
    memcpy(svc_b, "com.oauth.token.beta..", 22);

    CFStringRef sA = CFStringCreateWithCString(NULL, svc_a, kCFStringEncodingUTF8);
    CFStringRef sB = CFStringCreateWithCString(NULL, svc_b, kCFStringEncodingUTF8);
    /* 60 CJK chars = 180 UTF-8 bytes (> 128 B buffer) */
    CFMutableStringRef sCjk = CFStringCreateMutable(NULL, 0);
    for (int i = 0; i < 60; ++i) {
        CFStringAppend(sCjk, CFSTR("密"));
    }

    CFMutableDictionaryRef dA = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(dA, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(dA, CFSTR("svce"), sA);
    CFDictionarySetValue(dA, CFSTR("acct"), sCjk);

    CFMutableDictionaryRef dB = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(dB, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(dB, CFSTR("svce"), sB);
    CFDictionarySetValue(dB, CFSTR("acct"), sCjk);

    CFStringRef kA = zizhan_kc_item_key(dA);
    CFStringRef kB = zizhan_kc_item_key(dB);
    assert(kA != NULL && kB != NULL);
    assert(CFStringCompare(kA, CFSTR("genp|||"), 0) != kCFCompareEqualTo);
    assert(CFStringCompare(kA, kB, 0) != kCFCompareEqualTo);

    /* Exact 704-byte v_PersistentRef payload must round-trip through make_persistent_ref losslessly */
    char max_payload[ZIZHAN_KC_PREF_PREFIX_LEN + 704u];
    memcpy(max_payload, ZIZHAN_KC_PREF_PREFIX, ZIZHAN_KC_PREF_PREFIX_LEN);
    memset(max_payload + ZIZHAN_KC_PREF_PREFIX_LEN, 'x', 704u);
    CFDataRef maxPrefIn = CFDataCreate(NULL, (const UInt8 *)max_payload, (CFIndex)sizeof(max_payload));
    CFMutableDictionaryRef dMax = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(dMax, CFSTR("v_PersistentRef"), maxPrefIn);
    CFDataRef maxPrefOut = zizhan_kc_make_persistent_ref(dMax);
    assert(maxPrefOut != NULL);
    assert(CFDataGetLength(maxPrefOut) == (CFIndex)sizeof(max_payload));
    assert(memcmp(CFDataGetBytePtr(maxPrefOut), max_payload, sizeof(max_payload)) == 0);

    CFRelease(maxPrefOut);
    CFRelease(dMax);
    CFRelease(maxPrefIn);
    CFRelease(kB);
    CFRelease(kA);
    CFRelease(dB);
    CFRelease(dA);
    CFRelease(sCjk);
    CFRelease(sB);
    CFRelease(sA);
}

static void test_uat45_corrupt_persistent_ref_and_agrp_isolation(void)
{
    CFMutableDictionaryRef store = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const uint8_t d0b[] = { 'r', 'o', 'o', 't' };
    const uint8_t dAb[] = { 'g', 'r', 'p', 'A' };
    const uint8_t dBb[] = { 'g', 'r', 'p', 'B' };
    CFDataRef d0 = CFDataCreate(NULL, d0b, sizeof(d0b));
    CFDataRef dA = CFDataCreate(NULL, dAb, sizeof(dAb));
    CFDataRef dB = CFDataCreate(NULL, dBb, sizeof(dBb));

    /* Plant sentinel item at default fallback key "genp|||" */
    CFMutableDictionaryRef e0 = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(e0, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(e0, CFSTR("v_Data"), d0);
    CFStringRef k0 = zizhan_kc_item_key(e0);
    assert(CFStringCompare(k0, CFSTR("genp|||"), 0) == kCFCompareEqualTo);
    CFDictionarySetValue(store, k0, e0);

    /* Plant two items with identical svce+acct in distinct agrp groups */
    CFMutableDictionaryRef eA = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(eA, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(eA, CFSTR("svce"), CFSTR("com.iso.svc"));
    CFDictionarySetValue(eA, CFSTR("acct"), CFSTR("shared-acct"));
    CFDictionarySetValue(eA, CFSTR("agrp"), CFSTR("TEAM.iso.A"));
    CFDictionarySetValue(eA, CFSTR("v_Data"), dA);
    CFStringRef kA = zizhan_kc_item_key(eA);
    CFDictionarySetValue(store, kA, eA);

    CFMutableDictionaryRef eB = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(eB, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(eB, CFSTR("svce"), CFSTR("com.iso.svc"));
    CFDictionarySetValue(eB, CFSTR("acct"), CFSTR("shared-acct"));
    CFDictionarySetValue(eB, CFSTR("agrp"), CFSTR("TEAM.iso.B"));
    CFDictionarySetValue(eB, CFSTR("v_Data"), dB);
    CFStringRef kB = zizhan_kc_item_key(eB);
    CFDictionarySetValue(store, kB, eB);

    /* 1. Corrupt v_PersistentRef values MUST NEVER fall back to "genp|||" on copy/update/delete */
    const uint8_t bad_utf8[] = { 'z','i','z','h','a','n','-','k','c','-','p','r','e','f',':', 0xff, 0xfe };
    const uint8_t bad_nul[] = { 'z','i','z','h','a','n','-','k','c','-','p','r','e','f',':', 'a', 0x00, 'b' };
    CFDataRef bad_refs[4];
    bad_refs[0] = CFDataCreate(NULL, (const UInt8 *)"garbage", 7);
    bad_refs[1] = CFDataCreate(NULL, (const UInt8 *)"zizhan-kc-pref:", 15);
    bad_refs[2] = CFDataCreate(NULL, bad_utf8, sizeof(bad_utf8));
    bad_refs[3] = CFDataCreate(NULL, bad_nul, sizeof(bad_nul));

    CFMutableDictionaryRef dummyUpd = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(dummyUpd, CFSTR("v_Data"), dB);

    for (unsigned i = 0u; i < 5u; ++i) {
        CFMutableDictionaryRef qBad = CFDictionaryCreateMutable(
            NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        CFDictionarySetValue(qBad, CFSTR("v_PersistentRef"),
                             (i < 4u) ? (CFTypeRef)bad_refs[i] : (CFTypeRef)CFSTR("not-cfdata"));
        CFTypeRef out = NULL;
        assert(!zizhan_kc_copy_matching_store(store, qBad, &out));
        assert(out == NULL);
        assert(zizhan_kc_update_matching_store(store, qBad, dummyUpd) == 0);
        assert(zizhan_kc_delete_matching_store(store, qBad) == 0);
        CFRelease(qBad);
    }
    /* Sentinel "genp|||" must remain completely intact and unmodified */
    CFDictionaryRef cur0 = (CFDictionaryRef)CFDictionaryGetValue(store, k0);
    assert(cur0 != NULL && CFEqual(CFDictionaryGetValue(cur0, CFSTR("v_Data")), d0));
    assert(CFDictionaryGetCount(store) == 3);

    /* 2. Cross-agrp v_PersistentRef lookup MUST be rejected when query specifies another agrp */
    CFDataRef prefA = zizhan_kc_make_persistent_ref(eA);
    assert(prefA != NULL);
    CFMutableDictionaryRef qCross = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qCross, CFSTR("v_PersistentRef"), prefA);
    CFDictionarySetValue(qCross, CFSTR("agrp"), CFSTR("TEAM.iso.B"));
    CFTypeRef crossRes = NULL;
    assert(!zizhan_kc_copy_matching_store(store, qCross, &crossRes));
    assert(crossRes == NULL);
    assert(zizhan_kc_update_matching_store(store, qCross, dummyUpd) == 0);
    assert(zizhan_kc_delete_matching_store(store, qCross) == 0);
    assert(CFDictionaryGetCount(store) == 3);

    /* 3. Injecting v_PersistentRef in attrsToUpdate is stripped and does not hijack key */
    CFMutableDictionaryRef qA = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionarySetValue(qA, CFSTR("v_PersistentRef"), prefA);
    CFDictionarySetValue(qA, CFSTR("agrp"), CFSTR("TEAM.iso.A"));
    CFMutableDictionaryRef hijackUpd = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDataRef prefB = zizhan_kc_make_persistent_ref(eB);
    CFDictionarySetValue(hijackUpd, CFSTR("v_PersistentRef"), prefB);
    CFDictionarySetValue(hijackUpd, CFSTR("labl"), CFSTR("updated-safe"));
    assert(zizhan_kc_update_matching_store(store, qA, hijackUpd) == 1);
    CFDictionaryRef curA = (CFDictionaryRef)CFDictionaryGetValue(store, kA);
    assert(curA != NULL && !CFDictionaryContainsKey(curA, CFSTR("v_PersistentRef")));
    assert(CFEqual(CFDictionaryGetValue(curA, CFSTR("labl")), CFSTR("updated-safe")));
    assert(CFDictionaryGetCount(store) == 3);

    CFRelease(prefB);
    CFRelease(hijackUpd);
    CFRelease(qA);
    CFRelease(qCross);
    CFRelease(prefA);
    CFRelease(dummyUpd);
    for (unsigned i = 0u; i < 4u; ++i) {
        CFRelease(bad_refs[i]);
    }
    CFRelease(kB);
    CFRelease(eB);
    CFRelease(kA);
    CFRelease(eA);
    CFRelease(k0);
    CFRelease(e0);
    CFRelease(dB);
    CFRelease(dA);
    CFRelease(d0);
    CFRelease(store);
}

static void write_raw_file(const char *path, const void *bytes, size_t len)
{
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    assert(fd >= 0);
    if (len > 0u) {
        ssize_t w = write(fd, bytes, len);
        assert(w == (ssize_t)len);
    }
    close(fd);
}

static void test_uat45_disk_corruption_recovery(void)
{
    char dir_tpl[] = "/tmp/zizhan-kc-rec-XXXXXX";
    char *tdir = mkdtemp(dir_tpl);
    assert(tdir != NULL);
    char plist_path[512];
    char bak_path[544];
    snprintf(plist_path, sizeof(plist_path), "%s/PongKeychain.plist", tdir);
    snprintf(bak_path, sizeof(bak_path), "%s.corrupt", plist_path);

    /* 1. Save a valid store and capture its exact binary plist bytes */
    CFMutableDictionaryRef orig = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFMutableDictionaryRef entry = CFDictionaryCreateMutable(
        NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const uint8_t sec[] = { 0x11, 0x22, 0x33, 0x44 };
    CFDataRef dsec = CFDataCreate(NULL, sec, sizeof(sec));
    CFDictionarySetValue(entry, CFSTR("class"), CFSTR("genp"));
    CFDictionarySetValue(entry, CFSTR("svce"), CFSTR("com.rec.test"));
    CFDictionarySetValue(entry, CFSTR("acct"), CFSTR("u1"));
    CFDictionarySetValue(entry, CFSTR("v_Data"), dsec);
    CFStringRef ek = zizhan_kc_item_key(entry);
    CFDictionarySetValue(orig, ek, entry);
    assert(zizhan_kc_save_file_at_path(plist_path, orig));

    bool read_err = false, recovered = false;
    CFMutableDictionaryRef loaded = zizhan_kc_load_file_at_path(plist_path, &read_err, &recovered);
    assert(loaded != NULL && !read_err && !recovered && CFDictionaryGetCount(loaded) == 1);
    CFRelease(loaded);

    /* Grab serialized binary plist bytes for truncation fuzzing */
    CFDataRef valid_bp = CFPropertyListCreateData(NULL, orig, kCFPropertyListBinaryFormat_v1_0, 0, NULL);
    assert(valid_bp != NULL);
    const UInt8 *bp_ptr = CFDataGetBytePtr(valid_bp);
    const size_t bp_len = (size_t)CFDataGetLength(valid_bp);
    assert(bp_len > 48u);

    /* 2. Zero-byte, bad-magic, truncated-header, truncated-mid, and OOB-trailer files all auto-recover */
    const size_t trunc_lens[4] = { 0u, 12u, 39u, bp_len / 2u };
    for (unsigned i = 0u; i < 4u; ++i) {
        (void)unlink(bak_path);
        write_raw_file(plist_path, bp_ptr, trunc_lens[i]);
        loaded = zizhan_kc_load_file_at_path(plist_path, &read_err, &recovered);
        assert(loaded != NULL && !read_err && recovered && CFDictionaryGetCount(loaded) == 0);
        struct stat st;
        assert(stat(bak_path, &st) == 0);
        CFRelease(loaded);
    }

    const char *bad_magic = "CORRUPT_MAGIC_BYTES_NOT_A_PLIST_0123456789";
    (void)unlink(bak_path);
    write_raw_file(plist_path, bad_magic, strlen(bad_magic));
    loaded = zizhan_kc_load_file_at_path(plist_path, &read_err, &recovered);
    assert(loaded != NULL && !read_err && recovered && CFDictionaryGetCount(loaded) == 0);
    CFRelease(loaded);

    /* Valid bplist00 with corrupted OOB trailer */
    uint8_t *oob_bp = (uint8_t *)malloc(bp_len);
    assert(oob_bp != NULL);
    memcpy(oob_bp, bp_ptr, bp_len);
    memset(oob_bp + bp_len - 24u, 0xff, 24u);
    write_raw_file(plist_path, oob_bp, bp_len);
    free(oob_bp);
    loaded = zizhan_kc_load_file_at_path(plist_path, &read_err, &recovered);
    assert(loaded != NULL && !read_err && recovered && CFDictionaryGetCount(loaded) == 0);
    CFRelease(loaded);

    /* 3. Valid plist with non-dict root (CFArrayRef) auto-recovers */
    const void *arr_v[1] = { CFSTR("oops") };
    CFArrayRef root_arr = CFArrayCreate(NULL, arr_v, 1, &kCFTypeArrayCallBacks);
    CFDataRef arr_bp = CFPropertyListCreateData(NULL, root_arr, kCFPropertyListBinaryFormat_v1_0, 0, NULL);
    assert(arr_bp != NULL);
    write_raw_file(plist_path, CFDataGetBytePtr(arr_bp), (size_t)CFDataGetLength(arr_bp));
    CFRelease(arr_bp);
    CFRelease(root_arr);
    loaded = zizhan_kc_load_file_at_path(plist_path, &read_err, &recovered);
    assert(loaded != NULL && !read_err && recovered && CFDictionaryGetCount(loaded) == 0);
    CFRelease(loaded);

    /* 4. Dict root containing 1 valid entry + 2 corrupt non-dict entries prunes corrupt & preserves valid */
    CFMutableDictionaryRef mixed = CFDictionaryCreateMutableCopy(NULL, 0, orig);
    int bad_int = 99;
    CFNumberRef bad_num = CFNumberCreate(NULL, kCFNumberIntType, &bad_int);
    CFDictionarySetValue(mixed, CFSTR("bad_num_entry"), bad_num);
    CFDictionarySetValue(mixed, CFSTR("bad_str_entry"), CFSTR("not-a-dict"));
    CFDataRef mix_bp = CFPropertyListCreateData(NULL, mixed, kCFPropertyListBinaryFormat_v1_0, 0, NULL);
    assert(mix_bp != NULL);
    write_raw_file(plist_path, CFDataGetBytePtr(mix_bp), (size_t)CFDataGetLength(mix_bp));
    CFRelease(mix_bp);
    CFRelease(bad_num);
    CFRelease(mixed);
    loaded = zizhan_kc_load_file_at_path(plist_path, &read_err, &recovered);
    assert(loaded != NULL && !read_err && recovered && CFDictionaryGetCount(loaded) == 1);
    assert(CFDictionaryContainsKey(loaded, ek));
    /* Saving after recovery persists cleanly */
    assert(zizhan_kc_save_file_at_path(plist_path, loaded));
    CFRelease(loaded);

    (void)unlink(plist_path);
    (void)unlink(bak_path);
    (void)rmdir(tdir);
    CFRelease(valid_bp);
    CFRelease(ek);
    CFRelease(entry);
    CFRelease(dsec);
    CFRelease(orig);
}

typedef struct {
    ZizhanKcStore *kc;
    unsigned tid;
    unsigned ops;
    uint32_t completed;
} KcStressArg;

static void *kc_stress_worker(void *arg)
{
    KcStressArg *sa = (KcStressArg *)arg;
    char agrp_buf[48];
    snprintf(agrp_buf, sizeof(agrp_buf), "TEAM.stress.t%u", sa->tid);
    CFStringRef my_agrp = CFStringCreateWithCString(NULL, agrp_buf, kCFStringEncodingUTF8);
    CFStringRef shared_agrp = CFSTR("TEAM.stress.shared");
    uint32_t ops_done = 0u;

    /* Each cycle executes 5 operations: Add, Copy(v_PersistentRef), Update, Copy(m_LimitAll), Delete
     * 1250 cycles * 5 ops * 8 threads = 50,000 concurrent CRUD operations! */
    const unsigned cycles = sa->ops / 5u;
    for (unsigned c = 0u; c < cycles; ++c) {
        const bool use_shared = ((c & 3u) == 0u);
        const unsigned slot = use_shared ? (c & 15u) : (c & 7u);
        char acct_buf[48];
        snprintf(acct_buf, sizeof(acct_buf), "acct_%u_%u", use_shared ? 99u : sa->tid, slot);
        CFStringRef acct = CFStringCreateWithCString(NULL, acct_buf, kCFStringEncodingUTF8);
        CFStringRef grp = use_shared ? shared_agrp : my_agrp;

        char val_buf[64];
        snprintf(val_buf, sizeof(val_buf), "%s:%u:v1", agrp_buf, c);
        CFDataRef v1 = CFDataCreate(NULL, (const UInt8 *)val_buf, (CFIndex)strlen(val_buf));

        /* Op 1: Add (requesting v_PersistentRef) */
        CFMutableDictionaryRef add_q = CFDictionaryCreateMutable(
            NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        CFDictionarySetValue(add_q, CFSTR("class"), CFSTR("genp"));
        CFDictionarySetValue(add_q, CFSTR("svce"), CFSTR("com.stress.kc"));
        CFDictionarySetValue(add_q, CFSTR("acct"), acct);
        CFDictionarySetValue(add_q, CFSTR("agrp"), grp);
        CFDictionarySetValue(add_q, CFSTR("v_Data"), v1);
        CFDictionarySetValue(add_q, CFSTR("r_PersistentRef"), kCFBooleanTrue);
        CFDictionarySetValue(add_q, CFSTR("accc"), kCFNull); /* non-plist must be stripped */
        CFTypeRef pref = NULL;
        int32_t add_st = zizhan_kc_store_add(sa->kc, add_q, &pref);
        ++ops_done;
        if (!use_shared) {
            assert(add_st == 0 && pref != NULL && CFGetTypeID(pref) == CFDataGetTypeID());
        } else {
            assert(add_st == 0 || add_st == -25299);
        }

        /* Op 2: CopyMatching by v_PersistentRef (isolated) or exact attrs (shared) */
        CFMutableDictionaryRef rd_q = CFDictionaryCreateMutable(
            NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        if (pref) {
            CFDictionarySetValue(rd_q, CFSTR("v_PersistentRef"), pref);
        } else {
            CFDictionarySetValue(rd_q, CFSTR("class"), CFSTR("genp"));
            CFDictionarySetValue(rd_q, CFSTR("svce"), CFSTR("com.stress.kc"));
            CFDictionarySetValue(rd_q, CFSTR("acct"), acct);
        }
        CFDictionarySetValue(rd_q, CFSTR("agrp"), grp);
        CFDictionarySetValue(rd_q, CFSTR("r_Data"), kCFBooleanTrue);
        CFTypeRef rd_out = NULL;
        int32_t rd_st = zizhan_kc_store_copy_matching(sa->kc, rd_q, &rd_out);
        ++ops_done;
        if (!use_shared) {
            assert(rd_st == 0 && rd_out != NULL && CFEqual(rd_out, v1));
        }
        if (rd_out) {
            CFRelease(rd_out);
        }

        /* Op 3: Update value (with non-plist value mixed in) */
        char val2_buf[64];
        snprintf(val2_buf, sizeof(val2_buf), "%s:%u:v2", agrp_buf, c);
        CFDataRef v2 = CFDataCreate(NULL, (const UInt8 *)val2_buf, (CFIndex)strlen(val2_buf));
        CFMutableDictionaryRef upd_attrs = CFDictionaryCreateMutable(
            NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        CFDictionarySetValue(upd_attrs, CFSTR("v_Data"), v2);
        CFDictionarySetValue(upd_attrs, CFSTR("badCtx"), kCFNull);
        int32_t up_st = zizhan_kc_store_update(sa->kc, rd_q, upd_attrs);
        ++ops_done;
        if (!use_shared) {
            assert(up_st == 0);
        } else {
            assert(up_st == 0 || up_st == -25300);
        }

        /* Op 4: Wildcard m_LimitAll scoped to own agrp -> verify zero cross-agrp crosstalk */
        CFMutableDictionaryRef scan_q = CFDictionaryCreateMutable(
            NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        CFDictionarySetValue(scan_q, CFSTR("class"), CFSTR("genp"));
        CFDictionarySetValue(scan_q, CFSTR("svce"), CFSTR("com.stress.kc"));
        CFDictionarySetValue(scan_q, CFSTR("agrp"), my_agrp);
        CFDictionarySetValue(scan_q, CFSTR("m_Limit"), CFSTR("m_LimitAll"));
        CFDictionarySetValue(scan_q, CFSTR("r_Attributes"), kCFBooleanTrue);
        CFTypeRef scan_out = NULL;
        int32_t sc_st = zizhan_kc_store_copy_matching(sa->kc, scan_q, &scan_out);
        ++ops_done;
        if (!use_shared) {
            assert(sc_st == 0 && scan_out != NULL && CFGetTypeID(scan_out) == CFArrayGetTypeID());
        }
        if (scan_out && CFGetTypeID(scan_out) == CFArrayGetTypeID()) {
            const CFIndex cnt = CFArrayGetCount((CFArrayRef)scan_out);
            for (CFIndex i = 0; i < cnt; ++i) {
                CFDictionaryRef item = (CFDictionaryRef)CFArrayGetValueAtIndex((CFArrayRef)scan_out, i);
                assert(CFEqual(CFDictionaryGetValue(item, CFSTR("agrp")), my_agrp));
                CFDataRef vd = (CFDataRef)CFDictionaryGetValue(item, CFSTR("v_Data"));
                assert(vd != NULL && CFDataGetLength(vd) >= (CFIndex)strlen(agrp_buf));
                assert(memcmp(CFDataGetBytePtr(vd), agrp_buf, strlen(agrp_buf)) == 0);
            }
        }
        if (scan_out) {
            CFRelease(scan_out);
        }

        /* Op 5: Delete item */
        int32_t del_st = zizhan_kc_store_delete(sa->kc, rd_q);
        ++ops_done;
        if (!use_shared) {
            assert(del_st == 0);
        } else {
            assert(del_st == 0 || del_st == -25300);
        }

        if (pref) {
            CFRelease(pref);
        }
        CFRelease(scan_q);
        CFRelease(upd_attrs);
        CFRelease(v2);
        CFRelease(rd_q);
        CFRelease(add_q);
        CFRelease(v1);
        CFRelease(acct);
    }

    CFRelease(my_agrp);
    sa->completed = ops_done;
    return NULL;
}

static void test_uat45_50k_concurrent_crud_stress(void)
{
    /* 1. 8 threads * 6,250 ops = 50,000 concurrent CRUD ops (ASan+UBSan & TSan) */
    ZizhanKcStore kc;
    assert(zizhan_kc_store_init(&kc, NULL));
    pthread_t tids[8];
    KcStressArg args[8];
    for (unsigned i = 0u; i < 8u; ++i) {
        args[i].kc = &kc;
        args[i].tid = i;
        args[i].ops = 6250u;
        args[i].completed = 0u;
        assert(pthread_create(&tids[i], NULL, kc_stress_worker, &args[i]) == 0);
    }
    uint32_t total_ops = 0u;
    for (unsigned i = 0u; i < 8u; ++i) {
        assert(pthread_join(tids[i], NULL) == 0);
        total_ops += args[i].completed;
    }
    assert(total_ops == 50000u);
    zizhan_kc_store_destroy(&kc);

    /* 2. File-backed concurrent persistence burst (4 threads * 100 ops = 400 atomic fsync/rename ops) */
    char dir_tpl[] = "/tmp/zizhan-kc-disk-XXXXXX";
    char *tdir = mkdtemp(dir_tpl);
    assert(tdir != NULL);
    char plist_path[512];
    snprintf(plist_path, sizeof(plist_path), "%s/PongKeychain.plist", tdir);

    ZizhanKcStore disk_kc;
    assert(zizhan_kc_store_init(&disk_kc, plist_path));
    pthread_t dtids[4];
    KcStressArg dargs[4];
    for (unsigned i = 0u; i < 4u; ++i) {
        dargs[i].kc = &disk_kc;
        dargs[i].tid = i;
        dargs[i].ops = 100u;
        dargs[i].completed = 0u;
        assert(pthread_create(&dtids[i], NULL, kc_stress_worker, &dargs[i]) == 0);
    }
    for (unsigned i = 0u; i < 4u; ++i) {
        assert(pthread_join(dtids[i], NULL) == 0);
        assert(dargs[i].completed == 100u);
    }
    zizhan_kc_store_destroy(&disk_kc);

    bool read_err = false, recovered = false;
    CFMutableDictionaryRef verify = zizhan_kc_load_file_at_path(plist_path, &read_err, &recovered);
    assert(verify != NULL && !read_err && !recovered);
    CFRelease(verify);
    (void)unlink(plist_path);
    (void)rmdir(tdir);
}
#endif /* defined(__APPLE__) */

int main(void)
{
    test_uat45_pure_c_pref_and_bplist_validators();
#if defined(__APPLE__)
    test_item_key();
    test_strip_non_plist_and_serialize();
    test_match_limit_all();
    test_du453_persistent_ref_numeric_limit_and_key_tag();
    test_du478_wildcard_store_scan_and_sync_flags();
    test_du497_access_group_and_partial_update();
    test_du561_internet_password_key_class_and_combined_pref();
    test_du572_certificate_identity_and_malformed_query_guard();
    test_phase81_long_utf8_attr_and_max_persistent_ref();
    test_uat45_corrupt_persistent_ref_and_agrp_isolation();
    test_uat45_disk_corruption_recovery();
    test_uat45_50k_concurrent_crud_stress();
#endif
    printf("PASS zizhan-keychain18 (item_key, non-plist strip >64 keys + depth>8 + CFPropertyListCreateData, m_LimitAll/numeric, persistentRef+combined, atag/klbl/kcls, inet srvr/port, wildcard sync/dp, agrp/partial-update, UAT-45 50k concurrent CRUD + corrupt recovery)\n");
    return 0;
}
