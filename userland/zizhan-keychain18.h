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

static inline CFStringRef zizhan_kc_item_key(CFDictionaryRef dict)
{
    if (!dict) {
        return CFStringCreateWithCString(NULL, "genp|||", kCFStringEncodingUTF8);
    }
    const CFStringRef keys[4] = { CFSTR("class"), CFSTR("svce"), CFSTR("acct"), CFSTR("sdmn") };
    char parts[4][128];
    for (unsigned i = 0; i < 4; ++i) {
        parts[i][0] = '\0';
        CFTypeRef v = CFDictionaryGetValue(dict, keys[i]);
        if (v && CFGetTypeID(v) == CFStringGetTypeID()) {
            (void)CFStringGetCString((CFStringRef)v, parts[i], sizeof(parts[i]), kCFStringEncodingUTF8);
        }
    }
    char full[560];
    snprintf(full, sizeof(full), "%s|%s|%s|%s",
             parts[0][0] ? parts[0] : "genp", parts[1], parts[2], parts[3]);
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
            if (!kbuf[i] || CFGetTypeID(kbuf[i]) != CFStringGetTypeID() ||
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

static inline CFTypeRef zizhan_kc_format_copy_result(CFDictionaryRef query, CFDictionaryRef entry)
{
    if (!query || !entry) {
        return NULL;
    }
    CFTypeRef rData = CFDictionaryGetValue(query, CFSTR("r_Data"));
    CFTypeRef rAttr = CFDictionaryGetValue(query, CFSTR("r_Attributes"));
    CFTypeRef vData = CFDictionaryGetValue(entry, CFSTR("v_Data"));
    CFTypeRef mLimit = CFDictionaryGetValue(query, CFSTR("m_Limit"));
    const bool wantAll = (mLimit && CFGetTypeID(mLimit) == CFStringGetTypeID() &&
                          CFStringCompare((CFStringRef)mLimit, CFSTR("m_LimitAll"), 0) == kCFCompareEqualTo);
    CFTypeRef item = (rData == kCFBooleanTrue && rAttr != kCFBooleanTrue && vData)
        ? CFRetain(vData)
        : (CFTypeRef)CFDictionaryCreateCopy(NULL, entry);
    if (wantAll && item) {
        const void *vals[1] = { item };
        CFArrayRef arr = CFArrayCreate(NULL, vals, 1, &kCFTypeArrayCallBacks);
        CFRelease(item);
        return arr;
    }
    return item;
}

#endif /* ZIZHAN_KEYCHAIN18_H */
