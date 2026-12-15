/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure CoreFoundation helpers for the sandboxed per-app Keychain fallback in
 * userland/ui_compat18.c (DU-354 / DU-373):
 * - Deterministic composite key builder (`class|svce|acct|sdmn`).
 * - Recursive plist-safety validator and in-place sanitizer that strips
 *   non-plist CF values (e.g. SecAccessControlRef / LAContext / CFNull / CFSet)
 *   before CFPropertyListCreateData so modern biometric-aware apps do not fail
 *   with errSecNotAvailable (-25291).
 * - SecItemCopyMatching result shaper supporting kSecMatchLimitAll (m_LimitAll)
 *   CFArrayRef wrapping.
 */
#ifndef ZIZHAN_KEYCHAIN18_H
#define ZIZHAN_KEYCHAIN18_H

#include <CoreFoundation/CoreFoundation.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ZIZHAN_KC_PREF_PREFIX "zizhan-kc-pref:"
#define ZIZHAN_KC_PREF_PREFIX_LEN 15u

/* Copy UTF-8 bytes of a CFStringRef into out[cap], truncating cleanly on a UTF-8
 * character boundary rather than failing with an empty string when the value exceeds cap. */
static inline void zizhan_kc_copy_utf8_trunc(CFStringRef s, char *out, size_t cap)
{
    if (!out || cap == 0u) {
        return;
    }
    out[0] = '\0';
    if (!s) {
        return;
    }
    if (cap == 1u) {
        return;
    }
    CFIndex used = 0;
    (void)CFStringGetBytes(
        s,
        CFRangeMake(0, CFStringGetLength(s)),
        kCFStringEncodingUTF8,
        0,
        false,
        (UInt8 *)out,
        (CFIndex)(cap - 1u),
        &used);
    if (used < 0) {
        used = 0;
    } else if ((size_t)used >= cap) {
        used = (CFIndex)(cap - 1u);
    }
    out[used] = '\0';
}

static inline void zizhan_kc_format_tag_value(CFTypeRef v, char *out, size_t cap)
{
    if (!out || cap == 0u) {
        return;
    }
    out[0] = '\0';
    if (!v) {
        return;
    }
    const CFTypeID tid = CFGetTypeID(v);
    if (tid == CFStringGetTypeID()) {
        zizhan_kc_copy_utf8_trunc((CFStringRef)v, out, cap);
        return;
    }
    if (tid == CFNumberGetTypeID()) {
        int64_t nv = 0;
        if (CFNumberGetValue((CFNumberRef)v, kCFNumberSInt64Type, &nv)) {
            snprintf(out, cap, "%lld", (long long)nv);
        }
        return;
    }
    if (tid == CFDataGetTypeID()) {
        const UInt8 *bytes = CFDataGetBytePtr((CFDataRef)v);
        CFIndex len = CFDataGetLength((CFDataRef)v);
        if (!bytes || len <= 0) {
            return;
        }
        static const char kHex[] = "0123456789abcdef";
        size_t pos = 0u;
        for (CFIndex i = 0; i < len && pos + 2u < cap; ++i) {
            out[pos++] = kHex[(bytes[i] >> 4) & 0xfu];
            out[pos++] = kHex[bytes[i] & 0xfu];
        }
        out[pos] = '\0';
    }
}

static inline CFStringRef zizhan_kc_item_key(CFDictionaryRef dict)
{
    if (!dict) {
        return CFStringCreateWithCString(NULL, "genp|||", kCFStringEncodingUTF8);
    }
    /* DU-453: Round-trip lookup/update/delete by kSecValuePersistentRef ("v_PersistentRef"). */
    CFTypeRef vPref = CFDictionaryGetValue(dict, CFSTR("v_PersistentRef"));
    if (vPref && CFGetTypeID(vPref) == CFDataGetTypeID()) {
        const UInt8 *bytes = CFDataGetBytePtr((CFDataRef)vPref);
        const CFIndex len = CFDataGetLength((CFDataRef)vPref);
        if (bytes && len > (CFIndex)ZIZHAN_KC_PREF_PREFIX_LEN &&
            len <= (CFIndex)(ZIZHAN_KC_PREF_PREFIX_LEN + 704u) &&
            memcmp(bytes, ZIZHAN_KC_PREF_PREFIX, ZIZHAN_KC_PREF_PREFIX_LEN) == 0) {
            CFStringRef decoded = CFStringCreateWithBytes(
                NULL,
                bytes + ZIZHAN_KC_PREF_PREFIX_LEN,
                len - (CFIndex)ZIZHAN_KC_PREF_PREFIX_LEN,
                kCFStringEncodingUTF8,
                false);
            if (decoded) {
                return decoded;
            }
        }
    }
    const CFStringRef keys[4] = { CFSTR("class"), CFSTR("svce"), CFSTR("acct"), CFSTR("sdmn") };
    char parts[4][128];
    for (unsigned i = 0; i < 4; ++i) {
        parts[i][0] = '\0';
        CFTypeRef v = CFDictionaryGetValue(dict, keys[i]);
        if (v && CFGetTypeID(v) == CFStringGetTypeID()) {
            zizhan_kc_copy_utf8_trunc((CFStringRef)v, parts[i], sizeof(parts[i]));
        }
    }
    /* DU-561: For kSecClassInternetPassword ("inet"), disambiguate by kSecAttrServer ("srvr")
     * and optional kSecAttrProtocol ("ptcl") / kSecAttrPort ("port") when svce/sdmn are absent. */
    if (!parts[1][0]) {
        zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("srvr")), parts[1], sizeof(parts[1]));
        if (parts[1][0] && !parts[3][0]) {
            char ptcl[32];
            char port[32];
            zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("ptcl")), ptcl, sizeof(ptcl));
            zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("port")), port, sizeof(port));
            if (ptcl[0] && port[0]) {
                snprintf(parts[3], sizeof(parts[3]), "%s:%s", ptcl, port);
            } else if (ptcl[0]) {
                snprintf(parts[3], sizeof(parts[3]), "%s", ptcl);
            } else if (port[0]) {
                snprintf(parts[3], sizeof(parts[3]), "%s", port);
            }
        }
    }
    /* DU-453/DU-561/DU-572: For kSecClassKey / kSecClassCertificate / kSecClassIdentity items
     * without svce/srvr/acct/sdmn, disambiguate via atag/klbl/issr/pkhh, labl, and kcls/slnr. */
    if (!parts[1][0] && !parts[2][0] && !parts[3][0]) {
        zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("atag")), parts[1], sizeof(parts[1]));
        if (!parts[1][0]) {
            zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("klbl")), parts[1], sizeof(parts[1]));
        }
        if (!parts[1][0]) {
            zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("issr")), parts[1], sizeof(parts[1]));
        }
        if (!parts[1][0]) {
            zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("pkhh")), parts[1], sizeof(parts[1]));
        }
        zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("labl")), parts[2], sizeof(parts[2]));
        zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("kcls")), parts[3], sizeof(parts[3]));
        if (!parts[3][0]) {
            zizhan_kc_format_tag_value(CFDictionaryGetValue(dict, CFSTR("slnr")), parts[3], sizeof(parts[3]));
        }
    }
    /* DU-497: Preserve 4-part key format when kSecAttrAccessGroup ("agrp") is absent,
     * and append "|<agrp>" when present so distinct access groups never collide. */
    char agrp[128];
    agrp[0] = '\0';
    CFTypeRef vAgrp = CFDictionaryGetValue(dict, CFSTR("agrp"));
    if (vAgrp && CFGetTypeID(vAgrp) == CFStringGetTypeID()) {
        zizhan_kc_copy_utf8_trunc((CFStringRef)vAgrp, agrp, sizeof(agrp));
    }
    char full[704];
    if (agrp[0]) {
        snprintf(full, sizeof(full), "%s|%s|%s|%s|%s",
                 parts[0][0] ? parts[0] : "genp", parts[1], parts[2], parts[3], agrp);
    } else {
        snprintf(full, sizeof(full), "%s|%s|%s|%s",
                 parts[0][0] ? parts[0] : "genp", parts[1], parts[2], parts[3]);
    }
    CFStringRef res = CFStringCreateWithCString(NULL, full, kCFStringEncodingUTF8);
    if (!res) {
        res = CFStringCreateWithCString(NULL, "genp|||", kCFStringEncodingASCII);
    }
    return res;
}

static inline bool zizhan_kc_is_plist_safe(CFTypeRef v, unsigned depth)
{
    if (!v || depth > 8u) {
        return false;
    }
    const CFTypeID tid = CFGetTypeID(v);
    if (tid == CFStringGetTypeID() || tid == CFDataGetTypeID() ||
        tid == CFNumberGetTypeID() || tid == CFBooleanGetTypeID() ||
        tid == CFDateGetTypeID()) {
        return true;
    }
    if (tid == CFArrayGetTypeID()) {
        const CFIndex n = CFArrayGetCount((CFArrayRef)v);
        for (CFIndex i = 0; i < n; ++i) {
            if (!zizhan_kc_is_plist_safe(CFArrayGetValueAtIndex((CFArrayRef)v, i), depth + 1u)) {
                return false;
            }
        }
        return true;
    }
    if (tid == CFDictionaryGetTypeID()) {
        const CFIndex n = CFDictionaryGetCount((CFDictionaryRef)v);
        if (n == 0) {
            return true;
        }
        if (n > 256) {
            return false;
        }
        const void *ks[64], *vs[64];
        const void **kbuf = (n <= 64) ? ks : (const void **)malloc((size_t)n * sizeof(void *));
        const void **vbuf = (n <= 64) ? vs : (const void **)malloc((size_t)n * sizeof(void *));
        bool ok = false;
        if (kbuf && vbuf) {
            CFDictionaryGetKeysAndValues((CFDictionaryRef)v, kbuf, vbuf);
            ok = true;
            for (CFIndex i = 0; i < n; ++i) {
                if (!kbuf[i] || CFGetTypeID(kbuf[i]) != CFStringGetTypeID() ||
                    !zizhan_kc_is_plist_safe(vbuf[i], depth + 1u)) {
                    ok = false;
                    break;
                }
            }
        }
        if (n > 64) {
            free((void *)kbuf);
            free((void *)vbuf);
        }
        return ok;
    }
    return false;
}

static inline void zizhan_kc_strip_non_plist(CFMutableDictionaryRef dict)
{
    if (!dict) {
        return;
    }
    const CFIndex n = CFDictionaryGetCount(dict);
    if (n <= 0) {
        return;
    }
    const void *ks[64], *vs[64];
    const void **kbuf = (n <= 64) ? ks : (const void **)malloc((size_t)n * sizeof(void *));
    const void **vbuf = (n <= 64) ? vs : (const void **)malloc((size_t)n * sizeof(void *));
    if (kbuf && vbuf) {
        CFDictionaryGetKeysAndValues(dict, kbuf, vbuf);
        for (CFIndex i = 0; i < n; ++i) {
            if (!kbuf[i]) {
                continue;
            }
            if (CFGetTypeID(kbuf[i]) != CFStringGetTypeID() ||
                !zizhan_kc_is_plist_safe(vbuf[i], 0u)) {
                CFDictionaryRemoveValue(dict, kbuf[i]);
            }
        }
    }
    if (n > 64) {
        free((void *)kbuf);
        free((void *)vbuf);
    }
}

static inline void zizhan_kc_strip_return_flags(CFMutableDictionaryRef entry)
{
    if (!entry) {
        return;
    }
    CFDictionaryRemoveValue(entry, CFSTR("r_Data"));
    CFDictionaryRemoveValue(entry, CFSTR("r_Attributes"));
    CFDictionaryRemoveValue(entry, CFSTR("r_PersistentRef"));
    CFDictionaryRemoveValue(entry, CFSTR("r_Ref"));
}

static inline CFDataRef zizhan_kc_make_persistent_ref(CFDictionaryRef entry)
{
    if (!entry) {
        return NULL;
    }
    CFStringRef keyStr = zizhan_kc_item_key(entry);
    char kbuf[705];
    kbuf[0] = '\0';
    if (keyStr) {
        zizhan_kc_copy_utf8_trunc(keyStr, kbuf, sizeof(kbuf));
        CFRelease(keyStr);
    }
    char prefBuf[744];
    int n = snprintf(prefBuf, sizeof(prefBuf), "%s%s", ZIZHAN_KC_PREF_PREFIX, kbuf);
    if (n > 0) {
        size_t ulen = ((size_t)n < sizeof(prefBuf)) ? (size_t)n : (sizeof(prefBuf) - 1u);
        return CFDataCreate(NULL, (const UInt8 *)prefBuf, (CFIndex)ulen);
    }
    return NULL;
}

static inline CFTypeRef zizhan_kc_format_single_item(CFDictionaryRef query, CFDictionaryRef entry)
{
    if (!query || !entry) {
        return NULL;
    }
    CFTypeRef rData = CFDictionaryGetValue(query, CFSTR("r_Data"));
    CFTypeRef rAttr = CFDictionaryGetValue(query, CFSTR("r_Attributes"));
    CFTypeRef rPref = CFDictionaryGetValue(query, CFSTR("r_PersistentRef"));
    CFTypeRef vData = CFDictionaryGetValue(entry, CFSTR("v_Data"));
    if (rPref == kCFBooleanTrue && rData != kCFBooleanTrue && rAttr != kCFBooleanTrue) {
        return (CFTypeRef)zizhan_kc_make_persistent_ref(entry);
    }
    if (rData == kCFBooleanTrue && rAttr != kCFBooleanTrue && rPref != kCFBooleanTrue && vData) {
        return CFRetain(vData);
    }
    if (rPref == kCFBooleanTrue) {
        CFMutableDictionaryRef out = CFDictionaryCreateMutableCopy(NULL, 0, entry);
        if (out) {
            CFDataRef pref = zizhan_kc_make_persistent_ref(entry);
            if (pref) {
                CFDictionarySetValue(out, CFSTR("v_PersistentRef"), pref);
                CFRelease(pref);
            }
            return (CFTypeRef)out;
        }
    }
    return (CFTypeRef)CFDictionaryCreateCopy(NULL, entry);
}

static inline int64_t zizhan_kc_match_limit(CFDictionaryRef query)
{
    if (!query) {
        return 1;
    }
    CFTypeRef mLimit = CFDictionaryGetValue(query, CFSTR("m_Limit"));
    if (!mLimit) {
        return 1;
    }
    if (CFGetTypeID(mLimit) == CFStringGetTypeID() &&
        CFStringCompare((CFStringRef)mLimit, CFSTR("m_LimitAll"), 0) == kCFCompareEqualTo) {
        return -1; /* unlimited array */
    }
    if (CFGetTypeID(mLimit) == CFNumberGetTypeID()) {
        int64_t limVal = 1;
        if (CFNumberGetValue((CFNumberRef)mLimit, kCFNumberSInt64Type, &limVal) && limVal > 1) {
            return limVal;
        }
    }
    return 1;
}

static inline CFTypeRef zizhan_kc_format_copy_result(CFDictionaryRef query, CFDictionaryRef entry)
{
    if (!query || !entry) {
        return NULL;
    }
    const int64_t limit = zizhan_kc_match_limit(query);
    CFTypeRef item = zizhan_kc_format_single_item(query, entry);
    if ((limit < 0 || limit > 1) && item) {
        const void *vals[1] = { item };
        CFArrayRef arr = CFArrayCreate(NULL, vals, 1, &kCFTypeArrayCallBacks);
        CFRelease(item);
        return arr;
    }
    return item;
}

static inline bool zizhan_kc_query_matches_entry(CFDictionaryRef query, CFDictionaryRef entry)
{
    if (!query || !entry ||
        CFGetTypeID(query) != CFDictionaryGetTypeID() ||
        CFGetTypeID(entry) != CFDictionaryGetTypeID()) {
        return false;
    }
    const CFStringRef filterKeys[17] = {
        CFSTR("class"), CFSTR("svce"), CFSTR("acct"), CFSTR("sdmn"),
        CFSTR("atag"), CFSTR("labl"), CFSTR("agrp"), CFSTR("gena"),
        CFSTR("srvr"), CFSTR("port"), CFSTR("ptcl"), CFSTR("klbl"), CFSTR("kcls"),
        CFSTR("issr"), CFSTR("slnr"), CFSTR("pkhh"), CFSTR("subj")
    };
    for (unsigned i = 0; i < 17u; ++i) {
        CFTypeRef qv = CFDictionaryGetValue(query, filterKeys[i]);
        if (!qv) {
            continue;
        }
        CFTypeRef ev = CFDictionaryGetValue(entry, filterKeys[i]);
        if (!ev || !CFEqual(qv, ev)) {
            return false;
        }
    }
    /* DU-478: Respect kSecAttrSynchronizable ("sync"): "syna" (kSecAttrSynchronizableAny) matches all;
     * explicit kCFBooleanTrue/False matches entries with matching sync flag (default false if absent). */
    CFTypeRef qSync = CFDictionaryGetValue(query, CFSTR("sync"));
    if (qSync) {
        if (CFGetTypeID(qSync) == CFStringGetTypeID() &&
            CFStringCompare((CFStringRef)qSync, CFSTR("syna"), 0) == kCFCompareEqualTo) {
            return true;
        }
        if (CFGetTypeID(qSync) == CFBooleanGetTypeID()) {
            CFTypeRef eSync = CFDictionaryGetValue(entry, CFSTR("sync"));
            bool qWant = (qSync == kCFBooleanTrue);
            bool eHas = (eSync == kCFBooleanTrue);
            if (qWant != eHas) {
                return false;
            }
        }
    }
    return true;
}

/* DU-478: Full store lookup supporting exact key / v_PersistentRef AND filtered wildcard scan
 * (e.g. kSecClass + kSecAttrService + kSecMatchLimitAll without acct, plus kSecAttrSynchronizableAny). */
static inline bool zizhan_kc_copy_matching_store(CFDictionaryRef store, CFDictionaryRef query, CFTypeRef *out_result)
{
    if (!store || !query) {
        return false;
    }
    const bool byPref = (CFDictionaryGetValue(query, CFSTR("v_PersistentRef")) != NULL);
    const int64_t limit = zizhan_kc_match_limit(query);
    if (byPref || limit == 1) {
        CFStringRef exactKey = zizhan_kc_item_key(query);
        if (exactKey) {
            CFDictionaryRef exactEntry = (CFDictionaryRef)CFDictionaryGetValue(store, exactKey);
            CFRelease(exactKey);
            if (exactEntry && CFGetTypeID(exactEntry) == CFDictionaryGetTypeID() &&
                zizhan_kc_query_matches_entry(query, exactEntry)) {
                if (out_result) {
                    *out_result = zizhan_kc_format_copy_result(query, exactEntry);
                }
                return true;
            }
        }
        if (byPref) {
            /* v_PersistentRef targets a single exact key; never fall through to wildcard scan. */
            return false;
        }
    }
    const CFIndex n = CFDictionaryGetCount(store);
    if (n <= 0) {
        return false;
    }
    const void *ks[64], *vs[64];
    const void **kbuf = (n <= 64) ? ks : (const void **)malloc((size_t)n * sizeof(void *));
    const void **vbuf = (n <= 64) ? vs : (const void **)malloc((size_t)n * sizeof(void *));
    bool found = false;
    if (kbuf && vbuf) {
        CFDictionaryGetKeysAndValues(store, kbuf, vbuf);
        if (limit == 1) {
            for (CFIndex i = 0; i < n; ++i) {
                CFTypeRef ev = vbuf[i];
                if (ev && CFGetTypeID(ev) == CFDictionaryGetTypeID() &&
                    zizhan_kc_query_matches_entry(query, (CFDictionaryRef)ev)) {
                    if (out_result) {
                        *out_result = zizhan_kc_format_single_item(query, (CFDictionaryRef)ev);
                    }
                    found = true;
                    break;
                }
            }
        } else {
            CFMutableArrayRef arr = CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
            if (arr) {
                for (CFIndex i = 0; i < n; ++i) {
                    CFTypeRef ev = vbuf[i];
                    if (ev && CFGetTypeID(ev) == CFDictionaryGetTypeID() &&
                        zizhan_kc_query_matches_entry(query, (CFDictionaryRef)ev)) {
                        CFTypeRef item = zizhan_kc_format_single_item(query, (CFDictionaryRef)ev);
                        if (item) {
                            CFArrayAppendValue(arr, item);
                            CFRelease(item);
                        }
                        if (limit > 0 && CFArrayGetCount(arr) >= (CFIndex)limit) {
                            break;
                        }
                    }
                }
                if (CFArrayGetCount(arr) > 0) {
                    found = true;
                    if (out_result) {
                        *out_result = arr;
                        arr = NULL;
                    }
                }
                if (arr) {
                    CFRelease(arr);
                }
            }
        }
    }
    if (n > 64) {
        free((void *)kbuf);
        free((void *)vbuf);
    }
    return found;
}

/* DU-478b: Delete all entries in store matching query (exact key / v_PersistentRef first,
 * else filtered wildcard scan such as kSecClass + kSecAttrService without acct during logout). */
static inline CFIndex zizhan_kc_delete_matching_store(CFMutableDictionaryRef store, CFDictionaryRef query)
{
    if (!store || !query) {
        return 0;
    }
    const bool byPref = (CFDictionaryGetValue(query, CFSTR("v_PersistentRef")) != NULL);
    if (byPref) {
        CFStringRef exactKey = zizhan_kc_item_key(query);
        if (exactKey) {
            CFTypeRef ev = CFDictionaryGetValue(store, exactKey);
            if (ev && CFGetTypeID(ev) == CFDictionaryGetTypeID() &&
                zizhan_kc_query_matches_entry(query, (CFDictionaryRef)ev)) {
                CFDictionaryRemoveValue(store, exactKey);
                CFRelease(exactKey);
                return 1;
            }
            CFRelease(exactKey);
        }
        return 0;
    }
    const CFIndex n = CFDictionaryGetCount(store);
    if (n <= 0) {
        return 0;
    }
    const void *ks[64], *vs[64];
    const void **kbuf = (n <= 64) ? ks : (const void **)malloc((size_t)n * sizeof(void *));
    const void **vbuf = (n <= 64) ? vs : (const void **)malloc((size_t)n * sizeof(void *));
    CFIndex removed = 0;
    if (kbuf && vbuf) {
        CFDictionaryGetKeysAndValues(store, kbuf, vbuf);
        CFMutableArrayRef toDel = CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
        if (toDel) {
            for (CFIndex i = 0; i < n; ++i) {
                CFTypeRef ev = vbuf[i];
                if (kbuf[i] && ev && CFGetTypeID(ev) == CFDictionaryGetTypeID() &&
                    zizhan_kc_query_matches_entry(query, (CFDictionaryRef)ev)) {
                    CFArrayAppendValue(toDel, kbuf[i]);
                }
            }
            const CFIndex dn = CFArrayGetCount(toDel);
            for (CFIndex i = 0; i < dn; ++i) {
                CFDictionaryRemoveValue(store, CFArrayGetValueAtIndex(toDel, i));
                ++removed;
            }
            CFRelease(toDel);
        }
    }
    if (n > 64) {
        free((void *)kbuf);
        free((void *)vbuf);
    }
    return removed;
}

static inline bool zizhan_kc_merge_attrs_into_entry(CFMutableDictionaryRef entry, CFDictionaryRef attrsToUpdate)
{
    if (!entry || !attrsToUpdate) {
        return false;
    }
    bool merged = true;
    const CFIndex n = CFDictionaryGetCount(attrsToUpdate);
    if (n > 0) {
        const void *ks[64], *vs[64];
        const void **ukeys = (n <= 64) ? ks : (const void **)malloc((size_t)n * sizeof(void *));
        const void **uvals = (n <= 64) ? vs : (const void **)malloc((size_t)n * sizeof(void *));
        if (ukeys && uvals) {
            CFDictionaryGetKeysAndValues(attrsToUpdate, ukeys, uvals);
            for (CFIndex i = 0; i < n; ++i) {
                CFDictionarySetValue(entry, ukeys[i], uvals[i]);
            }
        } else {
            merged = false;
        }
        if (n > 64) {
            free((void *)ukeys);
            free((void *)uvals);
        }
    }
    if (!merged) {
        return false;
    }
    zizhan_kc_strip_return_flags(entry);
    zizhan_kc_strip_non_plist(entry);
    return true;
}

/* DU-497: Update matching entries in store (v_PersistentRef exact key first, else filtered
 * scan respecting agrp/gena/sync). Preserves untouched fields (e.g. labl/gena/sync/agrp) and
 * re-keys atomically if attrsToUpdate changes a primary-key attribute. */
static inline CFIndex zizhan_kc_update_matching_store(
    CFMutableDictionaryRef store, CFDictionaryRef query, CFDictionaryRef attrsToUpdate)
{
    if (!store || !query || !attrsToUpdate) {
        return 0;
    }
    const bool byPref = (CFDictionaryGetValue(query, CFSTR("v_PersistentRef")) != NULL);
    if (byPref) {
        CFStringRef exactKey = zizhan_kc_item_key(query);
        if (exactKey) {
            CFTypeRef cur = CFDictionaryGetValue(store, exactKey);
            if (cur && CFGetTypeID(cur) == CFDictionaryGetTypeID() &&
                zizhan_kc_query_matches_entry(query, (CFDictionaryRef)cur)) {
                CFMutableDictionaryRef upd = CFDictionaryCreateMutableCopy(NULL, 0, (CFDictionaryRef)cur);
                if (upd) {
                    if (zizhan_kc_merge_attrs_into_entry(upd, attrsToUpdate)) {
                        CFStringRef newKey = zizhan_kc_item_key(upd);
                        if (newKey && CFStringCompare(newKey, exactKey, 0) != kCFCompareEqualTo) {
                            CFDictionaryRemoveValue(store, exactKey);
                            CFDictionarySetValue(store, newKey, upd);
                        } else {
                            CFDictionarySetValue(store, exactKey, upd);
                        }
                        if (newKey) {
                            CFRelease(newKey);
                        }
                        CFRelease(upd);
                        CFRelease(exactKey);
                        return 1;
                    }
                    CFRelease(upd);
                }
            }
            CFRelease(exactKey);
        }
        return 0;
    }
    const CFIndex n = CFDictionaryGetCount(store);
    if (n <= 0) {
        return 0;
    }
    const void *ks[64], *vs[64];
    const void **kbuf = (n <= 64) ? ks : (const void **)malloc((size_t)n * sizeof(void *));
    const void **vbuf = (n <= 64) ? vs : (const void **)malloc((size_t)n * sizeof(void *));
    CFIndex updated = 0;
    if (kbuf && vbuf) {
        CFDictionaryGetKeysAndValues(store, kbuf, vbuf);
        CFMutableArrayRef matchedKeys = CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
        if (matchedKeys) {
            for (CFIndex i = 0; i < n; ++i) {
                CFTypeRef ev = vbuf[i];
                if (kbuf[i] && CFGetTypeID(kbuf[i]) == CFStringGetTypeID() &&
                    ev && CFGetTypeID(ev) == CFDictionaryGetTypeID() &&
                    zizhan_kc_query_matches_entry(query, (CFDictionaryRef)ev)) {
                    CFArrayAppendValue(matchedKeys, kbuf[i]);
                }
            }
            const CFIndex mn = CFArrayGetCount(matchedKeys);
            for (CFIndex i = 0; i < mn; ++i) {
                CFStringRef oldKey = (CFStringRef)CFArrayGetValueAtIndex(matchedKeys, i);
                CFTypeRef cur = CFDictionaryGetValue(store, oldKey);
                if (!cur || CFGetTypeID(cur) != CFDictionaryGetTypeID()) {
                    continue;
                }
                CFMutableDictionaryRef upd = CFDictionaryCreateMutableCopy(NULL, 0, (CFDictionaryRef)cur);
                if (!upd) {
                    continue;
                }
                if (!zizhan_kc_merge_attrs_into_entry(upd, attrsToUpdate)) {
                    CFRelease(upd);
                    continue;
                }
                CFStringRef newKey = zizhan_kc_item_key(upd);
                if (newKey && CFStringCompare(newKey, oldKey, 0) != kCFCompareEqualTo) {
                    CFDictionaryRemoveValue(store, oldKey);
                    CFDictionarySetValue(store, newKey, upd);
                } else {
                    CFDictionarySetValue(store, oldKey, upd);
                }
                if (newKey) {
                    CFRelease(newKey);
                }
                CFRelease(upd);
                ++updated;
            }
            CFRelease(matchedKeys);
        }
    }
    if (n > 64) {
        free((void *)kbuf);
        free((void *)vbuf);
    }
    return updated;
}

static inline bool zizhan_kc_query_wants_sync_or_dp(CFDictionaryRef dict)
{
    if (!dict) {
        return false;
    }
    return (CFDictionaryGetValue(dict, CFSTR("sync")) != NULL) ||
           (CFDictionaryGetValue(dict, CFSTR("nleg")) != NULL);
}

#endif /* ZIZHAN_KEYCHAIN18_H */
