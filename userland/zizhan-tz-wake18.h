/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DAILY-02 (D2-04): Zizhan boot timezone plist sync & SpringBoard wake clock resync.
 *
 * 1. Pure-C / freestandinglibmini compatible helpers used directly by userland/init.c:
 *    - zizhan_tz_parse_bootarg(): parses pong_tz=<Zone> while rejecting path traversal ("..",
 *      leading/trailing/duplicate '/', dots, spaces or control characters).
 *    - zizhan_tz_encode_global_prefs_bplist(): encodes {"AppleTimeZone": "<Zone>"} as a canonical
 *      binary plist (bplist00) with zero heap or framework dependencies.
 *    - zizhan_tz_sync_root(): verifies /usr/share/zoneinfo.default/<Zone>, updates the localtime
 *      symlink, and atomically writes /private/var/Managed Preferences/mobile/.GlobalPreferences.plist
 *      (plus seeds /private/var/mobile/Library/Preferences/.GlobalPreferences.plist only when absent,
 *      preserving any user-configured AppleLanguages/AppleLocale).
 * 2. SpringBoard wake resync helper (compiled when ZIZHAN_TZ_WAKE_UI18 is defined):
 *    Gate B merge 2-line hook point in userland/ui_compat18.c (inside `if (strcmp(name, "SpringBoard") == 0)`):
 *      #define ZIZHAN_TZ_WAKE_UI18 1
 *      #include "zizhan-tz-wake18.h"   // then call: zizhan_sb_install_wake_clock_sync();
 */
#ifndef ZIZHAN_TZ_WAKE18_H
#define ZIZHAN_TZ_WAKE18_H

#ifndef MINI_H
#include <fcntl.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#ifdef __cplusplus
extern "C" {
#endif

enum {
    ZIZHAN_TZ_SYNC_ERR          = -1,
    ZIZHAN_TZ_SYNC_NO_ZONE      = 0,
    ZIZHAN_TZ_SYNC_UNCHANGED    = 1,
    ZIZHAN_TZ_SYNC_LINK_UPDATED = 2,
    ZIZHAN_TZ_SYNC_PLIST_WROTE  = 4
};

static inline int zizhan_tz_valid_name(const char *tz)
{
    if (!tz || !tz[0]) {
        return 0;
    }
    size_t len = strlen(tz);
    if (len == 0 || len >= 64u) {
        return 0;
    }
    if (tz[0] == '/' || tz[len - 1u] == '/') {
        return 0;
    }
    unsigned slashes = 0;
    int prev_slash = 0;
    for (size_t i = 0; i < len; ++i) {
        char c = tz[i];
        if (c == '.') {
            return 0;
        }
        if (c == '/') {
            if (prev_slash) {
                return 0;
            }
            prev_slash = 1;
            ++slashes;
            continue;
        }
        prev_slash = 0;
        int ok_char = ((c >= 'A' && c <= 'Z') ||
                       (c >= 'a' && c <= 'z') ||
                       (c >= '0' && c <= '9') ||
                       c == '_' || c == '+' || c == '-');
        if (!ok_char) {
            return 0;
        }
    }
    if (slashes > 2u) {
        return 0;
    }
    if (slashes == 0u) {
        if (strcmp(tz, "UTC") != 0 && strcmp(tz, "GMT") != 0) {
            return 0;
        }
    }
    return 1;
}

static inline int zizhan_tz_parse_bootarg(const char *bootargs, char *tz_out, size_t tz_cap)
{
    if (!tz_out || tz_cap < 4u) {
        return 0;
    }
    tz_out[0] = '\0';
    if (!bootargs) {
        return 0;
    }
    const char *p = bootargs;
    int found = 0;
    while (*p != '\0') {
        while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') {
            ++p;
        }
        if (*p == '\0') {
            break;
        }
        const char *tok = p;
        while (*p != '\0' && *p != ' ' && *p != '\t' && *p != '\n' && *p != '\r') {
            ++p;
        }
        size_t tok_len = (size_t)(p - tok);
        if (tok_len > 8u && strncmp(tok, "pong_tz=", 8u) == 0) {
            size_t vlen = tok_len - 8u;
            if (vlen > 0u && vlen < tz_cap) {
                memcpy(tz_out, tok + 8u, vlen);
                tz_out[vlen] = '\0';
                if (zizhan_tz_valid_name(tz_out)) {
                    found = 1;
                } else {
                    tz_out[0] = '\0';
                    found = 0;
                }
            } else {
                tz_out[0] = '\0';
                found = 0;
            }
        }
    }
    return found;
}

/* Encodes {"AppleTimeZone": "<tz>"} as a valid binary plist (bplist00).
 * Returns total byte count (> 0) on success, or 0 on invalid input / small buffer. */
static inline size_t zizhan_tz_encode_global_prefs_bplist(const char *tz, uint8_t *out, size_t cap)
{
    if (!zizhan_tz_valid_name(tz) || !out) {
        return 0;
    }
    static const char kKey[] = "AppleTimeZone";
    const size_t key_len = 13u;
    const size_t val_len = strlen(tz);
    const size_t val_hdr = (val_len < 15u) ? 1u : 3u;
    /* Layout:
     *   [0..7]   "bplist00" (8B)
     *   [8..10]  dict(1): 0xD1, 0x01, 0x02 (3B)
     *   [11..24] ASCII key "AppleTimeZone": 0x5D + 13B (14B)
     *   [25..]   ASCII val: (1B or 3B header) + val_len
     *   [off_tbl] 3 x 1-byte offsets: 8, 11, 25 (3B)
     *   [trailer] 32B
     */
    const size_t off_tbl_pos = 25u + val_hdr + val_len;
    const size_t total = off_tbl_pos + 3u + 32u;
    if (off_tbl_pos >= 256u || total > cap) {
        return 0;
    }
    memset(out, 0, total);
    memcpy(out + 0u, "bplist00", 8u);
    out[8u] = 0xd1u;
    out[9u] = 0x01u;
    out[10u] = 0x02u;
    out[11u] = (uint8_t)(0x50u | key_len);
    memcpy(out + 12u, kKey, key_len);
    if (val_len < 15u) {
        out[25u] = (uint8_t)(0x50u | val_len);
        memcpy(out + 26u, tz, val_len);
    } else {
        out[25u] = 0x5fu;
        out[26u] = 0x10u;
        out[27u] = (uint8_t)val_len;
        memcpy(out + 28u, tz, val_len);
    }
    out[off_tbl_pos + 0u] = 8u;
    out[off_tbl_pos + 1u] = 11u;
    out[off_tbl_pos + 2u] = 25u;

    uint8_t *tr = out + off_tbl_pos + 3u;
    tr[6u] = 1u; /* offsetIntSize = 1 */
    tr[7u] = 1u; /* objectRefSize = 1 */
    tr[15u] = 3u; /* numObjects = 3 (big-endian u64) */
    tr[23u] = 0u; /* topObject = 0 (big-endian u64) */
    tr[31u] = (uint8_t)off_tbl_pos; /* offsetTableOffset (big-endian u64, < 256) */
    return total;
}

static inline int zizhan_tz_join_path(char *dst, size_t cap, const char *prefix, const char *rel)
{
    const size_t plen = prefix ? strlen(prefix) : 0u;
    const size_t rlen = strlen(rel);
    if (plen + rlen + 1u > cap) {
        return -1;
    }
    if (plen > 0u) {
        memcpy(dst, prefix, plen);
    }
    memcpy(dst + plen, rel, rlen + 1u);
    return 0;
}

static inline int zizhan_tz_write_atomic_bplist(
    const char *path,
    const char *tmp_path,
    const uint8_t *blob,
    size_t blob_len,
    int chown_mobile)
{
    uint8_t existing[192];
    int rfd = open(path, O_RDONLY, 0);
    if (rfd >= 0) {
        ssize_t got = read(rfd, existing, sizeof(existing));
        close(rfd);
        if (got == (ssize_t)blob_len && memcmp(existing, blob, blob_len) == 0) {
            return 0; /* already identical */
        }
    }
    (void)unlink(tmp_path);
    int wfd = open(tmp_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (wfd < 0) {
        return -1;
    }
    size_t done = 0u;
    while (done < blob_len) {
        ssize_t n = write(wfd, blob + done, blob_len - done);
        if (n <= 0) {
            close(wfd);
            (void)unlink(tmp_path);
            return -1;
        }
        done += (size_t)n;
    }
    (void)fsync(wfd);
    close(wfd);
    (void)chmod(tmp_path, 0644);
    if (chown_mobile) {
        (void)chown(tmp_path, 501, 501);
    }
    if (rename(tmp_path, path) != 0) {
        (void)unlink(tmp_path);
        return -1;
    }
    return 1;
}

/* Synchronizes localtime symlink and Managed .GlobalPreferences.plist under root_prefix
 * (pass "" on live device, or a temporary directory path in host unit tests). */
static inline int zizhan_tz_sync_root(const char *root_prefix, const char *tz, int chown_mobile)
{
    if (!zizhan_tz_valid_name(tz)) {
        return ZIZHAN_TZ_SYNC_ERR;
    }
    char zone_rel[96];
    const size_t zbase = strlen("/usr/share/zoneinfo.default/");
    const size_t tzlen = strlen(tz);
    if (zbase + tzlen + 1u > sizeof(zone_rel)) {
        return ZIZHAN_TZ_SYNC_ERR;
    }
    memcpy(zone_rel, "/usr/share/zoneinfo.default/", zbase);
    memcpy(zone_rel + zbase, tz, tzlen + 1u);

    char zone_file[384];
    if (zizhan_tz_join_path(zone_file, sizeof(zone_file), root_prefix, zone_rel) != 0) {
        return ZIZHAN_TZ_SYNC_ERR;
    }
    struct stat st;
    if (stat(zone_file, &st) != 0 || (st.st_mode & S_IFMT) != S_IFREG) {
        return ZIZHAN_TZ_SYNC_NO_ZONE;
    }

    char want_target[128];
    const size_t tbase = strlen("/var/db/timezone/zoneinfo/");
    if (tbase + tzlen + 1u > sizeof(want_target)) {
        return ZIZHAN_TZ_SYNC_ERR;
    }
    memcpy(want_target, "/var/db/timezone/zoneinfo/", tbase);
    memcpy(want_target + tbase, tz, tzlen + 1u);

    char local_path[384];
    if (zizhan_tz_join_path(local_path, sizeof(local_path), root_prefix, "/private/var/db/timezone/localtime") != 0) {
        return ZIZHAN_TZ_SYNC_ERR;
    }
    int flags = ZIZHAN_TZ_SYNC_UNCHANGED;
    char have_target[128];
    memset(have_target, 0, sizeof(have_target));
    ssize_t rl = readlink(local_path, have_target, sizeof(have_target) - 1u);
    if (rl < 0 || strcmp(have_target, want_target) != 0) {
        (void)unlink(local_path);
        if (symlink(want_target, local_path) != 0) {
            return ZIZHAN_TZ_SYNC_ERR;
        }
        flags |= ZIZHAN_TZ_SYNC_LINK_UPDATED;
    }

    uint8_t bplist[192];
    size_t blen = zizhan_tz_encode_global_prefs_bplist(tz, bplist, sizeof(bplist));
    if (blen == 0u) {
        return ZIZHAN_TZ_SYNC_ERR;
    }

    char dir1[384], dir2[384], mplist[384], mtmp[384];
    if (zizhan_tz_join_path(dir1, sizeof(dir1), root_prefix, "/private/var/Managed Preferences") == 0 &&
        zizhan_tz_join_path(dir2, sizeof(dir2), root_prefix, "/private/var/Managed Preferences/mobile") == 0 &&
        zizhan_tz_join_path(mplist, sizeof(mplist), root_prefix, "/private/var/Managed Preferences/mobile/.GlobalPreferences.plist") == 0 &&
        zizhan_tz_join_path(mtmp, sizeof(mtmp), root_prefix, "/private/var/Managed Preferences/mobile/.GlobalPreferences.plist.tmp") == 0) {
        if (mkdir(dir1, 0755) == 0) {
            (void)chmod(dir1, 0755);
        }
        if (mkdir(dir2, 0755) == 0) {
            (void)chmod(dir2, 0755);
            if (chown_mobile) {
                (void)chown(dir2, 501, 501);
            }
        }
        int wrote = zizhan_tz_write_atomic_bplist(mplist, mtmp, bplist, blen, chown_mobile);
        if (wrote > 0) {
            flags |= ZIZHAN_TZ_SYNC_PLIST_WROTE;
        }
    }

    /* Seed user .GlobalPreferences.plist ONLY if absent so existing AppleLanguages/AppleLocale stay intact. */
    char udir[384], uplist[384], utmp[384];
    if (zizhan_tz_join_path(udir, sizeof(udir), root_prefix, "/private/var/mobile/Library/Preferences") == 0 &&
        zizhan_tz_join_path(uplist, sizeof(uplist), root_prefix, "/private/var/mobile/Library/Preferences/.GlobalPreferences.plist") == 0 &&
        zizhan_tz_join_path(utmp, sizeof(utmp), root_prefix, "/private/var/mobile/Library/Preferences/.GlobalPreferences.plist.tmp") == 0) {
        if (stat(udir, &st) == 0 && (st.st_mode & S_IFMT) == S_IFDIR && stat(uplist, &st) != 0) {
            if (zizhan_tz_write_atomic_bplist(uplist, utmp, bplist, blen, chown_mobile) > 0) {
                flags |= ZIZHAN_TZ_SYNC_PLIST_WROTE;
            }
        }
    }

    return flags;
}

/* Pure wake-span & debounce gate for SpringBoard clock/timezone resync:
 * Triggers when system wake span >= 5000 ms (or |wall_drift_ms| >= 2000 ms),
 * debounced so repeated notifications within 1000 ms coalesce into one UI refresh. */
static inline int zizhan_tz_wake_should_resync(
    uint64_t *last_resync_mono_ms,
    uint64_t sleep_span_ms,
    int64_t wall_drift_ms,
    uint64_t now_mono_ms)
{
    uint64_t abs_drift = wall_drift_ms < 0 ? (0ull - (uint64_t)wall_drift_ms) : (uint64_t)wall_drift_ms;
    if (sleep_span_ms < 5000ull && abs_drift < 2000ull) {
        return 0;
    }
    if (last_resync_mono_ms && *last_resync_mono_ms != 0ull && now_mono_ms >= *last_resync_mono_ms) {
        if (now_mono_ms - *last_resync_mono_ms < 1000ull) {
            return 0;
        }
    }
    if (last_resync_mono_ms) {
        *last_resync_mono_ms = now_mono_ms ? now_mono_ms : 1ull;
    }
    return 1;
}

#if defined(__APPLE__) && defined(ZIZHAN_TZ_WAKE_UI18)
#include <CoreFoundation/CoreFoundation.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <mach/mach_time.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <sys/time.h>

typedef struct IONotificationPort *ZizhanIOPMNotifyPortRef;
typedef void (*ZizhanIOPMCallback)(void *refcon, unsigned int service, uint32_t message_type, void *message_arg);

static uint64_t zizhan_sb_wake_mono_ms(void)
{
    static mach_timebase_info_data_t tb;
    if (tb.denom == 0u) {
        (void)mach_timebase_info(&tb);
    }
    if (tb.denom == 0u) {
        return 0ull;
    }
    return (uint64_t)((__uint128_t)mach_absolute_time() * tb.numer / tb.denom / 1000000ull);
}

static uint64_t zizhan_sb_wall_ms(void)
{
    struct timeval tv = {0, 0};
    (void)gettimeofday(&tv, NULL);
    return (uint64_t)tv.tv_sec * 1000ull + (uint64_t)(tv.tv_usec / 1000);
}

static void zizhan_sb_perform_clock_resync_main(void *ctx)
{
    (void)ctx;
    CFTimeZoneResetSystem();
    Class tzCls = objc_getClass("NSTimeZone");
    if (tzCls) {
        SEL sReset = sel_registerName("resetSystemTimeZone");
        if (class_getClassMethod(tzCls, sReset)) {
            ((void (*)(id, SEL))objc_msgSend)((id)tzCls, sReset);
        }
    }
    Class ncCls = objc_getClass("NSNotificationCenter");
    if (ncCls) {
        id center = ((id (*)(id, SEL))objc_msgSend)((id)ncCls, sel_registerName("defaultCenter"));
        if (center) {
            SEL sPost = sel_registerName("postNotificationName:object:");
            ((void (*)(id, SEL, CFStringRef, id))objc_msgSend)(
                center, sPost, CFSTR("NSSystemTimeZoneDidChangeNotification"), nil);
            ((void (*)(id, SEL, CFStringRef, id))objc_msgSend)(
                center, sPost, CFSTR("NSSystemClockDidChangeNotification"), nil);
            ((void (*)(id, SEL, CFStringRef, id))objc_msgSend)(
                center, sPost, CFSTR("UIApplicationSignificantTimeChangeNotification"), nil);
        }
    }
}

struct zizhan_sb_power_ctx {
    unsigned int root_port;
    uint64_t sleep_wall_ms;
    uint64_t sleep_mono_ms;
    uint64_t last_resync_mono_ms;
    int (*allow_power_change)(unsigned int kernel_port, intptr_t notification_id);
};

static void zizhan_sb_iopm_callback(void *refcon, unsigned int service, uint32_t msg_type, void *msg_arg)
{
    (void)service;
    struct zizhan_sb_power_ctx *st = (struct zizhan_sb_power_ctx *)refcon;
    if (!st) {
        return;
    }
    /* kIOMessageCanSystemSleep = 0xe0000270, kIOMessageSystemWillSleep = 0xe0000280,
     * kIOMessageSystemHasPoweredOn = 0xe0000300 */
    if (msg_type == 0xe0000270u || msg_type == 0xe0000280u) {
        st->sleep_wall_ms = zizhan_sb_wall_ms();
        st->sleep_mono_ms = zizhan_sb_wake_mono_ms();
        if (st->allow_power_change && st->root_port != 0u) {
            (void)st->allow_power_change(st->root_port, (intptr_t)msg_arg);
        }
        return;
    }
    if (msg_type == 0xe0000300u) {
        uint64_t now_wall = zizhan_sb_wall_ms();
        uint64_t now_mono = zizhan_sb_wake_mono_ms();
        uint64_t span = (st->sleep_wall_ms > 0ull && now_wall >= st->sleep_wall_ms)
                        ? (now_wall - st->sleep_wall_ms)
                        : 5000ull;
        int64_t mono_delta = (st->sleep_mono_ms > 0ull && now_mono >= st->sleep_mono_ms)
                             ? (int64_t)(now_mono - st->sleep_mono_ms)
                             : 0ll;
        int64_t drift = (int64_t)span - mono_delta;
        if (zizhan_tz_wake_should_resync(&st->last_resync_mono_ms, span, drift, now_mono)) {
            dispatch_async_f(dispatch_get_main_queue(), NULL, zizhan_sb_perform_clock_resync_main);
        }
    }
}

static inline void zizhan_sb_install_wake_clock_sync(void)
{
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        static struct zizhan_sb_power_ctx ctx;
        typedef unsigned int (*RegPowerFn)(void *, ZizhanIOPMNotifyPortRef *, ZizhanIOPMCallback, unsigned int *);
        typedef void (*SetQueueFn)(ZizhanIOPMNotifyPortRef, dispatch_queue_t);
        typedef int (*AllowFn)(unsigned int, intptr_t);
        typedef int (*DeregPowerFn)(unsigned int *);
        typedef int (*CloseSvcFn)(unsigned int);

        RegPowerFn reg_fn = (RegPowerFn)dlsym(RTLD_DEFAULT, "IORegisterForSystemPower");
        SetQueueFn queue_fn = (SetQueueFn)dlsym(RTLD_DEFAULT, "IONotificationPortSetDispatchQueue");
        ctx.allow_power_change = (AllowFn)dlsym(RTLD_DEFAULT, "IOAllowPowerChange");
        if (!reg_fn || !queue_fn || !ctx.allow_power_change) {
            return;
        }
        dispatch_queue_t q = dispatch_queue_create("org.unixnu.zizhan.sb-wake-clock", NULL);
        if (!q) {
            return;
        }
        ZizhanIOPMNotifyPortRef notify_port = NULL;
        unsigned int notifier = 0u;
        ctx.root_port = reg_fn(&ctx, &notify_port, zizhan_sb_iopm_callback, &notifier);
        if (ctx.root_port != 0u && notify_port != NULL) {
            queue_fn(notify_port, q);
        } else {
            if (notifier != 0u) {
                DeregPowerFn dereg_fn = (DeregPowerFn)dlsym(RTLD_DEFAULT, "IODeregisterForSystemPower");
                if (dereg_fn) {
                    (void)dereg_fn(&notifier);
                }
            }
            if (ctx.root_port != 0u) {
                CloseSvcFn close_fn = (CloseSvcFn)dlsym(RTLD_DEFAULT, "IOServiceClose");
                if (close_fn) {
                    (void)close_fn(ctx.root_port);
                }
                ctx.root_port = 0u;
            }
            dispatch_release(q);
        }
    });
}
#endif /* __APPLE__ && ZIZHAN_TZ_WAKE_UI18 */

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_TZ_WAKE18_H */
