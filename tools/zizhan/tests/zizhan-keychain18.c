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

int main(void)
{
    test_item_key();
    test_strip_non_plist_and_serialize();
    test_match_limit_all();
    test_du453_persistent_ref_numeric_limit_and_key_tag();
    printf("PASS zizhan-keychain18 (item_key, non-plist strip >64 keys + depth>8 + CFPropertyListCreateData, m_LimitAll/numeric, persistentRef, atag)\n");
    return 0;
}
