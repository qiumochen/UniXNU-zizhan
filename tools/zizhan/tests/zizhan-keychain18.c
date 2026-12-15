/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DU-373: Host CoreFoundation ASan/UBSan test for userland/zizhan-keychain18.h */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../../../userland/zizhan-keychain18.h"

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

int main(void)
{
    test_item_key();
    test_strip_non_plist_and_serialize();
    test_match_limit_all();
    test_du453_persistent_ref_numeric_limit_and_key_tag();
    test_du478_wildcard_store_scan_and_sync_flags();
    test_du497_access_group_and_partial_update();
    test_du561_internet_password_key_class_and_combined_pref();
    test_du572_certificate_identity_and_malformed_query_guard();
    test_phase81_long_utf8_attr_and_max_persistent_ref();
    printf("PASS zizhan-keychain18 (item_key, non-plist strip >64 keys + depth>8 + CFPropertyListCreateData, m_LimitAll/numeric, persistentRef+combined, atag/klbl/kcls, inet srvr/port, wildcard sync/dp, agrp/partial-update)\n");
    return 0;
}
